"""Controller-side BioEmu2 rollout convergence diagnostics via BioModStack Stats Toolkit."""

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
from .bioemu2_contract import (
    BIOEMU2_BACKEND,
    BIOEMU2_CONVERGENCE_MIN_FRAMES,
    BIOEMU2_ROLLOUT_RMSD_FILENAME,
)
from .contracts import canonical_sha256
from .persistence import persist_bioemu2_convergence_record

BIOEMU2_CONVERGENCE_SCHEMA_NAME = "cm_bioemu2_convergence"
BIOEMU2_CONVERGENCE_SCHEMA_VERSION = 1
BIOEMU2_CONVERGENCE_RECORD_TYPE = "bioemu2_convergence"
BIOEMU2_CONVERGENCE_RECORD_KEY = "cm_bioemu2_convergence_v1"
BIOEMU2_CONVERGENCE_ANALYSIS_TYPE = "bioemu2_rollout_convergence"
BIOEMU2_CONVERGENCE_TOOL_ID = "timeseries.convergence_diagnostics"
BIOEMU2_CONVERGENCE_ARTIFACT_FILENAME = "cm_bioemu2_convergence_v1.json"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_CONVERGENCE_ACF_LAGS = 64
_MAX_CONVERGENCE_BLOCK_CURVE = 64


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


def _is_rollout_propagation_config(container: Mapping[str, Any] | None) -> bool:
    if not isinstance(container, Mapping):
        return False
    prop = container.get("propagation")
    return (
        container.get("sampling_kind") == "propagation"
        and isinstance(prop, Mapping)
        and prop.get("propagation_mode") == "rollout"
    )


def _load_verified_rollout_manifest_and_ensemble(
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
    if not _is_rollout_propagation_config(ensemble):
        return None
    return native, ensemble


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return fval if math.isfinite(fval) else None


def _nonneg_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return int(value)


def _sanitize_block_curve(raw: Any) -> list[dict[str, Any]] | None:
    if not isinstance(raw, list) or not raw:
        return None
    curve: list[dict[str, Any]] = []
    for entry in raw[:_MAX_CONVERGENCE_BLOCK_CURVE]:
        if not isinstance(entry, Mapping):
            continue
        block_size = _nonneg_int(entry.get("block_size"))
        block_sem = _finite_float(entry.get("block_sem"))
        if block_size is None or block_size < 1 or block_sem is None or block_sem < 0.0:
            continue
        point: dict[str, Any] = {"block_size": block_size, "block_sem": block_sem}
        if "n_blocks" in entry:
            n_blocks = _nonneg_int(entry.get("n_blocks"))
            if n_blocks is None:
                continue
            point["n_blocks"] = n_blocks
        if entry.get("sem_error") is not None:
            sem_error = _finite_float(entry.get("sem_error"))
            if sem_error is None or sem_error < 0.0:
                continue
            point["sem_error"] = sem_error
        curve.append(point)
    return curve or None


def _sanitize_acf_lags(raw: Any) -> list[float] | None:
    if not isinstance(raw, list) or not raw:
        return None
    lags: list[float] = []
    for value in raw[:_MAX_CONVERGENCE_ACF_LAGS]:
        fval = _finite_float(value)
        if fval is None:
            break
        lags.append(fval)
    return lags or None


def _sanitize_diagnostics_dict(diag: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ("n", "changepoint_index", "equilibrated_after_index"):
        if key in diag:
            ival = _nonneg_int(diag.get(key))
            if ival is not None:
                out[key] = ival
    for key in (
        "mean", "std", "naive_sem", "block_sem", "tau_int", "statistical_inefficiency",
        "effective_sample_size", "geweke_z", "geweke_p_value", "changepoint_time",
        "pre_mean", "post_mean", "drift_slope", "drift_intercept", "drift_r_squared",
        "drift_p_value", "alpha",
    ):
        if key in diag:
            out[key] = _finite_float(diag.get(key))
    if isinstance(diag.get("converged"), bool):
        out["converged"] = bool(diag["converged"])
    if isinstance(diag.get("method_version"), str) and diag["method_version"].strip():
        out["method_version"] = diag["method_version"].strip()
    block_curve = _sanitize_block_curve(diag.get("block_curve"))
    if block_curve is not None:
        out["block_curve"] = block_curve
    acf_lags = _sanitize_acf_lags(diag.get("acf_lags"))
    if acf_lags is not None:
        out["acf_lags"] = acf_lags
    return out


def load_bioemu2_rollout_rmsd_json(
    json_path: Path,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read worker-produced native/bioemu2_rollout_rmsd_v1.json safely."""
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise ValueError("bioemu2_rollout_rmsd_v1.json must contain a JSON object")
    if payload.get("schema_name") != "bioemu2_rollout_rmsd" or payload.get("schema_version") != 1:
        raise ValueError("bioemu2_rollout_rmsd_v1.json schema header is unsupported")
    lag_time_ns = _finite_float(payload.get("lag_time_ns"))
    if lag_time_ns is None or lag_time_ns <= 0.0:
        raise ValueError("bioemu2_rollout_rmsd_v1.json lag_time_ns must be a positive finite number")
    raw_rollouts = payload.get("rollouts")
    if not isinstance(raw_rollouts, list):
        raise ValueError("bioemu2_rollout_rmsd_v1.json rollouts must be a list")
    seen_ids: set[str] = set()
    rollouts: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_rollouts):
        if not isinstance(entry, Mapping):
            raise ValueError(f"bioemu2_rollout_rmsd_v1.json rollouts[{idx}] must be an object")
        rollout_id = entry.get("rollout_id")
        if not isinstance(rollout_id, str) or not rollout_id.strip():
            raise ValueError(f"bioemu2_rollout_rmsd_v1.json rollouts[{idx}].rollout_id must be non-empty")
        rollout_id = rollout_id.strip()
        if rollout_id in seen_ids:
            raise ValueError(f"bioemu2_rollout_rmsd_v1.json duplicate rollout_id: {rollout_id}")
        seen_ids.add(rollout_id)
        target_id = entry.get("target_id")
        if not isinstance(target_id, str) or not target_id.strip():
            raise ValueError(f"bioemu2_rollout_rmsd_v1.json rollouts[{idx}].target_id must be non-empty")
        x0_index = _nonneg_int(entry.get("x0_index"))
        if x0_index is None:
            raise ValueError(f"bioemu2_rollout_rmsd_v1.json rollouts[{idx}].x0_index must be nonnegative int")
        x0_sha = entry.get("x0_source_sha256")
        if not isinstance(x0_sha, str) or not _SHA256_RE.fullmatch(x0_sha):
            raise ValueError(f"bioemu2_rollout_rmsd_v1.json rollouts[{idx}].x0_source_sha256 must be 64-hex")
        x0_cid = entry.get("x0_candidate_id")
        if x0_cid is not None and (not isinstance(x0_cid, str) or not x0_cid.strip()):
            raise ValueError(f"bioemu2_rollout_rmsd_v1.json rollouts[{idx}].x0_candidate_id must be null or string")
        ordered_seed = entry.get("ordered_seed")
        if isinstance(ordered_seed, bool) or not isinstance(ordered_seed, int):
            raise ValueError(f"bioemu2_rollout_rmsd_v1.json rollouts[{idx}].ordered_seed must be integer")
        sample_index = _nonneg_int(entry.get("sample_index"))
        if sample_index is None:
            raise ValueError(f"bioemu2_rollout_rmsd_v1.json rollouts[{idx}].sample_index must be nonnegative int")
        raw_times = entry.get("time_ns")
        raw_rmsd = entry.get("rmsd_to_x0_angstrom")
        if not isinstance(raw_times, list) or not isinstance(raw_rmsd, list) or len(raw_times) != len(raw_rmsd):
            raise ValueError(
                f"bioemu2_rollout_rmsd_v1.json rollouts[{idx}] requires matching time_ns and rmsd_to_x0_angstrom lists"
            )
        raw_cids = entry.get("candidate_ids")
        rollout_cids: list[str] | None = None
        if raw_cids is not None:
            if (
                not isinstance(raw_cids, list)
                or len(raw_cids) != len(raw_times)
                or any(not isinstance(cid, str) or not cid.strip() for cid in raw_cids)
            ):
                raise ValueError(
                    f"bioemu2_rollout_rmsd_v1.json rollouts[{idx}].candidate_ids must match frame count with non-empty strings"
                )
            rollout_cids = [cid.strip() for cid in raw_cids]
            if len(set(rollout_cids)) != len(rollout_cids):
                raise ValueError(f"bioemu2_rollout_rmsd_v1.json rollouts[{idx}].candidate_ids must be unique")
        times: list[float] = []
        rmsd: list[float] = []
        prev_t: float | None = None
        for frame_idx, (raw_t, raw_r) in enumerate(zip(raw_times, raw_rmsd, strict=True)):
            t_val = _finite_float(raw_t)
            r_val = _finite_float(raw_r)
            if t_val is None or t_val < 0.0:
                raise ValueError(
                    f"bioemu2_rollout_rmsd_v1.json rollouts[{idx}].time_ns[{frame_idx}] must be finite nonnegative"
                )
            if prev_t is not None and t_val < prev_t:
                raise ValueError(
                    f"bioemu2_rollout_rmsd_v1.json rollouts[{idx}].time_ns must be non-decreasing"
                )
            if r_val is None or r_val < 0.0:
                raise ValueError(
                    f"bioemu2_rollout_rmsd_v1.json rollouts[{idx}].rmsd_to_x0_angstrom[{frame_idx}] must be finite nonnegative"
                )
            times.append(t_val)
            rmsd.append(r_val)
            prev_t = t_val
        rollout_record: dict[str, Any] = {
            "rollout_id": rollout_id,
            "target_id": target_id.strip(),
            "x0_index": x0_index,
            "x0_source_sha256": x0_sha,
            "x0_candidate_id": x0_cid.strip() if isinstance(x0_cid, str) else None,
            "ordered_seed": ordered_seed,
            "sample_index": sample_index,
            "time_ns": times,
            "rmsd_to_x0_angstrom": rmsd,
        }
        if rollout_cids is not None:
            rollout_record["candidate_ids"] = rollout_cids
        rollouts.append(rollout_record)
    metadata = {
        "lag_time_ns": lag_time_ns,
        "atom_selection": str(payload.get("atom_selection") or "CA"),
        "units": str(payload.get("units") or "angstrom"),
        "time_units": str(payload.get("time_units") or "ns"),
    }
    return rollouts, metadata


def _rollout_base_fields(rollout: Mapping[str, Any], n_frames: int) -> dict[str, Any]:
    return {
        "rollout_id": str(rollout["rollout_id"]),
        "target_id": str(rollout["target_id"]),
        "x0_index": int(rollout["x0_index"]),
        "x0_source_sha256": str(rollout["x0_source_sha256"]),
        "x0_candidate_id": rollout.get("x0_candidate_id"),
        "ordered_seed": int(rollout["ordered_seed"]),
        "sample_index": int(rollout["sample_index"]),
        "n_frames": int(n_frames),
    }


def _format_insufficient_rollout(rollout: Mapping[str, Any], n_frames: int) -> dict[str, Any]:
    return {
        **_rollout_base_fields(rollout, n_frames),
        "status": "insufficient_frames",
        "reason": "insufficient_frames",
        "stats_run": None,
        "autocorrelation_time": None,
        "effective_sample_size": None,
        "block_sem": None,
        "converged": None,
        "diagnostics": None,
    }


def _format_failed_rollout(rollout: Mapping[str, Any], n_frames: int, reason: str) -> dict[str, Any]:
    return {
        **_rollout_base_fields(rollout, n_frames),
        "status": "failed",
        "reason": reason,
        "stats_run": None,
        "autocorrelation_time": None,
        "effective_sample_size": None,
        "block_sem": None,
        "converged": None,
        "diagnostics": None,
    }


def _format_available_rollout(
    rollout: Mapping[str, Any],
    n_frames: int,
    diag: Mapping[str, Any],
    stats_run: dict[str, Any],
) -> dict[str, Any]:
    sanitized = _sanitize_diagnostics_dict(diag)
    tau_val = sanitized.get("tau_int")
    if tau_val is None:
        tau_val = _finite_float(diag.get("autocorrelation_time"))
    return {
        **_rollout_base_fields(rollout, n_frames),
        "status": "available",
        "reason": None,
        "stats_run": dict(stats_run),
        "autocorrelation_time": tau_val,
        "effective_sample_size": sanitized.get("effective_sample_size"),
        "block_sem": sanitized.get("block_sem"),
        "converged": sanitized.get("converged"),
        "diagnostics": sanitized,
    }


def compute_bioemu2_convergence_via_toolkit(
    rollouts: Sequence[Mapping[str, Any]],
    *,
    lag_time_ns: float,
    idempotency_prefix: str | None = None,
) -> dict[str, Any]:
    """Compute per-rollout convergence diagnostics via Stats Toolkit only (zero local fallback)."""
    base: dict[str, Any] = {
        "schema_name": BIOEMU2_CONVERGENCE_SCHEMA_NAME,
        "schema_version": BIOEMU2_CONVERGENCE_SCHEMA_VERSION,
        "minimum_frames": BIOEMU2_CONVERGENCE_MIN_FRAMES,
        "lag_time_ns": float(lag_time_ns),
        "stats_backend": "stats_toolkit",
        "stats_tool_id": BIOEMU2_CONVERGENCE_TOOL_ID,
        "stats_method_version": None,
        "stats_run": None,
        "stats_runs": [],
        "analysis_run_id": None,
        "rollouts": [],
        "errors": [],
    }
    if not rollouts:
        return {**base, "status": "not_computed", "reason": "rollout_rmsd_missing"}

    # Strictly enforce BIOEMU2_CONVERGENCE_MIN_FRAMES per rollout independently:
    # never pad short series and never pool frames across rollouts, seeds, or x0.
    has_eligible = any(
        len(rollout.get("rmsd_to_x0_angstrom") or ()) >= BIOEMU2_CONVERGENCE_MIN_FRAMES
        for rollout in rollouts
    )
    if not has_eligible:
        insufficient = [
            _format_insufficient_rollout(rollout, len(rollout.get("rmsd_to_x0_angstrom") or ()))
            for rollout in rollouts
        ]
        return {
            **base,
            "status": "unavailable",
            "reason": "insufficient_frames",
            "rollouts": insufficient,
        }

    client = get_stats_toolkit_client()
    formatted_rollouts: list[dict[str, Any]] = []
    stats_runs: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    tool_version: str | None = None

    for rollout in rollouts:
        values = list(rollout.get("rmsd_to_x0_angstrom") or ())
        times = list(rollout.get("time_ns") or ())
        n_frames = len(values)
        if n_frames < BIOEMU2_CONVERGENCE_MIN_FRAMES:
            formatted_rollouts.append(_format_insufficient_rollout(rollout, n_frames))
            continue
        rollout_id = str(rollout["rollout_id"])
        if idempotency_prefix:
            raw_idem = f"{idempotency_prefix}:{rollout_id}"
            if len(raw_idem) <= 120:
                idem = raw_idem
            else:
                rid_hash = hashlib.sha256(rollout_id.encode("utf-8")).hexdigest()[:16]
                idem = f"{idempotency_prefix}:{rid_hash}"
        else:
            idem = None
        try:
            run_ref, diag = client.run_tool(
                None,
                BIOEMU2_CONVERGENCE_TOOL_ID,
                {"values": values, "times": times},
                idempotency_key=idem,
            )
        except StatsToolkitUnavailableError:
            return {
                **base,
                "status": "unavailable",
                "reason": STATS_TOOLKIT_UNAVAILABLE_REASON,
                "rollouts": [],
                "errors": [],
            }
        except StatsToolkitError as exc:
            errors.append({"rollout_id": rollout_id, "error": str(exc)})
            formatted_rollouts.append(_format_failed_rollout(rollout, n_frames, str(exc)))
            continue
        if not isinstance(diag, Mapping):
            msg = "Stats Toolkit timeseries.convergence_diagnostics returned invalid result"
            errors.append({"rollout_id": rollout_id, "error": msg})
            formatted_rollouts.append(_format_failed_rollout(rollout, n_frames, msg))
            continue
        tool_version = tool_version or run_ref.get("method_version") or diag.get("method_version")
        stats_runs.append(dict(run_ref))
        formatted_rollouts.append(_format_available_rollout(rollout, n_frames, diag, run_ref))

    if errors or not stats_runs:
        return {
            **base,
            "status": "failed",
            "reason": "convergence_computation_failed",
            "stats_method_version": tool_version,
            "stats_run": None,
            "stats_runs": stats_runs,
            "rollouts": formatted_rollouts,
            "errors": errors,
        }
    return {
        **base,
        "status": "available",
        "reason": None,
        "stats_method_version": tool_version,
        "stats_run": stats_runs[0],
        "stats_runs": stats_runs,
        "rollouts": formatted_rollouts,
        "errors": errors,
    }


def find_bioemu2_rollout_rmsd_json(
    result_root: Path,
    *,
    output_path: Path | None = None,
) -> Path | None:
    """Resolve bioemu2_rollout_rmsd_v1.json strictly via verified rollout cm_native_artifacts_v1.json."""
    del output_path
    loaded = _load_verified_rollout_manifest_and_ensemble(result_root)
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
        and PurePosixPath(item["relative_path"]).name == BIOEMU2_ROLLOUT_RMSD_FILENAME
    ]
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("cm_native_artifacts_v1.json contains multiple bioemu2_rollout_rmsd entries")
    entry = matches[0]
    rel = str(entry["relative_path"])
    expected_sha = entry.get("sha256")
    if not isinstance(expected_sha, str) or not _SHA256_RE.fullmatch(expected_sha):
        raise ValueError("cm_native_artifacts_v1.json rollout RMSD entry has invalid sha256")
    resolved = _resolve_contained_regular_file(result_root, rel)
    raw_bytes = resolved.read_bytes()
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha != expected_sha:
        raise ValueError("bioemu2_rollout_rmsd_v1.json SHA-256 does not match cm_native_artifacts_v1.json")
    expected_bytes = entry.get("bytes")
    if expected_bytes is not None:
        if isinstance(expected_bytes, bool) or not isinstance(expected_bytes, int) or len(raw_bytes) != expected_bytes:
            raise ValueError("bioemu2_rollout_rmsd_v1.json size does not match cm_native_artifacts_v1.json")
    return resolved


def ingest_bioemu2_convergence_for_result_root(
    result_root: Path,
    *,
    job_id: str | None = None,
    output_path: Path | None = None,
) -> dict[str, Any] | None:
    """Compute controller-side BioEmu2 rollout convergence from verified manifest rollout RMSD JSON."""
    json_path = find_bioemu2_rollout_rmsd_json(result_root, output_path=output_path)
    if json_path is None:
        return None
    ensemble = json.loads((result_root / "cm_ensemble_v1.json").read_text(encoding="utf-8"))
    ensemble_candidate_ids = {
        str(item["candidate_id"])
        for item in (ensemble.get("candidates") or [])
        if isinstance(item, Mapping) and item.get("candidate_id")
    }
    rmsd_sha256 = hashlib.sha256(json_path.read_bytes()).hexdigest()
    rollouts, metadata = load_bioemu2_rollout_rmsd_json(json_path)
    for rollout in rollouts:
        r_cids = rollout.get("candidate_ids")
        if not isinstance(r_cids, list) or not r_cids:
            raise ValueError(
                f"bioemu2_rollout_rmsd_v1.json rollout {rollout['rollout_id']!r} is missing candidate_ids"
            )
        foreign = [cid for cid in r_cids if cid not in ensemble_candidate_ids]
        if foreign:
            raise ValueError(
                f"bioemu2_rollout_rmsd_v1.json rollout {rollout['rollout_id']!r} candidate_ids do not belong to cm_ensemble_v1.json: {foreign[:5]}"
            )
    idem_prefix = f"bms:bioemu2-conv:{job_id or 'root'}:{rmsd_sha256[:16]}"
    conv_payload = compute_bioemu2_convergence_via_toolkit(
        rollouts,
        lag_time_ns=metadata["lag_time_ns"],
        idempotency_prefix=idem_prefix,
    )
    conv_payload["source_rollout_rmsd_sha256"] = rmsd_sha256
    conv_payload["atom_selection"] = metadata["atom_selection"]
    conv_payload["units"] = metadata["units"]
    conv_payload["time_units"] = metadata["time_units"]
    try:
        conv_payload["source_rollout_rmsd_path"] = json_path.relative_to(result_root.resolve(strict=True)).as_posix()
    except ValueError:
        conv_payload["source_rollout_rmsd_path"] = json_path.name
    try:
        artifact_path = result_root / BIOEMU2_CONVERGENCE_ARTIFACT_FILENAME
        artifact_path.parent.mkdir(parents=True, exist_ok=True)
        artifact_path.write_text(json.dumps(conv_payload, indent=2), encoding="utf-8")
    except OSError:
        pass
    return conv_payload


async def ingest_bioemu2_convergence_for_job(
    session: AsyncSession,
    job: Job,
    *,
    result_root: Path,
    request_id: str | None = None,
    output_path: Path | None = None,
) -> dict[str, Any] | None:
    """Controller ingestion hook: run Stats Toolkit convergence diagnostics and persist AnalysisRun + CM record."""
    cm_req: ConformationalMappingRequest | None = None
    if request_id:
        cm_req = (
            await session.execute(
                select(ConformationalMappingRequest).where(
                    ConformationalMappingRequest.request_id == str(request_id),
                )
            )
        ).scalar_one_or_none()
    if cm_req is None:
        cm_req = (
            await session.execute(
                select(ConformationalMappingRequest).where(
                    ConformationalMappingRequest.job_id == str(job.id),
                )
            )
        ).scalar_one_or_none()
    if cm_req is not None:
        req_bioemu2 = (cm_req.request_json or {}).get("bioemu2")
        if isinstance(req_bioemu2, Mapping) and not _is_rollout_propagation_config(req_bioemu2):
            return None

    conv_payload = ingest_bioemu2_convergence_for_result_root(
        result_root,
        job_id=str(job.id),
        output_path=output_path,
    )
    if conv_payload is None:
        return None

    sig = str(conv_payload.get("source_rollout_rmsd_sha256") or "")
    stats_run = conv_payload.get("stats_run")
    _params_obj = {
        "tool_id": BIOEMU2_CONVERGENCE_TOOL_ID,
        "minimum_frames": BIOEMU2_CONVERGENCE_MIN_FRAMES,
    }
    _params_hash = hashlib.sha256(json.dumps(_params_obj, sort_keys=True).encode("utf-8")).hexdigest()

    if conv_payload.get("status") == "available" and isinstance(stats_run, Mapping) and stats_run.get("run_id"):
        existing = (
            await session.execute(
                select(AnalysisRun)
                .where(
                    AnalysisRun.subject_kind == "job",
                    AnalysisRun.subject_id == str(job.id),
                    AnalysisRun.analysis_type == BIOEMU2_CONVERGENCE_ANALYSIS_TYPE,
                    AnalysisRun.status == "completed",
                )
                .order_by(AnalysisRun.queued_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing is None or existing.input_signature != sig:
            now = datetime.now(timezone.utc)
            _code_ver = str(conv_payload.get("stats_method_version") or stats_run.get("method_version") or "1.0.0")
            _cache_key = hashlib.sha256(
                f"{BIOEMU2_CONVERGENCE_ANALYSIS_TYPE}:{job.id}:{sig}:{_params_hash}:{_code_ver}".encode("utf-8")
            ).hexdigest()
            rollout_runs = [
                {"rollout_id": item["rollout_id"], "stats_run": item["stats_run"]}
                for item in (conv_payload.get("rollouts") or [])
                if isinstance(item, Mapping) and isinstance(item.get("stats_run"), Mapping)
            ]
            summary_json: dict[str, Any] = {
                "status": "available",
                "tool_id": BIOEMU2_CONVERGENCE_TOOL_ID,
                "stats_backend": "stats_toolkit",
                "stats_tool_id": BIOEMU2_CONVERGENCE_TOOL_ID,
                "stats_method_version": conv_payload.get("stats_method_version"),
                "stats_run": dict(stats_run),
                "stats_runs": list(conv_payload.get("stats_runs") or []),
                "rollout_runs": rollout_runs,
                "rollouts": list(conv_payload.get("rollouts") or []),
                "lag_time_ns": conv_payload.get("lag_time_ns"),
                "minimum_frames": BIOEMU2_CONVERGENCE_MIN_FRAMES,
                "source_rollout_rmsd_sha256": sig,
                "source_rollout_rmsd_path": conv_payload.get("source_rollout_rmsd_path"),
                "errors": list(conv_payload.get("errors") or []),
            }
            run_row = AnalysisRun(
                id=str(uuid.uuid4()),
                subject_kind="job",
                subject_id=str(job.id),
                analysis_type=BIOEMU2_CONVERGENCE_ANALYSIS_TYPE,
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
            conv_payload["analysis_run_id"] = run_row.id
        else:
            conv_payload["analysis_run_id"] = existing.id
    elif (
        (conv_payload.get("status") == "unavailable" and conv_payload.get("reason") == STATS_TOOLKIT_UNAVAILABLE_REASON)
        or conv_payload.get("status") == "failed"
    ):
        reason = str(conv_payload.get("reason") or "convergence_computation_failed")
        existing_any = (
            await session.execute(
                select(AnalysisRun)
                .where(
                    AnalysisRun.subject_kind == "job",
                    AnalysisRun.subject_id == str(job.id),
                    AnalysisRun.analysis_type == BIOEMU2_CONVERGENCE_ANALYSIS_TYPE,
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
                f"{BIOEMU2_CONVERGENCE_ANALYSIS_TYPE}:{job.id}:{sig}:{_params_hash}:{reason}".encode("utf-8")
            ).hexdigest()
            fail_row = AnalysisRun(
                id=str(uuid.uuid4()),
                subject_kind="job",
                subject_id=str(job.id),
                analysis_type=BIOEMU2_CONVERGENCE_ANALYSIS_TYPE,
                input_signature=sig,
                params_json=_params_obj,
                params_hash=_params_hash,
                code_version="2026-12-01-v1",
                cache_key=_cache_key,
                status="failed",
                error_message=reason,
                supersedes_run_id=existing_any.id if existing_any is not None else None,
                summary_json={
                    "status": conv_payload.get("status"),
                    "reason": reason,
                    "tool_id": BIOEMU2_CONVERGENCE_TOOL_ID,
                    "stats_backend": "stats_toolkit",
                    "stats_tool_id": BIOEMU2_CONVERGENCE_TOOL_ID,
                    "stats_run": None,
                    "stats_runs": list(conv_payload.get("stats_runs") or []),
                    "rollouts": list(conv_payload.get("rollouts") or []),
                    "lag_time_ns": conv_payload.get("lag_time_ns"),
                    "minimum_frames": BIOEMU2_CONVERGENCE_MIN_FRAMES,
                    "source_rollout_rmsd_sha256": sig,
                    "source_rollout_rmsd_path": conv_payload.get("source_rollout_rmsd_path"),
                    "errors": list(conv_payload.get("errors") or []),
                },
                result_inline_json=None,
                queued_at=now,
                started_at=now,
                completed_at=now,
            )
            session.add(fail_row)
            conv_payload["analysis_run_id"] = fail_row.id
        else:
            conv_payload["analysis_run_id"] = existing_any.id

    resolved_request_id = request_id or (str(cm_req.request_id) if cm_req is not None else None)
    if conv_payload.get("analysis_run_id") is not None:
        try:
            artifact_path = result_root / BIOEMU2_CONVERGENCE_ARTIFACT_FILENAME
            artifact_path.parent.mkdir(parents=True, exist_ok=True)
            artifact_path.write_text(json.dumps(conv_payload, indent=2), encoding="utf-8")
        except OSError:
            pass
    if resolved_request_id:
        await persist_bioemu2_convergence_record(
            session,
            resolved_request_id,
            conv_payload,
            record_key=BIOEMU2_CONVERGENCE_RECORD_KEY,
        )
    return conv_payload


def extract_bioemu2_rollout_population_source(
    rollouts: Sequence[Mapping[str, Any]],
    metadata: Mapping[str, Any] | None = None,
    *,
    request_id: str | None = None,
    group: str | None = None,
    condition: str | None = None,
) -> dict[str, Any]:
    """Expose BioEmu2 rollout traces as population time-series preserving frame 0 (C2.03/R2.05).

    Never drops deterministic frame 0 (t == 0.0) when forming the population denominator.
    """
    meta = dict(metadata or {})
    time_unit = str(meta.get("time_units") or "ns")
    src_id = f"bioemu2_rollout:{request_id or 'ensemble'}"
    observations: list[dict[str, Any]] = []
    for rollout in rollouts:
        rid = str(rollout["rollout_id"])
        times = list(rollout.get("time_ns") or ())
        rmsds = list(rollout.get("rmsd_to_x0_angstrom") or ())
        cids = list(rollout.get("candidate_ids") or ())
        for f_idx, (t_val, r_val) in enumerate(zip(times, rmsds)):
            cid = str(cids[f_idx]) if f_idx < len(cids) else f"{rid}:f{f_idx}"
            observations.append({
                "observation_id": f"{src_id}:{rid}:f{f_idx}",
                "group": group or src_id,
                "unit_id": f"{src_id}:{rid}",
                "replica_id": rid,
                "segment_id": "rollout_0",
                "time": float(t_val),
                "time_unit": time_unit,
                "frame_index": f_idx,
                "fields": {
                    "rollout_id": rid,
                    "candidate_id": cid,
                    "time_ns": float(t_val),
                    "rmsd_to_x0_angstrom": float(r_val),
                    "x0_index": rollout.get("x0_index"),
                    "x0_candidate_id": rollout.get("x0_candidate_id"),
                },
                "condition": condition,
                "stage": "production",
            })
    return {
        "source_kind": "inline_observations",
        "source_id": src_id,
        "group": group or src_id,
        "time_unit": time_unit,
        "condition": condition,
        "observations": observations,
    }
