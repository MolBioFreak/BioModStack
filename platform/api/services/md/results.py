from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import statistics
from copy import deepcopy
from types import SimpleNamespace
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Mapping, Protocol, cast

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from paths import get_data_root
from services.scientific_artifacts.writer import ScientificArtifactError, descriptor_content_digest


class MDJobRecord(Protocol):
    id: str
    model_id: str
    output_dir: str | None
    child_output_dir: str | None
    params: Mapping[str, Any] | None
    provenance: Mapping[str, Any] | None


SCHEMA_ROOT = Path(__file__).resolve().parents[4] / "schemas"


@lru_cache(maxsize=2)
def _schema_validator(name: str) -> Draft202012Validator:
    payload = json.loads((SCHEMA_ROOT / name).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(payload)
    return Draft202012Validator(payload)


SHA256 = re.compile(r"^[0-9a-f]{64}$")
_GPU_INDEX_RE = re.compile(r"^\d+$")
RMSD_ANALYSIS_METHODS = frozenset({"md_backbone_rmsd_v1", "md_selection_rmsd_v1"})
MIN_CONVERGENCE_EFFECTIVE_SAMPLES = 5.0
MAX_REPLICAS = 64
MAX_ARTIFACTS = 1024
MAX_ANALYSIS_POINTS = 10_000
# minItems for timeseries.convergence_diagnostics (per replica, never pooled).
MIN_CONVERGENCE_FRAMES = 12
MAX_CONVERGENCE_BLOCK_CURVE_POINTS = 64
MAX_CONVERGENCE_ACF_LAGS = 64
MAX_RESIDUE_METRICS = 10_000


def completed_rmsd_reports(
    reports: Any,
    *,
    biased_replicas: set[int] | frozenset[int] | None = None,
) -> list[dict[str, Any]]:
    """Filter validated completed RMSD reports (backbone or custom selection).

    When ``biased_replicas`` is supplied, biased/umbrella-sampling window lanes are
    excluded so ensemble summaries never average across distinct biasing potentials.
    """
    if not isinstance(reports, list):
        return []
    excluded = biased_replicas or frozenset()
    result: list[dict[str, Any]] = []
    for item in reports:
        if (
            isinstance(item, Mapping)
            and item.get("status") == "completed"
            and item.get("method") in RMSD_ANALYSIS_METHODS
            and isinstance(item.get("summary"), Mapping)
        ):
            replica = item.get("replica")
            if isinstance(replica, int) and replica in excluded:
                continue
            if item.get("window_id") is not None and excluded:
                continue
            result.append(dict(item))
    return result


def _execution_placement_matches(
    requested_execution: Any,
    observed_execution: Any,
    *,
    qualified_gpu_offload: str | None = None,
) -> bool:
    if not isinstance(requested_execution, Mapping) or not isinstance(observed_execution, Mapping):
        return False
    if observed_execution == requested_execution:
        return True
    # The replica container exposes one scheduler-selected GPU as CUDA 0 and records
    # the host scheduler GPU index as placement metadata (`scheduler_gpu_id`). Any
    # non-negative integer GPU index assigned by the scheduler is valid placement.
    scheduler_gpu_id = observed_execution.get("scheduler_gpu_id")
    if scheduler_gpu_id is not None and (
        not isinstance(scheduler_gpu_id, str) or _GPU_INDEX_RE.fullmatch(scheduler_gpu_id) is None
    ):
        return False
    expected_execution = dict(requested_execution)
    if scheduler_gpu_id is not None:
        expected_execution["gpu_id"] = "0"
        expected_execution["scheduler_gpu_id"] = scheduler_gpu_id
    if observed_execution == expected_execution:
        return True
    if qualified_gpu_offload is not None:
        expected_with_policy = {**expected_execution, "gpu_offload": qualified_gpu_offload}
        if observed_execution == expected_with_policy:
            return True
    return False


def _replica_protocol_matches(
    requested: Mapping[str, Any],
    observed: Any,
    *,
    qualified_gpu_offload: str | None = None,
    replica_index: int = 0,
) -> bool:
    if requested.get("schema") == "bms.md.job.v3":
        from scripts.bms_md.native_config import lane_config
        requested = lane_config(requested, replica_index)
    if observed == requested:
        return True
    if requested.get("schema") in {"bms.md.job.v1", "bms.md.job.v3"} and isinstance(observed, Mapping):
        # Immutable snapshot identities must match; only placement fields (and
        # preparation-qualified GPU offload on v3) may differ.
        wanted = requested.get("input")
        actual = observed.get("input")
        if not isinstance(wanted, Mapping) or not isinstance(actual, Mapping):
            return False
        normalized = dict(actual)
        from scripts.bms_md.native_config import INPUT_FILE_FIELDS
        fields = INPUT_FILE_FIELDS if requested.get("schema") == "bms.md.job.v3" else ("structure", "coordinates", "topology")
        for field in fields:
            if wanted.get(field) == actual.get(field):
                continue
            digest, size = wanted.get(field + "_sha256"), wanted.get(field + "_bytes")
            if (not isinstance(wanted.get(field), str) or not wanted[field]
                    or not isinstance(actual.get(field), str) or not actual[field]
                    or not isinstance(digest, str) or SHA256.fullmatch(digest) is None
                    or type(size) is not int or size < 1
                    or actual.get(field + "_sha256") != digest
                    or type(actual.get(field + "_bytes")) is not int
                    or actual.get(field + "_bytes") != size):
                return False
            normalized[field] = wanted[field]
        wanted_closure, actual_closure = wanted.get("topology_closure"), actual.get("topology_closure")
        if wanted_closure != actual_closure:
            if not isinstance(wanted_closure, Mapping) or not isinstance(actual_closure, Mapping):
                return False
            members = wanted_closure.get("files")
            if (not isinstance(members, list) or (not members and requested.get("schema") != "bms.md.job.v3")
                    or not isinstance(wanted_closure.get("root"), str)
                    or not isinstance(actual_closure.get("root"), str)):
                return False
            for member in members:
                if (not isinstance(member, Mapping) or not isinstance(member.get("path"), str)
                        or PurePosixPath(member["path"]).is_absolute() or ".." in PurePosixPath(member["path"]).parts
                        or not isinstance(member.get("sha256"), str) or SHA256.fullmatch(member["sha256"]) is None
                        or type(member.get("bytes")) is not int or member["bytes"] < 0):
                    return False
            normalized["topology_closure"] = {**actual_closure, "root": wanted_closure["root"]}
        relocated = {**observed, "input": normalized}
        if relocated == requested:
            return True
        if not _execution_placement_matches(
            requested.get("execution"),
            relocated.get("execution"),
            qualified_gpu_offload=qualified_gpu_offload if requested.get("schema") == "bms.md.job.v3" else None,
        ):
            return False
        return {**relocated, "execution": requested.get("execution")} == requested
    if requested.get("schema") != "bms.md.job.v2" or not isinstance(observed, Mapping):
        return False
    if observed.get("schema") != "bms.md.job.v2":
        return False
    requested_input = requested.get("input")
    observed_input = observed.get("input")
    if not isinstance(requested_input, Mapping) or not isinstance(observed_input, Mapping):
        return False
    requested_sha = requested_input.get("structure_sha256")
    observed_sha = observed_input.get("structure_sha256")
    requested_bytes = requested_input.get("structure_bytes")
    observed_bytes = observed_input.get("structure_bytes")
    if (
        not isinstance(requested_sha, str)
        or SHA256.fullmatch(requested_sha) is None
        or observed_sha != requested_sha
        or type(requested_bytes) is not int
        or requested_bytes < 1
        or observed_bytes != requested_bytes
        or not isinstance(requested_input.get("structure"), str)
        or not isinstance(observed_input.get("structure"), str)
    ):
        return False
    normalized_observed = dict(observed)
    normalized_observed["input"] = {
        **observed_input,
        "structure": requested_input["structure"],
    }
    if normalized_observed == requested:
        return True
    if not _execution_placement_matches(
        requested.get("execution"),
        observed.get("execution"),
        qualified_gpu_offload=qualified_gpu_offload,
    ):
        return False
    return {**normalized_observed, "execution": requested.get("execution")} == requested


def _qualified_gpu_offload(root: Path, requested: Mapping[str, Any]) -> str | None:
    if requested.get("schema") not in {"bms.md.job.v2", "bms.md.job.v3"} or requested.get("engine") != "gromacs":
        return None
    manifest_path = root / "preparation" / "preparation_bundle" / "preparation_manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        manifest = _load_json(manifest_path, "MD_PREPARATION_POLICY_INVALID")
        if manifest.get("schema") == "bms.md.static-protonation-bundle.v1":
            return None
        profile = manifest.get("profile")
        runtime = manifest.get("runtime")
        source = manifest.get("source")
        preparation = manifest.get("preparation")
        chemistry = requested.get("chemistry")
        requested_input = requested.get("input")
        runtime_identity = chemistry.get("runtime_identity") if isinstance(chemistry, Mapping) else None
        policy = preparation.get("gromacs_gpu_offload") if isinstance(preparation, Mapping) else None
        valid = (
            manifest.get("schema") == "bms.md.preparation-bundle.v1"
            and isinstance(profile, Mapping)
            and isinstance(runtime, Mapping)
            and isinstance(source, Mapping)
            and isinstance(chemistry, Mapping)
            and isinstance(requested_input, Mapping)
            and isinstance(runtime_identity, Mapping)
            and profile.get("id") == chemistry.get("profile_id")
            and profile.get("sha256") == chemistry.get("profile_sha256")
            and runtime.get("image_sha256") == runtime_identity.get("sif_sha256")
            and source.get("sha256") == requested_input.get("structure_sha256")
            and source.get("bytes") == requested_input.get("structure_bytes")
            and policy in {"full", "full_forces", "none"}
        )
    except (AttributeError, TypeError, MDResultError) as exc:
        raise MDResultError(
            "MD_PREPARATION_POLICY_INVALID",
            "MD preparation policy is unavailable or invalid",
            409,
        ) from exc
    if not valid:
        raise MDResultError(
            "MD_PREPARATION_POLICY_INVALID",
            "MD preparation policy does not match the requested chemistry and input",
            409,
        )
    return str(policy)
MAX_TRAJECTORY_PLAYBACK_FRAMES = 10_000


class MDResultError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class ResolvedMDArtifact:
    artifact_id: str
    replica_index: int
    name: str
    path: Path
    bytes: int
    sha256: str
    semantic_role: str | None
    atom_order_identity: str | None
    selection_method: str | None
    source_frame: int | None
    time_ps: float | None
    source_trajectory_sha256: str | None


def _contained(root: Path, raw: str) -> Path:
    if not raw or raw.startswith("/") or "\\" in raw:
        raise MDResultError("MD_ARTIFACT_PATH_INVALID", "MD artifact path is not contained")
    relative = PurePosixPath(raw)
    if relative.as_posix() != raw or any(part in {"", ".", ".."} for part in relative.parts):
        raise MDResultError("MD_ARTIFACT_PATH_INVALID", "MD artifact path is not contained")
    root = root.absolute()
    # Preserve lexical components for component-wise O_NOFOLLOW opening.
    path = root.joinpath(*relative.parts)
    try:
        path.resolve().relative_to(root)
    except ValueError as exc:
        raise MDResultError("MD_ARTIFACT_PATH_INVALID", "MD artifact escapes the job-owned result root") from exc
    return path


def _assert_finite_json(value: Any, code: str) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise MDResultError(code, "MD result manifest contains a non-finite number")
    if isinstance(value, Mapping):
        for item in value.values():
            _assert_finite_json(item, code)
    elif isinstance(value, list):
        for item in value:
            _assert_finite_json(item, code)


def _load_json(path: Path, code: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise MDResultError(code, "MD result manifest is unavailable or invalid", 404) from exc
    if not isinstance(payload, dict):
        raise MDResultError(code, "MD result manifest must be an object")
    _assert_finite_json(payload, code)
    return payload


def _job_root(job: MDJobRecord) -> Path:
    if job.model_id != "molecular_dynamics":
        raise MDResultError("MD_JOB_REQUIRED", "Job is not a molecular-dynamics job", 404)
    raw = job.child_output_dir or job.output_dir
    if not raw:
        raise MDResultError("MD_RESULTS_ABSENT", "MD job has no result directory", 404)
    from paths import resolve_runtime_data_path
    root = resolve_runtime_data_path(raw).resolve()
    allowed_root = Path(os.getenv("BMS_MD_RESULT_ROOT") or get_data_root()).expanduser().resolve()
    try:
        root.relative_to(allowed_root)
    except ValueError as exc:
        raise MDResultError("MD_RESULTS_ROOT_FORBIDDEN", "MD job result directory is outside the admitted data root", 403) from exc
    if not root.is_dir():
        raise MDResultError("MD_RESULTS_ABSENT", "MD job result directory is unavailable", 404)
    return root


def _load_inventory(job: MDJobRecord, *, include_analysis: bool = True, _digests=None) -> tuple[Path, dict[str, Any], list[ResolvedMDArtifact]]:
    root = _job_root(job)
    aggregate = _load_json(root / "manifest.json", "MD_RESULTS_ABSENT")
    if aggregate.get("schema") != "bms.md.aggregate.v1" or aggregate.get("job_id") != job.id:
        raise MDResultError("MD_MANIFEST_JOB_MISMATCH", "MD aggregate manifest is not associated with this job")
    replicas = aggregate.get("replicas")
    if not isinstance(replicas, list) or len(replicas) > MAX_REPLICAS:
        raise MDResultError("MD_MANIFEST_INVALID", "MD replica inventory is invalid")
    inventory: list[ResolvedMDArtifact] = []
    for aggregate_replica in replicas:
        if not isinstance(aggregate_replica, Mapping):
            raise MDResultError("MD_MANIFEST_INVALID", "MD replica entry is invalid")
        replica_index = aggregate_replica.get("replica_index")
        if isinstance(replica_index, bool) or not isinstance(replica_index, int) or replica_index < 0:
            raise MDResultError("MD_MANIFEST_INVALID", "MD replica identity is invalid")
        manifest_path = root / "replicas" / f"replica_{replica_index}" / "manifest.json"
        manifest = _load_json(manifest_path, "MD_REPLICA_MANIFEST_INVALID")
        if (manifest.get("schema"), manifest.get("job_id"), manifest.get("replica_index")) != (
            "bms.md.run.v1", job.id, replica_index
        ):
            raise MDResultError("MD_MANIFEST_JOB_MISMATCH", "Replica manifest identity does not match this job")
        artifacts = manifest.get("artifacts")
        if not isinstance(artifacts, Mapping):
            raise MDResultError("MD_REPLICA_MANIFEST_INVALID", "Replica artifact inventory is invalid")
        for name, record in artifacts.items():
            if not isinstance(name, str) or not isinstance(record, Mapping):
                raise MDResultError("MD_REPLICA_MANIFEST_INVALID", "Replica artifact record is invalid")
            size, digest = record.get("bytes"), record.get("sha256")
            if isinstance(size, bool) or not isinstance(size, int) or size < 0 or not isinstance(digest, str) or not SHA256.fullmatch(digest):
                raise MDResultError("MD_REPLICA_MANIFEST_INVALID", "Replica artifact identity is invalid")
            path = _contained(manifest_path.parent, str(record.get("path") or ""))
            try:
                path.relative_to(root)
            except ValueError as exc:
                raise MDResultError("MD_ARTIFACT_PATH_INVALID", "Replica artifact is outside the job result root") from exc
            opaque_id = hashlib.sha256(f"{job.id}:{replica_index}:{name}:{digest}".encode("utf-8")).hexdigest()[:32]
            inventory.append(ResolvedMDArtifact(
                artifact_id=opaque_id, replica_index=replica_index, name=name,
                path=path, bytes=size, sha256=digest,
                semantic_role=record.get("semantic_role") if isinstance(record.get("semantic_role"), str) else None,
                atom_order_identity=record.get("atom_order_identity") if isinstance(record.get("atom_order_identity"), str) else None,
                selection_method=record.get("selection_method") if isinstance(record.get("selection_method"), str) else None,
                source_frame=record.get("source_frame") if type(record.get("source_frame")) is int else None,
                time_ps=float(record["time_ps"]) if type(record.get("time_ps")) in {int, float} else None,
                source_trajectory_sha256=record.get("source_trajectory_sha256")
                if isinstance(record.get("source_trajectory_sha256"), str) and SHA256.fullmatch(record["source_trajectory_sha256"])
                else None,
            ))
            if len(inventory) > MAX_ARTIFACTS:
                raise MDResultError("MD_MANIFEST_INVALID", "MD artifact inventory exceeds its bound")
        trajectory_hashes = {
            record.get("sha256")
            for record in artifacts.values()
            if isinstance(record, Mapping) and record.get("semantic_role") == "analysis_trajectory"
        }
        representative_records = [
            record
            for record in artifacts.values()
            if isinstance(record, Mapping) and record.get("semantic_role") == "representative_structure"
        ]
        unpaired_native_final = (optional_analysis(manifest.get("config"))
            and all(not record.get("source_trajectory_sha256") for record in representative_records)
            and (not trajectory_hashes or (manifest.get("job_schema") == "bms.md.job.v3"
                 and all(record.get("source_frame") is None for record in representative_records))))
        if representative_records and not unpaired_native_final and (
            len(trajectory_hashes) != 1
            or any(record.get("source_trajectory_sha256") not in trajectory_hashes for record in representative_records)
        ):
            raise MDResultError(
                "MD_REPRESENTATIVE_STRUCTURE_PROVENANCE_INVALID",
                "Replica final structure is not bound to the governed analysis trajectory",
                409,
            )
    if include_analysis:
        inventory += _analysis_inventory(root, aggregate, job, _digests=_digests)
        if len(inventory) > MAX_ARTIFACTS:
            raise MDResultError("MD_MANIFEST_INVALID", "MD artifact inventory exceeds its bound")
    return root, aggregate, inventory


def _analysis_inventory(root: Path, aggregate: Mapping[str, Any], job: MDJobRecord, *, _digests=None) -> list[ResolvedMDArtifact]:
    inventory: list[ResolvedMDArtifact] = []
    analysis_root = root / "analysis"
    for aggregate_replica in aggregate["replicas"]:
        replica_index = int(aggregate_replica["replica_index"])
        sidecar_path = analysis_root / f"md_analysis_replica_{replica_index}.artifacts.json"
        if not sidecar_path.is_file():
            continue
        sidecar = _load_json(sidecar_path, "MD_ANALYSIS_ARTIFACT_MANIFEST_INVALID")
        replica_manifest = root / "replicas" / f"replica_{replica_index}" / "manifest.json"
        if (
            sidecar.get("schema") != "bms.md.analysis-artifacts.v1"
            or sidecar.get("job_id") != job.id
            or sidecar.get("replica") != replica_index
            or sidecar.get("input_manifest_sha256") != (
                _invocation_digest(replica_manifest, _digests) if _digests is not None
                else _digest(replica_manifest))
        ):
            raise MDResultError("MD_ANALYSIS_ARTIFACT_MANIFEST_INVALID", "MD analysis artifact lineage is invalid")
        records = sidecar.get("artifacts")
        if not isinstance(records, Mapping):
            raise MDResultError("MD_ANALYSIS_ARTIFACT_MANIFEST_INVALID", "MD analysis artifact inventory is invalid")
        for name, record in records.items():
            if not isinstance(name, str) or not isinstance(record, Mapping):
                raise MDResultError("MD_ANALYSIS_ARTIFACT_MANIFEST_INVALID", "MD analysis artifact record is invalid")
            size, digest = record.get("bytes"), record.get("sha256")
            if isinstance(size, bool) or not isinstance(size, int) or size < 0 or not isinstance(digest, str) or not SHA256.fullmatch(digest):
                raise MDResultError("MD_ANALYSIS_ARTIFACT_MANIFEST_INVALID", "MD analysis artifact identity is invalid")
            path = _contained(analysis_root, str(record.get("path") or ""))
            opaque_id = hashlib.sha256(f"{job.id}:analysis:{replica_index}:{name}:{digest}".encode("utf-8")).hexdigest()[:32]
            inventory.append(ResolvedMDArtifact(
                artifact_id=opaque_id,
                replica_index=replica_index,
                name=name,
                path=path,
                bytes=size,
                sha256=digest,
                semantic_role=record.get("semantic_role") if isinstance(record.get("semantic_role"), str) else None,
                atom_order_identity=None,
                selection_method=None,
                source_frame=None,
                time_ps=None,
                source_trajectory_sha256=None,
            ))
            if len(inventory) > MAX_ARTIFACTS:
                raise MDResultError("MD_MANIFEST_INVALID", "MD artifact inventory exceeds its bound")
    return inventory


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def expected_analysis_implementation_sha256() -> str:
    repo_root = Path(__file__).resolve().parents[4]
    paths = [
        repo_root / "scripts" / "bms_md" / "analysis.py",
        repo_root / "scripts" / "bms_md" / "analyzers.py",
        repo_root / "scripts" / "bms_md" / "contract.py",
        repo_root / "schemas" / "md_analysis_v1.schema.json",
    ]
    digest = hashlib.sha256()
    for path in sorted(paths, key=lambda value: value.relative_to(repo_root).as_posix()):
        digest.update(path.relative_to(repo_root).as_posix().encode("utf-8") + b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _analysis_identity(payload: Mapping[str, Any]) -> str:
    scientific_content = {
        key: value
        for key, value in payload.items()
        if key not in {"created_at", "analysis_identity_sha256"}
    }
    encoded = json.dumps(scientific_content, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def resolve_artifact(job: MDJobRecord, artifact_id: str, *, verify: bool = True) -> ResolvedMDArtifact:
    if verify:
        artifact, handle = open_verified_artifact(job, artifact_id)
        handle.close()
        return artifact
    _root, _aggregate, inventory = _load_inventory(job, include_analysis=False)
    artifact = next((item for item in inventory if item.artifact_id == artifact_id), None)
    if artifact is None:
        _root, _aggregate, inventory = _load_inventory(job)
        artifact = next((item for item in inventory if item.artifact_id == artifact_id), None)
    if artifact is None:
        raise MDResultError("MD_ARTIFACT_UNKNOWN", "Unknown MD artifact", 404)
    if not artifact.path.is_file():
        raise MDResultError("MD_ARTIFACT_MISSING", "MD artifact is unavailable", 404)
    return artifact


def _open_artifact_beneath(root: Path, path: Path) -> int:
    try:
        relative = path.relative_to(root)
    except ValueError as exc:
        raise MDResultError("MD_ARTIFACT_PATH_INVALID", "MD artifact escapes the job result root", 403) from exc
    directory_descriptor = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        for component in relative.parts[:-1]:
            next_descriptor = os.open(
                component,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=directory_descriptor,
            )
            os.close(directory_descriptor)
            directory_descriptor = next_descriptor
        return os.open(
            relative.parts[-1],
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=directory_descriptor,
        )
    except OSError as exc:
        raise MDResultError("MD_ARTIFACT_MISSING", "MD artifact is unavailable", 404) from exc
    finally:
        os.close(directory_descriptor)


def result_record(job: MDJobRecord) -> MDJobRecord:
    """Detach only plain reader inputs before sending filesystem work to a thread."""
    return cast(MDJobRecord, SimpleNamespace(**{key: deepcopy(getattr(job, key, None)) for key in (
        'id', 'model_id', 'output_dir', 'child_output_dir', 'params', 'provenance',
    )}))


def open_verified_artifact(job: MDJobRecord, artifact_id: str) -> tuple[ResolvedMDArtifact, BinaryIO]:
    artifact = resolve_artifact(job, artifact_id, verify=False)
    return _open_verified_descriptor(_job_root(job), artifact)


def _open_verified_descriptor(root: Path, artifact: ResolvedMDArtifact) -> tuple[ResolvedMDArtifact, BinaryIO]:
    descriptor = _open_artifact_beneath(root, artifact.path)
    try:
        file_stat = os.fstat(descriptor)
        if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_size != artifact.bytes:
            raise MDResultError("MD_ARTIFACT_CHECKSUM_MISMATCH", "MD artifact no longer matches its immutable manifest", 409)
        try:
            consumed, digest = descriptor_content_digest(descriptor, scope=f"{root}:{artifact.sha256}")
        except ScientificArtifactError as exc:
            raise MDResultError("MD_ARTIFACT_CHECKSUM_MISMATCH", "MD artifact changed during verification", 409) from exc
        if consumed != artifact.bytes or digest != artifact.sha256:
            raise MDResultError("MD_ARTIFACT_CHECKSUM_MISMATCH", "MD artifact no longer matches its immutable manifest", 409)
        os.lseek(descriptor, 0, os.SEEK_SET)
        handle = os.fdopen(descriptor, "rb", closefd=True)
        descriptor = -1
        return artifact, handle
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def artifact_inventory(job: MDJobRecord) -> dict[str, Any]:
    _root, _aggregate, inventory = _load_inventory(job, include_analysis=False)
    analysis_error = None
    try:
        analysis_inventory = _analysis_inventory(_root, _aggregate, job)
        if len(inventory) + len(analysis_inventory) > MAX_ARTIFACTS:
            raise MDResultError("MD_MANIFEST_INVALID", "MD artifact inventory exceeds its bound")
        inventory += analysis_inventory
    except MDResultError as exc:
        analysis_error = {"code": exc.code, "message": str(exc)}
    return {
        "schema": "bms.md.artifact-inventory.v1", "job_id": job.id,
        "analysis_error": analysis_error,
        "source": "validated_job_owned_manifests", "bounded": True,
        "artifacts": [{
            "id": item.artifact_id, "replica": item.replica_index, "name": item.name,
            "bytes": item.bytes, "sha256": item.sha256, "semantic_role": item.semantic_role,
            "atom_order_identity": item.atom_order_identity,
            "selection_method": item.selection_method,
            "source_frame": item.source_frame,
            "time_ps": item.time_ps,
            "source_trajectory_sha256": item.source_trajectory_sha256,
            "format": item.path.suffix.lower().removeprefix("."),
            "content_url": f"/api/jobs/{job.id}/md/artifacts/{item.artifact_id}/content",
        } for item in inventory],
    }


def _invocation_digest(path: Path, digests: dict) -> str:
    identity = path.stat()
    key = (path, identity.st_dev, identity.st_ino, identity.st_size,
           identity.st_mtime_ns, identity.st_ctime_ns)
    if key not in digests:
        digests[key] = _digest(path)
    return digests[key]


def _wham_report(root: Path, aggregate: Mapping[str, Any], job: MDJobRecord):
    collection_path = root / "analysis" / "manifest.json"
    if not collection_path.is_file():
        return None
    collection = _load_json(collection_path, "MD_ANALYSIS_COLLECTION_INVALID")
    record = collection.get("wham")
    if record is None:
        return None
    if not isinstance(record, Mapping):
        raise MDResultError("MD_ANALYSIS_COLLECTION_INVALID", "WHAM artifact record must be an object", 409)
    if (collection.get("job_id") != job.id
            or collection.get("aggregate_manifest_sha256") != _digest(root / "manifest.json")):
        raise MDResultError("MD_ANALYSIS_REPORT_STALE", "WHAM collection does not bind these dynamics", 409)
    analysis_root = root / "analysis"
    path = _contained(analysis_root, str(record.get("path") or ""))
    with os.fdopen(_open_artifact_beneath(analysis_root, path), "rb") as handle:
        encoded = handle.read()
    if len(encoded) != record.get("bytes") or hashlib.sha256(encoded).hexdigest() != record.get("sha256"):
        raise MDResultError("MD_ANALYSIS_REPORT_STALE", "WHAM result changed", 409)
    try:
        result = json.loads(encoded)
    except (ValueError, UnicodeError) as exc:
        raise MDResultError("MD_ANALYSIS_REPORT_INVALID", "WHAM result is invalid", 409) from exc
    if not isinstance(result, dict):
        raise MDResultError("MD_ANALYSIS_REPORT_INVALID", "WHAM result is not an object", 409)
    _assert_finite_json(result, "MD_ANALYSIS_REPORT_INVALID")
    indices = {row["replica_index"] for row in aggregate["replicas"]}
    for source in result.get("inputs", []):
        index = source.get("replica")
        if index not in indices or source.get("manifest_sha256") != _digest(root / "replicas" / f"replica_{index}" / "manifest.json"):
            raise MDResultError("MD_ANALYSIS_REPORT_STALE", "WHAM window manifest changed", 409)
    return result


def _cphmd_titration_report(root: Path, aggregate: Mapping[str, Any], job: MDJobRecord):
    collection_path = root / "analysis" / "manifest.json"
    if not collection_path.is_file():
        return None
    collection = _load_json(collection_path, "MD_ANALYSIS_COLLECTION_INVALID")
    record = collection.get("cphmd_titration")
    if record is None:
        return None
    if not isinstance(record, Mapping):
        raise MDResultError("MD_ANALYSIS_COLLECTION_INVALID", "CpHMD titration artifact record must be an object", 409)
    if (collection.get("job_id") != job.id
            or collection.get("aggregate_manifest_sha256") != _digest(root / "manifest.json")):
        raise MDResultError("MD_ANALYSIS_REPORT_STALE", "CpHMD titration collection does not bind these dynamics", 409)
    analysis_root = root / "analysis"
    path = _contained(analysis_root, str(record.get("path") or ""))
    with os.fdopen(_open_artifact_beneath(analysis_root, path), "rb") as handle:
        encoded = handle.read()
    expected_bytes = record.get("bytes")
    if (expected_bytes is not None and (isinstance(expected_bytes, bool) or len(encoded) != expected_bytes)) or hashlib.sha256(encoded).hexdigest() != record.get("sha256"):
        raise MDResultError("MD_ANALYSIS_REPORT_STALE", "CpHMD titration result changed", 409)
    try:
        result = json.loads(encoded)
    except (ValueError, UnicodeError) as exc:
        raise MDResultError("MD_ANALYSIS_REPORT_INVALID", "CpHMD titration result is invalid", 409) from exc
    if not isinstance(result, dict):
        raise MDResultError("MD_ANALYSIS_REPORT_INVALID", "CpHMD titration result is not an object", 409)
    _assert_finite_json(result, "MD_ANALYSIS_REPORT_INVALID")
    if result.get("schema") != "bms.md.cphmd-titration.v1":
        raise MDResultError("MD_ANALYSIS_REPORT_INVALID", "CpHMD titration schema is invalid", 409)
    indices = {row["replica_index"] for row in aggregate["replicas"]}
    for source in result.get("inputs", []):
        if not isinstance(source, Mapping):
            continue
        index = source.get("replica")
        if index not in indices or source.get("manifest_sha256") != _digest(root / "replicas" / f"replica_{index}" / "manifest.json"):
            raise MDResultError("MD_ANALYSIS_REPORT_STALE", "CpHMD titration window manifest changed", 409)
    return result


def analysis_report(job: MDJobRecord, *, _inventory=None, _digests=None) -> dict[str, Any]:
    if not optional_analysis((job.params or {}).get("md_job_spec")):
        return _analysis_report(job, _inventory=_inventory, _digests=_digests)
    # Dynamics inventory errors remain dynamics errors, outside optional parsing.
    if _inventory is None:
        root, aggregate, inventory = _load_inventory(job, include_analysis=False, _digests=_digests)
    else:
        root, aggregate, inventory = _inventory
    try:
        if _inventory is None:
            inventory += _analysis_inventory(root, aggregate, job, _digests=_digests)
            if len(inventory) > MAX_ARTIFACTS:
                raise MDResultError("MD_MANIFEST_INVALID", "MD artifact inventory exceeds its bound")
        return _analysis_report(job, _inventory=(root, aggregate, inventory), _digests=_digests)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise MDResultError("MD_ANALYSIS_REPORT_INVALID",
                            f"Optional MD analysis could not be read: {type(exc).__name__}: {exc}", 409) from exc


def _analysis_report(job: MDJobRecord, *, _inventory=None, _digests=None) -> dict[str, Any]:
    digests = _digests if _digests is not None else {}
    root, aggregate, inventory = (_inventory if _inventory is not None
        else _load_inventory(job, _digests=digests))
    def digest(path):
        return _invocation_digest(path, digests)
    reports: list[dict[str, Any]] = []
    states: list[dict[str, Any]] = []
    for replica in aggregate["replicas"]:
        index = int(replica["replica_index"])
        path = root / "analysis" / f"md_analysis_replica_{index}.json"
        if not path.is_file():
            states.append({"replica": index, "status": "absent"})
            continue
        report_artifact = next(
            (item for item in inventory if item.replica_index == index and item.semantic_role == "md_analysis_report"),
            None,
        )
        if report_artifact is None or path != report_artifact.path or path.stat().st_size != report_artifact.bytes or digest(path) != report_artifact.sha256:
            raise MDResultError("MD_ANALYSIS_REPORT_STALE", "MD analysis report does not match its immutable artifact manifest", 409)
        report = _load_json(path, "MD_ANALYSIS_REPORT_INVALID")
        report_identity = report.get("analysis_identity_sha256")
        sidecar = _load_json(
            root / "analysis" / f"md_analysis_replica_{index}.artifacts.json",
            "MD_ANALYSIS_ARTIFACT_MANIFEST_INVALID",
        )
        if (
            report.get("schema") != "bms.md.analysis.v1"
            or report.get("replica") not in {index, None}
            or not isinstance(report_identity, str)
            or not SHA256.fullmatch(report_identity)
            or report_identity != _analysis_identity(report)
            or sidecar.get("analysis_identity_sha256") != report_identity
        ):
            raise MDResultError("MD_ANALYSIS_REPORT_INVALID", "MD analysis report identity is invalid")
        derived = report.get("derived_artifacts")
        sidecar_artifacts = sidecar.get("artifacts") if isinstance(sidecar, Mapping) else None
        if report.get("status") == "completed":
            if not isinstance(derived, Mapping) or set(derived) != {"timeseries", "residue_metrics"} or not isinstance(sidecar_artifacts, Mapping):
                raise MDResultError("MD_ANALYSIS_REPORT_INVALID", "MD analysis derived-artifact set is incomplete")
            for name, declared in derived.items():
                sidecar_record = sidecar_artifacts.get(name)
                if (
                    not isinstance(declared, Mapping)
                    or not isinstance(sidecar_record, Mapping)
                    or {key: declared.get(key) for key in ("path", "bytes", "sha256")}
                    != {key: sidecar_record.get(key) for key in ("path", "bytes", "sha256")}
                    or sidecar_record.get("semantic_role") != f"md_analysis_{name}"
                ):
                    raise MDResultError("MD_ANALYSIS_REPORT_INVALID", "MD analysis derived artifacts do not match their sidecar")
        points = report.get("points", [])
        if not isinstance(points, list) or len(points) > MAX_ANALYSIS_POINTS:
            raise MDResultError("MD_ANALYSIS_REPORT_INVALID", "MD analysis report exceeds its point bound")
        residue_metrics = report.get("residue_metrics", [])
        if not isinstance(residue_metrics, list) or len(residue_metrics) > MAX_RESIDUE_METRICS:
            raise MDResultError("MD_ANALYSIS_REPORT_INVALID", "MD analysis report exceeds its residue-metric bound")
        manifest_path = root / "replicas" / f"replica_{index}" / "manifest.json"
        inputs = report.get("inputs")
        if not isinstance(inputs, Mapping) or inputs.get("manifest_sha256") != digest(manifest_path):
            raise MDResultError("MD_ANALYSIS_REPORT_STALE", "MD analysis report is not bound to the current replica manifest", 409)
        if report.get("status") == "completed":
            tool = report.get("tool")
            if (
                not isinstance(tool, Mapping)
                or any(not isinstance(tool.get(key), str) or not SHA256.fullmatch(tool[key])
                       for key in ("runtime_sif_sha256", "implementation_sha256"))
            ):
                raise MDResultError("MD_ANALYSIS_REPORT_STALE", "MD analysis report recorded runtime or implementation identity is invalid", 409)
            replica_artifacts = [item for item in inventory if item.replica_index == index]
            topology = next((item for item in replica_artifacts if item.semantic_role == "analysis_topology"), None)
            trajectory = next((item for item in replica_artifacts if item.semantic_role == "analysis_trajectory"), None)
            atom_order = next((item for item in replica_artifacts if item.semantic_role == "atom_order_manifest"), None)
            if topology is None or trajectory is None or atom_order is None or (
                inputs.get("topology_sha256"),
                inputs.get("trajectory_sha256"),
                inputs.get("atom_order_manifest_sha256"),
                inputs.get("atom_order_identity"),
            ) != (
                topology.sha256,
                trajectory.sha256,
                atom_order.sha256,
                topology.atom_order_identity,
            ) or atom_order.atom_order_identity != topology.atom_order_identity:
                raise MDResultError("MD_ANALYSIS_REPORT_STALE", "MD analysis report inputs do not match current artifacts", 409)
        pull_source = report.get("pull_source")
        if pull_source is not None:
            source = next((item for item in inventory if item.replica_index == index and item.semantic_role == "pull_coordinates"), None)
            if source is None or source.sha256 != pull_source.get("sha256"):
                raise MDResultError("MD_ANALYSIS_REPORT_STALE", "Pull trace does not bind the native output", 409)
        constant_ph = report.get("constant_ph")
        if constant_ph is not None:
            if (
                not isinstance(constant_ph, Mapping)
                or constant_ph.get("schema") != "bms.md.cphmd-analysis.v1"
                or constant_ph.get("backend") not in {"phbuilder", "fmm"}
                or isinstance(constant_ph.get("ph"), bool)
                or not isinstance(constant_ph.get("ph"), (int, float))
                or not (0.0 <= float(constant_ph["ph"]) <= 14.0)
                or not isinstance(constant_ph.get("sites"), list)
            ):
                raise MDResultError("MD_ANALYSIS_REPORT_INVALID", "MD analysis constant_ph report is invalid")
        reports.append(report)
        states.append({"replica": index, "status": report.get("status", "failed"),
                       "failure": report.get("failure"), "reason": report.get("reason"),
                       "pull_error": report.get("pull_error")})
    biased_replicas: set[int] = set()
    job_spec = (job.params or {}).get("md_job_spec") if isinstance(job.params, Mapping) else None
    if isinstance(job_spec, Mapping) and isinstance(job_spec.get("windows"), list) and job_spec["windows"]:
        for aggregate_replica in aggregate["replicas"]:
            biased_replicas.add(int(aggregate_replica["replica_index"]))
    else:
        for aggregate_replica in aggregate["replicas"]:
            idx = int(aggregate_replica["replica_index"])
            replica_manifest_path = root / "replicas" / f"replica_{idx}" / "manifest.json"
            try:
                replica_manifest = _load_json(replica_manifest_path, "MD_REPLICA_MANIFEST_INVALID")
            except MDResultError:
                replica_manifest = {}
            if replica_manifest.get("window_id") is not None or (replica_manifest.get("config") or {}).get("window_id") is not None:
                biased_replicas.add(idx)
    completed_reports = completed_rmsd_reports(reports, biased_replicas=biased_replicas)
    replica_means = [float(report["summary"]["mean"]) for report in completed_reports]
    replica_finals = [float(report["summary"]["final"]) for report in completed_reports]
    ensemble = {
        "statistical_unit": "replica",
        "frame_pooling": False,
        "completed_replicas": len(completed_reports),
        "excluded_biased_windows": len(completed_rmsd_reports(reports)) - len(completed_reports),
        "mean_of_replica_mean_rmsd_angstrom": statistics.fmean(replica_means) if replica_means else None,
        "sample_stdev_of_replica_mean_rmsd_angstrom": statistics.stdev(replica_means) if len(replica_means) >= 2 else None,
        "mean_of_replica_final_rmsd_angstrom": statistics.fmean(replica_finals) if replica_finals else None,
        "sample_stdev_of_replica_final_rmsd_angstrom": statistics.stdev(replica_finals) if len(replica_finals) >= 2 else None,
    }
    overall = "absent" if not reports else ("completed" if all(item["status"] in {"completed", "not_applicable"} for item in states) else "partial")
    if reports and all(item["status"] == "failed" for item in states):
        overall = "failed"
    collection_state = None
    collection_path = root / "analysis" / "manifest.json"
    if optional_analysis((job.params or {}).get("md_job_spec")) and collection_path.is_file():
        collection = _load_json(collection_path, "MD_ANALYSIS_COLLECTION_INVALID")
        if collection.get("job_id") != job.id or collection.get("aggregate_manifest_sha256") != digest(root / "manifest.json"):
            raise MDResultError("MD_ANALYSIS_REPORT_STALE", "Analysis collection does not bind these dynamics", 409)
        errors = collection.get("collection_errors", [])
        if not isinstance(errors, list) or any(not isinstance(error, Mapping)
                or any(not isinstance(error.get(key), str) for key in ("code", "message")) for error in errors):
            raise MDResultError("MD_ANALYSIS_COLLECTION_INVALID", "Analysis collection errors are malformed", 409)
        collection_state = {key: collection.get(key) for key in ("status", "completed_analysis_children", "failed_analysis_children", "cancelled_analysis_children", "collection_errors")}
        if collection.get("failed_analysis_children") or collection.get("cancelled_analysis_children"):
            overall = "partial" if reports and overall != "failed" else "failed"
    wham = _wham_report(root, aggregate, job) if optional_analysis((job.params or {}).get("md_job_spec")) else None
    cphmd_titration = _cphmd_titration_report(root, aggregate, job)
    if ((wham and wham.get("status") == "failed")
            or (cphmd_titration and cphmd_titration.get("status") == "failed")
            or any(report.get("pull_error") or any(item.get("status") == "failed" for item in report.get("specialized_analyzers", [])) for report in reports)):
        overall = "partial" if reports and overall != "failed" else "failed"
    payload = {
        "schema": "bms.md.analysis-report-set.v1", "job_id": job.id,
        "source": "validated_job_owned_analysis_reports", "status": overall,
        "bounded": True, "replica_states": states, "reports": reports,
        "collection": collection_state,
        "ensemble": ensemble,
        "wham": wham,
        "cphmd_titration": cphmd_titration,
        "preparation_vs_production": build_md_preparation_vs_production(
            job, root=root, inventory=inventory, reports=reports,
        ),
        "evidence": {
            "status": "insufficient_evidence",
            "reason": "RMSD/RMSF/Rg traces and replica summaries do not by themselves establish equilibrium or population-level certainty",
            "frames_are_independent_replicates": False,
        },
    }
    return payload



_KNOWN_TIME_UNITS = frozenset({"fs", "ps", "ns", "us", "ms", "s"})
_PREPARATION_STAGE_NAMES = frozenset({"em", "minimize", "minimization", "energy_minimization", "nvt", "npt", "equilibration", "equil", "prep", "preparation", "relax", "relaxation"})
_MINIMIZATION_INTEGRATORS = frozenset({"steep", "cg", "l-bfgs"})
_BACKBONE_ATOMS = frozenset({"N", "CA", "C", "O"})


def extract_md_reference_and_protocol(
    job: Any,
    *,
    normalized_request: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Separate intended parent reference, consumed starting structure, and prep/prod stages."""
    params = getattr(job, "params", None)
    params_map = params if isinstance(params, Mapping) else {}
    source_prov = params_map.get("md_source_provenance")
    prov = source_prov if isinstance(source_prov, Mapping) else {}
    intent = params_map.get("intent")
    intent_map = intent if isinstance(intent, Mapping) else {}
    md_spec = normalized_request
    if md_spec is None:
        raw_spec = params_map.get("md_job_spec") or params_map.get("md_config")
        md_spec = raw_spec if isinstance(raw_spec, Mapping) else {}
    spec_input = md_spec.get("input") if isinstance(md_spec.get("input"), Mapping) else {}

    original_sha = (
        prov.get("original_sha256")
        or prov.get("authoritative_structure_sha256")
        or prov.get("artifact_sha256")
    )
    consumed_sha = (
        prov.get("consumed_sha256")
        or prov.get("source_sha256")
        or spec_input.get("structure_sha256")
    )
    model_number = prov.get("model_number")
    if model_number is None and isinstance(prov.get("candidate_ref"), Mapping):
        cand = prov["candidate_ref"]
        doc = cand.get("document") if isinstance(cand.get("document"), Mapping) else {}
        model_number = doc.get("model") if doc.get("model") is not None else cand.get("model")
    if model_number is None and isinstance(prov.get("source_ref"), Mapping):
        model_number = prov["source_ref"].get("model_number")

    source_ref = prov.get("source_ref") or intent_map.get("source_ref")
    source_job_id = (
        prov.get("source_job_id")
        or prov.get("owner_job_id")
        or params_map.get("selection_source_job_id")
        or getattr(job, "selection_source_job_id", None)
    )
    lineage_root = (
        prov.get("lineage_root_job_id")
        or params_map.get("lineage_root_job_id")
        or getattr(job, "lineage_root_job_id", None)
    )
    source_design_id = prov.get("source_design_id") or prov.get("design_id") or params_map.get("source_design_id")
    source_artifact_id = prov.get("source_artifact_id") or prov.get("artifact_id")
    snapshot_info = prov.get("snapshot") if isinstance(prov.get("snapshot"), Mapping) else {}

    intended_reference = {
        "role": "intended_parent_reference",
        "source_ref": deepcopy(source_ref) if isinstance(source_ref, Mapping) else None,
        "candidate_ref": deepcopy(prov.get("candidate_ref")) if isinstance(prov.get("candidate_ref"), Mapping) else None,
        "source_job_id": source_job_id,
        "lineage_root_job_id": lineage_root,
        "source_design_id": source_design_id,
        "source_artifact_id": source_artifact_id,
        "cm_request_id": prov.get("cm_request_id"),
        "cm_candidate_id": prov.get("cm_candidate_id"),
        "model_number": model_number,
        "original_sha256": original_sha,
        "original_format": prov.get("original_format"),
        "label": prov.get("label") or (intent_map.get("name") if isinstance(intent_map.get("name"), str) else None),
    }
    consumed_starting_structure = {
        "role": "consumed_starting_structure",
        "sha256": consumed_sha,
        "bytes": snapshot_info.get("structure_bytes") or spec_input.get("structure_bytes"),
        "model_number": model_number,
        "relative_path": snapshot_info.get("structure") or spec_input.get("structure"),
        "differs_from_original_document": bool(original_sha and consumed_sha and original_sha != consumed_sha),
    }

    prep_stages: list[dict[str, Any]] = []
    prod_stages: list[dict[str, Any]] = []
    raw_stages = md_spec.get("stages")
    if isinstance(raw_stages, list):
        for idx, stage in enumerate(raw_stages):
            if not isinstance(stage, Mapping):
                continue
            name = str(stage.get("name") or f"stage_{idx}")
            low = name.strip().lower()
            mdp = stage.get("mdp") if isinstance(stage.get("mdp"), Mapping) else {}
            integrator = str(mdp.get("integrator", "md")).strip().lower()
            dur_ps = None
            if integrator not in _MINIMIZATION_INTEGRATORS:
                try:
                    dur_ps = max(0, int(mdp["nsteps"])) * float(mdp["dt"])
                except (KeyError, TypeError, ValueError):
                    dur_ps = None
            is_prep = (
                integrator in _MINIMIZATION_INTEGRATORS
                or low in _PREPARATION_STAGE_NAMES
                or any(tok in low for tok in ("min", "equil", "nvt", "npt", "prep", "relax"))
            )
            entry = {
                "name": name,
                "phase": "preparation" if is_prep else "production",
                "integrator": integrator,
                "duration_ps": dur_ps,
            }
            if is_prep:
                prep_stages.append(entry)
            else:
                prod_stages.append(entry)
    elif isinstance(raw_stages, Mapping):
        production = raw_stages.get("production") if isinstance(raw_stages.get("production"), Mapping) else {}
        timestep_fs = _finite_float(production.get("timestep_fs"))
        for stage_name in ("minimization", "em", "nvt", "npt", "equilibration", "production"):
            stage_cfg = raw_stages.get(stage_name)
            if not isinstance(stage_cfg, Mapping) or stage_cfg.get("enabled") is False:
                continue
            steps = stage_cfg.get("steps")
            dur_ps = None
            if stage_name not in {"minimization", "em"} and timestep_fs is not None and isinstance(steps, int) and not isinstance(steps, bool):
                dur_ps = float(steps) * timestep_fs / 1000.0
            entry = {
                "name": stage_name,
                "phase": "production" if stage_name == "production" else "preparation",
                "duration_ps": dur_ps,
            }
            if stage_name == "production":
                prod_stages.append(entry)
            else:
                prep_stages.append(entry)

    protocol_stages = {
        "preparation_stages": prep_stages,
        "production_stages": prod_stages,
        "declared_preparation_duration_ps": sum(float(s["duration_ps"]) for s in prep_stages if isinstance(s.get("duration_ps"), (int, float))),
        "declared_production_duration_ps": sum(float(s["duration_ps"]) for s in prod_stages if isinstance(s.get("duration_ps"), (int, float))),
        "time_unit": "ps",
    }
    return {
        "intended_reference": intended_reference,
        "consumed_starting_structure": consumed_starting_structure,
        "protocol_stages": protocol_stages,
    }


def _extract_backbone_coords_from_file(path: Path) -> list[tuple[tuple[str, int, str, str], tuple[float, float, float]]] | None:
    """Read ordered backbone/CA coordinates from a bounded regular PDB or mmCIF file."""
    if not path.is_file() or path.is_symlink():
        return None
    suffix = path.suffix.lower()
    if suffix not in {".pdb", ".cif", ".mmcif"}:
        return None
    try:
        if path.stat().st_size > 16 * 1024 * 1024:
            return None
        text = path.read_text(encoding="utf-8", errors="strict")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        import io
        if suffix == ".pdb":
            from Bio.PDB.PDBParser import PDBParser
            structure = PDBParser(QUIET=True).get_structure("s", io.StringIO(text))
        else:
            from Bio.PDB.MMCIFParser import MMCIFParser
            structure = MMCIFParser(QUIET=True).get_structure("s", io.StringIO(text))
        models = list(structure)
        if not models:
            return None
        coords: list[tuple[tuple[str, int, str, str], tuple[float, float, float]]] = []
        for chain in models[0]:
            cid = str(chain.id or "A").strip()
            for residue in chain:
                if residue.id[0] != " ":
                    continue
                resid = int(residue.id[1])
                ins = str(residue.id[2] or "").strip()
                for atom in residue:
                    name = str(atom.get_name() or "").strip().upper()
                    if name in _BACKBONE_ATOMS:
                        xyz = atom.get_coord()
                        coords.append(((cid, resid, ins, name), (float(xyz[0]), float(xyz[1]), float(xyz[2]))))
        return coords or None
    except Exception:
        return None


def _kabsch_rmsd_angstrom(
    coords_a: list[tuple[float, float, float]],
    coords_b: list[tuple[float, float, float]],
) -> float | None:
    """Proper-rotation Kabsch RMSD (det(R) == +1, never reflection) in angstroms."""
    if len(coords_a) != len(coords_b) or len(coords_a) < 3:
        return None
    try:
        import numpy as np
        p = np.asarray(coords_a, dtype=np.float64)
        q = np.asarray(coords_b, dtype=np.float64)
        if not (np.all(np.isfinite(p)) and np.all(np.isfinite(q))):
            return None
        p_c = p - p.mean(axis=0)
        q_c = q - q.mean(axis=0)
        cov = p_c.T @ q_c
        u, _s, vt = np.linalg.svd(cov)
        d = 1.0 if np.linalg.det(vt.T @ u.T) >= 0.0 else -1.0
        rot = vt.T @ np.diag([1.0, 1.0, d]) @ u.T
        aligned = p_c @ rot.T
        diff = aligned - q_c
        val = float(np.sqrt(np.mean(np.sum(diff * diff, axis=1))))
        return val if math.isfinite(val) else None
    except Exception:
        return None


def _compute_on_disk_preparation_displacement(
    root: Path,
    job: MDJobRecord,
    replica_artifacts: list[ResolvedMDArtifact],
    *,
    selection: str | None = None,
) -> dict[str, Any] | None:
    """Measure Kabsch RMSD between consumed starting structure and post-preparation frame 0 when both exist."""
    params = job.params if isinstance(job.params, Mapping) else {}
    prov = params.get("md_source_provenance") if isinstance(params.get("md_source_provenance"), Mapping) else {}
    spec = params.get("md_job_spec") if isinstance(params.get("md_job_spec"), Mapping) else {}
    spec_input = spec.get("input") if isinstance(spec.get("input"), Mapping) else {}
    snapshot = prov.get("snapshot") if isinstance(prov.get("snapshot"), Mapping) else {}
    raw_start = snapshot.get("structure") or spec_input.get("structure")
    start_path: Path | None = None
    if isinstance(raw_start, str) and raw_start.strip():
        candidate = Path(raw_start)
        if not candidate.is_absolute():
            try:
                start_path = _contained(root, raw_start)
            except MDResultError:
                start_path = None
        else:
            try:
                resolved_candidate = candidate.resolve(strict=True)
                resolved_candidate.relative_to(root)
                start_path = resolved_candidate
            except (OSError, ValueError):
                start_path = None
    post_prep = next(
        (item for item in replica_artifacts if item.semantic_role in {"post_preparation_structure", "equilibrated_structure", "analysis_topology"}),
        None,
    )
    if start_path is None or post_prep is None:
        return None
    start_coords = _extract_backbone_coords_from_file(start_path)
    prep_coords = _extract_backbone_coords_from_file(post_prep.path)
    if not start_coords or not prep_coords:
        return None
    prep_by_key = {key: xyz for key, xyz in prep_coords}
    matched_a: list[tuple[float, float, float]] = []
    matched_b: list[tuple[float, float, float]] = []
    for key, xyz in start_coords:
        if key in prep_by_key:
            matched_a.append(xyz)
            matched_b.append(prep_by_key[key])
    if len(matched_a) < 3:
        return None
    rmsd = _kabsch_rmsd_angstrom(matched_a, matched_b)
    if rmsd is None:
        return None
    sel_label = selection or "protein and backbone"
    return {
        "value_angstrom": round(rmsd, 6),
        "atom_count": len(matched_a),
        "fit_selection": sel_label,
        "measure_selection": sel_label,
        "method": "kabsch_superpose",
        "unit": "angstrom",
        "reference_from": "consumed_starting_structure",
        "reference_to": "post_preparation_frame_0",
    }


def _ols_slope(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) != len(ys) or len(xs) < 2:
        return None
    mean_x = statistics.fmean(xs)
    mean_y = statistics.fmean(ys)
    denom = sum((x - mean_x) ** 2 for x in xs)
    if denom <= 0.0:
        return 0.0
    numer = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    slope = numer / denom
    return float(slope) if math.isfinite(slope) else None


def analyze_trajectory_timeline(
    points: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...],
    *,
    time_unit: str | None = "ps",
    segments: list[Mapping[str, Any]] | None = None,
    replica: Any = None,
    condition: Mapping[str, Any] | None = None,
    reference_mode: str | None = None,
    fit_selection: str | None = None,
    measure_selection: str | None = None,
    intended_reference_displacement_angstrom: float | None = None,
    diagnostic_omitted_frame_zero: bool = False,
) -> dict[str, Any]:
    """Analyze MD production trajectory temporal integrity and prep-vs-production displacement.

    Never derives a timeline from file order and never drops frame 0 from the population denominator.
    """
    unit_raw = str(time_unit).strip().lower() if isinstance(time_unit, str) and time_unit.strip() else "unknown"
    unit_known = unit_raw in _KNOWN_TIME_UNITS
    effective_unit = unit_raw if unit_known else "unknown"
    sel_label = fit_selection or measure_selection or "protein and backbone"
    fit_sel = fit_selection or sel_label
    meas_sel = measure_selection or sel_label

    omissions: list[dict[str, Any]] = []
    parsed: list[dict[str, Any]] = []
    explicit_segments_present = any(
        isinstance(pt, Mapping) and (pt.get("segment_index") is not None or pt.get("segment_id") is not None)
        for pt in points
    )
    inferred_segment = 0
    prev_raw_time: float | None = None
    prev_raw_frame: int | None = None
    out_of_order_count = 0
    restart_count = 0
    seen_segment_order: list[Any] = []

    for raw_idx, pt in enumerate(points):
        if not isinstance(pt, Mapping):
            omissions.append({"scope": "observation", "index": raw_idx, "reason": "malformed_record", "population_denominator_changed": False})
            continue
        raw_t = pt.get("time_ps") if "time_ps" in pt else pt.get("time")
        t_val = _finite_float(raw_t)
        if t_val is None:
            omissions.append({"scope": "observation", "index": raw_idx, "reason": "missing_timestamp", "population_denominator_changed": False})
            continue
        raw_frame = pt.get("source_frame")
        source_frame = raw_frame if isinstance(raw_frame, int) and not isinstance(raw_frame, bool) else None
        if explicit_segments_present:
            seg_key = pt.get("segment_index") if pt.get("segment_index") is not None else pt.get("segment_id")
            if seg_key not in seen_segment_order:
                if seen_segment_order:
                    restart_count += 1
                seen_segment_order.append(seg_key)
        else:
            is_restart = bool(pt.get("restart")) or (
                prev_raw_time is not None
                and t_val == 0.0
                and prev_raw_time > 0.0
                and (source_frame is None or source_frame == 0 or (prev_raw_frame is not None and source_frame <= prev_raw_frame))
            )
            if is_restart:
                inferred_segment += 1
                restart_count += 1
            elif prev_raw_time is not None and t_val < prev_raw_time:
                out_of_order_count += 1
            seg_key = inferred_segment
            if seg_key not in seen_segment_order:
                seen_segment_order.append(seg_key)
        prev_raw_time = t_val
        prev_raw_frame = source_frame
        parsed.append({
            "raw_index": raw_idx,
            "segment": seg_key,
            "source_frame": source_frame,
            "time": t_val,
            "rmsd": _finite_float(pt.get("rmsd_angstrom")),
            "rmsd_intended": _finite_float(pt.get("rmsd_to_intended_reference_angstrom")),
            "rmsd_actual": _finite_float(pt.get("rmsd_to_actual_start_angstrom")),
        })

    # Check intra-segment ordering when explicit segment ids were supplied
    if explicit_segments_present:
        last_by_seg: dict[Any, float] = {}
        for row in parsed:
            seg = row["segment"]
            if seg in last_by_seg and row["time"] < last_by_seg[seg]:
                out_of_order_count += 1
            last_by_seg[seg] = row["time"]

    # Sort within each declared segment by explicit timestamp (never file order)
    seg_rank = {seg: idx for idx, seg in enumerate(seen_segment_order)}
    ordered = sorted(
        parsed,
        key=lambda row: (seg_rank.get(row["segment"], 0), row["time"], row["source_frame"] if row["source_frame"] is not None else row["raw_index"]),
    )

    # Detect duplicates, gaps, and continuous intra-segment duration
    duplicate_timestamps: list[dict[str, Any]] = []
    intra_positive_dts: list[tuple[Any, float, float, float]] = []
    for prev_row, curr_row in zip(ordered, ordered[1:]):
        if prev_row["segment"] != curr_row["segment"]:
            continue
        dt = curr_row["time"] - prev_row["time"]
        if dt == 0.0:
            duplicate_timestamps.append({"segment": curr_row["segment"], "time": curr_row["time"]})
        elif dt > 0.0:
            intra_positive_dts.append((curr_row["segment"], prev_row["time"], curr_row["time"], dt))

    gaps: list[dict[str, Any]] = []
    continuous_duration = 0.0
    if intra_positive_dts:
        dts = [entry[3] for entry in intra_positive_dts]
        nominal_dt = statistics.median(dts) if len(dts) >= 2 else dts[0]
        gap_threshold = nominal_dt * 2.5 if len(dts) >= 2 and nominal_dt > 0.0 else math.inf
        for seg, t0, t1, dt in intra_positive_dts:
            if dt > gap_threshold:
                gaps.append({"segment": seg, "from_time": t0, "to_time": t1, "delta": dt})
            else:
                continuous_duration += dt

    if duplicate_timestamps:
        omissions.append({
            "scope": "timeline_interval",
            "reason": "duplicate_timestamp",
            "omitted_count": len(duplicate_timestamps),
            "population_denominator_changed": False,
        })
    if gaps:
        omissions.append({
            "scope": "timeline_interval",
            "reason": "sampling_gap",
            "omitted_count": len(gaps),
            "population_denominator_changed": False,
        })
    if not unit_known:
        omissions.append({
            "scope": "timeline_unit",
            "reason": "unknown_time_unit",
            "omitted_count": 0,
            "population_denominator_changed": False,
        })
    if segments and len(segments) > 1:
        restart_count = max(restart_count, len(segments) - 1)

    population_frame_count = len(ordered)
    if diagnostic_omitted_frame_zero and population_frame_count > 0:
        omissions.append({
            "scope": "convergence_diagnostic",
            "reason": "deterministic_self_reference_frame_zero",
            "omitted_count": 1,
            "population_denominator_changed": False,
            "population_frame_count": population_frame_count,
        })
    diagnostic_frame_count = max(0, population_frame_count - 1) if diagnostic_omitted_frame_zero else population_frame_count

    first_row = ordered[0] if ordered else None
    ref_norm = str(reference_mode or "").strip().lower()
    has_explicit_intended = any(row["rmsd_intended"] is not None for row in ordered)
    has_explicit_actual = any(row["rmsd_actual"] is not None for row in ordered)
    first_rmsd = first_row["rmsd"] if first_row is not None else None
    primary_is_intended = (
        ref_norm in {"intended_reference", "starting_structure", "consumed_starting_structure"}
        or (ref_norm != "first_admitted_frame" and first_rmsd is not None and first_rmsd > 0.0)
    )

    intended_series = [
        (row["time"], row["rmsd_intended"] if row["rmsd_intended"] is not None else (row["rmsd"] if primary_is_intended else None))
        for row in ordered
    ]
    intended_pairs = [(t, v) for t, v in intended_series if v is not None]
    actual_series = [
        (row["time"], row["rmsd_actual"] if row["rmsd_actual"] is not None else (row["rmsd"] if not primary_is_intended else None))
        for row in ordered
    ]
    actual_pairs = [(t, v) for t, v in actual_series if v is not None]

    prep_disp_value = intended_reference_displacement_angstrom
    if prep_disp_value is None and intended_pairs:
        prep_disp_value = intended_pairs[0][1]

    # Compute production drift without conflating initial preparation displacement
    drift_pairs: list[tuple[float, float]] = []
    drift_basis = "unavailable"
    if actual_pairs:
        # When actual_pairs starts at deterministic 0.0 self-reference and has >2 points,
        # compute production drift over t > t0 while keeping frame 0 in the population.
        if len(actual_pairs) >= 3 and actual_pairs[0][1] == 0.0:
            drift_pairs = actual_pairs[1:]
        else:
            drift_pairs = actual_pairs
        drift_basis = "actual_start_post_preparation"
    elif intended_pairs:
        drift_pairs = intended_pairs
        drift_basis = "intended_reference_post_preparation_trace"

    # Deduplicate same-timestamp points only for OLS time-slope calculation (never from population)
    slope_xs: list[float] = []
    slope_ys: list[float] = []
    seen_t: set[float] = set()
    for t_val, y_val in drift_pairs:
        if t_val in seen_t:
            continue
        seen_t.add(t_val)
        slope_xs.append(t_val)
        slope_ys.append(y_val)

    drift_slope = _ols_slope(slope_xs, slope_ys) if len(slope_xs) >= 2 else None
    drift_net = (drift_pairs[-1][1] - drift_pairs[0][1]) if len(drift_pairs) >= 2 else (0.0 if len(drift_pairs) == 1 else None)
    drift_max_exc = max(abs(y - drift_pairs[0][1]) for _, y in drift_pairs) if drift_pairs else None
    drift_std = statistics.stdev([y for _, y in drift_pairs]) if len(drift_pairs) >= 2 else (0.0 if len(drift_pairs) == 1 else None)
    stationary = None
    if drift_net is not None and drift_max_exc is not None:
        stationary = abs(drift_net) <= 0.15 and drift_max_exc <= 0.25 and (drift_slope is None or abs(drift_slope * max(continuous_duration, 1.0)) <= 0.15)

    post_prep_frame = None
    if first_row is not None:
        post_prep_frame = {
            "role": "post_preparation_frame_0",
            "source_frame": first_row["source_frame"],
            "time": first_row["time"],
            "time_ps": first_row["time"] if effective_unit == "ps" else None,
            "time_unit": effective_unit,
            "segment": first_row["segment"],
            "rmsd_to_intended_reference_angstrom": prep_disp_value,
            "rmsd_to_actual_start_angstrom": actual_pairs[0][1] if actual_pairs else (0.0 if not primary_is_intended else None),
            "retained_in_population": True,
        }

    def _displacement_summary(pairs: list[tuple[float, float]], target_ref: str) -> dict[str, Any]:
        if not pairs:
            return {
                "status": "unavailable",
                "reason": f"{target_ref}_series_unavailable",
                "reference": target_ref,
                "fit_selection": fit_sel,
                "measure_selection": meas_sel,
                "unit": "angstrom",
            }
        vals = [v for _, v in pairs]
        return {
            "status": "measured",
            "reference": target_ref,
            "fit_selection": fit_sel,
            "measure_selection": meas_sel,
            "unit": "angstrom",
            "frame_count": len(vals),
            "frame_zero_retained": True,
            "initial_at_t0_angstrom": vals[0],
            "mean_angstrom": statistics.fmean(vals),
            "min_angstrom": min(vals),
            "max_angstrom": max(vals),
            "final_angstrom": vals[-1],
            "net_change_from_t0_angstrom": vals[-1] - vals[0],
        }

    intended_summary = _displacement_summary(intended_pairs, "intended_parent_reference")
    if intended_summary["status"] == "unavailable" and prep_disp_value is not None:
        intended_summary = {
            "status": "measured_at_t0_only",
            "reference": "intended_parent_reference",
            "fit_selection": fit_sel,
            "measure_selection": meas_sel,
            "unit": "angstrom",
            "initial_at_t0_angstrom": prep_disp_value,
        }
    actual_summary = _displacement_summary(actual_pairs, "post_preparation_frame_0")

    return {
        "replica": replica,
        "condition": dict(condition) if isinstance(condition, Mapping) else None,
        "fit_selection": fit_sel,
        "measure_selection": meas_sel,
        "unit": "angstrom",
        "post_preparation_frame": post_prep_frame,
        "preparation_displacement": {
            "status": "measured" if prep_disp_value is not None else "unavailable",
            "value_angstrom": prep_disp_value,
            "reference_from": "intended_parent_reference",
            "reference_to": "post_preparation_frame_0",
            "fit_selection": fit_sel,
            "measure_selection": meas_sel,
            "unit": "angstrom",
            **({} if prep_disp_value is not None else {"reason": "intended_reference_coordinates_unavailable"}),
        },
        "displacement_to_intended_reference": intended_summary,
        "displacement_to_actual_start": actual_summary,
        "production_drift": {
            "basis": drift_basis,
            "net_change_angstrom": drift_net,
            "slope_angstrom_per_time_unit": drift_slope,
            "max_excursion_from_start_angstrom": drift_max_exc,
            "std_angstrom": drift_std,
            "stationary": stationary,
            "time_unit": effective_unit,
            "fit_selection": fit_sel,
            "measure_selection": meas_sel,
        },
        "timeline": {
            "time_unit": effective_unit,
            "time_unit_known": unit_known,
            "ordered_by": "declared_timestamp",
            "timeline_from_file_order": False,
            "population_frame_count": population_frame_count,
            "diagnostic_frame_count": diagnostic_frame_count,
            "frame_zero_retained": bool(population_frame_count > 0),
            "diagnostic_omitted_frame_zero": bool(diagnostic_omitted_frame_zero and population_frame_count > 0),
            "segment_count": max(len(seen_segment_order), len(segments) if segments else 0, 1 if ordered else 0),
            "restart_count": restart_count,
            "out_of_order_timestamps": out_of_order_count > 0,
            "out_of_order_count": out_of_order_count,
            "duplicate_timestamp_count": len(duplicate_timestamps),
            "duplicate_timestamps": duplicate_timestamps[:32],
            "gap_count": len(gaps),
            "gaps": gaps[:32],
            "reported_duration": continuous_duration if unit_known else None,
            "reported_duration_ps": continuous_duration if effective_unit == "ps" else None,
            "first_time": ordered[0]["time"] if ordered else None,
            "last_time": ordered[-1]["time"] if ordered else None,
            "omissions": omissions,
        },
    }


def build_md_preparation_vs_production(
    job: MDJobRecord,
    *,
    root: Path | None = None,
    inventory: list[ResolvedMDArtifact] | None = None,
    reports: list[Mapping[str, Any]] | None = None,
    replicas_meta: list[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assemble R2.03 preparation-vs-production read model for MD summary and analysis payloads."""
    base = extract_md_reference_and_protocol(job)
    replica_rows: list[dict[str, Any]] = []
    artifacts_by_replica: dict[int, list[ResolvedMDArtifact]] = {}
    for item in (inventory or []):
        artifacts_by_replica.setdefault(item.replica_index, []).append(item)

    for report in (reports or []):
        if not isinstance(report, Mapping):
            continue
        rep_idx = report.get("replica")
        points = report.get("points") if isinstance(report.get("points"), list) else []
        selection = report.get("selection") if isinstance(report.get("selection"), str) else None
        ref_mode = report.get("reference") if isinstance(report.get("reference"), str) else None
        time_unit = report.get("time_unit") if "time_unit" in report else "ps"
        prep_disp = _finite_float(report.get("preparation_displacement_angstrom"))
        if prep_disp is None:
            prep_disp = next(
                (
                    _finite_float(pt.get("rmsd_to_intended_reference_angstrom"))
                    for pt in points
                    if isinstance(pt, Mapping) and _finite_float(pt.get("rmsd_to_intended_reference_angstrom")) is not None
                ),
                None,
            )
        if prep_disp is None and root is not None and isinstance(rep_idx, int):
            measured = _compute_on_disk_preparation_displacement(
                root, job, artifacts_by_replica.get(rep_idx, []), selection=selection,
            )
            if measured is not None:
                prep_disp = measured["value_angstrom"]
        condition: dict[str, Any] = {}
        if report.get("window_id") is not None:
            condition["window_id"] = report.get("window_id")
        cph = report.get("constant_ph")
        if isinstance(cph, Mapping) and cph.get("ph") is not None:
            condition["ph"] = cph.get("ph")
        values_only = [_finite_float(pt.get("rmsd_angstrom")) for pt in points if isinstance(pt, Mapping)]
        diag_omits_f0 = (
            len(values_only) > MIN_CONVERGENCE_FRAMES
            and values_only[0] == 0.0
            and str(ref_mode or "").strip().lower() not in {"intended_reference", "starting_structure", "consumed_starting_structure"}
        )
        replica_rows.append(analyze_trajectory_timeline(
            points,
            time_unit=time_unit,
            replica=rep_idx,
            condition=condition or None,
            reference_mode=ref_mode,
            fit_selection=selection,
            measure_selection=selection,
            intended_reference_displacement_angstrom=prep_disp,
            diagnostic_omitted_frame_zero=diag_omits_f0,
        ))
    if not replica_rows and replicas_meta:
        for meta in replicas_meta:
            rep_idx = meta.get("replica")
            measured = (
                _compute_on_disk_preparation_displacement(root, job, artifacts_by_replica.get(rep_idx, []))
                if root is not None and isinstance(rep_idx, int)
                else None
            )
            replica_rows.append({
                "replica": rep_idx,
                "condition": {"window_id": meta["window_id"]} if meta.get("window_id") is not None else None,
                "post_preparation_frame": None,
                "preparation_displacement": measured or {
                    "status": "unavailable",
                    "value_angstrom": None,
                    "reference_from": "intended_parent_reference",
                    "reference_to": "post_preparation_frame_0",
                    "reason": "analysis_not_yet_available",
                },
                "displacement_to_intended_reference": {"status": "unavailable"},
                "displacement_to_actual_start": {"status": "unavailable"},
                "production_drift": {"basis": "unavailable", "stationary": None},
                "timeline": {
                    "time_unit": "ps",
                    "time_unit_known": True,
                    "ordered_by": "declared_timestamp",
                    "timeline_from_file_order": False,
                    "frame_zero_retained": True,
                    "population_frame_count": 0,
                    "diagnostic_frame_count": 0,
                    "diagnostic_omitted_frame_zero": False,
                    "omissions": [],
                },
            })
    return {
        "schema": "bms.md.preparation-vs-production.v1",
        "population_denominator_policy": "retain_frame_zero",
        "frame_zero_retained_in_population": True,
        **base,
        "replicas": replica_rows,
    }


def md_convergence_input_signature(completed_reports: list[dict[str, Any]]) -> str:
    """Stable digest binding persisted MD convergence runs to current replica trajectories."""
    descriptor = []
    for report in completed_reports:
        inputs = report.get("inputs") if isinstance(report.get("inputs"), Mapping) else {}
        points = report.get("points") if isinstance(report.get("points"), list) else []
        descriptor.append({
            "replica": report.get("replica"),
            "manifest_sha256": inputs.get("manifest_sha256"),
            "trajectory_sha256": inputs.get("trajectory_sha256"),
            "n_points": len(points),
        })
    raw = json.dumps(descriptor, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return fval if math.isfinite(fval) else None


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 1 else None
    if isinstance(value, float) and math.isfinite(value) and value >= 1.0 and value.is_integer():
        return int(value)
    return None


def _sanitize_convergence_block_curve(raw: Any) -> list[dict[str, Any]] | None:
    if not isinstance(raw, list) or not raw:
        return None
    curve: list[dict[str, Any]] = []
    for entry in raw[:MAX_CONVERGENCE_BLOCK_CURVE_POINTS]:
        if not isinstance(entry, Mapping):
            continue
        block_size = _positive_int(entry.get("block_size"))
        block_sem = _finite_float(entry.get("block_sem"))
        if block_size is None or block_sem is None or block_sem < 0.0:
            continue
        point: dict[str, Any] = {
            "block_size": block_size,
            "block_sem": block_sem,
        }
        raw_n_blocks = entry.get("n_blocks")
        if raw_n_blocks is not None:
            n_blocks = _positive_int(raw_n_blocks)
            if n_blocks is None:
                continue
            point["n_blocks"] = n_blocks
        raw_sem_error = entry.get("sem_error")
        if raw_sem_error is not None:
            sem_error = _finite_float(raw_sem_error)
            if sem_error is None or sem_error < 0.0:
                continue
            point["sem_error"] = sem_error
        curve.append(point)
    return curve or None


def _sanitize_convergence_acf_lags(raw: Any) -> list[float] | None:
    if not isinstance(raw, list) or not raw:
        return None
    lags: list[float] = []
    for value in raw[:MAX_CONVERGENCE_ACF_LAGS]:
        fval = _finite_float(value)
        if fval is None:
            break
        lags.append(fval)
    return lags or None


def _format_convergence_replica(
    replica: Any,
    diag: Mapping[str, Any],
    stats_run: dict[str, Any] | None,
    *,
    frame_accounting: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    raw_converged = diag.get("converged")
    std_val = diag.get("std")
    n_eff = diag.get("effective_sample_size")
    caveat: str | None = None
    converged = bool(raw_converged) if isinstance(raw_converged, bool) else None
    # Guard against frozen (zero-variance) trajectories or severely underpowered
    # effective sample sizes being misreported as converged=True.
    if isinstance(std_val, (int, float)) and not isinstance(std_val, bool) and float(std_val) <= 0.0:
        converged = False
        caveat = "constant_series"
    elif (
        isinstance(n_eff, (int, float))
        and not isinstance(n_eff, bool)
        and float(n_eff) < MIN_CONVERGENCE_EFFECTIVE_SAMPLES
    ):
        converged = False
        caveat = "insufficient_effective_sample_size"
    payload: dict[str, Any] = {
        "replica": replica,
        "n_frames": diag.get("n"),
        "std": std_val,
        "tau_int": diag.get("tau_int"),
        "tau_int_frames": diag.get("tau_int"),
        "statistical_inefficiency": diag.get("statistical_inefficiency"),
        "effective_sample_size": n_eff,
        "block_sem": diag.get("block_sem"),
        "naive_sem": diag.get("naive_sem"),
        "geweke_z": diag.get("geweke_z"),
        "geweke_p_value": diag.get("geweke_p_value"),
        "changepoint_time_ps": diag.get("changepoint_time"),
        "equilibrated_after_index": diag.get("equilibrated_after_index"),
        "drift_slope_angstrom_per_ps": diag.get("drift_slope"),
        "drift_p_value": diag.get("drift_p_value"),
        "converged": converged,
        "convergence_caveat": caveat,
        "stats_run": stats_run,
    }
    block_curve = _sanitize_convergence_block_curve(diag.get("block_curve"))
    if block_curve is not None:
        payload["block_curve"] = block_curve
    acf_lags = _sanitize_convergence_acf_lags(diag.get("acf_lags"))
    if acf_lags is not None:
        payload["acf_lags"] = acf_lags
    if isinstance(frame_accounting, Mapping):
        payload["population_frame_count"] = frame_accounting.get("population_frame_count")
        payload["diagnostic_frame_count"] = frame_accounting.get("diagnostic_frame_count")
        payload["diagnostic_omitted_frame_zero"] = bool(frame_accounting.get("diagnostic_omitted_frame_zero"))
        payload["frame_zero_retained_in_population"] = True
        if frame_accounting.get("omission_reason"):
            payload["diagnostic_omission_reason"] = frame_accounting["omission_reason"]
    return payload


def resolve_md_analysis_dir(job: MDJobRecord) -> Path | None:
    """Return the validated on-disk MD analysis directory for a job, or None if unavailable."""
    try:
        return _job_root(job) / "analysis"
    except MDResultError:
        return None


def _resolve_replica_timeseries_parquet(
    report: Mapping[str, Any],
    analysis_dir: Path | None,
) -> tuple[Path, str | None] | None:
    derived = report.get("derived_artifacts")
    if not isinstance(derived, Mapping):
        return None
    ts_record = derived.get("timeseries")
    if not isinstance(ts_record, Mapping):
        return None
    raw_path = ts_record.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    raw_sha = ts_record.get("sha256")
    expected_sha = (
        raw_sha.strip().lower()
        if isinstance(raw_sha, str) and SHA256.fullmatch(raw_sha.strip().lower())
        else None
    )
    candidate = Path(raw_path)
    if candidate.is_absolute():
        resolved = candidate
    elif analysis_dir is not None:
        try:
            resolved = _contained(analysis_dir, raw_path)
        except MDResultError:
            return None
    else:
        return None
    if not resolved.is_file() or resolved.suffix.lower() != ".parquet":
        return None
    return resolved, expected_sha


def _extract_md_convergence_entries_with_accounting(
    completed_reports: list[dict[str, Any]],
) -> list[tuple[Mapping[str, Any], Any, list[float], list[float], dict[str, Any]]]:
    eligible: list[tuple[Mapping[str, Any], Any, list[float], list[float], dict[str, Any]]] = []
    for report in completed_reports:
        points = report.get("points")
        if not isinstance(points, list) or len(points) < MIN_CONVERGENCE_FRAMES:
            continue
        times: list[float] = []
        values: list[float] = []
        valid = True
        for pt in points:
            if not isinstance(pt, Mapping):
                valid = False
                break
            t_val = pt.get("time_ps")
            r_val = pt.get("rmsd_angstrom")
            if isinstance(t_val, bool) or isinstance(r_val, bool) or not isinstance(t_val, (int, float)) or not isinstance(r_val, (int, float)):
                valid = False
                break
            times.append(float(t_val))
            values.append(float(r_val))
        if valid:
            raw_count = len(values)
            ref_mode = str(report.get("reference") or "").strip().lower()
            # Only omit a deterministic self-reference frame-0 zero for autocorrelation/drift
            # diagnostics; NEVER drop frame 0 when measured against an intended reference or
            # alter the population denominator (recorded explicitly in frame_accounting).
            omitted_frame_zero = (
                len(values) > MIN_CONVERGENCE_FRAMES
                and values[0] == 0.0
                and ref_mode not in {"intended_reference", "starting_structure", "consumed_starting_structure"}
            )
            if omitted_frame_zero:
                values = values[1:]
                times = times[1:]
            accounting = {
                "population_frame_count": raw_count,
                "diagnostic_frame_count": len(values),
                "diagnostic_omitted_frame_zero": omitted_frame_zero,
                "frame_zero_retained_in_population": True,
                "omission_reason": "deterministic_self_reference_frame_zero" if omitted_frame_zero else None,
            }
            eligible.append((report, report.get("replica"), values, times, accounting))
    return eligible


def _extract_eligible_md_convergence_entries(
    completed_reports: list[dict[str, Any]],
) -> list[tuple[Mapping[str, Any], Any, list[float], list[float]]]:
    return [
        (report, replica, values, times)
        for report, replica, values, times, _acct in _extract_md_convergence_entries_with_accounting(completed_reports)
    ]


def _extract_eligible_md_convergence_series(
    completed_reports: list[dict[str, Any]],
) -> list[tuple[Any, list[float], list[float]]]:
    return [
        (replica, values, times)
        for _, replica, values, times in _extract_eligible_md_convergence_entries(completed_reports)
    ]


def _compute_replica_convergence_diagnostics(
    completed_reports: list[dict[str, Any]],
    *,
    idempotency_prefix: str | None = None,
    analysis_dir: str | Path | None = None,
) -> dict[str, Any] | None:
    """Compute per-replica RMSD convergence diagnostics as durable BioModStack Stats Toolkit runs."""
    if not completed_reports:
        return None
    from biomodstack_runtime_profile import install_feature_enabled

    if not install_feature_enabled("stats"):
        return None
    eligible = _extract_md_convergence_entries_with_accounting(completed_reports)
    if not eligible:
        return None
    from services.stats_toolkit_client import (
        STATS_TOOLKIT_UNAVAILABLE_REASON,
        StatsToolkitError,
        StatsToolkitUnavailableError,
        get_stats_toolkit_client,
    )
    client = get_stats_toolkit_client()
    resolved_analysis_dir = Path(analysis_dir) if analysis_dir is not None else None
    per_replica: list[dict[str, Any]] = []
    stats_runs: list[dict[str, Any]] = []
    replica_errors: list[dict[str, Any]] = []
    tool_version: str | None = None
    for report, replica, values, times, frame_accounting in eligible:
        idem = f"{idempotency_prefix}:r{replica}" if idempotency_prefix else None
        inline_payload = {"values": values, "times": times}
        parquet_info = _resolve_replica_timeseries_parquet(report, resolved_analysis_dir)
        try:
            if parquet_info is not None and hasattr(client, "run_tool_on_local_parquet"):
                parquet_path, expected_sha = parquet_info
                job_label = str(report.get("job_id") or "md").strip() or "md"
                run_ref, diag = client.run_tool_on_local_parquet(
                    "timeseries.convergence_diagnostics",
                    local_path=parquet_path,
                    dataset_name=f"md_{job_label}_replica_{replica}_timeseries",
                    column_bindings={"values": ["rmsd_angstrom"], "times": ["time_ps"]},
                    inline_fallback_payload=inline_payload,
                    expected_sha256=expected_sha,
                    idempotency_key=idem,
                )
            else:
                run_ref, diag = client.run_tool(
                    None,
                    "timeseries.convergence_diagnostics",
                    inline_payload,
                    idempotency_key=idem,
                )
        except StatsToolkitUnavailableError:
            return {
                "status": "unavailable",
                "reason": STATS_TOOLKIT_UNAVAILABLE_REASON,
                "stats_backend": "stats_toolkit",
                "stats_tool_id": "timeseries.convergence_diagnostics",
                "stats_method_version": None,
                "stats_run": None,
                "stats_runs": [],
                "replicas": [],
            }
        except StatsToolkitError as exc:
            replica_errors.append({"replica": replica, "error": str(exc)})
            continue
        tool_version = tool_version or run_ref.get("method_version") or diag.get("method_version")
        stats_runs.append(run_ref)
        per_replica.append(_format_convergence_replica(replica, diag, run_ref, frame_accounting=frame_accounting))
    if not per_replica:
        return {
            "status": "failed",
            "reason": "convergence_computation_failed",
            "stats_backend": "stats_toolkit",
            "stats_tool_id": "timeseries.convergence_diagnostics",
            "stats_method_version": tool_version,
            "stats_run": None,
            "stats_runs": [],
            "replicas": [],
            "errors": replica_errors,
        }
    result: dict[str, Any] = {
        "status": "available",
        "stats_backend": "stats_toolkit",
        "stats_tool_id": "timeseries.convergence_diagnostics",
        "stats_method_version": tool_version,
        "stats_run": stats_runs[0],
        "stats_runs": stats_runs,
        "replicas": per_replica,
    }
    if replica_errors:
        result["errors"] = replica_errors
    return result


def read_persisted_md_convergence_diagnostics(
    summary_json: Mapping[str, Any],
    *,
    primary_outputs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read persisted MD convergence diagnostics from durable Toolkit runs without creating new runs."""
    from services.stats_toolkit_client import (
        STATS_TOOLKIT_UNAVAILABLE_REASON,
        StatsToolkitError,
        StatsToolkitUnavailableError,
        get_stats_toolkit_client,
    )
    replica_runs = summary_json.get("replica_runs")
    primary_ref = summary_json.get("stats_run") if isinstance(summary_json.get("stats_run"), dict) else None
    all_refs = [r for r in (summary_json.get("stats_runs") or []) if isinstance(r, dict)]
    if not isinstance(replica_runs, list) or not replica_runs:
        if primary_ref is not None:
            fallback_replica = summary_json.get("replica") if isinstance(summary_json.get("replica"), int) else 0
            replica_runs = [{"replica": fallback_replica, "stats_run": primary_ref}]
        else:
            return {
                "status": "unavailable",
                "reason": STATS_TOOLKIT_UNAVAILABLE_REASON,
                "stats_backend": "stats_toolkit",
                "stats_tool_id": "timeseries.convergence_diagnostics",
                "stats_method_version": summary_json.get("stats_method_version"),
                "stats_run": primary_ref,
                "stats_runs": all_refs,
                "replicas": [],
            }
    client = get_stats_toolkit_client()
    per_replica: list[dict[str, Any]] = []
    replica_errors: list[dict[str, Any]] = []
    tool_version = summary_json.get("stats_method_version")
    primary_id = str(primary_ref.get("run_id")) if primary_ref and primary_ref.get("run_id") else None
    for entry in replica_runs:
        if not isinstance(entry, Mapping):
            continue
        run_ref = entry.get("stats_run") if isinstance(entry.get("stats_run"), dict) else None
        run_id = str(run_ref.get("run_id") or "").strip() if run_ref else ""
        if not run_id:
            continue
        try:
            if primary_outputs is not None and primary_id and run_id == primary_id:
                diag = primary_outputs
            else:
                diag = client.read_run_outputs(run_id)
        except StatsToolkitUnavailableError:
            return {
                "status": "unavailable",
                "reason": STATS_TOOLKIT_UNAVAILABLE_REASON,
                "stats_backend": "stats_toolkit",
                "stats_tool_id": "timeseries.convergence_diagnostics",
                "stats_method_version": tool_version,
                "stats_run": primary_ref,
                "stats_runs": all_refs,
                "replicas": [],
            }
        except StatsToolkitError as exc:
            replica_errors.append({"replica": entry.get("replica"), "error": str(exc)})
            continue
        tool_version = tool_version or (run_ref.get("method_version") if run_ref else None) or diag.get("method_version")
        per_replica.append(_format_convergence_replica(entry.get("replica"), diag, run_ref))
    result: dict[str, Any] = {
        "status": "available" if per_replica else "unavailable",
        "stats_backend": "stats_toolkit",
        "stats_tool_id": "timeseries.convergence_diagnostics",
        "stats_method_version": tool_version,
        "stats_run": primary_ref or (all_refs[0] if all_refs else None),
        "stats_runs": all_refs,
        "replicas": per_replica,
    }
    if replica_errors:
        result["errors"] = replica_errors
    return result


def optional_analysis(job_spec) -> bool:
    return isinstance(job_spec, Mapping) and ("analysis" in job_spec or job_spec.get("schema") == "bms.md.job.v3")


def completion_barrier(job: MDJobRecord, *, _inventory=None, _digests=None) -> dict[str, Any]:
    digests = _digests if _digests is not None else {}
    optional = optional_analysis((job.params or {}).get("md_job_spec"))
    root, aggregate, inventory = (_inventory if _inventory is not None
        else _load_inventory(job, include_analysis=not optional, _digests=digests))
    id_map = {item.artifact_id: item for item in inventory}
    def digest(path):
        return _invocation_digest(path, digests)
    replica_indices = [int(item["replica_index"]) for item in aggregate["replicas"]]
    if (
        aggregate.get("status") != "completed"
        or len(replica_indices) != len(set(replica_indices))
        or sorted(replica_indices) != list(range(len(replica_indices)))
    ):
        raise MDResultError("MD_COMPLETION_BLOCKED", "MD replica collection is incomplete or inconsistent", 409)

    lineage = aggregate.get("lineage")
    if not isinstance(lineage, Mapping):
        raise MDResultError("MD_COMPLETION_BLOCKED", "MD replica lineage is missing", 409)
    replica_child_ids = lineage.get("child_ids")
    if (
        lineage.get("completed_children") != len(replica_indices)
        or lineage.get("failed_children") != 0
        or lineage.get("cancelled_children") != 0
        or not isinstance(replica_child_ids, list)
        or len(replica_child_ids) != len(replica_indices)
        or len(set(replica_child_ids)) != len(replica_child_ids)
    ):
        raise MDResultError("MD_COMPLETION_BLOCKED", "MD replica child cardinality is invalid", 409)

    job_spec = (job.params or {}).get("md_job_spec") if isinstance(job.params, Mapping) else None
    if not isinstance(job_spec, Mapping):
        raise MDResultError("MD_COMPLETION_BLOCKED", "MD requested scientific protocol is missing", 409)
    from scripts.bms_md.native_config import lane_count
    expected_count = lane_count(job_spec)
    base_seed = job_spec.get("random_seed")
    if type(expected_count) is not int or expected_count != len(replica_indices):
        raise MDResultError("MD_COMPLETION_BLOCKED", "MD replica count does not match the requested job contract", 409)
    if type(base_seed) is not int or base_seed < 1:
        raise MDResultError("MD_COMPLETION_BLOCKED", "MD requested seed contract is missing", 409)

    replica_hashes: dict[int, str] = {}
    qualified_gpu_offload = _qualified_gpu_offload(root, job_spec)
    replica_seeds: set[int] = set()
    required_roles = {
        "analysis_topology",
        "analysis_trajectory",
        "atom_order_manifest",
        "representative_structure",
    }
    if optional:
        required_roles = set() if job_spec.get("schema") == "bms.md.job.v3" else {"representative_structure"}
    roles_by_replica: dict[int, set[str]] = {index: set() for index in replica_indices}
    for artifact in inventory:
        if artifact.semantic_role:
            roles_by_replica[artifact.replica_index].add(artifact.semantic_role)
    for index in replica_indices:
        manifest_path = root / "replicas" / f"replica_{index}" / "manifest.json"
        manifest = _load_json(manifest_path, "MD_REPLICA_MANIFEST_INVALID")
        try:
            _schema_validator("md_run_v1.schema.json").validate(manifest)
        except ValidationError as exc:
            raise MDResultError("MD_COMPLETION_BLOCKED", f"MD replica {index} fails its run schema", 409) from exc
        if manifest.get("status") != "completed":
            raise MDResultError("MD_COMPLETION_BLOCKED", f"MD replica {index} dynamics did not complete", 409)
        seed = manifest.get("replica_seed")
        if not _replica_protocol_matches(
            job_spec,
            manifest.get("config"),
            qualified_gpu_offload=qualified_gpu_offload,
            replica_index=index,
        ):
            raise MDResultError("MD_COMPLETION_BLOCKED", "MD replica configuration does not match the requested scientific protocol", 409)
        engine = manifest.get("engine")
        if (
            not isinstance(engine, Mapping)
            or engine.get("name") != job_spec.get("engine")
            or engine.get("runtime") != job_spec.get("engine_runtime")
        ):
            raise MDResultError("MD_COMPLETION_BLOCKED", "MD replica engine identity does not match the requested scientific protocol", 409)
        native = job_spec.get("schema") == "bms.md.job.v3"
        if (manifest.get("replica_index") != index
                or (native and manifest.get("orchestration_seed") != base_seed)
                or (not native and (type(seed) is not int or seed != base_seed + index or seed in replica_seeds))):
            raise MDResultError("MD_COMPLETION_BLOCKED", "MD replica index or seed lineage is invalid", 409)
        if not required_roles.issubset(roles_by_replica[index]):
            raise MDResultError("MD_COMPLETION_BLOCKED", f"MD replica {index} is missing required artifact roles", 409)
        replica_seeds.add(seed)
        replica_hashes[index] = digest(manifest_path)

    collection_path = root / "analysis" / "manifest.json"
    replica_manifest_set_sha256 = hashlib.sha256(
        json.dumps(sorted(replica_hashes.items()), separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    analysis_error = None
    if optional:
        analysis_child_ids = []
        try:
            report_set = analysis_report(job, _digests=digests)
            analysis_state = report_set["status"]
            collection_errors = (report_set.get("collection") or {}).get("collection_errors")
            if collection_errors:
                analysis_error = {key: collection_errors[0][key] for key in ("code", "message")}
        except MDResultError as exc:
            analysis_state = "failed"
            analysis_error = {"code": exc.code, "message": str(exc)}
    else:
        collection_path = root / "analysis" / "manifest.json"
        collection = _load_json(collection_path, "MD_ANALYSIS_COLLECTION_INVALID")
        analyses = collection.get("analyses")
        analysis_child_ids = collection.get("child_ids")
        analysis_indices = (
            [int(item["replica_index"]) for item in analyses]
            if isinstance(analyses, list)
            and all(isinstance(item, Mapping) and type(item.get("replica_index")) is int for item in analyses)
            else []
        )
        replica_manifest_set_sha256 = hashlib.sha256(
            json.dumps(sorted(replica_hashes.items()), separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        if (
            collection.get("schema") != "bms.md.analysis-collection.v1"
            or collection.get("status") != "completed"
            or collection.get("job_id") != job.id
            or collection.get("aggregate_manifest_sha256") != digest(root / "manifest.json")
            or collection.get("replica_manifest_set_sha256") != replica_manifest_set_sha256
            or collection.get("required_analysis_children") != len(replica_indices)
            or collection.get("completed_analysis_children") != len(replica_indices)
            or collection.get("failed_analysis_children") != 0
            or collection.get("cancelled_analysis_children") != 0
            or not isinstance(analyses, list)
            or sorted(analysis_indices) != replica_indices
            or not isinstance(analysis_child_ids, list)
            or len(analysis_child_ids) != len(replica_indices)
            or len(set(analysis_child_ids)) != len(analysis_child_ids)
        ):
            raise MDResultError("MD_COMPLETION_BLOCKED", "MD analysis collection is incomplete or inconsistent", 409)

        report_set = analysis_report(job, _inventory=(root, aggregate, inventory), _digests=digests)
        reports = report_set.get("reports") or []
        if report_set.get("status") != "completed" or len(reports) != len(replica_indices):
            raise MDResultError("MD_COMPLETION_BLOCKED", "Required MD analysis reports are not complete", 409)
        for expected_index, report in zip(replica_indices, reports, strict=True):
            try:
                _schema_validator("md_analysis_v1.schema.json").validate(report)
            except ValidationError as exc:
                raise MDResultError("MD_COMPLETION_BLOCKED", f"MD analysis report {expected_index} fails its schema", 409) from exc
            if not isinstance(report, Mapping) or report.get("replica") != expected_index:
                raise MDResultError("MD_COMPLETION_BLOCKED", "MD analysis report replica lineage is invalid", 409)

        analysis_state = "completed"

    for artifact in id_map.values():
        _artifact, handle = _open_verified_descriptor(root, artifact)
        handle.close()

    barrier = _load_json(root / "md_completion_barrier.json", "MD_COMPLETION_BARRIER_INVALID")
    aggregate_sha256 = digest(root / "manifest.json")
    analysis_sha256 = digest(collection_path) if collection_path.is_file() else None
    if (
        barrier.get("schema") != "bms.md.completion-barrier.v1"
        or barrier.get("status") != "completed"
        or barrier.get("job_id") != job.id
        or barrier.get("aggregate_manifest_sha256") != aggregate_sha256
        or (not optional and barrier.get("analysis_manifest_sha256") != analysis_sha256)
    ):
        raise MDResultError("MD_COMPLETION_BLOCKED", "MD completion marker does not bind the accepted generation", 409)

    prior_md = (job.provenance or {}).get("md") if isinstance(job.provenance, Mapping) else None
    accepted = {
        "aggregate_manifest_sha256": aggregate_sha256,
        "replica_manifest_set_sha256": replica_manifest_set_sha256,
        "analysis_manifest_sha256": analysis_sha256,
        "completion_barrier_sha256": digest(root / "md_completion_barrier.json"),
    }
    if isinstance(prior_md, Mapping):
        for key in ("aggregate_manifest_sha256", "replica_manifest_set_sha256"):
            prior_value = prior_md.get(key)
            if isinstance(prior_value, str) and prior_value != accepted[key]:
                raise MDResultError("MD_COMPLETION_CONFLICT", "MD completion conflicts with the accepted dynamics generation", 409)
        if prior_md.get("state") == "completed" and any(prior_md.get(key) != value for key, value in accepted.items()):
            raise MDResultError("MD_COMPLETION_CONFLICT", "MD completion replay conflicts with the accepted generation", 409)

    return {
        "schema": "bms.md.lifecycle.v1",
        "state": "completed",
        "result_state": "completed",
        "dynamics_state": "completed",
        "analysis_state": analysis_state,
        "analysis_error": analysis_error,
        "aggregate_manifest_sha256": aggregate_sha256,
        "replica_manifest_set_sha256": replica_manifest_set_sha256,
        "analysis_manifest_sha256": analysis_sha256,
        "completion_barrier_sha256": digest(root / "md_completion_barrier.json"),
        "replica_child_ids": list(replica_child_ids),
        "analysis_child_ids": list(analysis_child_ids),
        "replica_count": len(replica_indices),
    }


def apply_completion_barrier(job: MDJobRecord, *, _snapshot=None) -> dict[str, Any]:
    if getattr(job, "status", None) == "cancelled" or getattr(job, "awaiting_input", False):
        raise MDResultError("MD_COMPLETION_CONFLICT", "MD cancellation or review owns the parent", 409)
    snapshot = _snapshot if _snapshot is not None else completion_barrier(job)
    provenance = dict(getattr(job, "provenance", None) or {})
    completed_at = (getattr(job, "completed_at", None)
                    if provenance.get("md") == snapshot else None)
    provenance["md"] = snapshot
    setattr(job, "provenance", provenance)
    setattr(job, "status", "completed")
    setattr(job, "queue_status", "completed")
    setattr(job, "current_stage", "Complete")
    setattr(job, "stage_progress", None)
    setattr(job, "error_message", None)
    setattr(job, "completed_at", completed_at or datetime.utcnow())
    return snapshot


def _trajectory_playback(root: Path, inventory: list[ResolvedMDArtifact], *, native: bool = False) -> dict[str, Any]:
    by_replica: dict[int, list[ResolvedMDArtifact]] = {}
    for artifact in inventory:
        by_replica.setdefault(artifact.replica_index, []).append(artifact)
    replicas: list[dict[str, Any]] = []
    for replica_index, artifacts in sorted(by_replica.items()):
        trajectories = [item for item in artifacts if item.semantic_role == "analysis_trajectory" and item.path.suffix.lower() == ".xtc"]
        topologies = [item for item in artifacts if item.semantic_role == "analysis_topology"]
        frame_maps = [item for item in artifacts if item.semantic_role == "trajectory_frame_map"]
        if not trajectories and not frame_maps:
            continue
        if len(trajectories) != 1 or len(topologies) != 1 or len(frame_maps) != 1:
            raise MDResultError("MD_TRAJECTORY_PLAYBACK_MANIFEST_INVALID", "MD playback requires one XTC trajectory, topology, and frame map per replica")
        trajectory, topology, frame_map = trajectories[0], topologies[0], frame_maps[0]
        if not trajectory.atom_order_identity or topology.atom_order_identity != trajectory.atom_order_identity:
            raise MDResultError("MD_TRAJECTORY_PLAYBACK_ATOM_ORDER_INVALID", "MD playback topology and trajectory atom order are not identical")
        if frame_map.source_trajectory_sha256 != trajectory.sha256:
            raise MDResultError("MD_TRAJECTORY_PLAYBACK_PROVENANCE_INVALID", "MD playback frame map is not bound to the governed trajectory")
        try:
            _verified, handle = _open_verified_descriptor(root, frame_map)
        except MDResultError as exc:
            if exc.code in {"MD_ARTIFACT_SIZE_MISMATCH", "MD_ARTIFACT_HASH_MISMATCH"}:
                raise MDResultError("MD_TRAJECTORY_PLAYBACK_FRAME_MAP_CHECKSUM_MISMATCH", "MD playback frame map no longer matches its immutable manifest", 409) from exc
            raise
        try:
            with handle:
                payload = json.loads(handle.read().decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise MDResultError("MD_TRAJECTORY_PLAYBACK_FRAME_MAP_INVALID", "MD playback frame map is unavailable or invalid", 404) from exc
        if not isinstance(payload, dict):
            raise MDResultError("MD_TRAJECTORY_PLAYBACK_FRAME_MAP_INVALID", "MD playback frame map must be an object")
        _assert_finite_json(payload, "MD_TRAJECTORY_PLAYBACK_FRAME_MAP_INVALID")
        if payload.get("schema") != "bms.md.trajectory-frame-map.v1" or payload.get("replica") != replica_index or payload.get("trajectory_sha256") != trajectory.sha256:
            raise MDResultError("MD_TRAJECTORY_PLAYBACK_FRAME_MAP_INVALID", "MD playback frame map identity is invalid")
        frames = payload.get("frames")
        if not isinstance(frames, list) or not frames or len(frames) > MAX_TRAJECTORY_PLAYBACK_FRAMES:
            raise MDResultError("MD_TRAJECTORY_PLAYBACK_FRAME_MAP_INVALID", "MD playback frame map is empty or exceeds its bound")
        previous_source_frame = -1
        previous_time_ps = -math.inf if native else -1.0
        for display_frame, frame in enumerate(frames):
            if not isinstance(frame, Mapping) or frame.get("display_frame") != display_frame:
                raise MDResultError("MD_TRAJECTORY_PLAYBACK_FRAME_MAP_INVALID", "MD playback display-frame mapping is invalid")
            source_frame, time_ps, step = frame.get("source_frame"), frame.get("time_ps"), frame.get("step")
            if (
                type(source_frame) is not int or source_frame < 0 or source_frame <= previous_source_frame
                or type(step) is not int or step < 0
                or not isinstance(time_ps, (int, float)) or isinstance(time_ps, bool)
            ):
                raise MDResultError("MD_TRAJECTORY_PLAYBACK_FRAME_MAP_INVALID", "MD playback source-frame, time, or step mapping is invalid")
            time_value = float(time_ps)
            if not math.isfinite(time_value) or time_value < previous_time_ps:
                raise MDResultError("MD_TRAJECTORY_PLAYBACK_FRAME_MAP_INVALID", "MD playback source-frame, time, or step mapping is invalid")
            previous_source_frame, previous_time_ps = source_frame, time_value
        replicas.append({
            "replica": replica_index, "trajectory_sha256": trajectory.sha256,
            "frame_map_artifact_id": frame_map.artifact_id, "frame_count": len(frames),
            "first_source_frame": frames[0]["source_frame"], "last_source_frame": frames[-1]["source_frame"],
            "first_time_ps": float(frames[0]["time_ps"]), "last_time_ps": float(frames[-1]["time_ps"]),
        })
    if not replicas:
        return {"supported": False, "reason": "No checksum-bound XTC trajectory, topology, and authoritative frame map are available"}
    return {"supported": True, "replicas": replicas}


def summary(job: MDJobRecord) -> dict[str, Any]:
    root, aggregate, inventory = _load_inventory(job, include_analysis=False)
    replica_summaries = []
    for replica in aggregate["replicas"]:
        index = int(replica["replica_index"])
        manifest = _load_json(root / "replicas" / f"replica_{index}" / "manifest.json", "MD_REPLICA_MANIFEST_INVALID")
        engine = manifest.get("engine") if isinstance(manifest.get("engine"), Mapping) else {}
        production = manifest.get("stages", {}).get(manifest.get("final_stage", "production"), {}) if isinstance(manifest.get("stages"), Mapping) else {}
        performance = production.get("performance", {}) if isinstance(production, Mapping) else {}
        replica_summaries.append({
            "replica": index,
            "status": manifest.get("status"),
            **({"publication_errors": manifest["publication_errors"]} if "publication_errors" in manifest else {}),
            **{key: manifest.get(key, manifest.get("config", {}).get(key)) for key in ("window_id", "replicate_index") if key in manifest or key in manifest.get("config", {})},
            **({"native_endpoints": manifest["native_endpoints"], "final_stage": manifest.get("final_stage")} if "native_endpoints" in manifest else {}),
            "engine": {key: engine.get(key) for key in ("name", "version", "platform") if isinstance(engine.get(key), (str, int, float, bool))},
            "performance": {str(key): value for key, value in list(performance.items())[:16] if isinstance(value, (int, float)) and not isinstance(value, bool)} if isinstance(performance, Mapping) else {},
        })
    lifecycle = (job.provenance or {}).get("md") if isinstance(job.provenance, Mapping) else None
    native = ((job.params or {}).get("md_job_spec") or {}).get("schema") == "bms.md.job.v3"
    try:
        playback = _trajectory_playback(root, inventory, native=native)
    except MDResultError as exc:
        if not native:
            raise
        playback = {"supported": False, "reason": str(exc), "error": {"code": exc.code, "message": str(exc)}}
    return {
        "schema": "bms.md.summary.v1", "job_id": job.id, "status": aggregate.get("status"),
        "result_state": lifecycle.get("result_state") if isinstance(lifecycle, Mapping) else None,
        "dynamics_state": lifecycle.get("dynamics_state") if isinstance(lifecycle, Mapping) else aggregate.get("status"),
        "analysis_state": lifecycle.get("analysis_state") if isinstance(lifecycle, Mapping) else None,
        "analysis_error": lifecycle.get("analysis_error") if isinstance(lifecycle, Mapping) else None,
        "source": "validated_job_owned_manifests", "bounded": True,
        "aggregate_manifest_sha256": _digest(root / "manifest.json"),
        "replica_count": len(aggregate["replicas"]), "artifact_count": len(inventory),
        "replicas": replica_summaries,
        "trajectory_playback": playback,
        "preparation_vs_production": build_md_preparation_vs_production(
            job, root=root, inventory=inventory, replicas_meta=replica_summaries,
        ),
    }
