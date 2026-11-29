"""Regression tests for Step 5: execution-target auth/status, model catalog 2d, and Family MSA remote execution 2e."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parent.parent
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))


def test_execution_targets_router_enforces_local_admin_gate():
    from routers.execution_targets import router
    from routers.system import _require_local_admin

    assert any(getattr(dep, "dependency", None) is _require_local_admin for dep in router.dependencies)
    local_req = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
    _require_local_admin(local_req)
    remote_req = SimpleNamespace(client=SimpleNamespace(host="203.0.113.99"))
    with pytest.raises(HTTPException) as exc:
        _require_local_admin(remote_req)
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_deactivate_and_dismiss_return_404_or_409_and_force_query(tmp_path):
    from database import Base, ExecutionTarget, Job
    from routers.execution_targets import deactivate_execution_target, dismiss_execution_target

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'api.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        with pytest.raises(HTTPException) as missing_deact:
            await deactivate_execution_target("vast:missing", force=False, session=session)
        assert missing_deact.value.status_code == 404

        with pytest.raises(HTTPException) as missing_dismiss:
            await dismiss_execution_target("vast:missing", session=session)
        assert missing_dismiss.value.status_code == 404

        target = ExecutionTarget(
            id="vast:2c-router",
            provider="vast",
            provider_instance_id="2c-router",
            name="Router 2c",
            state="ready",
            active=True,
            host="203.0.113.12",
            port=22,
            username="root",
            remote_root="/opt/bms",
            capabilities={},
            pricing={},
        )
        job = Job(
            id="job-unpulled-router",
            name="Unpulled",
            model_id="boltz2",
            mode="predict",
            status="awaiting_input",
            queue_status="completed",
            execution_target_id="vast:2c-router",
            remote_state="results_available",
            awaiting_input=True,
            awaiting_stage="remote_results",
            params={},
        )
        session.add_all([target, job])
        await session.commit()

        with pytest.raises(HTTPException) as blocked:
            await deactivate_execution_target("vast:2c-router", force=False, session=session)
        assert blocked.value.status_code == 409
        assert "unpulled" in blocked.value.detail.lower()

        forced = await deactivate_execution_target("vast:2c-router", force=True, session=session)
        assert forced.active is False
        assert forced.state == "inactive"

    await engine.dispose()


def test_2d_rf3_internal_only_and_antibody_pipeline_compatibility_only():
    from model_registry import get_registry

    registry = get_registry()
    assert registry.get_model("rf3") is None
    assert "rf3" not in {model.id for model in registry.list_models(enabled_only=False)}
    rf3_internal = registry.get_internal_model_definition("rf3")
    assert rf3_internal is not None
    assert rf3_internal.public_launch is False

    antibody = registry.get_model("antibody_denovo")
    assert antibody is not None
    pipeline_mode = next(m for m in antibody.modes if m.id == "antibody_denovo_pipeline")
    assert pipeline_mode.compatibility_only is True
    public_mode_ids = {m.id for m in antibody.modes if not m.compatibility_only}
    assert "antibody_denovo_pipeline" not in public_mode_ids
    assert "nanobody_binder" in public_mode_ids


@pytest.mark.asyncio
async def test_2e_family_msa_remote_compile_execute_and_ingest_end_to_end(tmp_path, monkeypatch):
    import paths
    from services import job_result_roots
    from component_runtime import SourceIdentity
    from database import Base, Job
    from model_registry import selected_execution_metadata
    from services.family_msa.project_adapters import FamilyMsaResultAdapter
    from services.family_msa.remote import family_msa_result_contract, ingest_remote_family_msa_results
    from services.nextflow import compile_nextflow_invocation
    from services.remote_execution.bundle import resolve_job_result_contract

    monkeypatch.setattr(paths, "get_results_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "get_data_root", lambda: tmp_path)
    monkeypatch.setattr(job_result_roots, "get_results_dir", lambda: tmp_path)

    payload = {
        "roster": {
            "molecule": "protein",
            "rows": [
                {"row_id": "row_00000001", "header": "seq1", "sequence": "ACDEFGHIK"},
                {"row_id": "row_00000002", "header": "seq2", "sequence": "ACDEYGHIK"},
            ],
        },
        "settings": {"engine": "mafft", "threads": 2, "strategy": "fft_ns_2"},
    }
    output_dir = tmp_path / "job-family-remote"
    output_dir.mkdir(parents=True)

    source_identity = SourceIdentity(revision="a" * 40, tree="b" * 40)
    preview = compile_nextflow_invocation(
        "family_msa_protein",
        "family_msa",
        payload,
        str(output_dir),
        job_id="job-family-remote",
        source_identity=source_identity,
        _preview_only=True,
    )
    assert preview.entrypoint == "workflows/family_msa.nf"
    assert not (output_dir / ".family_msa_request").exists()

    meta = selected_execution_metadata("family_msa_protein", "family_msa", payload, "workflows/family_msa.nf")
    assert meta.dependency_closure_complete
    assert any(dep.relative_path == "msa_engines.sif" for dep in meta.dependencies)

    invocation = compile_nextflow_invocation(
        "family_msa_protein",
        "family_msa",
        payload,
        str(output_dir),
        job_id="job-family-remote",
        source_identity=source_identity,
    )
    invocation.materialize_inputs(output_dir)
    request_dir = output_dir / ".family_msa_request"
    assert (request_dir / "input.fasta").is_file()
    assert (request_dir / "plan.json").is_file()
    assert "--family_msa_request_dir" in invocation.command

    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    fake_mafft = fake_bin / "mafft"
    fake_mafft.write_text("#!/bin/sh\ncat \"$#\" >/dev/null 2>&1 || true\nexec cat \"$(eval echo \\$$#)\"\n", encoding="utf-8")
    fake_mafft.chmod(fake_mafft.stat().st_mode | stat.S_IXUSR)

    remote_out = output_dir / "family_msa"
    env = {**os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"}
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts/run_family_msa_remote.py"),
            "--request-dir",
            str(request_dir),
            "--output-dir",
            str(remote_out),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert (remote_out / "alignment.fasta").is_file()
    assert json.loads((remote_out / "engine-result.json").read_text(encoding="utf-8"))["returncode"] == 0

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'family.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        job = Job(
            id="job-family-remote",
            name="Remote Family MSA",
            model_id="family_msa_protein",
            mode="family_msa",
            status="running",
            queue_status="running",
            execution_target_id="vast:msa-1",
            remote_attempt_id="attempt-msa-1",
            nextflow_run_id="remote:attempt-msa-1",
            output_dir=str(output_dir),
            params={**payload, "_family_msa_requested": payload},
        )
        assert resolve_job_result_contract(job) == family_msa_result_contract("family_msa_protein")
        session.add(job)
        await session.flush()

        ingestion = await ingest_remote_family_msa_results(session, job, output_dir)
        assert ingestion["returncode"] == 0
        job.status = "completed"
        job.queue_status = "completed"
        await session.commit()

        adapter = FamilyMsaResultAdapter("family_msa_protein", "protein_in_silico")
        receipt = await adapter.verify(session, job.id)
        roles = {item["role"] for item in receipt["metadata"]["artifacts"]}
        assert {"input", "alignment", "engine_log", "receipt"} <= roles

    await engine.dispose()
