from __future__ import annotations

from dataclasses import dataclass
import json
import mmap
from pathlib import Path
import re
from typing import Any, Collection

import numpy as np

from paths import resolve_runtime_data_path

# Model tasks mount scripts without the API tree. Keep one pure identity owner
# and preserve these public/private aliases for existing numerical consumers.
import sys
_SCRIPTS_ROOT = Path(__file__).resolve().parents[3] / "scripts"
if str(_SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_ROOT))
from lib.structure_identity import (
    ResidueRecord, NUCLEIC_RESIDUES, _IDENTITY_FIELDS, _parse_pdb_atom_line,
    _strict_structure_records, residue_identity_axis,
)


STANDARD_RESIDUES = {
    "ALA", "ARG", "ASN", "ASP", "CYS",
    "GLN", "GLU", "GLY", "HIS", "ILE",
    "LEU", "LYS", "MET", "PHE", "PRO",
    "SER", "THR", "TRP", "TYR", "VAL",
    "DA", "DC", "DT", "DG", "A", "C", "U", "G",
}

BOLTZ_PAE_NPZ_FORMAT = "boltz_pae_npz"
PROTENIX_FULL_JSON_FORMAT = "protenix_full_json"
OPENDDE_FULL_JSON_FORMAT = "opendde_full_json"
CONFIDENCE_JSON_FORMAT = "confidence_json"
_TOKEN_PAIR_JSON_FORMATS = frozenset({PROTENIX_FULL_JSON_FORMAT, OPENDDE_FULL_JSON_FORMAT})




@dataclass(frozen=True)
class AlignedErrorArtifact:
    path: Path
    format: str
    matrix_key: str
    matrix: np.ndarray
    residues: list[ResidueRecord]
    row_positions: tuple[int, ...] | None = None
    column_positions: tuple[int, ...] | None = None
    identity_evidence: dict[str, Any] | None = None
    contract_revision: int | None = None


def _normalize_path(path_value: str | Path | None) -> Path | None:
    if not path_value:
        return None
    candidate = Path(path_value).expanduser()
    if candidate.is_absolute():
        return resolve_runtime_data_path(candidate)
    return candidate.resolve()




def _parse_cif_atom_line(line: str, field_map: dict[str, int]) -> dict[str, Any] | None:
    parts = line.split()
    # mmCIF commonly quotes nucleic-acid atom names such as "C1'".  Preserve
    # the apostrophe while removing only the surrounding CIF quote token.
    def token(name: str) -> str:
        return parts[field_map[name]].strip('"')

    residue_name = token("label_comp_id")
    residue_seq_num = parts[field_map["label_seq_id"]]
    if residue_seq_num == ".":
        return None
    chain_key = "auth_asym_id" if "auth_asym_id" in field_map else "label_asym_id"
    return {
        "atom_num": int(parts[field_map["id"]]),
        "atom_name": token("label_atom_id"),
        "residue_name": residue_name,
        "chain_id": token(chain_key),
        "residue_seq_num": int(residue_seq_num),
        "x": float(parts[field_map["Cartn_x"]]),
        "y": float(parts[field_map["Cartn_y"]]),
        "z": float(parts[field_map["Cartn_z"]]),
    }


def validate_contract_revision(revision: int | None) -> None:
    if revision is not None and (type(revision) is not int or revision != 1):
        raise ValueError("Unsupported core protein scientific contract revision")




def load_structure_residue_records(
    structure_path: str | Path, *, contract_revision: int | None = None,
    selected_model: int = 1, selected_altloc: str = "",
) -> tuple[list[ResidueRecord], np.ndarray]:
    validate_contract_revision(contract_revision)
    resolved = _normalize_path(structure_path)
    if contract_revision == 1 and resolved is not None:
        return _strict_structure_records(resolved.read_bytes(), resolved.suffix.lower() in (".cif", ".mmcif"), selected_model, selected_altloc)
    if resolved is None or not resolved.exists():
        raise FileNotFoundError(f"Structure file not found: {structure_path}")

    is_cif = resolved.suffix.lower() == ".cif"
    field_map: dict[str, int] = {}
    token_mask: list[int] = []
    residues: list[dict[str, Any]] = []
    cb_coords: dict[tuple[str, int, str], np.ndarray] = {}

    with resolved.open("r") as handle:
        for raw_line in handle:
            line = raw_line.rstrip("\n")
            if is_cif and line.startswith("_atom_site."):
                _atom_site, field_name = line.split(".", 1)
                field_map[field_name.strip()] = len(field_map)
                continue
            if not (line.startswith("ATOM") or line.startswith("HETATM")):
                continue

            atom = _parse_cif_atom_line(line, field_map) if is_cif else _parse_pdb_atom_line(line)
            if atom is None:
                token_mask.append(0)
                continue

            atom_name = str(atom["atom_name"]).strip()
            residue_name = str(atom["residue_name"]).strip()
            chain_id = str(atom["chain_id"]).strip()
            residue_number = int(atom["residue_seq_num"])
            coord = np.array([float(atom["x"]), float(atom["y"]), float(atom["z"])], dtype=float)
            # Unmarked results retain the historical insertion-collapsing lookup.
            residue_key = (chain_id, residue_number, residue_name)

            if atom_name in {"CA", "C1'", "C1"}:
                token_mask.append(1)
                residues.append(
                    {
                        "chain_id": chain_id,
                        "residue_name": residue_name,
                        "residue_number": residue_number,
                        "ca_coord": coord,
                        "key": residue_key,
                        "insertion_code": atom.get("insertion_code", ""),
                    }
                )
            elif residue_name not in STANDARD_RESIDUES:
                token_mask.append(0)

            is_cb_like = atom_name in {"CB", "C3'", "C3"}
            is_gly_fallback = residue_name == "GLY" and atom_name == "CA"
            is_nuc_fallback = residue_name in NUCLEIC_RESIDUES and atom_name in {"C1'", "C1"}
            if is_cb_like or is_gly_fallback or is_nuc_fallback:
                cb_coords[residue_key] = coord

    residue_records: list[ResidueRecord] = []
    for idx, residue in enumerate(residues):
        chain_type = "nucleic_acid" if residue["residue_name"] in NUCLEIC_RESIDUES else "protein"
        ca_coord = residue["ca_coord"]
        cb_coord = cb_coords.get(residue["key"], ca_coord)
        residue_records.append(
            ResidueRecord(
                index=idx,
                chain_id=str(residue["chain_id"]),
                residue_name=str(residue["residue_name"]),
                residue_number=int(residue["residue_number"]),
                ca_coord=np.asarray(ca_coord, dtype=float),
                cb_coord=np.asarray(cb_coord, dtype=float),
                chain_type=chain_type,
            )
        )

    return residue_records, np.asarray(token_mask, dtype=bool)


def _validate_square_matrix(matrix: np.ndarray, path: Path) -> np.ndarray:
    if matrix.ndim != 2 or matrix.shape[0] != matrix.shape[1]:
        raise ValueError(f"Aligned-error matrix at {path} is not square")
    return matrix.astype(float)


def _reduce_masked_matrix(matrix: np.ndarray, keep_mask: np.ndarray, residue_count: int, path: Path) -> np.ndarray:
    keep_mask = np.asarray(keep_mask, dtype=bool)
    if keep_mask.ndim != 1:
        raise ValueError(f"Aligned-error mask at {path} must be one-dimensional")
    if matrix.shape[0] != keep_mask.size:
        raise ValueError(
            f"Aligned-error matrix size mismatch for {path}: matrix={matrix.shape[0]} mask={keep_mask.size}"
        )
    reduced = matrix[np.ix_(keep_mask, keep_mask)]
    if reduced.shape[0] != residue_count:
        raise ValueError(
            f"Aligned-error reduced matrix mismatch for {path}: reduced={reduced.shape[0]} residues={residue_count}"
        )
    return reduced


def _reduce_atom_token_matrix(matrix: np.ndarray, token_mask: np.ndarray, residue_count: int, path: Path) -> np.ndarray:
    if matrix.shape[0] == residue_count:
        return matrix
    if token_mask.size and matrix.shape[0] == token_mask.size:
        return _reduce_masked_matrix(matrix, token_mask, residue_count, path)
    raise ValueError(
        f"Aligned-error matrix size mismatch for {path}: "
        f"matrix={matrix.shape[0]} residues={residue_count} atom_tokens={token_mask.size}"
    )


def _reduce_protenix_matrix(
    matrix: np.ndarray,
    payload: dict[str, Any],
    token_mask: np.ndarray,
    residue_count: int,
    path: Path,
) -> np.ndarray:
    if matrix.shape[0] == residue_count:
        return matrix

    token_has_frame = payload.get("token_has_frame")
    if isinstance(token_has_frame, list) and len(token_has_frame) == matrix.shape[0]:
        try:
            keep_mask = np.asarray(token_has_frame, dtype=bool)
            if int(keep_mask.sum()) == residue_count:
                return _reduce_masked_matrix(matrix, keep_mask, residue_count, path)
        except Exception:
            pass

    return _reduce_atom_token_matrix(matrix, token_mask, residue_count, path)






def _validate_residue_axis(axis, residues, candidate_id, document_id, size):
    expected = residue_identity_axis(residues, candidate_id=candidate_id, document_id=document_id)
    if not isinstance(axis, dict) or any(axis.get(k) != expected[k] for k in ("candidate_id", "document_id", "source_sha256")):
        raise ValueError("Foreign or missing axis identity binding")
    rows = axis.get("residues")
    if not isinstance(rows, list) or len(rows) != size or size != len(residues):
        raise ValueError("Unavailable axis: dimensions/downsample require complete native identity")
    positions = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Malformed axis identity")
        position = row.get("index")
        if type(position) is not int or not 0 <= position < len(residues) or row != expected["residues"][position]:
            raise ValueError("Foreign residue axis identity")
        positions.append(position)
    if len(set(positions)) != size:
        raise ValueError("Duplicate residue axis identity")
    return tuple(positions)


def validate_numeric_chain_projection(residues: list[ResidueRecord]) -> None:
    """Reject loss of canonical instances through the auth-chain metric API.

    This is a numerical boundary only: parsing and identity axes retain every
    valid instance, including mmCIF label chains sharing an author chain.
    """
    instances: dict[str, tuple] = {}
    for residue in residues:
        identity = (residue.selected_model, residue.label_asym_id,
                    residue.source_entity_id, residue.entity_instance_id)
        if residue.chain_id in instances and instances[residue.chain_id] != identity:
            raise ValueError(f"Ambiguous auth-chain projection: {residue.chain_id}")
        instances[residue.chain_id] = identity


_JSON_WS_RE = re.compile(rb"[ \t\r\n]*")
_JSON_STRING_RE = re.compile(rb'"(?:\\.|[^"\\])*"')
_JSON_DELIM_RE = re.compile(rb'["\[\]{}]')
_JSON_PRIMITIVE_RE = re.compile(rb"[^,\}\]\s]+")
_JSON_NON_NUM_ROW_RE = re.compile(rb"[^0-9.\-+eE, \t\r\n]")
_JSON_STRICT_NUM_RE = re.compile(rb"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$")
_JSON_BAD_DOT_RE = re.compile(rb"(?<![0-9])\.|\.(?![0-9])")
_JSON_BAD_ZERO_RE = re.compile(rb"(?<![0-9.eE+\-])0[0-9]|(?<![eE])-0[0-9]")
_JSON_BAD_PLUS_RE = re.compile(rb"(?:^|[^eE])\+")


def _strict_json_loads(raw: bytes | bytearray | memoryview | str) -> Any:
    def _pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate native JSON key")
            result[key] = value
        return result

    def _constant(_value: str) -> Any:
        raise ValueError("nonfinite native JSON")

    return json.loads(raw, object_pairs_hook=_pairs, parse_constant=_constant)


def _skip_json_container(buf: bytes | bytearray | mmap.mmap, start: int) -> int:
    depth = 0
    pos = start
    while True:
        match = _JSON_DELIM_RE.search(buf, pos)
        if match is None:
            raise ValueError("Unterminated JSON container")
        idx = match.start()
        ch = buf[idx]
        if ch == 34:  # '"'
            str_match = _JSON_STRING_RE.match(buf, idx)
            if str_match is None:
                raise ValueError("Unterminated JSON string")
            pos = str_match.end()
            continue
        if ch in (91, 123):  # '[' or '{'
            depth += 1
        else:  # ']' or '}'
            depth -= 1
            if depth == 0:
                return idx + 1
        pos = idx + 1


def _scan_json_object_spans(
    buf: bytes | bytearray | mmap.mmap,
    *,
    strict_json: bool = False,
) -> dict[str, tuple[int, int]]:
    length = len(buf)
    pos = _JSON_WS_RE.match(buf, 0).end()
    if pos >= length or buf[pos : pos + 1] != b"{":
        raise ValueError("Aligned-error JSON artifact must be a JSON object")
    pos += 1
    spans: dict[str, tuple[int, int]] = {}
    first = True
    while True:
        pos = _JSON_WS_RE.match(buf, pos).end()
        if pos >= length:
            raise ValueError("Unterminated JSON object")
        if buf[pos : pos + 1] == b"}":
            pos += 1
            break
        if not first:
            if buf[pos : pos + 1] != b",":
                raise ValueError("Expected comma in JSON object")
            pos = _JSON_WS_RE.match(buf, pos + 1).end()
        first = False
        key_match = _JSON_STRING_RE.match(buf, pos)
        if key_match is None:
            raise ValueError("Expected JSON string key")
        key = json.loads(key_match.group(0))
        if strict_json and key in spans:
            raise ValueError("duplicate native JSON key")
        pos = _JSON_WS_RE.match(buf, key_match.end()).end()
        if pos >= length or buf[pos : pos + 1] != b":":
            raise ValueError("Expected colon after JSON object key")
        pos = _JSON_WS_RE.match(buf, pos + 1).end()
        if pos >= length:
            raise ValueError("Missing JSON value")
        ch = buf[pos : pos + 1]
        val_start = pos
        if ch in (b"[", b"{"):
            val_end = _skip_json_container(buf, pos)
        elif ch == b'"':
            str_match = _JSON_STRING_RE.match(buf, pos)
            if str_match is None:
                raise ValueError("Unterminated JSON string value")
            val_end = str_match.end()
        else:
            prim_match = _JSON_PRIMITIVE_RE.match(buf, pos)
            if prim_match is None:
                raise ValueError("Invalid JSON primitive value")
            val_end = prim_match.end()
        spans[key] = (val_start, val_end)
        pos = val_end
    pos = _JSON_WS_RE.match(buf, pos).end()
    if pos != length:
        raise ValueError("Trailing data after JSON object")
    return spans


def parse_json_numeric_matrix_2d(
    buf: bytes | bytearray | mmap.mmap,
    start: int,
    end: int,
) -> np.ndarray:
    """Parse a JSON 2D numeric array directly into float64 NumPy without Python float churn."""
    pos = _JSON_WS_RE.match(buf, start, end).end()
    if pos >= end or buf[pos : pos + 1] != b"[":
        raise ValueError("Aligned-error matrix requires native numeric measurements")
    pos += 1
    matrix: np.ndarray | None = None
    extra_rows: list[np.ndarray] | None = None
    row_idx = 0
    ncols: int | None = None
    first = True
    while True:
        pos = _JSON_WS_RE.match(buf, pos, end).end()
        if pos >= end:
            raise ValueError("Aligned-error matrix requires native numeric measurements")
        if buf[pos : pos + 1] == b"]":
            pos += 1
            break
        if not first:
            if buf[pos : pos + 1] != b",":
                raise ValueError("Aligned-error matrix requires native numeric measurements")
            pos = _JSON_WS_RE.match(buf, pos + 1, end).end()
        first = False
        if pos >= end or buf[pos : pos + 1] != b"[":
            raise ValueError("Aligned-error matrix requires native numeric measurements")
        row_start = pos + 1
        row_end = buf.find(b"]", row_start, end)
        if row_end < 0:
            raise ValueError("Aligned-error matrix requires native numeric measurements")
        row_bytes = buf[row_start:row_end]
        if _JSON_NON_NUM_ROW_RE.search(row_bytes) is not None:
            raise ValueError("Aligned-error matrix requires native numeric measurements")
        stripped = row_bytes.strip()
        if not stripped:
            arr = np.empty(0, dtype=np.float64)
        else:
            if stripped[:1] == b"," or stripped[-1:] == b",":
                raise ValueError("Aligned-error matrix requires native numeric measurements")
            if b"+" in stripped and _JSON_BAD_PLUS_RE.search(stripped) is not None:
                raise ValueError("Aligned-error matrix requires native numeric measurements")
            if _JSON_BAD_DOT_RE.search(stripped) is not None or _JSON_BAD_ZERO_RE.search(stripped) is not None:
                raise ValueError("Aligned-error matrix requires native numeric measurements")
            last_tok = stripped.rsplit(b",", 1)[-1].strip()
            if _JSON_STRICT_NUM_RE.match(last_tok) is None:
                raise ValueError("Aligned-error matrix requires native numeric measurements")
            expected = stripped.count(b",") + 1
            arr = np.fromstring(stripped.decode("ascii"), dtype=np.float64, sep=",")
            if arr.size != expected:
                raise ValueError("Aligned-error matrix requires native numeric measurements")
        if ncols is None:
            ncols = int(arr.size)
            if ncols > 0:
                matrix = np.empty((ncols, ncols), dtype=np.float64)
            else:
                extra_rows = []
        elif int(arr.size) != ncols:
            raise ValueError("Aligned-error matrix requires native numeric measurements")
        if extra_rows is not None:
            extra_rows.append(arr)
        elif matrix is not None and row_idx < matrix.shape[0]:
            matrix[row_idx] = arr
        else:
            assert matrix is not None
            extra_rows = [matrix[i] for i in range(row_idx)]
            extra_rows.append(arr)
            matrix = None
        row_idx += 1
        pos = row_end + 1
    pos = _JSON_WS_RE.match(buf, pos, end).end()
    if pos != end:
        raise ValueError("Aligned-error matrix requires native numeric measurements")
    if row_idx == 0:
        return np.empty((0, 0), dtype=np.float64)
    if extra_rows is not None:
        return np.vstack(extra_rows) if ncols else np.empty((row_idx, 0), dtype=np.float64)
    assert matrix is not None
    return matrix if row_idx == matrix.shape[0] else matrix[:row_idx].copy()


def _extract_confidence_fields_from_buffer(
    buf: bytes | bytearray | mmap.mmap,
    *,
    wanted_keys: Collection[str],
    matrix_keys: Collection[str],
    strict_json: bool,
) -> tuple[dict[str, Any], set[str]]:
    spans = _scan_json_object_spans(buf, strict_json=strict_json)
    wanted_set = set(wanted_keys)
    matrix_set = set(matrix_keys)
    decoder = _strict_json_loads if strict_json else json.loads
    result: dict[str, Any] = {}
    for key, (val_start, val_end) in spans.items():
        if key in matrix_set:
            result[key] = parse_json_numeric_matrix_2d(buf, val_start, val_end)
        elif key in wanted_set:
            result[key] = decoder(buf[val_start:val_end])
    return result, set(spans.keys())


def load_confidence_json_fields(
    source: str | Path | bytes | bytearray | memoryview,
    *,
    wanted_keys: Collection[str] = (),
    matrix_keys: Collection[str] = (),
    strict_json: bool = False,
    return_present_keys: bool = False,
) -> dict[str, Any] | tuple[dict[str, Any], set[str]]:
    """Selectively parse confidence JSON fields, skipping unused large matrices such as contact_probs."""
    if isinstance(source, Path):
        if source.stat().st_size == 0:
            raise ValueError(f"Empty aligned-error JSON artifact: {source}")
        with source.open("rb") as handle:
            with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                payload, present = _extract_confidence_fields_from_buffer(
                    mm,
                    wanted_keys=wanted_keys,
                    matrix_keys=matrix_keys,
                    strict_json=strict_json,
                )
    else:
        if isinstance(source, str):
            buf: bytes | bytearray = source.encode("utf-8")
        elif isinstance(source, memoryview):
            buf = source.tobytes()
        else:
            buf = source
        payload, present = _extract_confidence_fields_from_buffer(
            buf,
            wanted_keys=wanted_keys,
            matrix_keys=matrix_keys,
            strict_json=strict_json,
        )
    if return_present_keys:
        return payload, present
    return payload


def load_native_confidence_payload(
    raw: bytes | bytearray | memoryview,
    *,
    dialect: str | None = None,
    colabfold_dialect: str = "colabfold_cuda_af3_v1",
) -> tuple[dict[str, Any], bool]:
    """Load only needed fields from native Protenix/OpenDDE/AF3 confidence JSON with strict validation."""
    buf = raw.tobytes() if isinstance(raw, memoryview) else raw
    spans = _scan_json_object_spans(buf, strict_json=True)
    if dialect == colabfold_dialect:
        is_cf = True
    elif dialect is None and "atom_plddts" in spans and "pae" in spans and "atom_plddt" not in spans:
        is_cf = True
    elif dialect is not None:
        raise ValueError(f"unsupported native producer dialect: {dialect!r}")
    else:
        is_cf = False

    if is_cf:
        wanted = ("atom_plddts", "atom_chain_ids", "token_chain_ids", "token_res_ids")
        matrix_key = "pae"
    else:
        wanted = ("atom_plddt", "atom_to_token_idx", "token_asym_id")
        matrix_key = "token_pair_pae"

    payload: dict[str, Any] = {}
    for key in wanted:
        if key in spans:
            val_start, val_end = spans[key]
            payload[key] = _strict_json_loads(buf[val_start:val_end])
    if matrix_key in spans:
        val_start, val_end = spans[matrix_key]
        payload[matrix_key] = parse_json_numeric_matrix_2d(buf, val_start, val_end)
    return payload, is_cf


def _load_strict_aligned_error(
    artifact_path, aligned_error_format, structure_path, matrix_key,
    candidate_id, document_id, identity_evidence, selected_model, selected_altloc,
):
    import hashlib
    from io import BytesIO

    if not isinstance(identity_evidence, dict) or set(identity_evidence) != {
        "artifact_sha256", "matrix_key", "row_axis", "column_axis",
    }:
        raise ValueError("Invalid producer identity evidence keys")
    key = matrix_key if matrix_key is not None else (
        "token_pair_pae" if aligned_error_format in _TOKEN_PAIR_JSON_FORMATS else "pae"
    )
    if not isinstance(key, str) or not key or identity_evidence["matrix_key"] != key:
        raise ValueError("Foreign aligned-error matrix_key identity")
    source = artifact_path.read_bytes()
    if identity_evidence.get("artifact_sha256") != hashlib.sha256(source).hexdigest():
        raise ValueError("Foreign aligned-error artifact identity")
    residues, _ = load_structure_residue_records(
        structure_path, contract_revision=1, selected_model=selected_model, selected_altloc=selected_altloc,
    )
    if aligned_error_format == BOLTZ_PAE_NPZ_FORMAT:
        with np.load(BytesIO(source), allow_pickle=False) as payload:
            if key not in payload:
                raise ValueError(f"Aligned-error artifact is missing matrix_key {key}")
            matrix = np.asarray(payload[key])
    elif aligned_error_format in (CONFIDENCE_JSON_FORMAT, PROTENIX_FULL_JSON_FORMAT, OPENDDE_FULL_JSON_FORMAT):
        payload = load_confidence_json_fields(source, matrix_keys=(key,), strict_json=False)
        if key not in payload:
            raise ValueError(f"Aligned-error artifact is missing matrix_key {key}")
        matrix = payload[key]
    else:
        raise ValueError("Unsupported aligned-error artifact format")
    if matrix.dtype.kind not in "iuf":
        raise ValueError("Aligned-error matrix requires native numeric measurements")
    matrix = _validate_square_matrix(matrix, artifact_path)
    row_positions = _validate_residue_axis(identity_evidence.get("row_axis"), residues, candidate_id, document_id, matrix.shape[0])
    column_positions = _validate_residue_axis(identity_evidence.get("column_axis"), residues, candidate_id, document_id, matrix.shape[1])
    validate_numeric_chain_projection(residues)
    return AlignedErrorArtifact(artifact_path, aligned_error_format, key, matrix, residues,
                                row_positions, column_positions, identity_evidence, contract_revision=1)


def load_aligned_error_artifact(
    *,
    aligned_error_path: str | Path,
    aligned_error_format: str,
    structure_path: str | Path,
    matrix_key: str | None = None,
    contract_revision: int | None = None,
    candidate_id: str | None = None,
    document_id: str | None = None,
    identity_evidence: dict[str, Any] | None = None,
    selected_model: int = 1,
    selected_altloc: str = "",
) -> AlignedErrorArtifact:
    validate_contract_revision(contract_revision)
    artifact_path = _normalize_path(aligned_error_path)
    if artifact_path is None or not artifact_path.exists():
        raise FileNotFoundError(f"Aligned-error artifact not found: {aligned_error_path}")

    if contract_revision == 1:
        return _load_strict_aligned_error(
            artifact_path, aligned_error_format, structure_path, matrix_key,
            candidate_id, document_id, identity_evidence, selected_model, selected_altloc,
        )

    residues, token_mask = load_structure_residue_records(structure_path)
    if not residues:
        raise ValueError(f"No polymer residue records parsed from structure: {structure_path}")

    if aligned_error_format == BOLTZ_PAE_NPZ_FORMAT:
        key = matrix_key or "pae"
        with np.load(artifact_path) as payload:
            if key not in payload:
                raise ValueError(f"Boltz aligned-error artifact {artifact_path} is missing key {key}")
            matrix = np.asarray(payload[key], dtype=float)
        matrix = _validate_square_matrix(matrix, artifact_path)
        matrix = _reduce_atom_token_matrix(matrix, token_mask, len(residues), artifact_path)
    elif aligned_error_format in {PROTENIX_FULL_JSON_FORMAT, OPENDDE_FULL_JSON_FORMAT, CONFIDENCE_JSON_FORMAT}:
        key = matrix_key or ("token_pair_pae" if aligned_error_format in _TOKEN_PAIR_JSON_FORMATS else "pae")
        wanted_keys = ("token_has_frame",) if aligned_error_format in _TOKEN_PAIR_JSON_FORMATS else ()
        payload = load_confidence_json_fields(
            artifact_path,
            wanted_keys=wanted_keys,
            matrix_keys=(key,),
            strict_json=False,
        )
        if key not in payload:
            raise ValueError(f"Aligned-error JSON artifact {artifact_path} is missing key {key}")
        matrix = payload[key]
        matrix = _validate_square_matrix(matrix, artifact_path)
        if aligned_error_format in _TOKEN_PAIR_JSON_FORMATS:
            matrix = _reduce_protenix_matrix(matrix, payload, token_mask, len(residues), artifact_path)
        elif matrix.shape[0] != len(residues):
            if token_mask.size and matrix.shape[0] == token_mask.size:
                matrix = _reduce_atom_token_matrix(matrix, token_mask, len(residues), artifact_path)
            else:
                raise ValueError(
                    f"Aligned-error matrix size mismatch for {artifact_path}: "
                    f"matrix={matrix.shape[0]} residues={len(residues)}"
                )
    else:
        raise ValueError(f"Unsupported aligned-error artifact format: {aligned_error_format}")

    return AlignedErrorArtifact(
        path=artifact_path,
        format=aligned_error_format,
        matrix_key=key,
        matrix=matrix,
        residues=residues,
    )


def fingerprint_aligned_error_artifact(
    *,
    aligned_error_path: str | Path,
    aligned_error_format: str,
    matrix_key: str | None = None,
) -> dict[str, Any]:
    artifact_path = _normalize_path(aligned_error_path)
    if artifact_path is None or not artifact_path.exists():
        raise FileNotFoundError(f"Aligned-error artifact not found: {aligned_error_path}")
    stat = artifact_path.stat()
    return {
        "path": str(artifact_path),
        "format": aligned_error_format,
        "matrix_key": matrix_key or None,
        "size": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
    }


def detect_aligned_error_artifact(
    *,
    structure_path: str | Path,
    summary_json_path: str | Path | None = None,
) -> tuple[Path, str, str] | None:
    structure = _normalize_path(structure_path)
    summary = _normalize_path(summary_json_path)
    if structure is None:
        return None

    parents = [structure.parent]
    if summary is not None and summary.parent not in parents:
        parents.insert(0, summary.parent)
    aligned_error_parents = [parent / "aligned_error" for parent in parents]

    structure_stem = structure.stem
    summary_stem = summary.stem if summary is not None else ""
    stems = [
        structure_stem,
        summary_stem,
        summary_stem[: -len("_summary_confidences")] if summary_stem.endswith("_summary_confidences") else "",
        summary_stem.replace("_boltzpred", ""),
        structure_stem.replace("_boltzpred", ""),
        summary_stem.replace("confidence_", ""),
        structure_stem.replace("confidence_", ""),
    ]
    seen: set[str] = set()
    clean_stems: list[str] = []
    for stem in stems:
        stem = str(stem or "").strip()
        if not stem or stem in seen:
            continue
        seen.add(stem)
        clean_stems.append(stem)

    for parent in parents:
        for stem in clean_stems:
            for candidate in (
                parent / f"{stem}.pae.npz",
                parent / f"pae_{stem}.npz",
                parent / f"{stem}_pae.npz",
                parent / f"pae_{stem}_model_0.npz",
            ):
                if candidate.exists():
                    return candidate, BOLTZ_PAE_NPZ_FORMAT, "pae"

    if summary is not None and summary.exists():
        try:
            payload = json.loads(summary.read_text())
        except Exception:
            payload = None

        if isinstance(payload, dict):
            raw_artifact_ref = str(payload.get("aligned_error_artifact") or "").strip()
            if raw_artifact_ref:
                raw_candidate = Path(raw_artifact_ref)
                candidate_paths = []
                if raw_candidate.is_absolute():
                    candidate_paths.append(raw_candidate)
                else:
                    candidate_paths.append(summary.parent / raw_candidate)
                    if (
                        summary.parent.name == "validated_designs"
                        and ".." not in raw_candidate.parts
                        and raw_candidate.parts[:1] == ("aligned_error",)
                    ):
                        candidate_paths.append(summary.parent.parent / raw_candidate)
                for raw_path in candidate_paths:
                    candidate = raw_path.expanduser().resolve()
                    if candidate.exists():
                        artifact_format = str(payload.get("aligned_error_format") or "").strip() or PROTENIX_FULL_JSON_FORMAT
                        matrix_key = str(
                            payload.get("aligned_error_key")
                            or payload.get("aligned_error_matrix_key")
                            or ""
                        ).strip()
                        if not matrix_key:
                            matrix_key = "pae" if artifact_format == CONFIDENCE_JSON_FORMAT else "token_pair_pae"
                        return candidate, artifact_format, matrix_key

        protenix_candidates = []
        if "_summary_confidence_sample_" in summary.name:
            protenix_candidates.append(summary.with_name(summary.name.replace("_summary_confidence_sample_", "_full_data_sample_")))
        for stem in clean_stems:
            for parent in [summary.parent, *aligned_error_parents]:
                protenix_candidates.extend(
                    [
                        parent / f"{stem}_full_data.json",
                        parent / f"{stem}_full_data_sample_0.json",
                        parent / f"full_data_{stem}.json",
                    ]
                )
        seen_candidates: set[str] = set()
        for candidate in protenix_candidates:
            candidate_str = str(candidate)
            if candidate_str in seen_candidates:
                continue
            seen_candidates.add(candidate_str)
            if candidate.exists():
                detected_format = PROTENIX_FULL_JSON_FORMAT
                if isinstance(payload, dict):
                    declared_fmt = str(payload.get("aligned_error_format") or "").strip()
                    validator_tok = str(payload.get("validator") or "").strip().lower()
                    if declared_fmt == OPENDDE_FULL_JSON_FORMAT or validator_tok in {"opendde", "opendde_v2", "opendde_v2_co"}:
                        detected_format = OPENDDE_FULL_JSON_FORMAT
                return candidate, detected_format, "token_pair_pae"

        cf_candidates = []
        if summary.name.endswith("_summary_confidences.json"):
            conf_name = summary.name[: -len("_summary_confidences.json")] + "_confidences.json"
            for parent in [summary.parent, *aligned_error_parents]:
                cf_candidates.append(parent / conf_name)
        for stem in clean_stems:
            for parent in [summary.parent, *aligned_error_parents]:
                cf_candidates.append(parent / f"{stem}_confidences.json")
        seen_cf: set[str] = set()
        for candidate in cf_candidates:
            candidate_str = str(candidate)
            if candidate_str in seen_cf:
                continue
            seen_cf.add(candidate_str)
            if candidate.exists() and candidate != summary:
                return candidate, CONFIDENCE_JSON_FORMAT, "pae"

        if isinstance(payload, dict) and "pae" in payload:
            return summary, CONFIDENCE_JSON_FORMAT, "pae"

    for parent in [*parents, *aligned_error_parents]:
        for stem in clean_stems:
            candidate = parent / f"{stem}_confidences.json"
            if candidate.exists():
                return candidate, CONFIDENCE_JSON_FORMAT, "pae"

    return None
