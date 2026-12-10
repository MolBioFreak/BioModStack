"""Pinned Boltz native identity derivation from caller-owned byte snapshots.

This module performs no file reads, writes, or publication. Both the publisher
and trusted ingestion can independently derive the native ordering from the
processed structured ledger, then compare a claimed descriptor to that evidence.
Containment/current-job authority belongs to the caller, not to a sidecar hash.
"""
from __future__ import annotations
from io import BytesIO
from pathlib import Path
from typing import Any
import hashlib
import json
import re
import numpy as np
from .structure_identity import _strict_structure_records, residue_identity_axis
from write_sequence_producer_manifest import _reject_duplicate_keys, _reject_json_constant

_BOLTZ_REVISION = "7ebf1be087d4d61a02234c878402838bf3712d8b"

_BOLTZ_CURRENT_REVISION = "d91963a31900df736accc2eaf6e722b8ebf9f586"


def _validate_current_confidence(confidence, chain_map):
    # These additional fields are saved by 2.15.1. Keep the old format strict
    # and do not reinterpret new summary values as per-token measurements.
    ids = {str(c['native_asym_id']): c['chain_id'] for c in chain_map}
    if confidence['chain_ids'] != ids:
        raise ValueError('native confidence chain labels disagree with ledger')
    def distance(v):
        return v is None or (type(v) in (int, float) and np.isfinite(v) and v >= 0)
    def keyed(v):
        return isinstance(v, dict) and v.keys() == ids.keys()
    for suffix in ('', '_unweighted'):
        diagonal = confidence['chains_pae' + suffix]
        pairs = confidence['pair_chains_pae' + suffix]
        if not (distance(confidence['complex_pae' + suffix]) and distance(confidence['complex_ipae' + suffix])
                and keyed(diagonal) and all(distance(x) for x in diagonal.values()) and keyed(pairs)
                and all(keyed(row) and all(distance(x) for x in row.values()) for row in pairs.values())):
            raise ValueError('invalid native PAE summary')
    if type(confidence['structure_checks_passed']) is not bool or any(
        type(confidence[k]) is not int or confidence[k] < 0 for k in _CHECK_COUNTS
    ):
        raise ValueError('invalid native structure check summary')


_CHECK_COUNTS = {'chiral_centers_checked', 'chiral_centers_inverted', 'chiral_centers_flattened',
                 'bonds_checked', 'bonds_out_of_range'}
_CURRENT_EXTRA = _CHECK_COUNTS | {'chain_ids', 'structure_checks_passed'} | {
    k + suffix for k in ('complex_pae', 'complex_ipae', 'chains_pae', 'pair_chains_pae') for suffix in ('', '_unweighted')
}


def derive_boltz_native_identity(*, source: bytes, structure_name: str,
                                 ledger_bytes: bytes, pae_bytes: bytes,
                                 plddt_bytes: bytes, confidence_bytes: bytes,
                                 candidate_id: str, document_id: str,
                                 provider_revision: str | None = None) -> dict[str, Any]:
    for identity in (candidate_id, document_id):
        if not isinstance(identity, str) or not identity.strip():
            raise ValueError("empty producer identity")
    match = re.fullmatch(r"(.+)_model_(\d+)\.pdb", structure_name)
    if match is None or Path(structure_name).name != structure_name:
        raise ValueError("non-native Boltz structure filename")
    record_id = match.group(1)
    with np.load(BytesIO(ledger_bytes), allow_pickle=False) as ledger:
        chains, residues, atoms, mask = (ledger[k] for k in ("chains", "residues", "atoms", "mask"))
    required = ((chains, {"name", "mol_type", "entity_id", "sym_id", "asym_id", "atom_idx", "atom_num", "res_idx", "res_num", "cyclic_period"}),
                (residues, {"name", "res_type", "res_idx", "atom_idx", "atom_num", "atom_center", "atom_disto", "is_standard", "is_present"}),
                (atoms, {"name", "element", "coords", "is_present", "bfactor", "plddt"}))
    for table, fields in required:
        if table.ndim != 1 or set(table.dtype.names or ()) != fields:
            raise ValueError("invalid pinned native structured table")
        for field in fields:
            dtype = table.dtype.fields[field][0]
            if field == "name":
                expected = np.dtype("<U4" if table is atoms else "<U5")
            elif field in {"is_standard", "is_present"}:
                expected = np.dtype("?")
            elif field == "coords":
                expected = np.dtype("3f4")
            elif field in {"bfactor", "plddt"}:
                expected = np.dtype("f4")
            elif field in {"mol_type", "res_type", "element"}:
                expected = np.dtype("i1")
            else:
                expected = np.dtype("i4")
            if dtype != expected:
                raise ValueError("invalid pinned native field dtype")
    if mask.dtype.kind != "b" or mask.shape != (len(chains),) or not mask.any():
        raise ValueError("invalid native chain mask")
    names = [str(c["name"]) for c in chains]
    asym_ids = [int(c["asym_id"]) for c in chains]
    if any(len(n) != 1 or not n.strip() for n in names) or len(set(names)) != len(names):
        raise ValueError("empty, duplicate or PDB-incompatible chain IDs")
    if any(i < 0 for i in asym_ids) or len(set(asym_ids)) != len(asym_ids):
        raise ValueError("invalid native asym IDs")

    records, _ = _strict_structure_records(source, False, 1, "")
    by_identity = {(r.auth_asym_id, r.auth_seq_id, r.residue_name, r.insertion_code): r for r in records}
    native_records, token_map, chain_map, expected_atoms = [], [], [], []
    used_residues, used_atoms = set(), set()
    for source_chain_index, chain in enumerate(chains):
        if not mask[source_chain_index]:
            continue
        if int(chain["mol_type"]) != 0:
            raise ValueError("native identity unavailable: non-protein/atom-token axis unsupported")
        start, count = int(chain["res_idx"]), int(chain["res_num"])
        if start < 0 or count <= 0 or start + count > len(residues):
            raise ValueError("native residue span out of bounds")
        chain_atom_start, chain_atom_count = int(chain["atom_idx"]), int(chain["atom_num"])
        chain_atoms = []
        chain_map.append(dict(native_asym_id=int(chain["asym_id"]), source_chain_index=source_chain_index,
                              output_asym_id=len(chain_map), chain_id=str(chain["name"]),
                              native_entity_id=int(chain["entity_id"]), native_sym_id=int(chain["sym_id"])))
        for ri in range(start, start + count):
            res = residues[ri]
            identity = (str(chain["name"]), int(res["res_idx"]) + 1, str(res["name"])[:3], "")
            if ri in used_residues or identity not in by_identity:
                raise ValueError("native ledger does not identify written polymer residue")
            used_residues.add(ri)
            native_records.append(by_identity[identity])
            ast, anum = int(res["atom_idx"]), int(res["atom_num"])
            if ast < 0 or anum <= 0 or ast + anum > len(atoms):
                raise ValueError("native atom span out of bounds")
            for ai in range(ast, ast + anum):
                if ai in used_atoms:
                    raise ValueError("overlapping native atom spans")
                used_atoms.add(ai)
                chain_atoms.append(ai)
                expected_atoms.append((identity[0], identity[1], identity[2], str(atoms[ai]["name"])))
            token_map.append(dict(token_index=len(token_map), source_chain_index=source_chain_index,
                                  native_asym_id=int(chain["asym_id"]), source_residue_index=ri,
                                  native_res_idx=int(res["res_idx"]), structure_residue_index=by_identity[identity].index))
        if chain_atoms != list(range(chain_atom_start, chain_atom_start + chain_atom_count)):
            raise ValueError("chain and residue atom spans disagree")
    if len(native_records) != len(records) or len({r.index for r in native_records}) != len(records):
        raise ValueError("native token axis is not a bijection to written structure")
    actual_atoms = []
    for line in source.decode("utf-8").splitlines():
        if line.startswith("MODEL ") or line.startswith("HETATM"):
            raise ValueError("unexpected model/heteroatom in native protein output")
        if line.startswith("ATOM  "):
            if line[16].strip() or line[26].strip():
                raise ValueError("native output contains alternate or insertion identity")
            actual_atoms.append((line[21].strip(), int(line[22:26]), line[17:20].strip(), line[12:16].strip()))
    if actual_atoms != expected_atoms:
        raise ValueError("native atom ledger disagrees with exact written structure")
    axis = residue_identity_axis(native_records, candidate_id=candidate_id, document_id=document_id)
    n = len(token_map)

    def artifact(prefix, key, shape):
        name = f"{prefix}_{Path(structure_name).stem}.npz"
        data = pae_bytes if key == "pae" else plddt_bytes
        with np.load(BytesIO(data), allow_pickle=False) as payload:
            if payload.files != [key]:
                raise ValueError("native confidence NPZ keys are not exact")
            array = payload[key]
            if array.shape != shape or array.dtype.kind not in "fi" or not np.isfinite(array).all():
                raise ValueError("native confidence dimensions/values invalid")
            if np.any(array < 0) or (key == "plddt" and np.any(array > 1)):
                raise ValueError("native confidence values outside native domain")
        return dict(artifact_key=name, artifact_sha256=hashlib.sha256(data).hexdigest())

    pae = artifact("pae", "pae", (n, n))
    pae.update(format="boltz_pae_npz", matrix_key="pae", identity_evidence=dict(
        artifact_sha256=pae["artifact_sha256"], matrix_key="pae", row_axis=axis, column_axis=axis))
    plddt = artifact("plddt", "plddt", (n,))
    plddt.update(vector_key="plddt", axis=axis, units="fraction", source_axis="boltz_native_tokens")
    confidence_name = f"confidence_{Path(structure_name).stem}.json"
    confidence = json.loads(confidence_bytes, object_pairs_hook=_reject_duplicate_keys, parse_constant=_reject_json_constant)
    scalar_keys = {"confidence_score", "ptm", "iptm", "ligand_iptm", "protein_iptm",
                   "complex_plddt", "complex_iplddt", "complex_pde", "complex_ipde"}
    base = scalar_keys | {"chains_ptm", "pair_chains_iptm"}
    if not isinstance(confidence, dict) or set(confidence) not in (base, base | _CURRENT_EXTRA):
        raise ValueError("native confidence JSON fields are not exact")
    extra = set(confidence) != base
    if provider_revision is None:
        # Reproduce legacy receipts byte-for-byte. A newer file shape alone is
        # not evidence of a particular Git revision.
        provider_revision = "unrecorded" if extra else _BOLTZ_REVISION
    if provider_revision not in (_BOLTZ_REVISION, _BOLTZ_CURRENT_REVISION):
        provider_revision = 'unrecorded'
    if (provider_revision == _BOLTZ_REVISION and extra) or (provider_revision == _BOLTZ_CURRENT_REVISION and not extra):
        raise ValueError("native confidence fields disagree with recorded release")
    if any(type(confidence[k]) not in (int, float) or not np.isfinite(confidence[k]) or confidence[k] < 0 for k in scalar_keys):
        raise ValueError("non-finite or negative native confidence scalar")
    if extra:
        _validate_current_confidence(confidence, chain_map)
    keys = {str(c["native_asym_id"]) for c in chain_map}
    chain_values = confidence.get("chains_ptm")
    pairs = confidence.get("pair_chains_iptm")
    if not isinstance(chain_values, dict) or set(chain_values) != keys or not isinstance(pairs, dict) or set(pairs) != keys:
        raise ValueError("confidence chain keys disagree with native asym ledger")
    def score(v):
        return type(v) in (int, float) and np.isfinite(v) and 0 <= v <= 1
    if not all(score(v) for v in chain_values.values()) or any(
        not isinstance(row, dict) or set(row) != keys or not all(score(v) for v in row.values()) for row in pairs.values()
    ):
        raise ValueError("invalid native chain confidence values/keys")
    ledger_key = f"native_structure_{record_id}.npz"
    return dict(schema_name="boltz_native_identity", schema_version=1, provider_revision=provider_revision,
                source_axis="boltz_native_tokens", native_token_count=n, token_to_structure=token_map,
                structure_sha256=hashlib.sha256(source).hexdigest(),
                processed_structure=dict(artifact_key=ledger_key, artifact_sha256=hashlib.sha256(ledger_bytes).hexdigest()),
                chain_index_map=chain_map, aligned_error=pae, vectors=[plddt],
                confidence=dict(artifact_key=confidence_name, artifact_sha256=hashlib.sha256(confidence_bytes).hexdigest(),
                                chain_key_namespace="native_asym_id"), role_assignment=None)



def verify_boltz_native_identity(claimed: Any, **snapshots) -> dict[str, Any]:
    """Return independently derived evidence only after exact closed agreement.

    A consistently reordered sidecar is still false if it disagrees with native
    token order. JSON comparison also distinguishes true/1 and exact field types.
    """
    if not isinstance(claimed, dict):
        raise ValueError("invalid native identity claim")
    if claimed.get("dialect") == COLABFOLD_CUDA_BOLTZ2_DIALECT:
        return verify_cf_boltz2_native_identity(claimed=claimed, **snapshots)
    expected = derive_boltz_native_identity(**snapshots, provider_revision=claimed.get("provider_revision"))
    try:
        matches = json.dumps(claimed, sort_keys=True, allow_nan=False) == json.dumps(expected, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        matches = False
    if not matches:
        raise ValueError("claimed identity disagrees with independently derived native ledger")
    return expected


COLABFOLD_CUDA_BOLTZ2_DIALECT = "colabfold_cuda_boltz2_v1"
COLABFOLD_CUDA_BOLTZ2_REVISION = "b3b5187eb624132aa8ab1593cad1dd4793c9d7d9"
COLABFOLD_CUDA_BOLTZ2_UNAVAILABLE_SCALARS = (
    "complex_pde",
    "complex_ipde",
    "complex_iplddt",
    "ligand_iptm",
    "protein_iptm",
    "confidence_score",
)
_CF_BOLTZ2_SUMMARY_REQUIRED = frozenset({"ptm", "mean_plddt", "chain_ptm", "chain_pair_iptm"})
_CF_BOLTZ2_SUMMARY_ALLOWED = _CF_BOLTZ2_SUMMARY_REQUIRED | frozenset({
    "iptm",
    "chain_ids",
    "chain_iptm",
    "chain_plddt",
    "chain_pair_max_contact",
    "chain_pair_pae_min",
    "ranking_score",
    "fraction_disordered",
    "has_clash",
})
_CF_BOLTZ2_CONFIDENCES_REQUIRED = frozenset({
    "atom_chain_ids",
    "atom_plddts",
    "pae",
    "token_chain_ids",
    "token_res_ids",
})
_CF_BOLTZ2_CONFIDENCES_ALLOWED = _CF_BOLTZ2_CONFIDENCES_REQUIRED | frozenset({
    "contact_probs",
    "token_plddts",
})


def _is_finite_number(value: Any) -> bool:
    return type(value) in (int, float) and bool(np.isfinite(value))


def _tokenize_cif_line(line: str) -> list[str]:
    tokens: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        while i < n and line[i] in " 	":
            i += 1
        if i >= n or line[i] == "#":
            break
        if line[i] in ("'", '"'):
            quote = line[i]
            i += 1
            start = i
            while i < n:
                if line[i] == quote and (i + 1 == n or line[i + 1] in " 	"):
                    break
                i += 1
            tokens.append(line[start:i])
            if i < n and line[i] == quote:
                i += 1
        else:
            start = i
            while i < n and line[i] not in " 	":
                i += 1
            tokens.append(line[start:i])
    return tokens


def _parse_cf_cif_atoms(source: bytes) -> list[dict[str, Any]]:
    lines = source.decode("utf-8").splitlines()
    columns: list[str] = []
    atoms: list[dict[str, Any]] = []
    in_atom_loop = False
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if stripped == "loop_":
            j = i + 1
            loop_cols: list[str] = []
            while j < len(lines) and lines[j].strip().startswith("_"):
                loop_cols.append(lines[j].strip())
                j += 1
            if loop_cols and all(col.startswith("_atom_site.") for col in loop_cols):
                columns = [col[len("_atom_site."):] for col in loop_cols]
                in_atom_loop = True
                i = j
                continue
            in_atom_loop = False
            i = j
            continue
        if in_atom_loop:
            if not stripped or stripped.startswith("#") or stripped.startswith("_") or stripped.startswith("data_") or stripped == "loop_":
                if stripped.startswith("#"):
                    i += 1
                    continue
                in_atom_loop = False
                continue
            parts = _tokenize_cif_line(stripped)
            if len(parts) < len(columns):
                raise ValueError("malformed mmCIF _atom_site row")
            row = {col: (None if parts[idx] in (".", "?") else parts[idx]) for idx, col in enumerate(columns)}
            group = row.get("group_PDB")
            if group not in ("ATOM", "HETATM"):
                i += 1
                continue
            model_num = int(row["pdbx_PDB_model_num"]) if row.get("pdbx_PDB_model_num") is not None else 1
            if model_num != 1:
                raise ValueError("unexpected multi-model mmCIF in colabfold-cuda output")
            altloc = row.get("label_alt_id") or ""
            if altloc:
                raise ValueError("unexpected alternate location in colabfold-cuda mmCIF output")
            auth_asym = row.get("auth_asym_id")
            label_asym = row.get("label_asym_id")
            chain_id = auth_asym if auth_asym is not None else label_asym
            auth_seq = int(row["auth_seq_id"]) if row.get("auth_seq_id") is not None else None
            label_seq = int(row["label_seq_id"]) if row.get("label_seq_id") is not None else None
            res_seq = auth_seq if auth_seq is not None else (label_seq if label_seq is not None else 1)
            label_atom = row.get("label_atom_id") or ""
            auth_atom = row.get("auth_atom_id") or label_atom
            element = row.get("type_symbol") or ""
            atoms.append({
                "group_pdb": group,
                "chain_id": chain_id,
                "auth_asym_id": auth_asym,
                "label_asym_id": label_asym,
                "auth_seq_id": auth_seq,
                "label_seq_id": label_seq,
                "res_seq": res_seq,
                "residue_name": row.get("label_comp_id") or "",
                "insertion_code": row.get("pdbx_PDB_ins_code") or "",
                "selected_model": model_num,
                "selected_altloc": altloc,
                "source_entity_id": row.get("label_entity_id"),
                "atom_name": label_atom,
                "auth_atom_name": auth_atom,
                "element": element,
                "coord": np.array([
                    float(row["Cartn_x"]),
                    float(row["Cartn_y"]),
                    float(row["Cartn_z"]),
                ]),
            })
        i += 1
    if not atoms:
        raise ValueError("mmCIF structure contains no atoms")
    return atoms


def _parse_cf_pdb_atoms(source: bytes) -> list[dict[str, Any]]:
    atoms: list[dict[str, Any]] = []
    model_num = 1
    for line in source.decode("utf-8").splitlines():
        if line.startswith("MODEL "):
            model_num = int(line[10:14].strip())
            if model_num != 1:
                raise ValueError("unexpected multi-model PDB in colabfold-cuda output")
            continue
        if not line.startswith(("ATOM  ", "HETATM")):
            continue
        altloc = line[16].strip() if len(line) > 16 else ""
        ins_code = line[26].strip() if len(line) > 26 else ""
        if altloc or ins_code:
            raise ValueError("colabfold-cuda PDB output contains alternate or insertion identity")
        group = "ATOM" if line.startswith("ATOM  ") else "HETATM"
        atom_name = line[12:16].strip()
        res_name = line[17:20].strip()
        chain_id = line[21].strip()
        res_seq = int(line[22:26].strip())
        element = line[76:78].strip() if len(line) >= 78 else ""
        if not element:
            element = re.sub(r"[^A-Za-z]", "", atom_name)[:1] or "X"
        atoms.append({
            "group_pdb": group,
            "chain_id": chain_id,
            "auth_asym_id": chain_id,
            "label_asym_id": None,
            "auth_seq_id": res_seq,
            "label_seq_id": None,
            "res_seq": res_seq,
            "residue_name": res_name,
            "insertion_code": ins_code,
            "selected_model": model_num,
            "selected_altloc": altloc,
            "source_entity_id": None,
            "atom_name": atom_name,
            "auth_atom_name": atom_name,
            "element": element,
            "coord": np.array([
                float(line[30:38].strip()),
                float(line[38:46].strip()),
                float(line[46:54].strip()),
            ]),
        })
    if not atoms:
        raise ValueError("PDB structure contains no atoms")
    return atoms


def _cf_polymer_records_from_atoms(atoms: list[dict[str, Any]], *, is_cif: bool, digest: str) -> list[dict[str, Any]]:
    """Build exact ResidueRecord-compatible dicts without requiring Biopython."""
    groups: dict[tuple, dict[str, Any]] = {}
    ordered: list[tuple] = []
    for atom in atoms:
        instance_chain = atom["label_asym_id"] if atom["label_asym_id"] is not None else atom["auth_asym_id"]
        if instance_chain is None:
            raise ValueError("Missing chain instance namespace")
        entity_instance_id = json.dumps([1, "label" if is_cif else "auth", instance_chain], separators=(",", ":"))
        position = ("label", atom["label_seq_id"]) if atom["label_seq_id"] is not None else ("auth", atom["auth_seq_id"])
        key = (entity_instance_id, position, atom["insertion_code"])
        group = groups.setdefault(key, {"identity": dict(atom, entity_instance_id=entity_instance_id), "atoms": {}})
        name = atom["atom_name"]
        if name in group["atoms"]:
            raise ValueError("Duplicate atom in colabfold-cuda structure")
        group["atoms"][name] = atom
        if name in ("CA", "C1'", "C1"):
            if key in ordered:
                raise ValueError("Duplicate representative atom")
            ordered.append(key)
    records: list[dict[str, Any]] = []
    for key in ordered:
        a = groups[key]["identity"]
        records.append({
            "index": len(records),
            "chain_id": a["auth_asym_id"] if a["auth_asym_id"] is not None else a["label_asym_id"],
            "residue_name": a["residue_name"],
            "insertion_code": a["insertion_code"],
            "selected_model": a["selected_model"],
            "selected_altloc": a["selected_altloc"],
            "auth_asym_id": a["auth_asym_id"],
            "auth_seq_id": a["auth_seq_id"],
            "label_asym_id": a["label_asym_id"],
            "label_seq_id": a["label_seq_id"],
            "source_entity_id": a["source_entity_id"],
            "entity_instance_id": a["entity_instance_id"],
            "res_seq": a["res_seq"],
            "source_sha256": digest,
        })
    return records


def _cf_boltz2_axis_and_token_plddts(
    *,
    source: bytes,
    is_cif: bool,
    confidences: dict[str, Any],
    candidate_id: str,
    document_id: str,
) -> tuple[dict[str, Any], list[float], list[str]]:
    if not isinstance(confidences, dict):
        raise ValueError("colabfold-cuda confidences JSON must be an object")
    keys = set(confidences)
    if not _CF_BOLTZ2_CONFIDENCES_REQUIRED.issubset(keys) or not keys.issubset(_CF_BOLTZ2_CONFIDENCES_ALLOWED):
        raise ValueError("colabfold-cuda confidences JSON fields are not exact")
    token_chain_ids = confidences["token_chain_ids"]
    token_res_ids = confidences["token_res_ids"]
    atom_chain_ids = confidences["atom_chain_ids"]
    atom_plddts = confidences["atom_plddts"]
    pae = confidences["pae"]
    if (
        not isinstance(token_chain_ids, list)
        or not token_chain_ids
        or any(not isinstance(c, str) or not c.strip() for c in token_chain_ids)
    ):
        raise ValueError("invalid colabfold-cuda token_chain_ids")
    n = len(token_chain_ids)
    if (
        not isinstance(token_res_ids, list)
        or len(token_res_ids) != n
        or any(type(r) is not int or r < 1 for r in token_res_ids)
    ):
        raise ValueError("invalid colabfold-cuda token_res_ids")
    if (
        not isinstance(atom_plddts, list)
        or not atom_plddts
        or not isinstance(atom_chain_ids, list)
        or len(atom_chain_ids) != len(atom_plddts)
        or any(not isinstance(c, str) or not c.strip() for c in atom_chain_ids)
        or any(not _is_finite_number(v) or not 0 <= float(v) <= 100 for v in atom_plddts)
    ):
        raise ValueError("invalid colabfold-cuda atom_plddts or atom_chain_ids")
    if (
        not isinstance(pae, list)
        or len(pae) != n
        or any(
            not isinstance(row, list)
            or len(row) != n
            or any(not _is_finite_number(v) or float(v) < 0 for v in row)
            for row in pae
        )
    ):
        raise ValueError("invalid colabfold-cuda PAE matrix")

    atoms = _parse_cf_cif_atoms(source) if is_cif else _parse_cf_pdb_atoms(source)
    if len(atoms) != len(atom_plddts):
        raise ValueError("colabfold-cuda atom_plddts length disagrees with written structure atoms")
    if [a["chain_id"] for a in atoms] != atom_chain_ids:
        raise ValueError("colabfold-cuda atom_chain_ids disagree with written structure atoms")

    digest = hashlib.sha256(source).hexdigest()
    # Group contiguous written atoms by residue identity (chain_id, res_seq, residue_name, ins_code).
    spans: list[tuple[tuple[str, int, str, str], list[int]]] = []
    for ai, atom in enumerate(atoms):
        key = (atom["chain_id"], atom["res_seq"], atom["residue_name"], atom["insertion_code"])
        if spans and spans[-1][0] == key:
            spans[-1][1].append(ai)
        else:
            spans.append((key, [ai]))

    if not is_cif:
        records, _ = _strict_structure_records(source, False, 1, "")
        polymer_records = [
            {
                "index": r.index,
                "chain_id": r.chain_id,
                "residue_name": r.residue_name,
                "insertion_code": r.insertion_code,
                "selected_model": r.selected_model,
                "selected_altloc": r.selected_altloc,
                "auth_asym_id": r.auth_asym_id,
                "auth_seq_id": r.auth_seq_id,
                "label_asym_id": r.label_asym_id,
                "label_seq_id": r.label_seq_id,
                "source_entity_id": r.source_entity_id,
                "entity_instance_id": r.entity_instance_id,
                "res_seq": r.residue_number,
                "source_sha256": r.source_sha256,
            }
            for r in records
        ]
    else:
        polymer_records = _cf_polymer_records_from_atoms(atoms, is_cif=True, digest=digest)

    unique_chains: list[str] = []
    for cid in token_chain_ids:
        if cid not in unique_chains:
            unique_chains.append(cid)

    identity_keys = (
        "index", "chain_id", "residue_name", "insertion_code", "selected_model",
        "selected_altloc", "auth_asym_id", "auth_seq_id", "label_asym_id",
        "label_seq_id", "source_entity_id", "entity_instance_id",
    )

    # Case 1: Pure polymer bijection (matches _strict_structure_records 1:1).
    if (
        len(polymer_records) == n
        and len(spans) == n
        and [(r["chain_id"], r["res_seq"]) for r in polymer_records] == list(zip(token_chain_ids, token_res_ids))
    ):
        residues_out = [{k: r[k] for k in identity_keys} for r in polymer_records]
        token_plddts = [
            float(sum(float(atom_plddts[ai]) for ai in span_atoms) / len(span_atoms)) / 100.0
            for _, span_atoms in spans
        ]
        if any(not np.isfinite(v) or not 0.0 <= v <= 1.0 for v in token_plddts):
            raise ValueError("colabfold-cuda per-residue pLDDT outside [0, 1]")
        axis = {
            "candidate_id": candidate_id,
            "document_id": document_id,
            "source_sha256": digest,
            "residues": residues_out,
        }
        return axis, token_plddts, unique_chains

    # Case 2: Mixed polymer + non-polymer/atomized tokens (e.g. protein + ligand).
    polymer_by_key = {
        (r["chain_id"], r["res_seq"], r["residue_name"], r["insertion_code"]): r
        for r in polymer_records
    }
    token_rows: list[dict[str, Any]] = []
    token_plddts = []
    cursor = 0
    for span_key, span_atoms in spans:
        chain_id, res_seq, res_name, ins_code = span_key
        if cursor >= n or (token_chain_ids[cursor], token_res_ids[cursor]) != (chain_id, res_seq):
            raise ValueError("colabfold-cuda token axis disagrees with written structure residue order")
        # Determine how many consecutive tokens belong to this residue span:
        # 1 token for a standard polymer residue, or len(span_atoms) tokens for atomized ligand/non-standard residue.
        poly = polymer_by_key.get(span_key)
        is_atomized = (
            poly is None
            or (
                len(span_atoms) > 1
                and cursor + len(span_atoms) <= n
                and all(
                    (token_chain_ids[cursor + offset], token_res_ids[cursor + offset]) == (chain_id, res_seq)
                    for offset in range(len(span_atoms))
                )
            )
        )
        if not is_atomized and poly is not None:
            row = {k: poly[k] for k in identity_keys}
            row["index"] = len(token_rows)
            token_rows.append(row)
            token_plddts.append(
                float(sum(float(atom_plddts[ai]) for ai in span_atoms) / len(span_atoms)) / 100.0
            )
            cursor += 1
        else:
            if cursor + len(span_atoms) > n:
                raise ValueError("colabfold-cuda atomized token span exceeds token count")
            for offset, ai in enumerate(span_atoms):
                if (token_chain_ids[cursor + offset], token_res_ids[cursor + offset]) != (chain_id, res_seq):
                    raise ValueError("colabfold-cuda atomized token identity mismatch")
                a = atoms[ai]
                instance_chain = a["label_asym_id"] if a["label_asym_id"] is not None else a["auth_asym_id"]
                token_rows.append({
                    "index": len(token_rows),
                    "chain_id": a["chain_id"],
                    "residue_name": a["residue_name"],
                    "insertion_code": a["insertion_code"],
                    "selected_model": a["selected_model"],
                    "selected_altloc": a["selected_altloc"],
                    "auth_asym_id": a["auth_asym_id"],
                    "auth_seq_id": a["auth_seq_id"],
                    "label_asym_id": a["label_asym_id"],
                    "label_seq_id": a["label_seq_id"],
                    "source_entity_id": a["source_entity_id"],
                    "entity_instance_id": json.dumps([1, "label" if is_cif else "auth", instance_chain], separators=(",", ":")),
                    "label_atom_id": a["atom_name"],
                    "auth_atom_id": a["auth_atom_name"],
                    "element": a["element"],
                })
                token_plddts.append(float(atom_plddts[ai]) / 100.0)
            cursor += len(span_atoms)
    if cursor != n or len(token_rows) != n:
        raise ValueError("colabfold-cuda token axis is not a bijection to written structure")
    if any(not np.isfinite(v) or not 0.0 <= v <= 1.0 for v in token_plddts):
        raise ValueError("colabfold-cuda per-token pLDDT outside [0, 1]")
    axis = {
        "candidate_id": candidate_id,
        "document_id": document_id,
        "source_sha256": digest,
        "residues": token_rows,
    }
    return axis, token_plddts, unique_chains


def map_cf_boltz2_summary_scalars(summary: dict[str, Any], chain_map: list[dict[str, Any]]) -> dict[str, Any]:
    """Map untouched cf-af3 Boltz-2 summary JSON to Boltz scalar namespace.

    Unavailable PDE/iPDE/iPLDDT/ligand_iptm/protein_iptm/confidence_score remain
    explicitly None so consumers record state='unavailable', reason_code='not_reported'.
    """
    if not isinstance(summary, dict):
        raise ValueError("colabfold-cuda summary JSON must be an object")
    keys = set(summary)
    if not _CF_BOLTZ2_SUMMARY_REQUIRED.issubset(keys) or not keys.issubset(_CF_BOLTZ2_SUMMARY_ALLOWED):
        raise ValueError("colabfold-cuda summary JSON fields are not exact")
    ptm = summary["ptm"]
    mean_plddt = summary["mean_plddt"]
    if not _is_finite_number(ptm) or not 0 <= float(ptm) <= 1:
        raise ValueError("invalid colabfold-cuda ptm scalar")
    if not _is_finite_number(mean_plddt) or not 0 <= float(mean_plddt) <= 100:
        raise ValueError("invalid colabfold-cuda mean_plddt scalar")
    iptm = summary.get("iptm")
    if iptm is not None and (not _is_finite_number(iptm) or not 0 <= float(iptm) <= 1):
        raise ValueError("invalid colabfold-cuda iptm scalar")

    chain_ptm_raw = summary["chain_ptm"]
    chain_pair_raw = summary["chain_pair_iptm"]
    k = len(chain_map)
    if not isinstance(chain_ptm_raw, list) or len(chain_ptm_raw) != k:
        raise ValueError("colabfold-cuda chain_ptm length disagrees with chain map")
    if (
        not isinstance(chain_pair_raw, list)
        or len(chain_pair_raw) != k
        or any(not isinstance(row, list) or len(row) != k for row in chain_pair_raw)
    ):
        raise ValueError("colabfold-cuda chain_pair_iptm shape disagrees with chain map")

    chains_ptm: dict[str, float | None] = {}
    for i, chain in enumerate(chain_map):
        val = chain_ptm_raw[i]
        if val is not None and (not _is_finite_number(val) or not 0 <= float(val) <= 1):
            raise ValueError("invalid colabfold-cuda chain_ptm value")
        chains_ptm[str(chain["native_asym_id"])] = float(val) if val is not None else None

    pair_chains_iptm: dict[str, dict[str, float | None]] = {}
    for i, ci in enumerate(chain_map):
        row_map: dict[str, float | None] = {}
        for j, cj in enumerate(chain_map):
            val = chain_pair_raw[i][j]
            if val is not None and (not _is_finite_number(val) or not 0 <= float(val) <= 1):
                raise ValueError("invalid colabfold-cuda chain_pair_iptm value")
            row_map[str(cj["native_asym_id"])] = float(val) if val is not None else None
        pair_chains_iptm[str(ci["native_asym_id"])] = row_map

    mapped: dict[str, Any] = {
        "ptm": float(ptm),
        "complex_plddt": float(mean_plddt) / 100.0,
        "iptm": float(iptm) if iptm is not None else None,
        "chains_ptm": chains_ptm,
        "pair_chains_iptm": pair_chains_iptm,
    }
    for unavailable_key in COLABFOLD_CUDA_BOLTZ2_UNAVAILABLE_SCALARS:
        mapped[unavailable_key] = None
    return mapped


def cf_boltz2_token_plddt_fractions(
    *,
    source: bytes,
    is_cif: bool,
    confidences: dict[str, Any],
    candidate_id: str,
    document_id: str,
) -> list[float]:
    _, fractions, _ = _cf_boltz2_axis_and_token_plddts(
        source=source,
        is_cif=is_cif,
        confidences=confidences,
        candidate_id=candidate_id,
        document_id=document_id,
    )
    return fractions


def derive_cf_boltz2_native_identity(
    *,
    source: bytes,
    structure_name: str,
    confidences_bytes: bytes,
    summary_bytes: bytes,
    candidate_id: str,
    document_id: str,
    provider_revision: str | None = None,
) -> dict[str, Any]:
    """Derive strict colabfold_cuda_boltz2_v1 identity directly from untouched cf-af3 bytes."""
    for identity in (candidate_id, document_id):
        if not isinstance(identity, str) or not identity.strip():
            raise ValueError("empty producer identity")
    match = re.fullmatch(r"(.+)_model_(\d+)\.(pdb|cif|mmcif)", structure_name)
    if match is None or Path(structure_name).name != structure_name:
        raise ValueError("non-native colabfold-cuda Boltz-2 structure filename")
    is_cif = match.group(3) in ("cif", "mmcif")
    stem = Path(structure_name).stem

    if provider_revision is None:
        provider_revision = COLABFOLD_CUDA_BOLTZ2_REVISION
    if provider_revision != COLABFOLD_CUDA_BOLTZ2_REVISION:
        raise ValueError("unsupported colabfold-cuda Boltz-2 provider revision")

    confidences = json.loads(
        confidences_bytes,
        object_pairs_hook=_reject_duplicate_keys,
        parse_constant=_reject_json_constant,
    )
    summary = json.loads(
        summary_bytes,
        object_pairs_hook=_reject_duplicate_keys,
        parse_constant=_reject_json_constant,
    )
    axis, _, unique_chains = _cf_boltz2_axis_and_token_plddts(
        source=source,
        is_cif=is_cif,
        confidences=confidences,
        candidate_id=candidate_id,
        document_id=document_id,
    )
    n = len(axis["residues"])

    if "chain_ids" in summary:
        summary_chains = summary["chain_ids"]
        if summary_chains != confidences["token_chain_ids"] and summary_chains != unique_chains:
            raise ValueError("colabfold-cuda summary chain_ids disagree with token_chain_ids")

    chain_map = [
        dict(
            native_asym_id=i,
            source_chain_index=i,
            output_asym_id=i,
            chain_id=cid,
            native_entity_id=i,
            native_sym_id=0,
        )
        for i, cid in enumerate(unique_chains)
    ]
    # Validate all summary scalars and chain score shapes strictly.
    map_cf_boltz2_summary_scalars(summary, chain_map)

    confidences_name = f"{stem}_confidences.json"
    summary_name = f"{stem}_summary_confidences.json"
    confidences_sha = hashlib.sha256(confidences_bytes).hexdigest()
    summary_sha = hashlib.sha256(summary_bytes).hexdigest()

    pae_desc = dict(
        artifact_key=confidences_name,
        artifact_sha256=confidences_sha,
        format="confidence_json",
        matrix_key="pae",
        identity_evidence=dict(
            artifact_sha256=confidences_sha,
            matrix_key="pae",
            row_axis=axis,
            column_axis=axis,
        ),
    )
    plddt_desc = dict(
        artifact_key=confidences_name,
        artifact_sha256=confidences_sha,
        vector_key="atom_plddts",
        axis=axis,
        units="fraction",
        stored_units="percent",
        source_axis="colabfold_cuda_boltz2_tokens",
    )
    return dict(
        schema_name="boltz_native_identity",
        schema_version=1,
        dialect=COLABFOLD_CUDA_BOLTZ2_DIALECT,
        provider_revision=provider_revision,
        source_axis="colabfold_cuda_boltz2_tokens",
        native_token_count=n,
        structure_sha256=hashlib.sha256(source).hexdigest(),
        chain_index_map=chain_map,
        aligned_error=pae_desc,
        vectors=[plddt_desc],
        confidence=dict(
            artifact_key=summary_name,
            artifact_sha256=summary_sha,
            chain_key_namespace="native_asym_id",
        ),
        role_assignment=None,
    )


def verify_cf_boltz2_native_identity(claimed: Any, **snapshots) -> dict[str, Any]:
    if not isinstance(claimed, dict) or claimed.get("dialect") != COLABFOLD_CUDA_BOLTZ2_DIALECT:
        raise ValueError("invalid colabfold-cuda Boltz-2 native identity claim")
    expected = derive_cf_boltz2_native_identity(**snapshots, provider_revision=claimed.get("provider_revision"))
    try:
        matches = json.dumps(claimed, sort_keys=True, allow_nan=False) == json.dumps(expected, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        matches = False
    if not matches:
        raise ValueError("claimed colabfold-cuda Boltz-2 identity disagrees with independently derived evidence")
    return expected
