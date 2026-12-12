"""Consolidated raw-signal math, streaming metrics, minmax envelope, hash cache, SLOW5IDX, lookup CAS, and restore-lock tests."""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

pytestmark = [
    pytest.mark.filterwarnings("ignore:Call to deprecated function.*:DeprecationWarning"),
    pytest.mark.filterwarnings("ignore:datetime.datetime.utcnow.*:DeprecationWarning"),
]

ROOT = Path(__file__).resolve().parents[3]
for _p in (ROOT / "platform" / "api", ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from database import (
    Base, OntInstrumentRun, OntRawSignalDerivationJob, OntRawSignalLookup, OntRawSignalRepresentation, _canonical_sqlite_json,
)
from lib.ont_runtime_common import downsample_minmax_envelope
from migrations.seal_ont_external_source_identity import migrate as seal_external_source_identity
from services import ont_pod5_restore, ont_raw_signal, ont_signal_container


def _load_script(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _index_bytes(read_ids: list[str]) -> bytes:
    body = b"".join(len(r).to_bytes(2, "little") + r.encode() + bytes(16) for r in read_ids)
    return b"SLOW5IDX" + bytes(56) + body + b"XDI5WOLS"


@pytest.fixture(scope="module")
def _raw_template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from sqlalchemy import event
    db_path = tmp_path_factory.mktemp("ont_raw_tpl") / "template.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}", json_serializer=_canonical_sqlite_json)
    @event.listens_for(engine.sync_engine, "connect")
    def _fast(dbapi_conn, _rec): dbapi_conn.execute("PRAGMA synchronous=OFF")
    async def _build():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await engine.dispose()
    asyncio.run(_build())
    return db_path


@pytest.fixture()
def raw_factory(_raw_template_db: Path, tmp_path: Path):
    db_path = tmp_path / "raw.db"
    shutil.copy2(_raw_template_db, db_path)
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}", json_serializer=_canonical_sqlite_json)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    asyncio.run(engine.dispose())


def test_raw_read_metric_formulas_streaming_writer_canonical_fingerprint_and_minmax_envelope(tmp_path: Path) -> None:
    validator = _load_script("ont_raw_signal_validate_test", "ont_raw_signal_validate.py")
    row = validator.raw_read_metric_row({
        "read_id": "read-1", "signal": np.asarray([0, 1, 2], dtype=np.int16),
        "len_raw_signal": 3, "digitisation": 4, "offset": -1.0, "range": 4.0,
        "sampling_rate": 4, "channel_number": 7, "start_mux": 2, "start_time": 8,
        "num_minknow_events": 6,
    })
    assert row["sample_count"] == 3 and row["duration_seconds"] == pytest.approx(0.75)
    assert row["acquisition_start_seconds"] == pytest.approx(2.0) and row["minknow_event_rate_per_second"] == pytest.approx(8.0)
    assert row["current_mean_pa"] == pytest.approx(0.0) and row["current_median_pa"] == pytest.approx(0.0)
    assert row["current_stddev_pa"] == pytest.approx(np.sqrt(2 / 3)) and row["current_mad_pa"] == pytest.approx(1.0)
    assert row["current_min_pa"] == pytest.approx(-1.0) and row["current_max_pa"] == pytest.approx(1.0)
    assert not {"drift", "robust_tail_fraction", "adc_rail_occupancy"}.intersection(row)

    sparse = validator.raw_read_metric_row({"read_id": "r2", "signal": np.asarray([0, 1], dtype=np.int16), "len_raw_signal": 2, "digitisation": 2, "offset": 0.0, "range": 2.0, "sampling_rate": 4})
    assert sparse["channel_number"] is None and sparse["minknow_event_rate_per_second"] is None

    # Streaming metrics writer has no in-memory cap
    assert not hasattr(validator, "RAW_READ_METRIC_MAX_ROWS")
    out = tmp_path / "streamed.jsonl"
    with validator._StreamingMetricsWriter(out) as writer:
        for idx in range(250):
            writer.write_row({"read_id": f"r-{idx}", "sample_count": idx + 1})
        receipt = writer.finalize()
    assert receipt is not None and receipt["row_count"] == 250 and receipt["sha256"] == _sha256(out)

    # Canonical run_info fingerprint ignores repr()
    class _InfoA:
        acquisition_id, sample_rate = "acq-1", 5000
        context_tags, tracking_id = {"b": "2", "a": "1"}, {"protocol_run_id": "p1"}
        def __repr__(self): return "InfoA<v1>"
    class _InfoB:
        acquisition_id, sample_rate = "acq-1", 5000
        context_tags, tracking_id = {"a": "1", "b": "2"}, {"protocol_run_id": "p1"}
        def __repr__(self): return "InfoB<v2>"
    assert validator._run_info_fingerprint(_InfoA()) == validator._run_info_fingerprint(_InfoB())
    assert validator.PARTITION_CONTRACT == "canonical_run_info_fields_sha256_v1"

    # Min-max envelope preserves narrow peaks/troughs and avoids 2x cliff
    signal = [100.0 + (i % 5) * 0.5 for i in range(101)]
    signal[37], signal[73] = 250.0, 20.0
    values, positions, stride = downsample_minmax_envelope(signal, 100)
    assert 98 <= len(values) <= 100 and positions == sorted(positions) and 250.0 in values and 20.0 in values and stride >= 1


def test_external_pod5_confinement_trigger_sealing_and_slow5_conversion_contracts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # External candidate identity, symlinked root rejection, unreadable vendor dir tolerance
    root = tmp_path / "existing-pod5"
    (root / "reads").mkdir(parents=True)
    (root / "private").mkdir()
    src = root / "reads" / "s1.pod5"
    src.write_bytes(b"first")
    monkeypatch.setenv(ont_raw_signal.EXTERNAL_POD5_ROOT_ENV, str(root))
    real_listdir = ont_raw_signal.os.listdir
    monkeypatch.setattr(ont_raw_signal.os, "listdir", lambda p: (_ for _ in ()).throw(PermissionError("denied")) if Path(p).name == "private" else real_listdir(p))
    cands = ont_raw_signal.list_external_pod5_candidates()
    assert [c["display_name"] for c in cands] == ["reads/s1.pod5"]
    stale_tok = cands[0]["candidate_id"]
    src.write_bytes(b"replaced-longer")
    with pytest.raises(KeyError):
        ont_raw_signal.resolve_external_pod5_candidate(stale_tok)

    alias = tmp_path / "alias-root"
    alias.symlink_to(root, target_is_directory=True)
    monkeypatch.setenv(ont_raw_signal.EXTERNAL_POD5_ROOT_ENV, str(alias))
    with pytest.raises(RuntimeError, match="symbolic links"):
        ont_raw_signal.list_external_pod5_candidates()

    # Real SQLite trigger seals external source identity and blocks delete/update
    db = tmp_path / "mig.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE ont_instrument_runs (id TEXT PRIMARY KEY, external_registration_key TEXT, experiment_group TEXT, sample_id TEXT, last_minknow_payload TEXT, observed_generation INTEGER)")
    conn.execute("INSERT INTO ont_instrument_runs VALUES ('run', 'key', 'exp', NULL, '{}', 1)")
    conn.commit()
    conn.close()
    seal_external_source_identity(str(db))
    conn = sqlite3.connect(db)
    conn.execute("UPDATE ont_instrument_runs SET external_source_device=1, external_source_inode=2, external_source_bytes=3, external_source_mtime_ns=4, external_source_ctime_ns=5, external_source_root_device=6, external_source_root_inode=7, external_source_relative_path='s.pod5' WHERE id='run'")
    conn.commit()
    for stmt in ("UPDATE ont_instrument_runs SET observed_generation=2 WHERE id='run'", "UPDATE ont_instrument_runs SET external_source_inode=9 WHERE id='run'", "DELETE FROM ont_instrument_runs WHERE id='run'"):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(stmt)
            conn.commit()
        conn.rollback()
    conn.close()

    # SLOW5 -> BLOW5 conversion commands, digest verification, roundtrip mismatch, and finalize routing
    slow5_src = tmp_path / "reads.slow5"
    slow5_src.write_bytes(b"#slow5_version\t0.2.0\n")
    rep = OntRawSignalRepresentation(
        id="slow5-src", run_id="r1", observed_generation=1, role="source", source_kind="external_native",
        format="slow5", source_fidelity="unknown", state="unavailable", reason_code="source_validation_required",
        artifact_manifest={"artifacts": [ont_raw_signal._file_artifact(slow5_src, "up", kind="slow5")]},
        manifest_sha256="a" * 64, parent_representation_ids=[], parent_manifest_sha256s=[], compression={}, runtime_identity={}, validation_receipts={},
    )
    snap = {"container_runtime": "docker", "container_image": "biomodstack/ont-raw-signal:test", "container_digest": "b" * 64, "worker_uid": os.getuid(), "worker_gid": os.getgid(), "staging_root": str(tmp_path / "st")}
    job = OntRawSignalDerivationJob(id="j1", run_id="r1", observed_generation=1, source_representation_id="slow5-src", requested_preference="blow5", consumer_id="t", profile_id=ont_raw_signal.SLOW5_TO_BLOW5_PROFILE_ID, state="admitted", reason_code="t", resource_snapshot=snap, attempt=1, claim_token="c", lease_expires_at=datetime.utcnow() + timedelta(minutes=5), stage_receipts={})
    cmds = ont_raw_signal._slow5_conversion_commands(job, rep, snap)
    assert cmds["fingerprint"] == _sha256(slow5_src) and "--network=none" in cmds["convert"] and "--read-only" in cmds["convert"]
    (Path(cmds["stage"]) / "source").mkdir(parents=True)
    assert ont_raw_signal.stage_slow5_source(cmds)["bytes"] == slow5_src.stat().st_size
    (Path(cmds["stage"]) / "source" / "source.slow5").unlink()
    cmds["source_artifact"]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="diverged"):
        ont_raw_signal.stage_slow5_source(cmds)
    chk = tmp_path / "chk"
    (chk / "check").mkdir(parents=True)
    (chk / "check" / "source.slow5").write_text("a")
    (chk / "check" / "output.slow5").write_text("b")
    with pytest.raises(ValueError, match="round-trip"):
        ont_raw_signal.slow5_canonical_roundtrip({"stage": str(chk)})


def test_waveform_hash_cache_lookup_fast_size_check_and_restore_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Hash-once cache & tampered file rejection
    blow5, idx = tmp_path / "reads.blow5", tmp_path / "reads.blow5.idx"
    blow5.write_bytes(os.urandom(128 * 1024 + 17))
    idx.write_bytes(os.urandom(1024))
    arts = [ont_raw_signal._file_artifact(blow5, "b1", kind="blow5"), ont_raw_signal._file_artifact(idx, "i1", kind="blow5_index")]
    manifest = {"artifacts": arts}
    rep = SimpleNamespace(format="blow5", state="ready", validation_receipts={"adjacent_index": True}, artifact_manifest=manifest, manifest_sha256=ont_raw_signal._digest(manifest))
    ont_signal_container.clear_hash_cache()
    hashed: list[Path] = []
    real_sha = ont_signal_container._compute_file_sha256
    monkeypatch.setattr(ont_signal_container, "_compute_file_sha256", lambda p: (hashed.append(p), real_sha(p))[1])
    for _ in range(3):
        ont_raw_signal._validated_blow5_paths(rep, "r1")
    assert len(hashed) == 2  # cold hash once per file, warm cache hits afterward
    mutated = bytearray(blow5.read_bytes())
    mutated[0] ^= 0xFF
    blow5.write_bytes(bytes(mutated))
    st = blow5.stat()
    os.utime(blow5, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    with pytest.raises(ValueError, match="digest diverged"):
        ont_raw_signal._validated_blow5_paths(rep, "r1")

    # Lookup script O(1) fast size check without full SHA unless verify_sha256=True
    lookup = _load_script("ont_raw_signal_lookup_scan_test", "ont_raw_signal_lookup.py")
    sha_calls = 0
    orig_lsha = lookup.sha256_file
    def _count_lsha(p: Path) -> str:
        nonlocal sha_calls
        sha_calls += 1
        return orig_lsha(p)
    monkeypatch.setattr(lookup, "sha256_file", _count_lsha)
    dig = _sha256(blow5)
    assert lookup._check_file(blow5, expected_size=blow5.stat().st_size, expected_sha256=dig, label="BLOW5", verify_sha256=False)["bytes"] == blow5.stat().st_size
    assert sha_calls == 0
    with pytest.raises(ValueError, match="BLOW5 digest diverged"):
        lookup._check_file(blow5, expected_size=blow5.stat().st_size, expected_sha256="0" * 64, label="BLOW5", verify_sha256=True)
    assert sha_calls == 1

    # Per-representation POD5 restore asyncio.Lock returns identical lock per rep and distinct locks across reps
    lock_a1 = ont_pod5_restore._lock_for("rep-a")
    lock_a2 = ont_pod5_restore._lock_for("rep-a")
    lock_b = ont_pod5_restore._lock_for("rep-b")
    assert isinstance(lock_a1, asyncio.Lock) and lock_a1 is lock_a2 and lock_a1 is not lock_b


@pytest.mark.asyncio
async def test_raw_signal_lookup_retry_concurrent_dedup_and_slow5idx_listing(raw_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Lookup retry on failed row + concurrent asyncio.gather dedup + bounded required bytes
    async with raw_factory() as session:
        session.add(OntRawSignalRepresentation(
            id="rep-1", run_id="run-1", observed_generation=1, role="source", source_kind="external_native",
            format="blow5", source_fidelity="external_native", state="ready", reason_code="validated",
            artifact_manifest={"schema": "test"}, manifest_sha256="a" * 64, parent_representation_ids=[],
            parent_manifest_sha256s=[], compression={}, runtime_identity={}, validation_receipts={}, read_count=1,
        ))
        await session.commit()
    monkeypatch.setattr(ont_raw_signal, "_validated_blow5_paths", lambda _rep, _rid=None: (None, None))

    async def _req(rid: str):
        async with raw_factory() as s:
            return await ont_raw_signal.request_waveform_lookup(s, run_id="run-1", observed_generation=1, representation_id="rep-1", read_id=rid)

    first = await _req("read-1")
    async with raw_factory() as s:
        await s.execute(update(OntRawSignalLookup).where(OntRawSignalLookup.id == first["lookup_id"]).values(state="failed", reason_code="err", completed_at=datetime.utcnow()))
        await s.commit()
    retried = await _req("read-1")
    assert retried["lookup_id"] == first["lookup_id"] and (retried["state"], retried["reason_code"]) == ("requested", "retry_requested")
    gathered = await asyncio.gather(*(_req("read-2") for _ in range(4)))
    assert len({g["lookup_id"] for g in gathered}) == 1
    assert ont_raw_signal._waveform_lookup_required_bytes(OntRawSignalRepresentation(id="r", artifact_manifest={}), {"bytes": 30 * 1024**3}, {"bytes": 5 * 1024**2}) == ont_raw_signal._WAVEFORM_LOOKUP_OUTPUT_BYTES

    # 2. Real SLOW5IDX binary parsing: sorted/paged/searchable read listing + tampered index refusal
    read_ids = [f"{n:04d}-read" for n in (7, 3, 12, 1, 9)]
    b5, b5_idx = tmp_path / "reads.blow5", tmp_path / "reads.blow5.idx"
    b5.write_bytes(b"signal")
    b5_idx.write_bytes(_index_bytes(read_ids))
    arts = [ont_raw_signal._file_artifact(b5, "a-b5", kind="blow5"), ont_raw_signal._file_artifact(b5_idx, "a-idx", kind="blow5_index")]
    manifest = {"schema": "bms.ont.raw-signal-artifacts.v1", "run_id": "run-idx", "observed_generation": 1, "format": "blow5", "artifacts": arts}
    async with raw_factory() as s:
        s.add(OntInstrumentRun(id="run-idx", position_id="external", state="completed", observed_at=datetime(2026, 11, 1), observed_generation=1, experiment_group="proj-a", output_directories={}, output_files={}))
        await s.flush()
        s.add(OntRawSignalRepresentation(id="b5-idx", run_id="run-idx", observed_generation=1, role="derived", source_kind="pod5_to_blow5", format="blow5", state="ready", reason_code="ok", artifact_manifest=manifest, manifest_sha256=ont_raw_signal._digest(manifest), validation_receipts={"adjacent_index": True}, created_at=datetime(2026, 11, 1)))
        await s.commit()
        ont_raw_signal._READ_ID_CACHE.clear()
        page = await ont_raw_signal.list_representation_reads(s, run_id="run-idx", observed_generation=1, representation_id="b5-idx", limit=2)
        found = await ont_raw_signal.list_representation_reads(s, run_id="run-idx", observed_generation=1, representation_id="b5-idx", query="0012")
        assert page["read_ids"] == ["0001-read", "0003-read"] and page["total"] == 5 and found["read_ids"] == ["0012-read"]
        b5_idx.write_bytes(_index_bytes(["tampered"]))
        ont_raw_signal._READ_ID_CACHE.clear()
        with pytest.raises(ValueError, match="diverged"):
            await ont_raw_signal.list_representation_reads(s, run_id="run-idx", observed_generation=1, representation_id="b5-idx")
