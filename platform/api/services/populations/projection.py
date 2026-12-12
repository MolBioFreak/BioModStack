"""Unified observation projection and read-only source fingerprinting (R2.05 / C2.05).

Unifies observations across MD trajectories, Conformational Mapping ensembles,
structure prediction models/samples, de novo / native generation cohorts, structure
files, and inline observations without substituting representative caps or pagination
windows for the complete population. Produces typed aligned arrays and zero-bloat
PyArrow tables compatible with Stats Toolkit descriptive.state_occupancy.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import inspect
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pyarrow as pa
from sqlalchemy import select
from sqlalchemy.orm import defer

from .definitions import (
    POPULATION_DEFINITION_SCHEMA,
    classify_value,
    validate_population_definition,
)
from .geometry import (
    GeometryError,
    MissingPeriodicBoxError,
    StructureFrame,
    evaluate_geometry_observable,
    extract_contact_pairs,
    iter_structure_frames,
    load_structure_frame,
    unwrap_trajectory_coords,
)

POPULATION_PROJECTION_SCHEMA = "bms.population_projection.v1"

_CAP_KEYS = frozenset({
    "max_models_per_job",
    "representative_cap",
    "limit",
    "offset",
    "page",
    "page_size",
})

_SOURCE_KIND_ALIASES: dict[str, str] = {
    "job": "structure_prediction",
    "job_designs": "structure_prediction",
    "design_cohort": "structure_prediction",
    "structure_prediction": "structure_prediction",
    "validation_cohort": "structure_prediction",
    "native_generation": "native_generation",
    "denovo_cohort": "native_generation",
    "de_novo": "native_generation",
    "rfd4_proteina": "native_generation",
    "md": "md_trajectory",
    "md_job": "md_trajectory",
    "md_trajectory": "md_trajectory",
    "cm": "cm_ensemble",
    "conformational_mapping": "cm_ensemble",
    "cm_ensemble": "cm_ensemble",
    "structure_file": "structure_files",
    "structure_files": "structure_files",
    "inline": "inline_observations",
    "inline_observations": "inline_observations",
    "synthetic": "inline_observations",
}

_METRICS_REQUIRING_REFERENCE = frozenset({"rmsd", "reference_rmsd"})


def _canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _normalize_source_kind(raw: Any) -> str:
    key = str(raw or "").strip().lower()
    if key in _SOURCE_KIND_ALIASES:
        return _SOURCE_KIND_ALIASES[key]
    raise ValueError(f"Unsupported population source_kind: {raw!r}")


def _extract_principal_id(current_user: Any) -> str | None:
    if current_user is None:
        return None
    if isinstance(current_user, str):
        val = current_user.strip()
        return val or None
    if isinstance(current_user, Mapping):
        for k in ("principal_id", "user_id", "id", "sub", "username"):
            v = current_user.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        return None
    for attr in ("principal_id", "user_id", "id", "username"):
        v = getattr(current_user, attr, None)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


async def _db_execute(db: Any, stmt: Any) -> Any:
    res = db.execute(stmt)
    if inspect.isawaitable(res):
        return await res
    return res


async def _db_get(db: Any, model: Any, key: Any) -> Any:
    res = db.get(model, key)
    if inspect.isawaitable(res):
        return await res
    return res


def _resolve_existing_path(raw: str | Path | None) -> Path | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    p = Path(s)
    if p.is_file():
        return p
    try:
        from paths import resolve_allowed_path

        resolved = resolve_allowed_path(s)
        if resolved.is_file():
            return resolved
    except Exception:
        pass
    return None


def _extract_nested_field(container: Any, field_path: str) -> Any:
    if container is None or not field_path:
        return None
    if isinstance(container, Mapping) and field_path in container:
        return container[field_path]
    cur = container
    for part in field_path.split("."):
        if cur is None:
            return None
        if isinstance(cur, Mapping):
            cur = cur.get(part)
        else:
            cur = getattr(cur, part, None)
    return cur


def _safe_finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return None
    return fv if math.isfinite(fv) else None


def _safe_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _extract_requested_count_for_job(job: Any) -> int | None:
    prov = getattr(job, "provenance", None)
    if isinstance(prov, Mapping):
        boltz_acc = prov.get("boltz2_sample_accounting")
        if isinstance(boltz_acc, Mapping):
            rc = _safe_int(boltz_acc.get("requested_count"))
            if rc is not None and rc >= 0:
                return rc
        for k in ("requested_count", "requested_samples"):
            rc = _safe_int(prov.get(k))
            if rc is not None and rc >= 0:
                return rc
    params = getattr(job, "params", None)
    if isinstance(params, Mapping):
        for k in ("requested_count", "num_designs", "num_samples", "diffusion_samples"):
            rc = _safe_int(params.get(k))
            if rc is not None and rc >= 0:
                return rc
    return None


def _job_principal_matches(job: Any, principal_id: str | None, roles: set[str] | None = None) -> bool:
    params = getattr(job, "params", None) or {}
    prov = getattr(job, "provenance", None) or {}
    role_set = {str(r).strip().lower() for r in (roles or set()) if str(r).strip()}
    ac = None
    for container in (params, prov):
        if isinstance(container, Mapping) and isinstance(container.get("access_control"), Mapping):
            ac = container["access_control"]
            break
    owners: set[str] = set()
    for container in (params, prov):
        if isinstance(container, Mapping):
            for key in ("principal_id", "cm_principal_id", "owner"):
                val = container.get(key)
                if isinstance(val, str) and val.strip():
                    owners.add(val.strip())
    if isinstance(ac, Mapping):
        if ac.get("revoked") is True:
            return False
        restricted = bool(
            ac.get("restricted") is True
            or "allowed_principals" in ac
            or "allowed_users" in ac
        )
        if restricted:
            if not principal_id:
                return False
            if "admin" in role_set:
                return True
            allowed = set(owners)
            if isinstance(ac.get("owner"), str) and ac["owner"].strip():
                allowed.add(ac["owner"].strip())
            raw_allowed = ac.get("allowed_principals") or ac.get("allowed_users") or []
            if isinstance(raw_allowed, (list, tuple, set)):
                allowed.update(str(x).strip() for x in raw_allowed if str(x).strip())
            return principal_id in allowed
    if principal_id is None:
        return True
    if "admin" in role_set:
        return True
    if owners and principal_id not in owners:
        return False
    return True


def _design_candidate_ref(design: Any) -> dict[str, Any]:
    ref: dict[str, Any] = {
        "kind": "design",
        "job_id": str(design.job_id),
        "design_id": str(design.id),
    }
    prov = getattr(design, "provenance", None)
    if isinstance(prov, Mapping):
        raw_ref = prov.get("candidate_ref")
        if isinstance(raw_ref, Mapping) and raw_ref.get("kind") and raw_ref.get("job_id"):
            return deepcopy(dict(raw_ref))
        doc = prov.get("document")
        if isinstance(doc, Mapping) and doc.get("artifact_id"):
            ref["document"] = deepcopy(dict(doc))
    return ref


def _design_model_number(design: Any) -> int | None:
    prov = getattr(design, "provenance", None)
    if isinstance(prov, Mapping):
        m = _safe_int(prov.get("model_number", prov.get("model")))
        if m is not None and m >= 1:
            return m
        doc = prov.get("document")
        if isinstance(doc, Mapping):
            dm = _safe_int(doc.get("model"))
            if dm is not None and dm >= 1:
                return dm
    return 1


def _design_parent_unit_id(design: Any) -> str:
    for attr in ("origin_design_id", "parent_design_id", "origin_backbone_design_id"):
        val = getattr(design, attr, None)
        if isinstance(val, str) and val.strip():
            return f"parent:{val.strip()}"
    # Check seed grouping if design carries explicit seed in provenance
    prov = getattr(design, "provenance", None)
    if isinstance(prov, Mapping) and prov.get("seed") is not None:
        return f"job:{design.job_id}:seed:{prov['seed']}"
    return f"design:{design.job_id}:{design.id}"


def _source_identifier(src: Mapping[str, Any], kind: str, idx: int) -> str:
    for k in ("source_id", "job_id", "request_id", "path", "id", "label"):
        v = src.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return f"{kind}_{idx}"


@dataclass
class PopulationProjectionResult:
    schema_version: str
    row_count: int
    columns: dict[str, Any]
    sampling_basis: str
    event_mode: str
    unit_of_independence: str
    categories: list[str]
    group_order: list[str]
    requested_counts_by_group: dict[str, int]
    source_fingerprints: list[dict[str, Any]]
    mapping_diagnostics: dict[str, Any]
    preparation_vs_production: dict[str, Any]
    definition_digest: str
    definition: dict[str, Any] = field(default_factory=dict)
    unknown_labels: list[str] = field(default_factory=lambda: ["Unknown"])
    time_unit: str | None = None
    weight_source: str | None = None
    raw_values: list[Any] = field(default_factory=list)
    upstream_exclusions: list[str | None] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "row_count": int(self.row_count),
            "columns": {
                "states": list(self.columns.get("states") or []),
                "event_indicators": {
                    str(k): list(v)
                    for k, v in (self.columns.get("event_indicators") or {}).items()
                },
                "groups": list(self.columns.get("groups") or []),
                "observation_ids": list(self.columns.get("observation_ids") or []),
                "unit_ids": list(self.columns.get("unit_ids") or []),
                "pair_ids": list(self.columns.get("pair_ids") or []),
                "replica_ids": list(self.columns.get("replica_ids") or []),
                "segment_ids": list(self.columns.get("segment_ids") or []),
                "times": list(self.columns.get("times") or []),
                "durations": list(self.columns.get("durations") or []),
                "interval_starts": list(self.columns.get("interval_starts") or []),
                "interval_ends": list(self.columns.get("interval_ends") or []),
                "weights": list(self.columns.get("weights") or []),
                "values": list(self.columns.get("values") or []),
                "exclusion_reasons": list(self.columns.get("exclusion_reasons") or []),
                "additional_flags": [list(f) for f in (self.columns.get("additional_flags") or [])],
                "source_ids": list(self.columns.get("source_ids") or []),
                "candidate_refs": deepcopy(list(self.columns.get("candidate_refs") or [])),
                "model_numbers": list(self.columns.get("model_numbers") or []),
            },
            "sampling_basis": self.sampling_basis,
            "event_mode": self.event_mode,
            "unit_of_independence": self.unit_of_independence,
            "categories": list(self.categories),
            "group_order": list(self.group_order),
            "requested_counts_by_group": dict(self.requested_counts_by_group),
            "source_fingerprints": deepcopy(self.source_fingerprints),
            "mapping_diagnostics": deepcopy(self.mapping_diagnostics),
            "preparation_vs_production": deepcopy(self.preparation_vs_production),
            "definition_digest": self.definition_digest,
            "definition": deepcopy(self.definition),
            "unknown_labels": list(self.unknown_labels),
            "time_unit": self.time_unit,
            "weight_source": self.weight_source,
        }

    def to_pyarrow_table(self) -> pa.Table:
        """Serialize aligned columns into a typed PyArrow table for Stats Toolkit Parquet transfer."""
        cols = self.columns
        cand_json = [
            json.dumps(ref, sort_keys=True, separators=(",", ":")) if ref is not None else None
            for ref in (cols.get("candidate_refs") or [None] * self.row_count)
        ]
        flags_clean = [
            [str(x) for x in item] if item else []
            for item in (cols.get("additional_flags") or [[] for _ in range(self.row_count)])
        ]
        fields: list[pa.Field] = [
            pa.field("states", pa.string()),
            pa.field("groups", pa.string()),
            pa.field("observation_ids", pa.string()),
            pa.field("unit_ids", pa.string()),
            pa.field("pair_ids", pa.string()),
            pa.field("replica_ids", pa.string()),
            pa.field("segment_ids", pa.string()),
            pa.field("times", pa.float64()),
            pa.field("durations", pa.float64()),
            pa.field("interval_starts", pa.float64()),
            pa.field("interval_ends", pa.float64()),
            pa.field("weights", pa.float64()),
            pa.field("values", pa.float64()),
            pa.field("exclusion_reasons", pa.string()),
            pa.field("additional_flags", pa.list_(pa.string())),
            pa.field("source_ids", pa.string()),
            pa.field("candidate_refs", pa.string()),
            pa.field("model_numbers", pa.int64()),
        ]
        arrays: dict[str, pa.Array] = {
            "states": pa.array(cols.get("states") or [], type=pa.string()),
            "groups": pa.array(cols.get("groups") or [], type=pa.string()),
            "observation_ids": pa.array(cols.get("observation_ids") or [], type=pa.string()),
            "unit_ids": pa.array(cols.get("unit_ids") or [], type=pa.string()),
            "pair_ids": pa.array(cols.get("pair_ids") or [], type=pa.string()),
            "replica_ids": pa.array(cols.get("replica_ids") or [], type=pa.string()),
            "segment_ids": pa.array(cols.get("segment_ids") or [], type=pa.string()),
            "times": pa.array(cols.get("times") or [], type=pa.float64()),
            "durations": pa.array(cols.get("durations") or [], type=pa.float64()),
            "interval_starts": pa.array(cols.get("interval_starts") or [], type=pa.float64()),
            "interval_ends": pa.array(cols.get("interval_ends") or [], type=pa.float64()),
            "weights": pa.array(cols.get("weights") or [], type=pa.float64()),
            "values": pa.array(cols.get("values") or [], type=pa.float64()),
            "exclusion_reasons": pa.array(cols.get("exclusion_reasons") or [], type=pa.string()),
            "additional_flags": pa.array(flags_clean, type=pa.list_(pa.string())),
            "source_ids": pa.array(cols.get("source_ids") or [], type=pa.string()),
            "candidate_refs": pa.array(cand_json, type=pa.string()),
            "model_numbers": pa.array(cols.get("model_numbers") or [], type=pa.int64()),
        }
        ev_map = cols.get("event_indicators") or {}
        for state_name in sorted(ev_map.keys()):
            col_name = f"event_indicators.{state_name}"
            fields.append(pa.field(col_name, pa.int8()))
            arrays[col_name] = pa.array(ev_map[state_name], type=pa.int8())
        return pa.table(arrays, schema=pa.schema(fields))

    def stats_toolkit_variables(self) -> dict[str, list[str]]:
        """Return Stats Toolkit descriptive.state_occupancy columnar variable bindings."""
        cols = self.columns
        bindings: dict[str, list[str]] = {
            "groups": ["groups"],
            "observation_ids": ["observation_ids"],
        }
        if self.event_mode == "overlapping":
            ev_keys = sorted((cols.get("event_indicators") or {}).keys())
            if ev_keys:
                bindings["event_indicators"] = [f"event_indicators.{k}" for k in ev_keys]
        else:
            bindings["states"] = ["states"]

        for role in (
            "unit_ids",
            "pair_ids",
            "replica_ids",
            "segment_ids",
            "times",
            "durations",
            "interval_starts",
            "interval_ends",
            "weights",
            "values",
            "exclusion_reasons",
        ):
            arr = cols.get(role) or []
            if any(x is not None for x in arr):
                bindings[role] = [role]
        if any(bool(f) for f in (cols.get("additional_flags") or [])):
            bindings["additional_flags"] = ["additional_flags"]
        return bindings

    def stats_toolkit_column_names(self) -> list[str]:
        """Ordered Parquet column names suitable for Stats Toolkit `variables={"columns": [...]}` bundle binding."""
        names: list[str] = []
        for col_list in self.stats_toolkit_variables().values():
            for name in col_list:
                if name not in names:
                    names.append(name)
        return names

    def to_stats_toolkit_params(
        self,
        *,
        contrasts: Sequence[Mapping[str, Any]] | None = None,
        alpha: float = 0.05,
        n_resamples: int = 2000,
        seed: int = 0,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "sampling_basis": self.sampling_basis,
            "event_mode": self.event_mode,
            "unit_of_independence": self.unit_of_independence,
            "categories": list(self.categories),
            "unknown_labels": list(self.unknown_labels),
            "group_order": list(self.group_order),
            "alpha": float(alpha),
            "n_resamples": int(n_resamples),
            "seed": int(seed),
        }
        if self.event_mode == "binary" and self.definition.get("target_state"):
            params["target_state"] = str(self.definition["target_state"])
        if self.requested_counts_by_group:
            params["requested_counts_by_group"] = dict(self.requested_counts_by_group)
        if self.time_unit:
            params["time_unit"] = self.time_unit
        if self.weight_source:
            params["weight_source"] = self.weight_source
        if contrasts:
            params["contrasts"] = [dict(c) for c in contrasts]
        return params


async def _fingerprint_single_source(
    db: Any,
    source: Mapping[str, Any],
    *,
    index: int,
    principal_id: str | None,
) -> dict[str, Any]:
    raw_kind = str(source.get("source_kind", source.get("kind")) or "").strip().lower()
    try:
        kind = _normalize_source_kind(raw_kind)
    except ValueError:
        raw_sid = str(source.get("source_id") or source.get("job_id") or f"{raw_kind or 'external'}:{index}").strip()
        return {
            "source_kind": raw_kind or "external",
            "source_id": raw_sid,
            "fingerprint": None,
            "revision": None,
            "row_count": None,
            "status": "unknown_revision",
            "accessible": True,
        }
    source_id = _source_identifier(source, kind, index)

    if kind == "inline_observations":
        obs = source.get("observations")
        if not isinstance(obs, Sequence) or isinstance(obs, (str, bytes)):
            return {
                "source_kind": kind,
                "source_id": source_id,
                "fingerprint": None,
                "revision": source.get("revision", 1),
                "row_count": 0,
                "status": "missing",
                "accessible": True,
            }
        owner = source.get("principal_id")
        if principal_id is not None and isinstance(owner, str) and owner.strip() and owner.strip() != principal_id:
            return {
                "source_kind": kind,
                "source_id": source_id,
                "fingerprint": None,
                "revision": None,
                "row_count": None,
                "status": "unauthorized",
                "accessible": False,
            }
        canonical_items = sorted(
            [
                _canonical_sha256(item)
                for item in obs
                if isinstance(item, Mapping)
            ]
        )
        fp = _canonical_sha256({
            "source_kind": kind,
            "source_id": source_id,
            "revision": source.get("revision", 1),
            "items": canonical_items,
            "reference_unavailable": bool(source.get("reference_unavailable", False)),
        })
        return {
            "source_kind": kind,
            "source_id": source_id,
            "fingerprint": fp,
            "revision": source.get("revision", 1),
            "row_count": len(canonical_items),
            "status": "available",
            "accessible": True,
        }

    if kind == "structure_files":
        owner = source.get("principal_id")
        if principal_id is not None and isinstance(owner, str) and owner.strip() and owner.strip() != principal_id:
            return {
                "source_kind": kind,
                "source_id": source_id,
                "fingerprint": None,
                "revision": None,
                "row_count": None,
                "status": "unauthorized",
                "accessible": False,
            }
        raw_paths = source.get("paths")
        if raw_paths is None and source.get("path") is not None:
            raw_paths = [source["path"]]
        file_entries: list[dict[str, Any]] = []
        missing_any = False
        for raw_p in (raw_paths or ()):
            p = _resolve_existing_path(raw_p)
            if p is None:
                missing_any = True
                file_entries.append({"path": str(raw_p), "exists": False})
            else:
                st = p.stat()
                file_entries.append({
                    "path": str(p),
                    "size": int(st.st_size),
                    "mtime_ns": int(st.st_mtime_ns),
                })
        file_entries.sort(key=lambda e: str(e.get("path")))
        return {
            "source_kind": kind,
            "source_id": source_id,
            "fingerprint": _canonical_sha256({"kind": kind, "files": file_entries}) if not missing_any and file_entries else None,
            "revision": source.get("revision", 1),
            "row_count": len(file_entries),
            "status": "missing" if (missing_any or not file_entries) else "available",
            "accessible": True,
        }

    if db is None:
        return {
            "source_kind": kind,
            "source_id": source_id,
            "fingerprint": None,
            "revision": None,
            "row_count": None,
            "status": "missing",
            "accessible": True,
        }

    if kind == "cm_ensemble":
        from database import ConformationalMappingRecord, ConformationalMappingRequest

        req_id = str(source.get("request_id") or source.get("source_id") or "").strip()
        job_id = str(source.get("job_id") or "").strip()
        cm_req = None
        if req_id:
            cm_req = await _db_get(db, ConformationalMappingRequest, req_id)
        if cm_req is None and job_id:
            res = await _db_execute(
                db,
                select(ConformationalMappingRequest)
                .where(ConformationalMappingRequest.job_id == job_id)
                .order_by(ConformationalMappingRequest.created_at.desc())
                .limit(1),
            )
            cm_req = res.scalar_one_or_none()
        if cm_req is None:
            return {
                "source_kind": kind,
                "source_id": req_id or job_id or source_id,
                "fingerprint": None,
                "revision": None,
                "row_count": None,
                "status": "missing",
                "accessible": True,
            }
        if principal_id is not None and cm_req.principal_id != principal_id:
            return {
                "source_kind": kind,
                "source_id": str(cm_req.request_id),
                "fingerprint": None,
                "revision": None,
                "row_count": None,
                "status": "unauthorized",
                "accessible": False,
            }
        rec_res = await _db_execute(
            db,
            select(
                ConformationalMappingRecord.record_type,
                ConformationalMappingRecord.record_key,
                ConformationalMappingRecord.content_sha256,
            )
            .where(ConformationalMappingRecord.request_id == cm_req.request_id)
            .order_by(ConformationalMappingRecord.record_type.asc(), ConformationalMappingRecord.record_key.asc()),
        )
        rec_rows = list(rec_res.all())
        ens_res = await _db_execute(
            db,
            select(ConformationalMappingRecord.payload_json)
            .where(
                ConformationalMappingRecord.request_id == cm_req.request_id,
                ConformationalMappingRecord.record_type == "ensemble",
            )
            .limit(1),
        )
        ens_payload = ens_res.scalar_one_or_none()
        cand_count = len(ens_payload.get("candidates") or []) if isinstance(ens_payload, Mapping) else 0
        fp = _canonical_sha256({
            "request_id": str(cm_req.request_id),
            "status": str(cm_req.status),
            "request_sha256": str(cm_req.request_sha256),
            "coordinate_plan_sha256": str(cm_req.coordinate_plan_sha256),
            "records": [(str(t), str(k), str(s)) for t, k, s in rec_rows],
        })
        return {
            "source_kind": kind,
            "source_id": str(cm_req.request_id),
            "fingerprint": fp,
            "revision": str(cm_req.request_sha256)[:16],
            "row_count": cand_count,
            "status": "available" if cand_count > 0 else str(cm_req.status or "incomplete"),
            "accessible": True,
        }

    # Job-backed sources: structure_prediction, native_generation, md_trajectory
    from database import Design, Job, JobArtifact, MdAttemptSegment, MdReplicaRun, MdRun

    job_id = str(source.get("job_id") or source.get("source_id") or "").strip()
    job = await _db_get(db, Job, job_id) if job_id else None
    if job is None:
        return {
            "source_kind": kind,
            "source_id": job_id or source_id,
            "fingerprint": None,
            "revision": None,
            "row_count": None,
            "status": "missing",
            "accessible": True,
        }
    if not _job_principal_matches(job, principal_id):
        return {
            "source_kind": kind,
            "source_id": str(job.id),
            "fingerprint": None,
            "revision": None,
            "row_count": None,
            "status": "unauthorized",
            "accessible": False,
        }

    if kind == "md_trajectory":
        md_run = await _db_get(db, MdRun, str(job.id))
        rep_res = await _db_execute(
            db,
            select(MdReplicaRun.id, MdReplicaRun.replica_index, MdReplicaRun.attempt, MdReplicaRun.state)
            .where(MdReplicaRun.md_job_id == str(job.id))
            .order_by(MdReplicaRun.replica_index.asc(), MdReplicaRun.attempt.asc()),
        )
        reps = list(rep_res.all())
        rep_ids = [r[0] for r in reps]
        segs: list[tuple[Any, ...]] = []
        if rep_ids:
            seg_res = await _db_execute(
                db,
                select(
                    MdAttemptSegment.replica_run_id,
                    MdAttemptSegment.segment_index,
                    MdAttemptSegment.state,
                    MdAttemptSegment.start_time_ps,
                    MdAttemptSegment.end_time_ps,
                )
                .where(MdAttemptSegment.replica_run_id.in_(rep_ids))
                .order_by(MdAttemptSegment.replica_run_id.asc(), MdAttemptSegment.segment_index.asc()),
            )
            segs = list(seg_res.all())
        art_res = await _db_execute(
            db,
            select(JobArtifact.logical_path, JobArtifact.sha256, JobArtifact.bytes)
            .where(JobArtifact.owner_job_id == str(job.id))
            .order_by(JobArtifact.logical_path.asc()),
        )
        arts = list(art_res.all())
        manifest_sha = None
        if job.output_dir:
            mpath = Path(str(job.output_dir)) / "manifest.json"
            if mpath.is_file():
                manifest_sha = hashlib.sha256(mpath.read_bytes()).hexdigest()
        fp = _canonical_sha256({
            "job_id": str(job.id),
            "status": str(job.status),
            "md_state_version": int(md_run.state_version) if md_run is not None else None,
            "md_phase": str(md_run.phase) if md_run is not None else None,
            "manifest_sha256": manifest_sha,
            "replicas": [(int(r[1]), int(r[2]), str(r[3])) for r in reps],
            "segments": [(str(s[0]), int(s[1]), str(s[2]), s[3], s[4]) for s in segs],
            "artifacts": [(str(a[0]), str(a[1]), int(a[2])) for a in arts],
        })
        return {
            "source_kind": kind,
            "source_id": str(job.id),
            "fingerprint": fp,
            "revision": int(md_run.state_version) if md_run is not None else (manifest_sha[:16] if manifest_sha else None),
            "row_count": len(segs) if segs else len(reps),
            "status": "available" if (md_run is not None or manifest_sha is not None or arts) else str(job.status or "incomplete"),
            "accessible": True,
        }

    # Check native publication for native_generation OR fallback for structure_prediction
    from services.rfd4_proteina_results import has_native_publication

    if kind == "native_generation" or has_native_publication(job):
        art_res = await _db_execute(
            db,
            select(JobArtifact.id, JobArtifact.logical_path, JobArtifact.sha256, JobArtifact.bytes)
            .where(JobArtifact.owner_job_id == str(job.id))
            .order_by(JobArtifact.logical_path.asc(), JobArtifact.id.asc()),
        )
        arts = list(art_res.all())
        fp = _canonical_sha256({
            "job_id": str(job.id),
            "status": str(job.status),
            "model_id": str(job.model_id),
            "artifacts": [(str(a[0]), str(a[1]), str(a[2]), int(a[3])) for a in arts],
        })
        return {
            "source_kind": "native_generation" if kind == "native_generation" else kind,
            "source_id": str(job.id),
            "fingerprint": fp,
            "revision": fp[:16],
            "row_count": len(arts),
            "status": "available" if arts else str(job.status or "incomplete"),
            "accessible": True,
        }

    # Design-backed job
    d_res = await _db_execute(
        db,
        select(Design.id, Design.name, Design.pdb_path, Design.plddt_overall, Design.iptm, Design.ptm, Design.conf_score)
        .where(Design.job_id == str(job.id))
        .order_by(Design.name.asc(), Design.id.asc()),
    )
    d_rows = list(d_res.all())
    fp = _canonical_sha256({
        "job_id": str(job.id),
        "status": str(job.status),
        "model_id": str(job.model_id),
        "designs": [(str(r[0]), str(r[1]), str(r[2]), r[3], r[4], r[5], r[6]) for r in d_rows],
    })
    return {
        "source_kind": kind,
        "source_id": str(job.id),
        "fingerprint": fp,
        "revision": fp[:16],
        "row_count": len(d_rows),
        "status": "available" if d_rows else str(job.status or "incomplete"),
        "accessible": True,
    }


async def compute_source_fingerprints(
    db: Any,
    *,
    sources: Sequence[Mapping[str, Any]],
    current_user: Any = None,
) -> list[dict[str, Any]]:
    """Bounded, read-only source staleness and access check (zero DB writes).

    Returns canonical list of:
      ``{source_kind, source_id, fingerprint, revision, row_count, status, accessible}``
    """
    principal_id = _extract_principal_id(current_user)
    raw_results: dict[tuple[str, str], dict[str, Any]] = {}
    for idx, src in enumerate(sources or ()):
        if not isinstance(src, Mapping):
            raise ValueError(f"sources[{idx}] must be a mapping")
        entry = await _fingerprint_single_source(db, src, index=idx, principal_id=principal_id)
        dedup_key = (str(entry["source_kind"]), str(entry["source_id"]))
        raw_results.setdefault(dedup_key, entry)
    # Canonical deterministic ordering independent of input order
    return [raw_results[k] for k in sorted(raw_results.keys())]


async def _resolve_reference_frame(
    db: Any,
    ref_spec: Mapping[str, Any] | None,
    *,
    principal_id: str | None,
) -> tuple[StructureFrame | None, str | None]:
    """Resolve a normalized reference_source specification into a StructureFrame."""
    if not ref_spec:
        return None, None
    if ref_spec.get("unavailable"):
        return None, str(ref_spec.get("unavailable_reason") or "missing_reference")
    if isinstance(ref_spec.get("structure"), Mapping):
        try:
            return load_structure_frame(
                ref_spec["structure"],
                model_number=ref_spec.get("model_number"),
            ), None
        except KeyError:
            return None, "missing_requested_model"
        except Exception:
            return None, "invalid_reference_structure"
    if ref_spec.get("path"):
        p = _resolve_existing_path(ref_spec["path"])
        if p is None:
            return None, "missing_reference"
        try:
            return load_structure_frame(p, model_number=ref_spec.get("model_number")), None
        except KeyError:
            return None, "missing_requested_model"
        except Exception:
            return None, "invalid_reference_structure"
    if db is not None:
        from database import Design, Job, JobArtifact

        design_id = ref_spec.get("design_id")
        cand_ref = ref_spec.get("candidate_ref")
        if not design_id and isinstance(cand_ref, Mapping) and cand_ref.get("kind") == "design":
            design_id = cand_ref.get("design_id")
        if design_id:
            design = await _db_get(db, Design, str(design_id))
            if design is None:
                return None, "missing_reference"
            job = await _db_get(db, Job, str(design.job_id))
            if job is not None and not _job_principal_matches(job, principal_id):
                return None, "unauthorized_reference"
            p = _resolve_existing_path(design.pdb_path)
            if p is None:
                return None, "missing_reference"
            model_num = ref_spec.get("model_number")
            if model_num is None and isinstance(cand_ref, Mapping) and isinstance(cand_ref.get("document"), Mapping):
                model_num = cand_ref["document"].get("model")
            try:
                return load_structure_frame(p, model_number=model_num), None
            except KeyError:
                return None, "missing_requested_model"
        artifact_id = ref_spec.get("artifact_id")
        if not artifact_id and isinstance(cand_ref, Mapping) and cand_ref.get("kind") == "native_document":
            artifact_id = cand_ref.get("artifact_id")
        if artifact_id:
            art = await _db_get(db, JobArtifact, str(artifact_id))
            if art is None:
                return None, "missing_reference"
            p = _resolve_existing_path(art.storage_path)
            if p is None:
                return None, "missing_reference"
            model_num = ref_spec.get("model_number")
            if model_num is None and isinstance(cand_ref, Mapping):
                model_num = cand_ref.get("model")
            try:
                return load_structure_frame(p, model_number=model_num), None
            except KeyError:
                return None, "missing_requested_model"
    return None, "missing_reference"


def _read_md_source_records(
    job: Any,
    source: Mapping[str, Any],
    *,
    observable: Mapping[str, Any],
    pbc_policy: str,
) -> tuple[list[dict[str, Any]], dict[str, Any], int | None]:
    """Extract full MD observations preserving replica, segment, frame 0, and prep vs production."""
    group = str(source.get("group") or job.name or job.id)
    source_id = str(job.id)
    condition = source.get("condition")
    records: list[dict[str, Any]] = []
    prep_info: dict[str, Any] = {
        "source_id": source_id,
        "intended_reference": None,
        "consumed_starting_coordinates": None,
        "post_preparation": None,
        "production_replicas": [],
        "preparation_frames_excluded_from_production": 0,
    }

    params = getattr(job, "params", None) if isinstance(getattr(job, "params", None), Mapping) else {}
    md_spec = params.get("md_job_spec") if isinstance(params.get("md_job_spec"), Mapping) else {}
    if isinstance(md_spec.get("input"), Mapping):
        prep_info["intended_reference"] = {
            "structure": md_spec["input"].get("structure"),
            "sha256": md_spec["input"].get("structure_sha256"),
        }

    root = Path(str(job.output_dir)) if getattr(job, "output_dir", None) else None
    if root is not None and root.is_dir():
        prep_manifest = root / "preparation" / "preparation_bundle" / "preparation_manifest.json"
        if prep_manifest.is_file():
            try:
                pm = json.loads(prep_manifest.read_text(encoding="utf-8"))
                prep_info["consumed_starting_coordinates"] = pm.get("source")
                prep_info["post_preparation"] = pm.get("preparation")
            except Exception:
                pass

    # Check inline MD frames override or disk artifacts
    obs_kind = str(observable["kind"])
    if root is not None and root.is_dir():
        agg_path = root / "manifest.json"
        if agg_path.is_file():
            try:
                agg = json.loads(agg_path.read_text(encoding="utf-8"))
            except Exception:
                agg = {}
            replicas = agg.get("replicas") if isinstance(agg.get("replicas"), list) else []
            for rep_entry in replicas:
                if not isinstance(rep_entry, Mapping):
                    continue
                rep_idx = int(rep_entry.get("replica_index", 0))
                rep_id = f"replica_{rep_idx}"
                rep_dir = root / "replicas" / rep_id
                rep_manifest_path = rep_dir / "manifest.json"
                rep_manifest: dict[str, Any] = {}
                if rep_manifest_path.is_file():
                    try:
                        rep_manifest = json.loads(rep_manifest_path.read_text(encoding="utf-8"))
                    except Exception:
                        rep_manifest = {}
                win_id = rep_manifest.get("window_id", (rep_manifest.get("config") or {}).get("window_id"))
                extra_flags = ["biased_window"] if win_id is not None else []
                rep_cond = condition or (f"window:{win_id}" if win_id is not None else None)
                prep_info["production_replicas"].append({
                    "replica_id": rep_id,
                    "status": rep_manifest.get("status"),
                    "window_id": win_id,
                })

                if obs_kind == "geometry":
                    # Locate trajectory (.xtc) and topology (.gro/.pdb/.cif) from replica artifacts
                    artifacts = rep_manifest.get("artifacts") if isinstance(rep_manifest.get("artifacts"), list) else []
                    xtc_path: Path | None = None
                    topo_path: Path | None = None
                    frame_map_rows: list[Mapping[str, Any]] = []
                    for art in artifacts:
                        if not isinstance(art, Mapping):
                            continue
                        role = str(art.get("semantic_role") or "")
                        rel_p = str(art.get("path") or "")
                        cand_p = (root / rel_p) if rel_p and not Path(rel_p).is_absolute() else Path(rel_p)
                        if role == "analysis_trajectory" and cand_p.suffix.lower() == ".xtc" and cand_p.is_file():
                            xtc_path = cand_p
                        elif role == "analysis_topology" and cand_p.is_file():
                            topo_path = cand_p
                        elif role == "trajectory_frame_map" and cand_p.is_file():
                            try:
                                fm_doc = json.loads(cand_p.read_text(encoding="utf-8"))
                                if isinstance(fm_doc.get("frames"), list):
                                    frame_map_rows = fm_doc["frames"]
                            except Exception:
                                pass
                    if xtc_path is not None and topo_path is not None:
                        frames_list = list(iter_structure_frames(xtc_path, topology_path=topo_path))
                        for f_idx, fr in enumerate(frames_list):
                            fm = frame_map_rows[f_idx] if f_idx < len(frame_map_rows) else {}
                            t_val = _safe_finite_float(fm.get("time_ps")) if fm else fr.time
                            seg_id = str(fm.get("segment_id") or "segment_0")
                            records.append({
                                "group": group,
                                "source_id": source_id,
                                "source_kind": "md_trajectory",
                                "canonical_obs_key": f"md:{source_id}:{rep_id}:{seg_id}:f{f_idx}",
                                "unit_id": f"md:{source_id}:{rep_id}",
                                "pair_id": None,
                                "replica_id": rep_id,
                                "segment_id": seg_id,
                                "time": t_val,
                                "time_unit": "ps",
                                "duration": _safe_finite_float(fm.get("duration_ps")) if fm else None,
                                "interval_start": None,
                                "interval_end": None,
                                "weight": None,
                                "candidate_ref": None,
                                "model_number": 1,
                                "frame_index": f_idx,
                                "structure_frame": fr,
                                "fields": {"frame_index": f_idx, "time_ps": t_val},
                                "additional_flags": list(extra_flags),
                                "condition": rep_cond,
                                "is_time_series": True,
                                "stage": "production",
                            })
                        continue

                # Stored MD analysis report JSON (all points including frame 0 — never drop frame 0!)
                report_path = root / "analysis" / f"md_analysis_replica_{rep_idx}.json"
                if report_path.is_file():
                    try:
                        rep_doc = json.loads(report_path.read_text(encoding="utf-8"))
                    except Exception:
                        rep_doc = {}
                    points = rep_doc.get("points") if isinstance(rep_doc.get("points"), list) else []
                    for f_idx, pt in enumerate(points):
                        if not isinstance(pt, Mapping):
                            continue
                        t_val = _safe_finite_float(pt.get("time_ps"))
                        seg_id = str(pt.get("segment_id") or "segment_0")
                        records.append({
                            "group": group,
                            "source_id": source_id,
                            "source_kind": "md_trajectory",
                            "canonical_obs_key": f"md:{source_id}:{rep_id}:{seg_id}:f{f_idx}",
                            "unit_id": f"md:{source_id}:{rep_id}",
                            "pair_id": None,
                            "replica_id": rep_id,
                            "segment_id": seg_id,
                            "time": t_val,
                            "time_unit": "ps",
                            "duration": _safe_finite_float(pt.get("duration_ps")),
                            "interval_start": None,
                            "interval_end": None,
                            "weight": _safe_finite_float(pt.get("weight")),
                            "candidate_ref": None,
                            "model_number": 1,
                            "frame_index": f_idx,
                            "structure_frame": None,
                            "fields": dict(pt),
                            "additional_flags": list(extra_flags),
                            "condition": rep_cond,
                            "is_time_series": True,
                            "stage": "production",
                        })
    return records, prep_info, None


async def _read_cm_source_records(
    db: Any,
    source: Mapping[str, Any],
    *,
    principal_id: str | None,
    observable: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any], int | None, dict[str, Any]]:
    """Extract full CM ensemble observations preserving propagation vs equilibrium regimes."""
    from database import ConformationalMappingRecord, ConformationalMappingRequest, Job

    req_id = str(source.get("request_id") or source.get("source_id") or "").strip()
    job_id = str(source.get("job_id") or "").strip()
    cm_req = await _db_get(db, ConformationalMappingRequest, req_id) if req_id else None
    if cm_req is None and job_id:
        res = await _db_execute(
            db,
            select(ConformationalMappingRequest)
            .where(ConformationalMappingRequest.job_id == job_id)
            .order_by(ConformationalMappingRequest.created_at.desc())
            .limit(1),
        )
        cm_req = res.scalar_one_or_none()
    if cm_req is None:
        return [], {}, None, {}
    if principal_id is not None and cm_req.principal_id != principal_id:
        raise PermissionError(f"Unauthorized access to conformational mapping request {cm_req.request_id}")

    rec_res = await _db_execute(
        db,
        select(ConformationalMappingRecord)
        .where(
            ConformationalMappingRecord.request_id == cm_req.request_id,
            ConformationalMappingRecord.record_type.in_(("ensemble", "bioemu2_mds", "bioemu2_convergence", "analysis")),
        ),
    )
    recs = list(rec_res.scalars().all())
    ensemble_doc: dict[str, Any] = {}
    mds_doc: dict[str, Any] = {}
    conv_doc: dict[str, Any] = {}
    for r in recs:
        if r.record_type == "ensemble" and isinstance(r.payload_json, Mapping):
            ensemble_doc = dict(r.payload_json)
        elif r.record_type == "bioemu2_mds" and isinstance(r.payload_json, Mapping):
            mds_doc = dict(r.payload_json)
        elif r.record_type == "bioemu2_convergence" and isinstance(r.payload_json, Mapping):
            conv_doc = dict(r.payload_json)

    job = await _db_get(db, Job, str(cm_req.job_id)) if cm_req.job_id else None
    result_root = Path(str(job.output_dir)) if (job is not None and job.output_dir) else None
    if not ensemble_doc and result_root is not None and (result_root / "cm_ensemble_v1.json").is_file():
        try:
            ensemble_doc = json.loads((result_root / "cm_ensemble_v1.json").read_text(encoding="utf-8"))
        except Exception:
            ensemble_doc = {}

    cluster_by_cid: dict[str, int] = {}
    cluster_fit_id: str | None = None
    if mds_doc:
        cids_m = mds_doc.get("candidate_ids") or []
        clabels = mds_doc.get("cluster_labels") or []
        if len(cids_m) == len(clabels):
            for c, lbl in zip(cids_m, clabels):
                cluster_by_cid[str(c)] = int(lbl)
        for pt in mds_doc.get("coordinates") or []:
            if isinstance(pt, Mapping) and pt.get("candidate_id") and pt.get("cluster_id") is not None:
                cluster_by_cid[str(pt["candidate_id"])] = int(pt["cluster_id"])
        rmsd_sha = str(mds_doc.get("source_pairwise_rmsd_sha256") or "")
        sr = mds_doc.get("stats_run") if isinstance(mds_doc.get("stats_run"), Mapping) else {}
        cluster_fit_id = f"cm_mds:{cm_req.request_id}:{rmsd_sha[:12]}:{sr.get('run_id', 'local')}"

    # Optional rollout RMSD by candidate_id
    rollout_rmsd_by_cid: dict[str, float] = {}
    if result_root is not None:
        for rel_try in ("native/bioemu2_rollout_rmsd_v1.json", "bioemu2_rollout_rmsd_v1.json"):
            rp = result_root / rel_try
            if rp.is_file():
                try:
                    r_doc = json.loads(rp.read_text(encoding="utf-8"))
                    for r_entry in r_doc.get("rollouts") or []:
                        c_list = r_entry.get("candidate_ids") or []
                        v_list = r_entry.get("rmsd_to_x0_angstrom") or []
                        if len(c_list) == len(v_list):
                            for c, rv in zip(c_list, v_list):
                                fv = _safe_finite_float(rv)
                                if fv is not None:
                                    rollout_rmsd_by_cid[str(c)] = fv
                except Exception:
                    pass

    group = str(source.get("group") or (job.name if job is not None else cm_req.request_id))
    source_id = str(cm_req.request_id)
    condition = source.get("condition")
    sampling_kind = str(ensemble_doc.get("sampling_kind") or "equilibrium")
    prop = ensemble_doc.get("propagation") if isinstance(ensemble_doc.get("propagation"), Mapping) else {}
    prop_mode = str(prop.get("propagation_mode") or "") if sampling_kind == "propagation" else ""
    is_rollout = sampling_kind == "propagation" and prop_mode == "rollout"
    expected_card = _safe_int(ensemble_doc.get("expected_cardinality"))

    records: list[dict[str, Any]] = []
    for idx, cand in enumerate(ensemble_doc.get("candidates") or ()):
        if not isinstance(cand, Mapping):
            continue
        cid = str(cand.get("candidate_id") or f"cand_{idx}")
        coords = cand.get("backend_coordinates") if isinstance(cand.get("backend_coordinates"), Mapping) else {}
        phys = cand.get("physicality") if isinstance(cand.get("physicality"), Mapping) else {}
        rel_struct = cand.get("authoritative_structure_path")
        struct_path: Path | None = None
        if isinstance(rel_struct, str) and rel_struct:
            if result_root is not None and (result_root / rel_struct).is_file():
                struct_path = result_root / rel_struct
            else:
                struct_path = _resolve_existing_path(rel_struct)

        replica_id: str | None = None
        segment_id: str | None = None
        time_val: float | None = None
        time_unit: str | None = None
        pair_id: str | None = None
        unit_id = f"cm:{source_id}:{cid}"
        if is_rollout:
            x0_idx = coords.get("x0_index", 0)
            seed_v = coords.get("ordered_seed", 0)
            samp_v = coords.get("sample_index", 0)
            replica_id = f"x0_{x0_idx}:seed_{seed_v}:s{samp_v}"
            segment_id = "rollout_0"
            time_val = _safe_finite_float(coords.get("time_ns"))
            time_unit = "ns"
            unit_id = f"cm:{source_id}:{replica_id}"
        elif sampling_kind == "propagation" and prop_mode == "endpoints":
            x0_cid = coords.get("x0_candidate_id")
            pair_id = str(x0_cid) if x0_cid else f"x0_{coords.get('x0_index', 0)}"
            time_val = _safe_finite_float(coords.get("time_ns"))
            time_unit = "ns"

        fields_map: dict[str, Any] = {
            "candidate_id": cid,
            "backend": str(ensemble_doc.get("backend") or cm_req.backend),
            "sampling_kind": sampling_kind,
            "propagation_mode": prop_mode or None,
            "physicality_status": phys.get("status"),
            "cluster_id": cluster_by_cid.get(cid),
            "rmsd_to_x0_angstrom": rollout_rmsd_by_cid.get(cid),
            **{str(k): v for k, v in coords.items()},
        }
        if isinstance(cand.get("metrics"), Mapping):
            fields_map.update(cand["metrics"])
        weight_val = _safe_finite_float(cand.get("weight"))
        extra_flags: list[str] = []
        if phys.get("status") == "rejected":
            extra_flags.append("physicality_rejected")
        records.append({
            "group": group,
            "source_id": source_id,
            "source_kind": "cm_ensemble",
            "canonical_obs_key": f"cm:{source_id}:{cid}",
            "unit_id": unit_id,
            "pair_id": pair_id,
            "replica_id": replica_id,
            "segment_id": segment_id,
            "time": time_val,
            "time_unit": time_unit,
            "duration": None,
            "interval_start": None,
            "interval_end": None,
            "weight": weight_val,
            "candidate_ref": {
                "kind": "native_observation",
                "job_id": str(cm_req.job_id or cm_req.request_id),
                "publication_ref": f"cm:{cm_req.request_id}",
                "native_record_id": cid,
            },
            "model_number": 1,
            "frame_index": int(coords.get("step_index", idx)) if is_rollout else idx,
            "structure_path": struct_path,
            "fields": fields_map,
            "additional_flags": extra_flags,
            "condition": condition,
            "is_time_series": is_rollout,
            "stage": "production",
        })
    prep_info = {
        "source_id": source_id,
        "sampling_kind": sampling_kind,
        "propagation_mode": prop_mode or None,
        "x0_sources": prop.get("x0_sources") if isinstance(prop, Mapping) else None,
        "convergence_available": bool(conv_doc),
    }
    extra_diag = {
        "cluster_fit_id": cluster_fit_id,
        "sampling_kind": sampling_kind,
        "propagation_mode": prop_mode or None,
    }
    return records, prep_info, expected_card, extra_diag


async def _read_native_generation_records(
    db: Any,
    job: Any,
    source: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], int | None, dict[str, Any]]:
    """Read COMPLETE native generation inventory (never truncated to a single page)."""
    from database import JobArtifact
    from services.rfd4_proteina_results import read_published_generation_inventory

    inv = await read_published_generation_inventory(job, db)
    all_records = inv.get("records") or []
    pop_filter = source.get("population_filter")
    pop_filter_set = {str(p) for p in pop_filter} if isinstance(pop_filter, Sequence) and not isinstance(pop_filter, (str, bytes)) else None
    selection_scope = "retained_subset" if pop_filter_set else "all_returned"

    # Pre-fetch artifact storage paths for native_document records
    art_res = await _db_execute(
        db,
        select(JobArtifact.id, JobArtifact.storage_path).where(JobArtifact.owner_job_id == str(job.id)),
    )
    art_path_by_id = {str(aid): str(spath) for aid, spath in art_res.all()}

    group = str(source.get("group") or job.name or job.id)
    source_id = str(job.id)
    condition = source.get("condition")
    records: list[dict[str, Any]] = []
    for idx, rec in enumerate(all_records):
        if not isinstance(rec, Mapping):
            continue
        pop_name = str(rec.get("population") or "")
        if pop_filter_set is not None and pop_name not in pop_filter_set:
            continue
        cand_ref = rec.get("candidate_ref") if isinstance(rec.get("candidate_ref"), Mapping) else None
        ref_digest = _canonical_sha256(cand_ref) if cand_ref else f"ord_{idx}"
        struct_path: Path | None = None
        model_num: int | None = None
        if cand_ref is not None:
            if cand_ref.get("kind") == "native_document":
                aid = str(cand_ref.get("artifact_id") or "")
                struct_path = _resolve_existing_path(art_path_by_id.get(aid))
                model_num = _safe_int(cand_ref.get("model"))
        extra_flags: list[str] = []
        if pop_name:
            extra_flags.append(f"population:{pop_name}")
        if selection_scope == "retained_subset":
            extra_flags.append("selection_scope:retained_subset")
        records.append({
            "group": group,
            "source_id": source_id,
            "source_kind": "native_generation",
            "canonical_obs_key": f"native:{source_id}:{ref_digest[:24]}",
            "unit_id": f"native:{source_id}:{ref_digest[:24]}",
            "pair_id": None,
            "replica_id": None,
            "segment_id": None,
            "time": None,
            "time_unit": None,
            "duration": None,
            "interval_start": None,
            "interval_end": None,
            "weight": _safe_finite_float(rec.get("weight")),
            "candidate_ref": deepcopy(dict(cand_ref)) if cand_ref else None,
            "model_number": model_num or 1,
            "frame_index": idx,
            "structure_path": struct_path,
            "fields": dict(rec),
            "additional_flags": extra_flags,
            "condition": condition,
            "is_time_series": False,
            "stage": "production",
        })
    req_count = _extract_requested_count_for_job(job)
    return records, req_count, {
        "selection_scope": selection_scope,
        "total_inventory_records": len(all_records),
        "selected_inventory_records": len(records),
        "record_counts": inv.get("record_counts"),
    }


async def _read_design_job_records(
    db: Any,
    job: Any,
    source: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], int | None, dict[str, Any]]:
    """Read ALL Design records for a Job — never applies representative caps or display limits."""
    from database import Design

    q = (
        select(Design)
        .options(
            defer(Design.pae_matrix, raiseload=True),
            defer(Design.stability_data, raiseload=True),
            defer(Design.residue_plddt, raiseload=True),
            defer(Design.chain_metrics, raiseload=True),
        )
        .where(Design.job_id == str(job.id))
        .order_by(Design.name.asc(), Design.id.asc())
    )
    designs = list((await _db_execute(db, q)).scalars().all())
    group = str(source.get("group") or job.name or job.id)
    source_id = str(job.id)
    condition = source.get("condition")

    # Optional explicit scientific subset filter (never silent display cap)
    artifact_group_filter = source.get("artifact_group")
    selection_scope = "retained_subset" if artifact_group_filter else "all_returned"

    records: list[dict[str, Any]] = []
    for idx, d in enumerate(designs):
        if artifact_group_filter and str(d.artifact_group or "") != str(artifact_group_filter):
            continue
        cand_ref = _design_candidate_ref(d)
        model_num = _design_model_number(d)
        unit_id = _design_parent_unit_id(d)
        fields_map: dict[str, Any] = {
            "id": str(d.id),
            "name": str(d.name),
            "plddt_overall": d.plddt_overall,
            "plddt_binder": d.plddt_binder,
            "plddt_target": d.plddt_target,
            "pae_interaction": d.pae_interaction,
            "pae_overall": d.pae_overall,
            "rmsd_overall": d.rmsd_overall,
            "rmsd_binder": d.rmsd_binder,
            "rmsd_target": d.rmsd_target,
            "conf_score": d.conf_score,
            "ptm": d.ptm,
            "iptm": d.iptm,
            "protein_iptm": d.protein_iptm,
            "ligand_iptm": d.ligand_iptm,
            "complex_iplddt": d.complex_iplddt,
            "complex_ipde": d.complex_ipde,
            "ipsae": d.ipsae,
            "ipsae_min": d.ipsae_min,
            "pdockq": d.pdockq,
            "pdockq2": d.pdockq2,
            "lis": d.lis,
            "ranking_score": d.ranking_score,
            "buried_sasa": d.buried_sasa,
            "interface_ddg": d.interface_ddg,
            "affinity_score": d.affinity_score,
            "binder_probability": d.binder_probability,
            "rog": d.rog,
            "rfd_rog": d.rfd_rog,
            "mpnn_score": d.mpnn_score,
            "fampnn_psce": d.fampnn_psce,
            "disorder": d.disorder,
            "has_clash": d.has_clash,
            "passed_screen": d.passed_screen,
            "epitope_contact_count": d.epitope_contact_count,
            "epitope_min_distance": d.epitope_min_distance,
            "target_contact_count": d.target_contact_count,
            "target_min_distance": d.target_min_distance,
            "artifact_group": d.artifact_group,
            "source_stage": d.source_stage,
            "stage_family": d.stage_family,
            "stage_mode": d.stage_mode,
            "confidence_metrics": d.confidence_metrics,
            "provenance": d.provenance,
        }
        extra_flags: list[str] = []
        if d.artifact_group:
            extra_flags.append(f"artifact_group:{d.artifact_group}")
        if selection_scope == "retained_subset":
            extra_flags.append("selection_scope:retained_subset")
        weight_val = None
        if isinstance(d.provenance, Mapping):
            weight_val = _safe_finite_float(d.provenance.get("weight"))
        records.append({
            "group": group,
            "source_id": source_id,
            "source_kind": "structure_prediction",
            "canonical_obs_key": f"design:{source_id}:{d.id}:m{model_num or 1}",
            "unit_id": unit_id,
            "pair_id": None,
            "replica_id": None,
            "segment_id": None,
            "time": None,
            "time_unit": None,
            "duration": None,
            "interval_start": None,
            "interval_end": None,
            "weight": weight_val,
            "candidate_ref": cand_ref,
            "model_number": model_num,
            "frame_index": idx,
            "structure_path": _resolve_existing_path(d.pdb_path),
            "fields": fields_map,
            "additional_flags": extra_flags,
            "condition": condition,
            "is_time_series": False,
            "stage": "production",
        })
    req_count = _extract_requested_count_for_job(job)
    return records, req_count, {
        "selection_scope": selection_scope,
        "total_designs_in_job": len(designs),
        "selected_designs": len(records),
    }


def _read_inline_source_records(
    source: Mapping[str, Any],
    *,
    source_id: str,
) -> tuple[list[dict[str, Any]], dict[str, Any], int | None]:
    group_default = str(source.get("group") or source_id)
    condition_default = source.get("condition")
    time_unit_default = source.get("time_unit")
    prep_records: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    raw_obs = source.get("observations") or []
    for idx, item in enumerate(raw_obs):
        if not isinstance(item, Mapping):
            continue
        stage = str(item.get("stage") or "production").strip().lower()
        obs_key = str(item.get("observation_id", item.get("id", f"{source_id}:obs_{idx}")))
        grp = str(item.get("group") or group_default)
        raw_fields = dict(item.get("fields") or item.get("metrics") or {})
        # Also expose top-level scalar fields not in reserved metadata
        for k, v in item.items():
            if k not in {
                "observation_id", "id", "group", "unit_id", "pair_id", "replica_id",
                "segment_id", "time", "time_unit", "duration", "interval_start",
                "interval_end", "weight", "candidate_ref", "model_number",
                "structure", "structure_path", "fields", "metrics", "exclusion_reason",
                "additional_flags", "condition", "stage", "reference_unavailable",
                "reference_unavailable_reason",
            }:
                raw_fields.setdefault(k, v)
        t_val = _safe_finite_float(item.get("time"))
        dur_val = _safe_finite_float(item.get("duration"))
        i_start = _safe_finite_float(item.get("interval_start"))
        i_end = _safe_finite_float(item.get("interval_end"))
        is_ts = any(x is not None for x in (t_val, dur_val, i_start, i_end))
        rec = {
            "group": grp,
            "source_id": source_id,
            "source_kind": "inline_observations",
            "canonical_obs_key": obs_key,
            "unit_id": str(item["unit_id"]) if item.get("unit_id") is not None else obs_key,
            "pair_id": str(item["pair_id"]) if item.get("pair_id") is not None else None,
            "replica_id": str(item["replica_id"]) if item.get("replica_id") is not None else None,
            "segment_id": str(item["segment_id"]) if item.get("segment_id") is not None else None,
            "time": t_val,
            "time_unit": str(item.get("time_unit") or time_unit_default) if (item.get("time_unit") or time_unit_default) else None,
            "duration": dur_val,
            "interval_start": i_start,
            "interval_end": i_end,
            "weight": _safe_finite_float(item.get("weight")),
            "candidate_ref": deepcopy(dict(item["candidate_ref"])) if isinstance(item.get("candidate_ref"), Mapping) else None,
            "model_number": _safe_int(item.get("model_number")),
            "frame_index": _safe_int(item.get("frame_index")) if item.get("frame_index") is not None else idx,
            "structure_dict": deepcopy(dict(item["structure"])) if isinstance(item.get("structure"), Mapping) else None,
            "structure_path": _resolve_existing_path(item.get("structure_path")),
            "fields": raw_fields,
            "upstream_exclusion": str(item["exclusion_reason"]) if item.get("exclusion_reason") else None,
            "additional_flags": [str(f) for f in (item.get("additional_flags") or []) if str(f)],
            "condition": item.get("condition", condition_default),
            "is_time_series": is_ts,
            "stage": stage,
            "reference_unavailable": bool(item.get("reference_unavailable", source.get("reference_unavailable", False))),
            "reference_unavailable_reason": item.get("reference_unavailable_reason", source.get("reference_unavailable_reason")),
        }
        if stage == "preparation" and not bool(source.get("include_preparation", False)):
            prep_records.append({
                "observation_id": obs_key,
                "group": grp,
                "time": t_val,
                "stage": "preparation",
            })
            continue
        records.append(rec)
    prep_info = {
        "source_id": source_id,
        "preparation_frames": prep_records,
        "preparation_frames_excluded_from_production": len(prep_records),
    }
    req_count = _safe_int(source.get("requested_count"))
    return records, prep_info, req_count


def _read_structure_files_records(
    source: Mapping[str, Any],
    *,
    source_id: str,
    requested_model: int | None,
) -> tuple[list[dict[str, Any]], int | None]:
    group = str(source.get("group") or source_id)
    condition = source.get("condition")
    raw_paths = source.get("paths")
    if raw_paths is None and source.get("path") is not None:
        raw_paths = [source["path"]]
    topo = source.get("topology_path")
    replica_id = str(source["replica_id"]) if source.get("replica_id") else None
    segment_id = str(source["segment_id"]) if source.get("segment_id") else None
    explicit_unit_id = str(source.get("unit_id") or source.get("parent_id")) if (source.get("unit_id") or source.get("parent_id")) else None
    records: list[dict[str, Any]] = []
    for p_idx, raw_p in enumerate(raw_paths or ()):
        p = _resolve_existing_path(raw_p)
        if p is None:
            records.append({
                "group": group,
                "source_id": source_id,
                "source_kind": "structure_files",
                "canonical_obs_key": f"file:{source_id}:{p_idx}:{Path(str(raw_p)).name}",
                "unit_id": f"file:{source_id}:{p_idx}",
                "pair_id": None,
                "replica_id": replica_id,
                "segment_id": segment_id,
                "time": None,
                "time_unit": None,
                "duration": None,
                "interval_start": None,
                "interval_end": None,
                "weight": None,
                "candidate_ref": None,
                "model_number": requested_model,
                "frame_index": p_idx,
                "structure_frame": None,
                "fields": {},
                "upstream_exclusion": "missing_structure_file",
                "additional_flags": [],
                "condition": condition,
                "is_time_series": False,
                "stage": "production",
            })
            continue
        try:
            frames = list(iter_structure_frames(p, model_number=requested_model, topology_path=topo))
        except KeyError:
            records.append({
                "group": group,
                "source_id": source_id,
                "source_kind": "structure_files",
                "canonical_obs_key": f"file:{source_id}:{p.name}:m{requested_model}",
                "unit_id": f"file:{source_id}:{p.name}",
                "pair_id": None,
                "replica_id": replica_id,
                "segment_id": segment_id,
                "time": None,
                "time_unit": None,
                "duration": None,
                "interval_start": None,
                "interval_end": None,
                "weight": None,
                "candidate_ref": None,
                "model_number": requested_model,
                "frame_index": p_idx,
                "structure_frame": None,
                "fields": {},
                "upstream_exclusion": "missing_requested_model",
                "additional_flags": [],
                "condition": condition,
                "is_time_series": False,
                "stage": "production",
            })
            continue
        for fr in frames:
            records.append({
                "group": group,
                "source_id": source_id,
                "source_kind": "structure_files",
                "canonical_obs_key": f"file:{source_id}:{p.name}:m{fr.model_number}:f{fr.frame_index}",
                "unit_id": explicit_unit_id or (f"file:{source_id}:{p.name}" if len(frames) > 1 and fr.time is None else f"file:{source_id}:{p.name}:f{fr.frame_index}"),
                "pair_id": None,
                "replica_id": replica_id,
                "segment_id": segment_id,
                "time": fr.time,
                "time_unit": fr.time_unit,
                "duration": None,
                "interval_start": None,
                "interval_end": None,
                "weight": None,
                "candidate_ref": None,
                "model_number": fr.model_number,
                "frame_index": fr.frame_index,
                "structure_frame": fr,
                "fields": {},
                "additional_flags": [],
                "condition": condition,
                "is_time_series": fr.time is not None,
                "stage": "production",
            })
    return records, _safe_int(source.get("requested_count"))


async def project_population_observations(
    db: Any,
    *,
    sources: Sequence[Mapping[str, Any]],
    definition: Mapping[str, Any],
    current_user: Any = None,
) -> PopulationProjectionResult:
    """Project heterogeneous BMS sources into one unified observation table (R2.05 / C2.05).

    Never truncates to display caps or pagination limits, never double counts repeated
    references within a group, and preserves cross-group dependence when a source occurs
    on multiple sides.
    """
    norm_def = validate_population_definition(definition)
    observable = norm_def["observable"]
    obs_kind = str(observable["kind"])
    pbc_policy = str(norm_def["pbc_policy"])
    principal_id = _extract_principal_id(current_user)

    # Step 1: Read-only fingerprints & access enforcement
    fingerprints = await compute_source_fingerprints(db, sources=sources, current_user=current_user)
    unauthorized = [fp for fp in fingerprints if not fp["accessible"]]
    if unauthorized:
        ids = ", ".join(f"{u['source_kind']}:{u['source_id']}" for u in unauthorized)
        raise PermissionError(f"Unauthorized population source(s): {ids}")

    # Step 2: Resolve global reference structure (if declared)
    global_ref_frame: StructureFrame | None = None
    global_ref_error: str | None = None
    if norm_def.get("reference_source"):
        global_ref_frame, global_ref_error = await _resolve_reference_frame(
            db, norm_def["reference_source"], principal_id=principal_id
        )
    elif obs_kind == "geometry" and str(observable.get("metric")) in _METRICS_REQUIRING_REFERENCE:
        global_ref_error = "missing_reference"

    # Pre-extract reference native contacts once if contact_fraction + global_ref_frame
    global_ref_contacts: set[tuple[Any, Any]] | None = None
    if obs_kind == "geometry" and observable.get("metric") == "contact_fraction" and global_ref_frame is not None:
        ref_c, _elig, _atoms, _pbc_u, ref_c_err = extract_contact_pairs(
            global_ref_frame,
            selection_a=observable.get("selection_a"),
            selection_b=observable.get("selection_b"),
            min_seq_sep=int(observable.get("min_seq_sep", 1)),
            cutoff_angstrom=float(observable.get("cutoff_angstrom", 4.5)),
            pbc_policy="none" if global_ref_frame.box is None and pbc_policy == "auto" else pbc_policy,
            granularity=str(observable.get("granularity", "residue")),
            strict_cutoff=bool(observable.get("strict_cutoff", False)),
            altloc_rule=str(observable.get("altloc_rule", "first")),
        )
        if ref_c_err is None:
            global_ref_contacts = ref_c

    # Step 3: Canonicalize sources, detect ignored display caps, deduplicate repeated refs within group
    raw_records: list[dict[str, Any]] = []
    requested_counts_by_group: dict[str, int] = {}
    seen_group_source: set[tuple[str, str, str]] = set()
    deduplicated_source_refs: list[dict[str, str]] = []
    ignored_cap_sources: list[dict[str, Any]] = []
    source_coverage: list[dict[str, Any]] = []
    prep_vs_prod_sources: list[dict[str, Any]] = []
    cluster_fit_ids: set[str] = set()
    missing_sources: list[dict[str, str]] = []
    groups_by_canonical_source: dict[tuple[str, str], set[str]] = defaultdict(set)
    per_source_ref_cache: dict[str, tuple[StructureFrame | None, str | None]] = {}

    for idx, src in enumerate(sources or ()):
        if not isinstance(src, Mapping):
            raise ValueError(f"sources[{idx}] must be a mapping")
        kind = _normalize_source_kind(src.get("source_kind", src.get("kind")))
        source_id = _source_identifier(src, kind, idx)
        group = str(src.get("group") or source_id)

        cap_keys_present = {k: src[k] for k in _CAP_KEYS if src.get(k) is not None}
        if cap_keys_present:
            ignored_cap_sources.append({
                "source_kind": kind,
                "source_id": source_id,
                "group": group,
                "ignored_caps": cap_keys_present,
            })

        groups_by_canonical_source[(kind, source_id)].add(group)
        gs_key = (group, kind, source_id)
        if gs_key in seen_group_source:
            deduplicated_source_refs.append({
                "group": group,
                "source_kind": kind,
                "source_id": source_id,
            })
            continue
        seen_group_source.add(gs_key)

        # Optional per-source reference override or forced unavailability (C2.23)
        src_ref_unavail = bool(src.get("reference_unavailable", False))
        src_ref_unavail_reason = str(src.get("reference_unavailable_reason") or "missing_reference") if src_ref_unavail else None
        src_ref_frame = global_ref_frame
        src_ref_error = src_ref_unavail_reason if src_ref_unavail else global_ref_error
        if not src_ref_unavail and isinstance(src.get("reference_source"), Mapping):
            ref_sig = _canonical_sha256(src["reference_source"])
            if ref_sig not in per_source_ref_cache:
                per_source_ref_cache[ref_sig] = await _resolve_reference_frame(
                    db, src["reference_source"], principal_id=principal_id
                )
            src_ref_frame, src_ref_error = per_source_ref_cache[ref_sig]

        src_records: list[dict[str, Any]] = []
        src_req_count: int | None = None
        src_extra_diag: dict[str, Any] = {}

        if kind == "inline_observations":
            src_records, p_info, src_req_count = _read_inline_source_records(src, source_id=source_id)
            if p_info.get("preparation_frames"):
                prep_vs_prod_sources.append(p_info)
        elif kind == "structure_files":
            src_records, src_req_count = _read_structure_files_records(
                src, source_id=source_id, requested_model=observable.get("model_number")
            )
        elif kind == "cm_ensemble":
            src_records, p_info, src_req_count, src_extra_diag = await _read_cm_source_records(
                db, src, principal_id=principal_id, observable=observable
            )
            if p_info:
                prep_vs_prod_sources.append(p_info)
            if src_extra_diag.get("cluster_fit_id"):
                cluster_fit_ids.add(str(src_extra_diag["cluster_fit_id"]))
        else:
            if db is None:
                missing_sources.append({"source_kind": kind, "source_id": source_id})
                continue
            from database import Job
            from services.rfd4_proteina_results import has_native_publication

            job = await _db_get(db, Job, source_id)
            if job is None:
                missing_sources.append({"source_kind": kind, "source_id": source_id})
                continue
            if not _job_principal_matches(job, principal_id):
                raise PermissionError(f"Unauthorized access to job {job.id}")
            if kind == "md_trajectory":
                src_records, p_info, src_req_count = _read_md_source_records(
                    job, src, observable=observable, pbc_policy=pbc_policy
                )
                prep_vs_prod_sources.append(p_info)
            elif kind == "native_generation" or has_native_publication(job):
                src_records, src_req_count, src_extra_diag = await _read_native_generation_records(db, job, src)
            else:
                src_records, src_req_count, src_extra_diag = await _read_design_job_records(db, job, src)

        for rec in src_records:
            rec["_src_ref_frame"] = src_ref_frame
            rec["_src_ref_error"] = src_ref_error
            rec["_src_chain_mapping"] = src.get("chain_mapping") if isinstance(src.get("chain_mapping"), Mapping) else None
            rec["_src_unit"] = src.get("value_unit")
        raw_records.extend(src_records)

        if src_req_count is not None:
            requested_counts_by_group[group] = requested_counts_by_group.get(group, 0) + int(src_req_count)
        source_coverage.append({
            "source_kind": kind,
            "source_id": source_id,
            "group": group,
            "observation_count": len(src_records),
            "requested_count": src_req_count,
            **src_extra_diag,
        })

    # Step 4: Deduplicate observations strictly WITHIN each group (no double counting)
    dedup_within_group: dict[tuple[str, str], dict[str, Any]] = {}
    duplicate_obs_within_group = 0
    for rec in raw_records:
        key = (str(rec["group"]), str(rec["canonical_obs_key"]))
        if key in dedup_within_group:
            duplicate_obs_within_group += 1
            continue
        dedup_within_group[key] = rec
    unique_records = list(dedup_within_group.values())

    # Detect cross-group shared sources and shared underlying observations (C2.05!)
    shared_sources_across_groups = {
        f"{k[0]}:{k[1]}": sorted(grps)
        for k, grps in groups_by_canonical_source.items()
        if len(grps) > 1
    }
    groups_by_obs_key: dict[str, set[str]] = defaultdict(set)
    for rec in unique_records:
        groups_by_obs_key[str(rec["canonical_obs_key"])].add(str(rec["group"]))
    shared_obs_keys = {ok for ok, grps in groups_by_obs_key.items() if len(grps) > 1}

    # Step 5: Handle PBC trajectory unwrapping per (group, source_id, replica_id, segment_id) if requested
    if obs_kind == "geometry" and pbc_policy == "unwrap":
        traj_buckets: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
        for rec in unique_records:
            if rec.get("structure_frame") is not None:
                bkey = (
                    str(rec["group"]),
                    str(rec["source_id"]),
                    str(rec.get("replica_id") or "replica_0"),
                    str(rec.get("segment_id") or "segment_0"),
                )
                traj_buckets[bkey].append(rec)
        for _bkey, bucket in traj_buckets.items():
            bucket.sort(key=lambda r: (
                r["time"] if r["time"] is not None else math.inf,
                int(r.get("frame_index", 0)),
                str(r["canonical_obs_key"]),
            ))
            frames = [r["structure_frame"] for r in bucket]
            try:
                unwrapped_coords = unwrap_trajectory_coords([f.coords for f in frames], [f.box for f in frames])
                for rec, u_coords in zip(bucket, unwrapped_coords):
                    fr = rec["structure_frame"]
                    rec["structure_frame"] = StructureFrame(
                        atoms=fr.atoms,
                        coords=u_coords,
                        box=fr.box,
                        model_number=fr.model_number,
                        frame_index=fr.frame_index,
                        time=fr.time,
                        time_unit=fr.time_unit,
                        step=fr.step,
                        source_path=fr.source_path,
                        source_sha256=fr.source_sha256,
                        length_unit=fr.length_unit,
                    )
            except MissingPeriodicBoxError:
                for rec in bucket:
                    rec["upstream_exclusion"] = rec.get("upstream_exclusion") or "missing_periodic_box"

    # Step 6: Deterministic canonical ordering (order-invariant under input reordering!)
    explicit_group_order = definition.get("group_order")
    observed_groups_sorted = sorted({str(r["group"]) for r in unique_records})
    if isinstance(explicit_group_order, Sequence) and not isinstance(explicit_group_order, (str, bytes)):
        group_order = [str(g) for g in explicit_group_order]
        for g in observed_groups_sorted:
            if g not in group_order:
                group_order.append(g)
    else:
        group_order = observed_groups_sorted
    group_rank = {g: i for i, g in enumerate(group_order)}

    def _row_sort_key(rec: Mapping[str, Any]) -> tuple[Any, ...]:
        g_idx = group_rank.get(str(rec["group"]), 10**9)
        if rec.get("is_time_series"):
            t = rec.get("time")
            return (
                g_idx,
                str(rec["source_id"]),
                str(rec.get("replica_id") or ""),
                str(rec.get("segment_id") or ""),
                0 if t is not None else 1,
                float(t) if t is not None else 0.0,
                int(rec.get("frame_index", 0)),
                str(rec["canonical_obs_key"]),
            )
        return (g_idx, str(rec["source_id"]), str(rec["canonical_obs_key"]))

    unique_records.sort(key=_row_sort_key)

    # Step 7: Measure observables & classify under norm_def
    event_mode = str(norm_def["event_mode"])
    indicator_keys = (
        [str(norm_def["target_state"])]
        if event_mode == "binary"
        else [str(r["label"]) for r in norm_def["state_rules"]]
    )
    col_states: list[str | None] = []
    col_indicators: dict[str, list[int | None]] = {k: [] for k in indicator_keys}
    col_groups: list[str | None] = []
    col_obs_ids: list[str] = []
    col_unit_ids: list[str | None] = []
    col_pair_ids: list[str | None] = []
    col_replica_ids: list[str | None] = []
    col_segment_ids: list[str | None] = []
    col_times: list[float | None] = []
    col_durations: list[float | None] = []
    col_starts: list[float | None] = []
    col_ends: list[float | None] = []
    col_weights: list[float | None] = []
    col_values: list[float | None] = []
    col_excl: list[str | None] = []
    col_flags: list[list[str]] = []
    col_source_ids: list[str] = []
    col_cand_refs: list[dict[str, Any] | None] = []
    col_model_nums: list[int | None] = []
    raw_values: list[Any] = []
    upstream_exclusions: list[str | None] = []

    excluded_by_reason: Counter[str] = Counter()
    state_counts: Counter[str] = Counter()
    conditions_by_group: dict[str, set[str]] = defaultdict(set)
    atom_mapping_samples: dict[str, Any] = {}
    pbc_applied_count = 0
    any_time_series = False
    any_non_time_series = False
    any_weights = False
    time_units_seen: set[str] = set()

    for rec in unique_records:
        grp = str(rec["group"])
        canon_key = str(rec["canonical_obs_key"])
        if rec.get("condition") is not None:
            conditions_by_group[grp].add(str(rec["condition"]))
        if rec.get("is_time_series"):
            any_time_series = True
        else:
            any_non_time_series = True
        if rec.get("time_unit"):
            time_units_seen.add(str(rec["time_unit"]))
        if rec.get("weight") is not None:
            any_weights = True

        # Scope observation_id when same canonical entity appears in >1 group so Stats Toolkit preserves both sides
        if canon_key in shared_obs_keys:
            obs_id = f"group:{grp}|{canon_key}"
            pair_id = rec.get("pair_id") or canon_key
            unit_id = canon_key
        else:
            obs_id = canon_key
            pair_id = rec.get("pair_id")
            unit_id = rec.get("unit_id")

        up_excl: str | None = rec.get("upstream_exclusion")
        measured_raw: Any = None
        extra_flags = list(rec.get("additional_flags") or [])
        src_unit = rec.get("_src_unit")

        if up_excl is None:
            if obs_kind == "geometry":
                metric = str(observable.get("metric"))
                ref_unavail = bool(rec.get("reference_unavailable", False))
                ref_err = str(rec.get("reference_unavailable_reason") or "missing_reference") if ref_unavail else rec.get("_src_ref_error")
                ref_frame = None if ref_unavail else rec.get("_src_ref_frame")
                if metric in _METRICS_REQUIRING_REFERENCE and (ref_frame is None or ref_err is not None):
                    up_excl = ref_err or "missing_reference"
                else:
                    fr: StructureFrame | None = rec.get("structure_frame")
                    if fr is None:
                        req_model = observable.get("model_number") or rec.get("model_number")
                        if rec.get("structure_dict") is not None:
                            try:
                                fr = load_structure_frame(rec["structure_dict"], model_number=req_model)
                            except KeyError:
                                up_excl = "missing_requested_model"
                            except Exception:
                                up_excl = "invalid_structure"
                        elif rec.get("structure_path") is not None:
                            try:
                                fr = load_structure_frame(rec["structure_path"], model_number=req_model)
                            except KeyError:
                                up_excl = "missing_requested_model"
                            except Exception:
                                up_excl = "invalid_structure"
                        else:
                            up_excl = "missing_structure"
                    if up_excl is None and fr is not None:
                        try:
                            meas = evaluate_geometry_observable(
                                fr,
                                observable,
                                reference_frame=ref_frame,
                                pbc_policy=pbc_policy,
                                reference_contact_pairs=global_ref_contacts if ref_frame is global_ref_frame else None,
                                chain_mapping=rec.get("_src_chain_mapping") or observable.get("chain_mapping"),
                                alignment_mode=str(observable.get("alignment_mode", "explicit")),
                            )
                            if meas.pbc_applied:
                                pbc_applied_count += 1
                            if not meas.eligible:
                                up_excl = meas.exclusion_reason or "geometry_failed"
                            else:
                                measured_raw = meas.value
                                src_unit = meas.unit
                            # Record canonical atom mapping once per source for inspection / viewer linking (C2.22)
                            sid_key = str(rec["source_id"])
                            if sid_key not in atom_mapping_samples and meas.resolved_atoms:
                                atom_mapping_samples[sid_key] = {
                                    "resolved_atoms": meas.resolved_atoms[:64],
                                    "fit_atoms": meas.fit_atoms[:64],
                                    "mapping_metadata": meas.mapping_metadata,
                                    "rotation_det": meas.rotation_det,
                                }
                        except GeometryError as exc:
                            up_excl = str(exc) or "geometry_error"
            else:
                # Stored field, categorical, or cluster_assignment
                if rec.get("reference_unavailable"):
                    up_excl = str(rec.get("reference_unavailable_reason") or "missing_reference")
                elif norm_def.get("reference_source") and rec.get("_src_ref_error") is not None:
                    up_excl = str(rec["_src_ref_error"])
                else:
                    field_name = str(observable.get("field") or "")
                    measured_raw = _extract_nested_field(rec.get("fields"), field_name)
                    if measured_raw is None:
                        up_excl = "missing_value"

        state_lbl, ev_row, excl_reason, cls_flags, canon_val = classify_value(
            measured_raw,
            norm_def,
            upstream_exclusion=up_excl,
            source_unit=src_unit,
        )
        all_flags = list(dict.fromkeys([*extra_flags, *cls_flags]))
        if excl_reason is not None:
            excluded_by_reason[excl_reason] += 1
        elif state_lbl is not None:
            state_counts[state_lbl] += 1

        col_states.append(state_lbl)
        for k in indicator_keys:
            col_indicators[k].append(ev_row.get(k))
        col_groups.append(grp)
        col_obs_ids.append(obs_id)
        col_unit_ids.append(unit_id)
        col_pair_ids.append(pair_id)
        col_replica_ids.append(rec.get("replica_id"))
        col_segment_ids.append(rec.get("segment_id"))
        col_times.append(rec.get("time"))
        col_durations.append(rec.get("duration"))
        col_starts.append(rec.get("interval_start"))
        col_ends.append(rec.get("interval_end"))
        col_weights.append(rec.get("weight"))
        col_values.append(canon_val)
        col_excl.append(excl_reason)
        col_flags.append(all_flags)
        col_source_ids.append(str(rec["source_id"]))
        col_cand_refs.append(rec.get("candidate_ref"))
        col_model_nums.append(rec.get("model_number"))
        raw_values.append(measured_raw)
        upstream_exclusions.append(up_excl)

    # Step 8: Infer truthful sampling_basis & unit_of_independence (C2.05 never claims false independence!)
    requested_basis = definition.get("sampling_basis")
    requested_unit = definition.get("unit_of_independence")
    dependence_notes: list[str] = []

    # Check whether multiple observations share a parent unit_id within the same group
    nested_within_group = False
    units_per_group: dict[str, set[str]] = defaultdict(set)
    for g, u in zip(col_groups, col_unit_ids):
        if g is not None and u is not None:
            if u in units_per_group[g]:
                nested_within_group = True
            units_per_group[g].add(u)

    has_shared_cross_group = bool(shared_sources_across_groups or shared_obs_keys)
    has_explicit_pairs = any(p is not None for p in col_pair_ids)

    if has_shared_cross_group:
        dependence_notes.append("shared_source_across_groups_not_independent")
        if requested_basis == "independent":
            dependence_notes.append("shared_source_across_groups_overrides_independent")
        if any_time_series and any_non_time_series:
            sampling_basis = "unknown"
            unit_of_independence = "unknown"
        elif has_explicit_pairs:
            sampling_basis = "paired"
            unit_of_independence = "paired_unit"
        else:
            sampling_basis = "unknown"
            unit_of_independence = "unknown"
    elif requested_basis in {"independent", "paired", "nested", "time_series", "weighted", "unknown"}:
        sampling_basis = str(requested_basis)
        if requested_unit in {"observation", "parent", "paired_unit", "replica", "block", "unknown"}:
            unit_of_independence = str(requested_unit)
        else:
            unit_of_independence = {
                "independent": "observation",
                "paired": "paired_unit",
                "nested": "parent",
                "time_series": "replica" if any(r is not None for r in col_replica_ids) else "block",
                "weighted": "unknown",
                "unknown": "unknown",
            }[sampling_basis]
    else:
        if any_time_series and any_non_time_series:
            sampling_basis = "unknown"
            unit_of_independence = "unknown"
            dependence_notes.append("mixed_sampling_regimes_kept_distinct")
        elif any_time_series:
            sampling_basis = "time_series"
            unit_of_independence = "replica" if any(r is not None for r in col_replica_ids) else "block"
        elif any_weights:
            sampling_basis = "weighted"
            unit_of_independence = "unknown"
        elif has_explicit_pairs and len(group_order) >= 2:
            sampling_basis = "paired"
            unit_of_independence = "paired_unit"
        elif nested_within_group:
            sampling_basis = "nested"
            unit_of_independence = "parent"
        else:
            sampling_basis = "independent"
            unit_of_independence = "observation"

    time_unit_resolved: str | None = None
    if len(time_units_seen) == 1:
        time_unit_resolved = next(iter(time_units_seen))
    elif len(time_units_seen) > 1:
        dependence_notes.append(f"mixed_time_units:{sorted(time_units_seen)}")

    mapping_diagnostics: dict[str, Any] = {
        "source_coverage": source_coverage,
        "missing_sources": missing_sources,
        "deduplicated_source_refs": deduplicated_source_refs,
        "duplicate_observation_count": duplicate_obs_within_group,
        "representative_cap_ignored": bool(ignored_cap_sources),
        "ignored_cap_sources": ignored_cap_sources,
        "shared_sources_across_groups": shared_sources_across_groups,
        "shared_observation_count_across_groups": len(shared_obs_keys),
        "dependence_notes": dependence_notes,
        "excluded_by_reason": dict(sorted(excluded_by_reason.items())),
        "eligible_count": len(unique_records) - sum(excluded_by_reason.values()),
        "excluded_count": sum(excluded_by_reason.values()),
        "state_counts_preview": dict(sorted(state_counts.items())),
        "conditions_by_group": {g: sorted(c) for g, c in sorted(conditions_by_group.items())},
        "pbc_policy": pbc_policy,
        "pbc_applied_count": pbc_applied_count,
        "atom_mapping_by_source": atom_mapping_samples,
        "cluster_fit_ids": sorted(cluster_fit_ids),
        "has_rule_ambiguity": bool(norm_def.get("has_ambiguity")),
        "rule_conflicts": list(norm_def.get("rule_conflicts") or []),
    }

    preparation_vs_production: dict[str, Any] = {
        "separated": True,
        "sources": prep_vs_prod_sources,
        "preparation_frames_excluded_from_production": sum(
            int(s.get("preparation_frames_excluded_from_production", 0))
            for s in prep_vs_prod_sources
        ),
    }

    return PopulationProjectionResult(
        schema_version=POPULATION_PROJECTION_SCHEMA,
        row_count=len(unique_records),
        columns={
            "states": col_states,
            "event_indicators": col_indicators,
            "groups": col_groups,
            "observation_ids": col_obs_ids,
            "unit_ids": col_unit_ids,
            "pair_ids": col_pair_ids,
            "replica_ids": col_replica_ids,
            "segment_ids": col_segment_ids,
            "times": col_times,
            "durations": col_durations,
            "interval_starts": col_starts,
            "interval_ends": col_ends,
            "weights": col_weights,
            "values": col_values,
            "exclusion_reasons": col_excl,
            "additional_flags": col_flags,
            "source_ids": col_source_ids,
            "candidate_refs": col_cand_refs,
            "model_numbers": col_model_nums,
        },
        sampling_basis=sampling_basis,
        event_mode=event_mode,
        unit_of_independence=unit_of_independence,
        categories=list(norm_def["categories"]),
        group_order=group_order,
        requested_counts_by_group=requested_counts_by_group,
        source_fingerprints=fingerprints,
        mapping_diagnostics=mapping_diagnostics,
        preparation_vs_production=preparation_vs_production,
        definition_digest=str(norm_def["definition_digest"]),
        definition=norm_def,
        unknown_labels=list(norm_def["unknown_labels"]),
        time_unit=time_unit_resolved,
        weight_source=str(definition.get("weight_source")) if definition.get("weight_source") else ("external" if any_weights else None),
        raw_values=raw_values,
        upstream_exclusions=upstream_exclusions,
    )


def reclassify_projection(
    base_projection: PopulationProjectionResult,
    new_definition: Mapping[str, Any],
) -> PopulationProjectionResult:
    """Reclassify an existing projection under an alternate rule definition without re-measuring.

    Requires identical measurement_digest (same observable, PBC policy, and reference_source);
    reuses the measured values column directly (R2.23).
    """
    norm_new = validate_population_definition(new_definition)
    base_def = base_projection.definition
    if base_def and base_def.get("measurement_digest") != norm_new.get("measurement_digest"):
        raise ValueError(
            "Cannot reuse measured values: observable, pbc_policy, or reference_source changed; re-project required"
        )

    event_mode = str(norm_new["event_mode"])
    indicator_keys = (
        [str(norm_new["target_state"])]
        if event_mode == "binary"
        else [str(r["label"]) for r in norm_new["state_rules"]]
    )
    n = base_projection.row_count
    raw_vals = base_projection.raw_values if len(base_projection.raw_values) == n else list(base_projection.columns["values"])
    up_excls = base_projection.upstream_exclusions if len(base_projection.upstream_exclusions) == n else [None] * n
    base_flags = base_projection.columns.get("additional_flags") or [[] for _ in range(n)]

    new_states: list[str | None] = []
    new_indicators: dict[str, list[int | None]] = {k: [] for k in indicator_keys}
    new_values: list[float | None] = []
    new_excl: list[str | None] = []
    new_flags: list[list[str]] = []
    excluded_by_reason: Counter[str] = Counter()
    state_counts: Counter[str] = Counter()

    for idx in range(n):
        # Strip previous classification-only overlap flags before re-applying
        preserved_flags = [
            f for f in base_flags[idx]
            if f not in {"ambiguous_rule_overlap", "resolved_by_precedence"} and not f.startswith("overlap_rule:")
        ]
        state_lbl, ev_row, excl_reason, cls_flags, canon_val = classify_value(
            raw_vals[idx],
            norm_new,
            upstream_exclusion=up_excls[idx],
        )
        if excl_reason is not None:
            excluded_by_reason[excl_reason] += 1
        elif state_lbl is not None:
            state_counts[state_lbl] += 1
        new_states.append(state_lbl)
        for k in indicator_keys:
            new_indicators[k].append(ev_row.get(k))
        new_values.append(canon_val)
        new_excl.append(excl_reason)
        new_flags.append(list(dict.fromkeys([*preserved_flags, *cls_flags])))

    new_cols = deepcopy(base_projection.columns)
    new_cols["states"] = new_states
    new_cols["event_indicators"] = new_indicators
    new_cols["values"] = new_values
    new_cols["exclusion_reasons"] = new_excl
    new_cols["additional_flags"] = new_flags

    new_diag = deepcopy(base_projection.mapping_diagnostics)
    new_diag["excluded_by_reason"] = dict(sorted(excluded_by_reason.items()))
    new_diag["eligible_count"] = n - sum(excluded_by_reason.values())
    new_diag["excluded_count"] = sum(excluded_by_reason.values())
    new_diag["state_counts_preview"] = dict(sorted(state_counts.items()))
    new_diag["reused_measured_values"] = True
    new_diag["has_rule_ambiguity"] = bool(norm_new.get("has_ambiguity"))
    new_diag["rule_conflicts"] = list(norm_new.get("rule_conflicts") or [])

    return PopulationProjectionResult(
        schema_version=POPULATION_PROJECTION_SCHEMA,
        row_count=n,
        columns=new_cols,
        sampling_basis=base_projection.sampling_basis,
        event_mode=event_mode,
        unit_of_independence=base_projection.unit_of_independence,
        categories=list(norm_new["categories"]),
        group_order=list(base_projection.group_order),
        requested_counts_by_group=dict(base_projection.requested_counts_by_group),
        source_fingerprints=deepcopy(base_projection.source_fingerprints),
        mapping_diagnostics=new_diag,
        preparation_vs_production=deepcopy(base_projection.preparation_vs_production),
        definition_digest=str(norm_new["definition_digest"]),
        definition=norm_new,
        unknown_labels=list(norm_new["unknown_labels"]),
        time_unit=base_projection.time_unit,
        weight_source=base_projection.weight_source,
        raw_values=list(raw_vals),
        upstream_exclusions=list(up_excls),
    )
