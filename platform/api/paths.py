from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlparse


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from biomodstack_runtime_profile import configured_data_root_candidates, resolve_runtime_paths


def _resolve_path(value: str) -> Path:
    return Path(os.path.expanduser(value)).resolve()


def get_code_root() -> Path:
    env = os.getenv("BMS_HOME")
    if env:
        return _resolve_path(env)
    # api/paths.py -> api -> platform -> repo root
    return Path(__file__).resolve().parents[2]


def _default_data_root() -> Path:
    return Path.home() / ".biomodstack"


def _runtime_paths() -> dict[str, object]:
    return resolve_runtime_paths(project_root=get_code_root())


def _candidate_data_roots() -> list[Path]:
    return [
        *configured_data_root_candidates(),
        _default_data_root(),
    ]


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


def get_data_root() -> Path:
    return Path(str(_runtime_paths()["data_root"]))


def get_md_preparation_runtime_lock() -> Path:
    """Checked-in preparation lockfile; never a scientific setting."""
    override = str(os.getenv("BMS_MD_PREPARATION_RUNTIME_LOCK") or "").strip()
    if override:
        return Path(override).expanduser()
    repo_lock = Path(__file__).resolve().parents[2] / "containers" / "md-preparation" / "env-v2-explicit.txt"
    if repo_lock.is_file():
        return repo_lock
    return get_data_root() / "md-preparation/env-v2-explicit.txt"


def resolve_runtime_data_path(path: str | Path) -> Path:
    raw = Path(path).expanduser()
    if not raw.is_absolute():
        resolved_rel: Path | None = None
        try:
            from services.storage_paths import resolve_storage_path
            resolved_rel = resolve_storage_path(str(path), data_dir=get_data_root())
            if resolved_rel is not None and resolved_rel.exists():
                return resolved_rel
        except Exception:
            pass
        rel_under_root = (get_data_root().resolve() / raw).resolve()
        if rel_under_root.exists():
            return rel_under_root
        cwd_candidate = raw.resolve()
        if cwd_candidate.exists():
            return cwd_candidate
        candidate = resolved_rel if resolved_rel is not None else rel_under_root
    else:
        candidate = raw.resolve()
    if candidate.exists():
        return candidate

    # Current container receives explicit host aliases for independently mounted
    # storage. Translate persisted host identity before the legacy root aliases.
    if os.getenv("BMS_HOST_DATA"):
        from biomodstack_runtime_profile import core_runtime_path_mappings
        mappings = sorted(core_runtime_path_mappings(_runtime_paths(), os.environ),
                          key=lambda pair: len(pair[1]), reverse=True)
        for internal, host in mappings:
            try:
                relative = candidate.relative_to(Path(host))
            except ValueError:
                continue
            return Path(internal) / relative

    current_data_root = get_data_root().resolve()
    alias_roots: list[Path] = [current_data_root]

    container_state_path = str(_runtime_paths().get("container_state_path") or "").strip()
    if container_state_path:
        alias_roots.append(Path(container_state_path).expanduser().resolve())

    alias_roots.extend(root.expanduser().resolve() for root in _candidate_data_roots())

    seen: set[str] = set()
    ordered_alias_roots: list[Path] = []
    for root in alias_roots:
        key = str(root)
        if key in seen:
            continue
        seen.add(key)
        ordered_alias_roots.append(root)

    for alias_root in ordered_alias_roots:
        if alias_root == current_data_root:
            continue
        try:
            relative_path = candidate.relative_to(alias_root)
        except ValueError:
            continue
        remapped = (current_data_root / relative_path).resolve()
        if remapped.exists():
            return remapped

    try:
        from services.storage_paths import rebase_legacy_path
        rebased = rebase_legacy_path(str(candidate), data_dir=current_data_root)
        if rebased is not None and rebased.exists():
            return rebased
    except Exception:
        pass

    return candidate


def get_inputs_dir() -> Path:
    return Path(str(_runtime_paths()["inputs_dir"]))


def get_molbio_ngs_reference_root() -> Path:
    configured = os.getenv("BMS_MOLBIO_NGS_REFERENCE_ROOT")
    if configured:
        return _resolve_path(configured)
    return (get_inputs_dir() / "molbio_ngs_references").resolve()


def get_results_dir() -> Path:
    configured = os.getenv("BMS_RESULTS_DIR") or os.getenv("BMS_RESULTS_ROOT")
    if configured:
        return _resolve_path(configured)
    return Path(str(_runtime_paths()["results_dir"]))


def get_analysis_cache_dir() -> Path:
    return Path(str(_runtime_paths()["analysis_cache_dir"]))


def get_work_dir() -> Path:
    configured = os.getenv("BMS_WORK")
    if configured:
        return _resolve_path(configured)
    return Path(str(_runtime_paths()["work_dir"]))


def get_mobile_ui_updates_dir() -> Path:
    env = os.getenv("BMS_MOBILE_UI_UPDATES_DIR")
    if env:
        return _resolve_path(env)
    return get_data_root() / "mobile-ui-updates"


def get_mobile_apk_updates_dir() -> Path:
    """Return the configurable root containing immutable native APK channels."""
    env = os.getenv("BMS_MOBILE_APK_UPDATES_DIR")
    if env:
        return _resolve_path(env)
    return get_data_root() / "mobile-apk-updates"


def get_container_dir() -> Path:
    return Path(str(_runtime_paths()["container_dir"]))


def get_container_path(container_name: str) -> Path:
    return get_container_dir() / container_name


def get_rfd_models_dir() -> Path:
    env = os.getenv("BMS_RFD_MODELS")
    if env:
        return _resolve_path(env)

    weights_root = get_weights_root()
    default_dir = weights_root / "rfd"
    if default_dir.exists():
        return default_dir

    # RFantibody bundles an RFdiffusion checkpoint with different naming.
    rfantibody_dir = weights_root / "rfantibody" / "rfantibody_repo" / "weights"
    if (rfantibody_dir / "RFdiffusion_Ab.pt").exists():
        return rfantibody_dir

    return default_dir


def get_weights_root() -> Path:
    return Path(str(_runtime_paths()["weights_root"]))


def default_weight_location(relative_path: str, weights_root: Path | str | None = None) -> Path:
    """Default runtime binding for a weights dependency.

    Acquired weights live in immutable layout generations, not under their plain
    name. The plain path keeps precedence when it exists. Otherwise the layout is
    used only when exactly one generation is present; with none or several the
    historical plain path is returned unchanged, so selection is never guessed.
    """
    root = Path(weights_root) if weights_root is not None else get_weights_root()
    plain = root / relative_path
    if plain.exists():
        return plain
    layouts = root / "layouts" / relative_path
    try:
        generations = [p for p in layouts.iterdir()
                       if p.is_dir() and len(p.name) == 64 and all(c in "0123456789abcdef" for c in p.name)]
    except OSError:
        return plain
    return generations[0] if len(generations) == 1 else plain


def resolve_weight_dependency(relative_path: str, weights_root: Path | str | None = None) -> Path:
    """Locate a declared weights dependency, following its pinned layout generation.

    A plain path keeps precedence. Otherwise the longest declared prefix that has
    exactly one immutable generation under ``layouts/`` supplies the file or
    directory, so a per-file reference such as ``complexa/complexa.ckpt`` (or a
    member the plain ``caliby`` tree lacks) resolves through its layout the way a
    launch does. Zero or several generations return the plain path unchanged:
    selection is never guessed.
    """
    root = Path(weights_root) if weights_root is not None else get_weights_root()
    plain = root / relative_path
    if plain.exists():
        return plain
    parts = Path(relative_path).parts
    for count in range(len(parts), 0, -1):
        try:
            generations = [p for p in (root / "layouts" / Path(*parts[:count])).iterdir()
                           if p.is_dir() and len(p.name) == 64 and all(c in "0123456789abcdef" for c in p.name)]
        except OSError:
            continue
        if len(generations) != 1:
            continue
        candidate = generations[0].joinpath(*parts[count:])
        if candidate.exists():
            return candidate
    return plain


def get_colabfold_db() -> Path:
    return Path(str(_runtime_paths()["colabfold_db"]))


def get_msa_cache_dir() -> Path:
    return Path(str(_runtime_paths()["msa_cache_dir"]))


def get_sabdab_cache_dir() -> Path:
    return Path(str(_runtime_paths()["sabdab_cache_dir"]))


def _sqlite_path_from_url(db_url: str) -> Path | None:
    if not db_url.startswith("sqlite"):
        return None
    if ":///" in db_url:
        path = db_url.split(":///")[-1]
        return _resolve_path(path)
    parsed = urlparse(db_url)
    if parsed.path:
        return _resolve_path(parsed.path)
    return None


def get_db_path() -> Path:
    return Path(str(_runtime_paths()["db_path"]))


def get_db_url() -> str:
    return (
        os.getenv("BMS_DATABASE_URL")
        or os.getenv("DATABASE_URL")
        or f"sqlite+aiosqlite:///{get_db_path()}"
    )


def get_experiment_db_path() -> Path:
    """Return the dedicated global experiment-control SQLite path."""
    configured = os.getenv("BMS_EXPERIMENT_DB_PATH")
    if configured:
        return _resolve_path(configured)
    return get_data_root() / "experiments.db"


def get_experiment_db_url() -> str:
    """Return the future-portable global experiment-control database URL."""
    return os.getenv("BMS_EXPERIMENT_DATABASE_URL") or f"sqlite+aiosqlite:///{get_experiment_db_path()}"


def get_molbio_db_path() -> Path:
    """Return the independently configurable canonical Mol Bio SQLite path."""
    configured = os.getenv("BMS_MOLBIO_DB_PATH")
    if configured:
        return _resolve_path(configured)
    return (get_data_root() / "molbio.db").resolve()


def get_scientific_artifact_root() -> Path:
    """Return the configured root for immutable scientific Parquet artifacts."""
    configured = os.getenv("BMS_SCIENTIFIC_ARTIFACT_ROOT")
    if configured:
        return _resolve_path(configured)
    return (get_data_root() / "scientific_artifacts").resolve()


def get_molbio_ngs_db_path() -> Path:
    """Return the dedicated MolBio/NGS domain scientific-state SQLite path."""
    configured = os.getenv("BMS_MOLBIO_NGS_DB_PATH")
    if configured:
        return _resolve_path(configured)
    return get_data_root() / "molbio_ngs.db"


def get_molbio_ngs_db_url() -> str:
    """Return the independently configurable MolBio/NGS database URL."""
    return os.getenv("BMS_MOLBIO_NGS_DATABASE_URL") or (
        f"sqlite+aiosqlite:///{get_molbio_ngs_db_path()}"
    )


def get_allowed_roots() -> dict[str, Path]:
    code_root = get_code_root()
    roots = {
        "bms_results": get_results_dir(),
        "analysis_cache": get_analysis_cache_dir(),
        "work": get_work_dir(),
        "benchmarkdata": code_root / "benchmarkdata",
        "lib": code_root / "lib",
        "rcsb": code_root / "rcsb",
        "inputs": get_inputs_dir(),
    }
    # Host filesystem roots for Nanopore/NGS data browsing
    home = Path.home()
    downloads = home / "Downloads"
    if downloads.exists():
        roots["downloads"] = downloads
    # Where the sequencer writes its runs, so a finished run's POD5 can be chosen for analysis.
    sequencer = os.getenv("BMS_ONT_SEQUENCER_OUTPUT_ROOT", "").strip()
    if sequencer and Path(sequencer).is_dir():
        roots["sequencer_runs"] = Path(sequencer)
    return roots


def resolve_allowed_path(rel_path: str) -> Path:
    rel_path = rel_path.strip().lstrip("/")
    if not rel_path:
        raise ValueError("Empty path")
    parts = Path(rel_path).parts
    root_key = parts[0]
    roots = get_allowed_roots()
    root = roots.get(root_key)
    if not root:
        raise ValueError(f"Root not allowed: {root_key}")
    candidate = (root / Path(*parts[1:])).resolve()
    root_resolved = root.resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError("Path escapes allowed root") from exc
    return candidate


def to_allowed_relative(path: Path, *, allowed_roots: dict[str, Path] | None = None) -> str:
    """Resolve one file; a batch may share invocation-local root configuration.

    A supplied mapping does not cache file resolution or containment. Scalar
    callers retain fresh configuration lookup on every invocation.
    """
    resolved = path.resolve()
    for key, root in (get_allowed_roots() if allowed_roots is None else allowed_roots).items():
        root_resolved = root.resolve()
        try:
            rel = resolved.relative_to(root_resolved)
            return str(Path(key) / rel)
        except ValueError:
            continue
    raise ValueError("Path not under allowed roots")
