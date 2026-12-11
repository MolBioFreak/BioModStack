#!/usr/bin/env python3
"""Deterministically generate ground-truth synthetic sequencing controls.

Outputs compact, byte-reproducible FASTA, FASTQ.gz, and coordinate-sorted/indexed
BAM fixtures under ``<output_dir>/synthetic/`` alongside ``ground_truth.json`` and
``manifest.sha256``. Designed to exercise real ONT/NGS math and edge cases:

  (a) Non-palindromic plasmid FASTA + forward/reverse-strand aligned BAM (with
      bimodal Phred Q for error-space vs arithmetic Q verification, plus
      secondary/supplementary/unmapped records) + CIGAR ``N`` spliced Direct-RNA
      BAM (with RNA004 ``@RG``/``mv``/``pt`` tags and a U-alphabet RNA FASTA) +
      CIGAR ``=``/``X`` (``minimap2 --eqx``) BAM.
  (b) Synthetic head-to-tail circular dimer FASTA + aligned BAMs + FASTQ.gz
      combining sub-monomer fragments, monomer reads, circular origin-wrap reads
      (exact, soft-clipped, and micro-homology overlap/gap), clean head-to-tail
      dimer reads, and true non-boundary split-deletion reads (both strands).
  (c) Exact known ``MM``/``ML`` modification BAMs in both explicit ``?`` mode
      (with threshold-omitted low-probability bases) and implicit ``.`` mode
      (including zero-delta unmethylated reads): multi-mod DNA 5mC+5hmC
      (``C+m?``, ``C+h?``) + 6mA (``A+a?``) including origin-spanning Dam/Dcm
      sites, plus Direct-RNA m6A (``A+a``), inosine (``A+17596``), m5C
      (``C+m``), and pseudouridine (``T+17802``).
  (d) Multi-contig bacterial FASTA (+ multi-contig BAM) + linear amplicon FASTA
      (+ FASTQ.gz) + compressed ``.fastq.gz`` with policy-rejected short and
      low-Q reads.
"""

from __future__ import annotations

import argparse
import array
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import random
import sys
from typing import Any

import pysam

SCHEMA_VERSION = "biomodstack.sequencing_synthetic_controls.v1"
SEED = 20261210
MOD_PROB_THRESHOLD = 0.5

_COMPLEMENT = str.maketrans("ACGTNacgtnUu", "TGCANtgcanAa")


def revcomp(seq: str) -> str:
    return seq.translate(_COMPLEMENT)[::-1]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def default_output_root() -> Path:
    bms_data = os.environ.get("BMS_DATA", "").strip()
    base = Path(bms_data).expanduser() if bms_data else (Path.home() / ".biomodstack")
    return base / "test_corpus" / "sequencing"


def write_fasta(path: Path, records: list[tuple[str, str]], *, index: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for name, seq in records:
            fh.write(f">{name}\n")
            for start in range(0, len(seq), 80):
                fh.write(seq[start : start + 80] + "\n")
    if index:
        fai = Path(str(path) + ".fai")
        if fai.exists():
            fai.unlink()
        pysam.faidx(str(path))


def write_fastq_gz(path: Path, records: list[tuple[str, str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
            for name, seq, qual in records:
                assert len(seq) == len(qual), f"FASTQ length mismatch for {name}"
                gz.write(f"@{name}\n{seq}\n+\n{qual}\n".encode("ascii"))


def q_char(q: int) -> str:
    return chr(max(0, min(93, q)) + 33)


def error_space_mean_q(qualities: list[int]) -> float:
    mean_err = sum(10.0 ** (-q / 10.0) for q in qualities) / len(qualities)
    return -10.0 * math.log10(mean_err)


def compute_n50(lengths: list[int]) -> int:
    if not lengths:
        return 0
    ordered = sorted(lengths, reverse=True)
    half = sum(ordered) / 2.0
    acc = 0
    for length in ordered:
        acc += length
        if acc >= half:
            return length
    return ordered[-1]


def build_non_palindromic_plasmid(length: int = 3600) -> tuple[str, dict[str, Any]]:
    """Generate a deterministic non-palindromic circular plasmid with known Dam/Dcm motifs.

    Ensures an origin-spanning Dam ``GATC`` site across positions ``[L-1, L, 1, 2]``
    (1-based) by placing ``GA`` at the 3' end and ``TC`` at the 5' start.
    """
    rng = random.Random(SEED + 1)
    # Asymmetric base composition across halves so revcomp is maximally distinct
    first_half_weights = (0.34, 0.24, 0.24, 0.18)
    second_half_weights = (0.20, 0.28, 0.22, 0.30)
    bases = list("ACGT")
    seq_list = rng.choices(bases, weights=first_half_weights, k=length // 2) + rng.choices(
        bases, weights=second_half_weights, k=length - (length // 2)
    )
    # Scrub accidental GATC / CCAGG / CCTGG so we control motif coordinates cleanly
    seq = "".join(seq_list)
    for motif, repl in (("GATC", "GATG"), ("CCAGG", "CCAAG"), ("CCTGG", "CCTAG")):
        while motif in seq:
            seq = seq.replace(motif, repl)
    chars = list(seq)

    # Origin-spanning Dam GATC: positions L-2, L-1 (0-based) = GA; positions 0, 1 = TC
    chars[0:2] = list("TC")
    chars[length - 2 : length] = list("GA")

    # Plant interior Dam (GATC) and Dcm (CCAGG / CCTGG) motifs at exact 0-based starts
    interior_dam_0 = [300, 750, 1250, 1850, 2400, 3050]
    interior_dcm_0 = [450, 950, 1500, 2100, 2700, 3300]
    for pos in interior_dam_0:
        chars[pos : pos + 4] = list("GATC")
    for idx, pos in enumerate(interior_dcm_0):
        motif = "CCAGG" if idx % 2 == 0 else "CCTGG"
        chars[pos : pos + 5] = list(motif)

    final_seq = "".join(chars)
    assert len(final_seq) == length
    assert final_seq != revcomp(final_seq), "Plasmid must be non-palindromic"

    # Scan circularly (doubled sequence, starts in [0, length)) for exact motif catalog
    doubled = final_seq + final_seq
    dam_starts_1based = [i + 1 for i in range(length) if doubled[i : i + 4] == "GATC"]
    dcm_starts_1based = [
        i + 1 for i in range(length) if doubled[i : i + 5] in {"CCAGG", "CCTGG"}
    ]
    origin_dam = [p for p in dam_starts_1based if p + 3 > length]
    origin_dcm = [p for p in dcm_starts_1based if p + 4 > length]
    assert origin_dam == [length - 1], f"Expected origin-spanning Dam at {length - 1}, got {origin_dam}"

    # Exact methylated 1-based positions within motifs:
    # Dam GATC: '+' A at start+1, '-' T at start+2 (A on reverse strand)
    # Dcm CCWGG: '+' 2nd C at start+1, '-' G at start+3 (2nd C on reverse strand)
    meta = {
        "contig": "pBMS_Control_3600",
        "length_bp": length,
        "topology": "circular",
        "is_palindromic": False,
        "gc_fraction": round((final_seq.count("G") + final_seq.count("C")) / length, 6),
        "dam_gatc_starts_1based": dam_starts_1based,
        "dam_gatc_count": len(dam_starts_1based),
        "origin_spanning_dam_starts_1based": origin_dam,
        "dcm_ccwgg_starts_1based": dcm_starts_1based,
        "dcm_ccwgg_count": len(dcm_starts_1based),
        "origin_spanning_dcm_starts_1based": origin_dcm,
    }
    return final_seq, meta


def make_move_table(seq_len: int, stride: int, rng: random.Random) -> tuple[array.array, int, int]:
    """Construct a valid Dorado-compatible move table summing to ``seq_len``."""
    moves: list[int] = []
    for _ in range(seq_len):
        moves.append(1)
        extra_zeros = rng.randint(0, 2)
        moves.extend([0] * extra_zeros)
    ts = 120
    ns = ts + stride * len(moves) + 40
    return array.array("b", [stride] + moves), ts, ns


def write_sorted_indexed_bam(
    bam_path: Path, header: dict[str, Any], segments: list[pysam.AlignedSegment]
) -> None:
    """Write a coordinate-sorted, indexed BAM without invoking samtools sort (avoids @PG path leaks)."""
    bam_path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(
        segments,
        key=lambda seg: (
            seg.reference_id if seg.reference_id >= 0 else 10**9,
            seg.reference_start if seg.reference_start >= 0 else 10**9,
            seg.query_name or "",
            seg.flag,
        ),
    )
    with pysam.AlignmentFile(bam_path, "wb", header=header) as out:
        for seg in ordered:
            out.write(seg)
    bai = Path(str(bam_path) + ".bai")
    if bai.exists():
        bai.unlink()
    pysam.index(str(bam_path))


def build_mm_ml_tags(
    orig_seq: str,
    mod_groups: list[tuple[str, str, str, str, dict[int, int]]],
) -> tuple[str, array.array]:
    """Encode SAMtags ``MM`` and ``ML`` for an original 5'->3' read sequence.

    ``mod_groups`` entries are ``(canonical_base, strand_char, code, mode_char, {orig_idx: ml_uint8})``.
    """
    mm_parts: list[str] = []
    ml_values: list[int] = []
    for canonical, strand_char, code, mode_char, idx_to_ml in mod_groups:
        base_positions = [i for i, b in enumerate(orig_seq) if b == canonical]
        pos_to_rank = {pos: rank for rank, pos in enumerate(base_positions)}
        selected = sorted(idx_to_ml.keys())
        deltas: list[int] = []
        prev_rank = -1
        for orig_idx in selected:
            if orig_idx not in pos_to_rank:
                raise ValueError(
                    f"Index {orig_idx} is base {orig_seq[orig_idx]!r}, expected {canonical!r}"
                )
            rank = pos_to_rank[orig_idx]
            deltas.append(rank - prev_rank - 1)
            prev_rank = rank
            ml_values.append(int(idx_to_ml[orig_idx]))
        header_token = f"{canonical}{strand_char}{code}{mode_char}"
        if deltas:
            mm_parts.append(header_token + "," + ",".join(str(d) for d in deltas) + ";")
        else:
            mm_parts.append(header_token + ";")
    return "".join(mm_parts), array.array("B", ml_values)


def mutate_base(base: str) -> str:
    return {"A": "G", "G": "A", "C": "T", "T": "C"}[base]


def generate_fixture_a(
    syn_dir: Path, plasmid_seq: str, plasmid_meta: dict[str, Any]
) -> dict[str, Any]:
    """Fixture (a): non-palindromic plasmid, reverse-strand BAM, CIGAR N RNA BAM, CIGAR =/X BAM."""
    rng = random.Random(SEED + 10)
    contig = plasmid_meta["contig"]
    plen = len(plasmid_seq)

    plasmid_fa = syn_dir / "non_palindromic_plasmid.fa"
    write_fasta(plasmid_fa, [(contig, plasmid_seq)], index=True)

    # 1) Reverse-strand + forward-strand aligned BAM with bimodal Q scores & non-primary flags
    rev_bam = syn_dir / "reverse_strand_aligned.bam"
    rev_header = {
        "HD": {"VN": "1.6", "SO": "coordinate"},
        "SQ": [{"SN": contig, "LN": plen}],
        "RG": [{"ID": "rg_dna_sim", "DS": "basecall_model=dna_r10.4.1_e8.2_400bps_sup@v5.0.0"}],
    }
    # Plant 2 known reverse-strand-verified SNPs at 1-based ref positions 620 and 2210
    snp_positions_0 = [619, 2209]
    snp_spec = [
        {"pos_1based": p + 1, "ref": plasmid_seq[p], "alt": mutate_base(plasmid_seq[p])}
        for p in snp_positions_0
    ]
    rev_segments: list[pysam.AlignedSegment] = []
    primary_read_qs: list[float] = []
    primary_all_base_qs: list[int] = []
    primary_lengths: list[int] = []
    fwd_count = 0
    rev_count = 0
    for idx in range(16):
        is_rev = idx >= 6  # 6 forward, 10 reverse
        start = 100 + (idx % 4) * 120
        read_len = 2400 if idx % 2 == 0 else 1800
        if start + read_len > plen:
            start = plen - read_len - 50
        sub = list(plasmid_seq[start : start + read_len])
        nm = 0
        for sp in snp_positions_0:
            if start <= sp < start + read_len and is_rev:
                sub[sp - start] = mutate_base(sub[sp - start])
                nm += 1
        # Alternate Q10 and Q30 across primary reads to strongly separate arithmetic vs error-space Q
        qval = 10 if idx % 2 == 0 else 30
        seg = pysam.AlignedSegment()
        seg.query_name = f"ctrl_rev_{idx:02d}_{'minus' if is_rev else 'plus'}"
        seg.query_sequence = "".join(sub)
        seg.flag = 16 if is_rev else 0
        seg.reference_id = 0
        seg.reference_start = start
        seg.mapping_quality = 60
        seg.cigartuples = [(0, read_len)]
        seg.query_qualities = array.array("B", [qval] * read_len)
        seg.set_tag("RG", "rg_dna_sim")
        seg.set_tag("NM", nm)
        seg.set_tag("AS", read_len * 2 - nm * 6)
        seg.set_tag("qs", float(qval))
        rev_segments.append(seg)
        primary_read_qs.append(float(qval))
        primary_all_base_qs.extend([qval] * read_len)
        primary_lengths.append(read_len)
        if is_rev:
            rev_count += 1
        else:
            fwd_count += 1

    # Add 2 secondary (0x100), 2 supplementary (0x800), and 2 unmapped (0x4) reads for -F 2308 tests
    for extra_idx, (flag, label) in enumerate(
        [(256, "sec0"), (272, "sec1_rev"), (2048, "supp0"), (2064, "supp1_rev")]
    ):
        seg = pysam.AlignedSegment()
        seg.query_name = f"ctrl_nonprimary_{label}"
        seg.query_sequence = plasmid_seq[500 : 500 + 600]
        seg.flag = flag
        seg.reference_id = 0
        seg.reference_start = 500 + extra_idx * 50
        seg.mapping_quality = 0 if (flag & 256) else 45
        seg.cigartuples = [(0, 600)]
        seg.query_qualities = array.array("B", [20] * 600)
        seg.set_tag("RG", "rg_dna_sim")
        rev_segments.append(seg)
    for unm_idx in range(2):
        seg = pysam.AlignedSegment()
        seg.query_name = f"ctrl_unmapped_{unm_idx}"
        seg.query_sequence = "ACGT" * 125
        seg.flag = 4
        seg.reference_id = -1
        seg.reference_start = -1
        seg.mapping_quality = 0
        seg.query_qualities = array.array("B", [15] * 500)
        seg.set_tag("RG", "rg_dna_sim")
        rev_segments.append(seg)

    write_sorted_indexed_bam(rev_bam, rev_header, rev_segments)

    # 2) CIGAR N spliced Direct-RNA BAM + multi-contig RNA reference (DNA T and RNA U variants)
    rna_rng = random.Random(SEED + 20)
    bases = list("ACGT")
    gene_a = list("".join(rna_rng.choices(bases, k=2400)))
    # Canonical GT..AG introns at [450..850) (len 400) and [1150..1650) (len 500)
    # Exons: E1=[200..450) (250bp), E2=[850..1150) (300bp), E3=[1650..1900) (250bp)
    gene_a[450:452] = list("GT")
    gene_a[848:850] = list("AG")
    gene_a[1150:1152] = list("GT")
    gene_a[1648:1650] = list("AG")
    gene_a_seq = "".join(gene_a)
    gene_b_seq = "".join(rna_rng.choices(bases, k=1200))

    spliced_ref_fa = syn_dir / "spliced_rna_ref.fa"
    write_fasta(
        spliced_ref_fa,
        [("tx_geneA_spliced", gene_a_seq), ("tx_geneB_constitutive", gene_b_seq)],
        index=True,
    )
    # Also emit U-alphabet RNA reference FASTA for Direct-RNA reference ingestion checks
    spliced_ref_u_fa = syn_dir / "spliced_rna_ref_u.fa"
    write_fasta(
        spliced_ref_u_fa,
        [
            ("tx_geneA_spliced", gene_a_seq.replace("T", "U")),
            ("tx_geneB_constitutive", gene_b_seq.replace("T", "U")),
        ],
        index=True,
    )

    spliced_bam = syn_dir / "spliced_rna_cigar_n.bam"
    rna_model = "rna004_130bps_sup@v5.1.0"
    spliced_header = {
        "HD": {"VN": "1.6", "SO": "coordinate"},
        "SQ": [
            {"SN": "tx_geneA_spliced", "LN": len(gene_a_seq)},
            {"SN": "tx_geneB_constitutive", "LN": len(gene_b_seq)},
        ],
        "RG": [{"ID": "rg_rna004", "DS": f"basecall_model={rna_model}"}],
    }
    spliced_seq = gene_a_seq[200:450] + gene_a_seq[850:1150] + gene_a_seq[1650:1900]
    assert len(spliced_seq) == 800
    polya_lengths = [45, 52, 60, 68, 75, 84, 92, 105, 50, 64, 78, 90]
    spliced_segments: list[pysam.AlignedSegment] = []
    for idx, pt_len in enumerate(polya_lengths):
        is_rev = idx >= 8  # 8 forward, 4 reverse
        seg = pysam.AlignedSegment()
        seg.query_name = f"rna_spliced_{idx:02d}_{'minus' if is_rev else 'plus'}"
        seg.query_sequence = spliced_seq
        seg.flag = 16 if is_rev else 0
        seg.reference_id = 0
        seg.reference_start = 200
        seg.mapping_quality = 60
        # 250M 400N 300M 500N 250M => ref_end = 200 + 250 + 400 + 300 + 500 + 250 = 1900
        seg.cigartuples = [(0, 250), (3, 400), (0, 300), (3, 500), (0, 250)]
        seg.query_qualities = array.array("B", [22] * len(spliced_seq))
        mv, ts, ns = make_move_table(len(spliced_seq), stride=10, rng=rna_rng)
        seg.set_tag("RG", "rg_rna004")
        seg.set_tag("mv", mv)
        seg.set_tag("ts", ts)
        seg.set_tag("ns", ns)
        seg.set_tag("pt", pt_len)
        seg.set_tag("NM", 0)
        seg.set_tag("XS", "-" if is_rev else "+")
        seg.set_tag("qs", 22.0)
        spliced_segments.append(seg)
    write_sorted_indexed_bam(spliced_bam, spliced_header, spliced_segments)

    # 3) CIGAR =/X (--eqx) aligned BAM with move tables
    eqx_bam = syn_dir / "cigar_eqx_aligned.bam"
    eqx_header = {
        "HD": {"VN": "1.6", "SO": "coordinate"},
        "SQ": [{"SN": contig, "LN": plen}],
        "RG": [{"ID": "rg_dna_eqx", "DS": "basecall_model=dna_r10.4.1_e8.2_400bps_sup@v5.0.0"}],
    }
    # 10 reads aligned to pBMS_Control_3600[400..1400) with exact 2 mismatches, 1x 3bp ins, 1x 2bp del
    # Ref region length = 200(=) + 1(X) + 199(=) + 0(3I) + 200(=) + 2(D) + 198(=) + 1(X) + 199(=) = 1000
    # Query aligned length = 200 + 1 + 199 + 3 + 200 + 0 + 198 + 1 + 199 = 1001, plus 10S left, 10S right = 1021
    eqx_segments: list[pysam.AlignedSegment] = []
    eqx_start = 400
    eqx_cigar = [
        (4, 10),   # 10S
        (7, 200),  # 200=
        (8, 1),    # 1X  (ref 600, 1-based 601)
        (7, 199),  # 199=
        (1, 3),    # 3I
        (7, 200),  # 200=
        (2, 2),    # 2D  (ref 1000..1001)
        (7, 198),  # 198=
        (8, 1),    # 1X  (ref 1200, 1-based 1201)
        (7, 199),  # 199=
        (4, 10),   # 10S
    ]
    eqx_query_seq = (
        "ACGTACGTAC"
        + plasmid_seq[400:600]
        + mutate_base(plasmid_seq[600])
        + plasmid_seq[601:800]
        + "GTA"
        + plasmid_seq[800:1000]
        + plasmid_seq[1002:1200]
        + mutate_base(plasmid_seq[1200])
        + plasmid_seq[1201:1400]
        + "TGCATGCATG"
    )
    assert len(eqx_query_seq) == 1021
    for idx in range(10):
        is_rev = idx >= 5
        seg = pysam.AlignedSegment()
        seg.query_name = f"eqx_read_{idx:02d}_{'minus' if is_rev else 'plus'}"
        seg.query_sequence = eqx_query_seq
        seg.flag = 16 if is_rev else 0
        seg.reference_id = 0
        seg.reference_start = eqx_start
        seg.mapping_quality = 60
        seg.cigartuples = eqx_cigar
        seg.query_qualities = array.array("B", [25] * len(eqx_query_seq))
        mv, ts, ns = make_move_table(len(eqx_query_seq), stride=5, rng=rng)
        seg.set_tag("RG", "rg_dna_eqx")
        seg.set_tag("mv", mv)
        seg.set_tag("ts", ts)
        seg.set_tag("ns", ns)
        seg.set_tag("NM", 7)  # 2 X + 3 I + 2 D
        seg.set_tag("AS", 1950)
        seg.set_tag("qs", 25.0)
        eqx_segments.append(seg)
    write_sorted_indexed_bam(eqx_bam, eqx_header, eqx_segments)

    return {
        "plasmid": {
            "fasta": "non_palindromic_plasmid.fa",
            **plasmid_meta,
        },
        "reverse_strand_bam": {
            "bam": "reverse_strand_aligned.bam",
            "primary_reads": len(primary_read_qs),
            "forward_primary_reads": fwd_count,
            "reverse_primary_reads": rev_count,
            "secondary_reads": 2,
            "supplementary_reads": 2,
            "unmapped_reads": 2,
            "total_records": len(rev_segments),
            "primary_n50": compute_n50(primary_lengths),
            "primary_arithmetic_mean_q": round(sum(primary_read_qs) / len(primary_read_qs), 6),
            "primary_error_space_mean_q_unweighted": round(
                error_space_mean_q([int(q) for q in primary_read_qs]), 6
            ),
            "primary_error_space_mean_q_base_weighted": round(
                error_space_mean_q(primary_all_base_qs), 6
            ),
            "reverse_strand_snps": snp_spec,
        },
        "spliced_rna_cigar_n": {
            "reference_dna_alphabet": "spliced_rna_ref.fa",
            "reference_rna_u_alphabet": "spliced_rna_ref_u.fa",
            "bam": "spliced_rna_cigar_n.bam",
            "basecall_model": rna_model,
            "read_count": len(spliced_segments),
            "forward_reads": 8,
            "reverse_reads": 4,
            "cigar": "250M400N300M500N250M",
            "exons_1based_inclusive": [[201, 450], [851, 1150], [1651, 1900]],
            "introns_1based_inclusive": [[451, 850], [1151, 1650]],
            "intron_lengths_bp": [400, 500],
            "reference_span_1based_inclusive": [201, 1900],
            "polya_tail_lengths": polya_lengths,
            "polya_mean_bp": round(sum(polya_lengths) / len(polya_lengths), 4),
        },
        "cigar_eqx_bam": {
            "bam": "cigar_eqx_aligned.bam",
            "read_count": len(eqx_segments),
            "uses_only_eqx_no_M": True,
            "reference_start_1based": 401,
            "reference_end_1based": 1400,
            "equal_bases_per_read": 996,
            "mismatch_bases_per_read": 2,
            "mismatch_positions_1based": [601, 1201],
            "insertion_bases_per_read": 3,
            "deletion_bases_per_read": 2,
            "soft_clip_bases_per_read": 20,
            "nm_per_read": 7,
            "aligned_identity_fraction": round(996 / (996 + 2 + 3 + 2), 6),
        },
    }


def generate_fixture_b(
    syn_dir: Path, plasmid_seq: str, plasmid_meta: dict[str, Any]
) -> dict[str, Any]:
    """Fixture (b): synthetic head-to-tail circular dimer + circular origin-wrap reads."""
    rng = random.Random(SEED + 30)
    contig = plasmid_meta["contig"]
    plen = len(plasmid_seq)
    dimer_contig = f"{contig}_dimer"
    dimer_seq = plasmid_seq + plasmid_seq

    dimer_fa = syn_dir / "circular_dimer_ref.fa"
    write_fasta(dimer_fa, [(dimer_contig, dimer_seq)], index=True)

    fastq_records: list[tuple[str, str, str]] = []
    single_ref_segs: list[pysam.AlignedSegment] = []
    dimer_ref_segs: list[pysam.AlignedSegment] = []

    single_header = {
        "HD": {"VN": "1.6", "SO": "coordinate"},
        "SQ": [{"SN": contig, "LN": plen}],
    }
    dimer_header = {
        "HD": {"VN": "1.6", "SO": "coordinate"},
        "SQ": [{"SN": dimer_contig, "LN": len(dimer_seq)}],
    }

    cohorts: dict[str, list[str]] = {
        "sub_monomer": [],
        "monomer": [],
        "origin_wrap_exact": [],
        "origin_wrap_soft_clipped": [],
        "origin_wrap_micro_homology": [],
        "head_to_tail_dimer": [],
        "non_boundary_split_deletion": [],
    }

    # 1) 10 sub-monomer fragments (~1200 bp = 0.33x monomer; must NOT be labeled Monomer-like)
    for i in range(10):
        rname = f"submonomer_{i:02d}"
        start = 200 + i * 180
        seq = plasmid_seq[start : start + 1200]
        qual = q_char(20) * len(seq)
        fastq_records.append((rname, seq, qual))
        cohorts["sub_monomer"].append(rname)
        seg = pysam.AlignedSegment()
        seg.query_name = rname
        seg.query_sequence = seq
        seg.flag = 16 if i % 2 else 0
        seg.reference_id = 0
        seg.reference_start = start
        seg.mapping_quality = 60
        seg.cigartuples = [(0, len(seq))]
        seg.query_qualities = array.array("B", [20] * len(seq))
        single_ref_segs.append(seg)

    # 2) 15 monomer reads (~3550 bp, non-wrapping)
    for i in range(15):
        rname = f"monomer_{i:02d}"
        start = 20 + (i % 5) * 5
        seq = plasmid_seq[start : start + 3550]
        qual = q_char(22) * len(seq)
        fastq_records.append((rname, seq, qual))
        cohorts["monomer"].append(rname)
        seg = pysam.AlignedSegment()
        seg.query_name = rname
        seg.query_sequence = seq
        seg.flag = 16 if i % 2 else 0
        seg.reference_id = 0
        seg.reference_start = start
        seg.mapping_quality = 60
        seg.cigartuples = [(0, len(seq))]
        seg.query_qualities = array.array("B", [22] * len(seq))
        single_ref_segs.append(seg)

    # 3) 12 circular origin-wrap reads across 3600->1: 4 exact, 4 soft-clipped, 4 micro-homology overlap/gap
    wrap_details: list[dict[str, Any]] = []
    # Exact wrap: left=[2400..3600) (1200bp) + right=[0..1200) (1200bp) = 2400bp
    for i in range(4):
        rname = f"origin_wrap_exact_{i:02d}"
        left_len, right_len = 1200, 1200
        seq = plasmid_seq[plen - left_len :] + plasmid_seq[:right_len]
        qual = q_char(24) * len(seq)
        fastq_records.append((rname, seq, qual))
        cohorts["origin_wrap_exact"].append(rname)
        wrap_details.append({"read": rname, "kind": "exact", "left_clip": 0, "right_clip": 0, "junction_delta": 0})
        # Primary segment on left (2400..3600) + supplementary segment on right (0..1200)
        p_seg = pysam.AlignedSegment()
        p_seg.query_name = rname
        p_seg.query_sequence = seq
        p_seg.flag = 0
        p_seg.reference_id = 0
        p_seg.reference_start = plen - left_len
        p_seg.mapping_quality = 60
        p_seg.cigartuples = [(0, left_len), (4, right_len)]
        p_seg.query_qualities = array.array("B", [24] * len(seq))
        p_seg.set_tag("SA", f"{contig},1,+,{left_len}S{right_len}M,60,0;")
        s_seg = pysam.AlignedSegment()
        s_seg.query_name = rname
        s_seg.query_sequence = seq
        s_seg.flag = 2048
        s_seg.reference_id = 0
        s_seg.reference_start = 0
        s_seg.mapping_quality = 60
        s_seg.cigartuples = [(4, left_len), (0, right_len)]
        s_seg.query_qualities = array.array("B", [24] * len(seq))
        s_seg.set_tag("SA", f"{contig},{plen - left_len + 1},+,{left_len}M{right_len}S,60,0;")
        single_ref_segs.extend([p_seg, s_seg])
        # Continuous on dimer reference
        d_seg = pysam.AlignedSegment()
        d_seg.query_name = rname
        d_seg.query_sequence = seq
        d_seg.flag = 0
        d_seg.reference_id = 0
        d_seg.reference_start = plen - left_len
        d_seg.mapping_quality = 60
        d_seg.cigartuples = [(0, len(seq))]
        d_seg.query_qualities = array.array("B", [24] * len(seq))
        dimer_ref_segs.append(d_seg)

    # Soft-clipped origin-wrap reads (25bp 5' adapter clip + 20bp 3' adapter clip)
    for i in range(4):
        rname = f"origin_wrap_softclip_{i:02d}"
        clip_l, clip_r = 25, 20
        left_len, right_len = 1100, 1100
        ad_l = "".join(rng.choices("ACGT", k=clip_l))
        ad_r = "".join(rng.choices("ACGT", k=clip_r))
        seq = ad_l + plasmid_seq[plen - left_len :] + plasmid_seq[:right_len] + ad_r
        qual = q_char(23) * len(seq)
        fastq_records.append((rname, seq, qual))
        cohorts["origin_wrap_soft_clipped"].append(rname)
        wrap_details.append({"read": rname, "kind": "soft_clipped", "left_clip": clip_l, "right_clip": clip_r, "junction_delta": 0})
        p_seg = pysam.AlignedSegment()
        p_seg.query_name = rname
        p_seg.query_sequence = seq
        p_seg.flag = 0
        p_seg.reference_id = 0
        p_seg.reference_start = plen - left_len
        p_seg.mapping_quality = 60
        p_seg.cigartuples = [(4, clip_l), (0, left_len), (4, right_len + clip_r)]
        p_seg.query_qualities = array.array("B", [23] * len(seq))
        p_seg.set_tag("SA", f"{contig},1,+,{clip_l + left_len}S{right_len}M{clip_r}S,60,0;")
        s_seg = pysam.AlignedSegment()
        s_seg.query_name = rname
        s_seg.query_sequence = seq
        s_seg.flag = 2048
        s_seg.reference_id = 0
        s_seg.reference_start = 0
        s_seg.mapping_quality = 60
        s_seg.cigartuples = [(4, clip_l + left_len), (0, right_len), (4, clip_r)]
        s_seg.query_qualities = array.array("B", [23] * len(seq))
        s_seg.set_tag("SA", f"{contig},{plen - left_len + 1},+,{clip_l}S{left_len}M{right_len + clip_r}S,60,0;")
        single_ref_segs.extend([p_seg, s_seg])
        d_seg = pysam.AlignedSegment()
        d_seg.query_name = rname
        d_seg.query_sequence = seq
        d_seg.flag = 0
        d_seg.reference_id = 0
        d_seg.reference_start = plen - left_len
        d_seg.mapping_quality = 60
        d_seg.cigartuples = [(4, clip_l), (0, left_len + right_len), (4, clip_r)]
        d_seg.query_qualities = array.array("B", [23] * len(seq))
        dimer_ref_segs.append(d_seg)

    # Origin-wrap with 8bp unaligned junction gap (2 reads) or 8bp query overlap (2 reads)
    for i in range(4):
        is_gap = i < 2
        rname = f"origin_wrap_{'gap' if is_gap else 'overlap'}_{i:02d}"
        left_len, right_len = 1150, 1150
        if is_gap:
            ins = "ACGTTAGC"  # 8bp unaligned junction gap
            seq = plasmid_seq[plen - left_len :] + ins + plasmid_seq[:right_len]
            p_cigar = [(0, left_len), (4, len(ins) + right_len)]
            s_cigar = [(4, left_len + len(ins)), (0, right_len)]
            d_cigar = [(0, left_len), (1, len(ins)), (0, right_len)]
            j_delta = 8
        else:
            ov = 8  # 8bp query overlap between left_end and right_start
            seq = plasmid_seq[plen - left_len :] + plasmid_seq[:right_len]
            p_cigar = [(0, left_len), (4, right_len)]
            s_cigar = [(4, left_len - ov), (0, right_len + ov)]
            d_cigar = [(0, left_len + right_len)]
            j_delta = -8
        qual = q_char(23) * len(seq)
        fastq_records.append((rname, seq, qual))
        cohorts["origin_wrap_micro_homology"].append(rname)
        wrap_details.append({"read": rname, "kind": "gap" if is_gap else "overlap", "left_clip": 0, "right_clip": 0, "junction_delta": j_delta})
        p_seg = pysam.AlignedSegment()
        p_seg.query_name = rname
        p_seg.query_sequence = seq
        p_seg.flag = 0
        p_seg.reference_id = 0
        p_seg.reference_start = plen - left_len
        p_seg.mapping_quality = 60
        p_seg.cigartuples = p_cigar
        p_seg.query_qualities = array.array("B", [23] * len(seq))
        s_seg = pysam.AlignedSegment()
        s_seg.query_name = rname
        s_seg.query_sequence = seq
        s_seg.flag = 2048
        s_seg.reference_id = 0
        s_seg.reference_start = 0
        s_seg.mapping_quality = 60
        s_seg.cigartuples = s_cigar
        s_seg.query_qualities = array.array("B", [23] * len(seq))
        single_ref_segs.extend([p_seg, s_seg])
        d_seg = pysam.AlignedSegment()
        d_seg.query_name = rname
        d_seg.query_sequence = seq
        d_seg.flag = 0
        d_seg.reference_id = 0
        d_seg.reference_start = plen - left_len
        d_seg.mapping_quality = 60
        d_seg.cigartuples = d_cigar
        d_seg.query_qualities = array.array("B", [23] * len(seq))
        dimer_ref_segs.append(d_seg)

    # 4) 10 clean head-to-tail tandem dimer reads (~6800 bp spanning seam 3600|3601, both strands)
    for i in range(10):
        is_rev = i >= 5
        rname = f"dimer_clean_{i:02d}_{'minus' if is_rev else 'plus'}"
        start = 200
        seq = dimer_seq[start : start + 6800]
        fastq_seq = revcomp(seq) if is_rev else seq
        qual = q_char(25) * len(fastq_seq)
        fastq_records.append((rname, fastq_seq, qual))
        cohorts["head_to_tail_dimer"].append(rname)
        d_seg = pysam.AlignedSegment()
        d_seg.query_name = rname
        d_seg.query_sequence = seq
        d_seg.flag = 16 if is_rev else 0
        d_seg.reference_id = 0
        d_seg.reference_start = start
        d_seg.mapping_quality = 60
        d_seg.cigartuples = [(0, len(seq))]
        d_seg.query_qualities = array.array("B", [25] * len(seq))
        dimer_ref_segs.append(d_seg)

    # 5) 4 non-boundary split-deletion dimer anomaly reads (600bp internal deletion at ref 1200..1800, 2+ and 2-)
    # These split on BOTH single-ref and dimer-ref, testing F-02 deduplication (unique read count = 4, never 8!)
    del_start_0, del_end_0 = 1200, 1800
    for i in range(4):
        is_rev = i >= 2
        rname = f"dimer_split_del_{i:02d}_{'minus' if is_rev else 'plus'}"
        # Copy 1 with 600bp internal deletion [1200..1800) + full Copy 2 (total = 3000 + 3600 = 6600bp)
        left_part = plasmid_seq[0:del_start_0]         # 1200 bp
        right_part = plasmid_seq[del_end_0:] + plasmid_seq  # 1800 + 3600 = 5400 bp
        seq = left_part + right_part
        fastq_seq = revcomp(seq) if is_rev else seq
        qual = q_char(24) * len(fastq_seq)
        fastq_records.append((rname, fastq_seq, qual))
        cohorts["non_boundary_split_deletion"].append(rname)
        flag_p = 16 if is_rev else 0
        flag_s = 2048 | flag_p
        # Split on dimer reference at breakpoint 1200 -> 1800
        dp = pysam.AlignedSegment()
        dp.query_name = rname
        dp.query_sequence = seq
        dp.flag = flag_p
        dp.reference_id = 0
        dp.reference_start = del_end_0
        dp.mapping_quality = 60
        dp.cigartuples = [(4, len(left_part)), (0, len(right_part))]
        dp.query_qualities = array.array("B", [24] * len(seq))
        dp.set_tag("SA", f"{dimer_contig},1,{'-' if is_rev else '+'},{len(left_part)}M{len(right_part)}S,60,0;")
        ds = pysam.AlignedSegment()
        ds.query_name = rname
        ds.query_sequence = seq
        ds.flag = flag_s
        ds.reference_id = 0
        ds.reference_start = 0
        ds.mapping_quality = 60
        ds.cigartuples = [(0, len(left_part)), (4, len(right_part))]
        ds.query_qualities = array.array("B", [24] * len(seq))
        ds.set_tag("SA", f"{dimer_contig},{del_end_0 + 1},{'-' if is_rev else '+'},{len(left_part)}S{len(right_part)}M,60,0;")
        dimer_ref_segs.extend([dp, ds])

    fastq_gz = syn_dir / "circular_dimer_and_wrap_reads.fastq.gz"
    write_fastq_gz(fastq_gz, fastq_records)
    single_bam = syn_dir / "circular_origin_wrap_single_ref.bam"
    dimer_bam = syn_dir / "circular_dimer_aligned.bam"
    write_sorted_indexed_bam(single_bam, single_header, single_ref_segs)
    write_sorted_indexed_bam(dimer_bam, dimer_header, dimer_ref_segs)

    dimer_cohort_total = len(cohorts["head_to_tail_dimer"]) + len(cohorts["non_boundary_split_deletion"])
    split_reads = len(cohorts["non_boundary_split_deletion"])
    return {
        "dimer_reference_fasta": "circular_dimer_ref.fa",
        "dimer_reference_length_bp": len(dimer_seq),
        "monomer_length_bp": plen,
        "seam_position_1based": plen,
        "reads_fastq_gz": "circular_dimer_and_wrap_reads.fastq.gz",
        "single_ref_bam": "circular_origin_wrap_single_ref.bam",
        "dimer_ref_bam": "circular_dimer_aligned.bam",
        "total_reads": len(fastq_records),
        "cohort_counts": {k: len(v) for k, v in cohorts.items()},
        "origin_wrap_total_reads": 12,
        "origin_wrap_exact_only_reads": 4,
        "origin_wrap_details": wrap_details,
        "dimer_cohort_aligned_reads": dimer_cohort_total,
        "unique_non_boundary_split_reads": split_reads,
        "expected_dimer_split_fraction": round(split_reads / dimer_cohort_total, 6),
        "non_boundary_deletion_1based_inclusive": [del_start_0 + 1, del_end_0],
    }


def generate_fixture_c(
    syn_dir: Path, plasmid_seq: str, plasmid_meta: dict[str, Any], rna_ref_path: Path
) -> dict[str, Any]:
    """Fixture (c): exact known MM/ML tags in '?' and '.' modes for DNA (5mC+5hmC, 6mA) and RNA (m6A/pseU/inosine/m5C)."""
    contig = plasmid_meta["contig"]
    plen = len(plasmid_seq)
    header_dna = {
        "HD": {"VN": "1.6", "SO": "coordinate"},
        "SQ": [{"SN": contig, "LN": plen}],
        "RG": [{"ID": "rg_dna_mod", "DS": "basecall_model=dna_r10.4.1_e8.2_400bps_sup@v5.0.0"}],
    }

    # Helper to construct reads spanning [start, end) with exact MM/ML on original 5'->3' sequence
    # We use region [0..1000) containing Dam GATC at 301 & 751 (1-based) and Dcm CCAGG/CCTGG at 451 & 951 (1-based)
    region_start, region_end = 0, 1000
    region_seq = plasmid_seq[region_start:region_end]

    # 1) DNA Explicit '?' mode: 10 reads (5+, 5-) with C+m?, C+h?, A+a?
    # For EVERY read:
    # - All C positions in orig_seq: first 10% have 5mC ML=230 (P=0.90), next 10% have 5mC ML=38 (P=0.15, emitted but <0.5),
    #   remaining 80% omitted (simulating Dorado's default P>=0.05 filter in '?' mode!).
    # - For 5hmC (C+h?): indices 10%..15% have 5hmC ML=217 (P=0.85), indices 15%..20% have ML=30 (P=0.12), rest omitted.
    # - For 6mA (A+a?): Dam GATC A's + first 5% of A's have ML=240 (P=0.94), next 5% have ML=40 (P=0.16), rest omitted.
    qmark_bam = syn_dir / "dna_mods_explicit_qmark.bam"
    qmark_segs: list[pysam.AlignedSegment] = []
    qmark_truth = {
        "C+m": {"canonical_total": 0, "emitted_total": 0, "modified_ge_0_5": 0},
        "C+h": {"canonical_total": 0, "emitted_total": 0, "modified_ge_0_5": 0},
        "A+a": {"canonical_total": 0, "emitted_total": 0, "modified_ge_0_5": 0},
    }
    qmark_per_read_expected: dict[str, dict[tuple[str, int, Any], list[tuple[int, int]]]] = {}

    for idx in range(10):
        is_rev = idx >= 5
        rname = f"dna_qmark_{idx:02d}_{'minus' if is_rev else 'plus'}"
        orig_seq = revcomp(region_seq) if is_rev else region_seq
        c_pos = [i for i, b in enumerate(orig_seq) if b == "C"]
        a_pos = [i for i, b in enumerate(orig_seq) if b == "A"]
        n_c = len(c_pos)
        n_a = len(a_pos)

        m_hi = c_pos[: n_c // 10]
        m_lo = c_pos[n_c // 10 : (2 * n_c) // 10]
        h_hi = c_pos[n_c // 10 : (3 * n_c) // 20]
        h_lo = c_pos[(3 * n_c) // 20 : (2 * n_c) // 10]
        a_hi = a_pos[: n_a // 20]
        a_lo = a_pos[n_a // 20 : n_a // 10]

        cm_map = {p: 230 for p in m_hi} | {p: 38 for p in m_lo}
        ch_map = {p: 217 for p in h_hi} | {p: 30 for p in h_lo}
        aa_map = {p: 240 for p in a_hi} | {p: 40 for p in a_lo}

        mm_str, ml_arr = build_mm_ml_tags(
            orig_seq,
            [
                ("C", "+", "m", "?", cm_map),
                ("C", "+", "h", "?", ch_map),
                ("A", "+", "a", "?", aa_map),
            ],
        )
        seg = pysam.AlignedSegment()
        seg.query_name = rname
        seg.query_sequence = region_seq
        seg.flag = 16 if is_rev else 0
        seg.reference_id = 0
        seg.reference_start = region_start
        seg.mapping_quality = 60
        seg.cigartuples = [(0, len(region_seq))]
        seg.query_qualities = array.array("B", [25] * len(region_seq))
        seg.set_tag("RG", "rg_dna_mod")
        seg.set_tag("MM", mm_str)
        seg.set_tag("ML", ml_arr)
        seg.set_tag("qs", 25.0)
        qmark_segs.append(seg)

        qmark_truth["C+m"]["canonical_total"] += n_c
        qmark_truth["C+m"]["emitted_total"] += len(cm_map)
        qmark_truth["C+m"]["modified_ge_0_5"] += len(m_hi)
        qmark_truth["C+h"]["canonical_total"] += n_c
        qmark_truth["C+h"]["emitted_total"] += len(ch_map)
        qmark_truth["C+h"]["modified_ge_0_5"] += len(h_hi)
        qmark_truth["A+a"]["canonical_total"] += n_a
        qmark_truth["A+a"]["emitted_total"] += len(aa_map)
        qmark_truth["A+a"]["modified_ge_0_5"] += len(a_hi)
        qmark_per_read_expected[rname] = {
            ("C", 0, "m"): sorted(cm_map.items()),
            ("C", 0, "h"): sorted(ch_map.items()),
            ("A", 0, "a"): sorted(aa_map.items()),
        }

    write_sorted_indexed_bam(qmark_bam, header_dna, qmark_segs)

    # Self-verify with pysam modified_bases_forward (sort per-key since htslib emits reverse reads descending)
    with pysam.AlignmentFile(qmark_bam, "rb") as check:
        for read in check:
            obs = {k: sorted(v) for k, v in (read.modified_bases_forward or {}).items()}
            exp = qmark_per_read_expected[read.query_name]
            assert obs == exp, f"MM/ML mismatch in {qmark_bam.name} for {read.query_name}: {obs} != {exp}"

    for code, stats in qmark_truth.items():
        stats["true_fraction_over_canonical"] = round(stats["modified_ge_0_5"] / stats["canonical_total"], 6)
        stats["inflated_fraction_over_emitted_bug_baseline"] = round(
            stats["modified_ge_0_5"] / stats["emitted_total"], 6
        )

    # 2) DNA Implicit '.' mode: 10 reads (5+, 5-) where 5 reads have exact known mods and 5 reads are
    #    COMPLETELY UNMETHYLATED (zero deltas: 'C+m.;C+h.;A+a.;' + empty ML) to catch F-01 dropout!
    dot_bam = syn_dir / "dna_mods_implicit_dot.bam"
    dot_segs: list[pysam.AlignedSegment] = []
    dot_truth = {
        "C+m": {"canonical_total_all_reads": 0, "canonical_total_modified_reads_only": 0, "modified_ge_0_5": 0},
        "C+h": {"canonical_total_all_reads": 0, "canonical_total_modified_reads_only": 0, "modified_ge_0_5": 0},
        "A+a": {"canonical_total_all_reads": 0, "canonical_total_modified_reads_only": 0, "modified_ge_0_5": 0},
    }
    dot_per_read_expected: dict[str, dict[tuple[str, int, Any], list[tuple[int, int]]]] = {}
    for idx in range(10):
        is_rev = idx % 2 == 1
        is_unmeth = idx >= 5  # 5 methylated reads, 5 completely unmethylated zero-delta reads
        rname = f"dna_dot_{idx:02d}_{'unmeth' if is_unmeth else 'meth'}_{'minus' if is_rev else 'plus'}"
        orig_seq = revcomp(region_seq) if is_rev else region_seq
        c_pos = [i for i, b in enumerate(orig_seq) if b == "C"]
        a_pos = [i for i, b in enumerate(orig_seq) if b == "A"]
        if is_unmeth:
            cm_map, ch_map, aa_map = {}, {}, {}
        else:
            cm_map = {p: 240 for p in c_pos[:20]}
            ch_map = {p: 220 for p in c_pos[20:30]}
            aa_map = {p: 245 for p in a_pos[:15]}
        mm_str, ml_arr = build_mm_ml_tags(
            orig_seq,
            [
                ("C", "+", "m", ".", cm_map),
                ("C", "+", "h", ".", ch_map),
                ("A", "+", "a", ".", aa_map),
            ],
        )
        seg = pysam.AlignedSegment()
        seg.query_name = rname
        seg.query_sequence = region_seq
        seg.flag = 16 if is_rev else 0
        seg.reference_id = 0
        seg.reference_start = region_start
        seg.mapping_quality = 60
        seg.cigartuples = [(0, len(region_seq))]
        seg.query_qualities = array.array("B", [26] * len(region_seq))
        seg.set_tag("RG", "rg_dna_mod")
        seg.set_tag("MM", mm_str)
        seg.set_tag("ML", ml_arr)
        seg.set_tag("qs", 26.0)
        dot_segs.append(seg)

        dot_truth["C+m"]["canonical_total_all_reads"] += len(c_pos)
        dot_truth["C+h"]["canonical_total_all_reads"] += len(c_pos)
        dot_truth["A+a"]["canonical_total_all_reads"] += len(a_pos)
        if not is_unmeth:
            dot_truth["C+m"]["canonical_total_modified_reads_only"] += len(c_pos)
            dot_truth["C+h"]["canonical_total_modified_reads_only"] += len(c_pos)
            dot_truth["A+a"]["canonical_total_modified_reads_only"] += len(a_pos)
        dot_truth["C+m"]["modified_ge_0_5"] += len(cm_map)
        dot_truth["C+h"]["modified_ge_0_5"] += len(ch_map)
        dot_truth["A+a"]["modified_ge_0_5"] += len(aa_map)
        exp_obs: dict[tuple[str, int, Any], list[tuple[int, int]]] = {}
        if cm_map:
            exp_obs[("C", 0, "m")] = sorted(cm_map.items())
        if ch_map:
            exp_obs[("C", 0, "h")] = sorted(ch_map.items())
        if aa_map:
            exp_obs[("A", 0, "a")] = sorted(aa_map.items())
        dot_per_read_expected[rname] = exp_obs

    write_sorted_indexed_bam(dot_bam, header_dna, dot_segs)
    with pysam.AlignmentFile(dot_bam, "rb") as check:
        for read in check:
            obs = {k: sorted(v) for k, v in (read.modified_bases_forward or {}).items()}
            exp = dot_per_read_expected[read.query_name]
            assert obs == exp, f"MM/ML mismatch in {dot_bam.name} for {read.query_name}: {obs} != {exp}"

    for stats in dot_truth.values():
        stats["true_fraction_all_reads"] = round(
            stats["modified_ge_0_5"] / stats["canonical_total_all_reads"], 6
        )
        stats["inflated_fraction_dropping_unmethylated_reads"] = round(
            stats["modified_ge_0_5"] / stats["canonical_total_modified_reads_only"], 6
        )

    # 3) Direct-RNA modification BAM: m6A (A+a), pseudouridine (T+17802), inosine (A+17596), m5C (C+m)
    #    in both '?' and '.' modes (6 reads '?' + 4 reads '.' incl 2 unmethylated)
    with pysam.FastaFile(str(rna_ref_path)) as fa:
        gene_b_seq = fa.fetch("tx_geneB_constitutive")
        gene_a_len = fa.get_reference_length("tx_geneA_spliced")
    rna_mod_bam = syn_dir / "rna_mods_m6a_pseu.bam"
    header_rna = {
        "HD": {"VN": "1.6", "SO": "coordinate"},
        "SQ": [
            {"SN": "tx_geneA_spliced", "LN": gene_a_len},
            {"SN": "tx_geneB_constitutive", "LN": len(gene_b_seq)},
        ],
        "RG": [{"ID": "rg_rna004_mod", "DS": "basecall_model=rna004_130bps_sup@v5.1.0"}],
    }
    rna_sub = gene_b_seq[100:900]  # 800 bp
    rna_mod_segs: list[pysam.AlignedSegment] = []
    rna_truth = {
        "A+a": {"canonical_total": 0, "modified_ge_0_5": 0, "chebi_or_code": "a"},
        "T+17802": {"canonical_total": 0, "modified_ge_0_5": 0, "chebi_or_code": 17802},
        "A+17596": {"canonical_total": 0, "modified_ge_0_5": 0, "chebi_or_code": 17596},
        "C+m": {"canonical_total": 0, "modified_ge_0_5": 0, "chebi_or_code": "m"},
    }
    rna_expected: dict[str, dict[tuple[str, int, Any], list[tuple[int, int]]]] = {}
    for idx in range(10):
        mode_char = "?" if idx < 6 else "."
        is_unmeth = idx >= 8
        rname = f"rna_mod_{idx:02d}_{'qmark' if mode_char == '?' else 'dot'}_{'unmeth' if is_unmeth else 'meth'}"
        a_pos = [i for i, b in enumerate(rna_sub) if b == "A"]
        t_pos = [i for i, b in enumerate(rna_sub) if b == "T"]
        c_pos = [i for i, b in enumerate(rna_sub) if b == "C"]
        if is_unmeth:
            # Single-char codes use zero deltas (A+a.;C+m.;) to test dot-mode unmethylated-read
            # retention; ChEBI numeric codes emit one ML=0 (P=0.002 < 0.5) entry to avoid htslib's
            # zero-delta numeric ChEBI parser warning while still contributing 0 modified calls.
            aa_map, cm_map = {}, {}
            pseu_map = {t_pos[0]: 0}
            ino_map = {a_pos[0]: 0}
        else:
            aa_map = {p: 235 for p in a_pos[:12]} | ({p: 35 for p in a_pos[12:20]} if mode_char == "?" else {})
            pseu_map = {p: 225 for p in t_pos[:10]} | ({p: 32 for p in t_pos[10:18]} if mode_char == "?" else {})
            ino_map = {p: 215 for p in a_pos[20:26]}
            cm_map = {p: 230 for p in c_pos[:8]}
        mm_str, ml_arr = build_mm_ml_tags(
            rna_sub,
            [
                ("A", "+", "a", mode_char, aa_map),
                ("T", "+", "17802", mode_char, pseu_map),
                ("A", "+", "17596", mode_char, ino_map),
                ("C", "+", "m", mode_char, cm_map),
            ],
        )
        seg = pysam.AlignedSegment()
        seg.query_name = rname
        seg.query_sequence = rna_sub
        seg.flag = 0
        seg.reference_id = 1
        seg.reference_start = 100
        seg.mapping_quality = 60
        seg.cigartuples = [(0, len(rna_sub))]
        seg.query_qualities = array.array("B", [23] * len(rna_sub))
        seg.set_tag("RG", "rg_rna004_mod")
        seg.set_tag("MM", mm_str)
        seg.set_tag("ML", ml_arr)
        seg.set_tag("pt", 55 + idx * 5)
        seg.set_tag("qs", 23.0)
        rna_mod_segs.append(seg)

        rna_truth["A+a"]["canonical_total"] += len(a_pos)
        rna_truth["A+a"]["modified_ge_0_5"] += sum(1 for v in aa_map.values() if (v + 0.5) / 256.0 >= MOD_PROB_THRESHOLD)
        rna_truth["T+17802"]["canonical_total"] += len(t_pos)
        rna_truth["T+17802"]["modified_ge_0_5"] += sum(1 for v in pseu_map.values() if (v + 0.5) / 256.0 >= MOD_PROB_THRESHOLD)
        rna_truth["A+17596"]["canonical_total"] += len(a_pos)
        rna_truth["A+17596"]["modified_ge_0_5"] += sum(1 for v in ino_map.values() if (v + 0.5) / 256.0 >= MOD_PROB_THRESHOLD)
        rna_truth["C+m"]["canonical_total"] += len(c_pos)
        rna_truth["C+m"]["modified_ge_0_5"] += sum(1 for v in cm_map.values() if (v + 0.5) / 256.0 >= MOD_PROB_THRESHOLD)
        exp_obs = {}
        if aa_map:
            exp_obs[("A", 0, "a")] = sorted(aa_map.items())
        if pseu_map:
            exp_obs[("T", 0, 17802)] = sorted(pseu_map.items())
        if ino_map:
            exp_obs[("A", 0, 17596)] = sorted(ino_map.items())
        if cm_map:
            exp_obs[("C", 0, "m")] = sorted(cm_map.items())
        rna_expected[rname] = exp_obs

    write_sorted_indexed_bam(rna_mod_bam, header_rna, rna_mod_segs)
    with pysam.AlignmentFile(rna_mod_bam, "rb") as check:
        for read in check:
            obs = {k: sorted(v) for k, v in (read.modified_bases_forward or {}).items()}
            exp = rna_expected[read.query_name]
            assert obs == exp, f"MM/ML mismatch in {rna_mod_bam.name} for {read.query_name}: {obs} != {exp}"

    for stats in rna_truth.values():
        stats["true_fraction_over_canonical"] = round(
            stats["modified_ge_0_5"] / stats["canonical_total"], 6
        )

    return {
        "dna_explicit_qmark": {
            "bam": "dna_mods_explicit_qmark.bam",
            "mode": "?",
            "read_count": len(qmark_segs),
            "forward_reads": 5,
            "reverse_reads": 5,
            "codes": qmark_truth,
        },
        "dna_implicit_dot": {
            "bam": "dna_mods_implicit_dot.bam",
            "mode": ".",
            "read_count": len(dot_segs),
            "modified_reads": 5,
            "zero_delta_unmethylated_reads": 5,
            "codes": dot_truth,
        },
        "rna_m6a_pseu": {
            "bam": "rna_mods_m6a_pseu.bam",
            "modes_present": ["?", "."],
            "read_count": len(rna_mod_segs),
            "qmark_reads": 6,
            "dot_reads": 4,
            "dot_unmethylated_reads": 2,
            "codes": rna_truth,
        },
    }


def generate_fixture_d(syn_dir: Path, plasmid_seq: str) -> dict[str, Any]:
    """Fixture (d): multi-contig bacterial FASTA+BAM, linear amplicon FASTA+FASTQ.gz, .fastq.gz with rejected short reads."""
    rng = random.Random(SEED + 40)
    bases = list("ACGT")

    # 1) Multi-contig bacterial genome FASTA + aligned BAM
    bact_contigs = [
        ("bact_chr_main", "".join(rng.choices(bases, k=12000))),
        ("bact_plasmid_p1", "".join(rng.choices(bases, k=4500))),
        ("bact_plasmid_p2", "".join(rng.choices(bases, k=2800))),
    ]
    bact_fa = syn_dir / "bacterial_multi_contig.fa"
    write_fasta(bact_fa, bact_contigs, index=True)

    bact_bam = syn_dir / "bacterial_multi_contig.bam"
    bact_header = {
        "HD": {"VN": "1.6", "SO": "coordinate"},
        "SQ": [{"SN": name, "LN": len(seq)} for name, seq in bact_contigs],
    }
    bact_segs: list[pysam.AlignedSegment] = []
    per_contig_counts: dict[str, int] = {name: 0 for name, _ in bact_contigs}
    for tid, (cname, cseq) in enumerate(bact_contigs):
        for i in range(6):
            rlen = min(1500, len(cseq) - 200)
            start = 100 + i * ((len(cseq) - rlen - 200) // 6)
            seg = pysam.AlignedSegment()
            seg.query_name = f"{cname}_read_{i:02d}"
            seg.query_sequence = cseq[start : start + rlen]
            seg.flag = 16 if i % 2 else 0
            seg.reference_id = tid
            seg.reference_start = start
            seg.mapping_quality = 60
            seg.cigartuples = [(0, rlen)]
            seg.query_qualities = array.array("B", [24] * rlen)
            bact_segs.append(seg)
            per_contig_counts[cname] += 1
    write_sorted_indexed_bam(bact_bam, bact_header, bact_segs)

    # 2) Linear amplicon FASTA + FASTQ.gz
    amp_targets = [
        ("amp_target_1", "".join(rng.choices(bases, k=1500))),
        ("amp_target_2", "".join(rng.choices(bases, k=1800))),
    ]
    amp_fa = syn_dir / "linear_amplicon.fa"
    write_fasta(amp_fa, amp_targets, index=True)

    amp_reads: list[tuple[str, str, str]] = []
    for tname, tseq in amp_targets:
        for i in range(8):
            seq = revcomp(tseq) if i % 2 else tseq
            amp_reads.append((f"{tname}_r{i:02d}", seq, q_char(25) * len(seq)))
    amp_fq = syn_dir / "linear_amplicon_reads.fastq.gz"
    write_fastq_gz(amp_fq, amp_reads)

    # 3) Compressed .fastq.gz with valid target reads + policy-rejected short & low-Q reads
    pooled_records: list[tuple[str, str, str]] = []
    valid_ids: list[str] = []
    short_rejected_ids: list[str] = []
    lowq_rejected_ids: list[str] = []
    for i in range(12):
        rname = f"pooled_valid_plasmid_{i:02d}"
        seq = plasmid_seq[100 + i * 20 : 2100 + i * 20]
        pooled_records.append((rname, seq, q_char(24) * len(seq)))
        valid_ids.append(rname)
    for i in range(8):
        rname = f"pooled_valid_amp_{i:02d}"
        seq = amp_targets[0][1]
        pooled_records.append((rname, seq, q_char(24) * len(seq)))
        valid_ids.append(rname)
    short_lengths = [40, 55, 68, 75, 84, 96, 110, 120, 145, 180]
    for i, slen in enumerate(short_lengths):
        rname = f"pooled_rejected_short_{i:02d}_{slen}bp"
        seq = plasmid_seq[50 : 50 + slen]
        pooled_records.append((rname, seq, q_char(22) * slen))
        short_rejected_ids.append(rname)
    for i in range(4):
        rname = f"pooled_rejected_lowq_{i:02d}"
        seq = plasmid_seq[300:1300]
        pooled_records.append((rname, seq, q_char(4) * len(seq)))
        lowq_rejected_ids.append(rname)

    pooled_fq = syn_dir / "pooled_with_rejected_short.fastq.gz"
    write_fastq_gz(pooled_fq, pooled_records)

    return {
        "bacterial_multi_contig": {
            "fasta": "bacterial_multi_contig.fa",
            "bam": "bacterial_multi_contig.bam",
            "contigs": [{"name": n, "length_bp": len(s), "reads": per_contig_counts[n]} for n, s in bact_contigs],
            "total_reads": len(bact_segs),
        },
        "linear_amplicon": {
            "fasta": "linear_amplicon.fa",
            "fastq_gz": "linear_amplicon_reads.fastq.gz",
            "targets": [{"name": n, "length_bp": len(s)} for n, s in amp_targets],
            "total_reads": len(amp_reads),
        },
        "pooled_fastq_with_rejected": {
            "fastq_gz": "pooled_with_rejected_short.fastq.gz",
            "total_reads": len(pooled_records),
            "valid_reads": len(valid_ids),
            "short_rejected_reads": len(short_rejected_ids),
            "short_rejected_lengths_bp": short_lengths,
            "lowq_rejected_reads": len(lowq_rejected_ids),
            "lowq_phred": 4,
        },
    }


def write_synthetic_manifest(syn_dir: Path) -> list[tuple[str, str]]:
    manifest_path = syn_dir / "manifest.sha256"
    entries: list[tuple[str, str]] = []
    for path in sorted(syn_dir.rglob("*")):
        if not path.is_file() or path.name == "manifest.sha256":
            continue
        rel = path.relative_to(syn_dir).as_posix()
        entries.append((sha256_file(path), rel))
    with manifest_path.open("w", encoding="utf-8", newline="\n") as fh:
        for digest, rel in entries:
            fh.write(f"{digest}  {rel}\n")
    return entries


def verify_synthetic_manifest(syn_dir: Path) -> tuple[bool, list[str]]:
    manifest_path = syn_dir / "manifest.sha256"
    if not manifest_path.is_file():
        return False, [f"Missing manifest: {manifest_path}"]
    errors: list[str] = []
    checked = 0
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        expected, rel = line.split("  ", 1)
        target = syn_dir / rel
        if not target.is_file():
            errors.append(f"MISSING: {rel}")
            continue
        actual = sha256_file(target)
        if actual != expected:
            errors.append(f"MISMATCH: {rel} expected={expected} actual={actual}")
        checked += 1
    if checked == 0:
        errors.append("Empty manifest")
    return len(errors) == 0, errors


def generate_all(output_root: Path) -> dict[str, Any]:
    syn_dir = output_root / "synthetic"
    syn_dir.mkdir(parents=True, exist_ok=True)

    plasmid_seq, plasmid_meta = build_non_palindromic_plasmid(3600)
    part_a = generate_fixture_a(syn_dir, plasmid_seq, plasmid_meta)
    part_b = generate_fixture_b(syn_dir, plasmid_seq, plasmid_meta)
    part_c = generate_fixture_c(syn_dir, plasmid_seq, plasmid_meta, syn_dir / "spliced_rna_ref.fa")
    part_d = generate_fixture_d(syn_dir, plasmid_seq)

    ground_truth = {
        "schema": SCHEMA_VERSION,
        "seed": SEED,
        "mod_probability_threshold": MOD_PROB_THRESHOLD,
        "fixture_a_alignment_and_cigar": part_a,
        "fixture_b_circular_dimer_and_wrap": part_b,
        "fixture_c_mm_ml_modifications": part_c,
        "fixture_d_bacterial_amplicon_rejected": part_d,
    }
    gt_path = syn_dir / "ground_truth.json"
    gt_path.write_text(json.dumps(ground_truth, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    entries = write_synthetic_manifest(syn_dir)
    return {
        "output_dir": str(syn_dir),
        "file_count": len(entries),
        "total_bytes": sum((syn_dir / rel).stat().st_size for _, rel in entries),
        "ground_truth": str(gt_path),
        "manifest": str(syn_dir / "manifest.sha256"),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate deterministic ground-truth synthetic sequencing controls."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=default_output_root(),
        help="Corpus root directory (writes into <output-dir>/synthetic/; default: ${BMS_DATA:-$HOME/.biomodstack}/test_corpus/sequencing).",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify existing <output-dir>/synthetic/manifest.sha256 without regenerating.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    out_root = args.output_dir.expanduser().resolve()
    syn_dir = out_root / "synthetic"
    if args.verify:
        ok, errors = verify_synthetic_manifest(syn_dir)
        print(json.dumps({"verified": ok, "output_dir": str(syn_dir), "errors": errors}, indent=2))
        return 0 if ok else 1
    summary = generate_all(out_root)
    ok, errors = verify_synthetic_manifest(syn_dir)
    summary["verified"] = ok
    summary["errors"] = errors
    print(json.dumps(summary, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
