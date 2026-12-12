"""Controller-side pre-GPU MSA prefetch manager.

Works with zero GPUs and zero remote execution targets active. Resolves unique
protein sequences from explicit lists, DB job IDs, batch IDs, or queued jobs,
inspects canonical single-monomer cache coverage, and runs batched ColabFold
(public or custom GCP MMseqs2-GPU server) or bounded Neurosnap prefetch jobs
in the background with live progress, ETA, and cancellation.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Any
import uuid

_SEQ_RE = re.compile(r"^[ACDEFGHIKLMNPQRSTVWYBXZJUO]+$")
_COLABFOLD_KEY_MAP = {
    "colabfold_use_env": "use_env",
    "colabfold_use_filter": "use_filter",
    "colabfold_use_templates": "use_templates",
    "colabfold_pairing_mode": "pairing_mode",
    "colabfold_pairing_strategy": "pairing_strategy",
}
_COLABFOLD_TO_PARAM = {v: k for k, v in _COLABFOLD_KEY_MAP.items()}
_NEUROSNAP_TO_PARAM = {
    "coverage": "msa_neurosnap_coverage_percent",
    "identity_threshold": "msa_neurosnap_identity_percent",
    "max_sequences": "msa_neurosnap_max_sequences",
    "force_uppercase": "msa_neurosnap_force_uppercase",
    "pad_sequences": "msa_neurosnap_pad_sequences",
}
_TERMINAL_BATCH_STATUSES = ("completed", "cancelled", "canceled")
_QUEUED_STATUSES = ("queued", "pending")
_MAX_RETAINED_OPERATIONS = 100

_OPS_LOCK = threading.Lock()
_OPERATIONS: dict[str, dict[str, Any]] = {}
_CANCEL_EVENTS: dict[str, threading.Event] = {}
_WORKER_THREADS: dict[str, threading.Thread] = {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    return False


def _is_falsy(value: Any) -> bool:
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value == 0
    if isinstance(value, str):
        return value.strip().lower() in ("false", "0", "no", "off")
    return False


def _normalize_job_params(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


def _job_needs_msa(job: Any) -> bool:
    model_id = str(getattr(job, "model_id", None) or (job.get("model_id") if isinstance(job, dict) else "") or "").strip().lower()
    params = _normalize_job_params(getattr(job, "params", None) if not isinstance(job, dict) else job.get("params"))
    if _is_truthy(params.get("msa_cache_only")):
        return False
    if model_id == "protenix":
        if _is_falsy(params.get("protenix_use_msa")):
            return False
        if str(params.get("protenix_msa_backend") or "").strip().lower() in {"none", "esm"}:
            return False
        return True
    if model_id in {"boltz2", "boltz_cp_experimental"}:
        return _is_truthy(params.get("boltz_use_msa"))
    if model_id == "esmfold2":
        return _is_truthy(params.get("esmf_use_msa"))
    if model_id == "opendde":
        if _is_falsy(params.get("opendde_use_msa")):
            return False
        if str(params.get("opendde_msa_backend") or "").strip().lower() == "none":
            return False
        return True
    from biomodstack_msa_policy import requires_msa_search
    try:
        return bool(requires_msa_search(model_id, params))
    except Exception:
        return False


def _add_candidate_sequence(raw: Any, out: list[str], seen: set[str]) -> None:
    if not isinstance(raw, str):
        return
    for part in raw.split(":"):
        seq = "".join(part.split()).upper()
        if seq and _SEQ_RE.fullmatch(seq) and seq not in seen:
            seen.add(seq)
            out.append(seq)


def _extract_from_components(components: Any, out: list[str], seen: set[str]) -> None:
    if isinstance(components, str) and components.strip():
        try:
            components = json.loads(components)
        except ValueError:
            return
    if isinstance(components, dict):
        components = components.get("components") or components.get("sequences") or []
    if not isinstance(components, list):
        return
    for comp in components:
        if not isinstance(comp, dict):
            continue
        if "proteinChain" in comp and isinstance(comp["proteinChain"], dict):
            chain = comp["proteinChain"]
            if (chain.get("unpairedMsaPath") or chain.get("pairedMsaPath")
                    or chain.get("unpairedMsa") is not None or chain.get("pairedMsa") is not None):
                continue
            _add_candidate_sequence(chain.get("sequence"), out, seen)
            continue
        comp_type = str(comp.get("type") or "protein").strip().lower()
        if comp_type not in {"protein", "peptide"}:
            continue
        if (comp.get("msa_path") or comp.get("unpairedMsaPath") or comp.get("pairedMsaPath")
                or comp.get("msa") is not None):
            continue
        _add_candidate_sequence(comp.get("sequence"), out, seen)


def _extract_from_batch_entries(entries: Any, out: list[str], seen: set[str]) -> None:
    if isinstance(entries, str) and entries.strip():
        try:
            entries = json.loads(entries)
        except ValueError:
            return
    if not isinstance(entries, list):
        return
    for entry in entries:
        if isinstance(entry, str):
            _add_candidate_sequence(entry, out, seen)
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("msa_path") or entry.get("unpairedMsaPath"):
            continue
        if entry.get("components") is not None:
            _extract_from_components(entry.get("components"), out, seen)
        elif entry.get("complex_components") is not None:
            _extract_from_components(entry.get("complex_components"), out, seen)
        elif isinstance(entry.get("complex_json"), str) and entry["complex_json"].strip():
            path = Path(entry["complex_json"])
            if path.is_file():
                try:
                    _extract_from_components(json.loads(path.read_text(encoding="utf-8")), out, seen)
                except (OSError, ValueError):
                    pass
        elif entry.get("sequence"):
            _add_candidate_sequence(entry.get("sequence"), out, seen)


def extract_sequences_from_params(params: dict[str, Any]) -> list[str]:
    """Extract unique protein sequences needing MSAs from a Job's params dict."""
    if not isinstance(params, dict):
        return []
    out: list[str] = []
    seen: set[str] = set()

    if params.get("sequence_batch_entries"):
        _extract_from_batch_entries(params.get("sequence_batch_entries"), out, seen)
    if isinstance(params.get("sequence_batch_json_path"), str) and params["sequence_batch_json_path"].strip():
        path = Path(params["sequence_batch_json_path"])
        if path.is_file():
            try:
                _extract_from_batch_entries(json.loads(path.read_text(encoding="utf-8")), out, seen)
            except (OSError, ValueError):
                pass

    if isinstance(params.get("complex_batch_dir"), str) and params["complex_batch_dir"].strip():
        batch_dir = Path(params["complex_batch_dir"])
        if batch_dir.is_dir():
            for json_file in sorted(batch_dir.glob("*.json")):
                if json_file.is_file():
                    try:
                        _extract_from_components(json.loads(json_file.read_text(encoding="utf-8")), out, seen)
                    except (OSError, ValueError):
                        pass

    if isinstance(params.get("complex_json_path"), str) and params["complex_json_path"].strip():
        cpath = Path(params["complex_json_path"])
        if cpath.is_file():
            try:
                _extract_from_components(json.loads(cpath.read_text(encoding="utf-8")), out, seen)
            except (OSError, ValueError):
                pass

    for comp_key in (
        "esmf_complex_components",
        "complex_components",
        "esmf_complex_components_json",
        "complex_components_json",
    ):
        if params.get(comp_key):
            _extract_from_components(params.get(comp_key), out, seen)

    if not out and not (params.get("msa_path") or params.get("esmf_msa_path")):
        for seq_key in ("esmf_sequence", "sequence_input", "sequence"):
            if params.get(seq_key):
                _add_candidate_sequence(params.get(seq_key), out, seen)
                break

    return out


def extract_sequences_from_job(job: Any) -> list[str]:
    """Extract unique protein sequences needing MSAs from a Job ORM or dict object."""
    params = _normalize_job_params(getattr(job, "params", None) if not isinstance(job, dict) else job.get("params"))
    return extract_sequences_from_params(params)


async def resolve_prefetch_sequences(
    *,
    sequences: list[str] | None = None,
    job_ids: list[str] | None = None,
    batch_id: str | None = None,
    queued_all: bool = False,
    session: Any = None,
) -> tuple[list[str], list[str]]:
    """Resolve deduplicated protein sequences from explicit list and/or DB jobs."""
    unique: list[str] = []
    seen: set[str] = set()
    resolved_job_ids: list[str] = []
    seen_job_ids: set[str] = set()

    if sequences:
        for raw in sequences:
            if not isinstance(raw, str):
                raise ValueError("Each sequence must be a string")
            cleaned = "".join(raw.split()).upper()
            if not cleaned or not _SEQ_RE.fullmatch(cleaned):
                raise ValueError("Protein sequences must be uppercase, ungapped residue strings")
            if cleaned not in seen:
                seen.add(cleaned)
                unique.append(cleaned)

    need_db = bool(job_ids) or bool(batch_id and batch_id.strip()) or bool(queued_all)
    if need_db:
        from sqlalchemy import or_, select
        from database import Job, async_session

        async def _query(db_sess) -> list[Any]:
            collected: list[Any] = []
            seen_ids: set[str] = set()

            def _append_jobs(rows: list[Any]) -> None:
                for row in rows:
                    jid = str(getattr(row, "id", ""))
                    if jid and jid not in seen_ids:
                        seen_ids.add(jid)
                        collected.append(row)

            if job_ids:
                ids = [str(jid).strip() for jid in job_ids if isinstance(jid, str) and jid.strip()]
                if ids:
                    res = await db_sess.execute(select(Job).where(Job.id.in_(ids)))
                    _append_jobs(list(res.scalars().all()))
            if batch_id and batch_id.strip():
                res = await db_sess.execute(
                    select(Job).where(
                        Job.batch_id == batch_id.strip(),
                        ~Job.status.in_(_TERMINAL_BATCH_STATUSES),
                    )
                )
                _append_jobs(list(res.scalars().all()))
            if queued_all:
                res = await db_sess.execute(
                    select(Job).where(
                        or_(
                            Job.queue_status.in_(_QUEUED_STATUSES),
                            Job.status.in_(_QUEUED_STATUSES),
                        )
                    )
                )
                queued_rows = [row for row in res.scalars().all() if _job_needs_msa(row)]
                _append_jobs(queued_rows)
            return collected

        if session is not None:
            jobs = await _query(session)
        else:
            async with async_session() as db_sess:
                jobs = await _query(db_sess)

        for job in jobs:
            jid = str(getattr(job, "id", ""))
            if jid and jid not in seen_job_ids:
                seen_job_ids.add(jid)
                resolved_job_ids.append(jid)
            for seq in extract_sequences_from_job(job):
                if seq not in seen:
                    seen.add(seq)
                    unique.append(seq)

    return unique, resolved_job_ids


def _normalize_provider_and_settings(
    provider: str | None,
    settings: dict[str, Any] | None,
) -> tuple[str, dict[str, Any]]:
    from biomodstack_msa_api import MSAAPIError, validate_settings
    from biomodstack_msa_policy import resolve_search_backend

    resolved_provider = resolve_search_backend(provider or "colabfold_api")
    raw = dict(settings or {})
    if resolved_provider == "colabfold_api":
        mapped: dict[str, Any] = {}
        for key, value in raw.items():
            short = _COLABFOLD_KEY_MAP.get(key, key)
            if short in mapped:
                raise ValueError(f"Duplicate ColabFold setting alias: {key}")
            mapped[short] = value
        raw = mapped
    try:
        expanded = validate_settings(resolved_provider, raw)
    except MSAAPIError as exc:
        raise ValueError(str(exc)) from None
    if expanded.get("pairing_mode", "unpaired") != "unpaired":
        raise ValueError("MSA prefetch only supports unpaired pairing_mode")
    return resolved_provider, expanded


def _settings_to_params(provider: str, expanded: dict[str, Any], endpoint: str | None) -> dict[str, Any]:
    params: dict[str, Any] = {"msa_provider": provider}
    if provider == "colabfold_api":
        for key, param_name in _COLABFOLD_TO_PARAM.items():
            if key in expanded:
                params[param_name] = expanded[key]
        if endpoint:
            params["colabfold_api_host"] = endpoint
    else:
        for key, param_name in _NEUROSNAP_TO_PARAM.items():
            if key in expanded:
                params[param_name] = expanded[key]
    return params


def _count_cached_sequences(
    *,
    sequences: list[str],
    provider: str,
    expanded_settings: dict[str, Any],
    endpoint: str,
) -> tuple[int, int]:
    """Read-only check against canonical single-monomer cache (no dirs created, no HTTP)."""
    from biomodstack_msa_api import MSACacheMiss, prepare_msa
    from services.msa_provider_setup import cache_root

    root = cache_root()
    cached = 0
    missing = 0
    for seq in sequences:
        try:
            prepare_msa(
                sequences=[seq],
                provider=provider,
                settings=expanded_settings,
                cache_root=root,
                credential_file=None,
                cache_only=True,
                endpoint=endpoint,
            )
            cached += 1
        except MSACacheMiss:
            missing += 1
    return cached, missing


def _state_file_path() -> Path:
    root = Path(os.environ.get(
        "BMS_MSA_API_STATE_ROOT",
        str(Path.home() / ".cache/biomodstack/msa-api-controller"),
    ))
    return root / "prefetch-operations.json"


def _persist_operations_locked() -> None:
    """Best-effort atomic persistence of non-secret operation summaries."""
    try:
        path = _state_file_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        payload = {"operations": list(_OPERATIONS.values())[-_MAX_RETAINED_OPERATIONS:]}
        data = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        fd, tmp = tempfile.mkstemp(prefix=".prefetch-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    except OSError:
        pass


def _trim_history_locked() -> None:
    if len(_OPERATIONS) <= _MAX_RETAINED_OPERATIONS:
        return
    finished = [
        (op_id, op.get("started_at") or "")
        for op_id, op in _OPERATIONS.items()
        if op.get("status") != "running"
    ]
    finished.sort(key=lambda item: item[1])
    overflow = len(_OPERATIONS) - _MAX_RETAINED_OPERATIONS
    for op_id, _ in finished[:overflow]:
        _OPERATIONS.pop(op_id, None)
        _CANCEL_EVENTS.pop(op_id, None)
        _WORKER_THREADS.pop(op_id, None)


def _snapshot(op: dict[str, Any]) -> dict[str, Any]:
    return {
        "operation_id": op["operation_id"],
        "status": op["status"],
        "provider": op["provider"],
        "endpoint": op["endpoint"],
        "batch_size": op["batch_size"],
        "total_unique": op["total_unique"],
        "cached_initial": op["cached_initial"],
        "cached": op["cached"],
        "completed": op["completed"],
        "missing": op["missing"],
        "failed": op["failed"],
        "in_flight": op["in_flight"],
        "current_batch": op["current_batch"],
        "total_batches": op["total_batches"],
        "rate_per_min": op["rate_per_min"],
        "eta_seconds": op["eta_seconds"],
        "started_at": op["started_at"],
        "updated_at": op["updated_at"],
        "finished_at": op["finished_at"],
        "error": op["error"],
        "job_ids": list(op.get("job_ids") or []),
        "batch_id": op.get("batch_id"),
    }


def _recompute_metrics_locked(op: dict[str, Any], started_mono: float) -> None:
    total = int(op["total_unique"])
    cached_initial = int(op["cached_initial"])
    completed = int(op["completed"])
    failed = int(op["failed"])
    op["cached"] = cached_initial + completed
    remaining = max(0, total - cached_initial - completed - failed)
    op["missing"] = remaining
    elapsed = max(0.0, time.monotonic() - started_mono)
    if completed > 0 and elapsed > 0:
        rate_per_sec = completed / elapsed
        op["rate_per_min"] = round(rate_per_sec * 60.0, 2)
        op["eta_seconds"] = 0.0 if remaining == 0 else round(remaining / rate_per_sec, 1)
    else:
        op["rate_per_min"] = None
        op["eta_seconds"] = 0.0 if remaining == 0 else None
    op["updated_at"] = _now_iso()


def inspect_prefetch(
    *,
    sequences: list[str],
    provider: str | None = None,
    settings: dict[str, Any] | None = None,
    endpoint: str | None = None,
) -> dict[str, Any]:
    """Read-only inspection of cache coverage and recommended batching for a sequence set."""
    from biomodstack_msa_api import MSAAPIError, effective_settings, resolve_colabfold_batch_size
    from services.msa_provider_setup import resolve_provider_endpoint

    resolved_provider, expanded = _normalize_provider_and_settings(provider, settings)
    try:
        resolved_endpoint = resolve_provider_endpoint(resolved_provider, endpoint=endpoint)
    except MSAAPIError as exc:
        raise ValueError(str(exc)) from None

    unique = list(dict.fromkeys(sequences))
    for seq in unique:
        try:
            effective_settings(resolved_provider, expanded, [seq])
        except MSAAPIError as exc:
            raise ValueError(str(exc)) from None

    cached, missing = _count_cached_sequences(
        sequences=unique,
        provider=resolved_provider,
        expanded_settings=expanded,
        endpoint=resolved_endpoint,
    )
    if resolved_provider == "colabfold_api":
        _, rec_bs, max_bs = resolve_colabfold_batch_size(resolved_endpoint, None)
        can_batch = True
    else:
        rec_bs, max_bs, can_batch = 1, 1, False

    return {
        "provider": resolved_provider,
        "endpoint": resolved_endpoint,
        "total_unique": len(unique),
        "cached": cached,
        "missing": missing,
        "recommended_batch_size": rec_bs,
        "max_batch_size": max_bs,
        "can_batch_requests": can_batch,
    }


async def inspect_prefetch_request(
    *,
    sequences: list[str] | None = None,
    job_ids: list[str] | None = None,
    batch_id: str | None = None,
    queued_all: bool = False,
    provider: str | None = None,
    settings: dict[str, Any] | None = None,
    endpoint: str | None = None,
    session: Any = None,
) -> dict[str, Any]:
    resolved_seqs, _ = await resolve_prefetch_sequences(
        sequences=sequences,
        job_ids=job_ids,
        batch_id=batch_id,
        queued_all=queued_all,
        session=session,
    )
    return inspect_prefetch(
        sequences=resolved_seqs,
        provider=provider,
        settings=settings,
        endpoint=endpoint,
    )


def _check_provider_ready_for_prefetch(provider: str, endpoint: str) -> None:
    from biomodstack_msa_api import is_public_colabfold_endpoint
    from services.msa_provider_setup import (
        COLABFOLD_NOT_ENABLED, cache_root, controller_config_path,
        provider_readiness, _directory_blockers,
    )

    if provider == "colabfold_api" and not is_public_colabfold_endpoint(endpoint):
        blockers: list[str] = []
        try:
            roots = [
                ("MSA cache", cache_root()),
                ("MSA controller state", Path(os.environ.get(
                    "BMS_MSA_API_STATE_ROOT",
                    str(Path.home() / ".cache/biomodstack/msa-api-controller"),
                ))),
            ]
            for label, root in roots:
                _directory_blockers(label, root, blockers)
        except (OSError, ValueError):
            blockers.append("MSA cache/controller state configuration is invalid")
        if blockers:
            raise ValueError("; ".join(blockers))
        return

    readiness = provider_readiness()["providers"][provider]
    if not readiness["configured"]:
        raise ValueError("; ".join(readiness["blockers"]))


def start_prefetch(
    *,
    sequences: list[str],
    provider: str | None = None,
    settings: dict[str, Any] | None = None,
    endpoint: str | None = None,
    batch_size: int | None = None,
    job_ids: list[str] | None = None,
    batch_id: str | None = None,
) -> dict[str, Any]:
    """Start a background controller-side MSA prefetch operation (zero GPUs required)."""
    from biomodstack_msa_api import MSAAPIError, effective_settings, resolve_colabfold_batch_size
    from services.msa_preparation import prepare_model_msa_batch
    from services.msa_provider_setup import resolve_provider_endpoint

    resolved_provider, expanded = _normalize_provider_and_settings(provider, settings)
    try:
        resolved_endpoint = resolve_provider_endpoint(resolved_provider, endpoint=endpoint)
    except MSAAPIError as exc:
        raise ValueError(str(exc)) from None

    unique = list(dict.fromkeys(sequences))
    for seq in unique:
        try:
            effective_settings(resolved_provider, expanded, [seq])
        except MSAAPIError as exc:
            raise ValueError(str(exc)) from None

    if resolved_provider == "colabfold_api":
        try:
            eff_bs, _, _ = resolve_colabfold_batch_size(resolved_endpoint, batch_size)
        except MSAAPIError as exc:
            raise ValueError(str(exc)) from None
    else:
        if batch_size is not None and (type(batch_size) is not int or batch_size < 1):
            raise ValueError("batch_size must be a positive integer")
        eff_bs = 1

    cached_initial, missing_count = _count_cached_sequences(
        sequences=unique,
        provider=resolved_provider,
        expanded_settings=expanded,
        endpoint=resolved_endpoint,
    )

    if missing_count > 0:
        _check_provider_ready_for_prefetch(resolved_provider, resolved_endpoint)

    operation_id = f"msa-prefetch-{uuid.uuid4().hex[:12]}"
    now = _now_iso()
    started_mono = time.monotonic()
    total_batches = (
        0 if missing_count == 0
        else (missing_count + eff_bs - 1) // eff_bs if resolved_provider == "colabfold_api"
        else missing_count
    )

    op: dict[str, Any] = {
        "operation_id": operation_id,
        "status": "completed" if missing_count == 0 else "running",
        "provider": resolved_provider,
        "endpoint": resolved_endpoint,
        "batch_size": eff_bs,
        "total_unique": len(unique),
        "cached_initial": cached_initial,
        "cached": cached_initial,
        "completed": 0,
        "missing": missing_count,
        "failed": 0,
        "in_flight": 0,
        "current_batch": 0,
        "total_batches": total_batches,
        "rate_per_min": None,
        "eta_seconds": 0.0 if missing_count == 0 else None,
        "started_at": now,
        "updated_at": now,
        "finished_at": now if missing_count == 0 else None,
        "error": None,
        "job_ids": list(job_ids or []),
        "batch_id": batch_id,
    }

    cancel_event = threading.Event()
    with _OPS_LOCK:
        _OPERATIONS[operation_id] = op
        _CANCEL_EVENTS[operation_id] = cancel_event
        _trim_history_locked()
        _persist_operations_locked()
        initial_snapshot = _snapshot(op)

    if missing_count == 0:
        return initial_snapshot

    batch_params = _settings_to_params(resolved_provider, expanded, resolved_endpoint)

    def _on_progress(update: dict[str, Any]) -> None:
        with _OPS_LOCK:
            current = _OPERATIONS.get(operation_id)
            if current is None:
                return
            current["completed"] = int(update.get("completed", current["completed"]))
            current["failed"] = int(update.get("failed", current["failed"]))
            current["in_flight"] = int(update.get("in_flight", current["in_flight"]))
            current["current_batch"] = int(update.get("current_batch", current["current_batch"]))
            current["total_batches"] = int(update.get("total_batches", current["total_batches"]))
            if update.get("halted_reason"):
                current["error"] = str(update["halted_reason"])
            _recompute_metrics_locked(current, started_mono)
            _persist_operations_locked()

    def _runner() -> None:
        try:
            result = prepare_model_msa_batch(
                sequences=unique,
                params=batch_params,
                endpoint=resolved_endpoint if resolved_provider == "colabfold_api" else None,
                batch_size=eff_bs,
                on_progress=_on_progress,
                cancel_event=cancel_event,
            )
            with _OPS_LOCK:
                current = _OPERATIONS.get(operation_id)
                if current is None:
                    return
                current["completed"] = int(result.get("completed", current["completed"]))
                current["failed"] = int(result.get("failed", current["failed"]))
                current["in_flight"] = 0
                if cancel_event.is_set() or result.get("cancelled"):
                    current["status"] = "cancelled"
                    if result.get("halted_reason"):
                        current["error"] = str(result["halted_reason"])
                elif current["failed"] > 0 or result.get("halted_reason"):
                    current["status"] = "failed"
                    err_map = result.get("errors") or {}
                    current["error"] = (
                        str(result.get("halted_reason"))
                        if result.get("halted_reason")
                        else (str(next(iter(err_map.values()))) if err_map else "MSA prefetch failed")
                    )
                else:
                    current["status"] = "completed"
                    current["error"] = None
                _recompute_metrics_locked(current, started_mono)
                current["finished_at"] = current["updated_at"]
                _persist_operations_locked()
        except Exception as exc:
            with _OPS_LOCK:
                current = _OPERATIONS.get(operation_id)
                if current is None:
                    return
                current["in_flight"] = 0
                if cancel_event.is_set():
                    current["status"] = "cancelled"
                else:
                    current["status"] = "failed"
                    current["error"] = str(exc) or type(exc).__name__
                _recompute_metrics_locked(current, started_mono)
                current["finished_at"] = current["updated_at"]
                _persist_operations_locked()

    thread = threading.Thread(
        target=_runner,
        name=f"bms-{operation_id}",
        daemon=True,
    )
    with _OPS_LOCK:
        _WORKER_THREADS[operation_id] = thread
    thread.start()
    return initial_snapshot


async def start_prefetch_request(
    *,
    sequences: list[str] | None = None,
    job_ids: list[str] | None = None,
    batch_id: str | None = None,
    queued_all: bool = False,
    provider: str | None = None,
    settings: dict[str, Any] | None = None,
    endpoint: str | None = None,
    batch_size: int | None = None,
    session: Any = None,
) -> dict[str, Any]:
    resolved_seqs, resolved_job_ids = await resolve_prefetch_sequences(
        sequences=sequences,
        job_ids=job_ids,
        batch_id=batch_id,
        queued_all=queued_all,
        session=session,
    )
    return start_prefetch(
        sequences=resolved_seqs,
        provider=provider,
        settings=settings,
        endpoint=endpoint,
        batch_size=batch_size,
        job_ids=resolved_job_ids,
        batch_id=batch_id,
    )


def list_prefetches() -> list[dict[str, Any]]:
    with _OPS_LOCK:
        ops = [_snapshot(op) for op in _OPERATIONS.values()]
    ops.sort(key=lambda item: item.get("started_at") or "", reverse=True)
    return ops


def get_prefetch(operation_id: str) -> dict[str, Any] | None:
    with _OPS_LOCK:
        op = _OPERATIONS.get(operation_id)
        return _snapshot(op) if op is not None else None


def cancel_prefetch(operation_id: str) -> dict[str, Any]:
    with _OPS_LOCK:
        op = _OPERATIONS.get(operation_id)
        if op is None:
            raise KeyError(operation_id)
        event = _CANCEL_EVENTS.get(operation_id)
        if op["status"] == "running":
            if event is not None:
                event.set()
            op["status"] = "cancelled"
            op["in_flight"] = 0
            now = _now_iso()
            op["updated_at"] = now
            op["finished_at"] = now
            _persist_operations_locked()
            return {"cancelled": True, "operation": _snapshot(op)}
        return {"cancelled": False, "operation": _snapshot(op)}


def wait_for_prefetch(operation_id: str, timeout: float = 10.0) -> dict[str, Any] | None:
    """Wait for a background prefetch worker thread to finish (used in tests/CLI)."""
    with _OPS_LOCK:
        thread = _WORKER_THREADS.get(operation_id)
    if thread is not None:
        thread.join(timeout=timeout)
    return get_prefetch(operation_id)


def reset_prefetch_state() -> None:
    """Clear in-memory prefetch registry (test helper)."""
    with _OPS_LOCK:
        for ev in _CANCEL_EVENTS.values():
            ev.set()
        _OPERATIONS.clear()
        _CANCEL_EVENTS.clear()
        _WORKER_THREADS.clear()


def is_job_held_for_msa_prefetch(job: Any) -> tuple[bool, str | None]:
    """Hold GPU dispatch ONLY when a job explicitly opts into msa_prefetch_first
    and still has missing MSAs not yet present in the verified controller cache.

    Never blocks normal jobs; never blocks on inspection uncertainty.
    """
    params = _normalize_job_params(
        getattr(job, "params", None) if not isinstance(job, dict) else job.get("params")
    )
    if not _is_truthy(params.get("msa_prefetch_first")):
        return False, None
    if not _job_needs_msa(job):
        return False, None

    sequences = extract_sequences_from_job(job)
    if not sequences:
        return False, None

    from biomodstack_msa_api import MSACacheMiss, prepare_msa
    from services.msa_provider_setup import (
        cache_root, provider_settings, resolve_provider_endpoint, selected_provider,
    )

    try:
        provider = selected_provider(params)
        scientific = provider_settings(params)
        # Single-monomer prefetch cache always stores unpaired entries.
        if provider == "colabfold_api":
            scientific = {**scientific, "pairing_mode": "unpaired"}
        endpoint = resolve_provider_endpoint(provider, params=params)
        root = cache_root()
    except Exception:
        return False, None

    for seq in sequences:
        try:
            prepare_msa(
                sequences=[seq],
                provider=provider,
                settings=scientific,
                cache_root=root,
                credential_file=None,
                cache_only=True,
                endpoint=endpoint,
            )
        except MSACacheMiss:
            return True, "Waiting for MSA prefetch"
        except Exception:
            # Never turn unexpected inspection uncertainty into a silent gate.
            return False, None
    return False, None
