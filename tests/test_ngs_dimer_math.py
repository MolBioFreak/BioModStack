from __future__ import annotations

import csv
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
AWK_SCRIPT = ROOT / "scripts" / "dimer_single_ref_split_events.awk"
CANONICAL_SCRIPT = ROOT / "scripts" / "build_dimer_canonical_outputs.py"
DIMER_NF = ROOT / "modules" / "ngs" / "fastq_dimer_qc.nf"


def _read_tsv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle, delimiter="\t"))


def test_single_ref_split_awk_handles_hs_clips_and_non_palindromic_reverse_strand() -> None:
    # Non-palindromic 1000 bp plasmid with recombination junction connecting ref 700 -> ref 200.
    # Forward (+/+) read: seg1 q=121..320 (100H20S200M300S) at ref 501..700;
    #                     seg2 q=321..520 (320H200M100H) at ref 200..399.
    # Reverse (-/-) read of the exact same molecule:
    #                     seg1 q=101..300 (320S200M80S20H, flag=16) at ref 200..399;
    #                     seg2 q=301..500 (120H200M300H, flag=2064) at ref 501..700.
    sam_lines = "\n".join([
        "r_fwd\t0\tplasmid\t501\t60\t100H20S200M300S\t*\t0\t0\t*\t*",
        "r_fwd\t2048\tplasmid\t200\t60\t320H200M100H\t*\t0\t0\t*\t*",
        "r_rev\t16\tplasmid\t200\t60\t320S200M80S20H\t*\t0\t0\t*\t*",
        "r_rev\t2064\tplasmid\t501\t60\t120H200M300H\t*\t0\t0\t*\t*",
    ]) + "\n"
    proc = subprocess.run(
        [
            "awk",
            "-v", "ref_len=1000",
            "-v", "min_mapq=20",
            "-v", "min_seg_bp=100",
            "-v", "max_gap=50",
            "-f", str(AWK_SCRIPT),
        ],
        input=sam_lines,
        capture_output=True,
        text=True,
        check=True,
    )
    rows = [line.split("\t") for line in proc.stdout.strip().splitlines()]
    by_read = {r[0]: r for r in rows}
    assert set(by_read) == {"r_fwd", "r_rev"}
    # Forward: left_ref=700, right_ref=200, pos_mod=200, query_gap=0, orientation=+/+
    assert by_read["r_fwd"][2:8] == ["700", "200", "200", "0", "200", "+/+"]
    # Reverse: internal junction is rstart[a]=200 -> rend[b]=700 (NOT outer ends 399 -> 501),
    # and canonical pos_mod agrees at 200 with query_gap=0 (after summing 80S+20H=100).
    assert by_read["r_rev"][2:8] == ["200", "700", "200", "0", "200", "-/-"]


def test_build_dimer_canonical_outputs_deduplicates_splits_and_wraps_copy2_starts(tmp_path: Path) -> None:
    from scripts import plasmid_evidence

    ref = tmp_path / "ref.fa"
    ref.write_text(">plasmid\n" + ("ACGT" * 250) + "\n", encoding="utf-8")  # 1000 bp

    # 10 aligned dimer reads, 8 of which (>50%!) split on BOTH dimer_ref and single_ref
    # at non-boundary position 400, plus 2 continuous head-to-tail seam reads (pos_mod=0).
    # Previously combined_split = 8 + 8 = 16 > 10 aligned_dimer_reads, crashing ConstructVerify!
    summary = tmp_path / "dimer_analysis_summary.tsv"
    summary.write_text(
        "metric\tvalue\n"
        "reference_name\tplasmid\n"
        "reference_length\t1000\n"
        "boundary_window_bp\t50\n"
        "dimer_candidate_reads\t10\n"
        "aligned_dimer_reads\t10\n"
        "junction_spanning_reads\t10\n"
        "junction_event_split_reads_dimer_ref\t8\n"
        "single_ref_split_support_reads\t8\n"
        "split_support_reads\t8\n"
        "junction_event_seam_reads\t2\n"
        "boundary_window_support_reads\t0\n"
        "boundary_window_support_pct\t0.0000\n"
        "breakpoint_model_status\tsplit_supported\n"
        "screened_primary_breakpoint_position_mod_ref\t400\n"
        "screened_primary_breakpoint_support_reads\t8\n"
        "screened_primary_breakpoint_confidence\thigh\n",
        encoding="utf-8",
    )
    events = tmp_path / "dimer_junction_events.tsv"
    # Include copy-2 starts (start=1300 -> start_mod=300, NOT in boundary window [1..50, 951..1000]).
    event_lines = [
        "read_id\tstart\tend\tposition_mod_ref\tcrosses_junction\tevent_type\tmethod\tsegment_count\tleft_ref\tright_ref\tleft_mod_ref\tright_mod_ref\tmissing_bp\tmissing_left_bp\tmissing_right_bp\tsupport_bp\torientation\tcopy_transition"
    ]
    for i in range(8):
        # Copy-2 start at 1300 (old buggy start > L - w flagged every copy-2 start as boundary!)
        start = 1300 if i < 4 else 300
        event_lines.append(f"r{i}\t{start}\t{start + 400}\t400\t1\tsplit\tsplit_primary_supplementary\t2\t700\t1400\t700\t400\t699\t300\t399\t300\t+/+\t1->2")
    for i in range(8, 10):
        # Continuous seam reads have pos_mod=0 so they never poison breakpoint clusters
        event_lines.append(f"r{i}\t200\t1800\t0\t1\tseam\tseam_cross_segment\t1\t1000\t1001\t1000\t1\t0\t0\t0\t800\t+\t1->2")
    events.write_text("\n".join(event_lines) + "\n", encoding="utf-8")

    single_events = tmp_path / "dimer_single_ref_split_events.tsv"
    single_lines = ["read_id\tsegment_count\tleft_ref\tright_ref\tposition_mod_ref\tquery_gap_bp\tsupport_bp\torientation_pair\tmethod"]
    for i in range(8):
        single_lines.append(f"r{i}\t2\t700\t400\t400\t0\t300\t+/+\tsingle_ref_adjacent_split")
    single_events.write_text("\n".join(single_lines) + "\n", encoding="utf-8")

    single_profile = tmp_path / "dimer_single_ref_split_profile.tsv"
    single_profile.write_text("position_mod_ref\tsplit_support_reads\tsupport_bp_sum\tsupport_bp_mean\tsupport_pct\n400\t8\t2400\t300.0000\t100.0000\n", encoding="utf-8")

    out_call = tmp_path / "call.tsv"
    out_evidence = tmp_path / "evidence.tsv"
    out_read_events = tmp_path / "read_events.tsv"
    out_sec_anom = tmp_path / "sec_anom.tsv"
    out_sec_sum = tmp_path / "sec_sum.tsv"

    subprocess.run(
        [
            sys.executable, str(CANONICAL_SCRIPT),
            "--summary", str(summary),
            "--events", str(events),
            "--single-ref-events", str(single_events),
            "--single-ref-profile", str(single_profile),
            "--reference-fasta", str(ref),
            "--out-call", str(out_call),
            "--out-evidence", str(out_evidence),
            "--out-read-events", str(out_read_events),
            "--out-secondary-anomalies", str(out_sec_anom),
            "--out-secondary-summary", str(out_sec_sum),
        ],
        check=True,
    )

    call_rows = _read_tsv(out_call)
    ev_rows = _read_tsv(out_evidence)
    sec_rows = _read_tsv(out_sec_sum)
    read_rows = _read_tsv(out_read_events)

    # Zero double-counting: 8 deduplicated split reads (never 16!)
    assert call_rows[0]["total_split_support_reads"] == "8"
    assert len(ev_rows) == 1
    assert ev_rows[0]["position_mod_ref"] == "400"
    assert ev_rows[0]["split_support_reads"] == "8"
    assert float(ev_rows[0]["total_split_pct_of_aligned_reads"]) == pytest.approx(80.0)
    assert float(ev_rows[0]["split_pct_of_position"]) <= 100.0
    # Copy-2 starts at 1300 wrap to 300 -> 0 boundary starts!
    assert ev_rows[0]["boundary_start_reads"] == "0"
    assert float(ev_rows[0]["boundary_start_fraction"]) == 0.0
    # Canonical read events record one row per read (8 dual-evidenced splits + 2 seam = 10, not 18!)
    assert len(read_rows) == 10
    assert sum(1 for r in read_rows if r["evidence_source"] == "dimer_ref+single_ref_split") == 8
    # Downstream ConstructVerify validator succeeds cleanly without exceeding denominator
    validated = plasmid_evidence.validate_structural_rows(call_rows, sec_rows, reference_length=1000)
    assert validated["non_boundary_split_reads"] == 8
    assert validated["aligned_dimer_reads"] == 10
    assert validated["secondary_anomaly_fraction"] == pytest.approx(0.8)


def test_fastq_dimer_qc_nf_event_awk_handles_seam_pos_zero_and_reverse_strand_splits() -> None:
    text = DIMER_NF.read_text(encoding="utf-8")
    assert "real_half_circle_remap" in text
    assert "max_offsets = 512" not in text
    assert "len >= dimer && len < trimer" not in text
    assert "if (len >= dimer)" in text
    assert "start_mod = ((start - 1) % L) + 1" in text

    # Render the actual dimer_junction_events.tsv awk script from fastq_dimer_qc.nf and run real awk.
    marker_start = "| awk -v ref_len=\"\\${ref_len}\" '"
    marker_end = "' > dimer_junction_events.tsv"
    s_idx = text.index(marker_start) + len(marker_start)
    e_idx = text.index(marker_end, s_idx)
    bs = chr(92)
    awk_src = text[s_idx:e_idx].replace(bs * 2 + "t", bs + "t").replace(bs + "$", "$")

    sam_input = "\n".join([
        # Continuous head-to-tail seam read spanning 200..1800 across ref_len=1000
        "r_seam\t0\tplasmid_dimer\t200\t60\t1601M\t*\t0\t0\t*\t*",
        # Forward split read: copy 1 501..700 (+), copy 2 1400..1599 (+) -> pos_mod=400
        "r_split_fwd\t0\tplasmid_dimer\t501\t60\t200M\t*\t0\t0\t*\t*",
        "r_split_fwd\t2048\tplasmid_dimer\t1400\t60\t200M\t*\t0\t0\t*\t*",
        # Reverse split read of same junction: copy 1 501..700 (-), copy 2 1400..1599 (-) -> pos_mod=400
        "r_split_rev\t16\tplasmid_dimer\t501\t60\t200M\t*\t0\t0\t*\t*",
        "r_split_rev\t2064\tplasmid_dimer\t1400\t60\t200M\t*\t0\t0\t*\t*",
    ]) + "\n"
    proc = subprocess.run(
        ["awk", "-v", "ref_len=1000", awk_src],
        input=sam_input,
        capture_output=True,
        text=True,
        check=True,
    )
    rows = list(csv.DictReader(proc.stdout.splitlines(), delimiter="\t"))
    by_id = {r["read_id"]: r for r in rows}
    assert by_id["r_seam"]["event_type"] == "seam"
    assert by_id["r_seam"]["crosses_junction"] == "1"
    assert by_id["r_seam"]["position_mod_ref"] == "0"  # Never random 5' read start 200!
    assert by_id["r_split_fwd"]["event_type"] == "split"
    assert by_id["r_split_fwd"]["position_mod_ref"] == "400"
    assert by_id["r_split_rev"]["event_type"] == "split"
    assert by_id["r_split_rev"]["position_mod_ref"] == "400"
