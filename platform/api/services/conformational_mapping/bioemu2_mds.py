"""Controller-side BioEmu2 ensemble MDS and clustering via BioModStack Stats Toolkit."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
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
from .bioemu2_contract import BIOEMU2_BACKEND_DIR, BIOEMU2_PAIRWISE_RMSD_FILENAME
from .confornets_mds import canonicalize_mds_2d, validate_distance_matrix
from .persistence import persist_bioemu2_mds_record

BIOEMU2_MDS_SCHEMA_NAME = "cm_bioemu2_mds"
BIOEMU2_MDS_SCHEMA_VERSION = 1
BIOEMU2_MDS_RECORD_TYPE = "bioemu2_mds"
BIOEMU2_MDS_RECORD_KEY = "cm_bioemu2_mds_v1"
BIOEMU2_MDS_ANALYSIS_TYPE = "bioemu2_ensemble_mds"
BIOEMU2_MDS_ARTIFACT_FILENAME = "cm_bioemu2_mds_v1.json"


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
    n_items: int,
) -> tuple[list[int] | None, list[int] | None, float | None, dict[str, Any] | None]:
    cluster_labels: list[int] | None = None
    raw_labels = result.get("labels")
    if isinstance(raw_labels, list) and len(raw_labels) == n_items and all(
        isinstance(item, int) and not isinstance(item, bool) for item in raw_labels
    ):
        cluster_labels = [int(item) for item in raw_labels]

    medoid_indices: list[int] | None = None
    raw_clusters = result.get("clusters")
    if isinstance(raw_clusters, list) and raw_clusters:
        extracted = [
            int(cluster["medoid_index"])
            for cluster in raw_clusters
            if isinstance(cluster, Mapping)
            and isinstance(cluster.get("medoid_index"), int)
            and not isinstance(cluster.get("medoid_index"), bool)
        ]
        if extracted:
            medoid_indices = extracted
    elif isinstance(result.get("medoid_indices"), list):
        raw_medoids = result["medoid_indices"]
        if all(isinstance(item, int) and not isinstance(item, bool) for item in raw_medoids):
            medoid_indices = [int(item) for item in raw_medoids]

    silhouette_score: float | None = None
    raw_sil = result.get("silhouette_mean") if "silhouette_mean" in result else result.get("silhouette_score")
    if raw_sil is not None and not isinstance(raw_sil, bool) and isinstance(raw_sil, (int, float)):
        f_sil = float(raw_sil)
        if math.isfinite(f_sil):
            silhouette_score = f_sil

    cluster_summary: dict[str, Any] | None = None
    if any(key in result for key in ("n_clusters", "clusters", "noise_count", "silhouette_mean", "linkage", "method")):
        cluster_summary = {}
        for key in ("method", "linkage", "n_clusters", "noise_count", "silhouette_mean", "clusters"):
            if key in result:
                cluster_summary[key] = result[key]

    return cluster_labels, medoid_indices, silhouette_score, cluster_summary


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
    if n == 1:
        return {
            "schema_name": BIOEMU2_MDS_SCHEMA_NAME,
            "schema_version": BIOEMU2_MDS_SCHEMA_VERSION,
            "status": "available",
            "stats_backend": "stats_toolkit",
            "stats_tool_id": "multivariate.distance_clustering",
            "stats_run": None,
            "candidate_ids": ids,
            "coordinates": [{"candidate_id": ids[0], "x": 0.0, "y": 0.0}],
        }
    if n == 2:
        distance = float(matrix[0][1])
        return {
            "schema_name": BIOEMU2_MDS_SCHEMA_NAME,
            "schema_version": BIOEMU2_MDS_SCHEMA_VERSION,
            "status": "available",
            "stats_backend": "stats_toolkit",
            "stats_tool_id": "multivariate.distance_clustering",
            "stats_run": None,
            "candidate_ids": ids,
            "coordinates": [
                {"candidate_id": ids[0], "x": round(-distance / 2.0, 6), "y": 0.0},
                {"candidate_id": ids[1], "x": round(distance / 2.0, 6), "y": 0.0},
            ],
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
        raise ValueError(str(exc)) from exc

    if not isinstance(result, Mapping):
        raise RuntimeError("Stats Toolkit multivariate.distance_clustering returned invalid result")
    cluster_labels, medoid_indices, silhouette_score, cluster_summary = _extract_cluster_outputs(result, n)
    coordinates = format_bioemu2_mds_coordinates(
        result.get("mds_coordinates"),
        candidate_ids=ids,
        cluster_labels=cluster_labels,
    )
    payload: dict[str, Any] = {
        "schema_name": BIOEMU2_MDS_SCHEMA_NAME,
        "schema_version": BIOEMU2_MDS_SCHEMA_VERSION,
        "status": "available",
        "stats_backend": "stats_toolkit",
        "stats_tool_id": "multivariate.distance_clustering",
        "stats_run": run_ref,
        "candidate_ids": ids,
        "coordinates": coordinates,
    }
    if cluster_labels is not None:
        payload["cluster_labels"] = cluster_labels
    if medoid_indices is not None:
        payload["medoid_indices"] = medoid_indices
    if silhouette_score is not None:
        payload["silhouette_score"] = silhouette_score
    if cluster_summary is not None:
        payload["cluster_summary"] = cluster_summary
    return payload


def find_bioemu2_pairwise_rmsd_json(
    result_root: Path,
    *,
    output_path: Path | None = None,
) -> Path | None:
    candidates: list[Path] = [
        result_root / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME,
        result_root / BIOEMU2_PAIRWISE_RMSD_FILENAME,
    ]
    native_manifest = result_root / "cm_native_artifacts_v1.json"
    if native_manifest.is_file() and not native_manifest.is_symlink():
        try:
            payload = json.loads(native_manifest.read_text(encoding="utf-8"))
            for item in payload.get("files") or []:
                rel = str((item or {}).get("relative_path") or "")
                if rel.endswith(BIOEMU2_PAIRWISE_RMSD_FILENAME):
                    candidates.insert(0, result_root / rel)
        except (OSError, json.JSONDecodeError, TypeError):
            pass
    candidates.extend([
        result_root / "final" / "conformational_mapping" / BIOEMU2_BACKEND_DIR / "canonical_result" / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME,
        result_root / "final" / "conformational_mapping" / BIOEMU2_BACKEND_DIR / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME,
        result_root / BIOEMU2_BACKEND_DIR / "canonical_result" / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME,
        result_root / BIOEMU2_BACKEND_DIR / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME,
    ])
    if output_path is not None:
        candidates.extend([
            output_path / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME,
            output_path / "final" / "conformational_mapping" / BIOEMU2_BACKEND_DIR / "canonical_result" / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME,
            output_path / "final" / "conformational_mapping" / BIOEMU2_BACKEND_DIR / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME,
            output_path / BIOEMU2_BACKEND_DIR / "canonical_result" / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME,
            output_path / BIOEMU2_BACKEND_DIR / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME,
        ])
    for path in candidates:
        if path.is_file() and not path.is_symlink():
            return path
    return None


def ingest_bioemu2_mds_for_result_root(
    result_root: Path,
    *,
    job_id: str | None = None,
    output_path: Path | None = None,
) -> dict[str, Any] | None:
    """Compute controller-side BioEmu2 MDS + clustering from native/bioemu2_pairwise_rmsd_v1.json."""
    json_path = find_bioemu2_pairwise_rmsd_json(result_root, output_path=output_path)
    if json_path is None:
        return None
    rmsd_sha256 = hashlib.sha256(json_path.read_bytes()).hexdigest()
    candidate_ids, matrix, metadata = load_bioemu2_pairwise_rmsd_json(json_path)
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
        mds_payload["source_pairwise_rmsd_path"] = json_path.relative_to(result_root).as_posix()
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
            for opt_key in ("cluster_labels", "medoid_indices", "silhouette_score", "cluster_summary"):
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
    elif mds_payload.get("status") == "unavailable" and mds_payload.get("reason") == STATS_TOOLKIT_UNAVAILABLE_REASON:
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
        if existing_any is None or (existing_any.status != "completed" and existing_any.input_signature != sig):
            now = datetime.now(timezone.utc)
            _cache_key = hashlib.sha256(
                f"{BIOEMU2_MDS_ANALYSIS_TYPE}:{job.id}:{sig}:{_params_hash}:unavailable".encode("utf-8")
            ).hexdigest()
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
                error_message=STATS_TOOLKIT_UNAVAILABLE_REASON,
                supersedes_run_id=existing_any.id if existing_any is not None else None,
                summary_json={
                    "status": "unavailable",
                    "reason": STATS_TOOLKIT_UNAVAILABLE_REASON,
                    "stats_run": None,
                    "candidate_ids": mds_payload.get("candidate_ids") or [],
                    "coordinates": [],
                    "source_pairwise_rmsd_sha256": sig,
                    "source_pairwise_rmsd_path": mds_payload.get("source_pairwise_rmsd_path"),
                },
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
    if resolved_request_id:
        await persist_bioemu2_mds_record(
            session,
            resolved_request_id,
            mds_payload,
            record_key=BIOEMU2_MDS_RECORD_KEY,
        )
    return mds_payload
