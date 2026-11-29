from __future__ import annotations

import gzip
import json
import stat
import subprocess
import sys
from pathlib import Path

import pysam
import pytest

import build_fastq_igv_tracks
from services.ont_read_report import REPORT_VERSION, sha256_file

REPO_ROOT = Path(__file__).resolve().parents[3]
IGV_SCRIPT = REPO_ROOT / "scripts" / "build_fastq_igv_tracks.py"
FASTQ_ALIGN_NF = REPO_ROOT / "modules" / "ngs" / "fastq_align.nf"
FASTQ_QC_NF = REPO_ROOT / "modules" / "ngs" / "fastq_plasmid_qc.nf"
DORADO_ALIGN_NF = REPO_ROOT / "modules" / "ngs" / "dorado_align.nf"
DORADO_BASECALL_NF = REPO_ROOT / "modules" / "ngs" / "dorado_basecall.nf"


# --- NGS-04: Secondary alignment exclusion in build_fastq_igv_tracks.py ---


def test_build_fastq_igv_tracks_passes_flag_260_and_ignores_secondary_alignments(tmp_path: Path) -> None:
    args_log = tmp_path / "samtools_args.txt"
    fake_samtools = tmp_path / "fake_samtools.py"
    fake_samtools.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        f"open({str(args_log)!r}, 'w', encoding='utf-8').write(' '.join(sys.argv[1:]))\n"
        "if sys.argv[1:4] != ['view', '-F', '260']:\n"
        "    print('expected view -F 260, got: ' + ' '.join(sys.argv[1:]), file=sys.stderr)\n"
        "    raise SystemExit(2)\n"
        "# Primary read with leading softclip at pos 3\n"
        "print('r_primary\t0\tplasmid\t3\t60\t2S5M\t*\t0\t0\tTTACGTA\tIIIIIII')\n"
        "# Supplementary split read (0x800) must still be counted for split evidence\n"
        "print('r_supp\t2048\tplasmid\t2\t60\t4M\t*\t0\t0\tACGT\tIIII')\n"
        "# Secondary alignments (0x100 and 0x110) emitted despite -F 260 must still be ignored defensively\n"
        "print('r_sec_fwd\t256\tplasmid\t1\t0\t3S4M2N4M3S\t*\t0\t0\tACGTACGTACGTAA\tIIIIIIIIIIIIII\tSA:Z:plasmid,5,+,4M,60,0;')\n"
        "print('r_sec_rev\t272\tplasmid\t5\t0\t2S4M2S\t*\t0\t0\tACGTACGT\tIIIIIIII')\n",
        encoding="utf-8",
    )
    fake_samtools.chmod(0o755)

    split_counts, softclip_counts, mapped_records = build_fastq_igv_tracks.build_alignment_evidence(
        bam=tmp_path / "aligned.bam",
        ref_name="plasmid",
        ref_len=20,
        samtools_cmd=[str(fake_samtools)],
    )
    assert args_log.read_text(encoding="utf-8").startswith("view -F 260 ")
    assert mapped_records == 2  # primary + supplementary only; both secondary records ignored
    assert sum(split_counts) == 1
    assert split_counts[2] == 1
    assert split_counts[1] == 0
    assert sum(softclip_counts) == 1
    assert softclip_counts[3] == 1
    assert softclip_counts[1] == 0 and softclip_counts[5] == 0


def test_build_fastq_igv_tracks_cli_end_to_end_ignores_secondary_records(tmp_path: Path) -> None:
    reference = tmp_path / "ref.fa"
    reference.write_text(">plasmid\nACGTACGTACGTACGTACGT\n", encoding="utf-8")
    coverage = tmp_path / "cov.tsv"
    coverage.write_text(
        "reference\tposition\tdepth\n" + "".join(f"plasmid\t{i}\t10\n" for i in range(1, 21)),
        encoding="utf-8",
    )
    bam = tmp_path / "aligned.bam"
    header = {"HD": {"VN": "1.6", "SO": "coordinate"}, "SQ": [{"SN": "plasmid", "LN": 20}]}
    with pysam.AlignmentFile(str(bam), "wb", header=header) as handle:
        primary = pysam.AlignedSegment(handle.header)
        primary.query_name = "p1"
        primary.flag = 0
        primary.reference_id = 0
        primary.reference_start = 0
        primary.cigarstring = "10M"
        primary.query_sequence = "ACGTACGTAC"
        handle.write(primary)

        secondary = pysam.AlignedSegment(handle.header)
        secondary.query_name = "p1"
        secondary.flag = 256
        secondary.reference_id = 0
        secondary.reference_start = 10
        secondary.cigarstring = "2S4M2N4M2S"
        secondary.query_sequence = "TTACGTACGTAA"
        handle.write(secondary)

    # Real-filtering samtools shim enforcing -F bitmask
    shim = tmp_path / "samtools_filter.py"
    shim.write_text(
        f"#!{sys.executable}\n"
        "import sys, pysam\n"
        "args = sys.argv[1:]\n"
        "assert args[0] == 'view'\n"
        "excl = int(args[args.index('-F') + 1]) if '-F' in args else 0\n"
        "with pysam.AlignmentFile(args[-1], 'rb', check_sq=False) as h:\n"
        "    for r in h.fetch(until_eof=True):\n"
        "        if (r.flag & excl) == 0:\n"
        "            print(r.to_string())\n",
        encoding="utf-8",
    )
    shim.chmod(0o755)

    split_out = tmp_path / "split.bedgraph"
    soft_out = tmp_path / "soft.bedgraph"
    subprocess.run(
        [
            sys.executable, str(IGV_SCRIPT),
            "--bam", str(bam),
            "--reference-fasta", str(reference),
            "--coverage-tsv", str(coverage),
            "--samtools-cmd", str(shim),
            "--window-bp", "10",
            "--hotspot-max", "5",
            "--out-coverage-depth", str(tmp_path / "cov.bg"),
            "--out-position-gradient", str(tmp_path / "grad.bg"),
            "--out-gc-content", str(tmp_path / "gc.bg"),
            "--out-gc-zscore", str(tmp_path / "gcz.bg"),
            "--out-split-read-density", str(split_out),
            "--out-softclip-density", str(soft_out),
            "--out-junction-hotspots-bed", str(tmp_path / "hot.bed"),
            "--out-report-sites-bed", str(tmp_path / "sites.bed"),
            "--out-report-sites-tsv", str(tmp_path / "sites.tsv"),
        ],
        check=True, capture_output=True, text=True,
    )
    # Secondary alignment at 11..20 had split + softclips; both tracks must be 0 everywhere.
    for track in (split_out, soft_out):
        values = [float(line.split("\t")[3]) for line in track.read_text(encoding="utf-8").splitlines() if not line.startswith("track")]
        assert values and all(v == 0.0 for v in values), f"secondary leaked into {track.name}: {values}"


# --- NGS-05: min_fastq_read_length consistency in FastqAlign and FastqPlasmidQC ---


def _render_nf_shell(fragment: str, subs: dict[str, str]) -> str:
    rendered = fragment
    for key, value in subs.items():
        rendered = rendered.replace(key, value)
    bs = chr(92)
    rendered = rendered.replace(bs * 2 + chr(10), bs + chr(10))
    rendered = rendered.replace(bs * 2 + 'n', bs + 'n')
    rendered = rendered.replace(bs * 2 + 't', bs + 't')
    rendered = rendered.replace(bs + '$', '$')
    return rendered


def _extract_fastq_align_filter_shell(fastq_path: Path, min_len: int) -> str:
    text = FASTQ_ALIGN_NF.read_text(encoding="utf-8")
    start = text.index('    align_fastq="${fastq}"')
    end = text.index(r'    minimap2 "\${MM2_ARGS[@]}"')
    fragment = text[start:end]
    return _render_nf_shell(
        fragment,
        {"${fastq}": str(fastq_path), "${minReadLength}": str(min_len)},
    )


def _extract_qc_accounting_shell(fastq_path: Path, min_len: int, mapped: int, unmapped: int) -> str:
    text = FASTQ_QC_NF.read_text(encoding="utf-8")
    p1_start = text.index('    printf "read_id')
    p1_end = text.index('    total_bases=')
    part1 = _render_nf_shell(text[p1_start:p1_end], {"${fastq}": str(fastq_path), "${minReadLength}": str(min_len)})

    p2_start = text.index('    logical_read_records=')
    p2_end = text.index('    printf "reference')
    part2 = _render_nf_shell(text[p2_start:p2_end], {})

    return (
        "set -euo pipefail\n"
        + part1
        + f"mapped_reads={mapped}\nunmapped_reads={unmapped}\n"
        + part2
        + "printf '%s\t%s\t%s\t%s\t%s\n' "
          '"$source_total_reads" "$total_reads" "$reads_passing_length_filter" "$logical_read_records" "$mapping_rate_pct"'
    )


@pytest.mark.parametrize("gzipped", [False, True])
@pytest.mark.parametrize("min_len,expected_ids", [(0, ["r_short1", "r_short2", "r_long1", "r_long2"]), (200, ["r_long1", "r_long2"])])
def test_fastq_align_length_filter_and_qc_accounting_are_consistent(
    tmp_path: Path,
    gzipped: bool,
    min_len: int,
    expected_ids: list[str],
) -> None:
    records = [
        ("r_short1", "A" * 50),
        ("r_short2", "C" * 150),
        ("r_long1", "G" * 500),
        ("r_long2", "T" * 1000),
    ]
    fastq_content = "".join(f"@{rid}\n{seq}\n+\n{'I' * len(seq)}\n" for rid, seq in records)
    fastq = tmp_path / ("reads.fastq.gz" if gzipped else "reads.fastq")
    if gzipped:
        with gzip.open(fastq, "wt", encoding="utf-8") as handle:
            handle.write(fastq_content)
    else:
        fastq.write_text(fastq_content, encoding="utf-8")

    # Execute FastqAlign's actual filtering shell
    align_work = tmp_path / "align_work"
    align_work.mkdir()
    filter_script = "set -euo pipefail\n" + _extract_fastq_align_filter_shell(fastq, min_len) + "echo \"ALIGN_TARGET=$align_fastq\"\n"
    res = subprocess.run(["bash", "-c", filter_script], cwd=align_work, capture_output=True, text=True, check=True)
    target_line = [line for line in res.stdout.splitlines() if line.startswith("ALIGN_TARGET=")][-1]
    align_target = Path(target_line.split("=", 1)[1])
    if not align_target.is_absolute():
        align_target = align_work / align_target

    if min_len == 0:
        assert align_target == fastq
        assert not (align_work / "filtered_reads.fastq").exists()
    else:
        assert align_target == align_work / "filtered_reads.fastq"
        lines = align_target.read_text(encoding="utf-8").splitlines()
        assert len(lines) == len(expected_ids) * 4
        kept_ids = [lines[i][1:] for i in range(0, len(lines), 4)]
        assert kept_ids == expected_ids

    # Execute FastqPlasmidQC's actual accounting shell against the aligned read count
    qc_work = tmp_path / "qc_work"
    qc_work.mkdir()
    n_passing = len(expected_ids)
    mapped = n_passing - 1
    unmapped = 1
    qc_script = _extract_qc_accounting_shell(fastq, min_len, mapped=mapped, unmapped=unmapped)
    qc_res = subprocess.run(["bash", "-c", qc_script], cwd=qc_work, capture_output=True, text=True, check=True)
    source_total, total_reads, passing, logical, rate = qc_res.stdout.strip().split("\t")
    assert int(source_total) == 4
    assert int(total_reads) == 4  # unfiltered source_total_reads preserved as metadata
    assert int(passing) == n_passing
    assert int(logical) == n_passing
    assert rate == f"{(100.0 * mapped) / n_passing:.4f}"


def test_fastq_plasmid_qc_rejects_unfiltered_bam_when_length_filter_active(tmp_path: Path) -> None:
    fastq = tmp_path / "reads.fastq"
    fastq.write_text(
        "@s1\n" + "A" * 50 + "\n+\n" + "I" * 50 + "\n"
        "@l1\n" + "G" * 500 + "\n+\n" + "I" * 500 + "\n",
        encoding="utf-8",
    )
    # BAM has 2 primary records (unfiltered) while min_fastq_read_length=200 expects 1 passing read.
    qc_script = _extract_qc_accounting_shell(fastq, min_len=200, mapped=2, unmapped=0)
    res = subprocess.run(["bash", "-c", qc_script], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert res.returncode == 86
    assert "CRITICAL_FAILURE: FASTQ_BAM_READ_ACCOUNTING_MISMATCH" in res.stderr
    assert "expected=1 source=2 primary_records=2" in res.stderr


def test_nextflow_modules_wire_optional_immutable_read_report_safely(tmp_path: Path) -> None:
    for nf_path in (DORADO_BASECALL_NF, DORADO_ALIGN_NF, FASTQ_ALIGN_NF):
        text = nf_path.read_text(encoding="utf-8")
        assert 'path "read_report.json", emit: read_report, optional: true' in text
        assert "scripts/build_ont_read_report.py" in text
        assert "chmod 0444 read_report.json" in text
        assert "rm -f read_report.json" in text

    # Exercise FastqAlign's guarded read_report block on a real BAM and on a mock non-BAM.
    nf_text = FASTQ_ALIGN_NF.read_text(encoding="utf-8")
    start = nf_text.index('    if command -v python3 >/dev/null 2>&1 && [[ -f "${codeRoot}/scripts/build_ont_read_report.py" ]]; then')
    end = nf_text.index('    samtools idxstats aligned.bam')
    block = _render_nf_shell(
        nf_text[start:end],
        {"${codeRoot}": str(REPO_ROOT), "${moleculeType}": "dna"},
    ).replace("python3", sys.executable)

    real_dir = tmp_path / "real"
    real_dir.mkdir()
    bam = real_dir / "aligned.bam"
    with pysam.AlignmentFile(str(bam), "wb", header={"HD": {"VN": "1.6"}, "SQ": [{"SN": "p", "LN": 50}]}) as handle:
        r = pysam.AlignedSegment(handle.header)
        r.query_name = "r0"
        r.flag = 0
        r.reference_id = 0
        r.reference_start = 0
        r.cigarstring = "10M"
        r.query_sequence = "ACGTACGTAC"
        r.query_qualities = pysam.qualitystring_to_array("5" * 10)
        handle.write(r)
    subprocess.run(["bash", "-euo", "pipefail", "-c", block], cwd=real_dir, check=True, capture_output=True, text=True)
    report_file = real_dir / "read_report.json"
    assert report_file.is_file()
    assert stat.S_IMODE(report_file.stat().st_mode) == 0o444
    doc = json.loads(report_file.read_text(encoding="utf-8"))
    assert doc["schema"] == "bms.ngs.read-report.v1"
    assert doc["report_version"] == REPORT_VERSION
    assert doc["source_bam_sha256"] == sha256_file(bam)
    assert doc["reads"] == 1

    # Mock non-BAM fixture must not fail the task and must leave no broken read_report.json.
    mock_dir = tmp_path / "mock"
    mock_dir.mkdir()
    (mock_dir / "aligned.bam").write_text("aligned-bam-fixture\n", encoding="utf-8")
    res = subprocess.run(["bash", "-euo", "pipefail", "-c", block], cwd=mock_dir, check=False, capture_output=True, text=True)
    assert res.returncode == 0
    assert not (mock_dir / "read_report.json").exists()
