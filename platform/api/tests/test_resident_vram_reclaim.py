from __future__ import annotations

import asyncio
import fcntl
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

API_ROOT = Path(__file__).resolve().parents[1]
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from services import gpu_orchestrator  # noqa: E402
from services.remote_execution import executor, telemetry_probe  # noqa: E402

GIB = 1024


def slot(key: str, mb: float, active: int | None, pid: int = 100) -> dict:
    row = {"pool_key": key, "pid": pid, "memory_used_mb": mb, "gpu_uuid": "GPU-1", "family": "protenix2"}
    if active is not None:
        row["active_jobs"] = active
    return row


def test_idle_slot_pages_are_not_absorbed_by_reservations_that_have_not_materialised() -> None:
    # Job 86's case: an idle slot still holds 20 GiB from a finished fold while a newly
    # admitted 38 GiB reservation has only reached 30 GiB in another slot.
    rows = [slot("s0", 20 * GIB, 0), slot("s1", 30 * GIB, 1)]
    new = gpu_orchestrator._resident_excess_mb(rows, bms_obs_mb=0, shortfall_mb=38 * GIB, n_gpu_claims=1)
    old_rule = max(0, 50 * GIB - 38 * GIB - gpu_orchestrator.REUSABLE_WARM_SLOT_MB)
    assert new == 20 * GIB - gpu_orchestrator.REUSABLE_WARM_SLOT_MB
    assert new > old_rule  # the old aggregate rule hid most of the idle slot's pages


def test_a_lone_idle_slot_holding_the_card_counts_as_used() -> None:
    rows = [slot("s2", 94550, 0)]
    assert gpu_orchestrator._resident_excess_mb(rows, 0, 0, 0) == 94550 - gpu_orchestrator.REUSABLE_WARM_SLOT_MB


def test_active_slots_count_only_beyond_running_reservations() -> None:
    rows = [slot("s0", 1744, 0), slot("s1", 21 * GIB, 1), slot("s2", 10 * GIB, 1)]
    excess = gpu_orchestrator._resident_excess_mb(rows, 0, shortfall_mb=28 * GIB, n_gpu_claims=2)
    assert excess == 3 * GIB  # warm 1.7 GiB slot credited back; 31 GiB folding vs 28 GiB reserved


def test_rows_without_activity_keep_the_aggregate_rule() -> None:
    rows = [slot("s0", 20 * GIB, None), slot("s1", 30 * GIB, None)]
    assert gpu_orchestrator._resident_excess_mb(rows, 0, 38 * GIB, 1) == max(
        0, 50 * GIB - 38 * GIB - gpu_orchestrator.REUSABLE_WARM_SLOT_MB)


def test_reclaim_waits_for_a_confirmed_idle_bloated_slot() -> None:
    telemetry = {"resident_gpu_processes": [
        slot("big", 94550, 0, pid=7), slot("warm", 1744, 0, pid=8), slot("busy", 40 * GIB, 1, pid=9)]}
    keys, seen = executor.idle_resident_slots_to_reclaim(telemetry, {}, now_epoch=1000.0)
    assert keys == []  # first sighting only
    keys, seen = executor.idle_resident_slots_to_reclaim(telemetry, seen, now_epoch=1010.0)
    assert keys == []  # 10 s: could still be a pipelined batch's handoff gap
    keys, seen = executor.idle_resident_slots_to_reclaim(telemetry, seen, now_epoch=1016.0)
    assert keys == ["big"]  # never the warm empty slot or the folding one
    restarted = {"resident_gpu_processes": [slot("big", 94550, 0, pid=70)]}
    keys, _ = executor.idle_resident_slots_to_reclaim(restarted, seen, now_epoch=1020.0)
    assert keys == []  # a new process under the same key starts its own idle clock


def test_reclaim_ignores_probes_without_activity() -> None:
    keys, seen = executor.idle_resident_slots_to_reclaim(
        {"resident_gpu_processes": [slot("big", 94550, None)]}, {}, now_epoch=0.0)
    assert keys == [] and seen == {}


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows


class _Session:
    def __init__(self, targets):
        self.targets = targets
        self.commits = 0

    async def execute(self, _statement):
        return _Result(self.targets)

    async def commit(self):
        self.commits += 1


def test_reclaim_evicts_only_bloated_idle_slots_when_jobs_wait(monkeypatch) -> None:
    target = SimpleNamespace(id="colab:g4", active=True, state="ready")
    telemetry = {"available": True, "resident_gpu_processes": [
        slot("protenix2__gpu0__s2", 94550, 0, pid=7), slot("protenix2__gpu0__s0", 1744, 0, pid=8)]}
    evicted: list[str] = []

    async def fake_telemetry(_target):
        return telemetry

    async def fake_evict(_conn, _target, *, pool_key=None, reason="", **_kw):
        evicted.append(pool_key)
        return [{"evicted": True, "pool_key": pool_key, "reason": reason}]

    import services.remote_execution.targets as targets_mod
    monkeypatch.setattr(targets_mod, "remote_target_telemetry", fake_telemetry)
    monkeypatch.setattr(executor, "evict_remote_resident_servers", fake_evict)
    monkeypatch.setattr(executor.RemoteConnection, "from_target", staticmethod(lambda _t: object()))
    executor._RESIDENT_RECLAIM_STATE.clear()
    queued = [{"execution_target_id": "colab:g4"}]

    async def run():
        session = _Session([target])
        first = await executor.reclaim_idle_resident_vram(session, queued_jobs=queued, now_epoch=100.0)
        second = await executor.reclaim_idle_resident_vram(session, queued_jobs=queued, now_epoch=116.0)
        third = await executor.reclaim_idle_resident_vram(session, queued_jobs=queued, now_epoch=120.0)
        nothing_waiting = await executor.reclaim_idle_resident_vram(session, queued_jobs=[], now_epoch=200.0)
        return first, second, third, nothing_waiting, session.commits

    first, second, third, nothing_waiting, commits = asyncio.run(run())
    assert (first, second, third, nothing_waiting) == (0, 1, 0, 0)  # third: rate limited
    assert evicted == ["protenix2__gpu0__s2"]
    assert commits == 3  # read transaction closed before any SSH


def test_probe_reports_slot_activity(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    (spool / "jobs" / "j_1").mkdir(parents=True)
    (spool / ".last_activity").write_text(f"{time.time() - 30:.3f}\n")
    state = {"spool_dir": str(spool), "last_activity_epoch": 0}
    active, idle = telemetry_probe.resident_slot_activity(state)
    assert active == 0 and 29 <= idle <= 40

    (spool / "j_2.job").write_text("feat\n")
    assert telemetry_probe.resident_slot_activity(state)[0] == 1
    (spool / "j_2.job").unlink()

    lock = spool / "jobs" / "j_1" / ".active.lock"
    lock.write_bytes(b"")
    with lock.open("a+b") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        assert telemetry_probe.resident_slot_activity(state)[0] == 1  # a client is folding
    assert telemetry_probe.resident_slot_activity(state)[0] == 0
