"""Content-addressed on-disk store for bulk remote manifests and provenance blobs.

Keeps execution_targets and jobs/job_artifacts SQLite rows compact (<100 KB) by
externalizing multi-thousand-entry artifact rosters and large approval payloads
under controller state while preserving SHA-256 verification and legacy inline
read compatibility.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMPACT_ARTIFACT_INLINE_LIMIT = 128


def is_sha256_hex(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.fullmatch(value))


def store_root(*, namespace: str = "manifest-store") -> Path:
    from paths import get_data_root
    return get_data_root() / "remote-execution" / namespace / "v1"


def _blob_path(digest: str, *, root: Path | None = None, namespace: str = "manifest-store") -> Path:
    if not is_sha256_hex(digest):
        raise ValueError("Invalid content-addressed blob digest")
    base = root if root is not None else store_root(namespace=namespace)
    return base / digest[:2] / f"{digest}.json"


def canonical_json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def put_json(payload: Any, *, root: Path | None = None, namespace: str = "manifest-store") -> tuple[str, int]:
    """Persist canonical JSON content-addressed by SHA-256. Returns (sha256, bytes)."""
    data = canonical_json_bytes(payload)
    digest = hashlib.sha256(data).hexdigest()
    dest = _blob_path(digest, root=root, namespace=namespace)
    if dest.exists() and not dest.is_symlink():
        try:
            if dest.stat().st_size == len(data):
                return digest, len(data)
        except OSError:
            pass
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{digest[:12]}-", dir=dest.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, dest)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return digest, len(data)


def get_json(digest: Any, *, root: Path | None = None, namespace: str = "manifest-store") -> Any | None:
    """Load and SHA-256-verify a content-addressed JSON blob, or return None if absent."""
    if not is_sha256_hex(digest):
        return None
    path = _blob_path(digest, root=root, namespace=namespace)
    if path.is_symlink():
        raise ValueError("Refusing symlink in content-addressed manifest store")
    if not path.is_file():
        return None
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Content-addressed manifest blob digest mismatch")
    return json.loads(data)


APPROVAL_TOTAL_INLINE_LIMIT = 65_536
APPROVAL_FIELD_INLINE_LIMIT = 32_768
APPROVAL_NATIVE_PARAM_INLINE_LIMIT = 1_024
PROVENANCE_STORE_NAMESPACE = "provenance-store"
NATIVE_GENERATION_NAMESPACE = "native-generation-manifests"


def _compact_plan_dict(plan: dict[str, Any]) -> dict[str, Any]:
    plan_sha, _ = put_json(plan, namespace=PROVENANCE_STORE_NAMESPACE)
    raw_meta = plan.get("metadata") if isinstance(plan.get("metadata"), dict) else {}
    compact_meta: dict[str, Any] = {}
    for key in ("static_components", "dynamic_templates", "complete", "dependency_closure_complete", "blockers"):
        if key in raw_meta:
            compact_meta[key] = raw_meta[key]
    if isinstance(raw_meta.get("dependencies"), list):
        compact_meta["dependencies_count"] = len(raw_meta["dependencies"])
    raw_native = plan.get("native_parameters_json")
    compact_native: dict[str, Any] = {}
    if isinstance(raw_native, dict):
        for key, value in raw_native.items():
            if key in {"out_dir", "expected_plasmid_size", "gpu_id", "workflow_id", "ont_workflow_id"}:
                compact_native[key] = value
            elif len(canonical_json_bytes(value)) <= APPROVAL_NATIVE_PARAM_INLINE_LIMIT:
                compact_native[key] = value
    compact: dict[str, Any] = {
        "schema": "bms.compact-plan-ref.v1",
        "plan_blob_sha256": plan_sha,
        "metadata": compact_meta,
        "native_parameters_json": compact_native,
    }
    for key in (
        "schema_name", "schema_version", "workflow", "model_id", "mode", "entrypoint",
        "plan_sha256", "requested_sha256", "effective_sha256", "source_identity",
        "complete", "dependency_closure_complete", "blockers", "resources",
    ):
        if key in plan:
            compact[key] = plan[key]
    return compact


def compact_execution_plan_approval(approval: dict[str, Any]) -> dict[str, Any]:
    """Externalize multi-MB execution_plan_approval fields while keeping small approvals inline."""
    if not isinstance(approval, dict):
        return approval
    if len(canonical_json_bytes(approval)) <= APPROVAL_TOTAL_INLINE_LIMIT:
        return approval
    out = dict(approval)
    identities = out.get("input_identities")
    if isinstance(identities, list) and len(canonical_json_bytes(identities)) > APPROVAL_FIELD_INLINE_LIMIT:
        id_sha, _ = put_json(identities, namespace=PROVENANCE_STORE_NAMESPACE)
        out.pop("input_identities", None)
        out["input_identities_sha256"] = id_sha
        out["input_identities_count"] = len(identities)
        out["input_identities_total_bytes"] = sum(
            int(r.get("size_bytes") or 0) for r in identities if isinstance(r, dict)
        )
    req = out.get("input_request")
    if isinstance(req, dict) and len(canonical_json_bytes(req)) > APPROVAL_FIELD_INLINE_LIMIT:
        req_sha, _ = put_json(req, namespace=PROVENANCE_STORE_NAMESPACE)
        params_sha = hashlib.sha256(canonical_json_bytes(req.get("params"))).hexdigest()
        out["input_request"] = {
            "schema": "bms.compact-input-request-ref.v1",
            "model_id": req.get("model_id"),
            "mode": req.get("mode"),
            "output_dir": req.get("output_dir"),
            "params_sha256": params_sha,
            "input_request_sha256": req_sha,
        }
    plan = out.get("plan")
    if isinstance(plan, dict) and len(canonical_json_bytes(plan)) > APPROVAL_FIELD_INLINE_LIMIT:
        out["plan"] = _compact_plan_dict(plan)
    return out


def hydrate_execution_plan_approval(
    approval: Any,
    *,
    require_inputs: bool = False,
    require_plan: bool = False,
) -> dict[str, Any] | None:
    """Hydrate externalized execution_plan_approval blobs from content-addressed provenance store."""
    if not isinstance(approval, dict):
        return None
    out = dict(approval)
    if require_inputs:
        if "input_identities" not in out and isinstance(out.get("input_identities_sha256"), str):
            loaded = get_json(out["input_identities_sha256"], namespace=PROVENANCE_STORE_NAMESPACE)
            if not isinstance(loaded, list):
                raise ValueError("Approved input identities blob is unavailable")
            out["input_identities"] = loaded
        req = out.get("input_request")
        if isinstance(req, dict) and isinstance(req.get("input_request_sha256"), str) and "params" not in req:
            loaded_req = get_json(req["input_request_sha256"], namespace=PROVENANCE_STORE_NAMESPACE)
            if not isinstance(loaded_req, dict):
                raise ValueError("Approved input request blob is unavailable")
            out["input_request"] = loaded_req
    if require_plan:
        plan = out.get("plan")
        if isinstance(plan, dict) and isinstance(plan.get("plan_blob_sha256"), str):
            loaded_plan = get_json(plan["plan_blob_sha256"], namespace=PROVENANCE_STORE_NAMESPACE)
            if not isinstance(loaded_plan, dict):
                raise ValueError("Approved execution plan blob is unavailable")
            out["plan"] = loaded_plan
    return out
