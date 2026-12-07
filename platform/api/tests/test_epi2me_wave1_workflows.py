"""Tests for lock-driven EPI2ME Labs Wave 1 workflows (wf_bacterial_genomes, wf_amplicon, wf_aav_qc)."""

from __future__ import annotations

import json
import os
import stat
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
from adapt_epi2me_workflow import AdapterFailure, adapt_epi2me_outputs
from services.global_experiments.adapters import _NGS_MODEL_IDS
from model_registry import get_registry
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
from services.sequence_qc_manifest import SCHEMA_BY_KIND

EXPECTED_PINS = {
    "wf_bacterial_genomes": {
        "slug": "wf-bacterial-genomes",
        "tag": "v2.0.2",
        "commit": "db10ac064bf4600a31821c0cab596d768874e23a",
        "required_count": 3,
        "optional_count": 6,
        "recipe_id": "epi2me-bacterial-genomes",
        "mode": "bacterial_genomes",
        "aliases": ("bacterial_genomes", "wf-bacterial-genomes"),
    },
    "wf_amplicon": {
        "slug": "wf-amplicon",
        "tag": "v1.2.2",
        "commit": "bee2c9998e8a02cd276d54eb647a183809f065bc",
        "required_count": 3,
        "optional_count": 0,
        "recipe_id": "epi2me-amplicon",
        "mode": "amplicon",
        "aliases": ("amplicon", "wf-amplicon"),
    },
    "wf_aav_qc": {
        "slug": "wf-aav-qc",
        "tag": "v1.3.2",
        "commit": "86cf1cd059439903b95f86a36a465000ab53e1b7",
        "required_count": 3,
        "optional_count": 0,
        "recipe_id": "epi2me-aav-qc",
        "mode": "aav_qc",
        "aliases": ("aav_qc", "wf-aav-qc"),
    },
}


def _init_stub_git_repo(repo_dir: Path, target_commit: str | None = None) -> str:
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
    head = subprocess.check_output(["git", "-C", str(repo_dir), "rev-parse", "HEAD"], text=True).strip()
    return head


def _make_stub_nextflow(path: Path, version: str = "25.10.0", build: str = "10289") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"#!/usr/bin/env bash\necho 'nextflow version {version} build {build}'\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


class TestEpi2meLocksAndRecipes:
    @pytest.mark.parametrize("wf_id", sorted(EXPECTED_PINS))
    def test_lock_structure_and_upstream_pins(self, wf_id: str) -> None:
        meta = EXPECTED_PINS[wf_id]
        lock_path = EPI2ME_LOCK_PATHS[wf_id]
        assert lock_path.is_file()
        lock = epi2me_validator.validate_lock_structure(lock_path)
        assert lock["workflow_id"] == wf_id
        assert lock["slug"] == meta["slug"]
        assert lock["upstream"]["tag"] == meta["tag"]
        assert lock["upstream"]["commit"] == meta["commit"]
        assert lock["source"]["commit"] == meta["commit"]
        assert lock["runtime_policy"] == {"network": "forbidden", "nxf_offline": True}
        # Host-agnostic paths only
        assert lock["containers"]["cache_dir"].startswith("${BMS_CONTAINER_DIR}/ngs/epi2me/")
        assert lock["source"]["path"].startswith("${BMS_CONTAINER_DIR}/ngs/epi2me/")
        assert lock["nextflow"]["executable"].startswith("${BMS_RUNTIME_HOME}/")
        images = lock["containers"]["images"]
        required = [i for i in images if not i.get("optional", False)]
        optional = [i for i in images if i.get("optional", False)]
        assert len(required) == meta["required_count"]
        assert len(optional) == meta["optional_count"]

    @pytest.mark.parametrize("wf_id", sorted(EXPECTED_PINS))
    def test_tool_recipes_validate_cleanly(self, wf_id: str) -> None:
        recipe_id = EXPECTED_PINS[wf_id]["recipe_id"]
        recipes = biomodstack_tools.load_recipes(REPO_ROOT)
        assert recipe_id in recipes
        recipe = recipes[recipe_id]
        assert recipe["schema"] == "bms.tool-recipe.v1"
        assert recipe["modules"] == ["ont"]
        script_cfg = recipe["images"][0]["script"]
        assert "scripts/provision_epi2me_runtime.py" in script_cfg["argv"]
        assert "scripts/validate_epi2me_runtime.py" in script_cfg["check_argv"]
        assert "--check-installed" in script_cfg["check_argv"]

    def test_validate_runtime_and_optional_containers(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        container_dir = tmp_path / "containers"
        runtime_home = tmp_path / "runtime"
        nxf_home = tmp_path / "nxf_home"
        monkeypatch.setenv("BMS_CONTAINER_DIR", str(container_dir))
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
        monkeypatch.setenv("BMS_EPI2ME_NXF_HOME", str(nxf_home))

        lock_src = json.loads(EPI2ME_LOCK_PATHS["wf_bacterial_genomes"].read_text(encoding="utf-8"))
        source_dir = container_dir / "ngs/epi2me/wf-bacterial-genomes/v2.0.2/source"
        commit = _init_stub_git_repo(source_dir)
        lock_src["upstream"]["commit"] = commit
        lock_src["source"]["commit"] = commit
        nf_exe = _make_stub_nextflow(runtime_home / "nextflow")
        monkeypatch.setenv("BMS_NEXTFLOW_EXECUTABLE", str(nf_exe))

        lock_path = tmp_path / "wf_bacterial_genomes.lock.json"
        lock_path.write_text(json.dumps(lock_src, indent=2), encoding="utf-8")

        cache_dir = container_dir / "ngs/epi2me/wf-bacterial-genomes/v2.0.2/images"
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
        assert prov["workflow_id"] == "wf_bacterial_genomes"
        assert prov["nxf_offline"] is True
        present = [i for i in prov["images"] if i["present"]]
        absent_opt = [i for i in prov["images"] if not i["present"]]
        assert len(present) == 3
        assert len(absent_opt) == 6

        with pytest.raises(epi2me_validator.ValidationFailure) as exc_info:
            epi2me_validator.validate_runtime(lock_path, include_optional=True)
        assert exc_info.value.reason_code == "IMAGE_MISSING"

        cfg = epi2me_validator.build_container_config(lock_path, max_cpus=4, max_memory="8 GB")
        assert "withLabel: 'wf_bacterial_genomes'" in cfg
        assert "cpus: 4" in cfg
        assert "memory: '8 GB'" in cfg


class TestEpi2meAdapter:
    def test_adapter_normalizes_outputs_and_preserves_raw_signal_links(self, tmp_path: Path) -> None:
        result_root = tmp_path / "epi2me_out"
        output_dir = tmp_path / "adapter_out"
        result_root.mkdir(parents=True)

        (result_root / "wf-amplicon-report.html").write_text("<html><body>Report</body></html>", encoding="utf-8")
        (result_root / "sample.aligned.bam").write_bytes(b"BAMDATA")
        (result_root / "sample.aligned.bam.bai").write_bytes(b"BAIDATA")
        (result_root / "sample.variants.vcf").write_text("##fileformat=VCFv4.2\n#CHROM\tPOS\n", encoding="utf-8")
        (result_root / "sample.consensus.fasta").write_text(">c1\nACGTACGT\n", encoding="utf-8")
        (result_root / "metrics.json").write_text(json.dumps({"reads": 1200, "mean_q": 18.4}), encoding="utf-8")
        (result_root / "summary.tsv").write_text("sample\treads\ns1\t1200\n", encoding="utf-8")
        prov_path = tmp_path / "runtime_provenance.json"
        prov_path.write_text(json.dumps({"schema": epi2me_validator.PROVENANCE_SCHEMA, "validation_status": "valid"}), encoding="utf-8")

        summary = adapt_epi2me_outputs(
            workflow_id="wf_amplicon",
            result_root=result_root,
            output_dir=output_dir,
            runtime_provenance_path=prov_path,
            sample="amp_01",
            job_id="job_123",
            input_mode="pod5",
            pod5_dir="/data/bms/runs/run1/pod5",
            blow5_path="/data/bms/runs/run1/signals.blow5",
            reference_fasta="/data/bms/refs/amplicon.fasta",
        )

        assert summary["schema"] == "biomodstack.epi2me_workflow_adapter.v1"
        assert summary["primary_report"]["name"] == "wf-amplicon-report.html"
        assert len(summary["alignments"]) == 1
        assert len(summary["alignment_indexes"]) == 1
        assert len(summary["variants"]) == 1
        assert len(summary["assemblies"]) == 1
        assert summary["metrics"]["metrics.json"]["reads"] == 1200
        assert summary["metrics"]["summary.tsv"][0]["sample"] == "s1"
        assert summary["raw_signal"]["pod5_dir"] == "/data/bms/runs/run1/pod5"
        assert summary["raw_signal"]["blow5_path"] == "/data/bms/runs/run1/signals.blow5"
        assert summary["raw_signal"]["squiggle_ready"] is True

        manifest = json.loads((output_dir / "sequence_qc_manifest.json").read_text(encoding="utf-8"))
        assert manifest["schema"] == "sequence_qc.manifest.v1"
        assert manifest["workflow_id"] == "wf_amplicon"
        assert manifest["raw_signal"]["blow5_path"] == "/data/bms/runs/run1/signals.blow5"
        kinds = {a["kind"]: a for a in manifest["artifacts"]}
        assert {"epi2me_adapter_summary", "igv_track_config", "epi2me_report", "alignment_bam", "alignment_bai", "variant_vcf", "assembly_fasta", "epi2me_runtime_provenance"} <= set(kinds)
        for art in manifest["artifacts"]:
            assert art["kind"] in SCHEMA_BY_KIND
            assert not Path(art["path"]).is_absolute()
            assert (output_dir / art["path"]).is_file()

        igv = json.loads((output_dir / "igv_track_config.json").read_text(encoding="utf-8"))
        assert igv["schema"] == "sequence_qc.igv_track_config.v1"
        assert igv["reference"] == "sample.consensus.fasta"
        assert len(igv["tracks"]) == 2
        bam_track = next(t for t in igv["tracks"] if t["type"] == "alignment")
        assert bam_track["indexURL"] == "sample.aligned.bam.bai"

    def test_adapter_rejects_symlink_inside_result_root(self, tmp_path: Path) -> None:
        result_root = tmp_path / "epi2me_out"
        result_root.mkdir()
        outside = tmp_path / "secret.txt"
        outside.write_text("nope", encoding="utf-8")
        (result_root / "escape.html").symlink_to(outside)
        with pytest.raises(AdapterFailure) as exc_info:
            adapt_epi2me_outputs(
                workflow_id="wf_aav_qc",
                result_root=result_root,
                output_dir=tmp_path / "out",
            )
        assert exc_info.value.reason_code == "ARTIFACT_SYMLINK_FORBIDDEN"


class TestEpi2meContractAndNextflowCompilation:
    def test_canonical_registration_aliases_and_registry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ont_submission, "confine_submitted_path", lambda value, _label, **_kwargs: str(value))
        assert EPI2ME_LABS_WORKFLOW_IDS == frozenset(EXPECTED_PINS)
        registry = get_registry()
        for wf_id, meta in EXPECTED_PINS.items():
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

    def test_parameter_validation_rules(self) -> None:
        with pytest.raises(ValueError, match="epi2me_min_len"):
            normalize_ont_launch_params("wf_amplicon", {"epi2me_min_len": 5000, "epi2me_max_len": 1000})
        with pytest.raises(ValueError, match="epi2me_itr1_start"):
            normalize_ont_launch_params("wf_aav_qc", {"epi2me_itr1_start": 200, "epi2me_itr1_end": 100})
        with pytest.raises(ValueError, match="epi2me_itr2_start"):
            normalize_ont_launch_params("wf_aav_qc", {"epi2me_itr2_start": 2500, "epi2me_itr2_end": 2100})
        with pytest.raises(ValueError, match="epi2me_flye_genome_size"):
            normalize_ont_launch_params("wf_bacterial_genomes", {"epi2me_flye_genome_size": "bad_size"})
        ok = normalize_ont_launch_params("wf_bacterial_genomes", {"epi2me_flye_genome_size": "4.6m", "epi2me_run_amr": True})
        assert ok["epi2me_flye_genome_size"] == "4.6m"
        assert ok["epi2me_run_amr"] is True

    @pytest.mark.parametrize("wf_id", sorted(EXPECTED_PINS))
    def test_nextflow_launch_command_compilation(self, wf_id: str, tmp_path: Path) -> None:
        mode = EXPECTED_PINS[wf_id]["mode"]
        out_dir = tmp_path / f"out_{wf_id}"
        cmd = build_nextflow_command(
            model_id="nanopore",
            mode=mode,
            params={"fastq_path": str(tmp_path / "reads.fastq")},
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
