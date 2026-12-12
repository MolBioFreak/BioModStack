"""End-to-end lifecycle tests for bms.tool-recipe.v2, .image-store GC, shared_cache, and portability (R20-R22, D1)."""
from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (REPO_ROOT, SCRIPTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import biomodstack_tools as tools  # noqa: E402
import dorado_p4_preflight as preflight  # noqa: E402
import provision_epi2me_runtime as epi2me_prov  # noqa: E402

EXPECTED_SEQ_RECIPES = {
    "bms-plannotate",
    "dorado",
    "epi2me-16s",
    "epi2me-aav-qc",
    "epi2me-amplicon",
    "epi2me-bacterial-genomes",
    "epi2me-human-variation",
    "epi2me-metagenomics",
    "epi2me-single-cell",
    "epi2me-somatic-variation",
    "epi2me-transcriptomes",
    "ont-clone-validation",
    "ont-minknow",
    "ont-signal-tools",
}

FAKE_APPTAINER = r"""#!/usr/bin/env python3
import os, sys
from pathlib import Path

args = sys.argv[1:]
if not args:
    sys.exit(0)
cmd = args[0]
if cmd == "build":
    if os.environ.get("FAKE_FAIL_BUILD"):
        print("simulated build failure", file=sys.stderr)
        sys.exit(1)
    # Output .sif is first positional argument ending in .sif/.img
    out = None
    i = 1
    while i < len(args):
        a = args[i]
        if a in ("--build-arg",):
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        out = Path(a)
        break
    if out is None:
        sys.exit(2)
    out.parent.mkdir(parents=True, exist_ok=True)
    version = os.environ.get("FAKE_BUILD_VERSION", "v1")
    out.write_bytes(f"fake-sif-payload-{version}\n".encode("utf-8"))
    sys.exit(0)
if cmd == "pull":
    pos = [a for a in args[1:] if not a.startswith("-")]
    out = Path(pos[0])
    uri = pos[1] if len(pos) > 1 else "unknown"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(f"fake-pulled-sif:{uri}\n".encode("utf-8"))
    sys.exit(0)
if cmd in ("test", "exec"):
    if os.environ.get("FAKE_FAIL_SMOKE"):
        print("simulated smoke failure", file=sys.stderr)
        sys.exit(1)
    sys.exit(0)
sys.exit(0)
"""

FAKE_DOCKER = """#!/usr/bin/env python3
import hashlib, json, os, sys
from pathlib import Path

db_path = Path(os.environ["FAKE_DOCKER_DB"])
def load_db():
    if db_path.exists():
        return json.loads(db_path.read_text(encoding="utf-8"))
    return {"tags": {}, "ids": [], "seq": 0, "compose_down": 0}

def save_db(data):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_path.write_text(json.dumps(data), encoding="utf-8")

args = sys.argv[1:]
if not args:
    sys.exit(0)

db = load_db()
if args[0] == "build":
    if os.environ.get("FAKE_FAIL_BUILD"):
        sys.exit(1)
    tag = args[args.index("--tag") + 1]
    db["seq"] += 1
    ver = os.environ.get("FAKE_BUILD_VERSION", "v1")
    img_id = "sha256:" + hashlib.sha256(f"{ver}:{db['seq']}".encode()).hexdigest()
    db["tags"][tag] = img_id
    if img_id not in db["ids"]:
        db["ids"].append(img_id)
    save_db(db)
    sys.exit(0)
if args[0] == "tag":
    src, dst = args[1], args[2]
    if src not in db["tags"]:
        sys.exit(1)
    db["tags"][dst] = db["tags"][src]
    save_db(db)
    sys.exit(0)
if args[:2] == ["image", "inspect"]:
    ref = args[-1]
    if ref in db["tags"]:
        print(db["tags"][ref])
        sys.exit(0)
    if ref in db["ids"]:
        print(ref)
        sys.exit(0)
    sys.exit(1)
if args[:2] == ["image", "rm"]:
    ref = args[-1]
    if ref in db["tags"]:
        old = db["tags"].pop(ref)
        if old not in db["tags"].values() and old in db["ids"]:
            db["ids"].remove(old)
        save_db(db)
        sys.exit(0)
    if ref in db["ids"]:
        db["ids"].remove(ref)
        db["tags"] = {k: v for k, v in db["tags"].items() if v != ref}
        save_db(db)
        sys.exit(0)
    sys.exit(1)
if args[0] == "run":
    if os.environ.get("FAKE_FAIL_SMOKE"):
        print("simulated docker smoke failure", file=sys.stderr)
        sys.exit(1)
    sys.exit(0)
if args[0] == "compose" and "down" in args:
    db["compose_down"] = db.get("compose_down", 0) + 1
    save_db(db)
    sys.exit(0)
sys.exit(0)
"""


def _install_stub(bin_dir: Path, name: str, script: str) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    p = bin_dir / name
    p.write_text(script, encoding="utf-8")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return p


@pytest.fixture
def isolated_tools_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    bin_dir = tmp_path / "bin"
    _install_stub(bin_dir, "apptainer", FAKE_APPTAINER)
    _install_stub(bin_dir, "docker", FAKE_DOCKER)
    docker_db = tmp_path / "docker-db.json"
    home = tmp_path / "home"
    xdg_config = tmp_path / "xdg-config"
    data_dir = tmp_path / "data"
    container_dir = data_dir / "apptainer"
    weights_root = data_dir / "weights"
    store_root = container_dir / ".image-store"
    for d in (home, xdg_config, container_dir, weights_root):
        d.mkdir(parents=True, exist_ok=True)

    for key in (
        "BMS_INSTALL_PROFILE", "BMS_CONFIG_DIR", "BMS_NGS_RUNTIME_SIF",
        "BMS_TOOLS_CONTAINER_RUNTIME", "BMS_ONT_CONTAINER_RUNTIME", "BMS_CONTAINER_RUNTIME",
        "BMS_TOOLS_APPTAINER_BUILD_FLAGS", "BMS_RUNTIME_IMAGE_LANE",
        "FAKE_FAIL_BUILD", "FAKE_FAIL_SMOKE", "FAKE_BUILD_VERSION",
        "BMS_ONT_MINKNOW_STATUS_URL", "BMS_HOST_AGENT_URL",
    ):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("FAKE_DOCKER_DB", str(docker_db))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_config))
    monkeypatch.setenv("BMS_DATA", str(data_dir))
    monkeypatch.setenv("BMS_CONTAINER_DIR", str(container_dir))
    monkeypatch.setenv("BMS_WEIGHTS", str(weights_root))
    monkeypatch.setenv("BMS_RUNTIME_IMAGE_STORE", str(store_root))
    monkeypatch.setenv("BMS_TOOLS_CONTAINER_RUNTIME", "docker")

    return {
        "tmp": tmp_path,
        "bin": bin_dir,
        "docker_db": docker_db,
        "data": data_dir,
        "container_dir": container_dir,
        "weights_root": weights_root,
        "store_root": store_root,
        "where": tools.locations(REPO_ROOT),
    }


def test_all_14_sequencing_recipes_are_valid_v2_with_existing_sources() -> None:
    """All 14 sequencing recipes load as bms.tool-recipe.v2 with real smoke checks and valid repo paths."""
    recipes = tools.load_recipes(REPO_ROOT)
    seq_ids = {rid for rid, r in recipes.items() if "ont" in r["modules"]}
    assert seq_ids == EXPECTED_SEQ_RECIPES

    for rid in sorted(EXPECTED_SEQ_RECIPES):
        recipe = recipes[rid]
        assert recipe["schema"] == "bms.tool-recipe.v2"
        for hi in recipe.get("host_integrations", []):
            assert (REPO_ROOT / hi).is_file(), f"Missing host integration {hi} in {rid}"
        for img in recipe["images"]:
            assert img.get("smoke"), f"Recipe {rid} image {img['filename']} missing real smoke checks"
            if img["kind"] == "def":
                assert (REPO_ROOT / img["def"]).is_file()
            elif img["kind"] == "docker":
                assert (REPO_ROOT / img["docker"]["file"]).is_file()
                assert "@sha256:" not in img["docker"]["tag"]
                if img["docker"].get("compose_file"):
                    assert (REPO_ROOT / img["docker"]["compose_file"]).is_file()
            elif img["kind"] == "script":
                assert (REPO_ROOT / img["script"]["argv"][1]).is_file()
                assert img["script"].get("uninstall_argv")
                assert img["script"].get("update_argv")
                assert img["script"].get("owned_dirs")

    # Tier 1 Dorado CUDA base matches apptainer/dorado.def
    assert "nvidia/cuda:13.5.0-cudnn-runtime-ubuntu24.04" in recipes["dorado"]["images"][0]["sources"]
    # Tier 2 signal suite consolidated to exactly 2 portable images
    sig_imgs = recipes["ont-signal-tools"]["images"]
    assert len(sig_imgs) == 2
    assert {img["docker"]["file"] for img in sig_imgs} == {
        "docker/ont-signal/bms-ont-raw-signal.Dockerfile",
        "docker/ont-signal/bms-ont-squiggle.Dockerfile",
    }


def test_dorado_install_active_store_preflight_and_clean_uninstall_no_ghost(
    isolated_tools_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dorado build -> active .image-store preflight fix (D1) -> clean remove + --purge-weights (R21)."""
    where = isolated_tools_env["where"]
    store_root = isolated_tools_env["store_root"]
    container_dir = isolated_tools_env["container_dir"]
    weights_root = isolated_tools_env["weights_root"]
    recipe = tools.get_recipe("dorado", REPO_ROOT)

    built = tools.build_tool(recipe, where, REPO_ROOT, skip_weights=True)
    assert built["status"] == "incomplete"  # image built, required weights skipped
    dorado_sif = container_dir / "dorado.sif"
    assert dorado_sif.is_file()
    digest = hashlib.sha256(dorado_sif.read_bytes()).hexdigest()
    store_obj = store_root / "objects" / "sha256" / digest / "runtime.sif"
    assert store_obj.is_file()

    manifest = tools.read_manifest(where, "dorado")
    assert manifest["schema"] == tools.MANIFEST_SCHEMA
    bindings = manifest["artifacts"]["image_store_bindings"]
    assert any(b["selector"] == "BMS_NGS_RUNTIME_SIF" and b["sha256"] == digest for b in bindings)

    # Decision D1 / R20: single-hop symlink into configured .image-store verifies against its own
    # content digest even when the historical lock has a stale expected sha256.
    compat_link = isolated_tools_env["tmp"] / "compat-dorado.sif"
    compat_link.symlink_to(store_obj)
    resolved_path, identity = preflight._verified_runtime_location(compat_link, "0" * 64)
    assert resolved_path == store_obj
    assert identity is not None and identity["sha256"] == digest

    # Active managed lane object via BMS_NGS_RUNTIME_SIF also succeeds against stale lock sha256.
    monkeypatch.setenv("BMS_NGS_RUNTIME_SIF", str(store_obj))
    resolved_active, identity_active = preflight._verified_runtime_location(store_obj, "f" * 64)
    assert resolved_active == store_obj
    assert identity_active is not None and identity_active["sha256"] == digest
    monkeypatch.delenv("BMS_NGS_RUNTIME_SIF", raising=False)

    # Seed a fake weight directory to test preserve-by-default vs --purge-weights.
    weight_dir = weights_root / "dorado" / "2.1.2" / "dna_r10.4.1_e8.2_400bps_hac@v6.0.0"
    weight_dir.mkdir(parents=True, exist_ok=True)
    (weight_dir / "model.bin").write_bytes(b"weights-bytes" * 100)

    # Default remove: unbinds .image-store, GCs object, deletes manifest, NO ghost re-detection, keeps weights.
    removed = tools.remove_tool(recipe, where, REPO_ROOT)
    assert removed["status"] == "not-installed"
    assert not dorado_sif.exists()
    assert not store_obj.exists()
    assert not tools.manifest_path(where, "dorado").exists()
    assert tools.tool_status(recipe, where, REPO_ROOT)["status"] == "not-installed"
    assert "hac-v6.0.0" in removed["weights_kept"]
    assert removed["weights_reclaimable_bytes"] >= 1300
    assert weight_dir.is_dir()

    # Rebuild, replace direct file with compatibility symlink to .image-store, then remove --purge-weights.
    tools.build_tool(recipe, where, REPO_ROOT, skip_weights=True)
    store_obj_2 = store_root / "objects" / "sha256" / digest / "runtime.sif"
    assert store_obj_2.is_file()
    dorado_sif.unlink()
    dorado_sif.symlink_to(store_obj_2)

    purged = tools.remove_tool(recipe, where, REPO_ROOT, purge_weights=True)
    assert purged["status"] == "not-installed"
    assert not dorado_sif.exists() and not dorado_sif.is_symlink()
    assert not store_obj_2.exists()
    assert "hac-v6.0.0" in purged["removed_weights"]
    assert purged["weights_reclaimable_bytes"] == 0
    assert not weight_dir.exists()


def test_atomic_update_stage_smoke_swap_prune_sif_and_docker(
    isolated_tools_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Atomic update leaves live image untouched on smoke failure and prunes old artifacts on pass."""
    where = isolated_tools_env["where"]
    store_root = isolated_tools_env["store_root"]
    container_dir = isolated_tools_env["container_dir"]
    docker_db = isolated_tools_env["docker_db"]

    # 1) SIF update (dorado)
    dorado = tools.get_recipe("dorado", REPO_ROOT)
    monkeypatch.setenv("FAKE_BUILD_VERSION", "v1")
    tools.build_tool(dorado, where, REPO_ROOT, skip_weights=True)
    dorado_sif = container_dir / "dorado.sif"
    v1_bytes = dorado_sif.read_bytes()
    d1 = hashlib.sha256(v1_bytes).hexdigest()
    obj_v1 = store_root / "objects" / "sha256" / d1 / "runtime.sif"
    assert obj_v1.is_file()

    # Failing smoke must NOT touch live dorado.sif or .image-store object
    monkeypatch.setenv("FAKE_BUILD_VERSION", "v2-broken")
    monkeypatch.setenv("FAKE_FAIL_SMOKE", "1")
    failed = tools.update_tool(dorado, where, REPO_ROOT, skip_weights=True)
    assert failed["updated"] is False
    assert failed["reason_code"] == "smoke_test_failed"
    assert dorado_sif.read_bytes() == v1_bytes
    assert obj_v1.is_file()

    # Passing smoke swaps atomically and prunes superseded .image-store object
    monkeypatch.delenv("FAKE_FAIL_SMOKE", raising=False)
    monkeypatch.setenv("FAKE_BUILD_VERSION", "v2-good")
    updated = tools.update_tool(dorado, where, REPO_ROOT, skip_weights=True)
    assert updated["updated"] is True
    v2_bytes = dorado_sif.read_bytes()
    assert v2_bytes != v1_bytes
    d2 = hashlib.sha256(v2_bytes).hexdigest()
    assert (store_root / "objects" / "sha256" / d2 / "runtime.sif").is_file()
    assert not obj_v1.exists()
    assert str(obj_v1) in updated["pruned"]

    # 2) Docker update (ont-signal-tools)
    signal = tools.get_recipe("ont-signal-tools", REPO_ROOT)
    monkeypatch.setenv("FAKE_BUILD_VERSION", "sig-v1")
    built_sig = tools.build_tool(signal, where, REPO_ROOT)
    assert built_sig["status"] == "ready"
    db1 = json.loads(docker_db.read_text(encoding="utf-8"))
    tag_raw = "biomodstack/bms-ont-raw-signal:1.5.0"
    old_raw_id = db1["tags"][tag_raw]

    # Failing smoke preserves live Docker tags and cleans staging tags
    monkeypatch.setenv("FAKE_BUILD_VERSION", "sig-v2-bad")
    monkeypatch.setenv("FAKE_FAIL_SMOKE", "1")
    sig_fail = tools.update_tool(signal, where, REPO_ROOT)
    assert sig_fail["updated"] is False
    db_after_fail = json.loads(docker_db.read_text(encoding="utf-8"))
    assert db_after_fail["tags"][tag_raw] == old_raw_id
    assert not any(".bms-stage-" in t for t in db_after_fail["tags"])

    # Passing smoke swaps tags and prunes superseded image IDs
    monkeypatch.delenv("FAKE_FAIL_SMOKE", raising=False)
    monkeypatch.setenv("FAKE_BUILD_VERSION", "sig-v2-good")
    sig_ok = tools.update_tool(signal, where, REPO_ROOT)
    assert sig_ok["updated"] is True and sig_ok["status"] == "ready"
    db_after_ok = json.loads(docker_db.read_text(encoding="utf-8"))
    assert db_after_ok["tags"][tag_raw] != old_raw_id
    assert old_raw_id not in db_after_ok["ids"]
    assert f"docker:{old_raw_id}" in sig_ok["pruned"]


def test_shared_cache_hardlink_dedup_and_refcounted_uninstall(
    isolated_tools_env: dict[str, Path],
) -> None:
    """Two EPI2ME workflows share one hardlinked shared_cache image and GC accurately on uninstall."""
    container_dir = isolated_tools_env["container_dir"]
    apptainer = str(isolated_tools_env["bin"] / "apptainer")
    lock_16s = REPO_ROOT / "config/ngs/epi2me/wf_16s.lock.json"
    lock_amp = REPO_ROOT / "config/ngs/epi2me/wf_amplicon.lock.json"
    data_16s = epi2me_prov.validate_lock_structure(lock_16s)
    data_amp = epi2me_prov.validate_lock_structure(lock_amp)

    epi2me_prov.provision_images(lock_16s, data_16s, apptainer)
    epi2me_prov.provision_images(lock_amp, data_amp, apptainer)

    shared_cache = container_dir / "ngs" / "shared_cache"
    common_name = data_16s["containers"]["images"][0]["cache_file"]
    unique_16s = data_16s["containers"]["images"][1]["cache_file"]
    assert common_name == data_amp["containers"]["images"][0]["cache_file"]

    shared_common = shared_cache / common_name
    link_16s = epi2me_prov.resolve_lock_path(lock_16s, data_16s["containers"]["cache_dir"]) / common_name
    link_amp = epi2me_prov.resolve_lock_path(lock_amp, data_amp["containers"]["cache_dir"]) / common_name
    assert shared_common.is_file() and not shared_common.is_symlink()
    assert link_16s.is_file() and not link_16s.is_symlink()
    assert link_amp.is_file() and not link_amp.is_symlink()
    # Same inode across shared_cache and both workflows (zero duplicate disk bytes)
    assert shared_common.stat().st_ino == link_16s.stat().st_ino == link_amp.stat().st_ino
    assert shared_common.stat().st_nlink >= 3

    # Real offline smoke succeeds on both provisioned workflows
    assert len(epi2me_prov.smoke_runtime(lock_16s, data_16s, apptainer)["checked"]) >= 2
    assert len(epi2me_prov.smoke_runtime(lock_amp, data_amp, apptainer)["checked"]) >= 2

    # Uninstall wf-16s: unique wf-metagenomics image is GC'd, shared wf-common stays (refcount=1)
    rm_16s = epi2me_prov.uninstall_runtime(lock_16s, data_16s)
    assert not link_16s.exists()
    assert not (shared_cache / unique_16s).exists()
    assert shared_common.is_file()
    assert link_amp.is_file()
    assert str(shared_common) in rm_16s["kept_shared_cache"]

    # Uninstall wf-amplicon: shared wf-common refcount drops to 0 and is GC'd
    rm_amp = epi2me_prov.uninstall_runtime(lock_amp, data_amp)
    assert not link_amp.exists()
    assert not shared_common.exists()
    assert str(shared_common) in rm_amp["removed_shared_cache"]
    assert list(shared_cache.glob("*.img")) == []


def test_ont_minknow_remove_guard_blocks_active_run_and_allows_idle(
    isolated_tools_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ont-minknow removal refuses while a MinKNOW run is active and succeeds when idle."""
    where = isolated_tools_env["where"]
    recipe = tools.get_recipe("ont-minknow", REPO_ROOT)
    built = tools.build_tool(recipe, where, REPO_ROOT)
    assert built["status"] == "ready"

    class _FakeResp:
        def __init__(self, body: dict):
            self.status = 200
            self._raw = json.dumps(body).encode("utf-8")
        def read(self):
            return self._raw
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    monkeypatch.setattr(
        tools.urllib.request,
        "urlopen",
        lambda req, timeout=2: _FakeResp({"status": "sequencing", "active_runs": [{"run_id": "run-42"}]}),
    )
    with pytest.raises(tools.ToolError) as exc_info:
        tools.remove_tool(recipe, where, REPO_ROOT)
    assert exc_info.value.reason_code == "minknow_active_run"
    assert tools.tool_status(recipe, where, REPO_ROOT)["status"] == "ready"

    monkeypatch.setattr(
        tools.urllib.request,
        "urlopen",
        lambda req, timeout=2: _FakeResp({"status": "idle", "active_runs": []}),
    )
    removed = tools.remove_tool(recipe, where, REPO_ROOT)
    assert removed["status"] == "not-installed"
    db = json.loads(isolated_tools_env["docker_db"].read_text(encoding="utf-8"))
    assert db["compose_down"] >= 1


def test_verify_adopt_local_and_env_i_sequencing_only_profile(tmp_path: Path) -> None:
    """env -i sequencing-only install profile selects all 14 sequencing recipes without touching repo."""
    home = tmp_path / "home"
    xdg_config = tmp_path / "xdg-config"
    data_dir = tmp_path / "data"
    profile_dir = xdg_config / "biomodstack"
    for d in (home, profile_dir, data_dir):
        d.mkdir(parents=True, exist_ok=True)
    (profile_dir / "install_profile.json").write_text(json.dumps({
        "features": {
            "ngs_ont": True,
            "bioxp": False,
            "molecular_dynamics": False,
            "protein_compute": False,
            "stats": False,
        },
    }), encoding="utf-8")

    clean_env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(xdg_config),
        "BMS_DATA": str(data_dir),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    done = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "biomodstack_tools.py"), "list", "--selected", "--json"],
        cwd=str(REPO_ROOT),
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
    payload = json.loads(done.stdout)
    listed = {row["tool"] for row in payload["tools"]}
    assert listed == EXPECTED_SEQ_RECIPES


def test_v2_script_lifecycle_and_verify_adopt_local(
    isolated_tools_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Script v2 recipe runs build->smoke->update->uninstall->owned_dirs cleanup; verify --adopt-local adopts local Docker images."""
    tmp_path = isolated_tools_env["tmp"]
    where = isolated_tools_env["where"]
    container_dir = isolated_tools_env["container_dir"]
    marker = container_dir / "ngs" / "demo-script" / "installed.txt"

    # Build a synthetic v2 script recipe under a temporary project root
    proj = tmp_path / "proj"
    (proj / "tools" / "recipes").mkdir(parents=True)
    helper = proj / "helper.py"
    helper.write_text(
        "import os, shutil, sys\n"
        "from pathlib import Path\n"
        "m = Path(os.environ['BMS_CONTAINER_DIR']) / 'ngs' / 'demo-script' / 'installed.txt'\n"
        "cmd = sys.argv[1]\n"
        "if cmd == 'install':\n"
        "    m.parent.mkdir(parents=True, exist_ok=True)\n"
        "    m.write_text('v1')\n"
        "elif cmd == 'update':\n"
        "    m.parent.mkdir(parents=True, exist_ok=True)\n"
        "    m.write_text('v2')\n"
        "elif cmd == 'check':\n"
        "    sys.exit(0 if m.is_file() else 1)\n"
        "elif cmd == 'smoke':\n"
        "    sys.exit(0 if m.is_file() else 1)\n"
        "elif cmd == 'uninstall':\n"
        "    m.unlink(missing_ok=True)\n",
        encoding="utf-8",
    )
    recipe_data = {
        "schema": "bms.tool-recipe.v2",
        "id": "demo-script",
        "name": "Demo script v2",
        "label": "starting-point",
        "modules": ["ont"],
        "upstream": {"homepage": "https://example.org/demo-script"},
        "images": [
            {
                "filename": "demo-script-v1",
                "approx_size_gb": 0,
                "script": {
                    "argv": [sys.executable, "helper.py", "install"],
                    "check_argv": [sys.executable, "helper.py", "check"],
                    "update_argv": [sys.executable, "helper.py", "update"],
                    "uninstall_argv": [sys.executable, "helper.py", "uninstall"],
                    "owned_dirs": ["ngs/demo-script"],
                },
                "smoke": [{"name": "demo-smoke", "argv": [sys.executable, "helper.py", "smoke"]}],
            }
        ],
    }
    (proj / "tools" / "recipes" / "demo-script.json").write_text(json.dumps(recipe_data), encoding="utf-8")
    recipe = tools.get_recipe("demo-script", proj)

    built = tools.build_tool(recipe, where, proj)
    assert built["status"] == "ready"
    assert marker.read_text(encoding="utf-8") == "v1"
    assert tools.read_manifest(where, "demo-script")["artifacts"]["scripts"]["demo-script-v1"]["installed"] is True

    updated = tools.update_tool(recipe, where, proj)
    assert updated["updated"] is True and updated["status"] == "ready"
    assert marker.read_text(encoding="utf-8") == "v2"

    removed = tools.remove_tool(recipe, where, proj)
    assert removed["status"] == "not-installed"
    assert not marker.parent.exists()
    assert not tools.manifest_path(where, "demo-script").exists()

    # verify --adopt-local adopts pre-existing local Docker images into tools-v2 manifest so remove cleans them
    sig = tools.get_recipe("ont-signal-tools", REPO_ROOT)
    docker_bin = str(isolated_tools_env["bin"] / "docker")
    for img in sig["images"]:
        subprocess.run([docker_bin, "build", "--tag", img["docker"]["tag"], "."], check=True)
    assert tools.tool_status(sig, where, REPO_ROOT)["status"] == "present-unverified"
    verified = tools.verify_tool(sig, where, REPO_ROOT, adopt_local=True)
    assert verified["status"] == "ready"
    assert len(tools.read_manifest(where, "ont-signal-tools")["artifacts"]["docker_images"]) == 2
    rm_sig = tools.remove_tool(sig, where, REPO_ROOT)
    assert rm_sig["status"] == "not-installed"
    assert len(rm_sig["removed"]) == 2
