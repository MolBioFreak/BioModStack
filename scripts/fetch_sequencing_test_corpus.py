#!/usr/bin/env python3
"""Portable fetcher & compact subsetter for the BMS ONT/EPI2ME public test corpus.

Downloads genuine public Oxford Nanopore Technologies Open Data, Dorado,
POD5, and EPI2ME Labs demo datasets and subsets raw POD5/FASTQ/BAM payloads
(via ``pod5``, ``pysam``, and ``gzip``) so the full on-disk corpus stays compact
(~50-400 MB) while remaining 100% real sequencing data (never fabricated reads).

Default output root: ``${BMS_DATA:-$HOME/.biomodstack}/test_corpus/sequencing``
(override with ``--output-dir``). Writes ``corpus_metadata.json`` and
``manifest.sha256`` and supports offline ``--verify``.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import time
from typing import Any
import urllib.error
import urllib.request

SCHEMA_VERSION = "biomodstack.sequencing_test_corpus.v1"
USER_AGENT = "BioModStack-SequencingCorpusFetcher/1.0"

# Pinned real public ONT / Dorado / POD5 / EPI2ME URLs
ONT_OPEN_DATA = "https://ont-open-data.s3.amazonaws.com"
DORADO_RAW = "https://raw.githubusercontent.com/nanoporetech/dorado/release-v2.2"
POD5_RAW = "https://raw.githubusercontent.com/nanoporetech/pod5-file-format/master"
EPI2ME_S3 = "https://ont-exd-int-s3-euwst1-epi2me-labs.s3.amazonaws.com"
EPI2ME_GH = "https://raw.githubusercontent.com/epi2me-labs"

DIRECT_FILES: list[dict[str, Any]] = [
    # (a) ONT R10.4.1 5kHz DNA references, BEDs, kit POD5 headers & plasmid reference
    {
        "modality": "dna_r1041_5khz",
        "relpath": "dna_r1041_5khz/all_5mers.fa",
        "url": f"{ONT_OPEN_DATA}/modbase-validation_2024.10/references/all_5mers.fa",
        "description": "ONT R10.4.1 modbase validation reference FASTA (all 5-mers)",
    },
    {
        "modality": "dna_r1041_5khz",
        "relpath": "dna_r1041_5khz/all_5mers_5mC_sites.bed",
        "url": f"{ONT_OPEN_DATA}/modbase-validation_2024.10/references/all_5mers_5mC_sites.bed",
        "description": "ONT modbase validation ground-truth 5mC sites BED",
    },
    {
        "modality": "dna_r1041_5khz",
        "relpath": "dna_r1041_5khz/all_5mers_5hmC_sites.bed",
        "url": f"{ONT_OPEN_DATA}/modbase-validation_2024.10/references/all_5mers_5hmC_sites.bed",
        "description": "ONT modbase validation ground-truth 5hmC sites BED",
    },
    {
        "modality": "dna_r1041_5khz",
        "relpath": "dna_r1041_5khz/all_5mers_6mA_sites.bed",
        "url": f"{ONT_OPEN_DATA}/modbase-validation_2024.10/references/all_5mers_6mA_sites.bed",
        "description": "ONT modbase validation ground-truth 6mA sites BED",
    },
    {
        "modality": "dna_r1041_5khz",
        "relpath": "dna_r1041_5khz/dorado_r1041_5khz_lsk114.pod5",
        "url": f"{DORADO_RAW}/tests/data/pod5/dna_r10.4.1_e8.2_400bps_5khz/dna_r10.4.1_e8.2_400bps_5khz-FLO_PRO114M-SQK_LSK114_XL-5000.pod5",
        "description": "Dorado R10.4.1 5kHz SQK-LSK114-XL POD5 fixture",
    },
    {
        "modality": "dna_r1041_5khz",
        "relpath": "dna_r1041_5khz/dorado_r1041_5khz_mlk114_barcoded.pod5",
        "url": f"{DORADO_RAW}/tests/data/pod5/dna_r10.4.1_e8.2_400bps_5khz/dna_r10.4.1_e8.2_400bps_5khz-FLO_PRO114M-SQK_MLK114_96_XL-5000.pod5",
        "description": "Dorado R10.4.1 5kHz SQK-MLK114-96-XL barcoded kit POD5 fixture",
    },
    {
        "modality": "dna_r1041_5khz",
        "relpath": "dna_r1041_5khz/plasmid_sample_01.full_reference.fasta",
        "url": f"{ONT_OPEN_DATA}/plasmid_2025.04/analysis/inputs/references/full_reference/sample_01.full_reference.fasta",
        "description": "ONT Open Data plasmid_2025.04 sample_01 full reference FASTA",
    },
    {
        "modality": "dna_r1041_5khz",
        "relpath": "dna_r1041_5khz/plasmid_sample_sheet.csv",
        "url": f"{ONT_OPEN_DATA}/plasmid_2025.04/analysis/inputs/sample_sheet.csv",
        "description": "ONT Open Data plasmid_2025.04 barcoding sample sheet",
    },
    # (b) ONT R10.4.1 5kHz Duplex POD5 + verified pairs
    {
        "modality": "dna_duplex",
        "relpath": "dna_duplex/dorado_r1041_5khz_duplex.pod5",
        "url": f"{DORADO_RAW}/tests/data/duplex/pod5/duplex.pod5",
        "description": "Official Dorado R10.4.1 5kHz duplex POD5 (verified template/complement pairs)",
    },
    {
        "modality": "dna_duplex",
        "relpath": "dna_duplex/dorado_duplex_pairs.txt",
        "url": f"{DORADO_RAW}/tests/data/duplex/pairs.txt",
        "description": "Verified template/complement duplex pair list for dorado_r1041_5khz_duplex.pod5",
    },
    # (c) Direct RNA RNA004 4kHz references, BEDs, spliced SIRV reference + kit POD5
    {
        "modality": "rna004_4khz",
        "relpath": "rna004_4khz/dorado_rna004_min004ra_4khz.pod5",
        "url": f"{DORADO_RAW}/tests/data/pod5/rna004_130bps/rna004_130bps-FLO_MIN004RA-SQK_RNA004-4000.pod5",
        "description": "Dorado Direct-RNA RNA004 4kHz FLO-MIN004RA POD5 fixture",
    },
    {
        "modality": "rna004_4khz",
        "relpath": "rna004_4khz/drach_context_strands.fa",
        "url": f"{ONT_OPEN_DATA}/rna-modbase-validation_2025.03/references/drach_context_strands.fa",
        "description": "ONT RNA004 modbase validation DRACH m6A reference FASTA",
    },
    {
        "modality": "rna004_4khz",
        "relpath": "rna004_4khz/drach_context_m6A_sites.bed",
        "url": f"{ONT_OPEN_DATA}/rna-modbase-validation_2025.03/references/drach_context_m6A_sites.bed",
        "description": "ONT RNA004 modbase validation DRACH m6A ground-truth BED",
    },
    {
        "modality": "rna004_4khz",
        "relpath": "rna004_4khz/sampled_context_strands.fa",
        "url": f"{ONT_OPEN_DATA}/rna-modbase-validation_2025.03/references/sampled_context_strands.fa",
        "description": "ONT RNA004 modbase validation sampled context reference FASTA",
    },
    {
        "modality": "rna004_4khz",
        "relpath": "rna004_4khz/sampled_context_pseU_sites.bed",
        "url": f"{ONT_OPEN_DATA}/rna-modbase-validation_2025.03/references/sampled_context_pseU_sites.bed",
        "description": "ONT RNA004 modbase validation pseudouridine (pseU) ground-truth BED",
    },
    {
        "modality": "rna004_4khz",
        "relpath": "rna004_4khz/SIRV_150601a.fasta",
        "url": f"{EPI2ME_GH}/wf-transcriptomes/master/test_data/SIRV_150601a.fasta",
        "description": "EPI2ME wf-transcriptomes multi-contig spliced SIRV RNA reference FASTA",
    },
    {
        "modality": "rna004_4khz",
        "relpath": "rna004_4khz/SIRV_isoforms.gtf",
        "url": f"{EPI2ME_GH}/wf-transcriptomes/master/test_data/SIRV_isoforms.gtf",
        "description": "EPI2ME wf-transcriptomes spliced SIRV isoform GTF annotation",
    },
    # (d) Legacy FAST5 samples for pod5 convert fast5 verification
    {
        "modality": "legacy_fast5",
        "relpath": "legacy_fast5/multi_fast5_zip.fast5",
        "url": f"{POD5_RAW}/test_data/multi_fast5_zip.fast5",
        "description": "Official ONT pod5-file-format multi-read legacy FAST5 (10 reads)",
    },
    {
        "modality": "legacy_fast5",
        "relpath": "legacy_fast5/single_read.fast5",
        "url": f"{DORADO_RAW}/tests/data/fast5/single_read.fast5",
        "description": "Official Dorado single-read legacy FAST5 fixture",
    },
]

# Real public ONT POD5 files downloaded to scratch and subsetted via pod5 to --max-reads
POD5_SUBSETS: list[dict[str, Any]] = [
    {
        "modality": "dna_r1041_5khz",
        "relpath": "dna_r1041_5khz/modbase_5mc_subset.pod5",
        "url": f"{ONT_OPEN_DATA}/modbase-validation_2024.10/subset/5mC_rep1.pod5",
        "description": "ONT Open Data R10.4.1 5kHz DNA 5mC validation POD5 subset",
    },
    {
        "modality": "dna_r1041_5khz",
        "relpath": "dna_r1041_5khz/modbase_6ma_subset.pod5",
        "url": f"{ONT_OPEN_DATA}/modbase-validation_2024.10/subset/6mA_rep1.pod5",
        "description": "ONT Open Data R10.4.1 5kHz DNA 6mA validation POD5 subset",
    },
    {
        "modality": "rna004_4khz",
        "relpath": "rna004_4khz/rna004_m6a_drach_subset.pod5",
        "url": f"{ONT_OPEN_DATA}/rna-modbase-validation_2025.03/subset/m6A_DRACH.pod5",
        "description": "ONT Open Data Direct-RNA RNA004 4kHz m6A DRACH POD5 subset",
    },
    {
        "modality": "rna004_4khz",
        "relpath": "rna004_4khz/rna004_pseu_subset.pod5",
        "url": f"{ONT_OPEN_DATA}/rna-modbase-validation_2025.03/subset/pseU_rep1.pod5",
        "description": "ONT Open Data Direct-RNA RNA004 4kHz pseU POD5 subset",
    },
]

# Stream-subsetted real FASTQ (reads first --max-reads records directly from HTTP stream)
STREAM_FASTQ_SUBSETS: list[dict[str, Any]] = [
    {
        "modality": "dna_r1041_5khz",
        "relpath": "dna_r1041_5khz/plasmid_rbk114_barcode01_subset.fastq.gz",
        "url": f"{ONT_OPEN_DATA}/plasmid_2025.04/basecalls/sup/FBC24981/barcode01/ce156b78d924b8568aa7640fdd6e276c55da8547_SQK-RBK114-96_barcode01.fastq",
        "description": "ONT Open Data plasmid_2025.04 SQK-RBK114-96 barcode01 SUP FASTQ subset",
    },
]

# Official EPI2ME demo test archives (wf-clone-validation + all 9 EPI2ME workflows)
EPI2ME_DEMOS: list[dict[str, Any]] = [
    {
        "slug": "wf-clone-validation",
        "url": f"{EPI2ME_S3}/wf-clone-validation/wf-clone-validation-demo.tar.gz",
        "default_fetch": True,
        "subset_reads": False,  # Keep full 23 MB demo intact so de novo plasmid assembly succeeds
    },
    {
        "slug": "wf-amplicon",
        "url": f"{EPI2ME_S3}/wf-amplicon/wf-amplicon-demo.tar.gz",
        "default_fetch": True,
        "subset_reads": False,  # Tiny 0.94 MB archive
    },
    {
        "slug": "wf-16s",
        "url": f"{EPI2ME_S3}/wf-16s/wf-16s-demo.tar.gz",
        "default_fetch": True,
        "subset_reads": True,
    },
    {
        "slug": "wf-aav-qc",
        "url": f"{EPI2ME_S3}/wf-aav-qc/wf-aav-qc-demo.tar.gz",
        "default_fetch": True,
        "subset_reads": True,
    },
    {
        "slug": "wf-human-variation",
        "url": f"{EPI2ME_S3}/wf-human-variation/hg002%2bmods.v1/wf-human-variation-demo.tar.gz",
        "default_fetch": True,
        "subset_reads": True,
    },
    {
        "slug": "wf-bacterial-genomes",
        "url": f"{EPI2ME_S3}/wf-bacterial-genomes/wf-bacterial-genomes-demo.tar.gz",
        "default_fetch": True,
        "subset_reads": True,
    },
    {
        "slug": "wf-transcriptomes",
        "url": f"{EPI2ME_S3}/wf-transcriptomes/v2/wf-transcriptomes-demo.tar.gz",
        "default_fetch": True,
        "subset_reads": True,
    },
    # Multi-hundred-MB / GB upstream demo archives: HEAD-verified in manifest by default,
    # downloadable & subsettable on demand with --include-large-epi2me
    {
        "slug": "wf-single-cell",
        "url": f"{EPI2ME_S3}/wf-single-cell/wf-single-cell-demo.tar.gz",
        "default_fetch": False,
        "subset_reads": True,
    },
    {
        "slug": "wf-metagenomics",
        "url": f"{EPI2ME_S3}/wf-metagenomics/wf-metagenomics-demo.tar.gz",
        "default_fetch": False,
        "subset_reads": True,
    },
    {
        "slug": "wf-somatic-variation",
        "url": f"{EPI2ME_S3}/wf-somatic-variation/wf-somatic-variation-demo.tar.gz",
        "default_fetch": False,
        "subset_reads": True,
    },
]


def default_output_root() -> Path:
    bms_data = os.environ.get("BMS_DATA", "").strip()
    base = Path(bms_data).expanduser() if bms_data else (Path.home() / ".biomodstack")
    return base / "test_corpus" / "sequencing"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _request(url: str, *, method: str = "GET") -> urllib.request.Request:
    return urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT})


def head_check(url: str, timeout: int) -> dict[str, Any]:
    last_err = ""
    for attempt in range(2):
        try:
            with urllib.request.urlopen(_request(url, method="HEAD"), timeout=timeout) as resp:
                length = resp.headers.get("Content-Length")
                return {
                    "url": url,
                    "status": int(resp.status),
                    "content_length": int(length) if length and length.isdigit() else None,
                    "etag": resp.headers.get("ETag"),
                }
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt == 0:
                time.sleep(1.0)
    return {"url": url, "status": None, "content_length": None, "error": last_err}


def download_file(url: str, dest: Path, timeout: int) -> dict[str, Any]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    last_err = ""
    for attempt in range(2):
        try:
            with urllib.request.urlopen(_request(url), timeout=timeout) as resp:
                status = int(resp.status)
                written = 0
                with tmp.open("wb") as out:
                    while True:
                        chunk = resp.read(1 << 20)
                        if not chunk:
                            break
                        out.write(chunk)
                        written += len(chunk)
            tmp.replace(dest)
            return {"status": status, "downloaded_bytes": written}
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            if tmp.exists():
                tmp.unlink()
            if attempt == 0:
                time.sleep(1.5)
    raise RuntimeError(f"Download failed after 2 attempts for {url}: {last_err}")


def stream_subset_fastq_to_gz(url: str, dest: Path, max_reads: int, timeout: int) -> dict[str, Any]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    last_err = ""
    for attempt in range(2):
        try:
            read_count = 0
            with urllib.request.urlopen(_request(url), timeout=timeout) as resp:
                status = int(resp.status)
                with tmp.open("wb") as raw:
                    with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
                        while read_count < max_reads:
                            lines = [resp.readline() for _ in range(4)]
                            if not all(lines):
                                break
                            if not lines[0].startswith(b"@"):
                                raise ValueError(f"Unexpected FASTQ header line in {url}: {lines[0][:40]!r}")
                            for ln in lines:
                                gz.write(ln)
                            read_count += 1
            tmp.replace(dest)
            return {"status": status, "read_count": read_count, "final_bytes": dest.stat().st_size}
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            if tmp.exists():
                tmp.unlink()
            if attempt == 0:
                time.sleep(1.5)
    raise RuntimeError(f"Stream FASTQ subset failed for {url}: {last_err}")


def subset_pod5_file(src: Path, dst: Path, max_reads: int) -> dict[str, Any]:
    import pod5  # type: ignore[import-not-found]

    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part.pod5")
    if tmp.exists():
        tmp.unlink()
    written = 0
    sample_rate = None
    kit = None
    flow_cell = None
    with pod5.Reader(src) as reader:
        with pod5.Writer(tmp) as writer:
            for record in reader.reads():
                if written >= max_reads:
                    break
                if written == 0:
                    ri = record.run_info
                    sample_rate = int(ri.sample_rate)
                    kit = str(ri.sequencing_kit)
                    flow_cell = str(ri.flow_cell_product_code)
                writer.add_read(record.to_read())
                written += 1
    if written == 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"POD5 file contained 0 reads: {src}")
    tmp.replace(dst)
    return {
        "read_count": written,
        "sample_rate_hz": sample_rate,
        "sequencing_kit": kit,
        "flow_cell_product_code": flow_cell,
        "final_bytes": dst.stat().st_size,
    }


def subset_fastq_in_place(path: Path, max_reads: int) -> int:
    is_gz = path.name.endswith(".gz")
    tmp = path.with_name(path.name + ".subset.tmp")
    count = 0
    opener = gzip.open if is_gz else open
    with opener(path, "rb") as src:
        if is_gz:
            raw = tmp.open("wb")
            out_ctx = gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0)
        else:
            raw = None
            out_ctx = tmp.open("wb")
        try:
            with out_ctx as dst:
                while count < max_reads:
                    lines = [src.readline() for _ in range(4)]
                    if not all(lines):
                        break
                    for ln in lines:
                        dst.write(ln)
                    count += 1
        finally:
            if raw is not None:
                raw.close()
    tmp.replace(path)
    return count


def subset_bam_in_place(path: Path, max_reads: int) -> int:
    import pysam  # type: ignore[import-not-found]

    tmp = path.with_name(path.name + ".subset.bam")
    count = 0
    with pysam.AlignmentFile(path, "rb", check_sq=False) as src:
        with pysam.AlignmentFile(tmp, "wb", header=src.header) as dst:
            for read in src.fetch(until_eof=True):
                if count >= max_reads:
                    break
                dst.write(read)
                count += 1
    tmp.replace(path)
    bai = Path(str(path) + ".bai")
    if bai.exists():
        bai.unlink()
        try:
            pysam.index(str(path))
        except Exception:
            pass
    return count


def safe_extract_tar_gz(archive: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()
    with tarfile.open(archive, "r:gz") as tf:
        members = tf.getmembers()
        for member in members:
            if member.islnk() or member.issym():
                continue
            target = (dest_dir / member.name).resolve()
            if dest_resolved not in target.parents and target != dest_resolved:
                raise ValueError(f"Unsafe tar path traversal in {archive.name}: {member.name}")
        try:
            tf.extractall(dest_dir, filter="data")
        except TypeError:
            tf.extractall(dest_dir)


def subset_sam_in_place(path: Path, max_reads: int) -> int:
    tmp = path.with_name(path.name + ".subset.sam")
    count = 0
    with path.open("rb") as src, tmp.open("wb") as dst:
        for line in src:
            if line.startswith(b"@"):
                dst.write(line)
                continue
            if count < max_reads:
                dst.write(line)
                count += 1
            else:
                break
    tmp.replace(path)
    return count


def subset_epi2me_tree(root: Path, max_reads: int, max_aux_file_bytes: int = 75 * 1024 * 1024) -> dict[str, Any]:
    fastq_subsetted = 0
    bam_subsetted = 0
    sam_subsetted = 0
    pruned_large_aux: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        low = path.name.lower()
        if low.endswith((".fastq", ".fq", ".fastq.gz", ".fq.gz")):
            subset_fastq_in_place(path, max_reads)
            fastq_subsetted += 1
        elif low.endswith(".bam"):
            subset_bam_in_place(path, max_reads)
            bam_subsetted += 1
        elif low.endswith(".sam"):
            subset_sam_in_place(path, max_reads)
            sam_subsetted += 1
        elif low.endswith(".pod5"):
            subset_pod5_file(path, path, max_reads)
    # Keep compact corpus budget if an upstream demo archive embeds a giant auxiliary blob
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        size = path.stat().st_size
        if path.name.lower().endswith((".fa", ".fna", ".fasta", ".gtf", ".gff", ".gff3")):
            continue
        if size > max_aux_file_bytes:
            rel = path.relative_to(root).as_posix()
            pruned_large_aux.append({"relpath": rel, "original_bytes": size})
            path.unlink()
    return {
        "fastq_files_subsetted": fastq_subsetted,
        "bam_files_subsetted": bam_subsetted,
        "sam_files_subsetted": sam_subsetted,
        "pruned_large_aux": pruned_large_aux,
    }


def dir_size_and_files(root: Path) -> tuple[int, int]:
    total = 0
    count = 0
    for p in root.rglob("*"):
        if p.is_file():
            total += p.stat().st_size
            count += 1
    return total, count


def write_manifest(output_root: Path) -> list[tuple[str, str]]:
    manifest_path = output_root / "manifest.sha256"
    entries: list[tuple[str, str]] = []
    for path in sorted(output_root.rglob("*")):
        if not path.is_file():
            continue
        if path == manifest_path or path.name.endswith(".part"):
            continue
        rel = path.relative_to(output_root).as_posix()
        entries.append((sha256_file(path), rel))
    with manifest_path.open("w", encoding="utf-8", newline="\n") as fh:
        for digest, rel in entries:
            fh.write(f"{digest}  {rel}\n")
    return entries


def verify_manifest(output_root: Path) -> tuple[bool, int, list[str]]:
    manifest_path = output_root / "manifest.sha256"
    if not manifest_path.is_file():
        return False, 0, [f"Missing manifest: {manifest_path}"]
    errors: list[str] = []
    checked = 0
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        if "  " not in line:
            errors.append(f"Malformed manifest line: {line}")
            continue
        expected, rel = line.split("  ", 1)
        target = output_root / rel
        if not target.is_file():
            errors.append(f"MISSING: {rel}")
            continue
        actual = sha256_file(target)
        if actual != expected:
            errors.append(f"MISMATCH: {rel} expected={expected} actual={actual}")
        checked += 1
    if checked == 0:
        errors.append("Empty manifest")
    return len(errors) == 0, checked, errors


def fetch_corpus(args: argparse.Namespace) -> dict[str, Any]:
    out_root = args.output_dir.expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    max_reads = max(1, int(args.max_reads))

    records: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []

    # 1) Direct small public files
    for spec in DIRECT_FILES:
        dest = out_root / spec["relpath"]
        if dest.is_file() and not args.force:
            records.append({
                "modality": spec["modality"],
                "relpath": spec["relpath"],
                "url": spec["url"],
                "method": "cached",
                "bytes": dest.stat().st_size,
                "description": spec["description"],
            })
            continue
        try:
            dl = download_file(spec["url"], dest, timeout=args.timeout)
            records.append({
                "modality": spec["modality"],
                "relpath": spec["relpath"],
                "url": spec["url"],
                "method": "direct_download",
                "http_status": dl["status"],
                "bytes": dest.stat().st_size,
                "description": spec["description"],
            })
        except Exception as exc:
            failures.append({"relpath": spec["relpath"], "url": spec["url"], "error": str(exc)})

    # 2) Real ONT POD5 downloads subsetted via pod5 to --max-reads
    with tempfile.TemporaryDirectory(prefix="bms_corpus_pod5_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for spec in POD5_SUBSETS:
            dest = out_root / spec["relpath"]
            if dest.is_file() and not args.force:
                records.append({
                    "modality": spec["modality"],
                    "relpath": spec["relpath"],
                    "url": spec["url"],
                    "method": "cached",
                    "bytes": dest.stat().st_size,
                    "description": spec["description"],
                })
                continue
            raw_pod5 = tmp_root / Path(spec["relpath"]).name
            try:
                dl = download_file(spec["url"], raw_pod5, timeout=max(args.timeout, 300))
                sub_info = subset_pod5_file(raw_pod5, dest, max_reads=max_reads)
                records.append({
                    "modality": spec["modality"],
                    "relpath": spec["relpath"],
                    "url": spec["url"],
                    "method": "pod5_subset",
                    "http_status": dl["status"],
                    "upstream_bytes": dl["downloaded_bytes"],
                    "bytes": sub_info["final_bytes"],
                    "read_count": sub_info["read_count"],
                    "sample_rate_hz": sub_info["sample_rate_hz"],
                    "sequencing_kit": sub_info["sequencing_kit"],
                    "flow_cell_product_code": sub_info["flow_cell_product_code"],
                    "description": spec["description"],
                })
            except Exception as exc:
                failures.append({"relpath": spec["relpath"], "url": spec["url"], "error": str(exc)})
            finally:
                raw_pod5.unlink(missing_ok=True)

    # 3) Stream-subsetted FASTQs
    for spec in STREAM_FASTQ_SUBSETS:
        dest = out_root / spec["relpath"]
        if dest.is_file() and not args.force:
            records.append({
                "modality": spec["modality"],
                "relpath": spec["relpath"],
                "url": spec["url"],
                "method": "cached",
                "bytes": dest.stat().st_size,
                "description": spec["description"],
            })
            continue
        try:
            info = stream_subset_fastq_to_gz(spec["url"], dest, max_reads=max_reads, timeout=args.timeout)
            records.append({
                "modality": spec["modality"],
                "relpath": spec["relpath"],
                "url": spec["url"],
                "method": "stream_fastq_subset",
                "http_status": info["status"],
                "read_count": info["read_count"],
                "bytes": info["final_bytes"],
                "description": spec["description"],
            })
        except Exception as exc:
            failures.append({"relpath": spec["relpath"], "url": spec["url"], "error": str(exc)})

    # 4) Official EPI2ME demo test archives (wf-clone-validation + all 9 EPI2ME workflows)
    epi2me_dir = out_root / "epi2me"
    epi2me_dir.mkdir(parents=True, exist_ok=True)
    epi2me_manifest: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="bms_corpus_epi2me_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for spec in EPI2ME_DEMOS:
            slug = spec["slug"]
            url = spec["url"]
            target_dir = epi2me_dir / slug
            should_fetch = bool(spec["default_fetch"] or args.include_large_epi2me)
            head = head_check(url, timeout=30)
            entry: dict[str, Any] = {
                "slug": slug,
                "url": url,
                "head_status": head.get("status"),
                "upstream_bytes": head.get("content_length"),
                "fetched": False,
                "subset_reads": bool(spec["subset_reads"]),
            }
            if not should_fetch:
                entry["note"] = (
                    "Upstream demo archive exceeds compact default budget; pass --include-large-epi2me to download and subset."
                )
                epi2me_manifest.append(entry)
                continue
            if target_dir.is_dir() and any(target_dir.rglob("*")) and not args.force:
                sz, nfiles = dir_size_and_files(target_dir)
                entry.update({"fetched": True, "method": "cached", "file_count": nfiles, "bytes": sz})
                epi2me_manifest.append(entry)
                continue
            tar_path = tmp_root / f"{slug}-demo.tar.gz"
            try:
                if target_dir.exists():
                    shutil.rmtree(target_dir)
                dl = download_file(url, tar_path, timeout=max(args.timeout, 300))
                safe_extract_tar_gz(tar_path, target_dir)
                subset_stats = None
                if spec["subset_reads"]:
                    subset_stats = subset_epi2me_tree(target_dir, max_reads=max_reads)
                sz, nfiles = dir_size_and_files(target_dir)
                entry.update({
                    "fetched": True,
                    "method": "extracted_subset" if spec["subset_reads"] else "extracted_intact",
                    "http_status": dl["status"],
                    "downloaded_bytes": dl["downloaded_bytes"],
                    "file_count": nfiles,
                    "bytes": sz,
                    "subset_stats": subset_stats,
                })
                records.append({
                    "modality": "epi2me",
                    "relpath": f"epi2me/{slug}",
                    "url": url,
                    "method": entry["method"],
                    "bytes": sz,
                    "file_count": nfiles,
                })
            except Exception as exc:
                entry["error"] = str(exc)
                failures.append({"relpath": f"epi2me/{slug}", "url": url, "error": str(exc)})
            finally:
                tar_path.unlink(missing_ok=True)
            epi2me_manifest.append(entry)

    (epi2me_dir / "epi2me_demo_manifest.json").write_text(
        json.dumps(epi2me_manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    metadata = {
        "schema": SCHEMA_VERSION,
        "output_dir": str(out_root),
        "max_reads": max_reads,
        "include_large_epi2me": bool(args.include_large_epi2me),
        "fetched_items": records,
        "epi2me_demos": epi2me_manifest,
        "failed_sources": failures,
    }
    (out_root / "corpus_metadata.json").write_text(
        json.dumps(metadata, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    entries = write_manifest(out_root)
    total_bytes = sum((out_root / rel).stat().st_size for _, rel in entries)
    return {
        "output_dir": str(out_root),
        "manifest": str(out_root / "manifest.sha256"),
        "file_count": len(entries),
        "total_bytes": total_bytes,
        "total_mib": round(total_bytes / (1024 * 1024), 2),
        "failed_count": len(failures),
        "failed_sources": failures,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch and compactly subset real public ONT/EPI2ME sequencing test datasets."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=default_output_root(),
        help="Corpus directory (default: ${BMS_DATA:-$HOME/.biomodstack}/test_corpus/sequencing).",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify manifest.sha256 in --output-dir without downloading.",
    )
    parser.add_argument(
        "--refresh-manifest",
        action="store_true",
        help="Recompute manifest.sha256 over all files in --output-dir without downloading.",
    )
    parser.add_argument(
        "--max-reads",
        type=int,
        default=50,
        help="Maximum reads to retain per subsetted POD5/FASTQ/BAM file (default: 50).",
    )
    parser.add_argument(
        "--include-large-epi2me",
        action="store_true",
        help="Also download and subset multi-hundred-MB/GB EPI2ME demo tarballs (wf-single-cell, wf-metagenomics, wf-somatic-variation).",
    )
    parser.add_argument("--force", action="store_true", help="Re-download and re-subset existing files.")
    parser.add_argument("--timeout", type=int, default=120, help="HTTP timeout in seconds (default: 120).")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    out_root = args.output_dir.expanduser().resolve()
    if args.verify:
        ok, checked, errors = verify_manifest(out_root)
        print(json.dumps({"verified": ok, "output_dir": str(out_root), "checked_files": checked, "errors": errors}, indent=2))
        return 0 if ok else 1
    if args.refresh_manifest:
        entries = write_manifest(out_root)
        ok, checked, errors = verify_manifest(out_root)
        total_bytes = sum((out_root / rel).stat().st_size for _, rel in entries)
        print(json.dumps({"verified": ok, "output_dir": str(out_root), "checked_files": checked, "total_bytes": total_bytes, "errors": errors}, indent=2))
        return 0 if ok else 1
    summary = fetch_corpus(args)
    ok, checked, errors = verify_manifest(out_root)
    summary["verified"] = ok
    summary["checked_files"] = checked
    summary["verify_errors"] = errors
    print(json.dumps(summary, indent=2))
    return 0 if (ok and summary["failed_count"] == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
