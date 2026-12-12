from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from ._io import sha256_file
from .contract import normalize_job_config
from .native_config import build_guided_v3_stages, render_mdp as render_native_mdp, replica_seed

STAGE_LEDGER_SCHEMA = "bms.md.stage-ledger.v1"


def render_mdp(stage_name: str, job_config: Mapping[str, Any], replica_index: int) -> str:
    """Render an MDP block for a stage in bms.md.job.v3 (or legacy v1/v2) configs."""
    config = normalize_job_config(job_config)
    if replica_index < 0 or replica_index >= config["replicas"]:
        raise ValueError("replica_index is outside configured replica range")
    if config.get("schema") == "bms.md.job.v3":
        stage = next((s for s in config["stages"] if s["name"] == stage_name), None)
        if stage is None:
            raise ValueError(f"unsupported MD stage: {stage_name}")
        return render_native_mdp(stage["mdp"])
    if stage_name not in config["stages"]:
        raise ValueError(f"unsupported MD stage: {stage_name}")
    stages = config["stages"]
    prod = stages["production"]
    family = str((config.get("chemistry") or {}).get("family") or "amber")
    compiled = build_guided_v3_stages(
        minimization_steps=int(stages["minimization"].get("steps", 50000)),
        minimization_emtol=float(stages["minimization"].get("force_tolerance_kj_mol_nm", 1000.0)),
        nvt_steps=int(stages["nvt"].get("steps", 50000)),
        npt_steps=int(stages["npt"].get("steps", 50000)),
        production_steps=int(prod.get("steps", 500000)),
        timestep_fs=float(prod.get("timestep_fs", 2.0)),
        temperature_k=float(stages[stage_name].get("temperature_k", prod.get("temperature_k", 300.0))),
        pressure_bar=float(stages[stage_name].get("pressure_bar", prod.get("pressure_bar", 1.0))),
        trajectory_interval_steps=int(prod.get("trajectory_interval_steps", 5000)),
        energy_interval_steps=int(prod.get("energy_interval_steps", 1000)),
        checkpoint_interval_minutes=float(prod.get("checkpoint_interval_minutes", 15.0)),
        random_seed=int(config["random_seed"]),
        replica_index=replica_index,
        force_field_family=family,
        enable_minimization=bool(stages["minimization"].get("enabled", True)),
        enable_nvt=bool(stages["nvt"].get("enabled", True)),
        enable_npt=bool(stages["npt"].get("enabled", True)),
        enable_production=bool(prod.get("enabled", True)),
    )
    match = next((s for s in compiled if s["name"] == stage_name), None)
    if match is None:
        raise ValueError(f"MD stage is disabled: {stage_name}")
    return render_native_mdp(match["mdp"])


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StageLedger:
    def __init__(self, path: Path):
        self.path = Path(path)

    def _read(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"schema": STAGE_LEDGER_SCHEMA, "stages": {}}
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if data.get("schema") != STAGE_LEDGER_SCHEMA or not isinstance(data.get("stages"), dict):
            raise RuntimeError(f"invalid MD stage ledger: {self.path}")
        return data

    def _write(self, data: Mapping[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        temp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temp, self.path)

    def preparation_key(self, config: Mapping[str, Any]) -> str:
        if config.get("schema") != "bms.md.job.v3":
            return "preparation"
        key = "internal:preparation"
        data = self._read()
        stages = data["stages"]
        command = stages.get("preparation", {}).get("command", [])
        if key not in stages and (command[:1] == ["consume-immutable-bundle"] or command[1:2] == ["pdb2gmx"]):
            stages[key] = stages.pop("preparation")
            self._write(data)
        return key

    def mark_running(self, stage_name: str, command: Sequence[str]) -> None:
        data = self._read()
        data["stages"][stage_name] = {
            "status": "running",
            "started_at": _utc_now(),
            "command": list(command),
        }
        self._write(data)

    def mark_completed(
        self,
        stage_name: str,
        artifacts: Sequence[Path],
        *,
        performance: Mapping[str, Any] | None = None,
    ) -> None:
        records = []
        for artifact in artifacts:
            path = Path(artifact)
            if not path.is_file():
                raise RuntimeError(f"cannot complete {stage_name}; artifact is missing: {path}")
            records.append(
                {
                    "path": str(path.resolve()),
                    "bytes": path.stat().st_size,
                    "sha256": sha256_file(path, reject_symlink=False),
                }
            )
        data = self._read()
        previous = data["stages"].get(stage_name, {})
        data["stages"][stage_name] = {
            **previous,
            "status": "completed",
            "completed_at": _utc_now(),
            "artifacts": records,
            "performance": dict(performance or {}),
        }
        self._write(data)

    def mark_failed(self, stage_name: str, error: str) -> None:
        data = self._read()
        previous = data["stages"].get(stage_name, {})
        data["stages"][stage_name] = {
            **previous,
            "status": "failed",
            "failed_at": _utc_now(),
            "error": str(error),
        }
        self._write(data)

    def is_complete(self, stage_name: str, required_artifacts: Sequence[Path]) -> bool:
        stage = self._read()["stages"].get(stage_name, {})
        if stage.get("status") != "completed":
            return False
        recorded = {entry.get("path"): entry for entry in stage.get("artifacts", [])}
        for artifact in required_artifacts:
            path = Path(artifact)
            entry = recorded.get(str(path.resolve()))
            if not path.is_file() or not entry:
                return False
            if path.stat().st_size != entry.get("bytes") or sha256_file(path, reject_symlink=False) != entry.get("sha256"):
                return False
        return True

    def snapshot(self) -> dict[str, Any]:
        return self._read()


def assert_minimization_converged(log_text: str) -> None:
    normalized = " ".join(str(log_text).lower().split())
    if "did not converge to fmax" in normalized:
        raise RuntimeError("energy minimization did not converge to the configured Fmax")
    if "converged to fmax" not in normalized:
        raise RuntimeError("energy minimization convergence could not be verified from the GROMACS log")


def parse_gromacs_performance(log_text: str) -> dict[str, float]:
    performance = re.search(r"^Performance:\s+([0-9.]+)\s+([0-9.]+)", log_text, re.MULTILINE)
    wall = re.search(r"^\s*Time:\s+[0-9.]+\s+([0-9.]+)\s+[0-9.]+", log_text, re.MULTILINE)
    result: dict[str, float] = {}
    if performance:
        result["ns_per_day"] = float(performance.group(1))
        result["hours_per_ns"] = float(performance.group(2))
    if wall:
        result["wall_seconds"] = float(wall.group(1))
    return result


__all__ = [
    "STAGE_LEDGER_SCHEMA",
    "StageLedger",
    "assert_minimization_converged",
    "parse_gromacs_performance",
    "render_mdp",
    "replica_seed",
]
