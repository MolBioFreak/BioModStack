"""Exercise the HTTP settings boundary without connecting to a robot."""
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from routers.bioxp.calibration import router
from routers.bioxp.dependencies import get_bioxp_runtime, require_bioxp_mutation_access


@pytest.mark.asyncio
async def test_lld_size_patch_and_numeric_readback():
    state = {"filtered_tips": False, "filtered_tips_by_type": {"200": False},
             "profiles": {"50": {"filtered": {"threshold_adc": 200}}}}
    writes = []

    async def read(route, *, expected_generation):
        assert (route, expected_generation) == ("lld_profiles", 5)
        return state

    async def write(route, *, expected_generation, require_fresh, json_data):
        assert (route, expected_generation, require_fresh) == ("save_lld_profile", 5, False)
        writes.append(json_data)
        state["filtered_tips_by_type"].update(json_data.get("filtered_tips_by_type", {}))
        if "threshold_adc" in json_data:
            state["profiles"][str(json_data["tip_type"])][json_data["kind"]]["threshold_adc"] = json_data["threshold_adc"]
        return state

    app = FastAPI()
    app.include_router(router, prefix="/api/bioxp")
    connection = SimpleNamespace(request_active_v2_query=read, request_active=write)
    app.dependency_overrides[get_bioxp_runtime] = lambda: SimpleNamespace(connection=connection)
    app.dependency_overrides[require_bioxp_mutation_access] = lambda: None
    path = "/api/bioxp/lld-profiles"
    generation = {"expected_connection_generation": 5}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://isolated.test") as client:
        assert (await client.get(path, params=generation)).json()["filtered_tips_by_type"] == {"200": False}
        selection = {"filtered_tips_by_type": {"50": True}}
        numeric = {"tip_type": 50, "kind": "filtered", "threshold_adc": 120}
        for body in (selection, numeric):
            response = await client.put(path, json={**generation, **body})
            assert response.status_code == 200, response.text
            assert response.json()["filtered_tips_by_type"] == {"50": True, "200": False}
            assert writes[-1] == body
        result = (await client.get(path, params=generation)).json()
        assert result["filtered_tips_by_type"] == {"50": True, "200": False}
        assert result["profiles"]["50"]["filtered"]["threshold_adc"] == 120
        for invalid in ({"20": True}, {"50": "false"}):
            assert (await client.put(path, json={**generation, "filtered_tips_by_type": invalid})).status_code == 422
        assert writes == [selection, numeric]
