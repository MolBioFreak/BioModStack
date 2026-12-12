"""Tests for R1 (remote persistent JIT cache root + /cache/jit:rw bind),
R5 (cm_api_runtime_dir bind scoping), and R6 (minimal .bms-task-weights
projection + exit-125 immutability postcheck).
"""
from __future__ import annotations

import ast
from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

from _remote_fixtures import compile_native, package  # noqa: F401
from model_registry import native_checkpoint_dependencies
from native_components import native_resource_policy
from scripts.lib.component_adapter import native_resource_config
from services.remote_execution import bundle
from tools import bms_container as container_tool


ROOT = Path(__file__).resolve().parents[3]
CONFIG_PATH = ROOT / "nextflow.config"


def _no_reflink(*_args, **_kwargs):
    raise OSError(errno.EOPNOTSUPP, "reflink unsupported")


def _extract_top_level_block(config: str, header: str) -> str:
    start = config.index(f"    {header} {{")
    end = config.index("\n    }", start)
    return config[start:end]


def _make_shared_weights_layout(tmp_path: Path) -> tuple[Path, dict[str, bytes], list[dict]]:
    """Build a realistic CAS shared_weights layout with protenix + sibling weights.

    Matches bms_container.py:700 (`objects = shared.parent.parent / 'objects'`),
    i.e., `cache/artifacts/v1/weights` with CAS blobs in `cache/artifacts/objects/sha256`.
    """
    worker = tmp_path / "worker"
    artifacts_root = worker / "cache" / "artifacts"
    shared = artifacts_root / "v1" / "weights"
    objects = artifacts_root / "objects" / "sha256"
    payloads = {
        "protenix/checkpoint/protenix-v2.pt": b"protenix-v2-checkpoint-payload",
        "protenix/common/components.cif": b"protenix-ccd-table",
        "boltz/boltz2_conf.ckpt": b"B" * 4096,
        "bioemu2/bioemu2_model.ckpt": b"E" * 8192,
    }
    rows = []
    for rel, data in sorted(payloads.items()):
        digest = hashlib.sha256(data).hexdigest()
        obj = objects / digest[:2] / digest
        obj.parent.mkdir(parents=True, exist_ok=True)
        obj.write_bytes(data)
        obj.chmod(0o444)
        link = shared / rel
        link.parent.mkdir(parents=True, exist_ok=True)
        os.link(obj, link)
        rows.append({"name": rel, "sha256": digest, "mode": 0o444, "size_bytes": len(data)})
    (shared / ".bms-weights.json").write_text(json.dumps(rows), encoding="utf-8")
    (shared / ".bms-weights.json").chmod(0o444)
    return shared, payloads, rows


# ---------------------------------------------------------------------------
# R1 — Remote bundle persistent XDG_CACHE_HOME & BMS_JIT_CACHE_ROOT
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("model_id", ["protenix", "boltz2", "opendde"])
def test_prepare_remote_bundle_sets_persistent_xdg_and_jit_cache_roots(
    package, model_id: str  # noqa: F811
) -> None:
    roots, _, job, target, _ = package
    # Stage minimal inert fixtures for boltz2 and opendde in the shared fixture roots.
    (roots["containers"] / "boltz2.sif").write_bytes(b"inert-boltz2-sif")
    (roots["containers"] / "opendde.sif").write_bytes(b"inert-opendde-sif")
    (roots["weights"] / "boltz").mkdir(exist_ok=True)
    for rel in ("boltz2_conf.ckpt", "boltz2_aff.ckpt", "mols/CCD.pkl"):
        p = roots["weights"] / "boltz" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"inert-boltz-weight")
    (roots["weights"] / "opendde").mkdir(exist_ok=True)
    for rel in (
        "checkpoint/opendde_v2.pt",
        "common/components.cif",
        "common/components.cif.rdkit_mol.pkl",
        "common/clusters-by-entity-40.txt",
        "common/obsolete_release_date.csv",
        "common/obsolete_to_successor.json",
    ):
        p = roots["weights"] / "opendde" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"inert-opendde-weight")

    base_params = {
        "sequence": "MKTIIALSYIFCLVFADYKDDDDA",
        "sequence_name": f"{model_id}_jit_test",
        "code_root": str(roots["repo"]),
        "weights_root": str(roots["weights"]),
        "container_dir": str(roots["containers"]),
        "data_root": str(roots["data"]),
        "use_colabfold_cuda": False,
    }
    if model_id == "protenix":
        base_params.update({"protenix_use_msa": False, "protenix_msa_backend": "colabfold_api"})
    elif model_id == "boltz2":
        base_params.update({"boltz_use_msa": False})
    elif model_id == "opendde":
        base_params.update({"opendde_use_msa": False, "opendde_msa_backend": "colabfold_api"})

    job.model_id = model_id
    job.mode = "predict"
    job.params = base_params
    command = compile_native(job, base_params)
    invocation = job.native_invocation
    invocation.materialize_inputs(Path(job.output_dir))
    # Ensure every declared inert weight/image fixture in the compiled plan exists on disk.
    for dep in invocation.execution_plan.dependencies:
        if dep.kind == "weights" and dep.relative_path:
            target_path = roots["weights"] / dep.relative_path
            if not target_path.exists():
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_bytes(b"inert-weight-fixture")
        elif dep.kind == "image" and dep.relative_path:
            target_path = roots["containers"] / dep.relative_path
            if not target_path.exists():
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_bytes(b"inert-image-fixture")

    prepared = bundle.prepare_remote_bundle(
        job=job, target=target, command=command, native_invocation=invocation
    )
    env = prepared.envelope.environment
    assert env["XDG_CACHE_HOME"] == f"{target.remote_root}/cache"
    assert env["BMS_JIT_CACHE_ROOT"] == f"{target.remote_root}/cache/jit"
    # Persistent worker cache MUST live under <remote_root>/cache, not under the ephemeral attempt dir.
    assert not env["XDG_CACHE_HOME"].startswith(prepared.remote_attempt_dir)
    assert not env["BMS_JIT_CACHE_ROOT"].startswith(prepared.remote_attempt_dir)
    assert env["BMS_DATA"] == f"{prepared.remote_attempt_dir}/data"


def test_prepare_remote_bundle_preserves_explicit_binding_jit_cache_override(
    package, monkeypatch  # noqa: F811
) -> None:
    roots, _, job, target, command = package
    custom_xdg = f"{target.remote_root}/custom-cache"
    custom_jit = f"{target.remote_root}/custom-cache/jit"
    target.capabilities = {
        "critical_runtime_binding": {
            "paths": {
                "python": "/fixture/support/venv/bin/python",
                "nextflow": "/fixture/nextflow",
            },
            "environment": {
                "XDG_CACHE_HOME": custom_xdg,
                "BMS_JIT_CACHE_ROOT": custom_jit,
            },
        }
    }
    monkeypatch.setattr(
        "services.remote_execution.critical_runtime.selected_support_root",
        lambda: roots["runtime"],
    )
    prepared = bundle.prepare_remote_bundle(
        job=job, target=target, command=command, native_invocation=job.native_invocation
    )
    assert prepared.envelope.environment["XDG_CACHE_HOME"] == custom_xdg
    assert prepared.envelope.environment["BMS_JIT_CACHE_ROOT"] == custom_jit


# ---------------------------------------------------------------------------
# R1 + R5 — nextflow.config JIT binds and strict cm_api_runtime_dir scoping
# ---------------------------------------------------------------------------


def test_nextflow_config_binds_jit_cache_rw_and_scopes_cm_api_runtime_dir_strictly() -> None:
    config = CONFIG_PATH.read_text(encoding="utf-8")

    assert (
        "def jitCacheRoot = ensureDir(System.getenv('BMS_JIT_CACHE_ROOT') ?: \"${cacheRoot}/jit\")"
        in config
    )
    assert "    jit_cache_root = jitCacheRoot" in config

    jit_headers = (
        "withLabel: Boltz",
        "withLabel: BoltzCP",
        "withLabel: ConforNetsCanonical",
        "withLabel: ESMFold2",
        "withLabel: Foundry",
        "withLabel: BoltzGen",
        "withLabel: Complexa",
        "withLabel: LaProteina",
        "withLabel: DISCO",
        "withLabel: Caliby",
        "withLabel: PPIFlow",
        "withLabel: BioEmu2",
        "withName: CanonicalBioEmu2Ensemble",
        "withLabel: Protenix",
        "withLabel: OpenDDE",
    )
    for header in jit_headers:
        block = _extract_top_level_block(config, header)
        assert "--env BMS_JIT_CACHE_ROOT=/cache/jit" in block, header
        assert "--bind ${params.jit_cache_root}:/cache/jit:rw" in block, header

    # workstation_ryzen7960x withLabel: gpu handles standalone label 'gpu' processes (e.g., RunBindCraft2)
    # while deduplicating when task.ext.containerOptions already carries :/cache/jit.
    gpu_profile_start = config.index("            withLabel: gpu {")
    gpu_profile_end = config.index("            withLabel: process_gpu {", gpu_profile_start)
    gpu_profile_block = config[gpu_profile_start:gpu_profile_end]
    assert "--env BMS_JIT_CACHE_ROOT=/cache/jit --bind ${params.jit_cache_root}:/cache/jit:rw" in gpu_profile_block
    assert "contains(':/cache/jit')" in gpu_profile_block

    # R5: cm_api_runtime_dir bind MUST exist ONLY on the 3 processes invoking params.api_python in-container.
    cm_bind = "--bind ${params.cm_api_runtime_dir}:${params.cm_api_runtime_dir}:ro"
    assert config.count(cm_bind) == 3, f"Expected exactly 3 cm_api_runtime_dir binds, found {config.count(cm_bind)}"

    for broad_label in ("withLabel: Protenix", "withLabel: OpenDDE", "withLabel: pyrosetta_tools"):
        block = _extract_top_level_block(config, broad_label)
        assert cm_bind not in block, f"{broad_label} must NOT bind cm_api_runtime_dir"

    for scoped_name in (
        "withName: CanonicalProtenixEnsemble",
        "withName: CanonicalOpenDDEEnsemble",
        "withName: BindProteinDesignTerminalMetadata",
    ):
        block = _extract_top_level_block(config, scoped_name)
        assert cm_bind in block, f"{scoped_name} MUST bind cm_api_runtime_dir:ro"

    # Verify BindProteinDesignTerminalMetadata keeps every pyrosetta_tools container & bind directive.
    meta_block = _extract_top_level_block(config, "withName: BindProteinDesignTerminalMetadata")
    assert "BMS_SELECTED_IMAGE_PYROSETTA_TOOLS_SIF" in meta_block
    assert "pyrosetta_tools.sif" in meta_block
    assert "--env PATH=/opt/conda/envs/pyrosetta/bin:\\$PATH" in meta_block
    assert "--bind ${params.code_root}" in meta_block
    assert "--bind ${params.code_root}/scripts:/scripts" in meta_block


def test_nextflow_config_builder_evaluates_jit_binds_without_duplication_and_scopes_cm_runtime(
    tmp_path: Path, monkeypatch
) -> None:
    jar = os.environ.get("BMS_TEST_NEXTFLOW_JAR")
    if not jar or not Path(jar).is_file():
        pytest.skip("BMS_TEST_NEXTFLOW_JAR not configured")

    for key in list(os.environ):
        if key.startswith("BMS_"):
            monkeypatch.delenv(key, raising=False)

    cache_dir = tmp_path / "worker-cache"
    jit_dir = tmp_path / "explicit-jit-cache"
    cm_runtime = tmp_path / "support-python"
    cm_runtime.mkdir(parents=True)
    monkeypatch.setenv("BMS_HOME", str(ROOT))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))
    monkeypatch.setenv("BMS_JIT_CACHE_ROOT", str(jit_dir))
    monkeypatch.setenv("BMS_CM_API_RUNTIME_DIR", str(cm_runtime))
    monkeypatch.setenv("NXF_HOME", str(tmp_path / "nxf"))
    monkeypatch.setenv("NXF_OFFLINE", "true")

    runner = tmp_path / "verify_config.groovy"
    runner.write_text(
        """
import nextflow.config.ConfigBuilder
import java.nio.file.Paths

def root = Paths.get(args[0])
def home = Paths.get(args[1])
def expectedJit = args[2]
def expectedCm = args[3]
def expectedJitBind = "--bind ${expectedJit}:/cache/jit:rw".toString()
def expectedCmBind = "--bind ${expectedCm}:${expectedCm}:ro".toString()

[false, true].each { useCf ->
    def cfg = new ConfigBuilder().setBaseDir(root).setCurrentDir(root)
        .setHomeDir(home).setProfile('workstation_ryzen7960x')
        .setCliParams([use_colabfold_cuda: useCf, gpu_id: 0])
        .buildConfigObject()

    assert cfg.params.jit_cache_root.toString() == expectedJit
    assert new File(expectedJit).isDirectory()

    def evalClosure = { Closure c, Map ctx ->
        def clone = c.clone()
        clone.delegate = [params: cfg.params] + ctx
        clone.resolveStrategy = Closure.DELEGATE_FIRST
        return clone.call().toString()
    }

    def gpuClosure = cfg.process['withLabel:gpu'].containerOptions

    // 1. ProtenixPredict (withLabel:Protenix + withLabel:gpu): /cache/jit ONCE, NO cm_api_runtime_dir
    def protenixExt = cfg.process['withLabel:Protenix'].ext.containerOptions.toString()
    def protenixRendered = evalClosure(gpuClosure, [task: [ext: [containerOptions: protenixExt, gpu_ids: null]]])
    assert protenixRendered.count(expectedJitBind) == 1 : "ProtenixPredict jit bind count: ${protenixRendered}"
    assert protenixRendered.count('--env BMS_JIT_CACHE_ROOT=/cache/jit') == 1
    assert !protenixRendered.contains(expectedCm) : "ProtenixPredict must not bind cm_api_runtime_dir: ${protenixRendered}"
    if (useCf) {
        assert protenixRendered.contains('/cf_weights:ro')
    } else {
        assert !protenixRendered.contains('/cf_weights')
    }

    // 2. CanonicalProtenixEnsemble: /cache/jit ONCE + cm_api_runtime_dir:ro PRESENT
    def cmProtClosure = cfg.process['withName:CanonicalProtenixEnsemble'].containerOptions
    def cmProtRendered = evalClosure(cmProtClosure, [
        runtime_image: '/store/objects/sha256/abc/runtime.sif',
        task: [ext: [containerOptions: protenixExt, gpu_ids: null]],
    ])
    assert cmProtRendered.count(expectedJitBind) == 1 : "CanonicalProtenixEnsemble jit bind count: ${cmProtRendered}"
    assert cmProtRendered.count(expectedCmBind) == 1 : "CanonicalProtenixEnsemble cm bind missing: ${cmProtRendered}"

    // 3. OpenDDEPredict: /cache/jit ONCE, NO cm_api_runtime_dir
    def openddeExt = cfg.process['withLabel:OpenDDE'].ext.containerOptions.toString()
    def openddeRendered = evalClosure(cfg.process['withLabel:OpenDDE'].containerOptions, [
        task: [ext: [containerOptions: openddeExt, gpu_ids: null]],
    ])
    assert openddeRendered.count(expectedJitBind) == 1 : "OpenDDEPredict jit bind count: ${openddeRendered}"
    assert !openddeRendered.contains(expectedCm) : "OpenDDEPredict must not bind cm_api_runtime_dir: ${openddeRendered}"

    // 4. CanonicalOpenDDEEnsemble: /cache/jit ONCE + cm_api_runtime_dir:ro PRESENT
    def cmOddeClosure = cfg.process['withName:CanonicalOpenDDEEnsemble'].containerOptions
    def cmOddeRendered = evalClosure(cmOddeClosure, [
        runtime_image: '/store/objects/sha256/def/runtime.sif',
        task: [ext: [containerOptions: openddeExt, gpu_ids: null]],
    ])
    assert cmOddeRendered.count(expectedJitBind) == 1
    assert cmOddeRendered.count(expectedCmBind) == 1

    // 5. Boltz & ESMFold2: /cache/jit ONCE + colabfold-cuda fast-path weight binds preserved
    ['withLabel:Boltz', 'withLabel:ESMFold2'].each { sel ->
        def extOpts = cfg.process[sel].ext.containerOptions.toString()
        def rendered = evalClosure(cfg.process[sel].containerOptions, [
            task: [ext: [containerOptions: extOpts, gpu_ids: null]],
        ])
        assert rendered.count(expectedJitBind) == 1 : "${sel}: ${rendered}"
        if (useCf) {
            assert rendered.contains('/cf_weights:ro')
        }
    }

    // 6. pyrosetta_tools omits cm_api_runtime_dir; BindProteinDesignTerminalMetadata includes it + PATH + code_root
    def pyroOpts = cfg.process['withLabel:pyrosetta_tools'].containerOptions.toString()
    assert !pyroOpts.contains(expectedCm)
    assert pyroOpts.contains('PATH=/opt/conda/envs/pyrosetta/bin')
    def metaOpts = cfg.process['withName:BindProteinDesignTerminalMetadata'].containerOptions.toString()
    assert metaOpts.count(expectedCmBind) == 1
    assert metaOpts.contains('PATH=/opt/conda/envs/pyrosetta/bin')
    assert metaOpts.contains("--bind ${root}")
    assert metaOpts.contains("--bind ${root}/scripts:/scripts")

    // 7. BioEmu2 & CanonicalBioEmu2Ensemble compose with withLabel:gpu with /cache/jit ONCE
    ['withLabel:BioEmu2', 'withName:CanonicalBioEmu2Ensemble'].each { sel ->
        def bioExt = evalClosure(cfg.process[sel].ext.containerOptions, [:])
        def bioRendered = evalClosure(gpuClosure, [task: [ext: [containerOptions: bioExt, gpu_ids: null]]])
        assert bioRendered.count(expectedJitBind) == 1 : "${sel} jit bind count: ${bioRendered}"
        if (useCf) {
            assert bioRendered.contains(':/cf_weights:ro')
            assert !bioRendered.contains('/weights/bioemu2')
        } else {
            assert bioRendered.contains(':/weights/bioemu2:ro')
            assert !bioRendered.contains('/cf_weights')
        }
    }

    // 8. Standalone label 'gpu' process (e.g., RunBindCraft2) gets /cache/jit ONCE from withLabel:gpu
    def bc2Rendered = evalClosure(gpuClosure, [
        task: [ext: [containerOptions: '--env JAX_COMPILATION_CACHE_DIR=/cache/bindcraft2/compile/0', gpu_ids: null]],
    ])
    assert bc2Rendered.count(expectedJitBind) == 1 : "RunBindCraft2 jit bind count: ${bc2Rendered}"
}
println("CONFIG_OK")
""",
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            "java",
            "-cp",
            jar,
            "groovy.ui.GroovyMain",
            str(runner),
            str(ROOT),
            str(tmp_path),
            str(jit_dir),
            str(cm_runtime),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CONFIG_OK" in result.stdout


# ---------------------------------------------------------------------------
# R1 + R6 — bms_container :rw /cache/jit zero-copy + minimal .bms-task-weights
#           + exit-125 immutability postcheck
# ---------------------------------------------------------------------------


def test_bms_container_rw_jit_cache_zero_copy_and_clean_postcheck(
    tmp_path: Path, monkeypatch
) -> None:
    shared, payloads, rows = _make_shared_weights_layout(tmp_path)
    worker = tmp_path / "worker"
    jit_root = worker / "cache" / "jit"
    jit_root.mkdir(parents=True, exist_ok=True)
    # Pre-existing compiled kernel in persistent /cache/jit MUST NOT be copied into private/inputs.
    (jit_root / "existing_kernel.so").write_bytes(b"K" * 16384)

    inputs = tmp_path / "private_inputs"
    inputs.mkdir()
    allocation: dict[str, int] = {}
    monkeypatch.setattr(container_tool.views.fcntl, "ioctl", _no_reflink)

    requested = [
        (str(jit_root), "/cache/jit", "rw"),
        (str(shared / "protenix"), "/protenix_weights", "ro"),
    ]
    volumes, guarded = container_tool.project_bindings(
        requested,
        inputs,
        [],
        shared=shared,
        writable_overrides=requested,
        weight_paths=["protenix"],
        allocation=allocation,
    )

    # 1. /cache/jit maps directly to host jit_root (writable) with 0 copy bytes.
    assert (str(jit_root), "/cache/jit") in volumes
    expected_protenix_bytes = (
        len(payloads["protenix/checkpoint/protenix-v2.pt"])
        + len(payloads["protenix/common/components.cif"])
    )
    assert allocation == {"copy_bytes": expected_protenix_bytes}

    # 2. Projected /protenix_weights contains ONLY Protenix files; sibling boltz/ & bioemu2/ are omitted.
    mapped = {guest: Path(host) for host, guest in volumes}
    projected_protenix = mapped["/protenix_weights"]
    assert sorted(
        p.relative_to(projected_protenix).as_posix()
        for p in projected_protenix.rglob("*")
        if p.is_file()
    ) == ["checkpoint/protenix-v2.pt", "common/components.cif"]
    shared_view = mapped[str(shared)]
    assert not (shared_view / "boltz").exists()
    assert not (shared_view / "bioemu2").exists()
    # CAS object mirrors also include Protenix blobs and omit sibling Boltz/BioEmu2 blobs.
    for row in rows:
        obj_dir = shared.parent.parent / "objects" / "sha256" / row["sha256"][:2]
        if row["name"].startswith("protenix/"):
            assert str(obj_dir) in mapped
            assert (mapped[str(obj_dir)] / row["sha256"]).is_file()
        else:
            if str(obj_dir) in mapped:
                assert not (mapped[str(obj_dir)] / row["sha256"]).exists()

    # 3. Guest writes compiled .so and .cubin files into /cache/jit -> ZERO postcheck diffs on guarded entries.
    (jit_root / "fast_layer_norm_cuda_v2.so").write_bytes(b"\x7fELFcompiled-so")
    (jit_root / "triton_kernel.cubin").write_bytes(b"cubin-bytes")
    writable = {jit_root.resolve(strict=True)}
    for source, before, projected, original_view in guarded:
        excluded = container_tool._excluded_for_source(source, writable)
        assert container_tool._source_snapshot(source, excluded) == before
        if original_view is not None:
            assert container_tool.snapshot(projected, excluded) == original_view


@pytest.mark.parametrize(
    "authority,process_name,expected_prefix",
    [
        ("modules/protenix.nf:ProtenixPredict", "ProtenixPredict", "protenix"),
        ("modules/protenix.nf:ProtenixFromComplex", "ProtenixFromComplex", "protenix"),
        ("modules/opendde.nf:OpenDDEPredict", "OpenDDEPredict", "opendde"),
        ("modules/boltz.nf:RunBoltz", "RunBoltz", "boltz"),
        (
            "modules/conformational_mapping_bioemu2.nf:CanonicalBioEmu2Ensemble",
            "CanonicalBioEmu2Ensemble",
            "bioemu2",
        ),
    ],
)
def test_component_adapter_emits_minimal_task_weights_for_core_models(
    tmp_path: Path, authority: str, process_name: str, expected_prefix: str
) -> None:
    deps, blockers = native_checkpoint_dependencies(process_name, {})
    assert not blockers, f"{process_name} blockers: {blockers}"
    assert deps, f"{process_name} has no declared checkpoint dependencies"
    dep_rows = [
        {"logical_id": d.logical_id, "kind": d.kind, "relative_path": d.relative_path}
        for d in deps
    ]
    # Add unrelated sibling weights in the job union to verify strict per-task scoping.
    dep_rows.append(
        {"logical_id": "weights:unrelated_sibling", "kind": "weights", "relative_path": "unrelated_sibling"}
    )
    component = {
        "authority": authority,
        "selection_json": {},
        "resources_json": json.loads(native_resource_policy({})),
        "dependency_ids": [d.logical_id for d in deps],
    }
    plan = {"metadata": {"static_components": [component], "dependencies": dep_rows}}
    config = native_resource_config(
        plan,
        {"required": {"cpus": 1, "memory_bytes": 1024}},
        str(tmp_path / f"{process_name}.lock"),
        ROOT,
    )
    setup = ast.literal_eval(re.search(r"return (.+?) \+ \(nativeSetup", config)[1])
    task_dir = tmp_path / f"task_{process_name}"
    task_dir.mkdir()
    subprocess.run(["bash", "-euc", setup], cwd=task_dir, check=True)
    emitted = container_tool.task_weight_paths(task_dir)
    assert emitted
    assert all(
        rel == expected_prefix or rel.startswith(expected_prefix + "/")
        for rel in emitted
    ), f"{process_name} emitted unexpected paths: {emitted}"
    assert "unrelated_sibling" not in emitted


def test_bms_container_execute_allows_rw_jit_writes_and_fails_125_on_projected_weight_mutation(
    tmp_path: Path, monkeypatch, capfd
) -> None:
    shared, payloads, _ = _make_shared_weights_layout(tmp_path)
    worker = tmp_path / "worker"
    jit_root = worker / "cache" / "jit"
    jit_root.mkdir(parents=True, exist_ok=True)
    store = tmp_path / "image-store"
    store.mkdir()
    work_root = tmp_path / "container-work"
    work_root.mkdir()
    rootfs = tmp_path / "rootfs"
    rootfs.mkdir()
    image_path = tmp_path / "protenix.sif"
    image_path.write_bytes(b"inert-sif")

    task_dir = tmp_path / "task_dir"
    task_dir.mkdir()
    (task_dir / ".bms-task-weights").write_text(json.dumps(["protenix"]) + "\n", encoding="utf-8")

    # Fake udocker launcher that parses --volume=HOST:GUEST and executes a Python action.
    launcher = tmp_path / "fake-udocker"
    launcher.write_text(
        f"""#!{sys.executable}
import os, sys
from pathlib import Path

volumes = {{}}
for arg in sys.argv[1:]:
    if arg.startswith('--volume='):
        host, guest = arg[len('--volume='):].split(':', 1)
        volumes[guest] = Path(host)

mode = os.environ['TEST_GUEST_ACTION']
# 1. Verify /cache/jit maps directly and write compiled artifacts.
jit_host = volumes['/cache/jit']
(jit_host / 'fast_layer_norm_cuda_v2.so').write_bytes(b'compiled-ln-so')
(jit_host / 'triton_fused.cubin').write_bytes(b'compiled-cubin')

# 2. Verify sibling weights were omitted from projected shared_weights view.
shared_view = volumes[os.environ['BMS_SHARED_WEIGHTS_ROOT']]
assert not (shared_view / 'boltz').exists(), 'sibling boltz weight leaked into projection'
assert not (shared_view / 'bioemu2').exists(), 'sibling bioemu2 weight leaked into projection'

# 3. Read or mutate projected Protenix weight.
protenix_view = volumes['/protenix_weights']
ckpt = protenix_view / 'checkpoint' / 'protenix-v2.pt'
assert ckpt.read_bytes() == b'protenix-v2-checkpoint-payload'
if mode == 'mutate_weight':
    ckpt.chmod(0o644)
    ckpt.write_bytes(b'TAMPERED')
""",
        encoding="utf-8",
    )
    launcher.chmod(0o755)

    monkeypatch.setenv("BMS_RUNTIME_IMAGE_STORE", str(store))
    monkeypatch.setenv("BMS_CONTAINER_WORK_ROOT", str(work_root))
    monkeypatch.setenv("BMS_UDOCKER", str(launcher))
    monkeypatch.setenv("BMS_SHARED_WEIGHTS_ROOT", str(shared))
    monkeypatch.chdir(task_dir)
    monkeypatch.setattr(container_tool, "canonical_image", lambda *_: (image_path, "a" * 64))
    monkeypatch.setattr(container_tool, "host_system_bindings", lambda *_: [])
    monkeypatch.setattr(container_tool.views.fcntl, "ioctl", _no_reflink)

    view_index = [0]

    @contextmanager
    def fake_private_image_view(*_args, shared_files=None, **_kwargs):
        view_index[0] += 1
        run_rootfs = tmp_path / f"view_{view_index[0]}" / "rootfs"
        run_rootfs.mkdir(parents=True)
        yield {"rootfs": run_rootfs, "image_fd": 0}

    monkeypatch.setattr(container_tool.views, "private_image_view", fake_private_image_view)

    argv = [
        "exec",
        "--env",
        "BMS_JIT_CACHE_ROOT=/cache/jit",
        "--bind",
        f"{jit_root}:/cache/jit:rw",
        "--bind",
        f"{shared / 'protenix'}:/protenix_weights:ro",
        str(image_path),
        "true",
    ]

    # Case 1: Writing .so/.cubin to :rw /cache/jit succeeds cleanly (exit 0) and copies only Protenix weights.
    monkeypatch.setenv("TEST_GUEST_ACTION", "clean_jit_write")
    rc = container_tool.main(argv)
    captured = capfd.readouterr()
    assert rc == 0, captured.err
    assert (jit_root / "fast_layer_norm_cuda_v2.so").read_bytes() == b"compiled-ln-so"
    assert (jit_root / "triton_fused.cubin").read_bytes() == b"compiled-cubin"
    expected_bytes = (
        len(payloads["protenix/checkpoint/protenix-v2.pt"])
        + len(payloads["protenix/common/components.cif"])
    )
    alloc_lines = [
        line.split("BMS_PRIVATE_INPUT_ALLOCATION ", 1)[1]
        for line in captured.err.splitlines()
        if "BMS_PRIVATE_INPUT_ALLOCATION " in line
    ]
    assert alloc_lines, captured.err
    assert json.loads(alloc_lines[-1]) == {"copy_bytes": expected_bytes, "reflink_bytes": 0}

    # Case 2: Mutating a projected :ro weight MUST fail immutability postcheck (ValueError -> CLI exit 125).
    monkeypatch.setenv("TEST_GUEST_ACTION", "mutate_weight")
    with pytest.raises(ValueError, match="declared scientific input changed during execution"):
        container_tool.main(argv)
    # Confirm bms_container CLI entrypoint maps postcheck ValueError directly to exit code 125.
    cli_src = (ROOT / "platform" / "api" / "tools" / "bms_container.py").read_text(encoding="utf-8")
    assert "except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:" in cli_src
    assert "sys.exit(125)" in cli_src
    # Original donor weight MUST remain untouched!
    assert (shared / "protenix/checkpoint/protenix-v2.pt").read_bytes() == b"protenix-v2-checkpoint-payload"


def test_foundry_laproteina_complexa_nextflow_jit_cache_wiring():
    nf_text = (ROOT / "nextflow.config").read_text(encoding="utf-8")

    foundry_block = _extract_top_level_block(nf_text, "withLabel: Foundry")
    assert "--env XDG_CACHE_HOME=/cache/general" in foundry_block
    assert "--env TRITON_CACHE_DIR=/cache/triton" in foundry_block
    assert "--env XDG_CACHE_HOME=/tmp" not in foundry_block
    assert "--env TRITON_CACHE_DIR=/tmp/triton" not in foundry_block
    assert "--env BMS_JIT_CACHE_ROOT=/cache/jit" in foundry_block
    assert "--bind ${params.jit_cache_root}:/cache/jit:rw" in foundry_block

    laproteina_block = _extract_top_level_block(nf_text, "withLabel: LaProteina")
    assert "--env TRITON_CACHE_DIR=/cache/triton" in laproteina_block
    assert "--env BMS_JIT_CACHE_ROOT=/cache/jit" in laproteina_block
    assert "--bind ${params.jit_cache_root}:/cache/jit:rw" in laproteina_block

    region_redesign = (ROOT / "workflows" / "region_redesign.nf").read_text(encoding="utf-8")
    assert "/scripts/lib/jit_cache.py" in region_redesign
    assert "--ignore-existing-values /tmp/triton,/cache/triton" in region_redesign

    for rel in ("modules/ligandmpnn_design.nf", "modules/ligandmpnn_interface_context.nf"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert "--env BMS_JIT_CACHE_ROOT=/cache/jit" in src, rel
        assert ":/cache/jit:rw" in src, rel
        assert ":/probe/jit_cache.py:ro" in src, rel


def test_foundry_complexa_laproteina_scripts_route_into_persistent_jit_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import importlib.util
    import sys
    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))

    def _load(rel: str, name: str):
        spec = importlib.util.spec_from_file_location(name, ROOT / rel)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    jit_root = tmp_path / "shared_jit"
    jit_root.mkdir()
    private_root = tmp_path / "private_cache"

    # Provide a deterministic nvidia-smi stub so GPU arch/driver probing works offline & reproducibly.
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    nvidia_smi = fake_bin / "nvidia-smi"
    nvidia_smi.write_text("#!/bin/sh\necho '8.9, 570.124.04'\n", encoding="utf-8")
    nvidia_smi.chmod(0o755)
    stub_path = f"{fake_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}"
    monkeypatch.setenv("PATH", stub_path)

    # Complexa helper upgrades /cache/triton & populates torch_extensions/inductor under BMS_JIT_CACHE_ROOT
    complexa_mod = _load("scripts/bms_complexa/run.py", "test_bms_complexa_run_jit")
    c_env = {
        "PATH": stub_path,
        "BMS_JIT_CACHE_ROOT": str(jit_root),
        "BMS_EXECUTING_IMAGE_SHA256": "a" * 64,
        "TRITON_CACHE_DIR": "/cache/triton",
    }
    report = complexa_mod._apply_complexa_jit_cache_env(c_env, private_root)
    assert report is not None and report["qualified"] is True, report
    assert c_env["TRITON_CACHE_DIR"].startswith(str(jit_root))
    assert c_env["TORCH_EXTENSIONS_DIR"].startswith(str(jit_root))
    assert c_env["TORCHINDUCTOR_CACHE_DIR"].startswith(str(jit_root))
    assert c_env["CUEQ_TRITON_CACHE_DIR"].startswith(str(private_root))

    # LaProteina helper upgrades /cache/triton & routes into BMS_JIT_CACHE_ROOT
    lap_mod = _load("scripts/run_laproteina_inference.py", "test_run_laproteina_jit")
    l_env = {
        "PATH": stub_path,
        "BMS_JIT_CACHE_ROOT": str(jit_root),
        "BMS_EXECUTING_IMAGE_SHA256": "b" * 64,
        "TRITON_CACHE_DIR": "/cache/triton",
    }
    l_report = lap_mod._apply_laproteina_jit_cache_env(l_env, private_root)
    assert l_report is not None and l_report["qualified"] is True, l_report
    assert l_env["TRITON_CACHE_DIR"].startswith(str(jit_root))
    assert l_env["TORCH_EXTENSIONS_DIR"].startswith(str(jit_root))
    assert l_env["TORCHINDUCTOR_CACHE_DIR"].startswith(str(jit_root))
    assert l_env["CUEQ_TRITON_CACHE_DIR"].startswith(str(private_root))

    # Foundry LigandMPNN design & interface_context scripts upgrade /tmp/triton and /cache/triton
    for rel, mod_name in (
        ("scripts/run_ligandmpnn_design.py", "test_lmpnn_design_jit"),
        ("scripts/run_ligandmpnn_interface_context.py", "test_lmpnn_ctx_jit"),
    ):
        mod = _load(rel, mod_name)
        monkeypatch.setenv("BMS_JIT_CACHE_ROOT", str(jit_root))
        monkeypatch.setenv("BMS_EXECUTING_IMAGE_SHA256", "c" * 64)
        monkeypatch.setenv("TRITON_CACHE_DIR", "/tmp/triton")
        monkeypatch.delenv("TORCH_EXTENSIONS_DIR", raising=False)
        monkeypatch.delenv("TORCHINDUCTOR_CACHE_DIR", raising=False)
        res = mod._configure_jit_cache(private_root=private_root)
        assert res is not None and res["qualified"] is True, res
        assert os.environ["TRITON_CACHE_DIR"].startswith(str(jit_root))
        assert os.environ["TORCH_EXTENSIONS_DIR"].startswith(str(jit_root))
        assert os.environ["TORCHINDUCTOR_CACHE_DIR"].startswith(str(jit_root))
