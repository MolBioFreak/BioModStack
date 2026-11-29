"""Behavioral tests for MDAnalysis analyzers, PBC/alignment safeguards, stat fingerprinting, and WHAM."""
from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.bms_md import analysis, analyzers, collect_analysis


def test_solvent_ions_and_virtual_sites_excluded_from_ligand_detection() -> None:
    excl = analyzers._COMMON_SOLVENT_AND_ION_EXCLUSION
    for token in ("OPC", "TIP4P", "Na+", "Cl-", "NA", "CL", "EP*", "MW", "LP*"):
        assert token in excl, f"missing solvent/ion/EP exclusion token {token!r}"
    src = Path(analyzers.__file__).read_text()
    assert "drt4_observables_v1" not in src
    # Protein C-alpha (name CA) must never be matched as calcium metal
    assert "(not protein and not nucleic) and (resname MG" in src


def test_protein_chains_fallback_uses_segments_and_chainids() -> None:
    class FakeAtoms:
        def __init__(self, n: int):
            self.n_atoms = n

        def select_atoms(self, expr: str):
            return self

    seg1 = SimpleNamespace(atoms=FakeAtoms(10))
    seg2 = SimpleNamespace(atoms=FakeAtoms(12))
    protein = SimpleNamespace(segments=[seg1, seg2])
    chains = analyzers._protein_chains(SimpleNamespace(), protein)
    assert len(chains) == 2
    assert [c.n_atoms for c in chains] == [10, 12]


def test_verify_artifact_uses_stat_fingerprint_for_large_files_without_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    blob = tmp_path / "traj.xtc"
    payload = b"x" * 1024
    blob.write_bytes(payload)
    record = {
        "role": "production_trajectory",
        "path": "traj.xtc",
        "sha256": hashlib.sha256(payload).hexdigest(),
        "bytes": len(payload),
    }
    snap_dir = tmp_path / "snap"
    snap_dir.mkdir()
    fps: list[tuple[Path, tuple[int, int, int, int, int]]] = []
    monkeypatch.setattr(analysis, "MAX_INLINE_SNAPSHOT_BYTES", 100)
    resolved, digest = analysis._verify_artifact(tmp_path, record, snapshot_root=snap_dir, fingerprints=fps)
    assert resolved == blob.resolve()
    assert digest == record["sha256"]
    assert len(fps) == 1
    assert list(snap_dir.iterdir()) == []


def test_pull_coordinate_reports_skips_header_and_respects_max_points(tmp_path: Path) -> None:
    xvg = tmp_path / "pullx.xvg"
    lines = ["# comment", '@ title "Pull"', '@ s0 legend "d"']
    lines.extend(f"{i * 1.0:.2f}  {0.5 + 0.01 * i:.4f}" for i in range(50))
    xvg.write_text("\n".join(lines) + "\n")
    reports = analyzers.pull_coordinate_reports(xvg, [{"column": 1, "name": "coord1"}], replica=0, max_points=10)
    assert len(reports) == 1
    assert reports[0]["status"] == "completed"
    assert len(reports[0]["points"]) == 10
    assert reports[0]["points"][0]["time_ps"] == pytest.approx(0.0)


def test_collect_analysis_exports_wham_runner_and_collector() -> None:
    assert callable(collect_analysis.run_native_wham)
    assert callable(collect_analysis.collect_analysis)
