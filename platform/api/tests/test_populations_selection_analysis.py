"""Comprehensive C2.12 / C2.13 / C2.14 / C2.15 tests for conformational_population selection runs.

Covers:
- Registry & semantic normalization / signature invariants (unordered stability, contrast role swap,
  reference/membership/time/method/units/mapping sensitivity).
- Concurrent identical POST /api/analyses/populations coalescing (single AnalysisRun & single Toolkit call).
- Detach without cancellation, acknowledged cancellation, deliberate recompute vs retry,
  and post-Toolkit-commit recovery (including AnalysisWorker._recover_orphaned_runs).
- Cold read of both inline and artifact-backed cases + tagged sentinel proof of zero local stats math.
- Strictly observational ZERO-WRITE GET /api/analyses/{run_id} & /export (exact SQLite write/commit == 0
  and disk writes == 0), per-source staleness, removed original retained snapshot, unknown revision,
  access-revoked/restricted cohort (HTTP 403, zero leak), offline Stats Toolkit degradation,
  and out-of-order completions.
- Lane 2E services.populations lazy delegation contract (CONTRACTS.md section 7).
- Live end-to-end integration against an ephemeral Stats Toolkit ASGI server started from
  2a2-st-scale-ui on scratch tmp_path (AF_UNIX UDS, never touching :18181) exercising BOTH
  small inline (<=10k) and >10k (12,000 rows) Parquet columnar execution + live idempotent recovery
  + offline readback after server shutdown.
"""

from __future__ import annotations

import asyncio
import builtins
from contextlib import contextmanager
from datetime import datetime
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
from types import ModuleType, SimpleNamespace
from typing import Any

from fastapi import FastAPI
import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

API_ROOT = Path(__file__).resolve().parents[1]
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from database import AnalysisRun, Base, Design, Job, get_session
from routers import analyses as analyses_router
from services import analysis_runs, populations_runner, stats_toolkit_client
from services.analysis_registry import (
    CONFORMATIONAL_POPULATION_ANALYSIS,
    get_analysis_definition,
)
from services.analysis_worker import AnalysisWorker
from services.stats_toolkit_client import (
    STATE_OCCUPANCY_TOOL_ID,
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitClient,
    StatsToolkitUnavailableError,
    clear_workspace_cache,
)

_ST_WORKTREE = Path("/home/dalab/.cache/bms-core-20261212/worktrees/2a2-st-scale-ui")
_ST_PYTHON = Path("/home/dalab/.cache/bms-core-20261212/st-venv/bin/python")


# ---------------------------------------------------------------------------
# Instrumentation helpers (exact SQL write/commit & disk write counters)
# ---------------------------------------------------------------------------


class _StrictSQLWriteCounter:
    def __init__(self, engine):
        self.engine = engine.sync_engine
        self.stmts: list[str] = []
        self.inserts = 0
        self.updates = 0
        self.deletes = 0
        self.commits = 0
        self.selects = 0

    @property
    def writes(self) -> int:
        return self.inserts + self.updates + self.deletes

    def _before_exec(self, conn, cursor, statement, parameters, context, executemany):
        s = " ".join(statement.strip().split())
        self.stmts.append(s)
        u = s.upper()
        if u.startswith("INSERT "):
            self.inserts += 1
        elif u.startswith("UPDATE "):
            self.updates += 1
        elif u.startswith("DELETE "):
            self.deletes += 1
        elif u.startswith("SELECT "):
            self.selects += 1

    def _commit(self, conn):
        self.commits += 1

    def __enter__(self):
        event.listen(self.engine, "before_cursor_execute", self._before_exec)
        event.listen(self.engine, "commit", self._commit)
        return self

    def __exit__(self, *exc):
        event.remove(self.engine, "before_cursor_execute", self._before_exec)
        event.remove(self.engine, "commit", self._commit)


class _DiskWriteCounter:
    """Intercepts file-writing operations to prove exact disk_writes == 0 on GET."""

    def __init__(self) -> None:
        self.writes: list[str] = []
        self._orig_open = builtins.open
        self._orig_path_open = Path.open
        self._orig_write_text = Path.write_text
        self._orig_write_bytes = Path.write_bytes
        self._orig_replace = os.replace
        self._orig_mkdir = Path.mkdir

    @property
    def count(self) -> int:
        return len(self.writes)

    def __enter__(self):
        counter = self
        orig_open = self._orig_open
        orig_path_open = self._orig_path_open
        orig_write_text = self._orig_write_text
        orig_write_bytes = self._orig_write_bytes
        orig_replace = self._orig_replace
        orig_mkdir = self._orig_mkdir

        def _is_write_mode(mode: Any) -> bool:
            return isinstance(mode, str) and any(ch in mode for ch in ("w", "a", "x", "+"))

        def tracked_open(file, mode="r", *args, **kwargs):
            if _is_write_mode(mode):
                counter.writes.append(f"open({file!r}, {mode!r})")
            return orig_open(file, mode, *args, **kwargs)

        def tracked_path_open(self_path, mode="r", *args, **kwargs):
            if _is_write_mode(mode):
                counter.writes.append(f"Path.open({self_path!r}, {mode!r})")
            return orig_path_open(self_path, mode, *args, **kwargs)

        def tracked_write_text(self_path, *args, **kwargs):
            counter.writes.append(f"Path.write_text({self_path!r})")
            return orig_write_text(self_path, *args, **kwargs)

        def tracked_write_bytes(self_path, *args, **kwargs):
            counter.writes.append(f"Path.write_bytes({self_path!r})")
            return orig_write_bytes(self_path, *args, **kwargs)

        def tracked_replace(src, dst, *args, **kwargs):
            counter.writes.append(f"os.replace({src!r}, {dst!r})")
            return orig_replace(src, dst, *args, **kwargs)

        def tracked_mkdir(self_path, *args, **kwargs):
            counter.writes.append(f"Path.mkdir({self_path!r})")
            return orig_mkdir(self_path, *args, **kwargs)

        builtins.open = tracked_open
        Path.open = tracked_path_open  # type: ignore[method-assign]
        Path.write_text = tracked_write_text  # type: ignore[method-assign]
        Path.write_bytes = tracked_write_bytes  # type: ignore[method-assign]
        os.replace = tracked_replace
        Path.mkdir = tracked_mkdir  # type: ignore[method-assign]
        return self

    def __exit__(self, *exc):
        builtins.open = self._orig_open
        Path.open = self._orig_path_open  # type: ignore[method-assign]
        Path.write_text = self._orig_write_text  # type: ignore[method-assign]
        Path.write_bytes = self._orig_write_bytes  # type: ignore[method-assign]
        os.replace = self._orig_replace
        Path.mkdir = self._orig_mkdir  # type: ignore[method-assign]


def _build_test_app(session_factory: async_sessionmaker[AsyncSession]) -> FastAPI:
    app = FastAPI()
    app.include_router(analyses_router.router, prefix="/api")

    async def _override_session():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_session
    return app


def _sentinel_toolkit_result(tag: str = "sentinel-v1", frac_wt: float = 0.7777, frac_mut: float = 0.4444) -> dict[str, Any]:
    """Distinct tagged sentinel answer proving BMS never locally recomputes occupancy or CIs."""
    return {
        "sampling_basis": "independent",
        "event_mode": "exclusive",
        "unit_of_independence": "observation",
        "target_state": "open",
        "categories": ["open", "closed"],
        "unknown_labels": ["Unknown"],
        "group_order": ["WT", "MUT"],
        "returned_count": 8,
        "duplicate_observation_count": 0,
        "selected_unique_count": 8,
        "eligible_count": 8,
        "excluded_count": 0,
        "group_count": 2,
        "contrast_count": 1,
        "reconciliation": {
            "returned_count": 8,
            "selected_unique_count": 8,
            "eligible_count": 8,
            "excluded_count": 0,
            "excluded_by_reason": {},
        },
        "groups": [
            {
                "group": "WT",
                "reconciliation": {"eligible_count": 4, "excluded_count": 0, "excluded_by_reason": {}},
                "support": {"independent_unit": "observation", "independent_unit_count": 4},
                "states": [
                    {
                        "state": "open",
                        "positive_count": 3,
                        "negative_count": 1,
                        "eligible_count": 4,
                        "excluded_count": 0,
                        "fraction": frac_wt,
                        "unavailable_reason": None,
                        "interval": {
                            "low": 0.2111,
                            "high": 0.9111,
                            "coverage": 0.95,
                            "alpha": 0.05,
                            "method": "wilson",
                            "independent_unit": "observation",
                            "unit_count": 4,
                        },
                    }
                ],
            },
            {
                "group": "MUT",
                "reconciliation": {"eligible_count": 4, "excluded_count": 0, "excluded_by_reason": {}},
                "support": {"independent_unit": "observation", "independent_unit_count": 4},
                "states": [
                    {
                        "state": "open",
                        "positive_count": 2,
                        "negative_count": 2,
                        "eligible_count": 4,
                        "excluded_count": 0,
                        "fraction": frac_mut,
                        "unavailable_reason": None,
                        "interval": {
                            "low": 0.1222,
                            "high": 0.8222,
                            "coverage": 0.95,
                            "alpha": 0.05,
                            "method": "wilson",
                            "independent_unit": "observation",
                            "unit_count": 4,
                        },
                    }
                ],
            },
        ],
        "contrasts": [
            {
                "label": "MUT_vs_WT",
                "state": "open",
                "left_group": "WT",
                "right_group": "MUT",
                "direction": "right_minus_left",
                "left_fraction": frac_wt,
                "right_fraction": frac_mut,
                "difference": round(frac_mut - frac_wt, 4),
                "unavailable_reason": None,
                "interval": {
                    "low": -0.7111,
                    "high": 0.1222,
                    "coverage": 0.95,
                    "alpha": 0.05,
                    "method": "newcombe_wilson",
                    "independent_unit": "observation",
                    "unit_count": 8,
                },
            }
        ],
        "diagnostics": [],
        "warnings": [f"sentinel_tag={tag}"],
        "method_version": "1.0.0",
    }


@contextmanager
def _ephemeral_stats_toolkit_server(tmp_path: Path):
    """Spawn a live ephemeral Stats Toolkit ASGI server on AF_UNIX UDS using scratch state."""
    assert _ST_WORKTREE.is_dir(), f"Missing Stats Toolkit worktree: {_ST_WORKTREE}"
    assert _ST_PYTHON.is_file(), f"Missing Stats Toolkit venv python: {_ST_PYTHON}"
    uds = tmp_path / "st_ephemeral.sock"
    state_dir = tmp_path / "st_state"
    backup_dir = tmp_path / "st_backups"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(_ST_WORKTREE / "src")
    env["BMS_STATS_STATE_ROOT"] = str(state_dir)
    env["BMS_STATS_BACKUP_ROOT"] = str(backup_dir)
    env["BMS_STATS_SOURCE_REVISION"] = "8b1beb9b2fcb466e234bdfce8174e8c8026ce94d"
    env["BMS_STATS_BUILT_SOURCE_REVISION"] = "8b1beb9b2fcb466e234bdfce8174e8c8026ce94d"
    env["BMS_STATS_IMAGE_DIGEST"] = "sha256:" + ("a" * 64)
    code = (
        "import pathlib, uvicorn\n"
        "from bms_stats_toolkit.app import create_app\n"
        "from bms_stats_toolkit.config import Settings\n"
        f"settings = Settings.from_root(pathlib.Path({str(state_dir)!r}), backup_root=pathlib.Path({str(backup_dir)!r}))\n"
        "app = create_app(settings=settings)\n"
        f"uvicorn.run(app, uds={str(uds)!r}, log_level='error')\n"
    )
    proc = subprocess.Popen(
        [str(_ST_PYTHON), "-c", code],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        transport = httpx.HTTPTransport(uds=str(uds))
        deadline = time.monotonic() + 15.0
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                stderr_out = proc.stderr.read() if proc.stderr else ""
                raise RuntimeError(f"Ephemeral Stats Toolkit exited early: {stderr_out}")
            if uds.exists():
                try:
                    with httpx.Client(transport=transport, timeout=2.0) as probe:
                        resp = probe.get("http://stats-toolkit.local/health/ready")
                        if resp.status_code == 200:
                            ready = True
                            break
                except Exception:
                    pass
            time.sleep(0.1)
        if not ready:
            raise RuntimeError("Ephemeral Stats Toolkit did not become ready within 15s")
        yield uds
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


# ---------------------------------------------------------------------------
# 1. Registry & Semantic Identity Invariants (R2.14 / C2.14)
# ---------------------------------------------------------------------------


def test_c214_registry_and_semantic_signature_invariants() -> None:
    defn = get_analysis_definition(CONFORMATIONAL_POPULATION_ANALYSIS)
    assert defn is not None
    assert defn.subject_kind == "selection"
    assert defn.toolkit_backed is True
    assert defn.persists_result_json is True

    base_payload = {
        "sources": [
            {"source_kind": "job", "job_id": "job-wt", "group": "WT", "role": "baseline"},
            {"source_kind": "job", "job_id": "job-mut", "group": "MUT", "role": "variant"},
        ],
        "selection": {
            "design_ids": ["d2", "d1"],
            "time_scope": {"start": 10.0, "end": 100.0, "unit": "ns"},
        },
        "measure": {"kind": "distance", "reference_ref": "ref-apo", "units": "angstrom", "mapping": {"A:10": "A:10"}},
        "definition": {
            "event_mode": "exclusive",
            "categories": ["open", "closed"],
            "unknown_labels": ["NA", "Unknown"],
            "target_state": "open",
        },
        "estimate": {"basis": "independent", "unit_of_independence": "observation"},
        "contrasts": [
            {"left": "WT", "right": "MUT", "label": "MUT_minus_WT"},
            {"left": "WT", "right": "CTRL", "label": "CTRL_minus_WT"},
        ],
        "interval": {"method": "wilson", "coverage": 0.95, "seed": 7},
    }
    reordered_payload = {
        **base_payload,
        "sources": list(reversed(base_payload["sources"])),
        "selection": {
            "design_ids": ["d1", "d2", "d1"],
            "time_scope": {"unit": "ns", "end": 100.0, "start": 10.0},
        },
        "definition": {
            **base_payload["definition"],
            "unknown_labels": ["Unknown", "NA"],
        },
        "estimate": {"sampling_basis": "independent", "unit_of_independence": "observation"},
        "contrasts": list(reversed(base_payload["contrasts"])),
        "interval": {"interval_method": "wilson", "alpha": 0.05, "seed": 7},
        "options": {"force_parquet": True, "inline_row_cap": 50},
        "force_refresh": True,
    }

    norm_a = populations_runner.normalize_conformational_population_params(base_payload)
    norm_b = populations_runner.normalize_conformational_population_params(reordered_payload)
    assert norm_a == norm_b
    sig_a = populations_runner.derive_population_selection_signature(norm_a)
    sig_b = populations_runner.derive_population_selection_signature(norm_b)
    assert sig_a == sig_b

    # Swapping contrast left/right roles MUST change identity!
    swapped = {
        **base_payload,
        "contrasts": [
            {"left": "MUT", "right": "WT", "label": "MUT_minus_WT"},
            {"left": "WT", "right": "CTRL", "label": "CTRL_minus_WT"},
        ],
    }
    assert populations_runner.derive_population_selection_signature(
        populations_runner.normalize_conformational_population_params(swapped)
    ) != sig_a

    # Changing reference, membership, time, method, units, or mapping MUST change identity!
    mutations = [
        {**base_payload, "measure": {**base_payload["measure"], "reference_ref": "ref-holo"}},
        {**base_payload, "measure": {**base_payload["measure"], "units": "nm"}},
        {**base_payload, "measure": {**base_payload["measure"], "mapping": {"A:10": "A:11"}}},
        {**base_payload, "selection": {**base_payload["selection"], "design_ids": ["d1", "d2", "d3"]}},
        {**base_payload, "selection": {**base_payload["selection"], "time_scope": {"start": 20.0, "end": 100.0, "unit": "ns"}}},
        {**base_payload, "interval": {"method": "block_bootstrap", "coverage": 0.95, "seed": 7}},
        {**base_payload, "interval": {"method": "wilson", "coverage": 0.90, "seed": 7}},
    ]
    for mutated in mutations:
        mut_sig = populations_runner.derive_population_selection_signature(
            populations_runner.normalize_conformational_population_params(mutated)
        )
        assert mut_sig != sig_a

    # Reordering unordered direct observations leaves identity stable; changing values does not.
    obs_a = {
        "observations": {
            "states": ["open", "closed", "open", "closed"],
            "groups": ["WT", "WT", "MUT", "MUT"],
            "observation_ids": ["o1", "o2", "o3", "o4"],
        },
        "estimate": {"sampling_basis": "independent", "unit_of_independence": "observation"},
    }
    obs_reordered = {
        "observations": {
            "states": ["closed", "open", "closed", "open"],
            "groups": ["MUT", "MUT", "WT", "WT"],
            "observation_ids": ["o4", "o3", "o2", "o1"],
        },
        "estimate": {"sampling_basis": "independent", "unit_of_independence": "observation"},
    }
    assert populations_runner.derive_population_selection_signature(
        populations_runner.normalize_conformational_population_params(obs_a)
    ) == populations_runner.derive_population_selection_signature(
        populations_runner.normalize_conformational_population_params(obs_reordered)
    )


# ---------------------------------------------------------------------------
# 2. Concurrent Identical Submit Coalescing (C2.14)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c214_concurrent_identical_submits_coalesce_to_single_run_and_toolkit_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    db_path = tmp_path / "coalesce.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    toolkit_post_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal toolkit_post_count
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-coal", "name": "BioModStack analyses"}]})
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            toolkit_post_count += 1
            time.sleep(0.15)
            return httpx.Response(
                200,
                json={
                    "run_id": f"st-coal-{toolkit_post_count}",
                    "workspace_id": "ws-coal",
                    "tool_id": STATE_OCCUPANCY_TOOL_ID,
                    "status": "completed",
                    "result": _sentinel_toolkit_result("coalesce"),
                },
            )
        return httpx.Response(404)

    monkeypatch.setattr(
        stats_toolkit_client,
        "get_stats_toolkit_client",
        lambda **_: StatsToolkitClient(base_url="http://stats-coal.test", transport=httpx.MockTransport(handler)),
    )

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        app = _build_test_app(session_factory)
        payload = {
            "observations": {
                "states": ["open", "open", "closed", "open", "open", "closed", "closed", "open"],
                "groups": ["WT", "WT", "WT", "WT", "MUT", "MUT", "MUT", "MUT"],
                "observation_ids": [f"o{i}" for i in range(8)],
            },
            "definition": {"categories": ["open", "closed"], "target_state": "open"},
            "estimate": {"sampling_basis": "independent", "unit_of_independence": "observation"},
            "contrasts": [{"left": "WT", "right": "MUT", "label": "MUT_vs_WT"}],
        }
        # Include reordered observation rows in two of the 5 concurrent submits.
        reordered_payload = {
            **payload,
            "observations": {
                "states": list(reversed(payload["observations"]["states"])),
                "groups": list(reversed(payload["observations"]["groups"])),
                "observation_ids": list(reversed(payload["observations"]["observation_ids"])),
            },
        }

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bms.test") as client:
            responses = await asyncio.gather(
                client.post("/api/analyses/populations", json=payload),
                client.post("/api/analyses/populations", json=payload),
                client.post("/api/analyses/populations", json=reordered_payload),
                client.post("/api/analyses/populations", json=payload),
                client.post("/api/analyses/populations", json=reordered_payload),
            )

        for resp in responses:
            assert resp.status_code == 200, resp.text
        bodies = [r.json() for r in responses]
        run_ids = {b["run_id"] for b in bodies}
        assert len(run_ids) == 1
        assert all(b["status"] == "completed" for b in bodies)
        assert all(b["stats_run"]["run_id"] == "st-coal-1" for b in bodies)
        assert toolkit_post_count == 1

        async with session_factory() as check_session:
            rows = (await check_session.execute(select(AnalysisRun))).scalars().all()
            assert len(rows) == 1
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 3. Detach Without Cancellation, Acknowledged Cancellation, Deliberate Recompute, Recovery (C2.14)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c214_detach_without_cancel_and_acknowledged_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    db_path = tmp_path / "cancel_detach.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-cd", "name": "BioModStack analyses"}]})
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            calls += 1
            time.sleep(0.2)
            return httpx.Response(
                200,
                json={
                    "run_id": f"st-cd-{calls}",
                    "workspace_id": "ws-cd",
                    "tool_id": STATE_OCCUPANCY_TOOL_ID,
                    "status": "completed",
                    "result": _sentinel_toolkit_result(f"cd-{calls}"),
                },
            )
        return httpx.Response(404)

    monkeypatch.setattr(
        stats_toolkit_client,
        "get_stats_toolkit_client",
        lambda **_: StatsToolkitClient(base_url="http://stats-cd.test", transport=httpx.MockTransport(handler)),
    )

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        payload = {
            "observations": {
                "states": ["open", "closed", "open", "closed"],
                "groups": ["WT", "WT", "MUT", "MUT"],
            },
            "estimate": {"sampling_basis": "independent", "unit_of_independence": "observation"},
        }

        # 1. Detach without cancellation: cancel caller coroutine while Toolkit runs; run still completes.
        async def _caller_that_detaches():
            async with session_factory() as s:
                return await populations_runner.submit_population_analysis(s, payload)

        caller_task = asyncio.create_task(_caller_that_detaches())
        await asyncio.sleep(0.05)
        caller_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller_task

        # Wait for detached execution to complete durably.
        for _ in range(40):
            await asyncio.sleep(0.05)
            async with session_factory() as s:
                rows = (await s.execute(select(AnalysisRun))).scalars().all()
                if rows and rows[0].status == "completed":
                    break
        async with session_factory() as s:
            rows = (await s.execute(select(AnalysisRun))).scalars().all()
            assert len(rows) == 1
            assert rows[0].status == "completed"
            completed_run_id = rows[0].id

        # 2. Acknowledged cancellation on queued async run + refusal on terminal completed run.
        app = _build_test_app(session_factory)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bms.test") as client:
            # Cancelling already-completed run returns 409.
            term_cancel = await client.post(f"/api/analyses/{completed_run_id}/cancel")
            assert term_cancel.status_code == 409

            # Queue a new async run with different payload, then acknowledge cancellation.
            queued_payload = {
                "observations": {
                    "states": ["open", "open", "closed", "closed"],
                    "groups": ["A", "A", "B", "B"],
                },
                "estimate": {"sampling_basis": "independent", "unit_of_independence": "observation"},
                "options": {"execute_mode": "async"},
            }
            q_resp = await client.post("/api/analyses/populations", json=queued_payload)
            assert q_resp.status_code == 200
            q_body = q_resp.json()
            assert q_body["status"] == "queued"
            q_run_id = q_body["run_id"]

            c_resp = await client.post(f"/api/analyses/{q_run_id}/cancel")
            assert c_resp.status_code == 200
            assert c_resp.json()["status"] == "cancelled"

            # Late execution attempt on cancelled run MUST NOT overwrite cancelled status.
            from services.analysis_subprocess import execute_analysis_run_in_session

            async with session_factory() as late_s:
                await execute_analysis_run_in_session(late_s, q_run_id)
            after_late = await client.get(f"/api/analyses/{q_run_id}")
            assert after_late.status_code == 200
            assert after_late.json()["status"] == "cancelled"

            # Resubmitting after cancellation creates a new attempt superseding the cancelled run.
            replay_resp = await client.post("/api/analyses/populations", json={**queued_payload, "options": {"execute_mode": "sync"}})
            assert replay_resp.status_code == 200
            replay_body = replay_resp.json()
            assert replay_body["run_id"] != q_run_id
            assert replay_body["supersedes_run_id"] == q_run_id
            assert replay_body["status"] == "completed"

            # Deliberate recompute (force_refresh=True) creates a distinct new Toolkit execution.
            calls_before_force = calls
            force_resp = await client.post(
                "/api/analyses/populations",
                json={**queued_payload, "options": {"execute_mode": "sync"}, "force_refresh": True},
            )
            assert force_resp.status_code == 200
            force_body = force_resp.json()
            assert force_body["run_id"] != replay_body["run_id"]
            assert force_body["supersedes_run_id"] == replay_body["run_id"]
            assert force_body["cache_hit"] is False
            assert calls == calls_before_force + 1
            # Prior completed run remains independently readable.
            prior_get = await client.get(f"/api/analyses/{replay_body['run_id']}")
            assert prior_get.status_code == 200
            assert prior_get.json()["stats_run"]["run_id"] == replay_body["stats_run"]["run_id"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_c214_post_toolkit_commit_recovery_on_worker_restart_and_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Demonstrate restart after remote completion without re-running Toolkit (C2.14)."""
    clear_workspace_cache()
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    db_path = tmp_path / "recovery.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    post_runs_calls = 0
    get_runs_calls = 0
    import_calls = 0
    committed_runs: dict[str, dict[str, Any]] = {
        "st-committed-999": {
            "run_id": "st-committed-999",
            "workspace_id": "ws-rec",
            "tool_id": STATE_OCCUPANCY_TOOL_ID,
            "tool_version": "1.0.0",
            "status": "completed",
            "result": _sentinel_toolkit_result("recovered-999", frac_wt=0.625, frac_mut=0.375),
        }
    }
    idem_store: dict[str, dict[str, Any]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_runs_calls, get_runs_calls, import_calls
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-rec", "name": "BioModStack analyses"}]})
        if request.method == "POST" and request.url.path == "/api/v1/datasets/import":
            import_calls += 1
            return httpx.Response(
                201,
                json={
                    "dataset_version_id": f"dsv-rec-{import_calls}",
                    "columns": [
                        {"column_id": "c_states", "display_name": "states", "source_name": "states"},
                        {"column_id": "c_groups", "display_name": "groups", "source_name": "groups"},
                    ],
                },
            )
        if request.method == "GET" and request.url.path.startswith("/api/v1/runs/"):
            get_runs_calls += 1
            rid = request.url.path.rsplit("/", 1)[-1]
            if rid in committed_runs:
                return httpx.Response(200, json=committed_runs[rid])
            return httpx.Response(404)
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            idem = request.headers.get("idempotency-key") or ""
            if idem and idem in idem_store:
                # Idempotent replay on Stats Toolkit: returns already-committed run without incrementing execution!
                return httpx.Response(200, json=idem_store[idem])
            post_runs_calls += 1
            env = {
                "run_id": f"st-idem-{post_runs_calls}",
                "workspace_id": "ws-rec",
                "tool_id": STATE_OCCUPANCY_TOOL_ID,
                "status": "completed",
                "result": _sentinel_toolkit_result("replayed-parquet", frac_wt=0.8125, frac_mut=0.1875),
            }
            if idem:
                idem_store[idem] = env
            committed_runs[env["run_id"]] = env
            return httpx.Response(200, json=env)
        return httpx.Response(404)

    monkeypatch.setattr(
        stats_toolkit_client,
        "get_stats_toolkit_client",
        lambda **_: StatsToolkitClient(base_url="http://stats-rec.test", transport=httpx.MockTransport(handler)),
    )

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        # Scenario A: BMS process crashed AFTER Toolkit returned st-committed-999 & toolkit_receipt.json
        # was written, BEFORE AnalysisRun was marked completed in SQLite -> AnalysisWorker restarts!
        payload_a = {
            "observations": {"states": ["open", "closed"], "groups": ["WT", "MUT"]},
            "estimate": {"sampling_basis": "independent", "unit_of_independence": "observation"},
            "options": {"execute_mode": "async"},
        }
        async with session_factory() as s:
            run_a, _ = await populations_runner.submit_population_analysis(s, payload_a)
            run_a.status = "running"
            run_a.started_at = datetime.utcnow()
            await s.commit()
            art_dir = populations_runner._artifact_dir_for_manifest(run_a.artifact_manifest)
            assert art_dir is not None
            populations_runner._atomic_write_json(
                art_dir / populations_runner.TOOLKIT_RECEIPT_FILENAME,
                {
                    "bms_run_id": run_a.id,
                    "selection_signature": run_a.subject_id,
                    "idempotency_key": f"bms:pop:{run_a.id}",
                    "stats_run": {
                        "run_id": "st-committed-999",
                        "workspace_id": "ws-rec",
                        "tool_id": STATE_OCCUPANCY_TOOL_ID,
                        "tool_version": "1.0.0",
                        "method_version": "1.0.0",
                    },
                    "projection_meta": {
                        "row_count": 8,
                        "source_fingerprints": [],
                        "mapping_diagnostics": {"adapter": "direct_observations"},
                    },
                },
            )

        worker = AnalysisWorker(session_factory)
        await worker._recover_orphaned_runs()

        assert post_runs_calls == 0
        assert get_runs_calls == 1
        async with session_factory() as s:
            recovered = await analysis_runs.get_analysis_run_by_id(s, run_a.id)
            assert recovered is not None
            assert recovered.status == "completed"
            assert recovered.summary_json["stats_run"]["run_id"] == "st-committed-999"
            assert recovered.summary_json["recovered_after_restart"] is True
            loaded = analysis_runs.load_analysis_result(recovered)
            assert loaded["groups"][0]["states"][0]["fraction"] == pytest.approx(0.625)

        # Scenario B: Parquet dataset imported + Toolkit committed under idempotency_key,
        # BMS failed before recording stats_run.run_id -> non-force retry replays WITHOUT re-uploading!
        payload_b = {
            "observations": {"states": ["open", "open", "closed", "closed"], "groups": ["WT", "WT", "MUT", "MUT"]},
            "estimate": {"sampling_basis": "independent", "unit_of_independence": "observation"},
            "options": {"execute_mode": "async"},
        }
        async with session_factory() as s:
            run_b1, _ = await populations_runner.submit_population_analysis(s, payload_b)
            # Simulate Toolkit already having committed this idempotency key on dsv-pre-1.
            idem_key_b = f"bms:pop:{run_b1.id}"
            idem_store[idem_key_b] = {
                "run_id": "st-precommitted-parquet",
                "workspace_id": "ws-rec",
                "tool_id": STATE_OCCUPANCY_TOOL_ID,
                "status": "completed",
                "result": _sentinel_toolkit_result("precommitted-pq", frac_wt=0.8125, frac_mut=0.1875),
            }
            art_dir_b = populations_runner._artifact_dir_for_manifest(run_b1.artifact_manifest)
            assert art_dir_b is not None
            populations_runner._atomic_write_json(
                art_dir_b / populations_runner.TOOLKIT_RECEIPT_FILENAME,
                {
                    "bms_run_id": run_b1.id,
                    "selection_signature": run_b1.subject_id,
                    "idempotency_key": idem_key_b,
                    "dataset_version_id": "dsv-pre-1",
                    "variables": {"states": ["c_states"], "groups": ["c_groups"]},
                    "projection_meta": {"row_count": 4, "source_fingerprints": []},
                },
            )
            run_b1.status = "failed"
            run_b1.error_message = "simulated crash before commit"
            await s.commit()

        # Retry with force_refresh=False: creates superseding run that replays prior receipt (0 new imports, 0 new executions!)
        async with session_factory() as s:
            run_b2, _ = await populations_runner.submit_population_analysis(
                s, {**payload_b, "options": {"execute_mode": "sync"}}
            )
            assert run_b2.id != run_b1.id
            assert run_b2.supersedes_run_id == run_b1.id
            assert run_b2.status == "completed"
            assert run_b2.summary_json["stats_run"]["run_id"] == "st-precommitted-parquet"
        assert import_calls == 0
        assert post_runs_calls == 0
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 4. C2.14 Cold Read (Inline & Artifact-Backed) + C2.15 Zero-Write Observational GET
#    (Staleness, Removed Original, Unknown Revision, Access Loss, Offline Toolkit, Out-of-Order)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c214_c215_zero_write_get_staleness_removed_unknown_access_offline_and_cold_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    db_path = tmp_path / "observational.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    toolkit_calls = 0
    toolkit_online = True

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal toolkit_calls
        if not toolkit_online:
            raise httpx.ConnectError("Stats Toolkit offline", request=request)
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-obs", "name": "BioModStack analyses"}]})
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            toolkit_calls += 1
            return httpx.Response(
                200,
                json={
                    "run_id": f"st-obs-{toolkit_calls}",
                    "workspace_id": "ws-obs",
                    "tool_id": STATE_OCCUPANCY_TOOL_ID,
                    "status": "completed",
                    "result": _sentinel_toolkit_result(f"obs-{toolkit_calls}", frac_wt=0.7777, frac_mut=0.2222),
                },
            )
        return httpx.Response(404)

    monkeypatch.setattr(
        stats_toolkit_client,
        "get_stats_toolkit_client",
        lambda **_: StatsToolkitClient(base_url="http://stats-obs.test", transport=httpx.MockTransport(handler)),
    )

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        # Seed two BMS Jobs + Designs (one unrestricted, one restricted to alice).
        async with session_factory() as s:
            s.add_all(
                [
                    Job(
                        id="job-wt",
                        name="WT cohort",
                        model_id="boltz2",
                        mode="complex",
                        status="completed",
                        params={},
                        provenance={"revision": "rev-1"},
                    ),
                    Job(
                        id="job-mut",
                        name="MUT cohort",
                        model_id="boltz2",
                        mode="complex",
                        status="completed",
                        params={},
                        provenance={
                            "revision": "rev-1",
                            "visibility": "restricted",
                            "access_control": {"allowed_principals": ["alice"]},
                        },
                    ),
                    Design(id="d-wt-1", job_id="job-wt", name="wt1", pdb_path="designs/wt1.pdb", plddt_overall=91.0),
                    Design(id="d-wt-2", job_id="job-wt", name="wt2", pdb_path="designs/wt2.pdb", plddt_overall=72.0),
                    Design(id="d-mut-1", job_id="job-mut", name="mut1", pdb_path="designs/mut1.pdb", plddt_overall=88.0),
                    Design(id="d-mut-2", job_id="job-mut", name="mut2", pdb_path="designs/mut2.pdb", plddt_overall=65.0),
                ]
            )
            await s.commit()

        app = _build_test_app(session_factory)
        req_payload = {
            "sources": [
                {"source_kind": "job", "job_id": "job-wt", "group": "WT"},
                {"source_kind": "job", "job_id": "job-mut", "group": "MUT"},
            ],
            "definition": {
                "observable": "plddt_overall",
                "event_mode": "exclusive",
                "categories": ["open", "closed"],
                "state_rules": [
                    {"label": "open", "min": 80.0},
                    {"label": "closed", "max": 80.0, "inclusive_max": False},
                ],
                "target_state": "open",
            },
            "estimate": {"sampling_basis": "independent", "unit_of_independence": "observation"},
            "contrasts": [{"left": "WT", "right": "MUT", "label": "MUT_vs_WT"}],
        }

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bms.test") as client:
            # Unauthorized user cannot create a population run on restricted cohort (HTTP 403, 0 rows created).
            unauth_post = await client.post("/api/analyses/populations", json=req_payload, headers={"X-BMS-Principal": "bob"})
            assert unauth_post.status_code == 403
            assert "0.7777" not in unauth_post.text
            assert toolkit_calls == 0

            # Authorized user (alice) creates inline run AND artifact-backed run (via force_artifact_backed).
            r_inline = await client.post("/api/analyses/populations", json=req_payload, headers={"X-BMS-Principal": "alice"})
            assert r_inline.status_code == 200, r_inline.text
            inline_id = r_inline.json()["run_id"]
            assert r_inline.json()["result"]["groups"][0]["states"][0]["fraction"] == pytest.approx(0.7777)
            assert r_inline.json()["summary"]["summary"]["storage_mode"] == "inline"
            assert toolkit_calls == 1

            r_art = await client.post(
                "/api/analyses/populations",
                json={**req_payload, "force_refresh": True, "options": {"force_artifact_backed": True}},
                headers={"X-BMS-Principal": "alice"},
            )
            assert r_art.status_code == 200, r_art.text
            art_id = r_art.json()["run_id"]
            assert r_art.json()["summary"]["summary"]["storage_mode"] == "artifact"
            assert toolkit_calls == 2

            # Verify artifact-backed row actually has result_inline_json == None in SQLite!
            async with session_factory() as s:
                art_row = await analysis_runs.get_analysis_run_by_id(s, art_id)
                assert art_row is not None and art_row.result_inline_json is None
                inline_row = await analysis_runs.get_analysis_run_by_id(s, inline_id)
                assert inline_row is not None and inline_row.result_inline_json is not None

            # C2.15 STRICT ZERO-WRITE CHECK on repeated GET & export (both inline and artifact-backed)!
            wal_path = Path(str(db_path) + "-wal")
            wal_before = wal_path.stat().st_size if wal_path.exists() else 0
            with _StrictSQLWriteCounter(engine) as sql_cnt, _DiskWriteCounter() as disk_cnt:
                for target_id in (inline_id, art_id, inline_id, art_id):
                    g = await client.get(f"/api/analyses/{target_id}", headers={"X-BMS-Principal": "alice"})
                    assert g.status_code == 200
                    gb = g.json()
                    assert gb["stale"] is False
                    assert gb["result"]["groups"][0]["states"][0]["fraction"] == pytest.approx(0.7777)
                    assert gb["summary"]["source_freshness"]["stale"] is False
                    # Artifacts must not expose raw absolute filesystem paths.
                    for art_val in (gb["artifacts"] or {}).values():
                        assert not Path(str(art_val)).is_absolute()
                exp_json = await client.get(f"/api/analyses/{art_id}/export?format=json", headers={"X-BMS-Principal": "alice"})
                assert exp_json.status_code == 200
                exp_csv = await client.get(f"/api/analyses/{art_id}/export?format=csv", headers={"X-BMS-Principal": "alice"})
                assert exp_csv.status_code == 200
                assert "0.7777" in exp_csv.text
            wal_after = wal_path.stat().st_size if wal_path.exists() else 0
            assert sql_cnt.writes == 0, sql_cnt.stmts
            assert sql_cnt.commits == 0, sql_cnt.stmts
            assert disk_cnt.count == 0, disk_cnt.writes
            assert wal_after == wal_before
            assert toolkit_calls == 2

            # PER-SOURCE STALENESS: add a Design to job-wt; job-mut stays current, prior result preserved!
            async with session_factory() as s:
                s.add(Design(id="d-wt-3", job_id="job-wt", name="wt3", pdb_path="designs/wt3.pdb", plddt_overall=95.0))
                await s.commit()

            with _StrictSQLWriteCounter(engine) as sql_stale, _DiskWriteCounter() as disk_stale:
                g_stale = await client.get(f"/api/analyses/{inline_id}", headers={"X-BMS-Principal": "alice"})
            assert g_stale.status_code == 200
            sb = g_stale.json()
            assert sb["stale"] is True
            by_src = {x["source_id"]: x for x in sb["summary"]["source_freshness"]["sources"]}
            assert by_src["job-wt"]["state"] == "stale"
            assert by_src["job-wt"]["stale"] is True
            assert by_src["job-mut"]["state"] == "current"
            assert by_src["job-mut"]["stale"] is False
            assert sb["result"]["groups"][0]["states"][0]["fraction"] == pytest.approx(0.7777)
            assert sql_stale.writes == 0 and sql_stale.commits == 0 and disk_stale.count == 0

            # ACCESS LOSS: revoke alice's access on job-mut -> HTTP 403, ZERO leaked aggregates/artifacts, ZERO writes!
            async with session_factory() as s:
                j_mut = await s.get(Job, "job-mut")
                assert j_mut is not None
                j_mut.provenance = {"revision": "rev-1", "visibility": "restricted", "access_control": {"allowed_principals": []}}
                await s.commit()

            with _StrictSQLWriteCounter(engine) as sql_deny, _DiskWriteCounter() as disk_deny:
                g_deny = await client.get(f"/api/analyses/{inline_id}", headers={"X-BMS-Principal": "alice"})
                e_deny = await client.get(f"/api/analyses/{inline_id}/export?format=csv", headers={"X-BMS-Principal": "alice"})
            assert g_deny.status_code == 403
            assert e_deny.status_code == 403
            for forbidden_text in ("0.7777", "0.2222", "st-obs-", "result.json", "summary.json"):
                assert forbidden_text not in g_deny.text
                assert forbidden_text not in e_deny.text
            assert sql_deny.writes == 0 and sql_deny.commits == 0 and disk_deny.count == 0

            # Restore alice access on job-mut, then REMOVE original job-wt -> retained snapshot stays readable!
            async with session_factory() as s:
                j_mut = await s.get(Job, "job-mut")
                assert j_mut is not None
                j_mut.provenance = {"revision": "rev-1", "visibility": "restricted", "access_control": {"allowed_principals": ["alice"]}}
                j_wt = await s.get(Job, "job-wt")
                assert j_wt is not None
                await s.delete(j_wt)
                await s.commit()

            # Also take Stats Toolkit COMPLETELY OFFLINE!
            toolkit_online = False
            with _StrictSQLWriteCounter(engine) as sql_rem, _DiskWriteCounter() as disk_rem:
                g_rem = await client.get(f"/api/analyses/{art_id}", headers={"X-BMS-Principal": "alice"})
                e_rem = await client.get(f"/api/analyses/{art_id}/export?format=csv", headers={"X-BMS-Principal": "alice"})
            assert g_rem.status_code == 200
            assert e_rem.status_code == 200
            rb = g_rem.json()
            assert rb["status"] == "completed"
            assert rb["result"]["groups"][0]["states"][0]["fraction"] == pytest.approx(0.7777)
            by_src_rem = {x["source_id"]: x for x in rb["summary"]["source_freshness"]["sources"]}
            assert by_src_rem["job-wt"]["state"] == "removed_retained"
            assert by_src_rem["job-wt"]["removed"] is True
            assert by_src_rem["job-mut"]["state"] == "current"
            assert sql_rem.writes == 0 and sql_rem.commits == 0 and disk_rem.count == 0

            # UNKNOWN REVISION source state is distinct from stale and removed_retained.
            toolkit_online = True
            ext_payload = {
                "sources": [{"source_kind": "external", "source_id": "ext-cohort-1", "group": "WT"}],
                "observations": {"states": ["open", "closed"], "groups": ["WT", "WT"]},
                "estimate": {"sampling_basis": "independent", "unit_of_independence": "observation"},
            }
            r_ext = await client.post("/api/analyses/populations", json=ext_payload)
            assert r_ext.status_code == 200
            ext_id = r_ext.json()["run_id"]
            g_ext = await client.get(f"/api/analyses/{ext_id}")
            assert g_ext.status_code == 200
            ext_src = g_ext.json()["summary"]["source_freshness"]["sources"][0]
            assert ext_src["state"] == "unknown_revision"
            assert ext_src["unknown_revision"] is True
            assert ext_src["stale"] is False
            assert ext_src["removed"] is False

            # OFFLINE TOOLKIT DEGRADATION when local result.json & inline are absent (only summary + stats_run).
            toolkit_online = False
            async with session_factory() as s:
                ext_row = await analysis_runs.get_analysis_run_by_id(s, ext_id)
                assert ext_row is not None
                ext_row.result_inline_json = None
                res_path = analysis_runs._resolve_artifact_path(ext_row, "result_json")
                if res_path and res_path.exists():
                    res_path.unlink()
                await s.commit()
            with _StrictSQLWriteCounter(engine) as sql_off, _DiskWriteCounter() as disk_off:
                g_off = await client.get(f"/api/analyses/{ext_id}")
            assert g_off.status_code == 200
            ob = g_off.json()
            assert ob["reason"] == STATS_TOOLKIT_UNAVAILABLE_REASON
            assert ob["result"] is None
            assert ob["summary"]["toolkit_status"] == "offline"
            assert ob["summary"]["summary"]["row_count"] == 8  # Saved summary stays readable!
            assert sql_off.writes == 0 and sql_off.commits == 0 and disk_off.count == 0

        # COLD READ on a brand-new SQLAlchemy engine (both inline and artifact-backed, Toolkit offline!).
        await engine.dispose()
        cold_engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
        cold_sf = async_sessionmaker(cold_engine, expire_on_commit=False)
        try:
            cold_app = _build_test_app(cold_sf)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cold_app), base_url="http://bms.test") as cold_client:
                with _StrictSQLWriteCounter(cold_engine) as cold_sql, _DiskWriteCounter() as cold_disk:
                    c_in = await cold_client.get(f"/api/analyses/{inline_id}", headers={"X-BMS-Principal": "alice"})
                    c_ar = await cold_client.get(f"/api/analyses/{art_id}", headers={"X-BMS-Principal": "alice"})
                assert c_in.status_code == 200 and c_ar.status_code == 200
                assert c_in.json()["result"]["groups"][0]["states"][0]["fraction"] == pytest.approx(0.7777)
                assert c_ar.json()["result"]["groups"][0]["states"][0]["fraction"] == pytest.approx(0.7777)
                assert cold_sql.writes == 0 and cold_sql.commits == 0 and cold_disk.count == 0
        finally:
            await cold_engine.dispose()
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 5. Lane 2E services.populations Lazy Delegation Contract (CONTRACTS.md Section 7)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lane2e_lazy_delegation_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_workspace_cache()
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    db_path = tmp_path / "lane2e.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    delegated_calls = {"validate": 0, "project": 0, "fingerprints": 0}
    fp_revision = "2e-rev-1"

    fake_2e = ModuleType("services.populations")

    def _validate(defn: dict[str, Any]) -> dict[str, Any]:
        delegated_calls["validate"] += 1
        return {"event_mode": "exclusive", "categories": ["open", "closed"], **defn}

    async def _fingerprints(db, *, sources, current_user=None):
        del db, current_user
        delegated_calls["fingerprints"] += 1
        return [
            {
                "source_kind": s.get("source_kind", "job"),
                "source_id": s.get("source_id"),
                "fingerprint": f"fp-{fp_revision}",
                "revision": fp_revision,
                "row_count": 4,
                "status": "available",
                "accessible": True,
            }
            for s in sources
        ]

    async def _project(db, *, sources, definition, current_user=None):
        del db, definition, current_user
        delegated_calls["project"] += 1
        return populations_runner.StandalonePopulationProjection(
            row_count=4,
            columns={
                "states": ["open", "open", "closed", "closed"],
                "groups": ["WT", "WT", "MUT", "MUT"],
            },
            sampling_basis="independent",
            event_mode="exclusive",
            unit_of_independence="observation",
            categories=["open", "closed"],
            source_fingerprints=[
                {
                    "source_kind": s.get("source_kind", "job"),
                    "source_id": s.get("source_id"),
                    "fingerprint": f"fp-{fp_revision}",
                    "revision": fp_revision,
                    "row_count": 4,
                    "status": "available",
                    "accessible": True,
                }
                for s in sources
            ],
            mapping_diagnostics={"adapter": "lane_2e_stub"},
            definition_digest="2e-digest",
        )

    fake_2e.POPULATION_PROJECTION_SCHEMA = "bms.population_projection.v1"  # type: ignore[attr-defined]
    fake_2e.validate_population_definition = _validate  # type: ignore[attr-defined]
    fake_2e.compute_source_fingerprints = _fingerprints  # type: ignore[attr-defined]
    fake_2e.project_population_observations = _project  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "services.populations", fake_2e)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-2e", "name": "BioModStack analyses"}]})
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            return httpx.Response(
                200,
                json={
                    "run_id": "st-2e-1",
                    "workspace_id": "ws-2e",
                    "tool_id": STATE_OCCUPANCY_TOOL_ID,
                    "status": "completed",
                    "result": _sentinel_toolkit_result("lane2e"),
                },
            )
        return httpx.Response(404)

    monkeypatch.setattr(
        stats_toolkit_client,
        "get_stats_toolkit_client",
        lambda **_: StatsToolkitClient(base_url="http://stats-2e.test", transport=httpx.MockTransport(handler)),
    )

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        app = _build_test_app(session_factory)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bms.test") as client:
            resp = await client.post(
                "/api/analyses/populations",
                json={
                    "sources": [{"source_kind": "md", "source_id": "md-job-1", "group": "WT"}],
                    "definition": {"observable": "rmsd"},
                    "estimate": {"sampling_basis": "independent", "unit_of_independence": "observation"},
                },
            )
            assert resp.status_code == 200, resp.text
            rid = resp.json()["run_id"]
            assert resp.json()["result"]["mapping_diagnostics"]["adapter"] == "lane_2e_stub"
            assert delegated_calls["validate"] >= 1
            assert delegated_calls["project"] == 1
            assert delegated_calls["fingerprints"] >= 1

            # Bump 2E revision -> GET marks stale via 2E compute_source_fingerprints!
            fp_revision = "2e-rev-2"
            g = await client.get(f"/api/analyses/{rid}")
            assert g.status_code == 200
            assert g.json()["stale"] is True
            assert g.json()["summary"]["source_freshness"]["sources"][0]["state"] == "stale"
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 6. LIVE END-TO-END INTEGRATION against Ephemeral Stats Toolkit (2a2-st-scale-ui)
#    Exercises BOTH small inline (<=10k) and >10k (12,000 rows) Parquet columnar mode!
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_live_ephemeral_stats_toolkit_inline_and_12k_parquet_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_cache()
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    db_path = tmp_path / "live_e2e.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        with _ephemeral_stats_toolkit_server(tmp_path) as uds:
            live_transport = httpx.HTTPTransport(uds=str(uds))

            def _live_client(**kwargs):
                return StatsToolkitClient(
                    base_url="http://stats-toolkit.local",
                    timeout=30.0,
                    transport=live_transport,
                )

            monkeypatch.setattr(stats_toolkit_client, "get_stats_toolkit_client", _live_client)
            app = _build_test_app(session_factory)

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bms.test") as client:
                # ---------------------------------------------------------------
                # A. Small / inline execution (200 rows <= 10,000 cap)
                #    WT: 60 open, 30 closed, 10 Unknown -> eligible=90, open=60/90 = 2/3
                #    MUT: 30 open, 60 closed, 10 Unknown -> eligible=90, open=30/90 = 1/3
                #    Contrast MUT - WT = -1/3; swapped WT - MUT = +1/3
                # ---------------------------------------------------------------
                small_states = (["open"] * 60 + ["closed"] * 30 + ["Unknown"] * 10) + (
                    ["open"] * 30 + ["closed"] * 60 + ["Unknown"] * 10
                )
                small_groups = (["WT"] * 100) + (["MUT"] * 100)
                small_payload = {
                    "observations": {
                        "states": small_states,
                        "groups": small_groups,
                        "observation_ids": [f"s_{i}" for i in range(200)],
                    },
                    "definition": {
                        "event_mode": "exclusive",
                        "categories": ["open", "closed"],
                        "unknown_labels": ["Unknown"],
                        "target_state": "open",
                    },
                    "estimate": {
                        "sampling_basis": "independent",
                        "unit_of_independence": "observation",
                        "group_order": ["WT", "MUT"],
                    },
                    "contrasts": [{"left": "WT", "right": "MUT", "label": "MUT_minus_WT"}],
                    "interval": {"method": "auto", "coverage": 0.95},
                }
                resp_small = await client.post("/api/analyses/populations", json=small_payload)
                assert resp_small.status_code == 200, resp_small.text
                sb = resp_small.json()
                assert sb["status"] == "completed"
                assert sb["stats_run"]["tool_id"] == STATE_OCCUPANCY_TOOL_ID
                assert sb["result"]["transport"]["mode"] == "inline"
                assert sb["result"]["transport"]["dataset_version_id"] is None
                assert sb["result"]["returned_count"] == 200
                assert sb["result"]["eligible_count"] == 180
                assert sb["result"]["excluded_count"] == 20
                by_grp = {g["group"]: g for g in sb["result"]["groups"]}
                wt_open = next(x for x in by_grp["WT"]["states"] if x["state"] == "open")
                mut_open = next(x for x in by_grp["MUT"]["states"] if x["state"] == "open")
                assert wt_open["fraction"] == pytest.approx(60 / 90, rel=1e-12)
                assert mut_open["fraction"] == pytest.approx(30 / 90, rel=1e-12)
                ct = sb["result"]["contrasts"][0]
                assert ct["difference"] == pytest.approx(-1.0 / 3.0, rel=1e-12)

                # Swap contrast roles -> distinct run, negated difference, flipped interval [-U, -L]!
                swapped_payload = {
                    **small_payload,
                    "contrasts": [{"left": "MUT", "right": "WT", "label": "WT_minus_MUT"}],
                }
                resp_swap = await client.post("/api/analyses/populations", json=swapped_payload)
                assert resp_swap.status_code == 200, resp_swap.text
                swb = resp_swap.json()
                assert swb["run_id"] != sb["run_id"]
                ct_swap = swb["result"]["contrasts"][0]
                assert ct_swap["difference"] == pytest.approx(-ct["difference"], rel=1e-12)
                assert ct_swap["interval"]["low"] == pytest.approx(-ct["interval"]["high"], rel=1e-12)
                assert ct_swap["interval"]["high"] == pytest.approx(-ct["interval"]["low"], rel=1e-12)

                # ---------------------------------------------------------------
                # B. Large / columnar Parquet execution (12,000 rows > 10,000 cap!)
                #    Time-series with replicas, segments, durations, unknown labels,
                #    exclusion_reasons, additional_flags!
                # ---------------------------------------------------------------
                n_rows = 12_000
                half = n_rows // 2
                lg_states: list[str | None] = []
                lg_groups: list[str] = []
                lg_obs_ids: list[str] = []
                lg_replicas: list[str] = []
                lg_segments: list[str] = []
                lg_times: list[float] = []
                lg_durations: list[float] = []
                lg_exclusions: list[str | None] = []
                lg_flags: list[list[str] | None] = []

                # Pure-Python independent oracle accumulators
                ora: dict[str, dict[str, float]] = {
                    "WT": {"elig": 0, "excl": 0, "open_cnt": 0, "elig_dur": 0.0, "open_dur": 0.0},
                    "MUT": {"elig": 0, "excl": 0, "open_cnt": 0, "elig_dur": 0.0, "open_dur": 0.0},
                }
                clocks: dict[tuple[str, int, str], float] = {}
                for idx in range(n_rows):
                    is_mut = idx >= half
                    grp = "MUT" if is_mut else "WT"
                    local = idx - half if is_mut else idx
                    rep_idx = local % 4
                    step = local // 4
                    seg = "seg_0" if step < 750 else "seg_1"
                    dur = 0.5 if (local % 10 != 0) else 1.0
                    ck = (grp, rep_idx, seg)
                    t_val = clocks.get(ck, 0.0)
                    clocks[ck] = t_val + dur
                    excl: str | None = "qc_clash" if (local % 50 == 49) else None
                    if local % 20 == 19:
                        st: str | None = "Unknown"
                    else:
                        thresh = 13 if is_mut else 7  # MUT ~65% open, WT ~35% open
                        st = "open" if (local % 20) < thresh else "closed"
                    lg_states.append(st)
                    lg_groups.append(grp)
                    lg_obs_ids.append(f"obs_{idx}")
                    lg_replicas.append(f"rep_{rep_idx}")
                    lg_segments.append(seg)
                    lg_times.append(t_val)
                    lg_durations.append(dur)
                    lg_exclusions.append(excl)
                    lg_flags.append(["high_rmsf"] if local % 100 == 0 else None)

                    if excl is not None or st is None or st == "Unknown":
                        ora[grp]["excl"] += 1
                    else:
                        ora[grp]["elig"] += 1
                        ora[grp]["elig_dur"] += dur
                        if st == "open":
                            ora[grp]["open_cnt"] += 1
                            ora[grp]["open_dur"] += dur

                large_payload = {
                    "observations": {
                        "states": lg_states,
                        "groups": lg_groups,
                        "observation_ids": lg_obs_ids,
                        "replica_ids": lg_replicas,
                        "segment_ids": lg_segments,
                        "times": lg_times,
                        "durations": lg_durations,
                        "exclusion_reasons": lg_exclusions,
                        "additional_flags": lg_flags,
                    },
                    "definition": {
                        "event_mode": "exclusive",
                        "categories": ["open", "closed"],
                        "unknown_labels": ["Unknown"],
                        "target_state": "open",
                    },
                    "estimate": {
                        "sampling_basis": "time_series",
                        "unit_of_independence": "replica",
                        "replica_aggregation": "pooled_time",
                        "time_unit": "ns",
                        "group_order": ["WT", "MUT"],
                    },
                    "contrasts": [{"left": "WT", "right": "MUT", "label": "MUT_minus_WT"}],
                    "interval": {"method": "auto", "coverage": 0.95, "n_resamples": 200, "seed": 11},
                }

                resp_large = await client.post("/api/analyses/populations", json=large_payload)
                assert resp_large.status_code == 200, resp_large.text
                lb = resp_large.json()
                large_run_id = lb["run_id"]
                assert lb["status"] == "completed"
                assert lb["stats_run"]["tool_id"] == STATE_OCCUPANCY_TOOL_ID
                transport_info = lb["result"]["transport"]
                assert transport_info["mode"] == "parquet"
                assert transport_info["dataset_version_id"]
                assert transport_info["request_bytes"] < 2048
                assert lb["result"]["returned_count"] == n_rows

                # Verify exact numerical agreement with independent pure-Python oracle!
                lb_by_grp = {g["group"]: g for g in lb["result"]["groups"]}
                for gname in ("WT", "MUT"):
                    gres = lb_by_grp[gname]
                    assert gres["reconciliation"]["eligible_count"] == int(ora[gname]["elig"])
                    assert gres["reconciliation"]["excluded_count"] == int(ora[gname]["excl"])
                    assert gres["reconciliation"]["eligible_duration"] == pytest.approx(ora[gname]["elig_dur"], rel=1e-12)
                    st_open = next(s for s in gres["states"] if s["state"] == "open")
                    expected_pooled = ora[gname]["open_dur"] / ora[gname]["elig_dur"]
                    expected_frame = ora[gname]["open_cnt"] / ora[gname]["elig"]
                    assert st_open["fraction"] == pytest.approx(expected_pooled, rel=1e-12)
                    assert st_open["pooled_time_fraction"] == pytest.approx(expected_pooled, rel=1e-12)
                    assert st_open["frame_fraction"] == pytest.approx(expected_frame, rel=1e-12)
                expected_diff = (ora["MUT"]["open_dur"] / ora["MUT"]["elig_dur"]) - (
                    ora["WT"]["open_dur"] / ora["WT"]["elig_dur"]
                )
                assert lb["result"]["contrasts"][0]["difference"] == pytest.approx(expected_diff, rel=1e-12)

                # Verify live idempotent replay against the REAL Stats Toolkit server creates 0 duplicate runs!
                st_client = _live_client()
                ws_id = lb["stats_run"]["workspace_id"]
                runs_before = st_client.list_runs(workspace_id=ws_id, tool_id=STATE_OCCUPANCY_TOOL_ID)
                replayed_ref, replayed_out, _ = st_client.run_state_occupancy(
                    existing_run_id=lb["stats_run"]["run_id"],
                    existing_dataset_version_id=transport_info["dataset_version_id"],
                )
                assert replayed_ref["run_id"] == lb["stats_run"]["run_id"]
                assert replayed_out["returned_count"] == n_rows
                runs_after = st_client.list_runs(workspace_id=ws_id, tool_id=STATE_OCCUPANCY_TOOL_ID)
                assert len(runs_after) == len(runs_before)

                # Verify ZERO DB writes & ZERO disk writes on GET /api/analyses/{run_id} for 12k run!
                with _StrictSQLWriteCounter(engine) as sql_get, _DiskWriteCounter() as disk_get:
                    g_large = await client.get(f"/api/analyses/{large_run_id}")
                    g_exp = await client.get(f"/api/analyses/{large_run_id}/export?format=csv")
                assert g_large.status_code == 200 and g_exp.status_code == 200
                assert g_large.json()["result"]["returned_count"] == n_rows
                assert sql_get.writes == 0 and sql_get.commits == 0 and disk_get.count == 0

        # Ephemeral Stats Toolkit server is now TERMINATED (offline)!
        # Saved 12,000-row run MUST STILL BE READABLE & EXPORTABLE with zero writes!
        def _offline_client(**kwargs):
            def _fail(request: httpx.Request) -> httpx.Response:
                raise httpx.ConnectError("offline", request=request)
            return StatsToolkitClient(base_url="http://stats-offline.test", transport=httpx.MockTransport(_fail))

        monkeypatch.setattr(stats_toolkit_client, "get_stats_toolkit_client", _offline_client)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bms.test") as client:
            with _StrictSQLWriteCounter(engine) as sql_off, _DiskWriteCounter() as disk_off:
                g_off = await client.get(f"/api/analyses/{large_run_id}")
                e_off = await client.get(f"/api/analyses/{large_run_id}/export?format=csv")
            assert g_off.status_code == 200 and e_off.status_code == 200
            assert g_off.json()["status"] == "completed"
            assert g_off.json()["result"]["returned_count"] == n_rows
            assert "MUT_minus_WT" in e_off.text
            assert sql_off.writes == 0 and sql_off.commits == 0 and disk_off.count == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_c214_out_of_order_completion_and_cancel_authorization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify out-of-order completion never regresses superseding run & cancel enforces 403."""
    clear_workspace_cache()
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    db_path = tmp_path / "ooo.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    import threading

    release_first = threading.Event()
    first_started = threading.Event()
    call_idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_idx
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-ooo", "name": "BioModStack analyses"}]})
        if request.method == "POST" and request.url.path == "/api/v1/runs":
            call_idx += 1
            my_idx = call_idx
            if my_idx == 1:
                # Run 1 stalls so Run 2 (force_refresh) can finish FIRST.
                first_started.set()
                deadline = time.monotonic() + 5.0
                while not release_first.is_set() and time.monotonic() < deadline:
                    time.sleep(0.01)
                return httpx.Response(
                    200,
                    json={
                        "run_id": "st-ooo-1",
                        "workspace_id": "ws-ooo",
                        "tool_id": STATE_OCCUPANCY_TOOL_ID,
                        "status": "completed",
                        "result": _sentinel_toolkit_result("ooo-old-1", frac_wt=0.1111, frac_mut=0.8889),
                    },
                )
            return httpx.Response(
                200,
                json={
                    "run_id": f"st-ooo-{my_idx}",
                    "workspace_id": "ws-ooo",
                    "tool_id": STATE_OCCUPANCY_TOOL_ID,
                    "status": "completed",
                    "result": _sentinel_toolkit_result("ooo-new-2", frac_wt=0.9091, frac_mut=0.0909),
                },
            )
        return httpx.Response(404)

    monkeypatch.setattr(
        stats_toolkit_client,
        "get_stats_toolkit_client",
        lambda **_: StatsToolkitClient(base_url="http://stats-ooo.test", transport=httpx.MockTransport(handler)),
    )

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        # Seed a restricted Job so we can also test cancel authorization (403 fail closed).
        async with session_factory() as s:
            s.add(
                Job(
                    id="job-priv",
                    name="Restricted",
                    model_id="boltz2",
                    mode="complex",
                    status="completed",
                    params={"access_control": {"allowed_principals": ["alice"]}},
                    provenance={"revision": "r1"},
                )
            )
            s.add(Design(id="d-priv-1", job_id="job-priv", name="p1", pdb_path="designs/p1.pdb", plddt_overall=90.0))
            await s.commit()

        app = _build_test_app(session_factory)
        payload = {
            "observations": {"states": ["open", "closed"], "groups": ["WT", "MUT"]},
            "definition": {"categories": ["open", "closed"], "target_state": "open"},
            "estimate": {"sampling_basis": "independent", "unit_of_independence": "observation"},
        }

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bms.test") as client:
            # Start Run 1 (slow) in background.
            t1 = asyncio.create_task(client.post("/api/analyses/populations", json=payload))
            deadline = time.monotonic() + 3.0
            while not first_started.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert first_started.is_set()

            # Trigger deliberate recompute (Run 2) while Run 1 is still running; Run 2 finishes FIRST!
            r2 = await client.post("/api/analyses/populations", json={**payload, "force_refresh": True})
            assert r2.status_code == 200
            b2 = r2.json()
            run2_id = b2["run_id"]
            assert b2["status"] == "completed"
            assert b2["result"]["groups"][0]["states"][0]["fraction"] == pytest.approx(0.9091)

            # While Run 1 is STILL running, a normal submit MUST resolve to completed Run 2 (never old Run 1!).
            r_mid = await client.post("/api/analyses/populations", json=payload)
            assert r_mid.status_code == 200
            assert r_mid.json()["run_id"] == run2_id
            assert r_mid.json()["cache_hit"] is True

            # Now release Run 1 so it completes OUT OF ORDER (after Run 2).
            release_first.set()
            r1 = await asyncio.wait_for(t1, timeout=5.0)
            assert r1.status_code == 200
            b1 = r1.json()
            run1_id = b1["run_id"]
            assert run1_id != run2_id
            assert b1["status"] == "completed"
            assert b1["result"]["groups"][0]["states"][0]["fraction"] == pytest.approx(0.1111)

            # After out-of-order completion: Run 2 is STILL canonical AND artifacts are completely isolated!
            r_after = await client.post("/api/analyses/populations", json=payload)
            assert r_after.status_code == 200
            assert r_after.json()["run_id"] == run2_id
            assert r_after.json()["cache_hit"] is True
            assert r_after.json()["result"]["groups"][0]["states"][0]["fraction"] == pytest.approx(0.9091)

            g1 = await client.get(f"/api/analyses/{run1_id}")
            g2 = await client.get(f"/api/analyses/{run2_id}")
            assert g1.status_code == 200 and g2.status_code == 200
            assert g1.json()["result"]["groups"][0]["states"][0]["fraction"] == pytest.approx(0.1111)
            assert g2.json()["result"]["groups"][0]["states"][0]["fraction"] == pytest.approx(0.9091)

            # Cancel authorization check: unauthorized caller gets 403 and CANNOT cancel alice's queued run!
            q_resp = await client.post(
                "/api/analyses/populations",
                json={
                    "sources": [{"source_kind": "job", "source_id": "job-priv", "group": "PRIV"}],
                    "options": {"execute_mode": "async"},
                },
                headers={"X-BMS-Principal": "alice"},
            )
            assert q_resp.status_code == 200
            priv_run_id = q_resp.json()["run_id"]
            assert q_resp.json()["status"] == "queued"

            c_forbid = await client.post(
                f"/api/analyses/{priv_run_id}/cancel",
                headers={"X-BMS-Principal": "bob"},
            )
            assert c_forbid.status_code == 403
            assert c_forbid.json()["detail"]["reason"] == "source_access_denied"

            # Run is still queued for alice, and alice CAN cancel it.
            g_alice = await client.get(f"/api/analyses/{priv_run_id}", headers={"X-BMS-Principal": "alice"})
            assert g_alice.status_code == 200
            assert g_alice.json()["status"] == "queued"

            c_ok = await client.post(
                f"/api/analyses/{priv_run_id}/cancel",
                headers={"X-BMS-Principal": "alice"},
            )
            assert c_ok.status_code == 200
            assert c_ok.json()["status"] == "cancelled"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_live_ephemeral_stats_toolkit_overlapping_weighted_nan_and_parquet_idempotency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live ephemeral Stats Toolkit tests for overlapping flags, weighted NaN vs NULL, & Parquet idempotency."""
    clear_workspace_cache()
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    db_path = tmp_path / "live_ext.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        with _ephemeral_stats_toolkit_server(tmp_path) as uds:
            live_transport = httpx.HTTPTransport(uds=str(uds))

            def _live_client(**kwargs):
                return StatsToolkitClient(
                    base_url="http://stats-toolkit.local",
                    timeout=30.0,
                    transport=live_transport,
                )

            monkeypatch.setattr(stats_toolkit_client, "get_stats_toolkit_client", _live_client)
            app = _build_test_app(session_factory)

            # A. Overlapping event_indicators + additional_flags: inline vs forced Parquet MUST match identically!
            ov_obs = {
                "groups": ["WT"] * 8 + ["MUT"] * 8,
                "event_indicators": {
                    "alpha": [1, 1, 1, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0],
                    "beta":  [0, 1, 1, 1, 0, 1, 0, 0, 1, 1, 1, 1, 0, 1, 1, 0],
                },
                "additional_flags": [
                    ["qc_ok"] if i % 4 != 0 else ["qc_ok", "edge"] for i in range(16)
                ],
            }
            ov_base = {
                "observations": ov_obs,
                "definition": {"event_mode": "overlapping", "categories": ["alpha", "beta"]},
                "estimate": {"sampling_basis": "independent", "unit_of_independence": "observation", "group_order": ["WT", "MUT"]},
            }
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bms.test") as client:
                r_in = await client.post("/api/analyses/populations", json=ov_base)
                assert r_in.status_code == 200, r_in.text
                b_in = r_in.json()
                assert b_in["status"] == "completed"
                assert b_in["summary"]["summary"]["transport"]["mode"] == "inline"

                r_pq = await client.post(
                    "/api/analyses/populations",
                    json={**ov_base, "force_refresh": True, "options": {"force_parquet": True}},
                )
                assert r_pq.status_code == 200, r_pq.text
                b_pq = r_pq.json()
                assert b_pq["status"] == "completed"
                assert b_pq["summary"]["summary"]["transport"]["mode"] == "parquet"
                assert b_pq["summary"]["summary"]["transport"]["request_bytes"] < 2048

                for g_in, g_pq in zip(b_in["result"]["groups"], b_pq["result"]["groups"]):
                    assert g_in["group"] == g_pq["group"]
                    for s_in, s_pq in zip(g_in["states"], g_pq["states"]):
                        assert s_in["state"] == s_pq["state"]
                        assert s_in["fraction"] == pytest.approx(s_pq["fraction"], rel=1e-12)

            # B. Weighted occupancy: Arrow NULL (None) vs IEEE NaN (float('nan')) distinction on live server!
            # B1: Arrow NULL missing weight is excluded cleanly under missing_weight_policy='exclude'.
            weighted_null_payload = {
                "observations": {
                    "states": ["open", "open", "closed", "open"],
                    "groups": ["WT", "WT", "WT", "WT"],
                    "weights": [3.0, 1.0, 1.0, None],
                },
                "definition": {"event_mode": "exclusive", "categories": ["open", "closed"]},
                "estimate": {
                    "sampling_basis": "weighted",
                    "unit_of_independence": "observation",
                    "weight_source": "reweight_test",
                    "missing_weight_policy": "exclude",
                },
                "interval": {"method": "none"},
                "options": {"force_parquet": True},
            }
            async with session_factory() as s:
                w_run, _ = await populations_runner.submit_population_analysis(s, weighted_null_payload)
                assert w_run.status == "completed", w_run.error_message
                w_sum = analysis_runs.load_analysis_summary(w_run)
                assert w_sum["summary"]["transport"]["mode"] == "parquet"
                w_res = analysis_runs.load_analysis_result(w_run)
                # Valid rows: weights 3.0 (open), 1.0 (open), 1.0 (closed) -> open weighted fraction = 4/5 = 0.8
                grp = w_res["groups"][0]
                assert grp["reconciliation"]["eligible_count"] == 3
                assert grp["reconciliation"]["excluded_count"] == 1
                open_st = next(st for st in grp["states"] if st["state"] == "open")
                assert open_st["fraction"] == pytest.approx(0.8, rel=1e-12)

            # B2: BOTH Arrow NULL (None) AND IEEE NaN (float('nan')) preserved distinctly via auto-Parquet!
            weighted_nan_payload = {
                "observations": {
                    "states": ["open", "open", "closed", "open", "closed"],
                    "groups": ["WT", "WT", "WT", "WT", "WT"],
                    "weights": [3.0, 1.0, 1.0, None, float("nan")],
                },
                "definition": {"event_mode": "exclusive", "categories": ["open", "closed"]},
                "estimate": {
                    "sampling_basis": "weighted",
                    "unit_of_independence": "observation",
                    "weight_source": "reweight_test",
                    "missing_weight_policy": "exclude",
                },
                "interval": {"method": "none"},
            }
            async with session_factory() as s:
                nan_run, _ = await populations_runner.submit_population_analysis(s, weighted_nan_payload)
                assert nan_run.status == "completed", nan_run.error_message
                nan_sum = analysis_runs.load_analysis_summary(nan_run)
                # Auto-routed through Parquet because of IEEE NaN despite only 5 rows!
                assert nan_sum["summary"]["transport"]["mode"] == "parquet"
                nan_res = analysis_runs.load_analysis_result(nan_run)
                nan_grp = nan_res["groups"][0]
                w_diag = nan_grp["weighting"]
                assert w_diag["missing_weight_count"] == 1
                assert w_diag["nonfinite_weight_count"] == 1
                assert w_diag["weighted_available"] is False
                assert w_diag["unavailable_reason"] == "nonfinite_weights"
                assert nan_grp["states"][0]["fraction"] is None

            # C. Live Parquet Idempotency-Key recovery after simulated BMS crash BEFORE recording stats_run!
            n_big = 10_500
            big_payload = {
                "observations": {
                    "states": ["open" if i % 3 == 0 else "closed" for i in range(n_big)],
                    "groups": ["WT" if i < n_big // 2 else "MUT" for i in range(n_big)],
                },
                "definition": {"event_mode": "exclusive", "categories": ["open", "closed"]},
                "estimate": {"sampling_basis": "independent", "unit_of_independence": "observation"},
                "interval": {"method": "wilson"},
            }
            async with session_factory() as s:
                big_run, _ = await populations_runner.submit_population_analysis(s, big_payload)
                assert big_run.status == "completed"
                big_sum = analysis_runs.load_analysis_summary(big_run)
                orig_st_run_id = big_sum["stats_run"]["run_id"]
                ws_id = big_sum["stats_run"]["workspace_id"]
                assert big_sum["summary"]["transport"]["mode"] == "parquet"

                # Simulate crash BEFORE BMS saved stats_run in receipt or marked SQLite completed.
                art_dir = populations_runner._artifact_dir_for_manifest(big_run.artifact_manifest)
                assert art_dir is not None
                rec_path = art_dir / populations_runner.TOOLKIT_RECEIPT_FILENAME
                rec = json.loads(rec_path.read_text(encoding="utf-8"))
                assert rec.get("dataset_version_id") and rec.get("variables") and rec.get("toolkit_parameters")
                rec.pop("stats_run", None)
                populations_runner._atomic_write_json(rec_path, rec)
                big_run.status = "running"
                big_run.completed_at = None
                big_run.summary_json = None
                await s.commit()
                big_run_id = big_run.id

            st_client = _live_client()
            runs_before = st_client.list_runs(workspace_id=ws_id, tool_id=STATE_OCCUPANCY_TOOL_ID)

            worker = AnalysisWorker(session_factory)
            await worker._recover_orphaned_runs()

            runs_after = st_client.list_runs(workspace_id=ws_id, tool_id=STATE_OCCUPANCY_TOOL_ID)
            # REAL Stats Toolkit server replayed the committed Parquet run with ZERO duplicate runs!
            assert len(runs_after) == len(runs_before)
            async with session_factory() as s:
                rec_run = await analysis_runs.get_analysis_run_by_id(s, big_run_id)
                assert rec_run is not None
                assert rec_run.status == "completed"
                assert rec_run.summary_json["stats_run"]["run_id"] == orig_st_run_id
                assert rec_run.summary_json["recovered_after_restart"] is True
                assert analysis_runs.load_analysis_result(rec_run)["returned_count"] == n_big
    finally:
        await engine.dispose()
