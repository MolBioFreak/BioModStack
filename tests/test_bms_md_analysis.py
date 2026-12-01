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


def test_collect_analysis_publishes_verified_sidecar_and_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    monkeypatch.delenv("BMS_COMPONENT_RUNTIME", raising=False)
    parent_root = tmp_path / "parent"
    replica_dir = parent_root / "replicas" / "replica_0"
    replica_dir.mkdir(parents=True)
    replica_manifest = replica_dir / "manifest.json"
    replica_bytes = json.dumps({"replica": 0, "config": {}}).encode("utf-8")
    replica_manifest.write_bytes(replica_bytes)
    replica_sha = hashlib.sha256(replica_bytes).hexdigest()

    aggregate_manifest = parent_root / "manifest.json"
    aggregate_manifest.write_text(
        json.dumps(
            {
                "schema": "bms.md.aggregate.v1",
                "status": "completed",
                "job_id": "job-md-test",
                "replicas": [{"replica_index": 0}],
            }
        ),
        encoding="utf-8",
    )

    child_dir = tmp_path / "child_0"
    child_dir.mkdir()
    report_bytes = json.dumps({"rmsd": [0.1, 0.2]}).encode("utf-8")
    (child_dir / "md_analysis_replica_0.json").write_bytes(report_bytes)
    sidecar = {
        "schema": "bms.md.analysis-artifacts.v1",
        "status": "completed",
        "job_id": "job-md-test",
        "replica": 0,
        "input_manifest_sha256": replica_sha,
        "artifacts": {
            "summary": {
                "path": "md_analysis_replica_0.json",
                "bytes": len(report_bytes),
                "sha256": hashlib.sha256(report_bytes).hexdigest(),
                "semantic_role": "analysis_summary",
            }
        },
    }
    (child_dir / "md_analysis_replica_0.artifacts.json").write_text(json.dumps(sidecar), encoding="utf-8")

    child_status = tmp_path / "child_status.json"
    child_status.write_text(
        json.dumps({"child_output_dirs": [str(child_dir)], "child_ids": ["child-0"], "failed": 0, "cancelled": 0}),
        encoding="utf-8",
    )

    collection = collect_analysis.collect_analysis(child_status, aggregate_manifest, parent_root)
    assert collection["status"] == "completed"
    assert collection["completed_analysis_children"] == 1
    assert (parent_root / "analysis" / "manifest.json").is_file()
    assert (parent_root / "analysis" / "md_analysis_replica_0.json").read_bytes() == report_bytes
