"""Single-load model reuse & output parity tests for Workstream 4 (R15, R16, C10)."""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import importlib.metadata
import json
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import run_resequence_designer as runner  # noqa: E402
import run_ligandmpnn_design as lmpnn_mod  # noqa: E402
import run_protonpottsmpnn_design as pp_mod  # noqa: E402
from services.caliby_native import read_native_results  # noqa: E402
from services.resequence_designers import build_template  # noqa: E402


def _make_pdb(residues: list[tuple[str, int, str, str]]) -> str:
    """Build a minimal valid backbone PDB (N, CA, C, O) parseable by Biotite."""
    lines = []
    serial = 1
    for idx, (chain, res_id, ins, res_name) in enumerate(residues):
        x0 = idx * 3.8
        for atom, dx, dy, dz, elem in (
            ("N", -1.2, 0.0, 0.0, "N"),
            ("CA", 0.0, 0.0, 0.0, "C"),
            ("C", 1.2, 0.0, 0.0, "C"),
            ("O", 1.2, 1.2, 0.0, "O"),
        ):
            lines.append(
                f"ATOM  {serial:5d}  {atom:<3s} {res_name:>3s} {chain}{res_id:4d}{ins:1s}   "
                f"{x0 + dx:8.3f}{dy:8.3f}{dz:8.3f}  1.00 20.00           {elem}\n"
            )
            serial += 1
    lines.append("END\n")
    return "".join(lines)


def _make_cif(tag: str, residues: list[tuple[str, int, str]], *, x_offset: float = 0.0) -> str:
    """Build a minimal valid mmCIF structure parseable by Biotite with auth fields."""
    header = (
        f"data_{tag}\n#\nloop_\n"
        "_atom_site.group_PDB\n"
        "_atom_site.id\n"
        "_atom_site.type_symbol\n"
        "_atom_site.label_atom_id\n"
        "_atom_site.label_comp_id\n"
        "_atom_site.label_asym_id\n"
        "_atom_site.label_entity_id\n"
        "_atom_site.label_seq_id\n"
        "_atom_site.Cartn_x\n"
        "_atom_site.Cartn_y\n"
        "_atom_site.Cartn_z\n"
        "_atom_site.occupancy\n"
        "_atom_site.B_iso_or_equiv\n"
        "_atom_site.auth_seq_id\n"
        "_atom_site.auth_comp_id\n"
        "_atom_site.auth_asym_id\n"
        "_atom_site.auth_atom_id\n"
        "_atom_site.pdbx_PDB_model_num\n"
    )
    rows = []
    for idx, (chain, res_id, res_name) in enumerate(residues, start=1):
        x = x_offset + idx * 3.8
        rows.append(
            f"ATOM {idx} C CA {res_name} {chain} 1 {idx} {x:.3f} 0.000 0.000 "
            f"1.00 20.00 {res_id} {res_name} {chain} CA 1\n"
        )
    return header + "".join(rows) + "#\n"


def _forbid_subprocess(monkeypatch):
    def _boom(*args, **kwargs):
        raise AssertionError(f"Unexpected subprocess call: {args!r} {kwargs!r}")

    monkeypatch.setattr(subprocess, "run", _boom)


# ---------------------------------------------------------------------------
# R15: LigandMPNN single-load in-process execution & parity
# ---------------------------------------------------------------------------


class _FakeMPNNResult:
    def __init__(self, input_dict: dict, batch_idx: int, design_idx: int):
        self.input_dict = copy.deepcopy(input_dict)
        stem = Path(input_dict["structure_path"]).stem
        self._stem = stem
        self._design_idx = design_idx
        self.output_dict = {
            "model_type": "ligand_mpnn",
            "batch_idx": batch_idx,
            "design_idx": design_idx,
            "designed_sequence": f"A{'G' if design_idx == 0 else 'S'}V",
            "sequence_recovery": 0.5 + 0.1 * design_idx,
            "ligand_interface_sequence_recovery": float("nan") if design_idx == 0 else 0.75,
        }

    def write_structure(self, base_path: Path):
        cif = _make_cif(
            f"{self._stem}_d{self._design_idx}",
            [("A", 1, "ALA"), ("A", 2, "GLY" if self._design_idx == 0 else "SER"), ("B", 10, "VAL")],
            x_offset=float(self._design_idx),
        )
        base_path.with_suffix(".cif").write_text(cif)

    def write_fasta(self, base_path: Path):
        base_path.with_suffix(".fa").write_text(
            f">{self._stem}_b0_d{self._design_idx}\n{self.output_dict['designed_sequence']}\n"
        )


def _install_fake_mpnn_module(monkeypatch):
    init_calls: list[dict] = []
    run_calls: list[dict] = []

    class FakeMPNNInferenceEngine:
        def __init__(self, **kwargs):
            if (kwargs.get("write_fasta") or kwargs.get("write_structures")) and kwargs.get("out_directory") is None:
                raise ValueError("out_directory must be set when writing outputs")
            init_calls.append(dict(kwargs))
            self.kwargs = dict(kwargs)

        def run(self, *, input_dicts, atom_arrays=None):
            assert atom_arrays is None
            assert len(input_dicts) == 1
            opts = copy.deepcopy(input_dicts[0])
            run_calls.append(opts)
            return [
                _FakeMPNNResult(opts, batch_idx=0, design_idx=0),
                _FakeMPNNResult(opts, batch_idx=0, design_idx=1),
            ]

    mpnn_pkg = types.ModuleType("mpnn")
    inf_pkg = types.ModuleType("mpnn.inference_engines")
    mpnn_mod = types.ModuleType("mpnn.inference_engines.mpnn")
    mpnn_mod.MPNNInferenceEngine = FakeMPNNInferenceEngine
    monkeypatch.setitem(sys.modules, "mpnn", mpnn_pkg)
    monkeypatch.setitem(sys.modules, "mpnn.inference_engines", inf_pkg)
    monkeypatch.setitem(sys.modules, "mpnn.inference_engines.mpnn", mpnn_mod)

    orig_version = importlib.metadata.version
    monkeypatch.setattr(
        importlib.metadata,
        "version",
        lambda name: "test-foundry-1.0" if name == "rc-foundry" else orig_version(name),
    )
    return FakeMPNNInferenceEngine, init_calls, run_calls


def test_ligandmpnn_single_load_and_parity_across_four_pdbs(tmp_path, monkeypatch):
    FakeEngine, init_calls, run_calls = _install_fake_mpnn_module(monkeypatch)
    _forbid_subprocess(monkeypatch)

    jit_calls: list[int] = []
    monkeypatch.setattr(lmpnn_mod, "_configure_jit_cache", lambda *a, **kw: jit_calls.append(1))

    pdb_specs = [
        ("design_0", [("A", 1, "", "ALA"), ("A", 2, "", "GLY"), ("A", 3, "", "SER"), ("B", 10, "", "VAL")]),
        ("design_1", [("A", 1, "", "ALA"), ("A", 1, "A", "TRP"), ("A", 2, "", "GLY"), ("B", 20, "", "LEU")]),
        ("design_2", [("A", 5, "", "MET"), ("A", 6, "", "PHE"), ("B", 30, "", "ILE")]),
        ("design_3", [("A", 1, "", "PRO"), ("A", 2, "", "THR"), ("A", 4, "", "ASP"), ("B", 40, "", "GLU")]),
    ]
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir()
    for stem, residues in pdb_specs:
        (inputs_dir / f"{stem}.pdb").write_text(_make_pdb(residues))

    template = build_template("ligandmpnn", mode="ligand_aware", design_chains="A", settings={"design_seed": 7})
    template_path = tmp_path / "template.json"
    template_path.write_text(json.dumps(template))

    batch_cwd = tmp_path / "batch_run"
    batch_cwd.mkdir()
    monkeypatch.chdir(batch_cwd)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_resequence_designer.py",
            "ligandmpnn",
            "--template", str(template_path),
            "--input-dir", str(inputs_dir),
            "--out-dir", "designs",
            "--fixed-positions", "A1",
        ],
    )
    runner.main()

    # C10 / R15: MPNNInferenceEngine instantiated ONCE, JIT configured ONCE, 0 subprocesses.
    assert len(init_calls) == 1, f"Expected 1 engine init, got {len(init_calls)}"
    assert init_calls[0]["model_type"] == "ligand_mpnn"
    assert init_calls[0]["is_legacy_weights"] is True
    assert init_calls[0]["write_fasta"] is False
    assert init_calls[0]["write_structures"] is False
    assert init_calls[0]["out_directory"] is None
    assert len(jit_calls) == 1
    assert len(run_calls) == 4

    # Verify per-PDB fixed_residues isolation (chain B outside design_chains + A1 kept).
    expected_fixed = {
        "design_0": ["A1", "B10"],
        "design_1": ["A1", "B20"],
        "design_2": ["B30"],
        "design_3": ["A1", "B40"],
    }
    for call in run_calls:
        stem = Path(call["structure_path"]).stem
        assert call["fixed_residues"] == expected_fixed[stem]
        assert call["designed_residues"] is None
        assert call["seed"] == 7

    # Compare every artifact against standalone single-PDB execution for exact parity.
    produced_designs = sorted(p.name for p in (batch_cwd / "designs").glob("*.pdb"))
    assert len(produced_designs) == 8

    for idx, (stem, _) in enumerate(pdb_specs):
        pdb_path = inputs_dir / f"{stem}.pdb"
        retained = batch_cwd / "native_results" / stem
        assert (retained / "request.json").is_file()
        assert (retained / "native" / "manifest.json").is_file()
        assert (retained / "loop_conversion.json").is_file()

        # Run single-PDB execute() directly with a fresh engine and assert byte-level parity.
        single_out = tmp_path / f"single_{idx}"
        req = json.loads((retained / "request.json").read_text())
        single_manifest = lmpnn_mod.execute(req, pdb_path, single_out, engine_class=FakeEngine)
        batch_manifest = json.loads((retained / "native" / "manifest.json").read_text())
        assert batch_manifest == single_manifest
        assert (retained / "native" / "manifest.json").read_bytes() == (single_out / "manifest.json").read_bytes()
        for design_idx in (0, 1):
            for ext in (".cif", ".fa"):
                fname = f"design_b0_d{design_idx}{ext}"
                assert (retained / "native" / fname).read_bytes() == (single_out / fname).read_bytes()

        loop_conv = json.loads((retained / "loop_conversion.json").read_text())
        assert loop_conv["source"]["name"] == f"{stem}.pdb"
        assert loop_conv["source"]["sha256"] == hashlib.sha256(pdb_path.read_bytes()).hexdigest()
        assert len(loop_conv["carriers"]) == 2
        for carrier in loop_conv["carriers"]:
            assert (batch_cwd / "designs" / carrier["candidate"]).is_file()
            assert "ATOM" in (batch_cwd / "designs" / carrier["candidate"]).read_text()


def test_ligandmpnn_execute_backward_compat_and_engine_reuse_isolation(tmp_path, monkeypatch):
    FakeEngine, init_calls, _ = _install_fake_mpnn_module(monkeypatch)
    pdb_a = tmp_path / "a.pdb"
    pdb_b = tmp_path / "b.pdb"
    pdb_a.write_text(_make_pdb([("A", 1, "", "ALA"), ("A", 2, "", "GLY")]))
    pdb_b.write_text(_make_pdb([("A", 1, "", "SER"), ("A", 2, "", "VAL")]))

    req = build_template("ligandmpnn", mode="metal_aware", design_chains="A", settings={"design_seed": 3})
    req.pop("loop_design_chains", None)
    req_snapshot = copy.deepcopy(req)

    # Existing signature (engine_class only) still instantiates an engine with out_directory=str(output).
    out_legacy = tmp_path / "legacy"
    manifest_legacy = lmpnn_mod.execute(req, pdb_a, out_legacy, engine_class=FakeEngine)
    assert len(init_calls) == 1
    assert init_calls[0]["out_directory"] == str(out_legacy)
    assert req == req_snapshot
    assert len(manifest_legacy["records"]) == 2

    # Passing both engine and engine_class is rejected.
    shared = lmpnn_mod.build_engine(engine_class=FakeEngine, out_directory=None)
    assert len(init_calls) == 2
    assert init_calls[1]["out_directory"] is None
    with pytest.raises(ValueError, match="either engine or engine_class"):
        lmpnn_mod.execute(req, pdb_a, tmp_path / "bad", engine_class=FakeEngine, engine=shared)

    # Reusing shared engine across two PDBs produces isolated outputs with 0 extra engine inits.
    m_a = lmpnn_mod.execute(req, pdb_a, tmp_path / "reused_a", engine=shared)
    m_b = lmpnn_mod.execute(req, pdb_b, tmp_path / "reused_b", engine=shared)
    assert len(init_calls) == 2
    assert m_a["source_sha256"] == hashlib.sha256(pdb_a.read_bytes()).hexdigest()
    assert m_b["source_sha256"] == hashlib.sha256(pdb_b.read_bytes()).hexdigest()
    assert m_a["source_sha256"] != m_b["source_sha256"]
    assert m_a == manifest_legacy


# ---------------------------------------------------------------------------
# R16: Caliby single-load multi-ensemble batching & partitioning
# ---------------------------------------------------------------------------


def _install_fake_caliby_runtime(monkeypatch):
    load_calls: list[str] = []
    sample_calls: list[dict] = []

    class FakeCalibyModel:
        sampling_cfg = {"inert_caliby_sampling": True}

        def ensemble_sample(self, mapping, *, out_dir, pos_constraint_df=None, use_primary_res_type=True, **kwargs):
            sample_calls.append({
                "mapping": copy.deepcopy(mapping),
                "out_dir": str(out_dir),
                "constraints": pos_constraint_df.to_dict(orient="records") if pos_constraint_df is not None else [],
                "use_primary_res_type": use_primary_res_type,
                "kwargs": copy.deepcopy(kwargs),
            })
            samples_dir = Path(out_dir) / "samples"
            samples_dir.mkdir(parents=True, exist_ok=True)
            results = {"example_id": [], "out_pdb": [], "U": [], "input_seq": [], "seq": []}
            for ens_idx, (ens_id, paths) in enumerate(mapping.items()):
                native_id = Path(paths[0]).stem
                for si in range(2):
                    cif_path = samples_dir / f"{native_id}_sample{si}.cif"
                    res_aa = "GLY" if si == 0 else "SER"
                    cif_path.write_text(
                        _make_cif(
                            f"{native_id}_s{si}",
                            [("A", 1, "ALA"), ("A", 2, res_aa)],
                            x_offset=float(ens_idx * 10 + si),
                        )
                    )
                    results["example_id"].append(native_id)
                    results["out_pdb"].append(str(cif_path))
                    results["U"].append(round(-1.0 - 0.25 * ens_idx - 0.1 * si, 4))
                    results["input_seq"].append("AA")
                    results["seq"].append(f"A{'G' if si == 0 else 'S'}")
            return results

    api_mod = types.ModuleType("caliby.api")
    api_mod._merge_sampling_cfg = lambda cfg, **kw: {**cfg, **kw}
    caliby_pkg = types.ModuleType("caliby")
    caliby_pkg.api = api_mod
    monkeypatch.setitem(sys.modules, "caliby", caliby_pkg)
    monkeypatch.setitem(sys.modules, "caliby.api", api_mod)

    omega_mod = types.ModuleType("omegaconf")
    omega_mod.OmegaConf = SimpleNamespace(to_container=lambda cfg, **kw: cfg)
    monkeypatch.setitem(sys.modules, "omegaconf", omega_mod)

    import run_caliby_experimental as caliby_exp

    monkeypatch.setattr(
        caliby_exp,
        "preflight_caliby_runtime",
        lambda **kw: {"model_name": kw.get("model_name") or "caliby", "task": kw["task"]},
    )

    def _load(model_name):
        load_calls.append(model_name)
        return FakeCalibyModel()

    monkeypatch.setattr(caliby_exp, "load_caliby_model", _load)
    return caliby_exp, load_calls, sample_calls


def test_caliby_single_load_batched_four_pdbs_and_partitioning(tmp_path, monkeypatch):
    _caliby_exp, load_calls, sample_calls = _install_fake_caliby_runtime(monkeypatch)
    _forbid_subprocess(monkeypatch)

    pdb_specs = [
        ("c_00", [("A", 1, "", "ALA"), ("A", 2, "", "GLY"), ("A", 3, "", "SER"), ("B", 10, "", "VAL")]),
        ("c_01", [("A", 1, "", "ALA"), ("A", 1, "A", "TRP"), ("A", 2, "", "GLY"), ("B", 20, "", "LEU")]),
        ("c_02", [("A", 5, "", "MET"), ("A", 6, "", "PHE"), ("B", 30, "", "ILE")]),
        ("c_03", [("A", 1, "", "PRO"), ("A", 2, "", "THR"), ("A", 4, "", "ASP"), ("B", 40, "", "GLU")]),
    ]
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir()
    for stem, residues in pdb_specs:
        (inputs_dir / f"{stem}.pdb").write_text(_make_pdb(residues))

    template = build_template("caliby", mode=None, design_chains="A", settings={"num_seqs_per_pdb": 2})
    template_path = tmp_path / "template.json"
    template_path.write_text(json.dumps(template))

    batch_cwd = tmp_path / "caliby_batch_run"
    batch_cwd.mkdir()
    monkeypatch.chdir(batch_cwd)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_resequence_designer.py",
            "caliby",
            "--template", str(template_path),
            "--input-dir", str(inputs_dir),
            "--out-dir", "designs",
            "--fixed-positions", "A1,A5",
        ],
    )
    runner.main()

    # C10 / R16: Caliby model loaded ONCE, ensemble_sample called ONCE with all 4 ensembles, 0 subprocesses.
    assert len(load_calls) == 1
    assert len(sample_calls) == 1
    call = sample_calls[0]
    assert list(call["mapping"].keys()) == ["c_00", "c_01", "c_02", "c_03"]

    expected_fixed_pos = {
        "state_000000": "A1,B10",
        "state_000001": "A1,B20",
        "state_000002": "A5,B30",
        "state_000003": "A1,B40",
    }
    constraints_by_key = {row["pdb_key"]: row["fixed_pos_seq"] for row in call["constraints"]}
    assert constraints_by_key == expected_fixed_pos

    # Verify per-PDB partitioned native_results, request trees, read_native_results contract, and designs/*.pdb.
    designs_written = sorted((batch_cwd / "designs").glob("*.pdb"))
    assert len(designs_written) == 8

    for idx, (stem, _) in enumerate(pdb_specs):
        pdb_path = inputs_dir / f"{stem}.pdb"
        expected_native_id = f"state_{idx:06d}"
        retained = batch_cwd / "native_results" / stem

        req_doc = json.loads((retained / "request" / "request.json").read_text())
        assert len(req_doc["effective"]["ensembles"]) == 1
        assert req_doc["effective"]["ensembles"][0]["ensemble_id"] == stem
        assert req_doc["effective"]["ensembles"][0]["states"][0]["fixed_pos_seq"] == expected_fixed_pos[expected_native_id]
        assert len(req_doc["sources"]) == 1
        assert req_doc["sources"][0]["native_example_id"] == expected_native_id
        assert req_doc["sources"][0]["sha256"] == hashlib.sha256(pdb_path.read_bytes()).hexdigest()
        assert (retained / "request" / req_doc["sources"][0]["path"]).read_bytes() == pdb_path.read_bytes()

        # Portable native reader contract passes on every per-PDB native directory.
        doc = read_native_results(retained / "native")
        assert doc["schema"] == "bms.caliby-native-results.v1"
        assert doc["request"] == req_doc
        assert len(doc["records"]) == 2
        assert [rec["record_id"] for rec in doc["records"]] == ["0", "1"]
        for si, rec in enumerate(doc["records"]):
            assert rec["native"]["example_id"] == expected_native_id
            assert rec["source"]["ensemble_id"] == stem
            assert rec["native"]["U"] == round(-1.0 - 0.25 * idx - 0.1 * si, 4)
            assert (retained / "native" / rec["structure_path"]).is_file()

        # Verify no sibling PDB's CIF files leaked into this PDB's native tree.
        cifs_in_native = sorted(p.name for p in (retained / "native").rglob("*.cif"))
        assert cifs_in_native == [f"{expected_native_id}_sample0.cif", f"{expected_native_id}_sample1.cif"]

        raw = json.loads((retained / "native" / "native_results.json").read_text())
        assert raw["example_id"] == [expected_native_id, expected_native_id]
        assert len(raw["U"]) == 2

        loop_conv = json.loads((retained / "loop_conversion.json").read_text())
        assert loop_conv["source"]["name"] == f"{stem}.pdb"
        assert len(loop_conv["carriers"]) == 2
        for carrier in loop_conv["carriers"]:
            cand = batch_cwd / "designs" / carrier["candidate"]
            assert cand.is_file()
            assert "ATOM" in cand.read_text()


def test_caliby_batch_handles_duplicate_pdb_stems_and_rejects_unmapped_records(tmp_path, monkeypatch):
    _caliby_exp, load_calls, sample_calls = _install_fake_caliby_runtime(monkeypatch)
    _forbid_subprocess(monkeypatch)

    dir_a = tmp_path / "dir_a"
    dir_b = tmp_path / "dir_b"
    dir_a.mkdir()
    dir_b.mkdir()
    pdb_a = dir_a / "dup.pdb"
    pdb_b = dir_b / "dup.pdb"
    pdb_a.write_text(_make_pdb([("A", 1, "", "ALA"), ("A", 2, "", "GLY"), ("B", 10, "", "VAL")]))
    pdb_b.write_text(_make_pdb([("A", 10, "", "SER"), ("A", 11, "", "THR"), ("B", 20, "", "LEU")]))

    work_a = tmp_path / "work_000"
    work_b = tmp_path / "work_001"
    work_a.mkdir()
    work_b.mkdir()
    template = build_template("caliby", mode=None, design_chains="A", settings={"num_seqs_per_pdb": 2})

    natives = runner.caliby_batch(
        template,
        [(pdb_a, work_a), (pdb_b, work_b)],
        fixed="A1,A10",
        designable="",
        args=SimpleNamespace(design_chains="A"),
        batch_work=tmp_path / "batch_work",
    )
    assert len(load_calls) == 1
    assert len(sample_calls) == 1
    # Collision-free ensemble IDs prevent dict overwrite inside run_caliby_experimental.
    ens_ids = list(sample_calls[0]["mapping"].keys())
    assert len(ens_ids) == 2 and len(set(ens_ids)) == 2
    constraints = {r["pdb_key"]: r["fixed_pos_seq"] for r in sample_calls[0]["constraints"]}
    assert constraints == {"state_000000": "A1,B10", "state_000001": "A10,B20"}

    doc_a = read_native_results(natives[0])
    doc_b = read_native_results(natives[1])
    assert [r["native"]["example_id"] for r in doc_a["records"]] == ["state_000000", "state_000000"]
    assert [r["native"]["example_id"] for r in doc_b["records"]] == ["state_000001", "state_000001"]
    assert doc_a["records"][0]["source"]["ensemble_id"] == "dup"
    assert doc_b["records"][0]["source"]["ensemble_id"] == "dup"
    assert doc_a["request"]["sources"][0]["sha256"] == hashlib.sha256(pdb_a.read_bytes()).hexdigest()
    assert doc_b["request"]["sources"][0]["sha256"] == hashlib.sha256(pdb_b.read_bytes()).hexdigest()

    # Unmapped records must fail loudly instead of silently disappearing.
    bad_batch = tmp_path / "bad_native"
    bad_batch.mkdir()
    (bad_batch / "caliby_results.json").write_text(json.dumps({
        "schema": "bms.caliby-native-results.v1",
        "task": "ensemble_design",
        "records": [{"record_id": "0", "native": {"example_id": "state_999999"}, "source": {"ensemble_id": "ghost"},
                     "structure_path": "native/samples/ghost.cif"}],
    }))
    with pytest.raises(ValueError, match="Unmapped Caliby record"):
        runner._partition_caliby_batch_outputs(
            template,
            [(pdb_a, tmp_path / "w_bad", {"state_id": "input", "path": str(pdb_a)}, "dup__000000",
              {"state_id": "input", "source_path": str(pdb_a), "path": "structures/state_000000.pdb",
               "sha256": "0" * 64, "native_example_id": "state_000000"})],
            tmp_path / "batch_work" / "request",
            bad_batch,
            allow_unstructured_fallback=False,
        )


def test_caliby_batch_via_runner_run_hook_invokes_once(tmp_path, monkeypatch):
    caliby_exp, load_calls, sample_calls = _install_fake_caliby_runtime(monkeypatch)
    commands: list[list[str]] = []

    def _intercept(cmd: list[str]):
        commands.append(list(cmd))
        req_dir = Path(cmd[cmd.index("--request-dir") + 1]).resolve()
        out_dir = Path(cmd[cmd.index("--output-dir") + 1]).resolve()
        caliby_exp.run(req_dir, out_dir)

    monkeypatch.setattr(runner, "run", _intercept)

    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir()
    for i in range(4):
        (inputs_dir / f"p{i}.pdb").write_text(_make_pdb([("A", 1 + i, "", "ALA"), ("A", 2 + i, "", "GLY")]))

    template = build_template("caliby", mode=None, design_chains="A", settings={"num_seqs_per_pdb": 2})
    template_path = tmp_path / "template.json"
    template_path.write_text(json.dumps(template))

    cwd = tmp_path / "run_cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(
        sys,
        "argv",
        ["run_resequence_designer.py", "caliby", "--template", str(template_path),
         "--input-dir", str(inputs_dir), "--out-dir", "designs"],
    )
    runner.main()

    assert len(commands) == 1
    assert len(load_calls) == 1
    assert len(sample_calls) == 1
    assert len(list((cwd / "designs").glob("*.pdb"))) == 8


# ---------------------------------------------------------------------------
# R16 audit: ProtonPottsMPNN single-load in-process execution & parity
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class _FakePHCriteria:
    method: str = "block_descent"
    combined_lambda: float = 0.3
    temperature: float = 0.05
    block_size: int = 3
    extra: dict = dataclasses.field(default_factory=dict)

    def __init__(self, **kwargs):
        self.method = kwargs.get("method", "block_descent")
        self.combined_lambda = kwargs.get("combined_lambda", 0.3)
        self.temperature = kwargs.get("temperature", 0.05)
        self.block_size = kwargs.get("block_size", 3)
        self.extra = {k: v for k, v in kwargs.items() if k not in {"method", "combined_lambda", "temperature", "block_size"}}


@dataclasses.dataclass
class _FakePHDesignOutput:
    criteria_index: int
    canonical_sequence: str
    extended_tokens: list[str]
    selective_energy: float
    _native_id: str

    def design_id(self) -> str:
        return self._native_id


class _FakePHDesignSet(list):
    seed_energies: list = []


class _FakePottsMPNNPHEngine:
    init_calls: list[dict] = []
    redesign_calls: list[dict] = []

    def __init__(
        self,
        *,
        checkpoint_path: str,
        extended_vocab: str = "v6",
        out_directory: str | None = None,
        write_fasta: bool = True,
        write_structures: bool = False,
        device: str | None = None,
        field_source: str = "self_edge",
        etab_source=None,
        etab_hidden=None,
        field_hidden=None,
    ):
        if (write_fasta or write_structures) and out_directory is None:
            raise ValueError("out_directory must be set when writing outputs")
        type(self).init_calls.append({
            "checkpoint_path": checkpoint_path,
            "extended_vocab": extended_vocab,
            "out_directory": out_directory,
            "write_fasta": write_fasta,
            "write_structures": write_structures,
            "device": device,
            "field_source": field_source,
            "etab_source": etab_source,
            "etab_hidden": etab_hidden,
            "field_hidden": field_hidden,
        })
        self.device = device or "cpu"

    def run_ph_redesign(self, *, atom_array, binder_chain, criteria_list, seed=0, initial_sequences=None, n_jobs=1):
        type(self).redesign_calls.append({
            "n_atoms": len(atom_array),
            "binder_chain": binder_chain,
            "n_criteria": len(criteria_list),
            "seed": seed,
            "n_jobs": n_jobs,
        })
        # Count distinct binder residues so designed sequence always matches backbone length.
        mask = atom_array.chain_id == binder_chain
        binder = atom_array[mask]
        n_res = len(set(zip(binder.chain_id, binder.res_id, binder.ins_code)))
        seq_0 = ("H" + "D" * max(0, n_res - 1))[:n_res]
        seq_1 = ("E" + "H" * max(0, n_res - 1))[:n_res]
        tok_0 = (["HIS-P"] + ["ASP-D"] * max(0, n_res - 1))[:n_res]
        tok_1 = (["GLU-P"] + ["HIS-S"] * max(0, n_res - 1))[:n_res]
        out = _FakePHDesignSet([
            _FakePHDesignOutput(0, seq_0, tok_0, -2.5, "his_bd_s0"),
            _FakePHDesignOutput(0, seq_1, tok_1, -1.8, "glu_bd_s1"),
        ])
        out.seed_energies = []
        return out


def _install_fake_protonpotts_runtime(tmp_path, monkeypatch):
    _FakePottsMPNNPHEngine.init_calls = []
    _FakePottsMPNNPHEngine.redesign_calls = []

    mpnn_pkg = types.ModuleType("mpnn")
    inf_pkg = types.ModuleType("mpnn.inference_engines")
    potts_mod = types.ModuleType("mpnn.inference_engines.potts_mpnn_ph")
    potts_mod.PHDesignCriteria = _FakePHCriteria
    potts_mod.PottsMPNNPHEngine = _FakePottsMPNNPHEngine
    monkeypatch.setitem(sys.modules, "mpnn", mpnn_pkg)
    monkeypatch.setitem(sys.modules, "mpnn.inference_engines", inf_pkg)
    monkeypatch.setitem(sys.modules, "mpnn.inference_engines.potts_mpnn_ph", potts_mod)

    torch_mod = types.ModuleType("torch")
    torch_mod.__version__ = "2.5.0+test"
    torch_mod.version = SimpleNamespace(cuda=None)
    monkeypatch.setitem(sys.modules, "torch", torch_mod)

    native_root = tmp_path / "protonpotts_root"
    ckpt = native_root / pp_mod.CHECKPOINT_RELATIVE
    ckpt.parent.mkdir(parents=True, exist_ok=True)
    ckpt.write_bytes(b"inert-protonpotts-checkpoint-bytes")
    (native_root / "bms-runtime-identity.json").write_text(json.dumps({"image_tag": "test-cpu"}))
    monkeypatch.setenv("PROTONPOTTSMPNN_ROOT", str(native_root))
    return native_root


def test_protonpotts_single_load_and_parity_across_four_pdbs(tmp_path, monkeypatch):
    native_root = _install_fake_protonpotts_runtime(tmp_path, monkeypatch)
    _forbid_subprocess(monkeypatch)

    pdb_specs = [
        ("pp_0", [("A", 1, "", "ALA"), ("A", 2, "", "GLY"), ("A", 3, "", "SER"), ("B", 10, "", "VAL")]),
        ("pp_1", [("A", 1, "", "ALA"), ("A", 2, "", "TRP"), ("B", 20, "", "LEU")]),
        ("pp_2", [("A", 5, "", "MET"), ("A", 6, "", "PHE"), ("A", 7, "", "TYR"), ("A", 8, "", "LYS"), ("B", 30, "", "ILE")]),
        ("pp_3", [("A", 1, "", "PRO"), ("A", 2, "", "THR"), ("A", 3, "", "ASP"), ("B", 40, "", "GLU")]),
    ]
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir()
    for stem, residues in pdb_specs:
        (inputs_dir / f"{stem}.pdb").write_text(_make_pdb(residues))

    template = build_template("protonpottsmpnn", mode=None, design_chains="A", settings={"seed": 11, "write_fasta": True})
    template_path = tmp_path / "template.json"
    template_path.write_text(json.dumps(template))

    batch_cwd = tmp_path / "pp_batch_run"
    batch_cwd.mkdir()
    monkeypatch.chdir(batch_cwd)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_resequence_designer.py",
            "protonpottsmpnn",
            "--template", str(template_path),
            "--input-dir", str(inputs_dir),
            "--out-dir", "designs",
            "--n-jobs", "2",
            "--device", "cpu",
        ],
    )
    runner.main()

    # Single PottsMPNNPHEngine instantiation across all 4 PDBs, 0 subprocesses.
    assert len(_FakePottsMPNNPHEngine.init_calls) == 1
    assert len(_FakePottsMPNNPHEngine.redesign_calls) == 4
    assert all(c["n_jobs"] == 2 and c["seed"] == 11 for c in _FakePottsMPNNPHEngine.redesign_calls)
    assert len(list((batch_cwd / "designs").glob("*.pdb"))) == 8

    # Verify exact parity against single-PDB run_protonpottsmpnn_design.run().
    for idx, (stem, _) in enumerate(pdb_specs):
        pdb_path = inputs_dir / f"{stem}.pdb"
        retained = batch_cwd / "native_results" / stem
        req = json.loads((retained / "request.json").read_text())

        single_out = tmp_path / f"pp_single_{idx}"
        single_manifest = pp_mod.run(req, pdb_path, single_out, native_root, n_jobs=2, device="cpu")
        batch_manifest = json.loads((retained / "native" / "manifest.json").read_text())
        assert batch_manifest == single_manifest
        assert (retained / "native" / "designs.fasta").read_bytes() == (
            single_out / "protonpottsmpnn_design" / "designs.fasta"
        ).read_bytes()
        assert (retained / "native" / "designs_states.fasta").read_bytes() == (
            single_out / "protonpottsmpnn_design" / "designs_states.fasta"
        ).read_bytes()

        loop_conv = json.loads((retained / "loop_conversion.json").read_text())
        assert loop_conv["source"]["name"] == f"{stem}.pdb"
        assert len(loop_conv["carriers"]) == 2
        for carrier in loop_conv["carriers"]:
            cand_text = (batch_cwd / "designs" / carrier["candidate"]).read_text()
            assert "HIS" in cand_text or "GLU" in cand_text


def test_ligandmpnn_batch_rejects_conflicting_positions_before_engine_load(tmp_path, monkeypatch):
    _FakeEngine, init_calls, _run_calls = _install_fake_mpnn_module(monkeypatch)
    _forbid_subprocess(monkeypatch)
    pdb = tmp_path / "a.pdb"
    pdb.write_text(_make_pdb([("A", 1, "", "ALA"), ("A", 2, "", "GLY")]))
    work = tmp_path / "work_000"
    work.mkdir()
    template = build_template("ligandmpnn", mode="ligand_aware", design_chains="A", settings={})
    with pytest.raises(ValueError, match="not both"):
        runner.ligandmpnn_batch(template, [(pdb, work)], "A1", "A2", SimpleNamespace(design_chains="A"))
    assert init_calls == []


def test_protonpotts_run_rejects_both_engine_and_engine_class(tmp_path, monkeypatch):
    native_root = _install_fake_protonpotts_runtime(tmp_path, monkeypatch)
    pdb = tmp_path / "a.pdb"
    pdb.write_text(_make_pdb([("A", 1, "", "ALA"), ("A", 2, "", "GLY")]))
    req = build_template("protonpottsmpnn", mode=None, design_chains="A", settings={"seed": 3})
    req["source"] = {"requested_path": "a.pdb", "sha256": hashlib.sha256(pdb.read_bytes()).hexdigest()}
    with pytest.raises(ValueError, match="either engine or engine_class"):
        pp_mod.run(
            req, pdb, tmp_path / "out", native_root,
            engine=object(), engine_class=_FakePottsMPNNPHEngine,
        )
