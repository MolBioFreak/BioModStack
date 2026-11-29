"""Typed HTTP client for the standalone BioModStack Stats Toolkit service."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any

import httpx

DEFAULT_STATS_TOOLKIT_URL = "http://127.0.0.1:18181"
DEFAULT_STATS_TOOLKIT_TIMEOUT_SECONDS = 15.0
DEFAULT_STATS_TOOLKIT_READ_TIMEOUT_SECONDS = 2.0
DEFAULT_BMS_WORKSPACE_NAME = "BioModStack analyses"
DEFAULT_BMS_WORKSPACE_DESCRIPTION = "BioModStack centralized statistical analyses"
STATS_TOOLKIT_UNAVAILABLE_REASON = "stats_toolkit_unavailable"
BMS_STATS_PARQUET_ROOT_MAP_ENV = "BMS_STATS_PARQUET_ROOT_MAP"

_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SHA256_CHUNK_BYTES = 1024 * 1024
_NON_TERMINAL_RUN_STATUSES = frozenset({"accepted", "validating", "prepared", "queued", "running"})
_WORKSPACE_CACHE_LOCK = threading.Lock()
_WORKSPACE_ID_CACHE: dict[tuple[str, str], str] = {}


class StatsToolkitError(RuntimeError):
    """Base error for Stats Toolkit service interactions."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class StatsToolkitUnavailableError(StatsToolkitError):
    """Raised when the Stats Toolkit service is unreachable, times out, or returns 5xx."""


class StatsToolkitValidationError(StatsToolkitError):
    """Raised when the Stats Toolkit rejects inputs with HTTP 422."""


class StatsToolkitNotFoundError(StatsToolkitError):
    """Raised when a requested tool or run does not exist (HTTP 404)."""


def clear_workspace_cache() -> None:
    """Clear the process-local workspace ID cache (primarily for tests)."""
    with _WORKSPACE_CACHE_LOCK:
        _WORKSPACE_ID_CACHE.clear()


def translate_local_parquet_path(local_path: str | Path) -> str | None:
    """Translate a host Parquet path to a container path using BMS_STATS_PARQUET_ROOT_MAP.

    BMS_STATS_PARQUET_ROOT_MAP accepts semicolon-separated host_prefix=container_prefix
    entries. Resolved realpath containment is enforced to reject symlink escapes and
    path traversal outside host_prefix.
    """
    raw_map = (os.environ.get(BMS_STATS_PARQUET_ROOT_MAP_ENV) or "").strip()
    if not raw_map:
        return None
    raw_local = str(local_path)
    if not raw_local or chr(0) in raw_local:
        return None
    candidate = Path(raw_local)
    if not candidate.is_absolute():
        return None
    resolved_target = Path(os.path.realpath(candidate))

    mappings: list[tuple[Path, str]] = []
    for entry in raw_map.split(";"):
        item = entry.strip()
        if not item or "=" not in item:
            continue
        host_raw, container_raw = item.split("=", 1)
        host_prefix = host_raw.strip()
        container_prefix = container_raw.strip()
        if not host_prefix or not container_prefix or chr(0) in host_prefix or chr(0) in container_prefix:
            continue
        if not Path(host_prefix).is_absolute() or not PurePosixPath(container_prefix).is_absolute():
            continue
        host_root_real = Path(os.path.realpath(host_prefix))
        mappings.append((host_root_real, container_prefix))

    mappings.sort(key=lambda pair: (len(pair[0].parts), len(str(pair[0]))), reverse=True)
    for host_root_real, container_prefix in mappings:
        if resolved_target != host_root_real and resolved_target.is_relative_to(host_root_real):
            rel = resolved_target.relative_to(host_root_real)
            mapped = PurePosixPath(container_prefix) / PurePosixPath(*rel.parts)
            return str(mapped)
    return None


def _stream_sha256(local_path: Path) -> str:
    try:
        with local_path.open("rb") as handle:
            meta = os.fstat(handle.fileno())
            if not stat.S_ISREG(meta.st_mode):
                raise StatsToolkitValidationError(f"Local Parquet path is not a regular file: {local_path}")
            hasher = hashlib.sha256()
            while True:
                chunk = handle.read(_SHA256_CHUNK_BYTES)
                if not chunk:
                    break
                hasher.update(chunk)
            return hasher.hexdigest()
    except StatsToolkitValidationError:
        raise
    except OSError as exc:
        raise StatsToolkitValidationError(f"Local Parquet file is not readable: {local_path}") from exc


def _resolve_base_url(base_url: str | None = None) -> str:
    raw = (base_url or os.environ.get("BMS_STATS_TOOLKIT_URL") or DEFAULT_STATS_TOOLKIT_URL).strip()
    return raw.rstrip("/")


def _resolve_timeout(timeout: float | None = None, *, default: float = DEFAULT_STATS_TOOLKIT_TIMEOUT_SECONDS) -> float:
    if timeout is not None:
        return float(timeout)
    env_val = os.environ.get("BMS_STATS_TOOLKIT_TIMEOUT_SECONDS")
    if env_val:
        try:
            parsed = float(env_val)
            if parsed > 0:
                return parsed
        except ValueError:
            pass
    return default


def _extract_method_version(envelope: dict[str, Any], result: dict[str, Any]) -> str | None:
    mv = result.get("method_version")
    if isinstance(mv, str) and mv.strip():
        return mv.strip()
    provenance = envelope.get("provenance")
    if isinstance(provenance, dict):
        pmv = provenance.get("method_version")
        if isinstance(pmv, str) and pmv.strip():
            return pmv.strip()
    return None


class StatsToolkitClient:
    """Synchronous httpx client for calling the standalone Stats Toolkit API."""

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = _resolve_base_url(base_url)
        self.timeout = _resolve_timeout(timeout)
        self._transport = transport

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        from biomodstack_runtime_profile import install_feature_enabled

        if not install_feature_enabled("stats"):
            raise StatsToolkitUnavailableError("Stats Toolkit module is disabled for this installation")
        if self.base_url.lower() in {"", "off", "disabled", "none"}:
            raise StatsToolkitUnavailableError("Stats Toolkit client disabled by configuration")
        effective_timeout = self.timeout if timeout is None else float(timeout)
        url = f"{self.base_url}{path}"
        try:
            with httpx.Client(timeout=effective_timeout, transport=self._transport) as client:
                response = client.request(
                    method,
                    url,
                    json=json_body,
                    params=params,
                    headers=headers,
                )
        except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError) as exc:
            raise StatsToolkitUnavailableError(
                f"Stats Toolkit unavailable at {self.base_url}: {exc}"
            ) from exc
        except httpx.HTTPError as exc:
            raise StatsToolkitUnavailableError(
                f"Stats Toolkit HTTP transport error at {self.base_url}: {exc}"
            ) from exc
        except Exception as exc:
            if type(exc).__name__ == "SocketBlockedError":
                raise StatsToolkitUnavailableError(
                    f"Stats Toolkit unreachable (network sockets blocked): {exc}"
                ) from exc
            raise

        if response.status_code == 404:
            raise StatsToolkitNotFoundError(
                self._extract_detail(response, f"Not found: {path}"),
                status_code=404,
            )
        if response.status_code == 422:
            raise StatsToolkitValidationError(
                self._extract_detail(response, f"Validation failed for {path}"),
                status_code=422,
            )
        if response.status_code >= 500:
            raise StatsToolkitUnavailableError(
                f"Stats Toolkit returned HTTP {response.status_code}: {self._extract_detail(response, 'server error')}",
                status_code=response.status_code,
            )
        if response.status_code >= 400:
            raise StatsToolkitError(
                f"Stats Toolkit returned HTTP {response.status_code}: {self._extract_detail(response, 'request error')}",
                status_code=response.status_code,
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise StatsToolkitUnavailableError("Stats Toolkit returned non-JSON response") from exc
        if not isinstance(data, dict):
            raise StatsToolkitUnavailableError("Stats Toolkit returned unexpected JSON payload")
        return data

    @staticmethod
    def _extract_detail(response: httpx.Response, fallback: str) -> str:
        try:
            payload = response.json()
            if isinstance(payload, dict):
                detail = payload.get("detail") or payload.get("error")
                if isinstance(detail, dict):
                    return str(detail.get("message") or detail)
                if detail is not None:
                    return str(detail)
        except ValueError:
            pass
        return response.text.strip() or fallback

    def health_ready(self) -> dict[str, Any]:
        return self._request("GET", "/health/ready", timeout=DEFAULT_STATS_TOOLKIT_READ_TIMEOUT_SECONDS)

    def list_capabilities(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/capabilities", timeout=DEFAULT_STATS_TOOLKIT_READ_TIMEOUT_SECONDS)

    def list_tools(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/tools", timeout=DEFAULT_STATS_TOOLKIT_READ_TIMEOUT_SECONDS)

    def list_workspaces(self, *, offset: int = 0, limit: int = 100) -> list[dict[str, Any]]:
        data = self._request(
            "GET",
            "/api/v1/workspaces",
            params={"offset": int(offset), "limit": int(limit)},
            timeout=DEFAULT_STATS_TOOLKIT_READ_TIMEOUT_SECONDS,
        )
        workspaces = data.get("workspaces")
        if not isinstance(workspaces, list):
            raise StatsToolkitUnavailableError("Stats Toolkit workspaces response missing list")
        return [item for item in workspaces if isinstance(item, dict)]

    def create_workspace(self, name: str, description: str = "") -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/workspaces",
            json_body={"name": name, "description": description},
        )

    def resolve_workspace_id(self, *, name: str = DEFAULT_BMS_WORKSPACE_NAME) -> str:
        """Resolve the shared BMS Toolkit workspace ID once per process (D1)."""
        override = (os.environ.get("BMS_STATS_TOOLKIT_WORKSPACE_ID") or "").strip()
        if override:
            return override

        cache_key = (self.base_url, name)
        with _WORKSPACE_CACHE_LOCK:
            cached = _WORKSPACE_ID_CACHE.get(cache_key)
            if cached:
                return cached

            # Paginate workspaces to locate an active match by exact name.
            matched_id: str | None = None
            archived_fallback: str | None = None
            offset = 0
            page_size = 100
            for _ in range(50):
                page = self.list_workspaces(offset=offset, limit=page_size)
                for ws in page:
                    if ws.get("name") != name:
                        continue
                    ws_id = str(ws.get("workspace_id") or ws.get("id") or "").strip()
                    if not ws_id:
                        continue
                    status = str(ws.get("status") or "active").strip().lower()
                    if status != "archived":
                        matched_id = ws_id
                        break
                    if archived_fallback is None:
                        archived_fallback = ws_id
                if matched_id is not None or len(page) < page_size:
                    break
                offset += page_size

            if matched_id is None:
                created = self.create_workspace(name, DEFAULT_BMS_WORKSPACE_DESCRIPTION)
                ws_id = str(created.get("workspace_id") or created.get("id") or "").strip()
                if not ws_id:
                    raise StatsToolkitUnavailableError("Stats Toolkit create_workspace response missing workspace_id")
                matched_id = ws_id

            _WORKSPACE_ID_CACHE[cache_key] = matched_id
            return matched_id

    def execute_tool(self, tool_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        envelope = self._request("POST", f"/api/v1/tools/{tool_id}/execute", json_body=payload)
        result = envelope.get("result")
        if not isinstance(result, dict):
            raise StatsToolkitUnavailableError(f"Stats Toolkit response for {tool_id} missing result object")
        return result

    def create_run(
        self,
        workspace_id: str,
        tool_id: str,
        inputs: dict[str, Any],
        *,
        schema_version: str = "1.0",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        body = {
            "schema_version": schema_version,
            "workspace_id": workspace_id,
            "tool_id": tool_id,
            "inputs": inputs,
        }
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self._request("POST", "/api/v1/runs", json_body=body, headers=headers)

    def get_run(self, run_id: str) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/api/v1/runs/{run_id}",
            timeout=DEFAULT_STATS_TOOLKIT_READ_TIMEOUT_SECONDS,
        )

    def _finalize_run(
        self,
        envelope: dict[str, Any],
        *,
        tool_id: str,
        resolved_ws: str,
        poll_timeout: float | None = None,
        poll_interval: float = 0.05,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        run_id = str(envelope.get("run_id") or "").strip()
        if not run_id:
            raise StatsToolkitUnavailableError(f"Stats Toolkit run for {tool_id} missing run_id")

        status = str(envelope.get("status") or "").strip().lower()
        if status in _NON_TERMINAL_RUN_STATUSES:
            budget = float(self.timeout if poll_timeout is None else poll_timeout)
            deadline = time.monotonic() + max(0.05, budget)
            delay = max(0.01, float(poll_interval))
            polls = 0
            while status in _NON_TERMINAL_RUN_STATUSES and time.monotonic() < deadline and polls < 60:
                time.sleep(min(delay, max(0.01, deadline - time.monotonic())))
                envelope = self.get_run(run_id)
                status = str(envelope.get("status") or "").strip().lower()
                delay = min(delay * 1.5, 0.5)
                polls += 1
            if status in _NON_TERMINAL_RUN_STATUSES:
                raise StatsToolkitUnavailableError(
                    f"Stats Toolkit run {run_id} did not reach terminal state (status={status})"
                )

        if status == "rejected":
            err = envelope.get("error")
            detail = err.get("message") if isinstance(err, dict) else str(err or "rejected")
            raise StatsToolkitValidationError(f"Stats Toolkit rejected run {run_id}: {detail}")
        if status != "completed":
            err = envelope.get("error")
            detail = err.get("message") if isinstance(err, dict) else str(err or status)
            if status == "recovery_required":
                raise StatsToolkitUnavailableError(f"Stats Toolkit run {run_id} requires recovery: {detail}")
            raise StatsToolkitError(f"Stats Toolkit run {run_id} ended with status={status}: {detail}")

        result = envelope.get("result")
        if not isinstance(result, dict):
            raise StatsToolkitUnavailableError(f"Stats Toolkit run {run_id} missing result object")

        tool_obj = envelope.get("tool") if isinstance(envelope.get("tool"), dict) else {}
        run_ref: dict[str, Any] = {
            "run_id": run_id,
            "workspace_id": str(envelope.get("workspace_id") or resolved_ws),
            "tool_id": str(envelope.get("tool_id") or tool_obj.get("id") or tool_id),
            "tool_version": str(envelope.get("tool_version") or tool_obj.get("version") or "1.0.0"),
            "method_version": _extract_method_version(envelope, result),
        }
        return run_ref, result

    def run_tool(
        self,
        workspace_id: str | None,
        tool_id: str,
        inputs: dict[str, Any],
        idempotency_key: str | None = None,
        *,
        poll_timeout: float | None = None,
        poll_interval: float = 0.05,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Create a durable Toolkit run, verify completion, and return (run_ref, outputs)."""
        resolved_ws = str(workspace_id).strip() if workspace_id else self.resolve_workspace_id()
        envelope = self.create_run(
            resolved_ws,
            tool_id,
            inputs,
            idempotency_key=idempotency_key,
        )
        return self._finalize_run(
            envelope,
            tool_id=tool_id,
            resolved_ws=resolved_ws,
            poll_timeout=poll_timeout,
            poll_interval=poll_interval,
        )

    def register_local_parquet(
        self,
        *,
        local_path: str | Path,
        name: str,
        workspace_id: str | None = None,
        expected_sha256: str | None = None,
    ) -> dict[str, Any]:
        """Register a host-side Parquet file zero-copy via POST /api/v1/datasets/import."""
        mapped_path = translate_local_parquet_path(local_path)
        if mapped_path is None:
            raise StatsToolkitValidationError(
                f"Local Parquet path is not within configured {BMS_STATS_PARQUET_ROOT_MAP_ENV} roots: {local_path}"
            )
        if expected_sha256 is None:
            digest = _stream_sha256(Path(os.path.realpath(local_path)))
        else:
            digest = str(expected_sha256).strip().lower()
            if not _SHA256_HEX_RE.fullmatch(digest):
                raise StatsToolkitValidationError("expected_sha256 must be a 64-character hex string")
        resolved_ws = str(workspace_id).strip() if workspace_id else self.resolve_workspace_id()
        return self._request(
            "POST",
            "/api/v1/datasets/import",
            json_body={
                "workspace_id": resolved_ws,
                "name": str(name),
                "local_path": mapped_path,
                "expected_sha256": digest,
            },
        )

    def run_tool_on_dataset(
        self,
        tool_id: str,
        *,
        dataset_version_id: str,
        variables: dict[str, list[str]],
        parameters: dict[str, Any] | None = None,
        workspace_id: str | None = None,
        idempotency_key: str | None = None,
        poll_timeout: float | None = None,
        poll_interval: float = 0.05,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Submit a canonical DatasetCreateRunRequest to POST /api/v1/runs and return (run_ref, outputs)."""
        resolved_dsv = str(dataset_version_id or "").strip()
        if not resolved_dsv:
            raise StatsToolkitValidationError("dataset_version_id must be a non-empty string")
        if not isinstance(variables, dict) or not variables:
            raise StatsToolkitValidationError("variables must be a non-empty mapping of role to column IDs")
        normalized_vars: dict[str, list[str]] = {}
        for role, col_ids in variables.items():
            if not isinstance(role, str) or not role.strip():
                raise StatsToolkitValidationError("variable role names must be non-empty strings")
            if not isinstance(col_ids, list) or not col_ids:
                raise StatsToolkitValidationError(f"variable role '{role}' must map to a non-empty list of column IDs")
            cleaned = [str(cid).strip() for cid in col_ids]
            if any(not cid for cid in cleaned):
                raise StatsToolkitValidationError(f"variable role '{role}' contains an empty column ID")
            normalized_vars[role] = cleaned
        resolved_ws = str(workspace_id).strip() if workspace_id else self.resolve_workspace_id()
        body = {
            "schema_version": "1.0",
            "workspace_id": resolved_ws,
            "tool_id": tool_id,
            "dataset_version_id": resolved_dsv,
            "variables": normalized_vars,
            "parameters": dict(parameters) if parameters is not None else {},
        }
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        envelope = self._request("POST", "/api/v1/runs", json_body=body, headers=headers)
        return self._finalize_run(
            envelope,
            tool_id=tool_id,
            resolved_ws=resolved_ws,
            poll_timeout=poll_timeout,
            poll_interval=poll_interval,
        )

    def run_tool_on_local_parquet(
        self,
        tool_id: str,
        *,
        local_path: str | Path,
        dataset_name: str,
        column_bindings: dict[str, list[str]],
        parameters: dict[str, Any] | None = None,
        inline_fallback_payload: dict[str, Any] | None = None,
        workspace_id: str | None = None,
        expected_sha256: str | None = None,
        idempotency_key: str | None = None,
        poll_timeout: float | None = None,
        poll_interval: float = 0.05,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Run a Toolkit tool against a zero-copy local Parquet file with automatic inline fallback."""
        mapped_path = translate_local_parquet_path(local_path)
        if mapped_path is None:
            if inline_fallback_payload is not None:
                return self.run_tool(
                    workspace_id,
                    tool_id,
                    inline_fallback_payload,
                    idempotency_key=idempotency_key,
                    poll_timeout=poll_timeout,
                    poll_interval=poll_interval,
                )
            raise StatsToolkitValidationError(
                f"Local Parquet path is not within configured {BMS_STATS_PARQUET_ROOT_MAP_ENV} roots: {local_path}"
            )

        resolved_ws = str(workspace_id).strip() if workspace_id else self.resolve_workspace_id()
        try:
            dataset = self.register_local_parquet(
                local_path=local_path,
                name=dataset_name,
                workspace_id=resolved_ws,
                expected_sha256=expected_sha256,
            )
        except StatsToolkitValidationError:
            if inline_fallback_payload is not None:
                return self.run_tool(
                    resolved_ws,
                    tool_id,
                    inline_fallback_payload,
                    idempotency_key=idempotency_key,
                    poll_timeout=poll_timeout,
                    poll_interval=poll_interval,
                )
            raise
        except StatsToolkitError as exc:
            if exc.status_code == 403 and inline_fallback_payload is not None:
                return self.run_tool(
                    resolved_ws,
                    tool_id,
                    inline_fallback_payload,
                    idempotency_key=idempotency_key,
                    poll_timeout=poll_timeout,
                    poll_interval=poll_interval,
                )
            raise

        dataset_version_id = str(dataset.get("dataset_version_id") or "").strip()
        if not dataset_version_id:
            raise StatsToolkitUnavailableError(
                "Stats Toolkit dataset import response missing dataset_version_id"
            )
        columns = dataset.get("columns")
        if not isinstance(columns, list):
            raise StatsToolkitUnavailableError(
                "Stats Toolkit dataset import response missing columns list"
            )

        name_to_id: dict[str, str] = {}
        for col in columns:
            if not isinstance(col, dict):
                continue
            col_id = str(col.get("column_id") or "").strip()
            if not col_id:
                continue
            display = col.get("display_name")
            source = col.get("source_name")
            if isinstance(display, str) and display and display not in name_to_id:
                name_to_id[display] = col_id
            if isinstance(source, str) and source and source not in name_to_id:
                name_to_id[source] = col_id

        resolved_variables: dict[str, list[str]] = {}
        for role, col_names in column_bindings.items():
            if not isinstance(col_names, list) or not col_names:
                raise StatsToolkitValidationError(
                    f"column_bindings role '{role}' must be a non-empty list of column names"
                )
            bound_ids: list[str] = []
            for col_name in col_names:
                col_id = name_to_id.get(col_name)
                if not col_id:
                    raise StatsToolkitValidationError(
                        f"Column '{col_name}' for role '{role}' not found in registered dataset {dataset_version_id}"
                    )
                bound_ids.append(col_id)
            resolved_variables[role] = bound_ids

        return self.run_tool_on_dataset(
            tool_id,
            dataset_version_id=dataset_version_id,
            variables=resolved_variables,
            parameters=parameters,
            workspace_id=resolved_ws,
            idempotency_key=idempotency_key,
            poll_timeout=poll_timeout,
            poll_interval=poll_interval,
        )

    def read_run_outputs(self, run_id: str) -> dict[str, Any]:
        """Read persisted outputs for a completed Toolkit run via GET /api/v1/runs/{run_id}."""
        envelope = self.get_run(run_id)
        status = str(envelope.get("status") or "").strip().lower()
        if status != "completed":
            raise StatsToolkitUnavailableError(
                f"Stats Toolkit run {run_id} is not completed (status={status})"
            )
        result = envelope.get("result")
        if not isinstance(result, dict):
            raise StatsToolkitUnavailableError(f"Stats Toolkit run {run_id} missing result object")
        return result


def get_stats_toolkit_client(
    base_url: str | None = None,
    timeout: float | None = None,
) -> StatsToolkitClient:
    return StatsToolkitClient(base_url=base_url, timeout=timeout)


def resolve_stats_toolkit_workspace_id(
    client: StatsToolkitClient | None = None,
    *,
    name: str = DEFAULT_BMS_WORKSPACE_NAME,
) -> str:
    active_client = client if client is not None else get_stats_toolkit_client()
    return active_client.resolve_workspace_id(name=name)


__all__ = [
    "BMS_STATS_PARQUET_ROOT_MAP_ENV",
    "DEFAULT_BMS_WORKSPACE_DESCRIPTION",
    "DEFAULT_BMS_WORKSPACE_NAME",
    "DEFAULT_STATS_TOOLKIT_TIMEOUT_SECONDS",
    "DEFAULT_STATS_TOOLKIT_URL",
    "STATS_TOOLKIT_UNAVAILABLE_REASON",
    "StatsToolkitClient",
    "StatsToolkitError",
    "StatsToolkitNotFoundError",
    "StatsToolkitUnavailableError",
    "StatsToolkitValidationError",
    "clear_workspace_cache",
    "get_stats_toolkit_client",
    "resolve_stats_toolkit_workspace_id",
    "translate_local_parquet_path",
]
