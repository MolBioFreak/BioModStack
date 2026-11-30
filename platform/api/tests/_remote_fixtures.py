"""Shared offline remote-execution test fixtures and helpers (non-collected)."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from component_runtime import NativeInvocation, SelectedExecutionPlan, SourceIdentity, canonical_bytes
from database import Base, ExecutionTarget, Job, get_session
from model_registry import selected_execution_metadata
import paths
from routers import jobs
from scripts.lib import portable_inputs as portable
from services import nextflow
from services.remote_execution import bundle, cache, executor as ex, preloading, result_generation as gen
from services.remote_execution.contracts import RemoteAttemptStatus, RemoteResultManifest
from tools import bms_remote_worker as worker

ROOT = Path(__file__).resolve().parents[3]


# ---------------------------------------------------------------------------
# Durable remote lifecycle SQLite store & receipt helpers
# (extracted from test_remote_lifecycle_gaps.py / test_remote_return_policy_recovery.py)
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def store(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'state.sqlite'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(ex, "async_session", factory)
    monkeypatch.setattr(ex, "get_data_root", lambda: tmp_path)
    async with factory() as s:
        s.add(
            Job(
                id="job",
                name="job",
                model_id="boltz2",
                mode="predict",
                params={},
                status="running",
                queue_status="running",
                execution_target_id="target",
                execution_source_revision="a" * 40,
                execution_source_tree="b" * 40,
                execution_bundle_sha256="c" * 64,
                nextflow_run_id="remote:attempt",
                remote_attempt_id="attempt",
                remote_state="running",
            )
        )
        s.add(
            ExecutionTarget(
                id="target",
                provider="vast",
                provider_instance_id="1",
                leased_job_id="job",
                lease_acquired_at=datetime.utcnow(),
            )
        )
        await s.commit()
    yield factory
    await engine.dispose()


def lifecycle_invocation(command):
    """Typed handoff for mocked lifecycle commands, not a science compiler probe."""
    return NativeInvocation(
        model_id="boltz2",
        mode="predict",
        command=tuple(command),
        requested_json=b"{}",
        effective_json=b"{}",
        native_parameters_json=b"{}",
        source_identity=SourceIdentity("a" * 40, "b" * 40),
    )


async def preparing(store):
    async with store() as s:
        job = await s.get(Job, "job")
        job.status, job.queue_status = "queued", "preparing"
        job.remote_attempt_id = job.nextflow_run_id = None
        job.remote_state = "preparing"
        job.provenance = {"remote_execution_assignment": {"claimed_at": datetime.utcnow().isoformat() + "Z"}}
        await s.commit()


def receipt(state="succeeded", job_id="job", attempt_id="attempt"):
    return RemoteAttemptStatus(
        job_id=job_id,
        attempt_id=attempt_id,
        state=state,
        boot_id="test-boot",
        quiescent=True,
        exit_code=0,
        started_at=datetime.utcnow(),
        completed_at=datetime.utcnow(),
    )


async def policy(store, value):
    async with store() as session:
        job = await session.get(Job, "job")
        job.params = dict(job.params or {}, remote_result_policy=value)
        await session.commit()


def mounted(store):
    app = FastAPI()
    app.include_router(jobs.router, prefix="/api/jobs")

    async def session():
        async with store() as s:
            yield s

    app.dependency_overrides[get_session] = session
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


# ---------------------------------------------------------------------------
# Worker attempt & result generation helpers
# (extracted from test_remote_terminal_recovery.py / test_remote_result_generation.py)
# ---------------------------------------------------------------------------


def attempt(tmp_path, state="running", *, reboot=True):
    source = tmp_path / "bundle/source"
    source.mkdir(parents=True)
    archive = source / ".bms-source.tar"
    archive.write_bytes(b"isolated source archive fixture")
    output = tmp_path / "results"
    output.mkdir()
    envelope = dict(
        schema="bms.remote-execution.v1",
        job_id="job",
        attempt_id="attempt",
        source_revision="a" * 40,
        source_tree="b" * 40,
        source_archive_sha256=worker.sha256_file(archive),
        files=[
            dict(
                relative_path="source/.bms-source.tar",
                size_bytes=archive.stat().st_size,
                sha256=worker.sha256_file(archive),
                mode=0o644,
            )
        ],
        working_directory=str(ROOT),
        output_directory=str(output),
        command=["never-run-science"],
        environment={"API_TOKEN": "private-fixture-value"},
    )
    worker.atomic_json(worker.envelope_path(tmp_path), envelope)
    value = worker.base_status(envelope, state)
    if state != "prepared":
        value["started_at"] = worker.utc_now()
    if reboot:
        value["boot_id"] = "previous-boot"
    worker.atomic_json(worker.status_path(tmp_path), value)
    (tmp_path / "nextflow.log").write_text("failure API_TOKEN=private-fixture-value\n")
    (tmp_path / "unrelated-secret.log").write_text("must not sweep")
    (output / "native.pdb").write_text("retained native bytes")
    return envelope


def job_at(root):
    return SimpleNamespace(
        id="job",
        remote_attempt_id="attempt",
        execution_target_id="target",
        execution_source_revision="a" * 40,
        execution_source_tree="b" * 40,
        execution_bundle_sha256="c" * 64,
        output_dir=str(root / "output"),
        child_output_dir=None,
        provenance={},
    )


def result_package(job, *, state="succeeded"):
    now = datetime.utcnow()
    status = RemoteAttemptStatus(
        job_id="job",
        attempt_id="attempt",
        state=state,
        boot_id="boot",
        quiescent=True,
        exit_code=0 if state == "succeeded" else 1,
        started_at=now,
        completed_at=now,
    )
    artifacts = [
        dict(relative_path=name, size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(), role="result")
        for name, data in [("first.txt", b"first"), ("second.txt", b"second")]
    ]
    assert status.exit_code is not None and status.completed_at is not None
    manifest = RemoteResultManifest(
        job_id=job.id,
        attempt_id=job.remote_attempt_id,
        source_revision=job.execution_source_revision,
        source_tree=job.execution_source_tree,
        execution_envelope_sha256=job.execution_bundle_sha256,
        artifacts=artifacts,
        exit_code=status.exit_code,
        completed_at=status.completed_at,
    )
    encoded = manifest.model_dump_json().encode()
    digest = hashlib.sha256(encoded).hexdigest()
    incoming = gen.staging_path(job, digest)
    incoming.mkdir(parents=True, exist_ok=True)
    (incoming / "result-manifest.json").write_bytes(encoded)
    (incoming / "first.txt").write_bytes(b"first")
    (incoming / "second.txt").write_bytes(b"second")
    return manifest, incoming, status.model_copy(update={"result_manifest_sha256": digest})


# ---------------------------------------------------------------------------
# Bundle relocation & compiler fixtures
# (extracted from test_remote_bundle_runtime_gaps.py)
# ---------------------------------------------------------------------------


def bundle_assignment_fixture(gpu_indices=(0,)):
    """Transport-only tests receive an explicit claim, not an admission bypass."""
    return {"remote_execution_assignment": {"lease_id": "fixture-lease", "gpu_indices": list(gpu_indices)}}


def bundle_metadata_fixture(*, runtime_assets=False):
    """Bounded transport projection of real reviewed native descriptors."""
    metadata = selected_execution_metadata(
        "protenix",
        "complex",
        {"pred_method": "protenix", "protenix_use_msa": False, "run_frustratometer": False},
        "workflows/complex_prediction.nf",
    )
    component = next(row for row in metadata.static_components if row.component_key == "PrepProtenixComplex")
    dependencies = set(component.dependency_ids)
    roles = set((*component.input_role_ids, *component.output_role_ids))
    metadata = replace(
        metadata,
        static_components=(component,),
        dynamic_templates=(),
        dependencies=tuple(
            row
            for row in metadata.dependencies
            if row.logical_id in dependencies or (runtime_assets and row.kind in {"image", "weights"})
        ),
        artifact_roles=tuple(row for row in metadata.artifact_roles if row.role_id in roles),
        external_services=(),
        result_contract_json=b"{}",
    )
    assert metadata.complete
    return metadata


@pytest.fixture
def package(tmp_path, monkeypatch):
    roots = {
        key: tmp_path / "controller" / key
        for key in ("data", "inputs", "results", "weights", "containers", "repo", "runtime")
    }
    for path in roots.values():
        path.mkdir(parents=True)
    for name, key in [
        ("get_data_root", "data"),
        ("get_code_root", "repo"),
        ("get_inputs_dir", "inputs"),
        ("get_results_dir", "results"),
        ("get_weights_root", "weights"),
        ("get_container_dir", "containers"),
    ]:
        monkeypatch.setattr(bundle, name, lambda key=key: roots[key])
    release = roots["runtime"] / "releases/r1"
    base = release / "python-runtime"
    from python_runtime_fixture import copy_python_base

    copy_python_base(base)
    venv = release / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").symlink_to(base / "bin" / f"python{sys.version_info.major}.{sys.version_info.minor}")
    (venv / "bin/python3").symlink_to("python")
    (venv / "pyvenv.cfg").write_text(f"home = {base}/bin\ninclude-system-site-packages = false\n")
    import packaging

    site = venv / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    site.mkdir(parents=True)
    shutil.copytree(Path(packaging.__file__).parent, site / "packaging", ignore=shutil.ignore_patterns("__pycache__"))
    (venv / "bin/probe").write_text(
        f'#!{sys.executable}\nimport json,packaging; print(json.dumps({{"dependency": packaging.__version__}}))\n'
    )
    (venv / "bin/probe").chmod(0o755)
    current = roots["runtime"] / "current"
    current.symlink_to("releases/r1", target_is_directory=True)
    launcher = roots["runtime"] / "nextflow"
    launcher.write_text('#!/bin/sh\nprintf "compiler-only Nextflow fixture must not execute\\n" >&2\nexit 125\n')
    launcher.chmod(0o755)
    monkeypatch.setenv("BMS_NEXTFLOW_BIN", str(launcher))
    for key in (
        "BMS_PROTENIX_CONTAINER_PATH",
        "BMS_CM_CONFORNETS_CONTAINER_PATH",
        "BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF",
        "BMS_RUNTIME_IMAGE_STORE",
        "BMS_RUNTIME_IMAGE_LANE",
    ):
        monkeypatch.delenv(key, raising=False)
    (roots["containers"] / "pytorch_frustratometer.sif").write_bytes(b"fixture-image-not-executed")
    monkeypatch.setenv("BMS_CM_API_RUNTIME_DIR", str(roots["runtime"]))
    monkeypatch.setenv("BMS_API_PYTHON", str(current / "venv/bin/python"))
    monkeypatch.setenv("BMS_REMOTE_API_BASE_URL", "https://bms.example.invalid")
    (roots["containers"] / "protenix.sif").write_bytes(b"image-not-executed")
    (roots["weights"] / "protenix").mkdir()
    for member in (
        "checkpoint/protenix-v2.pt",
        "common/components.cif",
        "common/components.cif.rdkit_mol.pkl",
        "common/clusters-by-entity-40.txt",
        "common/obsolete_release_date.csv",
    ):
        path = roots["weights"] / "protenix" / member
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"offline dependency fixture; not model data")
    seq = roots["inputs"] / "seq.fasta"
    seq.write_text(">A\nAAAA\n")
    (roots["repo"] / "main.nf").write_text("workflow {}\n")
    for name in (
        "nextflow.config",
        "platform/api/tools/bms_container.py",
        "platform/api/tools/bms_nextflow.sh",
        "platform/api/tools/bms_nextflow_singularity.py",
        "scripts/lib/__init__.py",
        "scripts/lib/shared_runtime_images.py",
        "scripts/lib/runtime_image_lifecycle.py",
        "scripts/lib/runtime_image_views.py",
        "scripts/lib/container_runtime.py",
    ):
        destination = roots["repo"] / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, destination)
    monkeypatch.setattr(bundle, "current_source_identity", lambda *_: ("a" * 40, "b" * 40))
    monkeypatch.setattr(SourceIdentity, "from_checkout", lambda *_: SourceIdentity("a" * 40, "b" * 40))
    monkeypatch.setattr(bundle, "_git", lambda *_: "b" * 40)
    real_run = subprocess.run

    def archive(argv, **kwargs):
        if argv[:2] == ["git", "archive"]:
            with tarfile.open(fileobj=kwargs["stdout"], mode="w") as tar:
                for member in sorted(roots["repo"].rglob("*")):
                    if member.is_file():
                        tar.add(member, arcname=member.relative_to(roots["repo"]).as_posix())
            return SimpleNamespace(returncode=0)
        return real_run(argv, **kwargs)

    monkeypatch.setattr(bundle.subprocess, "run", archive)
    monkeypatch.setattr(bundle, "resolve_job_result_contract", lambda job: {})
    output = roots["results"] / "job"
    command = [
        "nextflow",
        "run",
        str(roots["repo"] / "main.nf"),
        "-w",
        str(roots["data"] / "work"),
        "--out_dir",
        str(output),
        "--input",
        str(seq),
        "--protenix_msa_backend",
        "colabfold_api",
        "--weights_root",
        str(roots["weights"]),
        "--container_dir",
        str(roots["containers"]),
        "--data_root",
        str(roots["data"]),
        "--code_root",
        str(roots["repo"]),
        "--api_python",
        str(current / "venv/bin/python"),
        "--msa_cache_dir",
        str(roots["data"] / "cache"),
        "--msa_local_db",
        str(roots["data"] / "absent-offline"),
        "--alphafold_params",
        "/ignored/default/af2",
        "--boltz_models",
        str(roots["weights"] / "boltz"),
        "--protenix_use_msa",
        "false",
    ]
    job = SimpleNamespace(
        id="job",
        model_id="protenix",
        mode="predict",
        child_output_dir=None,
        output_dir=str(output),
        lineage_root_job_id=None,
        parent_job_id=None,
        execution_source_revision="a" * 40,
        execution_source_tree="b" * 40,
        params={
            "protenix_msa_backend": "local",
            "alphafold_params": "/ignored/original",
            "boltz_models": str(roots["data"] / "unrelated"),
        },
        provenance=bundle_assignment_fixture(),
        assigned_gpu=0,
    )
    target = SimpleNamespace(id="target", remote_root=str(tmp_path / "remote"))
    for name, value in {
        "BMS_HOME": roots["repo"],
        "BMS_DATA": roots["data"],
        "BMS_WEIGHTS": roots["weights"],
        "BMS_CONTAINER_DIR": roots["containers"],
        "BMS_WORK": roots["data"] / "work",
        "BMS_MSA_CACHE": roots["data"] / "cache",
        "BMS_COLABFOLD_DB": roots["data"] / "absent-offline",
    }.items():
        monkeypatch.setenv(name, str(value))
    from services import gpu_config

    monkeypatch.setattr(gpu_config, "read_scheduler_config", lambda: {})
    native = dict(
        input=str(seq),
        protenix_msa_backend="colabfold_api",
        protenix_use_msa=False,
        weights_root=str(roots["weights"]),
        container_dir=str(roots["containers"]),
        data_root=str(roots["data"]),
        code_root=str(roots["repo"]),
        api_python=str(current / "venv/bin/python"),
        msa_cache_dir=str(roots["data"] / "cache"),
        msa_local_db=str(roots["data"] / "absent-offline"),
        alphafold_params="/ignored/default/af2",
        boltz_models=str(roots["weights"] / "boltz"),
        out_dir=str(output),
        work_dir=str(roots["data"] / "work"),
    )
    job.native_invocation = replace(
        NativeInvocation.capture(
            model_id=job.model_id,
            mode=job.mode,
            command=command,
            requested=native,
            effective=native,
            native_parameters=native,
            entrypoint="main.nf",
        ),
        source_identity=SourceIdentity("a" * 40, "b" * 40),
    )
    invocation = job.native_invocation
    assert invocation.source_identity is not None and invocation.entrypoint is not None
    metadata = bundle_metadata_fixture(runtime_assets=True)
    job.native_invocation = replace(
        invocation,
        execution_plan=SelectedExecutionPlan(
            source_identity=invocation.source_identity,
            workflow="fixture",
            model_id=invocation.model_id,
            mode=invocation.mode,
            entrypoint=invocation.entrypoint,
            requested_json=invocation.requested_json,
            effective_json=invocation.effective_json,
            native_parameters_json=invocation.native_parameters_json,
            metadata=metadata,
        ),
    )
    job.native_invocation.materialize_inputs(output)
    return roots, release, job, target, command


def compile_native(job, params):
    invocations = []
    argv = nextflow.build_nextflow_command(
        job.model_id,
        job.mode,
        params,
        job.output_dir,
        job_id=job.id,
        materialize_inputs=False,
        native_invocations=invocations,
    )
    assert len(invocations) == 1
    job.native_invocation = replace(invocations[0], source_identity=SourceIdentity("a" * 40, "b" * 40))
    plan = job.native_invocation.execution_plan
    assert plan is not None
    for dependency in plan.dependencies:
        if dependency.kind == "support_tool":
            relative = dependency.relative_path
            assert relative is not None
            destination = bundle.get_code_root() / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, destination)
    job.native_invocation.materialize_inputs(Path(job.output_dir))
    assert tuple(argv) == job.native_invocation.command
    return argv


# ---------------------------------------------------------------------------
# Provisioning, support-receipt, review-gate, and domain compiler helpers
# (extracted from non-CI donor files so external tests never import deleted files)
# ---------------------------------------------------------------------------


@pytest.fixture
def independent_assets(tmp_path, monkeypatch):
    containers, weights = tmp_path / "containers", tmp_path / "weights"
    containers.mkdir()
    (weights / "protenix").mkdir(parents=True)
    (containers / "protenix.sif").write_bytes(b"controlled test image")
    (weights / "protenix" / "model.pt").write_bytes(b"controlled test weights")
    monkeypatch.setattr(paths, "get_container_dir", lambda: containers)
    monkeypatch.setattr(paths, "get_weights_root", lambda: weights)
    from services.remote_execution.images import IMAGE_SELECTORS

    for _, selector in IMAGE_SELECTORS.values():
        monkeypatch.delenv(selector, raising=False)
    monkeypatch.setenv("BMS_RUNTIME_IMAGE_STORE", str(tmp_path / "image-store"))
    data = tmp_path / "data"
    monkeypatch.setenv("BMS_DATA", str(data))
    monkeypatch.setenv("BMS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    for module in (paths, bundle, cache):
        monkeypatch.setattr(module, "get_data_root", lambda: data)
    monkeypatch.setattr(bundle, "get_container_dir", lambda: containers)
    monkeypatch.setattr(bundle, "get_weights_root", lambda: weights)
    identity = ("a" * 40, "b" * 40)
    monkeypatch.setattr(cache, "current_source_identity", lambda *args: identity)
    monkeypatch.setattr(preloading, "current_source_identity", lambda *args: identity)

    def archive(repo, data_root, revision, destination, *, extract=False):
        import gzip

        assert revision == identity[0] and not extract
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as tar:
            member = tarfile.TarInfo("fixture.txt")
            payload = b"inert offline source fixture"
            member.size = len(payload)
            tar.addfile(member, io.BytesIO(payload))
        payload = gzip.compress(stream.getvalue(), mtime=0)
        destination.mkdir(parents=True, exist_ok=True)
        (destination / ".bms-source.tar.gz").write_bytes(payload)
        return hashlib.sha256(payload).hexdigest()

    monkeypatch.setattr(cache, "_staged_source_archive", archive)
    return containers, weights


@pytest.fixture
def receipt_payload(tmp_path):
    from biomodstack_python_prerequisites import support_members

    root = tmp_path / "support"
    (root / "python-runtime/bin").mkdir(parents=True)
    (root / "venv/bin").mkdir(parents=True)
    python = root / "python-runtime/bin/python"
    python.write_bytes(b"inert interpreter")
    python.chmod(0o555)
    (root / "venv/bin/python").symlink_to("../../python-runtime/bin/python")
    (root / "venv/.venv").symlink_to(".")
    members = support_members(root / "venv", root / "python-runtime", normalize=False)
    receipt_doc = dict(
        payload_root=str(root),
        members=members,
        published_member_manifest_sha256=hashlib.sha256(
            json.dumps(members, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
    )
    (root / "support-payload.json").write_text(json.dumps(receipt_doc))
    return root


REVIEW_PDB = (
    "ATOM      1  N   ALA A   1       0.000   0.000   0.000  1.00 90.00           N\n"
    "ATOM      2  CA  ALA A   1       1.450   0.000   0.000  1.00 90.00           C\nEND\n"
)


def retrieved_review_root(tmp_path, checkpoint):
    root = tmp_path / "review-root"
    for item in checkpoint["artifacts"]:
        path = root / item["relative_path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(REVIEW_PDB if path.suffix == ".pdb" else "{}")
    return root


ANTIBODY_CASES = [
    (
        "nanobody_binder",
        "protein_design",
        "RunBoltzGen",
        {
            "diffusion_method": "boltzgen",
            "run_boltzgen_only": True,
            "boltzgen_target_pdb_path": "/fixture/target.pdb",
            "boltzgen_mode": "nanobody_binder",
            "boltzgen_protocol": "nanobody-anything",
            "boltzgen_num_designs": 17,
            "boltzgen_batch_size": 3,
            "boltzgen_scaffold_length": "95-110",
            "boltzgen_cdr_h1_length": "6-8",
            "boltzgen_cdr_h2_length": "7-9",
            "boltzgen_cdr_h3_length": "12-17",
            "boltzgen_noise_scale": 0.83,
            "boltzgen_step_scale": 1.31,
            "boltzgen_checkpoint_mode": "both",
            "boltzgen_inverse_fold_num_sequences": 3,
            "boltzgen_inverse_fold_avoid": "C",
            "boltzgen_alpha": 0.13,
            "boltzgen_binding_site_residues": "T12,T15",
            "boltzgen_filter_biased": False,
            "boltzgen_parallel_mode": False,
            "stage_family": "boltzgen",
            "stage_mode": "nanobody_binder",
            "run_frustratometer": False,
            "interactive_gating": False,
        },
    ),
    (
        "generator_backbone_refine",
        "ppiflow_generator_design",
        "RunPartialFlow",
        {
            "ppiflow_seed_complex_path": "/fixture/seed.pdb",
            "ppiflow_mode": "backbone_refine",
            "ppiflow_stage_mode": "generator_backbone_refine",
            "stage_family": "ppiflow",
            "stage_mode": "generator_backbone_refine",
            "ppiflow_samples_per_target": 7,
            "ppiflow_start_t": 0.61,
            "ppiflow_retry_limit": 3,
            "ppiflow_checkpoint": "seeded.ckpt",
            "ppiflow_require_anchors": False,
            "ppiflow_rotamer_enrichment_enabled": True,
            "ppiflow_rotamer_shell_cutoff": 7.5,
            "ppiflow_region_mode": "selected_cdrs",
            "ppiflow_selected_loops": "H1,H3",
            "ppiflow_objective_mode": "loop_epitope",
            "ppiflow_objective_threshold": -0.25,
            "maturation_redesign_enabled": False,
            "antibody_chains": "H",
            "antigen_chains": "T",
            "interactive_gating": False,
        },
    ),
]


def denovo_plan(
    params,
    *,
    entrypoint="denovo_generation",
    model="protein_modification_experimental",
    mode="de_novo_design",
):
    entrypoint_path = "workflows/" + entrypoint + ".nf"
    metadata = selected_execution_metadata(model, mode, params, entrypoint_path)
    return SelectedExecutionPlan(
        SourceIdentity("a" * 40, "b" * 40),
        Path(entrypoint_path).stem,
        model,
        mode,
        entrypoint_path,
        b"{}",
        b"{}",
        canonical_bytes(params),
        metadata,
    )


@pytest.fixture
def cad_roots(tmp_path, monkeypatch):
    roots = {key: tmp_path / key for key in ("data", "inputs", "results", "weights", "containers", "repo")}
    for root in roots.values():
        root.mkdir()
    for engine in ("disco", "laproteina"):
        (roots["containers"] / f"{engine}.sif").write_bytes(b"inert runtime fixture")
        (roots["weights"] / engine).mkdir()
        (roots["weights"] / engine / "checkpoint.bin").write_bytes(b"inert weight fixture")
    (roots["weights"] / "disco" / "DISCO.pt").write_bytes(b"inert weight fixture")
    hf_cache = roots["weights"] / "disco" / "huggingface" / "hub"
    hf_cache.mkdir(parents=True)
    (hf_cache / "fixture.bin").write_bytes(b"inert cache fixture")
    for getter, key in [
        ("get_data_root", "data"),
        ("get_inputs_dir", "inputs"),
        ("get_results_dir", "results"),
        ("get_weights_root", "weights"),
        ("get_container_dir", "containers"),
    ]:
        monkeypatch.setattr(paths, getter, lambda key=key: roots[key])
        monkeypatch.setattr(bundle, getter, lambda key=key: roots[key])
    monkeypatch.setattr(nextflow, "get_work_dir", lambda: roots["data"] / "work")
    monkeypatch.setattr(nextflow, "resolve_nextflow_executable", lambda: "nextflow")
    monkeypatch.delenv(portable.ENV, raising=False)
    for name in ("BMS_WEIGHTS", "BMS_RFD_MODELS", "BMS_AF2_MODELS", "BMS_BOLTZ_MODELS", "BMS_COLABFOLD_DB"):
        monkeypatch.setenv(name, str(roots["weights"]))
    return roots


def compile_cad(roots, params, public_model):
    model, mode = (
        ("protein_modification_experimental", "de_novo_design")
        if public_model
        else ("protein_cad_experimental", "design")
    )
    requested = dict(params)
    if public_model:
        requested["generator"] = requested["backend"]
    return nextflow.compile_nextflow_invocation(
        model,
        mode,
        requested,
        str(roots["results"] / "job"),
        job_id="portable-cad",
        source_identity=SourceIdentity("a" * 40, "b" * 40),
    )


def place_cad(roots, tmp_path, monkeypatch, invocation):
    refs = []
    _, placed_params = bundle.compile_remote_dependencies(
        invocation.model_id, invocation.mode, list(invocation.command), native_invocation=invocation
    )
    runtime = bundle._runtime_assets(
        invocation.model_id,
        invocation.mode,
        placed_params,
        selected_plan=invocation.execution_plan,
        only_kinds=frozenset({"image", "weights", "runtime_data"}),
    )
    assert runtime
    assets = bundle._input_assets(
        placed_params,
        native_invocation=invocation,
        repo_root=roots["repo"],
        runtime_paths={roots["weights"]},
        output_dir=roots["results"] / "job",
        references=refs,
    )
    worker_dir = tmp_path / "worker"
    records, transfers = [], []
    for source, relative in assets:
        prefix = "inputs/" + relative
        records.extend(
            bundle._input_records(source, prefix, native_invocation=invocation, output_dir=roots["results"] / "job")
        )
        transfers.append(bundle.TransferPlan(source, str(worker_dir / "bundle" / prefix)))
    transfer, record = bundle._write_portable_bindings(
        staging_root=roots["data"],
        remote_attempt=str(worker_dir),
        references=refs,
        input_transfers=transfers,
        input_records=records,
        remote_runtime=str(worker_dir / "runtime"),
        remote_results=str(worker_dir / "results"),
    )
    for item in [*transfers, transfer]:
        target = Path(item.remote_destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item.source, target)
    assert bundle._sha256_file(Path(transfer.remote_destination)) == record.sha256
    monkeypatch.setenv(portable.ENV, transfer.remote_destination)
    return refs, records, transfers
