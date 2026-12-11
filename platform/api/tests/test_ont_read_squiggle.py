from __future__ import annotations

import uuid
from array import array
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pod5
import pysam
import pytest

from services.ont_read_report import RNA_MOD_CODE_NAMES, OntReadReportError
from services.ont_read_squiggle import list_reads, read_squiggle

READ_ID = "3f1c2b8e-1a2b-4c3d-8e9f-0a1b2c3d4e5f"


def _write_pod5(path: Path, samples: int) -> None:
    signal = (np.arange(samples) % 200).astype(np.int16)
    read = pod5.Read(
        read_id=uuid.UUID(READ_ID),
        end_reason=pod5.EndReason(pod5.EndReasonEnum.SIGNAL_POSITIVE, False),
        calibration=pod5.Calibration(offset=0.0, scale=1.0),
        pore=pod5.Pore(channel=1, well=1, pore_type="r10"),
        read_number=1, start_sample=0, median_before=100.0,
        num_reads_since_mux_change=0, time_since_mux_change=0.0,
        run_info=pod5.RunInfo(
            acquisition_id="a", acquisition_start_time=datetime(2026, 1, 1, tzinfo=timezone.utc), adc_max=2047, adc_min=-2048,
            context_tags={}, experiment_name="t", flow_cell_id="f", flow_cell_product_code="p", protocol_name="p",
            protocol_run_id="r", protocol_start_time=datetime(2026, 1, 1, tzinfo=timezone.utc), sample_id="s", sample_rate=5000,
            sequencing_kit="k", sequencer_position="x", sequencer_position_type="y", software="s", system_name="s",
            system_type="s", tracking_id={},
        ),
        signal=signal,
    )
    with pod5.Writer(path) as writer:
        writer.add_read(read)


def _write_bam(path: Path, sequence: str, moves: list[int], trimmed: int, *, ns: int | None = None,
               model: str | None = None) -> None:
    header = {"HD": {"VN": "1.6"}}
    if model:
        header["RG"] = [{"ID": "rg", "DS": f"runid=r basecall_model={model}"}]
    with pysam.AlignmentFile(str(path), "wb", header=header) as handle:
        read = pysam.AlignedSegment(handle.header)
        read.query_name = READ_ID
        read.query_sequence = sequence
        read.is_unmapped = True
        read.query_qualities = pysam.qualitystring_to_array("5" * len(sequence))
        read.set_tag("qs", 20.0)
        read.set_tag("ts", trimmed)
        if ns is not None:
            read.set_tag("ns", ns)
        read.set_tag("mv", array("b", [6, *moves]))
        read.set_tag("MM", "A+a?,1;")  # second A is called
        read.set_tag("ML", [240])
        handle.write(read)


def test_squiggle_segments_signal_per_base_with_modification_probability(tmp_path: Path) -> None:
    sequence = "CAGAT"
    moves = [1, 0, 1, 1, 0, 0, 1, 1]  # base starts at blocks 0, 2, 3, 6, 7
    trimmed = 12
    pod5_dir = tmp_path / "pod5"
    pod5_dir.mkdir()
    _write_pod5(pod5_dir / "reads.pod5", samples=trimmed + len(moves) * 6 + 30)
    bam = tmp_path / "calls.bam"
    _write_bam(bam, sequence, moves, trimmed)

    listed = list_reads(bam)
    assert listed["total_primary_reads"] == 1
    assert listed["reads"][0]["modified_calls"] == {"A+6mA": 1}

    view = read_squiggle(bam, pod5_dir, READ_ID, start_base=1, bases=10)
    assert view["schema"] == "bms.ngs.read-squiggle.v1"
    assert (view["start_base"], view["end_base"]) == (1, 5)
    assert view["sample_offset"] == trimmed + 2 * 6
    assert [(b["base"], b["sample_start"], b["sample_end"]) for b in view["bases"]] == [
        ("A", 0, 6), ("G", 6, 24), ("A", 24, 30), ("T", 30, 36),
    ]
    assert len(view["signal_pa"]) == 36
    assert view["signal_pa"][0] == float(view["sample_offset"] % 200)
    assert view["bases"][2]["modifications"] == {"A+6mA": round(240.5 / 256, 4)}
    assert view["bases"][0]["modifications"] == {}


def test_squiggle_refuses_reads_without_moves_or_signal(tmp_path: Path) -> None:
    pod5_dir = tmp_path / "pod5"
    pod5_dir.mkdir()
    bam = tmp_path / "calls.bam"
    _write_bam(bam, "CAGAT", [1, 0, 1, 1, 0, 0, 1, 1], 0)
    with pytest.raises(OntReadReportError, match="not in this run's POD5"):
        read_squiggle(bam, pod5_dir, READ_ID)
    with pytest.raises(OntReadReportError, match="not in this run's basecall BAM"):
        read_squiggle(bam, pod5_dir, "00000000-0000-0000-0000-000000000000")
    with pytest.raises(OntReadReportError, match="UUID"):
        read_squiggle(bam, pod5_dir, "../etc/passwd")
    _write_pod5(pod5_dir / "reads.pod5", samples=200)
    _write_bam(bam, "CAG", [1, 0, 1, 1, 0, 0, 1, 1], 0)
    with pytest.raises(OntReadReportError, match="move table does not match"):
        read_squiggle(bam, pod5_dir, READ_ID)


MOVES = [1, 0, 1, 1, 0, 0, 1, 1]  # in signal order, bases start at blocks 0, 2, 3, 6, 7


def _setup(tmp_path: Path, *, trimmed: int, samples: int, ns: int | None, model: str | None = None) -> tuple[Path, Path]:
    pod5_dir = tmp_path / "pod5"
    pod5_dir.mkdir()
    _write_pod5(pod5_dir / "reads.pod5", samples=samples)
    bam = tmp_path / "calls.bam"
    _write_bam(bam, "CAGAT", MOVES, trimmed, ns=ns, model=model)
    return bam, pod5_dir


def test_signal_past_the_last_whole_block_stays_with_the_last_base(tmp_path: Path) -> None:
    # 12 trimmed + 8 blocks of 6 = 60; the basecaller called up to sample 64 of 67.
    bam, pod5_dir = _setup(tmp_path, trimmed=12, samples=67, ns=64)
    view = read_squiggle(bam, pod5_dir, READ_ID, start_base=1, bases=10)
    assert view["final_partial_block_samples"] == 4 and view["signal_order"] == "5_prime_first"
    assert [(b["base"], b["sample_start"], b["sample_end"]) for b in view["bases"]] == [
        ("A", 0, 6), ("G", 6, 24), ("A", 24, 30), ("T", 30, 40),
    ]
    assert len(view["signal_pa"]) == 40
    assert view["signal_pa"][-1] == float(63 % 200)  # the last called sample, not sample 59


def test_an_ns_that_breaks_the_partial_block_rule_is_not_used(tmp_path: Path) -> None:
    # A whole stride or more past the blocks is not a partial block; the whole blocks stand.
    bam, pod5_dir = _setup(tmp_path, trimmed=12, samples=90, ns=66)
    view = read_squiggle(bam, pod5_dir, READ_ID, start_base=1, bases=10)
    assert view["final_partial_block_samples"] == 0 and view["bases"][-1]["sample_end"] == 36


def test_rna_signal_runs_against_the_called_sequence(tmp_path: Path) -> None:
    bam, pod5_dir = _setup(tmp_path, trimmed=12, samples=67, ns=64, model="rna004_130bps_hac@v5.1.0")
    view = read_squiggle(bam, pod5_dir, READ_ID, start_base=0, bases=10)
    assert view["signal_order"] == "3_prime_first" and view["sample_offset"] == 12
    # The first signal block belongs to the last called base; the partial block ends the first called base.
    assert [(b["index"], b["base"], b["sample_start"], b["sample_end"]) for b in view["bases"]] == [
        (4, "T", 0, 12), (3, "A", 12, 18), (2, "G", 18, 36), (1, "A", 36, 42), (0, "C", 42, 52),
    ]
    assert view["bases"][1]["modifications"] == {f"A+{RNA_MOD_CODE_NAMES.get('a', 'a')}": round(240.5 / 256, 4)}
    # A window is chosen in sequence positions and drawn from the matching stretch of signal.
    window = read_squiggle(bam, pod5_dir, READ_ID, start_base=3, bases=10)
    assert [(b["index"], b["sample_start"], b["sample_end"]) for b in window["bases"]] == [(4, 0, 12), (3, 12, 18)]
    assert window["sample_offset"] == 12 and len(window["signal_pa"]) == 18
    # The same BAM read as DNA keeps the forward order.
    assert read_squiggle(bam, pod5_dir, READ_ID, molecule_type="dna")["signal_order"] == "5_prime_first"


def test_quick_squiggle_is_offered_only_when_its_own_pod5_and_basecall_bam_are_there(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace
    import paths
    from routers import ngs_alignment_sessions as router
    pod5_dir = tmp_path / "inputs" / "pod5"
    pod5_dir.mkdir(parents=True)
    monkeypatch.setattr(paths, "get_allowed_roots", lambda: {"inputs": tmp_path / "inputs"})
    calls = [{"state": "present", "relative_path": "basecall/calls.bam"}]
    job = lambda **params: SimpleNamespace(params=params)
    assert router.quick_squiggle_availability(job(pod5_dir=str(pod5_dir)), calls) == {"available": True, "reason": None}
    # External BAM with move tags, no POD5 of its own.
    assert router.quick_squiggle_availability(job(bam_path="/x/moves.bam"), calls) == {
        "available": False, "reason": "This run did not start from POD5, so it has no raw signal."}
    assert router.quick_squiggle_availability(job(pod5_dir=str(tmp_path / "inputs" / "gone")), calls)["reason"] == "This run's POD5 input is no longer available."
    assert router.quick_squiggle_availability(job(pod5_dir=str(tmp_path)), calls)["available"] is False  # outside the allowed roots
    assert router.quick_squiggle_availability(job(pod5_dir=str(pod5_dir)), [{"state": "present", "relative_path": "align/aligned.bam"}]) == {
        "available": False, "reason": "This run published no basecall BAM."}


def test_barcode_membership_scopes_source_calls_before_sort_and_trace(tmp_path: Path) -> None:
    source, pod5_dir = _setup(tmp_path, trimmed=12, samples=67, ns=64)
    member = tmp_path / "unit.bam"
    other_id = str(uuid.uuid4())
    longer_id = str(uuid.uuid4())
    with pysam.AlignmentFile(str(source), "rb", check_sq=False) as handle:
        read = next(handle)
        with pysam.AlignmentFile(str(member), "wb", template=handle) as unit:
            read.set_tag("mv", None)  # the unit proves membership, not move coordinates
            unit.write(read)
            read.query_name = longer_id
            unit.write(read)
            read.query_name = other_id
            read.is_secondary = True
            unit.write(read)
    with pysam.AlignmentFile(str(source), "wb", header={"HD": {"VN": "1.6"}}) as calls:
        read.is_secondary = False
        read.query_sequence = "CAGATAA"
        calls.write(read)  # longer, but in a different barcode
        read.query_name = longer_id
        read.query_sequence = "CAGATA"
        read.set_tag("mv", array("b", [6, 1, 1, 1, 1, 1, 1]))
        calls.write(read)
        read.query_name = READ_ID
        read.query_sequence = "CAGAT"
        read.set_tag("mv", array("b", [6, *MOVES]))
        calls.write(read)
    result = list_reads(source, limit=1, membership_bam=member)
    assert result["total_primary_reads"] == 2
    assert [(r["read_id"], r["has_moves"]) for r in result["reads"]] == [(longer_id, True)]
    # The exact endpoint does not treat the list limit as a membership boundary.
    assert read_squiggle(source, pod5_dir, READ_ID, membership_bam=member) == read_squiggle(source, pod5_dir, READ_ID)
    with pytest.raises(OntReadReportError, match="not in this barcode"):
        read_squiggle(source, pod5_dir, other_id, membership_bam=member)


def _write_reverse_aligned_bam(path: Path, forward_sequence: str, moves: list[int], trimmed: int, *,
                               ns: int | None = None, model: str | None = None) -> None:
    """Write a reverse-strand aligned BAM record where SEQ is revcomp(forward_sequence) and mv stays in read order."""
    revcomp = forward_sequence.translate(str.maketrans("ACGT", "TGCA"))[::-1]
    header: dict = {"HD": {"VN": "1.6"}, "SQ": [{"SN": "ref1", "LN": 1000}]}
    if model:
        header["RG"] = [{"ID": "rg", "DS": f"runid=r basecall_model={model}"}]
    with pysam.AlignmentFile(str(path), "wb", header=header) as handle:
        read = pysam.AlignedSegment(handle.header)
        read.query_name = READ_ID
        read.flag = 16  # mapped on reverse strand
        read.reference_id = 0
        read.reference_start = 100
        read.mapping_quality = 60
        read.cigar = [(0, len(revcomp))]
        read.query_sequence = revcomp
        read.query_qualities = pysam.qualitystring_to_array("5" * len(revcomp))
        read.set_tag("qs", 20.0)
        read.set_tag("ts", trimmed)
        if ns is not None:
            read.set_tag("ns", ns)
        read.set_tag("mv", array("b", [6, *moves]))
        # Forward sequence is non-palindromic ACGTT -> second base (index 1 = C) is 5mC in forward read order
        # In SAM MM/ML spec, reverse-mapped C+m? counts C on the reverse complement (G in SEQ) from 3'->5'.
        read.set_tag("MM", "C+m?,0;")
        read.set_tag("ML", [230])
        handle.write(read)


def test_reverse_aligned_non_palindromic_dna_and_rna_use_forward_sequence(tmp_path: Path) -> None:
    # Non-palindromic sequence ACGTT (revcomp is AACGT, completely distinct bases at every index)
    forward_seq = "ACGTT"
    moves = [1, 0, 1, 1, 0, 0, 1, 1]  # base blocks: 0..12, 12..18, 18..36, 36..42, 42..48
    trimmed = 12
    pod5_dir = tmp_path / "pod5"
    pod5_dir.mkdir()
    _write_pod5(pod5_dir / "reads.pod5", samples=trimmed + len(moves) * 6 + 30)

    dna_bam = tmp_path / "dna_rev.bam"
    _write_reverse_aligned_bam(dna_bam, forward_seq, moves, trimmed, model="dna_r10.4.1_e8.2_400bps_sup@v5.0.0")
    dna_view = read_squiggle(dna_bam, pod5_dir, READ_ID, start_base=0, bases=10)
    assert dna_view["signal_order"] == "5_prime_first"
    assert [(b["index"], b["base"], b["sample_start"], b["sample_end"]) for b in dna_view["bases"]] == [
        (0, "A", 0, 12), (1, "C", 12, 18), (2, "G", 18, 36), (3, "T", 36, 42), (4, "T", 42, 48),
    ]
    # Modification at forward-read index 1 (C) must land on base C, not complement G or wrong end
    assert dna_view["bases"][1]["modifications"] == {"C+5mC": round(230.5 / 256, 4)}
    assert all(dna_view["bases"][i]["modifications"] == {} for i in (0, 2, 3, 4))

    rna_bam = tmp_path / "rna_rev.bam"
    _write_reverse_aligned_bam(rna_bam, forward_seq, moves, trimmed, ns=64, model="rna004_130bps_sup@v5.0.0")
    rna_view = read_squiggle(rna_bam, pod5_dir, READ_ID, start_base=0, bases=10)
    assert rna_view["signal_order"] == "3_prime_first"
    # 3'->5' signal order over forward ACGTT: index 4 (T), 3 (T), 2 (G), 1 (C), 0 (A)
    assert [(b["index"], b["base"], b["sample_start"], b["sample_end"]) for b in rna_view["bases"]] == [
        (4, "T", 0, 12), (3, "T", 12, 18), (2, "G", 18, 36), (1, "C", 36, 42), (0, "A", 42, 52),
    ]
    assert rna_view["bases"][3]["base"] == "C"
    assert rna_view["bases"][3]["modifications"] == {f"C+{RNA_MOD_CODE_NAMES.get('m', 'm')}": round(230.5 / 256, 4)}
