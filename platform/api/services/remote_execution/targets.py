"""Persistence and activation service for execution-only remote targets."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import fcntl
import logging
import hashlib
import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, cast, overload

from sqlalchemy import BigInteger, Boolean, Integer, String, and_, case, exists, func, or_, select, update, text
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.visitors import InternalTraversal
from db_dialect import json_text
from sqlalchemy.exc import IntegrityError
from types import SimpleNamespace
from sqlalchemy.ext.asyncio import AsyncSession

from database import ExecutionTarget, Job
from services.gpu_orchestrator import extract_partition_policy

from . import colab as colab_client
from . import gcp as gcp_client
from .contracts import (
    measured_gpu_vram_mb,
    ColabAccountUsage,
    ColabCreateRuntimeRequest,
    ColabStopRuntimeRequest,
    ColabStopRuntimeResponse,
    DiscoveredExecutionTarget,
    ExecutionTargetActivateRequest,
    ExecutionTargetInventoryResponse,
    ExecutionTargetResponse, ExecutionTargetDetails, ArtifactInventoryStatus,
    CachedArtifactPage, PreloadArtifactPage, PreloadStatus,
    GcpCreateInstanceRequest,
    GcpInstanceActionRequest,
    GcpInstanceActionResponse,
    GcpProviderConfigStatus,
    ProviderName,
    TargetPartitionPatchRequest,
)
from .providers import GCP_HOST_PREP_ERRORS, configured_providers, get_provider
from .transport import (
    BOOTSTRAP_ERRORS,
    RemoteConnection,
    RemoteHelperError,
    RemoteTransportError,
    RemoteConnectionError,
    capture_host_key,
    RemoteHostKeyUnavailable,
    host_key_is_pinned,
    persist_host_key,
    probe_readiness,
    prune_host_key,
    rsync_to_remote,
    run_remote,
)
from .vast import VastInventoryError, list_owned_instances
from .progress import preload_idle_clause
from .claims import has_target_claims, shared_claim_clause, target_idle_clause

RUNNING_PROVIDER_STATES = frozenset({"running", "ready"})
INVENTORY_MAX_AGE_SECONDS = 120
_empty_inventory_checked_at: datetime | None = None
_colab_empty_inventory_checked_at: datetime | None = None
_gcp_empty_inventory_checked_at: datetime | None = None
_inventory_refresh_lock = asyncio.Lock()
_colab_inventory_refresh_lock = asyncio.Lock()
_COLAB_NON_SECRET_KEYS = ("accelerator", "machine_shape", "notebook_url")
_GCP_NON_SECRET_KEYS = (
    "zone",
    "machine_type",
    "provisioning_model",
    "gcp_status",
    "preempted",
    "rate_source",
    "disk_size_gb",
    "gcp_instance_id",
    "worker_role",
    "msa_server_profile",
    "msa_use_env",
    "intended_packs",
    "local_ssd_count",
)
_PROVIDER_LABELS: dict[str, str] = {
    "vast": "Vast",
    "colab": "Colab",
    "gcp": "GCP",
}
_ssh_ready_sleep = asyncio.sleep
_ssh_ready_monotonic = time.monotonic


def _provider_label(provider_name: str) -> str:
    key = str(provider_name or "").strip().lower()
    return _PROVIDER_LABELS.get(key, key.upper() if key else "Remote")


def _inventory_state_path() -> Path:
    from paths import get_data_root
    return get_data_root() / "remote_inventory_state.json"


def _parse_naive_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _write_empty_inventory_checked_at(provider: str, checked_at: datetime | None) -> None:
    try:
        path = _inventory_state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_name(f".{path.name}.lock")
        lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            payload: dict[str, Any] = {}
            if path.is_file():
                try:
                    loaded = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        payload = loaded
                except (OSError, ValueError):
                    payload = {}
            providers_state = dict(payload.get("providers") or {})
            if checked_at is None:
                providers_state[provider] = {"empty_checked_at": None}
            else:
                providers_state[provider] = {"empty_checked_at": checked_at.isoformat()}
            serialized = json.dumps(
                {"version": 1, "providers": providers_state},
                sort_keys=True,
                separators=(",", ":"),
            )
            tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
            tmp.write_text(serialized, encoding="utf-8")
            tmp.replace(path)
        finally:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)
    except OSError:
        pass


def _read_persisted_empty_inventory_map() -> tuple[bool, dict[str, datetime | None], datetime | None]:
    try:
        path = _inventory_state_path()
        if not path.is_file():
            return False, {}, None
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, {}, None
    if not isinstance(payload, dict):
        return False, {}, None
    provider_map: dict[str, datetime | None] = {}
    providers_state = payload.get("providers")
    if isinstance(providers_state, dict):
        for name, entry in providers_state.items():
            if isinstance(entry, dict) and "empty_checked_at" in entry:
                provider_map[str(name)] = _parse_naive_utc(entry.get("empty_checked_at"))
    top_level = _parse_naive_utc(payload.get("empty_checked_at"))
    return True, provider_map, top_level


def _read_persisted_empty_inventory_state() -> tuple[bool, list[datetime]]:
    authoritative, provider_map, top_level = _read_persisted_empty_inventory_map()
    if not authoritative:
        return False, []
    candidates = [ts for ts in provider_map.values() if ts is not None]
    if top_level is not None:
        candidates.append(top_level)
    return True, candidates


def _read_persisted_empty_inventory_checked_at() -> datetime | None:
    _authoritative, candidates = _read_persisted_empty_inventory_state()
    return max(candidates) if candidates else None


def _read_db_empty_inventory_state(session: AsyncSession) -> tuple[bool, datetime | None]:
    state_path, _ = _inventory_state_files(session)
    if state_path is not None:
        try:
            payload = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and "empty_checked_at" in payload:
                raw = payload.get("empty_checked_at")
                if isinstance(raw, str) and raw:
                    return True, _parse_naive_utc(raw)
                if raw is None:
                    return True, None
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass
    return False, None


def _has_fresh_empty_inventory(session: AsyncSession | None = None) -> bool:
    now = datetime.utcnow()
    candidates: list[datetime] = []
    if session is not None:
        db_authoritative, db_checked = _read_db_empty_inventory_state(session)
        if db_authoritative:
            if db_checked is not None:
                candidates.append(db_checked)
        elif _empty_inventory_checked_at is not None:
            candidates.append(_empty_inventory_checked_at)
    elif _empty_inventory_checked_at is not None:
        candidates.append(_empty_inventory_checked_at)

    persisted_authoritative, provider_map, top_level = _read_persisted_empty_inventory_map()
    if persisted_authoritative:
        if top_level is not None:
            candidates.append(top_level)
        candidates.extend(ts for ts in provider_map.values() if ts is not None)
    if not (persisted_authoritative and "colab" in provider_map):
        if _colab_empty_inventory_checked_at is not None:
            candidates.append(_colab_empty_inventory_checked_at)
    if not (persisted_authoritative and "gcp" in provider_map):
        if _gcp_empty_inventory_checked_at is not None:
            candidates.append(_gcp_empty_inventory_checked_at)

    for checked_at in candidates:
        age = (now - checked_at).total_seconds()
        if -5 <= age <= INVENTORY_MAX_AGE_SECONDS:
            return True
    return False


def _inventory_state_files(session: AsyncSession) -> tuple[Path | None, Path | None]:
    """Return DB-scoped (state_json, lock_file) shared across API and worker processes."""
    try:
        bind = session.get_bind()
        url = getattr(bind, "url", None)
        database = getattr(url, "database", None) if url is not None else None
        if not database or database == ":memory:":
            return None, None
        db_path = Path(database)
        base = db_path.parent
        prefix = f".{db_path.name}.remote_inventory"
        return base / f"{prefix}_state.json", base / f"{prefix}.lock"
    except Exception:
        return None, None


def _read_empty_inventory_checked_at(session: AsyncSession) -> datetime | None:
    authoritative, value = _read_db_empty_inventory_state(session)
    if authoritative:
        return value
    return _empty_inventory_checked_at


def _write_session_empty_inventory_checked_at(session: AsyncSession, value: datetime | None) -> None:
    global _empty_inventory_checked_at
    _empty_inventory_checked_at = value
    state_path, _ = _inventory_state_files(session)
    if state_path is None:
        return
    tmp: Path | None = None
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"empty_checked_at": value.isoformat() if value is not None else None}
        tmp = state_path.with_name(f"{state_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        tmp.replace(state_path)
    except OSError:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


@asynccontextmanager
async def _cross_process_inventory_lock(session: AsyncSession):
    """Serialize Vast inventory refresh both within a process and across API/worker."""
    async with _inventory_refresh_lock:
        _, lock_path = _inventory_state_files(session)
        if lock_path is None:
            yield
            return
        fd: int | None = None
        try:
            def _acquire() -> int:
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                handle = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX)
                except BaseException:
                    os.close(handle)
                    raise
                return handle
            fd = await asyncio.to_thread(_acquire)
            yield
        finally:
            if fd is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)


def _inventory_age_seconds(target: ExecutionTarget) -> float | None:
    inventory = (target.provider_metadata or {}).get("inventory", {})
    if inventory.get("status") != "complete":
        return None
    try:
        return (datetime.utcnow() - datetime.fromisoformat(inventory["checked_at"])).total_seconds()
    except (KeyError, ValueError, TypeError):
        return None


def inventory_fresh(target: ExecutionTarget) -> bool:
    age = _inventory_age_seconds(target)
    return age is not None and -5 <= age <= INVENTORY_MAX_AGE_SECONDS


EXECUTION_TARGET_POOL_ANY_REMOTE = "pool:any_remote"
EXECUTION_TARGET_POOL_ANY_WORKER = "pool:any_worker"
EXECUTION_TARGET_POOLS = frozenset({
    EXECUTION_TARGET_POOL_ANY_REMOTE,
    EXECUTION_TARGET_POOL_ANY_WORKER,
})


def is_execution_target_pool(execution_target_id: str | None) -> bool:
    return str(execution_target_id or "").strip() in EXECUTION_TARGET_POOLS


def is_any_remote_pool(execution_target_id: str | None) -> bool:
    return str(execution_target_id or "").strip() == EXECUTION_TARGET_POOL_ANY_REMOTE


def is_any_worker_pool(execution_target_id: str | None) -> bool:
    return str(execution_target_id or "").strip() == EXECUTION_TARGET_POOL_ANY_WORKER


def pool_target_label(execution_target_id: str | None) -> str | None:
    value = str(execution_target_id or "").strip()
    if value == EXECUTION_TARGET_POOL_ANY_REMOTE:
        return "Any Ready Remote"
    if value == EXECUTION_TARGET_POOL_ANY_WORKER:
        return "Any Worker (Local + Remote)"
    return None


def target_eligible(target: ExecutionTarget) -> bool:
    inventory = (target.provider_metadata or {}).get("inventory", {})
    # Asset downloads do not consume a scientific execution slot.
    return bool(target.active and target.state == "ready" and inventory_fresh(target)
                and inventory.get("present") is True and inventory.get("running") is True)


async def list_ready_targets(session: AsyncSession) -> list[ExecutionTarget]:
    rows = list((await session.scalars(
        select(ExecutionTarget)
        .where(ExecutionTarget.active.is_(True), ExecutionTarget.state == "ready")
        .order_by(ExecutionTarget.id.asc())
        .execution_options(populate_existing=True)
    )).all())
    return [row for row in rows if target_eligible(row)]


def _is_unchanged_absent_target(
    *,
    active: Any,
    state: Any,
    last_error: Any,
    inv_status: Any,
    inv_present: Any,
    inv_running: Any,
    expected_error: str,
) -> bool:
    """Return True when an absent target already records the exact inactive absent state."""
    return (
        not bool(active)
        and state == "inactive"
        and last_error == expected_error
        and inv_status == "complete"
        and inv_present in (False, 0, "false")
        and inv_running in (False, 0, "false")
    )


def _settled_inactive_absent_clause():
    """SQL predicate matching idle or dismissed targets already marked inactive and absent."""
    metadata = ExecutionTarget.provider_metadata
    return and_(
        ExecutionTarget.active.is_(False),
        ExecutionTarget.state == "inactive",
        metadata["inventory"]["present"].as_boolean().is_(False),
        or_(
            func.coalesce(metadata["dismissed_from_list"].as_boolean(), False).is_(True),
            target_idle_clause(),
        ),
    )


async def invalidate_vast_inventory(session: AsyncSession) -> None:
    """Invalidate current knowledge, never historical presence or attempt evidence."""
    _write_session_empty_inventory_checked_at(session, None)
    metadata = ExecutionTarget.provider_metadata
    # Only the small inventory object changes. Historical workers keep tens of MB of
    # attempt evidence in the same JSON column, so it is patched in SQL, one row per
    # transaction, rather than loaded and re-serialized on the event loop.
    pending = (await session.scalars(select(ExecutionTarget.id).where(
        ExecutionTarget.provider == "vast",
        func.coalesce(json_text(metadata, "inventory", "status"), "") != "unknown",
        ~_settled_inactive_absent_clause(),
    ))).all()
    for identifier in pending:
        await session.execute(update(ExecutionTarget).where(ExecutionTarget.id == identifier).values(
            provider_metadata=func.json_set(metadata, "$.inventory", func.json_patch(
                func.coalesce(func.json_extract(metadata, "$.inventory"), "{}"), '{"status":"unknown"}')),
        ).execution_options(synchronize_session=False))
        await session.commit()


async def run_vast_inventory_refresh(session_factory, stop: asyncio.Event, *, wait=None, invalidate: bool = True) -> None:
    """API-lifespan-owned refresh; no provider mutations and no GET side effects."""
    if invalidate:
        async with session_factory() as session:
            await invalidate_vast_inventory(session)
    while not stop.is_set():
        try:
            async with session_factory() as session:
                await refresh_vast_targets(session)
        except Exception:
            logging.getLogger(__name__).warning("Vast inventory refresh unavailable")
        if wait is not None:
            await wait(60)
        else:
            try:
                await asyncio.wait_for(stop.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass


async def invalidate_colab_inventory(session: AsyncSession) -> None:
    """Invalidate current Colab inventory knowledge without clobbering other metadata keys."""
    global _colab_empty_inventory_checked_at
    metadata = ExecutionTarget.provider_metadata
    pending = (await session.scalars(select(ExecutionTarget.id).where(
        ExecutionTarget.provider == "colab",
        func.coalesce(json_text(metadata, "inventory", "status"), "") != "unknown",
        ~_settled_inactive_absent_clause(),
    ))).all()
    unknown_patch = json.dumps({"status": "unknown"}, separators=(",", ":"))
    for identifier in pending:
        await session.execute(update(ExecutionTarget).where(ExecutionTarget.id == identifier).values(
            provider_metadata=func.json_set(
                func.coalesce(metadata, "{}"),
                "$.inventory",
                func.json_patch(
                    func.coalesce(func.json_extract(metadata, "$.inventory"), "{}"),
                    unknown_patch,
                ),
            ),
        ).execution_options(synchronize_session=False))
        await session.commit()
    _colab_empty_inventory_checked_at = None
    _write_empty_inventory_checked_at("colab", None)


async def run_colab_inventory_refresh(session_factory, stop: asyncio.Event, *, wait=None, invalidate: bool = True) -> None:
    """Worker-owned Colab inventory refresh; no provider mutations and no GET side effects."""
    if invalidate:
        async with session_factory() as session:
            await invalidate_colab_inventory(session)
    was_configured = colab_client.is_configured()
    while not stop.is_set():
        try:
            configured = colab_client.is_configured()
            if configured:
                async with session_factory() as session:
                    await refresh_colab_targets(session)
            elif was_configured:
                async with session_factory() as session:
                    await invalidate_colab_inventory(session)
            was_configured = configured
        except Exception:
            logging.getLogger(__name__).warning("Colab inventory refresh unavailable")
        if wait is not None:
            await wait(60)
        else:
            try:
                await asyncio.wait_for(stop.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass


async def invalidate_gcp_inventory(session: AsyncSession) -> None:
    """Invalidate current GCP inventory knowledge without clobbering other metadata keys."""
    global _gcp_empty_inventory_checked_at
    metadata = ExecutionTarget.provider_metadata
    pending = (await session.scalars(select(ExecutionTarget.id).where(
        ExecutionTarget.provider == "gcp",
        func.coalesce(json_text(metadata, "inventory", "status"), "") != "unknown",
        ~_settled_inactive_absent_clause(),
    ))).all()
    unknown_patch = json.dumps({"status": "unknown"}, separators=(",", ":"))
    for identifier in pending:
        await session.execute(update(ExecutionTarget).where(ExecutionTarget.id == identifier).values(
            provider_metadata=func.json_set(
                func.coalesce(metadata, "{}"),
                "$.inventory",
                func.json_patch(
                    func.coalesce(func.json_extract(metadata, "$.inventory"), "{}"),
                    unknown_patch,
                ),
            ),
        ).execution_options(synchronize_session=False))
        await session.commit()
    _gcp_empty_inventory_checked_at = None
    _write_empty_inventory_checked_at("gcp", None)


async def run_gcp_inventory_refresh(session_factory, stop: asyncio.Event, *, wait=None, invalidate: bool = True) -> None:
    """Worker-owned GCP inventory refresh; no provider mutations and no GET side effects."""
    if invalidate:
        async with session_factory() as session:
            await invalidate_gcp_inventory(session)
    was_configured = gcp_client.is_configured()
    while not stop.is_set():
        try:
            configured = gcp_client.is_configured()
            if configured:
                async with session_factory() as session:
                    await refresh_gcp_targets(session)
            elif was_configured:
                async with session_factory() as session:
                    await invalidate_gcp_inventory(session)
            was_configured = configured
        except Exception:
            logging.getLogger(__name__).warning("GCP inventory refresh unavailable")
        if wait is not None:
            await wait(60)
        else:
            try:
                await asyncio.wait_for(stop.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass


class ExecutionTargetError(RuntimeError):
    pass


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def target_id(provider: str, provider_instance_id: str) -> str:
    return f"{provider}:{provider_instance_id}"


def observed_artifact_inventory(target, *, compact=False):
    """Last explicit verified download, not discovery of all installed science."""
    import json
    from datetime import timezone
    from pydantic import ValidationError
    from .contracts import ObservedArtifactInventory
    metadata = target.provider_metadata
    if not isinstance(metadata, dict):
        return None
    stored = metadata.get("artifact_inventory")
    if not isinstance(stored, dict) or not stored:
        return None
    raw = dict(stored)
    binding = raw.pop("endpoint_sha256", None)
    artifacts_sha = raw.pop("artifacts_sha256", None)
    if compact:
        raw["artifact_count"] = raw.get("artifact_count", len(raw.get("artifacts", [])))
        raw.pop("artifacts", None)
    else:
        raw.pop("artifact_count", None)
        if "artifacts" not in raw and isinstance(artifacts_sha, str):
            from . import manifest_store
            try:
                loaded = manifest_store.get_json(artifacts_sha)
            except ValueError:
                return None
            if not isinstance(loaded, list):
                return None
            raw["artifacts"] = loaded
    identity = (target.host, target.port, target.username, target.remote_root, target.host_key_sha256)
    try:
        observation = (ArtifactInventoryStatus if compact else ObservedArtifactInventory).model_validate(raw)
    except (ValidationError, TypeError, ValueError):
        # Optional historical observations must not break otherwise healthy
        # target listings. GET neither repairs metadata nor probes the worker.
        return None
    # Freshness is derived, never trusted from the stored projection.
    observation.state = "stale"
    observed = observation.observed_at
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - observed.astimezone(timezone.utc)).total_seconds()
    current = metadata.get("preload")
    if not isinstance(current, dict):
        return observation
    if (0 <= age <= INVENTORY_MAX_AGE_SECONDS and inventory_fresh(target)
            and current.get("operation_id") == observation.operation_id
            and current.get("phase") == "source_download_ready"
            and target.active and target.state == "ready"
            and binding == hashlib.sha256(json.dumps(identity).encode()).hexdigest()):
        observation.state = "download_verified"
    return observation


@overload
def _target_response(target: Any, *, details: Literal[False] = False) -> ExecutionTargetResponse: ...


@overload
def _target_response(target: Any, *, details: Literal[True]) -> ExecutionTargetDetails: ...


def _target_response(target: Any, *, details: bool = False) -> ExecutionTargetResponse | ExecutionTargetDetails:
    metadata = target.provider_metadata or {}
    active_job_ids: list[str] = list(getattr(target, "active_job_ids", ()) or ())
    if target.leased_job_id and target.leased_job_id not in active_job_ids:
        active_job_ids.insert(0, str(target.leased_job_id))
    progress_by_job = dict(metadata.get("job_progress") or {})
    legacy_progress = metadata.get("progress")
    if isinstance(legacy_progress, dict) and legacy_progress.get("job_id") in active_job_ids:
        progress_by_job.setdefault(legacy_progress["job_id"], legacy_progress)
    job_progress = [progress_by_job[key] for key in active_job_ids if key in progress_by_job]
    preload = metadata.get("preload")
    if isinstance(preload, dict):
        if not details:
            raw_preload = preload
            preload = {key: value for key, value in raw_preload.items() if key not in {
                "artifacts", "artifact_progress", "artifacts_sha256", "artifact_progress_sha256",
                "artifacts_count", "artifact_progress_count",
            }}
            preload["artifact_summary"] = metadata.get("preload_artifact_summary") or artifact_summary(raw_preload)
            preload["cached_artifact_count"] = metadata.get(
                "preload_cached_artifact_count",
                raw_preload.get("artifacts_count", len(raw_preload.get("artifacts", []))),
            )
        else:
            from .preloading import hydrate_preload_dict
            preload = hydrate_preload_dict(preload)
    return (ExecutionTargetDetails if details else ExecutionTargetResponse).model_validate(dict(
        artifact_inventory=observed_artifact_inventory(target, compact=not details),
        setup=(target.provider_metadata or {}).get("setup"),
        preload=preload,
        can_remove_from_list=_can_remove_from_list(target),
        active_job_ids=active_job_ids,
        job_progress=job_progress,
        progress=job_progress[0] if job_progress else None,
        id=str(target.id),
        provider=cast(ProviderName, str(target.provider)),
        provider_instance_id=str(target.provider_instance_id),
        name=target.name,
        state=cast(
            Literal["discovered", "probing", "ready", "unavailable", "inactive"],
            str(target.state),
        ),
        active=bool(target.active),
        host=target.host,
        port=target.port,
        username=target.username,
        remote_root=str(target.remote_root),
        host_key_sha256=target.host_key_sha256,
        capabilities={
            **(dict(target.capabilities or {}) if details else compact_capabilities(target.capabilities)),
            **(
                {
                    key: colab_meta[key]
                    for key in _COLAB_NON_SECRET_KEYS
                    if colab_meta.get(key) is not None
                }
                if isinstance((colab_meta := metadata.get("colab")), dict)
                else {}
            ),
            **(
                {
                    key: gcp_meta[key]
                    for key in _GCP_NON_SECRET_KEYS
                    if gcp_meta.get(key) is not None
                }
                if isinstance((gcp_meta := metadata.get("gcp")), dict)
                else {}
            ),
            **(
                {"gpu_vram_mb": measured}
                if (measured := measured_gpu_vram_mb(target.capabilities)) is not None
                else {}
            ),
            "scheduling": {
                "policy": "vram_packing",
                "active_job_ids": active_job_ids,
                "new_work_ready": target_eligible(target),
                "inventory_fresh": inventory_fresh(target),
                "leased_job_id": target.leased_job_id,
                "partition": extract_partition_policy(metadata),
            },
        },
        pricing=dict(target.pricing or {}),
        last_error=target.last_error,
        last_seen_at=target.last_seen_at,
        activated_at=target.activated_at,
        created_at=target.created_at,
        updated_at=target.updated_at,
    ))


# Only identity and runtime observations belong in the routine status transport.
# Full managed manifests and receipt collections remain authoritative in the DB.
STATUS_CAPABILITY_KEYS = (
    "gpu_name", "gpu_count", "gpu_vram_mb", "provider_verified",
    "runner_sha256", "nextflow_launcher_sha256", "container_backend", "critical_runtime_binding",
    "accelerator", "machine_shape", "notebook_url",
    "zone", "machine_type", "provisioning_model", "gcp_status",
    "preempted", "rate_source", "disk_size_gb", "gcp_instance_id",
    "worker_role", "msa_server_profile", "msa_use_env", "intended_packs", "local_ssd_count",
)
STATUS_READINESS_KEYS = (
    "architecture", "free_bytes", "gpus", "cuda_container_verified", "container_qualification",
    "python", "nextflow", "apptainer", "udocker", "container_backend",
    "cuda", "cuda_version", "gpu_count", "gpu_name", "gpu_vram_mb",
    "runner_sha256", "nextflow_launcher_sha256",
)


STATUS_RUNTIME_KEYS = ("state", "release_sha256", "source_revision", "source_tree",
                       "bounded_readiness", "readiness_scope")


def compact_capabilities(raw):
    raw = raw if isinstance(raw, dict) else {}
    result = {key: raw[key] for key in STATUS_CAPABILITY_KEYS if key in raw}
    readiness = raw.get("readiness")
    if isinstance(readiness, dict):
        result["readiness"] = {key: readiness[key] for key in STATUS_READINESS_KEYS
                               if key in readiness and (key == "gpus" or not isinstance(readiness[key], (dict, list)))}
    runtime = raw.get("critical_runtime")
    if isinstance(runtime, dict):
        observed = {key: runtime[key] for key in STATUS_RUNTIME_KEYS if key in runtime}
        if observed:
            result["critical_runtime"] = observed
    return result


def artifact_summary(preload):
    """Same operation-local denominator as the retained progress collection.

    Publication can aggregate typed rows without dumping a second full inventory.
    """
    def field(row, key, default=None):
        return row.get(key, default) if isinstance(row, dict) else getattr(row, key, default)
    activity = field(preload, "artifact_progress") or []
    rows = activity or field(preload, "artifacts") or []
    total_bytes = verified_count = verified_bytes = 0
    for row in rows:
        size = cast(int, field(row, "size_bytes"))
        total_bytes += size
        if not activity or field(row, "state") == "verified":
            verified_count += 1
            verified_bytes += size
    return dict(total_count=len(rows), verified_count=verified_count,
                total_bytes=total_bytes, verified_bytes=verified_bytes)


def _escape_sql_str(value: str) -> str:
    return value.replace("'", "''")


def _pg_jsonb_path(col_sql: str, keys: tuple[str, ...]) -> str:
    expr = f"({col_sql})::jsonb"
    for key in keys:
        expr = f"({expr} -> '{_escape_sql_str(key)}')"
    return expr


class _PortableJsonObject(ColumnElement[str]):
    """Dialect-portable SQL JSON object projection preserving scalar wire types."""

    type = String()
    inherit_cache = True
    _traverse_internals = [
        ("element", InternalTraversal.dp_clauseelement),
        ("keys", InternalTraversal.dp_plain_obj),
        ("prefix_parts", InternalTraversal.dp_plain_obj),
    ]

    def __init__(self, column: Any, keys: tuple[str, ...], prefix: str = "") -> None:
        self.element = column
        self.keys = tuple(str(k) for k in keys)
        self.prefix_parts = tuple(p for p in str(prefix or "").strip(".").split(".") if p)


@compiles(_PortableJsonObject)
@compiles(_PortableJsonObject, "sqlite")
def _compile_portable_json_object_sqlite(element: _PortableJsonObject, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    prefix = ".".join(element.prefix_parts) + "." if element.prefix_parts else ""
    parts: list[str] = []
    for key in element.keys:
        escaped_key = _escape_sql_str(key)
        path = _escape_sql_str(f"$.{prefix}{key}")
        parts.append(
            f"'{escaped_key}', CASE WHEN json_type({col_sql}, '{path}') = 'true' THEN json('true') "
            f"WHEN json_type({col_sql}, '{path}') = 'false' THEN json('false') "
            f"ELSE json_extract({col_sql}, '{path}') END"
        )
    return f"json_object({', '.join(parts)})"


@compiles(_PortableJsonObject, "postgresql")
def _compile_portable_json_object_postgresql(element: _PortableJsonObject, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    parts: list[str] = []
    for key in element.keys:
        escaped_key = _escape_sql_str(key)
        path_expr = _pg_jsonb_path(col_sql, (*element.prefix_parts, key))
        parts.append(f"'{escaped_key}', {path_expr}")
    return f"jsonb_build_object({', '.join(parts)})::text"


class _PortableJsonGroupArray(ColumnElement[str]):
    type = String()
    inherit_cache = True
    _traverse_internals = [("element", InternalTraversal.dp_clauseelement)]

    def __init__(self, expr: Any) -> None:
        self.element = expr


@compiles(_PortableJsonGroupArray)
@compiles(_PortableJsonGroupArray, "sqlite")
def _compile_json_group_array_sqlite(element: _PortableJsonGroupArray, compiler, **kw) -> str:
    return f"json_group_array({compiler.process(element.element, **kw)})"


@compiles(_PortableJsonGroupArray, "postgresql")
def _compile_json_group_array_postgresql(element: _PortableJsonGroupArray, compiler, **kw) -> str:
    return f"COALESCE(json_agg({compiler.process(element.element, **kw)}), '[]'::json)::text"


class _PortableJsonIsObject(ColumnElement[bool]):
    type = Boolean()
    inherit_cache = True
    _traverse_internals = [
        ("element", InternalTraversal.dp_clauseelement),
        ("keys", InternalTraversal.dp_plain_obj),
    ]

    def __init__(self, column: Any, *keys: str) -> None:
        self.element = column
        self.keys = tuple(keys)


@compiles(_PortableJsonIsObject)
@compiles(_PortableJsonIsObject, "sqlite")
def _compile_json_is_object_sqlite(element: _PortableJsonIsObject, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    path = _escape_sql_str("$" + "".join(f".{k}" for k in element.keys))
    return f"json_type({col_sql}, '{path}') = 'object'"


@compiles(_PortableJsonIsObject, "postgresql")
def _compile_json_is_object_postgresql(element: _PortableJsonIsObject, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    return f"jsonb_typeof({_pg_jsonb_path(col_sql, element.keys)}) = 'object'"


class _PortableJsonInt(ColumnElement[int]):
    type = BigInteger()
    inherit_cache = True
    _traverse_internals = [
        ("element", InternalTraversal.dp_clauseelement),
        ("keys", InternalTraversal.dp_plain_obj),
    ]

    def __init__(self, column: Any, *keys: str) -> None:
        self.element = column
        self.keys = tuple(keys)


@compiles(_PortableJsonInt)
@compiles(_PortableJsonInt, "sqlite")
def _compile_json_int_sqlite(element: _PortableJsonInt, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    path = _escape_sql_str("$" + "".join(f".{k}" for k in element.keys))
    return f"json_extract({col_sql}, '{path}')"


@compiles(_PortableJsonInt, "postgresql")
def _compile_json_int_postgresql(element: _PortableJsonInt, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    if len(element.keys) == 1:
        leaf = _escape_sql_str(element.keys[0])
        text_expr = f"(({col_sql})::jsonb ->> '{leaf}')"
    else:
        parent = _pg_jsonb_path(col_sql, element.keys[:-1])
        leaf = _escape_sql_str(element.keys[-1])
        text_expr = f"({parent} ->> '{leaf}')"
    return f"NULLIF({text_expr}, '')::bigint"


class _PortableJsonArrayLength(ColumnElement[int]):
    type = BigInteger()
    inherit_cache = True
    _traverse_internals = [
        ("element", InternalTraversal.dp_clauseelement),
        ("keys", InternalTraversal.dp_plain_obj),
    ]

    def __init__(self, column: Any, *keys: str) -> None:
        self.element = column
        self.keys = tuple(keys)


@compiles(_PortableJsonArrayLength)
@compiles(_PortableJsonArrayLength, "sqlite")
def _compile_json_array_length_sqlite(element: _PortableJsonArrayLength, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    path = _escape_sql_str("$" + "".join(f".{k}" for k in element.keys))
    return f"json_array_length({col_sql}, '{path}')"


@compiles(_PortableJsonArrayLength, "postgresql")
def _compile_json_array_length_postgresql(element: _PortableJsonArrayLength, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    arr = _pg_jsonb_path(col_sql, element.keys)
    return f"CASE WHEN jsonb_typeof({arr}) = 'array' THEN jsonb_array_length({arr})::bigint ELSE NULL END"


class _PortablePreloadSummary(ColumnElement[str]):
    type = String()
    inherit_cache = True
    _traverse_internals = [("element", InternalTraversal.dp_clauseelement)]

    def __init__(self, column: Any) -> None:
        self.element = column


@compiles(_PortablePreloadSummary)
@compiles(_PortablePreloadSummary, "sqlite")
def _compile_preload_summary_sqlite(element: _PortablePreloadSummary, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    return (
        f"coalesce(json_extract({col_sql}, '$.preload_artifact_summary'), "
        f"(SELECT json_object('total_count', count(*), "
        f"'verified_count', coalesce(sum(CASE WHEN json_extract(value, '$.state') = 'verified' "
        f"OR path = '$.preload.artifacts' THEN 1 ELSE 0 END), 0), "
        f"'total_bytes', coalesce(sum(json_extract(value, '$.size_bytes')), 0), "
        f"'verified_bytes', coalesce(sum(CASE WHEN json_extract(value, '$.state') = 'verified' "
        f"OR path = '$.preload.artifacts' THEN json_extract(value, '$.size_bytes') ELSE 0 END), 0)) "
        f"FROM json_each({col_sql}, "
        f"CASE WHEN coalesce(json_array_length({col_sql}, '$.preload.artifact_progress'), 0) > 0 "
        f"THEN '$.preload.artifact_progress' ELSE '$.preload.artifacts' END)))"
    )


@compiles(_PortablePreloadSummary, "postgresql")
def _compile_preload_summary_postgresql(element: _PortablePreloadSummary, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    prog = f"(({col_sql})::jsonb -> 'preload' -> 'artifact_progress')"
    arts = f"(({col_sql})::jsonb -> 'preload' -> 'artifacts')"
    has_prog = f"(CASE WHEN jsonb_typeof({prog}) = 'array' THEN jsonb_array_length({prog}) ELSE 0 END > 0)"
    return (
        f"COALESCE((({col_sql})::jsonb -> 'preload_artifact_summary'), "
        f"(SELECT jsonb_build_object('total_count', count(*), "
        f"'verified_count', COALESCE(sum(CASE WHEN (elem ->> 'state') = 'verified' OR src = 'artifacts' THEN 1 ELSE 0 END), 0), "
        f"'total_bytes', COALESCE(sum(NULLIF(elem ->> 'size_bytes', '')::bigint), 0), "
        f"'verified_bytes', COALESCE(sum(CASE WHEN (elem ->> 'state') = 'verified' OR src = 'artifacts' THEN NULLIF(elem ->> 'size_bytes', '')::bigint ELSE 0 END), 0)) "
        f"FROM (SELECT elem, CASE WHEN {has_prog} THEN 'progress' ELSE 'artifacts' END AS src "
        f"FROM jsonb_array_elements(CASE WHEN {has_prog} THEN {prog} ELSE COALESCE({arts}, '[]'::jsonb) END) AS elem) AS _bms_preload_items))::text"
    )


def _json_object(column, keys, prefix=""):
    return _PortableJsonObject(column, tuple(keys), prefix)


def _shared_job_ids_query():
    return select(_PortableJsonGroupArray(Job.id)).where(
        Job.execution_target_id == ExecutionTarget.id, shared_claim_clause(),
    ).correlate(ExecutionTarget).scalar_subquery()


def status_query(*, include_observations=True):
    """Dialect-portable SQL projection of scalar target metadata before Python decoding.

    New publications carry exact aggregates. Legacy rows use SQL JSON aggregates,
    never full receipt decoding, validation, a migration or a status-time write.
    """
    table = ExecutionTarget.__table__
    columns = [column for column in table.c if column.name not in
               {"capabilities", "provider_metadata"}]
    metadata = ExecutionTarget.provider_metadata
    preload = case((_PortableJsonIsObject(metadata, "preload"),
        _json_object(metadata, (key for key in PreloadStatus.model_fields
                               if key not in {"artifact_summary", "cached_artifact_count"}), "preload.")))
    inventory = case((_PortableJsonIsObject(metadata, "artifact_inventory"),
        _json_object(metadata, (*[key for key in ArtifactInventoryStatus.model_fields if key != "artifact_count"],
                               "endpoint_sha256"), "artifact_inventory.")))
    # COALESCE is lazy in SQLite: current publications do not enumerate receipts.
    summary = _PortablePreloadSummary(metadata)
    capabilities = _json_object(ExecutionTarget.capabilities, STATUS_CAPABILITY_KEYS)
    readiness = _json_object(ExecutionTarget.capabilities, STATUS_READINESS_KEYS, "readiness.")
    runtime = _json_object(ExecutionTarget.capabilities, STATUS_RUNTIME_KEYS, "critical_runtime.")
    columns.append(_shared_job_ids_query().label("active_job_ids"))
    columns.extend((capabilities.label("status_capabilities"), readiness.label("status_readiness"),
                    runtime.label("status_runtime"),
                    _json_object(metadata, ("inventory", "setup", "attachment", "partition", "colab", "gcp", "progress", "job_progress")
                                 if include_observations else ("inventory", "setup", "attachment", "partition", "colab", "gcp")).label("status_metadata")))
    if include_observations:
        columns.extend((preload.label("status_preload"), inventory.label("status_inventory"), summary.label("status_summary"),
            func.coalesce(_PortableJsonInt(metadata, "preload_cached_artifact_count"),
                          _PortableJsonInt(metadata, "preload", "artifacts_count"),
                          _PortableJsonArrayLength(metadata, "preload", "artifacts")).label("cached_count"),
            func.coalesce(_PortableJsonInt(metadata, "artifact_inventory", "artifact_count"),
                          _PortableJsonArrayLength(metadata, "artifact_inventory", "artifacts")).label("inventory_count")))
    # Sampling does not emit target status; it needs only endpoint/runtime identity
    # and the existing telemetry-eligibility evidence, never legacy aggregates.
    return select(*columns)


def _status_row(row):
    value = dict(row)
    value["active_job_ids"] = json.loads(value.get("active_job_ids") or "[]")
    metadata = json.loads(value.pop("status_metadata"))
    # json_object emits null for absent keys; preserve legacy attachment absence.
    metadata = {key: item for key, item in metadata.items() if item is not None}
    preload = value.pop("status_preload", None)
    inventory = value.pop("status_inventory", None)
    summary = value.pop("status_summary", None)
    if summary is not None:
        metadata["preload_artifact_summary"] = json.loads(summary)
        metadata["preload_cached_artifact_count"] = value.pop("cached_count") or 0
    count = value.pop("inventory_count", 0) or 0
    if preload:
        metadata["preload"] = {key: item for key, item in json.loads(preload).items() if item is not None}
    if inventory:
        observed = {key: item for key, item in json.loads(inventory).items() if item is not None}
        if isinstance(observed, dict):
            metadata["artifact_inventory"] = {**observed, "artifact_count": count}
    capabilities = json.loads(value.pop("status_capabilities"))
    capabilities = {key: item for key, item in capabilities.items() if item is not None}
    readiness = json.loads(value.pop("status_readiness"))
    readiness = {key: item for key, item in readiness.items() if item is not None}
    if readiness:
        capabilities["readiness"] = readiness
    runtime = json.loads(value.pop("status_runtime"))
    runtime = {key: item for key, item in runtime.items() if item is not None}
    if runtime:
        capabilities["critical_runtime"] = runtime
    return SimpleNamespace(**value, provider_metadata=metadata, capabilities=capabilities)


def runtime_target_query():
    """Compact SQL projection for scheduler/runtime callers (never loads multi-MB manifests)."""
    metadata = ExecutionTarget.provider_metadata
    return status_query(include_observations=False).add_columns(
        json_text(metadata, "managed_boot_id").label("status_managed_boot_id"),
        json_text(metadata, "artifact_inventory", "selection").label("status_artifact_selection"),
        json_text(metadata, "runtime_inventory").label("status_runtime_inventory"),
    )


def _runtime_target_row(row):
    data = dict(row)
    managed_boot_id = data.pop("status_managed_boot_id", None)
    artifact_selection_raw = data.pop("status_artifact_selection", None)
    runtime_inventory_raw = data.pop("status_runtime_inventory", None)
    target = _status_row(data)
    if managed_boot_id is not None:
        target.provider_metadata["managed_boot_id"] = managed_boot_id
    if artifact_selection_raw is not None:
        try:
            selection = (
                json.loads(artifact_selection_raw)
                if isinstance(artifact_selection_raw, str)
                else artifact_selection_raw
            )
            if isinstance(selection, dict):
                target.provider_metadata["artifact_inventory"] = {"selection": selection}
        except (ValueError, TypeError):
            pass
    if runtime_inventory_raw is not None:
        try:
            rt_inv = (
                json.loads(runtime_inventory_raw)
                if isinstance(runtime_inventory_raw, str)
                else runtime_inventory_raw
            )
            if isinstance(rt_inv, dict):
                target.provider_metadata["runtime_inventory"] = rt_inv
        except (ValueError, TypeError):
            pass
    return target


async def get_compact_target(session: AsyncSession, execution_target_id: str) -> Any:
    """Compact read of one target without loading multi-MB manifest/artifact JSON blobs."""
    row = (
        await session.execute(
            runtime_target_query().where(ExecutionTarget.id == execution_target_id)
        )
    ).mappings().one_or_none()
    if row is None:
        raise ExecutionTargetError("Execution target does not exist")
    return _runtime_target_row(row)


async def get_ready_target_compact(session: AsyncSession, execution_target_id: str) -> Any:
    """Compact admission read for scheduler/runtime paths."""
    target = await get_compact_target(session, execution_target_id)
    if not target_eligible(target):
        raise ExecutionTargetError("Execution target is not active and ready")
    return target


async def list_ready_targets_compact(session: AsyncSession) -> list[Any]:
    """Compact admission listing of active ready targets without bulk JSON decoding."""
    rows = [
        _runtime_target_row(row)
        for row in (
            await session.execute(
                runtime_target_query()
                .where(ExecutionTarget.active.is_(True), ExecutionTarget.state == "ready")
                .order_by(ExecutionTarget.id.asc())
            )
        ).mappings()
    ]
    return [row for row in rows if target_eligible(row)]


async def _status_rows(session, *, identifier=None, order=False):
    query = status_query()
    if identifier is not None:
        query = query.where(ExecutionTarget.id == identifier)
    if order:
        query = query.where(or_(ExecutionTarget.active.is_(True), ~target_idle_clause(),
                                ExecutionTarget.provider_metadata["inventory"]["present"].as_boolean().is_(True)))
        query = query.where(or_(
            func.coalesce(ExecutionTarget.provider_metadata["dismissed_from_list"].as_boolean(), False).is_(False),
            ExecutionTarget.active.is_(True),
            ExecutionTarget.provider_metadata["inventory"]["present"].as_boolean().is_(True),
        ))
        query = query.order_by(ExecutionTarget.active.desc(), ExecutionTarget.updated_at.desc())
    return [_status_row(row) for row in (await session.execute(query)).mappings()]


async def target_status(session, identifier):
    rows = await _status_rows(session, identifier=identifier)
    if not rows:
        raise ExecutionTargetError("Execution target does not exist")
    return _target_response(rows[0])


async def artifact_page(session, identifier, *, offset=0, limit=100, operation_id=None, collection="cached"):
    """Page the retained current operation, in publication order, in one snapshot."""
    if offset < 0 or not 1 <= limit <= 250 or collection not in {"progress", "cached"}:
        raise ExecutionTargetError("Invalid artifact page bounds or collection")
    is_preload = operation_id is not None
    prefix = "$.preload" if is_preload else "$.artifact_inventory"
    path = prefix + (".artifact_progress" if is_preload and collection == "progress" else ".artifacts")
    # A bounded correlated subquery never returns the complete collection to Python.
    members = func.json_each(ExecutionTarget.provider_metadata, path).table_valued("key", "value")
    page = (select(members.c.value).order_by(members.c.key.cast(Integer)).limit(limit).offset(offset)
            .correlate(ExecutionTarget).subquery())
    items = (select(func.coalesce(func.json_group_array(func.json(page.c.value)), "[]"))
             .correlate(ExecutionTarget).scalar_subquery())
    query = select(items.label("items"),
        func.json_extract(ExecutionTarget.provider_metadata, path + "_sha256").label("items_sha256"),
        func.coalesce(func.json_array_length(ExecutionTarget.provider_metadata, path), 0).label("total_count"),
        func.json_extract(ExecutionTarget.provider_metadata, prefix + ".operation_id").label("operation_id"),
        func.coalesce(func.json_extract(ExecutionTarget.provider_metadata, "$.preload.sequence"), 0).label("sequence")
        ).where(ExecutionTarget.id == identifier)
    row = (await session.execute(query)).mappings().first()
    if row is None:
        raise ExecutionTargetError("Execution target does not exist")
    if is_preload and row["operation_id"] != operation_id:
        raise ExecutionTargetError("Preload operation does not exist")
    items_sha = row["items_sha256"]
    if isinstance(items_sha, str) and items_sha:
        from . import manifest_store
        try:
            all_items = manifest_store.get_json(items_sha)
        except ValueError as exc:
            raise ExecutionTargetError("Stored artifact page is invalid") from exc
        if not isinstance(all_items, list):
            raise ExecutionTargetError("Stored artifact page is invalid")
        page_items = all_items[offset:offset + limit]
        total_count = len(all_items)
    else:
        page_items = json.loads(row["items"])
        total_count = row["total_count"]
    value = dict(items=page_items, total_count=total_count, offset=offset,
                 limit=limit, operation_id=row["operation_id"])
    if is_preload:
        value["sequence"] = row["sequence"]
    from pydantic import ValidationError
    try:
        return (PreloadArtifactPage if is_preload else CachedArtifactPage).model_validate(value)
    except ValidationError as exc:
        raise ExecutionTargetError("Stored artifact page is invalid") from exc


def _pricing(instance: DiscoveredExecutionTarget) -> dict[str, Any]:
    return {
        "currency": "USD",
        "hourly_rate": instance.hourly_rate_usd,
        "provider_started_at": (
            instance.started_at.isoformat() if instance.started_at is not None else None
        ),
        "billing_continues_after_deactivation": True,
    }


def _capabilities(instance: DiscoveredExecutionTarget) -> dict[str, Any]:
    caps: dict[str, Any] = {
        "gpu_name": instance.gpu_name,
        "gpu_count": instance.gpu_count,
        "gpu_vram_mb": instance.gpu_vram_mb,
        "provider_verified": instance.verified,
    }
    for key in (*_COLAB_NON_SECRET_KEYS, *_GCP_NON_SECRET_KEYS):
        value = getattr(instance, key, None)
        if value is not None:
            caps[key] = list(value) if isinstance(value, list) else value
    return caps


def _colab_metadata(instance: DiscoveredExecutionTarget) -> dict[str, Any]:
    return {
        key: value
        for key in _COLAB_NON_SECRET_KEYS
        if (value := getattr(instance, key, None)) is not None
    }


def _gcp_metadata(instance: DiscoveredExecutionTarget) -> dict[str, Any]:
    return {
        key: (list(value) if isinstance(value, list) else value)
        for key in _GCP_NON_SECRET_KEYS
        if (value := getattr(instance, key, None)) is not None
    }


def _optional_float(value: str) -> float | None:
    normalized = value.strip().lower()
    if normalized in {"", "n/a", "na", "[not supported]"}:
        return None
    return float(value)


async def list_targets(session: AsyncSession) -> list[ExecutionTargetResponse]:
    rows = await _status_rows(session, order=True)
    any_row = bool(rows) or (await session.scalar(select(ExecutionTarget.id).limit(1))) is not None
    if not any_row:
        if not _has_fresh_empty_inventory(session):
            active_providers = configured_providers()
            if len(active_providers) == 1:
                label = _provider_label(active_providers[0].name)
                raise ExecutionTargetError(f"{label} inventory is unknown or expired; placement is unavailable")
            if len(active_providers) > 1:
                labels = ", ".join(_provider_label(p.name) for p in active_providers)
                raise ExecutionTargetError(
                    f"Remote provider inventory ({labels}) is unknown or expired; placement is unavailable"
                )
            raise ExecutionTargetError("Remote provider inventory is unknown or expired; placement is unavailable")
    # A stale/unreachable member cannot hide the rest of the fleet or retained
    # ownership. Per-target admission remains fail-closed in get_ready_target.
    return [_target_response(row) for row in rows if row.active or row.leased_job_id or row.active_job_ids
            or (row.provider_metadata or {}).get("inventory", {}).get("present") is True]


async def get_target(session: AsyncSession, execution_target_id: str) -> ExecutionTarget:
    """Identity lookup for observation/control; not new-work admission authority."""
    row = (await session.execute(select(ExecutionTarget, _shared_job_ids_query()).where(
        ExecutionTarget.id == execution_target_id,
    ).execution_options(populate_existing=True))).one_or_none()
    if row is None:
        raise ExecutionTargetError("Execution target does not exist")
    target, active_job_ids = row
    setattr(target, "active_job_ids", json.loads(active_job_ids or "[]"))
    return target


async def submission_target_fields(
    session: AsyncSession, execution_target_id: str | None, *, parent_job: Job | None = None,
) -> dict[str, Any]:
    """Shared typed-submission placement; no GPU index or scientific mutation.

    Admission is separate from existing-attempt control. Computational follow-ons
    retain their parent's target and immutable source, never fall back to Local.
    """
    target_id = execution_target_id
    if target_id is not None and (not isinstance(target_id, str) or not target_id.strip() or len(target_id) > 160):
        raise ExecutionTargetError("execution_target_id must be a nonempty target identity or null")
    if parent_job is not None and target_id != parent_job.execution_target_id:
        raise ExecutionTargetError("Child execution_target_id must match the parent Job")
    fields = {"execution_target_id": target_id}
    if target_id is None:
        return fields
    if not is_execution_target_pool(target_id):
        target = await session.get(ExecutionTarget, target_id, populate_existing=True)
        if target is None or not target_eligible(target):
            raise ExecutionTargetError("execution_target_id is not an active ready execution target")
    if parent_job is not None:
        revision, tree = parent_job.execution_source_revision, parent_job.execution_source_tree
        if not revision or not tree:
            raise ExecutionTargetError("Remote parent Job is missing its immutable source identity")
    else:
        from .bundle import current_source_identity
        revision, tree = current_source_identity()
    fields.update(execution_source_revision=revision, execution_source_tree=tree)
    return fields


async def get_ready_target(session: AsyncSession, execution_target_id: str) -> ExecutionTarget:
    """New-work admission only; existing attempts use their persisted control binding."""
    target = await get_target(session, execution_target_id)
    if not target_eligible(target):
        raise ExecutionTargetError("Execution target is not active and ready")
    return target


_default_get_ready_target = get_ready_target
_default_list_ready_targets = list_ready_targets


def blocking_job_clause():
    # Finished remote work awaiting an explicit local pull owns no worker lease.
    pending_return = (
        (func.coalesce(Job.awaiting_stage, "") == "remote_results")
        & func.coalesce(Job.remote_state, "").in_(("results_available", "result_pull_failed", "returning"))
    )
    # Projected component rows (id='component:...') are read-only logical children
    # projected from an enclosing root/parent Job; they never own a worker lease
    # independently of their parent Job (which is checked directly).
    projected_component = Job.id.like("component:%")
    return (
        Job.status.notin_(("completed", "failed", "cancelled", "canceled"))
        & ~pending_return
        & ~projected_component
    )


async def _has_nonterminal_jobs(session: AsyncSession, execution_target_id: str) -> bool:
    job_id = await session.scalar(
        select(Job.id)
        .where(
            Job.execution_target_id == execution_target_id,
            blocking_job_clause(),
        )
        .limit(1)
    )
    return job_id is not None


async def _has_preparation_conflicts(session: AsyncSession, execution_target_id: str) -> bool:
    """Preparation may coexist with queued work, never with an owned attempt.

    Keep deactivation's broad nonterminal protection separate. Pausing a pristine
    queued Job does not give it worker ownership, and preparation must not change
    that pause or the Job's existing launch approval.
    """
    unclaimed = (
        (Job.status == "queued") & (Job.queue_status == "queued")
        & Job.started_at.is_(None) & Job.nextflow_run_id.is_(None)
        & Job.remote_attempt_id.is_(None) & Job.assigned_gpu.is_(None)
        & func.coalesce(Job.remote_state, "").in_(("", "queued", "waiting_target",
            "waiting_remote_worker", "waiting_remote_capacity", "waiting_remote_gpu", "waiting_remote_telemetry"))
        & Job.provenance["remote_execution_assignment"].as_string().is_(None)
    )
    return await session.scalar(select(Job.id).where(
        Job.execution_target_id == execution_target_id,
        blocking_job_clause(), ~unclaimed,
    ).limit(1)) is not None


async def refresh_vast_targets(session: AsyncSession) -> ExecutionTargetInventoryResponse:
    # Fetch and publication are one ordered operation shared by Discover/attach/lifespan.
    async with _cross_process_inventory_lock(session):
        return await _refresh_vast_targets(session)


def _collect_vast_host_port_candidates(
    host: Any,
    port: Any,
    attachment_host: Any = None,
    attachment_port: Any = None,
) -> set[tuple[str, int]]:
    candidates: set[tuple[str, int]] = set()
    for raw_host, raw_port in ((host, port), (attachment_host, attachment_port)):
        clean_host = str(raw_host or "").strip()
        if not clean_host or isinstance(raw_port, bool):
            continue
        try:
            clean_port = int(raw_port)
        except (TypeError, ValueError):
            continue
        if 1 <= clean_port <= 65535:
            candidates.add((clean_host, clean_port))
    return candidates


async def _prune_unowned_vast_host_keys(
    session: AsyncSession,
    candidates: set[tuple[str, int]],
    *,
    exclude_target_id: str | None = None,
) -> None:
    """Prune direct-SSH (Vast/GCP) host keys once no active or pinned-present target owns the endpoint."""
    if not candidates:
        return
    stmt = select(
        ExecutionTarget.id,
        ExecutionTarget.host,
        ExecutionTarget.port,
        ExecutionTarget.active,
        ExecutionTarget.host_key_sha256,
        json_text(ExecutionTarget.provider_metadata, "attachment", "host"),
        json_text(ExecutionTarget.provider_metadata, "attachment", "port"),
        json_text(ExecutionTarget.provider_metadata, "inventory", "present"),
    ).where(ExecutionTarget.provider != "colab")
    if exclude_target_id is not None:
        stmt = stmt.where(ExecutionTarget.id != exclude_target_id)
    owned_endpoints: set[tuple[str, int]] = set()
    for row in (await session.execute(stmt)).all():
        _, row_host, row_port, row_active, row_key, att_host, att_port, inv_present = row
        is_present = inv_present in (True, 1, "true")
        if row_active or (is_present and row_key is not None):
            owned_endpoints.update(_collect_vast_host_port_candidates(row_host, row_port, att_host, att_port))
    for host, port in sorted(candidates - owned_endpoints):
        try:
            await prune_host_key(host, port)
        except Exception:
            logging.getLogger(__name__).warning(
                "Failed pruning direct SSH host key for %s:%s", host, port, exc_info=True
            )


async def _refresh_vast_targets(session: AsyncSession) -> ExecutionTargetInventoryResponse:
    try:
        inventory = await list_owned_instances()
    except VastInventoryError as exc:
        await invalidate_vast_inventory(session)
        raise ExecutionTargetError(str(exc)) from exc
    if not inventory.available:
        await invalidate_vast_inventory(session)
        return inventory
    now = datetime.utcnow()
    present_ids = {target_id("vast", instance.provider_instance_id) for instance in inventory.instances}
    absent = {"status": "complete", "present": False, "running": False, "checked_at": now.isoformat()}
    absent_prune_candidates: set[tuple[str, int]] = set()
    all_absent_endpoints: set[tuple[str, int]] = set()
    existing_vast_rows = (await session.execute(
        select(
            ExecutionTarget.id,
            ExecutionTarget.host,
            ExecutionTarget.port,
            ExecutionTarget.host_key_sha256,
            ExecutionTarget.active,
            ExecutionTarget.state,
            ExecutionTarget.last_error,
            json_text(ExecutionTarget.provider_metadata, "attachment", "host"),
            json_text(ExecutionTarget.provider_metadata, "attachment", "port"),
            json_text(ExecutionTarget.provider_metadata, "inventory", "status"),
            json_text(ExecutionTarget.provider_metadata, "inventory", "present"),
            json_text(ExecutionTarget.provider_metadata, "inventory", "running"),
            json_text(ExecutionTarget.provider_metadata, "dismissed_from_list"),
            (~target_idle_clause()).label("has_claims"),
        ).where(ExecutionTarget.provider == "vast")
    )).all()
    for (
        identifier, row_host, row_port, row_key, row_active, row_state, row_last_error,
        att_host, att_port, prev_status, prev_present, prev_running, dismissed, has_claims,
    ) in existing_vast_rows:
        if identifier in present_ids:
            continue
        endpoints = _collect_vast_host_port_candidates(row_host, row_port, att_host, att_port)
        all_absent_endpoints.update(endpoints)
        if row_key is not None and prev_present not in (False, 0, "false"):
            absent_prune_candidates.update(endpoints)
        if _is_unchanged_absent_target(
            active=row_active,
            state=row_state,
            last_error=row_last_error,
            inv_status=prev_status,
            inv_present=prev_present,
            inv_running=prev_running,
            expected_error="Absent from complete owned Vast inventory",
        ) and (bool(dismissed) or not bool(has_claims)):
            continue
        # Same values as before, written without loading the row's historical evidence.
        await session.execute(update(ExecutionTarget).where(ExecutionTarget.id == identifier).values(
            provider_metadata=func.json_set(ExecutionTarget.provider_metadata, "$.inventory", func.json(json.dumps(absent))),
            active=False, state="inactive", last_error="Absent from complete owned Vast inventory",
        ).execution_options(synchronize_session=False))
        await session.commit()
    _write_session_empty_inventory_checked_at(session, now)
    for instance in inventory.instances:
        identifier = target_id("vast", instance.provider_instance_id)
        existing_row = (await session.execute(
            select(
                ExecutionTarget.id,
                ExecutionTarget.host,
                ExecutionTarget.port,
                ExecutionTarget.active,
                ExecutionTarget.host_key_sha256,
            ).where(ExecutionTarget.id == identifier)
        )).one_or_none()
        if existing_row is None or existing_row.host_key_sha256 is None:
            new_endpoints = _collect_vast_host_port_candidates(instance.host, instance.port)
            absent_prune_candidates.update(new_endpoints & all_absent_endpoints)
        inventory_payload = {
            "status": "complete",
            "present": True,
            "ssh_endpoints": [e.model_dump() for e in instance.ssh_endpoints],
            "running": instance.provider_state in RUNNING_PROVIDER_STATES,
            "checked_at": now.isoformat(),
        }
        if existing_row is None:
            target = ExecutionTarget(
                id=identifier,
                provider="vast",
                provider_instance_id=instance.provider_instance_id,
                name=instance.name,
                state="discovered",
                active=False,
                host=instance.host,
                port=instance.port,
                username=instance.username or "root",
                capabilities=_capabilities(instance),
                pricing=_pricing(instance),
                provider_metadata={"inventory": inventory_payload},
                last_seen_at=now,
                created_at=now,
                updated_at=now,
                last_error=(
                    f"Provider state is {instance.provider_state}"
                    if instance.provider_state not in RUNNING_PROVIDER_STATES
                    else None
                ),
            )
            session.add(target)
            await session.commit()
            continue

        current_host, current_port, current_active = existing_row.host, existing_row.port, existing_row.active
        # A provider-advertised selected route remains authoritative across
        # refreshes. Do not reset a successfully selected proxy to dead direct SSH.
        if (current_host, current_port) in {(e.host, e.port) for e in instance.ssh_endpoints}:
            instance.host, instance.port = current_host, current_port
        endpoint_changed = (current_host, current_port) != (instance.host, instance.port)
        # Evaluate leases and JSON merges in SQL so concurrent API/worker writes
        # (setup, attachment, preload, managed_inventory, partition) are never clobbered.
        unleased = target_idle_clause()
        values: dict[str, Any] = {
            "host": case((unleased, instance.host), else_=ExecutionTarget.host),
            "port": case((unleased, instance.port), else_=ExecutionTarget.port),
            "username": case((unleased, func.coalesce(ExecutionTarget.username, instance.username or "root")),
                             else_=ExecutionTarget.username),
            "name": instance.name,
            "capabilities": func.json_patch(
                func.coalesce(ExecutionTarget.capabilities, "{}"),
                func.json(json.dumps(_capabilities(instance))),
            ),
            "pricing": _pricing(instance),
            "provider_metadata": func.json_set(
                func.json_remove(func.coalesce(ExecutionTarget.provider_metadata, "{}"), "$.dismissed_from_list"),
                "$.inventory",
                func.json(json.dumps(inventory_payload)),
            ),
            "last_seen_at": now,
            "updated_at": now,
        }
        if endpoint_changed and (instance.host is not None or current_active):
            values["active"] = False
            values["state"] = "unavailable"
            values["last_error"] = (
                "Provider SSH endpoint changed; attachment required"
                if instance.host is not None
                else "Provider SSH endpoint unavailable; attachment required"
            )
        if instance.provider_state not in RUNNING_PROVIDER_STATES:
            values["state"] = (
                "unavailable"
                if values.get("active") is False and endpoint_changed
                else case((ExecutionTarget.active.is_(True), "unavailable"), else_="discovered")
            )
            values["last_error"] = f"Provider state is {instance.provider_state}"
        await session.execute(
            update(ExecutionTarget)
            .where(ExecutionTarget.id == identifier)
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
    await _prune_unowned_vast_host_keys(session, absent_prune_candidates)
    return inventory


async def _upsert_colab_target(
    session: AsyncSession,
    instance: DiscoveredExecutionTarget,
    now: datetime,
    *,
    reset_inactive: bool = False,
) -> str:
    """Atomically upsert one Colab runtime row without clobbering partition/setup/preload."""
    identifier = target_id("colab", instance.provider_instance_id)
    inv_payload = {
        "status": "complete",
        "present": True,
        "ssh_endpoints": [e.model_dump() for e in instance.ssh_endpoints],
        "running": instance.provider_state in RUNNING_PROVIDER_STATES,
        "checked_at": now.isoformat(),
    }
    colab_meta = _colab_metadata(instance)
    caps_patch = _capabilities(instance)
    pricing_payload = _pricing(instance)

    existing = (await session.execute(
        select(
            ExecutionTarget.id,
            ExecutionTarget.host,
            ExecutionTarget.port,
            ExecutionTarget.active,
            ExecutionTarget.state,
        ).where(ExecutionTarget.id == identifier)
    )).mappings().one_or_none()

    if existing is None:
        initial_metadata: dict[str, Any] = {"inventory": inv_payload}
        if colab_meta:
            initial_metadata["colab"] = colab_meta
        initial_error = (
            None
            if instance.provider_state in RUNNING_PROVIDER_STATES
            else f"Provider state is {instance.provider_state}"
        )
        target = ExecutionTarget(
            id=identifier,
            provider="colab",
            provider_instance_id=instance.provider_instance_id,
            name=instance.name,
            state="discovered",
            active=False,
            host=instance.host,
            port=instance.port,
            username=instance.username or "root",
            capabilities=caps_patch,
            pricing=pricing_payload,
            provider_metadata=initial_metadata,
            last_error=initial_error,
            last_seen_at=now,
            created_at=now,
            updated_at=now,
        )
        session.add(target)
        try:
            await session.commit()
            return identifier
        except IntegrityError:
            await session.rollback()
            existing = (await session.execute(
                select(
                    ExecutionTarget.id,
                    ExecutionTarget.host,
                    ExecutionTarget.port,
                    ExecutionTarget.active,
                    ExecutionTarget.state,
                ).where(ExecutionTarget.id == identifier)
            )).mappings().one_or_none()
            if existing is None:
                raise

    existing_host = existing["host"]
    existing_port = existing["port"]
    if (existing_host, existing_port) in {(e.host, e.port) for e in instance.ssh_endpoints}:
        instance.host, instance.port = existing_host, existing_port
    endpoint_changed = (existing_host, existing_port) != (instance.host, instance.port)
    unleased = target_idle_clause()

    meta_base = func.json_remove(
        func.coalesce(ExecutionTarget.provider_metadata, "{}"),
        "$.dismissed_from_list",
    )
    if colab_meta:
        meta_expr = func.json_set(
            meta_base,
            "$.inventory", func.json(json.dumps(inv_payload)),
            "$.colab", func.json_patch(
                func.coalesce(func.json_extract(ExecutionTarget.provider_metadata, "$.colab"), "{}"),
                func.json(json.dumps(colab_meta)),
            ),
        )
    else:
        meta_expr = func.json_set(
            meta_base,
            "$.inventory", func.json(json.dumps(inv_payload)),
        )

    cap_args: list[Any] = []
    for key, value in caps_patch.items():
        cap_args.extend((f"$.{key}", func.json(json.dumps(value))))
    caps_expr = func.json_set(func.coalesce(ExecutionTarget.capabilities, "{}"), *cap_args)

    values: dict[str, Any] = {
        "host": case((unleased, instance.host), else_=ExecutionTarget.host),
        "port": case((unleased, instance.port), else_=ExecutionTarget.port),
        "username": case(
            (unleased, func.coalesce(ExecutionTarget.username, instance.username or "root")),
            else_=ExecutionTarget.username,
        ),
        "capabilities": caps_expr,
        "pricing": pricing_payload,
        "provider_metadata": meta_expr,
        "last_seen_at": now,
        "updated_at": now,
    }
    if instance.name is not None:
        values["name"] = instance.name
    if endpoint_changed and existing_host is not None:
        values["active"] = False
        values["state"] = "unavailable"
        values["last_error"] = "Provider SSH endpoint changed; attachment required"
    elif instance.provider_state not in RUNNING_PROVIDER_STATES:
        values["state"] = case((ExecutionTarget.active.is_(True), "unavailable"), else_="discovered")
        values["last_error"] = f"Provider state is {instance.provider_state}"
    elif reset_inactive:
        values["state"] = case((ExecutionTarget.state == "inactive", "discovered"), else_=ExecutionTarget.state)
        values["last_error"] = case((ExecutionTarget.state == "inactive", None), else_=ExecutionTarget.last_error)

    await session.execute(
        update(ExecutionTarget)
        .where(ExecutionTarget.id == identifier)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return identifier


async def refresh_colab_targets(session: AsyncSession) -> ExecutionTargetInventoryResponse:
    """Serialized Colab owned-runtime refresh with cross-process locking and atomic SQLite JSON updates."""
    async with _cross_process_inventory_lock(session):
        return await _refresh_colab_targets(session)


async def _refresh_colab_targets(session: AsyncSession) -> ExecutionTargetInventoryResponse:
    global _colab_empty_inventory_checked_at
    try:
        inventory = await get_provider("colab").list_owned_instances()
    except colab_client.ColabInventoryError as exc:
        await invalidate_colab_inventory(session)
        raise ExecutionTargetError(str(exc)) from exc
    if not inventory.available:
        await invalidate_colab_inventory(session)
        return inventory
    now = datetime.utcnow()
    present_ids = {target_id("colab", instance.provider_instance_id) for instance in inventory.instances}
    absent = {"status": "complete", "present": False, "running": False, "checked_at": now.isoformat()}
    existing_colab_rows = (await session.execute(
        select(
            ExecutionTarget.id,
            ExecutionTarget.provider_instance_id,
            ExecutionTarget.active,
            ExecutionTarget.state,
            ExecutionTarget.last_error,
            json_text(ExecutionTarget.provider_metadata, "inventory", "status"),
            json_text(ExecutionTarget.provider_metadata, "inventory", "present"),
            json_text(ExecutionTarget.provider_metadata, "inventory", "running"),
            json_text(ExecutionTarget.provider_metadata, "dismissed_from_list"),
            (~target_idle_clause()).label("has_claims"),
        ).where(ExecutionTarget.provider == "colab")
    )).all()
    for (
        identifier, ep, row_active, row_state, row_last_error,
        prev_status, prev_present, prev_running, dismissed, has_claims,
    ) in existing_colab_rows:
        if identifier in present_ids:
            continue
        if _is_unchanged_absent_target(
            active=row_active,
            state=row_state,
            last_error=row_last_error,
            inv_status=prev_status,
            inv_present=prev_present,
            inv_running=prev_running,
            expected_error="Absent from complete owned Colab inventory",
        ) and (bool(dismissed) or not bool(has_claims)):
            continue
        await session.execute(update(ExecutionTarget).where(ExecutionTarget.id == identifier).values(
            provider_metadata=func.json_set(
                func.coalesce(ExecutionTarget.provider_metadata, "{}"),
                "$.inventory",
                func.json(json.dumps(absent)),
            ),
            active=False,
            state="inactive",
            last_error="Absent from complete owned Colab inventory",
            updated_at=now,
        ).execution_options(synchronize_session=False))
        await session.commit()
        was_already_inactive_absent = (
            not bool(row_active)
            and row_state == "inactive"
            and prev_present in (False, 0, "false")
        )
        if ep and not was_already_inactive_absent:
            try:
                from .colab_proxy_bridge import colab_control_master
                await colab_control_master.close_master(ep)
            except Exception:
                logging.getLogger(__name__).warning(
                    "Failed closing Colab ControlMaster for vanished runtime %s", ep, exc_info=True
                )
            try:
                colab_client.remove_proxy_credentials(ep)
            except Exception:
                logging.getLogger(__name__).warning(
                    "Failed removing proxy credentials for vanished runtime %s", ep, exc_info=True
                )
    _colab_empty_inventory_checked_at = now
    _write_empty_inventory_checked_at("colab", now)
    for instance in inventory.instances:
        await _upsert_colab_target(session, instance, now)
    return inventory


async def get_colab_usage() -> ColabAccountUsage:
    try:
        return await colab_client.get_account_usage()
    except colab_client.ColabInventoryError as exc:
        raise ExecutionTargetError(str(exc)) from exc


async def create_colab_runtime(
    session: AsyncSession,
    request: ColabCreateRuntimeRequest,
) -> ExecutionTargetResponse:
    if request.confirm is not True:
        raise ValueError("Explicit confirmation (confirm=true) is required to start a Colab GPU runtime")
    try:
        instance = await colab_client.create_runtime(
            gpu=request.gpu,
            high_mem=request.high_mem,
            name=request.name,
        )
    except colab_client.ColabInventoryError as exc:
        raise ExecutionTargetError(str(exc)) from exc
    async with _cross_process_inventory_lock(session):
        now = datetime.utcnow()
        identifier = await _upsert_colab_target(session, instance, now, reset_inactive=True)
    return await target_status(session, identifier)


async def stop_colab_runtime(
    session: AsyncSession,
    endpoint: str,
    request: ColabStopRuntimeRequest | None = None,
    *,
    confirm: bool | None = None,
    force: bool | None = None,
) -> ColabStopRuntimeResponse:
    effective_confirm = (
        confirm if confirm is not None else (request.confirm if request is not None else False)
    )
    effective_force = (
        force if force is not None else (request.force if request is not None else False)
    )
    if effective_confirm is not True:
        raise ValueError("Explicit confirmation (confirm=true) is required to stop a Colab GPU runtime")
    try:
        clean_endpoint = colab_client._validate_endpoint(endpoint)
    except colab_client.ColabInventoryError as exc:
        raise ValueError(str(exc)) from exc
    identifier = target_id("colab", clean_endpoint)

    async with _cross_process_inventory_lock(session):
        if await _has_nonterminal_jobs(session, identifier) or await has_target_claims(session, identifier):
            raise ExecutionTargetError("Colab runtime has active jobs or claims; cannot stop runtime")
        returning_job = await session.scalar(
            select(Job.id).where(
                Job.execution_target_id == identifier,
                or_(
                    Job.remote_state == "returning",
                    Job.provenance["remote_diagnostics"]["state"].as_string() == "returning",
                ),
            ).limit(1)
        )
        if returning_job is not None:
            raise ExecutionTargetError(
                "Colab runtime has an active result pull in progress; wait or cancel the pull before stopping"
            )
        if not effective_force:
            unpulled_job = await session.scalar(
                select(Job.id).where(
                    Job.execution_target_id == identifier,
                    Job.remote_state.in_(("results_available", "result_pull_failed")),
                ).limit(1)
            )
            if unpulled_job is not None:
                raise ExecutionTargetError(
                    "Colab runtime has unpulled remote results; pull results first or confirm stop with force=true"
                )

        row_exists = (
            await session.scalar(select(ExecutionTarget.id).where(ExecutionTarget.id == identifier))
        ) is not None
        # Release any read transaction before acquiring the atomic SQLite write fence.
        await session.rollback()

        if row_exists:
            no_blocking_jobs = ~exists(
                select(Job.id).where(
                    Job.execution_target_id == ExecutionTarget.id,
                    blocking_job_clause(),
                )
            )
            no_returning_jobs = ~exists(
                select(Job.id).where(
                    Job.execution_target_id == ExecutionTarget.id,
                    or_(
                        Job.remote_state == "returning",
                        Job.provenance["remote_diagnostics"]["state"].as_string() == "returning",
                    ),
                )
            )
            fence_clauses = [
                ExecutionTarget.id == identifier,
                target_idle_clause(),
                ExecutionTarget.state != "probing",
                preload_idle_clause(),
                no_blocking_jobs,
                no_returning_jobs,
            ]
            if not effective_force:
                no_unpulled_jobs = ~exists(
                    select(Job.id).where(
                        Job.execution_target_id == ExecutionTarget.id,
                        Job.remote_state.in_(("results_available", "result_pull_failed")),
                    )
                )
                fence_clauses.append(no_unpulled_jobs)
            fenced = await session.execute(
                update(ExecutionTarget)
                .where(*fence_clauses)
                .values(
                    active=False,
                    state="inactive",
                    last_error="Stopping Colab runtime",
                    updated_at=datetime.utcnow(),
                )
                .execution_options(synchronize_session=False)
            )
            if fenced.rowcount != 1:
                await session.rollback()
                raise ExecutionTargetError(
                    "Colab runtime has active setup, preload, pull, or execution; cannot stop runtime"
                )
            await session.commit()

        try:
            await colab_client.stop_runtime(clean_endpoint)
        except colab_client.ColabInventoryError as exc:
            if row_exists:
                await session.execute(
                    update(ExecutionTarget)
                    .where(ExecutionTarget.id == identifier)
                    .values(
                        active=False,
                        state="inactive",
                        last_error=f"Colab runtime stop failed: {exc}"[:500],
                        updated_at=datetime.utcnow(),
                    )
                    .execution_options(synchronize_session=False)
                )
                await session.commit()
            try:
                from .colab_proxy_bridge import colab_control_master
                await colab_control_master.close_master(clean_endpoint)
            except Exception:
                pass
            raise ExecutionTargetError(str(exc)) from exc

        try:
            from .colab_proxy_bridge import colab_control_master
            await colab_control_master.close_master(clean_endpoint)
        except Exception:
            logging.getLogger(__name__).warning(
                "Failed closing Colab ControlMaster after stop for %s", clean_endpoint, exc_info=True
            )
        try:
            await prune_host_key(f"colab.{clean_endpoint}", 22)
        except Exception:
            logging.getLogger(__name__).warning(
                "Failed pruning Colab SSH host key after stop for %s", clean_endpoint, exc_info=True
            )
        try:
            colab_client.remove_proxy_credentials(clean_endpoint)
        except Exception:
            logging.getLogger(__name__).warning(
                "Failed removing Colab proxy credentials after stop for %s", clean_endpoint, exc_info=True
            )

        now = datetime.utcnow()
        absent = {
            "status": "complete",
            "present": False,
            "running": False,
            "checked_at": now.isoformat(),
        }
        await session.execute(
            update(ExecutionTarget)
            .where(ExecutionTarget.id == identifier)
            .values(
                provider_metadata=func.json_set(
                    func.coalesce(ExecutionTarget.provider_metadata, "{}"),
                    "$.inventory",
                    func.json(json.dumps(absent)),
                ),
                active=False,
                state="inactive",
                last_error="Colab runtime stopped by operator",
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        await session.commit()
    return ColabStopRuntimeResponse(
        stopped=True,
        endpoint=clean_endpoint,
        target_id=identifier,
    )


async def _upsert_gcp_target(
    session: AsyncSession,
    instance: DiscoveredExecutionTarget,
    now: datetime,
    *,
    reset_inactive: bool = False,
) -> tuple[str, set[tuple[str, int]]]:
    """Atomically upsert one GCP VM row without clobbering partition/setup/preload."""
    identifier = target_id("gcp", instance.provider_instance_id)
    is_running = instance.provider_state in RUNNING_PROVIDER_STATES
    inv_payload = {
        "status": "complete",
        "present": True,
        "ssh_endpoints": [e.model_dump() for e in instance.ssh_endpoints],
        "running": is_running,
        "checked_at": now.isoformat(),
    }
    gcp_meta = _gcp_metadata(instance)
    caps_patch = _capabilities(instance)
    pricing_payload = _pricing(instance)
    default_user = instance.username or gcp_client._parse_ssh_user_safe()
    prune_candidates: set[tuple[str, int]] = set()

    def _existing_query():
        return select(
            ExecutionTarget.id,
            ExecutionTarget.host,
            ExecutionTarget.port,
            ExecutionTarget.active,
            ExecutionTarget.state,
            ExecutionTarget.host_key_sha256,
            json_text(ExecutionTarget.provider_metadata, "attachment", "host").label("att_host"),
            json_text(ExecutionTarget.provider_metadata, "attachment", "port").label("att_port"),
            json_text(ExecutionTarget.provider_metadata, "gcp", "gcp_instance_id").label("prev_gcp_id"),
            json_text(ExecutionTarget.capabilities, "gcp_instance_id").label("prev_cap_gcp_id"),
        ).where(ExecutionTarget.id == identifier)

    existing = (await session.execute(_existing_query())).mappings().one_or_none()

    if existing is None:
        initial_metadata: dict[str, Any] = {"inventory": inv_payload}
        if gcp_meta:
            initial_metadata["gcp"] = gcp_meta
        initial_error = None if is_running else f"Provider state is {instance.provider_state}"
        target = ExecutionTarget(
            id=identifier,
            provider="gcp",
            provider_instance_id=instance.provider_instance_id,
            name=instance.name,
            state="discovered",
            active=False,
            host=instance.host,
            port=instance.port,
            username=default_user,
            capabilities=caps_patch,
            pricing=pricing_payload,
            provider_metadata=initial_metadata,
            last_error=initial_error,
            last_seen_at=now,
            created_at=now,
            updated_at=now,
        )
        session.add(target)
        try:
            await session.commit()
            return identifier, prune_candidates
        except IntegrityError:
            await session.rollback()
            existing = (await session.execute(_existing_query())).mappings().one_or_none()
            if existing is None:
                raise

    existing_host = existing["host"]
    existing_port = existing["port"]
    existing_active = bool(existing["active"])
    existing_state = str(existing["state"] or "")
    att_host = existing["att_host"]
    att_port = existing["att_port"]
    prev_gcp_id = str(existing["prev_gcp_id"] or existing["prev_cap_gcp_id"] or "").strip()
    new_gcp_id = str(instance.gcp_instance_id or "").strip()
    instance_recreated = bool(prev_gcp_id and new_gcp_id and prev_gcp_id != new_gcp_id)

    endpoint_changed = (existing_host, existing_port) != (instance.host, instance.port)
    unleased = target_idle_clause()

    meta_base = func.json_remove(
        func.coalesce(ExecutionTarget.provider_metadata, "{}"),
        "$.dismissed_from_list",
    )

    cap_args: list[Any] = []
    for key, value in caps_patch.items():
        cap_args.extend((f"$.{key}", func.json(json.dumps(value))))

    if instance_recreated:
        prune_candidates.update(_collect_vast_host_port_candidates(existing_host, existing_port, att_host, att_port))
        prune_candidates.update(_collect_vast_host_port_candidates(instance.host, instance.port))
        cleaned_meta = case(
            (
                unleased,
                func.json_remove(
                    meta_base,
                    "$.attachment",
                    "$.setup",
                    "$.managed_boot_id",
                    "$.managed_inventory",
                    "$.critical_runtime_manifest",
                    "$.critical_runtime_endpoint_sha256",
                ),
            ),
            else_=meta_base,
        )
        if gcp_meta:
            meta_expr = func.json_set(
                cleaned_meta,
                "$.inventory",
                func.json(json.dumps(inv_payload)),
                "$.gcp",
                func.json(json.dumps(gcp_meta)),
            )
        else:
            meta_expr = func.json_set(
                cleaned_meta,
                "$.inventory",
                func.json(json.dumps(inv_payload)),
            )
        caps_base = case(
            (
                unleased,
                func.json_remove(
                    func.coalesce(ExecutionTarget.capabilities, "{}"),
                    "$.readiness",
                    "$.critical_runtime",
                    "$.critical_runtime_binding",
                    "$.runner_sha256",
                    "$.nextflow_launcher_sha256",
                    "$.container_backend",
                    "$.worker_role",
                    "$.msa_server_profile",
                    "$.msa_use_env",
                    "$.intended_packs",
                    "$.local_ssd_count",
                ),
            ),
            else_=func.coalesce(ExecutionTarget.capabilities, "{}"),
        )
        caps_expr = func.json_set(caps_base, *cap_args)
        recreated_error = None if is_running else f"Provider state is {instance.provider_state}"
        values: dict[str, Any] = {
            "host": case((unleased, instance.host), else_=ExecutionTarget.host),
            "port": case((unleased, instance.port), else_=ExecutionTarget.port),
            "username": case((unleased, default_user), else_=ExecutionTarget.username),
            "host_key_sha256": case((unleased, None), else_=ExecutionTarget.host_key_sha256),
            "activated_at": case((unleased, None), else_=ExecutionTarget.activated_at),
            "active": False,
            "state": case((unleased, "discovered"), else_="unavailable"),
            "last_error": case(
                (unleased, recreated_error),
                else_="Provider GCP instance was recreated; attachment required",
            ),
            "capabilities": caps_expr,
            "pricing": pricing_payload,
            "provider_metadata": meta_expr,
            "last_seen_at": now,
            "updated_at": now,
        }
        if instance.name is not None:
            values["name"] = instance.name
    else:
        if endpoint_changed or not is_running:
            if existing_host is not None or att_host is not None:
                if endpoint_changed:
                    prune_candidates.update(
                        _collect_vast_host_port_candidates(existing_host, existing_port, att_host, att_port)
                    )
        if endpoint_changed:
            meta_base = case(
                (unleased, func.json_remove(meta_base, "$.attachment")),
                else_=meta_base,
            )
        if gcp_meta:
            meta_expr = func.json_set(
                meta_base,
                "$.inventory",
                func.json(json.dumps(inv_payload)),
                "$.gcp",
                func.json_patch(
                    func.coalesce(func.json_extract(ExecutionTarget.provider_metadata, "$.gcp"), "{}"),
                    func.json(json.dumps(gcp_meta)),
                ),
            )
        else:
            meta_expr = func.json_set(
                meta_base,
                "$.inventory",
                func.json(json.dumps(inv_payload)),
            )
        caps_expr = func.json_set(func.coalesce(ExecutionTarget.capabilities, "{}"), *cap_args)

        values = {
            "host": case((unleased, instance.host), else_=ExecutionTarget.host),
            "port": case((unleased, instance.port), else_=ExecutionTarget.port),
            "username": case(
                (unleased, func.coalesce(ExecutionTarget.username, default_user)),
                else_=ExecutionTarget.username,
            ),
            "capabilities": caps_expr,
            "pricing": pricing_payload,
            "provider_metadata": meta_expr,
            "last_seen_at": now,
            "updated_at": now,
        }
        if instance.name is not None:
            values["name"] = instance.name
        if endpoint_changed and (existing_host is not None or existing_active):
            values["active"] = False
            if not is_running:
                values["state"] = case((ExecutionTarget.active.is_(True), "unavailable"), else_="discovered")
                values["last_error"] = f"Provider state is {instance.provider_state}"
            elif existing_active:
                values["state"] = "unavailable"
                values["last_error"] = (
                    "Provider SSH endpoint changed; attachment required"
                    if instance.host is not None
                    else "Provider SSH endpoint unavailable; attachment required"
                )
            else:
                values["state"] = "discovered"
                values["last_error"] = None
        elif not is_running:
            values["state"] = case((ExecutionTarget.active.is_(True), "unavailable"), else_="discovered")
            values["last_error"] = f"Provider state is {instance.provider_state}"
        elif existing_host is None and not existing_active and existing_state in {"inactive", "unavailable", "discovered"}:
            values["state"] = "discovered"
            values["last_error"] = None
        elif reset_inactive:
            values["state"] = case((ExecutionTarget.state == "inactive", "discovered"), else_=ExecutionTarget.state)
            values["last_error"] = case((ExecutionTarget.state == "inactive", None), else_=ExecutionTarget.last_error)
        elif existing_state == "discovered":
            values["last_error"] = None

    await session.execute(
        update(ExecutionTarget)
        .where(ExecutionTarget.id == identifier)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return identifier, prune_candidates


async def refresh_gcp_targets(session: AsyncSession) -> ExecutionTargetInventoryResponse:
    """Serialized GCP owned-VM refresh with cross-process locking and atomic SQLite JSON updates."""
    async with _cross_process_inventory_lock(session):
        return await _refresh_gcp_targets(session)


async def _refresh_gcp_targets(session: AsyncSession) -> ExecutionTargetInventoryResponse:
    global _gcp_empty_inventory_checked_at
    try:
        inventory = await get_provider("gcp").list_owned_instances()
    except gcp_client.GcpError as exc:
        await invalidate_gcp_inventory(session)
        raise ExecutionTargetError(str(exc)) from exc
    if not inventory.available:
        await invalidate_gcp_inventory(session)
        return inventory
    now = datetime.utcnow()
    present_ids = {target_id("gcp", instance.provider_instance_id) for instance in inventory.instances}
    absent = {"status": "complete", "present": False, "running": False, "checked_at": now.isoformat()}
    prune_candidates: set[tuple[str, int]] = set()
    all_absent_endpoints: set[tuple[str, int]] = set()
    existing_gcp_rows = (await session.execute(
        select(
            ExecutionTarget.id,
            ExecutionTarget.host,
            ExecutionTarget.port,
            ExecutionTarget.host_key_sha256,
            ExecutionTarget.active,
            ExecutionTarget.state,
            ExecutionTarget.last_error,
            json_text(ExecutionTarget.provider_metadata, "attachment", "host"),
            json_text(ExecutionTarget.provider_metadata, "attachment", "port"),
            json_text(ExecutionTarget.provider_metadata, "inventory", "status"),
            json_text(ExecutionTarget.provider_metadata, "inventory", "present"),
            json_text(ExecutionTarget.provider_metadata, "inventory", "running"),
            json_text(ExecutionTarget.provider_metadata, "dismissed_from_list"),
            (~target_idle_clause()).label("has_claims"),
        ).where(ExecutionTarget.provider == "gcp")
    )).all()
    for (
        identifier, row_host, row_port, row_key, row_active, row_state, row_last_error,
        att_host, att_port, prev_status, prev_present, prev_running, dismissed, has_claims,
    ) in existing_gcp_rows:
        if identifier in present_ids:
            continue
        endpoints = _collect_vast_host_port_candidates(row_host, row_port, att_host, att_port)
        all_absent_endpoints.update(endpoints)
        if row_key is not None and prev_present not in (False, 0, "false"):
            prune_candidates.update(endpoints)
        if _is_unchanged_absent_target(
            active=row_active,
            state=row_state,
            last_error=row_last_error,
            inv_status=prev_status,
            inv_present=prev_present,
            inv_running=prev_running,
            expected_error="Absent from complete owned GCP inventory",
        ) and (bool(dismissed) or not bool(has_claims)):
            continue
        await session.execute(update(ExecutionTarget).where(ExecutionTarget.id == identifier).values(
            provider_metadata=func.json_set(
                func.coalesce(ExecutionTarget.provider_metadata, "{}"),
                "$.inventory",
                func.json(json.dumps(absent)),
            ),
            active=False,
            state="inactive",
            last_error="Absent from complete owned GCP inventory",
            updated_at=now,
        ).execution_options(synchronize_session=False))
        await session.commit()
    _gcp_empty_inventory_checked_at = now
    _write_empty_inventory_checked_at("gcp", now)
    for instance in inventory.instances:
        identifier = target_id("gcp", instance.provider_instance_id)
        existing_key = await session.scalar(
            select(ExecutionTarget.host_key_sha256).where(ExecutionTarget.id == identifier)
        )
        if existing_key is None:
            new_endpoints = _collect_vast_host_port_candidates(instance.host, instance.port)
            prune_candidates.update(new_endpoints & all_absent_endpoints)
        _, row_prunes = await _upsert_gcp_target(session, instance, now)
        prune_candidates.update(row_prunes)
    await _prune_unowned_vast_host_keys(session, prune_candidates)
    return inventory


async def get_gcp_config() -> GcpProviderConfigStatus:
    try:
        return await gcp_client.get_provider_config()
    except gcp_client.GcpError as exc:
        raise ExecutionTargetError(str(exc)) from exc


async def create_gcp_instance(
    session: AsyncSession,
    request: GcpCreateInstanceRequest,
) -> ExecutionTargetResponse:
    if request.confirm is not True:
        raise ValueError("Explicit confirmation (confirm=true) is required to create a GCP VM")
    try:
        created = await gcp_client.create_instance(request)
    except gcp_client.GcpError as exc:
        raise ExecutionTargetError(str(exc)) from exc
    identifier = target_id("gcp", created.provider_instance_id)
    try:
        await refresh_gcp_targets(session)
    except ExecutionTargetError:
        pass
    if await session.get(ExecutionTarget, identifier) is None:
        async with _cross_process_inventory_lock(session):
            now = datetime.utcnow()
            identifier, prune_candidates = await _upsert_gcp_target(session, created, now, reset_inactive=True)
            await _prune_unowned_vast_host_keys(session, prune_candidates)
    return await target_status(session, identifier)


async def start_gcp_instance(
    session: AsyncSession,
    instance_id: str,
    request: GcpInstanceActionRequest | None = None,
    *,
    confirm: bool | None = None,
) -> GcpInstanceActionResponse:
    effective_confirm = (
        confirm if confirm is not None else (request.confirm if request is not None else False)
    )
    if effective_confirm is not True:
        raise ValueError("Explicit confirmation (confirm=true) is required to start a GCP VM")
    zone, name = gcp_client.parse_instance_id(instance_id)
    clean_id = f"{zone}:{name}"
    identifier = target_id("gcp", clean_id)

    async with _cross_process_inventory_lock(session):
        if await _has_nonterminal_jobs(session, identifier) or await has_target_claims(session, identifier):
            raise ExecutionTargetError("GCP VM has active jobs or claims; cannot start VM")
        existing = (await session.execute(
            select(
                ExecutionTarget.id,
                ExecutionTarget.host,
                ExecutionTarget.port,
                json_text(ExecutionTarget.provider_metadata, "attachment", "host").label("att_host"),
                json_text(ExecutionTarget.provider_metadata, "attachment", "port").label("att_port"),
            ).where(ExecutionTarget.id == identifier)
        )).mappings().one_or_none()
        old_candidates: set[tuple[str, int]] = set()
        if existing is not None:
            old_candidates = _collect_vast_host_port_candidates(
                existing["host"], existing["port"], existing["att_host"], existing["att_port"]
            )
            await session.execute(
                update(ExecutionTarget)
                .where(ExecutionTarget.id == identifier)
                .values(
                    active=False,
                    state="inactive",
                    host=None,
                    port=None,
                    provider_metadata=func.json_remove(
                        func.coalesce(ExecutionTarget.provider_metadata, "{}"),
                        "$.attachment",
                    ),
                    last_error="Starting GCP VM",
                    updated_at=datetime.utcnow(),
                )
                .execution_options(synchronize_session=False)
            )
            await session.commit()
        if old_candidates:
            await _prune_unowned_vast_host_keys(session, old_candidates, exclude_target_id=identifier)
        try:
            await gcp_client.start_instance(clean_id)
        except gcp_client.GcpError as exc:
            if existing is not None:
                await session.execute(
                    update(ExecutionTarget)
                    .where(ExecutionTarget.id == identifier)
                    .values(
                        active=False,
                        state="inactive",
                        last_error=f"GCP VM start failed: {exc}"[:500],
                        updated_at=datetime.utcnow(),
                    )
                    .execution_options(synchronize_session=False)
                )
                await session.commit()
            raise ExecutionTargetError(str(exc)) from exc

    await refresh_gcp_targets(session)
    return GcpInstanceActionResponse(
        action="start",
        ok=True,
        instance_id=clean_id,
        target_id=identifier,
        requires_reattach=True,
        message=f"Started GCP VM {clean_id}; re-attach required for new ephemeral IP",
    )


async def _stop_or_delete_gcp_instance(
    session: AsyncSession,
    instance_id: str,
    *,
    action: Literal["stop", "delete"],
    confirm: bool,
    force: bool,
) -> GcpInstanceActionResponse:
    verb_ing = "stopping" if action == "stop" else "deleting"
    verb_ed = "stopped" if action == "stop" else "deleted"
    if confirm is not True:
        raise ValueError(f"Explicit confirmation (confirm=true) is required to {action} a GCP VM")
    zone, name = gcp_client.parse_instance_id(instance_id)
    clean_id = f"{zone}:{name}"
    identifier = target_id("gcp", clean_id)

    async with _cross_process_inventory_lock(session):
        if await _has_nonterminal_jobs(session, identifier) or await has_target_claims(session, identifier):
            raise ExecutionTargetError(f"GCP VM has active jobs or claims; cannot {action} VM")
        returning_job = await session.scalar(
            select(Job.id).where(
                Job.execution_target_id == identifier,
                or_(
                    Job.remote_state == "returning",
                    Job.provenance["remote_diagnostics"]["state"].as_string() == "returning",
                ),
            ).limit(1)
        )
        if returning_job is not None:
            raise ExecutionTargetError(
                f"GCP VM has an active result pull in progress; wait or cancel the pull before {verb_ing}"
            )
        if not force:
            unpulled_job = await session.scalar(
                select(Job.id).where(
                    Job.execution_target_id == identifier,
                    Job.remote_state.in_(("results_available", "result_pull_failed")),
                ).limit(1)
            )
            if unpulled_job is not None:
                raise ExecutionTargetError(
                    f"GCP VM has unpulled remote results; pull results first or confirm {action} with force=true"
                )

        existing = (await session.execute(
            select(
                ExecutionTarget.id,
                ExecutionTarget.host,
                ExecutionTarget.port,
                json_text(ExecutionTarget.provider_metadata, "attachment", "host").label("att_host"),
                json_text(ExecutionTarget.provider_metadata, "attachment", "port").label("att_port"),
            ).where(ExecutionTarget.id == identifier)
        )).mappings().one_or_none()
        row_exists = existing is not None
        candidates = (
            _collect_vast_host_port_candidates(
                existing["host"], existing["port"], existing["att_host"], existing["att_port"]
            )
            if existing is not None
            else set()
        )
        # Release any read transaction before acquiring the atomic SQLite write fence.
        await session.rollback()

        if row_exists:
            no_blocking_jobs = ~exists(
                select(Job.id).where(
                    Job.execution_target_id == ExecutionTarget.id,
                    blocking_job_clause(),
                )
            )
            no_returning_jobs = ~exists(
                select(Job.id).where(
                    Job.execution_target_id == ExecutionTarget.id,
                    or_(
                        Job.remote_state == "returning",
                        Job.provenance["remote_diagnostics"]["state"].as_string() == "returning",
                    ),
                )
            )
            fence_clauses = [
                ExecutionTarget.id == identifier,
                target_idle_clause(),
                ExecutionTarget.state != "probing",
                preload_idle_clause(),
                no_blocking_jobs,
                no_returning_jobs,
            ]
            if not force:
                no_unpulled_jobs = ~exists(
                    select(Job.id).where(
                        Job.execution_target_id == ExecutionTarget.id,
                        Job.remote_state.in_(("results_available", "result_pull_failed")),
                    )
                )
                fence_clauses.append(no_unpulled_jobs)
            fenced = await session.execute(
                update(ExecutionTarget)
                .where(*fence_clauses)
                .values(
                    active=False,
                    state="inactive",
                    provider_metadata=func.json_remove(
                        func.coalesce(ExecutionTarget.provider_metadata, "{}"),
                        "$.attachment",
                    ),
                    last_error=f"{verb_ing.capitalize()} GCP VM",
                    updated_at=datetime.utcnow(),
                )
                .execution_options(synchronize_session=False)
            )
            if fenced.rowcount != 1:
                await session.rollback()
                raise ExecutionTargetError(
                    f"GCP VM has active setup, preload, pull, or execution; cannot {action} VM"
                )
            await session.commit()

        if candidates:
            await _prune_unowned_vast_host_keys(session, candidates, exclude_target_id=identifier)

        try:
            if action == "stop":
                await gcp_client.stop_instance(clean_id)
            else:
                await gcp_client.delete_instance(clean_id)
        except gcp_client.GcpError as exc:
            if row_exists:
                await session.execute(
                    update(ExecutionTarget)
                    .where(ExecutionTarget.id == identifier)
                    .values(
                        active=False,
                        state="inactive",
                        last_error=f"GCP VM {action} failed: {exc}"[:500],
                        updated_at=datetime.utcnow(),
                    )
                    .execution_options(synchronize_session=False)
                )
                await session.commit()
            raise ExecutionTargetError(str(exc)) from exc

        now = datetime.utcnow()
        if row_exists:
            if action == "delete":
                absent = {
                    "status": "complete",
                    "present": False,
                    "running": False,
                    "checked_at": now.isoformat(),
                }
                await session.execute(
                    update(ExecutionTarget)
                    .where(ExecutionTarget.id == identifier)
                    .values(
                        provider_metadata=func.json_set(
                            func.coalesce(ExecutionTarget.provider_metadata, "{}"),
                            "$.inventory",
                            func.json(json.dumps(absent)),
                        ),
                        active=False,
                        state="inactive",
                        host=None,
                        port=None,
                        host_key_sha256=None,
                        last_error="GCP VM deleted by operator",
                        updated_at=now,
                    )
                    .execution_options(synchronize_session=False)
                )
            else:
                stopped_inv = {
                    "status": "complete",
                    "present": True,
                    "ssh_endpoints": [],
                    "running": False,
                    "checked_at": now.isoformat(),
                }
                await session.execute(
                    update(ExecutionTarget)
                    .where(ExecutionTarget.id == identifier)
                    .values(
                        provider_metadata=func.json_set(
                            func.coalesce(ExecutionTarget.provider_metadata, "{}"),
                            "$.inventory",
                            func.json(json.dumps(stopped_inv)),
                            "$.gcp.gcp_status",
                            "TERMINATED",
                        ),
                        capabilities=func.json_set(
                            func.coalesce(ExecutionTarget.capabilities, "{}"),
                            "$.gcp_status",
                            "TERMINATED",
                        ),
                        active=False,
                        state="inactive",
                        host=None,
                        port=None,
                        last_error="GCP VM stopped by operator",
                        updated_at=now,
                    )
                    .execution_options(synchronize_session=False)
                )
            await session.commit()

    if gcp_client.is_configured():
        try:
            await refresh_gcp_targets(session)
        except ExecutionTargetError:
            pass

    return GcpInstanceActionResponse(
        action=action,
        ok=True,
        instance_id=clean_id,
        target_id=identifier,
        requires_reattach=False,
        message=f"GCP VM {clean_id} {verb_ed}",
    )


async def stop_gcp_instance(
    session: AsyncSession,
    instance_id: str,
    request: GcpInstanceActionRequest | None = None,
    *,
    confirm: bool | None = None,
    force: bool | None = None,
) -> GcpInstanceActionResponse:
    effective_confirm = (
        confirm if confirm is not None else (request.confirm if request is not None else False)
    )
    effective_force = (
        force if force is not None else (request.force if request is not None else False)
    )
    return await _stop_or_delete_gcp_instance(
        session,
        instance_id,
        action="stop",
        confirm=effective_confirm,
        force=effective_force,
    )


async def delete_gcp_instance(
    session: AsyncSession,
    instance_id: str,
    request: GcpInstanceActionRequest | None = None,
    *,
    confirm: bool | None = None,
    force: bool | None = None,
) -> GcpInstanceActionResponse:
    effective_confirm = (
        confirm if confirm is not None else (request.confirm if request is not None else False)
    )
    effective_force = (
        force if force is not None else (request.force if request is not None else False)
    )
    return await _stop_or_delete_gcp_instance(
        session,
        instance_id,
        action="delete",
        confirm=effective_confirm,
        force=effective_force,
    )


async def update_target_partition(
    session: AsyncSession,
    execution_target_id: str,
    request: TargetPartitionPatchRequest,
) -> ExecutionTargetResponse:
    row = (await session.execute(
        select(
            ExecutionTarget.id,
            json_text(ExecutionTarget.provider_metadata, "partition").label("partition_json"),
        ).where(ExecutionTarget.id == execution_target_id)
    )).mappings().one_or_none()
    if row is None:
        raise ExecutionTargetError("Execution target does not exist")
    raw_existing = row["partition_json"]
    if isinstance(raw_existing, str):
        try:
            existing_partition_raw = json.loads(raw_existing)
        except ValueError:
            existing_partition_raw = {}
    elif isinstance(raw_existing, dict):
        existing_partition_raw = raw_existing
    else:
        existing_partition_raw = {}
    merged = extract_partition_policy({"partition": existing_partition_raw})
    provided = request.model_dump(mode="json", include=request.model_fields_set)
    for key, value in provided.items():
        if key == "reserved_vram_mb" and value is None:
            merged[key] = 0
        else:
            merged[key] = value
    partition = extract_partition_policy({"partition": merged})
    if (
        partition["max_vram_mb"] is not None
        and partition["reserved_vram_mb"] >= partition["max_vram_mb"]
    ):
        raise ExecutionTargetError(
            f"reserved_vram_mb ({partition['reserved_vram_mb']}) must be strictly less than "
            f"max_vram_mb ({partition['max_vram_mb']})"
        )
    now = datetime.utcnow()
    updated = await session.execute(
        update(ExecutionTarget)
        .where(ExecutionTarget.id == execution_target_id)
        .values(
            provider_metadata=func.json_set(
                func.coalesce(ExecutionTarget.provider_metadata, "{}"),
                "$.partition",
                func.json(json.dumps(partition)),
            ),
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    if updated.rowcount != 1:
        await session.rollback()
        raise ExecutionTargetError("Execution target does not exist")
    await session.commit()
    return await target_status(session, execution_target_id)


SETUP_ACTIVE_PHASES = ("checking", "installing", "transferring", "verifying")


def attachment_clause(now):
    """Current authenticated setup generation, also used for failure recovery."""
    attachment = ExecutionTarget.provider_metadata["attachment"]
    inventory = ExecutionTarget.provider_metadata["inventory"]
    return (
        ExecutionTarget.active.is_(True)
        & (attachment["started_at"].as_string() == ExecutionTarget.provider_metadata["setup"]["started_at"].as_string())
        & (attachment["host"].as_string() == ExecutionTarget.host)
        & (attachment["port"].as_integer() == ExecutionTarget.port)
        & (attachment["username"].as_string() == ExecutionTarget.username)
        & (attachment["remote_root"].as_string() == ExecutionTarget.remote_root)
        & (attachment["fingerprint"].as_string() == ExecutionTarget.host_key_sha256)
        & (inventory["status"].as_string() == "complete")
        & inventory["present"].as_boolean().is_(True)
        & inventory["running"].as_boolean().is_(True)
        & (inventory["checked_at"].as_string() >= (now - timedelta(seconds=INVENTORY_MAX_AGE_SECONDS)).isoformat())
        & (inventory["checked_at"].as_string() <= (now + timedelta(seconds=5)).isoformat())
    )


def telemetry_eligible(target):
    """Monitoring is not scientific admission; no SSH or metadata writes here."""
    metadata = target.provider_metadata or {}
    inventory = metadata.get("inventory", {})
    if not (target.active and target.host_key_sha256 and target.activated_at
            and inventory_fresh(target) and inventory.get("present") is True
            and inventory.get("running") is True):
        return False
    attachment = metadata.get("attachment")
    if attachment is None:
        # Previously qualified ready workers predate the separate attachment commit.
        return target.state == "ready"
    return (attachment.get("telemetry") is True
            and attachment.get("started_at") == metadata.get("setup", {}).get("started_at")
            and all(attachment.get(key) == getattr(target, key) for key in
                    ("host", "port", "username", "remote_root"))
            and attachment.get("fingerprint") == target.host_key_sha256)


async def fail_setup(session, identifier, started_at, message: str, *, revoke_attachment=False) -> None:
    """End only this setup attempt; retain inventory-owned state and errors."""
    await session.rollback()
    probing = ExecutionTarget.state == "probing"
    now = datetime.utcnow()
    started_match = (
        ExecutionTarget.provider_metadata["setup"]["started_at"].as_string().is_(None)
        if started_at is None
        else ExecutionTarget.provider_metadata["setup"]["started_at"].as_string() == started_at
    )
    attachment_match = (
        ExecutionTarget.provider_metadata["attachment"]["started_at"].as_string().is_(None)
        if started_at is None
        else ExecutionTarget.provider_metadata["attachment"]["started_at"].as_string() == started_at
    )
    await session.execute(update(ExecutionTarget).where(
        ExecutionTarget.id == identifier, target_idle_clause(),
        started_match,
        or_(probing, ExecutionTarget.provider_metadata["setup"]["phase"].as_string().in_(SETUP_ACTIVE_PHASES)),
    ).values(
        provider_metadata=func.json_set(func.coalesce(ExecutionTarget.provider_metadata, "{}"),
            "$.setup.phase", "failed", "$.setup.message", message, "$.setup.updated_at", now.isoformat()),
        state=case((probing, "unavailable"), else_=ExecutionTarget.state),
        active=case((or_(probing, attachment_match),
            False if revoke_attachment else case((attachment_clause(now), True), else_=False)),
            else_=ExecutionTarget.active),
        last_error=case((probing, message), else_=ExecutionTarget.last_error),
        updated_at=now,
    ).execution_options(synchronize_session=False))
    await session.commit()


async def set_setup(session, target, phase: str, message: str, *, expected_started_at=None) -> None:
    await session.refresh(target)
    now = datetime.utcnow().isoformat()
    previous = (target.provider_metadata or {}).get("setup", {})
    setup = {"phase": phase, "message": message, "started_at": previous.get("started_at", now), "updated_at": now}
    predicate = ExecutionTarget.id == target.id
    if expected_started_at is not None:
        predicate = predicate & (ExecutionTarget.provider_metadata["setup"]["started_at"].as_string() == expected_started_at)
    published = await session.execute(update(ExecutionTarget).where(predicate).values(
        provider_metadata=func.json_set(ExecutionTarget.provider_metadata, "$.setup", func.json(json.dumps(setup)))
    ).execution_options(synchronize_session=False))
    if published.rowcount != 1:
        await session.rollback()
        raise ExecutionTargetError("Setup attempt was replaced; current attempt preserved")
    await session.commit()
    await session.refresh(target)


class AttachmentController:
    """One lifespan-owned installer; requests never own its sessions or task."""
    def __init__(self, session_factory):
        self.session_factory = session_factory
        self.tasks = {}
        self.lock = asyncio.Lock()
        self.closed = False

    async def attach(self, session, request):
        async with self.lock:
            if self.closed:
                raise ExecutionTargetError("Attachment service is stopping")
            provider_name = str(getattr(request, "provider", "vast") or "vast")
            if target_id(provider_name, request.provider_instance_id) in self.tasks:
                raise ExecutionTargetError("An attachment is already in progress")
            result = await begin_activation(session, request)
            if result.setup is None or result.setup.started_at is None:
                raise ExecutionTargetError("Setup admission did not publish an attempt identity")
            task = asyncio.create_task(self._run(result.id, result.setup.started_at.isoformat()), name=f"attach-{result.id}")
            self.tasks[result.id] = task
            return result

    async def _run(self, identifier, started_at):
        try:
            async with self.session_factory() as session:
                await finish_activation(session, identifier)
        except BaseException as exc:
            async with self.session_factory() as session:
                row = await get_target(session, identifier)
                row_provider = str(row.provider)
                deactivation_target = SimpleNamespace(
                    id=str(row.id),
                    provider=row_provider,
                    provider_instance_id=str(row.provider_instance_id),
                )
                phase = (row.provider_metadata or {}).get("setup", {}).get("phase", "checking")
                message = f"Remote setup interrupted during {phase}; retry Attach" if isinstance(exc, asyncio.CancelledError) else f"Remote setup failed during {phase}; retry Attach"
                if isinstance(exc, ExecutionTargetError):
                    message = str(exc)
                await fail_setup(session, identifier, started_at, message)
                try:
                    row_adapter = get_provider(row_provider)
                except ValueError:
                    row_adapter = None
                if row_adapter is not None and hasattr(row_adapter, "on_target_deactivated"):
                    try:
                        await row_adapter.on_target_deactivated(deactivation_target)
                    except Exception:
                        pass
            if isinstance(exc, asyncio.CancelledError):
                raise
        finally:
            self.tasks.pop(identifier, None)

    async def recover(self):
        async with self.session_factory() as session:
            rows = (await session.scalars(select(ExecutionTarget).where(
                or_(ExecutionTarget.state == "probing",
                    ExecutionTarget.provider_metadata["setup"]["phase"].as_string().in_(SETUP_ACTIVE_PHASES)),
                target_idle_clause()))).all()
            pending = [
                (
                    str(row.id),
                    str(row.provider),
                    str(row.provider_instance_id),
                    (row.provider_metadata or {}).get("setup", {}).get("started_at"),
                )
                for row in rows
            ]
            for row_id, row_provider, row_instance_id, row_started_at in pending:
                message = "Remote setup interrupted by service restart; retry Attach"
                await fail_setup(session, row_id, row_started_at, message)
                try:
                    row_adapter = get_provider(row_provider)
                except ValueError:
                    row_adapter = None
                if row_adapter is not None and hasattr(row_adapter, "on_target_deactivated"):
                    try:
                        await row_adapter.on_target_deactivated(
                            SimpleNamespace(
                                id=row_id,
                                provider=row_provider,
                                provider_instance_id=row_instance_id,
                            )
                        )
                    except Exception:
                        pass

    async def close(self):
        self.closed = True
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def activate_target(session, request):
    """Internal synchronous entrypoint retained for fenced service callers."""
    result = await begin_activation(session, request)
    if result.setup is None or result.setup.started_at is None:
        raise ExecutionTargetError("Setup admission did not publish an attempt identity")
    try:
        return await finish_activation(session, result.id)
    except BaseException as exc:
        message = str(exc) if isinstance(exc, ExecutionTargetError) else "Remote setup interrupted; retry setup"
        await fail_setup(session, result.id, result.setup.started_at.isoformat(), message)
        raise


async def begin_activation(
    session: AsyncSession,
    request: ExecutionTargetActivateRequest,
) -> ExecutionTargetResponse:
    try:
        provider = get_provider(request.provider)
    except ValueError as exc:
        raise ExecutionTargetError(str(exc)) from exc
    provider_name = provider.name
    provider_label = _provider_label(provider_name)
    if provider_name == "colab":
        inventory = await refresh_colab_targets(session)
    elif provider_name == "gcp":
        inventory = await refresh_gcp_targets(session)
    else:
        inventory = await refresh_vast_targets(session)
    instance = next((item for item in inventory.instances
                     if item.provider_instance_id == request.provider_instance_id), None)
    if not inventory.available or instance is None:
        raise ExecutionTargetError(f"Selected {provider_label} instance is absent or inventory is unavailable")
    identifier = target_id(provider_name, request.provider_instance_id)
    existing = await session.get(ExecutionTarget, identifier)

    if existing is not None and await has_target_claims(session, existing.id):
        raise ExecutionTargetError("Execution target has an active attempt lease; cannot reattach")
    if instance.provider_state not in RUNNING_PROVIDER_STATES:
        raise ExecutionTargetError(
            f"{provider_label} instance must be running before activation; current state is {instance.provider_state}"
        )
    if not instance.host or not instance.port:
        raise ExecutionTargetError(f"{provider_label} instance has no SSH endpoint")
    now = datetime.utcnow()
    identifier = target_id(provider_name, instance.provider_instance_id)

    merged_caps = _capabilities(instance)
    if existing is not None:
        existing_caps = existing.capabilities if isinstance(existing.capabilities, dict) else {}
        existing_meta = existing.provider_metadata if isinstance(existing.provider_metadata, dict) else {}
        for meta_section, keys in (("colab", _COLAB_NON_SECRET_KEYS), ("gcp", _GCP_NON_SECRET_KEYS)):
            section_dict = existing_meta.get(meta_section)
            for key in keys:
                if key not in merged_caps:
                    preserved = existing_caps.get(key)
                    if preserved is None and isinstance(section_dict, dict):
                        preserved = section_dict.get(key)
                    if preserved is not None:
                        merged_caps[key] = preserved

    default_username = gcp_client._parse_ssh_user_safe() if provider_name == "gcp" else "root"
    activate_values: dict[str, Any] = {
        "state": "probing",
        "active": False,
        "host": instance.host,
        "port": instance.port,
        "username": request.username or instance.username or default_username,
        "remote_root": request.remote_root,
        "capabilities": merged_caps,
        "pricing": _pricing(instance),
        "last_seen_at": now,
        "updated_at": now,
        "last_error": None,
        "provider_metadata": func.json_set(ExecutionTarget.provider_metadata, "$.setup", func.json(json.dumps({
            "phase": "checking", "message": "Checking remote worker compatibility",
            "started_at": now.isoformat(), "updated_at": now.isoformat(),
        }))),
    }
    if instance.name is not None:
        activate_values["name"] = instance.name

    admitted = await session.execute(update(ExecutionTarget).where(
        ExecutionTarget.id == identifier,
        target_idle_clause(),
        ExecutionTarget.state != "probing",
        preload_idle_clause(),

        ExecutionTarget.provider_metadata["inventory"]["status"].as_string() == "complete",
        ExecutionTarget.provider_metadata["inventory"]["present"].as_boolean().is_(True),
        ExecutionTarget.provider_metadata["inventory"]["running"].as_boolean().is_(True),
        ExecutionTarget.host == instance.host,
        ExecutionTarget.port == instance.port,
        ExecutionTarget.provider_metadata["inventory"]["checked_at"].as_string() >=
            (now - timedelta(seconds=INVENTORY_MAX_AGE_SECONDS)).isoformat(),
        ExecutionTarget.provider_metadata["inventory"]["checked_at"].as_string() <=
            (now + timedelta(seconds=5)).isoformat(),
    ).values(**activate_values).execution_options(synchronize_session=False))
    if admitted.rowcount != 1:
        await session.rollback()
        raise ExecutionTargetError(f"{provider_label} inventory or lease changed before attachment")
    await session.commit()
    target = await get_target(session, identifier)

    await session.refresh(target)
    return _target_response(target)


async def finish_activation(session: AsyncSession, identifier: str) -> ExecutionTargetResponse:
    target = await get_target(session, identifier)
    try:
        provider = get_provider(target.provider)
    except ValueError as exc:
        raise ExecutionTargetError(str(exc)) from exc
    provider_name = provider.name
    provider_label = _provider_label(provider_name)
    cleanup_target = SimpleNamespace(
        id=str(target.id),
        provider=provider_name,
        provider_instance_id=str(target.provider_instance_id),
    )
    connection = provider.build_connection(target)
    started_at = (target.provider_metadata or {}).get("setup", {}).get("started_at")
    fingerprint = target.host_key_sha256
    # Cache batches share this session, but an AsyncSession cannot execute
    # overlapping refresh/commit operations. Keep transport outside this lock.
    session_lock = asyncio.Lock()

    async def _capture_key(conn: RemoteConnection) -> tuple[str, str]:
        if provider_name == "vast":
            return await capture_host_key(conn.host, conn.port)
        return await provider.capture_host_key(conn)

    async def _is_key_pinned(conn: RemoteConnection) -> bool:
        if provider_name == "vast":
            return await host_key_is_pinned(conn.host, conn.port)
        return await provider.host_key_is_pinned(conn)

    async def _maybe_refresh_provider_inventory(*, allow_refresh: bool = True) -> None:
        if not allow_refresh or provider_name not in {"colab", "gcp"}:
            return
        age = _inventory_age_seconds(target)
        if age is None or age <= 90:
            return
        try:
            if provider_name == "colab":
                await refresh_colab_targets(session)
            elif provider_name == "gcp":
                await refresh_gcp_targets(session)
            await session.refresh(target)
        except Exception:
            logging.getLogger(__name__).warning(
                "Proactive %s inventory refresh failed during attachment for %s",
                provider_label,
                identifier,
                exc_info=True,
            )

    async def check_current(*, allow_refresh: bool = True):
        await session.refresh(target)
        await _maybe_refresh_provider_inventory(allow_refresh=allow_refresh)
        if (not inventory_fresh(target)
                or target.provider_metadata["inventory"].get("present") is not True
                or target.provider_metadata["inventory"].get("running") is not True

                or (target.host_key_sha256 is not None and target.host_key_sha256 != fingerprint)
                or target.state != "probing" or await has_target_claims(session, identifier)
                or (target.provider_metadata or {}).get("setup", {}).get("started_at") != started_at
                or (target.host, target.port, target.username, target.remote_root) !=
                   (connection.host, connection.port, connection.username, connection.remote_root)):
            raise ExecutionTargetError(f"{provider_label} inventory or endpoint changed during attachment")
        # Release the read-only SQLite WAL snapshot before network I/O so concurrent
        # inventory refreshes cannot trigger SQLITE_BUSY_SNAPSHOT on the next write.
        await session.commit()

    async def checked_io(operation, *args, allow_refresh: bool = True, **kwargs):
        async with session_lock:
            await check_current(allow_refresh=allow_refresh)
        return await operation(*args, **kwargs)

    from . import critical_runtime, managed_inventory, cache
    succeeded = False
    try:
        try:
            try:
                host_key_line, fingerprint = await checked_io(_capture_key, connection)
            except RemoteHostKeyUnavailable:
                # Exactly one provider-advertised alternative, only before first pin.
                # Authentication, malformed keys and known-host mismatches never retry.
                if fingerprint is not None or await checked_io(_is_key_pinned, connection):
                    raise
                async with _cross_process_inventory_lock(session):
                    async def noop():
                        pass
                    await checked_io(noop, allow_refresh=False)
                    alternatives = [e for e in target.provider_metadata['inventory'].get('ssh_endpoints', [])
                                    if (e['host'], e['port']) != (connection.host, connection.port)]
                    if fingerprint is not None or len(alternatives) != 1:
                        raise
                    endpoint = alternatives[0]
                    from dataclasses import replace
                    candidate = replace(connection, host=endpoint['host'], port=endpoint['port'])
                    changed = await session.execute(update(ExecutionTarget).where(
                        ExecutionTarget.id == identifier, ExecutionTarget.state == 'probing',
                        ExecutionTarget.provider_metadata['setup']['started_at'].as_string() == started_at,
                        ExecutionTarget.provider_metadata['inventory']['checked_at'].as_string() ==
                            target.provider_metadata['inventory']['checked_at'],
                        ExecutionTarget.host == connection.host, ExecutionTarget.port == connection.port,
                        ExecutionTarget.username == connection.username, ExecutionTarget.remote_root == connection.remote_root,
                        ExecutionTarget.host_key_sha256.is_(None), target_idle_clause(),
                    ).values(host=candidate.host, port=candidate.port).execution_options(synchronize_session=False))
                    if changed.rowcount != 1:
                        await session.rollback()
                        raise ExecutionTargetError(f"{provider_label} inventory or endpoint changed during attachment")
                    await session.commit()
                    connection = candidate
                host_key_line, fingerprint = await checked_io(_capture_key, connection)
            if target.host_key_sha256 and target.host_key_sha256 != fingerprint:
                raise RemoteTransportError("Remote SSH host key changed since the last activation")
            await persist_host_key(host_key_line, fingerprint)
            # Keyscan only pins a candidate key. This command must authenticate via
            # strict SSH and prove the requested root is usable before attachment.
            _attach_root_script = (
                b'set -eu\nif [ ! -d "$1" ]; then mkdir -p -- "$1" 2>/dev/null || '
                b'(command -v sudo >/dev/null && sudo -n mkdir -p -- "$1" && '
                b'sudo -n chown "$(id -u):$(id -g)" -- "$1"); fi\n'
                b'test -r "$1" && test -x "$1"\n'
                b'p=$(mktemp "$1/.bms-attach.XXXXXXXX")\nrm -- "$p"\n'
                b'printf "BMS_ATTACHED\\n"\n'
                b'if command -v python3 >/dev/null; then printf "BMS_TELEMETRY\\n"; fi\n'
            )
            ssh_ready_budget = float(getattr(provider, "ssh_ready_timeout_seconds", 0.0) or 0.0)
            ssh_ready_poll = max(0.0, float(getattr(provider, "ssh_ready_poll_interval_seconds", 2.0) or 0.0))
            ssh_ready_deadline = _ssh_ready_monotonic() + max(0.0, ssh_ready_budget)
            while True:
                try:
                    attached = await checked_io(
                        run_remote,
                        connection,
                        ["sh", "-s", "--", connection.remote_root],
                        input_bytes=_attach_root_script,
                        timeout=60,
                    )
                    break
                except RemoteConnectionError as exc:
                    if ssh_ready_budget <= 0 or "host key" in str(exc).lower():
                        raise
                    remaining = ssh_ready_deadline - _ssh_ready_monotonic()
                    if remaining <= 0:
                        raise
                    await _ssh_ready_sleep(min(ssh_ready_poll, remaining))
                except RemoteTransportError as exc:
                    if str(exc) in {"Remote transport timed out", "Remote SSH host key changed"}:
                        raise
                    raise RemoteTransportError("Authenticated attachment root check failed") from exc
            if "BMS_ATTACHED" not in attached.stdout.splitlines():
                raise RemoteTransportError("Authenticated attachment root check failed")
            now = datetime.utcnow()
            attachment = dict(started_at=started_at, host=connection.host, port=connection.port,
                username=connection.username, remote_root=connection.remote_root, fingerprint=fingerprint,
                telemetry="BMS_TELEMETRY" in attached.stdout.splitlines())
            inventory = ExecutionTarget.provider_metadata["inventory"]
            committed = await session.execute(update(ExecutionTarget).where(
                ExecutionTarget.id == identifier, ExecutionTarget.state == "probing",
                ExecutionTarget.provider_metadata["setup"]["started_at"].as_string() == started_at,
                target_idle_clause(), ExecutionTarget.host == connection.host,
                ExecutionTarget.port == connection.port, ExecutionTarget.username == connection.username,
                ExecutionTarget.remote_root == connection.remote_root,
                or_(ExecutionTarget.host_key_sha256.is_(None), ExecutionTarget.host_key_sha256 == fingerprint),
                inventory["status"].as_string() == "complete",
                inventory["present"].as_boolean().is_(True), inventory["running"].as_boolean().is_(True),
                inventory["checked_at"].as_string() >= (now - timedelta(seconds=INVENTORY_MAX_AGE_SECONDS)).isoformat(),
                inventory["checked_at"].as_string() <= (now + timedelta(seconds=5)).isoformat(),
            ).values(active=True, host_key_sha256=fingerprint, activated_at=now, updated_at=now,
                provider_metadata=func.json_set(ExecutionTarget.provider_metadata, "$.attachment",
                    func.json(json.dumps(attachment)))).execution_options(synchronize_session=False))
            if committed.rowcount != 1:
                await session.rollback()
                raise ExecutionTargetError(f"{provider_label} inventory or endpoint changed during attachment")
            await session.commit()
            if hasattr(provider, "prepare_host_runtime"):
                await checked_io(provider.prepare_host_runtime, connection, runner=run_remote)
            script = Path(__file__).with_name("bootstrap_worker.sh").read_bytes()
            await checked_io(run_remote, connection, ["bash", "-s", "--", "check", connection.remote_root], input_bytes=script, timeout=60)
            await set_setup(session, target, "installing", "Installing missing worker tools (up to 30 minutes)", expected_started_at=started_at)
            await checked_io(run_remote, connection, ["bash", "-s", "--", "install", connection.remote_root], input_bytes=script, timeout=3600)
            probe = await checked_io(probe_readiness, connection)
            import tempfile
            async def fence():
                async def noop():
                    pass
                await checked_io(noop)
            async def progress(event):
                async with session_lock:
                    await check_current()
                    await set_setup(session, target, "transferring", event['message'], expected_started_at=started_at)
            # Re-verify current inventory/lease fence immediately after readiness
            # probe before staging local critical runtime artifacts.
            await fence()
            try:
                _support_parent = critical_runtime.selected_support_root().parent
                _staging_parent = _support_parent if os.access(_support_parent, os.W_OK | os.X_OK) else None
            except OSError:
                _staging_parent = None
            with tempfile.TemporaryDirectory(prefix='bms-critical-', dir=_staging_parent) as staging:
                projection = asyncio.create_task(asyncio.to_thread(critical_runtime.project_runtime,
                    connection.remote_root, Path(staging)))
                try:
                    manifest, artifacts = await asyncio.shield(projection)
                except asyncio.CancelledError:
                    # Finish this local writer before TemporaryDirectory removes its
                    # files. Cancellation never leaves a thread writing into cleanup.
                    while not projection.done():
                        try:
                            await asyncio.shield(projection)
                        except asyncio.CancelledError:
                            continue
                        except Exception:
                            break
                    if not projection.cancelled():
                        projection.exception()
                    raise
                boot_response = await managed_inventory.helper_call(connection, dict(action='boot'), fence)
                boot = boot_response['boot_id']
                admission = await managed_inventory.helper_call(connection,
                    dict(action='admit', manifest=manifest, boot_id=boot), fence)
                if admission['boot_id'] != boot:
                    raise RemoteTransportError("Critical runtime boot identity changed")
                await cache._cache_artifacts(connection=connection, artifacts=artifacts,
                    operation_id=str(uuid.uuid4()), progress=progress, check_fence=fence)
            await set_setup(session, target, "verifying", "Verifying critical runtime and CUDA", expected_started_at=started_at)
            # The actor first projects verified driver/library bytes, then executes
            # the canonical probe on the selected backend before atomic activation.
            critical_release = await managed_inventory.activate_release(
                connection, manifest, fence, progress, boot)
            backend = critical_release.critical.observed.get('backend')
            if backend not in {'apptainer', 'udocker'}:
                raise RemoteTransportError("CUDA container verification failed")
            binding = critical_runtime.runtime_binding(connection.remote_root, manifest, backend)
            probe['container_backend'] = backend
            probe['container_qualification'] = critical_release.critical.observed.get('cuda')
            manifests = [m for m in managed_inventory.saved_manifests(target)
                         if m["selection"] != manifest["selection"]] + [manifest]
            readback = await managed_inventory.observe_releases(connection, manifests, fence)
            if str(readback.boot_id) != boot or not readback.critical_runtime_ready:
                raise RemoteTransportError("Critical runtime boot identity changed")
        except (RemoteTransportError, OSError, ValueError) as exc:
            await session.refresh(target)
            phase = (target.provider_metadata or {}).get("setup", {}).get("phase", "checking")
            safe = BOOTSTRAP_ERRORS | GCP_HOST_PREP_ERRORS | {
                "Remote transport timed out", "Remote runner transfer failed integrity verification",
                "Pinned Nextflow version verification failed", "CUDA container verification failed",
                "Remote SSH host key changed since the last activation", "Remote SSH host key changed",
                "Unable to read the remote SSH host key", "Remote readiness probe returned invalid output",
                "Remote readiness probe is incomplete",
                "Pinned Nextflow framework JAR is unavailable",
                critical_runtime.PROOT_MISSING_ERROR,
                critical_runtime.PROOT_CHECKSUM_ERROR,
                "Critical runtime boot identity changed",
                "Authenticated attachment root check failed", "Remote SSH connection or authentication failed",
            }
            if isinstance(exc, RemoteHelperError):
                message = str(exc)
            else:
                message = str(exc) if str(exc) in safe else f"Remote setup failed during {phase}; retry Attach"
            logging.getLogger(__name__).warning(
                "Remote setup failed for %s during %s (%s): %s",
                identifier,
                phase,
                type(exc).__name__,
                exc.code if isinstance(exc, RemoteHelperError) else (str(exc) if str(exc) in safe else "sanitized"),
            )
            await fail_setup(session, identifier, started_at, message,
                revoke_attachment=isinstance(exc, RemoteConnectionError)
                    or "SSH host key changed" in str(exc))
            raise ExecutionTargetError(message) from exc

        await session.refresh(target)
        await _maybe_refresh_provider_inventory()
        # Publish readiness with an atomic current-inventory predicate, never ORM
        # autoflush of an old ready projection after network I/O.
        now = datetime.utcnow()
        endpoint_sha256 = hashlib.sha256(json.dumps((connection.host, connection.port,
            connection.username, connection.remote_root, fingerprint)).encode()).hexdigest()
        ready_setup = {
            **(target.provider_metadata or {}).get("setup", {}),
            "phase": "ready",
            "message": "Remote worker ready; analytics available",
            "updated_at": now.isoformat(),
        }
        compact_crit_manifest = managed_inventory.compact_manifest(manifest)
        managed_inv_payload = managed_inventory.compact_managed_inventory_payload(
            manifests,
            readback,
            endpoint_sha256,
        )
        caps_patch = {
            "readiness": probe,
            "critical_runtime": managed_inventory.compact_release_capability(critical_release),
            "critical_runtime_binding": binding,
        }
        existing_gpu_count = int((target.capabilities or {}).get("gpu_count") or 0)
        probed_gpus = probe.get("gpus") if isinstance(probe, dict) else None
        if existing_gpu_count == 0 and isinstance(probed_gpus, list) and len(probed_gpus) > 0:
            caps_patch["gpu_count"] = len(probed_gpus)
        published = await session.execute(
            update(ExecutionTarget).where(
                ExecutionTarget.id == identifier,
                ExecutionTarget.state == "probing",
                attachment_clause(now),
                ExecutionTarget.host_key_sha256 == fingerprint,
                ExecutionTarget.provider_metadata["setup"]["started_at"].as_string() == started_at,
                target_idle_clause(),
                ExecutionTarget.host == connection.host,
                ExecutionTarget.port == connection.port,
                ExecutionTarget.username == connection.username,
                ExecutionTarget.remote_root == connection.remote_root,
                ExecutionTarget.provider_metadata["inventory"]["status"].as_string() == "complete",
                ExecutionTarget.provider_metadata["inventory"]["present"].as_boolean().is_(True),
                ExecutionTarget.provider_metadata["inventory"]["running"].as_boolean().is_(True),
                ExecutionTarget.provider_metadata["inventory"]["checked_at"].as_string() >=
                    (now - timedelta(seconds=INVENTORY_MAX_AGE_SECONDS)).isoformat(),
                ExecutionTarget.provider_metadata["inventory"]["checked_at"].as_string() <=
                    (now + timedelta(seconds=5)).isoformat(),
            ).values(
                state="ready", active=True, updated_at=now, last_error=None,
                provider_metadata=func.json_set(
                    func.coalesce(ExecutionTarget.provider_metadata, "{}"),
                    "$.attachment", func.json(json.dumps({**attachment, "telemetry": True})),
                    "$.managed_boot_id", boot,
                    "$.critical_runtime_manifest", func.json(json.dumps(compact_crit_manifest)),
                    "$.managed_inventory", func.json(json.dumps(managed_inv_payload)),
                    "$.critical_runtime_endpoint_sha256", endpoint_sha256,
                    "$.setup", func.json(json.dumps(ready_setup)),
                ),
                host_key_sha256=fingerprint,
                capabilities=func.json_patch(
                    func.coalesce(ExecutionTarget.capabilities, "{}"),
                    func.json(json.dumps(caps_patch)),
                ),
            ).execution_options(synchronize_session=False)
        )
        if published.rowcount != 1:
            await session.rollback()
            raise ExecutionTargetError(f"{provider_label} inventory or endpoint changed during attachment")
        await session.commit()
        await session.refresh(target)
        succeeded = True
        return _target_response(target)
    finally:
        if not succeeded and hasattr(provider, "on_target_deactivated"):
            try:
                await provider.on_target_deactivated(cleanup_target)
            except Exception:
                pass


def _can_remove_from_list(target) -> bool:
    inventory = (target.provider_metadata or {}).get("inventory", {})
    return (not target.active and target.state == "inactive"
            and inventory_fresh(target) and inventory.get("present") is False)


async def dismiss_target(session: AsyncSession, execution_target_id: str) -> ExecutionTargetResponse:
    """Hide a confirmed absent worker; retain Jobs, claims and historical lookup.

    This is not detach, cancellation or a provider delete. Rediscovered owned
    instances are always visible regardless of a previous dismissal.
    """
    now = datetime.utcnow()
    inventory = ExecutionTarget.provider_metadata["inventory"]
    changed = await session.execute(update(ExecutionTarget).where(
        ExecutionTarget.id == execution_target_id, ExecutionTarget.active.is_(False),
        ExecutionTarget.state == "inactive", inventory["status"].as_string() == "complete",
        inventory["present"].as_boolean().is_(False),
        inventory["checked_at"].as_string() >= (now - timedelta(seconds=INVENTORY_MAX_AGE_SECONDS)).isoformat(),
        inventory["checked_at"].as_string() <= now.isoformat(),
    ).values(provider_metadata=func.json_set(
        ExecutionTarget.provider_metadata, "$.dismissed_from_list", func.json("true")
    )).execution_options(synchronize_session=False))
    if changed.rowcount != 1:
        await session.rollback()
        if await session.get(ExecutionTarget, execution_target_id) is None:
            raise ExecutionTargetError("Execution target does not exist")
        raise ExecutionTargetError("Only a worker confirmed absent from current provider inventory can be removed; discover again")
    await session.commit()
    target = await get_target(session, execution_target_id)
    if str(getattr(target, "provider", "") or "").strip().lower() != "colab":
        attachment = (target.provider_metadata or {}).get("attachment")
        att_host = attachment.get("host") if isinstance(attachment, dict) else None
        att_port = attachment.get("port") if isinstance(attachment, dict) else None
        candidates = _collect_vast_host_port_candidates(target.host, target.port, att_host, att_port)
        await _prune_unowned_vast_host_keys(session, candidates, exclude_target_id=execution_target_id)
    return _target_response(target)


async def deactivate_target(
    session: AsyncSession,
    execution_target_id: str,
    *,
    force: bool = False,
) -> ExecutionTargetResponse:
    target = await get_target(session, execution_target_id)
    if await _has_nonterminal_jobs(session, execution_target_id):
        raise ExecutionTargetError(
            "Execution target has nonterminal Jobs and cannot be detached"
        )
    returning_job = await session.scalar(
        select(Job.id).where(
            Job.execution_target_id == execution_target_id,
            or_(
                Job.remote_state == "returning",
                Job.provenance["remote_diagnostics"]["state"].as_string() == "returning",
            ),
        ).limit(1)
    )
    if returning_job is not None:
        raise ExecutionTargetError(
            "Execution target has an active result pull in progress; wait or cancel the pull before detaching"
        )
    if not force:
        unpulled_job = await session.scalar(
            select(Job.id).where(
                Job.execution_target_id == execution_target_id,
                Job.remote_state.in_(("results_available", "result_pull_failed")),
            ).limit(1)
        )
        if unpulled_job is not None:
            raise ExecutionTargetError(
                "Execution target has unpulled remote results; pull results first or confirm detach with force=true"
            )
    no_blocking_jobs = ~exists(
        select(Job.id).where(
            Job.execution_target_id == ExecutionTarget.id,
            blocking_job_clause(),
        )
    )
    changed = await session.execute(update(ExecutionTarget).where(
        ExecutionTarget.id == execution_target_id, target_idle_clause(),
        ExecutionTarget.state != "probing", preload_idle_clause(),
        no_blocking_jobs,
    ).values(active=False, state="inactive", updated_at=datetime.utcnow()).execution_options(synchronize_session=False))
    if changed.rowcount != 1:
        await session.rollback()
        raise ExecutionTargetError("Worker has active setup, preload, or execution; cannot detach")
    await session.commit()
    await session.refresh(target)
    try:
        provider = get_provider(target.provider)
    except ValueError:
        provider = None
    if provider is not None:
        try:
            await provider.on_target_deactivated(target)
        except Exception:
            logging.getLogger(__name__).warning(
                "Provider cleanup on deactivate failed for %s", execution_target_id, exc_info=True
            )
    return _target_response(target)


async def remote_target_telemetry(target: ExecutionTarget) -> dict[str, Any]:
    """Admission reads only fresh, identity-bound cached VRAM; never polls SSH."""
    from .telemetry import remote_telemetry
    sample = remote_telemetry.read(target, include_history=False)
    if not target_eligible(target):
        return {**sample, "available": False, "error": "Execution target is not active and ready"}
    if any(gpu.get('memory_total_mb') is None or gpu.get('memory_used_mb') is None
           or gpu.get('memory_total_mb', 0) <= 0
           for gpu in sample['gpus']):
        sample.update(available=False, error='Remote VRAM readings unavailable')
    return sample


async def admit_target_resources(
    target: ExecutionTarget, *, required_cpus: int, required_memory_bytes: int,
    required_scratch_bytes: int, gpu_ids: list[int], minimum_gpu_memory_mb: int = 0,
) -> dict[str, Any]:
    """Bind compiled requirements to fresh target capacity, without changing science.

    The launch/compiler owner supplies the aggregate plan and bundle budget;
    Nextflow must enforce the returned CPU/RAM ceiling within this root attempt.
    Descendants subdivide this reservation, never reserve another target.
    """
    requirements = {"cpus": required_cpus, "memory_bytes": required_memory_bytes,
                    "scratch_bytes": required_scratch_bytes}
    if any(type(value) is not int or value < 0 for value in requirements.values()):
        raise ExecutionTargetError("Compiled resource requirements must be nonnegative integers")
    if not required_cpus or not required_memory_bytes:
        raise ExecutionTargetError("Compiled CPU and memory requirements must be explicit")
    sample = await remote_target_telemetry(target)
    if not sample.get("available"):
        raise ExecutionTargetError(sample.get("error") or "Fresh target capacity is unavailable")
    cpu, ram, disk = (sample.get(key) or {} for key in ("cpu", "ram", "disk"))
    observed = {"cpus": cpu.get("allocated_cores"),
                "memory_bytes": (ram["limit_bytes"] - ram["used_bytes"]
                                 if ram.get("limit_bytes") is not None and ram.get("used_bytes") is not None else None),
                "scratch_bytes": disk.get("free_bytes")}
    for key, required in requirements.items():
        available = observed[key]
        if not isinstance(available, (int, float)) or available < required:
            raise ExecutionTargetError(f"Target {key} capacity {available} cannot satisfy {required}")
    if disk.get("path") != target.remote_root:
        raise ExecutionTargetError("Scratch observation does not belong to the target work root")
    if type(minimum_gpu_memory_mb) is not int or minimum_gpu_memory_mb < 0:
        raise ExecutionTargetError("Compiled GPU physical capacity floor must be a nonnegative integer")
    devices = {row["index"]: row for row in sample.get("gpus", [])}
    if len(set(gpu_ids)) != len(gpu_ids) or any(i not in devices or not devices[i].get("uuid") for i in gpu_ids):
        raise ExecutionTargetError("Physical GPU identity is unavailable for the target assignment")
    if minimum_gpu_memory_mb and (not gpu_ids or any(
        devices[i].get("memory_total_mb", 0) < minimum_gpu_memory_mb for i in gpu_ids
    )):
        raise ExecutionTargetError(f"Assigned GPU physical capacity is below {minimum_gpu_memory_mb} MB")
    return {"schema": "bms.target-resource-admission.v1", "execution_target_id": str(target.id),
            "policy": "vram_packing", "observed_at": sample.get("observed_at"),
            "required": requirements, "available": observed,
            "minimum_gpu_memory_mb": minimum_gpu_memory_mb,
            "devices": [{"gpu_index": i, "gpu_uuid": devices[i]["uuid"]} for i in gpu_ids]}


def selected_plan_cpu_ram_requirements(plan) -> dict[str, int]:
    """Pure CPU/RAM/GPU count projection from a selected native plan or metadata."""
    import re
    from decimal import Decimal
    from types import SimpleNamespace
    from biomodstack_local_resources import GIB

    if isinstance(plan, dict):
        resources = plan.get("resources")
        if isinstance(resources, dict):
            req = resources.get("required")
            if isinstance(req, dict):
                req_cpus = req.get("cpus")
                req_mem = req.get("memory_bytes")
                cpus_val = int(req_cpus) if isinstance(req_cpus, int) and not isinstance(req_cpus, bool) and req_cpus > 0 else 0
                mem_val = int(req_mem) if isinstance(req_mem, int) and not isinstance(req_mem, bool) and req_mem > 0 else 0
                if cpus_val > 0 or mem_val > 0:
                    req_gpus = req.get("gpus")
                    min_gpu_mb = req.get("minimum_gpu_memory_mb")
                    return {
                        "cpus": cpus_val,
                        "memory_bytes": mem_val,
                        "required_gpus": int(req_gpus) if isinstance(req_gpus, int) and not isinstance(req_gpus, bool) and req_gpus > 0 else 0,
                        "minimum_gpu_memory_mb": int(min_gpu_mb) if isinstance(min_gpu_mb, int) and not isinstance(min_gpu_mb, bool) and min_gpu_mb > 0 else 0,
                    }
        metadata = plan.get("metadata") if isinstance(plan.get("metadata"), dict) else plan
        raw_components = [
            row
            for key in ("static_components", "dynamic_templates")
            for row in (metadata.get(key) or [])
            if isinstance(row, dict)
        ]
        components = tuple(
            SimpleNamespace(
                **dict(
                    row,
                    resources_json=(
                        row["resources_json"]
                        if isinstance(row.get("resources_json"), str)
                        else json.dumps(row.get("resources_json") or {})
                    ),
                )
            )
            for row in raw_components
        )
        raw_native_params = plan.get("native_parameters_json")
    else:
        metadata = getattr(plan, "metadata", plan)
        components = (*getattr(metadata, "static_components", ()), *getattr(metadata, "dynamic_templates", ()))
        raw_native_params = getattr(plan, "native_parameters_json", None)

    native_params: dict[str, Any] = {}
    if isinstance(raw_native_params, dict):
        native_params = raw_native_params
    elif isinstance(raw_native_params, (str, bytes)) and raw_native_params:
        try:
            parsed_params = json.loads(raw_native_params)
            if isinstance(parsed_params, dict):
                native_params = parsed_params
        except (TypeError, ValueError):
            native_params = {}

    if not components:
        return {"cpus": 0, "memory_bytes": 0, "required_gpus": 0, "minimum_gpu_memory_mb": 0}

    coordinator_max_cpus = 1
    coordinator_max_memory_bytes = 2 * GIB
    cpus = memory = required_gpus = minimum_gpu_memory_mb = 0
    coordinators: dict[str, tuple[int, int]] = {}
    for component in components:
        try:
            raw_res = getattr(component, "resources_json", None)
            resource = json.loads(raw_res) if isinstance(raw_res, str) else (raw_res or {})
            cpu = (resource.get("cpus") or {}).get("value")
            raw_memory = (resource.get("memory") or {}).get("value")
            match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(B|KB|MB|GB|TB)", str(raw_memory or "").strip(), re.IGNORECASE)
            if type(cpu) is not int or cpu <= 0 or match is None:
                continue
            scale = {"B": 1, "KB": GIB // (1024 * 1024), "MB": GIB // 1024, "GB": GIB, "TB": GIB * 1024}[match[2].upper()]
            size = Decimal(match[1]) * scale
            if size <= 0 or size != int(size):
                continue
            gpu = resource.get("gpu")
            count = gpu.get("count", 0) if isinstance(gpu, dict) else 0
            if type(count) is not int or count < 0:
                count = 0
            authority_text = str(getattr(component, "authority", "") or "").lower()
            if isinstance(gpu, dict):
                for _kw, _pname, _max_n in (
                    ("opendde", "opendde_cp_size", 8),
                    ("protenix", "protenix_gpu_count", 16),
                    ("boltz", "boltz_gpu_count", 16),
                    ("esmfold2", "esmfold2_gpu_count", 16),
                ):
                    if _kw in authority_text and _pname in native_params and not (_kw == "boltz" and "boltz_cp" in authority_text):
                        raw_n = native_params.get(_pname)
                        if isinstance(raw_n, str) and raw_n.strip().isdigit():
                            n_val = int(raw_n.strip())
                        elif isinstance(raw_n, int) and not isinstance(raw_n, bool):
                            n_val = raw_n
                        else:
                            n_val = 0
                        if 1 <= n_val <= _max_n and n_val > count:
                            count = n_val
            floor = gpu.get("minimum_gpu_memory_mb", 0) if isinstance(gpu, dict) else 0
            if type(floor) is int and floor > 0:
                minimum_gpu_memory_mb = max(minimum_gpu_memory_mb, floor)
            role = resource.get("execution_role", "compute")
            if role == "coordinator":
                key = str(getattr(component, "authority", ""))
                previous = coordinators.get(key, (0, 0))
                coordinators[key] = (
                    max(previous[0], min(cpu, coordinator_max_cpus)),
                    max(previous[1], min(int(size), coordinator_max_memory_bytes)),
                )
            else:
                cpus = max(cpus, cpu)
                memory = max(memory, int(size))
                required_gpus = max(required_gpus, count)
        except (KeyError, TypeError, ValueError):
            continue
    coord_cpus = max((row[0] for row in coordinators.values()), default=0)
    coord_mem = max((row[1] for row in coordinators.values()), default=0)
    return {
        "cpus": cpus + coord_cpus,
        "memory_bytes": memory + coord_mem,
        "required_gpus": required_gpus,
        "minimum_gpu_memory_mb": minimum_gpu_memory_mb,
    }


def selected_plan_target_resources(target, plan, *, gpu_ids, scratch_bytes) -> dict[str, Any]:
    """Pure native requirement projection for synchronous bundle preparation.

    The shared adapter serializes compute tasks across root and descendants with
    one inherited slot. Native waiters retain CPU/RAM while children compute:
    reserve their conservative sum (one fork per declared authority) in addition
    to the compute maximum. No coordinator may consume GPU compute capacity.
    """
    import re
    from biomodstack_local_resources import GIB

    if isinstance(plan, dict):
        # Retained authenticated contexts use the same resource projection as
        # in-process compiler plans; do not recompile science to renew admission.
        from types import SimpleNamespace
        metadata = plan['metadata']
        components = tuple(SimpleNamespace(**dict(row,
            resources_json=json.dumps(row['resources_json'])))
            for key in ('static_components', 'dynamic_templates') for row in metadata[key])
        raw_native_params = plan.get('native_parameters_json')
    else:
        components = (*plan.metadata.static_components, *plan.metadata.dynamic_templates)
        raw_native_params = getattr(plan, 'native_parameters_json', None)
    native_params: dict[str, Any] = {}
    if isinstance(raw_native_params, dict):
        native_params = raw_native_params
    elif isinstance(raw_native_params, (str, bytes)) and raw_native_params:
        try:
            parsed_params = json.loads(raw_native_params)
            if isinstance(parsed_params, dict):
                native_params = parsed_params
        except (TypeError, ValueError):
            native_params = {}
    if not components:
        raise ExecutionTargetError("Selected plan has no native resource declarations")
    # Coordinator waiters are lightweight sequential polling loops (maxForks=1)
    # that sleep while children execute. Cap each waiter's incremental overlap
    # contribution to realistic polling overhead and take the sequential maximum
    # across declared waiters rather than summing full compute-sized defaults.
    coordinator_max_cpus = 1
    coordinator_max_memory_bytes = 2 * GIB
    cpus = memory = required_gpus = minimum_gpu_memory_mb = 0
    coordinators = {}
    declarations = []
    for component in components:
        try:
            resource = json.loads(component.resources_json)
            cpu = resource["cpus"]["value"]
            raw_memory = resource["memory"]["value"]
            # Nextflow MemoryUnit uses binary units even for its GB spelling.
            match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(B|KB|MB|GB|TB)",
                                 str(raw_memory).strip(), re.IGNORECASE)
            if type(cpu) is not int or cpu <= 0 or match is None:
                raise ValueError("unresolved CPU/memory value")
            from decimal import Decimal
            scale = {"B": 1, "KB": GIB // (1024 * 1024), "MB": GIB // 1024,
                     "GB": GIB, "TB": GIB * 1024}[match[2].upper()]
            size = Decimal(match[1]) * scale
            if size <= 0 or size != int(size):
                raise ValueError("invalid native memory quantity")
            gpu = resource.get("gpu")
            count = gpu["count"] if gpu is not None else 0
            if type(count) is not int or count < 0:
                raise ValueError("unresolved GPU count")
            authority_text = str(getattr(component, "authority", "") or "").lower()
            if gpu is not None:
                for _kw, _pname, _max_n in (
                    ("opendde", "opendde_cp_size", 8),
                    ("protenix", "protenix_gpu_count", 16),
                    ("boltz", "boltz_gpu_count", 16),
                    ("esmfold2", "esmfold2_gpu_count", 16),
                ):
                    if _kw in authority_text and _pname in native_params and not (_kw == "boltz" and "boltz_cp" in authority_text):
                        raw_n = native_params.get(_pname)
                        if isinstance(raw_n, bool):
                            raise ValueError(f"invalid {_pname}")
                        if isinstance(raw_n, str) and raw_n.strip().isdigit():
                            n_val = int(raw_n.strip())
                        elif isinstance(raw_n, int):
                            n_val = raw_n
                        else:
                            raise ValueError(f"invalid {_pname}")
                        if not 1 <= n_val <= _max_n:
                            raise ValueError(f"{_pname} out of bounds (1..{_max_n})")
                        if n_val > count:
                            count = n_val
                            resource = dict(resource, gpu={**gpu, "count": count})
            floor = gpu.get("minimum_gpu_memory_mb", 0) if gpu else 0
            if type(floor) is not int or floor < 0:
                raise ValueError("unresolved physical GPU capacity floor")
            minimum_gpu_memory_mb = max(minimum_gpu_memory_mb, floor)
            role = resource.get('execution_role', 'compute')
            if role not in {'compute', 'coordinator'}:
                raise ValueError('unknown native execution role')
            if role == 'coordinator':
                from native_components import NATIVE_COORDINATORS
                if (component.authority not in NATIVE_COORDINATORS or count
                        or resource.get('max_forks') != 1 or component.expansion_authority):
                    raise ValueError('coordinator exemption requires a bounded native waiter')
                previous = coordinators.get(component.authority, (0, 0))
                coordinators[component.authority] = (
                    max(previous[0], min(cpu, coordinator_max_cpus)),
                    max(previous[1], min(int(size), coordinator_max_memory_bytes)),
                )
        except (KeyError, TypeError, ValueError) as exc:
            raise ExecutionTargetError(
                f"Native resource declaration unresolved: {component.component_key}: {exc}"
            ) from exc
        declarations.append({"component_key": component.component_key, "cpus": cpu,
            "memory_bytes": int(size), "gpu_count": count, "native_policy": resource})
        if role == 'compute':
            cpus, memory, required_gpus = max(cpus, cpu), max(memory, int(size)), max(required_gpus, count)
    coordinator_budget = {
        'cpus': max((row[0] for row in coordinators.values()), default=0),
        'memory_bytes': max((row[1] for row in coordinators.values()), default=0),
    }
    compute_budget = {'cpus': cpus, 'memory_bytes': memory}
    cpus += coordinator_budget['cpus']
    memory += coordinator_budget['memory_bytes']
    caps = getattr(target, "capabilities", None)
    raw_target_gpus = caps.get("gpu_count") if isinstance(caps, dict) else None
    if isinstance(raw_target_gpus, int) and not isinstance(raw_target_gpus, bool) and raw_target_gpus > 0:
        if required_gpus > raw_target_gpus:
            raise ExecutionTargetError(
                f"Selected plan requires {required_gpus} GPU(s), exceeding target capacity ({raw_target_gpus})"
            )
    if len(gpu_ids) < required_gpus:
        raise ExecutionTargetError("Selected plan GPU requirement exceeds assigned target devices")
    return {"schema": "bms.selected-plan-target-resources.v1",
            "execution_target_id": str(target.id), "policy": "vram_packing",
            "required": {"cpus": cpus, "memory_bytes": memory, "scratch_bytes": scratch_bytes},
            "gpu_ids": list(gpu_ids), "components": declarations,
            "compute": compute_budget, "coordinator_overlap": coordinator_budget,
            "minimum_gpu_memory_mb": minimum_gpu_memory_mb,
            "admission_required": True}


async def active_remote_telemetry(
    session: AsyncSession, since: str | None = None,
    execution_target_id: str | None = None,
) -> dict[str, Any]:
    query = status_query().where(ExecutionTarget.active.is_(True))
    if execution_target_id is not None:
        query = query.where(ExecutionTarget.id == execution_target_id)
    # Preserve the single-worker API, but never choose an arbitrary fleet member.
    candidates = [_status_row(row) for row in (await session.execute(query.limit(2))).mappings()]
    target = candidates[0] if len(candidates) == 1 else None
    from .telemetry import remote_telemetry
    value = remote_telemetry.read(target, since)
    if len(candidates) > 1:
        value['error'] = 'Select an execution target to view fleet telemetry'
    return value
