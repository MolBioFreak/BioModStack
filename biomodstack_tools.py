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
    need(recipe.get("schema") == RECIPE_SCHEMA, f"schema must be {RECIPE_SCHEMA}")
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
            if "filename" not in image:
                image["filename"] = docker["tag"]
        else:
            script = image["script"]
            need(isinstance(script, dict) and isinstance(script.get("argv"), list) and script["argv"]
                 and isinstance(script.get("check_argv"), list) and script["check_argv"],
                 "image.script needs argv and check_argv")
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
    return {"container_dir": Path(str(paths["container_dir"])),
            "weights_root": Path(str(paths["weights_root"])),
            "state_dir": profiles.get_biomodstack_config_dir() / "tools-v1"}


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
            if (
                current_entry == {"sha256": published.parent.name, "path": str(published)}
                and published == expected_path
                and (root / "references" / f"{lane}.env").is_file()
            ):
                run.log(f"managed image already active: {selector} -> {published} (lane={lane})")
                return published
            manifest = {**existing, selector: {"sha256": published.parent.name, "path": str(published)}}
            commit_release(root, lane, manifest)
        run.log(f"activated managed image {selector} -> {published} (lane={lane})")
        return published
    except Exception as exc:
        raise ToolError(
            "managed_image_activation_failed",
            f"Could not activate {filename} in managed image store {store_root}: {exc}",
        ) from exc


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
        # A Docker image is checked where it lives, without network; a script owns its own checks.
        checks = image.get("smoke", []) if image["kind"] == "docker" else []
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
            image = _sif_path(spec, where, run.project_root) or where["container_dir"] / wanted
            run.command([_apptainer(), "exec", "--bind", f"{where['weights_root']}:/weights", image] + fetch["argv"],
                        step=step, reason_code="weights_download_failed")
        if not _weight_present(weight, where["weights_root"]):
            raise ToolError("weights_incomplete", f"{weight['id']} finished but expected files are missing: {weight['present_if']}")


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
        env.setdefault("APPTAINER_TMPDIR", str(staging))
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
                published.append(image["filename"])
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
            return
        _finish_ready(run, smoke, "built")
    return _guard(run, work)


def _verify_locked(run: _Run) -> None:
    recipe, where, project_root = run.recipe, run.where, run.project_root
    run.log("verify")
    smoke = []
    for image in recipe["images"]:
        path = _sif_path(image, where, project_root) if image["sif"] else None
        if not _image_present(image, where, project_root):
            raise ToolError("image_missing",
                            f"{_image_where(image, where, project_root)} is not present. Build it or adopt an existing image.")
        smoke.extend(_smoke(run, image, path))
        _activate_managed_image(run, image, path)
    missing = [w["id"] for w in recipe.get("weights", [])
               if w.get("required") and not _weight_present(w, where["weights_root"])]
    if missing:
        raise ToolError("weights_missing", f"Required weights are not present: {', '.join(missing)}")
    _finish_ready(run, smoke, run.state.get("origin") or "existing")


def verify_tool(recipe, where, project_root=PROJECT_ROOT) -> dict:
    run = _Run(recipe, where, project_root)
    return _guard(run, lambda: _verify_locked(run))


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


def remove_tool(recipe, where, project_root=PROJECT_ROOT) -> dict:
    """Remove only what this installer put in place. Adopted originals and external replacements are never deleted."""
    run = _Run(recipe, where, project_root)
    try:
        removed, kept, errors = [], [], []
        owned = dict(run.state.get("owned") or {})
        installed = set(run.state.get("installed", []))
        linked = set(run.state.get("linked", []))
        image_ids = dict(run.state.get("image_ids") or {})
        has_owned_map = bool(owned)
        for image in recipe["images"]:
            filename = image["filename"]
            rec = owned.get(filename)
            if not image["sif"]:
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
            is_owned_link = (isinstance(rec, dict) and rec.get("kind") == "symlink") or (not has_owned_map and filename in linked)
            is_owned_file = (isinstance(rec, dict) and rec.get("kind") == "file") or (not has_owned_map and filename in installed)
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
        if errors:
            message = "; ".join(errors)
            run.log(f"FAILED [remove_failed] {message}")
            run.save(status="failed", reason_code="remove_failed", message=message,
                     owned=owned, installed=sorted(installed), linked=sorted(linked), image_ids=image_ids)
        else:
            _write_json(run.dir / "state.json", {})
    finally:
        run.close()
    status = tool_status(recipe, where, project_root)
    return {**status, "removed": removed, "kept_not_installed_by_tools": kept}


# -------------------------------------------------------------- modules

def _selection_path(where: dict[str, Path]) -> Path:
    return where["state_dir"] / "selection.json"


def selected_modules(where: dict[str, Path]) -> list[str] | None:
    """The modules this install chose, or None when nothing was chosen yet."""
    try:
        chosen = json.loads(_selection_path(where).read_text(encoding="utf-8")).get("modules")
    except (OSError, ValueError):
        return None
    return [m for m in chosen if m in MODULES] if isinstance(chosen, list) else None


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
    unknown = [n for n in names if n not in MODULES]
    if unknown:
        raise ToolError("unknown_module", f"Unknown module: {', '.join(unknown)}. Known: {', '.join(MODULES)}")
    where["state_dir"].mkdir(parents=True, exist_ok=True)
    with open(where["state_dir"] / "selection.lock", "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            _write_json(_selection_path(where), {"schema": SCHEMA, "modules": sorted(set(names))})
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
    adopt = add("adopt", "use an image you already built yourself")
    adopt.add_argument("path", type=Path)
    adopt.add_argument("--image", help="which image file this is, for tools with several")
    adopt.add_argument("--copy", action="store_true", help="copy instead of linking")
    add("verify", "run the smoke checks on what is installed")
    add("status", "state, failure reason and log path for one tool")
    log = add("log", "print the build log")
    log.add_argument("--tail", type=int, default=0)
    add("remove", "remove what this installer put in place")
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
        elif args.command == "verify":
            status = verify_tool(recipe, where, project_root)
            ok = status["status"] == "ready"
        elif args.command == "adopt":
            status = adopt_tool(recipe, where, args.path, project_root, image_name=args.image, copy=args.copy)
            ok = status["status"] != "failed"
        elif args.command == "remove":
            status = remove_tool(recipe, where, project_root)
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
