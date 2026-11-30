"""HTTP readback and hidden permanent-delete custody tests for component:* child jobs."""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

API_ROOT = Path(__file__).resolve().parents[1]
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from database import Base, Job  # noqa: E402
from routers import jobs as jobs_router  # noqa: E402


@pytest.mark.asyncio
async def test_component_child_job_readback_and_hidden_delete_custody(tmp_path: Path) -> None:
    from urllib.parse import quote

    db_path = tmp_path / 'component_visibility.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    parent_id = 'f018d931-941a-4c5c-a5b8-b5be74ef14b1'
    comp_valid = 'component:ec2d2a4ef6539795ac7611d0ac1f5c879eb478bb3c725a4555025fdf543fafc7'
    comp_typo = 'component:ec2d2a4ef6539795ac611d0ac1f5c879eb478bb3c725a4555025fdf543fafc7'
    comp_ordinal = 'component:009118a911de21d6a9f2ade457a8b09a73978ff5793b80c1ec5edcf350bf5fd9:0'
    comp_explicit_false = 'component:ff20f2771504fdf4f192f342f575f9e299272cecefa521e8765d7a4e9209e34c'
    comp_hidden = 'component:deadbeef00000000000000000000000000000000000000000000000000000001'
    root_hidden = 'hidden-root-delete-custody'

    async with factory() as session:
        session.add_all([
            Job(id=parent_id, name='Boltz2 Parent', model_id='boltz2', mode='predict',
                status='completed', params={'run_frustratometer': True},
                created_at=datetime(2026, 11, 30, 20, 23, 53)),
            Job(id=comp_valid, name='PyTorch Frustratometer (cand 1)',
                model_id='pytorch_frustratometer', mode='analyze', status='completed',
                parent_job_id=parent_id, lineage_root_job_id=parent_id,
                child_stage='pytorch_frustratometer', params={'modes': ['singleresidue']},
                created_at=datetime(2026, 11, 30, 20, 24, 54)),
            Job(id=comp_ordinal, name='PyTorch Frustratometer (ordinal)',
                model_id='pytorch_frustratometer', mode='analyze', status='completed',
                parent_job_id=parent_id, lineage_root_job_id=parent_id,
                child_stage='pytorch_frustratometer', params=None,
                created_at=datetime(2026, 11, 30, 20, 24, 55)),
            Job(id=comp_explicit_false, name='PyTorch Frustratometer (explicit false)',
                model_id='pytorch_frustratometer', mode='analyze', status='completed',
                parent_job_id=parent_id, lineage_root_job_id=parent_id,
                child_stage='pytorch_frustratometer', params={'permanent_delete_cleanup': False},
                created_at=datetime(2026, 11, 30, 20, 24, 56)),
            Job(id=comp_hidden, name='Hidden Component Delete Custody',
                model_id='pytorch_frustratometer', mode='analyze', status='cancelled',
                parent_job_id=None, child_stage='pytorch_frustratometer',
                params={'permanent_delete_cleanup': True},
                created_at=datetime(2026, 11, 30, 20, 24, 57)),
            Job(id=root_hidden, name='Hidden Root Delete Custody',
                model_id='boltz2', mode='predict', status='cancelled',
                parent_job_id=None, params={'permanent_delete_cleanup': True},
                created_at=datetime(2026, 11, 30, 20, 24, 58)),
        ])
        await session.commit()

    async def override():
        async with factory() as session:
            yield session

    app = FastAPI()
    app.dependency_overrides[jobs_router.get_session] = override
    app.include_router(jobs_router.router, prefix='/api/jobs')

    with TestClient(app) as client:
        # Visible completed component:* child jobs are readable via raw colon and %3A.
        for cid in (comp_valid, comp_ordinal, comp_explicit_false):
            for encoded_id in (cid, quote(cid, safe='')):
                resp = client.get(f'/api/jobs/{encoded_id}')
                assert resp.status_code == 200, (cid, encoded_id, resp.text)
                body = resp.json()
                assert body['id'] == cid
                assert body['parent_job_id'] == parent_id
                assert body['child_stage'] == 'pytorch_frustratometer'
                assert body['status'] == 'completed'
            stages_resp = client.get(f'/api/jobs/{cid}/stages')
            assert stages_resp.status_code == 200
            assert stages_resp.json()['job_id'] == cid
            nav_resp = client.get(f'/api/jobs/{cid}', params={'projection': 'binder_navigation'})
            assert nav_resp.status_code == 200
            assert nav_resp.json()['id'] == cid

        # Missing/typoed component:* ID returns 404.
        typo_resp = client.get(f'/api/jobs/{comp_typo}')
        assert typo_resp.status_code == 404
        assert typo_resp.json()['detail'] == 'Job not found'

        # Hidden permanent_delete_cleanup=True rows stay invisible on every public route.
        for hid in (comp_hidden, root_hidden):
            for encoded_id in (hid, quote(hid, safe='')):
                assert client.get(f'/api/jobs/{encoded_id}').status_code == 404
                assert client.get(f'/api/jobs/{encoded_id}/stages').status_code == 404
                assert client.get(f'/api/jobs/{encoded_id}', params={'projection': 'binder_navigation'}).status_code == 404

        # Default list shows only visible root jobs; include_children exposes visible component children only.
        roots = client.get('/api/jobs', params={'summary': 'true', 'limit': 20})
        assert roots.status_code == 200
        assert [row['id'] for row in roots.json()['jobs']] == [parent_id]

        for summary_flag in ('true', 'false'):
            with_children = client.get('/api/jobs', params={'summary': summary_flag, 'include_children': 'true', 'limit': 20})
            assert with_children.status_code == 200
            ids = {row['id'] for row in with_children.json()['jobs']}
            assert ids == {parent_id, comp_valid, comp_ordinal, comp_explicit_false}
            assert comp_hidden not in ids and root_hidden not in ids

    await engine.dispose()
