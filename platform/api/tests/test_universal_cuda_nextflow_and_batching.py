"""Tests for Workstream 1 & 2 Nextflow wiring, batched workflows, and R21 ComputeCache (R2, R3, R7, R8, R21).

Covers acceptance criteria:
- C1 / C2: Universal per-model `use_colabfold_cuda_<m>` routing in `nextflow.py` and `nextflow.config`
  (including mixed-validator partial fallback and explicit PyTorch opt-out).
- C3: Closure of hardcoded PyTorch leaves (`modules/binder_blind_pose.nf`, `modules/predict_target_complex.nf`).
- C5: Single-container `--serve` batched workflows (`workflows/region_redesign.nf`, `modules/structure_prediction.nf`,
  `modules/{protenix,opendde,esmfold2,boltz,antibody_batch}.nf`, `workflows/antibody_denovo.nf`) including
  real Nextflow 25.10.1 `-preview -offline` DAG checks.
- C13 (R21): Global NVIDIA ComputeCache (`CUDA_CACHE_PATH=/cache/jit/nv_compute_cache`,
  `CUDA_CACHE_MAXSIZE=2147483648`, `CUDA_MODULE_LOADING=LAZY`) across `nextflow.config`,
  `modules/rfd4_proteina.nf` (both branches, including real Nextflow shell argv capture for `cf-rfd4p`),
  `modules/frustratometer.nf`, `modules/ligandmpnn_design.nf`, and `modules/ligandmpnn_interface_context.nf`.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from services import nextflow as nf_service

REPO_ROOT = Path(__file__).resolve().parents[3]


def _java17_bin() -> str | None:
    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        candidate = Path(java_home) / "bin" / "java"
        if candidate.is_file():
            return str(candidate)
    return shutil.which("java")


def _create_fake_cf_install(root: Path) -> tuple[Path, Path]:
    """Create a synthetic colabfold_cuda.sif + all pre-decompressed weight bundles."""
    from services.colabfold_cuda_policy import WEIGHT_MARKERS

    containers = root / "containers"
    weights = root / "weights"
    containers.mkdir(parents=True, exist_ok=True)
    (containers / "colabfold_cuda.sif").write_bytes(b"FAKE_SIF\n")

    cf_weights = weights / "colabfold_cuda"
    for markers in WEIGHT_MARKERS.values():
        for rel in markers:
            marker_path = cf_weights / rel
            marker_path.parent.mkdir(parents=True, exist_ok=True)
            marker_path.write_text("{}", encoding="utf-8")

    for ccd_parent in (weights / "protenix" / "common", weights / "opendde" / "common"):
        ccd_parent.mkdir(parents=True, exist_ok=True)
        (ccd_parent / "components.cif").write_text("data_CCD\n", encoding="utf-8")

    return containers, weights


@pytest.fixture
def fake_cf_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    containers, weights = _create_fake_cf_install(tmp_path / "cf_install")
    monkeypatch.setattr("paths.get_container_dir", lambda: containers)
    monkeypatch.setattr("paths.get_weights_root", lambda: weights)
    return containers, weights


def _cli_flag_value(cmd: list[str], flag: str) -> str | None:
    if flag not in cmd:
        return None
    idx = cmd.index(flag)
    return cmd[idx + 1] if idx + 1 < len(cmd) else None


# ---------------------------------------------------------------------------
# C1 / C2 — Universal per-model routing in platform/api/services/nextflow.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model_id", "mode", "extra_params", "expected_true_keys"),
    [
        ("boltz2", "predict", {"sequence_input": "MKTAYIAKQRQISFVK"}, ("use_colabfold_cuda_boltz2",)),
        ("protenix", "predict", {"sequence_input": "MKTAYIAKQRQISFVK"}, ("use_colabfold_cuda_protenix",)),
        ("opendde", "predict", {"sequence_input": "MKTAYIAKQRQISFVK"}, ("use_colabfold_cuda_opendde",)),
        ("esmfold2", "predict", {"sequence_input": "MKTAYIAKQRQISFVK"}, ("use_colabfold_cuda_esmfold2",)),
        (
            "antibody_denovo",
            "antibody_denovo_pipeline",
            {
                "run_structure_validation": True,
                "structure_validator": "protenix",
                "target_protein_seq": "MKTAYIAKQRQISFVK",
            },
            ("use_colabfold_cuda_boltz2", "use_colabfold_cuda_protenix"),
        ),
        (
            "antibody_child",
            "antibody_child",
            {
                "name": "child_0",
                "target_protein_seq": "MKTAYIAKQRQISFVK",
                "run_structure_validation": True,
                "structure_validator": "protenix",
            },
            ("use_colabfold_cuda_protenix",),
        ),
        (
            "protein_design",
            "de_novo",
            {
                "sequence_input": "MKTAYIAKQRQISFVK",
                "pred_method": "boltz",
                "run_boltz": True,
            },
            ("use_colabfold_cuda_boltz2",),
        ),
        (
            "protein_modification_experimental",
            "region_redesign",
            {
                "plr_structure_validators": "boltz2,esmfold2,protenix_v2,opendde_v2",
                "plr_design_chains": "A",
            },
            (
                "use_colabfold_cuda_boltz2",
                "use_colabfold_cuda_esmfold2",
                "use_colabfold_cuda_protenix",
                "use_colabfold_cuda_opendde",
            ),
        ),
    ],
)
def test_compile_job_emits_per_model_colabfold_cuda_flags_across_workflows(
    tmp_path: Path,
    fake_cf_env,
    model_id: str,
    mode: str,
    extra_params: dict,
    expected_true_keys: tuple[str, ...],
) -> None:
    containers, weights = fake_cf_env
    out_dir = tmp_path / f"out_{model_id}_{mode}"
    out_dir.mkdir(parents=True, exist_ok=True)
    job = SimpleNamespace(
        id=f"job-{model_id}-{mode}",
        model_id=model_id,
        mode=mode,
        params=dict(extra_params),
        provenance={},
    )
    inv = nf_service.compile_job_nextflow_invocation(job, dict(extra_params), str(out_dir))
    native = inv.native_parameters
    cmd = list(inv.command)

    for key in expected_true_keys:
        assert native.get(key) is True, f"{model_id}/{mode}: missing {key}=True in {native}"
        assert _cli_flag_value(cmd, f"--{key}") == "true", f"{model_id}/{mode}: missing --{key} true in {cmd}"

    assert native.get("colabfold_cuda_container_path") == str(containers / "colabfold_cuda.sif")
    assert native.get("colabfold_cuda_weights") == str(weights / "colabfold_cuda")
    assert _cli_flag_value(cmd, "--colabfold_cuda_container_path") == str(containers / "colabfold_cuda.sif")
    assert _cli_flag_value(cmd, "--colabfold_cuda_weights") == str(weights / "colabfold_cuda")


def test_compile_job_esmfold2_blind_pose_preserves_colabfold_cuda_flags(
    tmp_path: Path, fake_cf_env
) -> None:
    from services.binder_blind_pose_selected import KEY as BLIND_POSE_KEY

    containers, weights = fake_cf_env
    stage_dir = tmp_path / "blind_pose_stage"
    stage_dir.mkdir()
    cand_pdb = stage_dir / "cand_0.pdb"
    target_pdb = stage_dir / "target.pdb"
    cand_bytes = b"ATOM      1  CA  ALA H   1       0.000   0.000   0.000  1.00 20.00           C\nEND\n"
    target_bytes = b"ATOM      1  CA  GLY A   1       5.000   0.000   0.000  1.00 20.00           C\nEND\n"
    cand_pdb.write_bytes(cand_bytes)
    target_pdb.write_bytes(target_bytes)

    selection = {
        "schema_version": 1,
        "target_chains": ["A"],
        "candidates": [
            {"candidate_key": "cand_0", "source_pdb": "cand_0.pdb", "binder_chains": ["H"]}
        ],
    }
    manifest_path = stage_dir / "selection.json"
    manifest_path.write_text(json.dumps(selection), encoding="utf-8")

    binding = {
        "target_chains": ["A"],
        "target_snapshot_name": "target.pdb",
        "target_source_sha256": hashlib.sha256(target_bytes).hexdigest(),
        "candidates": [
            {
                "candidate_key": "cand_0",
                "source_pdb": "cand_0.pdb",
                "binder_chains": ["H"],
                "source_sha256": hashlib.sha256(cand_bytes).hexdigest(),
            }
        ],
    }
    bp_params = {
        "blind_pose_selection_manifest": str(manifest_path),
        "blind_pose_candidate_pdbs": [str(cand_pdb)],
        "target_pdb": str(target_pdb),
        "esmfold2_validation_variant": "fast",
        "esmf_model_id_or_path": "biohub/ESMFold2.1-Fast",
        "esmfold2_validation_num_loops": 1,
        "esmfold2_validation_num_sampling_steps": 5,
        "esmfold2_validation_num_diffusion_samples": 1,
        BLIND_POSE_KEY: binding,
    }
    out_dir = tmp_path / "out_bp"
    out_dir.mkdir()
    job = SimpleNamespace(
        id="job-esmfold2-blind-pose",
        model_id="esmfold2",
        mode="blind_pose",
        params=dict(bp_params),
        provenance={},
    )
    inv = nf_service.compile_job_nextflow_invocation(job, dict(bp_params), str(out_dir))
    cmd = list(inv.command)
    assert inv.native_parameters.get("use_colabfold_cuda_esmfold2") is True
    assert _cli_flag_value(cmd, "--use_colabfold_cuda_esmfold2") == "true"
    assert inv.native_parameters.get("colabfold_cuda_container_path") == str(containers / "colabfold_cuda.sif")
    assert inv.native_parameters.get("colabfold_cuda_weights") == str(weights / "colabfold_cuda")
    assert _cli_flag_value(cmd, "--colabfold_cuda_container_path") == str(containers / "colabfold_cuda.sif")
    assert _cli_flag_value(cmd, "--colabfold_cuda_weights") == str(weights / "colabfold_cuda")


def test_compile_job_mixed_validator_partial_fallback_and_pytorch_opt_out(
    tmp_path: Path, fake_cf_env
) -> None:
    containers, weights = fake_cf_env
    out_dir = tmp_path / "out_mixed"
    out_dir.mkdir()

    # 1. Mixed-validator region_redesign: boltz_predict_affinity=True forces ONLY boltz2 to PyTorch
    mixed_params = {
        "plr_structure_validators": "boltz2,esmfold2,protenix_v2,opendde_v2",
        "plr_design_chains": "A",
        "boltz_predict_affinity": True,
    }
    job = SimpleNamespace(
        id="job-region-redesign-mixed",
        model_id="protein_modification_experimental",
        mode="region_redesign",
        params=dict(mixed_params),
        provenance={},
    )
    inv = nf_service.compile_job_nextflow_invocation(job, dict(mixed_params), str(out_dir))
    native = inv.native_parameters
    cmd = list(inv.command)

    assert native["use_colabfold_cuda_boltz2"] is False
    assert _cli_flag_value(cmd, "--use_colabfold_cuda_boltz2") == "false"
    for active_key in (
        "use_colabfold_cuda_protenix",
        "use_colabfold_cuda_esmfold2",
        "use_colabfold_cuda_opendde",
    ):
        assert native[active_key] is True, active_key
        assert _cli_flag_value(cmd, f"--{active_key}") == "true", active_key
    # Container + weights MUST still be emitted because 3 models remain active on colabfold_cuda
    assert native["colabfold_cuda_container_path"] == str(containers / "colabfold_cuda.sif")
    assert native["colabfold_cuda_weights"] == str(weights / "colabfold_cuda")

    # 2. Explicit runtime_backend="pytorch" opt-out disables ALL per-model flags
    opt_out_params = {**mixed_params, "runtime_backend": "pytorch"}
    job_opt_out = SimpleNamespace(
        id="job-region-redesign-pytorch",
        model_id="protein_modification_experimental",
        mode="region_redesign",
        params=dict(opt_out_params),
        provenance={},
    )
    opt_dir = out_dir / "opt"
    opt_dir.mkdir()
    inv_opt = nf_service.compile_job_nextflow_invocation(
        job_opt_out, dict(opt_out_params), str(opt_dir)
    )
    for key in (
        "use_colabfold_cuda_boltz2",
        "use_colabfold_cuda_protenix",
        "use_colabfold_cuda_esmfold2",
        "use_colabfold_cuda_opendde",
    ):
        assert inv_opt.native_parameters.get(key) is False
    assert "colabfold_cuda_container_path" not in inv_opt.native_parameters


def test_compile_conformational_mapping_emits_per_model_cf_flags(
    tmp_path: Path, fake_cf_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    containers, weights = fake_cf_env
    monkeypatch.setattr("paths.get_results_dir", lambda: tmp_path)
    for backend, expected_flag in (
        ("protenix_v2_ensemble", "use_colabfold_cuda_protenix"),
        ("opendde_v2_ensemble", "use_colabfold_cuda_opendde"),
        ("bioemu2_ensemble", "use_colabfold_cuda_bioemu2"),
    ):
        out_dir = tmp_path / f"cm_{backend}"
        out_dir.mkdir()
        req_file = out_dir / "cm_request_v1.json"
        req_payload = {
            "backend": backend,
            "feature_policy": {
                "mode": "features_disabled_control_v1",
                "protein_msa_enabled": False,
                "templates_enabled": False,
                "rna_msa_enabled": False,
            },
            "sequence": "MKTAYIAKQRQISFVK",
            "sequence_name": f"cm_{backend}_test",
        }
        if backend == "bioemu2_ensemble":
            req_payload["bioemu2"] = {"physicality_filter_mode": "off"}
        req_file.write_text(json.dumps(req_payload), encoding="utf-8")
        params = {"cm_request_path": str(req_file), "gpu_id": 0}
        job = SimpleNamespace(
            id=f"job-cm-{backend}",
            model_id="conformational_mapping",
            mode="map",
            params=dict(params),
            provenance={},
        )
        inv = nf_service.compile_job_nextflow_invocation(job, dict(params), str(out_dir))
        assert inv.native_parameters.get(expected_flag) is True, (backend, inv.native_parameters)
        assert _cli_flag_value(list(inv.command), f"--{expected_flag}") == "true"
        assert inv.native_parameters.get("colabfold_cuda_container_path") == str(containers / "colabfold_cuda.sif")
        assert inv.native_parameters.get("colabfold_cuda_weights") == str(weights / "colabfold_cuda")


def test_rfd4_proteina_default_bundle_respects_per_model_cf_flag(tmp_path: Path, fake_cf_env) -> None:
    from services.colabfold_cuda_policy import is_colabfold_cuda_enabled_for

    # Direct check matching nextflow.py's rfd4_proteina default-bundle guard
    assert is_colabfold_cuda_enabled_for("rfd4_proteina", {"use_colabfold_cuda_rfd4_proteina": True}) is True
    assert is_colabfold_cuda_enabled_for("rfd4_proteina", {"use_colabfold_cuda_rfd4_proteina": False, "use_colabfold_cuda": True}) is False

    nf_py = (REPO_ROOT / "platform" / "api" / "services" / "nextflow.py").read_text(encoding="utf-8")
    assert "not is_colabfold_cuda_enabled_for('rfd4_proteina', params)" in nf_py


# ---------------------------------------------------------------------------
# C1 / C2 / C13 — Real nextflow.config Groovy ConfigBuilder evaluation
# ---------------------------------------------------------------------------


def test_nextflow_config_per_model_routing_and_r21_compute_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jar = os.environ.get("BMS_TEST_NEXTFLOW_JAR")
    java = _java17_bin()
    if not jar or not Path(jar).is_file() or not java:
        pytest.skip("BMS_TEST_NEXTFLOW_JAR or Java 17 not configured")

    for key in list(os.environ):
        if key.startswith("BMS_"):
            monkeypatch.delenv(key, raising=False)

    cache_dir = tmp_path / "worker-cache"
    jit_dir = tmp_path / "explicit-jit-cache"
    monkeypatch.setenv("BMS_HOME", str(REPO_ROOT))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))
    monkeypatch.setenv("BMS_JIT_CACHE_ROOT", str(jit_dir))
    monkeypatch.setenv("NXF_HOME", str(tmp_path / "nxf"))
    monkeypatch.setenv("NXF_OFFLINE", "true")

    runner = tmp_path / "verify_universal_config.groovy"
    runner.write_text(
        """
import nextflow.config.ConfigBuilder
import java.nio.file.Paths

def root = Paths.get(args[0])
def home = Paths.get(args[1])
def expectedJit = args[2]
def expectedJitBind = "--bind ${expectedJit}:/cache/jit:rw".toString()

// 1. Mixed-validator evaluation: Boltz + BioEmu2 on PyTorch, Protenix + ESMFold2 + OpenDDE on colabfold_cuda
def mixedCli = [
    use_colabfold_cuda: false,
    use_colabfold_cuda_boltz2: false,
    use_colabfold_cuda_protenix: true,
    use_colabfold_cuda_esmfold2: true,
    use_colabfold_cuda_opendde: true,
    use_colabfold_cuda_bioemu2: false,
    use_colabfold_cuda_rfd4_proteina: true,
    opendde_cp_size: 1,
    gpu_id: 0,
]
def cfg = new ConfigBuilder().setBaseDir(root).setCurrentDir(root)
    .setHomeDir(home).setProfile('workstation_ryzen7960x')
    .setCliParams(mixedCli)
    .buildConfigObject()

// All 6 per-model params initialized cleanly in params block
assert cfg.params.containsKey('use_colabfold_cuda_protenix')
assert cfg.params.containsKey('use_colabfold_cuda_boltz2')
assert cfg.params.containsKey('use_colabfold_cuda_opendde')
assert cfg.params.containsKey('use_colabfold_cuda_esmfold2')
assert cfg.params.containsKey('use_colabfold_cuda_bioemu2')
assert cfg.params.containsKey('use_colabfold_cuda_rfd4_proteina')
assert cfg.params.containsKey('runtime_backend')

// R21: nv_compute_cache directory created eagerly alongside jit_cache_root
assert new File(expectedJit, 'nv_compute_cache').isDirectory()

def evalVal = { v, Map ctx, Map cfgParams = cfg.params ->
    if (v instanceof Closure) {
        def clone = v.clone()
        clone.delegate = [params: cfgParams] + ctx
        clone.resolveStrategy = Closure.DELEGATE_FIRST
        return clone.call().toString()
    }
    return v.toString()
}

def gpuClosure = cfg.process['withLabel:gpu'].containerOptions

// Boltz -> PyTorch boltz2.sif + /boltzcache (NOT colabfold_cuda.sif)
def boltzContainer = evalVal(cfg.process['withLabel:Boltz'].container, [:])
def boltzExt = evalVal(cfg.process['withLabel:Boltz'].ext.containerOptions, [:])
def boltzOpts = evalVal(cfg.process['withLabel:Boltz'].containerOptions, [task: [ext: [containerOptions: boltzExt, gpu_ids: null]]])
assert boltzContainer.endsWith('boltz2.sif') : "Boltz container: ${boltzContainer}"
assert boltzOpts.contains('/boltzcache') && !boltzOpts.contains('/cf_weights') : "Boltz opts: ${boltzOpts}"

// Protenix, ESMFold2, OpenDDE -> colabfold_cuda.sif + /cf_weights:ro
['withLabel:Protenix', 'withLabel:ESMFold2', 'withLabel:OpenDDE'].each { sel ->
    def container = evalVal(cfg.process[sel].container, [:])
    def extOpts = evalVal(cfg.process[sel].ext.containerOptions, [:])
    def opts = evalVal(gpuClosure, [task: [ext: [containerOptions: extOpts, gpu_ids: null]]])
    assert container.endsWith('colabfold_cuda.sif') : "${sel} container: ${container}"
    assert opts.contains('/cf_weights:ro') : "${sel} opts: ${opts}"
    assert opts.count(expectedJitBind) == 1 : "${sel} jit bind count: ${opts}"
    assert opts.count('--env CUDA_CACHE_PATH=/cache/jit/nv_compute_cache') == 1 : "${sel} CUDA_CACHE_PATH: ${opts}"
    assert opts.count('--env CUDA_CACHE_MAXSIZE=2147483648') == 1 : "${sel} CUDA_CACHE_MAXSIZE: ${opts}"
    assert opts.count('--env CUDA_MODULE_LOADING=LAZY') == 1 : "${sel} CUDA_MODULE_LOADING: ${opts}"
}

// BioEmu2 -> PyTorch bioemu2.sif
def bioContainer = evalVal(cfg.process['withLabel:BioEmu2'].container, [:])
assert bioContainer.endsWith('bioemu2.sif') : "BioEmu2 container: ${bioContainer}"

// R21 across all remaining GPU labels + standalone withLabel:gpu (no duplication!)
[
    'withLabel:Boltz',
    'withLabel:BoltzCP',
    'withLabel:ConforNetsCanonical',
    'withLabel:Foundry',
    'withLabel:BoltzGen',
    'withLabel:Complexa',
    'withLabel:LaProteina',
    'withLabel:DISCO',
    'withLabel:Caliby',
    'withLabel:PPIFlow',
    'withLabel:BioEmu2',
    'withName:CanonicalBioEmu2Ensemble',
].each { sel ->
    def extOpts = evalVal(cfg.process[sel].ext.containerOptions, [:])
    def rendered = evalVal(gpuClosure, [task: [ext: [containerOptions: extOpts, gpu_ids: null]]])
    assert rendered.count(expectedJitBind) == 1 : "${sel} jit bind: ${rendered}"
    assert rendered.count('--env CUDA_CACHE_PATH=/cache/jit/nv_compute_cache') == 1 : "${sel} cache path: ${rendered}"
    assert rendered.count('--env CUDA_CACHE_MAXSIZE=2147483648') == 1 : "${sel} cache maxsize: ${rendered}"
    assert rendered.count('--env CUDA_MODULE_LOADING=LAZY') == 1 : "${sel} lazy: ${rendered}"
}

// Standalone label 'gpu' without ext.containerOptions also gets R21 env + jit bind ONCE
def standaloneGpu = evalVal(gpuClosure, [task: [ext: [containerOptions: '', gpu_ids: null]]])
assert standaloneGpu.count(expectedJitBind) == 1 : "standalone gpu: ${standaloneGpu}"
assert standaloneGpu.count('--env CUDA_CACHE_PATH=/cache/jit/nv_compute_cache') == 1
assert standaloneGpu.count('--env CUDA_CACHE_MAXSIZE=2147483648') == 1
assert standaloneGpu.count('--env CUDA_MODULE_LOADING=LAZY') == 1

// 2. OpenDDE CP > 1 forces fallback to opendde.sif even if use_colabfold_cuda_opendde=true
def cpCfg = new ConfigBuilder().setBaseDir(root).setCurrentDir(root)
    .setHomeDir(home).setProfile('workstation_ryzen7960x')
    .setCliParams([use_colabfold_cuda_opendde: true, opendde_cp_size: 2, gpu_id: 0])
    .buildConfigObject()
def cpContainer = evalVal(cpCfg.process['withLabel:OpenDDE'].container, [:], cpCfg.params)
assert cpContainer.endsWith('opendde.sif') : "OpenDDE CP=2 container: ${cpContainer}"

println 'UNIVERSAL_CONFIG_OK'
""",
        encoding="utf-8",
    )

    proc = subprocess.run(
        [java, "-cp", jar, "groovy.ui.GroovyMain", str(runner), str(REPO_ROOT), str(tmp_path), str(jit_dir)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "UNIVERSAL_CONFIG_OK" in proc.stdout


# ---------------------------------------------------------------------------
# C3 — Closed hardcoded PyTorch leaves (binder_blind_pose.nf & predict_target_complex.nf)
# ---------------------------------------------------------------------------


def test_binder_blind_pose_and_predict_target_complex_leaves_closed() -> None:
    blind_nf = (REPO_ROOT / "modules" / "binder_blind_pose.nf").read_text(encoding="utf-8")
    assert 'container "${params.container_dir}/esmfold2.sif"' not in blind_nf
    assert "label 'ESMFold2'" in blind_nf
    assert "use_colabfold_cuda_esmfold2" in blind_nf
    assert "--use-colabfold-cuda" in blind_nf
    assert "--cf-weights-dir /cf_weights" in blind_nf
    assert "--cf-ccd /protenix_weights/common/components.cif" in blind_nf
    assert "run_binder_blind_pose.py" in blind_nf

    complex_nf = (REPO_ROOT / "modules" / "predict_target_complex.nf").read_text(encoding="utf-8")
    assert "label 'Boltz'" in complex_nf
    assert "use_colabfold_cuda_boltz2" in complex_nf
    assert "run_cf_boltz2_adapter.py" in complex_nf
    assert "--bundle /cf_weights/af3am-boltz2" in complex_nf
    assert "--ccd /protenix_weights/common/components.cif" in complex_nf
    assert "complex_model_0_summary_confidences.json" in complex_nf
    assert "confidence_complex_model_0.json" in complex_nf
    assert "run_boltz_wrapper.py" in complex_nf


# ---------------------------------------------------------------------------
# C5 — Single-container batched workflows & Nextflow 25.10.1 compile/preview checks
# ---------------------------------------------------------------------------


def test_batched_workflow_contracts_and_per_model_module_flags() -> None:
    region_nf = (REPO_ROOT / "workflows" / "region_redesign.nf").read_text(encoding="utf-8")
    for proc_name in (
        "process BatchRegionRedesignESMFold2",
        "process BatchRegionRedesignProtenix",
        "process BatchRegionRedesignOpenDDE",
    ):
        assert proc_name in region_nf
    assert "useColabfoldCudaForRegionRedesign" in region_nf
    assert "run_cf_esmfold2_adapter.py" in region_nf and "--request-file" in region_nf
    assert "run_cf_protenix_adapter.py" in region_nf
    assert "run_cf_opendde_adapter.py" in region_nf
    # Original single-item / PyTorch processes preserved
    assert "ESMFold2FromPdb(" in region_nf
    assert "ProtenixFromComplex(" in region_nf
    assert "OpenDDEFromComplex(" in region_nf

    sp_nf = (REPO_ROOT / "modules" / "structure_prediction.nf").read_text(encoding="utf-8")
    for proc_name in (
        "process BoltzFromSequenceBatchTask",
        "process BoltzFromSequenceWithMSABatchTask",
        "process BoltzFromComplexBatchTask",
        "workflow ProtenixSequenceDispatch",
        "workflow OpenDDESequenceDispatch",
        "workflow ESMFold2MSADispatch",
        "workflow ESMFold2SequenceDispatch",
        "workflow BoltzComplexDispatch",
        "workflow ProtenixComplexDispatch",
        "workflow OpenDDEComplexDispatch",
    ):
        assert proc_name in sp_nf
    assert "useColabfoldCudaForBoltz2" in sp_nf
    assert "boltzTaskBindingBase64(producer_meta.producer_artifact_id, 'BoltzFromSequenceTask')" in sp_nf
    assert "boltzTaskBindingBase64(producer_meta.producer_artifact_id, 'BoltzFromSequenceWithMSATask')" in sp_nf
    assert "boltzTaskBindingBase64(complex_name, 'BoltzFromComplex')" in sp_nf

    protenix_nf = (REPO_ROOT / "modules" / "protenix.nf").read_text(encoding="utf-8")
    assert "useColabfoldCudaForProtenix" in protenix_nf
    assert "process ProtenixPredictBatch" in protenix_nf
    assert "process ProtenixFromComplexBatch" in protenix_nf

    opendde_nf = (REPO_ROOT / "modules" / "opendde.nf").read_text(encoding="utf-8")
    assert "useColabfoldCudaForOpenDDE" in opendde_nf
    assert "process OpenDDEPredictBatch" in opendde_nf
    assert "process OpenDDEFromComplexBatch" in opendde_nf

    esmfold2_nf = (REPO_ROOT / "modules" / "esmfold2.nf").read_text(encoding="utf-8")
    assert "useColabfoldCudaForESMFold2" in esmfold2_nf
    assert "process ESMFold2MSAPredictBatch" in esmfold2_nf
    assert "process ESMFold2PredictBatch" in esmfold2_nf

    ab_batch_nf = (REPO_ROOT / "modules" / "antibody_batch.nf").read_text(encoding="utf-8")
    assert "resolveCfCudaForModel" in ab_batch_nf
    for mkey in ("'boltz2'", "'protenix'", "'esmfold2'", "'opendde'"):
        assert mkey in ab_batch_nf

    ab_denovo_nf = (REPO_ROOT / "workflows" / "antibody_denovo.nf").read_text(encoding="utf-8")
    assert "use_colabfold_cuda_boltz2" in ab_denovo_nf
    assert "use_colabfold_cuda_protenix" in ab_denovo_nf
    assert "use_colabfold_cuda_opendde" in ab_denovo_nf
    assert "use_colabfold_cuda_esmfold2" in ab_denovo_nf
    assert "runtime_backend" in ab_denovo_nf

    for cm_file, key in (
        ("modules/conformational_mapping_protenix.nf", "use_colabfold_cuda_protenix"),
        ("modules/conformational_mapping_opendde.nf", "use_colabfold_cuda_opendde"),
        ("modules/conformational_mapping_bioemu2.nf", "use_colabfold_cuda_bioemu2"),
    ):
        assert key in (REPO_ROOT / cm_file).read_text(encoding="utf-8"), cm_file


@pytest.mark.parametrize(
    ("pred_method", "cf_flag", "expected_batch_proc", "expected_single_proc"),
    [
        ("boltz", "use_colabfold_cuda_boltz2", "BoltzFromSequenceBatchTask", "BoltzFromSequenceTask"),
        ("protenix", "use_colabfold_cuda_protenix", "ProtenixPredictBatch", "ProtenixPredict"),
        ("opendde", "use_colabfold_cuda_opendde", "OpenDDEPredictBatch", "OpenDDEPredict"),
        ("esmfold2", "use_colabfold_cuda_esmfold2", "ESMFold2MSAPredictBatch", "ESMFold2MSAPredict"),
    ],
)
def test_nextflow_25_preview_routes_multi_entry_to_single_container_batch(
    tmp_path: Path,
    pred_method: str,
    cf_flag: str,
    expected_batch_proc: str,
    expected_single_proc: str,
) -> None:
    jar = os.environ.get("BMS_TEST_NEXTFLOW_JAR")
    java = _java17_bin()
    if not jar or not Path(jar).is_file() or not java:
        pytest.skip("BMS_TEST_NEXTFLOW_JAR or Java 17 not configured")

    batch_json = tmp_path / "batch.json"
    batch_json.write_text(
        json.dumps([
            {"sequence": "MQIFVKTLTGKTITLEVEPSDTI", "name": "seq_alpha"},
            {"sequence": "MKTAYIAKQRQISFVKSHFSRQD", "name": "seq_beta"},
        ]),
        encoding="utf-8",
    )
    out_dir = tmp_path / f"out_{pred_method}"
    work_dir = tmp_path / f"work_{pred_method}"
    nxf_home = tmp_path / f"nxf_{pred_method}"
    for d in (out_dir, work_dir, nxf_home):
        d.mkdir(parents=True)

    env = dict(os.environ)
    env.update({"NXF_HOME": str(nxf_home), "NXF_OFFLINE": "true", "NXF_DISABLE_CHECK_LATEST": "true"})

    cmd = [
        java, "-jar", jar, "run",
        str(REPO_ROOT / "workflows" / "structure_prediction.nf"),
        "-preview", "-offline",
        "-w", str(work_dir),
        "--code_root", str(REPO_ROOT),
        "--out_dir", str(out_dir),
        "--pred_method", pred_method,
        "--sequence_batch_json_path", str(batch_json),
        "--boltz_use_msa", "false",
        "--protenix_use_msa", "false",
        "--opendde_use_msa", "false",
        f"--{cf_flag}", "true",
    ]
    res = subprocess.run(cmd, cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=60)
    combined = f"{res.stdout}\n{res.stderr}"
    assert res.returncode == 0, combined
    assert expected_batch_proc in combined, combined
    assert f"WARN: Access to undefined parameter `{cf_flag}`" not in combined

    # Single-entry run must route cleanly to the original single-item process, NOT batch
    out_single = tmp_path / f"out_single_{pred_method}"
    work_single = tmp_path / f"work_single_{pred_method}"
    out_single.mkdir()
    work_single.mkdir()
    single_json = tmp_path / "single.json"
    single_json.write_text(
        json.dumps([{"sequence": "MQIFVKTLTGKTITLEVEPSDTI", "name": "seq_only"}]),
        encoding="utf-8",
    )
    cmd_single = [
        java, "-jar", jar, "run",
        str(REPO_ROOT / "workflows" / "structure_prediction.nf"),
        "-preview", "-offline",
        "-w", str(work_single),
        "--code_root", str(REPO_ROOT),
        "--out_dir", str(out_single),
        "--pred_method", pred_method,
        "--sequence_batch_json_path", str(single_json),
        "--boltz_use_msa", "false",
        "--protenix_use_msa", "false",
        "--opendde_use_msa", "false",
        f"--{cf_flag}", "true",
    ]
    res_single = subprocess.run(cmd_single, cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=60)
    combined_single = f"{res_single.stdout}\n{res_single.stderr}"
    assert res_single.returncode == 0, combined_single
    assert expected_single_proc in combined_single, combined_single


def test_nextflow_25_inspects_region_redesign_cleanly(tmp_path: Path) -> None:
    jar = os.environ.get("BMS_TEST_NEXTFLOW_JAR")
    java = _java17_bin()
    if not jar or not Path(jar).is_file() or not java:
        pytest.skip("BMS_TEST_NEXTFLOW_JAR or Java 17 not configured")

    nxf_home = tmp_path / "nxf_rr"
    nxf_home.mkdir()
    env = dict(os.environ)
    env.update({"NXF_HOME": str(nxf_home), "NXF_OFFLINE": "true", "NXF_DISABLE_CHECK_LATEST": "true"})

    res = subprocess.run(
        [java, "-jar", jar, "inspect", str(REPO_ROOT / "workflows" / "region_redesign.nf")],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    combined = f"{res.stdout}\n{res.stderr}"
    assert res.returncode == 0, combined


# ---------------------------------------------------------------------------
# C13 (R21) — NVIDIA ComputeCache across rfd4_proteina, frustratometer, ligandmpnn
# ---------------------------------------------------------------------------


def test_r21_compute_cache_env_and_binds_in_direct_apptainer_modules() -> None:
    required_tokens = (
        "nv_compute_cache",
        "CUDA_CACHE_PATH=/cache/jit/nv_compute_cache",
        "CUDA_CACHE_MAXSIZE=2147483648",
        "CUDA_MODULE_LOADING=LAZY",
        ":/cache/jit:rw",
    )
    for rel in (
        "modules/rfd4_proteina.nf",
        "modules/frustratometer.nf",
        "modules/ligandmpnn_design.nf",
        "modules/ligandmpnn_interface_context.nf",
    ):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        for token in required_tokens:
            assert token in text, f"{rel} missing {token}"

    # Verify all 3 --no-home --nv processes in frustratometer.nf carry R21 flags + /cache/jit:rw bind
    frustra_text = (REPO_ROOT / "modules" / "frustratometer.nf").read_text(encoding="utf-8")
    assert frustra_text.count("CUDA_CACHE_PATH=/cache/jit/nv_compute_cache") == 3
    assert frustra_text.count("CUDA_CACHE_MAXSIZE=2147483648") == 3
    assert frustra_text.count("CUDA_MODULE_LOADING=LAZY") == 3
    assert frustra_text.count(":/cache/jit:rw") == 3


def test_rfd4_proteina_cf_cuda_branch_passes_r21_compute_cache_via_nextflow(tmp_path: Path) -> None:
    jar = os.environ.get("BMS_TEST_NEXTFLOW_JAR")
    java = _java17_bin()
    if not jar or not Path(jar).is_file() or not java:
        pytest.skip("BMS_TEST_NEXTFLOW_JAR or Java 17 not configured")

    run = tmp_path / "rfd4_cf"
    run.mkdir()
    containers, weights = _create_fake_cf_install(run / "install")
    jit_cache = run / "worker jit's cache"
    jit_cache.mkdir()

    closure = run / "closure"
    closure.mkdir()
    (closure / "request.json").write_text(
        json.dumps({"mode": "generate", "settings": {"generation": {"args": {}}}}),
        encoding="utf-8",
    )
    (closure / "bindings.json").write_text("{}", encoding="utf-8")

    shimdir = run / "bin"
    shimdir.mkdir()
    shim = shimdir / "apptainer"
    shim.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        "out = pathlib.Path('rfd4_proteina')\n"
        "out.mkdir(exist_ok=True)\n"
        "(out / 'argv.json').write_text(json.dumps(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    shim.chmod(0o755)

    driver = run / "driver.nf"
    driver.write_text(
        f"include {{ RunRFD4Proteina }} from '{REPO_ROOT / 'modules' / 'rfd4_proteina.nf'}'\n"
        "workflow { RunRFD4Proteina(file(params.closure)) }\n",
        encoding="utf-8",
    )
    cfg = run / "offline.config"
    cfg.write_text(
        "process.executor='local'\nprocess.cpus=1\nprocess.memory='256 MB'\n"
        "process.shell=['/bin/bash','-euo','pipefail']\n",
        encoding="utf-8",
    )
    params = {
        "closure": str(closure),
        "out_dir": str(run / "published"),
        "cache_root": str(run / "cache"),
        "jit_cache_root": str(jit_cache),
        "code_root": str(REPO_ROOT),
        "weights_root": str(weights),
        "container_dir": str(containers),
        "colabfold_cuda_container_path": str(containers / "colabfold_cuda.sif"),
        "colabfold_cuda_weights": str(weights / "colabfold_cuda"),
        "use_colabfold_cuda": False,
        "use_colabfold_cuda_rfd4_proteina": True,
        "rfd4_proteina_bundle": str(run / "unused-bundle"),
        "gpu_id": 0,
    }
    params_file = run / "params.json"
    params_file.write_text(json.dumps(params), encoding="utf-8")

    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("NXF_", "BMS_SELECTED_IMAGE_", "BMS_RFD4_ORACLE_"))
    }
    env.update(
        {
            "PATH": str(shimdir) + os.pathsep + env.get("PATH", ""),
            "NXF_OFFLINE": "true",
            "NXF_DISABLE_CHECK_LATEST": "true",
            "NXF_HOME": str(run / "nxf-home"),
            "TMPDIR": str(run / "tmp"),
        }
    )
    (run / "nxf-home").mkdir()
    (run / "tmp").mkdir()

    res = subprocess.run(
        [
            java,
            "--add-opens=java.base/java.lang=ALL-UNNAMED",
            "--add-opens=java.base/java.util=ALL-UNNAMED",
            "--add-opens=java.base/java.nio=ALL-UNNAMED",
            f"-Djava.io.tmpdir={run / 'tmp'}",
            "-jar",
            jar,
            "-C",
            str(cfg),
            "run",
            str(driver),
            "-params-file",
            str(params_file),
            "-work-dir",
            str(run / "work"),
            "-ansi-log",
            "false",
        ],
        cwd=run,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    argv = json.loads((run / "published" / "collected" / "rfd4_proteina" / "argv.json").read_text(encoding="utf-8"))
    assert str(containers / "colabfold_cuda.sif") in argv
    assert "bms_rfd4.run_cf" in argv
    assert "BMS_JIT_CACHE_ROOT=/cache/jit" in argv
    assert "CUDA_CACHE_PATH=/cache/jit/nv_compute_cache" in argv
    assert "CUDA_CACHE_MAXSIZE=2147483648" in argv
    assert "CUDA_MODULE_LOADING=LAZY" in argv
    assert f"{jit_cache}:/cache/jit:rw" in argv
    assert (jit_cache / "nv_compute_cache").is_dir()
