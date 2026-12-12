from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from ._io import canonical_digest, sha256_file, write_json_atomic
from .native_config import compatibility_key, final_stage_name

# Match top-level checkpoint header lines only (avoid inner history/state arrays).
_TOP_STEP = re.compile(r"^step\s*=\s*(-?\d+)\s*$")
_TOP_TIME = re.compile(r"^t\s*=\s*([-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)\s*$")


def _parse_checkpoint_header(gmx_binary: str, checkpoint: Path, cwd: Path) -> tuple[int, float]:
    """Stream `gmx dump -cp` and stop as soon as top-level step and time header lines are parsed."""
    step: int | None = None
    time_ps: float | None = None
    with subprocess.Popen(
        [gmx_binary, "dump", "-cp", str(checkpoint)],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    ) as proc:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if step is None:
                m = _TOP_STEP.match(line)
                if m:
                    step = int(m.group(1))
            if time_ps is None:
                m = _TOP_TIME.match(line)
                if m:
                    time_ps = float(m.group(1))
            if step is not None and time_ps is not None:
                proc.terminate()
                break
        rc = proc.wait()
    if step is None or time_ps is None:
        if rc != 0:
            raise RuntimeError(f"GROMACS could not read checkpoint {checkpoint.name}")
        raise RuntimeError(f"GROMACS checkpoint metadata is incomplete for {checkpoint.name}")
    return step, time_ps


def write_checkpoint_receipt(
    *,
    config_path: Path,
    output_dir: Path,
    gmx_binary: str = "gmx",
    minimum_mtime_ns: int | None = None,
) -> Path:
    config_path = Path(config_path).expanduser().resolve(strict=True)
    output_dir = Path(output_dir).expanduser().resolve(strict=True)
    config = json.loads(config_path.read_text(encoding="utf-8"))
    stage = final_stage_name(config)
    checkpoint = output_dir / stage / f"{stage}.cpt"
    if (
        not checkpoint.is_file()
        or checkpoint.is_symlink()
        or checkpoint.parent.is_symlink()
        or (minimum_mtime_ns is not None and checkpoint.stat().st_mtime_ns < minimum_mtime_ns)
    ):
        if minimum_mtime_ns is not None:
            raise RuntimeError("no GROMACS production checkpoint was updated after the pause request")
        raise RuntimeError("no GROMACS production checkpoint was produced")
    relative_path = checkpoint.relative_to(output_dir).as_posix()
    step, time_ps = _parse_checkpoint_header(gmx_binary, checkpoint, output_dir)

    receipt: dict[str, Any] = {
        "schema": "bms.md.checkpoint-receipt.v1",
        "checkpoint_path": relative_path,
        "sha256": sha256_file(checkpoint),
        "bytes": checkpoint.stat().st_size,
        "step": step,
        "time_ps": time_ps,
        "execution_plan_sha256": canonical_digest(config),
        "compatibility_key": compatibility_key(config),
    }
    if config.get("schema") == "bms.md.job.v3":
        receipt.update(job_schema=config["schema"], native_stage=stage)
    receipt_path = output_dir / "md-checkpoint-receipt.json"
    write_json_atomic(receipt_path, receipt, indent=2)
    return receipt_path
