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
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

try:
    import numpy as np
except ImportError:  # pragma: no cover - stdlib-only fallback
    np = None

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from run_esmfold2_inference import (
    DEFAULT_FAST_MODEL,
    DEFAULT_FULL_MODEL,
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
COLABFOLD_CUDA_COMMIT = "b3b5187eb624132aa8ab1593cad1dd4793c9d7d9"

_DEFAULT_WEIGHTS_CANDIDATES = (
    "/cf_weights",
    "/weights/colabfold_cuda",
)
_DEFAULT_CCD_CANDIDATES = (
    "/weights/protenix/common/components.cif",
    "/weights/opendde/common/components.cif",
    "/protenix_weights/common/components.cif",
    "/cf_weights/components.cif",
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


def _configured_weights_roots() -> list[Path]:
    roots: list[Path] = []
    for env_key in ("BMS_WEIGHTS_ROOT", "BMS_WEIGHTS_DIR"):
        raw = os.environ.get(env_key, "").strip()
        if raw:
            roots.append(Path(raw).expanduser())
    for env_key in ("BMS_DATA_ROOT", "BMS_DATA_DIR", "BMS_DATA"):
        raw = os.environ.get(env_key, "").strip()
        if raw:
            roots.append(Path(raw).expanduser() / "weights")
    roots.append(Path.home() / ".biomodstack" / "weights")
    return roots


def resolve_weights_dir(explicit: str | None = None) -> Path:
    candidates: list[str] = []
    if explicit and explicit.strip():
        candidates.append(explicit.strip())
    env_dir = os.environ.get("BMS_CF_WEIGHTS_DIR", "").strip()
    if env_dir:
        candidates.append(env_dir)
    candidates.extend(_DEFAULT_WEIGHTS_CANDIDATES)
    for root in _configured_weights_roots():
        candidates.append(str(root / "colabfold_cuda"))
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
    for root in _configured_weights_roots():
        candidates.append(str(root / "protenix/common/components.cif"))
        candidates.append(str(root / "opendde/common/components.cif"))
    for cand in candidates:
        p = Path(cand)
        if p.is_file():
            return p
    return None


_ESMFOLD2_BUILTIN_RESETTABLE_IDS = frozenset({
    "biohub/esmfold2-fast",
    "biohub/esmfold2",
    "biohub/esmfold2.1-fast",
    "biohub/esmfold2.1",
    "ef2.1-fast",
    "ef2.1",
})


def _clean_ef2_str(val: Any) -> str:
    return val.strip() if isinstance(val, str) else ""


def resolve_ef2_model_selection(
    *,
    model_variant: str = "",
    model_id_or_path: str = "",
    settings: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Single authoritative ESMFold2 Full vs Fast selection for colabfold_cuda adapter.

    Matches ``colabfold_cuda_policy.resolve_esmfold2_model_selection``:
    - Explicit supported Full/Fast IDs (e.g. ``biohub/ESMFold2.1``, ``ef2.1``,
      ``biohub/ESMFold2.1-Fast``, ``ef2.1-fast``) take precedence over ``model_variant``
      and never inherit default Fast weights.
    - For legacy/cloned settings dicts where visible UI ``model_variant`` is explicitly
      set and ``model_id_or_path`` is blank/omitted, UI ``model_variant`` overrides
      a stale prefixed built-in default in ``esmf_model_id_or_path``.
    - Custom / non-2.1 model IDs fail closed instead of falling back to Fast.
    """
    explicit_id = ""
    raw_variant = ""
    selection_source = "default"

    if isinstance(settings, Mapping):
        val_id = _clean_ef2_str(settings.get("esmfold2_validation_model_id_or_path"))
        ui_id = _clean_ef2_str(settings.get("model_id_or_path"))
        esmf_id = _clean_ef2_str(settings.get("esmf_model_id_or_path"))
        val_var = _clean_ef2_str(settings.get("esmfold2_validation_variant"))
        ui_var = _clean_ef2_str(settings.get("model_variant"))
        esmf_var = _clean_ef2_str(settings.get("esmf_model_variant"))
        ui_var_present = "model_variant" in settings and bool(ui_var)
        ui_id_present = "model_id_or_path" in settings and bool(ui_id)

        if val_id:
            explicit_id = val_id
            selection_source = "explicit_validation_model_id"
        elif ui_id_present:
            explicit_id = ui_id
            selection_source = "explicit_model_id"
        elif esmf_id:
            if ui_var_present and not ui_id_present and esmf_id.lower() in _ESMFOLD2_BUILTIN_RESETTABLE_IDS:
                explicit_id = ""
                selection_source = "ui_variant_overrode_legacy_default"
            else:
                explicit_id = esmf_id
                selection_source = "explicit_esmf_model_id"

        if val_var:
            raw_variant = val_var
            if not explicit_id and selection_source == "default":
                selection_source = "validation_variant"
        elif ui_var:
            raw_variant = ui_var
            if not explicit_id and selection_source == "default":
                selection_source = "model_variant"
        elif esmf_var:
            raw_variant = esmf_var
            if not explicit_id and selection_source == "default":
                selection_source = "esmf_model_variant"
    else:
        explicit_id = _clean_ef2_str(model_id_or_path)
        raw_variant = _clean_ef2_str(model_variant)
        if explicit_id:
            selection_source = "explicit_model_id"
        elif raw_variant:
            selection_source = "model_variant"

    if explicit_id:
        norm_id = explicit_id.lower()
        if norm_id in ("biohub/esmfold2.1", "ef2.1"):
            return {
                "variant_name": "full",
                "effective_variant": "ef2.1",
                "model_id_or_path": DEFAULT_FULL_MODEL,
                "bundle_name": "af3am-esmfold2_1",
                "esmc_bundle_name": "af3am-esmc",
                "selection_source": selection_source,
            }
        if norm_id in ("biohub/esmfold2.1-fast", "ef2.1-fast"):
            return {
                "variant_name": "fast",
                "effective_variant": "ef2.1-fast",
                "model_id_or_path": DEFAULT_FAST_MODEL,
                "bundle_name": "af3am-esmfold2_1_fast",
                "esmc_bundle_name": "af3am-esmc",
                "selection_source": selection_source,
            }
        raise ESMFold2InputError(
            f"Unsupported colabfold-cuda ESMFold2 model_id_or_path: {explicit_id!r}"
        )

    norm_var = (raw_variant or "fast").lower()
    if norm_var in ("full", "ef2.1", "biohub/esmfold2.1"):
        return {
            "variant_name": "full",
            "effective_variant": "ef2.1",
            "model_id_or_path": DEFAULT_FULL_MODEL,
            "bundle_name": "af3am-esmfold2_1",
            "esmc_bundle_name": "af3am-esmc",
            "selection_source": selection_source,
        }
    if norm_var in ("fast", "ef2.1-fast", "biohub/esmfold2.1-fast"):
        return {
            "variant_name": "fast",
            "effective_variant": "ef2.1-fast",
            "model_id_or_path": DEFAULT_FAST_MODEL,
            "bundle_name": "af3am-esmfold2_1_fast",
            "esmc_bundle_name": "af3am-esmc",
            "selection_source": selection_source,
        }
    raise ESMFold2InputError(
        f"Unsupported colabfold-cuda ESMFold2 model_variant: {raw_variant!r}"
    )


def resolve_ef2_bundles(
    weights_dir: Path,
    *,
    model_variant: str,
    model_id_or_path: str,
) -> tuple[Path, Path, str]:
    sel = resolve_ef2_model_selection(
        model_variant=model_variant,
        model_id_or_path=model_id_or_path,
    )
    fold_bundle = weights_dir / sel["bundle_name"]
    esmc_bundle = weights_dir / sel["esmc_bundle_name"]
    if not fold_bundle.is_dir():
        raise FileNotFoundError(f"Missing pre-decompressed ESMFold2 bundle: {fold_bundle}")
    if not esmc_bundle.is_dir():
        raise FileNotFoundError(f"Missing pre-decompressed ESM-C bundle: {esmc_bundle}")
    return fold_bundle, esmc_bundle, sel["model_id_or_path"]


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
    states: dict[str, str] = {
        "plddt": "unavailable",
        "pae": "unavailable",
        "pair_chains_iptm": "unavailable",
        "distogram": "unavailable",
        "residue_index": "unavailable",
        "entity_id": "unavailable",
    }
    if np is None:
        return {
            "confidence_dialect": COLABFOLD_CUDA_EF2_DIALECT,
            "confidence_states": states,
        }
    arrays: dict[str, Any] = {}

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
        for action in parser._actions:
            if "--output-dir" in action.option_strings:
                action.required = False
                action.default = ""
        parser.add_argument("--gpu-count", "--gpus", dest="gpu_count", type=int, default=None)
        parser.add_argument("--weights-dir", "--cf-weights-dir", dest="weights_dir", default="")
        parser.add_argument("--ccd", default="")
        parser.add_argument("--ef2-featurise-bin", default="")
        parser.add_argument("--cf-ef2-bin", default="")
        parser.add_argument("--output-format", "--output_format", dest="output_format", choices=["pdb", "cif"], default="pdb")
        parser.add_argument("--fasta", type=Path, default=None, help="Single- or multi-record FASTA input")
        parser.add_argument("--pdbs", type=Path, nargs="+", default=None, help="One or more PDB sequence sources")
        parser.add_argument("--pdb-dir", type=Path, default=None, help="Directory of PDB sequence sources")
        parser.add_argument("--batch-manifest", type=Path, default=None, help="JSON manifest of ESMFold2 batch entries or requests")
        parser.add_argument("--request-file", type=Path, default=None, help="JSON list of {argv, receipt?} requests")
        parser.add_argument("--work-dir", type=Path, default=None)
        parser.add_argument("--no-fp8", action="store_true", default=False)
        parser.add_argument("--no-serve", action="store_true", default=False)
        parser.add_argument("--dry-run", action="store_true", default=False)
    return parser


EF2_SHORT_PAIR_TIMES = 18
EF2_PAIR_CHANNELS = 256
EF2_6B_BASE_BYTES = int(9.0 * 1024**3)
EF2_SMALL_BASE_BYTES = int(1.2 * 1024**3)
EF2_CONSERVATIVE_6B_TOKEN_CLIFF = 550


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _parse_cc_int(raw: str) -> int | None:
    text = raw.strip()
    if not text:
        return None
    if "." in text:
        parts = text.split(".", 1)
        try:
            return int(parts[0]) * 10 + int(parts[1])
        except ValueError:
            return None
    try:
        return int(text)
    except ValueError:
        return None


def query_ef2_gpu_profile() -> tuple[int | None, int | None, int | None]:
    """Return (compute_cap_int, free_bytes, total_bytes) for visible GPU(s)."""
    cc_override = os.environ.get("BMS_CF_ESMFOLD2_GPU_CC", "").strip()
    free_override = os.environ.get("BMS_CF_ESMFOLD2_FREE_VRAM_MIB", "").strip()
    total_override = os.environ.get("BMS_CF_ESMFOLD2_TOTAL_VRAM_MIB", "").strip()
    if cc_override or free_override or total_override:
        cc_val = _parse_cc_int(cc_override) if cc_override else None
        free_val = int(float(free_override) * 1024 * 1024) if free_override else None
        total_val = int(float(total_override) * 1024 * 1024) if total_override else free_val
        return cc_val, free_val, total_val

    if shutil.which("nvidia-smi") is None:
        return None, None, None
    try:
        with subprocess.Popen(
            [
                "nvidia-smi",
                "--query-gpu=index,compute_cap,memory.free,memory.total",
                "--format=csv,noheader,nounits",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ) as proc:
            stdout_text, _ = proc.communicate(timeout=5)
            rc = proc.returncode
    except (OSError, subprocess.SubprocessError):
        return None, None, None
    if rc != 0 or not isinstance(stdout_text, str) or not stdout_text.strip():
        return None, None, None

    rows: list[tuple[str, int | None, int | None, int | None]] = []
    for line in stdout_text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            continue
        idx_str, cc_s, free_s, total_s = parts[:4]
        try:
            free_b = int(float(free_s) * 1024 * 1024)
            total_b = int(float(total_s) * 1024 * 1024)
        except ValueError:
            continue
        rows.append((idx_str, _parse_cc_int(cc_s), free_b, total_b))
    if not rows:
        return None, None, None

    vis_raw = os.environ.get("CUDA_VISIBLE_DEVICES", "").strip()
    selected = rows
    if vis_raw and vis_raw.lower() not in {"all", "void", "none"}:
        vis_tokens = [tok.strip() for tok in vis_raw.split(",") if tok.strip()]
        filtered = [r for r in rows if r[0] in vis_tokens]
        if filtered:
            selected = filtered

    # Pick the tightest visible GPU (smallest free VRAM); prefer FP8-capable cc if mixed.
    min_free = min(r[2] for r in selected if r[2] is not None)
    min_total = min(r[3] for r in selected if r[3] is not None)
    ccs = [r[1] for r in selected if r[1] is not None]
    fp8_ccs = [c for c in ccs if c >= 89 and c != 90]
    chosen_cc = fp8_ccs[0] if fp8_ccs else (ccs[0] if ccs else None)
    return chosen_cc, min_free, min_total


def should_use_ef2_no_fp8(
    *,
    gpu_count: int,
    total_tokens: int,
    model_id_or_path: str = "",
    explicit_no_fp8: bool = False,
    gpu_profile: tuple[int | None, int | None, int | None] | None = None,
) -> tuple[bool, str | None]:
    """Return (use_no_fp8, reason).

    Upstream b3b5187 fixed the sharded.cuh:278 FP8 crash and BMS Patch 3 unlocks
    towerLent + ef2Pair16 (6x) on Ada/Blackwell, so --no-fp8 is only enabled when
    explicitly requested via --no-fp8 or BMS_CF_ESMFOLD2_NO_FP8.
    """
    _ = (gpu_count, total_tokens, model_id_or_path, gpu_profile)
    if explicit_no_fp8 or _env_truthy("BMS_CF_ESMFOLD2_NO_FP8"):
        return True, "explicit_no_fp8"
    return False, None


def build_cf_ef2_serve_server_cmd(
    *,
    cf_ef2_bin: str,
    fold_bundle: Path,
    esmc_bundle: Path,
    serve_dir: Path,
    no_fp8: bool = False,
) -> list[str]:
    """Build single-GPU resident `cf-ef2 --serve=<dir>` command on :ro weights."""
    cmd = [
        cf_ef2_bin,
        "-",
        f"--fold-bundle={fold_bundle}",
        f"--esmc-bundle={esmc_bundle}",
        f"--serve={serve_dir}",
    ]
    if no_fp8:
        cmd.append("--no-fp8")
    return cmd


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
    output_format: str = "pdb",
) -> dict[str, Any]:
    """Build ephemeral AF3 JSON, sanitized A3Ms, ef2-featurise cmd, and sample job specs."""
    fmt = str(output_format or "pdb").strip().lower()
    if fmt not in {"pdb", "cif"}:
        raise ValueError(f"Unsupported ESMFold2 output_format: {output_format!r}")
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
        struct_name = f"{sample_id}.{fmt}"
        raw_struct = raw_out / struct_name
        raw_conf = raw_out / f"{sample_id}_confidences.json"
        raw_summ = raw_out / f"{sample_id}_summary_confidences.json"
        serve_flags = [
            f"--passes={passes}",
            f"--steps={int(args.num_sampling_steps)}",
            f"--seed={sample_seed}",
            f"--out={raw_struct}",
        ]
        sample_specs.append({
            "index": index,
            "sample_id": sample_id,
            "sample_seed": sample_seed,
            "output_format": fmt,
            "struct_name": struct_name,
            "raw_struct": raw_struct,
            "pdb_name": struct_name,
            "raw_pdb": raw_struct,
            "raw_conf": raw_conf,
            "raw_summ": raw_summ,
            "serve_flags": serve_flags,
        })

    return {
        "args": args,
        "output_format": fmt,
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
    """Emit structure (PDB or CIF), confidence NPZ, per-sample metrics JSON, summary.tsv, and manifest.json."""
    args = prep["args"]
    fmt = str(prep.get("output_format") or "pdb").strip().lower()
    if fmt not in {"pdb", "cif"}:
        raise ValueError(f"Unsupported ESMFold2 output_format: {fmt!r}")
    model_id_or_path = prep["model_id_or_path"]
    effective_sel = resolve_ef2_model_selection(
        model_variant=args.model_variant,
        model_id_or_path=model_id_or_path,
    )
    effective_model_variant = effective_sel["variant_name"]
    effective_model_id = effective_sel["model_id_or_path"]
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
        struct_name = spec.get("struct_name", spec["pdb_name"])
        raw_struct = spec.get("raw_struct", spec["raw_pdb"])
        raw_conf = spec["raw_conf"]
        raw_summ = spec["raw_summ"]

        if not raw_struct.is_file() or not raw_conf.is_file() or not raw_summ.is_file():
            raise RuntimeError(f"cf-ef2 missing expected outputs for {sample_id} in {raw_out}")

        shutil.copyfile(raw_struct, output_dir / struct_name)
        confidences = json.loads(raw_conf.read_text(encoding="utf-8"))
        summary = json.loads(raw_summ.read_text(encoding="utf-8"))

        metrics: dict[str, Any] = {
            "sample_id": sample_id,
            "sequence_name": args.sequence_name,
            "sequence_length": sequence_length,
            "total_polymer_residues": total_polymer_residues,
            "component_count": len(manifest_components),
            "components": manifest_components,
            "model_variant": effective_model_variant,
            "model_id_or_path": effective_model_id,
            "local_files_only": args.local_files_only,
            "num_loops": args.num_loops,
            "num_sampling_steps": args.num_sampling_steps,
            "num_diffusion_samples": args.num_diffusion_samples,
            "seed": args.seed,
            "sample_seed": sample_seed,
            "device": "cuda",
            "provider_revision": COLABFOLD_CUDA_COMMIT,
            fmt: struct_name,
        }
        metrics.update(_extract_cf_ef2_scalars(summary))
        metrics.update(_retain_cf_ef2_confidence(confidences, summary, output_dir, sample_id))

        metrics_name = f"{sample_id}.metrics.json"
        (output_dir / metrics_name).write_text(
            json.dumps(metrics, indent=2, sort_keys=True, allow_nan=False),
            encoding="utf-8",
        )
        samples.append({"sample_id": sample_id, fmt: struct_name, "metrics": metrics_name, **metrics})

    summary_columns = [
        "sample_id",
        "sequence_name",
        "sequence_length",
        "plddt_mean",
        "ptm",
        "iptm",
        fmt,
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
        "model_variant": effective_model_variant,
        "model_id_or_path": effective_model_id,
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
    resolved_val_sel = resolve_ef2_model_selection(settings=settings)
    defaults["model_variant"] = resolved_val_sel["variant_name"]
    defaults["model_id_or_path"] = resolved_val_sel["model_id_or_path"]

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


def _sanitize_entry_name(raw_name: str, fallback: str) -> str:
    token = (raw_name or "").strip().split()[0] if (raw_name or "").strip() else ""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", token).strip("._-")
    if not safe or safe in {".", ".."}:
        return fallback
    return safe


def parse_fasta_records(fasta_path: Path) -> list[tuple[str, str]]:
    """Parse one or more protein FASTA records with safe, deduplicated names."""
    path = Path(fasta_path).expanduser()
    if not path.is_file():
        raise ESMFold2InputError(f"FASTA file not found: {path}")
    raw_text = path.read_bytes().replace(b"\x00", b"").decode("utf-8", errors="replace")

    raw_records: list[tuple[str, str]] = []
    current_header: str | None = None
    seq_parts: list[str] = []

    def _flush() -> None:
        nonlocal current_header, seq_parts
        if current_header is None:
            return
        seq = "".join(seq_parts).strip()
        if seq:
            raw_records.append((current_header, seq))
        current_header = None
        seq_parts = []

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(">"):
            _flush()
            current_header = line[1:].strip()
        else:
            if current_header is None:
                current_header = f"seq_{len(raw_records) + 1}"
            seq_parts.append(line)
    _flush()

    if not raw_records:
        raise ESMFold2InputError(f"FASTA file contains no sequences: {path}")

    deduped: list[tuple[str, str]] = []
    seen: dict[str, int] = {}
    for idx, (header, seq) in enumerate(raw_records, start=1):
        base = _sanitize_entry_name(header, f"seq_{idx}")
        count = seen.get(base, 0) + 1
        seen[base] = count
        name = base if count == 1 else f"{base}_{count}"
        deduped.append((name, normalize_sequence(seq)))
    return deduped


def _build_entry_argv_from_args(
    args: argparse.Namespace,
    *,
    sequence_name: str,
    output_dir: Path,
    sequence: str = "",
    pdb_sequence_path: str = "",
    complex_components_file: str = "",
    complex_components_json: str = "",
    overrides: dict[str, Any] | None = None,
) -> list[str]:
    ov = overrides or {}
    eff_seq = ov.get("sequence", sequence)
    eff_pdb = ov.get("pdb_sequence_path", pdb_sequence_path)
    eff_comp_file = ov.get("complex_components_file", complex_components_file)
    eff_comp_json = ov.get("complex_components_json", complex_components_json)
    eff_variant = str(ov.get("model_variant", args.model_variant))
    eff_model_id = str(ov.get("model_id_or_path", args.model_id_or_path) or "")
    eff_local_only = parse_bool(ov.get("local_files_only", args.local_files_only))
    eff_loops = int(ov.get("num_loops", args.num_loops))
    eff_steps = int(ov.get("num_sampling_steps", args.num_sampling_steps))
    eff_samples = int(ov.get("num_diffusion_samples", args.num_diffusion_samples))
    eff_seed = ov["seed"] if "seed" in ov else args.seed
    eff_device = str(ov.get("device", args.device))
    eff_chain_id = str(ov.get("chain_id", args.chain_id))
    eff_pdb_chains = str(ov.get("pdb_chain_ids", args.pdb_chain_ids) or "")
    eff_pdb_dna_rna = parse_bool(ov.get("pdb_include_dna_rna", args.pdb_include_dna_rna))
    eff_msa_path = str(ov.get("msa_path", args.msa_path) or "")
    eff_msa_format = str(ov.get("msa_format", args.msa_format))
    eff_msa_max = ov["msa_max_sequences"] if "msa_max_sequences" in ov else args.msa_max_sequences
    eff_msa_rm_ins = parse_bool(ov.get("msa_remove_insertions", args.msa_remove_insertions))

    argv: list[str] = [
        "--sequence-name", str(sequence_name),
        "--output-dir", str(output_dir),
        "--model-variant", eff_variant,
        "--local-files-only", "true" if eff_local_only else "false",
        "--num-loops", str(eff_loops),
        "--num-sampling-steps", str(eff_steps),
        "--num-diffusion-samples", str(eff_samples),
        "--device", eff_device,
    ]
    if eff_model_id:
        argv.extend(["--model-id-or-path", eff_model_id])
    if eff_seed is not None:
        argv.extend(["--seed", str(int(eff_seed))])
    if eff_seq:
        argv.extend(["--sequence", str(eff_seq), "--chain-id", eff_chain_id])
    if eff_pdb:
        argv.extend([
            "--pdb-sequence-path", str(eff_pdb),
            "--pdb-include-dna-rna", "true" if eff_pdb_dna_rna else "false",
        ])
        if eff_pdb_chains:
            argv.extend(["--pdb-chain-ids", eff_pdb_chains])
    if eff_comp_file:
        argv.extend(["--complex-components-file", str(eff_comp_file)])
    if eff_comp_json:
        argv.extend(["--complex-components-json", str(eff_comp_json)])
    if eff_msa_path:
        argv.extend([
            "--msa-path", eff_msa_path,
            "--msa-format", eff_msa_format,
            "--msa-remove-insertions", "true" if eff_msa_rm_ins else "false",
        ])
        if eff_msa_max is not None:
            argv.extend(["--msa-max-sequences", str(int(eff_msa_max))])
    for attr, flag in (
        ("dna_sequence", "--dna-sequence"),
        ("dna_chain_id", "--dna-chain-id"),
        ("rna_sequence", "--rna-sequence"),
        ("rna_chain_id", "--rna-chain-id"),
        ("ligand_smiles", "--ligand-smiles"),
        ("ligand_ccd", "--ligand-ccd"),
        ("ligand_chain_id", "--ligand-chain-id"),
    ):
        val = ov.get(attr, getattr(args, attr, ""))
        if val and (attr.endswith("_sequence") or attr.startswith("ligand_") and not attr.endswith("_chain_id")):
            argv.extend([flag, str(val)])
            chain_attr = attr.replace("_sequence", "_chain_id").replace("_smiles", "_chain_id").replace("_ccd", "_chain_id")
            chain_flag = "--" + chain_attr.replace("_", "-")
            chain_val = ov.get(chain_attr, getattr(args, chain_attr, ""))
            if chain_val and chain_flag not in argv:
                argv.extend([chain_flag, str(chain_val)])
    return argv


def build_ef2_multi_entry_requests(
    args: argparse.Namespace,
    *,
    explicit_sequence_name: bool = False,
) -> list[dict[str, Any]]:
    """Expand --fasta, --pdbs, --pdb-dir, --batch-manifest, or --request-file into request items."""
    fasta_path = getattr(args, "fasta", None)
    pdbs_list = getattr(args, "pdbs", None)
    pdb_dir = getattr(args, "pdb_dir", None)
    batch_manifest = getattr(args, "batch_manifest", None)
    request_file = getattr(args, "request_file", None)

    sources = [x for x in (fasta_path, pdbs_list, pdb_dir, batch_manifest, request_file) if x]
    if len(sources) > 1:
        raise ESMFold2InputError(
            "Specify only one of --fasta, --pdbs, --pdb-dir, --batch-manifest, or --request-file"
        )

    if fasta_path is not None:
        if not str(args.output_dir or "").strip():
            raise SystemExit("--output-dir is required with --fasta")
        out_root = Path(args.output_dir)
        records = parse_fasta_records(fasta_path)
        requests: list[dict[str, Any]] = []
        for rec_name, seq in records:
            entry_name = args.sequence_name if (len(records) == 1 and explicit_sequence_name) else rec_name
            entry_out = out_root if len(records) == 1 else (out_root / entry_name)
            requests.append({
                "argv": _build_entry_argv_from_args(
                    args,
                    sequence_name=entry_name,
                    output_dir=entry_out,
                    sequence=seq,
                ),
            })
        return requests

    if pdbs_list or pdb_dir is not None:
        if not str(args.output_dir or "").strip():
            raise SystemExit("--output-dir is required with --pdbs/--pdb-dir")
        out_root = Path(args.output_dir)
        if pdb_dir is not None:
            pdb_paths = sorted(p for p in Path(pdb_dir).iterdir() if p.is_file() and p.suffix.lower() == ".pdb")
        else:
            pdb_paths = [Path(p) for p in pdbs_list]
        if not pdb_paths:
            raise ESMFold2InputError("No PDB files found for ESMFold2 batch")
        requests = []
        for pdb_p in pdb_paths:
            entry_name = args.sequence_name if (len(pdb_paths) == 1 and explicit_sequence_name) else _sanitize_entry_name(pdb_p.stem, "entry")
            entry_out = out_root if len(pdb_paths) == 1 else (out_root / entry_name)
            requests.append({
                "argv": _build_entry_argv_from_args(
                    args,
                    sequence_name=entry_name,
                    output_dir=entry_out,
                    pdb_sequence_path=str(pdb_p.expanduser().resolve()),
                ),
            })
        return requests

    manifest_path = batch_manifest or request_file
    assert manifest_path is not None
    raw = json.loads(Path(manifest_path).expanduser().read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        items = raw.get("requests") if "requests" in raw else raw.get("entries")
        if not isinstance(items, list) or not items:
            raise ESMFold2InputError(f"Batch manifest must contain non-empty 'requests' or 'entries': {manifest_path}")
    elif isinstance(raw, list) and raw:
        items = raw
    else:
        raise ESMFold2InputError(f"Batch manifest must be a non-empty JSON list or object: {manifest_path}")

    requests = []
    for idx, entry in enumerate(items, start=1):
        if not isinstance(entry, dict):
            raise ESMFold2InputError(f"Batch entry #{idx} must be a JSON object")
        if isinstance(entry.get("argv"), list):
            req_item: dict[str, Any] = {"argv": [str(tok) for tok in entry["argv"]]}
            if entry.get("receipt"):
                req_item["receipt"] = str(entry["receipt"])
            if entry.get("output_format"):
                req_item["output_format"] = str(entry["output_format"])
            requests.append(req_item)
            continue
        entry_name = _sanitize_entry_name(str(entry.get("sequence_name") or entry.get("name") or f"entry_{idx}"), f"entry_{idx}")
        entry_out_raw = entry.get("output_dir")
        if entry_out_raw:
            entry_out = Path(str(entry_out_raw))
        elif str(args.output_dir or "").strip():
            entry_out = Path(args.output_dir) if len(items) == 1 else (Path(args.output_dir) / entry_name)
        else:
            raise SystemExit(f"Batch entry {entry_name!r} missing output_dir and no top-level --output-dir supplied")
        comp_json = entry.get("complex_components_json", "")
        if not comp_json and entry.get("complex_components") is not None:
            comp_json = json.dumps(entry["complex_components"])
        req_item = {
            "argv": _build_entry_argv_from_args(
                args,
                sequence_name=entry_name,
                output_dir=entry_out,
                complex_components_json=str(comp_json) if comp_json else "",
                overrides=entry,
            ),
        }
        if entry.get("output_format"):
            req_item["output_format"] = str(entry["output_format"])
        requests.append(req_item)
    return requests


def run_ef2_single_item(
    args: argparse.Namespace,
    *,
    expected_hashes: dict[str, str] | None,
    fold_bundle: Path,
    esmc_bundle: Path,
    model_id_or_path: str,
    ccd: Path | None,
    ef2_featurise_bin: str,
    cf_ef2_bin: str,
    gpu_count: int = 1,
    output_format: str = "pdb",
    work_dir: Path | None = None,
    no_fp8: bool = False,
    no_serve: bool = False,
) -> dict[str, Any]:
    """Run two-stage ef2-featurise + cf-ef2 (direct or resident --serve) for one ESMFold2 item."""
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Keep ALL ephemeral featurise/raw files outside output_dir so _validate_esmfold2_inventory
    # never observes stray undeclared files!
    if work_dir is not None:
        work_dir.mkdir(parents=True, exist_ok=True)
        tmp_ctx = None
        tmp_dir_path = work_dir
    else:
        cwd_tmp = Path.cwd() / "tmp"
        tmp_parent = cwd_tmp if (cwd_tmp.is_dir() and os.access(cwd_tmp, os.W_OK | os.X_OK)) else Path(tempfile.gettempdir())
        tmp_ctx = tempfile.TemporaryDirectory(prefix="cf-ef2-", dir=tmp_parent)
        tmp_dir_path = Path(tmp_ctx.name)

    try:
        prep = prepare_ef2_item_work(
            args,
            expected_hashes=expected_hashes,
            fold_bundle=fold_bundle,
            model_id_or_path=model_id_or_path,
            ccd=ccd,
            ef2_featurise_bin=ef2_featurise_bin,
            tmp_dir=tmp_dir_path,
            output_format=output_format,
        )
        feat_dir = prep["feat_dir"]
        feat_cmd = prep["feat_cmd"]
        passes = prep["passes"]

        use_no_fp8, no_fp8_reason = should_use_ef2_no_fp8(
            gpu_count=gpu_count,
            total_tokens=int(prep["total_polymer_residues"]),
            model_id_or_path=model_id_or_path,
            explicit_no_fp8=no_fp8,
        )
        if use_no_fp8:
            print(f"[cf-ef2] Enabling --no-fp8 ({no_fp8_reason})", flush=True)

        # Stage 1: ef2-featurise with --fold-bundle so contactBinsFor matches the 64-bin distogram
        print(f"[cf-ef2] Stage 1: {' '.join(feat_cmd)}", flush=True)
        subprocess.run(feat_cmd, check=True)

        effective_no_serve = bool(no_serve) or _env_truthy("BMS_CF_ESMFOLD2_NO_SERVE")
        ef2_bundle_id = f"{fold_bundle.name}+{esmc_bundle.name}"
        use_resident_serve = False
        if not effective_no_serve and int(gpu_count) == 1 and len(prep["sample_specs"]) >= 1:
            from lib.cf_serve_batch import (
                PreparedServeJob,
                ServeSubJob,
                has_compatible_resident_server,
                run_pipelined_batch,
            )

            use_resident_serve = len(prep["sample_specs"]) > 1 or has_compatible_resident_server(
                family="ef2",
                weights_bundle_id=ef2_bundle_id,
                no_fp8=use_no_fp8,
                gpu_count=1,
            )

        ran_via_serve = False
        if use_resident_serve:
            from lib.cf_resident_pool import ResidentServerUnavailableError

            serve_dir = tmp_dir_path / "serve_single"
            serve_dir.mkdir(parents=True, exist_ok=True)
            server_cmd = build_cf_ef2_serve_server_cmd(
                cf_ef2_bin=cf_ef2_bin,
                fold_bundle=fold_bundle,
                esmc_bundle=esmc_bundle,
                serve_dir=serve_dir,
                no_fp8=use_no_fp8,
            )
            subjobs = [ServeSubJob(flags=spec["serve_flags"], meta=spec) for spec in prep["sample_specs"]]
            print(
                f"[cf-ef2] Stage 2 resident --serve ({len(subjobs)} samples): {' '.join(server_cmd)}",
                flush=True,
            )

            def _single_prep(_item: Any) -> PreparedServeJob:
                return PreparedServeJob(
                    featurised_dir=feat_dir,
                    subjobs=subjobs,
                    cleanup_dirs=[],
                    context=prep,
                )

            def _single_fin(_item: Any, _prepared: PreparedServeJob, exit_code: int, log_text: str) -> None:
                if exit_code != 0:
                    raise RuntimeError(
                        f"cf-ef2 --serve failed (exit {exit_code}) for {args.sequence_name}: {log_text[-1000:]}"
                    )

            try:
                run_pipelined_batch(
                    server_cmd,
                    [prep],
                    _single_prep,
                    _single_fin,
                    serve_dir=serve_dir,
                    startup_timeout=180.0,
                    job_timeout=3600.0,
                    prefetch=0,
                    fail_fast=True,
                    gpus=1,
                    resident_family="ef2",
                    resident_bundle_id=ef2_bundle_id,
                    resident_no_fp8=use_no_fp8,
                    fallback_to_local_server=len(subjobs) > 1,
                )
                ran_via_serve = True
            except ResidentServerUnavailableError as exc:
                print(
                    f"[cf-ef2] Resident --serve unavailable ({exc}); falling back cleanly to direct execution",
                    file=sys.stderr,
                    flush=True,
                )

        if not ran_via_serve:
            # Stage 2: cf-ef2 across num_diffusion_samples with deterministic seed + k
            for spec in prep["sample_specs"]:
                index = spec["index"]
                sample_seed = spec["sample_seed"]
                raw_struct = spec.get("raw_struct", spec["raw_pdb"])
                fold_cmd = [
                    cf_ef2_bin,
                    str(feat_dir),
                    f"--fold-bundle={fold_bundle}",
                    f"--esmc-bundle={esmc_bundle}",
                    f"--passes={passes}",
                    f"--steps={int(args.num_sampling_steps)}",
                    f"--seed={sample_seed}",
                    f"--out={raw_struct}",
                ]
                if gpu_count > 1:
                    fold_cmd.append(f"--gpus={gpu_count}")
                if use_no_fp8:
                    fold_cmd.append("--no-fp8")
                print(f"[cf-ef2] Stage 2 sample {index}: {' '.join(fold_cmd)}", flush=True)
                subprocess.run(fold_cmd, check=True)

        return finalize_ef2_item_outputs(prep, output_dir=output_dir)
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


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

    output_format = str(getattr(args, "output_format", "pdb") or "pdb").strip().lower()
    dry_run = bool(getattr(args, "dry_run", False))
    no_serve = bool(getattr(args, "no_serve", False)) or _env_truthy("BMS_CF_ESMFOLD2_NO_SERVE")
    no_fp8 = bool(getattr(args, "no_fp8", False)) or _env_truthy("BMS_CF_ESMFOLD2_NO_FP8")
    work_dir = getattr(args, "work_dir", None)
    ef2_featurise_bin = getattr(args, "ef2_featurise_bin", "") or os.environ.get("BMS_CF_EF2_FEATURISE_BIN", "ef2-featurise")
    cf_ef2_bin = getattr(args, "cf_ef2_bin", "") or os.environ.get("BMS_CF_EF2_BIN", "cf-ef2")

    has_multi_input = (
        not receipt_path
        and any(
            getattr(args, name, None)
            for name in ("fasta", "pdbs", "pdb_dir", "batch_manifest", "request_file")
        )
    )

    if has_multi_input:
        explicit_seq_name = any(tok == "--sequence-name" or tok.startswith("--sequence-name=") for tok in raw_argv)
        requests = build_ef2_multi_entry_requests(args, explicit_sequence_name=explicit_seq_name)
        total_sample_runs = 0
        for req in requests:
            req_args, _ = parse_and_validate_ef2_invocation(req["argv"], receipt_path=req.get("receipt"))
            total_sample_runs += max(1, int(req_args.num_diffusion_samples))
        if dry_run:
            plan = {
                "workflow": "esmfold2",
                "dialect": COLABFOLD_CUDA_EF2_DIALECT,
                "entry_count": len(requests),
                "sample_run_count": total_sample_runs,
                "use_serve": (not no_serve and gpu_count == 1 and total_sample_runs > 1),
                "no_fp8": no_fp8,
                "gpu_count": gpu_count,
                "output_format": output_format,
                "requests": requests,
            }
            print(json.dumps(plan, indent=2, sort_keys=True))
            return 0

        weights_dir = resolve_weights_dir(getattr(args, "weights_dir", "") or None)
        ccd = resolve_ccd_path(getattr(args, "ccd", "") or None)

        use_serve = False
        if not no_serve and gpu_count == 1 and total_sample_runs >= 1:
            from lib.cf_serve_batch import SCHEMA_MANIFEST, can_use_serve_batch, run_batch_manifest

            first_req_args, _ = parse_and_validate_ef2_invocation(requests[0]["argv"], receipt_path=requests[0].get("receipt"))
            f_fold, f_esmc, _ = resolve_ef2_bundles(
                weights_dir,
                model_variant=first_req_args.model_variant,
                model_id_or_path=first_req_args.model_id_or_path,
            )
            use_serve = can_use_serve_batch(
                gpu_count=gpu_count,
                item_count=total_sample_runs,
                eligible=True,
                family="ef2",
                weights_bundle_id=f"{f_fold.name}+{f_esmc.name}",
                no_fp8=no_fp8 if no_fp8 else None,
            )

        if use_serve:
            from lib.cf_resident_pool import ResidentServerUnavailableError

            serve_manifest: dict[str, Any] = {
                "schema_name": SCHEMA_MANIFEST,
                "schema_version": 1,
                "family": "ef2",
                "gpus": 1,
                "requests": requests,
                "weights_dir": str(weights_dir),
                "ccd": str(ccd) if ccd is not None else None,
                "ef2_featurise_bin": ef2_featurise_bin,
                "cf_ef2_bin": cf_ef2_bin,
                "output_format": output_format,
                "no_fp8": no_fp8,
                "work_dir": str(work_dir.expanduser().resolve()) if work_dir is not None else None,
                "fallback_to_local_server": total_sample_runs > 1,
            }
            try:
                receipt = run_batch_manifest(serve_manifest)
                print(
                    json.dumps(
                        {
                            "workflow": "esmfold2",
                            "dialect": COLABFOLD_CUDA_EF2_DIALECT,
                            "serve_mode": True,
                            "entry_count": receipt["item_count"],
                            "succeeded_count": receipt["succeeded_count"],
                            "output_dir": str(args.output_dir) if args.output_dir else "",
                        },
                        sort_keys=True,
                    ),
                    flush=True,
                )
                return 0
            except ResidentServerUnavailableError as exc:
                print(
                    f"[cf-ef2] Resident --serve unavailable ({exc}); falling back cleanly to direct execution",
                    file=sys.stderr,
                    flush=True,
                )

        item_summaries: list[dict[str, Any]] = []
        for idx, req in enumerate(requests):
            item_args, item_hashes = parse_and_validate_ef2_invocation(
                req["argv"],
                receipt_path=req.get("receipt"),
            )
            fold_bundle, esmc_bundle, model_id_or_path = resolve_ef2_bundles(
                weights_dir,
                model_variant=item_args.model_variant,
                model_id_or_path=item_args.model_id_or_path,
            )
            item_fmt = str(req.get("output_format") or output_format).strip().lower()
            item_work = (work_dir / f"{idx:06d}_{item_args.sequence_name}") if work_dir is not None else None
            manifest = run_ef2_single_item(
                item_args,
                expected_hashes=item_hashes,
                fold_bundle=fold_bundle,
                esmc_bundle=esmc_bundle,
                model_id_or_path=model_id_or_path,
                ccd=ccd,
                ef2_featurise_bin=ef2_featurise_bin,
                cf_ef2_bin=cf_ef2_bin,
                gpu_count=gpu_count,
                output_format=item_fmt,
                work_dir=item_work,
                no_fp8=no_fp8,
                no_serve=no_serve,
            )
            item_summaries.append({
                "sequence_name": item_args.sequence_name,
                "sample_count": manifest["sample_count"],
                "output_dir": str(item_args.output_dir),
            })
        print(
            json.dumps(
                {
                    "workflow": "esmfold2",
                    "dialect": COLABFOLD_CUDA_EF2_DIALECT,
                    "serve_mode": False,
                    "entry_count": len(item_summaries),
                    "succeeded_count": len(item_summaries),
                    "items": item_summaries,
                },
                sort_keys=True,
            ),
            flush=True,
        )
        return 0

    if not str(args.output_dir or "").strip():
        raise SystemExit("--output-dir is required")

    if dry_run:
        plan = {
            "workflow": "esmfold2",
            "dialect": COLABFOLD_CUDA_EF2_DIALECT,
            "entry_count": 1,
            "sample_run_count": max(1, int(args.num_diffusion_samples)),
            "use_serve": (not no_serve and gpu_count == 1 and int(args.num_diffusion_samples) > 1),
            "no_fp8": no_fp8,
            "gpu_count": gpu_count,
            "sequence_name": args.sequence_name,
            "output_dir": str(args.output_dir),
            "output_format": output_format,
        }
        print(json.dumps(plan, indent=2, sort_keys=True))
        return 0

    weights_dir = resolve_weights_dir(getattr(args, "weights_dir", "") or None)
    ccd = resolve_ccd_path(getattr(args, "ccd", "") or None)
    fold_bundle, esmc_bundle, model_id_or_path = resolve_ef2_bundles(
        weights_dir,
        model_variant=args.model_variant,
        model_id_or_path=args.model_id_or_path,
    )

    manifest = run_ef2_single_item(
        args,
        expected_hashes=expected_hashes,
        fold_bundle=fold_bundle,
        esmc_bundle=esmc_bundle,
        model_id_or_path=model_id_or_path,
        ccd=ccd,
        ef2_featurise_bin=ef2_featurise_bin,
        cf_ef2_bin=cf_ef2_bin,
        gpu_count=gpu_count,
        output_format=output_format,
        work_dir=work_dir,
        no_fp8=no_fp8,
        no_serve=no_serve,
    )

    print(
        json.dumps(
            {
                "workflow": "esmfold2",
                "dialect": COLABFOLD_CUDA_EF2_DIALECT,
                "sample_count": manifest["sample_count"],
                "component_count": manifest["component_count"],
                "output_dir": str(args.output_dir),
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
