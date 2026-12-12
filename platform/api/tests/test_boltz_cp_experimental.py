from __future__ import annotations

import sys
import json
from pathlib import Path

import yaml


API_ROOT = Path(__file__).resolve().parents[1]

if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from model_registry import ModelRegistry
import routers.jobs as jobs
from services import job_requests
from services.nextflow import build_nextflow_command
from services.frustratometer.settings import default_settings
from template_registry import TemplateRegistry


def _flag_value(cmd: list[str], flag: str) -> str:
    return cmd[cmd.index(flag) + 1]


def test_model_registry_loads_boltz_cp_experimental() -> None:
    registry = ModelRegistry()

    model = registry.get_model("boltz_cp_experimental")

    assert model is not None
    assert model.name == "NVIDIA Fold-CP"
    assert model.experimental is False
    assert any(mode.id == "design" for mode in model.modes)
    input_path = next(param for param in model.params if param.name == "input_path")
    assert "exactly one top-level YAML" in input_path.description
    assert "Multiple or nested configs are unsupported" in input_path.description
    assert any(param.name == "gpu_ids" for param in model.params)
    assert any(param.name == "size_cp" for param in model.params)


def test_template_registry_does_not_advertise_standalone_boltz_cp_workflow() -> None:
    registry = TemplateRegistry(API_ROOT / "config" / "templates")

    template = registry.get_template("boltz_cp_experimental")

    assert template is None


def test_structure_template_owns_fold_cp_predictor_and_oem_controls() -> None:
    registry = TemplateRegistry(API_ROOT / "config" / "templates")

    template = registry.get_template("structure_prediction")

    assert template is not None
    params = {param.name: param for param in template.user_params}
    assert "fold_cp" in params["pred_method"].enum
    for name in ("bcp_size_cp", "bcp_output_format", "bcp_write_full_pae", "bcp_seed"):
        condition = params[name].condition
        assert condition is not None
        assert condition["values"] == ["fold_cp"]


def test_fold_cp_runtime_uses_frustratometer_parent_fanout() -> None:
    workflow = (API_ROOT.parents[1] / "workflows" / "boltz_cp_experimental.nf").read_text(encoding="utf-8")

    assert "FrustratometerParentFanout" in workflow
    assert "Channel.value('boltz_cp_experimental')" in workflow
    assert "params.get('run_frustratometer', false) == true" in workflow


def test_build_nextflow_command_threads_fold_cp_frustratometer_authority(tmp_path: Path) -> None:
    settings = default_settings()
    cmd = build_nextflow_command(
        "boltz_cp_experimental",
        "design",
        {
            "sequence": "MKTIIALSYIFCLVFADYKDDDDA",
            "sequence_name": "fold_cp_frustratometer",
            "pinned_gpus": [0],
            "gpu_id": 0,
            "run_frustratometer": True,
            "frustratometer_settings": settings,
        },
        str(tmp_path / "out"),
        job_id="job-fold-cp-frustratometer",
    )

    assert _flag_value(cmd, "--job_id") == "job-fold-cp-frustratometer"
    assert _flag_value(cmd, "--run_frustratometer") == "true"
    transported = json.loads(_flag_value(cmd, "--frustratometer_settings"))
    assert transported == settings


def test_build_nextflow_command_maps_boltz_cp_experimental_params(tmp_path: Path) -> None:
    input_path = tmp_path / 'complex_input.yaml'
    input_path.write_text('version: 1\nsequences: []\n')
    cmd = build_nextflow_command(
        "boltz_cp_experimental",
        "design",
        {
            "input_path": str(input_path),
            "gpu_ids": "0,1,2,3",
            "size_cp": 4,
            "input_format": "config_files",
            "output_format": "mmcif",
            "write_full_pae": True,
            "recycling_steps": 5,
            "sampling_steps": 150,
            "diffusion_samples": 2,
            "seed": 17,
        },
        str(tmp_path / 'out'),
        job_id="job-bcp-1",
    )

    joined = " ".join(cmd)

    assert Path(cmd[0]).name == "nextflow"
    assert cmd[1:4] == ["run", "workflows/boltz_cp_experimental.nf", "-profile"]
    assert "boltz_cp_experimental,workstation_ryzen7960x" in cmd
    assert _flag_value(cmd, '--bcp_input_path') == str(input_path)
    assert "--bcp_gpu_ids 0,1,2,3" in joined
    assert "--bcp_size_cp 4" in joined
    assert "--bcp_input_format config_files" in joined
    assert "--bcp_output_format mmcif" in joined
    assert "--bcp_write_full_pae true" in joined
    assert "--bcp_recycling_steps 5" in joined
    assert "--bcp_sampling_steps 150" in joined
    assert "--bcp_diffusion_samples 2" in joined
    assert "--bcp_seed 17" in joined
    assert "--rfd_mode boltz_cp_experimental" in joined
    assert '--input_path' not in cmd
    assert "--gpu_ids 0,1,2,3" not in joined


def test_boltz_cp_structure_launcher_aliases_pass_registry_validation_without_explicit_input_path() -> None:
    registry = ModelRegistry()
    validation_params = job_requests._normalize_boltz_cp_params_for_validation(
        "boltz_cp_experimental",
        {
            "sequence": "MKTIIALSYIFCLVFADYKDDDDA",
            "sequence_name": "cp_sequence_case",
            "structure_launch_variant": "boltz_cp_experimental",
            "bcp_input_format": "config_files",
            "bcp_output_format": "mmcif",
            "bcp_write_full_pae": False,
            "bcp_gpu_ids": "0,1,2,3",
            "bcp_size_cp": 4,
            "boltz_recycling_steps": 6,
            "boltz_sampling_steps": 200,
            "boltz_num_samples": 2,
            "pinned_gpus": [0, 1, 2, 3],
        },
    )

    assert validation_params["input_path"] == job_requests.BOLTZ_CP_STRUCTURE_LAUNCHER_INPUT_SENTINEL
    assert validation_params["gpu_ids"] == "0,1,2,3"
    assert validation_params["size_cp"] == 4
    assert validation_params["input_format"] == "config_files"
    assert validation_params["output_format"] == "mmcif"
    assert validation_params["recycling_steps"] == 6
    assert validation_params["sampling_steps"] == 200
    assert validation_params["diffusion_samples"] == 2
    assert registry.validate_job_params("boltz_cp_experimental", "design", validation_params) == []



def test_boltz_cp_structure_launcher_defaults_size_cp_to_largest_square_divisor() -> None:
    registry = ModelRegistry()
    validation_params = job_requests._normalize_boltz_cp_params_for_validation(
        "boltz_cp_experimental",
        {
            "sequence": "MKTIIALSYIFCLVFADYKDDDDA",
            "sequence_name": "cp_square_divisor_case",
            "structure_launch_variant": "boltz_cp_experimental",
            "bcp_input_format": "config_files",
            "bcp_output_format": "mmcif",
            "bcp_write_full_pae": False,
            "pinned_gpus": [2, 3],
            "boltz_use_msa": True,
            "msa_provider": "colabfold_api",
        },
    )

    assert validation_params["gpu_ids"] == "2,3"
    assert validation_params["size_cp"] == 1
    assert registry.validate_job_params("boltz_cp_experimental", "design", validation_params) == []



def test_boltz_cp_structure_launcher_rejects_incompatible_requested_size_cp() -> None:
    import pytest
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as error:
        job_requests._normalize_boltz_cp_params_for_validation(
            "boltz_cp_experimental",
            {"sequence": "MKTIIALSYIFCLVFADYKDDDDA", "bcp_gpu_ids": "2,3", "bcp_size_cp": 4},
        )
    assert error.value.status_code == 422
    assert "cannot be reduced automatically" in error.value.detail



def test_build_nextflow_command_injects_boltz_cp_compat_container_default(tmp_path: Path) -> None:
    output_dir = tmp_path / "bcp_compat_container"
    cmd = build_nextflow_command(
        "boltz_cp_experimental",
        "design",
        {
            "sequence": "MKTIIALSYIFCLVFADYKDDDDA",
            "sequence_name": "cp_container_case",
            "container_dir": "/srv/apptainer",
            "pinned_gpus": [0, 1, 2, 3],
        },
        str(output_dir),
        job_id="job-bcp-container",
    )

    joined = " ".join(cmd)

    assert "--bcp_container_path /srv/apptainer/fold-cp.sif" in joined



def test_boltz_cp_nextflow_config_uses_explicit_compat_container_override() -> None:
    config_text = (API_ROOT.parents[1] / "nextflow.config").read_text(encoding="utf-8")
    boltz_cp_section = config_text.split("withLabel: BoltzCP {", 1)[1].split("withLabel:", 1)[0]

    assert "params.bcp_container_path" in boltz_cp_section
    assert "fold-cp.sif" in boltz_cp_section



def test_build_nextflow_command_stages_boltz_cp_yaml_from_sequence_inputs(tmp_path: Path) -> None:
    output_dir = tmp_path / "bcp_sequence"
    sequence = "MKTIIALSYIFCLVFADYKDDDDA"
    cmd = build_nextflow_command(
        "boltz_cp_experimental",
        "design",
        {
            "sequence": sequence,
            "sequence_name": "cp_sequence_case",
            "boltz_use_msa": False,
            "boltz_recycling_steps": 6,
            "boltz_sampling_steps": 200,
            "boltz_num_samples": 2,
            "pinned_gpus": [0, 1, 2, 3],
        },
        str(output_dir),
        job_id="job-bcp-seq",
    )

    joined = " ".join(cmd)
    input_path = Path(_flag_value(cmd, "--bcp_input_path"))
    payload = yaml.safe_load(input_path.read_text())

    assert input_path.exists()
    assert payload == {
        "version": 1,
        "sequences": [
            {
                "protein": {
                    "id": ["A"],
                    "sequence": sequence,
                    "msa": "empty",
                }
            }
        ],
    }
    assert "--bcp_gpu_ids 0,1,2,3" in joined
    assert "--bcp_size_cp 4" in joined
    assert "--bcp_recycling_steps 6" in joined
    assert "--bcp_sampling_steps 200" in joined
    assert "--bcp_diffusion_samples 2" in joined
    assert "--bcp_input_format config_files" in joined
    assert "--sequence_input" not in joined
    assert "--complex_json_path" not in joined


def test_build_nextflow_command_stages_boltz_cp_yaml_without_empty_msa_when_enabled(tmp_path: Path) -> None:
    output_dir = tmp_path / "bcp_sequence_with_msa"
    sequence = "MKTIIALSYIFCLVFADYKDDDDA"
    cmd = build_nextflow_command(
        "boltz_cp_experimental",
        "design",
        {
            "sequence": sequence,
            "sequence_name": "cp_sequence_with_msa",
            "boltz_use_msa": True,
            "msa_provider": "colabfold_api",
            "pinned_gpus": [0, 1, 2, 3],
        },
        str(output_dir),
        job_id="job-bcp-seq-msa",
    )

    input_path = Path(_flag_value(cmd, "--bcp_input_path"))
    payload = yaml.safe_load(input_path.read_text())

    assert input_path.exists()
    assert payload == {
        "version": 1,
        "sequences": [
            {
                "protein": {
                    "id": ["A"],
                    "sequence": sequence,
                }
            }
        ],
    }


def test_build_nextflow_command_threads_boltz_cp_msa_submission_params(tmp_path: Path) -> None:
    output_dir = tmp_path / "bcp_msa_params"
    cmd = build_nextflow_command(
        "boltz_cp_experimental",
        "design",
        {
            "sequence": "MKTIIALSYIFCLVFADYKDDDDA",
            "sequence_name": "cp_msa_params",
            "boltz_use_msa": True,
            "msa_provider": "colabfold_api",
            "msa_preset": "balanced",
            "colabfold_api_host": "https://api.colabfold.com",
            "colabfold_api_min_interval": 9,
            "colabfold_api_poll_interval": 11,
            "msa_num_iterations": 2,
            "msa_use_env": True,
            "msa_use_expand": False,
            "msa_min_seq_id": 0.25,
            "msa_min_coverage": 0.5,
            "msa_taxon_list": "9606,10090",
            "pinned_gpus": [2, 3],
        },
        str(output_dir),
        job_id="job-bcp-msa-flags",
    )

    joined = " ".join(cmd)

    assert "--boltz_use_msa true" in joined
    assert "--msa_provider colabfold_api" in joined
    assert "--msa_preset balanced" in joined
    assert "--colabfold_api_host https://api.colabfold.com" in joined
    assert "--colabfold_api_min_interval 9" in joined
    assert "--colabfold_api_poll_interval 11" in joined
    assert "--msa_num_iterations 2" in joined
    assert "--msa_use_env true" in joined
    assert "--msa_use_expand false" in joined
    assert "--msa_min_seq_id 0.25" in joined
    assert "--msa_min_coverage 0.5" in joined
    assert "--msa_taxon_list 9606,10090" in joined
    assert "--bcp_gpu_ids 2,3" in joined
    assert "--bcp_size_cp 1" in joined


def test_boltz_cp_production_sources_do_not_embed_local_four_gpu_default() -> None:
    repo_root = API_ROOT.parents[1]
    production_files = (
        repo_root / "nextflow.config",
        repo_root / "modules" / "boltz_cp_experimental.nf",
        repo_root / "workflows" / "boltz_cp_experimental.nf",
    )

    for source_path in production_files:
        source = source_path.read_text(encoding="utf-8")
        assert "0,1,2,3" not in source, f"{source_path} must use scheduler-provided GPU IDs"

    module_text = production_files[1].read_text(encoding="utf-8")
    config_text = production_files[0].read_text(encoding="utf-8")
    assert "params.get('bcp_gpu_ids', null)" in module_text
    assert "firstConfiguredGpuIds" in config_text


def test_boltz_cp_module_consumes_controller_prepared_msa() -> None:
    module_text = (API_ROOT.parents[1] / "modules" / "boltz_cp_experimental.nf").read_text(encoding="utf-8")
    assert "from biomodstack_boltz_msa import resolve_boltz_config" in module_text
    assert "bound = resolve_boltz_config(path, root=package_root)" in module_text
    assert "run_local_msa.py" not in module_text
    assert "REPO_PATH=${repoPath}" in module_text


def test_build_nextflow_command_stages_boltz_cp_yaml_from_complex_components(tmp_path: Path) -> None:
    output_dir = tmp_path / "bcp_complex"
    cmd = build_nextflow_command(
        "boltz_cp_experimental",
        "design",
        {
            "sequence": "MKTIIALSYIFCLVFADYKDDDDA",
            "sequence_name": "cp_complex_case",
            "complex_components": [
                {"type": "protein", "id": "A", "sequence": "MKTIIALSYIFCLVFADYKDDDDA"},
                {"type": "protein", "id": "B", "sequence": "GGGGGGGGGG"},
                {"type": "ligand", "id": "L", "smiles": "CCO", "name": "ethanol"},
            ],
            "pinned_gpus": [0, 1, 2, 3],
        },
        str(output_dir),
        job_id="job-bcp-complex",
    )

    joined = " ".join(cmd)
    input_path = Path(_flag_value(cmd, "--bcp_input_path"))
    payload = yaml.safe_load(input_path.read_text())

    assert input_path.exists()
    assert payload["version"] == 1
    assert payload["sequences"][0]["protein"]["id"] == ["A"]
    assert payload["sequences"][0]["protein"]["msa"] == "empty"
    assert payload["sequences"][1]["protein"]["id"] == ["B"]
    assert payload["sequences"][1]["protein"]["msa"] == "empty"
    assert payload["sequences"][2]["ligand"]["id"] == ["L"]
    assert payload["sequences"][2]["ligand"]["smiles"] == "CCO"
    assert "--bcp_gpu_ids 0,1,2,3" in joined
    assert "--bcp_size_cp 4" in joined
    assert "--complex_json_path" not in joined


def test_boltz_cp_experimental_execution_plan_preview_admits_standard_params(
    tmp_path: Path, monkeypatch,
) -> None:
    import pytest
    from fastapi import HTTPException
    import paths
    from schemas import JobCreate

    monkeypatch.setattr(paths, "get_results_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "get_data_root", lambda: tmp_path)
    monkeypatch.setattr(paths, "get_inputs_dir", lambda: tmp_path)
    launcher = tmp_path / "nextflow"
    launcher.write_text("#!/bin/sh\nexit 125\n", encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setenv("BMS_NEXTFLOW_BIN", str(launcher))

    input_yaml = tmp_path / "input.yaml"
    input_yaml.write_text(
        "version: 1\nsequences:\n  - protein:\n      id: [A]\n      sequence: MKTIIALSYIFCLVFADYKDDDDA\n      msa: empty\n",
        encoding="utf-8",
    )

    for extra in (
        {"input_path": str(input_yaml), "size_cp": 1, "gpu_ids": "0"},
        {"input_path": str(input_yaml), "size_cp": 4, "gpu_ids": "0,1,2,3"},
        {"input_path": str(input_yaml), "size_cp": 1},
        {"sequence": "MKTIIALSYIFCLVFADYKDDDDA", "size_cp": 1, "boltz_use_msa": False},
    ):
        preview = job_requests._execution_plan_preview(
            JobCreate(
                name="Fold-CP preview",
                model_id="boltz_cp_experimental",
                mode="design",
                params=extra,
            )
        )
        assert preview["admissible"] is True, (extra, preview["blockers"])
        assert preview["blockers"] == []

    # Physical scheduler GPU bindings remain rejected during preview.
    with pytest.raises(ValueError, match="native preview cannot carry physical GPU bindings"):
        job_requests._execution_plan_preview(
            JobCreate(
                name="Fold-CP physical gpu_id",
                model_id="boltz_cp_experimental",
                mode="design",
                params={"input_path": str(input_yaml), "size_cp": 1, "gpu_id": 0},
            )
        )
    with pytest.raises(ValueError, match="native preview cannot carry physical GPU bindings"):
        job_requests._execution_plan_preview(
            JobCreate(
                name="Fold-CP list gpu_ids",
                model_id="boltz_cp_experimental",
                mode="design",
                params={"input_path": str(input_yaml), "size_cp": 1, "gpu_ids": [0]},
            )
        )
    # Multi-GPU size_cp still requires a matching explicit GPU selection.
    with pytest.raises(HTTPException) as exc_info:
        job_requests._execution_plan_preview(
            JobCreate(
                name="Fold-CP mismatched size_cp",
                model_id="boltz_cp_experimental",
                mode="design",
                params={"input_path": str(input_yaml), "size_cp": 4},
            )
        )
    assert exc_info.value.status_code == 422
