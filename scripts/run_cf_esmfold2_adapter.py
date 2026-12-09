#!/usr/bin/env python3
"""Two-stage colabfold-cuda ESMFold2/2.1 adapter for BioModStack.

Runs untouched upstream `ef2-featurise` + `cf-ef2` strictly in direct two-stage
mode against read-only (`:ro`) pre-decompressed weight bundles, preserving
`compile_workflow_request()` SHA-256 verification and receipt validation and
writing strictly compliant BMS ESMFold2 v2 manifests without stray files.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

import numpy as np

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from run_esmfold2_inference import (
    DNA_3TO1,
    ESMFold2InputError,
    PROTEIN_3TO1,
    RNA_3TO1,
    _next_chain_id,
    _record_ids,
    build_parser as build_base_parser,
    compile_workflow_request,
    default_model_for_variant,
    iter_chain_ids,
    normalize_component_sequence,
    normalize_sequence,
    parse_bool,
    parse_ccd_list,
    parse_chain_ids,
    parse_components_json,
)

COLABFOLD_CUDA_EF2_DIALECT = "colabfold_cuda_ef2_v1"
COLABFOLD_CUDA_COMMIT = "90e9d96421f9a1f404b6d632426c96536f898285"

_DEFAULT_WEIGHTS_CANDIDATES = (
    "/cf_weights",
    "/mnt/BioModStack/weights/colabfold_cuda",
)
_DEFAULT_CCD_CANDIDATES = (
    "/weights/protenix/common/components.cif",
    "/weights/opendde/common/components.cif",
    "/protenix_weights/common/components.cif",
    "/cf_weights/components.cif",
    "/mnt/BioModStack/weights/protenix/common/components.cif",
    "/mnt/BioModStack/weights/opendde/common/components.cif",
)
# Common modified amino acids for stdlib-only PDB parsing inside colabfold_cuda.sif
_EXTENDED_PROTEIN_3TO1 = {
    **PROTEIN_3TO1,
    "SEP": "S", "TPO": "T", "PTR": "Y", "CSO": "C", "CSD": "C", "CME": "C",
    "CSS": "C", "OCS": "C", "MLY": "K", "M3L": "K", "ALY": "K", "KCX": "K",
    "HYP": "P", "PCA": "E", "CGU": "E", "LLP": "K", "HIC": "H", "NEP": "H",
    "FME": "M", "MHO": "M", "SCY": "C", "YCM": "C", "SNC": "C", "TYS": "Y",
}


def _protein_letter_stdlib(name: str) -> str | None:
    key = name.upper().strip()
    if key in _EXTENDED_PROTEIN_3TO1:
        return _EXTENDED_PROTEIN_3TO1[key]
    try:
        from Bio.Data.PDBData import protein_letters_3to1_extended
        return protein_letters_3to1_extended.get(key)
    except Exception:
        return None


def _classify_pdb_chain_stdlib(residue_names: Sequence[str]) -> str | None:
    names = [name.upper().strip() for name in residue_names if name.strip()]
    protein_hits = sum(1 for name in names if _protein_letter_stdlib(name))
    dna_hits = sum(1 for name in names if name in DNA_3TO1 and (name.startswith("D") or name == "T"))
    rna_hits = sum(1 for name in names if name in RNA_3TO1 and (name.startswith("R") or name == "U"))
    nucleotide_hits = sum(1 for name in names if name in DNA_3TO1 or name in RNA_3TO1)
    if protein_hits and protein_hits >= nucleotide_hits:
        return "protein"
    if dna_hits:
        return "dna"
    if rna_hits:
        return "rna"
    if nucleotide_hits:
        return "rna"
    return None


def parse_pdb_components_from_bytes(
    data: bytes,
    *,
    source_label: str,
    chain_ids: str | Sequence[str] | None = None,
    include_dna_rna: bool = True,
    include_ligands: bool = True,
) -> list[dict[str, Any]]:
    """Stdlib-only PDB polymer/ligand extraction matching run_esmfold2_inference.py."""
    selected = None
    if chain_ids:
        if isinstance(chain_ids, str):
            selected = {token.strip() for token in re.split(r"[,\s]+", chain_ids) if token.strip()}
        else:
            selected = {str(token).strip() for token in chain_ids if str(token).strip()}

    chains: dict[str, list[tuple[str, str]]] = {}
    seen_residues: set[tuple[str, str, str]] = set()
    polymer_records: set[tuple[str, str, str]] = set()
    for line in data.decode("utf-8", errors="replace").splitlines():
        if not (line.startswith("ATOM  ") or line.startswith("HETATM")):
            continue
        chain_id = (line[21:22].strip() or "_") if len(line) >= 22 else "_"
        if selected is not None and chain_id not in selected:
            continue
        residue_name = line[17:20].strip().upper() if len(line) >= 20 else ""
        residue_id = (
            (line[22:27].strip() or str(len(chains.get(chain_id, [])) + 1))
            if len(line) >= 27
            else str(len(chains.get(chain_id, [])) + 1)
        )
        key = (chain_id, residue_id, residue_name)
        if line.startswith("ATOM  ") or _protein_letter_stdlib(residue_name) or residue_name in DNA_3TO1 or residue_name in RNA_3TO1:
            polymer_records.add(key)
        if key in seen_residues:
            continue
        seen_residues.add(key)
        chains.setdefault(chain_id, []).append((residue_id, residue_name))

    components: list[dict[str, Any]] = []
    reserved = set(chains)
    for chain_id in chains:
        residue_names = [name for resid, name in chains[chain_id] if (chain_id, resid, name) in polymer_records]
        mol_type = _classify_pdb_chain_stdlib(residue_names)
        if include_ligands:
            for resid, name in chains[chain_id]:
                if (chain_id, resid, name) in polymer_records or name in {"HOH", "WAT", "DOD"}:
                    continue
                ligand_id = (
                    chain_id
                    if not residue_names and not any(c["id"] == chain_id for c in components)
                    else _next_chain_id(reserved, "")
                )
                reserved.add(ligand_id)
                components.append({
                    "type": "ligand",
                    "id": ligand_id,
                    "ccd": [name],
                    "source": source_label,
                    "source_chain_id": chain_id,
                    "source_residue_id": resid,
                })
        if mol_type is None:
            continue
        if mol_type in {"dna", "rna"} and not include_dna_rna:
            continue
        letters = []
        for name in residue_names:
            if mol_type == "protein":
                letters.append(_protein_letter_stdlib(name) or "X")
            elif mol_type == "dna":
                letters.append(DNA_3TO1.get(name, "N"))
            else:
                letters.append(RNA_3TO1.get(name, "N"))
        sequence = "".join(letters)
        standard = (
            (set(PROTEIN_3TO1) - {"MSE", "SEC", "PYL"})
            if mol_type == "protein"
            else ({"DA", "DC", "DG", "DT"} if mol_type == "dna" else {"A", "C", "G", "U"})
        )
        modifications = [{"position": i, "ccd": name} for i, name in enumerate(residue_names) if name not in standard]
        if not sequence:
            continue
        components.append({
            "type": mol_type,
            "id": chain_id,
            "sequence": normalize_component_sequence(sequence, mol_type),
            "source": source_label,
            "modifications": modifications,
        })
    if selected is not None and not components:
        raise ESMFold2InputError(f"no selected polymer chains found in {source_label}: {sorted(selected)}")
    return components


def sanitize_a3m_for_ef2(
    raw: str,
    *,
    expected_sequence: str | None = None,
    max_sequences: int | None = None,
    remove_insertions: bool = True,
) -> tuple[str, int, str]:
    """Sanitize A3M content for ephemeral `--a3m=` CLI input to `ef2-featurise`.

    - Strips \\x00 NUL bytes and '#' metadata lines
    - Replaces empty '>' headers with '>seq_<idx>'
    - Strips intra-sequence whitespace and '.' insertion dots
    - Optionally strips lowercase insertion columns when remove_insertions=True
    - Enforces max_sequences and validates query identity when expected_sequence is set
    Returns (sanitized_a3m_text, depth, query_ungapped_upper).
    """
    if not remove_insertions:
        raise ESMFold2InputError("msa_remove_insertions=false requires PyTorch ESMFold2 runtime")
    cleaned = raw.replace("\x00", "")
    records: list[tuple[str, str]] = []
    cur_header: str | None = None
    cur_parts: list[str] = []

    def _flush() -> None:
        nonlocal cur_header, cur_parts
        if cur_header is None:
            return
        seq_joined = "".join(cur_parts)
        if seq_joined:
            records.append((cur_header, seq_joined))
        cur_header = None
        cur_parts = []

    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(">"):
            _flush()
            body = line[1:].strip()
            cur_header = f">{body}" if body else f">seq_{len(records)}"
        else:
            if cur_header is None:
                cur_header = f">seq_{len(records)}"
            piece = re.sub(r"\s+", "", line).replace(".", "")
            if piece:
                cur_parts.append(piece)
    _flush()

    if not records:
        raise ESMFold2InputError("A3M alignment contains no sequences")

    if max_sequences is not None and max_sequences > 0:
        records = records[:max_sequences]

    query_ungapped = re.sub(r"[a-z-]", "", records[0][1]).upper()
    if expected_sequence is not None:
        expected_norm = normalize_sequence(expected_sequence).replace("-", "")
        if query_ungapped != expected_norm:
            raise ESMFold2InputError(
                "MSA query sequence does not match the protein sequence after gap removal"
            )

    out_lines: list[str] = []
    for header, seq in records:
        # Remove lowercase insertions if remove_insertions is True so aligned columns match query
        seq_out = "".join(ch for ch in seq if not ch.islower()) if remove_insertions else seq
        out_lines.append(header)
        out_lines.append(seq_out)
    return "\n".join(out_lines) + "\n", len(records), query_ungapped


def _read_verified_bytes(path_str: str, expected_hashes: dict[str, str] | None, *, label: str) -> tuple[bytes, str]:
    path = Path(path_str).expanduser()
    if not path.is_file():
        raise ESMFold2InputError(f"{label} file not found: {path}")
    data = path.read_bytes()
    actual_sha = hashlib.sha256(data).hexdigest()
    if expected_hashes is not None:
        expected = expected_hashes.get(str(path_str))
        if expected is not None and actual_sha != expected:
            raise ESMFold2InputError(f"{label} artifact hash disagrees with effective settings")
    return data, actual_sha


def build_ef2_job_and_msas(
    args: argparse.Namespace,
    *,
    expected_hashes: dict[str, str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[tuple[str, str | None]]]:
    """Build ephemeral AF3 JSON (with NO inline MSAs!), manifest components, and per-protein-chain A3Ms.

    Returns (af3_job, manifest_components, protein_chain_a3ms) where protein_chain_a3ms
    has one entry `(sequence, sanitized_a3m_or_None)` per protein chain instance in exact order.
    """
    af3_sequences: list[dict[str, Any]] = []
    manifest_components: list[dict[str, Any]] = []
    protein_chain_a3ms: list[tuple[str, str | None]] = []
    used_ids: set[str] = set()

    def _af3_id_field(component_id: str | list[str]) -> str | list[str]:
        return component_id

    def _convert_modifications(mods: Any, *, kind: str) -> list[dict[str, Any]]:
        if not mods:
            return []
        converted: list[dict[str, Any]] = []
        for m in mods:
            if not isinstance(m, dict) or "position" not in m or "ccd" not in m:
                raise ESMFold2InputError(f"invalid modification record: {m!r}")
            # BMS ESMFold2 modifications use 0-based position; AF3 JSON uses 1-based position.
            pos_1based = int(m["position"]) + 1
            ccd = str(m["ccd"]).strip().upper()
            if kind == "protein":
                converted.append({"ptmType": ccd, "ptmPosition": pos_1based})
            else:
                converted.append({"modificationType": ccd, "basePosition": pos_1based})
        return converted

    def add_protein(
        *,
        chain_id: object,
        sequence: str,
        source: str,
        msa_path: str | None = None,
        msa_format: str = "auto",
        msa_max_sequences: int | None = None,
        msa_remove_insertions: bool = True,
        modifications: Any = None,
        inline_msa: Any = None,
    ) -> None:
        normalized_sequence = normalize_component_sequence(sequence, "protein")
        component_id = parse_chain_ids(chain_id)
        _record_ids(component_id, used_ids)

        sanitized_a3m: str | None = None
        msa_metadata: dict[str, Any] | None = None
        if inline_msa is not None:
            seqs = inline_msa.get("sequences") if isinstance(inline_msa, dict) else None
            if not isinstance(seqs, list) or not seqs:
                raise ESMFold2InputError("inline MSA must supply non-empty sequences[]")
            raw_a3m = "".join(f">seq_{i}\n{s}\n" for i, s in enumerate(seqs))
            sanitized_a3m, depth, _ = sanitize_a3m_for_ef2(
                raw_a3m,
                expected_sequence=normalized_sequence,
                max_sequences=msa_max_sequences,
                remove_insertions=msa_remove_insertions,
            )
            msa_metadata = {"source": "inline", "depth": depth}
        elif msa_path and str(msa_path).strip():
            resolved_fmt = (msa_format or "auto").strip().lower()
            if resolved_fmt == "auto":
                resolved_fmt = "stockholm" if Path(str(msa_path)).suffix.lower() in {".sto", ".stockholm"} else "a3m"
            if resolved_fmt == "stockholm":
                raise ESMFold2InputError("Stockholm MSA requires PyTorch ESMFold2 runtime")
            if resolved_fmt != "a3m":
                raise ESMFold2InputError("msa_format must be auto, a3m, or stockholm")
            raw_bytes, actual_sha = _read_verified_bytes(str(msa_path), expected_hashes, label="MSA")
            sanitized_a3m, depth, _ = sanitize_a3m_for_ef2(
                raw_bytes.decode("utf-8", errors="replace"),
                expected_sequence=normalized_sequence,
                max_sequences=msa_max_sequences,
                remove_insertions=msa_remove_insertions,
            )
            msa_metadata = {
                "path": str(Path(str(msa_path)).expanduser()),
                "format": "a3m",
                "depth": depth,
                "remove_insertions": msa_remove_insertions,
                "max_sequences": msa_max_sequences,
            }
            if expected_hashes is not None and str(msa_path) in expected_hashes:
                msa_metadata["sha256"] = actual_sha

        # NEVER include inline MSA keys (unpairedMsa/pairedMsa/templates) in AF3 JSON for cf-ef2!
        prot_obj: dict[str, Any] = {
            "id": _af3_id_field(component_id),
            "sequence": normalized_sequence,
        }
        af3_mods = _convert_modifications(modifications, kind="protein")
        if af3_mods:
            prot_obj["modifications"] = af3_mods
        af3_sequences.append({"protein": prot_obj})

        for _ in iter_chain_ids(component_id):
            protein_chain_a3ms.append((normalized_sequence, sanitized_a3m))

        manifest_components.append({
            "type": "protein",
            "id": component_id,
            "sequence_length": len(normalized_sequence),
            "source": source,
            "msa": msa_metadata,
            "modifications": modifications,
        })

    def add_polymer(*, molecule_type: str, chain_id: object, sequence: str, source: str, modifications: Any = None) -> None:
        normalized_sequence = normalize_component_sequence(sequence, molecule_type)
        component_id = parse_chain_ids(chain_id)
        _record_ids(component_id, used_ids)
        nuc_obj: dict[str, Any] = {
            "id": _af3_id_field(component_id),
            "sequence": normalized_sequence,
        }
        af3_mods = _convert_modifications(modifications, kind=molecule_type)
        if af3_mods:
            nuc_obj["modifications"] = af3_mods
        af3_sequences.append({molecule_type: nuc_obj})
        manifest_components.append({
            "type": molecule_type,
            "id": component_id,
            "sequence_length": len(normalized_sequence),
            "source": source,
            "modifications": modifications,
        })

    def add_ligand(*, chain_id: object, smiles: str | None, ccd: object, source: str) -> None:
        smiles_text = str(smiles or "").strip() or None
        ccd_list = parse_ccd_list(ccd)
        if not smiles_text and not ccd_list:
            raise ESMFold2InputError("ligand requires ligand_smiles or ligand_ccd")
        component_id = parse_chain_ids(chain_id)
        _record_ids(component_id, used_ids)
        lig_obj: dict[str, Any] = {"id": _af3_id_field(component_id)}
        if ccd_list:
            lig_obj["ccdCodes"] = ccd_list
        else:
            lig_obj["smiles"] = smiles_text
        af3_sequences.append({"ligand": lig_obj})
        manifest_components.append({
            "type": "ligand",
            "id": component_id,
            "smiles_present": bool(smiles_text),
            "ccd": ccd_list,
            "source": source,
        })

    if str(args.sequence or "").strip():
        add_protein(
            chain_id=args.chain_id,
            sequence=args.sequence,
            source="primary_sequence",
            msa_path=args.msa_path,
            msa_format=args.msa_format,
            msa_max_sequences=args.msa_max_sequences,
            msa_remove_insertions=args.msa_remove_insertions,
        )

    if str(args.pdb_sequence_path or "").strip():
        pdb_bytes, _ = _read_verified_bytes(args.pdb_sequence_path, expected_hashes, label="PDB sequence source")
        pdb_msa_query: str | None = None
        if args.msa_path:
            msa_bytes, _ = _read_verified_bytes(args.msa_path, expected_hashes, label="MSA")
            _, _, pdb_msa_query = sanitize_a3m_for_ef2(
                msa_bytes.decode("utf-8", errors="replace"),
                max_sequences=args.msa_max_sequences,
                remove_insertions=args.msa_remove_insertions,
            )
        for component in parse_pdb_components_from_bytes(
            pdb_bytes,
            source_label=str(Path(args.pdb_sequence_path).expanduser()),
            chain_ids=args.pdb_chain_ids,
            include_dna_rna=args.pdb_include_dna_rna,
            include_ligands=True,
        ):
            if component["type"] == "protein":
                add_protein(
                    chain_id=component["id"],
                    sequence=component["sequence"],
                    source=component.get("source") or "pdb_sequence_path",
                    modifications=component.get("modifications"),
                    msa_path=args.msa_path if component["sequence"] == pdb_msa_query else None,
                    msa_format=args.msa_format,
                    msa_max_sequences=args.msa_max_sequences,
                    msa_remove_insertions=args.msa_remove_insertions,
                )
            elif component["type"] == "ligand":
                add_ligand(chain_id=component["id"], smiles=None, ccd=component["ccd"], source=component["source"])
            else:
                add_polymer(
                    molecule_type=component["type"],
                    chain_id=component["id"],
                    sequence=component["sequence"],
                    source=component.get("source") or "pdb_sequence_path",
                    modifications=component.get("modifications"),
                )

    if str(args.dna_sequence or "").strip():
        add_polymer(molecule_type="dna", chain_id=args.dna_chain_id, sequence=args.dna_sequence, source="dna_sequence")
    if str(args.rna_sequence or "").strip():
        add_polymer(molecule_type="rna", chain_id=args.rna_chain_id, sequence=args.rna_sequence, source="rna_sequence")
    if str(args.ligand_smiles or "").strip() or str(args.ligand_ccd or "").strip():
        add_ligand(
            chain_id=args.ligand_chain_id,
            smiles=args.ligand_smiles,
            ccd=args.ligand_ccd,
            source="ligand_fields",
        )

    json_components: list[dict[str, Any]] = []
    documents: list[str] = []
    if args.complex_components_file:
        documents.append(Path(args.complex_components_file).read_text(encoding="utf-8"))
    if args.complex_components_json:
        documents.append(args.complex_components_json)
    for text in documents:
        json_components.extend(parse_components_json(text))
        document = json.loads(text)
        if isinstance(document, dict):
            if document.get("distogram_conditioning"):
                raise ESMFold2InputError("distogram_conditioning requires PyTorch ESMFold2 runtime")
            if document.get("covalent_bonds"):
                raise ESMFold2InputError("covalent_bonds require PyTorch ESMFold2 runtime")

    reserved_ids = set(used_ids)
    for component in json_components:
        authored_ids = component.get("copy_ids") or component.get("id") or component.get("chain_id")
        if authored_ids:
            reserved_ids.update(iter_chain_ids(parse_chain_ids(authored_ids)))
    for component in json_components:
        mol_type = component["type"]
        chain_id = (
            component.get("copy_ids")
            or component.get("id")
            or component.get("chain_id")
            or _next_chain_id(used_ids | reserved_ids, "")
        )
        ids = list(iter_chain_ids(parse_chain_ids(chain_id)))
        for _ in range(max(0, int(component.get("count", len(ids))) - len(ids))):
            copy_id = _next_chain_id(reserved_ids | used_ids | set(ids), "")
            ids.append(copy_id)
            reserved_ids.add(copy_id)
        chain_id_out: str | list[str] = ids if len(ids) > 1 else ids[0]
        source = str(component.get("source") or "complex_components_json")
        if mol_type == "protein":
            add_protein(
                chain_id=chain_id_out,
                sequence=str(component.get("sequence") or ""),
                source=source,
                msa_path=component.get("msa_path"),
                msa_format=str(component.get("msa_format") or "auto"),
                msa_max_sequences=(
                    int(component["msa_max_sequences"])
                    if component.get("msa_max_sequences") not in (None, "")
                    else None
                ),
                msa_remove_insertions=parse_bool(component.get("msa_remove_insertions", True)),
                modifications=component.get("modifications"),
                inline_msa=component.get("msa"),
            )
        elif mol_type in {"dna", "rna"}:
            add_polymer(
                molecule_type=mol_type,
                chain_id=chain_id_out,
                sequence=str(component.get("sequence") or ""),
                source=source,
                modifications=component.get("modifications"),
            )
        elif mol_type == "ligand":
            add_ligand(
                chain_id=chain_id_out,
                smiles=component.get("smiles"),
                ccd=component.get("ccd"),
                source=source,
            )

    if not af3_sequences:
        raise ESMFold2InputError("provide a protein sequence, a PDB sequence source, or Components JSON")

    af3_job = {
        "name": str(args.sequence_name),
        "modelSeeds": [int(args.seed) if args.seed is not None else 0],
        "sequences": af3_sequences,
        "dialect": "alphafold3",
        "version": 1,
    }
    return af3_job, manifest_components, protein_chain_a3ms


def resolve_weights_dir(explicit: str | None = None) -> Path:
    candidates: list[str] = []
    if explicit and explicit.strip():
        candidates.append(explicit.strip())
    env_dir = os.environ.get("BMS_CF_WEIGHTS_DIR", "").strip()
    if env_dir:
        candidates.append(env_dir)
    candidates.extend(_DEFAULT_WEIGHTS_CANDIDATES)
    for cand in candidates:
        p = Path(cand)
        if p.is_dir():
            return p
    raise FileNotFoundError(f"colabfold-cuda weights directory not found in candidates: {candidates}")


def resolve_ccd_path(explicit: str | None = None) -> Path | None:
    candidates: list[str] = []
    if explicit and explicit.strip():
        candidates.append(explicit.strip())
    env_ccd = os.environ.get("BMS_CF_CCD_PATH", "").strip()
    if env_ccd:
        candidates.append(env_ccd)
    candidates.extend(_DEFAULT_CCD_CANDIDATES)
    for cand in candidates:
        p = Path(cand)
        if p.is_file():
            return p
    return None


def resolve_ef2_bundles(
    weights_dir: Path,
    *,
    model_variant: str,
    model_id_or_path: str,
) -> tuple[Path, Path, str]:
    resolved_model_id = model_id_or_path or default_model_for_variant(model_variant)
    norm_id = resolved_model_id.strip().lower()
    norm_var = (model_variant or "fast").strip().lower()
    if norm_var == "full" or norm_id in ("biohub/esmfold2.1", "ef2.1"):
        fold_bundle = weights_dir / "af3am-esmfold2_1"
    elif norm_var == "fast" or norm_id in ("biohub/esmfold2.1-fast", "ef2.1-fast"):
        fold_bundle = weights_dir / "af3am-esmfold2_1_fast"
    else:
        raise ESMFold2InputError(f"Unsupported colabfold-cuda ESMFold2 variant/model: {model_variant!r} / {model_id_or_path!r}")
    esmc_bundle = weights_dir / "af3am-esmc"
    if not fold_bundle.is_dir():
        raise FileNotFoundError(f"Missing pre-decompressed ESMFold2 bundle: {fold_bundle}")
    if not esmc_bundle.is_dir():
        raise FileNotFoundError(f"Missing pre-decompressed ESM-C bundle: {esmc_bundle}")
    return fold_bundle, esmc_bundle, resolved_model_id


def _extract_cf_ef2_scalars(summary: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "scalar_dialect": COLABFOLD_CUDA_EF2_DIALECT,
        "scalar_states": {},
    }

    # mean_plddt is on 0..100 scale in cf-ef2 -> convert to 0..1 fraction
    raw_plddt = summary.get("mean_plddt")
    if raw_plddt is None:
        result["plddt_mean"] = None
        result["scalar_states"]["plddt_mean"] = "unavailable"
    elif type(raw_plddt) in (int, float) and math.isfinite(float(raw_plddt)) and 0.0 <= float(raw_plddt) <= 100.0:
        result["plddt_mean"] = float(raw_plddt) / 100.0
        result["scalar_states"]["plddt_mean"] = "ok"
    else:
        result["plddt_mean"] = None
        result["scalar_states"]["plddt_mean"] = "invalid"

    for key in ("ptm", "iptm"):
        val = summary.get(key)
        if val is None:
            result[key] = None
            result["scalar_states"][key] = "unavailable"
        elif type(val) in (int, float) and math.isfinite(float(val)) and 0.0 <= float(val) <= 1.0:
            result[key] = float(val)
            result["scalar_states"][key] = "ok"
        else:
            result[key] = None
            result["scalar_states"][key] = "invalid"
    return result


def _retain_cf_ef2_confidence(
    confidences: dict[str, Any],
    summary: dict[str, Any],
    output_dir: Path,
    sample_id: str,
) -> dict[str, Any]:
    arrays: dict[str, np.ndarray] = {}
    states: dict[str, str] = {
        "plddt": "unavailable",
        "pae": "unavailable",
        "pair_chains_iptm": "unavailable",
        "distogram": "unavailable",
        "residue_index": "unavailable",
        "entity_id": "unavailable",
    }

    raw_plddt = confidences.get("token_plddts")
    if isinstance(raw_plddt, list) and raw_plddt:
        arr = np.asarray(raw_plddt, dtype=np.float32) / np.float32(100.0)
        if np.all(np.isfinite(arr)) and np.all((arr >= 0.0) & (arr <= 1.0)):
            arrays["plddt"] = arr
            states["plddt"] = "retained"
        else:
            states["plddt"] = "invalid"

    raw_pae = confidences.get("pae")
    if isinstance(raw_pae, list) and raw_pae:
        arr = np.asarray(raw_pae, dtype=np.float32)
        if arr.ndim == 2 and arr.shape[0] == arr.shape[1] and arr.size and np.all(np.isfinite(arr)) and np.all(arr >= 0.0):
            arrays["pae"] = arr
            states["pae"] = "retained"
        else:
            states["pae"] = "invalid"

    raw_res_ids = confidences.get("token_res_ids")
    if isinstance(raw_res_ids, list) and raw_res_ids and all(type(v) is int for v in raw_res_ids):
        arrays["residue_index"] = np.asarray(raw_res_ids, dtype=np.int32)
        states["residue_index"] = "retained"

    raw_chain_ids = confidences.get("token_chain_ids")
    if isinstance(raw_chain_ids, list) and raw_chain_ids and all(isinstance(v, str) for v in raw_chain_ids):
        chain_to_entity: dict[str, int] = {}
        entity_ids: list[int] = []
        for cid in raw_chain_ids:
            if cid not in chain_to_entity:
                chain_to_entity[cid] = len(chain_to_entity)
            entity_ids.append(chain_to_entity[cid])
        arrays["entity_id"] = np.asarray(entity_ids, dtype=np.int32)
        states["entity_id"] = "retained"

    raw_pair_iptm = summary.get("chain_pair_iptm")
    if isinstance(raw_pair_iptm, list) and raw_pair_iptm:
        try:
            arr = np.asarray(raw_pair_iptm, dtype=np.float32)
            if arr.ndim == 2 and arr.size and np.all(np.isfinite(arr)):
                arrays["pair_chains_iptm"] = arr
                states["pair_chains_iptm"] = "retained"
        except (TypeError, ValueError):
            states["pair_chains_iptm"] = "invalid"

    result: dict[str, Any] = {
        "confidence_dialect": COLABFOLD_CUDA_EF2_DIALECT,
        "confidence_states": states,
    }
    if arrays:
        npz_name = f"{sample_id}.confidence.npz"
        np.savez_compressed(output_dir / npz_name, sample_id=np.asarray(sample_id), **arrays)
        result["native_confidence"] = npz_name
    return result


def build_parser(*, include_cf_extras: bool = False) -> argparse.ArgumentParser:
    parser = build_base_parser()
    if include_cf_extras:
        parser.add_argument("--gpu-count", type=int, default=None)
        parser.add_argument("--weights-dir", default="")
        parser.add_argument("--ccd", default="")
        parser.add_argument("--ef2-featurise-bin", default="ef2-featurise")
        parser.add_argument("--cf-ef2-bin", default="cf-ef2")
    return parser


def build_cf_ef2_serve_server_cmd(
    *,
    cf_ef2_bin: str,
    fold_bundle: Path,
    esmc_bundle: Path,
    serve_dir: Path,
) -> list[str]:
    """Build single-GPU resident `cf-ef2 --serve=<dir>` command on :ro weights."""
    return [
        cf_ef2_bin,
        "-",
        f"--fold-bundle={fold_bundle}",
        f"--esmc-bundle={esmc_bundle}",
        f"--serve={serve_dir}",
    ]


def parse_and_validate_ef2_invocation(
    raw_argv: Sequence[str],
    *,
    receipt_path: str | Path | None = None,
) -> tuple[argparse.Namespace, dict[str, str] | None]:
    """Parse ESMFold2 CLI argv and enforce compiled effective_settings receipt parity."""
    argv_list = list(raw_argv)
    receipt_str = str(receipt_path) if receipt_path else None
    args = build_parser(include_cf_extras=(not receipt_str)).parse_args(argv_list)

    expected_hashes: dict[str, str] | None = None
    if receipt_str:
        receipt_bytes = Path(receipt_str).read_bytes()
        receipt = json.loads(receipt_bytes)
        if type(receipt.get("core_protein_scientific_contract")) is not int or receipt["core_protein_scientific_contract"] != 1:
            raise ESMFold2InputError("invalid effective settings contract")
        if receipt.get("argv") != argv_list:
            raise ESMFold2InputError("effective settings argv mismatch")
        expected_hashes = {source["used_path"]: source["sha256"] for source in receipt["sources"]}

    if args.device == "cpu":
        raise ESMFold2InputError("CPU execution requires PyTorch ESMFold2 runtime, not colabfold-cuda")
    if args.num_loops < 1:
        raise SystemExit("num_loops must be >= 1")
    if args.num_sampling_steps < 1:
        raise SystemExit("num_sampling_steps must be >= 1")
    if args.num_diffusion_samples < 1:
        raise SystemExit("num_diffusion_samples must be >= 1")
    if args.msa_max_sequences is not None and args.msa_max_sequences < 1:
        raise SystemExit("msa_max_sequences must be >= 1")
    return args, expected_hashes


def prepare_ef2_item_work(
    args: argparse.Namespace,
    *,
    expected_hashes: dict[str, str] | None,
    fold_bundle: Path,
    model_id_or_path: str,
    ccd: Path | None,
    ef2_featurise_bin: str,
    tmp_dir: Path,
) -> dict[str, Any]:
    """Build ephemeral AF3 JSON, sanitized A3Ms, ef2-featurise cmd, and sample job specs."""
    af3_job, manifest_components, protein_chain_a3ms = build_ef2_job_and_msas(
        args,
        expected_hashes=expected_hashes,
    )
    primary_protein = next((c for c in manifest_components if c["type"] == "protein"), None)
    sequence_length = int(primary_protein["sequence_length"]) if primary_protein else 0
    total_polymer_residues = sum(
        int(component.get("sequence_length") or 0) * len(list(iter_chain_ids(component["id"])))
        for component in manifest_components
        if component.get("type") in {"protein", "dna", "rna"}
    )

    tmp_dir = tmp_dir.resolve()
    feat_dir = tmp_dir / "ef2_in"
    raw_out = tmp_dir / "raw_out"
    feat_dir.mkdir(parents=True, exist_ok=True)
    raw_out.mkdir(parents=True, exist_ok=True)

    job_json_path = tmp_dir / f"{args.sequence_name}.af3.json"
    job_json_path.write_text(json.dumps(af3_job, indent=2), encoding="utf-8")

    a3m_paths: list[str] = []
    if any(a3m_text is not None for _, a3m_text in protein_chain_a3ms):
        msa_dir = tmp_dir / "msas"
        msa_dir.mkdir(parents=True, exist_ok=True)
        for idx, (seq, a3m_text) in enumerate(protein_chain_a3ms):
            chain_a3m = msa_dir / f"chain_{idx}.a3m"
            chain_a3m.write_text(
                a3m_text if a3m_text is not None else f">query\n{seq}\n",
                encoding="utf-8",
            )
            a3m_paths.append(str(chain_a3m))

    feat_cmd = [
        ef2_featurise_bin,
        str(feat_dir),
        f"--fold-bundle={fold_bundle}",
        f"--job={job_json_path}",
    ]
    if a3m_paths:
        feat_cmd.append(f"--a3m={','.join(a3m_paths)}")
    if ccd is not None:
        feat_cmd.append(f"--ccd={ccd}")

    base_seed = int(args.seed) if args.seed is not None else 0
    passes = int(args.num_loops) + 1
    sample_specs: list[dict[str, Any]] = []
    for index in range(int(args.num_diffusion_samples)):
        sample_id = f"{args.sequence_name}_{index:03d}"
        sample_seed = base_seed + index
        pdb_name = f"{sample_id}.pdb"
        raw_pdb = raw_out / pdb_name
        raw_conf = raw_out / f"{sample_id}_confidences.json"
        raw_summ = raw_out / f"{sample_id}_summary_confidences.json"
        serve_flags = [
            f"--passes={passes}",
            f"--steps={int(args.num_sampling_steps)}",
            f"--seed={sample_seed}",
            f"--out={raw_pdb}",
        ]
        sample_specs.append({
            "index": index,
            "sample_id": sample_id,
            "sample_seed": sample_seed,
            "pdb_name": pdb_name,
            "raw_pdb": raw_pdb,
            "raw_conf": raw_conf,
            "raw_summ": raw_summ,
            "serve_flags": serve_flags,
        })

    return {
        "args": args,
        "model_id_or_path": model_id_or_path,
        "manifest_components": manifest_components,
        "sequence_length": sequence_length,
        "total_polymer_residues": total_polymer_residues,
        "tmp_dir": tmp_dir,
        "feat_dir": feat_dir,
        "raw_out": raw_out,
        "feat_cmd": feat_cmd,
        "passes": passes,
        "sample_specs": sample_specs,
    }


def finalize_ef2_item_outputs(
    prep: dict[str, Any],
    *,
    output_dir: Path,
) -> dict[str, Any]:
    """Emit PDB, confidence NPZ, per-sample metrics JSON, summary.tsv, and manifest.json."""
    args = prep["args"]
    model_id_or_path = prep["model_id_or_path"]
    manifest_components = prep["manifest_components"]
    sequence_length = prep["sequence_length"]
    total_polymer_residues = prep["total_polymer_residues"]
    raw_out = prep["raw_out"]

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    samples: list[dict[str, Any]] = []
    for spec in prep["sample_specs"]:
        sample_id = spec["sample_id"]
        sample_seed = spec["sample_seed"]
        pdb_name = spec["pdb_name"]
        raw_pdb = spec["raw_pdb"]
        raw_conf = spec["raw_conf"]
        raw_summ = spec["raw_summ"]

        if not raw_pdb.is_file() or not raw_conf.is_file() or not raw_summ.is_file():
            raise RuntimeError(f"cf-ef2 missing expected outputs for {sample_id} in {raw_out}")

        shutil.copyfile(raw_pdb, output_dir / pdb_name)
        confidences = json.loads(raw_conf.read_text(encoding="utf-8"))
        summary = json.loads(raw_summ.read_text(encoding="utf-8"))

        metrics: dict[str, Any] = {
            "sample_id": sample_id,
            "sequence_name": args.sequence_name,
            "sequence_length": sequence_length,
            "total_polymer_residues": total_polymer_residues,
            "component_count": len(manifest_components),
            "components": manifest_components,
            "model_variant": args.model_variant,
            "model_id_or_path": model_id_or_path,
            "local_files_only": args.local_files_only,
            "num_loops": args.num_loops,
            "num_sampling_steps": args.num_sampling_steps,
            "num_diffusion_samples": args.num_diffusion_samples,
            "seed": args.seed,
            "sample_seed": sample_seed,
            "device": "cuda",
            "provider_revision": COLABFOLD_CUDA_COMMIT,
            "pdb": pdb_name,
        }
        metrics.update(_extract_cf_ef2_scalars(summary))
        metrics.update(_retain_cf_ef2_confidence(confidences, summary, output_dir, sample_id))

        metrics_name = f"{sample_id}.metrics.json"
        (output_dir / metrics_name).write_text(
            json.dumps(metrics, indent=2, sort_keys=True, allow_nan=False),
            encoding="utf-8",
        )
        samples.append({"sample_id": sample_id, "pdb": pdb_name, "metrics": metrics_name, **metrics})

    summary_columns = [
        "sample_id",
        "sequence_name",
        "sequence_length",
        "plddt_mean",
        "ptm",
        "iptm",
        "pdb",
        "metrics",
    ]
    summary_lines = ["\t".join(summary_columns)]
    for sample in samples:
        summary_lines.append(
            "\t".join("" if sample.get(col) is None else str(sample.get(col, "")) for col in summary_columns)
        )
    (output_dir / "summary.tsv").write_text("\n".join(summary_lines) + "\n", encoding="utf-8")

    manifest = {
        "schema_version": 2,
        "workflow": "esmfold2",
        "sample_count": len(samples),
        "sequence_name": args.sequence_name,
        "sequence_length": sequence_length,
        "total_polymer_residues": total_polymer_residues,
        "component_count": len(manifest_components),
        "components": manifest_components,
        "model_variant": args.model_variant,
        "model_id_or_path": model_id_or_path,
        "local_files_only": args.local_files_only,
        "samples": samples,
    }
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False),
        encoding="utf-8",
    )
    return manifest


def build_ef2_validation_requests(
    pdbs: Sequence[str],
    msa_files: Sequence[str],
    settings: dict[str, Any],
    raw_root: Path,
) -> list[dict[str, Any]]:
    """Stdlib-only equivalent of run_esmfold2_batch.validation_requests for colabfold_cuda.sif."""
    defaults: dict[str, Any] = dict(
        model_variant="fast",
        num_loops=1,
        num_sampling_steps=25,
        num_diffusion_samples=1,
        device="cuda",
        local_files_only=True,
    )

    def model_value(key: str) -> Any:
        for alias in ("esmfold2_validation_" + key, "esmf_" + key, "esmfold2_" + key, key):
            if settings.get(alias) is not None:
                return settings[alias]
        return None

    keys = vars(build_base_parser().parse_args(["--output-dir", "unused"]))
    for key in keys:
        value = model_value(key)
        if value is not None:
            defaults[key] = value
    if settings.get("esmfold2_validation_variant") is not None:
        defaults["model_variant"] = settings["esmfold2_validation_variant"]

    alignments: dict[str, str] = {}
    supplied_msa = [*msa_files]
    if defaults.get("msa_path"):
        supplied_msa.append(str(defaults["msa_path"]))
    for name in dict.fromkeys(supplied_msa):
        path = Path(name)
        suffix = path.suffix.lower()
        if suffix in {".sto", ".stockholm"}:
            raise ESMFold2InputError("Stockholm MSA requires PyTorch ESMFold2 runtime")
        if suffix != ".a3m" or not path.is_file():
            continue
        _, _, query_seq = sanitize_a3m_for_ef2(path.read_text(encoding="utf-8", errors="replace"))
        if query_seq:
            alignments.setdefault(query_seq, str(path))

    requests: list[dict[str, Any]] = []
    for name in pdbs:
        path = Path(name)
        output = raw_root / path.stem
        output.mkdir(parents=True, exist_ok=True)
        request: dict[str, Any] = dict(
            defaults,
            core_protein_scientific_contract=1,
            sequence_name=path.stem,
            output_dir=str(output),
        )
        components = model_value("complex_components")
        if components is None and defaults.get("complex_components_json"):
            components = json.loads(str(defaults["complex_components_json"]))
        if components is None and defaults.get("complex_components_file"):
            components = json.loads(Path(str(defaults["complex_components_file"])).read_text(encoding="utf-8"))
        if components is None:
            components = parse_pdb_components_from_bytes(
                path.read_bytes(),
                source_label=path.name,
                chain_ids=defaults.get("pdb_chain_ids"),
                include_dna_rna=bool(defaults.get("pdb_include_dna_rna", True)),
                include_ligands=True,
            )
        components = json.loads(json.dumps(components))
        rows = components.get("components", components.get("sequences")) if isinstance(components, dict) else components
        staged: dict[str, str] = {}
        for row in rows:
            if row.get("type") == "protein" and "msa" not in row and not row.get("msa_path"):
                if row.get("sequence") in alignments:
                    row["msa_path"] = alignments[row["sequence"]]
            if row.get("msa_path"):
                staged[row["msa_path"]] = row["msa_path"]
            for key in ("msa_format", "msa_max_sequences", "msa_remove_insertions"):
                if key in defaults:
                    row.setdefault(key, defaults[key])
        request["complex_components"] = components
        for key in ("covalent_bonds", "distogram_conditioning"):
            value = model_value(key)
            if value is not None:
                request[key] = value
        request.pop("msa_path", None)
        request.pop("pdb_sequence_path", None)
        request.pop("sequence", None)
        request.pop("complex_components_json", None)
        request.pop("complex_components_file", None)
        argv, receipt = compile_workflow_request(request, staged)
        receipt_path = output / "effective_settings.json"
        receipt_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
        requests.append({"argv": argv, "receipt": str(receipt_path.resolve())})
    return requests


def normalize_cf_ef2_validation_outputs(
    design_dir: Path,
    raw_root: Path,
    output_dir: Path,
) -> dict[str, Any]:
    """Stdlib-only PDB normalizer matching normalize_esmfold2_validation.py for cf-ef2 outputs."""
    designs = sorted(Path(design_dir).glob("*.pdb"))
    if not designs:
        raise ValueError(f"No design PDB files found under {design_dir}")

    def _local_artifact(directory: Path, name: object, suffix: str) -> Path:
        if not isinstance(name, str) or not name or Path(name).name != name or not name.endswith(suffix):
            raise ValueError(f"Invalid ESMFold2 artifact name: {name!r}")
        artifact = directory / name
        if not artifact.is_file() or artifact.is_symlink():
            raise ValueError(f"Missing or unsafe ESMFold2 artifact: {artifact}")
        return artifact

    validated: list[tuple[Path, list[tuple[str, Path, dict[str, Any]]]]] = []
    for design_pdb in designs:
        design_name = design_pdb.stem
        prediction_dir = Path(raw_root) / design_name
        manifest = json.loads((prediction_dir / "manifest.json").read_text(encoding="utf-8"))
        rows = manifest.get("samples")
        if (
            manifest.get("schema_version") != 2
            or manifest.get("workflow") != "esmfold2"
            or manifest.get("sequence_name") != design_name
            or not isinstance(rows, list)
            or not rows
            or manifest.get("sample_count") != len(rows)
        ):
            raise ValueError(f"Invalid ESMFold2 sample manifest for {design_name}")
        samples: list[tuple[str, Path, dict[str, Any]]] = []
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError(f"Invalid ESMFold2 sample record for {design_name}")
            sample_id = row.get("sample_id")
            if (
                not isinstance(sample_id, str)
                or not sample_id.startswith(f"{design_name}_")
                or not sample_id[len(design_name) + 1:].isdigit()
                or sample_id in seen
                or row.get("sequence_name") != design_name
            ):
                raise ValueError(f"Invalid or duplicate ESMFold2 sample identity: {sample_id!r}")
            seen.add(sample_id)
            if row.get("cif") is not None or row.get("pdb") is None:
                raise ValueError(f"cf-ef2 normalizer requires PDB-only sample for {sample_id}")
            structure = _local_artifact(prediction_dir, row.get("pdb"), ".pdb")
            metrics_file = _local_artifact(prediction_dir, row.get("metrics"), ".metrics.json")
            if structure.name != f"{sample_id}.pdb" or metrics_file.name != f"{sample_id}.metrics.json":
                raise ValueError(f"ESMFold2 sample peers disagree for {sample_id}")
            metrics = json.loads(metrics_file.read_text(encoding="utf-8"))
            if (
                not isinstance(metrics, dict)
                or metrics.get("sample_id") != sample_id
                or metrics.get("sequence_name") != design_name
                or metrics.get("pdb") != structure.name
                or metrics.get("cif") is not None
            ):
                raise ValueError(f"ESMFold2 sample metrics disagree for {sample_id}")
            samples.append((sample_id, structure, metrics))
        observed_structures = (
            {p.name for p in prediction_dir.glob("*.cif")}
            | {p.name for p in prediction_dir.glob("*.pdb")}
        )
        expected_structures = {s[1].name for s in samples}
        if (
            observed_structures != expected_structures
            or {p.name for p in prediction_dir.glob("*.metrics.json")} != {f"{s[0]}.metrics.json" for s in samples}
        ):
            raise ValueError(f"Unlisted ESMFold2 sample artifacts for {design_name}")
        validated.append((design_pdb, samples))

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    for design_pdb, samples in validated:
        for sample_id, structure_path, metrics in samples:
            output_pdb = output_dir / f"{sample_id}_esmfold2.pdb"
            output_metrics = output_dir / f"{sample_id}_esmfold2.metrics.json"
            shutil.copy2(structure_path, output_pdb)
            out_metrics = dict(metrics)
            if out_metrics.get("native_confidence"):
                confidence = structure_path.parent / str(out_metrics["native_confidence"])
                if confidence.is_file():
                    output_confidence = output_dir / f"{sample_id}_esmfold2.confidence.npz"
                    shutil.copy2(confidence, output_confidence)
                    out_metrics["native_confidence"] = output_confidence.name
            normalized = {
                **out_metrics,
                "workflow": "esmfold2",
                "engine": "esmfold2",
                "source_design_pdb": design_pdb.name,
                "predicted_pdb": output_pdb.name,
                "predicted_cif": None,
                "validation_semantics": "sequence_and_complex_cofold",
                "binding_confidence_metric": None,
                "binding_confidence_reason": "ESMFold2 does not provide ipSAE; iPTM is not used as a substitute.",
            }
            output_metrics.write_text(json.dumps(normalized, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            records.append(normalized)

    summary = {
        "engine": "esmfold2",
        "design_count": len(designs),
        "sample_count": len(records),
        "binding_confidence_metric": None,
        "binding_confidence_reason": "ESMFold2 does not provide ipSAE; iPTM is not used as a substitute.",
        "records": records,
    }
    (output_dir / "esmfold2_validation_summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    receipt_path = os.environ.get("BMS_ESMFOLD2_EFFECTIVE_SETTINGS")
    args, expected_hashes = parse_and_validate_ef2_invocation(raw_argv, receipt_path=receipt_path)

    gpu_count_raw = getattr(args, "gpu_count", None)
    if gpu_count_raw is None:
        gpu_count_raw = int(os.environ.get("BMS_CF_ESMFOLD2_GPU_COUNT", "1") or "1")
    gpu_count = int(gpu_count_raw)
    if gpu_count < 1:
        raise SystemExit("gpu_count must be >= 1")

    weights_dir = resolve_weights_dir(getattr(args, "weights_dir", "") or None)
    ccd = resolve_ccd_path(getattr(args, "ccd", "") or None)
    fold_bundle, esmc_bundle, model_id_or_path = resolve_ef2_bundles(
        weights_dir,
        model_variant=args.model_variant,
        model_id_or_path=args.model_id_or_path,
    )
    ef2_featurise_bin = getattr(args, "ef2_featurise_bin", None) or os.environ.get("BMS_CF_EF2_FEATURISE_BIN", "ef2-featurise")
    cf_ef2_bin = getattr(args, "cf_ef2_bin", None) or os.environ.get("BMS_CF_EF2_BIN", "cf-ef2")

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Keep ALL ephemeral featurise/raw files outside output_dir so _validate_esmfold2_inventory
    # never observes stray undeclared files!
    cwd_tmp = Path.cwd() / "tmp"
    tmp_parent = cwd_tmp if (cwd_tmp.is_dir() and os.access(cwd_tmp, os.W_OK | os.X_OK)) else Path(tempfile.gettempdir())
    with tempfile.TemporaryDirectory(prefix="cf-ef2-", dir=tmp_parent) as tmp_dir_str:
        prep = prepare_ef2_item_work(
            args,
            expected_hashes=expected_hashes,
            fold_bundle=fold_bundle,
            model_id_or_path=model_id_or_path,
            ccd=ccd,
            ef2_featurise_bin=ef2_featurise_bin,
            tmp_dir=Path(tmp_dir_str),
        )
        feat_dir = prep["feat_dir"]
        feat_cmd = prep["feat_cmd"]
        passes = prep["passes"]

        # Stage 1: ef2-featurise with --fold-bundle so contactBinsFor matches the 64-bin distogram
        print(f"[cf-ef2] Stage 1: {' '.join(feat_cmd)}", flush=True)
        subprocess.run(feat_cmd, check=True)

        # Stage 2: cf-ef2 across num_diffusion_samples with deterministic seed + k
        for spec in prep["sample_specs"]:
            index = spec["index"]
            sample_seed = spec["sample_seed"]
            raw_pdb = spec["raw_pdb"]
            fold_cmd = [
                cf_ef2_bin,
                str(feat_dir),
                f"--fold-bundle={fold_bundle}",
                f"--esmc-bundle={esmc_bundle}",
                f"--passes={passes}",
                f"--steps={int(args.num_sampling_steps)}",
                f"--seed={sample_seed}",
                f"--out={raw_pdb}",
            ]
            if gpu_count > 1:
                fold_cmd.append(f"--gpus={gpu_count}")
            print(f"[cf-ef2] Stage 2 sample {index}: {' '.join(fold_cmd)}", flush=True)
            subprocess.run(fold_cmd, check=True)

        manifest = finalize_ef2_item_outputs(prep, output_dir=output_dir)

    print(
        json.dumps(
            {
                "workflow": "esmfold2",
                "dialect": COLABFOLD_CUDA_EF2_DIALECT,
                "sample_count": manifest["sample_count"],
                "component_count": manifest["component_count"],
                "output_dir": str(output_dir),
            },
            sort_keys=True,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ESMFold2InputError as exc:
        print(f"ESMFold2 input error: {exc}", file=sys.stderr)
        raise SystemExit(2)
