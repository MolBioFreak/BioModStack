"""Lossless OpenDDE v2 request conversion, ledger emission, attestation, and finalization."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import mimetypes
import os
import gzip
import shutil
import stat
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence

from .contracts import (
    ContractValidationError,
    ResumeDescriptor,
    SHA256_RE,
    candidate_id,
    canonical_json_bytes,
    canonical_sha256,
    validate_complex_case,
    validate_schema,
)


OPENDDE_V2_CHECKPOINT_NAME = "opendde_v2"
OPENDDE_V2_CHECKPOINT_REL = "checkpoint/opendde_v2.pt"
OPENDDE_V2_CHECKPOINT_SHA256 = "7befb64c6007abc3c76bad105e9bb9ab44130eab937e82b85d4f65d4662fe492"
OPENDDE_UPSTREAM_COMMIT = "19bd569566c62e19879f1fd7cf77b55490336b69"
OPENDDE_KERNEL_COMMIT = "badbf50812aabb98b92ad6efd80d4df21275a0b3fce3a18cc5b24ff0c9c68b2f"
OPENDDE_WEIGHTS_LICENSE = "OpenDDE-v2 Community License"
OPENDDE_CODE_LICENSE = "Apache-2.0"
COLABFOLD_CUDA_UPSTREAM_COMMIT = "b3b5187eb624132aa8ab1593cad1dd4793c9d7d9"
COLABFOLD_CUDA_PATCH_SET_SHA256 = "b0beef8af34d9975c4a3e6e8da8036f9febaaedebb7a7103df5ded7f21fbb150"
COLABFOLD_CUDA_OPENDDE_BLOB_RELPATH = "af3am-opendde_v2/opendde_v2.int8.bin.zst"


def is_colabfold_cuda_runtime(runtime: Mapping[str, Any]) -> bool:
    return str(runtime.get("runtime_backend") or "").strip().lower() == "colabfold_cuda"


def validate_colabfold_cuda_build_provenance(prov: Any) -> None:
    if not isinstance(prov, Mapping):
        raise OpenDDEMappingError("colabfold_cuda build_provenance must be an object")
    if prov.get("schema") != "bms.colabfold_cuda.build_provenance.v1":
        raise OpenDDEMappingError(f"unexpected colabfold_cuda provenance schema: {prov.get('schema')!r}")
    if str(prov.get("upstream_commit") or "").lower() != COLABFOLD_CUDA_UPSTREAM_COMMIT:
        raise OpenDDEMappingError("colabfold_cuda BUILD_PROVENANCE upstream_commit mismatch")
    mod = prov.get("upstream_modified")
    if mod is True:
        if str(prov.get("bms_patch_set_sha256") or "").lower() != COLABFOLD_CUDA_PATCH_SET_SHA256:
            raise OpenDDEMappingError("colabfold_cuda BUILD_PROVENANCE requires upstream_modified=False or pinned bms_patch_set_sha256")
    elif mod is not False:
        raise OpenDDEMappingError("colabfold_cuda BUILD_PROVENANCE requires upstream_modified=False or pinned bms_patch_set_sha256")
    binaries = prov.get("binary_sha256")
    if not isinstance(binaries, Mapping):
        raise OpenDDEMappingError("colabfold_cuda BUILD_PROVENANCE missing binary_sha256 map")
    for req_bin in ("cf-af3", "featurise"):
        digest = binaries.get(req_bin)
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
            raise OpenDDEMappingError(f"colabfold_cuda BUILD_PROVENANCE missing valid digest for {req_bin}")


class OpenDDEMappingError(ValueError):
    """Complete-complex OpenDDE v2 conversion, attestation, or finalization failed closed."""


_ENTITY_KEYS = {
    "protein": "proteinChain",
    "dna": "dnaSequence",
    "rna": "rnaSequence",
    "ligand_ccd": "ligand",
    "ligand_smiles": "ligand",
    "ion": "ion",
}
_OPENDDE_RUNTIME_GLOBAL_ROLES = {
    "runtime_input", "feature_policy", "log", "runtime_config", "composition_audit",
    "coordinate_ledger", "coordinate_context", "preprocessing_record", "msa_record",
    "template_record", "runtime_attestation", "runtime_image_receipt",
    "execution_snapshot_receipt",
}


def _load_repo_script(script_name: str):
    scripts_dir = Path(__file__).resolve().parents[4] / "scripts"
    script_path = scripts_dir / script_name
    spec = importlib.util.spec_from_file_location(f"bms_cm_{script_path.stem}", script_path)
    if spec is None or spec.loader is None:
        raise OpenDDEMappingError(f"cannot load script module: {script_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _open_pinned_file(path: Path) -> tuple[int, int, str, os.stat_result, os.stat_result]:
    """Open one native file without following a swapped directory component."""

    absolute = Path(os.path.abspath(path))
    parts = absolute.parts
    if len(parts) < 2 or parts[0] != os.sep:
        raise OpenDDEMappingError(f"native artifact path is not absolute: {path}")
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


def _same_file_identity(left: os.stat_result, right: os.stat_result) -> bool:
    return all(
        getattr(left, field) == getattr(right, field)
        for field in ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
    )


def _stable_file_measurement(path: Path) -> tuple[str, int]:
    try:
        file_fd, parent_fd, leaf, before, path_before = _open_pinned_file(path)
    except OSError as exc:
        raise OpenDDEMappingError(f"native artifact is unavailable: {path}") from exc
    try:
        if not stat.S_ISREG(before.st_mode):
            raise OpenDDEMappingError(f"native artifact is not a regular file: {path}")
        digest = hashlib.sha256()
        size = 0
        while True:
            chunk = os.read(file_fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
        after = os.fstat(file_fd)
        path_after = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
        visible_after = os.lstat(path)
        if (
            not _same_file_identity(before, after)
            or not _same_file_identity(path_before, path_after)
            or not _same_file_identity(before, visible_after)
        ):
            raise OpenDDEMappingError(f"native artifact path or bytes changed during measurement: {path}")
        if size != before.st_size:
            raise OpenDDEMappingError(f"native artifact size changed during measurement: {path}")
        return digest.hexdigest(), size
    finally:
        os.close(file_fd)
        os.close(parent_fd)


def _stable_file_bytes(path: Path) -> bytes:
    try:
        file_fd, parent_fd, leaf, before, path_before = _open_pinned_file(path)
    except OSError as exc:
        raise OpenDDEMappingError(f"native artifact is unavailable: {path}") from exc
    try:
        chunks: list[bytes] = []
        while True:
            chunk = os.read(file_fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        after = os.fstat(file_fd)
        path_after = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
        visible_after = os.lstat(path)
        if (
            not _same_file_identity(before, after)
            or not _same_file_identity(path_before, path_after)
            or not _same_file_identity(before, visible_after)
        ):
            raise OpenDDEMappingError(f"native artifact path changed while reading: {path}")
        payload = b"".join(chunks)
        if len(payload) != before.st_size:
            raise OpenDDEMappingError(f"native artifact size changed while reading: {path}")
        return payload
    finally:
        os.close(file_fd)
        os.close(parent_fd)


def _native_file(root: Path, relative_path: str) -> Path:
    candidate = root / Path(*PurePosixPath(relative_path).parts)
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise OpenDDEMappingError("native artifact escapes the native root") from exc
    return candidate


def _observed_native_files(root: Path) -> set[str]:
    observed: set[str] = set()
    for directory, directories, filenames in os.walk(root, followlinks=False):
        directory_path = Path(directory)
        for name in directories:
            path = directory_path / name
            if path.is_symlink():
                raise OpenDDEMappingError("native OpenDDE tree contains a symlinked directory")
        for name in filenames:
            path = directory_path / name
            if path.is_symlink() or not stat.S_ISREG(os.lstat(path).st_mode):
                raise OpenDDEMappingError("native OpenDDE tree contains an unsafe file")
            observed.add(path.relative_to(root).as_posix())
    return observed


def _relative(value: object) -> str:
    if not isinstance(value, str):
        raise OpenDDEMappingError("native artifact path must be a string")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or str(path) != value
        or any(part in {"", ".", ".."} for part in path.parts)
        or "\\" in value
    ):
        raise OpenDDEMappingError(f"unsafe native artifact path: {value!r}")
    return value


def _modification(entity_type: str, value: Mapping[str, Any]) -> dict[str, Any]:
    code = str(value.get("modification") or "").strip().upper()
    position = value.get("position")
    if not code or isinstance(position, bool) or not isinstance(position, int) or position < 1:
        raise OpenDDEMappingError("modification identity is incomplete")
    if entity_type == "protein":
        return {"ptmType": f"CCD_{code.removeprefix('CCD_')}", "ptmPosition": position}
    return {"modificationType": f"CCD_{code.removeprefix('CCD_')}", "basePosition": position}


def snapshot_to_opendde(
    snapshot: Mapping[str, Any], ordered_seeds: Sequence[int]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Translate every admitted entity/copy/modification/bond losslessly and unbiased."""

    try:
        validate_complex_case(snapshot)
    except (ContractValidationError, KeyError, TypeError) as exc:
        raise OpenDDEMappingError(str(exc)) from exc
    if snapshot.get("unsupported_fields") or snapshot.get("admission", {}).get("conversion_omissions"):
        raise OpenDDEMappingError("snapshot contains unsupported or omitted fields")
    if not ordered_seeds or len(set(ordered_seeds)) != len(ordered_seeds):
        raise OpenDDEMappingError("ordered seeds must be nonempty and unique")

    sequences: list[dict[str, Any]] = []
    instance_lookup: dict[str, tuple[int, int]] = {}
    source_runtime: list[dict[str, Any]] = []
    for entity_index, entity in enumerate(snapshot["entities"], start=1):
        entity_type = entity["entity_type"]
        key = _ENTITY_KEYS.get(entity_type)
        if key is None:
            raise OpenDDEMappingError(f"unsupported entity type: {entity_type}")
        count = entity.get("count")
        instance_ids = entity.get("ordered_instance_ids")
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise OpenDDEMappingError("entity count must be a positive integer")
        if not isinstance(instance_ids, list) or len(instance_ids) != count or len(set(instance_ids)) != count:
            raise OpenDDEMappingError("one ordered unique instance ID is required per copy")
        payload: dict[str, Any] = {"count": count, "id": list(instance_ids)}
        if entity_type in {"protein", "dna", "rna"}:
            payload["sequence"] = entity["sequence"]
        elif entity_type == "ligand_ccd":
            payload["ligand"] = f"CCD_{str(entity['ccd']).removeprefix('CCD_')}"
        elif entity_type == "ligand_smiles":
            payload["ligand"] = entity["smiles"]
        else:
            payload["ion"] = str(entity["ccd"]).removeprefix("CCD_")
        modifications = entity.get("modifications", [])
        if modifications:
            payload["modifications"] = [_modification(entity_type, item) for item in modifications]
        sequences.append({key: payload})
        for copy_index, instance_id in enumerate(instance_ids, start=1):
            instance_lookup[instance_id] = (entity_index, copy_index)
            source_runtime.append(
                {
                    "source_entity_id": entity["source_entity_id"],
                    "source_instance_id": instance_id,
                    "runtime_entity_id": str(entity_index),
                    "runtime_instance_id": instance_id,
                    "runtime_order": len(source_runtime),
                }
            )

    bonds: list[dict[str, Any]] = []
    for bond in snapshot.get("bonds", []):
        left = bond["left"]
        right = bond["right"]
        try:
            entity1, copy1 = instance_lookup[left["instance_id"]]
            entity2, copy2 = instance_lookup[right["instance_id"]]
        except KeyError as exc:
            raise OpenDDEMappingError("bond references an unknown instance") from exc
        bonds.append(
            {
                "entity1": str(entity1),
                "copy1": copy1,
                "position1": str(left["position"]),
                "atom1": left["atom"],
                "entity2": str(entity2),
                "copy2": copy2,
                "position2": str(right["position"]),
                "atom2": right["atom"],
            }
        )
    # Strictly unconstrained / unbiased ensemble task: no distance_constraint or TFG constraint.
    task: dict[str, Any] = {
        "name": snapshot["target_id"],
        "modelSeeds": list(ordered_seeds),
        "sequences": sequences,
    }
    if bonds:
        task["covalent_bonds"] = bonds
    audit = {
        "schema_name": "cm_opendde_input_composition",
        "schema_version": 1,
        "target_id": snapshot["target_id"],
        "snapshot_sha256": canonical_sha256(snapshot),
        "entity_count": len(sequences),
        "instance_count": len(source_runtime),
        "bond_count": len(bonds),
        "source_to_runtime": source_runtime,
        "opendde_input_sha256": canonical_sha256(task),
    }
    return task, audit


def _assert_v2_only_request(request: Mapping[str, Any]) -> None:
    backend = request.get("backend")
    if backend is not None and backend != "opendde_v2_ensemble":
        raise OpenDDEMappingError(f"expected backend opendde_v2_ensemble, got {backend!r}")
    opendde_cfg = request.get("opendde")
    if isinstance(opendde_cfg, Mapping):
        checkpoint = str(opendde_cfg.get("checkpoint", OPENDDE_V2_CHECKPOINT_NAME)).strip().lower()
        if "v1" in checkpoint or checkpoint != OPENDDE_V2_CHECKPOINT_NAME:
            raise OpenDDEMappingError(
                f"OpenDDE v2-only policy rejected checkpoint {opendde_cfg.get('checkpoint')!r}"
            )


def build_opendde_runtime_bundle(
    request: Mapping[str, Any], snapshots: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    _assert_v2_only_request(request)
    by_target = {snapshot["target_id"]: snapshot for snapshot in snapshots}
    requested_targets = [target["target_id"] for target in request["targets"]]
    if list(by_target) != requested_targets:
        raise OpenDDEMappingError("snapshot target order must equal request target order")
    tasks: list[dict[str, Any]] = []
    audits: list[dict[str, Any]] = []
    for target_id in requested_targets:
        task, audit = snapshot_to_opendde(by_target[target_id], request["ordered_seeds"])
        tasks.append(task)
        audits.append(audit)
    return {
        "input": tasks,
        "composition_audits": audits,
        "coordinate_context": {
            "schema_name": "cm_opendde_coordinate_context",
            "schema_version": 1,
            "request_id": request["request_id"],
            "request_sha256": request["request_sha256"],
            "target_by_pdb_id": {task["name"]: task["name"] for task in tasks},
        },
    }


def emit_opendde_coordinate_ledger(
    request: Mapping[str, Any],
    coordinate_context: Mapping[str, Any],
    native_root: Path | str,
    ledger_path: Path | str,
) -> list[dict[str, Any]]:
    """Bind observed OpenDDE v2 per-target/seed/sample outputs into a sealed JSONL ledger."""

    _assert_v2_only_request(request)
    if (
        coordinate_context.get("schema_name") != "cm_opendde_coordinate_context"
        or coordinate_context.get("schema_version") != 1
    ):
        raise OpenDDEMappingError("invalid canonical OpenDDE coordinate context")
    target_by_pdb_id = coordinate_context.get("target_by_pdb_id")
    if not isinstance(target_by_pdb_id, Mapping) or not target_by_pdb_id:
        raise OpenDDEMappingError("canonical OpenDDE coordinate context has no target mapping")
    root_input = Path(native_root)
    root_info = os.lstat(root_input)
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise OpenDDEMappingError("native OpenDDE root is not a real directory")
    root = root_input.resolve(strict=True)
    predictions_root = root / "predictions"
    if not predictions_root.is_dir() or predictions_root.is_symlink():
        raise OpenDDEMappingError("native OpenDDE predictions directory is missing")

    records: list[dict[str, Any]] = []
    expected_prediction_relpaths: set[str] = set()
    for target in request["targets"]:
        target_id = str(target["target_id"])
        if target_by_pdb_id.get(target_id) != target_id:
            raise OpenDDEMappingError(f"coordinate context missing target {target_id!r}")
        for seed in request["ordered_seeds"]:
            seed_dir = predictions_root / target_id / f"seed_{seed}" / "predictions"
            for sample_index in range(int(request["samples_per_seed"])):
                structure = seed_dir / f"{target_id}_sample_{sample_index}.cif"
                confidence = seed_dir / f"{target_id}_summary_confidence_sample_{sample_index}.json"
                full_data = seed_dir / f"{target_id}_full_data_sample_{sample_index}.json"
                artifacts: list[dict[str, Any]] = []
                for role, path in (
                    ("authoritative_cif", structure),
                    ("confidence_json", confidence),
                    ("full_data_json", full_data),
                ):
                    if not path.is_file() or path.is_symlink():
                        raise OpenDDEMappingError(f"mandatory OpenDDE v2 output is missing: {path}")
                    rel = path.resolve().relative_to(root).as_posix()
                    digest, byte_count = _stable_file_measurement(path)
                    expected_prediction_relpaths.add(rel)
                    artifacts.append(
                        {
                            "semantic_role": role,
                            "relative_path": rel,
                            "sha256": digest,
                            "bytes": byte_count,
                        }
                    )
                records.append(
                    {
                        "coordinates": {
                            "backend": "opendde_v2_ensemble",
                            "target_id": target_id,
                            "ordered_seed": int(seed),
                            "sample_index": sample_index,
                        },
                        "backend_rank_position": sample_index,
                        "artifacts": artifacts,
                    }
                )

    # Reject unexpected extra candidate prediction outputs under predictions/.
    # Upstream `opendde pred` writes internal shard metadata under predictions/.opendde_preprocessed/
    # (sealed as preprocess artifacts by finalize_opendde).
    observed_prediction_files = {
        rel
        for rel in _observed_native_files(root)
        if rel.startswith("predictions/")
        and not rel.startswith("predictions/.opendde_preprocessed/")
    }
    extra_predictions = sorted(observed_prediction_files - expected_prediction_relpaths)
    if extra_predictions:
        raise OpenDDEMappingError(
            f"unexpected extra files under native OpenDDE predictions/: {extra_predictions}"
        )

    ledger = Path(ledger_path)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    raw_lines = b"".join(canonical_json_bytes(record) + b"\n" for record in records)
    fd = os.open(
        ledger,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o440,
    )
    try:
        view = memoryview(raw_lines)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("short write while writing OpenDDE coordinate ledger")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    return records


def _read_ledger(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    try:
        payload = _stable_file_bytes(path).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise OpenDDEMappingError("coordinate ledger is not UTF-8") from exc
    for line_number, line in enumerate(payload.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise OpenDDEMappingError(f"invalid coordinate ledger line {line_number}") from exc
        if not isinstance(record, dict):
            raise OpenDDEMappingError("coordinate ledger rows must be objects")
        records.append(record)
    return records


def _atomic_json(path: Path, payload: Mapping[str, Any] | list[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(canonical_json_bytes(dict(payload) if isinstance(payload, Mapping) else payload))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    return [str(item) for item in value] if isinstance(value, list) else [str(value)]


def _audit_output_composition(path: Path, snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Audit native OpenDDE mmCIF hierarchy against every admitted source instance."""

    try:
        from Bio.PDB.MMCIF2Dict import MMCIF2Dict
        payload = _stable_file_bytes(path)
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".cif") as temporary:
            temporary.write(payload)
            temporary.flush()
            cif = MMCIF2Dict(temporary.name)
    except Exception as exc:
        raise OpenDDEMappingError(f"cannot parse authoritative OpenDDE mmCIF: {exc}") from exc
    auth_chains = _as_list(cif.get("_atom_site.auth_asym_id"))
    label_chains = _as_list(cif.get("_atom_site.label_asym_id"))
    comp_ids = _as_list(cif.get("_atom_site.label_comp_id"))
    auth_seq = _as_list(cif.get("_atom_site.auth_seq_id"))
    atom_ids = _as_list(cif.get("_atom_site.label_atom_id"))
    lengths = {len(auth_chains), len(label_chains), len(comp_ids), len(auth_seq), len(atom_ids)}
    if len(lengths) != 1 or not auth_chains:
        raise OpenDDEMappingError("authoritative OpenDDE mmCIF has incomplete atom identity")
    observed_instances = list(dict.fromkeys(auth_chains))
    expected_instances = [
        instance
        for entity in snapshot["entities"]
        for instance in entity["ordered_instance_ids"]
    ]
    missing = [value for value in expected_instances if value not in observed_instances]
    unexpected = [value for value in observed_instances if value not in expected_instances]
    if missing or unexpected:
        raise OpenDDEMappingError(
            f"OpenDDE output instance composition mismatch: missing={missing}, unexpected={unexpected}"
        )
    modification_checks: list[dict[str, Any]] = []
    for entity in snapshot["entities"]:
        for modification in entity.get("modifications", []):
            expected_comp = str(modification["modification"]).removeprefix("CCD_").upper()
            position = str(modification["position"])
            for instance in entity["ordered_instance_ids"]:
                present = any(
                    chain == instance
                    and sequence == position
                    and comp.upper().removeprefix("CCD_") == expected_comp
                    for chain, sequence, comp in zip(auth_chains, auth_seq, comp_ids, strict=True)
                )
                modification_checks.append({
                    "instance_id": instance,
                    "position": int(position),
                    "modification": expected_comp,
                    "present": present,
                })
                if not present:
                    raise OpenDDEMappingError("OpenDDE output omitted an admitted modification")
    connection_rows = []
    p1_chain = _as_list(cif.get("_struct_conn.ptnr1_auth_asym_id"))
    if p1_chain:
        fields = [
            p1_chain,
            _as_list(cif.get("_struct_conn.ptnr1_auth_seq_id")),
            _as_list(cif.get("_struct_conn.ptnr1_label_atom_id")),
            _as_list(cif.get("_struct_conn.ptnr2_auth_asym_id")),
            _as_list(cif.get("_struct_conn.ptnr2_auth_seq_id")),
            _as_list(cif.get("_struct_conn.ptnr2_label_atom_id")),
        ]
        if len({len(value) for value in fields}) != 1:
            raise OpenDDEMappingError("OpenDDE output connection identity is incomplete")
        connection_rows = [tuple(value) for value in zip(*fields, strict=True)]
    bond_checks: list[dict[str, Any]] = []
    for bond in snapshot.get("bonds", []):
        left, right = bond["left"], bond["right"]
        forward = (
            str(left["instance_id"]), str(left["position"]), str(left["atom"]),
            str(right["instance_id"]), str(right["position"]), str(right["atom"]),
        )
        reverse = (*forward[3:], *forward[:3])
        present = forward in connection_rows or reverse in connection_rows
        bond_checks.append({"left": dict(left), "right": dict(right), "present": present})
        if not present:
            raise OpenDDEMappingError("OpenDDE output omitted an admitted covalent bond")
    return {
        "candidate_structure_sha256": hashlib.sha256(payload).hexdigest(),
        "expected_instances": expected_instances,
        "observed_instances": observed_instances,
        "instance_label_mapping": [
            {"auth_asym_id": auth, "label_asym_id": label}
            for auth, label in dict.fromkeys(zip(auth_chains, label_chains, strict=True))
        ],
        "modification_checks": modification_checks,
        "bond_checks": bond_checks,
        "atom_count": len(auth_chains),
        "status": "complete_match",
    }


def build_sealed_opendde_runtime_attestation(
    *,
    registry: Mapping[str, Any],
    image_receipt_path: Path,
    runtime_image: Path,
    checkpoint: Path,
    build_provenance: Mapping[str, Any],
    wrapper: Path,
    execution_receipt_path: Path,
    command: Sequence[str],
    global_artifacts: Sequence[Mapping[str, Any]],
    started_at: str,
    completed_at: str | None = None,
) -> dict[str, Any]:
    """Build and seal a schema-verified cm_opendde_runtime_attestation_v1 from BUILD_PROVENANCE.json."""

    attest_mod = _load_repo_script("attest_opendde_runtime.py")
    snapshot_mod = _load_repo_script("prepare_opendde_execution_snapshot.py")
    try:
        verified_exec = snapshot_mod.verify_execution_snapshot_receipt(
            execution_receipt_path, checkpoint, wrapper
        )
    except Exception as exc:
        raise OpenDDEMappingError(f"OpenDDE execution snapshot verification failed: {exc}") from exc

    completed = completed_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    try:
        raw = attest_mod.build_runtime_attestation(
            registry=registry,
            image_receipt_path=image_receipt_path,
            runtime_image=runtime_image,
            checkpoint=checkpoint,
            build_provenance=build_provenance,
            wrapper=wrapper,
            execution_receipt_path=execution_receipt_path,
            command=command,
            global_artifacts=global_artifacts,
            started_at=started_at,
            completed_at=completed,
            checkpoint_name=OPENDDE_V2_CHECKPOINT_NAME,
        )
    except Exception as exc:
        raise OpenDDEMappingError(f"OpenDDE runtime attestation failed: {exc}") from exc

    prov = dict(raw["build_provenance"])
    backend_version = str(prov.get("opendde_version") or registry.get("backend_version") or "2.0.0")
    backend_commit = str(prov["upstream_commit"]).lower()
    execution_snapshot = {
        **raw["execution_snapshot"],
        "receipt_sha256": verified_exec["receipt_sha256"],
        "receipt_bytes": verified_exec["receipt_bytes"],
        "receipt": verified_exec["receipt"],
    }
    unsigned = {
        "schema_name": "cm_opendde_runtime_attestation",
        "schema_version": 1,
        "status": "observed_and_verified",
        "model_version": "opendde_v2",
        "checkpoint_name": OPENDDE_V2_CHECKPOINT_NAME,
        "weights_license": OPENDDE_WEIGHTS_LICENSE,
        "code_license": OPENDDE_CODE_LICENSE,
        "v2_only": True,
        "runtime_image": raw["runtime_image"],
        "execution_snapshot": execution_snapshot,
        "build_provenance": prov,
        "checkpoint": raw["checkpoint"],
        "wrapper": raw["wrapper"],
        "backend_version": backend_version,
        "backend_commit": backend_commit,
        "runtime_identity": raw["runtime_identity"],
        "container_digest": f"sha256:{raw['runtime_image']['sha256']}",
        "checkpoint_sha256": raw["checkpoint"]["sha256"],
        "model_id": "opendde_v2",
        "started_at": started_at,
        "completed_at": completed,
        "command": list(raw["command"]),
        "global_artifacts": [dict(item) for item in raw["global_artifacts"]],
    }
    sealed = {
        **unsigned,
        "attestation_sha256": canonical_sha256(unsigned),
    }
    validate_opendde_runtime_attestation(sealed)
    return sealed


def _validate_colabfold_cuda_opendde_runtime_attestation(runtime: Mapping[str, Any]) -> None:
    if (
        runtime.get("schema_name") != "cm_opendde_runtime_attestation"
        or runtime.get("schema_version") != 1
        or runtime.get("status") != "observed_and_verified"
        or not is_colabfold_cuda_runtime(runtime)
        or runtime.get("v2_only") is not True
        or runtime.get("model_version") != "opendde_v2"
        or runtime.get("checkpoint_name") != OPENDDE_V2_CHECKPOINT_NAME
        or runtime.get("model_id") != "opendde_v2"
        or runtime.get("weights_license") != OPENDDE_WEIGHTS_LICENSE
        or runtime.get("code_license") != OPENDDE_CODE_LICENSE
    ):
        raise OpenDDEMappingError("OpenDDE v2 colabfold_cuda runtime attestation violates v2-only or license contract")
    claimed = runtime.get("attestation_sha256")
    if not isinstance(claimed, str) or not SHA256_RE.fullmatch(claimed):
        raise OpenDDEMappingError("OpenDDE v2 colabfold_cuda attestation_sha256 is malformed")
    attested = {k: v for k, v in runtime.items() if k != "attestation_sha256"}
    if canonical_sha256(attested) != claimed:
        raise OpenDDEMappingError("OpenDDE v2 colabfold_cuda observed runtime attestation digest mismatch")
    prov = runtime.get("build_provenance")
    validate_colabfold_cuda_build_provenance(prov)

    image = runtime.get("runtime_image")
    exec_snap = runtime.get("execution_snapshot")
    checkpoint = runtime.get("checkpoint")
    wrapper = runtime.get("wrapper")
    if not all(isinstance(x, Mapping) for x in (image, exec_snap, checkpoint, wrapper)):
        raise OpenDDEMappingError("OpenDDE v2 colabfold_cuda runtime attestation components are malformed")
    assert isinstance(image, Mapping) and isinstance(exec_snap, Mapping)
    assert isinstance(checkpoint, Mapping) and isinstance(wrapper, Mapping)

    image_sha = image.get("sha256")
    ckpt_sha = checkpoint.get("sha256")
    wrap_sha = wrapper.get("sha256")
    if not all(isinstance(v, str) and SHA256_RE.fullmatch(v) for v in (image_sha, ckpt_sha, wrap_sha)):
        raise OpenDDEMappingError("OpenDDE v2 colabfold_cuda observed runtime digests are malformed")
    if checkpoint.get("relative_path") != COLABFOLD_CUDA_OPENDDE_BLOB_RELPATH:
        raise OpenDDEMappingError(
            f"OpenDDE v2 colabfold_cuda checkpoint path must be {COLABFOLD_CUDA_OPENDDE_BLOB_RELPATH}"
        )
    exec_receipt = exec_snap.get("receipt")
    if (
        not isinstance(exec_receipt, Mapping)
        or str(exec_receipt.get("runtime_backend") or "").strip().lower() != "colabfold_cuda"
        or exec_receipt.get("checkpoint_sha256") != ckpt_sha
        or exec_receipt.get("wrapper_sha256") != wrap_sha
        or exec_snap.get("checkpoint_sha256") != ckpt_sha
        or exec_snap.get("wrapper_sha256") != wrap_sha
    ):
        raise OpenDDEMappingError("OpenDDE v2 colabfold_cuda execution snapshot receipt disagrees with observed digests")
    global_artifacts = runtime.get("global_artifacts")
    if (
        not isinstance(global_artifacts, list)
        or {item.get("semantic_role") for item in global_artifacts if isinstance(item, Mapping)} != _OPENDDE_RUNTIME_GLOBAL_ROLES
        or len(global_artifacts) != len(_OPENDDE_RUNTIME_GLOBAL_ROLES)
    ):
        raise OpenDDEMappingError("OpenDDE v2 colabfold_cuda global artifact roles are incomplete")
    global_paths: set[str] = set()
    for item in global_artifacts:
        if not isinstance(item, Mapping) or not isinstance(item.get("relative_path"), str):
            raise OpenDDEMappingError("OpenDDE v2 colabfold_cuda global artifact record is malformed")
        _relative(item["relative_path"])
        if item["relative_path"] in global_paths:
            raise OpenDDEMappingError("OpenDDE v2 colabfold_cuda global artifact paths are duplicated")
        global_paths.add(item["relative_path"])
    cmd = runtime.get("command")
    if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
        raise OpenDDEMappingError("OpenDDE v2 colabfold_cuda command must be a nonempty list of strings")
    prov_digest = canonical_sha256(prov)
    expected_identity = (
        f"colabfold-cuda-sif-sha256:{image_sha}"
        f"+checkpoint-sha256:{ckpt_sha}"
        f"+cf-provenance-sha256:{prov_digest}"
        f"+wrapper-sha256:{wrap_sha}"
    )
    if (
        runtime.get("container_digest") != f"sha256:{image_sha}"
        or runtime.get("checkpoint_sha256") != ckpt_sha
        or str(runtime.get("backend_commit") or "").lower() != COLABFOLD_CUDA_UPSTREAM_COMMIT
        or runtime.get("runtime_identity") != expected_identity
    ):
        raise OpenDDEMappingError("OpenDDE v2 colabfold_cuda flat runtime identity differs from observed components")


def validate_opendde_runtime_attestation(runtime: Mapping[str, Any]) -> None:
    """Reject forged, v1, unverified, or mismatched OpenDDE v2 runtime attestations."""
    if is_colabfold_cuda_runtime(runtime):
        _validate_colabfold_cuda_opendde_runtime_attestation(runtime)
        return

    required = {
        "schema_name",
        "schema_version",
        "status",
        "model_version",
        "checkpoint_name",
        "weights_license",
        "code_license",
        "v2_only",
        "runtime_image",
        "execution_snapshot",
        "build_provenance",
        "checkpoint",
        "wrapper",
        "backend_version",
        "backend_commit",
        "runtime_identity",
        "container_digest",
        "checkpoint_sha256",
        "model_id",
        "started_at",
        "completed_at",
        "command",
        "global_artifacts",
        "attestation_sha256",
    }
    if set(runtime) != required:
        raise OpenDDEMappingError(
            "OpenDDE v2 runtime output has no complete observed runtime attestation"
        )
    if (
        runtime.get("schema_name") != "cm_opendde_runtime_attestation"
        or runtime.get("schema_version") != 1
        or runtime.get("status") != "observed_and_verified"
        or runtime.get("v2_only") is not True
        or runtime.get("model_version") != "opendde_v2"
        or runtime.get("checkpoint_name") != OPENDDE_V2_CHECKPOINT_NAME
        or runtime.get("model_id") != "opendde_v2"
        or runtime.get("weights_license") != OPENDDE_WEIGHTS_LICENSE
        or runtime.get("code_license") != OPENDDE_CODE_LICENSE
    ):
        raise OpenDDEMappingError("OpenDDE v2 observed runtime attestation violates v2-only or license contract")
    attested = {key: runtime[key] for key in required if key != "attestation_sha256"}
    if canonical_sha256(attested) != runtime.get("attestation_sha256"):
        raise OpenDDEMappingError("OpenDDE v2 observed runtime attestation digest mismatch")
    if not isinstance(runtime.get("attestation_sha256"), str) or not SHA256_RE.fullmatch(
        runtime["attestation_sha256"]
    ):
        raise OpenDDEMappingError("OpenDDE v2 observed runtime attestation digest is malformed")
    try:
        validate_schema("cm_opendde_runtime_attestation_v1", runtime)
    except (ContractValidationError, KeyError, TypeError) as exc:
        raise OpenDDEMappingError(f"OpenDDE v2 observed runtime attestation schema is invalid: {exc}") from exc

    image = runtime["runtime_image"]
    exec_snap = runtime["execution_snapshot"]
    prov = runtime["build_provenance"]
    checkpoint = runtime["checkpoint"]
    wrapper = runtime["wrapper"]

    if str(prov.get("upstream_commit") or "").lower() != OPENDDE_UPSTREAM_COMMIT:
        raise OpenDDEMappingError("OpenDDE v2 BUILD_PROVENANCE upstream_commit mismatch")
    if str(prov.get("opendde_kernel_commit") or "").lower() != OPENDDE_KERNEL_COMMIT:
        raise OpenDDEMappingError("OpenDDE v2 BUILD_PROVENANCE opendde_kernel_commit mismatch")
    if checkpoint.get("relative_path") != OPENDDE_V2_CHECKPOINT_REL:
        raise OpenDDEMappingError("OpenDDE v2 checkpoint path must be checkpoint/opendde_v2.pt")

    exec_receipt = exec_snap.get("receipt")
    if (
        not isinstance(exec_receipt, Mapping)
        or exec_receipt.get("checkpoint_sha256") != checkpoint["sha256"]
        or exec_receipt.get("wrapper_sha256") != wrapper["sha256"]
        or exec_snap.get("checkpoint_sha256") != checkpoint["sha256"]
        or exec_snap.get("wrapper_sha256") != wrapper["sha256"]
    ):
        raise OpenDDEMappingError("OpenDDE v2 execution snapshot receipt disagrees with observed digests")

    global_artifacts = runtime.get("global_artifacts")
    if (
        not isinstance(global_artifacts, list)
        or {item.get("semantic_role") for item in global_artifacts if isinstance(item, Mapping)} != _OPENDDE_RUNTIME_GLOBAL_ROLES
        or len(global_artifacts) != len(_OPENDDE_RUNTIME_GLOBAL_ROLES)
    ):
        raise OpenDDEMappingError("OpenDDE v2 global artifact roles are incomplete")
    global_paths: set[str] = set()
    for item in global_artifacts:
        if not isinstance(item, Mapping) or not isinstance(item.get("relative_path"), str):
            raise OpenDDEMappingError("OpenDDE v2 global artifact record is malformed")
        _relative(item["relative_path"])
        if item["relative_path"] in global_paths:
            raise OpenDDEMappingError("OpenDDE v2 global artifact paths are duplicated")
        global_paths.add(item["relative_path"])

    prov_digest = hashlib.sha256(json.dumps(prov, sort_keys=True).encode("utf-8")).hexdigest()
    expected_runtime_identity = (
        f"apptainer-sif-sha256:{image['sha256']}"
        f"+checkpoint-sha256:{checkpoint['sha256']}"
        f"+opendde-provenance-sha256:{prov_digest}"
        f"+wrapper-sha256:{wrapper['sha256']}"
    )
    if (
        runtime.get("container_digest") != f"sha256:{image['sha256']}"
        or runtime.get("checkpoint_sha256") != checkpoint["sha256"]
        or runtime.get("backend_commit") != OPENDDE_UPSTREAM_COMMIT
        or runtime.get("runtime_identity") != expected_runtime_identity
    ):
        raise OpenDDEMappingError(
            "OpenDDE v2 flat runtime identity differs from observed component identities"
        )


def finalize_opendde(
    request: Mapping[str, Any],
    snapshots: Sequence[Mapping[str, Any]],
    native_root: Path | str,
    output_root: Path | str,
    runtime: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate the OpenDDE v2 runtime ledger and publish canonical native/ensemble manifests."""

    _assert_v2_only_request(request)
    validate_opendde_runtime_attestation(runtime)
    root_input = Path(native_root)
    try:
        root_info = os.lstat(root_input)
    except OSError as exc:
        raise OpenDDEMappingError("native OpenDDE root is unavailable") from exc
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise OpenDDEMappingError("native OpenDDE root is not a real directory")
    root = root_input.resolve(strict=True)
    output = Path(output_root)
    if output.exists():
        raise OpenDDEMappingError("canonical output already exists")
    ledger_path = root / "cm_opendde_coordinate_ledger_v1.jsonl"
    if not ledger_path.is_file() or ledger_path.is_symlink():
        raise OpenDDEMappingError("authoritative OpenDDE coordinate ledger is missing")
    records = _read_ledger(ledger_path)
    expected = [
        {
            "backend": "opendde_v2_ensemble",
            "target_id": target["target_id"],
            "ordered_seed": seed,
            "sample_index": sample_index,
        }
        for target in request["targets"]
        for seed in request["ordered_seeds"]
        for sample_index in range(request["samples_per_seed"])
    ]
    by_coordinate: dict[bytes, dict[str, Any]] = {}
    for record in records:
        coordinates = record.get("coordinates")
        key = canonical_json_bytes(coordinates)
        if key in by_coordinate:
            raise OpenDDEMappingError("duplicate OpenDDE coordinate")
        by_coordinate[key] = record
    if set(by_coordinate) != {canonical_json_bytes(item) for item in expected}:
        raise OpenDDEMappingError("observed OpenDDE coordinates do not equal the request plan")

    snapshot_by_target = {value["target_id"]: value for value in snapshots}
    output_composition_audits: list[dict[str, Any]] = []
    for coordinates in expected:
        record = by_coordinate[canonical_json_bytes(coordinates)]
        structure = next(
            (item for item in record.get("artifacts", []) if item.get("semantic_role") == "authoritative_cif"),
            None,
        )
        if not isinstance(structure, Mapping):
            raise OpenDDEMappingError("coordinate has no authoritative structure for composition audit")
        structure_path = _native_file(root, _relative(structure.get("relative_path")))
        output_composition_audits.append({
            "coordinates": coordinates,
            **_audit_output_composition(structure_path, snapshot_by_target[coordinates["target_id"]]),
        })
    composition_path = root / "runtime" / "composition-audit.json"
    try:
        input_composition = json.loads(_stable_file_bytes(composition_path).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OpenDDEMappingError("OpenDDE composition audit is not stable JSON") from exc
    _atomic_json(composition_path, {
        "schema_name": "cm_opendde_composition_audit",
        "schema_version": 1,
        "input_audits": (
            input_composition.get("audits", input_composition)
            if isinstance(input_composition, dict)
            else input_composition
        ),
        "output_audits": output_composition_audits,
    })

    runtime_digest = canonical_sha256(runtime)
    candidates: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    referenced: set[str] = set()
    for coordinates in expected:
        record = by_coordinate[canonical_json_bytes(coordinates)]
        artifacts = record.get("artifacts")
        if not isinstance(artifacts, list):
            raise OpenDDEMappingError("coordinate ledger row has no artifact records")
        roles = {item.get("semantic_role") for item in artifacts if isinstance(item, dict)}
        if roles != {"authoritative_cif", "confidence_json", "full_data_json"}:
            raise OpenDDEMappingError("coordinate ledger mandatory roles are incomplete")
        stable_id = candidate_id(coordinates)
        paths_by_role: dict[str, str] = {}
        for item in artifacts:
            relative_path = _relative(item.get("relative_path"))
            artifact = _native_file(root, relative_path)
            if relative_path in referenced:
                raise OpenDDEMappingError("one native artifact is shared by multiple coordinates")
            referenced.add(relative_path)
            digest, artifact_bytes = _stable_file_measurement(artifact)
            if digest != item.get("sha256") or artifact_bytes != item.get("bytes"):
                raise OpenDDEMappingError("ledger artifact byte identity mismatch")
            role = item["semantic_role"]
            paths_by_role[role] = relative_path
            files.append(
                {
                    "relative_path": relative_path,
                    "sha256": digest,
                    "bytes": artifact_bytes,
                    "media_type": "chemical/x-mmcif" if artifact.suffix.lower() in {".cif", ".mmcif"} else "application/json",
                    "semantic_role": role,
                    "candidate_id": stable_id,
                    "backend_coordinates": coordinates,
                    "provenance_sha256": runtime_digest,
                    "related_paths": sorted(
                        other["relative_path"] for other in artifacts if other is not item
                    ),
                }
            )
        candidates.append(
            {
                "candidate_id": stable_id,
                "backend_coordinates": coordinates,
                "authoritative_structure_path": paths_by_role["authoritative_cif"],
                "authoritative_structure_sha256": next(
                    item["sha256"] for item in artifacts if item["semantic_role"] == "authoritative_cif"
                ),
                "sidecar_paths": [paths_by_role["confidence_json"], paths_by_role["full_data_json"]],
            }
        )

    mandatory_globals = runtime.get("global_artifacts")
    required_global_roles = set(_OPENDDE_RUNTIME_GLOBAL_ROLES)
    if not isinstance(mandatory_globals, list) or {item.get("semantic_role") for item in mandatory_globals} != required_global_roles:
        raise OpenDDEMappingError("OpenDDE global artifact roles are incomplete")
    for item in mandatory_globals:
        relative_path = _relative(item.get("relative_path"))
        artifact = _native_file(root, relative_path)
        if relative_path in referenced:
            raise OpenDDEMappingError("invalid or duplicate global artifact")
        referenced.add(relative_path)
        digest, artifact_bytes = _stable_file_measurement(artifact)
        files.append(
            {
                "relative_path": relative_path,
                "sha256": digest,
                "bytes": artifact_bytes,
                "media_type": mimetypes.guess_type(artifact.name)[0] or "application/octet-stream",
                "semantic_role": item["semantic_role"],
                "candidate_id": None,
                "backend_coordinates": None,
                "provenance_sha256": runtime_digest,
                "related_paths": [],
            }
        )

    observed_native = _observed_native_files(root)
    if referenced - observed_native:
        raise OpenDDEMappingError(
            f"native OpenDDE tree is missing declared files: {sorted(referenced - observed_native)}"
        )
    for relative_path in sorted(observed_native - referenced):
        artifact = _native_file(root, relative_path)
        referenced.add(relative_path)
        digest, artifact_bytes = _stable_file_measurement(artifact)
        files.append(
            {
                "relative_path": relative_path,
                "sha256": digest,
                "bytes": artifact_bytes,
                "media_type": mimetypes.guess_type(artifact.name)[0] or "application/octet-stream",
                "semantic_role": (
                    "native_state" if artifact.suffix.lower() in {".pt", ".pth", ".ckpt"} else
                    "optional_analytics" if artifact.suffix.lower() in {".csv", ".npz", ".npy"} else
                    "preprocess"
                ),
                "candidate_id": None,
                "backend_coordinates": None,
                "provenance_sha256": runtime_digest,
                "related_paths": [],
            }
        )

    for item in files:
        item["relative_path"] = f"native/{item['relative_path']}"
        item["related_paths"] = [f"native/{path}" for path in item["related_paths"]]
    runtime_attestation_files = [
        item for item in files if item["semantic_role"] == "runtime_attestation"
    ]
    if len(runtime_attestation_files) != 1:
        raise OpenDDEMappingError("OpenDDE runtime attestation artifact is not unique")
    runtime_attestation_sha256 = runtime_attestation_files[0]["sha256"]
    for candidate in candidates:
        candidate["authoritative_structure_path"] = f"native/{candidate['authoritative_structure_path']}"
        candidate["sidecar_paths"] = [f"native/{path}" for path in candidate["sidecar_paths"]]

    settings_payload = {
        "runtime_policy": request["runtime_policy"],
        "opendde": request.get("opendde", {}),
    }
    settings_sha256 = canonical_sha256(settings_payload)
    native = {
        "schema_name": "cm_native_artifacts",
        "schema_version": 1,
        "request_id": request["request_id"],
        "backend": "opendde_v2_ensemble",
        "settings_sha256": settings_sha256,
        "files": files,
    }
    validate_schema("cm_native_artifacts_v1", native)
    snapshot_sha256 = canonical_sha256(list(snapshots))
    feature_sha256 = canonical_sha256(request["feature_policy"])
    resume_descriptor = ResumeDescriptor(
        request_sha256=request["request_sha256"],
        source_snapshot_sha256=snapshot_sha256,
        complex_snapshot_sha256=snapshot_sha256,
        backend="opendde_v2_ensemble",
        backend_version=str(runtime["backend_version"]),
        backend_commit=str(runtime["backend_commit"]),
        runtime_identity=str(runtime["runtime_identity"]),
        container_digest=str(runtime["container_digest"]),
        model_id=str(runtime.get("model_id") or "opendde_v2"),
        checkpoint_sha256=str(runtime["checkpoint_sha256"]),
        feature_policy=dict(request["feature_policy"]),
        feature_policy_sha256=feature_sha256,
        ordered_seeds=list(request["ordered_seeds"]),
        samples_per_seed=int(request["samples_per_seed"]),
        coordinate_plan=expected,
        expected_candidate_cardinality=len(expected),
        expected_manifest_schema="cm_ensemble",
        expected_manifest_version=1,
        required_artifact_roles=sorted(required_global_roles | {"authoritative_cif", "confidence_json", "full_data_json"}),
        expected_manifest_contract_sha256=canonical_sha256({"schema": "cm_ensemble", "version": 1}),
        settings_runtime_policy_sha256=settings_sha256,
    )
    native_hash = canonical_sha256(native)
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    ensemble = {
        "schema_name": "cm_ensemble",
        "schema_version": 1,
        "request_id": request["request_id"],
        "request_sha256": request["request_sha256"],
        "source_snapshot_sha256": snapshot_sha256,
        "backend": "opendde_v2_ensemble",
        "runtime_identity": runtime["runtime_identity"],
        "container_digest": runtime["container_digest"],
        "checkpoint_sha256": runtime["checkpoint_sha256"],
        "runtime_attestation_sha256": runtime_attestation_sha256,
        "feature_policy_sha256": feature_sha256,
        "expected_cardinality": len(expected),
        "expected_coordinates": expected,
        "candidates": candidates,
        "native_manifest_path": "cm_native_artifacts_v1.json",
        "native_manifest_sha256": native_hash,
        "warnings": [],
        "omissions": [],
        "terminal_status": "complete",
        "started_at": runtime.get("started_at", now),
        "completed_at": runtime.get("completed_at", now),
        "command": list(runtime["command"]),
        "resume_key": resume_descriptor.resume_key,
        "resumable": True,
        "resume_descriptor": resume_descriptor.model_dump(mode="json", exclude_computed_fields=True),
    }
    validate_schema("cm_ensemble_v1", ensemble)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=output.parent))
    try:
        shutil.copytree(root, temporary / "native", copy_function=shutil.copy2)
        _atomic_json(temporary / "cm_native_artifacts_v1.json", native)
        _atomic_json(temporary / "cm_ensemble_v1.json", ensemble)
        _atomic_json(temporary / "cm_complex_snapshots_v1.json", list(snapshots))
        os.replace(temporary, output)
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    return native, ensemble


def _sanitize_a3m_text(text: str) -> str:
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


def _read_a3m_file(path: Path | str) -> str:
    from services.storage_paths import resolve_storage_path

    resolved = resolve_storage_path(path)
    raw = resolved.read_bytes()
    if resolved.suffix.lower() == ".gz" or raw.startswith(b"\x1f\x8b"):
        return gzip.decompress(raw).decode("utf-8", errors="replace")
    return raw.decode("utf-8", errors="replace")


def _opendde_task_to_af3_job(task: Mapping[str, Any], *, seed: int, use_msa: bool) -> dict[str, Any]:
    """Translate an OpenDDE v2 CM task into an ephemeral AF3 job JSON for cf-af3."""
    af3_sequences: list[dict[str, Any]] = []
    entity_copy_to_chain: dict[tuple[str, int], str] = {}
    for entity_idx, item in enumerate(task.get("sequences") or [], start=1):
        if "proteinChain" in item:
            p = item["proteinChain"]
            ids = list(p["id"]) if isinstance(p.get("id"), list) else [str(p.get("id") or f"A{entity_idx}")]
            entry: dict[str, Any] = {
                "id": ids if len(ids) > 1 else ids[0],
                "sequence": str(p["sequence"]),
                "templates": [],
            }
            if p.get("modifications"):
                entry["modifications"] = [
                    {
                        "ptmType": str(m["ptmType"]).removeprefix("CCD_"),
                        "ptmPosition": int(m["ptmPosition"]),
                    }
                    for m in p["modifications"]
                ]
            if use_msa:
                unpaired = p.get("unpairedMsa")
                paired = p.get("pairedMsa")
                if unpaired is None and p.get("unpairedMsaPath"):
                    from services.storage_paths import resolve_storage_path
                    unpaired = _read_a3m_file(resolve_storage_path(p["unpairedMsaPath"]))
                if paired is None and p.get("pairedMsaPath"):
                    from services.storage_paths import resolve_storage_path
                    paired = _read_a3m_file(resolve_storage_path(p["pairedMsaPath"]))
                msa_info = p.get("msa") if isinstance(p.get("msa"), Mapping) else {}
                pre_dir = msa_info.get("precomputed_msa_dir")
                if isinstance(pre_dir, str) and pre_dir.strip():
                    from services.storage_paths import resolve_storage_path
                    pre_path = resolve_storage_path(pre_dir)
                    if unpaired is None:
                        for cand in (pre_path / "non_pairing.a3m", pre_path / "non_pairing.a3m.gz"):
                            if cand.is_file():
                                unpaired = _read_a3m_file(cand)
                                break
                    if paired is None:
                        for cand in (pre_path / "pairing.a3m", pre_path / "pairing.a3m.gz"):
                            if cand.is_file():
                                paired = _read_a3m_file(cand)
                                break
                if isinstance(unpaired, str) and unpaired.strip():
                    entry["unpairedMsa"] = _sanitize_a3m_text(unpaired)
                if isinstance(paired, str) and paired.strip():
                    entry["pairedMsa"] = _sanitize_a3m_text(paired)
            af3_sequences.append({"protein": entry})
            for copy_idx, cid in enumerate(ids, start=1):
                entity_copy_to_chain[(str(entity_idx), copy_idx)] = str(cid)
        elif "dnaSequence" in item:
            d = item["dnaSequence"]
            ids = list(d["id"]) if isinstance(d.get("id"), list) else [str(d.get("id") or f"D{entity_idx}")]
            entry = {"id": ids if len(ids) > 1 else ids[0], "sequence": str(d["sequence"])}
            if d.get("modifications"):
                entry["modifications"] = [
                    {
                        "modificationType": str(m["modificationType"]).removeprefix("CCD_"),
                        "basePosition": int(m["basePosition"]),
                    }
                    for m in d["modifications"]
                ]
            af3_sequences.append({"dna": entry})
            for copy_idx, cid in enumerate(ids, start=1):
                entity_copy_to_chain[(str(entity_idx), copy_idx)] = str(cid)
        elif "rnaSequence" in item:
            r = item["rnaSequence"]
            ids = list(r["id"]) if isinstance(r.get("id"), list) else [str(r.get("id") or f"R{entity_idx}")]
            entry = {"id": ids if len(ids) > 1 else ids[0], "sequence": str(r["sequence"])}
            if r.get("modifications"):
                entry["modifications"] = [
                    {
                        "modificationType": str(m["modificationType"]).removeprefix("CCD_"),
                        "basePosition": int(m["basePosition"]),
                    }
                    for m in r["modifications"]
                ]
            af3_sequences.append({"rna": entry})
            for copy_idx, cid in enumerate(ids, start=1):
                entity_copy_to_chain[(str(entity_idx), copy_idx)] = str(cid)
        elif "ligand" in item:
            lig = item["ligand"]
            ids = list(lig["id"]) if isinstance(lig.get("id"), list) else [str(lig.get("id") or f"L{entity_idx}")]
            raw_lig = str(lig["ligand"])
            entry = {"id": ids if len(ids) > 1 else ids[0]}
            if raw_lig.startswith("CCD_"):
                entry["ccdCodes"] = [raw_lig.removeprefix("CCD_")]
            else:
                entry["smiles"] = raw_lig
            af3_sequences.append({"ligand": entry})
            for copy_idx, cid in enumerate(ids, start=1):
                entity_copy_to_chain[(str(entity_idx), copy_idx)] = str(cid)
        elif "ion" in item:
            ion = item["ion"]
            ids = list(ion["id"]) if isinstance(ion.get("id"), list) else [str(ion.get("id") or f"I{entity_idx}")]
            code = str(ion["ion"]).removeprefix("CCD_")
            af3_sequences.append({"ligand": {"id": ids if len(ids) > 1 else ids[0], "ccdCodes": [code]}})
            for copy_idx, cid in enumerate(ids, start=1):
                entity_copy_to_chain[(str(entity_idx), copy_idx)] = str(cid)

    job: dict[str, Any] = {
        "name": str(task["name"]),
        "modelSeeds": [int(seed)],
        "sequences": af3_sequences,
        "dialect": "alphafold3",
        "version": 1,
    }
    bonds = []
    for b in task.get("covalent_bonds") or []:
        c1 = entity_copy_to_chain[(str(b["entity1"]), int(b["copy1"]))]
        c2 = entity_copy_to_chain[(str(b["entity2"]), int(b["copy2"]))]
        bonds.append([[c1, int(b["position1"]), str(b["atom1"])], [c2, int(b["position2"]), str(b["atom2"])]])
    if bonds:
        job["bondedAtomPairs"] = bonds
    return job


def prepare_colabfold_cuda_execution_snapshot(
    *,
    registry_path: Path,
    weights_root: Path,
    wrapper: Path,
    runtime_root: Path,
    receipt_path: Path,
) -> dict[str, Any]:
    """Verify staged colabfold-cuda OpenDDE v2 .int8.bin.zst logically (zero copy) and snapshot wrapper."""
    registry = json.loads(_stable_file_bytes(registry_path).decode("utf-8"))
    model_id = str(registry.get("model_id") or "").strip().lower()
    if "v1" in model_id or (model_id and model_id not in {"opendde_v2", "opendde"}):
        raise OpenDDEMappingError(f"OpenDDE v2-only policy rejected registry model_id {registry.get('model_id')!r}")
    rel_raw = str(registry.get("checkpoint_relative_path") or COLABFOLD_CUDA_OPENDDE_BLOB_RELPATH)
    rel = _relative(rel_raw)
    if rel != COLABFOLD_CUDA_OPENDDE_BLOB_RELPATH:
        raise OpenDDEMappingError(f"OpenDDE v2 colabfold_cuda requires {COLABFOLD_CUDA_OPENDDE_BLOB_RELPATH}, got {rel!r}")
    cf_root = weights_root.resolve(strict=True)
    ckpt_path = cf_root / Path(*PurePosixPath(rel).parts)
    raw_done = Path(f"{ckpt_path}.raw") / "done"
    if not ckpt_path.is_file() or ckpt_path.is_symlink() or not raw_done.is_file():
        raise OpenDDEMappingError(f"colabfold_cuda OpenDDE v2 weights unavailable: {ckpt_path}")
    ckpt_sha, ckpt_bytes = _stable_file_measurement(ckpt_path)
    expected_ckpt = str(registry.get("checkpoint_sha256") or "")
    if expected_ckpt and ckpt_sha != expected_ckpt:
        raise OpenDDEMappingError("colabfold_cuda OpenDDE v2 blob SHA256 disagrees with registry")
    if runtime_root.exists() or runtime_root.is_symlink():
        raise OpenDDEMappingError(f"execution snapshot root already exists: {runtime_root}")
    runtime_root.mkdir(parents=True)
    wrapper_dest = runtime_root / "bms-wrapper" / wrapper.name
    wrapper_dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(wrapper, wrapper_dest)
    os.chmod(wrapper_dest, 0o444)
    wrap_sha, wrap_bytes = _stable_file_measurement(wrapper_dest)
    receipt: dict[str, Any] = {
        "schema_name": "cm_opendde_execution_snapshot",
        "schema_version": 1,
        "status": "verified_before_execution",
        "runtime_backend": "colabfold_cuda",
        "checkpoint_sha256": ckpt_sha,
        "wrapper_sha256": wrap_sha,
        "checkpoint": {
            "source_path": rel,
            "snapshot_path": rel,
            "expected_sha256": ckpt_sha,
            "verified_snapshot": {"sha256": ckpt_sha, "bytes": ckpt_bytes, "logical_reference_only": True},
        },
        "wrapper": {
            "source_path": str(wrapper),
            "snapshot_path": str(wrapper_dest),
            "verified_snapshot": {"sha256": wrap_sha, "bytes": wrap_bytes},
        },
    }
    _atomic_json(receipt_path, receipt)
    return receipt


def build_colabfold_cuda_opendde_runtime_attestation(
    *,
    registry: Mapping[str, Any],
    image_receipt_path: Path,
    runtime_image: Path,
    checkpoint: Path,
    build_provenance: Mapping[str, Any],
    wrapper: Path,
    execution_receipt_path: Path,
    command: Sequence[str],
    global_artifacts: Sequence[Mapping[str, Any]],
    started_at: str,
    completed_at: str | None = None,
) -> dict[str, Any]:
    """Build and verify a sealed colabfold_cuda cm_opendde_runtime_attestation_v1."""
    validate_colabfold_cuda_build_provenance(build_provenance)
    img_sha, img_bytes = _stable_file_measurement(runtime_image)
    img_receipt_bytes = _stable_file_bytes(image_receipt_path)
    img_receipt_doc = json.loads(img_receipt_bytes.decode("utf-8"))
    ckpt_sha, ckpt_bytes = _stable_file_measurement(checkpoint)
    wrap_sha, wrap_bytes = _stable_file_measurement(wrapper)
    exec_bytes = _stable_file_bytes(execution_receipt_path)
    exec_doc = json.loads(exec_bytes.decode("utf-8"))
    if registry.get("container_digest") != f"sha256:{img_sha}":
        raise OpenDDEMappingError("colabfold_cuda OpenDDE v2 container_digest mismatch")
    if registry.get("checkpoint_sha256") and registry.get("checkpoint_sha256") != ckpt_sha:
        raise OpenDDEMappingError("colabfold_cuda OpenDDE v2 checkpoint_sha256 mismatch")
    prov = dict(build_provenance)
    prov_digest = canonical_sha256(prov)
    runtime_identity = (
        f"colabfold-cuda-sif-sha256:{img_sha}"
        f"+checkpoint-sha256:{ckpt_sha}"
        f"+cf-provenance-sha256:{prov_digest}"
        f"+wrapper-sha256:{wrap_sha}"
    )
    completed = completed_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    unsigned: dict[str, Any] = {
        "schema_name": "cm_opendde_runtime_attestation",
        "schema_version": 1,
        "status": "observed_and_verified",
        "runtime_backend": "colabfold_cuda",
        "model_version": "opendde_v2",
        "checkpoint_name": OPENDDE_V2_CHECKPOINT_NAME,
        "weights_license": OPENDDE_WEIGHTS_LICENSE,
        "code_license": OPENDDE_CODE_LICENSE,
        "v2_only": True,
        "runtime_image": {
            "sha256": img_sha,
            "bytes": img_bytes,
            "measurement": "in_container_sha256",
            "host_observed_source": dict(img_receipt_doc.get("observed_source") or {"sha256": img_sha}),
            "host_verified_snapshot": dict(img_receipt_doc.get("verified_snapshot") or {"sha256": img_sha, "bytes": img_bytes}),
            "receipt": {
                "schema_name": "cm_runtime_image_receipt",
                "schema_version": 1,
                "status": "verified_immutable_snapshot",
                "sha256": hashlib.sha256(img_receipt_bytes).hexdigest(),
                "bytes": len(img_receipt_bytes),
            },
        },
        "execution_snapshot": {
            "checkpoint_sha256": ckpt_sha,
            "wrapper_sha256": wrap_sha,
            "receipt_sha256": hashlib.sha256(exec_bytes).hexdigest(),
            "receipt_bytes": len(exec_bytes),
            "receipt": exec_doc,
        },
        "build_provenance": prov,
        "checkpoint": {
            "sha256": ckpt_sha,
            "bytes": ckpt_bytes,
            "relative_path": COLABFOLD_CUDA_OPENDDE_BLOB_RELPATH,
        },
        "wrapper": {
            "relative_path": wrapper.name,
            "sha256": wrap_sha,
            "bytes": wrap_bytes,
        },
        "backend_version": str(registry.get("backend_version") or "2.0.0"),
        "backend_commit": COLABFOLD_CUDA_UPSTREAM_COMMIT,
        "runtime_identity": runtime_identity,
        "container_digest": f"sha256:{img_sha}",
        "checkpoint_sha256": ckpt_sha,
        "model_id": "opendde_v2",
        "started_at": started_at,
        "completed_at": completed,
        "command": list(command),
        "global_artifacts": [dict(item) for item in global_artifacts],
    }
    sealed = {**unsigned, "attestation_sha256": canonical_sha256(unsigned)}
    validate_opendde_runtime_attestation(sealed)
    return sealed


def run_colabfold_cuda_opendde_ensemble(
    *,
    request: Mapping[str, Any],
    input_json_path: Path,
    native_root: Path,
    cf_weights_dir: Path,
    ccd_path: Path | None = None,
    cf_af3_bin: str = "cf-af3",
) -> None:
    """Run untouched cf-af3 --model=opendde_v2 on :ro weights into canonical predictions/ tree."""
    _assert_v2_only_request(request)
    tasks = json.loads(input_json_path.read_text(encoding="utf-8"))
    if not isinstance(tasks, list) or not tasks:
        raise OpenDDEMappingError("prepared OpenDDE input JSON must be a nonempty list")
    rp = request["runtime_policy"]
    fp = request["feature_policy"]
    use_default = bool(rp.get("use_default_params", True))
    n_cycle = 10 if use_default else int(rp.get("n_cycle", 10))
    n_step = 200 if use_default else int(rp.get("n_step", 200))
    recycles = max(0, n_cycle - 1)
    samples = int(request["samples_per_seed"])
    use_msa = bool(fp.get("protein_msa_enabled", False))
    root = native_root.resolve()
    predictions_root = root / "predictions"
    predictions_root.mkdir(parents=True, exist_ok=True)
    scratch = root / ".cf_af3_scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    ccd_cache = scratch / "ccd_cache"
    ccd_cache.mkdir(parents=True, exist_ok=True)

    try:
        for task in tasks:
            target_id = str(task["name"])
            for seed in request["ordered_seeds"]:
                seed_int = int(seed)
                af3_job = _opendde_task_to_af3_job(task, seed=seed_int, use_msa=use_msa)
                job_file = scratch / f"{target_id}_seed_{seed_int}.json"
                job_file.write_text(json.dumps(af3_job, indent=2), encoding="utf-8")
                out_dir_tmp = scratch / f"{target_id}_seed_{seed_int}_out"
                out_dir_tmp.mkdir(parents=True, exist_ok=True)
                out_stem = out_dir_tmp / target_id
                out_cif = out_dir_tmp / f"{target_id}.cif"
                cmd = [
                    cf_af3_bin,
                    f"--job={job_file}",
                    "--model=opendde_v2",
                    f"--weights-dir={cf_weights_dir}",
                    f"--ccd-dir={ccd_cache}",
                    f"--samples={samples}",
                    f"--seed={seed_int}",
                    f"--recycles={recycles}",
                    f"--steps={n_step}",
                    f"--out={out_cif}",
                ]
                if ccd_path is not None and ccd_path.is_file():
                    cmd.append(f"--ccd={ccd_path}")
                proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
                if proc.returncode != 0:
                    raise OpenDDEMappingError(
                        f"cf-af3 opendde_v2 failed (exit {proc.returncode}) for {target_id} seed {seed_int}: {proc.stderr[-1000:]}"
                    )
                dest_dir = predictions_root / target_id / f"seed_{seed_int}" / "predictions"
                dest_dir.mkdir(parents=True, exist_ok=True)
                for sample_idx in range(samples):
                    if samples == 1:
                        src_cif = out_cif
                        src_sum = Path(f"{out_stem}_summary_confidences.json")
                        src_full = Path(f"{out_stem}_confidences.json")
                    else:
                        src_cif = Path(f"{out_stem}_sample{sample_idx}.cif")
                        src_sum = Path(f"{out_stem}_sample{sample_idx}_summary_confidences.json")
                        src_full = Path(f"{out_stem}_sample{sample_idx}_confidences.json")
                    for src_p, dst_p in (
                        (src_cif, dest_dir / f"{target_id}_sample_{sample_idx}.cif"),
                        (src_sum, dest_dir / f"{target_id}_summary_confidence_sample_{sample_idx}.json"),
                        (src_full, dest_dir / f"{target_id}_full_data_sample_{sample_idx}.json"),
                    ):
                        if not src_p.is_file():
                            raise OpenDDEMappingError(f"cf-af3 missing expected OpenDDE output {src_p}")
                        shutil.copyfile(src_p, dst_p)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
