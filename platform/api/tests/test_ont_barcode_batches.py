"""Contract tests for ONT barcode batch reference-set creation, rollback, idempotency, and pooled assignment."""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from fastapi import BackgroundTasks, Response
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.requests import Request

from database import Base, Job, MolBioNgsReceipt, NgsPooledReferenceTarget, NgsReferenceSetManifest, NgsReferenceSetMapping
from routers import ont_runs
from schemas import JobCreate, JobStatus
from services import alignment_access, job_submission, molbio_ngs_receipts, ont_barcode_batches as batches, ont_submission


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _source_tree(root: Path, unit_ids: list[str], real_bams: tuple[str, ...] = ()) -> tuple[str, dict[str, Any]]:
    """Exported fixture helper (also imported by test_ont_domain_prepared_launch.py)."""
    basecall, demux = root / "basecall", root / "demux"
    units_dir, manifests_dir = demux / "demux" / "units", demux / "demux" / "manifests"
    basecall.mkdir(parents=True)
    units_dir.mkdir(parents=True)
    manifests_dir.mkdir(parents=True)

    source_calls_sha256 = "a" * 64
    preflight_path = basecall / "dorado_preflight.json"
    preflight_path.write_text(json.dumps({"schema": "biomodstack.dorado_preflight.v1"}), encoding="utf-8")
    preflight_sha256 = _sha256_bytes(preflight_path.read_bytes())
    unit_payloads: list[dict[str, Any]] = []
    for index, unit_id in enumerate(unit_ids, start=1):
        bam = units_dir / f"{unit_id}.bam"
        bam.write_bytes(f"BAM-{unit_id}".encode("ascii"))
        if unit_id in real_bams:
            from test_bam_read_occurrences import _bam
            _bam(bam, count=5)
        unit_payload = {
            "schema": "biomodstack.dorado_barcode_unit.v1", "unit_id": unit_id,
            "bam_path": f"demux/units/{unit_id}.bam", "bam_sha256": _sha256_bytes(bam.read_bytes()),
            "read_count": index, "source_calls_sha256": source_calls_sha256, "preflight_sha256": preflight_sha256,
        }
        unit_manifest = manifests_dir / f"{unit_id}.json"
        unit_manifest.write_text(json.dumps(unit_payload), encoding="utf-8")
        unit_payload["unit_manifest_path"] = f"demux/manifests/{unit_id}.json"
        unit_payload["unit_manifest_sha256"] = _sha256_bytes(unit_manifest.read_bytes())
        unit_payloads.append(unit_payload)

    total_reads = sum(item["read_count"] for item in unit_payloads)
    demux_path, catalog_path, runtime_path = demux / "demux_manifest.json", demux / "per_barcode_units.json", basecall / "dorado_runtime_provenance.json"
    demux_path.write_text(json.dumps({"schema": "biomodstack.dorado_demux.v1", "preflight_sha256": preflight_sha256, "source_calls": {"sha256": source_calls_sha256, "read_count": total_reads}, "total_reads": total_reads, "units": unit_payloads}), encoding="utf-8")
    catalog_path.write_text(json.dumps({"schema": "biomodstack.dorado_barcode_units.v1", "units": unit_payloads}), encoding="utf-8")
    runtime_path.write_text(json.dumps({"schema": "biomodstack.dorado_runtime_provenance.v1", "preflight_sha256": preflight_sha256, "calls_bam": {"sha256": source_calls_sha256, "read_count": total_reads}}), encoding="utf-8")

    products = {
        "demux_manifest": {"path": "demux/demux_manifest.json", "sha256": _sha256_bytes(demux_path.read_bytes())},
        "barcode_units_manifest": {"path": "demux/per_barcode_units.json", "sha256": _sha256_bytes(catalog_path.read_bytes())},
        "dorado_preflight": {"path": "basecall/dorado_preflight.json", "sha256": _sha256_bytes(preflight_path.read_bytes())},
        "dorado_runtime_provenance": {"path": "basecall/dorado_runtime_provenance.json", "sha256": _sha256_bytes(runtime_path.read_bytes())},
    }
    terminal = {"schema": "biomodstack.ont_dorado_terminal_products.v1", "stage": "dorado_demux", "products": products}
    source = Job(
        id="source-job", name="completed source", model_id="nanopore", mode="basecall_dna",
        params={"barcode_kit": "SQK-RBK114-96"}, status=JobStatus.COMPLETED.value, output_dir=str(root),
        completed_stages=["dorado_demux"], stage_outputs={"dorado_demux": [str(demux_path)]},
        lineage_root_job_id="source-job", provenance={"ont_dorado_terminal_products": terminal},
    )
    return products["demux_manifest"]["sha256"], {"job": source, "terminal": terminal}


def _add_receipts(session: AsyncSession, inputs_root: Path, count: int) -> list[str]:
    """Exported fixture helper (also imported by test_ont_domain_prepared_launch.py)."""
    receipt_ids: list[str] = []
    for index in range(1, count + 1):
        receipt_id = f"receipt-{index:02d}"
        sequence = "ACGT" + "A" * index
        fasta = f">receipt_{index}\n{sequence}\n".encode("ascii")
        path = inputs_root / "molbio_ngs_receipts" / receipt_id / "expected_reference.fasta"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(fasta)
        session.add(MolBioNgsReceipt(
            id=receipt_id, sequence_id=f"sequence-{index:02d}", revision_id=f"revision-{index:02d}",
            revision_sha256=_sha256_bytes(sequence.encode("ascii")), reference_snapshot_path=str(path.resolve()),
            reference_snapshot_sha256=_sha256_bytes(fasta), expires_at=datetime.utcnow() + timedelta(minutes=15),
            created_at=datetime.utcnow(),
        ))
        receipt_ids.append(receipt_id)
    return receipt_ids


@pytest.fixture(scope="module")
def _batch_template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db_path = tmp_path_factory.mktemp("ont_batch_tpl") / "template.db"
    eng = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    @event.listens_for(eng.sync_engine, "connect")
    def _fast(dbapi_conn, _rec):
        dbapi_conn.execute("PRAGMA synchronous=OFF")
    async def _init():
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await eng.dispose()
    asyncio.run(_init())
    return db_path


@pytest_asyncio.fixture
async def batch_context(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, _batch_template_db: Path):
    inputs_root, source_root = tmp_path / "inputs", tmp_path / "source"
    unit_ids = [f"barcode{i:02d}" for i in range(1, 11)]
    demux_sha256, source_meta = _source_tree(source_root, unit_ids, getattr(request, "param", ()))
    db_path = tmp_path / "main.db"
    shutil.copy2(_batch_template_db, db_path)
    eng = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    @event.listens_for(eng.sync_engine, "connect")
    def _fast(dbapi_conn, _rec):
        dbapi_conn.execute("PRAGMA synchronous=OFF")
    factory = async_sessionmaker(eng, expire_on_commit=False)
    session = factory()
    session.add(source_meta["job"])
    receipt_ids = _add_receipts(session, inputs_root, len(unit_ids))
    await session.commit()
    monkeypatch.setattr(batches, "get_inputs_dir", lambda: inputs_root)
    monkeypatch.setattr(molbio_ngs_receipts, "get_inputs_dir", lambda: inputs_root)
    yield SimpleNamespace(engine=eng, session=session, source=source_meta["job"], source_id=source_meta["job"].id,
                          source_root=source_root, demux_sha256=demux_sha256, unit_ids=unit_ids, receipt_ids=receipt_ids, inputs_root=inputs_root)
    await session.close()
    await eng.dispose()


@pytest.fixture
def canonical_job_spy(monkeypatch: pytest.MonkeyPatch):
    canonical_builder = ont_runs._job_create_for_ont_submit
    calls: list[dict[str, Any]] = []
    fail_at: int | None = None

    def build_job(workflow_id: str, submit: ont_runs.OntNgsSubmitRequest, **_kwargs: Any) -> JobCreate:
        if workflow_id == "wf_clone_validation":
            return canonical_builder(workflow_id, submit, **_kwargs)
        return JobCreate(name=str(submit.name), model_id="nanopore", mode="plasmid_qc" if workflow_id == "ont_plasmid_qc" else "construct_screening", params=dict(submit.params), pinned_gpu=submit.pinned_gpu)

    async def create_job(job_data: JobCreate, _bg: BackgroundTasks, session: AsyncSession, _preallocated_job_id: str | None = None, _commit: bool = True, **_k: Any) -> SimpleNamespace:
        assert _commit is False and _preallocated_job_id is not None
        calls.append({"job": job_data, "id": _preallocated_job_id})
        session.add(Job(
            id=_preallocated_job_id, name=job_data.name, model_id=job_data.model_id, mode=job_data.mode,
            params=dict(job_data.params), status=JobStatus.QUEUED.value, output_dir=f"/results/{_preallocated_job_id}",
            parent_job_id=job_data.parent_job_id, child_stage=job_data.child_stage, batch_id=job_data.batch_id, batch_name=job_data.batch_name,
            lineage_root_job_id=job_data.params.get("lineage_root_job_id"),
            provenance={alignment_access.PROVENANCE_DIGEST_KEY: "c" * 64, alignment_access.PROVENANCE_SCHEME_KEY: alignment_access.SCHEME},
        ))
        await session.flush()
        if fail_at is not None and len(calls) == fail_at:
            raise RuntimeError("forced child flush failure")
        return SimpleNamespace(id=_preallocated_job_id)

    monkeypatch.setattr(ont_runs, "_job_create_for_ont_submit", build_job)
    monkeypatch.setattr(ont_submission, "job_create_for_ont_submit", build_job)
    monkeypatch.setattr(job_submission, "submit_job", create_job)
    def _set_fail(val: int | None) -> None:
        nonlocal fail_at
        fail_at = val
    return calls, _set_fail


def _request(ctx: SimpleNamespace, *, key: str = "batch-key", mappings: list[dict[str, Any]] | None = None) -> batches.BarcodeBatchRequest:
    if mappings is None:
        mappings = [{"unit_id": u, "sample_alias": f"sample-{i:02d}", "molbio_ngs_receipt_id": ctx.receipt_ids[i - 1]} for i, u in enumerate(ctx.unit_ids, start=1)]
    return batches.BarcodeBatchRequest(idempotency_key=key, target_workflow="ont_plasmid_qc", name_prefix="atomic batch", pinned_gpu=2, mappings=mappings)


async def _create(ctx: SimpleNamespace, req: batches.BarcodeBatchRequest) -> dict[str, Any]:
    resp = Response()
    ctx.last_response = resp
    source = await ctx.session.get(Job, ctx.source_id)
    return await batches.create_barcoded_reference_set(
        session=ctx.session, source_job=source, source_root=ctx.source_root, source_demux_manifest_sha256=ctx.demux_sha256,
        request=req, background_tasks=BackgroundTasks(),
        http_request=Request({"type": "http", "method": "POST", "scheme": "https", "path": "/api/jobs/source-job/barcode-batches", "headers": [], "query_string": b""}),
        response=resp,
    )


def test_alias_inheritance_and_invalid_reference_free_mappings() -> None:
    units = [{"unit_id": "barcode01", "sample_alias": "sheet-sample-a"}]
    req = batches.BarcodeBatchRequest(idempotency_key="alias-inh", target_workflow="ont_plasmid_qc", mappings=[batches.BarcodeBatchRequestMapping(unit_id="barcode01", sample_alias=None, molbio_ngs_receipt_id="receipt-01")])
    assert batches._validate_request_mapping(req, units)[0]["sample_alias"] == "sheet-sample-a"
    with pytest.raises(batches.BarcodeBatchError, match="authoritative Dorado sample sheet"):
        batches._validate_request_mapping(req.model_copy(update={"mappings": [req.mappings[0].model_copy(update={"sample_alias": "relabel"})]}), units)
    for wf, rows in (("ont_plasmid_qc", [{}]), ("ont_construct_screening", [{}]), ("wf_clone_validation", [{}, {"molbio_ngs_receipt_id": "r"}])):
        with pytest.raises(ValueError, match="reference"):
            batches.BarcodeBatchRequest(idempotency_key="inv", target_workflow=wf, mappings=[{"unit_id": "barcode01", **r} for r in rows])


@pytest.mark.asyncio
async def test_atomic_batch_idempotency_conflict_and_methylation_propagation(batch_context, canonical_job_spy) -> None:
    ctx = batch_context
    calls, _ = canonical_job_spy
    req = _request(ctx, key="batch-mod").model_copy(update={"run_modkit": True, "modkit_filter_threshold": 0.7})
    first = await _create(ctx, req)
    assert len(first["child_job_ids"]) == 10 and len(calls) == 10 and first["skipped_unit_ids"] == []
    assert await _create(ctx, req) == first and len(calls) == 10
    children = (await ctx.session.execute(select(Job).where(Job.id.in_(first["child_job_ids"])))).scalars().all()
    assert all(c.params["run_modkit"] is True and c.params["modkit_filter_threshold"] == 0.7 and c.params["bam_force_realign"] is True for c in children)
    with pytest.raises(batches.BarcodeBatchError) as conflict:
        await _create(ctx, req.model_copy(update={"mappings": [m.model_copy(update={"sample_alias": "diff"}) if m.unit_id == "barcode01" else m for m in req.mappings]}))
    assert (conflict.value.status_code, conflict.value.code) == (409, "IDEMPOTENCY_CONFLICT")
    plain = _request(ctx)
    assert "run_modkit" not in batches._normalized_request(plain, source_job_id="source-job")
    assert batches.request_fingerprint(plain, source_job_id="source-job") != batches.request_fingerprint(req, source_job_id="source-job")


@pytest.mark.asyncio
async def test_skipped_barcode_tampered_receipt_and_child_flush_rollback(batch_context, canonical_job_spy) -> None:
    ctx = batch_context
    calls, set_fail = canonical_job_spy
    # Child flush failure rolls back all children, manifests, mappings, and leaves receipts unconsumed
    set_fail(5)
    with pytest.raises(batches.BarcodeBatchError):
        await _create(ctx, _request(ctx, key="fail-5"))
    assert len(calls) == 5 and (await ctx.session.execute(select(Job).where(Job.id != ctx.source_id))).scalars().all() == []
    assert (await ctx.session.execute(select(NgsReferenceSetManifest))).scalars().all() == []
    assert all(r.consumed_at is None for r in (await ctx.session.execute(select(MolBioNgsReceipt))).scalars().all())
    set_fail(None)

    # Tampered receipt rejected with 409 RECEIPT_INVALID before writes
    r_path = ctx.inputs_root / "molbio_ngs_receipts" / "receipt-01" / "expected_reference.fasta"
    orig = r_path.read_bytes()
    r_path.write_text(">tampered\nTTTT\n", encoding="ascii")
    with pytest.raises(batches.BarcodeBatchError) as rej:
        await _create(ctx, _request(ctx, key="tampered"))
    assert (rej.value.status_code, rej.value.code) == (409, "RECEIPT_INVALID")
    r_path.write_bytes(orig)

    # Skipped barcode runs remaining 9 and replays idempotently
    full = _request(ctx, key="skip-last")
    partial = full.model_copy(update={"mappings": full.mappings[:-1]})
    res = await _create(ctx, partial)
    assert res["skipped_unit_ids"] == [full.mappings[-1].unit_id] and len(res["child_job_ids"]) == 9
    assert await _create(ctx, partial) == res


@pytest.mark.asyncio
@pytest.mark.parametrize("batch_context", [("barcode02",)], indirect=True)
async def test_pooled_multi_sequence_barcode_and_optional_reference_assembly(batch_context, canonical_job_spy, monkeypatch) -> None:
    from services import ont_pooled_reference_assignment as pooled
    ctx = batch_context
    calls, _ = canonical_job_spy
    results_root = ctx.inputs_root.parent / "results"
    results_root.mkdir(exist_ok=True)
    monkeypatch.setattr(pooled, "get_inputs_dir", lambda: ctx.inputs_root)
    monkeypatch.setattr(pooled, "get_results_dir", lambda: results_root)
    monkeypatch.setattr(ont_runs, "get_allowed_roots", lambda: {"inputs": ctx.inputs_root, "results": results_root})
    monkeypatch.setattr(ont_submission, "get_allowed_roots", lambda: {"inputs": ctx.inputs_root, "results": results_root})

    seq2 = "TTGCA" * 4
    fasta2 = f">second\n{seq2}\n".encode("ascii")
    p2 = ctx.inputs_root / "molbio_ngs_receipts" / "receipt-11" / "expected_reference.fasta"
    p2.parent.mkdir(parents=True, exist_ok=True)
    p2.write_bytes(fasta2)
    ctx.session.add(MolBioNgsReceipt(id="receipt-11", sequence_id="sequence-11", revision_id="revision-11", revision_sha256=_sha256_bytes(seq2.encode("ascii")), reference_snapshot_path=str(p2.resolve()), reference_snapshot_sha256=_sha256_bytes(fasta2), expires_at=datetime.utcnow() + timedelta(minutes=15), created_at=datetime.utcnow()))
    await ctx.session.commit()
    base_req = _request(ctx, key="two-on-one")
    pooled_req = base_req.model_copy(update={"run_modkit": True, "mappings": [*[m for m in base_req.mappings if m.unit_id != "barcode03"], batches.BarcodeBatchRequestMapping(unit_id="barcode02", sample_alias="sample-02", molbio_ngs_receipt_id="receipt-11", label="second plasmid")]})
    res = await _create(ctx, pooled_req)
    assert set(res["assignment_job_ids"]) == {"barcode02"} and res["skipped_unit_ids"] == ["barcode03"] and len(res["child_job_ids"]) == 8
    asgn = await ctx.session.get(Job, res["assignment_job_ids"]["barcode02"])
    assert asgn.mode == "pooled_reference_assignment" and asgn.params["pooled_source_bam"]["run_modkit"] is True
    assert Path(asgn.params["fastq_path"]).read_text().splitlines()[0::4] == ["@read-0", "@repeated-read", "@read-2", "@read-3", "@repeated-read"]
    assert sorted(t.target_id for t in (await ctx.session.execute(select(NgsPooledReferenceTarget))).scalars().all()) == ["barcode02_seq1", "barcode02_seq2"]

    # Optional-reference full assembly on wf_clone_validation
    monkeypatch.setattr(ont_runs, "get_allowed_roots", lambda: {"results": ctx.source_root, "inputs": ctx.inputs_root})
    monkeypatch.setattr(ont_submission, "get_allowed_roots", lambda: {"results": ctx.source_root, "inputs": ctx.inputs_root})
    asm_req = batches.BarcodeBatchRequest(idempotency_key="asm-batch", target_workflow="wf_clone_validation", mappings=[{"unit_id": "barcode01", "sample_alias": "solo"}, {"unit_id": "barcode03", "molbio_ngs_receipt_id": ctx.receipt_ids[2]}])
    asm_res = await _create(ctx, asm_req)
    asm_calls = [c["job"].params for c in calls[-2:]]
    assert asm_calls[0]["run_assembly"] is True and "reference_fasta" not in asm_calls[0] and asm_calls[1]["molbio_revision_binding"]["receipt_id"] == ctx.receipt_ids[2]
    assert await _create(ctx, asm_req) == asm_res
