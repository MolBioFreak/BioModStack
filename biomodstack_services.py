from __future__ import annotations

import json
import os
import shutil
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from textwrap import dedent

from biomodstack_runtime_profile import (
    DEFAULT_API_HOST_PORT,
    DEFAULT_ATOMWORKS_STUDIO_PORT,
    DEFAULT_CPU_POWER_PORT,
    DEFAULT_DEV_API_HOST_PORT,
    DEFAULT_DEV_WEB_HOST_PORT,
    DEFAULT_HOST_AGENT_PORT,
    DEFAULT_MOBILE_UPDATE_PUBLISHER_PORT,
    DEFAULT_DEVELOPMENT_WORKFLOW_ADAPTER_PORT,
    DEFAULT_PRODUCTION_WORKFLOW_ADAPTER_PORT,
    DEFAULT_STATS_API_PORT,
    DEFAULT_STATS_WEB_PORT,
    DEFAULT_WEB_HOST_PORT,
    apply_host_selectors,
    get_biomodstack_config_dir as runtime_profile_config_dir,
    install_profile_snapshot as runtime_profile_snapshot,
    load_install_profile,
    record_host_selectors,
    save_install_profile,
    validate_runtime_port_contract,
)

API_SERVICE = "biomodstack-api.service"
WORKER_SERVICE = "biomodstack-worker.service"
FRONTEND_SERVICE = "biomodstack-frontend.service"
TELEMETRY_SERVICE = "biomodstack-telemetry.service"
DEVELOPMENT_LANE = "development"
PRODUCTION_LANE = "production"
DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE = "biomodstack-development-workflow-adapter.service"
PRODUCTION_WORKFLOW_ADAPTER_SERVICE = "biomodstack-production-workflow-adapter.service"
DEV_WORKFLOW_ADAPTER_SERVICE = DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE
PROD_WORKFLOW_ADAPTER_SERVICE = PRODUCTION_WORKFLOW_ADAPTER_SERVICE
# Compatibility alias for code that refers to the stable/core adapter without
# selecting a lane. New service rendering always uses the explicit name.
WORKFLOW_ADAPTER_SERVICE = PRODUCTION_WORKFLOW_ADAPTER_SERVICE
WORKFLOW_PARENT_SLICE = "biomodstack.slice"
WORKFLOW_ROOT_SLICE = "biomodstack-workflows.slice"
DEVELOPMENT_WORKFLOW_SLICE = "biomodstack-workflows-development.slice"
PRODUCTION_WORKFLOW_SLICE = "biomodstack-workflows-production.slice"
TAILNET_GLOBAL_SERVICE = "biomodstack-tailnet-global.service"
MOBILE_UPDATE_PUBLISHER_SERVICE = "biomodstack-mobile-update-publisher.service"
ATOMWORKS_STUDIO_SERVICE = "biomodstack-atomworks-studio.service"
DEV_SYNC_TIMER = "biomodstack-dev-sync.timer"
MINKNOW_HOST_AGENT_SYSTEM_SERVICE = "bms-minknow-host-agent.service"
CORE_RUNTIME_SERVICE = "biomodstack-core-runtime.service"
TARGET_UNIT = "biomodstack.target"
DEV_TARGET_UNIT = "biomodstack-dev.target"
DEV_PROXY_IDENTITY_ENV_NAME = "development-project-proxy.env"

# Bounds are intentionally conservative for a large workstation.  Operators
# can override each value with the documented BMS_<COMPONENT>_<FIELD>
# environment variable without editing generated units.
SYSTEMD_RESOURCE_LIMITS: dict[str, tuple[str, dict[str, str]]] = {
    API_SERVICE: (
        "API",
        {"MemoryHigh": "12G", "MemoryMax": "16G", "TasksMax": "2048", "LimitNOFILE": "131072"},
    ),
    WORKER_SERVICE: (
        "WORKER",
        {"MemoryHigh": "8G", "MemoryMax": "12G", "TasksMax": "2048", "LimitNOFILE": "131072"},
    ),
    FRONTEND_SERVICE: (
        "FRONTEND",
        {"MemoryHigh": "2G", "MemoryMax": "4G", "TasksMax": "1024", "LimitNOFILE": "65536"},
    ),
    TELEMETRY_SERVICE: (
        "TELEMETRY",
        {"MemoryHigh": "256M", "MemoryMax": "512M", "TasksMax": "64", "LimitNOFILE": "4096"},
    ),
    MOBILE_UPDATE_PUBLISHER_SERVICE: (
        "MOBILE_UPDATE_PUBLISHER",
        {"MemoryHigh": "256M", "MemoryMax": "512M", "TasksMax": "128", "LimitNOFILE": "8192"},
    ),
    DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE: (
        "WORKFLOW_ADAPTER",
        {"MemoryHigh": "48G", "MemoryMax": "64G", "TasksMax": "8192", "LimitNOFILE": "262144"},
    ),
    PRODUCTION_WORKFLOW_ADAPTER_SERVICE: (
        "WORKFLOW_ADAPTER",
        {"MemoryHigh": "48G", "MemoryMax": "64G", "TasksMax": "8192", "LimitNOFILE": "262144"},
    ),
    CORE_RUNTIME_SERVICE: (
        "CORE_RUNTIME",
        {"MemoryHigh": "4G", "MemoryMax": "8G", "TasksMax": "1024", "LimitNOFILE": "131072"},
    ),
}
_SYSTEMD_MEMORY_LIMIT_RE = re.compile(r"^[1-9][0-9]*(?:\.[0-9]+)?[KMGTPE]$")
_SYSTEMD_COUNT_LIMIT_RE = re.compile(r"^[1-9][0-9]*$")

DEV_RUNTIME_MODE = "dev"
CONTAINER_RUNTIME_MODE = "container"
DEFAULT_RUNTIME_MODE = CONTAINER_RUNTIME_MODE
VALID_RUNTIME_MODES = {DEV_RUNTIME_MODE, CONTAINER_RUNTIME_MODE}

API_PORT = DEFAULT_API_HOST_PORT
DEV_API_PORT = DEFAULT_DEV_API_HOST_PORT
MOBILE_UPDATE_PUBLISHER_PORT = DEFAULT_MOBILE_UPDATE_PUBLISHER_PORT
FRONTEND_PORT = DEFAULT_DEV_WEB_HOST_PORT
STABLE_FRONTEND_PORT = DEFAULT_WEB_HOST_PORT
# Unqualified compatibility callers refer to the stable Production listener.
WORKFLOW_ADAPTER_PORT = DEFAULT_PRODUCTION_WORKFLOW_ADAPTER_PORT
DEVELOPMENT_WORKFLOW_ADAPTER_PORT = DEFAULT_DEVELOPMENT_WORKFLOW_ADAPTER_PORT
PRODUCTION_WORKFLOW_ADAPTER_PORT = DEFAULT_PRODUCTION_WORKFLOW_ADAPTER_PORT
CPU_POWER_PORT = DEFAULT_CPU_POWER_PORT
HOST_AGENT_PORT = DEFAULT_HOST_AGENT_PORT
ATOMWORKS_STUDIO_PORT = DEFAULT_ATOMWORKS_STUDIO_PORT
STATS_WEB_PORT = DEFAULT_STATS_WEB_PORT
STATS_API_PORT = DEFAULT_STATS_API_PORT
MOBILE_UPDATE_PUBLISHER_HEALTH_URL = f"http://127.0.0.1:{MOBILE_UPDATE_PUBLISHER_PORT}/health"
API_HEALTH_URL = f"http://127.0.0.1:{API_PORT}/api/health"
FRONTEND_URL = f"http://127.0.0.1:{STABLE_FRONTEND_PORT}/bms/"
DEVELOPMENT_WORKFLOW_ADAPTER_HEALTH_URL = f"http://127.0.0.1:{DEVELOPMENT_WORKFLOW_ADAPTER_PORT}/api/workflow-adapter/health"
PRODUCTION_WORKFLOW_ADAPTER_HEALTH_URL = f"http://127.0.0.1:{PRODUCTION_WORKFLOW_ADAPTER_PORT}/api/workflow-adapter/health"
WORKFLOW_ADAPTER_HEALTH_URL = PRODUCTION_WORKFLOW_ADAPTER_HEALTH_URL
DEFAULT_HTTP_WAIT_TIMEOUT_SECONDS = 30.0
DEV_HTTP_WAIT_TIMEOUT_SECONDS = 120.0
CONTAINER_HTTP_WAIT_TIMEOUT_SECONDS = 180.0

BROWSER_LAUNCH_SURFACE = "browser"
DESKTOP_LAUNCH_SURFACE = "desktop"
PANEL_LAUNCH_SURFACE = "panel"
NONE_LAUNCH_SURFACE = "none"
SUPPORTED_LAUNCH_SURFACES = (
    BROWSER_LAUNCH_SURFACE,
    DESKTOP_LAUNCH_SURFACE,
    PANEL_LAUNCH_SURFACE,
    NONE_LAUNCH_SURFACE,
)
DESKTOP_TAURI_BINARY_NAME = "biomodstack-desktop"
DESKTOP_TAURI_BUILD_COMMAND = "./start_ui.sh desktop-build"
DESKTOP_TAURI_SHELL = "tauri-v2"
DEFAULT_LAUNCH_PREFERENCES = {
    "default_surface": BROWSER_LAUNCH_SURFACE,
    "auto_open_hosted_web_on_start": True,
}

_STATE_HOME = Path(os.getenv("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))).expanduser().resolve()
_CONFIG_HOME = Path(os.getenv("XDG_CONFIG_HOME", str(Path.home() / ".config"))).expanduser().resolve()
LOG_DIR = _STATE_HOME / "biomodstack" / "logs"
MOBILE_UPDATE_PUBLISHER_ENV = _CONFIG_HOME / "biomodstack" / "mobile-update-publisher.env"
API_LOG = LOG_DIR / "api.log"
WORKER_LOG = LOG_DIR / "worker.log"
FRONTEND_LOG = LOG_DIR / "frontend.log"
TELEMETRY_LOG = LOG_DIR / "telemetry.log"
MOBILE_UPDATE_PUBLISHER_LOG = LOG_DIR / "mobile-update-publisher.log"
DEVELOPMENT_WORKFLOW_ADAPTER_LOG = LOG_DIR / "development-workflow-adapter.log"
PRODUCTION_WORKFLOW_ADAPTER_LOG = LOG_DIR / "production-workflow-adapter.log"
# Compatibility consumers use the production/core adapter identity by default.
WORKFLOW_ADAPTER_LOG = PRODUCTION_WORKFLOW_ADAPTER_LOG
CORE_RUNTIME_LOG = LOG_DIR / "core-runtime.log"
DEFAULT_LOG_MAX_BYTES = 10 * 1024 * 1024
DEFAULT_LOG_BACKUP_COUNT = 5
_LIFECYCLE_LOCK_FILENAME = "lifecycle.lock"
_lifecycle_lock_state = threading.local()


def _normalize_execution_lane(lane: str) -> str:
    normalized = str(lane or "").strip().lower()
    if normalized not in {DEVELOPMENT_LANE, PRODUCTION_LANE}:
        raise ServiceManagerError(
            f"Unknown workflow execution lane {lane!r}; expected development or production"
        )
    return normalized


def workflow_adapter_service_for_lane(lane: str) -> str:
    return (
        DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE
        if _normalize_execution_lane(lane) == DEVELOPMENT_LANE
        else PRODUCTION_WORKFLOW_ADAPTER_SERVICE
    )


def workflow_adapter_port_for_lane(lane: str) -> int:
    return (
        DEVELOPMENT_WORKFLOW_ADAPTER_PORT
        if _normalize_execution_lane(lane) == DEVELOPMENT_LANE
        else PRODUCTION_WORKFLOW_ADAPTER_PORT
    )


def workflow_adapter_url_for_lane(lane: str) -> str:
    return f"http://127.0.0.1:{workflow_adapter_port_for_lane(lane)}"


def workflow_adapter_health_url_for_lane(lane: str) -> str:
    return f"{workflow_adapter_url_for_lane(lane)}/api/workflow-adapter/health"


def workflow_adapter_log_for_lane(lane: str) -> Path:
    return (
        DEVELOPMENT_WORKFLOW_ADAPTER_LOG
        if _normalize_execution_lane(lane) == DEVELOPMENT_LANE
        else PRODUCTION_WORKFLOW_ADAPTER_LOG
    )


@contextmanager
def lifecycle_mutation_lock(project_root: Path | None = None):
    """Serialize mutating lifecycle operations across launcher processes."""
    depth = getattr(_lifecycle_lock_state, "depth", 0)
    if depth:
        _lifecycle_lock_state.depth = depth + 1
        try:
            yield
        finally:
            _lifecycle_lock_state.depth -= 1
        return

    import fcntl

    lock_path = get_biomodstack_config_dir() / _LIFECYCLE_LOCK_FILENAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        _lifecycle_lock_state.depth = 1
        try:
            yield
        finally:
            _lifecycle_lock_state.depth = 0
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def serialized_lifecycle_operation(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with lifecycle_mutation_lock(kwargs.get("project_root")):
            return function(*args, **kwargs)
    return wrapped


def runtime_log_max_bytes() -> int:
    raw = os.getenv("BMS_RUNTIME_LOG_MAX_BYTES")
    if raw is None:
        return DEFAULT_LOG_MAX_BYTES
    try:
        return max(1024 * 1024, int(raw))
    except ValueError:
        return DEFAULT_LOG_MAX_BYTES


def runtime_log_backup_count() -> int:
    raw = os.getenv("BMS_RUNTIME_LOG_BACKUP_COUNT")
    if raw is None:
        return DEFAULT_LOG_BACKUP_COUNT
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_LOG_BACKUP_COUNT


def rotate_log_file(path: Path, *, max_bytes: int | None = None, backup_count: int | None = None) -> bool:
    max_size = max_bytes if max_bytes is not None else runtime_log_max_bytes()
    backups = backup_count if backup_count is not None else runtime_log_backup_count()
    try:
        if not path.exists() or path.stat().st_size <= max_size:
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        oldest = path.with_name(f"{path.name}.{backups}")
        if oldest.exists():
            oldest.unlink()
        for index in range(backups - 1, 0, -1):
            current = path.with_name(f"{path.name}.{index}")
            if current.exists():
                current.replace(path.with_name(f"{path.name}.{index + 1}"))
        path.replace(path.with_name(f"{path.name}.1"))
        path.touch()
        return True
    except OSError:
        return False


def rotate_runtime_logs() -> None:
    for path in (
        API_LOG,
        WORKER_LOG,
        FRONTEND_LOG,
        DEVELOPMENT_WORKFLOW_ADAPTER_LOG,
        PRODUCTION_WORKFLOW_ADAPTER_LOG,
        TELEMETRY_LOG,
        MOBILE_UPDATE_PUBLISHER_LOG,
        CORE_RUNTIME_LOG,
    ):
        rotate_log_file(path)


def get_biomodstack_config_dir() -> Path:
    return runtime_profile_config_dir()


def get_launch_preferences_path() -> Path:
    return get_biomodstack_config_dir() / "launch_preferences.json"


def normalize_launch_preferences(raw: Mapping[str, object] | None) -> dict[str, object]:
    raw = raw or {}
    surface = str(raw.get("default_surface") or BROWSER_LAUNCH_SURFACE).strip().lower()
    if surface == "tauri":
        surface = DESKTOP_LAUNCH_SURFACE
    if surface not in SUPPORTED_LAUNCH_SURFACES:
        surface = BROWSER_LAUNCH_SURFACE
    return {
        "default_surface": surface,
        "auto_open_hosted_web_on_start": bool(raw.get("auto_open_hosted_web_on_start", True)),
    }


def load_launch_preferences() -> dict[str, object]:
    path = get_launch_preferences_path()
    if not path.exists():
        return DEFAULT_LAUNCH_PREFERENCES.copy()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return DEFAULT_LAUNCH_PREFERENCES.copy()
    if not isinstance(data, Mapping):
        return DEFAULT_LAUNCH_PREFERENCES.copy()
    return normalize_launch_preferences(data)


def install_profile_snapshot(profile: Mapping[str, object] | None = None, project_root: Path | None = None) -> dict[str, object]:
    return runtime_profile_snapshot(profile=profile, project_root=project_root)


def launcher_panel_available(project_root: Path | None = None) -> bool:
    root = (project_root or get_project_root()).resolve()
    return (root / "scripts" / "bms_launcher" / "window.py").is_file()


def find_desktop_tauri_binary(project_root: Path | None = None) -> Path | None:
    """Locate the native Tauri v2 desktop binary without hardcoded host paths."""
    root = (project_root or get_project_root()).resolve()
    candidates: list[Path] = []
    env_bin = os.getenv("BMS_DESKTOP_BIN", "").strip()
    if env_bin:
        candidates.append(Path(env_bin).expanduser())
    tauri_target = root / "platform" / "desktop-tauri" / "src-tauri" / "target"
    candidates.extend(
        (
            tauri_target / "release" / DESKTOP_TAURI_BINARY_NAME,
            tauri_target / "debug" / DESKTOP_TAURI_BINARY_NAME,
        )
    )
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.is_file() and os.access(resolved, os.X_OK):
            return resolved
    which_bin = shutil.which(DESKTOP_TAURI_BINARY_NAME)
    if which_bin:
        try:
            resolved = Path(which_bin).expanduser().resolve()
        except OSError:
            return None
        if resolved.is_file() and os.access(resolved, os.X_OK):
            return resolved
    return None


_DESKTOP_TAURI_SKIP_DIRS = frozenset({"target", "gen"})
_DESKTOP_TAURI_SOURCE_FILES = ("Cargo.toml", "Cargo.lock", "tauri.conf.json", "build.rs")
_DESKTOP_TAURI_SOURCE_DIRS = (
    ("fallback-dist",),
    ("src-tauri", "src"),
    ("src-tauri", "capabilities"),
    ("src-tauri", "icons"),
)


def desktop_tauri_source_mtime(project_root: Path) -> float | None:
    """Return newest mtime across Tauri desktop source files, skipping target/ and gen/."""
    tauri_root = Path(project_root).resolve() / "platform" / "desktop-tauri"
    src_tauri = tauri_root / "src-tauri"
    newest: float | None = None

    def _record(path: Path) -> None:
        nonlocal newest
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return
        if newest is None or mtime > newest:
            newest = mtime

    for filename in _DESKTOP_TAURI_SOURCE_FILES:
        candidate = src_tauri / filename
        if candidate.is_file():
            _record(candidate)

    for rel_parts in _DESKTOP_TAURI_SOURCE_DIRS:
        base_dir = tauri_root.joinpath(*rel_parts)
        if not base_dir.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base_dir):
            dirnames[:] = [name for name in dirnames if name not in _DESKTOP_TAURI_SKIP_DIRS]
            current_dir = Path(dirpath)
            for filename in filenames:
                _record(current_dir / filename)

    return newest


def desktop_app_status(project_root: Path | None = None) -> dict[str, object]:
    """Return availability, staleness, and build metadata for the native Tauri v2 desktop app."""
    root = (project_root or get_project_root()).resolve()
    binary = find_desktop_tauri_binary(project_root=root)
    binary_mtime: float | None = None
    if binary is not None:
        try:
            binary_mtime = binary.stat().st_mtime
        except OSError:
            binary_mtime = None
    newest_source_mtime = desktop_tauri_source_mtime(root)
    stale = bool(
        binary is not None
        and binary_mtime is not None
        and newest_source_mtime is not None
        and newest_source_mtime > binary_mtime + 1.0
    )
    return {
        "available": binary is not None,
        "binary_path": str(binary) if binary is not None else None,
        "build_command": DESKTOP_TAURI_BUILD_COMMAND,
        "shell": DESKTOP_TAURI_SHELL,
        "stale": stale,
        "binary_mtime": binary_mtime,
        "newest_source_mtime": newest_source_mtime,
    }


def launch_desktop_app(
    project_root: Path | None = None,
    *,
    runtime_mode: str | None = None,
    url: str | None = None,
) -> dict[str, object]:
    """Spawn the native Tauri v2 desktop app detached from the caller process."""
    root = (project_root or get_project_root()).resolve()
    binary = find_desktop_tauri_binary(project_root=root)
    if binary is None:
        raise FileNotFoundError(
            f"BioModStack desktop app binary ({DESKTOP_TAURI_BINARY_NAME}) is not built yet. "
            f"Build it with: {DESKTOP_TAURI_BUILD_COMMAND}"
        )

    raw_mode = str(runtime_mode).strip() if runtime_mode is not None else ""
    mode = resolve_runtime_mode(raw_mode) if raw_mode else None

    argv = [str(binary), "--bms-home", str(root)]
    if mode is not None:
        argv.extend(["--runtime", mode])
    clean_url = str(url).strip() if url else ""
    if clean_url:
        argv.extend(["--url", clean_url])

    env = os.environ.copy()
    env["BMS_HOME"] = str(root)
    if mode is not None:
        env["BMS_RUNTIME_MODE"] = mode

    proc = subprocess.Popen(
        argv,
        cwd=str(root),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return {
        "launched": True,
        "pid": proc.pid,
        "binary_path": str(binary),
        "runtime_mode": mode,
        "shell": DESKTOP_TAURI_SHELL,
    }


class ServiceManagerError(RuntimeError):
    """Raised when BioModStack service management fails."""


def development_proxy_identity_env_path() -> Path:
    return runtime_profile_config_dir() / DEV_PROXY_IDENTITY_ENV_NAME


def controller_hf_assets_env_path() -> Path:
    """Controller-only optional HF bulk asset delivery env file.

    Never attach this file to workflow adapter or worker-runner units.
    """
    return runtime_profile_config_dir() / "hf-assets.env"


def controller_vast_ai_env_path() -> Path:
    """Controller-only optional Vast.ai API credentials env file.

    Never attach this file to workflow adapter or worker-runner units.
    """
    return runtime_profile_config_dir() / "vast-ai.env"


def controller_gcp_env_path() -> Path:
    """Controller-only optional GCP Compute Engine credentials env file.

    Never attach this file to workflow adapter or worker-runner units.
    """
    return runtime_profile_config_dir() / "gcp.env"


def ensure_development_proxy_identity() -> Path:
    path = development_proxy_identity_env_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    if path.exists():
        values = {}
        original = path.read_text(encoding="utf-8")
        for line in original.splitlines():
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key] = value
        trusted = values.get("BMS_CM_TRUSTED_PROXY_SECRET", "")
        injected = values.get("BMS_DEV_API_PROXY_SECRET", "")
        if len(trusted) < 43 or injected != trusted:
            raise ServiceManagerError(
                f"Development Project proxy identity is invalid: {path}"
            )
        # EnvironmentFile wins over generated unit Environment directives.
        # Retire only the former candidate pins; retain proxy identity and inputs.
        retired = ("BMS_ONT_SLOW5TOOLS_IMAGE=", "BMS_ONT_SLOW5TOOLS_IMAGE_DIGEST=",
                   "BMS_ONT_BLOW5_CONVERSION_QUALIFIED=")
        retained = "".join(line for line in original.splitlines(keepends=True)
                           if not line.startswith(retired))
        if retained != original:
            path.write_text(retained, encoding="utf-8")
        path.chmod(0o600)
        return path

    token = secrets.token_urlsafe(48)
    content = (
        f"BMS_CM_TRUSTED_PROXY_SECRET={token}\n"
        f"BMS_DEV_API_PROXY_SECRET={token}\n"
    ).encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    return path


def render_systemd_resource_boundaries(service_name: str) -> str:
    try:
        component, defaults = SYSTEMD_RESOURCE_LIMITS[service_name]
    except KeyError as exc:
        raise ServiceManagerError(f"No resource-limit policy exists for {service_name}") from exc

    rendered: list[str] = []
    for directive, default in defaults.items():
        env_suffix = re.sub(r"(?<!^)(?=[A-Z])", "_", directive).upper()
        value = os.getenv(f"BMS_{component}_{env_suffix}", default).strip()
        matcher = _SYSTEMD_MEMORY_LIMIT_RE if directive.startswith("Memory") else _SYSTEMD_COUNT_LIMIT_RE
        if not matcher.fullmatch(value):
            raise ServiceManagerError(
                f"Invalid {directive} limit for {service_name}: {value!r}"
            )
        rendered.append(f"{directive}={value}")
    return "\n".join(rendered)


def get_project_root() -> Path:
    env = os.getenv("BMS_HOME")
    if env:
        return Path(os.path.expanduser(env)).resolve()
    return Path(__file__).resolve().parent


def get_user_systemd_dir(home: Path | None = None) -> Path:
    xdg_config_home = os.getenv("XDG_CONFIG_HOME")
    if xdg_config_home:
        return Path(xdg_config_home).expanduser().resolve() / "systemd" / "user"
    base_home = Path(home).expanduser().resolve() if home else Path.home().resolve()
    return base_home / ".config" / "systemd" / "user"


def installed_default_runtime_mode() -> str:
    """The installation's lane when nothing selects one explicitly.

    An install profile with ``core_runtime_mode: false`` has no Production
    container runtime; defaulting it to ``container`` sent unqualified restarts
    to storage that was never provisioned.
    """
    profile = load_install_profile()
    if profile.get("core_runtime_mode") is False:
        return DEV_RUNTIME_MODE
    return DEFAULT_RUNTIME_MODE


def resolve_runtime_mode(runtime_mode: str | None = None) -> str:
    mode = (runtime_mode or os.getenv("BMS_RUNTIME_MODE") or installed_default_runtime_mode()).strip().lower()
    if mode not in VALID_RUNTIME_MODES:
        raise ServiceManagerError(
            f"Unknown BioModStack runtime mode '{mode}'. Expected one of: {', '.join(sorted(VALID_RUNTIME_MODES))}"
        )
    return mode


def runtime_service_names(runtime_mode: str | None = None) -> tuple[str, ...]:
    mode = resolve_runtime_mode(runtime_mode)
    if mode == CONTAINER_RUNTIME_MODE:
        return (PRODUCTION_WORKFLOW_ADAPTER_SERVICE, CORE_RUNTIME_SERVICE)
    return (DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE, API_SERVICE, WORKER_SERVICE, FRONTEND_SERVICE)


def runtime_target_unit(runtime_mode: str | None = None) -> str:
    mode = resolve_runtime_mode(runtime_mode)
    return TARGET_UNIT if mode == CONTAINER_RUNTIME_MODE else DEV_TARGET_UNIT


def all_runtime_service_names() -> tuple[str, ...]:
    return (
        API_SERVICE,
        WORKER_SERVICE,
        FRONTEND_SERVICE,
        TELEMETRY_SERVICE,
        DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE,
        PRODUCTION_WORKFLOW_ADAPTER_SERVICE,
        CORE_RUNTIME_SERVICE,
    )


def incompatible_runtime_service_names(runtime_mode: str | None = None) -> tuple[str, ...]:
    mode = resolve_runtime_mode(runtime_mode)
    if mode == CONTAINER_RUNTIME_MODE:
        return ()
    return ()


def _resolved_profile_int(project_root: Path | None, key: str, default: int) -> int:
    try:
        snapshot = install_profile_snapshot(project_root=(project_root or get_project_root()).resolve())
    except Exception:
        snapshot = {}
    if isinstance(snapshot, Mapping):
        resolved = snapshot.get("resolved", {})
        if isinstance(resolved, Mapping):
            try:
                return int(resolved.get(key) or default)
            except (TypeError, ValueError):
                return default
    return default


def runtime_frontend_port(runtime_mode: str | None = None, project_root: Path | None = None) -> int:
    mode = resolve_runtime_mode(runtime_mode)
    if mode == DEV_RUNTIME_MODE:
        return _resolved_profile_int(project_root, "dev_web_host_port", FRONTEND_PORT)
    return _resolved_profile_int(project_root, "web_host_port", STABLE_FRONTEND_PORT)


def runtime_frontend_origin(runtime_mode: str | None = None, project_root: Path | None = None) -> str:
    return f"http://127.0.0.1:{runtime_frontend_port(runtime_mode, project_root)}"


def runtime_router_basename(runtime_mode: str | None = None) -> str:
    mode = resolve_runtime_mode(runtime_mode)
    return "/bms/" if mode == CONTAINER_RUNTIME_MODE else "/"


def runtime_frontend_url(runtime_mode: str | None = None, project_root: Path | None = None) -> str:
    origin = runtime_frontend_origin(runtime_mode, project_root)
    basename = runtime_router_basename(runtime_mode)
    if basename == "/":
        return f"{origin}/"
    return f"{origin}{basename}"


def runtime_api_port(runtime_mode: str | None = None, project_root: Path | None = None) -> int:
    mode = resolve_runtime_mode(runtime_mode)
    if mode == DEV_RUNTIME_MODE:
        return _resolved_profile_int(project_root, "dev_api_host_port", DEV_API_PORT)
    # docker/api.Dockerfile binds the stable image to the registry port; keeping this
    # immutable prevents a profile/UI URL from drifting away from the listener.
    return API_PORT


def runtime_api_url(runtime_mode: str | None = None, project_root: Path | None = None) -> str:
    return f"http://127.0.0.1:{runtime_api_port(runtime_mode, project_root)}"


def runtime_api_health_url(runtime_mode: str | None = None, project_root: Path | None = None) -> str:
    return f"{runtime_api_url(runtime_mode, project_root)}/api/health"


def _coerce_host_port(value: int | str | None, *, label: str) -> int | None:
    if value is None or value == "":
        return None
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise ServiceManagerError(f"{label} must be an integer TCP port") from exc
    if not 1 <= port <= 65535:
        raise ServiceManagerError(f"{label} must be between 1 and 65535")
    return port


def _runtime_port_settings_from_resolved(resolved: Mapping[str, object], project_root: Path | None = None) -> dict[str, object]:
    dev_api_port = _coerce_host_port(resolved.get("dev_api_host_port"), label="dev_api_host_port") or DEV_API_PORT
    dev_port = _coerce_host_port(resolved.get("dev_web_host_port"), label="dev_web_host_port") or FRONTEND_PORT
    prod_port = _coerce_host_port(resolved.get("web_host_port"), label="prod_web_host_port") or STABLE_FRONTEND_PORT
    return {
        "dev_api_host_port": dev_api_port,
        "prod_api_host_port": runtime_api_port(CONTAINER_RUNTIME_MODE, project_root=project_root),
        "dev_web_host_port": dev_port,
        "prod_web_host_port": prod_port,
        "dev_api_url": runtime_api_url(DEV_RUNTIME_MODE, project_root=project_root),
        "prod_api_url": runtime_api_url(CONTAINER_RUNTIME_MODE, project_root=project_root),
        "dev_url": runtime_frontend_url(DEV_RUNTIME_MODE, project_root=project_root),
        "prod_url": runtime_frontend_url(CONTAINER_RUNTIME_MODE, project_root=project_root),
    }


def _assert_runtime_port_contract(resolved: Mapping[str, object]) -> None:
    try:
        validate_runtime_port_contract(resolved)
    except ValueError as exc:
        raise ServiceManagerError(str(exc)) from exc


def runtime_port_settings(project_root: Path | None = None) -> dict[str, object]:
    root = (project_root or get_project_root()).resolve()
    snapshot = install_profile_snapshot(project_root=root)
    resolved = snapshot.get("resolved", {}) if isinstance(snapshot, Mapping) else {}
    if not isinstance(resolved, Mapping):
        resolved = {}
    _assert_runtime_port_contract(resolved)
    return _runtime_port_settings_from_resolved(resolved, project_root=root)


def save_runtime_port_settings(
    dev_api_host_port: int | str | None = None,
    dev_web_host_port: int | str | None = None,
    prod_web_host_port: int | str | None = None,
    project_root: Path | None = None,
) -> dict[str, object]:
    dev_api_port = _coerce_host_port(dev_api_host_port, label="dev_api_host_port")
    dev_port = _coerce_host_port(dev_web_host_port, label="dev_web_host_port")
    prod_port = _coerce_host_port(prod_web_host_port, label="prod_web_host_port")
    payload = dict(load_install_profile())
    if dev_api_port is not None:
        payload["dev_api_host_port"] = dev_api_port
    if dev_port is not None:
        payload["dev_web_host_port"] = dev_port
    if prod_port is not None:
        payload["web_host_port"] = prod_port
    root = (project_root or get_project_root()).resolve()
    saved_profile = save_install_profile(payload, project_root=root)
    snapshot = install_profile_snapshot(profile=saved_profile, project_root=root)
    resolved = snapshot.get("resolved", {}) if isinstance(snapshot, Mapping) else {}
    if not isinstance(resolved, Mapping):
        resolved = {}
    return _runtime_port_settings_from_resolved(resolved, project_root=root)


def runtime_log_descriptors(runtime_mode: str | None = None) -> list[dict[str, str]]:
    mode = resolve_runtime_mode(runtime_mode)
    if mode == CONTAINER_RUNTIME_MODE:
        return [
            {"id": "api", "label": "API backend log", "path": "docker:biomodstack-api", "fallback_path": str(API_LOG)},
            {"id": "worker", "label": "Background worker log", "path": "docker:biomodstack-worker", "fallback_path": str(WORKER_LOG)},
            {"id": "frontend", "label": "Frontend/web log", "path": "docker:biomodstack-web", "fallback_path": str(FRONTEND_LOG)},
            {
                "id": "workflow-adapter",
                "label": "Production workflow adapter log",
                "path": str(PRODUCTION_WORKFLOW_ADAPTER_LOG),
            },
            {"id": "core-runtime", "label": "Container runtime log", "path": str(CORE_RUNTIME_LOG)},
        ]
    return [
        {
            "id": "workflow-adapter",
            "label": "Development workflow adapter log",
            "path": str(DEVELOPMENT_WORKFLOW_ADAPTER_LOG),
        },
        {"id": "api", "label": "API backend log", "path": str(API_LOG)},
        {"id": "worker", "label": "Background worker log", "path": str(WORKER_LOG)},
        {"id": "frontend", "label": "Frontend/web log", "path": str(FRONTEND_LOG)},
    ]


def all_runtime_log_descriptors() -> list[dict[str, str]]:
    """Return all eight canonical service wrapper log descriptors."""
    return [
        {"id": "api", "label": "API Backend (api.log)", "path": str(API_LOG)},
        {"id": "worker", "label": "Background Worker (worker.log)", "path": str(WORKER_LOG)},
        {"id": "frontend", "label": "Frontend / Vite (frontend.log)", "path": str(FRONTEND_LOG)},
        {
            "id": "dev-workflow-adapter",
            "label": "Dev Workflow Adapter (development-workflow-adapter.log)",
            "path": str(DEVELOPMENT_WORKFLOW_ADAPTER_LOG),
        },
        {
            "id": "prod-workflow-adapter",
            "label": "Prod Workflow Adapter (production-workflow-adapter.log)",
            "path": str(PRODUCTION_WORKFLOW_ADAPTER_LOG),
        },
        {"id": "telemetry", "label": "Telemetry Collector (telemetry.log)", "path": str(TELEMETRY_LOG)},
        {
            "id": "mobile-publisher",
            "label": "Mobile Update Publisher (mobile-update-publisher.log)",
            "path": str(MOBILE_UPDATE_PUBLISHER_LOG),
        },
        {"id": "core-runtime", "label": "Production Core Runtime (core-runtime.log)", "path": str(CORE_RUNTIME_LOG)},
    ]


def runtime_service_descriptors(project_root: Path | None = None, runtime_mode: str | None = None) -> list[dict[str, object]]:
    root = (project_root or get_project_root()).resolve()
    return [
        {"name": service_name, "active": service_is_active(service_name, root)}
        for service_name in runtime_service_names(runtime_mode)
    ]


def _runtime_listener_specs(
    project_root: Path | None = None,
    runtime_mode: str | None = None,
) -> tuple[dict[str, object], ...]:
    root = (project_root or get_project_root()).resolve()
    mode = resolve_runtime_mode(runtime_mode)
    if mode == DEV_RUNTIME_MODE:
        return (
            {
                "id": "workflow-adapter",
                "port": DEVELOPMENT_WORKFLOW_ADAPTER_PORT,
                "owner_kind": "development-workflow-adapter",
            },
            {"id": "api", "port": runtime_api_port(mode, project_root=root), "owner_kind": "dev-api"},
            {"id": "frontend", "port": runtime_frontend_port(mode, project_root=root), "owner_kind": "dev-frontend"},
        )
    return (
        {
            "id": "workflow-adapter",
            "port": PRODUCTION_WORKFLOW_ADAPTER_PORT,
            "owner_kind": "production-workflow-adapter",
        },
        {"id": "api", "port": runtime_api_port(mode, project_root=root), "owner_kind": "api"},
        {"id": "frontend", "port": runtime_frontend_port(mode, project_root=root), "owner_kind": "frontend"},
        {"id": "cpu-power", "port": CPU_POWER_PORT, "owner_kind": "cpu-power"},
        {"id": "host-agent", "port": HOST_AGENT_PORT, "owner_kind": "host-agent"},
    )


def pid_is_host_minknow_agent(pid: int) -> bool:
    """Return True when pid is the host systemd MinKNOW bridge on port 18798."""
    try:
        cgroup = read_pid_cgroup(pid)
        cmdline = read_pid_cmdline(pid)
    except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
        return False
    return MINKNOW_HOST_AGENT_SYSTEM_SERVICE in cgroup and "bms_host_agent.py" in cmdline


def _listener_matches_expected_owner(
    pid: int,
    owner_kind: str,
    project_root: Path,
) -> tuple[bool, str, list[int]]:
    if owner_kind in {"api", "frontend", "cpu-power", "host-agent"}:
        if pid_is_biomodstack_runtime_container(pid, owner_kind, project_root):
            return True, f"managed-container-{owner_kind}", []
        if owner_kind == "host-agent" and pid_is_host_minknow_agent(pid):
            return True, "host-systemd-minknow-agent", []
        return False, "foreign", []
    if owner_kind in {"development-workflow-adapter", "production-workflow-adapter"}:
        lane = (
            DEVELOPMENT_LANE
            if owner_kind == "development-workflow-adapter"
            else PRODUCTION_LANE
        )
        matcher = lambda cmdline, cwd, root: is_biomodstack_workflow_adapter_process(  # noqa: E731
            cmdline, cwd, root, lane=lane
        )
        chain = matching_process_chain(pid, matcher, project_root)
        return bool(chain), f"managed-{lane}-workflow-adapter" if chain else "foreign", chain
    if owner_kind == "dev-api":
        chain = matching_process_chain(pid, is_biomodstack_api_process, project_root)
        return bool(chain), "managed-dev-api" if chain else "foreign", chain
    if owner_kind == "dev-frontend":
        chain = matching_process_chain(pid, is_biomodstack_frontend_process, project_root)
        return bool(chain), "managed-dev-frontend" if chain else "foreign", chain
    raise ValueError(f"Unknown listener owner kind: {owner_kind}")


def _managed_compose_service_for_owner_kind(owner_kind: str) -> str | None:
    return {
        "api": "bms-api",
        "frontend": "bms-web",
        "cpu-power": "bms-cpu-power",
        "host-agent": "bms-host-agent",
    }.get(owner_kind)


def runtime_listener_ownership(
    component: str,
    port: int,
    owner_kind: str,
    project_root: Path | None = None,
) -> dict[str, object]:
    root = (project_root or get_project_root()).resolve()
    pids = listener_pids(port)
    listeners: list[dict[str, object]] = []
    ok = True
    for pid in pids:
        matches, owner, matched_chain = _listener_matches_expected_owner(pid, owner_kind, root)
        ok = ok and matches
        try:
            cmdline = read_pid_cmdline(pid)
        except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
            cmdline = ""
        listeners.append(
            {
                "pid": pid,
                "owner": owner,
                "matched_chain": matched_chain,
                "command": cmdline or "(cmdline unavailable)",
            }
        )
    if not pids:
        managed_service = _managed_compose_service_for_owner_kind(owner_kind)
        if managed_service and docker_compose_service_is_running(managed_service, root):
            return {
                "component": component,
                "port": port,
                "checked": True,
                "ok": True,
                "status": "ok",
                "listeners": [
                    {
                        "pid": None,
                        "owner": f"managed-container-{owner_kind}",
                        "matched_chain": [],
                        "command": f"docker compose service {managed_service} (listener PID hidden)",
                    }
                ],
            }
        return {
            "component": component,
            "port": port,
            "checked": True,
            "ok": None,
            "status": "no-listener",
            "listeners": [],
        }
    return {
        "component": component,
        "port": port,
        "checked": True,
        "ok": ok,
        "status": "ok" if ok else "wrong-owner",
        "listeners": listeners,
    }


def runtime_listener_preflight(
    project_root: Path | None = None,
    runtime_mode: str | None = None,
) -> dict[str, object]:
    root = (project_root or get_project_root()).resolve()
    mode = resolve_runtime_mode(runtime_mode)
    components = {
        str(spec["id"]): runtime_listener_ownership(
            str(spec["id"]), int(spec["port"]), str(spec["owner_kind"]), root
        )
        for spec in _runtime_listener_specs(root, mode)
    }
    conflicts = [component for component, result in components.items() if result.get("ok") is False]
    return {
        "runtime_mode": mode,
        "checked": True,
        "ok": not conflicts,
        "status": "ok" if not conflicts else "blocked",
        "conflicts": conflicts,
        "components": components,
    }


def production_core_listener_preflight(
    project_root: Path | None = None,
) -> dict[str, object]:
    """Validate only Production-owned container listeners.

    The workflow adapter is the independent Tailnet selector control plane and
    may be owned by canonical Development while Production is built or
    restarted. It must therefore never participate in Production core-runtime
    ownership or rollback.
    """
    result = runtime_listener_preflight(project_root, CONTAINER_RUNTIME_MODE)
    raw_components = result.get("components", {})
    components = (
        {
            component: entry
            for component, entry in raw_components.items()
            if component != "workflow-adapter"
        }
        if isinstance(raw_components, Mapping)
        else {}
    )
    conflicts = [
        component
        for component, entry in components.items()
        if isinstance(entry, Mapping) and entry.get("ok") is False
    ]
    return {
        **result,
        "ok": not conflicts,
        "status": "ok" if not conflicts else "blocked",
        "conflicts": conflicts,
        "components": components,
    }


def assert_production_core_listener_preflight(
    project_root: Path | None = None,
) -> dict[str, object]:
    result = production_core_listener_preflight(project_root)
    if not result["ok"]:
        raw_components = result.get("components", {})
        components = raw_components if isinstance(raw_components, Mapping) else {}
        details = "; ".join(
            f"{component} port {entry['port']}: {entry['listeners']}"
            for component, entry in components.items()
            if isinstance(entry, Mapping) and entry.get("ok") is False
        )
        raise ServiceManagerError(
            f"Production core launch blocked by listener ownership conflict: {details}"
        )
    return result



def assert_runtime_listener_preflight(
    project_root: Path | None = None,
    runtime_mode: str | None = None,
) -> dict[str, object]:
    result = runtime_listener_preflight(project_root=project_root, runtime_mode=runtime_mode)
    if not result["ok"]:
        details = "; ".join(
            f"{component} port {entry['port']}: {entry['listeners']}"
            for component, entry in result["components"].items()
            if entry.get("ok") is False
        )
        raise ServiceManagerError(f"Runtime launch blocked by listener ownership conflict: {details}")
    return result


def runtime_api_listener_ownership(project_root: Path | None = None, runtime_mode: str | None = None) -> dict[str, object]:
    root = (project_root or get_project_root()).resolve()
    mode = resolve_runtime_mode(runtime_mode)
    api_port = runtime_api_port(mode, project_root=root)
    owner_kind = "api" if mode == CONTAINER_RUNTIME_MODE else "dev-api"
    result = runtime_listener_ownership("api", api_port, owner_kind, root)
    # Preserve the legacy owner label for callers that distinguish a stale dev
    # API from an arbitrary foreign process on the stable port.
    if mode == CONTAINER_RUNTIME_MODE:
        for listener in result["listeners"]:
            if listener["owner"] == "foreign":
                chain = matching_process_chain(int(listener["pid"]), is_biomodstack_api_process, root)
                if chain:
                    listener["owner"] = "legacy-dev-api"
                    listener["matched_chain"] = chain
    return result


def _system_service_is_active(service_name: str) -> bool:
    try:
        result = subprocess.run(
            ["systemctl", "is-active", "--quiet", service_name],
            check=False,
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        return result.returncode == 0
    except Exception:
        return False


def _user_unit_is_enabled(unit_name: str, project_root: Path | None = None) -> bool:
    try:
        result = run_systemctl("is-enabled", unit_name, check=False, project_root=project_root)
        return result.returncode == 0
    except Exception:
        return False


def _companion_services_status(project_root: Path) -> dict[str, dict[str, object]]:
    stats_api_ready = url_is_ready(f"http://127.0.0.1:{STATS_API_PORT}/health/live", timeout_seconds=0.35)
    stats_web_ready = url_is_ready(f"http://127.0.0.1:{STATS_WEB_PORT}/stats/", timeout_seconds=0.35)
    studio_active = service_is_active(ATOMWORKS_STUDIO_SERVICE, project_root=project_root)
    mobile_active = service_is_active(MOBILE_UPDATE_PUBLISHER_SERVICE, project_root=project_root)
    minknow_active = _system_service_is_active(MINKNOW_HOST_AGENT_SYSTEM_SERVICE)
    return {
        "stats-toolkit": {
            "id": "stats-toolkit",
            "label": "Stats Toolkit",
            "active": bool(stats_api_ready or stats_web_ready),
            "ready": bool(stats_api_ready and stats_web_ready),
            "port": f":{STATS_WEB_PORT} / :{STATS_API_PORT}",
            "url": f"http://127.0.0.1:{STATS_WEB_PORT}/stats/",
            "optional": True,
        },
        "atomworks-studio": {
            "id": "atomworks-studio",
            "label": "AtomWorks Studio",
            "active": bool(studio_active),
            "ready": bool(studio_active),
            "port": f":{ATOMWORKS_STUDIO_PORT}",
            "unit": ATOMWORKS_STUDIO_SERVICE,
            "optional": True,
        },
        "mobile-publisher": {
            "id": "mobile-publisher",
            "label": "Mobile Publisher",
            "active": bool(mobile_active),
            "ready": bool(mobile_active),
            "port": f":{MOBILE_UPDATE_PUBLISHER_PORT}",
            "unit": MOBILE_UPDATE_PUBLISHER_SERVICE,
            "log_id": "mobile-publisher",
            "optional": True,
        },
        "minknow-host-agent": {
            "id": "minknow-host-agent",
            "label": "MinKNOW Host Agent",
            "active": bool(minknow_active),
            "ready": bool(minknow_active),
            "port": f":{HOST_AGENT_PORT}",
            "unit": MINKNOW_HOST_AGENT_SYSTEM_SERVICE,
            "optional": True,
        },
    }


def _dev_auto_deploy_status(project_root: Path) -> dict[str, object]:
    timer_active = service_is_active(DEV_SYNC_TIMER, project_root=project_root)
    enabled = _user_unit_is_enabled(DEV_SYNC_TIMER, project_root=project_root)
    state_home = Path(os.getenv("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))).expanduser().resolve()
    control_path = state_home / "biomodstack" / "dev-sync-control.json"
    paused = False
    if control_path.is_file():
        try:
            payload = json.loads(control_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("deployment_paused"), bool):
                paused = payload["deployment_paused"]
        except (OSError, json.JSONDecodeError):
            pass
    return {
        "timer": DEV_SYNC_TIMER,
        "timer_active": bool(timer_active),
        "paused": bool(paused),
        "active": bool(timer_active and not paused),
        "enabled": bool(enabled),
    }


def _fast_tailnet_summary(project_root: Path) -> dict[str, object]:
    try:
        import biomodstack_tailnet

        return biomodstack_tailnet.fast_tailnet_route_summary(project_root=project_root)
    except Exception:
        return {
            "available": False,
            "selected_environment": "local",
            "tailnet_origin": None,
            "serve_root_proxy": None,
        }


def _worker_component_status(
    mode: str,
    services: list[dict[str, object]],
    project_root: Path,
) -> dict[str, object]:
    if mode == CONTAINER_RUNTIME_MODE:
        active = docker_compose_service_is_running("bms-worker", project_root)
        return {
            "id": "worker",
            "unit": "bms-worker",
            "active": bool(active),
            "ready": bool(active),
            "state": "ready" if active else "inactive",
            "log_ref": "docker:biomodstack-worker",
            "log_id": "worker",
        }
    active = any(
        item.get("name") == WORKER_SERVICE and bool(item.get("active"))
        for item in services
    )
    return {
        "id": "worker",
        "unit": WORKER_SERVICE,
        "active": bool(active),
        "ready": bool(active),
        "state": "ready" if active else "inactive",
        "log_ref": str(WORKER_LOG),
        "log_id": "worker",
    }


def runtime_descriptor(project_root: Path | None = None, runtime_mode: str | None = None) -> dict[str, object]:
    root = (project_root or get_project_root()).resolve()
    mode = resolve_runtime_mode(runtime_mode)
    frontend_url = runtime_frontend_url(mode, project_root=root)
    services = runtime_service_descriptors(root, mode)
    telemetry_active = service_is_active(TELEMETRY_SERVICE, project_root=root)
    install_profile = install_profile_snapshot(project_root=root)
    if not isinstance(install_profile, Mapping):
        install_profile = {}
    resolved_paths = install_profile.get("resolved", {})
    if not isinstance(resolved_paths, Mapping):
        resolved_paths = {}
    listener_preflight = runtime_listener_preflight(root, mode)
    raw_listener_components = listener_preflight.get("components", {})
    listener_components: dict[str, object] = (
        dict(raw_listener_components) if isinstance(raw_listener_components, Mapping) else {}
    )
    api_ownership = runtime_api_listener_ownership(root, mode)
    listener_components["api"] = api_ownership
    listener_conflicts = [
        component
        for component, ownership in listener_components.items()
        if isinstance(ownership, Mapping) and ownership.get("ok") is False
    ]
    listener_preflight = {
        **listener_preflight,
        "ok": not listener_conflicts,
        "status": "ok" if not listener_conflicts else "blocked",
        "conflicts": listener_conflicts,
        "components": listener_components,
    }

    def component_readiness(
        component: str,
        *,
        required: bool,
        http_ready: bool | None = None,
    ) -> dict[str, object]:
        ownership = listener_components.get(component)
        ownership_record = ownership if isinstance(ownership, Mapping) else {}
        owner_ready = ownership_record.get("ok") is True
        ready = owner_ready and (http_ready is not False)
        ownership_status = str(ownership_record.get("status", "unknown"))
        if ready:
            state = "ready"
            diagnostic = None
        elif ownership_status == "wrong-owner":
            state = "wrong-owner"
            diagnostic = {"code": "wrong-owner", "summary": f"Port owner for {component} is not managed by this runtime."}
        elif ownership_status == "no-listener":
            state = "inactive"
            diagnostic = {"code": "no-listener", "summary": f"No listener is present for {component}."}
        elif http_ready is False:
            state = "unreachable"
            diagnostic = {"code": "http-unreachable", "summary": f"The {component} health endpoint did not return HTTP 200."}
        else:
            state = "unknown"
            diagnostic = {"code": "unknown", "summary": f"Readiness for {component} could not be verified."}
        log_refs = {
            "api": "docker:biomodstack-api" if mode == CONTAINER_RUNTIME_MODE else str(API_LOG),
            "frontend": "docker:biomodstack-web" if mode == CONTAINER_RUNTIME_MODE else str(FRONTEND_LOG),
            "workflow-adapter": str(
                DEVELOPMENT_WORKFLOW_ADAPTER_LOG
                if mode == DEV_RUNTIME_MODE
                else PRODUCTION_WORKFLOW_ADAPTER_LOG
            ),
            "cpu-power": str(CORE_RUNTIME_LOG),
            "host-agent": str(CORE_RUNTIME_LOG),
        }
        return {
            "id": component,
            "required": required,
            "ready": ready,
            "active": owner_ready,
            "http_ready": http_ready,
            "owner_verified": owner_ready,
            "owner_ready": owner_ready,
            "state": state,
            "diagnostic": diagnostic,
            "log_ref": log_refs.get(component),
            "ownership_status": ownership_status,
            "port": ownership_record.get("port"),
            "listeners": list(ownership_record.get("listeners", []))
            if isinstance(ownership_record.get("listeners", []), list)
            else [],
        }

    api_http_ready = url_is_ready(runtime_api_health_url(mode, project_root=root))
    frontend_http_ready = url_is_ready(frontend_url)
    readiness: dict[str, dict[str, object]] = {
        "api": component_readiness("api", required=True, http_ready=api_http_ready),
        "frontend": component_readiness("frontend", required=True, http_ready=frontend_http_ready),
    }
    if mode == CONTAINER_RUNTIME_MODE:
        adapter_http_ready = url_is_ready(
            workflow_adapter_health_url_for_lane(PRODUCTION_LANE)
        )
        readiness = {
            "workflow-adapter": component_readiness(
                "workflow-adapter",
                required=True,
                http_ready=adapter_http_ready,
            ),
            **readiness,
            "cpu-power": component_readiness("cpu-power", required=False),
            "host-agent": component_readiness("host-agent", required=False),
        }
    health = {
        "api_ready": readiness["api"]["ready"],
        "frontend_ready": readiness["frontend"]["ready"],
    }
    if mode == DEV_RUNTIME_MODE:
        adapter_http_ready = url_is_ready(
            workflow_adapter_health_url_for_lane(DEVELOPMENT_LANE)
        )
        readiness = {
            "workflow-adapter": component_readiness(
                "workflow-adapter",
                required=True,
                http_ready=adapter_http_ready,
            ),
            **readiness,
        }
        health = {
            "adapter_ready": readiness["workflow-adapter"]["ready"],
            **health,
        }
    if mode == CONTAINER_RUNTIME_MODE:
        health = {
            "adapter_ready": readiness["workflow-adapter"]["ready"],
            **health,
        }
    runtime_ready = telemetry_active and all(
        bool(component["ready"])
        for component in readiness.values()
        if component["required"]
    )
    return {
        "runtime_mode": mode,
        "runtime_active": telemetry_active and all(bool(service["active"]) for service in services),
        "telemetry_active": telemetry_active,
        "runtime_ready": runtime_ready,
        "runtime_manager": "systemd-user",
        "api_url": runtime_api_url(mode, project_root=root),
        "frontend_origin": runtime_frontend_origin(mode, project_root=root),
        "frontend_url": frontend_url,
        "browser_url": frontend_url,
        "router_basename": runtime_router_basename(mode),
        "supported_launch_surfaces": list(SUPPORTED_LAUNCH_SURFACES),
        "launch_preferences": load_launch_preferences(),
        "health": health,
        "components": readiness,
        "component_readiness": readiness,
        "runtime_ownership": dict(listener_components),
        "listener_preflight": listener_preflight,
        "services": services,
        "worker_status": _worker_component_status(mode, services, root),
        "companion_services": _companion_services_status(root),
        "tailnet_summary": _fast_tailnet_summary(root),
        "dev_auto_deploy": _dev_auto_deploy_status(root),
        "logs": runtime_log_descriptors(mode),
        "all_logs": all_runtime_log_descriptors(),
        "install_profile": dict(install_profile),
        "paths": dict(resolved_paths),
        "launcher_panel_available": bool(launcher_panel_available(project_root=root)),
        "desktop_app": desktop_app_status(project_root=root),
        "capabilities": {
            "open_in_browser": True,
            "restart_all": True,
            "start_api": True,
            "stop_api": True,
            "restart_api": True,
            "stop_all": True,
            "runtime_api": True,
            "install_profile_api": True,
        },
    }


def run_core_runtime_script(
    *args: str,
    check: bool = True,
    capture_output: bool = True,
    project_root: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    root = (project_root or get_project_root()).resolve()
    env = os.environ.copy()
    env.setdefault("BMS_HOME", str(root))
    env.setdefault("BMS_RUNTIME_MODE", CONTAINER_RUNTIME_MODE)
    script = root / "scripts" / "run_biomodstack_core_runtime.sh"
    return subprocess.run(
        [str(script), *args],
        check=check,
        capture_output=capture_output,
        text=True,
        env=env,
    )


def url_is_ready(url: str, timeout_seconds: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout_seconds) as response:
            return response.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def git_build_identity(project_root: Path) -> dict[str, str]:
    """Return immutable build metadata for the exact Git checkout."""
    root = project_root.resolve()

    def git_value(*args: str) -> str:
        try:
            completed = subprocess.run(
                ["git", "-C", str(root), *args],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (FileNotFoundError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
            return ""
        return completed.stdout.strip()

    revision = git_value("rev-parse", "HEAD").lower()
    if re.fullmatch(r"[0-9a-f]{40}", revision) is None:
        return {"revision": "unknown", "build_id": "development", "build_time": "unknown"}

    branch = git_value("symbolic-ref", "--quiet", "--short", "HEAD") or "detached"
    branch = re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip("-") or "detached"
    raw_build_time = git_value("show", "-s", "--format=%cI", "HEAD")
    try:
        parsed_build_time = datetime.fromisoformat(raw_build_time.replace("Z", "+00:00"))
        if parsed_build_time.tzinfo is None:
            raise ValueError("Git commit time must include a UTC offset")
        build_time = (
            parsed_build_time.astimezone(timezone.utc)
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )
    except ValueError:
        build_time = "unknown"
    return {
        "revision": revision,
        "build_id": f"{branch}-{revision[:12]}",
        "build_time": build_time,
    }


def render_workflow_parent_slice() -> str:
    return dedent(
        """\
        [Unit]
        Description=BioModStack managed service parent slice

        [Slice]
        CPUAccounting=true
        CPUWeight=100
        MemoryAccounting=true
        TasksAccounting=true
        """
    )


def render_workflow_root_slice() -> str:
    from biomodstack_local_resources import configured_local_policy
    policy = configured_local_policy()
    return dedent(
        f"""\
        [Unit]
        Description=BioModStack aggregate workflow resource envelope

        [Slice]
        CPUAccounting=yes
        CPUQuota={policy.cpu_threads * 100}%
        MemoryAccounting=yes
        MemoryMax={policy.memory_bytes}
        TasksAccounting=yes
        """
    )


def render_workflow_slice(lane: str) -> str:
    normalized_lane = _normalize_execution_lane(lane)
    return dedent(
        f"""\
        [Unit]
        Description=BioModStack {normalized_lane} workflow jobs

        [Slice]
        CPUAccounting=yes
        MemoryAccounting=yes
        TasksAccounting=yes
        """
    )


def _ont_reference_image(
    project_root: Path, policy_name: str, label: str
) -> str:
    policy_path = (
        project_root
        / "platform"
        / "api"
        / "config"
        / "ont_signal_workbench"
        / policy_name
    )
    if not policy_path.is_file():
        return ""
    try:
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ServiceManagerError(f"ONT {label} runtime policy is unreadable") from exc
    if not isinstance(policy, Mapping):
        raise ServiceManagerError(f"ONT {label} runtime policy must be an object")
    # The reference build is tried first. The API falls back to the image under
    # the tool's tag, so a local build needs no id here.
    runtime_id = str(policy.get("runtime_id", "")).strip().lower()
    return runtime_id if re.fullmatch(r"sha256:[0-9a-f]{64}", runtime_id) else ""


def systemd_value(value: object) -> str:
    """One systemd.syntax token, with literal specifiers (not shell quoting)."""
    text = str(value).replace("%", "%%")
    if any(char in text for char in "\n\r\x00"):
        raise ValueError("systemd values cannot contain line breaks or NUL")
    if any(char.isspace() or char in "\\\"'" for char in text):
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return text


def systemd_exec_arg(value: object) -> str:
    return systemd_value(str(value).replace("$", "$$"))


def _runtime_reference_directive(store: Path, lane: str) -> str:
    """An installed/explicit managed reference is required, never optional.

    A fresh installation without references can start discovery/qualification;
    it has no image authority and scientific admission must report unavailable.
    """
    explicit = os.environ.get(f"BMS_{lane.upper()}_RUNTIME_IMAGE_REFERENCE_FILE", "").strip()
    reference = Path(explicit) if explicit else store / "references" / f"{lane}.env"
    if not reference.is_absolute():
        raise ServiceManagerError("Runtime image reference must be an absolute path")
    required = bool(explicit) or os.path.lexists(reference)
    state_path = store / "references" / "state.json"
    if os.path.lexists(state_path):
        try:
            state = json.loads(state_path.read_text())
            if not isinstance(state, dict) or not isinstance(state.get("current"), dict):
                raise ValueError("invalid current runtime references")
            required = required or lane in state["current"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ServiceManagerError("Runtime image reference state is unavailable") from exc
    return f"EnvironmentFile={systemd_value(reference)}" if required else ""


STUDIO_SERVICE = 'biomodstack-atomworks-studio.service'


def studio_development_units(root: Path) -> tuple[dict[str, str], str]:
    """Optional CPU editor descriptor, consumed by the existing unit installer.

    No descriptor means byte-identical legacy units. This is Development-only;
    no model registry entry, service scheduler or Production runtime is added.
    """
    path = runtime_profile_config_dir() / 'atomworks-studio-development.json'
    if not path.exists():
        return {}, ''
    descriptor = json.loads(path.read_text())
    if descriptor.get('schema_version') != 'bms.atomworks-studio-runtime.v1':
        raise ServiceManagerError('unsupported Studio runtime descriptor')
    python, env, sessions = (Path(descriptor[key]) for key in ('python', 'environment_file', 'sessions'))
    if not all(p.is_absolute() for p in (python, env, sessions)):
        raise ServiceManagerError('Studio runtime paths must be absolute')
    port = descriptor['port']
    if type(port) is not int or not 1 <= port <= 65535:
        raise ServiceManagerError('Studio runtime port is invalid')
    unit = dedent(f'''\
        [Unit]
        Description=BioModStack isolated CPU AtomWorks Studio
        PartOf={DEV_TARGET_UNIT}
        After=network.target

        [Service]
        Type=simple
        UMask=0077
        EnvironmentFile={systemd_value(env)}
        Environment=PYTHONDONTWRITEBYTECODE=1
        WorkingDirectory={systemd_value(root)}
        ExecStartPre=/usr/bin/mkdir -p {systemd_exec_arg(sessions)}
        ExecStart={systemd_exec_arg(python)} -B -m uvicorn atomworks_studio_service:create_app --factory --app-dir {systemd_exec_arg(root / 'scripts')} --host 127.0.0.1 --port {port} --no-access-log
        Restart=on-failure
        RestartSec=5
        TimeoutStopSec=20
        KillMode=control-group

        [Install]
        WantedBy={DEV_TARGET_UNIT}
        ''')
    return {STUDIO_SERVICE: unit}, f'EnvironmentFile={systemd_value(env)}'


def render_user_units(project_root: Path | None = None, runtime_mode: str | None = None) -> dict[str, str]:
    root = (project_root or get_project_root()).resolve()
    mode = resolve_runtime_mode(runtime_mode)
    snapshot = install_profile_snapshot(project_root=root)
    resolved = snapshot.get("resolved", {}) if isinstance(snapshot, Mapping) else {}
    if not isinstance(resolved, Mapping):
        resolved = {}
    _assert_runtime_port_contract(resolved)
    build_identity = git_build_identity(root)
    build_revision = build_identity["revision"]
    build_id = build_identity["build_id"]
    build_time = build_identity["build_time"]
    log_rotator = root / "scripts" / "rotate_biomodstack_logs.py"
    from biomodstack_python_prerequisites import resolve_python_environment
    python_environment = resolve_python_environment(root)
    python_root_directive = (
        "Environment=" + systemd_value(f"BMS_PYTHON_ROOT={python_environment['root']}")
        if python_environment is not None else ""
    )
    # Preserve annotation installation selectors in the managed API, including
    # subsequent desktop starts. Scientific search settings remain API-owned.
    annotation_environment = "\n        ".join(
        "Environment=" + systemd_value(f"{key}={os.environ[key]}")
        for key in (
            "BMS_MICROMAMBA_BIN", "BMS_MICROMAMBA_ROOT_PREFIX",
            "BMS_PLANNOTATE_ENV", "BMS_PLANNOTATE_BIN",
        ) if os.environ.get(key)
    )
    from biomodstack_runtime_profile import asset_publication_environment
    publication_environment = "\n        ".join(
        "Environment=" + systemd_value(f"{key}={value}")
        for key, value in asset_publication_environment().items()
    )
    from biomodstack_local_resources import configured_local_policy
    local_policy = configured_local_policy()
    shared_data_root = Path(str(resolved.get("data_root", Path.home() / ".biomodstack"))).expanduser().resolve()
    # Host support bodies are independent of lane-local BMS_DATA/job state.
    support_payload_root = Path(os.environ.get("BMS_CM_API_RUNTIME_DIR", "").strip() or
        str(Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) /
            "biomodstack/runtime/cm-api-python")).expanduser().resolve()
    # All lanes share bytes, but consume only their own published references.
    runtime_image_store = Path(
        os.environ.get("BMS_RUNTIME_IMAGE_STORE", "").strip()
        or str(Path(str(resolved.get("container_dir", shared_data_root / "apptainer"))) / ".image-store")
    ).expanduser()
    if not runtime_image_store.is_absolute():
        raise ServiceManagerError("Runtime image store must be an absolute path")
    expected_telemetry_db = (shared_data_root / "telemetry" / "telemetry.sqlite3").resolve()
    resolved_jobs_db = Path(str(resolved.get("db_path", shared_data_root / "biomodstack.db"))).expanduser().resolve()
    configured_telemetry_db = os.getenv("BMS_TELEMETRY_DB_PATH")
    telemetry_db_path = Path(configured_telemetry_db).expanduser().resolve() if configured_telemetry_db else expected_telemetry_db
    if telemetry_db_path == resolved_jobs_db:
        raise ServiceManagerError("Telemetry database must be separate from the resolved jobs database")
    if mode == CONTAINER_RUNTIME_MODE and telemetry_db_path != expected_telemetry_db:
        raise ServiceManagerError("Production telemetry database must remain under the resolved data root")
    telemetry_db = str(telemetry_db_path)
    telemetry_limits = render_systemd_resource_boundaries(TELEMETRY_SERVICE).replace("\n", "\n        ")
    telemetry_unit = dedent(
        f"""\
        [Unit]
        Description=BioModStack host telemetry collector
        After=local-fs.target

        [Service]
        Type=simple
        Environment={systemd_value(f"BMS_HOME={root}")}
        Environment={systemd_value(f"BMS_TELEMETRY_DB_PATH={telemetry_db}")}
        Environment=PYTHONUNBUFFERED=1
        {python_root_directive}
        WorkingDirectory={systemd_value(root / 'platform' / 'api')}
        ExecStartPre=/usr/bin/env python3 {systemd_exec_arg(log_rotator)}
        ExecStartPre=/usr/bin/mkdir -p {systemd_exec_arg(Path(telemetry_db).parent)}
        ExecStart={systemd_exec_arg(root / 'scripts' / 'run_biomodstack_telemetry.sh')}
        Restart=on-failure
        RestartSec=5
        TimeoutStopSec=15
        KillMode=control-group
        {telemetry_limits}
        StandardOutput=append:{systemd_value(TELEMETRY_LOG)}
        StandardError=append:{systemd_value(TELEMETRY_LOG)}

        [Install]
        WantedBy=default.target
        """
    )
    if mode == CONTAINER_RUNTIME_MODE:
        adapter_runner = root / "scripts" / "run_biomodstack_workflow_adapter.sh"
        core_runner = root / "scripts" / "run_biomodstack_core_runtime.sh"
        production_state_root = str(resolved.get("data_root", Path.home() / ".biomodstack"))
        production_inputs_dir = str(resolved.get("inputs_dir", Path(production_state_root) / "inputs"))
        production_db_path = str(resolved.get("db_path", Path(production_state_root) / "biomodstack.db"))
        production_work_dir = str(resolved.get("work_dir", Path(production_state_root) / "work"))
        production_results_root = str(
            resolved.get("results_dir", Path(production_state_root) / "bms_results")
        )
        production_container_dir = str(
            resolved.get("container_dir", Path(production_state_root) / "apptainer")
        )
        adapter_limits = render_systemd_resource_boundaries(PRODUCTION_WORKFLOW_ADAPTER_SERVICE).replace(
            "\n", "\n            "
        )
        core_limits = render_systemd_resource_boundaries(CORE_RUNTIME_SERVICE).replace(
            "\n", "\n            "
        )
        workflow_adapter_unit = dedent(
            f"""\
            [Unit]
            Description=BioModStack Production workflow adapter
            PartOf={TARGET_UNIT}
            After=network-online.target
            Wants=network-online.target
            StartLimitIntervalSec=300
            StartLimitBurst=3

            [Service]
            Type=simple
            Environment={systemd_value(f"BMS_HOME={root}")}
            Environment={systemd_value(f"BMS_RUNTIME_MODE={CONTAINER_RUNTIME_MODE}")}
            Environment={systemd_value(f"BMS_WORKFLOW_ADAPTER_LANE={PRODUCTION_LANE}")}
            Environment={systemd_value(f"BMS_CM_API_RUNTIME_DIR={support_payload_root}")}
            {python_root_directive}
            Environment=BMS_REQUIRE_TRANSIENT_WORKFLOW_UNITS=1
            Environment={systemd_value(f"BMS_STATE_DIR={production_state_root}")}
            Environment={systemd_value(f"BMS_DATA={production_state_root}")}
            Environment={systemd_value(f"BMS_INPUTS={production_inputs_dir}")}
            Environment={systemd_value(f"BMS_DB_PATH={production_db_path}")}
            Environment={systemd_value(f"BMS_WORK={production_work_dir}")}
            Environment={systemd_value(f"BMS_RESULTS_DIR={production_results_root}")}
            Environment={systemd_value(f"BMS_RESULTS_ROOT={production_results_root}")}
            Environment={systemd_value(f"BMS_LOCAL_CPU_THREADS={local_policy.cpu_threads}")}
            Environment={systemd_value(f"BMS_LOCAL_MEMORY_BYTES={local_policy.memory_bytes}")}
            Environment={systemd_value(f"BMS_CONTAINER_DIR={production_container_dir}")}
            Environment=BMS_WORKFLOW_ADAPTER_BIND_HOST=127.0.0.1
            Environment={systemd_value(f"BMS_RUNTIME_IMAGE_STORE={runtime_image_store}")}
            Environment=BMS_RUNTIME_IMAGE_LANE=production
            {publication_environment}
            {_runtime_reference_directive(runtime_image_store, 'production')}
            Environment={systemd_value(f"BMS_WORKFLOW_ADAPTER_PORT={PRODUCTION_WORKFLOW_ADAPTER_PORT}")}
            Environment={systemd_value(f"BMS_BUILD_SHA={build_revision}")}
            Environment={systemd_value(f"BMS_BUILD_ID={build_id}")}
            Environment={systemd_value(f"BMS_BUILD_TIME={build_time}")}
            ExecStartPre=/usr/bin/env python3 {systemd_exec_arg(log_rotator)}
            ExecStart={systemd_exec_arg(adapter_runner)}
            Restart=on-failure
            RestartSec=10
            TimeoutStopSec=20
            KillMode=control-group
            {adapter_limits}
            StandardOutput=append:{systemd_value(PRODUCTION_WORKFLOW_ADAPTER_LOG)}
            StandardError=append:{systemd_value(PRODUCTION_WORKFLOW_ADAPTER_LOG)}

            [Install]
            WantedBy={TARGET_UNIT}
            """
        )
        workflow_root_slice = render_workflow_root_slice()
        production_workflow_slice = render_workflow_slice(PRODUCTION_LANE)
        core_runtime_unit = dedent(
            f"""\
            [Unit]
            Description=BioModStack core runtime container stack
            PartOf={TARGET_UNIT}
            After=network-online.target docker.service {WORKFLOW_ADAPTER_SERVICE}
            Wants=network-online.target docker.service {WORKFLOW_ADAPTER_SERVICE}
            StartLimitIntervalSec=300
            StartLimitBurst=3

            [Service]
            Type=simple
            Environment={systemd_value(f"BMS_HOME={root}")}
            Environment={systemd_value(f"BMS_RUNTIME_MODE={CONTAINER_RUNTIME_MODE}")}
            Environment={systemd_value(f"BMS_WORKFLOW_ADAPTER_LANE={PRODUCTION_LANE}")}
            Environment={systemd_value(f"BMS_CM_API_RUNTIME_DIR={support_payload_root}")}
            {python_root_directive}
            Environment=BMS_REQUIRE_TRANSIENT_WORKFLOW_UNITS=1
            Environment={systemd_value(f"BMS_WORKFLOW_ADAPTER_URL={workflow_adapter_url_for_lane(PRODUCTION_LANE)}")}
            Environment={systemd_value(f"BMS_STATE_DIR={production_state_root}")}
            Environment={systemd_value(f"BMS_DB_PATH={production_db_path}")}
            Environment=BMS_TELEMETRY_DB_PATH=/var/lib/biomodstack/telemetry/telemetry.sqlite3
            Environment={systemd_value(f"BMS_WORK={production_work_dir}")}
            Environment={systemd_value(f"BMS_RESULTS_DIR={production_results_root}")}
            Environment={systemd_value(f"BMS_RESULTS_ROOT={production_results_root}")}
            Environment={systemd_value(f"BMS_LOCAL_CPU_THREADS={local_policy.cpu_threads}")}
            Environment={systemd_value(f"BMS_LOCAL_MEMORY_BYTES={local_policy.memory_bytes}")}
            Environment={systemd_value(f"BMS_CONTAINER_DIR={production_container_dir}")}
            ExecStartPre={systemd_exec_arg(core_runner)} preflight
            ExecStart={systemd_exec_arg(core_runner)} supervise
            ExecStop={systemd_exec_arg(core_runner)} down
            Restart=no
            TimeoutStartSec=180
            TimeoutStopSec=60
            KillMode=control-group
            {core_limits}
            StandardOutput=append:{systemd_value(CORE_RUNTIME_LOG)}
            StandardError=append:{systemd_value(CORE_RUNTIME_LOG)}

            [Install]
            WantedBy={TARGET_UNIT}
            """
        )

        target_unit = dedent(
            f"""\
            [Unit]
            Description=BioModStack workstation runtime target
            Wants={TELEMETRY_SERVICE} {PRODUCTION_WORKFLOW_ADAPTER_SERVICE} {WORKFLOW_ROOT_SLICE} {PRODUCTION_WORKFLOW_SLICE} {CORE_RUNTIME_SERVICE}

            [Install]
            WantedBy=default.target
            """
        )

        return {
            PRODUCTION_WORKFLOW_ADAPTER_SERVICE: workflow_adapter_unit,
            TELEMETRY_SERVICE: telemetry_unit,
            WORKFLOW_PARENT_SLICE: render_workflow_parent_slice(),
            WORKFLOW_ROOT_SLICE: workflow_root_slice,
            PRODUCTION_WORKFLOW_SLICE: production_workflow_slice,
            CORE_RUNTIME_SERVICE: core_runtime_unit,
            TARGET_UNIT: target_unit,
        }

    api_runner = root / "scripts" / "run_biomodstack_api.sh"
    worker_runner = root / "scripts" / "run_biomodstack_worker.sh"
    frontend_runner = root / "scripts" / "run_biomodstack_frontend.sh"
    mobile_update_publisher_runner = root / "scripts" / "run_biomodstack_mobile_update_publisher.sh"
    tailnet_global_installer = root / "scripts" / "install_tailnet_global_routes.py"
    dev_api_host_port = runtime_api_port(DEV_RUNTIME_MODE, project_root=root)
    dev_web_host_port = runtime_frontend_port(DEV_RUNTIME_MODE, project_root=root)
    # One pure lane-selection authority for managed services and bootstrap.
    from biomodstack_runtime_profile import managed_runtime_storage_paths
    dev_storage = managed_runtime_storage_paths(resolved, DEV_RUNTIME_MODE)
    dev_data_root = dev_storage["dev_data_root"]
    dev_inputs_dir = dev_storage["dev_inputs_dir"]
    dev_db_path = dev_storage["dev_db_path"]
    dev_work_dir = dev_storage["dev_work_dir"]
    dev_analysis_cache_dir = dev_storage["dev_analysis_cache_dir"]
    dev_results_root = dev_storage["dev_results_dir"]
    # Immutable weights/reference databases/images are shared, not lane state.
    dev_weights_root = dev_storage["weights_root"]
    dev_colabfold_db = dev_storage["colabfold_db"]
    dev_msa_cache_dir = dev_storage["dev_msa_cache_dir"]
    dev_sabdab_cache_dir = dev_storage["dev_sabdab_cache_dir"]
    dev_container_dir = dev_storage["container_dir"]
    dev_confornets_container = str(
        os.environ.get("BMS_DEV_CM_CONFORNETS_CONTAINER_PATH")
        or resolved.get(
            "dev_cm_confornets_container_path",
            "",
        )
    )
    dev_ngs_runtime_sif = str(
        os.environ.get("BMS_DEV_NGS_RUNTIME_SIF")
        or resolved.get(
            "dev_ngs_runtime_sif",
            "",
        )
    )
    # Same order the API uses: the ONT setting, the general setting, then whichever is installed.
    ont_container_runtime = (
        os.environ.get("BMS_ONT_CONTAINER_RUNTIME", "").strip()
        or os.environ.get("BMS_CONTAINER_RUNTIME", "").strip()
        or ("podman" if shutil.which("docker") is None and shutil.which("podman") is not None else "docker")
    )
    ont_runtime_image = _ont_reference_image(
        root, "raw_signal_runtime_policy_v1.json", "raw signal"
    )
    ont_squigualiser_image = _ont_reference_image(
        root, "runtime_policy_v1.json", "Squigualiser"
    )
    ont_squigulator_image = _ont_reference_image(
        root, "squigulator_runtime_policy_v1.json", "Squigulator producer"
    )
    ont_comparison_image = _ont_reference_image(
        root,
        "comparison_render_runtime_policy_v1.json",
        "Squigualiser comparison renderer",
    )
    ont_runtime_environment = "\n        ".join(
        "Environment=" + systemd_value(f"{key}={value}")
        for key, value in {
            "BMS_CONTAINER_RUNTIME": ont_container_runtime,
            "BMS_ONT_CONTAINER_RUNTIME": ont_container_runtime,
            "BMS_ONT_SLOW5TOOLS_IMAGE": ont_runtime_image,
            "BMS_ONT_SQUIGUALISER_IMAGE": ont_squigualiser_image,
            "BMS_ONT_SQUIGULATOR_IMAGE": ont_squigulator_image,
            "BMS_ONT_SQUIGUALISER_COMPARISON_IMAGE": ont_comparison_image,
            # Basecalling device for the API (launch params) and adapter (Nextflow).
            **({"BMS_ONT_DORADO_DEVICE": os.environ["BMS_ONT_DORADO_DEVICE"].strip()}
               if os.environ.get("BMS_ONT_DORADO_DEVICE", "").strip() else {}),
        }.items()
    )
    ont_staging_root = os.environ.get(
        "BMS_ONT_RAW_SIGNAL_STAGING_ROOT",
        str(shared_data_root / "ont-raw-signal-staging"),
    ).strip()
    ont_acquisition_pressure = os.environ.get("BMS_ONT_RAW_SIGNAL_ACQUISITION_PRESSURE", "unknown").strip() or "unknown"
    ont_live_conversion_enabled = "1" if os.environ.get("BMS_ONT_LIVE_CONVERSION_ENABLED", "1").strip().lower() in {"1", "true", "yes", "on"} else "0"
    ont_retention_policy = os.environ.get("BMS_ONT_RAW_SIGNAL_RETENTION_POLICY", "pod5_and_blow5").strip().lower()
    if ont_retention_policy not in {"pod5_and_blow5", "blow5_only"}:
        raise ValueError("BMS_ONT_RAW_SIGNAL_RETENTION_POLICY must be pod5_and_blow5 or blow5_only")
    dev_adapter_limits = render_systemd_resource_boundaries(DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE).replace(
        "\n", "\n        "
    )
    api_limits = render_systemd_resource_boundaries(API_SERVICE).replace("\n", "\n        ")
    worker_limits = render_systemd_resource_boundaries(WORKER_SERVICE).replace("\n", "\n        ")
    frontend_limits = render_systemd_resource_boundaries(FRONTEND_SERVICE).replace("\n", "\n        ")
    mobile_update_publisher_limits = render_systemd_resource_boundaries(MOBILE_UPDATE_PUBLISHER_SERVICE).replace(
        "\n", "\n        "
    )
    proxy_identity_env = development_proxy_identity_env_path()
    hf_assets_env = controller_hf_assets_env_path()
    vast_ai_env = controller_vast_ai_env_path()
    gcp_env = controller_gcp_env_path()
    from biomodstack_frontend_prerequisites import location as frontend_prerequisite_location
    frontend_root_directive = "Environment=" + systemd_value(
        f"BMS_FRONTEND_ROOT={frontend_prerequisite_location(root)}"
    )
    from biomodstack_configuration import configured_ingress_policy
    ingress_policy = configured_ingress_policy()
    # A clean local-only install must not activate Tailnet through a transitive
    # dependency of its otherwise runtime-independent mobile publisher.
    publisher_tailnet_dependency = (
        TAILNET_GLOBAL_SERVICE
        if ingress_policy is None or ingress_policy.get("mode") == "tailnet"
        else ""
    )

    tailnet_global_unit = dedent(
        f"""\
        [Unit]
        Description=BioModStack global Tailnet launch-surface policy
        After=network-online.target
        Wants=network-online.target

        [Service]
        Type=oneshot
        Environment={systemd_value(f"BMS_HOME={root}")}
        ExecStart=/usr/bin/env python3 {systemd_exec_arg(tailnet_global_installer)}
        # Tailnet is installed only after an explicit Development or Production
        # selection has proved that environment live. It is never a prerequisite
        # for starting either runtime.
        # The installer may legitimately wait up to 90 seconds for a restarted
        # workflow adapter to prove its policy identity.  Keep systemd's bound
        # above that inner convergence bound so it cannot terminate a valid
        # installation mid-transaction.
        TimeoutStartSec=120
        """
    )

    mobile_update_publisher_unit = dedent(
        f"""\
        [Unit]
        Description=BioModStack runtime-independent mobile update publisher
        After=network-online.target
        Wants=network-online.target {publisher_tailnet_dependency}
        Before={TAILNET_GLOBAL_SERVICE}
        StartLimitIntervalSec=300
        StartLimitBurst=3

        [Service]
        Type=simple
        Environment={systemd_value(f"BMS_HOME={root}")}
        Environment={systemd_value(f"BMS_MOBILE_UI_UPDATES_DIR={shared_data_root / 'mobile-ui-updates'}")}
        Environment={systemd_value(f"BMS_MOBILE_APK_UPDATES_DIR={shared_data_root / 'mobile-apk-updates'}")}
        Environment={systemd_value(f"BMS_MOBILE_UPDATE_PUBLISHER_PORT={MOBILE_UPDATE_PUBLISHER_PORT}")}
        EnvironmentFile=-{systemd_value(MOBILE_UPDATE_PUBLISHER_ENV)}
        Environment={systemd_value(f"BMS_BUILD_SHA={build_revision}")}
        Environment={systemd_value(f"BMS_BUILD_ID={build_id}")}
        Environment={systemd_value(f"BMS_BUILD_TIME={build_time}")}
        Environment=PYTHONUNBUFFERED=1
        {python_root_directive}
        ExecStartPre=/usr/bin/mkdir -p {systemd_exec_arg(shared_data_root / 'mobile-ui-updates')} {systemd_exec_arg(shared_data_root / 'mobile-apk-updates')}
        ExecStartPre=/usr/bin/env python3 {systemd_exec_arg(log_rotator)}
        ExecStart={systemd_exec_arg(mobile_update_publisher_runner)}
        Restart=on-failure
        RestartSec=5
        TimeoutStopSec=15
        KillMode=control-group
        {mobile_update_publisher_limits}
        StandardOutput=append:{systemd_value(MOBILE_UPDATE_PUBLISHER_LOG)}
        StandardError=append:{systemd_value(MOBILE_UPDATE_PUBLISHER_LOG)}

        [Install]
        WantedBy=default.target
        """
    )

    development_workflow_adapter_unit = dedent(
        f"""\
        [Unit]
        Description=BioModStack Development workflow adapter
        PartOf={DEV_TARGET_UNIT}
        After=network-online.target
        Wants=network-online.target
        StartLimitIntervalSec=300
        StartLimitBurst=3

        [Service]
        Type=simple
        Environment={systemd_value(f"BMS_HOME={root}")}
        Environment={systemd_value(f"BMS_RUNTIME_MODE={DEV_RUNTIME_MODE}")}
        Environment={systemd_value(f"BMS_WORKFLOW_ADAPTER_LANE={DEVELOPMENT_LANE}")}
        Environment={systemd_value(f"BMS_CM_API_RUNTIME_DIR={support_payload_root}")}
        {python_root_directive}
        Environment=BMS_REQUIRE_TRANSIENT_WORKFLOW_UNITS=1
        Environment={systemd_value(f"BMS_STATE_DIR={dev_data_root}")}
        Environment={systemd_value(f"BMS_DATA={dev_data_root}")}
        Environment={systemd_value(f"BMS_INPUTS={dev_inputs_dir}")}
        Environment={systemd_value(f"BMS_DB_PATH={dev_db_path}")}
        Environment={systemd_value(f"BMS_WORK={dev_work_dir}")}
        Environment={systemd_value(f"BMS_ANALYSIS_CACHE={dev_analysis_cache_dir}")}
        Environment={systemd_value(f"BMS_RESULTS_DIR={dev_results_root}")}
        Environment={systemd_value(f"BMS_RESULTS_ROOT={dev_results_root}")}
        Environment={systemd_value(f"BMS_LOCAL_CPU_THREADS={local_policy.cpu_threads}")}
        Environment={systemd_value(f"BMS_LOCAL_MEMORY_BYTES={local_policy.memory_bytes}")}
        Environment={systemd_value(f"BMS_CONTAINER_DIR={dev_container_dir}")}
        {("Environment=" + systemd_value(f"BMS_CM_CONFORNETS_CONTAINER_PATH={dev_confornets_container}")) if dev_confornets_container else ""}
        {("Environment=" + systemd_value(f"BMS_NGS_RUNTIME_SIF={dev_ngs_runtime_sif}")) if dev_ngs_runtime_sif else ""}
        Environment={systemd_value(f"BMS_RUNTIME_IMAGE_STORE={runtime_image_store}")}
        Environment=BMS_RUNTIME_IMAGE_LANE=development
        {publication_environment}
        {_runtime_reference_directive(runtime_image_store, 'development')}
        {ont_runtime_environment}
        Environment=BMS_WORKFLOW_ADAPTER_BIND_HOST=127.0.0.1
        Environment={systemd_value(f"BMS_WORKFLOW_ADAPTER_PORT={DEVELOPMENT_WORKFLOW_ADAPTER_PORT}")}
        Environment={systemd_value(f"BMS_BUILD_SHA={build_revision}")}
        Environment={systemd_value(f"BMS_BUILD_ID={build_id}")}
        Environment={systemd_value(f"BMS_BUILD_TIME={build_time}")}
        ExecStartPre=/usr/bin/mkdir -p {systemd_exec_arg(dev_data_root)} {systemd_exec_arg(dev_inputs_dir)} {systemd_exec_arg(dev_work_dir)} {systemd_exec_arg(dev_results_root)} {systemd_exec_arg(dev_container_dir)}
        ExecStartPre=/usr/bin/env python3 {systemd_exec_arg(log_rotator)}
        ExecStart={systemd_exec_arg(root / 'scripts' / 'run_biomodstack_workflow_adapter.sh')}
        Restart=on-failure
        RestartSec=10
        TimeoutStopSec=20
        KillMode=control-group
        {dev_adapter_limits}
        StandardOutput=append:{systemd_value(DEVELOPMENT_WORKFLOW_ADAPTER_LOG)}
        StandardError=append:{systemd_value(DEVELOPMENT_WORKFLOW_ADAPTER_LOG)}

        [Install]
        WantedBy={DEV_TARGET_UNIT}
        """
    )
    workflow_root_slice = render_workflow_root_slice()
    development_workflow_slice = render_workflow_slice(DEVELOPMENT_LANE)

    api_unit = dedent(
        f"""\
        [Unit]
        Description=BioModStack API service
        PartOf={DEV_TARGET_UNIT}
        After=network-online.target {DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE}
        Wants=network-online.target {DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE}
        StartLimitIntervalSec=300
        StartLimitBurst=3

        [Service]
        Type=simple
        EnvironmentFile={systemd_value(proxy_identity_env)}
        EnvironmentFile=-{systemd_value(MOBILE_UPDATE_PUBLISHER_ENV)}
        EnvironmentFile=-{systemd_value(hf_assets_env)}
        EnvironmentFile=-{systemd_value(vast_ai_env)}
        EnvironmentFile=-{systemd_value(gcp_env)}
        Environment={systemd_value(f"BMS_HOME={root}")}
        Environment={systemd_value(f"BMS_RUNTIME_MODE={DEV_RUNTIME_MODE}")}
        Environment={systemd_value(f"BMS_WORKFLOW_ADAPTER_LANE={DEVELOPMENT_LANE}")}
        Environment={systemd_value(f"BMS_CM_API_RUNTIME_DIR={support_payload_root}")}
        {python_root_directive}
        {annotation_environment}
        Environment=BMS_REQUIRE_TRANSIENT_WORKFLOW_UNITS=1
        Environment={systemd_value(f"BMS_WORKFLOW_ADAPTER_URL={workflow_adapter_url_for_lane(DEVELOPMENT_LANE)}")}
        Environment={systemd_value(f"BMS_FRONTEND_HEALTH_URL=http://127.0.0.1:{dev_web_host_port}/")}
        Environment=BMS_API_MODE=dev
        Environment=BMS_API_RELOAD=0
        Environment={systemd_value(f"BMS_API_BIND_PORT={dev_api_host_port}")}
        Environment={systemd_value(f"BMS_DATA={dev_data_root}")}
        Environment={systemd_value(f"BMS_STATE_DIR={dev_data_root}")}
        Environment={systemd_value(f"BMS_INPUTS={dev_inputs_dir}")}
        Environment={systemd_value(f"BMS_DB_PATH={dev_db_path}")}
        Environment={systemd_value(f"BMS_TELEMETRY_DB_PATH={telemetry_db}")}
        Environment={systemd_value(f"BMS_WORK={dev_work_dir}")}
        Environment={systemd_value(f"BMS_ANALYSIS_CACHE={dev_analysis_cache_dir}")}
        Environment={systemd_value(f"BMS_RESULTS_DIR={dev_results_root}")}
        Environment={systemd_value(f"BMS_RESULTS_ROOT={dev_results_root}")}
        Environment={systemd_value(f"BMS_LOCAL_CPU_THREADS={local_policy.cpu_threads}")}
        Environment={systemd_value(f"BMS_LOCAL_MEMORY_BYTES={local_policy.memory_bytes}")}
        Environment={systemd_value(f"BMS_CONTAINER_DIR={dev_container_dir}")}
        {("Environment=" + systemd_value(f"BMS_CM_CONFORNETS_CONTAINER_PATH={dev_confornets_container}")) if dev_confornets_container else ""}
        {("Environment=" + systemd_value(f"BMS_NGS_RUNTIME_SIF={dev_ngs_runtime_sif}")) if dev_ngs_runtime_sif else ""}
        Environment={systemd_value(f"BMS_RUNTIME_IMAGE_STORE={runtime_image_store}")}
        Environment=BMS_RUNTIME_IMAGE_LANE=development
        {publication_environment}
        {_runtime_reference_directive(runtime_image_store, 'development')}
        Environment={systemd_value(f"BMS_WEIGHTS={dev_weights_root}")}
        Environment={systemd_value(f"BMS_COLABFOLD_DB={dev_colabfold_db}")}
        Environment={systemd_value(f"BMS_MSA_CACHE={dev_msa_cache_dir}")}
        Environment={systemd_value(f"BMS_SABDAB_CACHE={dev_sabdab_cache_dir}")}
        Environment=BMS_CPU_POWER_STRICT=0
        {ont_runtime_environment}
        Environment={systemd_value(f"BMS_ONT_RAW_SIGNAL_STAGING_ROOT={ont_staging_root}")}
        Environment={systemd_value(f"BMS_ONT_RAW_SIGNAL_ACQUISITION_PRESSURE={ont_acquisition_pressure}")}
        Environment={systemd_value(f"BMS_ONT_LIVE_CONVERSION_ENABLED={ont_live_conversion_enabled}")}
        Environment={systemd_value(f"BMS_ONT_RAW_SIGNAL_RETENTION_POLICY={ont_retention_policy}")}
        Environment={systemd_value(f"BMS_BUILD_SHA={build_revision}")}
        Environment={systemd_value(f"BMS_BUILD_ID={build_id}")}
        Environment={systemd_value(f"BMS_BUILD_TIME={build_time}")}
        Environment=PYTHONUNBUFFERED=1
        ExecStartPre=/usr/bin/mkdir -p {systemd_exec_arg(dev_data_root)} {systemd_exec_arg(dev_inputs_dir)} {systemd_exec_arg(dev_work_dir)} {systemd_exec_arg(dev_results_root)} {systemd_exec_arg(dev_weights_root)} {systemd_exec_arg(dev_msa_cache_dir)} {systemd_exec_arg(dev_sabdab_cache_dir)} {systemd_exec_arg(dev_container_dir)} {systemd_exec_arg(ont_staging_root)}
        ExecStartPre=/usr/bin/env python3 {systemd_exec_arg(log_rotator)}
        ExecStart={systemd_exec_arg(api_runner)}
        Restart=on-failure
        RestartSec=10
        TimeoutStopSec=20
        KillMode=process
        {api_limits}
        StandardOutput=append:{systemd_value(API_LOG)}
        StandardError=append:{systemd_value(API_LOG)}

        [Install]
        WantedBy={DEV_TARGET_UNIT}
        """
    )

    worker_unit = dedent(
        f"""\
        [Unit]
        Description=BioModStack background worker service
        PartOf={DEV_TARGET_UNIT}
        After=network-online.target {DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE}
        Wants=network-online.target {DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE}
        StartLimitIntervalSec=300
        StartLimitBurst=3

        [Service]
        Type=simple
        EnvironmentFile=-{systemd_value(hf_assets_env)}
        EnvironmentFile=-{systemd_value(vast_ai_env)}
        EnvironmentFile=-{systemd_value(gcp_env)}
        Environment={systemd_value(f"BMS_HOME={root}")}
        Environment={systemd_value(f"BMS_RUNTIME_MODE={DEV_RUNTIME_MODE}")}
        Environment={systemd_value(f"BMS_WORKFLOW_ADAPTER_LANE={DEVELOPMENT_LANE}")}
        Environment={systemd_value(f"BMS_CM_API_RUNTIME_DIR={support_payload_root}")}
        {python_root_directive}
        {annotation_environment}
        Environment=BMS_REQUIRE_TRANSIENT_WORKFLOW_UNITS=1
        Environment={systemd_value(f"BMS_WORKFLOW_ADAPTER_URL={workflow_adapter_url_for_lane(DEVELOPMENT_LANE)}")}
        Environment={systemd_value(f"BMS_DATA={dev_data_root}")}
        Environment={systemd_value(f"BMS_STATE_DIR={dev_data_root}")}
        Environment={systemd_value(f"BMS_INPUTS={dev_inputs_dir}")}
        Environment={systemd_value(f"BMS_DB_PATH={dev_db_path}")}
        Environment={systemd_value(f"BMS_TELEMETRY_DB_PATH={telemetry_db}")}
        Environment={systemd_value(f"BMS_WORK={dev_work_dir}")}
        Environment={systemd_value(f"BMS_ANALYSIS_CACHE={dev_analysis_cache_dir}")}
        Environment={systemd_value(f"BMS_RESULTS_DIR={dev_results_root}")}
        Environment={systemd_value(f"BMS_RESULTS_ROOT={dev_results_root}")}
        Environment={systemd_value(f"BMS_LOCAL_CPU_THREADS={local_policy.cpu_threads}")}
        Environment={systemd_value(f"BMS_LOCAL_MEMORY_BYTES={local_policy.memory_bytes}")}
        Environment={systemd_value(f"BMS_CONTAINER_DIR={dev_container_dir}")}
        {("Environment=" + systemd_value(f"BMS_CM_CONFORNETS_CONTAINER_PATH={dev_confornets_container}")) if dev_confornets_container else ""}
        {("Environment=" + systemd_value(f"BMS_NGS_RUNTIME_SIF={dev_ngs_runtime_sif}")) if dev_ngs_runtime_sif else ""}
        Environment={systemd_value(f"BMS_RUNTIME_IMAGE_STORE={runtime_image_store}")}
        Environment=BMS_RUNTIME_IMAGE_LANE=development
        {publication_environment}
        {_runtime_reference_directive(runtime_image_store, 'development')}
        Environment={systemd_value(f"BMS_WEIGHTS={dev_weights_root}")}
        Environment={systemd_value(f"BMS_COLABFOLD_DB={dev_colabfold_db}")}
        Environment={systemd_value(f"BMS_MSA_CACHE={dev_msa_cache_dir}")}
        Environment={systemd_value(f"BMS_SABDAB_CACHE={dev_sabdab_cache_dir}")}
        Environment=BMS_CPU_POWER_STRICT=0
        {ont_runtime_environment}
        Environment={systemd_value(f"BMS_BUILD_SHA={build_revision}")}
        Environment={systemd_value(f"BMS_BUILD_ID={build_id}")}
        Environment={systemd_value(f"BMS_BUILD_TIME={build_time}")}
        Environment=PYTHONUNBUFFERED=1
        ExecStartPre=/usr/bin/mkdir -p {systemd_exec_arg(dev_data_root)} {systemd_exec_arg(dev_inputs_dir)} {systemd_exec_arg(dev_work_dir)} {systemd_exec_arg(dev_results_root)} {systemd_exec_arg(dev_weights_root)} {systemd_exec_arg(dev_msa_cache_dir)} {systemd_exec_arg(dev_sabdab_cache_dir)} {systemd_exec_arg(dev_container_dir)}
        ExecStartPre=/usr/bin/env python3 {systemd_exec_arg(log_rotator)}
        ExecStart={systemd_exec_arg(worker_runner)}
        Restart=on-failure
        RestartSec=10
        TimeoutStopSec=20
        KillMode=process
        {worker_limits}
        StandardOutput=append:{systemd_value(WORKER_LOG)}
        StandardError=append:{systemd_value(WORKER_LOG)}

        [Install]
        WantedBy={DEV_TARGET_UNIT}
        """
    )

    frontend_unit = dedent(
        f"""\
        [Unit]
        Description=BioModStack frontend dev service
        PartOf={DEV_TARGET_UNIT}
        After=network-online.target
        Wants=network-online.target
        StartLimitIntervalSec=300
        StartLimitBurst=3

        [Service]
        Type=simple
        EnvironmentFile={systemd_value(proxy_identity_env)}
        Environment={systemd_value(f"BMS_HOME={root}")}
        Environment={systemd_value(f"BMS_RUNTIME_MODE={DEV_RUNTIME_MODE}")}
        Environment=BMS_FRONTEND_MODE=dev
        Environment=NODE_ENV=production
        {frontend_root_directive}
        Environment={systemd_value(f"BMS_DEV_API_PROXY_TARGET=http://127.0.0.1:{dev_api_host_port}")}
        Environment={systemd_value(f"BMS_DEV_WEB_HOST_PORT={dev_web_host_port}")}
        Environment={systemd_value(f"VITE_BMS_BUILD_SHA={build_revision}")}
        Environment={systemd_value(f"VITE_BMS_BUILD_ID={build_id}")}
        Environment={systemd_value(f"VITE_BMS_BUILD_TIME={build_time}")}
        ExecStartPre=/usr/bin/env python3 {systemd_exec_arg(log_rotator)}
        ExecStart={systemd_exec_arg(frontend_runner)}
        Restart=on-failure
        RestartSec=10
        TimeoutStopSec=20
        KillMode=control-group
        {frontend_limits}
        StandardOutput=append:{systemd_value(FRONTEND_LOG)}
        StandardError=append:{systemd_value(FRONTEND_LOG)}

        [Install]
        WantedBy={DEV_TARGET_UNIT}
        """
    )

    target_unit = dedent(
        f"""\
        [Unit]
        Description=BioModStack development UI target
        Wants={TELEMETRY_SERVICE} {DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE} {WORKFLOW_ROOT_SLICE} {DEVELOPMENT_WORKFLOW_SLICE} {API_SERVICE} {WORKER_SERVICE} {FRONTEND_SERVICE}

        [Install]
        WantedBy=default.target
        """
    )

    studio_units, studio_environment = studio_development_units(root)
    if studio_units:
        api_unit = api_unit.replace('[Unit]\n', f'[Unit]\nWants={STUDIO_SERVICE}\nAfter={STUDIO_SERVICE}\n', 1)
        api_unit = api_unit.replace('[Service]\n', f'[Service]\n{studio_environment}\n', 1)
        target_unit = target_unit.replace('[Unit]\n', f'[Unit]\nWants={STUDIO_SERVICE}\n', 1)
    return {
        **studio_units,
        DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE: development_workflow_adapter_unit,
        TELEMETRY_SERVICE: telemetry_unit,
        WORKFLOW_PARENT_SLICE: render_workflow_parent_slice(),
        WORKFLOW_ROOT_SLICE: workflow_root_slice,
        DEVELOPMENT_WORKFLOW_SLICE: development_workflow_slice,
        API_SERVICE: api_unit,
        WORKER_SERVICE: worker_unit,
        FRONTEND_SERVICE: frontend_unit,
        MOBILE_UPDATE_PUBLISHER_SERVICE: mobile_update_publisher_unit,
        TAILNET_GLOBAL_SERVICE: tailnet_global_unit,
        DEV_TARGET_UNIT: target_unit,
    }


def install_user_units(
    project_root: Path | None = None,
    systemd_dir: Path | None = None,
    runtime_mode: str | None = None,
) -> list[Path]:
    root = (project_root or get_project_root()).resolve()
    target_dir = (systemd_dir or get_user_systemd_dir()).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    # Regenerated units must keep this host's provisioned selections even when
    # the caller's shell never sourced the installation environment.
    apply_host_selectors()
    if resolve_runtime_mode(runtime_mode) == DEV_RUNTIME_MODE:
        ensure_development_proxy_identity()
        # Retire only the old candidate's raw-image pins. The generated release
        # policy owns these; unrelated external-BAM and retention settings stay.
        legacy = target_dir / f"{API_SERVICE}.d" / "zzzzzzzz-ont-exact-candidate.conf"
        if legacy.is_file():
            original = legacy.read_text(encoding="utf-8")
            retained = "".join(line for line in original.splitlines(keepends=True)
                               if not line.startswith(("Environment=BMS_ONT_SLOW5TOOLS_IMAGE=",
                                                       "Environment=BMS_ONT_SLOW5TOOLS_IMAGE_DIGEST=")))
            if retained != original:
                legacy.write_text(retained, encoding="utf-8")

    # Retire the known operator override, not arbitrary user service settings.
    # Leave retention/environment/RestartPreventExitStatus intact. The wrapper
    # is no longer invoked, and no destructive wrapper is saved for rollback.
    legacy_guard = target_dir / f"{DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE}.d" / "zzzz-runtime-retention-guard.conf"
    if legacy_guard.is_file():
        original = legacy_guard.read_text(encoding="utf-8")
        lines = original.splitlines(keepends=True)
        if any(line.strip().startswith("ExecStart=") and
               "development_workflow_adapter_guard.sh" in line for line in lines):
            retained = "".join(line for line in lines if not (
                line.strip() == "ExecStart=" or
                (line.strip().startswith("ExecStart=") and
                 "development_workflow_adapter_guard.sh" in line)))
            legacy_guard.write_text(retained, encoding="utf-8")

    written_paths: list[Path] = []
    rendered = render_user_units(root, runtime_mode=runtime_mode)
    if systemd_dir is None:
        record_host_selectors()
    for unit_name, content in rendered.items():
        path = target_dir / unit_name
        if not path.exists() or path.read_text(encoding="utf-8") != content:
            path.write_text(content, encoding="utf-8")
        written_paths.append(path)
    return written_paths


def run_systemctl(
    *args: str,
    check: bool = True,
    capture_output: bool = True,
    project_root: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.setdefault("BMS_HOME", str((project_root or get_project_root()).resolve()))
    return subprocess.run(
        ["systemctl", "--user", *args],
        check=check,
        capture_output=capture_output,
        text=True,
        env=env,
    )


def daemon_reload(project_root: Path | None = None) -> None:
    run_systemctl("daemon-reload", project_root=project_root)


def ensure_user_units(project_root: Path | None = None, runtime_mode: str | None = None) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    rotate_runtime_logs()
    for log_path in (
        API_LOG,
        WORKER_LOG,
        FRONTEND_LOG,
        TELEMETRY_LOG,
        MOBILE_UPDATE_PUBLISHER_LOG,
        DEVELOPMENT_WORKFLOW_ADAPTER_LOG,
        PRODUCTION_WORKFLOW_ADAPTER_LOG,
        CORE_RUNTIME_LOG,
    ):
        log_path.touch(exist_ok=True)
    written = install_user_units(project_root=project_root, runtime_mode=runtime_mode)
    names = [path.name for path in written if path.suffix in {".service", ".target", ".slice", ".timer"}]
    if DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE not in names:
        names.append(DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE)
    if units_need_daemon_reload(names, project_root=project_root):
        daemon_reload(project_root=project_root)


def units_need_daemon_reload(unit_names: list[str], project_root: Path | None = None) -> bool:
    """Ask systemd whether any managed unit or drop-in changed on disk.

    A daemon-reload re-reads every user unit and costs seconds on a loaded
    host; every restart used to issue one even when nothing had changed.
    systemd tracks edits itself (NeedDaemonReload), including drop-ins written
    by other owners such as the Tailnet selector policy. A unit systemd has
    never loaded reports LoadState=not-found and also requires a reload.
    """
    if not unit_names:
        return False
    try:
        result = run_systemctl(
            "show", "--property=Id,LoadState,NeedDaemonReload", *unit_names,
            check=False, project_root=project_root,
        )
    except (FileNotFoundError, OSError):
        return True
    if result.returncode != 0:
        return True
    for line in result.stdout.splitlines():
        if line in ("NeedDaemonReload=yes", "LoadState=not-found"):
            return True
    return False


def ensure_target_enabled(project_root: Path | None = None, runtime_mode: str | None = None) -> None:
    run_systemctl("enable", runtime_target_unit(runtime_mode), project_root=project_root)


def ensure_mobile_update_publisher_running(
    project_root: Path | None = None,
    *,
    restart: bool = False,
) -> None:
    root = (project_root or get_project_root()).resolve()
    run_systemctl("enable", MOBILE_UPDATE_PUBLISHER_SERVICE, project_root=root)
    if restart:
        run_systemctl("restart", MOBILE_UPDATE_PUBLISHER_SERVICE, project_root=root)
    elif not service_is_active(MOBILE_UPDATE_PUBLISHER_SERVICE, project_root=root):
        run_systemctl("start", MOBILE_UPDATE_PUBLISHER_SERVICE, project_root=root)
    wait_for_http(
        MOBILE_UPDATE_PUBLISHER_HEALTH_URL,
        timeout_seconds=DEFAULT_HTTP_WAIT_TIMEOUT_SECONDS,
    )


def _mobile_update_publisher_revision() -> str | None:
    """Revision the running publisher reports, or None when it is not answering."""
    try:
        with urllib.request.urlopen(MOBILE_UPDATE_PUBLISHER_HEALTH_URL, timeout=2) as response:
            payload = json.load(response)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None
    build = payload.get("build") if isinstance(payload, dict) else None
    revision = build.get("revision") if isinstance(build, dict) else None
    return revision if isinstance(revision, str) else None


def service_is_active(service_name: str, project_root: Path | None = None) -> bool:
    try:
        result = run_systemctl("is-active", service_name, check=False, project_root=project_root)
    except (FileNotFoundError, OSError):
        return False
    return result.returncode == 0 and result.stdout.strip() == "active"


def read_pid_cmdline(pid: int) -> str:
    return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()


def read_pid_cwd(pid: int) -> str | None:
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return None


def read_pid_cgroup(pid: int) -> str:
    return Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8")


def is_biomodstack_api_process(cmdline: str, cwd: str | None, project_root: Path | None = None) -> bool:
    root = (project_root or get_project_root()).resolve()
    api_dir = str(root / "platform" / "api")
    cmd = cmdline.strip()
    if "uvicorn" not in cmd or "main:app" not in cmd:
        return False
    dev_port = runtime_api_port(DEV_RUNTIME_MODE, project_root=root)
    prod_port = runtime_api_port(CONTAINER_RUNTIME_MODE, project_root=root)
    port_markers = (
        f"--port {dev_port}",
        f"--port={dev_port}",
        f"--port {prod_port}",
        f"--port={prod_port}",
    )
    if not any(marker in cmd for marker in port_markers):
        return False
    if api_dir in cmd:
        return True
    return cwd == api_dir


def is_biomodstack_frontend_process(cmdline: str, cwd: str | None, project_root: Path | None = None) -> bool:
    root = (project_root or get_project_root()).resolve()
    frontend_dir = str(root / "platform" / "frontend")
    cmd = cmdline.strip()
    frontend_port = runtime_frontend_port(DEV_RUNTIME_MODE, project_root=root)
    if f"--port {frontend_port}" not in cmd and f"--port={frontend_port}" not in cmd:
        return False
    if any(token in cmd for token in ("vite", "npm run dev", "vite.js")) and frontend_dir in cmd:
        return True
    return cwd == frontend_dir and any(token in cmd for token in ("vite", "npm run dev", "node "))


def is_biomodstack_workflow_adapter_process(
    cmdline: str,
    cwd: str | None,
    project_root: Path | None = None,
    *,
    lane: str | None = None,
) -> bool:
    root = (project_root or get_project_root()).resolve()
    api_dir = str(root / "platform" / "api")
    cmd = cmdline.strip()
    expected_port = (
        workflow_adapter_port_for_lane(lane)
        if lane is not None
        else WORKFLOW_ADAPTER_PORT
    )
    port_markers = (f"--port {expected_port}", f"--port={expected_port}")
    if "workflow_adapter_app:app" not in cmd or not any(marker in cmd for marker in port_markers):
        return False
    return api_dir in cmd or cwd == api_dir


def _docker_container_id_for_pid(pid: int) -> str | None:
    try:
        cgroup = read_pid_cgroup(pid)
    except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
        return None
    for pattern in (
        r"/docker/([0-9a-f]{12,64})(?:/|$)",
        r"docker-([0-9a-f]{12,64})\.scope",
    ):
        match = re.search(pattern, cgroup)
        if match:
            return match.group(1)
    return None


def _docker_container_labels(container_id: str) -> dict[str, str]:
    try:
        result = subprocess.run(
            ["docker", "inspect", container_id, "--format", "{{json .Config.Labels}}"],
            check=False,
            capture_output=True,
            text=True,
        )
    except (FileNotFoundError, OSError):
        return {}
    if result.returncode != 0:
        return {}
    payload = result.stdout.strip()
    if not payload or payload == "null":
        return {}
    try:
        labels = json.loads(payload)
    except json.JSONDecodeError:
        return {}
    if not isinstance(labels, dict):
        return {}
    return {str(key): str(value) for key, value in labels.items()}


def _truthy_env(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def current_process_is_core_runtime_api() -> bool:
    return _truthy_env(os.getenv("BMS_CORE_RUNTIME_MODE")) or os.getenv("BMS_RUNTIME_MODE") == CONTAINER_RUNTIME_MODE


def pid_is_current_core_runtime_api(pid: int) -> bool:
    return pid == os.getpid() and current_process_is_core_runtime_api()


def pid_is_biomodstack_runtime_container(pid: int, kind: str, project_root: Path | None = None) -> bool:
    root = (project_root or get_project_root()).resolve()
    expected_service = {
        "api": "bms-api",
        "frontend": "bms-web",
        "cpu-power": "bms-cpu-power",
        "host-agent": "bms-host-agent",
    }.get(kind)
    if expected_service is None:
        raise ValueError(f"Unknown listener kind: {kind}")

    if kind == "api" and pid_is_current_core_runtime_api(pid):
        # Inside the host-networked API container, PID/cgroup namespace visibility
        # may not expose the Docker container id. The process environment is the
        # authoritative ownership marker for the currently serving API.
        return True

    container_id = _docker_container_id_for_pid(pid)
    if not container_id:
        return False
    labels = _docker_container_labels(container_id)
    config_files = {
        entry.strip()
        for entry in labels.get("com.docker.compose.project.config_files", "").split(",")
        if entry.strip()
    }
    return (
        labels.get("com.docker.compose.service") == expected_service
        and labels.get("com.docker.compose.project.working_dir") == str(root)
        and str(root / "compose.core-runtime.yml") in config_files
    )


def docker_service_publishes_port(service: str, port: int, project_root: Path | None = None) -> bool:
    root = (project_root or get_project_root()).resolve()
    try:
        result = subprocess.run(
            ["docker", "ps", "--filter", f"publish={port}", "--format", "{{.ID}}"],
            check=False,
            capture_output=True,
            text=True,
        )
    except (FileNotFoundError, OSError):
        return False
    if result.returncode != 0:
        return False
    for container_id in result.stdout.splitlines():
        labels = _docker_container_labels(container_id.strip())
        if (
            labels.get("com.docker.compose.service") == service
            and labels.get("com.docker.compose.project.working_dir") == str(root)
        ):
            return True
    return False


def docker_compose_service_is_running(service: str, project_root: Path | None = None) -> bool:
    """Verify a running Compose service when an unprivileged listener scan sees no PID."""
    root = (project_root or get_project_root()).resolve()
    try:
        result = subprocess.run(
            [
                "docker",
                "ps",
                "--filter",
                f"label=com.docker.compose.service={service}",
                "--format",
                "{{.ID}}",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
    except (FileNotFoundError, OSError):
        return False
    if result.returncode != 0:
        return False
    expected_config = str(root / "compose.core-runtime.yml")
    for container_id in result.stdout.splitlines():
        labels = _docker_container_labels(container_id.strip())
        config_files = {
            item.strip()
            for item in labels.get("com.docker.compose.project.config_files", "").split(",")
            if item.strip()
        }
        if (
            labels.get("com.docker.compose.service") == service
            and labels.get("com.docker.compose.project.working_dir") == str(root)
            and expected_config in config_files
        ):
            return True
    return False


def _parse_pid_tokens(text: str) -> list[int]:
    seen: set[int] = set()
    parsed: list[int] = []
    for token in re.findall(r"\b\d+\b", text):
        pid = int(token)
        if pid in seen:
            continue
        seen.add(pid)
        parsed.append(pid)
    return parsed


def listener_pids(port: int) -> list[int]:
    try:
        result = subprocess.run(
            ["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode in (0, 1):
            return _parse_pid_tokens(result.stdout)
    except FileNotFoundError:
        pass

    try:
        result = subprocess.run(
            ["fuser", "-n", "tcp", str(port)],
            check=False,
            capture_output=True,
            text=True,
        )
        combined_output = f"{result.stdout}\n{result.stderr}".replace(f"{port}/tcp:", " ")
        pids = _parse_pid_tokens(combined_output)
        if pids or result.returncode in (0, 1):
            return pids
    except FileNotFoundError:
        pass

    pids = _listener_pids_from_proc(port)
    if pids:
        return pids

    return []


def _listener_pids_from_proc(port: int) -> list[int]:
    listen_inodes: set[str] = set()
    for proc_net in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")):
        try:
            lines = proc_net.read_text(encoding="utf-8").splitlines()[1:]
        except (FileNotFoundError, PermissionError, OSError):
            continue
        for line in lines:
            parts = line.split()
            if len(parts) < 10:
                continue
            local_address, state, inode = parts[1], parts[3], parts[9]
            try:
                local_port = int(local_address.rsplit(":", 1)[1], 16)
            except (IndexError, ValueError):
                continue
            if local_port == port and state == "0A":
                listen_inodes.add(inode)
    if not listen_inodes:
        return []

    pids: list[int] = []
    for pid_dir in Path("/proc").iterdir():
        if not pid_dir.name.isdigit():
            continue
        fd_dir = pid_dir / "fd"
        try:
            fds = list(fd_dir.iterdir())
        except (FileNotFoundError, PermissionError, ProcessLookupError, OSError):
            continue
        for fd in fds:
            try:
                target = os.readlink(fd)
            except (FileNotFoundError, PermissionError, ProcessLookupError, OSError):
                continue
            if target.startswith("socket:[") and target[8:-1] in listen_inodes:
                pids.append(int(pid_dir.name))
                break
    return sorted(set(pids))


def read_pid_ppid(pid: int) -> int | None:
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("PPid:"):
                return int(line.split()[1])
    except (FileNotFoundError, ProcessLookupError, PermissionError, ValueError, OSError):
        return None
    return None


def matching_process_chain(
    pid: int,
    matcher,
    project_root: Path | None = None,
) -> list[int]:
    root = (project_root or get_project_root()).resolve()
    matches: list[int] = []
    seen: set[int] = set()
    current: int | None = pid
    while current and current > 1 and current not in seen:
        seen.add(current)
        try:
            cmdline = read_pid_cmdline(current)
        except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
            cmdline = ""
        cwd = read_pid_cwd(current)
        if matcher(cmdline, cwd, root):
            matches.append(current)
        current = read_pid_ppid(current)
    return matches


def _terminate_pid(pid: int, grace_seconds: float = 8.0) -> None:
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return

    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline:
        if not Path(f"/proc/{pid}").exists():
            return
        time.sleep(0.1)

    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return


def cleanup_legacy_listener(
    kind: str,
    project_root: Path | None = None,
    runtime_mode: str | None = None,
) -> None:
    root = (project_root or get_project_root()).resolve()
    if kind == "api":
        mode = resolve_runtime_mode(runtime_mode or DEV_RUNTIME_MODE)
        port = runtime_api_port(mode, project_root=root)
        matcher = is_biomodstack_api_process
    elif kind == "frontend":
        port = runtime_frontend_port(DEV_RUNTIME_MODE, project_root=root)
        matcher = is_biomodstack_frontend_process
    else:
        raise ValueError(f"Unknown listener kind: {kind}")

    kill_targets: list[int] = []
    seen_targets: set[int] = set()
    for pid in listener_pids(port):
        if pid_is_biomodstack_runtime_container(pid, kind, root):
            # A host-networked core-runtime container can show up as a plain
            # uvicorn/node listener on the host port. It is BioModStack-owned,
            # not a foreign process, and legacy cleanup must not surface a
            # misleading "non-BioModStack process" error for it.
            continue
        chain = matching_process_chain(pid, matcher, root)
        if not chain:
            try:
                cmdline = read_pid_cmdline(pid)
            except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
                cmdline = ""
            raise ServiceManagerError(
                f"Port {port} is occupied by a non-BioModStack process (pid {pid}): {cmdline or '(cmdline unavailable)'}"
            )
        for target_pid in reversed(chain):
            if target_pid in seen_targets:
                continue
            seen_targets.add(target_pid)
            kill_targets.append(target_pid)

    for pid in kill_targets:
        _terminate_pid(pid)


def wait_for_http(url: str, timeout_seconds: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            time.sleep(0.5)
            continue
    raise ServiceManagerError(f"Timed out waiting for {url}: {last_error}")


def should_cleanup_legacy_listeners_before_start(
    runtime_mode: str | None = None,
    project_root: Path | None = None,
) -> bool:
    mode = resolve_runtime_mode(runtime_mode)
    if all(service_is_active(name, project_root=project_root) for name in runtime_service_names(mode)):
        return False
    if mode != CONTAINER_RUNTIME_MODE:
        return True

    root = (project_root or get_project_root()).resolve()
    runtime_listener_found = False
    for kind, port in (("api", API_PORT),):
        pids = listener_pids(port)
        if not pids:
            continue
        runtime_listener_found = True
        if not all(pid_is_biomodstack_runtime_container(pid, kind, root) for pid in pids):
            return True
    return not runtime_listener_found


def runtime_http_wait_timeout_seconds(runtime_mode: str | None = None) -> float:
    mode = resolve_runtime_mode(runtime_mode)
    if mode == DEV_RUNTIME_MODE:
        # Development adapter staging can exceed the ordinary health window.
        return DEV_HTTP_WAIT_TIMEOUT_SECONDS
    if mode == CONTAINER_RUNTIME_MODE:
        return CONTAINER_HTTP_WAIT_TIMEOUT_SECONDS
    return DEFAULT_HTTP_WAIT_TIMEOUT_SECONDS


@serialized_lifecycle_operation
def start_all(
    project_root: Path | None = None,
    runtime_mode: str | None = None,
    *,
    skip_api_wait: bool = False,
    skip_workflow_adapter_wait: bool = False,
) -> None:
    root = (project_root or get_project_root()).resolve()
    mode = resolve_runtime_mode(runtime_mode)
    snapshot = install_profile_snapshot(project_root=root)
    resolved = snapshot.get("resolved", {}) if isinstance(snapshot, Mapping) else {}
    if not isinstance(resolved, Mapping):
        resolved = {}
    _assert_runtime_port_contract(resolved)
    assert_runtime_listener_preflight(root, mode)
    frontend_url = runtime_frontend_url(mode, project_root=root)
    wait_timeout_seconds = runtime_http_wait_timeout_seconds(mode)
    ensure_user_units(root, runtime_mode=mode)

    if mode == DEV_RUNTIME_MODE:
        services_to_start: list[str] = []
        if not service_is_active(DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE, project_root=root):
            services_to_start.append(DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE)
        if not service_is_active(TELEMETRY_SERVICE, project_root=root):
            services_to_start.append(TELEMETRY_SERVICE)
        if not service_is_active(API_SERVICE, project_root=root) and not url_is_ready(runtime_api_health_url(mode, project_root=root)):
            services_to_start.append(API_SERVICE)
        if not service_is_active(WORKER_SERVICE, project_root=root):
            services_to_start.append(WORKER_SERVICE)
        if not service_is_active(FRONTEND_SERVICE, project_root=root):
            services_to_start.append(FRONTEND_SERVICE)
        if services_to_start:
            run_systemctl("start", *services_to_start, DEV_TARGET_UNIT, project_root=root)
        if not skip_workflow_adapter_wait:
            wait_for_http(
                workflow_adapter_health_url_for_lane(DEVELOPMENT_LANE),
                timeout_seconds=wait_timeout_seconds,
            )
        if not skip_api_wait:
            wait_for_http(runtime_api_health_url(mode, project_root=root), timeout_seconds=wait_timeout_seconds)
        wait_for_http(frontend_url, timeout_seconds=wait_timeout_seconds)
        ensure_mobile_update_publisher_running(root)
        return

    ensure_target_enabled(root, runtime_mode=mode)
    runtime_services_active = service_is_active(TELEMETRY_SERVICE, project_root=root) and all(
        service_is_active(name, project_root=root) for name in runtime_service_names(mode)
    )
    if runtime_services_active and not (
        url_is_ready(runtime_api_health_url(mode, project_root=root)) and url_is_ready(frontend_url)
    ):
        raise ServiceManagerError(
            "Stable runtime units are active but HTTP readiness is down. Automatic lifecycle restart is disabled; "
            "inspect the runtime supervisor blocked-state/incident diagnostics or issue an explicit restart."
        )
    run_systemctl("start", TELEMETRY_SERVICE, *runtime_service_names(mode), TARGET_UNIT, project_root=root)
    if not skip_workflow_adapter_wait:
        wait_for_http(
            workflow_adapter_health_url_for_lane(
                PRODUCTION_LANE if mode == CONTAINER_RUNTIME_MODE else DEVELOPMENT_LANE
            ),
            timeout_seconds=wait_timeout_seconds,
        )
    if not skip_api_wait:
        wait_for_http(runtime_api_health_url(mode, project_root=root), timeout_seconds=wait_timeout_seconds)
    wait_for_http(frontend_url, timeout_seconds=wait_timeout_seconds)


@serialized_lifecycle_operation
def start_runtime_target(
    target: str | None = None,
    project_root: Path | None = None,
    *,
    skip_api_wait: bool = False,
    skip_workflow_adapter_wait: bool = False,
) -> None:
    normalized = str(target or "prod").strip().lower()
    wait_kwargs = {
        "skip_api_wait": skip_api_wait,
        "skip_workflow_adapter_wait": skip_workflow_adapter_wait,
    }
    if normalized in {"prod", "production", "stable", CONTAINER_RUNTIME_MODE}:
        start_all(project_root=project_root, runtime_mode=CONTAINER_RUNTIME_MODE, **wait_kwargs)
        return
    if normalized == DEV_RUNTIME_MODE:
        start_all(project_root=project_root, runtime_mode=DEV_RUNTIME_MODE, **wait_kwargs)
        return
    if normalized == "both":
        start_all(project_root=project_root, runtime_mode=CONTAINER_RUNTIME_MODE, **wait_kwargs)
        start_all(project_root=project_root, runtime_mode=DEV_RUNTIME_MODE, **wait_kwargs)
        return
    raise ServiceManagerError("Unknown BioModStack runtime target '{target}'. Expected dev, prod, or both".format(target=target))


@serialized_lifecycle_operation
def stop_all(project_root: Path | None = None, runtime_mode: str | None = None) -> None:
    root = (project_root or get_project_root()).resolve()
    mode = resolve_runtime_mode(runtime_mode)
    try:
        ensure_user_units(root, runtime_mode=mode)
    except (ServiceManagerError, OSError, RuntimeError, ValueError):
        # Stopping must remain possible even when configuration or prerequisites are damaged.
        pass

    if mode == CONTAINER_RUNTIME_MODE:
        run_systemctl("stop", TARGET_UNIT, check=False, project_root=root)
        run_systemctl(
            "stop",
            PRODUCTION_WORKFLOW_ADAPTER_SERVICE,
            CORE_RUNTIME_SERVICE,
            check=False,
            project_root=root,
        )
        return

    run_systemctl("stop", DEV_TARGET_UNIT, FRONTEND_SERVICE, WORKER_SERVICE, check=False, project_root=root)
    cleanup_legacy_listener("frontend", root)
    if service_is_active(API_SERVICE, project_root=root):
        run_systemctl("stop", API_SERVICE, check=False, project_root=root)
        cleanup_legacy_listener("api", root, runtime_mode=mode)
    else:
        dev_api_pids = listener_pids(runtime_api_port(mode, project_root=root))
        if any(matching_process_chain(pid, is_biomodstack_api_process, root) for pid in dev_api_pids):
            cleanup_legacy_listener("api", root, runtime_mode=mode)


@serialized_lifecycle_operation
def restart_all(project_root: Path | None = None, runtime_mode: str | None = None) -> None:
    root = (project_root or get_project_root()).resolve()
    mode = resolve_runtime_mode(runtime_mode)
    frontend_url = runtime_frontend_url(mode, project_root=root)
    wait_timeout_seconds = runtime_http_wait_timeout_seconds(mode)
    assert_runtime_listener_preflight(root, mode)
    if mode == DEV_RUNTIME_MODE:
        # Rewrite the adapter's Tailnet selector drop-in before the reload so
        # the adapter starts once on the new revision (see the function).
        import biomodstack_tailnet

        try:
            biomodstack_tailnet.refresh_installed_adapter_control_policy(root)
        except biomodstack_tailnet.TailnetEnvironmentError:
            pass  # Not the canonical Development checkout: the oneshot owns it.
    ensure_user_units(root, runtime_mode=mode)

    if mode == DEV_RUNTIME_MODE:
        local_api_active = service_is_active(API_SERVICE, project_root=root)
        run_systemctl("restart", TELEMETRY_SERVICE, project_root=root)
        run_systemctl("stop", DEV_TARGET_UNIT, FRONTEND_SERVICE, WORKER_SERVICE, check=False, project_root=root)
        cleanup_legacy_listener("frontend", root)
        services_to_start: list[str] = []
        if local_api_active or not url_is_ready(runtime_api_health_url(mode, project_root=root)):
            run_systemctl("stop", API_SERVICE, check=False, project_root=root)
            cleanup_legacy_listener("api", root, runtime_mode=mode)
            services_to_start.append(API_SERVICE)
        services_to_start.append(WORKER_SERVICE)
        services_to_start.append(FRONTEND_SERVICE)
        # An operator restart is deliberate: clear systemd's crash-loop counter so
        # back-to-back deploys do not trip StartLimitBurst on the adapter or API.
        run_systemctl(
            "reset-failed", DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE, *services_to_start,
            check=False, project_root=root,
        )
        run_systemctl("start", *services_to_start, DEV_TARGET_UNIT, project_root=root)
        wait_for_http(
            workflow_adapter_health_url_for_lane(DEVELOPMENT_LANE),
            timeout_seconds=wait_timeout_seconds,
        )
        wait_for_http(runtime_api_health_url(mode, project_root=root), timeout_seconds=wait_timeout_seconds)
        wait_for_http(frontend_url, timeout_seconds=wait_timeout_seconds)
        # Restart the publisher only when it serves another revision. Each
        # restart also pulls in the global Tailnet oneshot, whose listener
        # ownership check runs a privileged helper container (median 17 s).
        ensure_mobile_update_publisher_running(
            root, restart=_mobile_update_publisher_revision() != git_build_identity(root)["revision"],
        )
        return

    ensure_target_enabled(root, runtime_mode=mode)
    run_systemctl("stop", TARGET_UNIT, check=False, project_root=root)
    run_systemctl(
        "stop",
        PRODUCTION_WORKFLOW_ADAPTER_SERVICE,
        CORE_RUNTIME_SERVICE,
        check=False,
        project_root=root,
    )
    run_systemctl("reset-failed", *runtime_service_names(mode), check=False, project_root=root)
    run_systemctl("start", TELEMETRY_SERVICE, *runtime_service_names(mode), TARGET_UNIT, project_root=root)
    wait_for_http(
        workflow_adapter_health_url_for_lane(PRODUCTION_LANE),
        timeout_seconds=wait_timeout_seconds,
    )
    wait_for_http(runtime_api_health_url(mode, project_root=root), timeout_seconds=wait_timeout_seconds)
    wait_for_http(frontend_url, timeout_seconds=wait_timeout_seconds)


@serialized_lifecycle_operation
def start_api(project_root: Path | None = None, runtime_mode: str | None = None) -> None:
    root = (project_root or get_project_root()).resolve()
    mode = resolve_runtime_mode(runtime_mode)
    wait_timeout_seconds = runtime_http_wait_timeout_seconds(mode)
    assert_runtime_listener_preflight(root, mode)
    ensure_user_units(root, runtime_mode=mode)

    if mode == CONTAINER_RUNTIME_MODE:
        ensure_target_enabled(root, runtime_mode=mode)
        api_pids = listener_pids(runtime_api_port(mode, project_root=root))
        if api_pids and all(pid_is_biomodstack_runtime_container(pid, "api", root) for pid in api_pids):
            wait_for_http(runtime_api_health_url(mode, project_root=root), timeout_seconds=wait_timeout_seconds)
            return
        run_core_runtime_script("up", "--no-deps", "bms-api", project_root=root)
        wait_for_http(runtime_api_health_url(mode, project_root=root), timeout_seconds=wait_timeout_seconds)
        return

    services_to_start: list[str] = []
    if not service_is_active(DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE, project_root=root):
        services_to_start.append(DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE)
    if not service_is_active(API_SERVICE, project_root=root):
        services_to_start.append(API_SERVICE)
    if services_to_start:
        run_systemctl("start", *services_to_start, project_root=root)
    wait_for_http(
        workflow_adapter_health_url_for_lane(DEVELOPMENT_LANE),
        timeout_seconds=wait_timeout_seconds,
    )
    wait_for_http(runtime_api_health_url(mode, project_root=root), timeout_seconds=wait_timeout_seconds)


@serialized_lifecycle_operation
def stop_api(project_root: Path | None = None, runtime_mode: str | None = None) -> None:
    root = (project_root or get_project_root()).resolve()
    mode = resolve_runtime_mode(runtime_mode)
    ensure_user_units(root, runtime_mode=mode)

    if mode == CONTAINER_RUNTIME_MODE:
        run_core_runtime_script("stop", "bms-api", project_root=root)
        return

    run_systemctl("stop", API_SERVICE, check=False, project_root=root)
    cleanup_legacy_listener("api", root, runtime_mode=mode)


@serialized_lifecycle_operation
def restart_api(project_root: Path | None = None, runtime_mode: str | None = None) -> None:
    root = (project_root or get_project_root()).resolve()
    mode = resolve_runtime_mode(runtime_mode)
    wait_timeout_seconds = runtime_http_wait_timeout_seconds(mode)
    assert_runtime_listener_preflight(root, mode)
    ensure_user_units(root, runtime_mode=mode)
    if mode == CONTAINER_RUNTIME_MODE:
        run_core_runtime_script("restart", "bms-api", project_root=root)
    elif service_is_active(API_SERVICE, project_root=root):
        run_systemctl("stop", API_SERVICE, check=False, project_root=root)
        cleanup_legacy_listener("api", root, runtime_mode=mode)
        run_systemctl("start", API_SERVICE, project_root=root)
    else:
        cleanup_legacy_listener("api", root, runtime_mode=mode)
        run_systemctl("start", API_SERVICE, project_root=root)
    wait_for_http(runtime_api_health_url(mode, project_root=root), timeout_seconds=wait_timeout_seconds)


def status_lines(project_root: Path | None = None, runtime_mode: str | None = None) -> list[str]:
    root = (project_root or get_project_root()).resolve()
    mode = resolve_runtime_mode(runtime_mode)
    descriptor = runtime_descriptor(project_root=root, runtime_mode=mode)
    api_health_url = runtime_api_health_url(mode, project_root=root)
    if mode == CONTAINER_RUNTIME_MODE:
        return [
            f"Runtime: {'active' if descriptor['runtime_active'] else 'inactive'} ({CORE_RUNTIME_SERVICE})",
            f"Workflow adapter: {'ready' if descriptor['health']['adapter_ready'] else 'not ready'} ({PRODUCTION_WORKFLOW_ADAPTER_HEALTH_URL})",
            f"API: {'ready' if descriptor['health']['api_ready'] else 'not ready'} ({api_health_url})",
            f"Frontend: {'ready' if descriptor['health']['frontend_ready'] else 'not ready'} ({descriptor['frontend_url']})",
            f"Workflow adapter log: {PRODUCTION_WORKFLOW_ADAPTER_LOG}",
            f"Runtime log: {CORE_RUNTIME_LOG}",
        ]

    services_by_name = {item["name"]: item["active"] for item in descriptor["services"]}
    worker_unit_state = "active" if services_by_name.get(WORKER_SERVICE, False) else "inactive"
    frontend_unit_state = "unit active" if services_by_name.get(FRONTEND_SERVICE, False) else "unit inactive"
    return [
        f"API: {'ready' if descriptor['health']['api_ready'] else 'not ready'} ({api_health_url})",
        f"Worker: {worker_unit_state} ({WORKER_SERVICE})",
        f"Frontend: {'ready' if descriptor['health']['frontend_ready'] else 'not ready'} ({FRONTEND_SERVICE} {frontend_unit_state}; {descriptor['frontend_url']})",
        f"API log: {API_LOG}",
        f"Worker log: {WORKER_LOG}",
        f"Frontend log: {FRONTEND_LOG}",
    ]
