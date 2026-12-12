"""Coordinate, reverse-strand k-1 shift, descending RNA PAF/Tabix, SAM shape, and Contract B metric tests."""
from __future__ import annotations

import hashlib
import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pysam
import pytest

from services import ont_signal_workbench as service

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_runtime(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


producer_runtime = _load_runtime("comparison_producer_runtime", "scripts/ont_squigulator_runtime.py")
renderer_runtime = _load_runtime("comparison_renderer_runtime", "scripts/ont_signal_comparison_runtime.py")


@pytest.mark.parametrize("rna", [False, True])
@pytest.mark.parametrize("orientation", ["forward", "reverse"])
def test_native_full_contig_paf_preserves_rna_signal_direction_and_reverse_k_minus_1_shift(
    tmp_path: Path, rna: bool, orientation: str
) -> None:
    left, right = (6, 0) if rna else (0, 6)
    fields = [
        "read", "258", "0", "258", "+", "virtual", "6", str(left), str(right),
        "6", "6", "255", "sc:f:1.0", "sh:f:0.0", "ss:Z:43,43,43,43,43,43,",
    ]
    path = tmp_path / "native.paf"
    path.write_text("\t".join(fields) + "\n", encoding="ascii")
    observed = producer_runtime._parse_paf(path, "read", "virtual", 10, 5, rna=rna)
    normalized = producer_runtime._normalize_paf(
        observed, contig="reference", contig_length=100, start=11, end=20, orientation=orientation,
    ).strip().split("\t")
    assert normalized[4] == ("+" if orientation == "forward" else "-")
    base = 10 if orientation == "forward" else 14  # end(20) - target_span(6) == 14 (k - 1 = 4 shift)
    assert normalized[5:9] == ["reference", "100", str(base + left), str(base + right)]
    with pytest.raises(ValueError, match="coordinate span"):
        producer_runtime._parse_paf(path, "read", "virtual", 10, 5, rna=not rna)


@pytest.mark.parametrize("molecule_type", ["dna", "rna"])
def test_comparison_native_tabix_preserves_descending_rna_truth(tmp_path: Path, molecule_type: str) -> None:
    left, right = (16, 10) if molecule_type == "rna" else (10, 16)
    line = f"read\t258\t0\t258\t+\tref\t100\t{left}\t{right}\t6\t6\t255\tss:Z:43,43,43,43,43,43,"
    parent = tmp_path / "native.paf"
    parent.write_text(line + "\n", encoding="ascii")
    indexed, _ = renderer_runtime.indexed_simulated_reference_mapping(parent, tmp_path, molecule_type)
    with pysam.TabixFile(str(indexed)) as src:
        assert list(src.fetch("ref", 10, 16)) == [line]
    bounded, _ = renderer_runtime.bounded_real_reference_mapping(indexed, "read", tmp_path, "ref", 11, 16, molecule_type)
    with pysam.TabixFile(str(bounded)) as src:
        assert list(src.fetch("ref", 10, 16)) == [line]


def test_producer_sam_normalization_reverse_shift_and_shape_validation(tmp_path: Path) -> None:
    source = tmp_path / "source.sam"
    dest = tmp_path / "normalized.sam"
    valid = (
        "@SQ\tSN:input-1\tLN:8\n"
        "generated-1\t0\tinput-1\t1\t255\t8M\t*\t0\t0\tAACCGGTT\t*"
        "\tsi:Z:0,80,0,8\tss:Z:10,10,10,10,10,10,10,10,\n"
    )
    kwargs = dict(generated_id="generated-1", contig="plasmid", contig_length=100, start=10, orientation="forward", sequence="AACCGGTT")
    source.write_text(valid, encoding="ascii")
    producer_runtime._normalize_sam(source, dest, **kwargs)
    assert "\tsi:Z:0,80,9,17\t" in dest.read_text(encoding="ascii")

    rev_dest = tmp_path / "normalized-rev.sam"
    producer_runtime._normalize_sam(
        source, rev_dest, generated_id="generated-1", contig="plasmid",
        contig_length=100, start=10, orientation="reverse", sequence="AACCGGTT", kmer_length=9,
    )
    assert "\tsi:Z:0,80,17,25\t" in rev_dest.read_text(encoding="ascii")

    source.write_text(valid.replace("\t8M\t", "\t1M\t"), encoding="ascii")
    with pytest.raises(ValueError, match="^Squigulator SAM alignment shape is invalid$"):
        producer_runtime._normalize_sam(source, dest, **kwargs)
    source.write_text(valid.split("\tsi:Z:")[0] + "\n", encoding="ascii")
    with pytest.raises(ValueError, match="^Squigulator SAM sequence identity is invalid$"):
        producer_runtime._normalize_sam(source, dest, **kwargs)

    # Calibration & signal length receipt checks
    paf = ["read-1", "104", "0", "104"]
    coherent = {"signal_length": 104, "calibration_fields": {"digitisation": 8192, "offset": 13.380569389019, "range": 1536.598389, "sampling_rate": 5000}}
    producer_runtime.validate_profile_signal_receipt(coherent, paf, "dna-r10-min")
    with pytest.raises(ValueError, match="signal length diverges"):
        producer_runtime.validate_profile_signal_receipt({**coherent, "signal_length": 128}, paf, "dna-r10-min")
    with pytest.raises(ValueError, match="calibration diverges"):
        producer_runtime.validate_profile_signal_receipt({**coherent, "calibration_fields": {**coherent["calibration_fields"], "sampling_rate": 4000}}, paf, "dna-r10-min")


def test_selected_read_span_from_indexed_artifact_handles_descending_rna_and_non_origin_dna(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "results"
    mapping_dir = root / "ont_signal_workbench" / "mappings" / "m-rna-dna"
    mapping_dir.mkdir(parents=True)
    monkeypatch.setattr(service, "get_results_dir", lambda: root)

    for name, line, start_col, end_col, read_id, contig in (
        ("dna.paf", "read-dna\t2000\t0\t2000\t+\tplasmid\t200\t500\t700\t200\t200\t255\tss:Z:10,\n", 7, 8, "read-dna", "plasmid"),
        ("rna.paf", "read-rna\t2000\t0\t2000\t+\ttranscript1\t200\t700\t500\t200\t200\t255\tss:Z:10,\n", 8, 7, "read-rna", "transcript1"),
    ):
        paf = mapping_dir / name
        paf.write_text(line, encoding="utf-8")
        gz = Path(f"{paf}.gz")
        pysam.tabix_compress(str(paf), str(gz), force=True)
        pysam.tabix_index(str(gz), seq_col=5, start_col=start_col, end_col=end_col, zerobased=True, force=True)
        idx = Path(f"{gz}.tbi")
        art = SimpleNamespace(
            kind="realign_paf", managed_relative_path=str(gz),
            sha256=hashlib.sha256(gz.read_bytes()).hexdigest(), size_bytes=gz.stat().st_size,
            validation_receipt={"index_sha256": hashlib.sha256(idx.read_bytes()).hexdigest(), "index_size_bytes": idx.stat().st_size, "record_count": 1},
        )
        assert service._selected_read_span_from_indexed_artifact(
            art, read_id, contig, 510, 560, reference_contig_lengths={contig: 5000}
        ) == {"contig": contig, "start": 501, "end": 700, "strand": "+"}


def test_comparison_compatibility_factory_range_rna002_and_contract_b_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    varied = service._derive_ideal_comparison_compatibility(
        simulated_profile={"molecule_type": "dna", "flow_cell_generation": "R10.4.1", "device_class": "MinION", "sample_rate": 5000, "digitisation": 8192, "range": 1536.598389, "compatibility_floor": "approximate_profile"},
        mapping_profile={"molecule_type": "dna", "basecall_model_id": "dna_r10.4.1_e8.2_400bps_sup@v4.3.0", "kmer_length": 9},
        move_source={"molecule_type": "dna", "basecall_model_id": "dna_r10.4.1_e8.2_400bps_sup@v4.3.0", "source_runtime_identity": {"authority_state": "verified"}},
        raw_header={"sample_frequency": "5000", "digitisation": "8192", "range": "1412.75"},
        run_receipt={"flow_cell_generation": "R10.4.1", "device_class": "MinION"},
    )
    assert varied["disposition"] == "approximate_profile" and varied["mismatches"] == []

    rna002 = service._derive_ideal_comparison_compatibility(
        simulated_profile={"molecule_type": "rna", "flow_cell_generation": "R9.4.1", "device_class": "MinION", "sample_rate": 3012, "digitisation": 8192, "range": 1138.0, "compatibility_floor": "approximate_profile"},
        mapping_profile={"molecule_type": "rna", "basecall_model_id": "rna002_70bps_hac@v3", "kmer_length": 5},
        move_source={"molecule_type": "rna", "basecall_model_id": "rna002_70bps_hac@v3", "source_runtime_identity": {"authority_state": "verified"}},
        raw_header={"sample_frequency": "3012", "digitisation": "8192", "range": "1200.0"},
        run_receipt={"flow_cell_generation": "R9.4.1", "device_class": "MinION"},
    )
    assert rna002["disposition"] == "approximate_profile" and rna002["mismatches"] == []

    # Contract B quantitative comparison metrics + opaque sandbox CSP injection
    real_paf, sim_paf = tmp_path / "real.paf", tmp_path / "sim.paf"
    real_paf.write_text("real-1\t8\t0\t8\t+\tchr1\t100\t10\t14\t4\t4\t255\tss:Z:2,2,2,2,\n", encoding="utf-8")
    sim_paf.write_text("sim-1\t8\t0\t8\t+\tchr1\t100\t10\t14\t4\t4\t255\tss:Z:2,2,2,2,\n", encoding="utf-8")
    real_b, sim_b = tmp_path / "real.blow5", tmp_path / "sim.blow5"
    real_b.write_bytes(b"r")
    sim_b.write_bytes(b"s")
    signals = {
        "real-1": [102.0, 102.0, 112.0, 112.0, 122.0, 122.0, 132.0, 132.0],
        "sim-1": [100.0, 100.0, 110.0, 110.0, 120.0, 120.0, 130.0, 130.0],
    }
    class _FakeSlow5:
        def __init__(self, *_a, **_k): pass
        def get_read(self, rid, pA=True): return {"signal": signals[rid]}
        def close(self): pass

    monkeypatch.setitem(sys.modules, "pyslow5", types.SimpleNamespace(Open=_FakeSlow5))
    metrics = renderer_runtime.compute_comparison_metrics(
        real_blow5=real_b, real_read_id="real-1", real_paf=real_paf,
        simulated_blow5=sim_b, simulated_read_id="sim-1", simulated_paf=sim_paf,
        start=11, end=14, orientation="forward", scale_mode="none", base_shift=0,
    )
    assert metrics["aligned_events"] == 4 and metrics["strand"] == "+" and metrics["scale_mode"] == "none"
    assert metrics["pearson_r"] == pytest.approx(1.0) and metrics["spearman_r"] == pytest.approx(1.0)
    assert metrics["rmse_pa"] == pytest.approx(2.0) and metrics["mad_pa"] == pytest.approx(2.0) and metrics["mean_offset_pa"] == pytest.approx(2.0)

    html_path = tmp_path / "comparison.html"
    html_path.write_text("<!DOCTYPE html><html><head><title>cmp</title></head><body>Bokeh</body></html>", encoding="utf-8")
    renderer_runtime._inject_labels(html_path, real_label="REAL", simulated_label="SIM", comparison_metrics=metrics)
    rendered = html_path.read_text(encoding="utf-8")
    assert "Content-Security-Policy" in rendered and "'unsafe-eval'" in rendered and "Pearson r: 1.000" in rendered
