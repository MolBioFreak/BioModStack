from __future__ import annotations

import argparse
import copy
import io
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

KCAL_TO_KJ = 4.184
WATER_NAMES = {"HOH", "WAT", "OPC", "TIP3", "TIP4", "SOL", "T3P", "DOD"}
ION_NAMES = {"NA", "CL", "Na+", "Cl-", "K+", "SOD", "CLA"}
AMBER_SINGLE_POINT_INPUT = """single point energy verification
&cntrl
  imin=1,
  maxcyc=0,
  ntpr=1,
  ntb=1,
  cut=10.0,
  ntc=1,
  ntf=1,
  iwrap=0,
/
"""


def _convert_mmcif_to_single_model_pdb(source_text: str, destination: Path) -> None:
    from Bio.PDB import MMCIFParser, PDBIO

    parser = MMCIFParser(QUIET=True)
    structure = parser.get_structure("source", io.StringIO(source_text))
    models = list(structure.get_models())
    if len(models) != 1:
        raise ValueError(
            f"Amber preparation requires a single-model structure (found {len(models)} models); "
            "select a specific MODEL before preparation."
        )
    io_writer = PDBIO()
    io_writer.set_structure(structure)
    io_writer.save(str(destination))


def _check_single_model_pdb(source_text: str) -> None:
    model_lines = [line for line in source_text.splitlines() if line.startswith("MODEL ")]
    if len(model_lines) > 1:
        raise ValueError(
            f"Amber preparation requires a single-model PDB (found {len(model_lines)} MODEL records); "
            "select a specific MODEL before preparation."
        )


def _preprocess_pdb_with_pdb4amber(source: Path, destination: Path) -> list[str]:
    """Normalize input (PDB or mmCIF) using pdb4amber for clean CYX, TER, altLoc, and H handling."""
    source_text = source.read_text(encoding="utf-8", errors="strict")
    working_input = Path("_raw_input.pdb")
    if any(line.lstrip().startswith("_atom_site.") for line in source_text.splitlines()):
        _convert_mmcif_to_single_model_pdb(source_text, working_input)
    else:
        _check_single_model_pdb(source_text)
        working_input.write_text(source_text, encoding="utf-8")

    pdb4amber = Path(sys.executable).resolve().parent / "pdb4amber"
    cleaned_raw = Path("_pdb4amber_out.pdb")
    completed = subprocess.run(
        [str(pdb4amber), "-i", str(working_input), "-o", str(cleaned_raw), "--dry", "--nohyd"],
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    if completed.returncode != 0 or not cleaned_raw.is_file():
        detail = ((completed.stderr or "") + "\n" + (completed.stdout or "")).strip()[-1200:]
        raise RuntimeError(f"pdb4amber failed: {detail}")

    # Strip CONECT lines so explicit disulfide bond commands from _sslink never duplicate PDB CONECT bonds.
    cleaned_lines = [
        line for line in cleaned_raw.read_text(encoding="utf-8").splitlines()
        if not line.startswith("CONECT")
    ]
    destination.write_text("\n".join(cleaned_lines) + "\n", encoding="utf-8")

    disulfide_bonds: list[str] = []
    sslink_path = Path("_pdb4amber_out_sslink")
    if sslink_path.is_file():
        for raw in sslink_path.read_text(encoding="utf-8").splitlines():
            parts = raw.split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                disulfide_bonds.append(f"bond system.{parts[0]}.SG system.{parts[1]}.SG")

    for tmp in (
        working_input,
        cleaned_raw,
        sslink_path,
        Path("_pdb4amber_out_renum.txt"),
        Path("_pdb4amber_out_nonprot.pdb"),
        Path("_pdb4amber_out_water.pdb"),
    ):
        tmp.unlink(missing_ok=True)
    return disulfide_bonds


def _assign_static_protonation_in_place(pdb_path: Path, ph: float, receipt_path: Path) -> dict[str, Any]:
    try:
        from scripts.bms_md.chemistry.protonation import assign_static_protonation
    except ImportError:
        from protonation import assign_static_protonation  # type: ignore[no-redef]

    protonated_tmp = pdb_path.with_name(f"_{pdb_path.stem}_protonated.pdb")
    try:
        receipt = assign_static_protonation(pdb_path, protonated_tmp, float(ph), receipt_path)
        protonated_tmp.replace(pdb_path)
        return receipt
    except Exception:
        protonated_tmp.unlink(missing_ok=True)
        raise


def split_cmap_atom_types(structure: Any) -> dict[str, int]:
    """Split shared central CMAP atom types (e.g. ff19SB XC) per distinct CMAP grid.

    GROMACS [ cmaptypes ] matches by 5-atom-type tuple, whereas AMBER ff19SB assigns
    up to 16 distinct amino-acid CMAP grids onto the same generic backbone CA type `XC`.
    Without splitting, ParmEd's GromacsTopologyFile.write(..., allow_unequal_duplicates=True)
    silently discards all grids after the first (ParmEd Issue #1292).
    """
    key_grids: dict[tuple[str, str, str, str, str], list[Any]] = {}
    split_types: dict[str, Any] = {}
    split_atoms = 0
    for cmap in getattr(structure, "cmaps", ()):
        if cmap.type is None:
            continue
        orig_key = (
            cmap.atom1.type,
            cmap.atom2.type,
            cmap.atom3.type,
            cmap.atom4.type,
            cmap.atom5.type,
        )
        grids = key_grids.setdefault(orig_key, [])
        grid_idx = next((idx for idx, existing in enumerate(grids) if existing == cmap.type), None)
        if grid_idx is None:
            grid_idx = len(grids)
            grids.append(cmap.type)
        if grid_idx > 0:
            center = cmap.atom3
            new_name = f"{center.type}_{grid_idx}"
            if new_name not in split_types:
                atom_type = copy.copy(center.atom_type)
                atom_type.name = new_name
                split_types[new_name] = atom_type
            center.atom_type = split_types[new_name]
            center.type = new_name
            split_atoms += 1
    return {
        "distinct_amber_cmap_types": len(getattr(structure, "cmap_types", ())),
        "split_atom_types_created": len(split_types),
        "atoms_retyped": split_atoms,
    }


def _leap_script(
    profile: dict[str, Any],
    padding_nm: float,
    positive_ions: int,
    negative_ions: int,
    prefix: str,
    disulfide_bonds: list[str],
) -> str:
    lines = [
        *(f"source {name}" for name in profile["leaprc"]),
        "system = loadPdb prepared_input.pdb",
        *disulfide_bonds,
        "check system",
        f"solvateOct system {profile['solvent_box']} {padding_nm * 10.0:.6f}",
    ]
    if positive_ions:
        lines.append(f"addIonsRand system Na+ {positive_ions}")
    if negative_ions:
        lines.append(f"addIonsRand system Cl- {negative_ions}")
    lines.extend(
        (
            f"saveAmberParm system {prefix}.prmtop {prefix}.inpcrd",
            f"savePdb system {prefix}.pdb",
            "quit",
            "",
        )
    )
    return "\n".join(lines)


def _run_tleap(script_name: str) -> str:
    tleap = Path(sys.executable).resolve().parent / "tleap"
    completed = subprocess.run(
        [str(tleap), "-f", script_name], check=False, capture_output=True, text=True, timeout=600
    )
    output = (completed.stdout or "") + "\n" + (completed.stderr or "")
    summary = re.search(r"Exiting LEaP: Errors = (\d+); Warnings = (\d+); Notes = (\d+)", output)
    warning_bodies = re.findall(r"teLeap: Warning!\n([^\n]+)", output)
    allowed_warning_starts = (
        "The unperturbed charge of the unit",
        "Close contact of",
        " Converting N-terminal residue name",
        " Converting C-terminal residue name",
        "There is a bond of",
    )
    unexplained = [body for body in warning_bodies if not body.startswith(allowed_warning_starts)]
    if completed.returncode != 0 or summary is None or int(summary.group(1)) or unexplained:
        raise RuntimeError("tleap failed closed: " + output.strip()[-1200:])
    return output


def _composition(structure: Any) -> tuple[int, int, float]:
    waters = sum(1 for residue in structure.residues if residue.name in WATER_NAMES)
    ions = sum(1 for residue in structure.residues if residue.name in ION_NAMES)
    charge = float(sum(float(atom.charge) for atom in structure.atoms))
    return waters, ions, charge


def _install_position_restraints(topology_path: Path) -> int:
    lines = topology_path.read_text(encoding="utf-8").splitlines()
    molecule_headers = [index for index, line in enumerate(lines) if line.strip() == "[ moleculetype ]"]
    system_headers = [index for index, line in enumerate(lines) if line.strip() == "[ system ]"]
    if not molecule_headers or not system_headers:
        raise RuntimeError("prepared topology does not expose bounded molecule types")

    insertions: list[tuple[int, list[str]]] = []
    total_restrained = 0
    restraint_ordinal = 0
    boundaries = [*molecule_headers[1:], system_headers[0]]
    for start, end in zip(molecule_headers, boundaries, strict=True):
        atoms_header = next(
            (index for index in range(start + 1, end) if lines[index].strip() == "[ atoms ]"),
            None,
        )
        if atoms_header is None:
            continue
        atom_end = next(
            (index for index in range(atoms_header + 1, end) if lines[index].strip().startswith("[")),
            end,
        )
        restrained: list[int] = []
        for line in lines[atoms_header + 1 : atom_end]:
            fields = line.split(";", 1)[0].split()
            if len(fields) < 8 or not fields[0].isdigit():
                continue
            residue_name = fields[3]
            try:
                mass = float(fields[7])
            except ValueError:
                continue
            if residue_name not in WATER_NAMES | ION_NAMES and mass > 2.0:
                restrained.append(int(fields[0]))
        if not restrained:
            continue
        filename = "posre.itp" if restraint_ordinal == 0 else f"posre_{restraint_ordinal}.itp"
        Path(filename).write_text(
            "[ position_restraints ]\n; atom  type      fx      fy      fz\n"
            + "".join(f"{index:8d}     1  1000.0  1000.0  1000.0\n" for index in restrained),
            encoding="utf-8",
        )
        insertions.append((end, ["#ifdef POSRES", f'#include "{filename}"', "#endif", ""]))
        total_restrained += len(restrained)
        restraint_ordinal += 1

    if not total_restrained:
        raise RuntimeError("prepared solute has no heavy atoms for position restraints")
    for insertion, include in reversed(insertions):
        lines[insertion:insertion] = include
    topology_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return total_restrained


def _write_g96_coordinates(structure: Any, destination: Path) -> None:
    """Write full-precision GROMOS96 (.g96) coordinates (nm, 9 decimals) for exact energy parity checks."""
    lines = ["TITLE", "BioModStack Amber high-precision coordinates", "END", "POSITIONRED"]
    for atom in structure.atoms:
        # ParmEd coordinates are in Angstroms; .g96 expects nanometers.
        lines.append(f"{atom.xx / 10.0:15.9f}{atom.xy / 10.0:15.9f}{atom.xz / 10.0:15.9f}")
    lines.append("END")
    if structure.box_vectors is not None:
        # Convert Triclinic box vectors (in Angstroms -> nm) to G96 BOX row-major format
        import parmed.unit as u

        vecs = structure.box_vectors.value_in_unit(u.nanometer)
        ax, ay, az = vecs[0]
        bx, by, bz = vecs[1]
        cx, cy, cz = vecs[2]
        lines.extend(
            [
                "BOX",
                f"{ax:15.9f}{by:15.9f}{cz:15.9f}{ay:15.9f}{az:15.9f}{bx:15.9f}{bz:15.9f}{cx:15.9f}{cy:15.9f}",
                "END",
            ]
        )
    destination.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _compute_amber_single_point_energy() -> dict[str, float]:
    """Run 0-step Amber sander evaluation to record ground-truth energies for GROMACS parity checks."""
    sander = Path(sys.executable).resolve().parent / "sander"
    Path("amber_sp.in").write_text(AMBER_SINGLE_POINT_INPUT, encoding="utf-8")
    completed = subprocess.run(
        [
            str(sander),
            "-O",
            "-i",
            "amber_sp.in",
            "-p",
            "system.prmtop",
            "-c",
            "system.inpcrd",
            "-o",
            "amber_sp.out",
            "-r",
            "amber_sp.rst",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    if completed.returncode != 0 or not Path("amber_sp.out").is_file():
        detail = ((completed.stderr or "") + "\n" + (completed.stdout or "")).strip()[-1200:]
        raise RuntimeError(f"Amber sander single-point energy evaluation failed: {detail}")
    out_text = Path("amber_sp.out").read_text(encoding="utf-8", errors="replace")
    block = re.search(
        r"NSTEP\s+ENERGY.*?\n\s*1\s+([-0-9.eE+]+).*?(BOND\s+=.*?)(?:\n\s*---|\Z)",
        out_text,
        re.S,
    )
    if block is None:
        raise RuntimeError("Could not parse Amber sander single-point energy block")
    energies_kj: dict[str, float] = {"potential": round(float(block.group(1)) * KCAL_TO_KJ, 4)}
    section = block.group(2)
    for label, key in (
        ("BOND", "bond"),
        ("ANGLE", "angle"),
        ("DIHED", "dihedral"),
        ("CMAP", "cmap"),
        ("VDWAALS", "vdw"),
        ("EELEC", "coulomb"),
    ):
        match = re.search(rf"\b{label}\s*=\s*([-0-9.eE+]+)", section)
        if match is not None:
            energies_kj[key] = round(float(match.group(1)) * KCAL_TO_KJ, 4)
    return energies_kj


def prepare(request_path: Path) -> dict[str, Any]:
    import parmed

    request = json.loads(request_path.read_text(encoding="utf-8"))
    if request.get("schema") != "bms.md.preparation-request.v1":
        raise ValueError("unsupported preparation request")
    profile = request["profile"]
    padding_nm = float(request["padding_nm"])
    salt_molar = float(request["salt_molar"])
    neutralize = bool(request["neutralize"])
    static_ph = request.get("ph")
    disulfide_bonds = _preprocess_pdb_with_pdb4amber(Path("source.pdb"), Path("prepared_input.pdb"))

    protonation_receipt: dict[str, Any] | None = None
    if static_ph is not None:
        protonation_receipt = _assign_static_protonation_in_place(
            Path("prepared_input.pdb"),
            float(static_ph),
            Path("protonation_receipt.json"),
        )

    Path("prepass.leap").write_text(
        _leap_script(profile, padding_nm, 0, 0, "prepass", disulfide_bonds), encoding="utf-8"
    )
    _run_tleap("prepass.leap")
    prepass = parmed.load_file("prepass.prmtop", "prepass.inpcrd")
    prepass_waters, _, prepass_charge = _composition(prepass)
    if neutralize and abs(prepass_charge - round(prepass_charge)) > 0.05:
        raise RuntimeError(
            f"Solute prepass charge {prepass_charge:.4f}e is non-integer; cannot neutralize safely."
        )
    salt_pairs = max(0, int(round(prepass_waters * salt_molar / 55.5)))
    neutral_positive = max(0, -int(round(prepass_charge))) if neutralize else 0
    neutral_negative = max(0, int(round(prepass_charge))) if neutralize else 0

    Path("final.leap").write_text(
        _leap_script(
            profile,
            padding_nm,
            neutral_positive + salt_pairs,
            neutral_negative + salt_pairs,
            "system",
            disulfide_bonds,
        ),
        encoding="utf-8",
    )
    _run_tleap("final.leap")
    structure = parmed.load_file("system.prmtop", "system.inpcrd")
    cmap_split = split_cmap_atom_types(structure)
    structure.save("system.top", overwrite=True)
    structure.save("system.gro", overwrite=True)
    _write_g96_coordinates(structure, Path("system.g96"))

    top_text = Path("system.top").read_text(encoding="utf-8")
    exported_cmap_entries = sum(
        1
        for line in top_text.splitlines()
        if re.match(r"^\s*\S+\s+\S+\s+\S+\s+\S+\s+\S+\s+1\s+24\s+24\b", line)
    )
    if cmap_split["distinct_amber_cmap_types"] > 0 and exported_cmap_entries < cmap_split["distinct_amber_cmap_types"]:
        raise RuntimeError(
            f"ParmEd GROMACS CMAP export lost grids: expected {cmap_split['distinct_amber_cmap_types']}, "
            f"wrote {exported_cmap_entries}."
        )

    restrained_heavy_atoms = _install_position_restraints(Path("system.top"))
    waters, ions, net_charge = _composition(structure)
    if neutralize and abs(net_charge) > 1e-3:
        raise RuntimeError(f"Prepared system failed charge neutralization: net_charge={net_charge:.6f}e")
    realized_salt = (salt_pairs / waters * 55.5) if waters else 0.0
    amber_single_point = _compute_amber_single_point_energy()

    report = {
        "schema": "bms.md.preparation-report.v2",
        "profile_id": profile["id"],
        "leaprc": list(profile["leaprc"]),
        "solvent_box": profile["solvent_box"],
        "gromacs_gpu_offload": profile["gromacs_gpu_offload"],
        "padding_nm": padding_nm,
        "requested_ionic_strength_molar": salt_molar,
        "realized_salt_pair_molar": round(realized_salt, 6),
        "neutralize": neutralize,
        "added_salt_pairs": salt_pairs,
        "disulfide_bond_count": len(disulfide_bonds),
        "restrained_heavy_atom_count": restrained_heavy_atoms,
        "atom_count": len(structure.atoms),
        "residue_count": len(structure.residues),
        "water_count": waters,
        "ion_count": ions,
        "net_charge_e": round(net_charge, 6),
        "parmed_version": parmed.__version__,
        "cmap_export": {**cmap_split, "exported_gromacs_cmaptypes": exported_cmap_entries},
        "amber_single_point_kj_mol": amber_single_point,
    }
    if protonation_receipt is not None:
        report["static_ph"] = float(static_ph)
        report["protonation_method"] = protonation_receipt.get("method")
        report["protonation_net_charge"] = protonation_receipt.get("net_charge")
    Path("preparation_report.json").write_text(
        json.dumps(report, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8"
    )
    for name in (
        "prepared_input.pdb",
        "prepass.leap",
        "prepass.prmtop",
        "prepass.inpcrd",
        "prepass.pdb",
        "final.leap",
        "amber_sp.in",
        "amber_sp.out",
        "amber_sp.rst",
        "mdinfo",
    ):
        Path(name).unlink(missing_ok=True)
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", type=Path, required=True)
    args = parser.parse_args()
    prepare(args.request)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
