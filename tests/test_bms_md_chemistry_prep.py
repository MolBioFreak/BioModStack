"""Behavioral tests for MD chemistry preparation, ParmEd CMAP splitting, and GROMACS energy parity."""
from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.bms_md.chemistry import amber_prepare_worker as worker
from scripts.bms_md.chemistry import prepare


def test_profile_preparation_owner_uses_native_gromacs_for_proteins_and_amber_for_dna() -> None:
    assert prepare.profile_preparation_owner("amber_ff19sb_opc_protein_v1") == "gromacs"
    assert prepare.profile_preparation_owner("gmx_amber99sb_ildn_tip3p_smoke_v1") == "gromacs"
    assert prepare.profile_preparation_owner("amber_ff19sb_ol15_opc_protein_dna_v1") == "amber"
    assert prepare.profile_preparation_owner(None) == "gromacs"


def test_validate_amber_solvent_enforces_physical_bounds() -> None:
    prepare.validate_amber_solvent(box_type="octahedron", padding_nm=1.0, salt_molar=0.15, neutralize=True)
    with pytest.raises(ValueError, match="octahedron"):
        prepare.validate_amber_solvent(box_type="dodecahedron", padding_nm=1.0, salt_molar=0.15, neutralize=True)
    with pytest.raises(ValueError, match="padding_nm"):
        prepare.validate_amber_solvent(box_type="octahedron", padding_nm=0.0, salt_molar=0.15, neutralize=True)
    with pytest.raises(ValueError, match="salt_molar"):
        prepare.validate_amber_solvent(box_type="octahedron", padding_nm=1.0, salt_molar=-0.1, neutralize=True)


def test_split_cmap_atom_types_prevents_parmed_xc_collision() -> None:
    """ParmEd #1292: distinct CmapType tables on shared 'XC' CA atoms must get unique XC_1..XC_k types."""
    atom_type_xc = SimpleNamespace(name="XC", number=6, mass=12.01, atomic_number=6)
    a1 = SimpleNamespace(type="XC", atom_type=atom_type_xc)
    a2 = SimpleNamespace(type="XC", atom_type=atom_type_xc)
    a3 = SimpleNamespace(type="XC", atom_type=atom_type_xc)
    a4 = SimpleNamespace(type="N", atom_type=SimpleNamespace(name="N", number=7, mass=14.01, atomic_number=7))
    cmap_gly = SimpleNamespace(grid=[1.0, 2.0])
    cmap_ala = SimpleNamespace(grid=[3.0, 4.0])
    structure = SimpleNamespace(
        atoms=[a1, a2, a3, a4],
        cmap_types=[cmap_gly, cmap_ala],
        cmaps=[
            SimpleNamespace(atom1=a4, atom2=a4, atom3=a1, atom4=a4, atom5=a4, type=cmap_gly),
            SimpleNamespace(atom1=a4, atom2=a4, atom3=a2, atom4=a4, atom5=a4, type=cmap_ala),
            SimpleNamespace(atom1=a4, atom2=a4, atom3=a3, atom4=a4, atom5=a4, type=cmap_gly),
        ],
    )
    summary = worker.split_cmap_atom_types(structure)
    assert summary["distinct_amber_cmap_types"] == 2
    assert summary["split_atom_types_created"] == 1
    assert summary["atoms_retyped"] == 1
    assert a1.type == a3.type == "XC"
    assert a2.type == "XC_1"
    assert a1.atom_type is not a2.atom_type
    assert a2.atom_type.name == "XC_1"
    assert a4.type == "N"


def test_preprocess_pdb_strips_conect_records(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "in.pdb"
    dst = tmp_path / "out.pdb"
    src.write_text("ATOM      1  CA  ALA A   1       1.000   2.000   3.000  1.00  0.00           C\nEND\n")

    def fake_run(cmd, **kwargs):
        out_path = Path(cmd[cmd.index("-o") + 1])
        out_path.write_text(
            "ATOM      1  SG  CYX A   1       1.000   2.000   3.000  1.00  0.00           S\n"
            "CONECT    1    2\n"
            "END\n"
        )
        out_path.with_name(f"{out_path.stem}_sslink").write_text("1 2\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(worker.subprocess, "run", fake_run)
    sslinks = worker._preprocess_pdb_with_pdb4amber(src, dst)
    assert sslinks == ["bond system.1.SG system.2.SG"]
    assert "CONECT" not in dst.read_text()


def test_verify_gromacs_energy_parity_accepts_within_tolerance_and_rejects_cmap_drift(tmp_path: Path) -> None:
    (tmp_path / "system.top").write_text("[ system ]\ntest\n")
    (tmp_path / "system.gro").write_text("test\n0\n   1 1 1\n")
    (tmp_path / "system.g96").write_text("TITLE\ntest\nEND\n")
    manifest = {
        "preparation": {
            "amber_single_point_kj_mol": {
                "angle": 100.0,
                "dihedral": 200.0,
                "cmap": 50.0,
            }
        }
    }

    def make_runner(cmap_val: float):
        def fake_runner(cmd, **kwargs):
            sub = cmd[1] if len(cmd) > 1 else ""
            if sub == "energy":
                stdout = (
                    f"Angle                      {100.05:.6f}        --         0          0  (kJ/mol)\n"
                    f"Proper Dih.                {150.00:.6f}        --         0          0  (kJ/mol)\n"
                    f"Per. Imp. Dih.             {50.02:.6f}        --         0          0  (kJ/mol)\n"
                    f"CMAP Dih.                  {cmap_val:.6f}        --         0          0  (kJ/mol)\n"
                )
                return subprocess.CompletedProcess(cmd, 0, stdout, "")
            return subprocess.CompletedProcess(cmd, 0, "ok", "")
        return fake_runner

    ok = prepare.verify_gromacs_energy_parity(tmp_path, manifest, runner=make_runner(50.01))
    assert ok["status"] == "passed"
    assert ok["coordinates"] == "system.g96"
    assert ok["deltas_kj_mol"]["cmap"] == pytest.approx(0.01, abs=1e-4)

    with pytest.raises(prepare.PreparationError, match="parity"):
        prepare.verify_gromacs_energy_parity(tmp_path, manifest, runner=make_runner(58.5))
