"""PyTorch Frustratometer job preparation, native publication, and standalone launch helpers.

Reuses BMS's shared Job, JobArtifact, and remote_execution ownership without adding
any frustratometer_* database tables.
"""
from __future__ import annotations

import asyncio
import copy
import errno
import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any, Sequence

from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import Design, Job
from schemas import JobCreate
from paths import get_allowed_roots, get_data_root, get_inputs_dir, get_results_dir, resolve_runtime_data_path
from services.frustratometer.reader import (
    FrustratometerReadError,
    read_summary,
    resolve_native_artifact_path,
    resolve_structure_path,
)
from scripts.lib.frustratometer_contract import (
    BATCH_CONTRACT,
    BATCH_RESULT_CONTRACT,
    normalize_batch_manifest,
)
from services.frustratometer.settings import (
    CONTRACT,
    DIRECTORY,
    MODEL_ID,
    RESULT_CONTRACT,
    normalize_params,
    normalize_request,
    normalize_settings,
    parameter_schema,
)

MODE = "analyze"
MODES = frozenset({MODE})
REQUEST_FIELD = "frustratometer_request"
INPUT_FIELD = "frustratometer_input"
RUNTIME_IMAGE_KEY = "BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF"
MAX_UPLOAD_BYTES = 64 * 1024 * 1024
ALLOWED_STRUCTURE_EXTENSIONS = frozenset({".pdb", ".cif", ".mmcif", ".ent"})

SCIENCE_FIELDS = frozenset(parameter_schema()["properties"])
TRANSPORT_FIELDS = frozenset({
    REQUEST_FIELD,
    INPUT_FIELD,
    "num_parallel_jobs",
    "job_name",
    "workflow_adapter",
    "_global_resource_admission",
    "_global_dispatch_authority",
    "pytorch_frustratometer_container_path",
    "cpus",
    "remote_result_policy",
    "parent_frustratometer_job_id",
    "source_job_id",
    "source_design_id",
    'source_stage_job_id',
    'selection_source_job_id',
    'selection_source_type',
    'lineage_root_job_id',
    'iteration_source_root_job_id',
    'iteration_source_job_id',
    'iteration_source_design_ids',
    'source_selection_count',
    'source_pdb_path',
    "source_kind",
    "source_metadata",
    "frustratometer_settings",
    "frustration_settings",
})
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_COMPONENT_CHILD_ID_RE = re.compile(r"^component:[A-Za-z0-9_-]+(?::[A-Za-z0-9_-]+)*$")


def _sanitize_filename(filename: str) -> str:
    base = Path(str(filename or "structure.pdb")).name
    cleaned = _SAFE_NAME_RE.sub("_", base).strip("._")
    if not cleaned:
        cleaned = "structure.pdb"
    ext = Path(cleaned).suffix.lower()
    if ext not in ALLOWED_STRUCTURE_EXTENSIONS:
        raise ValueError(f"Unsupported structure file extension: {ext or '(none)'} (allowed: .pdb, .cif, .mmcif, .ent)")
    return cleaned


def _structure_format(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    return "cif" if ext in {".cif", ".mmcif"} else "pdb"


def _default_allowed_roots() -> tuple[Path, ...]:
    return (*get_allowed_roots().values(), get_data_root(), get_inputs_dir(), get_results_dir())


def normalize_frustratometer_params(mode: str, params: dict[str, Any]) -> dict[str, Any]:
    if mode not in MODES:
        raise ValueError("PyTorch Frustratometer supports mode 'analyze'")
    raw = dict(params or {})
    unknown = set(raw) - SCIENCE_FIELDS - TRANSPORT_FIELDS
    if unknown:
        raise ValueError(f"Unknown PyTorch Frustratometer settings: {sorted(unknown)}")
    science_input = {k: v for k, v in raw.items() if k in SCIENCE_FIELDS}
    if "frustratometer_settings" in raw and raw["frustratometer_settings"] is not None:
        science_input["frustratometer_settings"] = raw["frustratometer_settings"]
    elif "frustration_settings" in raw and raw["frustration_settings"] is not None:
        science_input["frustratometer_settings"] = raw["frustration_settings"]
    science = normalize_params(science_input)
    transport = {
        k: copy.deepcopy(v)
        for k, v in raw.items()
        if k in TRANSPORT_FIELDS and k not in {"frustratometer_settings", "frustration_settings"}
    }
    return {**science, **transport}


def science_params(mode: str, params: dict[str, Any]) -> dict[str, Any]:
    if mode not in MODES:
        raise ValueError("PyTorch Frustratometer supports mode 'analyze'")
    raw = dict(params or {})
    science_input = {k: v for k, v in raw.items() if k in SCIENCE_FIELDS}
    if "frustratometer_settings" in raw and raw["frustratometer_settings"] is not None:
        science_input["frustratometer_settings"] = raw["frustratometer_settings"]
    elif "frustration_settings" in raw and raw["frustration_settings"] is not None:
        science_input["frustratometer_settings"] = raw["frustration_settings"]
    return normalize_params(science_input)


def prepare_frustratometer_request(mode: str, params: dict[str, Any]) -> dict[str, Any]:
    science = science_params(mode, params)
    settings = {k: v for k, v in science.items() if k != "target_pdb"}
    return {"contract": CONTRACT, "settings": settings}


def _retain_prepared_input(source: Path, destination: Path) -> str:
    src = Path(source).resolve(strict=True)
    if not (src.stat().st_mode & 0o222):
        try:
            os.link(src, destination)
            return str(destination)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
    shutil.copyfile(src, destination)
    Path(destination).chmod(0o444)
    return str(destination)


def read_prepared_request(
    mode: str,
    params: dict[str, Any],
    *,
    allowed_roots: Sequence[Path] | None = None,
) -> dict[str, Any]:
    from scripts.lib.portable_inputs import _contained
    from services.ligandmpnn_interface_publication import regular_bytes

    request_path = Path(params[REQUEST_FIELD])
    roots = [Path(p).resolve() for p in allowed_roots] if allowed_roots is not None else [request_path.parent.resolve()]
    req = _contained(request_path, roots)
    inp = _contained(Path(params[INPUT_FIELD]), roots)
    document = json.loads(regular_bytes(req))
    normalized = normalize_request(document)
    expected = prepare_frustratometer_request(mode, params)
    if normalized["settings"] != expected["settings"]:
        raise ValueError("PyTorch Frustratometer retained request differs from selected settings")
    src_meta = normalized.get("source") or {}
    actual_sha = hashlib.sha256(regular_bytes(inp)).hexdigest()
    if src_meta.get("sha256") != actual_sha:
        raise ValueError("PyTorch Frustratometer retained source digest differs")
    if src_meta.get("requested_path") != science_params(mode, params)["target_pdb"]:
        raise ValueError("PyTorch Frustratometer retained source path differs")
    return normalized


def prepare_for_job(
    mode: str,
    params: dict[str, Any],
    directory: Path | str,
    *,
    allowed_roots: Sequence[Path],
    retain_prepared: bool = False,
) -> dict[str, str]:
    from scripts.lib.portable_inputs import _contained
    from services.ligandmpnn_interface_publication import regular_bytes

    if mode not in MODES:
        raise ValueError("PyTorch Frustratometer supports mode 'analyze'")
    roots = [Path(p).resolve() for p in allowed_roots]
    fields = (REQUEST_FIELD, INPUT_FIELD)
    retained = any(params.get(k) for k in fields)
    if retained:
        if not all(params.get(k) for k in fields):
            raise ValueError("Prepared request and source must travel together")
        document = read_prepared_request(mode, params, allowed_roots=roots)
        source = _contained(Path(params[INPUT_FIELD]), roots)
        if retain_prepared or Path(params[REQUEST_FIELD]).parent.resolve() == Path(directory).resolve():
            return {k: str(Path(params[k]).resolve()) for k in fields}
    else:
        science = science_params(mode, params)
        source = _contained(Path(science["target_pdb"]), roots)
        data = regular_bytes(source)
        document = prepare_frustratometer_request(mode, params)
        src_meta: dict[str, Any] = {
            "requested_path": science["target_pdb"],
            "filename": source.name,
            "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
        }
        for extra_key in ("parent_frustratometer_job_id", "source_job_id", "source_design_id", "source_kind"):
            if params.get(extra_key):
                src_meta[extra_key] = str(params[extra_key])
        if isinstance(params.get("source_metadata"), dict):
            src_meta["metadata"] = copy.deepcopy(params["source_metadata"])
        document["source"] = src_meta

    destination = Path(directory)
    ancestor = destination
    while not ancestor.exists() and not ancestor.is_symlink():
        ancestor = ancestor.parent
    _contained(ancestor, roots)
    ext = source.suffix.lower()
    if ext not in ALLOWED_STRUCTURE_EXTENSIONS:
        raise ValueError("PyTorch Frustratometer requires a PDB or mmCIF structure")
    destination.mkdir(parents=True, exist_ok=False)
    stem = _SAFE_NAME_RE.sub("_", source.stem).strip("._") or "source"
    owned = destination / f"{stem}{ext}"
    if retained:
        _retain_prepared_input(source, owned)
    else:
        owned.write_bytes(regular_bytes(source))
        owned.chmod(0o444)
    req_file = destination / "request.json"
    req_file.write_text(json.dumps(document, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    req_file.chmod(0o444)
    return {REQUEST_FIELD: str(req_file.resolve()), INPUT_FIELD: str(owned.resolve())}


def prepare_batch_manifest(
    entries: Sequence[dict[str, Any]],
    settings: dict[str, Any] | None,
    directory: Path | str,
    *,
    allowed_roots: Sequence[Path] | None = None,
    parent_job_id: str | None = None,
    parent_workflow_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Prepare an immutable multi-structure batch work directory and manifest.

    Produces a self-contained directory containing:
    - batch_manifest.json (bms.pytorch_frustratometer.batch.v1)
    - items/<idx>_<candidate_id>/prepared_request.json (bms.pytorch_frustratometer.request.v1)
    - items/<idx>_<candidate_id>/<sanitized_filename>

    Running scripts/run_frustratometer.py --batch-manifest <dir>/batch_manifest.json writes
    standard candidate outputs under frustratometer_candidates/<candidate_id>/pytorch_frustratometer
    and candidate_receipts/receipt_<idx>_<candidate_id>.json compatible with
    read_frustratometer_result, list_published_candidates, and load_frustratometer_job_output_root.
    """
    from scripts.lib.portable_inputs import _contained
    from services.ligandmpnn_interface_publication import regular_bytes

    if not entries:
        raise ValueError("Batch manifest requires at least one structure entry")

    norm_settings = normalize_settings(settings)
    roots = [
        Path(p).resolve()
        for p in (allowed_roots if allowed_roots is not None else _default_allowed_roots())
    ]

    destination = Path(directory)
    ancestor = destination
    while not ancestor.exists() and not ancestor.is_symlink():
        ancestor = ancestor.parent
    _contained(ancestor, roots)

    staged_sources: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"Batch entry {idx} must be an object")
        raw_path = entry.get("target_pdb") or entry.get("input_path") or entry.get("structure_path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError(f"Batch entry {idx} requires target_pdb / input_path / structure_path")
        source = _contained(Path(raw_path.strip()), roots)
        ext = source.suffix.lower()
        if ext not in ALLOWED_STRUCTURE_EXTENSIONS:
            raise ValueError(
                f"Unsupported structure file extension for batch entry {idx}: {ext or '(none)'}"
            )
        data = regular_bytes(source)
        safe_filename = _sanitize_filename(source.name)

        raw_cid = entry.get("candidate_id")
        if raw_cid is not None:
            candidate_id = _SAFE_NAME_RE.sub("_", str(raw_cid)).strip("._")
        else:
            candidate_id = _SAFE_NAME_RE.sub("_", Path(safe_filename).stem).strip("._")
        if not candidate_id or candidate_id in {".", ".."} or ".." in candidate_id:
            raise ValueError(f"Invalid candidate_id for batch entry {idx}: {raw_cid!r}")
        if candidate_id in seen_ids:
            raise ValueError(f"Duplicate candidate_id in batch preparation: {candidate_id!r}")
        seen_ids.add(candidate_id)

        candidate_meta = entry.get("candidate_meta")
        if candidate_meta is not None and not isinstance(candidate_meta, dict):
            raise ValueError(f"candidate_meta for {candidate_id!r} must be an object")
        meta_copy = copy.deepcopy(candidate_meta) if isinstance(candidate_meta, dict) else {}
        meta_copy.setdefault("candidate_id", candidate_id)
        if parent_job_id:
            meta_copy.setdefault("parent_job_id", str(parent_job_id))

        staged_sources.append({
            "idx": idx,
            "candidate_id": candidate_id,
            "requested_path": str(raw_path.strip()),
            "safe_filename": safe_filename,
            "data": data,
            "sha256": hashlib.sha256(data).hexdigest(),
            "source_kind": str(entry.get("source_kind") or "cohort_batch"),
            "source_job_id": str(entry.get("source_job_id") or parent_job_id or ""),
            "source_design_id": str(entry["source_design_id"]) if entry.get("source_design_id") else None,
            "candidate_meta": meta_copy,
        })

    destination.mkdir(parents=True, exist_ok=False)
    items_root = destination / "items"
    items_root.mkdir(parents=True, exist_ok=True)

    manifest_items: list[dict[str, Any]] = []
    for item in staged_sources:
        idx = item["idx"]
        cid = item["candidate_id"]
        item_rel_dir = Path("items") / f"{idx:03d}_{cid}"
        item_abs_dir = destination / item_rel_dir
        item_abs_dir.mkdir(parents=True, exist_ok=False)

        owned = item_abs_dir / item["safe_filename"]
        owned.write_bytes(item["data"])
        owned.chmod(0o444)

        src_meta: dict[str, Any] = {
            "requested_path": item["requested_path"],
            "filename": item["safe_filename"],
            "sha256": item["sha256"],
            "size_bytes": len(item["data"]),
            "source_kind": item["source_kind"],
        }
        if item["source_job_id"]:
            src_meta["source_job_id"] = item["source_job_id"]
        if item["source_design_id"]:
            src_meta["source_design_id"] = item["source_design_id"]
        if item["candidate_meta"]:
            src_meta["metadata"] = item["candidate_meta"]

        req_doc = {
            "contract": CONTRACT,
            "settings": norm_settings,
            "source": src_meta,
        }
        req_file = item_abs_dir / "prepared_request.json"
        req_file.write_text(
            json.dumps(req_doc, sort_keys=True, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        req_file.chmod(0o444)

        manifest_items.append({
            "candidate_id": cid,
            "request_path": (item_rel_dir / "prepared_request.json").as_posix(),
            "input_path": (item_rel_dir / item["safe_filename"]).as_posix(),
            "output_root": f"frustratometer_candidates/{cid}",
            "receipt_out": f"candidate_receipts/receipt_{idx:03d}_{cid}.json",
            "candidate_meta": item["candidate_meta"],
        })

    manifest_meta: dict[str, Any] = copy.deepcopy(metadata) if isinstance(metadata, dict) else {}
    if parent_job_id:
        manifest_meta.setdefault("parent_job_id", str(parent_job_id))
    if parent_workflow_id:
        manifest_meta.setdefault("parent_workflow_id", str(parent_workflow_id))

    manifest_doc: dict[str, Any] = {
        "contract": BATCH_CONTRACT,
        "settings": norm_settings,
        "items": manifest_items,
    }
    if manifest_meta:
        manifest_doc["metadata"] = manifest_meta

    normalized_manifest = normalize_batch_manifest(manifest_doc)
    manifest_path = destination / "batch_manifest.json"
    manifest_path.write_text(
        json.dumps(normalized_manifest, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    manifest_path.chmod(0o444)

    return {
        "manifest_path": str(manifest_path.resolve()),
        "batch_dir": str(destination.resolve()),
        "manifest": normalized_manifest,
    }


def prepared_source_path(job: Job) -> Path:
    """Controller-retained source structure for a PyTorch Frustratometer job."""
    from services.ligandmpnn_interface_publication import regular_bytes

    params = job.params or {}
    if params.get(INPUT_FIELD):
        source = resolve_runtime_data_path(params[INPUT_FIELD])
        data = regular_bytes(source)
        if params.get(REQUEST_FIELD):
            request = json.loads(regular_bytes(resolve_runtime_data_path(params[REQUEST_FIELD])))
            if hashlib.sha256(data).hexdigest() != (request.get("source") or {}).get("sha256"):
                raise ValueError("Retained PyTorch Frustratometer source digest differs")
        return source
    if params.get("target_pdb"):
        return resolve_runtime_data_path(params["target_pdb"])
    raise ValueError("Retained PyTorch Frustratometer source is unavailable")


def result_contract(mode: str) -> dict[str, Any]:
    if mode not in MODES:
        raise ValueError("PyTorch Frustratometer supports mode 'analyze'")
    return {
        "native_contract_authority": "platform/api/services/frustratometer/jobs.py:read_frustratometer_result",
        "contract": CONTRACT,
        "result_contract": RESULT_CONTRACT,
        "mode": mode,
        "relative_output_dir": DIRECTORY,
        "primary_document": "run_receipt.json",
    }


def selected_assets():
    return ({"kind": "image", "relative_path": "pytorch_frustratometer.sif"},)


def read_frustratometer_result(output_root: Path | str) -> dict[str, Any]:
    """Verify native run_receipt.json and artifact containment, then return summary."""
    from services.ligandmpnn_interface_publication import regular_bytes

    root = Path(output_root).resolve()
    pkg_dir = root / DIRECTORY if (root / DIRECTORY).is_dir() else root
    receipt_path = pkg_dir / "run_receipt.json"
    receipt = json.loads(regular_bytes(receipt_path))
    if receipt.get("contract") != RESULT_CONTRACT:
        raise ValueError(f"Not a PyTorch Frustratometer publication: {receipt.get('contract')!r}")
    if receipt.get("model_id") != MODEL_ID:
        raise ValueError(f"Unexpected model_id in receipt: {receipt.get('model_id')!r}")
    req = normalize_request(receipt.get("request"))
    if req["settings"] != normalize_settings(receipt.get("settings")):
        raise ValueError("PyTorch Frustratometer receipt settings mismatch")
    artifacts = receipt.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        raise ValueError("PyTorch Frustratometer receipt has no artifacts")
    for entry in artifacts:
        rel = entry["relative_path"] if isinstance(entry, dict) else str(entry)
        path = pkg_dir / rel
        if Path(rel).is_absolute() or not path.resolve().is_relative_to(pkg_dir):
            raise ValueError("Native artifact escapes publication")
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Listed native artifact missing: {rel}")
    summary = read_summary(pkg_dir)
    return {"receipt": receipt, "summary": summary}


def _verify_job_publication(job: Job, root: Path) -> dict[str, Any]:
    from services.ligandmpnn_interface_publication import regular_bytes

    if (job.model_id, job.mode) != (MODEL_ID, MODE):
        raise ValueError("Native publication differs from Job model/mode")
    doc = read_frustratometer_result(root / DIRECTORY)
    receipt = doc["receipt"]
    expected = prepare_frustratometer_request(job.mode, job.params or {})
    if normalize_settings(receipt["settings"]) != expected["settings"]:
        raise ValueError("Native result settings differ from Job science")
    params = job.params or {}
    for field in (REQUEST_FIELD, INPUT_FIELD):
        if not params.get(field):
            continue
        try:
            data = regular_bytes(resolve_runtime_data_path(params[field]))
        except (OSError, ValueError):
            continue
        if field == REQUEST_FIELD:
            retained_req = normalize_request(json.loads(data))
            if retained_req["settings"] != normalize_settings(receipt["settings"]):
                raise ValueError("Native result differs from retained request")
        else:
            expected_sha = (receipt.get("source") or {}).get("sha256")
            if expected_sha and hashlib.sha256(data).hexdigest() != expected_sha:
                raise ValueError("Native result differs from retained source")
    return doc


async def publish_native_results(job: Job, root: Path | str, session: AsyncSession) -> int:
    from services.caliby_native_publication import native_artifacts, native_files, publication_root

    pub_root = publication_root(job, root)
    files = native_files(pub_root, DIRECTORY)
    _verify_job_publication(job, pub_root)
    await native_artifacts(job, pub_root, DIRECTORY, files, session, publish=True)
    return 0


async def read_published_native_results(job: Job, session: AsyncSession) -> dict[str, Any]:
    from services.caliby_native_publication import native_artifacts, native_files, publication_root

    pub_root = publication_root(job)
    files = native_files(pub_root, DIRECTORY)
    await native_artifacts(job, pub_root, DIRECTORY, files, session)
    return _verify_job_publication(job, pub_root)


def inspect_structure_bytes(payload: bytes, filename: str) -> dict[str, Any]:
    if not payload:
        raise ValueError("Uploaded structure file is empty")
    if len(payload) > MAX_UPLOAD_BYTES:
        raise ValueError(f"Structure exceeds maximum upload size of {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB")
    safe_name = _sanitize_filename(filename)
    fmt = _structure_format(safe_name)
    sha256 = hashlib.sha256(payload).hexdigest()

    from services.structure_utils import load_structure
    import biotite.structure as struc

    ext = Path(safe_name).suffix.lower()
    with tempfile.NamedTemporaryFile(suffix=ext, delete=True) as tmp:
        tmp.write(payload)
        tmp.flush()
        atom_array = load_structure(Path(tmp.name))
    aa_mask = struc.filter_amino_acids(atom_array)
    protein = atom_array[aa_mask]
    if len(protein) == 0:
        raise ValueError("Structure contains no standard amino acid residues")
    chains: list[str] = []
    chain_residue_counts: dict[str, int] = {}
    starts = struc.get_residue_starts(protein)
    for idx in starts:
        ch = str(protein.chain_id[idx]).strip() or "A"
        if ch not in chain_residue_counts:
            chains.append(ch)
            chain_residue_counts[ch] = 0
        chain_residue_counts[ch] += 1
    return {
        "filename": safe_name,
        "format": fmt,
        "sha256": sha256,
        "size_bytes": len(payload),
        "chains": chains,
        "residue_count": int(len(starts)),
        "chain_residue_counts": chain_residue_counts,
    }


def _resolve_owned_structure_path(path_str: str) -> Path:
    raw_text = str(path_str or "").strip()
    if not raw_text or "\x00" in raw_text:
        raise ValueError("Structure path is required")
    raw = Path(raw_text).expanduser()
    if raw.is_absolute():
        return resolve_runtime_data_path(raw)
    if ".." in raw.parts:
        raise ValueError(f"Relative structure path must not traverse parents: {path_str}")
    data_candidate = get_data_root() / raw
    if data_candidate.exists() or data_candidate.is_symlink():
        return data_candidate
    allowed_map = get_allowed_roots()
    if raw.parts and raw.parts[0] in allowed_map:
        return allowed_map[raw.parts[0]] / Path(*raw.parts[1:])
    return data_candidate


def inspect_owned_structure(path_str: str) -> dict[str, Any]:
    from scripts.lib.portable_inputs import _contained
    from services.ligandmpnn_interface_publication import regular_bytes

    roots = [Path(p).resolve() for p in _default_allowed_roots()]
    resolved = _contained(_resolve_owned_structure_path(path_str), roots)
    payload = regular_bytes(resolved)
    info = inspect_structure_bytes(payload, resolved.name)
    info["path"] = str(resolved)
    return info


def stage_uploaded_structure(filename: str, payload: bytes) -> tuple[Path, dict[str, Any]]:
    info = inspect_structure_bytes(payload, filename)
    stage_dir = get_inputs_dir() / "frustratometer-uploads" / str(uuid.uuid4())
    stage_dir.mkdir(parents=True, exist_ok=False)
    dest = stage_dir / info["filename"]
    dest.write_bytes(payload)
    dest.chmod(0o444)
    info["path"] = str(dest.resolve())
    return dest.resolve(), info


async def submit_standalone_analysis(
    session: AsyncSession,
    background_tasks: BackgroundTasks,
    *,
    target_pdb: str,
    settings: dict[str, Any] | None = None,
    job_name: str | None = None,
    execution_target_id: str | None = None,
    launch_context_id: str | None = None,
    source_kind: str = 'owned',
    parent_frustratometer_job_id: str | None = None,
    source_job_id: str | None = None,
    source_design_id: str | None = None,
    source_metadata: dict[str, Any] | None = None,
    experiment_session: AsyncSession | None = None,
    idempotency_key: str | None = None,
):
    from services.job_requests import normalize_job_request
    from services.job_submission import (
        _require_prepared_remote_review,
        submit_job,
        submit_selected_child_jobs,
    )

    norm = normalize_settings(settings)
    params: dict[str, Any] = {'target_pdb': str(target_pdb), **norm, 'source_kind': source_kind}
    if parent_frustratometer_job_id:
        params['parent_frustratometer_job_id'] = str(parent_frustratometer_job_id)
    if source_job_id:
        params['source_job_id'] = str(source_job_id)
    if source_design_id:
        params['source_design_id'] = str(source_design_id)
    if source_metadata:
        params['source_metadata'] = copy.deepcopy(source_metadata)

    target_id = str(execution_target_id or '').strip() or None
    job_create = normalize_job_request(JobCreate(
        name=(job_name or f'Frustratometer: {Path(target_pdb).stem}')[:255],
        model_id=MODEL_ID,
        mode=MODE,
        params=params,
        execution_target_id=target_id,
        launch_context_id=launch_context_id,
    ))
    if target_id is not None:
        prepared = get_inputs_dir() / 'frustratometer-analysis' / str(uuid.uuid4())
        job_create.params.update(await asyncio.to_thread(
            prepare_for_job,
            MODE,
            job_create.params,
            prepared,
            allowed_roots=_default_allowed_roots(),
        ))
    if target_id is not None or launch_context_id is not None:
        response_context = {
            'model_id': MODEL_ID,
            'mode': MODE,
            'source_kind': source_kind,
            'source_job_id': source_job_id,
            'source_design_id': source_design_id,
        }
        if experiment_session is not None:
            launched = await submit_selected_child_jobs(
                [job_create],
                background_tasks,
                session,
                experiment_session,
                destination_launch_context_id=launch_context_id,
                idempotency_key=idempotency_key or str(uuid.uuid4()),
                response_context=response_context,
            )
            return launched[0]
        if target_id is not None:
            _require_prepared_remote_review(job_create, response_context)

    return await submit_job(
        job_create,
        background_tasks,
        session,
        experiment_session=experiment_session,
    )


async def submit_uploaded_analysis(
    session: AsyncSession,
    background_tasks: BackgroundTasks,
    *,
    filename: str,
    payload: bytes,
    settings: dict[str, Any] | None = None,
    job_name: str | None = None,
    execution_target_id: str | None = None,
    launch_context_id: str | None = None,
    experiment_session: AsyncSession | None = None,
):
    staged, info = stage_uploaded_structure(filename, payload)
    return await submit_standalone_analysis(
        session,
        background_tasks,
        target_pdb=str(staged),
        settings=settings,
        job_name=job_name or f"Frustratometer: {Path(info['filename']).stem}",
        execution_target_id=execution_target_id,
        launch_context_id=launch_context_id,
        source_kind="upload",
        source_metadata={"upload_filename": info["filename"], "upload_sha256": info["sha256"]},
        experiment_session=experiment_session,
    )


def _extract_receipt_settings(output_root: Path) -> dict[str, Any]:
    pkg_dir = output_root / DIRECTORY if (output_root / DIRECTORY).is_dir() else output_root
    receipt_path = pkg_dir / "run_receipt.json"
    if not receipt_path.is_file() or receipt_path.is_symlink():
        return {}
    try:
        receipt_doc = json.loads(receipt_path.read_bytes())
        if isinstance(receipt_doc, dict) and isinstance(receipt_doc.get("settings"), dict):
            return normalize_settings(receipt_doc["settings"])
    except (OSError, ValueError, TypeError):
        return {}
    return {}


def _extract_job_frustratometer_settings(job: Job) -> dict[str, Any]:
    raw_params = dict(job.params or {})
    try:
        if raw_params.get("target_pdb"):
            sci = science_params(MODE, raw_params)
            return {k: v for k, v in sci.items() if k != "target_pdb"}
        nested = raw_params.get("frustratometer_settings")
        if nested is None:
            nested = raw_params.get("frustration_settings")
        flat = {k: v for k, v in raw_params.items() if k in SCIENCE_FIELDS and k != "target_pdb"}
        merged = {**(nested if isinstance(nested, dict) else {}), **flat}
        return normalize_settings(merged) if merged else {}
    except ValueError:
        return {}


def _merge_reanalyze_settings(base: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(base)
    if not override:
        return merged
    merged.update(override)
    if "modes" in override:
        raw_modes = override["modes"]
        if isinstance(raw_modes, str):
            mode_set = {m.strip().lower() for m in raw_modes.split(",") if m.strip()}
        elif isinstance(raw_modes, (list, tuple)):
            mode_set = {str(m).strip().lower() for m in raw_modes if isinstance(m, str)}
        else:
            mode_set = set()
        if "singleresidue_scan" not in override and "singleresidue" not in mode_set:
            merged["singleresidue_scan"] = False
        if "mutational_contact_scan" not in override and "mutational" not in mode_set:
            merged["mutational_contact_scan"] = False
    return merged


async def reanalyze_job(
    session: AsyncSession,
    background_tasks: BackgroundTasks,
    *,
    parent_job_id: str,
    candidate_id: str | None = None,
    settings: dict[str, Any] | None = None,
    job_name: str | None = None,
    execution_target_id: str | None = None,
    launch_context_id: str | None = None,
    experiment_session: AsyncSession | None = None,
):
    cleaned_cid = str(candidate_id).strip() if candidate_id is not None else None
    if cleaned_cid == "":
        cleaned_cid = None

    if cleaned_cid is not None:
        parent_job = await session.get(Job, parent_job_id)
        resolved_job, output_root = await load_frustratometer_job_output_root(session, parent_job_id, cleaned_cid)
        try:
            source = resolve_structure_path(output_root)
        except FrustratometerReadError as exc:
            raise HTTPException(404, str(exc)) from exc
        merged_settings = _extract_receipt_settings(output_root)
        if not merged_settings and resolved_job.model_id == MODEL_ID:
            merged_settings = _extract_job_frustratometer_settings(resolved_job)
        merged_settings = _merge_reanalyze_settings(merged_settings, settings)
        base_name = (parent_job.name if parent_job is not None else resolved_job.name) or str(parent_job_id)
        source_meta: dict[str, Any] = {
            "reanalysis_of_job_id": str(parent_job_id),
            "reanalysis_of_candidate_id": cleaned_cid,
        }
        parent_frustra_id: str | None = None
        source_job_id: str | None = str(parent_job_id)
        source_design_id: str | None = None
        if resolved_job.model_id == MODEL_ID:
            parent_frustra_id = str(resolved_job.id)
            if str(resolved_job.id) != str(parent_job_id):
                source_meta["reanalysis_of_child_job_id"] = str(resolved_job.id)
            resolved_params = resolved_job.params or {}
            if resolved_params.get("source_job_id"):
                source_job_id = str(resolved_params["source_job_id"])
            if resolved_params.get("source_design_id"):
                source_design_id = str(resolved_params["source_design_id"])
        return await submit_standalone_analysis(
            session,
            background_tasks,
            target_pdb=str(source),
            settings=merged_settings,
            job_name=job_name or f"{base_name} ({cleaned_cid} reanalysis)",
            execution_target_id=execution_target_id,
            launch_context_id=launch_context_id,
            source_kind="reanalysis",
            parent_frustratometer_job_id=parent_frustra_id,
            source_job_id=source_job_id,
            source_design_id=source_design_id,
            source_metadata=source_meta,
            experiment_session=experiment_session,
        )

    parent = await session.get(Job, parent_job_id)
    if parent is None or parent.model_id != MODEL_ID:
        raise HTTPException(404, "Parent PyTorch Frustratometer job not found")
    fallback_root: Path | None = None
    try:
        source = prepared_source_path(parent)
    except ValueError:
        _j, fallback_root = await load_frustratometer_job_output_root(session, parent_job_id, None)
        try:
            source = resolve_structure_path(fallback_root)
        except FrustratometerReadError as exc:
            raise HTTPException(404, str(exc)) from exc
    merged_settings = _extract_job_frustratometer_settings(parent)
    if not merged_settings and fallback_root is not None:
        merged_settings = _extract_receipt_settings(fallback_root)
    merged_settings = _merge_reanalyze_settings(merged_settings, settings)
    return await submit_standalone_analysis(
        session,
        background_tasks,
        target_pdb=str(source),
        settings=merged_settings,
        job_name=job_name or f"{parent.name} (reanalysis)",
        execution_target_id=execution_target_id,
        launch_context_id=launch_context_id,
        source_kind="reanalysis",
        parent_frustratometer_job_id=parent.id,
        source_job_id=(parent.params or {}).get("source_job_id"),
        source_design_id=(parent.params or {}).get("source_design_id"),
        source_metadata={"reanalysis_of_job_id": parent.id},
        experiment_session=experiment_session,
    )


async def handoff_candidate(
    session: AsyncSession,
    background_tasks: BackgroundTasks,
    *,
    source_job_id: str | None = None,
    design_id: str | None = None,
    structure_path: str | None = None,
    upload_filename: str | None = None,
    upload_payload: bytes | None = None,
    settings: dict[str, Any] | None = None,
    job_name: str | None = None,
    execution_target_id: str | None = None,
    launch_context_id: str | None = None,
    source_metadata: dict[str, Any] | None = None,
    experiment_session: AsyncSession | None = None,
):
    resolved_path: str | None = None
    resolved_job_id = source_job_id
    resolved_design_id = design_id
    extra_meta = dict(source_metadata or {})

    if design_id:
        design = await session.get(Design, design_id)
        if design is None:
            raise HTTPException(404, f"Design not found: {design_id}")
        if source_job_id is not None and str(design.job_id) != str(source_job_id):
            raise HTTPException(422, "Selected Design does not belong to the source Job")
        if not design.pdb_path:
            raise HTTPException(422, f"Design {design_id} has no structure path")
        resolved_path = str(resolve_runtime_data_path(design.pdb_path))
        resolved_job_id = str(design.job_id)
        extra_meta["design_name"] = design.name
    elif structure_path:
        info = inspect_owned_structure(structure_path)
        resolved_path = info["path"]
    elif upload_payload is not None:
        staged, info = stage_uploaded_structure(upload_filename or "candidate.pdb", upload_payload)
        resolved_path = str(staged)
        extra_meta.setdefault("upload_sha256", info["sha256"])
    else:
        raise HTTPException(422, "Candidate handoff requires design_id, structure_path, or uploaded structure")

    return await submit_standalone_analysis(
        session,
        background_tasks,
        target_pdb=resolved_path,
        settings=settings,
        job_name=job_name or f"Frustratometer: {Path(resolved_path).stem}",
        execution_target_id=execution_target_id,
        launch_context_id=launch_context_id,
        source_kind="candidate_handoff",
        source_job_id=resolved_job_id,
        source_design_id=resolved_design_id,
        source_metadata=extra_meta,
        experiment_session=experiment_session,
    )


def _heavy_atoms_only(payload: bytes) -> bytes:
    kept = []
    for line in payload.decode('utf-8', 'replace').splitlines():
        if line.startswith(('ATOM', 'HETATM')) and line[76:78].strip().upper() in {'H', 'D'}:
            continue
        kept.append(line)
    return (chr(10).join(kept) + chr(10)).encode('utf-8')


def _stage_loop_candidate_copy(source_job_id: str, filename: str, payload: bytes) -> tuple[Path, str, str]:
    orig_sha = hashlib.sha256(payload).hexdigest()
    safe_name = Path(filename).name
    is_pdb = safe_name.lower().endswith(('.pdb', '.ent'))
    copied_bytes = _heavy_atoms_only(payload) if is_pdb else payload
    copied_sha = hashlib.sha256(copied_bytes).hexdigest()
    dest_dir = get_inputs_dir() / 'frustratometer-loop-candidates' / str(source_job_id) / str(uuid.uuid4())
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / safe_name
    dest.write_bytes(copied_bytes)
    return dest.resolve(), orig_sha, copied_sha


async def analyze_loop_candidates(
    session: AsyncSession,
    background_tasks: BackgroundTasks,
    *,
    source_job_id: str,
    design_ids: Sequence[str] = (),
    names: Sequence[str] = (),
    settings: dict[str, Any] | None = None,
    job_name_prefix: str | None = None,
    execution_target_id: str | None = None,
    launch_context_id: str | None = None,
    idempotency_key: str | None = None,
    experiment_session: AsyncSession | None = None,
) -> list[Any]:
    from scripts.lib.portable_inputs import _contained
    from services.job_requests import normalize_job_request
    from services.job_submission import (
        _require_prepared_remote_review,
        submit_job,
        submit_selected_child_jobs,
    )
    from services.ligandmpnn_interface_publication import regular_bytes

    source_job = await session.get(Job, source_job_id)
    if source_job is None:
        raise HTTPException(404, f'Source job not found: {source_job_id}')

    cleaned_ids = [str(did or '').strip() for did in design_ids]
    cleaned_names = [str(nm or '').strip() for nm in names]
    if not cleaned_ids and not cleaned_names:
        raise HTTPException(422, 'Select at least one Design ID or review candidate to analyze')

    designs_result = await session.execute(select(Design).where(Design.job_id == source_job.id))
    job_designs = list(designs_result.scalars().all())
    designs_by_id = {str(d.id): d for d in job_designs}

    roots = [Path(p).resolve() for p in _default_allowed_roots()]
    norm_settings = normalize_settings(settings)
    target_id = str(execution_target_id or '').strip() or None
    lineage_root = str(source_job.lineage_root_job_id or source_job.id)
    prefix = job_name_prefix or f'Frustratometer ({source_job.name})'
    requests: list[JobCreate] = []

    resolved_items: list[tuple[Path, Design | None, bytes]] = []
    if cleaned_ids:
        if any(not did for did in cleaned_ids):
            raise HTTPException(422, 'Select at least one Design ID to analyze')
        if len(set(cleaned_ids)) != len(cleaned_ids):
            raise HTTPException(422, 'Duplicate Design IDs in loop-candidate selection')
        for did in cleaned_ids:
            design = designs_by_id.get(did)
            if design is None:
                raise HTTPException(404, f'Design {did} does not belong to parent Job {source_job.id}')
            if not design.pdb_path:
                raise HTTPException(422, f'Design {did} has no structure file')
            resolved_path = _contained(resolve_runtime_data_path(design.pdb_path), roots)
            payload = regular_bytes(resolved_path)
            resolved_items.append((resolved_path, design, payload))
    else:
        if any(not nm for nm in cleaned_names) or len(set(cleaned_names)) != len(cleaned_names):
            raise HTTPException(422, 'Invalid or duplicate candidate names in loop-candidate selection')
        from services.stage_review import resolve_output_dir, resolve_review_path
        out_root = resolve_output_dir(source_job.output_dir)
        review = (out_root / 'validation' / 'review_candidates').resolve() if out_root else None
        if (review is None or not review.is_dir()) and out_root is not None:
            gate = resolve_review_path((getattr(source_job, 'awaiting_payload', None) or {}).get('candidate_dir'), source_job.output_dir)
            if gate is not None and gate.is_dir():
                review = gate.resolve()
        if review is None or not review.is_dir():
            raise HTTPException(409, 'loop job has no review candidates yet')
        for nm in cleaned_names:
            cand_name = Path(nm).name
            cand_path = (review / cand_name).resolve()
            if cand_path.parent != review or not cand_path.is_file() or not cand_name.lower().endswith(('.pdb', '.ent', '.cif', '.mmcif')):
                raise HTTPException(422, f'candidate not found: {cand_name}')
            payload = regular_bytes(cand_path)
            matches = []
            for design in job_designs:
                if not design.pdb_path:
                    continue
                dp = resolve_runtime_data_path(design.pdb_path)
                if dp.resolve() == cand_path:
                    matches.append(design)
                elif dp.name == cand_path.name or design.name == cand_path.stem:
                    try:
                        if regular_bytes(dp) == payload:
                            matches.append(design)
                    except OSError:
                        pass
            matched = matches[0] if len(matches) == 1 else None
            resolved_items.append((cand_path, matched, payload))

    for ordinal, (orig_path, design, payload) in enumerate(resolved_items):
        staged_copy, orig_sha, copied_sha = await asyncio.to_thread(
            _stage_loop_candidate_copy, str(source_job.id), orig_path.name, payload,
        )
        params: dict[str, Any] = {
            'target_pdb': str(staged_copy),
            **norm_settings,
            'source_kind': 'loop_candidate',
            'source_job_id': str(source_job.id),
            'source_stage_job_id': str(design.job_id) if design is not None else str(source_job.id),
            'selection_source_job_id': str(source_job.id),
            'selection_source_type': 'selected_designs' if design is not None else 'resequence_loop_candidate',
            'lineage_root_job_id': lineage_root,
            'iteration_source_root_job_id': lineage_root,
            'iteration_source_job_id': str(source_job.id),
            'iteration_source_design_ids': [str(design.id)] if design is not None else [],
            'source_selection_count': 1,
            'source_pdb_path': str(orig_path),
            'source_metadata': {
                'design_name': design.name if design is not None else None,
                'candidate_filename': orig_path.name,
                'original_source_sha256': orig_sha,
                'copied_source_sha256': copied_sha,
                'selection_ordinal': ordinal,
            },
        }
        if design is not None:
            params['source_design_id'] = str(design.id)
        label = (design.name if design is not None else None) or orig_path.stem
        req = normalize_job_request(JobCreate(
            name=f'{prefix}: {label}'[:255],
            model_id=MODEL_ID,
            mode=MODE,
            params=params,
            execution_target_id=target_id,
            launch_context_id=launch_context_id,
        ))
        if target_id is not None:
            prepared = get_inputs_dir() / 'frustratometer-analysis' / str(uuid.uuid4())
            req.params.update(await asyncio.to_thread(
                prepare_for_job,
                MODE,
                req.params,
                prepared,
                allowed_roots=[*roots, get_inputs_dir().resolve()],
            ))
        requests.append(req)

    response_context = {
        'source_job_id': str(source_job.id),
        'loop_job_id': str(source_job.id),
        'root_job_id': lineage_root,
        'selected_design_ids': cleaned_ids,
        'selected_design_count': len(resolved_items),
        'candidates': [orig_path.name for orig_path, _, _ in resolved_items],
    }
    if experiment_session is not None and (target_id is not None or launch_context_id is not None):
        return await submit_selected_child_jobs(
            requests,
            background_tasks,
            session,
            experiment_session,
            destination_launch_context_id=launch_context_id,
            idempotency_key=idempotency_key or str(uuid.uuid4()),
            response_context=response_context,
        )
    if target_id is not None:
        if len(requests) == 1:
            _require_prepared_remote_review(requests[0], response_context)
        raise HTTPException(
            409,
            {
                'code': 'remote_prepared_job_review_required',
                'job_requests': [item.model_dump(mode='json') for item in requests],
                'response_context': response_context,
            },
        )
    responses = [
        await submit_job(
            item,
            background_tasks,
            session,
            _commit=False,
            _preallocated_job_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"bms:frustratometer:selected:{source_job.id}:{idx}:{uuid.uuid4().hex}")),
        )
        for idx, item in enumerate(requests)
    ]
    await session.commit()
    return responses


def _published_root(job: Job) -> Path:
    from services.caliby_native_publication import publication_root
    try:
        return publication_root(job)
    except (ValueError, OSError, TypeError) as exc:
        raise HTTPException(409, "Frustratometer publication is unavailable") from exc


def _parent_candidates(job: Job) -> tuple[Path, list[dict]]:
    root = _published_root(job)
    path = root / "frustratometer_parent_receipt.json"
    if path.is_symlink() or not path.is_file():
        raise HTTPException(404, "No published frustration analysis for this workflow")
    try:
        receipt = json.loads(path.read_bytes())
        if (not isinstance(receipt, dict) or receipt.get("schema_name") != "bms_frustratometer_parent_receipt"
                or receipt.get("model_id") != MODEL_ID or receipt.get("parent_job_id") != str(job.id)):
            raise ValueError("wrong parent receipt")
        rows = receipt["candidates"]
        if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get("candidate_id"), str) for row in rows):
            raise ValueError("invalid candidate list")
    except (ValueError, KeyError, OSError) as exc:
        raise HTTPException(409, "Invalid Frustratometer parent receipt") from exc
    return root, rows


async def list_published_candidates(session: AsyncSession, job_id: str) -> dict:
    job = await session.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Parent Job not found")
    _, rows = _parent_candidates(job)
    return {"job_id": job.id, "candidates": [
        {key: row.get(key) for key in ("candidate_id", "status", "source_filename")} for row in rows
    ]}


async def load_frustratometer_job_output_root(session: AsyncSession, job_id: str, candidate_id: str | None = None) -> tuple[Job, Path]:
    job = await session.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    if candidate_id is None:
        if job.model_id != MODEL_ID:
            raise HTTPException(404, "Select a published candidate from this workflow")
        return job, _published_root(job)
    root, rows = _parent_candidates(job)
    matches = [row for row in rows if row["candidate_id"] == candidate_id]
    if len(matches) != 1 or matches[0].get("status") != "completed":
        raise HTTPException(404, "Completed candidate not found")
    row = matches[0]
    if row.get("execution_mode") == "local":
        child_id = row.get("child_job_id")
        child = await session.get(Job, child_id) if isinstance(child_id, str) else None
        if child is not None:
            if child.parent_job_id != job.id or child.model_id != MODEL_ID:
                raise HTTPException(404, "Candidate child Job not found")
            return child, _published_root(child)
        if isinstance(child_id, str) and child_id.startswith("component:"):
            if (
                "/" in child_id
                or "\\" in child_id
                or ".." in child_id
                or not _COMPONENT_CHILD_ID_RE.fullmatch(child_id)
            ):
                raise HTTPException(404, "Candidate child Job not found")
            component_token = child_id.replace(":", "-")
            if Path(component_token).name != component_token or component_token in ("", ".", ".."):
                raise HTTPException(404, "Candidate child Job not found")
            components_root = root / "components"
            component_root = components_root / component_token
            directory = component_root / DIRECTORY
            resolved_components = root.resolve() / "components"
            expected = resolved_components / component_token / DIRECTORY
            receipt_path = directory / "run_receipt.json"
            if (
                components_root.is_symlink()
                or component_root.is_symlink()
                or directory.is_symlink()
                or not directory.is_dir()
                or directory.resolve() != expected
                or not directory.resolve().is_relative_to(resolved_components)
                or receipt_path.is_symlink()
                or not receipt_path.is_file()
            ):
                raise HTTPException(404, "Candidate child Job not found")
            return job, directory
        raise HTTPException(404, "Candidate child Job not found")
    if (row.get("execution_mode") != "remote" or Path(candidate_id).name != candidate_id
            or candidate_id in ("", ".", "..")):
        raise HTTPException(404, "Candidate publication not found")
    relative = Path("frustratometer_candidates") / candidate_id / DIRECTORY
    directory = root / relative
    if (row.get("relative_output_dir") != relative.as_posix() or directory.resolve() != root.resolve() / relative
            or not (directory / "run_receipt.json").is_file()):
        raise HTTPException(404, "Candidate publication not found")
    return job, directory


async def resolve_job_structure_file(session: AsyncSession, job_id: str, candidate_id: str | None = None) -> tuple[Job, Path]:
    job, root = await load_frustratometer_job_output_root(session, job_id, candidate_id)
    try:
        return job, resolve_structure_path(root)
    except FrustratometerReadError as exc:
        raise HTTPException(404, str(exc)) from exc


async def resolve_job_artifact_file(session: AsyncSession, job_id: str, relative_path: str, candidate_id: str | None = None) -> tuple[Job, Path]:
    job, root = await load_frustratometer_job_output_root(session, job_id, candidate_id)
    try:
        return job, resolve_native_artifact_path(root, relative_path)
    except FrustratometerReadError as exc:
        raise HTTPException(404, str(exc)) from exc

def read_owned_structure_bytes(path: str | Path, *, label: str = "Structure file") -> bytes:
    resolved = Path(path).resolve()
    if resolved.suffix.lower() not in ALLOWED_STRUCTURE_EXTENSIONS:
        raise ValueError(f"{label} must be .pdb, .cif, .mmcif, or .ent")
    if resolved.is_symlink() or not resolved.is_file():
        raise ValueError(f"{label} not found: {resolved}")
    data = resolved.read_bytes()
    if not data or len(data) > MAX_UPLOAD_BYTES:
        raise ValueError(f"{label} size is invalid ({len(data)} bytes)")
    return data


async def submit_selected_binder_frustratometer(
    session: AsyncSession,
    experiment_session: AsyncSession | None,
    background_tasks: BackgroundTasks,
    *,
    source_job: Job,
    root_job: Job,
    designs: Sequence[Design],
    candidate_documents: dict[str, Any] | None = None,
    native_sources: Sequence[tuple[Path, dict[str, Any]]] = (),
    settings: dict[str, Any] | None = None,
    execution_target_id: str | None = None,
    launch_context_id: str | None = None,
    idempotency_key: str | None = None,
):
    """Launch one independent PyTorch Frustratometer Job per selected binder Design or native source."""
    from services.job_requests import normalize_job_request
    from services.job_submission import _require_prepared_remote_review, submit_job, submit_selected_child_jobs
    from scripts.lib.portable_inputs import _contained
    from services.caliby_native_publication import regular_bytes

    roots = [Path(p).resolve() for p in _default_allowed_roots()]
    norm_settings = normalize_settings(settings)
    target_id = str(execution_target_id or "").strip() or None
    docs_by_id = candidate_documents or {}
    requests: list[JobCreate] = []
    ordinal = 0

    for design in designs:
        doc_path = None
        doc_entry = docs_by_id.get(str(design.id))
        if isinstance(doc_entry, tuple) and doc_entry:
            doc_path = doc_entry[0]
        elif isinstance(doc_entry, (str, Path)):
            doc_path = doc_entry
        raw_path = doc_path or design.pdb_path
        if not raw_path:
            raise ValueError(f"Design {design.id} has no structure file")
        resolved_path = _contained(resolve_runtime_data_path(str(raw_path)), roots)
        payload = regular_bytes(resolved_path)
        staged_copy, orig_sha, copied_sha = await asyncio.to_thread(
            _stage_loop_candidate_copy, str(source_job.id), resolved_path.name, payload,
        )
        params: dict[str, Any] = {
            "target_pdb": str(staged_copy),
            **norm_settings,
            "source_kind": "binder_selected",
            "source_job_id": str(source_job.id),
            "source_design_id": str(design.id),
            "source_stage_job_id": str(design.job_id),
            "selection_source_job_id": str(source_job.id),
            "selection_source_type": "binder_selected_design",
            "lineage_root_job_id": str(root_job.id),
            "iteration_source_root_job_id": str(root_job.id),
            "iteration_source_job_id": str(source_job.id),
            "iteration_source_design_ids": [str(design.id)],
            "source_selection_count": 1,
            "source_pdb_path": str(resolved_path),
            "source_metadata": {
                "design_name": design.name,
                "candidate_filename": resolved_path.name,
                "original_source_sha256": orig_sha,
                "copied_source_sha256": copied_sha,
                "selection_ordinal": ordinal,
                "parent_design_id": str(design.id),
            },
        }
        label = design.name or resolved_path.stem
        if len(designs) > 1:
            label = f"{label} ({str(design.id)[:8]})"
        req = normalize_job_request(JobCreate(
            name=f"Frustratometer ({source_job.name}): {label}"[:255],
            model_id=MODEL_ID,
            mode=MODE,
            params=params,
            execution_target_id=target_id,
            launch_context_id=launch_context_id,
        ))
        if target_id is not None:
            prepared = get_inputs_dir() / "frustratometer-analysis" / str(uuid.uuid4())
            req.params.update(await asyncio.to_thread(
                prepare_for_job, MODE, req.params, prepared,
                allowed_roots=[*roots, get_inputs_dir().resolve()],
            ))
        requests.append(req)
        ordinal += 1

    for native_path, identity in native_sources:
        payload = read_owned_structure_bytes(native_path, label="Selected native structure")
        digest = hashlib.sha256(payload).hexdigest()
        if identity.get("artifact_sha256") and digest != identity["artifact_sha256"]:
            raise ValueError("Selected native bytes changed")
        staged_copy, orig_sha, copied_sha = await asyncio.to_thread(
            _stage_loop_candidate_copy, str(source_job.id), Path(native_path).name, payload,
        )
        artifact_id = str(identity.get("artifact_id") or Path(native_path).stem)
        params = {
            "target_pdb": str(staged_copy),
            **norm_settings,
            "source_kind": "binder_selected_native",
            "source_job_id": str(identity.get("owner_job_id") or source_job.id),
            "selection_source_job_id": str(source_job.id),
            "selection_source_type": "binder_selected_native",
            "lineage_root_job_id": str(root_job.id),
            "iteration_source_root_job_id": str(root_job.id),
            "iteration_source_job_id": str(source_job.id),
            "source_selection_count": 1,
            "source_pdb_path": str(native_path),
            "source_metadata": {
                "candidate_id": artifact_id,
                "selected_document": identity,
                "candidate_filename": Path(native_path).name,
                "original_source_sha256": orig_sha,
                "copied_source_sha256": copied_sha,
                "selection_ordinal": ordinal,
            },
        }
        req = normalize_job_request(JobCreate(
            name=f"Frustratometer ({source_job.name}): {artifact_id}"[:255],
            model_id=MODEL_ID,
            mode=MODE,
            params=params,
            execution_target_id=target_id,
            launch_context_id=launch_context_id,
        ))
        if target_id is not None:
            prepared = get_inputs_dir() / "frustratometer-analysis" / str(uuid.uuid4())
            req.params.update(await asyncio.to_thread(
                prepare_for_job, MODE, req.params, prepared,
                allowed_roots=[*roots, get_inputs_dir().resolve()],
            ))
        requests.append(req)
        ordinal += 1

    if not requests:
        raise HTTPException(422, "Select at least one Design or native source")

    response_context = {
        "source_job_id": str(source_job.id),
        "root_job_id": str(root_job.id),
        "operation": MODEL_ID,
        "selected_design_count": len(designs),
        "selected_native_count": len(native_sources),
    }
    if experiment_session is not None and (target_id is not None or launch_context_id is not None):
        return await submit_selected_child_jobs(
            requests,
            background_tasks,
            session,
            experiment_session,
            destination_launch_context_id=launch_context_id,
            idempotency_key=idempotency_key or str(uuid.uuid4()),
            response_context=response_context,
        )
    if target_id is not None:
        if len(requests) == 1:
            _require_prepared_remote_review(requests[0], response_context)
        raise HTTPException(
            409,
            {
                "code": "remote_prepared_job_review_required",
                "job_requests": [item.model_dump(mode="json") for item in requests],
                "response_context": response_context,
            },
        )
    responses = [await submit_job(item, background_tasks, session, _commit=False) for item in requests]
    await session.commit()
    return responses
