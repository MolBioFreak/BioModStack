"""Family MSA remote E2E, ASGI local-admin auth enforcement, and model catalog exposure tests."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parent.parent
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))


@pytest.mark.asyncio
async def test_execution_targets_router_enforces_local_admin_gate_over_asgi(tmp_path):
    """Real ASGI HTTP test: remote client receives 403, loopback client passes auth gate."""
    from database import Base, ExecutionTarget, Job, get_session
    from routers.execution_targets import router

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'api.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    app = FastAPI()
    app.include_router(router, prefix="/api/execution-targets")

    async def _sessions():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = _sessions

    try:
        # Non-loopback client MUST be rejected with 403 before reaching any handler.
        async with AsyncClient(
            transport=ASGITransport(app=app, client=("203.0.113.99", 54321)),
            base_url="http://test",
        ) as remote_client:
            denied_catalog = await remote_client.get("/api/execution-targets/provision/catalog")
            assert denied_catalog.status_code == 403
            denied_deact = await remote_client.post("/api/execution-targets/vast:missing/deactivate")
            assert denied_deact.status_code == 403

        # Loopback client passes local-admin gate (200 on catalog; 404/409/200 on deactivate/dismiss).
        async with AsyncClient(
            transport=ASGITransport(app=app, client=("127.0.0.1", 54321)),
            base_url="http://test",
        ) as local_client:
            ok_catalog = await local_client.get("/api/execution-targets/provision/catalog")
            assert ok_catalog.status_code == 200
            assert (await local_client.post("/api/execution-targets/vast:missing/deactivate")).status_code == 404
            assert (await local_client.post("/api/execution-targets/vast:missing/dismiss")).status_code == 404

            async with session_factory() as session:
                session.add_all([
                    ExecutionTarget(
                        id="vast:2c-router", provider="vast", provider_instance_id="2c-router",
                        name="Router 2c", state="ready", active=True, host="203.0.113.12",
                        port=22, username="root", remote_root="/opt/bms", capabilities={}, pricing={},
                    ),
                    Job(
                        id="job-unpulled-router", name="Unpulled", model_id="boltz2", mode="predict",
                        status="awaiting_input", queue_status="completed", execution_target_id="vast:2c-router",
                        remote_state="results_available", awaiting_input=True, awaiting_stage="remote_results", params={},
                    ),
                ])
                await session.commit()

            blocked = await local_client.post("/api/execution-targets/vast:2c-router/deactivate")
            assert blocked.status_code == 409
            assert "unpulled" in blocked.json()["detail"].lower()

            forced = await local_client.post("/api/execution-targets/vast:2c-router/deactivate?force=true")
            assert forced.status_code == 200
            assert forced.json()["active"] is False and forced.json()["state"] == "inactive"
    finally:
        await engine.dispose()


def test_rf3_removed_and_antibody_pipeline_compatibility_only():
    from model_registry import get_registry

    registry = get_registry()
    assert registry.get_model("rf3") is None
    assert "rf3" not in {model.id for model in registry.list_models(enabled_only=False)}
    assert registry.get_internal_model_definition("rf3") is None

    antibody = registry.get_model("antibody_denovo")
    assert antibody is not None
    pipeline_mode = next(m for m in antibody.modes if m.id == "antibody_denovo_pipeline")
    assert pipeline_mode.compatibility_only is True
    public_mode_ids = {m.id for m in antibody.modes if not m.compatibility_only}
    assert "antibody_denovo_pipeline" not in public_mode_ids
    assert "nanobody_binder" in public_mode_ids


@pytest.mark.asyncio
async def test_family_msa_remote_compile_execute_and_ingest_end_to_end(tmp_path, monkeypatch):
    import paths
    from component_runtime import SourceIdentity
    from database import Base, Job
    from model_registry import selected_execution_metadata
    from services import job_result_roots
    from services.family_msa.project_adapters import FamilyMsaResultAdapter
    from services.family_msa.remote import family_msa_result_contract, ingest_remote_family_msa_results
    from services.nextflow import compile_nextflow_invocation
    from services.remote_execution.bundle import resolve_job_result_contract

    monkeypatch.setattr(paths, "get_results_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "get_data_root", lambda: tmp_path)
    monkeypatch.setattr(job_result_roots, "get_results_dir", lambda: tmp_path)
    launcher = tmp_path / "nextflow"
    launcher.write_text('#!/bin/sh\nexit 125\n', encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setenv("BMS_NEXTFLOW_BIN", str(launcher))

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
        "family_msa_protein", "family_msa", payload, str(output_dir),
        job_id="job-family-remote", source_identity=source_identity, _preview_only=True,
    )
    assert preview.entrypoint == "workflows/family_msa.nf"
    assert not (output_dir / ".family_msa_request").exists()

    meta = selected_execution_metadata("family_msa_protein", "family_msa", payload, "workflows/family_msa.nf")
    assert meta.dependency_closure_complete
    assert meta.complete, meta.blockers
    assert meta.blockers == ()
    assert json.loads(meta.result_contract_json) == family_msa_result_contract("family_msa_protein")
    assert any(dep.relative_path == "msa_engines.sif" for dep in meta.dependencies)

    invocation = compile_nextflow_invocation(
        "family_msa_protein", "family_msa", payload, str(output_dir),
        job_id="job-family-remote", source_identity=source_identity,
    )
    invocation.materialize_inputs(output_dir)
    request_dir = output_dir / ".family_msa_request"
    assert (request_dir / "input.fasta").is_file() and (request_dir / "plan.json").is_file()
    assert "--family_msa_request_dir" in invocation.command

    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    fake_mafft = fake_bin / "mafft"
    fake_mafft.write_text('#!/bin/sh\ncat "$#" >/dev/null 2>&1 || true\nexec cat "$(eval echo \\$$#)"\n', encoding="utf-8")
    fake_mafft.chmod(fake_mafft.stat().st_mode | stat.S_IXUSR)

    remote_out = output_dir / "family_msa"
    env = {**os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"}
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts/run_family_msa_remote.py"),
            "--request-dir", str(request_dir),
            "--output-dir", str(remote_out),
        ],
        env=env, capture_output=True, text=True, check=False,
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
            id="job-family-remote", name="Remote Family MSA", model_id="family_msa_protein", mode="family_msa",
            status="running", queue_status="running", execution_target_id="vast:msa-1",
            remote_attempt_id="attempt-msa-1", nextflow_run_id="remote:attempt-msa-1",
            output_dir=str(output_dir), params={**payload, "_family_msa_requested": payload},
        )
        assert resolve_job_result_contract(job) == family_msa_result_contract("family_msa_protein")
        session.add(job)
        await session.flush()

        ingestion = await ingest_remote_family_msa_results(session, job, output_dir)
        assert ingestion["returncode"] == 0
        job.status = job.queue_status = "completed"
        await session.commit()

        adapter = FamilyMsaResultAdapter("family_msa_protein", "protein_in_silico")
        receipt = await adapter.verify(session, job.id)
        roles = {item["role"] for item in receipt["metadata"]["artifacts"]}
        assert {"input", "alignment", "engine_log", "receipt"} <= roles

    await engine.dispose()


@pytest.mark.parametrize(
    ("model_id", "molecule", "seq1", "seq2"),
    [
        ("family_msa_protein", "protein", "ACDEFGHIK", "ACDEYGHIK"),
        ("family_msa_nucleic", "dna", "ACGTACGTAC", "ACGTTCGTAC"),
    ],
)
def test_family_msa_execution_plan_preview_admits_protein_and_nucleic(
    tmp_path, monkeypatch, model_id, molecule, seq1, seq2,
):
    import paths
    from schemas import JobCreate
    from services import job_requests
    from services.family_msa.remote import family_msa_result_contract
    from services.remote_execution.bundle import resolve_job_result_contract
    from types import SimpleNamespace

    monkeypatch.setattr(paths, "get_results_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "get_data_root", lambda: tmp_path)
    monkeypatch.setattr(paths, "get_inputs_dir", lambda: tmp_path)
    launcher = tmp_path / "nextflow"
    launcher.write_text("#!/bin/sh\nexit 125\n", encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setenv("BMS_NEXTFLOW_BIN", str(launcher))

    payload = {
        "roster": {
            "molecule": molecule,
            "rows": [
                {"row_id": "row_00000001", "header": "seq1", "sequence": seq1},
                {"row_id": "row_00000002", "header": "seq2", "sequence": seq2},
            ],
        },
        "settings": {"engine": "mafft", "threads": 2, "strategy": "fft_ns_2"},
    }
    preview = job_requests._execution_plan_preview(
        JobCreate(name=f"Preview {model_id}", model_id=model_id, mode="family_msa", params=payload)
    )
    assert preview["admissible"] is True, preview["blockers"]
    assert preview["blockers"] == []
    plan_contract = preview["plan"]["metadata"]["result_contract_json"]
    expected = family_msa_result_contract(model_id)
    assert plan_contract == expected
    assert resolve_job_result_contract(SimpleNamespace(model_id=model_id, mode="family_msa", provenance={})) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("returncode,expected_status,expected_error", [
    (0, "completed", None),
    (1, "failed", "mafft exited with status 1"),
])
async def test_family_msa_workflow_adapter_finalize_pulled_results_imports_job_status_cleanly(
    tmp_path, monkeypatch, returncode, expected_status, expected_error,
):
    from types import SimpleNamespace
    from services.family_msa import remote as family_msa_remote
    from services.remote_execution.workflow_contract import FamilyMsaWorkflowAdapter

    async def fake_ingest(session, job, local_output):
        return {"returncode": returncode, "error": expected_error}

    monkeypatch.setattr(family_msa_remote, "ingest_remote_family_msa_results", fake_ingest)
    job = SimpleNamespace(
        id="job-family-finalize",
        model_id="family_msa_protein",
        mode="family_msa",
        status="running",
        queue_status="running",
        error_message="stale",
        completed_at=None,
    )
    adapter = FamilyMsaWorkflowAdapter()
    action = await adapter.finalize_pulled_results(
        None,
        job,
        local_output=tmp_path,
        status=None,
        manifest=None,
        validation_context={},
        expected_run_id="run-1",
        expected_attempt_id="attempt-1",
    )
    assert action == "continue_standard"
    assert job.status == expected_status
    assert job.queue_status == expected_status
    assert job.error_message == expected_error
    assert job.completed_at is not None
