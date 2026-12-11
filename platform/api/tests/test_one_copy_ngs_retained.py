"""Consolidated one-copy NGS byte custody, inode sharing, HTTP descriptor lifetime, SCM_RIGHTS pair, and snapshot contracts."""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from starlette.requests import Request

import paths
from database import NgsComparisonPanelReceipt
from routers import ngs_alignment_sessions as routes
from services import (
    molbio_ngs_receipts as receipts,
    molbio_ngs_references as refs,
    nextflow,
    ngs_alignment_sessions as reader,
    ngs_comparison_panels as panels,
    ont_raw_signal as raw,
    ont_submission_trust as custody,
)

REPO = Path(__file__).resolve().parents[3]


def test_reference_custody_retained_reader_and_comparison_panel_inodes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    managed, inputs = tmp_path / "references", tmp_path / "inputs"
    managed.mkdir()
    inputs.mkdir()
    for mod in (refs, paths):
        monkeypatch.setattr(mod, "get_molbio_ngs_reference_root", lambda: managed)
        monkeypatch.setattr(mod, "get_inputs_dir", lambda: inputs)
    payload = b">ref\nACGT\n"
    digest = hashlib.sha256(payload).hexdigest()
    refs._write_managed_bytes("revision/reference.fasta", payload)
    source = managed / "revision/reference.fasta"
    launches = [refs._snapshot_managed_reference(source, expected_sha256=digest, expected_size_bytes=len(payload))[0] for _ in range(3)]
    assert len({p.stat().st_ino for p in [source, *launches]}) == 1 and not (source.stat().st_mode & 0o222)
    launches[0].unlink()
    assert launches[1].read_bytes() == payload

    # Legacy writable reference gets private copy; readonly upload outside custody is not borrowed
    legacy = managed / "legacy.fasta"
    legacy.write_bytes(payload)
    snap, _, _ = refs._snapshot_managed_reference(legacy, expected_sha256=digest, expected_size_bytes=len(payload))
    assert snap.stat().st_ino != legacy.stat().st_ino
    upload = tmp_path / "upload.bam"
    upload.write_bytes(b"tiny")
    upload.chmod(0o400)
    assert reader._borrow_retained_artifact(upload, 4, hashlib.sha256(b"tiny").hexdigest()) is None

    # Retained reader borrows descriptor without snapshot allocation (including oversized & /proc/self/fd) and refuses digest mismatch
    monkeypatch.setattr(reader, "SNAPSHOT_CACHE_MAX_BYTES", 1)
    monkeypatch.setattr(reader, "_reserve_snapshot", lambda *_a, **_k: pytest.fail("allocated snapshot"))
    monkeypatch.setattr(reader, "_uncached_artifact_snapshot", lambda *_a, **_k: pytest.fail("allocated snapshot"))
    with reader.open_verified_artifact_snapshot(source, expected_size=len(payload), expected_sha256=digest, retained=True) as fh:
        assert os.fstat(fh.fileno()).st_ino == source.stat().st_ino and fh.read() == payload
    with pytest.raises(reader.AlignmentSessionError, match="digest mismatch"):
        reader.open_verified_artifact_snapshot(source, expected_size=len(payload), expected_sha256="0" * 64, retained=True)

    # Comparison launch shares receipt-bound FASTA leaves
    monkeypatch.setattr(panels, "get_inputs_dir", lambda: tmp_path / "panel_in")
    expected_fa = tmp_path / "panel_in" / "receipt" / "expected_reference.fasta"
    receipts._atomic_write(expected_fa, b">expected\nACGT\n")
    panel_dir = tmp_path / "panel_in" / "approved_panel"
    panel_dir.mkdir()
    host_fa = panel_dir / "host.fasta"
    host_fa.write_bytes(b">host\nTGCA\n")
    host_fa.chmod(0o400)
    manifest = panel_dir / "manifest.json"
    manifest.write_text(json.dumps({"schema": panels.PANEL_SCHEMA, "status": "APPROVED", "panel_id": "panel", "version": 1, "entries": [{"id": "host", "label": "Host", "role": "host", "fasta_filename": host_fa.name, "fasta_sha256": hashlib.sha256(host_fa.read_bytes()).hexdigest()}]}))
    rcpt = NgsComparisonPanelReceipt(panel_id="panel", panel_version=1, panel_snapshot_path=str(manifest), panel_snapshot_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest())
    launch = panels.materialize_comparison_launch(expected_fasta=str(expected_fa), expected_sha256=hashlib.sha256(expected_fa.read_bytes()).hexdigest(), panel_receipt=rcpt)
    assert Path(launch["reference_fasta"]).stat().st_ino == expected_fa.stat().st_ino
    assert (Path(launch["input_root"]) / host_fa.name).stat().st_ino == host_fa.stat().st_ino


@pytest.mark.asyncio
async def test_http_retained_range_and_disconnect_closes_borrow(tmp_path: Path) -> None:
    for writable in (False, True):
        src = tmp_path / f"aligned_{writable}.bam"
        body = b"0123456789"
        src.write_bytes(body)
        src.chmod(0o644 if writable else 0o444)
        meta = dict(kind="alignment", size_bytes=len(body), sha256=hashlib.sha256(body).hexdigest(), mime_type="application/octet-stream")
        resp = await routes._serve_artifact(src, meta, Request(dict(type="http", method="GET", path="/artifact", headers=[(b"range", b"bytes=2-5")])), job_id="job")
        assert resp.status_code == 206 and isinstance(resp, routes._ArtifactStreamingResponse)
        snap = resp._snapshot
        assert (os.fstat(snap.fileno()).st_ino == src.stat().st_ino) is (not writable)
        src.unlink()
        assert b"".join([bytes(c) async for c in resp.body_iterator]) == b"2345" and snap.closed

    big = tmp_path / "big.bam"
    big.write_bytes(b"A" * (1024 * 1024 + 1))
    big.chmod(0o444)
    meta = dict(kind="alignment", size_bytes=big.stat().st_size, sha256=hashlib.sha256(big.read_bytes()).hexdigest(), mime_type="application/octet-stream")
    scope = dict(type="http", method="GET", path="/artifact", headers=[], asgi={"spec_version": "2.4"})
    resp = await routes._serve_artifact(big, meta, Request(scope), job_id="job")
    async def _recv(): return {"type": "http.disconnect"}
    async def _send(_m): raise asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await resp(scope, _recv, _send)
    assert resp._snapshot.closed


def test_external_blow5_pair_retention_is_idempotent_and_isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(raw.BLOW5_STAGING_ROOT_ENV, str(tmp_path / "staging"))
    src, idx = tmp_path / "upload.blow5", tmp_path / "upload.blow5.idx"
    src.write_bytes(b"transport-body")
    idx.write_bytes(b"transport-index")
    arts = [raw._file_artifact(src, "body", kind="blow5"), raw._file_artifact(idx, "index", kind="blow5_index")]
    first = raw._retain_external_indexed_pair(arts, run_id="run", observed_generation=1)
    assert first == raw._retain_external_indexed_pair(arts, run_id="run", observed_generation=1)
    assert Path(first[0]["path"]).stat().st_ino != src.stat().st_ino and first[1]["path"] == first[0]["path"] + ".idx"
    src.write_bytes(b"replaced")
    idx.unlink()
    assert Path(first[0]["path"]).read_bytes() == b"transport-body" and not (Path(first[0]["path"]).stat().st_mode & 0o222)
    assert Path(first[1]["path"]).read_bytes() == b"transport-index"


def test_snapshot_shell_move_bam_construct_bundle_and_binding_authority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert "dorado_input_binding_json" in custody.ONT_SERVER_CONTROLLED_RUNTIME_PARAMS
    fastq = tmp_path / "input.fastq"
    fastq.write_text("@r\nACGT\n+\nIIII\n")
    monkeypatch.setattr(custody, "dorado_preflight_parameters", lambda _p: pytest.fail("must not probe models for fastq"))
    inv = nextflow.compile_nextflow_invocation("nanopore", "fastq_qc", {"ont_input_mode": "fastq", "fastq_path": str(fastq), "pod5_dir": str(tmp_path / "inactive"), "dorado_input_binding_json": "FORGED"}, str(tmp_path / "out"), job_id="fixture")
    assert "dorado_input_binding_json" not in inv.native_parameters

    for retained, readonly, shared in ((True, True, True), (False, True, False), (True, False, False)):
        src = tmp_path / f"s_{retained}_{readonly}.bam"
        src.write_bytes(b"byte transport")
        src.chmod(0o400 if readonly else 0o600)
        tgt = tmp_path / f"t_{retained}_{readonly}.bam"
        subprocess.run(["bash", "-euc", 'source "$1"; ngs_input_snapshot "$2" "$3" "$4"', "test", str(REPO / "scripts/ngs_input_snapshot.sh"), str(src), str(tgt), str(retained).lower()], check=True)
        assert (src.stat().st_ino == tgt.stat().st_ino) is shared and tgt.read_bytes() == b"byte transport"

    monkeypatch.setattr(custody, "get_inputs_dir", lambda: tmp_path / "mv_in")
    mv = tmp_path / "filtered_moves.bam"
    mv.write_bytes(b"move bytes")
    mv.chmod(0o400)
    args: dict[str, Any] = dict(source_root=tmp_path, family="ont_external_move_launch_snapshots", authority_id="rcpt", source_retained=True, expected_sha256=hashlib.sha256(b"move bytes").hexdigest(), expected_size_bytes=10, suffix=".bam")
    p1, p2 = custody.publish_immutable_launch_snapshot(mv, **args), custody.publish_immutable_launch_snapshot(mv, **args)
    assert p1 != p2 and p1.stat().st_ino == p2.stat().st_ino == mv.stat().st_ino
    custody.discard_unclaimed_launch_snapshot(p1, snapshot_root=tmp_path / "mv_in", expected_sha256=args["expected_sha256"], expected_size_bytes=10)
    mv.unlink()
    assert p2.read_bytes() == b"move bytes"

    spec = importlib.util.spec_from_file_location("ngs_construct_bundle", REPO / "scripts/build_construct_verification_input.py")
    assert spec is not None and spec.loader is not None
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    fa, fq = tmp_path / "cons.fa", tmp_path / "reads.fq"
    fa.write_bytes(b">ref\nACGT\n")
    fq.write_bytes(b"@r\nACGT\n+\nIIII\n")
    fa.chmod(0o400)
    fq.chmod(0o400)
    out = tmp_path / "cv_out"
    assert builder.main(["--reference-fasta", str(fa), "--source-reads", str(fq), "--consensus-fasta", str(fa), "--consensus-method", "samtools_consensus", "--out-dir", str(out), "--retained-source-reads", "--retained-consensus"]) == 0
    assert (out / "source_reads.fastq").stat().st_ino == fq.stat().st_ino and (out / "observed_consensus.fasta").stat().st_ino == fa.stat().st_ino
