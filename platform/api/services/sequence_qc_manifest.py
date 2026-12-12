"""Typed parser and discovery helpers for sequence-QC artifact manifests."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import re
from collections import OrderedDict
import copy
from functools import lru_cache
from pathlib import Path
from typing import Any

from paths import get_results_dir

MANIFEST_FILENAME = "qc_manifest.json"
MANIFEST_SCHEMA_VERSION = 2
CONSENSUS_METHOD = "samtools_1.24_bayesian_consensus"
MAX_MANIFEST_BYTES = 10 * 1024 * 1024
SAFE_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,255}$")

SCHEMA_BY_KIND = {
    "summary": "sequence_qc.summary.v1",
    "alignment_stats": "sequence_qc.alignment_stats.v1",
    "coverage": "sequence_qc.coverage_depth.v1",
    "raw_reads": "sequence_qc.raw_reads.v1",
    "basecall_reads": "sequence_qc.basecall_reads.v1",
    "read_qc_summary": "sequence_qc.read_qc_summary.v1",
    "per_base_support": "sequence_qc.per_base_support.v1",
    "consensus": "sequence_qc.consensus_fasta.v1",
    "consensus_index": "sequence_qc.fasta_index.v1",
    "pileup_chromatogram": "sequence_qc.pileup_chromatogram_ab1.v1",
    "log": "sequence_qc.log.v1",
    "alignment_bam": "sequence_qc.alignment_bam.v1",
    "alignment_bai": "sequence_qc.alignment_index.v1",
    "reference": "sequence_qc.reference_fasta.v1",
    "reference_index": "sequence_qc.fasta_index.v1",
    "igv_track_config": "sequence_qc.igv_track_config.v1",
    "igv_report": "sequence_qc.igv_report.v1",
    "igv_track": "sequence_qc.igv_track.v1",
    "modified_bases": "sequence_qc.modified_bases.v1",
    "modkit_summary": "sequence_qc.modkit_summary.v1",
    "methylation_bed": "sequence_qc.methylation_bed.v1",
    "plasmid_qc_summary": "sequence_qc.plasmid_qc_summary.v1",
    "construct_screening_summary": "sequence_qc.construct_screening_summary.v1",
    "clone_validation_assembly": "sequence_qc.clone_validation_assembly.v1",
    "clone_validation_adapter": "biomodstack.wf_clone_validation_adapter.v1",
    "clone_validation_report": "sequence_qc.clone_validation_report.v1",
    "clone_validation_runtime_provenance": "biomodstack.wf_clone_validation_runtime_provenance.v1",
    "construct_verification": "biomodstack.construct_verification.v2",
    "comparison_panel_summary": "bms.ngs.comparison-attribution-summary.v1",
    "comparison_panel_alignment_bam": "bms.ngs.comparison-panel-alignment-bam.v1",
    "comparison_panel_alignment_bai": "bms.ngs.comparison-panel-alignment-index.v1",
    "epi2me_report": "sequence_qc.epi2me_report.v1",
    "epi2me_adapter_summary": "biomodstack.epi2me_workflow_adapter.v1",
    "epi2me_runtime_provenance": "biomodstack.epi2me_workflow_runtime_provenance.v1",
    "variant_vcf": "sequence_qc.variant_vcf.v1",
    "assembly_fasta": "sequence_qc.assembly_fasta.v1",
    "raw_signal_link": "sequence_qc.raw_signal_link.v1",
}

ARTIFACT_STATES = {
    "present",
    "not_requested",
    "not_applicable_to_input_mode",
    "failed",
    "missing_after_workflow",
    "legacy_unavailable",
    "missing_optional",
    "missing_required",
    "not_produced",
}

PATHLESS_ARTIFACT_STATES = {
    "not_requested",
    "not_applicable_to_input_mode",
    "failed",
    "legacy_unavailable",
    "not_produced",
}


class SequenceQcManifestError(ValueError):
    """Raised when a sequence-QC manifest is malformed or unsafe."""


def _read_json_object(path: Path, *, raw_bytes: bytes | None = None) -> dict[str, Any]:
    if not path.exists():
        raise SequenceQcManifestError(f"manifest not found: {path}")
    if not path.is_file():
        raise SequenceQcManifestError(f"manifest path is not a file: {path}")
    size_bytes = len(raw_bytes) if raw_bytes is not None else path.stat().st_size
    if size_bytes > MAX_MANIFEST_BYTES:
        raise SequenceQcManifestError(f"manifest too large: {path}")

    try:
        text = raw_bytes.decode("utf-8") if raw_bytes is not None else path.read_text(encoding="utf-8")
        payload = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SequenceQcManifestError(f"manifest is not valid JSON: {exc}") from exc

    if not isinstance(payload, dict):
        raise SequenceQcManifestError("manifest root must be a JSON object")
    return payload


def _reject_symlink_components(root: Path, candidate: Path) -> None:
    """Ensure candidate stays confined beneath root after resolving symlinks."""
    try:
        root_resolved = root.resolve()
    except OSError as exc:
        raise SequenceQcManifestError("manifest path cannot be inspected safely") from exc
    try:
        candidate.relative_to(root)
    except ValueError:
        try:
            candidate.resolve().relative_to(root_resolved)
        except (OSError, ValueError) as exc:
            raise SequenceQcManifestError("manifest path escapes persisted job result root") from exc
        return
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root_resolved)
    except (OSError, ValueError) as exc:
        raise SequenceQcManifestError("manifest path escapes persisted job result root") from exc


def read_manifest_json_nofollow(
    path: Path,
    *,
    max_bytes: int = MAX_MANIFEST_BYTES,
    pinned_root_descriptor: Path | None = None,
) -> tuple[dict[str, Any], bytes, str, int]:
    """Read one manifest through component-wise no-follow descriptors."""
    if pinned_root_descriptor is None:
        absolute = Path(os.path.abspath(path))
        components = absolute.parts[1:]
        descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    else:
        try:
            components = path.relative_to(pinned_root_descriptor).parts
        except ValueError as exc:
            raise SequenceQcManifestError("manifest path escapes pinned result root") from exc
        descriptor = os.open(pinned_root_descriptor, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for index, component in enumerate(components):
            final = index == len(components) - 1
            flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
            if not final:
                flags |= os.O_DIRECTORY
            next_descriptor = os.open(component, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_descriptor
        file_stat = os.fstat(descriptor)
        if not stat.S_ISREG(file_stat.st_mode):
            raise SequenceQcManifestError("manifest path is not a regular file")
        size_bytes = int(file_stat.st_size)
        if size_bytes < 2 or size_bytes > max_bytes:
            raise SequenceQcManifestError("manifest size is invalid")
        with os.fdopen(descriptor, "rb", closefd=True) as handle:
            raw_bytes = handle.read(max_bytes + 1)
        descriptor = -1
    except (OSError, ValueError) as exc:
        raise SequenceQcManifestError("manifest path is unsafe") from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if len(raw_bytes) != size_bytes:
        raise SequenceQcManifestError("manifest changed while it was read")
    payload = _read_json_object(path, raw_bytes=raw_bytes)
    return payload, raw_bytes, hashlib.sha256(raw_bytes).hexdigest(), size_bytes


def find_canonical_fastq_manifest(
    result_root: str | Path,
    *,
    pinned_root_descriptor: bool = False,
) -> Path:
    """Resolve only ``fastq_qc/qc_manifest.json`` below one job root."""
    declared_root = Path(result_root).expanduser()
    # Confined symlink containment is verified via resolved.relative_to(root) below.
    if pinned_root_descriptor:
        root = declared_root
    else:
        try:
            root = declared_root.resolve(strict=True)
        except OSError as exc:
            raise SequenceQcManifestError("job result root is unavailable") from exc
    if not root.is_dir():
        raise SequenceQcManifestError("job result root is not a directory")
    manifest_path = root / "fastq_qc" / MANIFEST_FILENAME
    _reject_symlink_components(root, manifest_path)
    if not manifest_path.is_file():
        raise SequenceQcManifestError("canonical sequence-QC manifest is unavailable")
    if pinned_root_descriptor:
        return manifest_path
    try:
        resolved = manifest_path.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise SequenceQcManifestError("canonical sequence-QC manifest escapes result root") from exc
    return resolved


def _resolve_manifest_relative_path(manifest_dir: Path, raw_path: object) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise SequenceQcManifestError("artifact path must be a non-empty string")
    artifact_path = Path(raw_path)
    if artifact_path.is_absolute():
        raise SequenceQcManifestError(f"artifact path must be relative to manifest: {raw_path}")
    manifest_root = manifest_dir.resolve()
    candidate = Path(os.path.abspath(manifest_root / artifact_path))
    try:
        candidate.relative_to(manifest_root)
    except ValueError as exc:
        raise SequenceQcManifestError(f"artifact path escapes manifest directory: {raw_path}") from exc
    try:
        _reject_symlink_components(manifest_root, candidate)
    except SequenceQcManifestError as exc:
        raise SequenceQcManifestError(f"artifact path escapes safe manifest directory or traverses a symlink: {raw_path}") from exc
    return candidate


def _normalize_artifact_state(artifact: dict[str, Any], *, exists: bool, required: bool, has_path: bool) -> str:
    raw_state = artifact.get("state")
    if raw_state is not None:
        state = str(raw_state).strip().lower()
        if state not in ARTIFACT_STATES:
            raise SequenceQcManifestError(f"unsupported artifact state: {raw_state!r}")
    else:
        state = ""

    if exists:
        return "present"
    if required:
        return "missing_required"
    if not has_path:
        if not state:
            raise SequenceQcManifestError("pathless artifact must declare an explicit unavailable state")
        if state not in PATHLESS_ARTIFACT_STATES:
            raise SequenceQcManifestError(f"pathless artifact cannot use state: {state}")
        return state
    return state or "missing_optional"


def _descriptor_bound_digest(manifest_dir: Path, raw_path: str | Path) -> tuple[int, str]:
    candidate = _resolve_manifest_relative_path(manifest_dir, raw_path)
    root = manifest_dir.resolve()
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise SequenceQcManifestError("artifact is unavailable or unsafe") from exc
    if resolved == root:
        raise SequenceQcManifestError("artifact path resolves to manifest directory")
    file_fd: int | None = None
    try:
        file_fd = os.open(resolved, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
        details = os.fstat(file_fd)
        if not stat.S_ISREG(details.st_mode):
            raise SequenceQcManifestError("artifact is not a regular file")
        from services.scientific_artifacts.writer import descriptor_content_digest, ScientificArtifactError

        try:
            return descriptor_content_digest(file_fd, scope=str(root))
        except ScientificArtifactError as exc:
            raise SequenceQcManifestError(str(exc)) from exc
    except (FileNotFoundError, NotADirectoryError, OSError) as exc:
        raise SequenceQcManifestError("artifact is unavailable or unsafe") from exc
    finally:
        if file_fd is not None:
            os.close(file_fd)


def _normalize_artifacts(
    manifest_dir: Path,
    artifacts: object,
    *,
    strict_required: bool = True,
) -> list[dict[str, Any]]:
    if artifacts is None:
        return []
    if not isinstance(artifacts, list):
        raise SequenceQcManifestError("artifacts must be a list")

    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(artifacts):
        if not isinstance(item, dict):
            raise SequenceQcManifestError(f"artifact {index} must be an object")

        artifact = dict(item)
        declared_sha256 = artifact.get("sha256")
        declared_size_bytes = artifact.get("size_bytes")
        kind = str(artifact.get("kind") or "artifact")
        required = bool(artifact.get("required", False))
        raw_path = artifact.get("path")
        has_path = isinstance(raw_path, str) and bool(raw_path.strip())
        full_path: Path | None = None
        exists = False
        actual_size_bytes: int | None = None
        actual_sha256: str | None = None
        declared_path: str | None = None

        if has_path:
            declared_path = str(Path(str(raw_path)).as_posix())
            full_path = _resolve_manifest_relative_path(manifest_dir, raw_path)
            if full_path.exists():
                actual_size_bytes, actual_sha256 = _descriptor_bound_digest(manifest_dir, str(raw_path))
                exists = True
        elif required and strict_required:
            raise SequenceQcManifestError(f"required artifact missing path: {kind}")

        state = _normalize_artifact_state(artifact, exists=exists, required=required, has_path=has_path)

        if required and not exists and strict_required:
            raise SequenceQcManifestError(f"required artifact missing: {raw_path or kind}")

        artifact["kind"] = kind
        artifact["required"] = required
        artifact["declared_path"] = declared_path
        artifact["path"] = declared_path if exists else None
        artifact["exists"] = exists
        artifact["state"] = state
        artifact["declared_size_bytes"] = declared_size_bytes
        artifact["declared_sha256"] = declared_sha256
        artifact["size_bytes"] = actual_size_bytes
        artifact["actual_sha256"] = actual_sha256
        artifact["integrity_valid"] = bool(
            exists
            and isinstance(declared_sha256, str)
            and len(declared_sha256) == 64
            and declared_sha256 == actual_sha256
            and isinstance(declared_size_bytes, int)
            and declared_size_bytes == actual_size_bytes
        )
        artifact.setdefault("schema", SCHEMA_BY_KIND.get(kind, "sequence_qc.artifact.v1"))
        if state == "missing_after_workflow" and not artifact.get("missing_reason"):
            artifact["missing_reason"] = f"artifact path not found after workflow: {declared_path or kind}"
        elif state == "missing_optional" and not artifact.get("missing_reason"):
            artifact["missing_reason"] = f"optional artifact not present: {declared_path or kind}"
        elif state in PATHLESS_ARTIFACT_STATES and not artifact.get("unavailable_reason"):
            artifact["unavailable_reason"] = f"artifact unavailable: {state}"
        normalized.append(artifact)

    return normalized


def _normalize_top_level_path_sections(manifest_dir: Path, manifest: dict[str, Any]) -> None:
    for section_name in ("reference", "consensus"):
        section = manifest.get(section_name)
        if not isinstance(section, dict):
            continue
        raw_path = section.get("path")
        if raw_path is None or raw_path == "":
            section["path"] = None
            manifest[section_name] = section
            continue
        try:
            full_path = _resolve_manifest_relative_path(manifest_dir, raw_path)
        except SequenceQcManifestError as exc:
            message = str(exc).replace("artifact path", f"{section_name} path")
            raise SequenceQcManifestError(message) from exc
        declared_path = str(Path(str(raw_path)).as_posix())
        exists = full_path.exists()
        section["declared_path"] = declared_path
        section["path"] = declared_path if exists else None
        section["exists"] = exists
        section["size_bytes"] = full_path.stat().st_size if exists and full_path.is_file() else None
        manifest[section_name] = section


_SAFE_CONSENSUS_METHOD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]{0,127}$")


def _normalize_consensus_and_interpretation(manifest: dict[str, Any]) -> None:
    consensus = manifest.get("consensus")
    if not isinstance(consensus, dict):
        return

    method = str(consensus.get("method") or "").strip()
    if method and (not _SAFE_CONSENSUS_METHOD_RE.fullmatch(method) or ".." in method):
        raise SequenceQcManifestError(f"invalid consensus method identifier: {method}")
    consensus["fallback"] = bool(consensus.get("fallback", False))
    manifest["consensus"] = consensus


VERIFICATION_SCHEMA = "biomodstack.construct_verification.v2"
VERIFICATION_CHECKS = {
    "sequence_identity",
    "read_support",
    "coverage",
    "contamination",
    "topology",
}
VERIFICATION_CHECK_STATUSES = {"pass", "fail", "review", "not_evaluated"}
CANONICAL_PROFILE_PATH = Path(__file__).resolve().parents[3] / "config" / "ngs" / "construct_verify_profiles.json"


@lru_cache(maxsize=8)
def _cached_canonical_profiles(path_str: str, mtime_ns: int, size: int) -> dict[str, tuple[dict[str, Any], str]]:
    del mtime_ns, size
    canonical = json.loads(Path(path_str).read_text(encoding="utf-8"))
    profiles = canonical.get("profiles", {}) if isinstance(canonical, dict) else {}
    out: dict[str, tuple[dict[str, Any], str]] = {}
    if isinstance(profiles, dict):
        for pid, pvals in profiles.items():
            if isinstance(pvals, dict):
                digest = hashlib.sha256(
                    json.dumps(pvals, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
                ).hexdigest()
                out[str(pid)] = (pvals, digest)
    return out


def _load_canonical_profiles() -> dict[str, tuple[dict[str, Any], str]]:
    try:
        st = CANONICAL_PROFILE_PATH.stat()
        return _cached_canonical_profiles(str(CANONICAL_PROFILE_PATH), st.st_mtime_ns, st.st_size)
    except (OSError, json.JSONDecodeError):
        return {}


def _profile_is_canonically_pass_eligible(profile: Any) -> bool:
    if not isinstance(profile, dict):
        return False
    values = profile.get("values")
    if (
        profile.get("calibration_status") != "calibrated"
        or profile.get("public_accuracy_validated") is not True
        or not isinstance(values, dict)
        or values.get("automatic_pass_eligible") is not True
    ):
        return False
    declared_sha = profile.get("sha256")
    if isinstance(declared_sha, str) and declared_sha:
        computed = hashlib.sha256(
            json.dumps(values, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        if declared_sha != computed:
            return False
    return True


def _verification_shape_errors(manifest: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if manifest.get("schema") != VERIFICATION_SCHEMA:
        errors.append("schema")
    verdict = manifest.get("verdict")
    if verdict not in {"PASS", "FAIL", "REVIEW"}:
        errors.append("verdict")

    execution = manifest.get("execution")
    if not isinstance(execution, dict) or execution.get("status") != "SUCCEEDED" or execution.get("exit_code") != 0:
        errors.append("execution")

    profile = manifest.get("threshold_profile")
    if not isinstance(profile, dict):
        errors.append("threshold_profile")
    elif profile.get("calibration_status") not in {"experimental", "calibrated"} or not isinstance(
        profile.get("public_accuracy_validated"), bool
    ):
        errors.append("threshold_profile:calibration")

    provenance = manifest.get("provenance")
    if not isinstance(provenance, dict):
        errors.append("provenance")
    else:
        workflow = provenance.get("workflow")
        commands = provenance.get("commands")
        if not isinstance(workflow, dict) or not all(workflow.get(key) for key in ("name", "module", "version")):
            errors.append("provenance:workflow")
        if not isinstance(commands, list) or not commands:
            errors.append("provenance:commands")

    checks = manifest.get("checks")
    if not isinstance(checks, dict):
        return [*errors, "checks"]
    for name in VERIFICATION_CHECKS:
        check = checks.get(name)
        if not isinstance(check, dict) or check.get("status") not in VERIFICATION_CHECK_STATUSES:
            errors.append(f"check:{name}")

    inputs = manifest.get("inputs")
    required_inputs = ("reference", "observed", "support", "alignment", "alignment_index", "topology")
    if not isinstance(inputs, dict):
        errors.append("inputs")
    elif verdict == "PASS":
        for role in required_inputs:
            evidence = inputs.get(role)
            validation = evidence.get("semantic_validation") if isinstance(evidence, dict) else None
            if not isinstance(validation, dict) or validation.get("status") != "valid":
                errors.append(f"input:{role}")
        observed = inputs.get("observed")
        if not isinstance(observed, dict) or observed.get("independent_from_expected") is not True:
            errors.append("input:observed_independence")
    return errors


_MANIFEST_CACHE_MAX = 64
_MANIFEST_CACHE: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()


def _path_stat_sig(path: Path) -> tuple[int, ...] | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_mode, st.st_nlink, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _manifest_cache_key(
    path: Path,
    payload: dict[str, Any],
    raw_sha256: str,
    expected: tuple[str | None, str | None, str | None, str | None],
) -> tuple[Any, ...] | None:
    manifest_dir = path.parent
    sigs: list[tuple[str, tuple[int, ...] | None]] = []
    for sec in ("reference", "consensus"):
        item = payload.get(sec)
        raw_p = item.get("path") if isinstance(item, dict) else None
        if isinstance(raw_p, str) and raw_p.strip():
            sigs.append((f"{sec}:{raw_p}", _path_stat_sig(manifest_dir / raw_p)))
    artifacts = payload.get("artifacts")
    if isinstance(artifacts, list):
        for idx, item in enumerate(artifacts):
            if isinstance(item, dict):
                raw_p = item.get("path")
                if isinstance(raw_p, str) and raw_p.strip():
                    sigs.append((f"art:{idx}:{raw_p}", _path_stat_sig(manifest_dir / raw_p)))
    prof_sig = _path_stat_sig(CANONICAL_PROFILE_PATH)
    dir_sig = _path_stat_sig(manifest_dir)
    dir_id = (dir_sig[0], dir_sig[1], path.name) if dir_sig is not None else (str(path),)
    return (dir_id, raw_sha256, expected, tuple(sigs), prof_sig)


def clear_sequence_qc_manifest_cache() -> None:
    _MANIFEST_CACHE.clear()


def load_sequence_qc_manifest(
    manifest_path: str | Path,
    *,
    raw_bytes: bytes | None = None,
    expected_job_id: str | None = None,
    expected_workflow_id: str | None = None,
    expected_input_mode: str | None = None,
    expected_analysis_status: str | None = None,
    manifest_document: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Load and normalize a sequence-QC manifest without reading large artifacts."""
    path = Path(manifest_path).expanduser().resolve()
    try:
        payload = dict(manifest_document) if manifest_document is not None else _read_json_object(path, raw_bytes=raw_bytes)
    except SequenceQcManifestError:
        if path.parent.name != "verification":
            raise
        return {
            "artifact_schema_version": 2,
            "schema": VERIFICATION_SCHEMA,
            "verdict": "REVIEW",
            "reason_codes": ["MALFORMED_VERIFICATION_MANIFEST"],
            "checks": {},
            "artifacts": [],
        }

    if raw_bytes is not None:
        _raw_sha = hashlib.sha256(raw_bytes).hexdigest()
    elif manifest_document is not None:
        _raw_sha = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()
    else:
        _st_sig = _path_stat_sig(path)
        _raw_sha = str(_st_sig) if _st_sig is not None else ""
    _cache_key = _manifest_cache_key(
        path,
        payload,
        _raw_sha,
        (expected_job_id, expected_workflow_id, expected_input_mode, expected_analysis_status),
    ) if _raw_sha else None
    if _cache_key is not None and _cache_key in _MANIFEST_CACHE:
        _MANIFEST_CACHE.move_to_end(_cache_key)
        return copy.deepcopy(_MANIFEST_CACHE[_cache_key])

    version = payload.get("artifact_schema_version")
    if version not in (1, MANIFEST_SCHEMA_VERSION):
        raise SequenceQcManifestError(
            f"unsupported artifact_schema_version {version!r}; expected 1 or {MANIFEST_SCHEMA_VERSION}"
        )

    is_verification = payload.get("schema") == VERIFICATION_SCHEMA or path.parent.name == "verification"
    if not is_verification:
        from services.ont_ngs_contract import CANONICAL_ONT_WORKFLOWS, ONT_SEQUENCE_QC_MANIFEST_CONTRACT

        required = ONT_SEQUENCE_QC_MANIFEST_CONTRACT["required_top_level_fields"]
        missing = [field for field in required if field not in payload]
        if missing:
            raise SequenceQcManifestError(
                f"sequence-QC manifest missing required fields: {', '.join(sorted(missing))}"
            )
        workflow_id = payload.get("workflow_id")
        job_id = payload.get("job_id")
        input_mode = payload.get("input_mode")
        analysis_status = payload.get("analysis_status")
        workflow = CANONICAL_ONT_WORKFLOWS.get(workflow_id) if isinstance(workflow_id, str) else None
        if workflow is None:
            raise SequenceQcManifestError(f"unknown canonical workflow_id: {workflow_id!r}")
        if not isinstance(job_id, str) or not job_id.strip():
            raise SequenceQcManifestError("sequence-QC manifest job_id is missing")
        if input_mode not in workflow.input_modes:
            raise SequenceQcManifestError(
                f"input_mode {input_mode!r} is not valid for workflow {workflow_id!r}"
            )
        if not isinstance(analysis_status, str) or not analysis_status.strip():
            raise SequenceQcManifestError("sequence-QC manifest analysis_status is missing")
        if expected_job_id is not None and job_id != expected_job_id:
            raise SequenceQcManifestError("sequence-QC manifest job_id does not match persisted Job")
        if expected_workflow_id is not None and workflow_id != expected_workflow_id:
            raise SequenceQcManifestError("sequence-QC manifest workflow_id does not match persisted Job")
        if expected_input_mode is not None and input_mode != expected_input_mode:
            raise SequenceQcManifestError("sequence-QC manifest input_mode does not match persisted Job")
        if expected_analysis_status is not None and analysis_status != expected_analysis_status:
            raise SequenceQcManifestError("sequence-QC manifest analysis_status does not match persisted Job")
    manifest = dict(payload)
    manifest.pop("manifest_path", None)
    manifest.pop("manifest_dir", None)
    _normalize_top_level_path_sections(path.parent, manifest)
    manifest["artifacts"] = _normalize_artifacts(
        path.parent,
        manifest.get("artifacts", []),
        strict_required=not is_verification,
    )
    if is_verification:
        reasons = manifest.get("reason_codes")
        if not isinstance(reasons, list):
            reasons = []
        if _verification_shape_errors(manifest):
            manifest["verdict"] = "REVIEW"
            reasons.append("MALFORMED_VERIFICATION_MANIFEST")
        if any(a.get("state") == "missing_required" for a in manifest["artifacts"]):
            manifest["verdict"] = "REVIEW"
            reasons.append("REQUIRED_ARTIFACT_MISSING")
        required_present_artifacts = [
            artifact
            for artifact in manifest["artifacts"]
            if artifact.get("required") and artifact.get("state") == "present"
        ]
        if any(artifact.get("integrity_valid") is not True for artifact in required_present_artifacts):
            manifest["verdict"] = "REVIEW"
            reasons.append("ARTIFACT_INTEGRITY_INVALID")
        if any(
            not isinstance(artifact.get("semantic_validation"), dict)
            or artifact["semantic_validation"].get("status") != "valid"
            for artifact in required_present_artifacts
        ):
            manifest["verdict"] = "REVIEW"
            reasons.append("ARTIFACT_SEMANTIC_VALIDATION_FAILED")
        manifest["reason_codes"] = sorted({str(reason) for reason in reasons})
    _normalize_consensus_and_interpretation(manifest)
    if _cache_key is not None:
        _MANIFEST_CACHE[_cache_key] = copy.deepcopy(manifest)
        _MANIFEST_CACHE.move_to_end(_cache_key)
        while len(_MANIFEST_CACHE) > _MANIFEST_CACHE_MAX:
            _MANIFEST_CACHE.popitem(last=False)
    return manifest


def _validate_job_id(job_id: str) -> str:
    normalized = job_id.strip()
    if (
        not normalized
        or "/" in normalized
        or "\\" in normalized
        or ".." in normalized
        or not SAFE_JOB_ID_RE.match(normalized)
    ):
        raise SequenceQcManifestError(f"unsafe job_id: {job_id!r}")
    return normalized


def find_manifest_in_result_root(
    result_root: str | Path,
    *,
    pinned_root_descriptor: bool = False,
) -> Path:
    """Find a sequence-QC manifest below one already-authorized job root."""

    declared_root = Path(result_root).expanduser()
    # Confined symlink containment is verified via resolved.relative_to(root) below.
    if pinned_root_descriptor:
        root = declared_root
    else:
        try:
            root = declared_root.resolve(strict=True)
        except OSError as exc:
            raise SequenceQcManifestError("job result root is unavailable") from exc
    if not root.is_dir():
        raise SequenceQcManifestError("job result root is not a directory")

    candidates = [
        root / "verification" / MANIFEST_FILENAME,
        root / "fastq_qc" / MANIFEST_FILENAME,
        root / MANIFEST_FILENAME,
    ]
    candidates.extend(sorted(root.glob(f"**/{MANIFEST_FILENAME}")))

    seen: set[Path] = set()
    for candidate in candidates:
        _reject_symlink_components(root, candidate)
        if pinned_root_descriptor:
            if candidate in seen:
                continue
            seen.add(candidate)
            if candidate.is_file():
                return candidate
            continue
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if not resolved.is_file():
            continue
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise SequenceQcManifestError(
                f"manifest path escapes persisted job result root: {candidate}"
            ) from exc
        return resolved

    raise SequenceQcManifestError("sequence-QC manifest not found in persisted job result root")


def find_manifest_for_job(job_id: str, *, results_dir: str | Path | None = None) -> Path:
    """Legacy explicit-directory helper retained for existing non-route callers."""
    safe_job_id = _validate_job_id(job_id)
    root = Path(results_dir) if results_dir is not None else get_results_dir()
    job_dir = (root / safe_job_id).resolve()
    root_resolved = root.resolve()
    try:
        job_dir.relative_to(root_resolved)
    except ValueError as exc:
        raise SequenceQcManifestError(f"job directory escapes results root: {job_id!r}") from exc
    try:
        return find_manifest_in_result_root(job_dir)
    except SequenceQcManifestError as exc:
        if "not found" in str(exc):
            raise SequenceQcManifestError(
                f"sequence-QC manifest not found for job_id: {safe_job_id}"
            ) from exc
        raise
