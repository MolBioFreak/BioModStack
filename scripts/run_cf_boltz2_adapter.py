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
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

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


def _rank_cf_af3_samples(raw_out: Path, source: str, ext: str, expected_samples: int) -> list[tuple[Path, Path, Path]]:
    """Return ordered [(structure, confidences_json, summary_json), ...] ranked best-first."""
    if expected_samples <= 1:
        struct = raw_out / f"{source}.{ext}"
        conf = raw_out / f"{source}_confidences.json"
        summ = raw_out / f"{source}_summary_confidences.json"
        if not (struct.is_file() and conf.is_file() and summ.is_file()):
            raise FileNotFoundError(f"cf-af3 missing expected outputs in {raw_out} for {source}")
        return [(struct, conf, summ)]

    # Multi-sample: read ranking_scores.csv when present, fallback to summary ranking_score
    score_by_sample: dict[int, float] = {}
    ranking_csv = raw_out / f"{source}_ranking_scores.csv"
    if ranking_csv.is_file():
        with ranking_csv.open("r", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                try:
                    sample_idx = int(row["sample"])
                    score_by_sample[sample_idx] = float(row["ranking_score"])
                except (KeyError, TypeError, ValueError):
                    continue

    found: list[tuple[float, int, Path, Path, Path]] = []
    for k in range(expected_samples):
        struct = raw_out / f"{source}_sample{k}.{ext}"
        conf = raw_out / f"{source}_sample{k}_confidences.json"
        summ = raw_out / f"{source}_sample{k}_summary_confidences.json"
        if not (struct.is_file() and conf.is_file() and summ.is_file()):
            continue
        score = score_by_sample.get(k)
        if score is None:
            try:
                summary_obj = json.loads(summ.read_text(encoding="utf-8"))
                score = float(summary_obj.get("ranking_score", summary_obj.get("ptm", 0.0)))
            except Exception:
                score = 0.0
        found.append((score, k, struct, conf, summ))

    if not found:
        # Fallback if cf-af3 wrote single un-suffixed best output
        struct = raw_out / f"{source}.{ext}"
        conf = raw_out / f"{source}_confidences.json"
        summ = raw_out / f"{source}_summary_confidences.json"
        if struct.is_file() and conf.is_file() and summ.is_file():
            return [(struct, conf, summ)]
        raise FileNotFoundError(f"cf-af3 produced no sample outputs for {source} in {raw_out}")

    # Highest ranking_score first (rank 0 = model_0); deterministic tie-break by sample index.
    found.sort(key=lambda item: (-item[0], item[1]))
    return [(s, c, m) for _, _, s, c, m in found]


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


def build_cf_boltz2_serve_server_cmd(
    *,
    cf_af3_bin: str,
    bundle: Path,
    serve_dir: Path,
    no_fp8: bool = False,
) -> list[str]:
    """Build single-GPU resident `cf-af3 --family=boltz2 --serve=<dir>` command."""
    cmd = [
        cf_af3_bin,
        "-",
        f"--bundle={bundle}",
        "--family=boltz2",
        "--fold",
        "--fast",
        "--msa-draw=pass",
    ]
    if no_fp8:
        cmd.append("--no-fp8")
    cmd.append(f"--serve={serve_dir}")
    return cmd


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
) -> dict[str, Any]:
    """Translate one Boltz YAML and prepare ephemeral featurise/output paths."""
    source = yaml_path.stem
    ext = "cif" if output_format == "cif" else "pdb"
    af3_job, template_specs = translate_boltz_yaml_to_af3(yaml_path, seed=seed)
    max_msa = compute_boltz2_max_msa(af3_job)

    task_work = (work_root / source).resolve()
    feat_dir = task_work / "featurise_in"
    raw_out = task_work / "raw_out"
    feat_dir.mkdir(parents=True, exist_ok=True)
    raw_out.mkdir(parents=True, exist_ok=True)

    job_json_path = task_work / f"{source}.af3.json"
    job_json_path.write_text(json.dumps(af3_job, indent=2), encoding="utf-8")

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
    if seed is not None:
        serve_flags.append(f"--seeds={int(seed)}")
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
        "max_msa": max_msa,
        "feat_cmd": feat_cmd,
        "serve_flags": serve_flags,
    }


def stage_boltz2_yaml_outputs(
    *,
    raw_out: Path,
    source: str,
    ext: str,
    diffusion_samples: int,
    output_dir: Path,
    flat_output_dir: Path | None,
) -> list[dict[str, Any]]:
    """Rank and stage untouched cf-af3 Boltz-2 outputs for one YAML source."""
    ranked = _rank_cf_af3_samples(raw_out, source, ext, diffusion_samples)
    native_dir = output_dir / source
    native_dir.mkdir(parents=True, exist_ok=True)
    staged_rows: list[dict[str, Any]] = []
    for rank, (struct_src, conf_src, summ_src) in enumerate(ranked):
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
        })
    return staged_rows


def discover_boltz_yamls(input_dir: Path) -> list[Path]:
    """Return sorted Boltz-2 YAML files (*.yaml, *.yml) directly under input_dir."""
    return sorted(
        p for p in input_dir.iterdir()
        if p.is_file() and p.suffix.lower() in {".yaml", ".yml"}
    )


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
) -> list[dict[str, Any]]:
    prep = prepare_boltz2_yaml_work(
        yaml_path,
        output_format=output_format,
        recycling_steps=recycling_steps,
        sampling_steps=sampling_steps,
        diffusion_samples=diffusion_samples,
        seed=seed,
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

    # Stage 2: cf-af3 direct fold against :ro bundle
    fold_cmd = [
        cf_af3_bin,
        str(feat_dir),
        f"--bundle={bundle}",
        "--family=boltz2",
        "--fold",
        "--fast",
        f"--recycles={int(recycling_steps)}",
        f"--steps={int(sampling_steps)}",
        f"--samples={int(diffusion_samples)}",
        "--msa-draw=pass",
        f"--out={fold_out}",
    ]
    if gpu_count > 1:
        fold_cmd.append(f"--gpus={int(gpu_count)}")
    if no_fp8:
        fold_cmd.append("--no-fp8")
    if seed is not None:
        fold_cmd.append(f"--seeds={int(seed)}")
    if step_scale is not None:
        fold_cmd.append(f"--step-scale={step_scale}")
    print(f"[cf-boltz2] Stage 2 ({source}): {' '.join(fold_cmd)}", flush=True)
    subprocess.run(fold_cmd, check=True)

    return stage_boltz2_yaml_outputs(
        raw_out=raw_out,
        source=source,
        ext=ext,
        diffusion_samples=diffusion_samples,
        output_dir=output_dir,
        flat_output_dir=flat_output_dir,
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

        if args.dry_run:
            plan = {
                "family": "boltz2",
                "yamls": [str(p) for p in yamls],
                "item_count": len(yamls),
                "use_serve": (not args.no_serve and args.gpu_count <= 1 and len(yamls) > 1),
                "gpu_count": int(args.gpu_count),
                "output_dir": str(args.output_dir),
                "output_format": args.output_format,
                "recycling_steps": int(args.recycling_steps),
                "sampling_steps": int(args.sampling_steps),
                "diffusion_samples": int(args.diffusion_samples),
                "seed": args.seed,
                "step_scale": args.step_scale,
                "fp8_enabled": not bool(args.no_fp8),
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
            use_serve = False
            if not args.no_serve and args.gpu_count <= 1 and len(yamls) >= 1:
                from lib.cf_serve_batch import SCHEMA_MANIFEST, can_use_serve_batch, run_batch_manifest

                use_serve = can_use_serve_batch(
                    gpu_count=args.gpu_count,
                    item_count=len(yamls),
                    eligible=True,
                    family="boltz2",
                    weights_bundle_id=bundle.name,
                    no_fp8=bool(args.no_fp8),
                )

            ran_via_serve = False
            if use_serve:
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
                    "seed": args.seed,
                    "step_scale": args.step_scale,
                    "no_fp8": bool(args.no_fp8),
                    "bundle": str(bundle),
                    "ccd": str(ccd) if ccd is not None else None,
                    "af3_featurise_bin": args.af3_featurise_bin,
                    "cf_af3_bin": args.cf_af3_bin,
                    "work_dir": str(work_root.expanduser().resolve()),
                    "fallback_to_local_server": len(yamls) > 1,
                }
                try:
                    run_batch_manifest(serve_manifest)
                    ran_via_serve = True
                except ResidentServerUnavailableError as exc:
                    print(
                        f"[cf-boltz2] Resident --serve unavailable ({exc}); falling back cleanly to direct execution",
                        file=sys.stderr,
                        flush=True,
                    )

            if not ran_via_serve:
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
