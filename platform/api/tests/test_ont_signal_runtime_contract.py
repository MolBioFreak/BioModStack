"""Math, coordinate, CIGAR N/=/X, calibration, partial BLOW5 overlap, CSP, and SQLite CAS lease tests for ont_signal_runtime."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import Column, DateTime, String, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import declarative_base

for _opt in ("pysam", "pyslow5"):
    try:
        __import__(_opt)
    except ImportError:
        _stub = types.ModuleType(_opt)
        _stub.Open = None  # type: ignore[attr-defined]
        _stub.TabixFile = None  # type: ignore[attr-defined]
        sys.modules[_opt] = _stub

from services import ont_signal_worker as worker_module
from services.ont_signal_worker import OntSignalWorker

RUNTIME_PATH = Path(__file__).parents[3] / "scripts" / "ont_signal_runtime.py"
_SPEC = importlib.util.spec_from_file_location("ont_signal_runtime_contract", RUNTIME_PATH)
assert _SPEC is not None and _SPEC.loader is not None
runtime = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(runtime)

FenceBase = declarative_base()


class FenceRow(FenceBase):
    __tablename__ = "ont_signal_fence_test_rows"
    id = Column(String, primary_key=True)
    state = Column(String, nullable=False)
    reason_code = Column(String, nullable=False)
    claim_token = Column(String, nullable=True)
    lease_expires_at = Column(DateTime, nullable=True)
    cancel_requested_at = Column(DateTime, nullable=True)
    failure_code = Column(String, nullable=True)
    failure_message = Column(String, nullable=True)
    updated_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)


def test_profile_base_shift_and_kmer_render_arg_bounds() -> None:
    with pytest.raises(RuntimeError, match="profile-sourced base shift"):
        worker_module._effective_base_shift({"base_shift_source": "profile", "base_shift_value": 0})
    assert worker_module._effective_base_shift({
        "base_shift_source": "profile", "base_shift_value": 0,
        "base_shift_profile_id": "mp-1", "base_shift_profile_sha256": "a" * 64, "base_shift_effective_value": 7,
    }) == 7
    assert worker_module._effective_base_shift({"base_shift_source": "explicit", "base_shift_value": -3}) == -3
    assert worker_module._mapping_profile_render_args(SimpleNamespace(kmer_length=2)) == ["--kmer-length", "2"]
    with pytest.raises(RuntimeError, match="k-mer length"):
        worker_module._mapping_profile_render_args(SimpleNamespace(kmer_length=0))


def test_move_evidence_validation_partial_stride_and_malformed_tags() -> None:
    rec = SimpleNamespace(query_name="read-1", query_sequence="ACGT", get_tags=lambda: [("mv", [6, 1, 1, 1, 1]), ("ts", 3), ("ns", 28)])
    assert runtime.validate_move_record(rec, raw_signal_samples=28, molecule_type="dna", basecall_model_id="dna_r10.4.1_e8.2_400bps_sup@v4.3.0") == {
        "stride": 6, "move_count": 4, "final_block_remainder": 1, "trailing_unstrided_samples": 0,
    }
    trailing = SimpleNamespace(query_name="read-1", query_sequence="ACGT", get_tags=lambda: [("mv", [6, 1, 1, 1, 1]), ("ts", 3), ("ns", 27)])
    assert runtime.validate_move_record(trailing, raw_signal_samples=32, molecule_type="dna", basecall_model_id="dna_r10.4.1_e8.2_400bps_fast@v5.2.0")["trailing_unstrided_samples"] == 5
    with pytest.raises(ValueError, match="raw-signal sample length"):
        runtime.validate_move_record(trailing, raw_signal_samples=33, molecule_type="dna", basecall_model_id="dna_r10.4.1_e8.2_400bps_fast@v5.2.0")
    with pytest.raises(ValueError, match="model/molecule"):
        runtime.validate_move_record(rec, raw_signal_samples=28, molecule_type="rna", basecall_model_id="dna_r10.4.1_e8.2_400bps_sup@v4.3.0")
    for moves, seq, ns, raw_n, msg in (
        ([6, 1, 0, 1], "ACGT", 22, 22, "query sequence"),
        ([6, 1, 2, 1, 0], "ACGT", 28, 28, "legal 0/1"),
        ([0, 1, 1, 1, 1], "ACGT", 4, 4, "stride"),
        ([6, 1, 1, 1, 1], "ACGT", 29, 28, "raw-signal sample length"),
    ):
        bad = SimpleNamespace(query_name="r1", query_sequence=seq, get_tags=lambda m=moves, n=ns: [("mv", m), ("ts", 3), ("ns", n)])
        with pytest.raises(ValueError, match=msg):
            runtime.validate_move_record(bad, raw_signal_samples=raw_n, molecule_type="dna", basecall_model_id="dna_r10.4.1_e8.2_400bps_sup@v4.3.0")


def test_chemistry_kmer_calibration_rna_model_matching_and_rg_provenance(tmp_path: Path) -> None:
    assert runtime.basecall_model_matches_molecule("rna002_70bps_hac@v3", "rna") is True
    assert runtime.basecall_model_matches_molecule("rna004_130bps_sup@v5.0.0", "rna") is True
    assert runtime.basecall_model_matches_molecule("dna_r10.4.1_e8.2_400bps_sup@v4.3.0", "rna") is False
    assert runtime.kmer_length_for_chemistry("dna_r9.4.1_e8_sup@v3.6", "dna") == 6
    assert runtime.kmer_length_for_chemistry("rna002_70bps_hac@v3", "rna") == 5
    assert runtime.kmer_length_for_chemistry("dna_r10.4.1_e8.2_400bps_sup@v4.3.0", "dna") == 9
    assert runtime.kmer_length_for_chemistry("rna004_130bps_sup@v5.0.0", "rna") == 9

    rna_cmd = runtime.calculate_offsets_command(Path("b.paf"), Path("s.fa"), Path("s.blow5"), 100, "rna", kmer_length=5)
    dna_cmd = runtime.calculate_offsets_command(Path("b.paf"), Path("s.fa"), Path("s.blow5"), 100, "dna", kmer_length=6)
    assert rna_cmd[-1] == "--rna" and rna_cmd[rna_cmd.index("-k") + 1] == "5"
    assert "--rna" not in dna_cmd and dna_cmd[dna_cmd.index("-k") + 1] == "6"

    kmer_len, move_offset, evidence = runtime._parse_calculate_offsets_output(
        "sig_move_offset=0 base_offset=0 median=10.5\nsig_move_offset=1 base_offset=0 median=4.2\nrecommended kmer_length:5 recommended sig_move_offset:1\n",
        candidate_kmer=5, selected_count=10,
    )
    assert (kmer_len, move_offset) == (5, 1) and any(e["selected"] and e["candidate_signal_move_offset"] == 1 for e in evidence)

    reads = [f"read-{i}" for i in range(7)]
    assert runtime.select_calibration_reads(list(reversed(reads)), 100) == runtime.select_calibration_reads(reads, 100)
    with pytest.raises(ValueError, match="nothing to calibrate on"):
        runtime.select_calibration_reads([], 100)

    # @RG exhaustive provenance
    model = "dna_r10.4.1_e8.2_400bps_sup@v4.3.0"
    mid, by_rg = runtime.models_from_header({"RG": [{"ID": "rg-1", "DS": f"basecall_model={model}"}, {"ID": "rg-2", "PM": f"model={model}"}]})
    assert mid == model and by_rg == {"rg-1": model, "rg-2": model}
    with pytest.raises(ValueError, match="@RG"):
        runtime.models_from_header({"RG": [{"ID": "rg-1", "DS": f"basecall_model={model}"}, {"ID": "rg-2", "DS": "basecall_model=dna_other@v1"}]})

    # Calibration FASTA index cleanup rejects symlinks
    fa = tmp_path / "s.fa"
    fa.write_text(">r\nACGT\n", encoding="utf-8")
    outside = tmp_path / "out.fai"
    outside.write_text("keep", encoding="utf-8")
    (tmp_path / "s.fa.fai").symlink_to(outside)
    with pytest.raises(ValueError, match="unsafe calibration FASTA index"):
        runtime.remove_calibration_fasta_index(fa)
    assert outside.read_text(encoding="utf-8") == "keep"


def test_realign_paf_validator_and_cmd_realign_accepts_eqx_and_spliced_rna_cigars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paf = tmp_path / "realign.paf"
    paf.write_text("read-1\t12\t0\t12\t-\tchr1\t2\t10\t12\t2\t2\t255\tss:Z:6,6,\n", encoding="utf-8")
    auth = {"read-1": {"contig": "chr1", "strand": "-", "reference_start": 10, "reference_end": 12, "reference_span": 2, "cigar": [[0, 2]]}}
    runtime.validate_paf(paf, (b"ss:Z:",), {"read-1"}, molecule_type="dna", paf_kind="realign", reference_lengths={"chr1": 100}, alignment_authority=auth)
    auth["read-1"]["strand"] = "+"
    with pytest.raises(ValueError, match="strand|alignment"):
        runtime.validate_paf(paf, (b"ss:Z:",), {"read-1"}, molecule_type="dna", paf_kind="realign", reference_lengths={"chr1": 100}, alignment_authority=auth)

    # Descending RNA PAF with spliced intron N + EQX CIGAR (7='=', 3='N', 8='X')
    for name in ("original.bam", "filtered.bam", "alignment.bam", "alignment.bam.bai"):
        (tmp_path / name).write_bytes(name.encode())
    (tmp_path / "inventory.txt").write_text("read-1\n", encoding="utf-8")
    (tmp_path / "reference.fasta").write_text(">chr1\n" + "ACGT" * 25 + "\n", encoding="utf-8")
    reform = tmp_path / "reform.paf"
    reform.write_text("read-1\t12\t0\t12\t+\tread-1\t2\t2\t0\t2\t2\t255\tss:Z:6,6,\n", encoding="utf-8")
    output = tmp_path / "realign.paf"
    rec = SimpleNamespace(
        is_unmapped=False, is_secondary=False, is_supplementary=False, has_tag=lambda _t: False,
        query_name="read-1", reference_name="chr1", reference_start=10, reference_end=22,
        cigartuples=[(7, 1), (3, 10), (8, 1)], is_reverse=False,
    )
    class _Align:
        header = SimpleNamespace(to_dict=lambda: {"SQ": [{"SN": "chr1", "LN": 100}]})
        def __enter__(self): return self
        def __exit__(self, *_e): return False
        def fetch(self, until_eof=True): return iter([rec])

    def _fake_run(cmd):
        if cmd[:2] == ["squigualiser", "realign"]:
            output.write_text("read-1\t12\t0\t12\t+\tchr1\t100\t22\t10\t2\t12\t255\tss:Z:6,10D6,\n", encoding="utf-8")
        elif cmd[0] == "bgzip":
            output.rename(f"{output}.gz")
        elif cmd[0] == "tabix":
            Path(f"{output}.gz.tbi").write_bytes(b"idx")
        return {"argv": cmd, "stdout_tail": ""}

    monkeypatch.setattr(runtime, "pysam", SimpleNamespace(AlignmentFile=lambda *_a, **_k: _Align()))
    monkeypatch.setattr(runtime, "run", _fake_run)
    monkeypatch.setattr(runtime, "raw_parent_hashes", lambda _p: [])
    report = tmp_path / "validation.json"
    runtime.cmd_realign(SimpleNamespace(
        inventory=tmp_path / "inventory.txt", filtered_bam=tmp_path / "filtered.bam", original_bam=tmp_path / "original.bam",
        blow5=[], kmer_length=5, signal_move_offset=0, reform_paf=reform, molecule_type="rna",
        reference_fasta=tmp_path / "reference.fasta", alignment_bam=tmp_path / "alignment.bam",
        alignment_index=tmp_path / "alignment.bam.bai", output=output, report=report,
    ))
    written = json.loads(report.read_text(encoding="utf-8"))
    assert written["spliced_read_count"] == 1 and written["eqx_cigar_read_count"] == 1
    assert written["parent_sha256s"]["parent_reform_sha256"] == hashlib.sha256(reform.read_bytes()).hexdigest()


def test_cmd_validate_moves_skips_secondary_supplementary_and_allows_partial_blow5_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pysam

    bam = tmp_path / "moves.bam"
    header = {"HD": {"VN": "1.6"}, "SQ": [{"SN": "chr1", "LN": 1000}], "RG": [{"ID": "rg1", "DS": "runid=r basecall_model=rna004_130bps_sup@v5.0.0"}]}
    with pysam.AlignmentFile(str(bam), "wb", header=header) as out:
        for qname, flag, ref_start, with_moves in (
            ("read-1", 16, 10, True), ("read-1", 256, 50, False), ("read-1", 2048, 100, False), ("read-missing", 4, -1, True),
        ):
            seg = pysam.AlignedSegment(out.header)
            seg.query_name = qname
            seg.flag = flag
            if flag != 4:
                seg.reference_id = 0
                seg.reference_start = ref_start
                seg.cigarstring = "5M"
            seg.query_sequence = "ACGTT"
            if with_moves:
                seg.query_qualities = pysam.qualitystring_to_array("IIIII")
                seg.set_tag("RG", "rg1")
                seg.set_tag("mv", [5, 1, 1, 1, 1, 1])
                seg.set_tag("ts", 0)
                seg.set_tag("ns", 25)
            out.write(seg)
    blow5 = tmp_path / "raw.blow5"
    blow5.write_bytes(b"fake-blow5")
    Path(f"{blow5}.idx").write_bytes(b"fake-idx")

    class _FakeSlow5:
        def __init__(self, *_a, **_k): pass
        def get_read_ids(self): return (["read-1"], 1)
        def get_read(self, rid, aux="all", pA=False): return {"len_raw_signal": 25, "signal": [0] * 25}
        def close(self): pass

    monkeypatch.setattr(runtime.pyslow5, "Open", _FakeSlow5)
    rep = tmp_path / "validation.json"
    inv = tmp_path / "inventory.txt"
    runtime.cmd_validate_moves(SimpleNamespace(bam=bam, blow5=[blow5], molecule_type="rna", filtered_bam=tmp_path / "filtered.bam", inventory=inv, report=rep))
    data = json.loads(rep.read_text(encoding="utf-8"))
    assert data["included_read_count"] == 1 and data["excluded_bam_only_read_count"] == 1
    assert data["skipped_secondary_count"] == 1 and data["skipped_supplementary_count"] == 1
    assert data["basecall_model_id"] == "rna004_130bps_sup@v5.0.0" and inv.read_text().splitlines() == ["read-1"]


def test_safe_render_artifacts_injects_opaque_sandbox_csp_meta(tmp_path: Path) -> None:
    out_dir = tmp_path / "render"
    out_dir.mkdir()
    html_path = out_dir / "plot.html"
    html_path.write_text("<!DOCTYPE html><html><head><title>x</title></head><body>Bokeh</body></html>", encoding="utf-8")
    manifest = runtime.safe_render_artifacts(out_dir, out_dir / "render_manifest.json", {"mode": "read"})
    assert len(manifest["artifacts"]) == 1
    rendered = html_path.read_text(encoding="utf-8")
    assert "Content-Security-Policy" in rendered and "'unsafe-eval'" in rendered


@pytest.mark.asyncio
async def test_two_session_sqlite_cas_lease_recovery_and_cancel_fencing(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'cas-fence.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(FenceBase.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(UTC).replace(tzinfo=None)
    obs_exp, ren_exp = now - timedelta(minutes=1), now + timedelta(minutes=5)
    async with factory() as session:
        session.add_all([
            FenceRow(id="job-cas", state="running", reason_code="worker_claimed", claim_token="claim-0", lease_expires_at=obs_exp),
            FenceRow(id="job-late-cancel", state="running", reason_code="cancellation_requested", claim_token="claim-1", lease_expires_at=ren_exp, cancel_requested_at=now),
            FenceRow(id="job-exp-cancel", state="running", reason_code="cancellation_requested", claim_token="claim-2", lease_expires_at=obs_exp, cancel_requested_at=now - timedelta(minutes=2)),
        ])
        await session.commit()

    raced = False

    class _RacingSession(AsyncSession):
        async def execute(self, statement: Any, *args: Any, **kwargs: Any):
            nonlocal raced
            res = await super().execute(statement, *args, **kwargs)
            if not raced and getattr(statement, "is_select", False):
                raced = True
                async with factory() as comp:
                    await comp.execute(
                        update(FenceRow).where(FenceRow.id == "job-cas", FenceRow.lease_expires_at == obs_exp).values(lease_expires_at=ren_exp)
                    )
                    await comp.commit()
            return res

    racing_factory = async_sessionmaker(engine, class_=_RacingSession, expire_on_commit=False)
    worker = OntSignalWorker(racing_factory, racing_factory)
    await worker._recover_expired_table(FenceRow, "state", now)
    await worker._fail(FenceRow, "state", "job-late-cancel", "claim-1", RuntimeError("late failure"))

    async with factory() as session:
        cas_row = await session.get(FenceRow, "job-cas")
        late_row = await session.get(FenceRow, "job-late-cancel")
        exp_row = await session.get(FenceRow, "job-exp-cancel")
        assert cas_row.state == "running" and cas_row.lease_expires_at == ren_exp
        assert late_row.state == "cancelled" and late_row.failure_code is None and late_row.completed_at is not None
        assert exp_row.state == "cancelled" and exp_row.reason_code == "cancelled_after_expired_lease" and exp_row.completed_at == now
    await engine.dispose()
