"""Lossless BioEmu2 complex translation, one-copy preflight, and canonical finalization."""

from __future__ import annotations

from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
import mimetypes
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
from typing import Any, Mapping, Sequence

from .bioemu2_contract import (
    BIOEMU2_BACKEND,
    BIOEMU2_NONFINITE_OMISSION_PREFIX,
    bioemu2_protein_msa_enabled,
    bioemu2_target_storage_slug,
    BIOEMU2_CHECKPOINT_BYTES,
    BIOEMU2_CHECKPOINT_RELPATH,
    BIOEMU2_CHECKPOINT_SHA256,
    BIOEMU2_CONFIG_BYTES,
    BIOEMU2_CONFIG_RELPATH,
    BIOEMU2_CONFIG_SHA256,
    BIOEMU2_MODEL_ID,
    BIOEMU2_PAIRWISE_RMSD_FILENAME,
    BIOEMU2_PHYSICALITY_MODES,
    BIOEMU2_PHYSICALITY_STATUSES,
    BIOEMU2_PROPAGATION_MODES,
    BIOEMU2_ROLLOUT_RMSD_FILENAME,
    BioEmu2ContractError,
    build_bioemu2_coordinates,
    is_bioemu2_propagation_settings,
    normalize_bioemu2_contacts,
    normalize_candidate_physicality,
    normalize_cm_bioemu2_settings,
)

try:
    from jsonschema import Draft202012Validator, FormatChecker, ValidationError as _JsonSchemaValidationError
    _HAS_JSONSCHEMA = True
except ImportError:
    Draft202012Validator = None  # type: ignore[assignment]
    FormatChecker = None  # type: ignore[assignment]
    _JsonSchemaValidationError = ValueError  # type: ignore[assignment,misc]
    _HAS_JSONSCHEMA = False

try:
    from . import contracts as _cm_contracts
except ImportError:
    _cm_contracts = None  # type: ignore[assignment]


class BioEmu2MappingError(ValueError):
    """BioEmu2 complex translation, preflight, or canonical finalization failed closed."""


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
COLABFOLD_CUDA_UPSTREAM_COMMIT = "b3b5187eb624132aa8ab1593cad1dd4793c9d7d9"
COLABFOLD_CUDA_CPP_COMMIT = "f7a6a02f043b9c9359488ee9d84ba2dfc53c2b23"
COLABFOLD_CUDA_PATCH_SET_SHA256 = "de8c049560d5ced46c561585ad74e463b82a5e4d53a0e14e35348869c15b04ac"
COLABFOLD_CUDA_BIOEMU2_BLOB_RELPATH = "af3am-bioemu2/bioemu2.int8.bin.zst"


def is_colabfold_cuda_runtime(runtime: Mapping[str, Any]) -> bool:
    return str(runtime.get("runtime_backend") or "").strip().lower() == "colabfold_cuda"


def validate_colabfold_cuda_build_provenance(prov: Any) -> None:
    """Verify /opt/colabfold-cuda/BUILD_PROVENANCE.json matches untouched upstream commit."""
    if not isinstance(prov, Mapping):
        raise BioEmu2MappingError("colabfold_cuda build_provenance must be an object")
    if prov.get("schema") != "bms.colabfold_cuda.build_provenance.v1":
        raise BioEmu2MappingError(f"unexpected colabfold_cuda provenance schema: {prov.get('schema')!r}")
    if str(prov.get("upstream_commit") or "").lower() != COLABFOLD_CUDA_UPSTREAM_COMMIT:
        raise BioEmu2MappingError("colabfold_cuda BUILD_PROVENANCE upstream_commit mismatch")
    mod = prov.get("upstream_modified")
    if mod is True:
        if str(prov.get("bms_patch_set_sha256") or "").lower() != COLABFOLD_CUDA_PATCH_SET_SHA256:
            raise BioEmu2MappingError("colabfold_cuda BUILD_PROVENANCE requires upstream_modified=False or pinned bms_patch_set_sha256")
    elif mod is not False:
        raise BioEmu2MappingError("colabfold_cuda BUILD_PROVENANCE requires upstream_modified=False or pinned bms_patch_set_sha256")
    binaries = prov.get("binary_sha256")
    if not isinstance(binaries, Mapping):
        raise BioEmu2MappingError("colabfold_cuda BUILD_PROVENANCE missing binary_sha256 map")
    for req_bin in ("cf-bioemu2", "featurise"):
        digest = binaries.get(req_bin)
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
            raise BioEmu2MappingError(f"colabfold_cuda BUILD_PROVENANCE missing valid digest for {req_bin}")
_SCHEMA_ROOT = Path(__file__).resolve().parents[4] / "schemas" / "conformational_mapping"
_BIOEMU2_SCHEMA_FILES = {
    "cm_bioemu2_execution_snapshot_v1": "cm_bioemu2_execution_snapshot_v1.schema.json",
    "cm_bioemu2_runtime_attestation_v1": "cm_bioemu2_runtime_attestation_v1.schema.json",
}
_ONE_TO_THREE = {
    "A": "ALA", "C": "CYS", "D": "ASP", "E": "GLU", "F": "PHE",
    "G": "GLY", "H": "HIS", "I": "ILE", "K": "LYS", "L": "LEU",
    "M": "MET", "N": "ASN", "P": "PRO", "Q": "GLN", "R": "ARG",
    "S": "SER", "T": "THR", "V": "VAL", "W": "TRP", "Y": "TYR",
    "X": "UNK",
}
_SEQUENCE_ALPHABETS = {
    "protein": set("ACDEFGHIKLMNPQRSTVWYX"),
    "dna": set("ACGTN"),
    "rna": set("ACGUN"),
}
_ALLOWED_ENTITY_TYPES = {"protein", "dna", "rna", "ligand_ccd", "ligand_smiles", "ion"}
_BIOEMU2_CONTACT_MIN_DISTANCE = 4.0
_BIOEMU2_CONTACT_MAX_DISTANCE = 20.0
_BIOEMU2_REQUIRED_GLOBAL_ROLES = {
    "runtime_config",
    "feature_policy",
    "composition_audit",
    "coordinate_ledger",
    "coordinate_context",
    "msa_record",
    "runtime_attestation",
    "execution_snapshot_receipt",
}
_BIOEMU2_ALLOWED_GLOBAL_ROLES = _BIOEMU2_REQUIRED_GLOBAL_ROLES | {
    "runtime_input",
    "native_state",
    "optional_analytics",
    "runtime_image_receipt",
    "log",
    "preprocess",
    "preprocessing_record",
    "template_record",
}


def _check_canonical_value(value: Any, path: str = "$") -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise BioEmu2MappingError(f"non-finite number at {path}")
        return
    if isinstance(value, list):
        for idx, item in enumerate(value):
            _check_canonical_value(item, f"{path}[{idx}]")
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise BioEmu2MappingError(f"non-string object key at {path}")
            _check_canonical_value(item, f"{path}.{key}")
        return
    raise BioEmu2MappingError(f"unsupported canonical JSON value at {path}: {type(value).__name__}")


def canonical_json_bytes(value: Any) -> bytes:
    if _cm_contracts is not None:
        return _cm_contracts.canonical_json_bytes(value)
    _check_canonical_value(value)
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _target_slug(target_id: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", target_id.lower()).strip("-")
    if not slug:
        raise BioEmu2MappingError("target identity cannot produce an empty slug")
    return slug


_EQUILIBRIUM_COORD_KEYS = {"backend", "target_id", "ordered_seed", "sample_index"}
_PROPAGATION_COORD_KEYS = _EQUILIBRIUM_COORD_KEYS | {
    "sampling_kind",
    "propagation_mode",
    "x0_index",
    "x0_source_sha256",
    "x0_candidate_id",
    "lag_time_ns",
    "step_index",
    "time_ns",
}


def _public_propagation_summary(propagation: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "propagation_mode": str(propagation["propagation_mode"]),
        "lag_time_ns": float(propagation["lag_time_ns"]),
        "rollout_steps": int(propagation["rollout_steps"]),
        "x0_sources": [
            {
                "x0_index": int(x0["x0_index"]),
                "source_id": str(x0["source_id"]),
                "content_sha256": str(x0["content_sha256"]),
                "x0_candidate_id": x0.get("x0_candidate_id"),
                "x0_source_request_id": x0.get("x0_source_request_id"),
                "label": x0.get("label"),
            }
            for x0 in propagation["x0_sources"]
        ],
    }


def normalize_bioemu2_coordinates(coordinates: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(coordinates, Mapping):
        raise BioEmu2MappingError("bioemu2_coordinates must be an object")
    keys = set(coordinates.keys())
    if keys not in (_EQUILIBRIUM_COORD_KEYS, _PROPAGATION_COORD_KEYS):
        raise BioEmu2MappingError("bioemu2_coordinates keys are invalid")
    if coordinates.get("backend") != BIOEMU2_BACKEND:
        raise BioEmu2MappingError("bioemu2_coordinates.backend must be bioemu2_ensemble")
    target_id = coordinates.get("target_id")
    ordered_seed = coordinates.get("ordered_seed")
    sample_index = coordinates.get("sample_index")
    if not isinstance(target_id, str) or not target_id:
        raise BioEmu2MappingError("bioemu2_coordinates.target_id must be a non-empty string")
    if type(ordered_seed) is not int or ordered_seed < -(2**31) or ordered_seed > 2**31 - 1:
        raise BioEmu2MappingError("bioemu2_coordinates.ordered_seed must be a signed 32-bit int")
    if type(sample_index) is not int or sample_index < 0:
        raise BioEmu2MappingError("bioemu2_coordinates.sample_index must be a non-negative int")
    if keys == _EQUILIBRIUM_COORD_KEYS:
        return {
            "backend": BIOEMU2_BACKEND,
            "target_id": target_id,
            "ordered_seed": ordered_seed,
            "sample_index": sample_index,
        }
    if coordinates.get("sampling_kind") != "propagation":
        raise BioEmu2MappingError("bioemu2_propagation_coordinates.sampling_kind must be propagation")
    propagation_mode = coordinates.get("propagation_mode")
    if not isinstance(propagation_mode, str) or propagation_mode not in BIOEMU2_PROPAGATION_MODES:
        raise BioEmu2MappingError(
            f"bioemu2_propagation_coordinates.propagation_mode must be one of {BIOEMU2_PROPAGATION_MODES}"
        )
    x0_index = coordinates.get("x0_index")
    if type(x0_index) is not int or x0_index < 0 or x0_index >= 64:
        raise BioEmu2MappingError("bioemu2_propagation_coordinates.x0_index must be an int in [0, 63]")
    x0_source_sha256 = coordinates.get("x0_source_sha256")
    if not isinstance(x0_source_sha256, str) or not SHA256_RE.fullmatch(x0_source_sha256):
        raise BioEmu2MappingError("bioemu2_propagation_coordinates.x0_source_sha256 must be a 64-hex sha256")
    x0_candidate_id = coordinates.get("x0_candidate_id")
    if x0_candidate_id is not None and (not isinstance(x0_candidate_id, str) or not x0_candidate_id.strip()):
        raise BioEmu2MappingError("bioemu2_propagation_coordinates.x0_candidate_id must be null or a non-empty string")
    raw_lag = coordinates.get("lag_time_ns")
    if isinstance(raw_lag, bool) or not isinstance(raw_lag, (int, float)):
        raise BioEmu2MappingError("bioemu2_propagation_coordinates.lag_time_ns must be a finite positive number")
    lag_time_ns = float(raw_lag)
    if not math.isfinite(lag_time_ns) or lag_time_ns <= 0.0 or lag_time_ns > 1_000_000.0:
        raise BioEmu2MappingError("bioemu2_propagation_coordinates.lag_time_ns must be in (0, 1000000]")
    step_index = coordinates.get("step_index")
    if propagation_mode == "endpoints":
        if type(step_index) is not int or step_index != 1:
            raise BioEmu2MappingError("bioemu2_propagation_coordinates.step_index must be 1 for endpoints")
        expected_time_ns = lag_time_ns
    else:
        if type(step_index) is not int or step_index < 0 or step_index > 2000:
            raise BioEmu2MappingError("bioemu2_propagation_coordinates.step_index must be an int in [0, 2000]")
        expected_time_ns = round(step_index * lag_time_ns, 9)
    raw_time = coordinates.get("time_ns")
    if isinstance(raw_time, bool) or not isinstance(raw_time, (int, float)):
        raise BioEmu2MappingError("bioemu2_propagation_coordinates.time_ns must be a finite non-negative number")
    time_ns = float(raw_time)
    if not math.isfinite(time_ns) or time_ns < 0.0 or not math.isclose(time_ns, expected_time_ns, rel_tol=0.0, abs_tol=1e-9):
        raise BioEmu2MappingError(
            f"bioemu2_propagation_coordinates.time_ns ({time_ns}) does not match step_index * lag_time_ns ({expected_time_ns})"
        )
    return {
        "backend": BIOEMU2_BACKEND,
        "target_id": target_id,
        "ordered_seed": ordered_seed,
        "sample_index": sample_index,
        "sampling_kind": "propagation",
        "propagation_mode": propagation_mode,
        "x0_index": x0_index,
        "x0_source_sha256": x0_source_sha256,
        "x0_candidate_id": x0_candidate_id.strip() if isinstance(x0_candidate_id, str) else None,
        "lag_time_ns": lag_time_ns,
        "step_index": step_index,
        "time_ns": expected_time_ns,
    }


def bioemu2_candidate_id(coordinates: Mapping[str, Any]) -> str:
    normalized = normalize_bioemu2_coordinates(coordinates)
    if _cm_contracts is not None:
        try:
            return str(_cm_contracts.candidate_id(normalized))
        except Exception:
            pass
    slug = _target_slug(normalized["target_id"])
    return f"cm_be2_{slug}_{canonical_sha256(normalized)[:20]}"


def validate_bioemu2_schema(schema_key: str, instance: Mapping[str, Any]) -> None:
    filename = _BIOEMU2_SCHEMA_FILES.get(schema_key)
    if filename is None:
        raise BioEmu2MappingError(f"unknown BioEmu2 schema key: {schema_key!r}")
    schema_path = _SCHEMA_ROOT / filename
    if _HAS_JSONSCHEMA and schema_path.is_file():
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        errors = sorted(validator.iter_errors(instance), key=lambda err: list(err.path))
        if errors:
            first = errors[0]
            loc = ".".join(str(part) for part in first.path) or "$root"
            raise BioEmu2MappingError(f"{schema_key} schema violation at {loc}: {first.message}")
        return
    if not isinstance(instance, Mapping):
        raise BioEmu2MappingError(f"{schema_key} instance must be a JSON object")
    if schema_key == "cm_bioemu2_execution_snapshot_v1":
        required = {"schema_name", "schema_version", "status", "model_id", "checkpoint", "config", "wrapper"}
        if not required.issubset(instance):
            raise BioEmu2MappingError(f"{schema_key} missing keys: {sorted(required - set(instance))}")
        if instance.get("schema_name") != "cm_bioemu2_execution_snapshot" or instance.get("schema_version") != 1:
            raise BioEmu2MappingError(f"{schema_key} schema header mismatch")
        if "x0_plan" in instance:
            x0_plan = instance["x0_plan"]
            req_x0_keys = {"propagation_mode", "lag_time_ns", "rollout_steps", "staged_count", "manifest_path", "sources"}
            if not isinstance(x0_plan, Mapping) or not req_x0_keys.issubset(x0_plan):
                raise BioEmu2MappingError(f"{schema_key} x0_plan is malformed")
            sources = x0_plan.get("sources")
            if not isinstance(sources, list) or not sources or len(sources) != x0_plan.get("staged_count"):
                raise BioEmu2MappingError(f"{schema_key} x0_plan.sources is invalid")
            req_src_keys = {
                "x0_index", "source_id", "source_path", "snapshot_path", "expected_sha256",
                "observed_source", "verified_snapshot", "x0_candidate_id", "x0_source_request_id", "label",
            }
            for src in sources:
                if not isinstance(src, Mapping) or not req_src_keys.issubset(src):
                    raise BioEmu2MappingError(f"{schema_key} x0_plan source receipt is malformed")
    elif schema_key == "cm_bioemu2_runtime_attestation_v1":
        required = {
            "schema_name", "schema_version", "status", "runtime_image", "execution_snapshot",
            "checkpoint", "config", "backend_source", "executed_wrapper", "backend_version",
            "backend_commit", "runtime_identity", "container_digest", "checkpoint_sha256",
            "config_sha256", "model_id", "offline_enforcement", "started_at", "completed_at",
            "command", "global_artifacts", "attestation_sha256",
        }
        if not required.issubset(instance):
            raise BioEmu2MappingError(f"{schema_key} missing keys: {sorted(required - set(instance))}")
        if instance.get("schema_name") != "cm_bioemu2_runtime_attestation" or instance.get("schema_version") != 1:
            raise BioEmu2MappingError(f"{schema_key} schema header mismatch")


def _open_pinned_file(path: Path) -> tuple[int, int, str, os.stat_result, os.stat_result]:
    """Open a file through no-follow directory descriptors and pin its parent."""
    absolute = Path(os.path.abspath(path))
    parts = absolute.parts
    if len(parts) < 2 or parts[0] != os.sep:
        raise BioEmu2MappingError(f"path is not absolute: {path}")
    directory_flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    parent_fd = os.open(os.sep, directory_flags)
    file_fd: int | None = None
    try:
        for component in parts[1:-1]:
            next_fd = os.open(component, directory_flags, dir_fd=parent_fd)
            os.close(parent_fd)
            parent_fd = next_fd
        leaf = parts[-1]
        file_fd = os.open(
            leaf,
            os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=parent_fd,
        )
        opened = os.fstat(file_fd)
        path_before = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
        return file_fd, parent_fd, leaf, opened, path_before
    except Exception:
        if file_fd is not None:
            os.close(file_fd)
        os.close(parent_fd)
        raise


def _same_identity(left: os.stat_result, right: os.stat_result, *, immutable: bool = False) -> bool:
    fields = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns")
    if not immutable:
        fields += ("st_ctime_ns",)
    return all(getattr(left, field) == getattr(right, field) for field in fields)


def _file_identity_dict(info: os.stat_result, digest: str, size: int) -> dict[str, Any]:
    return {
        "device": int(info.st_dev),
        "inode": int(info.st_ino),
        "mode": int(stat.S_IMODE(info.st_mode)),
        "size": int(info.st_size),
        "mtime_ns": int(info.st_mtime_ns),
        "sha256": digest,
        "bytes": int(size),
    }


def measure_pinned_file(
    path: Path,
    *,
    immutable: bool = False,
    resolve_source: bool = True,
) -> tuple[str, int, os.stat_result]:
    """Measure SHA256, byte count, and stat identity using a pinned no-follow FD."""
    target = path.resolve(strict=True) if resolve_source else Path(os.path.abspath(path))
    try:
        file_fd, parent_fd, leaf, before, path_before = _open_pinned_file(target)
    except OSError as exc:
        raise BioEmu2MappingError(f"file is unavailable: {target}: {exc}") from exc
    try:
        if not stat.S_ISREG(before.st_mode):
            raise BioEmu2MappingError(f"path is not a regular file: {target}")
        digest = hashlib.sha256()
        size = 0
        while True:
            chunk = os.read(file_fd, 4 * 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
        after = os.fstat(file_fd)
        path_after = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
        visible_after = os.lstat(target)
        if (
            not _same_identity(before, after, immutable=immutable)
            or not _same_identity(path_before, path_after, immutable=immutable)
            or not _same_identity(before, visible_after, immutable=immutable)
        ):
            raise BioEmu2MappingError(f"file identity changed during measurement: {target}")
        if size != before.st_size:
            raise BioEmu2MappingError(f"file size changed during measurement: {target}")
        return digest.hexdigest(), size, before
    finally:
        os.close(file_fd)
        os.close(parent_fd)


def _read_stable_bytes(path: Path) -> bytes:
    target = path.resolve(strict=True)
    try:
        file_fd, parent_fd, leaf, before, path_before = _open_pinned_file(target)
    except OSError as exc:
        raise BioEmu2MappingError(f"artifact is unavailable: {target}: {exc}") from exc
    try:
        if not stat.S_ISREG(before.st_mode):
            raise BioEmu2MappingError(f"artifact is not a regular file: {target}")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(file_fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        after = os.fstat(file_fd)
        path_after = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
        visible_after = os.lstat(target)
        if (
            not _same_identity(before, after)
            or not _same_identity(path_before, path_after)
            or not _same_identity(before, visible_after)
        ):
            raise BioEmu2MappingError(f"artifact changed while reading: {target}")
        payload = b"".join(chunks)
        if len(payload) != before.st_size:
            raise BioEmu2MappingError(f"artifact size changed while reading: {target}")
        return payload
    finally:
        os.close(file_fd)
        os.close(parent_fd)


def _relative(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise BioEmu2MappingError("relative path must be a non-empty string")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or str(path) != value
        or any(part in {"", ".", ".."} for part in path.parts)
        or "\\" in value
        or value.endswith("/")
    ):
        raise BioEmu2MappingError(f"unsafe relative path: {value!r}")
    return value


def _native_file(root: Path, relative_path: str) -> Path:
    candidate = root / Path(*PurePosixPath(relative_path).parts)
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise BioEmu2MappingError("artifact path escapes root") from exc
    return candidate


def _observed_native_files(root: Path) -> set[str]:
    observed: set[str] = set()
    for directory, directories, filenames in os.walk(root, followlinks=False):
        directory_path = Path(directory)
        for name in directories:
            path = directory_path / name
            if path.is_symlink():
                raise BioEmu2MappingError("native BioEmu2 tree contains a symlinked directory")
        for name in filenames:
            path = directory_path / name
            if path.is_symlink() or not stat.S_ISREG(os.lstat(path).st_mode):
                raise BioEmu2MappingError("native BioEmu2 tree contains an unsafe file")
            observed.add(path.relative_to(root).as_posix())
    return observed


def _atomic_json(path: Path, payload: Mapping[str, Any] | Sequence[Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            data = dict(payload) if isinstance(payload, Mapping) else list(payload)
            handle.write(canonical_json_bytes(data))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _validate_snapshot_structure(snapshot: Mapping[str, Any]) -> None:
    if _cm_contracts is not None:
        try:
            _cm_contracts.validate_complex_case(snapshot)
        except Exception as exc:
            raise BioEmu2MappingError(str(exc)) from exc
    if not isinstance(snapshot, Mapping):
        raise BioEmu2MappingError("complex snapshot must be an object")
    if snapshot.get("unsupported_fields") or snapshot.get("admission", {}).get("conversion_omissions"):
        raise BioEmu2MappingError("snapshot contains unsupported or omitted fields")
    target_id = snapshot.get("target_id")
    if not isinstance(target_id, str) or not target_id:
        raise BioEmu2MappingError("snapshot.target_id is required")
    entities = snapshot.get("entities")
    if not isinstance(entities, list) or not entities:
        raise BioEmu2MappingError("snapshot.entities must be a nonempty list")


def _allocate_bioemu2_asym_ids(
    snapshot: Mapping[str, Any],
) -> tuple[dict[str, str], dict[str, str], dict[str, dict[str, str]], bool]:
    """Assign <=4-char BioEmu2 asym_ids losslessly while preserving exact chain IDs when <=4 chars."""
    mappings_by_source: dict[tuple[str, str], Mapping[str, Any]] = {}
    for row in snapshot.get("instance_mappings", []) or []:
        if isinstance(row, Mapping):
            key = (str(row.get("source_entity_id" ) or ""), str(row.get("source_instance_id") or ""))
            mappings_by_source.setdefault(key, row)

    all_instances: list[tuple[str, str, int]] = []
    seen_instances: set[str] = set()
    for entity_idx, entity in enumerate(snapshot["entities"], start=1):
        count = entity.get("count")
        instance_ids = entity.get("ordered_instance_ids")
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise BioEmu2MappingError("entity count must be a positive integer")
        if not isinstance(instance_ids, list) or len(instance_ids) != count or len(set(instance_ids)) != count:
            raise BioEmu2MappingError("one ordered unique instance ID is required per copy")
        for inst_id in instance_ids:
            if not isinstance(inst_id, str) or not inst_id:
                raise BioEmu2MappingError("instance ID must be a non-empty string")
            if inst_id in seen_instances:
                raise BioEmu2MappingError(f"duplicate instance ID across entities: {inst_id!r}")
            seen_instances.add(inst_id)
            all_instances.append((str(entity["source_entity_id"]), inst_id, entity_idx))

    reserved_short = {inst_id for _, inst_id, _ in all_instances if len(inst_id) <= 4}
    used_asym: set[str] = set()
    source_to_asym: dict[str, str] = {}
    asym_to_source: dict[str, str] = {}
    chain_output_map: dict[str, dict[str, str]] = {}
    remapped = False
    next_code = 1

    for source_entity_id, inst_id, entity_idx in all_instances:
        row = mappings_by_source.get((source_entity_id, inst_id))
        if len(inst_id) <= 4:
            asym_id = inst_id
        else:
            candidate_label = str(row.get("output_label_asym_id") or "") if row else ""
            if candidate_label and len(candidate_label) <= 4 and candidate_label not in used_asym and candidate_label not in reserved_short:
                asym_id = candidate_label
            else:
                while True:
                    candidate_id = f"C{next_code:03d}"
                    next_code += 1
                    if candidate_id not in used_asym and candidate_id not in reserved_short:
                        asym_id = candidate_id
                        break
            remapped = True
        if asym_id in used_asym:
            raise BioEmu2MappingError(f"duplicate BioEmu2 asym_id assignment: {asym_id!r}")
        used_asym.add(asym_id)
        source_to_asym[inst_id] = asym_id
        asym_to_source[asym_id] = inst_id
        output_entity_id = str(row.get("output_entity_id") or entity_idx) if row else str(entity_idx)
        output_label_asym_id = str(row.get("output_label_asym_id") or asym_id) if row else asym_id
        output_auth_asym_id = str(row.get("output_auth_asym_id") or inst_id) if row else inst_id
        chain_output_map[asym_id] = {
            "source_entity_id": source_entity_id,
            "source_instance_id": inst_id,
            "output_entity_id": output_entity_id,
            "output_label_asym_id": output_label_asym_id,
            "output_auth_asym_id": output_auth_asym_id,
        }
    return source_to_asym, asym_to_source, chain_output_map, remapped


def _resolve_endpoint_residue_name(
    entity_info: Mapping[str, Any],
    position: int,
) -> str:
    entity_type = entity_info["entity_type"]
    if entity_type in {"ligand_ccd", "ion"}:
        if position != 1:
            raise BioEmu2MappingError(f"{entity_type} bond endpoint must have position=1, got {position}")
        return str(entity_info["ccd_code"])
    if entity_type == "ligand_smiles":
        if position != 1:
            raise BioEmu2MappingError(f"ligand_smiles bond endpoint must have position=1, got {position}")
        return "LIG"
    seq = str(entity_info["sequence"])
    if position < 1 or position > len(seq):
        raise BioEmu2MappingError(f"bond position {position} exceeds {entity_type} length {len(seq)}")
    mods: Mapping[int, str] = entity_info["mods_by_pos"]
    if position in mods:
        return mods[position]
    letter = seq[position - 1]
    if entity_type == "protein":
        return _ONE_TO_THREE[letter]
    if entity_type == "dna":
        return f"D{letter}"
    if entity_type == "rna":
        return letter
    raise BioEmu2MappingError(f"unsupported entity type for bond: {entity_type!r}")


def snapshot_to_bioemu2_system(
    snapshot: Mapping[str, Any],
    *,
    bioemu2_settings: Mapping[str, Any] | None = None,
    contacts: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Translate a BMS cm_complex_snapshot_v1 losslessly into a BioEmu2 system.yaml dict."""
    _validate_snapshot_structure(snapshot)
    try:
        normalized_settings = normalize_cm_bioemu2_settings(bioemu2_settings)
        normalized_contacts = (
            normalize_bioemu2_contacts(list(contacts))
            if contacts is not None
            else list(normalized_settings["contacts"])
        )
    except BioEmu2ContractError as exc:
        raise BioEmu2MappingError(str(exc)) from exc

    source_to_asym, asym_to_source, chain_output_map, remapped = _allocate_bioemu2_asym_ids(snapshot)

    yaml_entities: list[dict[str, Any]] = []
    source_runtime: list[dict[str, Any]] = []
    instance_meta: dict[str, dict[str, Any]] = {}
    protein_chains: list[dict[str, str]] = []

    for entity_idx, entity in enumerate(snapshot["entities"], start=1):
        entity_type = str(entity.get("entity_type") or "")
        if entity_type not in _ALLOWED_ENTITY_TYPES:
            raise BioEmu2MappingError(f"unsupported entity type: {entity_type!r}")
        instance_ids = list(entity["ordered_instance_ids"])
        asym_ids = [source_to_asym[inst_id] for inst_id in instance_ids]
        mods_by_pos: dict[int, str] = {}
        yaml_mods: list[dict[str, Any]] = []

        if entity_type in {"protein", "dna", "rna"}:
            seq = str(entity.get("sequence") or "").strip().upper()
            if not seq or not set(seq).issubset(_SEQUENCE_ALPHABETS[entity_type]):
                raise BioEmu2MappingError(f"invalid {entity_type} sequence in snapshot")
            raw_mods = entity.get("modifications") or []
            for mod in sorted(raw_mods, key=lambda item: int(item["position"])):
                pos = mod.get("position")
                code = str(mod.get("modification") or "").strip().upper().removeprefix("CCD_")
                if type(pos) is not int or pos < 1 or pos > len(seq) or not code:
                    raise BioEmu2MappingError(f"invalid modification on {entity_type}: {mod!r}")
                if pos in mods_by_pos:
                    raise BioEmu2MappingError(f"duplicate modification position {pos}")
                mods_by_pos[pos] = code
                yaml_mods.append({"res_id": pos, "ccd_code": code})
            entry: dict[str, Any] = {
                "entity_type": entity_type,
                "asym_ids": asym_ids,
                "sequence": seq,
            }
            if yaml_mods:
                entry["mods"] = yaml_mods
            meta_template: dict[str, Any] = {
                "entity_type": entity_type,
                "sequence": seq,
                "mods_by_pos": mods_by_pos,
            }
        elif entity_type in {"ligand_ccd", "ion"}:
            ccd_code = str(entity.get("ccd") or "").strip().upper().removeprefix("CCD_")
            if not ccd_code:
                raise BioEmu2MappingError(f"{entity_type} requires a non-empty CCD code")
            entry = {
                "entity_type": "ligand",
                "asym_ids": asym_ids,
                "ccd_code": ccd_code,
            }
            meta_template = {"entity_type": entity_type, "ccd_code": ccd_code, "mods_by_pos": {}}
        else:
            smiles = str(entity.get("smiles") or "").strip()
            if not smiles:
                raise BioEmu2MappingError("ligand_smiles requires a non-empty SMILES string")
            entry = {
                "entity_type": "ligand",
                "asym_ids": asym_ids,
                "smiles": smiles,
            }
            meta_template = {"entity_type": entity_type, "smiles": smiles, "mods_by_pos": {}}

        yaml_entities.append(entry)
        for inst_id, asym_id in zip(instance_ids, asym_ids, strict=True):
            instance_meta[inst_id] = {**meta_template, "asym_id": asym_id, "source_instance_id": inst_id}
            source_runtime.append(
                {
                    "source_entity_id": entity["source_entity_id"],
                    "source_instance_id": inst_id,
                    "runtime_entity_id": str(entity_idx),
                    "runtime_instance_id": asym_id,
                    "runtime_order": len(source_runtime),
                    "entity_type": entity_type,
                }
            )
            if entity_type == "protein":
                protein_chains.append(
                    {
                        "asym_id": asym_id,
                        "source_instance_id": inst_id,
                        "sequence": meta_template["sequence"],
                    }
                )

    yaml_bonds: list[dict[str, Any]] = []
    for bond in snapshot.get("bonds", []) or []:
        left = bond["left"]
        right = bond["right"]
        left_inst = str(left["instance_id"])
        right_inst = str(right["instance_id"])
        if left_inst not in instance_meta or right_inst not in instance_meta:
            raise BioEmu2MappingError("bond references an unknown instance")
        left_meta = instance_meta[left_inst]
        right_meta = instance_meta[right_inst]
        left_pos = int(left["position"])
        right_pos = int(right["position"])
        left_res_name = _resolve_endpoint_residue_name(left_meta, left_pos)
        right_res_name = _resolve_endpoint_residue_name(right_meta, right_pos)
        yaml_bonds.append(
            {
                "atom1": {
                    "name": str(left["atom"]).strip(),
                    "res_name": left_res_name,
                    "res_id": left_pos,
                    "asym_id": left_meta["asym_id"],
                },
                "atom2": {
                    "name": str(right["atom"]).strip(),
                    "res_name": right_res_name,
                    "res_id": right_pos,
                    "asym_id": right_meta["asym_id"],
                },
            }
        )

    asym_meta = {meta["asym_id"]: meta for meta in instance_meta.values()}
    yaml_contacts: list[dict[str, Any]] = []
    for idx, contact in enumerate(normalized_contacts):
        if "min_distance_angstrom" in contact:
            raise BioEmu2MappingError(
                f"bioemu2.contacts[{idx}] specifies min_distance_angstrom, which BioEmu2 v0.1.0rc0 "
                "contact conditioning does not support (only upper-bound max_distance in [4.0, 20.0])"
            )
        max_dist = float(contact["max_distance_angstrom"])
        if max_dist < _BIOEMU2_CONTACT_MIN_DISTANCE or max_dist > _BIOEMU2_CONTACT_MAX_DISTANCE:
            raise BioEmu2MappingError(
                f"bioemu2.contacts[{idx}].max_distance_angstrom={max_dist} is outside BioEmu2 "
                f"supported range [{_BIOEMU2_CONTACT_MIN_DISTANCE}, {_BIOEMU2_CONTACT_MAX_DISTANCE}]"
            )
        endpoints: list[dict[str, Any]] = []
        for chain_key, res_key in (("chain_a", "residue_a"), ("chain_b", "residue_b")):
            raw_chain = str(contact[chain_key])
            if raw_chain in instance_meta:
                cmeta = instance_meta[raw_chain]
            elif raw_chain in asym_meta:
                cmeta = asym_meta[raw_chain]
            else:
                raise BioEmu2MappingError(
                    f"bioemu2.contacts[{idx}].{chain_key}={raw_chain!r} does not exist in snapshot"
                )
            if cmeta["entity_type"] not in {"protein", "dna", "rna"}:
                raise BioEmu2MappingError(
                    f"bioemu2.contacts[{idx}].{chain_key}={raw_chain!r} addresses a non-polymer entity "
                    "which requires an explicit atom_name in BioEmu2"
                )
            res_id = int(contact[res_key])
            seq_len = len(cmeta["sequence"])
            if res_id < 1 or res_id > seq_len:
                raise BioEmu2MappingError(
                    f"bioemu2.contacts[{idx}].{res_key}={res_id} exceeds chain {raw_chain!r} length {seq_len}"
                )
            endpoints.append({"asym_id": cmeta["asym_id"], "res_id": res_id})
        yaml_contacts.append(
            {
                "token1": endpoints[0],
                "token2": endpoints[1],
                "max_distance": max_dist,
            }
        )

    system_doc: dict[str, Any] = {"entities": yaml_entities}
    if yaml_bonds:
        system_doc["bonds"] = yaml_bonds
    if remapped:
        system_doc["asym_id_to_author_id"] = dict(asym_to_source)
    if yaml_contacts:
        system_doc["contacts"] = yaml_contacts

    audit = {
        "schema_name": "cm_bioemu2_input_composition",
        "schema_version": 1,
        "target_id": snapshot["target_id"],
        "snapshot_sha256": canonical_sha256(snapshot),
        "entity_count": len(yaml_entities),
        "instance_count": len(source_runtime),
        "bond_count": len(yaml_bonds),
        "contact_count": len(yaml_contacts),
        "source_to_runtime": source_runtime,
        "system_yaml_sha256": canonical_sha256(system_doc),
    }
    translation = {
        "target_id": snapshot["target_id"],
        "target_slug": _target_slug(snapshot["target_id"]),
        "target_storage_slug": bioemu2_target_storage_slug(snapshot["target_id"]),
        "source_to_asym": source_to_asym,
        "asym_to_source": asym_to_source,
        "chain_output_map": chain_output_map,
        "protein_chains": protein_chains,
        "remapped_asym_ids": remapped,
    }
    return system_doc, audit, translation


def build_bioemu2_runtime_bundle(
    request: Mapping[str, Any],
    snapshots: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Compile ordered BioEmu2 target systems, audits, and coordinate context from a CM request."""
    if request.get("backend") != BIOEMU2_BACKEND:
        raise BioEmu2MappingError(f"expected backend {BIOEMU2_BACKEND!r}, got {request.get('backend')!r}")
    try:
        bioemu2_settings = normalize_cm_bioemu2_settings(request.get("bioemu2"))
        expected_coordinates = build_bioemu2_coordinates(
            request["targets"],
            request["ordered_seeds"],
            int(request["samples_per_seed"]),
            bioemu2_settings=bioemu2_settings,
        )
    except (BioEmu2ContractError, KeyError, TypeError, ValueError) as exc:
        raise BioEmu2MappingError(str(exc)) from exc

    ordered_targets = sorted(request["targets"], key=lambda item: int(item["target_order"]))
    by_target = {str(snap["target_id"]): snap for snap in snapshots}
    requested_target_ids = [str(target["target_id"]) for target in ordered_targets]
    if list(by_target) != requested_target_ids and set(by_target) != set(requested_target_ids):
        raise BioEmu2MappingError("snapshot target set must match request targets")
    if [str(snap["target_id"]) for snap in snapshots] != requested_target_ids:
        raise BioEmu2MappingError("snapshot target order must equal request target order")

    targets_bundle: list[dict[str, Any]] = []
    audits: list[dict[str, Any]] = []
    for target_id in requested_target_ids:
        system_doc, audit, translation = snapshot_to_bioemu2_system(
            by_target[target_id],
            bioemu2_settings=bioemu2_settings,
        )
        targets_bundle.append(
            {
                "target_id": target_id,
                "target_slug": translation["target_slug"],
                "target_storage_slug": translation["target_storage_slug"],
                "system": system_doc,
                "translation": translation,
            }
        )
        audits.append(audit)

    coordinate_context: dict[str, Any] = {
        "schema_name": "cm_bioemu2_coordinate_context",
        "schema_version": 1,
        "request_id": request["request_id"],
        "request_sha256": request["request_sha256"],
        "target_ids": requested_target_ids,
        "ordered_seeds": [int(seed) for seed in request["ordered_seeds"]],
        "samples_per_seed": int(request["samples_per_seed"]),
    }
    if is_bioemu2_propagation_settings(bioemu2_settings):
        coordinate_context["sampling_kind"] = "propagation"
        coordinate_context["propagation"] = _public_propagation_summary(bioemu2_settings["propagation"])
    return {
        "bioemu2_settings": bioemu2_settings,
        "targets": targets_bundle,
        "composition_audits": audits,
        "expected_coordinates": expected_coordinates,
        "coordinate_context": coordinate_context,
    }


def validate_a3m_text(a3m_text: str, expected_sequence: str) -> tuple[str, int]:
    """Validate A3M content against the expected protein chain sequence without repairing it."""
    expected = expected_sequence.strip().upper()
    if not expected:
        raise BioEmu2MappingError("expected protein sequence for A3M validation is empty")
    rows: list[str] = []
    current: list[str] | None = None
    for raw_line in a3m_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(">"):
            if current is not None:
                rows.append("".join(current))
            current = []
        elif current is None:
            raise BioEmu2MappingError("A3M content contains sequence data before FASTA header")
        else:
            current.append(line)
    if current is not None:
        rows.append("".join(current))
    if not rows:
        raise BioEmu2MappingError("A3M file contains no FASTA records")
    query_clean = "".join(ch for ch in rows[0] if not ch.islower() and ch not in {"-", "."}).upper()
    if query_clean != expected:
        raise BioEmu2MappingError("A3M query sequence does not match system chain sequence")
    for idx, row in enumerate(rows):
        aligned = "".join(ch for ch in row if not ch.islower() and ch != ".")
        if len(aligned) != len(expected):
            raise BioEmu2MappingError(
                f"A3M row {idx} aligned length {len(aligned)} != query length {len(expected)}"
            )
    return a3m_text, len(rows)


def _read_a3m_path(path: Path) -> str:
    raw = _read_stable_bytes(path)
    if path.suffix.lower() == ".gz":
        try:
            raw = gzip.decompress(raw)
        except OSError as exc:
            raise BioEmu2MappingError(f"corrupt gzipped A3M file {path}: {exc}") from exc
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BioEmu2MappingError(f"A3M file is not valid UTF-8: {path}") from exc


def _resolve_portable_msa_manifest(
    manifest_root: Path,
    protein_chains: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, tuple[Path, str]]] | None:
    """Resolve role-scoped A3Ms from a BMS bms.msa-inputs.v1 portable manifest."""
    manifest_path = manifest_root / "msa-inputs.json"
    if not manifest_path.is_file():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BioEmu2MappingError(f"invalid BMS MSA manifest at {manifest_path}: {exc}") from exc
    if not isinstance(manifest, Mapping) or manifest.get("schema") != "bms.msa-inputs.v1":
        raise BioEmu2MappingError(f"unsupported BMS MSA manifest schema at {manifest_path}")
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, list):
        raise BioEmu2MappingError(f"BMS MSA manifest artifacts missing at {manifest_path}")
    root_resolved = manifest_root.resolve()
    by_chain_role: dict[tuple[str, str], tuple[Path, str, str]] = {}
    by_seq_role: dict[tuple[str, str], tuple[Path, str, str]] = {}
    for item in artifacts:
        if not isinstance(item, Mapping) or item.get("kind") != "msa_a3m":
            continue
        role = str(item.get("role") or "")
        if role not in {"unpaired", "paired"}:
            raise BioEmu2MappingError(f"unsupported MSA role in {manifest_path}: {role!r}")
        rel = PurePosixPath(str(item.get("path") or ""))
        if rel.is_absolute() or ".." in rel.parts or chr(92) in str(rel) or not str(rel):
            raise BioEmu2MappingError(f"unsafe portable MSA path in {manifest_path}: {rel}")
        full = (root_resolved / Path(*rel.parts)).resolve()
        if not full.is_relative_to(root_resolved) or not full.is_file():
            raise BioEmu2MappingError(f"portable MSA artifact missing or escapes root: {rel}")
        raw_bytes = full.read_bytes()
        expected_sha = str(item.get("sha256") or "")
        if expected_sha and hashlib.sha256(raw_bytes).hexdigest() != expected_sha:
            raise BioEmu2MappingError(f"portable MSA artifact SHA256 mismatch: {rel}")
        cid = str(item.get("chain_id") or "")
        seq_sha = str(item.get("sequence_sha256") or "")
        if cid:
            by_chain_role[(cid, role)] = (full, seq_sha, "bms_portable_msa_inputs")
        if seq_sha and (seq_sha, role) not in by_seq_role:
            by_seq_role[(seq_sha, role)] = (full, seq_sha, "bms_portable_msa_inputs")

    resolved: dict[str, dict[str, tuple[Path, str]]] = {}
    for chain in protein_chains:
        asym_id = str(chain["asym_id"])
        source_instance_id = str(chain["source_instance_id"])
        seq = str(chain["sequence"])
        seq_sha = hashlib.sha256(seq.encode("utf-8")).hexdigest()
        role_map: dict[str, tuple[Path, str]] = {}
        for role in ("unpaired", "paired"):
            found = None
            for key in (asym_id, source_instance_id):
                cand = by_chain_role.get((key, role))
                if cand is not None:
                    if cand[1] and cand[1] != seq_sha:
                        raise BioEmu2MappingError(
                            f"portable MSA sequence_sha256 mismatch for chain {asym_id!r} ({role})"
                        )
                    found = (cand[0], cand[2])
                    break
            if found is None:
                cand = by_seq_role.get((seq_sha, role))
                if cand is not None:
                    found = (cand[0], cand[2])
            if found is not None:
                role_map[role] = found
        if role_map:
            resolved[asym_id] = role_map
    return resolved


def _resolve_shared_msa_cache_for_target(
    msa_cache_dir: Path,
    protein_chains: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, tuple[Path, str]]]:
    """Resolve verified A3Ms from biomodstack_msa_api.py cache manifests (provider/digest/manifest.json)."""
    if not msa_cache_dir.is_dir():
        return {}
    ordered_seqs = [str(chain["sequence"]).strip().upper() for chain in protein_chains]
    exact_match: dict[str, dict[str, tuple[Path, str]]] | None = None
    per_seq_unpaired: dict[str, tuple[Path, str]] = {}
    manifest_paths: list[Path] = []
    for provider_dir in sorted(msa_cache_dir.iterdir()):
        if not provider_dir.is_dir():
            continue
        direct = provider_dir / "manifest.json"
        if direct.is_file():
            manifest_paths.append(direct)
            continue
        for entry_dir in sorted(provider_dir.iterdir()):
            if entry_dir.is_dir() and (entry_dir / "manifest.json").is_file():
                manifest_paths.append(entry_dir / "manifest.json")
    for mpath in manifest_paths:
        try:
            doc = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(doc, Mapping):
            continue
        identity = doc.get("identity")
        artifacts = doc.get("artifacts")
        if not isinstance(identity, Mapping) or not isinstance(artifacts, list):
            continue
        seqs = identity.get("sequences")
        if not isinstance(seqs, list) or not all(isinstance(s, str) for s in seqs):
            continue
        norm_seqs = [s.strip().upper() for s in seqs]
        provider = str(identity.get("provider") or "bms_shared_msa_cache")
        origin = f"bms_shared_msa_cache:{provider}"
        entry_dir = mpath.parent
        if norm_seqs == ordered_seqs:
            candidate_map: dict[str, dict[str, tuple[Path, str]]] = {}
            valid_entry = True
            for item in artifacts:
                if not isinstance(item, Mapping):
                    continue
                cidx = item.get("chain_index")
                role = str(item.get("role") or "")
                name = str(item.get("name") or "")
                expected_sha = str(item.get("sha256") or "")
                if type(cidx) is not int or cidx < 0 or cidx >= len(protein_chains) or role not in {"unpaired", "paired"}:
                    continue
                fpath = entry_dir / name
                if not fpath.is_file():
                    valid_entry = False
                    break
                if expected_sha and hashlib.sha256(fpath.read_bytes()).hexdigest() != expected_sha:
                    valid_entry = False
                    break
                asym_id = str(protein_chains[cidx]["asym_id"])
                candidate_map.setdefault(asym_id, {})[role] = (fpath, origin)
            if valid_entry and all("unpaired" in candidate_map.get(str(c["asym_id"]), {}) for c in protein_chains):
                has_paired = all("paired" in candidate_map.get(str(c["asym_id"]), {}) for c in protein_chains)
                if exact_match is None or has_paired:
                    exact_match = candidate_map
                    if has_paired:
                        break
        for item in artifacts:
            if not isinstance(item, Mapping) or str(item.get("role") or "") != "unpaired":
                continue
            cidx = item.get("chain_index")
            name = str(item.get("name") or "")
            expected_sha = str(item.get("sha256") or "")
            if type(cidx) is not int or cidx < 0 or cidx >= len(norm_seqs):
                continue
            seq_val = norm_seqs[cidx]
            if seq_val in per_seq_unpaired:
                continue
            fpath = entry_dir / name
            if not fpath.is_file():
                continue
            if expected_sha and hashlib.sha256(fpath.read_bytes()).hexdigest() != expected_sha:
                continue
            per_seq_unpaired[seq_val] = (fpath, origin)

    if exact_match is not None:
        return exact_match
    fallback: dict[str, dict[str, tuple[Path, str]]] = {}
    for chain in protein_chains:
        asym_id = str(chain["asym_id"])
        seq = str(chain["sequence"]).strip().upper()
        if seq in per_seq_unpaired:
            fallback[asym_id] = {"unpaired": per_seq_unpaired[seq]}
    return fallback


def _resolve_chain_a3m_source(
    *,
    target_id: str,
    target_slug: str,
    target_storage_slug: str | None = None,
    asym_id: str,
    source_instance_id: str,
    sequence: str,
    msa_map: Mapping[str, Any] | None,
    msa_dir: Path | None,
    msa_cache_dir: Path | None,
    role: str = "unpaired",
    msa_map_origin: str = "explicit_msa_map",
) -> tuple[Path | None, str | None]:
    if msa_map:
        target_entry = msa_map.get(target_id) if isinstance(msa_map.get(target_id), Mapping) else None
        for container in (target_entry, msa_map):
            if not isinstance(container, Mapping):
                continue
            for key in (asym_id, source_instance_id):
                val = container.get(key)
                if isinstance(val, Mapping):
                    role_val = val.get(role)
                    if isinstance(role_val, str) and role_val.strip():
                        candidate = Path(role_val.strip())
                        if not candidate.is_file():
                            raise BioEmu2MappingError(f"explicit {role} A3M path not found for chain {asym_id}: {candidate}")
                        return candidate, msa_map_origin
                elif role == "unpaired" and isinstance(val, str) and val.strip():
                    candidate = Path(val.strip())
                    if not candidate.is_file():
                        raise BioEmu2MappingError(f"explicit A3M path not found for chain {asym_id}: {candidate}")
                    return candidate, msa_map_origin
    if msa_dir is not None and msa_dir.is_dir():
        subdirs = [msa_dir / target_id]
        if target_storage_slug:
            subdirs.append(msa_dir / target_storage_slug)
        subdirs.extend([msa_dir / target_slug, msa_dir])
        candidates: list[Path] = []
        for subdir in subdirs:
            for name in (asym_id, source_instance_id):
                if role == "paired":
                    candidates.append(subdir / f"{name}.paired.a3m")
                    candidates.append(subdir / f"{name}.paired.a3m.gz")
                else:
                    candidates.append(subdir / f"{name}.a3m")
                    candidates.append(subdir / f"{name}.a3m.gz")
        for candidate in candidates:
            if candidate.is_file():
                return candidate, "bms_msa_dir"
    if role == "unpaired" and msa_cache_dir is not None and msa_cache_dir.is_dir():
        seq_hash = hashlib.sha256(sequence.encode("utf-8")).hexdigest()
        for suffix in (".a3m.gz", ".a3m"):
            candidate = msa_cache_dir / seq_hash[:2] / f"{seq_hash}{suffix}"
            if candidate.is_file():
                return candidate, "bms_shared_msa_cache"
    return None, None


def stage_bioemu2_msas(
    request: Mapping[str, Any],
    bundle: Mapping[str, Any],
    *,
    out_dir: Path,
    msa_dir: Path | None = None,
    msa_map: Mapping[str, Any] | None = None,
    msa_cache_dir: Path | None = None,
    msa_map_origin: str = "explicit_msa_map",
) -> dict[str, Any]:
    """Bind precomputed BMS chain-scoped A3Ms (unpaired + paired) or emit explicit MSA-free config (never calls ColabFold)."""
    feature_policy = request.get("feature_policy")
    if not isinstance(feature_policy, Mapping):
        raise BioEmu2MappingError("request.feature_policy is required")
    policy_mode = str(feature_policy.get("mode") or "")
    if not policy_mode:
        raise BioEmu2MappingError("request.feature_policy.mode is required")
    try:
        protein_msa_enabled = bioemu2_protein_msa_enabled(feature_policy)
    except BioEmu2ContractError as exc:
        raise BioEmu2MappingError(str(exc)) from exc
    targets_plan: dict[str, dict[str, Any]] = {}
    staged_count = 0
    paired_staged_count = 0

    for target in bundle["targets"]:
        target_id = str(target["target_id"])
        target_slug = str(target["target_slug"])
        target_storage_slug = str(target.get("target_storage_slug") or target["translation"].get("target_storage_slug") or bioemu2_target_storage_slug(target_id))
        protein_chains = list(target["translation"]["protein_chains"])
        portable_by_chain: dict[str, dict[str, tuple[Path, str]]] = {}
        cache_by_chain: dict[str, dict[str, tuple[Path, str]]] = {}
        if protein_msa_enabled and protein_chains:
            for base_dir in (msa_dir, msa_cache_dir):
                if base_dir is None or not base_dir.is_dir():
                    continue
                for cand_root in (base_dir / target_id, base_dir / target_storage_slug, base_dir / target_slug, base_dir):
                    if cand_root.is_dir() and (cand_root / "msa-inputs.json").is_file():
                        found_portable = _resolve_portable_msa_manifest(cand_root, protein_chains)
                        if found_portable:
                            portable_by_chain = found_portable
                            break
                if portable_by_chain:
                    break
            if msa_cache_dir is not None and msa_cache_dir.is_dir():
                cache_by_chain = _resolve_shared_msa_cache_for_target(msa_cache_dir, protein_chains)
        chains_plan: dict[str, Any] = {}
        for chain in protein_chains:
            asym_id = str(chain["asym_id"])
            source_instance_id = str(chain["source_instance_id"])
            sequence = str(chain["sequence"])
            seq_sha256 = hashlib.sha256(sequence.encode("utf-8")).hexdigest()
            if not protein_msa_enabled:
                chains_plan[asym_id] = {
                    "mode": "msa_free",
                    "source": "single_sequence_query_only",
                    "source_instance_id": source_instance_id,
                    "sequence_sha256": seq_sha256,
                    "a3m_relative_path": None,
                    "a3m_sha256": None,
                    "sequence_count": 1,
                }
                continue
            src_path, origin = _resolve_chain_a3m_source(
                target_id=target_id,
                target_slug=target_slug,
                target_storage_slug=target_storage_slug,
                asym_id=asym_id,
                source_instance_id=source_instance_id,
                sequence=sequence,
                msa_map=msa_map,
                msa_dir=msa_dir,
                msa_cache_dir=None,
                role="unpaired",
                msa_map_origin=msa_map_origin,
            )
            if src_path is None and "unpaired" in portable_by_chain.get(asym_id, {}):
                src_path, origin = portable_by_chain[asym_id]["unpaired"]
            if src_path is None and "unpaired" in cache_by_chain.get(asym_id, {}):
                src_path, origin = cache_by_chain[asym_id]["unpaired"]
            if src_path is None:
                src_path, origin = _resolve_chain_a3m_source(
                    target_id=target_id,
                    target_slug=target_slug,
                    target_storage_slug=target_storage_slug,
                    asym_id=asym_id,
                    source_instance_id=source_instance_id,
                    sequence=sequence,
                    msa_map=None,
                    msa_dir=None,
                    msa_cache_dir=msa_cache_dir,
                    role="unpaired",
                )
            if src_path is None:
                raise BioEmu2MappingError(
                    f"Precomputed BMS A3M missing for target {target_id!r} chain {asym_id!r} "
                    "(source_instance_id=" + repr(source_instance_id) + "); BioEmu2 workers never call ColabFold"
                )
            a3m_text = _read_a3m_path(src_path)
            validated_text, depth = validate_a3m_text(a3m_text, sequence)
            rel_path = f"msa/{target_storage_slug}/{asym_id}.a3m"
            dest_path = out_dir / Path(*PurePosixPath(rel_path).parts)
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            payload_bytes = validated_text.encode("utf-8")
            dest_path.write_bytes(payload_bytes)
            staged_count += 1
            chain_entry: dict[str, Any] = {
                "mode": "precomputed_bms_a3m",
                "source": origin,
                "source_instance_id": source_instance_id,
                "sequence_sha256": seq_sha256,
                "a3m_relative_path": rel_path,
                "a3m_sha256": hashlib.sha256(payload_bytes).hexdigest(),
                "bytes": len(payload_bytes),
                "sequence_count": depth,
            }
            paired_src, paired_origin = _resolve_chain_a3m_source(
                target_id=target_id,
                target_slug=target_slug,
                target_storage_slug=target_storage_slug,
                asym_id=asym_id,
                source_instance_id=source_instance_id,
                sequence=sequence,
                msa_map=msa_map,
                msa_dir=msa_dir,
                msa_cache_dir=None,
                role="paired",
                msa_map_origin=msa_map_origin,
            )
            if paired_src is None and "paired" in portable_by_chain.get(asym_id, {}):
                paired_src, paired_origin = portable_by_chain[asym_id]["paired"]
            if paired_src is None and "paired" in cache_by_chain.get(asym_id, {}):
                paired_src, paired_origin = cache_by_chain[asym_id]["paired"]
            if paired_src is not None:
                paired_text = _read_a3m_path(paired_src)
                validated_paired, paired_depth = validate_a3m_text(paired_text, sequence)
                paired_rel = f"msa/{target_storage_slug}/{asym_id}.paired.a3m"
                paired_dest = out_dir / Path(*PurePosixPath(paired_rel).parts)
                paired_dest.parent.mkdir(parents=True, exist_ok=True)
                paired_bytes = validated_paired.encode("utf-8")
                paired_dest.write_bytes(paired_bytes)
                paired_staged_count += 1
                chain_entry.update({
                    "paired_source": paired_origin,
                    "paired_a3m_relative_path": paired_rel,
                    "paired_a3m_sha256": hashlib.sha256(paired_bytes).hexdigest(),
                    "paired_bytes": len(paired_bytes),
                    "paired_sequence_count": paired_depth,
                })
            chains_plan[asym_id] = chain_entry
        targets_plan[target_id] = {
            "target_slug": target_slug,
            "target_storage_slug": target_storage_slug,
            "chains": chains_plan,
        }

    plan = {
        "schema_name": "cm_bioemu2_msa_plan",
        "schema_version": 1,
        "mode": "precomputed_bms_a3m" if protein_msa_enabled else "msa_free",
        "feature_policy_mode": policy_mode,
        "protein_msa_enabled": protein_msa_enabled,
        "colabfold_disabled": True,
        "staged_count": staged_count,
        "paired_staged_count": paired_staged_count,
        "targets": targets_plan,
    }
    return plan


def _resolve_weight_member(weights_root: Path, relative_value: str) -> tuple[Path, PurePosixPath]:
    rel = PurePosixPath(relative_value)
    if rel.is_absolute() or any(part in {"", ".", ".."} for part in rel.parts):
        raise BioEmu2MappingError(f"unsafe weight relative path: {relative_value!r}")
    root = weights_root.resolve(strict=True)
    root_info = os.lstat(root)
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise BioEmu2MappingError(f"weights root is not a real directory: {weights_root}")
    # Accept either weights_root=/data/bms/weights/bioemu2 (containing bioemu2-preview/...)
    # or weights_root=/data/bms/weights (containing bioemu2/bioemu2-preview/...).
    candidates = [root.joinpath(*rel.parts)]
    if rel.parts and rel.parts[0] == "bioemu2" and len(rel.parts) > 1:
        candidates.insert(0, root.joinpath(*rel.parts[1:]))
    for candidate in candidates:
        if candidate.exists():
            resolved = candidate.resolve(strict=True)
            try:
                resolved.relative_to(root)
            except ValueError as exc:
                raise BioEmu2MappingError(f"weight member escapes configured weights root: {relative_value}") from exc
            return resolved, rel
    raise BioEmu2MappingError(f"sealed BioEmu2 weight file not found under {weights_root}: {relative_value}")


def _snapshot_wrapper_file(source: Path, destination: Path) -> dict[str, Any]:
    resolved = source.resolve(strict=True)
    file_fd, parent_fd, leaf, opened, path_before = _open_pinned_file(resolved)
    temporary: Path | None = None
    try:
        if not stat.S_ISREG(opened.st_mode):
            raise BioEmu2MappingError(f"runner wrapper is not a regular file: {resolved}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        dest_fd, temp_name = tempfile.mkstemp(prefix=f".{destination.name}.", dir=destination.parent)
        temporary = Path(temp_name)
        digest = hashlib.sha256()
        size = 0
        try:
            while True:
                chunk = os.read(file_fd, 1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                size += len(chunk)
                view = memoryview(chunk)
                while view:
                    written = os.write(dest_fd, view)
                    if written <= 0:
                        raise OSError("short write while snapshotting wrapper")
                    view = view[written:]
            os.fsync(dest_fd)
        finally:
            os.close(dest_fd)
        observed_sha256 = digest.hexdigest()
        after = os.fstat(file_fd)
        path_after = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
        visible_after = os.lstat(resolved)
        if (
            not _same_identity(opened, after)
            or not _same_identity(path_before, path_after)
            or not _same_identity(opened, visible_after)
            or size != opened.st_size
        ):
            raise BioEmu2MappingError(f"runner wrapper changed during snapshot: {resolved}")
        os.chmod(temporary, 0o444)
        os.link(temporary, destination)
        temporary.unlink()
        temporary = None
        return {
            "source_path": resolved.name,
            "snapshot_path": f"bms-wrapper/{destination.name}",
            "expected_sha256": None,
            "observed_source": _file_identity_dict(opened, observed_sha256, size),
            "verified_snapshot": {
                "sha256": observed_sha256,
                "bytes": size,
                "mode": int(stat.S_IMODE(destination.stat().st_mode)),
                "logical_reference_only": False,
            },
        }
    finally:
        os.close(file_fd)
        os.close(parent_fd)
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _snapshot_pinned_x0_file(
    source: Path,
    destination: Path,
    *,
    expected_sha256: str,
    source_relpath: str,
    snapshot_relpath: str,
    x0_meta: Mapping[str, Any],
) -> dict[str, Any]:
    """Verify a staged x0 CIF without following symlinks and copy atomically into preflight."""
    target = Path(os.path.abspath(source))
    try:
        file_fd, parent_fd, leaf, opened, path_before = _open_pinned_file(target)
    except OSError as exc:
        raise BioEmu2MappingError(
            f"x0 source file is missing, symlinked, or unavailable: {source_relpath}: {exc}"
        ) from exc
    temporary: Path | None = None
    try:
        if not stat.S_ISREG(opened.st_mode):
            raise BioEmu2MappingError(f"x0 source path is not a regular file: {source_relpath}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        dest_fd, temp_name = tempfile.mkstemp(prefix=f".{destination.name}.", dir=destination.parent)
        temporary = Path(temp_name)
        digest = hashlib.sha256()
        size = 0
        try:
            while True:
                chunk = os.read(file_fd, 1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                size += len(chunk)
                view = memoryview(chunk)
                while view:
                    written = os.write(dest_fd, view)
                    if written <= 0:
                        raise OSError("short write while snapshotting x0 structure")
                    view = view[written:]
            os.fsync(dest_fd)
        finally:
            os.close(dest_fd)
        observed_sha256 = digest.hexdigest()
        after = os.fstat(file_fd)
        path_after = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
        visible_after = os.lstat(target)
        if (
            not _same_identity(opened, after)
            or not _same_identity(path_before, path_after)
            or not _same_identity(opened, visible_after)
            or size != opened.st_size
        ):
            raise BioEmu2MappingError(f"x0 source file changed during verification: {source_relpath}")
        if observed_sha256 != expected_sha256:
            raise BioEmu2MappingError(
                f"x0 source SHA256 mismatch for {source_relpath}: expected {expected_sha256}, observed {observed_sha256}"
            )
        os.chmod(temporary, 0o444)
        os.link(temporary, destination)
        temporary.unlink()
        temporary = None
        verified_sha, verified_size, verified_stat = measure_pinned_file(destination, resolve_source=False)
        if verified_sha != expected_sha256 or verified_size != size:
            raise BioEmu2MappingError(f"verified staged x0 snapshot mismatch for {snapshot_relpath}")
        return {
            "x0_index": int(x0_meta["x0_index"]),
            "source_id": str(x0_meta["source_id"]),
            "source_path": source_relpath,
            "snapshot_path": snapshot_relpath,
            "expected_sha256": expected_sha256,
            "observed_source": _file_identity_dict(opened, observed_sha256, size),
            "verified_snapshot": {
                "sha256": verified_sha,
                "bytes": verified_size,
                "mode": int(stat.S_IMODE(verified_stat.st_mode)),
                "logical_reference_only": False,
            },
            "x0_candidate_id": x0_meta.get("x0_candidate_id"),
            "x0_source_request_id": x0_meta.get("x0_source_request_id"),
            "label": x0_meta.get("label"),
        }
    finally:
        os.close(file_fd)
        os.close(parent_fd)
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def stage_bioemu2_x0_sources(
    request_root: Path,
    bioemu2_settings: Mapping[str, Any],
    *,
    out_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Verify pinned x0 CIFs under request_root without following symlinks and copy into out_dir/x0."""
    if not is_bioemu2_propagation_settings(bioemu2_settings):
        return None
    resolved_root = request_root.resolve(strict=True)
    root_stat = os.lstat(resolved_root)
    if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
        raise BioEmu2MappingError(f"request root is not a real directory: {request_root}")
    prop = bioemu2_settings["propagation"]
    x0_sources = prop["x0_sources"]
    receipts: list[dict[str, Any]] = []
    for idx, x0 in enumerate(x0_sources):
        x0_index = int(x0["x0_index"])
        if x0_index != idx:
            raise BioEmu2MappingError(f"x0_sources[{idx}].x0_index must equal {idx}")
        staged_rel = _relative(x0["staged_path"])
        src_path = resolved_root / Path(*PurePosixPath(staged_rel).parts)
        if src_path.suffix.lower() not in {".cif", ".mmcif"}:
            raise BioEmu2MappingError(f"x0 source must be a .cif or .mmcif file: {staged_rel}")
        expected_sha = str(x0["content_sha256"])
        snapshot_rel = f"x0/x0_{x0_index}.cif"
        dest_path = out_dir / Path(*PurePosixPath(snapshot_rel).parts)
        receipt = _snapshot_pinned_x0_file(
            src_path,
            dest_path,
            expected_sha256=expected_sha,
            source_relpath=staged_rel,
            snapshot_relpath=snapshot_rel,
            x0_meta=x0,
        )
        receipts.append(receipt)
    x0_plan_doc: dict[str, Any] = {
        "schema_name": "cm_bioemu2_x0_plan",
        "schema_version": 1,
        "propagation_mode": str(prop["propagation_mode"]),
        "lag_time_ns": float(prop["lag_time_ns"]),
        "rollout_steps": int(prop["rollout_steps"]),
        "staged_count": len(receipts),
        "sources": receipts,
    }
    x0_plan_summary: dict[str, Any] = {
        "propagation_mode": str(prop["propagation_mode"]),
        "lag_time_ns": float(prop["lag_time_ns"]),
        "rollout_steps": int(prop["rollout_steps"]),
        "staged_count": len(receipts),
        "manifest_path": "x0_plan.json",
        "sources": receipts,
    }
    return x0_plan_doc, x0_plan_summary


def prepare_bioemu2_execution_snapshot(
    *,
    weights_root: Path,
    runner_script: Path,
    runtime_root: Path,
    receipt_path: Path,
    model_id: str = BIOEMU2_MODEL_ID,
    checkpoint_relpath: str = BIOEMU2_CHECKPOINT_RELPATH,
    expected_checkpoint_sha256: str | None = BIOEMU2_CHECKPOINT_SHA256,
    expected_checkpoint_bytes: int | None = BIOEMU2_CHECKPOINT_BYTES,
    config_relpath: str = BIOEMU2_CONFIG_RELPATH,
    expected_config_sha256: str = BIOEMU2_CONFIG_SHA256,
    expected_config_bytes: int | None = BIOEMU2_CONFIG_BYTES,
    msa_plan_summary: Mapping[str, Any] | None = None,
    x0_plan: Mapping[str, Any] | None = None,
    runtime_backend: str = "pytorch",
) -> dict[str, Any]:
    """Verify sealed BioEmu2 weights by logical reference (ZERO copy of checkpoint)."""
    if runtime_root.exists() or runtime_root.is_symlink():
        raise BioEmu2MappingError(f"execution snapshot root already exists: {runtime_root}")
    if str(runtime_backend or "pytorch").strip().lower() == "colabfold_cuda":
        cf_rel = (
            COLABFOLD_CUDA_BIOEMU2_BLOB_RELPATH
            if checkpoint_relpath == BIOEMU2_CHECKPOINT_RELPATH
            else checkpoint_relpath
        )
        ckpt_path, ckpt_rel = _resolve_weight_member(weights_root, cf_rel)
        raw_done = Path(f"{ckpt_path}.raw") / "done"
        if not raw_done.is_file():
            raise BioEmu2MappingError(f"colabfold_cuda pre-decompressed marker missing: {raw_done}")
        ckpt_sha, ckpt_size, ckpt_stat = measure_pinned_file(ckpt_path, immutable=True, resolve_source=False)
        if expected_checkpoint_sha256 and expected_checkpoint_sha256 != BIOEMU2_CHECKPOINT_SHA256:
            if ckpt_sha != expected_checkpoint_sha256:
                raise BioEmu2MappingError(
                    f"colabfold_cuda BioEmu2 blob SHA256 mismatch: expected {expected_checkpoint_sha256}, observed {ckpt_sha}"
                )
        runtime_root.mkdir(parents=True, exist_ok=False)
        wrapper_dest = runtime_root / "bms-wrapper" / runner_script.name
        wrapper_receipt = _snapshot_wrapper_file(runner_script, wrapper_dest)
        ckpt_block = {
            "source_path": ckpt_rel.as_posix(),
            "snapshot_path": ckpt_rel.as_posix(),
            "expected_sha256": expected_checkpoint_sha256 if (expected_checkpoint_sha256 and expected_checkpoint_sha256 != BIOEMU2_CHECKPOINT_SHA256) else ckpt_sha,
            "observed_source": _file_identity_dict(ckpt_stat, ckpt_sha, ckpt_size),
            "verified_snapshot": {
                "sha256": ckpt_sha,
                "bytes": ckpt_size,
                "mode": int(stat.S_IMODE(ckpt_stat.st_mode)),
                "logical_reference_only": True,
            },
        }
        receipt: dict[str, Any] = {
            "schema_name": "cm_bioemu2_execution_snapshot",
            "schema_version": 1,
            "status": "verified_before_execution",
            "runtime_backend": "colabfold_cuda",
            "model_id": model_id,
            "checkpoint": ckpt_block,
            "config": dict(ckpt_block),
            "wrapper": wrapper_receipt,
        }
        if msa_plan_summary is not None:
            receipt["msa_plan"] = dict(msa_plan_summary)
        if x0_plan is not None:
            receipt["x0_plan"] = dict(x0_plan)
        _atomic_json(receipt_path, receipt)
        return receipt
    ckpt_path, ckpt_rel = _resolve_weight_member(weights_root, checkpoint_relpath)
    cfg_path, cfg_rel = _resolve_weight_member(weights_root, config_relpath)

    ckpt_sha, ckpt_size, ckpt_stat = measure_pinned_file(ckpt_path, immutable=True, resolve_source=False)
    if ckpt_sha != expected_checkpoint_sha256:
        raise BioEmu2MappingError(
            f"checkpoint SHA256 mismatch: expected {expected_checkpoint_sha256}, observed {ckpt_sha}"
        )
    if expected_checkpoint_bytes is not None and ckpt_size != expected_checkpoint_bytes:
        raise BioEmu2MappingError(
            f"checkpoint size mismatch: expected {expected_checkpoint_bytes}, observed {ckpt_size}"
        )

    cfg_sha, cfg_size, cfg_stat = measure_pinned_file(cfg_path, immutable=True, resolve_source=False)
    if cfg_sha != expected_config_sha256:
        raise BioEmu2MappingError(
            f"config.yaml SHA256 mismatch: expected {expected_config_sha256}, observed {cfg_sha}"
        )
    if expected_config_bytes is not None and cfg_size != expected_config_bytes:
        raise BioEmu2MappingError(
            f"config.yaml size mismatch: expected {expected_config_bytes}, observed {cfg_size}"
        )

    runtime_root.mkdir(parents=True, exist_ok=False)
    wrapper_dest = runtime_root / "bms-wrapper" / runner_script.name
    wrapper_receipt = _snapshot_wrapper_file(runner_script, wrapper_dest)

    receipt: dict[str, Any] = {
        "schema_name": "cm_bioemu2_execution_snapshot",
        "schema_version": 1,
        "status": "verified_before_execution",
        "model_id": model_id,
        "checkpoint": {
            "source_path": ckpt_rel.as_posix(),
            "snapshot_path": ckpt_rel.as_posix(),
            "expected_sha256": expected_checkpoint_sha256,
            "observed_source": _file_identity_dict(ckpt_stat, ckpt_sha, ckpt_size),
            "verified_snapshot": {
                "sha256": ckpt_sha,
                "bytes": ckpt_size,
                "mode": int(stat.S_IMODE(ckpt_stat.st_mode)),
                "logical_reference_only": True,
            },
        },
        "config": {
            "source_path": cfg_rel.as_posix(),
            "snapshot_path": cfg_rel.as_posix(),
            "expected_sha256": expected_config_sha256,
            "observed_source": _file_identity_dict(cfg_stat, cfg_sha, cfg_size),
            "verified_snapshot": {
                "sha256": cfg_sha,
                "bytes": cfg_size,
                "mode": int(stat.S_IMODE(cfg_stat.st_mode)),
                "logical_reference_only": True,
            },
        },
        "wrapper": wrapper_receipt,
    }
    if msa_plan_summary is not None:
        receipt["msa_plan"] = dict(msa_plan_summary)
    if x0_plan is not None:
        receipt["x0_plan"] = dict(x0_plan)

    validate_bioemu2_schema("cm_bioemu2_execution_snapshot_v1", receipt)
    _atomic_json(receipt_path, receipt)
    return receipt


def kabsch_rmsd_angstrom(coords_a: Any, coords_b: Any) -> float:
    """Compute rigid Kabsch-aligned RMSD in Angstroms between two (N, 3) coordinate arrays."""
    import numpy as np

    a = np.asarray(coords_a, dtype=np.float64)
    b = np.asarray(coords_b, dtype=np.float64)
    if a.ndim != 2 or b.ndim != 2 or a.shape != b.shape or a.shape[1] != 3 or a.shape[0] < 1:
        raise BioEmu2MappingError(f"invalid coordinates for Kabsch RMSD: {a.shape} vs {b.shape}")
    if not np.isfinite(a).all() or not np.isfinite(b).all():
        raise BioEmu2MappingError("non-finite coordinates encountered during Kabsch RMSD")
    n_atoms = float(a.shape[0])
    centroid_a = a.sum(axis=0) / n_atoms
    centroid_b = b.sum(axis=0) / n_atoms
    p = a - centroid_a
    q = b - centroid_b
    cov = p.T @ q
    u, _s, vt = np.linalg.svd(cov)
    det = float(np.linalg.det(vt.T @ u.T))
    d_sign = np.diag([1.0, 1.0, -1.0 if det < 0.0 else 1.0])
    rotation = vt.T @ d_sign @ u.T
    aligned = p @ rotation.T
    diff = aligned - q
    sq_sum = float((diff * diff).sum())
    return math.sqrt(max(0.0, sq_sum / n_atoms))


def compute_pairwise_ca_rmsd_matrix(
    candidate_ids: Sequence[str],
    ca_coords_angstrom: Sequence[Any],
) -> dict[str, Any]:
    """Compute raw symmetric zero-diagonal pairwise CA-RMSD matrix in Angstroms (zero stats)."""
    ids = [str(cid) for cid in candidate_ids]
    if len(ids) != len(ca_coords_angstrom) or not ids:
        raise BioEmu2MappingError("candidate_ids and ca_coords_angstrom must have matching non-zero length")
    if len(set(ids)) != len(ids):
        raise BioEmu2MappingError("duplicate candidate IDs in pairwise RMSD computation")
    n = len(ids)
    matrix: list[list[float]] = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            val = round(float(kabsch_rmsd_angstrom(ca_coords_angstrom[i], ca_coords_angstrom[j])), 6)
            matrix[i][j] = val
            matrix[j][i] = val
    return {
        "schema_name": "bioemu2_pairwise_rmsd",
        "schema_version": 1,
        "candidate_ids": ids,
        "atom_selection": "CA",
        "units": "angstrom",
        "distance_matrix": matrix,
    }


def validate_pairwise_rmsd_payload(
    payload: Mapping[str, Any],
    expected_candidate_ids: Sequence[str] | None = None,
) -> None:
    if not isinstance(payload, Mapping):
        raise BioEmu2MappingError("pairwise RMSD payload must be an object")
    expected_keys = {"schema_name", "schema_version", "candidate_ids", "atom_selection", "units", "distance_matrix"}
    if set(payload.keys()) != expected_keys:
        raise BioEmu2MappingError(f"pairwise RMSD payload has unexpected keys: {sorted(set(payload) ^ expected_keys)}")
    if payload["schema_name"] != "bioemu2_pairwise_rmsd" or payload["schema_version"] != 1:
        raise BioEmu2MappingError("pairwise RMSD schema header mismatch")
    if payload["atom_selection"] != "CA" or payload["units"] != "angstrom":
        raise BioEmu2MappingError("pairwise RMSD must use atom_selection='CA' and units='angstrom'")
    cids = payload["candidate_ids"]
    if not isinstance(cids, list) or not cids or not all(isinstance(c, str) and c for c in cids):
        raise BioEmu2MappingError("pairwise RMSD candidate_ids must be a nonempty string list")
    if len(set(cids)) != len(cids):
        raise BioEmu2MappingError("pairwise RMSD candidate_ids contains duplicates")
    if expected_candidate_ids is not None and not set(cids).issubset(set(expected_candidate_ids)):
        raise BioEmu2MappingError("pairwise RMSD candidate_ids contains unknown candidates")
    dm = payload["distance_matrix"]
    n = len(cids)
    if not isinstance(dm, list) or len(dm) != n or any(not isinstance(row, list) or len(row) != n for row in dm):
        raise BioEmu2MappingError("pairwise RMSD distance_matrix must be square matching candidate_ids")
    for i in range(n):
        for j in range(n):
            val = dm[i][j]
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise BioEmu2MappingError(f"non-numeric pairwise RMSD entry at [{i}][{j}]")
            fval = float(val)
            if not math.isfinite(fval) or fval < 0.0:
                raise BioEmu2MappingError(f"invalid pairwise RMSD entry at [{i}][{j}]: {fval}")
            if i == j and fval != 0.0:
                raise BioEmu2MappingError(f"pairwise RMSD diagonal [{i}][{i}] must be 0.0, got {fval}")
            other = float(dm[j][i])
            if not math.isclose(fval, other, rel_tol=0.0, abs_tol=1e-9):
                raise BioEmu2MappingError(f"pairwise RMSD matrix is asymmetric at [{i}][{j}]: {fval} != {other}")


def validate_rollout_rmsd_payload(
    payload: Mapping[str, Any],
    *,
    expected_candidate_ids: Sequence[str] | None = None,
    expected_lag_time_ns: float | None = None,
    expected_rollout_steps: int | None = None,
) -> None:
    """Validate raw deterministic CA-RMSD-to-x0 rollout payload (zero statistics)."""
    if not isinstance(payload, Mapping):
        raise BioEmu2MappingError("rollout RMSD payload must be an object")
    expected_keys = {
        "schema_name",
        "schema_version",
        "lag_time_ns",
        "atom_selection",
        "units",
        "time_units",
        "rollouts",
    }
    if set(payload.keys()) != expected_keys:
        raise BioEmu2MappingError(f"rollout RMSD payload has unexpected keys: {sorted(set(payload) ^ expected_keys)}")
    if payload["schema_name"] != "bioemu2_rollout_rmsd" or payload["schema_version"] != 1:
        raise BioEmu2MappingError("rollout RMSD schema header mismatch")
    if payload["atom_selection"] != "CA" or payload["units"] != "angstrom" or payload["time_units"] != "ns":
        raise BioEmu2MappingError("rollout RMSD must use atom_selection=CA, units=angstrom, time_units=ns")
    raw_lag = payload["lag_time_ns"]
    if isinstance(raw_lag, bool) or not isinstance(raw_lag, (int, float)):
        raise BioEmu2MappingError("rollout RMSD lag_time_ns must be a finite positive number")
    lag_time_ns = float(raw_lag)
    if not math.isfinite(lag_time_ns) or lag_time_ns <= 0.0 or lag_time_ns > 1_000_000.0:
        raise BioEmu2MappingError("rollout RMSD lag_time_ns must be in (0, 1000000]")
    if expected_lag_time_ns is not None and not math.isclose(lag_time_ns, float(expected_lag_time_ns), rel_tol=0.0, abs_tol=1e-9):
        raise BioEmu2MappingError("rollout RMSD lag_time_ns disagrees with request settings")
    rollouts = payload["rollouts"]
    if not isinstance(rollouts, list) or not rollouts:
        raise BioEmu2MappingError("rollout RMSD rollouts must be a nonempty list")
    entry_keys = {
        "rollout_id",
        "target_id",
        "x0_index",
        "x0_source_sha256",
        "x0_candidate_id",
        "ordered_seed",
        "sample_index",
        "candidate_ids",
        "step_indices",
        "time_ns",
        "rmsd_to_x0_angstrom",
    }
    expected_cid_set = set(expected_candidate_ids) if expected_candidate_ids is not None else None
    seen_rollout_ids: set[str] = set()
    seen_candidate_ids: set[str] = set()
    for r_idx, entry in enumerate(rollouts):
        if not isinstance(entry, Mapping):
            raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}] must be an object")
        if set(entry.keys()) != entry_keys:
            raise BioEmu2MappingError(
                f"rollout RMSD rollouts[{r_idx}] has unexpected keys: {sorted(set(entry) ^ entry_keys)}"
            )
        rid = entry["rollout_id"]
        if not isinstance(rid, str) or not rid.strip():
            raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}].rollout_id must be a non-empty string")
        if rid in seen_rollout_ids:
            raise BioEmu2MappingError(f"duplicate rollout_id in rollout RMSD payload: {rid!r}")
        seen_rollout_ids.add(rid)
        target_id = entry["target_id"]
        if not isinstance(target_id, str) or not target_id:
            raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}].target_id must be a non-empty string")
        x0_index = entry["x0_index"]
        if type(x0_index) is not int or x0_index < 0 or x0_index >= 64:
            raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}].x0_index is invalid")
        x0_sha = entry["x0_source_sha256"]
        if not isinstance(x0_sha, str) or not SHA256_RE.fullmatch(x0_sha):
            raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}].x0_source_sha256 must be a 64-hex sha256")
        x0_cid = entry["x0_candidate_id"]
        if x0_cid is not None and (not isinstance(x0_cid, str) or not x0_cid.strip()):
            raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}].x0_candidate_id must be null or non-empty string")
        seed = entry["ordered_seed"]
        if type(seed) is not int or seed < -(2**31) or seed > 2**31 - 1:
            raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}].ordered_seed must be a signed 32-bit int")
        sample_idx = entry["sample_index"]
        if type(sample_idx) is not int or sample_idx < 0:
            raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}].sample_index must be a non-negative int")
        cids = entry["candidate_ids"]
        steps = entry["step_indices"]
        times = entry["time_ns"]
        rmsds = entry["rmsd_to_x0_angstrom"]
        if not isinstance(cids, list) or not cids or not all(isinstance(c, str) and c for c in cids):
            raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}].candidate_ids must be a nonempty string list")
        n_frames = len(cids)
        if expected_rollout_steps is not None and n_frames != expected_rollout_steps + 1:
            raise BioEmu2MappingError(
                f"rollout RMSD rollouts[{r_idx}] length {n_frames} != expected rollout_steps + 1 ({expected_rollout_steps + 1})"
            )
        if not isinstance(steps, list) or len(steps) != n_frames:
            raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}].step_indices length mismatch")
        if not isinstance(times, list) or len(times) != n_frames:
            raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}].time_ns length mismatch")
        if not isinstance(rmsds, list) or len(rmsds) != n_frames:
            raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}].rmsd_to_x0_angstrom length mismatch")
        for cid in cids:
            if cid in seen_candidate_ids:
                raise BioEmu2MappingError(f"duplicate candidate_id in rollout RMSD payload: {cid!r}")
            if expected_cid_set is not None and cid not in expected_cid_set:
                raise BioEmu2MappingError(f"rollout RMSD references unknown candidate_id: {cid!r}")
            seen_candidate_ids.add(cid)
        for k in range(n_frames):
            if type(steps[k]) is not int or steps[k] != k:
                raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}].step_indices[{k}] must equal {k}")
            raw_t = times[k]
            if isinstance(raw_t, bool) or not isinstance(raw_t, (int, float)):
                raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}].time_ns[{k}] must be numeric")
            ft = float(raw_t)
            expected_t = round(k * lag_time_ns, 9)
            if not math.isfinite(ft) or not math.isclose(ft, expected_t, rel_tol=0.0, abs_tol=1e-9):
                raise BioEmu2MappingError(
                    f"rollout RMSD rollouts[{r_idx}].time_ns[{k}] ({ft}) != expected ({expected_t})"
                )
            raw_r = rmsds[k]
            if isinstance(raw_r, bool) or not isinstance(raw_r, (int, float)):
                raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}].rmsd_to_x0_angstrom[{k}] must be numeric")
            fr = float(raw_r)
            if not math.isfinite(fr) or fr < 0.0:
                raise BioEmu2MappingError(f"rollout RMSD rollouts[{r_idx}].rmsd_to_x0_angstrom[{k}] invalid: {fr}")
            if k == 0 and fr != 0.0:
                raise BioEmu2MappingError(
                    f"rollout RMSD rollouts[{r_idx}].rmsd_to_x0_angstrom[0] must be 0.0, got {fr}"
                )


def _read_coordinate_ledger(path: Path) -> list[dict[str, Any]]:
    try:
        raw_text = _read_stable_bytes(path).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BioEmu2MappingError("BioEmu2 coordinate ledger is not UTF-8") from exc
    records: list[dict[str, Any]] = []
    for lineno, line in enumerate(raw_text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise BioEmu2MappingError(f"invalid coordinate ledger JSON on line {lineno}") from exc
        if not isinstance(row, dict):
            raise BioEmu2MappingError(f"coordinate ledger line {lineno} must be an object")
        records.append(row)
    return records


def _load_run_physicality_records(path: Path) -> list[dict[str, Any]]:
    try:
        raw = json.loads(_read_stable_bytes(path).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BioEmu2MappingError(f"invalid physicality.json at {path}: {exc}") from exc
    if not isinstance(raw, list):
        raise BioEmu2MappingError(f"physicality.json must be a JSON array: {path}")
    parsed: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw):
        if not isinstance(entry, Mapping):
            raise BioEmu2MappingError(f"physicality.json[{idx}] must be an object")
        frame = entry.get("frame")
        status = entry.get("status")
        reason = entry.get("reason")
        if type(frame) is not int or frame != idx:
            raise BioEmu2MappingError(f"physicality.json[{idx}] frame index mismatch: {frame!r}")
        if status not in BIOEMU2_PHYSICALITY_STATUSES:
            raise BioEmu2MappingError(f"physicality.json[{idx}] invalid status: {status!r}")
        if reason is not None and (not isinstance(reason, str) or not reason.strip()):
            raise BioEmu2MappingError(f"physicality.json[{idx}] invalid reason: {reason!r}")
        parsed.append({"frame": frame, "status": status, "reason": reason})
    return parsed


def _validate_colabfold_cuda_runtime_attestation(runtime: Mapping[str, Any]) -> None:
    if (
        runtime.get("schema_name") != "cm_bioemu2_runtime_attestation"
        or runtime.get("schema_version") != 1
        or runtime.get("status") != "observed_and_verified"
        or not is_colabfold_cuda_runtime(runtime)
    ):
        raise BioEmu2MappingError("colabfold_cuda BioEmu2 runtime attestation header is invalid")
    claimed_hash = runtime.get("attestation_sha256")
    if not isinstance(claimed_hash, str) or not SHA256_RE.fullmatch(claimed_hash):
        raise BioEmu2MappingError("colabfold_cuda BioEmu2 attestation_sha256 is malformed")
    without_hash = {k: v for k, v in runtime.items() if k != "attestation_sha256"}
    computed_hash = canonical_sha256(without_hash)
    if claimed_hash != computed_hash:
        raise BioEmu2MappingError(
            f"BioEmu2 runtime attestation_sha256 mismatch: expected {computed_hash}, observed {claimed_hash}"
        )
    validate_colabfold_cuda_build_provenance(runtime.get("build_provenance"))
    offline = runtime.get("offline_enforcement")
    if (
        not isinstance(offline, Mapping)
        or offline.get("hf_hub_offline") is not True
        or offline.get("transformers_offline") is not True
        or offline.get("network_guard_active") is not True
        or offline.get("blocked_network_attempts") != []
    ):
        raise BioEmu2MappingError("BioEmu2 colabfold_cuda runtime attestation failed offline enforcement check")
    checkpoint = runtime.get("checkpoint")
    if not isinstance(checkpoint, Mapping):
        raise BioEmu2MappingError("colabfold_cuda BioEmu2 runtime attestation missing checkpoint")
    ckpt_sha = checkpoint.get("sha256")
    ckpt_rel = checkpoint.get("relative_path")
    ckpt_bytes = checkpoint.get("bytes")
    if (
        not isinstance(ckpt_sha, str)
        or not SHA256_RE.fullmatch(ckpt_sha)
        or not isinstance(ckpt_rel, str)
        or not ckpt_rel.endswith(".bin.zst")
        or isinstance(ckpt_bytes, bool)
        or not isinstance(ckpt_bytes, int)
        or ckpt_bytes < 0
    ):
        raise BioEmu2MappingError("colabfold_cuda BioEmu2 checkpoint identity is malformed")
    _relative(ckpt_rel)
    if runtime.get("checkpoint_sha256") != ckpt_sha:
        raise BioEmu2MappingError("runtime attestation checkpoint_sha256 disagrees with checkpoint.sha256")
    image = runtime.get("runtime_image")
    if not isinstance(image, Mapping):
        raise BioEmu2MappingError("colabfold_cuda BioEmu2 runtime_image is malformed")
    img_sha = image.get("sha256")
    if not isinstance(img_sha, str) or not SHA256_RE.fullmatch(img_sha):
        raise BioEmu2MappingError("colabfold_cuda BioEmu2 runtime_image sha256 is malformed")
    if runtime.get("container_digest") != f"sha256:{img_sha}":
        raise BioEmu2MappingError("colabfold_cuda BioEmu2 container_digest disagrees with runtime_image.sha256")
    wrapper = runtime.get("executed_wrapper")
    if (
        not isinstance(wrapper, Mapping)
        or not isinstance(wrapper.get("sha256"), str)
        or not SHA256_RE.fullmatch(wrapper["sha256"])
        or isinstance(wrapper.get("bytes"), bool)
        or not isinstance(wrapper.get("bytes"), int)
        or wrapper["bytes"] < 0
    ):
        raise BioEmu2MappingError("colabfold_cuda BioEmu2 executed_wrapper identity is malformed")
    exec_snap = runtime.get("execution_snapshot")
    exec_receipt = exec_snap.get("receipt") if isinstance(exec_snap, Mapping) else None
    if (
        not isinstance(exec_receipt, Mapping)
        or exec_receipt.get("schema_name") != "cm_bioemu2_execution_snapshot"
        or exec_receipt.get("schema_version") != 1
        or exec_receipt.get("status") != "verified_before_execution"
        or str(exec_receipt.get("runtime_backend") or "").strip().lower() != "colabfold_cuda"
        or exec_receipt.get("checkpoint", {}).get("verified_snapshot", {}).get("logical_reference_only") is not True
        or exec_receipt.get("checkpoint", {}).get("verified_snapshot", {}).get("sha256") != ckpt_sha
    ):
        raise BioEmu2MappingError("colabfold_cuda BioEmu2 execution snapshot receipt is invalid or mismatched")
    if str(runtime.get("backend_commit") or "").lower() != COLABFOLD_CUDA_UPSTREAM_COMMIT:
        raise BioEmu2MappingError("colabfold_cuda BioEmu2 backend_commit mismatch")
    if not isinstance(runtime.get("backend_version"), str) or not runtime["backend_version"]:
        raise BioEmu2MappingError("colabfold_cuda BioEmu2 backend_version missing")
    if not isinstance(runtime.get("runtime_identity"), str) or not runtime["runtime_identity"]:
        raise BioEmu2MappingError("colabfold_cuda BioEmu2 runtime_identity missing")
    cmd = runtime.get("command")
    if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
        raise BioEmu2MappingError("colabfold_cuda BioEmu2 command must be a nonempty string list")


def _validate_runtime_attestation(runtime: Mapping[str, Any]) -> None:
    if is_colabfold_cuda_runtime(runtime):
        _validate_colabfold_cuda_runtime_attestation(runtime)
        return
    validate_bioemu2_schema("cm_bioemu2_runtime_attestation_v1", runtime)
    claimed_hash = runtime.get("attestation_sha256")
    without_hash = {k: v for k, v in runtime.items() if k != "attestation_sha256"}
    computed_hash = canonical_sha256(without_hash)
    if claimed_hash != computed_hash:
        raise BioEmu2MappingError(
            f"BioEmu2 runtime attestation_sha256 mismatch: expected {computed_hash}, observed {claimed_hash}"
        )
    offline = runtime.get("offline_enforcement")
    if (
        not isinstance(offline, Mapping)
        or offline.get("hf_hub_offline") is not True
        or offline.get("transformers_offline") is not True
        or offline.get("network_guard_active") is not True
        or offline.get("blocked_network_attempts") != []
    ):
        raise BioEmu2MappingError("BioEmu2 runtime attestation failed offline enforcement check")
    if runtime.get("checkpoint", {}).get("sha256") != runtime.get("checkpoint_sha256"):
        raise BioEmu2MappingError("runtime attestation checkpoint_sha256 disagrees with checkpoint.sha256")
    if runtime.get("config", {}).get("sha256") != runtime.get("config_sha256"):
        raise BioEmu2MappingError("runtime attestation config_sha256 disagrees with config.sha256")
    exec_snap = runtime.get("execution_snapshot", {}).get("receipt", {})
    validate_bioemu2_schema("cm_bioemu2_execution_snapshot_v1", exec_snap)
    if exec_snap.get("checkpoint", {}).get("verified_snapshot", {}).get("logical_reference_only") is not True:
        raise BioEmu2MappingError("execution snapshot must use logical_reference_only=True for checkpoint")
    if exec_snap.get("checkpoint", {}).get("verified_snapshot", {}).get("sha256") != runtime.get("checkpoint_sha256"):
        raise BioEmu2MappingError("execution snapshot checkpoint digest differs from runtime attestation")


def finalize_bioemu2_ensemble(
    request: Mapping[str, Any],
    snapshots: Sequence[Mapping[str, Any]],
    native_root: Path,
    output_dir: Path,
    runtime_attestation: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Verify every BioEmu2 frame, physicality record, raw artifact, and publish canonical_bioemu2."""
    if request.get("backend") != BIOEMU2_BACKEND:
        raise BioEmu2MappingError(f"expected backend {BIOEMU2_BACKEND!r}, got {request.get('backend')!r}")
    if not isinstance(snapshots, Sequence) or not snapshots:
        raise BioEmu2MappingError("complex snapshots list is empty")
    for snap in snapshots:
        _validate_snapshot_structure(snap)
    try:
        bioemu2_settings = normalize_cm_bioemu2_settings(request.get("bioemu2"))
        expected = build_bioemu2_coordinates(
            request["targets"],
            request["ordered_seeds"],
            int(request["samples_per_seed"]),
            bioemu2_settings=bioemu2_settings,
        )
    except (BioEmu2ContractError, KeyError, TypeError, ValueError) as exc:
        raise BioEmu2MappingError(str(exc)) from exc

    is_propagation = is_bioemu2_propagation_settings(bioemu2_settings)
    propagation_cfg = bioemu2_settings["propagation"] if is_propagation else None
    propagation_mode = str(propagation_cfg["propagation_mode"]) if propagation_cfg is not None else None

    is_cf_cuda = is_colabfold_cuda_runtime(runtime_attestation)
    _validate_runtime_attestation(runtime_attestation)
    if is_cf_cuda:
        phys_mode_norm = str(bioemu2_settings.get("physicality_filter_mode") or "").strip().lower()
        if phys_mode_norm not in {"no_filter", "none", "off", "disabled", ""}:
            raise BioEmu2MappingError(
                f"colabfold_cuda BioEmu2 fast path requires physicality_filter_mode='no_filter'/'none', got {phys_mode_norm!r}"
            )
    if is_propagation:
        assert propagation_cfg is not None
        exec_snap_receipt = runtime_attestation.get("execution_snapshot", {}).get("receipt", {})
        x0_plan = exec_snap_receipt.get("x0_plan")
        if not isinstance(x0_plan, Mapping):
            raise BioEmu2MappingError("propagation execution snapshot receipt is missing x0_plan")
        plan_sources = x0_plan.get("sources")
        req_x0_sources = propagation_cfg["x0_sources"]
        if (
            x0_plan.get("propagation_mode") != propagation_mode
            or not math.isclose(float(x0_plan.get("lag_time_ns", -1.0)), float(propagation_cfg["lag_time_ns"]), rel_tol=0.0, abs_tol=1e-9)
            or x0_plan.get("rollout_steps") != propagation_cfg["rollout_steps"]
            or not isinstance(plan_sources, list)
            or len(plan_sources) != len(req_x0_sources)
        ):
            raise BioEmu2MappingError("execution snapshot x0_plan disagrees with request propagation settings")
        for req_x0, plan_x0 in zip(req_x0_sources, plan_sources, strict=True):
            if (
                plan_x0.get("x0_index") != req_x0["x0_index"]
                or plan_x0.get("source_id") != req_x0["source_id"]
                or plan_x0.get("expected_sha256") != req_x0["content_sha256"]
                or plan_x0.get("verified_snapshot", {}).get("sha256") != req_x0["content_sha256"]
                or plan_x0.get("x0_candidate_id") != req_x0.get("x0_candidate_id")
                or plan_x0.get("x0_source_request_id") != req_x0.get("x0_source_request_id")
                or plan_x0.get("label") != req_x0.get("label")
            ):
                raise BioEmu2MappingError(
                    f"execution snapshot x0_plan entry {req_x0['x0_index']} disagrees with request x0_sources"
                )
    root = native_root.resolve(strict=True)
    output = output_dir.resolve()
    if output.exists():
        raise BioEmu2MappingError(f"canonical BioEmu2 output already exists: {output}")

    ledger_path = root / "cm_bioemu2_coordinate_ledger_v1.jsonl"
    records = _read_coordinate_ledger(ledger_path)
    by_coordinate: dict[bytes, dict[str, Any]] = {}
    for row in records:
        coords = normalize_bioemu2_coordinates(row.get("coordinates", {}))
        key = canonical_json_bytes(coords)
        if key in by_coordinate:
            raise BioEmu2MappingError("duplicate BioEmu2 coordinate in ledger")
        by_coordinate[key] = row
    expected_keys = {canonical_json_bytes(item) for item in expected}
    if set(by_coordinate) != expected_keys:
        raise BioEmu2MappingError("observed BioEmu2 coordinates do not equal the request plan")

    phys_cache: dict[str, list[dict[str, Any]]] = {}
    runtime_digest = canonical_sha256(runtime_attestation)
    candidates: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    referenced: set[str] = set()
    expected_run_dirs: set[str] = set()
    finite_run_dirs: set[str] = set()
    omissions: list[str] = []
    warnings: list[str] = []

    for coords in expected:
        row = by_coordinate[canonical_json_bytes(coords)]
        stable_id = bioemu2_candidate_id(coords)
        if row.get("candidate_id") and row.get("candidate_id") != stable_id:
            raise BioEmu2MappingError("ledger candidate_id disagrees with deterministic coordinate identity")

        try:
            physicality = normalize_candidate_physicality(row.get("physicality"))
        except BioEmu2ContractError as exc:
            raise BioEmu2MappingError(f"invalid physicality record for {stable_id}: {exc}") from exc

        run_dir_rel = _relative(row.get("run_dir"))
        expected_run_dirs.add(run_dir_rel)
        frame_idx = int(coords["step_index"]) if propagation_mode == "rollout" else int(coords["sample_index"])
        if row.get("frame_index") is not None and row.get("frame_index") != frame_idx:
            raise BioEmu2MappingError(f"ledger frame_index disagrees with coordinate frame {frame_idx} for {stable_id}")
        phys_rel = f"{run_dir_rel}/physicality.json"
        phys_candidate_path = root / Path(*PurePosixPath(phys_rel).parts)
        if is_cf_cuda and not phys_candidate_path.exists():
            if (
                physicality["status"] != "not_checked"
                or physicality["checked"] is not False
                or physicality["reason"] is not None
            ):
                raise BioEmu2MappingError(
                    f"colabfold_cuda candidate without physicality.json must report status='not_checked', checked=False for {stable_id}"
                )
        else:
            if phys_rel not in phys_cache:
                phys_cache[phys_rel] = _load_run_physicality_records(_native_file(root, phys_rel))
            run_phys = phys_cache[phys_rel]
            if frame_idx >= len(run_phys):
                raise BioEmu2MappingError(f"physicality.json missing frame {frame_idx} for {stable_id}")
            raw_entry = run_phys[frame_idx]
            if raw_entry["status"] != physicality["status"] or raw_entry["reason"] != physicality["reason"]:
                raise BioEmu2MappingError(
                    f"candidate physicality metadata disagrees with raw physicality.json for {stable_id}"
                )
            expected_checked = physicality["status"] != "not_checked"
            if physicality["checked"] != expected_checked:
                raise BioEmu2MappingError(
                    f"candidate physicality.checked disagrees with status {physicality['status']!r} for {stable_id}"
                )

        artifacts = row.get("artifacts")
        if row.get("nonfinite_omitted") is True:
            if physicality["status"] != "rejected" or not physicality["reason"]:
                raise BioEmu2MappingError(
                    f"nonfinite_omitted frame {stable_id} must carry physicality.status='rejected' with a non-empty reason"
                )
            if artifacts not in ([], None):
                raise BioEmu2MappingError(
                    f"nonfinite_omitted frame {stable_id} must not fabricate structure artifacts"
                )
            omissions.append(
                f"{BIOEMU2_NONFINITE_OMISSION_PREFIX}{stable_id}:frame={frame_idx}:reason={physicality['reason']}"
            )
            warnings.append(
                f"Candidate {stable_id} (frame {frame_idx}) contained non-finite coordinates ({physicality['reason']}); preserved rejection metadata without fabricating coordinates."
            )
            continue

        finite_run_dirs.add(run_dir_rel)
        if not isinstance(artifacts, list) or not artifacts:
            raise BioEmu2MappingError(f"coordinate ledger row has no artifacts for {stable_id}")
        allowed_struct_roles = {"authoritative_cif", "authoritative_pdb"} if is_cf_cuda else {"authoritative_cif"}
        cif_entries = [item for item in artifacts if isinstance(item, Mapping) and item.get("semantic_role") in allowed_struct_roles]
        if len(cif_entries) != 1:
            raise BioEmu2MappingError(f"expected exactly one authoritative structure artifact for {stable_id}")
        cif_item = cif_entries[0]
        cif_rel = _relative(cif_item.get("relative_path"))
        if cif_rel in referenced:
            raise BioEmu2MappingError(f"candidate artifact shared by multiple coordinates: {cif_rel}")
        referenced.add(cif_rel)
        cif_path = _native_file(root, cif_rel)
        if not is_cf_cuda and cif_path.suffix.lower() == ".pdb":
            raise BioEmu2MappingError(f"PyTorch BioEmu2 requires mmCIF authoritative frame, got {cif_rel}")
        cif_sha, cif_bytes, _ = measure_pinned_file(cif_path)
        if cif_sha != cif_item.get("sha256") or cif_bytes != cif_item.get("bytes"):
            raise BioEmu2MappingError(f"ledger authoritative_cif byte identity mismatch for {stable_id}")
        struct_media_type = "chemical/x-pdb" if cif_path.suffix.lower() == ".pdb" else "chemical/x-mmcif"

        files.append(
            {
                "relative_path": cif_rel,
                "sha256": cif_sha,
                "bytes": cif_bytes,
                "media_type": struct_media_type,
                "semantic_role": "authoritative_cif",
                "candidate_id": stable_id,
                "backend_coordinates": coords,
                "provenance_sha256": runtime_digest,
                "related_paths": [],
            }
        )
        candidates.append(
            {
                "candidate_id": stable_id,
                "backend_coordinates": coords,
                "authoritative_structure_path": cif_rel,
                "authoritative_structure_sha256": cif_sha,
                "sidecar_paths": [],
                "physicality": physicality,
            }
        )

    if not candidates:
        raise BioEmu2MappingError("BioEmu2 produced zero finite candidate structures; cannot publish an empty ensemble")

    # Verify every raw per-run upstream artifact exists (PyTorch mode requires topology.cif/xtc/physicality.json/system.yaml;
    # colabfold_cuda writes PDB frames directly without samples.xtc/physicality.json when physicality filtering is disabled).
    if not is_cf_cuda:
        xtc_filename = "rollout.xtc" if propagation_mode == "rollout" else "samples.xtc"
        for run_dir_rel in sorted(expected_run_dirs):
            req_names = ("topology.cif", xtc_filename, "physicality.json", "system.yaml") if run_dir_rel in finite_run_dirs else ("physicality.json", "system.yaml")
            for req_name in req_names:
                rel = f"{run_dir_rel}/{req_name}"
                target_file = _native_file(root, rel)
                if not target_file.is_file():
                    raise BioEmu2MappingError(f"missing raw upstream BioEmu2 artifact: {rel}")
    else:
        for run_dir_rel in sorted(expected_run_dirs):
            run_dir_path = root / Path(*PurePosixPath(run_dir_rel).parts)
            if not run_dir_path.is_dir() or run_dir_path.is_symlink():
                raise BioEmu2MappingError(f"missing colabfold_cuda BioEmu2 run directory: {run_dir_rel}")

    # Verify optional pairwise CA-RMSD matrix when present
    rmsd_path = root / BIOEMU2_PAIRWISE_RMSD_FILENAME
    if rmsd_path.is_file():
        try:
            rmsd_payload = json.loads(_read_stable_bytes(rmsd_path).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BioEmu2MappingError(f"invalid {BIOEMU2_PAIRWISE_RMSD_FILENAME}: {exc}") from exc
        validate_pairwise_rmsd_payload(rmsd_payload, [c["candidate_id"] for c in candidates])

    # Verify raw deterministic CA-RMSD-to-x0 rollout payload in rollout mode
    rollout_rmsd_path = root / BIOEMU2_ROLLOUT_RMSD_FILENAME
    if propagation_mode == "rollout":
        assert propagation_cfg is not None
        has_protein = any(
            str(ent.get("entity_type") or "") == "protein"
            for snap in snapshots
            for ent in (snap.get("entities") or [])
            if isinstance(ent, Mapping)
        )
        expected_rollout_cids_all: dict[tuple[str, int, int, int, str, str | None], list[str]] = {}
        for cand in candidates:
            cc = cand["backend_coordinates"]
            rkey = (
                str(cc["target_id"]),
                int(cc["x0_index"]),
                int(cc["ordered_seed"]),
                int(cc["sample_index"]),
                str(cc["x0_source_sha256"]),
                cc.get("x0_candidate_id"),
            )
            expected_rollout_cids_all.setdefault(rkey, []).append(str(cand["candidate_id"]))
        full_len = int(propagation_cfg["rollout_steps"]) + 1
        expected_rollout_cids = {
            rkey: cids for rkey, cids in expected_rollout_cids_all.items() if len(cids) == full_len
        }
        if rollout_rmsd_path.is_file():
            try:
                rollout_rmsd_payload = json.loads(_read_stable_bytes(rollout_rmsd_path).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise BioEmu2MappingError(f"invalid {BIOEMU2_ROLLOUT_RMSD_FILENAME}: {exc}") from exc
            validate_rollout_rmsd_payload(
                rollout_rmsd_payload,
                expected_candidate_ids=[c["candidate_id"] for c in candidates],
                expected_lag_time_ns=float(propagation_cfg["lag_time_ns"]),
                expected_rollout_steps=int(propagation_cfg["rollout_steps"]),
            )
            observed_rollout_cids: dict[tuple[str, int, int, int, str, str | None], list[str]] = {}
            for r_entry in rollout_rmsd_payload["rollouts"]:
                rkey = (
                    str(r_entry["target_id"]),
                    int(r_entry["x0_index"]),
                    int(r_entry["ordered_seed"]),
                    int(r_entry["sample_index"]),
                    str(r_entry["x0_source_sha256"]),
                    r_entry.get("x0_candidate_id"),
                )
                observed_rollout_cids[rkey] = list(r_entry["candidate_ids"])
            if observed_rollout_cids != expected_rollout_cids:
                raise BioEmu2MappingError(
                    f"{BIOEMU2_ROLLOUT_RMSD_FILENAME} rollout candidate sequences disagree with expected coordinates"
                )
        elif has_protein and expected_rollout_cids:
            raise BioEmu2MappingError(
                f"missing required {BIOEMU2_ROLLOUT_RMSD_FILENAME} for protein rollout propagation run"
            )
    elif rollout_rmsd_path.is_file():
        raise BioEmu2MappingError(f"unexpected {BIOEMU2_ROLLOUT_RMSD_FILENAME} in non-rollout BioEmu2 run")

    mandatory_globals = runtime_attestation.get("global_artifacts")
    if not isinstance(mandatory_globals, list):
        raise BioEmu2MappingError("runtime attestation global_artifacts must be a list")
    observed_global_roles = {item.get("semantic_role") for item in mandatory_globals if isinstance(item, Mapping)}
    missing_roles = _BIOEMU2_REQUIRED_GLOBAL_ROLES - observed_global_roles
    if missing_roles:
        raise BioEmu2MappingError(f"BioEmu2 global artifact roles incomplete: missing {sorted(missing_roles)}")

    for item in mandatory_globals:
        role = str(item.get("semantic_role") or "")
        if role not in _BIOEMU2_ALLOWED_GLOBAL_ROLES:
            raise BioEmu2MappingError(f"unsupported BioEmu2 global semantic_role: {role!r}")
        rel = _relative(item.get("relative_path"))
        if rel in referenced:
            raise BioEmu2MappingError(f"duplicate global artifact path: {rel}")
        referenced.add(rel)
        artifact = _native_file(root, rel)
        digest, size, _ = measure_pinned_file(artifact)
        files.append(
            {
                "relative_path": rel,
                "sha256": digest,
                "bytes": size,
                "media_type": mimetypes.guess_type(artifact.name)[0] or "application/octet-stream",
                "semantic_role": role,
                "candidate_id": None,
                "backend_coordinates": None,
                "provenance_sha256": runtime_digest,
                "related_paths": [],
            }
        )

    observed_native = _observed_native_files(root)
    if referenced - observed_native:
        raise BioEmu2MappingError(
            f"native BioEmu2 tree is missing declared files: {sorted(referenced - observed_native)}"
        )
    for rel in sorted(observed_native - referenced):
        artifact = _native_file(root, rel)
        referenced.add(rel)
        digest, size, _ = measure_pinned_file(artifact)
        suffix = artifact.suffix.lower()
        if (
            artifact.name in {BIOEMU2_PAIRWISE_RMSD_FILENAME, BIOEMU2_ROLLOUT_RMSD_FILENAME, "physicality.json"}
            or artifact.name.endswith(("_confidences.json", "_summary_confidences.json"))
        ):
            role = "optional_analytics"
        elif artifact.name == "system.yaml":
            role = "runtime_input"
        elif suffix in {".xtc", ".cif", ".mmcif", ".pdb"}:
            role = "native_state"
        elif suffix == ".a3m":
            role = "msa_record"
        elif suffix == ".log":
            role = "log"
        else:
            role = "preprocess"
        media_type = (
            "chemical/x-pdb" if suffix == ".pdb" else
            "chemical/x-mmcif" if suffix in {".cif", ".mmcif"} else
            "application/yaml" if suffix in {".yaml", ".yml"} else
            "application/json" if suffix == ".json" else
            mimetypes.guess_type(artifact.name)[0] or "application/octet-stream"
        )
        files.append(
            {
                "relative_path": rel,
                "sha256": digest,
                "bytes": size,
                "media_type": media_type,
                "semantic_role": role,
                "candidate_id": None,
                "backend_coordinates": None,
                "provenance_sha256": runtime_digest,
                "related_paths": [],
            }
        )

    for item in files:
        item["relative_path"] = f"native/{item['relative_path']}"
        item["related_paths"] = [f"native/{path}" for path in item["related_paths"]]
    attestation_entries = [item for item in files if item["semantic_role"] == "runtime_attestation"]
    if len(attestation_entries) != 1:
        raise BioEmu2MappingError("BioEmu2 runtime attestation artifact must be unique")
    runtime_attestation_file_sha256 = attestation_entries[0]["sha256"]

    for candidate in candidates:
        candidate["authoritative_structure_path"] = f"native/{candidate['authoritative_structure_path']}"
        candidate["sidecar_paths"] = [f"native/{path}" for path in candidate["sidecar_paths"]]

    settings_sha256 = canonical_sha256(bioemu2_settings)
    native_manifest = {
        "schema_name": "cm_native_artifacts",
        "schema_version": 1,
        "request_id": request["request_id"],
        "backend": BIOEMU2_BACKEND,
        "settings_sha256": settings_sha256,
        "files": files,
    }
    snapshot_sha256 = canonical_sha256(list(snapshots))
    feature_policy = dict(request["feature_policy"])
    feature_sha256 = canonical_sha256(feature_policy)
    resume_descriptor = {
        "request_sha256": request["request_sha256"],
        "source_snapshot_sha256": snapshot_sha256,
        "complex_snapshot_sha256": snapshot_sha256,
        "backend": BIOEMU2_BACKEND,
        "backend_version": str(runtime_attestation["backend_version"]),
        "backend_commit": str(runtime_attestation["backend_commit"]),
        "runtime_identity": str(runtime_attestation["runtime_identity"]),
        "container_digest": str(runtime_attestation["container_digest"]),
        "model_id": str(runtime_attestation.get("model_id") or BIOEMU2_MODEL_ID),
        "checkpoint_sha256": str(runtime_attestation["checkpoint_sha256"]),
        "feature_policy": feature_policy,
        "feature_policy_sha256": feature_sha256,
        "ordered_seeds": [int(seed) for seed in request["ordered_seeds"]],
        "samples_per_seed": int(request["samples_per_seed"]),
        "coordinate_plan": expected,
        "expected_candidate_cardinality": len(expected),
        "expected_manifest_schema": "cm_ensemble",
        "expected_manifest_version": 1,
        "required_artifact_roles": sorted(_BIOEMU2_REQUIRED_GLOBAL_ROLES | {"authoritative_cif"}),
        "expected_manifest_contract_sha256": canonical_sha256({"schema": "cm_ensemble", "version": 1}),
        "settings_runtime_policy_sha256": settings_sha256,
    }
    resume_key = canonical_sha256(resume_descriptor)
    native_hash = canonical_sha256(native_manifest)
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    ensemble_manifest = {
        "schema_name": "cm_ensemble",
        "schema_version": 1,
        "request_id": request["request_id"],
        "request_sha256": request["request_sha256"],
        "source_snapshot_sha256": snapshot_sha256,
        "backend": BIOEMU2_BACKEND,
        "runtime_identity": str(runtime_attestation["runtime_identity"]),
        "container_digest": str(runtime_attestation["container_digest"]),
        "checkpoint_sha256": str(runtime_attestation["checkpoint_sha256"]),
        "runtime_attestation_sha256": runtime_attestation_file_sha256,
        "feature_policy_sha256": feature_sha256,
        "expected_cardinality": len(expected),
        "expected_coordinates": expected,
        "candidates": candidates,
        "native_manifest_path": "cm_native_artifacts_v1.json",
        "native_manifest_sha256": native_hash,
        "warnings": warnings,
        "omissions": omissions,
        "terminal_status": "complete",
        "started_at": str(runtime_attestation.get("started_at") or now),
        "completed_at": str(runtime_attestation.get("completed_at") or now),
        "command": list(runtime_attestation["command"]),
        "resume_key": resume_key,
        "resumable": True,
        "resume_descriptor": resume_descriptor,
    }
    if is_propagation:
        assert propagation_cfg is not None
        ensemble_manifest["sampling_kind"] = "propagation"
        ensemble_manifest["propagation"] = _public_propagation_summary(propagation_cfg)

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=output.parent))
    try:
        shutil.copytree(root, temporary / "native", copy_function=shutil.copy2)
        _atomic_json(temporary / "cm_native_artifacts_v1.json", native_manifest)
        _atomic_json(temporary / "cm_ensemble_v1.json", ensemble_manifest)
        _atomic_json(temporary / "cm_bioemu2_runtime_attestation_v1.json", runtime_attestation)
        _atomic_json(temporary / "cm_complex_snapshots_v1.json", list(snapshots))
        os.replace(temporary, output)
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    return native_manifest, ensemble_manifest
