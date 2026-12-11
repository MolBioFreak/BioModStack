"""Controller-side, inference-dependency-free MSA API preparation (contract v1).

Sources (retrieved 2026-09-07):
https://github.com/sokrypton/ColabFold/blob/main/colabfold/colabfold.py
https://github.com/sokrypton/ColabFold#faq
https://neurosnap.ai/blog/post/66b00dacec3f2aa9b4be703a
https://neurosnap.ai/api/service/mmseqs2%20MSA%20Generation

Public entry point: prepare_msa(sequences=..., provider=..., settings=...,
cache_root=Path(...), credential_file=None, cache_only=False). Cache-only misses
raise MSAAPIError without credential access or HTTP. validate_settings(provider,
settings) performs no-IO prequeue validation and returns expanded adapter keys;
Neurosnap also accepts msa_neurosnap_coverage_percent, msa_neurosnap_identity_percent,
msa_neurosnap_max_sequences, msa_neurosnap_force_uppercase and
msa_neurosnap_pad_sequences. Supplying both an alias and its short key is rejected.
Settings are CLOSED; defaults are expanded by effective_settings and included in
the immutable request identity.
ColabFold: use_env=True, use_filter=True, use_templates=False (True unsupported),
pairing_mode='unpaired' ('paired', 'unpaired_paired'), pairing_strategy='greedy'
('complete'). Paired requests require >=2 distinct chains, without duplicates.
Neurosnap: coverage=35, identity_threshold=25, max_sequences=1000000,
force_uppercase=False, pad_sequences=False, pairing_mode='unpaired'. Only one
monomer with native insertion semantics is supported; archives/ambiguous output
layouts fail closed. No model applicability or consumer qualification is implied.

Production must run ONLY on the designated controller with one fixed egress IP;
all callers must share BMS_MSA_API_STATE_ROOT (default user cache directory).
The host-wide lock AND durable active marker prevent overlapping public requests,
including across different cache roots and after interrupted/ambiguous submission.
This does not replace deployment's controller/egress admission policy. Workers
receive artifacts, never this client's credentials or submission authority.

No POST is retried. A lost submit response blocks reconciliation, not resubmission.
Timeout/interruption leaves the remote ID durable for same-ID recovery. Cancel is
explicit (MSAClient.cancel); no automatic cancellation on timeouts, no claim of
refunds. ColabFold has no documented cancellation endpoint and is not sent one.
Database version is unknown, not fabricated; cache is pinned to first result and
must not be reused as proof of a currently identical remote database.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import concurrent.futures
from dataclasses import dataclass, field
from datetime import datetime, timezone
import fcntl
import hashlib
import io
import ipaddress
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tarfile
import tempfile
import threading
import time
from urllib.parse import quote, urlsplit

SERVICES = {"colabfold_api": "https://api.colabfold.com",
            "neurosnap_api": "https://neurosnap.ai/api"}
PUBLIC_COLABFOLD_ENDPOINT = SERVICES["colabfold_api"]
DEFAULT_NEUROSNAP_MAX_CONCURRENT = 2
ACTIVE_SLOTS_SCHEMA = "bms.msa-active-slots.v1"
DEFAULT_PUBLIC_COLABFOLD_BATCH_SIZE = 16
MAX_PUBLIC_COLABFOLD_BATCH_SIZE = 100
DEFAULT_CUSTOM_COLABFOLD_BATCH_SIZE = 100
MAX_CUSTOM_COLABFOLD_BATCH_SIZE = 500
MAX_BATCH_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB streaming batch ceiling
_TAILSCALE_CGNAT = ipaddress.IPv4Network("100.64.0.0/10")
_RFC1918_NETWORKS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)
_IPV6_ULA = ipaddress.IPv6Network("fc00::/7")
_HOSTNAME_PATTERN = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$"
)
_CREDIT_QUOTA_TOKENS = (
    "credit", "quota", "balance", "billing", "payment",
    "insufficient", "subscription", "plan limit", "tier",
)


def neurosnap_max_concurrent() -> int:
    """Bounded Neurosnap concurrency cap (default 2, minimum 1). ColabFold stays single-slot."""
    raw = os.environ.get("BMS_NEUROSNAP_MAX_CONCURRENT", "").strip()
    if not raw:
        return DEFAULT_NEUROSNAP_MAX_CONCURRENT
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_NEUROSNAP_MAX_CONCURRENT


def load_active_bindings(active_path: Path) -> dict[str, dict]:
    """Read legacy single-slot or multi-slot active.json into {request_digest: binding}."""
    if not active_path.exists():
        return {}
    data = _load(active_path)
    if data is None:
        return {}
    if isinstance(data, dict):
        if isinstance(data.get("bindings"), dict):
            result: dict[str, dict] = {}
            for key, value in data["bindings"].items():
                if not isinstance(key, str) or not isinstance(value, dict) or value.get("request_digest") != key:
                    raise ReconciliationRequired("invalid active provider slot state; reconcile manually")
                result[key] = value
            return result
        if isinstance(data.get("request_digest"), str):
            return {data["request_digest"]: data}
    raise ReconciliationRequired("invalid active provider state; reconcile manually")


def save_active_bindings(active_path: Path, bindings: dict[str, dict]) -> None:
    if not bindings:
        _atomic(active_path, _json(None))
    else:
        _atomic(active_path, _json({"schema": ACTIVE_SLOTS_SCHEMA, "bindings": bindings}))


def digest_lock_path(root: Path, provider: str, digest: str) -> Path:
    return _directory(root / f"{provider}-digests") / f"{digest}.lock"


def is_digest_lock_held(root: Path, provider: str, digest: str) -> bool:
    """Non-blocking probe: True iff a live worker currently holds this digest's exclusive flock."""
    lock_file = root / f"{provider}-digests" / f"{digest}.lock"
    if not lock_file.exists():
        return False
    try:
        fd = os.open(lock_file, os.O_RDWR | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)
REVISION = "bms-msa-api-v1"
MAX_BYTES = 256 * 1024 * 1024


class MSAAPIError(RuntimeError):
    """Sanitized failure; remote response bodies/credentials are never included."""

    def __init__(self, message="", *, http_status: int | None = None, is_credit_or_quota: bool = False):
        super().__init__(message)
        self.http_status = http_status
        self.is_credit_or_quota = is_credit_or_quota


def _is_private_http_host(hostname: str) -> bool:
    host = hostname.strip().lower()
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".ts.net"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv4Address):
        return (
            ip.is_loopback
            or ip in _TAILSCALE_CGNAT
            or any(ip in net for net in _RFC1918_NETWORKS)
        )
    return ip.is_loopback or ip in _IPV6_ULA


def validate_colabfold_endpoint(url: str) -> str:
    """Validate and normalize a ColabFold-compatible MSA server base URL.

    Allows https:// for any valid host, and http:// for localhost, RFC1918
    private addresses, Tailscale CGNAT (100.64.0.0/10), and .ts.net hosts.
    """
    if not isinstance(url, str):
        raise MSAAPIError("MSA endpoint URL must be a string")
    raw = url.strip()
    if not raw or len(raw) > 512 or any(ord(c) < 33 for c in raw):
        raise MSAAPIError("malformed MSA endpoint URL")
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError:
        raise MSAAPIError("malformed MSA endpoint URL") from None
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("https", "http"):
        raise MSAAPIError("MSA endpoint URL must use https:// or private http://")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise MSAAPIError("MSA endpoint URL must not include credentials, query, or fragment")
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        raise MSAAPIError("MSA endpoint URL requires a hostname")
    is_ip = False
    try:
        ipaddress.ip_address(hostname)
        is_ip = True
    except ValueError:
        if not _HOSTNAME_PATTERN.fullmatch(hostname):
            raise MSAAPIError("malformed MSA endpoint hostname") from None
    if scheme == "http" and not _is_private_http_host(hostname):
        raise MSAAPIError(
            "plaintext http:// endpoints are only permitted for localhost, RFC1918, "
            "Tailscale 100.64.0.0/10, or .ts.net hosts"
        )
    if port is not None and not 1 <= port <= 65535:
        raise MSAAPIError("invalid MSA endpoint port")
    default_port = 443 if scheme == "https" else 80
    host_part = f"[{hostname}]" if is_ip and ":" in hostname else hostname
    netloc = host_part if port in (None, default_port) else f"{host_part}:{port}"
    path = (parsed.path or "").rstrip("/")
    if ".." in path.split("/"):
        raise MSAAPIError("malformed MSA endpoint path")
    return f"{scheme}://{netloc}{path}"


def resolve_service_url(provider: str, endpoint: str | None = None) -> str:
    """Resolve and validate the target service URL for a provider."""
    if provider not in SERVICES:
        raise MSAAPIError("unsupported provider")
    raw = endpoint.strip() if isinstance(endpoint, str) else ""
    if endpoint is not None and not isinstance(endpoint, str):
        raise MSAAPIError("MSA endpoint must be a string")
    if provider == "neurosnap_api":
        if raw and raw.rstrip("/") != SERVICES[provider]:
            raise MSAAPIError("custom endpoint is only supported for colabfold_api")
        return SERVICES[provider]
    candidate = raw or os.environ.get("BMS_COLABFOLD_API_URL", "").strip() or SERVICES[provider]
    return validate_colabfold_endpoint(candidate)


def is_public_colabfold_endpoint(endpoint: str | None = None) -> bool:
    """Return True when the resolved ColabFold endpoint is public api.colabfold.com."""
    return resolve_service_url("colabfold_api", endpoint) == PUBLIC_COLABFOLD_ENDPOINT


def resolve_colabfold_batch_size(
    endpoint: str | None = None,
    batch_size: int | None = None,
) -> tuple[int, int, int]:
    """Return (effective_batch_size, recommended_batch_size, max_batch_size)."""
    service_url = resolve_service_url("colabfold_api", endpoint)
    is_public = service_url == PUBLIC_COLABFOLD_ENDPOINT
    default_rec = DEFAULT_PUBLIC_COLABFOLD_BATCH_SIZE if is_public else DEFAULT_CUSTOM_COLABFOLD_BATCH_SIZE
    max_allowed = MAX_PUBLIC_COLABFOLD_BATCH_SIZE if is_public else MAX_CUSTOM_COLABFOLD_BATCH_SIZE
    recommended = default_rec
    env_raw = os.environ.get("BMS_COLABFOLD_BATCH_SIZE", "").strip()
    if env_raw:
        try:
            env_val = int(env_raw)
            if env_val >= 1:
                recommended = min(env_val, max_allowed)
        except ValueError:
            pass
    if batch_size is None:
        return recommended, recommended, max_allowed
    if type(batch_size) is not int or batch_size < 1:
        raise MSAAPIError("batch_size must be a positive integer")
    effective = min(batch_size, MAX_CUSTOM_COLABFOLD_BATCH_SIZE)
    return effective, recommended, max_allowed


def _looks_like_credit_or_quota(status: int, body: bytes) -> bool:
    if status in (402, 403):
        return True
    if status == 400:
        text = body.decode("utf-8", errors="ignore").lower()
        return any(token in text for token in _CREDIT_QUOTA_TOKENS)
    return False


class _NeurosnapActiveLimitRejected(MSAAPIError):
    """Definite HTTP 400 pre-admission active-job-limit rejection (no remote job created)."""


class MSATransportError(MSAAPIError):
    """Transient transport failure; safe reads may resume, POSTs may not."""


class MSACacheMiss(MSAAPIError):
    """No published identity-qualified entry; never corruption or pending work."""

    def __init__(self):
        super().__init__("no verified provider/settings/query-bound cached MSA")


class ReconciliationRequired(MSAAPIError):
    """Do not delete journal/active marker or repeat the submission."""


class PendingMSA(MSAAPIError):
    """Bounded polling ended; call again to resume the existing remote job."""

    def __init__(self, message, *, operation=None):
        super().__init__(message)
        # Project only known non-secret fields, never paths, sequences, headers,
        # response bodies or arbitrary provider metadata. This is not a store.
        self.operation = None
        if isinstance(operation, dict):
            safe = {}
            if isinstance(operation.get('provider'), str) and operation['provider'] in SERVICES:
                safe['provider'] = operation['provider']
            digest = operation.get('request_digest')
            if isinstance(digest, str) and re.fullmatch(r'[0-9a-f]{64}', digest):
                safe['request_digest'] = digest
            tickets = operation.get('tickets')
            if isinstance(tickets, dict):
                safe['tickets'] = {}
                for role in ('unpaired', 'paired'):
                    ticket = tickets.get(role)
                    if not isinstance(ticket, dict):
                        continue
                    item = {}
                    if ticket.get('phase') in ('submitting', 'polling', 'complete', 'terminal'):
                        item['phase'] = ticket['phase']
                    remote_id = ticket.get('remote_id')
                    if isinstance(remote_id, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', remote_id):
                        item['remote_id'] = remote_id
                    safe['tickets'][role] = item
            delay = operation.get('retry_after_seconds')
            if isinstance(delay, (int, float)) and not isinstance(delay, bool) and math.isfinite(delay) and delay >= 0:
                safe['retry_after_seconds'] = delay
            self.operation = safe or None


class MSAPreparationInterrupted(PendingMSA):
    """Local polling stopped, not remote cancellation; durable tickets remain."""


_preparation_stop = ContextVar('bms_msa_preparation_stop', default=None)


@contextmanager
def preparation_stop_scope(event):
    token = _preparation_stop.set(event)
    try:
        yield
    finally:
        _preparation_stop.reset(token)


def _check_preparation_stop():
    event = _preparation_stop.get()
    if event is not None and event.is_set():
        raise MSAPreparationInterrupted('Local MSA polling stopped; retain/reconcile the provider ticket')


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _now():
    return datetime.now(timezone.utc).isoformat()


def effective_settings(provider: str, settings: dict, sequences: list[str]) -> dict:
    """Validate the complete supported scientific request, without IO/submission."""
    if provider not in SERVICES or not isinstance(settings, dict):
        raise MSAAPIError("unsupported provider or settings object")
    if not isinstance(sequences, list) or not sequences or len(sequences) > 10:
        raise MSAAPIError("sequences must contain 1-10 protein chains")
    for seq in sequences:
        if not isinstance(seq, str) or not re.fullmatch(r"[ACDEFGHIKLMNPQRSTVWYBXZJUO]+", seq):
            raise MSAAPIError("protein sequences must be uppercase, ungapped residue strings")
        minimum = 20 if provider == 'neurosnap_api' else 1
        if not minimum <= len(seq) <= 25000:
            raise MSAAPIError(f"supported sequence length is {minimum}-25000 residues")
    aliases = {
        "msa_neurosnap_coverage_percent": "coverage",
        "msa_neurosnap_identity_percent": "identity_threshold",
        "msa_neurosnap_max_sequences": "max_sequences",
        "msa_neurosnap_force_uppercase": "force_uppercase",
        "msa_neurosnap_pad_sequences": "pad_sequences",
    } if provider == "neurosnap_api" else {}
    settings = dict(settings)
    for alias, key in aliases.items():
        if alias in settings:
            if key in settings:
                raise MSAAPIError("duplicate native/canonical setting aliases")
            settings[key] = settings.pop(alias)
    if provider == "colabfold_api":
        defaults = dict(use_env=True, use_filter=True, use_templates=False,
                        pairing_mode="unpaired", pairing_strategy="greedy")
    else:
        defaults = dict(coverage=35, identity_threshold=25, max_sequences=1000000,
                        force_uppercase=False, pad_sequences=False, pairing_mode="unpaired")
    unsupported = set(settings) - set(defaults)
    if unsupported:
        # Report setting names, never values, paths or credential contents.
        # Bound/validate labels so arbitrary dict keys cannot inject UI/log text.
        names = sorted(key if isinstance(key, str)
                       and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", key)
                       else "<invalid setting key>" for key in unsupported)
        suffix = f" (+{len(names) - 16} more)" if len(names) > 16 else ""
        raise MSAAPIError("unsupported scientific setting keys: "
                          + ", ".join(names[:16]) + suffix)
    result = {**defaults, **settings}
    for key, default in defaults.items():
        if isinstance(default, bool) and type(result[key]) is not bool:
            raise MSAAPIError("boolean settings require boolean values")
    if provider == "colabfold_api":
        if result["use_templates"]:
            raise MSAAPIError("template retrieval is not supported by the MSA artifact contract")
        if result["pairing_mode"] not in ("unpaired", "paired", "unpaired_paired"):
            raise MSAAPIError("unsupported pairing_mode")
        if result["pairing_strategy"] not in ("greedy", "complete"):
            raise MSAAPIError("unsupported pairing_strategy")
        if result["pairing_mode"] != "unpaired":
            if len(sequences) < 2 or len(set(sequences)) != len(sequences):
                raise MSAAPIError("paired search requires at least two distinct, nonduplicate chains")
            if not result["use_filter"]:
                raise MSAAPIError("unfiltered paired search is not documented")
    else:
        if len(sequences) != 1 or result["pairing_mode"] != "unpaired":
            raise MSAAPIError("Neurosnap multi-chain/pairing output semantics are not qualified")
        if result["force_uppercase"] or result["pad_sequences"]:
            raise MSAAPIError("uppercase/padding transformations are not supported for native A3M")
        for key, low, high in (("coverage", 10, 90), ("identity_threshold", 25, 100),
                               ("max_sequences", 10, 1000000)):
            value = result[key]
            if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
                raise MSAAPIError("Neurosnap numeric setting outside documented bounds")
            if key == "max_sequences" and value != int(value):
                raise MSAAPIError("max_sequences must be an integer")
            result[key] = int(value) if value == int(value) else value
    return result


def validate_settings(provider: str, settings: dict) -> dict:
    """No-IO prequeue validation; returns expanded short/native adapter keys.

    Also accepts the five canonical msa_neurosnap_* keys from the model schema.
    Actual chain applicability still requires effective_settings(..., sequences).
    """
    sequences = ["A" * 20, "C" * 20] if provider == "colabfold_api" else ["A" * 20]
    return effective_settings(provider, settings, sequences)


def _directory(path, *, create=True):
    path = Path(path).absolute()
    # Trusted controller-owned roots only; reject symlink ancestors, even within root.
    for parent in (path, *path.parents):
        if parent.is_symlink():
            raise MSAAPIError("symlink storage paths are forbidden")
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        info = path.stat()
    except FileNotFoundError:
        raise MSACacheMiss() from None
    if not stat.S_ISDIR(info.st_mode):
        raise MSAAPIError("storage path must be a directory")
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise MSAAPIError("storage directory must be controller-owned and not publicly writable")
    return path


def _read(path, limit=MAX_BYTES):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise MSAAPIError("invalid or oversized stored artifact")
            data = stream.read(limit + 1)
            if len(data) > limit:
                raise MSAAPIError("stored artifact exceeds size limit")
            return data
    except OSError:
        raise MSAAPIError("stored artifact unavailable or unsafe") from None


def _atomic(path, data):
    fd, temporary = tempfile.mkstemp(prefix=".writing-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _atomic_nosync(path, data):
    """Atomic temp-file + os.replace write without per-file fsync (for bulk batch splits)."""
    fd, temporary = tempfile.mkstemp(prefix=".writing-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _immutable_nosync(path, data):
    if path.exists() or path.is_symlink():
        if _read(path) != data:
            raise MSAAPIError("immutable cache artifact conflict/corruption")
    else:
        _atomic_nosync(path, data)


def _load(path):
    try:
        return json.loads(_read(path, 4 * 1024 * 1024))
    except (ValueError, UnicodeError):
        raise MSAAPIError("invalid stored manifest") from None


def _immutable(path, data):
    if path.exists() or path.is_symlink():
        if _read(path) != data:
            raise MSAAPIError("immutable cache artifact conflict/corruption")
    else:
        _atomic(path, data)


def _credential(path):
    if path is None or not Path(path).is_absolute():
        raise MSAAPIError("Neurosnap requires an absolute protected controller credential file")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or not 1 <= info.st_size <= 4096):
                raise MSAAPIError("credential file must be private and controller-owned")
            key = stream.read(4097).decode("ascii").strip()
        if not key or not re.fullmatch(r"[!-~]+", key):
            raise MSAAPIError("invalid credential file format")
        return key
    except (OSError, UnicodeError):
        raise MSAAPIError("credential file unavailable or unsafe") from None


def validate_a3m(data: bytes, sequence: str) -> int:
    """Validate query and every aligned width, preserving insertion case and bytes."""
    try:
        text = data.decode("ascii")
    except UnicodeError:
        raise MSAAPIError("A3M must be ASCII") from None
    rows = []
    current = None
    for line in text.splitlines():
        if not line:
            continue
        if line.startswith(">"):
            # Native MMseqs headers contain tab-separated hit metadata.
            if len(line) == 1 or any(ord(c) < 32 and c != '\t' for c in line):
                raise MSAAPIError("invalid A3M header")
            if current is not None:
                rows.append(current)
            current = ""
        elif current is None or not re.fullmatch(r"[A-Za-z.-]+", line):
            raise MSAAPIError("invalid A3M sequence data")
        else:
            current += line
    if current is not None:
        rows.append(current)
    if not rows or rows[0] != sequence:
        raise MSAAPIError("A3M query identity mismatch")
    for row in rows:
        aligned = re.sub(r"[a-z.]", "", row)
        if len(aligned) != len(sequence) or not re.fullmatch(r"[ACDEFGHIKLMNPQRSTVWYBXZJUO-]+", aligned):
            raise MSAAPIError("invalid A3M aligned row width/residues")
    return len(rows)


@dataclass(frozen=True)
class HTTPResponse:
    status: int
    body: bytes
    retry_after: str | None = None
    location: str | None = field(default=None, repr=False)


class RequestsTransport:
    """No redirects, environment proxies/netrc, automatic retries or body logging."""
    def request(self, method, url, *, headers, data=None, files=None, timeout=(6.1, 30),
                max_bytes=MAX_BYTES):
        import requests
        try:
            with requests.Session() as session:
                session.trust_env = False
                with session.request(method, url, headers=headers, data=data, files=files,
                                     timeout=timeout, allow_redirects=False, stream=True) as response:
                    chunks, size = [], 0
                    for chunk in response.iter_content(65536):
                        size += len(chunk)
                        if size > max_bytes:
                            raise MSAAPIError("remote response exceeds size limit")
                        chunks.append(chunk)
                    return HTTPResponse(response.status_code, b"".join(chunks),
                                        response.headers.get("Retry-After"), response.headers.get("Location"))
        except requests.RequestException:
            raise MSATransportError("provider transport failure") from None

    def request_to_file(self, method, url, *, headers, dest_path: Path, data=None, files=None,
                        timeout=(6.1, 30), max_bytes=MAX_BATCH_BYTES):
        import requests
        try:
            with requests.Session() as session:
                session.trust_env = False
                with session.request(method, url, headers=headers, data=data, files=files,
                                     timeout=timeout, allow_redirects=False, stream=True) as response:
                    if response.status_code != 200:
                        chunks, size = [], 0
                        for chunk in response.iter_content(65536):
                            size += len(chunk)
                            if size > min(max_bytes, 1024 * 1024):
                                break
                            chunks.append(chunk)
                        return HTTPResponse(response.status_code, b"".join(chunks),
                                            response.headers.get("Retry-After"), response.headers.get("Location"))
                    size = 0
                    with open(dest_path, "wb") as stream:
                        for chunk in response.iter_content(65536):
                            if not chunk:
                                continue
                            size += len(chunk)
                            if size > max_bytes:
                                raise MSAAPIError("remote response exceeds size limit")
                            stream.write(chunk)
                    return HTTPResponse(response.status_code, b"",
                                        response.headers.get("Retry-After"), response.headers.get("Location"))
        except requests.RequestException:
            raise MSATransportError("provider transport failure") from None


@dataclass(frozen=True)
class ClientConfig:
    controller_root: Path | None = None
    max_polls: int = 120
    poll_seconds: float = 5
    safe_attempts: int = 3
    timeout: tuple[float, float] = (6.1, 30)
    max_bytes: int = MAX_BYTES
    max_batch_bytes: int = MAX_BATCH_BYTES
    neurosnap_max_concurrent: int | None = None


class MSAClient:
    """Small synchronous adapter. Injectable transport/sleep are for offline tests.

    Operational bounds are NOT scientific settings. A pending return is an error
    with durable state, never an empty/fabricated MSA. Cache corruption is blocked,
    not silently repaired under the same immutable result identity.
    """
    def __init__(self, *, config=None, transport=None, sleep=time.sleep):
        self.config = config or ClientConfig()
        if (not 1 <= self.config.max_polls <= 1000 or not 1 <= self.config.safe_attempts <= 5
                or not 0 <= self.config.poll_seconds <= 60
                or not 1 <= self.config.max_bytes <= MAX_BYTES
                or not 1 <= self.config.max_batch_bytes <= MAX_BATCH_BYTES
                or len(self.config.timeout) != 2
                or any(not 0 < x <= 120 for x in self.config.timeout)
                or (self.config.neurosnap_max_concurrent is not None
                    and (type(self.config.neurosnap_max_concurrent) is not int
                         or self.config.neurosnap_max_concurrent < 1))):
            raise MSAAPIError("invalid bounded client configuration")
        self.transport = transport or RequestsTransport()
        self.sleep = sleep

    def _pause(self, seconds):
        event = _preparation_stop.get()
        if event is None:
            self.sleep(seconds)
        else:
            event.wait(seconds)
            _check_preparation_stop()

    def _controller_root(self) -> Path:
        root = self.config.controller_root or Path(os.environ.get(
            "BMS_MSA_API_STATE_ROOT", str(Path.home() / ".cache/biomodstack/msa-api-controller")))
        return _directory(root)

    def _neurosnap_cap(self) -> int:
        if self.config.neurosnap_max_concurrent is not None:
            return self.config.neurosnap_max_concurrent
        return neurosnap_max_concurrent()

    @staticmethod
    def _authority_scope(provider: str, service_url: str | None = None) -> str:
        if provider == "colabfold_api" and service_url and service_url != PUBLIC_COLABFOLD_ENDPOINT:
            return f"colabfold_api-{_hash(service_url.encode('ascii'))[:12]}"
        return provider

    @contextmanager
    def _registry_lock(self, provider: str):
        root = self._controller_root()
        fd = os.open(root / f"{provider}-registry.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield root, root / (provider + "-active.json")
        finally:
            os.close(fd)

    @contextmanager
    def _authority(self, provider, digest: str | None = None, *, service_url: str | None = None):
        root = self._controller_root()
        if provider == "neurosnap_api" and digest is not None:
            lock_path = digest_lock_path(root, provider, digest)
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise PendingMSA(
                        "provider controller busy; requests are serialized",
                        operation={"provider": provider, "request_digest": digest, "retry_after_seconds": 3},
                    ) from None
                yield root / (provider + "-active.json")
            finally:
                os.close(fd)
            return
        scope = self._authority_scope(provider, service_url)
        fd = os.open(root / (scope + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise PendingMSA("provider controller busy; requests are serialized") from None
            yield root / (scope + "-active.json")
        finally:
            os.close(fd)

    def _signed_output(self, response, path, key):
        # Neurosnap's native file endpoint returns a signed Cloudflare R2 URL.
        # Only this download boundary may cross origins, with NO API credential.
        location = response.location or ''
        try:
            target = urlsplit(location)
            valid = (target.scheme == 'https' and not target.username and not target.password
                     and target.port in (None, 443) and not target.fragment
                     and re.fullmatch(r'ns-job-files\.[0-9a-f]{32}\.r2\.cloudflarestorage\.com', target.hostname or '')
                     and target.path == '/' + path.removeprefix('/job/file/')
                     and bool(target.query) and not any(ord(c) < 33 for c in location)
                     and not (key and key in location))
        except ValueError:
            valid = False
        if not valid:
            raise MSAAPIError('unsafe provider file redirect; existing state retained')
        _check_preparation_stop()
        try:
            result = self.transport.request('GET', location, headers={},
                                            timeout=self.config.timeout, max_bytes=self.config.max_bytes)
        except MSATransportError:
            raise PendingMSA('signed output transport unavailable; resume the existing ticket') from None
        except Exception:
            raise MSAAPIError('signed output download failed; existing state retained') from None
        # One explicit cross-origin hop only; never chase arbitrary redirects.
        return result

    def _http(self, provider, path, headers, *, method="GET", data=None, files=None,
              endpoint=None, max_bytes=None, timeout=None, dest_path: Path | None = None):
        service_url = resolve_service_url(provider, endpoint)
        if provider == "colabfold_api" and is_public_colabfold_endpoint(service_url):
            from biomodstack_msa_controller import require_controller_submission
            require_controller_submission(service_url)
        limit = self.config.max_bytes if max_bytes is None else max_bytes
        req_timeout = self.config.timeout if timeout is None else timeout
        attempts = self.config.safe_attempts if method == "GET" else 1
        use_streaming = dest_path is not None and hasattr(self.transport, "request_to_file")
        for attempt in range(attempts):
            # A durable POST intent is an in-flight transaction: finish recording
            # its response/ambiguity. Cancellation prevents subsequent GETs/roles.
            if method == 'GET':
                _check_preparation_stop()
            response = None
            try:
                if use_streaming:
                    response = self.transport.request_to_file(
                        method, service_url + path, headers=headers, dest_path=dest_path,
                        data=data, files=files, timeout=req_timeout, max_bytes=limit)
                else:
                    response = self.transport.request(
                        method, service_url + path, headers=headers, data=data, files=files,
                        timeout=req_timeout, max_bytes=limit)
            except MSATransportError:
                if attempt + 1 == attempts:
                    if method == 'GET':
                        raise PendingMSA('provider transport unavailable; resume the existing ticket') from None
                    raise MSAAPIError('provider transport failure; existing state retained') from None
            except MSAAPIError:
                # Unsafe/oversized content is not a transient availability error.
                raise
            except Exception:
                if attempt + 1 == attempts:
                    raise MSAAPIError("provider transport failure; existing state retained") from None
            if response is not None:
                if (provider == 'neurosnap_api' and method == 'GET'
                        and path.startswith('/job/file/') and response.status in (302, 303, 307, 308)):
                    response = self._signed_output(response, path, headers.get('X-API-KEY'))
                if len(response.body) > limit:
                    raise MSAAPIError("remote response exceeds size limit")
                key = headers.get("X-API-KEY")
                if key and key.encode() in response.body:
                    raise MSAAPIError("provider response contained credential material")
                if response.status == 200:
                    if dest_path is not None and not use_streaming:
                        dest_path.write_bytes(response.body)
                    return response.body
                if (
                    provider == "neurosnap_api"
                    and method == "POST"
                    and response.status == 400
                    and "maximum number of active jobs" in response.body.decode("utf-8", errors="ignore").lower()
                ):
                    raise _NeurosnapActiveLimitRejected(
                        "neurosnap active job limit reached; retry later"
                    )
                if response.status not in (408, 429, 500, 502, 503, 504) or method != 'GET':
                    credit_quota = (
                        provider == "neurosnap_api"
                        and _looks_like_credit_or_quota(response.status, response.body)
                    )
                    raise MSAAPIError(
                        f"provider HTTP {response.status}; existing state retained",
                        http_status=response.status,
                        is_credit_or_quota=credit_quota,
                    )
            delay = min(60, self.config.poll_seconds * 2 ** attempt)
            if response and response.retry_after:
                try:
                    try:
                        retry = float(response.retry_after)
                    except ValueError:
                        from email.utils import parsedate_to_datetime
                        retry_at = parsedate_to_datetime(response.retry_after)
                        if retry_at.tzinfo is None:
                            raise ValueError('Retry-After date has no timezone')
                        retry = (retry_at - datetime.now(timezone.utc)).total_seconds()
                    if not math.isfinite(retry):
                        raise ValueError('nonfinite Retry-After')
                    delay = max(delay, max(0, retry))
                except (ValueError, TypeError, OverflowError):
                    raise PendingMSA('provider Retry-After is invalid; reconcile before retry',
                                     operation={'retry_after_seconds': 60}) from None
            # Exhausted safe reads are a durable wait, not failed science. This
            # same exception reaches the existing local/remote launch waiter.
            if delay > 60 or attempt + 1 == attempts:
                message = ('provider Retry-After requires deferred retry; resume the existing ticket'
                           if response and response.retry_after else
                           'provider temporarily unavailable; resume the existing ticket')
                raise PendingMSA(message, operation={'retry_after_seconds': delay})
            self._pause(delay)
        raise MSAAPIError("safe request retry budget exhausted")

    def _get_json(self, *args, **kwargs):
        try:
            return json.loads(self._http(*args, **kwargs))
        except (ValueError, UnicodeError):
            raise MSAAPIError("provider returned invalid JSON") from None

    def _identity(self, sequences, provider, settings, *, endpoint=None):
        effective = effective_settings(provider, settings, sequences)
        service_url = resolve_service_url(provider, endpoint)
        identity = dict(revision=REVISION, provider=provider, service=service_url,
                        sequences=sequences, settings=effective)
        return identity, _hash(_json(identity))

    def _neurosnap_check_capacity_locked(self, root: Path, bindings: dict[str, dict], digest: str) -> None:
        cap = self._neurosnap_cap()
        if digest in bindings or len(bindings) < cap:
            return
        other_digests = [d for d in bindings if d != digest]
        if other_digests and all(is_digest_lock_held(root, "neurosnap_api", d) for d in other_digests):
            raise PendingMSA(
                "neurosnap concurrency limit reached; waiting for active slot",
                operation={
                    "provider": "neurosnap_api",
                    "retry_after_seconds": 3,
                    "max_concurrent": cap,
                    "active_count": len(bindings),
                },
            )
        raise ReconciliationRequired("another provider operation is pending; reconcile it first")

    def _neurosnap_register_binding(self, binding: dict, *, state_write: tuple[Path, bytes] | None = None) -> None:
        digest = binding["request_digest"]
        with self._registry_lock("neurosnap_api") as (root, active_path):
            bindings = load_active_bindings(active_path)
            existing = bindings.get(digest)
            if existing is not None and existing != binding:
                raise ReconciliationRequired("another provider operation is pending; reconcile it first")
            self._neurosnap_check_capacity_locked(root, bindings, digest)
            if state_write is not None:
                _atomic(state_write[0], state_write[1])
            bindings[digest] = binding
            save_active_bindings(active_path, bindings)

    def _neurosnap_clear_binding(self, binding: dict) -> None:
        digest = binding["request_digest"]
        with self._registry_lock("neurosnap_api") as (_root, active_path):
            bindings = load_active_bindings(active_path)
            if bindings.get(digest) == binding:
                bindings.pop(digest, None)
                save_active_bindings(active_path, bindings)

    def _ticket(self, *, provider, role, sequences, settings, digest, entry, state, active, headers,
                endpoint=None, post_timeout=None):
        tickets = state.setdefault("tickets", {})
        ticket = tickets.get(role)
        binding = dict(request_digest=digest, cache_entry=str(entry), role=role)
        is_concurrent = provider == "neurosnap_api"
        if is_concurrent:
            if not (ticket and ticket.get("phase") == "complete"):
                with self._registry_lock(provider) as (root, active_path):
                    bindings = load_active_bindings(active_path)
                    existing = bindings.get(digest)
                    if existing is not None and existing != binding:
                        raise ReconciliationRequired("another provider operation is pending; reconcile it first")
                    self._neurosnap_check_capacity_locked(root, bindings, digest)
            current_active = None
        else:
            current_active = _load(active) if active.exists() else None
            if current_active is not None and current_active != binding and not (ticket and ticket.get("phase") == "complete"):
                raise ReconciliationRequired("another provider operation is pending; reconcile it first")
        if ticket is None:
            _check_preparation_stop()
            # Both records precede POST. A crash in either window fails closed.
            ticket = {"phase": "submitting", "submitted_at": _now()}
            tickets[role] = ticket
            if is_concurrent:
                self._neurosnap_register_binding(binding, state_write=(entry / "state.json", _json(state)))
            else:
                _atomic(entry / "state.json", _json(state))
                _atomic(active, _json(binding))
            if provider == "colabfold_api":
                unique = list(dict.fromkeys(sequences))
                query = "".join(f">{101+i}\n{seq}\n" for i, seq in enumerate(unique))
                if role == "paired":
                    mode = "pair" + settings["pairing_strategy"] + ("-env" if settings["use_env"] else "")
                else:
                    mode = ("env" if settings["use_env"] else "all") if settings["use_filter"] else (
                        "env-nofilter" if settings["use_env"] else "nofilter")
                path = "/ticket/pair" if role == "paired" else "/ticket/msa"
                kwargs = dict(data={"q": query, "mode": mode})
                if post_timeout is not None:
                    kwargs["timeout"] = post_timeout
            else:
                fields = {"Query Sequence": json.dumps({"aa": {"query": sequences[0]}, "dna": {}, "rna": {}}),
                          "Coverage": str(settings["coverage"]),
                          "Identity threshold": str(settings["identity_threshold"]),
                          "Max Sequences": str(settings["max_sequences"]),
                          "Force Uppercase": "false", "Pad Sequences": "false"}
                kwargs = dict(files={key: (None, value) for key, value in fields.items()})
                path = "/job/submit/" + quote("mmseqs2 MSA Generation", safe="")
            if endpoint is not None:
                kwargs["endpoint"] = endpoint
            try:
                result = self._get_json(provider, path, headers, method="POST", **kwargs)
                remote_id = result.get("id") if provider == "colabfold_api" and isinstance(result, dict) else result
                if not isinstance(remote_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", remote_id):
                    raise MSAAPIError("invalid remote ID")
            except _NeurosnapActiveLimitRejected:
                tickets.pop(role, None)
                state_path = entry / "state.json"
                if not tickets:
                    state_path.unlink(missing_ok=True)
                else:
                    _atomic(state_path, _json(state))
                self._neurosnap_clear_binding(binding)
                raise PendingMSA(
                    "neurosnap active job limit reached; retry later",
                    operation={"provider": "neurosnap_api", "retry_after_seconds": 5},
                ) from None
            except MSAAPIError as exc:
                raise ReconciliationRequired(
                    "submission outcome ambiguous/rejected; never automatically resubmit",
                    http_status=exc.http_status,
                    is_credit_or_quota=exc.is_credit_or_quota,
                ) from None
            except Exception:
                raise ReconciliationRequired("submission outcome ambiguous/rejected; never automatically resubmit") from None
            ticket.update(remote_id=remote_id, phase="polling")
            # Commit ID BEFORE any status/download request. Failed write leaves submitting.
            _atomic(entry / "state.json", _json(state))
        if not ticket.get("remote_id"):
            raise ReconciliationRequired("submission has no durable remote ID; manual reconciliation required")
        remote_id = ticket["remote_id"]
        if not isinstance(remote_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", remote_id):
            raise ReconciliationRequired("invalid stored remote ID")
        if ticket["phase"] == "terminal":
            if is_concurrent:
                self._neurosnap_clear_binding(binding)
            elif current_active == binding:
                _atomic(active, _json(None))
            raise MSAAPIError("remote job terminated without usable output")
        if ticket["phase"] != "complete":
            if is_concurrent:
                self._neurosnap_register_binding(binding)
            else:
                _atomic(active, _json(binding))
            for poll in range(self.config.max_polls):
                path = "/ticket/" if provider == "colabfold_api" else "/job/status/"
                result = self._get_json(provider, path + remote_id, headers, endpoint=endpoint)
                status = result.get("status") if provider == "colabfold_api" and isinstance(result, dict) else result
                if status in ("COMPLETE", "completed"):
                    ticket.update(phase="complete", completed_at=_now())
                    _atomic(entry / "state.json", _json(state))
                    if is_concurrent:
                        self._neurosnap_clear_binding(binding)
                    else:
                        _atomic(active, _json(None))
                    break
                if status in ("ERROR", "failed", "deleted", "cancelled"):
                    ticket.update(phase="terminal", terminal_status=status)
                    _atomic(entry / "state.json", _json(state))
                    if is_concurrent:
                        self._neurosnap_clear_binding(binding)
                    else:
                        _atomic(active, _json(None))
                    raise MSAAPIError("remote job terminated without usable output")
                if status not in ("PENDING", "RUNNING", "pending", "running"):
                    raise PendingMSA("unknown provider status; existing ID retained")
                if poll + 1 < self.config.max_polls:
                    self._pause(self.config.poll_seconds)
            else:
                raise PendingMSA("poll budget exhausted; resume with the same request")
        elif is_concurrent:
            self._neurosnap_clear_binding(binding)
        elif current_active == binding:
            _atomic(active, _json(None))
        return remote_id

    def _outputs(self, provider, role, remote_id, sequences, settings, entry, headers, *, state=None, endpoint=None):
        # Pin downloaded native bytes in the existing ticket journal before
        # publishing them. A paired-role retry must not re-download a completed
        # unpaired result (even gzip metadata can change between GETs).
        native = []
        native_name = 'native-' + role + ('.a3m' if provider == 'neurosnap_api' else '.tar.gz')
        ticket = state['tickets'][role] if state is not None else None
        checkpoint = ticket.get('output') if ticket is not None else None
        data = None
        present = (entry / native_name).exists() or (entry / native_name).is_symlink()
        if checkpoint is not None:
            if (not isinstance(checkpoint, dict) or set(checkpoint) != {'name', 'sha256'}
                    or checkpoint.get('name') != native_name
                    or not isinstance(checkpoint.get('sha256'), str)
                    or not re.fullmatch(r'[0-9a-f]{64}', checkpoint['sha256'])):
                raise ReconciliationRequired('invalid native output checkpoint')
            if present:
                data = _read(entry / native_name)
                if _hash(data) != checkpoint['sha256']:
                    raise MSAAPIError('native output checkpoint corruption')
        elif ticket is not None and present:
            raise ReconciliationRequired('interrupted native output lacks a durable digest; reconcile it')

        def store_native(data):
            record = {'name': native_name, 'sha256': _hash(data)}
            if checkpoint is not None and checkpoint != record:
                raise MSAAPIError('provider output changed after durable download checkpoint')
            if ticket is not None and checkpoint is None:
                ticket['output'] = record
                _atomic(entry / 'state.json', _json(state))
            return self._store(entry, native_name, data)
        if provider == "neurosnap_api":
            if data is None:
                metadata = self._get_json(provider, "/job/data/" + remote_id, headers)
                outputs = metadata.get("out") if isinstance(metadata, dict) else None
                if not isinstance(outputs, list) or len(outputs) > 1000:
                    raise MSAAPIError("invalid Neurosnap output listing")
                names = []
                for item in outputs:
                    if not isinstance(item, list) or len(item) != 2 or not isinstance(item[0], str):
                        raise MSAAPIError("invalid Neurosnap output descriptor")
                    name = item[0]
                    if (not name or PurePosixPath(name).name != name or "\\" in name
                            or name in (".", "..") or any(ord(c) < 32 for c in name)):
                        raise MSAAPIError("unsafe Neurosnap output filename")
                    if name.lower().endswith(".a3m"):
                        names.append(name)
                if len(names) != 1:
                    raise MSAAPIError("expected exactly one listed native monomer A3M; layout unqualified")
                data = self._http(provider, "/job/file/" + remote_id + "/out/" + quote(names[0], safe=""), headers)
            validate_a3m(data, sequences[0])
            native.append(store_native(data))
            return [data], native
        if data is None:
            data = self._http(provider, "/result/download/" + remote_id, headers, endpoint=endpoint)
        wanted = ["pair.a3m"] if role == "paired" else ["uniref.a3m"] + (
            ["bfd.mgnify30.metaeuk30.smag30.a3m"] if settings["use_env"] else [])
        members = {}
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
                total, count = 0, 0
                for member in archive:
                    count += 1
                    total += member.size
                    if (count > 1000 or total > self.config.max_bytes or member.size < 0
                            or not member.isfile() or PurePosixPath(member.name).name != member.name
                            or "\\" in member.name or member.name in members):
                        raise MSAAPIError("unsafe/oversized native archive")
                    members[member.name] = None
                    if member.name in wanted:
                        stream = archive.extractfile(member)
                        if stream is None:
                            raise MSAAPIError("missing archive file content")
                        members[member.name] = stream.read(self.config.max_bytes + 1)
        except (tarfile.TarError, OSError, EOFError):
            raise MSAAPIError("invalid native ColabFold archive") from None
        unique = list(dict.fromkeys(sequences))
        combined = {101 + i: b"" for i in range(len(unique))}
        for name in wanted:
            if not isinstance(members.get(name), bytes):
                raise MSAAPIError("documented ColabFold A3M missing")
            blocks = {}
            for block in members[name].split(b"\x00"):
                block = block.lstrip(b"\r\n")
                if not block:
                    continue
                header = block.splitlines()[0]
                if not re.fullmatch(rb">[0-9]+", header):
                    raise MSAAPIError("invalid native ColabFold query identifier")
                identifier = int(header[1:])
                if identifier not in combined or identifier in blocks:
                    raise MSAAPIError("duplicate/unknown native ColabFold query identifier")
                validate_a3m(block, unique[identifier - 101])
                blocks[identifier] = block if block.endswith(b"\n") else block + b"\n"
            if set(blocks) != set(combined):
                raise MSAAPIError("missing ColabFold query/chain")
            for identifier, block in blocks.items():
                combined[identifier] += block
        result = [combined[101 + unique.index(seq)] for seq in sequences]
        if role == "paired" and len({validate_a3m(a, s) for a, s in zip(result, sequences)}) != 1:
            raise MSAAPIError("native paired chain row counts differ")
        native.append(store_native(data))
        return result, native

    @staticmethod
    def _store(entry, name, data):
        _immutable(entry / name, data)
        return {"name": name, "sha256": _hash(data)}

    def _replay(self, entry, identity, digest):
        manifest = _load(entry / "manifest.json")
        if not isinstance(manifest, dict) or manifest.get("identity") != identity or manifest.get("request_digest") != digest:
            raise MSAAPIError("cache request identity mismatch")
        provenance = manifest.get("provenance")
        expected_provenance = dict(provider=identity["provider"], service=identity["service"],
                                   adapter_revision=REVISION, effective_settings=identity["settings"],
                                   settings_digest=_hash(_json(identity["settings"])),
                                   query_digest=_hash(_json(identity["sequences"])))
        if not isinstance(provenance, dict) or any(provenance.get(k) != v for k, v in expected_provenance.items()):
            raise MSAAPIError("cache provenance identity mismatch")
        state = _load(entry / "state.json")
        if (not isinstance(state, dict) or state.get("identity") != identity
                or state.get("request_digest") != digest or state.get("tickets") != provenance.get("tickets")):
            raise MSAAPIError("cache remote ticket provenance mismatch")
        sequences = identity["sequences"]
        roles = self._roles(identity["provider"], identity["settings"])
        if (set(state.get("tickets", {})) != set(roles)
                or any(t.get("phase") != "complete" for t in state["tickets"].values())):
            raise MSAAPIError("cache remote ticket is not complete")
        expected = {(i, role) for role in roles for i in range(len(sequences))}
        seen, artifacts = set(), []
        for item in manifest.get("artifacts", []):
            pair = (item.get("chain_index"), item.get("role"))
            if pair not in expected or pair in seen:
                raise MSAAPIError("cache artifact role/chain mismatch")
            seen.add(pair)
            name = f"chain-{pair[0]}-{pair[1]}.a3m"
            data = _read(entry / name)
            if item.get("name") != name or _hash(data) != item.get("sha256"):
                raise MSAAPIError("cache artifact hash mismatch")
            validate_a3m(data, sequences[pair[0]])
            artifacts.append(dict(chain_index=pair[0], role=pair[1], path=str(entry / name), sha256=item["sha256"]))
        if seen != expected:
            raise MSAAPIError("cache artifacts incomplete")
        native = manifest.get("provenance", {}).get("native_artifacts", [])
        if len(native) != len(roles):
            raise MSAAPIError("native cache artifacts incomplete")
        artifact_sha_map = {(a["chain_index"], a["role"]): a["sha256"] for a in artifacts}
        for item, role in zip(native, roles):
            if not isinstance(item, dict):
                raise MSAAPIError("native cache artifact hash mismatch")
            kind = item.get("kind")
            if kind is None:
                name = "native-" + role + (".a3m" if identity["provider"] == "neurosnap_api" else ".tar.gz")
                if item.get("name") != name or _hash(_read(entry / name)) != item.get("sha256"):
                    raise MSAAPIError("native cache artifact hash mismatch")
            elif kind == "batch_split_v1":
                ticket = state.get("tickets", {}).get("unpaired")
                meta = ticket.get("batch_split_v1") if isinstance(ticket, dict) else None
                if (identity["provider"] != "colabfold_api" or role != "unpaired" or len(sequences) != 1
                        or item.get("role") != "unpaired" or item.get("name") != "chain-0-unpaired.a3m"
                        or item.get("sha256") != artifact_sha_map.get((0, "unpaired"))
                        or not isinstance(meta, dict)
                        or not isinstance(item.get("batch_ticket"), str)
                        or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", item["batch_ticket"])
                        or item["batch_ticket"] != ticket.get("remote_id")
                        or not isinstance(item.get("batch_digest"), str)
                        or not re.fullmatch(r"[0-9a-f]{64}", item["batch_digest"])
                        or item["batch_digest"] != meta.get("batch_digest")
                        or not isinstance(item.get("archive_sha256"), str)
                        or not re.fullmatch(r"[0-9a-f]{64}", item["archive_sha256"])
                        or item["archive_sha256"] != meta.get("archive_sha256")
                        or item.get("query_id") != meta.get("query_id")):
                    raise MSAAPIError("native cache artifact hash mismatch")
            elif kind == "local_import_v1":
                ticket = state.get("tickets", {}).get(role)
                if (role == "unpaired" and len(sequences) == 1
                        and item.get("role") == "unpaired" and item.get("name") == "chain-0-unpaired.a3m"
                        and item.get("sha256") == artifact_sha_map.get((0, "unpaired"))
                        and isinstance(ticket, dict)
                        and ticket.get("source_kind") == "local_import_v1"):
                    pass
                elif (role == "paired" and len(sequences) >= 2
                        and item.get("role") == "paired"
                        and isinstance(item.get("chains"), list)
                        and len(item["chains"]) == len(sequences)
                        and all(
                            isinstance(ch, dict)
                            and ch.get("chain_index") == idx
                            and ch.get("name") == f"chain-{idx}-paired.a3m"
                            and ch.get("sha256") == artifact_sha_map.get((idx, "paired"))
                            for idx, ch in enumerate(item["chains"])
                        )
                        and isinstance(ticket, dict)
                        and ticket.get("source_kind") == "local_import_v1"):
                    pass
                else:
                    raise MSAAPIError("native cache artifact hash mismatch")
            else:
                raise MSAAPIError("native cache artifact hash mismatch")
        return dict(provider=identity["provider"], request_digest=digest, artifacts=artifacts,
                    provenance=manifest["provenance"], cache_hit=True)

    @staticmethod
    def _roles(provider: str, settings: dict) -> list[str]:
        mode = settings["pairing_mode"]
        return ["unpaired", "paired"] if mode == "unpaired_paired" else [mode]

    def prepare_msa(self, *, sequences: list[str], provider: str, settings: dict,
                    cache_root: Path, credential_file: Path | None = None,
                    cache_only: bool = False, endpoint: str | None = None) -> dict:
        if provider == 'neurosnap_api' and isinstance(sequences, list) and len(sequences) > 1:
            # Independent unpaired chains use documented monomer jobs. This
            # preserves per-chain cache/recovery and avoids guessing a provider
            # multi-query pairing/output convention. Repeated chains reuse cache.
            if len(sequences) > 10:
                raise MSAAPIError('sequences must contain 1-10 protein chains')
            resolve_service_url(provider, endpoint)
            normalized = [effective_settings(provider, settings, [seq]) for seq in sequences]
            results = [self.prepare_msa(sequences=[seq], provider=provider, settings=settings,
                        cache_root=cache_root, credential_file=credential_file, cache_only=cache_only,
                        endpoint=endpoint)
                       for seq in sequences]
            artifacts = [{**artifact, 'chain_index': index}
                         for index, result in enumerate(results) for artifact in result['artifacts']]
            identity = dict(provider=provider, sequences=sequences, settings=normalized[0],
                            chain_requests=[result['request_digest'] for result in results])
            return dict(provider=provider, request_digest=_hash(_json(identity)), artifacts=artifacts,
                        cache_hit=all(result['cache_hit'] for result in results),
                        provenance=dict(service=SERVICES[provider], effective_settings=normalized[0],
                            operation='independent-unpaired-chain-searches',
                            chain_receipts=[result['provenance'] for result in results],
                            database_version=None, live_qualification='not_asserted'))
        identity, digest = self._identity(sequences, provider, settings, endpoint=endpoint)
        service_url = identity["service"]
        settings = identity["settings"]
        # Preflight/cache-only lookup is read-only, including a cold miss.
        root = _directory(cache_root, create=not cache_only)
        entry_path = root / provider / digest
        entry = None
        if entry_path.exists() or entry_path.is_symlink():
            entry = _directory(entry_path, create=False)
            # Published artifacts are immutable and revalidated; a cache hit does
            # not need the submission lock or a provider credential.
            if (entry / "manifest.json").exists():
                return self._replay(entry, identity, digest)
        # For unpaired multi-chain ColabFold requests, compose from verified
        # canonical single-monomer cache entries if every chain is already cached.
        if (provider == "colabfold_api" and len(sequences) > 1
                and settings.get("pairing_mode") == "unpaired"):
            try:
                monomer_results = [
                    self.prepare_msa(
                        sequences=[seq], provider=provider, settings=settings,
                        cache_root=cache_root, credential_file=None,
                        cache_only=True, endpoint=service_url,
                    )
                    for seq in sequences
                ]
            except MSACacheMiss:
                monomer_results = None
            if monomer_results is not None:
                artifacts = [
                    {**artifact, "chain_index": index}
                    for index, result in enumerate(monomer_results)
                    for artifact in result["artifacts"]
                ]
                return dict(
                    provider=provider,
                    request_digest=digest,
                    artifacts=artifacts,
                    cache_hit=True,
                    provenance=dict(
                        adapter_revision=REVISION,
                        provider=provider,
                        service=service_url,
                        effective_settings=settings,
                        settings_digest=_hash(_json(settings)),
                        query_digest=_hash(_json(sequences)),
                        operation="cached-unpaired-monomer-composition",
                        chain_receipts=[result["provenance"] for result in monomer_results],
                        database_version=None,
                        live_qualification="not_asserted",
                    ),
                )
        if cache_only:
            raise MSACacheMiss()
        if entry is None:
            entry = _directory(entry_path, create=True)
        if provider == "colabfold_api" and is_public_colabfold_endpoint(service_url):
            from biomodstack_msa_controller import require_controller_submission
            require_controller_submission(service_url)
        with self._authority(provider, digest=digest if provider == "neurosnap_api" else None,
                             service_url=service_url) as active:
            if (entry / "manifest.json").exists():
                return self._replay(entry, identity, digest)
            state_path = entry / "state.json"
            state = _load(state_path) if state_path.exists() else dict(identity=identity, request_digest=digest)
            if state.get("identity") != identity or state.get("request_digest") != digest:
                raise ReconciliationRequired("stored request identity mismatch")
            headers = {"User-Agent": "BioModStack-MSA/1 (https://github.com/BioModStack)"}
            if provider == "neurosnap_api":
                headers["X-API-KEY"] = _credential(credential_file)
            elif credential_file is not None:
                raise MSAAPIError("ColabFold must not receive credentials")
            artifacts, native = [], []
            for role in self._roles(provider, settings):
                try:
                    _check_preparation_stop()
                    remote_id = self._ticket(provider=provider, role=role, sequences=sequences,
                                             settings=settings, digest=digest, entry=entry,
                                             state=state, active=active, headers=headers,
                                             endpoint=service_url)
                    output, originals = self._outputs(provider, role, remote_id, sequences, settings,
                                                      entry, headers, state=state, endpoint=service_url)
                except PendingMSA as exc:
                    raise type(exc)(str(exc), operation={**(exc.operation or {}),
                        "provider": provider, "request_digest": digest,
                        "tickets": state.get("tickets", {})}) from None
                native.extend(originals)
                for index, (data, sequence) in enumerate(zip(output, sequences)):
                    validate_a3m(data, sequence)
                    stored = self._store(entry, f"chain-{index}-{role}.a3m", data)
                    artifacts.append(dict(chain_index=index, role=role, **stored))
            provenance = dict(adapter_revision=REVISION, service=service_url,
                              provider=provider, effective_settings=settings,
                              settings_digest=_hash(_json(settings)),
                              query_digest=_hash(_json(sequences)), database_version=None,
                              tickets=state["tickets"], retrieved_at=_now(), native_artifacts=native,
                              conversion="colabfold-null-block-split-and-db-concatenation-v1" if provider == "colabfold_api" else "none",
                              live_qualification="not_asserted")
            manifest = dict(identity=identity, request_digest=digest, artifacts=artifacts, provenance=provenance)
            _immutable(entry / "manifest.json", _json(manifest))
            result = self._replay(entry, identity, digest)
            result["cache_hit"] = False
            return result

    @staticmethod
    def _file_sha256(path: Path) -> str:
        hasher = hashlib.sha256()
        with open(path, "rb") as stream:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.hexdigest()

    def _stream_split_colabfold_archive(
        self,
        archive_path: Path,
        *,
        unique_sequences: list[str],
        use_env: bool,
        scratch: Path,
        max_batch_bytes: int,
    ) -> dict[int, list[Path]]:
        """Stream-parse a ColabFold tar.gz archive into validated per-monomer files."""
        wanted = ["uniref.a3m"] + (["bfd.mgnify30.metaeuk30.smag30.a3m"] if use_env else [])
        wanted_slots = {name: slot for slot, name in enumerate(wanted)}
        expected_ids = set(range(101, 101 + len(unique_sequences)))
        single_limit = self.config.max_bytes
        members: set[str] = set()
        declared_total = 0
        actual_total = 0
        count = 0

        try:
            with tarfile.open(name=archive_path, mode="r|gz") as archive:
                for member in archive:
                    count += 1
                    declared_total += member.size
                    if (count > 1000 or declared_total > max_batch_bytes or member.size < 0
                            or not member.isfile() or PurePosixPath(member.name).name != member.name
                            or "\\" in member.name or member.name in members):
                        raise MSAAPIError("unsafe/oversized native archive")
                    members.add(member.name)
                    slot = wanted_slots.get(member.name)
                    if slot is None:
                        continue
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise MSAAPIError("missing archive file content")
                    seen_ids: set[int] = set()
                    buf = bytearray()

                    def flush_block(raw_block: bytes) -> None:
                        block = raw_block.lstrip(b"\r\n")
                        if not block:
                            return
                        if len(block) > single_limit:
                            raise MSAAPIError("single monomer A3M exceeds size limit")
                        nl = block.find(b"\n")
                        header = (block[:nl] if nl != -1 else block).rstrip(b"\r")
                        if not re.fullmatch(rb">[0-9]+", header):
                            raise MSAAPIError("invalid native ColabFold query identifier")
                        identifier = int(header[1:])
                        if identifier not in expected_ids or identifier in seen_ids:
                            raise MSAAPIError("duplicate/unknown native ColabFold query identifier")
                        validate_a3m(block, unique_sequences[identifier - 101])
                        seen_ids.add(identifier)
                        part_path = scratch / f"slot-{slot}-{identifier}.a3m"
                        with open(part_path, "wb") as out_fh:
                            out_fh.write(block)
                            if not block.endswith(b"\n"):
                                out_fh.write(b"\n")

                    while True:
                        chunk_bytes = stream.read(65536)
                        if not chunk_bytes:
                            break
                        actual_total += len(chunk_bytes)
                        if actual_total > max_batch_bytes:
                            raise MSAAPIError("unsafe/oversized native archive")
                        start = 0
                        while True:
                            nul = chunk_bytes.find(b"\x00", start)
                            if nul == -1:
                                buf.extend(chunk_bytes[start:])
                                if len(buf) > single_limit + 65536:
                                    raise MSAAPIError("single monomer A3M exceeds size limit")
                                break
                            buf.extend(chunk_bytes[start:nul])
                            flush_block(bytes(buf))
                            buf.clear()
                            start = nul + 1
                    if buf:
                        flush_block(bytes(buf))
                        buf.clear()
                    if seen_ids != expected_ids:
                        raise MSAAPIError("missing ColabFold query/chain")
        except MSAAPIError:
            raise
        except (tarfile.TarError, OSError, EOFError):
            raise MSAAPIError("invalid native ColabFold archive") from None

        for name in wanted:
            if name not in members:
                raise MSAAPIError("documented ColabFold A3M missing")
        return {
            101 + idx: [scratch / f"slot-{slot}-{101 + idx}.a3m" for slot in range(len(wanted))]
            for idx in range(len(unique_sequences))
        }

    def _publish_single_monomer_batch_split(
        self,
        *,
        root: Path,
        sequence: str,
        service_url: str,
        single_settings: dict,
        a3m_bytes: bytes,
        remote_id: str,
        submitted_at: str,
        completed_at: str,
        batch_digest: str,
        batch_size: int,
        query_index: int,
        archive_sha256: str,
    ) -> dict:
        validate_a3m(a3m_bytes, sequence)
        single_identity, single_digest = self._identity(
            [sequence], "colabfold_api", single_settings, endpoint=service_url
        )
        single_entry = _directory(root / "colabfold_api" / single_digest, create=True)
        if (single_entry / "manifest.json").exists():
            return self._replay(single_entry, single_identity, single_digest)
        _immutable_nosync(single_entry / "chain-0-unpaired.a3m", a3m_bytes)
        stored_chain = {"name": "chain-0-unpaired.a3m", "sha256": _hash(a3m_bytes)}
        query_id = 101 + query_index
        batch_meta = {
            "batch_digest": batch_digest,
            "batch_size": batch_size,
            "query_index": query_index,
            "query_id": query_id,
            "archive_sha256": archive_sha256,
        }
        single_state = {
            "identity": single_identity,
            "request_digest": single_digest,
            "tickets": {
                "unpaired": {
                    "phase": "complete",
                    "remote_id": remote_id,
                    "submitted_at": submitted_at,
                    "completed_at": completed_at,
                    "batch_split_v1": batch_meta,
                }
            },
        }
        _atomic_nosync(single_entry / "state.json", _json(single_state))
        native_record = {
            "kind": "batch_split_v1",
            "role": "unpaired",
            "name": "chain-0-unpaired.a3m",
            "sha256": stored_chain["sha256"],
            "batch_ticket": remote_id,
            "batch_digest": batch_digest,
            "archive_sha256": archive_sha256,
            "query_id": query_id,
        }
        provenance = {
            "adapter_revision": REVISION,
            "service": service_url,
            "provider": "colabfold_api",
            "effective_settings": single_settings,
            "settings_digest": _hash(_json(single_settings)),
            "query_digest": _hash(_json([sequence])),
            "database_version": None,
            "tickets": single_state["tickets"],
            "retrieved_at": completed_at,
            "native_artifacts": [native_record],
            "conversion": "colabfold-batch-split-v1",
            "live_qualification": "not_asserted",
        }
        manifest = {
            "identity": single_identity,
            "request_digest": single_digest,
            "artifacts": [{"chain_index": 0, "role": "unpaired", **stored_chain}],
            "provenance": provenance,
        }
        _immutable_nosync(single_entry / "manifest.json", _json(manifest))
        result = self._replay(single_entry, single_identity, single_digest)
        result["cache_hit"] = False
        return result

    def _colabfold_batch_chunk(
        self,
        *,
        chunk: list[str],
        single_settings: dict,
        cache_root: Path,
        service_url: str,
    ) -> dict[str, dict]:
        if is_public_colabfold_endpoint(service_url):
            from biomodstack_msa_controller import require_controller_submission
            require_controller_submission(service_url)
        root = _directory(cache_root, create=True)
        batch_identity = {
            "revision": REVISION,
            "kind": "colabfold_batch_v1",
            "provider": "colabfold_api",
            "service": service_url,
            "sequences": chunk,
            "settings": single_settings,
        }
        batch_digest = _hash(_json(batch_identity))
        batch_entry = _directory(root / "colabfold_api" / "_batches" / batch_digest, create=True)
        headers = {"User-Agent": "BioModStack-MSA/1 (https://github.com/BioModStack)"}
        max_batch_bytes = max(self.config.max_bytes, self.config.max_batch_bytes)
        batch_timeout = (
            self.config.timeout[0],
            max(self.config.timeout[1], 60.0 if len(chunk) > 16 else self.config.timeout[1]),
        )

        with self._authority("colabfold_api", service_url=service_url) as active:
            state_path = batch_entry / "state.json"
            state = _load(state_path) if state_path.exists() else {
                "identity": batch_identity,
                "request_digest": batch_digest,
            }
            if state.get("identity") != batch_identity or state.get("request_digest") != batch_digest:
                raise ReconciliationRequired("stored batch request identity mismatch")
            try:
                _check_preparation_stop()
                remote_id = self._ticket(
                    provider="colabfold_api",
                    role="unpaired",
                    sequences=chunk,
                    settings=single_settings,
                    digest=batch_digest,
                    entry=batch_entry,
                    state=state,
                    active=active,
                    headers=headers,
                    endpoint=service_url,
                    post_timeout=batch_timeout,
                )
            except PendingMSA as exc:
                raise type(exc)(str(exc), operation={
                    **(exc.operation or {}),
                    "provider": "colabfold_api",
                    "request_digest": batch_digest,
                    "tickets": state.get("tickets", {}),
                }) from None

            ticket = state["tickets"]["unpaired"]
            submitted_at = ticket.get("submitted_at") or _now()
            completed_at = ticket.get("completed_at") or _now()

            with tempfile.TemporaryDirectory(prefix=".batch-split-", dir=batch_entry) as tmp_dir:
                tmp_path = Path(tmp_dir)
                archive_path = tmp_path / "batch.tar.gz"
                self._http(
                    "colabfold_api",
                    "/result/download/" + remote_id,
                    headers,
                    endpoint=service_url,
                    max_bytes=max_batch_bytes,
                    timeout=batch_timeout,
                    dest_path=archive_path,
                )
                archive_sha256 = self._file_sha256(archive_path)
                parts_by_id = self._stream_split_colabfold_archive(
                    archive_path,
                    unique_sequences=chunk,
                    use_env=bool(single_settings["use_env"]),
                    scratch=tmp_path,
                    max_batch_bytes=max_batch_bytes,
                )
                chunk_results: dict[str, dict] = {}
                for idx, seq in enumerate(chunk):
                    part_paths = parts_by_id[101 + idx]
                    combined = bytearray()
                    for part_path in part_paths:
                        data = part_path.read_bytes()
                        if len(combined) + len(data) > self.config.max_bytes:
                            raise MSAAPIError("single monomer A3M exceeds size limit")
                        combined.extend(data)
                    chunk_results[seq] = self._publish_single_monomer_batch_split(
                        root=root,
                        sequence=seq,
                        service_url=service_url,
                        single_settings=single_settings,
                        a3m_bytes=bytes(combined),
                        remote_id=remote_id,
                        submitted_at=submitted_at,
                        completed_at=completed_at,
                        batch_digest=batch_digest,
                        batch_size=len(chunk),
                        query_index=idx,
                        archive_sha256=archive_sha256,
                    )
                return chunk_results

    def _wait_interruptible(self, seconds: float, cancel_event: threading.Event | None) -> bool:
        """Sleep up to seconds; return True if cancelled."""
        if cancel_event is not None and cancel_event.is_set():
            return True
        if seconds <= 0:
            return False
        if self.sleep is not time.sleep:
            self.sleep(seconds)
            return bool(cancel_event is not None and cancel_event.is_set())
        if cancel_event is not None:
            return cancel_event.wait(seconds)
        self.sleep(seconds)
        return False

    def prepare_msa_batch(
        self,
        *,
        sequences: list[str],
        provider: str,
        settings: dict,
        cache_root: Path,
        credential_file: Path | None = None,
        endpoint: str | None = None,
        batch_size: int | None = None,
        on_progress=None,
        cancel_event: threading.Event | None = None,
    ) -> dict:
        """Deduplicate, check single-monomer cache, and prefetch missing sequences in batches.

        ColabFold unpaired mode sends 1 ticket per chunk (up to 500 sequences) and
        splits every block into its canonical single-monomer cache entry.
        Neurosnap strictly submits 1 sequence per job with bounded concurrency.
        """
        if provider not in SERVICES or not isinstance(settings, dict) or not isinstance(sequences, list):
            raise MSAAPIError("unsupported provider, settings, or sequences list")
        service_url = resolve_service_url(provider, endpoint)
        unique_sequences = list(dict.fromkeys(sequences))

        if not unique_sequences:
            single_settings = validate_settings(provider, settings)
            if provider == "colabfold_api":
                if single_settings.get("pairing_mode") != "unpaired":
                    raise MSAAPIError("batched MSA prefetch only supports unpaired pairing_mode")
                eff_batch_size, _, _ = resolve_colabfold_batch_size(service_url, batch_size)
            else:
                eff_batch_size = 1
            return {
                "provider": provider,
                "endpoint": service_url,
                "batch_size": eff_batch_size,
                "total_unique": 0,
                "cached_initial": 0,
                "completed": 0,
                "failed": 0,
                "cancelled": False,
                "halted_reason": None,
                "results": {},
                "errors": {},
            }

        normalized_list = [effective_settings(provider, settings, [seq]) for seq in unique_sequences]
        single_settings = normalized_list[0]
        if single_settings.get("pairing_mode") != "unpaired":
            raise MSAAPIError("batched MSA prefetch only supports unpaired pairing_mode")

        if provider == "colabfold_api":
            if credential_file is not None:
                raise MSAAPIError("ColabFold must not receive credentials")
            eff_batch_size, _, _ = resolve_colabfold_batch_size(service_url, batch_size)
        else:
            eff_batch_size = 1

        results: dict[str, dict] = {}
        errors: dict[str, str] = {}
        missing: list[str] = []

        for seq in unique_sequences:
            try:
                hit = self.prepare_msa(
                    sequences=[seq],
                    provider=provider,
                    settings=single_settings,
                    cache_root=cache_root,
                    credential_file=None,
                    cache_only=True,
                    endpoint=service_url,
                )
                results[seq] = hit
            except MSACacheMiss:
                missing.append(seq)

        cached_initial = len(results)
        total_unique = len(unique_sequences)

        def emit_progress(*, completed_count: int, failed_count: int, in_flight: int,
                          current_batch: int, total_batches: int, halted_reason: str | None = None):
            if on_progress is not None:
                on_progress({
                    "provider": provider,
                    "endpoint": service_url,
                    "batch_size": eff_batch_size,
                    "total_unique": total_unique,
                    "cached_initial": cached_initial,
                    "completed": completed_count,
                    "failed": failed_count,
                    "in_flight": in_flight,
                    "current_batch": current_batch,
                    "total_batches": total_batches,
                    "halted_reason": halted_reason,
                })

        if not missing:
            emit_progress(completed_count=0, failed_count=0, in_flight=0, current_batch=0, total_batches=0)
            return {
                "provider": provider,
                "endpoint": service_url,
                "batch_size": eff_batch_size,
                "total_unique": total_unique,
                "cached_initial": cached_initial,
                "completed": 0,
                "failed": 0,
                "cancelled": False,
                "halted_reason": None,
                "results": results,
                "errors": errors,
            }

        if cancel_event is not None and cancel_event.is_set():
            return {
                "provider": provider,
                "endpoint": service_url,
                "batch_size": eff_batch_size,
                "total_unique": total_unique,
                "cached_initial": cached_initial,
                "completed": 0,
                "failed": 0,
                "cancelled": True,
                "halted_reason": None,
                "results": results,
                "errors": errors,
            }

        cancelled = False
        halted_reason: str | None = None
        completed_count = 0

        if provider == "colabfold_api":
            chunks = [missing[i:i + eff_batch_size] for i in range(0, len(missing), eff_batch_size)]
            total_batches = len(chunks)
            emit_progress(completed_count=0, failed_count=0, in_flight=0,
                          current_batch=0, total_batches=total_batches)
            for idx, chunk in enumerate(chunks):
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break
                emit_progress(completed_count=completed_count, failed_count=len(errors),
                              in_flight=len(chunk), current_batch=idx + 1, total_batches=total_batches)
                scope_ctx = preparation_stop_scope(cancel_event) if cancel_event is not None else _nullcontext()
                try:
                    with scope_ctx:
                        chunk_res = self._colabfold_batch_chunk(
                            chunk=chunk,
                            single_settings=single_settings,
                            cache_root=cache_root,
                            service_url=service_url,
                        )
                    results.update(chunk_res)
                    completed_count += len(chunk_res)
                except MSAPreparationInterrupted:
                    cancelled = True
                    break
                except Exception as exc:
                    msg = str(exc) or type(exc).__name__
                    for seq in chunk:
                        errors[seq] = msg
                    halted_reason = msg
                    emit_progress(completed_count=completed_count, failed_count=len(errors),
                                  in_flight=0, current_batch=idx + 1, total_batches=total_batches,
                                  halted_reason=halted_reason)
                    break
                emit_progress(completed_count=completed_count, failed_count=len(errors),
                              in_flight=0, current_batch=idx + 1, total_batches=total_batches)
            return {
                "provider": provider,
                "endpoint": service_url,
                "batch_size": eff_batch_size,
                "total_unique": total_unique,
                "cached_initial": cached_initial,
                "completed": completed_count,
                "failed": len(errors),
                "cancelled": cancelled,
                "halted_reason": halted_reason,
                "results": results,
                "errors": errors,
            }

        # Neurosnap: strict 1-sequence-per-job contract with bounded concurrency.
        max_workers = max(1, min(self._neurosnap_cap(), len(missing)))
        total_batches = len(missing)
        lock = threading.Lock()
        halt_event = threading.Event()
        next_index = 0
        in_flight_count = 0
        reconciliation_errors = 0

        def _should_stop() -> bool:
            return halt_event.is_set() or (cancel_event is not None and cancel_event.is_set())

        stop_proxy = _AnyStopEvent(halt_event, cancel_event)

        emit_progress(completed_count=0, failed_count=0, in_flight=0,
                      current_batch=0, total_batches=total_batches)

        def _worker() -> None:
            nonlocal next_index, in_flight_count, completed_count, reconciliation_errors, halted_reason, cancelled
            while True:
                if _should_stop():
                    return
                with lock:
                    if _should_stop() or next_index >= len(missing):
                        return
                    seq = missing[next_index]
                    seq_num = next_index + 1
                    next_index += 1
                    in_flight_count += 1
                    emit_progress(
                        completed_count=completed_count,
                        failed_count=len(errors),
                        in_flight=in_flight_count,
                        current_batch=seq_num,
                        total_batches=total_batches,
                        halted_reason=halted_reason,
                    )
                try:
                    pending_retries = 0
                    while True:
                        if _should_stop():
                            if cancel_event is not None and cancel_event.is_set():
                                with lock:
                                    cancelled = True
                            return
                        try:
                            with preparation_stop_scope(stop_proxy):
                                res = self.prepare_msa(
                                    sequences=[seq],
                                    provider="neurosnap_api",
                                    settings=single_settings,
                                    cache_root=cache_root,
                                    credential_file=credential_file,
                                )
                            with lock:
                                results[seq] = res
                                completed_count += 1
                            break
                        except MSAPreparationInterrupted:
                            if cancel_event is not None and cancel_event.is_set():
                                with lock:
                                    cancelled = True
                            return
                        except PendingMSA as exc:
                            pending_retries += 1
                            if pending_retries > 120:
                                with lock:
                                    errors[seq] = str(exc)
                                break
                            delay = (exc.operation or {}).get("retry_after_seconds", self.config.poll_seconds)
                            try:
                                wait_s = max(0.0, min(float(delay), 30.0))
                            except (TypeError, ValueError):
                                wait_s = 3.0
                            if self._wait_interruptible(wait_s, stop_proxy):
                                if cancel_event is not None and cancel_event.is_set():
                                    with lock:
                                        cancelled = True
                                return
                            if halt_event.is_set():
                                return
                        except ReconciliationRequired as exc:
                            with lock:
                                errors[seq] = str(exc)
                                reconciliation_errors += 1
                                if exc.is_credit_or_quota or exc.http_status in (402, 403):
                                    status_label = f"HTTP {exc.http_status}" if exc.http_status else "credit/quota"
                                    halted_reason = f"Neurosnap credit/quota rejected ({status_label}); batch halted"
                                    halt_event.set()
                                elif reconciliation_errors >= 2:
                                    halted_reason = "Neurosnap batch halted after repeated reconciliation errors"
                                    halt_event.set()
                            break
                        except MSAAPIError as exc:
                            with lock:
                                errors[seq] = str(exc)
                                if exc.is_credit_or_quota or exc.http_status in (402, 403):
                                    status_label = f"HTTP {exc.http_status}" if exc.http_status else "credit/quota"
                                    halted_reason = f"Neurosnap credit/quota rejected ({status_label}); batch halted"
                                    halt_event.set()
                            break
                        except Exception as exc:
                            with lock:
                                errors[seq] = str(exc) or type(exc).__name__
                            break
                finally:
                    with lock:
                        in_flight_count = max(0, in_flight_count - 1)
                        emit_progress(
                            completed_count=completed_count,
                            failed_count=len(errors),
                            in_flight=in_flight_count,
                            current_batch=min(next_index, total_batches),
                            total_batches=total_batches,
                            halted_reason=halted_reason,
                        )

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            futs = [pool.submit(_worker) for _ in range(max_workers)]
            for fut in futs:
                fut.result()

        if cancel_event is not None and cancel_event.is_set():
            cancelled = True

        return {
            "provider": provider,
            "endpoint": service_url,
            "batch_size": 1,
            "total_unique": total_unique,
            "cached_initial": cached_initial,
            "completed": completed_count,
            "failed": len(errors),
            "cancelled": cancelled,
            "halted_reason": halted_reason,
            "results": results,
            "errors": errors,
        }

    def cancel(self, *, sequences, provider, settings, cache_root, credential_file=None):
        """Request Neurosnap cancellation once, then reconcile via prepare_msa.

        This returns cancel_requested, NOT confirmed cancellation. Lost responses
        remain cancel_ambiguous and are never blindly retried. ColabFold callers
        may stop local polling but must keep/reconcile its active ticket.
        Independent chains return one result per input in `chains`, in order.
        """
        multichain = provider == "neurosnap_api" and isinstance(sequences, list) and len(sequences) > 1
        if multichain and len(sequences) > 10:
            raise MSAAPIError("sequences must contain 1-10 protein chains")
        groups = [[seq] for seq in sequences] if multichain else [sequences]
        requests = [self._identity(group, provider, settings) for group in groups]
        if provider != "neurosnap_api":
            raise MSAAPIError("ColabFold remote cancellation is not documented; retain ticket")
        results = {}
        for identity, digest in requests:
            if digest in results:
                continue
            with self._authority(provider, digest=digest):
                try:
                    entry = _directory(Path(cache_root) / provider / digest, create=not multichain)
                except MSACacheMiss:
                    results[digest] = {"status": "not_submitted"}
                    continue
                results[digest] = self._cancel_ticket(entry, identity, credential_file)
        if multichain:
            return {"chains": [results[digest] for _, digest in requests]}
        return results[requests[0][1]]

    def _cancel_ticket(self, entry, identity, credential_file):
        state = _load(entry / "state.json")
        if state.get("identity") != identity:
            raise ReconciliationRequired("cancel request identity mismatch")
        ticket = state.get("tickets", {}).get("unpaired", {})
        remote_id = ticket.get("remote_id")
        if not isinstance(remote_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", remote_id):
            raise ReconciliationRequired("no durable remote ID to cancel")
        if ticket.get("phase") in ("complete", "terminal"):
            return {"status": ticket["phase"], "remote_id": remote_id}
        if ticket.get("cancel_state"):
            return {"status": ticket["cancel_state"], "remote_id": remote_id}
        headers = {"X-API-KEY": _credential(credential_file)}
        ticket["cancel_state"] = "cancel_ambiguous"
        _atomic(entry / "state.json", _json(state))
        self._http(identity["provider"], "/job/cancel/" + remote_id, headers, method="POST")
        ticket["cancel_state"] = "cancel_requested"
        _atomic(entry / "state.json", _json(state))
        return {"status": "cancel_requested", "remote_id": remote_id}


@contextmanager
def _nullcontext():
    yield


class _AnyStopEvent:
    """Composite Event view that triggers when any constituent threading.Event is set."""

    def __init__(self, *events: threading.Event | None):
        self._events = tuple(e for e in events if e is not None)

    def is_set(self) -> bool:
        return any(e.is_set() for e in self._events)

    def wait(self, timeout: float | None = None) -> bool:
        if self.is_set():
            return True
        if not self._events:
            if timeout and timeout > 0:
                time.sleep(timeout)
            return False
        if len(self._events) == 1:
            return self._events[0].wait(timeout)
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        while True:
            if self.is_set():
                return True
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return self.is_set()
                slice_wait = min(0.1, remaining)
            else:
                slice_wait = 0.1
            self._events[0].wait(slice_wait)


def _clean_local_a3m_text(a3m_text: str) -> bytes:
    """Strip ColabFold leading #metadata lines and trailing NULs without altering aligned rows."""
    if not isinstance(a3m_text, str) or not a3m_text.strip():
        raise MSAAPIError("a3m_text must be a non-empty string")
    cleaned = a3m_text.replace("\x00", "")
    lines = cleaned.splitlines()
    start = 0
    while start < len(lines):
        stripped = lines[start].strip()
        if not stripped or stripped.startswith("#"):
            start += 1
            continue
        break
    body_lines = lines[start:]
    if not body_lines or not body_lines[0].startswith(">"):
        raise MSAAPIError("A3M must begin with a FASTA header")
    normalized = "\n".join(body_lines) + "\n"
    try:
        return normalized.encode("ascii")
    except UnicodeEncodeError:
        raise MSAAPIError("A3M must be ASCII") from None


def _extract_first_a3m_sequence(a3m_bytes: bytes) -> str:
    seq_parts: list[str] = []
    seen_header = False
    for line in a3m_bytes.decode("ascii").splitlines():
        if not line:
            continue
        if line.startswith(">"):
            if seen_header:
                break
            seen_header = True
            continue
        if seen_header:
            seq_parts.append(line.strip())
    seq = "".join(seq_parts)
    if not seq:
        raise MSAAPIError("could not extract query sequence from A3M")
    return seq


def import_local_a3m_entries(
    *,
    entries: list[dict],
    provider: str = "colabfold_api",
    settings: dict | None = None,
    cache_root: Path,
    endpoint: str | None = None,
) -> dict:
    """Validate and import local A3M outputs (e.g. from GCP colabfold_search) into canonical cache."""
    if provider not in SERVICES:
        raise MSAAPIError("unsupported provider")
    if not isinstance(entries, list):
        raise MSAAPIError("entries must be a list")
    settings_dict = dict(settings or {})
    if provider == "colabfold_api" and settings_dict.get("pairing_mode", "unpaired") != "unpaired":
        raise MSAAPIError("local A3M import only supports unpaired pairing_mode")
    validate_settings(provider, settings_dict)
    service_url = resolve_service_url(provider, endpoint)
    root = _directory(cache_root, create=True)
    client = MSAClient()

    imported = 0
    already_cached = 0
    errors: list[str] = []

    for index, raw_entry in enumerate(entries):
        if not isinstance(raw_entry, dict):
            errors.append(f"entry[{index}]: must be an object")
            continue
        raw_source = raw_entry.get("source_name")
        source_name = (
            re.sub(r"[^A-Za-z0-9._:/-]", "_", str(raw_source).strip())[:128]
            if isinstance(raw_source, str) and raw_source.strip()
            else f"entry-{index}"
        )
        try:
            a3m_bytes = _clean_local_a3m_text(raw_entry.get("a3m_text"))
            if len(a3m_bytes) > MAX_BYTES:
                raise MSAAPIError("A3M exceeds size limit")
            raw_seq = raw_entry.get("sequence")
            if isinstance(raw_seq, str) and raw_seq.strip():
                sequence = "".join(raw_seq.split()).upper()
            else:
                sequence = _extract_first_a3m_sequence(a3m_bytes)
            single_settings = effective_settings(provider, settings_dict, [sequence])
            if single_settings.get("pairing_mode") != "unpaired":
                raise MSAAPIError("local A3M import only supports unpaired pairing_mode")
            validate_a3m(a3m_bytes, sequence)
            identity, digest = client._identity([sequence], provider, single_settings, endpoint=service_url)
            entry_dir = _directory(root / provider / digest, create=True)
            if (entry_dir / "manifest.json").exists():
                client._replay(entry_dir, identity, digest)
                already_cached += 1
                continue
            now = _now()
            _immutable_nosync(entry_dir / "chain-0-unpaired.a3m", a3m_bytes)
            stored_chain = {"name": "chain-0-unpaired.a3m", "sha256": _hash(a3m_bytes)}
            remote_id = f"local-import-{stored_chain['sha256'][:16]}"
            state = {
                "identity": identity,
                "request_digest": digest,
                "tickets": {
                    "unpaired": {
                        "phase": "complete",
                        "remote_id": remote_id,
                        "imported_at": now,
                        "source_kind": "local_import_v1",
                        "source_name": source_name,
                    }
                },
            }
            _atomic_nosync(entry_dir / "state.json", _json(state))
            native_record = {
                "kind": "local_import_v1",
                "role": "unpaired",
                "name": "chain-0-unpaired.a3m",
                "sha256": stored_chain["sha256"],
                "source_name": source_name,
            }
            provenance = {
                "adapter_revision": REVISION,
                "service": service_url,
                "provider": provider,
                "effective_settings": single_settings,
                "settings_digest": _hash(_json(single_settings)),
                "query_digest": _hash(_json([sequence])),
                "database_version": None,
                "tickets": state["tickets"],
                "retrieved_at": now,
                "native_artifacts": [native_record],
                "conversion": "local-a3m-import-v1",
                "live_qualification": "not_asserted",
            }
            manifest = {
                "identity": identity,
                "request_digest": digest,
                "artifacts": [{"chain_index": 0, "role": "unpaired", **stored_chain}],
                "provenance": provenance,
            }
            _immutable_nosync(entry_dir / "manifest.json", _json(manifest))
            client._replay(entry_dir, identity, digest)
            imported += 1
        except MSAAPIError as exc:
            errors.append(f"{source_name}: {exc}")

    return {"imported": imported, "already_cached": already_cached, "errors": errors}


def import_local_paired_a3m_entries(
    *,
    entries: list[dict],
    provider: str = "colabfold_api",
    settings: dict | None = None,
    cache_root: Path,
    endpoint: str | None = None,
) -> dict:
    """Validate and import local paired multi-chain A3M outputs into canonical cache."""
    if provider != "colabfold_api":
        raise MSAAPIError("paired local A3M import is only supported for colabfold_api")
    if not isinstance(entries, list):
        raise MSAAPIError("entries must be a list")
    settings_dict = dict(settings or {})
    settings_dict["pairing_mode"] = "paired"
    validate_settings(provider, settings_dict)
    service_url = resolve_service_url(provider, endpoint)
    root = _directory(cache_root, create=True)
    client = MSAClient()

    imported = 0
    already_cached = 0
    errors: list[str] = []

    for index, raw_entry in enumerate(entries):
        if not isinstance(raw_entry, dict):
            errors.append(f"entry[{index}]: must be an object")
            continue
        raw_source = raw_entry.get("source_name")
        source_name = (
            re.sub(r"[^A-Za-z0-9._:/-]", "_", str(raw_source).strip())[:128]
            if isinstance(raw_source, str) and raw_source.strip()
            else f"paired-entry-{index}"
        )
        try:
            raw_a3ms = raw_entry.get("a3m_texts")
            if not isinstance(raw_a3ms, list) or len(raw_a3ms) < 2:
                raise MSAAPIError("a3m_texts must be a list of >= 2 chain A3M strings")
            cleaned_a3ms: list[bytes] = []
            for raw_a3m in raw_a3ms:
                a3m_bytes = _clean_local_a3m_text(raw_a3m)
                if len(a3m_bytes) > MAX_BYTES:
                    raise MSAAPIError("paired chain A3M exceeds size limit")
                cleaned_a3ms.append(a3m_bytes)
            raw_seqs = raw_entry.get("sequences")
            if isinstance(raw_seqs, list) and len(raw_seqs) == len(cleaned_a3ms):
                sequences = ["".join(str(s).split()).upper() for s in raw_seqs]
            else:
                sequences = [_extract_first_a3m_sequence(b) for b in cleaned_a3ms]
            if len(set(sequences)) < 2:
                raise MSAAPIError("paired MSA import requires >= 2 distinct chain sequences")
            eff_settings = effective_settings(provider, settings_dict, sequences)
            if eff_settings.get("pairing_mode") != "paired":
                raise MSAAPIError("effective pairing_mode must be paired")
            row_counts = [validate_a3m(b, s) for b, s in zip(cleaned_a3ms, sequences)]
            if len(set(row_counts)) != 1:
                raise MSAAPIError(f"paired chain row count mismatch: {row_counts}")
            identity, digest = client._identity(sequences, provider, eff_settings, endpoint=service_url)
            entry_dir = _directory(root / provider / digest, create=True)
            if (entry_dir / "manifest.json").exists():
                client._replay(entry_dir, identity, digest)
                already_cached += 1
                continue
            now = _now()
            artifacts = []
            chain_records = []
            for ci, a3m_bytes in enumerate(cleaned_a3ms):
                fname = f"chain-{ci}-paired.a3m"
                _immutable_nosync(entry_dir / fname, a3m_bytes)
                h = _hash(a3m_bytes)
                artifacts.append({"chain_index": ci, "role": "paired", "name": fname, "sha256": h})
                chain_records.append({"chain_index": ci, "name": fname, "sha256": h})
            remote_id = f"local-import-paired-{digest[:16]}"
            state = {
                "identity": identity,
                "request_digest": digest,
                "tickets": {
                    "paired": {
                        "phase": "complete",
                        "remote_id": remote_id,
                        "imported_at": now,
                        "source_kind": "local_import_v1",
                        "source_name": source_name,
                    }
                },
            }
            _atomic_nosync(entry_dir / "state.json", _json(state))
            native_record = {
                "kind": "local_import_v1",
                "role": "paired",
                "chains": chain_records,
                "source_name": source_name,
            }
            provenance = {
                "adapter_revision": REVISION,
                "service": service_url,
                "provider": provider,
                "effective_settings": eff_settings,
                "settings_digest": _hash(_json(eff_settings)),
                "query_digest": _hash(_json(sequences)),
                "database_version": None,
                "tickets": state["tickets"],
                "retrieved_at": now,
                "native_artifacts": [native_record],
            }
            manifest = {
                "identity": identity,
                "request_digest": digest,
                "artifacts": artifacts,
                "provenance": provenance,
            }
            _atomic_nosync(entry_dir / "manifest.json", _json(manifest))
            imported += 1
        except MSAAPIError as exc:
            errors.append(f"{source_name}: {exc}")

    return {"imported": imported, "already_cached": already_cached, "errors": errors}


def prepare_msa(*, sequences: list[str], provider: str, settings: dict,
                cache_root: Path, credential_file: Path | None = None,
                cache_only: bool = False, endpoint: str | None = None) -> dict:
    """Prepare validated cached native MSAs; see module docstring for settings."""
    return MSAClient().prepare_msa(sequences=sequences, provider=provider, settings=settings,
                                 cache_root=cache_root, credential_file=credential_file,
                                 cache_only=cache_only, endpoint=endpoint)


def prepare_msa_batch(*, sequences: list[str], provider: str, settings: dict,
                      cache_root: Path, credential_file: Path | None = None,
                      endpoint: str | None = None, batch_size: int | None = None,
                      on_progress=None, cancel_event: threading.Event | None = None) -> dict:
    """Prefetch and cache validated native MSAs for arbitrary-size sequence batches."""
    return MSAClient().prepare_msa_batch(
        sequences=sequences,
        provider=provider,
        settings=settings,
        cache_root=cache_root,
        credential_file=credential_file,
        endpoint=endpoint,
        batch_size=batch_size,
        on_progress=on_progress,
        cancel_event=cancel_event,
    )
