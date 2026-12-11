"""Comprehensive tests for Lane 2: Target-level queue-aware resident `cf-* --serve` pool."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
LIB_DIR = SCRIPTS_DIR / "lib"
API_DIR = REPO_ROOT / "platform" / "api"
TOOLS_DIR = API_DIR / "tools"

for _p in (str(API_DIR), str(SCRIPTS_DIR), str(LIB_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cf_resident_pool as rp  # noqa: E402
import cf_serve_batch as sb  # noqa: E402
from services import gpu_orchestrator as go  # noqa: E402
from services.remote_execution import bundle as remote_bundle  # noqa: E402
from services.remote_execution import executor as remote_executor  # noqa: E402


# ---------------------------------------------------------------------------
# Mock toolchains (exact upstream --serve protocol + JSONL event trace)
# ---------------------------------------------------------------------------

def _write_executable(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _read_trace(trace_file: Path) -> list[dict[str, Any]]:
    if not trace_file.is_file():
        return []
    return [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line.strip()]


def _prepare_af3_weights(base: Path, family: str) -> tuple[Path, Path]:
    weights_dir = base / "cf_weights"
    bundle_name = f"af3am-{family}"
    bundle_dir = weights_dir / bundle_name
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / f"{family}.int8.bin.zst").write_bytes(b"mock-weights")
    raw_dir = bundle_dir / f"{family}.int8.bin.zst.raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / "done").write_text("ok\n", encoding="utf-8")
    ccd = base / "components.cif"
    ccd.write_text("data_CCD\n#\n", encoding="utf-8")
    return weights_dir, ccd


def _prepare_ef2_weights(base: Path) -> tuple[Path, Path]:
    weights_dir = base / "cf_weights"
    for name, fname in (
        ("af3am-esmfold2_1", "esmfold2_1.int8.bin.zst"),
        ("af3am-esmfold2_1_fast", "esmfold2_1_fast.int8.bin.zst"),
        ("af3am-esmc", "esmc.bin.zst"),
    ):
        d = weights_dir / name
        d.mkdir(parents=True, exist_ok=True)
        (d / fname).write_bytes(b"mock")
        rd = d / f"{fname}.raw"
        rd.mkdir(parents=True, exist_ok=True)
        (rd / "done").write_text("ok\n", encoding="utf-8")
    ccd = base / "components.cif"
    ccd.write_text("data_CCD\n#\n", encoding="utf-8")
    return weights_dir, ccd


def _make_mock_af3_toolchain(base: Path, *, tag: str, trace_file: Path) -> tuple[Path, Path]:
    """Create mock `af3-featurise` and `cf-af3` supporting both direct and `--serve` modes."""
    feat_script = _write_executable(
        base / f"mock_af3_featurise_{tag}.py",
        f"""#!/usr/bin/env python3
import json, sys
from pathlib import Path

args = sys.argv[1:]
work_dir = Path(args[0])
job_path = None
family = "protenix2"
for a in args[1:]:
    if a.startswith("--job="):
        job_path = Path(a.split("=", 1)[1])
    elif a.startswith("--family="):
        family = a.split("=", 1)[1]
work_dir.mkdir(parents=True, exist_ok=True)
job_data = json.loads(job_path.read_text(encoding="utf-8"))
(work_dir / "feat_meta.json").write_text(
    json.dumps({{"name": job_data.get("name", "task"), "family": family, "job": job_data}}, sort_keys=True),
    encoding="utf-8",
)
with open({str(trace_file)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"event": "af3_featurise", "name": job_data.get("name"), "family": family}}) + "\\n")
""",
    )

    cf_script = _write_executable(
        base / f"mock_cf_af3_{tag}.py",
        f"""#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path

TRACE = Path({str(trace_file)!r})

def log_event(ev):
    with TRACE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(ev, sort_keys=True) + "\\n")

def emit_fold(feat_dir: Path, flags: list[str], mode: str):
    meta = json.loads((feat_dir / "feat_meta.json").read_text(encoding="utf-8"))
    out_path = None
    seeds = [42]
    samples = 1
    for tok in flags:
        if tok.startswith("--out="):
            out_path = Path(tok.split("=", 1)[1])
        elif tok.startswith("--seeds="):
            seeds = [int(x) for x in tok.split("=", 1)[1].split(",") if x.strip()]
        elif tok.startswith("--samples="):
            samples = int(tok.split("=", 1)[1])
    assert out_path is not None, f"missing --out in {{flags}}"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    stem = out_path.stem
    ext = out_path.suffix or ".cif"
    if len(seeds) == 1 and samples == 1:
        (out_path.parent / f"{{stem}}{{ext}}").write_text(f"data_{{stem}}_{{seeds[0]}}\\n", encoding="utf-8")
        (out_path.parent / f"{{stem}}_summary_confidences.json").write_text(
            json.dumps({{"ptm": 0.91, "iptm": 0.85, "ranking_score": 0.88}}), encoding="utf-8"
        )
        (out_path.parent / f"{{stem}}_confidences.json").write_text(
            json.dumps({{"atom_plddts": [92.0, 93.0]}}), encoding="utf-8"
        )
    else:
        for s in seeds:
            for k in range(samples):
                prefix = f"{{stem}}_seed{{s}}_sample{{k}}" if len(seeds) > 1 else f"{{stem}}_sample{{k}}"
                (out_path.parent / f"{{prefix}}{{ext}}").write_text(f"data_{{prefix}}\\n", encoding="utf-8")
                (out_path.parent / f"{{prefix}}_summary_confidences.json").write_text(
                    json.dumps({{"ptm": 0.9, "ranking_score": 0.8 + 0.01 * k}}), encoding="utf-8"
                )
                (out_path.parent / f"{{prefix}}_confidences.json").write_text(
                    json.dumps({{"atom_plddts": [90.0 + k]}}), encoding="utf-8"
                )
    (out_path.parent / f"{{stem}}_ranking_scores.csv").write_text("seed,sample,ranking_score\\n42,0,0.88\\n", encoding="utf-8")
    log_event({{"event": f"cf_af3_{{mode}}_job", "name": meta["name"], "pid": os.getpid(), "out": str(out_path)}})

args = sys.argv[1:]
serve_dir = None
for a in args:
    if a.startswith("--serve="):
        serve_dir = Path(a.split("=", 1)[1])

if serve_dir is None:
    log_event({{"event": "cf_af3_direct", "pid": os.getpid(), "argv": args}})
    emit_fold(Path(args[0]), args[1:], "direct")
    sys.exit(0)

serve_dir.mkdir(parents=True, exist_ok=True)
log_event({{"event": "cf_af3_serve_start", "pid": os.getpid(), "serve_dir": str(serve_dir), "argv": args}})
print(f"cf-af3: serving {{serve_dir}}", flush=True)

while True:
    jobs = sorted(p for p in serve_dir.iterdir() if p.is_file() and p.suffix == ".job")
    if not jobs:
        time.sleep(0.01)
        continue
    jp = jobs[0]
    raw = jp.read_text(encoding="utf-8").strip().splitlines()
    if raw and raw[0].strip() == "quit":
        log_event({{"event": "cf_af3_serve_quit", "pid": os.getpid()}})
        (serve_dir / f"{{jp.stem}}.done").write_text("0\\n", encoding="utf-8")
        jp.unlink(missing_ok=True)
        sys.exit(0)
    rc = 0
    log_msg = "ok\\n"
    try:
        emit_fold(Path(raw[0].strip()), [ln.strip() for ln in raw[1:] if ln.strip()], "serve")
    except Exception as exc:
        rc = 1
        log_msg = f"error: {{exc}}\\n"
    (serve_dir / f"{{jp.stem}}.log").write_text(log_msg, encoding="utf-8")
    (serve_dir / f"{{jp.stem}}.done").write_text(f"{{rc}}\\n", encoding="utf-8")
    jp.unlink(missing_ok=True)
""",
    )
    return feat_script, cf_script


def _make_mock_ef2_toolchain(base: Path, *, tag: str, trace_file: Path) -> tuple[Path, Path]:
    feat_script = _write_executable(
        base / f"mock_ef2_featurise_{tag}.py",
        f"""#!/usr/bin/env python3
import json, sys
from pathlib import Path

args = sys.argv[1:]
work_dir = Path(args[0])
job_path = None
for a in args[1:]:
    if a.startswith("--job="):
        job_path = Path(a.split("=", 1)[1])
work_dir.mkdir(parents=True, exist_ok=True)
job_data = json.loads(job_path.read_text(encoding="utf-8"))
(work_dir / "ef2_feat.json").write_text(json.dumps(job_data), encoding="utf-8")
with open({str(trace_file)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"event": "ef2_featurise", "name": job_data.get("name")}}) + "\\n")
""",
    )
    cf_script = _write_executable(
        base / f"mock_cf_ef2_{tag}.py",
        f"""#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path

TRACE = Path({str(trace_file)!r})

def log_event(ev):
    with TRACE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(ev, sort_keys=True) + "\\n")

def emit_ef2(feat_dir: Path, flags: list[str], mode: str):
    out_path = None
    for tok in flags:
        if tok.startswith("--out="):
            out_path = Path(tok.split("=", 1)[1])
    assert out_path is not None
    out_path.parent.mkdir(parents=True, exist_ok=True)
    stem = out_path.stem
    if out_path.suffix == ".cif":
        out_path.write_text("data_ef2\\n_entry.id ef2\\n", encoding="utf-8")
    else:
        out_path.write_text("ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00 90.00           C\\nEND\\n", encoding="utf-8")
    (out_path.parent / f"{{stem}}_confidences.json").write_text(json.dumps({{"atom_plddts": [90.0]}}), encoding="utf-8")
    (out_path.parent / f"{{stem}}_summary_confidences.json").write_text(json.dumps({{"ptm": 0.9, "ranking_score": 0.9}}), encoding="utf-8")
    log_event({{"event": f"cf_ef2_{{mode}}_job", "pid": os.getpid(), "out": str(out_path)}})

args = sys.argv[1:]
serve_dir = None
for a in args:
    if a.startswith("--serve="):
        serve_dir = Path(a.split("=", 1)[1])
if serve_dir is None:
    log_event({{"event": "cf_ef2_direct", "pid": os.getpid(), "argv": args}})
    emit_ef2(Path(args[0]), args[1:], "direct")
    sys.exit(0)

serve_dir.mkdir(parents=True, exist_ok=True)
log_event({{"event": "cf_ef2_serve_start", "pid": os.getpid(), "serve_dir": str(serve_dir), "argv": args}})
print(f"cf-ef2: serving {{serve_dir}}", flush=True)
while True:
    jobs = sorted(p for p in serve_dir.iterdir() if p.is_file() and p.suffix == ".job")
    if not jobs:
        time.sleep(0.01)
        continue
    jp = jobs[0]
    raw = jp.read_text(encoding="utf-8").strip().splitlines()
    if raw and raw[0].strip() == "quit":
        log_event({{"event": "cf_ef2_serve_quit", "pid": os.getpid()}})
        (serve_dir / f"{{jp.stem}}.done").write_text("0\\n", encoding="utf-8")
        jp.unlink(missing_ok=True)
        sys.exit(0)
    emit_ef2(Path(raw[0].strip()), [ln.strip() for ln in raw[1:] if ln.strip()], "serve")
    (serve_dir / f"{{jp.stem}}.log").write_text("ok\\n", encoding="utf-8")
    (serve_dir / f"{{jp.stem}}.done").write_text("0\\n", encoding="utf-8")
    jp.unlink(missing_ok=True)
""",
    )
    return feat_script, cf_script


# ---------------------------------------------------------------------------
# 1. Pool key isolation & multi-GPU invariants
# ---------------------------------------------------------------------------

def test_pool_key_isolation_and_normalization() -> None:
    base = rp.ResidentServerSpec(
        family="protenix-v2",
        weights_bundle_id="/cf_weights/af3am-protenix2",
        container_digest="a" * 64,
        gpu_id="0",
        slot_index=0,
        no_fp8=False,
    )
    same = rp.ResidentServerSpec(
        family="protenix2",
        weights_bundle_id="af3am-protenix2",
        container_digest="a" * 64,
        gpu_id=0,
        slot_index=0,
        no_fp8=False,
    )
    assert base == same
    assert base.pool_key() == same.pool_key()

    # Each axis produces a distinct pool key
    diff_family = rp.ResidentServerSpec("boltz2", "af3am-protenix2", "a" * 64, "0", 0, False)
    diff_bundle = rp.ResidentServerSpec("protenix2", "af3am-protenix2-alt", "a" * 64, "0", 0, False)
    diff_digest = rp.ResidentServerSpec("protenix2", "af3am-protenix2", "b" * 64, "0", 0, False)
    diff_gpu = rp.ResidentServerSpec("protenix2", "af3am-protenix2", "a" * 64, "1", 0, False)
    diff_slot = rp.ResidentServerSpec("protenix2", "af3am-protenix2", "a" * 64, "0", 1, False)
    diff_fp8 = rp.ResidentServerSpec("protenix2", "af3am-protenix2", "a" * 64, "0", 0, True)

    keys = {
        base.pool_key(),
        diff_family.pool_key(),
        diff_bundle.pool_key(),
        diff_digest.pool_key(),
        diff_gpu.pool_key(),
        diff_slot.pool_key(),
        diff_fp8.pool_key(),
    }
    assert len(keys) == 7

    # Multi-GPU rejected cleanly
    with pytest.raises(ValueError, match="single-GPU"):
        rp.ResidentServerSpec("protenix2", "af3am-protenix2", "a" * 64, "0,1")

    # Multi-GPU jobs never qualify for resident --serve
    mgpu_job = {"id": "j-mgpu", "model_id": "protenix", "params": {"protenix_gpu_count": 2}, "assigned_gpus": [0, 1]}
    assert rp.extract_job_resident_model_spec(mgpu_job) is None

    # PyTorch opt-out never qualifies
    pt_job = {"id": "j-pt", "model_id": "protenix", "params": {"runtime_backend": "pytorch"}}
    assert rp.extract_job_resident_model_spec(pt_job) is None


# ---------------------------------------------------------------------------
# 2. Pure queue-aware retention & eviction planning
# ---------------------------------------------------------------------------

def test_queue_aware_retention_and_eviction_planning() -> None:
    t1 = "vast-1"
    spec_px = rp.ResidentServerSpec("protenix2", "af3am-protenix2", "digest1", "0")
    spec_bz = rp.ResidentServerSpec("boltz2", "af3am-boltz2", "digest1", "0")

    job_px_1 = {"id": "px-1", "model_id": "protenix", "params": {}, "execution_target_id": t1, "queue_status": "queued", "status": "queued", "paused": False}
    job_px_2 = {"id": "px-2", "model_id": "protenix", "params": {}, "execution_target_id": t1, "queue_status": "queued", "status": "queued", "paused": False}
    job_px_pool = {"id": "px-pool", "model_id": "protenix", "params": {}, "execution_target_id": "pool:any_remote", "queue_status": "queued", "status": "queued", "paused": False}
    job_px_paused = {"id": "px-paused", "model_id": "protenix", "params": {}, "execution_target_id": t1, "queue_status": "queued", "status": "queued", "paused": True}
    job_bz_1 = {"id": "bz-1", "model_id": "boltz2", "params": {}, "execution_target_id": t1, "queue_status": "queued", "status": "queued", "paused": False}
    job_rfa = {"id": "rfa-1", "model_id": "rfantibody", "params": {}, "execution_target_id": t1, "queue_status": "queued", "status": "queued", "paused": False}

    # Same-model job queued -> True (also works via orchestrator re-export)
    assert rp.should_retain_resident_model(t1, spec_px, [job_px_1, job_px_2], exclude_job_id="px-1") is True
    assert go.should_retain_resident_model(t1, ("protenix2", "af3am-protenix2"), [job_px_pool]) is True
    # Paused job does not count
    assert rp.should_retain_resident_model(t1, spec_px, [job_px_paused]) is False
    # Only a different model queued -> False
    assert rp.should_retain_resident_model(t1, spec_px, [job_bz_1, job_rfa]) is False
    # Empty queue -> False
    assert rp.should_retain_resident_model(t1, spec_px, []) is False

    # Case A: Lone job (nothing behind it, no running server) -> do NOT start resident daemon
    p_lone = rp.plan_resident_pool_action(
        target_id=t1, gpu_id="0", incoming_job=job_px_1, queued_jobs=[job_px_1], active_servers=[], container_digest="digest1"
    )
    assert p_lone["action"] == "none"
    assert p_lone["use_resident"] is False

    # Case B: First job of burst (another Protenix2 job right behind it) -> ensure resident server
    p_burst = rp.plan_resident_pool_action(
        target_id=t1, gpu_id="0", incoming_job=job_px_1, queued_jobs=[job_px_1, job_px_2], active_servers=[], container_digest="digest1"
    )
    assert p_burst["action"] == "ensure"
    assert p_burst["use_resident"] is True
    assert p_burst["desired_spec"] == spec_px

    active_px = [{
        "pool_key": spec_px.pool_key(),
        "spec": spec_px.to_dict(),
        "alive": True,
        "active_jobs": 0,
        "last_activity_epoch": 1000.0,
        "lease_expires_at": 1045.0,
        "idle_ttl_seconds": 45.0,
    }]

    # Case C: Last job of burst -> REUSES already-loaded matching server!
    p_last = rp.plan_resident_pool_action(
        target_id=t1, gpu_id="0", incoming_job=job_px_2, queued_jobs=[], active_servers=active_px, container_digest="digest1"
    )
    assert p_last["action"] == "reuse"
    assert p_last["use_resident"] is True
    assert p_last["evict_pool_keys"] == []

    # Case D: Different CF model (Boltz2) incoming -> evicts Protenix2 immediately!
    p_switch = rp.plan_resident_pool_action(
        target_id=t1, gpu_id="0", incoming_job=job_bz_1, queued_jobs=[job_bz_1], active_servers=active_px, container_digest="digest1"
    )
    assert p_switch["action"] == "evict"
    assert p_switch["evict_pool_keys"] == [spec_px.pool_key()]
    assert p_switch["evict_reason"] == "model_switch"

    # Case E: Non-CF model (RFantibody) incoming -> evicts Protenix2 immediately!
    p_noncf = rp.plan_resident_pool_action(
        target_id=t1, gpu_id="0", incoming_job=job_rfa, queued_jobs=[], active_servers=active_px, container_digest="digest1"
    )
    assert p_noncf["action"] == "evict"
    assert p_noncf["evict_pool_keys"] == [spec_px.pool_key()]
    assert p_noncf["evict_reason"] == "different_model_needs_gpu"

    # Case F: Idle sweep within grace period -> keep; past grace period -> evict; different model queued -> evict immediately!
    p_grace = rp.plan_resident_pool_action(
        target_id=t1, gpu_id="0", incoming_job=None, queued_jobs=[], active_servers=active_px, now_epoch=1020.0
    )
    assert p_grace["action"] == "keep"

    p_expired = rp.plan_resident_pool_action(
        target_id=t1, gpu_id="0", incoming_job=None, queued_jobs=[], active_servers=active_px, now_epoch=1050.0
    )
    assert p_expired["action"] == "evict"
    assert p_expired["evict_pool_keys"] == [spec_px.pool_key()]
    assert p_expired["evict_reason"] == "idle_grace_expired"

    p_other_queued = rp.plan_resident_pool_action(
        target_id=t1, gpu_id="0", incoming_job=None, queued_jobs=[job_bz_1], active_servers=active_px, now_epoch=1005.0
    )
    assert p_other_queued["action"] == "evict"
    assert p_other_queued["evict_reason"] == "different_model_queued"
    assert spec_bz.pool_key() != spec_px.pool_key()


# ---------------------------------------------------------------------------
# 3. End-to-end multi-job Protenix2 client reuse (2 single-item + 1 batch = 1 cold load!)
# ---------------------------------------------------------------------------

def test_multi_job_resident_protenix_shares_one_server_and_evicts_cleanly(tmp_path: Path) -> None:
    weights_dir, ccd = _prepare_af3_weights(tmp_path, "protenix2")
    trace = tmp_path / "trace.jsonl"
    feat_bin, cf_bin = _make_mock_af3_toolchain(tmp_path, tag="px_res", trace_file=trace)

    pool_root = tmp_path / "resident-serve"
    spec = rp.ResidentServerSpec(
        family="protenix2",
        weights_bundle_id="af3am-protenix2",
        container_digest="mock",
        gpu_id="0",
    )

    state = rp.ensure_resident_server(
        pool_root,
        spec,
        [sys.executable, str(cf_bin), "-", "--family=protenix2", "--bundle=/cf_weights/af3am-protenix2"],
        startup_timeout=15.0,
        idle_ttl_seconds=60.0,
        start_watchdog=False,
    )
    assert state["reused"] is False
    server_pid = state["pid"]
    spool_dir = Path(state["spool_dir"])
    assert rp.is_process_alive(server_pid, state["start_ticks"])

    # Second ensure reuses the exact same daemon (0 restarts)
    state2 = rp.ensure_resident_server(
        pool_root,
        spec,
        [sys.executable, str(cf_bin), "-"],
        startup_timeout=15.0,
        idle_ttl_seconds=60.0,
        start_watchdog=False,
    )
    assert state2["reused"] is True
    assert state2["pid"] == server_pid

    child_env = os.environ.copy()
    child_env[rp.ENV_RESIDENT_ENABLED] = "1"
    child_env[rp.ENV_RESIDENT_DIR] = str(spool_dir)

    try:
        # Job 1: single-item Protenix2 complex (N=1)
        j1_in = tmp_path / "j1_in.json"
        j1_in.write_text(json.dumps([{"name": "complex_A", "modelSeeds": [42], "sequences": [{"proteinChain": {"sequence": "ACDEFGH", "count": 1}}]}]))
        j1_out = tmp_path / "j1_out"
        j1_manifest = tmp_path / "j1_manifest.json"
        subprocess.run(
            [
                sys.executable, str(SCRIPTS_DIR / "run_cf_protenix_adapter.py"),
                "--input", str(j1_in), "--out-dir", str(j1_out), "--work-dir", str(tmp_path / "j1_work"),
                "--cf-weights-dir", str(weights_dir), "--ccd", str(ccd),
                "--sample", "1", "--step", "10", "--cycle", "2",
                "--af3-featurise-bin", str(feat_bin), "--cf-af3-bin", str(cf_bin),
                "--manifest-out", str(j1_manifest),
            ],
            check=True,
            env=child_env,
        )
        assert (j1_out / "complex_A" / "seed_42" / "predictions" / "complex_A.cif").is_file()
        assert json.loads(j1_manifest.read_text())["family"] == "protenix2"

        # Job 2: second single-item Protenix2 complex (N=1, completely separate dirs!)
        j2_in = tmp_path / "j2_in.json"
        j2_in.write_text(json.dumps([{"name": "complex_B", "modelSeeds": [42], "sequences": [{"proteinChain": {"sequence": "MKLMNOP", "count": 1}}]}]))
        j2_out = tmp_path / "j2_out"
        subprocess.run(
            [
                sys.executable, str(SCRIPTS_DIR / "run_cf_protenix_adapter.py"),
                "--input", str(j2_in), "--out-dir", str(j2_out), "--work-dir", str(tmp_path / "j2_work"),
                "--cf-weights-dir", str(weights_dir), "--ccd", str(ccd),
                "--sample", "1", "--step", "10", "--cycle", "2",
                "--af3-featurise-bin", str(feat_bin), "--cf-af3-bin", str(cf_bin),
            ],
            check=True,
            env=child_env,
        )
        assert (j2_out / "complex_B" / "seed_42" / "predictions" / "complex_B.cif").is_file()

        # Job 3: multi-item Protenix2 batch (N=2) ALSO reuses the same warm server!
        j3_in = tmp_path / "j3_in.json"
        j3_in.write_text(json.dumps([
            {"name": "batch_C", "modelSeeds": [42], "sequences": [{"proteinChain": {"sequence": "ACDEFGH", "count": 1}}]},
            {"name": "batch_D", "modelSeeds": [42], "sequences": [{"proteinChain": {"sequence": "QWERTYI", "count": 1}}]},
        ]))
        j3_out = tmp_path / "j3_out"
        subprocess.run(
            [
                sys.executable, str(SCRIPTS_DIR / "run_cf_protenix_adapter.py"),
                "--input", str(j3_in), "--out-dir", str(j3_out), "--work-dir", str(tmp_path / "j3_work"),
                "--cf-weights-dir", str(weights_dir), "--ccd", str(ccd),
                "--sample", "1", "--step", "10", "--cycle", "2",
                "--af3-featurise-bin", str(feat_bin), "--cf-af3-bin", str(cf_bin),
            ],
            check=True,
            env=child_env,
        )
        assert (j3_out / "batch_C" / "seed_42" / "predictions" / "batch_C.cif").is_file()
        assert (j3_out / "batch_D" / "seed_42" / "predictions" / "batch_D.cif").is_file()

        # Verify: 1 server start total, 0 direct launches, 4 served jobs on SAME PID, 0 quits yet!
        events = _read_trace(trace)
        assert sum(1 for e in events if e["event"] == "cf_af3_serve_start") == 1
        assert sum(1 for e in events if e["event"] == "cf_af3_direct") == 0
        assert sum(1 for e in events if e["event"] == "cf_af3_serve_quit") == 0
        served_jobs = [e for e in events if e["event"] == "cf_af3_serve_job"]
        assert len(served_jobs) == 4
        assert {e["pid"] for e in served_jobs} == {server_pid}
        assert {e["name"] for e in served_jobs} == {"complex_A", "complex_B", "batch_C", "batch_D"}
        # Per-job spool staging cleaned up completely
        assert list((spool_dir / "jobs").iterdir()) == []
        assert rp.is_process_alive(server_pid, state["start_ticks"])
    finally:
        ev = rp.evict_server(pool_root, spec.pool_key(), reason="test_done")

    # R16: quit was sent cleanly and server process is completely dead!
    assert ev["evicted"] is True
    assert ev["was_alive"] is True
    assert ev["graceful"] is True
    assert not rp.is_process_alive(server_pid, state["start_ticks"])
    events_after = _read_trace(trace)
    assert sum(1 for e in events_after if e["event"] == "cf_af3_serve_quit") == 1
    assert rp.list_servers(pool_root) == []


# ---------------------------------------------------------------------------
# 4. Boltz2 & ESMFold2 single-item resident attachment + mismatch isolation
# ---------------------------------------------------------------------------

def test_boltz2_and_ef2_single_item_resident_and_mismatch_isolation(tmp_path: Path) -> None:
    # Boltz2 single YAML attaches when matching, falls back to direct when mismatched (protenix2 server)
    w_bz, ccd = _prepare_af3_weights(tmp_path / "bz", "boltz2")
    bz_trace = tmp_path / "bz_trace.jsonl"
    bz_feat, bz_cf = _make_mock_af3_toolchain(tmp_path, tag="bz_res", trace_file=bz_trace)
    pool_root = tmp_path / "pool_bz"
    bz_spec = rp.ResidentServerSpec("boltz2", "af3am-boltz2", "mock", "0")
    st_bz = rp.ensure_resident_server(
        pool_root,
        bz_spec,
        [sys.executable, str(bz_cf), "-", "--family=boltz2"],
        startup_timeout=15.0,
        start_watchdog=False,
    )
    yaml_path = tmp_path / "single_bz.yaml"
    yaml_path.write_text(
        "version: 1\nsequences:\n  - protein:\n      id: A\n      sequence: ACDEFGH\n      msa: empty\n",
        encoding="utf-8",
    )
    try:
        env = os.environ.copy()
        env[rp.ENV_RESIDENT_DIR] = st_bz["spool_dir"]
        env[rp.ENV_RESIDENT_ENABLED] = "1"
        out_bz = tmp_path / "bz_out"
        subprocess.run(
            [
                sys.executable, str(SCRIPTS_DIR / "run_cf_boltz2_adapter.py"),
                "--yaml", str(yaml_path), "--output-dir", str(out_bz),
                "--output-format", "pdb", "--recycling-steps", "1", "--sampling-steps", "5", "--diffusion-samples", "1",
                "--bundle", str(w_bz / "af3am-boltz2"), "--ccd", str(ccd),
                "--af3-featurise-bin", str(bz_feat), "--cf-af3-bin", str(bz_cf),
            ],
            check=True,
            env=env,
        )
        assert (out_bz / "single_bz" / "single_bz_model_0.pdb").is_file()
        ev = _read_trace(bz_trace)
        assert sum(1 for e in ev if e["event"] == "cf_af3_serve_job") == 1
        assert sum(1 for e in ev if e["event"] == "cf_af3_direct") == 0

        # Mismatched client: Protenix2 pointed at Boltz2 resident server -> MUST NOT attach; falls back to direct!
        w_px, ccd_px = _prepare_af3_weights(tmp_path / "px", "protenix2")
        px_in = tmp_path / "px_mismatch.json"
        px_in.write_text(json.dumps([{"name": "px_m", "modelSeeds": [42], "sequences": [{"proteinChain": {"sequence": "ACDEFGH", "count": 1}}]}]))
        subprocess.run(
            [
                sys.executable, str(SCRIPTS_DIR / "run_cf_protenix_adapter.py"),
                "--input", str(px_in), "--out-dir", str(tmp_path / "px_m_out"), "--work-dir", str(tmp_path / "px_m_work"),
                "--cf-weights-dir", str(w_px), "--ccd", str(ccd_px),
                "--sample", "1", "--step", "5", "--cycle", "1",
                "--af3-featurise-bin", str(bz_feat), "--cf-af3-bin", str(bz_cf),
            ],
            check=True,
            env=env,
        )
        ev2 = _read_trace(bz_trace)
        assert sum(1 for e in ev2 if e["event"] == "cf_af3_direct") == 1
    finally:
        rp.evict_all(pool_root)

    # ESMFold2 single sample attaches to matching ef2 resident server, refuses mismatched variant
    w_ef2, ccd_ef2 = _prepare_ef2_weights(tmp_path / "ef2")
    ef2_trace = tmp_path / "ef2_trace.jsonl"
    ef2_feat, ef2_cf = _make_mock_ef2_toolchain(tmp_path, tag="ef2_res", trace_file=ef2_trace)
    pool_ef2 = tmp_path / "pool_ef2"
    ef2_spec = rp.ResidentServerSpec("ef2", "af3am-esmfold2_1_fast+af3am-esmc", "mock", "0", no_fp8=False)
    st_ef2 = rp.ensure_resident_server(
        pool_ef2,
        ef2_spec,
        [sys.executable, str(ef2_cf), "-"],
        startup_timeout=15.0,
        start_watchdog=False,
    )
    try:
        env = os.environ.copy()
        env[rp.ENV_RESIDENT_DIR] = st_ef2["spool_dir"]
        env[rp.ENV_RESIDENT_ENABLED] = "1"
        ef2_out = tmp_path / "ef2_out"
        subprocess.run(
            [
                sys.executable, str(SCRIPTS_DIR / "run_cf_esmfold2_adapter.py"),
                "--sequence", "ACDEFGHIKLM", "--sequence-name", "ef2_one",
                "--output-dir", str(ef2_out), "--num-diffusion-samples", "1",
                "--num-sampling-steps", "5", "--num-loops", "1",
                "--weights-dir", str(w_ef2), "--ccd", str(ccd_ef2),
                "--ef2-featurise-bin", str(ef2_feat), "--cf-ef2-bin", str(ef2_cf),
            ],
            check=True,
            env=env,
        )
        ev_ef2 = _read_trace(ef2_trace)
        assert sum(1 for e in ev_ef2 if e["event"] == "cf_ef2_serve_start") == 1
        assert sum(1 for e in ev_ef2 if e["event"] == "cf_ef2_serve_job") == 1
        assert sum(1 for e in ev_ef2 if e["event"] == "cf_ef2_direct") == 0

        # Mismatched variant (--model-variant full) must NOT attach to fast server -> falls back to direct!
        subprocess.run(
            [
                sys.executable, str(SCRIPTS_DIR / "run_cf_esmfold2_adapter.py"),
                "--sequence", "ACDEFGHIKLM", "--sequence-name", "ef2_full",
                "--model-variant", "full",
                "--output-dir", str(tmp_path / "ef2_out_full"), "--num-diffusion-samples", "1",
                "--num-sampling-steps", "5", "--num-loops", "1",
                "--weights-dir", str(w_ef2), "--ccd", str(ccd_ef2),
                "--ef2-featurise-bin", str(ef2_feat), "--cf-ef2-bin", str(ef2_cf),
            ],
            check=True,
            env=env,
        )
        ev_ef2_after = _read_trace(ef2_trace)
        assert sum(1 for e in ev_ef2_after if e["event"] == "cf_ef2_serve_job") == 1
        assert sum(1 for e in ev_ef2_after if e["event"] == "cf_ef2_direct") == 1
    finally:
        rp.evict_all(pool_ef2)


# ---------------------------------------------------------------------------
# 5. Graceful fallback when resident server dies, is missing, or disabled
# ---------------------------------------------------------------------------

def test_graceful_fallback_on_dead_missing_disabled_and_midbatch_crash(tmp_path: Path) -> None:
    weights_dir, ccd = _prepare_af3_weights(tmp_path, "protenix2")
    trace = tmp_path / "fb_trace.jsonl"
    feat_bin, cf_bin = _make_mock_af3_toolchain(tmp_path, tag="fb", trace_file=trace)

    # (A) Missing BMS_RESIDENT_SERVE_DIR -> clean fallback to direct execution
    one_in = tmp_path / "one.json"
    one_in.write_text(json.dumps([{"name": "fb_missing", "modelSeeds": [42], "sequences": [{"proteinChain": {"sequence": "ACDEFG", "count": 1}}]}]))
    env_missing = os.environ.copy()
    env_missing[rp.ENV_RESIDENT_DIR] = str(tmp_path / "nonexistent" / "spool")
    subprocess.run(
        [
            sys.executable, str(SCRIPTS_DIR / "run_cf_protenix_adapter.py"),
            "--input", str(one_in), "--out-dir", str(tmp_path / "out_missing"), "--work-dir", str(tmp_path / "work_missing"),
            "--cf-weights-dir", str(weights_dir), "--ccd", str(ccd),
            "--sample", "1", "--step", "5", "--cycle", "1",
            "--af3-featurise-bin", str(feat_bin), "--cf-af3-bin", str(cf_bin),
        ],
        check=True,
        env=env_missing,
    )
    assert (tmp_path / "out_missing" / "fb_missing" / "seed_42" / "predictions" / "fb_missing.cif").is_file()

    # (B) Resident server killed (SIGKILL) -> clean fallback to direct execution
    pool_root = tmp_path / "pool_dead"
    spec = rp.ResidentServerSpec("protenix2", "af3am-protenix2", "mock", "0")
    st = rp.ensure_resident_server(
        pool_root, spec, [sys.executable, str(cf_bin), "-"], startup_timeout=15.0, start_watchdog=False
    )
    os.kill(st["pid"], signal.SIGKILL)
    deadline = time.monotonic() + 3.0
    while rp.is_process_alive(st["pid"], st["start_ticks"]) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not rp.is_process_alive(st["pid"], st["start_ticks"])

    env_dead = os.environ.copy()
    env_dead[rp.ENV_RESIDENT_DIR] = st["spool_dir"]
    subprocess.run(
        [
            sys.executable, str(SCRIPTS_DIR / "run_cf_protenix_adapter.py"),
            "--input", str(one_in), "--out-dir", str(tmp_path / "out_dead"), "--work-dir", str(tmp_path / "work_dead"),
            "--cf-weights-dir", str(weights_dir), "--ccd", str(ccd),
            "--sample", "1", "--step", "5", "--cycle", "1",
            "--af3-featurise-bin", str(feat_bin), "--cf-af3-bin", str(cf_bin),
        ],
        check=True,
        env=env_dead,
    )
    assert (tmp_path / "out_dead" / "fb_missing" / "seed_42" / "predictions" / "fb_missing.cif").is_file()

    # (C) BMS_RESIDENT_SERVE_ENABLED=0 bypasses even a live resident server
    st_live = rp.ensure_resident_server(
        pool_root, spec, [sys.executable, str(cf_bin), "-"], startup_timeout=15.0, start_watchdog=False
    )
    try:
        env_off = os.environ.copy()
        env_off[rp.ENV_RESIDENT_DIR] = st_live["spool_dir"]
        env_off[rp.ENV_RESIDENT_ENABLED] = "0"
        before_served = sum(1 for e in _read_trace(trace) if e["event"] == "cf_af3_serve_job")
        subprocess.run(
            [
                sys.executable, str(SCRIPTS_DIR / "run_cf_protenix_adapter.py"),
                "--input", str(one_in), "--out-dir", str(tmp_path / "out_off"), "--work-dir", str(tmp_path / "work_off"),
                "--cf-weights-dir", str(weights_dir), "--ccd", str(ccd),
                "--sample", "1", "--step", "5", "--cycle", "1",
                "--af3-featurise-bin", str(feat_bin), "--cf-af3-bin", str(cf_bin),
            ],
            check=True,
            env=env_off,
        )
        after_served = sum(1 for e in _read_trace(trace) if e["event"] == "cf_af3_serve_job")
        assert after_served == before_served

        # (D) Mid-batch resident server death -> seamless fallback to local ServeBatchServer for remaining items!
        mid_env = os.environ.copy()
        mid_env[rp.ENV_RESIDENT_DIR] = st_live["spool_dir"]
        mid_env[rp.ENV_RESIDENT_ENABLED] = "1"
        items = ["item_0", "item_1", "item_2"]

        def _feat(name: str) -> sb.PreparedServeJob:
            fdir = tmp_path / "mid_feat" / name
            fdir.mkdir(parents=True, exist_ok=True)
            (fdir / "feat_meta.json").write_text(json.dumps({"name": name, "family": "protenix2"}))
            out_cif = tmp_path / "mid_out" / name / f"{name}.cif"
            return sb.PreparedServeJob(
                featurised_dir=fdir,
                flags=["--samples=1", "--seeds=42", f"--out={out_cif}"],
                cleanup_dirs=[],
                context=(name, out_cif),
            )

        def _fin(name: str, prep: sb.PreparedServeJob, rc: int, _log: str) -> str:
            assert rc == 0
            _, out_cif = prep.context
            assert out_cif.is_file()
            if name == "item_0":
                # Kill resident server right after item_0 completes!
                os.kill(st_live["pid"], signal.SIGKILL)
                dl = time.monotonic() + 3.0
                while rp.is_process_alive(st_live["pid"], st_live["start_ticks"]) and time.monotonic() < dl:
                    time.sleep(0.01)
            return name

        res_info: dict[str, Any] = {}
        out_items = sb.run_pipelined_batch(
            [sys.executable, str(cf_bin), "-"],
            items,
            _feat,
            _fin,
            serve_dir=tmp_path / "local_fallback_serve",
            prefetch=0,
            env=mid_env,
            resident_family="protenix2",
            resident_bundle_id="af3am-protenix2",
            resident_no_fp8=False,
            resident_used_out=res_info,
        )
        assert out_items == ["item_0", "item_1", "item_2"]
        assert res_info["fallback"] is True
    finally:
        rp.evict_all(pool_root)


# ---------------------------------------------------------------------------
# 6. Detached idle watchdog auto-eviction & GPU-scoped incompatible eviction
# ---------------------------------------------------------------------------

def test_watchdog_idle_auto_eviction_and_incompatible_gpu_eviction(tmp_path: Path) -> None:
    trace = tmp_path / "wd_trace.jsonl"
    _, cf_bin = _make_mock_af3_toolchain(tmp_path, tag="wd", trace_file=trace)
    pool_root = tmp_path / "pool_wd"

    # Start server with short idle TTL + fast watchdog poll -> auto-evicts cleanly!
    spec_wd = rp.ResidentServerSpec("protenix2", "af3am-protenix2", "mock", "0")
    st_wd = rp.ensure_resident_server(
        pool_root,
        spec_wd,
        [sys.executable, str(cf_bin), "-"],
        startup_timeout=15.0,
        idle_ttl_seconds=1.0,
        start_watchdog=True,
        watchdog_poll_interval=0.2,
    )
    pid_wd = st_wd["pid"]
    ticks_wd = st_wd["start_ticks"]
    assert rp.is_process_alive(pid_wd, ticks_wd)

    deadline = time.monotonic() + 8.0
    while (rp.is_process_alive(pid_wd, ticks_wd) or rp.list_servers(pool_root)) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not rp.is_process_alive(pid_wd, ticks_wd), "Detached watchdog failed to auto-evict idle server"
    assert rp.list_servers(pool_root) == []

    # GPU-scoped incompatible eviction: evicts GPU 0 Protenix2 when Boltz2 arrives on GPU 0,
    # while leaving GPU 1 Protenix2 untouched!
    spec_g0_px = rp.ResidentServerSpec("protenix2", "af3am-protenix2", "mock", "0")
    spec_g1_px = rp.ResidentServerSpec("protenix2", "af3am-protenix2", "mock", "1")
    spec_g0_bz = rp.ResidentServerSpec("boltz2", "af3am-boltz2", "mock", "0")
    st_g0 = rp.ensure_resident_server(pool_root, spec_g0_px, [sys.executable, str(cf_bin), "-"], start_watchdog=False)
    st_g1 = rp.ensure_resident_server(pool_root, spec_g1_px, [sys.executable, str(cf_bin), "-"], start_watchdog=False)
    try:
        evicted = rp.evict_incompatible(pool_root, spec_g0_bz, gpu_id="0", reason="model_switch")
        assert len(evicted) == 1
        assert evicted[0]["pool_key"] == spec_g0_px.pool_key()
        assert not rp.is_process_alive(st_g0["pid"], st_g0["start_ticks"])
        assert rp.is_process_alive(st_g1["pid"], st_g1["start_ticks"])
    finally:
        rp.evict_all(pool_root)
    assert not rp.is_process_alive(st_g1["pid"], st_g1["start_ticks"])


# ---------------------------------------------------------------------------
# 7. bms_remote_worker.py resident-serve CLI subcommands (ensure/status/evict)
# ---------------------------------------------------------------------------

def test_remote_worker_resident_serve_cli_lifecycle(tmp_path: Path) -> None:
    trace = tmp_path / "rw_trace.jsonl"
    _, cf_bin = _make_mock_af3_toolchain(tmp_path, tag="rw", trace_file=trace)
    remote_root = tmp_path / "remote_root"
    worker_py = TOOLS_DIR / "bms_remote_worker.py"

    def _run_worker(*args: str) -> dict[str, Any]:
        proc = subprocess.run(
            [sys.executable, "-B", str(worker_py), *args],
            check=True,
            capture_output=True,
            text=True,
        )
        return json.loads(proc.stdout.strip().splitlines()[-1])

    # Ensure starts a live server
    ens1 = _run_worker(
        "resident-serve-ensure",
        "--remote-root", str(remote_root),
        "--source-root", str(REPO_ROOT),
        "--family", "protenix2",
        "--weights-bundle-id", "af3am-protenix2",
        "--container-digest", "d" * 64,
        "--gpu-id", "0",
        "--no-watchdog",
        "--server-cmd-json", json.dumps([sys.executable, str(cf_bin), "-"]),
    )
    assert ens1["reused"] is False
    pid = ens1["pid"]

    try:
        # Second ensure reuses same PID
        ens2 = _run_worker(
            "resident-serve-ensure",
            "--remote-root", str(remote_root),
            "--source-root", str(REPO_ROOT),
            "--family", "protenix2",
            "--weights-bundle-id", "af3am-protenix2",
            "--container-digest", "d" * 64,
            "--gpu-id", "0",
            "--no-watchdog",
            "--server-cmd-json", json.dumps([sys.executable, str(cf_bin), "-"]),
        )
        assert ens2["reused"] is True
        assert ens2["pid"] == pid

        # Status lists the live server
        st = _run_worker("resident-serve-status", "--remote-root", str(remote_root), "--source-root", str(REPO_ROOT))
        assert len(st["servers"]) == 1
        assert st["servers"][0]["alive"] is True
        assert st["servers"][0]["pid"] == pid
    finally:
        # Evict stops it cleanly
        ev = _run_worker(
            "resident-serve-evict",
            "--remote-root", str(remote_root),
            "--source-root", str(REPO_ROOT),
            "--all",
            "--reason", "test_cleanup",
        )
    assert len(ev["evicted"]) == 1
    assert ev["evicted"][0]["evicted"] is True
    assert not rp.is_process_alive(pid, ens1["start_ticks"])
    st_after = _run_worker("resident-serve-status", "--remote-root", str(remote_root), "--source-root", str(REPO_ROOT))
    assert st_after["servers"] == []


# ---------------------------------------------------------------------------
# 8. Container-path mapping, bundle envWhitelist augmentation, executor & orchestrator hooks
# ---------------------------------------------------------------------------

def test_bundle_whitelist_and_executor_orchestrator_hooks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # (A) bundle._augment_resident_serve_resource_config adds resident env vars cleanly
    sample_cfg = "process {\n}\napptainer.envWhitelist = 'BMS_COMPONENT_CONTEXT,BMS_ASSIGNED_GPU_IDS'\n"
    aug = remote_bundle._augment_resident_serve_resource_config(sample_cfg)
    assert "BMS_RESIDENT_SERVE_DIR" in aug
    assert "BMS_RESIDENT_SERVE_POOL_KEY" in aug
    # Idempotent
    assert remote_bundle._augment_resident_serve_resource_config(aug) == aug

    # (B) Executor remote tracking + eviction on target deactivation
    remote_executor.clear_tracked_remote_resident_pools()
    remote_calls: list[list[str]] = []

    async def fake_run_remote(conn, argv, timeout=60):
        remote_calls.append(list(argv))
        if "resident-serve-ensure" in argv:
            return SimpleNamespace(
                stdout=json.dumps({
                    "pool_key": "protenix2__gpu0__s0__1234567890abcdef",
                    "spool_dir": "/remote/resident-serve/protenix2__gpu0__s0__1234567890abcdef/spool",
                    "pool_root": "/remote/resident-serve",
                    "pid": 99999,
                    "reused": False,
                    "spec": {
                        "family": "protenix2",
                        "weights_bundle_id": "af3am-protenix2",
                        "container_digest": "c" * 64,
                        "gpu_id": "0",
                        "slot_index": 0,
                        "no_fp8": False,
                    },
                })
            )
        if "resident-serve-evict" in argv:
            return SimpleNamespace(
                stdout=json.dumps({
                    "pool_root": "/remote/resident-serve",
                    "evicted": [{"evicted": True, "pool_key": "protenix2__gpu0__s0__1234567890abcdef"}],
                })
            )
        return SimpleNamespace(stdout="{}")

    monkeypatch.setattr(remote_executor, "run_remote", fake_run_remote)
    fake_target = SimpleNamespace(
        id="target-res-1",
        active=False,
        state="inactive",
        host="10.0.0.2",
        port=22,
        username="ubuntu",
        remote_root="/remote",
        host_key_sha256="a" * 64,
        capabilities={},
        provider_metadata={},
    )
    fake_conn = SimpleNamespace(remote_root="/remote", runtime_binding=None)

    async def _exercise_executor() -> None:
        ens = await remote_executor.ensure_remote_resident_server(
            fake_conn,
            fake_target,
            spec_dict={
                "family": "protenix2",
                "weights_bundle_id": "af3am-protenix2",
                "container_digest": "c" * 64,
                "gpu_id": "0",
                "slot_index": 0,
                "no_fp8": False,
            },
            container_image="/remote/containers/colabfold_cuda.sif",
            weights_root="/remote/weights/colabfold_cuda",
            source_root="/remote/source",
        )
        assert ens is not None
        assert ("target-res-1", "0") in remote_executor.get_tracked_remote_resident_pools()

        # Target deactivation sweep evicts it immediately!
        class _FakeExecResult:
            def mappings(self):
                return self

            def all(self):
                return []

        class _FakeSession:
            async def execute(self, *_a, **_kw):
                return _FakeExecResult()

            async def get(self, _cls, tid):
                return fake_target if tid == "target-res-1" else None

            async def commit(self):
                return None

        monkeypatch.setattr(remote_executor.RemoteConnection, "from_target", classmethod(lambda cls, t: fake_conn))
        evicted_cnt = await remote_executor.sweep_remote_resident_pools(_FakeSession(), queued_jobs=[])
        assert evicted_cnt == 1
        assert remote_executor.get_tracked_remote_resident_pools() == {}
        assert any("resident-serve-evict" in c and "target_deactivated" in c for c in remote_calls)

    asyncio.run(_exercise_executor())

    # (C) Orchestrator stop() cleanly evicts all local resident servers (R16)
    trace = tmp_path / "orch_trace.jsonl"
    _, cf_bin = _make_mock_af3_toolchain(tmp_path, tag="orch", trace_file=trace)
    local_pool = tmp_path / "orch_local_pool"
    monkeypatch.setenv(rp.ENV_RESIDENT_POOL_ROOT, str(local_pool))
    local_spec = rp.ResidentServerSpec("protenix2", "af3am-protenix2", "mock", "0")
    st_loc = rp.ensure_resident_server(
        local_pool, local_spec, [sys.executable, str(cf_bin), "-"], start_watchdog=False
    )
    assert rp.is_process_alive(st_loc["pid"], st_loc["start_ticks"])
    orch = go.GPUOrchestrator(None, lambda: [], AsyncMock())
    asyncio.run(orch.stop())
    assert not rp.is_process_alive(st_loc["pid"], st_loc["start_ticks"])
    assert rp.list_servers(local_pool) == []


def test_pool_root_gpu_discovery_and_worker_standalone_fallback(tmp_path: Path) -> None:
    """Verify multi-GPU pool-root auto-discovery isolation and standalone worker fallback eviction."""
    trace = tmp_path / "disc_trace.jsonl"
    _, cf_bin = _make_mock_af3_toolchain(tmp_path, tag="disc", trace_file=trace)
    pool_root = tmp_path / "pool_disc"

    spec_g0 = rp.ResidentServerSpec("protenix2", "af3am-protenix2", "mock", "0")
    spec_g1 = rp.ResidentServerSpec("boltz2", "af3am-boltz2", "mock", "1")
    st0 = rp.ensure_resident_server(pool_root, spec_g0, [sys.executable, str(cf_bin), "-"], start_watchdog=False)
    st1 = rp.ensure_resident_server(pool_root, spec_g1, [sys.executable, str(cf_bin), "-"], start_watchdog=False)

    try:
        # Pool discovery matches ONLY the GPU assigned via CUDA_VISIBLE_DEVICES
        c0 = rp.resolve_resident_serve_client(
            family="protenix2",
            weights_bundle_id="af3am-protenix2",
            env={rp.ENV_RESIDENT_POOL_ROOT: str(pool_root), "CUDA_VISIBLE_DEVICES": "0"},
        )
        assert c0 is not None and c0.pool_key == spec_g0.pool_key()

        # Asking for protenix2 on GPU 1 (which holds boltz2) returns None cleanly
        c_wrong_gpu = rp.resolve_resident_serve_client(
            family="protenix2",
            weights_bundle_id="af3am-protenix2",
            env={rp.ENV_RESIDENT_POOL_ROOT: str(pool_root), "CUDA_VISIBLE_DEVICES": "1"},
        )
        assert c_wrong_gpu is None

        # Multi-GPU CUDA_VISIBLE_DEVICES="0,1" NEVER attaches to a single-GPU resident server
        c_mgpu = rp.resolve_resident_serve_client(
            family="protenix2",
            weights_bundle_id="af3am-protenix2",
            env={rp.ENV_RESIDENT_POOL_ROOT: str(pool_root), "CUDA_VISIBLE_DEVICES": "0,1"},
        )
        assert c_mgpu is None

        # Standalone bms_remote_worker fallback (without cf_resident_pool module) still inspects & evicts cleanly!
        import importlib.util
        wspec = importlib.util.spec_from_file_location("_test_bms_rw", str(TOOLS_DIR / "bms_remote_worker.py"))
        assert wspec is not None and wspec.loader is not None
        wmod = importlib.util.module_from_spec(wspec)
        sys.modules[wspec.name] = wmod
        wspec.loader.exec_module(wmod)

        fb_rows = wmod._fallback_list_resident_servers(pool_root)
        assert len(fb_rows) == 2
        assert all(r["alive"] for r in fb_rows)

        ev0 = wmod._fallback_evict_one_server(pool_root, spec_g0.pool_key(), reason="fallback_test")
        assert ev0["evicted"] is True and ev0["graceful"] is True
        assert not rp.is_process_alive(st0["pid"], st0["start_ticks"])
        assert rp.is_process_alive(st1["pid"], st1["start_ticks"])
    finally:
        rp.evict_all(pool_root)
    assert not rp.is_process_alive(st1["pid"], st1["start_ticks"])

