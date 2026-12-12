"""RCSB cache, mmCIF fallback, and multi-format serving tests."""
from __future__ import annotations

import asyncio
import importlib

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient


def _reload_rcsb(tmp_path, monkeypatch):
    import paths
    from routers import rcsb

    cache = tmp_path / "analysis_cache"
    monkeypatch.setattr(paths, "get_analysis_cache_dir", lambda: cache)
    importlib.reload(rcsb)
    return paths, rcsb, cache


def test_rcsb_cache_is_external_and_created_only_on_write(tmp_path, monkeypatch):
    paths, rcsb, cache = _reload_rcsb(tmp_path, monkeypatch)
    try:
        assert rcsb.RCSB_CACHE_DIR == cache / "rcsb"
        assert not cache.exists()
        assert asyncio.run(rcsb.list_cached())["cached"] == []

        class Response:
            status_code = 200
            content = b"REMARK offline cache fixture\nEND\n"

            def raise_for_status(self):
                pass

        class Client:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def get(self, url):
                return Response()

        monkeypatch.setattr(rcsb.httpx, "AsyncClient", Client)
        result = asyncio.run(rcsb.fetch_pdb("1ABC"))
        assert result["cached"] is False
        assert result["path"] == "analysis_cache/rcsb/1abc.pdb"
        assert result["format"] == "pdb"
        assert result["filename"] == "1ABC.pdb"
        assert result["url"] == "/api/rcsb/1ABC/file?format=pdb"
        assert paths.resolve_allowed_path(result["path"]).read_bytes() == Response.content
        assert asyncio.run(rcsb.fetch_pdb("1ABC"))["cached"] is True
        assert asyncio.run(rcsb.list_cached())["count"] == 1
        assert asyncio.run(rcsb.delete_cached("1ABC"))["success"]
    finally:
        monkeypatch.undo()
        importlib.reload(rcsb)


def test_rcsb_auto_falls_back_to_mmcif_on_pdb_404(tmp_path, monkeypatch):
    paths, rcsb, _ = _reload_rcsb(tmp_path, monkeypatch)
    requested_urls: list[str] = []
    cif_payload = b"data_8XYZ\n_entry.id 8XYZ\n#\n"

    class FakeResponse:
        def __init__(self, status_code: int, content: bytes):
            self.status_code = status_code
            self.content = content

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"unexpected {self.status_code}")

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url):
            requested_urls.append(url)
            if url.endswith(".pdb"):
                return FakeResponse(404, b"Not Found")
            if url.endswith(".cif"):
                return FakeResponse(200, cif_payload)
            return FakeResponse(404, b"")

    try:
        monkeypatch.setattr(rcsb.httpx, "AsyncClient", FakeClient)
        result = asyncio.run(rcsb.fetch_pdb("8xyz"))
        assert requested_urls == [
            f"{rcsb.RCSB_BASE_URL}/8XYZ.pdb",
            f"{rcsb.RCSB_BASE_URL}/8XYZ.cif",
        ]
        assert result["cached"] is False
        assert result["pdb_id"] == "8XYZ"
        assert result["format"] == "mmcif"
        assert result["filename"] == "8XYZ.cif"
        assert result["url"] == "/api/rcsb/8XYZ/file?format=cif"
        assert result["path"] == "analysis_cache/rcsb/8xyz.cif"
        assert paths.resolve_allowed_path(result["path"]).read_bytes() == cif_payload

        # Second auto fetch hits cached mmCIF without hitting network.
        requested_urls.clear()
        cached_hit = asyncio.run(rcsb.fetch_pdb("8XYZ"))
        assert cached_hit["cached"] is True
        assert cached_hit["format"] == "mmcif"
        assert requested_urls == []

        served = asyncio.run(rcsb.serve_cached_pdb("8XYZ"))
        assert served.media_type == "chemical/x-mmcif"
        assert served.filename == "8XYZ.cif"
    finally:
        monkeypatch.undo()
        importlib.reload(rcsb)


def test_rcsb_explicit_formats_coexist_list_serve_and_delete(tmp_path, monkeypatch):
    _, rcsb, _ = _reload_rcsb(tmp_path, monkeypatch)
    pdb_bytes = b"HEADER    TEST\nEND\n"
    cif_bytes = b"data_4I27\n#\n"

    class FakeResponse:
        def __init__(self, content: bytes):
            self.status_code = 200
            self.content = content

        def raise_for_status(self):
            pass

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url):
            return FakeResponse(cif_bytes if url.endswith(".cif") else pdb_bytes)

    try:
        monkeypatch.setattr(rcsb.httpx, "AsyncClient", FakeClient)
        cif_res = asyncio.run(rcsb.fetch_pdb("4I27", format="cif"))
        pdb_res = asyncio.run(rcsb.fetch_pdb("4I27", format="pdb"))

        assert cif_res["format"] == "mmcif"
        assert cif_res["filename"] == "4I27.cif"
        assert cif_res["url"] == "/api/rcsb/4I27/file?format=cif"
        assert pdb_res["format"] == "pdb"
        assert pdb_res["filename"] == "4I27.pdb"
        assert pdb_res["url"] == "/api/rcsb/4I27/file?format=pdb"

        listed = asyncio.run(rcsb.list_cached())
        assert listed["count"] == 2
        by_filename = {entry["filename"]: entry for entry in listed["cached"]}
        assert set(by_filename.keys()) == {"4I27.cif", "4I27.pdb"}
        assert by_filename["4I27.cif"]["format"] == "mmcif"
        assert by_filename["4I27.pdb"]["format"] == "pdb"

        # Serving with auto prefers .pdb for legacy parity when both exist.
        app = FastAPI()
        app.include_router(rcsb.router, prefix="/api/rcsb")
        client = TestClient(app)

        r_auto = client.get("/api/rcsb/4I27/file")
        assert r_auto.status_code == 200
        assert r_auto.headers["content-type"].startswith("chemical/x-pdb")
        assert 'filename="4I27.pdb"' in r_auto.headers["content-disposition"]
        assert r_auto.content == pdb_bytes

        r_cif = client.get("/api/rcsb/4I27/file", params={"format": "cif"})
        assert r_cif.status_code == 200
        assert r_cif.headers["content-type"].startswith("chemical/x-mmcif")
        assert 'filename="4I27.cif"' in r_cif.headers["content-disposition"]
        assert r_cif.content == cif_bytes

        # Delete only pdb; cif must remain and auto now serves cif.
        del_pdb = client.delete("/api/rcsb/4I27", params={"format": "pdb"})
        assert del_pdb.status_code == 200
        assert asyncio.run(rcsb.list_cached())["count"] == 1

        r_auto_after = client.get("/api/rcsb/4I27/file")
        assert r_auto_after.status_code == 200
        assert r_auto_after.headers["content-type"].startswith("chemical/x-mmcif")
        assert r_auto_after.content == cif_bytes

        # Delete with format omitted removes remaining cached files.
        del_all = client.delete("/api/rcsb/4I27")
        assert del_all.status_code == 200
        assert asyncio.run(rcsb.list_cached())["count"] == 0

        # Deleting when neither exists returns 404.
        del_missing = client.delete("/api/rcsb/4I27")
        assert del_missing.status_code == 404
    finally:
        monkeypatch.undo()
        importlib.reload(rcsb)


def test_rcsb_invalid_format_returns_400(tmp_path, monkeypatch):
    _, rcsb, _ = _reload_rcsb(tmp_path, monkeypatch)
    try:
        with pytest.raises(HTTPException) as exc1:
            asyncio.run(rcsb.fetch_pdb("1ABC", format="mmcif"))
        assert exc1.value.status_code == 400

        with pytest.raises(HTTPException) as exc2:
            asyncio.run(rcsb.serve_cached_pdb("1ABC", format="xyz"))
        assert exc2.value.status_code == 400

        with pytest.raises(HTTPException) as exc3:
            asyncio.run(rcsb.delete_cached("1ABC", format="auto"))
        assert exc3.value.status_code == 400
    finally:
        monkeypatch.undo()
        importlib.reload(rcsb)


def test_rcsb_auto_returns_404_when_both_pdb_and_cif_missing(tmp_path, monkeypatch):
    _, rcsb, _ = _reload_rcsb(tmp_path, monkeypatch)
    requested_urls: list[str] = []

    class MissingResponse:
        status_code = 404
        content = b"Not Found"

        def raise_for_status(self):
            raise AssertionError("404 should be handled before raise_for_status")

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url):
            requested_urls.append(url)
            return MissingResponse()

    try:
        monkeypatch.setattr(rcsb.httpx, "AsyncClient", FakeClient)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(rcsb.fetch_pdb("9ZZZ"))
        assert exc.value.status_code == 404
        assert requested_urls == [
            f"{rcsb.RCSB_BASE_URL}/9ZZZ.pdb",
            f"{rcsb.RCSB_BASE_URL}/9ZZZ.cif",
        ]
    finally:
        monkeypatch.undo()
        importlib.reload(rcsb)
