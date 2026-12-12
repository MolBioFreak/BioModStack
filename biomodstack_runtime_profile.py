from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlparse

INSTALL_PROFILE_FILENAME = "install_profile.json"
CORE_RUNTIME_ENV_FILENAME = "core-runtime.env"
COMPAT_ENV_FILENAME = "env.sh"

DEFAULT_CONTAINER_STATE_PATH = "/var/lib/biomodstack"
BMS_PORT_REGISTRY: dict[str, int] = {
    "production_api": 18000,
    "development_workflow_adapter": 18001,
    "production_workflow_adapter": 18101,
    "development_api": 18002,
    "mobile_update_publisher": 18003,
    "production_web": 18080,
    "production_tailnet_proxy": 18081,
    "development_web": 18082,
    "atomworks_studio": 18092,
    "stats_web": 18180,
    "stats_api": 18181,
    "cpu_collector": 18797,
    "mk1d_host_agent": 18798,
}
DEFAULT_API_HOST_PORT = BMS_PORT_REGISTRY["production_api"]
DEFAULT_DEVELOPMENT_WORKFLOW_ADAPTER_PORT = BMS_PORT_REGISTRY["development_workflow_adapter"]
DEFAULT_PRODUCTION_WORKFLOW_ADAPTER_PORT = BMS_PORT_REGISTRY["production_workflow_adapter"]
# Compatibility constant for unqualified callers. Lane-aware code must use
# one of the explicit Development or Production constants above.
DEFAULT_WORKFLOW_ADAPTER_PORT = DEFAULT_PRODUCTION_WORKFLOW_ADAPTER_PORT
DEFAULT_DEV_API_HOST_PORT = BMS_PORT_REGISTRY["development_api"]
DEFAULT_MOBILE_UPDATE_PUBLISHER_PORT = BMS_PORT_REGISTRY["mobile_update_publisher"]
DEFAULT_WEB_HOST_PORT = BMS_PORT_REGISTRY["production_web"]
DEFAULT_TAILNET_PROXY_PORT = BMS_PORT_REGISTRY["production_tailnet_proxy"]
DEFAULT_DEV_WEB_HOST_PORT = BMS_PORT_REGISTRY["development_web"]
DEFAULT_ATOMWORKS_STUDIO_PORT = BMS_PORT_REGISTRY["atomworks_studio"]
DEFAULT_STATS_WEB_PORT = BMS_PORT_REGISTRY["stats_web"]
DEFAULT_STATS_API_PORT = BMS_PORT_REGISTRY["stats_api"]
DEFAULT_CPU_POWER_PORT = BMS_PORT_REGISTRY["cpu_collector"]
DEFAULT_HOST_AGENT_PORT = BMS_PORT_REGISTRY["mk1d_host_agent"]
DEFAULT_CORS_ORIGINS = [
    "http://127.0.0.1",
    f"http://127.0.0.1:{DEFAULT_DEV_WEB_HOST_PORT}",
    "http://127.0.0.1:18080",
    "http://localhost",
    "https://localhost",
    "https://tauri.localhost",
    f"http://localhost:{DEFAULT_DEV_WEB_HOST_PORT}",
    "http://localhost:18080",
    f"https://localhost:{DEFAULT_DEV_WEB_HOST_PORT}",
    "https://127.0.0.1",
]
DEFAULT_DEVELOPMENT_WORKFLOW_ADAPTER_URL = f"http://127.0.0.1:{DEFAULT_DEVELOPMENT_WORKFLOW_ADAPTER_PORT}"
DEFAULT_PRODUCTION_WORKFLOW_ADAPTER_URL = f"http://127.0.0.1:{DEFAULT_PRODUCTION_WORKFLOW_ADAPTER_PORT}"
# The unqualified URL is retained for old callers and now denotes the stable
# Production control plane. New code must select a lane explicitly.
DEFAULT_WORKFLOW_ADAPTER_URL = DEFAULT_PRODUCTION_WORKFLOW_ADAPTER_URL
DEFAULT_COMPOSE_PROJECT_NAME = "biomodstack-core-runtime"

# Migrate only listener defaults that this repository historically owned. Do
# not rewrite arbitrary ports (notably native ONT/MinKNOW listeners).
_LEGACY_PORT_MIGRATIONS = {
    "api_host_port": {8000: DEFAULT_API_HOST_PORT},
    "dev_api_host_port": {8002: DEFAULT_DEV_API_HOST_PORT},
    "dev_web_host_port": {5173: DEFAULT_DEV_WEB_HOST_PORT},
}
_LEGACY_CONFIG_MIGRATIONS = {
    "workflow_adapter_url": {"http://127.0.0.1:8001": DEFAULT_PRODUCTION_WORKFLOW_ADAPTER_URL},
}
_LEGACY_CORS_ORIGIN_MIGRATIONS = {
    "http://127.0.0.1:5173": "http://127.0.0.1:18082",
    "http://localhost:5173": "http://localhost:18082",
    "https://localhost:5173": "https://localhost:18082",
}

_PATH_FIELDS = (
    "development_project_root",
    "production_project_root",
    "data_root",
    "results_dir",
    "inputs_dir",
    "db_path",
    "container_dir",
    "dev_data_root",
    "dev_results_dir",
    "weights_root",
    "colabfold_db",
    "msa_cache_dir",
    "sabdab_cache_dir",
    "work_dir",
    "analysis_cache_dir",
)
_CONFIG_FIELDS = (
    "container_state_path",
    "inputs_container_path",
    "db_container_path",
    "workflow_adapter_url",
    "development_workflow_adapter_url",
    "production_workflow_adapter_url",
    "compose_project_name",
    "api_image",
    "web_image",
    "host_agent_image",
    "cpu_power_image",
)
_IMAGE_ENV_FIELDS = {
    "api_image": "BMS_API_IMAGE",
    "web_image": "BMS_WEB_IMAGE",
    "host_agent_image": "BMS_HOST_AGENT_IMAGE",
    "cpu_power_image": "BMS_CPU_POWER_IMAGE",
}
_INT_FIELDS = ("api_host_port", "dev_api_host_port", "dev_web_host_port", "web_host_port")
# Host-side operational endpoints; application surfaces may never claim them.
RESERVED_AUXILIARY_PORTS: dict[int, str] = {
    DEFAULT_DEVELOPMENT_WORKFLOW_ADAPTER_PORT: "Development workflow adapter",
    DEFAULT_PRODUCTION_WORKFLOW_ADAPTER_PORT: "Production workflow adapter",
    DEFAULT_MOBILE_UPDATE_PUBLISHER_PORT: "Mobile update publisher",
    DEFAULT_TAILNET_PROXY_PORT: "Production Tailnet proxy",
    DEFAULT_ATOMWORKS_STUDIO_PORT: "AtomWorks Studio",
    DEFAULT_STATS_WEB_PORT: "Stats web",
    DEFAULT_STATS_API_PORT: "Stats API",
    DEFAULT_CPU_POWER_PORT: "CPU telemetry",
    DEFAULT_HOST_AGENT_PORT: "Mk1D host agent",
}
_FEATURE_DEFAULTS = {
    "bioxp": True,
    "molecular_dynamics": False,
    "ngs_ont": True,
    "stats": True,
    "protein_compute": True,
}
_FEATURE_ALIASES = {
    "ont": "ngs_ont",
    "sequencing": "ngs_ont",
    "bms_sequencing": "ngs_ont",
}
_FEATURE_ENV_NAMES = {
    "bioxp": "BMS_FEATURE_BIOXP",
    "molecular_dynamics": "BMS_FEATURE_MOLECULAR_DYNAMICS",
    "ngs_ont": "BMS_FEATURE_NGS_ONT",
    "stats": "BMS_FEATURE_STATS",
    "protein_compute": "BMS_FEATURE_PROTEIN_COMPUTE",
}
_FEATURE_ENV_ALIASES: dict[str, tuple[str, ...]] = {
    "ngs_ont": ("BMS_FEATURE_NGS_ONT", "BMS_FEATURE_SEQUENCING"),
}


def _resolve_path(value: str) -> Path:
    return Path(os.path.expanduser(value)).resolve()


def _normalize_optional_path(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return str(_resolve_path(text))


def _normalize_optional_string(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _normalize_optional_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


def _normalize_optional_bool(value: object) -> bool | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Cannot parse boolean value: {value!r}")


def _normalize_feature_key(value: object) -> str:
    key = str(value).strip().lower().replace("-", "_")
    return _FEATURE_ALIASES.get(key, key)


def _normalize_optional_features(value: object) -> dict[str, bool] | None:
    if value is None or value == "":
        return None
    if not isinstance(value, Mapping):
        raise ValueError("features must be a mapping of feature names to booleans")

    normalized: dict[str, bool] = {}
    for raw_key, raw_value in value.items():
        key = _normalize_feature_key(raw_key)
        if key not in _FEATURE_DEFAULTS:
            continue
        parsed = _normalize_optional_bool(raw_value)
        if parsed is not None:
            normalized[key] = parsed
    return normalized or None


def _read_tools_sequencing_selection() -> bool | None:
    """Backward-compatible read fallback from tools-v2/tools-v1 selection.json."""
    config_dir = get_biomodstack_config_dir()
    for rel in ("tools-v2/selection.json", "tools-v1/selection.json"):
        path = config_dir / rel
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, Mapping):
            continue
        modules = payload.get("modules")
        if isinstance(modules, list):
            normalized = {_normalize_feature_key(m) for m in modules if isinstance(m, str)}
            return "ngs_ont" in normalized
    return None


def explicit_feature_env(feature_name: str, environ: Mapping[str, str] | None = None) -> bool | None:
    """Return explicit environment override for a feature, or None if unset."""
    key = _normalize_feature_key(feature_name)
    if key not in _FEATURE_DEFAULTS:
        raise ValueError(f"unknown BioModStack install feature: {feature_name}")
    env = os.environ if environ is None else environ
    env_names = _FEATURE_ENV_ALIASES.get(key, (_FEATURE_ENV_NAMES[key],))
    for env_name in env_names:
        raw = env.get(env_name)
        if raw is None or str(raw).strip() == "":
            continue
        parsed = _normalize_optional_bool(raw)
        if parsed is not None:
            return parsed
    return None


def explicit_profile_feature(feature_name: str, profile: Mapping[str, object] | None = None) -> bool | None:
    """Return the explicit feature boolean recorded in install_profile.json, or None."""
    key = _normalize_feature_key(feature_name)
    if key not in _FEATURE_DEFAULTS:
        raise ValueError(f"unknown BioModStack install feature: {feature_name}")
    source = _read_install_profile() if profile is None else normalize_install_profile(profile)
    features = source.get("features")
    if isinstance(features, Mapping) and key in features:
        return _normalize_optional_bool(features[key])
    return None


def sync_module_feature_toggle(feature_name: str, enabled: bool) -> bool:
    """Mirror a module toggle into install_profile.json when unmanaged."""
    key = _normalize_feature_key(feature_name)
    if key not in _FEATURE_DEFAULTS:
        raise ValueError(f"unknown BioModStack install feature: {feature_name}")
    config_dir = get_biomodstack_config_dir()
    profile_path = get_install_profile_path()
    if (config_dir / "configuration-v1").exists() or profile_path.is_symlink():
        return False
    existing: dict[str, object] = {}
    if profile_path.exists():
        try:
            raw = json.loads(profile_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                existing = dict(raw)
            else:
                return False
        except (OSError, ValueError):
            return False
    raw_features = existing.get("features")
    merged_features: dict[str, object] = dict(raw_features) if isinstance(raw_features, Mapping) else {}
    # Collapse legacy aliases if present.
    for alias, target in _FEATURE_ALIASES.items():
        if target == key:
            merged_features.pop(alias, None)
    merged_features[key] = bool(enabled)
    existing["features"] = merged_features
    try:
        _atomic_write_text(profile_path, json.dumps(existing, indent=2, sort_keys=True) + "\n")
    except OSError:
        return False
    return True


def _resolve_features(
    profile: Mapping[str, object],
    environ: Mapping[str, str] | None = None,
    *,
    fallback_to_tools_selection: bool = False,
) -> dict[str, bool]:
    env = os.environ if environ is None else environ
    resolved = dict(_FEATURE_DEFAULTS)
    explicit_keys: set[str] = set()
    profile_features = profile.get("features")
    if isinstance(profile_features, Mapping):
        for raw_key, raw_value in profile_features.items():
            key = _normalize_feature_key(raw_key)
            if key not in resolved:
                continue
            parsed = _normalize_optional_bool(raw_value)
            if parsed is not None:
                resolved[key] = parsed
                explicit_keys.add(key)

    if fallback_to_tools_selection and "ngs_ont" not in explicit_keys:
        tools_ont = _read_tools_sequencing_selection()
        if tools_ont is not None:
            resolved["ngs_ont"] = tools_ont

    for key in _FEATURE_DEFAULTS:
        env_val = explicit_feature_env(key, environ=env)
        if env_val is not None:
            resolved[key] = env_val
    return resolved


def _normalize_cors_origins(value: object) -> list[str] | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        items = [item.strip() for item in value.split(",")]
    elif isinstance(value, (list, tuple)):
        items = [str(item).strip() for item in value]
    else:
        raise ValueError("cors_origins must be a comma-separated string or list of strings")
    normalized = [item for item in items if item]
    return normalized or None


def get_biomodstack_config_dir() -> Path:
    xdg_config_home = os.getenv("XDG_CONFIG_HOME")
    if xdg_config_home:
        return _resolve_path(xdg_config_home) / "biomodstack"
    return (Path.home() / ".config").resolve() / "biomodstack"


def get_install_profile_path() -> Path:
    return get_biomodstack_config_dir() / INSTALL_PROFILE_FILENAME


def get_core_runtime_env_path() -> Path:
    return get_biomodstack_config_dir() / CORE_RUNTIME_ENV_FILENAME


def asset_publication_environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Project only the non-secret publication selector from its existing owner.

    The controller's hf-assets.env may also contain credentials. Never attach that
    whole file to an adapter/runner unit. Explicit caller values (including an
    empty selection) take precedence; rendering is read-only and optional.
    """
    import shlex

    key = "BMS_HF_WEIGHT_ARCHIVE"
    source = os.environ if environ is None else environ
    if key in source:
        return {key: source[key]}
    try:
        text = (get_biomodstack_config_dir() / "hf-assets.env").read_text(encoding="utf-8")
    except OSError:
        return {}
    selected = {}
    for line in text.splitlines():
        name, separator, value = line.partition("=")
        if separator and name.strip() == key:
            try:
                words = shlex.split(value, comments=False)
            except ValueError:
                continue
            if len(words) <= 1:
                selected[key] = words[0] if words else ""
    return selected


HOST_SELECTORS_FILENAME = "host-selectors.env"
# Installation selectors that generated units and lifecycle commands consume.
# They describe this host's provisioned toolchain and storage policy, not lane
# identity, credentials or image pins (those stay configuration/policy owned).
HOST_SELECTOR_KEYS = (
    "BMS_RUNTIME_MODE",
    "BMS_PYTHON_ROOT", "BMS_FRONTEND_ROOT", "BMS_FRONTEND_NODE",
    "BMS_MICROMAMBA_BIN", "BMS_MICROMAMBA_ROOT_PREFIX",
    "BMS_PLANNOTATE_ENV", "BMS_PLANNOTATE_BIN",
    "BMS_CONTAINER_RUNTIME", "BMS_ONT_CONTAINER_RUNTIME",
    "BMS_RUNTIME_IMAGE_STORE",
    "BMS_ONT_RAW_SIGNAL_STAGING_ROOT", "BMS_ONT_RAW_SIGNAL_RETENTION_POLICY",
    "BMS_ONT_LIVE_CONVERSION_ENABLED", "BMS_ONT_DORADO_DEVICE",
)


def get_host_selectors_path() -> Path:
    return get_biomodstack_config_dir() / HOST_SELECTORS_FILENAME


def load_host_selectors() -> dict[str, str]:
    path = get_host_selectors_path()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    values: dict[str, str] = {}
    for line in text.splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            if key in HOST_SELECTOR_KEYS and value.strip():
                values[key] = value.strip()
    return values


def apply_host_selectors(environ: dict[str, str] | None = None) -> dict[str, str]:
    """Fill unset selectors from the recorded installation, never overriding the caller.

    Lifecycle commands regenerate units from their environment. Without this, a
    restart from an ordinary shell silently replaces the provisioned Python,
    container client and storage policy with defaults.
    """
    target = os.environ if environ is None else environ
    applied = {}
    for key, value in load_host_selectors().items():
        if not str(target.get(key, "")).strip():
            target[key] = value
            applied[key] = value
    return applied


def record_host_selectors(environ: Mapping[str, str] | None = None) -> Path | None:
    """Persist the effective selectors so the next lifecycle command reproduces them."""
    source = os.environ if environ is None else environ
    values = {key: str(source[key]).strip() for key in HOST_SELECTOR_KEYS if str(source.get(key, "")).strip()}
    if not values:
        return None
    path = get_host_selectors_path()
    content = "# Generated by BioModStack lifecycle commands; edit to change host selections.\n" + "".join(
        f"{key}={values[key]}\n" for key in HOST_SELECTOR_KEYS if key in values
    )
    try:
        if path.read_text(encoding="utf-8") == content:
            return path
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.chmod(0o600)
    os.replace(temporary, path)
    return path


def get_compat_env_path() -> Path:
    return Path.home().resolve() / ".biomodstack" / COMPAT_ENV_FILENAME


def get_project_root(project_root: Path | None = None) -> Path:
    if project_root is not None:
        return Path(project_root).expanduser().resolve()
    env = os.getenv("BMS_HOME")
    if env:
        return _resolve_path(env)
    return Path(__file__).resolve().parent


def _default_data_root() -> Path:
    return Path.home().resolve() / ".biomodstack"


def _default_dev_data_root() -> Path:
    # Production mounts and local development must not share SQLite, queues,
    # caches, or result directories.
    return Path.home().resolve() / ".biomodstack-dev"


def configured_data_root_candidates() -> list[Path]:
    """Data root named by the install profile, if any (unlocked read; callers may hold the lock)."""
    configured = _read_install_profile().get("data_root")
    if isinstance(configured, str) and configured.strip():
        return [Path(configured)]
    return []


def _candidate_data_roots() -> list[Path]:
    return [*configured_data_root_candidates(), _default_data_root()]


def _looks_like_data_root(path: Path) -> bool:
    if not path.exists():
        return False
    markers = (
        "biomodstack.db",
        "bms_results",
        "work",
        "analysis_cache",
    )
    return any((path / marker).exists() for marker in markers)


def _heuristic_data_root(project_root: Path) -> Path:
    for candidate in _candidate_data_roots():
        resolved = candidate.expanduser().resolve()
        if _looks_like_data_root(resolved):
            return resolved
    return project_root


def _sqlite_path_from_url(db_url: str) -> Path | None:
    if not db_url.startswith("sqlite"):
        return None
    if ":///" in db_url:
        return _resolve_path(db_url.split(":///")[-1])
    parsed = urlparse(db_url)
    if parsed.path:
        return _resolve_path(parsed.path)
    return None


def validate_install_profile_raw(raw: object, *, admit_local_capacity: bool = True) -> None:
    """Opt-in strict diagnostic boundary; legacy normalization stays permissive.

    Reuse this module's field/feature authority before any coercion or path
    resolution. Legacy string booleans and decimal string ports are supported;
    lossy numeric coercion, unknown nested features and empty fields are not.
    Integrity readers use admit_local_capacity=False: a committed installation
    budget is not a request to allocate that budget in the reader's leaf cgroup.
    New configuration retains live admission by default.
    """
    if not isinstance(raw, Mapping):
        raise ValueError("Install profile must be an object")
    known = set(_PATH_FIELDS + _CONFIG_FIELDS + _INT_FIELDS) | {
        "features", "cors_origins", "core_runtime_mode", "local_cpu_threads", "local_memory_gib"}
    unknown = set(raw) - known
    if unknown:
        raise ValueError(f"Unsupported install profile fields: {sorted(unknown)}")
    for key, value in raw.items():
        if key in _PATH_FIELDS + _CONFIG_FIELDS:
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{key} must be a nonempty string")
        elif key in _INT_FIELDS:
            if not (type(value) is int or
                    isinstance(value, str) and value.strip().isascii() and value.strip().isdecimal()):
                raise ValueError(f"{key} must be an integer port or decimal string (not boolean/float)")
            if not 1 <= int(value) <= 65535:
                raise ValueError(f"{key} must be in 1..65535")
        elif key == "features":
            if not isinstance(value, Mapping) or not value:
                raise ValueError("features must be a nonempty mapping")
            seen = set()
            for name, enabled in value.items():
                normalized = _normalize_feature_key(name)
                if normalized not in _FEATURE_DEFAULTS or normalized in seen:
                    raise ValueError(f"Unknown or duplicate feature: {name}")
                seen.add(normalized)
                _validate_raw_bool(enabled, f"features.{name}")
        elif key == "core_runtime_mode":
            _validate_raw_bool(value, key)
        elif key == "cors_origins":
            if not (isinstance(value, str) and value.strip() or
                    isinstance(value, list) and value and
                    all(isinstance(item, str) and item.strip() for item in value)):
                raise ValueError("cors_origins must be a nonempty string or list of nonempty strings")
    # Includes finite/range checks; OverflowError from enormous integers is a
    # configuration error at this opt-in boundary, not a change to legacy APIs.
    from biomodstack_local_resources import configured_local_policy, validate_local_budget
    validate_local_budget(raw)
    if admit_local_capacity:
        configured_local_policy(raw)


def _validate_raw_bool(value: object, field: str) -> None:
    if not (isinstance(value, bool) or type(value) is int and value in (0, 1) or
            isinstance(value, str) and value.strip().lower() in
            {"1", "true", "yes", "on", "0", "false", "no", "off"}):
        raise ValueError(f"{field} must be a boolean or supported legacy boolean spelling")


MUTABLE_RUNTIME_STORAGE_FIELDS = (
    "data_root", "inputs_dir", "results_dir", "db_path", "work_dir",
    "analysis_cache_dir", "msa_cache_dir", "sabdab_cache_dir",
)


def managed_runtime_storage_paths(resolved: Mapping[str, object], runtime: str) -> dict[str, str]:
    """Host destinations used by managed lanes, without IO or service rendering.

    Images, weights and immutable reference databases are shared; mutable
    Development state is lane-owned. Database entries denote files, not dirs.
    """
    if runtime not in {"dev", "container"}:
        raise ValueError("runtime must be dev or container")
    shared = ("container_dir", "weights_root", "colabfold_db")
    mutable = MUTABLE_RUNTIME_STORAGE_FIELDS
    shared_root = Path(str(resolved.get("data_root", Path.home() / ".biomodstack")))
    paths = {key: str(resolved.get(key, shared_root / leaf)) for key, leaf in
             zip(shared, ("apptainer", "weights", "colabfold_db"))}
    base_key = "dev_data_root" if runtime == "dev" else "data_root"
    base = Path(str(resolved.get(base_key, Path.home() / ".biomodstack-dev"
                                if runtime == "dev" else shared_root)))
    leaves = ("", "inputs", "bms_results", "biomodstack.db", "work",
              "analysis_cache", "msa_cache", "sabdab_cache")
    for key, leaf in zip(mutable, leaves):
        source = f"dev_{key}" if runtime == "dev" else key
        paths[source] = str(resolved.get(source, base / leaf))
    return paths


def normalize_install_profile(raw: Mapping[str, object] | None) -> dict[str, object]:
    raw = raw or {}
    normalized: dict[str, object] = {}

    for key in _PATH_FIELDS:
        value = _normalize_optional_path(raw.get(key))
        if value is not None:
            normalized[key] = value

    for key in _CONFIG_FIELDS:
        value = _normalize_optional_string(raw.get(key))
        if value is not None:
            value = _LEGACY_CONFIG_MIGRATIONS.get(key, {}).get(value, value)
            normalized[key] = value

    for key in _INT_FIELDS:
        value = _normalize_optional_int(raw.get(key))
        if value is not None:
            value = _LEGACY_PORT_MIGRATIONS.get(key, {}).get(value, value)
            normalized[key] = value

    for key in ("local_cpu_threads", "local_memory_gib"):
        if raw.get(key) is not None:
            normalized[key] = raw[key]

    cors_origins = _normalize_cors_origins(raw.get("cors_origins"))
    if cors_origins is not None:
        normalized["cors_origins"] = [
            _LEGACY_CORS_ORIGIN_MIGRATIONS.get(origin, origin) for origin in cors_origins
        ]

    core_runtime_mode = _normalize_optional_bool(raw.get("core_runtime_mode"))
    if core_runtime_mode is not None:
        normalized["core_runtime_mode"] = core_runtime_mode

    features = _normalize_optional_features(raw.get("features"))
    if features is not None:
        normalized["features"] = features

    return normalized


def _consistent_configuration_read(function):
    from functools import wraps

    @wraps(function)
    def wrapped(*args, **kwargs):
        from biomodstack_configuration import configuration_identity, assert_configuration_readable
        before = configuration_identity()
        assert_configuration_readable()
        try:
            return function(*args, **kwargs)
        finally:
            assert_configuration_readable()
            if before != configuration_identity():
                raise RuntimeError("Configuration changed during read; retry after recover")
    return wrapped


def _legacy_configuration_write(function):
    from functools import wraps

    @wraps(function)
    def wrapped(*args, **kwargs):
        from biomodstack_configuration import configuration_lock, reject_managed_write
        with configuration_lock():
            reject_managed_write()
            return function(*args, **kwargs)
    return wrapped


def _read_install_profile() -> dict[str, object]:
    path = get_install_profile_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    if not isinstance(data, Mapping):
        return {}
    return normalize_install_profile(data)


@_consistent_configuration_read
def load_install_profile() -> dict[str, object]:
    return _read_install_profile()


def _coerce_env_int(name: str, default: int, environ: Mapping[str, str] | None = None) -> int:
    value = (os.environ if environ is None else environ).get(name)
    if value is None or not str(value).strip():
        return default
    port = int(value)
    profile_key = {
        "BMS_DEV_API_HOST_PORT": "dev_api_host_port",
        "BMS_DEV_WEB_HOST_PORT": "dev_web_host_port",
        "BMS_WEB_HOST_PORT": "web_host_port",
    }.get(name)
    if profile_key is not None:
        port = _LEGACY_PORT_MIGRATIONS.get(profile_key, {}).get(port, port)
    return port


def _coerce_env_bool(name: str, default: bool, environ: Mapping[str, str] | None = None) -> bool:
    value = (os.environ if environ is None else environ).get(name)
    if value is None or not str(value).strip():
        return default
    return str(value).strip().lower() not in {"0", "false", "no", "off"}


def _profile_data_base(profile: Mapping[str, object]) -> Path:
    data_root = profile.get("data_root")
    if isinstance(data_root, str) and data_root.strip():
        return Path(data_root).expanduser().resolve()
    return _default_data_root()


def resolve_runtime_paths(
    project_root: Path | None = None,
    profile: Mapping[str, object] | None = None,
    *, environ: Mapping[str, str] | None = None,
) -> dict[str, object]:
    env = os.environ if environ is None else environ
    root = get_project_root(Path(project_root or env.get("BMS_HOME") or Path(__file__).resolve().parent))
    def env_int(name, default):
        return _coerce_env_int(name, default, environ=env)

    def env_bool(name, default):
        return _coerce_env_bool(name, default, environ=env)

    normalized_profile = normalize_install_profile(profile if profile is not None else load_install_profile())

    raw_data_root = env.get("BMS_DATA") or env.get("BMS_DATA_DIR") or env.get("BMS_DATA_ROOT")
    data_root = _resolve_path(raw_data_root) if raw_data_root else None
    if data_root is None:
        profile_data_root = normalized_profile.get("data_root")
        if isinstance(profile_data_root, str) and profile_data_root.strip():
            data_root = Path(profile_data_root).expanduser().resolve()
        else:
            data_root = _heuristic_data_root(root)

    if env.get("BMS_INPUTS"):
        inputs_dir = _resolve_path(env["BMS_INPUTS"])
    else:
        profile_inputs_dir = normalized_profile.get("inputs_dir")
        if isinstance(profile_inputs_dir, str) and profile_inputs_dir.strip():
            inputs_dir = Path(profile_inputs_dir).expanduser().resolve()
        elif "data_root" in normalized_profile:
            inputs_dir = data_root / "inputs"
        else:
            inputs_dir = root / "platform" / "api" / "inputs"

    db_url = env.get("DATABASE_URL")
    db_path = _sqlite_path_from_url(db_url) if db_url else None
    if db_path is None:
        if env.get("BMS_DB_PATH"):
            db_path = _resolve_path(env["BMS_DB_PATH"])
        else:
            profile_db_path = normalized_profile.get("db_path")
            if isinstance(profile_db_path, str) and profile_db_path.strip():
                db_path = Path(profile_db_path).expanduser().resolve()
            elif data_root != root:
                db_path = data_root / "biomodstack.db"
            else:
                repo_root_db = root / "biomodstack.db"
                legacy_api_db = root / "platform" / "api" / "biomodstack.db"
                if repo_root_db.exists():
                    db_path = repo_root_db
                elif legacy_api_db.exists():
                    db_path = legacy_api_db
                else:
                    db_path = repo_root_db

    if env.get("BMS_CONTAINER_DIR"):
        container_dir = _resolve_path(env["BMS_CONTAINER_DIR"])
    else:
        profile_container_dir = normalized_profile.get("container_dir")
        if isinstance(profile_container_dir, str) and profile_container_dir.strip():
            container_dir = Path(profile_container_dir).expanduser().resolve()
        else:
            container_dir = data_root / "apptainer"

    # Shared-image authority: one installation store, not a lane/task SIF cache.
    # The profile contributes container_dir; the explicit store override is an
    # environment selector, not an additional persisted profile field.
    runtime_image_store = Path(env.get("BMS_RUNTIME_IMAGE_STORE", "").strip()
                               or str(container_dir / ".image-store")).expanduser()
    # Do not resolve symlinks here: the shared publisher/verifier must see them.

    def resolve_data_like(env_name: str, profile_key: str, leaf: str) -> Path:
        if env.get(env_name):
            return _resolve_path(env[env_name])
        profile_value = normalized_profile.get(profile_key)
        if isinstance(profile_value, str) and profile_value.strip():
            return Path(profile_value).expanduser().resolve()
        return data_root / leaf

    results_dir = resolve_data_like("BMS_RESULTS_DIR", "results_dir", "bms_results")
    weights_root = resolve_data_like("BMS_WEIGHTS", "weights_root", "weights")
    colabfold_db = resolve_data_like("BMS_COLABFOLD_DB", "colabfold_db", "colabfold_db")
    msa_cache_dir = resolve_data_like("BMS_MSA_CACHE", "msa_cache_dir", "msa_cache")
    sabdab_cache_dir = resolve_data_like("BMS_SABDAB_CACHE", "sabdab_cache_dir", "sabdab_cache")
    profile_dev_data_root = normalized_profile.get("dev_data_root")
    dev_data_root = (
        Path(profile_dev_data_root).expanduser().resolve()
        if isinstance(profile_dev_data_root, str) and profile_dev_data_root.strip()
        else _default_dev_data_root()
    )
    profile_dev_results_dir = normalized_profile.get("dev_results_dir")
    dev_results_dir = (
        Path(profile_dev_results_dir).expanduser().resolve()
        if isinstance(profile_dev_results_dir, str) and profile_dev_results_dir.strip()
        else Path(env.get("BMS_DEV_RESULTS_DIR", "")).expanduser().resolve()
        if env.get("BMS_DEV_RESULTS_DIR")
        else dev_data_root / "bms_results"
    )

    container_state_path = env.get("BMS_CONTAINER_STATE_PATH") or str(
        normalized_profile.get("container_state_path") or DEFAULT_CONTAINER_STATE_PATH
    )
    inputs_container_path = env.get("BMS_INPUTS_CONTAINER_PATH") or str(
        normalized_profile.get("inputs_container_path") or f"{container_state_path.rstrip('/')}/inputs"
    )
    db_container_path = env.get("BMS_DB_CONTAINER_PATH") or str(
        normalized_profile.get("db_container_path") or f"{container_state_path.rstrip('/')}/biomodstack.db"
    )

    if db_container_path == f"{container_state_path.rstrip('/')}/biomodstack.db" and db_path != data_root / "biomodstack.db":
        db_container_path = f"/var/lib/biomodstack-db/{db_path.name}"

    cors_origins = env.get("CORS_ORIGINS")
    if cors_origins:
        resolved_cors_origins = [item.strip() for item in cors_origins.split(",") if item.strip()]
    else:
        profile_cors_origins = normalized_profile.get("cors_origins")
        if isinstance(profile_cors_origins, list) and profile_cors_origins:
            resolved_cors_origins = [str(item).strip() for item in profile_cors_origins if str(item).strip()]
        else:
            resolved_cors_origins = list(DEFAULT_CORS_ORIGINS)

    development_workflow_adapter_url = env.get("BMS_DEVELOPMENT_WORKFLOW_ADAPTER_URL") or str(
        normalized_profile.get("development_workflow_adapter_url") or DEFAULT_DEVELOPMENT_WORKFLOW_ADAPTER_URL
    )
    production_workflow_adapter_url = env.get("BMS_PRODUCTION_WORKFLOW_ADAPTER_URL") or str(
        normalized_profile.get("production_workflow_adapter_url") or DEFAULT_PRODUCTION_WORKFLOW_ADAPTER_URL
    )
    workflow_adapter_url = env.get("BMS_WORKFLOW_ADAPTER_URL") or str(
        normalized_profile.get("workflow_adapter_url") or production_workflow_adapter_url
    )
    compose_project_name = env.get("COMPOSE_PROJECT_NAME") or str(
        normalized_profile.get("compose_project_name") or DEFAULT_COMPOSE_PROJECT_NAME
    )
    features = _resolve_features(
        normalized_profile,
        environ=env,
        fallback_to_tools_selection=(profile is None),
    )
    image_selectors = {
        field: env.get(env_name) or normalized_profile.get(field)
        for field, env_name in _IMAGE_ENV_FIELDS.items()
    }

    return {
        "project_root": str(root),
        "data_root": str(data_root),
        "inputs_dir": str(inputs_dir),
        "results_dir": str(results_dir),
        "analysis_cache_dir": str(resolve_data_like("BMS_ANALYSIS_CACHE", "analysis_cache_dir", "analysis_cache")),
        "work_dir": str(resolve_data_like("BMS_WORK", "work_dir", "work")),
        "db_path": str(db_path),
        "container_dir": str(container_dir),
        "runtime_image_store": str(runtime_image_store),
        "weights_root": str(weights_root),
        "colabfold_db": str(colabfold_db),
        "msa_cache_dir": str(msa_cache_dir),
        "sabdab_cache_dir": str(sabdab_cache_dir),
        "dev_data_root": str(dev_data_root),
        "dev_results_dir": str(dev_results_dir),
        "dev_inputs_dir": str(dev_data_root / "inputs"),
        "dev_db_path": str(dev_data_root / "biomodstack.db"),
        "dev_work_dir": str(dev_data_root / "work"),
        "dev_analysis_cache_dir": str(dev_data_root / "analysis_cache"),
        "dev_weights_root": str(dev_data_root / "weights"),
        "dev_colabfold_db": str(dev_data_root / "colabfold_db"),
        "dev_msa_cache_dir": str(dev_data_root / "msa_cache"),
        "dev_sabdab_cache_dir": str(dev_data_root / "sabdab_cache"),
        "container_state_path": container_state_path,
        "inputs_container_path": inputs_container_path,
        "db_container_path": db_container_path,
        "results_container_path": env.get("BMS_RESULTS_CONTAINER_PATH") or f"{container_state_path.rstrip('/')}/bms_results",
        # The production API image is deliberately pinned to the registry port. Do not
        # advertise a configurable host port that Docker cannot honor.
        "api_host_port": DEFAULT_API_HOST_PORT,
        "dev_api_host_port": env_int(
            "BMS_DEV_API_HOST_PORT",
            int(normalized_profile.get("dev_api_host_port") or DEFAULT_DEV_API_HOST_PORT),
        ),
        "dev_web_host_port": env_int(
            "BMS_DEV_WEB_HOST_PORT",
            int(normalized_profile.get("dev_web_host_port") or DEFAULT_DEV_WEB_HOST_PORT),
        ),
        "web_host_port": env_int("BMS_WEB_HOST_PORT", int(normalized_profile.get("web_host_port") or DEFAULT_WEB_HOST_PORT)),
        "cors_origins": resolved_cors_origins,
        "workflow_adapter_url": workflow_adapter_url,
        "development_workflow_adapter_url": development_workflow_adapter_url,
        "production_workflow_adapter_url": production_workflow_adapter_url,
        "compose_project_name": compose_project_name,
        "features": features,
        **image_selectors,
        "core_runtime_mode": env_bool(
            "BMS_CORE_RUNTIME_MODE",
            bool(normalized_profile.get("core_runtime_mode", True)),
        ),
    }


def validate_runtime_port_contract(resolved: Mapping[str, object]) -> None:
    """Reject ambiguous application channels before a profile or unit is written."""
    port_fields = {
        "api_host_port": resolved.get("api_host_port", DEFAULT_API_HOST_PORT),
        "dev_api_host_port": resolved.get("dev_api_host_port", DEFAULT_DEV_API_HOST_PORT),
        "dev_web_host_port": resolved.get("dev_web_host_port", DEFAULT_DEV_WEB_HOST_PORT),
        "web_host_port": resolved.get("web_host_port", DEFAULT_WEB_HOST_PORT),
    }
    normalized: dict[str, int] = {}
    for field, value in port_fields.items():
        if field == "api_host_port" and value is not None and int(str(value)) != DEFAULT_API_HOST_PORT:
            raise ValueError(
                f"api_host_port is fixed at {DEFAULT_API_HOST_PORT}: the stable container image binds that port"
            )
        try:
            port = int(str(value))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field} must be an integer TCP port") from exc
        if not 1 <= port <= 65535:
            raise ValueError(f"{field} must be between 1 and 65535")
        if not 18000 <= port <= 18999:
            raise ValueError(
                f"{field} must use the governed BioModStack port neighborhood 18000-18999"
            )
        if port in RESERVED_AUXILIARY_PORTS:
            raise ValueError(
                f"{field} uses reserved BioModStack auxiliary port {port} ({RESERVED_AUXILIARY_PORTS[port]})"
            )
        normalized[field] = port
    duplicates = sorted({port for port in normalized.values() if list(normalized.values()).count(port) > 1})
    if duplicates:
        raise ValueError(f"BioModStack runtime ports must be distinct; duplicate port(s): {', '.join(map(str, duplicates))}")


def _escape_compat_shell_default(value: object) -> str:
    text = str(value)
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
    )


def _atomic_write_text(path: Path, text: str, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _compat_env_lines(resolved: Mapping[str, object]) -> list[str]:
    esc = _escape_compat_shell_default
    cors_origins = ",".join(str(item) for item in resolved["cors_origins"])
    core_runtime_mode = "1" if bool(resolved["core_runtime_mode"]) else "0"
    return [
        "#!/bin/bash",
        "# Generated by BioModStack install-profile management. Explicit environment variables still win.",
        f'export BMS_LOCAL_CPU_THREADS="${{BMS_LOCAL_CPU_THREADS:-{esc(resolved["local_cpu_threads"])}}}"',
        f'export BMS_LOCAL_MEMORY_BYTES="${{BMS_LOCAL_MEMORY_BYTES:-{esc(resolved["local_memory_bytes"])}}}"',
        f'export BMS_DATA="${{BMS_DATA:-{esc(resolved["data_root"])}}}"',
        f'export BMS_INPUTS="${{BMS_INPUTS:-{esc(resolved["inputs_dir"])}}}"',
        f'export BMS_DB_PATH="${{BMS_DB_PATH:-{esc(resolved["db_path"])}}}"',
        f'export BMS_RESULTS_DIR="${{BMS_RESULTS_DIR:-{esc(resolved["results_dir"])}}}"',
        f'export BMS_DEV_RESULTS_DIR="${{BMS_DEV_RESULTS_DIR:-{esc(resolved["dev_results_dir"])}}}"',
        f'export BMS_CONTAINER_DIR="${{BMS_CONTAINER_DIR:-{esc(resolved["container_dir"])}}}"',
        f'export BMS_WEIGHTS="${{BMS_WEIGHTS:-{esc(resolved["weights_root"])}}}"',
        f'export BMS_COLABFOLD_DB="${{BMS_COLABFOLD_DB:-{esc(resolved["colabfold_db"])}}}"',
        f'export BMS_MSA_CACHE="${{BMS_MSA_CACHE:-{esc(resolved["msa_cache_dir"])}}}"',
        f'export BMS_SABDAB_CACHE="${{BMS_SABDAB_CACHE:-{esc(resolved["sabdab_cache_dir"])}}}"',
        f'export BMS_WORK="${{BMS_WORK:-{esc(resolved["work_dir"])}}}"',
        f'export BMS_STATE_DIR="${{BMS_STATE_DIR:-{esc(resolved["data_root"])}}}"',
        f'export BMS_CONTAINER_STATE_PATH="${{BMS_CONTAINER_STATE_PATH:-{esc(resolved["container_state_path"])}}}"',
        f'export BMS_INPUTS_CONTAINER_PATH="${{BMS_INPUTS_CONTAINER_PATH:-{esc(resolved["inputs_container_path"])}}}"',
        f'export BMS_DB_CONTAINER_PATH="${{BMS_DB_CONTAINER_PATH:-{esc(resolved["db_container_path"])}}}"',
        f'export BMS_API_HOST_PORT="${{BMS_API_HOST_PORT:-{esc(resolved["api_host_port"])}}}"',
        f'export BMS_DEV_API_HOST_PORT="${{BMS_DEV_API_HOST_PORT:-{esc(resolved["dev_api_host_port"])}}}"',
        f'export BMS_DEV_WEB_HOST_PORT="${{BMS_DEV_WEB_HOST_PORT:-{esc(resolved["dev_web_host_port"])}}}"',
        f'export BMS_WEB_HOST_PORT="${{BMS_WEB_HOST_PORT:-{esc(resolved["web_host_port"])}}}"',
        f'export CORS_ORIGINS="${{CORS_ORIGINS:-{esc(cors_origins)}}}"',
        f'export BMS_CORE_RUNTIME_MODE="${{BMS_CORE_RUNTIME_MODE:-{esc(core_runtime_mode)}}}"',
        'export BMS_WORKFLOW_ADAPTER_LANE="${BMS_WORKFLOW_ADAPTER_LANE:-production}"',
        f'export BMS_FEATURE_BIOXP="${{BMS_FEATURE_BIOXP:-{1 if resolved["features"]["bioxp"] else 0}}}"',
        f'export BMS_FEATURE_MOLECULAR_DYNAMICS="${{BMS_FEATURE_MOLECULAR_DYNAMICS:-{1 if resolved["features"]["molecular_dynamics"] else 0}}}"',
        f'export BMS_FEATURE_NGS_ONT="${{BMS_FEATURE_NGS_ONT:-{1 if resolved["features"]["ngs_ont"] else 0}}}"',
        f'export BMS_FEATURE_STATS="${{BMS_FEATURE_STATS:-{1 if resolved["features"]["stats"] else 0}}}"',
        f'export BMS_FEATURE_PROTEIN_COMPUTE="${{BMS_FEATURE_PROTEIN_COMPUTE:-{1 if resolved["features"]["protein_compute"] else 0}}}"',
        f'export BMS_WORKFLOW_ADAPTER_URL="${{BMS_WORKFLOW_ADAPTER_URL:-{esc(resolved["workflow_adapter_url"])}}}"',
        f'export BMS_DEVELOPMENT_WORKFLOW_ADAPTER_URL="${{BMS_DEVELOPMENT_WORKFLOW_ADAPTER_URL:-{esc(resolved["development_workflow_adapter_url"])}}}"',
        f'export BMS_PRODUCTION_WORKFLOW_ADAPTER_URL="${{BMS_PRODUCTION_WORKFLOW_ADAPTER_URL:-{esc(resolved["production_workflow_adapter_url"])}}}"',
        f'export COMPOSE_PROJECT_NAME="${{COMPOSE_PROJECT_NAME:-{esc(resolved["compose_project_name"])}}}"',
        "",
    ]


# The same ordered directory-bind contract owns export, provenance and translation.
# Bind the database directory, not SQLite's file: WAL/SHM and atomic replacement
# must share its filesystem. The standard database remains in the state mount.
_STORAGE_DIRS = (
    ("inputs_dir", "BMS_INPUTS", "inputs"),
    ("results_dir", "BMS_RESULTS_DIR", "bms_results"),
    ("weights_root", "BMS_WEIGHTS", "weights"),
    ("colabfold_db", "BMS_COLABFOLD_DB", "colabfold_db"),
    ("msa_cache_dir", "BMS_MSA_CACHE", "msa_cache"),
    ("sabdab_cache_dir", "BMS_SABDAB_CACHE", "sabdab_cache"),
    ("work_dir", "BMS_WORK", "work"),
    ("analysis_cache_dir", "BMS_ANALYSIS_CACHE", "analysis_cache"),
    ("container_dir", "BMS_CONTAINER_DIR", "apptainer"),
)


def core_runtime_storage_mounts(resolved: Mapping[str, object]) -> list[dict[str, object]]:
    state = str(resolved["container_state_path"]).rstrip("/")
    pairs = [(str(resolved["data_root"]), state)]
    for key, _, leaf in _STORAGE_DIRS:
        target = str(resolved["inputs_container_path"]) if key == "inputs_dir" else str(resolved["results_container_path"]) if key == "results_dir" else f"{state}/{leaf}"
        pairs.append((str(resolved[key]), target))
    pairs.append((str(Path(str(resolved["db_path"])).parent), "/var/lib/biomodstack-db"))
    return [dict(type="bind", source=source, target=target, read_only=False,
                 bind={"create_host_path": False}) for source, target in pairs] + [
        dict(type="bind", source="/run/biomodstack", target="/run/biomodstack",
             read_only=True, bind={"create_host_path": False})]


def core_runtime_path_mappings(resolved: Mapping[str, object], environ: Mapping[str, str]) -> list[tuple[str, str]]:
    """Container-to-host aliases. Host identity is explicitly exported by Compose."""
    state = str(resolved["container_state_path"]).rstrip("/")
    host_state = environ.get("BMS_HOST_DATA") or environ.get("BMS_STATE_DIR") or str(resolved["data_root"])
    mappings = [(str(resolved["db_container_path"]), environ.get("BMS_HOST_DB_PATH") or str(Path(host_state) / "biomodstack.db")),
                (str(resolved["inputs_container_path"]), environ.get("BMS_HOST_INPUTS_DIR") or str(Path(host_state) / "inputs")),
                (state, host_state)]
    for key, _, leaf in _STORAGE_DIRS:
        host = environ.get(f"BMS_HOST_{key.upper()}")
        if host:
            target = str(resolved["inputs_container_path"]) if key == "inputs_dir" else str(resolved["results_container_path"]) if key == "results_dir" else f"{state}/{leaf}"
            mappings.append((target, host))
    return sorted(set(mappings), key=lambda pair: len(pair[0]), reverse=True)


def core_runtime_storage_environment(resolved: Mapping[str, object]) -> dict[str, str]:
    values = {"BMS_HOST_DATA": str(resolved["data_root"]),
              "BMS_HOST_DB_PATH": str(resolved["db_path"]),
              "BMS_DB_PARENT": str(Path(str(resolved["db_path"])).parent)}
    for key, _, _ in _STORAGE_DIRS:
        values[f"BMS_HOST_{key.upper()}"] = str(resolved[key])
    return values


@_consistent_configuration_read
def resolve_installed_core_runtime_paths(project_root: Path | None = None) -> dict[str, object]:
    """Installation-owned Production configuration, never a Development process's paths."""
    env_path = Path(os.getenv("BMS_CORE_RUNTIME_ENV_FILE") or get_core_runtime_env_path())
    env: dict[str, str] = {}
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                env[key] = value
    if env.get("BMS_STATE_DIR"):
        env["BMS_DATA"] = env["BMS_STATE_DIR"]
    profile = load_install_profile()
    if not env.get("BMS_DATA") and not profile.get("data_root"):
        raise ValueError("Production data_root must be explicitly configured")
    return resolve_runtime_paths(project_root, profile=profile, environ=env)


def validate_core_runtime_storage(resolved: Mapping[str, object]) -> None:
    for mount in core_runtime_storage_mounts(resolved):
        if not Path(str(mount["source"])).is_dir():
            raise ValueError(f"Configured bind source is not an existing directory: {mount['source']}")


def _core_runtime_env_lines(resolved: Mapping[str, object]) -> list[str]:
    cors_origins = ",".join(str(item) for item in resolved["cors_origins"])
    core_runtime_mode = "1" if bool(resolved["core_runtime_mode"]) else "0"
    image_lines = [
        f"{env_name}={resolved[field]}"
        for field, env_name in _IMAGE_ENV_FIELDS.items()
        if resolved.get(field)
    ]
    return [
        "# Generated by BioModStack install-profile management.",
        *image_lines,
        *(f"{key}={value}" for key, value in core_runtime_storage_environment(resolved).items()),
        f'BMS_LOCAL_CPU_THREADS={resolved["local_cpu_threads"]}',
        f'BMS_LOCAL_MEMORY_BYTES={resolved["local_memory_bytes"]}',
        f'BMS_STATE_DIR={resolved["data_root"]}',
        f'BMS_DATA={resolved["data_root"]}',
        f'BMS_INPUTS={resolved["inputs_dir"]}',
        f'BMS_DB_PATH={resolved["db_path"]}',
        f'BMS_RESULTS_DIR={resolved["results_dir"]}',
        f'BMS_DEV_RESULTS_DIR={resolved["dev_results_dir"]}',
        f'BMS_CONTAINER_DIR={resolved["container_dir"]}',
        f'BMS_WEIGHTS={resolved["weights_root"]}',
        f'BMS_COLABFOLD_DB={resolved["colabfold_db"]}',
        f'BMS_MSA_CACHE={resolved["msa_cache_dir"]}',
        f'BMS_SABDAB_CACHE={resolved["sabdab_cache_dir"]}',
        f'BMS_WORK={resolved["work_dir"]}',
        f'BMS_ANALYSIS_CACHE={resolved["analysis_cache_dir"]}',
        f'BMS_CONTAINER_STATE_PATH={resolved["container_state_path"]}',
        f'BMS_INPUTS_CONTAINER_PATH={resolved["inputs_container_path"]}',
        f'BMS_DB_CONTAINER_PATH={resolved["db_container_path"]}',
        f'BMS_API_HOST_PORT={resolved["api_host_port"]}',
        f'BMS_DEV_API_HOST_PORT={resolved["dev_api_host_port"]}',
        f'BMS_DEV_WEB_HOST_PORT={resolved["dev_web_host_port"]}',
        f'BMS_WEB_HOST_PORT={resolved["web_host_port"]}',
        f'CORS_ORIGINS={cors_origins}',
        f'BMS_CORE_RUNTIME_MODE={core_runtime_mode}',
        'BMS_WORKFLOW_ADAPTER_LANE=production',
        f'BMS_FEATURE_BIOXP={1 if resolved["features"]["bioxp"] else 0}',
        f'BMS_FEATURE_MOLECULAR_DYNAMICS={1 if resolved["features"]["molecular_dynamics"] else 0}',
        f'BMS_FEATURE_NGS_ONT={1 if resolved["features"]["ngs_ont"] else 0}',
        f'BMS_FEATURE_STATS={1 if resolved["features"]["stats"] else 0}',
        f'BMS_FEATURE_PROTEIN_COMPUTE={1 if resolved["features"]["protein_compute"] else 0}',
        f'BMS_WORKFLOW_ADAPTER_URL={resolved["workflow_adapter_url"]}',
        f'BMS_DEVELOPMENT_WORKFLOW_ADAPTER_URL={resolved["development_workflow_adapter_url"]}',
        f'BMS_PRODUCTION_WORKFLOW_ADAPTER_URL={resolved["production_workflow_adapter_url"]}',
        f'COMPOSE_PROJECT_NAME={resolved["compose_project_name"]}',
        "",
    ]


def _export_install_profile(profile: Mapping[str, object] | None = None, project_root: Path | None = None) -> dict[str, str]:
    normalized_profile = normalize_install_profile(profile if profile is not None else load_install_profile())
    resolved = resolve_runtime_paths(project_root=project_root, profile=normalized_profile, environ={})
    from biomodstack_local_resources import configured_local_policy
    local_policy = configured_local_policy(normalized_profile)
    resolved.update(local_cpu_threads=local_policy.cpu_threads, local_memory_bytes=local_policy.memory_bytes)
    validate_runtime_port_contract(resolved)

    compat_env_path = get_compat_env_path()
    _atomic_write_text(compat_env_path, "\n".join(_compat_env_lines(resolved)))

    core_runtime_env_path = get_core_runtime_env_path()
    generated_lines = _core_runtime_env_lines(resolved)
    generated_keys = {
        line.split("=", 1)[0]
        for line in generated_lines
        if line and not line.startswith("#") and "=" in line
    }
    preserved_lines: list[str] = []
    if core_runtime_env_path.exists():
        for raw_line in core_runtime_env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key = line.split("=", 1)[0]
            if key not in generated_keys and key.replace("_", "").isalnum():
                preserved_lines.append(line)
    merged_lines = [generated_lines[0], *preserved_lines, *generated_lines[1:]]
    _atomic_write_text(core_runtime_env_path, "\n".join(merged_lines), mode=0o600)

    return {
        "compat_env_path": str(compat_env_path),
        "core_runtime_env_path": str(core_runtime_env_path),
    }


@_legacy_configuration_write
def export_install_profile(profile: Mapping[str, object] | None = None, project_root: Path | None = None) -> dict[str, str]:
    return _export_install_profile(profile, project_root=project_root)


@_legacy_configuration_write
def save_install_profile(raw: Mapping[str, object], project_root: Path | None = None) -> dict[str, object]:
    requested_api_port = _normalize_optional_int(raw.get("api_host_port"))
    if requested_api_port is not None and requested_api_port != DEFAULT_API_HOST_PORT:
        raise ValueError(
            f"api_host_port is fixed at {DEFAULT_API_HOST_PORT}: the stable container image binds that port"
        )
    profile_path = get_install_profile_path()
    existing = json.loads(profile_path.read_text(encoding="utf-8")) if profile_path.exists() else {}
    if not isinstance(existing, dict):
        raise ValueError("install profile must be a JSON object")
    merged = {**existing, **{key: value for key, value in raw.items() if value is not None}}
    if isinstance(raw.get("features"), Mapping):
        merged["features"] = {**existing.get("features", {}), **raw["features"]}
    from biomodstack_local_resources import configured_local_policy
    configured_local_policy(merged)  # validate before any profile/export write
    normalized = {**existing, **normalize_install_profile(merged)}
    resolved = resolve_runtime_paths(project_root=project_root, profile=normalized, environ={})
    validate_runtime_port_contract(resolved)
    profile_path = get_install_profile_path()
    _atomic_write_text(profile_path, json.dumps(normalized, indent=2, sort_keys=True) + "\n")
    _export_install_profile(normalized, project_root=project_root)
    return normalized


def install_profile_snapshot(
    profile: Mapping[str, object] | None = None,
    project_root: Path | None = None,
) -> dict[str, object]:
    profile_path = get_install_profile_path()
    normalized_profile = normalize_install_profile(profile if profile is not None else load_install_profile())
    return {
        "profile_path": str(profile_path),
        "profile_exists": profile_path.exists(),
        "compat_env_path": str(get_compat_env_path()),
        "core_runtime_env_path": str(get_core_runtime_env_path()),
        "profile": normalized_profile,
        "resolved": resolve_runtime_paths(project_root=project_root, profile=normalized_profile),
    }


def resolve_install_features(profile: Mapping[str, object] | None = None) -> dict[str, bool]:
    normalized_profile = normalize_install_profile(profile if profile is not None else load_install_profile())
    return _resolve_features(normalized_profile, fallback_to_tools_selection=(profile is None))


def install_feature_enabled(feature_name: str, profile: Mapping[str, object] | None = None) -> bool:
    key = _normalize_feature_key(feature_name)
    if key not in _FEATURE_DEFAULTS:
        raise ValueError(f"unknown BioModStack install feature: {feature_name}")
    return resolve_install_features(profile=profile)[key]
