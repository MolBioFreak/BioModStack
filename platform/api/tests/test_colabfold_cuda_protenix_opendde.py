"""Unit and contract tests for Protenix v2 & OpenDDE v2 colabfold-cuda fast paths."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
LIB_DIR = SCRIPTS_DIR / "lib"
API_DIR = REPO_ROOT / "platform" / "api"
for _p in (str(REPO_ROOT), str(SCRIPTS_DIR), str(LIB_DIR), str(API_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cf_af3_common as cf_common
import run_cf_opendde_adapter as cf_opendde
import run_cf_protenix_adapter as cf_protenix
import align_opendde
import align_protenix
import prepare_opendde_msa
import write_structure_producer_manifest as manifest_writer
from services import aligned_error_utils as ae_utils
from services import opendde_scientific_consumer as opendde_consumer
from services import protenix_scientific_consumer as protenix_consumer
from services.core_protein_execution_settings import resolve_opendde_execution_settings


def _build_cf_af3_cif(
    *,
    name: str = "tiny",
    include_ligand: bool = False,
    b_factor: float = 88.50,
    include_auth_atom_comp: bool = False,
) -> bytes:
    """Emit an untouched cf-af3-style mmCIF (omitting auth_atom_id/auth_comp_id by default)."""
    lines = [
        f"data_{name}",
        "#",
        f"_entry.id {name}",
        "#",
        "loop_",
        "_entity.id",
        "_entity.type",
        "1 polymer",
    ]
    if include_ligand:
        lines.append("2 non-polymer")
    lines.extend([
        "#",
        "loop_",
        "_entity_poly.entity_id",
        "_entity_poly.type",
        "1 polypeptide(L)",
        "#",
        "loop_",
        "_struct_asym.id",
        "_struct_asym.entity_id",
        "A 1",
    ])
    if include_ligand:
        lines.append("B 2")
    lines.extend([
        "#",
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
    ])
    if include_auth_atom_comp:
        lines.extend(["_atom_site.auth_atom_id", "_atom_site.auth_comp_id"])

    atoms = [
        ("ATOM", 1, "N", "N", "ALA", "A", "1", "1", 0.0, 0.0, 0.0, 1),
        ("ATOM", 2, "C", "CA", "ALA", "A", "1", "1", 1.5, 0.0, 0.0, 1),
        ("ATOM", 3, "C", "CB", "ALA", "A", "1", "1", 2.0, 1.5, 0.0, 1),
        ("ATOM", 4, "N", "N", "GLY", "A", "1", "2", 3.0, 0.0, 0.0, 2),
        ("ATOM", 5, "C", "CA", "GLY", "A", "1", "2", 4.5, 0.0, 0.0, 2),
    ]
    if include_ligand:
        atoms.extend([
            ("HETATM", 6, "C", "C1", "LIG", "B", "2", ".", 8.0, 0.0, 0.0, 1),
            ("HETATM", 7, "O", "O1", "LIG", "B", "2", ".", 9.2, 0.0, 0.0, 1),
        ])
    for grp, aid, elem, aname, comp, asym, ent, lseq, x, y, z, aseq in atoms:
        row = f"{grp} {aid} {elem} {aname} . {comp} {asym} {ent} {lseq} ? {x:.3f} {y:.3f} {z:.3f} 1.00 {b_factor:.2f} {aseq} {asym} 1"
        if include_auth_atom_comp:
            row += f" {aname} {comp}"
        lines.append(row)
    lines.append("#")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _build_cf_af3_jsons(*, include_ligand: bool = False, atom_plddt: float = 88.5, omit_iptm: bool = False) -> tuple[bytes, bytes]:
    n_atoms = 7 if include_ligand else 5
    token_chains = ["A", "A", "B", "B"] if include_ligand else ["A", "A"]
    token_res = [1, 2, 1, 1] if include_ligand else [1, 2]
    n_tok = len(token_chains)
    conf = {
        "atom_chain_ids": (["A"] * 5 + ["B", "B"]) if include_ligand else ["A"] * 5,
        "atom_plddts": [atom_plddt] * n_atoms,
        "contact_probs": [[0.9 if i == j else 0.1 for j in range(n_tok)] for i in range(n_tok)],
        "pae": [[0.5 if i == j else 2.5 for j in range(n_tok)] for i in range(n_tok)],
        "token_chain_ids": token_chains,
        "token_res_ids": token_res,
    }
    summary: dict = {
        "chain_ids": token_chains,
        "chain_pair_iptm": [[0.7, 0.5], [0.5, 0.6]] if include_ligand else [[0.7]],
        "chain_plddt": [88.5, 80.0] if include_ligand else [88.5],
        "chain_ptm": [0.7, 0.6] if include_ligand else [0.7],
        "ptm": 0.72,
        "ranking_score": 0.68,
        "fraction_disordered": 0.15,
        "has_clash": 0.0,
        "mean_plddt": 88.5,
    }
    if not omit_iptm:
        summary["iptm"] = 0.55 if include_ligand else 0.0
    return (
        json.dumps(conf, indent=2).encode("utf-8"),
        json.dumps(summary, indent=2).encode("utf-8"),
    )


# ---------------------------------------------------------------------------
# 1. cf_af3_common: A3M sanitization, AF3 conversion, recycles, multi-GPU trap
# ---------------------------------------------------------------------------

def test_cycles_to_recycles_off_by_one():
    assert cf_common.cycles_to_recycles(10) == 9
    assert cf_common.cycles_to_recycles(1) == 0
    with pytest.raises(ValueError):
        cf_common.cycles_to_recycles(0)


def test_a3m_sanitization_ephemeral_and_preserves_source_file(tmp_path):
    raw_bytes = b">query\nACDE FGH\x00\n>\nAC..de-FG\tH\x00\n>hit_2\nA..C-d eFGH\n"
    src = tmp_path / "sealed_controller.a3m"
    src.write_bytes(raw_bytes)
    before_sha = hashlib.sha256(src.read_bytes()).hexdigest()

    sanitized = cf_common.read_a3m_file_sanitized(src, query_sequence="ACDEFGH")
    assert src.read_bytes() == raw_bytes
    assert hashlib.sha256(src.read_bytes()).hexdigest() == before_sha
    assert "\x00" not in sanitized
    assert "." not in sanitized
    lines = sanitized.strip().splitlines()
    assert lines == [
        ">query",
        "ACDEFGH",
        ">seq_1",
        "ACde-FGH",
        ">hit_2",
        "AC-deFGH",
    ]


def test_bms_task_to_af3_job_full_chemistry_and_no_templates(tmp_path):
    msa_file = tmp_path / "chain_a.a3m"
    msa_file.write_bytes(b">query\nACDEFG\n>\nAC..de-G\x00\n")
    before = msa_file.read_bytes()

    bms_task = {
        "name": "full_chem",
        "modelSeeds": [42, 43],
        "sequences": [
            {
                "proteinChain": {
                    "id": "A",
                    "sequence": "ACDEFG",
                    "count": 1,
                    "unpairedMsaPath": str(msa_file),
                    "modifications": [{"ptmType": "CCD_SEP", "ptmPosition": 3}],
                }
            },
            {"dnaSequence": {"id": "B", "sequence": "ACGT", "count": 1}},
            {"rnaSequence": {"id": "C", "sequence": "ACGU", "count": 1}},
            {"ligand": {"id": "D", "ligand": "CCD_ATP", "count": 1}},
            {"ligand": {"id": "E", "ligand": "CCO", "count": 1}},
            {"ion": {"id": "F", "ion": "CCD_MG", "count": 1}},
        ],
        "covalent_bonds": [
            {
                "left_entity": 1,
                "left_copy": 1,
                "left_position": 2,
                "left_atom": "SG",
                "right_entity": 5,
                "right_copy": 1,
                "right_position": 1,
                "right_atom": "C1",
            }
        ],
    }
    af3 = cf_common.convert_bms_task_to_af3_job(bms_task, seeds=[42, 43], use_msa=True)
    assert msa_file.read_bytes() == before
    assert af3["dialect"] == "alphafold3"
    assert af3["version"] == 1
    assert af3["modelSeeds"] == [42, 43]
    prot = af3["sequences"][0]["protein"]
    assert prot["templates"] == []
    assert prot["modifications"] == [{"ptmType": "SEP", "ptmPosition": 3}]
    assert ">seq_1\nACde-G\n" in prot["unpairedMsa"]
    assert af3["sequences"][1]["dna"] == {"id": "B", "sequence": "ACGT"}
    assert af3["sequences"][2]["rna"] == {"id": "C", "sequence": "ACGU", "unpairedMsa": ""}
    assert af3["sequences"][3]["ligand"] == {"id": "D", "ccdCodes": ["ATP"]}
    assert af3["sequences"][4]["ligand"] == {"id": "E", "smiles": "CCO"}
    assert af3["sequences"][5]["ligand"] == {"id": "F", "ccdCodes": ["MG"]}
    assert af3["bondedAtomPairs"] == [[["A", 2, "SG"], ["E", 1, "C1"]]]


def test_two_stage_commands_and_multigpu_multiseed_trap(tmp_path):
    task = {
        "name": "prot_test",
        "modelSeeds": [42, 43],
        "sequences": [{"proteinChain": {"sequence": "ACDEFGHIKL", "count": 1}}],
    }
    bundle = tmp_path / "af3am-protenix2"
    ccd = tmp_path / "components.cif"

    # Single GPU multi-seed: 1 cf-af3 invocation with --seeds=42,43 and NO --gpus
    plan_1gpu = cf_common.run_cf_af3_task(
        task=task,
        family="protenix2",
        out_dir=tmp_path / "out1",
        work_root=tmp_path / "work1",
        bundle_dir=bundle,
        ccd_path=ccd,
        seeds=[42, 43],
        n_sample=5,
        n_step=200,
        n_cycle=10,
        gpus=1,
        dry_run=True,
    )
    assert plan_1gpu["split_per_seed"] is False
    assert plan_1gpu["recycles"] == 9
    assert plan_1gpu["featurise_cmd"][:4] == ["af3-featurise", str((tmp_path / "work1/prot_test/featurised").resolve()), "--no-weights", "--family=protenix2"]
    assert any(a == f"--ccd={ccd}" for a in plan_1gpu["featurise_cmd"])
    assert len(plan_1gpu["fold_cmds"]) == 1
    cmd = plan_1gpu["fold_cmds"][0]
    assert "--fold" in cmd and "--fast" in cmd
    assert "--update=exponential" in cmd and "--schedule=geometric" in cmd
    assert "--recycles=9" in cmd and "--samples=5" in cmd and "--steps=200" in cmd
    assert "--seeds=42,43" in cmd
    assert not any(a.startswith("--job=") for a in cmd)
    assert not any(a.startswith("--gpus=") for a in cmd)

    # Multi-GPU multi-seed trap (af3.cu:528): splits into 1 cf-af3 call per seed
    plan_2gpu = cf_common.run_cf_af3_task(
        task=task,
        family="protenix2",
        out_dir=tmp_path / "out2",
        work_root=tmp_path / "work2",
        bundle_dir=bundle,
        ccd_path=ccd,
        seeds=[42, 43],
        n_sample=5,
        n_step=200,
        n_cycle=10,
        gpus=2,
        dry_run=True,
    )
    assert plan_2gpu["split_per_seed"] is True
    assert len(plan_2gpu["fold_cmds"]) == 2
    assert "--gpus=2" in plan_2gpu["fold_cmds"][0] and "--seeds=42" in plan_2gpu["fold_cmds"][0]
    assert "--gpus=2" in plan_2gpu["fold_cmds"][1] and "--seeds=43" in plan_2gpu["fold_cmds"][1]

    # OpenDDE rejects multi-GPU
    with pytest.raises(ValueError, match="single-GPU"):
        cf_common.run_cf_af3_task(
            task=task,
            family="opendde_v2",
            out_dir=tmp_path / "out_o",
            work_root=tmp_path / "work_o",
            bundle_dir=bundle,
            ccd_path=ccd,
            seeds=[101],
            n_sample=5,
            n_step=200,
            n_cycle=10,
            gpus=2,
            dry_run=True,
        )


def test_opendde_adapter_dry_run_emits_v2_compliant_manifest(tmp_path):
    inp = tmp_path / "input.json"
    inp.write_text(
        json.dumps([{"name": "od_task", "modelSeeds": [101], "sequences": [{"proteinChain": {"sequence": "ACDEFGHIKL", "count": 1}}]}]),
        encoding="utf-8",
    )
    manifest_out = tmp_path / "opendde_run_manifest.json"
    rc = cf_opendde.main([
        "--input", str(inp),
        "--out-dir", str(tmp_path / "preds"),
        "--work-dir", str(tmp_path / "work"),
        "--cf-weights-dir", str(tmp_path / "cf_w"),
        "--ccd", str(tmp_path / "components.cif"),
        "--seeds", "101",
        "--sample", "5",
        "--step", "200",
        "--cycle", "10",
        "--manifest-out", str(manifest_out),
        "--dry-run",
    ])
    assert rc == 0
    manifest = json.loads(manifest_out.read_text(encoding="utf-8"))
    assert manifest["v2_only"] is True
    assert manifest["model_version"] == "opendde_v2"
    assert manifest["checkpoint_name"] == "opendde_v2"
    assert manifest["weights_license"] == "OpenDDE-v2 Community License"
    assert manifest["use_template"] is False
    assert manifest["use_rna_msa"] is False
    assert manifest["runtime_backend"] == "colabfold_cuda"
    assert manifest["upstream_commit"] == cf_common.COLABFOLD_CUDA_COMMIT
    assert manifest["cp_size"] == 1
    assert not any(tok.startswith("--gpus") for tok in manifest["cmd"])
    # Verify core_protein_execution_settings accepts our manifest cleanly
    receipt = resolve_opendde_execution_settings({"opendde_checkpoint": "opendde_v2"}, manifest)
    assert receipt["model"] == "opendde"

    # Reject v1 checkpoint and cp_size > 1
    with pytest.raises(ValueError, match="forbidden"):
        cf_opendde.main(["--input", str(inp), "--out-dir", str(tmp_path / "p2"), "--checkpoint", "opendde_v1", "--dry-run"])
    with pytest.raises(ValueError, match="single-GPU"):
        cf_opendde.main(["--input", str(inp), "--out-dir", str(tmp_path / "p3"), "--cp-size", "2", "--dry-run"])


# ---------------------------------------------------------------------------
# 2. Manifest writers & strict scientific consumers (Protenix + OpenDDE)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fname,expected_metrics,expected_pae", [
    ("task_sample_0.cif", "task_summary_confidence_sample_0.json", "task_full_data_sample_0.json"),
    ("task_sample0.cif", "task_sample0_summary_confidences.json", "task_sample0_confidences.json"),
    ("task_seed42_sample1.cif", "task_seed42_sample1_summary_confidences.json", "task_seed42_sample1_confidences.json"),
    ("task.cif", "task_summary_confidences.json", "task_confidences.json"),
])
def test_confidence_name_pairings(fname, expected_metrics, expected_pae):
    p_names = manifest_writer.protenix_confidence_names(fname)
    o_names = prepare_opendde_msa.opendde_confidence_names(fname)
    assert p_names == {"metrics": expected_metrics, "pae": expected_pae}
    assert o_names == {"metrics": expected_metrics, "pae": expected_pae}


@pytest.mark.parametrize("include_ligand", [False, True])
@pytest.mark.parametrize("cif_name", ["tiny_sample0.cif", "tiny_seed42_sample0.cif", "tiny.cif"])
def test_protenix_and_opendde_publication_and_strict_consumers(tmp_path, include_ligand, cif_name):
    cif_bytes = _build_cf_af3_cif(name="tiny", include_ligand=include_ligand, b_factor=88.50)
    conf_bytes, summary_bytes = _build_cf_af3_jsons(include_ligand=include_ligand, atom_plddt=88.5, omit_iptm=not include_ligand)

    for model in ("protenix", "opendde"):
        root = tmp_path / f"{model}_{cif_name}_{include_ligand}"
        preds = root / "preds"
        seed_dir = preds / "tiny" / "seed_42" / "predictions"
        seed_dir.mkdir(parents=True)
        cif_path = seed_dir / cif_name
        stem = cif_name[:-4]
        conf_path = seed_dir / f"{stem}_confidences.json"
        summary_path = seed_dir / f"{stem}_summary_confidences.json"
        cif_path.write_bytes(cif_bytes)
        conf_path.write_bytes(conf_bytes)
        summary_path.write_bytes(summary_bytes)

        pub_dir = root / "run" / model / "producer"
        struct_pub_dir = root / "pdb_files" / "predictions"
        out_manifest = root / "producer_candidates.json"

        if model == "protenix":
            manifest = manifest_writer.build_manifest(
                predictions_root=preds,
                producer_method="protenix",
                producer_sample="tiny",
                formats=["mmcif"],
                producer_dialect=cf_common.DIALECT_AF3,
                producer_runtime_commit=cf_common.COLABFOLD_CUDA_COMMIT,
                runtime_backend="colabfold_cuda",
                fp8_enabled=True,
            )
            manifest_bytes = (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
            manifest_writer.write_publication(
                manifest_bytes=manifest_bytes,
                native_candidates=manifest["candidates"],
                manifest=manifest,
                predictions_root=preds,
                publication_dir=pub_dir,
                published_structure_root="pdb_files/predictions",
                structure_publication_dir=struct_pub_dir,
                producer_dialect=cf_common.DIALECT_AF3,
                producer_runtime_commit=cf_common.COLABFOLD_CUDA_COMMIT,
                runtime_backend="colabfold_cuda",
                fp8_enabled=True,
            )
            out_manifest.write_bytes(manifest_bytes)
            consumer_mod = protenix_consumer
            pub_prov_key = "protenix_primary_publication"
        else:
            rm = root / "opendde_run_manifest.json"
            rm.write_text(json.dumps({
                "schema_name": "opendde_run_manifest",
                "schema_version": 1,
                "v2_only": True,
                "model_version": "opendde_v2",
                "checkpoint_name": "opendde_v2",
                "weights_license": "OpenDDE-v2 Community License",
                "use_template": False,
                "use_rna_msa": False,
                "runtime_backend": "colabfold_cuda",
                "producer_dialect": cf_common.DIALECT_AF3,
                "upstream_commit": cf_common.COLABFOLD_CUDA_COMMIT,
                "fp8_enabled": True,
            }), encoding="utf-8")
            prepare_opendde_msa.write_opendde_producer_publication(
                predictions_root=preds,
                output_manifest=out_manifest,
                publication_dir=pub_dir,
                published_structure_root="pdb_files/predictions",
                structure_publication_dir=struct_pub_dir,
                producer_sample="tiny",
                run_manifest=rm,
            )
            consumer_mod = opendde_consumer
            pub_prov_key = "opendde_primary_publication"

        pub_json_path = next(pub_dir.glob("*/publication.json"))
        cand_json_path = pub_json_path.with_name("producer_candidates.json")
        pub_doc = json.loads(pub_json_path.read_text(encoding="utf-8"))
        cand_doc = json.loads(cand_json_path.read_text(encoding="utf-8"))
        assert pub_doc["producer_dialect"] == cf_common.DIALECT_AF3
        assert cand_doc["candidates"][0]["producer_dialect"] == cf_common.DIALECT_AF3
        assert cand_doc["candidates"][0]["producer_runtime_commit"] == cf_common.COLABFOLD_CUDA_COMMIT
        assert cand_doc["candidates"][0]["runtime_backend"] == "colabfold_cuda"
        assert cand_doc["candidates"][0]["fp8_enabled"] is True

        binding = pub_doc["bindings"][0]
        pub_cif_rel = binding["published_relative_path"]
        pub_metrics_rel = binding["confidence"]["metrics"]["published_relative_path"]
        pub_cif = root / pub_cif_rel
        pub_metrics = root / pub_metrics_rel
        assert pub_cif.read_bytes() == cif_bytes
        assert pub_metrics.read_bytes() == summary_bytes

        def _art(p: Path) -> dict:
            return protenix_consumer._snapshot(root, p.relative_to(root).as_posix())[0]

        cand_artifacts = {"structure": _art(pub_cif), "metrics": _art(pub_metrics)}
        job = SimpleNamespace(
            id="job-1",
            model_id=model,
            output_dir=str(root),
            params={"opendde_checkpoint": "opendde_v2"} if model == "opendde" else {},
            provenance={
                "core_protein_scientific_contract": 1,
                "core_protein_candidate_publication": {"summary": {"stage_id": model}, "candidates": {"cand-1": cand_artifacts}},
                pub_prov_key: [{"publication": _art(pub_json_path), "producer_manifest": _art(cand_json_path)}],
                **({"opendde_v2_provenance": {
                    "v2_only": True,
                    "model_version": "opendde_v2",
                    "checkpoint_name": "opendde_v2",
                    "weights_license": "OpenDDE-v2 Community License",
                }} if model == "opendde" else {}),
            },
        )
        design = SimpleNamespace(
            id="des-1",
            job_id="job-1",
            name="cand-1",
            source_stage=None,
            pdb_path=str(pub_cif),
            json_path=str(pub_metrics),
            provenance={"native_producer": cand_doc["candidates"][0]},
            confidence_metrics={"core_protein_candidate_artifacts": cand_artifacts},
        )

        selected = consumer_mod.verify_publication(job, design, root)
        assert selected["producer_dialect"] == cf_common.DIALECT_AF3
        assert selected["producer_version"] == cf_common.COLABFOLD_CUDA_COMMIT
        native = selected["native"]
        assert native["pae_matrix_key"] == "pae"
        assert len(native["atom_values"]) == (7 if include_ligand else 5)
        assert all(abs(v - 0.885) < 1e-6 for v in native["atom_values"])
        assert len(native["token_axis"]["residues"]) == (4 if include_ligand else 2)
        assert len(native["pae"]) == (4 if include_ligand else 2)

        # Strict ipSAE artifact projection succeeds on real untouched CIF bytes
        ipsae_art = consumer_mod.native_ipsae_artifact(selected)
        assert ipsae_art.matrix_key == "pae"
        assert ipsae_art.matrix.shape == (2, 2)

        # Scalar records check: mean_plddt -> plddt, fraction_disordered -> disorder, never forge gpde/pb_ranking_score
        records = {
            r["metric_key"]: r
            for r in consumer_mod.scalar_records(
                json.loads(summary_bytes),
                {"candidate_id": "c", "document_id": "c", "artifact_sha256": "0" * 64},
                producer_version=selected["producer_version"],
                dialect=selected["producer_dialect"],
            )
        }
        assert records["plddt"]["state"] == "ok" and records["plddt"]["value"] == 88.5
        assert records["ptm"]["state"] == "ok" and records["ptm"]["value"] == 0.72
        assert records["ranking_score"]["state"] == "ok" and records["ranking_score"]["value"] == 0.68
        assert records["gpde"]["state"] == "unavailable" and records["gpde"]["reason_code"] == "not_reported" and records["gpde"]["value"] is None
        if not include_ligand:
            assert records["iptm"]["state"] == "unavailable" and records["iptm"]["reason_code"] == "not_reported"
        else:
            assert records["iptm"]["state"] == "ok" and records["iptm"]["value"] == 0.55
        if model == "opendde":
            assert records["disorder"]["state"] == "ok" and records["disorder"]["value"] == 0.15
            assert records["has_clash"]["state"] == "ok" and records["has_clash"]["value"] == 0.0
            assert records["pb_ranking_score"]["state"] == "unavailable" and records["pb_ranking_score"]["reason_code"] == "not_reported"


def test_consumers_reject_bfactor_disagreement_and_unpinned_commit():
    cif_bytes = _build_cf_af3_cif(b_factor=88.50)
    conf_bad, summary_bytes = _build_cf_af3_jsons(atom_plddt=80.0)  # > 0.015 disagreement
    with pytest.raises(ValueError, match="disagreement"):
        protenix_consumer.derive_native_identity(
            cif_bytes, conf_bad, summary_bytes,
            {"candidate_id": "c", "document_id": "c"},
            dialect=cf_common.DIALECT_AF3,
        )
    with pytest.raises(ValueError, match="disagreement"):
        opendde_consumer.derive_native_identity(
            cif_bytes, conf_bad, summary_bytes,
            {"candidate_id": "c", "document_id": "c"},
            dialect=cf_common.DIALECT_AF3,
        )
    with pytest.raises(ValueError, match="unpinned"):
        protenix_consumer._resolve_dialect_and_producer({
            "producer_dialect": cf_common.DIALECT_AF3,
            "producer_runtime_commit": "0000000000000000000000000000000000000000",
        })


# ---------------------------------------------------------------------------
# 3. aligned_error_utils & align_protenix / align_opendde sidecar discovery
# ---------------------------------------------------------------------------

def test_aligned_error_utils_detects_and_loads_cf_af3_confidences(tmp_path):
    cif_bytes = _build_cf_af3_cif(include_ligand=True)
    conf_bytes, summary_bytes = _build_cf_af3_jsons(include_ligand=True)
    cif_path = tmp_path / "cx_sample0.cif"
    summary_path = tmp_path / "cx_sample0_summary_confidences.json"
    conf_path = tmp_path / "cx_sample0_confidences.json"
    cif_path.write_bytes(cif_bytes)
    summary_path.write_bytes(summary_bytes)
    conf_path.write_bytes(conf_bytes)

    detected = ae_utils.detect_aligned_error_artifact(
        structure_path=cif_path,
        summary_json_path=summary_path,
    )
    assert detected == (conf_path.resolve(), ae_utils.CONFIDENCE_JSON_FORMAT, "pae")

    loaded = ae_utils.load_aligned_error_artifact(
        aligned_error_path=detected[0],
        aligned_error_format=detected[1],
        structure_path=cif_path,
        matrix_key=detected[2],
    )
    assert loaded.matrix.shape == (2, 2)


def test_align_scripts_parse_and_find_cf_af3_sidecars(tmp_path):
    for mod in (align_protenix, align_opendde):
        seed_dir = tmp_path / mod.__name__ / "seed_42" / "predictions"
        seed_dir.mkdir(parents=True)
        for stem in ("my_design_sample0", "my_design_seed42_sample1", "my_design"):
            summary = seed_dir / f"{stem}_summary_confidences.json"
            conf = seed_dir / f"{stem}_confidences.json"
            cif = seed_dir / f"{stem}.cif"
            summary.write_text("{}", encoding="utf-8")
            conf.write_text('{"pae": [[0.0]]}', encoding="utf-8")
            cif.write_text("", encoding="utf-8")
            parsed_name, parsed_cif = mod.parse_design_name(summary)
            assert parsed_name == stem
            assert parsed_cif == cif
            assert mod.find_full_data_sidecar(summary) == conf


# ---------------------------------------------------------------------------
# 4. Nextflow module static branching contracts
# ---------------------------------------------------------------------------

def test_nextflow_modules_branch_cleanly_for_colabfold_cuda():
    protenix_nf = (REPO_ROOT / "modules" / "protenix.nf").read_text(encoding="utf-8")
    assert "run_cf_protenix_adapter.py" in protenix_nf
    assert "run_protenix_inference.py" in protenix_nf
    assert "--gpus ${protenix_gpu_count}" in protenix_nf
    assert "colabfold_cuda_af3_v1" in protenix_nf
    assert cf_common.COLABFOLD_CUDA_COMMIT in protenix_nf

    opendde_nf = (REPO_ROOT / "modules" / "opendde.nf").read_text(encoding="utf-8")
    assert "run_cf_opendde_adapter.py" in opendde_nf
    assert "run_opendde_inference.py" in opendde_nf
    assert "((cp_size ?: 1) as Integer) <= 1" in opendde_nf
    assert "colabfold_cuda_af3_v1" in opendde_nf
    assert cf_common.COLABFOLD_CUDA_COMMIT in opendde_nf


def test_protenix_adapter_dry_run_single_and_multigpu(tmp_path):
    inp = tmp_path / "protenix_input.json"
    inp.write_text(
        json.dumps([{"name": "px_task", "modelSeeds": [42, 43], "sequences": [{"proteinChain": {"sequence": "ACDEFGHIKL", "count": 1}}]}]),
        encoding="utf-8",
    )
    m_out = tmp_path / "px_manifest.json"
    rc = cf_protenix.main([
        "--input", str(inp),
        "--out-dir", str(tmp_path / "preds"),
        "--work-dir", str(tmp_path / "work"),
        "--cf-weights-dir", str(tmp_path / "cf_w"),
        "--ccd", str(tmp_path / "components.cif"),
        "--seeds", "42,43",
        "--sample", "5",
        "--step", "200",
        "--cycle", "10",
        "--gpus", "2",
        "--manifest-out", str(m_out),
        "--dry-run",
    ])
    assert rc == 0
    manifest = json.loads(m_out.read_text(encoding="utf-8"))
    assert manifest["producer_dialect"] == cf_common.DIALECT_AF3
    assert manifest["producer_runtime_commit"] == cf_common.COLABFOLD_CUDA_COMMIT
    assert manifest["runtime_backend"] == "colabfold_cuda"
    assert manifest["fp8_enabled"] is True
    assert manifest["recycles"] == 9
    assert manifest["tasks"][0]["split_per_seed"] is True
    assert len(manifest["tasks"][0]["fold_cmds"]) == 2
    assert "--gpus=2" in manifest["tasks"][0]["fold_cmds"][0]
    assert "--seeds=42" in manifest["tasks"][0]["fold_cmds"][0]
    assert "--seeds=43" in manifest["tasks"][0]["fold_cmds"][1]


def test_output_staging_preserves_untouched_bytes_and_omits_best_duplicate(tmp_path):
    # Case 1: single seed, multi-sample -> omits duplicate best `<task>.cif`
    stage1 = tmp_path / "stage1"
    stage1.mkdir()
    (stage1 / "pep.cif").write_bytes(b"dup-best")
    (stage1 / "pep_confidences.json").write_bytes(b'{"dup":true}')
    (stage1 / "pep_summary_confidences.json").write_bytes(b'{"dup":true}')
    (stage1 / "pep_sample0.cif").write_bytes(b"sample0-cif-bytes")
    (stage1 / "pep_sample0_confidences.json").write_bytes(b'{"s":0}')
    (stage1 / "pep_sample0_summary_confidences.json").write_bytes(b'{"m":0}')
    (stage1 / "pep_sample1.cif").write_bytes(b"sample1-cif-bytes")
    (stage1 / "pep_sample1_confidences.json").write_bytes(b'{"s":1}')
    (stage1 / "pep_sample1_summary_confidences.json").write_bytes(b'{"m":1}')
    (stage1 / "pep_ranking_scores.csv").write_bytes(b"seed,sample,ranking_score\n42,0,0.8\n42,1,0.7\n")

    out1 = tmp_path / "out1" / "pep"
    cf_common._stage_single_seed_outputs(stage_dir=stage1, task_name="pep", seed=42, out_task_dir=out1)
    pred1 = out1 / "seed_42" / "predictions"
    assert sorted(p.name for p in pred1.glob("*.cif")) == ["pep_sample0.cif", "pep_sample1.cif"]
    assert (pred1 / "pep_sample0.cif").read_bytes() == b"sample0-cif-bytes"
    assert (pred1 / "pep_ranking_scores.csv").read_bytes() == b"seed,sample,ranking_score\n42,0,0.8\n42,1,0.7\n"

    # Case 2: multi-seed in one invocation -> splits into seed_42/predictions & seed_43/predictions
    stage2 = tmp_path / "stage2"
    stage2.mkdir()
    (stage2 / "pep.cif").write_bytes(b"dup-best")
    (stage2 / "pep_seed42_sample0.cif").write_bytes(b"s42")
    (stage2 / "pep_seed42_sample0_confidences.json").write_bytes(b"{}")
    (stage2 / "pep_seed42_sample0_summary_confidences.json").write_bytes(b"{}")
    (stage2 / "pep_seed43_sample0.cif").write_bytes(b"s43")
    (stage2 / "pep_seed43_sample0_confidences.json").write_bytes(b"{}")
    (stage2 / "pep_seed43_sample0_summary_confidences.json").write_bytes(b"{}")
    (stage2 / "pep_ranking_scores.csv").write_bytes(b"seed,sample,ranking_score\n42,0,0.8\n43,0,0.7\n")

    out2 = tmp_path / "out2" / "pep"
    cf_common._stage_multiseed_outputs(stage_dir=stage2, task_name="pep", seeds=[42, 43], out_task_dir=out2)
    assert (out2 / "seed_42" / "predictions" / "pep_seed42_sample0.cif").read_bytes() == b"s42"
    assert (out2 / "seed_43" / "predictions" / "pep_seed43_sample0.cif").read_bytes() == b"s43"
    assert not (out2 / "seed_42" / "predictions" / "pep.cif").exists()


def test_sequence_manifest_preserves_colabfold_cuda_metadata(tmp_path):
    preds = tmp_path / "preds"
    d = preds / "seq1" / "seed_42" / "predictions"
    d.mkdir(parents=True)
    (d / "seq1_sample0.cif").write_bytes(_build_cf_af3_cif())
    raw_manifest = manifest_writer.build_manifest(
        predictions_root=preds,
        producer_method="protenix",
        producer_sample=None,
        formats=["mmcif"],
        producer_dialect=cf_common.DIALECT_AF3,
        producer_runtime_commit=cf_common.COLABFOLD_CUDA_COMMIT,
        runtime_backend="colabfold_cuda",
        fp8_enabled=True,
    )
    seq_meta = {
        "producer_artifact_id": "seq1",
        "producer_artifact_key": "seq1",
        "producer_sample": "seq1",
        "producer_sequence": "AG",
        "producer_fold": 0,
        "producer_rank": 0,
        "producer_submission_id": "sub1",
        "producer_submission_name": "seq1",
        "original_submission_identity": "seq1",
    }
    seq_manifest = manifest_writer.sequence_manifest(raw_manifest, seq_meta)
    cand = seq_manifest["candidates"][0]
    assert cand["producer_dialect"] == cf_common.DIALECT_AF3
    assert cand["producer_runtime_commit"] == cf_common.COLABFOLD_CUDA_COMMIT
    assert cand["runtime_backend"] == "colabfold_cuda"
    assert cand["fp8_enabled"] is True


def test_scalar_records_from_publication_for_colabfold_cuda_protenix_and_opendde(tmp_path):
    cif_bytes = _build_cf_af3_cif(name="pep", include_ligand=False, b_factor=88.50)
    conf_bytes, summary_bytes = _build_cf_af3_jsons(include_ligand=False, atom_plddt=88.5, omit_iptm=True)

    for model in ("protenix", "opendde"):
        root = tmp_path / model
        preds = root / "preds"
        sdir = preds / "pep" / "seed_42" / "predictions"
        sdir.mkdir(parents=True)
        (sdir / "pep_sample0.cif").write_bytes(cif_bytes)
        (sdir / "pep_sample0_confidences.json").write_bytes(conf_bytes)
        (sdir / "pep_sample0_summary_confidences.json").write_bytes(summary_bytes)

        pub_dir = root / "run" / model / "producer"
        struct_pub = root / "pdb_files" / "predictions"
        if model == "protenix":
            m = manifest_writer.build_manifest(
                predictions_root=preds,
                producer_method="protenix",
                producer_sample="pep",
                formats=["mmcif"],
                producer_dialect=cf_common.DIALECT_AF3,
                producer_runtime_commit=cf_common.COLABFOLD_CUDA_COMMIT,
                runtime_backend="colabfold_cuda",
                fp8_enabled=True,
            )
            mb = (json.dumps(m, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
            manifest_writer.write_publication(
                manifest_bytes=mb,
                native_candidates=m["candidates"],
                manifest=m,
                predictions_root=preds,
                publication_dir=pub_dir,
                published_structure_root="pdb_files/predictions",
                structure_publication_dir=struct_pub,
                producer_dialect=cf_common.DIALECT_AF3,
                producer_runtime_commit=cf_common.COLABFOLD_CUDA_COMMIT,
                runtime_backend="colabfold_cuda",
                fp8_enabled=True,
            )
            consumer_mod = protenix_consumer
            prov_key = "protenix_primary_publication"
        else:
            prepare_opendde_msa.write_opendde_producer_publication(
                predictions_root=preds,
                output_manifest=root / "producer_candidates.json",
                publication_dir=pub_dir,
                published_structure_root="pdb_files/predictions",
                structure_publication_dir=struct_pub,
                producer_sample="pep",
                producer_dialect=cf_common.DIALECT_AF3,
                producer_runtime_commit=cf_common.COLABFOLD_CUDA_COMMIT,
                runtime_backend="colabfold_cuda",
                fp8_enabled=True,
            )
            consumer_mod = opendde_consumer
            prov_key = "opendde_primary_publication"

        pub_path = next(pub_dir.glob("*/publication.json"))
        cand_path = pub_path.with_name("producer_candidates.json")
        pub_doc = json.loads(pub_path.read_text(encoding="utf-8"))
        cand_doc = json.loads(cand_path.read_text(encoding="utf-8"))
        b = pub_doc["bindings"][0]
        pub_cif = root / b["published_relative_path"]
        pub_metrics = root / b["confidence"]["metrics"]["published_relative_path"]

        def _snap(p: Path):
            return protenix_consumer._snapshot(root, p.relative_to(root).as_posix())[0]

        cand_artifacts = {"structure": _snap(pub_cif), "metrics": _snap(pub_metrics)}
        job = SimpleNamespace(
            id="j1",
            model_id=model,
            output_dir=str(root),
            params={"opendde_checkpoint": "opendde_v2"} if model == "opendde" else {},
            provenance={
                "core_protein_scientific_contract": 1,
                "core_protein_candidate_publication": {"summary": {"stage_id": model}, "candidates": {"cand-1": cand_artifacts}},
                prov_key: [{"publication": _snap(pub_path), "producer_manifest": _snap(cand_path)}],
            },
        )
        design = SimpleNamespace(
            id="d1",
            job_id="j1",
            name="cand-1",
            source_stage=None,
            pdb_path=str(pub_cif),
            json_path=str(pub_metrics),
            provenance={"native_producer": cand_doc["candidates"][0]},
            confidence_metrics={"core_protein_candidate_artifacts": cand_artifacts},
        )

        def _reader(desc, *, index=None, returned=None):
            data = json.loads(Path(desc["path"]).read_text(encoding="utf-8"))
            if index is not None:
                list_key, id_key = index
                return {row[id_key]: row for row in data[list_key]}
            return data

        recs = {r["metric_key"]: r for r in consumer_mod.scalar_records_from_publication(design, job, _reader)}
        assert recs["plddt"]["state"] == "ok" and recs["plddt"]["value"] == 88.5
        assert recs["plddt"]["producer_version"] == cf_common.COLABFOLD_CUDA_COMMIT
        assert recs["gpde"]["state"] == "unavailable" and recs["gpde"]["reason_code"] == "not_reported"
        assert recs["iptm"]["state"] == "unavailable" and recs["iptm"]["reason_code"] == "not_reported"
        if model == "opendde":
            assert recs["disorder"]["state"] == "ok" and recs["disorder"]["value"] == 0.15
            assert recs["pb_ranking_score"]["state"] == "unavailable" and recs["pb_ranking_score"]["reason_code"] == "not_reported"

# ---------------------------------------------------------------------------
# R1.11 / C1.11: Exact AF3 file-role matching across Protenix & OpenDDE
# ---------------------------------------------------------------------------


def test_r1_11_summary_never_matches_full_detail_and_exact_role_resolution(tmp_path):
    assert cf_common.is_cf_af3_summary_filename("pep_sample0_summary_confidences.json") is True
    assert cf_common.is_cf_af3_full_detail_filename("pep_sample0_summary_confidences.json") is False
    assert cf_common.is_cf_af3_full_detail_filename("pep_sample0_confidences.json") is True
    assert cf_common.is_cf_af3_summary_filename("pep_sample0_confidences.json") is False
    assert cf_common.is_cf_af3_full_detail_filename("pep_summary_confidences.json") is False

    # Exact role names by CIF stem+suffix (including a stem literally ending with _summary)
    roles_cf = cf_common.resolve_exact_af3_role_names("pep_sample0.cif", dialect=cf_common.DIALECT_AF3)
    assert roles_cf == {
        "coordinates": "pep_sample0.cif",
        "summary": "pep_sample0_summary_confidences.json",
        "full_detail": "pep_sample0_confidences.json",
    }
    roles_sum_stem = cf_common.resolve_exact_af3_role_names("pep_summary.cif", dialect=cf_common.DIALECT_AF3)
    assert roles_sum_stem == {
        "coordinates": "pep_summary.cif",
        "summary": "pep_summary_summary_confidences.json",
        "full_detail": "pep_summary_confidences.json",
    }
    roles_pt = cf_common.resolve_exact_af3_role_names("pep_sample_0.cif", dialect=cf_common.DIALECT_PYTORCH_AF3)
    assert roles_pt == {
        "coordinates": "pep_sample_0.cif",
        "summary": "pep_summary_confidence_sample_0.json",
        "full_detail": "pep_full_data_sample_0.json",
    }

    # Inspect predictions across summary_only, full_only, neither, both, and missing_cif
    cif_bytes = _build_cf_af3_cif(name="pep")
    full_bytes, summ_bytes = _build_cf_af3_jsons()

    for mode, want_sum, want_full, want_rc in [
        ("summary_only", 1, 0, 0),
        ("full_only", 0, 1, 0),
        ("neither", 0, 0, 0),
        ("both", 1, 1, 0),
        ("missing_cif", 0, 0, 86),
    ]:
        preds = tmp_path / mode / "pep/seed_42/predictions"
        preds.mkdir(parents=True)
        if mode != "missing_cif":
            (preds / "pep_sample0.cif").write_bytes(cif_bytes)
        if mode in ("summary_only", "both", "missing_cif"):
            (preds / "pep_sample0_summary_confidences.json").write_bytes(summ_bytes)
        if mode in ("full_only", "both"):
            (preds / "pep_sample0_confidences.json").write_bytes(full_bytes)

        inv = cf_common.inspect_af3_predictions_roles(tmp_path / mode, dialect=cf_common.DIALECT_AF3)
        assert inv["counts"]["summary"] == want_sum, mode
        assert inv["counts"]["full_detail"] == want_full, mode
        assert not any(p.endswith("_summary_confidences.json") for p in inv["full_detail_paths"]), mode

        rc = cf_common._cli_main([
            "--inspect-roles", str(tmp_path / mode),
            "--dialect", cf_common.DIALECT_AF3,
            "--require-coordinates",
            "--label", "TEST-AF3",
        ])
        assert rc == want_rc, f"{mode}: expected exit {want_rc}, got {rc}"


def test_r1_11_protenix_and_opendde_single_and_batch_branches_use_exact_roles():
    for mod_rel in ("modules/protenix.nf", "modules/opendde.nf"):
        text = (REPO_ROOT / mod_rel).read_text(encoding="utf-8")
        # Must NEVER treat *_confidences.json glob as full-detail (matches *_summary_confidences.json!)
        assert "-name '*_confidences.json'" not in text, mod_rel
        assert "rglob(\"*_confidences.json\")" not in text, mod_rel
        # Missing optional full-detail matrix must NOT be an exit 85 failed model run
        assert "exit 85" not in text, mod_rel
        # Single/complex branches use CLI --inspect-roles; batch branches use inspect_af3_predictions_roles
        assert text.count("--inspect-roles predictions/") == 2, mod_rel
        assert text.count("inspect_af3_predictions_roles(") == 2, mod_rel


def test_r1_11_repeated_sample_across_seeds_and_seed_conflict_rejection(tmp_path):
    cif42 = _build_cf_af3_cif(name="pep", b_factor=82.0)
    cif43 = _build_cf_af3_cif(name="pep", b_factor=91.0)
    full42, summ42 = _build_cf_af3_jsons(atom_plddt=82.0)
    full43, summ43 = _build_cf_af3_jsons(atom_plddt=91.0)

    preds = tmp_path / "preds"
    for seed, cif_b, full_b, summ_b in [(42, cif42, full42, summ42), (43, cif43, full43, summ43)]:
        pdir = preds / "pep" / f"seed_{seed}" / "predictions"
        pdir.mkdir(parents=True)
        (pdir / "pep_sample0.cif").write_bytes(cif_b)
        (pdir / "pep_sample0_summary_confidences.json").write_bytes(summ_b)
        if seed == 42:
            # seed 42 has both roles; seed 43 is summary-only — roles must stay independent per seed!
            (pdir / "pep_sample0_confidences.json").write_bytes(full_b)

    manifest = manifest_writer.build_manifest(
        predictions_root=preds,
        producer_method="protenix",
        producer_sample="pep",
        formats=["mmcif"],
        producer_dialect=cf_common.DIALECT_AF3,
    )
    raw = (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode()
    pub_dir = tmp_path / "pub"
    struct_pub = tmp_path / "struct_pub"
    manifest_writer.write_publication(
        manifest_bytes=raw,
        native_candidates=manifest["candidates"],
        manifest=manifest,
        predictions_root=preds,
        publication_dir=pub_dir,
        published_structure_root="pdb_files/predictions",
        structure_publication_dir=struct_pub,
        producer_dialect=cf_common.DIALECT_AF3,
        job_id="job-multiseed",
        attempt_id="attempt-1",
    )
    pub_doc = json.loads(next(pub_dir.glob("*/publication.json")).read_text(encoding="utf-8"))
    assert pub_doc["job_id"] == "job-multiseed"
    assert pub_doc["attempt_id"] == "attempt-1"
    by_seed = {b["role_identity"]["seed"]: b for b in pub_doc["bindings"]}
    assert set(by_seed) == {42, 43}
    assert by_seed[42]["role_identity"]["sample"] == 0
    assert by_seed[43]["role_identity"]["sample"] == 0
    assert set(by_seed[42]["confidence"]) == {"metrics", "pae"}
    assert set(by_seed[43]["confidence"]) == {"metrics"}
    assert by_seed[43]["role_identity"]["available_roles"] == ["coordinates", "summary"]
    assert by_seed[43]["role_identity"]["missing_roles"] == ["full_detail"]

    # Contradictory directory seed vs filename seed MUST be rejected fail-closed
    with pytest.raises(ValueError, match="conflicting seed"):
        cf_common.extract_seed_and_sample("pep/seed_42/predictions/pep_seed43_sample0.cif", dialect=cf_common.DIALECT_AF3)


def test_r1_11_publication_independent_roles_and_zero_byte_companion(tmp_path):
    cif_bytes = _build_cf_af3_cif(name="pep")
    full_bytes, summ_bytes = _build_cf_af3_jsons()

    for mode in ("summary_only", "full_only", "neither", "both", "truncated_full"):
        preds = tmp_path / mode / "preds"
        pdir = preds / "pep/seed_7/predictions"
        pdir.mkdir(parents=True)
        (pdir / "pep_sample0.cif").write_bytes(cif_bytes)
        if mode in ("summary_only", "both", "truncated_full"):
            (pdir / "pep_sample0_summary_confidences.json").write_bytes(summ_bytes)
        if mode in ("full_only", "both"):
            (pdir / "pep_sample0_confidences.json").write_bytes(full_bytes)
        if mode == "truncated_full":
            (pdir / "pep_sample0_confidences.json").write_bytes(b"")

        manifest = manifest_writer.build_manifest(
            predictions_root=preds,
            producer_method="protenix",
            producer_sample="pep",
            formats=["mmcif"],
            producer_dialect=cf_common.DIALECT_AF3,
        )
        raw = (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode()
        pub_dir = tmp_path / mode / "pub"
        manifest_writer.write_publication(
            manifest_bytes=raw,
            native_candidates=manifest["candidates"],
            manifest=manifest,
            predictions_root=preds,
            publication_dir=pub_dir,
            published_structure_root="pdb_files/predictions",
            structure_publication_dir=tmp_path / mode / "struct_pub",
            producer_dialect=cf_common.DIALECT_AF3,
        )
        binding = json.loads(next(pub_dir.glob("*/publication.json")).read_text())["bindings"][0]
        if mode == "summary_only":
            assert set(binding["confidence"]) == {"metrics"}
        elif mode == "full_only":
            assert set(binding["confidence"]) == {"pae"}
        elif mode == "neither":
            assert binding["confidence"] == {}
        elif mode == "both":
            assert set(binding["confidence"]) == {"metrics", "pae"}
        elif mode == "truncated_full":
            assert set(binding["confidence"]) == {"metrics", "pae"}
            assert binding["confidence"]["pae"]["size_bytes"] == 0
            assert binding["confidence"]["metrics"]["size_bytes"] == len(summ_bytes)
