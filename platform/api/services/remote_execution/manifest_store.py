"""Content-addressed on-disk store for bulk remote manifests and provenance blobs.

Delegates default-root writes to the unified gzipped Tier-2 blob store
(``services.storage_blobs`` under ``$BMS_DATA_DIR/blobs/sha256/<aa>/<sha256>.json.gz``)
while keeping transparent read and SHA-256 verification compatibility for legacy
uncompressed refs under ``$BMS_DATA_DIR/remote-execution/<namespace>/v1``.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from services import storage_blobs
from services.storage_paths import get_data_dir

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMPACT_ARTIFACT_INLINE_LIMIT = 128


def is_sha256_hex(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.fullmatch(value))


def store_root(*, namespace: str = "manifest-store") -> Path:
    """Legacy namespace root retained for backward-compatible reads and explicit-root callers."""
    return get_data_dir() / "remote-execution" / namespace / "v1"


def _legacy_blob_path(digest: str, *, root: Path | None = None, namespace: str = "manifest-store") -> Path:
    if not is_sha256_hex(digest):
        raise ValueError("Invalid content-addressed blob digest")
    base = root if root is not None else store_root(namespace=namespace)
    return base / digest[:2] / f"{digest}.json"


def _blob_path(digest: str, *, root: Path | None = None, namespace: str = "manifest-store") -> Path:
    if not is_sha256_hex(digest):
        raise ValueError("Invalid content-addressed blob digest")
    if root is not None:
        return _legacy_blob_path(digest, root=root, namespace=namespace)
    unified = storage_blobs.blob_path(digest, ext="json")
    if unified.exists() or unified.is_symlink():
        return unified
    legacy = _legacy_blob_path(digest, namespace=namespace)
    if legacy.exists() or legacy.is_symlink():
        return legacy
    return unified


def canonical_json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def put_json(payload: Any, *, root: Path | None = None, namespace: str = "manifest-store") -> tuple[str, int]:
    """Persist canonical JSON content-addressed by SHA-256. Returns (sha256, bytes)."""
    if root is None:
        ref = storage_blobs.store_blob_json(payload)
        return str(ref["sha256"]), int(ref["size_bytes"])

    data = canonical_json_bytes(payload)
    digest = hashlib.sha256(data).hexdigest()
    dest = _legacy_blob_path(digest, root=root, namespace=namespace)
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
    if storage_blobs.is_blob_ref(digest):
        try:
            return storage_blobs.load_blob_json(digest)
        except FileNotFoundError:
            return None
    if not is_sha256_hex(digest):
        return None

    if root is None:
        unified = storage_blobs.blob_path(digest, ext="json")
        if unified.is_symlink():
            raise ValueError("Refusing symlink in content-addressed manifest store")
        if unified.is_file():
            return storage_blobs.load_blob_json(digest, ext="json")

    path = _legacy_blob_path(digest, root=root, namespace=namespace)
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
NATIVE_GENERATION_INDEX_SCHEMA = "bms.native-generation-manifest-index.v1"
NATIVE_GENERATION_RECORD_CHUNK_SIZE = 32


def _compact_plan_dict(plan: dict[str, Any], *, data_dir: str | Path | None = None) -> dict[str, Any]:
    if data_dir is not None:
        plan_ref = storage_blobs.store_blob_json(plan, data_dir=data_dir)
        plan_sha = str(plan_ref["sha256"])
    else:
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


def compact_execution_plan_approval(
    approval: dict[str, Any],
    *,
    force_externalize: bool = False,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Externalize execution_plan_approval fields to Tier-2 storage blobs.

    When ``force_externalize=True`` (used at submission and backfill boundaries),
    bulky ``plan``, ``input_request``, and non-empty ``input_identities`` are
    always externalized so jobs.provenance never embeds duplicate copies of
    request/plan JSON.
    """
    if not isinstance(approval, dict):
        return approval
    if storage_blobs.is_blob_ref(approval):
        return approval
    if not force_externalize and len(canonical_json_bytes(approval)) <= APPROVAL_TOTAL_INLINE_LIMIT:
        return approval

    def _store(payload: Any) -> str:
        if data_dir is not None:
            return str(storage_blobs.store_blob_json(payload, data_dir=data_dir)["sha256"])
        sha, _ = put_json(payload, namespace=PROVENANCE_STORE_NAMESPACE)
        return sha

    out = dict(approval)
    identities = out.get("input_identities")
    if isinstance(identities, list) and (
        (force_externalize and len(identities) > 0)
        or len(canonical_json_bytes(identities)) > APPROVAL_FIELD_INLINE_LIMIT
    ):
        id_sha = _store(identities)
        out.pop("input_identities", None)
        out["input_identities_sha256"] = id_sha
        out["input_identities_count"] = len(identities)
        out["input_identities_total_bytes"] = sum(
            int(r.get("size_bytes") or 0) for r in identities if isinstance(r, dict)
        )
    req = out.get("input_request")
    if isinstance(req, dict) and not isinstance(req.get("input_request_sha256"), str) and (
        force_externalize or len(canonical_json_bytes(req)) > APPROVAL_FIELD_INLINE_LIMIT
    ):
        req_sha = _store(req)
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
    if isinstance(plan, dict) and not isinstance(plan.get("plan_blob_sha256"), str) and (
        force_externalize or len(canonical_json_bytes(plan)) > APPROVAL_FIELD_INLINE_LIMIT
    ):
        out["plan"] = _compact_plan_dict(plan, data_dir=data_dir)
    return out


def hydrate_execution_plan_approval(
    approval: Any,
    *,
    require_inputs: bool = False,
    require_plan: bool = False,
    data_dir: str | Path | None = None,
) -> dict[str, Any] | None:
    """Hydrate externalized execution_plan_approval blobs from Tier-2 or legacy provenance store."""
    if storage_blobs.is_blob_ref(approval):
        try:
            approval = storage_blobs.load_blob_json(approval, data_dir=data_dir)
        except FileNotFoundError as exc:
            raise ValueError("Approved execution plan blob is unavailable") from exc
    if not isinstance(approval, dict):
        return None

    def _load(sha: str) -> Any | None:
        if data_dir is not None:
            try:
                return storage_blobs.load_blob_json(sha, ext="json", data_dir=data_dir)
            except FileNotFoundError:
                return None
        return get_json(sha, namespace=PROVENANCE_STORE_NAMESPACE)

    out = dict(approval)
    if require_inputs:
        if "input_identities" not in out and isinstance(out.get("input_identities_sha256"), str):
            loaded = _load(out["input_identities_sha256"])
            if not isinstance(loaded, list):
                raise ValueError("Approved input identities blob is unavailable")
            out["input_identities"] = loaded
        elif storage_blobs.is_blob_ref(out.get("input_identities")):
            loaded = storage_blobs.hydrate_if_blob_ref(out["input_identities"], data_dir=data_dir)
            if not isinstance(loaded, list):
                raise ValueError("Approved input identities blob is unavailable")
            out["input_identities"] = loaded
        req = out.get("input_request")
        if storage_blobs.is_blob_ref(req):
            loaded_req = storage_blobs.hydrate_if_blob_ref(req, data_dir=data_dir)
            if not isinstance(loaded_req, dict):
                raise ValueError("Approved input request blob is unavailable")
            out["input_request"] = loaded_req
        elif isinstance(req, dict) and isinstance(req.get("input_request_sha256"), str) and "params" not in req:
            loaded_req = _load(req["input_request_sha256"])
            if not isinstance(loaded_req, dict):
                raise ValueError("Approved input request blob is unavailable")
            out["input_request"] = loaded_req
    if require_plan:
        plan = out.get("plan")
        if storage_blobs.is_blob_ref(plan):
            loaded_plan = storage_blobs.hydrate_if_blob_ref(plan, data_dir=data_dir)
            if not isinstance(loaded_plan, dict):
                raise ValueError("Approved execution plan blob is unavailable")
            out["plan"] = loaded_plan
        elif isinstance(plan, dict) and isinstance(plan.get("plan_blob_sha256"), str):
            loaded_plan = _load(plan["plan_blob_sha256"])
            if not isinstance(loaded_plan, dict):
                raise ValueError("Approved execution plan blob is unavailable")
            out["plan"] = loaded_plan
    return out


def put_indexed_native_manifest(
    manifest: dict[str, Any],
    records: list[dict[str, Any]],
    *,
    contract: str,
    model_id: str,
    manifest_blob_sha256: str,
    chunk_size: int = NATIVE_GENERATION_RECORD_CHUNK_SIZE,
    root: Path | None = None,
    namespace: str = NATIVE_GENERATION_NAMESPACE,
) -> tuple[str, dict[str, Any]]:
    """Persist a sectioned, chunk-indexed view of a native generation manifest.

    Separates record chunks, document->ordinal locator, receipt, request, and
    non-empty artifact metadata into individual content-addressed blobs so
    exact lookups and paged reads hydrate only their target slice instead of
    the entire manifest.
    """
    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or chunk_size < 1:
        raise ValueError("Invalid native manifest chunk size")

    populations: dict[str, int] = {}
    observations = 0
    document_index: dict[str, list[int]] = {}
    for position, row in enumerate(records):
        population = row.get("population", "unreported")
        populations[population] = populations.get(population, 0) + 1
        doc = row.get("document")
        if not doc and not row.get("sequence") and not row.get("sequences"):
            observations += 1
        if isinstance(doc, str) and doc:
            document_index.setdefault(doc, []).append(position)

    total = len(records)
    record_chunks: list[dict[str, Any]] = []
    for start in range(0, total, chunk_size):
        chunk = records[start : start + chunk_size]
        chunk_sha, chunk_bytes = put_json(chunk, root=root, namespace=namespace)
        record_chunks.append({
            "offset": start,
            "count": len(chunk),
            "sha256": chunk_sha,
            "bytes": chunk_bytes,
        })

    receipt_payload = manifest.get("receipt")
    receipt_sha: str | None = None
    if isinstance(receipt_payload, dict) and receipt_payload:
        receipt_sha, _ = put_json(receipt_payload, root=root, namespace=namespace)

    request_payload = manifest.get("request")
    request_sha: str | None = None
    if request_payload is not None:
        request_sha, _ = put_json(request_payload, root=root, namespace=namespace)

    artifacts_meta: dict[str, dict[str, Any]] = {}
    for member in manifest.get("artifacts", []):
        if not isinstance(member, dict):
            continue
        member_path = member.get("path")
        if not isinstance(member_path, str) or not member_path:
            continue
        role = member.get("role")
        relations = member.get("relations")
        if role is not None or relations:
            entry: dict[str, Any] = {}
            if role is not None:
                entry["role"] = role
            if relations:
                entry["relations"] = relations
            artifacts_meta[member_path] = entry
    artifacts_sha: str | None = None
    if artifacts_meta:
        artifacts_sha, _ = put_json(artifacts_meta, root=root, namespace=namespace)

    doc_index_sha: str | None = None
    if document_index:
        doc_index_sha, _ = put_json(document_index, root=root, namespace=namespace)
    ambiguous_documents = sorted(doc for doc, ordinals in document_index.items() if len(ordinals) > 1)

    index_doc: dict[str, Any] = {
        "schema": NATIVE_GENERATION_INDEX_SCHEMA,
        "contract": contract,
        "model_id": model_id,
        "manifest_blob_sha256": manifest_blob_sha256,
        "chunk_size": chunk_size,
        "execution_status": manifest.get("execution_status"),
        "population_completeness": manifest.get("population_completeness"),
        "observation_errors": manifest.get("observation_errors", []),
        "missingness": manifest.get("missingness"),
        "record_counts": {
            "total": total,
            "observations": observations,
            "molecular_records": total - observations,
            "populations": populations,
        },
        "receipt_blob_sha256": receipt_sha,
        "request_blob_sha256": request_sha,
        "artifacts_blob_sha256": artifacts_sha,
        "document_index_blob_sha256": doc_index_sha,
        "ambiguous_documents": ambiguous_documents,
        "record_chunks": record_chunks,
    }
    index_sha, _ = put_json(index_doc, root=root, namespace=namespace)
    return index_sha, index_doc


def get_indexed_native_manifest(
    index_sha: Any,
    *,
    expected_manifest_blob_sha256: str | None = None,
    expected_contract: str | None = None,
    expected_model_id: str | None = None,
    root: Path | None = None,
    namespace: str = NATIVE_GENERATION_NAMESPACE,
) -> dict[str, Any] | None:
    """Load and validate a sectioned native generation manifest index blob."""
    doc = get_json(index_sha, root=root, namespace=namespace)
    if doc is None:
        return None
    if (
        not isinstance(doc, dict)
        or doc.get("schema") != NATIVE_GENERATION_INDEX_SCHEMA
        or not isinstance(doc.get("record_counts"), dict)
        or not isinstance(doc.get("record_chunks"), list)
        or isinstance(doc.get("chunk_size"), bool)
        or not isinstance(doc.get("chunk_size"), int)
        or doc["chunk_size"] < 1
    ):
        raise ValueError("Native publication manifest index is invalid")
    if expected_contract is not None and doc.get("contract") != expected_contract:
        raise ValueError("Native publication manifest index contract mismatch")
    if expected_model_id is not None and doc.get("model_id") != expected_model_id:
        raise ValueError("Native publication manifest index model mismatch")
    if expected_manifest_blob_sha256 is not None and doc.get("manifest_blob_sha256") != expected_manifest_blob_sha256:
        raise ValueError("Native publication manifest index digest mismatch")
    return doc


def _locate_chunk_for_ordinal(index_doc: dict[str, Any], ordinal: int) -> dict[str, Any]:
    chunks = index_doc["record_chunks"]
    chunk_size = index_doc["chunk_size"]
    guess = ordinal // chunk_size
    if 0 <= guess < len(chunks):
        meta = chunks[guess]
        if meta["offset"] <= ordinal < meta["offset"] + meta["count"]:
            return meta
    for meta in chunks:
        if meta["offset"] <= ordinal < meta["offset"] + meta["count"]:
            return meta
    raise ValueError("Native publication manifest chunk layout is inconsistent")


def read_indexed_record(
    index_doc: dict[str, Any],
    ordinal: int,
    *,
    root: Path | None = None,
    namespace: str = NATIVE_GENERATION_NAMESPACE,
) -> dict[str, Any] | None:
    """Hydrate only the single record chunk covering ``ordinal`` and return that record."""
    total = int(index_doc["record_counts"]["total"])
    if ordinal < 0 or ordinal >= total:
        return None
    meta = _locate_chunk_for_ordinal(index_doc, ordinal)
    chunk = get_json(meta["sha256"], root=root, namespace=namespace)
    if not isinstance(chunk, list) or len(chunk) != meta["count"]:
        raise ValueError("Native publication manifest chunk is invalid or unavailable")
    row = chunk[ordinal - meta["offset"]]
    if not isinstance(row, dict):
        raise ValueError("Native publication manifest record is invalid")
    return row


def read_indexed_record_slice(
    index_doc: dict[str, Any],
    offset: int,
    limit: int,
    *,
    root: Path | None = None,
    namespace: str = NATIVE_GENERATION_NAMESPACE,
) -> list[tuple[int, dict[str, Any]]]:
    """Hydrate only the record chunks overlapping ``[offset, offset + limit)``."""
    total = int(index_doc["record_counts"]["total"])
    if offset < 0 or limit <= 0 or offset >= total:
        return []
    end = min(offset + limit, total)
    chunks = index_doc["record_chunks"]
    chunk_size = index_doc["chunk_size"]
    start_idx = offset // chunk_size
    end_idx = (end - 1) // chunk_size
    if not (0 <= start_idx <= end_idx < len(chunks)):
        raise ValueError("Native publication manifest chunk layout is inconsistent")
    selected: list[tuple[int, dict[str, Any]]] = []
    for idx in range(start_idx, end_idx + 1):
        meta = chunks[idx]
        chunk_start = int(meta["offset"])
        chunk_count = int(meta["count"])
        chunk = get_json(meta["sha256"], root=root, namespace=namespace)
        if not isinstance(chunk, list) or len(chunk) != chunk_count:
            raise ValueError("Native publication manifest chunk is invalid or unavailable")
        local_start = max(offset - chunk_start, 0)
        local_end = min(end - chunk_start, chunk_count)
        for local_pos in range(local_start, local_end):
            row = chunk[local_pos]
            if not isinstance(row, dict):
                raise ValueError("Native publication manifest record is invalid")
            selected.append((chunk_start + local_pos, row))
    return selected


def lookup_indexed_document_ordinals(
    index_doc: dict[str, Any],
    relative_document: str,
    *,
    root: Path | None = None,
    namespace: str = NATIVE_GENERATION_NAMESPACE,
) -> list[int]:
    """Resolve ``relative_document`` to its published record ordinal(s) via the document index blob."""
    doc_index_sha = index_doc.get("document_index_blob_sha256")
    if not doc_index_sha:
        return []
    doc_index = get_json(doc_index_sha, root=root, namespace=namespace)
    if not isinstance(doc_index, dict):
        raise ValueError("Native publication document index is invalid or unavailable")
    ordinals = doc_index.get(relative_document)
    if not isinstance(ordinals, list):
        return []
    return [int(pos) for pos in ordinals]


def read_indexed_section(
    index_doc: dict[str, Any],
    section_key: str,
    *,
    default: Any = None,
    root: Path | None = None,
    namespace: str = NATIVE_GENERATION_NAMESPACE,
) -> Any:
    """Hydrate an optional manifest section blob (receipt, request, or artifacts metadata) on demand."""
    sha = index_doc.get(section_key)
    if not sha:
        return default
    loaded = get_json(sha, root=root, namespace=namespace)
    if loaded is None:
        raise ValueError(f"Native publication manifest section unavailable: {section_key}")
    return loaded
