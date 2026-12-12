"""Validation and portability tests for MD preparation and CpHMD tool recipes."""
from __future__ import annotations

import json
from pathlib import Path
import re
import stat
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import biomodstack_tools

CUDA_DEVEL_DIGEST = (
    "nvidia/cuda@sha256:520292dbb4f755fd360766059e62956e9379485d9e073bbd2f6e3c20c270ed66"
)
CUDA_RUNTIME_DIGEST = (
    "nvidia/cuda@sha256:133c78a0575303be34164d0b90137a042172bdf60696af01a3c424ab402d86e2"
)
CUDA_SM_ARCHS = "75;80;86;89;90;100;120"

TARGET_RECIPES = {
    "md-preparation": {
        "filename": "md-preparation-v2.sif",
        "def": "containers/md-preparation/Apptainer.def",
        "build_dir": "containers/md-preparation",
    },
    "gromacs-constantph": {
        "filename": "gromacs-constantph-phbuilder.sif",
        "def": "containers/gromacs-constantph/gromacs-constantph-phbuilder.def",
        "build_dir": "containers/gromacs-constantph",
    },
    "gromacs-fmm-constantph": {
        "filename": "gromacs-fmm-constantph.sif",
        "def": "containers/gromacs-fmm-constantph/gromacs-fmm-constantph.def",
        "build_dir": "containers/gromacs-fmm-constantph",
    },
}

HOST_PATH_PATTERNS = [
    re.compile(r"/home/[A-Za-z0-9_.-]+"),
    re.compile(r"/Users/[A-Za-z0-9_.-]+"),
    re.compile(r"/mnt/[A-Za-z0-9_.-]+"),
    re.compile(r"/root/"),
    re.compile(r"/vast/"),
    re.compile(r"pytest-of-"),
    re.compile(r"[A-Za-z0-9-]+[.][A-Za-z0-9-]+[.]ts[.]net"),
    re.compile(r"100[.](?:6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])[.][0-9]{1,3}[.][0-9]{1,3}"),
]


def _parse_def_sections(def_path: Path) -> list[tuple[int, str, list[str]]]:
    sections: list[tuple[int, str, list[str]]] = []
    stage = 0
    current: str | None = None
    buf: list[str] = []
    for line in def_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("Bootstrap:"):
            if current is not None:
                sections.append((stage, current, buf))
            stage += 1
            current = None
            buf = []
        elif line.startswith("%"):
            if current is not None:
                sections.append((stage, current, buf))
            current = line.strip()
            buf = []
        elif current is not None:
            buf.append(line)
    if current is not None:
        sections.append((stage, current, buf))
    return sections


@pytest.mark.parametrize("recipe_id,expected", sorted(TARGET_RECIPES.items()))
def test_cphmd_and_md_preparation_recipes_validate(recipe_id: str, expected: dict[str, str]) -> None:
    path = ROOT / "tools" / "recipes" / f"{recipe_id}.json"
    assert path.is_file(), path
    raw = json.loads(path.read_text(encoding="utf-8"))
    validated = biomodstack_tools._validate_recipe(raw, path)
    loaded = biomodstack_tools.get_recipe(recipe_id, ROOT)

    assert validated["id"] == recipe_id
    assert loaded["id"] == recipe_id
    assert loaded["schema"] == "bms.tool-recipe.v1"
    assert loaded["label"] == "builds-from-clean"
    assert loaded["modules"] == ["molecular_dynamics"]
    assert loaded["weights"] == []
    assert len(loaded["images"]) == 1

    image = loaded["images"][0]
    assert image["kind"] == "def"
    assert image["filename"] == expected["filename"]
    assert image["def"] == expected["def"]
    assert image["build_dir"] == expected["build_dir"]
    assert (ROOT / image["def"]).is_file()
    assert (ROOT / image["build_dir"]).is_dir()
    assert image.get("smoke")


def test_md_preparation_def_and_recipe_pin_propka_and_pdb2pqr() -> None:
    def_path = ROOT / "containers/md-preparation/Apptainer.def"
    text = def_path.read_text(encoding="utf-8")
    create_idx = text.index("micromamba create -y -p /opt/md-preparation --file /opt/md-preparation-env-v2-explicit.txt")
    pip_idx = text.index("/opt/md-preparation/bin/pip install --no-cache-dir propka==3.5.1 pdb2pqr==3.8.0")
    assert pip_idx > create_idx
    assert "mambaorg/micromamba@sha256:e3797091302382ea841498bc93a7b0a50f7c1448333d5e946d2d1608d0c5f43d" in text
    assert "assert parmed.__version__ == '4.3.1'" in text
    assert "assert propka.__version__ == '3.5.1'" in text
    assert "assert pdb2pqr.__version__ == '3.8.0'" in text
    assert "/opt/md-preparation/bin/propka3 --version" in text
    assert "/opt/md-preparation/bin/pdb2pqr --version" in text

    recipe = biomodstack_tools.get_recipe("md-preparation", ROOT)
    smoke_argvs = [entry["argv"] for entry in recipe["images"][0]["smoke"]]
    assert ["propka3", "--version"] in smoke_argvs
    assert ["pdb2pqr", "--version"] in smoke_argvs
    assert any("propka" in " ".join(argv) and "pdb2pqr" in " ".join(argv) for argv in smoke_argvs)
    assert "propka==3.5.1" in recipe["notes"]
    assert "pdb2pqr==3.8.0" in recipe["notes"]


def test_cphmd_defs_patches_and_pinned_sources() -> None:
    hess_def = ROOT / "containers/gromacs-constantph/gromacs-constantph-phbuilder.def"
    hess_patch = ROOT / "containers/gromacs-constantph/patches/hess-cuda128-atomicadd.patch"
    hess_text = hess_def.read_text(encoding="utf-8")
    assert hess_patch.is_file()
    hess_patch_text = hess_patch.read_text(encoding="utf-8")
    assert "--- src/gromacs/gpu_utils/vectype_ops.cuh" in hess_patch_text
    assert "CUDART_VERSION < 12080" in hess_patch_text

    assert CUDA_DEVEL_DIGEST in hess_text
    assert CUDA_RUNTIME_DIGEST in hess_text
    assert "https://gitlab.com/gromacs-constantph/constantph.git" in hess_text
    assert "28807b1162cacd9dc797520bc509d12edca13d1a" in hess_text
    assert "https://gitlab.com/gromacs-constantph/phbuilder.git" in hess_text
    assert "4bc0fa208a5a6f15c2f263247abb38f3d00db7a9" in hess_text
    assert "patches/hess-cuda128-atomicadd.patch" in hess_text
    assert f'-DGMX_CUDA_TARGET_SM="{CUDA_SM_ARCHS}"' in hess_text
    assert '-DGMX_CUDA_TARGET_COMPUTE="120"' in hess_text
    assert "charmm36-mar2019-cphmd.ff" in hess_text
    assert "amber14sb_mod.ff" in hess_text
    assert "scipy" in hess_text

    fmm_def = ROOT / "containers/gromacs-fmm-constantph/gromacs-fmm-constantph.def"
    fmm_patch = ROOT / "containers/gromacs-fmm-constantph/patches/fmm-gcc13-allocator.patch"
    fmm_text = fmm_def.read_text(encoding="utf-8")
    assert fmm_patch.is_file()
    fmm_patch_text = fmm_patch.read_text(encoding="utf-8")
    assert "--- src/gromacs/fmm/fmsolvr-gpu/input_output.hpp" in fmm_patch_text
    assert "cuda_allocator<int4>" in fmm_patch_text
    assert "cuda_allocator<Real2_>" in fmm_patch_text

    assert CUDA_DEVEL_DIGEST in fmm_text
    assert CUDA_RUNTIME_DIGEST in fmm_text
    assert "https://gitlab.mpcdf.mpg.de/grubmueller/fmm.git" in fmm_text
    assert "constant_ph_stable" in fmm_text
    assert "dcadbf2f0f8353bf3cb690f0664870039a1363be" in fmm_text
    assert "patches/fmm-gcc13-allocator.patch" in fmm_text
    assert "--disable-mpi" in fmm_text
    assert "plumed patch -p -e gromacs-2024.3-fmmcph --shared" in fmm_text
    assert f'-DGMX_CUDA_TARGET_SM="{CUDA_SM_ARCHS}"' in fmm_text
    assert '-DGMX_CUDA_TARGET_COMPUTE="120"' in fmm_text
    assert "-DGMX_WITH_FMM=ON" in fmm_text
    assert "-DGMX_CONSTANTPH=ON" in fmm_text
    for sha, archive in [
        ("5aaf718ac530a1c8df6e0644c22acc84ad4202778106a1d584477057775f2995", "plumed-2.10.0.tar.gz"),
        ("2f7d19729f184ee08639cd7060234060d5f35ac6decb77c33374861e509cb182", "gromacs-2024.3-fmmcph.tar.gz"),
        ("3c7f481aa39fbc86212e40f3504c713f45545a7158477ca00830206b09e6740e", "charmm36m-lambdadyn.ff.tar.gz"),
        ("4c7d67c002148d8e7e61e18a8a49c474ad10a010d56e7580a446926e0c43d386", "amber99sb-star-ildn-lambdadyn.ff.tar.gz"),
    ]:
        assert f"{sha}  {archive}" in fmm_text
    assert "charmm36m-lambdadyn.ff" in fmm_text
    assert "amber99sb-star-ildn-lambdadyn.ff" in fmm_text


@pytest.mark.parametrize("recipe_id,expected", sorted(TARGET_RECIPES.items()))
def test_def_files_entries_exist_relative_to_build_dir_and_parse_cleanly(
    recipe_id: str, expected: dict[str, str]
) -> None:
    def_path = ROOT / expected["def"]
    build_dir = ROOT / expected["build_dir"]
    sections = _parse_def_sections(def_path)

    for stage, header, lines in sections:
        if header == "%files":
            for raw in lines:
                stripped = raw.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                src = stripped.split()[0]
                assert not Path(src).is_absolute(), f"{recipe_id}: host absolute path in %files: {src}"
                assert (build_dir / src).is_file(), f"{recipe_id}: missing %files input {build_dir / src}"
        if header in ("%post", "%test", "%environment"):
            script = "\n".join(line[4:] if line.startswith("    ") else line for line in lines) + "\n"
            proc = subprocess.run(["sh", "-n"], input=script, text=True, capture_output=True, check=False)
            assert proc.returncode == 0, f"{recipe_id} stage={stage} {header}: {proc.stderr}"


def test_cphmd_assets_have_zero_host_specific_paths_and_pass_portability_script() -> None:
    owned_files = [
        ROOT / "containers/md-preparation/Apptainer.def",
        ROOT / "tools/recipes/md-preparation.json",
        ROOT / "containers/gromacs-constantph/gromacs-constantph-phbuilder.def",
        ROOT / "containers/gromacs-constantph/patches/hess-cuda128-atomicadd.patch",
        ROOT / "containers/gromacs-fmm-constantph/gromacs-fmm-constantph.def",
        ROOT / "containers/gromacs-fmm-constantph/patches/fmm-gcc13-allocator.patch",
        ROOT / "tools/recipes/gromacs-constantph.json",
        ROOT / "tools/recipes/gromacs-fmm-constantph.json",
    ]
    for path in owned_files:
        text = path.read_text(encoding="utf-8")
        for pattern in HOST_PATH_PATTERNS:
            match = pattern.search(text)
            assert match is None, f"{path}: forbidden host-specific reference {match.group(0)!r}"

    proc = subprocess.run(
        ["bash", str(ROOT / "scripts/check_portability_paths.sh")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_cphmd_recipes_plan_cleanly_in_isolated_env(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "apptainer"
    stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)

    home_dir = tmp_path / "home"
    home_dir.mkdir()
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(home_dir),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "BMS_DATA": str(tmp_path / "data"),
    }

    for recipe_id, expected in TARGET_RECIPES.items():
        proc = subprocess.run(
            ["bash", str(ROOT / "start_ui.sh"), "tools", "plan", recipe_id, "--json"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert proc.returncode == 0, f"{recipe_id}: {proc.stdout} {proc.stderr}"
        plan = json.loads(proc.stdout)
        assert plan["status"] == "planned"
        assert plan.get("blockers", []) == []
        assert [step["step"] for step in plan["steps"]] == [f"build:{expected['filename']}"]
