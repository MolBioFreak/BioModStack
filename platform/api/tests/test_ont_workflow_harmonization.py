"""Consolidated ONT workflow launch, expected size, consensus presets, linear topology, clone-without-ref, and handoff contracts."""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

import paths
import test_ont_ngs_capability_lifecycle as lifecycle
from database import Job
from model_registry import get_registry
from routers import ont_runs
from services import molbio_ngs_receipts as receipts, nextflow, ont_barcode_batches as batches, ont_ngs_completion, ont_ngs_contract, ont_run_control
from services.job_readback import _planned_nanopore_stages
from services.molbio_ngs_evidence import ASSESSMENT_RULE_REGISTRY, _assessment_result
from services.ngs_molbio_capabilities import _schema_context, _validate, capability_inventory, capability_parameter_schema
from services.ont_ngs_contract import (
    basecall_device_options,
    effective_expected_plasmid_size,
    normalize_ont_launch_params,
    normalized_fasta_sequence_identity,
    normalized_fasta_sequence_sha256,
    replay_expected_plasmid_size,
    resolve_expected_plasmid_size,
    samtools_consensus_setting,
)
from services.sequence_qc_manifest import VERIFICATION_SCHEMA

ROOT = Path(__file__).resolve().parents[3]


def test_device_tandem_methylation_and_multiple_pod5_normalization(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BMS_ONT_DORADO_DEVICE", "cpu")
    monkeypatch.setattr(shutil, "which", lambda _: pytest.fail("controller probe on remote request"))
    remote = basecall_device_options(execution_target_id="selected-worker")
    assert remote["default"] == "cuda:0" and remote["cuda_available"] is None
    assert [x["value"] for x in remote["options"]] == ["cpu", "cuda:0", "cuda:all"]

    for wf in ("ont_basecall_dna", "ont_plasmid_qc"):
        req = dict(pod5_dir="/reads", reference_fasta="/ref.fa", dorado_device="cuda:2", dorado_quality_mode="hac", modified_bases="6mA", run_modkit=True, modkit_filter_threshold=0.0, run_fastq_qc=False, dorado_batch_size=0)
        norm = normalize_ont_launch_params(wf, req)
        for k, v in req.items():
            assert norm[k] == v
        assert normalize_ont_launch_params(wf, {})["modified_bases"] == "none"

    from services import ont_submission
    monkeypatch.setattr(ont_runs, "_confine_submitted_path", lambda value, *_a, **_k: value)
    monkeypatch.setattr(ont_submission, "confine_submitted_path", lambda value, *_a, **_k: value)
    for explicit, expected in ((None, "cuda:0"), ("cpu", "cpu"), ("cuda:2", "cuda:2")):
        p = {"pod5_dir": "/reads"} | ({} if explicit is None else {"dorado_device": explicit})
        job = ont_runs._job_create_for_ont_submit("ont_basecall_dna", ont_runs.OntNgsSubmitRequest(name="dev", execution_target_id="worker", params=p))
        assert job.params["dorado_device"] == expected and job.execution_target_id == "worker"

    reads = dict(pod5_dir="/reads", reference_fasta="/ref.fa")
    plain = normalize_ont_launch_params("ont_methylation_analysis", reads)
    assert plain["run_modkit"] is True and plain["modified_bases"] == "5mC_5hmC 6mA"
    assert normalize_ont_launch_params("ont_methylation_analysis", dict(reads, run_modkit=False, modified_bases="none"))["run_modkit"] is False
    assert normalize_ont_launch_params("ont_plasmid_qc", reads)["allow_multiple_pod5_runs"] is False
    assert normalize_ont_launch_params("ont_plasmid_qc", dict(reads, allow_multiple_pod5_runs=True))["allow_multiple_pod5_runs"] is True
    with pytest.raises(ValueError, match="allow_multiple_pod5_runs must be boolean"):
        normalize_ont_launch_params("ont_plasmid_qc", dict(reads, allow_multiple_pod5_runs="yes"))


def test_input_contracts_clone_without_reference_and_stage_plan() -> None:
    for mode, key in (("pod5", "pod5_dir"), ("bam", "bam_path"), ("fastq", "fastq_path")):
        assert ont_runs._validate_ont_input_contract("ont_basecall_dna", {key: "/reads", "reference_fasta": "/ref"}) == (mode, "/reads")
        assert ont_runs._validate_ont_input_contract("wf_clone_validation", {key: "/reads"}) == (mode, "/reads")
    for wf in ("ont_basecall_dna", "ont_plasmid_qc"):
        with pytest.raises(ValueError, match="MM/ML"):
            ont_runs._validate_ont_input_contract(wf, dict(fastq_path="/reads", reference_fasta="/ref", run_modkit=True))
    for wf in ("ont_plasmid_qc", "ont_construct_screening", "ont_methylation_analysis", "ont_fastq_qc"):
        key = "fastq_path" if wf == "ont_fastq_qc" else "bam_path"
        with pytest.raises(ValueError, match="requires reference_fasta"):
            ont_runs._validate_ont_input_contract(wf, {key: "/reads"})
    assert _planned_nanopore_stages({"fastq_path": "/reads", "run_assembly": True, "run_fastq_qc": False}, mode="clone_validation") == ["wf_clone_validation", "dorado_align"]
    assert _planned_nanopore_stages({"pod5_dir": "/reads", "run_assembly": True, "run_modkit": False}, mode="clone_validation") == ["dorado_basecall", "wf_clone_validation", "dorado_align"]
    assert _planned_nanopore_stages({"bam_path": "/reads", "reference_fasta": "/ref", "run_assembly": True, "run_modkit": False}, mode="clone_validation") == ["bam_prepare", "wf_clone_validation"]


def test_capability_schemas_consensus_presets_and_expected_size_replay(tmp_path: Path) -> None:
    for row in capability_inventory()["capabilities"]:
        assert isinstance(capability_parameter_schema(row["capability_id"]), dict)
    setting = samtools_consensus_setting()
    model = get_registry().get_model("nanopore")
    assert model is not None
    preset_field = next(f for f in model.params if f.name == "samtools_consensus_config")
    size_field = next(f for f in model.params if f.name == "expected_plasmid_size")
    assert preset_field.default is None and preset_field.enum == [v for v in setting["enum"] if v is not None]
    assert size_field.default is None and size_field.minimum == 1 and size_field.maximum is None
    _, reg = _schema_context()
    for mode in ("fastq_qc", "plasmid_qc", "construct_screening", "clone_validation"):
        cap = capability_parameter_schema(f"ngs.ont.{mode}")
        for v in setting["enum"]:
            _validate(v, cap["properties"]["samtools_consensus_config"], "preset", reg)
        pub = json.loads((ROOT / f"schemas/ngs_molbio/ngs-ont-{mode}-v1.schema.json").read_text())
        assert pub["properties"]["expected_plasmid_size"]["default"] is None
    for bad_preset in ("unknown", "", True, 0, "r10.4_sup --cutoff 0"):
        with pytest.raises(ValueError, match="samtools_consensus_config"):
            normalize_ont_launch_params("ont_fastq_qc", {"samtools_consensus_config": bad_preset})
    rule = next(iter(ASSESSMENT_RULE_REGISTRY.values()))
    assert _assessment_result(lifecycle="completed", manifest_integrity="valid", manifest={"verdict": "PASS", "threshold_profile": {"calibration_status": "experimental", "public_accuracy_validated": False, "values": {"automatic_pass_eligible": False}}}, manifest_schema=VERIFICATION_SCHEMA, rule=rule) == "REVIEW"

    # Expected plasmid size parse/auto/replay
    ref = tmp_path / "ref.fasta"
    ref.write_text(">test\nacgt\nNN\n")
    digest, length = normalized_fasta_sequence_identity(ref)
    assert length == 6 and normalized_fasta_sequence_sha256(ref) == digest
    params = normalize_ont_launch_params("ont_fastq_qc", {"expected_plasmid_size": None})
    resolve_expected_plasmid_size(params, 12000)
    assert params["expected_plasmid_size"] == 12000 and effective_expected_plasmid_size(7000, 12000) == 7000
    for bad_size in (True, False, 0, -1, 1.5, "7000"):
        with pytest.raises(ValueError, match="expected_plasmid_size"):
            normalize_ont_launch_params("ont_fastq_qc", {"expected_plasmid_size": bad_size})
    ref.write_text(">a\nACGT\n>b\nACGT\n")
    multi_d, multi_l = normalized_fasta_sequence_identity(ref)
    assert multi_l == 8 and len(multi_d) == 64
    inv = nextflow.compile_nextflow_invocation("nanopore", "fastq_qc", {"ont_workflow_id": "ont_fastq_qc", "fastq_input": str(tmp_path / "r.fq"), "expected_plasmid_size": 4321}, str(tmp_path / "out"))
    assert replay_expected_plasmid_size({}, {"execution_plan_approval": {"plan": inv.execution_plan.to_dict()}}, mode="fastq_qc")["expected_plasmid_size"] == 4321
    assert replay_expected_plasmid_size({}, mode="basecall_dna") == {}
    assert nextflow.compile_nextflow_invocation("nanopore", "fastq_qc", {"ont_workflow_id": "ont_fastq_qc", "ont_input_mode": "fastq", "fastq_input": str(tmp_path / "r.fq")}, str(tmp_path / "out2")).native_parameters.get("expected_plasmid_size") is None


@pytest.mark.asyncio
async def test_linear_topology_barcode_handoff_and_modified_completion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Linear topology disables rotating frames and flows through receipts
    plain = normalize_ont_launch_params("ont_plasmid_qc", {})
    linear = normalize_ont_launch_params("ont_plasmid_qc", {"reference_topology": "linear"})
    assert plain["enable_rotating_reference_frames"] is True and linear["enable_rotating_reference_frames"] is False
    with pytest.raises(ValueError, match="linear or circular"):
        normalize_ont_launch_params("ont_plasmid_qc", {"reference_topology": "round"})
    monkeypatch.setattr(receipts, "get_inputs_dir", lambda: tmp_path / "rcpt")
    class _StubSession:
        def add(self, _r): pass
        async def flush(self): return None
    for snap, exp in (({"is_circular": False}, "linear"), ({"is_circular": True}, "circular"), ({}, None)):
        rev = SimpleNamespace(id="rev", content_sha256=hashlib.sha256(b"ACGT").hexdigest(), snapshot={"sequence": "ACGT", "sequence_type": "dna", **snap})
        assert receipts.receipt_reference_topology(await receipts.issue_molbio_ngs_receipt(_StubSession(), sequence_id="seq", revision=rev)) == exp
    assert batches._sequencing_kits({"inputs": {"sequencing_kits": ["sqk-rbk114-96"]}, "barcoding": {"kit": "SQK-RBK114-96"}}) == ["SQK-RBK114-96", "sqk-rbk114-96"]

    # Barcode run handoff & sample sheet validation
    monkeypatch.setattr(ont_run_control, "_barcoding_kits", lambda: frozenset({"SQK-RBK114-24"}))
    assert ont_run_control._barcode_samples([{"barcode": "barcode02", "alias": "b"}, {"barcode": "barcode01", "alias": "a"}], "SQK-RBK114-24") == [{"barcode": "barcode01", "alias": "a"}, {"barcode": "barcode02", "alias": "b"}]
    with pytest.raises(ValueError, match="barcod"):
        ont_run_control._barcode_samples([{"barcode": "barcode25", "alias": "a"}], "SQK-RBK114-24")
    runs, inputs = tmp_path / "runs", tmp_path / "inputs"
    folder = runs / "group" / "sample" / "20261116_run"
    (folder / "pod5_pass" / "barcode01").mkdir(parents=True)
    (folder / "pod5_pass" / "barcode02").mkdir(parents=True)
    (folder / "pod5_fail").mkdir(parents=True)
    inputs.mkdir()
    record = SimpleNamespace(state="completed", kit="SQK-RBK114-24", output_files={"pod5": [str(folder / "pod5_pass" / "barcode01" / "a.pod5"), str(folder / "pod5_pass" / "barcode02" / "b.pod5"), str(folder / "pod5_fail" / "bad.pod5")]})
    evt = SimpleNamespace(event_type="preflight_armed", minknow_payload={"barcode_samples": [{"barcode": "barcode01", "alias": "plasmid_A"}]})
    class _CM:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
    monkeypatch.setattr(ont_run_control, "async_session", lambda: _CM())
    async def _lr(_s, _i): return record
    async def _ev(_s, _i): return [evt]
    async def _pf(_s, _i): return None
    monkeypatch.setattr(ont_run_control, "_load_run", _lr)
    monkeypatch.setattr(ont_run_control, "_events_for_run", _ev)
    monkeypatch.setattr(ont_run_control, "_preflight_for_run", _pf)
    monkeypatch.setattr(ont_run_control, "get_inputs_dir", lambda: inputs)
    monkeypatch.setattr(paths, "get_allowed_roots", lambda: {"sequencer_runs": runs, "inputs": inputs})
    ho = await ont_run_control.build_barcode_basecall_handoff("run-1")
    assert ho["pod5_dir"] == "sequencer_runs/group/sample/20261116_run/pod5_pass" and ho["barcode_kit"] == "SQK-RBK114-24"
    assert "barcode01,plasmid_A" in (inputs / ho["sample_sheet"].removeprefix("inputs/")).read_text()
    record.state = "running"
    with pytest.raises(ValueError, match="finish"):
        await ont_run_control.build_barcode_basecall_handoff("run-1")

    # Barcoded run modified-base completion checks preflight model match
    def _dumps(payload, *a, **k):
        if isinstance(payload, dict) and payload.get("schema") == "biomodstack.dorado_preflight.v1":
            payload["selection"]["modified_bases"] = "6mA"
        return json.dumps(payload, *a, **k)
    monkeypatch.setattr(lifecycle, "json", SimpleNamespace(dumps=_dumps, loads=json.loads))
    out_dir = tmp_path / "mod-complete"
    _, params = lifecycle._write_terminal_product_tree(out_dir, lock_path=ont_ngs_contract.DORADO_LOCK_PATH)
    params.update(resume_job_id="legacy", resume_work_dir="work", modified_bases="6mA")
    job = Job(id="bm-1", model_id="nanopore", mode="basecall_dna", params=params, output_dir=str(out_dir))
    anchor = ont_ngs_completion.prepare_dorado_demux_products(job, read_root=out_dir, persisted_root=out_dir)
    assert anchor["stage"] == "dorado_demux" and anchor["identities"]["unit_count"] == 1
    job_bad = Job(id="bm-2", model_id="nanopore", mode="basecall_dna", params={**params, "modified_bases": "5mC_5hmC"}, output_dir=str(out_dir))
    with pytest.raises(ont_ngs_completion.DoradoProductsUnavailable):
        ont_ngs_completion.prepare_dorado_demux_products(job_bad, read_root=out_dir, persisted_root=out_dir)
