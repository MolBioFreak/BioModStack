"""Read-only Vast.ai instance inventory adapter."""
from __future__ import annotations

import asyncio
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

from .contracts import DiscoveredExecutionTarget, ExecutionTargetInventoryResponse

DEFAULT_API_BASE = "https://console.vast.ai/api/v1"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
TRANSIENT_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})
TRANSIENT_FETCH_ATTEMPTS = 2


class VastInventoryError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        raise urllib.error.HTTPError(req.full_url, code, "Vast redirect refused", headers, fp)


def _number(value: Any, *, integer: bool = False) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric):
        return None
    return int(numeric) if integer else numeric


def _verified(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"verified", "true", "1", "yes"}:
            return True
        if normalized in {"unverified", "deverified", "false", "0", "no", ""}:
            return False
        return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return bool(value)
    return None


def _datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _instances(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise VastInventoryError("Vast inventory success is not confirmed")
    value = payload.get("instances")
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise VastInventoryError("Vast returned an invalid instance inventory")
    if payload.get("next_token") not in (None, "") or payload.get("has_more", False) is not False:
        raise VastInventoryError("Vast inventory is incomplete; pagination is not supported")
    for key in ("total_instances", "instances_found"):
        if key in payload and (type(payload[key]) is not int or payload[key] != len(value)):
            raise VastInventoryError("Vast inventory count does not confirm completeness")
    return value


def _valid_port(value: Any) -> int | None:
    port = _number(value, integer=True)
    if port is None:
        return None
    normalized = int(port)
    return normalized if 1 <= normalized <= 65535 else None


def _ssh_endpoint(item: dict[str, Any]) -> tuple[str | None, int | None]:
    public_host = str(item.get("public_ipaddr") or "").strip() or None
    ports = item.get("ports")
    has_ports_map = isinstance(ports, dict)
    mappings = ports.get("22/tcp") if has_ports_map else None
    if public_host and isinstance(mappings, list):
        for mapping in mappings:
            if not isinstance(mapping, dict):
                continue
            mapped_port = _valid_port(mapping.get("HostPort"))
            if mapped_port is not None:
                return public_host, mapped_port

    if not has_ports_map:
        direct_port = _valid_port(item.get("direct_port_start"))
        if public_host and direct_port is not None:
            return public_host, direct_port

    proxy_host = str(item.get("ssh_host") or "").strip() or None
    proxy_port = _valid_port(item.get("ssh_port"))
    if proxy_host and proxy_port is not None:
        return proxy_host, proxy_port

    return proxy_host or public_host, None


def _normalize(item: dict[str, Any]) -> DiscoveredExecutionTarget:
    raw_id = item.get("id") or item.get("instance_id") or item.get("contract_id")
    if type(raw_id) not in (str, int) or not str(raw_id).strip():
        raise VastInventoryError("Vast instance is missing a valid provider identity")
    provider_state = str(
        item.get("actual_status") or item.get("status") or item.get("state") or "unknown"
    ).strip().lower()
    raw_gpu_ram = _number(item.get("gpu_ram") or item.get("gpu_ram_mb"), integer=True)
    gpu_ram = int(raw_gpu_ram) if raw_gpu_ram is not None else None
    if gpu_ram is not None and gpu_ram < 1024:
        gpu_ram *= 1024
    host, port = _ssh_endpoint(item)
    # At most the preferred direct mapping and the provider's SSH proxy.
    # Never guess ports or retain arbitrary provider payloads.
    endpoints = []
    for candidate_host, candidate_port in (
        (host, port),
        (str(item.get("ssh_host") or "").strip(), _valid_port(item.get("ssh_port"))),
    ):
        endpoint = {"host": candidate_host, "port": candidate_port}
        if candidate_host and candidate_port and endpoint not in endpoints:
            endpoints.append(endpoint)
    raw_gpu_count = _number(item.get("num_gpus") or item.get("gpu_count"), integer=True)
    gpu_count = int(raw_gpu_count) if raw_gpu_count is not None else 0
    return DiscoveredExecutionTarget(
        provider="vast",
        provider_instance_id=str(raw_id),
        ssh_endpoints=endpoints,
        name=(str(item.get("label") or item.get("name") or "").strip() or None),
        provider_state=provider_state,
        host=host,
        port=port,
        username=(str(item.get("ssh_user") or item.get("username") or "root").strip() or "root"),
        gpu_name=(str(item.get("gpu_name") or item.get("gpu_model") or "").strip() or None),
        gpu_count=gpu_count,
        gpu_vram_mb=gpu_ram,
        hourly_rate_usd=_number(item.get("dph_total") or item.get("dph_base") or item.get("hourly_rate")),
        started_at=_datetime(item.get("start_date") or item.get("started_at") or item.get("start_time")),
        verified=_verified(item.get("verification")),
        # The provider payload is not part of the public or persisted target
        # contract. Keep only normalized, explicitly typed fields above.
        raw={},
    )


def _fetch_owned_instances() -> ExecutionTargetInventoryResponse:
    api_key = os.getenv("VAST_API_KEY", "").strip()
    if not api_key:
        return ExecutionTargetInventoryResponse(
            provider="vast",
            available=False,
            credential_configured=False,
            message="Vast credential is not configured in the API runtime",
            instances=[],
        )
    base = os.getenv("BMS_VAST_API_BASE_URL", DEFAULT_API_BASE).rstrip("/")
    parsed_base = urllib.parse.urlsplit(base)
    if (
        parsed_base.scheme != "https"
        or parsed_base.hostname != "console.vast.ai"
        or parsed_base.port not in (None, 443)
        or parsed_base.username is not None
        or parsed_base.password is not None
        or parsed_base.query
        or parsed_base.fragment
    ):
        raise VastInventoryError("Vast API base URL is not the approved HTTPS origin")
    request = urllib.request.Request(
        f"{base}/instances/?owner=me",
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "BioModStack-remote-execution/1",
        },
        method="GET",
    )
    opener = urllib.request.build_opener(_NoRedirect())
    body = b""
    last_exc: Exception | None = None
    for attempt in range(TRANSIENT_FETCH_ATTEMPTS):
        try:
            with opener.open(request, timeout=15) as response:
                content_type = response.headers.get_content_type()
                if content_type != "application/json":
                    raise VastInventoryError("Vast instance inventory returned an invalid content type")
                body = response.read(MAX_RESPONSE_BYTES + 1)
            last_exc = None
            break
        except urllib.error.HTTPError as exc:
            last_exc = exc
            # Never retry auth/client/redirect errors; retry only transient 429/5xx once.
            if exc.code not in TRANSIENT_HTTP_STATUSES or attempt + 1 >= TRANSIENT_FETCH_ATTEMPTS:
                raise VastInventoryError("Vast instance inventory is unavailable") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt + 1 >= TRANSIENT_FETCH_ATTEMPTS:
                raise VastInventoryError("Vast instance inventory is unavailable") from exc
        time.sleep(0.25)
    if last_exc is not None:
        raise VastInventoryError("Vast instance inventory is unavailable") from last_exc
    if len(body) > MAX_RESPONSE_BYTES:
        raise VastInventoryError("Vast instance inventory exceeded the response limit")
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VastInventoryError("Vast returned invalid JSON") from exc
    try:
        normalized = [_normalize(item) for item in _instances(payload)]
    except (ValueError, TypeError, OverflowError) as exc:
        raise VastInventoryError("Vast inventory contains malformed entries") from exc
    identities = [item.provider_instance_id for item in normalized]
    if len(identities) != len(set(identities)):
        raise VastInventoryError("Vast inventory contains duplicate identities")
    return ExecutionTargetInventoryResponse(
        provider="vast",
        available=True,
        credential_configured=True,
        message="Owned Vast instances refreshed",
        instances=normalized,
    )


async def list_owned_instances() -> ExecutionTargetInventoryResponse:
    return await asyncio.to_thread(_fetch_owned_instances)


async def get_owned_instance(provider_instance_id: str) -> DiscoveredExecutionTarget:
    inventory = await list_owned_instances()
    if not inventory.available:
        raise VastInventoryError(inventory.message)
    for instance in inventory.instances:
        if instance.provider_instance_id == str(provider_instance_id):
            return instance
    raise VastInventoryError("The selected Vast instance is absent from the owned-instance inventory")
