"""Canonical bms.md.job.v3 stage documents and guided MDP stage compiler."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from collections.abc import Mapping
from typing import Any

NATIVE_JOB_SCHEMA = "bms.md.job.v3"
INPUT_FILE_FIELDS = ("structure", "coordinates", "topology", "tpr", "checkpoint", "index", "restraint_reference")
_GROMACS_MAX_SEED = 2_147_483_647


def replica_seed(base_seed: int, replica_index: int) -> int:
    if replica_index < 0:
        raise ValueError("replica_index must be >= 0")
    return ((int(base_seed) + replica_index - 1) % _GROMACS_MAX_SEED) + 1


def parse_mdp(text: str) -> dict[str, str]:
    """Import native MDP entries for editing in the same document as typed controls."""
    entries: dict[str, str] = {}
    for line in text.splitlines():
        entry = line.split(";", 1)[0].strip()
        if not entry:
            continue
        key, separator, value = entry.partition("=")
        key = key.strip()
        cleaned = value.strip()
        if not separator or key in entries or not cleaned:
            raise ValueError("MDP import requires one non-empty key=value entry per key")
        entries[key] = cleaned
    return entries


def render_mdp(entries: Mapping[str, Any]) -> str:
    """Render exactly the supplied non-empty MDP entries, leaving native semantics to grompp."""
    lines = []
    for key, value in entries.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", key):
            raise ValueError("MDP keys must be native option names")
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError("MDP values must be strings or numbers (use native yes/no strings)")
        if isinstance(value, str) and not value.strip():
            raise ValueError(f"MDP value for '{key}' cannot be empty; omit the key to use GROMACS defaults")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("MDP numeric values must be finite")
        if any(char in str(value) for char in "\r\n"):
            raise ValueError("MDP values must occupy one line")
        lines.append(f"{key} = {value}\n")
    return "".join(lines)


def _nstcalcenergy_for(nstenergy: int) -> int:
    """Return the largest divisor of nstenergy <= 100 so GROMACS nstenergy % nstcalcenergy == 0."""
    nstenergy = max(1, int(nstenergy))
    if nstenergy >= 100 and nstenergy % 100 == 0:
        return 100
    return math.gcd(100, nstenergy)


def _nonbonded_mdp(force_field_family: str) -> dict[str, Any]:
    family = str(force_field_family or "amber").strip().lower()
    if family.startswith("charmm"):
        # GROMACS 2025/2026 CHARMM36m requirements: force-switch 1.0->1.2 nm, DispCorr = no
        return {
            "cutoff-scheme": "Verlet",
            "nstlist": 20,
            "coulombtype": "PME",
            "rcoulomb": 1.2,
            "vdwtype": "Cut-off",
            "vdw-modifier": "force-switch",
            "rvdw-switch": 1.0,
            "rvdw": 1.2,
            "DispCorr": "no",
            "pbc": "xyz",
        }
    return {
        "cutoff-scheme": "Verlet",
        "nstlist": 20,
        "coulombtype": "PME",
        "rcoulomb": 1.0,
        "vdwtype": "Cut-off",
        "rvdw": 1.0,
        "DispCorr": "EnerPres",
        "pbc": "xyz",
    }


def build_guided_v3_stages(
    *,
    minimization_steps: int = 50000,
    minimization_emtol: float = 1000.0,
    nvt_steps: int = 50000,
    npt_steps: int = 50000,
    production_steps: int = 500000,
    timestep_fs: float = 2.0,
    temperature_k: float = 300.0,
    pressure_bar: float = 1.0,
    trajectory_interval_steps: int = 5000,
    energy_interval_steps: int = 1000,
    checkpoint_interval_minutes: float = 15.0,
    random_seed: int = 20260717,
    replica_index: int = 0,
    force_field_family: str = "amber",
    enable_minimization: bool = True,
    enable_nvt: bool = True,
    enable_npt: bool = True,
    enable_production: bool = True,
    hmr_enabled: bool = False,
) -> list[dict[str, Any]]:
    """Compile guided MD settings into an ordered bms.md.job.v3 stage list with sound GROMACS physics."""
    if timestep_fs <= 0:
        raise ValueError("timestep_fs must be positive")
    if timestep_fs > 2.0 and not hmr_enabled:
        raise ValueError("timestep_fs > 2.0 fs requires hydrogen mass repartitioning (HMR)")
    if timestep_fs > 4.0:
        raise ValueError("timestep_fs must be <= 4.0 fs")

    dt_ps = round(float(timestep_fs) / 1000.0, 6)
    nonbonded = _nonbonded_mdp(force_field_family)
    stages: list[dict[str, Any]] = []
    first_dynamics_emitted = False

    if enable_minimization and minimization_steps > 0:
        em_nb = {k: v for k, v in nonbonded.items() if k != "DispCorr"}
        stages.append(
            {
                "name": "minimization",
                "mdp": {
                    "integrator": "steep",
                    "nsteps": int(minimization_steps),
                    "emtol": float(minimization_emtol),
                    "emstep": 0.01,
                    **em_nb,
                    "constraints": "none",
                    "nstenergy": 100,
                    "nstcalcenergy": 100,
                    "nstlog": 100,
                },
            }
        )

    def _dynamics_common(steps: int, nstenergy: int, nstxout_compressed: int) -> dict[str, Any]:
        nonlocal first_dynamics_emitted
        nstenergy = max(1, int(nstenergy))
        nstcalcenergy = _nstcalcenergy_for(nstenergy)
        mdp: dict[str, Any] = {
            "integrator": "md",
            "dt": dt_ps,
            "nsteps": int(steps),
            **nonbonded,
            "constraints": "h-bonds",
            "constraint-algorithm": "lincs",
            "lincs-iter": 1,
            "lincs-order": 4,
            "tcoupl": "V-rescale",
            "tc-grps": "System",
            "tau-t": 1.0,
            "ref-t": float(temperature_k),
            "nstxout": 0,
            "nstvout": 0,
            "nstfout": 0,
            "nstxout-compressed": max(1, int(nstxout_compressed)),
            "compressed-x-grps": "System",
            "nstcalcenergy": nstcalcenergy,
            "nstenergy": nstenergy,
            "nstlog": nstenergy,
        }
        if not first_dynamics_emitted:
            mdp.update(
                {
                    "continuation": "no",
                    "gen-vel": "yes",
                    "gen-temp": float(temperature_k),
                    "gen-seed": replica_seed(random_seed, replica_index),
                }
            )
            first_dynamics_emitted = True
        else:
            mdp.update({"continuation": "yes", "gen-vel": "no"})
        return mdp

    if enable_nvt and nvt_steps > 0:
        nvt_nstenergy = max(1, int(nvt_steps) // 100)
        mdp = _dynamics_common(nvt_steps, nvt_nstenergy, max(1, int(nvt_steps) // 10))
        mdp.update({"define": "-DPOSRES", "pcoupl": "no"})
        stages.append({"name": "nvt", "mdp": mdp, "checkpoint_interval_minutes": 15.0})

    if enable_npt and npt_steps > 0:
        npt_nstenergy = max(1, int(npt_steps) // 100)
        mdp = _dynamics_common(npt_steps, npt_nstenergy, max(1, int(npt_steps) // 10))
        mdp.update(
            {
                "define": "-DPOSRES",
                "refcoord-scaling": "com",
                "pcoupl": "C-rescale",
                "pcoupltype": "isotropic",
                "tau-p": 5.0,
                "ref-p": float(pressure_bar),
                "compressibility": 4.5e-5,
            }
        )
        stages.append({"name": "npt", "mdp": mdp, "checkpoint_interval_minutes": 15.0})

    if enable_production and production_steps > 0:
        mdp = _dynamics_common(production_steps, energy_interval_steps, trajectory_interval_steps)
        mdp.update(
            {
                "pcoupl": "C-rescale",
                "pcoupltype": "isotropic",
                "tau-p": 5.0,
                "ref-p": float(pressure_bar),
                "compressibility": 4.5e-5,
            }
        )
        stages.append(
            {
                "name": "production",
                "mdp": mdp,
                "checkpoint_interval_minutes": float(checkpoint_interval_minutes),
            }
        )

    if not stages:
        raise ValueError("at least one MD stage must be enabled")
    return stages


def normalize_native_config(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize canonical bms.md.job.v3 documents."""
    config = copy.deepcopy(dict(raw))
    if config.get("engine") != "gromacs":
        raise ValueError("bms.md.job.v3 currently supports engine=gromacs")
    for field in ("job_id", "input", "stages", "execution"):
        if field not in config:
            raise ValueError(f"{field} is required")
    config.setdefault("replicas", 1)
    config.setdefault("random_seed", 20260717)
    for field in ("replicas", "random_seed"):
        if type(config[field]) is not int or config[field] < 1:
            raise ValueError(f"{field} must be >= 1")
    inputs = config["input"]
    if not isinstance(inputs, Mapping):
        raise ValueError("input must be an object")
    modes = (
        bool(inputs.get("structure")),
        bool(inputs.get("coordinates") and inputs.get("topology")),
        bool(inputs.get("tpr")),
    )
    if sum(modes) != 1:
        raise ValueError("input requires exactly one guided, prepared or compiled system")
    stages = config["stages"]
    if not isinstance(stages, list):
        raise ValueError("native stages must be an ordered list")
    if inputs.get("tpr") and stages:
        raise ValueError("compiled TPR input cannot be changed by stage MDP settings")
    if not inputs.get("tpr") and not stages:
        raise ValueError("non-TPR native jobs require at least one stage")
    names: set[str] = set()
    for stage in stages:
        if not isinstance(stage, Mapping):
            raise ValueError("each native stage must be an object")
        name = stage.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name) or name in names:
            raise ValueError("native stages require unique filesystem-safe names")
        names.add(name)
        if "mdp" in stage:
            if not isinstance(stage["mdp"], Mapping):
                raise ValueError("stage mdp must be an object")
            render_mdp(stage["mdp"])
        elif not stage.get("mdp_file"):
            raise ValueError("native stages require mdp or mdp_file")
    execution = config.get("execution")
    if not isinstance(execution, Mapping):
        raise ValueError("execution must be an object")
    execution_dict = dict(execution)
    execution_dict.setdefault("gpu_id", "0")
    execution_dict["gpu_id"] = str(execution_dict["gpu_id"])
    if "scheduler_gpu_id" in execution_dict and execution_dict["scheduler_gpu_id"] is not None:
        execution_dict["scheduler_gpu_id"] = str(execution_dict["scheduler_gpu_id"])
    execution_dict.setdefault("ntmpi", 1)
    execution_dict.setdefault("ntomp", 8)
    execution_dict.setdefault("gpu_offload", "auto")
    execution_dict.setdefault("pin", "auto")
    if execution_dict["gpu_offload"] not in {"auto", "full", "full_forces", "none"}:
        raise ValueError("execution.gpu_offload must be auto, full, full_forces, or none")
    if execution_dict["pin"] not in {"on", "off", "auto"}:
        raise ValueError("execution.pin must be on, off, or auto")
    config["execution"] = execution_dict

    windows = config.get("windows") or []
    ids: set[str] = set()
    for window in windows:
        identity = window.get("id")
        if not isinstance(identity, str) or not identity or identity in ids:
            raise ValueError("native windows require unique nonempty ids")
        ids.add(identity)
        if inputs.get("tpr") and window.get("coordinates"):
            raise ValueError("compiled TPR input cannot be changed by window coordinates")
        for name, entries in (window.get("mdp") or {}).items():
            if name not in names:
                raise ValueError("window MDP must name an existing stage")
            render_mdp(entries)
    return config


def lane_count(config: Mapping[str, Any]) -> int:
    return int(config["replicas"]) * ((len(config.get("windows") or []) or 1) if config.get("schema") == NATIVE_JOB_SCHEMA else 1)


def lane_config(config: Mapping[str, Any], replica_index: int) -> dict[str, Any]:
    """Resolve a window once into an ordinary engine replica document."""
    lane = copy.deepcopy(dict(config))
    windows = lane.get("windows")
    if config.get("schema") != NATIVE_JOB_SCHEMA or not windows:
        return lane
    lane.pop("windows")
    window_index, replicate_index = divmod(replica_index, int(config["replicas"]))
    window = windows[window_index]
    lane["replicas"] = lane_count(config)
    lane["window_id"] = window["id"]
    lane["replicate_index"] = replicate_index
    if window.get("coordinates"):
        for key in ("coordinates", "coordinates_sha256", "coordinates_bytes"):
            if key in window:
                lane["input"][key] = window[key]
    for stage in lane["stages"]:
        override = (window.get("mdp") or {}).get(stage["name"], {})
        if override:
            stage.setdefault("mdp", {}).update(override)
    return lane


def final_stage_name(config: Mapping[str, Any]) -> str:
    if config.get("schema") == NATIVE_JOB_SCHEMA and config.get("stages"):
        return config["stages"][-1]["name"]
    return "production"


def compatibility_key(config: Mapping[str, Any]) -> str:
    payload = {
        "engine": config.get("engine"),
        "engine_runtime": config.get("engine_runtime"),
        "chemistry": config.get("chemistry"),
        "protocol": config.get("protocol"),
        "input_hashes": {
            key: value for key, value in (config.get("input") or {}).items() if key.endswith("_sha256")
        },
    }
    if config.get("schema") == NATIVE_JOB_SCHEMA:
        payload.update(
            stages=config["stages"],
            window_id=config.get("window_id"),
            topology_closure=(config.get("input") or {}).get("topology_closure", {}).get("files"),
        )
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
