from __future__ import annotations

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import func, select

from molbio_database import create_molbio_engine, get_molbio_session, make_molbio_session_factory
from molbio_models import MolBioBase, MolecularOperation, MolecularOperationInput, NucleotideSequence
from routers.molbio_ops import router
from services.molbio_persistence import record_sequence_revision


@pytest_asyncio.fixture
async def alignment_store(tmp_path):
    engine = create_molbio_engine(f"sqlite+aiosqlite:///{tmp_path / 'molbio.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(MolBioBase.metadata.create_all)
    factory = make_molbio_session_factory(engine)
    revision_ids = {}
    async with factory() as session:
        for sequence_id, name, sequence in (
            ("reference-sequence", "Reference", "AACCGGTT"),
            ("query-sequence", "Query", "AACCGATT"),
        ):
            row = NucleotideSequence(
                id=sequence_id,
                name=name,
                description=None,
                sequence=sequence,
                sequence_type="dna",
                molecule_strandedness="double",
                molecule_orientation="forward",
                is_circular=False,
                length=len(sequence),
                features=[],
                primers=[],
                analysis_tracks=[],
                version=1,
            )
            session.add(row)
            revision = await record_sequence_revision(session, row, change_kind="create")
            revision_ids[sequence_id] = revision.id
        await session.commit()
    try:
        yield factory, revision_ids
    finally:
        await engine.dispose()


def _app(factory) -> FastAPI:
    app = FastAPI()
    app.include_router(router)

    async def override_session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_molbio_session] = override_session
    return app


@pytest.mark.asyncio
async def test_alignment_is_stateless_by_default_and_persists_exact_lineage_only_on_explicit_save(alignment_store):
    factory, revision_ids = alignment_store
    app = _app(factory)
    stateless_request = {
        "reference_name": "Reference",
        "reference_sequence": "AACCGGTT",
        "query_name": "Query",
        "query_sequence": "AACCGATT",
        "settings": {"mode": "global", "strand": "forward"},
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        stateless = await client.post("/api/molbio/alignment", json=stateless_request)
        saved = await client.post(
            "/api/molbio/alignment/save",
            json={
                "title": "Reference vs Query",
                "reference_sequence_id": "reference-sequence",
                "reference_revision_id": revision_ids["reference-sequence"],
                "query_sequence_id": "query-sequence",
                "query_revision_id": revision_ids["query-sequence"],
                "settings": {"mode": "global", "strand": "forward"},
                "idempotency_key": "alignment-save-1",
            },
        )

    assert stateless.status_code == 200, stateless.text
    assert saved.status_code == 201, saved.text
    payload = saved.json()
    assert payload["persistence"] == "saved"
    assert payload["operation_kind"] == "alignment"
    assert payload["variant_count"] == 1
    assert payload["reopen_href"].endswith(f"molbio_operation_id={payload['operation_id']}")
    assert "reference_aligned" not in payload
    assert "query_aligned" not in payload

    async with factory() as session:
        operations = list((await session.scalars(select(MolecularOperation))).all())
        inputs = list((await session.scalars(select(MolecularOperationInput).order_by(MolecularOperationInput.position))).all())
        assert len(operations) == 1
        assert operations[0].id == payload["operation_id"]
        assert [item.role for item in inputs] == ["reference", "query"]
        assert await session.scalar(select(func.count()).select_from(MolecularOperation)) == 1


@pytest.mark.asyncio
async def test_saved_alignment_idempotency_replays_and_conflicting_payload_is_rejected(alignment_store):
    factory, revision_ids = alignment_store
    app = _app(factory)
    request = {
        "title": "Reference vs Query",
        "reference_sequence_id": "reference-sequence",
        "reference_revision_id": revision_ids["reference-sequence"],
        "query_sequence_id": "query-sequence",
        "query_revision_id": revision_ids["query-sequence"],
        "settings": {"mode": "global", "strand": "forward"},
        "idempotency_key": "alignment-save-replay",
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post("/api/molbio/alignment/save", json=request)
        replay = await client.post("/api/molbio/alignment/save", json=request)
        conflict = await client.post("/api/molbio/alignment/save", json={**request, "title": "Different title"})

    assert first.status_code == 201, first.text
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()
    assert conflict.status_code == 409
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(MolecularOperation)) == 1


@pytest.mark.asyncio
async def test_saved_alignment_full_result_readback_and_window_slicing(alignment_store):
    factory, revision_ids = alignment_store
    app = _app(factory)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        saved = await client.post(
            "/api/molbio/alignment/save",
            json={
                "title": "Reference vs Query Full",
                "reference_sequence_id": "reference-sequence",
                "reference_revision_id": revision_ids["reference-sequence"],
                "query_sequence_id": "query-sequence",
                "query_revision_id": revision_ids["query-sequence"],
                "reference_start": 0,
                "reference_end": 8,
                "settings": {"mode": "global", "strand": "forward"},
                "idempotency_key": "alignment-save-full-1",
            },
        )
        assert saved.status_code == 201, saved.text
        op_id = saved.json()["operation_id"]

        detail_res = await client.get(f"/api/molbio/alignment/saved/{op_id}")
        assert detail_res.status_code == 200, detail_res.text
        detail = detail_res.json()
        assert detail["operation_id"] == op_id
        assert detail["operation_kind"] == "alignment"
        assert detail["title"] == "Reference vs Query Full"
        assert detail["reference_name"] == "Reference"
        assert detail["query_name"] == "Query"
        assert detail["reference_start"] == 0
        assert detail["reference_end"] == 8
        assert detail["has_full_result"] is True
        assert isinstance(detail["result"], dict)
        assert detail["result"]["reference_aligned"] == "AACCGGTT"
        assert detail["result"]["query_aligned"] == "AACCGATT"
        assert detail["result"]["reference_name"] == "Reference"
        assert detail["result"]["query_name"] == "Query"
        assert detail["result"]["reference_start"] == 0
        assert detail["result"]["reference_end"] == 8
        assert detail["result"]["slice_reference_start"] == 0
        assert detail["result"]["slice_reference_end"] == 8
        assert detail["result"]["scope"] == "selection"
        assert detail["result"]["reference_revision_id"] == revision_ids["reference-sequence"]
        assert detail["result"]["query_revision_id"] == revision_ids["query-sequence"]
        assert len(detail["result"]["variants"]) == 1
        assert detail["reopen_href"] == f"/designer?section=experiments&molbio_operation_id={op_id}"

        op_res = await client.get(f"/api/molbio/operations/{op_id}")
        assert op_res.status_code == 200, op_res.text
        op_body = op_res.json()
        assert op_body["operation_type"] == "alignment"
        assert op_body["has_full_result"] is True
        assert op_body["summary"]["title"] == "Reference vs Query Full"


@pytest.mark.asyncio
async def test_saved_alignment_legacy_summary_only_returns_has_full_result_false(alignment_store):
    factory, revision_ids = alignment_store
    legacy_op_id = "legacy-align-op-1"
    async with factory() as session:
        session.add(
            MolecularOperation(
                id=legacy_op_id,
                operation_kind="alignment",
                implementation="services.sequence_alignment.align_sequences",
                implementation_version="biomodstack-api-v1",
                status="completed",
                parameters={
                    "settings": {"mode": "global", "strand": "forward"},
                    "summary": {
                        "title": "Legacy Alignment",
                        "reference_sequence_id": "reference-sequence",
                        "reference_revision_id": revision_ids["reference-sequence"],
                        "query_sequence_id": "query-sequence",
                        "query_revision_id": revision_ids["query-sequence"],
                        "score": 10.0,
                        "identity_pct": 87.5,
                        "variant_count": 1,
                    },
                },
                warnings=[],
                provenance={"save_contract": "explicit"},
                idempotency_key="legacy-align-key-1",
                request_fingerprint="legacy-fp-1",
                created_by="server",
            )
        )
        await session.commit()

    app = _app(factory)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        detail_res = await client.get(f"/api/molbio/alignment/saved/{legacy_op_id}")
        assert detail_res.status_code == 200, detail_res.text
        detail = detail_res.json()
        assert detail["operation_id"] == legacy_op_id
        assert detail["has_full_result"] is False
        assert detail["result"] is None
        assert detail["reference_name"] == "Reference"
        assert detail["query_name"] == "Query"

        op_res = await client.get(f"/api/molbio/operations/{legacy_op_id}")
        assert op_res.status_code == 200
        assert op_res.json()["has_full_result"] is False
        assert op_res.json()["summary"]["title"] == "Legacy Alignment"

        missing = await client.get("/api/molbio/alignment/saved/does-not-exist")
        assert missing.status_code == 404


@pytest.mark.asyncio
async def test_saved_alignment_preserves_aligned_span_for_full_and_selection_scopes(alignment_store):
    from services.sequence_alignment import AlignmentSettings, align_sequences

    factory, revision_ids = alignment_store
    app = _app(factory)

    full_settings = {"mode": "global", "strand": "forward"}
    expected_full = align_sequences("AACCGGTT", "AACCGATT", AlignmentSettings(**full_settings))

    slice_start, slice_end = 2, 7  # reference slice "CCGGT" (len 5)
    selection_settings = {"mode": "local", "strand": "forward"}
    expected_selection = align_sequences(
        "AACCGGTT"[slice_start:slice_end],
        "AACCGATT",
        AlignmentSettings(**selection_settings),
    )

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Full-sequence saved alignment (reference_start / reference_end omitted -> None)
        full_save = await client.post(
            "/api/molbio/alignment/save",
            json={
                "title": "Full Scope Alignment",
                "reference_sequence_id": "reference-sequence",
                "reference_revision_id": revision_ids["reference-sequence"],
                "query_sequence_id": "query-sequence",
                "query_revision_id": revision_ids["query-sequence"],
                "settings": full_settings,
                "idempotency_key": "alignment-save-span-full",
            },
        )
        assert full_save.status_code == 201, full_save.text
        full_detail = (
            await client.get(f"/api/molbio/alignment/saved/{full_save.json()['operation_id']}")
        ).json()

        assert full_detail["reference_start"] is None
        assert full_detail["reference_end"] is None
        assert full_detail["result"]["reference_start"] == expected_full["reference_start"]
        assert full_detail["result"]["reference_end"] == expected_full["reference_end"]
        assert full_detail["result"]["reference_start"] == 0
        assert full_detail["result"]["reference_end"] == 8
        assert full_detail["result"]["slice_reference_start"] is None
        assert full_detail["result"]["slice_reference_end"] is None
        assert full_detail["result"]["scope"] == "full"
        assert full_detail["result"]["reference_revision_id"] == revision_ids["reference-sequence"]
        assert full_detail["result"]["query_revision_id"] == revision_ids["query-sequence"]

        # Selection-sliced saved alignment (non-zero slice bounds must NOT overwrite aligned span)
        sel_save = await client.post(
            "/api/molbio/alignment/save",
            json={
                "title": "Selection Scope Alignment",
                "reference_sequence_id": "reference-sequence",
                "reference_revision_id": revision_ids["reference-sequence"],
                "query_sequence_id": "query-sequence",
                "query_revision_id": revision_ids["query-sequence"],
                "reference_start": slice_start,
                "reference_end": slice_end,
                "settings": selection_settings,
                "idempotency_key": "alignment-save-span-selection",
            },
        )
        assert sel_save.status_code == 201, sel_save.text
        sel_detail = (
            await client.get(f"/api/molbio/alignment/saved/{sel_save.json()['operation_id']}")
        ).json()

        assert sel_detail["reference_start"] == slice_start
        assert sel_detail["reference_end"] == slice_end
        assert sel_detail["result"]["reference_start"] == expected_selection["reference_start"]
        assert sel_detail["result"]["reference_end"] == expected_selection["reference_end"]
        assert (sel_detail["result"]["reference_start"], sel_detail["result"]["reference_end"]) != (
            slice_start,
            slice_end,
        )
        assert sel_detail["result"]["slice_reference_start"] == slice_start
        assert sel_detail["result"]["slice_reference_end"] == slice_end
        assert sel_detail["result"]["scope"] == "selection"
        assert sel_detail["result"]["reference_revision_id"] == revision_ids["reference-sequence"]
        assert sel_detail["result"]["query_revision_id"] == revision_ids["query-sequence"]


def test_apply_mutations_rejects_bool_position():
    from services.molbio_ops import apply_mutations

    with pytest.raises(ValueError, match="Invalid mutation position"):
        apply_mutations("AACCGGTT", [{"pos": True, "to": "T"}])
    with pytest.raises(ValueError, match="Invalid mutation position"):
        apply_mutations("AACCGGTT", [{"pos": False, "to": "T"}])
