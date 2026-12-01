"""Behavioral tests for unified GromacsEngine, v3 MDP physics, CUDA contract, XTC reader, and checkpoints."""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from scripts.bms_md import checkpoint_receipt, cuda_contract, engine, native_config, spawn_replicas


XTC_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "bms_md_analysis" / "gromacs_1u19_format_smoke" / "trajectory.xtc"


def _minimal_v3(gpu_offload: str = "auto") -> dict:
    return {
        "schema": "bms.md.job.v3",
        "job_id": "j1",
        "engine": "gromacs",
        "replicas": 1,
        "random_seed": 7,
        "input": {"kind": "prepared", "coordinates": "a.gro", "topology": "a.top"},
        "stages": [{"name": "md", "mdp": {"integrator": "md", "nsteps": 100}}],
        "execution": {
            "gpu_id": 0,
            "scheduler_gpu_id": 0,
            "ntmpi": 1,
            "ntomp": 4,
            "pin": "auto",
            "gpu_offload": gpu_offload,
        },
    }


def test_build_guided_v3_stages_physics_and_hmr_guard() -> None:
    stages = native_config.build_guided_v3_stages(
        minimization_steps=1000,
        nvt_steps=5000,
        npt_steps=5000,
        production_steps=10000,
        timestep_fs=2.0,
        temperature_k=300.0,
        pressure_bar=1.0,
        trajectory_interval_steps=500,
        energy_interval_steps=250,
        random_seed=42,
        replica_index=2,
        force_field_family="amber",
    )
    by_name = {s["name"]: s["mdp"] for s in stages}
    assert set(by_name) == {"minimization", "nvt", "npt", "production"}
    assert by_name["nvt"]["gen-vel"] == "yes"
    assert by_name["nvt"]["gen-seed"] == native_config.replica_seed(42, 2)
    assert by_name["npt"]["pcoupl"] == "C-rescale"
    assert by_name["production"]["pcoupl"] == "C-rescale"
    assert by_name["production"]["nstenergy"] % by_name["production"]["nstcalcenergy"] == 0
    assert by_name["nvt"]["define"] == "-DPOSRES"
    assert by_name["npt"]["define"] == "-DPOSRES"
    assert "define" not in by_name["production"]

    charmm = native_config.build_guided_v3_stages(force_field_family="charmm", nvt_steps=500, npt_steps=500, production_steps=500)
    assert dict(charmm[1]["mdp"])["vdw-modifier"] == "force-switch"

    with pytest.raises(ValueError, match="HMR"):
        native_config.build_guided_v3_stages(timestep_fs=4.0, hmr_enabled=False)
    hmr_stages = native_config.build_guided_v3_stages(timestep_fs=4.0, hmr_enabled=True)
    assert hmr_stages[1]["mdp"]["dt"] == pytest.approx(0.004)


def test_normalize_native_config_rejects_empty_mdp_values() -> None:
    raw = _minimal_v3()
    raw["stages"][0]["mdp"]["define"] = ""
    with pytest.raises(ValueError, match="empty"):
        native_config.normalize_native_config(raw)


def test_cuda_contract_modes_and_device_isolation() -> None:
    res_none = cuda_contract.assert_single_cuda_device(_minimal_v3("none"), environ={})
    assert res_none["platform"] == "CPU" and res_none["request"] is None

    res_full = cuda_contract.assert_single_cuda_device(_minimal_v3("full"), environ={"CUDA_VISIBLE_DEVICES": "0"})
    assert res_full["platform"] == "CUDA" and res_full["container_device_index"] == "0"

    with pytest.raises(cuda_contract.CudaContractError):
        cuda_contract.assert_single_cuda_device(_minimal_v3("full"), environ={"CUDA_VISIBLE_DEVICES": "0,1"})

    res_auto = cuda_contract.assert_single_cuda_device(_minimal_v3("auto"), environ={"CUDA_VISIBLE_DEVICES": "0"})
    assert res_auto["platform"] == "CUDA"


def test_engine_helpers_water_posres_and_replica_seed() -> None:
    assert engine._solvent_coordinates_for("opc") == "tip4p.gro"
    assert engine._solvent_coordinates_for("opc", "spc216.gro") == "tip4p.gro"
    assert engine._solvent_coordinates_for("tip4pew") == "tip4p.gro"
    assert engine._solvent_coordinates_for("tip3p") == "spc216.gro"
    assert engine._solvent_coordinates_for("tip3p", "tip4p.gro") == "spc216.gro"
    assert engine._solvent_coordinates_for("opc", "custom.gro") == "custom.gro"
    assert engine._solvent_coordinates_for("tip3p", "custom.gro") == "custom.gro"

    assert engine._mdp_has_posres({"define": "-DPOSRES"}) is True
    assert engine._mdp_has_posres({"define": "-DPOSRES_BB -DFLEXIBLE"}) is True
    assert engine._mdp_has_posres({"integrator": "md"}) is False

    seeded0 = engine._apply_replica_seed({"integrator": "md", "gen-vel": "yes"}, 100, 0, 3)
    seeded1 = engine._apply_replica_seed({"integrator": "md", "gen-vel": "yes"}, 100, 1, 3)
    assert seeded0["gen-seed"] != seeded1["gen-seed"]


def test_read_xtc_frame_map_parses_real_xtc_binary_header() -> None:
    assert XTC_FIXTURE.exists()
    fmap = engine.read_xtc_frame_map(XTC_FIXTURE, replica=0)
    assert fmap["schema"] == "bms.md.trajectory-frame-map.v1"
    assert fmap["replica"] == 0
    assert len(fmap["frames"]) > 0
    assert fmap["frames"][0]["source_frame"] == 0
    assert fmap["frames"][-1]["time_ps"] >= fmap["frames"][0]["time_ps"]


def test_checkpoint_header_anchored_parsing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cpt = tmp_path / "state.cpt"
    cpt.write_bytes(b"fake")
    output = (
        "Reading file state.cpt, VERSION 2026.2\n"
        "step = 25000\n"
        "t = 50.000000\n"
        "some other note mentioning step = 999999\n"
    )

    class FakePopen:
        def __init__(self, *args, **kwargs):
            self.stdout = io.StringIO(output)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def terminate(self):
            pass

        def wait(self):
            return 0

    monkeypatch.setattr(checkpoint_receipt.subprocess, "Popen", FakePopen)
    step, time_ps = checkpoint_receipt._parse_checkpoint_header("gmx", cpt, tmp_path)
    assert step == 25000
    assert time_ps == pytest.approx(50.0)


def test_spawn_replicas_does_not_hardcode_pinned_gpu_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _minimal_v3()
    cfg["replicas"] = 2
    cfg["input"] = {"kind": "prepared", "coordinates": str(tmp_path / "a.gro"), "topology": str(tmp_path / "a.top")}
    (tmp_path / "a.gro").write_text("g\n")
    (tmp_path / "a.top").write_text("t\n")
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(cfg))
    meta_path = tmp_path / "meta.json"
    meta_path.write_text(json.dumps({"replicas": 2, "engine": "gromacs"}))
    prep_dir = tmp_path / "prep"
    prep_dir.mkdir()

    from scripts.lib import component_adapter

    captured: list[dict] = []
    registered: list[tuple[str, list[str]]] = []

    class FakeRuntime:
        def register_group(self, key: str, ids: list[str]) -> None:
            registered.append((key, ids))

    monkeypatch.setattr(spawn_replicas, "component_runtime_enabled", lambda: True)
    monkeypatch.setattr(component_adapter, "runtime_from_environment", lambda: FakeRuntime())
    monkeypatch.setattr(
        spawn_replicas,
        "submit_child_job",
        lambda payload, **kw: captured.append(payload) or f"child:{kw['child_key']}",
    )
    receipt = spawn_replicas.spawn_replicas(
        parent_job_id="parent-1",
        parent_name="Run",
        normalized_config=cfg_path,
        metadata_path=meta_path,
        preparation_bundle=prep_dir,
        api_url="http://unused.invalid",
    )
    assert receipt["replica_count"] == 2
    assert len(captured) == 2
    assert len(registered) == 1
    assert all("pinned_gpu" not in p for p in captured)


def test_md_run_v1_schema_accepts_cuda_allocation_and_energy_parity() -> None:
    import jsonschema

    schema_path = Path(__file__).resolve().parent.parent / "schemas" / "md_run_v1.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    manifest = {
        "schema": "bms.md.run.v1",
        "job_schema": "bms.md.job.v3",
        "status": "completed",
        "created_at": "2026-11-29T04:00:00+00:00",
        "job_id": "smoke-b",
        "replica_index": 0,
        "cuda_allocation": {
            "schema": "bms.md.cuda-allocation.v1",
            "platform": "CUDA",
            "container_device_index": "0",
            "scheduler_device_id": "0",
        },
        "energy_parity": {
            "status": "passed",
            "coordinates": "system.g96",
            "deltas_kj_mol": {"angle": 0.0015, "cmap": 0.0005, "dihedral": 0.0018},
        },
        "engine": {
            "name": "gromacs",
            "version": "2026.2",
            "platform": "CUDA",
            "cuda_enabled": True,
            "binary": "gmx",
            "runtime": {
                "image_name": "gromacs-md-2026.2.sif",
                "sif_sha256": "a" * 64,
            },
        },
        "config": _minimal_v3(),
        "stages": {"production": {"status": "completed"}},
        "artifacts": {
            "trajectory": {"path": "production/production.xtc", "bytes": 128, "sha256": "b" * 64},
        },
    }
    jsonschema.Draft202012Validator(schema).validate(manifest)
