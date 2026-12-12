from __future__ import annotations

import array
import asyncio
import json
import math
import stat
import subprocess
import sys
import types
from pathlib import Path

import pysam
import pytest

import paths
import services.ont_read_report as ont_read_report
from services.ont_read_report import (
    QSCORE_METHOD,
    REPORT_VERSION,
    build_read_report,
    load_or_build_read_report,
    poly_a_tsv_text,
    select_reads_bam,
    sha256_file,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
BUILD_REPORT_SCRIPT = REPO_ROOT / "scripts" / "build_ont_read_report.py"


def _write_bam(path: Path, *, aligned: bool) -> None:
    header = {"HD": {"VN": "1.6", "SO": "unknown"},
              "PG": [{"ID": "basecaller", "PN": "dorado", "VN": "2.1.2", "CL": "dorado basecaller hac --modified-bases 6mA"}],
              "RG": [{"ID": "rg1", "DS": "runid=r basecall_model=dna_r10.4.1_e8.2_400bps_hac@v6.0.0 modbase_models=dna_r10.4.1_e8.2_400bps_hac@v6.0.0_6mA@v1"}]}
    if aligned:
        header["SQ"] = [{"SN": "plasmid", "LN": 1000}]
    with pysam.AlignmentFile(str(path), "wb", header=header) as handle:
        for index, (sequence, mods) in enumerate([
            ("AAAACCCCGG" * 10, ("A+a?,0,0,0,0;", [250, 250, 10, 10])),  # 4 A sites called, 2 modified
            ("ACGT" * 50, ("A+a?,0,0;", [5, 5])),
            ("GGGG" * 5, None),
        ]):
            read = pysam.AlignedSegment(handle.header)
            read.query_name = f"r{index}"
            read.query_sequence = sequence
            read.query_qualities = pysam.qualitystring_to_array("5" * len(sequence))  # Q20
            if aligned and index < 2:
                read.reference_id = 0
                read.reference_start = 0
                read.cigarstring = f"{len(sequence)}M"
                read.mapping_quality = 60
            else:
                read.is_unmapped = True
            read.set_tag("qs", 20.0 + index)
            if index == 0:
                read.set_tag("mv", [6, 1, 0, 1])
            if mods:
                read.set_tag("MM", mods[0])
                read.set_tag("ML", mods[1])
            handle.write(read)
        secondary = pysam.AlignedSegment(handle.header)
        secondary.query_name = "r0"
        secondary.query_sequence = "A" * 10
        secondary.is_secondary = True
        secondary.is_unmapped = not aligned
        if aligned:
            secondary.reference_id = 0
            secondary.reference_start = 5
            secondary.cigarstring = "10M"
        handle.write(secondary)


@pytest.mark.parametrize("aligned", [False, True])
def test_read_report_summarises_yield_quality_mapping_and_modifications(tmp_path: Path, aligned: bool) -> None:
    bam = tmp_path / "calls.bam"
    _write_bam(bam, aligned=aligned)
    report = build_read_report(bam, artifact={"filename": "calls.bam"})
    assert report["schema"] == "bms.ngs.read-report.v1"
    assert report["report_version"] == REPORT_VERSION
    assert report["truncated_at_reads"] is None
    assert report["reads"] == 3
    assert report["total_bases"] == 100 + 200 + 20
    assert report["n50_read_length_bp"] == 200
    expected_p_err = (100 * 10 ** (-20.0 / 10) + 200 * 10 ** (-21.0 / 10) + 20 * 10 ** (-22.0 / 10)) / 320
    expected_unweighted_p_err = (10 ** (-20.0 / 10) + 10 ** (-21.0 / 10) + 10 ** (-22.0 / 10)) / 3
    assert report["mean_qscore"] == round(-10.0 * math.log10(expected_p_err), 3)
    assert report["unweighted_mean_qscore"] == round(-10.0 * math.log10(expected_unweighted_p_err), 3)
    assert report["qscore_method"] == QSCORE_METHOD
    assert report["median_qscore"] == 21.0
    assert report["reads_q20_or_better"] == 3
    assert report["move_tagged_reads"] == 1
    assert report["alignment"]["secondary_records"] == 1
    assert report["alignment"]["aligned"] is aligned
    assert report["alignment"]["mapped_reads"] == (2 if aligned else 0)
    (sixma,) = report["modifications"]["by_code"]
    assert sixma["code"] == "A+6mA"
    # Read 0 has 40 As (4 emitted, 2 modified); read 1 has 50 As (2 emitted, 0 modified).
    assert (sixma["called_sites"], sixma["canonical_base_sites"], sixma["threshold_emitted_sites"], sixma["modified_sites"], sixma["reads"]) == (90, 90, 6, 2, 2)
    assert sixma["modified_fraction"] == round(2 / 90, 6)
    assert sixma["emitted_modified_fraction"] == round(2 / 6, 6)
    # read 0 "AAAACCCCGG"*10 has no GATC; read 1 "ACGT"*50 neither -> no Dam sites.
    assert report["modifications"]["by_motif"] == []
    assert report["programs"][0]["program"] == "dorado"
    assert "modbase_models=" in report["read_groups"][0]["basecall_model"]
    assert sum(bin_["read_count"] for bin_ in report["read_length_histogram"]["bins"]) == 3


def test_select_reads_bam_prefers_alignment_and_skips_dimer_subsets() -> None:
    artifacts = [
        {"state": "present", "kind": "basecall_bam", "filename": "calls.bam", "artifact_id": "b"},
        {"state": "present", "kind": "alignment_bam", "relative_path": "x/dimer_reads.bam", "artifact_id": "d"},
        {"state": "present", "kind": "alignment_bam", "filename": "aligned.bam", "artifact_id": "a"},
        {"state": "present", "kind": "alignment_index", "filename": "aligned.bam.bai", "artifact_id": "i"},
    ]
    assert select_reads_bam(artifacts)["artifact_id"] == "a"
    assert select_reads_bam(artifacts[:1])["artifact_id"] == "b"
    assert select_reads_bam([{"state": "missing", "filename": "calls.bam"}]) is None
    native = [
        {"state": "present", "kind": "alignment_bam", "relative_path": "basecall/calls.bam", "artifact_id": "c"},
        {"state": "present", "kind": "alignment_bam", "relative_path": "align/sample.sorted.bam", "artifact_id": "s"},
    ]
    assert select_reads_bam(native)["artifact_id"] == "s"


def test_read_report_scores_dam_at_gatc_separately_from_other_adenines(tmp_path: Path) -> None:
    bam = tmp_path / "calls.bam"
    with pysam.AlignmentFile(str(bam), "wb", header={"HD": {"VN": "1.6"}}) as handle:
        read = pysam.AlignedSegment(handle.header)
        read.query_name = "r"
        read.query_sequence = "TTGATCTTAATTGATCTT"  # A at 3 and 15 are GATC; A at 8, 9 are not
        read.is_unmapped = True
        read.query_qualities = pysam.qualitystring_to_array("5" * 18)
        read.set_tag("MM", "A+a?,0,0,0,0;")
        read.set_tag("ML", [250, 5, 5, 250])
        handle.write(read)
    report = build_read_report(bam, artifact={})
    (overall,) = report["modifications"]["by_code"]
    assert (overall["called_sites"], overall["modified_sites"]) == (4, 2)
    assert report["modifications"]["by_motif"] == [
        {"code": "A+6mA", "motif": "GATC", "called_sites": 2, "canonical_base_sites": 2, "threshold_emitted_sites": 2, "modified_sites": 2, "modified_fraction": 1.0, "emitted_modified_fraction": 1.0},
    ]


def test_implicit_mm_mode_counts_unlisted_bases_as_unmodified_calls(tmp_path: Path) -> None:
    bam = tmp_path / "calls.bam"
    with pysam.AlignmentFile(str(bam), "wb", header={"HD": {"VN": "1.6"}}) as handle:
        read = pysam.AlignedSegment(handle.header)
        read.query_name = "r"
        read.query_sequence = "TTGATCTTAATTGATCTT"  # four A; only the first GATC A is listed
        read.is_unmapped = True
        read.query_qualities = pysam.qualitystring_to_array("5" * 18)
        read.set_tag("MM", "A+a.,0;")
        read.set_tag("ML", [250])
        handle.write(read)
    report = build_read_report(bam, artifact={})
    (overall,) = report["modifications"]["by_code"]
    assert (overall["called_sites"], overall["threshold_emitted_sites"], overall["modified_sites"]) == (4, 1, 1)
    assert report["modifications"]["by_motif"] == [
        {"code": "A+6mA", "motif": "GATC", "called_sites": 2, "canonical_base_sites": 2, "threshold_emitted_sites": 1, "modified_sites": 1, "modified_fraction": 0.5, "emitted_modified_fraction": 1.0},
    ]


def _one_read_bam(path: Path, sequence: str, mm: str, ml: list[int], *, model: str | None = None) -> None:
    header = {"HD": {"VN": "1.6"}}
    if model:
        header["RG"] = [{"ID": "rg", "DS": f"runid=r basecall_model={model}"}]
    with pysam.AlignmentFile(str(path), "wb", header=header) as handle:
        read = pysam.AlignedSegment(handle.header)
        read.query_name = "r"
        read.query_sequence = sequence
        read.is_unmapped = True
        read.query_qualities = pysam.qualitystring_to_array("5" * len(sequence))
        read.set_tag("MM", mm)
        read.set_tag("ML", ml)
        handle.write(read)


def _motifs(report: dict) -> dict:
    return {f"{row['code']}@{row['motif']}": (row["called_sites"], row["modified_sites"]) for row in report["modifications"]["by_motif"]}


def _codes(report: dict) -> dict:
    return {row["code"]: (row["called_sites"], row["modified_sites"]) for row in report["modifications"]["by_code"]}


@pytest.mark.parametrize("motif", ["CCAGG", "CCTGG"])
def test_dcm_counts_only_the_second_c_of_ccwgg(tmp_path: Path, motif: str) -> None:
    # C at 2, 3 (motif; 3 is the Dcm target), 8, 9 (motif; 9 is the target) and 14 (outside any motif).
    sequence = f"TT{motif}T{motif}TCT"
    bam = tmp_path / "calls.bam"
    # Explicit mode, every C listed: targets methylated, first Cs and the stray C not.
    _one_read_bam(bam, sequence, "C+m?,0,0,0,0,0;", [5, 250, 5, 250, 5])
    report = build_read_report(bam, artifact={})
    assert _motifs(report) == {"C+5mC@CCWGG": (2, 2)}
    (overall,) = report["modifications"]["by_code"]
    assert (overall["called_sites"], overall["modified_sites"]) == (5, 2)


def test_dcm_implicit_mode_counts_an_unlisted_target_c_as_unmethylated(tmp_path: Path) -> None:
    bam = tmp_path / "calls.bam"
    # Only the first target C (index 3) is listed; the second target (index 9) is implicitly unmodified.
    _one_read_bam(bam, "TTCCAGGTCCTGGT", "C+m.,1;", [250])
    assert _motifs(build_read_report(bam, artifact={})) == {"C+5mC@CCWGG": (2, 1)}


def test_dcm_explicit_mode_uses_canonical_motif_denominator_and_tracks_emitted(tmp_path: Path) -> None:
    bam = tmp_path / "calls.bam"
    _one_read_bam(bam, "TTCCAGGTCCTGGT", "C+m?,1;", [250])
    report = build_read_report(bam, artifact={})
    assert _motifs(report) == {"C+5mC@CCWGG": (2, 1)}
    (row,) = report["modifications"]["by_motif"]
    assert row["canonical_base_sites"] == 2
    assert row["threshold_emitted_sites"] == 1
    assert row["modified_fraction"] == 0.5
    assert row["emitted_modified_fraction"] == 1.0


def test_5hmc_is_kept_apart_from_dcm(tmp_path: Path) -> None:
    bam = tmp_path / "calls.bam"
    # Both codes on the same Cs: 5hmC high at the Dcm target, 5mC low.
    _one_read_bam(bam, "TTCCAGGT", "C+h?,0,0;C+m?,0,0;", [5, 250, 5, 5])
    report = build_read_report(bam, artifact={})
    assert _motifs(report) == {"C+5mC@CCWGG": (1, 0)}
    assert _codes(report) == {"C+5hmC": (2, 1), "C+5mC": (2, 0)}


def test_opposite_strand_dcm_call_is_read_at_the_paired_g(tmp_path: Path) -> None:
    bam = tmp_path / "calls.bam"
    # G at 5 and 6; index 5 pairs with the other strand's target C.
    _one_read_bam(bam, "TTCCAGGT", "G-m?,0,0;", [250, 5])
    report = build_read_report(bam, artifact={})
    assert _motifs(report) == {"G-5mC@CCWGG": (1, 1)}
    assert _codes(report) == {"G-5mC": (2, 1)}


@pytest.mark.parametrize("how", ["job", "model"])
def test_rna_run_names_m6a_and_shows_no_bacterial_methylase(tmp_path: Path, how: str) -> None:
    bam = tmp_path / "calls.bam"
    _one_read_bam(bam, "TTGATCTTAATTGATCTT", "A+a?,0,0,0,0;", [250, 5, 5, 250],
                  model="rna004_130bps_sup@v5.2.0" if how == "model" else None)
    report = build_read_report(bam, artifact={}, molecule_type="rna" if how == "job" else None)
    assert report["molecule_type"] == "rna"
    assert report["modifications"]["by_motif"] == []
    assert [row["code"] for row in report["modifications"]["by_code"]] == ["A+m6A"]


def test_dna_run_reports_its_molecule_and_job_setting_wins_over_the_model_name(tmp_path: Path) -> None:
    bam = tmp_path / "calls.bam"
    _one_read_bam(bam, "TTGATCTT", "A+a?,0;", [250], model="rna004_130bps_sup@v5.2.0")
    report = build_read_report(bam, artifact={}, molecule_type="dna")
    assert report["molecule_type"] == "dna" and _motifs(report) == {"A+6mA@GATC": (1, 1)}


def test_reference_list_reports_its_limit_and_the_full_counts(tmp_path: Path) -> None:
    bam = tmp_path / "many.bam"
    header = {"HD": {"VN": "1.6", "SO": "unknown"}, "SQ": [{"SN": f"ref{index}", "LN": 100} for index in range(60)]}
    with pysam.AlignmentFile(str(bam), "wb", header=header) as handle:
        for index in range(55):
            read = pysam.AlignedSegment(handle.header)
            read.query_name = f"r{index}"
            read.query_sequence = "ACGT"
            read.query_qualities = pysam.qualitystring_to_array("5555")
            read.reference_id = index
            read.reference_start = 0
            read.cigarstring = "4M"
            handle.write(read)
    alignment = build_read_report(bam, artifact={})["alignment"]
    assert (alignment["reference_count"], alignment["references_with_reads"], alignment["reference_list_limit"]) == (60, 55, 50)
    assert len(alignment["references"]) == 50 and len(alignment["reads_per_reference"]) == 50


def test_modification_block_states_its_own_method(tmp_path: Path) -> None:
    bam = tmp_path / "calls.bam"
    _one_read_bam(bam, "TTGATCTT", "A+a?,0;", [250])
    modifications = build_read_report(bam, artifact={})["modifications"]
    assert modifications["probability_threshold"] == 0.5
    assert modifications["method"] == {
        "source": "read MM/ML tags", "population": "primary reads",
        "denominator": "canonical bases of the modified base type on MM-tagged reads (threshold_emitted_sites reported separately)", "filter": "none",
    }


# --- NGS-01: Zero 200k truncation across multi-contig coordinate-sorted BAMs ---


def test_coordinate_sorted_bam_past_200k_counts_all_contigs_and_unmapped_tail(tmp_path: Path) -> None:
    assert not hasattr(ont_read_report, "MAX_READS")
    bam = tmp_path / "sorted_full.bam"
    header = {
        "HD": {"VN": "1.6", "SO": "coordinate"},
        "SQ": [{"SN": "contig_a", "LN": 1000}, {"SN": "contig_b", "LN": 1000}],
    }
    with pysam.AlignmentFile(str(bam), "wb", header=header) as handle:
        read = pysam.AlignedSegment(handle.header)
        read.query_sequence = "ACGTACGT"
        read.query_qualities = pysam.qualitystring_to_array("5" * 8)
        read.reference_id = 0
        read.reference_start = 0
        read.cigarstring = "8M"
        read.set_tag("qs", 20.0)
        read.set_tag("pt", 42, "i")
        for index in range(200_005):
            read.query_name = f"r{index}"
            if index == 200_000:
                read.reference_id = 1
            elif index == 200_003:
                read.flag = 4
                read.reference_id = -1
                read.cigarstring = None
            handle.write(read)

    report = build_read_report(bam, artifact={"filename": "sorted_full.bam"})
    assert report["truncated_at_reads"] is None
    assert report["reads"] == 200_005
    assert report["total_bases"] == 200_005 * 8
    assert report["modifications"]["method"]["population"] == "primary reads"
    alignment = report["alignment"]
    assert alignment["mapped_reads"] == 200_003
    assert alignment["unmapped_reads"] == 2
    assert alignment["reads_per_reference"] == {"contig_a": 200_000, "contig_b": 3}
    assert alignment["mapped_reads"] / report["reads"] == pytest.approx(200_003 / 200_005)
    assert report["poly_a"]["reads"] == 200_005
    assert report["poly_a"]["estimated_reads"] == 200_005
    tsv_lines = poly_a_tsv_text(bam).splitlines()
    assert len(tsv_lines) == 200_006
    assert tsv_lines[-1] == "r200004\t42\testimated"


# --- NGS-02: Base-weighted error-probability Q-scores and even-count median ---


def test_error_probability_qscore_averaging_and_even_count_median(tmp_path: Path) -> None:
    bam = tmp_path / "qscores.bam"
    header = {"HD": {"VN": "1.6"}}
    with pysam.AlignmentFile(str(bam), "wb", header=header) as handle:
        for idx, (length, qs) in enumerate([(1000, 5.0), (100, 25.0)]):
            read = pysam.AlignedSegment(handle.header)
            read.query_name = f"q{idx}"
            read.flag = 4
            read.query_sequence = "A" * length
            read.query_qualities = pysam.qualitystring_to_array("5" * length)
            read.set_tag("qs", qs)
            handle.write(read)

    report = build_read_report(bam, artifact={})
    p_err_weighted = (1000 * 10 ** (-5.0 / 10.0) + 100 * 10 ** (-25.0 / 10.0)) / 1100
    p_err_unweighted = (10 ** (-5.0 / 10.0) + 10 ** (-25.0 / 10.0)) / 2.0
    assert report["qscore_method"] == "base_weighted_error_probability"
    assert report["mean_qscore"] == round(-10.0 * math.log10(p_err_weighted), 3)
    assert report["unweighted_mean_qscore"] == round(-10.0 * math.log10(p_err_unweighted), 3)
    assert report["mean_qscore"] < 6.0  # dominated by long Q5 read, never arithmetic 15.0
    assert report["median_qscore"] == 15.0


def test_even_count_median_qscore_and_zero_error_probability_guard(tmp_path: Path) -> None:
    even_bam = tmp_path / "even.bam"
    with pysam.AlignmentFile(str(even_bam), "wb", header={"HD": {"VN": "1.6"}}) as handle:
        for idx, qs in enumerate([30.0, 10.0, 20.0, 12.0]):
            read = pysam.AlignedSegment(handle.header)
            read.query_name = f"r{idx}"
            read.flag = 4
            read.query_sequence = "ACGT" * 10
            read.query_qualities = pysam.qualitystring_to_array("5" * 40)
            read.set_tag("qs", qs)
            handle.write(read)
    even_report = build_read_report(even_bam, artifact={})
    assert even_report["median_qscore"] == 16.0

    extreme_bam = tmp_path / "extreme.bam"
    with pysam.AlignmentFile(str(extreme_bam), "wb", header={"HD": {"VN": "1.6"}}) as handle:
        read = pysam.AlignedSegment(handle.header)
        read.query_name = "r0"
        read.flag = 4
        read.query_sequence = "ACGT" * 5
        read.query_qualities = pysam.qualitystring_to_array("I" * 20)
        read.set_tag("qs", 5000.0)  # 10**(-500) underflows float64 to 0.0
        handle.write(read)
    extreme_report = build_read_report(extreme_bam, artifact={})
    assert extreme_report["mean_qscore"] == 120.0
    assert extreme_report["unweighted_mean_qscore"] == 120.0


# --- NGS-03: Opposite-strand Dam T-6mA, Dcm G-5mC, mixed implicit/explicit strands ---


def test_opposite_strand_dam_and_dcm_motifs_preserve_strand_sign(tmp_path: Path) -> None:
    bam = tmp_path / "both_strands.bam"
    # Forward GATC at 2..5 (A at 3, T at 4) and CCWGG at 8..12 (C at 9, G at 11).
    # Boundary traps: A at 0 (no preceding G), T at 1 (index < 2).
    sequence = "ATGATCTACCAGGT"
    header = {"HD": {"VN": "1.6", "SO": "unknown"}, "SQ": [{"SN": "plasmid", "LN": 100}]}
    with pysam.AlignmentFile(str(bam), "wb", header=header) as handle:
        # Forward read with both A+a (A at 0,3,7,10) and T-a (T at 1,4,6,13) + C+m (C at 5,8,9) and G-m (G at 2,11,12)
        read = pysam.AlignedSegment(handle.header)
        read.query_name = "fwd"
        read.flag = 0
        read.reference_id = 0
        read.reference_start = 0
        read.cigarstring = f"{len(sequence)}M"
        read.query_sequence = sequence
        read.query_qualities = pysam.qualitystring_to_array("5" * len(sequence))
        read.set_tag("MM", "A+a?,0,0,0,0;T-a?,0,0,0,0;C+m?,0,0,0;G-m?,0,0,0;")
        read.set_tag("ML", [250, 250, 5, 5, 250, 250, 5, 5, 5, 5, 250, 5, 250, 5])
        handle.write(read)

    report = build_read_report(bam, artifact={})
    assert _codes(report) == {
        "A+6mA": (4, 2),
        "T-6mA": (4, 2),
        "C+5mC": (3, 1),
        "G-5mC": (3, 1),
    }
    assert _motifs(report) == {
        "A+6mA@GATC": (1, 1),
        "T-6mA@GATC": (1, 1),
        "C+5mC@CCWGG": (1, 1),
        "G-5mC@CCWGG": (1, 1),
    }


def test_mixed_implicit_and_explicit_strands_do_not_bleed_across_strand(tmp_path: Path) -> None:
    bam = tmp_path / "mixed.bam"
    # Four Cs at indices 2, 3, 7, 8 (2 Dcm target Cs at 3 and 8).
    # Both strands evaluate all 4 canonical Cs while recording implicit vs explicit read counts.
    _one_read_bam(bam, "TTCCAGGCCAGGT", "C+m.,1;C-m?,0;", [250, 250])
    report = build_read_report(bam, artifact={})
    by_code = {row["code"]: row for row in report["modifications"]["by_code"]}
    assert _codes(report) == {
        "C+5mC": (4, 1),
        "C-5mC": (4, 1),
    }
    assert (by_code["C+5mC"]["implicit_reads"], by_code["C+5mC"]["explicit_reads"]) == (1, 0)
    assert (by_code["C-5mC"]["implicit_reads"], by_code["C-5mC"]["explicit_reads"]) == (0, 1)
    assert by_code["C-5mC"]["threshold_emitted_sites"] == 1
    assert _motifs(report) == {"C+5mC@CCWGG": (2, 1)}

    # Reverse combination: C+m? explicit, C-m. implicit.
    bam2 = tmp_path / "mixed2.bam"
    _one_read_bam(bam2, "TTCCAGGCCAGGT", "C+m?,1;C-m.,0;", [250, 250])
    report2 = build_read_report(bam2, artifact={})
    by_code2 = {row["code"]: row for row in report2["modifications"]["by_code"]}
    assert _codes(report2) == {
        "C+5mC": (4, 1),
        "C-5mC": (4, 1),
    }
    assert (by_code2["C+5mC"]["implicit_reads"], by_code2["C+5mC"]["explicit_reads"]) == (0, 1)
    assert (by_code2["C-5mC"]["implicit_reads"], by_code2["C-5mC"]["explicit_reads"]) == (1, 0)
    assert _motifs(report2) == {"C+5mC@CCWGG": (2, 1)}


# --- NGS-01: Standalone script pysam vs samtools streaming parity & cache reuse/invalidation ---


def _write_pysam_samtools_shim(path: Path) -> None:
    """Minimal samtools-view shim backed by pysam for host test environments without samtools binary."""
    path.write_text(
        f"#!{sys.executable}\n"
        "import sys, pysam\n"
        "args = sys.argv[1:]\n"
        "if not args or args[0] != 'view':\n"
        "    raise SystemExit(2)\n"
        "header_only = '-H' in args\n"
        "bam = args[-1]\n"
        "with pysam.AlignmentFile(bam, 'rb', check_sq=False) as h:\n"
        "    if header_only:\n"
        "        sys.stdout.write(str(h.header))\n"
        "    else:\n"
        "        for r in h.fetch(until_eof=True):\n"
        "            print(r.to_string())\n",
        encoding="utf-8",
    )
    path.chmod(0o755)


def test_standalone_build_ont_read_report_pysam_and_samtools_parity(tmp_path: Path) -> None:
    bam = tmp_path / "rich.bam"
    header = {
        "HD": {"VN": "1.6", "SO": "coordinate"},
        "SQ": [{"SN": "c1", "LN": 500}, {"SN": "c2", "LN": 500}],
        "PG": [{"ID": "dorado", "PN": "dorado", "VN": "2.1.2", "CL": "dorado basecaller hac --modified-bases 6mA 5mCG_5hmCG"}],
        "RG": [{"ID": "rg1", "DS": "runid=r1 basecall_model=dna_r10.4.1_e8.2_400bps_hac@v6.0.0"}],
    }
    with pysam.AlignmentFile(str(bam), "wb", header=header) as handle:
        # Mapped forward read with qs, mv, pt, multi-code C+mh?, forward Dam A+a.
        r0 = pysam.AlignedSegment(handle.header)
        r0.query_name = "r0"
        r0.flag = 0
        r0.reference_id = 0
        r0.reference_start = 10
        r0.cigarstring = "14M"
        r0.query_sequence = "TTGATCTTCCAGGT"
        r0.query_qualities = pysam.qualitystring_to_array("5" * 14)
        r0.set_tag("qs", 25.0)
        r0.set_tag("mv", [5, 1, 0, 1])
        r0.set_tag("pt", 40, "i")
        r0.set_tag("MM", "A+a.,0;C+mh?,1,0;")
        r0.set_tag("ML", [250, 10, 20, 240, 250])
        handle.write(r0)

        # Mapped reverse-complement read (flag=16) on contig c2 with T-a and G-m and QUAL-only (no qs).
        # Forward sequence = TTGATCTTCCAGGT -> stored revcomp = ACCTGGAAGATCAA.
        r1 = pysam.AlignedSegment(handle.header)
        r1.query_name = "r1"
        r1.flag = 16
        r1.reference_id = 1
        r1.reference_start = 20
        r1.cigarstring = "14M"
        r1.query_sequence = "ACCTGGAAGATCAA"
        r1.query_qualities = pysam.qualitystring_to_array("&" * 14)  # Q5
        r1.set_tag("pt", -1, "i")
        r1.set_tag("MM", "T-a?,2;G-m?,1;")
        r1.set_tag("ML", [250, 240])
        handle.write(r1)

        # Secondary and supplementary records (excluded from primary read counts).
        sec = pysam.AlignedSegment(handle.header)
        sec.query_name = "r0"
        sec.flag = 256
        sec.reference_id = 0
        sec.reference_start = 10
        sec.cigarstring = "14M"
        sec.query_sequence = "TTGATCTTCCAGGT"
        handle.write(sec)

        sup = pysam.AlignedSegment(handle.header)
        sup.query_name = "r0"
        sup.flag = 2048
        sup.reference_id = 1
        sup.reference_start = 5
        sup.cigarstring = "14M"
        sup.query_sequence = "TTGATCTTCCAGGT"
        handle.write(sup)

        # Unmapped tail read with qs
        u0 = pysam.AlignedSegment(handle.header)
        u0.query_name = "u0"
        u0.flag = 4
        u0.query_sequence = "ACGT" * 5
        u0.query_qualities = pysam.qualitystring_to_array("5" * 20)
        u0.set_tag("qs", 12.0)
        handle.write(u0)

    bam_sha = sha256_file(bam)
    service_report = build_read_report(
        bam,
        artifact={
            "artifact_id": None,
            "kind": "alignment_bam",
            "filename": bam.name,
            "sha256": bam_sha,
            "size_bytes": bam.stat().st_size,
            "url": None,
        },
    )

    out_pysam = tmp_path / "report_pysam.json"
    out_samtools = tmp_path / "report_samtools.json"
    shim = tmp_path / "samtools_shim.py"
    _write_pysam_samtools_shim(shim)

    subprocess.run(
        [sys.executable, str(BUILD_REPORT_SCRIPT), "--bam", str(bam), "--output", str(out_pysam), "--backend", "pysam"],
        check=True, capture_output=True, text=True,
    )
    subprocess.run(
        [
            sys.executable, str(BUILD_REPORT_SCRIPT),
            "--bam", str(bam), "--output", str(out_samtools),
            "--backend", "samtools", "--samtools-cmd", str(shim),
        ],
        check=True, capture_output=True, text=True,
    )

    pysam_doc = json.loads(out_pysam.read_text(encoding="utf-8"))
    samtools_doc = json.loads(out_samtools.read_text(encoding="utf-8"))
    assert pysam_doc == service_report
    assert samtools_doc == service_report
    assert pysam_doc["source_bam_sha256"] == bam_sha
    assert _motifs(samtools_doc) == {
        "A+6mA@GATC": (1, 1),
        "C+5mC@CCWGG": (1, 1),
        "G-5mC@CCWGG": (1, 1),
        "T-6mA@GATC": (1, 1),
    }

    # Non-BAM mock fixture must fail cleanly without creating output.
    mock_bam = tmp_path / "mock.bam"
    mock_bam.write_text("aligned-bam-fixture\n", encoding="utf-8")
    mock_out = tmp_path / "mock_report.json"
    bad = subprocess.run(
        [sys.executable, str(BUILD_REPORT_SCRIPT), "--bam", str(mock_bam), "--output", str(mock_out), "--backend", "samtools", "--samtools-cmd", str(shim)],
        capture_output=True, text=True, check=False,
    )
    assert bad.returncode != 0
    assert not mock_out.exists()


def test_precomputed_and_cached_read_report_reuse_and_sha256_invalidation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job_dir = tmp_path / "published_job" / "align"
    job_dir.mkdir(parents=True)
    cache_root = tmp_path / "analysis_cache"
    monkeypatch.setattr(paths, "get_analysis_cache_dir", lambda: cache_root)

    bam = job_dir / "aligned.bam"
    _write_bam(bam, aligned=True)
    bam_sha = sha256_file(bam)
    precomputed_path = job_dir / "read_report.json"
    artifact = {
        "artifact_id": "art-123",
        "kind": "alignment_bam",
        "filename": "aligned.bam",
        "sha256": bam_sha,
        "size_bytes": bam.stat().st_size,
        "url": "/api/jobs/j1/ngs-artifacts/art-123",
    }

    # 1. Valid adjacent read_report.json is reused without recomputing.
    precomputed_doc = build_read_report(bam, artifact={"filename": "aligned.bam", "sha256": bam_sha})
    precomputed_path.write_text(json.dumps(precomputed_doc), encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(ont_read_report, "build_read_report", lambda *a, **k: pytest.fail("should reuse precomputed report"))
        loaded = load_or_build_read_report(bam, artifact=artifact, precomputed_paths=[precomputed_path])
    assert loaded["reads"] == 3
    assert loaded["source_artifact"]["artifact_id"] == "art-123"
    assert loaded["source_artifact"]["url"] == "/api/jobs/j1/ngs-artifacts/art-123"
    assert not (cache_root / "ont_read_reports").exists()

    # 2. Stale SHA-256 or old report_version invalidates precomputed file; computes once and caches in writable analysis_cache without writing to read-only job dir.
    stale_doc = {**precomputed_doc, "source_bam_sha256": "0" * 64, "source_artifact": {**precomputed_doc["source_artifact"], "sha256": "0" * 64}}
    precomputed_path.write_text(json.dumps(stale_doc), encoding="utf-8")
    job_dir.chmod(0o555)
    try:
        recomputed = load_or_build_read_report(bam, artifact=artifact, precomputed_paths=[precomputed_path])
        assert recomputed["reads"] == 3
        assert recomputed["source_artifact"]["sha256"] == bam_sha
        cache_files = list((cache_root / "ont_read_reports").glob("*.json"))
        assert len(cache_files) == 1
        assert stat.S_IMODE(cache_files[0].stat().st_mode) == 0o444

        # 3. Subsequent call hits analysis_cache without touching build_read_report.
        with monkeypatch.context() as mp:
            mp.setattr(ont_read_report, "build_read_report", lambda *a, **k: pytest.fail("should hit analysis cache"))
            cached = load_or_build_read_report(
                bam,
                artifact={**artifact, "artifact_id": "art-999", "url": "/api/jobs/j2/ngs-artifacts/art-999"},
                precomputed_paths=[precomputed_path],
            )
        assert cached["reads"] == 3
        assert cached["source_artifact"]["artifact_id"] == "art-999"

        # 4. Different molecule_type uses a distinct cache key and computes cleanly.
        rna_report = load_or_build_read_report(bam, artifact=artifact, molecule_type="rna", precomputed_paths=[precomputed_path])
        assert rna_report["molecule_type"] == "rna"
        assert len(list((cache_root / "ont_read_reports").glob("*.json"))) == 2
    finally:
        job_dir.chmod(0o755)

    # 5. Old report_version is also invalidated even if sha256 matches.
    old_version_doc = {**precomputed_doc, "report_version": REPORT_VERSION - 1}
    precomputed_path.write_text(json.dumps(old_version_doc), encoding="utf-8")
    fresh_cache = tmp_path / "fresh_cache"
    calls = []
    orig_build = ont_read_report.build_read_report

    def tracking_build(*args, **kwargs):
        calls.append(1)
        return orig_build(*args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(ont_read_report, "build_read_report", tracking_build)
        load_or_build_read_report(bam, artifact=artifact, precomputed_paths=[precomputed_path], cache_dir=fresh_cache)
    assert len(calls) == 1


def test_router_get_ngs_read_report_reuses_precomputed_and_caches_historical(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from routers import ngs_alignment_sessions as router_mod

    job_root = tmp_path / "job_out"
    align_dir = job_root / "align"
    align_dir.mkdir(parents=True)
    bam = align_dir / "aligned.bam"
    _write_bam(bam, aligned=True)
    bam_sha = sha256_file(bam)
    cache_root = tmp_path / "analysis_cache"
    monkeypatch.setattr(paths, "get_analysis_cache_dir", lambda: cache_root)

    fake_job = types.SimpleNamespace(
        id="job-read-report-1",
        output_dir=str(job_root),
        params={"ont_molecule_type": "dna"},
        provenance={},
    )
    art_id = "a" * 64
    bam_artifact = {
        "artifact_id": art_id,
        "state": "present",
        "kind": "alignment_bam",
        "relative_path": "align/aligned.bam",
        "filename": "aligned.bam",
        "sha256": bam_sha,
        "size_bytes": bam.stat().st_size,
        "url": f"/api/jobs/{fake_job.id}/ngs-artifacts/{art_id}",
    }

    monkeypatch.setattr(router_mod, "_job_output_dir", lambda _job: job_root)
    monkeypatch.setattr(router_mod, "_job_package_authority", lambda _job: {})
    monkeypatch.setattr(router_mod.service, "build_ngs_package_artifacts", lambda *a, **k: [bam_artifact])
    monkeypatch.setattr(
        router_mod.service,
        "resolve_ngs_package_artifact",
        lambda _job_id, _aid, **kw: (Path(kw["job_output_dir"]) / "align/aligned.bam", dict(bam_artifact)),
    )

    # Historical job without adjacent read_report.json -> computes once & caches in analysis_cache.
    align_dir.chmod(0o555)
    try:
        first = asyncio.run(router_mod.get_ngs_read_report(fake_job.id, authorized_job=fake_job, poly_a_tsv=False))
        assert first["reads"] == 3
        assert first["source_artifact"]["sha256"] == bam_sha
        assert first["quick_squiggle"]["available"] is False
        assert len(list((cache_root / "ont_read_reports").glob("*.json"))) == 1

        # Second call reuses cache without invoking build_read_report.
        with monkeypatch.context() as mp:
            mp.setattr(ont_read_report, "build_read_report", lambda *a, **k: pytest.fail("router should use cache"))
            second = asyncio.run(router_mod.get_ngs_read_report(fake_job.id, authorized_job=fake_job, poly_a_tsv=False))
        assert second == first
    finally:
        align_dir.chmod(0o755)

    # Precomputed adjacent read_report.json takes priority over fresh cache.
    precomputed = build_read_report(bam, artifact={"filename": "aligned.bam", "sha256": bam_sha})
    (align_dir / "read_report.json").write_text(json.dumps(precomputed), encoding="utf-8")
    monkeypatch.setattr(paths, "get_analysis_cache_dir", lambda: tmp_path / "empty_cache")
    with monkeypatch.context() as mp:
        mp.setattr(ont_read_report, "build_read_report", lambda *a, **k: pytest.fail("router should use precomputed file"))
        third = asyncio.run(router_mod.get_ngs_read_report(fake_job.id, authorized_job=fake_job, poly_a_tsv=False))
    assert third["reads"] == 3
    assert third["source_artifact"]["url"] == bam_artifact["url"]


# --- F-01 / F-17 / F-27: Modification denominator fidelity, absent ML, reverse-strand parity, RNA U labels, dimer filename ---


def test_explicit_question_mode_avoids_denominator_inflation(tmp_path: Path) -> None:
    # 100 Cs total: 1 modified (P=0.95 -> ML=243), 1 sub-threshold emitted (P=0.10 -> ML=25),
    # and 98 omitted below Dorado's 0.05 threshold. True fraction is 1/100 = 0.01, NOT 1/2 = 0.50.
    bam = tmp_path / "qmode.bam"
    seq = "C" * 100
    _one_read_bam(bam, seq, "C+m?,0,0;", [243, 25])
    report = build_read_report(bam, artifact={})
    (row,) = report["modifications"]["by_code"]
    assert row["code"] == "C+5mC"
    assert row["called_sites"] == 100
    assert row["canonical_base_sites"] == 100
    assert row["threshold_emitted_sites"] == 2
    assert row["modified_sites"] == 1
    assert row["modified_fraction"] == 0.01
    assert row["emitted_modified_fraction"] == 0.5


def test_zero_delta_unmethylated_reads_contribute_to_implicit_and_explicit_denominators(tmp_path: Path) -> None:
    bam = tmp_path / "unmeth.bam"
    with pysam.AlignmentFile(str(bam), "wb", header={"HD": {"VN": "1.6"}}) as handle:
        # Read 1: 1 methylated Dcm site out of 2 (4 Cs total), implicit '.' mode
        r1 = pysam.AlignedSegment(handle.header)
        r1.query_name = "r1"
        r1.query_sequence = "TTCCAGGTCCTGGT"
        r1.is_unmapped = True
        r1.query_qualities = pysam.qualitystring_to_array("5" * 14)
        r1.set_tag("MM", "C+m.,1;C+h?;")
        r1.set_tag("ML", [250])
        handle.write(r1)
        # Read 2: completely unmethylated (0 deltas in BOTH '.' and '?' modes)
        r2 = pysam.AlignedSegment(handle.header)
        r2.query_name = "r2"
        r2.query_sequence = "TTCCAGGTCCTGGT"
        r2.is_unmapped = True
        r2.query_qualities = pysam.qualitystring_to_array("5" * 14)
        r2.set_tag("MM", "C+m.;C+h?;")
        r2.set_tag("ML", array.array("B", []))
        handle.write(r2)

    report = build_read_report(bam, artifact={})
    by_code = {r["code"]: r for r in report["modifications"]["by_code"]}
    assert by_code["C+5mC"]["reads"] == 2
    assert by_code["C+5mC"]["called_sites"] == 8
    assert by_code["C+5mC"]["modified_sites"] == 1
    assert by_code["C+5mC"]["modified_fraction"] == 0.125
    assert by_code["C+5hmC"]["reads"] == 2
    assert by_code["C+5hmC"]["called_sites"] == 8
    assert by_code["C+5hmC"]["modified_sites"] == 0
    # Both reads contribute 2 CCWGG sites -> 4 total, 1 modified -> 0.25
    (dcm,) = report["modifications"]["by_motif"]
    assert dcm["called_sites"] == 4
    assert dcm["modified_sites"] == 1
    assert dcm["modified_fraction"] == 0.25

    # Samtools backend matches pysam identically.
    shim = tmp_path / "samtools_shim.py"
    _write_pysam_samtools_shim(shim)
    out_sam = tmp_path / "sam.json"
    subprocess.run([sys.executable, str(BUILD_REPORT_SCRIPT), "--bam", str(bam), "--output", str(out_sam), "--backend", "samtools", "--samtools-cmd", str(shim)], check=True)
    sam_doc = json.loads(out_sam.read_text(encoding="utf-8"))
    assert sam_doc["modifications"] == report["modifications"]


def test_absent_ml_tag_defaults_to_probability_one_and_non_finite_qs_is_ignored(tmp_path: Path) -> None:
    bam = tmp_path / "absent_ml.bam"
    with pysam.AlignmentFile(str(bam), "wb", header={"HD": {"VN": "1.6"}}) as handle:
        r = pysam.AlignedSegment(handle.header)
        r.query_name = "r0"
        r.query_sequence = "TTGATCTT"
        r.is_unmapped = True
        r.query_qualities = pysam.qualitystring_to_array("5" * 8)  # Q20
        r.set_tag("qs", float("inf"))
        r.set_tag("MM", "A+a.,0;")  # No ML tag -> SAMtags 1.7 implies P=1.0 (255)
        handle.write(r)
    report = build_read_report(bam, artifact={})
    assert math.isfinite(report["mean_qscore"])
    assert report["mean_qscore"] == pytest.approx(20.0, abs=0.05)
    assert _codes(report) == {"A+6mA": (1, 1)}
    assert _motifs(report) == {"A+6mA@GATC": (1, 1)}


def test_rna_uridine_modifications_use_u_labels_while_indexing_t_in_seq(tmp_path: Path) -> None:
    bam = tmp_path / "rna_mod.bam"
    _one_read_bam(bam, "ATGCTATG", "T+17802?,0;U+19227?,1;", [240, 245], model="rna004_130bps_sup@v5.2.0")
    report = build_read_report(bam, artifact={})
    assert report["molecule_type"] == "rna"
    assert report["modifications"]["by_motif"] == []
    by_code = {row["code"]: row for row in report["modifications"]["by_code"]}
    assert set(by_code) == {"U+pseU", "U+2OmeU"}
    assert by_code["U+pseU"]["called_sites"] == 3
    assert by_code["U+pseU"]["modified_sites"] == 1
    assert by_code["U+2OmeU"]["called_sites"] == 3
    assert by_code["U+2OmeU"]["modified_sites"] == 1


def test_non_palindromic_reverse_mapped_read_modifications_match_between_pysam_and_samtools(tmp_path: Path) -> None:
    # Non-palindromic forward sequence with Dcm CCAGG at index 2..6 (target C at 3, paired G at 5)
    # Forward seq: AACCAGGAAC (3 Cs at 2,3,9; 1 CCWGG at 2..6). Revcomp stored in BAM: GTTCCTGGTT.
    bam = tmp_path / "rev_nonpal.bam"
    header = {"HD": {"VN": "1.6"}, "SQ": [{"SN": "ref", "LN": 100}]}
    with pysam.AlignmentFile(str(bam), "wb", header=header) as handle:
        r = pysam.AlignedSegment(handle.header)
        r.query_name = "rev1"
        r.flag = 16
        r.reference_id = 0
        r.reference_start = 5
        r.cigarstring = "10M"
        r.query_sequence = "GTTCCTGGTT"
        r.query_qualities = pysam.qualitystring_to_array("5" * 10)
        r.set_tag("MM", "C+m?,1;")  # 2nd C in forward seq (index 3, inside CCAGG)
        r.set_tag("ML", [250])
        handle.write(r)
    report = build_read_report(bam, artifact={})
    assert _codes(report) == {"C+5mC": (3, 1)}
    assert _motifs(report) == {"C+5mC@CCWGG": (1, 1)}
    shim = tmp_path / "samtools_shim.py"
    _write_pysam_samtools_shim(shim)
    out_sam = tmp_path / "rev_sam.json"
    subprocess.run([sys.executable, str(BUILD_REPORT_SCRIPT), "--bam", str(bam), "--output", str(out_sam), "--backend", "samtools", "--samtools-cmd", str(shim)], check=True)
    assert json.loads(out_sam.read_text(encoding="utf-8"))["modifications"] == report["modifications"]


def test_select_reads_bam_keeps_user_bam_named_with_dimer_while_skipping_internal_dimer_artifacts() -> None:
    artifacts = [
        {"state": "present", "kind": "alignment_bam", "relative_path": "multimer_qc/dimer_candidates.aligned.bam", "artifact_id": "internal1"},
        {"state": "present", "kind": "dimer_alignment_bam", "relative_path": "align/something.bam", "artifact_id": "internal2"},
        {"state": "present", "kind": "alignment_bam", "relative_path": "align/plasmid_dimer_clone1.bam", "filename": "plasmid_dimer_clone1.bam", "artifact_id": "user_dimer"},
    ]
    selected = select_reads_bam(artifacts)
    assert selected is not None and selected["artifact_id"] == "user_dimer"
