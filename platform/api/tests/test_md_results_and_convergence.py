"""Lean behavioral tests for MD results, replica protocol matching, convergence diagnostics, and artifact streaming."""
from __future__ import annotations

import copy
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from starlette.requests import Request

import services.md.results as md_results_module
from routers.md_results import _stream_verified_artifact
from scripts.bms_md.contract import write_atom_order_manifest
from services.md.results import (
    MDJobRecord,
    MDResultError,
    analysis_report,
    artifact_inventory,
    completed_rmsd_reports,
    completion_barrier,
    resolve_artifact,
    summary,
)
from services.stats_toolkit_client import StatsToolkitClient, StatsToolkitError


def _record(path: Path, root: Path, **extra: Any) -> dict[str, Any]:
    return {
        "path": path.relative_to(root).as_posix(),
        "bytes": path.stat().st_size,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        **extra,
    }


def _md_job_tree(tmp_path: Path):
    job_id = "md-job-1"
    replica_root = tmp_path / "replicas" / "replica_0"
    replica_root.mkdir(parents=True)
    topology = replica_root / "final.pdb"
    trajectory = replica_root / "production.xtc"
    topology.write_text(
        "ATOM      1  N   ALA A   1      11.000  12.000  13.000  1.00 20.00           N\nEND\n",
        encoding="utf-8",
    )
    trajectory.write_bytes(b"trajectory")
    atom_order = replica_root / "atom-order-manifest.json"
    _, identity = write_atom_order_manifest(topology, atom_order)
    from scripts.bms_md.native_config import replica_seed as derive_replica_seed

    engine_runtime = {"sif_sha256": "9" * 64, "image_name": "gromacs-md-2026.2.sif"}
    job_spec = {
        "schema": "bms.md.job.v3",
        "job_id": job_id,
        "engine": "gromacs",
        "replicas": 1,
        "random_seed": 20260717,
        "engine_runtime": engine_runtime,
    }
    manifest = {
        "schema": "bms.md.run.v1",
        "job_schema": "bms.md.job.v3",
        "status": "completed",
        "created_at": "2026-11-28T00:00:00Z",
        "job_id": job_id,
        "replica_index": 0,
        "orchestration_seed": 20260717,
        "replica_seed": derive_replica_seed(20260717, 0),
        "engine": {"name": "gromacs", "version": "2026.2", "platform": "CUDA", "runtime": engine_runtime},
        "config": job_spec,
        "stages": {"production": {"status": "completed"}},
        "artifacts": {
            "final_coordinates": _record(topology, replica_root, semantic_role="analysis_topology", atom_order_identity=identity),
            "representative_structure": {
                **_record(topology, replica_root, semantic_role="representative_structure"),
                "source_trajectory_sha256": hashlib.sha256(trajectory.read_bytes()).hexdigest(),
            },
            "trajectory": _record(trajectory, replica_root, semantic_role="analysis_trajectory", atom_order_identity=identity),
            "atom_order_manifest": _record(atom_order, replica_root, semantic_role="atom_order_manifest", atom_order_identity=identity),
        },
    }
    manifest_path = replica_root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    aggregate = {
        "schema": "bms.md.aggregate.v1",
        "status": "completed",
        "job_id": job_id,
        "replicas": [{"replica_index": 0, "manifest": "replicas/replica_0/manifest.json"}],
    }
    (tmp_path / "manifest.json").write_text(json.dumps(aggregate), encoding="utf-8")
    job = SimpleNamespace(
        id=job_id,
        model_id="molecular_dynamics",
        output_dir=str(tmp_path),
        child_output_dir=None,
        params={"md_job_spec": job_spec},
        provenance={},
    )
    return job, manifest_path, trajectory


def _completed_md_report_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, point_count: int = 4):
    monkeypatch.setenv("BMS_MD_RESULT_ROOT", str(tmp_path))
    raw_job, manifest_path, _trajectory = _md_job_tree(tmp_path)
    job = cast(MDJobRecord, raw_job)
    analysis_dir = tmp_path / "analysis"
    analysis_dir.mkdir()
    report_path = analysis_dir / "md_analysis_replica_0.json"
    timeseries_path = analysis_dir / "timeseries.parquet"
    residue_metrics_path = analysis_dir / "residue_metrics.parquet"
    timeseries_path.write_bytes(b"t")
    residue_metrics_path.write_bytes(b"r")
    manifest = json.loads(manifest_path.read_text())
    report = {
        "schema": "bms.md.analysis.v1",
        "status": "completed",
        "method": "md_backbone_rmsd_v1",
        "created_at": "2026-11-28T00:00:00Z",
        "job_id": job.id,
        "replica": 0,
        "inputs": {
            "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
            "topology_sha256": manifest["artifacts"]["final_coordinates"]["sha256"],
            "trajectory_sha256": manifest["artifacts"]["trajectory"]["sha256"],
            "atom_order_manifest_sha256": manifest["artifacts"]["atom_order_manifest"]["sha256"],
            "atom_order_identity": manifest["artifacts"]["final_coordinates"]["atom_order_identity"],
        },
        "tool": {
            "name": "MDAnalysis",
            "version": "2.9.0",
            "implementation_sha256": md_results_module.expected_analysis_implementation_sha256(),
            "runtime_sif_sha256": "a" * 64,
        },
        "selection": "protein and backbone",
        "reference": "first_admitted_frame",
        "policy": {
            "pbc": "nojump_then_center_protein",
            "alignment": "mass_weighted_backbone_fit",
            "exclusions": "non_protein_and_non_backbone",
            "requested_stride": 1,
            "effective_stride": 1,
            "max_points": point_count,
        },
        "policy_sha256": "3" * 64,
        "frame_admission": {
            "source_frame_count": point_count,
            "admitted_frame_count": point_count,
            "first_source_frame": 0,
            "last_source_frame": 10 * (point_count - 1),
            "first_time_ps": 0.0,
            "last_time_ps": 20.0 * (point_count - 1),
        },
        "units": {"time": "ps", "rmsd": "angstrom"},
        "points": [
            {
                "replica": 0,
                "source_frame": 10 * i,
                "time_ps": 20.0 * i,
                "rmsd_angstrom": float(i % 2),
                "radius_of_gyration_angstrom": 10.0 + 0.1 * (i % 2),
            }
            for i in range(point_count)
        ],
        "summary": {"count": point_count, "min": 0.0, "mean": 0.5, "max": 1.0, "final": 1.0},
        "residue_metrics": [],
        "block_statistics": [],
        "evidence": {"status": "insufficient_evidence", "reason": "one replica", "statistical_unit": "replica", "frames_are_independent_replicates": False},
        "observables": {"backbone_rmsd": "completed", "backbone_rmsf": "completed", "radius_of_gyration": "completed", "sasa": "unavailable_validated_backend"},
        "specialized_analyzers": [],
        "derived_artifacts": {
            "timeseries": _record(timeseries_path, analysis_dir),
            "residue_metrics": _record(residue_metrics_path, analysis_dir),
        },
    }
    scientific = {k: v for k, v in report.items() if k not in {"created_at", "analysis_identity_sha256"}}
    report["analysis_identity_sha256"] = hashlib.sha256(
        json.dumps(scientific, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    report_path.write_text(json.dumps(report), encoding="utf-8")
    sidecar = {
        "schema": "bms.md.analysis-artifacts.v1",
        "status": "completed",
        "job_id": job.id,
        "replica": 0,
        "input_manifest_sha256": report["inputs"]["manifest_sha256"],
        "analysis_identity_sha256": report["analysis_identity_sha256"],
        "artifacts": {
            "analysis_report": _record(report_path, analysis_dir, semantic_role="md_analysis_report"),
            "timeseries": {**report["derived_artifacts"]["timeseries"], "semantic_role": "md_analysis_timeseries"},
            "residue_metrics": {**report["derived_artifacts"]["residue_metrics"], "semantic_role": "md_analysis_residue_metrics"},
        },
    }
    (analysis_dir / "md_analysis_replica_0.artifacts.json").write_text(json.dumps(sidecar), encoding="utf-8")
    return raw_job, manifest_path, report_path, sidecar


def test_replica_reporting_never_pools_frames_as_biological_replicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also reused as fixture producer by test_component_projection_native_retry.py."""
    raw_job, manifest_path, report_path, _sidecar = _completed_md_report_tree(tmp_path, monkeypatch)
    job = cast(MDJobRecord, raw_job)
    analysis_dir = report_path.parent
    result = analysis_report(job)
    assert result["ensemble"]["statistical_unit"] == "replica"
    assert result["ensemble"]["frame_pooling"] is False
    assert result["ensemble"]["completed_replicas"] == 1
    assert result["evidence"]["status"] == "insufficient_evidence"

    aggregate_path = tmp_path / "manifest.json"
    aggregate = json.loads(aggregate_path.read_text(encoding="utf-8"))
    aggregate["lineage"] = {"completed_children": 1, "failed_children": 0, "cancelled_children": 0, "child_ids": ["replica-child-0"]}
    aggregate_path.write_text(json.dumps(aggregate), encoding="utf-8")

    collection = {
        "schema": "bms.md.analysis-collection.v1",
        "status": "completed",
        "job_id": job.id,
        "aggregate_manifest_sha256": hashlib.sha256(aggregate_path.read_bytes()).hexdigest(),
        "replica_manifest_set_sha256": hashlib.sha256(
            json.dumps([(0, hashlib.sha256(manifest_path.read_bytes()).hexdigest())], separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
        "required_analysis_children": 1,
        "completed_analysis_children": 1,
        "failed_analysis_children": 0,
        "cancelled_analysis_children": 0,
        "child_ids": ["analysis-child-0"],
        "analyses": [{"replica_index": 0}],
    }
    collection_path = analysis_dir / "manifest.json"
    collection_path.write_text(json.dumps(collection), encoding="utf-8")
    barrier = {
        "schema": "bms.md.completion-barrier.v1",
        "status": "completed",
        "job_id": job.id,
        "aggregate_manifest_sha256": hashlib.sha256(aggregate_path.read_bytes()).hexdigest(),
        "analysis_manifest_sha256": hashlib.sha256(collection_path.read_bytes()).hexdigest(),
    }
    (tmp_path / "md_completion_barrier.json").write_text(json.dumps(barrier), encoding="utf-8")
    lifecycle = completion_barrier(job)
    assert lifecycle["dynamics_state"] == "completed"
    assert lifecycle["analysis_state"] == "completed"


def test_replica_protocol_accepts_multi_gpu_scheduler_placement_and_v3_offload() -> None:
    requested = {
        "schema": "bms.md.job.v3",
        "engine": "gromacs",
        "input": {"kind": "prepared", "coordinates": "a.gro", "topology": "a.top"},
        "execution": {"gpu_id": "0", "gpu_offload": "full", "ntmpi": 1, "ntomp": 8, "pin": "auto"},
        "stages": [{"name": "production", "mdp": {"integrator": "md", "nsteps": 5000}}],
    }
    observed = copy.deepcopy(requested)
    observed["execution"]["scheduler_gpu_id"] = "3"
    assert md_results_module._replica_protocol_matches(requested, observed, replica_index=1) is True

    bad_gpu = copy.deepcopy(observed)
    bad_gpu["execution"]["scheduler_gpu_id"] = "not-a-gpu"
    assert md_results_module._replica_protocol_matches(requested, bad_gpu, replica_index=1) is False


def test_completed_rmsd_reports_handles_selection_method_and_excludes_biased_windows() -> None:
    s = {"count": 1, "min": 1.0, "mean": 1.0, "max": 1.0, "final": 1.0}
    reports = [
        {"replica": 0, "status": "completed", "method": "md_backbone_rmsd_v1", "summary": s, "points": [{"time_ps": 1, "rmsd_angstrom": 1.0}]},
        {"replica": 1, "status": "completed", "method": "md_selection_rmsd_v1", "summary": s, "points": [{"time_ps": 1, "rmsd_angstrom": 1.2}]},
        {"replica": 2, "status": "completed", "method": "md_backbone_rmsd_v1", "summary": s, "points": [{"time_ps": 1, "rmsd_angstrom": 5.0}]},
    ]
    unbiased = completed_rmsd_reports(reports, biased_replicas={2})
    assert [r["replica"] for r in unbiased] == [0, 1]


def test_convergence_diagnostics_drops_frame0_guards_low_ess_and_surfaces_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_inputs: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-1", "name": "BioModStack analyses"}]})
        body = json.loads(request.content.decode())
        seen_inputs.append(body["inputs"])
        return httpx.Response(
            200,
            json={
                "run_id": "run-1",
                "workspace_id": "ws-1",
                "tool_id": "timeseries.convergence_diagnostics",
                "status": "completed",
                "result": {
                    "n": len(body["inputs"]["values"]),
                    "tau_int": 2.5,
                    "statistical_inefficiency": 6.0,
                    "effective_sample_size": 3.2,  # below 5.0 threshold -> must override converged=False
                    "block_sem": 0.05,
                    "naive_sem": 0.02,
                    "geweke_z": 0.2,
                    "geweke_p_value": 0.84,
                    "changepoint_time": 20.0,
                    "equilibrated_after_index": 0,
                    "drift_slope": 0.0,
                    "drift_p_value": 0.9,
                    "converged": True,
                    "method_version": "1.0.0",
                },
            },
        )

    client = StatsToolkitClient(base_url="http://stats.test", transport=httpx.MockTransport(handler))
    monkeypatch.setattr("services.stats_toolkit_client.get_stats_toolkit_client", lambda **_: client)

    # Frame 0 has RMSD == 0.0 transient; must be dropped before Stats Toolkit call
    points = [{"time_ps": 0.0, "rmsd_angstrom": 0.0}] + [
        {"time_ps": float((i + 1) * 10), "rmsd_angstrom": 1.2 + 0.05 * (i % 3)} for i in range(12)
    ]
    diag = md_results_module._compute_replica_convergence_diagnostics([{"replica": 0, "points": points}])
    assert diag is not None
    assert len(seen_inputs) == 1
    assert seen_inputs[0]["times"][0] == pytest.approx(10.0)
    rep = diag["replicas"][0]
    assert rep["tau_int_frames"] == pytest.approx(2.5)
    assert rep["converged"] is False
    assert rep.get("convergence_caveat") == "insufficient_effective_sample_size"

    # HTTP 422 (StatsToolkitError) surfaces per-replica failure rather than swallowing silently
    def fail_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-1", "name": "BioModStack analyses"}]})
        return httpx.Response(422, json={"detail": "bad series"})

    fail_client = StatsToolkitClient(base_url="http://stats.test", transport=httpx.MockTransport(fail_handler))
    monkeypatch.setattr("services.stats_toolkit_client.get_stats_toolkit_client", lambda **_: fail_client)
    failed = md_results_module._compute_replica_convergence_diagnostics([{"replica": 0, "points": points}])
    assert failed is not None and failed["status"] == "failed"
    assert failed["errors"]


def test_stream_verified_artifact_etag_304_and_range_416() -> None:
    digest = "a" * 64
    etag = f'"sha256:{digest}"'
    req_304 = Request({"type": "http", "method": "GET", "path": "/", "headers": [(b"if-none-match", etag.encode())]})
    h1 = io.BytesIO(b"abcdef")
    res_304 = _stream_verified_artifact(h1, name="final.pdb", size=6, request=req_304, sha256=digest)
    assert res_304.status_code == 304
    assert res_304.headers["etag"] == etag
    assert "immutable" in res_304.headers["cache-control"]
    assert h1.closed

    req_416 = Request({"type": "http", "method": "GET", "path": "/", "headers": [(b"range", b"bytes=6-9")]})
    h2 = io.BytesIO(b"abcdef")
    res_416 = _stream_verified_artifact(h2, name="trajectory.xtc", size=6, request=req_416, sha256=digest)
    assert res_416.status_code == 416
    assert h2.closed


@pytest.mark.asyncio
async def test_project_durable_md_artifacts_accepts_aliased_analysis_trajectory(tmp_path: Path) -> None:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from database import Base, Job, JobArtifact, MdAttemptSegment, MdReplicaRun, MdRun
    from services.md.artifacts import project_durable_md_artifacts

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'md_alias.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with Session() as session:
            parent = Job(id="md-parent", name="md", model_id="molecular_dynamics", mode="simulate", status="completed", params={})
            child = Job(id="md-child-0", name="md-r0", model_id="molecular_dynamics", mode="simulate",
                        status="completed", params={}, parent_job_id="md-parent", child_stage="md_replica")
            md_run = MdRun(job_id="md-parent", normalized_request={}, request_sha256="0" * 64, phase="completed",
                           chemistry_profile_id="amber", chemistry_profile_sha256="d" * 64, chemistry_assurance="qualified")
            replica = MdReplicaRun(id="rep-0", md_job_id="md-parent", replica_index=0, child_job_id="md-child-0", attempt=1, state="completed", engine="gromacs")
            segment = MdAttemptSegment(id="seg-0", replica_run_id="rep-0", segment_index=0, state="completed", execution_plan_sha256="c" * 64, compatibility_key="gromacs:test")
            traj_sha = "a" * 64
            map_sha = "b" * 64
            traj_art = JobArtifact(
                id="art-traj", owner_job_id="md-child-0", attempt=1,
                logical_path="replicas/replica_0/production/production.xtc",
                storage_path=str(tmp_path / "production.xtc"),
                sha256=traj_sha, bytes=128, media_type="application/octet-stream",
                provenance={
                    "schema": "bms.md.artifact-provenance.v1",
                    "md_job_id": "md-parent",
                    "replica_run_id": "rep-0",
                    "segment_id": "seg-0",
                    "semantic_role": "md_artifact:stage_production_trajectory",
                    "semantic_roles": ["analysis_trajectory", "md_artifact:stage_production_trajectory"],
                    "sources": [],
                },
            )
            map_art = JobArtifact(
                id="art-map", owner_job_id="md-child-0", attempt=1,
                logical_path="replicas/replica_0/analysis/trajectory-frame-map.json",
                storage_path=str(tmp_path / "trajectory-frame-map.json"),
                sha256=map_sha, bytes=64, media_type="application/json",
                provenance={
                    "schema": "bms.md.artifact-provenance.v1",
                    "md_job_id": "md-parent",
                    "replica_run_id": "rep-0",
                    "segment_id": "seg-0",
                    "semantic_role": "trajectory_frame_map",
                    "sources": [{"artifact_id": "art-traj", "sha256": traj_sha}],
                },
            )
            session.add_all([parent, child, md_run, replica, segment, traj_art, map_art])
            await session.commit()

            projection = await project_durable_md_artifacts(
                session, job_id="md-parent", replicas=[replica], segments=[segment], checkpoints=[]
            )
            assert projection.payload["status"] == "bound"
            assert len(projection.payload["artifacts"]) == 2
    finally:
        await engine.dispose()
