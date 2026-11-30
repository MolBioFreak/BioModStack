"""Regression tests for Colab hardening Lane 3: runtime, udocker, Nextflow sizing, and bootstrap."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
API = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Issue 1: bms_container.py remapped :ro .sif 0-byte stub bug
# ---------------------------------------------------------------------------

def test_execute_remapped_ro_sif_binds_real_file_not_zero_byte_stub(tmp_path, monkeypatch):
    from tools import bms_container as driver

    store = tmp_path / "store"
    payload = b"DORADO-MD-CANONICAL-SIF-BYTES" * 128
    digest = hashlib.sha256(payload).hexdigest()
    obj_dir = store / "objects" / "sha256" / digest
    obj_dir.mkdir(parents=True)
    sif = obj_dir / "runtime.sif"
    sif.write_bytes(payload)
    sif.chmod(0o400)
    obj_dir.chmod(0o500)

    rootfs = tmp_path / "private/rootfs"
    rootfs.mkdir(parents=True)
    launcher = tmp_path / "udocker"
    launcher.write_text("#!/bin/sh\nexit 0\n")
    launcher.chmod(0o755)

    monkeypatch.setenv("BMS_RUNTIME_IMAGE_STORE", str(store))
    monkeypatch.setenv("BMS_CONTAINER_WORK_ROOT", str(tmp_path / "work"))
    monkeypatch.setenv("BMS_UDOCKER", str(launcher))
    monkeypatch.delenv("BMS_SHARED_WEIGHTS_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)

    @contextmanager
    def fake_view(*args, shared_files=None):
        yield {"rootfs": rootfs, "image_fd": 0}

    monkeypatch.setattr(driver.views, "private_image_view", fake_view)
    monkeypatch.setattr(driver, "host_system_bindings", lambda _: [])

    captured_commands: list[list[str]] = []

    def fake_run_owned(command, environment, pass_fds, identity):
        captured_commands.append(list(command))
        return 0

    monkeypatch.setattr(driver, "run_owned", fake_run_owned)

    try:
        invocation = driver.Invocation(
            str(sif),
            ["sha256sum", "/runtime/dorado.sif", "/opt/bms-md-engine-runtime.sif"],
            binds=[
                (str(sif), "/runtime/dorado.sif", "ro"),
                (str(sif), "/opt/bms-md-engine-runtime.sif", "ro"),
            ],
        )
        assert driver.execute(invocation, {}) == 0
        assert len(captured_commands) == 1
        volumes = [
            token.removeprefix("--volume=")
            for token in captured_commands[0]
            if token.startswith("--volume=")
        ]
        by_guest = {entry.rsplit(":", 1)[1]: entry.rsplit(":", 1)[0] for entry in volumes}
        assert by_guest["/runtime/dorado.sif"] == str(sif)
        assert by_guest["/opt/bms-md-engine-runtime.sif"] == str(sif)
        assert Path(by_guest["/runtime/dorado.sif"]).stat().st_size == len(payload)
        assert hashlib.sha256(Path(by_guest["/runtime/dorado.sif"]).read_bytes()).hexdigest() == digest
        # Must NOT bind any 0-byte stub to either target.
        for entry in volumes:
            host, guest = entry.rsplit(":", 1)
            if guest in ("/runtime/dorado.sif", "/opt/bms-md-engine-runtime.sif"):
                assert host == str(sif)

        # Verify through the real pinned PRoot binary that the guest sees the real bytes + SHA-256.
        proot = ROOT / "containers/transport/proot/proot-x86_64-4_8_0"
        proot_cmd = [str(proot), "-0", "-r", "/"]
        for entry in volumes:
            host, guest = entry.rsplit(":", 1)
            if guest in ("/runtime/dorado.sif", "/opt/bms-md-engine-runtime.sif", str(sif)):
                proot_cmd.extend(["-b", f"{host}:{guest}"])
        script = (
            "import hashlib, pathlib\n"
            "for p in ('/runtime/dorado.sif', '/opt/bms-md-engine-runtime.sif'):\n"
            "    data = pathlib.Path(p).read_bytes()\n"
            "    print(p, len(data), hashlib.sha256(data).hexdigest())\n"
        )
        proot_res = subprocess.run(
            [*proot_cmd, sys.executable, "-B", "-c", script],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proot_res.returncode == 0, proot_res.stderr
        assert proot_res.stdout.strip().splitlines() == [
            f"/runtime/dorado.sif {len(payload)} {digest}",
            f"/opt/bms-md-engine-runtime.sif {len(payload)} {digest}",
        ]
    finally:
        obj_dir.chmod(0o755)
        sif.chmod(0o644)


# ---------------------------------------------------------------------------
# Issue 2: wf-clone-validation .img Catch-22 under udocker
# ---------------------------------------------------------------------------

def test_managed_img_accepted_under_bms_container_dir_and_managed_runtime_root(tmp_path, monkeypatch):
    from tools import bms_container as driver

    store = tmp_path / "store"
    store.mkdir()
    img_bytes = b"WF-CLONE-VALIDATION-IMG-BYTES"
    digest = hashlib.sha256(img_bytes).hexdigest()

    # 1. Under BMS_CONTAINER_DIR/ngs/wf-clone-validation/<version>/images/*.img
    container_dir = tmp_path / "containers"
    img_a = container_dir / "ngs/wf-clone-validation/v1.8.4-bms.3/images/plannotate.img"
    img_a.parent.mkdir(parents=True)
    img_a.write_bytes(img_bytes)
    img_a.chmod(0o444)

    monkeypatch.delenv("BMS_REMOTE_ROOT", raising=False)
    monkeypatch.delenv("BMS_MANAGED_RUNTIME_ROOT", raising=False)
    monkeypatch.setenv("BMS_CONTAINER_DIR", str(container_dir))
    assert driver.canonical_image(str(img_a), store) == (img_a, digest)

    # 2. Under BMS_MANAGED_RUNTIME_ROOT/containers/ngs/wf-clone-validation/images/*.img
    managed_root = tmp_path / "managed-runtime"
    img_b = managed_root / "containers/ngs/wf-clone-validation/images/wf-common.img"
    img_b.parent.mkdir(parents=True)
    img_b.write_bytes(img_bytes)
    img_b.chmod(0o444)

    monkeypatch.delenv("BMS_CONTAINER_DIR", raising=False)
    monkeypatch.setenv("BMS_MANAGED_RUNTIME_ROOT", str(managed_root))
    assert driver.canonical_image(str(img_b), store) == (img_b, digest)

    # 3. Ancestor symlink inside managed root is rejected.
    real_dir = tmp_path / "real-images"
    real_dir.mkdir()
    real_img = real_dir / "evil.img"
    real_img.write_bytes(img_bytes)
    real_img.chmod(0o444)
    linked_root = tmp_path / "managed-symlink"
    linked_parent = linked_root / "containers/ngs/wf-clone-validation"
    linked_parent.mkdir(parents=True)
    (linked_parent / "images").symlink_to(real_dir)
    monkeypatch.setenv("BMS_MANAGED_RUNTIME_ROOT", str(linked_root))
    with pytest.raises(ValueError, match="symlink"):
        driver.canonical_image(str(linked_parent / "images/evil.img"), store)


# ---------------------------------------------------------------------------
# Issue 3: hardcoded apptainer & --containall incompatibilities
# ---------------------------------------------------------------------------

def test_frustratometer_and_ligandmpnn_modules_respect_container_executable_env():
    frustra = (ROOT / "modules/frustratometer.nf").read_text(encoding="utf-8")
    # Both RunPyTorchFrustratometer and RunPyTorchFrustratometerCandidate must check BMS_CONTAINER_EXECUTABLE.
    candidate_section = frustra.split("process RunPyTorchFrustratometerCandidate", 1)[1]
    assert "System.getenv('BMS_CONTAINER_EXECUTABLE') ?: System.getenv('BMS_APPTAINER_BIN') ?: 'apptainer'" in candidate_section

    ligandmpnn = (ROOT / "modules/ligandmpnn_interface_context.nf").read_text(encoding="utf-8")
    assert "System.getenv('BMS_SELECTED_IMAGE_FOUNDRY_SIF')" in ligandmpnn
    assert "System.getenv('BMS_CONTAINER_EXECUTABLE')" in ligandmpnn
    assert "\n    apptainer exec " not in ligandmpnn


def test_molecular_geometry_runtime_command_parses_cleanly_under_bms_container(tmp_path, monkeypatch):
    from services import molecular_geometry as mg
    from tools import bms_container as driver

    bundle_dir = tmp_path / "geometry-bundle"
    bundle_dir.mkdir()
    wrapper = bundle_dir / "amber-fd-helix"
    wrapper.write_bytes(b"wrapper-binary")
    wrapper_sha = hashlib.sha256(wrapper.read_bytes()).hexdigest()
    receipt = {
        "image_sha256": mg.IMAGE_SHA,
        "library_sha256": mg.LIB_SHA,
        "native_object_sha256": mg.OBJECT_SHA,
        "source_archive_sha256": mg.SOURCE_SHA,
        "wrapper_sha256": wrapper_sha,
    }
    (bundle_dir / "receipt.json").write_text(json.dumps(receipt))

    fake_image = tmp_path / "md-preparation-v1.sif"
    fake_image.write_bytes(b"sif-bytes")
    bms_bin = tmp_path / "bms-container"
    bms_bin.write_text("#!/bin/sh\n")

    monkeypatch.setenv("BMS_MOLECULAR_GEOMETRY_BUNDLE", str(bundle_dir))
    monkeypatch.setenv("BMS_SELECTED_IMAGE_MD_PREPARATION_V1_SIF", str(fake_image))
    monkeypatch.setenv("BMS_CONTAINER_BACKEND", "udocker")
    monkeypatch.setenv("BMS_CONTAINER_EXECUTABLE", str(bms_bin))
    monkeypatch.setattr(mg, "file_hash", lambda p: mg.IMAGE_SHA if p == fake_image.resolve() else wrapper_sha)

    command, _, _ = mg._runtime()
    assert command[0] == str(bms_bin)
    assert command[1] == "exec"
    parsed = driver.parse_exec(command[2:])
    assert parsed.contain is True
    assert parsed.cleanenv is True
    assert parsed.no_home is True
    assert parsed.image == str(fake_image.resolve())
    assert parsed.command == ["/bms-geometry/amber-fd-helix"]
    assert parsed.binds == [(str(bundle_dir.resolve()), "/bms-geometry", "ro")]


def test_containall_execute_skips_host_cwd_automount_and_uses_root_workdir(tmp_path, monkeypatch):
    from tools import bms_container as driver

    rootfs = tmp_path / "private/rootfs"
    rootfs.mkdir(parents=True)
    launcher = tmp_path / "udocker"
    launcher.write_text("#!/bin/sh\nexit 0\n")
    launcher.chmod(0o755)
    bind_dir = tmp_path / "bundle"
    bind_dir.mkdir()
    (bind_dir / "tool").write_text("ok")

    host_cwd = tmp_path / "host-cwd"
    host_cwd.mkdir()
    monkeypatch.chdir(host_cwd)
    monkeypatch.setenv("BMS_RUNTIME_IMAGE_STORE", str(tmp_path / "store"))
    monkeypatch.setenv("BMS_CONTAINER_WORK_ROOT", str(tmp_path / "work"))
    monkeypatch.setenv("BMS_UDOCKER", str(launcher))
    monkeypatch.delenv("BMS_SHARED_WEIGHTS_ROOT", raising=False)
    monkeypatch.setattr(driver, "canonical_image", lambda *_: (tmp_path / "image", "a" * 64))

    @contextmanager
    def fake_view(*args, shared_files=None):
        yield {"rootfs": rootfs, "image_fd": 0}

    monkeypatch.setattr(driver.views, "private_image_view", fake_view)
    monkeypatch.setattr(driver, "host_system_bindings", lambda _: [])

    commands: list[list[str]] = []
    monkeypatch.setattr(driver, "run_owned", lambda cmd, *_: (commands.append(list(cmd)), 0)[1])

    inv = driver.parse_exec(["--cleanenv", "--containall", "--bind", f"{bind_dir}:/bms-geometry:ro", "/img.sif", "/bms-geometry/tool"])
    assert driver.execute(inv, {}) == 0
    cmd = commands[0]
    assert "--workdir=/" in cmd
    assert "--hostenv" not in cmd
    assert not any(tok.endswith(":" + str(host_cwd)) for tok in cmd if tok.startswith("--volume="))


# ---------------------------------------------------------------------------
# Issue 4: component-root.log dev-sync blocker
# ---------------------------------------------------------------------------

def test_component_root_log_written_inside_job_output_dir_never_git_checkout(tmp_path, monkeypatch):
    from scripts.lib import component_adapter as adapter

    fake_repo = tmp_path / "repo-checkout"
    fake_repo.mkdir()
    (fake_repo / ".git").mkdir()

    output_dir = tmp_path / "job-output"
    output_dir.mkdir()
    work_meta = tmp_path / "component-work"
    work_meta.mkdir()

    context_path = work_meta / "context.json"
    context = {
        "ledger_path": str(work_meta / "ledger.sqlite"),
        "artifact_root": str(output_dir),
        "attempt_id": "local-attempt-1",
        "root_job_id": "job-local-1",
        "target_id": "local",
        "lease_id": "local:job-local-1",
        "working_directory": str(fake_repo),
        "root_command": [sys.executable, "-c", "print('hello from local component root')"],
        "parent": {
            "id": "job-local-1",
            "model_id": "fixture",
            "mode": "fixture",
            "params": {},
            "output_dir": str(output_dir),
        },
    }
    context_path.write_text(json.dumps(context))
    monkeypatch.setattr(adapter, "resource_bound_command", lambda command, *_args: list(command))
    monkeypatch.setenv("BMS_COMPONENT_CONTEXT", str(context_path))
    monkeypatch.setenv("APPTAINERENV_BMS_COMPONENT_CONTEXT", str(context_path))

    assert adapter.run_component_workflow(context_path) == 0
    assert not (fake_repo / "component-root.log").exists()
    assert not (fake_repo / "components").exists()
    log_file = output_dir / "component-root.log"
    assert log_file.is_file()
    assert "hello from local component root" in log_file.read_text()

    # Remote isolated per-attempt working directory (non-git) keeps work/component-root.log
    # so bms_remote_worker.py & bms_remote_log_reader.py continue to find it.
    remote_work = tmp_path / "remote-attempt/materialized/source"
    remote_work.mkdir(parents=True)
    remote_out = tmp_path / "remote-attempt/results"
    remote_out.mkdir(parents=True)
    remote_ctx_path = tmp_path / "remote-attempt/context.json"
    remote_ctx = {
        "ledger_path": str(tmp_path / "remote-attempt/ledger.sqlite"),
        "artifact_root": str(remote_out),
        "attempt_id": "remote-attempt-1",
        "root_job_id": "job-remote-1",
        "target_id": "colab:m-s-123",
        "lease_id": "lease-1",
        "working_directory": str(remote_work),
        "root_command": [sys.executable, "-c", "print('hello from remote component root')"],
        "parent": {"id": "job-remote-1", "model_id": "fixture", "mode": "fixture", "params": {}, "output_dir": str(remote_out)},
    }
    remote_ctx_path.write_text(json.dumps(remote_ctx))
    assert adapter.run_component_workflow(remote_ctx_path) == 0
    assert (remote_work / "component-root.log").is_file()
    assert "hello from remote component root" in (remote_work / "component-root.log").read_text()


def test_local_component_launch_command_sets_root_log_path_in_output_dir(tmp_path, monkeypatch):
    from component_runtime import SourceIdentity
    from services import nextflow

    out_dir = tmp_path / "results/job-1"
    out_dir.mkdir(parents=True)
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    monkeypatch.setattr(SourceIdentity, "from_checkout", lambda *_: SourceIdentity("a" * 40, "b" * 40))
    job = SimpleNamespace(
        id="job-1",
        root_job_id=None,
        model_id="protenix",
        mode="predict",
        params={"sequence": "AAAA", "protenix_use_msa": False, "msa_provider": "colabfold_api", "run_frustratometer": True, "gpu_id": 0},
        output_dir=str(out_dir),
        child_output_dir=None,
        assigned_gpu=0,
        provenance={},
        status="running",
    )
    invocation = nextflow.compile_job_nextflow_invocation(job, dict(job.params), str(out_dir))
    env = {"BMS_WORK": str(work_dir)}
    nextflow._component_launch_command(invocation, job, list(invocation.command), env, attempt=1, output_dir=str(out_dir))
    ctx = json.loads(Path(env["BMS_COMPONENT_CONTEXT"]).read_text())
    assert ctx["root_log_path"] == str(out_dir / "component-root.log")


# ---------------------------------------------------------------------------
# Issue 5: Multi-tier Colab sizing, nextflow.config closures, module clamps
# ---------------------------------------------------------------------------

def test_bundle_adapts_resources_across_colab_tiers_and_preserves_unknown_targets(monkeypatch):
    from services.remote_execution import bundle

    GIB = 1024 ** 3
    base_resources = {
        "schema": "bms.selected-plan-target-resources.v1",
        "execution_target_id": "colab:test",
        "policy": "vram_packing",
        "required": {"cpus": 4, "memory_bytes": 12 * GIB, "scratch_bytes": 100},
        "gpu_ids": [0],
        "components": [],
        "compute": {"cpus": 4, "memory_bytes": 12 * GIB},
        "coordinator_overlap": {"cpus": 0, "memory_bytes": 0},
        "minimum_gpu_memory_mb": 0,
        "admission_required": True,
    }
    base_plan = {
        "metadata": {
            "static_components": [
                {
                    "authority": "modules/experimental/molecular_dynamics/gromacs_replica.nf:MD_GROMACS_REPLICA",
                    "resources_json": {
                        "cpus": {"value": 8, "parameter": "md_config.execution.ntmpi * md_config.execution.ntomp"},
                        "memory": {"value": "16 GB"},
                    },
                }
            ]
        }
    }
    base_cmd = ["/opt/bms/nextflow", "run", "/opt/bms/main.nf", "-profile", "esmfold2,workstation_ryzen7960x"]

    # 1. Unknown/minimal target -> untouched!
    minimal_target = SimpleNamespace(id="vast:minimal", remote_root="/opt/bms")
    r0, p0, c0 = bundle._adapt_remote_target_resources(
        minimal_target, base_resources, base_plan, list(base_cmd),
        is_nextflow_command=True, original_command=list(base_cmd),
    )
    assert r0 == base_resources
    assert c0 == base_cmd

    # 2. Standard Colab T4 (2 vCPU, 12.7 GB RAM, 2.0 GiB used -> ~9 GiB safe cap) via live telemetry
    t4_std = SimpleNamespace(id="colab:t4-std", provider="colab", remote_root="/opt/bms", capabilities={"accelerator": "T4", "machine_shape": "standard", "gpu_count": 1})
    from services.remote_execution import telemetry as tel_mod
    monkeypatch.setattr(
        tel_mod.remote_telemetry,
        "read",
        lambda target, include_history=False: (
            {
                "available": True,
                "cpu": {"allocated_cores": 2},
                "ram": {"limit_bytes": int(12.7 * GIB), "used_bytes": 2 * GIB},
            }
            if target is t4_std
            else {"available": False}
        ),
    )
    r_t4, p_t4, c_t4 = bundle._adapt_remote_target_resources(
        t4_std, base_resources, base_plan, list(base_cmd),
        is_nextflow_command=True, original_command=list(base_cmd),
    )
    assert r_t4["required"]["cpus"] == 2
    assert r_t4["compute"]["cpus"] == 2
    assert r_t4["required"]["memory_bytes"] == 9 * GIB
    assert p_t4["metadata"]["static_components"][0]["resources_json"]["cpus"]["value"] == 2
    assert c_t4[c_t4.index("--cpus") + 1] == "2"
    assert c_t4[c_t4.index("--cpus_per_gpu") + 1] == "2"
    assert c_t4[c_t4.index("--memory_gpu") + 1] == "9GB"
    assert c_t4[c_t4.index("--memory_cpu") + 1] == "9GB"

    # 3. High-RAM T4 (8 vCPU / 51 GB), L4 (12 vCPU), H100 (26 vCPU) via Colab capabilities
    for accel, shape, expected_cpus in [
        ("T4", "hm", 8),
        ("L4", "hm", 12),
        ("A100", "hm", 12),
        ("H100", "hm", 26),
    ]:
        target = SimpleNamespace(
            id=f"colab:{accel.lower()}-{shape}",
            provider="colab",
            remote_root="/opt/bms",
            capabilities={"accelerator": accel, "machine_shape": shape, "gpu_count": 1},
        )
        r_hi, _, c_hi = bundle._adapt_remote_target_resources(
            target, base_resources, base_plan, list(base_cmd),
            is_nextflow_command=True, original_command=list(base_cmd),
        )
        assert r_hi["required"]["cpus"] == expected_cpus
        assert r_hi["required"]["memory_bytes"] == 32 * GIB
        assert c_hi[c_hi.index("--cpus") + 1] == str(expected_cpus)
        assert c_hi[c_hi.index("--cpus_per_gpu") + 1] == str(expected_cpus)
        assert c_hi[c_hi.index("--memory_gpu") + 1] == "32GB"
        assert c_hi[c_hi.index("--memory_cpu") + 1] == "24GB"


def test_nextflow_module_thread_and_memory_clamping_directives():
    anarci = (ROOT / "modules/utils/anarci.nf").read_text(encoding="utf-8")
    assert "Math.min((params.anarcii_cpu_threads ?: taskCpus) as int, taskCpus)" in anarci

    boltz_cp = (ROOT / "modules/boltz_cp_experimental.nf").read_text(encoding="utf-8")
    assert "Math.min((params.msa_threads ?: 32) as int, taskCpus)" in boltz_cp

    struct_pred = (ROOT / "modules/structure_prediction.nf").read_text(encoding="utf-8")
    assert "--split-memory-limit ${splitMemoryLimit}" in struct_pred
    assert "--split-memory-limit 32G" not in struct_pred
    assert "task.memory?.toGiga()" in struct_pred


@pytest.mark.skipif(not shutil.which("nextflow"), reason="nextflow not installed")
def test_nextflow_config_deferred_closures_honor_lowered_and_default_resources(tmp_path):
    md_cfg = tmp_path / "md.json"
    md_cfg.write_text(json.dumps({"execution": {"ntmpi": 1, "ntomp": 8}}))
    shutil.copyfile(ROOT / "nextflow.config", tmp_path / "nextflow.config")
    pipeline = tmp_path / "check.nf"
    pipeline.write_text(
        """nextflow.enable.dsl = 2
process ESMFold2Predict { label 'ESMFold2'; label 'gpu'; output: stdout; script: "echo esmfold2:${task.cpus}:${task.memory}" }
process BatchESMFold2Validation { label 'ESMFold2'; output: stdout; script: "echo batch_esmfold2:${task.cpus}:${task.memory}" }
process RunBindCraft2 { label 'gpu'; output: stdout; script: "echo bindcraft2:${task.cpus}:${task.memory}" }
process RunProtonPottsMPNNDesign { output: stdout; script: "echo protonpotts:${task.cpus}:${task.memory}" }
process RunPyTorchFrustratometer { label 'gpu'; output: stdout; script: "echo frustra:${task.cpus}:${task.memory}" }
process RunLigandMPNNInterfaceContext { label 'gpu'; output: stdout; script: "echo ligandmpnn:${task.cpus}:${task.memory}" }
process PooledAssign { label 'pooled_assignment_cpu'; output: stdout; script: "echo pooled:${task.cpus}:${task.memory}" }
process LocalCpuTask { label 'local_cpu'; output: stdout; script: "echo local_cpu:${task.cpus}:${task.memory}" }
process FamilyMSATask { label 'FamilyMSA'; output: stdout; script: "echo familymsa:${task.cpus}:${task.memory}" }
process GpuLightTask { label 'gpu_light'; output: stdout; script: "echo gpu_light:${task.cpus}:${task.memory}" }
process MdAnalysisTask { label 'MolecularDynamicsAnalysis'; output: stdout; script: "echo md_analysis:${task.cpus}:${task.memory}" }
process MdGromacsTask { label 'MolecularDynamicsGromacs'; output: stdout; script: "echo md_gromacs:${task.cpus}:${task.memory}" }
workflow {
    ESMFold2Predict() | view
    BatchESMFold2Validation() | view
    RunBindCraft2() | view
    RunProtonPottsMPNNDesign() | view
    RunPyTorchFrustratometer() | view
    RunLigandMPNNInterfaceContext() | view
    PooledAssign() | view
    LocalCpuTask() | view
    FamilyMSATask() | view
    GpuLightTask() | view
    MdAnalysisTask() | view
    MdGromacsTask() | view
}
"""
    )
    override = tmp_path / "low.config"
    override.write_text(
        "apptainer.enabled = false\nsingularity.enabled = false\ndocker.enabled = false\n"
        "executor.cpus = 2\nexecutor.memory = '8 GB'\n"
    )
    env = {**os.environ, "NXF_OFFLINE": "true", "NXF_ANSI_LOG": "false", "NXF_VER": "25.10.1"}
    proc = subprocess.run(
        [
            "nextflow", "-log", str(tmp_path / "low.log"),
            "run", str(pipeline), "-c", str(override), "-w", str(tmp_path / "work-low"),
            "-profile", "esmfold2,bindcraft2,protonpottsmpnn_design,frustratometer_analysis,ligandmpnn_interface_context,molecular_dynamics_analysis,workstation_ryzen7960x",
            "--cpus", "2", "--cpus_per_gpu", "2", "--memory_cpu", "8GB", "--memory_gpu", "8GB",
            "--md_job_config", str(md_cfg),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr
    observed = dict(
        line.split(":", 1)
        for line in proc.stdout.splitlines()
        if ":" in line and line.split(":", 1)[0] in {
            "esmfold2", "batch_esmfold2", "bindcraft2", "protonpotts", "frustra",
            "ligandmpnn", "pooled", "local_cpu", "familymsa", "gpu_light",
            "md_analysis", "md_gromacs",
        }
    )
    assert len(observed) == 12
    assert all(val == "2:8 GB" for val in observed.values()), observed


# ---------------------------------------------------------------------------
# Issue 6: CUDA driver version reporting & bootstrap_worker.sh Java 17-25 fix
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("driver_int,expected_ver,expect_warning", [
    (12040, "12.4", True),
    (13000, "13.0", False),
    (13010, "13.1", False),
])
def test_cuda_probe_reports_driver_version_and_warns_below_13000(tmp_path, monkeypatch, capsys, driver_int, expected_ver, expect_warning):
    from tools import bms_managed_runtime as managed
    from services.remote_execution.contracts import CriticalRuntimeCompatibility

    assert "cuDriverGetVersion" in managed.CUDA_PROBE
    assert "BMS_CUDA_DRIVER_VERSION=" in managed.CUDA_PROBE
    # Verify CUDA_PROBE is valid single-line Python syntax.
    compile(managed.CUDA_PROBE, "cuda_probe", "exec")

    root = tmp_path / "managed-assets/v1"
    release = root / "releases/gen"
    image = tmp_path / "cache/runtime-images/objects/sha256/digest/runtime.sif"
    monkeypatch.setattr(managed, "canonical_probe_image", lambda *_: image)
    monkeypatch.setattr(managed, "qualify_nextflow", lambda *_: "BMS_NEXTFLOW_INTERPRETERS_OK")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout=f"BMS_CUDA_DRIVER_VERSION={driver_int}\nBMS_CUDA_OK\n",
            stderr="",
        ),
    )

    result = managed.qualify_container(root, release, {})
    assert result["driver_version"] == expected_ver
    assert result["cuda_driver_version"] == str(driver_int)
    stderr = capsys.readouterr().err
    if expect_warning:
        assert "cuda_driver_warning" in result
        assert "BMS_CUDA_DRIVER_WARNING:" in stderr
    else:
        assert "cuda_driver_warning" not in result
        assert "BMS_CUDA_DRIVER_WARNING:" not in stderr

    # Every field merged into CriticalRuntimeCompatibility.observed must satisfy StrictModel dict[str, str].
    compat = CriticalRuntimeCompatibility(
        requirements={"system": "Linux"},
        observed={"system": "Linux", **result},
        compatible=True,
    )
    assert compat.observed["driver_version"] == expected_ver


@pytest.mark.parametrize("preinstalled_java", [
    'openjdk version "11.0.22"',
    'openjdk version "26.0.1"',
])
def test_bootstrap_worker_replaces_out_of_range_java_and_check_reports_missing(tmp_path, preinstalled_java):
    script_path = API / "services/remote_execution/bootstrap_worker.sh"
    # Syntax check must pass.
    syntax = subprocess.run(["bash", "-n", str(script_path)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    # Build real executable stubs on a controlled PATH so `export PATH="$jhome/bin:$PATH"` actually switches java!
    tools = tmp_path / "bin"
    tools.mkdir()
    j17_home = tmp_path / "jvm/java-17-openjdk-amd64"
    j17_bin = j17_home / "bin"
    apt_log = tmp_path / "apt.log"
    alt_log = tmp_path / "alt.log"

    def make_exec(path: Path, body: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        path.chmod(0o755)

    for cmd in ("nvidia-smi", "rsync", "tar", "sha256sum", "curl", "apptainer", "unsquashfs", "mkdir", "chown"):
        make_exec(tools / cmd, "#!/bin/sh\nexit 0\n")
    # Real mkdir/chown for worker root creation
    (tools / "mkdir").unlink()
    (tools / "mkdir").symlink_to(shutil.which("mkdir"))
    (tools / "grep").symlink_to(shutil.which("grep"))
    (tools / "cat").symlink_to(shutil.which("cat"))
    (tools / "chmod").symlink_to(shutil.which("chmod"))
    make_exec(tools / "id", "#!/bin/sh\necho 0\n")
    make_exec(tools / "uname", "#!/bin/sh\necho x86_64\n")
    make_exec(tools / "python3", f"#!/bin/sh\nexec {sys.executable} \"$@\"\n")
    make_exec(tools / "java", f"#!/bin/sh\necho '{preinstalled_java}' >&2\n")
    make_exec(tools / "env", "#!/bin/sh\nwhile [ $# -gt 0 ]; do case \"$1\" in *=*) shift;; *) break;; esac; done\nexec \"$@\"\n")
    make_exec(
        tools / "update-alternatives",
        f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{alt_log}'\nexit 0\n",
    )
    make_exec(
        tools / "apt-get",
        f"""#!/bin/sh
set -e
printf '%s\\n' "$*" >> '{apt_log}'
case "$*" in
  *openjdk-17-jre-headless*)
    mkdir -p '{j17_bin}'
    cat > '{j17_bin}/java' <<'JEOF'
#!/bin/sh
echo 'openjdk version "17.0.15"' >&2
JEOF
    chmod +x '{j17_bin}/java'
    ;;
esac
exit 0
""",
    )

    os_release = tmp_path / "os-release"
    os_release.write_text("ID=ubuntu\n")
    patched_script = script_path.read_text().replace("/etc/os-release", str(os_release))
    worker_root = tmp_path / "worker"

    env = {
        "PATH": str(tools),
        "BMS_JAVA17_HOME": str(j17_home),
    }

    # 1. check mode reports missing:java cleanly and exits 0 (so attach proceeds to install).
    check_res = subprocess.run(
        ["/bin/bash", "-c", patched_script, "bootstrap", "check", str(worker_root)],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert check_res.returncode == 0, check_res.stdout + check_res.stderr
    assert "missing:java" in check_res.stdout.splitlines()
    assert not apt_log.exists()

    # 2. install mode installs openjdk-17-jre-headless, points JAVA_HOME/PATH to it, and succeeds!
    install_res = subprocess.run(
        ["/bin/bash", "-c", patched_script, "bootstrap", "install", str(worker_root)],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert install_res.returncode == 0, install_res.stdout + install_res.stderr
    assert "openjdk-17-jre-headless" in apt_log.read_text()
    assert f"--set java {j17_bin}/java" in alt_log.read_text()
