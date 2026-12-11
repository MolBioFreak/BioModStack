from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
import pytest


def test_scientific_chain_metric_allows_nullable_ion_ligand_scores() -> None:
    from services.scientific_viewer_contract import (
        NativeAxis,
        NativeChain,
        NativeResidue,
        ProducerBinding,
        ScientificChainMetric,
        ViewerDocument,
    )
    doc = ViewerDocument(documentId="primary", candidateId="d1", contentSha256="a" * 64, sourceKind="mmcif")
    binding = ProducerBinding(candidate_id="cand-1", document_id="doc-1")
    axis = NativeAxis(
        candidate_id="cand-1", document_id="doc-1", source_sha256="a" * 64,
        residues=[
            NativeResidue(index=0, chain_id="A", residue_name="ALA", insertion_code="", selected_model=1, selected_altloc="", auth_asym_id="A", auth_seq_id=1, label_asym_id="A", label_seq_id=1, source_entity_id="1", entity_instance_id="1"),
            NativeResidue(index=1, chain_id="B", residue_name="MG", insertion_code="", selected_model=1, selected_altloc="", auth_asym_id="B", auth_seq_id=1, label_asym_id="B", label_seq_id=1, source_entity_id="2", entity_instance_id="2"),
        ],
    )
    chains = [
        NativeChain(native_asym_id=0, source_chain_index=0, output_asym_id=0, chain_id="A", native_entity_id=1, native_sym_id=1),
        NativeChain(native_asym_id=1, source_chain_index=1, output_asym_id=1, chain_id="B", native_entity_id=2, native_sym_id=1),
    ]
    base_kwargs = dict(
        schema_name="core_protein_viewer_metric", schema_version=1, contract_revision=1,
        design_id="d1", design_name="design_1", status="ok", reason=None,
        document=doc, producer_binding=binding, artifact_sha256="c" * 64,
        axis=axis, native_positions=[0, 1], metric="chain_metrics",
        chain_index_map=chains, role_assignment=None, role_reason="missing_role_assignment",
    )
    m = ScientificChainMetric(
        **base_kwargs,
        chains_ptm={"0": 0.87, "1": None},
        pair_chains_iptm={
            "0": {"0": 0.87, "1": 0.65},
            "1": {"0": 0.65, "1": None},
        },
    )
    assert m.chains_ptm["1"] is None
    assert m.pair_chains_iptm["1"]["1"] is None

    with pytest.raises(ValueError):
        ScientificChainMetric(
            **base_kwargs,
            chains_ptm={"0": "bad", "1": None},
            pair_chains_iptm={"0": {"0": 0.8, "1": 0.5}, "1": {"0": 0.5, "1": None}},
        )


def test_bindcraft2_hydrated_publication_and_relative_campaign_receipt(tmp_path: Path, monkeypatch) -> None:
    import hashlib
    from services.storage_blobs import store_blob_json
    from services.bindcraft2_publication import _SCHEMA, hydrated_bc2_publication, published_campaign_immutable
    from services.bindcraft2_launch import PIN, _canonical, read_campaign_receipt

    monkeypatch.setenv("BMS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BMS_DATA", str(tmp_path))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path / "bms_results"))
    out_dir = tmp_path / "bms_results" / "bc2_job_1"
    bc2_dir = out_dir / "bindcraft2"
    bc2_dir.mkdir(parents=True, exist_ok=True)
    eff = {"num_designs": 10}
    compiled = {
        "upstream_commit": PIN,
        "requested_settings": eff,
        "effective_settings": eff,
        "effective_sha256": hashlib.sha256(_canonical(eff)).hexdigest(),
        "request_sha256": "d" * 64,
        "sweep_budget": {"total": 10},
        "native_request": {"project_folder": str(bc2_dir / "campaign")},
    }
    (bc2_dir / "compilation.json").write_text(json.dumps(compiled))
    rec = read_campaign_receipt(Path("bms_results/bc2_job_1"))
    assert rec["effective_settings"] == eff

    raw_pub = {
        "schema": _SCHEMA,
        "root": "bms_results/bc2_job_1",
        "campaign_root": "bindcraft2/campaign",
        "attempt": 0,
        "remote_attempt_id": None,
        "arms": [{"claimed_attempts": 5, "passing_draws": 2}],
    }
    ref = store_blob_json(raw_pub, data_dir=tmp_path)
    job = SimpleNamespace(
        model_id="bindcraft2", status="completed", awaiting_input=False, paused=False,
        output_dir="bms_results/bc2_job_1", params={}, retry_count=0, remote_attempt_id=None,
        provenance={"bindcraft2_native_publication": ref},
    )
    assert hydrated_bc2_publication(job)["campaign_root"] == "bindcraft2/campaign"
    assert published_campaign_immutable(job) is True


def test_metric_extractors_hydrate_proteinbase_and_bc2_blob_refs(tmp_path: Path, monkeypatch) -> None:
    from services.storage_blobs import store_blob_json
    from services.metric_extractors.heavy_arrays import load_proteinbase_raw_evaluations
    from services.metric_extractors.registry import extract_design_metrics, extract_job_metrics

    monkeypatch.setenv("BMS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BMS_DATA", str(tmp_path))
    eval_ref = store_blob_json([{"metric": "stability_ddg", "value": -2.5}], data_dir=tmp_path)
    design = SimpleNamespace(
        id="d-pb", job_id="j-pb", name="pb1", producer_model_id="proteinbase",
        confidence_metrics={"proteinbase": {"raw_evaluations": eval_ref}},
        provenance={}, residue_plddt=None, pdb_path=None, json_path=None,
    )
    job = SimpleNamespace(id="j-pb", model_id="proteinbase", output_dir=None, provenance={}, params={})
    loaded = load_proteinbase_raw_evaluations(design, job=job, data_dir=tmp_path)
    assert loaded == [{"metric": "stability_ddg", "value": -2.5}]
    ex = extract_design_metrics(design, job=job)
    keys = {(m["namespace"], m["metric_key"]): m["value_num"] for m in ex.design_metrics}
    assert keys[("proteinbase", "evaluation_count")] == 1.0
    assert keys[("proteinbase", "eval.stability_ddg")] == -2.5

    bc2_ref = store_blob_json({"arms": [{"claimed_attempts": 12, "passing_draws": 4}]}, data_dir=tmp_path)
    bc2_job = SimpleNamespace(id="j-bc2", model_id="bindcraft2", output_dir=None, provenance={"bindcraft2_native_publication": bc2_ref}, params={})
    jex = extract_job_metrics(bc2_job, designs=[])
    jkeys = {(m["namespace"], m["metric_key"]): m["value_num"] for m in jex.job_metrics}
    assert jkeys[("bindcraft2", "claimed_attempts")] == 12.0
    assert jkeys[("bindcraft2", "passing_draws")] == 4.0


def test_resolve_runtime_data_path_rebases_foreign_home_legacy_root(tmp_path: Path, monkeypatch) -> None:
    from paths import resolve_runtime_data_path
    monkeypatch.setenv("BMS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BMS_DATA", str(tmp_path))
    target = tmp_path / "bms_results" / "legacy_job" / "model.cif"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("data_x")
    resolved = resolve_runtime_data_path("/home/otheruser/.biomodstack/bms_results/legacy_job/model.cif")
    assert resolved == target.resolve()
