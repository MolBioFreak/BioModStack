from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

API_ROOT = Path(__file__).resolve().parents[1]
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from database import Base, Design, Job  # noqa: E402
from routers import jobs as jobs_router  # noqa: E402


@pytest.mark.asyncio
async def test_recent_job_groups_page_by_group_with_whole_batch_counts(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'job-groups.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    base = datetime(2026, 12, 16, 3, 0, 0)

    async with session_factory() as session:
        jobs: list[Job] = []
        # Newest: a 120-job batch that would fill a 100-job page on its own.
        statuses = ["running"] * 5 + ["queued"] * 11 + ["completed"] * 44 + ["cancelled"] * 60
        for index, status in enumerate(statuses):
            jobs.append(Job(id=f"w5-{index:03d}", name=f"w5_{index:03d}", status=status, model_id="protenix",
                            mode="complex", params={}, batch_id="batch-w5", batch_name="Wave 5",
                            created_at=base - timedelta(seconds=index)))
        # Unbatched __mN siblings fold into one family row.
        for offset, suffix in enumerate(["m5", "m4", "m3", "m2"]):
            jobs.append(Job(id=f"fam-{suffix}", name=f"myo_frust__noCaM__{suffix}", status="completed",
                            model_id="pytorch_frustratometer", mode="analyze", params={},
                            created_at=base - timedelta(minutes=10, seconds=offset)))
        jobs.append(Job(id="solo-1", name="single structure", status="failed", model_id="boltz2",
                        mode="predict", params={}, created_at=base - timedelta(minutes=20)))
        jobs.append(Job(id="older-batch-1", name="w4_a", status="completed", model_id="protenix", mode="complex",
                        params={}, batch_id="batch-w4", batch_name="Wave 4", created_at=base - timedelta(minutes=30)))
        session.add_all(jobs)
        session.add_all([Design(id=f"d-{i}", job_id="w5-020", name=f"d{i}", pdb_path=f"d{i}.pdb") for i in range(25)])
        session.add_all([Design(id=f"e-{i}", job_id="solo-1", name=f"e{i}", pdb_path=f"e{i}.pdb") for i in range(3)])
        await session.commit()

    async def override_get_session():
        async with session_factory() as session:
            yield session

    app = FastAPI()
    app.dependency_overrides[jobs_router.get_session] = override_get_session
    app.include_router(jobs_router.router, prefix="/api/jobs")
    client = TestClient(app)

    response = client.get("/api/jobs/groups", params={"limit": 3})
    assert response.status_code == 200
    body = response.json()
    assert body["total_groups"] == 4
    assert body["total_jobs"] == 126
    kinds = [(group["kind"], group["name"], group["job_count"]) for group in body["groups"]]
    assert kinds == [("batch", "Wave 5", 120), ("family", "myo_frust__noCaM", 4), ("job", "single structure", 1)]

    wave5 = body["groups"][0]
    assert wave5["key"] == "batch:batch-w5"
    assert wave5["status_counts"] == {"running": 5, "queued": 11, "completed": 44, "cancelled": 60}
    assert wave5["design_count"] == 25
    assert (wave5["output_count"], wave5["output_kind"]) == (25, "design")
    assert wave5["job_ids"] is None

    family = body["groups"][1]
    assert family["key"] == "family:fam-m2"
    assert family["job_ids"] == ["fam-m5", "fam-m4", "fam-m3", "fam-m2"]
    assert (family["output_count"], family["output_kind"]) == (4, "frustration result")

    single = body["groups"][2]
    assert single["job"]["id"] == "solo-1"
    assert single["design_count"] == 3

    second_page = client.get("/api/jobs/groups", params={"limit": 3, "offset": 3}).json()
    assert [group["name"] for group in second_page["groups"]] == ["Wave 4"]

    # Status filters apply to members before grouping.
    running = client.get("/api/jobs/groups", params={"status": "running"}).json()
    assert [(group["name"], group["job_count"]) for group in running["groups"]] == [("Wave 5", 5)]

    # Batch drawer: bounded member page that hides cancelled rows before counting.
    drawer = client.get("/api/jobs", params={"batch_id": "batch-w5", "exclude_cancelled": "true",
                                             "limit": 10, "summary": "true"})
    assert drawer.status_code == 200
    drawer_body = drawer.json()
    assert drawer_body["total"] == 60
    assert len(drawer_body["jobs"]) == 10
    assert all(job["status"] != "cancelled" for job in drawer_body["jobs"])
