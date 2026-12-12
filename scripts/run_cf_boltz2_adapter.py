#!/usr/bin/env python3
"""Two-stage colabfold-cuda Boltz-2 adapter for BioModStack.

Runs untouched upstream `af3-featurise` + `cf-af3` strictly in direct two-stage
mode against read-only (`:ro`) pre-decompressed weight bundles, never invoking
standalone `--job` mode on `:ro` weights and never fabricating PyTorch
`processed/structures/*.npz`, PDE, or affinity files.
"""
from __future__ import annotations

import argparse
import base64
import csv
import gzip
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any, Sequence

import yaml

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from lib.boltz_native_identity import (
    COLABFOLD_CUDA_BOLTZ2_DIALECT,
    COLABFOLD_CUDA_BOLTZ2_REVISION,
    derive_cf_boltz2_native_identity,
)

_DEFAULT_CCD_CANDIDATES = (
    "/protenix_weights/common/components.cif",
    "/weights/protenix/common/components.cif",
    "/weights/opendde/common/components.cif",
    "/cf_weights/components.cif",
)
_DEFAULT_BUNDLE_CANDIDATES = (
    "/cf_weights/af3am-boltz2",
    "/weights/colabfold_cuda/af3am-boltz2",
)
_MODEL_RANK_RE = re.compile(r"(?:^|_)model_?(\d+)(?:\.[^.]+)?\Z", re.IGNORECASE)
_SEED_DIR_RE = re.compile(r"^seed_(\d+)\Z")

BOLTZ2_SAMPLE_ACCOUNTING_SCHEMA = "boltz2_sample_accounting"
BOLTZ2_SAMPLE_ACCOUNTING_VERSION = 1
BOLTZ2_SAMPLE_ROLES = ("coordinates", "full_detail", "summary")
_REQUEST_META_SCHEMA = "boltz2_request_meta"


def sanitize_a3m_text(raw: str) -> str:
    """Sanitize A3M content for ephemeral featurisation without mutating sources.

    - Strips NUL bytes (\\x00)
    - Drops '#' comment metadata lines
    - Replaces empty '>' headers with '>seq_<idx>'
    - Strips intra-sequence whitespace and '.' insertion dots from sequence lines
    """
    cleaned = raw.replace("\x00", "")
    out_lines: list[str] = []
    seq_idx = 0
    current_header: str | None = None
    current_seq_parts: list[str] = []

    def _flush() -> None:
        nonlocal current_header, current_seq_parts
        if current_header is None:
            return
        seq_joined = "".join(current_seq_parts)
        if seq_joined:
            out_lines.append(current_header)
            out_lines.append(seq_joined)
        current_header = None
        current_seq_parts = []

    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(">"):
            _flush()
            header_body = line[1:].strip()
            current_header = f">{header_body}" if header_body else f">seq_{seq_idx}"
            seq_idx += 1
        else:
            if current_header is None:
                current_header = f">seq_{seq_idx}"
                seq_idx += 1
            seq_piece = re.sub(r"\s+", "", line).replace(".", "")
            if seq_piece:
                current_seq_parts.append(seq_piece)
    _flush()
    return ("\n".join(out_lines) + "\n") if out_lines else ""


def _sanitize_seq_line(raw: str) -> str:
    return re.sub(r"\s+", "", raw.replace("\x00", "")).replace(".", "")


def parse_boltz_csv_msa(path: Path, expected_query: str) -> dict[str, Any]:
    """Parse a Boltz-2 paired CSV (key,sequence) into query, paired map, and unpaired list."""
    raw = path.read_bytes().replace(b"\x00", b"").decode("utf-8")
    reader = csv.DictReader(io.StringIO(raw))
    fieldnames = [f.strip() for f in (reader.fieldnames or [])]
    if sorted(fieldnames) != ["key", "sequence"]:
        raise ValueError(f"Boltz CSV {path} requires exactly key,sequence columns (got {fieldnames})")
    rows = list(reader)
    if not rows:
        return {"query": expected_query, "paired": {}, "unpaired": []}
    query_seq = _sanitize_seq_line(rows[0]["sequence"] or "") or expected_query
    paired: dict[int, str] = {}
    unpaired: list[str] = []
    for idx, row in enumerate(rows):
        seq = _sanitize_seq_line(row.get("sequence") or "")
        if not seq:
            continue
        raw_key = (row.get("key") or "").strip()
        if idx == 0:
            query_seq = seq
            continue
        if not raw_key:
            unpaired.append(seq)
            continue
        key_val = int(raw_key)
        if key_val == -1:
            unpaired.append(seq)
        elif key_val >= 0:
            if key_val not in paired:
                paired[key_val] = seq
        else:
            raise ValueError(f"Unsupported negative pairing key {key_val} in {path}")
    return {"query": query_seq, "paired": paired, "unpaired": unpaired}


def _reconstruct_csv_paired_unpaired(
    csv_parsed_by_idx: dict[int, dict[str, Any]],
) -> dict[int, tuple[str, str]]:
    """Build row-aligned inline pairedMsa and unpairedMsa per chain index from parsed CSVs."""
    all_paired_keys = sorted(
        {key for parsed in csv_parsed_by_idx.values() for key in parsed["paired"].keys()}
    )
    result: dict[int, tuple[str, str]] = {}
    for entry_idx, parsed in csv_parsed_by_idx.items():
        query = parsed["query"]
        gap_row = "-" * len(query)
        if all_paired_keys:
            paired_lines = [">query", query]
            for key in all_paired_keys:
                paired_lines.append(f">pair_{key}")
                paired_lines.append(parsed["paired"].get(key, gap_row))
            paired_msa = "\n".join(paired_lines) + "\n"
        else:
            paired_msa = ""
        unpaired_lines = [">query", query]
        for u_idx, u_seq in enumerate(parsed["unpaired"]):
            unpaired_lines.append(f">unpaired_{u_idx}")
            unpaired_lines.append(u_seq)
        unpaired_msa = "\n".join(unpaired_lines) + "\n"
        result[entry_idx] = (paired_msa, unpaired_msa)
    return result


def _resolve_optional_path(raw: str, yaml_dir: Path) -> Path:
    p = Path(raw)
    if p.is_absolute():
        return p
    cand = yaml_dir / p
    return cand if cand.exists() else p


def _as_id_list(raw_id: Any) -> list[str]:
    if isinstance(raw_id, list):
        ids = [str(item).strip() for item in raw_id if str(item).strip()]
    else:
        text = str(raw_id or "").strip()
        ids = [text] if text else []
    if not ids:
        raise ValueError("Boltz YAML sequence entry is missing chain id")
    return ids


def _truthy(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return False


def translate_boltz_yaml_to_af3(
    yaml_path: Path,
    *,
    seed: int | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Translate one Boltz-2 YAML into an AF3 job dict + optional `--template=` specs."""
    payload = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("sequences"), list):
        raise ValueError(f"Invalid Boltz YAML structure in {yaml_path}")
    yaml_dir = yaml_path.resolve().parent

    # First pass: inspect templates so we know whether to omit inline "templates": []
    raw_templates = payload.get("templates") or []
    if raw_templates and not isinstance(raw_templates, list):
        raise ValueError(f"Boltz YAML templates must be a list in {yaml_path}")
    has_cli_templates = len(raw_templates) > 0

    # Parse any CSV MSAs across protein entries so paired rows are aligned globally by key
    csv_parsed_by_idx: dict[int, dict[str, Any]] = {}
    for idx, item in enumerate(payload["sequences"]):
        if not isinstance(item, dict) or "protein" not in item:
            continue
        prot = item["protein"]
        msa_ref = prot.get("msa")
        if isinstance(msa_ref, str) and msa_ref.strip() and msa_ref.strip().lower() != "empty":
            msa_path = _resolve_optional_path(msa_ref.strip(), yaml_dir)
            if msa_path.suffix.lower() == ".csv":
                seq_clean = re.sub(r"\s+", "", str(prot.get("sequence") or "")).upper()
                csv_parsed_by_idx[idx] = parse_boltz_csv_msa(msa_path, seq_clean)

    csv_reconstructed = _reconstruct_csv_paired_unpaired(csv_parsed_by_idx) if csv_parsed_by_idx else {}

    af3_sequences: list[dict[str, Any]] = []
    chain_id_to_query_index: dict[str, int] = {}
    next_query_index = 0

    for idx, item in enumerate(payload["sequences"]):
        if not isinstance(item, dict) or len(item) != 1:
            raise ValueError(f"Invalid sequence entry in {yaml_path}: {item!r}")
        kind, body = next(iter(item.items()))
        if not isinstance(body, dict):
            raise ValueError(f"Sequence entry body must be mapping in {yaml_path}")
        ids = _as_id_list(body.get("id"))
        for cid in ids:
            chain_id_to_query_index[cid] = next_query_index
            next_query_index += 1
        id_value: Any = ids[0] if len(ids) == 1 else ids

        if kind == "protein":
            seq = re.sub(r"\s+", "", str(body.get("sequence") or "")).upper()
            if not seq:
                raise ValueError(f"Empty protein sequence for chain {ids} in {yaml_path}")
            prot_obj: dict[str, Any] = {"id": id_value, "sequence": seq}
            mods = body.get("modifications") or []
            if mods:
                prot_obj["modifications"] = [
                    {"ptmType": str(m["ccd"]).strip().upper(), "ptmPosition": int(m["position"])}
                    for m in mods
                ]
            if idx in csv_reconstructed:
                paired_msa, unpaired_msa = csv_reconstructed[idx]
                prot_obj["pairedMsa"] = paired_msa
                prot_obj["unpairedMsa"] = unpaired_msa
            else:
                msa_ref = body.get("msa")
                if isinstance(msa_ref, str) and msa_ref.strip() and msa_ref.strip().lower() != "empty":
                    msa_path = _resolve_optional_path(msa_ref.strip(), yaml_dir)
                    if not msa_path.is_file():
                        raise FileNotFoundError(f"Boltz MSA file not found: {msa_path}")
                    if msa_path.suffix.lower() == ".gz":
                        with gzip.open(msa_path, "rb") as fh:
                            raw_msa = fh.read().decode("utf-8", errors="replace")
                    else:
                        raw_msa = msa_path.read_text(encoding="utf-8", errors="replace")
                    prot_obj["unpairedMsa"] = sanitize_a3m_text(raw_msa)
                    prot_obj["pairedMsa"] = ""
                else:
                    prot_obj["unpairedMsa"] = ""
                    prot_obj["pairedMsa"] = ""
            if not has_cli_templates:
                prot_obj["templates"] = []
            af3_sequences.append({"protein": prot_obj})
        elif kind in ("dna", "rna"):
            seq = re.sub(r"\s+", "", str(body.get("sequence") or "")).upper()
            if not seq:
                raise ValueError(f"Empty {kind} sequence for chain {ids} in {yaml_path}")
            nuc_obj: dict[str, Any] = {"id": id_value, "sequence": seq}
            mods = body.get("modifications") or []
            if mods:
                nuc_obj["modifications"] = [
                    {"modificationType": str(m["ccd"]).strip().upper(), "basePosition": int(m["position"])}
                    for m in mods
                ]
            af3_sequences.append({kind: nuc_obj})
        elif kind == "ligand":
            lig_obj: dict[str, Any] = {"id": id_value}
            if body.get("ccd") is not None:
                raw_ccd = body["ccd"]
                ccd_list = [str(c).strip().upper() for c in raw_ccd] if isinstance(raw_ccd, list) else [str(raw_ccd).strip().upper()]
                lig_obj["ccdCodes"] = [c for c in ccd_list if c]
            elif body.get("smiles") is not None:
                lig_obj["smiles"] = str(body["smiles"]).strip()
            else:
                raise ValueError(f"Ligand {ids} requires ccd or smiles in {yaml_path}")
            af3_sequences.append({"ligand": lig_obj})
        else:
            raise ValueError(f"Unsupported Boltz YAML sequence type {kind!r} in {yaml_path}")

    af3_job: dict[str, Any] = {
        "name": yaml_path.stem,
        "modelSeeds": [int(seed) if seed is not None else 42],
        "sequences": af3_sequences,
        "dialect": "alphafold3",
        "version": 1,
    }

    # Translate non-force Boltz constraints (pocket/contact) and covalent bonds
    af3_constraints: list[dict[str, Any]] = []
    bonded_atom_pairs: list[list[list[Any]]] = []
    for entry in payload.get("constraints") or []:
        if not isinstance(entry, dict) or len(entry) != 1:
            raise ValueError(f"Invalid constraint entry in {yaml_path}: {entry!r}")
        ctype, cbody = next(iter(entry.items()))
        if not isinstance(cbody, dict):
            raise ValueError(f"Constraint body must be mapping in {yaml_path}")
        if _truthy(cbody.get("force")):
            raise ValueError(f"Force-steered Boltz constraint ({ctype}) requires PyTorch runtime, not colabfold-cuda")
        if ctype == "bond":
            atom1 = list(cbody["atom1"])
            atom2 = list(cbody["atom2"])
            bonded_atom_pairs.append([
                [str(atom1[0]), int(atom1[1]), str(atom1[2])],
                [str(atom2[0]), int(atom2[1]), str(atom2[2])],
            ])
        elif ctype == "pocket":
            pocket_obj: dict[str, Any] = {
                "binder": str(cbody["binder"]),
                "contacts": [[str(tok[0]), int(tok[1])] for tok in cbody["contacts"]],
            }
            max_dist = cbody.get("max_distance", cbody.get("maxDistance"))
            if max_dist is not None:
                pocket_obj["maxDistance"] = float(max_dist)
            af3_constraints.append({"pocket": pocket_obj})
        elif ctype == "contact":
            t1 = list(cbody["token1"])
            t2 = list(cbody["token2"])
            contact_obj: dict[str, Any] = {
                "token1": [str(t1[0]), int(t1[1])],
                "token2": [str(t2[0]), int(t2[1])],
            }
            max_dist = cbody.get("max_distance", cbody.get("maxDistance"))
            if max_dist is not None:
                contact_obj["maxDistance"] = float(max_dist)
            af3_constraints.append({"contact": contact_obj})
        else:
            raise ValueError(f"Unsupported Boltz constraint type {ctype!r} in {yaml_path}")

    if bonded_atom_pairs:
        af3_job["bondedAtomPairs"] = bonded_atom_pairs
    if af3_constraints:
        af3_job["constraints"] = af3_constraints

    # Build CLI --template= specs from YAML templates
    template_parts_by_file: dict[str, list[str]] = {}
    template_file_order: list[str] = []
    for tpl in raw_templates:
        if not isinstance(tpl, dict):
            raise ValueError(f"Invalid template entry in {yaml_path}: {tpl!r}")
        raw_path = tpl.get("cif") or tpl.get("pdb")
        if not raw_path:
            raise ValueError(f"Template entry missing cif/pdb path in {yaml_path}")
        tpl_path = str(_resolve_optional_path(str(raw_path), yaml_dir))
        raw_qchains = tpl.get("chain_id")
        qchains = [str(c) for c in raw_qchains] if isinstance(raw_qchains, list) else ([str(raw_qchains)] if raw_qchains else [])
        raw_tchains = tpl.get("template_id")
        if isinstance(raw_tchains, list):
            tchains = [str(c) for c in raw_tchains]
        elif raw_tchains:
            tchains = [str(raw_tchains)] * max(1, len(qchains))
        else:
            tchains = list(qchains)
        if not qchains:
            # Default to query chain 0 if chain_id omitted
            qchains = [next(iter(chain_id_to_query_index))]
            if not tchains:
                tchains = [qchains[0]]
        if tpl_path not in template_parts_by_file:
            template_parts_by_file[tpl_path] = []
            template_file_order.append(tpl_path)
        for qcid, tcid in zip(qchains, tchains):
            if qcid not in chain_id_to_query_index:
                raise ValueError(f"Template references unknown query chain {qcid!r} in {yaml_path}")
            qidx = chain_id_to_query_index[qcid]
            template_parts_by_file[tpl_path].append(f"{tpl_path}:{tcid}@{qidx}")

    template_specs: list[str] = []
    if template_file_order:
        # Join parts within one structure file using '+', and distinct files into slots using ','
        for tpl_path in template_file_order:
            parts = template_parts_by_file[tpl_path]
            if parts:
                template_specs.append("+".join(parts))

    return af3_job, template_specs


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


def resolve_ccd_path(explicit: str | None) -> Path | None:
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


def resolve_bundle_path(explicit: str | None) -> Path:
    candidates: list[str] = []
    if explicit and explicit.strip():
        candidates.append(explicit.strip())
    env_bundle = os.environ.get("BMS_CF_BOLTZ2_BUNDLE", "").strip()
    if env_bundle:
        candidates.append(env_bundle)
    env_weights = os.environ.get("BMS_CF_WEIGHTS_DIR", "").strip()
    if env_weights:
        candidates.append(str(Path(env_weights) / "af3am-boltz2"))
    candidates.extend(_DEFAULT_BUNDLE_CANDIDATES)
    for root in _configured_weights_roots():
        candidates.append(str(root / "colabfold_cuda/af3am-boltz2"))
    for cand in candidates:
        p = Path(cand)
        if p.is_dir():
            return p
    raise FileNotFoundError(
        f"Pre-decompressed colabfold-cuda Boltz-2 bundle not found in candidates: {candidates}"
    )


def _strict_load_json_dict(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Load a strict JSON object (rejecting empty files, duplicate keys, NaN/Inf)."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return None, f"unreadable:{exc}"
    if not raw:
        return None, "empty_file"

    def _no_dup(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"duplicate JSON key: {k}")
            out[k] = v
        return out

    def _no_const(val: str) -> Any:
        raise ValueError(f"non-finite JSON constant: {val}")

    try:
        parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_dup, parse_constant=_no_const)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        return None, f"malformed_json:{exc}"
    if not isinstance(parsed, dict):
        return None, "non_object_json"
    return parsed, None


def parse_seed_list(
    *,
    seed: int | None = None,
    seeds: Sequence[int] | str | None = None,
) -> list[int] | None:
    """Parse explicit request seed(s) preserving order and any intentional duplicates.

    Returns None when no explicit seed was requested (never fabricates seed 42).
    """
    if seeds is not None:
        if isinstance(seeds, str):
            tokens = [tok.strip() for tok in seeds.split(",") if tok.strip()]
            if not tokens:
                return None
            parsed: list[int] = []
            for tok in tokens:
                val = int(tok)
                if val < 0:
                    raise ValueError(f"seed must be non-negative: {tok!r}")
                parsed.append(val)
            return parsed
        parsed = []
        for item in seeds:
            if isinstance(item, bool) or not isinstance(item, int) or item < 0:
                raise ValueError(f"invalid seed value: {item!r}")
            parsed.append(int(item))
        return parsed if parsed else None
    if seed is not None:
        if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
            raise ValueError(f"invalid seed value: {seed!r}")
        return [int(seed)]
    return None


def _find_repeated_request_seeds(seeds: Sequence[int] | None) -> list[dict[str, Any]]:
    if not seeds:
        return []
    counts = Counter(int(s) for s in seeds)
    return [
        {
            "seed": s,
            "reason": "repeated_in_request",
            "requested_count": counts[s],
            "observed_count": None,
            "expected_count": None,
        }
        for s in dict.fromkeys(int(x) for x in seeds)
        if counts[s] > 1
    ]


def build_expected_boltz2_identities(
    *,
    source: str,
    diffusion_samples: int | None,
    seeds: Sequence[int] | None = None,
) -> dict[str, Any]:
    """Build expected sample identities strictly from request parameters.

    Leaves expectation explicitly unknown when diffusion_samples is None;
    never reconstructs expectations from surviving outputs.
    """
    norm_seeds = parse_seed_list(seeds=seeds) if seeds is not None else None
    req_repeated = _find_repeated_request_seeds(norm_seeds)
    if diffusion_samples is None:
        return {
            "expectation_known": False,
            "source": source,
            "expected_count": None,
            "expected_unique_count": None,
            "expected_samples_per_seed": None,
            "expected_seeds": norm_seeds,
            "expected_identities": None,
            "expected_identity_records": None,
            "request_repeated_seeds": req_repeated,
        }
    if isinstance(diffusion_samples, bool) or int(diffusion_samples) < 1:
        raise ValueError(f"diffusion_samples must be >= 1, got {diffusion_samples!r}")
    n_samples = int(diffusion_samples)
    records: list[dict[str, Any]] = []
    if norm_seeds:
        unique_seeds = list(dict.fromkeys(norm_seeds))
        for s in unique_seeds:
            for k in range(n_samples):
                records.append({
                    "sample_id": f"{source}_seed{s}_sample{k}",
                    "source": source,
                    "seed": s,
                    "sample_index": k,
                })
        expected_count = len(norm_seeds) * n_samples
    else:
        for k in range(n_samples):
            records.append({
                "sample_id": f"{source}_sample{k}",
                "source": source,
                "seed": None,
                "sample_index": k,
            })
        expected_count = n_samples
    return {
        "expectation_known": True,
        "source": source,
        "expected_count": expected_count,
        "expected_unique_count": len(records),
        "expected_samples_per_seed": n_samples,
        "expected_seeds": norm_seeds,
        "expected_identities": [r["sample_id"] for r in records],
        "expected_identity_records": records,
        "request_repeated_seeds": req_repeated,
    }


def _parse_cf_boltz2_role_file(
    name: str,
    *,
    source: str,
    ext: str,
) -> tuple[str, str, int | None, int, bool] | None:
    """Parse exact role and sample coordinates for a raw cf-af3 Boltz-2 filename.

    Returns (role, original_stem, file_seed, sample_index, is_unsuffixed) or None.
    Strictly separates *_summary_confidences.json from *_confidences.json.
    """
    if "/" in name or "\\" in name:
        return None
    if name.endswith("_summary_confidences.json"):
        role = "summary"
        stem = name[: -len("_summary_confidences.json")]
    elif name.endswith("_confidences.json"):
        role = "full_detail"
        stem = name[: -len("_confidences.json")]
    elif name.endswith(f".{ext}"):
        role = "coordinates"
        stem = name[: -(len(ext) + 1)]
    else:
        return None

    esc = re.escape(source)
    m = re.fullmatch(rf"{esc}_seed(\d+)_sample(\d+)", stem)
    if m is not None:
        return role, stem, int(m.group(1)), int(m.group(2)), False
    m = re.fullmatch(rf"{esc}_seed(\d+)", stem)
    if m is not None:
        return role, stem, int(m.group(1)), 0, False
    m = re.fullmatch(rf"{esc}_sample(\d+)", stem)
    if m is not None:
        return role, stem, None, int(m.group(1)), False
    if stem == source:
        return role, stem, None, 0, True
    return None


def _parse_expected_identity_label(sample_id: str, *, source: str) -> dict[str, Any]:
    esc = re.escape(source)
    m = re.fullmatch(rf"{esc}_seed(\d+)_sample(\d+)", sample_id)
    if m is not None:
        return {"sample_id": sample_id, "source": source, "seed": int(m.group(1)), "sample_index": int(m.group(2))}
    m = re.fullmatch(rf"{esc}_sample(\d+)", sample_id)
    if m is not None:
        return {"sample_id": sample_id, "source": source, "seed": None, "sample_index": int(m.group(1))}
    return {"sample_id": sample_id, "source": source, "seed": None, "sample_index": None}


def _parse_ranking_scores_csv(csv_path: Path, *, rel_dir: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    malformed: list[dict[str, Any]] = []
    try:
        raw_text = csv_path.read_text(encoding="utf-8")
    except OSError as exc:
        malformed.append({"file": str(csv_path.name), "rel_dir": rel_dir, "row_index": None, "reason": f"unreadable:{exc}"})
        return rows, malformed
    reader = csv.DictReader(io.StringIO(raw_text))
    for idx, row in enumerate(reader):
        try:
            raw_sample = row.get("sample")
            if raw_sample is None or str(raw_sample).strip() == "":
                raise ValueError("missing sample column")
            sample_idx = int(str(raw_sample).strip())
            if sample_idx < 0:
                raise ValueError("negative sample index")
            raw_score = row.get("ranking_score")
            if raw_score is None or str(raw_score).strip() == "":
                raise ValueError("missing ranking_score")
            score = float(str(raw_score).strip())
            if not math.isfinite(score):
                raise ValueError("non-finite ranking_score")
            raw_seed = row.get("seed")
            csv_seed: int | None = None
            if raw_seed is not None and str(raw_seed).strip() != "":
                csv_seed = int(str(raw_seed).strip())
                if csv_seed < 0:
                    raise ValueError("negative seed")
            rows.append({
                "row_index": idx,
                "rel_dir": rel_dir,
                "file": csv_path.name,
                "seed": csv_seed,
                "sample_index": sample_idx,
                "ranking_score": score,
            })
        except (KeyError, TypeError, ValueError) as exc:
            malformed.append({
                "file": csv_path.name,
                "rel_dir": rel_dir,
                "row_index": idx,
                "reason": str(exc),
                "raw_row": dict(row) if isinstance(row, dict) else None,
            })
    return rows, malformed


def account_cf_af3_samples(
    raw_out: Path,
    source: str,
    ext: str,
    *,
    expected_samples: int | None = None,
    expected_seeds: Sequence[int] | None = None,
    expected_identities: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Build pre-ranking Boltz-2 sample accounting from expected and observed identities.

    - Never reconstructs request expectations from surviving files; leaves expectation
      explicitly unknown when expected_samples and expected_identities are omitted.
    - Separately reports missing_expected, incomplete_roles, extras, duplicate_occurrences,
      repeated_seed_labels, rank_eligible, and rank_ineligible BEFORE sorting.
    - Preserves original sample IDs, stems, seeds, and sample indices through sorting.
    - Detects missing middle members, duplicates, and repeated seed labels even when
      observed occurrence totals equal expected totals.
    """
    norm_ext = ext.lstrip(".").lower()
    if expected_identities is not None:
        exp_list_raw = [str(x) for x in expected_identities]
        exp_records = [_parse_expected_identity_label(sid, source=source) for sid in dict.fromkeys(exp_list_raw)]
        parsed_seeds = [r["seed"] for r in exp_records if r["seed"] is not None]
        norm_expected_seeds = parse_seed_list(seeds=expected_seeds) if expected_seeds is not None else (
            list(dict.fromkeys(parsed_seeds)) if parsed_seeds else None
        )
        exp_info = {
            "expectation_known": True,
            "source": source,
            "expected_count": len(exp_list_raw),
            "expected_unique_count": len(exp_records),
            "expected_samples_per_seed": expected_samples,
            "expected_seeds": norm_expected_seeds,
            "expected_identities": [r["sample_id"] for r in exp_records],
            "expected_identity_records": exp_records,
            "request_repeated_seeds": _find_repeated_request_seeds(norm_expected_seeds),
        }
    else:
        exp_info = build_expected_boltz2_identities(
            source=source,
            diffusion_samples=expected_samples,
            seeds=expected_seeds,
        )

    expectation_known = bool(exp_info["expectation_known"])
    expected_count = exp_info["expected_count"]
    expected_samples_per_seed = exp_info["expected_samples_per_seed"]
    norm_expected_seeds: list[int] | None = exp_info["expected_seeds"]
    unique_req_seeds = list(dict.fromkeys(norm_expected_seeds)) if norm_expected_seeds else []
    expected_id_list: list[str] | None = exp_info["expected_identities"]
    expected_id_set = set(expected_id_list) if expected_id_list is not None else set()

    # Scan regular non-symlink files in raw_out BEFORE any ranking.
    physical_map: dict[tuple[str, str], dict[str, Any]] = {}
    csv_rows: list[dict[str, Any]] = []
    malformed_ranking_rows: list[dict[str, Any]] = []
    if raw_out.is_dir():
        root_resolved = raw_out.resolve()
        for candidate in sorted(raw_out.rglob("*"), key=lambda p: p.relative_to(raw_out).as_posix()):
            if candidate.is_symlink() or not candidate.is_file():
                continue
            try:
                candidate.resolve().relative_to(root_resolved)
            except ValueError:
                continue
            rel_path = candidate.relative_to(raw_out)
            rel_dir = rel_path.parent.as_posix()
            fname = candidate.name
            if fname.endswith(".request_meta.json") or fname.endswith("_sample_accounting.json"):
                continue
            if fname == f"{source}_ranking_scores.csv":
                parsed_rows, bad_rows = _parse_ranking_scores_csv(candidate, rel_dir=rel_dir)
                csv_rows.extend(parsed_rows)
                malformed_ranking_rows.extend(bad_rows)
                continue
            parsed_file = _parse_cf_boltz2_role_file(fname, source=source, ext=norm_ext)
            if parsed_file is None:
                continue
            role, stem, file_seed, sample_index, is_unsuffixed = parsed_file
            dir_seeds: list[int] = []
            for part in rel_path.parts[:-1]:
                dm = _SEED_DIR_RE.fullmatch(part)
                if dm is not None:
                    dir_seeds.append(int(dm.group(1)))
            dir_seed = dir_seeds[-1] if dir_seeds else None
            seed_conflict = len(set(dir_seeds)) > 1 or (
                dir_seed is not None and file_seed is not None and dir_seed != file_seed
            )
            obs_seed = file_seed if file_seed is not None else dir_seed
            occ_key = (rel_dir, stem)
            occ = physical_map.get(occ_key)
            if occ is None:
                occ = {
                    "rel_dir": rel_dir,
                    "original_stem": stem,
                    "obs_seed": obs_seed,
                    "dir_seed": dir_seed,
                    "file_seed": file_seed,
                    "seed_conflict": seed_conflict,
                    "sample_index": sample_index,
                    "is_unsuffixed": is_unsuffixed,
                    "files": {},
                }
                physical_map[occ_key] = occ
            else:
                occ["seed_conflict"] = bool(occ["seed_conflict"] or seed_conflict)
            occ["files"][role] = candidate

    physical_occurrences = list(physical_map.values())

    # Ignore cf-af3's top-level un-suffixed best-copy alias ONLY when explicit multi-sample
    # outputs exist, expected_samples != 1, and every present role file is byte-identical
    # to an explicit sample occurrence.
    ignored_best_copy_alias = False
    explicit_occs = [o for o in physical_occurrences if not o["is_unsuffixed"]]
    if explicit_occs and (expected_samples_per_seed is None or expected_samples_per_seed > 1):
        filtered_occs: list[dict[str, Any]] = []
        for occ in physical_occurrences:
            if occ["rel_dir"] == "." and occ["is_unsuffixed"] and occ["files"]:
                alias_hashes = {
                    role: _sha256_bytes(path.read_bytes())
                    for role, path in occ["files"].items()
                }
                matches_explicit = False
                for other in explicit_occs:
                    if all(
                        role in other["files"] and _sha256_bytes(other["files"][role].read_bytes()) == digest
                        for role, digest in alias_hashes.items()
                    ):
                        matches_explicit = True
                        break
                if matches_explicit:
                    ignored_best_copy_alias = True
                    continue
            filtered_occs.append(occ)
        physical_occurrences = filtered_occs

    # Determine distinct explicit file seeds for canonical ID resolution.
    explicit_file_seeds = {o["obs_seed"] for o in physical_occurrences if o["obs_seed"] is not None}
    csv_seeds_by_sample: dict[int, list[int]] = {}
    for row in csv_rows:
        if row["seed"] is not None:
            csv_seeds_by_sample.setdefault(row["sample_index"], []).append(row["seed"])

    def _canonical_sample_id(effective_seed: int | None, sample_index: int, explicit_seed: int | None) -> str:
        if unique_req_seeds:
            if effective_seed is not None:
                return f"{source}_seed{effective_seed}_sample{sample_index}"
            return f"{source}_sample{sample_index}"
        if explicit_seed is not None and (not expectation_known or len(explicit_file_seeds) > 1):
            return f"{source}_seed{explicit_seed}_sample{sample_index}"
        return f"{source}_sample{sample_index}"

    # Annotate physical occurrences with canonical identity and role completeness.
    incomplete_roles: list[dict[str, Any]] = []
    occ_by_id: dict[str, list[dict[str, Any]]] = {}
    for occ in physical_occurrences:
        sample_index = occ["sample_index"]
        obs_seed = occ["obs_seed"]
        distinct_csv_seeds = list(dict.fromkeys(csv_seeds_by_sample.get(sample_index, [])))
        if obs_seed is not None:
            effective_seed = obs_seed
        elif len(distinct_csv_seeds) == 1:
            effective_seed = distinct_csv_seeds[0]
        elif len(unique_req_seeds) == 1:
            effective_seed = unique_req_seeds[0]
        else:
            effective_seed = None
        sample_id = _canonical_sample_id(effective_seed, sample_index, obs_seed)
        occ["seed"] = effective_seed
        occ["sample_id"] = sample_id

        present_roles: list[str] = []
        missing_roles: list[str] = []
        invalid_roles: dict[str, str] = {}
        file_hashes: dict[str, str] = {}
        summary_obj: dict[str, Any] | None = None
        for role in BOLTZ2_SAMPLE_ROLES:
            path = occ["files"].get(role)
            if path is None:
                missing_roles.append(role)
                continue
            present_roles.append(role)
            raw = path.read_bytes()
            file_hashes[role] = _sha256_bytes(raw)
            if not raw:
                invalid_roles[role] = "empty_file"
                continue
            if role in ("full_detail", "summary"):
                parsed_obj, err = _strict_load_json_dict(path)
                if err is not None:
                    invalid_roles[role] = err
                elif role == "summary":
                    summary_obj = parsed_obj

        occ["present_roles"] = present_roles
        occ["missing_roles"] = missing_roles
        occ["invalid_roles"] = invalid_roles
        occ["file_hashes"] = file_hashes
        occ["summary_obj"] = summary_obj
        if missing_roles or invalid_roles:
            incomplete_roles.append({
                "sample_id": sample_id,
                "original_stem": occ["original_stem"],
                "rel_dir": occ["rel_dir"],
                "seed": effective_seed,
                "sample_index": sample_index,
                "present_roles": present_roles,
                "missing_roles": missing_roles,
                "invalid_roles": invalid_roles,
            })
        occ_by_id.setdefault(sample_id, []).append(occ)

    # Annotate CSV rows with canonical identity.
    csv_by_id: dict[str, list[dict[str, Any]]] = {}
    for row in csv_rows:
        r_seed = row["seed"]
        if r_seed is None and len(unique_req_seeds) == 1:
            eff_r_seed: int | None = unique_req_seeds[0]
        else:
            eff_r_seed = r_seed
        sid = _canonical_sample_id(eff_r_seed, row["sample_index"], r_seed if r_seed in explicit_file_seeds else None)
        row["effective_seed"] = eff_r_seed
        row["sample_id"] = sid
        csv_by_id.setdefault(sid, []).append(row)

    all_observed_ids = sorted(set(occ_by_id) | set(csv_by_id))
    csv_only_identities = sorted(sid for sid in csv_by_id if sid not in occ_by_id)

    # Detect duplicate occurrences (physical and/or CSV).
    duplicate_occurrences: list[dict[str, Any]] = []
    dup_meta_by_id: dict[str, dict[str, Any]] = {}
    for sid in all_observed_ids:
        occs = occ_by_id.get(sid, [])
        crows = csv_by_id.get(sid, [])
        if len(occs) > 1 or len(crows) > 1:
            hash_sigs = {
                tuple(sorted(o["file_hashes"].items()))
                for o in occs
            }
            conflicting_files = len(occs) > 1 and len(hash_sigs) > 1
            distinct_scores = {round(r["ranking_score"], 12) for r in crows}
            conflicting_csv_scores = len(crows) > 1 and len(distinct_scores) > 1
            sample_seed = occs[0]["seed"] if occs else crows[0]["effective_seed"]
            sample_idx = occs[0]["sample_index"] if occs else crows[0]["sample_index"]
            dup_rec = {
                "sample_id": sid,
                "seed": sample_seed,
                "sample_index": sample_idx,
                "file_occurrence_count": len(occs),
                "csv_row_count": len(crows),
                "locations": [
                    f"{o['rel_dir']}/{o['original_stem']}" if o["rel_dir"] != "." else o["original_stem"]
                    for o in occs
                ],
                "csv_row_indices": [r["row_index"] for r in crows],
                "conflicting_files": conflicting_files,
                "conflicting_csv_scores": conflicting_csv_scores,
            }
            duplicate_occurrences.append(dup_rec)
            dup_meta_by_id[sid] = dup_rec

    # Detect repeated seed labels without false-positiving on normal single-seed multi-sample.
    repeated_seed_labels: list[dict[str, Any]] = list(exp_info["request_repeated_seeds"])
    seen_repeated_seed_keys: set[tuple[int, str]] = {
        (int(item["seed"]), str(item["reason"])) for item in repeated_seed_labels
    }

    def _add_repeated_seed(entry: dict[str, Any]) -> None:
        key = (int(entry["seed"]), str(entry["reason"]))
        if key not in seen_repeated_seed_keys:
            seen_repeated_seed_keys.add(key)
            repeated_seed_labels.append(entry)

    # 1) Count per-seed occurrences across physical occurrences and CSV rows.
    seed_phys_samples: dict[int, list[str]] = {}
    seed_dir_buckets: dict[int, set[str]] = {}
    seed_sample_slot_counts: Counter[tuple[int, int]] = Counter()
    for occ in physical_occurrences:
        if occ["seed"] is not None:
            s = int(occ["seed"])
            seed_phys_samples.setdefault(s, []).append(occ["sample_id"])
            seed_sample_slot_counts[(s, occ["sample_index"])] += 1
            if occ["obs_seed"] is not None:
                bucket = f"{occ['rel_dir']}:{'dir' if occ['dir_seed'] is not None else 'file'}"
                seed_dir_buckets.setdefault(s, set()).add(bucket)
    seed_csv_counts: Counter[int] = Counter()
    seed_csv_slot_counts: Counter[tuple[int, int]] = Counter()
    for row in csv_rows:
        if row["seed"] is not None:
            s = int(row["seed"])
            seed_csv_counts[s] += 1
            seed_csv_slot_counts[(s, row["sample_index"])] += 1

    all_observed_seeds = sorted(set(seed_phys_samples) | set(seed_csv_counts))
    for s in all_observed_seeds:
        phys_list = seed_phys_samples.get(s, [])
        obs_count = max(len(phys_list), seed_csv_counts.get(s, 0))
        if expected_samples_per_seed is not None and obs_count > expected_samples_per_seed:
            _add_repeated_seed({
                "seed": s,
                "reason": "exceeds_expected_samples_per_seed",
                "observed_count": obs_count,
                "expected_count": expected_samples_per_seed,
                "sample_ids": sorted(set(phys_list)),
            })
        if len(seed_dir_buckets.get(s, set())) > 1:
            _add_repeated_seed({
                "seed": s,
                "reason": "repeated_seed_across_locations",
                "observed_count": obs_count,
                "expected_count": expected_samples_per_seed,
                "locations": sorted(seed_dir_buckets[s]),
            })
    for (s, k), cnt in sorted(seed_sample_slot_counts.items()):
        if cnt > 1:
            _add_repeated_seed({
                "seed": s,
                "reason": "duplicate_seed_sample_slot",
                "sample_index": k,
                "observed_count": cnt,
                "expected_count": 1,
            })
    for (s, k), cnt in sorted(seed_csv_slot_counts.items()):
        if cnt > 1:
            _add_repeated_seed({
                "seed": s,
                "reason": "duplicate_seed_sample_csv_row",
                "sample_index": k,
                "observed_count": cnt,
                "expected_count": 1,
            })

    # Compute missing_expected and extras strictly when expectation is known.
    if expectation_known and expected_id_list is not None:
        missing_expected = [eid for eid in expected_id_list if eid not in occ_by_id]
        extras = sorted(sid for sid in all_observed_ids if sid not in expected_id_set)
    else:
        missing_expected = []
        extras = []

    # Evaluate rank eligibility separately BEFORE sorting.
    rank_eligible: list[dict[str, Any]] = []
    rank_ineligible: list[dict[str, Any]] = []
    for sid in all_observed_ids:
        occs = occ_by_id.get(sid, [])
        crows = csv_by_id.get(sid, [])
        if not occs:
            rank_ineligible.append({
                "sample_id": sid,
                "reasons": ["csv_only_no_files"],
            })
            continue
        reasons: list[str] = []
        if expectation_known and sid not in expected_id_set:
            reasons.append("unexpected_extra")
        if any(o["seed_conflict"] for o in occs):
            reasons.append("seed_conflict")
        dup_meta = dup_meta_by_id.get(sid)
        if dup_meta is not None:
            if dup_meta["conflicting_files"]:
                reasons.append("conflicting_duplicate_occurrence")
            if dup_meta["conflicting_csv_scores"]:
                reasons.append("conflicting_duplicate_csv_score")
        valid_occs = [o for o in occs if not o["missing_roles"] and not o["invalid_roles"]]
        if not valid_occs:
            if any(o["missing_roles"] for o in occs):
                reasons.append("incomplete_roles")
            if any(o["invalid_roles"] for o in occs):
                reasons.append("invalid_role_payload")
        if reasons:
            rank_ineligible.append({
                "sample_id": sid,
                "original_stem": occs[0]["original_stem"],
                "seed": occs[0]["seed"],
                "sample_index": occs[0]["sample_index"],
                "reasons": reasons,
            })
            continue
        # Unambiguous valid occurrence (at most one staged entry even if identically duplicated).
        chosen = valid_occs[0]
        score: float | None = None
        score_source = "default_zero"
        if crows:
            score = float(crows[0]["ranking_score"])
            score_source = "ranking_scores_csv"
        elif isinstance(chosen["summary_obj"], dict):
            raw_val = chosen["summary_obj"].get("ranking_score", chosen["summary_obj"].get("ptm"))
            if type(raw_val) in (int, float) and math.isfinite(float(raw_val)):
                score = float(raw_val)
                score_source = "summary_confidences"
        if score is None:
            score = 0.0
        rank_eligible.append({
            "sample_id": sid,
            "original_stem": chosen["original_stem"],
            "rel_dir": chosen["rel_dir"],
            "seed": chosen["seed"],
            "sample_index": chosen["sample_index"],
            "ranking_score": score,
            "score_source": score_source,
            "files": {role: str(chosen["files"][role]) for role in BOLTZ2_SAMPLE_ROLES},
        })

    # Sort eligible samples best-first while preserving original sample identities.
    rank_eligible.sort(
        key=lambda item: (
            -float(item["ranking_score"]),
            -1 if item["seed"] is None else int(item["seed"]),
            int(item["sample_index"]),
            str(item["sample_id"]),
        )
    )
    ranked_samples: list[dict[str, Any]] = []
    for rank, item in enumerate(rank_eligible):
        ranked_samples.append({
            "rank": rank,
            "staged_model_name": f"{source}_model_{rank}",
            "original_sample_id": item["sample_id"],
            "original_stem": item["original_stem"],
            "original_seed": item["seed"],
            "original_sample_index": item["sample_index"],
            "ranking_score": item["ranking_score"],
            "score_source": item["score_source"],
            "rel_dir": item["rel_dir"],
        })

    physical_occurrence_count = len(physical_occurrences)
    csv_row_count = len(csv_rows)
    observed_occurrence_count = sum(
        max(len(occ_by_id.get(sid, [])), len(csv_by_id.get(sid, [])))
        for sid in all_observed_ids
    )
    unique_observed_count = len(occ_by_id)
    anomalies_detected = bool(
        missing_expected
        or incomplete_roles
        or extras
        or duplicate_occurrences
        or repeated_seed_labels
        or malformed_ranking_rows
        or csv_only_identities
        or rank_ineligible
    )
    if not expectation_known:
        accounting_status = "unknown_expectation_with_anomalies" if anomalies_detected else "unknown_expectation"
        totals_match_expected = None
        set_matches_expected = None
    else:
        totals_match_expected = (observed_occurrence_count == expected_count)
        set_matches_expected = (
            not anomalies_detected
            and len(rank_eligible) == expected_count
            and {item["sample_id"] for item in rank_eligible} == expected_id_set
        )
        if set_matches_expected:
            accounting_status = "complete"
        elif rank_eligible:
            accounting_status = "partial"
        else:
            accounting_status = "incomplete"

    return {
        "schema_name": BOLTZ2_SAMPLE_ACCOUNTING_SCHEMA,
        "schema_version": BOLTZ2_SAMPLE_ACCOUNTING_VERSION,
        "source": source,
        "ext": norm_ext,
        "expectation_known": expectation_known,
        "expected_count": expected_count,
        "expected_unique_count": exp_info["expected_unique_count"],
        "expected_samples_per_seed": expected_samples_per_seed,
        "expected_seeds": norm_expected_seeds,
        "expected_identities": expected_id_list,
        "observed_identities": sorted(occ_by_id),
        "observed_occurrence_count": observed_occurrence_count,
        "physical_occurrence_count": physical_occurrence_count,
        "csv_row_count": csv_row_count,
        "unique_observed_count": unique_observed_count,
        "totals_match_expected": totals_match_expected,
        "set_matches_expected": set_matches_expected,
        "anomalies_detected": anomalies_detected,
        "accounting_status": accounting_status,
        "ignored_best_copy_alias": ignored_best_copy_alias,
        "missing_expected": missing_expected,
        "incomplete_roles": incomplete_roles,
        "extras": extras,
        "duplicate_occurrences": duplicate_occurrences,
        "repeated_seed_labels": repeated_seed_labels,
        "csv_only_identities": csv_only_identities,
        "malformed_ranking_rows": malformed_ranking_rows,
        "rank_eligible_ids": [item["sample_id"] for item in rank_eligible],
        "rank_eligible": rank_eligible,
        "rank_ineligible": rank_ineligible,
        "ranked_samples": ranked_samples,
    }


def _rank_cf_af3_samples(
    raw_out: Path,
    source: str,
    ext: str,
    expected_samples: int | None,
    *,
    expected_seeds: Sequence[int] | None = None,
) -> list[tuple[Path, Path, Path]]:
    """Return ordered [(structure, confidences_json, summary_json), ...] ranked best-first."""
    accounting = account_cf_af3_samples(
        raw_out,
        source,
        ext,
        expected_samples=expected_samples,
        expected_seeds=expected_seeds,
    )
    ranked = accounting["rank_eligible"]
    if not ranked:
        raise FileNotFoundError(f"cf-af3 produced no rank-eligible sample outputs for {source} in {raw_out}")
    return [
        (
            Path(item["files"]["coordinates"]),
            Path(item["files"]["full_detail"]),
            Path(item["files"]["summary"]),
        )
        for item in ranked
    ]


def _copy_exact(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    serialized = (
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.tmp-", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def build_cf_boltz2_producer_manifest(
    *,
    predictions_dir: Path,
    manifest_mode: str,
    metadata_base64: str | None = None,
    producer_sample: str | None = None,
    protein_science_contract_revision: int | None = None,
) -> dict[str, Any]:
    """Build sequence or complex producer_candidates.json bound to untouched cf-af3 outputs."""
    from write_sequence_producer_manifest import _load_metadata, _regular_file_bytes

    if protein_science_contract_revision is not None and protein_science_contract_revision != 1:
        raise ValueError("protein_science_contract_revision must be 1 or omitted")
    if manifest_mode not in ("sequence", "complex"):
        raise ValueError(f"Unsupported manifest_mode: {manifest_mode!r}")

    metadata = _load_metadata(metadata_base64) if manifest_mode == "sequence" else None
    structures = sorted(
        p for p in predictions_dir.iterdir()
        if p.is_file() and not p.is_symlink() and p.suffix.lower() in (".pdb", ".cif", ".mmcif")
    )
    if not structures:
        raise ValueError(f"No predicted structures found in {predictions_dir}")

    candidates: list[dict[str, Any]] = []
    for structure in structures:
        source_bytes = _regular_file_bytes(structure, root=predictions_dir)
        relative = structure.relative_to(predictions_dir).as_posix()
        source_format = "pdb" if structure.suffix.lower() == ".pdb" else "mmcif"
        rank_match = _MODEL_RANK_RE.search(structure.stem)
        parsed_rank = int(rank_match.group(1)) if rank_match else None
        digest = _sha256_bytes(source_bytes)

        if manifest_mode == "sequence":
            assert metadata is not None
            output_key = f"{metadata['producer_artifact_key']}/{relative}"
            rank_val = metadata["producer_rank"] if metadata["producer_rank"] is not None else parsed_rank
            record: dict[str, Any] = {
                **metadata,
                "producer_method": "boltz",
                "producer_rank": rank_val,
                "producer_output_key": output_key,
                "producer_artifact_sha256": digest,
                "source_format": source_format,
            }
            candidate_id = metadata["producer_artifact_id"]
            document_id = output_key
        else:
            if not producer_sample:
                raise ValueError("complex manifest mode requires producer_sample")
            record = {
                "producer_method": "boltz",
                "producer_sample": producer_sample,
                "producer_rank": parsed_rank,
                "producer_output_key": relative,
                "producer_artifact_sha256": digest,
                "source_format": source_format,
            }
            candidate_id = relative
            document_id = relative

        if protein_science_contract_revision == 1:
            conf_path = predictions_dir / f"{structure.stem}_confidences.json"
            summ_path = predictions_dir / f"{structure.stem}_summary_confidences.json"
            conf_bytes = _regular_file_bytes(conf_path, root=predictions_dir)
            summ_bytes = _regular_file_bytes(summ_path, root=predictions_dir)
            record["protein_science_contract_revision"] = 1
            record["boltz_native_identity"] = derive_cf_boltz2_native_identity(
                source=source_bytes,
                structure_name=structure.name,
                confidences_bytes=conf_bytes,
                summary_bytes=summ_bytes,
                candidate_id=candidate_id,
                document_id=document_id,
                provider_revision=COLABFOLD_CUDA_BOLTZ2_REVISION,
            )
        candidates.append(record)

    schema_name = (
        "sequence_structure_producer_candidates"
        if manifest_mode == "sequence"
        else "structure_producer_candidates"
    )
    return {
        "schema_name": schema_name,
        "schema_version": 1,
        "candidates": candidates,
    }


def build_cf_boltz2_invocation(
    *,
    cf_af3_bin: str,
    bundle: Path | str,
    item_flags: Sequence[str] = (),
    gpu_count: int = 1,
    no_fp8: bool = False,
):
    """Build unified Boltz-2 invocation shared across direct, batch-local serve, and cross-job resident paths."""
    from lib.cf_resident_pool import build_cf_native_invocation

    return build_cf_native_invocation(
        family="boltz2",
        binary=cf_af3_bin,
        bundle=bundle,
        no_fp8=no_fp8,
        gpu_count=gpu_count,
        item_flags=item_flags,
    )


def build_cf_boltz2_serve_server_cmd(
    *,
    cf_af3_bin: str,
    bundle: Path,
    serve_dir: Path,
    no_fp8: bool = False,
) -> list[str]:
    """Build single-GPU resident `cf-af3 --family=boltz2 --serve=<dir>` command via unified builder."""
    return build_cf_boltz2_invocation(
        cf_af3_bin=cf_af3_bin,
        bundle=bundle,
        gpu_count=1,
        no_fp8=no_fp8,
    ).build_serve_server_cmd(serve_dir)


def _count_a3m_rows(a3m_text: Any) -> int:
    if not isinstance(a3m_text, str) or not a3m_text.strip():
        return 0
    return sum(1 for line in a3m_text.splitlines() if line.lstrip().startswith(">"))


def compute_boltz2_max_msa(af3_job: dict[str, Any], *, cap: int = 16384) -> int:
    """Compute exact non-truncating --max-msa bound for af3-featurise --family=boltz2.

    Without --max-msa, af3-featurise writes batch.numMsa=16384 even for single-sequence
    inputs, triggering cf-af3 trunk.cuh:528 refusal above ~874 aa on 16 GiB GPUs.
    """
    paired_counts: list[int] = []
    unpaired_counts: list[int] = []
    for entry in af3_job.get("sequences") or []:
        if not isinstance(entry, dict):
            continue
        prot = entry.get("protein")
        if not isinstance(prot, dict):
            continue
        p_cnt = _count_a3m_rows(prot.get("pairedMsa"))
        u_cnt = _count_a3m_rows(prot.get("unpairedMsa"))
        if p_cnt > 0:
            paired_counts.append(p_cnt)
        if u_cnt > 0:
            unpaired_counts.append(u_cnt)
    max_paired = max(paired_counts, default=0)
    if max_paired > 0:
        total = max_paired + sum(max(0, u - 1) for u in unpaired_counts)
    else:
        total = sum(unpaired_counts)
    return max(1, min(int(total), int(cap)))


def prepare_boltz2_yaml_work(
    yaml_path: Path,
    *,
    output_format: str,
    recycling_steps: int,
    sampling_steps: int,
    diffusion_samples: int,
    seed: int | None,
    step_scale: float | None,
    ccd: Path | None,
    af3_featurise_bin: str,
    work_root: Path,
    seeds: Sequence[int] | None = None,
) -> dict[str, Any]:
    """Translate one Boltz YAML and prepare ephemeral featurise/output paths."""
    source = yaml_path.stem
    ext = "cif" if output_format == "cif" else "pdb"
    req_seeds = parse_seed_list(seed=seed, seeds=seeds)
    af3_job, template_specs = translate_boltz_yaml_to_af3(
        yaml_path,
        seed=(req_seeds[0] if req_seeds else None),
    )
    if req_seeds:
        af3_job["modelSeeds"] = list(req_seeds)
    max_msa = compute_boltz2_max_msa(af3_job)

    task_work = (work_root / source).resolve()
    feat_dir = task_work / "featurise_in"
    raw_out = task_work / "raw_out"
    feat_dir.mkdir(parents=True, exist_ok=True)
    raw_out.mkdir(parents=True, exist_ok=True)

    job_json_path = task_work / f"{source}.af3.json"
    job_json_path.write_text(json.dumps(af3_job, indent=2), encoding="utf-8")

    expected_accounting = build_expected_boltz2_identities(
        source=source,
        diffusion_samples=int(diffusion_samples),
        seeds=req_seeds,
    )
    request_meta_path = task_work / f"{source}.request_meta.json"
    _atomic_write_json(request_meta_path, {
        "schema_name": _REQUEST_META_SCHEMA,
        "schema_version": 1,
        "source": source,
        "ext": ext,
        "diffusion_samples": int(diffusion_samples),
        "requested_seeds": req_seeds,
        "recycling_steps": int(recycling_steps),
        "sampling_steps": int(sampling_steps),
        "step_scale": step_scale,
    })

    feat_cmd = [
        af3_featurise_bin,
        str(feat_dir),
        "--no-weights",
        "--family=boltz2",
        f"--job={job_json_path}",
        f"--max-msa={max_msa}",
    ]
    if ccd is not None:
        feat_cmd.append(f"--ccd={ccd}")
    if template_specs:
        feat_cmd.append(f"--template={','.join(template_specs)}")

    fold_out = raw_out / f"{source}.{ext}"
    serve_flags = [
        f"--recycles={int(recycling_steps)}",
        f"--steps={int(sampling_steps)}",
        f"--samples={int(diffusion_samples)}",
        "--msa-draw=pass",
        f"--out={fold_out}",
    ]
    if req_seeds:
        serve_flags.append(f"--seeds={','.join(str(s) for s in req_seeds)}")
    if step_scale is not None:
        serve_flags.append(f"--step-scale={step_scale}")

    return {
        "source": source,
        "ext": ext,
        "task_work": task_work,
        "feat_dir": feat_dir,
        "raw_out": raw_out,
        "fold_out": fold_out,
        "job_json_path": job_json_path,
        "request_meta_path": request_meta_path,
        "requested_seeds": req_seeds,
        "expected_accounting": expected_accounting,
        "max_msa": max_msa,
        "feat_cmd": feat_cmd,
        "serve_flags": serve_flags,
    }


def _load_request_meta(raw_out: Path, source: str) -> dict[str, Any] | None:
    meta_path = raw_out.parent / f"{source}.request_meta.json"
    if not meta_path.is_file() or meta_path.is_symlink():
        return None
    parsed, err = _strict_load_json_dict(meta_path)
    if err is not None or not isinstance(parsed, dict):
        return None
    if parsed.get("schema_name") != _REQUEST_META_SCHEMA or parsed.get("source") != source:
        return None
    return parsed


def stage_boltz2_yaml_outputs(
    *,
    raw_out: Path,
    source: str,
    ext: str,
    diffusion_samples: int | None,
    output_dir: Path,
    flat_output_dir: Path | None,
    seed: int | None = None,
    seeds: Sequence[int] | None = None,
    accounting_out: Path | None = None,
) -> list[dict[str, Any]]:
    """Account, rank, and stage untouched cf-af3 Boltz-2 outputs for one YAML source.

    Builds pre-ranking sample accounting from expected request identities (recovering
    requested_seeds from request_meta.json when invoked via resident cf_serve_batch),
    writes `{source}_sample_accounting.json`, preserves original IDs through sorting,
    and keeps valid partial evidence.
    """
    req_seeds = parse_seed_list(seed=seed, seeds=seeds)
    eff_samples = diffusion_samples
    req_meta = _load_request_meta(raw_out, source)
    if req_meta is not None:
        if req_seeds is None and req_meta.get("requested_seeds") is not None:
            req_seeds = parse_seed_list(seeds=req_meta["requested_seeds"])
        if eff_samples is None and req_meta.get("diffusion_samples") is not None:
            eff_samples = int(req_meta["diffusion_samples"])

    accounting = account_cf_af3_samples(
        raw_out,
        source,
        ext,
        expected_samples=eff_samples,
        expected_seeds=req_seeds,
    )
    native_dir = output_dir / source
    native_dir.mkdir(parents=True, exist_ok=True)
    ranked_items = accounting["rank_eligible"]

    staged_rows: list[dict[str, Any]] = []
    for rank, item in enumerate(ranked_items):
        struct_src = Path(item["files"]["coordinates"])
        conf_src = Path(item["files"]["full_detail"])
        summ_src = Path(item["files"]["summary"])
        stem = f"{source}_model_{rank}"
        struct_name = f"{stem}.{ext}"
        conf_name = f"{stem}_confidences.json"
        summ_name = f"{stem}_summary_confidences.json"
        _copy_exact(struct_src, native_dir / struct_name)
        _copy_exact(conf_src, native_dir / conf_name)
        _copy_exact(summ_src, native_dir / summ_name)
        if flat_output_dir is not None:
            flat_output_dir.mkdir(parents=True, exist_ok=True)
            _copy_exact(struct_src, flat_output_dir / struct_name)
            _copy_exact(conf_src, flat_output_dir / conf_name)
            _copy_exact(summ_src, flat_output_dir / summ_name)
        staged_rows.append({
            "source_id": source,
            "native_model_index": rank,
            "structure": struct_name,
            "confidences": conf_name,
            "summary_confidences": summ_name,
            "dialect": COLABFOLD_CUDA_BOLTZ2_DIALECT,
            "provider_revision": COLABFOLD_CUDA_BOLTZ2_REVISION,
            "original_sample_id": item["sample_id"],
            "original_stem": item["original_stem"],
            "original_seed": item["seed"],
            "original_sample_index": item["sample_index"],
            "ranking_score": item["ranking_score"],
            "accounting_status": accounting["accounting_status"],
        })

    # Strip absolute ephemeral work paths before persisting accounting sidecar.
    persisted_accounting = {
        k: v for k, v in accounting.items() if k != "rank_eligible"
    }
    persisted_accounting["staged_models"] = [
        {
            "native_model_index": r["native_model_index"],
            "structure": r["structure"],
            "confidences": r["confidences"],
            "summary_confidences": r["summary_confidences"],
            "original_sample_id": r["original_sample_id"],
            "original_stem": r["original_stem"],
            "original_seed": r["original_seed"],
            "original_sample_index": r["original_sample_index"],
            "ranking_score": r["ranking_score"],
        }
        for r in staged_rows
    ]
    _atomic_write_json(native_dir / f"{source}_sample_accounting.json", persisted_accounting)
    if flat_output_dir is not None:
        flat_output_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(flat_output_dir / f"{source}_sample_accounting.json", persisted_accounting)
    if accounting_out is not None:
        _atomic_write_json(accounting_out, persisted_accounting)

    if not staged_rows:
        raise FileNotFoundError(f"cf-af3 produced no rank-eligible sample outputs for {source} in {raw_out}")
    return staged_rows


def discover_boltz_yamls(input_dir: Path) -> list[Path]:
    """Return sorted Boltz-2 YAML files (*.yaml, *.yml) directly under input_dir."""
    return sorted(
        p for p in input_dir.iterdir()
        if p.is_file() and p.suffix.lower() in {".yaml", ".yml"}
    )


def resolve_boltz2_execution_mode(
    *,
    no_serve: bool,
    gpu_count: int,
    item_count: int,
    bundle_id: str,
    no_fp8: bool,
    seeds: Sequence[int] | None = None,
) -> str:
    """Distinguish cross-job resident reuse, batch-local serve, and direct native execution."""
    if no_serve or gpu_count > 1 or item_count < 1:
        return "direct_native"
    if seeds is not None and len(seeds) > 1:
        return "direct_native"
    from lib.cf_serve_batch import can_use_serve_batch, has_compatible_resident_server

    if not can_use_serve_batch(
        gpu_count=gpu_count,
        item_count=item_count,
        eligible=True,
        family="boltz2",
        weights_bundle_id=bundle_id,
        no_fp8=no_fp8,
    ):
        return "direct_native"
    if has_compatible_resident_server(
        family="boltz2",
        weights_bundle_id=bundle_id,
        no_fp8=no_fp8,
        gpu_count=1,
    ):
        return "cross_job_resident"
    return "batch_local_serve" if int(item_count) >= 2 else "cross_job_resident"


def resolve_use_serve_decision(
    *,
    no_serve: bool,
    gpu_count: int,
    item_count: int,
    bundle_id: str,
    no_fp8: bool,
    seeds: Sequence[int] | None = None,
) -> bool:
    """Shared serve-routing decision used identically by --dry-run and actual invocation."""
    return resolve_boltz2_execution_mode(
        no_serve=no_serve,
        gpu_count=gpu_count,
        item_count=item_count,
        bundle_id=bundle_id,
        no_fp8=no_fp8,
        seeds=seeds,
    ) in {"cross_job_resident", "batch_local_serve"}


def run_single_yaml(
    yaml_path: Path,
    *,
    output_dir: Path,
    flat_output_dir: Path | None,
    output_format: str,
    recycling_steps: int,
    sampling_steps: int,
    diffusion_samples: int,
    seed: int | None,
    step_scale: float | None,
    gpu_count: int,
    bundle: Path,
    ccd: Path | None,
    af3_featurise_bin: str,
    cf_af3_bin: str,
    work_root: Path,
    no_fp8: bool = False,
    seeds: Sequence[int] | None = None,
) -> list[dict[str, Any]]:
    req_seeds = parse_seed_list(seed=seed, seeds=seeds)
    prep = prepare_boltz2_yaml_work(
        yaml_path,
        output_format=output_format,
        recycling_steps=recycling_steps,
        sampling_steps=sampling_steps,
        diffusion_samples=diffusion_samples,
        seed=seed,
        seeds=req_seeds,
        step_scale=step_scale,
        ccd=ccd,
        af3_featurise_bin=af3_featurise_bin,
        work_root=work_root,
    )
    source = prep["source"]
    ext = prep["ext"]
    feat_dir = prep["feat_dir"]
    raw_out = prep["raw_out"]
    fold_out = prep["fold_out"]
    feat_cmd = prep["feat_cmd"]

    # Stage 1: af3-featurise (direct two-stage mode; NEVER touches :ro weights!)
    print(f"[cf-boltz2] Stage 1 ({source}): {' '.join(feat_cmd)}", flush=True)
    subprocess.run(feat_cmd, check=True)

    # Stage 2: cf-af3 direct native fold against :ro bundle via unified invocation builder
    invocation = build_cf_boltz2_invocation(
        cf_af3_bin=cf_af3_bin,
        bundle=bundle,
        item_flags=prep["serve_flags"],
        gpu_count=gpu_count,
        no_fp8=no_fp8,
    )
    fold_cmd = invocation.build_direct_cmd(feat_dir)
    print(f"[cf-boltz2] Stage 2 ({source}): {' '.join(fold_cmd)}", flush=True)
    subprocess.run(fold_cmd, check=True)

    return stage_boltz2_yaml_outputs(
        raw_out=raw_out,
        source=source,
        ext=ext,
        diffusion_samples=diffusion_samples,
        output_dir=output_dir,
        flat_output_dir=flat_output_dir,
        seeds=req_seeds,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    src_group = parser.add_mutually_exclusive_group()
    src_group.add_argument("--input-dir", type=Path, help="Directory of Boltz-2 *.yaml/*.yml inputs")
    src_group.add_argument("--yaml", type=Path, help="Single Boltz-2 YAML input")
    src_group.add_argument("--yamls", type=Path, nargs="+", help="One or more Boltz-2 YAML inputs")
    src_group.add_argument("--input", type=Path, help="Boltz-2 YAML file or directory of *.yaml/*.yml inputs")
    parser.add_argument("--output-dir", "--output_dir", dest="output_dir", type=Path, default=Path("boltz_results_yamls/predictions"))
    parser.add_argument("--flat-output-dir", type=Path, default=None)
    parser.add_argument("--output-format", "--output_format", dest="output_format", choices=["pdb", "cif"], default="pdb")
    parser.add_argument("--recycling-steps", "--recycling_steps", dest="recycling_steps", type=int, default=3)
    parser.add_argument("--sampling-steps", "--sampling_steps", dest="sampling_steps", type=int, default=50)
    parser.add_argument("--diffusion-samples", "--diffusion_samples", dest="diffusion_samples", type=int, default=1)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--seeds", type=str, default=None, help="Comma-separated explicit seed list")
    parser.add_argument("--step-scale", "--step_scale", dest="step_scale", type=float, default=None)
    parser.add_argument("--gpu-count", "--gpu_count", "--gpus", dest="gpu_count", type=int, default=1)
    parser.add_argument("--no-fp8", action="store_true", default=False)
    parser.add_argument("--no-serve", action="store_true", default=False)
    parser.add_argument("--dry-run", action="store_true", default=False)
    parser.add_argument("--bundle", type=str, default=None)
    parser.add_argument("--ccd", type=str, default=None)
    parser.add_argument("--af3-featurise-bin", default="af3-featurise")
    parser.add_argument("--cf-af3-bin", default="cf-af3")
    parser.add_argument("--work-dir", type=Path, default=None)
    parser.add_argument("--manifest-output", type=Path, default=None)
    parser.add_argument("--manifest-mode", choices=["sequence", "complex"], default=None)
    parser.add_argument("--metadata-base64", type=str, default=None)
    parser.add_argument("--producer-sample", type=str, default=None)
    parser.add_argument("--producer-sample-base64", type=str, default=None)
    parser.add_argument("--protein-science-contract-revision", type=int, choices=[1], default=None)
    parser.add_argument("--write-manifest-only", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    producer_sample = args.producer_sample
    if args.producer_sample_base64 is not None:
        producer_sample = base64.b64decode(args.producer_sample_base64, validate=True).decode("utf-8")

    if not args.write_manifest_only:
        if args.yaml is not None:
            yamls = [args.yaml]
        elif args.yamls:
            yamls = list(args.yamls)
        elif args.input is not None:
            yamls = discover_boltz_yamls(args.input) if args.input.is_dir() else [args.input]
        elif args.input_dir is not None:
            yamls = discover_boltz_yamls(args.input_dir)
        else:
            raise SystemExit("Either --input-dir, --yaml, --yamls, or --input is required unless --write-manifest-only is set")
        if not yamls:
            raise SystemExit("No Boltz YAML files found")
        if args.recycling_steps < 0:
            raise SystemExit("--recycling-steps must be >= 0")
        if args.sampling_steps < 1:
            raise SystemExit("--sampling-steps must be >= 1")
        if args.diffusion_samples < 1:
            raise SystemExit("--diffusion-samples must be >= 1")
        if args.gpu_count < 1:
            raise SystemExit("--gpu-count must be >= 1")

        req_seeds = parse_seed_list(seed=args.seed, seeds=args.seeds)
        if args.dry_run:
            try:
                bundle_id = resolve_bundle_path(args.bundle).name
            except FileNotFoundError:
                bundle_id = Path(args.bundle).name if args.bundle else "af3am-boltz2"
            dry_exec_mode = resolve_boltz2_execution_mode(
                no_serve=bool(args.no_serve),
                gpu_count=int(args.gpu_count),
                item_count=len(yamls),
                bundle_id=bundle_id,
                no_fp8=bool(args.no_fp8),
                seeds=req_seeds,
            )
            dry_use_serve = dry_exec_mode in {"cross_job_resident", "batch_local_serve"}
            plan = {
                "family": "boltz2",
                "runtime_backend": "colabfold_cuda",
                "execution_mode": dry_exec_mode,
                "yamls": [str(p) for p in yamls],
                "sources": [p.stem for p in yamls],
                "item_count": len(yamls),
                "batch_mode": len(yamls) > 1,
                "use_serve": dry_use_serve,
                "fallback_to_local_server": len(yamls) > 1,
                "gpu_count": int(args.gpu_count),
                "output_dir": str(args.output_dir),
                "output_format": args.output_format,
                "recycling_steps": int(args.recycling_steps),
                "sampling_steps": int(args.sampling_steps),
                "diffusion_samples": int(args.diffusion_samples),
                "seed": req_seeds[0] if (req_seeds and len(req_seeds) == 1) else args.seed,
                "seeds": req_seeds,
                "step_scale": args.step_scale,
                "fp8_enabled": not bool(args.no_fp8),
                "expected_accounting": {
                    p.stem: build_expected_boltz2_identities(
                        source=p.stem,
                        diffusion_samples=int(args.diffusion_samples),
                        seeds=req_seeds,
                    )
                    for p in yamls
                },
            }
            print(json.dumps(plan, indent=2, sort_keys=True))
            return 0

        bundle = resolve_bundle_path(args.bundle)
        ccd = resolve_ccd_path(args.ccd)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        if args.flat_output_dir is not None:
            args.flat_output_dir.mkdir(parents=True, exist_ok=True)

        if args.work_dir is not None:
            args.work_dir.mkdir(parents=True, exist_ok=True)
            work_ctx = None
            work_root = args.work_dir
        else:
            cwd_tmp = Path.cwd() / "tmp"
            tmp_base = cwd_tmp if (cwd_tmp.is_dir() and os.access(cwd_tmp, os.W_OK | os.X_OK)) else Path(tempfile.gettempdir())
            work_ctx = tempfile.TemporaryDirectory(prefix="cf-boltz2-", dir=tmp_base)
            work_root = Path(work_ctx.name)
        try:
            use_serve = resolve_use_serve_decision(
                no_serve=bool(args.no_serve),
                gpu_count=int(args.gpu_count),
                item_count=len(yamls),
                bundle_id=bundle.name,
                no_fp8=bool(args.no_fp8),
                seeds=req_seeds,
            )

            timings_out_env = os.environ.get("BMS_CF_STAGE_TIMINGS_OUT", "").strip() or None
            ran_via_serve = False
            resident_miss = False
            if use_serve:
                from lib.cf_serve_batch import SCHEMA_MANIFEST, ServeJobFailedError, run_batch_manifest
                from lib.cf_resident_pool import ResidentServerUnavailableError

                serve_manifest: dict[str, Any] = {
                    "schema_name": SCHEMA_MANIFEST,
                    "schema_version": 1,
                    "family": "boltz2",
                    "gpus": int(args.gpu_count),
                    "yamls": [str(p.expanduser().resolve()) for p in yamls],
                    "output_dir": str(args.output_dir.expanduser().resolve()),
                    "flat_output_dir": (
                        str(args.flat_output_dir.expanduser().resolve())
                        if args.flat_output_dir is not None
                        else None
                    ),
                    "output_format": args.output_format,
                    "recycling_steps": int(args.recycling_steps),
                    "sampling_steps": int(args.sampling_steps),
                    "diffusion_samples": int(args.diffusion_samples),
                    "seed": req_seeds[0] if req_seeds else args.seed,
                    "seeds": req_seeds,
                    "step_scale": args.step_scale,
                    "no_fp8": bool(args.no_fp8),
                    "bundle": str(bundle),
                    "ccd": str(ccd) if ccd is not None else None,
                    "af3_featurise_bin": args.af3_featurise_bin,
                    "cf_af3_bin": args.cf_af3_bin,
                    "work_dir": str(work_root.expanduser().resolve()),
                    "fallback_to_local_server": len(yamls) > 1,
                    "request_id": os.environ.get("BMS_JOB_ID") or None,
                    "attempt_id": os.environ.get("BMS_ATTEMPT_ID") or None,
                    "timings_out": timings_out_env,
                }
                try:
                    serve_receipt = run_batch_manifest(serve_manifest)
                    if isinstance(serve_receipt, dict) and int(serve_receipt.get("failed_count", 0) or 0) > 0:
                        first_err = next(
                            (it for it in serve_receipt.get("items", []) if it.get("status") != "ok"),
                            {},
                        )
                        rc = int(first_err.get("exit_code") or 1)
                        raise SystemExit(rc if rc != 0 else 1)
                    ran_via_serve = True
                except ServeJobFailedError as exc:
                    print(str(exc), file=sys.stderr, flush=True)
                    raise SystemExit(int(exc.exit_code) if exc.exit_code else 1)
                except ResidentServerUnavailableError as exc:
                    resident_miss = True
                    print(
                        f"[cf-boltz2] Resident --serve unavailable ({exc}); falling back cleanly to direct native colabfold-cuda execution",
                        file=sys.stderr,
                        flush=True,
                    )

            if not ran_via_serve:
                import time as _time
                from lib.cf_resident_pool import build_stage_timings

                t_direct0 = _time.monotonic()
                all_rows: list[dict[str, Any]] = []
                for yaml_path in yamls:
                    rows = run_single_yaml(
                        yaml_path,
                        output_dir=args.output_dir,
                        flat_output_dir=args.flat_output_dir,
                        output_format=args.output_format,
                        recycling_steps=args.recycling_steps,
                        sampling_steps=args.sampling_steps,
                        diffusion_samples=args.diffusion_samples,
                        seed=args.seed,
                        seeds=req_seeds,
                        step_scale=args.step_scale,
                        gpu_count=args.gpu_count,
                        bundle=bundle,
                        ccd=ccd,
                        af3_featurise_bin=args.af3_featurise_bin,
                        cf_af3_bin=args.cf_af3_bin,
                        work_root=work_root,
                        no_fp8=bool(args.no_fp8),
                    )
                    all_rows.extend(rows)
                if timings_out_env:
                    total_ms = max(0.0, (_time.monotonic() - t_direct0) * 1000.0)
                    direct_timings = build_stage_timings(compute_ms=total_ms, total_ms=total_ms)
                    direct_timings.update({
                        "family": "boltz2",
                        "runtime_backend": "colabfold_cuda",
                        "execution_mode": "direct_native",
                        "reuse_scope": "none",
                        "resident_miss": resident_miss,
                        "gpu_count": int(args.gpu_count),
                        "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
                    })
                    _atomic_write_json(Path(timings_out_env).expanduser().resolve(), direct_timings)
        finally:
            if work_ctx is not None:
                work_ctx.cleanup()

    if args.manifest_output is not None:
        if not args.manifest_mode:
            raise SystemExit("--manifest-output requires --manifest-mode (sequence or complex)")
        manifest_dir = args.flat_output_dir if args.flat_output_dir is not None else args.output_dir
        manifest = build_cf_boltz2_producer_manifest(
            predictions_dir=manifest_dir,
            manifest_mode=args.manifest_mode,
            metadata_base64=args.metadata_base64,
            producer_sample=producer_sample,
            protein_science_contract_revision=args.protein_science_contract_revision,
        )
        _atomic_write_json(args.manifest_output, manifest)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
