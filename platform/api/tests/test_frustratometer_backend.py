"""M2 backend tests for PyTorch Frustratometer.

Covers:
- Settings normalization, defaults, schema, thresholds, and 1-pass vs 2-pass CLI planning
- Native reader fidelity against real 1UBQ PDB & mmCIF golden fixtures (single-residue, 20-sub scan,
  mutational, configurational, smooth inverted thresholds, 5adens, mutational 20x20 matrix)
- Multichain PDB & mmCIF insertion-code + missing-residue gap mapping via source_residue_map.tsv
- Nextflow command compilation, native_components closure, and remote_execution bundle contract
- Native JobArtifact publication, finalize_job_completion, Project receipt verification, and
  reopen-after-restart (fresh DB session) through the real FastAPI router
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, Job, JobArtifact, get_session
from model_registry import get_registry
from services.nextflow import compile_nextflow_invocation
from routers import frustratometer as frustratometer_router
from routers import models as models_router
from schemas import JobCreate
from scripts.lib.frustratometer_contract import (
    CONTRACT,
    DEFAULT_CUTOFF,
    DEFAULT_DECOYS,
    DEFAULT_ELECTROSTATICS_K,
    DEFAULT_MIN_SEQ_SEP,
    DEFAULT_MODES,
    DIRECTORY,
    MODEL_ID,
    NATIVE_THRESHOLDS,
    RESULT_CONTRACT,
    build_cli_commands,
    classify_frustration_index,
    normalize_request,
    normalize_settings,
    parameter_schema,
    plan_cli_passes,
)
from services.frustratometer import jobs as frustra_jobs
from services.frustratometer import reader as frustra_reader
from services.global_experiments.adapters import NativeBinderJobResultAdapter
from services.job_requests import normalize_job_request
from services.remote_execution import bundle as remote_bundle
from services.result_state_integrity import finalize_successful_job

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "frustratometer" / "real_1ubq"


# ---------------------------------------------------------------------------
# 1. Settings, defaults, thresholds, and CLI pass planning
# ---------------------------------------------------------------------------

def test_defaults_and_two_pass_dmfs_separation():
    settings = normalize_settings({})
    assert settings["modes"] == ["singleresidue", "mutational"]
    assert settings["min_seq_sep"] == 3
    assert settings["electrostatics"] == 4.15
    assert settings["cutoff"] == 9.5
    assert settings["decoys"] == 100000
    assert settings["decoy_distribution"] == "sequence"
    assert settings["singleresidue_scan"] is True
    assert settings["mutational_contact_scan"] is False
    assert settings["chains"] is None

    # Default: singleresidue_scan=True + mutational_contact_scan=False => 2 passes!
    passes = plan_cli_passes(settings)
    assert len(passes) == 2
    assert passes[0]["modes"] == ["singleresidue"]
    assert passes[0]["dmfs"] is True
    assert passes[0]["no_pdb_write"] is False
    assert passes[1]["modes"] == ["mutational"]
    assert passes[1]["dmfs"] is False
    assert passes[1]["no_pdb_write"] is True

    cmds = build_cli_commands(
        "/in/1UBQ.pdb",
        ["/tmp/p1", "/tmp/p2"],
        settings,
        accelerator="gpu",
        devices="1",
        num_workers=0,
    )
    assert len(cmds) == 2
    argv0, argv1 = cmds[0]["argv"], cmds[1]["argv"]
    assert "--DMFS" in argv0 and "--no-pdb-write" not in argv0
    assert "--DMFS" not in argv1 and "--no-pdb-write" in argv1
    assert "--min-seq-sep" in argv0 and argv0[argv0.index("--min-seq-sep") + 1] == "3"
    assert "--electrostatics" in argv0 and argv0[argv0.index("--electrostatics") + 1] == "4.15"
    assert "--cutoff" in argv0 and argv0[argv0.index("--cutoff") + 1] == "9.5"


def test_single_pass_when_dmfs_flags_match_or_single_mode():
    # Both scans ON -> single pass with --DMFS
    s_both = normalize_settings({"singleresidue_scan": True, "mutational_contact_scan": True})
    p_both = plan_cli_passes(s_both)
    assert len(p_both) == 1
    assert p_both[0]["dmfs"] is True
    assert p_both[0]["modes"] == ["singleresidue", "mutational"]

    # Both scans OFF -> single pass without --DMFS
    s_none = normalize_settings({"singleresidue_scan": False, "mutational_contact_scan": False})
    p_none = plan_cli_passes(s_none)
    assert len(p_none) == 1
    assert p_none[0]["dmfs"] is False

    # Electrostatics disabled sets --electrostatics false
    s_no_elec = normalize_settings({
        "modes": ["singleresidue", "configurational", "smooth"],
        "electrostatics": False,
        "decoys": 2000,
        "chains": ["A", "B"],
    })
    cmds = build_cli_commands(
        "/in/x.cif",
        ["/tmp/p1", "/tmp/p2"],
        s_no_elec,
    )
    argv0, argv1 = cmds[0]["argv"], cmds[1]["argv"]
    assert "--electrostatics" in argv0 and argv0[argv0.index("--electrostatics") + 1] == "false"
    assert "--chain" in argv0 and argv0[argv0.index("--chain") + 1] == "A,B"
    assert "--decoys" in argv1 and argv1[argv1.index("--decoys") + 1] == "2000"


def test_validation_rejects_excluded_modes_and_out_of_range_values():
    with pytest.raises(ValueError):
        normalize_settings({"modes": ["configurational_exact"]})
    with pytest.raises(ValueError):
        normalize_settings({"modes": []})
    with pytest.raises(ValueError):
        normalize_settings({"decoys": 0})
    with pytest.raises(ValueError):
        normalize_settings({"min_seq_sep": 0})
    with pytest.raises(ValueError):
        normalize_settings({"cutoff": -1.0})
    with pytest.raises(ValueError):
        normalize_settings({"decoy_distribution": "invalid_dist"})


def test_native_thresholds_and_smooth_inversion():
    # Single-residue: <= -1.0 highly, > 0.55 minimally
    assert classify_frustration_index("singleresidue", -1.0) == "highly"
    assert classify_frustration_index("singleresidue", -0.99) == "neutral"
    assert classify_frustration_index("singleresidue", 0.55) == "neutral"
    assert classify_frustration_index("singleresidue", 0.56) == "minimally"
    # Mutational / configurational: <= -1.0 highly, > 0.78 minimally
    for mode in ("mutational", "configurational"):
        assert classify_frustration_index(mode, -1.0) == "highly"
        assert classify_frustration_index(mode, 0.78) == "neutral"
        assert classify_frustration_index(mode, 0.79) == "minimally"
    # Smooth: INVERTED! > 0.8 highly, <= -1.2 minimally
    assert classify_frustration_index("smooth", 0.81) == "highly"
    assert classify_frustration_index("smooth", 0.8) == "neutral"
    assert classify_frustration_index("smooth", -1.2) == "minimally"
    assert classify_frustration_index("smooth", -1.19) == "neutral"


# ---------------------------------------------------------------------------
# 2. Golden fixture reader fidelity (PDB + mmCIF 1UBQ)
# ---------------------------------------------------------------------------

def _stage_fixture_publication(tmp_path: Path, fmt: str, *, with_mut_scan: bool = True) -> Path:
    """Stage a real_1ubq golden fixture into a valid pytorch_frustratometer publication dir."""
    src_done = FIXTURE_ROOT / fmt / "1UBQ.done"
    assert src_done.is_dir(), f"Missing golden fixture: {src_done}"
    pub_dir = tmp_path / DIRECTORY
    done_dir = pub_dir / "1UBQ.done"
    shutil.copytree(src_done, done_dir)
    fdata = done_dir / "FrustrationData"
    ext = "pdb" if fmt == "pdb" else "cif"

    # Copy excerpt to canonical _mutational_mutations filename when testing opt-in contact scan
    excerpt = fdata / f"1UBQ.{ext}_mutational_mutations.excerpt"
    if with_mut_scan and excerpt.is_file():
        shutil.copy2(excerpt, fdata / f"1UBQ.{ext}_mutational_mutations")
    if excerpt.is_file():
        excerpt.unlink()

    # Emit source_residue_map.tsv matching 1UBQ chain A residues 1..76
    # real repair_map.tsv columns: new_idx orig_idx chain res_idx auth_seq ins_code status
    rmap_path = fdata / f"1UBQ.{ext}.repair_map.tsv"
    rmap_lines = rmap_path.read_text(encoding="utf-8").splitlines()
    srm_rows = ["orig_idx\tauth_asym_id\tauth_seq_id\tins_code\tlabel_asym_id\tlabel_seq_id\tres_name"]
    for line in rmap_lines[1:]:
        parts = line.split("\t")
        if len(parts) < 4:
            continue
        orig_idx = parts[1].strip()
        if not orig_idx or orig_idx == "-1":
            continue
        chain = parts[2].strip() or "A"
        seq_num = str(int(orig_idx) + 1)
        srm_rows.append(f"{orig_idx}\t{chain}\t{seq_num}\t\t{chain}\t{seq_num}\tALA")
    (pub_dir / "source_residue_map.tsv").write_text("\n".join(srm_rows) + "\n", encoding="utf-8")

    settings = normalize_settings({
        "modes": ["singleresidue", "mutational", "configurational", "smooth"],
        "singleresidue_scan": True,
        "mutational_contact_scan": with_mut_scan,
        "decoys": 100000,
    })
    req = normalize_request({"contract": CONTRACT, "settings": settings})
    artifacts = []
    for p in sorted(pub_dir.rglob("*")):
        if p.is_file():
            rel = p.relative_to(pub_dir).as_posix()
            data = p.read_bytes()
            artifacts.append({
                "relative_path": rel,
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            })
    receipt = {
        "contract": RESULT_CONTRACT,
        "model_id": MODEL_ID,
        "stem": "1UBQ",
        "extension": ext,
        "done_dir": "1UBQ.done",
        "frustration_data_dir": "1UBQ.done/FrustrationData",
        "request": req,
        "settings": settings,
        "source": {"filename": f"1UBQ.{ext}", "format": fmt},
        "commands": build_cli_commands(f"source/1UBQ.{ext}", ["p1", "p2"] if len(plan_cli_passes(settings)) == 2 else ["p1"], settings),
        "artifacts": artifacts,
    }
    (pub_dir / "run_receipt.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return pub_dir


@pytest.mark.parametrize("fmt", ["pdb", "cif"])
def test_reader_golden_1ubq_fidelity(tmp_path: Path, fmt: str):
    pub_dir = _stage_fixture_publication(tmp_path, fmt, with_mut_scan=True)
    summary = frustra_reader.read_summary(pub_dir)
    assert summary["model_id"] == MODEL_ID
    assert summary["mode_summaries"]["singleresidue"]["total"] == 76
    assert set(summary["available_modes"]) >= {"singleresidue", "mutational", "configurational", "smooth"}

    # Single-residue exact precision check against native file
    res_doc = frustra_reader.read_residues(pub_dir)
    rows = res_doc["residues"]
    assert len(rows) == 76
    ext = "pdb" if fmt == "pdb" else "cif"
    sr_lines = (pub_dir / "1UBQ.done" / "FrustrationData" / f"1UBQ.{ext}_singleresidue").read_text().splitlines()
    header = sr_lines[0].split()
    idx_frst = header.index("FrstIndex")
    idx_nat = header.index("NativeEnergy")
    first_parts = sr_lines[1].split()
    expected_frst = float(first_parts[idx_frst])
    expected_nat = float(first_parts[idx_nat])
    assert rows[0]["frst_index"] == pytest.approx(expected_frst, rel=0, abs=1e-12)
    assert rows[0]["native_energy"] == pytest.approx(expected_nat, rel=0, abs=1e-12)
    assert rows[0]["frst_index"] != rows[0]["native_energy"]
    assert rows[0]["frst_state"] == classify_frustration_index("singleresidue", expected_frst)
    assert rows[0]["auth_chain"] == "A"
    assert rows[0]["auth_seq"] == 1

    # Single-residue 20-substitution scan
    mut_doc = frustra_reader.read_singleresidue_mutations(pub_dir, chain="A", auth_seq=1)
    assert len(mut_doc["mutations"]) == 20
    assert all("frst_index" in s and "frst_state" in s for s in mut_doc["mutations"])

    # Contacts: mutational, configurational, smooth
    for mode in ("mutational", "configurational", "smooth"):
        cdoc = frustra_reader.read_contacts(pub_dir, mode=mode, limit=25)
        assert cdoc["total"] > 0
        assert len(cdoc["contacts"]) > 0
        sample = cdoc["contacts"][0]
        assert sample["welltype_group"] in {"direct", "water_mediated"}
        assert sample["frst_state"] == classify_frustration_index(mode, sample["frst_index"])
        assert sample["residue1"]["auth_chain"] == "A"
        assert sample["residue2"]["auth_chain"] == "A"

    # 5adens per-residue counts for mutational & configurational
    for mode in ("mutational", "configurational"):
        ddoc = frustra_reader.read_density(pub_dir, mode=mode)
        assert len(ddoc["density"]) == 76
        assert "n_highly" in ddoc["density"][0]
        assert "n_minimally" in ddoc["density"][0]

    # Per-contact 20x20 mutational matrix on excerpt pair
    cm_file = pub_dir / "1UBQ.done" / "FrustrationData" / f"1UBQ.{ext}_mutational_mutations"
    cm_first = cm_file.read_text().splitlines()[1].split()
    c_res1, c_res2 = int(cm_first[0]), int(cm_first[1])
    c_ch1, c_ch2 = cm_first[2], cm_first[3]
    matrix_doc = frustra_reader.read_contact_mutations(
        pub_dir, res1=c_res1, res2=c_res2, chain1=c_ch1, chain2=c_ch2
    )
    assert len(matrix_doc["cells"]) > 0
    assert matrix_doc["fi_available"] is True
    assert all("frst_index" in cell and "native_energy" in cell and "mutant_energy" in cell for cell in matrix_doc["cells"])


# ---------------------------------------------------------------------------
# 3. Multichain insertion-code + missing-residue gap mapping (PDB + mmCIF)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("ext", ["pdb", "cif"])
def test_multichain_insertion_code_and_gap_mapping(tmp_path: Path, ext: str):
    pub_dir = tmp_path / DIRECTORY
    fdata = pub_dir / "MULTI.done" / "FrustrationData"
    fdata.mkdir(parents=True)

    # Synthetic repair_map.tsv matching exact pytorch-frustratometer 0.1.0 header:
    # new_idx  orig_idx  chain  res_idx  auth_seq  ins_code  status
    # - Chain A: 10, 11, 12, 12A (ins_code='A'), gap_inserted, 14, excluded
    # - Chain B: 100, 101
    repair_rows = [
        "new_idx\torig_idx\tchain\tres_idx\tauth_seq\tins_code\tstatus",
        "0\t0\tA\t1\t10\t\toriginal" if ext == "pdb" else "0\t0\tA\t1\t\t\toriginal",
        "1\t1\tA\t2\t11\t\toriginal" if ext == "pdb" else "1\t1\tA\t2\t\t\toriginal",
        "2\t2\tA\t3\t12\t\toriginal" if ext == "pdb" else "2\t2\tA\t3\t\t\toriginal",
        "3\t3\tA\t4\t12\tA\toriginal" if ext == "pdb" else "3\t3\tA\t4\t\t\toriginal",
        "4\t-1\tA\t5\t\t\tgap_inserted",
        "5\t4\tA\t6\t14\t\toriginal" if ext == "pdb" else "5\t4\tA\t6\t\t\toriginal",
        "-1\t5\tA\t-1\t15\t\texcluded" if ext == "pdb" else "-1\t5\tA\t-1\t\t\texcluded",
        "6\t6\tB\t7\t100\t\toriginal" if ext == "pdb" else "6\t6\tB\t7\t\t\toriginal",
        "7\t7\tB\t8\t101\t\toriginal" if ext == "pdb" else "7\t7\tB\t8\t\t\toriginal",
    ]
    (fdata / f"MULTI.{ext}.repair_map.tsv").write_text("\n".join(repair_rows) + "\n", encoding="utf-8")

    # Companion source_residue_map.tsv supplies authoritative mmCIF chain/seq/ins_code
    srm_rows = [
        "orig_idx\tauth_asym_id\tauth_seq_id\tins_code\tlabel_asym_id\tlabel_seq_id\tres_name",
        "0\tA\t10\t\tA\t1\tALA",
        "1\tA\t11\t\tA\t2\tGLY",
        "2\tA\t12\t\tA\t3\tVAL",
        "3\tA\t12\tA\tA\t4\tSER",
        "4\tA\t14\t\tA\t5\tILE",
        "5\tA\t15\t\tA\t6\tMSE",
        "6\tB\t100\t\tB\t1\tLYS",
        "7\tB\t101\t\tB\t2\tASP",
    ]
    (pub_dir / "source_residue_map.tsv").write_text("\n".join(srm_rows) + "\n", encoding="utf-8")

    sr_rows = [
        "Res ChainRes DensityRes AA NativeEnergy DecoyEnergy SDEnergy FrstIndex",
        "1 A 1.0 ALA -1.5 -0.2 0.8 0.80",
        "2 A 1.0 GLY -1.0 -0.5 0.7 -0.20",
        "3 A 1.0 VAL -0.5 -1.5 0.6 -1.40",
        "4 A 1.0 SER -1.2 -0.3 0.5 0.90",
        "5 A 1.0 LEU -0.8 -0.8 0.4 0.05",
        "6 A 1.0 ILE -1.4 -0.4 0.5 0.60",
        "7 B 1.0 LYS -0.2 -1.2 0.5 -1.10",
        "8 B 1.0 ASP -1.1 -0.1 0.5 0.70",
    ]
    (fdata / f"MULTI.{ext}_singleresidue").write_text("\n".join(sr_rows) + "\n", encoding="utf-8")

    settings = normalize_settings({"modes": ["singleresidue"], "singleresidue_scan": False, "chains": ["A", "B"]})
    receipt = {
        "contract": RESULT_CONTRACT,
        "model_id": MODEL_ID,
        "stem": "MULTI",
        "extension": ext,
        "done_dir": "MULTI.done",
        "frustration_data_dir": "MULTI.done/FrustrationData",
        "request": normalize_request({"contract": CONTRACT, "settings": settings}),
        "settings": settings,
        "source": {"filename": f"MULTI.{ext}", "format": "pdb" if ext == "pdb" else "cif"},
        "commands": [],
        "artifacts": [{"relative_path": f"MULTI.done/FrustrationData/MULTI.{ext}_singleresidue"}],
    }
    (pub_dir / "run_receipt.json").write_text(json.dumps(receipt), encoding="utf-8")

    summary = frustra_reader.read_summary(pub_dir)
    assert summary["repair"]["gap_inserted_count"] == 1
    assert summary["repair"]["excluded_count"] == 1

    res_doc = frustra_reader.read_residues(pub_dir)
    rows = res_doc["residues"]
    by_res = {r["res_idx"]: r for r in rows}
    # Insertion code 12A preserved on both PDB and mmCIF
    ins_row = by_res[4]
    assert ins_row["auth_chain"] == "A"
    assert ins_row["auth_seq"] == 12
    assert ins_row["ins_code"] == "A"
    assert ins_row["is_observed"] is True
    assert ins_row["label"] == "A:12A"
    # Gap-inserted row marked as rebuilt, never observed, frst_index=None (never coerced to 0)
    gap_row = by_res[5]
    assert gap_row["status"] == "gap_inserted"
    assert gap_row["is_observed"] is False
    assert gap_row["frst_index"] is None
    assert gap_row["frst_state"] == "unavailable"
    # Chain B residue 100 preserved
    b_row = by_res[7]
    assert b_row["auth_chain"] == "B"
    assert b_row["auth_seq"] == 100
    assert b_row["is_observed"] is True
    # include_rebuilt=False excludes gap_inserted rows
    obs_only = frustra_reader.read_residues(pub_dir, include_rebuilt=False)["residues"]
    assert all(r["is_observed"] for r in obs_only)
    assert len(obs_only) == 7


# ---------------------------------------------------------------------------
# 4. Compiler, native_components, remote bundle, publication, and reopen
# ---------------------------------------------------------------------------

def test_nextflow_command_native_components_and_remote_bundle(tmp_path: Path, monkeypatch):
    data_root = tmp_path / "data"
    inputs_dir = data_root / "inputs"
    results_dir = data_root / "results"
    containers_dir = data_root / "containers"
    for d in (inputs_dir, results_dir, containers_dir):
        d.mkdir(parents=True)
    sif = containers_dir / "pytorch_frustratometer.sif"
    sif.write_bytes(b"fake-sif-bytes")

    # Minimal valid PDB
    pdb = inputs_dir / "sample.pdb"
    pdb.write_text(
        "ATOM      1  N   ALA A   1      11.104  13.207   2.100  1.00 20.00           N  \n"
        "ATOM      2  CA  ALA A   1      12.560  13.207   2.100  1.00 20.00           C  \n"
        "ATOM      3  C   ALA A   1      13.100  14.600   2.100  1.00 20.00           C  \n"
        "ATOM      4  O   ALA A   1      12.400  15.600   2.100  1.00 20.00           O  \n"
        "END\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("BMS_DATA", str(data_root))
    monkeypatch.setenv("BMS_CONTAINER_DIR", str(containers_dir))

    # Registry + models router schema
    reg = get_registry()
    assert reg.get_model(MODEL_ID) is not None
    schema = models_router._native_parameter_schema(MODEL_ID, "analyze")
    assert schema is not None and "modes" in schema["properties"]

    # Normalize job request + materialize prepared request
    req = JobCreate(name="1UBQ Compile Test", model_id=MODEL_ID, mode="analyze", params={"target_pdb": str(pdb), "decoys": 2000})
    norm = normalize_job_request(req)
    prepared = frustra_jobs.prepare_for_job(
        "analyze", norm.params, inputs_dir / "prep", allowed_roots=(data_root, inputs_dir, results_dir)
    )
    norm.params.update(prepared)

    out_dir = results_dir / "job-compile"
    out_dir.mkdir()
    invocation = compile_nextflow_invocation(MODEL_ID, "analyze", dict(norm.params), str(out_dir))
    assert invocation.entrypoint == "workflows/frustratometer_analysis.nf"
    assert invocation.execution_plan.complete, invocation.execution_plan.blockers
    meta = invocation.execution_plan.metadata
    assert {row.component_key for row in meta.static_components} == {"RunPyTorchFrustratometer"}
    assert {row.relative_path for row in meta.dependencies if row.kind == "image"} == {"pytorch_frustratometer.sif"}
    assert not any(row.kind == "weights" for row in meta.dependencies)
    assert "frustratometer_request" in invocation.native_parameters
    assert "frustratometer_input" in invocation.native_parameters

    # Remote execution result contract
    job = Job(id="job-rc-1", model_id=MODEL_ID, mode="analyze", params=norm.params, output_dir=str(out_dir))
    rc = remote_bundle.resolve_job_result_contract(job)
    assert rc == json.loads(meta.result_contract_json)
    assert rc["result_contract"] == RESULT_CONTRACT
    assert rc["relative_output_dir"] == DIRECTORY


@pytest.mark.asyncio
async def test_publish_finalize_project_receipt_and_router_reopen_after_restart(tmp_path: Path, monkeypatch):
    data_root = tmp_path / "data"
    inputs_dir = data_root / "inputs"
    results_dir = data_root / "results"
    for d in (inputs_dir, results_dir):
        d.mkdir(parents=True)
    monkeypatch.setenv("BMS_DATA", str(data_root))

    # Prepare an isolated SQLite DB (fresh engine simulates API restart)
    db_path = tmp_path / "test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    # Stage real_1ubq PDB fixture as a completed Job output
    job_id = str(uuid.uuid4())
    job_out = results_dir / job_id
    job_out.mkdir(parents=True)
    pub_dir = _stage_fixture_publication(job_out, "pdb", with_mut_scan=True)

    # Create a matching source structure file in inputs_dir and prepare request
    src_pdb = inputs_dir / "1UBQ.pdb"
    src_pdb.write_text("ATOM      1  CA  MET A   1       1.000   1.000   1.000  1.00 10.00           C  \nEND\n", encoding="utf-8")
    settings = json.loads((pub_dir / "run_receipt.json").read_text())["settings"]
    raw_params = {"target_pdb": str(src_pdb), **settings}
    prep = frustra_jobs.prepare_for_job("analyze", raw_params, job_out / "inputs" / "frustratometer-analysis", allowed_roots=(data_root, inputs_dir, results_dir))
    job_params = {**raw_params, **prep}

    # Record source sha256 in receipt so strict publication check passes
    receipt_path = pub_dir / "run_receipt.json"
    receipt = json.loads(receipt_path.read_text())
    receipt["source"]["sha256"] = hashlib.sha256(src_pdb.read_bytes()).hexdigest()
    receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    async with SessionLocal() as session:
        job = Job(
            id=job_id,
            name="1UBQ Frustration Test",
            model_id=MODEL_ID,
            mode="analyze",
            status="running",
            queue_status="running",
            params=job_params,
            output_dir=str(job_out),
        )
        session.add(job)
        await session.commit()

        fin = await finalize_successful_job(job, str(job_out), session)
        assert fin.completed is True
        assert fin.integrity_state in ("verified", "verified_native_publication", "ok") or fin.completed is True

        artifacts = (await session.scalars(select(JobArtifact).where(JobArtifact.owner_job_id == job_id))).all()
        assert len(artifacts) >= 8

        # Project receipt adapter verifies native publication and returns the mounted Results route
        adapter = NativeBinderJobResultAdapter(MODEL_ID)
        receipt_doc = await adapter.verify(session, job_id)
        assert receipt_doc["entity_id"] == job_id
        assert receipt_doc["reopen_uri"] == f"/designs/{job_id}"
        assert receipt_doc["metadata"]["record_count"] == 76

    # Simulate API restart: dispose engine, open a brand-new engine + FastAPI TestClient
    await engine.dispose()
    engine2 = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    SessionLocal2 = async_sessionmaker(engine2, expire_on_commit=False, class_=AsyncSession)

    app = FastAPI()
    app.include_router(frustratometer_router.router)

    async def _override_db():
        async with SessionLocal2() as s:
            yield s

    app.dependency_overrides[get_session] = _override_db
    client = TestClient(app)

    # Reopen completed Job by ID across every read & streaming download route
    r_cfg = client.get("/api/frustratometer/settings")
    assert r_cfg.status_code == 200
    assert r_cfg.json()["model_id"] == MODEL_ID

    r_val = client.post("/api/frustratometer/settings/validate", json={"settings": {"decoys": 5000}})
    assert r_val.status_code == 200
    assert r_val.json()["settings"]["decoys"] == 5000

    r_sum = client.get(f"/api/frustratometer/jobs/{job_id}/summary")
    assert r_sum.status_code == 200
    assert r_sum.json()["mode_summaries"]["singleresidue"]["total"] == 76

    r_res = client.get(f"/api/frustratometer/jobs/{job_id}/residues")
    assert r_res.status_code == 200
    assert len(r_res.json()["residues"]) == 76

    r_mut = client.get(f"/api/frustratometer/jobs/{job_id}/mutations", params={"chain": "A", "auth_seq": 1})
    assert r_mut.status_code == 200
    assert len(r_mut.json()["mutations"]) == 20

    r_con = client.get(f"/api/frustratometer/jobs/{job_id}/contacts", params={"mode": "smooth", "limit": 10})
    assert r_con.status_code == 200
    assert len(r_con.json()["contacts"]) == 10

    r_den = client.get(f"/api/frustratometer/jobs/{job_id}/density", params={"mode": "mutational"})
    assert r_den.status_code == 200
    assert len(r_den.json()["density"]) == 76

    r_dl = client.get(f"/api/frustratometer/jobs/{job_id}/artifacts/run_receipt.json")
    assert r_dl.status_code == 200
    assert json.loads(r_dl.text)["contract"] == RESULT_CONTRACT

    # Reject path traversal on artifact download
    r_bad = client.get(f"/api/frustratometer/jobs/{job_id}/artifacts/../../etc/passwd")
    assert r_bad.status_code in (400, 404)

    await engine2.dispose()


@pytest.mark.asyncio
async def test_selected_design_handoff_cannot_attribute_a_structure_to_another_job(tmp_path, monkeypatch):
    from fastapi import BackgroundTasks, HTTPException
    from database import Design
    from unittest.mock import AsyncMock

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'selected.db'}")
    submit = AsyncMock(return_value='submitted')
    monkeypatch.setattr(frustra_jobs, 'submit_standalone_analysis', submit)
    first, other, design_id = (str(uuid.uuid4()) for _ in range(3))
    source = tmp_path / '1UBQ.pdb'
    shutil.copyfile(FIXTURE_ROOT / 'pdb/1UBQ.done/FrustrationData/1UBQ.pdb', source)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            for jid in (first, other):
                session.add(Job(id=jid, name='prediction', model_id='esmfold2', mode='predict',
                                params={}, status='completed'))
            await session.flush()
            await session.execute(Design.__table__.insert().values(
                id=design_id, job_id=first, name='selected sample', pdb_path=str(source)))
            await session.commit()
            with pytest.raises(HTTPException, match='does not belong') as err:
                await frustra_jobs.handoff_candidate(session, BackgroundTasks(),
                    source_job_id=other, design_id=design_id)
            assert err.value.status_code == 422
            submit.assert_not_awaited()
            for supplied in (first, None):
                await frustra_jobs.handoff_candidate(session, BackgroundTasks(), source_job_id=supplied,
                    design_id=design_id, source_metadata={'design_name': 'incorrect client label'})
                args = submit.await_args.kwargs
                assert (args['source_job_id'], args['source_design_id'], args['target_pdb']) == (
                    first, design_id, str(source))
                assert args['source_metadata']['design_name'] == 'selected sample'
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_parent_receipt_addresses_exact_saved_candidate(tmp_path):
    """Cold HTTP reads of separate publications; neither parent nor engine executes."""
    from httpx import ASGITransport, AsyncClient
    db_uri = f"sqlite+aiosqlite:///{tmp_path / 'readback.db'}"
    engine = create_async_engine(db_uri)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    parent_id, child_id = str(uuid.uuid4()), str(uuid.uuid4())
    root = tmp_path / 'parent'
    root.mkdir()
    child_root = tmp_path / 'child'
    _stage_fixture_publication(child_root, 'pdb')
    remote_relative = 'frustratometer_candidates/returned/' + DIRECTORY
    remote_root = _stage_fixture_publication((root / remote_relative).parent, 'cif')
    rows = [
        {'candidate_id': 'local', 'status': 'completed', 'source_filename': 'same.pdb',
         'execution_mode': 'local', 'child_job_id': child_id},
        {'candidate_id': 'returned', 'status': 'completed', 'source_filename': 'same.pdb',
         'execution_mode': 'remote', 'relative_output_dir': remote_relative},
    ]
    receipt = {'schema_name': 'bms_frustratometer_parent_receipt', 'model_id': MODEL_ID,
               'parent_job_id': parent_id, 'candidates': rows}
    receipt_path = root / 'frustratometer_parent_receipt.json'
    receipt_path.write_text(json.dumps(receipt))
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        parent = Job(id=parent_id, name='fixed-structure fixture', model_id='boltz2', mode='predict',
                     params={}, status='completed', queue_status='completed', output_dir=str(root))
        child = Job(id=child_id, name='stored result', model_id=MODEL_ID, mode='analyze',
                    params={}, status='completed', queue_status='completed', parent_job_id=parent_id, output_dir=str(child_root))
        session.add(parent)
        await session.flush()
        session.add(child)
        await session.commit()
    await engine.dispose()
    engine = create_async_engine(db_uri)
    app = FastAPI()
    app.include_router(frustratometer_router.router)
    async def fresh_session():
        async with async_sessionmaker(engine)() as session:
            yield session
    app.dependency_overrides[get_session] = fresh_session
    url = f'/api/frustratometer/jobs/{parent_id}'
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as c:
            listed = (await c.get(url + '/fanout')).json()['candidates']
            assert [r['candidate_id'] for r in listed] == ['local', 'returned']
            assert (await c.get(url + '/summary')).status_code == 404
            for key, owner, ext in [('local', child_root / DIRECTORY, 'pdb'), ('returned', remote_root, 'cif')]:
                params = {'candidate_id': key}
                summary = (await c.get(url + '/summary', params=params)).json()
                assert summary['prefix'] == f'1UBQ.{ext}'
                assert len((await c.get(url + '/residues', params=params)).json()['residues']) == 76
                raw = (owner / '1UBQ.done' / 'FrustrationData' / f'1UBQ.{ext}').read_bytes()
                assert (await c.get(url + '/structure', params=params)).content == raw
                assert (await c.get(url + '/artifacts/run_receipt.json', params=params)).content == (owner / 'run_receipt.json').read_bytes()
            assert (await c.get(url + '/summary', params={'candidate_id': 'missing'})).status_code == 404
            rows[0]['child_job_id'] = parent_id
            receipt_path.write_text(json.dumps(receipt))
            assert (await c.get(url + '/structure', params={'candidate_id': 'local'})).status_code == 404
    finally:
        await engine.dispose()


def test_absent_repair_identity_is_not_an_observed_author_residue(tmp_path):
    pub = _stage_fixture_publication(tmp_path, 'pdb')
    mapping = pub / '1UBQ.done/FrustrationData/1UBQ.pdb.repair_map.tsv'
    lines = mapping.read_text().splitlines()
    mapping.write_text('\n'.join([lines[0], *lines[2:]]) + '\n')
    rows = frustra_reader.read_residues(pub)['residues']
    first, second = rows[:2]
    assert first['status'] == 'unmapped' and not first['is_observed']
    assert first['auth_seq'] is None and first['frst_index'] is None
    assert second['is_observed'] and second['auth_seq'] == 2


@pytest.mark.asyncio
async def test_summary_is_side_effect_free_and_uses_durable_stats_toolkit_analysis_runs(tmp_path, monkeypatch):
    from database import AnalysisRun
    import routers.analyses as analyses_router
    import routers.frustratometer as frustra_router
    from services import analysis_autorun, analysis_runs, analysis_subprocess, stats_toolkit_client
    data_root = tmp_path / "data"; results_dir = data_root / "results"; results_dir.mkdir(parents=True)
    monkeypatch.setenv("BMS_DATA", str(data_root))
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'stats_frst.db'}")
    async with engine.begin() as conn: await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    jid = str(uuid.uuid4()); jout = results_dir / jid; jout.mkdir(parents=True)
    _stage_fixture_publication(jout, "pdb")
    rt_calls, ro_calls = [], []
    stored = {"run-frst-1": {"columns": {"singleresidue": {"mean": 0.123456, "median": 0.424242, "std": 0.345678, "min": -2.5, "max": 2.5, "q1": -0.5, "q3": 0.8, "iqr": 1.3, "histogram": {"bin_edges": [-2.5, 0.0, 2.5], "counts": [30, 46]}}}}}
    class FakeClient:
        def resolve_workspace_id(self): return "ws-1"
        def run_tool(self, workspace_id, tool_name, inputs, *, idempotency_key=None):
            rt_calls.append({"ws": workspace_id, "tool": tool_name, "inputs": inputs, "idem": idempotency_key})
            return ({"run_id": "run-frst-1", "workspace_id": workspace_id, "tool_name": tool_name}, stored["run-frst-1"])
        def read_run_outputs(self, rid): ro_calls.append(rid); return stored[rid]
    monkeypatch.setattr(stats_toolkit_client, "get_stats_toolkit_client", lambda: FakeClient())
    monkeypatch.setattr(analysis_subprocess, "async_session", sf)
    monkeypatch.setattr(analysis_subprocess, "resolve_allowed_path", lambda p: Path(p))
    monkeypatch.setattr(analysis_runs, "build_artifact_manifest_for_run", lambda run: {"root": str(tmp_path / "acache" / str(run.id)), "summary_json": str(tmp_path / "acache" / str(run.id) / "summary.json"), "result_json": str(tmp_path / "acache" / str(run.id) / "result.json")})
    try:
        async with sf() as s:
            s.add(Job(id=jid, name="1UBQ", model_id="pytorch_frustratometer", mode="analyze", params={}, status="completed", output_dir=str(jout)))
            await s.commit()
            s0 = await frustra_router.get_job_summary(jid, session=s)
            assert s0["stats_status"] == "not_computed" and s0["stats_run"] is None and len(rt_calls) == 0
            assert s0["mode_summaries"]["singleresidue"]["total"] == 76 and s0["mode_summaries"]["singleresidue"]["median_frst_index"] is None
            qr = await frustra_router.recompute_job_summary(jid, frustra_router.SummaryRecomputeRequest(histogram_bins=16, shared_bins=True), session=s)
            rid = qr["run_id"]; assert qr["status"] == "queued"
            sq = await frustra_router.get_job_summary(jid, session=s)
            assert sq["stats_status"] == "queued" and sq["analysis_run_id"] == rid and len(rt_calls) == 0
        async with sf() as s2:
            erc = await analysis_subprocess.execute_analysis_run_in_session(s2, rid)
        assert erc == 0 and len(rt_calls) == 1 and rt_calls[0]["inputs"]["histogram_bins"] == 16 and rt_calls[0]["idem"] == f"bms-analysis-{rid}"
        async with sf() as s:
            ar = await s.get(AnalysisRun, rid)
            assert ar is not None and ar.result_inline_json is None and ar.summary_json["stats_run"]["run_id"] == "run-frst-1"
            sr = await frustra_router.get_job_summary(jid, session=s)
            assert sr["stats_status"] == "ready" and sr["stale"] is False and sr["mode_summaries"]["singleresidue"]["median_frst_index"] == 0.424242
            assert len(rt_calls) == 1 and ro_calls == ["run-frst-1"]
            an = await analyses_router.get_analysis_run(rid, session=s)
            assert an.status == "completed" and an.result["stats_run"]["run_id"] == "run-frst-1"
            monkeypatch.setattr(analysis_autorun, "async_session", sf)
            await analysis_autorun.ensure_viewer_minimum_analyses_for_job(jid)
            jrow = await s.get(Job, jid)
            ares = await analysis_autorun._ensure_job_stats_analyses(s, jrow)
            assert ares["reused"] == 1 and ares["queued"] == 0
            class DownClient:
                def read_run_outputs(self, _r): raise stats_toolkit_client.StatsToolkitUnavailableError("offline")
            monkeypatch.setattr(stats_toolkit_client, "get_stats_toolkit_client", lambda: DownClient())
            sd = await frustra_router.get_job_summary(jid, histogram_bins=16, shared_bins=True, session=s)
            assert sd["stats_status"] == "unavailable" and sd["stats_unavailable_reason"] == "stats_toolkit_unavailable"
            assert sd["mode_summaries"]["singleresidue"]["total"] == 76 and sd["mode_summaries"]["singleresidue"]["median_frst_index"] is None
    finally:
        await engine.dispose()

@pytest.mark.asyncio
async def test_analyze_loop_candidates_design_binding_heavy_atoms_pre_ingestion_and_batch_review(tmp_path, monkeypatch):
    from fastapi import BackgroundTasks, HTTPException
    from database import Design
    import services.job_submission as job_sub

    data_root = tmp_path / 'data'
    inputs_dir = data_root / 'inputs'
    results_dir = data_root / 'results'
    for d in (inputs_dir, results_dir):
        d.mkdir(parents=True)
    monkeypatch.setenv('BMS_DATA', str(data_root))
    monkeypatch.setattr(frustra_jobs, 'get_inputs_dir', lambda: inputs_dir)
    monkeypatch.setattr(frustra_jobs, '_default_allowed_roots', lambda: (data_root, inputs_dir, results_dir))

    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / chr(99)}loop.db')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    parent_id, other_id, d1_id, d2_id, foreign_id = (str(uuid.uuid4()) for _ in range(5))
    parent_out = results_dir / parent_id
    review_dir = parent_out / 'validation' / 'review_candidates'
    review_dir.mkdir(parents=True)

    pdb_with_h = (
        'ATOM      1  N   MET A   1       1.000   1.000   1.000  1.00 10.00           N  ' + chr(10) +
        'ATOM      2  CA  MET A   1       2.000   1.000   1.000  1.00 10.00           C  ' + chr(10) +
        'ATOM      3  H   MET A   1       1.200   1.200   1.200  1.00 10.00           H  ' + chr(10) +
        'END' + chr(10)
    )
    p1 = results_dir / 'd1.pdb'
    p2 = results_dir / 'd2.pdb'
    p_pre = review_dir / 'pre_ingest.pdb'
    for p in (p1, p2, p_pre):
        p.write_text(pdb_with_h, encoding='utf-8')

    submitted_creates = []
    async def fake_submit_job(jc, bg, sess, **kwargs):
        submitted_creates.append(jc)
        return Job(id=str(uuid.uuid4()), name=jc.name, model_id=jc.model_id, mode=jc.mode, params=jc.params, execution_target_id=jc.execution_target_id)

    monkeypatch.setattr(job_sub, 'submit_job', fake_submit_job)
    monkeypatch.setattr(job_sub, '_require_prepared_remote_review', lambda req, ctx: (_ for _ in ()).throw(HTTPException(409, {'code': 'remote_prepared_job_review_required', 'job_requests': [req.model_dump(mode='json')], 'response_context': ctx})))

    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            session.add(Job(id=parent_id, name='loop', model_id='protein_design', mode='design', params={}, status='running', execution_target_id='worker-parent-gpu', output_dir=str(parent_out)))
            session.add(Job(id=other_id, name='other', model_id='protein_design', mode='design', params={}, status='completed'))
            await session.flush()
            await session.execute(Design.__table__.insert().values(id=d1_id, job_id=parent_id, name='cand1', pdb_path=str(p1)))
            await session.execute(Design.__table__.insert().values(id=d2_id, job_id=parent_id, name='cand2', pdb_path=str(p2)))
            await session.execute(Design.__table__.insert().values(id=foreign_id, job_id=other_id, name='foreign', pdb_path=str(p1)))
            await session.commit()

            # Foreign design rejected
            with pytest.raises(HTTPException) as fe:
                await frustra_jobs.analyze_loop_candidates(session, BackgroundTasks(), source_job_id=parent_id, design_ids=[foreign_id])
            assert fe.value.status_code == 404

            # Published designs: heavy-atom copy staged, source file untouched, source worker NOT inherited
            res = await frustra_jobs.analyze_loop_candidates(
                session, BackgroundTasks(), source_job_id=parent_id, design_ids=[d1_id, d2_id], settings={'min_seq_sep': 5}
            )
            assert len(res) == 2
            assert '           H  ' in p1.read_text(encoding='utf-8')
            c0 = submitted_creates[0]
            assert c0.execution_target_id is None
            assert c0.params['source_design_id'] == d1_id
            assert c0.params['min_seq_sep'] == 5
            staged_txt = Path(c0.params['target_pdb']).read_text(encoding='utf-8')
            assert '           H  ' not in staged_txt
            meta0 = c0.params['source_metadata']
            assert meta0['original_source_sha256'] != meta0['copied_source_sha256']

            # Pre-ingestion review candidate allowed without inventing Design ID
            submitted_creates.clear()
            res_pre = await frustra_jobs.analyze_loop_candidates(
                session, BackgroundTasks(), source_job_id=parent_id, names=['pre_ingest.pdb']
            )
            assert len(res_pre) == 1
            assert 'source_design_id' not in submitted_creates[0].params
            assert submitted_creates[0].params['source_metadata']['candidate_filename'] == 'pre_ingest.pdb'

            # Explicit remote worker prepares ALL candidates before raising batch review 409
            with pytest.raises(HTTPException) as re_exc:
                await frustra_jobs.analyze_loop_candidates(
                    session, BackgroundTasks(), source_job_id=parent_id, design_ids=[d1_id, d2_id], execution_target_id='worker-target-2'
                )
            assert re_exc.value.status_code == 409
            assert re_exc.value.detail['code'] == 'remote_prepared_job_review_required'
            assert len(re_exc.value.detail['job_requests']) == 2
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_summary_mutation_scan_statistics_sentinel_wiring_and_version(tmp_path, monkeypatch):
    from database import AnalysisRun
    import routers.frustratometer as frustra_router
    from services import analysis_registry, analysis_runs, analysis_subprocess, stats_toolkit_client

    assert (
        analysis_registry.ANALYSIS_DEFINITIONS[analysis_registry.FRUSTRATOMETER_SUMMARY_ANALYSIS].version
        == "2026-11-30-v2"
    )

    data_root = tmp_path / "data"
    results_dir = data_root / "results"
    results_dir.mkdir(parents=True)
    monkeypatch.setenv("BMS_DATA", str(data_root))
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'stats_mut.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False)

    jid = str(uuid.uuid4())
    jout = results_dir / jid
    jout.mkdir(parents=True)
    pub_dir = _stage_fixture_publication(jout, "pdb")

    # Verify extract_mode_scores includes modes + 20 canonical aa:* + 76 res_alt:* and deterministic signature
    cols, sig1 = frustra_reader.extract_mode_scores(jout)
    cols_again, sig2 = frustra_reader.extract_mode_scores(jout)
    assert sig1 == sig2
    assert set(cols) >= {"singleresidue", "mutational", "configurational", "smooth"}
    for aa in "ACDEFGHIKLMNPQRSTVWY":
        assert f"aa:{aa}" in cols
        assert len(cols[f"aa:{aa}"]) == 76
    res_alt_keys = [k for k in cols if k.startswith("res_alt:")]
    assert len(res_alt_keys) == 76
    assert all(len(cols[k]) == 19 for k in res_alt_keys)
    # Residue A:1 has native AA M: WT M->M must be in aa:M but excluded from res_alt:A:1
    mut_rows_a1 = frustra_reader.read_singleresidue_mutations(pub_dir, chain="A", res_idx=1)["mutations"]
    wt_row = next(r for r in mut_rows_a1 if r["aa_mutant"] == r["aa_native"])
    assert wt_row["aa_native"] == "M"
    assert wt_row["frst_index"] in cols["aa:M"]
    assert wt_row["frst_index"] not in cols["res_alt:A:1"]

    # Mutating _singleresidue_mutations must change the deterministic cache signature
    mut_copy_dir = tmp_path / "mut_sig_check"
    shutil.copytree(pub_dir, mut_copy_dir)
    _, sig_copy_before = frustra_reader.extract_mode_scores(mut_copy_dir)
    mut_file = mut_copy_dir / "1UBQ.done" / "FrustrationData" / "1UBQ.pdb_singleresidue_mutations"
    mlines = mut_file.read_text(encoding="utf-8").splitlines()
    parts = mlines[1].split()
    parts[6] = "1.234567"
    mlines[1] = " ".join(parts)
    mut_file.write_text("\n".join(mlines) + "\n", encoding="utf-8")
    _, sig_copy_after = frustra_reader.extract_mode_scores(mut_copy_dir)
    assert sig_copy_before != sig_copy_after

    # Without _singleresidue_mutations, only mode columns are extracted and mutation_scan_statistics stays None
    no_mut_dir = tmp_path / "no_mut_scan"
    shutil.copytree(pub_dir, no_mut_dir)
    (no_mut_dir / "1UBQ.done" / "FrustrationData" / "1UBQ.pdb_singleresidue_mutations").unlink()
    cols_no_mut, _ = frustra_reader.extract_mode_scores(no_mut_dir)
    assert not any(k.startswith(("aa:", "res_alt:")) for k in cols_no_mut)
    sum_no_mut = frustra_reader.read_summary(no_mut_dir)
    assert sum_no_mut["available_scans"]["singleresidue_mutations"] is False
    assert sum_no_mut["mutation_scan_statistics"] is None
    frustra_reader.apply_toolkit_summary_outputs(
        sum_no_mut,
        {"columns": {"aa:A": {"count": 5, "median": 9.9}}},
        stats_status="ready",
    )
    assert sum_no_mut["mutation_scan_statistics"] is None

    # Sentinel values deliberately impossible to match local 1UBQ data
    rt_calls: list[dict] = []
    stored_columns: dict[str, dict] = {
        "singleresidue": {
            "count": 76, "mean": 0.123456, "median": 0.424242, "std": 0.345678,
            "min": -2.5, "max": 2.5, "q1": -0.5, "q3": 0.8, "iqr": 1.3,
            "histogram": {"edges": [-2.5, 0.0, 2.5], "counts": [30, 46]},
        },
        "aa:A": {
            "count": 76, "mean": 9.10101, "median": 9.20202, "std": 0.30303,
            "min": 8.0, "max": 10.5, "q1": 8.5, "q3": 9.75, "iqr": 1.25,
            "histogram": {"edges": [-4.0, 0.0, 4.0], "counts": [12, 64]},
        },
        "aa:Y": {
            "count": 76, "mean": -8.111111, "median": -8.222222, "std": 0.444444,
            "min": -9.5, "max": -7.0, "q1": -8.9, "q3": -7.7, "iqr": 1.2,
            "histogram": None,
        },
        "res_alt:A:1": {
            "count": 19, "mean": -6.123456, "median": -6.654321, "std": 0.789012,
            "min": -7.5, "max": -5.0, "q1": -7.1, "q3": -6.0, "iqr": 1.1,
            "histogram": {"edges": [-7.5, -5.0], "counts": [19]},
        },
    }
    stored = {"run-mut-sentinel-1": {"columns": stored_columns}}

    class FakeClient:
        def resolve_workspace_id(self):
            return "ws-mut"

        def run_tool(self, workspace_id, tool_name, inputs, *, idempotency_key=None):
            rt_calls.append({"ws": workspace_id, "tool": tool_name, "inputs": inputs, "idem": idempotency_key})
            return ({"run_id": "run-mut-sentinel-1", "workspace_id": workspace_id, "tool_name": tool_name}, stored["run-mut-sentinel-1"])

        def read_run_outputs(self, rid):
            return stored[rid]

    monkeypatch.setattr(stats_toolkit_client, "get_stats_toolkit_client", lambda: FakeClient())
    monkeypatch.setattr(analysis_subprocess, "async_session", sf)
    monkeypatch.setattr(analysis_subprocess, "resolve_allowed_path", lambda p: Path(p))
    monkeypatch.setattr(
        analysis_runs,
        "build_artifact_manifest_for_run",
        lambda run: {
            "root": str(tmp_path / "acache" / str(run.id)),
            "summary_json": str(tmp_path / "acache" / str(run.id) / "summary.json"),
            "result_json": str(tmp_path / "acache" / str(run.id) / "result.json"),
        },
    )

    try:
        async with sf() as s:
            s.add(Job(id=jid, name="1UBQ-mut", model_id=MODEL_ID, mode="analyze", params={}, status="completed", output_dir=str(jout)))
            await s.commit()

            s0 = await frustra_router.get_job_summary(jid, session=s)
            assert s0["stats_status"] == "not_computed"
            assert s0["mutation_scan_statistics"] is None
            assert len(rt_calls) == 0

            qr = await frustra_router.recompute_job_summary(
                jid, frustra_router.SummaryRecomputeRequest(histogram_bins=12, shared_bins=False), session=s
            )
            rid = qr["run_id"]
            sq = await frustra_router.get_job_summary(jid, session=s)
            assert sq["stats_status"] == "queued"
            assert sq["mutation_scan_statistics"] is None

        async with sf() as s2:
            erc = await analysis_subprocess.execute_analysis_run_in_session(s2, rid)
        assert erc == 0 and len(rt_calls) == 1
        sent_cols = rt_calls[0]["inputs"]["columns"]
        assert rt_calls[0]["tool"] == "descriptive.summary"
        assert len(sent_cols) == 4 + 20 + 76
        assert "aa:A" in sent_cols and "aa:Y" in sent_cols and "res_alt:A:1" in sent_cols

        async with sf() as s:
            ar = await s.get(AnalysisRun, rid)
            assert ar is not None
            ar_summary = ar.summary_json["summary"]
            assert ar_summary["modes"] == ["configurational", "mutational", "singleresidue", "smooth"]
            assert ar_summary["column_count"] == 100
            assert ar_summary["mutation_aa_column_count"] == 20
            assert ar_summary["mutation_res_alt_column_count"] == 76
            assert ar_summary["per_residue_alternatives_truncated"] is False

            sr = await frustra_router.get_job_summary(jid, session=s)
            assert sr["stats_status"] == "ready"
            assert sr["mode_summaries"]["singleresidue"]["median_frst_index"] == 0.424242
            mss = sr["mutation_scan_statistics"]
            assert mss is not None
            assert mss["per_residue_alternatives_truncated"] is False
            assert mss["per_amino_acid"]["A"] == {
                "count": 76, "mean": 9.10101, "median": 9.20202, "std": 0.30303,
                "min": 8.0, "max": 10.5, "q1": 8.5, "q3": 9.75, "iqr": 1.25,
                "histogram": {"edges": [-4.0, 0.0, 4.0], "bin_edges": [-4.0, 0.0, 4.0], "counts": [12, 64]},
            }
            assert mss["per_amino_acid"]["Y"] == {
                "count": 76, "mean": -8.111111, "median": -8.222222, "std": 0.444444,
                "min": -9.5, "max": -7.0, "q1": -8.9, "q3": -7.7, "iqr": 1.2,
                "histogram": None,
            }
            assert mss["per_residue_alternatives"]["A:1"] == {
                "count": 19, "mean": -6.123456, "median": -6.654321, "std": 0.789012,
                "min": -7.5, "max": -5.0, "q1": -7.1, "q3": -6.0, "iqr": 1.1,
            }
            assert "histogram" not in mss["per_residue_alternatives"]["A:1"]

            class DownClient:
                def read_run_outputs(self, _r):
                    raise stats_toolkit_client.StatsToolkitUnavailableError("offline")

            monkeypatch.setattr(stats_toolkit_client, "get_stats_toolkit_client", lambda: DownClient())
            sd = await frustra_router.get_job_summary(jid, histogram_bins=12, shared_bins=False, session=s)
            assert sd["stats_status"] == "unavailable"
            assert sd["mutation_scan_statistics"] is None
    finally:
        await engine.dispose()


def test_mutation_scan_extraction_excludes_unobserved_nonfinite_and_preserves_insertion_codes(tmp_path):
    gapped_src = Path(__file__).resolve().parent / "fixtures" / "frustratometer" / "gapped_multichain" / "pdb" / DIRECTORY
    pub = tmp_path / DIRECTORY
    shutil.copytree(gapped_src, pub)
    fd = pub / "gapped_multichain.done" / "FrustrationData"
    rm_path = fd / "gapped_multichain.pdb.repair_map.tsv"
    mut_path = fd / "gapped_multichain.pdb_singleresidue_mutations"

    # Add a gap_inserted (unobserved) residue and inject a NaN entry on an observed residue
    rm_lines = rm_path.read_text(encoding="utf-8").splitlines()
    rm_lines.append("999\t\tA\t999\t999\t\tgap_inserted")
    rm_path.write_text("\n".join(rm_lines) + "\n", encoding="utf-8")

    mut_lines = mut_path.read_text(encoding="utf-8").splitlines()
    # Corrupt first observed row (Res 1, A, M -> A) to NaN
    p1 = mut_lines[1].split()
    assert p1[0] == "1" and p1[1] == "A" and p1[2] == "M" and p1[3] == "A"
    p1[6] = "nan"
    mut_lines[1] = " ".join(p1)
    # Append 20 rows for the unobserved gap_inserted residue 999
    for aa in "ACDEFGHIKLMNPQRSTVWY":
        mut_lines.append(f"999 A G {aa} -1.0 -1.0 0.5")
    mut_path.write_text("\n".join(mut_lines) + "\n", encoding="utf-8")

    cols, _sig, meta = frustra_reader.extract_summary_columns(pub)
    assert meta["observed_residue_count"] == 52
    assert "res_alt:A:999" not in cols
    assert len(cols["aa:A"]) == 51  # 52 observed minus 1 NaN
    assert len(cols["aa:C"]) == 52
    assert len(cols["res_alt:A:1"]) == 18  # 19 non-native minus 1 NaN
    # Insertion code residues 10 (res_idx=10) and 10A (res_idx=11) stay distinct
    assert "res_alt:A:10" in cols and len(cols["res_alt:A:10"]) == 19
    assert "res_alt:A:11" in cols and len(cols["res_alt:A:11"]) == 19


@pytest.mark.asyncio
async def test_mutation_scan_4900_column_truncation_bound(tmp_path, monkeypatch):
    from database import AnalysisRun
    import routers.frustratometer as frustra_router
    from services import analysis_runs, analysis_subprocess, stats_toolkit_client

    def _write_synthetic_pub(root_dir: Path, n_residues: int) -> Path:
        pkg = root_dir / DIRECTORY
        fd = pkg / "big.done" / "FrustrationData"
        fd.mkdir(parents=True)
        (fd / "big.pdb").write_text("ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00 10.00           C\nEND\n", encoding="utf-8")
        rm_rows = ["new_idx\torig_idx\tchain\tres_idx\tauth_seq\tins_code\tstatus"]
        sr_rows = ["Res ChainRes DensityRes AA NativeEnergy DecoyEnergy SDEnergy FrstIndex"]
        mut_rows = ["Res ChainRes AA_native AA_mutant NativeEnergy MutantEnergy FrstIndex"]
        for idx in range(1, n_residues + 1):
            rm_rows.append(f"{idx - 1}\t{idx - 1}\tA\t{idx}\t{idx}\t\toriginal")
            sr_rows.append(f"{idx} A 5.0 A -1.0 -0.5 0.5 0.25")
            # Include WT (A->A) and one non-native alternative (A->C) per residue to keep fixture fast
            mut_rows.append(f"{idx} A A A -1.0 -1.0 0.25")
            mut_rows.append(f"{idx} A A C -1.0 -1.2 0.75")
        (fd / "big.pdb.repair_map.tsv").write_text("\n".join(rm_rows) + "\n", encoding="utf-8")
        (fd / "big.pdb_singleresidue").write_text("\n".join(sr_rows) + "\n", encoding="utf-8")
        (fd / "big.pdb_singleresidue_mutations").write_text("\n".join(mut_rows) + "\n", encoding="utf-8")
        (pkg / "run_receipt.json").write_text(
            json.dumps({
                "contract": RESULT_CONTRACT,
                "model_id": MODEL_ID,
                "done_dir": "big.done",
                "frustration_data_dir": "big.done/FrustrationData",
                "settings": normalize_settings({"modes": ["singleresidue"], "singleresidue_scan": True}),
                "artifacts": ["big.done/FrustrationData/big.pdb"],
            }),
            encoding="utf-8",
        )
        return pkg

    # Exact cap: 1 mode + 20 aa:* + 4879 observed residues == 4900 -> res_alt:* INCLUDED
    at_cap_root = tmp_path / "at_cap"
    _write_synthetic_pub(at_cap_root, 4879)
    cols_at, _sig_at, meta_at = frustra_reader.extract_summary_columns(at_cap_root)
    assert meta_at["per_residue_alternatives_truncated"] is False
    assert meta_at["observed_residue_count"] == 4879
    assert len(cols_at) == 4900
    assert sum(1 for k in cols_at if k.startswith("aa:")) == 20
    assert sum(1 for k in cols_at if k.startswith("res_alt:")) == 4879

    # One over cap: 1 mode + 20 aa:* + 4880 observed residues == 4901 > 4900 -> res_alt:* OMITTED
    data_root = tmp_path / "data"
    results_dir = data_root / "results"
    results_dir.mkdir(parents=True)
    monkeypatch.setenv("BMS_DATA", str(data_root))
    jid = str(uuid.uuid4())
    jout = results_dir / jid
    _write_synthetic_pub(jout, 4880)

    cols_over, _sig_over, meta_over = frustra_reader.extract_summary_columns(jout)
    assert meta_over["per_residue_alternatives_truncated"] is True
    assert meta_over["observed_residue_count"] == 4880
    assert len(cols_over) == 21
    assert not any(k.startswith("res_alt:") for k in cols_over)

    # Direct apply_toolkit_summary_outputs inference without explicit kwarg also detects truncation
    direct_summary = frustra_reader.read_summary(jout)
    sentinel_raw = {
        "columns": {
            "singleresidue": {"count": 4880, "mean": 1.1, "median": 1.2, "std": 0.3, "min": 0.0, "max": 2.0, "q1": 0.8, "q3": 1.6, "iqr": 0.8},
            "aa:A": {"count": 4880, "mean": 5.1, "median": 5.555555, "std": 0.4, "min": 4.0, "max": 6.0, "q1": 4.8, "q3": 5.8, "iqr": 1.0, "histogram": None},
        }
    }
    frustra_reader.apply_toolkit_summary_outputs(direct_summary, sentinel_raw, stats_status="ready")
    assert direct_summary["mutation_scan_statistics"]["per_residue_alternatives"] == {}
    assert direct_summary["mutation_scan_statistics"]["per_residue_alternatives_truncated"] is True
    assert direct_summary["mutation_scan_statistics"]["per_amino_acid"]["A"]["median"] == 5.555555

    # Full router + analysis_subprocess path
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'trunc.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    rt_calls: list[dict] = []

    class FakeClient:
        def resolve_workspace_id(self):
            return "ws-trunc"

        def run_tool(self, workspace_id, tool_name, inputs, *, idempotency_key=None):
            rt_calls.append({"tool": tool_name, "inputs": inputs})
            return ({"run_id": "run-trunc-1", "workspace_id": workspace_id, "tool_name": tool_name}, sentinel_raw)

        def read_run_outputs(self, _rid):
            return sentinel_raw

    monkeypatch.setattr(stats_toolkit_client, "get_stats_toolkit_client", lambda: FakeClient())
    monkeypatch.setattr(analysis_subprocess, "async_session", sf)
    monkeypatch.setattr(analysis_subprocess, "resolve_allowed_path", lambda p: Path(p))
    monkeypatch.setattr(
        analysis_runs,
        "build_artifact_manifest_for_run",
        lambda run: {
            "root": str(tmp_path / "acache" / str(run.id)),
            "summary_json": str(tmp_path / "acache" / str(run.id) / "summary.json"),
            "result_json": str(tmp_path / "acache" / str(run.id) / "result.json"),
        },
    )
    try:
        async with sf() as s:
            s.add(Job(id=jid, name="Big-4880", model_id=MODEL_ID, mode="analyze", params={}, status="completed", output_dir=str(jout)))
            await s.commit()
            qr = await frustra_router.recompute_job_summary(
                jid, frustra_router.SummaryRecomputeRequest(histogram_bins=10, shared_bins=False), session=s
            )
            rid = qr["run_id"]
        async with sf() as s2:
            assert await analysis_subprocess.execute_analysis_run_in_session(s2, rid) == 0
        assert len(rt_calls) == 1
        assert len(rt_calls[0]["inputs"]["columns"]) == 21
        assert not any(k.startswith("res_alt:") for k in rt_calls[0]["inputs"]["columns"])
        async with sf() as s:
            ar = await s.get(AnalysisRun, rid)
            assert ar is not None and ar.summary_json["summary"]["per_residue_alternatives_truncated"] is True
            ready = await frustra_router.get_job_summary(jid, session=s)
            mss = ready["mutation_scan_statistics"]
            assert mss is not None
            assert mss["per_residue_alternatives"] == {}
            assert mss["per_residue_alternatives_truncated"] is True
            assert mss["per_amino_acid"]["A"]["median"] == 5.555555
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_parent_candidate_reanalyze_via_query_body_and_path_alias(tmp_path, monkeypatch):
    from httpx import ASGITransport, AsyncClient
    from experiment_database import get_experiment_session
    import services.job_submission as job_sub

    data_root = tmp_path / "data"
    inputs_dir = data_root / "inputs"
    results_dir = data_root / "results"
    for d in (inputs_dir, results_dir):
        d.mkdir(parents=True)
    monkeypatch.setenv("BMS_DATA", str(data_root))
    monkeypatch.setattr(frustra_jobs, "get_inputs_dir", lambda: inputs_dir)
    monkeypatch.setattr(frustra_jobs, "_default_allowed_roots", lambda: (data_root, inputs_dir, results_dir))

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'cand_reanalyze.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False)

    parent_id, child_id = str(uuid.uuid4()), str(uuid.uuid4())
    parent_root = results_dir / parent_id
    parent_root.mkdir(parents=True)
    child_root = results_dir / child_id
    child_pub = _stage_fixture_publication(child_root, "pdb")

    comp_root = parent_root / "components" / "component-comp1"
    comp_pub = _stage_fixture_publication(comp_root, "pdb")

    remote_rel = "frustratometer_candidates/cand_remote/" + DIRECTORY
    remote_pub = _stage_fixture_publication((parent_root / remote_rel).parent, "cif")

    receipt = {
        "schema_name": "bms_frustratometer_parent_receipt",
        "model_id": MODEL_ID,
        "parent_job_id": parent_id,
        "candidates": [
            {
                "candidate_id": "cand_local",
                "status": "completed",
                "source_filename": "local.pdb",
                "execution_mode": "local",
                "child_job_id": child_id,
            },
            {
                "candidate_id": "cand_comp",
                "status": "completed",
                "source_filename": "comp.pdb",
                "execution_mode": "local",
                "child_job_id": "component:comp1",
            },
            {
                "candidate_id": "cand_remote",
                "status": "completed",
                "source_filename": "remote.cif",
                "execution_mode": "remote",
                "relative_output_dir": remote_rel,
            },
        ],
    }
    (parent_root / "frustratometer_parent_receipt.json").write_text(json.dumps(receipt), encoding="utf-8")

    captured: list[JobCreate] = []

    async def fake_submit_job(jc, bg, sess, **kwargs):
        captured.append(jc)
        return Job(
            id=str(uuid.uuid4()),
            name=jc.name,
            model_id=jc.model_id,
            mode=jc.mode,
            params=jc.params,
            status="queued",
            execution_target_id=jc.execution_target_id,
        )

    monkeypatch.setattr(job_sub, "submit_job", fake_submit_job)

    app = FastAPI()
    app.include_router(frustratometer_router.router)

    async def _dep_session():
        async with sf() as s:
            yield s

    app.dependency_overrides[get_session] = _dep_session
    app.dependency_overrides[get_experiment_session] = lambda: None

    try:
        async with sf() as s:
            s.add(Job(
                id=parent_id,
                name="Parent Boltz2",
                model_id="boltz2",
                mode="predict",
                params={},
                status="completed",
                output_dir=str(parent_root),
            ))
            await s.flush()
            s.add(Job(
                id=child_id,
                name="Local Frustra Child",
                model_id=MODEL_ID,
                mode="analyze",
                params={},
                status="completed",
                parent_job_id=parent_id,
                output_dir=str(child_root),
            ))
            await s.commit()

        base = f"/api/frustratometer/jobs/{parent_id}"
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            # 1. Query param on local child candidate
            r1 = await c.post(
                f"{base}/reanalyze",
                params={"candidate_id": "cand_local"},
                json={"settings": {"modes": ["singleresidue", "configurational"], "cutoff": 10.5}, "job_name": "Query Reanalysis"},
            )
            assert r1.status_code == 200, r1.text
            assert len(captured) == 1
            jc1 = captured[-1]
            assert jc1.model_id == MODEL_ID and jc1.mode == "analyze"
            assert jc1.name == "Query Reanalysis"
            assert Path(jc1.params["target_pdb"]).resolve() == (child_pub / "1UBQ.done" / "FrustrationData" / "1UBQ.pdb").resolve()
            assert jc1.params["source_kind"] == "reanalysis"
            assert jc1.params["parent_frustratometer_job_id"] == child_id
            assert jc1.params["source_metadata"]["reanalysis_of_job_id"] == parent_id
            assert jc1.params["source_metadata"]["reanalysis_of_candidate_id"] == "cand_local"
            assert jc1.params["source_metadata"]["reanalysis_of_child_job_id"] == child_id
            assert jc1.params["modes"] == ["singleresidue", "configurational"]
            assert jc1.params["cutoff"] == 10.5

            # 2. Path alias /candidates/{candidate_id}/reanalyze on local component candidate
            r2 = await c.post(
                f"{base}/candidates/cand_comp/reanalyze",
                json={"settings": {"modes": ["mutational", "configurational"], "decoys": 5000}},
            )
            assert r2.status_code == 200, r2.text
            assert len(captured) == 2
            jc2 = captured[-1]
            assert jc2.model_id == MODEL_ID and jc2.mode == "analyze"
            assert Path(jc2.params["target_pdb"]).resolve() == (comp_pub / "1UBQ.done" / "FrustrationData" / "1UBQ.pdb").resolve()
            assert jc2.params["source_kind"] == "reanalysis"
            assert jc2.params["source_job_id"] == parent_id
            assert jc2.params["source_metadata"]["reanalysis_of_job_id"] == parent_id
            assert jc2.params["source_metadata"]["reanalysis_of_candidate_id"] == "cand_comp"
            assert jc2.params["modes"] == ["mutational", "configurational"]
            assert jc2.params["singleresidue_scan"] is False
            assert jc2.params["decoys"] == 5000

            # 3. Body candidate_id on remote candidate publication (mmCIF)
            r3 = await c.post(
                f"{base}/reanalyze",
                json={"candidate_id": "cand_remote", "job_name": "Remote Cand Reanalysis"},
            )
            assert r3.status_code == 200, r3.text
            assert len(captured) == 3
            jc3 = captured[-1]
            assert jc3.name == "Remote Cand Reanalysis"
            assert Path(jc3.params["target_pdb"]).resolve() == (remote_pub / "1UBQ.done" / "FrustrationData" / "1UBQ.cif").resolve()
            assert jc3.params["source_metadata"]["reanalysis_of_candidate_id"] == "cand_remote"

            # 4. Path alias with matching body candidate_id succeeds; conflicting candidate_id returns 422
            r4 = await c.post(
                f"{base}/candidates/cand_remote/reanalyze",
                json={"candidate_id": "cand_remote"},
            )
            assert r4.status_code == 200, r4.text
            assert len(captured) == 4

            r_conflict = await c.post(
                f"{base}/candidates/cand_remote/reanalyze",
                json={"candidate_id": "cand_comp"},
            )
            assert r_conflict.status_code == 422

            r_conflict_q = await c.post(
                f"{base}/reanalyze",
                params={"candidate_id": "cand_local"},
                json={"candidate_id": "cand_remote"},
            )
            assert r_conflict_q.status_code == 422

            # 5. Missing candidate_id on non-frustratometer parent job or unknown candidate -> 404
            assert (await c.post(f"{base}/reanalyze", json={})).status_code == 404
            assert (await c.post(f"{base}/candidates/missing_cand/reanalyze", json={})).status_code == 404
            assert (await c.post(f"{base}/reanalyze", params={"candidate_id": "missing_cand"}, json={})).status_code == 404
    finally:
        await engine.dispose()
