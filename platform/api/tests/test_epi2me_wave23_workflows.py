"""Tests for lock-driven EPI2ME Labs Wave 2 & Wave 3 workflows."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parent.parent
for p in (str(REPO_ROOT), str(API_ROOT), str(REPO_ROOT / "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

import biomodstack_tools
import services.ont_submission as ont_submission
import validate_epi2me_runtime as epi2me_validator
from model_registry import get_registry
from services.global_experiments.adapters import _NGS_MODEL_IDS
from services.nextflow import (
    WORKFLOW_ENTRYPOINTS,
    _map_nextflow_process_to_stage,
    build_nextflow_command,
)
from services.ont_ngs_contract import (
    CANONICAL_ONT_WORKFLOWS,
    EPI2ME_LABS_WORKFLOW_IDS,
    EPI2ME_LOCK_PATHS,
    normalize_ont_launch_params,
    resolve_ont_workflow_alias,
)
from services.ont_submission import (
    ONT_WORKFLOW_MODEL_MODES,
    OntNgsSubmitRequest,
    job_create_for_ont_submit,
)

EXPECTED_WAVE23_PINS = {
    "wf_metagenomics": {
        "slug": "wf-metagenomics",
        "tag": "v2.14.2",
        "commit": "b0607906fa105301599f8c1f0520dd5db5ed3dc4",
        "required_count": 2,
        "optional_count": 1,
        "recipe_id": "epi2me-metagenomics",
        "mode": "metagenomics",
        "aliases": ("metagenomics", "wf-metagenomics"),
    },
    "wf_16s": {
        "slug": "wf-16s",
        "tag": "v1.6.1",
        "commit": "922a2d00e66345fb5ba47a3ed50772e9c5adfc6e",
        "required_count": 2,
        "optional_count": 0,
        "recipe_id": "epi2me-16s",
        "mode": "16s",
        "aliases": ("16s", "wf-16s"),
    },
    "wf_transcriptomes": {
        "slug": "wf-transcriptomes",
        "tag": "v2.0.3",
        "commit": "a6ec72c0592da4e0c2df4814c2c77d073fd38747",
        "required_count": 2,
        "optional_count": 2,
        "recipe_id": "epi2me-transcriptomes",
        "mode": "transcriptomes",
        "aliases": ("transcriptomes", "wf-transcriptomes"),
    },
    "wf_single_cell": {
        "slug": "wf-single-cell",
        "tag": "v3.3.4",
        "commit": "cb39932e3dfca08ad6dae1e6d08579c957874fcf",
        "required_count": 2,
        "optional_count": 1,
        "recipe_id": "epi2me-single-cell",
        "mode": "single_cell",
        "aliases": ("single_cell", "wf-single-cell"),
    },
    "wf_human_variation": {
        "slug": "wf-human-variation",
        "tag": "v2.8.1",
        "commit": "a6516199b0fdda026c071848e6cc11e7cd5e22a9",
        "required_count": 4,
        "optional_count": 6,
        "recipe_id": "epi2me-human-variation",
        "mode": "human_variation",
        "aliases": ("human_variation", "wf-human-variation"),
    },
    "wf_somatic_variation": {
        "slug": "wf-somatic-variation",
        "tag": "v1.5.1",
        "commit": "92311c2896e6e7b343b97579e6a614d520704f09",
        "required_count": 4,
        "optional_count": 3,
        "recipe_id": "epi2me-somatic-variation",
        "mode": "somatic_variation",
        "aliases": ("somatic_variation", "wf-somatic-variation"),
    },
}


def _init_stub_git_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ | {
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True, env=env)
    (repo_dir / "main.nf").write_text("// stub\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "main.nf"], check=True, env=env)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "-m", "init"], check=True, env=env)
    return subprocess.check_output(["git", "-C", str(repo_dir), "rev-parse", "HEAD"], text=True).strip()


def _make_stub_nextflow(path: Path, version: str = "25.10.0", build: str = "10289") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"#!/usr/bin/env bash\necho 'nextflow version {version} build {build}'\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


class TestEpi2meWave23LocksAndRecipes:
    @pytest.mark.parametrize("wf_id", sorted(EXPECTED_WAVE23_PINS))
    def test_lock_structure_and_upstream_pins(self, wf_id: str) -> None:
        meta = EXPECTED_WAVE23_PINS[wf_id]
        lock_path = EPI2ME_LOCK_PATHS[wf_id]
        assert lock_path.is_file()
        lock = epi2me_validator.validate_lock_structure(lock_path)
        assert lock["workflow_id"] == wf_id
        assert lock["slug"] == meta["slug"]
        assert lock["upstream"]["tag"] == meta["tag"]
        assert lock["upstream"]["commit"] == meta["commit"]
        assert lock["source"]["commit"] == meta["commit"]
        assert lock["runtime_policy"] == {"network": "forbidden", "nxf_offline": True}
        assert lock["containers"]["cache_dir"].startswith("${BMS_CONTAINER_DIR}/ngs/epi2me/")
        assert lock["source"]["path"].startswith("${BMS_CONTAINER_DIR}/ngs/epi2me/")
        assert lock["nextflow"]["executable"].startswith("${BMS_RUNTIME_HOME}/")
        assert "defaults" in lock and isinstance(lock["defaults"], dict)
        images = lock["containers"]["images"]
        required = [i for i in images if not i.get("optional", False)]
        optional = [i for i in images if i.get("optional", False)]
        assert len(required) == meta["required_count"]
        assert len(optional) == meta["optional_count"]

    @pytest.mark.parametrize("wf_id", sorted(EXPECTED_WAVE23_PINS))
    def test_tool_recipes_validate_cleanly(self, wf_id: str) -> None:
        recipe_id = EXPECTED_WAVE23_PINS[wf_id]["recipe_id"]
        recipes = biomodstack_tools.load_recipes(REPO_ROOT)
        assert recipe_id in recipes
        recipe = recipes[recipe_id]
        assert recipe["schema"] == "bms.tool-recipe.v1"
        assert recipe["modules"] == ["ont"]
        assert "weights" not in recipe  # never pre-download multi-GB DBs
        script_cfg = recipe["images"][0]["script"]
        assert "scripts/provision_epi2me_runtime.py" in script_cfg["argv"]
        assert f"config/ngs/epi2me/{wf_id}.lock.json" in script_cfg["argv"]
        assert "scripts/validate_epi2me_runtime.py" in script_cfg["check_argv"]
        assert "--check-installed" in script_cfg["check_argv"]

    def test_human_variation_optional_containers_runtime_validation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        container_dir = tmp_path / "containers"
        runtime_home = tmp_path / "runtime"
        nxf_home = tmp_path / "nxf_home"
        monkeypatch.setenv("BMS_CONTAINER_DIR", str(container_dir))
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
        monkeypatch.setenv("BMS_EPI2ME_NXF_HOME", str(nxf_home))

        lock_src = json.loads(EPI2ME_LOCK_PATHS["wf_human_variation"].read_text(encoding="utf-8"))
        source_dir = container_dir / "ngs/epi2me/wf-human-variation/v2.8.1/source"
        commit = _init_stub_git_repo(source_dir)
        lock_src["upstream"]["commit"] = commit
        lock_src["source"]["commit"] = commit
        nf_exe = _make_stub_nextflow(runtime_home / "nextflow")
        monkeypatch.setenv("BMS_NEXTFLOW_EXECUTABLE", str(nf_exe))

        lock_path = tmp_path / "wf_human_variation.lock.json"
        lock_path.write_text(json.dumps(lock_src, indent=2), encoding="utf-8")

        cache_dir = container_dir / "ngs/epi2me/wf-human-variation/v2.8.1/images"
        cache_dir.mkdir(parents=True, exist_ok=True)
        for img in lock_src["containers"]["images"]:
            if not img.get("optional", False):
                (cache_dir / img["cache_file"]).write_bytes(b"SIF-STUB" + img["label"].encode())

        jar_path = nxf_home / "framework" / "25.10.0" / "nextflow-25.10.0-one.jar"
        jar_path.parent.mkdir(parents=True, exist_ok=True)
        jar_path.write_bytes(b"jar")

        assert epi2me_validator.check_installed(lock_path) is True
        assert epi2me_validator.check_installed(lock_path, include_optional=True) is False
        prov = epi2me_validator.validate_runtime(lock_path)
        assert prov["validation_status"] == "valid"
        assert len([i for i in prov["images"] if i["present"]]) == 4
        assert len([i for i in prov["images"] if not i["present"]]) == 6


class TestEpi2meWave23ContractAndSubmission:
    def test_canonical_registration_aliases_and_registry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ont_submission, "confine_submitted_path", lambda value, _label, **_kwargs: str(value))
        assert frozenset(EXPECTED_WAVE23_PINS) <= EPI2ME_LABS_WORKFLOW_IDS
        assert len(EPI2ME_LABS_WORKFLOW_IDS) == 9
        registry = get_registry()
        for wf_id, meta in EXPECTED_WAVE23_PINS.items():
            assert wf_id in CANONICAL_ONT_WORKFLOWS
            assert wf_id in _NGS_MODEL_IDS
            assert ONT_WORKFLOW_MODEL_MODES[wf_id] == meta["mode"]
            assert WORKFLOW_ENTRYPOINTS[wf_id] == "workflows/ngs/epi2me_workflow.nf"
            for alias in meta["aliases"]:
                assert resolve_ont_workflow_alias(alias) == wf_id
            job = job_create_for_ont_submit(
                meta["aliases"][0],
                OntNgsSubmitRequest(params={"fastq_path": "/tmp/reads.fastq"}),
            )
            assert job.mode == meta["mode"]
            assert job.params["ont_workflow_id"] == wf_id
            assert job.params["epi2me_workflow_id"] == wf_id
            assert registry.validate_job_params("nanopore", meta["mode"], job.params) == []

    def test_wave23_parameter_validation_rules(self) -> None:
        # Metagenomics & 16S
        with pytest.raises(ValueError, match="epi2me_classifier"):
            normalize_ont_launch_params("wf_metagenomics", {"epi2me_classifier": "blast"})
        with pytest.raises(ValueError, match="epi2me_classifier"):
            normalize_ont_launch_params("wf_16s", {"epi2me_classifier": "invalid"})
        meta_ok = normalize_ont_launch_params(
            "wf_metagenomics",
            {"epi2me_classifier": "minimap2", "epi2me_database_set": "ncbi_16s_18s", "epi2me_run_amr": True},
        )
        assert meta_ok["epi2me_classifier"] == "minimap2"
        assert meta_ok["epi2me_run_amr"] is True

        # Transcriptomes
        rna_ok = normalize_ont_launch_params("wf_transcriptomes", {"epi2me_direct_rna": True})
        assert rna_ok["epi2me_direct_rna"] is True
        assert rna_ok["ont_molecule_type"] == "rna"

        # Single cell
        with pytest.raises(ValueError, match="epi2me_kit_name"):
            normalize_ont_launch_params("wf_single_cell", {"epi2me_kit_name": "smartseq2"})
        with pytest.raises(ValueError, match="epi2me_expected_cells"):
            normalize_ont_launch_params("wf_single_cell", {"epi2me_expected_cells": 0})
        sc_ok = normalize_ont_launch_params(
            "wf_single_cell",
            {"epi2me_kit_name": "5prime", "epi2me_kit_version": "v2", "epi2me_expected_cells": 2500},
        )
        assert sc_ok["epi2me_kit_name"] == "5prime"
        assert sc_ok["epi2me_expected_cells"] == 2500

        # Human variation
        with pytest.raises(ValueError, match="wf_human_variation requires at least one analysis"):
            normalize_ont_launch_params(
                "wf_human_variation",
                {"epi2me_snp": False, "epi2me_sv": False, "epi2me_cnv": False, "epi2me_str": False, "epi2me_mod": False},
            )
        hv_ok = normalize_ont_launch_params("wf_human_variation", {"epi2me_cnv": True, "epi2me_str": True})
        assert hv_ok["epi2me_cnv"] is True
        assert hv_ok["epi2me_str"] is True

        # Somatic variation
        with pytest.raises(ValueError, match="epi2me_bam_normal"):
            normalize_ont_launch_params(
                "wf_somatic_variation",
                {"epi2me_tumor_only": True, "epi2me_bam_normal": "/data/normal.bam"},
            )
        som_ok = normalize_ont_launch_params("wf_somatic_variation", {"epi2me_tumor_only": True, "epi2me_mod": True})
        assert som_ok["epi2me_tumor_only"] is True
        assert som_ok["epi2me_mod"] is True

    def test_path_confinement_for_wave23_external_paths(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: list[tuple[str, bool]] = []

        def _fake_confine(value: str, label: str, *, directory: bool = False, **_kwargs) -> str:
            seen.append((label, directory))
            if str(value).startswith("/etc/"):
                raise ValueError(f"{label} escapes allowed data root")
            return str(value)

        monkeypatch.setattr(ont_submission, "confine_submitted_path", _fake_confine)

        job_create_for_ont_submit(
            "wf_metagenomics",
            OntNgsSubmitRequest(params={"fastq_path": "/data/reads.fastq", "epi2me_database_dir": "/data/kraken_db"}),
        )
        assert ("epi2me_database_dir", True) in seen

        job_create_for_ont_submit(
            "wf_transcriptomes",
            OntNgsSubmitRequest(params={"fastq_path": "/data/reads.fastq", "epi2me_ref_annotation": "/data/genes.gtf"}),
        )
        assert ("epi2me_ref_annotation", False) in seen

        job_create_for_ont_submit(
            "wf_somatic_variation",
            OntNgsSubmitRequest(params={"bam_path": "/data/tumor.bam", "epi2me_bam_normal": "/data/normal.bam"}),
        )
        assert ("epi2me_bam_normal", False) in seen

        with pytest.raises(ValueError, match="epi2me_database_dir"):
            job_create_for_ont_submit(
                "wf_metagenomics",
                OntNgsSubmitRequest(params={"fastq_path": "/data/reads.fastq", "epi2me_database_dir": "/etc/passwd"}),
            )
        with pytest.raises(ValueError, match="epi2me_ref_annotation"):
            job_create_for_ont_submit(
                "wf_transcriptomes",
                OntNgsSubmitRequest(params={"fastq_path": "/data/reads.fastq", "epi2me_ref_annotation": "/etc/shadow"}),
            )
        with pytest.raises(ValueError, match="epi2me_bam_normal"):
            job_create_for_ont_submit(
                "wf_somatic_variation",
                OntNgsSubmitRequest(params={"bam_path": "/data/tumor.bam", "epi2me_bam_normal": "/etc/hosts"}),
            )

    @pytest.mark.parametrize("wf_id", sorted(EXPECTED_WAVE23_PINS))
    def test_nextflow_launch_command_compilation(self, wf_id: str, tmp_path: Path) -> None:
        mode = EXPECTED_WAVE23_PINS[wf_id]["mode"]
        out_dir = tmp_path / f"out_{wf_id}"
        extra: dict[str, object] = {"fastq_path": str(tmp_path / "reads.fastq")}
        if wf_id in {"wf_metagenomics", "wf_16s"}:
            extra["epi2me_classifier"] = "minimap2"
            extra["epi2me_database_dir"] = str(tmp_path / "db")
        elif wf_id == "wf_transcriptomes":
            extra["epi2me_ref_annotation"] = str(tmp_path / "genes.gtf")
            extra["epi2me_direct_rna"] = True
        elif wf_id == "wf_single_cell":
            extra["epi2me_kit_name"] = "3prime"
            extra["epi2me_expected_cells"] = 1000
        elif wf_id == "wf_human_variation":
            extra["epi2me_snp"] = True
            extra["epi2me_cnv"] = True
        elif wf_id == "wf_somatic_variation":
            extra["epi2me_tumor_only"] = True

        cmd = build_nextflow_command(
            model_id="nanopore",
            mode=mode,
            params=extra,
            output_dir=str(out_dir),
            job_id=f"test_{wf_id}",
        )
        joined = " ".join(cmd)
        assert "workflows/ngs/epi2me_workflow.nf" in joined
        assert f"--epi2me_workflow_id {wf_id}" in joined
        assert f"config/ngs/epi2me/{wf_id}.lock.json" in joined
        assert "--epi2me_nxf_home" in joined
        assert "wf_clone_validation,workstation_ryzen7960x" in joined
        assert _map_nextflow_process_to_stage("EPI2ME_WORKFLOW:RunEpi2meWorkflow") == "epi2me_workflow"
