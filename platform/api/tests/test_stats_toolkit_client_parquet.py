"""Unit tests for zero-copy local Parquet client plumbing and MD Parquet wiring."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base, Job
from routers.md_results import get_md_analysis
from services import stats_toolkit_client as stc
from services.md.results import _compute_replica_convergence_diagnostics
from services.stats_toolkit_client import (
    BMS_STATS_PARQUET_ROOT_MAP_ENV,
    StatsToolkitClient,
    StatsToolkitError,
    StatsToolkitUnavailableError,
    StatsToolkitValidationError,
    clear_workspace_cache,
    translate_local_parquet_path,
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_translate_local_parquet_path_mapping_specificity_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_a = tmp_path / "bms_results"
    root_sub = root_a / "nested"
    root_b = tmp_path / "archive"
    sibling = tmp_path / "bms_results_other"
    for directory in (root_a, root_sub, root_b, sibling):
        directory.mkdir(parents=True, exist_ok=True)
    file_a = root_a / "job1" / "md_analysis_replica_0.timeseries.parquet"
    file_a.parent.mkdir(parents=True, exist_ok=True)
    file_a.write_bytes(b"PAR1xxxxPAR1")
    file_sub = root_sub / "deep.parquet"
    file_sub.write_bytes(b"PAR1yyyyPAR1")
    file_b = root_b / "cohort.parquet"
    file_b.write_bytes(b"PAR1zzzzPAR1")
    file_sibling = sibling / "escape.parquet"
    file_sibling.write_bytes(b"PAR1wwwwPAR1")

    # Unconfigured env returns None
    monkeypatch.delenv(BMS_STATS_PARQUET_ROOT_MAP_ENV, raising=False)
    assert translate_local_parquet_path(file_a) is None

    # Blank env returns None
    monkeypatch.setenv(BMS_STATS_PARQUET_ROOT_MAP_ENV, "   ")
    assert translate_local_parquet_path(file_a) is None

    # Semicolon-separated entries with whitespace, malformed entry, and overlapping prefix
    monkeypatch.setenv(
        BMS_STATS_PARQUET_ROOT_MAP_ENV,
        f" ; malformed_entry ; {root_a}=/mnt/private/bms-readonly/bms_results ; "
        f"{root_sub}=/mnt/private/bms-readonly/nested_override/ ; {root_b}=/mnt/private/archive",
    )
    assert translate_local_parquet_path(file_a) == "/mnt/private/bms-readonly/bms_results/job1/md_analysis_replica_0.timeseries.parquet"
    # Longest prefix wins for nested root
    assert translate_local_parquet_path(file_sub) == "/mnt/private/bms-readonly/nested_override/deep.parquet"
    assert translate_local_parquet_path(file_b) == "/mnt/private/archive/cohort.parquet"
    # Sibling prefix confusion rejected
    assert translate_local_parquet_path(file_sibling) is None
    # Root directory itself rejected
    assert translate_local_parquet_path(root_a) is None
    # Relative path and NUL byte rejected
    assert translate_local_parquet_path("relative/file.parquet") is None
    assert translate_local_parquet_path(f"{file_a}{chr(0)}") is None
    # Traversal outside root rejected
    assert translate_local_parquet_path(root_a / ".." / "bms_results_other" / "escape.parquet") is None


def test_translate_local_parquet_path_rejects_symlink_escapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    secret = outside / "secret.parquet"
    secret.write_bytes(b"PAR1secretPAR1")
    inside_real = allowed / "real.parquet"
    inside_real.write_bytes(b"PAR1insidePAR1")

    escaping_file_link = allowed / "escape_file.parquet"
    escaping_file_link.symlink_to(secret)
    escaping_dir_link = allowed / "escape_dir"
    escaping_dir_link.symlink_to(outside)
    internal_link = allowed / "internal_alias.parquet"
    internal_link.symlink_to(inside_real)

    monkeypatch.setenv(BMS_STATS_PARQUET_ROOT_MAP_ENV, f"{allowed}=/mnt/private/ro/allowed")

    assert translate_local_parquet_path(escaping_file_link) is None
    assert translate_local_parquet_path(escaping_dir_link / "secret.parquet") is None
    # Symlink staying strictly inside allowed root resolves to realpath inside root
    assert translate_local_parquet_path(internal_link) == "/mnt/private/ro/allowed/real.parquet"


def test_register_local_parquet_streams_sha256_and_posts_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    root = tmp_path / "bms_results"
    root.mkdir()
    pq_file = root / "large_trace.parquet"
    payload_bytes = b"PAR1" + (b"0123456789abcdef" * 200) + b"PAR1"
    pq_file.write_bytes(payload_bytes)
    expected_digest = _sha256_bytes(payload_bytes)

    # Force multi-chunk streaming read with tiny chunk size
    monkeypatch.setattr(stc, "_SHA256_CHUNK_BYTES", 64)
    monkeypatch.setenv(BMS_STATS_PARQUET_ROOT_MAP_ENV, f"{root}=/mnt/private/bms-ro")

    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-pq", "name": "BioModStack analyses"}]})
        if request.method == "POST" and request.url.path == "/api/v1/datasets/import":
            body = json.loads(request.content.decode("utf-8"))
            captured.append(body)
            return httpx.Response(
                201,
                json={
                    "dataset_version_id": "dsv_123",
                    "workspace_id": body["workspace_id"],
                    "name": body["name"],
                    "columns": [
                        {"column_id": "col_t", "display_name": "time_ps", "source_name": "time_ps"},
                        {"column_id": "col_r", "display_name": "rmsd_angstrom", "source_name": "rmsd_angstrom"},
                    ],
                },
            )
        return httpx.Response(404)

    client = StatsToolkitClient(base_url="http://stats-pq.test", transport=httpx.MockTransport(handler))
    ds = client.register_local_parquet(local_path=pq_file, name="MD Trace")
    assert ds["dataset_version_id"] == "dsv_123"
    assert captured == [
        {
            "workspace_id": "ws-pq",
            "name": "MD Trace",
            "local_path": "/mnt/private/bms-ro/large_trace.parquet",
            "expected_sha256": expected_digest,
        }
    ]

    # Explicit expected_sha256 is respected and lowercased
    explicit_sha = "A" * 64
    client.register_local_parquet(
        local_path=pq_file,
        name="MD Trace Explicit",
        workspace_id="ws-explicit",
        expected_sha256=explicit_sha,
    )
    assert captured[1]["workspace_id"] == "ws-explicit"
    assert captured[1]["expected_sha256"] == "a" * 64

    # Malformed expected_sha256 raises StatsToolkitValidationError without HTTP call
    with pytest.raises(StatsToolkitValidationError, match="64-character hex"):
        client.register_local_parquet(local_path=pq_file, name="Bad SHA", expected_sha256="not-a-sha")

    # Unmapped path raises StatsToolkitValidationError without HTTP call
    monkeypatch.delenv(BMS_STATS_PARQUET_ROOT_MAP_ENV, raising=False)
    with pytest.raises(StatsToolkitValidationError, match="BMS_STATS_PARQUET_ROOT_MAP"):
        client.register_local_parquet(local_path=pq_file, name="Unmapped")


def test_run_tool_on_dataset_submits_canonical_request_and_polls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_workspace_cache()
    monkeypatch.setattr(stc.time, "sleep", lambda _s: None)
    seen_post: list[tuple[dict[str, Any], dict[str, str]]] = []
    poll_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            body = json.loads(request.content.decode("utf-8"))
            seen_post.append((body, dict(request.headers)))
            return httpx.Response(
                200,
                json={
                    "run_id": "run_ds_1",
                    "workspace_id": body["workspace_id"],
                    "tool_id": body["tool_id"],
                    "status": "running",
                },
            )
        if request.method == "GET" and request.url.path == "/api/v1/runs/run_ds_1":
            poll_count += 1
            if poll_count == 1:
                return httpx.Response(200, json={"run_id": "run_ds_1", "status": "running"})
            return httpx.Response(
                200,
                json={
                    "run_id": "run_ds_1",
                    "workspace_id": "ws-ds",
                    "tool_id": "timeseries.convergence_diagnostics",
                    "tool_version": "1.0.0",
                    "status": "completed",
                    "result": {"n": 500, "block_sem": 0.015, "converged": True, "method_version": "1.0.0"},
                },
            )
        return httpx.Response(404)

    client = StatsToolkitClient(base_url="http://stats-ds.test", transport=httpx.MockTransport(handler))
    run_ref, outputs = client.run_tool_on_dataset(
        "timeseries.convergence_diagnostics",
        dataset_version_id="dsv_abc",
        variables={"values": ["col_r"], "times": ["col_t"]},
        parameters={"alpha": 0.05},
        workspace_id="ws-ds",
        idempotency_key="idem-ds-1",
    )
    assert poll_count == 2
    assert seen_post[0][0] == {
        "schema_version": "1.0",
        "workspace_id": "ws-ds",
        "tool_id": "timeseries.convergence_diagnostics",
        "dataset_version_id": "dsv_abc",
        "variables": {"values": ["col_r"], "times": ["col_t"]},
        "parameters": {"alpha": 0.05},
    }
    assert "inputs" not in seen_post[0][0]
    assert seen_post[0][1].get("idempotency-key") == "idem-ds-1"
    assert run_ref == {
        "run_id": "run_ds_1",
        "workspace_id": "ws-ds",
        "tool_id": "timeseries.convergence_diagnostics",
        "tool_version": "1.0.0",
        "method_version": "1.0.0",
    }
    assert outputs["n"] == 500
    assert outputs["block_sem"] == pytest.approx(0.015)


def test_run_tool_on_local_parquet_binds_display_names_to_column_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    root = tmp_path / "results"
    root.mkdir()
    pq_file = root / "trace.parquet"
    pq_file.write_bytes(b"PAR1test-contentPAR1")
    monkeypatch.setenv(BMS_STATS_PARQUET_ROOT_MAP_ENV, f"{root}=/mnt/private/bms-readonly")

    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        calls.append((request.method, request.url.path, body))
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-bind", "name": "BioModStack analyses"}]})
        if request.url.path == "/api/v1/datasets/import":
            return httpx.Response(
                201,
                json={
                    "dataset_version_id": "dsv_bind_1",
                    "workspace_id": "ws-bind",
                    "columns": [
                        {"column_id": "cid_rmsd_99", "display_name": "rmsd_angstrom", "source_name": "rmsd_angstrom"},
                        {"column_id": "cid_time_42", "display_name": "time_ps", "source_name": "time_ps"},
                    ],
                },
            )
        if request.url.path == "/api/v1/runs":
            return httpx.Response(
                200,
                json={
                    "run_id": "run_bind_1",
                    "workspace_id": "ws-bind",
                    "tool_id": body["tool_id"],
                    "status": "completed",
                    "result": {"n": 128, "converged": True, "method_version": "1.0.0"},
                },
            )
        return httpx.Response(404)

    client = StatsToolkitClient(base_url="http://stats-bind.test", transport=httpx.MockTransport(handler))
    run_ref, result = client.run_tool_on_local_parquet(
        "timeseries.convergence_diagnostics",
        local_path=pq_file,
        dataset_name="Replica 0",
        column_bindings={"values": ["rmsd_angstrom"], "times": ["time_ps"]},
        parameters={"alpha": 0.05},
        inline_fallback_payload={"values": [1.0] * 12, "times": list(range(12))},
    )
    assert run_ref["run_id"] == "run_bind_1"
    assert result["n"] == 128

    import_calls = [c for c in calls if c[1] == "/api/v1/datasets/import"]
    run_calls = [c for c in calls if c[1] == "/api/v1/runs"]
    assert len(import_calls) == 1
    assert import_calls[0][2]["local_path"] == "/mnt/private/bms-readonly/trace.parquet"
    assert import_calls[0][2]["expected_sha256"] == _sha256_bytes(b"PAR1test-contentPAR1")
    assert len(run_calls) == 1
    assert run_calls[0][2] == {
        "schema_version": "1.0",
        "workspace_id": "ws-bind",
        "tool_id": "timeseries.convergence_diagnostics",
        "dataset_version_id": "dsv_bind_1",
        "variables": {"values": ["cid_rmsd_99"], "times": ["cid_time_42"]},
        "parameters": {"alpha": 0.05},
    }

    # Missing column name in registered dataset raises validation error
    with pytest.raises(StatsToolkitValidationError, match="missing_col"):
        client.run_tool_on_local_parquet(
            "timeseries.convergence_diagnostics",
            local_path=pq_file,
            dataset_name="Replica 0",
            column_bindings={"values": ["missing_col"]},
        )


@pytest.mark.parametrize("scenario", ["env_unset", "http_422", "http_403"])
def test_run_tool_on_local_parquet_automatic_inline_fallback(
    scenario: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    root = tmp_path / "results"
    root.mkdir()
    pq_file = root / "trace.parquet"
    pq_file.write_bytes(b"PAR1payloadPAR1")
    if scenario == "env_unset":
        monkeypatch.delenv(BMS_STATS_PARQUET_ROOT_MAP_ENV, raising=False)
    else:
        monkeypatch.setenv(BMS_STATS_PARQUET_ROOT_MAP_ENV, f"{root}=/mnt/private/bms-readonly")

    import_attempts = 0
    run_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal import_attempts
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-fb", "name": "BioModStack analyses"}]})
        if request.url.path == "/api/v1/datasets/import":
            import_attempts += 1
            if scenario == "http_422":
                return httpx.Response(422, json={"detail": "local parquet registration is disabled"})
            if scenario == "http_403":
                return httpx.Response(403, json={"detail": "forbidden parquet root"})
        if request.url.path == "/api/v1/runs":
            body = json.loads(request.content.decode("utf-8"))
            run_bodies.append(body)
            return httpx.Response(
                200,
                json={
                    "run_id": "run_inline_fb",
                    "workspace_id": "ws-fb",
                    "tool_id": body["tool_id"],
                    "status": "completed",
                    "result": {"n": 12, "converged": True, "method_version": "1.0.0"},
                },
            )
        return httpx.Response(404)

    client = StatsToolkitClient(base_url="http://stats-fb.test", transport=httpx.MockTransport(handler))
    inline_payload = {"values": [float(i) for i in range(12)], "times": [float(i * 10) for i in range(12)]}
    run_ref, result = client.run_tool_on_local_parquet(
        "timeseries.convergence_diagnostics",
        local_path=pq_file,
        dataset_name="Fallback Trace",
        column_bindings={"values": ["rmsd_angstrom"], "times": ["time_ps"]},
        inline_fallback_payload=inline_payload,
    )
    assert run_ref["run_id"] == "run_inline_fb"
    assert result["n"] == 12
    assert len(run_bodies) == 1
    assert run_bodies[0]["inputs"] == inline_payload
    assert "dataset_version_id" not in run_bodies[0]
    if scenario == "env_unset":
        assert import_attempts == 0
    else:
        assert import_attempts == 1

    # Without inline_fallback_payload, 422 / 403 / unmapped raises instead of swallowing
    expected_exc = StatsToolkitError if scenario == "http_403" else StatsToolkitValidationError
    with pytest.raises(expected_exc):
        client.run_tool_on_local_parquet(
            "timeseries.convergence_diagnostics",
            local_path=pq_file,
            dataset_name="No Fallback",
            column_bindings={"values": ["rmsd_angstrom"]},
        )


def test_run_tool_on_local_parquet_propagates_503_without_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    root = tmp_path / "results"
    root.mkdir()
    pq_file = root / "trace.parquet"
    pq_file.write_bytes(b"PAR1payloadPAR1")
    monkeypatch.setenv(BMS_STATS_PARQUET_ROOT_MAP_ENV, f"{root}=/mnt/private/bms-readonly")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-503", "name": "BioModStack analyses"}]})
        if request.url.path == "/api/v1/datasets/import":
            return httpx.Response(503, json={"detail": "service unavailable"})
        raise AssertionError(f"unexpected fallback call: {request.url.path}")

    client = StatsToolkitClient(base_url="http://stats-503.test", transport=httpx.MockTransport(handler))
    with pytest.raises(StatsToolkitUnavailableError):
        client.run_tool_on_local_parquet(
            "timeseries.convergence_diagnostics",
            local_path=pq_file,
            dataset_name="Outage Trace",
            column_bindings={"values": ["rmsd_angstrom"]},
            inline_fallback_payload={"values": [1.0] * 12},
        )


@pytest.mark.asyncio
async def test_md_convergence_uses_local_parquet_when_mapped_and_falls_back_when_unmapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_md_results_and_convergence import _completed_md_report_tree

    clear_workspace_cache()
    record, _, _, _ = _completed_md_report_tree(tmp_path, monkeypatch, point_count=16)
    analysis_dir = tmp_path / "analysis"

    # 1. Mapped root -> get_md_analysis registers local Parquet and runs DatasetCreateRunRequest
    monkeypatch.setenv(BMS_STATS_PARQUET_ROOT_MAP_ENV, f"{tmp_path}=/mnt/private/bms-readonly/md_job")
    import_bodies: list[dict[str, Any]] = []
    run_bodies: list[dict[str, Any]] = []

    def mapped_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-md-pq", "name": "BioModStack analyses"}]})
        if request.method == "POST" and request.url.path == "/api/v1/datasets/import":
            import_bodies.append(body)
            return httpx.Response(
                201,
                json={
                    "dataset_version_id": "dsv_md_r0",
                    "workspace_id": "ws-md-pq",
                    "columns": [
                        {"column_id": "col_md_rmsd", "display_name": "rmsd_angstrom", "source_name": "rmsd_angstrom"},
                        {"column_id": "col_md_time", "display_name": "time_ps", "source_name": "time_ps"},
                    ],
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            run_bodies.append(body)
            return httpx.Response(
                200,
                json={
                    "run_id": "run_md_pq_1",
                    "workspace_id": "ws-md-pq",
                    "tool_id": "timeseries.convergence_diagnostics",
                    "status": "completed",
                    "result": {
                        "n": 16,
                        "tau_int": 1.2,
                        "statistical_inefficiency": 3.4,
                        "effective_sample_size": 4.7,
                        "block_sem": 0.03,
                        "naive_sem": 0.015,
                        "geweke_z": 0.1,
                        "geweke_p_value": 0.92,
                        "changepoint_time": 40.0,
                        "equilibrated_after_index": 2,
                        "drift_slope": 0.0001,
                        "drift_p_value": 0.85,
                        "converged": True,
                        "method_version": "1.0.0",
                    },
                },
            )
        return httpx.Response(404)

    monkeypatch.setattr(
        "services.stats_toolkit_client.get_stats_toolkit_client",
        lambda **_: StatsToolkitClient(base_url="http://stats-md-pq.test", transport=httpx.MockTransport(mapped_handler)),
    )

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            session.add(
                Job(
                    id=record.id,
                    name="md-parquet",
                    model_id="molecular_dynamics",
                    mode="simulate",
                    status="completed",
                    params=record.params,
                    output_dir=str(tmp_path),
                )
            )
            await session.commit()
            report = await get_md_analysis(record.id, session=session)
            conv = report["convergence_diagnostics"]
            assert conv["status"] == "available"
            assert conv["stats_run"]["run_id"] == "run_md_pq_1"
            assert conv["replicas"][0]["block_sem"] == pytest.approx(0.03)
    finally:
        await engine.dispose()

    assert len(import_bodies) == 1
    assert import_bodies[0]["local_path"] == "/mnt/private/bms-readonly/md_job/analysis/timeseries.parquet"
    assert len(run_bodies) == 1
    assert run_bodies[0]["dataset_version_id"] == "dsv_md_r0"
    assert run_bodies[0]["variables"] == {"values": ["col_md_rmsd"], "times": ["col_md_time"]}
    assert "inputs" not in run_bodies[0]

    # 2. Unmapped root -> _compute_replica_convergence_diagnostics falls back cleanly to inline JSON
    monkeypatch.delenv(BMS_STATS_PARQUET_ROOT_MAP_ENV, raising=False)
    inline_runs: list[dict[str, Any]] = []

    def inline_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-md-inline", "name": "BioModStack analyses"}]})
        if request.url.path == "/api/v1/datasets/import":
            raise AssertionError("must not call /api/v1/datasets/import when root map is unset")
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            body = json.loads(request.content.decode("utf-8"))
            inline_runs.append(body)
            return httpx.Response(
                200,
                json={
                    "run_id": "run_md_inline_1",
                    "workspace_id": "ws-md-inline",
                    "tool_id": "timeseries.convergence_diagnostics",
                    "status": "completed",
                    "result": {"n": 16, "block_sem": 0.04, "converged": True, "method_version": "1.0.0"},
                },
            )
        return httpx.Response(404)

    clear_workspace_cache()
    monkeypatch.setattr(
        "services.stats_toolkit_client.get_stats_toolkit_client",
        lambda **_: StatsToolkitClient(base_url="http://stats-md-inline.test", transport=httpx.MockTransport(inline_handler)),
    )
    completed_report = json.loads((analysis_dir / "md_analysis_replica_0.json").read_text(encoding="utf-8"))
    conv_inline = _compute_replica_convergence_diagnostics([completed_report], analysis_dir=analysis_dir)
    assert conv_inline is not None
    assert conv_inline["status"] == "available"
    assert conv_inline["stats_run"]["run_id"] == "run_md_inline_1"
    assert len(inline_runs) == 1
    assert "inputs" in inline_runs[0]
    # Frame 0 (deterministic RMSD == 0.0 reference transient) is dropped before convergence estimation.
    assert len(inline_runs[0]["inputs"]["values"]) == 15
    assert len(inline_runs[0]["inputs"]["times"]) == 15


def test_run_tool_on_dataset_error_semantics_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_workspace_cache()
    monkeypatch.setattr(stc.time, "sleep", lambda _s: None)

    # Local validation guards before HTTP
    dummy_client = StatsToolkitClient(
        base_url="http://stats-err.test",
        transport=httpx.MockTransport(lambda _r: httpx.Response(500)),
    )
    with pytest.raises(StatsToolkitValidationError, match="dataset_version_id"):
        dummy_client.run_tool_on_dataset("descriptive.summary", dataset_version_id="   ", variables={"columns": ["c1"]})
    with pytest.raises(StatsToolkitValidationError, match="variables"):
        dummy_client.run_tool_on_dataset("descriptive.summary", dataset_version_id="dsv_1", variables={})

    # Rejected run status -> StatsToolkitValidationError
    def rejected_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/runs":
            return httpx.Response(200, json={"run_id": "r_rej", "status": "rejected", "error": {"message": "bad column type"}})
        return httpx.Response(404)

    rej_client = StatsToolkitClient(base_url="http://stats-err.test", transport=httpx.MockTransport(rejected_handler))
    with pytest.raises(StatsToolkitValidationError, match="bad column type"):
        rej_client.run_tool_on_dataset("descriptive.summary", dataset_version_id="dsv_1", variables={"columns": ["c1"]}, workspace_id="ws-1")

    # recovery_required run status -> StatsToolkitUnavailableError
    def rec_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/runs":
            return httpx.Response(200, json={"run_id": "r_rec", "status": "recovery_required", "error": {"message": "corrupt"}})
        return httpx.Response(404)

    rec_client = StatsToolkitClient(base_url="http://stats-err.test", transport=httpx.MockTransport(rec_handler))
    with pytest.raises(StatsToolkitUnavailableError, match="requires recovery"):
        rec_client.run_tool_on_dataset("descriptive.summary", dataset_version_id="dsv_1", variables={"columns": ["c1"]}, workspace_id="ws-1")

    # Stuck running status exhausts poll cap -> StatsToolkitUnavailableError
    def stuck_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            return httpx.Response(200, json={"run_id": "r_stuck", "status": "queued"})
        if request.method == "GET" and request.url.path == "/api/v1/runs/r_stuck":
            return httpx.Response(200, json={"run_id": "r_stuck", "status": "running"})
        return httpx.Response(404)

    stuck_client = StatsToolkitClient(base_url="http://stats-err.test", transport=httpx.MockTransport(stuck_handler))
    with pytest.raises(StatsToolkitUnavailableError, match="did not reach terminal state"):
        stuck_client.run_tool_on_dataset(
            "descriptive.summary",
            dataset_version_id="dsv_1",
            variables={"columns": ["c1"]},
            workspace_id="ws-1",
            poll_timeout=10.0,
            poll_interval=0.01,
        )


@pytest.mark.parametrize("reject_status", [422, 403])
def test_md_convergence_falls_back_to_inline_when_parquet_import_rejected(
    reject_status: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pyarrow = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")

    clear_workspace_cache()
    analysis_dir = tmp_path / "analysis"
    analysis_dir.mkdir()
    points = [{"time_ps": float(i * 10), "rmsd_angstrom": 1.0 + 0.05 * (i % 3)} for i in range(16)]
    pq_path = analysis_dir / "md_analysis_replica_0.timeseries.parquet"
    pq.write_table(pyarrow.Table.from_pylist(points), pq_path)
    pq_sha = _sha256_bytes(pq_path.read_bytes())

    report = {
        "job_id": "job-md-fb",
        "replica": 0,
        "status": "completed",
        "method": "md_backbone_rmsd_v1",
        "points": points,
        "summary": {"count": 16, "mean": 1.05, "final": 1.0},
        "derived_artifacts": {
            "timeseries": {
                "path": pq_path.name,
                "bytes": pq_path.stat().st_size,
                "sha256": pq_sha,
            }
        },
    }
    monkeypatch.setenv(BMS_STATS_PARQUET_ROOT_MAP_ENV, f"{tmp_path}=/mnt/private/bms-readonly/md_fb")

    seen_imports: list[dict[str, Any]] = []
    seen_runs: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-md-fb", "name": "BioModStack analyses"}]})
        if request.method == "POST" and request.url.path == "/api/v1/datasets/import":
            seen_imports.append(body)
            return httpx.Response(reject_status, json={"detail": "parquet root rejected"})
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            seen_runs.append(body)
            return httpx.Response(
                200,
                json={
                    "run_id": f"run_md_fb_{reject_status}",
                    "workspace_id": "ws-md-fb",
                    "tool_id": "timeseries.convergence_diagnostics",
                    "status": "completed",
                    "result": {"n": 16, "block_sem": 0.02, "converged": True, "method_version": "1.0.0"},
                },
            )
        return httpx.Response(404)

    monkeypatch.setattr(
        "services.stats_toolkit_client.get_stats_toolkit_client",
        lambda **_: StatsToolkitClient(base_url="http://stats-md-fb.test", transport=httpx.MockTransport(handler)),
    )
    conv = _compute_replica_convergence_diagnostics([report], analysis_dir=analysis_dir)
    assert conv is not None
    assert conv["status"] == "available"
    assert conv["stats_run"]["run_id"] == f"run_md_fb_{reject_status}"
    assert len(seen_imports) == 1
    assert seen_imports[0]["local_path"] == "/mnt/private/bms-readonly/md_fb/analysis/md_analysis_replica_0.timeseries.parquet"
    assert seen_imports[0]["expected_sha256"] == pq_sha
    assert len(seen_runs) == 1
    assert seen_runs[0]["inputs"]["values"] == [p["rmsd_angstrom"] for p in points]
    assert seen_runs[0]["inputs"]["times"] == [p["time_ps"] for p in points]


def test_run_state_occupancy_inline_and_parquet_overflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R2.12/R2.13: descriptive.state_occupancy uses inline <=10k and Parquet >10k with <2KB run JSON."""
    import io
    import pyarrow.parquet as pq

    clear_workspace_cache()
    seen_imports: list[bytes] = []
    seen_runs: list[tuple[dict[str, str], dict[str, Any], int]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-so", "name": "BioModStack analyses"}]})
        if request.method == "POST" and request.url.path == "/api/v1/datasets/import":
            # Extract raw parquet bytes from multipart body
            raw = request.content
            magic = b"PAR1"
            start = raw.find(magic)
            end = raw.rfind(magic)
            assert start != -1 and end > start
            pq_bytes = raw[start : end + 4]
            seen_imports.append(pq_bytes)
            tbl = pq.read_table(io.BytesIO(pq_bytes))
            cols = [
                {"column_id": f"c_{name}", "display_name": name, "source_name": name}
                for name in tbl.column_names
            ]
            return httpx.Response(201, json={"dataset_version_id": f"dsv-so-{len(seen_imports)}", "columns": cols})
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            raw_len = len(request.content)
            body = json.loads(request.content.decode("utf-8"))
            seen_runs.append((dict(request.headers), body, raw_len))
            return httpx.Response(
                200,
                json={
                    "run_id": f"st-so-{len(seen_runs)}",
                    "workspace_id": "ws-so",
                    "tool_id": stc.STATE_OCCUPANCY_TOOL_ID,
                    "tool_version": "1.0.0",
                    "status": "completed",
                    "result": {"returned_count": 10, "method_version": "1.0.0", "groups": []},
                },
            )
        return httpx.Response(404)

    client = StatsToolkitClient(base_url="http://stats-so.test", transport=httpx.MockTransport(handler))

    # 1. Small inline (<= 10,000 rows)
    ref_small, out_small, meta_small = client.run_state_occupancy(
        {
            "sampling_basis": "independent",
            "event_mode": "exclusive",
            "unit_of_independence": "observation",
            "states": ["open", "closed"] * 50,
            "groups": ["WT"] * 50 + ["MUT"] * 50,
            "categories": ["open", "closed"],
        },
        idempotency_key="idem-small-1",
    )
    assert ref_small["run_id"] == "st-so-1"
    assert meta_small["transport"] == "inline"
    assert len(seen_imports) == 0
    assert seen_runs[0][0].get("idempotency-key") == "idem-small-1"
    assert "inputs" in seen_runs[0][1] and "dataset_version_id" not in seen_runs[0][1]

    # 2. Large (> 10,000 rows) -> columnar Parquet import + tiny (<2KB) /api/v1/runs JSON
    n_big = 10_500
    imported_cb: list[dict[str, Any]] = []
    ref_big, out_big, meta_big = client.run_state_occupancy(
        {
            "sampling_basis": "time_series",
            "event_mode": "exclusive",
            "unit_of_independence": "replica",
            "states": ["open" if i % 2 == 0 else "closed" for i in range(n_big)],
            "groups": ["WT" if i < n_big // 2 else "MUT" for i in range(n_big)],
            "replica_ids": [f"rep_{i % 4}" for i in range(n_big)],
            "times": [float(i) for i in range(n_big)],
            "durations": [1.0] * n_big,
            "categories": ["open", "closed"],
            "contrasts": [{"left": "WT", "right": "MUT", "label": "MUT_vs_WT"}],
        },
        dataset_name="bms_state_occ_10500",
        idempotency_key="idem-big-1",
        on_dataset_imported=imported_cb.append,
    )
    assert ref_big["run_id"] == "st-so-2"
    assert meta_big["transport"] == "parquet"
    assert meta_big["dataset_version_id"] == "dsv-so-1"
    assert meta_big["request_bytes"] < 2048
    assert len(seen_imports) == 1
    assert len(imported_cb) == 1 and imported_cb[0]["dataset_version_id"] == "dsv-so-1"
    hdrs_big, body_big, raw_len_big = seen_runs[1]
    assert raw_len_big < 2048
    assert hdrs_big.get("idempotency-key") == "idem-big-1"
    assert body_big["dataset_version_id"] == "dsv-so-1"
    assert set(body_big["variables"].keys()) == {"states", "groups", "replica_ids", "times", "durations"}
    assert body_big["parameters"]["sampling_basis"] == "time_series"
    assert body_big["parameters"]["contrasts"][0]["label"] == "MUT_vs_WT"
    assert "inputs" not in body_big


def test_run_state_occupancy_arrow_table_overlapping_flags_nan_null_and_recovery() -> None:
    """R2.12/R2.13: Arrow NULL vs IEEE NaN, event_indicators, additional_flags, & recover_run/list_runs."""
    import io
    import math
    import pyarrow as pa
    import pyarrow.parquet as pq

    clear_workspace_cache()
    captured_tables: list[pa.Table] = []
    seen_runs: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-ar", "name": "BioModStack analyses"}]})
        if request.method == "POST" and request.url.path == "/api/v1/datasets/import":
            raw = request.content
            start = raw.find(b"PAR1")
            end = raw.rfind(b"PAR1")
            tbl = pq.read_table(io.BytesIO(raw[start : end + 4]))
            captured_tables.append(tbl)
            cols = [
                {"column_id": f"col_{i}", "display_name": name, "source_name": name}
                for i, name in enumerate(tbl.column_names)
            ]
            return httpx.Response(201, json={"dataset_version_id": "dsv-ar-1", "columns": cols})
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            body = json.loads(request.content.decode("utf-8"))
            seen_runs.append(body)
            return httpx.Response(
                200,
                json={
                    "run_id": "st-ar-1",
                    "workspace_id": "ws-ar",
                    "tool_id": stc.STATE_OCCUPANCY_TOOL_ID,
                    "status": "completed",
                    "result": {"returned_count": 4, "method_version": "1.0.0"},
                },
            )
        if request.method == "GET" and request.url.path == "/api/v1/runs/st-ar-1":
            return httpx.Response(
                200,
                json={
                    "run_id": "st-ar-1",
                    "workspace_id": "ws-ar",
                    "tool_id": stc.STATE_OCCUPANCY_TOOL_ID,
                    "tool_version": "1.0.0",
                    "status": "completed",
                    "result": {"returned_count": 4, "method_version": "1.0.0"},
                },
            )
        if request.method == "GET" and request.url.path == "/api/v1/runs":
            return httpx.Response(
                200,
                json={"runs": [{"run_id": "st-ar-1", "tool_id": stc.STATE_OCCUPANCY_TOOL_ID, "status": "completed"}]},
            )
        return httpx.Response(404)

    client = StatsToolkitClient(base_url="http://stats-ar.test", transport=httpx.MockTransport(handler))

    # Direct pyarrow.Table containing event_indicators.*, list<string> additional_flags, and BOTH NULL + IEEE NaN
    table = pa.table(
        {
            "groups": pa.array(["WT", "WT", "MUT", "MUT"], type=pa.string()),
            "weights": pa.array([1.0, None, float("nan"), 2.5], type=pa.float64(), from_pandas=False),
            "additional_flags": pa.array([["qc"], [], None, ["qc", "trim"]], type=pa.list_(pa.string())),
            "event_indicators.alpha": pa.array([1, 0, 1, None], type=pa.int64()),
            "event_indicators.beta": pa.array([0, 1, 1, 0], type=pa.int64()),
        }
    )
    ref, out, meta = client.run_state_occupancy(
        arrow_table=table,
        parameters={
            "sampling_basis": "weighted",
            "event_mode": "overlapping",
            "unit_of_independence": "observation",
            "categories": ["alpha", "beta"],
        },
        idempotency_key="idem-ar-1",
    )
    assert ref["run_id"] == "st-ar-1"
    # IEEE NaN in weights automatically routes via Parquet even though num_rows == 4 <= 10,000!
    assert meta["transport"] == "parquet"
    assert len(captured_tables) == 1
    rt = captured_tables[0]
    w_list = rt["weights"].to_pylist()
    assert w_list[0] == 1.0
    assert w_list[1] is None
    assert isinstance(w_list[2], float) and math.isnan(w_list[2])
    assert w_list[3] == 2.5
    assert pa.types.is_list(rt.schema.field("additional_flags").type)
    col_id_by_name = {name: f"col_{i}" for i, name in enumerate(rt.column_names)}
    assert seen_runs[0]["variables"]["event_indicators"] == [col_id_by_name["alpha"], col_id_by_name["beta"]]

    # Recovery & list_runs helpers
    rec = client.recover_run("st-ar-1")
    assert rec is not None and rec[0]["run_id"] == "st-ar-1" and rec[1]["returned_count"] == 4
    listed = client.list_runs(workspace_id="ws-ar", tool_id=stc.STATE_OCCUPANCY_TOOL_ID)
    assert len(listed) == 1 and listed[0]["run_id"] == "st-ar-1"
