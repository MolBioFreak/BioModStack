from __future__ import annotations

import csv
import importlib.util
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import build_construct_topology_evidence as topo
import build_fastq_igv_tracks as igv_tracks
import build_fastq_support_tables as support_tables
import build_host_composition as host_comp
import build_plasmid_summary as plasmid_summary
import plasmid_evidence
import write_pileup_ab1 as pileup_ab1


# --- F-05: Depth-aware AB1 consensus quality ---


def test_pileup_ab1_consensus_phred_is_depth_aware() -> None:
    q_1x = pileup_ab1.consensus_phred("A", {"A": 1.0, "C": 0.0, "G": 0.0, "T": 0.0}, depth=1)
    q_2x = pileup_ab1.consensus_phred("A", {"A": 1.0, "C": 0.0, "G": 0.0, "T": 0.0}, depth=2)
    q_100x = pileup_ab1.consensus_phred("A", {"A": 1.0, "C": 0.0, "G": 0.0, "T": 0.0}, depth=100)
    q_mixed = pileup_ab1.consensus_phred("T", {"A": 0.0, "C": 0.4, "G": 0.0, "T": 0.6}, depth=100)
    q_zero = pileup_ab1.consensus_phred("A", {"A": 1.0, "C": 0.0, "G": 0.0, "T": 0.0}, depth=0)
    assert 10 <= q_1x <= 20, f"1x read must not claim Q60; got Q{q_1x}"
    assert q_1x < q_2x < q_100x == 60
    assert q_mixed == 4
    assert q_zero == 0


# --- F-06: Per-base support dedup, 0x704 filtering, tie-break, insertion ambiguity ---


def test_build_fastq_support_tables_filters_0x704_dedups_splits_and_flags_insertions(tmp_path: Path) -> None:
    ref = tmp_path / "ref.fa"
    ref.write_text(">p\nACGTAC\n", encoding="utf-8")
    fake_samtools = tmp_path / "fake_samtools.py"
    fake_samtools.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "assert sys.argv[1:4] == ['view', '-F', '1796'], sys.argv\n"
        # r1 primary + supplementary overlapping pos 1..3 (must count r1 only ONCE per pos!)
        "print('r1\t0\tp\t1\t60\t6M\t*\t0\t0\tACGTAC\tIIIIII\tSA:Z:p,1,+,3M3S,60,0;')\n"
        "print('r1\t2048\tp\t1\t60\t3M3H\t*\t0\t0\tACG\tIII')\n"
        # r2 primary with an insertion at pos 2 (2M2I4M) and a tie at pos 4 (A vs T -> ref T wins tie)
        "print('r2\t0\tp\t1\t60\t2M2I4M\t*\t0\t0\tACGGGTAC\tIIIIIIII')\n"
        # r3 has SEQ='*' and must be safely skipped without crashing
        "print('r3\t0\tp\t1\t60\t6M\t*\t0\t0\t*\t*')\n"
        # r4 is a duplicate (0x400) that must be filtered defensively even if samtools emits it
        "print('r4\t1024\tp\t1\t60\t6M\t*\t0\t0\tTTTTTT\tIIIIII')\n",
        encoding="utf-8",
    )
    fake_samtools.chmod(0o755)
    out = tmp_path / "support.tsv"
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "build_fastq_support_tables.py"),
            "--bam", str(tmp_path / "dummy.bam"),
            "--reference-fasta", str(ref),
            "--out-per-base-support", str(out),
            "--min-depth", "2",
            "--samtools-cmd", str(fake_samtools),
        ],
        check=True,
    )
    rows = list(csv.DictReader(out.open(encoding="utf-8"), delimiter="\t"))
    assert len(rows) == 6
    # Position 1: r1 (once, NOT twice!) + r2 -> depth 2, consensus A
    assert int(rows[0]["depth"]) == 2
    assert rows[0]["consensus_base"] == "A"
    # Position 2: r2 has 2bp insertion after pos 2 (1/2 = 0.5 >= 0.25) -> flagged ambiguous
    assert int(rows[1]["insertion_count"]) == 1
    assert rows[1]["ambiguous"] == "true"
    # Position 4: r1 has T, r2 has T (wait: r2=AC|GG|GTAC -> pos 1=A, 2=C, ins=GG, 3=G, 4=T, 5=A, 6=C)
    assert rows[3]["consensus_base"] == "T"


# --- F-07: IGV tracks breakpoint localization, H+S clips, depth normalization, weighted GC ---


def test_build_fastq_igv_tracks_places_breakpoints_at_clipped_ends_and_normalizes_by_depth(tmp_path: Path) -> None:
    # Verify H+S consecutive clip summing
    span, lead, trail, n_offs = igv_tracks.parse_cigar_details("30H15S100M20S40H")
    assert (span, lead, trail, n_offs) == (100, 45, 60, [])

    # Verify split breakpoint lands at trailing clipped end (pos 100), NOT alignment start (pos 1)
    ref = tmp_path / "ref.fa"
    # 10 full 10-bp windows + 1 short 2-bp trailing window (102 bp total)
    seq = ("GCGCGCGCGC" * 5) + ("ATATATATAT" * 5) + "GG"
    ref.write_text(f">p\n{seq}\n", encoding="utf-8")
    cov = tmp_path / "cov.tsv"
    cov_lines = ["reference\tposition\tdepth"]
    for p in range(1, len(seq) + 1):
        # First half has 100x depth, second half has 10x depth
        cov_lines.append(f"p\t{p}\t{100 if p <= 50 else 10}")
    cov.write_text("\n".join(cov_lines) + "\n", encoding="utf-8")

    fake_samtools = tmp_path / "fake_samtools.py"
    fake_samtools.write_text(
        f"#!{sys.executable}\n"
        # 10 split reads in high-depth window ending at pos 20 (trailing clip 25S -> bp at 20, NOT 1)
        + "for i in range(10):\n"
        + "    print(f'hi{i}\t0\tp\t1\t60\t20M25S\t*\t0\t0\t" + "A" * 45 + "\t" + "I" * 45 + "\tSA:Z:p,60,+,25M20S,60,0;')\n"
        # 1 split read in low-depth window ending at pos 70 (1/10x == 10/100x density!)
        + "print('lo0\t0\tp\t51\t60\t20M25S\t*\t0\t0\t" + "A" * 45 + "\t" + "I" * 45 + "\tSA:Z:p,1,+,25M20S,60,0;')\n"
        # Noise 3bp soft-clip below --min-clip-bp 15 must be ignored
        + "print('noise\t0\tp\t31\t60\t3S10M3S\t*\t0\t0\t" + "A" * 16 + "\t" + "I" * 16 + "')\n",
        encoding="utf-8",
    )
    fake_samtools.chmod(0o755)

    split_bg = tmp_path / "split.bg"
    soft_bg = tmp_path / "soft.bg"
    gcz_bg = tmp_path / "gcz.bg"
    subprocess.run(
        [
            sys.executable, str(SCRIPTS / "build_fastq_igv_tracks.py"),
            "--bam", str(tmp_path / "a.bam"),
            "--reference-fasta", str(ref),
            "--coverage-tsv", str(cov),
            "--samtools-cmd", str(fake_samtools),
            "--window-bp", "10",
            "--min-clip-bp", "15",
            "--out-coverage-depth", str(tmp_path / "cov.bg"),
            "--out-position-gradient", str(tmp_path / "grad.bg"),
            "--out-gc-content", str(tmp_path / "gc.bg"),
            "--out-gc-zscore", str(gcz_bg),
            "--out-split-read-density", str(split_bg),
            "--out-softclip-density", str(soft_bg),
            "--out-junction-hotspots-bed", str(tmp_path / "hot.bed"),
            "--out-report-sites-bed", str(tmp_path / "sites.bed"),
            "--out-report-sites-tsv", str(tmp_path / "sites.tsv"),
        ],
        check=True,
    )
    split_vals = {(int(c[1]), int(c[2])): float(c[3]) for c in (l.split("\t") for l in split_bg.read_text().splitlines())}
    soft_vals = {(int(c[1]), int(c[2])): float(c[3]) for c in (l.split("\t") for l in soft_bg.read_text().splitlines())}
    # Split breakpoint must be in 10..20 (pos 20), NOT 0..10 (pos 1)!
    assert split_vals[(0, 10)] == 0.0
    assert split_vals[(10, 20)] == pytest.approx(split_vals[(60, 70)], rel=1e-6)
    assert split_vals[(10, 20)] == pytest.approx(10.0 / 1000.0, rel=1e-6)
    # 3bp soft-clip at pos 31..40 must be filtered out by --min-clip-bp 15
    assert soft_vals[(30, 40)] == 0.0

    # Weighted GC Z-score: 50 bp at 100%, 50 bp at 0%, 2 bp at 100% -> mean = 5200/102 = 50.9804% (not unweighted 54.55%)
    gcz_vals = [float(l.split("\t")[3]) for l in gcz_bg.read_text().splitlines()]
    # Window 0 (100% GC) and window 5 (0% GC) should be nearly symmetric around 0
    assert abs(gcz_vals[0] + gcz_vals[5]) < 0.06


# --- F-08 & F-11: Origin-wrap tolerance, H+S clip summing, linear_end_measurements, kit regex ---


def test_origin_wrap_allows_adapter_clips_and_microhomology_overlap() -> None:
    # Real ONT origin-wrapping read: 25 bp leading adapter soft-clip, 10 bp microhomology overlap at origin,
    # 20 bp trailing adapter clip, and combined H+S clip on supplementary record.
    ref_len = 5000
    seg1 = topo.alignment_segment(0, 4501, 60, "25S500M510S")     # q=[25, 525), ref=4501..5000
    seg2 = topo.alignment_segment(2048, 1, 60, "500H15S500M20S")  # q=[515, 1015), ref=1..500 (10 bp overlap, 20 bp tail clip)
    assert seg1["query_length"] == seg2["query_length"] == 1035
    assert topo.valid_origin_wrap_pair(seg1, seg2, reference_length=ref_len, edge=200)
    assert plasmid_evidence.valid_origin_wrap_read_count({"r1": [seg1, seg2]}, reference_length=ref_len, edge=200) == 1


def test_linear_end_measurements_excludes_supplementary_and_deletions_and_kit_regex() -> None:
    segments = {
        "r1": [
            {"reference_start": 1, "reference_end": 100, "supplementary": False, "cigar": "20M60D20M"},
            {"reference_start": 1, "reference_end": 100, "supplementary": True, "cigar": "100M"},
        ]
    }
    measured = plasmid_evidence.linear_end_measurements(segments, 100, edge=5)
    assert measured["aligned_reads"] == 1
    # First window (1..50) has only positions 1..20 covered (20/50 = 0.4), NOT 1.0 (deletion) and NOT 2.0 (supplementary)!
    assert measured["mean_depth_first_window"] == pytest.approx(0.4, abs=1e-6)
    assert measured["mean_depth_last_window"] == pytest.approx(0.4, abs=1e-6)
    assert plasmid_evidence.library_prep_from_kits(["SQK-RLB001"]) == "rapid"
    assert plasmid_evidence.library_prep_from_kits(["SQK-RNA004"]) == "ligation"
    assert plasmid_evidence.library_prep_from_kits(["SQK-PCB114"]) == "ligation"


# --- F-10: Host composition AS comparison, I exclusion, overlapping supplementary dedup, duplicate QNAMEs ---


def test_host_composition_prefers_as_excludes_insertions_dedups_supps_and_preserves_dup_qnames(tmp_path: Path) -> None:
    fq = tmp_path / "reads.fastq"
    fq.write_text(
        "@r_as\n" + "A" * 1000 + "\n+\n" + "I" * 1000 + "\n"
        "@r_ins\n" + "A" * 1000 + "\n+\n" + "I" * 1000 + "\n"
        "@r_ovl\n" + "A" * 1000 + "\n+\n" + "I" * 1000 + "\n"
        "@r_dup\n" + "A" * 500 + "\n+\n" + "I" * 500 + "\n"
        "@r_dup\n" + "A" * 600 + "\n+\n" + "I" * 600 + "\n",
        encoding="utf-8",
    )
    plasmid_sam = tmp_path / "plasmid.sam"
    plasmid_sam.write_text(
        "@SQ\tSN:plasmid\tLN:5000\n"
        # r_as: same 800M length on both, but host has much higher AS (plasmid has mismatches)
        "r_as\t0\tplasmid\t1\t60\t800M200S\t*\t0\t0\t*\t*\tAS:i:900\n"
        # r_ins: 400M400I200S on plasmid (only 400 ref-aligned bases, NOT 800!) vs 600M400S on host
        "r_ins\t0\tplasmid\t1\t60\t400M400I200S\t*\t0\t0\t*\t*\n"
        # r_ovl: overlapping primary + supplementary covering same [0, 400) -> 400 bases, NOT 800!
        "r_ovl\t0\tplasmid\t1\t60\t400M600S\t*\t0\t0\t*\t*\n"
        "r_ovl\t2048\tplasmid\t100\t60\t400M600H\t*\t0\t0\t*\t*\n"
        "r_dup\t0\tplasmid\t1\t60\t500M\t*\t0\t0\t*\t*\n",
        encoding="utf-8",
    )
    host_sam = tmp_path / "host.sam"
    host_sam.write_text(
        "@SQ\tSN:chr\tLN:4000000\n"
        "r_as\t0\tchr\t1\t60\t800M200S\t*\t0\t0\t*\t*\tAS:i:1600\n"
        "r_ins\t0\tchr\t1\t60\t600M400S\t*\t0\t0\t*\t*\n"
        "r_ovl\t0\tchr\t1\t60\t500M500S\t*\t0\t0\t*\t*\n",
        encoding="utf-8",
    )
    out = tmp_path / "host.json"
    assert host_comp.main([
        "--sample", "s", "--reads-fastq", str(fq),
        "--plasmid-sam", str(plasmid_sam), "--host-sam", str(host_sam), "--out", str(out),
    ]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    # Duplicate QNAME r_dup preserved: 5 total reads (2 plasmid, 3 host: r_as, r_ins, r_ovl)
    assert doc["denominator"]["total_reads"] == 5
    assert doc["categories"]["host"]["reads"] == 3
    assert doc["categories"]["plasmid"]["reads"] == 2


# --- F-12: Virtual gel log-space binning & coverage min/max band ---


def test_plasmid_summary_svg_renders_minmax_band_and_log_space_gel() -> None:
    pts = [
        {"position_1based": 1, "end_1based": 10, "minimum_depth": 20, "maximum_depth": 100},
        {"position_1based": 11, "end_1based": 20, "minimum_depth": 5, "maximum_depth": 80},
    ]
    cov_svg = plasmid_summary.coverage_svg(pts, 20, "s1")
    assert cov_svg.count("<polygon") == 2
    assert cov_svg.count("<polyline") == 2
    # High-MW bins (10-12 kb) must not stack overlapping 3px rects
    bins = [{"start_bp": bp, "end_bp_exclusive": bp + 100, "read_count": 10, "base_count": 10 * (bp + 50)} for bp in range(10000, 12000, 100)]
    gel = plasmid_summary.gel_svg(bins, "s1")
    assert 'height="3"' not in gel
    assert gel.count('<rect x="70"') >= 5


# --- F-13: Linear verification profiles ---


def test_linear_construct_verify_profiles_exist_and_require_zero_origin_wraps() -> None:
    profiles = json.loads((ROOT / "config/ngs/construct_verify_profiles.json").read_text(encoding="utf-8"))["profiles"]
    for name in ("linear_amplicon_v1", "linear_construct_v1"):
        assert name in profiles
        prof = profiles[name]
        assert prof["expected_topology"] == "linear"
        assert prof["min_origin_spanning_reads"] == 0


# --- F-04 / F-23 / F-25: FastqPlasmidQC primary-mapped multimer metrics, POD5/BAM accounting, standalone defaults ---


def test_fastq_plasmid_qc_nf_f04_f23_f25_contracts() -> None:
    text = (ROOT / "modules/ngs/fastq_plasmid_qc.nf").read_text(encoding="utf-8")
    assert "params.job_id ?: 'local'" in text
    assert "allowSourceReadCountFallback = (inputMode != 'fastq')" in text
    assert "unmapped_long_reads" in text
    assert "mean_read_to_reference_length_ratio" in text
    assert "--min-clip-bp ${igvMinClipBp}" in text
    assert "--min-depth ${perBaseMinDepth}" in text
    # Execute the actual BAM accounting awk from fastq_plasmid_qc.nf on mixed plasmid + unmapped E. coli reads
    marker_start = "| awk -F '" + chr(92) + "t' -v d="
    s_idx = text.index(marker_start)
    q_start = text.index("'\n", s_idx) + 2
    q_end = text.index("' > bam.accounting.tmp", q_start)
    bs = chr(92)
    awk_src = text[q_start:q_end].replace(bs * 2 + "n", bs + "n").replace(bs + "$", "$")
    sam_lines = "\n".join([
        # 1 monomer mapped (3000 bp)
        "r_mono\t0\tp\t1\t60\t3000M\t*\t0\t0\t" + "A" * 3000 + "\t*",
        # 1 dimer mapped (6000 bp)
        "r_dimer\t0\tp\t1\t60\t6000M\t*\t0\t0\t" + "A" * 6000 + "\t*",
        # 1 unmapped E. coli 12 kb gDNA read (must go to unmapped_long_reads, NOT trimer_plus_reads!)
        "r_ecoli\t4\t*\t0\t0\t*\t*\t0\t0\t" + "A" * 12000 + "\t*",
        # 1 supplementary alignment of r_dimer (must NOT double count)
        "r_dimer\t2048\tp\t1\t60\t3000M3000H\t*\t0\t0\t" + "A" * 3000 + "\t*",
    ]) + "\n"
    proc = subprocess.run(
        ["awk", "-F", "\t", "-v", "d=4500", "-v", "t=7500", awk_src],
        input=sam_lines,
        text=True,
        capture_output=True,
        check=True,
    )
    fields = proc.stdout.strip().split()
    m, u, pm, pu, sec, sup, pdimer, ptrimer, ulong = [int(x) for x in fields[:9]]
    pm_mean = float(fields[9])
    assert (m, u, pm, pu, sec, sup) == (3, 1, 2, 1, 0, 1)
    assert (pdimer, ptrimer, ulong) == (1, 0, 1)
    assert pm_mean == pytest.approx(4500.0, abs=0.01)
