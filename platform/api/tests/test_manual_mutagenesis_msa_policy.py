"""Tests for manual mutagenesis MSA policy defaults/validation and boltz2 predict potentials."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import HTTPException

API_ROOT = Path(__file__).resolve().parents[1]
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

import routers.jobs as jobs  # noqa: E402


def _source_job() -> SimpleNamespace:
    return SimpleNamespace(
        id="source-job-1",
        name="manual_source",
        parent_job_id="root-job-1",
        pinned_gpu=0,
        execution_target_id=None,
        params={"boltz_use_msa": True},
    )


def _patch_variants(monkeypatch) -> None:
    monkeypatch.setattr(
        jobs,
        "_generate_manual_mutagenesis_variants",
        lambda source_job, designs, config: [{"name": "var-1", "sequence": "ACDEFG"}],
    )


def test_manual_mutagenesis_defaults_empty_msa_provider_to_colabfold_api(monkeypatch) -> None:
    _patch_variants(monkeypatch)

    for raw_provider in ("", "   ", None):
        config = jobs.ManualMutagenesisConfig(mutation_sets=["A1G"], predictor="boltz2")
        config.msa_provider = raw_provider  # type: ignore[assignment]
        launch_request, variant_count, _ = jobs._build_manual_mutagenesis_iteration_job(
            source_job=_source_job(),
            designs=[SimpleNamespace(id="design-1")],
            config=config,
            name_suffix=None,
            param_overrides={},
        )
        assert variant_count == 1
        assert launch_request.params["msa_provider"] == "colabfold_api"


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        ("auto", "colabfold_api"),
        ("colabfold_api", "colabfold_api"),
        ("neurosnap_api", "neurosnap_api"),
    ],
)
def test_manual_mutagenesis_allows_supported_external_msa_providers(
    monkeypatch, requested: str, expected: str
) -> None:
    _patch_variants(monkeypatch)

    launch_request, variant_count, _ = jobs._build_manual_mutagenesis_iteration_job(
        source_job=_source_job(),
        designs=[SimpleNamespace(id="design-1")],
        config=jobs.ManualMutagenesisConfig(
            mutation_sets=["A1G"],
            predictor="protenix",
            msa_provider=requested,
        ),
        name_suffix=None,
        param_overrides={},
    )
    assert variant_count == 1
    assert launch_request.params["msa_provider"] == expected


@pytest.mark.parametrize("disallowed", ["local", "LOCAL", "mmseqs_local", "bogus_provider"])
def test_manual_mutagenesis_rejects_local_and_unknown_msa_providers(
    monkeypatch, disallowed: str
) -> None:
    _patch_variants(monkeypatch)

    with pytest.raises(HTTPException) as exc:
        jobs._build_manual_mutagenesis_iteration_job(
            source_job=_source_job(),
            designs=[SimpleNamespace(id="design-1")],
            config=jobs.ManualMutagenesisConfig(
                mutation_sets=["A1G"],
                predictor="boltz2",
                msa_provider=disallowed,
            ),
            name_suffix=None,
            param_overrides={},
        )
    assert exc.value.status_code == 422


def test_boltz2_yaml_predict_mode_includes_boltz_use_potentials() -> None:
    yaml_path = API_ROOT / "config" / "models" / "boltz2.yaml"
    config = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))

    modes = {mode["id"]: mode for mode in config["modes"]}
    assert "boltz_use_potentials" in modes["predict"]["params"]
    assert "boltz_use_potentials" in modes["complex"]["params"]

    params = {param["name"]: param for param in config["params"]}
    potentials = params["boltz_use_potentials"]
    assert potentials["type"] == "boolean"
    assert potentials["default"] is False

    from model_registry import get_registry

    model = get_registry().get_model("boltz2")
    assert model is not None
    predict_mode = next(mode for mode in model.modes if mode.id == "predict")
    assert "boltz_use_potentials" in predict_mode.params
