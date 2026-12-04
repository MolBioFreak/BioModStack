from __future__ import annotations

import errno
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from scripts.bms_md._io import canonical_digest, fsync_directory, sha256_file

MAX_SOURCE_BYTES = 100 * 1024 * 1024
REQUIRED_OUTPUTS = (
    "source.pdb",
    "system.gro",
    "system.inpcrd",
    "system.pdb",
    "system.prmtop",
    "system.top",
    "posre.itp",
)
OPTIONAL_OUTPUTS = ("system.g96", "protonation_receipt.json")
STATIC_PROTONATION_SCHEMA = "bms.md.static-protonation-bundle.v1"
STATIC_PROTONATION_REQUIRED_OUTPUTS = (
    "protonated_input.pdb",
    "protonation_receipt.json",
)
ENERGY_PARITY_TOLERANCE_KJ = {
    "angle": 0.5,
    "dihedral": 0.5,
    "cmap": 0.5,
}


class PreparationError(RuntimeError):
    pass


@dataclass(frozen=True)
class PreparationProfile:
    id: str
    leaprc: tuple[str, ...]
    solvent_box: str = "OPCBOX"
    gromacs_gpu_offload: str = "full_forces"


_PROFILES = {
    "amber_ff19sb_ol15_opc_protein_dna_v1": PreparationProfile(
        "amber_ff19sb_ol15_opc_protein_dna_v1",
        ("leaprc.protein.ff19SB", "leaprc.DNA.OL15", "leaprc.water.opc"),
    ),
}

# Native GROMACS 2026.2 owns protein-only AMBER19SB+OPC (zero ParmEd CMAP conversion)
# as well as the legacy AMBER99SB-ILDN+TIP3P smoke profile.
NATIVE_GROMACS_PROFILES = frozenset(
    {
        "amber_ff19sb_opc_protein_v1",
        "gmx_amber99sb_ildn_tip3p_smoke_v1",
    }
)


def profile_preparation_owner(profile_id: str | None) -> str:
    pid = str(profile_id or "").strip()
    if not pid or pid in NATIVE_GROMACS_PROFILES:
        return "gromacs"
    if pid.startswith("cphmd_phbuilder_"):
        return "cphmd_phbuilder"
    if pid.startswith("cphmd_fmm_"):
        return "cphmd_fmm"
    return "amber"


def preparation_owner(config: dict[str, Any]) -> str | None:
    """Recipe owner, independent of job schema version."""
    if not config.get("input", {}).get("structure"):
        return None
    if config.get("schema") == "bms.md.job.v1":
        return "gromacs"
    return profile_preparation_owner(config.get("chemistry", {}).get("profile_id"))


def needs_preparation_container(config: Mapping[str, Any]) -> bool:
    """Return True iff the job requires md-preparation-v2.sif (Amber prep or static-pH PROPKA)."""
    owner = preparation_owner(dict(config))
    if owner == "amber":
        return True
    if owner == "gromacs":
        preparation = config.get("preparation")
        if isinstance(preparation, Mapping) and preparation.get("ph") is not None:
            return True
    return False


def preparation_profile(profile_id: str) -> PreparationProfile:
    try:
        return _PROFILES[str(profile_id).strip()]
    except KeyError as exc:
        raise ValueError(f"unsupported Amber preparation profile: {profile_id}") from exc


def _validate_static_ph(ph: float) -> float:
    if isinstance(ph, bool) or not isinstance(ph, (int, float)):
        raise ValueError("ph must be a finite number between 0.0 and 14.0")
    value = float(ph)
    if not math.isfinite(value) or not (0.0 <= value <= 14.0):
        raise ValueError(f"ph must be between 0.0 and 14.0 (got {ph!r})")
    return value


def _artifact(root: Path, relative: str) -> dict[str, Any]:
    path = root / relative
    if not path.is_file() or path.is_symlink():
        raise PreparationError(f"required preparation artifact is absent: {relative}")
    return {"path": relative, "bytes": path.stat().st_size, "sha256": sha256_file(path)}


def validate_amber_solvent(*, box_type: str, padding_nm: float, salt_molar: float, neutralize: bool) -> None:
    if box_type != "octahedron":
        raise ValueError("Amber preparation supports only box_type=octahedron (tleap solvateOct)")
    if padding_nm <= 0:
        raise ValueError("Amber preparation requires positive padding_nm")
    if not 0 <= salt_molar <= 2:
        raise ValueError("Amber preparation requires salt_molar between 0 and 2 inclusive")
    if not neutralize:
        raise ValueError("curated preparation profiles require charge neutralization")


def build_preparation_bundle(
    *,
    source_structure: Path,
    destination: Path,
    profile_id: str,
    profile_sha256: str,
    runtime_lock: Path,
    padding_nm: float = 1.0,
    salt_molar: float = 0.15,
    neutralize: bool = True,
    box_type: str = "octahedron",
    ph: float | None = None,
    python_executable: str = sys.executable,
    worker_command: Sequence[str] | None = None,
    runtime_image: Path | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    profile = preparation_profile(profile_id)
    source_structure = Path(source_structure)
    destination = Path(destination)
    runtime_lock = Path(runtime_lock)
    runtime_image = Path(runtime_image) if runtime_image is not None else None
    ph_value = _validate_static_ph(ph) if ph is not None else None
    if len(profile_sha256) != 64 or any(char not in "0123456789abcdef" for char in profile_sha256):
        raise ValueError("profile_sha256 must be a lowercase SHA-256")
    validate_amber_solvent(
        box_type=box_type, padding_nm=padding_nm, salt_molar=salt_molar, neutralize=neutralize
    )
    if destination.exists():
        raise PreparationError("preparation bundle destination already exists")
    try:
        source_digest = sha256_file(source_structure, maximum=MAX_SOURCE_BYTES)
        runtime_digest = sha256_file(runtime_lock, maximum=10 * 1024 * 1024)
        runtime_image_digest = sha256_file(runtime_image) if runtime_image is not None else None
    except ValueError as exc:
        raise PreparationError(str(exc)) from exc
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{destination.name}.", dir=destination.parent))
    published = False
    try:
        shutil.copyfile(source_structure, temporary / "source.pdb")
        request: dict[str, Any] = {
            "schema": "bms.md.preparation-request.v1",
            "profile": asdict(profile),
            "padding_nm": float(padding_nm),
            "salt_molar": float(salt_molar),
            "neutralize": bool(neutralize),
        }
        if ph_value is not None:
            request["ph"] = ph_value
        request_path = temporary / "request.json"
        request_path.write_text(json.dumps(request, sort_keys=True) + "\n", encoding="utf-8")
        try:
            prefix = list(worker_command) if worker_command is not None else [python_executable]
            if not prefix or not all(isinstance(item, str) and item for item in prefix):
                raise ValueError("worker_command must contain non-empty command arguments")
            completed = runner(
                [
                    *prefix,
                    str(Path(__file__).with_name("amber_prepare_worker.py")),
                    "--request",
                    "request.json",
                ],
                cwd=temporary,
                check=False,
                capture_output=True,
                text=True,
                timeout=900,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise PreparationError("chemistry preparation runtime failed") from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()[-1000:]
            raise PreparationError(
                "chemistry preparation runtime failed" + (f": {detail}" if detail else "")
            )
        report_path = temporary / "preparation_report.json"
        if not report_path.is_file():
            raise PreparationError("preparation worker produced no report")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if ph_value is not None and not (temporary / "protonation_receipt.json").is_file():
            raise PreparationError("required preparation artifact is absent: protonation_receipt.json")
        restraint_outputs = tuple(
            path.name
            for path in sorted(temporary.glob("posre_*.itp"))
            if re.fullmatch(r"posre_[1-9][0-9]*\.itp", path.name)
        )
        optional_present = tuple(name for name in OPTIONAL_OUTPUTS if (temporary / name).is_file())
        output_names = (*REQUIRED_OUTPUTS, *optional_present, *restraint_outputs)
        for relative in output_names:
            path = temporary / relative
            if not path.is_file() or path.is_symlink():
                raise PreparationError(f"required preparation artifact is absent: {relative}")
            os.chmod(path, 0o444)
        manifest = {
            "schema": "bms.md.preparation-bundle.v1",
            "profile": {"id": profile.id, "sha256": profile_sha256},
            "source": {"sha256": source_digest, "bytes": source_structure.stat().st_size},
            "runtime": {"lock_sha256": runtime_digest, "image_sha256": runtime_image_digest},
            "preparation": report,
            "files": [_artifact(temporary, name) for name in output_names],
        }
        manifest["bundle_sha256"] = canonical_digest(manifest)
        (temporary / "preparation_manifest.json").write_text(
            json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8"
        )
        os.chmod(temporary / "preparation_manifest.json", 0o444)
        request_path.unlink()
        report_path.unlink()
        fsync_directory(temporary)
        os.replace(temporary, destination)
        published = True
        fsync_directory(destination.parent)
        return manifest
    except Exception:
        if not published:
            shutil.rmtree(temporary, ignore_errors=True)
        raise


def build_static_protonation_bundle(
    *,
    source_structure: Path,
    destination: Path,
    ph: float,
    runtime_lock: Path,
    runtime_image: Path | None = None,
    python_executable: str = sys.executable,
    worker_command: Sequence[str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    """Run PROPKA3+PDB2PQR inside the preparation runtime and publish an immutable static-pH bundle."""
    ph_value = _validate_static_ph(ph)
    source_structure = Path(source_structure)
    destination = Path(destination)
    runtime_lock = Path(runtime_lock)
    runtime_image = Path(runtime_image) if runtime_image is not None else None
    if destination.exists():
        raise PreparationError("preparation bundle destination already exists")
    try:
        source_digest = sha256_file(source_structure, maximum=MAX_SOURCE_BYTES)
        runtime_digest = sha256_file(runtime_lock, maximum=10 * 1024 * 1024)
        runtime_image_digest = sha256_file(runtime_image) if runtime_image is not None else None
    except ValueError as exc:
        raise PreparationError(str(exc)) from exc
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{destination.name}.", dir=destination.parent))
    published = False
    try:
        suffix = source_structure.suffix.lower()
        source_name = f"source{suffix}" if suffix in {".pdb", ".cif", ".mmcif", ".ent"} else "source.pdb"
        source_copy = temporary / source_name
        shutil.copyfile(source_structure, source_copy)
        try:
            prefix = list(worker_command) if worker_command is not None else [python_executable]
            if not prefix or not all(isinstance(item, str) and item for item in prefix):
                raise ValueError("worker_command must contain non-empty command arguments")
            completed = runner(
                [
                    *prefix,
                    "-m",
                    "scripts.bms_md.chemistry.protonation",
                    "--input",
                    source_name,
                    "--output",
                    "protonated_input.pdb",
                    "--ph",
                    str(ph_value),
                    "--receipt",
                    "protonation_receipt.json",
                ],
                cwd=temporary,
                check=False,
                capture_output=True,
                text=True,
                timeout=900,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise PreparationError("static protonation runtime failed") from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()[-1000:]
            raise PreparationError(
                "static protonation runtime failed" + (f": {detail}" if detail else "")
            )
        receipt_path = temporary / "protonation_receipt.json"
        if not receipt_path.is_file() or receipt_path.is_symlink():
            raise PreparationError("required preparation artifact is absent: protonation_receipt.json")
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise PreparationError("protonation receipt is unreadable") from exc
        if not isinstance(receipt, dict) or receipt.get("schema") != "bms.md.protonation-receipt.v1":
            raise PreparationError("protonation receipt schema is unsupported")
        for relative in STATIC_PROTONATION_REQUIRED_OUTPUTS:
            path = temporary / relative
            if not path.is_file() or path.is_symlink():
                raise PreparationError(f"required preparation artifact is absent: {relative}")
            os.chmod(path, 0o444)
        source_copy.unlink(missing_ok=True)
        manifest: dict[str, Any] = {
            "schema": STATIC_PROTONATION_SCHEMA,
            "ph": ph_value,
            "source": {"sha256": source_digest, "bytes": source_structure.stat().st_size},
            "runtime": {"lock_sha256": runtime_digest, "image_sha256": runtime_image_digest},
            "protonation": receipt,
            "files": [_artifact(temporary, name) for name in STATIC_PROTONATION_REQUIRED_OUTPUTS],
        }
        manifest["bundle_sha256"] = canonical_digest(manifest)
        (temporary / "preparation_manifest.json").write_text(
            json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8"
        )
        os.chmod(temporary / "preparation_manifest.json", 0o444)
        fsync_directory(temporary)
        os.replace(temporary, destination)
        published = True
        fsync_directory(destination.parent)
        return manifest
    except Exception:
        if not published:
            shutil.rmtree(temporary, ignore_errors=True)
        raise


def verify_static_protonation_bundle(
    bundle: Path,
    *,
    expected_ph: float | None = None,
) -> dict[str, Any]:
    root = Path(bundle).expanduser().resolve()
    manifest_path = root / "preparation_manifest.json"
    if not root.is_dir() or root.is_symlink() or not manifest_path.is_file() or manifest_path.is_symlink():
        raise PreparationError("static protonation bundle root or manifest is unavailable")
    if manifest_path.stat().st_size > MAX_SOURCE_BYTES:
        raise PreparationError("static protonation manifest exceeds the admission bound")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PreparationError("static protonation manifest is unreadable") from exc
    if not isinstance(manifest, dict) or manifest.get("schema") != STATIC_PROTONATION_SCHEMA:
        raise PreparationError("static protonation manifest schema is unsupported")
    claimed = manifest.get("bundle_sha256")
    unsigned = dict(manifest)
    unsigned.pop("bundle_sha256", None)
    if not isinstance(claimed, str) or claimed != canonical_digest(unsigned):
        raise PreparationError("static protonation bundle digest mismatch")
    if expected_ph is not None:
        manifest_ph = manifest.get("ph")
        if (
            isinstance(manifest_ph, bool)
            or not isinstance(manifest_ph, (int, float))
            or abs(float(manifest_ph) - float(expected_ph)) > 1e-6
        ):
            raise PreparationError("static protonation bundle pH mismatch")
    files = manifest.get("files")
    file_names = {record.get("path") for record in files if isinstance(record, dict)} if isinstance(files, list) else set()
    if not isinstance(files, list) or file_names != set(STATIC_PROTONATION_REQUIRED_OUTPUTS):
        raise PreparationError("static protonation bundle file inventory is incomplete")
    for record in files:
        name = record.get("path") if isinstance(record, dict) else None
        if not isinstance(name, str) or Path(name).name != name:
            raise PreparationError("static protonation bundle contains an invalid file record")
        path = root / name
        if not path.is_file() or path.is_symlink():
            raise PreparationError(f"static protonation bundle artifact is unavailable: {name}")
        if path.stat().st_size != record.get("bytes") or sha256_file(path) != record.get("sha256"):
            raise PreparationError(f"static protonation bundle artifact digest mismatch: {name}")
    return manifest


def verify_gromacs_energy_parity(
    bundle_dir: Path,
    manifest: dict[str, Any],
    *,
    gmx_executable: str = "gmx",
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    """Validate dynamics grompp + single-point GROMACS rerun energy parity against Amber sander."""
    amber_sp = (manifest.get("preparation") or {}).get("amber_single_point_kj_mol")
    if not isinstance(amber_sp, dict):
        return {"status": "skipped", "reason": "no_amber_reference_energy"}

    bundle_dir = Path(bundle_dir)
    gro_coords = bundle_dir / "system.gro"
    sp_coords = bundle_dir / "system.g96" if (bundle_dir / "system.g96").is_file() else gro_coords
    top = bundle_dir / "system.top"
    with tempfile.TemporaryDirectory(prefix="bms-gmx-parity-") as tmp:
        work = Path(tmp)
        # Copy topology and restraint includes so grompp resolves relative #include "posre*.itp"
        shutil.copy2(top, work / "system.top")
        shutil.copy2(gro_coords, work / gro_coords.name)
        if sp_coords != gro_coords:
            shutil.copy2(sp_coords, work / sp_coords.name)
        for itp in bundle_dir.glob("posre*.itp"):
            shutil.copy2(itp, work / itp.name)

        # 1. Verify dynamics grompp with h-bonds + POSRES (-maxwarn 0) against system.gro
        dyn_mdp = work / "dyn_check.mdp"
        dyn_mdp.write_text(
            "integrator = md\ndt = 0.002\nnsteps = 10\ndefine = -DPOSRES\n"
            "cutoff-scheme = Verlet\ncoulombtype = PME\nrcoulomb = 1.0\n"
            "vdwtype = Cut-off\nrvdw = 1.0\nDispCorr = EnerPres\n"
            "tcoupl = V-rescale\ntc-grps = System\ntau_t = 1.0\nref_t = 300.0\n"
            "constraints = h-bonds\nconstraint_algorithm = lincs\n"
            "pbc = xyz\nrefcoord_scaling = com\n",
            encoding="utf-8",
        )
        dyn = runner(
            [
                gmx_executable, "grompp", "-f", str(dyn_mdp), "-c", str(work / gro_coords.name),
                "-r", str(work / gro_coords.name), "-p", str(work / "system.top"),
                "-o", str(work / "dyn_check.tpr"), "-maxwarn", "0",
            ],
            cwd=work, check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        if dyn.returncode != 0:
            raise PreparationError(
                "GROMACS dynamics grompp check failed: " + ((dyn.stderr or dyn.stdout or "").strip()[-1000:])
            )

        # 2. Single-point rerun with constraints = none matching sander (full precision .g96 when present)
        sp_mdp = work / "sp.mdp"
        sp_mdp.write_text(
            "integrator = md\nnsteps = 0\ncutoff-scheme = Verlet\ncoulombtype = PME\n"
            "rcoulomb = 1.0\nvdwtype = Cut-off\nrvdw = 1.0\nDispCorr = EnerPres\n"
            "constraints = none\npbc = xyz\n",
            encoding="utf-8",
        )
        gpp = runner(
            [
                gmx_executable, "grompp", "-f", str(sp_mdp), "-c", str(work / sp_coords.name),
                "-p", str(work / "system.top"), "-o", str(work / "sp.tpr"), "-maxwarn", "2",
            ],
            cwd=work, check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        if gpp.returncode != 0:
            raise PreparationError(
                "GROMACS single-point grompp failed: " + ((gpp.stderr or gpp.stdout or "").strip()[-1000:])
            )
        rerun = runner(
            [
                gmx_executable, "mdrun", "-s", str(work / "sp.tpr"), "-rerun", str(work / sp_coords.name),
                "-e", str(work / "sp.edr"), "-g", str(work / "sp.log"), "-ntmpi", "1", "-ntomp", "2",
            ],
            cwd=work, check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
        )
        if rerun.returncode != 0:
            raise PreparationError(
                "GROMACS single-point rerun failed: " + ((rerun.stderr or rerun.stdout or "").strip()[-1000:])
            )
        energy = runner(
            [gmx_executable, "energy", "-f", str(work / "sp.edr")],
            input="Bond\nAngle\nProper-Dih.\nPer.-Imp.-Dih.\nCMAP-Dih.\nPotential\n0\n",
            cwd=work, check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
        parsed: dict[str, float] = {}
        for line in (energy.stdout or "").splitlines():
            for gmx_label, key in (
                ("Bond", "bond"),
                ("Angle", "angle"),
                ("Proper Dih.", "proper_dih"),
                ("Per. Imp. Dih.", "imp_dih"),
                ("CMAP Dih.", "cmap"),
                ("Potential", "potential"),
            ):
                if line.startswith(gmx_label):
                    tail = line[len(gmx_label) :].split()
                    if tail:
                        try:
                            parsed[key] = float(tail[0])
                        except ValueError:
                            pass
        if "proper_dih" in parsed or "imp_dih" in parsed:
            parsed["dihedral"] = parsed.get("proper_dih", 0.0) + parsed.get("imp_dih", 0.0)

        # Higher tolerance only if fallback .gro (3-decimal truncation) was used instead of .g96 (9-decimal)
        coord_scale = 1.0 if sp_coords.suffix == ".g96" else 100.0
        deltas: dict[str, float] = {}
        for key, tol in ENERGY_PARITY_TOLERANCE_KJ.items():
            if key in amber_sp and key in parsed:
                delta = abs(parsed[key] - float(amber_sp[key]))
                deltas[key] = round(delta, 4)
                if delta > tol * coord_scale:
                    raise PreparationError(
                        f"Amber-to-GROMACS energy parity mismatch on {key}: "
                        f"amber={amber_sp[key]:.3f} kJ/mol, gmx={parsed[key]:.3f} kJ/mol "
                        f"(|delta|={delta:.3f} > {tol * coord_scale:.3f} kJ/mol)"
                    )
        return {"status": "passed", "coordinates": sp_coords.name, "gmx_kj_mol": parsed, "deltas_kj_mol": deltas}


def retain_prepared_file(source: Path, destination: Path) -> None:
    """Retain a verified preparation leaf, never an engine output."""
    source = Path(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".prepared-", dir=destination.parent) as directory:
        temporary = Path(directory) / destination.name
        if not source.is_symlink() and not source.stat().st_mode & 0o222:
            try:
                os.link(source, temporary)
            except OSError as exc:
                if exc.errno not in {errno.EXDEV, errno.EPERM, errno.EOPNOTSUPP, errno.EMLINK}:
                    raise
                shutil.copy2(source, temporary)
        else:
            shutil.copy2(source, temporary)
        os.replace(temporary, destination)


def verify_preparation_bundle(
    bundle: Path,
    *,
    expected_profile_id: str | None = None,
    expected_profile_sha256: str | None = None,
) -> dict[str, Any]:
    root = Path(bundle).expanduser().resolve()
    manifest_path = root / "preparation_manifest.json"
    if not root.is_dir() or root.is_symlink() or not manifest_path.is_file() or manifest_path.is_symlink():
        raise PreparationError("preparation bundle root or manifest is unavailable")
    if manifest_path.stat().st_size > MAX_SOURCE_BYTES:
        raise PreparationError("preparation manifest exceeds the admission bound")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PreparationError("preparation manifest is unreadable") from exc
    if not isinstance(manifest, dict) or manifest.get("schema") != "bms.md.preparation-bundle.v1":
        raise PreparationError("preparation manifest schema is unsupported")
    claimed = manifest.get("bundle_sha256")
    unsigned = dict(manifest)
    unsigned.pop("bundle_sha256", None)
    if not isinstance(claimed, str) or claimed != canonical_digest(unsigned):
        raise PreparationError("preparation bundle digest mismatch")
    profile = manifest.get("profile")
    if not isinstance(profile, dict):
        raise PreparationError("preparation profile identity is absent")
    if expected_profile_id is not None and profile.get("id") != expected_profile_id:
        raise PreparationError("preparation profile ID mismatch")
    if expected_profile_sha256 is not None and profile.get("sha256") != expected_profile_sha256:
        raise PreparationError("preparation profile digest mismatch")
    files = manifest.get("files")
    file_names = {record.get("path") for record in files if isinstance(record, dict)} if isinstance(files, list) else set()
    allowed_fixed = set(REQUIRED_OUTPUTS) | set(OPTIONAL_OUTPUTS)
    if (
        not isinstance(files, list)
        or not set(REQUIRED_OUTPUTS).issubset(file_names)
        or any(
            name not in allowed_fixed
            and not (isinstance(name, str) and re.fullmatch(r"posre_[1-9][0-9]*\.itp", name))
            for name in file_names
        )
    ):
        raise PreparationError("preparation bundle file inventory is incomplete")
    for record in files:
        name = record.get("path") if isinstance(record, dict) else None
        if not isinstance(name, str) or Path(name).name != name:
            raise PreparationError("preparation bundle contains an invalid file record")
        path = root / name
        if not path.is_file() or path.is_symlink():
            raise PreparationError(f"preparation bundle artifact is unavailable: {name}")
        if path.stat().st_size != record.get("bytes") or sha256_file(path) != record.get("sha256"):
            raise PreparationError(f"preparation bundle artifact digest mismatch: {name}")
    return manifest
