"""Normalize authorized conformational-mapping submissions before staging."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import json
import os
import re
import secrets
import stat
from typing import Annotated, Any, Callable, Literal, Mapping, Sequence
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema, field_validator, model_validator
from schemas import ExecutionPolicy
from services.conformational_mapping.request_builder import ConformationalMappingRequestError, validate_request_controls
from database import ConformationalMappingSource
from fastapi import HTTPException, Request
from services.conformational_mapping.import_stager import ImportStagingError, RegisteredArtifact, read_registered_artifact
from services.conformational_mapping.import_snapshot import MAX_IMPORT_MMCIF_BYTES
from services.workflow_request_types import (
    FrustratometerSelectionRequest,
    NativeWorkflowDependencyRequest,
    SubmitRequest,
)
from pathlib import Path
from services.conformational_mapping.contracts import FeaturePolicy, canonical_sha256, validate_feature_policy
from services.conformational_mapping.bioemu2_contract import (
    BIOEMU2_BACKEND,
    BIOEMU2_CHECKPOINT_SHA256,
    BIOEMU2_CONFIG_SHA256,
    BIOEMU2_MODEL_ID,
    BIOEMU2_UPSTREAM_COMMIT,
    BIOEMU2_UPSTREAM_TAG,
    BioEmu2ContractError,
    is_bioemu2_propagation_settings,
    normalize_cm_bioemu2_settings,
)
from services.conformational_mapping import frustratometer_adapter
from services.conformational_mapping.frustratometer_adapter import (
    FrustratometerAdapterError,
    FrustratometerRuntimeError,
    default_cm_frustratometer_settings,
    normalize_cm_frustratometer_settings,
)
from dataclasses import dataclass, field
from datetime import datetime
from paths import get_container_dir, get_data_root, get_weights_root
from scripts.attest_opendde_runtime import PINNED_CHECKPOINTS as _OPENDDE_PINNED_CHECKPOINTS
from scripts.lib.runtime_image_lifecycle import load_state, object_path
from scripts.lib.shared_runtime_images import verify_image, verify_image_cached

PINNED_OPENDDE_V2_SHA256 = _OPENDDE_PINNED_CHECKPOINTS["opendde_v2"]["sha256"]


_PERSONAL_WORKFLOW_PRINCIPAL = "local-personal-workflow"


_APPLICATION_PROXY_HEADER = "X-BMS-CM-Proxy-Secret"


_CONFORNETS_CHAIN_ID = "A"


_CONFORNETS_TEST_CASE_ID = "bms-canonical-monomer"


_CONFORNETS_BENCHMARK_NAME = "biomodstack"


def _authorization_enabled() -> bool:
    """Return whether the retained CM principal boundary is active."""
    return os.getenv("BMS_CM_AUTHORIZATION_ENABLED", "0").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _confornets_submission_policy() -> dict[str, str]:
    return {
        "chain_id": _CONFORNETS_CHAIN_ID,
        "test_case_id": _CONFORNETS_TEST_CASE_ID,
        "benchmark_name": _CONFORNETS_BENCHMARK_NAME,
    }


def _bind_confornets_submission_policy(settings: Mapping[str, Any]) -> dict[str, Any]:
    forbidden = {
        "sequence", "chain_id", "test_case_id", "benchmark_name", "checkpoint", "config",
        "references", "transfer_source", "backend_identity",
    }.intersection(settings)
    if forbidden:
        raise HTTPException(status_code=422, detail="server-owned ConforNets fields may not be supplied")
    return {**dict(settings), **_confornets_submission_policy()}


def _bind_runtime_policy(backend: str, policy: Mapping[str, Any]) -> dict[str, Any]:
    values = dict(policy)
    if backend not in {"protenix_v2_ensemble", "opendde_v2_ensemble"} and values != {"use_default_params": True}:
        raise HTTPException(
            status_code=422,
            detail="runtime cycle/step overrides are supported only by Protenix or OpenDDE",
        )
    return values


def _canonical_analysis_policy() -> dict[str, Any]:
    return {
        "sign_zero_epsilon": 0.000001,
        "clash_detector_id": "bms_clash",
        "clash_detector_version": "1",
        "outer_support_minimum": 0.8,
        "inner_support_minimum": 0.6,
        "sign_consistency_minimum": 0.8,
        "clash_free_minimum": 0.9,
        "rank_stability_minimum": 0.6,
        "minimum_common_ranked_universe_size": 3,
    }


def _bind_analysis_policy(policy: Mapping[str, Any]) -> dict[str, Any]:
    canonical = _canonical_analysis_policy()
    try:
        supplied = json.dumps(dict(policy), sort_keys=True, separators=(",", ":"))
        expected = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="analysis policy is invalid") from exc
    if supplied != expected:
        raise HTTPException(status_code=422, detail="server-owned analysis policy may not be overridden")
    return canonical


class RcsbSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accession: str | None = Field(default=None, min_length=4, max_length=4)
    model_id: str | None = Field(default=None, min_length=1, max_length=64)
    sample_id: str | None = Field(default=None, min_length=1, max_length=128)
    chain_ids: list[str] = Field(default_factory=list, max_length=128)
    entity_ids: list[str] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def _validate_identity_lists(self) -> "RcsbSelection":
        if len(set(self.chain_ids)) != len(self.chain_ids):
            raise ValueError("RCSB chain selection must not contain duplicates")
        if len(set(self.entity_ids)) != len(self.entity_ids):
            raise ValueError("RCSB entity selection must not contain duplicates")
        if self.accession is not None:
            normalized = self.accession.strip().upper()
            if not re.fullmatch(r"[A-Z0-9]{4}", normalized):
                raise ValueError("RCSB accession must be exactly four letters or digits")
            self.accession = normalized
        return self


_SOURCE_MAX_BYTES = {
    "complex_snapshot": 64 * 1024 * 1024,
    "protein_sequence": 16 * 1024 * 1024,
    "confornets_config": 16 * 1024 * 1024,
    "structure_upload": MAX_IMPORT_MMCIF_BYTES,
    "structure_artifact": MAX_IMPORT_MMCIF_BYTES,
    "confornets_checkpoint": 2 * 1024 * 1024 * 1024,
    "confornets_state": 2 * 1024 * 1024 * 1024,
}


def _source_authority_path(source_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", source_id):
        raise ValueError("source authority ID is invalid")
    return get_data_root() / "conformational_mapping" / "source_authority" / f"{source_id}.json"


def _validate_source_authority_payload(
    source: ConformationalMappingSource,
    *,
    authority_kind: str,
    payload: Mapping[str, Any],
) -> None:
    """Validate the small server-owned receipt envelope before it is published."""

    if not authority_kind or len(authority_kind) > 96:
        raise ValueError("source authority kind is invalid")
    expected_source_kind = {
        "rcsb_download": "structure_upload",
        "complex_snapshot_normalization": "complex_snapshot",
        "completed_run_artifact": "structure_artifact",
        "bms_structure_source": "structure_artifact",
    }.get(authority_kind)
    if expected_source_kind is None:
        raise ValueError("source authority kind is not governed")
    if source.source_kind != expected_source_kind:
        raise ValueError("source authority kind does not match the registered source kind")
    if authority_kind == "rcsb_download":
        if payload.get("provider") != "RCSB":
            raise ValueError("RCSB receipt provider is invalid")
        accession = str(payload.get("accession") or "").upper()
        if not re.fullmatch(r"[A-Z0-9]{4}", accession):
            raise ValueError("RCSB receipt accession is invalid")
        selection = payload.get("selection")
        selected = RcsbSelection.model_validate(selection)
        if selected.accession != accession:
            raise ValueError("RCSB receipt selection accession does not match its source")
        if (
            selected.model_id is None
            or selected.sample_id != "asymmetric-unit"
            or len(selected.chain_ids) != 1
            or len(selected.entity_ids) != 1
        ):
            raise ValueError("RCSB receipt selection is not fully resolved")
        source_sha256 = str(payload.get("source_sha256") or "")
        download_sha256 = str(payload.get("download_sha256") or "")
        if source_sha256 != source.content_sha256:
            raise ValueError("RCSB receipt source digest disagrees with registered bytes")
        if not re.fullmatch(r"[0-9a-f]{64}", download_sha256):
            raise ValueError("RCSB receipt download digest is invalid")
        if payload.get("materialization") != "selected_asymmetric_unit_context_v1":
            raise ValueError("RCSB receipt materialization identity is invalid")
    elif authority_kind == "complex_snapshot_normalization":
        chain_ids = payload.get("chain_ids")
        if not isinstance(chain_ids, list) or any(
            not isinstance(value, str) or not value for value in chain_ids
        ) or len(set(chain_ids)) != len(chain_ids):
            raise ValueError("complex snapshot receipt chain identity is invalid")
    elif authority_kind == "completed_run_artifact":
        required = {"request_id", "job_id", "artifact_id", "content_sha256"}
        if required.difference(payload) or any(
            not isinstance(payload.get(key), str) or not payload[key]
            for key in required
        ):
            raise ValueError("completed-run artifact receipt identity is incomplete")
        if payload["content_sha256"] != source.content_sha256:
            raise ValueError("completed-run artifact receipt hash disagrees with source")
    elif authority_kind == "bms_structure_source":
        required = {"source_job_id", "lineage_root_job_id", "content_sha256", "selection_source_type"}
        if required.difference(payload) or any(
            not isinstance(payload.get(key), str) or not payload[key]
            for key in required
        ):
            raise ValueError("BMS structure source receipt identity is incomplete")
        if payload["selection_source_type"] != "structure":
            raise ValueError("BMS structure source receipt selection_source_type must be structure")
        if payload["content_sha256"] != source.content_sha256:
            raise ValueError("BMS structure source receipt hash disagrees with source")
        model_num = payload.get("model_number")
        if model_num is not None and (isinstance(model_num, bool) or not isinstance(model_num, int) or model_num < 1):
            raise ValueError("BMS structure source receipt model_number is invalid")


def _read_source_authority(source: ConformationalMappingSource) -> dict[str, Any] | None:
    try:
        path = _source_authority_path(source.source_id)
        file_stat = path.lstat()
        if (
            path.is_symlink()
            or not stat.S_ISREG(file_stat.st_mode)
            or file_stat.st_size > 64 * 1024
            or file_stat.st_uid != os.geteuid()
            or file_stat.st_mode & 0o077
        ):
            return None
        receipt = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(receipt, dict) or set(receipt) != {
            "schema_name", "schema_version", "source_id", "source_kind", "content_sha256",
            "authority_kind", "payload", "receipt_sha256",
        }:
            return None
        unsigned = {key: value for key, value in receipt.items() if key != "receipt_sha256"}
        if (
            receipt["schema_name"] != "cm_source_authority_receipt"
            or receipt["schema_version"] != 1
            or receipt["source_id"] != source.source_id
            or receipt["source_kind"] != source.source_kind
            or receipt["content_sha256"] != source.content_sha256
            or not isinstance(receipt["payload"], dict)
            or receipt["receipt_sha256"] != canonical_sha256(unsigned)
        ):
            return None
        _validate_source_authority_payload(
            source,
            authority_kind=str(receipt["authority_kind"]),
            payload=receipt["payload"],
        )
        return receipt
    except (FileNotFoundError, OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _snapshot_chain_ids(snapshots: Sequence[Mapping[str, Any]]) -> list[str]:
    values: list[str] = []
    for snapshot in snapshots:
        mappings = snapshot.get("instance_mappings")
        if not isinstance(mappings, list):
            continue
        for mapping in mappings:
            if not isinstance(mapping, Mapping):
                continue
            chain_id = str(
                mapping.get("output_auth_asym_id") or mapping.get("output_label_asym_id") or ""
            ).strip()
            if chain_id and chain_id not in values:
                values.append(chain_id)
    return values


def _source_rcsb_selection(source: ConformationalMappingSource) -> RcsbSelection | None:
    receipt = _read_source_authority(source)
    if not isinstance(receipt, Mapping) or receipt.get("authority_kind") != "rcsb_download":
        return None
    payload = receipt.get("payload")
    if not isinstance(payload, Mapping):
        return None
    selection = payload.get("selection")
    if selection is None:
        return RcsbSelection(accession=str(payload.get("accession") or "").upper())
    try:
        parsed = RcsbSelection.model_validate(selection)
    except (TypeError, ValueError):
        return None
    accession = str(payload.get("accession") or "").upper()
    if parsed.accession is None:
        parsed.accession = accession
    return parsed


def _run_record_selected_input(
    source: ConformationalMappingSource,
    *,
    model_id: str | None,
    sample_id: str | None,
    chain_ids: list[str],
    entity_ids: list[str] | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "source_id": source.source_id,
        "source_kind": source.source_kind,
        "source_label": source.source_id,
        "source_sha256": source.content_sha256,
    }
    receipt = _read_source_authority(source)
    receipt_payload = receipt.get("payload") if isinstance(receipt, Mapping) else None
    if (
        isinstance(receipt, Mapping)
        and isinstance(receipt_payload, Mapping)
        and receipt.get("authority_kind") == "rcsb_download"
        and receipt_payload.get("provider") == "RCSB"
        and isinstance(receipt_payload.get("accession"), str)
        and re.fullmatch(r"[A-Z0-9]{4}", str(receipt_payload["accession"]))
    ):
        record["provider"] = "RCSB"
        record["accession"] = str(receipt_payload["accession"])
        selection = _source_rcsb_selection(source)
        if selection is not None:
            model_id = model_id or selection.model_id
            sample_id = sample_id or selection.sample_id
            chain_ids = chain_ids or list(selection.chain_ids)
            entity_ids = entity_ids or list(selection.entity_ids)
    if (
        isinstance(receipt, Mapping)
        and isinstance(receipt_payload, Mapping)
        and receipt.get("authority_kind") == "bms_structure_source"
    ):
        metadata = source.metadata_json if isinstance(source.metadata_json, Mapping) else {}
        label = metadata.get("label") or metadata.get("name")
        if isinstance(label, str) and label.strip():
            record["source_label"] = label.strip()[:255]
        if model_id is None and receipt_payload.get("model_number") is not None:
            model_id = str(receipt_payload["model_number"])
    if model_id:
        record["model_id"] = model_id
    if sample_id:
        record["sample_id"] = sample_id
    if chain_ids:
        record["chain_ids"] = chain_ids
    if entity_ids:
        record["entity_ids"] = entity_ids
    return record


def extract_cm_submission_lineage(
    sources: Sequence[ConformationalMappingSource | None],
) -> dict[str, Any]:
    """Derive durable Job lineage columns and provenance from BMS-registered CM sources."""
    seen_source_ids: set[str] = set()
    resolved_entries: list[dict[str, Any]] = []
    for source in sources:
        if source is None or source.source_id in seen_source_ids:
            continue
        seen_source_ids.add(source.source_id)
        receipt = _read_source_authority(source)
        if not isinstance(receipt, Mapping):
            continue
        kind = receipt.get("authority_kind")
        payload = receipt.get("payload")
        if not isinstance(payload, Mapping):
            continue
        metadata = source.metadata_json if isinstance(source.metadata_json, Mapping) else {}
        if kind == "bms_structure_source":
            source_job_id = str(payload.get("source_job_id") or "").strip()
            lineage_root = str(payload.get("lineage_root_job_id") or source_job_id).strip()
            if not source_job_id:
                continue
            resolved_entries.append({
                "source_id": source.source_id,
                "source_job_id": source_job_id,
                "lineage_root_job_id": lineage_root or source_job_id,
                "source_artifact_id": payload.get("source_artifact_id"),
                "source_design_id": payload.get("source_design_id"),
                "model_number": payload.get("model_number"),
                "target_state": payload.get("target_state"),
                "original_sha256": payload.get("original_sha256"),
                "content_sha256": source.content_sha256,
                "selection_source_type": "structure",
                "source_stage_family": payload.get("source_stage_family") or metadata.get("source_stage_family"),
                "source_stage_mode": payload.get("source_stage_mode") or metadata.get("source_stage_mode"),
                "candidate_ref": metadata.get("candidate_ref"),
                "label": metadata.get("label") or metadata.get("name"),
            })
        elif kind == "completed_run_artifact":
            source_job_id = str(payload.get("job_id") or "").strip()
            if not source_job_id:
                continue
            resolved_entries.append({
                "source_id": source.source_id,
                "source_job_id": source_job_id,
                "lineage_root_job_id": str(metadata.get("lineage_root_job_id") or source_job_id),
                "source_artifact_id": payload.get("artifact_id"),
                "source_design_id": None,
                "model_number": None,
                "target_state": None,
                "original_sha256": source.content_sha256,
                "content_sha256": source.content_sha256,
                "selection_source_type": "structure",
                "source_stage_family": "conformational_mapping",
                "source_stage_mode": metadata.get("producer_backend"),
                "candidate_ref": None,
                "label": metadata.get("name"),
            })
    if not resolved_entries:
        return {}
    primary = resolved_entries[0]
    source_structure: dict[str, Any] = {
        "job_id": primary["source_job_id"],
    }
    if primary.get("candidate_ref") is not None:
        source_structure["candidate"] = copy.deepcopy(primary["candidate_ref"])
    if primary.get("source_design_id"):
        source_structure["design_id"] = primary["source_design_id"]
    if primary.get("source_artifact_id"):
        doc: dict[str, Any] = {"artifact_id": primary["source_artifact_id"]}
        if primary.get("target_state") is not None:
            doc["target_state"] = primary["target_state"]
        source_structure["document"] = doc
    if primary.get("model_number") is not None:
        source_structure["model_number"] = primary["model_number"]
    if primary.get("label"):
        source_structure["label"] = primary["label"]
    return {
        "lineage_root_job_id": primary["lineage_root_job_id"],
        "selection_source_job_id": primary["source_job_id"],
        "source_stage_job_id": primary["source_job_id"],
        "selection_source_type": "structure",
        "source_stage_family": primary.get("source_stage_family"),
        "source_stage_mode": primary.get("source_stage_mode"),
        "source_selection_count": len(resolved_entries),
        "source_structure": source_structure,
        "source_structure_identity": {
            "source_id": primary["source_id"],
            "owner_job_id": primary["source_job_id"],
            "lineage_root_job_id": primary["lineage_root_job_id"],
            "artifact_id": primary.get("source_artifact_id"),
            "design_id": primary.get("source_design_id"),
            "model_number": primary.get("model_number"),
            "original_sha256": primary.get("original_sha256"),
            "consumed_sha256": primary.get("content_sha256"),
            "selection_source_type": "structure",
        },
    }


def _sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


from collections import OrderedDict as _OrderedDict
import threading as _threading

_VERIFIED_ASSET_DIGEST_LOCK = _threading.Lock()
_VERIFIED_ASSET_DIGEST_CACHE: _OrderedDict[tuple[Any, ...], str] = _OrderedDict()
_VERIFIED_ASSET_DIGEST_MAX = 512


def clear_verified_asset_digest_cache() -> None:
    """Clear the process-level verified CM asset digest cache."""
    global _confornets_discovery_digest
    with _VERIFIED_ASSET_DIGEST_LOCK:
        _VERIFIED_ASSET_DIGEST_CACHE.clear()
        _confornets_discovery_digest = None


def _cached_regular_file_identity(path: Path) -> tuple[str, int]:
    """Verify and cache regular asset digests keyed by realpath+dev+ino+mode+size+mtime+ctime."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or (before.st_mode & 0o7000):
            raise OSError(f"not a regular asset file: {path}")
        real_path = os.path.realpath(path)
        stamp = (
            str(path),
            real_path,
            before.st_dev,
            before.st_ino,
            before.st_mode,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        )
        with _VERIFIED_ASSET_DIGEST_LOCK:
            cached = _VERIFIED_ASSET_DIGEST_CACHE.get(stamp)
            if cached is not None:
                _VERIFIED_ASSET_DIGEST_CACHE.move_to_end(stamp)
                return cached, before.st_size
        digest = hashlib.sha256()
        size = 0
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
        hexdigest = digest.hexdigest()
        after = os.fstat(fd)
        if (
            size == before.st_size
            and (after.st_dev, after.st_ino, after.st_mode, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
            == (before.st_dev, before.st_ino, before.st_mode, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        ):
            with _VERIFIED_ASSET_DIGEST_LOCK:
                _VERIFIED_ASSET_DIGEST_CACHE[stamp] = hexdigest
                _VERIFIED_ASSET_DIGEST_CACHE.move_to_end(stamp)
                while len(_VERIFIED_ASSET_DIGEST_CACHE) > _VERIFIED_ASSET_DIGEST_MAX:
                    _VERIFIED_ASSET_DIGEST_CACHE.popitem(last=False)
        return hexdigest, size
    finally:
        os.close(fd)


def _hash_regular_file_with_size(path: Path) -> tuple[str, int]:
    return _cached_regular_file_identity(path)


def _registered_image_digest(selector: str) -> str:
    """Select approved release bytes, never promote an arbitrary path hash.

    The existing shared-store release manifests (including their legacy env
    projection) are the only installation authority. Explicit selectors may pin
    a retained release; defaults select the current lane. This is read-only:
    discovery neither publishes images nor upgrades historical references.
    """
    root = Path(os.environ.get("BMS_RUNTIME_IMAGE_STORE", "").strip()
                or get_container_dir() / ".image-store")
    configured = os.environ.get(selector, "").strip()
    try:
        if not root.is_absolute():
            raise ValueError("runtime image store must be absolute")
        state = load_state(root)
        if configured:
            candidates = [release["images"][selector]
                          for release in state["releases"].values()
                          if selector in release["images"]
                          and release["images"][selector]["path"] == configured]
            if not candidates:
                raise ValueError("configured image is not a retained managed reference")
            image = candidates[0]
        else:
            lane = os.environ.get("BMS_RUNTIME_IMAGE_LANE", "production")
            image = state["releases"][state["current"][lane]]["images"][selector]
        path = object_path(root, image["sha256"])
        if str(path) != image["path"]:
            raise ValueError("managed image path differs from shared store")
        return verify_image_cached(path, image["sha256"])["sha256"]
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=503, detail=f"registered runtime image is unavailable: {selector}") from exc


def _server_confornets_identity() -> dict[str, str]:
    digest = _registered_image_digest("BMS_CM_CONFORNETS_CONTAINER_PATH")
    return {
        "backend_version": "canonical-4df561a",
        "backend_commit": "4df561a1fbd0fd2b9c7a230fa62957a837d9f72d",
        "runtime_identity": "confornets-canonical-write-ledger-v1",
        "container_digest": f"sha256:{digest}",
        "model_id": "confornets-canonical-v1",
        "feature_identity_sha256": canonical_sha256({"coordinate_emission": "write_time_v1"}),
        "repo_path": "/opt/confornets",
    }


_confornets_discovery_digest: tuple[tuple[str, int, int, int, int, int], str] | None = None


def _confornets_checkpoint_observation(
    checkpoint: Path,
) -> tuple[str, int, int, int, int, int] | None:
    try:
        observed = checkpoint.lstat()
        fields = (observed.st_dev, observed.st_ino, observed.st_size,
                  observed.st_mtime_ns, observed.st_ctime_ns)
        if not stat.S_ISREG(observed.st_mode) or any(type(value) is not int for value in fields):
            return None
        return (str(checkpoint), *fields)
    except (OSError, AttributeError, TypeError, ValueError):
        return None


def _confornets_discovery_checksum(checkpoint: Path) -> tuple[str, int]:
    return _cached_regular_file_identity(checkpoint)


async def _read_managed_confornets_checkpoint(
    session: AsyncSession,
    *,
    reuse_discovery_checksum: bool = False,
) -> ConformationalMappingSource | None:
    """Expose one server-owned checkpoint identity without accepting a host path."""
    global _confornets_discovery_digest
    checkpoint = get_weights_root() / "openfold3" / "of3-p2-155k.pt"
    checkpoint = checkpoint.resolve(strict=False)
    if not checkpoint.is_file() or not checkpoint.is_relative_to(get_weights_root().resolve()):
        if reuse_discovery_checksum:
            _confornets_discovery_digest = None
        return None
    if reuse_discovery_checksum:
        digest, size = await asyncio.to_thread(_confornets_discovery_checksum, checkpoint)
    else:
        digest, size = await asyncio.to_thread(_hash_regular_file_with_size, checkpoint)
    source_id = f"cm_src_server_confornets_checkpoint_{digest[:32]}"
    existing = await session.get(ConformationalMappingSource, source_id)
    if existing is not None:
        if (
            existing.principal_id != _PERSONAL_WORKFLOW_PRINCIPAL
            or existing.source_kind != "confornets_checkpoint"
            or existing.content_sha256 != digest
            or existing.size_bytes != size
            or existing.storage_root != str(get_weights_root())
            or existing.relative_path != "openfold3/of3-p2-155k.pt"
            or existing.metadata_json.get("managed") is not True
            or existing.metadata_json.get("asset_id") != "confornets.of3p2.checkpoint"
            or not existing.immutable
        ):
            raise HTTPException(status_code=503, detail="managed ConforNets checkpoint identity conflicts")
        return existing
    managed = ConformationalMappingSource(
        source_id=source_id,
        principal_id=_PERSONAL_WORKFLOW_PRINCIPAL,
        source_kind="confornets_checkpoint",
        storage_root=str(get_weights_root()),
        relative_path="openfold3/of3-p2-155k.pt",
        content_sha256=digest,
        size_bytes=size,
        metadata_json={
            "managed": True,
            "asset_id": "confornets.of3p2.checkpoint",
            "model_id": "of3-p2-155k",
            "provenance": "server-owned immutable runtime asset",
        },
        immutable=True,
        created_at=datetime.utcnow(),
    )
    return managed


async def _managed_checkpoint_for_submission(
    session: AsyncSession,
    requested_source_id: str | None,
) -> ConformationalMappingSource:
    managed = await _read_managed_confornets_checkpoint(session)
    if managed is None:
        raise HTTPException(status_code=503, detail="installed managed checkpoint is unavailable")
    if requested_source_id != managed.source_id:
        raise HTTPException(
            status_code=422,
            detail="ConforNets requires the installed managed checkpoint",
        )
    return managed


def _principal(request: Request) -> str:
    """Resolve an authenticated caller or the configured trusted application proxy."""
    if not _authorization_enabled():
        return _PERSONAL_WORKFLOW_PRINCIPAL
    principal = getattr(request.state, "authenticated_principal", None)
    if principal is None:
        configured = os.getenv("BMS_CM_TRUSTED_PROXY_SECRET", "")
        supplied = request.headers.get(_APPLICATION_PROXY_HEADER, "")
        if configured and supplied and secrets.compare_digest(configured, supplied):
            return "local-application-operator"
        raise HTTPException(
            status_code=401,
            detail="authenticated conformational-mapping principal required",
        )
    if isinstance(principal, Mapping):
        actor = principal.get("id") or principal.get("subject")
        roles = principal.get("roles") or []
    else:
        actor = getattr(principal, "id", None) or getattr(principal, "subject", None)
        roles = getattr(principal, "roles", [])
    normalized_roles = {str(role).strip().lower() for role in roles}
    if not actor or not normalized_roles.intersection({"scientist", "operator", "admin"}):
        raise HTTPException(
            status_code=403,
            detail="conformational-mapping scientist/operator role required",
        )
    return str(actor)


def _mutation_principal(request: Request) -> str:
    return _principal(request)


async def _source(
    session: AsyncSession,
    source_id: str | None,
    principal_id: str,
    allowed_kinds: set[str],
) -> ConformationalMappingSource:
    if not source_id:
        raise HTTPException(status_code=422, detail="registered source ID is required")
    source = await session.get(ConformationalMappingSource, source_id)
    if (
        source is None
        or source.principal_id != principal_id
        or source.source_kind not in allowed_kinds
        or not source.immutable
    ):
        raise HTTPException(status_code=403, detail="registered source is unavailable")
    return source


def _registered(source: ConformationalMappingSource) -> RegisteredArtifact:
    return RegisteredArtifact(
        artifact_id=source.source_id, principal_id=source.principal_id,
        storage_root=Path(source.storage_root), relative_path=source.relative_path,
        content_sha256=source.content_sha256, size_bytes=source.size_bytes,
    )


def _external_import_target_ids(
    sources: list[ConformationalMappingSource],
    *,
    registered_snapshot_id: str | None,
) -> list[str]:
    if registered_snapshot_id:
        raise HTTPException(
            status_code=422,
            detail="external-import snapshots are derived automatically from staged mmCIF bytes",
        )
    if len(sources) != 1:
        raise HTTPException(status_code=422, detail="external import currently requires exactly one mmCIF structure")
    target_ids: list[str] = []
    for source in sources:
        if Path(source.relative_path).suffix.lower() not in {".cif", ".mmcif"}:
            raise HTTPException(status_code=422, detail="external import accepts mmCIF structures only")
        target_id = str((source.metadata_json or {}).get("target_id") or source.source_id).strip()
        if not target_id:
            raise HTTPException(status_code=422, detail="external import target identity is empty")
        target_ids.append(target_id)
    if len(set(target_ids)) != len(target_ids):
        raise HTTPException(status_code=422, detail="external import target identities must be unique")
    return target_ids


def _read_registered_json_artifact(artifact: RegisteredArtifact) -> Any:
    try:
        payload = read_registered_artifact(
            artifact, principal_id=artifact.principal_id,
            maximum_bytes=_SOURCE_MAX_BYTES["complex_snapshot"],
        )
    except ImportStagingError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    try:
        return json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail="registered source is not valid JSON") from exc


def _read_registered_json(source: ConformationalMappingSource) -> Any:
    return _read_registered_json_artifact(_registered(source))


def build_bioemu2_x0_source_entry(
    source: ConformationalMappingSource,
    *,
    x0_index: int,
    staged_path: str,
) -> dict[str, Any]:
    """Build one server-bound BioEmu2 propagation x0_sources entry from an authorized source."""
    metadata = source.metadata_json if isinstance(source.metadata_json, Mapping) else {}
    raw_candidate_id = metadata.get("candidate_id")
    x0_candidate_id = (
        raw_candidate_id.strip()
        if isinstance(raw_candidate_id, str) and raw_candidate_id.strip()
        else None
    )
    x0_source_request_id: str | None = None
    authority = _read_source_authority(source)
    if (
        isinstance(authority, Mapping)
        and authority.get("authority_kind") == "completed_run_artifact"
    ):
        auth_payload = authority.get("payload")
        if isinstance(auth_payload, Mapping):
            raw_req_id = auth_payload.get("request_id")
            if isinstance(raw_req_id, str) and raw_req_id.strip():
                x0_source_request_id = raw_req_id.strip()
            if x0_candidate_id is None:
                auth_cid = auth_payload.get("candidate_id")
                if isinstance(auth_cid, str) and auth_cid.strip():
                    x0_candidate_id = auth_cid.strip()
    raw_label = metadata.get("name")
    label = (
        raw_label.strip()
        if isinstance(raw_label, str) and raw_label.strip()
        else source.source_id
    )
    return {
        "x0_index": x0_index,
        "source_id": source.source_id,
        "staged_path": staged_path,
        "content_sha256": source.content_sha256,
        "x0_candidate_id": x0_candidate_id,
        "x0_source_request_id": x0_source_request_id,
        "label": label,
    }


@dataclass
class _NormalizedCmSubmission:
    params: dict[str, Any]
    request_fields: dict[str, Any]
    import_sources: list[ConformationalMappingSource]
    confor_sources: list[ConformationalMappingSource]
    snapshot_source: ConformationalMappingSource | None
    sequence_source: ConformationalMappingSource | None
    snapshots: list[Any]
    checkpoint_source: ConformationalMappingSource | None
    references: list[ConformationalMappingSource]
    config_source: ConformationalMappingSource | None
    transfer_source: ConformationalMappingSource | None
    x0_sources: list[ConformationalMappingSource] = field(default_factory=list)


async def _normalize_cm_submission(
    body: SubmitRequest, principal_id: str, session: AsyncSession,
) -> _NormalizedCmSubmission:
    """Shared read-only controls/source ACL binding before submission writes."""
    checkpoint_source = config_source = transfer_source = None
    references: list[ConformationalMappingSource] = []
    params: dict[str, Any] = {
        "backend": body.backend,
        "ordered_seeds": body.ordered_seeds,
        "samples_per_seed": body.samples_per_seed,
        "feature_policy": body.feature_policy,
        "runtime_policy": _bind_runtime_policy(body.backend, body.runtime_policy),
        "analysis_policy": _bind_analysis_policy(body.analysis_policy),
    }
    params['frustratometer_requiredness'] = body.frustratometer_requiredness
    if body.frustratometer_selection is not None:
        params['frustratometer_selection'] = body.frustratometer_selection.model_dump(mode='json')
    if body.frustratometer_requiredness == 'disabled':
        if body.state_landscape_comparison is not None:
            raise HTTPException(
                status_code=422,
                detail='state_landscape_comparison requires PyTorch Frustratometer',
            )
        if body.frustratometer_settings is not None:
            params['frustratometer_settings'] = normalize_cm_frustratometer_settings(
                body.frustratometer_settings
            )
    elif 'frustratometer_settings' in getattr(body, 'model_fields_set', set()):
        params['frustratometer_settings'] = normalize_cm_frustratometer_settings(
            body.frustratometer_settings
        )
    if body.state_landscape_comparison is not None:
        params['state_landscape_comparison'] = body.state_landscape_comparison
    import_sources: list[ConformationalMappingSource] = []
    confor_sources: list[ConformationalMappingSource] = []
    x0_sources: list[ConformationalMappingSource] = []
    snapshot_source: ConformationalMappingSource | None = None
    sequence_source: ConformationalMappingSource | None = None
    snapshots: list[Any] = []
    settings: dict[str, Any] = {}
    if body.backend in {"protenix_v2_ensemble", "opendde_v2_ensemble", BIOEMU2_BACKEND}:
        if (
            body.registered_artifact_ids or body.registered_sequence_id or body.confornets
            or body.registered_reference_ids or body.registered_checkpoint_id
            or body.registered_config_id or body.registered_transfer_id
            or (body.backend != "opendde_v2_ensemble" and body.opendde is not None)
            or (body.backend != BIOEMU2_BACKEND and (body.bioemu2 is not None or bool(body.registered_x0_artifact_ids)))
        ):
            raise HTTPException(status_code=422, detail="inactive backend fields are forbidden")
        snapshot_source = await _source(
            session, body.registered_snapshot_id, principal_id,
            {"complex_snapshot"},
        )
        snapshots = await asyncio.to_thread(_read_registered_json_artifact, _registered(snapshot_source))
        if isinstance(snapshots, dict):
            snapshots = [snapshots]
        if not isinstance(snapshots, list) or not snapshots:
            raise HTTPException(status_code=422, detail="registered snapshot bundle is empty")
        if (
            [snapshot.get("target_order") for snapshot in snapshots] != list(range(len(snapshots)))
            or len({snapshot.get("target_id") for snapshot in snapshots}) != len(snapshots)
        ):
            raise HTTPException(status_code=422, detail="registered snapshot order or target identity is invalid")
        params["targets"] = [
            {"target_id": snapshot["target_id"], "target_order": index}
            for index, snapshot in enumerate(snapshots)
        ]
        if body.backend == "protenix_v2_ensemble":
            params["protenix_snapshot_id"] = snapshot_source.source_id
        elif body.backend == "opendde_v2_ensemble":
            params["opendde_snapshot_id"] = snapshot_source.source_id
            if body.opendde is not None:
                params["opendde"] = body.opendde
        else:
            raw_prop = body.bioemu2.get("propagation") if isinstance(body.bioemu2, Mapping) else None
            if isinstance(raw_prop, Mapping) and "x0_sources" in raw_prop:
                raw_x0 = raw_prop.get("x0_sources")
                if raw_x0 is not None and raw_x0 != []:
                    raise HTTPException(
                        status_code=422,
                        detail="bioemu2.propagation.x0_sources is server-owned; supply registered_x0_artifact_ids instead",
                    )
            try:
                bioemu2_settings = normalize_cm_bioemu2_settings(body.bioemu2, require_x0_sources=False)
            except BioEmu2ContractError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            if is_bioemu2_propagation_settings(bioemu2_settings):
                if len(snapshots) != 1:
                    raise HTTPException(
                        status_code=422,
                        detail="bioemu2 propagation currently requires exactly one target complex",
                    )
                if not body.registered_x0_artifact_ids:
                    raise HTTPException(
                        status_code=422,
                        detail="registered_x0_artifact_ids is required for BioEmu2 propagation",
                    )
                if len(set(body.registered_x0_artifact_ids)) != len(body.registered_x0_artifact_ids):
                    raise HTTPException(
                        status_code=422,
                        detail="registered_x0_artifact_ids must not contain duplicates",
                    )
                x0_entries: list[dict[str, Any]] = []
                for idx, sid in enumerate(body.registered_x0_artifact_ids):
                    x0_src = await _source(
                        session, sid, principal_id, {"structure_upload", "structure_artifact"}
                    )
                    suffix = Path(x0_src.relative_path).suffix.lower()
                    if suffix not in {".cif", ".mmcif"}:
                        raise HTTPException(
                            status_code=422,
                            detail="BioEmu2 propagation x0 sources must be mmCIF (.cif or .mmcif)",
                        )
                    x0_sources.append(x0_src)
                    x0_entries.append(
                        build_bioemu2_x0_source_entry(
                            x0_src,
                            x0_index=idx,
                            staged_path=f"registered/{x0_src.source_id}{suffix}",
                        )
                    )
                bioemu2_settings["propagation"]["x0_sources"] = x0_entries
                try:
                    bioemu2_settings = normalize_cm_bioemu2_settings(bioemu2_settings, require_x0_sources=True)
                except BioEmu2ContractError as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from exc
            elif body.registered_x0_artifact_ids:
                raise HTTPException(
                    status_code=422,
                    detail="registered_x0_artifact_ids is only valid for BioEmu2 propagation",
                )
            params["bioemu2"] = bioemu2_settings
    elif body.backend == "external_import":
        if (
            body.registered_sequence_id or body.confornets or body.opendde is not None
            or body.registered_reference_ids
            or body.registered_checkpoint_id or body.registered_config_id
            or body.registered_transfer_id or body.registered_x0_artifact_ids
        ):
            raise HTTPException(status_code=422, detail="inactive backend fields are forbidden")
        if not body.registered_artifact_ids:
            raise HTTPException(status_code=422, detail="at least one registered structure is required")
        import_sources = [
            await _source(session, source_id, principal_id, {"structure_upload", "structure_artifact"})
            for source_id in body.registered_artifact_ids
        ]
        target_ids = _external_import_target_ids(
            import_sources,
            registered_snapshot_id=body.registered_snapshot_id,
        )
        if body.ordered_seeds != [0] or body.samples_per_seed != 1:
            raise HTTPException(status_code=422, detail="external import requires ordered_seeds [0] and samples_per_seed 1")
        params["targets"] = [
            {"target_id": target_id, "target_order": index}
            for index, target_id in enumerate(target_ids)
        ]
        params["ordered_seeds"] = [0]
        params["samples_per_seed"] = 1
    else:
        if body.registered_snapshot_id or body.registered_artifact_ids or body.opendde is not None or body.bioemu2 is not None or body.registered_x0_artifact_ids:
            raise HTTPException(status_code=422, detail="inactive backend fields are forbidden")
        sequence_source = await _source(session, body.registered_sequence_id, principal_id, {"protein_sequence"})
        checkpoint_source = await _managed_checkpoint_for_submission(
            session, body.registered_checkpoint_id
        )
        references = [
            await _source(session, value, principal_id, {"structure_upload", "structure_artifact"})
            for value in body.registered_reference_ids
        ]
        config_source = (
            await _source(session, body.registered_config_id, principal_id, {"confornets_config"})
            if body.registered_config_id else None
        )
        transfer_source = (
            await _source(session, body.registered_transfer_id, principal_id, {"confornets_state"})
            if body.registered_transfer_id else None
        )
        confor_sources = [sequence_source, checkpoint_source, *references]
        if config_source is not None:
            confor_sources.append(config_source)
        if transfer_source is not None:
            confor_sources.append(transfer_source)
        settings = _bind_confornets_submission_policy(body.confornets or {})
        sequence = str(sequence_source.metadata_json.get("sequence") or "")
        target_id = str(sequence_source.metadata_json.get("target_id") or sequence_source.source_id)
        settings.update(
            {
                "sequence": sequence,
                "checkpoint": {"path": f"registered/{checkpoint_source.source_id}", "sha256": checkpoint_source.content_sha256},
                "config": None if config_source is None else {"path": f"registered/{config_source.source_id}", "sha256": config_source.content_sha256},
                "references": [
                    {
                        "reference_id": source.source_id,
                        "staged_path": f"registered/{source.source_id}",
                        "content_sha256": source.content_sha256,
                        "state": str(source.metadata_json.get("state") or "reference"),
                        "source": "registered_artifact",
                    }
                    for source in references
                ],
                "transfer_source": None if transfer_source is None else {
                    "kind": str(transfer_source.metadata_json.get("kind") or "confornet_state"),
                    "staged_path": f"registered/{transfer_source.source_id}",
                    "content_sha256": transfer_source.content_sha256,
                    "source_test_cases": str(transfer_source.metadata_json.get("source_test_cases") or ""),
                },
                "backend_identity": _server_confornets_identity(),
            }
        )
        params["targets"] = [
            {"target_id": target_id, "target_order": 0, "sequence": sequence, "molecule_type": "protein", "chain_count": 1}
        ]
        params["confornets"] = settings

    if body.backend in {"protenix_v2_ensemble", "opendde_v2_ensemble", BIOEMU2_BACKEND}:
        if snapshot_source is None:
            raise HTTPException(status_code=422, detail="registered snapshot authority is unavailable")
        selected_source = snapshot_source
        selected_chain_ids = _snapshot_chain_ids(
            [snapshot for snapshot in snapshots if isinstance(snapshot, Mapping)]
        )
    elif body.backend == "external_import":
        selected_source = import_sources[0]
        selected_chain_ids = []
    else:
        if sequence_source is None:
            raise HTTPException(status_code=422, detail="registered sequence authority is unavailable")
        selected_source = sequence_source
        selected_chain_ids = [_CONFORNETS_CHAIN_ID]
    params["run_record"] = {
        "name": body.name.strip(),
        "notes": body.notes.strip(),
        "selected_input": _run_record_selected_input(
            selected_source,
            model_id=None,
            sample_id=None,
            chain_ids=selected_chain_ids,
        ),
    }

    try:
        validated = validate_request_controls(params)
    except ConformationalMappingRequestError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _NormalizedCmSubmission(
        params, validated.request_fields, import_sources, confor_sources,
        snapshot_source, sequence_source, snapshots, checkpoint_source, references,
        config_source, transfer_source, x0_sources,
    )


async def normalize_cm_provision_request(
    body: SubmitRequest, request: Request, session: AsyncSession,
) -> NativeWorkflowDependencyRequest:
    """Normalize the real unsaved CM submission without registering/staging it."""
    principal_id = _mutation_principal(request)
    with session.no_autoflush:
        normalized = await _normalize_cm_submission(body, principal_id, session)
    effective = normalized.request_fields
    sources = [*normalized.import_sources, *normalized.confor_sources, *normalized.x0_sources]
    if normalized.snapshot_source is not None:
        sources.append(normalized.snapshot_source)
    bindings = tuple({
        "role": source.source_kind,
        "source_ref": {"kind": "cm_registered_source", "id": source.source_id},
        "sha256": source.content_sha256,
        "size_bytes": source.size_bytes,
        "required": True,
        "state": "declared",
    } for source in sources)
    return NativeWorkflowDependencyRequest(
        model_id="conformational_mapping", mode="map",
        requested_params=body.model_dump(mode="json"),
        effective_params={"cm_request": copy.deepcopy(effective)},
        entrypoint="workflows/conformational_mapping.nf",
        input_bindings=bindings,
    )


CM_VRAM_ESTIMATE_MB = {
    "external_import": 2_048,
    "confornets": 16_000,
    # Protenix V2 runs cleanly on an NVIDIA L4 (23,034 MiB physical / ~18,682 MiB
    # packable under default 0.90 fill + 2,048 MiB safety margin), while still
    # rejecting 15,360 MiB T4 targets and keeping one job per 23-24 GB card.
    "protenix_v2_ensemble": 16_000,
    "opendde_v2_ensemble": 16_000,
    BIOEMU2_BACKEND: 10_000,
}

RETRY_REQUIRED_SIDECARS = frozenset({
    "cm_runtime_registry_v1.json",
    "cm_complex_snapshots_v1.json",
})
RETRY_OPTIONAL_SIDECARS = frozenset({"cm_resampling_pair_request_v1.json"})
RETRY_REGISTERED_DIRECTORIES = frozenset({
    "registered_snapshot",
    "registered",
    "registered_import",
})


def cm_job_admission(backend: str, request_payload: Mapping[str, Any]) -> dict[str, int]:
    sequence_length = 0
    for target in request_payload["targets"]:
        direct_sequence = str(target.get("sequence") or "")
        if direct_sequence:
            sequence_length += len(direct_sequence)
            continue
        sequence_length += sum(
            len(str(entity.get("sequence") or ""))
            for entity in target.get("entities", [])
            if entity.get("entity_type") == "protein"
        )
    from native_components import cm_gpu_requirements
    requirements = cm_gpu_requirements(dict(request_payload))
    return {
        "vram_estimate_mb": requirements.get("gpu_memory_mb") or CM_VRAM_ESTIMATE_MB[backend],
        "sequence_length": sequence_length or 300,
    }


def _parse_positive_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _target_reported_gpu_vram_mb(target: Any) -> int | None:
    """Return the target's single-GPU VRAM in MiB: probe-measured first, else provider catalog."""
    from services.remote_execution.contracts import effective_gpu_vram_mb

    return effective_gpu_vram_mb(getattr(target, "capabilities", None))


def validate_cm_target_vram(
    target: Any,
    *,
    backend: str,
    admission: Mapping[str, Any],
    request_payload: Mapping[str, Any] | None = None,
) -> None:
    """Reject CM remote targets whose total or partition VRAM cannot ever fit the job."""
    from services.gpu_orchestrator import extract_partition_policy
    from services.remote_execution.targets import ExecutionTargetError

    vram_estimate_mb = _parse_positive_int(admission.get("vram_estimate_mb"))
    if vram_estimate_mb is None:
        return
    minimum_gpu_memory_mb = 0
    if isinstance(request_payload, Mapping):
        from native_components import cm_gpu_requirements

        minimum_gpu_memory_mb = int(cm_gpu_requirements(dict(request_payload)).get("minimum_gpu_memory_mb") or 0)
    gpu_vram_mb = _target_reported_gpu_vram_mb(target)
    partition = extract_partition_policy(getattr(target, "provider_metadata", None))
    max_vram_mb = partition.get("max_vram_mb")
    reserved_vram_mb = int(partition.get("reserved_vram_mb") or 0)
    target_id = str(getattr(target, "id", "") or "unknown")

    if gpu_vram_mb is not None:
        if minimum_gpu_memory_mb > 0 and gpu_vram_mb < minimum_gpu_memory_mb:
            raise ExecutionTargetError(
                f"Execution target '{target_id}' reports {gpu_vram_mb} MiB GPU VRAM, "
                f"below the {minimum_gpu_memory_mb} MiB minimum required for conformational mapping backend '{backend}'"
            )
        available_vram_mb = max(0, gpu_vram_mb - reserved_vram_mb) if reserved_vram_mb > 0 else gpu_vram_mb
        if available_vram_mb < vram_estimate_mb:
            if reserved_vram_mb > 0:
                raise ExecutionTargetError(
                    f"Execution target '{target_id}' has {available_vram_mb} MiB unreserved GPU VRAM "
                    f"({gpu_vram_mb} MiB total minus {reserved_vram_mb} MiB reserved), below the estimated "
                    f"{vram_estimate_mb} MiB required for conformational mapping backend '{backend}'"
                )
            raise ExecutionTargetError(
                f"Execution target '{target_id}' reports {gpu_vram_mb} MiB GPU VRAM, below the estimated "
                f"{vram_estimate_mb} MiB required for conformational mapping backend '{backend}'"
            )
    if max_vram_mb is not None and max_vram_mb < vram_estimate_mb:
        raise ExecutionTargetError(
            f"Execution target '{target_id}' partition max_vram_mb ({max_vram_mb} MiB) is below the estimated "
            f"{vram_estimate_mb} MiB required for conformational mapping backend '{backend}'"
        )


async def validate_cm_submission_target_capacity(
    session: AsyncSession,
    execution_target_id: str | None,
    *,
    backend: str,
    admission: Mapping[str, Any],
    request_payload: Mapping[str, Any] | None = None,
) -> None:
    from services.remote_execution.targets import is_execution_target_pool
    if not execution_target_id or is_execution_target_pool(execution_target_id):
        return
    from database import ExecutionTarget

    target = await session.get(ExecutionTarget, execution_target_id, populate_existing=True)
    if target is None:
        return
    validate_cm_target_vram(
        target,
        backend=backend,
        admission=admission,
        request_payload=request_payload,
    )


_CM_COLABFOLD_CUDA_SPECS: dict[str, dict[str, str]] = {
    "protenix_v2_ensemble": {
        "cf_model": "protenix",
        "blob_relpath": "af3am-protenix2/protenix2.int8.bin.zst",
        "model_id": "protenix-v2",
        "backend_version": "protenix-v2",
        "runtime_identity": "colabfold-cuda-protenix-v2",
    },
    "opendde_v2_ensemble": {
        "cf_model": "opendde",
        "blob_relpath": "af3am-opendde_v2/opendde_v2.int8.bin.zst",
        "model_id": "opendde_v2",
        "backend_version": "2.0.0",
        "runtime_identity": "colabfold-cuda-opendde-v2",
        "weights_license": "OpenDDE-v2 Community License",
        "code_license": "Apache-2.0",
    },
    BIOEMU2_BACKEND: {
        "cf_model": "bioemu2",
        "blob_relpath": "af3am-bioemu2/bioemu2.int8.bin.zst",
        "model_id": BIOEMU2_MODEL_ID,
        "backend_version": BIOEMU2_UPSTREAM_TAG,
        "runtime_identity": f"colabfold-cuda-{BIOEMU2_MODEL_ID}",
    },
}


def _cm_colabfold_cuda_policy_params(
    backend: str,
    request_payload: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Translate a CM request payload into colabfold_cuda_policy parameters."""
    cm_req: dict[str, Any] = copy.deepcopy(dict(request_payload)) if isinstance(request_payload, Mapping) else {}
    cm_req.setdefault("backend", backend)
    policy_params: dict[str, Any] = {"cm_request": cm_req}
    for passthrough_key in (
        "runtime_backend",
        "use_colabfold_cuda",
        "use_colabfold_cuda_bioemu2",
        "use_colabfold_cuda_protenix",
        "use_colabfold_cuda_opendde",
        "resume_from_checkpoint",
        "rng_resume_state",
        "resume_from_job_id",
        "resume_job_id",
        "resume_source_dir",
        "resume_work_dir",
        "bioemu2_checkpoint",
        "bioemu2_checkpoint_path",
        "registered_checkpoint_id",
    ):
        if passthrough_key in cm_req:
            policy_params[passthrough_key] = cm_req[passthrough_key]

    feature_policy = cm_req.get("feature_policy")
    if isinstance(feature_policy, Mapping):
        if feature_policy.get("templates_enabled"):
            policy_params["protenix_use_template"] = True
            policy_params["opendde_use_template"] = True
        if feature_policy.get("rna_msa_enabled"):
            policy_params["opendde_use_rna_msa"] = True

    opendde_cfg = cm_req.get("opendde")
    if isinstance(opendde_cfg, Mapping):
        if "cp_size" in opendde_cfg:
            policy_params["opendde_cp_size"] = opendde_cfg["cp_size"]
        if "checkpoint" in opendde_cfg:
            policy_params["opendde_checkpoint"] = opendde_cfg["checkpoint"]

    return policy_params


def _colabfold_cuda_image_digest(container_root: Path) -> str:
    """Resolve and hash the selected colabfold_cuda.sif image."""
    from services.colabfold_cuda_policy import resolve_colabfold_cuda_container

    try:
        return _registered_image_digest("BMS_COLABFOLD_CUDA_CONTAINER_PATH")
    except HTTPException:
        pass
    sif = resolve_colabfold_cuda_container(container_root)
    if sif is None or not sif.is_file() or sif.is_symlink():
        raise HTTPException(
            status_code=503,
            detail="registered colabfold-cuda runtime image is unavailable",
        )
    return _cached_regular_file_identity(sif)[0]


def _colabfold_cuda_runtime_registry(
    backend: str,
    *,
    analysis_runtime: dict[str, str] | None,
    request_payload: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Build a colabfold_cuda CM runtime registry entry when policy selects colabfold-cuda."""
    spec = _CM_COLABFOLD_CUDA_SPECS.get(backend)
    if spec is None:
        return None
    from services.colabfold_cuda_policy import (
        COLABFOLD_CUDA_COMMIT,
        COLABFOLD_CUDA_CPP_COMMIT,
        COLABFOLD_CUDA_UPSTREAM_REPO,
        resolve_workflow_colabfold_cuda_flags,
    )

    container_root = get_container_dir()
    weights_root = get_weights_root()
    policy_params = _cm_colabfold_cuda_policy_params(backend, request_payload)
    cf_res = resolve_workflow_colabfold_cuda_flags(
        "conformational_mapping",
        policy_params,
        mode="map",
        container_root=container_root,
        weights_root=weights_root,
        require_installed=True,
    )
    stage_decs = cf_res.get("stage_decisions") or {}
    cf_model = spec["cf_model"]
    stage_dec = next((d for d in stage_decs.values() if d.get("model_key") == cf_model), None)
    if not stage_dec or stage_dec.get("backend") != "colabfold_cuda":
        return None

    cf_weights_dir = weights_root if weights_root.name == "colabfold_cuda" else (weights_root / "colabfold_cuda")
    blob_relpath = spec["blob_relpath"]
    blob = cf_weights_dir / blob_relpath
    raw_done = Path(f"{blob}.raw") / "done"
    if not blob.is_file() or blob.is_symlink() or not raw_done.is_file():
        raise HTTPException(
            status_code=503,
            detail=f"registered colabfold-cuda weights are unavailable for {backend}",
        )
    digest = _colabfold_cuda_image_digest(container_root)
    blob_sha256 = _cached_regular_file_identity(blob)[0]
    entry: dict[str, Any] = {
        "schema_name": "cm_runtime_registry",
        "schema_version": 1,
        "runtime_backend": "colabfold_cuda",
        "backend_version": spec["backend_version"],
        "backend_commit": COLABFOLD_CUDA_COMMIT,
        "colabfold_cuda_commit": COLABFOLD_CUDA_COMMIT,
        "colabfold_cuda_cpp_commit": COLABFOLD_CUDA_CPP_COMMIT,
        "colabfold_cuda_upstream_repo": COLABFOLD_CUDA_UPSTREAM_REPO,
        "runtime_identity": spec["runtime_identity"],
        "model_id": spec["model_id"],
        "container_digest": f"sha256:{digest}",
        "checkpoint_sha256": blob_sha256,
        "checkpoint_relative_path": blob_relpath,
        "expected_checkpoint_sha256": blob_sha256,
        "analysis_runtime": analysis_runtime,
    }
    if "weights_license" in spec:
        entry["weights_license"] = spec["weights_license"]
    if "code_license" in spec:
        entry["code_license"] = spec["code_license"]
    if backend == BIOEMU2_BACKEND:
        entry["config_sha256"] = blob_sha256
        entry["config_relative_path"] = blob_relpath
        entry["expected_config_sha256"] = blob_sha256
    return entry


def runtime_registry(
    backend: str,
    *,
    run_frustratometer: bool = True,
    request_payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    analysis_runtime: dict[str, str] | None = None
    if run_frustratometer:
        try:
            analysis_runtime = frustratometer_adapter.cm_analysis_runtime_registry_v1(
                get_container_dir()
            )
        except FrustratometerRuntimeError as exc:
            raise HTTPException(
                status_code=503, detail='registered PyTorch Frustratometer runtime is unavailable'
            ) from exc
    cf_entry = _colabfold_cuda_runtime_registry(
        backend,
        analysis_runtime=analysis_runtime,
        request_payload=request_payload,
    )
    if cf_entry is not None:
        return cf_entry
    if backend == "confornets":
        return {
            "schema_name": "cm_runtime_registry", "schema_version": 1,
            "analysis_runtime": analysis_runtime, **_server_confornets_identity(),
        }
    if backend == "protenix_v2_ensemble":
        digest = _registered_image_digest("BMS_PROTENIX_CONTAINER_PATH")
        checkpoint = get_weights_root() / "protenix" / "checkpoint" / "protenix-v2.pt"
        if not checkpoint.is_file() or checkpoint.is_symlink():
            raise HTTPException(status_code=503, detail="registered Protenix runtime is unavailable")
        return {
            "schema_name": "cm_runtime_registry", "schema_version": 1,
            "backend_version": "protenix-v2", "backend_commit": "c3bfc365b3e1341a11935eddfe7bfdc308092147",
            "runtime_identity": "installed-protenix-v2", "model_id": "protenix-v2",
            "container_digest": f"sha256:{digest}",
            "checkpoint_sha256": _cached_regular_file_identity(checkpoint)[0],
            "checkpoint_relative_path": "checkpoint/protenix-v2.pt",
            "analysis_runtime": analysis_runtime,
        }
    if backend == "opendde_v2_ensemble":
        digest = _registered_image_digest("BMS_OPENDDE_CONTAINER_PATH")
        checkpoint = get_weights_root() / "opendde" / "checkpoint" / "opendde_v2.pt"
        if not checkpoint.is_file() or checkpoint.is_symlink():
            raise HTTPException(status_code=503, detail="registered OpenDDE v2 runtime is unavailable")
        checkpoint_sha256 = _cached_regular_file_identity(checkpoint)[0]
        if checkpoint_sha256 != PINNED_OPENDDE_V2_SHA256:
            raise HTTPException(
                status_code=503,
                detail="registered OpenDDE v2 checkpoint digest does not match pinned opendde_v2.pt",
            )
        return {
            "schema_name": "cm_runtime_registry", "schema_version": 1,
            "backend_version": "2.0.0", "backend_commit": "19bd569566c62e19879f1fd7cf77b55490336b69",
            "runtime_identity": "installed-opendde-v2", "model_id": "opendde_v2",
            "weights_license": "OpenDDE-v2 Community License",
            "code_license": "Apache-2.0",
            "container_digest": f"sha256:{digest}",
            "checkpoint_sha256": checkpoint_sha256,
            "expected_checkpoint_sha256": PINNED_OPENDDE_V2_SHA256,
            "checkpoint_relative_path": "checkpoint/opendde_v2.pt",
            "analysis_runtime": analysis_runtime,
        }
    if backend == BIOEMU2_BACKEND:
        digest = _registered_image_digest("BMS_BIOEMU2_CONTAINER_PATH")
        weights_env = os.environ.get("BMS_BIOEMU2_WEIGHTS", "").strip()
        weights_root = Path(weights_env) if weights_env else (get_weights_root() / "bioemu2")
        checkpoint = weights_root / BIOEMU2_MODEL_ID / "checkpoint.ckpt"
        config = weights_root / BIOEMU2_MODEL_ID / "config.yaml"
        if (
            not checkpoint.is_file()
            or checkpoint.is_symlink()
            or not config.is_file()
            or config.is_symlink()
        ):
            raise HTTPException(status_code=503, detail="registered BioEmu2 runtime is unavailable")
        return {
            "schema_name": "cm_runtime_registry",
            "schema_version": 1,
            "backend_version": BIOEMU2_UPSTREAM_TAG,
            "backend_commit": BIOEMU2_UPSTREAM_COMMIT,
            "runtime_identity": f"installed-{BIOEMU2_MODEL_ID}",
            "model_id": BIOEMU2_MODEL_ID,
            "container_digest": f"sha256:{digest}",
            "checkpoint_sha256": _cached_regular_file_identity(checkpoint)[0],
            "checkpoint_relative_path": f"{BIOEMU2_MODEL_ID}/checkpoint.ckpt",
            "config_sha256": _cached_regular_file_identity(config)[0],
            "config_relative_path": f"{BIOEMU2_MODEL_ID}/config.yaml",
            "expected_checkpoint_sha256": BIOEMU2_CHECKPOINT_SHA256,
            "expected_config_sha256": BIOEMU2_CONFIG_SHA256,
            "analysis_runtime": analysis_runtime,
        }
    return {
        "schema_name": "cm_runtime_registry", "schema_version": 1,
        "backend_version": "1", "backend_commit": "biomodstack-import-v1",
        "runtime_identity": "descriptor-safe-import-v1", "model_id": "external-import",
        "container_digest": "sha256:" + "0" * 64, "checkpoint_sha256": "0" * 64,
        "analysis_runtime": analysis_runtime,
    }


def stable_file_identity(path: Path) -> tuple[str, int]:
    """Hash one no-follow regular file while proving its opened identity stayed stable."""

    descriptor: int | None = None
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise OSError("retry authority entry is not a regular file")
        digest = hashlib.sha256()
        size = 0
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
        after = os.fstat(descriptor)
        if (
            before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns
        ) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
        ) or size != before.st_size:
            raise OSError("retry authority entry changed while hashing")
        return digest.hexdigest(), size
    finally:
        if descriptor is not None:
            os.close(descriptor)


def retry_authority_paths(root: Path) -> dict[str, Path]:
    """Enumerate only pre-launch sidecars and registered source bytes."""

    paths: dict[str, Path] = {}
    for name in sorted(RETRY_REQUIRED_SIDECARS | RETRY_OPTIONAL_SIDECARS):
        path = root / name
        if path.exists() or path.is_symlink():
            if path.is_symlink() or not path.is_file():
                raise OSError(f"unsafe retry authority sidecar: {name}")
            paths[name] = path
    if not RETRY_REQUIRED_SIDECARS.issubset(paths):
        raise OSError("required retry authority sidecars are unavailable")
    for name in sorted(RETRY_REGISTERED_DIRECTORIES):
        directory = root / name
        if not directory.exists() and not directory.is_symlink():
            continue
        if directory.is_symlink() or not directory.is_dir():
            raise OSError(f"unsafe retry authority directory: {name}")
        for path in sorted(directory.rglob("*")):
            if path.is_symlink():
                raise OSError(f"unsafe retry authority path: {path}")
            if path.is_dir():
                continue
            if not path.is_file():
                raise OSError(f"retry authority path is not a regular file: {path}")
            relative_path = path.relative_to(root).as_posix()
            paths[relative_path] = path
    return paths


def build_retry_authority(root: Path) -> dict[str, Any]:
    """Seal every retry-copied sidecar/source byte before the first launch."""

    try:
        files = {
            relative_path: {"sha256": digest, "size_bytes": size}
            for relative_path, path in retry_authority_paths(root).items()
            for digest, size in [stable_file_identity(path)]
        }
    except OSError as exc:
        raise HTTPException(status_code=409, detail="persisted CM retry authority could not be sealed") from exc
    unsigned = {
        "schema_name": "cm_retry_authority",
        "schema_version": 1,
        "files": files,
    }
    return {**unsigned, "authority_sha256": canonical_sha256(unsigned)}


def seal_cm_submission_runtime_and_retry_authority(
    *,
    root: Path,
    backend: str,
    run_frustratometer: bool,
    runtime_registry_fn: Callable[..., dict[str, Any]] | None = None,
    build_retry_authority_fn: Callable[[Path], dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Pure sync worker helper for SIF/checkpoint hashing and retry sealing.

    Takes only resolved paths, plain scalar values, and optional pure sync
    callables (never SQLAlchemy sessions or ORM objects).
    """
    reg_fn = runtime_registry_fn or runtime_registry
    retry_fn = build_retry_authority_fn or build_retry_authority
    request_payload: Mapping[str, Any] | None = None
    req_path = root / "cm_request_v1.json"
    if req_path.is_file() and not req_path.is_symlink():
        try:
            loaded = json.loads(req_path.read_text(encoding="utf-8"))
            if isinstance(loaded, Mapping):
                request_payload = loaded
        except (OSError, ValueError):
            request_payload = None
    sig_params = inspect.signature(reg_fn).parameters
    reg_kwargs: dict[str, Any] = {}
    if not run_frustratometer and "run_frustratometer" in sig_params:
        reg_kwargs["run_frustratometer"] = False
    if request_payload is not None and "request_payload" in sig_params:
        reg_kwargs["request_payload"] = request_payload
    registry_payload = reg_fn(backend, **reg_kwargs)
    (root / "cm_runtime_registry_v1.json").write_bytes(
        json.dumps(registry_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    retry_authority = retry_fn(root)
    return registry_payload, retry_authority
