"""Offline remote-execution parity tests for OpenDDE v2 (Vast Apptainer, Colab udocker COW, multi-GPU CP, HF assets)."""
from __future__ import annotations

import asyncio
from dataclasses import replace as dc_replace
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from component_runtime import ExternalServiceIntent, SourceIdentity, canonical_bytes
from database import Job
import paths as bms_paths
from scripts.lib.component_adapter import native_resource_config
from services import nextflow
from services.remote_execution import (
    bundle as remote_bundle,
    cache as remote_cache,
    colab as remote_colab,
    hf_assets,
    managed_inventory,
    targets as remote_targets,
    vast as remote_vast,
    workflow_contract,
)
from services.remote_execution.contracts import ProvisionSelection


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _populate_opendde_assets(data_root: Path, *, include_v1_decoy: bool = False) -> tuple[Path, Path]:
    containers_root = data_root / "containers"
    weights_root = data_root / "weights"
    for sub in (
        data_root / "inputs",
        data_root / "results",
        data_root / "runtime" / "cm-api-python" / "current",
        containers_root,
        weights_root / "opendde" / "checkpoint",
        weights_root / "opendde" / "common",
    ):
        sub.mkdir(parents=True, exist_ok=True)

    (containers_root / "opendde.sif").write_bytes(b"fake-opendde-v2-sif-image")
    (weights_root / "opendde" / "checkpoint" / "opendde_v2.pt").write_bytes(b"opendde-v2-weights")
    (weights_root / "opendde" / "checkpoint" / "opendde_v2_co.pt").write_bytes(b"opendde-v2-co-weights")
    (weights_root / "opendde" / "common" / "components.cif").write_text("data_comp\n", encoding="utf-8")
    (weights_root / "opendde" / "common" / "components.cif.rdkit_mol.pkl").write_bytes(b"rdkit-pkl")
    (weights_root / "opendde" / "common" / "obsolete_to_successor.json").write_text("{}", encoding="utf-8")
    (weights_root / "opendde" / "common" / "release_date_cache.json").write_text("{}", encoding="utf-8")
    if include_v1_decoy:
        (weights_root / "opendde" / "checkpoint" / "opendde_v1.pt").write_bytes(b"forbidden-v1")
    return containers_root, weights_root


def _create_prepared_msa(inputs_root: Path, name: str = "opendde-msa") -> tuple[Path, str]:
    msa_dir = inputs_root / name
    msa_dir.mkdir(parents=True, exist_ok=True)
    (msa_dir / "pairing.a3m").write_text(">query\nMKTAYIAKQRQ\n", encoding="utf-8")
    (msa_dir / "non_pairing.a3m").write_text(">query\nMKTAYIAKQRQ\n", encoding="utf-8")
    manifest_bytes = json.dumps({"schema": "bms.opendde-msa.v1", "provider": "neurosnap", "chains": {}}, sort_keys=True).encode("utf-8")
    (msa_dir / "msa-inputs.json").write_bytes(manifest_bytes)
    return msa_dir, hashlib.sha256(manifest_bytes).hexdigest()


def _make_target(
    *,
    provider: str,
    backend: str,
    gpu_count: int,
    shared_weights_mode: str | None = None,
    remote_root: str = "/workspace/bms-remote",
) -> SimpleNamespace:
    env = {"BMS_CONTAINER_BACKEND": backend}
    if backend == "udocker":
        env["BMS_CONTAINER_EXECUTABLE"] = f"{remote_root}/runtime/bin/bms-container"
        env["BMS_NEXTFLOW_EXECUTABLE"] = f"{remote_root}/runtime/bin/bms-nextflow"
        if shared_weights_mode is not None:
            env["BMS_SHARED_WEIGHTS_MODE"] = shared_weights_mode
        paths = {
            "python": f"{remote_root}/support/venv/bin/python",
            "nextflow": f"{remote_root}/runtime/bin/bms-nextflow",
            "nextflow_container": f"{remote_root}/runtime/images/nextflow.sif",
        }
    else:
        env["BMS_CONTAINER_EXECUTABLE"] = "apptainer"
        paths = {
            "python": f"{remote_root}/support/venv/bin/python",
            "nextflow": f"{remote_root}/runtime/bin/nextflow",
        }
    return SimpleNamespace(
        id=f"{provider}:test-{gpu_count}gpu",
        provider=provider,
        host="127.0.0.1",
        port=22,
        username="root",
        remote_root=remote_root,
        host_key_sha256="0" * 64,
        capabilities={
            "gpu_count": gpu_count,
            "cpu_count": 16,
            "memory_total_bytes": 64 * 1024**3,
            "critical_runtime_binding": {"paths": paths, "environment": env},
        },
        provider_metadata={},
    )


@pytest.fixture
def remote_env(tmp_path: Path, monkeypatch):
    data_root = tmp_path / "data"
    containers_root, weights_root = _populate_opendde_assets(data_root, include_v1_decoy=True)
    monkeypatch.setenv("BMS_DATA", str(data_root))
    monkeypatch.setenv("BMS_WEIGHTS", str(weights_root))
    monkeypatch.setenv("BMS_CONTAINER_DIR", str(containers_root))
    monkeypatch.setattr(bms_paths, "get_data_root", lambda: data_root)
    monkeypatch.setattr(bms_paths, "get_inputs_dir", lambda: data_root / "inputs")
    monkeypatch.setattr(bms_paths, "get_results_dir", lambda: data_root / "results")
    monkeypatch.setattr(bms_paths, "get_weights_root", lambda: weights_root)
    monkeypatch.setattr(bms_paths, "get_container_dir", lambda: containers_root)
    monkeypatch.setattr(remote_bundle, "get_data_root", lambda: data_root)
    monkeypatch.setattr(remote_bundle, "get_inputs_dir", lambda: data_root / "inputs")
    monkeypatch.setattr(remote_bundle, "get_results_dir", lambda: data_root / "results")
    monkeypatch.setattr(remote_bundle, "get_weights_root", lambda: weights_root)
    monkeypatch.setattr(remote_bundle, "get_container_dir", lambda: containers_root)
    monkeypatch.setattr(remote_bundle, "resolve_image", lambda name, root, params=None: root / name)
    monkeypatch.setattr(nextflow, "resolve_nextflow_executable", lambda: "nextflow")
    monkeypatch.setattr("services.gpu_config.read_scheduler_config", lambda: {})

    # Parent Wave 2 hook adds 'opendde' to structure_prediction_v1 in result_contracts.py;
    # bind it cleanly in-memory for offline remote-bundle closure testing here.
    from services import result_contracts
    patched_defs = []
    for defn in result_contracts._RESULT_CONTRACT_DEFINITIONS:
        if defn.contract_id == "structure_prediction_v1" and "opendde" not in defn.model_ids:
            defn = defn.model_copy(
                update={
                    "model_ids": [*defn.model_ids, "opendde"],
                    "stage_families": [*defn.stage_families, "opendde"],
                }
            )
        patched_defs.append(defn)
    monkeypatch.setattr(result_contracts, "_RESULT_CONTRACT_DEFINITIONS", patched_defs)

    rev, tree = "a" * 40, "b" * 40
    monkeypatch.setattr(SourceIdentity, "from_checkout", classmethod(lambda cls, root=None: SourceIdentity(rev, tree)))
    monkeypatch.setattr(remote_bundle, "current_source_identity", lambda root: (rev, tree))
    monkeypatch.setattr(remote_bundle, "_git", lambda root, *args: tree)
    def _fake_staged_source_archive(root, dr, r, sroot, extract=False):
        import io, tarfile
        sroot.mkdir(parents=True, exist_ok=True)
        archive = sroot / ".bms-source.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            payload = b"nextflow.enable.dsl = 2\n"
            info = tarfile.TarInfo(name="main.nf")
            info.size = len(payload)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(payload))
        return hashlib.sha256(archive.read_bytes()).hexdigest()

    monkeypatch.setattr(remote_bundle, "_staged_source_archive", _fake_staged_source_archive)
    return SimpleNamespace(
        data_root=data_root,
        containers_root=containers_root,
        weights_root=weights_root,
        rev=rev,
        tree=tree,
        identity=SourceIdentity(rev, tree),
    )


def _compile_opendde_job(
    env,
    params: dict,
    *,
    mode: str = "predict",
    gpu_indices: list[int] = (0,),
    job_name: str = "od_remote",
    prepare_msa: bool = False,
):
    out_dir = env.data_root / "results" / f"{job_name}_{hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:8]}"
    out_dir.mkdir(parents=True, exist_ok=True)
    job_params = dict(params)
    job = Job(
        id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        name=job_name,
        model_id="opendde",
        mode=mode,
        params=dict(job_params),
        output_dir=str(out_dir),
        assigned_gpu=gpu_indices[0] if gpu_indices else None,
        execution_source_revision=env.rev,
        execution_source_tree=env.tree,
        provenance={
            "remote_execution_assignment": {
                "policy": "vram_packing",
                "gpu_indices": list(gpu_indices),
            }
        },
    )
    initial = nextflow.compile_job_nextflow_invocation(job, job_params, str(out_dir))
    initial.materialize_inputs(out_dir)
    if prepare_msa:
        from services.model_msa_handoff import export_opendde_inputs, opendde_msa_settings
        from scripts.prepare_opendde_msa import load_native_opendde_input

        payload = load_native_opendde_input(initial.native_parameters)
        for t_idx, task in enumerate(payload):
            for c_idx, wrapper in enumerate(task["sequences"]):
                if "proteinChain" in wrapper:
                    seq = str(wrapper["proteinChain"]["sequence"])
                    alignment = out_dir / f"supplied_{t_idx}_{c_idx}.a3m"
                    alignment.write_text(f">query\n{seq}\n>homolog\n{seq}\n", encoding="utf-8")
                    wrapper["proteinChain"]["unpairedMsaPath"] = str(alignment)
        prepared_dir = out_dir / "prepared_opendde_msa"
        settings = opendde_msa_settings(initial.native_parameters)
        export_opendde_inputs(payload, prepared_dir, settings, {"fixture": "controller_prepared_a3m"})
        manifest_sha = hashlib.sha256((prepared_dir / "msa-inputs.json").read_bytes()).hexdigest()
        job_params["opendde_prepared_msa_dir"] = str(prepared_dir)
        job_params["opendde_prepared_msa_sha256"] = manifest_sha
        job.params = dict(job_params)
        inv = nextflow.compile_job_nextflow_invocation(job, job_params, str(out_dir))
    else:
        inv = initial
    return job, inv


# ---------------------------------------------------------------------------
# 1. Vast.ai (Apptainer) single-GPU + multi-GPU CP bundle closure
# ---------------------------------------------------------------------------


def test_vast_apptainer_single_gpu_opendde_bundle_closure(remote_env):
    params = {
        "sequence": "MKTAYIAKQRQ",
        "opendde_checkpoint": "opendde_v2",
        "opendde_use_msa": True,
        "opendde_msa_backend": "neurosnap_api",
        "opendde_cp_size": 1,
    }
    job, inv = _compile_opendde_job(remote_env, params, gpu_indices=[0], job_name="vast_1gpu", prepare_msa=True)
    target = _make_target(provider="vast", backend="apptainer", gpu_count=1)

    prepared = remote_bundle.prepare_remote_bundle(
        job=job,
        target=target,
        command=list(inv.command),
        native_invocation=inv,
        attempt_id="10000000-0000-4000-8000-000000000001",
    )
    env = prepared.envelope.environment
    assert env["BMS_CONTAINER_BACKEND"] == "apptainer"
    assert env["CUDA_VISIBLE_DEVICES"] == "0"
    assert "BMS_OPENDDE_GPU_IDS" not in env
    assert "--opendde_gpu_ids" not in prepared.envelope.command
    assert env["BMS_OPENDDE_CONTAINER_PATH"].endswith("/runtime.sif")
    assert env["BMS_SHARED_WEIGHTS_ROOT"].startswith("/workspace/bms-remote/cache/artifacts/v1/weights/")

    # Never stages opendde_v1.pt or msa_local_db
    staged_weights = [a.remote_destination for a in prepared.runtime_weights]
    assert any(p.endswith("opendde/checkpoint/opendde_v2.pt") for p in staged_weights)
    assert all("opendde_v1" not in p for p in staged_weights)
    assert all("msa_local_db" not in p for p in staged_weights)
    assert all("msa_local_db" not in str(t.remote_destination) for t in prepared.input_transfers)

    # Inspect generated component-resources.config
    cfg_transfer = next(t for t in prepared.input_transfers if t.source.name == "component-resources.config")
    cfg_text = cfg_transfer.source.read_text(encoding="utf-8")
    assert "withName: 'OpenDDEPredict'" in cfg_text
    assert "apptainer.envWhitelist" in cfg_text
    assert "singularity.enabled = true" not in cfg_text
    assert "ext.gpu_ids" not in cfg_text
    assert "opendde/checkpoint/opendde_v2.pt" in cfg_text
    assert "opendde_v1.pt" not in cfg_text


@pytest.mark.parametrize("cp_size,gpu_indices", [(2, [0, 1]), (4, [0, 1, 2, 3])])
def test_vast_apptainer_multi_gpu_cp_opendde_bundle_closure(remote_env, cp_size: int, gpu_indices: list[int]):
    params = {
        "sequence": "MKTAYIAKQRQ",
        "opendde_checkpoint": "opendde_v2",
        "opendde_use_msa": True,
        "opendde_msa_backend": "colabfold_api",
        "opendde_cp_size": cp_size,
        "opendde_kernel_mode": "auto",
    }
    job, inv = _compile_opendde_job(
        remote_env, params, gpu_indices=gpu_indices, job_name=f"vast_cp{cp_size}", prepare_msa=True,
    )
    target = _make_target(provider="vast", backend="apptainer", gpu_count=4)

    prepared = remote_bundle.prepare_remote_bundle(
        job=job,
        target=target,
        command=list(inv.command),
        native_invocation=inv,
        attempt_id=f"10000000-0000-4000-8000-0000000000{cp_size:02d}",
    )
    gpu_csv = ",".join(str(g) for g in gpu_indices)
    env = prepared.envelope.environment
    assert env["CUDA_VISIBLE_DEVICES"] == gpu_csv
    assert env["BMS_OPENDDE_GPU_IDS"] == gpu_csv
    assert "--opendde_gpu_ids" in prepared.envelope.command
    idx = prepared.envelope.command.index("--opendde_gpu_ids")
    assert prepared.envelope.command[idx + 1] == gpu_csv

    # Resource projection declares exact multi-GPU count
    target_resources = json.loads(env["BMS_TARGET_RESOURCES"])
    od_comp = next(c for c in target_resources["components"] if "OpenDDE" in c["component_key"])
    assert od_comp["gpu_count"] == cp_size
    assert target_resources["gpu_ids"] == gpu_indices

    # Generated component-resources.config pins maxForks = 1 and ext.gpu_ids
    cfg_transfer = next(t for t in prepared.input_transfers if t.source.name == "component-resources.config")
    cfg_text = cfg_transfer.source.read_text(encoding="utf-8")
    assert "withName: 'OpenDDEPredict'" in cfg_text
    assert "maxForks = 1" in cfg_text
    assert f"ext.gpu_ids = '{gpu_csv}'" in cfg_text


def test_vast_opendde_complex_mode_stages_constraints_and_nested_inputs(remote_env):
    inputs_root = remote_env.data_root / "inputs"
    dist_file = inputs_root / "dist_constraints.json"
    dist_file.write_text(
        json.dumps({
            "pair": [{
                "left": [{"entity": 1, "positions": [1]}],
                "right": [{"entity": 1, "positions": [5]}],
                "max_distance": 8.0,
            }],
        }),
        encoding="utf-8",
    )
    tfg_file = inputs_root / "tfg_constraints.json"
    tfg_file.write_text(json.dumps({"movable_chains": ["B"]}), encoding="utf-8")
    ligand_sdf = inputs_root / "lig.sdf"
    ligand_sdf.write_text("FAKE_SDF\n$$$$\n", encoding="utf-8")
    complex_file = inputs_root / "complex_components.json"
    complex_file.write_text(
        json.dumps([{"proteinChain": {"sequence": "MKTAYIAK", "count": 1}}, {"ligand": {"ligand_file": str(ligand_sdf), "count": 1}}]),
        encoding="utf-8",
    )
    params = {
        "complex_components": [
            {"type": "protein", "id": "A", "sequence": "MKTAYIAK"},
            {"type": "ligand", "id": "L", "smiles": "CCO"},
        ],
        "opendde_checkpoint": "opendde_v2",
        "opendde_use_msa": True,
        "opendde_distance_constraint_file": str(dist_file),
        "opendde_tfg_constraint_file": str(tfg_file),
        "opendde_complex_components_file": str(complex_file),
    }
    job, inv = _compile_opendde_job(
        remote_env, params, mode="complex", gpu_indices=[0], job_name="vast_complex", prepare_msa=True,
    )
    target = _make_target(provider="vast", backend="apptainer", gpu_count=1)

    prepared = remote_bundle.prepare_remote_bundle(
        job=job,
        target=target,
        command=list(inv.command),
        native_invocation=inv,
        attempt_id="10000000-0000-4000-8000-000000000009",
    )
    staged_names = {t.source.name for t in prepared.input_transfers}
    assert "dist_constraints.json" in staged_names
    assert "tfg_constraints.json" in staged_names
    assert "complex_components.json" in staged_names
    assert "prepared_opendde_msa" in staged_names
    assert "lig.sdf" in staged_names


# ---------------------------------------------------------------------------
# 2. Google Colab (udocker + COW) bundle closure & multi-GPU CP rejection
# ---------------------------------------------------------------------------


def test_colab_udocker_cow_single_gpu_opendde_bundle_closure(remote_env):
    params = {
        "sequence": "MKTAYIAKQRQ",
        "opendde_checkpoint": "opendde_v2",
        "opendde_use_msa": True,
        "opendde_msa_backend": "neurosnap_api",
        "opendde_cp_size": 1,
    }
    job, inv = _compile_opendde_job(remote_env, params, gpu_indices=[0], job_name="colab_1gpu", prepare_msa=True)
    target = _make_target(
        provider="colab",
        backend="udocker",
        gpu_count=1,
        shared_weights_mode="cow",
        remote_root="/content/bms-remote",
    )

    prepared = remote_bundle.prepare_remote_bundle(
        job=job,
        target=target,
        command=list(inv.command),
        native_invocation=inv,
        attempt_id="20000000-0000-4000-8000-000000000001",
    )
    env = prepared.envelope.environment
    assert env["BMS_CONTAINER_BACKEND"] == "udocker"
    assert env["BMS_SHARED_WEIGHTS_MODE"] == "cow"
    assert env["CUDA_VISIBLE_DEVICES"] == "0"
    assert env["BMS_OPENDDE_CONTAINER_PATH"].startswith("/content/bms-remote/cache/runtime-images/")
    target_resources = json.loads(env["BMS_TARGET_RESOURCES"])
    assert target_resources["scratch_estimates"]["private_weights_per_task_copy_upper_bound_bytes"] > 0

    cfg_transfer = next(t for t in prepared.input_transfers if t.source.name == "component-resources.config")
    cfg_text = cfg_transfer.source.read_text(encoding="utf-8")
    assert "apptainer.enabled = false" in cfg_text
    assert "singularity.enabled = true" in cfg_text
    assert "singularity.autoMounts = true" in cfg_text
    assert "singularity.ociAutoPull = false" in cfg_text
    assert "singularity.envWhitelist" in cfg_text
    assert "process.shell = ['/bin/bash', '-ue']" in cfg_text
    assert "opendde/checkpoint/opendde_v2.pt" in cfg_text
    assert "opendde_v1.pt" not in cfg_text
    assert "msa_local_db" not in cfg_text


def test_colab_udocker_without_cow_mode_is_rejected(remote_env):
    params = {"sequence": "MKTAYIAKQRQ", "opendde_use_msa": False}
    job, inv = _compile_opendde_job(remote_env, params, gpu_indices=[0], job_name="colab_nocow")
    target = _make_target(
        provider="colab",
        backend="udocker",
        gpu_count=1,
        shared_weights_mode=None,
        remote_root="/content/bms-remote",
    )
    with pytest.raises(remote_bundle.RemoteBundleError, match="shared-weight isolation"):
        remote_bundle.prepare_remote_bundle(
            job=job,
            target=target,
            command=list(inv.command),
            native_invocation=inv,
            attempt_id="20000000-0000-4000-8000-000000000002",
        )


def test_colab_single_gpu_rejects_multi_gpu_opendde_cp(remote_env):
    params = {
        "sequence": "MKTAYIAKQRQ",
        "opendde_use_msa": False,
        "opendde_cp_size": 2,
        "opendde_kernel_mode": "auto",
    }
    job, inv = _compile_opendde_job(remote_env, params, gpu_indices=[0], job_name="colab_cp2")
    colab_target = _make_target(
        provider="colab",
        backend="udocker",
        gpu_count=1,
        shared_weights_mode="cow",
        remote_root="/content/bms-remote",
    )
    # Reject when assigned only 1 GPU on 1-GPU Colab
    with pytest.raises(remote_targets.ExecutionTargetError, match=r"requires 2 GPU\(s\), exceeding target capacity \(1\)"):
        remote_targets.selected_plan_target_resources(
            colab_target, inv.execution_plan, gpu_ids=[0], scratch_bytes=0,
        )
    # Also reject if caller passes 2 gpu_ids against a 1-GPU Colab target
    with pytest.raises(remote_targets.ExecutionTargetError, match=r"exceeding target capacity \(1\)"):
        remote_targets.selected_plan_target_resources(
            colab_target, inv.execution_plan, gpu_ids=[0, 1], scratch_bytes=0,
        )
    # End-to-end prepare_remote_bundle rejects cleanly too
    with pytest.raises(remote_targets.ExecutionTargetError, match=r"exceeding target capacity \(1\)"):
        remote_bundle.prepare_remote_bundle(
            job=job,
            target=colab_target,
            command=list(inv.command),
            native_invocation=inv,
            attempt_id="20000000-0000-4000-8000-000000000003",
        )

    # Also reject when a 4-GPU Vast target only assigns 1 GPU to a cp_size=2 plan
    vast_4gpu = _make_target(provider="vast", backend="apptainer", gpu_count=4)
    with pytest.raises(remote_targets.ExecutionTargetError, match="exceeds assigned target devices"):
        remote_targets.selected_plan_target_resources(
            vast_4gpu, inv.execution_plan, gpu_ids=[0], scratch_bytes=0,
        )


def test_provider_inventory_gpu_counts_colab_vs_vast():
    colab_a100, _ = remote_colab._normalize_assignment({
        "endpoint": "m-s-abc123",
        "accelerator": "A100",
        "variant": "GPU",
    })
    assert colab_a100.gpu_count == 1
    assert colab_a100.provider == "colab"

    vast_4gpu = remote_vast._normalize({
        "id": 99123,
        "actual_status": "running",
        "num_gpus": 4,
        "gpu_name": "H100 SXM",
        "gpu_ram": 81920,
        "ssh_host": "ssh5.vast.ai",
        "ssh_port": 22022,
    })
    assert vast_4gpu.gpu_count == 4
    assert vast_4gpu.provider == "vast"


# ---------------------------------------------------------------------------
# 3. Contract enforcement: v2-only, templates, RNA MSA, local MSA, CM, CP
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_override,pattern", [
    ({"opendde_checkpoint": "opendde_v1"}, "v1"),
    ({"opendde_checkpoint": "opendde_v1.pt"}, "v1"),
    ({"opendde_layernorm_type": "bogus"}, "opendde_layernorm_type"),
    ({"opendde_use_rna_msa": True}, "RNA MSA"),
    ({"opendde_msa_backend": "local"}, "local MSA"),
    ({"msa_provider": "local"}, "local MSA"),
    ({"opendde_cp_size": 0}, "between 1 and 8"),
    ({"opendde_cp_size": 9}, "between 1 and 8"),
    ({"opendde_cp_size": True}, "Invalid opendde_cp_size"),
    ({"opendde_cp_size": 2, "opendde_kernel_mode": "0"}, "OPENDDE_KERNEL != 0"),
])
def test_validate_remote_opendde_contract_rejections(bad_override: dict, pattern: str):
    job = SimpleNamespace(model_id="opendde", mode="predict")
    params = {"pred_method": "opendde", "opendde_use_msa": False, **bad_override}
    with pytest.raises(remote_bundle.RemoteBundleError, match=pattern):
        remote_bundle._validate_remote_opendde_contract(job, params, None)


def test_validate_remote_opendde_contract_allows_supplied_templates_rna_msa_and_fast_layernorm(tmp_path: Path):
    job = SimpleNamespace(model_id="opendde", mode="complex")
    remote_bundle._validate_remote_opendde_contract(
        job,
        {
            "pred_method": "opendde",
            "opendde_use_msa": True,
            "opendde_msa_backend": "colabfold_api",
            "opendde_use_template": True,
            "opendde_use_rna_msa": True,
            "opendde_layernorm_type": "fast_layernorm",
            "opendde_prepared_msa_dir": str(tmp_path),
        },
        None,
    )


def test_validate_remote_opendde_contract_rejects_v1_plan_dependency():
    job = SimpleNamespace(model_id="opendde", mode="predict")
    fake_plan = SimpleNamespace(
        metadata=SimpleNamespace(static_components=(), dynamic_templates=(), external_services=()),
        dependencies=(SimpleNamespace(relative_path="opendde/checkpoint/opendde_v1.pt"),),
    )
    with pytest.raises(remote_bundle.RemoteBundleError, match="v1"):
        remote_bundle._validate_remote_opendde_contract(
            job, {"pred_method": "opendde", "opendde_use_msa": False}, fake_plan,
        )


def test_validate_remote_opendde_contract_cm_and_generated_msa(tmp_path: Path):
    cm_path = tmp_path / "cm_request.json"
    cm_job = SimpleNamespace(model_id="conformational_mapping", mode="ensemble")
    cm_plan = SimpleNamespace(
        metadata=SimpleNamespace(
            static_components=(SimpleNamespace(authority="modules/conformational_mapping_opendde.nf:CanonicalOpenDDEEnsemble", component_key="CanonicalOpenDDEEnsemble"),),
            dynamic_templates=(),
            external_services=(),
        ),
        dependencies=(SimpleNamespace(relative_path="opendde/checkpoint/opendde_v2.pt"),),
    )
    # Valid CM opendde_v2_ensemble passes WITHOUT opendde_prepared_msa_dir
    cm_path.write_text(json.dumps({
        "backend": "opendde_v2_ensemble",
        "opendde": {"checkpoint": "opendde_v2", "cp_size": 2, "kernel_mode": "auto"},
        "feature_policy": {"templates_enabled": False, "rna_msa_enabled": False, "msa_provider": "neurosnap"},
    }), encoding="utf-8")
    remote_bundle._validate_remote_opendde_contract(cm_job, {"cm_request_path": str(cm_path)}, cm_plan)

    # CM with v1 checkpoint rejected
    cm_path.write_text(json.dumps({
        "backend": "opendde_v2_ensemble",
        "opendde": {"checkpoint": "opendde_v1", "cp_size": 1},
    }), encoding="utf-8")
    with pytest.raises(remote_bundle.RemoteBundleError, match="v1"):
        remote_bundle._validate_remote_opendde_contract(cm_job, {"cm_request_path": str(cm_path)}, cm_plan)

    # CM with templates_enabled rejected
    cm_path.write_text(json.dumps({
        "backend": "opendde_v2_ensemble",
        "opendde": {"checkpoint": "opendde_v2", "cp_size": 1},
        "feature_policy": {"templates_enabled": True},
    }), encoding="utf-8")
    with pytest.raises(remote_bundle.RemoteBundleError, match="template"):
        remote_bundle._validate_remote_opendde_contract(cm_job, {"cm_request_path": str(cm_path)}, cm_plan)

    # CM with cp_size=2 and kernel_mode=0 rejected
    cm_path.write_text(json.dumps({
        "backend": "opendde_v2_ensemble",
        "opendde": {"checkpoint": "opendde_v2", "cp_size": 2, "kernel_mode": "0"},
    }), encoding="utf-8")
    with pytest.raises(remote_bundle.RemoteBundleError, match="OPENDDE_KERNEL != 0"):
        remote_bundle._validate_remote_opendde_contract(cm_job, {"cm_request_path": str(cm_path)}, cm_plan)

    # Generated-MSA validator plan allows neurosnap provider and rejects local provider
    val_job = SimpleNamespace(model_id="antibody_denovo", mode="antibody_denovo_pipeline")
    gen_svc_ok = ExternalServiceIntent(
        "opendde:generated_msa", "neurosnap_api", "test", b"{}", (), (), "planned_from_generated_candidates",
    )
    val_plan_ok = SimpleNamespace(
        metadata=SimpleNamespace(
            static_components=(SimpleNamespace(authority="modules/antibody_batch.nf:BatchOpenDDEValidation", component_key="BatchOpenDDEValidation"),),
            dynamic_templates=(),
            external_services=(gen_svc_ok,),
        ),
        dependencies=(SimpleNamespace(relative_path="opendde.sif"),),
    )
    remote_bundle._validate_remote_opendde_contract(val_job, {"msa_provider": "neurosnap"}, val_plan_ok)

    gen_svc_local = ExternalServiceIntent(
        "opendde:generated_msa", "local", "test", b"{}", (), (), "planned_from_generated_candidates",
    )
    val_plan_local = SimpleNamespace(
        metadata=SimpleNamespace(
            static_components=(SimpleNamespace(authority="modules/antibody_batch.nf:BatchOpenDDEValidation", component_key="BatchOpenDDEValidation"),),
            dynamic_templates=(),
            external_services=(gen_svc_local,),
        ),
        dependencies=(SimpleNamespace(relative_path="opendde.sif"),),
    )
    with pytest.raises(remote_bundle.RemoteBundleError, match="local MSA"):
        remote_bundle._validate_remote_opendde_contract(val_job, {}, val_plan_local)


def test_prepared_msa_sha256_mismatch_is_rejected(remote_env):
    params = {
        "sequence": "MKTAYIAKQRQ",
        "opendde_use_msa": True,
    }
    job, inv = _compile_opendde_job(remote_env, params, gpu_indices=[0], job_name="tampered", prepare_msa=True)
    # Tamper msa-inputs.json on disk after compilation so bundle digest check fails closed
    manifest_path = Path(job.params["opendde_prepared_msa_dir"]) / "msa-inputs.json"
    manifest_path.write_bytes(manifest_path.read_bytes() + b" ")
    target = _make_target(provider="vast", backend="apptainer", gpu_count=1)
    with pytest.raises(remote_bundle.RemoteBundleError, match="digest mismatch"):
        remote_bundle.prepare_remote_bundle(
            job=job,
            target=target,
            command=list(inv.command),
            native_invocation=inv,
            attempt_id="30000000-0000-4000-8000-000000000001",
        )


# ---------------------------------------------------------------------------
# 4. HF asset preloading, managed inventory, and weights archive layout
# ---------------------------------------------------------------------------


def test_independent_plan_and_managed_inventory_for_opendde_v2_only(remote_env, monkeypatch):
    monkeypatch.setattr(remote_cache, "image_reference", lambda name, root, params=None: (root / name, None))
    selection = ProvisionSelection(kind="model", model_id="opendde")
    entries = remote_cache.independent_plan(selection, publication={})
    dests = {e.remote_destination for e in entries}

    assert "containers/opendde.sif" in dests
    assert "weights/opendde/checkpoint/opendde_v2.pt" in dests
    assert "weights/opendde/checkpoint/opendde_v2_co.pt" in dests
    assert "weights/opendde/common/components.cif" in dests
    assert "weights/opendde/common/components.cif.rdkit_mol.pkl" in dests
    assert "weights/opendde/common/obsolete_to_successor.json" in dests
    assert "weights/opendde/common/release_date_cache.json" in dests
    assert not any("opendde_v1" in d for d in dests)
    assert not any("msa_local_db" in d for d in dests)

    manifest = managed_inventory.manifest_for(selection, entries, (remote_env.rev, remote_env.tree))
    names = {a["name"] for a in manifest["artifacts"]}
    assert "containers/opendde.sif" in names
    assert "weights/opendde/checkpoint/opendde_v2.pt" in names
    assert "weights/opendde/checkpoint/opendde_v2_co.pt" in names
    assert not any("opendde_v1" in n for n in names)


def test_hf_assets_prepare_sources_and_named_index_for_opendde(tmp_path: Path, monkeypatch):
    token_file = tmp_path / "hf_token"
    token_file.write_text("hf_testtoken1234567890\n", encoding="utf-8")
    os.chmod(token_file, 0o600)
    monkeypatch.setenv("BMS_HF_ASSET_BUCKET", "org/bms-private-assets")
    monkeypatch.setenv("BMS_HF_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("BMS_HF_ASSET_ALLOW_PUBLISH", "1")
    monkeypatch.setenv("BMS_HF_ASSET_MAX_BYTES", str(10**11))

    sif_file = tmp_path / "opendde.sif"
    ckpt_file = tmp_path / "opendde_v2.pt"
    co_file = tmp_path / "opendde_v2_co.pt"
    common_file = tmp_path / "components.cif"
    for p in (sif_file, ckpt_file, co_file, common_file):
        p.write_bytes(b"x")

    # Logical sizes: SIF & checkpoints >= 8 MiB travel via HF; small common file stays below floor
    big = hf_assets.MIN_BYTES + 1024
    sha_sif = "1" * 64
    sha_v2 = "2" * 64
    sha_co = "3" * 64
    sha_common = "4" * 64
    entries = [
        SimpleNamespace(role="image", sha256=sha_sif, size_bytes=big, source=sif_file),
        SimpleNamespace(role="weights", sha256=sha_v2, size_bytes=big, source=ckpt_file),
        SimpleNamespace(role="weights", sha256=sha_co, size_bytes=big, source=co_file),
        SimpleNamespace(role="weights", sha256=sha_common, size_bytes=512, source=common_file),
    ]
    invoked = []

    async def fake_invoke(req, *, check_fence, timeout=3600):
        invoked.append(req)
        return {
            "url": f"https://cdn-lfs.hf.co/repos/{req['role']}/{req['sha256']}",
            "expires_at": 4102444800,
        }

    monkeypatch.setattr(hf_assets, "_invoke", fake_invoke)
    monkeypatch.setattr(hf_assets, "_validate_source", lambda src: src)

    async def _noop():
        return None

    prepared = asyncio.run(hf_assets.prepare_sources(entries, check_fence=_noop))
    assert (True, sha_sif) in prepared
    assert (False, sha_v2) in prepared
    assert (False, sha_co) in prepared
    assert (False, sha_common) not in prepared
    assert [req["role"] for req in invoked] == ["image", "weights", "weights"]

    # Verify named weights publication index resolution for weights/opendde
    index = {
        "schema": hf_assets.NAMED_INDEX_SCHEMA,
        "archive": {"sha256": "a" * 64, "size_bytes": big},
        "dependencies": ["weights/opendde"],
        "artifacts": [
            {"name": "weights/opendde/checkpoint/opendde_v2.pt", "sha256": sha_v2, "size_bytes": big, "mode": 0o444},
            {"name": "weights/opendde/checkpoint/opendde_v2_co.pt", "sha256": sha_co, "size_bytes": big, "mode": 0o444},
            {"name": "weights/opendde/common/components.cif", "sha256": sha_common, "size_bytes": 512, "mode": 0o444},
        ],
    }
    rows = hf_assets.published_asset_rows("weights/opendde", index=index)
    assert rows is not None and len(rows) == 3


# ---------------------------------------------------------------------------
# 5. component_adapter.py, workflow_contract.py, nextflow.config & stats guard
# ---------------------------------------------------------------------------


def test_component_adapter_opendde_apptainer_and_udocker_multi_gpu(tmp_path: Path):
    plan = {
        "metadata": {
            "static_components": [
                {
                    "component_key": "OpenDDEPredict",
                    "authority": "modules/opendde.nf:OpenDDEPredict",
                    "selection_json": {"native_process": "OpenDDEPredict", "labels": ["OpenDDE", "gpu"]},
                    "resources_json": {
                        "cpus": {"value": 8},
                        "memory": {"value": "32 GB"},
                        "gpu": {"count": 2, "minimum_gpu_memory_mb": 12000},
                    },
                    "dependency_ids": ["w:v2", "w:ccd"],
                }
            ],
            "dynamic_templates": [],
            "dependencies": [
                {"logical_id": "w:v2", "kind": "weights", "relative_path": "opendde/checkpoint/opendde_v2.pt"},
                {"logical_id": "w:ccd", "kind": "weights", "relative_path": "opendde/common/components.cif"},
            ],
        }
    }
    resources_2gpu = {
        "required": {"cpus": 8, "memory_bytes": 32 * 1024**3, "scratch_bytes": 0},
        "compute": {"cpus": 8, "memory_bytes": 32 * 1024**3},
        "coordinator_overlap": {"cpus": 0, "memory_bytes": 0},
        "gpu_ids": [1, 3],
        "components": [{"component_key": "OpenDDEPredict", "gpu_count": 2}],
    }
    cfg_app = native_resource_config(
        plan, resources_2gpu, str(tmp_path / "compute.lock"), REPO_ROOT,
        container_runtime={"backend": "apptainer", "executable": "apptainer"},
    )
    assert "withName: 'OpenDDEPredict'" in cfg_app
    assert "maxForks = 1" in cfg_app
    assert "ext.gpu_ids = '1,3'" in cfg_app
    assert "singularity.enabled = true" not in cfg_app
    assert "opendde/checkpoint/opendde_v2.pt" in cfg_app

    # Reject fewer gpu_ids than required cp_size
    with pytest.raises(ValueError, match="fewer gpu_ids"):
        native_resource_config(
            plan, {**resources_2gpu, "gpu_ids": [0]}, str(tmp_path / "compute.lock"), REPO_ROOT,
        )

    # udocker single-GPU translation
    plan_1gpu = json.loads(json.dumps(plan))
    plan_1gpu["metadata"]["static_components"][0]["resources_json"]["gpu"]["count"] = 1
    resources_1gpu = {
        **resources_2gpu,
        "gpu_ids": [0],
        "components": [{"component_key": "OpenDDEPredict", "gpu_count": 1}],
    }
    cfg_ud = native_resource_config(
        plan_1gpu, resources_1gpu, str(tmp_path / "compute.lock"), REPO_ROOT,
        bind_paths=[tmp_path / "attempt"],
        container_runtime={"backend": "udocker", "executable": "/opt/bms/bin/bms-container"},
    )
    assert "apptainer.enabled = false" in cfg_ud
    assert "singularity.enabled = true" in cfg_ud
    assert "singularity.runOptions" in cfg_ud
    assert "ext.gpu_ids" not in cfg_ud
    assert "maxForks = 1" not in cfg_ud


def test_workflow_contract_registers_opendde_adapter():
    adapter = workflow_contract.get_workflow_adapter("opendde", "predict")
    assert adapter.name == "opendde"
    staged_keys = {d.param_key for d in adapter.staged_inputs}
    assert {
        "opendde_prepared_msa_dir",
        "complex_json_path",
        "opendde_complex_components_file",
        "opendde_distance_constraint_file",
        "opendde_tfg_constraint_file",
    }.issubset(staged_keys)
    binding_keys = {b.key for b in adapter.derived_bindings}
    assert {"BMS_OPENDDE_CONTAINER_PATH", "BMS_OPENDDE_GPU_IDS"}.issubset(binding_keys)


def test_nextflow_config_opendde_multi_gpu_and_no_local_msa_db():
    cfg = (REPO_ROOT / "nextflow.config").read_text(encoding="utf-8")
    assert "def resolveOpenDDEGpuIds(" in cfg
    assert "opendde_container_path = System.getenv('BMS_OPENDDE_CONTAINER_PATH') ?: null" in cfg
    assert "opendde_gpu_ids = System.getenv('BMS_OPENDDE_GPU_IDS') ?: null" in cfg
    assert "opendde_use_template = false" in cfg
    assert "opendde_use_rna_msa = false" in cfg
    assert "opendde_cp_size = 1" in cfg

    m = re.search(r"withLabel:\s*OpenDDE\s*\{(.*?)\n    \}", cfg, re.S)
    assert m is not None
    block = m.group(1)
    assert 'weightBind(params.opendde_weights, "/opendde_weights")' in block
    assert "ext.gpu_ids = { resolveOpenDDEGpuIds(" in block
    assert "gpuPrefix(gpuIds)" in block
    assert "msa_local_db" not in block

    m_cm = re.search(r"withName:\s*CanonicalOpenDDEEnsemble\s*\{(.*?)\n    \}", cfg, re.S)
    assert m_cm is not None
    assert "resolveOpenDDEGpuIds(" in m_cm.group(1)


def test_docs_and_stats_centralization_guard():
    doc_path = REPO_ROOT / "docs" / "OpenDDE_v2_Integration.md"
    assert doc_path.is_file()
    doc = doc_path.read_text(encoding="utf-8")
    for needle in (
        "opendde_v2.pt",
        "opendde_v2_co.pt",
        "OpenDDE-v2 Community License",
        "Apache-2.0",
        "BMS_SHARED_WEIGHTS_MODE=cow",
        "torchrun",
        "stats_toolkit.py",
        "_stats_toolkit_rpc",
    ):
        assert needle in doc

    # Worker inference script and remote-execution modules must never bypass stats toolkit
    for rel in (
        "scripts/run_opendde_inference.py",
        "scripts/lib/component_adapter.py",
        "platform/api/services/remote_execution/bundle.py",
        "platform/api/services/remote_execution/targets.py",
    ):
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "_stats_toolkit_rpc" not in src
        assert "scipy.stats" not in src
        assert "statsmodels" not in src
