from __future__ import annotations

import asyncio
import copy
import secrets
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Any, Protocol
from urllib.parse import urlsplit

from .errors import ConnectionStateError, ProfileStoreError, RobotResponseError, RobotTimeoutError, TargetPolicyError
from .models import (
    DEFAULT_BIOXP_FRESHNESS_BUDGET_SECONDS,
    BioXpProfile,
    BioXpSnapshot,
)
from .profile_store import BioXpProfileStore
from .robot_client import BioXpRobotClient, CameraImage, RobotBytesResponse
from .target_policy import BioXpTargetPolicy, ValidatedBioXpTarget


class RobotClientProtocol(Protocol):
    async def probe(self) -> dict[str, Any]: ...

    async def probe_status_only(self) -> dict[str, Any]: ...

    async def request(
        self,
        route_name: str,
        *,
        json_data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        path_params: dict[str, str] | None = None,
        timeout_override: float | None = None,
    ) -> dict[str, Any]: ...

    async def request_bytes(
        self,
        route_name: str,
        *,
        json_data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        path_params: dict[str, str] | None = None,
        max_bytes: int = 64 * 1024 * 1024,
    ) -> RobotBytesResponse: ...

    async def camera_status(self) -> dict[str, Any]: ...

    async def camera_latest(self) -> CameraImage: ...

    async def camera_snapshot(self) -> CameraImage: ...

    async def camera_stream_start(self) -> dict[str, Any]: ...

    async def camera_stream_state(self) -> dict[str, Any]: ...

    async def camera_illumination_state(self) -> dict[str, Any]: ...

    async def camera_rgb(self, *, r: int, g: int, b: int) -> dict[str, Any]: ...

    async def camera_illumination(self, *, channel: int, on: bool) -> dict[str, Any]: ...

    async def camera_stream_stop(self) -> dict[str, Any]: ...

    def camera_mjpeg_stream(self) -> Any: ...

    async def close(self) -> None: ...


ClientFactory = Callable[[ValidatedBioXpTarget], RobotClientProtocol]
Clock = Callable[[], datetime]


def _is_exact_xz_action(action_id: str | None) -> bool:
    return isinstance(action_id, str) and action_id.startswith(("oem.x.", "oem.z."))


@dataclass(slots=True)
class _GenerationLease:
    generation: int
    client: RobotClientProtocol
    state: str = "OPEN"
    lease_count: int = 0
    zero_lease_event: asyncio.Event = field(default_factory=asyncio.Event)

    def __post_init__(self) -> None:
        self.zero_lease_event.set()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def mask_target_url(value: str) -> str:
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    if len(host) <= 4:
        masked = "*" * len(host)
    else:
        masked = f"{host[:2]}***{host[-1:]}"
    if ":" in host:
        masked = f"[{masked}]"
    return f"{parsed.scheme}://{masked}:{parsed.port}" if parsed.port else f"{parsed.scheme}://{masked}"


class BioXpConnectionService:
    """The sole owner of active target, generation, client, and observations."""

    def __init__(
        self,
        profile_store: BioXpProfileStore,
        target_policy: BioXpTargetPolicy,
        *,
        client_factory: ClientFactory | None = None,
        freshness_budget_seconds: float | None = DEFAULT_BIOXP_FRESHNESS_BUDGET_SECONDS,
        active_probe_interval_seconds: float | None = None,
        clock: Clock | None = None,
        initial_generation: int | None = None,
        v2_enqueue_timeout_seconds: float = 20.0,
        interrupt_timeout_seconds: float = 10.0,
        drain_timeout_seconds: float = 5.0,
    ) -> None:
        self.profile_store = profile_store
        self.target_policy = target_policy
        self.client_factory = client_factory or (lambda target: BioXpRobotClient(target))
        self.freshness_budget_seconds = freshness_budget_seconds
        if active_probe_interval_seconds is not None and active_probe_interval_seconds <= 0:
            raise ValueError("active probe interval must be positive")
        if v2_enqueue_timeout_seconds <= 0 or interrupt_timeout_seconds <= 0 or drain_timeout_seconds <= 0:
            raise ValueError("BioXP request timeouts must be positive")
        self.active_probe_interval_seconds = active_probe_interval_seconds
        self.v2_enqueue_timeout_seconds = v2_enqueue_timeout_seconds
        self.interrupt_timeout_seconds = interrupt_timeout_seconds
        self.drain_timeout_seconds = drain_timeout_seconds
        self.clock = clock or _utcnow
        self._transition_lock = asyncio.Lock()
        self._probe_lock = asyncio.Lock()
        self._v1_workflow_lock = asyncio.Lock()
        self._v2_enqueue_lock = asyncio.Lock()
        self._v2_query_locks: dict[tuple[str, tuple[tuple[str, Any], ...]], asyncio.Lock] = {}
        self._v2_query_revision = 0
        self._v2_query_cache: dict[tuple[str, tuple[tuple[str, Any], ...]], tuple[int, float, dict[str, Any]]] = {}
        self._last_v2_pipettes: tuple[int, float, list[int]] | None = None
        self._terminal_observations: dict[tuple[int, str], None] = {}
        self._interrupt_lock = asyncio.Lock()
        self._client: RobotClientProtocol | None = None
        self._active_target: ValidatedBioXpTarget | None = None
        # Opaque per-process epoch: delayed requests from a previous process
        # cannot match the first connection generation after restart.
        self._generation = initial_generation if initial_generation is not None else max(1, secrets.randbits(40) << 12)
        self._observed_at: datetime | None = None
        self._last_reachable: bool | None = None
        self._last_runtime_ready: bool | None = None
        self._last_hardware_ready: bool | None = None
        self._hardware_observed_at: datetime | None = None
        self._hardware_observation_fresh: bool | None = None
        self._hardware_evidence_error: str | None = None
        self._hardware_fresh_for_seconds: float | None = None
        self._hardware_snapshot_identity: tuple[object, ...] | None = None
        self._capabilities: tuple[str, ...] = ()
        self._maintenance_state: dict[str, Any] | None = None
        self._ownership: dict[str, Any] | None = None
        self._last_error: str | None = None
        self._active_probe_task: asyncio.Task[None] | None = None
        self._generation_leases: dict[int, _GenerationLease] = {}
        self._drain_tasks: set[asyncio.Task[None]] = set()
        self._remote_request_tasks: set[asyncio.Task[dict[str, Any]]] = set()
        self._profile_revision = 0
        # Pending HTTP observations only: no receipt cache or durable relay log.
        self._update_waiters: dict[asyncio.Future, tuple[int | None, int | None, float]] = {}
        self._update_task: asyncio.Task[None] | None = None
        self._update_wake = asyncio.Event()
        self._update_source: tuple[str, int] | None = None

    async def operator_updates(
        self, *, expected_generation: int, after_sequence: int | None = None,
        after_pose_sequence: int | None = None, wait_s: float = 25.0,
    ) -> dict[str, Any]:
        if self._update_task is not None and self._update_task.cancelling():
            await asyncio.gather(self._update_task, return_exceptions=True)
        async with self._transition_lock:
            lease = self._acquire_lease_locked(expected_generation, require_fresh=False)
        await self._release_lease(lease)
        if expected_generation != self._generation or lease.client is not self._client:
            raise ConnectionStateError("BioXP connection generation changed during update subscription")
        future = asyncio.get_running_loop().create_future()
        self._update_waiters[future] = (after_sequence, after_pose_sequence, wait_s)
        self._update_wake.set()
        if self._update_task is None:
            self._update_task = asyncio.create_task(
                self._operator_updates_loop(expected_generation), name="bioxp-operator-updates",
            )
        try:
            return await future
        finally:
            self._update_waiters.pop(future, None)
            self._update_wake.set()
            if not self._update_waiters and self._update_task is not None:
                # Await cancellation before another subscriber can replace this
                # owner; the old transport must not survive an unused feed.
                task = self._update_task
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    @staticmethod
    def _effective_update_wait(
        waiters: Mapping[asyncio.Future, tuple[int | None, int | None, float]],
        cursor: tuple[int | None, int | None],
    ) -> float | None:
        same = [v[2] for v in waiters.values() if v[:2] == cursor]
        if not same:
            return None
        wait_s = min(same)
        others = [v[2] for v in waiters.values() if v[:2] != cursor]
        if others:
            # Cap the wait so a queued different cursor does not sit behind a
            # long poll, while keeping a >=0.25 s floor when other waiters are
            # themselves long-polling so concurrent cursors cannot 0 ms hot-loop.
            other_min = min(others)
            wait_s = min(wait_s, 0.25 if other_min > 0 else 0.0)
        return wait_s

    async def _operator_updates_loop(self, generation: int) -> None:
        try:
            while self._update_waiters:
                # One bounded native page, shared by all identical cursors.
                # Different/slow cursors take turns using the same transport;
                # native SQLite remains the only catch-up history owner.
                first = next(iter(self._update_waiters.values()))
                cursor = first[:2]
                wait_s = self._effective_update_wait(self._update_waiters, cursor)
                if wait_s is None:
                    continue
                self._update_wake.clear()
                params = {"wait_s": wait_s}
                for key, value in zip(("after_sequence", "after_pose_sequence"), cursor):
                    if value is not None:
                        params[key] = value
                async with self.active_query_lease(expected_generation=generation, require_fresh=False) as client:
                    async def read() -> dict[str, Any]:
                        try:
                            async with asyncio.timeout(wait_s + 5.0):
                                return await client.request("operator_updates", params=params, timeout_override=wait_s + 5.0)
                        except TimeoutError as exc:
                            raise RobotTimeoutError("BioXP operator update wait timed out", dispatched=True) from exc
                    request = asyncio.create_task(read())
                    wake = asyncio.create_task(self._update_wake.wait())
                    try:
                        while not request.done():
                            done, _ = await asyncio.wait((request, wake), return_when=asyncio.FIRST_COMPLETED)
                            if request in done:
                                break
                            # Shorten an in-flight wait only when new demand
                            # requires an even shorter deadline or no waiters
                            # remain for this cursor. Cancellation is GET-only.
                            next_wait_s = self._effective_update_wait(self._update_waiters, cursor)
                            if next_wait_s is None or next_wait_s < wait_s:
                                break
                            self._update_wake.clear()
                            wake = asyncio.create_task(self._update_wake.wait())
                        if not request.done():
                            continue
                        payload = request.result()
                    finally:
                        request.cancel()
                        wake.cancel()
                        await asyncio.gather(request, wake, return_exceptions=True)
                if generation != self._generation:
                    raise ConnectionStateError("BioXP connection generation changed during update wait")
                if (
                    not isinstance(payload, Mapping)
                    or not isinstance(payload.get("source_instance_id"), str)
                    or not payload["source_instance_id"]
                    or type(payload.get("ownership_generation")) is not int
                ):
                    raise RobotResponseError(
                        502,
                        "BioXP robot returned a malformed operator updates envelope",
                    )
                source = (payload["source_instance_id"], payload["ownership_generation"])
                replaced = self._update_source is not None and self._update_source[0] != source[0]
                self._update_source = source
                # Invalidate cached v2 queries before waking waiters so follow-up reads stay fresh.
                self._invalidate_v2_query_cache()
                for future, values in tuple(self._update_waiters.items()):
                    if values[:2] == cursor or replaced:
                        self._update_waiters.pop(future, None)
                        if not future.done():
                            future.set_result(payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            for future in tuple(self._update_waiters):
                if not future.done():
                    future.set_exception(exc)
            self._update_waiters.clear()
        finally:
            if self._update_task is asyncio.current_task():
                self._update_task = None

    def _stop_operator_updates_locked(self) -> None:
        if self._update_task is not None:
            self._update_task.cancel()
        for future in tuple(self._update_waiters):
            if not future.done():
                future.set_exception(ConnectionStateError("BioXP connection generation changed during update wait"))
        self._update_waiters.clear()
        self._update_source = None

    async def save_profile(self, profile: BioXpProfile) -> BioXpSnapshot:
        canonical = self.target_policy.validate(profile.api_url)
        async with self._transition_lock:
            existing = self.profile_store.load()
            freshness_budget_seconds = (
                profile.freshness_budget_seconds
                if "freshness_budget_seconds" in profile.model_fields_set or existing is None
                else existing.freshness_budget_seconds
            )
            normalized = profile.model_copy(update={
                "api_url": canonical.api_url,
                "freshness_budget_seconds": freshness_budget_seconds,
            })
            await self._deactivate_locked(increment=bool(self._client or self._active_target))
            self.profile_store.save(normalized)
            self._profile_revision += 1
            self.freshness_budget_seconds = normalized.freshness_budget_seconds
        return self.snapshot()

    async def forget_profile(self) -> BioXpSnapshot:
        async with self._transition_lock:
            await self._deactivate_locked(increment=True)
            self.profile_store.forget()
            self._profile_revision += 1
            self.freshness_budget_seconds = DEFAULT_BIOXP_FRESHNESS_BUDGET_SECONDS
        return self.snapshot()

    async def set_freshness_budget_seconds(self, value: float | None) -> BioXpSnapshot:
        """Persist the BMS age-expiry policy without reconnecting or touching hardware."""
        async with self._transition_lock:
            profile = self.profile_store.load()
            if profile is None:
                raise ConnectionStateError("Save a BioXP profile before changing freshness policy")
            updated = profile.model_copy(update={"freshness_budget_seconds": value})
            self.profile_store.save(updated)
            self._profile_revision += 1
            self.freshness_budget_seconds = value
        return self.snapshot()

    async def connect(self) -> BioXpSnapshot:
        async with self._transition_lock:
            profile = self.profile_store.load()
            profile_revision = self._profile_revision
            starting_client = self._client
            starting_generation = self._generation
        if profile is None:
            raise ConnectionStateError("Save a BioXP saved profile before connecting")
        try:
            target = await self.target_policy.validate_for_connection(profile.api_url)
        except TargetPolicyError as exc:
            async with self._transition_lock:
                if self._connect_context_matches_locked(
                    profile,
                    profile_revision,
                    starting_client,
                    starting_generation,
                ):
                    await self._deactivate_locked(increment=bool(self._client or self._active_target))
                    self._last_error = str(exc)
            raise
        candidate = self.client_factory(target)
        request_started_at = self.clock()
        try:
            payload = await candidate.probe_status_only()
        except Exception as exc:
            await candidate.close()
            async with self._transition_lock:
                if not self._connect_context_matches_locked(
                    profile,
                    profile_revision,
                    starting_client,
                    starting_generation,
                ):
                    raise ConnectionStateError("BioXP profile or connection changed during connect") from exc
                await self._deactivate_locked(increment=True)
                self._last_error = str(exc) or exc.__class__.__name__
            raise ConnectionStateError(str(exc) or "BioXP robot probe failed") from exc
        async with self._transition_lock:
            if not self._connect_context_matches_locked(
                profile,
                profile_revision,
                starting_client,
                starting_generation,
            ):
                stale_candidate = True
            else:
                self._stop_active_probe_locked()
                self._mark_current_draining_locked(increment=False)
                self._generation += 1
                self.freshness_budget_seconds = profile.freshness_budget_seconds
                self._active_target = target
                self._client = candidate
                self._generation_leases[self._generation] = _GenerationLease(self._generation, candidate)
                self._apply_probe_payload(payload, request_started_at=request_started_at)
                self._start_active_probe_locked()
                stale_candidate = False
        if stale_candidate:
            await candidate.close()
            raise ConnectionStateError("BioXP profile or connection changed during connect")
        return self.snapshot()

    def _connect_context_matches_locked(
        self,
        profile: BioXpProfile,
        profile_revision: int,
        starting_client: RobotClientProtocol | None,
        starting_generation: int,
    ) -> bool:
        return (
            self._profile_revision == profile_revision
            and self._client is starting_client
            and self._generation == starting_generation
            and self.profile_store.load() == profile
        )

    async def probe(self) -> BioXpSnapshot:
        return await self._probe_and_rebind(status_only=False)

    async def probe_status_only(self) -> BioXpSnapshot:
        return await self._probe_and_rebind(status_only=True)

    async def _probe_and_rebind(self, *, status_only: bool) -> BioXpSnapshot:
        async with self._transition_lock:
            client = self._client
            target = self._active_target
            generation = self._generation
            if client is None or target is None:
                raise ConnectionStateError("BioXP saved profile is not actively connected")
        try:
            validated = await self.target_policy.validate_for_connection(target.api_url)
        except TargetPolicyError as exc:
            async with self._transition_lock:
                if client is self._client and generation == self._generation:
                    await self._deactivate_locked(increment=True)
                    self._last_error = str(exc)
            raise

        if validated != target:
            candidate = self.client_factory(validated)
            request_started_at = self.clock()
            try:
                payload = (
                    await candidate.probe_status_only()
                    if status_only
                    else await candidate.probe()
                )
            except Exception as exc:
                await candidate.close()
                async with self._transition_lock:
                    if client is self._client and generation == self._generation:
                        await self._deactivate_locked(increment=True)
                        self._record_probe_failure(exc)
                return self.snapshot()
            async with self._transition_lock:
                if client is not self._client or generation != self._generation:
                    close_candidate = True
                else:
                    self._stop_active_probe_locked()
                    self._mark_current_draining_locked(increment=False)
                    self._generation += 1
                    self._client = candidate
                    self._active_target = validated
                    self._generation_leases[self._generation] = _GenerationLease(self._generation, candidate)
                    self._apply_probe_payload(payload, request_started_at=request_started_at)
                    self._start_active_probe_locked()
                    close_candidate = False
            if close_candidate:
                await candidate.close()
            return self.snapshot()

        async with self._transition_lock:
            if client is not self._client or generation != self._generation:
                raise ConnectionStateError("BioXP connection generation changed during probe")
            lease = self._acquire_lease_locked(generation, require_fresh=False)
        request_started_at = self.clock()
        try:
            payload = await client.probe_status_only() if status_only else await client.probe()
        except Exception as exc:
            async with self._transition_lock:
                if client is self._client and generation == self._generation:
                    self._record_probe_failure(exc)
            return self.snapshot()
        finally:
            await self._release_lease(lease)
        async with self._transition_lock:
            if client is self._client and generation == self._generation:
                self._apply_probe_payload(payload, request_started_at=request_started_at)
        return self.snapshot()

    async def request_active(
        self,
        route_name: str,
        *,
        expected_generation: int,
        require_fresh: bool = True,
        json_data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        path_params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Dispatch against one generation while excluding disconnect/rebind."""
        async with self.active_request_lease(
            expected_generation=expected_generation,
            require_fresh=require_fresh,
        ) as client:
            async with self._v1_workflow_lock:
                return await self._request_client(
                    client,
                    route_name,
                    json_data=json_data,
                    params=params,
                    path_params=path_params,
                )

    async def request_active_oem_action(
        self,
        route_name: str,
        *,
        expected_generation: int,
        json_data: dict[str, Any],
        path_params: dict[str, str],
    ) -> dict[str, Any]:
        """Dispatch one exact X/Z OEM action without the BMS workflow lock."""
        action_id = path_params.get("action_id")
        if route_name != "invoke_operator_action" or not _is_exact_xz_action(action_id):
            raise ValueError("BioXP direct OEM action transport is reserved for exact X/Z actions")
        async with self.active_request_lease(
            expected_generation=expected_generation,
            require_fresh=False,
        ) as client:
            return await self._request_client(
                client,
                route_name,
                json_data=json_data,
                path_params=path_params,
            )

    async def request_active_v2_enqueue(
        self,
        route_name: str,
        *,
        expected_generation: int,
        json_data: dict[str, Any],
        path_params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        # Explicit query-only deck refresh may repair a stale status/readiness
        # observation. Freshness is observational for every enqueue action;
        # the addressed robot owns admission.
        query_only_refresh = (
            route_name == "invoke_operator_action_v2"
            and path_params == {"action_id": "oem.deck.collect_authority"}
            and json_data.get("inputs") == {}
        )
        return await self._request_with_retained_timeout(
            lane_lock=self._v2_enqueue_lock,
            timeout_seconds=self.v2_enqueue_timeout_seconds,
            timeout_label="BioXP v2 enqueue lane",
            route_name=route_name,
            expected_generation=expected_generation,
            require_fresh=not query_only_refresh,
            json_data=json_data,
            path_params=path_params,
        )

    async def request_active_bytes(
        self,
        route_name: str,
        *,
        expected_generation: int,
        require_fresh: bool = True,
        json_data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        path_params: dict[str, str] | None = None,
        max_bytes: int = 64 * 1024 * 1024,
    ) -> RobotBytesResponse:
        async with self.active_request_lease(
            expected_generation=expected_generation,
            require_fresh=require_fresh,
        ) as client:
            return await client.request_bytes(
                route_name,
                json_data=json_data,
                params=params,
                path_params=path_params,
                max_bytes=max_bytes,
            )

    async def request_active_query(
        self,
        route_name: str,
        *,
        expected_generation: int,
        require_fresh: bool = True,
        json_data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        path_params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Run one query without holding the command/lifecycle lock remotely."""
        async with self.active_query_lease(
            expected_generation=expected_generation,
            require_fresh=require_fresh,
        ) as client:
            kwargs: dict[str, Any] = {}
            if json_data is not None:
                kwargs["json_data"] = json_data
            if params is not None:
                kwargs["params"] = params
            if path_params is not None:
                kwargs["path_params"] = path_params
            return await client.request(route_name, **kwargs)

    async def request_active_v2_query(
        self,
        route_name: str,
        *,
        expected_generation: int,
        params: dict[str, Any] | None = None,
        path_params: dict[str, str] | None = None,
        use_cache: bool = True,
    ) -> dict[str, Any]:
        # These registered GETs are passive observations. Stored status does
        # not grant or revoke admission; connection identity is checked below.
        passive = route_name in {
            "operator_control_catalog_v2", "operator_dashboard_v2",
            "operator_action_receipt_v2", "operator_command_status_v2",
            "operator_command_identity",
            "protocol_jobs", "protocol_job", "calibration_settings", "calibration_run", "tip_offsets", "lld_profiles", "depth_offsets", "plate_profiles",
        }
        # Cache dashboard/catalog representations keyed by route + query params.
        cache_key: tuple[str, tuple[tuple[str, Any], ...]] | None = None
        if route_name in {"operator_control_catalog_v2", "operator_dashboard_v2"} and not path_params:
            candidate_key = (route_name, tuple(sorted((params or {}).items())))
            try:
                hash(candidate_key)
            except TypeError:
                cache_key = None
            else:
                cache_key = candidate_key
        cacheable = cache_key is not None
        async with self.active_query_lease(
            expected_generation=expected_generation,
            require_fresh=not passive,
        ) as client:
            try:
                async with asyncio.timeout(15.0):
                    revision = self._v2_query_revision
                    # Uncached reads never queue behind other queries. Only
                    # duplicate cacheable reads share a lock, within this epoch.
                    if use_cache and cache_key is not None:
                        if len(self._v2_query_locks) > 64 and cache_key not in self._v2_query_locks:
                            stale_lock_keys = [
                                k for k, existing_lock in self._v2_query_locks.items()
                                if not existing_lock.locked() and k not in self._v2_query_cache
                            ]
                            for k in stale_lock_keys:
                                self._v2_query_locks.pop(k, None)
                        lock = self._v2_query_locks.setdefault(cache_key, asyncio.Lock())
                    else:
                        lock = asyncio.Lock()
                    async with lock:
                        now = asyncio.get_running_loop().time()
                        if use_cache and cache_key is not None:
                            cached = self._v2_query_cache.get(cache_key)
                            if cached is not None:
                                cached_generation, cached_at, cached_payload = cached
                                if cached_generation == expected_generation and now - cached_at <= 5.0:
                                    return cached_payload
                        payload = await self._request_client(
                            client,
                            route_name,
                            params=params,
                            path_params=path_params,
                            timeout_override=12.0,
                        )
                        # First exact terminal observation expires the short
                        # dashboard/catalog cache. No probe or hardware collect.
                        command_id = payload.get("command_id")
                        if (route_name in {"operator_action_receipt_v2", "operator_command_status_v2"}
                            and payload.get("terminal") is True
                            and isinstance(command_id, str)
                            and path_params is not None
                            and command_id == path_params.get("command_id")
                            and expected_generation == self._generation
                            and client is self._client):
                            identity = (expected_generation, command_id)
                            if identity not in self._terminal_observations:
                                self._terminal_observations[identity] = None
                                if len(self._terminal_observations) > 128:
                                    del self._terminal_observations[next(iter(self._terminal_observations))]
                                self._invalidate_v2_query_cache()
                        if (
                            route_name in {"operator_control_catalog_v2", "operator_dashboard_v2"}
                            and revision == self._v2_query_revision
                            and expected_generation == self._generation
                            and client is self._client
                        ):
                            uninit = _uninitialized_pipette_channels(payload)
                            if uninit is not None:
                                self._last_v2_pipettes = (
                                    expected_generation,
                                    asyncio.get_running_loop().time(),
                                    uninit,
                                )
                        if (
                            cacheable
                            and cache_key is not None
                            and revision == self._v2_query_revision
                            and expected_generation == self._generation
                            and client is self._client
                        ):
                            stored_at = asyncio.get_running_loop().time()
                            if len(self._v2_query_cache) >= 32 and cache_key not in self._v2_query_cache:
                                expired = [
                                    k for k, (_, ts, _) in self._v2_query_cache.items()
                                    if stored_at - ts > 5.0
                                ]
                                for k in expired:
                                    self._v2_query_cache.pop(k, None)
                                if len(self._v2_query_cache) >= 32:
                                    self._v2_query_cache.pop(next(iter(self._v2_query_cache)), None)
                            self._v2_query_cache[cache_key] = (
                                expected_generation,
                                stored_at,
                                payload,
                            )
                        return payload
            except TimeoutError as exc:
                raise RobotTimeoutError(
                    "BioXP v2 query lane timed out before a robot response was received",
                    dispatched=False,
                ) from exc

    @asynccontextmanager
    async def active_query_lease(
        self,
        *,
        expected_generation: int,
        require_fresh: bool = True,
    ) -> AsyncIterator[RobotClientProtocol]:
        async with self._transition_lock:
            lease = self._acquire_lease_locked(expected_generation, require_fresh=require_fresh)
        try:
            yield lease.client
        finally:
            await self._release_lease(lease)

    async def request_active_safety_interrupt(
        self,
        route_name: str,
        *,
        expected_generation: int,
        json_data: dict[str, Any] | None = None,
        path_params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Dispatch an exact interrupt without waiting behind normal request owners."""
        action_id = path_params.get("action_id") if path_params else None
        safety_actions = {"oem.x.stop", "oem.abort_all", "oem.z.stop", "oem.z.abort", "oem.y.stop"}
        if route_name not in {"invoke_operator_action", "interrupt_operator_action_v1"} or action_id not in safety_actions:
            raise ValueError("BioXP safety-interrupt transport is reserved for exact axis stop and aggregate abort actions")
        return await self._request_with_retained_timeout(
            lane_lock=self._interrupt_lock,
            timeout_seconds=self.interrupt_timeout_seconds,
            timeout_label="BioXP interrupt lane",
            route_name=route_name,
            expected_generation=expected_generation,
            require_fresh=False,
            json_data=json_data,
            path_params=path_params,
        )

    async def _request_with_retained_timeout(
        self,
        *,
        lane_lock: asyncio.Lock,
        timeout_seconds: float,
        timeout_label: str,
        route_name: str,
        expected_generation: int,
        require_fresh: bool,
        json_data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        path_params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        async with self._transition_lock:
            lease = self._acquire_lease_locked(expected_generation, require_fresh=require_fresh)
        dispatched = asyncio.Event()

        async def owned_request() -> dict[str, Any]:
            try:
                async with lane_lock:
                    # Waiting for the lane retains the client, not permission
                    # to start work after disconnect/replacement. There is no
                    # await between this target-binding check and dispatch.
                    if (
                        lease.state != "OPEN"
                        or lease.generation != self._generation
                        or lease.client is not self._client
                        or self._generation_leases.get(lease.generation) is not lease
                    ):
                        raise ConnectionStateError(
                            "BioXP connection generation changed before dispatch; no robot request was started"
                        )
                    dispatched.set()
                    self._invalidate_v2_query_cache()
                    return await self._request_client(
                        lease.client,
                        route_name,
                        json_data=json_data,
                        params=params,
                        path_params=path_params,
                    )
            finally:
                if dispatched.is_set():
                    self._invalidate_v2_query_cache()
                await self._release_lease(lease)

        task = asyncio.create_task(owned_request(), name=f"bioxp-retained-{route_name}")
        self._remote_request_tasks.add(task)

        def consume_late_result(done: asyncio.Task[dict[str, Any]]) -> None:
            self._remote_request_tasks.discard(done)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(consume_late_result)
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=timeout_seconds)
        except TimeoutError as exc:
            was_dispatched = dispatched.is_set()
            if not was_dispatched:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            guidance = (
                "delivery and outcome are ambiguous; do not retry until current v2 dashboard and receipt status are queried"
                if was_dispatched
                else "timed out before dispatch; no robot request was started"
            )
            raise RobotTimeoutError(
                f"{timeout_label} timed out: {guidance}",
                dispatched=was_dispatched,
            ) from exc

    @staticmethod
    async def _request_client(
        client: RobotClientProtocol,
        route_name: str,
        *,
        json_data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        path_params: dict[str, str] | None = None,
        timeout_override: float | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        if json_data is not None:
            kwargs["json_data"] = json_data
        if params is not None:
            kwargs["params"] = params
        if path_params is not None:
            kwargs["path_params"] = path_params
        if timeout_override is not None:
            kwargs["timeout_override"] = timeout_override
        return await client.request(route_name, **kwargs)

    @asynccontextmanager
    async def active_request_lease(
        self,
        *,
        expected_generation: int,
        require_fresh: bool = True,
    ) -> AsyncIterator[RobotClientProtocol]:
        """Hold one active connection generation across a remote transaction."""
        async with self._transition_lock:
            lease = self._acquire_lease_locked(expected_generation, require_fresh=require_fresh)
        self._invalidate_v2_query_cache()
        try:
            yield lease.client
        finally:
            self._invalidate_v2_query_cache()
            await self._release_lease(lease)

    async def check_pipettes_initialized(self, *, expected_generation: int) -> list[int] | None:
        """Return uninitialized pipette channel IDs if observed, or None if unavailable.

        Uses a fresh (<= 5 s) v2 dashboard/catalog observation when present; otherwise
        performs a passive read of ``operator_dashboard_v2`` for the expected generation.
        """
        now = asyncio.get_running_loop().time()
        if self._last_v2_pipettes is not None:
            cached_gen, cached_at, cached_uninit = self._last_v2_pipettes
            if cached_gen == expected_generation and now - cached_at <= 5.0:
                return list(cached_uninit)
        for (cached_route, _), (cached_gen, cached_at, cached_payload) in self._v2_query_cache.items():
            if cached_route not in {"operator_dashboard_v2", "operator_control_catalog_v2"}:
                continue
            if cached_gen == expected_generation and now - cached_at <= 5.0:
                uninit = _uninitialized_pipette_channels(cached_payload)
                if uninit is not None:
                    return uninit
        try:
            payload = await self.request_active_v2_query(
                "operator_dashboard_v2",
                expected_generation=expected_generation,
                params={"schema_version": "bioxp.operator_dashboard.v2"},
            )
        except Exception:
            return None
        return _uninitialized_pipette_channels(payload)

    def _invalidate_v2_query_cache(self) -> None:
        # Invalidate at mutation entry and remote exit (including late failures),
        # so reads spanning either boundary cannot publish stale observations.
        self._v2_query_revision += 1
        self._v2_query_cache.clear()
        self._v2_query_locks.clear()
        self._last_v2_pipettes = None

    def _acquire_lease_locked(self, expected_generation: int, *, require_fresh: bool) -> _GenerationLease:
        if self._client is None or self._active_target is None:
            raise ConnectionStateError("BioXP saved profile is not actively connected")
        if self._generation != expected_generation:
            raise ConnectionStateError("Expected connection generation does not match the active generation")
        # Kept as a call-site compatibility argument, not admission. Stored
        # status age/reachability is evidence; the addressed robot owns refusal.
        lease = self._generation_leases.get(self._generation)
        if lease is None or lease.client is not self._client or lease.state != "OPEN":
            lease = _GenerationLease(self._generation, self._client)
            self._generation_leases[self._generation] = lease
        lease.lease_count += 1
        lease.zero_lease_event.clear()
        return lease

    async def _release_lease(self, lease: _GenerationLease) -> None:
        async with self._transition_lock:
            if lease.lease_count > 0:
                lease.lease_count -= 1
            if lease.lease_count == 0:
                lease.zero_lease_event.set()

    def _schedule_drain_locked(self, lease: _GenerationLease) -> None:
        task = asyncio.create_task(self._close_drained_lease(lease), name=f"bioxp-close-generation-{lease.generation}")
        self._drain_tasks.add(task)
        task.add_done_callback(self._drain_tasks.discard)

    async def _close_drained_lease(self, lease: _GenerationLease) -> None:
        try:
            await asyncio.wait_for(lease.zero_lease_event.wait(), timeout=self.drain_timeout_seconds)
        except TimeoutError:
            pass
        try:
            await lease.client.close()
        finally:
            async with self._transition_lock:
                lease.state = "CLOSED"
                if self._generation_leases.get(lease.generation) is lease:
                    self._generation_leases.pop(lease.generation, None)

    async def _wait_for_drains(self) -> None:
        tasks = tuple(self._drain_tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=False)

    def _apply_probe_payload(
        self, payload: dict[str, Any], *, request_started_at: datetime | None = None,
    ) -> None:
        found_maintenance, maintenance_state = _find_maintenance_state(payload)
        self._maintenance_state = maintenance_state if found_maintenance else None
        ownership = payload.get("ownership")
        self._ownership = copy.deepcopy(ownership) if isinstance(ownership, dict) else None
        raw_capabilities = payload.get("capabilities")
        self._capabilities = (
            tuple(sorted({str(value) for value in raw_capabilities}))
            if isinstance(raw_capabilities, (list, tuple, set))
            else ()
        )
        now = self.clock()
        self._last_reachable = True
        self._observed_at = now
        self._last_runtime_ready = _optional_bool(payload, "runtime_ready", "runtime_available")
        hardware_observed_at, freshness_error = _robot_evidence_time(
            payload,
            now=request_started_at or now,
            local_freshness_budget_seconds=self.freshness_budget_seconds,
        )
        # Use the request start as a conservative age anchor: response transit
        # and lock delays must not grant old evidence a new freshness window.
        # A stable robot snapshot identity also cannot be renewed by polling.
        snapshot_id = payload.get("snapshot_id")
        identity = (
            (payload.get("ownership_epoch"), snapshot_id, tuple(payload.get("requested_domains") or ()))
            if isinstance(snapshot_id, (str, int)) and not isinstance(snapshot_id, bool)
            else None
        )
        if (identity is not None and identity == self._hardware_snapshot_identity
                and self._hardware_observed_at is not None and hardware_observed_at is not None):
            hardware_observed_at = min(hardware_observed_at, self._hardware_observed_at)
        self._hardware_snapshot_identity = identity
        freshness = payload.get("freshness")
        self._hardware_fresh_for_seconds = (
            _positive_number(freshness.get("fresh_for_s")) if isinstance(freshness, dict) else None
        )
        if request_started_at is not None and now < request_started_at:
            freshness_error = "BioXP local clock reversed during evidence request"
        self._hardware_observed_at = hardware_observed_at
        self._hardware_observation_fresh = freshness_error is None
        self._hardware_evidence_error = freshness_error
        if freshness_error is not None:
            self._last_hardware_ready = None
            self._last_error = None
            return
        self._last_hardware_ready = _optional_bool(payload, "hardware_ready", "hardware_connected")
        self._hardware_evidence_error = None
        self._last_error = None

    def _record_probe_failure(self, exc: Exception) -> None:
        self._hardware_observation_fresh = False
        self._hardware_evidence_error = str(exc) or exc.__class__.__name__
        self._last_reachable = False
        self._last_runtime_ready = None
        self._last_hardware_ready = None
        self._capabilities = ()
        self._ownership = None
        self._last_error = str(exc) or exc.__class__.__name__
        self._observed_at = self.clock()

    async def _active_status_probe(self) -> None:
        async with self._transition_lock:
            client = self._client
            generation = self._generation
            if client is None or self._active_target is None:
                raise ConnectionStateError("BioXP saved profile is not actively connected")
            lease = self._acquire_lease_locked(generation, require_fresh=False)
        try:
            async with self._probe_lock:
                request_started_at = self.clock()
                payload = await client.probe_status_only()
        except Exception as exc:
            async with self._transition_lock:
                if client is self._client and generation == self._generation:
                    self._record_probe_failure(exc)
            return
        finally:
            await self._release_lease(lease)
        async with self._transition_lock:
            if client is self._client and generation == self._generation:
                self._apply_probe_payload(payload, request_started_at=request_started_at)

    async def invalidate_after_service_control(self) -> None:
        """Fence stale callers and clear cached observations after service restart/reboot.

        Deliberately avoids touching the underlying robot HTTP client so service
        recovery stays independent of an unresponsive native API.
        """
        async with self._transition_lock:
            self._stop_operator_updates_locked()
            self._generation += 1
            idle_generations = [
                gen for gen, lease in self._generation_leases.items() if lease.lease_count == 0
            ]
            for gen in idle_generations:
                self._generation_leases.pop(gen, None)
            self._clear_observation()

    async def disconnect(self) -> BioXpSnapshot:
        async with self._transition_lock:
            await self._deactivate_locked(increment=True)
        await self._wait_for_drains()
        return self.snapshot()

    async def close(self) -> None:
        async with self._transition_lock:
            await self._deactivate_locked(increment=False)
        await self._wait_for_drains()

    def _mark_current_draining_locked(self, *, increment: bool) -> None:
        self._stop_operator_updates_locked()
        client = self._client
        if client is not None:
            lease = self._generation_leases.get(self._generation)
            if lease is None or lease.client is not client:
                lease = _GenerationLease(self._generation, client)
                self._generation_leases[self._generation] = lease
            lease.state = "DRAINING"
            self._schedule_drain_locked(lease)
        self._client = None
        self._active_target = None
        if increment:
            self._generation += 1
        self._clear_observation()

    async def _deactivate_locked(self, *, increment: bool) -> None:
        self._stop_active_probe_locked()
        self._mark_current_draining_locked(increment=increment)

    def _start_active_probe_locked(self) -> None:
        if self.active_probe_interval_seconds is None or self._client is None:
            return
        self._active_probe_task = asyncio.create_task(
            self._active_probe_loop(),
            name="bioxp-active-connection-probe",
        )

    async def _initial_hardware_read(self) -> None:
        """One query-only hardware read per new connection, so the first status is not empty.

        Sent with automatic=true: the robot skips it while an operator action is running
        and never recovers or activates anything for it.
        """
        async with self._transition_lock:
            client, generation = self._client, self._generation
            if client is None or self._active_target is None:
                return
            lease = self._acquire_lease_locked(generation, require_fresh=False)
        try:
            await client.request("collect_hardware_snapshot", json_data={"automatic": True})
        except Exception:
            return
        finally:
            await self._release_lease(lease)
        try:
            await self._active_status_probe()
        except ConnectionStateError:
            return

    def _stop_active_probe_locked(self) -> None:
        task = self._active_probe_task
        self._active_probe_task = None
        if task is None or task is asyncio.current_task():
            return
        task.cancel()

    async def _active_probe_loop(self) -> None:
        assert self.active_probe_interval_seconds is not None
        try:
            await self._initial_hardware_read()
            while True:
                await asyncio.sleep(self.active_probe_interval_seconds)
                await self._active_status_probe()
        except asyncio.CancelledError:
            raise
        except (ConnectionStateError, TargetPolicyError):
            return

    def _clear_observation(self) -> None:
        self._invalidate_v2_query_cache()
        self._observed_at = None
        self._last_reachable = None
        self._last_runtime_ready = None
        self._last_hardware_ready = None
        self._hardware_observed_at = None
        self._hardware_fresh_for_seconds = None
        self._hardware_snapshot_identity = None
        self._hardware_observation_fresh = None
        self._hardware_evidence_error = None
        self._capabilities = ()
        self._maintenance_state = None
        self._ownership = None
        self._last_error = None

    def snapshot(self) -> BioXpSnapshot:
        profile_error: str | None = None
        try:
            profile = self.profile_store.load()
        except ProfileStoreError as exc:
            profile = None
            profile_error = str(exc)
        now = self.clock()
        fresh: bool | None = None
        stale = False
        if self._observed_at is not None:
            age = max(0.0, (now - self._observed_at).total_seconds())
            fresh = self.freshness_budget_seconds is None or age <= self.freshness_budget_seconds
            stale = not fresh
        expose_observation = fresh is True
        hardware_fresh = self._hardware_observation_fresh
        hardware_error = self._hardware_evidence_error
        if hardware_fresh is True and self._hardware_observed_at is not None:
            hardware_age = (now - self._hardware_observed_at).total_seconds()
            if (hardware_age < 0 or self._hardware_fresh_for_seconds is None
                    or hardware_age > self._hardware_fresh_for_seconds):
                hardware_fresh = False
                hardware_error = "BioXP hardware evidence expired or local clock reversed"
        return BioXpSnapshot(
            configured=profile is not None or self.profile_store.exists(),
            display_name=profile.display_name if profile else None,
            masked_target=mask_target_url(profile.api_url) if profile else None,
            active=self._active_target is not None,
            generation=self._generation,
            reachable=self._last_reachable if expose_observation else None,
            runtime_ready=self._last_runtime_ready if expose_observation else None,
            hardware_ready=(
                self._last_hardware_ready
                if expose_observation and hardware_fresh is True
                else None
            ),
            hardware_observed_at=self._hardware_observed_at,
            hardware_observation_fresh=hardware_fresh,
            hardware_observation_stale=hardware_fresh is False,
            hardware_evidence_error=hardware_error,
            capabilities=self._capabilities,
            observed_at=self._observed_at,
            freshness_budget_seconds=self.freshness_budget_seconds,
            observation_fresh=fresh,
            observation_stale=stale,
            last_observed_reachable=self._last_reachable,
            last_observed_runtime_ready=self._last_runtime_ready,
            last_observed_hardware_ready=self._last_hardware_ready,
            last_error=profile_error or self._last_error,
            maintenance_state=copy.deepcopy(self._maintenance_state),
            ownership=copy.deepcopy(self._ownership),
        )

    @property
    def active_client(self) -> RobotClientProtocol | None:
        return self._client

    @property
    def generation(self) -> int:
        return self._generation

    def load_profile(self) -> BioXpProfile | None:
        return self.profile_store.load()

def _uninitialized_pipette_channels(payload: Any) -> list[int] | None:
    """Extract channel IDs with software_initialized == False from v1/v2 dashboard payloads."""
    if not isinstance(payload, Mapping):
        return None
    pipettes = payload.get("pipettes")
    if not isinstance(pipettes, Mapping):
        telemetry = payload.get("telemetry")
        if isinstance(telemetry, Mapping):
            pipettes = telemetry.get("pipettes")
    if not isinstance(pipettes, Mapping):
        dashboard = payload.get("dashboard")
        if isinstance(dashboard, Mapping):
            pipettes = dashboard.get("pipettes")
            if not isinstance(pipettes, Mapping):
                telemetry = dashboard.get("telemetry")
                if isinstance(telemetry, Mapping):
                    pipettes = telemetry.get("pipettes")
    if not isinstance(pipettes, Mapping):
        return None
    channels = pipettes.get("channels")
    if not isinstance(channels, list):
        return None
    return sorted({
        int(ch["channel"])
        for ch in channels
        if isinstance(ch, Mapping)
        and type(ch.get("channel")) is int
        and ch.get("software_initialized") is False
    })


def _find_maintenance_state(payload: Mapping[str, Any]) -> tuple[bool, dict[str, Any] | None]:
    """Find the first maintenance_state in bounded robot response envelopes."""
    pending: list[tuple[Any, int]] = [(payload, 0)]
    visited = 0
    while pending and visited < 100:
        value, depth = pending.pop(0)
        visited += 1
        if isinstance(value, Mapping):
            if "maintenance_state" in value:
                state = value["maintenance_state"]
                return True, copy.deepcopy(dict(state)) if isinstance(state, Mapping) else None
            if depth < 8:
                pending.extend((child, depth + 1) for child in value.values())
        elif isinstance(value, (list, tuple)) and depth < 8:
            pending.extend((child, depth + 1) for child in value)
    return False, None


def _find_named_mapping(
    payload: Mapping[str, Any],
    key: str,
) -> tuple[bool, dict[str, Any] | None]:
    pending: list[tuple[Any, int]] = [(payload, 0)]
    visited = 0
    while pending and visited < 100:
        value, depth = pending.pop(0)
        visited += 1
        if isinstance(value, Mapping):
            if key in value:
                found = value[key]
                return True, copy.deepcopy(dict(found)) if isinstance(found, Mapping) else None
            if depth < 8:
                pending.extend((child, depth + 1) for child in value.values())
        elif isinstance(value, (list, tuple)) and depth < 8:
            pending.extend((child, depth + 1) for child in value)
    return False, None


def _optional_bool(payload: dict[str, Any], *keys: str) -> bool | None:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, bool):
            return value
    return None


def _robot_evidence_time(
    payload: dict[str, Any],
    *,
    now: datetime,
    local_freshness_budget_seconds: float | None,
) -> tuple[datetime | None, str | None]:
    """Preserve robot-owned hardware cache age separately from runtime liveness."""

    freshness = payload.get("freshness")
    freshness = freshness if isinstance(freshness, dict) else {}
    age_s = _non_negative_number(freshness.get("age_s"))
    fresh_for_s = _positive_number(freshness.get("fresh_for_s"))
    available = payload.get("available") is True
    cache_state = payload.get("cache_state")
    freshness_state = freshness.get("state")
    upstream_fresh = (
        available
        and cache_state == "fresh"
        and freshness_state == "fresh"
        and age_s is not None
        and fresh_for_s is not None
        and age_s <= fresh_for_s
    )
    if upstream_fresh:
        assert age_s is not None
        return now - timedelta(seconds=age_s), None

    observed_at = now - timedelta(seconds=age_s) if age_s is not None else None
    detail = (
        "BioXP status evidence is stale or unavailable "
        f"(available={available}, cache_state={cache_state!r}, freshness_state={freshness_state!r})"
    )
    return observed_at, detail


def _non_negative_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    numeric = float(value)
    return numeric if isfinite(numeric) and numeric >= 0 else None


def _positive_number(value: object) -> float | None:
    numeric = _non_negative_number(value)
    return numeric if numeric is not None and numeric > 0 else None
