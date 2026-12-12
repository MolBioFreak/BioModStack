"""Comprehensive tests for colabfold-cuda single-container `--serve` batching (R15, R16, R3)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import textwrap
import time

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
LIB_DIR = SCRIPTS_DIR / "lib"
for _p in (str(SCRIPTS_DIR), str(LIB_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cf_serve_batch as sb  # noqa: E402
import cf_af3_common as cf_common  # noqa: E402
import run_cf_boltz2_adapter as cf_boltz2  # noqa: E402
import run_cf_esmfold2_adapter as cf_ef2  # noqa: E402
import run_cf_bioemu2_adapter as cf_bioemu2  # noqa: E402


def _write_executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env python3\n" + textwrap.dedent(body), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _make_sample_pdb(chains: list[tuple[str, list[tuple[str, float]]]]) -> str:
    lines: list[str] = []
    atom_id = 1
    for chain_id, residues in chains:
        for res_idx, (res_name, bfac) in enumerate(residues, start=1):
            x = float(res_idx) * 3.8
            y = 1.0 if chain_id == "A" else 6.0
            for atom_name, dx, elem in (("N", -0.5, "N"), ("CA", 0.0, "C"), ("C", 0.5, "C"), ("O", 0.8, "O")):
                lines.append(
                    f"ATOM  {atom_id:5d}  {atom_name:<3s} {res_name:>3s} {chain_id}{res_idx:4d}    "
                    f"{x + dx:8.3f}{y:8.3f}{0.0:8.3f}  1.00{bfac:6.2f}           {elem}"
                )
                atom_id += 1
        lines.append("TER")
    lines.append("END")
    return "\n".join(lines) + "\n"


def _make_mock_generic_server(tmp_path: Path, *, mode: str = "normal") -> Path:
    """Create a mock subprocess speaking the exact upstream `common.cuh:2016-2062` protocol."""
    return _write_executable(
        tmp_path / f"mock_serve_{mode}.py",
        f"""
        import json, os, signal, subprocess, sys, time
        from pathlib import Path

        mode = {mode!r}
        serve_dir = None
        trace_file = None
        child_pid_file = None
        barrier_dir = None
        for arg in sys.argv[1:]:
            if arg.startswith("--serve="):
                serve_dir = Path(arg.split("=", 1)[1])
            elif arg.startswith("--trace="):
                trace_file = Path(arg.split("=", 1)[1])
            elif arg.startswith("--child-pid="):
                child_pid_file = Path(arg.split("=", 1)[1])
            elif arg.startswith("--barrier-dir="):
                barrier_dir = Path(arg.split("=", 1)[1])

        if mode == "startup_fail":
            sys.stderr.write("CUDA_INIT_ERROR: simulated bad weights on startup\\n")
            sys.stderr.flush()
            sys.exit(42)

        if mode == "startup_hang":
            sys.stdout.write("cf-mock: loading weights forever...\\n")
            sys.stdout.flush()
            time.sleep(60)
            sys.exit(0)

        assert serve_dir is not None, "missing --serve="
        serve_dir.mkdir(parents=True, exist_ok=True)

        if mode == "ignore_quit":
            # Spawn a background child process in the same session to verify R16 group kill.
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            if child_pid_file is not None:
                child_pid_file.write_text(str(child.pid), encoding="utf-8")

        sys.stdout.write(f"cf-mock: serving {{serve_dir}}\\n")
        sys.stdout.flush()

        def _record(obj):
            if trace_file is not None:
                with trace_file.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(obj) + "\\n")

        job_count = 0
        while True:
            jobs = sorted(p for p in serve_dir.iterdir() if p.is_file() and p.name.endswith(".job"))
            if not jobs:
                time.sleep(0.01)
                continue
            job_path = jobs[0]
            job_id = job_path.name[:-4]
            lines = [ln.strip() for ln in job_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            job_path.unlink(missing_ok=True)

            if lines and lines[0] == "quit":
                _record({{"event": "quit", "job_id": job_id}})
                if mode == "ignore_quit":
                    time.sleep(60)
                    continue
                sys.exit(0)

            job_count += 1
            feat_dir = lines[0] if lines else ""
            flags = lines[1:]
            _record({{"event": "job", "job_id": job_id, "feat_dir": feat_dir, "flags": flags, "ts": time.monotonic()}})

            if mode == "crash_second" and job_count == 2:
                sys.stderr.write("FATAL CUDA OOM during job " + job_id + "\\n")
                sys.stderr.flush()
                sys.exit(139)

            if mode == "overlap_barrier" and barrier_dir is not None and job_count == 1:
                (barrier_dir / "gpu_0_started").write_text(str(time.monotonic()), encoding="utf-8")
                deadline = time.monotonic() + 10.0
                while not (barrier_dir / "feat_1_started").is_file():
                    if time.monotonic() > deadline:
                        sys.stderr.write("TIMEOUT waiting for overlapped feat_1_started\\n")
                        sys.exit(99)
                    time.sleep(0.01)
                (barrier_dir / "gpu_0_saw_feat_1").write_text(str(time.monotonic()), encoding="utf-8")

            rc = 0
            for fl in flags:
                if fl.startswith("--mock-exit="):
                    rc = int(fl.split("=", 1)[1])
                elif fl.startswith("--out="):
                    out_p = Path(fl.split("=", 1)[1])
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_text(f"MOCK_OUT:{{job_id}}:{{feat_dir}}\\n", encoding="utf-8")

            (serve_dir / f"{{job_id}}.log").write_text(
                f"mock folded {{job_id}} from {{feat_dir}} rc={{rc}}\\n",
                encoding="utf-8",
            )
            done_tmp = serve_dir / f"{{job_id}}.done.tmp"
            done_tmp.write_text(f"{{rc}}\\n", encoding="utf-8")
            os.replace(done_tmp, serve_dir / f"{{job_id}}.done")
        """,
    )


def _pid_alive(pid: int) -> bool:
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.is_file():
        try:
            raw = stat_path.read_text(encoding="utf-8", errors="replace")
            rparen = raw.rfind(")")
            if rparen != -1:
                state = raw[rparen + 2 : rparen + 3]
                if state in {"Z", "X", "x"}:
                    return False
        except OSError:
            return False
    return True


# ---------------------------------------------------------------------------
# 1. Core ServeBatchServer protocol, R16 quiescence, startup & crash tests
# ---------------------------------------------------------------------------

def test_serve_batch_server_protocol_atomic_rename_ordered_and_clean_quit(tmp_path: Path) -> None:
    server_script = _make_mock_generic_server(tmp_path, mode="normal")
    serve_dir = tmp_path / "serve"
    trace_file = tmp_path / "trace.jsonl"

    server_cmd = [
        sys.executable,
        str(server_script),
        f"--trace={trace_file}",
        f"--serve={serve_dir}",
    ]
    with sb.ServeBatchServer(server_cmd, serve_dir=serve_dir, startup_timeout=10.0, poll_interval=0.01) as srv:
        pid = srv.pid
        assert pid is not None and srv.is_alive
        assert ": serving " in srv.captured_output

        outputs = []
        for idx in range(1, 4):
            feat_dir = tmp_path / f"feat_{idx}"
            feat_dir.mkdir()
            out_file = tmp_path / "out" / f"item_{idx}.cif"
            extra = ["--mock-exit=7"] if idx == 2 else []
            rc, log_text = srv.submit(
                f"{idx:06d}",
                feat_dir,
                [f"--out={out_file}", f"--seeds={40 + idx}", *extra],
                timeout=10.0,
            )
            outputs.append((rc, log_text, out_file))

        assert outputs[0][0] == 0 and "000001" in outputs[0][1]
        assert outputs[1][0] == 7 and "rc=7" in outputs[1][1]
        assert outputs[2][0] == 0 and outputs[2][2].read_text(encoding="utf-8").startswith("MOCK_OUT:000003:")
        # No leftover .tmp/.job/.done/.log files in serve_dir
        assert list(serve_dir.iterdir()) == []

    # R16 quiescence: server received quit, exited 0, and PID no longer exists
    assert srv.returncode == 0
    assert not _pid_alive(pid)
    events = [json.loads(ln) for ln in trace_file.read_text(encoding="utf-8").splitlines()]
    assert [e["job_id"] for e in events if e["event"] == "job"] == ["000001", "000002", "000003"]
    assert events[-1]["event"] == "quit"


def test_serve_batch_server_quiesces_unresponsive_server_and_children_r16(tmp_path: Path) -> None:
    server_script = _make_mock_generic_server(tmp_path, mode="ignore_quit")
    serve_dir = tmp_path / "serve"
    child_pid_file = tmp_path / "child.pid"

    server_cmd = [
        sys.executable,
        str(server_script),
        f"--child-pid={child_pid_file}",
        f"--serve={serve_dir}",
    ]
    with sb.ServeBatchServer(
        server_cmd,
        serve_dir=serve_dir,
        startup_timeout=10.0,
        shutdown_timeout=0.4,
        poll_interval=0.01,
    ) as srv:
        server_pid = srv.pid
        assert server_pid is not None
        child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
        assert _pid_alive(server_pid)
        assert _pid_alive(child_pid)

    # Give OS a short moment to complete process-group reaping
    deadline = time.monotonic() + 2.0
    while (_pid_alive(server_pid) or _pid_alive(child_pid)) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not _pid_alive(server_pid)
    assert not _pid_alive(child_pid)


def test_serve_batch_server_startup_failure_and_timeout_capture_output(tmp_path: Path) -> None:
    fail_script = _make_mock_generic_server(tmp_path, mode="startup_fail")
    with pytest.raises(sb.ServeServerStartupError) as exc_info:
        with sb.ServeBatchServer(
            [sys.executable, str(fail_script), f"--serve={tmp_path / 's1'}"],
            serve_dir=tmp_path / "s1",
            startup_timeout=5.0,
        ):
            pass
    assert exc_info.value.returncode == 42
    assert "CUDA_INIT_ERROR" in exc_info.value.server_output

    hang_script = _make_mock_generic_server(tmp_path, mode="startup_hang")
    srv = sb.ServeBatchServer(
        [sys.executable, str(hang_script), f"--serve={tmp_path / 's2'}"],
        serve_dir=tmp_path / "s2",
        startup_timeout=0.35,
    )
    with pytest.raises(sb.ServeServerStartupError, match="timed out"):
        srv.start()
    assert srv.pid is not None
    assert not _pid_alive(srv.pid)
    assert "loading weights forever" in srv.captured_output


def test_serve_batch_server_mid_batch_crash_fails_fast_and_cleans_prefetch(tmp_path: Path) -> None:
    crash_script = _make_mock_generic_server(tmp_path, mode="crash_second")
    serve_dir = tmp_path / "serve"
    created_feat_dirs: list[Path] = []

    def featurise(item: str) -> sb.PreparedServeJob:
        d = tmp_path / f"feat_{item}"
        d.mkdir(parents=True, exist_ok=True)
        created_feat_dirs.append(d)
        return sb.PreparedServeJob(featurised_dir=d, flags=[f"--out={tmp_path / 'out' / f'{item}.cif'}"])

    def finalize(item: str, _prep: sb.PreparedServeJob, rc: int, log: str) -> dict:
        return {"item": item, "rc": rc, "log": log}

    start_ts = time.monotonic()
    with pytest.raises(sb.ServeServerCrashedError) as exc_info:
        sb.run_pipelined_batch(
            [sys.executable, str(crash_script), f"--serve={serve_dir}"],
            ["t1", "t2", "t3"],
            featurise,
            finalize,
            serve_dir=serve_dir,
            startup_timeout=10.0,
            job_timeout=30.0,
            poll_interval=0.01,
            prefetch=1,
        )
    elapsed = time.monotonic() - start_ts
    assert elapsed < 5.0  # Failed immediately instead of hanging until job_timeout=30s
    assert exc_info.value.job_id == "000002"
    assert exc_info.value.returncode == 139
    assert "FATAL CUDA OOM" in exc_info.value.server_output
    # All created temporary featurised dirs (including prefetched t3 if started) are cleaned up!
    for d in created_feat_dirs:
        assert not d.exists()


def test_run_pipelined_batch_overlaps_cpu_featurise_with_gpu_fold(tmp_path: Path) -> None:
    barrier_dir = tmp_path / "barrier"
    barrier_dir.mkdir()
    server_script = _make_mock_generic_server(tmp_path, mode="overlap_barrier")
    serve_dir = tmp_path / "serve"
    trace_file = tmp_path / "trace.jsonl"
    feat_dirs: list[Path] = []

    def featurise(item: str) -> sb.PreparedServeJob:
        if item == "item_1":
            # Signal mock GPU server that CPU featurisation of item 1 is running concurrently with GPU fold 0!
            (barrier_dir / "feat_1_started").write_text(str(time.monotonic()), encoding="utf-8")
        d = tmp_path / f"feat_{item}"
        d.mkdir(parents=True, exist_ok=True)
        feat_dirs.append(d)
        return sb.PreparedServeJob(
            featurised_dir=d,
            flags=[f"--out={tmp_path / 'out' / f'{item}.cif'}"],
            cleanup_dirs=[d],
        )

    def finalize(item: str, _prep: sb.PreparedServeJob, rc: int, log: str) -> str:
        assert rc == 0
        return item

    results = sb.run_pipelined_batch(
        [sys.executable, str(server_script), f"--trace={trace_file}", f"--barrier-dir={barrier_dir}", f"--serve={serve_dir}"],
        ["item_0", "item_1", "item_2"],
        featurise,
        finalize,
        serve_dir=serve_dir,
        startup_timeout=10.0,
        job_timeout=15.0,
        poll_interval=0.01,
        prefetch=1,
    )
    assert results == ["item_0", "item_1", "item_2"]
    # Concrete overlap proof: GPU fold 0 actually observed feat_1_started while still in-flight!
    assert (barrier_dir / "gpu_0_started").is_file()
    assert (barrier_dir / "feat_1_started").is_file()
    assert (barrier_dir / "gpu_0_saw_feat_1").is_file()
    # Deterministic job ID order
    events = [json.loads(ln) for ln in trace_file.read_text(encoding="utf-8").splitlines()]
    assert [e["job_id"] for e in events if e["event"] == "job"] == ["000001", "000002", "000003"]
    assert events[-1]["event"] == "quit"
    # Temporary featurised dirs cleaned up after each item finishes
    for d in feat_dirs:
        assert not d.exists()


def test_run_pipelined_batch_featurise_error_fail_fast_and_continue(tmp_path: Path) -> None:
    server_script = _make_mock_generic_server(tmp_path, mode="normal")

    # (a) fail_fast=True cleans up and sends quit cleanly
    trace_ff = tmp_path / "trace_ff.jsonl"
    def feat_bad_second(item: str) -> sb.PreparedServeJob:
        if item == "bad":
            raise ValueError("corrupted a3m input")
        d = tmp_path / f"ff_{item}"
        d.mkdir(parents=True, exist_ok=True)
        return sb.PreparedServeJob(featurised_dir=d, flags=[f"--out={tmp_path / 'ff_out' / f'{item}.cif'}"])

    with pytest.raises(ValueError, match="corrupted a3m input"):
        sb.run_pipelined_batch(
            [sys.executable, str(server_script), f"--trace={trace_ff}", f"--serve={tmp_path / 's_ff'}"],
            ["ok1", "bad", "ok2"],
            feat_bad_second,
            lambda item, _p, rc, _l: (item, rc),
            serve_dir=tmp_path / "s_ff",
            fail_fast=True,
            poll_interval=0.01,
        )
    ff_events = [json.loads(ln) for ln in trace_ff.read_text(encoding="utf-8").splitlines()]
    assert ff_events[-1]["event"] == "quit"

    # (b) fail_fast=False records error without wedging server and finishes ok2
    trace_cont = tmp_path / "trace_cont.jsonl"
    res = sb.run_pipelined_batch(
        [sys.executable, str(server_script), f"--trace={trace_cont}", f"--serve={tmp_path / 's_cont'}"],
        ["ok1", "bad", "ok2"],
        feat_bad_second,
        lambda item, _p, rc, _l: {"status": "ok", "item": item, "rc": rc},
        serve_dir=tmp_path / "s_cont",
        fail_fast=False,
        poll_interval=0.01,
    )
    assert res[0] == {"status": "ok", "item": "ok1", "rc": 0}
    assert res[1]["status"] == "error" and res[1]["stage"] == "featurise" and "corrupted a3m" in res[1]["error"]
    assert res[2] == {"status": "ok", "item": "ok2", "rc": 0}
    cont_events = [json.loads(ln) for ln in trace_cont.read_text(encoding="utf-8").splitlines()]
    assert [e["job_id"] for e in cont_events if e["event"] == "job"] == ["000001", "000002"]
    assert cont_events[-1]["event"] == "quit"


def test_serve_rejects_multigpu_and_predicate_guards(tmp_path: Path) -> None:
    assert sb.can_use_serve_batch(gpu_count=1, item_count=2, eligible=True) is True
    assert sb.can_use_serve_batch(gpu_count=1, item_count=1, eligible=True) is False
    assert sb.can_use_serve_batch(gpu_count=2, item_count=5, eligible=True) is False
    assert sb.can_use_serve_batch(gpu_count=1, item_count=5, eligible=False) is False

    with pytest.raises(ValueError, match="single-GPU"):
        sb.validate_single_gpu_serve_args(["cf-af3", "-"], gpus=2)
    with pytest.raises(ValueError, match="single-GPU"):
        sb.validate_single_gpu_serve_args(["cf-af3", "-", "--gpus=4"], gpus=1)
    with pytest.raises(ValueError, match="single-GPU"):
        sb.validate_single_gpu_serve_args(["cf-af3", "-", "--gpus", "2"], gpus=1)
    with pytest.raises(ValueError, match="single-GPU"):
        sb.ServeBatchServer(["cf-af3", "-", "--gpus=2"], serve_dir=tmp_path / "s")
    with pytest.raises(ValueError, match="single-GPU"):
        sb.run_batch_manifest({"family": "protenix2", "gpus": 2, "out_dir": str(tmp_path), "tasks": [{"name": "a"}]})
    with pytest.raises(ValueError, match="cp_size=1"):
        sb.run_batch_manifest({"family": "opendde_v2", "gpus": 1, "cp_size": 2, "out_dir": str(tmp_path), "tasks": [{"name": "a"}]})


# ---------------------------------------------------------------------------
# 2. Mock dual-mode colabfold-cuda executables & end-to-end CLI parity tests
# ---------------------------------------------------------------------------

def _make_mock_af3_toolchain(tmp_path: Path, *, family: str, server_count_file: Path) -> tuple[Path, Path]:
    """Create mock `af3-featurise` and `cf-af3` supporting BOTH direct and `--serve` modes identically."""
    feat_bin = _write_executable(
        tmp_path / f"mock_af3_featurise_{family}.py",
        """
        import json, shutil, sys
        from pathlib import Path

        work_dir = Path(sys.argv[1])
        job_path = None
        for a in sys.argv[2:]:
            if a.startswith("--job="):
                job_path = Path(a.split("=", 1)[1])
        assert job_path is not None and job_path.is_file(), f"missing --job in {sys.argv}"
        work_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(job_path, work_dir / "featurised_job.json")
        (work_dir / "features.ok").write_text("ok\\n", encoding="utf-8")
        """,
    )
    fold_bin = _write_executable(
        tmp_path / f"mock_cf_af3_{family}.py",
        f"""
        import csv, json, os, sys, time
        from pathlib import Path

        COUNTER_FILE = Path({str(server_count_file)!r})

        def _write_outputs(feat_dir: Path, flags: list[str]) -> None:
            job = json.loads((feat_dir / "featurised_job.json").read_text(encoding="utf-8"))
            out_path = None
            samples = 1
            seeds = [42]
            recycles = 3
            steps = 50
            for fl in flags:
                if fl.startswith("--out="):
                    out_path = Path(fl.split("=", 1)[1])
                elif fl.startswith("--samples="):
                    samples = int(fl.split("=", 1)[1])
                elif fl.startswith("--seeds="):
                    seeds = [int(x) for x in fl.split("=", 1)[1].split(",") if x.strip()]
                elif fl.startswith("--recycles="):
                    recycles = int(fl.split("=", 1)[1])
                elif fl.startswith("--steps="):
                    steps = int(fl.split("=", 1)[1])
            assert out_path is not None
            out_path.parent.mkdir(parents=True, exist_ok=True)
            stem = out_path.stem
            ext = out_path.suffix.lstrip(".")
            seq_a = job["sequences"][0]["protein"]["sequence"]
            n_res = len(seq_a)

            def _emit_one(prefix: str, seed_val: int, sample_idx: int) -> float:
                score = round(0.75 + 0.05 * sample_idx + (seed_val % 7) * 0.01, 4)
                if ext == "pdb":
                    pdb_lines = []
                    aid = 1
                    for r in range(1, n_res + 1):
                        for an, dx, el in (("N", -0.5, "N"), ("CA", 0.0, "C"), ("C", 0.5, "C"), ("O", 0.8, "O")):
                            pdb_lines.append(
                                f"ATOM  {{aid:5d}}  {{an:<3s}} ALA A{{r:4d}}    "
                                f"{{r * 3.8 + dx:8.3f}}{{1.0:8.3f}}{{0.0:8.3f}}  1.00{{85.0 + sample_idx:6.2f}}           {{el}}"
                            )
                            aid += 1
                    pdb_lines.extend(["TER", "END"])
                    (out_path.parent / f"{{prefix}}.pdb").write_text("\\n".join(pdb_lines) + "\\n", encoding="utf-8")
                else:
                    (out_path.parent / f"{{prefix}}.cif").write_text(
                        f"data_{{prefix}}\\n# seq={{seq_a}} seed={{seed_val}} sample={{sample_idx}} rec={{recycles}} steps={{steps}}\\n",
                        encoding="utf-8",
                    )
                conf = {{
                    "atom_chain_ids": ["A"] * (n_res * 4),
                    "atom_plddts": [85.0 + sample_idx] * (n_res * 4),
                    "token_chain_ids": ["A"] * n_res,
                    "token_res_ids": list(range(1, n_res + 1)),
                    "pae": [[0.5 if i == j else 2.5 for j in range(n_res)] for i in range(n_res)],
                    "contact_probs": [[0.2] * n_res for _ in range(n_res)],
                }}
                summ = {{
                    "chain_ids": ["A"] * n_res,
                    "chain_ptm": [0.84],
                    "chain_pair_iptm": [[0.84]],
                    "chain_plddt": [85.0 + sample_idx],
                    "ptm": 0.84,
                    "iptm": 0.0,
                    "mean_plddt": 85.0 + sample_idx,
                    "ranking_score": score,
                    "fraction_disordered": 0.0,
                    "has_clash": 0.0,
                }}
                (out_path.parent / f"{{prefix}}_confidences.json").write_text(
                    json.dumps(conf, sort_keys=True), encoding="utf-8"
                )
                (out_path.parent / f"{{prefix}}_summary_confidences.json").write_text(
                    json.dumps(summ, sort_keys=True), encoding="utf-8"
                )
                return score

            rows = []
            if len(seeds) == 1:
                if samples == 1:
                    sc = _emit_one(stem, seeds[0], 0)
                    rows.append((seeds[0], 0, sc))
                else:
                    for k in range(samples):
                        sc = _emit_one(f"{{stem}}_sample{{k}}", seeds[0], k)
                        rows.append((seeds[0], k, sc))
                    _emit_one(stem, seeds[0], samples - 1)
            else:
                for sv in seeds:
                    for k in range(samples):
                        sc = _emit_one(f"{{stem}}_seed{{sv}}_sample{{k}}", sv, k)
                        rows.append((sv, k, sc))

            with (out_path.parent / f"{{stem}}_ranking_scores.csv").open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["seed", "sample", "ranking_score"])
                for sv, k, sc in rows:
                    w.writerow([sv, k, sc])

        serve_dir = None
        for a in sys.argv[1:]:
            if a.startswith("--serve="):
                serve_dir = Path(a.split("=", 1)[1])

        if serve_dir is None:
            _write_outputs(Path(sys.argv[1]), sys.argv[2:])
            sys.exit(0)

        with COUNTER_FILE.open("a", encoding="utf-8") as fh:
            fh.write("launch\\n")
        serve_dir.mkdir(parents=True, exist_ok=True)
        sys.stdout.write(f"cf-af3: serving {{serve_dir}}\\n")
        sys.stdout.flush()
        while True:
            jobs = sorted(p for p in serve_dir.iterdir() if p.is_file() and p.name.endswith(".job"))
            if not jobs:
                time.sleep(0.01)
                continue
            jp = jobs[0]
            jid = jp.name[:-4]
            lines = [ln.strip() for ln in jp.read_text(encoding="utf-8").splitlines() if ln.strip()]
            jp.unlink(missing_ok=True)
            if lines and lines[0] == "quit":
                sys.exit(0)
            _write_outputs(Path(lines[0]), lines[1:])
            (serve_dir / f"{{jid}}.log").write_text(f"ok {{jid}}\\n", encoding="utf-8")
            tmp_done = serve_dir / f"{{jid}}.done.tmp"
            tmp_done.write_text("0\\n", encoding="utf-8")
            os.replace(tmp_done, serve_dir / f"{{jid}}.done")
        """,
    )
    return feat_bin, fold_bin


def _snapshot_tree_hashes(root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            result[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return result


@pytest.mark.parametrize("family", ["protenix2", "opendde_v2"])
def test_cli_manifest_parity_protenix2_and_opendde_v2(tmp_path: Path, family: str) -> None:
    weights_dir = tmp_path / "cf_weights"
    sub_dir, blob_name = cf_common.FAMILY_BUNDLES[family]
    raw_done = weights_dir / sub_dir / f"{blob_name}.raw" / "done"
    raw_done.parent.mkdir(parents=True)
    raw_done.write_text("ok\n", encoding="utf-8")
    ccd = tmp_path / "components.cif"
    ccd.write_text("data_CCD\n", encoding="utf-8")

    # 3 BMS tasks with raw A3M containing NUL byte & comment line to confirm sanitization parity
    a3m_file = tmp_path / "t1.a3m"
    a3m_file.write_bytes(b"# comment\n>query\nACDEFGHIKL\x00\n>\nACDEFGHIKL.\n")
    tasks = [
        {"name": "design_a", "modelSeeds": [42, 43], "sequences": [{"proteinChain": {"sequence": "ACDEFGHIKL", "count": 1, "unpairedMsaPath": str(a3m_file)}}]},
        {"name": "design_b", "modelSeeds": [42, 43], "sequences": [{"proteinChain": {"sequence": "MKTAYIAKQRQ", "count": 1}}]},
        {"name": "design_c", "modelSeeds": [42, 43], "sequences": [{"proteinChain": {"sequence": "GAVLIFWPST", "count": 1}}]},
    ]
    input_json = tmp_path / "tasks.json"
    input_json.write_text(json.dumps(tasks, indent=2), encoding="utf-8")

    launch_log = tmp_path / f"launches_{family}.log"
    feat_bin, fold_bin = _make_mock_af3_toolchain(tmp_path, family=family, server_count_file=launch_log)

    # (A) Single-item adapter baseline
    single_out = tmp_path / "single_out"
    single_manifest = tmp_path / "single_manifest.json"
    adapter_script = SCRIPTS_DIR / ("run_cf_protenix_adapter.py" if family == "protenix2" else "run_cf_opendde_adapter.py")
    subprocess.run(
        [
            sys.executable,
            str(adapter_script),
            "--input", str(input_json),
            "--out-dir", str(single_out),
            "--work-dir", str(tmp_path / "single_work"),
            "--cf-weights-dir", str(weights_dir),
            "--ccd", str(ccd),
            "--seeds", "42,43",
            "--sample", "2",
            "--step", "25",
            "--cycle", "4",
            "--af3-featurise-bin", str(feat_bin),
            "--cf-af3-bin", str(fold_bin),
            "--manifest-out", str(single_manifest),
            "--no-serve",
        ],
        check=True,
    )

    # (B) Pipelined --serve batch driver CLI
    serve_out = tmp_path / "serve_out"
    serve_adapter_manifest = tmp_path / "serve_adapter_manifest.json"
    batch_manifest = tmp_path / "batch_manifest.json"
    batch_receipt = tmp_path / "batch_receipt.json"
    batch_manifest.write_text(
        json.dumps({
            "schema_name": sb.SCHEMA_MANIFEST,
            "schema_version": 1,
            "family": family,
            "gpus": 1,
            "input_json": str(input_json),
            "out_dir": str(serve_out),
            "work_dir": str(tmp_path / "serve_work"),
            "cf_weights_dir": str(weights_dir),
            "ccd": str(ccd),
            "seeds": "42,43",
            "sample": 2,
            "step": 25,
            "cycle": 4,
            "af3_featurise_bin": str(feat_bin),
            "cf_af3_bin": str(fold_bin),
            "manifest_out": str(serve_adapter_manifest),
        }),
        encoding="utf-8",
    )
    subprocess.run(
        [
            sys.executable,
            str(LIB_DIR / "cf_serve_batch.py"),
            "--manifest", str(batch_manifest),
            "--receipt-out", str(batch_receipt),
        ],
        check=True,
    )

    # Server was launched ONCE for all 3 targets!
    assert launch_log.read_text(encoding="utf-8").splitlines() == ["launch"]
    # Every output artifact is BYTE-FOR-BYTE IDENTICAL to single-item adapter!
    assert _snapshot_tree_hashes(serve_out) == _snapshot_tree_hashes(single_out)

    # Adapter custody manifest parity
    m_single = json.loads(single_manifest.read_text(encoding="utf-8"))
    m_serve = json.loads(serve_adapter_manifest.read_text(encoding="utf-8"))
    assert set(m_serve.keys()) == set(m_single.keys())
    for key in ("schema_name", "schema_version", "runtime_backend", "producer_dialect", "producer_runtime_commit", "seeds", "n_sample", "n_step", "n_cycle", "recycles", "fp8_enabled"):
        assert m_serve[key] == m_single[key]
    assert len(m_serve["tasks"]) == 3

    # Batch receipt schema check
    receipt = json.loads(batch_receipt.read_text(encoding="utf-8"))
    assert receipt["schema_name"] == sb.SCHEMA_RECEIPT
    assert receipt["family"] == family
    assert receipt["serve_mode"] is True
    assert receipt["gpus"] == 1
    assert receipt["item_count"] == 3
    assert receipt["succeeded_count"] == 3
    assert receipt["failed_count"] == 0


def test_cli_manifest_parity_boltz2(tmp_path: Path) -> None:
    bundle = tmp_path / "cf_weights" / "af3am-boltz2"
    bundle.mkdir(parents=True)
    ccd = tmp_path / "components.cif"
    ccd.write_text("data_CCD\n", encoding="utf-8")

    yamls_dir = tmp_path / "yamls"
    yamls_dir.mkdir()
    for name, seq in [("cand_1", "ACDEFGHIKL"), ("cand_2", "MKTAYIAKQR"), ("cand_3", "GAVLIFWPST")]:
        (yamls_dir / f"{name}.yaml").write_text(
            f"version: 1\nsequences:\n  - protein:\n      id: A\n      sequence: {seq}\n      msa: empty\n",
            encoding="utf-8",
        )

    launch_log = tmp_path / "launches_boltz2.log"
    feat_bin, fold_bin = _make_mock_af3_toolchain(tmp_path, family="boltz2", server_count_file=launch_log)

    # (A) Single-item adapter baseline
    single_out = tmp_path / "single_out"
    single_flat = tmp_path / "single_flat"
    single_manifest = tmp_path / "single_prod.json"
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_boltz2_adapter.py"),
            "--input-dir", str(yamls_dir),
            "--output-dir", str(single_out),
            "--flat-output-dir", str(single_flat),
            "--output-format", "pdb",
            "--recycling-steps", "2",
            "--sampling-steps", "15",
            "--diffusion-samples", "2",
            "--seed", "77",
            "--bundle", str(bundle),
            "--ccd", str(ccd),
            "--af3-featurise-bin", str(feat_bin),
            "--cf-af3-bin", str(fold_bin),
            "--manifest-output", str(single_manifest),
            "--manifest-mode", "complex",
            "--producer-sample", "batch_test",
            "--protein-science-contract-revision", "1",
            "--no-serve",
        ],
        check=True,
    )

    # (B) Pipelined --serve batch driver CLI
    serve_out = tmp_path / "serve_out"
    serve_flat = tmp_path / "serve_flat"
    serve_manifest = tmp_path / "serve_prod.json"
    batch_manifest = tmp_path / "boltz_manifest.json"
    batch_receipt = tmp_path / "boltz_receipt.json"
    batch_manifest.write_text(
        json.dumps({
            "schema_name": sb.SCHEMA_MANIFEST,
            "schema_version": 1,
            "family": "boltz2",
            "gpus": 1,
            "input_dir": str(yamls_dir),
            "output_dir": str(serve_out),
            "flat_output_dir": str(serve_flat),
            "output_format": "pdb",
            "recycling_steps": 2,
            "sampling_steps": 15,
            "diffusion_samples": 2,
            "seed": 77,
            "bundle": str(bundle),
            "ccd": str(ccd),
            "af3_featurise_bin": str(feat_bin),
            "cf_af3_bin": str(fold_bin),
            "manifest_output": str(serve_manifest),
            "manifest_mode": "complex",
            "producer_sample": "batch_test",
            "protein_science_contract_revision": 1,
        }),
        encoding="utf-8",
    )
    subprocess.run(
        [
            sys.executable,
            str(LIB_DIR / "cf_serve_batch.py"),
            "--manifest", str(batch_manifest),
            "--receipt-out", str(batch_receipt),
        ],
        check=True,
    )

    assert launch_log.read_text(encoding="utf-8").splitlines() == ["launch"]
    assert _snapshot_tree_hashes(serve_out) == _snapshot_tree_hashes(single_out)
    assert _snapshot_tree_hashes(serve_flat) == _snapshot_tree_hashes(single_flat)
    assert serve_manifest.read_bytes() == single_manifest.read_bytes()
    receipt = json.loads(batch_receipt.read_text(encoding="utf-8"))
    assert receipt["item_count"] == 3 and receipt["succeeded_count"] == 3 and receipt["failed_count"] == 0


def test_cli_manifest_parity_ef2_with_validation_inputs_and_normalization(tmp_path: Path) -> None:
    weights_dir = tmp_path / "cf_weights"
    (weights_dir / "af3am-esmfold2_1_fast").mkdir(parents=True)
    (weights_dir / "af3am-esmc").mkdir(parents=True)
    ccd = tmp_path / "components.cif"
    ccd.write_text("data_CCD\n", encoding="utf-8")

    designs_dir = tmp_path / "designs"
    designs_dir.mkdir()
    d1 = designs_dir / "ab_01.pdb"
    d2 = designs_dir / "ab_02.pdb"
    d1.write_text(_make_sample_pdb([("A", [("ALA", 88.0), ("GLY", 86.0), ("VAL", 84.0)])]), encoding="utf-8")
    d2.write_text(_make_sample_pdb([("A", [("LEU", 82.0), ("ILE", 85.0), ("SER", 87.0)])]), encoding="utf-8")

    launch_log = tmp_path / "launches_ef2.log"
    feat_bin = _write_executable(
        tmp_path / "mock_ef2_featurise.py",
        """
        import json, shutil, sys
        from pathlib import Path
        work_dir = Path(sys.argv[1])
        job = None
        for a in sys.argv[2:]:
            if a.startswith("--job="):
                job = Path(a.split("=", 1)[1])
        assert job is not None
        work_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(job, work_dir / "ef2_job.json")
        """,
    )
    fold_bin = _write_executable(
        tmp_path / "mock_cf_ef2.py",
        f"""
        import json, os, sys, time
        from pathlib import Path
        COUNTER_FILE = Path({str(launch_log)!r})

        def _emit(feat_dir: Path, flags: list[str]) -> None:
            job = json.loads((feat_dir / "ef2_job.json").read_text(encoding="utf-8"))
            out_pdb = None
            seed = 0
            for fl in flags:
                if fl.startswith("--out="):
                    out_pdb = Path(fl.split("=", 1)[1])
                elif fl.startswith("--seed="):
                    seed = int(fl.split("=", 1)[1])
            assert out_pdb is not None
            out_pdb.parent.mkdir(parents=True, exist_ok=True)
            seq = job["sequences"][0]["protein"]["sequence"]
            n = len(seq)
            lines = []
            aid = 1
            for r in range(1, n + 1):
                lines.append(f"ATOM  {{aid:5d}}  CA  ALA A{{r:4d}}    {{r*3.8:8.3f}}   1.000   0.000  1.00{{85.0 + seed % 5:6.2f}}           C")
                aid += 1
            lines.extend(["TER", "END"])
            out_pdb.write_text("\\n".join(lines) + "\\n", encoding="utf-8")
            stem = out_pdb.stem
            conf = {{
                "token_plddts": [85.0 + seed % 5] * n,
                "pae": [[0.4 if i == j else 2.0 for j in range(n)] for i in range(n)],
                "token_res_ids": list(range(1, n + 1)),
                "token_chain_ids": ["A"] * n,
            }}
            summ = {{
                "mean_plddt": 85.0 + seed % 5,
                "ptm": 0.78,
                "iptm": 0.0,
                "chain_pair_iptm": [[0.78]],
            }}
            (out_pdb.parent / f"{{stem}}_confidences.json").write_text(json.dumps(conf, sort_keys=True), encoding="utf-8")
            (out_pdb.parent / f"{{stem}}_summary_confidences.json").write_text(json.dumps(summ, sort_keys=True), encoding="utf-8")

        serve_dir = None
        for a in sys.argv[1:]:
            if a.startswith("--serve="):
                serve_dir = Path(a.split("=", 1)[1])
        if serve_dir is None:
            _emit(Path(sys.argv[1]), sys.argv[2:])
            sys.exit(0)
        with COUNTER_FILE.open("a", encoding="utf-8") as fh:
            fh.write("launch\\n")
        serve_dir.mkdir(parents=True, exist_ok=True)
        sys.stdout.write(f"cf-ef2: serving {{serve_dir}}\\n")
        sys.stdout.flush()
        while True:
            jobs = sorted(p for p in serve_dir.iterdir() if p.is_file() and p.name.endswith(".job"))
            if not jobs:
                time.sleep(0.01)
                continue
            jp = jobs[0]
            jid = jp.name[:-4]
            lines = [ln.strip() for ln in jp.read_text(encoding="utf-8").splitlines() if ln.strip()]
            jp.unlink(missing_ok=True)
            if lines and lines[0] == "quit":
                sys.exit(0)
            _emit(Path(lines[0]), lines[1:])
            (serve_dir / f"{{jid}}.log").write_text(f"ok {{jid}}\\n", encoding="utf-8")
            tmp_done = serve_dir / f"{{jid}}.done.tmp"
            tmp_done.write_text("0\\n", encoding="utf-8")
            os.replace(tmp_done, serve_dir / f"{{jid}}.done")
        """,
    )

    val_inputs = tmp_path / "esmfold2_batch_inputs.json"
    val_inputs.write_text(
        json.dumps({
            "pdbs": [str(d1), str(d2)],
            "msa_files": [],
            "settings": {"model_variant": "fast", "num_loops": 1, "num_sampling_steps": 10, "num_diffusion_samples": 2, "seed": 11},
        }),
        encoding="utf-8",
    )

    # (A) Single-item adapter direct baseline for each compiled request
    single_raw = tmp_path / "single_raw"
    single_reqs = cf_ef2.build_ef2_validation_requests([str(d1), str(d2)], [], {"model_variant": "fast", "num_loops": 1, "num_sampling_steps": 10, "num_diffusion_samples": 2, "seed": 11}, single_raw)
    for req in single_reqs:
        env = os.environ.copy()
        env["BMS_ESMFOLD2_EFFECTIVE_SETTINGS"] = req["receipt"]
        env["BMS_CF_WEIGHTS_DIR"] = str(weights_dir)
        env["BMS_CF_CCD_PATH"] = str(ccd)
        env["BMS_CF_EF2_FEATURISE_BIN"] = str(feat_bin)
        env["BMS_CF_EF2_BIN"] = str(fold_bin)
        env["BMS_CF_ESMFOLD2_NO_SERVE"] = "1"
        subprocess.run([sys.executable, str(SCRIPTS_DIR / "run_cf_esmfold2_adapter.py"), *req["argv"]], check=True, env=env)

    # (B) Single-container --serve batch CLI with normalization
    serve_raw = tmp_path / "serve_raw"
    serve_norm = tmp_path / "serve_predictions"
    batch_manifest = tmp_path / "ef2_manifest.json"
    batch_receipt = tmp_path / "ef2_receipt.json"
    batch_manifest.write_text(
        json.dumps({
            "schema_name": sb.SCHEMA_MANIFEST,
            "schema_version": 1,
            "family": "ef2",
            "gpus": 1,
            "validation_inputs": str(val_inputs),
            "raw_root": str(serve_raw),
            "weights_dir": str(weights_dir),
            "ccd": str(ccd),
            "ef2_featurise_bin": str(feat_bin),
            "cf_ef2_bin": str(fold_bin),
            "normalize_design_dir": str(designs_dir),
            "normalize_output_dir": str(serve_norm),
        }),
        encoding="utf-8",
    )
    subprocess.run(
        [sys.executable, str(LIB_DIR / "cf_serve_batch.py"), "--manifest", str(batch_manifest), "--receipt-out", str(batch_receipt)],
        check=True,
    )

    assert launch_log.read_text(encoding="utf-8").splitlines() == ["launch"]
    # Compare every emitted artifact per design (excluding effective_settings.json which embeds output_dir path)
    for design_name in ("ab_01", "ab_02"):
        for fname in (
            f"{design_name}_000.pdb",
            f"{design_name}_001.pdb",
            f"{design_name}_000.metrics.json",
            f"{design_name}_001.metrics.json",
            "summary.tsv",
            "manifest.json",
        ):
            assert (serve_raw / design_name / fname).read_bytes() == (single_raw / design_name / fname).read_bytes()
        for idx in ("000", "001"):
            a = np.load(serve_raw / design_name / f"{design_name}_{idx}.confidence.npz")
            b = np.load(single_raw / design_name / f"{design_name}_{idx}.confidence.npz")
            assert sorted(a.files) == sorted(b.files)
            for k in a.files:
                assert np.array_equal(a[k], b[k])

    # Normalized validation outputs match normalize_esmfold2_validation contract!
    norm_summary = json.loads((serve_norm / "esmfold2_validation_summary.json").read_text(encoding="utf-8"))
    assert norm_summary["design_count"] == 2
    assert norm_summary["sample_count"] == 4
    assert (serve_norm / "ab_01_000_esmfold2.pdb").is_file()
    assert (serve_norm / "ab_02_001_esmfold2.metrics.json").is_file()


def test_cli_manifest_parity_bioemu2_direct_and_cm_preflight(tmp_path: Path) -> None:
    weights_dir = tmp_path / "cf_weights" / "af3am-bioemu2"
    blob = weights_dir / "bioemu2.int8.bin.zst"
    raw_done = Path(f"{blob}.raw") / "done"
    raw_done.parent.mkdir(parents=True)
    blob.write_bytes(b"MOCK_BIOEMU2_BLOB")
    raw_done.write_text("ok\n", encoding="utf-8")

    launch_log = tmp_path / "launches_bioemu2.log"
    feat_bin = _write_executable(
        tmp_path / "mock_bioemu2_featurise.py",
        """
        import shutil, sys
        from pathlib import Path
        work_dir = Path(sys.argv[1])
        job = None
        for a in sys.argv[2:]:
            if a.startswith("--job="):
                job = Path(a.split("=", 1)[1])
        assert job is not None
        work_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(job, work_dir / "bioemu2_job.json")
        """,
    )
    sample_pdb = _make_sample_pdb([("A", [("ALA", 90.0), ("GLY", 89.0), ("VAL", 88.0)])])
    fold_bin = _write_executable(
        tmp_path / "mock_cf_bioemu2.py",
        f"""
        import os, sys, time
        from pathlib import Path
        COUNTER_FILE = Path({str(launch_log)!r})
        SAMPLE_PDB = {sample_pdb!r}

        def _emit(flags: list[str]) -> None:
            out_pdb = None
            samples = 1
            seed = 0
            for fl in flags:
                if fl.startswith("--out="):
                    out_pdb = Path(fl.split("=", 1)[1])
                elif fl.startswith("--samples="):
                    samples = int(fl.split("=", 1)[1])
                elif fl.startswith("--seed="):
                    seed = int(fl.split("=", 1)[1])
            assert out_pdb is not None
            out_pdb.parent.mkdir(parents=True, exist_ok=True)
            for idx in range(samples):
                target = out_pdb if idx == 0 else out_pdb.with_name(f"{{out_pdb.stem}}_sample-{{idx}}{{out_pdb.suffix}}")
                target.write_text(f"REMARK seed={{seed}} sample={{idx}}\\n" + SAMPLE_PDB, encoding="utf-8")

        serve_dir = None
        for a in sys.argv[1:]:
            if a.startswith("--serve="):
                serve_dir = Path(a.split("=", 1)[1])
        if serve_dir is None:
            _emit(sys.argv[2:])
            sys.exit(0)
        with COUNTER_FILE.open("a", encoding="utf-8") as fh:
            fh.write("launch\\n")
        serve_dir.mkdir(parents=True, exist_ok=True)
        sys.stdout.write(f"cf-bioemu2: serving {{serve_dir}}\\n")
        sys.stdout.flush()
        while True:
            jobs = sorted(p for p in serve_dir.iterdir() if p.is_file() and p.name.endswith(".job"))
            if not jobs:
                time.sleep(0.01)
                continue
            jp = jobs[0]
            jid = jp.name[:-4]
            lines = [ln.strip() for ln in jp.read_text(encoding="utf-8").splitlines() if ln.strip()]
            jp.unlink(missing_ok=True)
            if lines and lines[0] == "quit":
                sys.exit(0)
            _emit(lines[1:])
            (serve_dir / f"{{jid}}.log").write_text(f"ok {{jid}}\\n", encoding="utf-8")
            tmp_done = serve_dir / f"{{jid}}.done.tmp"
            tmp_done.write_text("0\\n", encoding="utf-8")
            os.replace(tmp_done, serve_dir / f"{{jid}}.done")
        """,
    )

    # Mode B: direct multi-target bioemu2 serve batch CLI
    j1 = tmp_path / "t1_job.json"
    j2 = tmp_path / "t2_job.json"
    j1.write_text(json.dumps({"name": "t1", "modelSeeds": [1], "sequences": [{"protein": {"id": ["A"], "sequence": "AGV"}}]}), encoding="utf-8")
    j2.write_text(json.dumps({"name": "t2", "modelSeeds": [1], "sequences": [{"protein": {"id": ["A"], "sequence": "AGV"}}]}), encoding="utf-8")
    direct_manifest = tmp_path / "bioemu2_direct_manifest.json"
    direct_receipt = tmp_path / "bioemu2_direct_receipt.json"
    direct_manifest.write_text(
        json.dumps({
            "schema_name": sb.SCHEMA_MANIFEST,
            "schema_version": 1,
            "family": "bioemu2",
            "gpus": 1,
            "weights_dir": str(weights_dir),
            "bioemu2_featurise_bin": str(feat_bin),
            "cf_bioemu2_bin": str(fold_bin),
            "items": [
                {"target_id": "t1", "job_json": str(j1), "out_dir": str(tmp_path / "bio_out" / "t1"), "seeds": [1, 2], "samples": 2, "steps": 10},
                {"target_id": "t2", "job_json": str(j2), "out_dir": str(tmp_path / "bio_out" / "t2"), "seeds": [1, 2], "samples": 2, "steps": 10},
            ],
        }),
        encoding="utf-8",
    )
    subprocess.run(
        [sys.executable, str(LIB_DIR / "cf_serve_batch.py"), "--manifest", str(direct_manifest), "--receipt-out", str(direct_receipt)],
        check=True,
    )
    assert launch_log.read_text(encoding="utf-8").splitlines() == ["launch"]
    receipt = json.loads(direct_receipt.read_text(encoding="utf-8"))
    assert receipt["item_count"] == 2 and receipt["succeeded_count"] == 2 and receipt["failed_count"] == 0
    assert (tmp_path / "bio_out" / "t1" / "seed_1" / "cf_bioemu2.pdb").is_file()
    assert (tmp_path / "bio_out" / "t1" / "seed_2" / "cf_bioemu2_sample-1.pdb").is_file()
    assert (tmp_path / "bio_out" / "t2" / "seed_2" / "cf_bioemu2_sample-1.pdb").is_file()

    # Mode A: CM preflight parity (direct run_cf_bioemu2_conformational_mapping vs use_serve=True via CLI)
    preflight = tmp_path / "cm_preflight"
    (preflight / "request").mkdir(parents=True)
    blob_sha = hashlib.sha256(blob.read_bytes()).hexdigest()
    prov = tmp_path / "BUILD_PROVENANCE.json"
    prov.write_text(
        json.dumps({
            "schema": "bms.colabfold_cuda.build_provenance.v1",
            "upstream_repo": "https://github.com/sokrypton/colabfold-cuda",
            "upstream_commit": cf_bioemu2.COLABFOLD_CUDA_UPSTREAM_COMMIT,
            "upstream_modified": False,
            "ports": ["cf-af3", "cf-ef2", "cf-bioemu2", "cf-rfd4p"],
            "binary_sha256": {
                "cf-af3": "0" * 64,
                "cf-ef2": "1" * 64,
                "cf-bioemu2": "2" * 64,
                "cf-rfd4p": "3" * 64,
                "featurise": "4" * 64,
                "rfd4p-featurise": "5" * 64,
            },
        }),
        encoding="utf-8",
    )
    cm_request = {
        "schema_name": "cm_request",
        "schema_version": 1,
        "request_id": "00000000-0000-4000-8000-000000000001",
        "request_sha256": "c" * 64,
        "backend": "bioemu2_ensemble",
        "targets": [
            {"target_id": "target_alpha", "target_order": 0, "snapshot_sha256": "a" * 64},
            {"target_id": "target_beta", "target_order": 1, "snapshot_sha256": "b" * 64},
        ],
        "ordered_seeds": [10, 20],
        "samples_per_seed": 2,
        "feature_policy": {"mode": "no_msa", "templates_enabled": False},
        "bioemu2": {
            "mode": "equilibrium",
            "num_steps": 10,
            "sampler_preset": "default",
            "physicality_filter_mode": "no_filter",
            "compute_pairwise_rmsd": True,
        },
    }
    cm_snapshots = [
        {
            "schema_name": "cm_complex_snapshot",
            "schema_version": 1,
            "target_id": tid,
            "source_format": "mmcif",
            "source_sha256": sha,
            "entities": [
                {
                    "source_entity_id": "1",
                    "entity_type": "protein",
                    "sequence": "AGV",
                    "count": 1,
                    "ordered_instance_ids": ["A"],
                    "modifications": [],
                }
            ],
            "bonds": [],
            "instance_mappings": [
                {
                    "source_entity_id": "1",
                    "source_instance_id": "A",
                    "output_entity_id": "1",
                    "output_label_asym_id": "A",
                    "output_auth_asym_id": "A",
                }
            ],
        }
        for tid, sha in (("target_alpha", "a" * 64), ("target_beta", "b" * 64))
    ]
    exec_receipt = {
        "schema_name": "cm_bioemu2_execution_snapshot",
        "schema_version": 1,
        "runtime_backend": "colabfold_cuda",
        "checkpoint": {
            "snapshot_path": cf_bioemu2.COLABFOLD_CUDA_BIOEMU2_BLOB_RELPATH,
            "verified_snapshot": {"sha256": blob_sha},
        },
    }
    (preflight / "request" / "cm_request_v1.json").write_text(json.dumps(cm_request), encoding="utf-8")
    (preflight / "request" / "cm_complex_snapshots_v1.json").write_text(json.dumps(cm_snapshots), encoding="utf-8")
    (preflight / "cm_bioemu2_execution_snapshot_v1.json").write_text(json.dumps(exec_receipt), encoding="utf-8")

    cm_single_out = tmp_path / "cm_single_out"
    cf_bioemu2.run_cf_bioemu2_conformational_mapping(
        preflight_dir=preflight,
        cf_weights_root=tmp_path / "cf_weights",
        out_dir=cm_single_out,
        provenance_path=prov,
        featurise_bin=str(feat_bin),
        cf_bioemu2_bin=str(fold_bin),
        use_serve=False,
    )

    launch_log.unlink()
    cm_serve_out = tmp_path / "cm_serve_out"
    cm_manifest = tmp_path / "bioemu2_cm_manifest.json"
    cm_receipt = tmp_path / "bioemu2_cm_receipt.json"
    cm_manifest.write_text(
        json.dumps({
            "schema_name": sb.SCHEMA_MANIFEST,
            "schema_version": 1,
            "family": "bioemu2",
            "gpus": 1,
            "preflight_dir": str(preflight),
            "cf_weights_root": str(tmp_path / "cf_weights"),
            "out_dir": str(cm_serve_out),
            "provenance": str(prov),
            "bioemu2_featurise_bin": str(feat_bin),
            "cf_bioemu2_bin": str(fold_bin),
        }),
        encoding="utf-8",
    )
    subprocess.run(
        [sys.executable, str(LIB_DIR / "cf_serve_batch.py"), "--manifest", str(cm_manifest), "--receipt-out", str(cm_receipt)],
        check=True,
    )
    # 1 server launch for 2 targets × 2 seeds = 4 GPU runs!
    assert launch_log.read_text(encoding="utf-8").splitlines() == ["launch"]
    # Exact byte-for-byte parity on ledger, pairwise RMSD, and all sample PDBs!
    assert (cm_serve_out / "cm_bioemu2_coordinate_ledger_v1.jsonl").read_bytes() == (
        cm_single_out / "cm_bioemu2_coordinate_ledger_v1.jsonl"
    ).read_bytes()
    assert (cm_serve_out / cf_bioemu2.BIOEMU2_PAIRWISE_RMSD_FILENAME).read_bytes() == (
        cm_single_out / cf_bioemu2.BIOEMU2_PAIRWISE_RMSD_FILENAME
    ).read_bytes()
    assert _snapshot_tree_hashes(cm_serve_out / "runs") == _snapshot_tree_hashes(cm_single_out / "runs")


# ---------------------------------------------------------------------------
# 3. modules/antibody_batch.nf static R3 + R15 verification
# ---------------------------------------------------------------------------

def test_antibody_batch_nf_jit_cache_and_serve_batch_wiring() -> None:
    nf_text = (REPO_ROOT / "modules" / "antibody_batch.nf").read_text(encoding="utf-8")

    # R3: ZERO unconditional $PWD/$(pwd) overrides for JIT cache env vars
    forbidden_patterns = (
        r'export\s+NUMBA_CACHE_DIR="\$\(pwd\)',
        r'export\s+NUMBA_CACHE_DIR="\\?\$PWD/',
        r'export\s+TRITON_CACHE_DIR="\\?\$PWD/',
        r'export\s+TRITON_CACHE_DIR="\\?\$XDG_CACHE_HOME/',
        r'export\s+TORCH_EXTENSIONS_DIR="\\?\$PWD/',
        r'export\s+TORCHINDUCTOR_CACHE_DIR="\\?\$PWD/',
    )
    for pat in forbidden_patterns:
        assert not re.search(pat, nf_text), f"Found forbidden unconditional local JIT cache override matching {pat}"

    assert nf_text.count("scripts/lib/jit_cache.py") >= 3
    assert "--shell-exports" in nf_text

    # R15: all four multi-target batch validation processes wire cf_serve_batch.py + single-item/PyTorch fallbacks
    boltz_block = nf_text.split("process BatchBoltzValidation {", 1)[1].split("process AlignBoltzValidation {", 1)[0]
    assert "scripts/lib/cf_serve_batch.py" in boltz_block
    assert "scripts/run_cf_boltz2_adapter.py" in boltz_block
    assert "scripts/run_boltz_wrapper.py" in boltz_block
    assert '"family": "boltz2"' in boltz_block

    align_boltz_block = nf_text.split("process AlignBoltzValidation {", 1)[1].split("process BatchProtenixValidation {", 1)[0]
    assert 'pattern: "predictions/aligned_error/*.json"' in align_boltz_block

    protenix_block = nf_text.split("process BatchProtenixValidation {", 1)[1].split("process BatchESMFold2Validation {", 1)[0]
    assert "scripts/lib/cf_serve_batch.py" in protenix_block
    assert "scripts/run_cf_protenix_adapter.py" in protenix_block
    assert "scripts/run_protenix_inference.py" in protenix_block
    assert '"family": "protenix2"' in protenix_block

    ef2_block = nf_text.split("process BatchESMFold2Validation {", 1)[1].split("process BatchOpenDDEValidation {", 1)[0]
    assert "scripts/lib/cf_serve_batch.py" in ef2_block
    assert "run_cf_esmfold2_adapter.py" in ef2_block
    assert "scripts/run_esmfold2_batch.py" in ef2_block
    assert '"family": "ef2"' in ef2_block

    opendde_block = nf_text.split("process BatchOpenDDEValidation {", 1)[1].split("process BatchImmunogenicity {", 1)[0]
    assert "scripts/lib/cf_serve_batch.py" in opendde_block
    assert "scripts/run_cf_opendde_adapter.py" in opendde_block
    assert "scripts/run_opendde_inference.py" in opendde_block
    assert '"family": "opendde_v2"' in opendde_block
