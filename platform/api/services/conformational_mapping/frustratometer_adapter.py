"""CM-owned adapter from canonical snapshots to PyTorch Frustratometer authority."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import math
import os
import stat
from pathlib import Path
from typing import Any, Mapping, Sequence

from services.frustratometer.reader import (
    FrustratometerReadError,
    list_native_artifacts,
    read_residues,
    read_singleresidue_mutations,
    read_summary,
    resolve_native_artifact_path,
)
from services.frustratometer.settings import (
    DIRECTORY,
    MODEL_ID,
    MODES,
    NATIVE_THRESHOLDS,
    classify_frustration_index,
    default_settings as default_frustratometer_settings,
    normalize_settings as normalize_frustratometer_settings,
)

from .contracts import (
    AA_ORDER,
    SHA256_RE,
    canonical_json_bytes,
    canonical_sha256,
    validate_schema,
)
from .structure_normalizer import (
    StructureMapError,
    normalize_conformational_mapping_structure,
)


class FrustratometerAdapterError(ValueError):
    """A CM snapshot or PyTorch Frustratometer output cannot satisfy canonical CM authority."""


class FrustratometerRuntimeError(RuntimeError):
    """The registered PyTorch Frustratometer runtime image is missing, unsafe, or mismatched."""


CM_THRESHOLD_POLICY_ID = "pytorch_frustratometer_singleresidue_v1"
CM_THRESHOLD_POLICY: dict[str, Any] = dict(NATIVE_THRESHOLDS["singleresidue"])
CM_THRESHOLD_POLICY_SHA256 = canonical_sha256(CM_THRESHOLD_POLICY)
FRUSTRATOMETER_SIF_NAME = "pytorch_frustratometer.sif"
CM_FRUSTRATOMETER_REQUIREDNESS = frozenset({"required", "optional", "disabled"})
CM_FRUSTRATOMETER_SELECTION_MODES = frozenset({"all", "evenly_spaced", "first_n"})
FRUSTRATOMETER_IMAGE_ENV_KEYS = (
    "BMS_SELECTED_IMAGE_PYTORCH_FRUSTRATOMETER_SIF",
    "BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF",
)

_THREE_TO_ONE = {
    "ALA": "A", "CYS": "C", "ASP": "D", "GLU": "E", "PHE": "F", "GLY": "G",
    "HIS": "H", "ILE": "I", "LYS": "K", "LEU": "L", "MET": "M", "ASN": "N",
    "PRO": "P", "GLN": "Q", "ARG": "R", "SER": "S", "THR": "T", "VAL": "V",
    "TRP": "W", "TYR": "Y",
}

_CLASS_MAP = {
    "highly": "high",
    "neutral": "neutral",
    "minimally": "minimally_frustrated",
}

_container_digest_cache: tuple[tuple[str, int, int, int, int, int], str] | None = None


def cm_singleresidue_score_class(score: float | None) -> str | None:
    """Classify a single-residue FrstIndex using canonical PyTorch Frustratometer thresholds."""

    state = classify_frustration_index("singleresidue", score)
    return _CLASS_MAP.get(state)


def default_cm_frustratometer_settings() -> dict[str, Any]:
    """Canonical default PyTorch Frustratometer settings for Conformational Mapping."""

    return normalize_cm_frustratometer_settings(default_frustratometer_settings())


def normalize_cm_frustratometer_settings(raw: Any = None) -> dict[str, Any]:
    """Normalize CM frustration settings and enforce singleresidue + 20-AA scan."""

    if raw is None:
        source: dict[str, Any] = default_frustratometer_settings()
    elif isinstance(raw, Mapping):
        source = dict(raw)
    else:
        raise FrustratometerAdapterError("frustratometer_settings must be a JSON object")

    raw_modes = source.get("modes")
    if raw_modes is None:
        modes_list = list(default_frustratometer_settings()["modes"])
    elif isinstance(raw_modes, str):
        modes_list = [m.strip() for m in raw_modes.split(",") if m.strip()]
    elif isinstance(raw_modes, (list, tuple)):
        modes_list = list(raw_modes)
    else:
        raise FrustratometerAdapterError("modes must be a non-empty list of frustration modes")
    if not any(isinstance(m, str) and m.strip().lower() == "singleresidue" for m in modes_list):
        modes_list.insert(0, "singleresidue")
    source["modes"] = modes_list
    if "singleresidue_scan" in source and not isinstance(source["singleresidue_scan"], bool):
        raise FrustratometerAdapterError("singleresidue_scan must be a boolean")
    source["singleresidue_scan"] = True
    try:
        normalized = normalize_frustratometer_settings(source)
    except ValueError as exc:
        raise FrustratometerAdapterError(str(exc)) from exc
    if "singleresidue" not in normalized["modes"] or normalized["singleresidue_scan"] is not True:
        raise FrustratometerAdapterError(
            "Conformational Mapping requires singleresidue mode with singleresidue_scan=True"
        )
    normalized["modes"] = [m for m in MODES if m in normalized["modes"]]
    return normalized


def normalize_cm_frustratometer_requiredness(raw: Any = None) -> str:
    if raw is None:
        return 'required'
    if not isinstance(raw, str) or raw not in CM_FRUSTRATOMETER_REQUIREDNESS:
        raise FrustratometerAdapterError('frustratometer_requiredness must be required, optional, or disabled')
    return raw


def default_cm_frustratometer_selection() -> dict[str, Any]:
    return {
        'max_candidates': None,
        'selection_mode': 'all',
        'exclude_physicality_rejected': False,
    }


def normalize_cm_frustratometer_selection(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise FrustratometerAdapterError('frustratometer_selection must be a JSON object')
    allowed = {'max_candidates', 'selection_mode', 'exclude_physicality_rejected'}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise FrustratometerAdapterError(f'frustratometer_selection has unknown fields: {unknown}')
    max_candidates = raw.get('max_candidates')
    if max_candidates is not None:
        if isinstance(max_candidates, bool) or not isinstance(max_candidates, int) or max_candidates < 1:
            raise FrustratometerAdapterError('frustratometer_selection.max_candidates must be a positive integer or null')
    raw_mode = raw.get('selection_mode')
    if raw_mode is None:
        selection_mode = 'all' if max_candidates is None else 'evenly_spaced'
    else:
        if not isinstance(raw_mode, str) or raw_mode not in CM_FRUSTRATOMETER_SELECTION_MODES:
            raise FrustratometerAdapterError('frustratometer_selection.selection_mode must be all, evenly_spaced, or first_n')
        selection_mode = raw_mode
    if max_candidates is not None and selection_mode == 'all':
        raise FrustratometerAdapterError('frustratometer_selection.selection_mode cannot be all when max_candidates is set')
    raw_exclude = raw.get('exclude_physicality_rejected', False)
    if not isinstance(raw_exclude, bool):
        raise FrustratometerAdapterError('frustratometer_selection.exclude_physicality_rejected must be a boolean')
    return {
        'max_candidates': max_candidates,
        'selection_mode': selection_mode,
        'exclude_physicality_rejected': raw_exclude,
    }


def select_cm_frustratometer_candidates(
    candidates: Sequence[Mapping[str, Any]],
    *,
    requiredness: str = 'required',
    selection: Mapping[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    norm_requiredness = normalize_cm_frustratometer_requiredness(requiredness)
    effective_selection = normalize_cm_frustratometer_selection(selection) or default_cm_frustratometer_selection()
    canonical_candidates = [dict(candidate) for candidate in candidates]
    seen_ids: set[str] = set()
    for candidate in canonical_candidates:
        cid = candidate.get('candidate_id')
        if not isinstance(cid, str) or not cid or cid in seen_ids:
            raise FrustratometerAdapterError('ensemble candidates must have unique non-empty candidate_id values')
        seen_ids.add(cid)
    if norm_requiredness == 'disabled':
        return [], canonical_candidates, effective_selection
    if effective_selection['exclude_physicality_rejected']:
        eligible = [
            candidate for candidate in canonical_candidates
            if not (isinstance(candidate.get('physicality'), Mapping) and candidate['physicality'].get('status') == 'rejected')
        ]
    else:
        eligible = list(canonical_candidates)
    max_candidates = effective_selection['max_candidates']
    mode = effective_selection['selection_mode']
    if max_candidates is None or max_candidates >= len(eligible):
        selected = list(eligible)
    else:
        k = max_candidates
        m = len(eligible)
        if mode == 'first_n':
            selected = list(eligible[:k])
        elif mode == 'evenly_spaced':
            if k == 1:
                selected = [eligible[0]]
            else:
                indices: list[int] = []
                seen_idx: set[int] = set()
                for i in range(k):
                    idx = round(i * (m - 1) / (k - 1))
                    if idx not in seen_idx:
                        seen_idx.add(idx)
                        indices.append(idx)
                selected = [eligible[idx] for idx in indices]
        else:
            raise FrustratometerAdapterError(f'unsupported selection_mode: {mode!r}')
    if norm_requiredness == 'required' and not selected:
        raise FrustratometerAdapterError('frustratometer_requiredness=required selected zero eligible candidates')
    selected_id_set = {candidate['candidate_id'] for candidate in selected}
    skipped = [candidate for candidate in canonical_candidates if candidate['candidate_id'] not in selected_id_set]
    return selected, skipped, effective_selection


def build_cm_frustratometer_summary(
    *,
    requiredness: str,
    all_candidate_ids: Sequence[str],
    selected_candidate_ids: Sequence[str],
    scored_candidate_ids: Sequence[str],
    selection: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    norm_requiredness = normalize_cm_frustratometer_requiredness(requiredness)
    effective_selection = normalize_cm_frustratometer_selection(selection) or default_cm_frustratometer_selection()
    all_ids = list(all_candidate_ids)
    selected_ids = list(selected_candidate_ids)
    scored_ids = list(scored_candidate_ids)
    scored_set = set(scored_ids)
    skipped_ids = [cid for cid in all_ids if cid not in scored_set]
    total = len(all_ids)
    if norm_requiredness == 'disabled' or len(scored_ids) == 0:
        status = 'skipped'
    elif len(scored_ids) == total:
        status = 'complete'
    else:
        status = 'partial'
    summary = {
        'schema_name': 'cm_frustratometer_summary',
        'schema_version': 1,
        'requiredness': norm_requiredness,
        'status': status,
        'total_candidates': total,
        'selected_candidate_ids': selected_ids,
        'scored_candidate_ids': scored_ids,
        'skipped_candidate_ids': skipped_ids,
        'max_candidates': effective_selection['max_candidates'],
        'selection_mode': effective_selection['selection_mode'],
        'exclude_physicality_rejected': effective_selection['exclude_physicality_rejected'],
    }
    validate_schema('cm_frustratometer_summary_v1', summary)
    return summary


def open_regular_no_follow(path: Path | str, *, label: str = "file") -> int:
    """Open one regular file by walking each path component with O_NOFOLLOW."""

    raw = os.fspath(path)
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise FrustratometerRuntimeError(f"{label} path is missing or invalid")
    target = Path(raw)
    parts = target.parts[1:] if target.is_absolute() else target.parts
    if not parts:
        raise FrustratometerRuntimeError(f"{label} path must refer to a regular file")
    if any(part == ".." for part in parts):
        raise FrustratometerRuntimeError(f"{label} path cannot traverse parent components")
    walk_parts = [part for part in parts if part not in {"", "."}]
    if not walk_parts:
        raise FrustratometerRuntimeError(f"{label} path must refer to a regular file")

    base_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    dir_flags = base_flags | getattr(os, "O_DIRECTORY", 0)
    dir_fd = -1
    try:
        root_start = "/" if target.is_absolute() else "."
        dir_fd = os.open(root_start, dir_flags)
        for part in walk_parts[:-1]:
            next_fd = os.open(part, dir_flags, dir_fd=dir_fd)
            os.close(dir_fd)
            dir_fd = next_fd
        file_fd = os.open(walk_parts[-1], base_flags, dir_fd=dir_fd)
        info = os.fstat(file_fd)
        if not stat.S_ISREG(info.st_mode):
            os.close(file_fd)
            raise FrustratometerRuntimeError(f"{label} must be a regular file")
        return file_fd
    except FrustratometerRuntimeError:
        raise
    except OSError as exc:
        raise FrustratometerRuntimeError(
            f"{label} cannot be opened without following symlinks: {exc}"
        ) from exc
    finally:
        if dir_fd >= 0:
            os.close(dir_fd)


def sha256_fd(fd: int) -> str:
    """Compute SHA-256 over the full contents of an open regular file descriptor."""

    os.lseek(fd, 0, os.SEEK_SET)
    digest = hashlib.sha256()
    while True:
        chunk = os.read(fd, 1024 * 1024)
        if not chunk:
            break
        digest.update(chunk)
    os.lseek(fd, 0, os.SEEK_SET)
    return digest.hexdigest()


def open_verified_container(path: Path | str, expected_sha256: str) -> tuple[int, str]:
    """Open one SIF no-follow and verify its SHA-256 on the pinned file descriptor."""

    normalized = str(expected_sha256 or "").strip().lower()
    if normalized.startswith("sha256:"):
        normalized = normalized[len("sha256:"):]
    if not SHA256_RE.fullmatch(normalized):
        raise FrustratometerRuntimeError("expected container SHA-256 is malformed")
    fd = open_regular_no_follow(path, label="PyTorch Frustratometer container")
    try:
        actual = sha256_fd(fd)
        if actual != normalized:
            os.close(fd)
            raise FrustratometerRuntimeError(
                "PyTorch Frustratometer container digest does not match installed bytes"
            )
        os.set_inheritable(fd, True)
        return fd, actual
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


class PinnedContainer:
    """Context manager holding a verified inheritable container file descriptor."""

    def __init__(self, path: Path | str, expected_sha256: str) -> None:
        self._path = Path(path)
        self._expected_sha256 = expected_sha256
        self.fd: int | None = None
        self.sha256: str = ""

    def __enter__(self) -> "PinnedContainer":
        self.fd, self.sha256 = open_verified_container(self._path, self._expected_sha256)
        return self

    @property
    def fd_path(self) -> Path:
        if self.fd is None:
            raise FrustratometerRuntimeError("pinned container is closed")
        return Path(f"/proc/self/fd/{self.fd}")

    def close(self) -> None:
        if self.fd is not None:
            fd = self.fd
            self.fd = None
            os.close(fd)

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _stat_signature(path: Path, fd: int) -> tuple[str, str, int, int, int, int, int, int]:
    info = os.fstat(fd)
    return (
        str(path),
        os.path.realpath(path),
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _resolve_managed_frustratometer_digest(container_dir: Path) -> str | None:
    selector = "BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF"
    store_root = Path(
        os.environ.get("BMS_RUNTIME_IMAGE_STORE", "").strip()
        or container_dir / ".image-store"
    )
    if not store_root.is_absolute() or not (
        (store_root / "references" / "state.json").is_file()
        or (store_root / "state.json").is_file()
    ):
        return None
    try:
        from scripts.lib.runtime_image_lifecycle import load_state, object_path
        from scripts.lib.shared_runtime_images import verify_image_cached

        state = load_state(store_root)
        configured = (
            os.environ.get("BMS_SELECTED_IMAGE_PYTORCH_FRUSTRATOMETER_SIF", "").strip()
            or os.environ.get(selector, "").strip()
        )
        if configured:
            matches = [
                release["images"][selector]
                for release in state.get("releases", {}).values()
                if selector in (release.get("images") or {})
                and release["images"][selector].get("path") == configured
            ]
            if not matches:
                return None
            image = matches[0]
        else:
            lane = os.environ.get("BMS_RUNTIME_IMAGE_LANE", "production")
            release_id = (state.get("current") or {}).get(lane)
            if not release_id:
                return None
            image = ((state.get("releases", {}).get(release_id) or {}).get("images") or {}).get(selector)
            if not isinstance(image, Mapping):
                return None
        obj = object_path(store_root, str(image["sha256"]))
        if str(obj) != image.get("path"):
            return None
        verified = verify_image_cached(obj, str(image["sha256"]))
        return str(verified["sha256"])
    except Exception:
        return None


def cm_analysis_runtime_registry_v1(container_dir: Path | str) -> dict[str, str]:
    """Return CM's stable v1 runtime projection for PyTorch Frustratometer."""

    global _container_digest_cache
    root = Path(container_dir)
    managed_digest = _resolve_managed_frustratometer_digest(root)
    if managed_digest is not None:
        return {
            "container_name": FRUSTRATOMETER_SIF_NAME,
            "container_sha256": managed_digest,
        }
    configured = next(
        (os.environ.get(key, "").strip() for key in FRUSTRATOMETER_IMAGE_ENV_KEYS if os.environ.get(key, "").strip()),
        "",
    )
    image_path = Path(configured) if configured else root / FRUSTRATOMETER_SIF_NAME
    fd = open_regular_no_follow(image_path, label="registered PyTorch Frustratometer container")
    try:
        sig = _stat_signature(image_path, fd)
        if _container_digest_cache is not None and _container_digest_cache[0] == sig:
            digest = _container_digest_cache[1]
        else:
            digest = sha256_fd(fd)
            if _stat_signature(image_path, fd) == sig:
                _container_digest_cache = (sig, digest)
    finally:
        os.close(fd)
    return {
        "container_name": FRUSTRATOMETER_SIF_NAME,
        "container_sha256": digest,
    }


def read_structure_bytes_nofollow(path: Path | str) -> bytes:
    """Read a regular structure file without following symlinks on any path component."""

    try:
        fd = open_regular_no_follow(path, label="structure")
    except FrustratometerRuntimeError as exc:
        raise FrustratometerAdapterError(str(exc)) from exc
    try:
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        data = b"".join(chunks)
    except OSError as exc:
        raise FrustratometerAdapterError(f"cannot read structure without following symlinks: {exc}") from exc
    finally:
        os.close(fd)
    if not data:
        raise FrustratometerAdapterError("structure file is empty")
    return data


def build_cm_frustratometer_source_inspection(
    snapshot: Mapping[str, Any],
) -> dict[str, Any]:
    """Project one exact CM snapshot into pre-conformer sequence/chain scope metadata."""

    try:
        validate_schema("cm_complex_snapshot_v1", snapshot)
    except Exception as exc:
        raise FrustratometerAdapterError(f"CM source snapshot is invalid: {exc}") from exc

    mappings_by_source: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for mapping in snapshot["instance_mappings"]:
        mappings_by_source.setdefault(
            (str(mapping["source_entity_id"]), str(mapping["source_instance_id"])),
            [],
        ).append(mapping)

    projected: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    seen_identities: set[tuple[str, str]] = set()
    source_order = 0
    for entity in snapshot["entities"]:
        if entity["entity_type"] != "protein":
            continue
        sequence = str(entity["sequence"])
        for instance_id in entity["ordered_instance_ids"]:
            source_identity = (str(entity["source_entity_id"]), str(instance_id))
            if not mappings_by_source.get(source_identity):
                raise FrustratometerAdapterError(
                    "CM source snapshot does not map each protein instance"
                )
            selector = {
                "entity_instance_id": source_identity[1],
                "source_entity_id": source_identity[0],
                "label_asym_id": None,
                "auth_asym_id": None,
            }
            if source_identity in seen_identities:
                raise FrustratometerAdapterError(
                    "CM source snapshot has ambiguous source protein identity"
                )
            seen_identities.add(source_identity)
            projected.append((
                source_order,
                {**selector, "pdb_chain_id": None},
                {**selector, "sequence_start": 1, "sequence_end": len(sequence)},
            ))
            source_order += 1

    if not projected:
        raise FrustratometerAdapterError("CM source snapshot has no protein entity")
    projected.sort(key=lambda item: (
        item[0],
        item[1]["entity_instance_id"],
        item[1]["source_entity_id"],
    ))
    return {
        "source_models": [1],
        "selected_source_model": 1,
        "observed_altlocs": [""],
        "selected_altloc": "",
        "protein_entities": [item[1] for item in projected],
        "protein_sequence_spans": [item[2] for item in projected],
        "mapped_residues": [],
    }


def bind_cm_candidate_snapshot_bytes(
    snapshot: Mapping[str, Any], *, candidate_id: str,
    source_bytes: bytes, source_suffix: str, source_relative_path: str | None = None,
) -> dict[str, Any]:
    """Bind candidate hierarchy from the exact no-follow source generation."""

    try:
        validate_schema("cm_complex_snapshot_v1", snapshot)
        observed: dict[str, tuple[str, str]] = {}
        if source_suffix.lower() in {".cif", ".mmcif"}:
            from Bio.PDB.MMCIF2Dict import MMCIF2Dict

            cif = MMCIF2Dict(io.StringIO(source_bytes.decode("utf-8")))

            def values(name: str) -> list[str]:
                value = cif.get(name, [])
                return [str(item) for item in value] if isinstance(value, list) else [str(value)]

            auth = values("_atom_site.auth_asym_id")
            label = values("_atom_site.label_asym_id")
            entity = values("_atom_site.label_entity_id")
            if not auth or len({len(auth), len(label), len(entity)}) != 1:
                raise FrustratometerAdapterError(
                    "candidate mmCIF has incomplete output hierarchy identity"
                )
            for auth_id, label_id, entity_id in zip(auth, label, entity, strict=True):
                identity = (label_id, entity_id)
                previous = observed.setdefault(auth_id, identity)
                if previous != identity:
                    raise FrustratometerAdapterError(
                        "candidate mmCIF maps one author chain ambiguously"
                    )
        elif source_suffix.lower() == ".pdb":
            from Bio.PDB import PDBParser

            text = io.StringIO(source_bytes.decode("ascii"))
            model = next(PDBParser(QUIET=True).get_structure("candidate", text).get_models())
            observed = {str(chain.id): (str(chain.id), "") for chain in model.get_chains()}
            if not observed:
                raise FrustratometerAdapterError("candidate PDB has no output chains")
        else:
            raise FrustratometerAdapterError("candidate structure format is unsupported")

        bound = copy.deepcopy(dict(snapshot))
        bound["original_source_sha256"] = hashlib.sha256(source_bytes).hexdigest()
        if source_relative_path is not None:
            bound["original_source_path"] = source_relative_path
        entity_by_source = {item["source_entity_id"]: item for item in bound["entities"]}
        mapping_candidate_ids = {
            str(mapping["candidate_id"])
            for mapping in bound["instance_mappings"]
        }
        if candidate_id in mapping_candidate_ids:
            selected_candidate_ids = {candidate_id}
        elif len(mapping_candidate_ids) == 1:
            selected_candidate_ids = mapping_candidate_ids
        else:
            raise FrustratometerAdapterError(
                "CM snapshot lacks a requested-candidate output mapping"
            )
        candidate_mappings: list[dict[str, Any]] = []
        seen_source_keys: set[tuple[str, str]] = set()
        for mapping in bound["instance_mappings"]:
            if mapping["candidate_id"] not in selected_candidate_ids:
                continue
            source_key = (mapping["source_entity_id"], mapping["source_instance_id"])
            if source_key in seen_source_keys:
                raise FrustratometerAdapterError(
                    "CM snapshot candidate output mapping is ambiguous"
                )
            seen_source_keys.add(source_key)
            candidate_mappings.append(mapping)
        required_protein_keys = {
            (entity["source_entity_id"], instance_id)
            for entity in bound["entities"]
            if entity["entity_type"] == "protein"
            for instance_id in entity["ordered_instance_ids"]
        }
        missing_protein_keys = required_protein_keys - seen_source_keys
        if missing_protein_keys:
            raise FrustratometerAdapterError(
                "CM snapshot lacks a requested-candidate protein output mapping"
            )
        bound["instance_mappings"] = candidate_mappings
        for mapping in bound["instance_mappings"]:
            declared_auth = str(
                mapping.get("output_auth_asym_id") or mapping["source_instance_id"]
            )
            output = observed.get(declared_auth) or observed.get(mapping["source_instance_id"])
            source_entity = entity_by_source[mapping["source_entity_id"]]
            if output is None:
                if source_entity["entity_type"] == "protein":
                    raise FrustratometerAdapterError(
                        "candidate structure omits an authorized protein instance"
                    )
            else:
                mapping["output_label_asym_id"] = output[0]
                mapping["output_entity_id"] = output[1] or mapping["source_entity_id"]
                mapping["output_auth_asym_id"] = (
                    declared_auth if declared_auth in observed else mapping["source_instance_id"]
                )
            mapping["candidate_id"] = candidate_id
        bound["normalized_source_sha256"] = canonical_sha256({
            key: value for key, value in bound.items()
            if key != "normalized_source_sha256"
        })
        validate_schema("cm_complex_snapshot_v1", bound)
        return bound
    except FrustratometerAdapterError:
        raise
    except Exception as exc:
        raise FrustratometerAdapterError(
            f"cannot bind candidate output hierarchy from immutable bytes: {exc}"
        ) from exc


def derive_producer_authority(
    complex_snapshot: Mapping[str, Any],
    *,
    source_sha256: str,
    target_id: str,
    candidate_id: str,
) -> dict[str, Any]:
    """Validate a CM snapshot and derive neutral producer output identity."""

    try:
        validate_schema("cm_complex_snapshot_v1", complex_snapshot)
    except Exception as exc:
        raise FrustratometerAdapterError(f"CM snapshot typed schema is invalid: {exc}") from exc
    expected_normalized = canonical_sha256({
        key: value
        for key, value in complex_snapshot.items()
        if key != "normalized_source_sha256"
    })
    if complex_snapshot["normalized_source_sha256"] != expected_normalized:
        raise FrustratometerAdapterError("CM snapshot normalized canonical hash mismatch")
    if complex_snapshot["target_id"] != target_id:
        raise FrustratometerAdapterError("CM snapshot target identity mismatch")
    if complex_snapshot["original_source_sha256"] != source_sha256:
        raise FrustratometerAdapterError("CM snapshot source hash binding mismatch")

    mappings: dict[tuple[str, str], Mapping[str, Any]] = {}
    for mapping in complex_snapshot["instance_mappings"]:
        if mapping["candidate_id"] != candidate_id:
            continue
        key = (mapping["source_entity_id"], mapping["source_instance_id"])
        if key in mappings:
            raise FrustratometerAdapterError("CM snapshot candidate protein mapping is ambiguous")
        mappings[key] = mapping

    entities: list[dict[str, Any]] = []
    output_identities: set[tuple[str, str, str]] = set()
    for source_entity in complex_snapshot["entities"]:
        if source_entity["entity_type"] != "protein":
            continue
        source_entity_id = source_entity["source_entity_id"]
        for instance_id in source_entity["ordered_instance_ids"]:
            mapping = mappings.get((source_entity_id, instance_id))
            if mapping is None:
                raise FrustratometerAdapterError(
                    "CM snapshot has no candidate mapping for an authorized protein instance"
                )
            output_identity = (
                mapping["output_entity_id"],
                mapping["output_label_asym_id"],
                mapping["output_auth_asym_id"],
            )
            if output_identity in output_identities:
                raise FrustratometerAdapterError("CM snapshot output protein identity is ambiguous")
            output_identities.add(output_identity)
            entities.append({
                "entity_type": "protein",
                "entity_instance_id": instance_id,
                "source_entity_id": mapping["output_entity_id"],
                "label_asym_id": mapping["output_label_asym_id"],
                "auth_asym_id": mapping["output_auth_asym_id"],
                "sequence": source_entity["sequence"],
            })
    if not entities:
        raise FrustratometerAdapterError("CM snapshot authorizes no protein entities")
    return {
        "schema_name": "producer_manifest",
        "schema_version": 1,
        "source_sha256": source_sha256,
        "cm_complex_snapshot_sha256": canonical_sha256(complex_snapshot),
        "entities": entities,
    }


def normalize_cm_structure(
    *,
    input_path: Path | str,
    output_pdb_path: Path | str,
    map_path: Path | str,
    target_id: str,
    candidate_id: str,
    complex_snapshot: Mapping[str, Any],
    selected_model: int | None = None,
    selected_altloc: str = "A",
) -> dict[str, Any]:
    """Normalize one CM candidate structure to canonical PDB + cm_structure_map_v1."""

    try:
        return normalize_conformational_mapping_structure(
            input_path=input_path,
            output_pdb_path=output_pdb_path,
            map_path=map_path,
            target_id=target_id,
            candidate_id=candidate_id,
            complex_snapshot=complex_snapshot,
            source_model=selected_model,
            selected_altloc=selected_altloc,
        )
    except StructureMapError as exc:
        raise FrustratometerAdapterError(str(exc)) from exc


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _find_singleresidue_mutations_sha256(output_root: Path) -> str:
    artifacts = list_native_artifacts(output_root)
    matches = [
        item["relative_path"]
        for item in artifacts
        if str(item.get("name") or "").endswith("_singleresidue_mutations")
    ]
    if not matches:
        raise FrustratometerAdapterError(
            f"PyTorch Frustratometer single-residue mutation table missing under {output_root}"
        )
    mutation_path = resolve_native_artifact_path(output_root, matches[0])
    return _sha256_file(mutation_path)


def _normalize_container_digest(raw: Any) -> str | None:
    text = str(raw or "").strip().lower()
    if text.startswith("sha256:"):
        text = text[len("sha256:"):]
    return text if SHA256_RE.match(text) else None


def build_cm_landscape_from_frustratometer_output(
    output_root: Path | str,
    structure_map: Mapping[str, Any],
    *,
    target_id: str | None = None,
    candidate_id: str | None = None,
    settings: Mapping[str, Any] | None = None,
    package_version: str | None = None,
    image_digest: str | None = None,
) -> dict[str, Any]:
    """Construct a validated cm_frustration_landscape_v1 directly from PyTorch Frustratometer outputs.

    Reads native outputs exclusively through services.frustratometer.reader
    (read_summary, read_residues, read_singleresidue_mutations) and classifies
    every single-residue substitution with the canonical 0.55 / -1.0 cutoffs.
    """

    try:
        validate_schema("cm_structure_map_v1", structure_map)
    except Exception as exc:
        raise FrustratometerAdapterError(f"invalid cm_structure_map_v1: {exc}") from exc

    resolved_target_id = str(target_id or structure_map["target_id"])
    resolved_candidate_id = str(candidate_id or structure_map["candidate_id"])
    if resolved_target_id != structure_map["target_id"] or resolved_candidate_id != structure_map["candidate_id"]:
        raise FrustratometerAdapterError("structure_map target/candidate identity mismatch")

    root = Path(output_root)
    try:
        summary = read_summary(root)
        _residues_doc = read_residues(root, include_rebuilt=True)
        mutations_doc = read_singleresidue_mutations(root)
        raw_mutations_sha256 = _find_singleresidue_mutations_sha256(root)
    except FrustratometerReadError as exc:
        raise FrustratometerAdapterError(str(exc)) from exc

    if not (summary.get("available_scans") or {}).get("singleresidue_mutations"):
        raise FrustratometerAdapterError(
            "PyTorch Frustratometer output lacks required singleresidue_mutations scan"
        )

    effective_settings = normalize_cm_frustratometer_settings(
        settings if settings is not None else summary.get("settings")
    )
    pkg_version = str(package_version or summary.get("package_version") or "0.1.0").strip() or "0.1.0"
    container_hex = _normalize_container_digest(
        image_digest if image_digest is not None else summary.get("image_digest")
    )
    checkpoint_id = f"pytorch_frustratometer:{pkg_version}"
    checkpoint_sha256 = canonical_sha256(effective_settings)
    tool_sha256 = canonical_sha256({
        "model_id": MODEL_ID,
        "package_version": pkg_version,
        "image_digest": container_hex or "",
    })

    by_auth: dict[tuple[str, int, str], dict[str, list[dict[str, Any]]]] = {}
    by_res_idx: dict[tuple[str, int], dict[str, list[dict[str, Any]]]] = {}
    input_issues: list[dict[str, Any]] = []
    for row_index, row in enumerate(mutations_doc.get("mutations") or [], start=2):
        aa_mut = str(row.get("aa_mutant") or "").strip().upper()
        aa_nat = str(row.get("aa_native") or "").strip().upper()
        if aa_mut not in AA_ORDER or aa_nat not in AA_ORDER:
            input_issues.append({
                "line_number": row_index,
                "status": "malformed_row",
                "reason": "non-canonical amino acid in singleresidue_mutations",
                "raw_identity": {
                    "chain": row.get("chain"),
                    "res_idx": row.get("res_idx"),
                    "aa_native": row.get("aa_native"),
                    "aa_mutant": row.get("aa_mutant"),
                },
            })
            continue
        auth_chain = str(row.get("auth_chain") or row.get("chain") or "")
        auth_seq = row.get("auth_seq")
        ins_code = str(row.get("ins_code") or "")
        if isinstance(auth_seq, int) and not isinstance(auth_seq, bool):
            by_auth.setdefault((auth_chain, auth_seq, ins_code), {}).setdefault(aa_mut, []).append(row)
        chain = str(row.get("chain") or "")
        res_idx = row.get("res_idx")
        if isinstance(res_idx, int) and not isinstance(res_idx, bool):
            by_res_idx.setdefault((chain, res_idx), {}).setdefault(aa_mut, []).append(row)

    residues: list[dict[str, Any]] = []
    chain_ordinals: dict[str, int] = {}
    for map_row in structure_map["rows"]:
        if map_row["status"] != "mapped":
            continue
        wt = _THREE_TO_ONE.get(str(map_row["residue_name"]).upper())
        if wt is None:
            continue
        pdb_chain = str(map_row["pdb_chain_id"])
        chain_ordinals[pdb_chain] = chain_ordinals.get(pdb_chain, 0) + 1
        chain_ordinal = chain_ordinals[pdb_chain]

        pdb_key = (pdb_chain, int(map_row["pdb_residue_id"]), str(map_row.get("pdb_insertion_code") or ""))
        auth_key = (str(map_row["auth_asym_id"]), int(map_row["auth_seq_id"]), str(map_row.get("insertion_code") or ""))
        matched_bucket = by_auth.get(pdb_key) or by_auth.get(auth_key)
        if matched_bucket is None:
            cand = by_res_idx.get((pdb_chain, chain_ordinal)) or by_res_idx.get((str(map_row["auth_asym_id"]), chain_ordinal))
            if cand is not None:
                sample_rows = [item for group in cand.values() for item in group]
                if sample_rows and all(item.get("auth_seq") is None for item in sample_rows):
                    matched_bucket = cand

        slots: list[dict[str, Any]] = []
        for mutation_aa in AA_ORDER:
            is_native = mutation_aa == wt
            if matched_bucket is None or mutation_aa not in matched_bucket:
                slots.append({
                    "wt": wt,
                    "mutation_aa": mutation_aa,
                    "score": None,
                    "class": None,
                    "scoreable": False,
                    "status": "missing_row",
                    "reason": "single-residue mutation entry absent from PyTorch Frustratometer output",
                    "native": is_native,
                })
                continue
            entries = matched_bucket[mutation_aa]
            if len(entries) > 1:
                slots.append({
                    "wt": wt,
                    "mutation_aa": mutation_aa,
                    "score": None,
                    "class": None,
                    "scoreable": False,
                    "status": "duplicate_row",
                    "reason": "duplicate single-residue mutation entries for residue/substitution",
                    "native": is_native,
                })
                continue
            entry = entries[0]
            observed_wt = str(entry.get("aa_native") or "").strip().upper()
            if observed_wt != wt:
                slots.append({
                    "wt": wt,
                    "mutation_aa": mutation_aa,
                    "score": None,
                    "class": None,
                    "scoreable": False,
                    "status": "mapping_failed",
                    "reason": f"native residue mismatch: expected {wt}, observed {observed_wt}",
                    "native": is_native,
                })
                continue
            if not entry.get("is_observed", True):
                slots.append({
                    "wt": wt,
                    "mutation_aa": mutation_aa,
                    "score": None,
                    "class": None,
                    "scoreable": False,
                    "status": "unscoreable_residue",
                    "reason": "rebuilt or unmapped residue is not directly observed",
                    "native": is_native,
                })
                continue
            raw_score = entry.get("frst_index")
            if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)) or not math.isfinite(float(raw_score)):
                slots.append({
                    "wt": wt,
                    "mutation_aa": mutation_aa,
                    "score": None,
                    "class": None,
                    "scoreable": False,
                    "status": "nonfinite_score",
                    "reason": "PyTorch Frustratometer FrstIndex is missing or non-finite",
                    "native": is_native,
                })
                continue
            score_val = float(raw_score)
            score_class = cm_singleresidue_score_class(score_val)
            slots.append({
                "wt": wt,
                "mutation_aa": mutation_aa,
                "score": score_val,
                "class": score_class,
                "scoreable": True,
                "status": "ok",
                "reason": None,
                "native": is_native,
            })
        residues.append({
            "entity_instance_id": map_row["entity_instance_id"],
            "auth_asym_id": map_row["auth_asym_id"],
            "auth_seq_id": map_row["auth_seq_id"],
            "insertion_code": map_row["insertion_code"],
            "sequence_index": map_row["sequence_index"],
            "wt": wt,
            "slots": slots,
        })

    if not residues:
        raise FrustratometerAdapterError("structure_map contains no scoreable mapped protein residues")

    landscape: dict[str, Any] = {
        "schema_name": "cm_frustration_landscape",
        "schema_version": 1,
        "target_id": resolved_target_id,
        "candidate_id": resolved_candidate_id,
        "raw_csv_sha256": raw_mutations_sha256,
        "checkpoint_id": checkpoint_id,
        "checkpoint_sha256": checkpoint_sha256,
        "tool_id": MODEL_ID,
        "tool_sha256": tool_sha256,
        "threshold_policy_id": CM_THRESHOLD_POLICY_ID,
        "threshold_policy_sha256": CM_THRESHOLD_POLICY_SHA256,
        "input_issues": input_issues,
        "residues": residues,
    }
    if container_hex is not None:
        landscape["container_sha256"] = container_hex
    try:
        validate_schema("cm_frustration_landscape_v1", landscape)
    except Exception as exc:
        raise FrustratometerAdapterError(f"constructed CM frustration landscape is invalid: {exc}") from exc
    return landscape


def prepare_cm_candidate(
    *,
    input_path: Path | str,
    candidate_dir: Path | str,
    target_id: str,
    parent_job_id: str,
    candidate_id: str,
    complex_snapshot: Mapping[str, Any],
    frustratometer_settings: Mapping[str, Any] | None = None,
    selected_model: int | None = None,
    selected_altloc: str = "A",
    source_relative_path: str | None = None,
) -> dict[str, Any]:
    """Normalize one CM candidate into canonical PDB, structure map, and bound snapshot."""

    source_path = Path(input_path)
    out_dir = Path(candidate_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    normalized_settings = normalize_cm_frustratometer_settings(frustratometer_settings)
    source_bytes = read_structure_bytes_nofollow(source_path)
    source_sha256 = hashlib.sha256(source_bytes).hexdigest()
    bound_snapshot = bind_cm_candidate_snapshot_bytes(
        complex_snapshot,
        candidate_id=candidate_id,
        source_bytes=source_bytes,
        source_suffix=source_path.suffix,
        source_relative_path=source_relative_path,
    )
    pdb_path = out_dir / "canonical_source.pdb"
    map_path = out_dir / "cm_structure_map_v1.json"
    snapshot_path = out_dir / "cm_candidate_complex_snapshot_v1.json"
    try:
        structure_map = normalize_cm_structure(
            input_path=source_path,
            output_pdb_path=pdb_path,
            map_path=map_path,
            target_id=target_id,
            candidate_id=candidate_id,
            complex_snapshot=bound_snapshot,
            selected_model=selected_model,
            selected_altloc=selected_altloc,
        )
        snapshot_bytes = canonical_json_bytes(bound_snapshot)
        snapshot_path.write_bytes(snapshot_bytes)
        return {
            "candidate_id": candidate_id,
            "target_id": target_id,
            "parent_job_id": parent_job_id,
            "source_sha256": source_sha256,
            "normalized_pdb_sha256": structure_map["normalized_pdb_sha256"],
            "structure_map_sha256": _sha256_file(map_path),
            "cm_complex_snapshot_sha256": canonical_sha256(bound_snapshot),
            "settings": normalized_settings,
            "settings_sha256": canonical_sha256(normalized_settings),
            "pdb_relative_path": f"{candidate_id}/canonical_source.pdb",
            "structure_map_relative_path": f"{candidate_id}/cm_structure_map_v1.json",
            "snapshot_relative_path": f"{candidate_id}/cm_candidate_complex_snapshot_v1.json",
        }
    except Exception:
        pdb_path.unlink(missing_ok=True)
        map_path.unlink(missing_ok=True)
        snapshot_path.unlink(missing_ok=True)
        raise


def load_frustratometer_candidate_output_roots(
    job_output_dir: Path | str | None,
    child_jobs: Sequence[Any] = (),
) -> dict[str, Path]:
    """Discover per-candidate PyTorch Frustratometer output directories for a CM Job."""

    roots: dict[str, Path] = {}
    from paths import resolve_runtime_data_path
    base = resolve_runtime_data_path(job_output_dir) if job_output_dir else None
    if base is not None and base.is_dir():
        receipt_path = base / "frustratometer_parent_receipt.json"
        if receipt_path.is_file() and not receipt_path.is_symlink():
            try:
                receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            except Exception:
                receipt = None
            if isinstance(receipt, Mapping):
                for entry in receipt.get("candidates") or []:
                    if not isinstance(entry, Mapping):
                        continue
                    cid = str(entry.get("candidate_id") or (entry.get("meta") or {}).get("candidate_id") or "").strip()
                    if not cid:
                        continue
                    candidate_out: Path | None = None
                    raw_out = entry.get("output_dir")
                    rel_out = entry.get("relative_output_dir")
                    if isinstance(raw_out, str) and raw_out.strip():
                        p = Path(raw_out.strip())
                        candidate_out = p / DIRECTORY if (p / DIRECTORY).is_dir() else p
                    elif isinstance(rel_out, str) and rel_out.strip():
                        candidate_out = base / rel_out.strip()
                    if candidate_out is not None and candidate_out.is_dir():
                        roots[cid] = candidate_out
        cand_parent = base / "frustratometer_candidates"
        if cand_parent.is_dir():
            for child_dir in sorted(cand_parent.iterdir()):
                if not child_dir.is_dir():
                    continue
                target = child_dir / DIRECTORY if (child_dir / DIRECTORY).is_dir() else child_dir
                if (target / "run_receipt.json").is_file() and child_dir.name not in roots:
                    roots[child_dir.name] = target

    for child in child_jobs:
        params = getattr(child, "params", None) or {}
        meta = params.get("source_metadata") if isinstance(params, Mapping) else None
        cid = str((meta or {}).get("candidate_id") or "").strip()
        out_raw = getattr(child, "output_dir", None)
        if not cid or not out_raw:
            continue
        p = resolve_runtime_data_path(str(out_raw))
        target = p / DIRECTORY if (p / DIRECTORY).is_dir() else p
        if (target / "run_receipt.json").is_file() and cid not in roots:
            roots[cid] = target

    return roots


__all__ = [
    "CM_THRESHOLD_POLICY",
    "CM_THRESHOLD_POLICY_ID",
    "CM_THRESHOLD_POLICY_SHA256",
    "FRUSTRATOMETER_IMAGE_ENV_KEYS",
    "FRUSTRATOMETER_SIF_NAME",
    "FrustratometerAdapterError",
    "FrustratometerRuntimeError",
    "PinnedContainer",
    "bind_cm_candidate_snapshot_bytes",
    "build_cm_frustratometer_source_inspection",
    "build_cm_landscape_from_frustratometer_output",
    "cm_analysis_runtime_registry_v1",
    "cm_singleresidue_score_class",
    "CM_FRUSTRATOMETER_REQUIREDNESS",
    "CM_FRUSTRATOMETER_SELECTION_MODES",
    "build_cm_frustratometer_summary",
    "default_cm_frustratometer_selection",
    "default_cm_frustratometer_settings",
    "normalize_cm_frustratometer_requiredness",
    "normalize_cm_frustratometer_selection",
    "select_cm_frustratometer_candidates",
    "derive_producer_authority",
    "load_frustratometer_candidate_output_roots",
    "normalize_cm_frustratometer_settings",
    "normalize_cm_structure",
    "open_regular_no_follow",
    "open_verified_container",
    "prepare_cm_candidate",
    "read_structure_bytes_nofollow",
    "sha256_fd",
]
