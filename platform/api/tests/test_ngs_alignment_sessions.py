"""Core contract, pysam alignment/CIGAR/Q-score, concurrency, security, and Contract D/E tests for NGS alignment sessions."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import fcntl
import hashlib
import inspect
import io
import json
import math
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pysam
import pytest
import rfc8785
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from jsonschema import validate as validate_jsonschema
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

API_ROOT = Path(__file__).resolve().parents[1]
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from routers import ngs_alignment_sessions as ngs_routes  # noqa: E402
from services import alignment_access, molbio_ops, ngs_alignment_sessions as service, sequence_alignment  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_runtime_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("BMS_RUNTIME_IMAGE_STORE", raising=False)
    monkeypatch.setenv("BMS_CONTAINER_DIR", str(tmp_path / "apptainer"))
    monkeypatch.setattr(service, "_creation_authority", lambda: ("1" * 40, "2" * 40))


def _ngs_app() -> FastAPI:
    app = FastAPI()
    app.add_exception_handler(ngs_routes.OntNgsRouteError, ngs_routes.ont_ngs_route_error_handler)
    ngs_routes.install_governed_ngs_openapi(app)
    app.include_router(ngs_routes.router, prefix="/api")
    return app


def _fast_engine(db_path: Path):
    eng = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    @event.listens_for(eng.sync_engine, "connect")
    def _fast(dbapi_conn, _rec):
        dbapi_conn.execute("PRAGMA synchronous=OFF")
    return eng


def _write_governed_alignment_fixture(path: Path, *, read_count: int = 12) -> tuple[Path, str, int, str, int]:
    header = {"HD": {"VN": "1.6", "SO": "coordinate"}, "SQ": [{"SN": "plasmid", "LN": 1000}]}
    with pysam.AlignmentFile(path, "wb", header=header) as out:
        supp_records = []
        for i in range(read_count):
            seg = pysam.AlignedSegment()
            seg.query_name, seg.query_sequence, seg.flag = f"read-{i:02d}", "ACGT" * 10, (16 if i % 2 else 0)
            seg.reference_id, seg.reference_start, seg.mapping_quality, seg.cigar = 0, i * 10, 60, ((0, 40),)
            seg.query_qualities = pysam.qualitystring_to_array("I" * 40)
            out.write(seg)
            if i < 3:
                sup = pysam.AlignedSegment()
                sup.query_name, sup.query_sequence, sup.flag = seg.query_name, seg.query_sequence, 2048
                sup.reference_id, sup.reference_start, sup.mapping_quality, sup.cigar = 0, 500 + i * 10, 30, ((0, 40),)
                sup.query_qualities = seg.query_qualities
                supp_records.append(sup)
        for sup in supp_records:
            out.write(sup)
        sec = pysam.AlignedSegment()
        sec.query_name, sec.query_sequence, sec.flag, sec.reference_id, sec.reference_start, sec.mapping_quality, sec.cigar = "read-00", "ACGT" * 10, 256, 0, 900, 20, ((0, 40),)
        sec.query_qualities = pysam.qualitystring_to_array("I" * 40)
        out.write(sec)
        unm = pysam.AlignedSegment()
        unm.query_name, unm.query_sequence, unm.flag, unm.reference_id, unm.reference_start = "unmapped", "A" * 40, 4, -1, -1
        unm.query_qualities = pysam.qualitystring_to_array("I" * 40)
        out.write(unm)
    pysam.index(str(path))
    index = Path(f"{path}.bai")
    bam_sha, bam_size = service._sha256_file_and_size(path)
    bai_sha, bai_size = service._sha256_file_and_size(index)
    return index, bam_sha, bam_size, bai_sha, bai_size


@pytest.fixture
def presentation_http_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    source = tmp_path / "source.bam"
    index, bam_sha, bam_size, bai_sha, bai_size = _write_governed_alignment_fixture(source)
    monkeypatch.setattr(service, "get_analysis_cache_dir", lambda: tmp_path / "analysis-cache")
    job_id, session_id = "00000000-0000-4000-8000-000000000001", "6" * 24
    job = SimpleNamespace(id=job_id)

    @asynccontextmanager
    async def pinned_root(_job):
        yield tmp_path

    monkeypatch.setattr(ngs_routes, "_validated_pinned_result_root", pinned_root)
    monkeypatch.setattr(ngs_routes, "_job_session_authority", lambda _job: {})
    monkeypatch.setattr(ngs_routes, "_job_authority", lambda _job: {})
    monkeypatch.setattr(
        service, "resolve_alignment_session_and_bundle",
        lambda *_a, **_k: (
            {"ready": True, "mode": "primary", "artifact_set_sha256": "a" * 64, "alignment_pair_sha256": "b" * 64},
            source, {"sha256": bam_sha, "size_bytes": bam_size, "source_manifest_sha256": "e" * 64, "relative_path": source.name},
            index, {"sha256": bai_sha, "size_bytes": bai_size, "relative_path": index.name},
        ),
    )
    app = _ngs_app()
    app.dependency_overrides[ngs_routes.require_alignment_job] = lambda: job
    return app, job_id, session_id


def test_presentation_primary_selection_byte_ceiling_eviction_and_symlink_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.bam"
    index, bam_sha, bam_size, bai_sha, bai_size = _write_governed_alignment_fixture(source, read_count=20)
    pkg = service.build_alignment_presentation(
        source, bam_sha256=bam_sha, bam_size_bytes=bam_size, index=index, index_sha256=bai_sha,
        index_size_bytes=bai_size, source_manifest_sha256="a" * 64, job_id="job-a", session_id="1" * 24,
        mode="primary", cache_root=tmp_path / "cache", target_reads=5, max_output_bytes=1_000_000,
    )
    receipt = pkg["manifest"]
    with pysam.AlignmentFile(pkg["bam_path"], "rb") as preview:
        recs = list(preview.fetch(until_eof=True))
    assert len({r.query_name for r in recs}) == 5
    assert all(not r.is_unmapped and not r.is_secondary and not r.is_supplementary for r in recs)
    assert receipt["source_record_counts"] == {"mapped_primary": 20, "secondary": 1, "supplementary": 3, "unmapped": 1}
    validated = ngs_routes.OntAlignmentPresentationV1.model_validate(ngs_routes._presentation_response("job-a", "1" * 24, pkg))
    assert validated.preview.bam.url.endswith(f"/presentation/{receipt['authority_sha256']}/bam")

    # Deterministic byte ceiling
    capped_a = service.build_alignment_presentation(
        source, bam_sha256=bam_sha, bam_size_bytes=bam_size, index=index, index_sha256=bai_sha,
        index_size_bytes=bai_size, source_manifest_sha256="b" * 64, job_id="job-b", session_id="2" * 24,
        mode="primary", cache_root=tmp_path / "cap-a", target_reads=20, max_output_bytes=250,
    )
    capped_b = service.build_alignment_presentation(
        source, bam_sha256=bam_sha, bam_size_bytes=bam_size, index=index, index_sha256=bai_sha,
        index_size_bytes=bai_size, source_manifest_sha256="b" * 64, job_id="job-b", session_id="2" * 24,
        mode="primary", cache_root=tmp_path / "cap-b", target_reads=20, max_output_bytes=250,
    )
    assert capped_a["bam_metadata"]["size_bytes"] <= 250
    assert capped_a["manifest"]["selected_read_set_sha256"] == capped_b["manifest"]["selected_read_set_sha256"]

    # Namespace eviction + crash residue cleanup
    monkeypatch.setattr(service, "ALIGNMENT_PRESENTATION_CACHE_MAX_ENTRIES", 2)
    ev_cache = tmp_path / "evict"
    common = dict(bam_sha256=bam_sha, bam_size_bytes=bam_size, index=index, index_sha256=bai_sha,
                  index_size_bytes=bai_size, job_id="job-ev", session_id="9" * 24, mode="primary",
                  cache_root=ev_cache, target_reads=3, max_output_bytes=1_000_000)
    p1 = service.build_alignment_presentation(source, source_manifest_sha256=f"{1:064x}", **common)
    p2 = service.build_alignment_presentation(source, source_manifest_sha256=f"{2:064x}", **common)
    ns = ev_cache / "job-ev" / ("9" * 24)
    (ns / ".orphan-crashed").mkdir()
    p3 = service.build_alignment_presentation(
        source, source_manifest_sha256=f"{3:064x}",
        expected_manifest_sha256=p1["manifest_metadata"]["sha256"], **common,
    )
    retained = {p.name for p in ns.iterdir() if p.is_dir() and not p.name.startswith(".")}
    assert retained == {p1["manifest"]["authority_sha256"], p3["manifest"]["authority_sha256"]}
    assert [p.name for p in ns.iterdir() if p.name.startswith(".")] == [".generation.lock"]

    # Cached resolution never re-opens source; symlinked authority root fails closed
    outside = tmp_path / "outside"
    outside.mkdir()
    sym_root = tmp_path / "sym-presentations"
    sym_root.symlink_to(outside, target_is_directory=True)
    with pytest.raises(service.AlignmentSessionError, match="presentation root"):
        service.build_alignment_presentation(source, source_manifest_sha256="c" * 64, **{**common, "cache_root": sym_root})
    assert list(outside.iterdir()) == []
    monkeypatch.setattr(service, "_open_regular_file_no_symlinks", lambda *_a: (_ for _ in ()).throw(AssertionError("source opened")))
    cached = service.resolve_cached_alignment_presentation(
        "job-ev", "9" * 24, cache_root=ev_cache,
        expected_authority_sha256=p1["manifest"]["authority_sha256"],
        expected_manifest_sha256=p1["manifest_metadata"]["sha256"],
    )
    assert cached["manifest"]["source_alignment_sha256"] == bam_sha


def test_locus_slice_caps_primary_overlap_only_and_rejects_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.bam"
    index, bam_sha, bam_size, bai_sha, bai_size = _write_governed_alignment_fixture(source, read_count=20)
    common = dict(
        bam_sha256=bam_sha, bam_size_bytes=bam_size, index=index, index_sha256=bai_sha, index_size_bytes=bai_size,
        source_identity=service.source_stat_identity(source), source_index_identity=service.source_stat_identity(index),
        source_manifest_sha256="f" * 64, presentation_authority_sha256="a" * 64, presentation_manifest_sha256="b" * 64,
        job_id="job-f", session_id="6" * 24, contig="plasmid", start=1, end=600, max_reads=3,
        cache_root=tmp_path / "locus-cache",
    )
    monkeypatch.setattr(service, "_verify_descriptor", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("full source hash")))
    s1 = service.build_alignment_locus_slice(source, **common)
    s2 = service.build_alignment_locus_slice(source, **common)
    assert s1["receipt"]["selected_read_count"] == 3 and s1["receipt"]["capped"] is True
    assert s1["receipt"]["selected_read_set_sha256"] == s2["receipt"]["selected_read_set_sha256"]

    # max_records cap on deep region
    deep = service.build_alignment_locus_slice(source, **{**common, "max_reads": 10, "max_records": 3, "cache_root": tmp_path / "deep"})
    with pysam.AlignmentFile(deep["bam_path"], "rb") as sliced:
        assert sliced.count(until_eof=True) <= 3

    # Tampered receipt, invalid contig, and excessive span fail closed
    tampered = json.loads(s2["manifest_path"].read_text(encoding="utf-8"))
    tampered["source_manifest_sha256"] = "0" * 64
    s2["manifest_path"].write_bytes(rfc8785.dumps(tampered))
    with pytest.raises(service.AlignmentSessionError, match="authority"):
        service.resolve_cached_alignment_locus_slice(s2["slice_id"], cache_root=cast(Path, common["cache_root"]))
    with pytest.raises(service.AlignmentSessionError, match="contig"):
        service.build_alignment_locus_slice(source, **{**common, "contig": "../bad"})
    with pytest.raises(service.AlignmentSessionError, match="span"):
        service.build_alignment_locus_slice(source, **{**common, "end": service.LOCUS_MAX_SPAN + 1})

    # Supplementary-only overlap must admit 0 primary reads
    sup_bam = tmp_path / "supp_only.bam"
    header = {"HD": {"VN": "1.6", "SO": "coordinate"}, "SQ": [{"SN": "plasmid", "LN": 1000}]}
    with pysam.AlignmentFile(sup_bam, "wb", header=header) as out:
        for flag, start in ((0, 9), (2048, 499)):
            seg = pysam.AlignedSegment()
            seg.query_name, seg.query_sequence, seg.flag = "outside-primary", "A" * 40, flag
            seg.reference_id, seg.reference_start, seg.mapping_quality, seg.cigar = 0, start, 60, ((0, 40),)
            seg.query_qualities = pysam.qualitystring_to_array("I" * 40)
            out.write(seg)
    pysam.index(str(sup_bam))
    sup_idx = Path(f"{sup_bam}.bai")
    sb_sha, sb_sz = service._sha256_file_and_size(sup_bam)
    si_sha, si_sz = service._sha256_file_and_size(sup_idx)
    sup_pkg = service.build_alignment_locus_slice(
        sup_bam, bam_sha256=sb_sha, bam_size_bytes=sb_sz, index=sup_idx, index_sha256=si_sha, index_size_bytes=si_sz,
        source_identity=service.source_stat_identity(sup_bam), source_index_identity=service.source_stat_identity(sup_idx),
        source_manifest_sha256="f" * 64, presentation_authority_sha256="a" * 64, presentation_manifest_sha256="b" * 64,
        job_id="job-sup", session_id="7" * 24, contig="plasmid", start=500, end=550, max_reads=10, cache_root=tmp_path / "sup-cache",
    )
    assert sup_pkg["receipt"]["overlapping_read_count"] == 0 and sup_pkg["receipt"]["selected_read_count"] == 0


def test_read_inspection_error_space_q_primary_filter_cigar_nm_and_move_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Error-space Q: Q5 + Q30 arithmetic mean is 17.5, error-space mean is ~7.996
    q_mixed = chr(33 + 5) + chr(33 + 30)
    expected_q = -10.0 * math.log10((10.0 ** (-5 / 10.0) + 10.0 ** (-30 / 10.0)) / 2.0)
    assert service._mean_quality(q_mixed) == pytest.approx(expected_q, rel=1e-6)
    assert service._mean_quality([5, 30]) == pytest.approx(expected_q, rel=1e-6)
    assert service._mean_quality(q_mixed) < 10.0
    assert service._mean_quality(None) is None and service._mean_quality("*") is None

    # CIGAR N reference skip in alignment_end_1based + OntSortableReadV1
    hdr = pysam.AlignmentHeader.from_dict({"HD": {"VN": "1.6"}, "SQ": [{"SN": "plasmid", "LN": 500}]})
    seg_n = pysam.AlignedSegment(hdr)
    seg_n.query_name, seg_n.flag, seg_n.reference_id, seg_n.reference_start = "read-n", 0, 0, 9
    seg_n.mapping_quality, seg_n.cigarstring, seg_n.query_sequence = 60, "10M50N20M", "A" * 30
    seg_n.query_qualities = pysam.qualitystring_to_array("I" * 30)
    row_n = service._pysam_record_to_read(seg_n, include_sequence=False)
    assert row_n is not None and row_n["alignment_end_1based"] == 89
    assert ngs_routes.OntSortableReadV1.model_validate(row_n).alignment_end_1based == 89

    # BAM primary-only filter (-F 2308), full CIGAR+NM metrics, cursor/scan cap
    bam = tmp_path / "flags_metrics.bam"
    header = {"HD": {"VN": "1.6", "SO": "coordinate"}, "SQ": [{"SN": "plasmid", "LN": 500}]}
    with pysam.AlignmentFile(bam, "wb", header=header) as out:
        for qname, flag, pos, cigar, seq, qual, nm in (
            ("target-read", 256, 10, "4M", "AAAA", "!!!!", 0),
            ("target-read", 2048, 20, "4M", "CCCC", "####", 0),
            ("target-read", 0, 50, "5S80M3I7M4D6N5M2S", "A" * 102, "I" * 102, 12),
            ("other-read", 0, 200, "4M", "ACGT", "IIII", 0),
            ("unmapped-read", 4, -1, None, "NNNN", "!!!!", None),
        ):
            s = pysam.AlignedSegment()
            s.query_name, s.flag, s.reference_id, s.reference_start = qname, flag, (-1 if flag & 4 else 0), pos
            s.mapping_quality, s.cigarstring, s.query_sequence = (0 if flag & 4 else 60), cigar, seq
            s.query_qualities = pysam.qualitystring_to_array(qual)
            if nm is not None:
                s.set_tag("NM", nm)
            out.write(s)
    pysam.index(str(bam))
    idx = Path(f"{bam}.bai")
    page = service.read_bam_page(bam, index=idx, limit=10, include_sequence=True)
    assert [r["read_id"] for r in page["reads"]] == ["target-read", "other-read"]
    row = page["reads"][0]
    assert (row["flags"], row["start_1based"]) == (0, 51)
    assert (row["aligned_query_bases"], row["inserted_bases"], row["deleted_bases"], row["skipped_reference_bases"], row["clipped_bases"]) == (95, 3, 4, 6, 7)
    assert row["edit_distance"] == 12 and row["reference_substitution_count"] == 5
    assert row["aligned_fraction"] == pytest.approx(95 / 102) and row["reference_disagreement_rate"] == pytest.approx(12 / 99)
    exact = service.read_bam_exact(bam, "target-read", index=idx)
    assert exact["scan_truncated"] is False and exact["read"]["flags"] == 0
    assert service.read_bam_exact(bam, "unmapped-read", index=idx)["read"] is None
    with pytest.raises(service.AlignmentSessionError, match="cursor must not exceed"):
        service.read_bam_page(bam, cursor=str(service.MAX_READ_CURSOR + 1))
    monkeypatch.setattr(service, "MAX_READ_SCAN", 1)
    assert service.read_bam_page(bam, q="missing")["scan_truncated"] is True

    # Hard-clipping, malformed/incoherent CIGAR & NM, and Dorado move bounds
    hc = service._alignment_quality_metrics("10H90M", ["NM:i:0"], 90)
    assert hc["aligned_fraction"] == pytest.approx(0.9) and hc["clipped_fraction"] == pytest.approx(0.1)
    for bad_cigar in ("*", "90Mgarbage", "90M", "0M", "45M5S45M"):
        assert all(v is None for v in service._alignment_quality_metrics(bad_cigar, ["NM:i:0"], 100).values())
    for bad_nm in (["NM:i:1"], ["NM:i:5", "NM:i:5"], ["NM:i:bad"]):
        assert service._alignment_quality_metrics("5M3I5M", bad_nm, 13)["edit_distance"] is None
    assert service._alignment_quality_metrics("5X", ["NM:i:0"], 5)["edit_distance"] is None
    missing_nm = service._alignment_quality_metrics("90M10S", [], 100)
    assert missing_nm["aligned_query_bases"] == 90 and missing_nm["edit_distance"] is None
    mv = service.dorado_move_metrics(["mv:B:c,5,0,1,0,127,3", "ts:i:10", "ns:i:670"], signal_sample_count=700, sampling_rate_hz=4000, aligned_reference_bases=100)
    assert mv["dorado_emitted_bases"] == 131 and mv["samples_per_aligned_reference_base"] == 6.6
    assert service.dorado_move_metrics(["mv:B:c,5,0,1", "ts:i:10"], signal_sample_count=700, sampling_rate_hz=4000, aligned_reference_bases=100)["dorado_emitted_bases"] is None


def test_sortable_locus_sort_query_binding_and_typed_400_409_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        {"read_id": "read-b", "start_1based": 20, "flags": 0, "duration_seconds": 2.0, "mean_quality": 12.0},
        {"read_id": "read-a", "start_1based": 10, "flags": 0, "duration_seconds": None, "mean_quality": 18.0},
        {"read_id": "read-c", "start_1based": 30, "flags": 16, "duration_seconds": 1.0, "mean_quality": 15.0},
    ]
    p1 = service.sort_locus_read_metrics_page(rows, authority_sha256="a" * 64, sort_by="duration_seconds", sort_direction="desc", query=None, metric_min=None, metric_max=None, cursor=None, limit=1)
    p2 = service.sort_locus_read_metrics_page(rows, authority_sha256="a" * 64, sort_by="duration_seconds", sort_direction="desc", query=None, metric_min=None, metric_max=None, cursor=p1["next_cursor"], limit=1)
    p3 = service.sort_locus_read_metrics_page(rows, authority_sha256="a" * 64, sort_by="duration_seconds", sort_direction="desc", query=None, metric_min=None, metric_max=None, cursor=p2["next_cursor"], limit=5)
    assert [r["read_id"] for r in p1["reads"] + p2["reads"] + p3["reads"]] == ["read-b", "read-c", "read-a"]
    with pytest.raises(service.AlignmentSessionError, match="cursor.*query"):
        service.sort_locus_read_metrics_page(rows, authority_sha256="a" * 64, sort_by="mean_quality", sort_direction="desc", query=None, metric_min=None, metric_max=None, cursor=p1["next_cursor"], limit=1)

    class RejectLookup:
        async def get(self, *_a: Any, **_k: Any) -> None:
            pytest.fail("lookup must not occur")

    app = _ngs_app()
    app.dependency_overrides[ngs_routes.require_alignment_job] = lambda: SimpleNamespace(
        id="job-a", params={"source_instrument_run_id": "run-auth", "source_instrument_observed_generation": 7},
    )
    app.dependency_overrides[ngs_routes.get_session] = lambda: RejectLookup()
    client = TestClient(app, client=("127.0.0.1", 40000))
    for bad_q in ({"sort_by": "unsupported"}, {"metric_min": "nan"}, {"metric_min": "2", "metric_max": "1"}):
        r = client.get("/api/jobs/job-a/alignment-sessions/s/locus-slices/l/reads", params=bad_q)
        assert r.status_code == 400 and r.json()["code"] == "NGS_RANGE_INVALID"
    conflict = client.get("/api/jobs/job-a/alignment-sessions/s/locus-slices/l/reads", params={"raw_run_id": "run-other", "raw_observed_generation": 7, "raw_representation_id": "rep-a"})
    assert conflict.status_code == 409 and conflict.json()["code"] == "NGS_AUTHORITY_CONFLICT"


def test_multi_contig_reference_and_exact_m5_identity_validation(tmp_path: Path) -> None:
    job_dir = tmp_path / "job-multi"
    qc_dir = job_dir / "fastq_qc"
    qc_dir.mkdir(parents=True)
    seq_short, seq_long = "ACGT" * 5, "TGCA" * 20
    ref = qc_dir / "reference.fasta"
    ref.write_text(f">short_plasmid\n{seq_short}\n>long_backbone\n{seq_long}\n", encoding="utf-8")
    fai = qc_dir / "reference.fasta.fai"
    fai.write_text(f"short_plasmid\t{len(seq_short)}\t15\t{len(seq_short)}\t{len(seq_short) + 1}\nlong_backbone\t{len(seq_long)}\t51\t{len(seq_long)}\t{len(seq_long) + 1}\n", encoding="utf-8")
    ref_sha = hashlib.sha256((seq_short + seq_long).encode("ascii")).hexdigest()
    bam = qc_dir / "aligned.bam"
    header = {
        "HD": {"VN": "1.6", "SO": "coordinate"},
        "SQ": [
            {"SN": "short_plasmid", "LN": len(seq_short), "M5": hashlib.md5(seq_short.encode()).hexdigest()},
            {"SN": "long_backbone", "LN": len(seq_long), "M5": hashlib.md5(seq_long.encode()).hexdigest()},
        ],
    }
    with pysam.AlignmentFile(bam, "wb", header=header) as out:
        for idx, (ref_id, seq) in enumerate(((0, seq_short), (1, seq_long))):
            seg = pysam.AlignedSegment()
            seg.query_name, seg.flag, seg.reference_id, seg.reference_start = f"multi-{idx}", 0, ref_id, 0
            seg.mapping_quality, seg.cigarstring, seg.query_sequence = 60, f"{len(seq)}M", seq
            seg.query_qualities = pysam.qualitystring_to_array("I" * len(seq))
            out.write(seg)
    pysam.index(str(bam))
    bai = Path(f"{bam}.bai")
    manifest = {
        "artifact_schema_version": 2, "schema": "sequence_qc.manifest.v1", "workflow_id": "ont_fastq_qc",
        "job_id": "job-multi", "input_mode": "fastq", "analysis_status": "completed",
        "alignment_session": {"mode": "primary", "reference_sequence_sha256": ref_sha},
        "summary": {"reference_topology": "linear"},
        "artifacts": [
            {"kind": k, "path": rel, "required": k == "reference", "state": "present",
             "sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "size_bytes": p.stat().st_size}
            for k, rel, p in (("alignment_bam", "aligned.bam", bam), ("alignment_bai", "aligned.bam.bai", bai), ("reference", "reference.fasta", ref), ("reference_index", "reference.fasta.fai", fai))
        ],
    }
    (qc_dir / "qc_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    sessions = service.build_alignment_sessions("job-multi", source_reference_sha256=ref_sha, results_dir=tmp_path)
    assert len(sessions) == 1 and sessions[0]["ready"] is True
    assert sessions[0]["reference"]["contig"] == "long_backbone" and sessions[0]["reference"]["length_bp"] == len(seq_long)
    assert len(sessions[0]["reference"]["contigs"]) == 2

    # Wrong M5 rejected; missing M5 requires manifest binding
    bad_bam, bad_ref = tmp_path / "bad.bam", tmp_path / "bad.fa"
    bad_ref.write_text(">ref\nCCCCCCCC\n", encoding="utf-8")
    with pysam.AlignmentFile(bad_bam, "wb", header={"HD": {"VN": "1.6", "SO": "coordinate"}, "SQ": [{"SN": "ref", "LN": 8, "M5": hashlib.md5(b"AAAAAAAA", usedforsecurity=False).hexdigest()}]}):
        pass
    pysam.index(str(bad_bam))
    ok, reason = service._validate_alignment_bundle(bad_bam, Path(f"{bad_bam}.bai"), bad_ref, hashlib.sha256(b"CCCCCCCC").hexdigest())
    assert ok is False and reason is not None and "exact reference identity" in reason

    nom5_bam = tmp_path / "nom5.bam"
    with pysam.AlignmentFile(nom5_bam, "wb", header={"HD": {"VN": "1.6", "SO": "coordinate"}, "SQ": [{"SN": "ref", "LN": 8}]}):
        pass
    pysam.index(str(nom5_bam))
    assert service._validate_alignment_bundle(nom5_bam, Path(f"{nom5_bam}.bai"), bad_ref, hashlib.sha256(b"CCCCCCCC").hexdigest()) == (True, None)
    assert service._validate_alignment_bundle(nom5_bam, Path(f"{nom5_bam}.bai"), bad_ref, "0" * 64)[0] is False


@pytest.mark.asyncio
async def test_verified_snapshot_tamper_html_sandbox_and_http_range_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Same-size retimed tamper detection
    art = tmp_path / "artifact.bin"
    art.write_bytes(b"original")
    st = art.stat()
    orig_sha = hashlib.sha256(b"original").hexdigest()
    art.write_bytes(b"tampered")
    os.utime(art, ns=(st.st_atime_ns, st.st_mtime_ns))
    with pytest.raises(service.AlignmentSessionError, match="integrity"):
        service.open_verified_artifact_snapshot(art, expected_size=8, expected_sha256=orig_sha)

    # Sandboxed HTML attachment + HTTP 304/409/400/416/206/200/HEAD contract
    job_id = "00000000-0000-4000-8000-000000000001"
    content = b"0123456789"
    bam = tmp_path / "aligned.bam"
    bam.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    etag = f'"sha256:{digest}"'
    meta = {"kind": "alignment", "size_bytes": len(content), "sha256": digest, "mime_type": "application/octet-stream"}

    async def serve(path: Path = bam, m: dict[str, Any] = meta, method: str = "GET", headers: list[tuple[bytes, bytes]] | None = None):
        req = Request({"type": "http", "method": method, "path": "/artifact", "headers": headers or []})
        return await ngs_routes._serve_artifact(path, m, req, job_id=job_id)

    assert (await serve(headers=[(b"if-none-match", etag.encode())])).status_code == 304
    bam.write_bytes(b"replacement")
    assert (await serve(headers=[(b"if-none-match", etag.encode())])).status_code == 409
    bam.write_bytes(content)
    malformed = await serve(headers=[(b"range", b"bytes=9-1")])
    unsat = await serve(headers=[(b"range", b"bytes=10-")])
    assert malformed.status_code == 400 and unsat.status_code == 416 and unsat.headers["content-range"] == "bytes */10"
    part = await serve(headers=[(b"range", b"bytes=2-5"), (b"if-range", etag.encode())])
    assert part.status_code == 206 and isinstance(part, StreamingResponse)
    assert b"".join([c.encode() if isinstance(c, str) else bytes(c) async for c in part.body_iterator]) == b"2345"
    full = await serve(headers=[(b"range", b"bytes=2-5"), (b"if-range", b'"other"')])
    assert full.status_code == 200 and b"".join([c.encode() if isinstance(c, str) else bytes(c) async for c in full.body_iterator]) == content
    head = await serve(method="HEAD", headers=[(b"range", b"bytes=2-5")])
    assert head.status_code == 200 and head.body == b"" and head.headers["content-length"] == "10"
    err_schema = json.loads((API_ROOT.parents[1] / "schemas/ngs/ont_ngs_error_v1.schema.json").read_text(encoding="utf-8"))
    for resp in (malformed, unsat):
        validate_jsonschema(json.loads(bytes(resp.body)), err_schema)

    report = tmp_path / "evidence.html"
    report.write_bytes(b"<html></html>")
    r_sha = hashlib.sha256(report.read_bytes()).hexdigest()
    html_resp = await serve(path=report, m={"kind": "human_evidence_report", "size_bytes": report.stat().st_size, "sha256": r_sha, "mime_type": "text/html"})
    assert html_resp.status_code == 200
    assert html_resp.headers["content-disposition"].startswith("attachment;")
    assert html_resp.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert html_resp.headers["x-content-type-options"] == "nosniff"


def test_presentation_concurrency_locks_and_tampered_derivative_rejection(
    tmp_path: Path, presentation_http_app, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, job_id, session_id = presentation_http_app
    url = f"/api/jobs/{job_id}/alignment-sessions/{session_id}/presentation"
    # Independent job lock does not block warm reads
    other_ns = tmp_path / ".alignment-presentations" / "job-other" / ("7" * 24)
    other_ns.mkdir(parents=True, exist_ok=True)
    with TestClient(app) as client:
        first = client.get(url)
        assert first.status_code == 200, first.text
        receipt = first.json()
        with (other_ns / ".generation.lock").open("a+b") as other_lock:
            fcntl.flock(other_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            descriptors = [receipt["preview"]["bam"], receipt["preview"]["index"], receipt["coverage"]["artifact"]]
            with ThreadPoolExecutor(max_workers=4) as pool:
                resps = [f.result(timeout=5) for f in [pool.submit(client.get, d["url"], headers={"Range": "bytes=0-15"}) for d in descriptors]]
            assert [r.status_code for r in resps] == [206, 206, 206] and all(len(r.content) == 16 for r in resps)

        # Held session lock returns retryable 503 NGS_PRESENTATION_BUSY
        ns = tmp_path / ".alignment-presentations" / job_id / session_id
        with (ns / ".generation.lock").open("a+b") as lock_fh:
            fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            busy = client.get(url)
        assert busy.status_code == 503 and busy.json()["code"] == "NGS_PRESENTATION_BUSY" and busy.json()["retryable"] is True

        # Self-consistent attacker-rewritten derivative manifest/BAM is rejected (409)
        authority = receipt["preview"]["bam"]["url"].split("/")[-2]
        directory = ns / authority
        bam = directory / "alignment-preview.bam"
        bam.write_bytes(b"not scientific BAM")
        manifest_path = directory / "manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        manifest["outputs"]["bam"] = {"sha256": hashlib.sha256(bam.read_bytes()).hexdigest(), "size_bytes": bam.stat().st_size}
        manifest_path.write_bytes(rfc8785.dumps(manifest))
        denied = client.get(receipt["preview"]["bam"]["url"], headers={"Range": "bytes=0-15"})
        assert denied.status_code == 409 and denied.json()["code"] == "NGS_AUTHORITY_CONFLICT"


def test_descriptor_waits_for_active_producer(presentation_http_app, monkeypatch: pytest.MonkeyPatch) -> None:
    app, job_id, session_id = presentation_http_app
    url = f"/api/jobs/{job_id}/alignment-sessions/{session_id}/presentation"
    entered, release, contended = threading.Event(), threading.Event(), threading.Event()
    build, verify = service.build_alignment_presentation, service._verify_descriptor
    source_passes: list[str] = []

    def gated_verify(handle, size, digest):
        if not source_passes or digest == source_passes[0]:
            source_passes.append(digest)
            entered.set()
            assert release.wait(10)
        return verify(handle, size, digest)

    def observe_build(*a, **k):
        try:
            return build(*a, **k)
        except service.AlignmentPresentationBusy:
            contended.set()
            raise

    monkeypatch.setattr(service, "_verify_descriptor", gated_verify)
    monkeypatch.setattr(service, "build_alignment_presentation", observe_build)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as pool:
        prod = pool.submit(client.get, url)
        try:
            assert entered.wait(5)
            waiter = pool.submit(client.get, url)
            assert contended.wait(5)
        finally:
            release.set()
        r1, r2 = prod.result(10), waiter.result(10)
    assert r1.status_code == r2.status_code == 200 and r1.json() == r2.json() and len(source_passes) == 1


def test_contract_e_capability_cookies_retired_and_shared_sequence_utils() -> None:
    params = inspect.signature(ngs_routes.require_alignment_job).parameters
    assert "domain_session" not in params
    assert alignment_access.request_is_authorized(SimpleNamespace(), "job-x", {}) is True
    for retired in ("rotate_alignment_access", "revoke_alignment_access", "get_alignment_preview"):
        assert not hasattr(ngs_routes, retired)
    assert sequence_alignment._reverse_complement("ATGCGT") == molbio_ops.reverse_complement("ATGCGT", sequence_type="dna")
    assert sequence_alignment._reverse_complement("AUGCGU") == molbio_ops.reverse_complement("AUGCGU", sequence_type="rna")
    assert sequence_alignment.parse_fasta_records(">p_a desc\nATGC\nGTAA\n>p_b\nCCGG\n") == [("p_a desc", "ATGCGTAA"), ("p_b", "CCGG")]


@pytest.mark.asyncio
async def test_save_ngs_consensus_to_molbio_imports_gbk_plannotate_and_links_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from Bio import SeqIO
    from Bio.Seq import Seq
    from Bio.SeqFeature import FeatureLocation, SeqFeature
    from Bio.SeqRecord import SeqRecord
    from database import Base as CoreBase, Job, get_session
    from experiment_database import get_experiment_session
    from experiment_models import ExperimentAggregateHead, ExperimentBase, ExperimentRevision
    from molbio_database import get_molbio_session
    from molbio_models import MolBioBase, MolecularRevision, NucleotideSequence
    from molbio_ngs_database import get_molbio_ngs_session
    from molbio_ngs_models import MolBioNGSBase, MolBioNGSDomainState
    from routers import molbio_ops as molbio_ops_router
    from services.project_hub import get_project_sequences_payload

    results_root = tmp_path / "results"
    wf_out = results_root / "job-consensus-1" / "assembly" / "wf_clone_out"
    wf_out.mkdir(parents=True)
    monkeypatch.setenv("BMS_RESULTS_DIR", str(results_root))
    rec = SeqRecord(Seq("ATGCGTACGTAGCTAGCTAG" * 15), id="pTestClone", name="pTestClone", annotations={"molecule_type": "DNA", "topology": "circular"})
    rec.features = [
        SeqFeature(FeatureLocation(10, 60, strand=1), type="promoter", qualifiers={"label": ["T7 promoter"]}),
        SeqFeature(FeatureLocation(80, 220, strand=-1), type="CDS", qualifiers={"gene": ["AmpR"]}),
    ]
    SeqIO.write(rec, str(wf_out / "sample1.annotations.gbk"), "genbank")

    e_core, e_mol, e_exp, e_ngs = (_fast_engine(tmp_path / f"{n}.db") for n in ("core", "mol", "exp", "ngs"))
    try:
        for eng, base in ((e_core, CoreBase), (e_mol, MolBioBase), (e_exp, ExperimentBase), (e_ngs, MolBioNGSBase)):
            async with eng.begin() as conn:
                await conn.run_sync(base.metadata.create_all)
        SCore, SMol, SExp, SNgs = (async_sessionmaker(e, class_=AsyncSession, expire_on_commit=False) for e in (e_core, e_mol, e_exp, e_ngs))
        async with SCore() as s_core:
            s_core.add(Job(id="job-consensus-1", name="Clone QC Run", model_id="wf_clone_validation", mode="clone_validation", status="completed", output_dir="job-consensus-1", params={"ont_workflow_id": "wf_clone_validation"}))
            await s_core.commit()
        async with SExp() as s_exp, SNgs() as s_ngs:
            for agg_id, kind, parent_id, rev_id, payload in (
                ("proj-1", "workspace", None, "rev-p1", {"schema": "bms.project.v2", "name": "Plasmid Project", "project_scope": "global"}),
                ("exp-1", "experiment", "proj-1", "rev-e1", {"schema": "bms.global-experiment.v2", "name": "Exp 1"}),
                ("dom-1", "domain_experiment", "exp-1", "rev-d1", {"schema": "bms.domain-experiment.v4", "domain_kind": "ngs_molbio", "name": "NGS Domain"}),
            ):
                s_exp.add(ExperimentRevision(resource_id=rev_id, subject_id=agg_id, revision_number=1, parent_revision_id=None, schema_name=payload["schema"], schema_version="2.0", canonical_payload=json.dumps(payload), payload_sha256="a" * 64, dependency_graph_sha256="b" * 64, provenance_json="{}"))
                s_exp.add(ExperimentAggregateHead(aggregate_id=agg_id, aggregate_kind=kind, workspace_id="proj-1", parent_id=parent_id, current_revision_id=rev_id, head_generation=1, lifecycle_state="active", display_name=payload["name"]))
            s_ngs.add(MolBioNGSDomainState(global_domain_experiment_id="dom-1", project_id="proj-1", global_experiment_id="exp-1", global_domain_experiment_revision_id="rev-d1", binding_receipt_id="bind-dom-1", binding_receipt_json="{}", binding_receipt_sha256="c" * 64, current_state_revision_id=None, head_generation=0))
            await s_exp.commit()
            await s_ngs.commit()

        app = FastAPI()
        app.include_router(molbio_ops_router.router)
        def _dep(factory):
            async def _gen():
                async with factory() as s:
                    yield s
            return _gen
        for dep, fac in ((get_session, SCore), (get_molbio_session, SMol), (get_experiment_session, SExp), (get_molbio_ngs_session, SNgs)):
            app.dependency_overrides[dep] = _dep(fac)
        with TestClient(app) as client:
            r1 = client.post("/api/molbio/sequences/from-ngs-consensus", json={"job_id": "job-consensus-1", "project_id": "proj-1", "name": "pTestClone Verified", "include_plannotate_annotations": True})
            assert r1.status_code == 201, r1.text
            body = r1.json()
            assert (body["schema"], body["length"], body["is_circular"], body["feature_count"], body["features_source"], body["project_linked"]) == ("bms.molbio.ngs-consensus-save.v1", 300, True, 2, "plannotate_gbk", True)
            assert body["designer_href"].startswith("/designer?")
            r2 = client.post("/api/molbio/sequences/from-ngs-consensus", json={"job_id": "job-consensus-1", "include_plannotate_annotations": False, "topology": "linear"})
            assert r2.status_code == 201 and r2.json()["feature_count"] == 0
        async with SMol() as s_mol:
            seq = await s_mol.get(NucleotideSequence, body["sequence_id"])
            rev = await s_mol.get(MolecularRevision, body["revision_id"])
            assert seq is not None and rev is not None and {f["name"] for f in (seq.features or [])} == {"T7 promoter", "AmpR"}
        async with SExp() as s_exp, SNgs() as s_ngs, SMol() as s_mol:
            proj_seqs = await get_project_sequences_payload(s_exp, s_ngs, s_mol, project_id="proj-1")
            assert proj_seqs is not None and any(it["id"] == body["sequence_id"] for it in proj_seqs["items"])
    finally:
        for eng in (e_core, e_mol, e_exp, e_ngs):
            await eng.dispose()


@pytest.mark.asyncio
async def test_project_hub_counts_reopen_urls_and_detach_for_ngs_ont_and_alignments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from database import Base as CoreBase, Job, ProjectJobCard
    from experiment_database import get_experiment_session
    from experiment_models import (
        ExperimentAggregateHead, ExperimentAuditEvent, ExperimentBase,
        ExperimentExternalEntityReceipt, ExperimentLineageEdge, ExperimentResource, ExperimentRevision,
    )
    from molbio_models import MolBioBase
    from molbio_ngs_database import get_molbio_ngs_session
    from molbio_ngs_models import MolBioNGSBase, MolBioNGSDomainState, MolBioNGSReferenceResource, MolBioNGSSample
    from routers import projects as projects_router
    from services.project_hub import get_project_hub_payload, get_projects_summary_counts

    e_core, e_mol, e_exp, e_ngs = (_fast_engine(tmp_path / f"{n}.db") for n in ("core", "mol", "exp", "ngs"))
    try:
        for eng, base in ((e_core, CoreBase), (e_mol, MolBioBase), (e_exp, ExperimentBase), (e_ngs, MolBioNGSBase)):
            async with eng.begin() as conn:
                await conn.run_sync(base.metadata.create_all)
        SCore, SMol, SExp, SNgs = (async_sessionmaker(e, class_=AsyncSession, expire_on_commit=False) for e in (e_core, e_mol, e_exp, e_ngs))
        async with SCore() as s_core:
            s_core.add_all([
                Job(id="job-wf-clone", name="Clone Validation 1", model_id="wf_clone_validation", mode="clone", status="completed", output_dir="job-wf-clone", params={}),
                Job(id="job-ont-qc", name="FASTQ QC 1", model_id="ont_fastq_qc", mode="fastq_qc", status="completed", output_dir="job-ont-qc", params={}),
                ProjectJobCard(id="card-wf-1", project_id="proj-ngs", experiment_id="exp-ngs", card_state="staged", payload_kind="core_job", name="Clone Card", model_id="wf_clone_validation", mode="clone", native_route="/ngs", active_job_id="job-wf-clone", run_history_job_ids=["job-wf-clone"]),
            ])
            await s_core.commit()
        async with SExp() as s_exp, SNgs() as s_ngs:
            for res_id, kind in (("proj-ngs", "workspace"), ("exp-ngs", "experiment"), ("dom-ngs", "domain_experiment"), ("rcpt-qc", "external_entity_receipt"), ("rcpt-run", "external_entity_receipt"), ("rcpt-refset", "external_entity_receipt"), ("rcpt-msa", "external_entity_receipt")):
                s_exp.add(ExperimentResource(id=res_id, kind=kind, workspace_id="proj-ngs"))
            for agg_id, kind, parent_id, rev_id, payload in (
                ("proj-ngs", "workspace", None, "rev-p", {"schema": "bms.project.v2", "name": "Seq Project", "project_scope": "global"}),
                ("exp-ngs", "experiment", "proj-ngs", "rev-e", {"schema": "bms.global-experiment.v2", "name": "Seq Exp"}),
                ("dom-ngs", "domain_experiment", "exp-ngs", "rev-d", {"schema": "bms.domain-experiment.v4", "domain_kind": "ngs_molbio", "name": "NGS Domain"}),
            ):
                s_exp.add(ExperimentRevision(resource_id=rev_id, subject_id=agg_id, revision_number=1, parent_revision_id=None, schema_name=payload["schema"], schema_version="2.0", canonical_payload=json.dumps(payload), payload_sha256="a" * 64, dependency_graph_sha256="b" * 64, provenance_json="{}"))
                s_exp.add(ExperimentAggregateHead(aggregate_id=agg_id, aggregate_kind=kind, workspace_id="proj-ngs", parent_id=parent_id, current_revision_id=rev_id, head_generation=1, lifecycle_state="active", display_name=payload["name"]))
            s_exp.add_all([
                ExperimentExternalEntityReceipt(id="rcpt-qc", workspace_id="proj-ngs", resource_id="rcpt-qc", store_id="core", entity_kind="sequence_qc_job", entity_id="job-ont-qc", generation_or_revision="1", content_digest="1" * 64, availability="available", verification_authority="test", acknowledgement_json=json.dumps({"reopen_uri": "/ngs?job_id=job-ont-qc", "job_name": "FASTQ QC 1"})),
                ExperimentExternalEntityReceipt(id="rcpt-run", workspace_id="proj-ngs", resource_id="rcpt-run", store_id="core", entity_kind="ont_instrument_run", entity_id="run-mk1d-1", generation_or_revision="1", content_digest="2" * 64, availability="available", verification_authority="test", acknowledgement_json=json.dumps({"reopen_uri": "/ngs?run_id=run-mk1d-1", "name": "Mk1D Run 1"})),
                ExperimentExternalEntityReceipt(id="rcpt-refset", workspace_id="proj-ngs", resource_id="rcpt-refset", store_id="core", entity_kind="ngs_reference_set", entity_id="refset-1", generation_or_revision="1", content_digest="3" * 64, availability="available", verification_authority="test", acknowledgement_json=json.dumps({"reopen_uri": "/ngs?reference_set_id=refset-1&source_job_id=job-ont-qc", "name": "Pooled Refset"})),
                ExperimentExternalEntityReceipt(id="rcpt-msa", workspace_id="proj-ngs", resource_id="rcpt-msa", store_id="family_msa", entity_kind="family_msa_import", entity_id="msa-1", generation_or_revision="1", content_digest="4" * 64, availability="available", verification_authority="test", acknowledgement_json=json.dumps({"title": "Plasmid MSA", "engine": "mafft"})),
                ExperimentLineageEdge(id="edge-qc", workspace_id="proj-ngs", source_resource_id="dom-ngs", target_resource_id="rcpt-qc", edge_mode="attached", edge_key="k-qc"),
                ExperimentAuditEvent(id="evt-owner-ngs", workspace_id="proj-ngs", resource_id="proj-ngs", event_type="workspace_owner_bound", generation=1, payload_json=json.dumps({"principal_id": "local-application-operator"})),
            ])
            s_ngs.add(MolBioNGSDomainState(global_domain_experiment_id="dom-ngs", project_id="proj-ngs", global_experiment_id="exp-ngs", global_domain_experiment_revision_id="rev-d", current_state_revision_id=None, head_generation=0))
            s_ngs.add(MolBioNGSSample(id="samp-1", global_domain_experiment_id="dom-ngs", current_revision_id=None, head_generation=1))
            s_ngs.add(MolBioNGSReferenceResource(id="ref-1", global_domain_experiment_id="dom-ngs", name="pUC19 Ref", current_revision_id=None, head_generation=1))
            await s_exp.commit()
            await s_ngs.commit()

        async with SExp() as s_exp, SCore() as s_core, SNgs() as s_ngs, SMol() as s_mol:
            counts = await get_projects_summary_counts(s_exp, s_ngs, s_mol, ["proj-ngs"], core_session=s_core)
            assert counts["proj-ngs"]["in_silico"] == 0 and counts["proj-ngs"]["ngs_ont_and_alignments"] == 7
            hub = await get_project_hub_payload(None, s_exp, s_core, s_ngs, s_mol, project_id="proj-ngs")
            assert hub is not None and hub["sections"]["in_silico"] == []
            by_id = {item["id"]: item for item in hub["sections"]["ngs_ont_and_alignments"]}
            assert by_id["job-wf-clone"]["open_href"] == "/ngs?section=analyses&job_id=job-wf-clone"
            assert by_id["job-ont-qc"]["open_href"] == "/ngs?section=analyses&job_id=job-ont-qc"
            assert by_id["run-mk1d-1"]["open_href"] == "/ngs?section=instrument&run_id=run-mk1d-1"
            assert by_id["refset-1"]["open_href"] == "/ngs?reference_set_id=refset-1&source_job_id=job-ont-qc"
            assert "section=analyses" in by_id["samp-1"]["open_href"] and "section=analyses" in by_id["ref-1"]["open_href"]

        app = FastAPI()
        app.include_router(projects_router.router)
        def _dep(factory):
            async def _gen():
                async with factory() as s:
                    yield s
            return _gen
        for dep, fac in ((get_experiment_session, SExp), (projects_router.get_core_session, SCore), (get_molbio_ngs_session, SNgs)):
            app.dependency_overrides[dep] = _dep(fac)
        monkeypatch.setenv("BMS_CM_TRUSTED_PROXY_SECRET", "test-proxy-secret")
        auth_headers = {"X-BMS-CM-Proxy-Secret": "test-proxy-secret"}
        with TestClient(app, client=("127.0.0.1", 40000)) as client:
            assert client.post("/api/projects/proj-ngs/detach", json={"target_id": "job-ont-qc", "kind": "ngs_job"}).status_code == 401
            for target_id, item in by_id.items():
                d = item["detach"]
                r = client.post("/api/projects/proj-ngs/detach", headers=auth_headers, json={"target_id": d["target_id"], "kind": d["kind"], "receipt_id": d["receipt_id"], "domain_experiment_id": d["domain_experiment_id"] or None, "experiment_id": d["experiment_id"]})
                assert r.status_code == 200 and r.json()["detached"] is True, (target_id, r.text)
        async with SExp() as s_exp, SCore() as s_core, SNgs() as s_ngs, SMol() as s_mol:
            hub_after = await get_project_hub_payload(None, s_exp, s_core, s_ngs, s_mol, project_id="proj-ngs")
            assert hub_after is not None and hub_after["sections"]["ngs_ont_and_alignments"] == []
            assert await s_core.get(Job, "job-wf-clone") is not None and await s_core.get(Job, "job-ont-qc") is not None
    finally:
        for eng in (e_core, e_mol, e_exp, e_ngs):
            await eng.dispose()
