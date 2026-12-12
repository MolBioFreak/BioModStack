#!/usr/bin/env python3
"""Emit producer-owned metadata for structure files before they leave a predictor task."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

_METHOD = re.compile(r"[a-z0-9][a-z0-9_-]*\Z")
_FORMAT_SUFFIXES = {"pdb": (".pdb", ".ent"), "mmcif": (".cif", ".mmcif")}
_RANK_PATTERNS = {
    "boltz": re.compile(r"(?:^|_)model_?(\d+)(?:\.[^.]+)?\Z", re.IGNORECASE),
    "protenix": re.compile(r"(?:^|_)sample_?(\d+)(?:\.[^.]+)?\Z", re.IGNORECASE),
}
COLABFOLD_CUDA_AF3_DIALECT = "colabfold_cuda_af3_v1"
COLABFOLD_CUDA_COMMIT = "b3b5187eb624132aa8ab1593cad1dd4793c9d7d9"
COLABFOLD_CUDA_BUILD_PROVENANCE_SCHEMA = "bms.colabfold_cuda.build_provenance.v1"
COLABFOLD_CUDA_BUILD_PROVENANCE_DEFAULT_PATH = Path("/opt/colabfold-cuda/BUILD_PROVENANCE.json")
COLABFOLD_CUDA_BUILD_PROVENANCE_ENV = "BMS_COLABFOLD_CUDA_BUILD_PROVENANCE_PATH"
IMPLEMENTATION_REVISION_UNKNOWN = "unknown"
_HEX_40 = re.compile(r"[0-9a-f]{40}\Z")
_HEX_64 = re.compile(r"[0-9a-f]{64}\Z")
_OPTIONAL_PRODUCER_META_KEYS = (
    "producer_dialect",
    "producer_runtime_commit",
    "runtime_backend",
    "fp8_enabled",
    "model_version",
    "implementation_revision",
    "producer_cpp_commit",
    "producer_patch_set_sha256",
    "build_provenance_sha256",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def compute_colabfold_cuda_patch_set_sha256(patches: Iterable[dict[str, Any]]) -> str:
    """Compute the canonical SHA256 digest of a colabfold_cuda patch manifest."""
    rows: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in patches:
        if not isinstance(item, dict):
            raise ValueError("patch manifest entry must be a mapping")
        fname = item.get("file")
        digest = item.get("sha256")
        if not isinstance(fname, str) or not fname or fname in seen:
            raise ValueError("patch manifest entry has invalid or duplicate filename")
        if not isinstance(digest, str) or not _HEX_64.fullmatch(digest):
            raise ValueError("patch manifest entry has invalid sha256 digest")
        seen.add(fname)
        rows.append((fname, digest))
    if not rows:
        raise ValueError("patch manifest must contain at least one patch")
    rows.sort(key=lambda pair: pair[0])
    payload = "\n".join(f"{digest}  {fname}" for fname, digest in rows) + "\n"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def derive_colabfold_cuda_implementation_revision(provenance: dict[str, Any] | None) -> str:
    """Derive an immutable implementation revision solely from a build receipt."""
    if not isinstance(provenance, dict):
        return IMPLEMENTATION_REVISION_UNKNOWN
    if provenance.get("schema") != COLABFOLD_CUDA_BUILD_PROVENANCE_SCHEMA:
        return IMPLEMENTATION_REVISION_UNKNOWN
    upstream = provenance.get("upstream_commit")
    cpp_commit = provenance.get("cpp_submodule_commit")
    if not isinstance(upstream, str) or not _HEX_40.fullmatch(upstream):
        return IMPLEMENTATION_REVISION_UNKNOWN
    if not isinstance(cpp_commit, str) or not _HEX_40.fullmatch(cpp_commit):
        return IMPLEMENTATION_REVISION_UNKNOWN
    modified = provenance.get("upstream_modified")
    if modified is False:
        if provenance.get("bms_patches"):
            return IMPLEMENTATION_REVISION_UNKNOWN
        derived = f"cf-{upstream[:8]}+cpp-{cpp_commit[:8]}+unpatched"
    elif modified is True:
        patch_set_sha256 = provenance.get("bms_patch_set_sha256")
        if not isinstance(patch_set_sha256, str) or not _HEX_64.fullmatch(patch_set_sha256):
            return IMPLEMENTATION_REVISION_UNKNOWN
        if "bms_patches" in provenance:
            patches = provenance.get("bms_patches")
            if not isinstance(patches, list):
                return IMPLEMENTATION_REVISION_UNKNOWN
            try:
                recomputed = compute_colabfold_cuda_patch_set_sha256(patches)
            except ValueError:
                return IMPLEMENTATION_REVISION_UNKNOWN
            if recomputed != patch_set_sha256:
                return IMPLEMENTATION_REVISION_UNKNOWN
        derived = f"cf-{upstream[:8]}+cpp-{cpp_commit[:8]}+patch-{patch_set_sha256[:12]}"
    else:
        return IMPLEMENTATION_REVISION_UNKNOWN
    declared = provenance.get("implementation_revision")
    if declared is not None and declared != derived:
        return IMPLEMENTATION_REVISION_UNKNOWN
    return derived


def extract_colabfold_cuda_build_provenance_labels(
    provenance: dict[str, Any] | Path | str | None,
) -> dict[str, str]:
    """Extract immutable implementation labels from a BUILD_PROVENANCE receipt."""
    if provenance is None:
        return {"implementation_revision": IMPLEMENTATION_REVISION_UNKNOWN}
    doc: Any
    if isinstance(provenance, (Path, str)):
        receipt_path = Path(provenance)
        if not receipt_path.is_file():
            return {"implementation_revision": IMPLEMENTATION_REVISION_UNKNOWN}
        try:
            raw_bytes = receipt_path.read_bytes()
            doc = json.loads(raw_bytes.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {"implementation_revision": IMPLEMENTATION_REVISION_UNKNOWN}
        receipt_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    elif isinstance(provenance, dict):
        doc = provenance
        canonical = (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        receipt_sha256 = hashlib.sha256(canonical).hexdigest()
    else:
        return {"implementation_revision": IMPLEMENTATION_REVISION_UNKNOWN}
    impl_rev = derive_colabfold_cuda_implementation_revision(doc)
    if impl_rev == IMPLEMENTATION_REVISION_UNKNOWN:
        return {"implementation_revision": IMPLEMENTATION_REVISION_UNKNOWN}
    labels: dict[str, str] = {
        "implementation_revision": impl_rev,
        "producer_runtime_commit": doc["upstream_commit"],
        "producer_cpp_commit": doc["cpp_submodule_commit"],
        "build_provenance_sha256": receipt_sha256,
    }
    if doc.get("upstream_modified") is True:
        labels["producer_patch_set_sha256"] = doc["bms_patch_set_sha256"]
    return labels


def resolve_implementation_revision_from_record(record: dict[str, Any] | None) -> str:
    """Resolve implementation_revision from a persisted record without reading host installs."""
    if not isinstance(record, dict):
        return IMPLEMENTATION_REVISION_UNKNOWN
    direct = record.get("implementation_revision")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    embedded = record.get("build_provenance")
    if isinstance(embedded, dict):
        derived = derive_colabfold_cuda_implementation_revision(embedded)
        if derived != IMPLEMENTATION_REVISION_UNKNOWN:
            return derived
    nested = record.get("native_producer")
    if isinstance(nested, dict):
        nested_rev = resolve_implementation_revision_from_record(nested)
        if nested_rev != IMPLEMENTATION_REVISION_UNKNOWN:
            return nested_rev
    upstream = record.get("producer_runtime_commit")
    cpp_commit = record.get("producer_cpp_commit")
    patch_sha = record.get("producer_patch_set_sha256")
    if (
        isinstance(upstream, str) and _HEX_40.fullmatch(upstream)
        and isinstance(cpp_commit, str) and _HEX_40.fullmatch(cpp_commit)
        and isinstance(patch_sha, str) and _HEX_64.fullmatch(patch_sha)
    ):
        return f"cf-{upstream[:8]}+cpp-{cpp_commit[:8]}+patch-{patch_sha[:12]}"
    return IMPLEMENTATION_REVISION_UNKNOWN


def _resolve_build_provenance_meta(
    *,
    producer_dialect: str | None,
    producer_runtime_commit: str | None,
    runtime_backend: str | None,
    model_version: str | None,
    implementation_revision: str | None,
    build_provenance: dict[str, Any] | Path | str | None,
    producer_cpp_commit: str | None,
    producer_patch_set_sha256: str | None,
    build_provenance_sha256: str | None,
) -> dict[str, str | None]:
    norm_model_version: str | None = None
    if model_version is not None:
        norm_model_version = str(model_version).strip()
        if not norm_model_version:
            raise ValueError("model_version must be a non-empty string or null")
    is_cf_cuda = runtime_backend == "colabfold_cuda" or producer_dialect == COLABFOLD_CUDA_AF3_DIALECT
    eff_commit = producer_runtime_commit
    eff_cpp = producer_cpp_commit
    eff_patch = producer_patch_set_sha256
    eff_prov_sha = build_provenance_sha256
    eff_impl_rev: str | None = None
    if build_provenance is not None:
        labels = extract_colabfold_cuda_build_provenance_labels(build_provenance)
        derived_rev = labels["implementation_revision"]
        if implementation_revision is not None:
            explicit_rev = str(implementation_revision).strip()
            if derived_rev != IMPLEMENTATION_REVISION_UNKNOWN and explicit_rev != derived_rev:
                raise ValueError("implementation_revision disagrees with build_provenance receipt")
        if eff_commit is not None and "producer_runtime_commit" in labels and eff_commit != labels["producer_runtime_commit"]:
            raise ValueError("producer_runtime_commit disagrees with build_provenance receipt")
        if eff_cpp is not None and "producer_cpp_commit" in labels and eff_cpp != labels["producer_cpp_commit"]:
            raise ValueError("producer_cpp_commit disagrees with build_provenance receipt")
        if eff_patch is not None and "producer_patch_set_sha256" in labels and eff_patch != labels["producer_patch_set_sha256"]:
            raise ValueError("producer_patch_set_sha256 disagrees with build_provenance receipt")
        eff_impl_rev = derived_rev if derived_rev != IMPLEMENTATION_REVISION_UNKNOWN else (
            str(implementation_revision).strip() if implementation_revision and str(implementation_revision).strip() else IMPLEMENTATION_REVISION_UNKNOWN
        )
        eff_commit = eff_commit or labels.get("producer_runtime_commit")
        eff_cpp = eff_cpp or labels.get("producer_cpp_commit")
        eff_patch = eff_patch or labels.get("producer_patch_set_sha256")
        eff_prov_sha = eff_prov_sha or labels.get("build_provenance_sha256")
    elif implementation_revision is not None:
        eff_impl_rev = str(implementation_revision).strip() or IMPLEMENTATION_REVISION_UNKNOWN
    elif is_cf_cuda:
        if (
            isinstance(eff_commit, str) and _HEX_40.fullmatch(eff_commit)
            and isinstance(eff_cpp, str) and _HEX_40.fullmatch(eff_cpp)
            and isinstance(eff_patch, str) and _HEX_64.fullmatch(eff_patch)
        ):
            eff_impl_rev = f"cf-{eff_commit[:8]}+cpp-{eff_cpp[:8]}+patch-{eff_patch[:12]}"
        else:
            eff_impl_rev = IMPLEMENTATION_REVISION_UNKNOWN
    return {
        "producer_runtime_commit": eff_commit,
        "model_version": norm_model_version,
        "implementation_revision": eff_impl_rev,
        "producer_cpp_commit": eff_cpp,
        "producer_patch_set_sha256": eff_patch,
        "build_provenance_sha256": eff_prov_sha,
    }


def _format_for(path: Path, allowed: tuple[str, ...]) -> str | None:
    suffix = path.suffix.lower()
    for source_format in allowed:
        if suffix in _FORMAT_SUFFIXES[source_format]:
            return source_format
    return None


def _producer_rank(method: str, name: str, *, dialect: str | None = None) -> int | None:
    pattern = _RANK_PATTERNS.get(method)
    if pattern is None:
        return None
    match = pattern.search(name)
    if match is not None:
        return int(match.group(1))
    if method == "protenix" and dialect == COLABFOLD_CUDA_AF3_DIALECT and name.lower().endswith(".cif"):
        return 0
    return None


def _installed_boltz_revision():
    """Record package identity when available; never require Git to publish."""
    from importlib.metadata import PackageNotFoundError, version
    from pathlib import Path
    import subprocess
    try:
        release = version('boltz-community')
    except PackageNotFoundError:
        return None
    # Both BMS recipe generations retain the build checkout. Do not invent a
    # source hash for a wheel-only installation, or block it for lacking one.
    try:
        if Path('/boltz/.git').is_dir():
            git = subprocess.run(['git', '-C', '/boltz', 'rev-parse', 'HEAD'],
                                 text=True, capture_output=True, timeout=3)
            actual = git.stdout.strip()
            if git.returncode == 0 and re.fullmatch(r'[0-9a-f]{40}', actual):
                return actual
    except (OSError, subprocess.TimeoutExpired):
        pass
    return 'boltz-community@' + release


def validate_native_options(revision: int | None, method: str, native_root: Path | None) -> None:
    if revision is not None and (type(revision) is not int or revision != 1):
        raise ValueError("unsupported protein science contract revision")
    if revision == 1 and (method != "boltz" or native_root is None):
        raise ValueError("marked native publication requires Boltz and native results root")
    if revision is None and native_root is not None:
        raise ValueError("native results root requires explicit revision 1")


def boltz_native_identity(*, native_root: Path, predictions_root: Path,
                          structure: Path, source: bytes, candidate_id: str,
                          document_id: str) -> dict[str, Any]:
    """Capture task-owned snapshots, derive native proof, then transport bytes."""
    from write_sequence_producer_manifest import _regular_file_bytes
    from lib.boltz_native_identity import derive_boltz_native_identity

    match = re.fullmatch(r"(.+)_model_(\d+)\.pdb", structure.name)
    if match is None:
        raise ValueError("non-native Boltz structure filename")
    record_id = match.group(1)
    native_root = native_root.resolve(strict=True)
    native_dir = native_root / "predictions" / record_id
    original = _regular_file_bytes(native_dir / structure.name, root=native_root)
    if source != original:
        raise ValueError("transported structure differs from native written structure")
    ledger_bytes = _regular_file_bytes(native_root / "processed" / "structures" / f"{record_id}.npz", root=native_root)
    names = {"pae": f"pae_{structure.stem}.npz", "plddt": f"plddt_{structure.stem}.npz",
             "confidence": f"confidence_{structure.stem}.json"}
    snapshots = {key: _regular_file_bytes(native_dir / name, root=native_root) for key, name in names.items()}
    evidence = derive_boltz_native_identity(
        source=source, structure_name=structure.name, ledger_bytes=ledger_bytes,
        pae_bytes=snapshots["pae"], plddt_bytes=snapshots["plddt"], confidence_bytes=snapshots["confidence"],
        candidate_id=candidate_id, document_id=document_id, provider_revision=_installed_boltz_revision())
    transported = [(name, snapshots[key], native_dir / name) for key, name in names.items()]
    transported.append((evidence["processed_structure"]["artifact_key"], ledger_bytes,
                        native_root / "processed" / "structures" / f"{record_id}.npz"))
    # Native prediction has closed these exact evidence files. Preserve separate
    # retained names without another NPZ body; metadata/evidence semantics stay exact.
    for name, data, original_path in transported:
        target = predictions_root / name
        if target.exists() and _regular_file_bytes(target, root=predictions_root) != data:
            raise ValueError("foreign existing native artifact at transport destination")
        if target.is_symlink():
            raise ValueError("symlink native artifact destination")
    for name, data, original_path in transported:
        target = predictions_root / name
        if not target.exists():
            import errno
            import os
            try:
                os.link(original_path, target, follow_symlinks=False)
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
            else:
                if _regular_file_bytes(target, root=predictions_root) == data:
                    continue
                # A genuinely changing legacy donor keeps the measured snapshot;
                # do not turn the reuse optimization into a new refusal.
                target.unlink()
            with target.open("xb") as handle:
                handle.write(data)
    return evidence


def build_manifest(
    *,
    predictions_root: Path,
    producer_method: str,
    producer_sample: str | None,
    formats: Iterable[str],
    protein_science_contract_revision: int | None = None,
    boltz_native_root: Path | None = None,
    producer_dialect: str | None = None,
    producer_runtime_commit: str | None = None,
    runtime_backend: str | None = None,
    fp8_enabled: bool | None = None,
    model_version: str | None = None,
    implementation_revision: str | None = None,
    build_provenance: dict[str, Any] | Path | str | None = None,
    producer_cpp_commit: str | None = None,
    producer_patch_set_sha256: str | None = None,
    build_provenance_sha256: str | None = None,
) -> dict[str, Any]:
    """Build the exact candidate inventory owned by one predictor invocation."""

    validate_native_options(protein_science_contract_revision, producer_method, boltz_native_root)
    resolved_meta = _resolve_build_provenance_meta(
        producer_dialect=producer_dialect,
        producer_runtime_commit=producer_runtime_commit,
        runtime_backend=runtime_backend,
        model_version=model_version,
        implementation_revision=implementation_revision,
        build_provenance=build_provenance,
        producer_cpp_commit=producer_cpp_commit,
        producer_patch_set_sha256=producer_patch_set_sha256,
        build_provenance_sha256=build_provenance_sha256,
    )
    if not _METHOD.fullmatch(producer_method):
        raise ValueError("producer_method is invalid")
    if producer_sample is not None and (not isinstance(producer_sample, str) or not producer_sample):
        raise ValueError("producer_sample must be a non-empty string or null")
    allowed = tuple(dict.fromkeys(formats))
    if not allowed or any(value not in _FORMAT_SUFFIXES for value in allowed):
        raise ValueError("formats must contain only pdb or mmcif")
    root = predictions_root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("predictions_root must be a directory")

    candidates: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        if not path.is_file() or path.is_symlink():
            continue
        source_format = _format_for(path, allowed)
        if source_format is None:
            continue
        relative = path.relative_to(root).as_posix()
        if PurePosixPath(relative).as_posix() != relative:
            raise ValueError("producer output key is noncanonical")
        source = None
        if protein_science_contract_revision == 1:
            from write_sequence_producer_manifest import _regular_file_bytes
            source = _regular_file_bytes(path, root=root)
        entry: dict[str, Any] = {
            "producer_method": producer_method,
            "producer_sample": producer_sample,
            "producer_rank": _producer_rank(producer_method, path.name, dialect=producer_dialect),
            "producer_output_key": relative,
            "producer_artifact_sha256": hashlib.sha256(source).hexdigest() if source is not None else _sha256(path),
            "source_format": source_format,
        }
        if producer_dialect is not None:
            entry["producer_dialect"] = producer_dialect
        if resolved_meta["producer_runtime_commit"] is not None:
            entry["producer_runtime_commit"] = resolved_meta["producer_runtime_commit"]
        if runtime_backend is not None:
            entry["runtime_backend"] = runtime_backend
        if fp8_enabled is not None:
            entry["fp8_enabled"] = bool(fp8_enabled)
        for meta_key in (
            "model_version",
            "implementation_revision",
            "producer_cpp_commit",
            "producer_patch_set_sha256",
            "build_provenance_sha256",
        ):
            if resolved_meta[meta_key] is not None:
                entry[meta_key] = resolved_meta[meta_key]
        candidates.append(entry)
        if protein_science_contract_revision == 1:
            candidates[-1]["protein_science_contract_revision"] = 1
            candidates[-1]["boltz_native_identity"] = boltz_native_identity(
                native_root=boltz_native_root, predictions_root=root, structure=path,
                source=source, candidate_id=relative, document_id=relative)
    if not candidates:
        raise ValueError("producer emitted no structure candidates")
    return {
        "schema_name": "structure_producer_candidates",
        "schema_version": 1,
        "candidates": candidates,
    }


def _relative_path(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if (not value or "\\" in value or path.is_absolute() or
            any(part in ("", ".", "..") for part in value.split("/"))):
        raise ValueError("publication path must be a contained canonical relative path")
    return path


def sequence_manifest(manifest: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
    """Mirror canonicalProducerOutputs without replacing sequence-owned identity."""
    required = {
        "producer_artifact_id", "producer_artifact_key", "producer_sample",
        "producer_sequence", "producer_fold", "producer_rank",
        "producer_submission_id", "producer_submission_name", "original_submission_identity",
    }
    if (not isinstance(metadata, dict) or set(metadata) != required or
            metadata["producer_artifact_id"] != metadata["producer_artifact_key"] or
            metadata["producer_sample"] != metadata["producer_artifact_id"]):
        raise ValueError("typed sequence producer metadata is invalid")
    prefix = str(_relative_path(metadata["producer_artifact_key"]))
    return {
        "schema_name": "sequence_structure_producer_candidates", "schema_version": 1,
        "candidates": [dict(metadata, producer_method=row["producer_method"],
                            producer_output_key=f"{prefix}/{row['producer_output_key']}",
                            producer_artifact_sha256=row["producer_artifact_sha256"],
                            source_format=row["source_format"],
                            **{k: row[k] for k in _OPTIONAL_PRODUCER_META_KEYS if k in row})
                       for row in manifest["candidates"]],
    }


def _load_af3_role_helpers():
    import sys
    lib_dir = str(Path(__file__).resolve().parent / "lib")
    if lib_dir not in sys.path:
        sys.path.insert(0, lib_dir)
    import cf_af3_common
    return cf_af3_common


def _regular_companion_bytes(path: Path, *, root: Path) -> bytes:
    """Read an optional confidence companion without following symlinks, preserving 0-byte producer failures."""
    import os
    import stat
    resolved_root = root.resolve(strict=True)
    rel = path.relative_to(resolved_root)
    fd = os.open(resolved_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in rel.parts[:-1]:
            next_fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        file_fd = os.open(rel.parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(file_fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("optional confidence companion is not a regular file")
            return stream.read()
    finally:
        os.close(fd)


def protenix_confidence_names(structure_name: str, *, dialect: str | None = None) -> dict[str, str]:
    """Map a declared Protenix full CIF filename to its exact companion JSON names.

    Resolves coordinates, summary (metrics), and full_detail (pae) strictly by exact
    sample stem and suffix so *_summary_confidences.json NEVER matches *_confidences.json.
    """
    af3 = _load_af3_role_helpers()
    roles = af3.resolve_exact_af3_role_names(structure_name, dialect=dialect)
    return {
        "metrics": roles[af3.AF3_ROLE_SUMMARY],
        "pae": roles[af3.AF3_ROLE_FULL_DETAIL],
    }


def write_publication(*, manifest_bytes: bytes, native_candidates: list[dict[str, Any]],
                      manifest: dict[str, Any], predictions_root: Path,
                      publication_dir: Path, published_structure_root: str,
                      structure_publication_dir: Path | None = None,
                      producer_dialect: str | None = None,
                      producer_runtime_commit: str | None = None,
                      runtime_backend: str | None = None,
                      fp8_enabled: bool | None = None,
                      model_version: str | None = None,
                      implementation_revision: str | None = None,
                      producer_cpp_commit: str | None = None,
                      producer_patch_set_sha256: str | None = None,
                      build_provenance_sha256: str | None = None,
                      job_id: str | None = None,
                      attempt_id: str | None = None) -> None:
    """Preserve invocation and native seed/sample paths in publication custody.

    The unchanged manifest digest scopes separate predictor tasks; native paths
    scope their seeds/samples. Nextflow copies this staged tree, not basenames.
    The archived manifest is byte-for-byte the original downstream document.
    """
    manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()
    target_root = _relative_path(published_structure_root) / manifest_digest
    staged_root = (structure_publication_dir if structure_publication_dir is not None
                   else publication_dir.parent / "structure_publication") / manifest_digest
    root = predictions_root.resolve(strict=True)
    staged_sources: dict[PurePosixPath, Path] = {}
    bindings = []
    destinations: set[str] = set()
    for native, candidate in zip(native_candidates, manifest["candidates"], strict=True):
        relative = _relative_path(native["producer_output_key"])
        source = root.joinpath(*relative.parts)
        if source.is_symlink() or not source.resolve(strict=True).is_relative_to(root):
            raise ValueError("publication source escaped native predictions root")
        digest = _sha256(source)
        if digest != candidate["producer_artifact_sha256"]:
            raise ValueError("publication source changed after manifest creation")
        destination = (target_root / relative).as_posix()
        if destination in destinations:
            raise ValueError("publication has duplicate native destinations")
        destinations.add(destination)
        staged_sources[relative] = source
        cand_dialect = candidate.get("producer_dialect") or producer_dialect
        cand_commit = candidate.get("producer_runtime_commit") or producer_runtime_commit
        cand_backend = candidate.get("runtime_backend") or runtime_backend
        cand_fp8 = candidate.get("fp8_enabled") if "fp8_enabled" in candidate else fp8_enabled
        binding_row: dict[str, Any] = {
            "producer_output_key": candidate["producer_output_key"],
            "published_relative_path": destination,
            "sha256": digest,
            "size_bytes": source.stat().st_size,
            "source_format": candidate["source_format"],
        }
        if cand_dialect is not None:
            binding_row["producer_dialect"] = cand_dialect
        if cand_commit is not None:
            binding_row["producer_runtime_commit"] = cand_commit
        if cand_backend is not None:
            binding_row["runtime_backend"] = cand_backend
        if cand_fp8 is not None:
            binding_row["fp8_enabled"] = bool(cand_fp8)
        for meta_key, fallback_val in (
            ("model_version", model_version),
            ("implementation_revision", implementation_revision),
            ("producer_cpp_commit", producer_cpp_commit),
            ("producer_patch_set_sha256", producer_patch_set_sha256),
            ("build_provenance_sha256", build_provenance_sha256),
        ):
            cand_val = candidate.get(meta_key) if meta_key in candidate else fallback_val
            if cand_val is not None:
                binding_row[meta_key] = cand_val
        bindings.append(binding_row)
        # Bind optional native confidence while the original predictor task owns
        # the files. Local and remote publishDir retain the same descriptors.
        is_native_protenix_cif = (
            candidate["producer_method"] == "protenix"
            and source.suffix.lower() == ".cif"
            and (
                cand_dialect == COLABFOLD_CUDA_AF3_DIALECT
                or bool(re.fullmatch(r"(.+)_sample_(\d+)\.cif", source.name))
                or bool(re.fullmatch(r"(.+?)(?:_seed\d+)?_sample(\d+)\.cif", source.name))
            )
        )
        if is_native_protenix_cif:
            af3 = _load_af3_role_helpers()
            parsed_id = af3.extract_seed_and_sample(relative.as_posix(), dialect=cand_dialect)
            role_names = protenix_confidence_names(source.name, dialect=cand_dialect)
            if role_names["metrics"] == role_names["pae"]:
                raise ValueError("ambiguous native confidence companion roles")
            confidence = {}
            for kind, name in role_names.items():
                companion = source.with_name(name)
                if companion.exists() or companion.is_symlink():
                    raw = _regular_companion_bytes(companion, root=root)
                    companion_relative = relative.with_name(name)
                    staged_sources[companion_relative] = companion
                    confidence[kind] = dict(published_relative_path=(target_root / companion_relative).as_posix(),
                                            sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw))
            bindings[-1]["confidence"] = confidence
            bindings[-1]["role_identity"] = {
                "stem": parsed_id["stem"],
                "task_stem": parsed_id["task_stem"],
                "seed": parsed_id["seed"],
                "sample": parsed_id["sample"],
                "coordinates": source.name,
                "summary": role_names["metrics"],
                "full_detail": role_names["pae"],
                "available_roles": [
                    "coordinates",
                    *(["summary"] if "metrics" in confidence else []),
                    *(["full_detail"] if "pae" in confidence else []),
                ],
                "missing_roles": [
                    *(["summary"] if "metrics" not in confidence else []),
                    *(["full_detail"] if "pae" not in confidence else []),
                ],
            }
    # Preserve exact optional companion role files in finalized-PDB mode,
    # where CIF companions are retained independently without cross-role matching.
    for companion in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        if not companion.is_file() or companion.is_symlink():
            continue
        cname = companion.name
        if (
            cname.endswith("_summary_confidences.json")
            or cname.endswith("_confidences.json")
            or "_summary_confidence_sample_" in cname and cname.endswith(".json")
            or "_full_data_sample_" in cname and cname.endswith(".json")
            or cname == "confidence.json"
            or cname.endswith("_ranking_scores.csv")
        ):
            staged_sources[_relative_path(companion.relative_to(root).as_posix())] = companion
    for relative, source in staged_sources.items():
        staged = staged_root.joinpath(*relative.parts)
        staged.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, staged)
    descriptor: dict[str, Any] = {
        "schema_name": "structure_producer_publication", "schema_version": 1,
        "producer_manifest": {
            "relative_path": f"run/protenix/producer/{manifest_digest}/producer_candidates.json",
            "sha256": manifest_digest,
        },
        "bindings": bindings,
    }
    eff_dialect = producer_dialect or (manifest["candidates"][0].get("producer_dialect") if manifest.get("candidates") else None)
    eff_commit = producer_runtime_commit or (manifest["candidates"][0].get("producer_runtime_commit") if manifest.get("candidates") else None)
    eff_backend = runtime_backend or (manifest["candidates"][0].get("runtime_backend") if manifest.get("candidates") else None)
    eff_fp8 = fp8_enabled if fp8_enabled is not None else (
        manifest["candidates"][0].get("fp8_enabled") if manifest.get("candidates") else None
    )
    if eff_dialect is not None:
        descriptor["producer_dialect"] = eff_dialect
    if eff_commit is not None:
        descriptor["producer_runtime_commit"] = eff_commit
    if eff_backend is not None:
        descriptor["runtime_backend"] = eff_backend
    if eff_fp8 is not None:
        descriptor["fp8_enabled"] = bool(eff_fp8)
    first_cand = manifest["candidates"][0] if manifest.get("candidates") else {}
    for meta_key, fallback_val in (
        ("model_version", model_version),
        ("implementation_revision", implementation_revision),
        ("producer_cpp_commit", producer_cpp_commit),
        ("producer_patch_set_sha256", producer_patch_set_sha256),
        ("build_provenance_sha256", build_provenance_sha256),
    ):
        eff_val = fallback_val if fallback_val is not None else first_cand.get(meta_key)
        if eff_val is not None:
            descriptor[meta_key] = eff_val
    if job_id is not None:
        descriptor["job_id"] = str(job_id)
    if attempt_id is not None:
        descriptor["attempt_id"] = str(attempt_id)
    destination_dir = publication_dir / manifest_digest
    destination_dir.mkdir(parents=True, exist_ok=True)
    (destination_dir / "producer_candidates.json").write_bytes(manifest_bytes)
    (destination_dir / "publication.json").write_text(
        json.dumps(descriptor, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predictions-root", required=True, type=Path)
    parser.add_argument("--producer-method", required=True)
    sample_group = parser.add_mutually_exclusive_group()
    sample_group.add_argument("--producer-sample")
    sample_group.add_argument("--producer-sample-base64")
    parser.add_argument("--format", dest="formats", action="append", required=True)
    parser.add_argument("--protein-science-contract-revision", type=int, choices=[1])
    parser.add_argument("--boltz-native-root", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--sequence-metadata-base64")
    parser.add_argument("--publication-dir", type=Path)
    parser.add_argument("--published-structure-root")
    parser.add_argument("--producer-dialect", default=None)
    parser.add_argument("--producer-runtime-commit", default=None)
    parser.add_argument("--runtime-backend", default=None)
    parser.add_argument("--fp8-enabled", default=None)
    parser.add_argument("--model-version", default=None)
    parser.add_argument("--implementation-revision", default=None)
    parser.add_argument("--build-provenance", type=Path, default=None)
    parser.add_argument("--producer-cpp-commit", default=None)
    parser.add_argument("--producer-patch-set-sha256", default=None)
    parser.add_argument("--job-id", default=None)
    parser.add_argument("--attempt-id", default=None)
    args = parser.parse_args(argv)
    fp8_enabled: bool | None = None
    if args.fp8_enabled is not None:
        norm_fp8 = str(args.fp8_enabled).strip().lower()
        if norm_fp8 in {"1", "true", "yes", "on"}:
            fp8_enabled = True
        elif norm_fp8 in {"0", "false", "no", "off"}:
            fp8_enabled = False
        else:
            parser.error(f"invalid --fp8-enabled boolean: {args.fp8_enabled!r}")
    if bool(args.publication_dir) != bool(args.published_structure_root):
        parser.error("publication-dir and published-structure-root must be supplied together")
    if (args.publication_dir or args.sequence_metadata_base64) and args.producer_method != "protenix":
        parser.error("publication and sequence metadata options currently apply only to Protenix")
    producer_sample = args.producer_sample
    if args.producer_sample_base64 is not None:
        producer_sample = base64.b64decode(
            args.producer_sample_base64, validate=True
        ).decode("utf-8")
    build_provenance = args.build_provenance
    is_cf_cuda = args.runtime_backend == "colabfold_cuda" or args.producer_dialect == COLABFOLD_CUDA_AF3_DIALECT
    if is_cf_cuda and build_provenance is None and args.implementation_revision is None:
        env_prov = os.environ.get(COLABFOLD_CUDA_BUILD_PROVENANCE_ENV)
        if env_prov is None:
            candidate_prov = COLABFOLD_CUDA_BUILD_PROVENANCE_DEFAULT_PATH
        elif env_prov.strip():
            candidate_prov = Path(env_prov.strip())
        else:
            candidate_prov = None
        if candidate_prov is not None and candidate_prov.is_file():
            build_provenance = candidate_prov
    manifest = build_manifest(
        predictions_root=args.predictions_root,
        producer_method=args.producer_method,
        producer_sample=producer_sample,
        formats=args.formats,
        protein_science_contract_revision=args.protein_science_contract_revision,
        boltz_native_root=args.boltz_native_root,
        producer_dialect=args.producer_dialect,
        producer_runtime_commit=args.producer_runtime_commit,
        runtime_backend=args.runtime_backend,
        fp8_enabled=fp8_enabled,
        model_version=args.model_version,
        implementation_revision=args.implementation_revision,
        build_provenance=build_provenance,
        producer_cpp_commit=args.producer_cpp_commit,
        producer_patch_set_sha256=args.producer_patch_set_sha256,
    )
    native_candidates = manifest["candidates"]
    if args.sequence_metadata_base64 is not None:
        metadata = json.loads(base64.b64decode(args.sequence_metadata_base64, validate=True).decode("utf-8"))
        manifest = sequence_manifest(manifest, metadata)
    manifest_bytes = (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    if args.publication_dir is not None:
        first_native = native_candidates[0] if native_candidates else {}
        write_publication(manifest_bytes=manifest_bytes, native_candidates=native_candidates,
                          manifest=manifest, predictions_root=args.predictions_root,
                          publication_dir=args.publication_dir,
                          published_structure_root=args.published_structure_root,
                          producer_dialect=args.producer_dialect,
                          producer_runtime_commit=first_native.get("producer_runtime_commit") or args.producer_runtime_commit,
                          runtime_backend=args.runtime_backend,
                          fp8_enabled=fp8_enabled,
                          model_version=first_native.get("model_version"),
                          implementation_revision=first_native.get("implementation_revision"),
                          producer_cpp_commit=first_native.get("producer_cpp_commit"),
                          producer_patch_set_sha256=first_native.get("producer_patch_set_sha256"),
                          build_provenance_sha256=first_native.get("build_provenance_sha256"),
                          job_id=args.job_id,
                          attempt_id=args.attempt_id)
    args.output.write_bytes(manifest_bytes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
