"""Controller-side BioEmu2 ensemble MDS and clustering via BioModStack Stats Toolkit."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re
from typing import Any, Mapping, Sequence
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import AnalysisRun, ConformationalMappingRequest, Job
from services.stats_toolkit_client import (
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitError,
    StatsToolkitUnavailableError,
    get_stats_toolkit_client,
)
from .bioemu2_contract import BIOEMU2_BACKEND, BIOEMU2_PAIRWISE_RMSD_FILENAME
from .confornets_mds import canonicalize_mds_2d, validate_distance_matrix
from .contracts import canonical_sha256
from .persistence import persist_bioemu2_mds_record

BIOEMU2_MDS_SCHEMA_NAME = "cm_bioemu2_mds"
BIOEMU2_MDS_SCHEMA_VERSION = 1
BIOEMU2_MDS_RECORD_TYPE = "bioemu2_mds"
BIOEMU2_MDS_RECORD_KEY = "cm_bioemu2_mds_v1"
BIOEMU2_MDS_ANALYSIS_TYPE = "bioemu2_ensemble_mds"
BIOEMU2_MDS_ARTIFACT_FILENAME = "cm_bioemu2_mds_v1.json"
BIOEMU2_MDS_MIN_CANDIDATES = 3
BIOEMU2_MDS_MAX_CANDIDATES = 1000

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _is_safe_relative_posix_path(rel: str) -> bool:
    if not isinstance(rel, str) or not rel or "\\" in rel:
        return False
    posix = PurePosixPath(rel)
    return (
        not posix.is_absolute()
        and posix.as_posix() == rel
        and not any(part in {"", ".", ".."} for part in posix.parts)
    )


def _resolve_contained_regular_file(result_root: Path, relative_path: str) -> Path:
    if not _is_safe_relative_posix_path(relative_path):
        raise ValueError(f"manifest relative_path is unsafe: {relative_path!r}")
    root_resolved = result_root.resolve(strict=True)
    current = result_root
    for part in PurePosixPath(relative_path).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"manifest path contains symlink: {relative_path!r}")
    resolved = current.resolve(strict=True)
    if not resolved.is_relative_to(root_resolved) or not resolved.is_file():
        raise ValueError(f"manifest file is missing or escapes result_root: {relative_path!r}")
    return resolved


def _load_verified_manifest_and_ensemble(
    result_root: Path,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    if not result_root.exists() or result_root.is_symlink() or not result_root.is_dir():
        return None
    manifest_path = result_root / "cm_native_artifacts_v1.json"
    ensemble_path = result_root / "cm_ensemble_v1.json"
    if not manifest_path.exists() or not ensemble_path.exists():
        return None
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("cm_native_artifacts_v1.json is not a regular file")
    if ensemble_path.is_symlink() or not ensemble_path.is_file():
        raise ValueError("cm_ensemble_v1.json is not a regular file")
    native = json.loads(manifest_path.read_text(encoding="utf-8"))
    ensemble = json.loads(ensemble_path.read_text(encoding="utf-8"))
    if not isinstance(native, dict) or not isinstance(ensemble, dict):
        raise ValueError("cm_native_artifacts_v1.json and cm_ensemble_v1.json must be JSON objects")
    if native.get("schema_name") != "cm_native_artifacts" or native.get("schema_version") != 1:
        raise ValueError("cm_native_artifacts_v1.json schema header is unsupported")
    if ensemble.get("schema_name") != "cm_ensemble" or ensemble.get("schema_version") != 1:
        raise ValueError("cm_ensemble_v1.json schema header is unsupported")
    if native.get("backend") != BIOEMU2_BACKEND or ensemble.get("backend") != BIOEMU2_BACKEND:
        return None
    if native.get("request_id") != ensemble.get("request_id"):
        raise ValueError("cm_native_artifacts_v1.json request_id disagrees with cm_ensemble_v1.json")
    expected_manifest_sha = ensemble.get("native_manifest_sha256")
    if expected_manifest_sha is not None and expected_manifest_sha != canonical_sha256(native):
        raise ValueError("cm_native_artifacts_v1.json digest disagrees with cm_ensemble_v1.json")
    return native, ensemble


def load_bioemu2_pairwise_rmsd_json(
    json_path: Path,
) -> tuple[list[str], list[list[float]], dict[str, Any]]:
    """Read worker-produced native/bioemu2_pairwise_rmsd_v1.json safely."""
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise ValueError("bioemu2_pairwise_rmsd_v1.json must contain a JSON object")
    if payload.get("schema_name") != "bioemu2_pairwise_rmsd" or payload.get("schema_version") != 1:
        raise ValueError("bioemu2_pairwise_rmsd_v1.json schema header is unsupported")
    raw_ids = payload.get("candidate_ids")
    if not isinstance(raw_ids, list) or any(not isinstance(cid, str) or not cid.strip() for cid in raw_ids):
        raise ValueError("bioemu2_pairwise_rmsd_v1.json candidate_ids must be a list of non-empty strings")
    candidate_ids = [cid.strip() for cid in raw_ids]
    if len(set(candidate_ids)) != len(candidate_ids):
        raise ValueError("bioemu2_pairwise_rmsd_v1.json candidate_ids must be unique")
    raw_matrix = payload.get("distance_matrix")
    if not isinstance(raw_matrix, list):
        raise ValueError("bioemu2_pairwise_rmsd_v1.json distance_matrix must be a 2D list")
    matrix = validate_distance_matrix(raw_matrix)
    if len(matrix) != len(candidate_ids):
        raise ValueError("bioemu2_pairwise_rmsd_v1.json matrix dimension disagrees with candidate_ids")
    metadata = {
        "atom_selection": str(payload.get("atom_selection") or "CA"),
        "units": str(payload.get("units") or "angstrom"),
    }
    return candidate_ids, matrix, metadata


def format_bioemu2_mds_coordinates(
    mds_raw: Any,
    *,
    candidate_ids: Sequence[str],
    cluster_labels: Sequence[int] | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(mds_raw, list) or len(mds_raw) != len(candidate_ids):
        raise RuntimeError("Stats Toolkit multivariate.distance_clustering returned invalid mds_coordinates")
    pairs: list[tuple[float, float]] = []
    for pt in mds_raw:
        if not isinstance(pt, (list, tuple)) or len(pt) < 2:
            raise RuntimeError("Stats Toolkit multivariate.distance_clustering returned malformed coordinates")
        x, y = float(pt[0]), float(pt[1])
        if not (math.isfinite(x) and math.isfinite(y)):
            raise RuntimeError("Stats Toolkit classical metric MDS produced non-finite coordinates")
        pairs.append((x, y))
    canonical = canonicalize_mds_2d(pairs)
    out: list[dict[str, Any]] = []
    for idx, (cid, pt) in enumerate(zip(candidate_ids, canonical, strict=True)):
        entry: dict[str, Any] = {"candidate_id": str(cid), "x": pt["x"], "y": pt["y"]}
        if cluster_labels is not None:
            entry["cluster_id"] = int(cluster_labels[idx])
        out.append(entry)
    return out


def _extract_cluster_outputs(
    result: Mapping[str, Any],
    candidate_ids: Sequence[str],
) -> tuple[list[int] | None, list[int], list[str], float | None, dict[str, Any]]:
    n_items = len(candidate_ids)
    cluster_labels: list[int] | None = None
    raw_labels = result.get("labels")
    if isinstance(raw_labels, list) and len(raw_labels) == n_items and all(
        isinstance(item, int) and not isinstance(item, bool) for item in raw_labels
    ):
        cluster_labels = [int(item) for item in raw_labels]

    medoid_indices: list[int] = []
    raw_clusters = result.get("clusters")
    if isinstance(raw_clusters, list) and raw_clusters:
        extracted = [
            int(cluster["medoid_index"])
            for cluster in raw_clusters
            if isinstance(cluster, Mapping)
            and isinstance(cluster.get("medoid_index"), int)
            and not isinstance(cluster.get("medoid_index"), bool)
            and 0 <= int(cluster["medoid_index"]) < n_items
        ]
        medoid_indices = extracted
    elif isinstance(result.get("medoid_indices"), list):
        raw_medoids = result["medoid_indices"]
        if all(
            isinstance(item, int) and not isinstance(item, bool) and 0 <= int(item) < n_items
            for item in raw_medoids
        ):
            medoid_indices = [int(item) for item in raw_medoids]

    medoid_candidate_ids = list(dict.fromkeys(str(candidate_ids[idx]) for idx in medoid_indices))

    silhouette_score: float | None = None
    raw_sil = result.get("silhouette_mean") if "silhouette_mean" in result else result.get("silhouette_score")
    if raw_sil is not None and not isinstance(raw_sil, bool) and isinstance(raw_sil, (int, float)):
        f_sil = float(raw_sil)
        if math.isfinite(f_sil):
            silhouette_score = f_sil

    raw_n_clusters = result.get("n_clusters")
    if isinstance(raw_n_clusters, int) and not isinstance(raw_n_clusters, bool) and raw_n_clusters >= 0:
        n_clusters = int(raw_n_clusters)
    elif isinstance(raw_clusters, list):
        n_clusters = len(raw_clusters)
    elif cluster_labels is not None:
        n_clusters = len({lbl for lbl in cluster_labels if lbl != -1})
    else:
        n_clusters = 0

    cluster_sizes: dict[str, int] = {}
    if isinstance(raw_clusters, list) and raw_clusters:
        for cluster in raw_clusters:
            if not isinstance(cluster, Mapping) or "cluster_id" not in cluster:
                continue
            cid_key = str(cluster["cluster_id"])
            raw_size = cluster.get("size")
            if isinstance(raw_size, int) and not isinstance(raw_size, bool) and raw_size >= 0:
                cluster_sizes[cid_key] = int(raw_size)
            elif isinstance(cluster.get("member_indices"), list):
                cluster_sizes[cid_key] = len(cluster["member_indices"])
    elif cluster_labels is not None:
        counts: dict[int, int] = {}
        for lbl in cluster_labels:
            counts[lbl] = counts.get(lbl, 0) + 1
        for lbl in sorted(counts):
            cluster_sizes[str(lbl)] = counts[lbl]

    cluster_summary: dict[str, Any] = {
        "n_clusters": n_clusters,
        "cluster_count": n_clusters,
        "silhouette_score": silhouette_score,
        "silhouette_mean": silhouette_score,
        "medoid_indices": medoid_indices,
        "medoid_candidate_ids": medoid_candidate_ids,
        "cluster_sizes": cluster_sizes,
    }
    for key in ("method", "linkage", "noise_count", "clusters"):
        if key in result:
            cluster_summary[key] = result[key]

    return cluster_labels, medoid_indices, medoid_candidate_ids, silhouette_score, cluster_summary


def compute_bioemu2_mds_via_toolkit(
    distance_matrix: Sequence[Sequence[Any]],
    *,
    candidate_ids: Sequence[str] | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Compute BioEmu2 classical MDS and clustering via Stats Toolkit only (zero local fallback)."""
    matrix = validate_distance_matrix(distance_matrix)
    n = len(matrix)
    ids = [str(cid) for cid in candidate_ids] if candidate_ids is not None else [str(i) for i in range(n)]
    if len(ids) != n:
        raise ValueError("candidate_ids length must match distance_matrix size")
    if n == 0:
        return {
            "schema_name": BIOEMU2_MDS_SCHEMA_NAME,
            "schema_version": BIOEMU2_MDS_SCHEMA_VERSION,
            "status": "not_computed",
            "reason": "empty_distance_matrix",
            "stats_backend": "stats_toolkit",
            "stats_tool_id": "multivariate.distance_clustering",
            "stats_run": None,
            "candidate_ids": [],
            "coordinates": [],
        }
    if n < BIOEMU2_MDS_MIN_CANDIDATES:
        return {
            "schema_name": BIOEMU2_MDS_SCHEMA_NAME,
            "schema_version": BIOEMU2_MDS_SCHEMA_VERSION,
            "status": "unavailable",
            "reason": "insufficient_candidates",
            "minimum_candidates": BIOEMU2_MDS_MIN_CANDIDATES,
            "stats_backend": "stats_toolkit",
            "stats_tool_id": "multivariate.distance_clustering",
            "stats_run": None,
            "candidate_ids": ids,
            "coordinates": [],
        }
    if n > BIOEMU2_MDS_MAX_CANDIDATES:
        return {
            "schema_name": BIOEMU2_MDS_SCHEMA_NAME,
            "schema_version": BIOEMU2_MDS_SCHEMA_VERSION,
            "status": "unavailable",
            "reason": "exceeds_toolkit_limit",
            "maximum_candidates": BIOEMU2_MDS_MAX_CANDIDATES,
            "stats_backend": "stats_toolkit",
            "stats_tool_id": "multivariate.distance_clustering",
            "stats_run": None,
            "candidate_ids": ids,
            "coordinates": [],
        }

    client = get_stats_toolkit_client()
    try:
        run_ref, result = client.run_tool(
            None,
            "multivariate.distance_clustering",
            {
                "distance_matrix": matrix,
                "method": "hierarchical",
                "mds_components": 2,
            },
            idempotency_key=idempotency_key,
        )
    except StatsToolkitUnavailableError:
        return {
            "schema_name": BIOEMU2_MDS_SCHEMA_NAME,
            "schema_version": BIOEMU2_MDS_SCHEMA_VERSION,
            "status": "unavailable",
            "reason": STATS_TOOLKIT_UNAVAILABLE_REASON,
            "stats_backend": "stats_toolkit",
            "stats_tool_id": "multivariate.distance_clustering",
            "stats_run": None,
            "candidate_ids": ids,
            "coordinates": [],
        }
    except StatsToolkitError as exc:
        return {
            "schema_name": BIOEMU2_MDS_SCHEMA_NAME,
            "schema_version": BIOEMU2_MDS_SCHEMA_VERSION,
            "status": "failed",
            "reason": "mds_computation_failed",
            "error": str(exc),
            "stats_backend": "stats_toolkit",
            "stats_tool_id": "multivariate.distance_clustering",
            "stats_run": None,
            "candidate_ids": ids,
            "coordinates": [],
        }

    if not isinstance(result, Mapping):
        return {
            "schema_name": BIOEMU2_MDS_SCHEMA_NAME,
            "schema_version": BIOEMU2_MDS_SCHEMA_VERSION,
            "status": "failed",
            "reason": "mds_computation_failed",
            "error": "Stats Toolkit multivariate.distance_clustering returned invalid result",
            "stats_backend": "stats_toolkit",
            "stats_tool_id": "multivariate.distance_clustering",
            "stats_run": None,
            "candidate_ids": ids,
            "coordinates": [],
        }
    cluster_labels, medoid_indices, medoid_candidate_ids, silhouette_score, cluster_summary = (
        _extract_cluster_outputs(result, ids)
    )
    try:
        coordinates = format_bioemu2_mds_coordinates(
            result.get("mds_coordinates"),
            candidate_ids=ids,
            cluster_labels=cluster_labels,
        )
    except RuntimeError as exc:
        return {
            "schema_name": BIOEMU2_MDS_SCHEMA_NAME,
            "schema_version": BIOEMU2_MDS_SCHEMA_VERSION,
            "status": "failed",
            "reason": "mds_computation_failed",
            "error": str(exc),
            "stats_backend": "stats_toolkit",
            "stats_tool_id": "multivariate.distance_clustering",
            "stats_run": None,
            "candidate_ids": ids,
            "coordinates": [],
        }
    payload: dict[str, Any] = {
        "schema_name": BIOEMU2_MDS_SCHEMA_NAME,
        "schema_version": BIOEMU2_MDS_SCHEMA_VERSION,
        "status": "available",
        "stats_backend": "stats_toolkit",
        "stats_tool_id": "multivariate.distance_clustering",
        "stats_run": run_ref,
        "candidate_ids": ids,
        "coordinates": coordinates,
        "medoid_indices": medoid_indices,
        "medoid_candidate_ids": medoid_candidate_ids,
        "silhouette_score": silhouette_score,
        "cluster_summary": cluster_summary,
    }
    if cluster_labels is not None:
        payload["cluster_labels"] = cluster_labels
    return payload


def find_bioemu2_pairwise_rmsd_json(
    result_root: Path,
    *,
    output_path: Path | None = None,
) -> Path | None:
    """Resolve bioemu2_pairwise_rmsd_v1.json strictly via verified cm_native_artifacts_v1.json."""
    del output_path
    loaded = _load_verified_manifest_and_ensemble(result_root)
    if loaded is None:
        return None
    native, _ensemble = loaded
    raw_files = native.get("files")
    if not isinstance(raw_files, list):
        raise ValueError("cm_native_artifacts_v1.json files must be a list")
    matches = [
        item
        for item in raw_files
        if isinstance(item, Mapping)
        and isinstance(item.get("relative_path"), str)
        and PurePosixPath(item["relative_path"]).name == BIOEMU2_PAIRWISE_RMSD_FILENAME
    ]
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("cm_native_artifacts_v1.json contains multiple bioemu2_pairwise_rmsd entries")
    entry = matches[0]
    rel = str(entry["relative_path"])
    expected_sha = entry.get("sha256")
    if not isinstance(expected_sha, str) or not _SHA256_RE.fullmatch(expected_sha):
        raise ValueError("cm_native_artifacts_v1.json pairwise RMSD entry has invalid sha256")
    resolved = _resolve_contained_regular_file(result_root, rel)
    raw_bytes = resolved.read_bytes()
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha != expected_sha:
        raise ValueError("bioemu2_pairwise_rmsd_v1.json SHA-256 does not match cm_native_artifacts_v1.json")
    expected_bytes = entry.get("bytes")
    if expected_bytes is not None:
        if isinstance(expected_bytes, bool) or not isinstance(expected_bytes, int) or len(raw_bytes) != expected_bytes:
            raise ValueError("bioemu2_pairwise_rmsd_v1.json size does not match cm_native_artifacts_v1.json")
    return resolved


def ingest_bioemu2_mds_for_result_root(
    result_root: Path,
    *,
    job_id: str | None = None,
    output_path: Path | None = None,
) -> dict[str, Any] | None:
    """Compute controller-side BioEmu2 MDS + clustering from verified manifest pairwise RMSD JSON."""
    json_path = find_bioemu2_pairwise_rmsd_json(result_root, output_path=output_path)
    if json_path is None:
        return None
    ensemble = json.loads((result_root / "cm_ensemble_v1.json").read_text(encoding="utf-8"))
    ensemble_candidate_ids = {
        str(item["candidate_id"])
        for item in (ensemble.get("candidates") or [])
        if isinstance(item, Mapping) and item.get("candidate_id")
    }
    rmsd_sha256 = hashlib.sha256(json_path.read_bytes()).hexdigest()
    candidate_ids, matrix, metadata = load_bioemu2_pairwise_rmsd_json(json_path)
    foreign_ids = [cid for cid in candidate_ids if cid not in ensemble_candidate_ids]
    if foreign_ids:
        raise ValueError(
            f"bioemu2_pairwise_rmsd_v1.json candidate_ids do not belong to cm_ensemble_v1.json: {foreign_ids[:5]}"
        )
    idem = f"bms:bioemu2-mds:{job_id or 'root'}:{rmsd_sha256[:16]}"
    mds_payload = compute_bioemu2_mds_via_toolkit(
        matrix,
        candidate_ids=candidate_ids,
        idempotency_key=idem,
    )
    mds_payload["source_pairwise_rmsd_sha256"] = rmsd_sha256
    mds_payload["atom_selection"] = metadata["atom_selection"]
    mds_payload["units"] = metadata["units"]
    try:
        mds_payload["source_pairwise_rmsd_path"] = json_path.relative_to(result_root.resolve(strict=True)).as_posix()
    except ValueError:
        mds_payload["source_pairwise_rmsd_path"] = json_path.name
    try:
        artifact_path = result_root / BIOEMU2_MDS_ARTIFACT_FILENAME
        artifact_path.parent.mkdir(parents=True, exist_ok=True)
        artifact_path.write_text(json.dumps(mds_payload, indent=2), encoding="utf-8")
    except OSError:
        pass
    return mds_payload


async def ingest_bioemu2_mds_for_job(
    session: AsyncSession,
    job: Job,
    *,
    result_root: Path,
    request_id: str | None = None,
    output_path: Path | None = None,
) -> dict[str, Any] | None:
    """Controller ingestion hook: run Stats Toolkit MDS and persist AnalysisRun + CM record."""
    mds_payload = ingest_bioemu2_mds_for_result_root(
        result_root,
        job_id=str(job.id),
        output_path=output_path,
    )
    if mds_payload is None:
        return None

    sig = str(mds_payload.get("source_pairwise_rmsd_sha256") or "")
    stats_run = mds_payload.get("stats_run")
    _params_obj = {"include_children": True, "design_ids": [], "mds_components": 2, "method": "hierarchical"}
    _params_hash = hashlib.sha256(json.dumps(_params_obj, sort_keys=True).encode("utf-8")).hexdigest()

    if mds_payload.get("status") == "available" and isinstance(stats_run, Mapping) and stats_run.get("run_id"):
        existing = (
            await session.execute(
                select(AnalysisRun)
                .where(
                    AnalysisRun.subject_kind == "job",
                    AnalysisRun.subject_id == str(job.id),
                    AnalysisRun.analysis_type == BIOEMU2_MDS_ANALYSIS_TYPE,
                    AnalysisRun.status == "completed",
                )
                .order_by(AnalysisRun.queued_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing is None or existing.input_signature != sig:
            now = datetime.now(timezone.utc)
            _code_ver = str(stats_run.get("method_version") or "1.0.0")
            _cache_key = hashlib.sha256(
                f"{BIOEMU2_MDS_ANALYSIS_TYPE}:{job.id}:{sig}:{_params_hash}:{_code_ver}".encode("utf-8")
            ).hexdigest()
            summary_json: dict[str, Any] = {
                "status": "available",
                "stats_run": dict(stats_run),
                "candidate_ids": mds_payload.get("candidate_ids") or [],
                "coordinates": mds_payload.get("coordinates") or [],
                "source_pairwise_rmsd_sha256": sig,
                "source_pairwise_rmsd_path": mds_payload.get("source_pairwise_rmsd_path"),
            }
            for opt_key in (
                "cluster_labels",
                "medoid_indices",
                "medoid_candidate_ids",
                "silhouette_score",
                "cluster_summary",
            ):
                if opt_key in mds_payload:
                    summary_json[opt_key] = mds_payload[opt_key]
            run_row = AnalysisRun(
                id=str(uuid.uuid4()),
                subject_kind="job",
                subject_id=str(job.id),
                analysis_type=BIOEMU2_MDS_ANALYSIS_TYPE,
                input_signature=sig,
                params_json=_params_obj,
                params_hash=_params_hash,
                code_version=_code_ver,
                cache_key=_cache_key,
                status="completed",
                supersedes_run_id=existing.id if existing is not None else None,
                summary_json=summary_json,
                result_inline_json=None,
                queued_at=now,
                started_at=now,
                completed_at=now,
            )
            session.add(run_row)
            mds_payload["analysis_run_id"] = run_row.id
        else:
            mds_payload["analysis_run_id"] = existing.id
    elif (
        (mds_payload.get("status") == "unavailable" and mds_payload.get("reason") == STATS_TOOLKIT_UNAVAILABLE_REASON)
        or mds_payload.get("status") == "failed"
    ):
        reason = str(mds_payload.get("reason") or "mds_computation_failed")
        existing_any = (
            await session.execute(
                select(AnalysisRun)
                .where(
                    AnalysisRun.subject_kind == "job",
                    AnalysisRun.subject_id == str(job.id),
                    AnalysisRun.analysis_type == BIOEMU2_MDS_ANALYSIS_TYPE,
                )
                .order_by(AnalysisRun.queued_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing_any is None or (
            existing_any.status != "completed"
            and (existing_any.input_signature != sig or existing_any.error_message != reason)
        ):
            now = datetime.now(timezone.utc)
            _cache_key = hashlib.sha256(
                f"{BIOEMU2_MDS_ANALYSIS_TYPE}:{job.id}:{sig}:{_params_hash}:{reason}".encode("utf-8")
            ).hexdigest()
            fail_summary: dict[str, Any] = {
                "status": mds_payload.get("status"),
                "reason": reason,
                "stats_run": None,
                "candidate_ids": mds_payload.get("candidate_ids") or [],
                "coordinates": [],
                "source_pairwise_rmsd_sha256": sig,
                "source_pairwise_rmsd_path": mds_payload.get("source_pairwise_rmsd_path"),
            }
            if mds_payload.get("error") is not None:
                fail_summary["error"] = str(mds_payload["error"])
            fail_row = AnalysisRun(
                id=str(uuid.uuid4()),
                subject_kind="job",
                subject_id=str(job.id),
                analysis_type=BIOEMU2_MDS_ANALYSIS_TYPE,
                input_signature=sig,
                params_json=_params_obj,
                params_hash=_params_hash,
                code_version="2026-12-01-v1",
                cache_key=_cache_key,
                status="failed",
                error_message=reason,
                supersedes_run_id=existing_any.id if existing_any is not None else None,
                summary_json=fail_summary,
                result_inline_json=None,
                queued_at=now,
                started_at=now,
                completed_at=now,
            )
            session.add(fail_row)
            mds_payload["analysis_run_id"] = fail_row.id
        else:
            mds_payload["analysis_run_id"] = existing_any.id

    resolved_request_id = request_id
    if not resolved_request_id:
        cm_req = (
            await session.execute(
                select(ConformationalMappingRequest).where(
                    ConformationalMappingRequest.job_id == str(job.id),
                )
            )
        ).scalar_one_or_none()
        if cm_req is not None:
            resolved_request_id = str(cm_req.request_id)
    if mds_payload.get("analysis_run_id") is not None:
        try:
            artifact_path = result_root / BIOEMU2_MDS_ARTIFACT_FILENAME
            artifact_path.parent.mkdir(parents=True, exist_ok=True)
            artifact_path.write_text(json.dumps(mds_payload, indent=2), encoding="utf-8")
        except OSError:
            pass
    if resolved_request_id:
        await persist_bioemu2_mds_record(
            session,
            resolved_request_id,
            mds_payload,
            record_key=BIOEMU2_MDS_RECORD_KEY,
        )
    return mds_payload


def bioemu2_cluster_fit_id(
    mds_payload: Mapping[str, Any],
    *,
    request_id: str | None = None,
) -> str:
    """Deterministic fit-local identifier proving separate cluster fits are distinct state spaces (R2.23)."""
    rmsd_sha = str(mds_payload.get("source_pairwise_rmsd_sha256") or "unknown_rmsd")[:16]
    stats_run = mds_payload.get("stats_run") if isinstance(mds_payload.get("stats_run"), Mapping) else {}
    run_id = str(stats_run.get("run_id") or mds_payload.get("analysis_run_id") or "unpersisted")
    scope = str(request_id or "bioemu2_mds")
    return f"bioemu2_mds:{scope}:{rmsd_sha}:{run_id}"


def extract_bioemu2_cluster_population_source(
    mds_payload: Mapping[str, Any],
    *,
    request_id: str | None = None,
    group: str | None = None,
    condition: str | None = None,
) -> dict[str, Any]:
    """Expose BioEmu2 MDS cluster assignments as a population source with explicit fit-local cluster_fit_id."""
    fit_id = bioemu2_cluster_fit_id(mds_payload, request_id=request_id)
    cids = [str(c) for c in (mds_payload.get("candidate_ids") or ())]
    labels = mds_payload.get("cluster_labels")
    coord_clusters: dict[str, int] = {}
    for pt in mds_payload.get("coordinates") or ():
        if isinstance(pt, Mapping) and pt.get("candidate_id") is not None and pt.get("cluster_id") is not None:
            coord_clusters[str(pt["candidate_id"])] = int(pt["cluster_id"])
    observations: list[dict[str, Any]] = []
    for idx, cid in enumerate(cids):
        cluster_val = int(labels[idx]) if isinstance(labels, list) and idx < len(labels) else coord_clusters.get(cid)
        observations.append({
            "observation_id": f"cm:{request_id or fit_id}:{cid}",
            "group": group or (request_id or fit_id),
            "unit_id": f"cm:{request_id or fit_id}:{cid}",
            "fields": {
                "candidate_id": cid,
                "cluster_id": cluster_val,
                "cluster_fit_id": fit_id,
                "cluster_identity_scope": "fit_local",
            },
            "condition": condition,
        })
    return {
        "source_kind": "inline_observations",
        "source_id": fit_id,
        "group": group or (request_id or fit_id),
        "condition": condition,
        "cluster_fit_id": fit_id,
        "observations": observations,
    }
