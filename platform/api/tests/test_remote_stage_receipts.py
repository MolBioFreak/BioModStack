"""Offline receipt contract tests; model execution is not exercised here."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

from services.remote_stage_receipts import (
    RECEIPT_DIRECTORY, canonical_bytes, validate_remote_stage_receipts,
    write_remote_stage_receipt,
)


@pytest.mark.parametrize('denial', [None, 'cpus', 'memory_bytes', 'scratch_bytes', 'devices', 'target'])
def test_worker_continuation_rebinds_actual_budget(tmp_path, monkeypatch, denial):
    from dataclasses import replace
    from component_runtime import ComponentRuntime, NativeInvocation, GeneratedInput, SourceIdentity
    from services import nextflow
    from tools import bms_remote_worker as worker
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    from scripts.lib.component_adapter import current_generation_context
    from scripts.open_stage_gate import open_component_gate
    identity = SourceIdentity(revision='a'*40, tree='b'*40)
    runtime = ComponentRuntime(tmp_path / 'ledger.sqlite', artifact_root=tmp_path,
        attempt_id='attempt', root_job_id='root', target_id='worker', lease_id='lease',
        source_identity=identity.__dict__)
    candidates = tmp_path / 'candidates'
    candidates.mkdir()
    (candidates / 'one.pdb').write_text('native fixture')
    checkpoint = open_component_gate(runtime, job_id='root', stage='review', payload={},
        directories={'candidate': candidates})
    runtime.claim_root(owner_id='owner', boot_id='boot')
    runtime.set_root_state('paused', owner_id='owner', boot_id='boot', quiescent=True)
    devices = [dict(gpu_index=3, gpu_uuid='GPU-worker')]
    previous = dict(gpu_ids=[3], required=dict(cpus=1, memory_bytes=1, scratch_bytes=999999),
        admission=dict(devices=devices))
    context = dict(target_id='worker', resources=previous, artifact_root=str(tmp_path),
        parent=dict(id='root', model_id='fixture', mode='run', params={}, output_dir=str(tmp_path)))
    runtime.context = context
    from component_runtime import NativeComponent, SelectedExecutionMetadata, SelectedExecutionPlan, canonical_bytes
    component = NativeComponent(component_key='native', authority='fixture:native', selection_json=b'{}',
        resources_json=canonical_bytes(dict(cpus=dict(value=4), memory=dict(value='12 GB'), gpu=dict(count=1))))
    metadata = SelectedExecutionMetadata('fixture', 'fixture', (component,), (), (), (), (), b'{}', None, None, ())
    plan = SelectedExecutionPlan(identity, 'fixture', 'fixture', 'run', 'fixture.nf',
        b'{}', b'{}', canonical_bytes({'out_dir': str(tmp_path)}), metadata)
    invocation = replace(NativeInvocation.capture(model_id='fixture', mode='run', command=['never-science'],
        requested={}, effective={}, native_parameters={'out_dir': str(tmp_path)}, entrypoint='fixture.nf',
        generated_inputs=[GeneratedInput('new.json', b'new')]), source_identity=identity, execution_plan=plan)
    admission = dict(schema='bms.target-resource-admission.v1', execution_target_id='worker', devices=devices,
        required=dict(cpus=1, memory_bytes=1, scratch_bytes=0),
        available=dict(cpus=8, memory_bytes=16*1024**3, scratch_bytes=3))
    if denial in ('cpus', 'memory_bytes', 'scratch_bytes'):
        admission['available'][denial] = 0
    elif denial == 'devices': admission['devices'] = [dict(gpu_index=3, gpu_uuid='replacement')]
    elif denial == 'target': admission['execution_target_id'] = 'other'
    worker.atomic_json(worker.envelope_path(tmp_path), {})
    status = dict(attempt_id='attempt', boot_id='boot', state='awaiting_input', quiescent=True)
    worker.atomic_json(worker.status_path(tmp_path), status)
    monkeypatch.setattr(worker, 'status', lambda _, **kwargs: status)
    monkeypatch.setattr(worker, 'boot_id', lambda: 'boot')
    monkeypatch.setattr(worker, '_component_checkpoint_runtime', lambda _: runtime)
    monkeypatch.setattr(nextflow, 'compile_component_checkpoint_continuation', lambda *args: invocation)
    spawned = []
    monkeypatch.setattr(worker.subprocess, 'Popen', lambda *a, **kw: spawned.append(a))
    kwargs = dict(attempt_id='attempt', expected_boot_id='boot', lease_id='lease', operation_id='review-op',
        checkpoint_id='root:review', checkpoint_sha256=checkpoint['checkpoint_sha256'],
        decision={'continue': True}, continuation_lease_id='new-lease', resource_admission=admission)
    if denial:
        rejected = worker.checkpoint_control(tmp_path, **kwargs)
        assert rejected['operation']['state'] == 'rejected'
        assert any(word in rejected['operation']['error'] for word in ('capacity', 'devices'))
        assert runtime.root_state()['state'] == 'paused'
        assert runtime.checkpoint_status('root:review')['decision'] is None
        assert not spawned and not (tmp_path / 'new.json').exists()
    else:
        worker.checkpoint_control(tmp_path, **kwargs)
        projected = current_generation_context(context, runtime.root_state())
        assert projected['resources']['required'] == dict(cpus=4, memory_bytes=12*1024**3, scratch_bytes=3)
        assert projected['resources']['admission']['required'] == projected['resources']['required']
        assert context['resources'] == previous and len(spawned) == 1
        assert (tmp_path / 'new.json').read_bytes() == b'new'


def test_component_gate_native_artifacts_and_annotation_are_bound_without_http(tmp_path, monkeypatch):
    import sys
    from component_runtime import ComponentRuntime, ResultReference
    code = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(code))
    from scripts import open_stage_gate as gate
    root = tmp_path / "artifacts"
    root.mkdir()
    candidate = tmp_path / "native"
    candidate.mkdir()
    (candidate / "candidate.pdb").write_text("native fixture bytes")
    annotation = tmp_path / "gate_post_fampnn_annotations.json"
    annotation.write_text('{"annotation_receipt": "native fixture"}')
    context = tmp_path / "context.json"
    context.write_text(json.dumps(dict(artifact_root=str(root), ledger_path=str(tmp_path / "ledger.sqlite"),
        attempt_id="attempt", root_job_id="root", target_id="worker", lease_id="lease")))
    monkeypatch.setenv("BMS_COMPONENT_CONTEXT", str(context))
    monkeypatch.setattr(gate.requests, "post", lambda *a, **kw: pytest.fail("checkpoint used HTTP"))
    monkeypatch.setattr(sys, "argv", ["gate", "--job_id", "root", "--stage", "post_fampnn",
        "--candidate_dir", str(candidate), "--payload_json", str(annotation), "--output", str(tmp_path / "gate.json")])
    assert gate.main() == 0
    runtime = ComponentRuntime(tmp_path / "ledger.sqlite", artifact_root=root,
        attempt_id="attempt", root_job_id="root", target_id="worker", lease_id="lease")
    status = runtime.pending_checkpoints()[0]
    refs = status["checkpoint"]["artifacts"]
    assert any(r["relative_path"].endswith(annotation.name) for r in refs)
    assert any(ResultReference(**r).resolve(root).read_bytes() == b"native fixture bytes" for r in refs)
    projection = gate.component_checkpoint_projection(runtime)[0]
    assert projection["checkpoint_sha256"] == status["checkpoint_sha256"]
    assert projection["stage"] == "post_fampnn"
    assert gate.main() == 0  # exact replay, never approval
    assert len(runtime.pending_checkpoints()) == 1
    with pytest.raises(ValueError, match="binding"):
        runtime.decide_checkpoint("root:post_fampnn", checkpoint_sha256="0" * 64,
                                  decision={"continue": True}, actor="explicit-reviewer")
    (candidate / "candidate.pdb").write_text("changed native bytes")
    with pytest.raises(ValueError, match="immutable"):
        gate.main()


def test_worker_pause_is_quiescent_not_result_ready_and_resume_is_fenced(tmp_path, monkeypatch):
    import ctypes
    from component_runtime import ComponentRuntime
    from tools import bms_remote_worker as worker
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    from scripts.open_stage_gate import open_component_gate
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "results"
    root.mkdir()
    candidates = tmp_path / "candidates"
    candidates.mkdir()
    (candidates / "one.pdb").write_text("native review fixture")
    runtime = ComponentRuntime(tmp_path / "ledger.sqlite", artifact_root=root,
        attempt_id="attempt", root_job_id="root", target_id="worker", lease_id="lease")
    checkpoint = open_component_gate(runtime, job_id="root", stage="review", payload={},
                                     directories={"candidate": candidates})
    runtime.claim_root(owner_id="fixture", boot_id="boot")
    runtime.set_root_state("paused", owner_id="fixture", boot_id="boot", quiescent=True)
    monkeypatch.setattr(worker, "boot_id", lambda: "boot")
    worker.atomic_json(worker.envelope_path(tmp_path), dict(attempt_id="attempt", job_id="root",
        output_directory=str(root), working_directory=str(tmp_path), command=["never-executed"]))
    worker.atomic_json(worker.status_path(tmp_path), dict(attempt_id="attempt", job_id="root",
        state="prepared", boot_id="boot"))
    monkeypatch.setattr(ctypes, "CDLL", lambda *a, **kw: SimpleNamespace(prctl=lambda *a: 0))
    monkeypatch.setattr(worker, "process_start_ticks", lambda pid: 10)
    monkeypatch.setattr(worker.subprocess, "Popen", lambda *a, **kw: SimpleNamespace(pid=123, poll=lambda: 75, wait=lambda: 75))
    joined = []
    monkeypatch.setattr(worker, "quiesce_writers", lambda status: joined.append(True) or True)
    monkeypatch.setattr(worker.os, "waitpid", lambda *a: (0, 0))
    def owned_runtime(envelope):
        assert joined
        return runtime
    monkeypatch.setattr(worker, "_component_checkpoint_runtime", owned_runtime)
    monkeypatch.setattr(worker, "build_result_manifest", lambda *a: pytest.fail("review published full results"))
    assert worker._supervise_owned(tmp_path) == 0
    status = worker.load_json(worker.status_path(tmp_path))
    assert status["state"] == "awaiting_input" and status["quiescent"]
    assert status["result_manifest_sha256"] is None
    monkeypatch.setattr(worker, "status", lambda path, **kwargs: status)
    kwargs = dict(attempt_id="attempt", expected_boot_id="boot", lease_id="lease", operation_id='review-op',
                  checkpoint_id="root:review", checkpoint_sha256=checkpoint["checkpoint_sha256"],
                  decision={"selected_artifacts": ["one.pdb"]}, continuation_lease_id="next-lease")
    with pytest.raises(RuntimeError, match="boot authority"):
        worker.checkpoint_control(tmp_path, **dict(kwargs, expected_boot_id="old-boot"))
    with pytest.raises(RuntimeError, match="artifact-set"):
        worker.checkpoint_control(tmp_path, **dict(kwargs, checkpoint_sha256="0" * 64))
    assert runtime.checkpoint_status("root:review")["decision"] is None


def test_checkpoint_edge_compiles_native_resume_and_runs_shared_adapter_once(tmp_path, monkeypatch):
    import sys
    from dataclasses import replace
    from component_runtime import ComponentRuntime, NativeInvocation, SourceIdentity
    from services import nextflow
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    from scripts.open_stage_gate import open_component_gate
    from scripts.lib.component_adapter import run_component_workflow
    import os
    monkeypatch.setattr(os, 'environ', os.environ.copy())
    root = tmp_path / "results"
    root.mkdir()
    candidates = tmp_path / "candidates"
    candidates.mkdir()
    (candidates / "one.pdb").write_text("native fixture")
    identity = {"revision": "a" * 40, "tree": "b" * 40}
    context = dict(attempt_id="attempt", root_job_id="root", target_id="worker", lease_id="lease",
        source_identity=identity, artifact_root=str(root), ledger_path=str(tmp_path / "ledger.sqlite"),
        working_directory=str(tmp_path), root_command=[sys.executable, "-c", "raise RuntimeError('original root replayed')"],
        parent=dict(id="root", model_id="antibody_design", mode="denovo", params={}, output_dir=str(root)))
    path = tmp_path / "context.json"
    path.write_text(json.dumps(context))
    runtime = ComponentRuntime(tmp_path / "ledger.sqlite", artifact_root=root,
        attempt_id="attempt", root_job_id="root", target_id="worker", lease_id="lease", source_identity=identity)
    checkpoint = open_component_gate(runtime, job_id="root", stage="post_fampnn", payload={},
                                     directories={"candidate": candidates})
    boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    runtime.claim_root(owner_id="predecessor", boot_id=boot)
    runtime.set_root_state("paused", owner_id="predecessor", boot_id=boot, quiescent=True)
    selected = [r["relative_path"] for r in checkpoint["checkpoint"]["artifacts"] if r["relative_path"].endswith(".pdb")]
    decision = {"selected_artifacts": selected}
    calls = []
    marker = tmp_path / 'recorder.txt'
    def native_compiler(model, mode, params, output, **kwargs):
        calls.append(params)
        command = [sys.executable, '-c', f"from pathlib import Path; p=Path({str(marker)!r}); p.write_text('resumed')"]
        return replace(NativeInvocation.capture(model_id=model, mode=mode, command=command,
            requested=params, effective=params, native_parameters={**params, "out_dir": str(output)}, entrypoint='fixture.nf'),
            source_identity=kwargs['source_identity'])
    monkeypatch.setattr(nextflow, 'compile_nextflow_invocation', native_compiler)
    # Harmless Python recorder is not a Nextflow task; resource-config tests own that boundary.
    from scripts.lib import component_adapter
    # This test records processes; real Nextflow resource conformance is separate.
    monkeypatch.setattr(component_adapter, 'resource_bound_command', lambda argv, *_: argv)

    invocation = nextflow.compile_component_checkpoint_continuation(context, checkpoint, decision)
    assert calls[0]['interactive_gate_continue'] is True
    assert calls[0]['fampnn_collected_pdbs'].startswith(str(root / '.bms-review' / 'selections'))
    kwargs = dict(checkpoint_sha256=checkpoint['checkpoint_sha256'], decision=decision, actor='reviewer',
                  boot_id=boot, invocation=invocation, continuation_lease_id='new-lease',
                  parent_snapshot=nextflow.component_checkpoint_parent_snapshot(invocation, context))
    with pytest.raises(ValueError, match='same-boot'):
        runtime.resume_checkpoint('root:post_fampnn', **dict(kwargs, boot_id='foreign-boot'))
    runtime.resume_checkpoint('root:post_fampnn', **kwargs)
    assert runtime.root_state()['state'] == 'resume_ready'
    assert run_component_workflow(path) == 0
    assert marker.read_text() == 'resumed'
    marker.unlink()
    assert run_component_workflow(path) == 0 and not marker.exists()
    assert runtime.root_state()['generation'] == 1
    with pytest.raises(ValueError, match='paused'):
        runtime.resume_checkpoint('root:post_fampnn', **kwargs)


@pytest.mark.parametrize('stage,model', [('post_boltzgen', 'boltzgen'), ('post_ppiflow_generator', 'ppiflow')])
def test_checkpoint_domain_uses_ordinary_native_refinement_policy(tmp_path, monkeypatch, stage, model):
    from routers import jobs
    from component_runtime import ResultReference
    from services import nextflow
    from dataclasses import replace
    from component_runtime import NativeInvocation, SourceIdentity, GeneratedInput, ComponentRuntime
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    from scripts.open_stage_gate import open_component_gate
    root = tmp_path / 'results'
    root.mkdir()
    candidates = tmp_path / 'candidates'
    candidates.mkdir()
    (candidates / 'one.pdb').write_text('retained native bytes')
    parent = dict(id='root', model_id=model, mode='nanobody', params={'framework_type': 'vhh',
        'seq_design_fampnn': True, 'interactive_gating': True, 'remote_result_policy': 'manual'},
        execution_target_id='worker', output_dir=str(root))
    runtime = ComponentRuntime(tmp_path / 'ledger.sqlite', artifact_root=root,
        attempt_id='attempt', root_job_id='root', target_id='worker', lease_id='lease')
    checkpoint = open_component_gate(runtime, job_id='root', stage=stage, payload={}, directories={'candidate': candidates})
    context = dict(parent=parent, artifact_root=str(root), attempt_id='attempt', root_job_id='root',
        target_id='worker', lease_id='lease', source_identity={'revision': 'a'*40, 'tree': 'b'*40})
    selected = [ref['relative_path'] for ref in checkpoint['checkpoint']['artifacts'] if ref['relative_path'].endswith('.pdb')]
    calls = []
    real_compiler = nextflow.compile_nextflow_invocation
    def compile_native(model, mode, params, output, **kwargs):
        calls.append((model, mode, params))
        return replace(NativeInvocation.capture(model_id=model, mode=mode, command=['true'],
            requested=params, effective=params, native_parameters={**params, "out_dir": str(output)}, entrypoint='fixture.nf',
            generated_inputs=[GeneratedInput('native-input.json', b'new generation')]), source_identity=kwargs['source_identity'])
    monkeypatch.setattr(nextflow, 'compile_nextflow_invocation', compile_native)
    invocation = nextflow.compile_component_checkpoint_continuation(context, checkpoint, {'selected_artifacts': selected})
    assert calls[0][0] == 'template_antibody_denovo'
    assert calls[0][2]['skip_rfantibody'] is True
    assert calls[0][2]['seq_design_fampnn'] is True
    assert calls[0][2]['interactive_gate_continue'] is True
    assert all(item.relative_path.startswith('.bms-review/selections/') for item in invocation.generated_inputs)
    assert not (root / 'native-input.json').exists()
    monkeypatch.setattr(nextflow, 'compile_nextflow_invocation', real_compiler)
    actual = nextflow.compile_component_checkpoint_continuation(context, checkpoint, {'selected_artifacts': selected})
    assert actual.execution_plan is not None
    assert actual.model_id == 'template_antibody_denovo'
    assert not (root / 'native-input.json').exists()


def test_paused_checkpoint_cancellation_uses_retained_quiescence(tmp_path, monkeypatch):
    from component_runtime import ComponentRuntime
    from tools import bms_remote_worker as worker
    runtime = ComponentRuntime(tmp_path / 'ledger.sqlite', artifact_root=tmp_path,
        attempt_id='attempt', root_job_id='root', target_id='worker', lease_id='lease')
    runtime.claim_root(owner_id='owner', boot_id='boot')
    runtime.set_root_state('paused', owner_id='owner', boot_id='boot', quiescent=True)
    worker.atomic_json(worker.envelope_path(tmp_path), dict(job_id='root', attempt_id='attempt'))
    worker.atomic_json(worker.status_path(tmp_path), dict(job_id='root', attempt_id='attempt',
        state='awaiting_input', boot_id='boot', quiescent=True))
    monkeypatch.setattr(worker, 'boot_id', lambda: 'boot')
    monkeypatch.setattr(worker, 'process_matches', lambda *args: False)
    monkeypatch.setattr(worker, '_component_checkpoint_runtime', lambda envelope: runtime)
    assert worker.cancel(tmp_path, 0)['state'] == 'cancelled'
    with pytest.raises(RuntimeError, match='cancel'):
        runtime.check_active()
    assert (tmp_path / 'ledger.sqlite').exists()


def test_component_gate_empty_artifacts_cannot_open(tmp_path, monkeypatch):
    from component_runtime import ComponentRuntime
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    from scripts.open_stage_gate import open_component_gate
    monkeypatch.chdir(tmp_path)
    runtime = ComponentRuntime(tmp_path / "ledger.sqlite", artifact_root=tmp_path,
        attempt_id="attempt", root_job_id="root", target_id="worker", lease_id="lease")
    with pytest.raises(ValueError, match="actual declared review artifacts"):
        open_component_gate(runtime, job_id="root", stage="review", payload={}, directories={})
    assert not runtime.pending_checkpoints()


@pytest.fixture
def remote(tmp_path, monkeypatch):
    attempt = str(uuid.uuid4())
    monkeypatch.setenv("BMS_REMOTE_EXECUTION", "1")
    monkeypatch.setenv("BMS_REMOTE_ATTEMPT_ID", attempt)
    monkeypatch.setenv("BMS_REMOTE_JOB_ID", "job-one")
    monkeypatch.setenv("BMS_REMOTE_OUTPUT_ROOT", str(tmp_path))
    monkeypatch.delenv("API_BASE_URL", raising=False)
    monkeypatch.delenv("BMS_STAGE_REPORT_TOKEN", raising=False)
    return tmp_path, attempt


def manifest(root, attempt):
    return SimpleNamespace(job_id="job-one", attempt_id=attempt, exit_code=0, artifacts=[
        SimpleNamespace(relative_path=p.relative_to(root).as_posix(),
                        size_bytes=p.stat().st_size,
                        sha256=hashlib.sha256(p.read_bytes()).hexdigest(), link_target=None)
        for p in root.rglob("*") if p.is_file()
    ])


def write(stage="protenix", status="complete", outputs=None):
    return write_remote_stage_receipt(job_id="job-one", stage=stage, status=status,
        outputs=outputs or [], job_root_relative=True)


def test_remote_receipts_canonical_immutable_and_manifest_bound(remote):
    root, attempt = remote
    (root / "structure.cif").write_text("fixture-only")
    write(status="start")
    receipt = write(outputs=["structure.cif"])
    assert receipt.read_bytes() == canonical_bytes(json.loads(receipt.read_bytes()))
    assert write(outputs=["structure.cif"]) == receipt
    with pytest.raises(ValueError, match="immutable"):
        write(status="failed")
    result = validate_remote_stage_receipts(output_root=root, job_id="job-one",
                                            attempt_id=attempt, manifest=manifest(root, attempt))
    assert {r["status"] for r in result} == {"start", "complete"}
    bound = manifest(root, attempt)
    (root / "structure.cif").write_text("tampered")
    with pytest.raises(ValueError, match="size|digest"):
        validate_remote_stage_receipts(output_root=root, job_id="job-one", attempt_id=attempt, manifest=bound)


@pytest.mark.parametrize("output", ["../outside", "/tmp/absolute", "a//b", "a/./b", "a\\b", ".bms-stage-receipts/a.json"])
def test_outputs_fail_closed(remote, output):
    with pytest.raises(ValueError):
        write(outputs=[output])


def test_receipt_job_attempt_closed_schema_and_missing_integrity(remote):
    root, attempt = remote
    receipt = write(status="not_requested")
    for key, value in [("job_id", "other"), ("attempt_id", str(uuid.uuid4())), ("unknown", True)]:
        original = receipt.read_bytes()
        payload = json.loads(original)
        payload[key] = value
        receipt.chmod(0o600)
        receipt.write_bytes(canonical_bytes(payload))
        with pytest.raises(ValueError):
            validate_remote_stage_receipts(output_root=root, job_id="job-one", attempt_id=attempt, manifest=manifest(root, attempt))
        receipt.write_bytes(original)
    bound = manifest(root, attempt)
    bound.artifacts.clear()
    with pytest.raises(ValueError, match="set"):
        validate_remote_stage_receipts(output_root=root, job_id="job-one", attempt_id=attempt, manifest=bound)


def test_symlink_and_unfinished_stage_rejected(remote, tmp_path):
    root, attempt = remote
    (root / "alias").symlink_to(root.parent)
    with pytest.raises(ValueError):
        write(outputs=["alias/outside"])
    (root / "alias").unlink()
    write(status="start")
    with pytest.raises(ValueError, match="no terminal"):
        validate_remote_stage_receipts(output_root=root, job_id="job-one", attempt_id=attempt, manifest=manifest(root, attempt))


def test_remote_reporter_does_not_call_http_or_require_credentials(remote, monkeypatch):
    reporter_path = Path(__file__).resolve().parents[3] / "scripts" / "stage_reporter.py"
    spec = importlib.util.spec_from_file_location("remote_test_reporter", reporter_path)
    assert spec is not None and spec.loader is not None
    reporter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reporter)
    def forbidden(*args, **kwargs):
        pytest.fail("remote stage reporter attempted HTTP")
    monkeypatch.setattr("requests.post", forbidden)
    monkeypatch.setattr("sys.argv", [str(reporter_path), "job-one", "pytorch_frustratometer", "not_requested"])
    reporter.main()
    assert (remote[0] / RECEIPT_DIRECTORY / "pytorch_frustratometer.terminal.json").exists()


def test_worker_manifest_includes_stage_receipts(remote):
    root, attempt = remote
    write(status="not_requested")
    worker_path = Path(__file__).resolve().parents[1] / "tools" / "bms_remote_worker.py"
    spec = importlib.util.spec_from_file_location("receipt_test_worker", worker_path)
    assert spec is not None and spec.loader is not None
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    attempt_dir = root / "attempt-metadata"
    attempt_dir.mkdir()
    (attempt_dir / "execution-envelope.json").write_text("{}")
    result = worker.build_result_manifest(attempt_dir, dict(output_directory=str(root),
        attempt_id=attempt, job_id="job-one", source_revision="a" * 40, source_tree="b" * 40), 0)
    record = next(a for a in result["artifacts"] if a["relative_path"].startswith(RECEIPT_DIRECTORY + "/"))
    assert record["sha256"] == hashlib.sha256((root / record["relative_path"]).read_bytes()).hexdigest()


@pytest.mark.asyncio
async def test_apply_uses_exact_session_and_preserves_scientific_ingestion(remote, monkeypatch):
    from unittest.mock import AsyncMock
    import sqlalchemy
    from services.remote_stage_receipts import apply_remote_stage_receipts
    root, attempt = remote
    write(stage="pytorch_frustratometer", status="not_requested")
    job = SimpleNamespace(id="job-one", remote_attempt_id=attempt,
        execution_target_id="target", remote_state="returning", status="awaiting_input",
        nextflow_run_id=f"remote:{attempt}", output_dir=str(root), child_output_dir=None,
        model_id="protenix", completed_stages=[], stage_outputs={}, provenance={}, current_stage=None)
    # Explicitly mocked attachment/flush; this is metadata unit coverage, not DB proof.
    session = SimpleNamespace(sync_session=object(), flush=AsyncMock())
    monkeypatch.setattr(sqlalchemy, "inspect", lambda obj: SimpleNamespace(session=session.sync_session))
    args = dict(session=session, job=job, attempt_id=attempt, output_root=root, manifest=manifest(root, attempt))
    assert await apply_remote_stage_receipts(**args) == 1
    assert job.completed_stages == []
    assert job.stage_outputs == {"pytorch_frustratometer": []}
    assert job.status == "awaiting_input"
    assert "stage_report_token_sha256" not in job.provenance
    job.remote_state = "results_available"
    with pytest.raises(ValueError, match="authority"):
        await apply_remote_stage_receipts(**args)
    job.remote_state = "returning"
    job.remote_attempt_id = str(uuid.uuid4())
    with pytest.raises(ValueError, match="authority"):
        await apply_remote_stage_receipts(**args)


def test_local_reporter_http_contract_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.delenv("BMS_REMOTE_EXECUTION", raising=False)
    monkeypatch.setenv("API_BASE_URL", "http://local.invalid")
    monkeypatch.setenv("BMS_STAGE_REPORT_TOKEN", "unit-fixture-token")
    reporter_path = Path(__file__).resolve().parents[3] / "scripts" / "stage_reporter.py"
    spec = importlib.util.spec_from_file_location("local_test_reporter", reporter_path)
    assert spec is not None and spec.loader is not None
    reporter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reporter)
    calls = []
    def post(url, **kwargs):
        calls.append((url, kwargs))
        return SimpleNamespace(status_code=200)
    monkeypatch.setattr("requests.post", post)
    monkeypatch.setattr("sys.argv", [str(reporter_path), "--job-root-relative", "local-job", "protenix", "complete", "final/model.cif"])
    reporter.main()
    assert calls == [("http://local.invalid/api/jobs/local-job/stage-complete", {
        "params": {"stage": "protenix"}, "json": ["final/model.cif"],
        "headers": {"Authorization": "Bearer unit-fixture-token"}, "timeout": 10})]


def test_stage_reads_once_but_checks_each_reference(remote, monkeypatch):
    from collections import Counter

    root, attempt = remote
    body, alias = root / "body", root / "alias"
    body.write_bytes(b"data")
    alias.hardlink_to(body)
    first = write(stage="first", outputs=["body"])
    second = write(stage="second", outputs=["body", "alias"])
    bound = manifest(root, attempt)
    args = dict(output_root=root, job_id="job-one", attempt_id=attempt, manifest=bound)
    opened = Counter()
    original_open = Path.open

    def count(path, mode="r", *args, **kwargs):
        if mode == "rb":
            opened[path] += 1
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", count)
    assert len(validate_remote_stage_receipts(**args)) == 2
    assert opened == {first: 1, second: 1, body: 1}
    alias_record = next(record for record in bound.artifacts if record.relative_path == "alias")
    alias_record.sha256 = "0" * 64
    with pytest.raises(ValueError, match="digest mismatch"):
        validate_remote_stage_receipts(**args)
    alias_record.sha256 = hashlib.sha256(b"data").hexdigest()
    body.write_bytes(b"edit")
    with pytest.raises(ValueError, match="digest mismatch"):
        validate_remote_stage_receipts(**args)


# ---------------------------------------------------------------------------
# Gate review row publication (folded from test_remote_gate_review_rows.py)
# ---------------------------------------------------------------------------

import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
import os
import sys
import threading
import time
from unittest.mock import AsyncMock

from fastapi import BackgroundTasks, FastAPI
from httpx import ASGITransport, AsyncClient
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from component_runtime import (
    ComponentRuntime,
    NativeComponent,
    NativeInvocation,
    SelectedExecutionMetadata,
    SelectedExecutionPlan,
    SourceIdentity,
    canonical_bytes as runtime_canonical_bytes,
)
from database import Base, Design, ExecutionTarget, Job, get_session
from routers import jobs as jobs_router
from services import job_control, job_submission, nextflow, stage_review
from services.remote_execution import executor as ex, result_generation as gen, targets, transport
from services.remote_execution.contracts import RemoteAttemptStatus, RemoteResultManifest
from tools import bms_remote_worker as worker
from _remote_fixtures import REVIEW_PDB, job_at, mounted, receipt, retrieved_review_root, store


_GATE_STAGE = "post_structure_validation"


@pytest_asyncio.fixture
async def gate_store(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'gate.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def _gate_checkpoint(names):
    folder = ".bms-review/abc/candidate"
    artifacts = [
        dict(
            component_id="gate-job",
            relative_path=f"{folder}/{name}.pdb",
            sha256="0" * 64,
            size_bytes=len(REVIEW_PDB),
            schema="bms.stage-review.candidate.v1",
        )
        for name in names
    ]
    artifacts.append(
        dict(
            component_id="gate-job",
            relative_path=".bms-review/abc/gate-payload.json",
            sha256="1" * 64,
            size_bytes=2,
            schema="bms.stage-review.control.v1",
        )
    )
    return dict(artifacts=artifacts, checkpoint_id="gate-job:" + _GATE_STAGE, checkpoint_sha256="2" * 64, stage=_GATE_STAGE)


def _gate_job(tmp_path, checkpoint):
    return Job(
        id="gate-job",
        name="remote gate",
        model_id="protein_modification_experimental",
        mode="region_redesign",
        status="awaiting_input",
        queue_status="completed",
        awaiting_input=True,
        awaiting_stage=_GATE_STAGE,
        output_dir=str(tmp_path / "out"),
        params={},
        awaiting_payload={"component_checkpoint": checkpoint},
    )


def _isolate_gate(monkeypatch):
    monkeypatch.setattr(stage_review, "refresh_gate_payload", lambda payload, _out: payload)
    monkeypatch.setattr(stage_review, "resolve_review_path", lambda value, _out=None: Path(value) if value else None)


@pytest.mark.asyncio
async def test_remote_gate_publishes_one_row_per_fetched_candidate(tmp_path, gate_store, monkeypatch):
    _isolate_gate(monkeypatch)
    checkpoint = _gate_checkpoint(["one", "two", "three"])
    root = retrieved_review_root(tmp_path, checkpoint)

    async def fetched(session, job, cp):
        assert cp == checkpoint
        return root

    monkeypatch.setattr(ex, "retrieve_remote_checkpoint_review", fetched)
    async with gate_store() as session:
        session.add(_gate_job(tmp_path, checkpoint))
        await session.commit()
        job = await session.get(Job, "gate-job")
        assert await ex.publish_remote_review_rows(session, job) == 3
        rows = (await session.scalars(select(Design).where(Design.job_id == "gate-job"))).all()
        assert sorted(row.name for row in rows) == ["one", "three", "two"]
        assert {row.source_stage for row in rows} == {_GATE_STAGE}


@pytest.mark.asyncio
async def test_a_failed_fetch_never_blocks_the_gate(tmp_path, gate_store, monkeypatch):
    _isolate_gate(monkeypatch)

    async def broken(*_args, **_kwargs):
        raise ex.RemoteExecutionError("worker unreachable")

    monkeypatch.setattr(ex, "retrieve_remote_checkpoint_review", broken)
    async with gate_store() as session:
        session.add(_gate_job(tmp_path, _gate_checkpoint(["one"])))
        await session.commit()
        job = await session.get(Job, "gate-job")
        assert await ex.publish_remote_review_rows(session, job) == 0
        stored = await session.get(Job, "gate-job")
        assert stored.awaiting_input is True and stored.awaiting_stage == _GATE_STAGE


# ---------------------------------------------------------------------------
# Checkpoint continuation, crash recovery & cancellation redelivery
# (folded from test_remote_rectify_lifecycle.py)
# ---------------------------------------------------------------------------


async def _holds_claim(session):
    from services.remote_execution.claims import job_has_claim

    job = await session.get(Job, "job", populate_existing=True)
    return job_has_claim(await session.get(ExecutionTarget, "target", populate_existing=True), job)


@pytest_asyncio.fixture
async def lane(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(root))
    from scripts.open_stage_gate import component_checkpoint_projection, open_component_gate

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'host.sqlite'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(ex, "async_session", factory)
    monkeypatch.setattr(ex, "get_data_root", lambda: tmp_path)
    local_barrier = AsyncMock(return_value=True)
    monkeypatch.setattr(ex, "cancel_local_result_transfer", local_barrier, raising=False)
    worker_cancel = ex.cancel_remote_job

    async def owned_cancel(job, *, guard_owned):
        assert guard_owned is True
        return await worker_cancel(job)

    monkeypatch.setattr(ex, "cancel_remote_job", owned_cancel)
    attempt = tmp_path / "attempt"
    attempt.mkdir()
    artifacts = attempt / "results"
    artifacts.mkdir()
    identity = SourceIdentity("a" * 40, "b" * 40)
    runtime = ComponentRuntime(
        attempt / "ledger.sqlite",
        artifact_root=artifacts,
        attempt_id="attempt",
        root_job_id="job",
        target_id="target",
        lease_id="original",
        source_identity=identity.__dict__,
    )
    candidates = tmp_path / "candidates"
    candidates.mkdir()
    (candidates / "one.pdb").write_text("native retained structure bytes")
    opened = open_component_gate(
        runtime, job_id="job", stage="post_fampnn", payload={}, directories={"candidate": candidates}
    )
    boot = worker.boot_id()
    runtime.claim_root(owner_id="old", boot_id=boot)
    runtime.set_root_state("paused", owner_id="old", boot_id=boot, quiescent=True)
    checkpoint = component_checkpoint_projection(runtime)[0]
    devices = [dict(gpu_index=0, gpu_uuid="GPU-original")]
    admission = dict(
        schema="bms.target-resource-admission.v1",
        execution_target_id="target",
        devices=devices,
        required=dict(cpus=1, memory_bytes=1, scratch_bytes=0),
        available=dict(cpus=8, memory_bytes=16 * 1024**3, scratch_bytes=100000),
    )
    resources = dict(
        gpu_ids=[0],
        required=dict(cpus=4, memory_bytes=12 * 1024**3, scratch_bytes=0),
        admission=deepcopy(admission),
    )
    context = dict(
        attempt_id="attempt",
        root_job_id="job",
        target_id="target",
        lease_id="original",
        source_identity=identity.__dict__,
        artifact_root=str(artifacts),
        ledger_path=str(attempt / "ledger.sqlite"),
        working_directory=str(root),
        resources=resources,
        parent=dict(id="job", model_id="antibody_design", mode="denovo", params={}, output_dir=str(artifacts)),
    )
    context_path = attempt / "context.json"
    context_path.write_text(json.dumps(context))
    worker.atomic_json(
        worker.envelope_path(attempt),
        dict(
            attempt_id="attempt",
            job_id="job",
            schema="bms.remote-execution.v1",
            source_revision="a" * 40,
            source_tree="b" * 40,
            output_directory=str(artifacts),
            working_directory=str(root),
            environment={"BMS_COMPONENT_CONTEXT": str(context_path)},
            files=[
                dict(
                    relative_path="inputs/component-context.json",
                    size_bytes=context_path.stat().st_size,
                    sha256=worker.sha256_file(context_path),
                )
            ],
        ),
    )
    worker.atomic_json(
        worker.status_path(attempt),
        dict(
            attempt_id="attempt",
            job_id="job",
            boot_id=boot,
            generation=0,
            state="awaiting_input",
            quiescent=True,
            checkpoints=[checkpoint],
        ),
    )
    epoch = datetime.utcnow()
    rec = dict(
        attempt_id="attempt",
        boot_id=boot,
        generation=0,
        source_revision="a" * 40,
        source_tree="b" * 40,
        execution_envelope_sha256="c" * 64,
        lease_acquired_at=epoch.isoformat(),
        component_context_identity={k: context[k] for k in ("attempt_id", "root_job_id", "target_id", "lease_id")},
    )
    async with factory() as session:
        session.add(
            ExecutionTarget(
                id="target",
                provider="vast",
                provider_instance_id="1",
                active=True,
                state="ready",
                leased_job_id=None,
                lease_acquired_at=None,
                capabilities={"gpu_count": 1},
                provider_metadata={
                    "inventory": {
                        "status": "complete",
                        "present": True,
                        "running": True,
                        "checked_at": datetime.utcnow().isoformat(),
                    }
                },
            )
        )
        session.add(
            Job(
                id="job",
                name="job",
                model_id="antibody_design",
                mode="denovo",
                params={},
                status="awaiting_input",
                queue_status="completed",
                awaiting_input=True,
                awaiting_stage="post_fampnn",
                awaiting_payload={"component_checkpoint": checkpoint, "component_checkpoints": [checkpoint]},
                execution_target_id="target",
                remote_attempt_id="attempt",
                nextflow_run_id="remote:attempt",
                remote_state="awaiting_input",
                execution_source_revision="a" * 40,
                execution_source_tree="b" * 40,
                execution_bundle_sha256="c" * 64,
                output_dir=str(tmp_path / "host-results"),
                provenance=dict(
                    remote_execution_receipt=rec, remote_execution_assignment={"resources": resources}
                ),
            )
        )
        await session.commit()

    async def ready(session, *_):
        return await session.get(ExecutionTarget, "target", populate_existing=True)

    async def capacity(*args, **kwargs):
        return deepcopy(admission)

    async def gpu_telemetry(target):
        return dict(
            available=True,
            gpus=[dict(index=0, uuid="GPU-original", memory_total_mb=48000, memory_used_mb=0, utilization=0)],
        )

    monkeypatch.setattr(targets, "remote_target_telemetry", gpu_telemetry)
    monkeypatch.setattr(targets, "get_ready_target", ready)
    monkeypatch.setattr(targets, "admit_target_resources", capacity)
    monkeypatch.setattr(ex, "_connection_for_attempt", lambda *_: (None, str(attempt)))
    monkeypatch.setattr(
        ex, "_worker_argv", lambda connection, command, directory, *args: [command, "--attempt-dir", directory, *args]
    )

    def native(model, mode, params, output, **kwargs):
        component = NativeComponent(
            component_key="native",
            authority="fixture:native",
            selection_json=b"{}",
            resources_json=runtime_canonical_bytes(
                dict(cpus=dict(value=4), memory=dict(value="12 GB"), gpu=dict(count=1))
            ),
        )
        metadata = SelectedExecutionMetadata("fixture", "fixture", (component,), (), (), (), (), b"{}", None, None, ())
        plan = SelectedExecutionPlan(
            identity,
            "fixture",
            model,
            mode,
            "fixture.nf",
            runtime_canonical_bytes(kwargs.get("requested_params", params)),
            runtime_canonical_bytes(params),
            runtime_canonical_bytes({**params, "out_dir": str(output)}),
            metadata,
        )
        return replace(
            NativeInvocation.capture(
                model_id=model,
                mode=mode,
                command=["never-model-science"],
                requested=kwargs.get("requested_params", params),
                effective=params,
                native_parameters={**params, "out_dir": str(output)},
                entrypoint="fixture.nf",
            ),
            source_identity=identity,
            execution_plan=plan,
        )

    monkeypatch.setattr(nextflow, "compile_nextflow_invocation", native)
    spawns = []
    real_popen = worker.subprocess.Popen

    def spawn(*args, **kwargs):
        if not (args and isinstance(args[0], (list, tuple)) and "supervise" in args[0]):
            return real_popen(*args, **kwargs)
        spawns.append(args)
        current = worker.load_json(worker.status_path(attempt))
        current.update(
            state="running",
            supervisor_pid=os.getpid(),
            supervisor_start_ticks=worker.process_start_ticks(os.getpid()),
            started_at=worker.utc_now(),
        )
        worker.atomic_json(worker.status_path(attempt), current)
        return SimpleNamespace(pid=os.getpid())

    monkeypatch.setattr(worker.subprocess, "Popen", spawn)
    calls = []

    async def fake_transport(connection, argv, **kwargs):
        args = worker.parser().parse_args(argv)
        calls.append(args.command)
        if args.command in {"checkpoint-status", "checkpoint-resume"}:
            result = worker.checkpoint_control(
                attempt,
                attempt_id=args.attempt_id,
                expected_boot_id=args.expected_boot_id,
                lease_id=args.lease_id,
                checkpoint_id=args.checkpoint_id,
                checkpoint_sha256=args.checkpoint_sha256,
                operation_id=args.operation_id,
                decision=json.loads(args.decision_json),
                continuation_lease_id=args.continuation_lease_id,
                resource_admission=json.loads(args.resource_admission_json),
                observe_only=args.command == "checkpoint-status",
            )
        elif args.command == "status":
            result = worker.status(attempt)
        elif args.command == "cancel":
            result = worker.cancel(attempt, args.timeout_seconds)
        else:
            pytest.fail("unexpected control " + args.command)
        return SimpleNamespace(stdout=json.dumps(result))

    monkeypatch.setattr(ex, "run_remote", fake_transport)

    async def review_transfer(connection, source, destination, paths, **kwargs):
        for relative in paths:
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((artifacts / relative).read_bytes())

    monkeypatch.setattr(ex, "rsync_selected_from_remote", review_transfer)
    app = FastAPI()
    app.include_router(jobs_router.router, prefix="/jobs")

    async def dependency():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = dependency
    monkeypatch.setattr(job_submission, "_raise_if_workflow_launches_disabled", lambda *_: None)
    decision = dict(
        selected_artifacts=[
            r["relative_path"] for r in opened["checkpoint"]["artifacts"] if r["relative_path"].endswith(".pdb")
        ]
    )
    async with AsyncClient(transport=ASGITransport(app), base_url="http://offline") as client:
        yield SimpleNamespace(
            factory=factory,
            client=client,
            attempt=attempt,
            runtime=runtime,
            checkpoint=checkpoint,
            receipt=rec,
            admission=admission,
            decision=decision,
            calls=calls,
            spawns=spawns,
            transport=fake_transport,
            local_barrier=local_barrier,
            context_path=context_path,
            real_popen=real_popen,
        )
    await engine.dispose()


async def _resume_lane(lane, decision):
    return await lane.client.post(
        "/jobs/job/resume",
        json=dict(
            checkpoint_id=lane.checkpoint["checkpoint_id"],
            checkpoint_sha256=lane.checkpoint["checkpoint_sha256"],
            checkpoint_decision=decision,
        ),
    )


@pytest.mark.asyncio
async def test_explicit_resume_cannot_overwrite_committed_cancellation(lane):
    async with lane.factory() as session:
        job = await session.get(Job, "job")
        job.queue_status = "cancelling"
        await session.commit()
    response = await _resume_lane(lane, lane.decision)
    assert response.status_code == 409, response.text
    assert not lane.calls and not lane.spawns
    async with lane.factory() as session:
        assert (await session.get(Job, "job")).queue_status == "cancelling"
        assert (await session.get(ExecutionTarget, "target")).leased_job_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["cancelled", "failed", "completed"])
async def test_terminal_root_cannot_replay_a_pending_checkpoint(lane, monkeypatch, terminal):
    async def disconnected(*args, **kwargs):
        raise ex.RemoteTransportError("post-intent disconnect")

    monkeypatch.setattr(ex, "run_remote", disconnected)
    assert (await _resume_lane(lane, lane.decision)).status_code == 409
    async with lane.factory() as session:
        job = await session.get(Job, "job")
        job.status = job.queue_status = terminal
        await session.commit()
    monkeypatch.setattr(ex, "run_remote", lane.transport)
    async with lane.factory() as session:
        changed = await ex.reconcile_remote_job(session, await session.get(Job, "job"))
        assert changed is (terminal == "cancelled")
    assert not lane.spawns
    if terminal == "cancelled":
        assert "cancel" in lane.calls
    else:
        assert not lane.calls
    async with lane.factory() as session:
        assert (await session.get(Job, "job")).status == terminal


@pytest.mark.asyncio
@pytest.mark.parametrize("denial", ["shape", "foreign", "cpus", "memory_bytes"])
async def test_rejected_http_continuation_is_correctable_and_releases_reservation(lane, denial):
    decision = lane.decision
    if denial == "shape":
        decision = {"continue": True}
    elif denial == "foreign":
        decision = {"selected_artifacts": ["foreign.pdb"]}
    else:
        lane.admission["available"][denial] = 1
    response = await _resume_lane(lane, decision)
    assert response.status_code == 409, response.text
    assert "rejected" in response.text
    async with lane.factory() as session:
        job = await session.get(Job, "job")
        assert job.awaiting_input and job.status == "awaiting_input"
        assert job.provenance["remote_execution_receipt"]["generation"] == 0
        assert job.provenance["remote_checkpoint_operation"]["state"] == "rejected"
        first = job.provenance["remote_checkpoint_operation"]["binding"]["operation_id"]
        assert (await session.get(ExecutionTarget, "target")).leased_job_id is None
    assert lane.runtime.root_state()["state"] == "paused"
    assert lane.runtime.checkpoint_status(lane.checkpoint["checkpoint_id"])["decision"] is None
    assert not lane.spawns
    lane.admission["available"].update(cpus=8, memory_bytes=16 * 1024**3)
    response = await _resume_lane(lane, lane.decision)
    assert response.status_code == 200, response.text
    async with lane.factory() as session:
        job = await session.get(Job, "job")
        assert job.provenance["remote_checkpoint_operation"]["binding"]["operation_id"] != first
        assert job.provenance["remote_execution_receipt"]["generation"] == 1
        assert await _holds_claim(session)
    assert len(lane.spawns) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("crash", ["host-intent", "ledger", "status", "claim", "lost-response"])
async def test_durable_same_operation_recovers_crash_boundaries(lane, monkeypatch, crash):
    original_transport = lane.transport
    original_write = worker._write_atomic_json
    original_atomic = worker.atomic_json
    original_resume = ComponentRuntime.resume_checkpoint
    tripped = False

    def fail_once():
        nonlocal tripped
        if not tripped:
            tripped = True
            raise ex.RemoteTransportError("controller/worker connection lost at " + crash)

    async def transport_fn(connection, argv, **kwargs):
        if crash == "host-intent":
            fail_once()
        result = await original_transport(connection, argv, **kwargs)
        if crash == "lost-response" and argv[0] == "checkpoint-resume":
            fail_once()
        return result

    def authorize(self, *args, **kwargs):
        result = original_resume(self, *args, **kwargs)
        if crash == "ledger":
            fail_once()
        return result

    def write_fn(path, value):
        original_write(path, value)
        if crash == "status" and path == worker.status_path(lane.attempt) and value.get("state") == "prepared":
            fail_once()

    def atomic_fn(path, value):
        result = original_atomic(path, value)
        if crash == "claim" and path.name.startswith("checkpoint-launch-"):
            fail_once()
        return result

    monkeypatch.setattr(ex, "run_remote", transport_fn)
    monkeypatch.setattr(ComponentRuntime, "resume_checkpoint", authorize)
    monkeypatch.setattr(worker, "_write_atomic_json", write_fn)
    monkeypatch.setattr(worker, "atomic_json", atomic_fn)
    response = await _resume_lane(lane, lane.decision)
    assert response.status_code == 409, response.text
    assert tripped
    async with lane.factory() as session:
        job = await session.get(Job, "job")
        intent = deepcopy(job.provenance["remote_checkpoint_operation"])
        assert job.provenance["remote_execution_receipt"]["generation"] == 0
        assert await _holds_claim(session)
    assert (await _resume_lane(lane, {"continue": True})).status_code == 409
    async with lane.factory() as session:
        assert await ex.reconcile_remote_job(session, await session.get(Job, "job"))
    async with lane.factory() as session:
        job = await session.get(Job, "job")
        assert job.provenance["remote_checkpoint_operation"]["binding"] == intent["binding"]
        assert job.provenance["remote_checkpoint_operation"]["state"] == "accepted"
        assert job.provenance["remote_execution_receipt"]["generation"] == 1
    assert len(lane.spawns) == 1
    assert lane.runtime.root_state()["generation"] == 1
    binding = intent["binding"]
    with pytest.raises(RuntimeError, match="immutable"):
        worker.checkpoint_control(
            lane.attempt,
            attempt_id=binding["attempt_id"],
            expected_boot_id=binding["boot_id"],
            lease_id=binding["original_lease_id"],
            checkpoint_id=binding["checkpoint_id"],
            checkpoint_sha256=binding["checkpoint_sha256"],
            decision={"continue": True},
            continuation_lease_id=binding["continuation_lease_id"],
            resource_admission=binding["resource_admission"],
            operation_id=binding["operation_id"],
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("foreign", [None, "attempt", "boot", "generation"])
async def test_first_checkpoint_observation_persists_boot_and_can_continue(lane, foreign):
    async with lane.factory() as session:
        job = await session.get(Job, "job")
        job.status = job.queue_status = "running"
        job.awaiting_input = False
        job.remote_state = "launch_uncertain"
        rec = dict(lane.receipt)
        if foreign != "boot":
            rec.pop("boot_id")
        else:
            rec["boot_id"] = "foreign-boot"
        job.provenance = dict(job.provenance, remote_execution_receipt=rec)
        target = await session.get(ExecutionTarget, "target")
        target.leased_job_id, target.lease_acquired_at = "job", datetime.fromisoformat(rec["lease_acquired_at"])
        await session.commit()
    if foreign in {"attempt", "generation"}:
        status = worker.load_json(worker.status_path(lane.attempt))
        status["attempt_id" if foreign == "attempt" else "generation"] = "foreign" if foreign == "attempt" else 3
        worker._write_atomic_json(worker.status_path(lane.attempt), status)
    async with lane.factory() as session:
        if foreign:
            with pytest.raises((RuntimeError, ex.RemoteExecutionError)):
                await ex.reconcile_remote_job(session, await session.get(Job, "job"))
        else:
            assert await ex.reconcile_remote_job(session, await session.get(Job, "job"))
    async with lane.factory() as session:
        job = await session.get(Job, "job")
        target = await session.get(ExecutionTarget, "target")
        if foreign:
            assert not job.awaiting_input and target.leased_job_id == "job"
            return
        assert job.awaiting_input and target.leased_job_id is None
        assert job.provenance["remote_execution_receipt"]["boot_id"] == worker.boot_id()
        assert job.awaiting_payload["component_checkpoint"] == lane.checkpoint
        review = await ex.retrieve_remote_checkpoint_review(session, job, lane.checkpoint)
        assert (review / lane.decision["selected_artifacts"][0]).read_text() == "native retained structure bytes"
    assert (await _resume_lane(lane, lane.decision)).status_code == 200
    assert len(lane.spawns) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("race", [None, "lease", "source", "local-writer"])
async def test_cancel_intent_redelivers_original_attempt_and_never_releases_successor(lane, monkeypatch, race):
    async def lost(*args, **kwargs):
        return False

    monkeypatch.setattr(job_control, "cancel_nextflow_job", lost)
    async with lane.factory() as session:
        job = await session.get(Job, "job")
        job.status = job.queue_status = "running"
        job.awaiting_input = False
        job.remote_state = "running"
        target = await session.get(ExecutionTarget, "target")
        target.leased_job_id = "job"
        target.lease_acquired_at = datetime.fromisoformat(lane.receipt["lease_acquired_at"])
        await session.commit()
        await job_control.cancel_job_lineage("job", session)
    calls = 0

    async def transport_fn(connection, argv, **kwargs):
        nonlocal calls
        if argv[0] == "cancel":
            calls += 1
            if calls == 1:
                raise ex.RemoteTransportError("SSH failed before delivery")
            if race in {"lease", "source"}:
                async with lane.factory() as other:
                    if race == "lease":
                        (await other.get(ExecutionTarget, "target")).leased_job_id = "successor"
                    else:
                        (await other.get(Job, "job")).execution_source_tree = "d" * 40
                    await other.commit()
        return await lane.transport(connection, argv, **kwargs)

    monkeypatch.setattr(ex, "run_remote", transport_fn)
    async with lane.factory() as session:
        assert not await ex.reconcile_remote_job(session, await session.get(Job, "job"))
    async with lane.factory() as session:
        assert await _holds_claim(session)
        assert (await session.get(Job, "job")).queue_status == "cancelled"
    if race == "local-writer":
        lane.local_barrier.return_value = False
    async with lane.factory() as session:
        changed = await ex.reconcile_remote_job(session, await session.get(Job, "job"))
        assert changed is (race in {None, "lease"})
    assert calls == 2
    assert "cancel" in lane.calls
    async with lane.factory() as session:
        job = await session.get(Job, "job")
        target = await session.get(ExecutionTarget, "target")
        if race is None:
            assert job.status == "cancelled" and target.leased_job_id is None
            assert lane.local_barrier.await_args.args[0].id == job.id
            assert lane.local_barrier.await_args.kwargs == {"guard_owned": True}
        else:
            assert job.queue_status == "cancelled"
            assert target.leased_job_id == ("successor" if race == "lease" else "job")


@pytest.mark.asyncio
@pytest.mark.parametrize("crash", ["ledger", "status", "claim"])
@pytest.mark.parametrize("cancel_after", [False, True])
async def test_worker_process_exit_leaves_replayable_operation(lane, monkeypatch, crash, cancel_after):
    import multiprocessing

    async def disconnected(*args, **kwargs):
        raise ex.RemoteTransportError("post-intent controller exit")

    monkeypatch.setattr(ex, "run_remote", disconnected)
    assert (await _resume_lane(lane, lane.decision)).status_code == 409
    async with lane.factory() as session:
        intent = (await session.get(Job, "job")).provenance["remote_checkpoint_operation"]
    binding = intent["binding"]

    def child():
        original_resume = ComponentRuntime.resume_checkpoint
        original_write = worker._write_atomic_json
        original_atomic = worker.atomic_json

        def authorize(self, *args, **kwargs):
            result = original_resume(self, *args, **kwargs)
            if crash == "ledger":
                os._exit(71)
            return result

        def write_fn(path, value):
            original_write(path, value)
            if crash == "status" and path == worker.status_path(lane.attempt) and value.get("state") == "prepared":
                os._exit(72)

        def atomic_fn(path, value):
            result = original_atomic(path, value)
            if crash == "claim" and path.name.startswith("checkpoint-launch-"):
                os._exit(73)
            return result

        ComponentRuntime.resume_checkpoint = authorize
        worker._write_atomic_json = write_fn
        worker.atomic_json = atomic_fn
        worker.checkpoint_control(
            lane.attempt,
            attempt_id=binding["attempt_id"],
            expected_boot_id=binding["boot_id"],
            lease_id=binding["original_lease_id"],
            checkpoint_id=binding["checkpoint_id"],
            checkpoint_sha256=binding["checkpoint_sha256"],
            decision=binding["decision"],
            continuation_lease_id=binding["continuation_lease_id"],
            resource_admission=binding["resource_admission"],
            operation_id=binding["operation_id"],
        )
        os._exit(99)

    process = multiprocessing.get_context("fork").Process(target=child)
    process.start()
    process.join(10)
    if process.is_alive():
        process.kill()
        process.join(5)
        pytest.fail("worker crash probe did not exit")
    assert process.exitcode == {"ledger": 71, "status": 72, "claim": 73}[crash]
    assert lane.runtime.checkpoint_operation(binding["operation_id"])["state"] == "accepted"
    assert lane.runtime.root_state()["generation"] == 1
    monkeypatch.setattr(ex, "run_remote", lane.transport)
    if cancel_after:
        async with lane.factory() as session:
            job = await session.get(Job, "job")
            job.queue_status = "cancelling"
            await session.commit()
    async with lane.factory() as session:
        assert await ex.reconcile_remote_job(session, await session.get(Job, "job"))
    async with lane.factory() as session:
        job = await session.get(Job, "job")
        assert job.status == ("cancelled" if cancel_after else "running")
        if cancel_after:
            assert (await session.get(ExecutionTarget, "target")).leased_job_id is None
    assert len(lane.spawns) == (0 if cancel_after else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["capacity", "devices", None])
async def test_recovered_prepared_launch_rechecks_current_resources(lane, monkeypatch, change):
    status = worker.load_json(worker.status_path(lane.attempt))
    status.update(state="prepared", quiescent=False, checkpoints=[])
    worker._write_atomic_json(worker.status_path(lane.attempt), status)
    async with lane.factory() as session:
        job = await session.get(Job, "job")
        job.status, job.queue_status, job.remote_state, job.awaiting_input = "queued", "preparing", "prepared", False
        target = await session.get(ExecutionTarget, "target")
        target.leased_job_id = "job"
        target.lease_acquired_at = datetime.fromisoformat(lane.receipt["lease_acquired_at"])
        await session.commit()
    monkeypatch.setattr(ex, "_verify_launch_runner", AsyncMock())
    requirements = []

    async def capacity(target, **kwargs):
        requirements.append(kwargs)
        if change == "capacity":
            raise ex.ExecutionTargetError("current capacity insufficient")
        admission = deepcopy(lane.admission)
        if change == "devices":
            admission["devices"][0]["gpu_uuid"] = "replacement"
        return admission

    monkeypatch.setattr(targets, "admit_target_resources", capacity)
    runs = []

    async def transport_fn(connection, argv, **kwargs):
        if argv[0] != "run":
            return await lane.transport(connection, argv, **kwargs)
        runs.append(argv)
        return SimpleNamespace(stdout=json.dumps(dict(status, state="running", started_at=worker.utc_now())))

    monkeypatch.setattr(ex, "run_remote", transport_fn)
    async with lane.factory() as session:
        if change:
            with pytest.raises((ex.ExecutionTargetError, ex.RemoteExecutionError), match="capacity|devices"):
                await ex.reconcile_remote_job(session, await session.get(Job, "job"))
        else:
            assert await ex.reconcile_remote_job(session, await session.get(Job, "job"))
    assert requirements == [
        dict(required_cpus=4, required_memory_bytes=12 * 1024**3, required_scratch_bytes=0, gpu_ids=[0], minimum_gpu_memory_mb=0)
    ]
    assert len(runs) == (0 if change else 1)
    async with lane.factory() as session:
        assert await _holds_claim(session)


@pytest.mark.asyncio
async def test_cancel_redelivery_stops_real_worker_writer_after_controller_restart(lane, monkeypatch):
    import tarfile

    monkeypatch.setattr(worker.subprocess, "Popen", lane.real_popen)
    source = lane.attempt / "bundle/source"
    source.mkdir(parents=True)
    archive = source / ".bms-source.tar"
    with tarfile.open(archive, "w"):
        pass
    output = lane.attempt / "results"
    marker = output / "writer.txt"
    script = (
        "import time; from pathlib import Path; p=Path(" + repr(str(marker)) + "); "
        "p.write_text('started')\nwhile True:\n with p.open('a') as f: f.write('x')\n time.sleep(.02)"
    )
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
                sha256=worker.sha256_file(archive),
                size_bytes=archive.stat().st_size,
                mode=archive.stat().st_mode & 0o777,
            )
        ],
        command=[sys.executable, "-c", script],
        working_directory=str(source),
        output_directory=str(output),
        environment={},
    )
    worker.atomic_json(worker.envelope_path(lane.attempt), envelope)
    worker._write_atomic_json(worker.status_path(lane.attempt), worker.base_status(envelope, "prepared"))
    process = lane.real_popen(
        [sys.executable, worker.__file__, "supervise", "--attempt-dir", str(lane.attempt)],
        stdout=worker.subprocess.PIPE,
        stderr=worker.subprocess.PIPE,
        text=True,
    )
    try:
        for _ in range(100):
            if marker.exists():
                break
            if process.poll() is not None:
                pytest.fail(str(process.communicate()))
            await asyncio.sleep(0.05)
        assert marker.exists()
        async with lane.factory() as session:
            job = await session.get(Job, "job")
            job.status = job.queue_status = job.remote_state = "running"
            job.awaiting_input = False
            target = await session.get(ExecutionTarget, "target")
            target.leased_job_id = "job"
            target.lease_acquired_at = datetime.fromisoformat(lane.receipt["lease_acquired_at"])
            await session.commit()
            monkeypatch.setattr(job_control, "cancel_nextflow_job", AsyncMock(return_value=False))
            await job_control.cancel_job_lineage("job", session)
        before = marker.stat().st_size
        await asyncio.sleep(0.1)
        assert marker.stat().st_size > before
        async with lane.factory() as session:
            assert await ex.reconcile_remote_job(session, await session.get(Job, "job"))
        process.wait(timeout=10)
        status = worker.status(lane.attempt)
        assert status["state"] == "cancelled" and status["quiescent"]
        stopped = marker.stat().st_size
        await asyncio.sleep(0.1)
        assert marker.stat().st_size == stopped
        async with lane.factory() as session:
            assert (await session.get(Job, "job")).status == "cancelled"
            assert (await session.get(ExecutionTarget, "target")).leased_job_id is None
        assert lane.calls.count("cancel") == 1
    finally:
        if process.poll() is None:
            worker.cancel(lane.attempt, 0.1)
            process.wait(timeout=15)
        process.communicate(timeout=5)


# ---------------------------------------------------------------------------
# Fail-closed controller cancellation & transfer ownership
# (folded from test_remote_lean_lifecycle.py & test_remote_rectify_return.py)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancelled_remote_owner_retries_stop_before_releasing_lease(store, monkeypatch):
    async def failed_stop(_):
        return False

    monkeypatch.setattr(job_control, "cancel_nextflow_job", failed_stop)
    async with store() as s:
        await job_control.cancel_job_lineage("job", s)
    async with store() as s:
        job = await s.get(Job, "job")
        assert job.status == "cancelled"
        assert job.params["cancellation_receipt"]["remote_stop_verified"] is False
        assert (await s.get(ExecutionTarget, "target")).leased_job_id == "job"
        await job_control.cancel_job_lineage("job", s)
        assert job.params["cancellation_receipt"]["remote_stop_verified"] is False

    stopped = False
    calls = []

    async def status(*_):
        return receipt("cancelled" if stopped else "running")

    async def stop(*_, **__):
        nonlocal stopped
        calls.append("stop")
        if len(calls) > 1:
            stopped = True
        return stopped

    async def local(*_, **__):
        calls.append("local")
        return True

    monkeypatch.setattr(ex, "remote_status", status)
    monkeypatch.setattr(ex, "cancel_remote_job", stop)
    monkeypatch.setattr(ex, "cancel_local_result_transfer", local)
    async with store() as s:
        assert not await ex.reconcile_remote_job(s, await s.get(Job, "job"))
    async with store() as s:
        assert (await s.get(ExecutionTarget, "target")).leased_job_id == "job"
        assert await ex.reconcile_remote_job(s, await s.get(Job, "job"))
    async with store() as s:
        job = await s.get(Job, "job")
        assert job.params["cancellation_receipt"]["remote_stop_verified"] is True
        assert (await s.get(ExecutionTarget, "target")).leased_job_id is None
        assert calls.count("stop") == 2


@pytest.mark.asyncio
async def test_cancelling_return_skips_pull_failure_and_result_shortcut(store, monkeypatch):
    async with store() as s:
        job = await s.get(Job, "job")
        job.queue_status = "cancelling"
        job.remote_state = "returning"
        job.awaiting_stage = "remote_results"
        await s.commit()

    async def status(*_):
        return receipt("cancelled")

    async def local(*_, **__):
        return True

    monkeypatch.setattr(ex, "remote_status", status)
    monkeypatch.setattr(ex, "cancel_local_result_transfer", local)
    async with store() as s:
        assert await ex.reconcile_remote_job(s, await s.get(Job, "job"))
    async with store() as s:
        job = await s.get(Job, "job")
        assert (job.status, job.queue_status, job.remote_state) == ("cancelled", "cancelled", "cancelled")
        assert not await ex._pull_failure(s, job, "late transfer error")
        assert (await s.get(ExecutionTarget, "target")).leased_job_id is None


@pytest.mark.asyncio
async def test_blocked_mutation_joins_after_repeated_cancellation():
    started = threading.Event()
    release = threading.Event()
    ended = threading.Event()

    def mutate():
        started.set()
        release.wait(10)
        ended.set()

    owner = asyncio.create_task(ex._joined_thread(mutate))
    assert await asyncio.to_thread(started.wait, 5)
    owner.cancel()
    await asyncio.sleep(0)
    owner.cancel()
    await asyncio.sleep(0)
    assert not owner.done() and not ended.is_set()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await owner
    assert ended.is_set()


@pytest.mark.asyncio
async def test_no_run_id_does_not_fabricate_remote_stop_verification(store):
    async with store() as s:
        job = await s.get(Job, "job")
        job.nextflow_run_id = None
        await s.commit()
        await job_control.cancel_job_lineage("job", s)
        assert job.params["cancellation_receipt"]["remote_stop_verified"] is False
        assert (await s.get(ExecutionTarget, "target")).leased_job_id == "job"


@pytest.mark.asyncio
async def test_cancelled_return_without_compute_lease_waits_for_local_writer(store, monkeypatch):
    async with store() as s:
        job = await s.get(Job, "job")
        job.status = job.queue_status = "cancelled"
        job.remote_state = "returning"
        (await s.get(ExecutionTarget, "target")).leased_job_id = "successor"
        await s.commit()
    joined = False

    async def local(*_, **__):
        return joined

    async def forbidden(*_):
        pytest.fail("A released compute lease cannot authorize remote stop")

    monkeypatch.setattr(ex, "cancel_local_result_transfer", local)
    monkeypatch.setattr(ex, "remote_status", forbidden)
    async with store() as s:
        assert not await ex.reconcile_remote_job(s, await s.get(Job, "job"))
        assert (await s.get(Job, "job")).remote_state == "returning"
    joined = True
    async with store() as s:
        assert await ex.reconcile_remote_job(s, await s.get(Job, "job"))
    async with store() as s:
        assert (await s.get(Job, "job")).remote_state == "cancelled"
        assert (await s.get(ExecutionTarget, "target")).leased_job_id == "successor"


@pytest.mark.asyncio
async def test_auto_resume_waits_for_transfer_marker_without_spending_retry(store, tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "get_data_root", lambda: tmp_path)
    async with store() as s:
        job = await s.get(Job, "job")
        job.output_dir = str(tmp_path / "result")
        digest = "d" * 64
        job.status = job.queue_status = "running"
        job.remote_state = "returning"
        job.awaiting_input = True
        job.awaiting_stage = "remote_results"
        job.params = dict(job.params or {}, remote_result_policy="automatic")
        job.provenance = dict(job.provenance or {}, remote_execution_receipt={"result_manifest_sha256": digest})
        job.awaiting_payload = ex._pull_identity(job)
        await s.commit()
        incoming = gen.staging_path(job, digest)
    incoming.parent.mkdir(parents=True, exist_ok=True)
    gen.begin_transfer(incoming)
    gen.durable_json(
        gen.transfer_marker(incoming),
        {
            "schema": "bms.local-result-transport.v1",
            "phase": "supervising",
            "destination": str(incoming),
            "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        },
    )
    tasks = BackgroundTasks()
    async with store() as s:
        job = await s.get(Job, "job")
        assert not await ex.request_remote_result_pull(s, job, tasks, automatic=True)
        assert "remote_result_resume_attempted" not in job.provenance
        assert job.remote_state == "returning" and not tasks.tasks
    assert gen.transfer_marker(incoming).exists()


def test_transfer_inspection_with_no_staging_directory_is_read_only(tmp_path):
    incoming = tmp_path / "uncreated" / "incoming"
    gen.prepare_transfer(incoming)
    assert not incoming.parent.exists()


_TRANSFER_WRITER = """
import os, sys, time
from pathlib import Path
root = Path(sys.argv[1])
if len(sys.argv) > 2:
    if os.fork() == 0:
        while True:
            with (root / 'partial').open('ab') as f:
                f.write(b'x'); f.flush(); os.fsync(f.fileno())
            time.sleep(.01)
(root / 'ready').write_text(str(os.getpid()))
time.sleep(60)
"""


def _wait_for_transfer(predicate, seconds=8):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for local process evidence")


def _transfer_record(incoming):
    marker = gen.transfer_marker(incoming)
    return json.loads(marker.read_text()) if marker.exists() else {}


async def _ready_for_pull(store):
    async with store() as session:
        job = await session.get(Job, "job")
        job.status, job.queue_status = "awaiting_input", "completed"
        job.remote_state = "results_available"
        job.awaiting_input, job.awaiting_stage = True, "remote_results"
        job.awaiting_payload = ex._pull_identity(job)
        job.provenance = {
            "remote_execution_receipt": {"remote_attempt_dir": "/fixture/attempt", "result_manifest_sha256": "a" * 64}
        }
        (await session.get(ExecutionTarget, "target")).leased_job_id = "other-job"
        await session.commit()


def _success_status():
    return RemoteAttemptStatus(
        job_id="job",
        attempt_id="attempt",
        state="succeeded",
        exit_code=0,
        started_at=datetime.utcnow(),
        completed_at=datetime.utcnow(),
        result_manifest_sha256="a" * 64,
        quiescent=True,
    )


def _sealed_generation(job, *, failed=False, generation=1, prior_logs=True):
    contents = {
        "_remote/nextflow.log": b"old generation",
        "continued/_remote/nextflow.log": b"current generation",
        "continued/_remote/supervisor.log": b"native supervisor",
        "continued/partial.pdb": b"ATOM partial native bytes",
    }
    if not prior_logs:
        contents.pop("_remote/nextflow.log")
    m = RemoteResultManifest(
        job_id=job.id,
        attempt_id=job.remote_attempt_id,
        source_revision=job.execution_source_revision,
        source_tree=job.execution_source_tree,
        execution_envelope_sha256=job.execution_bundle_sha256,
        generation=generation,
        exit_code=1 if failed else 0,
        completed_at=_success_status().completed_at,
        artifacts=[
            dict(relative_path=p, size_bytes=len(b), sha256=hashlib.sha256(b).hexdigest(), role="result")
            for p, b in contents.items()
        ],
    )
    raw = m.model_dump_json().encode()
    digest = hashlib.sha256(raw).hexdigest()
    status = _success_status().model_copy(
        update=dict(
            result_manifest_sha256=digest,
            generation=generation,
            native_output_directory="/fixture/attempt/results/continued",
            boot_id="worker-boot",
            state="failed" if failed else "succeeded",
            exit_code=m.exit_code,
        )
    )
    rec = dict(
        ex._pull_identity(job),
        remote_attempt_dir="/fixture/attempt",
        local_result_root=job.output_dir,
        state=status.state,
        exit_code=status.exit_code,
        result_manifest_sha256=digest,
        generation=generation,
        boot_id=status.boot_id,
        native_output_directory=status.native_output_directory,
        terminal_status=status.model_dump(mode="json"),
    )
    job.provenance = dict(remote_execution_receipt=rec)
    incoming = gen.staging_path(job, digest)
    incoming.mkdir(parents=True)
    (incoming / "result-manifest.json").write_bytes(raw)
    for name, data in contents.items():
        path = incoming / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return m, incoming, status, contents


@pytest.mark.asyncio
@pytest.mark.parametrize("diagnostics", [True, False])
@pytest.mark.parametrize("prior_logs", [True, False])
async def test_returned_native_logs_list_download_and_history(store, tmp_path, monkeypatch, diagnostics, prior_logs):
    async with store() as s:
        job = await s.get(Job, "job")
        job.output_dir = str(tmp_path / "science")
        job.status = job.queue_status = "failed" if diagnostics else "completed"
        if diagnostics:
            Path(job.output_dir).mkdir()
            (Path(job.output_dir) / "prior-good.pdb").write_bytes(b"prior scientific output")
        m, incoming, status, contents = _sealed_generation(job, failed=diagnostics, prior_logs=prior_logs)
        await s.commit()
        if diagnostics:
            async def collect(*_):
                return m, incoming

            async def remote_fn(*_):
                return status

            async def prove(*_, **__):
                pass

            monkeypatch.setattr(ex, "collect_remote_results", collect)
            monkeypatch.setattr(ex, "remote_status", remote_fn)
            monkeypatch.setattr(ex, "_prove_pull_endpoint", prove)
            tasks = BackgroundTasks()
            await ex.request_remote_diagnostic_pull(s, job, tasks)
        else:
            root, _ = gen.publish(job, incoming)
            job.child_output_dir = str(root / "continued")
            job.provenance = dict(
                job.provenance,
                remote_execution_receipt=dict(
                    job.provenance["remote_execution_receipt"], published_output_dir=job.child_output_dir
                ),
            )
            await s.commit()
            gen.recover(job)
    if diagnostics:
        await tasks()

    async def forbidden(*_, **__):
        pytest.fail("read surfaces must not contact worker")

    monkeypatch.setattr(ex, "run_remote", forbidden)
    async with mounted(store) as client:
        logs = await client.get("/api/jobs/job/logs")
        assert logs.status_code == 200, logs.text
        data = logs.json()
        assert data["nextflow_log"] == "current generation", data
        assert data["nextflow_log_source"] == ("remote_diagnostics" if diagnostics else "remote_returned")
        assert data["remote_result_identity"]["generation"] == 1
        listed = await client.get("/api/jobs/job/remote-artifacts", params={"diagnostics": diagnostics})
        assert listed.status_code == 200, listed.text
        rows = listed.json()["artifacts"]
        assert len(rows) == len(contents)
        for row in rows:
            response = await client.get(row["download_url"])
            assert response.status_code == 200, response.text
            assert response.content == contents[row["relative_path"]]
            assert hashlib.sha256(response.content).hexdigest() == row["sha256"]
        if prior_logs:
            old = next(r for r in rows if r["relative_path"] == "_remote/nextflow.log")
            assert old["scope"] == "history"
        else:
            assert all(r["scope"] == "current" for r in rows)
        params = dict(
            path="../outside",
            attempt_id="attempt",
            manifest_sha256=status.result_manifest_sha256,
            diagnostics=diagnostics,
        )
        assert (await client.get("/api/jobs/job/remote-artifacts/download", params=params)).status_code == 409
        params.update(path=rows[0]["relative_path"], attempt_id="foreign")
        assert (await client.get("/api/jobs/job/remote-artifacts/download", params=params)).status_code == 409
        params.update(attempt_id="attempt", manifest_sha256="0" * 64)
        assert (await client.get("/api/jobs/job/remote-artifacts/download", params=params)).status_code == 409
        async with store() as s:
            job = await s.get(Job, "job")
            assert job.status == ("failed" if diagnostics else "completed")
            if diagnostics:
                assert (Path(job.output_dir) / "prior-good.pdb").read_bytes() == b"prior scientific output"
            root, _, _, _ = ex.retained_result_view(job, diagnostics=diagnostics)
        selected = root / rows[0]["relative_path"]
        selected.unlink()
        selected.symlink_to(tmp_path / "outside")
        assert (await client.get(rows[0]["download_url"])).status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize("boundary", ["active", "pre-spawn", "before-fence"])
async def test_job_delete_stops_real_selected_transport_and_retains_staging(
    store, tmp_path, monkeypatch, automatic, boundary
):
    await _ready_for_pull(store)
    async with store() as s:
        job = await s.get(Job, "job")
        job.output_dir = str(tmp_path / "science")
        job.params = dict(remote_result_policy="automatic" if automatic else "manual")
        _, incoming, status, _ = _sealed_generation(job, generation=0)
        raw = (incoming / "result-manifest.json").read_text()
        (incoming / "continued/partial.pdb").unlink()
        await s.commit()

    async def proof(*_, **__):
        pass

    async def remote_fn(*_, **__):
        return status

    async def rpc(_, argv, **__):
        return SimpleNamespace(stdout=status.model_dump_json() if argv[0] == "cancel" else raw)

    monkeypatch.setattr(ex, "_prove_pull_endpoint", proof)
    monkeypatch.setattr(ex, "remote_status", remote_fn)
    monkeypatch.setattr(ex, "run_remote", rpc)
    monkeypatch.setattr(ex, "RESULT_DISK_RESERVE_BYTES", 0)
    monkeypatch.setattr(
        ex,
        "_connection_for_attempt",
        lambda *_: (transport.RemoteConnection("target", "localhost", 22, "user", "/fixture"), "/fixture/attempt"),
    )
    monkeypatch.setattr(ex, "_worker_argv", lambda _, op, *args: [op])
    monkeypatch.setattr(transport, "_ssh_base", lambda *_: ["ssh", "fixture"])
    executable = tmp_path / "bin/rsync"
    executable.parent.mkdir()
    executable.write_text(
        "#!"
        + sys.executable
        + "\n"
        + _TRANSFER_WRITER.replace("root = Path(sys.argv[1])", "root = Path(sys.argv[-1])")
    )
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", str(executable.parent) + os.pathsep + os.environ["PATH"])
    entered, release = asyncio.Event(), asyncio.Event()
    original = transport._run_owned

    async def launch(*args, **kwargs):
        if boundary == "pre-spawn":
            entered.set()
            await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(transport, "_run_owned", launch)
    original_collect = ex.collect_remote_results

    class CollectorSession:
        def __init__(self, session):
            self.session, self.refreshed = session, False

        def __getattr__(self, name):
            return getattr(self.session, name)

        async def refresh(self, job):
            await self.session.refresh(job)
            self.refreshed = True

        async def commit(self):
            await self.session.commit()
            if self.refreshed:
                entered.set()
                await release.wait()

    async def collect(session, *args):
        return await original_collect(CollectorSession(session), *args)

    if boundary == "before-fence":
        monkeypatch.setattr(ex, "collect_remote_results", collect)
    tasks = BackgroundTasks()
    async with store() as s:
        assert await ex.request_remote_result_pull(s, await s.get(Job, "job"), tasks, automatic=automatic)
    pull = asyncio.create_task(tasks())
    cancel = None
    try:
        if boundary != "active":
            await asyncio.wait_for(entered.wait(), 5)
            if boundary == "before-fence":
                assert not gen.transfer_marker(incoming).exists()
        else:
            await asyncio.to_thread(
                _wait_for_transfer, lambda: (incoming / "ready").exists() and "writer" in _transfer_record(incoming)
            )
        async with mounted(store) as client:
            cancel = asyncio.create_task(client.delete("/api/jobs/job"))
            if boundary != "active":
                committed = False
                for _ in range(300):
                    async with store() as independent:
                        committed = (await independent.get(Job, "job")).queue_status == "cancelling"
                    if committed:
                        break
                    await asyncio.sleep(0.01)
                assert committed, "DELETE did not commit cancellation intent"
                assert not cancel.done(), "absent supervisor is not quiescence while producer owns guard"
                release.set()
            response = await asyncio.wait_for(cancel, 8)
            assert response.status_code == 200, response.text
        await asyncio.wait_for(pull, 5)
        partial = (incoming / "partial").read_bytes() if (incoming / "partial").exists() else b""
        await asyncio.sleep(0.1)
        assert not (incoming / "partial").exists() or (incoming / "partial").read_bytes() == partial
        assert (incoming / "_remote/nextflow.log").read_bytes() == b"old generation"
        async with store() as s:
            job = await s.get(Job, "job")
            assert job.status == "cancelled"
            assert "remote_result_generation" not in job.provenance
            assert not Path(job.output_dir).exists()
    finally:
        release.set()
        if not pull.done():
            pull.cancel()
        await asyncio.gather(pull, return_exceptions=True)
        if cancel is not None:
            if not cancel.done():
                cancel.cancel()
            await asyncio.gather(cancel, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["attempt", "digest", "manifest", "plan", "generation", "native_root", "published_root"]
)
async def test_retained_locator_rejects_changed_authority(store, tmp_path, change):
    async with store() as s:
        job = await s.get(Job, "job")
        job.output_dir = str(tmp_path / "science")
        job.status = job.queue_status = "completed"
        _, incoming, _, _ = _sealed_generation(job)
        root, _ = gen.publish(job, incoming)
        job.child_output_dir = str(root / "continued")
        rec = dict(job.provenance["remote_execution_receipt"], published_output_dir=job.child_output_dir)
        job.provenance = dict(job.provenance, remote_execution_receipt=rec)
        gen.recover(job)
        if change == "attempt":
            job.remote_attempt_id = "foreign"
        elif change == "digest":
            rec["result_manifest_sha256"] = "0" * 64
        elif change == "manifest":
            (root / "result-manifest.json").write_text("{}")
        elif change == "plan":
            rec["plan_sha256"] = "0" * 64
        elif change == "generation":
            rec["generation"] = 2
            rec["terminal_status"] = dict(rec["terminal_status"], generation=2)
        elif change == "native_root":
            rec["native_output_directory"] = "/foreign/results"
            rec["terminal_status"] = dict(rec["terminal_status"], native_output_directory="/foreign/results")
        elif change == "published_root":
            rec["published_output_dir"] = str(tmp_path / "foreign")
        job.provenance = dict(job.provenance, remote_execution_receipt=rec)
        await s.commit()
    async with mounted(store) as client:
        response = await client.get("/api/jobs/job/remote-artifacts")
        assert response.status_code == 409, response.text
        logs = (await client.get("/api/jobs/job/logs")).json()
        assert logs["nextflow_log"] is None
        assert logs["remote_read_error"]


@pytest.mark.asyncio
async def test_recovery_actuator_with_existing_controller_guard_is_idempotent(store, tmp_path, monkeypatch):
    async with store() as s:
        job = await s.get(Job, "job")
        job.output_dir = str(tmp_path / "science")
        job.queue_status = "cancelling"
        job.provenance = {"remote_execution_receipt": {"result_manifest_sha256": "a" * 64}}
        await s.commit()
    monkeypatch.setattr(ex, "_connection_for_attempt", lambda *_: (None, "/fixture/attempt"))
    monkeypatch.setattr(ex, "_worker_argv", lambda _, op, *args: [op])

    async def rpc(*_, **__):
        return SimpleNamespace(stdout=_success_status().model_dump_json())

    monkeypatch.setattr(ex, "run_remote", rpc)
    with ex._controller_attempt_guard(job.id) as owned:
        assert owned
        for _ in range(2):
            assert await asyncio.wait_for(ex.cancel_remote_job(job, guard_owned=True), 1)


def test_cross_process_control_long_path_and_foreign_destination(tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "get_data_root", lambda: tmp_path)
    job = job_at(tmp_path / ("long" * 45))
    job.provenance = {"remote_execution_receipt": {"result_manifest_sha256": "a" * 64}}
    incoming = gen.staging_path(job, "a" * 64)
    incoming.mkdir(parents=True)
    pid = os.fork()
    if pid == 0:
        try:
            with ex._controller_attempt_guard(job.id) as owned:
                assert owned
                gen.begin_transfer(incoming)
                asyncio.run(
                    transport._run_owned([sys.executable, "-c", _TRANSFER_WRITER, str(incoming), "fork"], incoming, timeout=15)
                )
            os._exit(0)
        except BaseException:
            os._exit(1)
    try:
        _wait_for_transfer(lambda: (incoming / "ready").exists() and "writer" in _transfer_record(incoming))
        assert asyncio.run(transport.cancel_owned_transfer(incoming.with_name("foreign"))) is None
        active = _transfer_record(incoming)
        stale = dict(active, supervisor=dict(active["supervisor"], start_ticks=active["supervisor"]["start_ticks"] - 1))
        gen.durable_json(gen.transfer_marker(incoming), stale)
        assert asyncio.run(transport.cancel_owned_transfer(incoming)) is False
        assert _transfer_record(incoming)["phase"] == "supervising"
        gen.durable_json(gen.transfer_marker(incoming), active)
        assert asyncio.run(ex.cancel_local_result_transfer(job))
        assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0
        pid = None
        assert _transfer_record(incoming)["phase"] == "quiescent"
        before = (incoming / "partial").read_bytes()
        assert asyncio.run(ex.cancel_local_result_transfer(job))
        assert not gen.transfer_marker(incoming).exists()
        assert (incoming / "partial").read_bytes() == before
        with ex._controller_attempt_guard(job.id) as owned:
            assert owned
            assert not asyncio.run(ex.cancel_local_result_transfer(job, timeout=0.1))
            assert asyncio.run(ex.cancel_local_result_transfer(job, guard_owned=True))
    finally:
        if pid is not None:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
