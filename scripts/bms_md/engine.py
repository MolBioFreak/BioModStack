"""Unified, engine-extensible MD replica execution runner (GROMACS 2026.2 + future OpenMM)."""
from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
from collections import deque
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence

from ._io import sha256_file, write_json_atomic
from .chemistry.prepare import (
    STATIC_PROTONATION_SCHEMA,
    preparation_owner,
    profile_preparation_owner,
    retain_prepared_file,
    verify_gromacs_energy_parity,
    verify_preparation_bundle,
    verify_static_protonation_bundle,
)
from .contract import (
    _DEFAULT_CONFIG,
    build_run_manifest,
    prepare_verified_worker_inputs,
    write_atom_order_manifest,
)
from .cuda_contract import assert_single_cuda_device
from .gromacs import assert_cuda_enabled, build_mdrun_command
from .native_config import build_guided_v3_stages, render_mdp, replica_seed
from .runner import StageLedger, assert_minimization_converged, parse_gromacs_performance

_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_FOUR_POINT_WATERS = frozenset({"opc", "tip4p", "tip4pew", "tip4p-ew", "tip4p2005"})
_MINIMIZERS = frozenset({"steep", "cg", "l-bfgs"})
CPHMD_SITES_SCHEMA = "bms.md.cphmd-sites.v1"
_PHBUILDER_GROUP_MAP: dict[str, str] = {
    "ASP": "ASPT",
    "ASPT": "ASPT",
    "GLU": "GLUT",
    "GLUT": "GLUT",
    "HIS": "HSPT",
    "HSPT": "HSPT",
    "LYS": "LYST",
    "LYST": "LYST",
    "ARG": "ARGT",
    "ARGT": "ARGT",
    "CYS": "CYST",
    "CYST": "CYST",
    "TYR": "TYRT",
    "TYRT": "TYRT",
}
_PHBUILDER_RESNAME_MAP: dict[str, str] = {
    "ASPT": "ASP",
    "ASHT": "ASP",
    "GLUT": "GLU",
    "GLHT": "GLU",
    "HSPT": "HIS",
    "HIPT": "HIS",
    "HIET": "HIS",
    "HIDT": "HIS",
    "HSET": "HIS",
    "HSDT": "HIS",
    "LYST": "LYS",
    "ARGT": "ARG",
    "CYST": "CYS",
    "TYRT": "TYR",
}
_FMM_TITRATABLE_FLAGS: dict[str, str] = {
    "ASP": "-ldasp",
    "GLU": "-ldglu",
    "HIS": "-ldhis",
    "LYS": "-ldlys",
    "TYR": "-ldtyr",
}
_FMM_RESTYPE_MAP: dict[str, str] = {
    "ASPARTICACID": "ASP",
    "GLUTAMICACID": "GLU",
    "HISTIDINE": "HIS",
    "LYSINE": "LYS",
    "TYROSINE": "TYR",
    "ASPL": "ASP",
    "GLUL": "GLU",
    "HISL": "HIS",
    "LYSL": "LYS",
    "TYRL": "TYR",
}


class MDEngine(Protocol):
    """Minimal engine interface (GromacsEngine today; OpenMMEngine drops in cleanly later)."""

    name: str

    def run_replica(
        self,
        config: Mapping[str, Any],
        *,
        config_path: Path,
        output_dir: Path,
        replica_index: int,
        preparation_bundle: Path | None = None,
        resume_checkpoint: Path | None = None,
    ) -> Path: ...


def _portable_stage_snapshot(stages: Mapping[str, Any], output_dir: Path) -> dict[str, Any]:
    portable = json.loads(json.dumps(stages))
    root = output_dir.resolve()
    for stage_name, stage in portable.items():
        for artifact in stage.get("artifacts", []):
            path = Path(artifact["path"]).resolve()
            try:
                artifact["path"] = str(path.relative_to(root))
            except ValueError as exc:
                raise RuntimeError(
                    f"stage {stage_name} artifact escapes the replica output directory: {path}"
                ) from exc
    return portable


def _run_command(
    command: Sequence[str],
    *,
    cwd: Path,
    log_path: Path,
    stdin_text: str | None = None,
) -> str:
    cwd.mkdir(parents=True, exist_ok=True)
    process = subprocess.run(
        list(command),
        cwd=cwd,
        input=stdin_text,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(process.stdout, encoding="utf-8")
    if process.returncode != 0:
        excerpt = "\n".join(process.stdout.splitlines()[-30:])
        raise RuntimeError(
            f"MD command failed with exit code {process.returncode}: {' '.join(command)}\n{excerpt}"
        )
    return process.stdout


def _resolve_input_path(raw_path: str, config_path: Path) -> Path:
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = config_path.parent / path
    path = path.resolve()
    if not path.is_file():
        raise ValueError(f"MD input file does not exist: {path}")
    return path


def _version_summary(version_output: str) -> str:
    match = re.search(r"^GROMACS version:\s*(.+)$", version_output, re.MULTILINE)
    return match.group(1).strip() if match else version_output.strip().splitlines()[0]


def _solvent_coordinates_for(water_model: str, explicit: str | None = None) -> str:
    model = str(water_model or "").strip().lower()
    if model in _FOUR_POINT_WATERS:
        # 4-point water models MUST use a 4-site water coordinate template (tip4p.gro), never spc216.gro.
        if explicit and explicit != "spc216.gro":
            return explicit
        return "tip4p.gro"
    # 3-point water models MUST NOT inherit the 4-site default template (tip4p.gro), which adds an extra virtual site
    # per SOL residue and fails gmx grompp with a coordinate/topology atom-count mismatch.
    if explicit and explicit != "tip4p.gro":
        return explicit
    return "spc216.gro"


def read_xtc_frame_map(trajectory: Path, replica: int) -> dict[str, Any]:
    """Read XTC frame headers directly in O(N_frames) seeks without decompressing coordinates.

    Supports both classic XTC (magic 1995) and XTC 2023 (magic 2023, 64-bit step/size).
    """
    frames: list[dict[str, Any]] = []
    atom_count: int | None = None
    with trajectory.open("rb") as fh:
        while True:
            head = fh.read(8)
            if not head:
                break
            if len(head) < 8:
                raise RuntimeError("truncated XTC frame header")
            magic, natoms = struct.unpack(">ii", head)
            if magic == 1995:
                step, time_ps = struct.unpack(">if", fh.read(8))
                is_64 = False
            elif magic == 2023:
                step, time_ps = struct.unpack(">qf", fh.read(12))
                is_64 = True
            else:
                raise RuntimeError(f"unexpected XTC magic number: {magic}")
            atom_count = natoms
            # Skip 3x3 float32 box (36 bytes) + lsize int32 (4 bytes)
            box_and_lsize = fh.read(40)
            if len(box_and_lsize) < 40:
                raise RuntimeError("truncated XTC box header")
            if natoms <= 9:
                skip = natoms * 12
            else:
                # Skip precision(4) + minint(12) + maxint(12) + smallidx(4) = 32 bytes
                if len(fh.read(32)) < 32:
                    raise RuntimeError("truncated XTC compression header")
                size_bytes = fh.read(8 if is_64 else 4)
                if len(size_bytes) < (8 if is_64 else 4):
                    raise RuntimeError("truncated XTC compressed payload length")
                (nbytes,) = struct.unpack(">q" if is_64 else ">i", size_bytes)
                if nbytes < 0:
                    raise RuntimeError("negative XTC compressed frame size")
                skip = (nbytes + 3) & ~3
            fh.seek(skip, os.SEEK_CUR)
            frames.append(
                {
                    "display_frame": len(frames),
                    "source_frame": len(frames),
                    "step": int(step),
                    "time_ps": float(round(time_ps, 6)),
                }
            )
    return {
        "schema": "bms.md.trajectory-frame-map.v1",
        "replica": replica,
        "trajectory_sha256": sha256_file(trajectory, reject_symlink=False),
        "frames": frames,
        "atom_count": atom_count,
    }


def build_frame_map(gmx: str, trajectory: Path, replica: int) -> dict[str, Any]:
    """Fast binary frame-map for .xtc; streaming gmx dump fallback for .trr."""
    if trajectory.suffix.lower() == ".xtc":
        return read_xtc_frame_map(trajectory, replica)
    frames = []
    atom_count = None
    pending = None
    source_frame = 0
    with subprocess.Popen(
        [gmx, "dump", "-f", str(trajectory)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
    ) as process:
        assert process.stdout is not None
        for line in process.stdout:
            header = re.search(r"\bframe\s+(\d+):", line)
            if header:
                source_frame = int(header[1])
                pending = None
            atoms = re.search(r"\bnatoms\s*=\s*(\d+)", line)
            if atoms:
                atom_count = int(atoms[1])
            step = re.search(r"\bstep\s*=\s*(-?\d+)", line)
            time_match = re.search(r"\btime\s*=\s*(" + _NUMBER + r")", line)
            if step and time_match:
                pending = {"source_frame": source_frame, "step": int(step[1]), "time_ps": float(time_match[1])}
            if pending is not None and re.match(r"\s*x \(\d+x3\):", line):
                frames.append({"display_frame": len(frames), **pending})
                pending = None
        returncode = process.wait()
    if returncode:
        raise RuntimeError(f"GROMACS trajectory dump failed with exit code {returncode}")
    return {
        "schema": "bms.md.trajectory-frame-map.v1",
        "replica": replica,
        "trajectory_sha256": sha256_file(trajectory, reject_symlink=False),
        "frames": frames,
        "atom_count": atom_count,
    }


def _ions_mdp() -> str:
    return (
        "integrator = steep\nnsteps = 500\nemtol = 1000.0\ncutoff-scheme = Verlet\n"
        "nstlist = 20\ncoulombtype = PME\nrcoulomb = 1.0\nvdwtype = Cut-off\nrvdw = 1.0\n"
        "constraints = none\npbc = xyz\n"
    )


def _mdp_has_posres(mdp: Mapping[str, Any] | None) -> bool:
    if not isinstance(mdp, Mapping):
        return False
    for key, value in mdp.items():
        if key.lower().replace("_", "-") == "define" and "POSRES" in str(value):
            return True
    return False


def _mdp_lookup(mdp: Mapping[str, Any] | None, target_key: str) -> Any:
    if not isinstance(mdp, Mapping):
        return None
    norm = target_key.lower().replace("_", "-")
    for key, value in mdp.items():
        if key.lower().replace("_", "-") == norm:
            return value
    return None


def _apply_replica_seed(mdp: Mapping[str, Any], base_seed: int, replica_index: int, replicas: int) -> dict[str, Any]:
    """Ensure independent replicas receive distinct deterministic velocity seeds when gen-vel=yes."""
    updated = dict(mdp)
    if replicas <= 1:
        return updated
    gen_vel = str(_mdp_lookup(updated, "gen-vel") or "").strip().lower()
    if gen_vel == "yes":
        seed_key = next((k for k in updated if k.lower().replace("_", "-") == "gen-seed"), "gen-seed")
        updated[seed_key] = replica_seed(base_seed, replica_index)
    return updated


def _stage_list_for_config(config: Mapping[str, Any], replica_index: int) -> list[dict[str, Any]]:
    """Convert either canonical bms.md.job.v3 or legacy v1/v2 stage dicts into one ordered v3 stage list."""
    if config.get("schema") == "bms.md.job.v3":
        if config.get("input", {}).get("tpr"):
            return [{"name": "production"}]
        return [dict(stage) for stage in config["stages"]]
    stages = config["stages"]
    prod = stages["production"]
    family = str((config.get("chemistry") or {}).get("family") or "amber")
    return build_guided_v3_stages(
        minimization_steps=int(stages["minimization"].get("steps", 50000)),
        minimization_emtol=float(stages["minimization"].get("force_tolerance_kj_mol_nm", 1000.0)),
        nvt_steps=int(stages["nvt"].get("steps", 50000)),
        npt_steps=int(stages["npt"].get("steps", 50000)),
        production_steps=int(prod.get("steps", 500000)),
        timestep_fs=float(prod.get("timestep_fs", 2.0)),
        temperature_k=float(prod.get("temperature_k", 300.0)),
        pressure_bar=float(prod.get("pressure_bar", 1.0)),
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


def _apply_resume_checkpoint(
    resume_checkpoint: Path,
    output_dir: Path,
    allowed_stages: set[str],
    final_stage: str,
) -> None:
    resume_checkpoint = Path(resume_checkpoint).expanduser().resolve(strict=True)
    try:
        resume_relative = resume_checkpoint.relative_to(output_dir)
    except ValueError as exc:
        raise ValueError("resume checkpoint must belong to the resumed replica output") from exc
    canonical_stage_checkpoint = (
        len(resume_relative.parts) == 2
        and resume_relative.parts[0] in allowed_stages
        and resume_relative.name == f"{resume_relative.parts[0]}.cpt"
    )
    immutable_snapshot = False
    if (
        len(resume_relative.parts) == 3
        and resume_relative.parts[0] == ".bms-checkpoints"
        and re.fullmatch(r"[0-9a-f]{64}\.cpt", resume_relative.name) is not None
    ):
        immutable_snapshot = sha256_file(resume_checkpoint) == resume_checkpoint.stem
    if not canonical_stage_checkpoint and not immutable_snapshot:
        raise ValueError(
            "resume checkpoint path does not match a canonical stage checkpoint or immutable snapshot"
        )
    if immutable_snapshot:
        canonical_resume = output_dir / final_stage / f"{final_stage}.cpt"
        canonical_resume.parent.mkdir(parents=True, exist_ok=True)
        previous_mode = canonical_resume.stat().st_mode & 0o777 if canonical_resume.exists() else 0o664
        temporary_resume = canonical_resume.with_suffix(".cpt.resume.tmp")
        shutil.copyfile(resume_checkpoint, temporary_resume)
        os.chmod(temporary_resume, previous_mode)
        os.replace(temporary_resume, canonical_resume)


def _fmm_genion_mdp() -> str:
    return (
        "integrator = steep\nnsteps = 500\nemtol = 1000.0\ncutoff-scheme = Verlet\n"
        "nstlist = 20\ncoulombtype = PME\nrcoulomb = 1.2\nvdwtype = Cut-off\nrvdw = 1.2\n"
        "constraints = none\npbc = xyz\n"
        "constantph-enable = yes\nconstantph-mode = genion\n"
    )


def _cphmd_backend_for_config(config: Mapping[str, Any]) -> str | None:
    prep = config.get("preparation")
    if isinstance(prep, Mapping):
        cph = prep.get("constant_ph")
        if isinstance(cph, Mapping):
            backend = str(cph.get("backend") or "").strip().lower()
            if backend in {"phbuilder", "fmm"}:
                return backend
    owner = preparation_owner(dict(config))
    if owner == "cphmd_phbuilder":
        return "phbuilder"
    if owner == "cphmd_fmm":
        return "fmm"
    pid = (config.get("chemistry") or {}).get("profile_id")
    profile_owner = profile_preparation_owner(pid) if pid else None
    if profile_owner == "cphmd_phbuilder":
        return "phbuilder"
    if profile_owner == "cphmd_fmm":
        return "fmm"
    return None


def _cphmd_target_ph(config: Mapping[str, Any]) -> float:
    prep = config.get("preparation")
    if isinstance(prep, Mapping):
        cph = prep.get("constant_ph")
        if isinstance(cph, Mapping) and cph.get("ph") is not None:
            return float(cph["ph"])
        if prep.get("ph") is not None:
            return float(prep["ph"])
    return 7.0


def _gro_max_span_nm(gro_path: Path) -> float | None:
    try:
        lines = gro_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if len(lines) < 4:
        return None
    try:
        natoms = int(lines[1].strip())
    except ValueError:
        return None
    if natoms < 2 or len(lines) < natoms + 3:
        return None
    xs: list[float] = []
    ys: list[float] = []
    zs: list[float] = []
    for line in lines[2 : 2 + natoms]:
        if len(line) < 44:
            continue
        try:
            xs.append(float(line[20:28]))
            ys.append(float(line[28:36]))
            zs.append(float(line[36:44]))
        except ValueError:
            continue
    if len(xs) < 2:
        return None
    return max(max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs))


def _parse_mdp_tolerant(text: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    norm_to_key: dict[str, str] = {}
    for line in text.splitlines():
        body = line.split(";", 1)[0].strip()
        if not body or "=" not in body:
            continue
        raw_key, _, raw_val = body.partition("=")
        key = raw_key.strip()
        val = raw_val.strip()
        if not key or not val:
            continue
        norm = key.lower().replace("_", "-")
        existing = norm_to_key.get(norm)
        if existing is not None:
            entries[existing] = val
        else:
            entries[key] = val
            norm_to_key[norm] = key
    return entries


def _select_phbuilder_template_mdp(
    system_dir: Path,
    stage_name: str,
    stage_mdp: Mapping[str, Any] | None,
) -> Path | None:
    available = {p.name.lower(): p for p in system_dir.glob("*.mdp") if p.is_file()}
    if not available:
        return None
    raw_int = str(_mdp_lookup(stage_mdp, "integrator") or "").strip().lower()
    lower_name = stage_name.strip().lower()
    if raw_int in _MINIMIZERS or lower_name in {"em", "min", "minimization", "minimize"}:
        order = ("em.mdp", "md.mdp")
    elif lower_name.startswith("nvt"):
        order = ("nvt.mdp", "eq.mdp", "md.mdp")
    elif lower_name.startswith("npt"):
        order = ("npt.mdp", "eq.mdp", "md.mdp")
    else:
        order = ("md.mdp", "npt.mdp", "nvt.mdp", "eq.mdp")
    for candidate in order:
        if candidate in available:
            return available[candidate]
    return None


def _merge_phbuilder_mdp(
    template_text: str,
    stage_mdp: Mapping[str, Any],
    *,
    cph_ph: float | None = None,
) -> dict[str, Any]:
    """Preserve phbuilder CpHMD MDP sections while merging stage nsteps/dt/output/seed settings."""
    merged: dict[str, Any] = dict(_parse_mdp_tolerant(template_text))
    norm_to_key = {k.lower().replace("_", "-"): k for k in merged}
    stage_has_tc_grps = _mdp_lookup(stage_mdp, "tc-grps") is not None
    template_tc_grps = str(merged[norm_to_key["tc-grps"]]).split() if "tc-grps" in norm_to_key else []

    for key, value in stage_mdp.items():
        norm = key.lower().replace("_", "-")
        adjusted = value
        if (
            norm in {"ref-t", "tau-t"}
            and not stage_has_tc_grps
            and len(template_tc_grps) > 1
            and len(str(value).split()) == 1
        ):
            adjusted = " ".join([str(value)] * len(template_tc_grps))
        existing = norm_to_key.get(norm)
        if existing is not None:
            merged[existing] = adjusted
        else:
            merged[key] = adjusted
            norm_to_key[norm] = key

    if (
        cph_ph is not None
        and "lambda-dynamics" in norm_to_key
        and _mdp_lookup(stage_mdp, "lambda-dynamics-simulation-ph") is None
    ):
        ph_key = norm_to_key.get("lambda-dynamics-simulation-ph", "lambda-dynamics-simulation-ph")
        merged[ph_key] = float(cph_ph)
    return merged


def _apply_fmm_stage_mdp_defaults(
    mdp: Mapping[str, Any],
    config: Mapping[str, Any],
    *,
    is_minimizer: bool,
) -> dict[str, Any]:
    updated = dict(mdp)
    if is_minimizer:
        return updated
    explicit_enable = _mdp_lookup(updated, "constantph-enable")
    if explicit_enable is not None and str(explicit_enable).strip().lower() == "no":
        return updated
    cph = (config.get("preparation") or {}).get("constant_ph") or {}
    defaults: list[tuple[str, Any]] = [
        ("lambda-updater-enable", "yes"),
        ("constantph-enable", "yes"),
        ("constantph-mode", "dynamics"),
        ("constantph-fixed-ph", _cphmd_target_ph(config)),
    ]
    if cph.get("lambda_output_steps") is not None:
        defaults.append(("constantph-nstout", int(cph["lambda_output_steps"])))
    if cph.get("fmm_tree_depth") is not None:
        defaults.append(("fmm-override-tree-depth", int(cph["fmm_tree_depth"])))
    if cph.get("fmm_multipole_order") is not None:
        defaults.append(("fmm-override-multipole-order", int(cph["fmm_multipole_order"])))
    for key, val in defaults:
        if _mdp_lookup(updated, key) is None:
            updated[key] = val
    coul_key = next((k for k in updated if k.lower().replace("_", "-") == "coulombtype"), "coulombtype")
    if str(updated.get(coul_key) or "").strip().lower() in {"", "pme"}:
        updated[coul_key] = "FMM"
    return updated


def _parse_phbuilder_phrecord(phrecord_path: Path, ph: float) -> dict[str, Any]:
    """Parse phbuilder phrecord.dat into canonical bms.md.cphmd-sites.v1 manifest."""
    sites: list[dict[str, Any]] = []
    next_coord = 1
    if phrecord_path.is_file():
        for raw_line in phrecord_path.read_text(encoding="utf-8", errors="replace").splitlines():
            body = raw_line.split("#", 1)[0].split(";", 1)[0].strip()
            if not body:
                continue
            tokens = [tok.strip(",") for tok in body.split() if tok.strip(",")]
            if len(tokens) < 2:
                continue
            if tokens[0].lower() in {"resname", "residue", "group", "site", "index"}:
                continue
            raw_resname = ""
            resid: int | None = None
            chain = ""
            lambda_tokens: list[str] = []
            if ":" in tokens[0]:
                # Colon format: A:18 ASPT 1.0 or A:18:ASPT 1.0
                parts = tokens[0].split(":")
                if len(parts) >= 2 and parts[1].lstrip("-").isdigit():
                    chain = "" if parts[0] in {"_", "-"} else parts[0]
                    resid = int(parts[1])
                    if len(parts) >= 3 and parts[2]:
                        raw_resname = parts[2].upper()
                        lambda_tokens = tokens[1:]
                    elif len(tokens) >= 2:
                        raw_resname = tokens[1].upper()
                        lambda_tokens = tokens[2:]
            elif tokens[0].lstrip("-").isdigit() and len(tokens) >= 2:
                resid = int(tokens[0])
                raw_resname = tokens[1].upper()
                if len(tokens) >= 3 and not re.fullmatch(r"[-+]?[0-9]+(?:[.][0-9]+)?", tokens[2]):
                    chain = "" if tokens[2] in {"_", "-"} else tokens[2]
                    lambda_tokens = tokens[3:]
                else:
                    lambda_tokens = tokens[2:]
            elif len(tokens) >= 2 and tokens[1].lstrip("-").isdigit():
                raw_resname = tokens[0].upper()
                resid = int(tokens[1])
                if len(tokens) >= 3 and not re.fullmatch(r"[-+]?[0-9]+(?:[.][0-9]+)?", tokens[2]):
                    chain = "" if tokens[2] in {"_", "-"} else tokens[2]
                    lambda_tokens = tokens[3:]
                else:
                    lambda_tokens = tokens[2:]
            else:
                continue

            if not raw_resname:
                continue
            if raw_resname.startswith("BUF") or raw_resname in {"SOL", "WAT", "HOH", "NA", "CL", "K", "MG", "CA", "ZN"}:
                continue
            numeric_lambdas = [t for t in lambda_tokens if re.fullmatch(r"[-+]?[0-9]+(?:[.][0-9]+)?", t)]
            if not numeric_lambdas:
                continue
            resname = _PHBUILDER_RESNAME_MAP.get(raw_resname, raw_resname)
            is_histidine = raw_resname in {"HSPT", "HIPT"} or resname in {"HIS", "HSD", "HSE", "HSP", "HID", "HIE", "HIP"}
            n_coords = 3 if (is_histidine or len(numeric_lambdas) == 3) else 1
            coord_indices = list(range(next_coord, next_coord + n_coords))
            next_coord += n_coords
            label_base = f"{resname}{resid}" if resid is not None else resname
            label = f"{chain}:{label_base}" if chain else label_base
            sites.append(
                {
                    "index": len(sites),
                    "coord_indices": coord_indices,
                    "resname": resname,
                    "resid": resid,
                    "chain": chain,
                    "label": label,
                    "is_histidine": is_histidine,
                }
            )
    return {
        "schema": CPHMD_SITES_SCHEMA,
        "backend": "phbuilder",
        "ph": float(ph),
        "sites": sites,
    }


def _chain_from_molname(molname: str) -> str:
    match = re.search(r"chain_([A-Za-z0-9])(?:$|_)", molname)
    return match.group(1) if match else ""


def _parse_fmm_cphmd_sites(
    topology_path: Path,
    pdb2gmx_output: str,
    ph: float,
    *,
    fallback_chain: str = "",
) -> dict[str, Any]:
    """Parse FMM topol.top ([constant_ph]/[lambda_forms]/[atoms]) or pdb2gmx output into sites manifest."""
    top_dir = topology_path.parent
    texts: list[str] = []
    if topology_path.is_file():
        main_text = topology_path.read_text(encoding="utf-8", errors="replace")
        texts.append(main_text)
        for line in main_text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#include"):
                m = re.search(r'"([^"]+)"', stripped)
                if m:
                    inc = (top_dir / m.group(1)).resolve()
                    if inc.is_file() and inc.is_relative_to(top_dir.resolve()):
                        texts.append(inc.read_text(encoding="utf-8", errors="replace"))

    site_to_chain: dict[str, str] = {}
    sites: list[dict[str, Any]] = []

    for text in texts:
        section = ""
        for raw_line in text.splitlines():
            body = raw_line.split(";", 1)[0].strip()
            if not body:
                continue
            if body.startswith("[") and body.endswith("]"):
                section = body[1:-1].strip().lower()
                continue
            tokens = body.split()
            if section == "lambda_forms" and len(tokens) >= 3 and tokens[0] in {
                "site_from_continuous_atom_range",
                "site_from_atom_specs",
            }:
                site_name = tokens[1]
                molname = tokens[2]
                chain_id = _chain_from_molname(molname)
                if chain_id:
                    site_to_chain[site_name] = chain_id

    for text in texts:
        section = ""
        for raw_line in text.splitlines():
            body = raw_line.split(";", 1)[0].strip()
            if not body:
                continue
            if body.startswith("[") and body.endswith("]"):
                section = body[1:-1].strip().lower()
                continue
            tokens = body.split()
            if section == "constant_ph" and len(tokens) >= 5 and tokens[0] == "protonable_residue":
                entry_name = tokens[1]
                restype = tokens[3]
                site_name = tokens[4]
                resname = _FMM_RESTYPE_MAP.get(restype.upper())
                if resname is None:
                    prefix_m = re.match(r"([A-Za-z]+)", entry_name)
                    raw_prefix = prefix_m.group(1).upper() if prefix_m else entry_name.upper()
                    resname = _FMM_RESTYPE_MAP.get(raw_prefix, raw_prefix[:3])
                resid_m = re.search(r"([0-9]+)$", entry_name) or re.search(r"([0-9]+)$", site_name)
                resid = int(resid_m.group(1)) if resid_m else None
                chain = site_to_chain.get(site_name) or fallback_chain
                label_base = f"{resname}{resid}" if resid is not None else entry_name
                label = f"{chain}:{label_base}" if chain else label_base
                sites.append(
                    {
                        "index": len(sites),
                        "resname": resname,
                        "resid": resid,
                        "chain": chain,
                        "label": label,
                    }
                )

    if not sites:
        seen: set[tuple[str, int, str]] = set()
        fmm_atom_resnames = {"ASPL", "GLUL", "HISL", "LYSL", "TYRL"}
        for text in texts:
            section = ""
            current_chain = fallback_chain
            for raw_line in text.splitlines():
                body = raw_line.split(";", 1)[0].strip()
                if not body:
                    continue
                if body.startswith("[") and body.endswith("]"):
                    section = body[1:-1].strip().lower()
                    continue
                tokens = body.split()
                if section == "moleculetype" and tokens:
                    parsed_chain = _chain_from_molname(tokens[0])
                    if parsed_chain:
                        current_chain = parsed_chain
                elif section == "atoms" and len(tokens) >= 4 and tokens[0].isdigit() and tokens[2].lstrip("-").isdigit():
                    raw_res = tokens[3].upper()
                    if raw_res in fmm_atom_resnames:
                        resid = int(tokens[2])
                        resname = _FMM_RESTYPE_MAP[raw_res]
                        key = (current_chain, resid, resname)
                        if key not in seen:
                            seen.add(key)
                            label = f"{current_chain}:{resname}{resid}" if current_chain else f"{resname}{resid}"
                            sites.append(
                                {
                                    "index": len(sites),
                                    "resname": resname,
                                    "resid": resid,
                                    "chain": current_chain,
                                    "label": label,
                                }
                            )

    if not sites and pdb2gmx_output:
        seen_out: set[tuple[str, int, str]] = set()
        for match in re.finditer(r"(ASPL|GLUL|HISL|LYSL|TYRL)_?([0-9]+)", pdb2gmx_output):
            resname = _FMM_RESTYPE_MAP[match.group(1)]
            resid = int(match.group(2))
            key = (fallback_chain, resid, resname)
            if key not in seen_out:
                seen_out.add(key)
                label = f"{fallback_chain}:{resname}{resid}" if fallback_chain else f"{resname}{resid}"
                sites.append(
                    {
                        "index": len(sites),
                        "resname": resname,
                        "resid": resid,
                        "chain": fallback_chain,
                        "label": label,
                    }
                )

    return {
        "schema": CPHMD_SITES_SCHEMA,
        "backend": "fmm",
        "ph": float(ph),
        "sites": sites,
    }


def _find_plumed_colvar(directory: Path, plumed_path: Path) -> Path | None:
    direct = directory / "COLVAR"
    if direct.is_file():
        return direct
    if plumed_path.is_file():
        for line in plumed_path.read_text(encoding="utf-8", errors="replace").splitlines():
            body = line.split("#", 1)[0]
            match = re.search(r"FILE=([^ ]+)", body)
            if match:
                candidate = (directory / match.group(1).strip()).resolve()
                if candidate.is_file() and candidate.is_relative_to(directory.resolve()):
                    return candidate
    colvars = [p for p in sorted(directory.glob("COLVAR*")) if p.is_file() and not p.name.startswith("#")]
    return colvars[-1] if colvars else None


class GromacsEngine:
    name = "gromacs"

    def __init__(self, gmx_binary: str = "gmx", phbuilder_binary: str = "phbuilder") -> None:
        self.gmx_binary = gmx_binary
        self.phbuilder_binary = phbuilder_binary

    def _prepare_native_gromacs(
        self,
        config: Mapping[str, Any],
        *,
        config_path: Path,
        output_dir: Path,
        ledger: StageLedger,
        preparation_bundle: Path | None = None,
    ) -> tuple[Path, Path, list[Path]]:
        system_dir = output_dir / "system"
        prep_dir = output_dir / "preparation"
        topology = system_dir / "topol.top"
        coordinates = system_dir / "solvated_ions.gro"

        static_protonated_pdb: Path | None = None
        static_receipt_src: Path | None = None
        if preparation_bundle is not None:
            bundle_dir = Path(preparation_bundle).expanduser().resolve()
            bundle_manifest = bundle_dir / "preparation_manifest.json"
            candidate_pdb = bundle_dir / "protonated_input.pdb"
            candidate_receipt = bundle_dir / "protonation_receipt.json"
            if bundle_manifest.is_file():
                raw_manifest = json.loads(bundle_manifest.read_text(encoding="utf-8"))
                if isinstance(raw_manifest, Mapping) and raw_manifest.get("schema") == STATIC_PROTONATION_SCHEMA:
                    verify_static_protonation_bundle(
                        bundle_dir,
                        expected_ph=(config.get("preparation") or {}).get("ph"),
                    )
                    static_protonated_pdb = candidate_pdb
                    if candidate_receipt.is_file():
                        static_receipt_src = candidate_receipt
            elif candidate_pdb.is_file():
                static_protonated_pdb = candidate_pdb
                if candidate_receipt.is_file():
                    static_receipt_src = candidate_receipt

        receipt_dst = system_dir / "protonation_receipt.json"
        required = [topology, coordinates]
        if static_receipt_src is not None:
            required.append(receipt_dst)
        key = ledger.preparation_key(config)
        if ledger.is_complete(key, required):
            return coordinates, topology, required

        input_config = config["input"]
        if "structure" not in input_config:
            raise ValueError("guided GROMACS preparation requires input.structure")
        structure = _resolve_input_path(str(input_config["structure"]), config_path)
        system_dir.mkdir(parents=True, exist_ok=True)
        prep_dir.mkdir(parents=True, exist_ok=True)
        if static_protonated_pdb is not None:
            copied_structure = system_dir / "input.pdb"
            retain_prepared_file(static_protonated_pdb, copied_structure)
            if static_receipt_src is not None:
                retain_prepared_file(static_receipt_src, receipt_dst)
        else:
            copied_structure = system_dir / f"input{structure.suffix.lower() or '.pdb'}"
            shutil.copy2(structure, copied_structure)

        resolved_preparation = config.get("chemistry", {}).get("resolved_preparation", {})
        explicit_preparation = config.get("preparation") or {}
        preparation = {
            **_DEFAULT_CONFIG["preparation"],
            **resolved_preparation,
            **explicit_preparation,
        }
        water_model = str(preparation["water_model"])
        explicit_solvent = (
            explicit_preparation.get("solvent_coordinates")
            or resolved_preparation.get("solvent_coordinates")
        )
        solvent_coords = _solvent_coordinates_for(water_model, explicit_solvent)
        processed = system_dir / "processed.gro"
        boxed = system_dir / "boxed.gro"
        solvated = system_dir / "solvated.gro"
        posre = system_dir / "posre.itp"
        ions_mdp = prep_dir / "ions.mdp"
        ions_tpr = prep_dir / "ions.tpr"
        ions_mdp.write_text(_ions_mdp(), encoding="utf-8")

        commands: list[tuple[str, list[str], str | None]] = [
            (
                "pdb2gmx",
                [
                    self.gmx_binary, "pdb2gmx",
                    "-f", str(copied_structure), "-o", str(processed), "-p", str(topology), "-i", str(posre),
                    "-ff", str(preparation["force_field"]), "-water", water_model, "-ignh",
                ],
                None,
            ),
            (
                "editconf",
                [
                    self.gmx_binary, "editconf",
                    "-f", str(processed), "-o", str(boxed), "-c",
                    "-bt", str(preparation["box_type"]), "-d", str(preparation["padding_nm"]),
                ],
                None,
            ),
            (
                "solvate",
                [
                    self.gmx_binary, "solvate",
                    "-cp", str(boxed), "-cs", solvent_coords, "-o", str(solvated), "-p", str(topology),
                ],
                None,
            ),
            (
                "ions_grompp",
                [
                    self.gmx_binary, "grompp",
                    "-f", str(ions_mdp), "-c", str(solvated), "-p", str(topology), "-o", str(ions_tpr),
                    "-maxwarn", "1",
                ],
                None,
            ),
        ]
        genion = [
            self.gmx_binary, "genion",
            "-s", str(ions_tpr), "-o", str(coordinates), "-p", str(topology),
            "-pname", str(preparation["positive_ion"]), "-nname", str(preparation["negative_ion"]),
            "-conc", str(preparation["salt_molar"]),
        ]
        if preparation.get("neutralize", True):
            genion.append("-neutral")
        commands.append(("genion", genion, f"{preparation['solvent_group']}\n"))

        ledger.mark_running(key, [item for _, cmd, _ in commands for item in cmd])
        try:
            for label, cmd, stdin_text in commands:
                _run_command(cmd, cwd=system_dir, log_path=prep_dir / f"{label}.command.log", stdin_text=stdin_text)
            ledger.mark_completed(key, required)
        except Exception as exc:
            ledger.mark_failed(key, str(exc))
            raise
        return coordinates, topology, required

    def _prepare_cphmd_phbuilder(
        self,
        config: Mapping[str, Any],
        config_path: Path,
        output_dir: Path,
        ledger: StageLedger,
    ) -> tuple[Path, Path, list[Path], dict[str, Any]]:
        system_dir = output_dir / "system"
        prep_dir = output_dir / "preparation"
        topology = system_dir / "topol.top"
        coordinates = system_dir / "phneutral.pdb"
        index_ndx = system_dir / "index.ndx"
        phrecord = system_dir / "phrecord.dat"
        sites_manifest = system_dir / "cphmd_sites_manifest.json"
        required = [coordinates, topology, index_ndx, phrecord, sites_manifest]
        ctx = {
            "index": index_ndx,
            "phrecord": phrecord,
            "sites_manifest": sites_manifest,
            "system_dir": system_dir,
        }
        key = ledger.preparation_key(config)
        if ledger.is_complete(key, required):
            return coordinates, topology, required, ctx

        input_config = config["input"]
        if "structure" not in input_config:
            raise ValueError("phbuilder CpHMD preparation requires input.structure")
        structure = _resolve_input_path(str(input_config["structure"]), config_path)
        system_dir.mkdir(parents=True, exist_ok=True)
        prep_dir.mkdir(parents=True, exist_ok=True)
        copied_structure = system_dir / f"input{structure.suffix.lower() or '.pdb'}"
        shutil.copy2(structure, copied_structure)

        resolved_preparation = config.get("chemistry", {}).get("resolved_preparation", {})
        explicit_preparation = config.get("preparation") or {}
        preparation = {
            **_DEFAULT_CONFIG["preparation"],
            **resolved_preparation,
            **explicit_preparation,
        }
        cph = dict(preparation.get("constant_ph") or {})
        ph = _cphmd_target_ph(config)
        padding_nm = float(preparation.get("padding_nm", 1.2))
        salt_molar = float(preparation.get("salt_molar", 0.15))
        lambda_output_steps = int(cph.get("lambda_output_steps") or 500)
        barrier_kj_mol = float(cph["barrier_kj_mol"]) if cph.get("barrier_kj_mol") is not None else 7.5
        buffer_count = cph.get("buffer_count")

        ff_raw = str(
            explicit_preparation.get("force_field")
            or resolved_preparation.get("force_field")
            or (config.get("chemistry") or {}).get("force_field")
            or ""
        ).strip().lower()
        profile_id = str((config.get("chemistry") or {}).get("profile_id") or "").strip().lower()
        ff_arg: str | None = None
        if "amber14sb" in ff_raw or "amber14sb" in profile_id:
            ff_arg = "amber14sb"
        elif "charmm36" in ff_raw or "charmm36" in profile_id:
            ff_arg = "charmm36m"

        raw_groups = cph.get("titratable_groups")
        mapped_groups: list[str] = []
        if isinstance(raw_groups, list):
            for item in raw_groups:
                tok = str(item).strip().upper()
                if not tok:
                    continue
                mapped = _PHBUILDER_GROUP_MAP.get(tok, tok)
                if mapped not in mapped_groups:
                    mapped_groups.append(mapped)

        gentopol_cmd = [
            self.phbuilder_binary,
            "gentopol",
            "-f",
            copied_structure.name,
            "-ph",
            str(ph),
        ]
        if ff_arg:
            gentopol_cmd.extend(["--force-field", ff_arg])
        if mapped_groups:
            gentopol_cmd.extend(["-groups", " ".join(mapped_groups)])
        gentopol_cmd.extend(["--pdb2gmx", "run", "--disulfides", "auto"])

        processed = system_dir / "phprocessed.pdb"
        boxed = system_dir / "boxed.pdb"
        solvated = system_dir / "solvated.pdb"
        water_model = str(explicit_preparation.get("water_model") or resolved_preparation.get("water_model") or "tip3p")
        explicit_solvent = (
            explicit_preparation.get("solvent_coordinates")
            or resolved_preparation.get("solvent_coordinates")
        )
        solvent_coords = _solvent_coordinates_for(water_model, explicit_solvent)

        neutralize_cmd = [
            self.phbuilder_binary,
            "neutralize",
            "-f",
            solvated.name,
            "-p",
            topology.name,
            "-o",
            coordinates.name,
            "-conc",
            str(salt_molar),
        ]
        if ff_arg:
            neutralize_cmd.extend(["--force-field", ff_arg])
        if buffer_count is not None:
            neutralize_cmd.extend(["-nbufs", str(int(buffer_count))])

        genparams_cmd = [
            self.phbuilder_binary,
            "genparams",
            "-f",
            coordinates.name,
            "-ph",
            str(ph),
            "-nstout",
            str(lambda_output_steps),
            "-dwpE",
            str(barrier_kj_mol),
        ]
        if ff_arg:
            genparams_cmd.extend(["--force-field", ff_arg])

        commands: list[tuple[str, list[str], str | None]] = [
            ("phbuilder_gentopol", gentopol_cmd, None),
            (
                "editconf",
                [
                    self.gmx_binary,
                    "editconf",
                    "-f",
                    str(processed),
                    "-o",
                    str(boxed),
                    "-c",
                    "-bt",
                    "cubic",
                    "-d",
                    str(padding_nm),
                ],
                None,
            ),
            (
                "solvate",
                [
                    self.gmx_binary,
                    "solvate",
                    "-cp",
                    str(boxed),
                    "-cs",
                    solvent_coords,
                    "-o",
                    str(solvated),
                    "-p",
                    str(topology),
                ],
                None,
            ),
            ("phbuilder_neutralize", neutralize_cmd, None),
            ("phbuilder_genparams", genparams_cmd, None),
        ]

        ledger.mark_running(key, [item for _, cmd, _ in commands for item in cmd])
        try:
            for label, cmd, stdin_text in commands:
                _run_command(cmd, cwd=system_dir, log_path=prep_dir / f"{label}.command.log", stdin_text=stdin_text)
            sites_payload = _parse_phbuilder_phrecord(phrecord, ph)
            write_json_atomic(sites_manifest, sites_payload, indent=2)
            ledger.mark_completed(key, required)
        except Exception as exc:
            ledger.mark_failed(key, str(exc))
            raise
        return coordinates, topology, required, ctx

    def _prepare_cphmd_fmm(
        self,
        config: Mapping[str, Any],
        config_path: Path,
        output_dir: Path,
        ledger: StageLedger,
    ) -> tuple[Path, Path, list[Path], dict[str, Any]]:
        system_dir = output_dir / "system"
        prep_dir = output_dir / "preparation"
        topology = system_dir / "topol.top"
        coordinates = system_dir / "solvated_ions.gro"
        sites_manifest = system_dir / "cphmd_sites_manifest.json"
        required = [coordinates, topology, sites_manifest]
        ctx = {"sites_manifest": sites_manifest}
        key = ledger.preparation_key(config)
        if ledger.is_complete(key, required):
            return coordinates, topology, required, ctx

        input_config = config["input"]
        if "structure" not in input_config:
            raise ValueError("FMM CpHMD preparation requires input.structure")
        structure = _resolve_input_path(str(input_config["structure"]), config_path)
        system_dir.mkdir(parents=True, exist_ok=True)
        prep_dir.mkdir(parents=True, exist_ok=True)
        copied_structure = system_dir / f"input{structure.suffix.lower() or '.pdb'}"
        shutil.copy2(structure, copied_structure)

        resolved_preparation = config.get("chemistry", {}).get("resolved_preparation", {})
        explicit_preparation = config.get("preparation") or {}
        preparation = {
            **_DEFAULT_CONFIG["preparation"],
            **resolved_preparation,
            **explicit_preparation,
        }
        cph = dict(preparation.get("constant_ph") or {})
        ph = _cphmd_target_ph(config)
        profile_id = str((config.get("chemistry") or {}).get("profile_id") or "").strip().lower()
        explicit_ff = (
            explicit_preparation.get("force_field")
            or resolved_preparation.get("force_field")
            or (config.get("chemistry") or {}).get("force_field")
        )
        if explicit_ff:
            force_field = str(explicit_ff)
        elif "amber99sb" in profile_id:
            force_field = "amber99sb-star-ildn-lambdadyn"
        else:
            force_field = "charmm36m-lambdadyn"
        water_model = str(
            explicit_preparation.get("water_model")
            or resolved_preparation.get("water_model")
            or "tip3p"
        )
        explicit_solvent = (
            explicit_preparation.get("solvent_coordinates")
            or resolved_preparation.get("solvent_coordinates")
        )
        solvent_coords = _solvent_coordinates_for(water_model, explicit_solvent)
        salt_molar = float(preparation.get("salt_molar", 0.15))
        padding_nm = max(1.5, float(preparation.get("padding_nm", 1.5)))
        rmin_protein_nm = float(cph["rmin_protein_nm"]) if cph.get("rmin_protein_nm") is not None else 2.0
        rmin_buffer_nm = float(cph["rmin_buffer_nm"]) if cph.get("rmin_buffer_nm") is not None else 3.0
        rtol_buffer_nm = float(cph["rtol_buffer_nm"]) if cph.get("rtol_buffer_nm") is not None else 0.3
        default_pos_ion = "NA" if force_field.lower().startswith("amber") else "SOD"
        default_neg_ion = "CL" if force_field.lower().startswith("amber") else "CLA"
        positive_ion = str(
            explicit_preparation.get("positive_ion")
            or resolved_preparation.get("positive_ion")
            or default_pos_ion
        )
        negative_ion = str(
            explicit_preparation.get("negative_ion")
            or resolved_preparation.get("negative_ion")
            or default_neg_ion
        )
        solvent_group = str(
            explicit_preparation.get("solvent_group")
            or resolved_preparation.get("solvent_group")
            or "SOL"
        )

        raw_groups = cph.get("titratable_groups")
        selected_groups = raw_groups if isinstance(raw_groups, list) and raw_groups else ["ASP", "GLU", "HIS"]
        ld_flags: list[str] = []
        for item in selected_groups:
            norm = str(item).strip().upper()
            if norm in _PHBUILDER_RESNAME_MAP:
                norm = _PHBUILDER_RESNAME_MAP[norm]
            elif norm in _FMM_RESTYPE_MAP:
                norm = _FMM_RESTYPE_MAP[norm]
            flag = _FMM_TITRATABLE_FLAGS.get(norm)
            if flag and flag not in ld_flags:
                ld_flags.append(flag)

        processed = system_dir / "processed.gro"
        boxed = system_dir / "boxed.gro"
        solvated = system_dir / "solvated.gro"
        posre = system_dir / "posre.itp"
        genion_mdp = prep_dir / "genion.mdp"
        genion_tpr = prep_dir / "genion.tpr"
        genion_mdp.write_text(_fmm_genion_mdp(), encoding="utf-8")

        pdb2gmx_cmd = [
            self.gmx_binary,
            "pdb2gmx",
            "-f",
            str(copied_structure),
            "-o",
            str(processed),
            "-p",
            str(topology),
            "-i",
            str(posre),
            "-ff",
            force_field,
            "-water",
            water_model,
            "-ignh",
            *ld_flags,
        ]
        solvate_cmd = [
            self.gmx_binary,
            "solvate",
            "-cp",
            str(boxed),
            "-cs",
            solvent_coords,
            "-o",
            str(solvated),
            "-p",
            str(topology),
        ]
        grompp_cmd = [
            self.gmx_binary,
            "grompp",
            "-f",
            str(genion_mdp),
            "-c",
            str(solvated),
            "-p",
            str(topology),
            "-o",
            str(genion_tpr),
            "-maxwarn",
            "2",
        ]
        genion_cmd = [
            self.gmx_binary,
            "genion",
            "-s",
            str(genion_tpr),
            "-o",
            str(coordinates),
            "-p",
            str(topology),
            "-pname",
            positive_ion,
            "-nname",
            negative_ion,
            "-conc",
            str(salt_molar),
            "-neutral",
            "-cphcoupled",
            "-rminprotld",
            str(rmin_protein_nm),
            "-rminld",
            str(rmin_buffer_nm),
            "-rtolld",
            str(rtol_buffer_nm),
        ]

        ledger.mark_running(key, [*pdb2gmx_cmd, *solvate_cmd, *grompp_cmd, *genion_cmd])
        try:
            pdb2gmx_out = _run_command(
                pdb2gmx_cmd,
                cwd=system_dir,
                log_path=prep_dir / "pdb2gmx.command.log",
            )
            span_nm = _gro_max_span_nm(processed)
            if span_nm is not None and span_nm + 2.0 * padding_nm < 6.0:
                editconf_box_args = ["-box", "6.0", "6.0", "6.0"]
            else:
                editconf_box_args = ["-d", str(padding_nm)]
            editconf_cmd = [
                self.gmx_binary,
                "editconf",
                "-f",
                str(processed),
                "-o",
                str(boxed),
                "-c",
                "-bt",
                "cubic",
                *editconf_box_args,
            ]
            _run_command(editconf_cmd, cwd=system_dir, log_path=prep_dir / "editconf.command.log")
            _run_command(solvate_cmd, cwd=system_dir, log_path=prep_dir / "solvate.command.log")
            _run_command(grompp_cmd, cwd=system_dir, log_path=prep_dir / "ions_grompp.command.log")
            _run_command(
                genion_cmd,
                cwd=system_dir,
                log_path=prep_dir / "genion.command.log",
                stdin_text=f"{solvent_group}\n",
            )
            fallback_chain = ""
            if copied_structure.suffix.lower() in {".pdb", ".ent"} and copied_structure.is_file():
                chains = {
                    line[21:22].strip()
                    for line in copied_structure.read_text(encoding="utf-8", errors="replace").splitlines()
                    if line.startswith("ATOM  ") and len(line) > 21 and line[21:22].strip()
                }
                if len(chains) == 1:
                    fallback_chain = next(iter(chains))
            sites_payload = _parse_fmm_cphmd_sites(topology, pdb2gmx_out, ph, fallback_chain=fallback_chain)
            write_json_atomic(sites_manifest, sites_payload, indent=2)
            ledger.mark_completed(key, required)
        except Exception as exc:
            ledger.mark_failed(key, str(exc))
            raise
        return coordinates, topology, required, ctx

    def _consume_amber_bundle(
        self,
        config: Mapping[str, Any],
        bundle: Path,
        output_dir: Path,
        ledger: StageLedger,
    ) -> tuple[Path, Path, list[Path], dict[str, Any]]:
        chemistry = config.get("chemistry") or {}
        manifest = verify_preparation_bundle(
            bundle,
            expected_profile_id=chemistry.get("profile_id"),
            expected_profile_sha256=chemistry.get("profile_sha256"),
        )
        system_dir = output_dir / "system"
        system_dir.mkdir(parents=True, exist_ok=True)
        coordinates = system_dir / "prepared.gro"
        topology = system_dir / "topol.top"
        restraint_names = sorted(
            record["path"]
            for record in manifest["files"]
            if isinstance(record, Mapping)
            and isinstance(record.get("path"), str)
            and record["path"].startswith("posre")
            and record["path"].endswith(".itp")
        )
        position_restraints = [system_dir / name for name in restraint_names]
        has_protonation_receipt = (Path(bundle) / "protonation_receipt.json").is_file()
        receipt_dst = system_dir / "protonation_receipt.json"
        required = [coordinates, topology, *position_restraints]
        if has_protonation_receipt:
            required.append(receipt_dst)
        key = ledger.preparation_key(config)
        parity_report: dict[str, Any] = {}
        if not ledger.is_complete(key, required):
            ledger.mark_running(key, ["consume-immutable-bundle", manifest["bundle_sha256"]])
            try:
                # Mandatory dynamics grompp + CMAP/dihedral/angle single-point energy parity check vs Amber sander!
                parity_report = verify_gromacs_energy_parity(
                    Path(bundle), manifest, gmx_executable=self.gmx_binary
                )
                retain_prepared_file(Path(bundle) / "system.gro", coordinates)
                retain_prepared_file(Path(bundle) / "system.top", topology)
                for src_name, dst_path in zip(restraint_names, position_restraints, strict=True):
                    retain_prepared_file(Path(bundle) / src_name, dst_path)
                if has_protonation_receipt:
                    retain_prepared_file(Path(bundle) / "protonation_receipt.json", receipt_dst)
                ledger.mark_completed(
                    key, required,
                    performance={"bundle_sha256": manifest["bundle_sha256"], "energy_parity": parity_report},
                )
            except Exception as exc:
                ledger.mark_failed(key, str(exc))
                raise
        return coordinates, topology, required, parity_report

    def _export_representative_pdb(
        self,
        *,
        tpr: Path,
        coordinates: Path,
        destination: Path,
        log_path: Path,
    ) -> None:
        """Export a PBC-imaged, solute-centered representative PDB (falling back to editconf if boxless)."""
        cwd = coordinates.parent
        # Try solute-centered whole-molecule PBC imaging first so complexes are never visually split across PBC.
        try:
            _run_command(
                [
                    self.gmx_binary, "trjconv",
                    "-s", str(tpr), "-f", str(coordinates), "-o", str(destination),
                    "-pbc", "mol", "-center",
                ],
                cwd=cwd,
                log_path=log_path,
                stdin_text="Protein\nSystem\n",
            )
            if destination.is_file() and destination.stat().st_size > 0:
                return
        except RuntimeError:
            pass
        _run_command(
            [self.gmx_binary, "editconf", "-f", str(coordinates), "-o", str(destination)],
            cwd=cwd,
            log_path=log_path,
        )

    def run_replica(
        self,
        config: Mapping[str, Any],
        *,
        config_path: Path,
        output_dir: Path,
        replica_index: int,
        preparation_bundle: Path | None = None,
        resume_checkpoint: Path | None = None,
    ) -> Path:
        config_path = Path(config_path).expanduser().resolve()
        output_dir = Path(output_dir).expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        if config["engine"] != "gromacs":
            raise ValueError("GromacsEngine requires engine=gromacs")
        if replica_index < 0 or replica_index >= int(config["replicas"]):
            raise ValueError("replica_index is outside configured replica range")

        stages = _stage_list_for_config(config, replica_index)
        stage_names = [stage["name"] for stage in stages]
        final_stage = stage_names[-1]
        if resume_checkpoint is not None:
            _apply_resume_checkpoint(resume_checkpoint, output_dir, set(stage_names), final_stage)

        version_output = _run_command(
            [self.gmx_binary, "mdrun", "-version"],
            cwd=output_dir,
            log_path=output_dir / "gromacs_version.txt",
        )
        if config["execution"]["gpu_offload"] != "none":
            assert_cuda_enabled(version_output)

        normalized_config = output_dir / "job.normalized.json"
        write_json_atomic(normalized_config, dict(config), indent=2)
        ledger = StageLedger(output_dir / "stage_state.json")

        inputs = config["input"]
        files = {
            key: _resolve_input_path(str(inputs[key]), config_path)
            for key in ("coordinates", "topology", "tpr", "checkpoint", "index", "restraint_reference")
            if inputs.get(key)
        }
        coordinates, topology = files.get("coordinates"), files.get("topology")
        prepared_inputs: list[Path] = []
        energy_parity: dict[str, Any] = {}
        phbuilder_ctx: dict[str, Any] = {}
        fmm_ctx: dict[str, Any] = {}
        if inputs.get("structure"):
            owner = preparation_owner(dict(config))
            if owner == "gromacs":
                prep_coords, topology, prepared_inputs = self._prepare_native_gromacs(
                    config,
                    config_path=config_path,
                    output_dir=output_dir,
                    ledger=ledger,
                    preparation_bundle=preparation_bundle,
                )
            elif owner == "cphmd_phbuilder":
                prep_coords, topology, prepared_inputs, phbuilder_ctx = self._prepare_cphmd_phbuilder(
                    config, config_path, output_dir, ledger
                )
            elif owner == "cphmd_fmm":
                prep_coords, topology, prepared_inputs, fmm_ctx = self._prepare_cphmd_fmm(
                    config, config_path, output_dir, ledger
                )
            else:
                if preparation_bundle is None:
                    raise ValueError("Amber-prepared MD profile requires its immutable preparation bundle")
                prep_coords, topology, prepared_inputs, energy_parity = self._consume_amber_bundle(
                    config, preparation_bundle, output_dir, ledger
                )
            coordinates = files.get("coordinates", prep_coords)

        cphmd_backend = _cphmd_backend_for_config(config)
        is_cphmd = cphmd_backend in {"phbuilder", "fmm"}
        grompp_maxwarn = "2" if is_cphmd else "0"
        if "index" not in files and isinstance(phbuilder_ctx.get("index"), Path) and phbuilder_ctx["index"].is_file():
            files["index"] = phbuilder_ctx["index"]

        # Restraint reference starts at input/prepared coordinates and updates after minimization!
        restraint_reference: Path | None = files.get("restraint_reference") or coordinates
        previous_checkpoint = files.get("checkpoint")
        artifacts: dict[str, Path] = {
            "normalized_config": normalized_config,
            "stage_ledger": output_dir / "stage_state.json",
            "engine_version": output_dir / "gromacs_version.txt",
        }
        artifacts.update({f"preparation_{idx}": path for idx, path in enumerate(prepared_inputs)})
        for prep_path in prepared_inputs:
            if prep_path.name == "protonation_receipt.json" and prep_path.is_file():
                artifacts["protonation_receipt"] = prep_path
        if isinstance(phbuilder_ctx.get("phrecord"), Path) and phbuilder_ctx["phrecord"].is_file():
            artifacts["cphmd_phrecord"] = phbuilder_ctx["phrecord"]
        if isinstance(phbuilder_ctx.get("sites_manifest"), Path) and phbuilder_ctx["sites_manifest"].is_file():
            artifacts["cphmd_sites_manifest"] = phbuilder_ctx["sites_manifest"]
        if isinstance(fmm_ctx.get("sites_manifest"), Path) and fmm_ctx["sites_manifest"].is_file():
            artifacts["cphmd_sites_manifest"] = fmm_ctx["sites_manifest"]
        endpoints: dict[str, Any] = {}
        publication_errors: dict[str, str] = {}

        def observe_dump(flag: str, path: Path, log_path: Path) -> str:
            scalars: list[str] = []
            tail: deque[str] = deque(maxlen=20)
            scalar = re.compile(
                r"^\s*(?:integrator|nsteps|init-step|dt|tinit|ld-seed|pull-ncoords|step|t)\s*="
            )
            try:
                with subprocess.Popen(
                    [self.gmx_binary, "dump", flag, str(path)],
                    cwd=path.parent,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                ) as proc:
                    assert proc.stdout is not None
                    for line in proc.stdout:
                        tail.append(line)
                        if scalar.match(line):
                            scalars.append(line)
                    rc = proc.wait()
                if rc:
                    raise RuntimeError(f"GROMACS metadata dump failed (rc={rc}): " + "".join(tail))
                return "".join(scalars)
            except (RuntimeError, OSError) as exc:
                publication_errors[str(log_path.relative_to(output_dir))] = str(exc)
                return ""

        stage_products: dict[str, Path | None] = {}
        directory = output_dir / final_stage
        name = final_stage
        tpr = directory / f"{name}.tpr"
        phbuilder_system_dir = phbuilder_ctx.get("system_dir") if isinstance(phbuilder_ctx.get("system_dir"), Path) else None
        last_fmm_lambda_dat: Path | None = None
        final_dynamical_stage: tuple[Path, Path | None, Path | None] | None = None

        for stage in stages:
            name = stage["name"]
            directory = output_dir / name
            directory.mkdir(parents=True, exist_ok=True)
            prefix = directory / name
            tpr = prefix.with_suffix(".tpr")
            checkpoint = prefix.with_suffix(".cpt")
            final_coordinates = prefix.with_suffix(".gro")

            plumed_path: Path | None = None
            if stage.get("plumed"):
                plumed_path = directory / "plumed.dat"
                plumed_text = str(stage["plumed"])
                if not plumed_text.endswith("\n"):
                    plumed_text += "\n"
                plumed_path.write_text(plumed_text, encoding="utf-8")
            elif stage.get("plumed_file"):
                src_plumed = _resolve_input_path(str(stage["plumed_file"]), config_path)
                plumed_path = directory / "plumed.dat"
                shutil.copy2(src_plumed, plumed_path)

            recorded = ledger.snapshot()["stages"].get(name, {}).get("artifacts", [])
            recorded_paths = [Path(item["path"]) for item in recorded]
            complete = tpr in recorded_paths and ledger.is_complete(name, recorded_paths)
            dump: str | None = None
            compiled_mdp: dict[str, Any] | None = None

            if not complete:
                # Skip grompp when resuming an existing checkpoint + TPR for this stage!
                if not (checkpoint.is_file() and tpr.is_file()):
                    if "tpr" in files:
                        shutil.copy2(files["tpr"], tpr)
                    else:
                        if coordinates is None or topology is None:
                            raise RuntimeError(f"stage '{name}' requires coordinates and topology")
                        mdp_path = prefix.with_suffix(".mdp")
                        if "mdp" in stage:
                            compiled_mdp = _apply_replica_seed(
                                stage["mdp"], int(config["random_seed"]), replica_index, int(config["replicas"])
                            )
                            if cphmd_backend == "phbuilder" and phbuilder_system_dir is not None:
                                template_mdp = _select_phbuilder_template_mdp(phbuilder_system_dir, name, compiled_mdp)
                                if template_mdp is not None:
                                    compiled_mdp = _merge_phbuilder_mdp(
                                        template_mdp.read_text(encoding="utf-8", errors="replace"),
                                        compiled_mdp,
                                        cph_ph=_cphmd_target_ph(config),
                                    )
                            elif cphmd_backend == "fmm":
                                raw_int = str(_mdp_lookup(compiled_mdp, "integrator") or "").strip().lower()
                                compiled_mdp = _apply_fmm_stage_mdp_defaults(
                                    compiled_mdp, config, is_minimizer=(raw_int in _MINIMIZERS)
                                )
                            mdp_path.write_text(render_mdp(compiled_mdp), encoding="utf-8")
                        else:
                            src_mdp = _resolve_input_path(str(stage["mdp_file"]), config_path)
                            shutil.copy2(src_mdp, mdp_path)
                        cmd = [
                            self.gmx_binary, "grompp",
                            "-f", str(mdp_path), "-c", str(coordinates), "-p", str(topology),
                            "-o", str(tpr), "-po", str(directory / "effective.mdp"), "-maxwarn", grompp_maxwarn,
                        ]
                        if "index" in files:
                            cmd.extend(["-n", str(files["index"])])
                        # Supply -r automatically when stage uses POSRES or explicit restraint_reference exists
                        if "restraint_reference" in files:
                            cmd.extend(["-r", str(files["restraint_reference"])])
                        elif _mdp_has_posres(compiled_mdp) and restraint_reference is not None:
                            cmd.extend(["-r", str(restraint_reference)])
                        if previous_checkpoint is not None and previous_checkpoint.is_file():
                            cmd.extend(["-t", str(previous_checkpoint)])
                        ledger.mark_running(name, cmd)
                        try:
                            _run_command(cmd, cwd=topology.parent, log_path=directory / "grompp.command.log")
                        except Exception as exc:
                            ledger.mark_failed(name, str(exc))
                            raise

                dump = observe_dump("-s", tpr, directory / "tpr.dump.txt")
                match = re.search(r"^\s*integrator\s*=\s*(\S+)", dump, re.MULTILINE)
                integrator = match[1] if match else None
                if integrator is None and compiled_mdp is not None:
                    raw_int = _mdp_lookup(compiled_mdp, "integrator")
                    integrator = str(raw_int) if raw_int is not None else None
                is_minimizer = integrator is not None and integrator.lower() in _MINIMIZERS

                execution = dict(config["execution"])
                if is_minimizer:
                    execution["gpu_offload"] = "none"
                command = build_mdrun_command(
                    gmx=self.gmx_binary,
                    deffnm=str(prefix),
                    gpu_id=execution["gpu_id"],
                    ntmpi=execution["ntmpi"],
                    ntomp=execution["ntomp"],
                    gpu_offload=execution["gpu_offload"],
                    pin=execution["pin"],
                    checkpoint=checkpoint,
                    checkpoint_interval_minutes=stage.get("checkpoint_interval_minutes"),
                )
                command.extend(["-px", str(directory / "pullx.xvg"), "-pf", str(directory / "pullf.xvg")])
                if plumed_path is not None:
                    command.extend(["-plumed", str(plumed_path)])
                if cphmd_backend == "fmm" and not is_minimizer:
                    command.extend(["-lambdaout", str(directory / f"{name}_lambda.dat")])
                if "tpr" in files and previous_checkpoint is not None and not checkpoint.is_file():
                    command.extend(["-cpi", str(previous_checkpoint), "-noappend"])
                ledger.mark_running(name, command)
                try:
                    console = _run_command(command, cwd=directory, log_path=directory / "mdrun.command.log")
                    log_file = prefix.with_suffix(".log")
                    log_text = log_file.read_text(encoding="utf-8", errors="replace") if log_file.is_file() else console
                    if is_minimizer:
                        assert_minimization_converged(log_text)
                    perf = parse_gromacs_performance(log_text) or parse_gromacs_performance(console)
                    emitted = [p for p in directory.iterdir() if p.is_file() and not p.name.startswith("#")]
                    ledger.mark_completed(name, emitted, performance=perf)
                except Exception as exc:
                    ledger.mark_failed(name, str(exc))
                    raise

            # Concatenate multi-part -noappend trajectories instead of silently dropping earlier parts!
            def _stage_product(suffix: str) -> Path | None:
                parts = sorted(directory.glob(f"{name}.part*{suffix}"))
                if len(parts) > 1 and suffix in {".xtc", ".trr"}:
                    combined = prefix.with_suffix(suffix)
                    _run_command(
                        [self.gmx_binary, "trjcat", "-f", *[str(p) for p in parts], "-o", str(combined)],
                        cwd=directory,
                        log_path=directory / f"trjcat_{suffix.lstrip('.')}.command.log",
                    )
                    return combined if combined.is_file() else parts[-1]
                path = parts[-1] if parts else prefix.with_suffix(suffix)
                return path if path.is_file() else None

            coordinates = _stage_product(".gro") or final_coordinates
            if dump is None:
                dump = observe_dump("-s", tpr, directory / "tpr.dump.txt")
            int_match = re.search(r"^\s*integrator\s*=\s*(\S+)", dump, re.MULTILINE)
            stage_integrator = int_match[1].lower() if int_match else ""
            if not stage_integrator:
                fallback_int = _mdp_lookup(compiled_mdp or stage.get("mdp"), "integrator")
                stage_integrator = str(fallback_int).strip().lower() if fallback_int is not None else ""
            # CRITICAL PHYSICS FIX: After energy minimization completes, update restraint_reference
            # to the minimized coordinates so NVT/NPT restrain to minimized geometry, not clashes!
            if stage_integrator in _MINIMIZERS and "restraint_reference" not in files:
                restraint_reference = coordinates

            previous_checkpoint = checkpoint if checkpoint.is_file() else None
            stage_products = {
                "coordinates": coordinates,
                "run_input": tpr,
                "checkpoint": previous_checkpoint,
                "energy": _stage_product(".edr"),
                "engine_log": _stage_product(".log"),
                "trajectory": _stage_product(".xtc") or _stage_product(".trr"),
            }
            pull = sorted(directory.glob("pullx*.xvg"))
            if pull:
                stage_products["pull_coordinates"] = pull[-1]
            if plumed_path is not None and plumed_path.is_file():
                stage_products["plumed_input"] = plumed_path
                artifacts["plumed_input"] = plumed_path
                colvar = _find_plumed_colvar(directory, plumed_path)
                if colvar is not None and colvar.is_file():
                    stage_products["plumed_colvar"] = colvar
                    artifacts["plumed_colvar"] = colvar
            if cphmd_backend == "fmm" and stage_integrator not in _MINIMIZERS:
                lambda_parts = sorted(directory.glob(f"{name}_lambda.part*.dat"))
                lambda_candidate = lambda_parts[-1] if lambda_parts else (directory / f"{name}_lambda.dat")
                if lambda_candidate.is_file():
                    stage_products["cphmd_lambda_dat"] = lambda_candidate
                    last_fmm_lambda_dat = lambda_candidate
            if stage_integrator not in _MINIMIZERS:
                final_dynamical_stage = (directory, tpr, stage_products.get("energy"))
            for key, path in stage_products.items():
                if path is not None and path.is_file():
                    artifacts[f"stage_{name}_{key}"] = path

            native_meta = {}
            for key in ("integrator", "nsteps", "init-step", "dt", "tinit", "ld-seed", "pull-ncoords"):
                m = re.search(r"^\s*" + key + r"\s*=\s*(\S+)", dump, re.MULTILINE)
                if m:
                    native_meta[key] = m[1]
            endpoint: dict[str, Any] = {"stage": name, "native_tpr": native_meta}
            if previous_checkpoint is not None:
                cpt_text = observe_dump("-cp", previous_checkpoint, directory / "checkpoint.dump.txt")
                for key, target, cast in (("step", "step", int), ("t", "time_ps", float)):
                    m = re.search(r"^\s*" + key + r"\s*=\s*(" + _NUMBER + r")", cpt_text, re.MULTILINE)
                    if m:
                        endpoint[target] = cast(m[1])
            endpoints[name] = endpoint

        artifacts.update({k: p for k, p in stage_products.items() if p is not None and p.is_file()})
        artifacts["production_tpr"] = tpr
        if topology is not None and topology.is_file() and topology.resolve().is_relative_to(output_dir.resolve()):
            artifacts["topology"] = topology
        if last_fmm_lambda_dat is not None and last_fmm_lambda_dat.is_file():
            artifacts["cphmd_lambda_dat"] = last_fmm_lambda_dat
        if cphmd_backend in {"phbuilder", "fmm"}:
            default_sites = output_dir / "system" / "cphmd_sites_manifest.json"
            if "cphmd_sites_manifest" not in artifacts and default_sites.is_file():
                artifacts["cphmd_sites_manifest"] = default_sites
        if cphmd_backend == "phbuilder":
            default_phrecord = output_dir / "system" / "phrecord.dat"
            if "cphmd_phrecord" not in artifacts and default_phrecord.is_file():
                artifacts["cphmd_phrecord"] = default_phrecord
            if final_dynamical_stage is not None:
                dyn_dir, dyn_tpr, dyn_edr = final_dynamical_stage
                if dyn_tpr is not None and dyn_tpr.is_file() and dyn_edr is not None and dyn_edr.is_file():
                    _run_command(
                        [
                            self.gmx_binary,
                            "cphmd",
                            "-s",
                            str(dyn_tpr),
                            "-e",
                            str(dyn_edr),
                            "-o",
                            str(dyn_dir / "cphmd-coord"),
                            "-numplot",
                            "1",
                        ],
                        cwd=dyn_dir,
                        log_path=dyn_dir / "cphmd_extract.command.log",
                    )
                    coord_files: list[tuple[int, Path]] = []
                    for candidate in dyn_dir.iterdir():
                        if not candidate.is_file() or candidate.name.startswith("#"):
                            continue
                        m_coord = re.fullmatch(r"cphmd(?:[-_]?coord)*[-_]?([0-9]+)[.]xvg", candidate.name)
                        if m_coord:
                            coord_files.append((int(m_coord.group(1)), candidate))
                    for coord_num, coord_path in sorted(coord_files, key=lambda item: item[0]):
                        artifacts[f"cphmd_coord_{coord_num}"] = coord_path

        analysis_dir = output_dir / "analysis"
        analysis_dir.mkdir(exist_ok=True)
        representative = directory / f"{name}-final.pdb"
        if coordinates is not None and coordinates.is_file():
            try:
                self._export_representative_pdb(
                    tpr=tpr,
                    coordinates=coordinates,
                    destination=representative,
                    log_path=analysis_dir / "representative_structure.command.log",
                )
                artifacts["representative_structure"] = representative
            except (RuntimeError, OSError) as exc:
                publication_errors["representative_structure"] = str(exc)

        atom_map = analysis_dir / "atom-order-manifest.json"
        atom_identity = None
        if coordinates is not None and coordinates.is_file():
            try:
                _, atom_identity = write_atom_order_manifest(coordinates, atom_map)
                artifacts["atom_order_manifest"] = atom_map
            except (OSError, ValueError) as exc:
                publication_errors["atom_order_manifest"] = str(exc)

        trajectory = artifacts.get("trajectory")
        frame_map = None
        if trajectory is not None and trajectory.is_file():
            try:
                frame_map = build_frame_map(self.gmx_binary, trajectory, replica_index)
                if not frame_map["frames"]:
                    artifacts.pop("trajectory", None)
                    frame_map = None
            except RuntimeError as exc:
                publication_errors["trajectory_frame_map"] = str(exc)
        if frame_map is not None:
            frame_map["stage"] = name
            for key in ("window_id", "replicate_index"):
                if key in config:
                    frame_map[key] = config[key]
            frame_path = analysis_dir / "trajectory-frame-map.json"
            write_json_atomic(frame_path, frame_map, indent=2)
            artifacts["trajectory_frame_map"] = frame_path

        manifest = build_run_manifest(
            output_dir=output_dir,
            job_config=config,
            replica_index=replica_index,
            engine_version=_version_summary(version_output),
            platform="CPU" if config["execution"]["gpu_offload"] == "none" else "CUDA",
            artifacts=artifacts,
            stages=_portable_stage_snapshot(ledger.snapshot()["stages"], output_dir),
        )
        manifest.update(
            status="completed",
            native_endpoints=endpoints,
            final_stage=name,
            orchestration_seed=int(config["random_seed"]),
            replica_seed=replica_seed(int(config["random_seed"]), replica_index),
        )
        manifest["engine"]["cuda_enabled"] = "gpu support: cuda" in " ".join(version_output.lower().split())
        manifest["engine"]["binary"] = self.gmx_binary
        if energy_parity:
            manifest["energy_parity"] = energy_parity
        if publication_errors:
            manifest["publication_errors"] = publication_errors
        for key in ("window_id", "replicate_index"):
            if key in config:
                manifest[key] = config[key]

        roles = {
            "coordinates": "analysis_topology",
            "trajectory": "analysis_trajectory",
            "atom_order_manifest": "atom_order_manifest",
            "production_tpr": "production_tpr",
            "pull_coordinates": "pull_coordinates",
            "trajectory_frame_map": "trajectory_frame_map",
        }
        for key, role in roles.items():
            if key in manifest["artifacts"]:
                manifest["artifacts"][key]["semantic_role"] = role
                if key in ("coordinates", "atom_order_manifest") and atom_identity is not None:
                    manifest["artifacts"][key]["atom_order_identity"] = atom_identity
                if key == "trajectory" and frame_map is not None and atom_identity is not None:
                    atom_count = len(json.loads(atom_map.read_text(encoding="utf-8"))["atoms"])
                    if frame_map["atom_count"] == atom_count:
                        manifest["artifacts"][key]["atom_order_identity"] = atom_identity

        representative_record = manifest["artifacts"].get("representative_structure")
        final_endpoint = endpoints[name]
        if representative_record is not None:
            representative_record.update(
                semantic_role="representative_structure",
                selection_method="completed_production_final_coordinates",
                source_frame=None,
            )
            if "time_ps" in final_endpoint:
                representative_record["time_ps"] = final_endpoint["time_ps"]
        if frame_map is not None:
            manifest["artifacts"]["trajectory_frame_map"]["source_trajectory_sha256"] = frame_map["trajectory_sha256"]
            for frame in reversed(frame_map["frames"]):
                if representative_record is not None and frame["step"] == final_endpoint.get("step"):
                    representative_record.update(
                        source_frame=frame["source_frame"],
                        source_trajectory_sha256=frame_map["trajectory_sha256"],
                    )
                    break

        manifest_path = output_dir / "manifest.json"
        write_json_atomic(manifest_path, manifest, indent=2)
        return manifest_path


ENGINES: dict[str, MDEngine] = {
    "gromacs": GromacsEngine(),
}


def run_md_replica(
    config_path: Path,
    output_dir: Path,
    *,
    replica_index: int = 0,
    preparation_bundle: Path | None = None,
    resume_checkpoint: Path | None = None,
) -> Path:
    """Verify inputs once, enforce CUDA allocation contract, and run via the configured MD engine."""
    config_path = Path(config_path).expanduser().resolve()
    output_dir = Path(output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    # Single verification & copy into private read-only tree (no double-hashing).
    config = prepare_verified_worker_inputs(config_path, output_dir / ".worker_inputs")
    cuda_allocation = assert_single_cuda_device(config)
    engine_name = str(config["engine"]).strip().lower()
    engine = ENGINES.get(engine_name)
    if engine is None:
        raise ValueError(f"unsupported MD engine: {engine_name}")
    manifest_path = engine.run_replica(
        config,
        config_path=config_path,
        output_dir=output_dir,
        replica_index=replica_index,
        preparation_bundle=preparation_bundle,
        resume_checkpoint=resume_checkpoint,
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["cuda_allocation"] = cuda_allocation
    write_json_atomic(manifest_path, manifest, indent=2)
    return manifest_path
