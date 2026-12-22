from __future__ import annotations

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from molbio_database import (
    create_molbio_engine,
    get_molbio_session,
    init_molbio_db,
    make_molbio_session_factory,
)
from routers.nucleotide_sequences import router as sequences_router


@pytest_asyncio.fixture
async def cas_store(tmp_path):
    db_path = tmp_path / "molbio_cas.db"
    engine = create_molbio_engine(f"sqlite+aiosqlite:///{db_path}")
    await init_molbio_db(engine=engine)
    factory = make_molbio_session_factory(engine)
    try:
        yield factory
    finally:
        await engine.dispose()


def _make_app(factory) -> FastAPI:
    app = FastAPI()
    app.include_router(sequences_router)

    async def override_session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_molbio_session] = override_session
    return app


@pytest.mark.asyncio
async def test_stale_edit_cas_two_independent_sessions(cas_store):
    app_a = _make_app(cas_store)
    app_b = _make_app(cas_store)

    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app_a), base_url="http://test-a") as client_a,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app_b), base_url="http://test-b") as client_b,
    ):
        created = await client_a.post(
            "/api/sequences/",
            json={
                "name": "pET28a-sfGFP",
                "sequence": "ATGGTGAGCAAGGGCGAGGAGCTGTTCACCGGGGTGGTGCCCATCCTGGTCGAGCTGGAC",
                "is_circular": True,
            },
        )
        assert created.status_code == 200, created.text
        v1 = created.json()
        seq_id = v1["id"]
        assert v1["version"] == 1
        assert isinstance(v1["current_revision_id"], str) and v1["current_revision_id"]
        rev1 = v1["current_revision_id"]

        # Both sessions read v1 independently
        get_a = await client_a.get(f"/api/sequences/{seq_id}")
        get_b = await client_b.get(f"/api/sequences/{seq_id}")
        assert get_a.status_code == 200
        assert get_b.status_code == 200
        assert get_a.json()["current_revision_id"] == rev1
        assert get_b.json()["current_revision_id"] == rev1

        # Session B updates v1 -> v2 with matching CAS tokens
        upd_b = await client_b.put(
            f"/api/sequences/{seq_id}",
            json={
                "name": "pET28a-sfGFP_B",
                "sequence": "ATGGTGAGCAAGGGCGAGGAGCTGTTCACCGGGGTGGTGCCCATCCTGGTCGAGCTGGAT",
                "expected_version": 1,
                "expected_revision_id": rev1,
            },
        )
        assert upd_b.status_code == 200, upd_b.text
        v2 = upd_b.json()
        assert v2["version"] == 2
        assert v2["name"] == "pET28a-sfGFP_B"
        assert isinstance(v2["current_revision_id"], str) and v2["current_revision_id"] != rev1
        rev2 = v2["current_revision_id"]

        # Session A tries stale edit against v1 -> 409 Conflict
        stale_a = await client_a.put(
            f"/api/sequences/{seq_id}",
            json={
                "name": "pET28a-sfGFP_A_stale",
                "sequence": "ATGGTGAGCAAGGGCGAGGAGCTGTTCACCGGGGTGGTGCCCATCCTGGTCGAGCTGGAA",
                "expected_version": 1,
                "expected_revision_id": rev1,
            },
        )
        assert stale_a.status_code == 409, stale_a.text
        detail = stale_a.json()["detail"]
        assert detail["code"] == "stale_sequence_revision"
        assert detail["expected_version"] == 1
        assert detail["expected_revision_id"] == rev1
        assert detail["current_version"] == 2
        assert detail["current_revision_id"] == rev2
        assert detail["current_name"] == "pET28a-sfGFP_B"
        assert detail["current_updated_at"] is not None

        # Verify v2 was left completely intact
        check_v2 = await client_b.get(f"/api/sequences/{seq_id}")
        assert check_v2.status_code == 200
        assert check_v2.json()["version"] == 2
        assert check_v2.json()["name"] == "pET28a-sfGFP_B"
        assert check_v2.json()["sequence"] == v2["sequence"]
        assert check_v2.json()["current_revision_id"] == rev2

        # Mismatched expected_revision_id alone also returns 409
        stale_rev_only = await client_a.put(
            f"/api/sequences/{seq_id}",
            json={"name": "StaleRevOnly", "expected_revision_id": rev1},
        )
        assert stale_rev_only.status_code == 409
        assert stale_rev_only.json()["detail"]["code"] == "stale_sequence_revision"

        # Mismatched expected_version alone also returns 409
        stale_ver_only = await client_a.put(
            f"/api/sequences/{seq_id}",
            json={"name": "StaleVerOnly", "expected_version": 1},
        )
        assert stale_ver_only.status_code == 409
        assert stale_ver_only.json()["detail"]["code"] == "stale_sequence_revision"

        # Session A retries explicitly with v2 -> succeeds as v3
        retry_a = await client_a.put(
            f"/api/sequences/{seq_id}",
            json={
                "name": "pET28a-sfGFP_A_merged",
                "expected_version": 2,
                "expected_revision_id": rev2,
            },
        )
        assert retry_a.status_code == 200, retry_a.text
        v3 = retry_a.json()
        assert v3["version"] == 3
        assert v3["name"] == "pET28a-sfGFP_A_merged"
        assert isinstance(v3["current_revision_id"], str) and v3["current_revision_id"] != rev2

        # Omitting both expected_version and expected_revision_id preserves last-write-wins
        lww = await client_b.put(
            f"/api/sequences/{seq_id}",
            json={"name": "pET28a-sfGFP_LWW"},
        )
        assert lww.status_code == 200, lww.text
        v4 = lww.json()
        assert v4["version"] == 4
        assert v4["name"] == "pET28a-sfGFP_LWW"
        assert isinstance(v4["current_revision_id"], str) and v4["current_revision_id"] != v3["current_revision_id"]
