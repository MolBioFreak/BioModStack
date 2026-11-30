"""
RCSB PDB Fetcher - Download, cache, and search PDB structures from RCSB.
"""

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel
from pathlib import Path
from typing import Optional, List
from datetime import datetime, timezone
import httpx
import logging
import json
import os
import time

logger = logging.getLogger(__name__)

from paths import get_analysis_cache_dir, to_allowed_relative
from services.rcsb_cache import (
    RCSB_BASE_URL,
    RCSB_SEARCH_URL,
    get_cache_timestamps as _get_cache_timestamps,
    isoformat_timestamp as _isoformat_timestamp,
    metadata_path as _metadata_path,
    touch_last_used as _touch_last_used,
    write_cache_metadata as _write_cache_metadata,
)

RCSB_CACHE_DIR = get_analysis_cache_dir() / "rcsb"
_VALID_FETCH_FORMATS = {"auto", "cif", "pdb"}
_VALID_EXPLICIT_FORMATS = {"cif", "pdb"}

router = APIRouter()


def _normalize_fetch_format(format_value: str) -> str:
    normalized = format_value.strip().lower() if isinstance(format_value, str) else ""
    if normalized not in _VALID_FETCH_FORMATS:
        raise HTTPException(
            status_code=400,
            detail="Invalid format; expected one of 'auto', 'cif', or 'pdb'",
        )
    return normalized


def _normalize_pdb_id(pdb_id: str, *, require_four_chars: bool = False) -> str:
    normalized = pdb_id.upper().strip()
    if require_four_chars and len(normalized) != 4:
        raise HTTPException(status_code=400, detail="PDB ID must be 4 characters")
    if not normalized or not normalized.isalnum():
        raise HTTPException(status_code=400, detail="Invalid PDB ID")
    return normalized


def _cache_path_for_format(pdb_id: str, fmt: str) -> Path:
    ext = ".cif" if fmt == "cif" else ".pdb"
    return RCSB_CACHE_DIR / f"{pdb_id.lower()}{ext}"


def _cached_entry(cache_path: Path, pdb_id: str) -> dict:
    stat = cache_path.stat()
    cached_at, last_used_at = _get_cache_timestamps(cache_path)
    is_cif = cache_path.suffix.lower() in {".cif", ".mmcif"}
    query_fmt = "cif" if is_cif else "pdb"
    api_fmt = "mmcif" if is_cif else "pdb"
    ext = ".cif" if is_cif else ".pdb"
    return {
        "pdb_id": pdb_id,
        "path": to_allowed_relative(cache_path),
        "url": f"/api/rcsb/{pdb_id}/file?format={query_fmt}",
        "format": api_fmt,
        "filename": f"{pdb_id}{ext}",
        "size_bytes": stat.st_size,
        "cached_at": cached_at,
        "last_used_at": last_used_at,
    }


# ============================================================================
# SEARCH ROUTE - MUST BE BEFORE /{pdb_id} TO AVOID ROUTE CONFLICT
# ============================================================================

# Response models for search
class SearchResult(BaseModel):
    pdb_id: str
    title: str
    resolution: Optional[float] = None
    organism: Optional[str] = None
    method: Optional[str] = None
    release_date: Optional[str] = None


class SearchResponse(BaseModel):
    results: List[SearchResult]
    total_count: int
    query: str


@router.get("/search")
async def search_rcsb(
    q: str = Query(..., description="Search query (keywords, organism, etc.)"),
    max_results: int = Query(20, ge=1, le=100, description="Maximum results to return")
):
    """
    Search RCSB for structures by keywords.
    
    Examples:
    - "terminal deoxynucleotidyl transferase"
    - "myosin motor domain"
    - "DNA polymerase human"
    
    Returns matching PDB entries with metadata.
    """
    if len(q) < 2:
        raise HTTPException(status_code=400, detail="Query must be at least 2 characters")
    
    # Build RCSB search query
    # Using full-text search across multiple fields
    search_query = {
        "query": {
            "type": "terminal",
            "service": "full_text",
            "parameters": {
                "value": q
            }
        },
        "request_options": {
            "paginate": {
                "start": 0,
                "rows": max_results
            },
            "results_content_type": ["experimental"],
            "sort": [
                {
                    "sort_by": "score",
                    "direction": "desc"
                }
            ]
        },
        "return_type": "entry"
    }
    
    logger.info(f"[RCSB] Searching for: {q}")
    
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                RCSB_SEARCH_URL,
                json=search_query,
                headers={"Content-Type": "application/json"}
            )
            
            if response.status_code != 200:
                logger.warning(f"[RCSB] Search failed: {response.status_code} - {response.text[:200]}")
                return SearchResponse(results=[], total_count=0, query=q)
            
            data = response.json()
            total_count = data.get("total_count", 0)
            result_set = data.get("result_set", [])
            
            # Extract PDB IDs
            pdb_ids = [r.get("identifier", "").upper() for r in result_set]
            
            if not pdb_ids:
                return SearchResponse(results=[], total_count=0, query=q)
            
            # Fetch metadata for each PDB
            results = []
            for pdb_id in pdb_ids[:max_results]:
                try:
                    metadata = await _fetch_pdb_metadata(client, pdb_id)
                    if metadata:
                        results.append(metadata)
                except Exception as e:
                    logger.warning(f"[RCSB] Failed to fetch metadata for {pdb_id}: {e}")
                    # Add basic result anyway
                    results.append(SearchResult(pdb_id=pdb_id, title=pdb_id))
            
            return SearchResponse(
                results=results,
                total_count=total_count,
                query=q
            )
            
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="RCSB search timed out")
    except Exception as e:
        logger.error(f"[RCSB] Search error: {e}")
        raise HTTPException(status_code=502, detail=f"RCSB search failed: {str(e)}")


# ============================================================================
# LIST CACHED - ALSO BEFORE /{pdb_id}
# ============================================================================

@router.get("")
async def list_cached():
    """List all cached RCSB structure files (.pdb and .cif)."""
    cached = []

    if RCSB_CACHE_DIR.exists():
        structure_files = sorted(
            [*RCSB_CACHE_DIR.glob("*.pdb"), *RCSB_CACHE_DIR.glob("*.cif")],
            key=lambda p: p.name,
        )
        for structure_file in structure_files:
            pdb_id = structure_file.stem.upper()
            cached.append(_cached_entry(structure_file, pdb_id))

    return {
        "cached": cached,
        "count": len(cached),
        "cache_dir": str(RCSB_CACHE_DIR),
    }


# ============================================================================
# PARAMETERIZED ROUTES - AFTER STATIC ROUTES
# ============================================================================

@router.get("/{pdb_id}/file")
async def serve_cached_pdb(pdb_id: str, format: str = "auto"):
    """Serve a cached PDB or mmCIF file for Mol* viewer."""
    pdb_id = _normalize_pdb_id(pdb_id)
    requested_format = _normalize_fetch_format(format)

    if requested_format == "pdb":
        cache_path = _cache_path_for_format(pdb_id, "pdb")
    elif requested_format == "cif":
        cache_path = _cache_path_for_format(pdb_id, "cif")
    else:
        pdb_path = _cache_path_for_format(pdb_id, "pdb")
        cif_path = _cache_path_for_format(pdb_id, "cif")
        cache_path = pdb_path if pdb_path.exists() else cif_path

    if not cache_path.exists():
        raise HTTPException(status_code=404, detail=f"PDB {pdb_id} not cached. Fetch it first.")

    _touch_last_used(cache_path)

    is_cif = cache_path.suffix.lower() in {".cif", ".mmcif"}
    return FileResponse(
        path=cache_path,
        media_type="chemical/x-mmcif" if is_cif else "chemical/x-pdb",
        filename=f"{pdb_id}.cif" if is_cif else f"{pdb_id}.pdb",
    )


@router.get("/{pdb_id}")
async def fetch_pdb(pdb_id: str, force: bool = False, format: str = "auto"):
    """
    Fetch a PDB or mmCIF structure from RCSB and cache it locally.

    Args:
        pdb_id: 4-character PDB ID (e.g., '1KEJ', '4I27', '8XYZ')
        force: If True, re-download even if cached
        format: 'auto' (try PDB, fall back to mmCIF on 404), 'cif', or 'pdb'

    Returns:
        Structure metadata and local file path
    """
    pdb_id = _normalize_pdb_id(pdb_id, require_four_chars=True)
    requested_format = _normalize_fetch_format(format)

    # Check cache when not forcing a refresh
    if not force:
        cache_candidates = (
            ["pdb", "cif"] if requested_format == "auto" else [requested_format]
        )
        for candidate_fmt in cache_candidates:
            candidate_path = _cache_path_for_format(pdb_id, candidate_fmt)
            if candidate_path.exists():
                logger.info(f"[RCSB] Using cached structure ({candidate_fmt}): {pdb_id}")
                _touch_last_used(candidate_path)
                return {
                    "cached": True,
                    **_cached_entry(candidate_path, pdb_id),
                }

    download_candidates = (
        ["pdb", "cif"] if requested_format == "auto" else [requested_format]
    )

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            for idx, candidate_fmt in enumerate(download_candidates):
                ext = ".cif" if candidate_fmt == "cif" else ".pdb"
                url = f"{RCSB_BASE_URL}/{pdb_id}{ext}"
                logger.info(f"[RCSB] Downloading {candidate_fmt.upper()} from: {url}")
                response = await client.get(url)

                if response.status_code == 404:
                    if idx + 1 < len(download_candidates):
                        logger.info(f"[RCSB] {pdb_id}{ext} not found (404); trying fallback format")
                        continue
                    raise HTTPException(status_code=404, detail=f"PDB {pdb_id} not found on RCSB")

                response.raise_for_status()

                # Importing the router never mutates source or data.
                RCSB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                cache_path = _cache_path_for_format(pdb_id, candidate_fmt)
                cache_path.write_bytes(response.content)
                now_iso = _isoformat_timestamp(time.time())
                _write_cache_metadata(cache_path, cached_at=now_iso, last_used_at=now_iso)
                logger.info(f"[RCSB] Cached {pdb_id} ({candidate_fmt}) to {cache_path}")

                return {
                    "cached": False,
                    **_cached_entry(cache_path, pdb_id),
                }

    except httpx.HTTPStatusError as e:
        raise HTTPException(status_code=502, detail=f"RCSB fetch failed: {e}")
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="RCSB fetch timed out")

    raise HTTPException(status_code=404, detail=f"PDB {pdb_id} not found on RCSB")


@router.delete("/{pdb_id}")
async def delete_cached(pdb_id: str, format: Optional[str] = None):
    """Remove cached PDB and/or mmCIF files for a PDB ID."""
    pdb_id = _normalize_pdb_id(pdb_id)

    if format is not None:
        requested_format = format.strip().lower() if isinstance(format, str) else ""
        if requested_format not in _VALID_EXPLICIT_FORMATS:
            raise HTTPException(
                status_code=400,
                detail="Invalid format; expected 'cif' or 'pdb'",
            )
        targets = [_cache_path_for_format(pdb_id, requested_format)]
    else:
        targets = [
            _cache_path_for_format(pdb_id, "pdb"),
            _cache_path_for_format(pdb_id, "cif"),
        ]

    existing = [path for path in targets if path.exists()]
    if not existing:
        raise HTTPException(status_code=404, detail=f"PDB {pdb_id} not in cache")

    for cache_path in existing:
        cache_path.unlink()
        metadata_path = _metadata_path(cache_path)
        if metadata_path.exists():
            metadata_path.unlink()
    logger.info(f"[RCSB] Deleted cached structure(s) for {pdb_id}: {[p.name for p in existing]}")

    return {"deleted": pdb_id, "deleted_files": [p.name for p in existing], "success": True}


# ============================================================================
# HELPER FUNCTIONS
# ============================================================================

async def _fetch_pdb_metadata(client: httpx.AsyncClient, pdb_id: str) -> Optional[SearchResult]:
    """Fetch metadata for a single PDB entry from RCSB GraphQL API."""
    graphql_url = "https://data.rcsb.org/graphql"
    
    query = """
    query ($id: String!) {
        entry(entry_id: $id) {
            struct { title }
            exptl { method }
            rcsb_entry_info {
                resolution_combined
            }
            rcsb_accession_info {
                initial_release_date
            }
            polymer_entities {
                rcsb_entity_source_organism {
                    scientific_name
                }
            }
        }
    }
    """
    
    try:
        response = await client.post(
            graphql_url,
            json={"query": query, "variables": {"id": pdb_id}},
            headers={"Content-Type": "application/json"},
            timeout=5.0
        )
        
        if response.status_code != 200:
            return None
            
        data = response.json()
        entry = data.get("data", {}).get("entry", {})
        
        if not entry:
            return None
        
        # Extract organism from first polymer entity
        organism = None
        polymer_entities = entry.get("polymer_entities", [])
        if polymer_entities:
            sources = polymer_entities[0].get("rcsb_entity_source_organism", [])
            if sources:
                organism = sources[0].get("scientific_name")
        
        # Extract resolution
        resolution = None
        res_info = entry.get("rcsb_entry_info", {})
        if res_info:
            res_combined = res_info.get("resolution_combined")
            if res_combined and len(res_combined) > 0:
                resolution = res_combined[0]
        
        # Extract method
        method = None
        exptl = entry.get("exptl", [])
        if exptl:
            method = exptl[0].get("method")
        
        return SearchResult(
            pdb_id=pdb_id,
            title=entry.get("struct", {}).get("title", pdb_id),
            resolution=resolution,
            organism=organism,
            method=method,
            release_date=entry.get("rcsb_accession_info", {}).get("initial_release_date")
        )
        
    except Exception as e:
        logger.debug(f"[RCSB] Metadata fetch failed for {pdb_id}: {e}")
        return None
