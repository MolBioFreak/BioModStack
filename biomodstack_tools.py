"""Tool installer: build or adopt the third-party images and weights BMS runs.

BioModStack ships its own code only. Every integrated scientific tool is built
by the person installing it, from that tool's normal upstream home, using a
recipe in ``tools/recipes``. This module is the single engine behind the
``./start_ui.sh tools ...`` commands and the Tools screen.

Contract for people and for their own automation or AI assistant:

* every command accepts ``--json`` and prints one JSON document;
* exit 0 means the command did what it says, exit 3 means blocked or failed;
* a failure always carries ``reason_code``, ``message`` and ``log_path``;
* "ready" means the smoke checks passed on this machine, nothing else.

Standard library only: it must run before any BMS environment exists.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.request

SCHEMA = "bms.tools.v1"
RECIPE_SCHEMA = "bms.tool-recipe.v1"
RECIPE_SCHEMA_V2 = "bms.tool-recipe.v2"
RECIPE_SCHEMAS = (RECIPE_SCHEMA, RECIPE_SCHEMA_V2)
MANIFEST_SCHEMA = "bms.tool-manifest.v2"
BLOCKED_EXIT = 3
LABELS = ("builds-from-clean", "starting-point")
PROJECT_ROOT = Path(__file__).resolve().parent


# Parts of BioModStack a person can choose. First-party parts ship in the
# repository and need no build; the rest are served by recipes naming the module.
MODULES = {
    "molecular_tools": ("Molecular biology tools and plasmid viewer", True),
    "robot": ("Liquid-handler robot control", True),
    "ont": ("Nanopore sequencing (ONT)", False),
    "structure_prediction": ("Structure prediction", False),
    "design": ("Protein and binder design", False),
    "molecular_dynamics": ("Molecular dynamics", False),
    "alignment": ("Family sequence alignment", False),
}

# How an image is produced. "def": an Apptainer definition in this repository. "pull": an image its
# upstream publishes (docker:// reference or https file). "docker": a Dockerfile in this repository,
# built with docker or podman and optionally converted to a .sif. "script": a provisioning script in
# this repository that owns its own layout.
IMAGE_KINDS = ("def", "pull", "docker", "script")


class ToolError(Exception):
    def __init__(self, reason_code: str, message: str):
        super().__init__(message)
        self.reason_code = reason_code
        self.message = message


# ---------------------------------------------------------------- recipes

def recipes_dir(project_root: Path = PROJECT_ROOT) -> Path:
    return project_root / "tools" / "recipes"


def _validate_recipe(recipe: dict, path: Path) -> dict:
    def need(cond, text):
        if not cond:
            raise ToolError("recipe_invalid", f"{path.name}: {text}")
    need(isinstance(recipe, dict), "recipe must be an object")
    need(recipe.get("schema") in RECIPE_SCHEMAS, f"schema must be one of {RECIPE_SCHEMAS}")
    need(recipe.get("id") == path.stem, "id must match the file name")
    need(isinstance(recipe.get("name"), str) and recipe["name"], "name is required")
    need(recipe.get("label") in LABELS, f"label must be one of {LABELS}")
    need(isinstance(recipe.get("modules"), list) and recipe["modules"], "modules is required")
    need(all(m in MODULES and not MODULES[m][1] for m in recipe["modules"]),
         f"modules must be among {sorted(m for m in MODULES if not MODULES[m][1])}")
    upstream = recipe.get("upstream")
    need(isinstance(upstream, dict) and upstream.get("homepage"), "upstream.homepage is required")
    images = recipe.get("images")
    need(isinstance(images, list) and images, "at least one image is required")
    for image in images:
        need(isinstance(image, dict), "image must be an object")
        kinds = [k for k in IMAGE_KINDS if k in image]
        need(len(kinds) == 1, f"image needs exactly one of {IMAGE_KINDS}")
        kind = image["kind"] = kinds[0]

        def inside(value, what):
            need(isinstance(value, str) and value and not Path(value).is_absolute()
                 and ".." not in Path(value).parts, f"{what} must be a path inside the repository")
        if kind == "def":
            inside(image["def"], "image.def")
        elif kind == "pull":
            pull = image["pull"]
            need(isinstance(pull, dict) and str(pull.get("uri", "")).startswith(("docker://", "https://")),
                 "image.pull.uri must start with docker:// or https://")
        elif kind == "docker":
            docker = image["docker"]
            need(isinstance(docker, dict) and isinstance(docker.get("tag"), str) and docker["tag"],
                 "image.docker.tag is required")
            inside(docker.get("file"), "image.docker.file")
            inside(docker.get("context", "."), "image.docker.context")
            if docker.get("compose_file") is not None:
                inside(docker.get("compose_file"), "image.docker.compose_file")
            if "filename" not in image:
                image["filename"] = docker["tag"]
        else:
            script = image["script"]
            need(isinstance(script, dict) and isinstance(script.get("argv"), list) and script["argv"]
                 and isinstance(script.get("check_argv"), list) and script["check_argv"],
                 "image.script needs argv and check_argv")
            if script.get("uninstall_argv") is not None:
                need(isinstance(script["uninstall_argv"], list) and script["uninstall_argv"],
                     "image.script.uninstall_argv must be a non-empty list")
            if script.get("update_argv") is not None:
                need(isinstance(script["update_argv"], list) and script["update_argv"],
                     "image.script.update_argv must be a non-empty list")
            if script.get("owned_dirs") is not None:
                need(isinstance(script["owned_dirs"], list) and all(isinstance(d, str) and d for d in script["owned_dirs"]),
                     "image.script.owned_dirs must be a list of non-empty paths")
            if recipe.get("schema") == RECIPE_SCHEMA_V2:
                need(bool(script.get("uninstall_argv") or script.get("owned_dirs")),
                     "bms.tool-recipe.v2 script images require uninstall_argv or owned_dirs")
            need(isinstance(image.get("filename"), str) and image["filename"], "a script image needs a filename used as its name")
        image["sif"] = kind in ("def", "pull") or (kind == "docker" and image["filename"].endswith(".sif"))
        name = image.get("filename", "")
        if image["sif"]:
            need(isinstance(name, str) and name.endswith(".sif") and "/" not in name,
                 "image.filename must be a plain .sif file name")
        for base in image.get("needs", []):
            need(isinstance(base, str) and base.endswith(".sif") and "/" not in base,
                 "image.needs must list plain .sif file names")
        for item in [image.get("build_dir", ".")] + list(image.get("requires_files", [])):
            inside(item, "image.build_dir and image.requires_files")
        for check in image.get("smoke", []):
            need(isinstance(check.get("argv"), list) and check["argv"], "smoke.argv must be a list")
    for weight in recipe.get("weights", []):
        need(isinstance(weight.get("id"), str) and weight["id"], "weights.id is required")
        need(isinstance(weight.get("present_if"), list) and weight["present_if"],
             "weights.present_if is required")
        for rel in weight["present_if"]:
            need(not Path(rel).is_absolute() and ".." not in Path(rel).parts,
                 "weights.present_if must be relative to the weights root")
        fetch = weight.get("fetch") or {}
        need(fetch.get("type") in ("url", "container", "manual"),
             "weights.fetch.type must be url, container or manual")
        if fetch["type"] == "url":
            for item in fetch.get("files", []):
                need(str(item.get("url", "")).startswith("https://"), "weights url must be https")
                need(not Path(item["dest"]).is_absolute() and ".." not in Path(item["dest"]).parts,
                     "weights dest must be relative to the weights root")
    return recipe


def load_recipes(project_root: Path = PROJECT_ROOT) -> dict[str, dict]:
    found = {}
    directory = recipes_dir(project_root)
    for path in sorted(directory.glob("*.json")):
        try:
            recipe = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ToolError("recipe_invalid", f"{path.name}: {exc}") from exc
        found[path.stem] = _validate_recipe(recipe, path)
    return found


def get_recipe(tool: str, project_root: Path = PROJECT_ROOT) -> dict:
    if not tool or "/" in tool or chr(92) in tool or tool in (".", "..") or Path(tool).name != tool:
        raise ToolError("unknown_tool", f"No recipe named {tool!r}.")
    directory = recipes_dir(project_root)
    path = directory / f"{tool}.json"
    if not path.is_file():
        known = sorted(p.stem for p in directory.glob("*.json")) if directory.is_dir() else []
        raise ToolError("unknown_tool", f"No recipe named {tool!r}. Known: {', '.join(known) or 'none'}")
    try:
        recipe = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ToolError("recipe_invalid", f"{path.name}: {exc}") from exc
    return _validate_recipe(recipe, path)


# ------------------------------------------------------------ locations

def locations(project_root: Path = PROJECT_ROOT) -> dict[str, Path]:
    """Per-install locations, from the install profile and BMS_* overrides."""
    import biomodstack_runtime_profile as profiles
    profile = {}
    profile_path = profiles.get_install_profile_path()
    if profile_path.exists():
        raw = json.loads(profile_path.read_text(encoding="utf-8"))
        # Reading where things live is not a request to allocate the saved RAM budget, so the
        # capacity admission is left to the launcher; a service with a memory cap can still list tools.
        profiles.validate_install_profile_raw(raw, admit_local_capacity=False)
        profile = profiles.normalize_install_profile(raw)
    paths = profiles.resolve_runtime_paths(project_root=project_root, profile=profile)
    config_dir = profiles.get_biomodstack_config_dir()
    return {"container_dir": Path(str(paths["container_dir"])),
            "weights_root": Path(str(paths["weights_root"])),
            "state_dir": config_dir / "tools-v1",
            "manifest_dir": config_dir / "tools-v2"}


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(temporary, "w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    try:
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def _read_state(state_dir: Path, tool: str) -> dict:
    try:
        return json.loads((state_dir / tool / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def manifest_dir(where: dict[str, Path]) -> Path:
    return where.get("manifest_dir") or (where["state_dir"].parent / "tools-v2")


def manifest_path(where: dict[str, Path], tool: str) -> Path:
    return manifest_dir(where) / tool / "manifest.json"


def read_manifest(where: dict[str, Path], tool: str) -> dict:
    try:
        data = json.loads(manifest_path(where, tool).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _other_manifests(where: dict[str, Path], exclude_tool: str) -> list[dict]:
    root = manifest_dir(where)
    if not root.is_dir():
        return []
    found = []
    for path in sorted(root.glob("*/manifest.json")):
        if path.parent.name == exclude_tool:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                found.append(data)
        except (OSError, ValueError):
            continue
    return found


def _sync_manifest(run: _Run, *, status_override: str | None = None) -> dict:
    """Write unified ownership manifest under <config_dir>/tools-v2/<tool>/manifest.json."""
    recipe, where, state = run.recipe, run.where, run.state
    owned = dict(state.get("owned") or {})
    bindings = list(state.get("image_store_bindings") or [])
    owned_weights = sorted(set(state.get("owned_weights") or []))
    weights_entries = []
    for weight in recipe.get("weights", []):
        present = _weight_present(weight, where["weights_root"])
        if present or weight["id"] in owned_weights:
            weights_entries.append({
                "id": weight["id"],
                "present_if": list(weight["present_if"]),
                "owned_by_tools": weight["id"] in owned_weights,
                "present": present,
            })
    scripts_meta = {}
    docker_meta = {}
    for image in recipe["images"]:
        fname = image["filename"]
        rec = owned.get(fname)
        if image["kind"] == "script" and (fname in owned or fname in (state.get("installed") or [])):
            scripts_meta[fname] = {
                "installed": True,
                "uninstall_argv": image["script"].get("uninstall_argv"),
                "owned_dirs": image["script"].get("owned_dirs") or [],
            }
        elif image["kind"] == "docker" and not image["sif"] and isinstance(rec, dict):
            docker_meta[fname] = {
                "tag": rec.get("tag") or _docker_tag(image),
                "image_id": rec.get("image_id"),
                "compose_file": image["docker"].get("compose_file"),
            }
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "tool": recipe["id"],
        "recipe_schema": recipe.get("schema", RECIPE_SCHEMA),
        "recipe_digest": state.get("recipe_digest") or _recipe_digest(recipe, run.project_root),
        "status": status_override or state.get("status") or "unknown",
        "origin": state.get("origin"),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "artifacts": {
            "images": owned,
            "image_store_bindings": bindings,
            "docker_images": docker_meta,
            "scripts": scripts_meta,
            "weights": weights_entries,
            "host_integrations": list(recipe.get("host_integrations") or []),
        },
    }
    _write_json(manifest_path(where, recipe["id"]), manifest)
    return manifest


def _build_running(state_dir: Path, tool: str) -> bool:
    lock = state_dir / tool / "lock"
    if not lock.exists():
        return False
    with open(lock, "a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(handle, fcntl.LOCK_UN)
    return False


def _recipe_digest(recipe: dict, project_root: Path) -> str:
    digest = hashlib.sha256(json.dumps(recipe, sort_keys=True).encode())
    for image in recipe["images"]:
        source = _image_source(image)
        if source is None:
            continue
        try:
            digest.update((project_root / source).read_bytes())
        except OSError:
            digest.update(b"missing-def")
    return digest.hexdigest()


def _image_source(image: dict) -> str | None:
    """The file in this repository an image is built from, when there is one."""
    if image["kind"] == "def":
        return image["def"]
    if image["kind"] == "docker":
        return image["docker"]["file"]
    return None


def _docker_tag(image: dict) -> str:
    """The tag a Dockerfile image is built under and looked up by.

    <env>_TAG overrides the recipe's tag, the same variable the API reads when it
    looks for the image, so a custom tag is built and found under one name.
    """
    spec = image["docker"]
    env_name = spec.get("env") or ""
    override = _env_or_selector(f"{env_name}_TAG") if env_name else ""
    return override or spec["tag"]


def _host_selectors() -> dict[str, str]:
    try:
        import biomodstack_runtime_profile as profiles
        return profiles.load_host_selectors()
    except Exception:
        return {}


def _env_or_selector(name: str, selectors: dict[str, str] | None = None) -> str:
    explicit = os.environ.get(name, "").strip()
    if explicit:
        return explicit
    loaded = _host_selectors() if selectors is None else selectors
    return str(loaded.get(name, "")).strip()


def _safe_apptainer_tmpdir(staging: Path) -> Path:
    """Use staging if its device has a parent mount in /proc/self/mountinfo; otherwise fall back to /var/tmp."""
    try:
        st = staging.stat()
        dev_id = f"{os.major(st.st_dev)}:{os.minor(st.st_dev)}"
        mountinfo = Path("/proc/self/mountinfo")
        if mountinfo.is_file():
            mounted_devs = set()
            for line in mountinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                parts = line.split()
                if len(parts) >= 3:
                    mounted_devs.add(parts[2])
            if dev_id not in mounted_devs:
                fallback = Path("/var/tmp") if Path("/var/tmp").is_dir() else Path(tempfile.gettempdir())
                target = fallback / f"bms-apptainer-tmp-{os.getuid()}"
                target.mkdir(parents=True, exist_ok=True)
                return target
    except OSError:
        pass
    return staging


def _apptainer_build_flags() -> list[str]:
    raw = os.environ.get("BMS_TOOLS_APPTAINER_BUILD_FLAGS", "")
    try:
        return shlex.split(raw)
    except ValueError as exc:
        raise ToolError("invalid_build_flags",
                        f"BMS_TOOLS_APPTAINER_BUILD_FLAGS could not be parsed: {exc}") from exc


def _sample_sha256(path: Path, size: int) -> str:
    digest = hashlib.sha256()
    window = 65536
    with open(path, "rb") as stream:
        if size <= window * 2:
            digest.update(stream.read())
        else:
            digest.update(stream.read(window))
            stream.seek(size - window)
            digest.update(stream.read(window))
    return digest.hexdigest()


def _file_identity(path: Path) -> dict | None:
    try:
        st = path.stat()
        if not os.path.isfile(path):
            return None
        return {"kind": "file", "path": str(path), "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                "ino": st.st_ino, "dev": st.st_dev, "sample_sha256": _sample_sha256(path, st.st_size)}
    except OSError:
        return None


def _symlink_identity(path: Path) -> dict | None:
    try:
        lst = path.lstat()
        if not path.is_symlink():
            return None
        return {"kind": "symlink", "path": str(path), "target": os.readlink(path),
                "ino": lst.st_ino, "dev": lst.st_dev}
    except OSError:
        return None


def _matches_file_identity(path: Path, expected: dict) -> bool:
    current = _file_identity(path)
    if not current:
        return False
    return all(current.get(k) == expected.get(k) for k in ("size", "mtime_ns", "ino", "dev", "sample_sha256"))


def _docker_image_id(runtime: str | None, reference: str) -> str | None:
    if not runtime or not reference:
        return None
    done = subprocess.run([runtime, "image", "inspect", "--format", "{{.Id}}", reference],
                          capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        return None
    return done.stdout.strip() or None


def _docker() -> str | None:
    # The installer's own setting, then the runtime the ONT tools are configured to run with,
    # so an image is built where it will be looked for.
    selectors = _host_selectors()
    for name in ("BMS_TOOLS_CONTAINER_RUNTIME", "BMS_ONT_CONTAINER_RUNTIME", "BMS_CONTAINER_RUNTIME"):
        chosen = _env_or_selector(name, selectors)
        if chosen:
            return shutil.which(chosen) if chosen in ("docker", "podman") else None
    return shutil.which("docker") or shutil.which("podman")


# A managed install keeps images in a shared store and names each one with a selector instead of
# a file under the container folder. These names mirror IMAGE_SELECTORS and the Dorado selector
# in platform/api/services/remote_execution/images.py; every other image uses the default name.
_STORE_SELECTORS = {
    "protonpottsmpnn.sif": "BMS_PROTONPOTTSMPNN_CONTAINER_PATH",
    "fold-cp.sif": "BMS_FOLD_CP_CONTAINER_PATH",
    "protenix.sif": "BMS_PROTENIX_CONTAINER_PATH",
    "opendde.sif": "BMS_OPENDDE_CONTAINER_PATH",
    "confornets-canonical.sif": "BMS_CM_CONFORNETS_CONTAINER_PATH",
    "bioemu2.sif": "BMS_BIOEMU2_CONTAINER_PATH",
    "colabfold_cuda.sif": "BMS_COLABFOLD_CUDA_CONTAINER_PATH",
    "pytorch_frustratometer.sif": "BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF",
    "msa_engines.sif": "BMS_RUNTIME_IMAGE_MSA_ENGINES_SIF",
    "dorado.sif": "BMS_NGS_RUNTIME_SIF",
}


_INVALID_STORE_CHARS = frozenset({chr(10), chr(13), chr(0), chr(34), chr(92), "$", "`"})


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _managed_image_store_root(container_dir: Path) -> Path:
    explicit = os.environ.get("BMS_RUNTIME_IMAGE_STORE", "").strip()
    if explicit:
        return Path(os.path.abspath(explicit))
    selectors = _host_selectors()
    configured_store = str(selectors.get("BMS_RUNTIME_IMAGE_STORE", "")).strip()
    configured_container = str(selectors.get("BMS_CONTAINER_DIR", "")).strip()
    if (
        configured_store
        and configured_container
        and Path(os.path.abspath(configured_container)) == Path(os.path.abspath(str(container_dir)))
    ):
        return Path(os.path.abspath(configured_store))
    return Path(os.path.abspath(str(container_dir / ".image-store")))


def _managed_image_lane() -> str:
    lane = (
        os.environ.get("BMS_RUNTIME_IMAGE_LANE")
        or os.environ.get("BMS_WORKFLOW_ADAPTER_LANE")
        or "production"
    )
    return lane if lane in ("development", "production") else "production"


def _activate_managed_image(run: _Run, image: dict, source: Path | None) -> Path | None:
    """Activate a verified SIF in the existing managed runtime image store.

    Uses the existing scripts/lib/runtime_image_lifecycle transaction +
    commit_release and preserves all other active selectors in the lane.
    Only applies to images BMS consumes through the managed store.
    """
    if not image.get("sif") or source is None:
        return None
    filename = str(image.get("filename") or "")
    selector = _STORE_SELECTORS.get(filename)
    if not selector:
        return None
    scripts_dir = None
    for base in (run.project_root, PROJECT_ROOT):
        candidate = base / "scripts"
        if (candidate / "lib" / "runtime_image_lifecycle.py").is_file():
            scripts_dir = candidate
            break
    if scripts_dir is None:
        return None
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from lib.runtime_image_lifecycle import commit_release, load_state, object_path, transaction
    from lib.shared_runtime_images import _publish_image_locked

    store_root = _managed_image_store_root(run.where["container_dir"])
    if any(c in _INVALID_STORE_CHARS or c.isspace() for c in str(store_root)):
        raise ToolError(
            "managed_image_activation_failed",
            f"Managed runtime image store path is invalid: {store_root}",
        )
    lane = _managed_image_lane()
    resolved = source.expanduser().resolve()
    if not resolved.is_file():
        raise ToolError("image_missing", f"{source} is not a file")
    try:
        digest = _sha256_file(resolved)
        with transaction(store_root) as root:
            state = load_state(root)
            current_id = state["current"].get(lane)
            existing = dict(state["releases"].get(current_id, {}).get("images", {})) if current_id else {}
            expected_path = object_path(root, digest)
            published = _publish_image_locked(resolved, root, digest)
            current_entry = existing.get(selector)
            binding = {
                "filename": filename,
                "selector": selector,
                "store_root": str(store_root),
                "lane": lane,
                "sha256": published.parent.name,
                "path": str(published),
            }
            if (
                current_entry == {"sha256": published.parent.name, "path": str(published)}
                and published == expected_path
                and (root / "references" / f"{lane}.env").is_file()
            ):
                _record_store_binding(run, binding)
                run.log(f"managed image already active: {selector} -> {published} (lane={lane})")
                return published
            manifest = {**existing, selector: {"sha256": published.parent.name, "path": str(published)}}
            commit_release(root, lane, manifest)
        _record_store_binding(run, binding)
        run.log(f"activated managed image {selector} -> {published} (lane={lane})")
        return published
    except Exception as exc:
        raise ToolError(
            "managed_image_activation_failed",
            f"Could not activate {filename} in managed image store {store_root}: {exc}",
        ) from exc


def _record_store_binding(run: _Run, binding: dict) -> None:
    bindings = [
        b for b in (run.state.get("image_store_bindings") or [])
        if isinstance(b, dict) and not (
            b.get("selector") == binding["selector"]
            and b.get("lane") == binding["lane"]
            and b.get("store_root") == binding["store_root"]
        )
    ]
    bindings.append(binding)
    run.save(image_store_bindings=bindings)


def _store_lifecycle_module(project_root: Path):
    for base in (project_root, PROJECT_ROOT):
        candidate = base / "scripts"
        if (candidate / "lib" / "runtime_image_lifecycle.py").is_file():
            if str(candidate) not in sys.path:
                sys.path.insert(0, str(candidate))
            from lib import runtime_image_lifecycle
            return runtime_image_lifecycle
    return None


def _delete_unreferenced_store_object(store_root: Path, digest: str, *, where: dict[str, Path], tool: str, state: dict) -> bool:
    """Delete .image-store/objects/sha256/<digest>/runtime.sif if unreferenced everywhere."""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        return False
    for rel in (state.get("releases") or {}).values():
        for img in (rel.get("images") or {}).values():
            if isinstance(img, dict) and img.get("sha256") == digest:
                return False
    for lease in (state.get("leases") or {}).values():
        if digest in (lease.get("identities") or {}):
            return False
    for other in _other_manifests(where, tool):
        for b in (other.get("artifacts") or {}).get("image_store_bindings") or []:
            if isinstance(b, dict) and b.get("sha256") == digest and b.get("store_root") == str(store_root):
                return False
    obj_dir = store_root / "objects" / "sha256" / digest
    obj_file = obj_dir / "runtime.sif"
    if not obj_file.exists() and not obj_dir.exists():
        return False
    try:
        if obj_dir.exists():
            obj_dir.chmod(0o700)
        if obj_file.exists():
            obj_file.chmod(0o600)
            obj_file.unlink()
        if obj_dir.exists():
            try:
                obj_dir.rmdir()
            except OSError:
                pass
        return True
    except OSError:
        return False


def _unbind_and_gc_managed_image(
    run: _Run,
    image: dict,
    *,
    recorded_bindings: list[dict],
    owned_by_tools: bool,
) -> tuple[list[str], list[str]]:
    """Unbind selector from .image-store lane releases and GC unreferenced store objects."""
    removed: list[str] = []
    errors: list[str] = []
    if not image.get("sif"):
        return removed, errors
    filename = str(image.get("filename") or "")
    selector = _STORE_SELECTORS.get(filename)
    if not selector:
        return removed, errors
    matching = [b for b in recorded_bindings if isinstance(b, dict) and b.get("selector") == selector]
    if not matching and not owned_by_tools:
        return removed, errors
    store_roots: list[Path] = []
    for b in matching:
        sr = str(b.get("store_root") or "").strip()
        if sr and Path(sr) not in store_roots:
            store_roots.append(Path(sr))
    default_store = _managed_image_store_root(run.where["container_dir"])
    if default_store not in store_roots and (default_store / "references" / "state.json").is_file():
        store_roots.append(default_store)
    lifecycle = _store_lifecycle_module(run.project_root)
    if lifecycle is None:
        return removed, errors
    for store_root in store_roots:
        if not (store_root / "references" / "state.json").is_file():
            continue
        try:
            with lifecycle.transaction(store_root) as root:
                state = lifecycle.load_state(root)
                candidate_digests: set[str] = {
                    str(b["sha256"]) for b in matching
                    if isinstance(b.get("sha256"), str) and b.get("store_root") == str(store_root)
                }
                changed = False
                for lane_name in list(state["current"].keys()):
                    rel_id = state["current"][lane_name]
                    release = state["releases"].get(rel_id)
                    if not isinstance(release, dict):
                        continue
                    images_map = dict(release.get("images") or {})
                    if selector not in images_map:
                        continue
                    old_entry = images_map.pop(selector)
                    if isinstance(old_entry, dict) and isinstance(old_entry.get("sha256"), str):
                        candidate_digests.add(old_entry["sha256"])
                    changed = True
                    removed.append(f"image-store-binding:{lane_name}:{selector}")
                    if images_map:
                        lifecycle.commit_release(root, lane_name, images_map)
                        state = lifecycle.load_state(root)
                    else:
                        state["current"].pop(lane_name, None)
                        env_file = root / "references" / f"{lane_name}.env"
                        env_file.unlink(missing_ok=True)
                # Drop non-current historical releases referencing ONLY unbound candidate digests
                # (never touching any release pinned by a current lane or an active job lease).
                leased_digests = {
                    d for lease in (state.get("leases") or {}).values()
                    for d in (lease.get("identities") or {})
                }
                current_ids = set(state["current"].values())
                for rel_id in list(state["releases"].keys()):
                    if rel_id in current_ids:
                        continue
                    rel_imgs = (state["releases"][rel_id].get("images") or {})
                    entry = rel_imgs.get(selector)
                    if isinstance(entry, dict) and entry.get("sha256") in candidate_digests:
                        if entry.get("sha256") in leased_digests:
                            continue
                        rel_imgs_copy = {k: v for k, v in rel_imgs.items() if k != selector}
                        if not rel_imgs_copy:
                            state["releases"].pop(rel_id, None)
                            changed = True
                        else:
                            state["releases"][rel_id]["images"] = rel_imgs_copy
                            changed = True
                if changed:
                    lifecycle.save_state(root, state)
                for digest in sorted(candidate_digests):
                    if _delete_unreferenced_store_object(root, digest, where=run.where, tool=run.recipe["id"], state=state):
                        removed.append(str(root / "objects" / "sha256" / digest / "runtime.sif"))
        except Exception as exc:
            errors.append(f"Failed to unbind managed store image {selector} in {store_root}: {exc}")
    return removed, errors


def _store_image(name: str, container_dir: Path) -> Path | None:
    selectors = _host_selectors()
    selector = _STORE_SELECTORS.get(name, "BMS_RUNTIME_IMAGE_" + re.sub(r"[^A-Za-z0-9]", "_", name).upper())
    configured = _env_or_selector(selector, selectors)
    if configured and Path(configured).is_file():
        return Path(configured)
    root = Path(_env_or_selector("BMS_RUNTIME_IMAGE_STORE", selectors) or container_dir / ".image-store")
    try:
        state = json.loads((root / "references" / "state.json").read_text(encoding="utf-8"))
        current, releases = state["current"], state["releases"]
        lane = os.environ.get("BMS_RUNTIME_IMAGE_LANE") or os.environ.get("BMS_WORKFLOW_ADAPTER_LANE") or "production"
        for name_ in [lane] + sorted(set(current) - {lane}):
            path = releases.get(current.get(name_), {}).get("images", {}).get(selector, {}).get("path")
            if path and Path(path).is_file():
                return Path(path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def _sif_path(image: dict, where: dict[str, Path], project_root: Path = PROJECT_ROOT) -> Path | None:
    """The image file BMS runs: the one in the container folder, else the managed store's."""
    direct = where["container_dir"] / image["filename"]
    if direct.exists():
        return direct
    if image.get("lock"):  # a lock file in the repository naming the reference build's file
        try:
            named = where["container_dir"] / Path(json.loads(
                (project_root / image["lock"]).read_text(encoding="utf-8"))["image_filename"]).name
            if named.exists():
                return named
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return _store_image(image["filename"], where["container_dir"])


def _docker_active_ref(image: dict) -> tuple[str | None, str | None]:
    runtime = _docker()
    if not runtime:
        return None, None
    env_name = image["docker"].get("env") or ""
    configured = _env_or_selector(env_name) if env_name else ""
    for reference in (configured, _docker_tag(image)):
        if not reference:
            continue
        image_id = _docker_image_id(runtime, reference)
        if image_id is not None:
            return reference, image_id
    return None, None


def _image_present(image: dict, where: dict[str, Path], project_root: Path = PROJECT_ROOT) -> bool:
    if image["sif"]:
        return _sif_path(image, where, project_root) is not None
    if image["kind"] == "docker":
        reference, _ = _docker_active_ref(image)
        return reference is not None
    try:
        return subprocess.call([str(a) for a in image["script"]["check_argv"]], cwd=project_root,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               stdin=subprocess.DEVNULL, timeout=60) == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _image_where(image: dict, where: dict[str, Path], project_root: Path = PROJECT_ROOT) -> str:
    if image["sif"]:
        return str(_sif_path(image, where, project_root) or where["container_dir"] / image["filename"])
    if image["kind"] == "docker":
        return f"docker:{_docker_tag(image)}"
    return f"{image['kind']}:{image['filename']}"


def _verified_image_identity(image: dict, where: dict[str, Path], project_root: Path = PROJECT_ROOT) -> dict | None:
    if image["sif"]:
        found = _sif_path(image, where, project_root)
        return _file_identity(found) if found else None
    if image["kind"] == "docker":
        reference, image_id = _docker_active_ref(image)
        if reference is None:
            return None
        return {"kind": "docker", "tag": reference, "image_id": image_id}
    return {"kind": "script"}


def _matches_verified_images(recipe: dict, where: dict[str, Path], project_root: Path, state: dict) -> bool:
    recorded = state.get("verified_images")
    if not isinstance(recorded, dict):
        return True
    for image in recipe["images"]:
        expected = recorded.get(image["filename"])
        if not isinstance(expected, dict):
            continue
        if image["sif"]:
            found = _sif_path(image, where, project_root)
            if found is None:
                return False
            if expected.get("path") and str(found) != expected.get("path"):
                return False
            if not _matches_file_identity(found, expected):
                return False
        elif image["kind"] == "docker":
            reference, image_id = _docker_active_ref(image)
            if reference != expected.get("tag") or image_id != expected.get("image_id"):
                return False
    return True


def _weight_file(weights_root: Path, rel: str) -> bool:
    if (weights_root / rel).exists():
        return True
    # A managed install keeps a pinned set as layouts/<set>/<sha256>/<member>.
    parts = Path(rel).parts
    for split in range(1, len(parts)):
        try:
            entries = [e for e in (weights_root / "layouts").joinpath(*parts[:split]).iterdir()
                       if re.fullmatch(r"[0-9a-f]{64}", e.name)]
        except OSError:
            continue
        if any(e.joinpath(*parts[split:]).exists() for e in entries):
            return True
    return False


def _weight_present(weight: dict, weights_root: Path) -> bool:
    return all(_weight_file(weights_root, rel) for rel in weight["present_if"])


def tool_status(recipe: dict, where: dict[str, Path], project_root: Path = PROJECT_ROOT) -> dict:
    tool = recipe["id"]
    state = _read_state(where["state_dir"], tool)
    images = []
    for image in recipe["images"]:
        images.append({"filename": image["filename"], "path": _image_where(image, where, project_root),
                       "kind": image["kind"], "sif": bool(image["sif"]),
                       "present": _image_present(image, where, project_root)})
    weights = [{"id": w["id"], "required": bool(w.get("required", False)),
                "present": _weight_present(w, where["weights_root"])}
               for w in recipe.get("weights", [])]
    all_images = all(i["present"] for i in images)
    required_weights = all(w["present"] for w in weights if w["required"])
    if _build_running(where["state_dir"], tool):
        status = "building"
    elif state.get("status") == "building":
        status = "failed"
        state = {**state, "status": "failed", "reason_code": "build_interrupted",
                 "message": "The build stopped before it finished. Run build again; downloads are reused."}
    elif state.get("status") == "failed":
        status = "failed"
    elif not any(i["present"] for i in images):
        status = "not-installed"
    elif not all_images or not required_weights:
        status = "incomplete"
    elif state.get("status") == "ready" and not _matches_verified_images(recipe, where, project_root, state):
        status = "present-unverified"
    elif state.get("status") == "ready" and state.get("recipe_digest") == _recipe_digest(recipe, project_root):
        status = "ready"
    elif state.get("status") == "ready":
        status = "ready-recipe-changed"
    else:
        status = "present-unverified"
    return {"tool": tool, "name": recipe["name"], "label": recipe["label"],
            "modules": recipe["modules"], "status": status, "images": images, "weights": weights,
            "origin": state.get("origin"), "verified_at": state.get("verified_at"),
            "step": state.get("step"), "reason_code": state.get("reason_code"),
            "message": state.get("message"), "smoke": state.get("smoke"),
            "published": state.get("published") or [],
            "log_path": str(where["state_dir"] / tool / "build.log")}


# ------------------------------------------------------------------ plan

def _apptainer() -> str | None:
    return shutil.which("apptainer") or shutil.which("singularity")


def _free_bytes(path: Path) -> int:
    ancestor = path
    while not ancestor.exists() and ancestor != ancestor.parent:
        ancestor = ancestor.parent
    return shutil.disk_usage(ancestor).free


def tool_plan(recipe: dict, where: dict[str, Path], project_root: Path = PROJECT_ROOT, *, replace: bool = False) -> dict:
    blockers = []
    runtime = _apptainer()
    if not runtime and any(i["sif"] for i in recipe["images"]):
        blockers.append({"reason_code": "apptainer_missing",
                         "message": "Install Apptainer (https://apptainer.org/docs/admin/main/installation.html) and re-run."})
    if os.environ.get("BMS_TOOLS_APPTAINER_BUILD_FLAGS", "").strip():
        try:
            _apptainer_build_flags()
        except ToolError as exc:
            blockers.append({"reason_code": exc.reason_code, "message": exc.message})
    steps = []
    image_gb = 0.0
    needs_docker = False
    for image in recipe["images"]:
        source = _image_source(image)
        already_present = _image_present(image, where, project_root)
        will_build = replace or not already_present
        if image["kind"] == "docker" and (not image["sif"] or will_build):
            needs_docker = True
        if will_build:
            if source is not None and not (project_root / source).is_file():
                blockers.append({"reason_code": "recipe_definition_missing", "message": f"Missing {source}"})
            for item in image.get("requires_files", []):
                if not (project_root / item).exists():
                    blockers.append({"reason_code": "build_input_missing",
                                     "message": f"{image['filename']} needs {item}, which is not shipped. "
                                                + str(image.get("requires_note", "Create it, then re-run."))})
            image_gb += float(image.get("approx_size_gb", 0))
        steps.append({"step": f"build:{image['filename']}", "kind": image["kind"],
                      "definition": source or (image.get("pull") or {}).get("uri")
                      or " ".join(str(a) for a in image["script"]["argv"]),
                      "output": _image_where(image, where, project_root), "needs": image.get("needs", []),
                      "sources": image.get("sources", []), "approx_size_gb": image.get("approx_size_gb"),
                      "already_present": already_present})
    if needs_docker and not _docker():
        blockers.append({"reason_code": "docker_missing",
                         "message": "This tool is built from a Dockerfile. Install Docker or Podman and re-run "
                                    "(set BMS_TOOLS_CONTAINER_RUNTIME=docker or podman to choose)."})
    for weight in recipe.get("weights", []):
        fetch = weight["fetch"]
        steps.append({"step": f"weights:{weight['id']}", "method": fetch["type"],
                      "required": bool(weight.get("required", False)),
                      "selected_by_default": bool(weight.get("default", weight.get("required", False))),
                      "license": weight.get("license"), "approx_size_gb": weight.get("approx_size_gb"),
                      "source": fetch.get("source") or [f["url"] for f in fetch.get("files", [])],
                      "instructions": fetch.get("instructions"),
                      "already_present": _weight_present(weight, where["weights_root"])})
    needed = int(image_gb * 3 * 1024 ** 3)
    free = _free_bytes(where["container_dir"])
    if needed and free < needed:
        blockers.append({"reason_code": "disk_space_low",
                         "message": f"Building needs about {image_gb * 3:.0f} GB free at {where['container_dir']}; {free / 1024 ** 3:.0f} GB available."})
    return {"schema": SCHEMA, "tool": recipe["id"], "name": recipe["name"], "label": recipe["label"],
            "upstream": recipe["upstream"], "license": recipe.get("license"),
            "notes": recipe.get("notes"), "container_runtime": runtime,
            "container_dir": str(where["container_dir"]), "weights_root": str(where["weights_root"]),
            "steps": steps, "blockers": blockers, "status": "blocked" if blockers else "planned"}


# ----------------------------------------------------------------- build

class _Run:
    """One build/verify run: owns the lock, the log and the state file."""

    def __init__(self, recipe, where, project_root):
        self.recipe, self.where, self.project_root = recipe, where, project_root
        self.dir = where["state_dir"] / recipe["id"]
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.dir / "build.log"
        self._lock = open(self.dir / "lock", "a+")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._lock.close()
            raise ToolError("build_already_running",
                            f"{recipe['id']} is already being built. Follow it with: tools log {recipe['id']}") from exc
        self.state = _read_state(where["state_dir"], recipe["id"])

    def save(self, **changes):
        self.state.update(changes)
        self.state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        _write_json(self.dir / "state.json", self.state)

    def log(self, text):
        with open(self.log_path, "a", encoding="utf-8") as stream:
            stream.write(f"[{time.strftime('%H:%M:%S')}] {text}\n")

    def command(self, argv, *, step, reason_code, env=None, cwd=None):
        self.save(status=self.state.get("status", "building"), step=step)
        self.log("$ " + " ".join(shlex.quote(str(a)) for a in argv))
        with open(self.log_path, "a", encoding="utf-8") as stream:
            code = subprocess.call([str(a) for a in argv], stdout=stream, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, env=env, cwd=cwd)
        if code != 0:
            raise ToolError(reason_code, f"Step {step} exited with code {code}. See the log.")

    def close(self):
        self._lock.close()


def _gpu_available() -> bool:
    return bool(shutil.which("nvidia-smi")) and subprocess.call(
        ["nvidia-smi"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0


def _smoke(run: _Run, image: dict, path: Path | None, *, docker_ref: str | None = None) -> list[dict]:
    results = []
    gpu = _gpu_available()
    if not image["sif"]:
        checks = image.get("smoke", [])
        if image["kind"] == "script":
            for check in checks:
                name = check.get("name") or " ".join(check["argv"][:2])
                if check.get("gpu") and not gpu:
                    results.append({"check": name, "image": image["filename"], "result": "skipped-no-gpu"})
                    run.log(f"skipped (no NVIDIA GPU visible): {name}")
                    continue
                run.command(check["argv"], step=f"smoke:{image['filename']}:{name}", reason_code="smoke_test_failed",
                            cwd=run.project_root)
                results.append({"check": name, "image": image["filename"], "result": "passed"})
            return results
        if not checks:
            return results
        docker = _docker()
        if not docker:
            raise ToolError("docker_missing", "Docker or Podman is required to check this image.")
        ref = docker_ref or _docker_active_ref(image)[0] or _docker_tag(image)
        for check in checks:
            name = check.get("name") or " ".join(check["argv"][:2])
            if check.get("gpu") and not gpu:
                results.append({"check": name, "image": image["filename"], "result": "skipped-no-gpu"})
                run.log(f"skipped (no NVIDIA GPU visible): {name}")
                continue
            argv = [docker, "run", "--rm", "--network", "none"] + (["--gpus", "all"] if check.get("gpu") else []) + [ref] + check["argv"]
            run.command(argv, step=f"smoke:{image['filename']}:{name}", reason_code="smoke_test_failed")
            results.append({"check": name, "image": image["filename"], "result": "passed"})
        return results
    runtime = _apptainer()
    if not runtime:
        raise ToolError("apptainer_missing", "Apptainer is required to check an image.")
    if image.get("run_definition_test", image["kind"] == "def"):
        run.command([runtime, "test", path], step=f"smoke:{image['filename']}:definition-test",
                    reason_code="smoke_test_failed")
        results.append({"check": "definition-test", "image": image["filename"], "result": "passed"})
    for check in image.get("smoke", []):
        name = check.get("name") or " ".join(check["argv"][:2])
        if check.get("gpu") and not gpu:
            results.append({"check": name, "image": image["filename"], "result": "skipped-no-gpu"})
            run.log(f"skipped (no NVIDIA GPU visible): {name}")
            continue
        argv = [runtime, "exec"] + (["--nv"] if check.get("gpu") else []) + [path] + check["argv"]
        run.command(argv, step=f"smoke:{image['filename']}:{name}", reason_code="smoke_test_failed")
        results.append({"check": name, "image": image["filename"], "result": "passed"})
    return results


def _download(run: _Run, url: str, destination: Path, sha256: str | None, what: str = "weights") -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".partial")
    offset = partial.stat().st_size if partial.exists() else 0
    request = urllib.request.Request(url, headers={"User-Agent": "biomodstack-tools"})
    if offset:
        request.add_header("Range", f"bytes={offset}-")
    run.log(f"download {url} -> {destination} (resume at {offset})")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            mode = "ab" if offset and response.status == 206 else "wb"
            with open(partial, mode) as stream:
                shutil.copyfileobj(response, stream, 1024 * 1024)
    except OSError as exc:
        raise ToolError(f"{what}_download_failed", f"{url}: {exc}. Run build again to resume.") from exc
    if sha256:
        digest = hashlib.sha256()
        with open(partial, "rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != sha256:
            partial.unlink()
            raise ToolError(f"{what}_hash_mismatch", f"{url} does not match the recipe hash; the partial file was removed.")
    os.replace(partial, destination)


def _fetch_weights(run: _Run, selected: set[str] | None, accepted: set[str]) -> None:
    recipe, where = run.recipe, run.where
    for weight in recipe.get("weights", []):
        chosen = (weight["id"] in selected) if selected is not None else bool(
            weight.get("default", weight.get("required", False)))
        if not chosen or _weight_present(weight, where["weights_root"]):
            continue
        step = f"weights:{weight['id']}"
        run.save(step=step)
        fetch = weight["fetch"]
        if fetch["type"] == "manual":
            # Nothing is downloaded here, so there is no licence for us to ask about: the user obtains the file.
            raise ToolError("weights_manual_step",
                            f"{weight['id']} must be placed by hand: {fetch.get('instructions', 'see upstream')}")
        license_id = (weight.get("license") or {}).get("id")
        if license_id and license_id not in accepted:
            raise ToolError("license_not_accepted",
                            f"{weight['id']} is under {license_id} ({(weight.get('license') or {}).get('url', 'see upstream')}). "
                            f"Read it, then re-run with --accept-license {license_id}")
        if fetch["type"] == "url":
            for item in fetch["files"]:
                target = where["weights_root"] / item["dest"]
                if not target.exists():
                    _download(run, item["url"], target, item.get("sha256"))
                if item.get("extract") == "tar":
                    # An upstream archive: unpacked next to itself, then dropped.
                    import tarfile
                    with tarfile.open(target) as archive:
                        archive.extractall(target.parent, filter="data")
                    target.unlink()
        else:
            where["weights_root"].mkdir(parents=True, exist_ok=True)
            # Downloaders such as "dorado download" exit 1 when the folder they write into is absent.
            for expected in weight["present_if"]:
                (where["weights_root"] / expected).parent.mkdir(parents=True, exist_ok=True)
            # The same image BMS runs: built, adopted, or in the managed store.
            wanted = fetch.get("image") or recipe["images"][0]["filename"]
            spec = next((item for item in recipe["images"] if item["filename"] == wanted), {"filename": wanted})
            if spec.get("kind") == "docker" and not spec.get("sif"):
                docker = _docker()
                if not docker:
                    raise ToolError("docker_missing", "Docker or Podman is required to fetch these weights.")
                ref = _docker_active_ref(spec)[0] or _docker_tag(spec)
                run.command([docker, "run", "--rm", "-v", f"{where['weights_root']}:/weights", ref] + fetch["argv"],
                            step=step, reason_code="weights_download_failed")
            else:
                image = _sif_path(spec, where, run.project_root) or where["container_dir"] / wanted
                run.command([_apptainer(), "exec", "--bind", f"{where['weights_root']}:/weights", image] + fetch["argv"],
                            step=step, reason_code="weights_download_failed")
        if not _weight_present(weight, where["weights_root"]):
            raise ToolError("weights_incomplete", f"{weight['id']} finished but expected files are missing: {weight['present_if']}")
        owned_weights = sorted(set(run.state.get("owned_weights") or []) | {weight["id"]})
        run.save(owned_weights=owned_weights)


def _record_verified_images(run: _Run) -> dict[str, dict]:
    identities = {}
    for image in run.recipe["images"]:
        identity = _verified_image_identity(image, run.where, run.project_root)
        if identity is not None:
            identities[image["filename"]] = identity
    return identities


def _finish_ready(run: _Run, smoke: list[dict], origin: str) -> None:
    run.save(status="ready", step=None, reason_code=None, message=None, origin=origin, smoke=smoke,
             recipe_digest=_recipe_digest(run.recipe, run.project_root),
             verified_images=_record_verified_images(run),
             verified_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    _sync_manifest(run)


def _guard(run: _Run, work) -> dict:
    try:
        work()
    except ToolError as exc:
        run.log(f"FAILED [{exc.reason_code}] {exc.message}")
        run.save(status="failed", reason_code=exc.reason_code, message=exc.message)
    except Exception as exc:
        run.log(f"FAILED [unexpected_error] {exc}")
        run.save(status="failed", reason_code="unexpected_error", message=str(exc))
    finally:
        run.close()
    return tool_status(run.recipe, run.where, run.project_root)


def _record_script_ownership(run: _Run, image: dict) -> None:
    owned = dict(run.state.get("owned") or {})
    owned[image["filename"]] = {
        "kind": "script",
        "uninstall_argv": list(image["script"].get("uninstall_argv") or []),
        "owned_dirs": list(image["script"].get("owned_dirs") or []),
    }
    run.save(
        owned=owned,
        installed=sorted(set(run.state.get("installed", [])) | {image["filename"]}),
    )


def build_tool(recipe, where, project_root=PROJECT_ROOT, *, replace=False, weights=None,
               accepted_licenses=(), skip_weights=False) -> dict:
    plan = tool_plan(recipe, where, project_root, replace=replace)
    if plan["blockers"]:
        first = plan["blockers"][0]
        raise ToolError(first["reason_code"], first["message"])
    extra = _apptainer_build_flags()
    run = _Run(recipe, where, project_root)

    def work():
        run.log_path.write_text("", encoding="utf-8")
        run.save(status="building", reason_code=None, message=None, origin="built", smoke=None,
                 published=[], started_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        staging = where["container_dir"] / ".tools-build" / recipe["id"]
        staging.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env.setdefault("APPTAINER_TMPDIR", str(_safe_apptainer_tmpdir(staging)))
        smoke = []
        published: list[str] = []
        for image in recipe["images"]:
            step = f"build:{image['filename']}"
            target = where["container_dir"] / image["filename"] if image["sif"] else None
            found = _sif_path(image, where, project_root) if target else None
            present = (found is not None or target.is_symlink()) if target else _image_present(image, where, project_root)
            if present and not replace:
                run.log(f"keeping existing {_image_where(image, where, project_root)} (use --replace to rebuild it)")
                smoke.extend(_smoke(run, image, found or target))
                _activate_managed_image(run, image, found or target)
                continue
            for base in image.get("needs", []):
                if not (where["container_dir"] / base).exists():
                    raise ToolError("base_image_missing",
                                    f"{image['filename']} is built on top of {base}, which is not in "
                                    f"{where['container_dir']}. Build the tool that provides {base} first.")
            if image["kind"] == "script":
                run.command(image["script"]["argv"], step=step, reason_code="image_build_failed",
                            env=env, cwd=project_root)
                smoke.extend(_smoke(run, image, None))
                published.append(image["filename"])
                _record_script_ownership(run, image)
                run.save(published=list(published))
                continue
            if image["kind"] == "docker":
                docker, spec, tag = _docker(), image["docker"], _docker_tag(image)
                run.command([docker, "build", "--file", project_root / spec["file"], "--tag", tag,
                             project_root / spec.get("context", ".")],
                            step=step, reason_code="image_build_failed", cwd=project_root)
                built = _docker_image_id(docker, tag) or ""
                run.log(f"built {tag} image id {built}")
                if not image["sif"]:
                    smoke.extend(_smoke(run, image, None, docker_ref=tag))
                    owned = dict(run.state.get("owned") or {})
                    owned[image["filename"]] = {"kind": "docker", "tag": tag, "image_id": built}
                    published.append(image["filename"])
                    run.save(image_ids={**run.state.get("image_ids", {}), tag: built},
                             owned=owned,
                             installed=sorted(set(run.state.get("installed", [])) | {image["filename"]}),
                             published=list(published))
                    continue
                archive = staging / (image["filename"] + ".docker.tar")
                run.command([docker, "save", "--output", archive, tag], step=step,
                            reason_code="image_build_failed")
            candidate = staging / image["filename"]
            argv = [_apptainer(), "build", "--force", *extra]
            if image["kind"] == "docker":
                run.command(argv + [candidate, f"docker-archive://{archive}"], step=step,
                            reason_code="image_build_failed", env=env, cwd=project_root)
                archive.unlink(missing_ok=True)
            elif image["kind"] == "pull" and image["pull"]["uri"].startswith("https://"):
                _download(run, image["pull"]["uri"], candidate, image["pull"].get("sha256"), what="image")
            elif image["kind"] == "pull":
                run.command(argv + [candidate, image["pull"]["uri"]], step=step,
                            reason_code="image_build_failed", env=env, cwd=project_root)
            else:
                for key, value in sorted((image.get("build_args") or {}).items()):
                    value = str(value).replace("{container_dir}", str(where["container_dir"]))
                    argv += ["--build-arg", f"{key}={value}"]
                run.command(argv + [candidate, project_root / image["def"]], step=step,
                            reason_code="image_build_failed", env=env,
                            cwd=project_root / image.get("build_dir", "."))
            # Checked before it is installed: a failing image never replaces a working one.
            smoke.extend(_smoke(run, {**image, "smoke": [c for c in image.get("smoke", [])]}, candidate))
            os.replace(candidate, target)
            _activate_managed_image(run, image, target)
            owned = dict(run.state.get("owned") or {})
            identity = _file_identity(target)
            if identity is not None:
                owned[image["filename"]] = identity
            linked = sorted(set(run.state.get("linked", [])) - {image["filename"]})
            published.append(image["filename"])
            run.save(owned=owned, linked=linked,
                     installed=sorted(set(run.state.get("installed", [])) | {image["filename"]}),
                     published=list(published))
        shutil.rmtree(staging, ignore_errors=True)
        if not skip_weights:
            _fetch_weights(run, set(weights) if weights else None, set(accepted_licenses))
        missing = [w["id"] for w in recipe.get("weights", [])
                   if w.get("required") and not _weight_present(w, where["weights_root"])]
        if missing:
            run.save(status="incomplete", step=None, reason_code="weights_missing",
                     message=f"Images built, but required weights are not present: {', '.join(missing)}",
                     origin="built", smoke=smoke,
                     recipe_digest=_recipe_digest(run.recipe, run.project_root),
                     verified_images=_record_verified_images(run),
                     verified_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
            _sync_manifest(run)
            return
        _finish_ready(run, smoke, "built")
    return _guard(run, work)


def _adopt_local_ownership(run: _Run, image: dict, path: Path | None) -> None:
    owned = dict(run.state.get("owned") or {})
    filename = image["filename"]
    if filename in owned:
        return
    installed = set(run.state.get("installed", []))
    linked = set(run.state.get("linked", []))
    image_ids = dict(run.state.get("image_ids") or {})
    if image["kind"] == "script":
        _record_script_ownership(run, image)
        return
    if image["kind"] == "docker" and not image["sif"]:
        ref, image_id = _docker_active_ref(image)
        if ref:
            owned[filename] = {"kind": "docker", "tag": ref, "image_id": image_id or ""}
            if image_id:
                image_ids[ref] = image_id
            installed.add(filename)
            run.save(owned=owned, installed=sorted(installed), image_ids=image_ids)
        return
    if image["sif"] and path is not None:
        direct = run.where["container_dir"] / filename
        if direct.is_symlink():
            ident = _symlink_identity(direct)
            if ident is not None:
                owned[filename] = ident
                linked.add(filename)
                run.save(owned=owned, linked=sorted(linked))
        elif direct.is_file():
            ident = _file_identity(direct)
            if ident is not None:
                owned[filename] = ident
                installed.add(filename)
                run.save(owned=owned, installed=sorted(installed))


def _verify_locked(run: _Run, *, adopt_local: bool = False) -> None:
    recipe, where, project_root = run.recipe, run.where, run.project_root
    run.log("verify (adopt-local)" if adopt_local else "verify")
    smoke = []
    for image in recipe["images"]:
        path = _sif_path(image, where, project_root) if image["sif"] else None
        if not _image_present(image, where, project_root):
            raise ToolError("image_missing",
                            f"{_image_where(image, where, project_root)} is not present. Build it or adopt an existing image.")
        smoke.extend(_smoke(run, image, path))
        _activate_managed_image(run, image, path)
        if adopt_local:
            _adopt_local_ownership(run, image, path)
    missing = [w["id"] for w in recipe.get("weights", [])
               if w.get("required") and not _weight_present(w, where["weights_root"])]
    if missing:
        raise ToolError("weights_missing", f"Required weights are not present: {', '.join(missing)}")
    origin = "adopted" if adopt_local and not run.state.get("origin") else (run.state.get("origin") or "existing")
    _finish_ready(run, smoke, origin)


def verify_tool(recipe, where, project_root=PROJECT_ROOT, *, adopt_local: bool = False) -> dict:
    run = _Run(recipe, where, project_root)
    return _guard(run, lambda: _verify_locked(run, adopt_local=adopt_local))


def adopt_tool(recipe, where, source: Path, project_root=PROJECT_ROOT, *, image_name=None, copy=False) -> dict:
    names = [i["filename"] for i in recipe["images"] if i["sif"]]
    if not names:
        raise ToolError("adopt_not_applicable", "This tool has no .sif image to adopt; its images live in Docker or "
                                                "are placed by a script. Build them yourself, then run verify.")
    name = image_name or (names[0] if len(names) == 1 else None)
    if name not in names:
        raise ToolError("image_name_required", f"This tool has several images; pass --image with one of: {', '.join(names)}")
    source = source.expanduser().resolve()
    if not source.is_file():
        raise ToolError("adopt_source_missing", f"{source} is not a file")
    run = _Run(recipe, where, project_root)
    try:
        target = where["container_dir"] / name
        created = None
        if target.exists() or target.is_symlink():
            if target.resolve() != source:
                raise ToolError("image_already_present", f"{target} already exists. Remove it first or verify it as it is.")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                if copy:
                    staged = target.with_name(f".{target.name}.adopt.{os.getpid()}.tmp")
                    try:
                        shutil.copy2(source, staged)
                        os.replace(staged, target)
                    except Exception:
                        staged.unlink(missing_ok=True)
                        raise
                    created = "copy"
                else:
                    target.symlink_to(source)
                    created = "link"
            except OSError as exc:
                raise ToolError("adopt_failed", f"Could not place {target}: {exc}") from exc
        owned = dict(run.state.get("owned") or {})
        installed = set(run.state.get("installed", []))
        linked = set(run.state.get("linked", []))
        if created == "copy":
            identity = _file_identity(target)
            if identity is not None:
                owned[name] = identity
            installed.add(name)
            linked.discard(name)
        elif created == "link":
            identity = _symlink_identity(target)
            if identity is not None:
                owned[name] = identity
            linked.add(name)
            installed.discard(name)
        run.save(status="adopted", origin="adopted", reason_code=None, message=None,
                 owned=owned, installed=sorted(installed), linked=sorted(linked))
        _sync_manifest(run)
        if all(_image_present(i, where, project_root) for i in recipe["images"]):
            try:
                _verify_locked(run)
            except ToolError as exc:
                run.log(f"FAILED [{exc.reason_code}] {exc.message}")
                run.save(status="failed", reason_code=exc.reason_code, message=exc.message)
            except Exception as exc:
                run.log(f"FAILED [unexpected_error] {exc}")
                run.save(status="failed", reason_code="unexpected_error", message=str(exc))
    finally:
        run.close()
    return tool_status(recipe, where, project_root)


def _check_remove_guard(recipe: dict) -> None:
    """Refuse removing instrument services while an active MinKNOW run is in progress."""
    if recipe.get("remove_guard") != "minknow_active_run" and recipe.get("id") != "ont-minknow":
        return
    explicit_url = os.environ.get("BMS_ONT_MINKNOW_STATUS_URL", "").strip()
    if explicit_url:
        url = explicit_url
    else:
        base = os.environ.get("BMS_HOST_AGENT_URL", "http://127.0.0.1:18798").strip() or "http://127.0.0.1:18798"
        url = base.rstrip("/") + "/ont/status"
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=2) as resp:
            if getattr(resp, "status", 200) >= 400:
                return
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return
    if not isinstance(payload, dict):
        return
    active = False
    if payload.get("sequencing_active") is True:
        active = True
    for key in ("active_runs", "active_protocols", "running_protocols"):
        val = payload.get(key)
        if (isinstance(val, list) and len(val) > 0) or (isinstance(val, int) and val > 0):
            active = True
    status_str = str(payload.get("status") or "").strip().lower()
    if status_str in ("running", "sequencing", "active_run"):
        active = True
    for key in ("positions", "flow_cells", "devices"):
        items = payload.get(key)
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("active_run") or item.get("protocol_running"):
                    active = True
                for state_key in ("state", "status", "protocol_state"):
                    sv = str(item.get(state_key) or "").strip().lower()
                    if sv in ("running", "sequencing", "protocol_running", "active"):
                        active = True
    if active:
        raise ToolError(
            "minknow_active_run",
            "Cannot remove ont-minknow while a MinKNOW sequencing run is active. Stop the active run first.",
        )


def _safe_owned_dir(rel: str, where: dict[str, Path]) -> Path | None:
    text = str(rel or "").strip()
    if not text:
        return None
    if text.startswith("weights:"):
        base = where["weights_root"]
        sub = text[len("weights:"):]
    else:
        base = where["container_dir"]
        sub = text
    sub_path = Path(sub)
    if sub_path.is_absolute() or ".." in sub_path.parts or not sub_path.parts:
        return None
    base_abs = os.path.abspath(str(base))
    target_abs = os.path.abspath(str(base / sub_path))
    if not target_abs.startswith(base_abs + os.sep):
        return None
    return Path(target_abs)


def _path_size_bytes(path: Path) -> int:
    if path.is_symlink():
        return 0
    try:
        if path.is_file():
            return path.stat().st_size
        if path.is_dir():
            total = 0
            for root, _dirs, files in os.walk(path):
                for name in files:
                    try:
                        fp = Path(root) / name
                        if not fp.is_symlink():
                            total += fp.stat().st_size
                    except OSError:
                        pass
            return total
    except OSError:
        pass
    return 0


def _shared_weight_rels(where: dict[str, Path], tool: str) -> set[str]:
    rels: set[str] = set()
    for other in _other_manifests(where, tool):
        for entry in (other.get("artifacts") or {}).get("weights") or []:
            if isinstance(entry, dict):
                for rel in entry.get("present_if") or []:
                    if isinstance(rel, str):
                        rels.add(rel)
    return rels


def _prune_empty_parents(path: Path, stop_at: Path) -> None:
    stop_abs = os.path.abspath(str(stop_at))
    parent = path.parent
    while os.path.abspath(str(parent)).startswith(stop_abs + os.sep):
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def _prune_superseded_store_objects(
    run: _Run,
    selector: str,
    keep_digest: str,
    previous_bindings: list[dict],
) -> list[str]:
    """Prune .image-store objects superseded by an atomic update when unreferenced."""
    pruned: list[str] = []
    lifecycle = _store_lifecycle_module(run.project_root)
    if lifecycle is None:
        return pruned
    by_store: dict[Path, set[str]] = {}
    for b in previous_bindings:
        if not isinstance(b, dict) or b.get("selector") != selector:
            continue
        old_digest = str(b.get("sha256") or "")
        sr = str(b.get("store_root") or "").strip()
        if old_digest and old_digest != keep_digest and sr:
            by_store.setdefault(Path(sr), set()).add(old_digest)
    for store_root, digests in by_store.items():
        if not (store_root / "references" / "state.json").is_file():
            continue
        try:
            with lifecycle.transaction(store_root) as root:
                state = lifecycle.load_state(root)
                leased_digests = {
                    d for lease in (state.get("leases") or {}).values()
                    for d in (lease.get("identities") or {})
                }
                current_ids = set(state["current"].values())
                changed = False
                for rel_id in list(state["releases"].keys()):
                    if rel_id in current_ids:
                        continue
                    rel_imgs = state["releases"][rel_id].get("images") or {}
                    entry = rel_imgs.get(selector)
                    if isinstance(entry, dict) and entry.get("sha256") in digests:
                        if entry.get("sha256") in leased_digests:
                            continue
                        rest = {k: v for k, v in rel_imgs.items() if k != selector}
                        if not rest:
                            state["releases"].pop(rel_id, None)
                        else:
                            state["releases"][rel_id]["images"] = rest
                        changed = True
                if changed:
                    lifecycle.save_state(root, state)
                for digest in sorted(digests):
                    if _delete_unreferenced_store_object(root, digest, where=run.where, tool=run.recipe["id"], state=state):
                        pruned.append(str(root / "objects" / "sha256" / digest / "runtime.sif"))
        except Exception as exc:
            run.log(f"warning: could not prune superseded store objects in {store_root}: {exc}")
    return pruned


def _staging_docker_tag(tag: str) -> str:
    tail = tag.rsplit("/", 1)[-1]
    if ":" in tail:
        return f"{tag}.bms-stage-{os.getpid()}"
    return f"{tag}:bms-stage-{os.getpid()}"


def update_tool(
    recipe,
    where,
    project_root=PROJECT_ROOT,
    *,
    weights=None,
    accepted_licenses=(),
    skip_weights: bool = False,
) -> dict:
    """Atomic stage -> smoke -> swap -> prune update for a tool recipe."""
    plan = tool_plan(recipe, where, project_root, replace=True)
    if plan["blockers"]:
        first = plan["blockers"][0]
        raise ToolError(first["reason_code"], first["message"])
    extra = _apptainer_build_flags()
    run = _Run(recipe, where, project_root)
    pruned: list[str] = []

    def work():
        manifest = read_manifest(where, recipe["id"])
        prev_bindings = list(run.state.get("image_store_bindings") or []) + list(
            ((manifest.get("artifacts") or {}).get("image_store_bindings") or [])
        )
        run.log("update: stage -> smoke -> swap -> prune")
        run.save(status="building", reason_code=None, message=None, smoke=None,
                 published=[], started_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        staging = where["container_dir"] / ".tools-build" / f"{recipe['id']}-update-{os.getpid()}"
        staging.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env.setdefault("APPTAINER_TMPDIR", str(_safe_apptainer_tmpdir(staging)))
        smoke: list[dict] = []
        published: list[str] = []
        try:
            for image in recipe["images"]:
                step = f"update:{image['filename']}"
                for base in image.get("needs", []):
                    if not (where["container_dir"] / base).exists():
                        raise ToolError("base_image_missing",
                                        f"{image['filename']} is built on top of {base}, which is not in "
                                        f"{where['container_dir']}. Build the tool that provides {base} first.")
                if image["kind"] == "script":
                    spec = image["script"]
                    update_argv = list(spec.get("update_argv") or (list(spec["argv"]) + ["--replace"]))
                    run.command(update_argv, step=step, reason_code="image_build_failed",
                                env=env, cwd=project_root)
                    smoke.extend(_smoke(run, image, None))
                    published.append(image["filename"])
                    _record_script_ownership(run, image)
                    run.save(published=list(published))
                    continue
                if image["kind"] == "docker" and not image["sif"]:
                    docker, spec, tag = _docker(), image["docker"], _docker_tag(image)
                    old_id = _docker_image_id(docker, tag)
                    stage_tag = _staging_docker_tag(tag)
                    try:
                        run.command([docker, "build", "--file", project_root / spec["file"], "--tag", stage_tag,
                                     project_root / spec.get("context", ".")],
                                    step=step, reason_code="image_build_failed", cwd=project_root)
                        smoke.extend(_smoke(run, image, None, docker_ref=stage_tag))
                        run.command([docker, "tag", stage_tag, tag], step=f"swap:{image['filename']}",
                                    reason_code="image_swap_failed")
                    finally:
                        subprocess.run([docker, "image", "rm", stage_tag],
                                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
                    new_id = _docker_image_id(docker, tag) or ""
                    if old_id and new_id and old_id != new_id:
                        rm_done = subprocess.run([docker, "image", "rm", old_id],
                                                 capture_output=True, text=True, stdin=subprocess.DEVNULL)
                        if rm_done.returncode == 0:
                            pruned.append(f"docker:{old_id}")
                    owned = dict(run.state.get("owned") or {})
                    owned[image["filename"]] = {"kind": "docker", "tag": tag, "image_id": new_id}
                    published.append(image["filename"])
                    run.save(image_ids={**run.state.get("image_ids", {}), tag: new_id},
                             owned=owned,
                             installed=sorted(set(run.state.get("installed", [])) | {image["filename"]}),
                             published=list(published))
                    continue
                target = where["container_dir"] / image["filename"]
                candidate = staging / image["filename"]
                argv = [_apptainer(), "build", "--force", *extra]
                if image["kind"] == "docker":
                    docker, spec, tag = _docker(), image["docker"], _docker_tag(image)
                    stage_tag = _staging_docker_tag(tag)
                    archive = staging / (image["filename"] + ".docker.tar")
                    try:
                        run.command([docker, "build", "--file", project_root / spec["file"], "--tag", stage_tag,
                                     project_root / spec.get("context", ".")],
                                    step=step, reason_code="image_build_failed", cwd=project_root)
                        run.command([docker, "save", "--output", archive, stage_tag], step=step,
                                    reason_code="image_build_failed")
                        run.command(argv + [candidate, f"docker-archive://{archive}"], step=step,
                                    reason_code="image_build_failed", env=env, cwd=project_root)
                    finally:
                        archive.unlink(missing_ok=True)
                        subprocess.run([docker, "image", "rm", stage_tag],
                                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
                elif image["kind"] == "pull" and image["pull"]["uri"].startswith("https://"):
                    _download(run, image["pull"]["uri"], candidate, image["pull"].get("sha256"), what="image")
                elif image["kind"] == "pull":
                    run.command(argv + [candidate, image["pull"]["uri"]], step=step,
                                reason_code="image_build_failed", env=env, cwd=project_root)
                else:
                    for key, value in sorted((image.get("build_args") or {}).items()):
                        value = str(value).replace("{container_dir}", str(where["container_dir"]))
                        argv += ["--build-arg", f"{key}={value}"]
                    run.command(argv + [candidate, project_root / image["def"]], step=step,
                                reason_code="image_build_failed", env=env,
                                cwd=project_root / image.get("build_dir", "."))
                smoke.extend(_smoke(run, image, candidate))
                os.replace(candidate, target)
                activated = _activate_managed_image(run, image, target)
                selector = _STORE_SELECTORS.get(image["filename"])
                if activated is not None and selector:
                    pruned.extend(_prune_superseded_store_objects(run, selector, activated.parent.name, prev_bindings))
                owned = dict(run.state.get("owned") or {})
                identity = _file_identity(target)
                if identity is not None:
                    owned[image["filename"]] = identity
                linked = sorted(set(run.state.get("linked", [])) - {image["filename"]})
                published.append(image["filename"])
                run.save(owned=owned, linked=linked,
                         installed=sorted(set(run.state.get("installed", [])) | {image["filename"]}),
                         published=list(published))
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        if not skip_weights:
            _fetch_weights(run, set(weights) if weights else None, set(accepted_licenses))
        missing = [w["id"] for w in recipe.get("weights", [])
                   if w.get("required") and not _weight_present(w, where["weights_root"])]
        if missing:
            run.save(status="incomplete", step=None, reason_code="weights_missing",
                     message=f"Images updated, but required weights are not present: {', '.join(missing)}",
                     origin="built", smoke=smoke,
                     recipe_digest=_recipe_digest(run.recipe, run.project_root),
                     verified_images=_record_verified_images(run),
                     verified_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
            _sync_manifest(run)
            return
        _finish_ready(run, smoke, "built")

    status = _guard(run, work)
    return {**status, "updated": status.get("status") in ("ready", "incomplete"), "pruned": pruned}


def remove_tool(
    recipe,
    where,
    project_root=PROJECT_ROOT,
    *,
    purge_weights: bool = False,
    purge_cache: bool = False,
) -> dict:
    """Remove only what this installer put in place, including .image-store bindings and script payloads."""
    _check_remove_guard(recipe)
    run = _Run(recipe, where, project_root)
    try:
        removed, kept, errors = [], [], []
        removed_weights, weights_kept = [], []
        manifest = read_manifest(where, recipe["id"])
        manifest_artifacts = manifest.get("artifacts") if isinstance(manifest.get("artifacts"), dict) else {}
        manifest_scripts = manifest_artifacts.get("scripts") if isinstance(manifest_artifacts.get("scripts"), dict) else {}
        recorded_bindings = []
        for b in list(run.state.get("image_store_bindings") or []) + list(manifest_artifacts.get("image_store_bindings") or []):
            if isinstance(b, dict) and b not in recorded_bindings:
                recorded_bindings.append(b)
        owned = dict(run.state.get("owned") or {})
        installed = set(run.state.get("installed", []))
        linked = set(run.state.get("linked", []))
        image_ids = dict(run.state.get("image_ids") or {})
        owned_weights = set(run.state.get("owned_weights") or [])
        has_owned_map = bool(owned)
        for image in recipe["images"]:
            filename = image["filename"]
            rec = owned.get(filename)
            if not image["sif"]:
                if image["kind"] == "script":
                    is_owned_script = (
                        (isinstance(rec, dict) and rec.get("kind") == "script")
                        or (filename in installed)
                        or (filename in manifest_scripts)
                    )
                    if is_owned_script:
                        spec = image["script"]
                        uninstall_argv = list(spec.get("uninstall_argv") or (rec or {}).get("uninstall_argv") or [])
                        if uninstall_argv:
                            if purge_cache and "--purge-cache" not in uninstall_argv and any("provision_" in str(a) for a in uninstall_argv):
                                uninstall_argv.append("--purge-cache")
                            done = subprocess.run(uninstall_argv, capture_output=True, text=True,
                                                  stdin=subprocess.DEVNULL, cwd=str(project_root))
                            if done.returncode == 0:
                                removed.append(f"script:{filename}")
                            else:
                                detail = (done.stderr or done.stdout or f"exit {done.returncode}").strip()
                                errors.append(f"Failed to uninstall {filename}: {detail}")
                                continue
                        for rel in list(spec.get("owned_dirs") or (rec or {}).get("owned_dirs") or []):
                            target_dir = _safe_owned_dir(rel, where)
                            if target_dir is not None and target_dir.exists():
                                try:
                                    shutil.rmtree(target_dir)
                                    removed.append(str(target_dir))
                                except OSError as exc:
                                    errors.append(f"Failed to remove {target_dir}: {exc}")
                        owned.pop(filename, None)
                        installed.discard(filename)
                    elif _image_present(image, where, project_root):
                        kept.append(_image_where(image, where, project_root))
                    continue
                is_owned_docker = image["kind"] == "docker" and (
                    (isinstance(rec, dict) and rec.get("kind") == "docker")
                    or (not has_owned_map and filename in installed)
                )
                if is_owned_docker:
                    target_tag = (rec or {}).get("tag") or _docker_tag(image)
                    expected_id = (rec or {}).get("image_id") or image_ids.get(target_tag)
                    runtime = _docker()
                    if not runtime:
                        errors.append(f"Cannot remove Docker image {target_tag}: Docker/Podman is not available.")
                        continue
                    compose_file = image["docker"].get("compose_file")
                    if compose_file and (project_root / compose_file).is_file():
                        subprocess.run([runtime, "compose", "-f", str(project_root / compose_file), "down"],
                                       capture_output=True, text=True, stdin=subprocess.DEVNULL, cwd=str(project_root))
                    current_id = _docker_image_id(runtime, target_tag)
                    if current_id is None:
                        owned.pop(filename, None)
                        installed.discard(filename)
                        image_ids.pop(target_tag, None)
                    elif expected_id and current_id != expected_id:
                        kept.append(f"docker:{target_tag}")
                        owned.pop(filename, None)
                        installed.discard(filename)
                        image_ids.pop(target_tag, None)
                    else:
                        done = subprocess.run([runtime, "image", "rm", target_tag],
                                              capture_output=True, text=True, stdin=subprocess.DEVNULL)
                        if done.returncode == 0:
                            still_id = _docker_image_id(runtime, target_tag)
                            if still_id is not None and (not expected_id or still_id == expected_id):
                                errors.append(f"Docker image {target_tag} is still present after removal.")
                                continue
                            removed.append(f"docker:{target_tag}")
                            owned.pop(filename, None)
                            installed.discard(filename)
                            image_ids.pop(target_tag, None)
                        else:
                            detail = (done.stderr or done.stdout or f"exit {done.returncode}").strip()
                            errors.append(f"Failed to remove Docker image {target_tag}: {detail}")
                            continue
                    current_tag = _docker_tag(image)
                    if current_tag != target_tag and _image_present(image, where, project_root):
                        kept.append(_image_where(image, where, project_root))
                elif _image_present(image, where, project_root):
                    kept.append(_image_where(image, where, project_root))
                continue
            path = where["container_dir"] / filename
            raw_link_target = os.readlink(path) if path.is_symlink() else None
            is_owned_link = (isinstance(rec, dict) and rec.get("kind") == "symlink") or (not has_owned_map and filename in linked)
            is_owned_file = (isinstance(rec, dict) and rec.get("kind") == "file") or (not has_owned_map and filename in installed)
            selector = _STORE_SELECTORS.get(filename)
            has_store_binding = bool(selector and any(b.get("selector") == selector for b in recorded_bindings))
            owned_by_tools = bool(is_owned_link or is_owned_file or has_store_binding)
            if is_owned_link:
                if path.is_symlink():
                    if not isinstance(rec, dict):
                        same_link = True
                    else:
                        current_link = _symlink_identity(path)
                        same_link = bool(
                            current_link
                            and current_link.get("target") == rec.get("target")
                            and (rec.get("ino") is None or current_link.get("ino") == rec.get("ino"))
                            and (rec.get("dev") is None or current_link.get("dev") == rec.get("dev"))
                        )
                    if same_link:
                        try:
                            path.unlink()
                            removed.append(str(path))
                            owned.pop(filename, None)
                            linked.discard(filename)
                        except OSError as exc:
                            errors.append(f"Failed to remove {path}: {exc}")
                    else:
                        kept.append(str(path))
                        owned.pop(filename, None)
                        linked.discard(filename)
                elif path.exists():
                    kept.append(str(path))
                    owned.pop(filename, None)
                    linked.discard(filename)
                else:
                    owned.pop(filename, None)
                    linked.discard(filename)
            elif is_owned_file:
                if path.is_file() and not path.is_symlink():
                    same_file = (not isinstance(rec, dict)) or _matches_file_identity(path, rec)
                    if same_file:
                        try:
                            path.unlink()
                            removed.append(str(path))
                            owned.pop(filename, None)
                            installed.discard(filename)
                        except OSError as exc:
                            errors.append(f"Failed to remove {path}: {exc}")
                    else:
                        kept.append(str(path))
                        owned.pop(filename, None)
                        installed.discard(filename)
                elif path.exists() or path.is_symlink():
                    kept.append(str(path))
                    owned.pop(filename, None)
                    installed.discard(filename)
                else:
                    owned.pop(filename, None)
                    installed.discard(filename)
            elif path.exists() or path.is_symlink():
                kept.append(str(path))
            store_removed, store_errors = _unbind_and_gc_managed_image(
                run, image, recorded_bindings=recorded_bindings, owned_by_tools=owned_by_tools,
            )
            removed.extend(store_removed)
            errors.extend(store_errors)
            if path.is_symlink() and raw_link_target and (
                raw_link_target in store_removed or (not path.exists() and ".image-store/objects/sha256/" in raw_link_target)
            ):
                try:
                    path.unlink()
                    removed.append(str(path))
                    if str(path) in kept:
                        kept.remove(str(path))
                except OSError as exc:
                    errors.append(f"Failed to remove dangling compatibility symlink {path}: {exc}")
        # Weights accounting and optional --purge-weights
        weights_root = where["weights_root"]
        weights_root_abs = os.path.abspath(str(weights_root))
        shared_rels = _shared_weight_rels(where, recipe["id"])
        weights_reclaimable_bytes = 0
        for weight in recipe.get("weights", []):
            if not _weight_present(weight, weights_root):
                continue
            rels = list(weight.get("present_if") or [])
            shared = any(r in shared_rels for r in rels)
            if purge_weights and not shared:
                purged_any = False
                for rel in rels:
                    target = Path(os.path.abspath(str(weights_root / rel)))
                    if not str(target).startswith(weights_root_abs + os.sep):
                        continue
                    if target.is_symlink() or target.is_file():
                        try:
                            target.unlink()
                            removed.append(str(target))
                            _prune_empty_parents(target, weights_root)
                            purged_any = True
                        except OSError as exc:
                            errors.append(f"Failed to purge weight {target}: {exc}")
                    elif target.is_dir():
                        try:
                            shutil.rmtree(target)
                            removed.append(str(target))
                            _prune_empty_parents(target, weights_root)
                            purged_any = True
                        except OSError as exc:
                            errors.append(f"Failed to purge weight directory {target}: {exc}")
                if purged_any:
                    removed_weights.append(weight["id"])
                    owned_weights.discard(weight["id"])
            else:
                weights_kept.append(weight["id"])
                for rel in rels:
                    target = weights_root / rel
                    if target.exists():
                        weights_reclaimable_bytes += _path_size_bytes(target)
        if errors:
            message = "; ".join(errors)
            run.log(f"FAILED [remove_failed] {message}")
            run.save(status="failed", reason_code="remove_failed", message=message,
                     owned=owned, installed=sorted(installed), linked=sorted(linked),
                     image_ids=image_ids, owned_weights=sorted(owned_weights))
            _sync_manifest(run)
        else:
            _write_json(run.dir / "state.json", {})
            mpath = manifest_path(where, recipe["id"])
            mpath.unlink(missing_ok=True)
            try:
                mpath.parent.rmdir()
            except OSError:
                pass
    finally:
        run.close()
    status = tool_status(recipe, where, project_root)
    return {
        **status,
        "removed": removed,
        "kept_not_installed_by_tools": kept,
        "removed_weights": removed_weights,
        "weights_kept": weights_kept,
        "weights_reclaimable_bytes": weights_reclaimable_bytes,
    }


# -------------------------------------------------------------- modules

_MODULE_ALIASES = {
    "sequencing": "ont",
    "bms-sequencing": "ont",
    "bms_sequencing": "ont",
    "ngs_ont": "ont",
    "ngs-ont": "ont",
}


def _canonical_module_name(name: str) -> str:
    key = str(name).strip().lower().replace("-", "_")
    return _MODULE_ALIASES.get(key, _MODULE_ALIASES.get(str(name).strip().lower(), str(name).strip()))


def _selection_path(where: dict[str, Path]) -> Path:
    return where["state_dir"] / "selection.json"


def _selection_v2_path(where: dict[str, Path]) -> Path:
    return where["state_dir"].parent / "tools-v2" / "selection.json"


def _read_raw_selection(where: dict[str, Path]) -> tuple[list[str] | None, Path | None]:
    for path in (_selection_v2_path(where), _selection_path(where)):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        chosen = data.get("modules") if isinstance(data, dict) else None
        if isinstance(chosen, list):
            normalized = []
            for raw in chosen:
                if isinstance(raw, str):
                    canon = _canonical_module_name(raw)
                    if canon in MODULES and canon not in normalized:
                        normalized.append(canon)
            return normalized, path
    return None, None


def selected_modules(where: dict[str, Path]) -> list[str] | None:
    """The modules this install chose, unified with install_profile/BMS_FEATURE_NGS_ONT."""
    chosen, sel_path = _read_raw_selection(where)
    try:
        import biomodstack_runtime_profile as profiles
        env_ont = profiles.explicit_feature_env("ngs_ont")
        profile_ont = profiles.explicit_profile_feature("ngs_ont")
        profile_path = profiles.get_install_profile_path()
    except Exception:
        env_ont = None
        profile_ont = None
        profile_path = None

    if chosen is None:
        if env_ont is not None:
            return ["ont"] if env_ont else []
        if profile_ont is not None:
            return ["ont"] if profile_ont else []
        return None

    result = list(chosen)
    # Explicit env override always wins for the canonical sequencing toggle.
    effective_ont = env_ont
    if effective_ont is None and profile_ont is not None and profile_path is not None and sel_path is not None:
        try:
            if profile_path.exists() and profile_path.stat().st_mtime_ns >= sel_path.stat().st_mtime_ns:
                effective_ont = profile_ont
        except OSError:
            pass
    if effective_ont is True and "ont" not in result:
        result.append("ont")
    elif effective_ont is False:
        result = [m for m in result if m != "ont"]
    return sorted(set(result))


def modules_overview(where: dict[str, Path], project_root: Path = PROJECT_ROOT) -> dict:
    chosen = selected_modules(where)
    rows = [tool_status(r, where, project_root) for r in load_recipes(project_root).values()]
    modules = []
    for key, (title, first_party) in MODULES.items():
        tools = [{"tool": r["tool"], "status": r["status"]} for r in rows if key in r["modules"]]
        if first_party:
            state = "included"
        elif not tools:
            state = "no-recipe-yet"
        elif all(t["status"] == "ready" for t in tools):
            state = "ready"
        elif all(t["status"] in ("ready", "present-unverified", "ready-recipe-changed") for t in tools):
            state = "present-unverified"
        else:
            state = "needs-tools"
        modules.append({"module": key, "title": title, "first_party": first_party,
                        "selected": first_party or (chosen is not None and key in chosen),
                        "state": state, "tools": tools})
    return {"schema": SCHEMA, "selection_made": chosen is not None, "modules": modules}


def select_modules(where: dict[str, Path], names: list[str]) -> None:
    normalized = [_canonical_module_name(n) for n in names]
    unknown = [raw for raw, canon in zip(names, normalized) if canon not in MODULES]
    if unknown:
        raise ToolError("unknown_module", f"Unknown module: {', '.join(unknown)}. Known: {', '.join(MODULES)}")
    selected = sorted(set(normalized))
    where["state_dir"].mkdir(parents=True, exist_ok=True)
    with open(where["state_dir"] / "selection.lock", "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            payload = {"schema": SCHEMA, "modules": selected, "features": {"ngs_ont": "ont" in selected}}
            _write_json(_selection_path(where), payload)
            _write_json(_selection_v2_path(where), payload)
            try:
                import biomodstack_runtime_profile as profiles
                profiles.sync_module_feature_toggle("ngs_ont", "ont" in selected)
            except Exception:
                pass
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _render_modules(overview: dict) -> str:
    lines = [f"{'':<3} {'MODULE':<22} {'STATE':<20} TOOLS"]
    for row in overview["modules"]:
        tools = ", ".join(f"{t['tool']} ({t['status']})" for t in row["tools"]) or "-"
        lines.append(f"{'[x]' if row['selected'] else '[ ]'} {row['module']:<22} {row['state']:<20} {tools}")
    lines.append("")
    lines.append("Choose: ./start_ui.sh tools select MODULE [MODULE ...]   then   ./start_ui.sh tools list --selected")
    return "\n".join(lines)


# ------------------------------------------------------------------- CLI

def _render_list(rows: list[dict]) -> str:
    lines = [f"{'TOOL':<16} {'STATUS':<22} {'RECIPE':<18} MODULES"]
    for row in rows:
        lines.append(f"{row['tool']:<16} {row['status']:<22} {row['label']:<18} {', '.join(row['modules'])}")
    lines.append("")
    lines.append("Next: ./start_ui.sh tools plan TOOL   then   ./start_ui.sh tools build TOOL")
    return "\n".join(lines)


def _render_plan(plan: dict) -> str:
    lines = [f"{plan['name']} ({plan['tool']}) - recipe: {plan['label']}",
             f"Upstream: {plan['upstream'].get('homepage')}"]
    if plan.get("license"):
        lines.append(f"License: {plan['license'].get('id')} {plan['license'].get('url', '')}")
    for step in plan["steps"]:
        size = f", about {step['approx_size_gb']} GB" if step.get("approx_size_gb") else ""
        done = " (already present)" if step["already_present"] else ""
        lines.append(f"  {step['step']}{size}{done}")
    if plan.get("notes"):
        lines.append(f"Notes: {plan['notes']}")
    lines.extend(f"BLOCKED [{b['reason_code']}]: {b['message']}" for b in plan["blockers"])
    return "\n".join(lines)


def _render_status(status: dict) -> str:
    lines = [f"{status['name']} ({status['tool']}): {status['status']}"]
    for image in status["images"]:
        lines.append(f"  image {image['filename']}: {'present' if image['present'] else 'missing'}")
    for weight in status["weights"]:
        lines.append(f"  weights {weight['id']}: {'present' if weight['present'] else 'missing'}"
                     f"{' (required)' if weight['required'] else ''}")
    if status["status"] == "failed":
        lines.append(f"FAILED [{status['reason_code']}] at {status['step']}: {status['message']}")
        lines.append(f"Log: {status['log_path']}")
    return "\n".join(lines)


def main(argv=None, project_root: Path = PROJECT_ROOT) -> int:
    parser = argparse.ArgumentParser(prog="start_ui.sh tools", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, help_text, tool=True):
        command = sub.add_parser(name, help=help_text)
        if tool:
            command.add_argument("tool")
        command.add_argument("--json", action="store_true", dest="json_output")
        return command
    listing = add("list", "show every tool and its state on this machine", tool=False)
    listing.add_argument("--selected", action="store_true", help="only tools for the modules you chose")
    add("modules", "show the parts of BioModStack you can choose and what each needs", tool=False)
    select = add("select", "choose which parts this install uses", tool=False)
    select.add_argument("modules", nargs="*", metavar="MODULE")
    plan_cmd = add("plan", "show what building a tool will fetch, build and need")
    plan_cmd.add_argument("--replace", action="store_true", help="plan as if rebuilding images that already exist")
    build = add("build", "build the images, fetch selected weights, run the smoke checks")
    build.add_argument("--detach", action="store_true", help="run in the background; follow with status/log")
    build.add_argument("--replace", action="store_true", help="rebuild images that already exist")
    build.add_argument("--weights", action="append", default=[], help="weights id to fetch; repeatable")
    build.add_argument("--skip-weights", action="store_true")
    build.add_argument("--accept-license", action="append", default=[], help="license id you have read and accept")
    update = add("update", "atomically rebuild, smoke-test, swap and prune a tool")
    update.add_argument("--weights", action="append", default=[], help="weights id to fetch; repeatable")
    update.add_argument("--skip-weights", action="store_true")
    update.add_argument("--accept-license", action="append", default=[], help="license id you have read and accept")
    adopt = add("adopt", "use an image you already built yourself")
    adopt.add_argument("path", type=Path)
    adopt.add_argument("--image", help="which image file this is, for tools with several")
    adopt.add_argument("--copy", action="store_true", help="copy instead of linking")
    verify = add("verify", "run the smoke checks on what is installed")
    verify.add_argument("--adopt-local", action="store_true", help="adopt verified local artifacts into the tools-v2 manifest")
    add("status", "state, failure reason and log path for one tool")
    add("manifest", "show the tools-v2 ownership manifest for one tool")
    log = add("log", "print the build log")
    log.add_argument("--tail", type=int, default=0)
    remove = add("remove", "remove what this installer put in place")
    remove.add_argument("--purge-weights", action="store_true", help="also delete downloaded model weights owned by this tool")
    remove.add_argument("--purge-cache", action="store_true", help="also prune unused shared container cache entries when supported")
    args = parser.parse_args(argv)

    def emit(document, text, ok=True):
        print(json.dumps(document, indent=2, sort_keys=True) if args.json_output else text)
        return 0 if ok else BLOCKED_EXIT
    where = None
    try:
        try:
            import biomodstack_runtime_profile as profiles
            profiles.apply_host_selectors()
        except Exception:
            pass
        where = locations(project_root)
        if args.command == "list":
            rows = [tool_status(r, where, project_root) for r in load_recipes(project_root).values()]
            if args.selected:
                chosen = set(selected_modules(where) or [])
                rows = [r for r in rows if chosen & set(r["modules"])]
            return emit({"schema": SCHEMA, "tools": rows}, _render_list(rows))
        if args.command in ("modules", "select"):
            if args.command == "select":
                select_modules(where, args.modules)
            overview = modules_overview(where, project_root)
            return emit(overview, _render_modules(overview))
        recipe = get_recipe(args.tool, project_root)
        if args.command == "plan":
            plan = tool_plan(recipe, where, project_root, replace=args.replace)
            return emit(plan, _render_plan(plan), not plan["blockers"])
        if args.command == "log":
            path = where["state_dir"] / recipe["id"] / "build.log"
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.exists() else []
            lines = lines[-args.tail:] if args.tail else lines
            return emit({"schema": SCHEMA, "tool": recipe["id"], "log_path": str(path), "lines": lines}, "\n".join(lines))
        if args.command == "status":
            status = tool_status(recipe, where, project_root)
            ok = status["status"] != "failed"
        elif args.command == "manifest":
            manifest = read_manifest(where, recipe["id"])
            return emit({"schema": SCHEMA, "tool": recipe["id"], "manifest": manifest},
                        json.dumps(manifest, indent=2, sort_keys=True))
        elif args.command == "verify":
            status = verify_tool(recipe, where, project_root, adopt_local=args.adopt_local)
            ok = status["status"] == "ready"
        elif args.command == "adopt":
            status = adopt_tool(recipe, where, args.path, project_root, image_name=args.image, copy=args.copy)
            ok = status["status"] != "failed"
        elif args.command == "update":
            status = update_tool(recipe, where, project_root, weights=args.weights,
                                 accepted_licenses=args.accept_license, skip_weights=args.skip_weights)
            ok = status["status"] == "ready" or (args.skip_weights and status["status"] == "incomplete")
        elif args.command == "remove":
            status = remove_tool(recipe, where, project_root,
                                 purge_weights=args.purge_weights, purge_cache=args.purge_cache)
            ok = status["status"] != "failed"
        elif args.detach:
            plan = tool_plan(recipe, where, project_root, replace=args.replace)
            if plan["blockers"]:
                raise ToolError(plan["blockers"][0]["reason_code"], plan["blockers"][0]["message"])
            if _build_running(where["state_dir"], recipe["id"]):
                raise ToolError("build_already_running", f"{recipe['id']} is already being built.")
            forwarded = [a for a in (argv if argv is not None else sys.argv[1:]) if a not in ("--detach", "--json")]
            tool_state_dir = where["state_dir"] / recipe["id"]
            tool_state_dir.mkdir(parents=True, exist_ok=True)
            state_file = tool_state_dir / "state.json"
            before_updated_at = _read_state(where["state_dir"], recipe["id"]).get("updated_at")
            before_stamp = (state_file.stat().st_ino, state_file.stat().st_mtime_ns) if state_file.exists() else None
            launch_log = tool_state_dir / "launch.log"
            with open(launch_log, "w") as out:
                proc = subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), *forwarded],
                                        stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                        start_new_session=True, cwd=str(project_root))
            lock_seen = False
            for _ in range(50):
                if _build_running(where["state_dir"], recipe["id"]):
                    lock_seen = True
                    break
                if proc.poll() is not None:
                    break
                time.sleep(0.1)
            status = tool_status(recipe, where, project_root)
            after_updated_at = _read_state(where["state_dir"], recipe["id"]).get("updated_at")
            after_stamp = (state_file.stat().st_ino, state_file.stat().st_mtime_ns) if state_file.exists() else None
            rc = proc.poll()
            ran = lock_seen or (after_stamp is not None and after_stamp != before_stamp) or (
                after_updated_at is not None and after_updated_at != before_updated_at
            )
            if lock_seen or status["status"] == "building":
                document = {"schema": SCHEMA, **status, "started": True, "launch_state": "running",
                            "launch_log_path": str(launch_log)}
                return emit(document,
                            f"Started building {recipe['id']} in the background.\n"
                            f"Follow: ./start_ui.sh tools status {recipe['id']}   or   tools log {recipe['id']} --tail 40")
            if rc is not None and ran:
                document = {"schema": SCHEMA, **status, "started": True,
                            "launch_state": "completed" if rc == 0 else "exited",
                            "launch_log_path": str(launch_log)}
                return emit(document, _render_status(status), rc == 0)
            if rc is not None:
                document = {"schema": SCHEMA, **status, "started": False, "launch_state": "failed",
                            "launch_log_path": str(launch_log),
                            "reason_code": status.get("reason_code") or "build_start_failed",
                            "message": status.get("message") or f"Background build exited with code {rc}. See {launch_log}"}
                return emit(document, f"BLOCKED [{document['reason_code']}]: {document['message']}", False)
            document = {"schema": SCHEMA, **status, "started": False, "launch_state": "unconfirmed",
                        "launch_log_path": str(launch_log),
                        "reason_code": "build_launch_unconfirmed",
                        "message": f"Background build did not acquire its lock within 5s. See {launch_log}"}
            return emit(document, f"BLOCKED [build_launch_unconfirmed]: {document['message']}", False)
        else:
            status = build_tool(recipe, where, project_root, replace=args.replace, weights=args.weights,
                                accepted_licenses=args.accept_license, skip_weights=args.skip_weights)
            ok = status["status"] == "ready" or (args.skip_weights and status["status"] == "incomplete")
        return emit({"schema": SCHEMA, **status}, _render_status(status), ok)
    except ToolError as exc:
        tool_name = getattr(args, "tool", None)
        log_path = str(where["state_dir"] / tool_name / "build.log") if (where and tool_name) else None
        document = {"schema": SCHEMA, "status": "blocked", "reason_code": exc.reason_code,
                    "message": exc.message, "log_path": log_path}
        print(json.dumps(document, indent=2, sort_keys=True) if getattr(args, "json_output", False)
              else f"BLOCKED [{exc.reason_code}]: {exc.message}")
        return BLOCKED_EXIT


if __name__ == "__main__":
    sys.exit(main())
