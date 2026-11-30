"""Unified read-only structure source indexing across Design, JobArtifact, and CM artifacts."""
from __future__ import annotations

import asyncio
import os
import stat as stat_mod
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import HTTPException
from fastapi.responses import FileResponse
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

import paths
from database import (
    ConformationalMappingArtifact,
    ConformationalMappingRequest,
    Design,
    Job,
    JobArtifact,
)
from services.job_control import visible_job_clause

STRUCTURE_EXTENSIONS = frozenset({".cif", ".mmcif", ".pdb"})
VALID_SOURCE_KINDS = frozenset({"design", "job_artifact", "cm_artifact"})


def _structure_path_filter(column):
    lowered = func.lower(column)
    return and_(
        column.is_not(None),
        or_(
            lowered.like("%.cif"),
            lowered.like("%.mmcif"),
            lowered.like("%.pdb"),
        ),
    )


def structure_format_from_path(path: Path) -> Optional[str]:
    suffix = path.suffix.lower()
    if suffix in {".cif", ".mmcif"}:
        return "mmcif"
    if suffix == ".pdb":
        return "pdb"
    return None


def structure_media_type(fmt: str) -> str:
    return "chemical/x-mmcif" if fmt == "mmcif" else "chemical/x-pdb"


def _resolve_allowed_structure_path(raw_path: Optional[str], *, strict: bool = False) -> Optional[Path]:
    text = str(raw_path or "").strip()
    if not text:
        if strict:
            raise ValueError("Empty structure path")
        return None
    candidate = Path(text)
    try:
        if candidate.is_absolute():
            runtime_resolved = paths.resolve_runtime_data_path(candidate)
            rel = paths.to_allowed_relative(runtime_resolved)
            return paths.resolve_allowed_path(rel)
        return paths.resolve_allowed_path(text)
    except ValueError:
        if strict:
            raise
        return None


class _StructurePathBatchResolver:
    """Invocation-local batch resolver that reads allowed roots once and caches dir realpaths."""

    def __init__(self) -> None:
        raw_roots = paths.get_allowed_roots()
        self._roots_by_key: dict[str, Path] = {
            key: root.resolve() for key, root in raw_roots.items()
        }
        self._allowed_prefixes: tuple[tuple[str, str], ...] = tuple(
            (root_str if root_str.endswith(os.sep) else root_str + os.sep, root_str)
            for root_str in (str(p) for p in self._roots_by_key.values())
        )
        self._dir_realpath_cache: dict[str, str] = {}
        self._alias_initialized = False
        self._host_mappings: list[tuple[str, str]] = []
        self._current_data_root_str: str = ""
        self._alias_root_prefixes: list[tuple[str, str]] = []

    def _is_under_allowed(self, real_path: str) -> bool:
        for prefix, exact in self._allowed_prefixes:
            if real_path.startswith(prefix) or real_path == exact:
                return True
        return False

    def _realpath_dir(self, directory: str) -> str:
        cached = self._dir_realpath_cache.get(directory)
        if cached is not None:
            return cached
        resolved = os.path.realpath(directory)
        self._dir_realpath_cache[directory] = resolved
        return resolved

    def _init_alias_roots(self) -> None:
        if self._alias_initialized:
            return
        self._alias_initialized = True
        if os.getenv("BMS_HOST_DATA"):
            from biomodstack_runtime_profile import core_runtime_path_mappings
            mappings = sorted(
                core_runtime_path_mappings(paths._runtime_paths(), os.environ),
                key=lambda pair: len(pair[1]),
                reverse=True,
            )
            self._host_mappings = [
                (str(Path(internal)), str(Path(host))) for internal, host in mappings
            ]
        current_data_root = paths.get_data_root().resolve()
        self._current_data_root_str = str(current_data_root)
        alias_roots: list[Path] = [current_data_root]
        container_state_path = str(paths._runtime_paths().get("container_state_path") or "").strip()
        if container_state_path:
            alias_roots.append(Path(container_state_path).expanduser().resolve())
        alias_roots.extend(root.expanduser().resolve() for root in paths._candidate_data_roots())
        seen: set[str] = {self._current_data_root_str}
        for root in alias_roots:
            key = str(root)
            if key in seen:
                continue
            seen.add(key)
            prefix = key if key.endswith(os.sep) else key + os.sep
            self._alias_root_prefixes.append((prefix, key))

    def _remap_missing_abs(self, real_candidate: str) -> Optional[str]:
        self._init_alias_roots()
        for internal, host in self._host_mappings:
            host_pref = host if host.endswith(os.sep) else host + os.sep
            if real_candidate.startswith(host_pref):
                rel = real_candidate[len(host_pref):]
                return os.path.realpath(os.path.join(internal, rel))
        for alias_pref, _ in self._alias_root_prefixes:
            if real_candidate.startswith(alias_pref):
                rel = real_candidate[len(alias_pref):]
                remapped = os.path.realpath(os.path.join(self._current_data_root_str, rel))
                if os.path.isfile(remapped):
                    return remapped
        return None

    def resolve_existing(self, raw_path: Optional[str]) -> Optional[tuple[Path, str, os.stat_result]]:
        text = str(raw_path or "").strip()
        if not text:
            return None
        lower_text = text.lower()
        if lower_text.endswith(".cif") or lower_text.endswith(".mmcif"):
            fmt = "mmcif"
        elif lower_text.endswith(".pdb"):
            fmt = "pdb"
        else:
            return None

        if text.startswith("~"):
            text = os.path.expanduser(text)

        if os.path.isabs(text):
            parent, base = os.path.split(text)
            if not base or base in {".", ".."}:
                return None
            rparent = self._realpath_dir(parent)
            cand = os.path.join(rparent, base)
            try:
                st = os.lstat(cand)
            except OSError:
                remapped = self._remap_missing_abs(cand)
                if remapped is None:
                    return None
                try:
                    st = os.stat(remapped)
                except OSError:
                    return None
                if not stat_mod.S_ISREG(st.st_mode) or not self._is_under_allowed(remapped):
                    return None
                resolved_path = Path(remapped)
                fmt_resolved = structure_format_from_path(resolved_path)
                if fmt_resolved is None:
                    return None
                return resolved_path, fmt_resolved, st

            if stat_mod.S_ISLNK(st.st_mode):
                cand = os.path.realpath(cand)
                try:
                    st = os.stat(cand)
                except OSError:
                    return None
                if not stat_mod.S_ISREG(st.st_mode) or not self._is_under_allowed(cand):
                    return None
                resolved_path = Path(cand)
                fmt_resolved = structure_format_from_path(resolved_path)
                if fmt_resolved is None:
                    return None
                return resolved_path, fmt_resolved, st

            if not stat_mod.S_ISREG(st.st_mode) or not self._is_under_allowed(cand):
                return None
            return Path(cand), fmt, st

        rel_clean = text.lstrip("/")
        if not rel_clean:
            return None
        parts = Path(rel_clean).parts
        if not parts:
            return None
        root_resolved = self._roots_by_key.get(parts[0])
        if root_resolved is None:
            return None
        joined = str(root_resolved / Path(*parts[1:]))
        parent, base = os.path.split(joined)
        if not base or base in {".", ".."}:
            return None
        rparent = self._realpath_dir(parent)
        cand = os.path.join(rparent, base)
        try:
            st = os.lstat(cand)
        except OSError:
            return None
        if stat_mod.S_ISLNK(st.st_mode):
            cand = os.path.realpath(cand)
            try:
                st = os.stat(cand)
            except OSError:
                return None
        if not stat_mod.S_ISREG(st.st_mode):
            return None
        root_str = str(root_resolved)
        root_pref = root_str if root_str.endswith(os.sep) else root_str + os.sep
        if not (cand.startswith(root_pref) or cand == root_str):
            return None
        resolved_path = Path(cand)
        fmt_resolved = structure_format_from_path(resolved_path)
        if fmt_resolved is None:
            return None
        return resolved_path, fmt_resolved, st


def _collect_structures_by_root(
    candidate_rows: list[tuple[Any, Any]],
    root_by_job_id: dict[str, str],
    allowed_root_ids: Optional[set[str]],
) -> dict[str, dict[str, str]]:
    resolver = _StructurePathBatchResolver()
    structures_by_root: dict[str, dict[str, str]] = {}
    for owner_job_id, raw_path in candidate_rows:
        root_id = root_by_job_id.get(str(owner_job_id))
        if not root_id:
            continue
        if allowed_root_ids is not None and root_id not in allowed_root_ids:
            continue
        entry = resolver.resolve_existing(raw_path)
        if entry is None:
            continue
        resolved, fmt, _st = entry
        structures_by_root.setdefault(root_id, {})[str(resolved)] = fmt
    return structures_by_root


def _datetime_sort_key(value: Optional[datetime]) -> float:
    if value is None:
        return float("-inf")
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc).timestamp()
    return value.astimezone(timezone.utc).timestamp()


def _isoformat_or_none(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return value.isoformat()


def _extract_artifact_role(provenance: Any) -> Optional[str]:
    if not isinstance(provenance, dict):
        return None
    for key in ("role", "semantic_role", "artifact_role"):
        val = provenance.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    native_doc = provenance.get("native_document")
    if isinstance(native_doc, dict):
        for key in ("role", "semantic_role", "kind"):
            val = native_doc.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _download_url(job_id: str, source_kind: str, source_id: str) -> str:
    return (
        f"/api/jobs/{quote(job_id, safe='')}/structure-sources/file"
        f"?source_kind={quote(source_kind, safe='')}&source_id={quote(source_id, safe='')}"
    )


async def _resolve_lineage_job_ids(session: AsyncSession, job_id: str) -> list[str]:
    descendants = (
        select(Job.id)
        .where(Job.id == job_id, visible_job_clause())
        .cte(name="structure_source_lineage", recursive=True)
    )
    descendants = descendants.union(
        select(Job.id)
        .join(descendants, Job.parent_job_id == descendants.c.id)
        .where(visible_job_clause())
    )
    return list((await session.execute(select(descendants.c.id))).scalars())


async def list_structure_source_jobs(
    session: AsyncSession,
    *,
    model_id: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """List visible top-level jobs that own at least one valid structure file."""
    job_rows = (
        await session.execute(
            select(
                Job.id,
                Job.name,
                Job.model_id,
                Job.mode,
                Job.status,
                Job.parent_job_id,
                Job.created_at,
                Job.completed_at,
            ).where(visible_job_clause())
        )
    ).mappings().all()

    if not job_rows:
        return {"jobs": [], "total": 0, "limit": limit, "offset": offset, "models": []}

    jobs_by_id = {str(row["id"]): row for row in job_rows}

    # Map every visible job (including children at any depth) to its visible root job.
    root_by_job_id: dict[str, str] = {}
    for jid in jobs_by_id:
        current = jid
        visited: set[str] = set()
        while current not in visited:
            visited.add(current)
            parent = jobs_by_id[current]["parent_job_id"]
            if not parent or str(parent) not in jobs_by_id:
                break
            current = str(parent)
        root_by_job_id[jid] = current

    # Collect candidate structure paths from all 3 authoritative owners.
    design_rows = (
        await session.execute(
            select(Design.job_id, Design.pdb_path).where(_structure_path_filter(Design.pdb_path))
        )
    ).all()
    artifact_rows = (
        await session.execute(
            select(JobArtifact.owner_job_id, JobArtifact.storage_path).where(
                _structure_path_filter(JobArtifact.storage_path)
            )
        )
    ).all()
    cm_rows = (
        await session.execute(
            select(ConformationalMappingRequest.job_id, ConformationalMappingArtifact.storage_path)
            .join(
                ConformationalMappingRequest,
                ConformationalMappingRequest.request_id == ConformationalMappingArtifact.request_id,
            )
            .where(_structure_path_filter(ConformationalMappingArtifact.storage_path))
        )
    ).all()

    search_needle = str(search or "").strip().lower()
    model_filter = str(model_id or "").strip()

    allowed_root_ids: Optional[set[str]] = None
    if search_needle:
        allowed_root_ids = set()
        for root_id in set(root_by_job_id.values()):
            row = jobs_by_id[root_id]
            haystack = (
                str(row["name"] or "").lower(),
                str(row["id"] or "").lower(),
                str(row["model_id"] or "").lower(),
                str(row["mode"] or "").lower(),
            )
            if any(search_needle in part for part in haystack):
                allowed_root_ids.add(root_id)
        if not allowed_root_ids:
            return {"jobs": [], "total": 0, "limit": limit, "offset": offset, "models": []}

    candidate_rows = [*design_rows, *artifact_rows, *cm_rows]
    structures_by_root = await asyncio.to_thread(
        _collect_structures_by_root,
        candidate_rows,
        root_by_job_id,
        allowed_root_ids,
    )

    search_matched: list[dict[str, Any]] = []
    for root_id, path_formats in structures_by_root.items():
        if not path_formats:
            continue
        row = jobs_by_id[root_id]
        search_matched.append(
            {
                "id": str(row["id"]),
                "name": str(row["name"]),
                "model_id": str(row["model_id"]),
                "mode": str(row["mode"]),
                "status": str(row["status"]),
                "created_at": row["created_at"],
                "completed_at": row["completed_at"],
                "structure_count": len(path_formats),
                "formats": sorted(set(path_formats.values())),
            }
        )

    # Models facet reflects structure-bearing jobs matching search, unfiltered by model_id.
    model_counts = Counter(item["model_id"] for item in search_matched)
    models = [
        {"model_id": mid, "count": count}
        for mid, count in sorted(model_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    if model_filter:
        filtered = [item for item in search_matched if item["model_id"] == model_filter]
    else:
        filtered = search_matched

    filtered.sort(key=lambda item: item["id"])
    filtered.sort(key=lambda item: _datetime_sort_key(item["created_at"]), reverse=True)

    total = len(filtered)
    page = [
        {
            "id": item["id"],
            "name": item["name"],
            "model_id": item["model_id"],
            "mode": item["mode"],
            "status": item["status"],
            "created_at": _isoformat_or_none(item["created_at"]),
            "completed_at": _isoformat_or_none(item["completed_at"]),
            "structure_count": item["structure_count"],
            "formats": item["formats"],
        }
        for item in filtered[offset : offset + limit]
    ]

    return {
        "jobs": page,
        "total": total,
        "limit": limit,
        "offset": offset,
        "models": models,
    }


def _sort_structure_items(
    items: list[dict[str, Any]],
    *,
    sort_by: Optional[str],
    sort_desc: bool,
) -> list[dict[str, Any]]:
    key_name = str(sort_by or "").strip().lower()
    key_extractors = {
        "plddt": lambda x: x["plddt"],
        "plddt_overall": lambda x: x["plddt"],
        "iptm": lambda x: x["iptm"],
        "ptm": lambda x: x["ptm"],
        "pae": lambda x: x["pae"],
        "pae_interaction": lambda x: x["pae"],
        "pae_overall": lambda x: x["pae"],
        "conf_score": lambda x: x["conf_score"],
        "size_bytes": lambda x: x["size_bytes"],
        "name": lambda x: (x["name"] or "").lower(),
        "filename": lambda x: (x["filename"] or "").lower(),
        "format": lambda x: x["format"],
        "created_at": lambda x: _datetime_sort_key(x["_created_at_dt"]) if x["_created_at_dt"] is not None else None,
    }
    extractor = key_extractors.get(key_name) if key_name else key_extractors["created_at"]
    if extractor is None:
        extractor = key_extractors["created_at"]

    non_null = [item for item in items if extractor(item) is not None]
    nulls = [item for item in items if extractor(item) is None]
    non_null.sort(key=lambda item: ((item["name"] or "").lower(), item["source_id"]))
    non_null.sort(key=extractor, reverse=sort_desc)
    nulls.sort(key=lambda item: ((item["name"] or "").lower(), item["source_id"]))
    return non_null + nulls


def _design_metric_count(row: Any) -> int:
    return sum(
        1
        for val in (
            row["plddt_overall"],
            row["plddt_binder"],
            row["iptm"],
            row["ptm"],
            row["pae_interaction"],
            row["pae_overall"],
            row["conf_score"],
        )
        if val is not None
    )


async def list_job_structure_sources(
    session: AsyncSession,
    job_id: str,
    *,
    limit: int = 50,
    offset: int = 0,
    sort_by: Optional[str] = None,
    sort_desc: bool = True,
) -> dict[str, Any]:
    """List deduplicated structure sources owned by a job and its descendants."""
    job = (
        await session.execute(
            select(Job.id, Job.name, Job.model_id).where(Job.id == job_id, visible_job_clause())
        )
    ).mappings().one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    lineage_ids = await _resolve_lineage_job_ids(session, job_id)

    design_rows = (
        await session.execute(
            select(
                Design.id,
                Design.job_id,
                Design.name,
                Design.pdb_path,
                Design.artifact_class,
                Design.artifact_group,
                Design.source_stage,
                Design.plddt_overall,
                Design.plddt_binder,
                Design.iptm,
                Design.ptm,
                Design.pae_interaction,
                Design.pae_overall,
                Design.conf_score,
                Design.created_at,
            ).where(
                Design.job_id.in_(lineage_ids),
                _structure_path_filter(Design.pdb_path),
            )
        )
    ).mappings().all()

    artifact_rows = (
        await session.execute(
            select(
                JobArtifact.id,
                JobArtifact.owner_job_id,
                JobArtifact.attempt,
                JobArtifact.logical_path,
                JobArtifact.storage_path,
                JobArtifact.sha256,
                JobArtifact.bytes,
                JobArtifact.media_type,
                JobArtifact.provenance,
                JobArtifact.created_at,
            ).where(
                JobArtifact.owner_job_id.in_(lineage_ids),
                _structure_path_filter(JobArtifact.storage_path),
            )
        )
    ).mappings().all()

    cm_rows = (
        await session.execute(
            select(
                ConformationalMappingArtifact.artifact_id,
                ConformationalMappingArtifact.candidate_id,
                ConformationalMappingArtifact.role,
                ConformationalMappingArtifact.relative_path,
                ConformationalMappingArtifact.storage_path,
                ConformationalMappingArtifact.content_sha256,
                ConformationalMappingArtifact.size_bytes,
                ConformationalMappingArtifact.media_type,
                ConformationalMappingArtifact.created_at,
            )
            .join(
                ConformationalMappingRequest,
                ConformationalMappingRequest.request_id == ConformationalMappingArtifact.request_id,
            )
            .where(
                ConformationalMappingRequest.job_id.in_(lineage_ids),
                _structure_path_filter(ConformationalMappingArtifact.storage_path),
            )
        )
    ).mappings().all()

    def _collect_items() -> list[dict[str, Any]]:
        resolver = _StructurePathBatchResolver()
        by_path: dict[str, dict[str, Any]] = {}

        # 1. Design rows first (preferred metrics authority when paths overlap).
        sorted_designs = sorted(
            design_rows,
            key=lambda r: (_design_metric_count(r), _datetime_sort_key(r["created_at"]), str(r["id"])),
            reverse=True,
        )
        for row in sorted_designs:
            entry = resolver.resolve_existing(row["pdb_path"])
            if entry is None:
                continue
            resolved, fmt, st = entry
            path_key = str(resolved)
            if path_key in by_path:
                continue
            design_id = str(row["id"])
            role = row["artifact_class"] or row["artifact_group"] or row["source_stage"] or None
            plddt = row["plddt_overall"] if row["plddt_overall"] is not None else row["plddt_binder"]
            pae = row["pae_interaction"] if row["pae_interaction"] is not None else row["pae_overall"]
            by_path[path_key] = {
                "source_kind": "design",
                "source_id": design_id,
                "name": str(row["name"] or resolved.stem),
                "filename": resolved.name,
                "format": fmt,
                "media_type": structure_media_type(fmt),
                "download_url": _download_url(job_id, "design", design_id),
                "size_bytes": st.st_size,
                "sha256": None,
                "role": role,
                "design_id": design_id,
                "artifact_id": None,
                "plddt": plddt,
                "iptm": row["iptm"],
                "ptm": row["ptm"],
                "pae": pae,
                "conf_score": row["conf_score"],
                "created_at": _isoformat_or_none(row["created_at"]),
                "_created_at_dt": row["created_at"],
            }

        # 2. JobArtifact rows (merge artifact_id/sha256/role into matching Design, or add standalone).
        sorted_artifacts = sorted(
            artifact_rows,
            key=lambda r: (r["attempt"] or 0, _datetime_sort_key(r["created_at"]), str(r["id"])),
            reverse=True,
        )
        for row in sorted_artifacts:
            entry = resolver.resolve_existing(row["storage_path"])
            if entry is None:
                continue
            resolved, fmt, st = entry
            path_key = str(resolved)
            artifact_id = str(row["id"])
            role = _extract_artifact_role(row["provenance"])
            sha256 = str(row["sha256"]).strip() if row["sha256"] else None
            if path_key in by_path:
                existing = by_path[path_key]
                if existing["artifact_id"] is None:
                    existing["artifact_id"] = artifact_id
                if existing["sha256"] is None and sha256:
                    existing["sha256"] = sha256
                if existing["role"] is None and role:
                    existing["role"] = role
                continue
            logical = str(row["logical_path"] or "").strip()
            name = Path(logical).stem if logical else resolved.stem
            by_path[path_key] = {
                "source_kind": "job_artifact",
                "source_id": artifact_id,
                "name": name,
                "filename": resolved.name,
                "format": fmt,
                "media_type": structure_media_type(fmt),
                "download_url": _download_url(job_id, "job_artifact", artifact_id),
                "size_bytes": st.st_size,
                "sha256": sha256,
                "role": role,
                "design_id": None,
                "artifact_id": artifact_id,
                "plddt": None,
                "iptm": None,
                "ptm": None,
                "pae": None,
                "conf_score": None,
                "created_at": _isoformat_or_none(row["created_at"]),
                "_created_at_dt": row["created_at"],
            }

        # 3. ConformationalMappingArtifact rows.
        sorted_cm = sorted(
            cm_rows,
            key=lambda r: (_datetime_sort_key(r["created_at"]), str(r["artifact_id"])),
            reverse=True,
        )
        for row in sorted_cm:
            entry = resolver.resolve_existing(row["storage_path"])
            if entry is None:
                continue
            resolved, fmt, st = entry
            path_key = str(resolved)
            artifact_id = str(row["artifact_id"])
            role = str(row["role"]).strip() if row["role"] else None
            sha256 = str(row["content_sha256"]).strip() if row["content_sha256"] else None
            if path_key in by_path:
                existing = by_path[path_key]
                if existing["artifact_id"] is None:
                    existing["artifact_id"] = artifact_id
                if existing["sha256"] is None and sha256:
                    existing["sha256"] = sha256
                if existing["role"] is None and role:
                    existing["role"] = role
                continue
            rel_path = str(row["relative_path"] or "").strip()
            stem = Path(rel_path).stem if rel_path else resolved.stem
            cand = str(row["candidate_id"] or "").strip()
            name = stem if (not cand or cand in stem) else f"{cand}/{stem}"
            by_path[path_key] = {
                "source_kind": "cm_artifact",
                "source_id": artifact_id,
                "name": name,
                "filename": resolved.name,
                "format": fmt,
                "media_type": structure_media_type(fmt),
                "download_url": _download_url(job_id, "cm_artifact", artifact_id),
                "size_bytes": st.st_size,
                "sha256": sha256,
                "role": role,
                "design_id": None,
                "artifact_id": artifact_id,
                "plddt": None,
                "iptm": None,
                "ptm": None,
                "pae": None,
                "conf_score": None,
                "created_at": _isoformat_or_none(row["created_at"]),
                "_created_at_dt": row["created_at"],
            }

        return list(by_path.values())

    items = await asyncio.to_thread(_collect_items)
    ordered = _sort_structure_items(items, sort_by=sort_by, sort_desc=sort_desc)
    total = len(ordered)
    page = [
        {k: v for k, v in item.items() if k != "_created_at_dt"}
        for item in ordered[offset : offset + limit]
    ]

    return {
        "job_id": str(job["id"]),
        "job_name": str(job["name"]),
        "model_id": str(job["model_id"]),
        "items": page,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


async def serve_job_structure_source_file(
    session: AsyncSession,
    job_id: str,
    *,
    source_kind: str,
    source_id: str,
) -> FileResponse:
    """Verify ownership, validate path via resolve_allowed_path, and serve the structure file."""
    kind = str(source_kind or "").strip().lower()
    if kind not in VALID_SOURCE_KINDS:
        raise HTTPException(
            status_code=400,
            detail="Invalid source_kind; expected 'design', 'job_artifact', or 'cm_artifact'",
        )
    sid = str(source_id or "").strip()
    if not sid:
        raise HTTPException(status_code=400, detail="source_id is required")

    job_exists = (
        await session.execute(
            select(Job.id).where(Job.id == job_id, visible_job_clause())
        )
    ).scalar_one_or_none()
    if job_exists is None:
        raise HTTPException(status_code=404, detail="Job not found")

    lineage_ids = await _resolve_lineage_job_ids(session, job_id)

    raw_path: Optional[str] = None
    if kind == "design":
        raw_path = (
            await session.execute(
                select(Design.pdb_path).where(
                    Design.id == sid,
                    Design.job_id.in_(lineage_ids),
                )
            )
        ).scalar_one_or_none()
    elif kind == "job_artifact":
        raw_path = (
            await session.execute(
                select(JobArtifact.storage_path).where(
                    JobArtifact.id == sid,
                    JobArtifact.owner_job_id.in_(lineage_ids),
                )
            )
        ).scalar_one_or_none()
    else:
        raw_path = (
            await session.execute(
                select(ConformationalMappingArtifact.storage_path)
                .join(
                    ConformationalMappingRequest,
                    ConformationalMappingRequest.request_id == ConformationalMappingArtifact.request_id,
                )
                .where(
                    ConformationalMappingArtifact.artifact_id == sid,
                    ConformationalMappingRequest.job_id.in_(lineage_ids),
                )
            )
        ).scalar_one_or_none()

    if raw_path is None:
        raise HTTPException(status_code=404, detail="Structure source not found for this job")

    try:
        resolved = _resolve_allowed_structure_path(raw_path, strict=True)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="Access denied to structure source path") from exc

    assert resolved is not None
    fmt = structure_format_from_path(resolved)
    if fmt is None:
        raise HTTPException(status_code=400, detail="Requested artifact is not a supported structure file")

    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="Structure file not found on disk")

    return FileResponse(
        path=resolved,
        media_type=structure_media_type(fmt),
        filename=resolved.name,
    )
