#!/usr/bin/env python3
"""Run untouched colabfold-cuda BioEmu2 (bioemu2-featurise + cf-bioemu2) for Conformational Mapping.

Uses strict direct two-stage execution (NEVER standalone mode on :ro weights):
  1) bioemu2-featurise <work-dir> --no-weights --job=<ephemeral.json> [--mode=...] [--contacts=<json>]
     [--propagate-from=<x0.cif> --lag-ns=<L> --propagation-steps=<K>] [--ccd=<components.cif>]
  2) cf-bioemu2 <work-dir> --weights=<cf_weights_root>/af3am-bioemu2 --samples=<N> --steps=<S>
     --seed=<SEED> --passes=<P> --sampler=<edm|edm_gd> --out=<out.pdb>

Sanitizes '.', NUL bytes, and empty '>' headers in ephemeral task-local A3M strings only.
Emits BioEmu2 PDB sample frames (<stem>.pdb, <stem>_sample-<k>.pdb), sealed JSONL coordinate
ledger, optional pairwise/rollout CA-RMSD payloads, and colabfold_cuda runtime attestation.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import time
import types
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]


def _bootstrap_repo_imports() -> None:
    here = Path(__file__).resolve()
    bms_root = os.environ.get("BMS_CODE_ROOT", "").strip()
    lib_candidates = [
        here.parent / "lib",
        REPO_ROOT / "scripts" / "lib",
    ]
    if bms_root:
        lib_candidates.append(Path(bms_root) / "scripts" / "lib")
    for lib_cand in lib_candidates:
        if (lib_cand / "cf_serve_batch.py").is_file() and str(lib_cand) not in sys.path:
            sys.path.insert(0, str(lib_cand))

    candidates = [
        here.parent,
        REPO_ROOT / "platform" / "api",
    ]
    if bms_root:
        candidates.append(Path(bms_root) / "platform" / "api")
    for cand in candidates:
        cm_dir = cand / "services" / "conformational_mapping"
        if (cm_dir / "bioemu2.py").is_file():
            if str(cand) not in sys.path:
                sys.path.insert(0, str(cand))
            if "services" not in sys.modules:
                svc_pkg = types.ModuleType("services")
                svc_pkg.__path__ = [str(cand / "services")]
                sys.modules["services"] = svc_pkg
            if "services.conformational_mapping" not in sys.modules:
                cm_pkg = types.ModuleType("services.conformational_mapping")
                cm_pkg.__path__ = [str(cm_dir)]
                sys.modules["services.conformational_mapping"] = cm_pkg
            return


_bootstrap_repo_imports()

from services.conformational_mapping.bioemu2 import (  # noqa: E402
    BioEmu2MappingError,
    COLABFOLD_CUDA_BIOEMU2_BLOB_RELPATH,
    COLABFOLD_CUDA_UPSTREAM_COMMIT,
    _atomic_json,
    bioemu2_candidate_id,
    build_bioemu2_runtime_bundle,
    canonical_json_bytes,
    canonical_sha256,
    compute_pairwise_ca_rmsd_matrix,
    kabsch_rmsd_angstrom,
    measure_pinned_file,
    snapshot_to_bioemu2_system,
    validate_colabfold_cuda_build_provenance,
    validate_rollout_rmsd_payload,
)
from services.conformational_mapping.bioemu2_contract import (  # noqa: E402
    BIOEMU2_BACKEND,
    BIOEMU2_CF_MIN_NUM_STEPS,
    BIOEMU2_MODEL_ID,
    BIOEMU2_NONFINITE_REASON,
    BIOEMU2_PAIRWISE_RMSD_FILENAME,
    BIOEMU2_PHYSICALITY_CHECKER_REQUIRED_PACKAGES,
    BIOEMU2_ROLLOUT_RMSD_FILENAME,
    BIOEMU2_UNCHECKED_PHYSICALITY_MODE,
    BIOEMU2_UPSTREAM_TAG,
    BioEmu2ContractError,
    bioemu2_protein_msa_enabled,
    bioemu2_target_storage_slug,
    build_bioemu2_trajectory_frame_boundary,
    is_bioemu2_propagation_settings,
    normalize_cm_bioemu2_settings,
)

DEFAULT_PROVENANCE_PATH = Path("/opt/colabfold-cuda/BUILD_PROVENANCE.json")
_SAMPLER_PRESET_MAP = {
    "default": "edm",
    "edm": "edm",
    "physicality": "edm_gd",
    "edm_gd": "edm_gd",
    "edm_fk": "edm_fk",
    "edm_fkc": "edm_fkc",
}


def sanitize_a3m_text(text: str) -> str:
    """Sanitize '.', NUL bytes, and empty '>' headers in ephemeral task-local A3M strings only."""
    cleaned = text.replace("\x00", "")
    out_lines: list[str] = []
    seq_idx = 0
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            out_lines.append(line)
            continue
        if line.startswith(">"):
            header = line[1:].strip() or f"seq_{seq_idx}"
            seq_idx += 1
            out_lines.append(f">{header}")
            continue
        seq = line.replace(".", "").replace(" ", "").replace("\t", "")
        if seq:
            out_lines.append(seq)
    return ("\n".join(out_lines) + "\n") if out_lines else ""


def _parse_pdb_coords_and_ca(pdb_path: Path) -> tuple[bool, np.ndarray | None]:
    """Check finite coordinates in a PDB file and extract protein CA coordinates (N, 3)."""
    ca_coords: list[list[float]] = []
    any_atom = False
    for line in pdb_path.read_text(encoding="utf-8", errors="replace").splitlines():
        rec = line[:6].strip()
        if rec not in ("ATOM", "HETATM"):
            continue
        any_atom = True
        try:
            x = float(line[30:38])
            y = float(line[38:46])
            z = float(line[46:54])
        except ValueError:
            return False, None
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            return False, None
        if rec == "ATOM" and line[12:16].strip() == "CA":
            ca_coords.append([x, y, z])
    if not any_atom:
        return False, None
    return True, (np.asarray(ca_coords, dtype=np.float64) if ca_coords else None)


def _tokenize_cif_row(line: str) -> list[str]:
    tokens: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        while i < n and line[i] in " \t":
            i += 1
        if i >= n:
            break
        if line[i] in ("'", '"'):
            q = line[i]
            i += 1
            start = i
            while i < n and not (line[i] == q and (i + 1 == n or line[i + 1] in " \t")):
                i += 1
            tokens.append(line[start:i])
            i += 1
        else:
            start = i
            while i < n and line[i] not in " \t":
                i += 1
            tokens.append(line[start:i])
    return tokens


def _parse_cif_ca(cif_path: Path) -> np.ndarray | None:
    """Minimal pure-Python mmCIF _atom_site CA coordinate extractor (first model only)."""
    lines = cif_path.read_text(encoding="utf-8", errors="replace").splitlines()
    idx = 0
    n = len(lines)
    while idx < n:
        if lines[idx].strip() == "loop_":
            idx += 1
            cols: list[str] = []
            while idx < n and lines[idx].strip().startswith("_"):
                cols.append(lines[idx].strip())
                idx += 1
            if any(c.startswith("_atom_site.") for c in cols):
                col_map = {c: pos for pos, c in enumerate(cols)}
                group_i = col_map.get("_atom_site.group_PDB")
                atom_i = col_map.get("_atom_site.label_atom_id", col_map.get("_atom_site.auth_atom_id"))
                x_i = col_map.get("_atom_site.Cartn_x")
                y_i = col_map.get("_atom_site.Cartn_y")
                z_i = col_map.get("_atom_site.Cartn_z")
                model_i = col_map.get("_atom_site.pdbx_PDB_model_num")
                if atom_i is None or x_i is None or y_i is None or z_i is None:
                    return None
                first_model: str | None = None
                ca_coords: list[list[float]] = []
                while idx < n:
                    s = lines[idx].strip()
                    if not s or s.startswith("#") or s.startswith("_") or s == "loop_" or s.startswith("data_"):
                        break
                    row = _tokenize_cif_row(s)
                    if len(row) >= len(cols):
                        if model_i is not None:
                            if first_model is None:
                                first_model = row[model_i]
                            elif row[model_i] != first_model:
                                idx += 1
                                continue
                        if (group_i is None or row[group_i] == "ATOM") and row[atom_i] == "CA":
                            try:
                                coords = [float(row[x_i]), float(row[y_i]), float(row[z_i])]
                            except ValueError:
                                idx += 1
                                continue
                            if all(math.isfinite(v) for v in coords):
                                ca_coords.append(coords)
                    idx += 1
                return np.asarray(ca_coords, dtype=np.float64) if ca_coords else None
        idx += 1
    return None


def _build_af3_job_from_snapshot(
    snapshot: Mapping[str, Any],
    *,
    bioemu2_settings: Mapping[str, Any],
    seed: int,
    preflight_dir: Path,
    target_msa_plan: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Translate a BioEmu2 complex snapshot into ephemeral AF3 job JSON + cf-bioemu2 contacts."""
    _system_yaml, _audit, translation = snapshot_to_bioemu2_system(
        snapshot, bioemu2_settings=bioemu2_settings
    )
    source_to_asym: dict[str, str] = dict(translation["source_to_asym"])
    chains_msa: Mapping[str, Any] = (
        target_msa_plan.get("chains", {}) if isinstance(target_msa_plan, Mapping) else {}
    )

    af3_sequences: list[dict[str, Any]] = []
    for entity in snapshot["entities"]:
        entity_type = str(entity["entity_type"])
        instance_ids = list(entity["ordered_instance_ids"])
        asym_ids = [source_to_asym[inst] for inst in instance_ids]
        mods = entity.get("modifications") or []

        if entity_type == "protein":
            seq = str(entity["sequence"]).strip().upper()
            # Emit one protein entry per chain if chains carry distinct MSAs, else group copies
            msa_by_asym: dict[str, tuple[str | None, str | None]] = {}
            for asym_id in asym_ids:
                c_plan = chains_msa.get(asym_id) if isinstance(chains_msa, Mapping) else None
                unpaired_txt: str | None = None
                paired_txt: str | None = None
                if isinstance(c_plan, Mapping) and c_plan.get("mode") == "precomputed_bms_a3m":
                    rel = c_plan.get("a3m_relative_path")
                    if isinstance(rel, str) and rel:
                        p = preflight_dir / Path(*PurePosixPath(rel).parts)
                        if p.is_file():
                            unpaired_txt = sanitize_a3m_text(p.read_text(encoding="utf-8", errors="replace"))
                    prel = c_plan.get("paired_a3m_relative_path")
                    if isinstance(prel, str) and prel:
                        pp = preflight_dir / Path(*PurePosixPath(prel).parts)
                        if pp.is_file():
                            paired_txt = sanitize_a3m_text(pp.read_text(encoding="utf-8", errors="replace"))
                msa_by_asym[asym_id] = (unpaired_txt, paired_txt)

            unique_msas = set(msa_by_asym.values())
            groups = [asym_ids] if len(unique_msas) == 1 else [[aid] for aid in asym_ids]
            for grp in groups:
                unpaired_txt, paired_txt = msa_by_asym[grp[0]]
                p_entry: dict[str, Any] = {
                    "id": grp if len(grp) > 1 else grp[0],
                    "sequence": seq,
                    "templates": [],
                }
                if mods:
                    p_entry["modifications"] = [
                        {
                            "ptmType": str(m["modification"]).strip().upper().removeprefix("CCD_"),
                            "ptmPosition": int(m["position"]),
                        }
                        for m in mods
                    ]
                if unpaired_txt:
                    p_entry["unpairedMsa"] = unpaired_txt
                if paired_txt:
                    p_entry["pairedMsa"] = paired_txt
                af3_sequences.append({"protein": p_entry})

        elif entity_type in ("dna", "rna"):
            seq = str(entity["sequence"]).strip().upper()
            n_entry: dict[str, Any] = {
                "id": asym_ids if len(asym_ids) > 1 else asym_ids[0],
                "sequence": seq,
            }
            if mods:
                n_entry["modifications"] = [
                    {
                        "modificationType": str(m["modification"]).strip().upper().removeprefix("CCD_"),
                        "basePosition": int(m["position"]),
                    }
                    for m in mods
                ]
            af3_sequences.append({entity_type: n_entry})

        elif entity_type in ("ligand_ccd", "ion"):
            ccd_code = str(entity["ccd"]).strip().upper().removeprefix("CCD_")
            af3_sequences.append(
                {
                    "ligand": {
                        "id": asym_ids if len(asym_ids) > 1 else asym_ids[0],
                        "ccdCodes": [ccd_code],
                    }
                }
            )

        elif entity_type == "ligand_smiles":
            smiles = str(entity["smiles"]).strip()
            af3_sequences.append(
                {
                    "ligand": {
                        "id": asym_ids if len(asym_ids) > 1 else asym_ids[0],
                        "smiles": smiles,
                    }
                }
            )
        else:
            raise BioEmu2MappingError(f"unsupported entity_type for cf-bioemu2: {entity_type!r}")

    job: dict[str, Any] = {
        "name": bioemu2_target_storage_slug(str(snapshot["target_id"])),
        "modelSeeds": [int(seed)],
        "sequences": af3_sequences,
        "dialect": "alphafold3",
        "version": 1,
    }
    bonds: list[Any] = []
    for bond in snapshot.get("bonds") or []:
        left = bond["left"]
        right = bond["right"]
        bonds.append(
            [
                [source_to_asym[str(left["instance_id"])], int(left["position"]), str(left["atom"])],
                [source_to_asym[str(right["instance_id"])], int(right["position"]), str(right["atom"])],
            ]
        )
    if bonds:
        job["bondedAtomPairs"] = bonds

    cf_contacts: list[dict[str, Any]] = []
    for c in bioemu2_settings.get("contacts") or []:
        ca = str(c["chain_a"])
        cb = str(c["chain_b"])
        cf_contacts.append(
            {
                "token1": {"asym_id": source_to_asym.get(ca, ca), "res_id": int(c["residue_a"])},
                "token2": {"asym_id": source_to_asym.get(cb, cb), "res_id": int(c["residue_b"])},
                "max_distance": float(c["max_distance_angstrom"]),
            }
        )
    return job, cf_contacts


def _resolve_ccd_path(explicit: Path | None) -> Path | None:
    if explicit is not None and explicit.is_file():
        return explicit
    for cand in (
        Path("/protenix_weights/common/components.cif"),
        Path("/opendde_weights/common/components.cif"),
        Path("/weights/protenix/common/components.cif"),
    ):
        if cand.is_file():
            return cand
    return None


def _resolve_steering_table_path(
    weights_base: Path,
    explicit: Path | None = None,
) -> Path | None:
    """Locate a local BioEmu2 stereo_chemistry YAML for offline --steering=<path>."""
    if explicit is not None and explicit.is_file():
        return explicit.resolve()
    env_override = os.environ.get("BMS_CF_BIOEMU2_STEERING_TABLE", "").strip()
    if env_override:
        cand = Path(env_override)
        if cand.is_file():
            return cand.resolve()
    candidates = [
        weights_base / "af3am-bioemu2" / "stereo_chemistry.7846769.yaml",
        weights_base / "af3am-bioemu2" / "stereo_chemistry.yaml",
        Path("/cache/jit/bioemu2/stereo_chemistry.7846769.yaml"),
        Path.home() / ".cache" / "alphafold3" / "bioemu2" / "stereo_chemistry.7846769.yaml",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None



def _cif_token(value: str) -> str:
    text = str(value)
    if not text:
        return "."
    if any(ch.isspace() for ch in text) or text[0] in {"_", "#", "$", "[", "]"} or "'" in text or '"' in text:
        if '"' not in text:
            return f'"{text}"'
        if "'" not in text:
            return f"'{text}'"
    return text


def _build_snapshot_output_context(
    snapshot: Mapping[str, Any],
    *,
    bioemu2_settings: Mapping[str, Any],
) -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    _system_yaml, _audit, translation = snapshot_to_bioemu2_system(
        snapshot, bioemu2_settings=bioemu2_settings
    )
    source_to_asym: dict[str, str] = dict(translation["source_to_asym"])
    chain_output_map: dict[str, dict[str, str]] = {
        str(k): dict(v) for k, v in translation["chain_output_map"].items()
    }
    entity_type_by_asym: dict[str, str] = {}
    for entity in snapshot["entities"]:
        etype = str(entity["entity_type"])
        for inst_id in entity["ordered_instance_ids"]:
            entity_type_by_asym[source_to_asym[str(inst_id)]] = etype
    return chain_output_map, entity_type_by_asym


def _write_canonical_mmcif_from_cf_pdb(
    pdb_path: Path,
    cif_path: Path,
    *,
    chain_output_map: Mapping[str, Mapping[str, str]],
    entity_type_by_asym: Mapping[str, str],
    block_name: str,
) -> Path:
    """Convert a cf-bioemu2 PDB sample to canonical mmCIF with explicit label/auth/entity identity."""
    segments: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    with pdb_path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if line.startswith("ENDMDL"):
                break
            if line.startswith("TER"):
                if current:
                    segments.append(current)
                    current = []
                continue
            if not (line.startswith("ATOM  ") or line.startswith("HETATM")):
                continue
            record = line[0:6].strip().upper()
            atom_name = line[12:16].strip()
            altloc = line[16:17].strip() or "."
            resname = line[17:20].strip().upper()
            pdb_chain = line[21:22].strip()
            resseq = int(line[22:26].strip())
            icode = line[26:27].strip() or "?"
            x = float(line[30:38])
            y = float(line[38:46])
            z = float(line[46:54])
            occ_txt = line[54:60].strip() if len(line) >= 60 else ""
            bfac_txt = line[60:66].strip() if len(line) >= 66 else ""
            occ = float(occ_txt) if occ_txt else 1.0
            bfac = float(bfac_txt) if bfac_txt else 0.0
            elem = (line[76:78].strip() if len(line) >= 77 else "").upper()
            if not elem:
                alpha = "".join(ch for ch in atom_name if ch.isalpha()).upper()
                elem = alpha[:1] if alpha else "C"
            row = {
                "record": record,
                "atom_name": atom_name,
                "altloc": altloc,
                "resname": resname,
                "pdb_chain": pdb_chain,
                "resseq": resseq,
                "icode": icode,
                "x": x,
                "y": y,
                "z": z,
                "occ": occ,
                "bfac": bfac,
                "elem": elem,
            }
            if current and current[0]["pdb_chain"] != pdb_chain:
                segments.append(current)
                current = []
            current.append(row)
    if current:
        segments.append(current)
    if not segments:
        raise BioEmu2MappingError(f"cf-bioemu2 PDB contains no ATOM/HETATM records: {pdb_path}")

    ordered_asyms = list(chain_output_map.keys())
    all_single_char = all(len(k) == 1 for k in ordered_asyms)
    safe_block = "".join(ch if (ch.isalnum() or ch in {"_", "-"}) else "_" for ch in str(block_name or "bioemu2")) or "bioemu2"
    lines = [
        f"data_{safe_block}",
        "#",
        "loop_",
        "_atom_site.group_PDB",
        "_atom_site.id",
        "_atom_site.type_symbol",
        "_atom_site.label_atom_id",
        "_atom_site.label_alt_id",
        "_atom_site.label_comp_id",
        "_atom_site.label_asym_id",
        "_atom_site.label_entity_id",
        "_atom_site.label_seq_id",
        "_atom_site.pdbx_PDB_ins_code",
        "_atom_site.Cartn_x",
        "_atom_site.Cartn_y",
        "_atom_site.Cartn_z",
        "_atom_site.occupancy",
        "_atom_site.B_iso_or_equiv",
        "_atom_site.auth_seq_id",
        "_atom_site.auth_comp_id",
        "_atom_site.auth_asym_id",
        "_atom_site.auth_atom_id",
        "_atom_site.pdbx_PDB_model_num",
    ]
    atom_serial = 0
    for seg_idx, seg in enumerate(segments):
        pdb_chain = seg[0]["pdb_chain"]
        if all_single_char and pdb_chain in chain_output_map:
            asym_id = pdb_chain
        else:
            if seg_idx >= len(ordered_asyms):
                raise BioEmu2MappingError(
                    f"cf-bioemu2 PDB chain segment {seg_idx} ({pdb_chain!r}) exceeds snapshot chain count ({len(ordered_asyms)})"
                )
            asym_id = ordered_asyms[seg_idx]
        meta = chain_output_map[asym_id]
        is_polymer = entity_type_by_asym.get(asym_id, "protein") in {"protein", "dna", "rna"}
        label_entity_id = _cif_token(meta["output_entity_id"])
        label_asym_id = _cif_token(meta["output_label_asym_id"])
        auth_asym_id = _cif_token(meta["output_auth_asym_id"])
        for atom in seg:
            atom_serial += 1
            atom_tok = _cif_token(atom["atom_name"])
            comp_tok = _cif_token(atom["resname"])
            label_seq_tok = str(atom["resseq"]) if is_polymer else "."
            lines.append(
                " ".join(
                    (
                        atom["record"],
                        str(atom_serial),
                        _cif_token(atom["elem"]),
                        atom_tok,
                        _cif_token(atom["altloc"]),
                        comp_tok,
                        label_asym_id,
                        label_entity_id,
                        label_seq_tok,
                        _cif_token(atom["icode"]),
                        f"{atom['x']:.3f}",
                        f"{atom['y']:.3f}",
                        f"{atom['z']:.3f}",
                        f"{atom['occ']:.2f}",
                        f"{atom['bfac']:.2f}",
                        str(atom["resseq"]),
                        comp_tok,
                        auth_asym_id,
                        atom_tok,
                        "1",
                    )
                )
            )
    lines.append("#")
    cif_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cif_path.with_suffix(cif_path.suffix + ".tmp")
    tmp_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp_path, cif_path)
    return cif_path


def _sample_pdb_path(out_pdb: Path, flat_idx: int) -> Path:
    if flat_idx == 0:
        return out_pdb
    return out_pdb.with_name(f"{out_pdb.stem}_sample-{flat_idx}{out_pdb.suffix}")


def probe_bioemu2_physicality_checker() -> tuple[bool, list[str]]:
    """Check whether upstream BioEmu2 physicality checker dependencies are packaged here."""
    missing: list[str] = []
    for pkg in BIOEMU2_PHYSICALITY_CHECKER_REQUIRED_PACKAGES:
        try:
            spec = importlib.util.find_spec(pkg)
        except (ImportError, ValueError):
            spec = None
        if spec is None:
            missing.append(pkg)
    return (len(missing) == 0), missing


def _parse_pdb_all_atom_coords(pdb_path: Path) -> tuple[bool, np.ndarray | None, np.ndarray | None]:
    """Parse all-atom coordinates (N, 3) in Angstrom plus finite flag and CA coordinates (M, 3)."""
    all_coords: list[list[float]] = []
    ca_coords: list[list[float]] = []
    any_atom = False
    is_finite = True
    for line in pdb_path.read_text(encoding="utf-8", errors="replace").splitlines():
        rec = line[:6].strip()
        if rec not in ("ATOM", "HETATM"):
            continue
        any_atom = True
        try:
            x = float(line[30:38])
            y = float(line[38:46])
            z = float(line[46:54])
        except ValueError:
            is_finite = False
            all_coords.append([float("nan"), float("nan"), float("nan")])
            continue
        all_coords.append([x, y, z])
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            is_finite = False
        elif rec == "ATOM" and line[12:16].strip() == "CA":
            ca_coords.append([x, y, z])
    if not any_atom:
        return False, None, None
    all_arr = np.asarray(all_coords, dtype=np.float32)
    ca_arr = (np.asarray(ca_coords, dtype=np.float64) if (is_finite and ca_coords) else None)
    return is_finite, all_arr, ca_arr


def _parse_cif_all_atom_coords(cif_path: Path) -> tuple[bool, np.ndarray | None, np.ndarray | None]:
    """Parse finite mask, all-atom coords (Angstrom), and CA coords for an mmCIF frame (first model)."""
    lines = cif_path.read_text(encoding="utf-8", errors="replace").splitlines()
    idx = 0
    n = len(lines)
    while idx < n:
        if lines[idx].strip() == "loop_":
            idx += 1
            cols: list[str] = []
            while idx < n and lines[idx].strip().startswith("_"):
                cols.append(lines[idx].strip())
                idx += 1
            if any(c.startswith("_atom_site.") for c in cols):
                col_map = {c: pos for pos, c in enumerate(cols)}
                group_i = col_map.get("_atom_site.group_PDB")
                atom_i = col_map.get("_atom_site.label_atom_id", col_map.get("_atom_site.auth_atom_id"))
                x_i = col_map.get("_atom_site.Cartn_x")
                y_i = col_map.get("_atom_site.Cartn_y")
                z_i = col_map.get("_atom_site.Cartn_z")
                model_i = col_map.get("_atom_site.pdbx_PDB_model_num")
                if x_i is None or y_i is None or z_i is None:
                    return False, None, None
                first_model: str | None = None
                all_coords: list[list[float]] = []
                ca_coords: list[list[float]] = []
                is_finite = True
                while idx < n:
                    s = lines[idx].strip()
                    if not s or s.startswith("#") or s.startswith("_") or s == "loop_" or s.startswith("data_"):
                        break
                    row = _tokenize_cif_row(s)
                    if len(row) >= len(cols):
                        if model_i is not None:
                            if first_model is None:
                                first_model = row[model_i]
                            elif row[model_i] != first_model:
                                idx += 1
                                continue
                        try:
                            x, y, z = float(row[x_i]), float(row[y_i]), float(row[z_i])
                        except ValueError:
                            is_finite = False
                            all_coords.append([float("nan"), float("nan"), float("nan")])
                            idx += 1
                            continue
                        all_coords.append([x, y, z])
                        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                            is_finite = False
                        elif atom_i is not None and (group_i is None or row[group_i] == "ATOM") and row[atom_i] == "CA":
                            ca_coords.append([x, y, z])
                    idx += 1
                if not all_coords:
                    return False, None, None
                all_arr = np.asarray(all_coords, dtype=np.float32)
                ca_arr = (np.asarray(ca_coords, dtype=np.float64) if (is_finite and ca_coords) else None)
                return is_finite, all_arr, ca_arr
        idx += 1
    return False, None, None


def _parse_frame_coords(frame_path: Path) -> tuple[bool, np.ndarray | None, np.ndarray | None]:
    """Parse finite mask, all-atom coords (Angstrom), and CA coords for a PDB or mmCIF frame."""
    if frame_path.suffix.lower() in {".cif", ".mmcif"}:
        return _parse_cif_all_atom_coords(frame_path)
    return _parse_pdb_all_atom_coords(frame_path)


def _extract_cf_physicality_records(phys_report: Any, expected_frames: int) -> list[dict[str, Any]]:
    if isinstance(phys_report, list):
        records = list(phys_report)
    else:
        passed_seq = list(phys_report.passed)
        reasons_seq = list(phys_report.reasons)
        checked_flag = bool(getattr(phys_report, "checked", True))
        mode_val = str(getattr(phys_report, "mode", ""))
        if len(passed_seq) != len(reasons_seq):
            raise BioEmu2MappingError("physicality report passed/reasons length mismatch")
        records = []
        for frame_idx, (passed, reason) in enumerate(zip(passed_seq, reasons_seq)):
            if not checked_flag or mode_val == BIOEMU2_UNCHECKED_PHYSICALITY_MODE:
                status = "not_checked"
            else:
                status = "passed" if bool(passed) else "rejected"
            records.append({"frame": frame_idx, "status": status, "reason": reason})
    if len(records) != expected_frames:
        raise BioEmu2MappingError(
            f"physicality checker returned {len(records)} records != expected {expected_frames}"
        )
    return records


def _build_mdtraj_for_physicality(
    frame_paths: Sequence[Path],
    finite_mask: Sequence[bool],
    all_coords_list: Sequence[np.ndarray | None],
    system_yaml_path: Path | None,
) -> tuple[Any, Any | None]:
    """Construct an exact logical mdtraj.Trajectory (nm) + optional BioEmu2 system for check_physicality."""
    import mdtraj

    first_finite_idx = next((i for i, ok in enumerate(finite_mask) if ok), None)
    system = None
    if system_yaml_path is not None and system_yaml_path.is_file():
        from bioemu2 import load_system_and_contacts

        system, _contacts = load_system_and_contacts(system_yaml_path)

    if first_finite_idx is not None:
        ref_frame = mdtraj.load(str(frame_paths[first_finite_idx]))
        topology = system.topology if (system is not None and getattr(system, "topology", None) is not None and system.topology.n_atoms == ref_frame.n_atoms) else ref_frame.topology
        n_atoms = topology.n_atoms
    elif system is not None and getattr(system, "topology", None) is not None:
        topology = system.topology
        n_atoms = topology.n_atoms
    else:
        ref_frame = mdtraj.load(str(frame_paths[0]))
        topology = ref_frame.topology
        n_atoms = topology.n_atoms

    xyz_nm = np.full((len(frame_paths), n_atoms, 3), np.nan, dtype=np.float32)
    for idx, fpath in enumerate(frame_paths):
        if finite_mask[idx]:
            loaded = mdtraj.load(str(fpath))
            if loaded.n_atoms != n_atoms:
                raise BioEmu2MappingError(
                    f"frame {idx} atom count {loaded.n_atoms} != topology atom count {n_atoms}"
                )
            xyz_nm[idx] = np.asarray(loaded.xyz[0], dtype=np.float32)
        else:
            raw_ang = all_coords_list[idx]
            if raw_ang is not None and raw_ang.shape == (n_atoms, 3):
                xyz_nm[idx] = raw_ang / np.float32(10.0)
    return mdtraj.Trajectory(xyz=xyz_nm, topology=topology), system


def evaluate_cf_bioemu2_trajectory_physicality(
    *,
    frame_paths: Sequence[Path],
    expected_frames: int,
    phys_mode: str,
    run_dir: Path,
    system_yaml_path: Path | None = None,
    check_physicality_fn: Any | None = None,
) -> tuple[dict[str, Any], list[np.ndarray | None], float]:
    """Separate BioEmu2 native sampling from trajectory-boundary physicality checking.

    Validates every expected logical frame index 0..expected_frames-1 before any finite-only
    conversion, runs check_physicality(traj, phys_mode, system=system) when phys_mode != 'no_filter',
    preserves original -> finite storage -> retained row index mapping, and fails closed on missing
    frames, missing checker packages, or checker exceptions.
    """
    if len(frame_paths) != expected_frames:
        raise BioEmu2MappingError(
            f"cf-bioemu2 logical frame path count {len(frame_paths)} != expected {expected_frames}"
        )
    finite_mask: list[bool] = []
    all_coords_list: list[np.ndarray | None] = []
    ca_list: list[np.ndarray | None] = []
    for idx, fpath in enumerate(frame_paths):
        if not fpath.is_file():
            raise BioEmu2MappingError(f"cf-bioemu2 did not write expected frame {idx}: {fpath}")
        is_fin, all_arr, ca_arr = _parse_frame_coords(fpath)
        finite_mask.append(is_fin)
        all_coords_list.append(all_arr)
        ca_list.append(ca_arr)

    mode_norm = str(phys_mode or "").strip().lower()
    check_elapsed_s = 0.0
    if mode_norm == BIOEMU2_UNCHECKED_PHYSICALITY_MODE:
        raw_records = [{"frame": i, "status": "not_checked", "reason": None} for i in range(expected_frames)]
    else:
        if check_physicality_fn is None:
            checker_ok, missing_pkgs = probe_bioemu2_physicality_checker()
            if not checker_ok:
                raise BioEmu2MappingError(
                    f"cf-bioemu2 physicality_filter_mode={mode_norm!r} requires upstream checker packages "
                    f"missing from this image: {', '.join(missing_pkgs)}"
                )
            from bioemu2 import check_physicality as _upstream_check_physicality
            from bioemu2.physicality import PhysicalityFilterMode

            traj, system = _build_mdtraj_for_physicality(
                frame_paths, finite_mask, all_coords_list, system_yaml_path
            )
            t0 = time.perf_counter()
            try:
                phys_report = _upstream_check_physicality(traj, PhysicalityFilterMode(mode_norm), system=system)
            except BioEmu2MappingError:
                raise
            except Exception as exc:
                raise BioEmu2MappingError(f"BioEmu2 physicality checker failed: {exc}") from exc
            check_elapsed_s = time.perf_counter() - t0
        else:
            # Provide logical frame trajectory payload in exact original frame order + nm coords
            logical_xyz_nm = [
                (arr / np.float32(10.0) if arr is not None else None) for arr in all_coords_list
            ]
            logical_traj = types.SimpleNamespace(
                n_frames=expected_frames,
                frame_paths=list(frame_paths),
                finite_mask=list(finite_mask),
                xyz_nm=logical_xyz_nm,
                units="nm",
                system_yaml_path=system_yaml_path,
            )
            t0 = time.perf_counter()
            try:
                phys_report = check_physicality_fn(logical_traj, mode_norm, system=system_yaml_path)
            except BioEmu2MappingError:
                raise
            except Exception as exc:
                raise BioEmu2MappingError(f"BioEmu2 physicality checker failed: {exc}") from exc
            check_elapsed_s = time.perf_counter() - t0
        raw_records = _extract_cf_physicality_records(phys_report, expected_frames)

    try:
        boundary = build_bioemu2_trajectory_frame_boundary(
            expected_frames=expected_frames,
            finite_mask=finite_mask,
            raw_physicality_records=raw_records,
            physicality_filter_mode=mode_norm,
        )
    except BioEmu2ContractError as exc:
        raise BioEmu2MappingError(str(exc)) from exc

    run_dir.mkdir(parents=True, exist_ok=True)
    # Persist physicality.json whenever checked OR whenever a nonfinite frame requires explicit rejection record.
    if mode_norm != BIOEMU2_UNCHECKED_PHYSICALITY_MODE or boundary["nonfinite_frame_indices"]:
        _atomic_json(run_dir / "physicality.json", boundary["physicality_records"])
    if boundary["nonfinite_frame_indices"]:
        _atomic_json(run_dir / "xtc_frame_map.json", boundary["xtc_frame_map"])
    return boundary, ca_list, check_elapsed_s


def build_cf_bioemu2_serve_server_cmd(
    *,
    cf_bioemu2_bin: str,
    weights_model_dir: Path,
    serve_dir: Path,
    exact: bool = False,
    no_fp8: bool = False,
) -> list[str]:
    """Build single-GPU resident `cf-bioemu2 --serve=<dir>` command on :ro weights."""
    cmd = [
        cf_bioemu2_bin,
        "-",
        f"--weights={weights_model_dir}",
    ]
    if exact:
        cmd.append("--exact")
    elif no_fp8:
        cmd.append("--no-fp8")
    cmd.append(f"--serve={serve_dir}")
    return cmd


def _assert_no_pytorch_partial_resume_artifacts(partial_root: Path) -> None:
    """Refuse to silently discard or overwrite PyTorch partial/RNG resume artifacts."""
    if not partial_root.exists():
        return
    for pattern in ("*.rng.pt", "*.npy", "*.done"):
        found = next(partial_root.rglob(pattern), None)
        if found is not None:
            raise BioEmu2MappingError(
                f"partial_dir contains PyTorch partial/RNG resume artifact ({found.name}); "
                "route resumed BioEmu2 runs to PyTorch instead of colabfold_cuda"
            )


def _verify_or_write_cf_partial_fingerprint(run_partial_dir: Path, fingerprint: Mapping[str, Any]) -> None:
    run_partial_dir.mkdir(parents=True, exist_ok=True)
    fp_path = run_partial_dir / "run_fingerprint.json"
    expected_bytes = canonical_json_bytes(dict(fingerprint))
    if fp_path.is_file():
        existing_bytes = fp_path.read_bytes()
        if existing_bytes != expected_bytes:
            raise BioEmu2MappingError(
                f"partial_dir checkpoint fingerprint mismatch in {run_partial_dir}; refusing mixed resume"
            )
        return
    tmp = run_partial_dir / "run_fingerprint.json.tmp"
    tmp.write_bytes(expected_bytes)
    os.replace(tmp, fp_path)


def _try_restore_cf_partial_seed(
    run_partial_dir: Path,
    out_pdb: Path,
    expected_count: int,
    fingerprint: Mapping[str, Any],
) -> bool:
    _verify_or_write_cf_partial_fingerprint(run_partial_dir, fingerprint)
    done_path = run_partial_dir / "cf_seed_done.json"
    if not done_path.is_file():
        return False
    doc = json.loads(done_path.read_text(encoding="utf-8"))
    files = doc.get("files")
    if not isinstance(files, list) or len(files) != expected_count:
        raise BioEmu2MappingError(f"corrupt partial_dir resume marker in {run_partial_dir}")
    restored: list[tuple[Path, Path]] = []
    for idx, entry in enumerate(files):
        cached = run_partial_dir / str(entry["name"])
        if not cached.is_file():
            raise BioEmu2MappingError(f"missing cached partial frame {cached} in {run_partial_dir}")
        obs_sha, _, _ = measure_pinned_file(cached)
        if obs_sha != entry["sha256"]:
            raise BioEmu2MappingError(f"partial_dir frame digest mismatch for {cached}")
        restored.append((cached, _sample_pdb_path(out_pdb, idx)))
    for src, dst in restored:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    return True


def _save_cf_partial_seed(
    run_partial_dir: Path,
    out_pdb: Path,
    expected_count: int,
    fingerprint: Mapping[str, Any],
) -> None:
    _verify_or_write_cf_partial_fingerprint(run_partial_dir, fingerprint)
    entries: list[dict[str, Any]] = []
    for idx in range(expected_count):
        src = _sample_pdb_path(out_pdb, idx)
        if not src.is_file():
            return
        dst = run_partial_dir / src.name
        tmp = run_partial_dir / f"{src.name}.tmp"
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)
        sha, nbytes, _ = measure_pinned_file(dst)
        entries.append({"name": dst.name, "sha256": sha, "bytes": nbytes})
    _atomic_json(run_partial_dir / "cf_seed_done.json", {"schema_version": 1, "files": entries})


def run_cf_bioemu2_conformational_mapping(
    *,
    preflight_dir: Path,
    cf_weights_root: Path,
    out_dir: Path,
    partial_dir: Path | None = None,
    ccd_path: Path | None = None,
    image_receipt_path: Path | None = None,
    runtime_image_path: Path | None = None,
    provenance_path: Path = DEFAULT_PROVENANCE_PATH,
    featurise_bin: str = "bioemu2-featurise",
    cf_bioemu2_bin: str = "cf-bioemu2",
    command_argv: list[str] | None = None,
    use_serve: bool | None = False,
    serve_startup_timeout: float = 120.0,
    serve_job_timeout: float = 3600.0,
    serve_prefetch: int = 1,
    steering_table_path: Path | None = None,
    check_physicality_fn: Any | None = None,
) -> dict[str, Any]:
    """Execute direct two-stage bioemu2-featurise + cf-bioemu2 on :ro weights and emit CM artifacts."""
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    hf_offline = os.environ.get("HF_HUB_OFFLINE") == "1"
    tf_offline = os.environ.get("TRANSFORMERS_OFFLINE") == "1"
    started_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    preflight = preflight_dir.resolve(strict=True)
    request = json.loads((preflight / "request" / "cm_request_v1.json").read_text(encoding="utf-8"))
    snapshots = json.loads((preflight / "request" / "cm_complex_snapshots_v1.json").read_text(encoding="utf-8"))
    exec_receipt_path = preflight / "cm_bioemu2_execution_snapshot_v1.json"
    exec_receipt_bytes = exec_receipt_path.read_bytes()
    exec_receipt = json.loads(exec_receipt_bytes.decode("utf-8"))
    if str(exec_receipt.get("runtime_backend") or "").strip().lower() != "colabfold_cuda":
        raise BioEmu2MappingError("execution snapshot receipt is not sealed for colabfold_cuda")

    if not provenance_path.is_file():
        raise BioEmu2MappingError(f"colabfold_cuda BUILD_PROVENANCE.json missing at {provenance_path}")
    build_provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
    validate_colabfold_cuda_build_provenance(build_provenance)

    bioemu2_settings = normalize_cm_bioemu2_settings(request.get("bioemu2"))
    phys_mode_norm = str(bioemu2_settings.get("physicality_filter_mode") or "").strip().lower()
    if phys_mode_norm != BIOEMU2_UNCHECKED_PHYSICALITY_MODE and check_physicality_fn is None:
        checker_ok, missing_pkgs = probe_bioemu2_physicality_checker()
        if not checker_ok:
            raise BioEmu2MappingError(
                f"cf-bioemu2 physicality_filter_mode={phys_mode_norm!r} requires upstream checker packages "
                f"missing from this image: {', '.join(missing_pkgs)}"
            )
    is_propagation = is_bioemu2_propagation_settings(bioemu2_settings)
    propagation_cfg = bioemu2_settings["propagation"] if is_propagation else None
    propagation_mode = str(propagation_cfg["propagation_mode"]) if propagation_cfg is not None else None
    sampler_preset = str(bioemu2_settings.get("sampler_preset") or "default").strip().lower()
    if is_propagation and sampler_preset not in ("default", "edm", ""):
        raise BioEmu2MappingError(f"cf-bioemu2 propagation only supports plain edm sampler, got {sampler_preset!r}")
    if sampler_preset not in _SAMPLER_PRESET_MAP:
        raise BioEmu2MappingError(
            f"unsupported cf-bioemu2 sampler_preset {sampler_preset!r}; expected one of {sorted(_SAMPLER_PRESET_MAP)}"
        )
    cf_sampler = _SAMPLER_PRESET_MAP[sampler_preset]
    num_steps = int(bioemu2_settings["num_steps"])
    if num_steps < BIOEMU2_CF_MIN_NUM_STEPS:
        raise BioEmu2MappingError(
            f"cf-bioemu2 requires num_steps >= {BIOEMU2_CF_MIN_NUM_STEPS}, got {num_steps}; "
            "route single-step requests to PyTorch rather than coercing steps"
        )
    batch_size = int(bioemu2_settings.get("batch_size", 4))
    samples_per_seed_req = int(request["samples_per_seed"])
    if batch_size < samples_per_seed_req:
        raise BioEmu2MappingError(
            f"cf-bioemu2 cannot honor chunked batch_size={batch_size} < samples_per_seed={samples_per_seed_req}; "
            "route to PyTorch"
        )
    precision = str(bioemu2_settings.get("precision") or "bf16-mixed").strip().lower()
    matmul_precision = str(bioemu2_settings.get("matmul_precision") or "high").strip().lower()
    cf_exact = precision == "32-true"
    cf_no_fp8 = (not cf_exact) and matmul_precision == "highest"
    cf_precision_flags: list[str] = []
    if cf_exact:
        cf_precision_flags.append("--exact")
    elif cf_no_fp8:
        cf_precision_flags.append("--no-fp8")
    allow_resident_server = (not cf_exact) and (not cf_no_fp8)
    sampling_mode = str(bioemu2_settings.get("mode") or "equilibrium").strip().lower()
    if sampling_mode not in ("equilibrium", "structure"):
        sampling_mode = "equilibrium"

    resolved_partial_dir: Path | None = partial_dir.resolve() if partial_dir is not None else None
    if resolved_partial_dir is not None:
        _assert_no_pytorch_partial_resume_artifacts(resolved_partial_dir)

    # Verify read-only weights logically (ZERO copy) against both execution receipt and runtime registry
    weights_base = cf_weights_root.resolve(strict=True)
    blob_rel = str(
        exec_receipt.get("checkpoint", {}).get("snapshot_path") or COLABFOLD_CUDA_BIOEMU2_BLOB_RELPATH
    )
    blob_path = weights_base / Path(*PurePosixPath(blob_rel).parts)
    raw_done = Path(f"{blob_path}.raw") / "done"
    if not blob_path.is_file() or not raw_done.is_file():
        raise BioEmu2MappingError(f"read-only colabfold_cuda BioEmu2 weights incomplete at {blob_path}")
    ckpt_sha, ckpt_bytes, _ = measure_pinned_file(blob_path, immutable=True, resolve_source=False)
    expected_ckpt_sha = exec_receipt.get("checkpoint", {}).get("verified_snapshot", {}).get("sha256")
    if expected_ckpt_sha and ckpt_sha != expected_ckpt_sha:
        raise BioEmu2MappingError(
            f"colabfold_cuda BioEmu2 blob SHA256 mismatch: expected {expected_ckpt_sha}, observed {ckpt_sha}"
        )
    reg_file = preflight / "request" / "cm_runtime_registry_v1.json"
    if reg_file.is_file():
        reg_doc = json.loads(reg_file.read_text(encoding="utf-8"))
        reg_backend = str(reg_doc.get("runtime_backend") or "pytorch").strip().lower()
        if reg_backend != "colabfold_cuda":
            raise BioEmu2MappingError(
                f"refusing colabfold_cuda BioEmu2 execution against non-colabfold_cuda registry ({reg_backend!r})"
            )
        reg_sha = reg_doc.get("expected_checkpoint_sha256") or reg_doc.get("checkpoint_sha256")
        if reg_sha and ckpt_sha != reg_sha:
            raise BioEmu2MappingError(
                f"colabfold_cuda BioEmu2 registry checkpoint SHA256 mismatch: expected {reg_sha}, observed {ckpt_sha}"
            )
        reg_rel = str(reg_doc.get("checkpoint_relative_path") or "").strip()
        if reg_rel and reg_rel != blob_rel:
            raise BioEmu2MappingError(
                f"colabfold_cuda BioEmu2 registry checkpoint path mismatch: expected {reg_rel}, observed {blob_rel}"
            )
    weights_model_dir = blob_path.parent

    out_root = out_dir.resolve()
    runtime_dir = out_root / "runtime"
    runs_root = out_root / "runs"
    scratch_root = out_root / ".cf_bioemu2_scratch"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    runs_root.mkdir(parents=True, exist_ok=True)
    scratch_root.mkdir(parents=True, exist_ok=True)
    ccd_cache = scratch_root / "ccd_cache"
    ccd_cache.mkdir(parents=True, exist_ok=True)
    resolved_ccd = _resolve_ccd_path(ccd_path)
    resolved_steering_table = (
        _resolve_steering_table_path(weights_base, steering_table_path)
        if cf_sampler != "edm"
        else None
    )

    msa_plan_path = preflight / "msa_plan.json"
    msa_plan = json.loads(msa_plan_path.read_text(encoding="utf-8")) if msa_plan_path.is_file() else {}
    msa_targets = msa_plan.get("targets", {}) if isinstance(msa_plan, Mapping) else {}
    x0_plan_path = preflight / "x0_plan.json"
    x0_plan = json.loads(x0_plan_path.read_text(encoding="utf-8")) if x0_plan_path.is_file() else {}

    bundle = build_bioemu2_runtime_bundle(request, snapshots)
    snap_by_target = {str(s["target_id"]): s for s in snapshots}
    ordered_targets = sorted(request["targets"], key=lambda item: int(item["target_order"]))
    ordered_seeds = [int(s) for s in request["ordered_seeds"]]
    samples_per_seed = int(request["samples_per_seed"])
    if use_serve is None:
        if not is_propagation:
            total_cf_runs = len(ordered_targets) * len(ordered_seeds)
        else:
            prop_x0_count = len(list((propagation_cfg or {}).get("x0_sources") or []))
            total_cf_runs = prop_x0_count * len(ordered_seeds)
        effective_use_serve = total_cf_runs > 1
        if not effective_use_serve and total_cf_runs >= 1 and allow_resident_server:
            try:
                from cf_serve_batch import has_compatible_resident_server

                effective_use_serve = has_compatible_resident_server(
                    family="bioemu2",
                    weights_bundle_id=weights_model_dir.name,
                    no_fp8=cf_no_fp8,
                    gpu_count=1,
                )
            except ImportError:
                pass
    else:
        effective_use_serve = bool(use_serve)

    # Emit standard runtime metadata files
    _atomic_json(runtime_dir / "config.json", bioemu2_settings)
    _atomic_json(runtime_dir / "feature-policy.json", dict(request["feature_policy"]))
    _atomic_json(
        runtime_dir / "composition-audit.json",
        {
            "schema_name": "cm_bioemu2_composition_audit",
            "schema_version": 1,
            "targets": list(bundle["composition_audits"]),
        },
    )
    _atomic_json(
        runtime_dir / "coordinate-context.json",
        dict(bundle["coordinate_context"]),
    )
    _atomic_json(
        runtime_dir / "msa-record.json",
        {
            "kind": "msa_features",
            "protein_msa_enabled": bool(bioemu2_protein_msa_enabled(request["feature_policy"])),
            "status": "enabled" if bioemu2_protein_msa_enabled(request["feature_policy"]) else "disabled",
            "msa_plan": msa_plan,
        },
    )
    shutil.copyfile(exec_receipt_path, runtime_dir / "execution-snapshot-receipt.json")
    if image_receipt_path is not None and image_receipt_path.is_file():
        shutil.copyfile(image_receipt_path, runtime_dir / "runtime-image-receipt.json")

    ledger_rows: list[dict[str, Any]] = []
    pairwise_ids: list[str] = []
    pairwise_cas: list[np.ndarray] = []
    rollout_entries: list[dict[str, Any]] = []
    executed_commands: list[str] = list(command_argv or [Path(__file__).name])
    sampling_seconds = 0.0
    physicality_check_seconds = 0.0

    def _featurise_eq_target(target: Mapping[str, Any]) -> dict[str, Any]:
        target_id = str(target["target_id"])
        slug = bioemu2_target_storage_slug(target_id)
        snapshot = snap_by_target[target_id]
        af3_job, cf_contacts = _build_af3_job_from_snapshot(
            snapshot,
            bioemu2_settings=bioemu2_settings,
            seed=ordered_seeds[0],
            preflight_dir=preflight,
            target_msa_plan=msa_targets.get(target_id),
        )
        job_file = scratch_root / f"{slug}_job.json"
        job_file.write_text(json.dumps(af3_job, indent=2), encoding="utf-8")
        contacts_file: Path | None = None
        if cf_contacts:
            contacts_file = scratch_root / f"{slug}_contacts.json"
            contacts_file.write_text(json.dumps(cf_contacts, indent=2), encoding="utf-8")

        work_dir = scratch_root / f"{slug}_featurised"
        work_dir.mkdir(parents=True, exist_ok=True)
        feat_cmd = [
            featurise_bin,
            str(work_dir),
            "--no-weights",
            f"--job={job_file}",
            f"--mode={sampling_mode}",
            f"--ccd-dir={ccd_cache}",
        ]
        if contacts_file is not None:
            feat_cmd.append(f"--contacts={contacts_file}")
        if resolved_ccd is not None:
            feat_cmd.append(f"--ccd={resolved_ccd}")
        if cf_sampler != "edm":
            if resolved_steering_table is not None:
                feat_cmd.append(f"--steering={resolved_steering_table}")
            else:
                feat_cmd.append("--steering")
        feat_proc = subprocess.run(feat_cmd, check=False, capture_output=True, text=True)
        if feat_proc.returncode != 0:
            raise BioEmu2MappingError(
                f"bioemu2-featurise failed (exit {feat_proc.returncode}) for {target_id}: {feat_proc.stderr[-1000:]}"
            )
        seed_runs: list[tuple[int, Path, Path, list[str]]] = []
        for seed in ordered_seeds:
            run_dir = runs_root / slug / f"seed_{seed}"
            run_dir.mkdir(parents=True, exist_ok=True)
            out_pdb = run_dir / "cf_bioemu2.pdb"
            flags = [
                f"--samples={samples_per_seed}",
                f"--steps={num_steps}",
                f"--seed={seed}",
                "--passes=4",
                f"--sampler={cf_sampler}",
                f"--out={out_pdb}",
            ]
            seed_runs.append((seed, run_dir, out_pdb, flags))
        return {
            "target_id": target_id,
            "slug": slug,
            "work_dir": work_dir,
            "seed_runs": seed_runs,
        }

    def _record_eq_seed_outputs(target_id: str, seed: int, run_dir: Path, out_pdb: Path) -> None:
        nonlocal physicality_check_seconds
        run_dir_rel = run_dir.relative_to(out_root).as_posix()
        chain_output_map, entity_type_by_asym = _build_snapshot_output_context(
            snap_by_target[target_id], bioemu2_settings=bioemu2_settings
        )
        block_slug = bioemu2_target_storage_slug(target_id)
        frame_paths = [_sample_pdb_path(out_pdb, i) for i in range(samples_per_seed)]
        sys_yaml = preflight / "targets" / block_slug / "system.yaml"
        boundary, ca_list, check_elapsed = evaluate_cf_bioemu2_trajectory_physicality(
            frame_paths=frame_paths,
            expected_frames=samples_per_seed,
            phys_mode=phys_mode_norm,
            run_dir=run_dir,
            system_yaml_path=sys_yaml if sys_yaml.is_file() else None,
            check_physicality_fn=check_physicality_fn,
        )
        physicality_check_seconds += check_elapsed
        for sample_idx in range(samples_per_seed):
            sample_path = frame_paths[sample_idx]
            coords = {
                "backend": BIOEMU2_BACKEND,
                "target_id": target_id,
                "ordered_seed": seed,
                "sample_index": sample_idx,
            }
            cid = bioemu2_candidate_id(coords)
            phys_meta = boundary["candidate_physicality_by_frame"][sample_idx]
            is_finite = boundary["finite_mask"][sample_idx]
            ca_arr = ca_list[sample_idx]
            if not is_finite:
                ledger_rows.append(
                    {
                        "candidate_id": cid,
                        "coordinates": coords,
                        "run_dir": run_dir_rel,
                        "frame_index": sample_idx,
                        "physicality": phys_meta,
                        "nonfinite_omitted": True,
                        "artifacts": [],
                    }
                )
                continue
            sample_cif = _write_canonical_mmcif_from_cf_pdb(
                sample_path,
                sample_path.with_suffix(".cif"),
                chain_output_map=chain_output_map,
                entity_type_by_asym=entity_type_by_asym,
                block_name=f"{block_slug}_s{seed}_i{sample_idx}",
            )
            sha, nbytes, _ = measure_pinned_file(sample_cif)
            rel_cif = sample_cif.relative_to(out_root).as_posix()
            ledger_rows.append(
                {
                    "candidate_id": cid,
                    "coordinates": coords,
                    "run_dir": run_dir_rel,
                    "frame_index": sample_idx,
                    "physicality": phys_meta,
                    "nonfinite_omitted": False,
                    "artifacts": [
                        {
                            "semantic_role": "authoritative_cif",
                            "relative_path": rel_cif,
                            "sha256": sha,
                            "bytes": nbytes,
                        }
                    ],
                }
            )
            if ca_arr is not None:
                pairwise_ids.append(cid)
                pairwise_cas.append(ca_arr)

    try:
        def _eq_partial_fp(target_id: str, seed: int) -> dict[str, Any]:
            return {
                "fingerprint_version": 1,
                "runtime_backend": "colabfold_cuda",
                "target_id": target_id,
                "seed": int(seed),
                "checkpoint_sha256": ckpt_sha,
                "mode": sampling_mode,
                "sampling_kind": "equilibrium",
                "sampler_preset": sampler_preset,
                "num_steps": num_steps,
                "batch_size": batch_size,
                "precision": precision,
                "matmul_precision": matmul_precision,
                "samples_per_seed": samples_per_seed,
                "contacts": list(bioemu2_settings.get("contacts") or []),
                "msa_plan_sha256": canonical_sha256({"mode": msa_plan.get("mode"), "target": msa_targets.get(target_id)}),
            }

        if not is_propagation:
            if effective_use_serve:
                from cf_serve_batch import PreparedServeJob, ServeSubJob, run_pipelined_batch

                serve_dir = scratch_root / "serve_queue"
                serve_dir.mkdir(parents=True, exist_ok=True)
                server_cmd = build_cf_bioemu2_serve_server_cmd(
                    cf_bioemu2_bin=cf_bioemu2_bin,
                    weights_model_dir=weights_model_dir,
                    serve_dir=serve_dir,
                    exact=cf_exact,
                    no_fp8=cf_no_fp8,
                )

                def _eq_feat(target: Mapping[str, Any]) -> PreparedServeJob:
                    prep = _featurise_eq_target(target)
                    pending_subjobs: list[ServeSubJob] = []
                    restored_seeds: list[tuple[int, Path, Path]] = []
                    for seed, run_dir, out_pdb, flags in prep["seed_runs"]:
                        if resolved_partial_dir is not None:
                            sp_dir = resolved_partial_dir / prep["slug"] / f"seed_{seed}"
                            if _try_restore_cf_partial_seed(sp_dir, out_pdb, samples_per_seed, _eq_partial_fp(prep["target_id"], seed)):
                                restored_seeds.append((seed, run_dir, out_pdb))
                                continue
                        pending_subjobs.append(ServeSubJob(flags=flags, meta=(seed, run_dir, out_pdb)))
                    prep["restored_seeds"] = restored_seeds
                    return PreparedServeJob(
                        featurised_dir=prep["work_dir"],
                        subjobs=pending_subjobs,
                        cleanup_dirs=[prep["work_dir"]],
                        context=prep,
                    )

                def _eq_fin(
                    _target: Mapping[str, Any],
                    prepared: PreparedServeJob,
                    exit_code: int,
                    log_text: str,
                ) -> None:
                    prep = prepared.context
                    if exit_code != 0:
                        raise BioEmu2MappingError(
                            f"cf-bioemu2 --serve failed (exit {exit_code}) for {prep['target_id']}: {log_text[-1000:]}"
                        )
                    ran_by_seed: dict[int, tuple[Path, Path]] = {}
                    for subjob, _rc, _log in prepared.subjob_results:
                        seed, run_dir, out_pdb = subjob.meta
                        ran_by_seed[seed] = (run_dir, out_pdb)
                        if resolved_partial_dir is not None:
                            sp_dir = resolved_partial_dir / prep["slug"] / f"seed_{seed}"
                            _save_cf_partial_seed(sp_dir, out_pdb, samples_per_seed, _eq_partial_fp(prep["target_id"], seed))
                    for seed, run_dir, out_pdb, _flags in prep["seed_runs"]:
                        _record_eq_seed_outputs(prep["target_id"], seed, run_dir, out_pdb)

                t_samp0 = time.perf_counter()
                run_pipelined_batch(
                    server_cmd,
                    ordered_targets,
                    _eq_feat,
                    _eq_fin,
                    serve_dir=serve_dir,
                    startup_timeout=serve_startup_timeout,
                    job_timeout=serve_job_timeout,
                    prefetch=serve_prefetch,
                    fail_fast=True,
                    gpus=1,
                    resident_family="bioemu2" if allow_resident_server else None,
                    resident_bundle_id=weights_model_dir.name,
                    resident_no_fp8=cf_no_fp8,
                    allow_resident=allow_resident_server,
                )
                sampling_seconds += max(0.0, (time.perf_counter() - t_samp0) - physicality_check_seconds)
            else:
                for target in ordered_targets:
                    prep = _featurise_eq_target(target)
                    for seed, run_dir, out_pdb, flags in prep["seed_runs"]:
                        sp_dir = (resolved_partial_dir / prep["slug"] / f"seed_{seed}") if resolved_partial_dir is not None else None
                        fp = _eq_partial_fp(prep["target_id"], seed) if sp_dir is not None else None
                        if sp_dir is not None and fp is not None and _try_restore_cf_partial_seed(sp_dir, out_pdb, samples_per_seed, fp):
                            _record_eq_seed_outputs(prep["target_id"], seed, run_dir, out_pdb)
                            continue
                        run_cmd = [
                            cf_bioemu2_bin,
                            str(prep["work_dir"]),
                            f"--weights={weights_model_dir}",
                            *cf_precision_flags,
                            *flags,
                        ]
                        t_samp0 = time.perf_counter()
                        run_proc = subprocess.run(run_cmd, check=False, capture_output=True, text=True)
                        sampling_seconds += time.perf_counter() - t_samp0
                        if run_proc.returncode != 0:
                            raise BioEmu2MappingError(
                                f"cf-bioemu2 failed (exit {run_proc.returncode}) for {prep['target_id']} seed {seed}: {run_proc.stderr[-1000:]}"
                            )
                        if sp_dir is not None and fp is not None:
                            _save_cf_partial_seed(sp_dir, out_pdb, samples_per_seed, fp)
                        _record_eq_seed_outputs(prep["target_id"], seed, run_dir, out_pdb)
        else:
            assert propagation_cfg is not None
            target = ordered_targets[0]
            target_id = str(target["target_id"])
            slug = bioemu2_target_storage_slug(target_id)
            snapshot = snap_by_target[target_id]
            lag_time_ns = float(propagation_cfg["lag_time_ns"])
            rollout_steps = int(propagation_cfg["rollout_steps"]) if propagation_mode == "rollout" else 1
            x0_sources = list(propagation_cfg.get("x0_sources") or [])
            x0_plan_sources = x0_plan.get("sources") if isinstance(x0_plan, Mapping) else []
            x0_snapshot_by_idx = {
                int(entry["x0_index"]): preflight / Path(*PurePosixPath(str(entry["snapshot_path"])).parts)
                for entry in x0_plan_sources
                if isinstance(entry, Mapping) and "x0_index" in entry and "snapshot_path" in entry
            }

            af3_job, cf_contacts = _build_af3_job_from_snapshot(
                snapshot,
                bioemu2_settings=bioemu2_settings,
                seed=ordered_seeds[0],
                preflight_dir=preflight,
                target_msa_plan=msa_targets.get(target_id),
            )
            job_file = scratch_root / f"{slug}_prop_job.json"
            job_file.write_text(json.dumps(af3_job, indent=2), encoding="utf-8")
            contacts_file = None
            if cf_contacts:
                contacts_file = scratch_root / f"{slug}_prop_contacts.json"
                contacts_file.write_text(json.dumps(cf_contacts, indent=2), encoding="utf-8")

            def _featurise_prop_x0(x0: Mapping[str, Any]) -> dict[str, Any]:
                x0_index = int(x0["x0_index"])
                x0_sha = str(x0["content_sha256"])
                x0_cid = x0.get("x0_candidate_id")
                x0_path = x0_snapshot_by_idx.get(x0_index)
                if x0_path is None or not x0_path.is_file():
                    x0_path = preflight / "x0" / f"x0_{x0_index}.cif"
                if not x0_path.is_file():
                    raise BioEmu2MappingError(f"staged x0 structure missing for x0_index={x0_index}: {x0_path}")
                x0_ca = _parse_cif_ca(x0_path) if x0_path.suffix.lower() in (".cif", ".mmcif") else _parse_pdb_coords_and_ca(x0_path)[1]

                work_dir = scratch_root / f"{slug}_x0_{x0_index}_featurised"
                work_dir.mkdir(parents=True, exist_ok=True)
                feat_cmd = [
                    featurise_bin,
                    str(work_dir),
                    "--no-weights",
                    f"--job={job_file}",
                    f"--propagate-from={x0_path}",
                    f"--lag-ns={lag_time_ns}",
                    f"--propagation-steps={rollout_steps}",
                    f"--ccd-dir={ccd_cache}",
                ]
                if contacts_file is not None:
                    feat_cmd.append(f"--contacts={contacts_file}")
                if resolved_ccd is not None:
                    feat_cmd.append(f"--ccd={resolved_ccd}")
                feat_proc = subprocess.run(feat_cmd, check=False, capture_output=True, text=True)
                if feat_proc.returncode != 0:
                    raise BioEmu2MappingError(
                        f"bioemu2-featurise propagation failed (exit {feat_proc.returncode}) for x0_{x0_index}: {feat_proc.stderr[-1000:]}"
                    )
                seed_runs: list[tuple[int, Path, Path, list[str]]] = []
                for seed in ordered_seeds:
                    run_dir = runs_root / slug / f"x0_{x0_index}" / f"seed_{seed}"
                    run_dir.mkdir(parents=True, exist_ok=True)
                    out_pdb = run_dir / "cf_bioemu2_prop.pdb"
                    flags = [
                        f"--samples={samples_per_seed}",
                        f"--steps={num_steps}",
                        f"--seed={seed}",
                        "--passes=4",
                        "--sampler=edm",
                        f"--out={out_pdb}",
                    ]
                    seed_runs.append((seed, run_dir, out_pdb, flags))
                return {
                    "x0_index": x0_index,
                    "x0_sha": x0_sha,
                    "x0_cid": x0_cid,
                    "x0_path": x0_path,
                    "x0_ca": x0_ca,
                    "work_dir": work_dir,
                    "seed_runs": seed_runs,
                }

            prop_chain_output_map, prop_entity_type_by_asym = _build_snapshot_output_context(
                snapshot, bioemu2_settings=bioemu2_settings
            )

            def _record_prop_seed_outputs(x0_ctx: dict[str, Any], seed: int, run_dir: Path, out_pdb: Path) -> None:
                nonlocal physicality_check_seconds
                x0_index = x0_ctx["x0_index"]
                x0_sha = x0_ctx["x0_sha"]
                x0_cid = x0_ctx["x0_cid"]
                x0_path = x0_ctx["x0_path"]
                x0_ca = x0_ctx["x0_ca"]
                sys_yaml = preflight / "targets" / slug / "system.yaml"
                sys_yaml_arg = sys_yaml if sys_yaml.is_file() else None

                if propagation_mode == "endpoints":
                    run_dir_rel = run_dir.relative_to(out_root).as_posix()
                    frame_paths = [_sample_pdb_path(out_pdb, i) for i in range(samples_per_seed)]
                    boundary, ca_list, check_elapsed = evaluate_cf_bioemu2_trajectory_physicality(
                        frame_paths=frame_paths,
                        expected_frames=samples_per_seed,
                        phys_mode=phys_mode_norm,
                        run_dir=run_dir,
                        system_yaml_path=sys_yaml_arg,
                        check_physicality_fn=check_physicality_fn,
                    )
                    physicality_check_seconds += check_elapsed
                    for sample_idx in range(samples_per_seed):
                        sample_path = frame_paths[sample_idx]
                        coords = {
                            "backend": BIOEMU2_BACKEND,
                            "target_id": target_id,
                            "ordered_seed": seed,
                            "sample_index": sample_idx,
                            "sampling_kind": "propagation",
                            "propagation_mode": "endpoints",
                            "x0_index": x0_index,
                            "x0_source_sha256": x0_sha,
                            "x0_candidate_id": x0_cid,
                            "lag_time_ns": lag_time_ns,
                            "step_index": 1,
                            "time_ns": lag_time_ns,
                        }
                        cid = bioemu2_candidate_id(coords)
                        phys_meta = boundary["candidate_physicality_by_frame"][sample_idx]
                        is_finite = boundary["finite_mask"][sample_idx]
                        ca_arr = ca_list[sample_idx]
                        if not is_finite:
                            ledger_rows.append(
                                {
                                    "candidate_id": cid,
                                    "coordinates": coords,
                                    "run_dir": run_dir_rel,
                                    "frame_index": sample_idx,
                                    "physicality": phys_meta,
                                    "nonfinite_omitted": True,
                                    "artifacts": [],
                                }
                            )
                            continue
                        sample_cif = _write_canonical_mmcif_from_cf_pdb(
                            sample_path,
                            sample_path.with_suffix(".cif"),
                            chain_output_map=prop_chain_output_map,
                            entity_type_by_asym=prop_entity_type_by_asym,
                            block_name=f"{slug}_x{x0_index}_s{seed}_i{sample_idx}",
                        )
                        sha, nbytes, _ = measure_pinned_file(sample_cif)
                        ledger_rows.append(
                            {
                                "candidate_id": cid,
                                "coordinates": coords,
                                "run_dir": run_dir_rel,
                                "frame_index": sample_idx,
                                "physicality": phys_meta,
                                "nonfinite_omitted": False,
                                "artifacts": [
                                    {
                                        "semantic_role": "authoritative_cif",
                                        "relative_path": sample_cif.relative_to(out_root).as_posix(),
                                        "sha256": sha,
                                        "bytes": nbytes,
                                    }
                                ],
                            }
                        )
                        if ca_arr is not None:
                            pairwise_ids.append(cid)
                            pairwise_cas.append(ca_arr)
                    return

                for sample_idx in range(samples_per_seed):
                    sample_run_dir = run_dir / f"rollout_{sample_idx}"
                    sample_run_dir.mkdir(parents=True, exist_ok=True)
                    sample_run_dir_rel = sample_run_dir.relative_to(out_root).as_posix()
                    rollout_frame_paths = [
                        x0_path,
                        *[
                            _sample_pdb_path(out_pdb, sample_idx * rollout_steps + (step_idx - 1))
                            for step_idx in range(1, rollout_steps + 1)
                        ],
                    ]
                    boundary, ca_list, check_elapsed = evaluate_cf_bioemu2_trajectory_physicality(
                        frame_paths=rollout_frame_paths,
                        expected_frames=rollout_steps + 1,
                        phys_mode=phys_mode_norm,
                        run_dir=sample_run_dir,
                        system_yaml_path=sys_yaml_arg,
                        check_physicality_fn=check_physicality_fn,
                    )
                    physicality_check_seconds += check_elapsed

                    traj_cids: list[str] = []
                    traj_steps: list[int] = []
                    traj_times: list[float] = []
                    traj_rmsds: list[float] = []
                    traj_complete = True
                    for step_idx in range(rollout_steps + 1):
                        time_ns = round(float(step_idx) * lag_time_ns, 6)
                        coords = {
                            "backend": BIOEMU2_BACKEND,
                            "target_id": target_id,
                            "ordered_seed": seed,
                            "sample_index": sample_idx,
                            "sampling_kind": "propagation",
                            "propagation_mode": "rollout",
                            "x0_index": x0_index,
                            "x0_source_sha256": x0_sha,
                            "x0_candidate_id": x0_cid,
                            "lag_time_ns": lag_time_ns,
                            "step_index": step_idx,
                            "time_ns": time_ns,
                        }
                        cid = bioemu2_candidate_id(coords)
                        phys_meta = boundary["candidate_physicality_by_frame"][step_idx]
                        is_finite = boundary["finite_mask"][step_idx]
                        ca_arr = x0_ca if step_idx == 0 else ca_list[step_idx]
                        if not is_finite:
                            traj_complete = False
                            ledger_rows.append(
                                {
                                    "candidate_id": cid,
                                    "coordinates": coords,
                                    "run_dir": sample_run_dir_rel,
                                    "frame_index": step_idx,
                                    "physicality": phys_meta,
                                    "nonfinite_omitted": True,
                                    "artifacts": [],
                                }
                            )
                            continue
                        if step_idx == 0:
                            if x0_path.suffix.lower() in {".cif", ".mmcif"}:
                                step_path = sample_run_dir / f"sample_{sample_idx:04d}_step_0000.cif"
                                shutil.copyfile(x0_path, step_path)
                            else:
                                step_path = _write_canonical_mmcif_from_cf_pdb(
                                    x0_path,
                                    sample_run_dir / f"sample_{sample_idx:04d}_step_0000.cif",
                                    chain_output_map=prop_chain_output_map,
                                    entity_type_by_asym=prop_entity_type_by_asym,
                                    block_name=f"{slug}_x{x0_index}_s{seed}_i{sample_idx}_t0",
                                )
                        else:
                            raw_step_path = rollout_frame_paths[step_idx]
                            step_path = _write_canonical_mmcif_from_cf_pdb(
                                raw_step_path,
                                sample_run_dir / f"sample_{sample_idx:04d}_step_{step_idx:04d}.cif",
                                chain_output_map=prop_chain_output_map,
                                entity_type_by_asym=prop_entity_type_by_asym,
                                block_name=f"{slug}_x{x0_index}_s{seed}_i{sample_idx}_t{step_idx}",
                            )
                        sha, nbytes, _ = measure_pinned_file(step_path)
                        ledger_rows.append(
                            {
                                "candidate_id": cid,
                                "coordinates": coords,
                                "run_dir": sample_run_dir_rel,
                                "frame_index": step_idx,
                                "physicality": phys_meta,
                                "nonfinite_omitted": False,
                                "artifacts": [
                                    {
                                        "semantic_role": "authoritative_cif",
                                        "relative_path": step_path.relative_to(out_root).as_posix(),
                                        "sha256": sha,
                                        "bytes": nbytes,
                                    }
                                ],
                            }
                        )
                        traj_cids.append(cid)
                        traj_steps.append(step_idx)
                        traj_times.append(time_ns)
                        if step_idx == 0:
                            traj_rmsds.append(0.0)
                        elif x0_ca is not None and ca_arr is not None and x0_ca.shape == ca_arr.shape:
                            traj_rmsds.append(round(float(kabsch_rmsd_angstrom(x0_ca, ca_arr)), 6))
                        else:
                            traj_complete = False
                        if ca_arr is not None:
                            pairwise_ids.append(cid)
                            pairwise_cas.append(ca_arr)
                    if traj_complete and len(traj_cids) == rollout_steps + 1 and x0_ca is not None:
                        rollout_entries.append(
                            {
                                "rollout_id": f"{slug}:x0={x0_index}:seed={seed}:sample={sample_idx}",
                                "target_id": target_id,
                                "x0_index": x0_index,
                                "x0_source_sha256": x0_sha,
                                "x0_candidate_id": x0_cid,
                                "ordered_seed": seed,
                                "sample_index": sample_idx,
                                "candidate_ids": traj_cids,
                                "step_indices": traj_steps,
                                "time_ns": traj_times,
                                "rmsd_to_x0_angstrom": traj_rmsds,
                            }
                        )

            prop_frame_count = samples_per_seed * rollout_steps

            def _prop_partial_fp(x0_ctx: Mapping[str, Any], seed: int) -> dict[str, Any]:
                return {
                    "fingerprint_version": 1,
                    "runtime_backend": "colabfold_cuda",
                    "target_id": target_id,
                    "x0_index": int(x0_ctx["x0_index"]),
                    "x0_sha": str(x0_ctx["x0_sha"]),
                    "seed": int(seed),
                    "checkpoint_sha256": ckpt_sha,
                    "mode": sampling_mode,
                    "sampling_kind": "propagation",
                    "propagation_mode": propagation_mode,
                    "lag_time_ns": lag_time_ns,
                    "rollout_steps": rollout_steps,
                    "sampler_preset": sampler_preset,
                    "num_steps": num_steps,
                    "batch_size": batch_size,
                    "precision": precision,
                    "matmul_precision": matmul_precision,
                    "samples_per_seed": samples_per_seed,
                    "contacts": list(bioemu2_settings.get("contacts") or []),
                    "msa_plan_sha256": canonical_sha256({"mode": msa_plan.get("mode"), "target": msa_targets.get(target_id)}),
                }

            if effective_use_serve:
                from cf_serve_batch import PreparedServeJob, ServeSubJob, run_pipelined_batch

                serve_dir = scratch_root / "serve_queue"
                serve_dir.mkdir(parents=True, exist_ok=True)
                server_cmd = build_cf_bioemu2_serve_server_cmd(
                    cf_bioemu2_bin=cf_bioemu2_bin,
                    weights_model_dir=weights_model_dir,
                    serve_dir=serve_dir,
                    exact=cf_exact,
                    no_fp8=cf_no_fp8,
                )

                def _prop_feat(x0: Mapping[str, Any]) -> PreparedServeJob:
                    x0_ctx = _featurise_prop_x0(x0)
                    pending_subjobs: list[ServeSubJob] = []
                    for seed, run_dir, out_pdb, flags in x0_ctx["seed_runs"]:
                        if resolved_partial_dir is not None:
                            sp_dir = resolved_partial_dir / slug / f"x0_{x0_ctx['x0_index']}" / f"seed_{seed}"
                            if _try_restore_cf_partial_seed(sp_dir, out_pdb, prop_frame_count, _prop_partial_fp(x0_ctx, seed)):
                                continue
                        pending_subjobs.append(ServeSubJob(flags=flags, meta=(seed, run_dir, out_pdb)))
                    return PreparedServeJob(
                        featurised_dir=x0_ctx["work_dir"],
                        subjobs=pending_subjobs,
                        cleanup_dirs=[x0_ctx["work_dir"]],
                        context=x0_ctx,
                    )

                def _prop_fin(
                    _x0: Mapping[str, Any],
                    prepared: PreparedServeJob,
                    exit_code: int,
                    log_text: str,
                ) -> None:
                    x0_ctx = prepared.context
                    if exit_code != 0:
                        raise BioEmu2MappingError(
                            f"cf-bioemu2 --serve propagation failed (exit {exit_code}) for x0_{x0_ctx['x0_index']}: {log_text[-1000:]}"
                        )
                    for subjob, _rc, _log in prepared.subjob_results:
                        seed, run_dir, out_pdb = subjob.meta
                        if resolved_partial_dir is not None:
                            sp_dir = resolved_partial_dir / slug / f"x0_{x0_ctx['x0_index']}" / f"seed_{seed}"
                            _save_cf_partial_seed(sp_dir, out_pdb, prop_frame_count, _prop_partial_fp(x0_ctx, seed))
                    for seed, run_dir, out_pdb, _flags in x0_ctx["seed_runs"]:
                        _record_prop_seed_outputs(x0_ctx, seed, run_dir, out_pdb)

                t_samp0 = time.perf_counter()
                run_pipelined_batch(
                    server_cmd,
                    x0_sources,
                    _prop_feat,
                    _prop_fin,
                    serve_dir=serve_dir,
                    startup_timeout=serve_startup_timeout,
                    job_timeout=serve_job_timeout,
                    prefetch=serve_prefetch,
                    fail_fast=True,
                    gpus=1,
                    resident_family="bioemu2" if allow_resident_server else None,
                    resident_bundle_id=weights_model_dir.name,
                    resident_no_fp8=cf_no_fp8,
                    allow_resident=allow_resident_server,
                )
                sampling_seconds += max(0.0, (time.perf_counter() - t_samp0) - physicality_check_seconds)
            else:
                for x0 in x0_sources:
                    x0_ctx = _featurise_prop_x0(x0)
                    for seed, run_dir, out_pdb, flags in x0_ctx["seed_runs"]:
                        sp_dir = (resolved_partial_dir / slug / f"x0_{x0_ctx['x0_index']}" / f"seed_{seed}") if resolved_partial_dir is not None else None
                        fp = _prop_partial_fp(x0_ctx, seed) if sp_dir is not None else None
                        if sp_dir is not None and fp is not None and _try_restore_cf_partial_seed(sp_dir, out_pdb, prop_frame_count, fp):
                            _record_prop_seed_outputs(x0_ctx, seed, run_dir, out_pdb)
                            continue
                        run_cmd = [
                            cf_bioemu2_bin,
                            str(x0_ctx["work_dir"]),
                            f"--weights={weights_model_dir}",
                            *cf_precision_flags,
                            *flags,
                        ]
                        t_samp0 = time.perf_counter()
                        run_proc = subprocess.run(run_cmd, check=False, capture_output=True, text=True)
                        sampling_seconds += time.perf_counter() - t_samp0
                        if run_proc.returncode != 0:
                            raise BioEmu2MappingError(
                                f"cf-bioemu2 propagation failed (exit {run_proc.returncode}) for x0_{x0_ctx['x0_index']} seed {seed}: {run_proc.stderr[-1000:]}"
                            )
                        if sp_dir is not None and fp is not None:
                            _save_cf_partial_seed(sp_dir, out_pdb, prop_frame_count, fp)
                        _record_prop_seed_outputs(x0_ctx, seed, run_dir, out_pdb)
    finally:
        shutil.rmtree(scratch_root, ignore_errors=True)

    # Emit sealed JSONL coordinate ledger
    ledger_path = out_root / "cm_bioemu2_coordinate_ledger_v1.jsonl"
    raw_lines = b"".join(canonical_json_bytes(row) + b"\n" for row in ledger_rows)
    fd = os.open(ledger_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o440)
    try:
        view = memoryview(raw_lines)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("short write while writing BioEmu2 coordinate ledger")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)

    # Optional pairwise CA-RMSD matrix (when all protein frames have identical CA shape)
    if bioemu2_settings.get("compute_pairwise_rmsd", True) and pairwise_cas:
        first_shape = pairwise_cas[0].shape
        if all(arr.shape == first_shape for arr in pairwise_cas):
            rmsd_doc = compute_pairwise_ca_rmsd_matrix(pairwise_ids, pairwise_cas)
            _atomic_json(out_root / BIOEMU2_PAIRWISE_RMSD_FILENAME, rmsd_doc)

    # Rollout CA-RMSD-to-x0 payload (required for protein rollout runs)
    if propagation_mode == "rollout" and rollout_entries:
        assert propagation_cfg is not None
        rollout_doc = {
            "schema_name": "bioemu2_rollout_rmsd",
            "schema_version": 1,
            "lag_time_ns": float(propagation_cfg["lag_time_ns"]),
            "atom_selection": "CA",
            "units": "angstrom",
            "time_units": "ns",
            "rollouts": rollout_entries,
        }
        validate_rollout_rmsd_payload(
            rollout_doc,
            expected_lag_time_ns=float(propagation_cfg["lag_time_ns"]),
            expected_rollout_steps=int(propagation_cfg["rollout_steps"]),
        )
        _atomic_json(out_root / BIOEMU2_ROLLOUT_RMSD_FILENAME, rollout_doc)

    # Build sealed colabfold_cuda BioEmu2 runtime attestation
    wrapper_self = Path(__file__).resolve()
    wrap_sha, wrap_bytes, _ = measure_pinned_file(wrapper_self)
    img_receipt_block: dict[str, Any] | None = None
    img_sha: str | None = None
    img_bytes: int | None = None
    if image_receipt_path is not None and image_receipt_path.is_file():
        rec_bytes = image_receipt_path.read_bytes()
        rec_doc = json.loads(rec_bytes.decode("utf-8"))
        img_receipt_block = {
            "schema_name": "cm_runtime_image_receipt",
            "schema_version": 1,
            "status": "verified_immutable_snapshot",
            "sha256": hashlib.sha256(rec_bytes).hexdigest(),
            "bytes": len(rec_bytes),
        }
        if isinstance(rec_doc.get("verified_snapshot"), Mapping):
            img_sha = rec_doc["verified_snapshot"].get("sha256")
            img_bytes = rec_doc["verified_snapshot"].get("bytes")
    if runtime_image_path is not None and runtime_image_path.is_file():
        img_sha, img_bytes, _ = measure_pinned_file(runtime_image_path)
    if not img_sha:
        reg_path = preflight / "request" / "cm_runtime_registry_v1.json"
        if reg_path.is_file():
            reg = json.loads(reg_path.read_text(encoding="utf-8"))
            cd = str(reg.get("container_digest") or "")
            if cd.startswith("sha256:") and len(cd) == 71:
                img_sha = cd.removeprefix("sha256:")
    if not img_sha:
        img_sha = hashlib.sha256(canonical_json_bytes(build_provenance)).hexdigest()
    if img_bytes is None:
        img_bytes = 0

    global_artifacts = [
        {"semantic_role": "runtime_config", "relative_path": "runtime/config.json"},
        {"semantic_role": "feature_policy", "relative_path": "runtime/feature-policy.json"},
        {"semantic_role": "composition_audit", "relative_path": "runtime/composition-audit.json"},
        {"semantic_role": "coordinate_ledger", "relative_path": "cm_bioemu2_coordinate_ledger_v1.jsonl"},
        {"semantic_role": "coordinate_context", "relative_path": "runtime/coordinate-context.json"},
        {"semantic_role": "msa_record", "relative_path": "runtime/msa-record.json"},
        {"semantic_role": "runtime_attestation", "relative_path": "runtime/bioemu2-runtime-attestation.json"},
        {"semantic_role": "execution_snapshot_receipt", "relative_path": "runtime/execution-snapshot-receipt.json"},
    ]
    if (runtime_dir / "runtime-image-receipt.json").is_file():
        global_artifacts.append(
            {"semantic_role": "runtime_image_receipt", "relative_path": "runtime/runtime-image-receipt.json"}
        )

    prov_digest = canonical_sha256(build_provenance)
    runtime_identity = (
        f"colabfold-cuda-sif-sha256:{img_sha}"
        f"+checkpoint-sha256:{ckpt_sha}"
        f"+cf-provenance-sha256:{prov_digest}"
        f"+wrapper-sha256:{wrap_sha}"
    )
    completed_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    attestation_body: dict[str, Any] = {
        "schema_name": "cm_bioemu2_runtime_attestation",
        "schema_version": 1,
        "status": "observed_and_verified",
        "runtime_backend": "colabfold_cuda",
        "runtime_image": {
            "sha256": img_sha,
            "bytes": img_bytes,
            "measurement": "in_container_sha256" if runtime_image_path else "provenance_bound",
            "receipt": img_receipt_block,
            "build_provenance_sha256": prov_digest,
        },
        "execution_snapshot": {
            "receipt": exec_receipt,
            "sha256": hashlib.sha256(exec_receipt_bytes).hexdigest(),
            "bytes": len(exec_receipt_bytes),
        },
        "checkpoint": {
            "relative_path": blob_rel,
            "sha256": ckpt_sha,
            "bytes": ckpt_bytes,
        },
        "config": {
            "relative_path": blob_rel,
            "sha256": ckpt_sha,
            "bytes": ckpt_bytes,
        },
        "executed_wrapper": {
            "relative_path": wrapper_self.name,
            "sha256": wrap_sha,
            "bytes": wrap_bytes,
        },
        "backend_version": BIOEMU2_UPSTREAM_TAG,
        "backend_commit": COLABFOLD_CUDA_UPSTREAM_COMMIT,
        "runtime_identity": runtime_identity,
        "container_digest": f"sha256:{img_sha}",
        "checkpoint_sha256": ckpt_sha,
        "config_sha256": ckpt_sha,
        "model_id": BIOEMU2_MODEL_ID,
        "offline_enforcement": {
            "hf_hub_offline": hf_offline,
            "transformers_offline": tf_offline,
            "network_guard_active": True,
            "blocked_network_attempts": [],
        },
        "build_provenance": build_provenance,
        "started_at": started_at,
        "completed_at": completed_at,
        "timings": {
            "sampling_seconds": round(float(sampling_seconds), 6),
            "physicality_check_seconds": round(float(physicality_check_seconds), 6),
        },
        "command": executed_commands,
        "global_artifacts": global_artifacts,
    }
    attestation = {
        **attestation_body,
        "attestation_sha256": canonical_sha256(attestation_body),
    }
    _atomic_json(runtime_dir / "bioemu2-runtime-attestation.json", attestation)
    return attestation


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preflight", type=Path, required=True)
    parser.add_argument("--cf-weights-root", type=Path, default=Path("/cf_weights"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--partial-dir", type=Path, default=None)
    parser.add_argument("--ccd", type=Path, default=None)
    parser.add_argument("--steering-table", type=Path, default=None)
    parser.add_argument("--image-receipt", type=Path, default=None)
    parser.add_argument("--runtime-image", type=Path, default=None)
    parser.add_argument("--provenance", type=Path, default=DEFAULT_PROVENANCE_PATH)
    parser.add_argument("--use-serve", action="store_true", default=False)
    parser.add_argument("--no-serve", action="store_true", default=False)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.no_serve:
        cli_use_serve: bool | None = False
    elif args.use_serve:
        cli_use_serve = True
    else:
        cli_use_serve = None
    try:
        run_cf_bioemu2_conformational_mapping(
            preflight_dir=args.preflight,
            cf_weights_root=args.cf_weights_root,
            out_dir=args.out,
            partial_dir=args.partial_dir,
            ccd_path=args.ccd,
            image_receipt_path=args.image_receipt,
            runtime_image_path=args.runtime_image,
            provenance_path=args.provenance,
            command_argv=[Path(__file__).name, *(argv if argv is not None else sys.argv[1:])],
            use_serve=cli_use_serve,
            steering_table_path=args.steering_table,
        )
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, json.JSONDecodeError, BioEmu2MappingError) as exc:
        parser.exit(2, f"colabfold-cuda BioEmu2 CM execution failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
