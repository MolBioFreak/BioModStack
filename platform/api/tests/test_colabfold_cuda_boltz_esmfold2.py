"""Unit & contract tests for Step 5A (Boltz-2) and Step 5C (ESMFold2/2.1) colabfold-cuda fast paths."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest
import yaml
from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from database import Design, Job
from lib.boltz_native_identity import (
    COLABFOLD_CUDA_BOLTZ2_DIALECT,
    COLABFOLD_CUDA_BOLTZ2_REVISION,
    COLABFOLD_CUDA_BOLTZ2_UNAVAILABLE_SCALARS,
    derive_cf_boltz2_native_identity,
    verify_boltz_native_identity,
    verify_cf_boltz2_native_identity,
)
from services.boltz_launch_authority import KEY as LAUNCH_AUTHORITY_KEY, digest as auth_digest, request_digest
from services.boltz_scientific_consumer import (
    compute_persisted_native_metric as boltz_compute_native_metric,
    compute_persisted_pae as boltz_compute_pae,
    scalar_records_from_publication as boltz_scalar_records_from_publication,
    scientific_document as boltz_scientific_document,
    verified_boltz_design,
)
from services.boltz_scientific_persistence import ingest_verified_boltz
from services.canonical_json import canonical_json_bytes
from services.core_protein_result_contract import CandidateIntegrityError, prepare_esmfold2_publication
from services.esmfold2_scientific_consumer import (
    ACCEPTED_CONFIDENCE_DIALECTS,
    ACCEPTED_SCALAR_DIALECTS,
    compute_persisted_native_metric as ef2_compute_native_metric,
    compute_persisted_pae as ef2_compute_pae,
    scalar_records_from_publication as ef2_scalar_records_from_publication,
    scientific_document as ef2_scientific_document,
    verified_esmfold2_design,
)
from services.result_ingester import ingest_esmfold2_results
from test_boltz_scientific_persistence import setup as setup_db

import run_cf_boltz2_adapter as b2_adapter
import run_cf_esmfold2_adapter as ef2_adapter
import publish_boltz_samples
from run_esmfold2_inference import compile_workflow_request


def _load_script(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _sample_pdb(chains: list[tuple[str, list[tuple[str, float]]]]) -> str:
    """Emit minimal valid multi-chain PDB with CA+N+C+O atoms per residue."""
    lines: list[str] = []
    atom_serial = 1
    for c_idx, (chain_id, residues) in enumerate(chains):
        for r_idx, (resname, bfac) in enumerate(residues, start=1):
            x0 = float(r_idx * 3.8)
            y0 = float(c_idx * 10.0)
            for aname, dx, dy, dz, elem in (
                ("N", -0.5, 0.0, 0.0, "N"),
                ("CA", 0.0, 0.0, 0.0, "C"),
                ("C", 0.5, 0.5, 0.0, "C"),
                ("O", 0.5, 1.5, 0.0, "O"),
            ):
                lines.append(
                    f"ATOM  {atom_serial:5d}  {aname:<3s} {resname:>3s} {chain_id:1s}{r_idx:4d}    "
                    f"{x0 + dx:8.3f}{y0 + dy:8.3f}{dz:8.3f}  1.00{bfac:6.2f}          {elem:>2s}"
                )
                atom_serial += 1
        lines.append("TER")
    lines.append("END")
    return "\n".join(lines) + "\n"


def _sample_cif(chains: list[tuple[str, list[tuple[str, float]]]]) -> str:
    lines = [
        "data_cf_test",
        "loop_",
        "_atom_site.group_PDB",
        "_atom_site.id",
        "_atom_site.type_symbol",
        "_atom_site.label_atom_id",
        "_atom_site.label_alt_id",
        "_atom_site.label_comp_id",
        "_atom_site.label_asym_id",
        "_atom_site.label_entity_id",
        "_atom_site.label_seq_id",
        "_atom_site.pdbx_PDB_ins_code",
        "_atom_site.Cartn_x",
        "_atom_site.Cartn_y",
        "_atom_site.Cartn_z",
        "_atom_site.occupancy",
        "_atom_site.B_iso_or_equiv",
        "_atom_site.auth_seq_id",
        "_atom_site.auth_asym_id",
        "_atom_site.pdbx_PDB_model_num",
    ]
    serial = 1
    for e_idx, (chain_id, residues) in enumerate(chains, start=1):
        for r_idx, (resname, bfac) in enumerate(residues, start=1):
            x0 = float(r_idx * 3.8)
            y0 = float(e_idx * 10.0)
            for aname, dx, dy, elem in (("N", -0.5, 0.0, "N"), ("CA", 0.0, 0.0, "C"), ("C", 0.5, 0.5, "C"), ("O", 0.5, 1.5, "O")):
                lines.append(
                    f"ATOM {serial} {elem} {aname} . {resname} {chain_id} {e_idx} {r_idx} ? "
                    f"{x0 + dx:.3f} {y0 + dy:.3f} 0.000 1.00 {bfac:.2f} {r_idx} {chain_id} 1"
                )
                serial += 1
    return "\n".join(lines) + "\n"


def _cf_boltz2_confidences(chains: list[tuple[str, list[tuple[str, float]]]]) -> tuple[dict, dict]:
    token_chain_ids: list[str] = []
    token_res_ids: list[int] = []
    atom_chain_ids: list[str] = []
    atom_plddts: list[float] = []
    chain_plddt: list[float] = []
    for chain_id, residues in chains:
        c_vals: list[float] = []
        for r_idx, (_, bfac) in enumerate(residues, start=1):
            token_chain_ids.append(chain_id)
            token_res_ids.append(r_idx)
            c_vals.append(bfac)
            for _ in range(4):
                atom_chain_ids.append(chain_id)
                atom_plddts.append(bfac)
        chain_plddt.append(sum(c_vals) / len(c_vals))
    n = len(token_chain_ids)
    pae = [[0.5 if i == j else 2.5 for j in range(n)] for i in range(n)]
    confidences = {
        "atom_chain_ids": atom_chain_ids,
        "atom_plddts": atom_plddts,
        "contact_probs": [[0.1 for _ in range(n)] for _ in range(n)],
        "pae": pae,
        "token_chain_ids": token_chain_ids,
        "token_res_ids": token_res_ids,
    }
    k = len(chains)
    summary = {
        "chain_ids": list(token_chain_ids),
        "chain_ptm": [0.81 if i == 0 else 0.77 for i in range(k)],
        "chain_pair_iptm": [[0.81 if i == j else 0.64 for j in range(k)] for i in range(k)],
        "chain_pair_max_contact": [[0.2 for _ in range(k)] for _ in range(k)],
        "chain_pair_pae_min": [[0.5 if i == j else 2.5 for j in range(k)] for i in range(k)],
        "chain_plddt": chain_plddt,
        "ptm": 0.83,
        "mean_plddt": sum(atom_plddts) / len(atom_plddts),
        "ranking_score": 0.85,
        "fraction_disordered": 0.0,
        "has_clash": 0.0,
    }
    if k > 1:
        summary["iptm"] = 0.64
        summary["chain_iptm"] = [0.64] * k
    return confidences, summary


# ---------------------------------------------------------------------------
# Step 5A: Boltz-2 adapter translation & two-stage invocation tests
# ---------------------------------------------------------------------------

def test_boltz2_a3m_sanitization_and_immutability(tmp_path):
    raw = "#10\t1\n>\nMK.TV RQ\x00ER\n>\t  \nMK.TA\tRQER\x00\n>named_hit\nMKTV..RQER\n"
    src = tmp_path / "dirty.a3m"
    src.write_bytes(raw.encode("utf-8"))
    orig_bytes = src.read_bytes()

    cleaned = b2_adapter.sanitize_a3m_text(src.read_text(encoding="utf-8"))
    assert "\x00" not in cleaned
    assert "." not in cleaned
    assert "#10" not in cleaned
    lines = cleaned.strip().splitlines()
    assert lines == [
        ">seq_0", "MKTVRQER",
        ">seq_1", "MKTARQER",
        ">named_hit", "MKTVRQER",
    ]
    assert src.read_bytes() == orig_bytes


def test_boltz2_paired_csv_reconstruction(tmp_path):
    csv_a = tmp_path / "chainA.csv"
    csv_a.write_text(
        "key,sequence\n"
        "-1,ACDE\n"
        "1,ACDF\n"
        "3,ACDG\n"
        "-1,ACDH\n",
        encoding="utf-8",
    )
    csv_b = tmp_path / "chainB.csv"
    csv_b.write_text(
        "key,sequence\n"
        "-1,FGHIJ\n"
        "1,FGHIK\n"
        "2,FGHIL\n"
        "-1,FGHIM\n",
        encoding="utf-8",
    )
    yaml_path = tmp_path / "complex.yaml"
    yaml_path.write_text(
        yaml.safe_dump({
            "version": 1,
            "sequences": [
                {"protein": {"id": ["A"], "sequence": "ACDE", "msa": str(csv_a)}},
                {"protein": {"id": ["B"], "sequence": "FGHIJ", "msa": str(csv_b)}},
            ],
        }),
        encoding="utf-8",
    )

    af3_job, template_specs = b2_adapter.translate_boltz_yaml_to_af3(yaml_path, seed=7)
    assert template_specs == []
    assert af3_job["modelSeeds"] == [7]
    prot_a = af3_job["sequences"][0]["protein"]
    prot_b = af3_job["sequences"][1]["protein"]

    # Keys 1, 2, 3 reconstructed row-aligned across both chains (gaps where partner lacks key)
    assert prot_a["pairedMsa"].splitlines() == [
        ">query", "ACDE",
        ">pair_1", "ACDF",
        ">pair_2", "----",
        ">pair_3", "ACDG",
    ]
    assert prot_b["pairedMsa"].splitlines() == [
        ">query", "FGHIJ",
        ">pair_1", "FGHIK",
        ">pair_2", "FGHIL",
        ">pair_3", "-----",
    ]
    assert prot_a["unpairedMsa"].splitlines() == [">query", "ACDE", ">unpaired_0", "ACDH"]
    assert prot_b["unpairedMsa"].splitlines() == [">query", "FGHIJ", ">unpaired_0", "FGHIM"]


def test_boltz2_constraints_templates_and_force_refusal(tmp_path):
    tpl = tmp_path / "target.cif"
    tpl.write_text("data_tpl\n", encoding="utf-8")
    yaml_path = tmp_path / "anchored.yaml"
    yaml_path.write_text(
        yaml.safe_dump({
            "version": 1,
            "sequences": [
                {"protein": {"id": ["A"], "sequence": "ACDE", "msa": "empty", "modifications": [{"position": 2, "ccd": "SEP"}]}},
                {"ligand": {"id": ["B"], "ccd": "ATP"}},
                {"dna": {"id": ["C"], "sequence": "ACGT"}},
            ],
            "constraints": [
                {"pocket": {"binder": "B", "contacts": [["A", 1], ["A", 3]], "max_distance": 6.5, "force": False}},
                {"contact": {"token1": ["A", 2], "token2": ["C", 1], "max_distance": 8.0}},
                {"bond": {"atom1": ["A", 1, "SG"], "atom2": ["B", 1, "C1"]}},
            ],
            "templates": [
                {"cif": str(tpl), "chain_id": "A", "template_id": "T"},
            ],
        }),
        encoding="utf-8",
    )

    af3_job, template_specs = b2_adapter.translate_boltz_yaml_to_af3(yaml_path, seed=13)
    assert template_specs == [f"{tpl}:T@0"]
    # Must omit inline templates when CLI --template is present
    assert "templates" not in af3_job["sequences"][0]["protein"]
    assert af3_job["sequences"][0]["protein"]["modifications"] == [{"ptmType": "SEP", "ptmPosition": 2}]
    assert af3_job["sequences"][1] == {"ligand": {"id": "B", "ccdCodes": ["ATP"]}}
    assert af3_job["bondedAtomPairs"] == [[["A", 1, "SG"], ["B", 1, "C1"]]]
    assert af3_job["constraints"] == [
        {"pocket": {"binder": "B", "contacts": [["A", 1], ["A", 3]], "maxDistance": 6.5}},
        {"contact": {"token1": ["A", 2], "token2": ["C", 1], "maxDistance": 8.0}},
    ]

    # Force constraint must be refused by adapter
    force_yaml = tmp_path / "force.yaml"
    force_yaml.write_text(
        yaml.safe_dump({
            "version": 1,
            "sequences": [{"protein": {"id": ["A"], "sequence": "ACDE", "msa": "empty"}}],
            "constraints": [{"pocket": {"binder": "A", "contacts": [["A", 1]], "force": True}}],
        }),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Force-steered"):
        b2_adapter.translate_boltz_yaml_to_af3(force_yaml)


def test_boltz2_adapter_two_stage_multigpu_and_ranking(tmp_path):
    yamls_dir = tmp_path / "yamls"
    yamls_dir.mkdir()
    (yamls_dir / "cand1.yaml").write_text(
        yaml.safe_dump({"version": 1, "sequences": [{"protein": {"id": ["A"], "sequence": "AGV", "msa": "empty"}}]}),
        encoding="utf-8",
    )
    bundle = tmp_path / "af3am-boltz2"
    bundle.mkdir()
    ccd = tmp_path / "components.cif"
    ccd.write_text("data_ccd\n", encoding="utf-8")

    chains_low = [("A", [("ALA", 70.0), ("GLY", 70.0), ("VAL", 70.0)])]
    chains_high = [("A", [("ALA", 92.0), ("GLY", 92.0), ("VAL", 92.0)])]
    pdb_low = _sample_pdb(chains_low)
    pdb_high = _sample_pdb(chains_high)
    conf_low, summ_low = _cf_boltz2_confidences(chains_low)
    conf_high, summ_high = _cf_boltz2_confidences(chains_high)
    summ_low["ranking_score"] = 0.61
    summ_high["ranking_score"] = 0.94

    calls: list[list[str]] = []

    def fake_run(cmd, check=True, **kwargs):
        calls.append(list(cmd))
        if cmd[0] == "af3-featurise":
            assert "--no-weights" in cmd
            assert "--family=boltz2" in cmd
            assert any(a.startswith("--job=") for a in cmd)
            assert f"--ccd={ccd}" in cmd
        elif cmd[0] == "cf-af3":
            # Direct two-stage mode: NEVER standalone --job!
            assert not any(a.startswith("--job=") for a in cmd)
            assert f"--bundle={bundle}" in cmd
            assert "--family=boltz2" in cmd
            assert "--fold" in cmd and "--fast" in cmd
            assert "--gpus=4" in cmd
            assert "--recycles=3" in cmd
            assert "--steps=25" in cmd
            assert "--samples=2" in cmd
            assert "--msa-draw=pass" in cmd
            assert "--seeds=9" in cmd
            out_arg = next(a.split("=", 1)[1] for a in cmd if a.startswith("--out="))
            out_path = Path(out_arg)
            stem = out_path.stem
            # Emit sample0 (lower score) and sample1 (higher score)
            (out_path.parent / f"{stem}_sample0.pdb").write_text(pdb_low, encoding="utf-8")
            (out_path.parent / f"{stem}_sample0_confidences.json").write_text(json.dumps(conf_low), encoding="utf-8")
            (out_path.parent / f"{stem}_sample0_summary_confidences.json").write_text(json.dumps(summ_low), encoding="utf-8")
            (out_path.parent / f"{stem}_sample1.pdb").write_text(pdb_high, encoding="utf-8")
            (out_path.parent / f"{stem}_sample1_confidences.json").write_text(json.dumps(conf_high), encoding="utf-8")
            (out_path.parent / f"{stem}_sample1_summary_confidences.json").write_text(json.dumps(summ_high), encoding="utf-8")
            (out_path.parent / f"{stem}_ranking_scores.csv").write_text(
                "seed,sample,ranking_score\n9,0,0.61\n9,1,0.94\n", encoding="utf-8",
            )
        return SimpleNamespace(returncode=0)

    out_dir = tmp_path / "native_out"
    flat_dir = tmp_path / "predictions"
    manifest_out = tmp_path / "producer_candidates.json"

    with patch.object(b2_adapter.subprocess, "run", side_effect=fake_run):
        rc = b2_adapter.main([
            "--input-dir", str(yamls_dir),
            "--output-dir", str(out_dir),
            "--flat-output-dir", str(flat_dir),
            "--output-format", "pdb",
            "--recycling-steps", "3",
            "--sampling-steps", "25",
            "--diffusion-samples", "2",
            "--seed", "9",
            "--gpu-count", "4",
            "--bundle", str(bundle),
            "--ccd", str(ccd),
            "--manifest-mode", "complex",
            "--producer-sample", "cand1",
            "--protein-science-contract-revision", "1",
            "--manifest-output", str(manifest_out),
            "--work-dir", str(tmp_path / "work"),
        ])
    assert rc == 0
    assert [c[0] for c in calls] == ["af3-featurise", "cf-af3"]

    # Highest-ranked sample1 must become model_0; NO forged .npz files anywhere!
    assert (flat_dir / "cand1_model_0.pdb").read_text(encoding="utf-8") == pdb_high
    assert (flat_dir / "cand1_model_1.pdb").read_text(encoding="utf-8") == pdb_low
    assert list(tmp_path.rglob("*.npz")) == []

    manifest = json.loads(manifest_out.read_text(encoding="utf-8"))
    assert manifest["schema_name"] == "structure_producer_candidates"
    assert len(manifest["candidates"]) == 2
    assert manifest["candidates"][0]["boltz_native_identity"]["dialect"] == COLABFOLD_CUDA_BOLTZ2_DIALECT
    assert manifest["candidates"][0]["boltz_native_identity"]["provider_revision"] == COLABFOLD_CUDA_BOLTZ2_REVISION


# ---------------------------------------------------------------------------
# Step 5A: Boltz-2 strict scientific identity, persistence & consumer tests
# ---------------------------------------------------------------------------

def test_boltz2_cf_native_identity_pdb_and_cif_and_tamper_rejection():
    chains = [("A", [("ALA", 88.0), ("GLY", 84.0)]), ("B", [("VAL", 79.0), ("LEU", 82.0)])]
    conf, summ = _cf_boltz2_confidences(chains)
    conf_bytes = json.dumps(conf).encode("utf-8")
    summ_bytes = json.dumps(summ).encode("utf-8")

    for ext, struct_text in (("pdb", _sample_pdb(chains)), ("cif", _sample_cif(chains))):
        src_bytes = struct_text.encode("utf-8")
        identity = derive_cf_boltz2_native_identity(
            source=src_bytes,
            structure_name=f"dimer_model_0.{ext}",
            confidences_bytes=conf_bytes,
            summary_bytes=summ_bytes,
            candidate_id="dimer",
            document_id=f"dimer/dimer_model_0.{ext}",
        )
        assert identity["dialect"] == COLABFOLD_CUDA_BOLTZ2_DIALECT
        assert identity["provider_revision"] == COLABFOLD_CUDA_BOLTZ2_REVISION
        assert identity["aligned_error"]["format"] == "confidence_json"
        assert "processed_structure" not in identity

        verified = verify_boltz_native_identity(
            identity,
            source=src_bytes,
            structure_name=f"dimer_model_0.{ext}",
            confidences_bytes=conf_bytes,
            summary_bytes=summ_bytes,
            candidate_id="dimer",
            document_id=f"dimer/dimer_model_0.{ext}",
        )
        assert verified == identity

        # Wrong provider revision rejected
        bad_rev = dict(identity, provider_revision="0000000000000000000000000000000000000000")
        with pytest.raises(ValueError):
            verify_cf_boltz2_native_identity(
                bad_rev,
                source=src_bytes,
                structure_name=f"dimer_model_0.{ext}",
                confidences_bytes=conf_bytes,
                summary_bytes=summ_bytes,
                candidate_id="dimer",
                document_id=f"dimer/dimer_model_0.{ext}",
            )

        # Tampered confidences rejected
        bad_conf = json.dumps({**conf, "atom_plddts": [99.0] * len(conf["atom_plddts"])}).encode("utf-8")
        with pytest.raises(ValueError):
            verify_cf_boltz2_native_identity(
                identity,
                source=src_bytes,
                structure_name=f"dimer_model_0.{ext}",
                confidences_bytes=bad_conf,
                summary_bytes=summ_bytes,
                candidate_id="dimer",
                document_id=f"dimer/dimer_model_0.{ext}",
            )


@pytest.mark.asyncio
async def test_boltz2_cf_full_ingest_and_scientific_consumers(tmp_path):
    chains = [("A", [("ALA", 90.0), ("GLY", 86.0)]), ("B", [("VAL", 80.0), ("LEU", 84.0)])]
    pdb_bytes = _sample_pdb(chains).encode("utf-8")
    conf, summ = _cf_boltz2_confidences(chains)
    conf_bytes = json.dumps(conf).encode("utf-8")
    summ_bytes = json.dumps(summ).encode("utf-8")

    task_dir = tmp_path / "scientific" / "boltz" / "dimer"
    pred_dir = task_dir / "predictions"
    pred_dir.mkdir(parents=True)
    (pred_dir / "dimer_model_0.pdb").write_bytes(pdb_bytes)
    (pred_dir / "dimer_model_0_confidences.json").write_bytes(conf_bytes)
    (pred_dir / "dimer_model_0_summary_confidences.json").write_bytes(summ_bytes)

    manifest = b2_adapter.build_cf_boltz2_producer_manifest(
        predictions_dir=pred_dir,
        manifest_mode="complex",
        producer_sample="dimer",
        protein_science_contract_revision=1,
    )
    (task_dir / "producer_candidates.json").write_text(json.dumps(manifest), encoding="utf-8")

    params = {"complex_name": "dimer", "use_colabfold_cuda": True}
    task_entry = {
        "namespace": "dimer",
        "owner": "BoltzFromComplex",
        "metadata": None,
        "input_sha256": hashlib.sha256(b"dimer").hexdigest(),
    }
    authority = {
        "schema_name": LAUNCH_AUTHORITY_KEY,
        "schema_version": 1,
        "job_id": "job-cf-b2",
        "attempt": 0,
        "result_root": str(tmp_path),
        "request_sha256": request_digest(params),
        "tasks": [task_entry],
        "input_files": {},
        "model_id": "boltz2",
        "mode": "complex",
    }
    launch_sha = auth_digest(canonical_json_bytes(authority))
    (tmp_path / "scientific" / "boltz_workflow_inventory.json").write_bytes(
        canonical_json_bytes({
            "schema_name": "boltz_workflow_inventory",
            "schema_version": 1,
            "job_id": "job-cf-b2",
            "attempt": 0,
            "result_root": str(tmp_path),
            "launch_sha256": launch_sha,
            "tasks": [task_entry],
        })
    )
    (task_dir / "boltz_task_binding.json").write_bytes(
        canonical_json_bytes({
            "schema_name": "boltz_task_binding",
            "schema_version": 1,
            "job_id": "job-cf-b2",
            "attempt": 0,
            "result_root": str(tmp_path),
            "launch_sha256": launch_sha,
            "task": task_entry,
        })
    )

    factory, engine = await setup_db(tmp_path)
    try:
        async with factory() as session:
            db_job = Job(
                id="job-cf-b2",
                name="cf-boltz2-dimer",
                model_id="boltz2",
                mode="complex",
                status="completed",
                params=params,
                output_dir=str(tmp_path),
                retry_count=0,
                provenance={
                    "core_protein_scientific_contract": 1,
                    LAUNCH_AUTHORITY_KEY: authority,
                },
            )
            session.add(db_job)
            await session.commit()

            count = await ingest_verified_boltz(db_job, tmp_path, session, commit=True)
            assert count == 1
            # Replay idempotency
            assert await ingest_verified_boltz(db_job, tmp_path, session, commit=True) == 0

            design = await session.scalar(select(Design).where(Design.job_id == db_job.id))
            assert design is not None
            assert design.aligned_error_format == "confidence_json"
            assert design.aligned_error_key == "pae"

            # Verify consumer document, scalars, residue pLDDT, chain metrics, and PAE
            doc = await boltz_scientific_document(design, session)
            assert doc is not None and doc.sourceKind == "pdb"

            verified = await verified_boltz_design(design, session)
            metrics_by_key = {m["metric_key"]: m for m in verified["block"]["metrics"]}
            assert metrics_by_key["ptm"]["state"] == "ok" and metrics_by_key["ptm"]["value"] == pytest.approx(0.83)
            assert metrics_by_key["complex_plddt"]["state"] == "ok" and metrics_by_key["complex_plddt"]["value"] == pytest.approx(0.85)
            assert metrics_by_key["iptm"]["state"] == "ok" and metrics_by_key["iptm"]["value"] == pytest.approx(0.64)
            for unavail_key in COLABFOLD_CUDA_BOLTZ2_UNAVAILABLE_SCALARS:
                assert metrics_by_key[unavail_key]["state"] == "unavailable"
                assert metrics_by_key[unavail_key]["reason_code"] == "not_reported"
                assert metrics_by_key[unavail_key]["value"] is None

            # Verify fast publication reader matches
            def reader(artifact, *, index=None):
                parsed = json.loads(Path(artifact["path"]).read_text(encoding="utf-8"))
                if index is not None:
                    list_key, id_key = index
                    return {row[id_key]: row for row in parsed[list_key]}
                return parsed

            pub_records = boltz_scalar_records_from_publication(design, db_job, reader)
            assert {m["metric_key"]: m["state"] for m in pub_records} == {
                k: v["state"] for k, v in metrics_by_key.items()
            }

            res_metric = await boltz_compute_native_metric(design, "residue_plddt", session)
            assert res_metric.status == "ok"
            assert res_metric.values == pytest.approx([0.90, 0.86, 0.80, 0.84])

            chain_metric = await boltz_compute_native_metric(design, "chain_metrics", session)
            assert chain_metric.status == "ok"
            assert chain_metric.chains_ptm == {"0": pytest.approx(0.81), "1": pytest.approx(0.77)}
            assert chain_metric.pair_chains_iptm["0"]["1"] == pytest.approx(0.64)

            pae_result, pae_status, _ = await boltz_compute_pae(design, {"max_size": 10}, session)
            assert pae_status["status"] == "ok"
            assert pae_result["native_shape"] == [4, 4]
            assert pae_result["pae_matrix"][0][1] == pytest.approx(2.5)

            # Tamper test: corrupt untouched confidences JSON -> consumer refuses cleanly
            (pred_dir / "dimer_model_0_confidences.json").write_text('{"corrupt": true}', encoding="utf-8")
            tampered_res = await boltz_compute_native_metric(design, "residue_plddt", session)
            assert tampered_res.status == "unavailable"
            tampered_pae, tampered_pae_status, _ = await boltz_compute_pae(design, {"max_size": 10}, session)
            assert tampered_pae_status["status"] == "unavailable"
    finally:
        await engine.dispose()


def test_publish_boltz_samples_and_align_boltz_cf_dialect(tmp_path):
    chains = [
        ("A", [("ALA", 88.0), ("GLY", 86.0), ("VAL", 85.0)]),
        ("B", [("LEU", 82.0), ("ILE", 80.0), ("SER", 84.0)]),
    ]
    pdb_text = _sample_pdb(chains)
    conf, summ = _cf_boltz2_confidences(chains)

    inputs_dir = tmp_path / "yamls"
    inputs_dir.mkdir()
    (inputs_dir / "fold_1_seq_2.yaml").write_text("version: 1\nsequences: []\n", encoding="utf-8")

    native_root = tmp_path / "native"
    cand_dir = native_root / "fold_1_seq_2"
    cand_dir.mkdir(parents=True)
    (cand_dir / "fold_1_seq_2_model_0.pdb").write_text(pdb_text, encoding="utf-8")
    (cand_dir / "fold_1_seq_2_model_0_confidences.json").write_text(json.dumps(conf), encoding="utf-8")
    (cand_dir / "fold_1_seq_2_model_0_summary_confidences.json").write_text(json.dumps(summ), encoding="utf-8")

    pub_dir = tmp_path / "predictions"
    rows = publish_boltz_samples.publish_samples(native_root, pub_dir, inputs_dir)
    assert len(rows) == 1
    assert rows[0]["dialect"] == COLABFOLD_CUDA_BOLTZ2_DIALECT
    assert rows[0]["confidence_present"] is True
    assert rows[0]["pae_present"] is True
    assert (pub_dir / "fold_1_seq_2_model_0_boltzpred.pdb").is_file()
    assert (pub_dir / "fold_1_seq_2_model_0_boltzpred_confidences.json").is_file()
    pub_json = json.loads((pub_dir / "fold_1_seq_2_model_0_boltzpred.json").read_text(encoding="utf-8"))
    assert pub_json["dialect"] == COLABFOLD_CUDA_BOLTZ2_DIALECT
    assert pub_json["complex_plddt"] == pytest.approx(summ["mean_plddt"] / 100.0)
    assert pub_json["complex_pde"] is None
    assert pub_json["confidence_score"] is None

    # Align against design PDB
    design_dir = tmp_path / "designs"
    design_dir.mkdir()
    design_pdb = design_dir / "fold_1_seq_2.pdb"
    design_pdb.write_text(pdb_text, encoding="utf-8")

    align_mod = _load_script("align_boltz_mod", SCRIPTS_DIR / "align_boltz.py")
    aligned_dir = tmp_path / "aligned"
    aligned_dir.mkdir()
    boltz_pdb = pub_dir / "fold_1_seq_2_model_0_boltzpred.pdb"
    name, rmsd, err = align_mod.align_structures((
        design_pdb,
        boltz_pdb,
        aligned_dir / boltz_pdb.name,
        pub_dir / f"{boltz_pdb.stem}.json",
        aligned_dir / f"{boltz_pdb.stem}.json",
        pub_dir / f"{boltz_pdb.stem}.pae.npz",
        aligned_dir / f"{boltz_pdb.stem}.pae.npz",
        1,
        2,
        "binder",
        "A",
        "B",
        "flexible",
        None,
    ))
    assert err is None
    assert rmsd == pytest.approx(0.0, abs=1e-3)
    aligned_meta = json.loads((aligned_dir / f"{boltz_pdb.stem}.json").read_text(encoding="utf-8"))
    assert aligned_meta["dialect"] == COLABFOLD_CUDA_BOLTZ2_DIALECT
    assert aligned_meta["boltz_ptm"] == pytest.approx(0.83)
    assert aligned_meta["boltz_ptm_interface"] == pytest.approx(0.64)
    assert aligned_meta["boltz_plddt"] == pytest.approx(round(summ["mean_plddt"] / 100.0, 3))
    assert aligned_meta["boltz_pde"] is None
    assert aligned_meta["boltz_pde_interface"] is None
    assert aligned_meta["boltz_conf_score"] is None
    assert aligned_meta["boltz_plddt_interface"] is None
    assert aligned_meta["aligned_error_format"] == "confidence_json"
    assert aligned_meta["aligned_error_key"] == "pae"
    assert (aligned_dir / aligned_meta["aligned_error_artifact"]).is_file()
    # Confidences JSON must live in aligned/aligned_error/, never polluting aligned/*.json!
    assert [p.name for p in aligned_dir.glob("*.json")] == [f"{boltz_pdb.stem}.json"]


# ---------------------------------------------------------------------------
# Step 5C: ESMFold2/2.1 adapter, normalization & strict consumer tests
# ---------------------------------------------------------------------------

def test_esmfold2_cf_adapter_cli_a3m_receipt_and_multigpu(tmp_path, monkeypatch):
    msa_src = tmp_path / "dirty.a3m"
    msa_src.write_bytes(b"#3\t1\n>\nA.G V\x00\n>\nA.G.A\n")
    request = {
        "core_protein_scientific_contract": 1,
        "sequence": "AGV",
        "sequence_name": "pep",
        "msa_path": "/requested/dirty.a3m",
        "model_variant": "fast",
        "num_loops": 3,
        "num_sampling_steps": 10,
        "num_diffusion_samples": 2,
        "seed": 11,
    }
    argv, receipt = compile_workflow_request(request, {"/requested/dirty.a3m": str(msa_src)})
    out_dir = tmp_path / "esmfold2_results"
    out_dir.mkdir()
    # Replace output dir in argv/receipt to point to tmp_path/esmfold2_results
    idx = argv.index("--output-dir")
    argv[idx + 1] = str(out_dir)
    receipt["argv"] = list(argv)
    receipt_path = out_dir / "effective_settings.json"
    receipt_path.write_text(json.dumps(receipt, allow_nan=False, sort_keys=True), encoding="utf-8")

    weights_dir = tmp_path / "cf_weights"
    (weights_dir / "af3am-esmfold2_1_fast").mkdir(parents=True)
    (weights_dir / "af3am-esmc").mkdir(parents=True)
    ccd = tmp_path / "components.cif"
    ccd.write_text("data_ccd\n", encoding="utf-8")

    chains = [("A", [("ALA", 84.0), ("GLY", 88.0), ("VAL", 86.0)])]
    pdb_text = _sample_pdb(chains)
    ef2_conf = {
        "pae": [[0.2, 1.1, 2.0], [1.1, 0.2, 1.3], [2.0, 1.3, 0.2]],
        "contact_probs": [[0.9, 0.4, 0.1], [0.4, 0.9, 0.4], [0.1, 0.4, 0.9]],
        "token_plddts": [84.0, 88.0, 86.0],
        "token_chain_ids": ["A", "A", "A"],
        "token_res_ids": [1, 2, 3],
    }
    ef2_summ = {
        "chain_ptm": [0.71],
        "chain_pair_iptm": [[0.71]],
        "chain_pair_pae_min": [[0.2]],
        "chain_plddt": [86.0],
        "ptm": 0.71,
        "iptm": None,
        "mean_plddt": 86.0,
    }

    calls: list[list[str]] = []
    seen_job_json: dict = {}
    seen_a3m_text: list[str] = []

    def fake_run(cmd, check=True, **kwargs):
        calls.append(list(cmd))
        if cmd[0] == "ef2-featurise":
            assert f"--fold-bundle={weights_dir / 'af3am-esmfold2_1_fast'}" in cmd
            job_arg = next(a.split("=", 1)[1] for a in cmd if a.startswith("--job="))
            seen_job_json.update(json.loads(Path(job_arg).read_text(encoding="utf-8")))
            a3m_arg = next(a.split("=", 1)[1] for a in cmd if a.startswith("--a3m="))
            seen_a3m_text.append(Path(a3m_arg).read_text(encoding="utf-8"))
        elif cmd[0] == "cf-ef2":
            assert not any(a.startswith("--job=") for a in cmd)
            assert f"--fold-bundle={weights_dir / 'af3am-esmfold2_1_fast'}" in cmd
            assert f"--esmc-bundle={weights_dir / 'af3am-esmc'}" in cmd
            assert "--gpus=2" in cmd
            assert "--passes=4" in cmd
            assert "--steps=10" in cmd
            out_arg = next(a.split("=", 1)[1] for a in cmd if a.startswith("--out="))
            out_pdb = Path(out_arg)
            assert out_pdb.suffix == ".pdb"
            out_pdb.write_text(pdb_text, encoding="utf-8")
            (out_pdb.parent / f"{out_pdb.stem}_confidences.json").write_text(json.dumps(ef2_conf), encoding="utf-8")
            (out_pdb.parent / f"{out_pdb.stem}_summary_confidences.json").write_text(json.dumps(ef2_summ), encoding="utf-8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setenv("BMS_ESMFOLD2_EFFECTIVE_SETTINGS", str(receipt_path))
    monkeypatch.setenv("BMS_CF_ESMFOLD2_GPU_COUNT", "2")
    monkeypatch.setenv("BMS_CF_WEIGHTS_DIR", str(weights_dir))
    monkeypatch.setenv("BMS_CF_CCD_PATH", str(ccd))

    with patch.object(ef2_adapter.subprocess, "run", side_effect=fake_run):
        rc = ef2_adapter.main(argv)
    assert rc == 0
    assert [c[0] for c in calls] == ["ef2-featurise", "cf-ef2", "cf-ef2"]
    # Seeds increment deterministically: 11, 12
    assert "--seed=11" in calls[1]
    assert "--seed=12" in calls[2]
    # Inline alignments stripped from AF3 JSON!
    prot = seen_job_json["sequences"][0]["protein"]
    assert "unpairedMsa" not in prot and "pairedMsa" not in prot and "templates" not in prot
    # CLI A3M sanitized cleanly
    assert seen_a3m_text == [">seq_0\nAGV\n>seq_1\nAGA\n"]

    # Output directory has ZERO stray files
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 2
    assert manifest["workflow"] == "esmfold2"
    assert manifest["sample_count"] == 2
    assert sorted(p.name for p in out_dir.iterdir()) == [
        "effective_settings.json",
        "manifest.json",
        "pep_000.confidence.npz",
        "pep_000.metrics.json",
        "pep_000.pdb",
        "pep_001.confidence.npz",
        "pep_001.metrics.json",
        "pep_001.pdb",
        "summary.tsv",
    ]
    m0 = json.loads((out_dir / "pep_000.metrics.json").read_text(encoding="utf-8"))
    assert m0["scalar_dialect"] == "colabfold_cuda_ef2_v1"
    assert m0["confidence_dialect"] == "colabfold_cuda_ef2_v1"
    assert m0["plddt_mean"] == pytest.approx(0.86)
    assert m0["pdb"] == "pep_000.pdb"
    assert "cif" not in m0
    with np.load(out_dir / "pep_000.confidence.npz", allow_pickle=False) as z:
        assert z["sample_id"].item() == "pep_000"
        assert z["plddt"].tolist() == pytest.approx([0.84, 0.88, 0.86], abs=1e-5)
        assert z["pae"].shape == (3, 3)

    # Tampered staged MSA bytes must fail SHA-256 verification!
    msa_src.write_bytes(b">q\nAGV\n>h\nAGG\n")
    with pytest.raises(ef2_adapter.ESMFold2InputError, match="hash disagrees"):
        ef2_adapter.main(argv)


@pytest.mark.asyncio
async def test_esmfold2_cf_full_ingest_and_scientific_consumers(tmp_path):
    assert "colabfold_cuda_ef2_v1" in ACCEPTED_SCALAR_DIALECTS
    assert "colabfold_cuda_ef2_v1" in ACCEPTED_CONFIDENCE_DIALECTS

    out_root = tmp_path / "job_out"
    res_dir = out_root / "final" / "esmfold2" / "pep" / "esmfold2_results"
    res_dir.mkdir(parents=True)

    # Build a real receipt via compile_workflow_request
    requested_params = {
        "sequence": "AGV",
        "sequence_name": "pep",
        "model_variant": "fast",
        "num_loops": 2,
        "num_sampling_steps": 10,
        "num_diffusion_samples": 1,
        "seed": 5,
    }
    argv, receipt = compile_workflow_request(
        {"core_protein_scientific_contract": 1, **requested_params},
        {},
    )
    (res_dir / "effective_settings.json").write_text(
        json.dumps(receipt, allow_nan=False, sort_keys=True), encoding="utf-8",
    )

    # Emit PDB with per-atom B-factors on 0..100 scale
    chains = [("A", [("ALA", 84.0), ("GLY", 88.0), ("VAL", 86.0)])]
    (res_dir / "pep_000.pdb").write_text(_sample_pdb(chains), encoding="utf-8")
    np.savez_compressed(
        res_dir / "pep_000.confidence.npz",
        sample_id=np.asarray("pep_000"),
        plddt=np.asarray([0.84, 0.88, 0.86], dtype=np.float32),
        pae=np.asarray([[0.2, 1.5, 2.5], [1.5, 0.2, 1.2], [2.5, 1.2, 0.2]], dtype=np.float32),
        residue_index=np.asarray([1, 2, 3], dtype=np.int32),
        entity_id=np.asarray([0, 0, 0], dtype=np.int32),
    )
    metrics = {
        "sample_id": "pep_000",
        "sequence_name": "pep",
        "sequence_length": 3,
        "total_polymer_residues": 3,
        "component_count": 1,
        "components": [{"type": "protein", "id": "A", "sequence_length": 3}],
        "model_variant": "fast",
        "model_id_or_path": "biohub/ESMFold2.1-Fast",
        "local_files_only": True,
        "num_loops": 2,
        "num_sampling_steps": 10,
        "num_diffusion_samples": 1,
        "seed": 5,
        "device": "cuda",
        "plddt_mean": 0.86,
        "ptm": 0.72,
        "iptm": None,
        "pdb": "pep_000.pdb",
        "scalar_dialect": "colabfold_cuda_ef2_v1",
        "scalar_states": {"plddt_mean": "ok", "ptm": "ok", "iptm": "unavailable"},
        "confidence_dialect": "colabfold_cuda_ef2_v1",
        "confidence_states": {"plddt": "retained", "pae": "retained"},
        "native_confidence": "pep_000.confidence.npz",
    }
    (res_dir / "pep_000.metrics.json").write_text(json.dumps(metrics, sort_keys=True), encoding="utf-8")
    (res_dir / "manifest.json").write_text(
        json.dumps({
            "schema_version": 2,
            "workflow": "esmfold2",
            "sample_count": 1,
            "sequence_name": "pep",
            "sequence_length": 3,
            "samples": [{"sample_id": "pep_000", "pdb": "pep_000.pdb", "metrics": "pep_000.metrics.json", **metrics}],
        }, sort_keys=True),
        encoding="utf-8",
    )

    factory, engine = await setup_db(tmp_path)
    try:
        async with factory() as session:
            db_job = Job(
                id="job-cf-ef2",
                name="cf-ef2-pep",
                model_id="esmfold2",
                mode="predict",
                status="completed",
                params=requested_params,
                output_dir=str(out_root),
                provenance={
                    "core_protein_scientific_contract": 1,
                    "core_protein_requested_params": requested_params,
                },
            )
            session.add(db_job)
            await session.commit()

            created = await ingest_esmfold2_results(db_job.id, out_root, session, db_job, commit=True)
            assert created == 1

            design = await session.scalar(select(Design).where(Design.job_id == db_job.id))
            assert design is not None
            assert design.pdb_path.endswith("pep_000.pdb")
            assert design.plddt_overall == pytest.approx(86.0)
            assert design.ptm == pytest.approx(0.72)

            doc = await ef2_scientific_document(design, session)
            assert doc is not None and doc.sourceKind == "pdb"

            verified = await verified_esmfold2_design(design, session)
            by_key = {m["metric_key"]: m for m in verified["block"]["metrics"]}
            assert by_key["plddt"]["state"] == "ok" and by_key["plddt"]["value"] == pytest.approx(0.86)
            assert by_key["ptm"]["state"] == "ok" and by_key["ptm"]["value"] == pytest.approx(0.72)
            assert by_key["iptm"]["state"] == "unavailable"

            def reader(artifact, *, index=None):
                parsed = json.loads(Path(artifact["path"]).read_text(encoding="utf-8"))
                if index is not None:
                    list_key, id_key = index
                    return {row[id_key]: row for row in parsed[list_key]}
                return parsed

            pub_metrics = ef2_scalar_records_from_publication(design, db_job, reader)
            assert {m["metric_key"]: m["state"] for m in pub_metrics} == {
                k: v["state"] for k, v in by_key.items()
            }

            res_metric = await ef2_compute_native_metric(design, "residue_plddt", session)
            assert res_metric.status == "ok"
            assert res_metric.document.sourceKind == "pdb"
            assert res_metric.values == pytest.approx([0.84, 0.88, 0.86])

            pae_result, pae_status, _ = await ef2_compute_pae(design, {"max_size": 10}, session)
            assert pae_status["status"] == "ok"
            assert pae_result["native_shape"] == [3, 3]
            assert pae_result["pae_matrix"][0][1] == pytest.approx(1.5)

            # Stray undeclared PDB in esmfold2_results must fail inventory check!
            stray = res_dir / "stray_extra.pdb"
            stray.write_text("ATOM\n", encoding="utf-8")
            with pytest.raises(CandidateIntegrityError, match="inventory differs"):
                prepare_esmfold2_publication(db_job, res_dir, [])
            stray.unlink()
    finally:
        await engine.dispose()


def test_normalize_esmfold2_validation_accepts_pdb_and_rejects_stray(tmp_path):
    normalizer = _load_script("normalize_ef2_mod", SCRIPTS_DIR / "normalize_esmfold2_validation.py")
    design = tmp_path / "designs" / "cand.pdb"
    design.parent.mkdir()
    chains = [("A", [("ALA", 85.0), ("GLY", 87.0)])]
    design.write_text(_sample_pdb(chains), encoding="utf-8")

    raw = tmp_path / "raw" / "cand"
    raw.mkdir(parents=True)
    (raw / "cand_000.pdb").write_text(_sample_pdb(chains), encoding="utf-8")
    np.savez_compressed(raw / "cand_000.confidence.npz", sample_id=np.asarray("cand_000"), plddt=np.asarray([0.85, 0.87]))
    metric = {
        "sample_id": "cand_000",
        "sequence_name": "cand",
        "pdb": "cand_000.pdb",
        "plddt_mean": 0.86,
        "ptm": 0.71,
        "scalar_dialect": "colabfold_cuda_ef2_v1",
        "confidence_dialect": "colabfold_cuda_ef2_v1",
        "native_confidence": "cand_000.confidence.npz",
    }
    (raw / "cand_000.metrics.json").write_text(json.dumps(metric), encoding="utf-8")
    (raw / "manifest.json").write_text(
        json.dumps({
            "schema_version": 2,
            "workflow": "esmfold2",
            "sequence_name": "cand",
            "sample_count": 1,
            "samples": [{**metric, "metrics": "cand_000.metrics.json"}],
        }),
        encoding="utf-8",
    )

    out = tmp_path / "normalized"
    out.mkdir()
    records = normalizer.normalize_design(design, raw.parent, out)
    assert len(records) == 1
    assert records[0]["predicted_pdb"] == "cand_000_esmfold2.pdb"
    assert records[0]["predicted_cif"] is None
    assert (out / "cand_000_esmfold2.pdb").is_file()
    assert (out / "cand_000_esmfold2.confidence.npz").is_file()

    # Stray undeclared PDB rejected
    (raw / "cand_001.pdb").write_text("END\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Unlisted"):
        normalizer.normalize_design(design, raw.parent, tmp_path / "norm2")


def test_nextflow_modules_wire_colabfold_cuda_fast_paths():
    boltz_nf = (ROOT / "modules" / "boltz.nf").read_text(encoding="utf-8")
    sp_nf = (ROOT / "modules" / "structure_prediction.nf").read_text(encoding="utf-8")
    ef2_nf = (ROOT / "modules" / "esmfold2.nf").read_text(encoding="utf-8")

    assert "run_cf_boltz2_adapter.py" in boltz_nf and "run_boltz_wrapper.py" in boltz_nf
    assert "boltz_gpu_count" in boltz_nf
    assert sp_nf.count("run_cf_boltz2_adapter.py") >= 4
    assert "run_boltz_wrapper.py" in sp_nf
    assert "run_cf_esmfold2_adapter.py" in ef2_nf and "run_esmfold2_inference.py" in ef2_nf
    assert "esmfold2_gpu_count" in ef2_nf
    assert "*.{cif,pdb}" in ef2_nf


@pytest.mark.asyncio
async def test_boltz2_cf_protein_ligand_atom_tokens_and_consumers(tmp_path):
    """Verify mixed polymer + HETATM ligand atomized tokens work end-to-end without fake NPZs."""
    protein_pdb = _sample_pdb([("A", [("ALA", 91.0), ("GLY", 89.0)])]).splitlines()
    # Insert 2-atom HETATM ligand on chain B before END
    lig_lines = [
        "HETATM    9  C1  LIG B   1      12.000   0.000   0.000  1.00 74.00           C",
        "HETATM   10  O1  LIG B   1      13.200   0.000   0.000  1.00 78.00           O",
    ]
    pdb_text = "\n".join(protein_pdb[:-1] + lig_lines + ["END"]) + "\n"
    pdb_bytes = pdb_text.encode("utf-8")

    # 2 polymer tokens (chain A res 1,2) + 2 atomized ligand tokens (chain B res 1,1) = 4 tokens; 10 atoms total
    conf = {
        "atom_chain_ids": ["A"] * 8 + ["B"] * 2,
        "atom_plddts": [91.0] * 4 + [89.0] * 4 + [74.0, 78.0],
        "contact_probs": [[0.2] * 4 for _ in range(4)],
        "pae": [[0.3 if i == j else 2.2 for j in range(4)] for i in range(4)],
        "token_chain_ids": ["A", "A", "B", "B"],
        "token_res_ids": [1, 2, 1, 1],
    }
    summ = {
        "chain_ids": ["A", "A", "B", "B"],
        "chain_ptm": [0.85, 0.72],
        "chain_pair_iptm": [[0.85, 0.68], [0.68, 0.72]],
        "chain_pair_max_contact": [[0.2, 0.5], [0.5, 0.2]],
        "chain_pair_pae_min": [[0.3, 2.2], [2.2, 0.3]],
        "chain_plddt": [90.0, 76.0],
        "ptm": 0.80,
        "iptm": 0.68,
        "chain_iptm": [0.68, 0.68],
        "mean_plddt": 87.2,
        "ranking_score": 0.82,
        "fraction_disordered": 0.0,
        "has_clash": 0.0,
    }
    task_dir = tmp_path / "scientific" / "boltz" / "protlig"
    pred_dir = task_dir / "predictions"
    pred_dir.mkdir(parents=True)
    (pred_dir / "protlig_model_0.pdb").write_bytes(pdb_bytes)
    (pred_dir / "protlig_model_0_confidences.json").write_text(json.dumps(conf), encoding="utf-8")
    (pred_dir / "protlig_model_0_summary_confidences.json").write_text(json.dumps(summ), encoding="utf-8")

    manifest = b2_adapter.build_cf_boltz2_producer_manifest(
        predictions_dir=pred_dir,
        manifest_mode="complex",
        producer_sample="protlig",
        protein_science_contract_revision=1,
    )
    (task_dir / "producer_candidates.json").write_text(json.dumps(manifest), encoding="utf-8")
    params = {"complex_name": "protlig", "use_colabfold_cuda": True}
    task_entry = {
        "namespace": "protlig",
        "owner": "BoltzFromComplex",
        "metadata": None,
        "input_sha256": hashlib.sha256(b"protlig").hexdigest(),
    }
    authority = {
        "schema_name": LAUNCH_AUTHORITY_KEY,
        "schema_version": 1,
        "job_id": "job-cf-protlig",
        "attempt": 0,
        "result_root": str(tmp_path),
        "request_sha256": request_digest(params),
        "tasks": [task_entry],
        "input_files": {},
        "model_id": "boltz2",
        "mode": "complex",
    }
    launch_sha = auth_digest(canonical_json_bytes(authority))
    (tmp_path / "scientific" / "boltz_workflow_inventory.json").write_bytes(
        canonical_json_bytes({
            "schema_name": "boltz_workflow_inventory",
            "schema_version": 1,
            "job_id": "job-cf-protlig",
            "attempt": 0,
            "result_root": str(tmp_path),
            "launch_sha256": launch_sha,
            "tasks": [task_entry],
        })
    )
    (task_dir / "boltz_task_binding.json").write_bytes(
        canonical_json_bytes({
            "schema_name": "boltz_task_binding",
            "schema_version": 1,
            "job_id": "job-cf-protlig",
            "attempt": 0,
            "result_root": str(tmp_path),
            "launch_sha256": launch_sha,
            "task": task_entry,
        })
    )

    factory, engine = await setup_db(tmp_path)
    try:
        async with factory() as session:
            db_job = Job(
                id="job-cf-protlig",
                name="cf-boltz2-protlig",
                model_id="boltz2",
                mode="complex",
                status="completed",
                params=params,
                output_dir=str(tmp_path),
                retry_count=0,
                provenance={
                    "core_protein_scientific_contract": 1,
                    LAUNCH_AUTHORITY_KEY: authority,
                },
            )
            session.add(db_job)
            await session.commit()
            assert await ingest_verified_boltz(db_job, tmp_path, session, commit=True) == 1
            design = await session.scalar(select(Design).where(Design.job_id == db_job.id))
            res_metric = await boltz_compute_native_metric(design, "residue_plddt", session)
            assert res_metric.status == "ok"
            assert res_metric.metric == "token_plddt"
            assert res_metric.values == pytest.approx([0.91, 0.89, 0.74, 0.78])
            pae_result, pae_status, _ = await boltz_compute_pae(design, {"max_size": 10}, session)
            assert pae_status["status"] == "ok"
            assert pae_result["native_shape"] == [4, 4]
    finally:
        await engine.dispose()


def test_esmfold2_non_cf_pdb_rejected_for_bfactor_reading():
    from services.esmfold2_scientific_consumer import SCALAR_DIALECT, _cif_residue_confidence
    selected = {
        "source_kind": "pdb",
        "payload": {"scalar_dialect": SCALAR_DIALECT},
        "snapshots": {"structure": _sample_pdb([("A", [("ALA", 85.0)])]).encode("utf-8")},
        "artifacts": {"structure": {"sha256": "0" * 64}},
        "block": {"candidate_id": "c", "document_id": "d"},
    }
    with pytest.raises(ValueError, match="unverified_esmfold2_pdb_confidence_dialect"):
        _cif_residue_confidence(selected)
