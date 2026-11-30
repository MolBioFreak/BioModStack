"""Behavioral Nextflow entrypoint registry and routing invariants."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parent.parent

if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from services.nextflow import (  # noqa: E402
    COMPLEX_PREDICTION_ENTRYPOINT,
    DEFAULT_WORKFLOW_ENTRYPOINT,
    LEGACY_MAIN_ENTRYPOINT,
    MODEL_MODE_WORKFLOW_ENTRYPOINTS,
    STRUCTURE_PREDICTION_ENTRYPOINT,
    WORKFLOW_ENTRYPOINTS,
    build_nextflow_command,
    resolve_nextflow_entrypoint,
)


def _flag_value(cmd: list[str], flag: str) -> str:
    return cmd[cmd.index(flag) + 1]


@pytest.fixture(autouse=True)
def _stub_nextflow_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep command-compilation tests independent of host Nextflow installation."""
    launcher = tmp_path / "nextflow"
    launcher.write_text('#!/bin/sh\nexit 125\n', encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setenv("BMS_NEXTFLOW_BIN", str(launcher))


def test_all_registered_entrypoints_exist_on_disk() -> None:
    assert LEGACY_MAIN_ENTRYPOINT == "main.nf"
    assert DEFAULT_WORKFLOW_ENTRYPOINT == "workflows/protein_design.nf"
    all_paths = {
        LEGACY_MAIN_ENTRYPOINT,
        DEFAULT_WORKFLOW_ENTRYPOINT,
        STRUCTURE_PREDICTION_ENTRYPOINT,
        COMPLEX_PREDICTION_ENTRYPOINT,
        *WORKFLOW_ENTRYPOINTS.values(),
        *MODEL_MODE_WORKFLOW_ENTRYPOINTS.values(),
    }
    for rel_path in sorted(all_paths):
        assert (REPO_ROOT / rel_path).is_file(), f"Missing registered workflow entrypoint: {rel_path}"
    for workflow_id, rel_path in WORKFLOW_ENTRYPOINTS.items():
        assert resolve_nextflow_entrypoint(effective_profile=workflow_id) == rel_path


def test_boltzgen_modes_route_direct_and_unknown_mode_raises() -> None:
    for mode in ("nanobody_binder", "ligand_binder", "peptide_binder", "ntp_binder"):
        assert resolve_nextflow_entrypoint(
            effective_profile="boltzgen", model_id="boltzgen", mode=mode,
        ) == "workflows/boltzgen_generation.nf"
    with pytest.raises(ValueError, match="Unsupported generation mode"):
        resolve_nextflow_entrypoint(effective_profile="boltzgen", model_id="boltzgen", mode="unknown")


def test_resolver_aliases_fallback_and_product_vs_complex_routing() -> None:
    # Legacy ONT aliases still resolve to methylation workflow.
    for alias in ("nanopore_methylation", "methylation_analysis"):
        assert resolve_nextflow_entrypoint(effective_profile=alias) == "workflows/ngs/ont_methylation_analysis.nf"

    # Unknown or bare shared engine profiles fall back to core protein_design (not legacy main.nf).
    for profile in ("binder_denovo", "protenix", "boltz", "unknown_legacy"):
        assert resolve_nextflow_entrypoint(effective_profile=profile) == DEFAULT_WORKFLOW_ENTRYPOINT

    # Explicit product intent wins over bare shared engine profile.
    assert resolve_nextflow_entrypoint(
        effective_profile="boltz", model_id="antibody_denovo", mode="generator_backbone_refine", params={},
    ) == "workflows/ppiflow_generator_design.nf"

    # Standalone sequence prediction vs complex prediction routing.
    seq_cmd = build_nextflow_command(
        "boltz2", "predict",
        {"sequence": "MQIFVKTLTGKTITLEVEPSDTI", "sequence_name": "smoke"},
        "/tmp/out", job_id="job-boltz-seq",
    )
    assert seq_cmd[1:3] == ["run", STRUCTURE_PREDICTION_ENTRYPOINT]
    assert _flag_value(seq_cmd, "--sequence_input") == "MQIFVKTLTGKTITLEVEPSDTI"

    complex_cmd = build_nextflow_command(
        "boltz2", "predict",
        {
            "complex_components": [
                {"type": "protein", "id": "A", "sequence": "MQIFVKTLTGKT"},
                {"type": "ligand", "id": "L", "ccd": "ATP"},
            ],
        },
        "/tmp/out", job_id="job-boltz-complex",
    )
    assert complex_cmd[1:3] == ["run", COMPLEX_PREDICTION_ENTRYPOINT]


def test_conformational_mapping_resume_requires_authoritative_work_dir(tmp_path, monkeypatch) -> None:
    request = tmp_path / "inputs/cm-request.json"
    request.parent.mkdir()
    request.write_text('{"backend":"external_import"}')
    monkeypatch.setenv("BMS_INPUTS", str(request.parent))

    fresh_cmd = build_nextflow_command(
        "conformational_mapping", "map",
        {"cm_request_path": str(request), "gpu_id": 0},
        "/tmp/out", job_id="job-cm-fresh",
    )
    authoritative_work_dir = _flag_value(fresh_cmd, "-w")
    resume_cmd = build_nextflow_command(
        "conformational_mapping", "map",
        {"cm_request_path": str(request), "gpu_id": 0, "resume_work_dir": authoritative_work_dir},
        "/tmp/out", job_id="job-cm-resume",
    )
    assert "-resume" not in fresh_cmd and "-resume" in resume_cmd
    assert _flag_value(resume_cmd, "-w") == authoritative_work_dir

    with pytest.raises(ValueError, match="authoritative work directory"):
        build_nextflow_command(
            "conformational_mapping", "map",
            {"cm_request_path": str(request), "gpu_id": 0, "resume_work_dir": "/tmp/not-the-authoritative-work-dir"},
            "/tmp/out", job_id="job-cm-rejected",
        )
