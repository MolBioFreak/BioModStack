"""Google Colab remote runtime client and controller-private proxy token store."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any, Iterator
import urllib.parse
import uuid

import httpx

from .contracts import (
    ColabAccountUsage,
    DiscoveredExecutionTarget,
    ExecutionTargetInventoryResponse,
    SSHEndpoint,
)

logger = logging.getLogger(__name__)

DEFAULT_COLAB_DOMAIN = "https://colab.research.google.com"
OAUTH2_TOKEN_URL = "https://oauth2.googleapis.com/token"
COLAB_NOTEBOOK_URL = "https://colab.research.google.com/#create=true"
COLAB_CLIENT_AGENT = "colab-cli"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_OAUTH_RESPONSE_BYTES = 256 * 1024
DEFAULT_TOKEN_TTL_SECONDS = 3600
_ASSIGN_RETRIES = 3
_ASSIGN_RETRY_BACKOFF_SECONDS = 5.0
_ASSIGNMENTS_RETRIES = 2
_ASSIGNMENTS_RETRY_BACKOFF_SECONDS = 0.5
_STOP_RETRIES = 2
_STOP_RETRY_BACKOFF_SECONDS = 0.5
_RECONCILE_RETRIES = 2
_RECONCILE_RETRY_BACKOFF_SECONDS = 0.5

COLAB_GPU_VRAM_MB: dict[str, int] = {
    "T4": 15360,
    "L4": 23034,
    "G4": 98304,
    "A100": 40960,
    "H100": 81920,
}
# Accelerators that only exist in a single high-RAM machine shape in Colab;
# passing shape=hm to /tun/m/assign for these GPUs returns HTTP 400.
HIGH_MEM_ONLY_ACCELERATORS: frozenset[str] = frozenset({"L4", "G4", "H100"})
TPU_ACCELERATORS: frozenset[str] = frozenset({"V5E1", "V5P1", "V6E1", "TPU"})
SUPPORTED_AUTH_MODES: frozenset[str] = frozenset({"adc", "oauth2"})
_ALLOWED_PROXY_DOMAIN_SUFFIXES: tuple[str, ...] = (
    ".colab.dev",
    ".googleusercontent.com",
    ".google.com",
)
_LOCAL_PROXY_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1"})

_ENDPOINT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")
_XSSI_PREFIXES = (")]}'\r\n", ")]}'\n", ")]}',\r\n", ")]}',\n", ")]}'")
_UNSET: Any = object()

_ACCESS_TOKEN_CACHE: dict[str, tuple[str, float]] = {}


class ColabInventoryError(RuntimeError):
    pass


class ColabTransportError(ColabInventoryError):
    """Network/transport-level failure reaching Google Colab APIs (no raw request attached)."""
    pass


def clear_access_token_cache() -> None:
    _ACCESS_TOKEN_CACHE.clear()


def get_auth_mode() -> str:
    return os.getenv("BMS_COLAB_AUTH_MODE", "adc").strip().lower() or "adc"


def adc_credentials_path() -> Path:
    configured = (
        os.getenv("BMS_COLAB_ADC_PATH", "").strip()
        or os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    )
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".config" / "gcloud" / "application_default_credentials.json"


def proxy_state_path() -> Path:
    configured = os.getenv("BMS_COLAB_PROXY_STATE_PATH", "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".local" / "state" / "biomodstack" / "colab-proxy-tokens.json"


def colab_domain() -> str:
    raw = os.getenv("BMS_COLAB_DOMAIN", DEFAULT_COLAB_DOMAIN).strip().rstrip("/")
    if not raw:
        raise ColabInventoryError("Colab domain is not configured")
    parsed = urllib.parse.urlsplit(raw)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ColabInventoryError("Colab domain has an invalid port") from exc
    hostname = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query != ""
        or parsed.fragment != ""
        or (port is not None and not 1 <= port <= 65535)
        or not (
            hostname == "colab.research.google.com"
            or hostname.endswith(".colab.research.google.com")
        )
    ):
        raise ColabInventoryError("Colab domain is not an approved HTTPS origin")
    return f"https://{parsed.netloc}"


def _validate_endpoint(endpoint: str) -> str:
    if not isinstance(endpoint, str):
        raise ColabInventoryError("Colab runtime endpoint must be a string")
    cleaned = endpoint.strip()
    if not cleaned or not _ENDPOINT_RE.fullmatch(cleaned):
        raise ColabInventoryError("Invalid Colab runtime endpoint")
    return cleaned


def _validate_proxy_url(proxy_url: str) -> urllib.parse.SplitResult:
    if not isinstance(proxy_url, str) or not proxy_url.strip():
        raise ColabInventoryError("Colab runtime proxy URL is missing")
    cleaned = proxy_url.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(cleaned)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ColabInventoryError("Colab runtime proxy URL has an invalid port") from exc
    hostname = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not hostname
        or not _HOST_RE.fullmatch(hostname)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query != ""
        or parsed.fragment != ""
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ColabInventoryError("Colab runtime proxy URL is not a valid HTTPS origin")
    allow_local = os.getenv("BMS_COLAB_ALLOW_LOCAL_PROXY", "").strip() == "1"
    domain_allowed = any(
        hostname.endswith(suffix) and len(hostname) > len(suffix)
        for suffix in _ALLOWED_PROXY_DOMAIN_SUFFIXES
    ) or (allow_local and hostname in _LOCAL_PROXY_HOSTS)
    if not domain_allowed:
        raise ColabInventoryError("Colab runtime proxy URL is not an approved Google Colab origin")
    return parsed


def _validate_secret_token(token: str, *, label: str = "proxy token") -> str:
    if not isinstance(token, str):
        raise ColabInventoryError(f"Colab {label} is missing")
    cleaned = token.strip()
    if not cleaned or any(ord(ch) < 33 or ord(ch) == 127 for ch in cleaned):
        raise ColabInventoryError(f"Colab {label} is invalid")
    return cleaned


def strip_xssi_prefix(body: str) -> str:
    for prefix in _XSSI_PREFIXES:
        if body.startswith(prefix):
            return body[len(prefix):]
    return body


def _parse_colab_json(body: bytes) -> Any:
    try:
        text = strip_xssi_prefix(body.decode("utf-8"))
        return json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ColabInventoryError("Colab returned invalid JSON") from exc


def _number(value: Any, *, integer: bool = False) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(float(value)) if integer else float(value)
    except (TypeError, ValueError):
        return None


def _parse_datetime(value: Any) -> datetime | None:
    if value in (None, "") or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _first_number(
    payload: dict[str, Any],
    keys: tuple[str, ...],
    *,
    integer: bool = False,
) -> int | float | None:
    for key in keys:
        val = _number(payload.get(key), integer=integer)
        if val is not None:
            return val
    return None


def _is_tpu(variant: Any, accelerator: Any) -> bool:
    if isinstance(variant, int) and not isinstance(variant, bool) and variant == 2:
        return True
    variant_str = str(variant or "").strip().upper()
    if variant_str in {"TPU", "2"} or "TPU" in variant_str:
        return True
    accel_str = str(accelerator or "").strip().upper()
    if not accel_str:
        return False
    if accel_str in TPU_ACCELERATORS or "TPU" in accel_str:
        return True
    if accel_str.startswith(("V5E", "V5P", "V6E", "V2-", "V3-", "V4-", "V2_", "V3_", "V4_")):
        return True
    return False


def _normalize_machine_shape(value: Any, *, default: str | None = None) -> str | None:
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        if value == 1:
            return "hm"
        if value == 0:
            return "standard"
        return str(value)
    cleaned = str(value).strip()
    if not cleaned:
        return default
    upper = cleaned.upper()
    if upper in {"HM", "HIGH_MEM", "HIGHMEM", "HIGH-MEM", "1"}:
        return "hm"
    if upper in {"DEFAULT", "STANDARD", "0"}:
        return "standard"
    return cleaned.lower()[:64]


@contextmanager
def _state_file_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = path.with_name(f"{path.name}.lock")
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _read_state_unlocked(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"version": 1, "endpoints": {}}
    raw = path.read_text(encoding="utf-8")
    if not raw.strip():
        return {"version": 1, "endpoints": {}}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ColabInventoryError("Colab proxy state store is corrupted") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("endpoints"), dict):
        raise ColabInventoryError("Colab proxy state store has invalid schema")
    return payload


def _write_state_atomic_unlocked(path: Path, payload: dict[str, Any]) -> None:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o600)
        view = memoryview(serialized)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def save_proxy_credentials(
    endpoint: str,
    *,
    proxy_url: str,
    token: str,
    expires_at: str,
    state_path: Path | None = None,
) -> None:
    clean_endpoint = _validate_endpoint(endpoint)
    parsed_url = _validate_proxy_url(proxy_url)
    clean_token = _validate_secret_token(token, label="proxy token")
    parsed_expiry = _parse_datetime(expires_at)
    if parsed_expiry is None:
        raise ColabInventoryError("Colab proxy token expires_at is invalid")
    target_path = Path(state_path).expanduser() if state_path is not None else proxy_state_path()
    now_iso = datetime.now(timezone.utc).isoformat()
    record = {
        "proxy_url": f"https://{parsed_url.netloc}",
        "token": clean_token,
        "expires_at": parsed_expiry.isoformat(),
        "updated_at": now_iso,
    }
    with _state_file_lock(target_path):
        state = _read_state_unlocked(target_path)
        endpoints = dict(state.get("endpoints") or {})
        endpoints[clean_endpoint] = record
        _write_state_atomic_unlocked(target_path, {"version": 1, "endpoints": endpoints})


def load_proxy_credentials(
    endpoint: str,
    *,
    state_path: Path | None = None,
) -> dict[str, Any] | None:
    clean_endpoint = _validate_endpoint(endpoint)
    target_path = Path(state_path).expanduser() if state_path is not None else proxy_state_path()
    with _state_file_lock(target_path):
        state = _read_state_unlocked(target_path)
        raw_entry = state.get("endpoints", {}).get(clean_endpoint)
        if not isinstance(raw_entry, dict):
            return None
        entry = dict(raw_entry)
    entry["endpoint"] = clean_endpoint
    return entry


def _load_all_proxy_credentials(
    *,
    state_path: Path | None = None,
) -> dict[str, dict[str, Any]]:
    target_path = Path(state_path).expanduser() if state_path is not None else proxy_state_path()
    with _state_file_lock(target_path):
        state = _read_state_unlocked(target_path)
        raw_endpoints = state.get("endpoints") or {}
        result: dict[str, dict[str, Any]] = {}
        for ep, raw_entry in raw_endpoints.items():
            if isinstance(ep, str) and isinstance(raw_entry, dict):
                entry = dict(raw_entry)
                entry["endpoint"] = ep
                result[ep] = entry
        return result


def remove_proxy_credentials(
    endpoint: str,
    *,
    state_path: Path | None = None,
) -> None:
    clean_endpoint = _validate_endpoint(endpoint)
    target_path = Path(state_path).expanduser() if state_path is not None else proxy_state_path()
    with _state_file_lock(target_path):
        if not target_path.exists():
            return
        state = _read_state_unlocked(target_path)
        endpoints = dict(state.get("endpoints") or {})
        if clean_endpoint not in endpoints:
            return
        endpoints.pop(clean_endpoint, None)
        _write_state_atomic_unlocked(target_path, {"version": 1, "endpoints": endpoints})


async def _save_proxy_credentials_async(
    endpoint: str,
    *,
    proxy_url: str,
    token: str,
    expires_at: str,
    state_path: Path | None = None,
) -> None:
    await asyncio.to_thread(
        save_proxy_credentials,
        endpoint,
        proxy_url=proxy_url,
        token=token,
        expires_at=expires_at,
        state_path=state_path,
    )


async def _load_proxy_credentials_async(
    endpoint: str,
    *,
    state_path: Path | None = None,
) -> dict[str, Any] | None:
    return await asyncio.to_thread(load_proxy_credentials, endpoint, state_path=state_path)


async def _load_all_proxy_credentials_async(
    *,
    state_path: Path | None = None,
) -> dict[str, dict[str, Any]]:
    return await asyncio.to_thread(_load_all_proxy_credentials, state_path=state_path)


async def _remove_proxy_credentials_async(
    endpoint: str,
    *,
    state_path: Path | None = None,
) -> None:
    await asyncio.to_thread(remove_proxy_credentials, endpoint, state_path=state_path)


def _load_json_credential_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _load_credential_source() -> dict[str, Any] | None:
    auth_mode = get_auth_mode()
    if auth_mode not in SUPPORTED_AUTH_MODES:
        return None
    if auth_mode == "adc":
        data = _load_json_credential_file(adc_credentials_path())
        if data is None:
            return None
        cred_type = data.get("type")
        if cred_type is not None and cred_type != "authorized_user":
            return None
        client_id = str(data.get("client_id") or "").strip()
        client_secret = str(data.get("client_secret") or "").strip()
        refresh_token = str(data.get("refresh_token") or "").strip()
        if not (client_id and client_secret and refresh_token):
            return None
        return {
            "mode": "adc",
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
        }

    # oauth2 mode: file or environment credentials
    oauth_path_raw = os.getenv("BMS_COLAB_OAUTH_TOKEN_PATH", "").strip()
    oauth_path = Path(oauth_path_raw).expanduser() if oauth_path_raw else adc_credentials_path()
    file_data = _load_json_credential_file(oauth_path)
    if file_data is not None:
        client_id = str(file_data.get("client_id") or "").strip()
        client_secret = str(file_data.get("client_secret") or "").strip()
        refresh_token = str(file_data.get("refresh_token") or "").strip()
        access_token = str(file_data.get("access_token") or file_data.get("token") or "").strip()
        if client_id and client_secret and refresh_token:
            return {
                "mode": "oauth2",
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
            }
        if access_token:
            return {
                "mode": "oauth2",
                "access_token": access_token,
                "expires_at": file_data.get("expires_at") or file_data.get("expiry"),
            }

    env_client_id = os.getenv("BMS_COLAB_CLIENT_ID", "").strip()
    env_client_secret = os.getenv("BMS_COLAB_CLIENT_SECRET", "").strip()
    env_refresh_token = os.getenv("BMS_COLAB_REFRESH_TOKEN", "").strip()
    if env_client_id and env_client_secret and env_refresh_token:
        return {
            "mode": "oauth2",
            "client_id": env_client_id,
            "client_secret": env_client_secret,
            "refresh_token": env_refresh_token,
        }
    env_access_token = os.getenv("BMS_COLAB_ACCESS_TOKEN", "").strip()
    if env_access_token:
        return {"mode": "oauth2", "access_token": env_access_token, "expires_at": None}
    return None


def is_configured() -> bool:
    return _load_credential_source() is not None


def _build_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(follow_redirects=False, timeout=httpx.Timeout(15.0))


async def _bounded_request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, str] | None = None,
    data: dict[str, str] | None = None,
    max_bytes: int = MAX_RESPONSE_BYTES,
    timeout: float | None = None,
) -> tuple[int, bytes]:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https":
        raise ColabInventoryError("Refused non-HTTPS Colab request")
    try:
        stream_kwargs: dict[str, Any] = {
            "headers": headers,
            "params": params,
            "data": data,
        }
        if timeout is not None:
            stream_kwargs["timeout"] = httpx.Timeout(timeout)
        async with client.stream(method, url, **stream_kwargs) as response:
            if 300 <= response.status_code < 400:
                raise ColabInventoryError("Colab API redirect refused")
            chunks = bytearray()
            async for chunk in response.aiter_bytes():
                chunks.extend(chunk)
                if len(chunks) > max_bytes:
                    raise ColabInventoryError("Colab API response exceeded size limit")
            return response.status_code, bytes(chunks)
    except ColabInventoryError:
        raise
    except (httpx.HTTPError, OSError, TimeoutError):
        # Never attach raw httpx.HTTPError (it references request headers with OAuth/XSRF tokens).
        raise ColabTransportError("Colab API request failed") from None


def _credential_cache_key(source: dict[str, Any]) -> str:
    material = json.dumps(source, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


async def _get_access_token(
    client: httpx.AsyncClient,
    *,
    force_refresh: bool = False,
) -> tuple[str, bool]:
    """Return (access_token, is_refreshable) using cached or freshly refreshed OAuth2 token."""
    source = await asyncio.to_thread(_load_credential_source)
    if source is None:
        raise ColabInventoryError("Colab credentials are not configured in the API runtime")

    if "access_token" in source and "refresh_token" not in source:
        expires_at = _parse_datetime(source.get("expires_at"))
        if expires_at is not None and expires_at <= datetime.now(timezone.utc):
            raise ColabInventoryError("Configured Colab OAuth2 access token has expired")
        return _validate_secret_token(source["access_token"], label="access token"), False

    cache_key = _credential_cache_key(source)
    if force_refresh:
        _ACCESS_TOKEN_CACHE.pop(cache_key, None)
    cached = _ACCESS_TOKEN_CACHE.get(cache_key)
    now_mono = time.monotonic()
    if cached is not None and cached[1] > now_mono:
        return cached[0], True

    status, body = await _bounded_request(
        client,
        "POST",
        OAUTH2_TOKEN_URL,
        headers={"Accept": "application/json"},
        data={
            "grant_type": "refresh_token",
            "client_id": source["client_id"],
            "client_secret": source["client_secret"],
            "refresh_token": source["refresh_token"],
        },
        max_bytes=MAX_OAUTH_RESPONSE_BYTES,
    )
    if status != 200:
        raise ColabInventoryError(f"Colab OAuth2 token refresh failed with HTTP {status}")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ColabInventoryError("Colab OAuth2 token response was invalid JSON") from None
    if not isinstance(payload, dict):
        raise ColabInventoryError("Colab OAuth2 token response was malformed")
    access_token = _validate_secret_token(payload.get("access_token", ""), label="access token")
    expires_in = _number(payload.get("expires_in"), integer=True)
    ttl = int(expires_in) if expires_in is not None and expires_in > 0 else DEFAULT_TOKEN_TTL_SECONDS
    _ACCESS_TOKEN_CACHE[cache_key] = (access_token, now_mono + max(0, ttl - 60))
    return access_token, True


def _colab_headers(access_token: str, *, xsrf_token: str | None = None) -> dict[str, str]:
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {access_token}",
        "X-Colab-Client-Agent": COLAB_CLIENT_AGENT,
        "User-Agent": "BioModStack-remote-execution/1",
    }
    if xsrf_token is not None:
        headers["X-Goog-Colab-Token"] = _validate_secret_token(xsrf_token, label="XSRF token")
    return headers


async def _colab_api_request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    params: dict[str, str] | None = None,
    xsrf_token: str | None = None,
    max_bytes: int = MAX_RESPONSE_BYTES,
    timeout: float | None = None,
) -> tuple[int, bytes]:
    """Perform a Colab API request, refreshing the cached OAuth token once on HTTP 401."""
    access_token, refreshable = await _get_access_token(client)
    status, body = await _bounded_request(
        client,
        method,
        url,
        headers=_colab_headers(access_token, xsrf_token=xsrf_token),
        params=params,
        max_bytes=max_bytes,
        timeout=timeout,
    )
    if status == 401 and refreshable:
        access_token, _ = await _get_access_token(client, force_refresh=True)
        status, body = await _bounded_request(
            client,
            method,
            url,
            headers=_colab_headers(access_token, xsrf_token=xsrf_token),
            params=params,
            max_bytes=max_bytes,
            timeout=timeout,
        )
    return status, body


def _parse_ttl_seconds(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().lower()
    if not text:
        return None
    if text.endswith("s"):
        text = text[:-1].strip()
    parsed = _number(text, integer=True)
    return int(parsed) if parsed is not None else None


def _extract_proxy_info(item: dict[str, Any]) -> tuple[str, str, str] | None:
    raw_proxy = item.get("runtimeProxyInfo") or item.get("runtime_proxy_info")
    if not isinstance(raw_proxy, dict):
        return None
    raw_url = raw_proxy.get("url") or raw_proxy.get("proxyUrl") or raw_proxy.get("proxy_url")
    raw_token = raw_proxy.get("token")
    if not raw_url or not raw_token:
        return None
    parsed_url = _validate_proxy_url(str(raw_url))
    clean_token = _validate_secret_token(str(raw_token), label="proxy token")

    expires_at_dt = _parse_datetime(raw_proxy.get("expiresAt") or raw_proxy.get("expires_at"))
    if expires_at_dt is None:
        ttl_raw = (
            raw_proxy.get("tokenExpiresInSeconds")
            if "tokenExpiresInSeconds" in raw_proxy
            else raw_proxy.get("token_expires_in_seconds")
            if "token_expires_in_seconds" in raw_proxy
            else raw_proxy.get("tokenTtl")
            if "tokenTtl" in raw_proxy
            else raw_proxy.get("token_ttl")
        )
        ttl = _parse_ttl_seconds(ttl_raw)
        if ttl is None:
            ttl = DEFAULT_TOKEN_TTL_SECONDS
        expires_at_dt = datetime.now(timezone.utc) + timedelta(seconds=ttl)
    return f"https://{parsed_url.netloc}", clean_token, expires_at_dt.isoformat()


def _normalize_assignment(
    item: dict[str, Any],
    *,
    default_accelerator: str | None = None,
    name_override: str | None = None,
    high_mem_hint: bool | None = None,
    cached_creds: dict[str, Any] | None = _UNSET,
) -> tuple[DiscoveredExecutionTarget, tuple[str, str, str] | None] | None:
    variant = item.get("variant")
    raw_accel = item.get("accelerator") or default_accelerator
    if _is_tpu(variant, raw_accel):
        return None
    endpoint = _validate_endpoint(str(item.get("endpoint") or ""))
    accelerator = str(raw_accel or "").strip().upper() or None
    proxy_info = _extract_proxy_info(item)
    host: str | None = None
    port: int | None = None
    if proxy_info is not None:
        parsed_proxy = _validate_proxy_url(proxy_info[0])
        host = parsed_proxy.hostname
        port = parsed_proxy.port or 443
    else:
        cached = (
            load_proxy_credentials(endpoint)
            if cached_creds is _UNSET
            else cached_creds
        )
        if cached and cached.get("proxy_url"):
            parsed_proxy = _validate_proxy_url(str(cached["proxy_url"]))
            host = parsed_proxy.hostname
            port = parsed_proxy.port or 443

    gpu_vram_mb = COLAB_GPU_VRAM_MB.get(accelerator) if accelerator else None
    gpu_count = 1 if accelerator else 0
    default_shape: str | None = None
    if high_mem_hint is not None:
        default_shape = (
            "hm" if (high_mem_hint or (accelerator in HIGH_MEM_ONLY_ACCELERATORS)) else "standard"
        )
    shape_raw = item.get("machineShape") if "machineShape" in item else item.get("shape")
    machine_shape = _normalize_machine_shape(shape_raw, default=default_shape)
    endpoints = [SSHEndpoint(host=host, port=port)] if (host and port) else []
    resolved_name = (
        name_override.strip()
        if isinstance(name_override, str) and name_override.strip()
        else (str(item.get("name") or item.get("label") or "").strip() or None)
    )
    target = DiscoveredExecutionTarget(
        provider="colab",
        provider_instance_id=endpoint,
        ssh_endpoints=endpoints,
        name=resolved_name,
        provider_state="running",
        host=host,
        port=port,
        username="root",
        gpu_name=accelerator,
        gpu_count=gpu_count,
        gpu_vram_mb=gpu_vram_mb,
        hourly_rate_usd=None,
        started_at=_parse_datetime(
            item.get("startedAt") or item.get("createdAt") or item.get("started_at")
        ),
        verified=True,
        accelerator=accelerator,
        machine_shape=machine_shape,
        notebook_url=COLAB_NOTEBOOK_URL,
        raw={},
    )
    return target, proxy_info


async def _fetch_runtime_proxy_token(
    client: httpx.AsyncClient,
    domain: str,
    endpoint: str,
    *,
    fallback_proxy_url: str = "",
) -> tuple[str, str, str]:
    clean_endpoint = _validate_endpoint(endpoint)
    last_error: ColabInventoryError | None = None
    status = 0
    body = b""
    for attempt in range(_ASSIGNMENTS_RETRIES + 1):
        try:
            status, body = await _colab_api_request(
                client,
                "GET",
                f"{domain}/tun/m/runtime-proxy-token",
                params={"authuser": "0", "endpoint": clean_endpoint, "port": "8080"},
            )
        except ColabTransportError as exc:
            last_error = exc
        else:
            if status == 200:
                last_error = None
                break
            if status not in (502, 503, 504):
                raise ColabInventoryError("Unable to refresh Colab proxy credentials")
            last_error = ColabInventoryError(
                f"Unable to refresh Colab proxy credentials (HTTP {status})"
            )
        if attempt < _ASSIGNMENTS_RETRIES and _ASSIGNMENTS_RETRY_BACKOFF_SECONDS > 0:
            await asyncio.sleep(_ASSIGNMENTS_RETRY_BACKOFF_SECONDS * (2**attempt))
    if last_error is not None:
        raise last_error
    payload = _parse_colab_json(body)
    if not isinstance(payload, dict):
        raise ColabInventoryError("Colab proxy token refresh returned invalid payload")
    raw_url = payload.get("url") or fallback_proxy_url
    proxy_info = _extract_proxy_info({"runtimeProxyInfo": {**payload, "url": raw_url}})
    if proxy_info is None:
        raise ColabInventoryError("Colab proxy token refresh returned incomplete credentials")
    return proxy_info


def _with_proxy_endpoint(
    target: DiscoveredExecutionTarget,
    proxy_url: str,
) -> DiscoveredExecutionTarget:
    parsed_proxy = _validate_proxy_url(proxy_url)
    host = parsed_proxy.hostname
    port = parsed_proxy.port or 443
    endpoints = [SSHEndpoint(host=host, port=port)] if (host and port) else []
    return target.model_copy(
        update={
            "host": host,
            "port": port,
            "ssh_endpoints": endpoints,
        }
    )


async def _fetch_assignments_raw(
    client: httpx.AsyncClient,
    domain: str,
) -> list[Any]:
    last_error: ColabInventoryError | None = None
    status = 0
    body = b""
    for attempt in range(_ASSIGNMENTS_RETRIES + 1):
        try:
            status, body = await _colab_api_request(
                client,
                "GET",
                f"{domain}/tun/m/assignments",
                params={"authuser": "0"},
            )
        except ColabTransportError as exc:
            last_error = exc
        else:
            if status == 200:
                last_error = None
                break
            if status not in (502, 503, 504):
                raise ColabInventoryError(f"Colab assignments request failed with HTTP {status}")
            last_error = ColabInventoryError(
                f"Colab assignments request failed with HTTP {status}"
            )
        if attempt < _ASSIGNMENTS_RETRIES and _ASSIGNMENTS_RETRY_BACKOFF_SECONDS > 0:
            await asyncio.sleep(_ASSIGNMENTS_RETRY_BACKOFF_SECONDS * (2**attempt))
    if last_error is not None:
        raise last_error
    payload = _parse_colab_json(body)
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("assignments"), list):
        return payload["assignments"]
    raise ColabInventoryError("Colab returned an invalid assignments inventory")


async def get_account_usage() -> ColabAccountUsage:
    auth_mode = get_auth_mode()
    if not await asyncio.to_thread(is_configured):
        return ColabAccountUsage(
            available=False,
            credential_configured=False,
            auth_mode=auth_mode,
            current_balance=None,
            consumption_rate_hourly=None,
            assignments_count=0,
            message="Colab credentials are not configured in the API runtime",
        )
    domain = colab_domain()
    async with _build_http_client() as client:
        status, body = await _colab_api_request(
            client,
            "GET",
            f"{domain}/tun/m/ccu-info",
            params={"authuser": "0"},
        )
    if status != 200:
        raise ColabInventoryError(f"Colab account usage request failed with HTTP {status}")
    payload = _parse_colab_json(body)
    if not isinstance(payload, dict):
        raise ColabInventoryError("Colab account usage response was malformed")
    balance = _first_number(
        payload,
        ("currentBalance", "current_balance", "paidComputeUnitsBalance"),
    )
    rate = _first_number(
        payload,
        ("consumptionRateHourly", "consumption_rate_hourly"),
    )
    raw_count = _first_number(
        payload,
        ("assignmentsCount", "assignments_count"),
        integer=True,
    )
    assignments_count = int(raw_count) if raw_count is not None and raw_count >= 0 else 0
    return ColabAccountUsage(
        available=True,
        credential_configured=True,
        auth_mode=auth_mode,
        current_balance=float(balance) if balance is not None else None,
        consumption_rate_hourly=float(rate) if rate is not None else None,
        assignments_count=assignments_count,
        message="Colab account usage refreshed",
    )


async def list_owned_instances() -> ExecutionTargetInventoryResponse:
    if not await asyncio.to_thread(is_configured):
        return ExecutionTargetInventoryResponse(
            provider="colab",
            available=False,
            credential_configured=False,
            message="Colab credentials are not configured in the API runtime",
            instances=[],
        )
    domain = colab_domain()
    async with _build_http_client() as client:
        raw_assignments = await _fetch_assignments_raw(client, domain)
        cached_map = await _load_all_proxy_credentials_async()

        normalized: list[DiscoveredExecutionTarget] = []
        seen_endpoints: set[str] = set()
        for item in raw_assignments:
            if not isinstance(item, dict):
                raise ColabInventoryError(
                    "Colab assignments inventory contains malformed entries"
                )
            raw_ep = str(item.get("endpoint") or "").strip()
            cached_entry = cached_map.get(raw_ep) if raw_ep else None
            result = _normalize_assignment(item, cached_creds=cached_entry)
            if result is None:
                continue
            target, proxy_info = result
            ep = target.provider_instance_id
            if ep in seen_endpoints:
                raise ColabInventoryError("Colab inventory contains duplicate runtime identities")
            seen_endpoints.add(ep)
            if proxy_info is not None:
                proxy_url, token, expires_at = proxy_info
                await _save_proxy_credentials_async(
                    ep,
                    proxy_url=proxy_url,
                    token=token,
                    expires_at=expires_at,
                )
            elif cached_entry is None:
                # External / pre-existing browser runtimes often omit runtimeProxyInfo in
                # /tun/m/assignments. Fetch via /tun/m/runtime-proxy-token so host/port and
                # credentials are populated and the runtime can be attached.
                try:
                    fetched_url, fetched_token, fetched_exp = await _fetch_runtime_proxy_token(
                        client,
                        domain,
                        ep,
                    )
                except ColabInventoryError as exc:
                    logger.warning(
                        "Unable to hydrate proxy credentials for Colab endpoint=%s: %s",
                        ep,
                        exc,
                    )
                else:
                    await _save_proxy_credentials_async(
                        ep,
                        proxy_url=fetched_url,
                        token=fetched_token,
                        expires_at=fetched_exp,
                    )
                    target = _with_proxy_endpoint(target, fetched_url)
            normalized.append(target)

    return ExecutionTargetInventoryResponse(
        provider="colab",
        available=True,
        credential_configured=True,
        message="Owned Colab runtimes refreshed",
        instances=normalized,
    )


async def get_owned_instance(endpoint: str) -> DiscoveredExecutionTarget:
    clean_endpoint = _validate_endpoint(endpoint)
    inventory = await list_owned_instances()
    if not inventory.available:
        raise ColabInventoryError(inventory.message)
    for instance in inventory.instances:
        if instance.provider_instance_id == clean_endpoint:
            return instance
    raise ColabInventoryError(
        "The selected Colab runtime is absent from the owned-runtime inventory"
    )


async def _reconcile_assign(
    client: httpx.AsyncClient,
    domain: str,
    params: dict[str, str],
    *,
    retries: int = _RECONCILE_RETRIES,
) -> tuple[str, Any]:
    """Reconcile GET /tun/m/assign to avoid double-allocating paid VMs.

    Returns one of:
      ("allocated", dict_payload)     - endpoint exists for this nbh (with or without proxy info)
      ("unallocated", xsrf_or_none)   - confirmed HTTP 200 with no endpoint
      ("indeterminate", reason_str)   - reconcile failed; caller MUST NOT issue another POST
    """
    last_reason = "reconcile request failed"
    for attempt in range(max(0, retries) + 1):
        try:
            rec_status, rec_body = await _colab_api_request(
                client,
                "GET",
                f"{domain}/tun/m/assign",
                params=params,
                timeout=30.0,
            )
        except ColabTransportError as exc:
            last_reason = str(exc)
        except ColabInventoryError as exc:
            return "indeterminate", str(exc)
        else:
            if rec_status == 200:
                try:
                    reconciled = _parse_colab_json(rec_body)
                except ColabInventoryError as exc:
                    return "indeterminate", str(exc)
                if not isinstance(reconciled, dict):
                    return "indeterminate", "reconcile payload was malformed"
                if reconciled.get("endpoint"):
                    return "allocated", reconciled
                next_token = reconciled.get("token") or reconciled.get("xsrfToken")
                clean_token = (
                    next_token.strip()
                    if isinstance(next_token, str) and next_token.strip()
                    else None
                )
                return "unallocated", clean_token
            last_reason = f"HTTP {rec_status}"
            if rec_status not in (502, 503, 504):
                return "indeterminate", last_reason
        if attempt < retries and _RECONCILE_RETRY_BACKOFF_SECONDS > 0:
            await asyncio.sleep(_RECONCILE_RETRY_BACKOFF_SECONDS * (2**attempt))
    return "indeterminate", last_reason


async def _rollback_allocated_runtime(endpoint: str, *, reason: str) -> None:
    try:
        clean_ep = _validate_endpoint(endpoint)
    except ColabInventoryError:
        return
    logger.warning(
        "Colab create_runtime rolling back allocated endpoint=%s after %s",
        clean_ep,
        reason,
    )
    try:
        await asyncio.wait_for(stop_runtime(clean_ep), timeout=15.0)
    except Exception as stop_exc:
        logger.warning(
            "Best-effort rollback stop_runtime(%s) failed: %s",
            clean_ep,
            stop_exc,
        )


async def _cancel_reconcile_and_log(
    domain: str,
    params: dict[str, str],
    known_endpoint: str | None,
) -> None:
    endpoint = known_endpoint
    if not endpoint:
        try:
            async with _build_http_client() as rec_client:
                rec_state, rec_val = await _reconcile_assign(
                    rec_client,
                    domain,
                    params,
                    retries=0,
                )
                if rec_state == "allocated" and isinstance(rec_val, dict):
                    endpoint = str(rec_val.get("endpoint") or "").strip() or None
        except Exception as rec_exc:
            logger.warning(
                "Colab create_runtime cancelled after POST (nbh=%s); reconcile failed: %s",
                params.get("nbh"),
                rec_exc,
            )
            return
    if endpoint:
        await _rollback_allocated_runtime(endpoint, reason="task cancellation")
    else:
        logger.warning(
            "Colab create_runtime cancelled after POST (nbh=%s); no allocated endpoint observed",
            params.get("nbh"),
        )


async def create_runtime(
    *,
    gpu: str,
    high_mem: bool = False,
    name: str | None = None,
) -> DiscoveredExecutionTarget:
    gpu_upper = str(gpu or "").strip().upper()
    if _is_tpu(None, gpu_upper):
        raise ColabInventoryError("TPU runtimes are not supported; select a GPU accelerator")
    if gpu_upper not in COLAB_GPU_VRAM_MB:
        raise ColabInventoryError(f"Unsupported Colab GPU accelerator: {gpu!r}")
    if not await asyncio.to_thread(is_configured):
        raise ColabInventoryError("Colab credentials are not configured in the API runtime")

    domain = colab_domain()
    raw_uuid = str(uuid.uuid4())
    nbh = raw_uuid.replace("-", "_") + "." * max(0, 44 - len(raw_uuid))
    params: dict[str, str] = {
        "authuser": "0",
        "nbh": nbh,
        "variant": "GPU",
        "accelerator": gpu_upper,
    }
    if high_mem and gpu_upper not in HIGH_MEM_ONLY_ACCELERATORS:
        params["shape"] = "hm"

    post_sent = False
    assigned: dict[str, Any] | None = None
    allocated_endpoint: str | None = None

    try:
        async with _build_http_client() as client:
            get_status, get_body = await _colab_api_request(
                client,
                "GET",
                f"{domain}/tun/m/assign",
                params=params,
            )
            if get_status != 200:
                raise ColabInventoryError(
                    f"Colab runtime assign preflight failed with HTTP {get_status}"
                )
            preflight = _parse_colab_json(get_body)
            if not isinstance(preflight, dict):
                raise ColabInventoryError("Colab assign preflight response was malformed")

            if preflight.get("endpoint"):
                assigned = preflight
            else:
                xsrf_token = preflight.get("token") or preflight.get("xsrfToken")
                if not isinstance(xsrf_token, str) or not xsrf_token.strip():
                    raise ColabInventoryError(
                        "Colab assign preflight did not return an XSRF token"
                    )
                last_error: ColabInventoryError | None = None
                for attempt in range(_ASSIGN_RETRIES + 1):
                    post_sent = True
                    try:
                        post_status, post_body = await _colab_api_request(
                            client,
                            "POST",
                            f"{domain}/tun/m/assign",
                            xsrf_token=xsrf_token,
                            params=params,
                            timeout=90.0,
                        )
                    except ColabTransportError as exc:
                        last_error = exc
                    else:
                        if post_status == 200:
                            parsed_post = _parse_colab_json(post_body)
                            if not isinstance(parsed_post, dict):
                                raise ColabInventoryError(
                                    "Colab runtime creation response was malformed"
                                )
                            assigned = parsed_post
                            break
                        if post_status == 412:
                            if attempt > 0:
                                rec_state, rec_val = await _reconcile_assign(
                                    client, domain, params
                                )
                                if rec_state == "allocated" and isinstance(rec_val, dict):
                                    assigned = rec_val
                                    break
                                if rec_state == "indeterminate":
                                    raise ColabInventoryError(
                                        "Colab refused runtime allocation (HTTP 412) and reconciliation was indeterminate"
                                    )
                            raise ColabInventoryError(
                                "Colab refused runtime allocation: too many active assignments (HTTP 412)"
                            )
                        if post_status not in (502, 503, 504):
                            raise ColabInventoryError(
                                f"Colab runtime creation failed with HTTP {post_status}"
                            )
                        last_error = ColabInventoryError(
                            f"Colab runtime creation failed with HTTP {post_status}"
                        )

                    if attempt < _ASSIGN_RETRIES and _ASSIGN_RETRY_BACKOFF_SECONDS > 0:
                        await asyncio.sleep(_ASSIGN_RETRY_BACKOFF_SECONDS * (2**attempt))
                    rec_state, rec_val = await _reconcile_assign(client, domain, params)
                    if rec_state == "allocated" and isinstance(rec_val, dict):
                        assigned = rec_val
                        break
                    if rec_state == "indeterminate":
                        # Never blindly issue another POST after an indeterminate reconcile!
                        raise ColabInventoryError(
                            f"Colab runtime creation reconciliation failed ({rec_val}); refusing duplicate allocation"
                        )
                    if isinstance(rec_val, str) and rec_val.strip():
                        xsrf_token = rec_val
                    if attempt >= _ASSIGN_RETRIES:
                        assert last_error is not None
                        raise last_error
                if not isinstance(assigned, dict):
                    raise ColabInventoryError("Colab runtime creation response was malformed")

            if not assigned.get("endpoint"):
                outcome = assigned.get("outcome")
                if outcome is not None:
                    raise ColabInventoryError(
                        f"Colab refused runtime allocation (outcome={outcome})"
                    )
                raise ColabInventoryError("Colab runtime creation did not return an endpoint")

            allocated_endpoint = str(assigned.get("endpoint") or "").strip() or None
            try:
                result = _normalize_assignment(
                    assigned,
                    default_accelerator=gpu_upper,
                    name_override=name,
                    high_mem_hint=high_mem,
                    cached_creds=None,
                )
                if result is None:
                    raise ColabInventoryError("Colab returned an unsupported TPU runtime")
                target, proxy_info = result
                if proxy_info is None:
                    proxy_info = await _fetch_runtime_proxy_token(
                        client,
                        domain,
                        target.provider_instance_id,
                    )
                    target = _with_proxy_endpoint(target, proxy_info[0])
                proxy_url, token, expires_at = proxy_info
                await _save_proxy_credentials_async(
                    target.provider_instance_id,
                    proxy_url=proxy_url,
                    token=token,
                    expires_at=expires_at,
                )
                return target
            except asyncio.CancelledError:
                raise
            except BaseException as exc:
                if allocated_endpoint:
                    await _rollback_allocated_runtime(
                        allocated_endpoint,
                        reason=type(exc).__name__,
                    )
                raise
    except asyncio.CancelledError:
        if post_sent:
            try:
                await asyncio.wait_for(
                    asyncio.shield(
                        _cancel_reconcile_and_log(domain, params, allocated_endpoint)
                    ),
                    timeout=5.0,
                )
            except Exception:
                logger.warning(
                    "Colab create_runtime cancelled after POST (nbh=%s); best-effort reconcile timed out",
                    nbh,
                )
        raise


async def _is_endpoint_assigned(
    client: httpx.AsyncClient,
    domain: str,
    clean_endpoint: str,
) -> bool | None:
    """Check whether clean_endpoint is currently listed in /tun/m/assignments.

    Returns True if present, False if confirmed absent, or None if indeterminate.
    """
    try:
        rows = await _fetch_assignments_raw(client, domain)
    except ColabInventoryError:
        return None
    return any(
        isinstance(r, dict) and str(r.get("endpoint") or "").strip() == clean_endpoint
        for r in rows
    )


async def stop_runtime(endpoint: str) -> None:
    clean_endpoint = _validate_endpoint(endpoint)
    if not await asyncio.to_thread(is_configured):
        raise ColabInventoryError("Colab credentials are not configured in the API runtime")
    domain = colab_domain()
    unassign_url = f"{domain}/tun/m/unassign/{clean_endpoint}"
    async with _build_http_client() as client:
        last_error: ColabInventoryError | None = None
        for attempt in range(_STOP_RETRIES + 1):
            try:
                get_status, get_body = await _colab_api_request(
                    client,
                    "GET",
                    unassign_url,
                    params={"authuser": "0"},
                )
            except ColabTransportError as exc:
                last_error = exc
                present = await _is_endpoint_assigned(client, domain, clean_endpoint)
                if present is False:
                    await _remove_proxy_credentials_async(clean_endpoint)
                    return
                if attempt < _STOP_RETRIES and _STOP_RETRY_BACKOFF_SECONDS > 0:
                    await asyncio.sleep(_STOP_RETRY_BACKOFF_SECONDS * (2**attempt))
                continue

            if get_status == 404:
                present = await _is_endpoint_assigned(client, domain, clean_endpoint)
                if present is False:
                    await _remove_proxy_credentials_async(clean_endpoint)
                    return
                raise ColabInventoryError("Colab unassign preflight failed with HTTP 404")

            if get_status in (502, 503, 504):
                last_error = ColabInventoryError(
                    f"Colab unassign preflight failed with HTTP {get_status}"
                )
                present = await _is_endpoint_assigned(client, domain, clean_endpoint)
                if present is False:
                    await _remove_proxy_credentials_async(clean_endpoint)
                    return
                if attempt < _STOP_RETRIES and _STOP_RETRY_BACKOFF_SECONDS > 0:
                    await asyncio.sleep(_STOP_RETRY_BACKOFF_SECONDS * (2**attempt))
                continue

            if get_status != 200:
                raise ColabInventoryError(
                    f"Colab unassign preflight failed with HTTP {get_status}"
                )

            preflight = _parse_colab_json(get_body)
            if not isinstance(preflight, dict):
                raise ColabInventoryError("Colab unassign preflight response was malformed")
            xsrf_token = preflight.get("token") or preflight.get("xsrfToken")
            if not isinstance(xsrf_token, str) or not xsrf_token.strip():
                raise ColabInventoryError("Colab unassign preflight did not return an XSRF token")

            try:
                post_status, _post_body = await _colab_api_request(
                    client,
                    "POST",
                    unassign_url,
                    xsrf_token=xsrf_token,
                    params={"authuser": "0"},
                )
            except ColabTransportError as exc:
                last_error = exc
                present = await _is_endpoint_assigned(client, domain, clean_endpoint)
                if present is False:
                    await _remove_proxy_credentials_async(clean_endpoint)
                    return
                if attempt < _STOP_RETRIES and _STOP_RETRY_BACKOFF_SECONDS > 0:
                    await asyncio.sleep(_STOP_RETRY_BACKOFF_SECONDS * (2**attempt))
                continue

            if 200 <= post_status < 300 or post_status == 404:
                await _remove_proxy_credentials_async(clean_endpoint)
                return

            if post_status in (502, 503, 504):
                last_error = ColabInventoryError(
                    f"Colab runtime stop failed with HTTP {post_status}"
                )
                present = await _is_endpoint_assigned(client, domain, clean_endpoint)
                if present is False:
                    await _remove_proxy_credentials_async(clean_endpoint)
                    return
                if attempt < _STOP_RETRIES and _STOP_RETRY_BACKOFF_SECONDS > 0:
                    await asyncio.sleep(_STOP_RETRY_BACKOFF_SECONDS * (2**attempt))
                continue

            raise ColabInventoryError(f"Colab runtime stop failed with HTTP {post_status}")

        assert last_error is not None
        raise last_error


def _credentials_are_fresh(creds: dict[str, Any] | None, *, min_ttl_seconds: int) -> bool:
    if not isinstance(creds, dict):
        return False
    if not creds.get("proxy_url") or not creds.get("token"):
        return False
    expires_at = _parse_datetime(creds.get("expires_at"))
    if expires_at is None:
        return False
    remaining = (expires_at - datetime.now(timezone.utc)).total_seconds()
    return remaining > max(0, int(min_ttl_seconds))


async def ensure_fresh_proxy_credentials(
    endpoint: str,
    *,
    min_ttl_seconds: int = 300,
    force_refresh: bool = False,
) -> dict[str, Any]:
    clean_endpoint = _validate_endpoint(endpoint)
    cached = await _load_proxy_credentials_async(clean_endpoint)
    previous_token = str(cached.get("token") or "") if isinstance(cached, dict) else ""
    if not force_refresh and _credentials_are_fresh(cached, min_ttl_seconds=min_ttl_seconds):
        assert cached is not None
        return cached

    inventory = await list_owned_instances()
    if not inventory.available:
        raise ColabInventoryError(inventory.message)
    matched = next(
        (item for item in inventory.instances if item.provider_instance_id == clean_endpoint),
        None,
    )
    if matched is None:
        raise ColabInventoryError("Colab runtime is no longer assigned")

    refreshed = await _load_proxy_credentials_async(clean_endpoint)
    if _credentials_are_fresh(refreshed, min_ttl_seconds=min_ttl_seconds):
        assert refreshed is not None
        if not force_refresh or str(refreshed.get("token") or "") != previous_token:
            return refreshed

    # Fallback when /tun/m/assignments omits runtimeProxyInfo or returned the same rejected token.
    domain = colab_domain()
    fallback_url = (
        (refreshed or {}).get("proxy_url")
        or (cached or {}).get("proxy_url")
        or (f"https://{matched.host}:{matched.port}" if matched.host and matched.port else "")
    )
    async with _build_http_client() as client:
        proxy_url, token, expires_at = await _fetch_runtime_proxy_token(
            client,
            domain,
            clean_endpoint,
            fallback_proxy_url=str(fallback_url),
        )
    await _save_proxy_credentials_async(
        clean_endpoint,
        proxy_url=proxy_url,
        token=token,
        expires_at=expires_at,
    )
    updated = await _load_proxy_credentials_async(clean_endpoint)
    if not _credentials_are_fresh(updated, min_ttl_seconds=min_ttl_seconds):
        raise ColabInventoryError("Refreshed Colab proxy credentials are expired")
    assert updated is not None
    return updated
