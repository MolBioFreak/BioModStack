"""Default scientific contract for new supported core-protein jobs.

Provenance is authority. Params are transport only. This module does not infer
scientific correspondence, units, residue scopes, or metric meaning. Producers
must supply approved descriptors and consumers must supply trusted source identity.
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat
import threading
from types import MappingProxyType
from typing import Any
import weakref

REVISION_KEY = "core_protein_scientific_contract"
REVISION = 1

# Exact model/mode inventory: config/models/*.yaml and nextflow.py explicit
# routes. No inference from the generic protein_design.nf fallback. ESMFold2
# complex is deliberately absent: its registry admits only predict today.
SUPPORTED_CALLERS = MappingProxyType({
    **{(model, mode): "structure_prediction" for model in ("boltz2", "protenix", "opendde") for mode in ("predict", "complex")},
    ("esmfold2", "predict"): "structure_prediction",
    **{("boltzgen", mode): "boltzgen" for mode in (
        "ligand_binder", "ntp_binder", "scaffold_around_ligand", "backbone_docking", "nanobody_binder", "peptide_binder", "protein_binder", "antibody_binder")},
    **{("boltzgen_child", mode): "boltzgen" for mode in ("nanobody_binder", "peptide_binder", "protein_binder")},
    **{("fampnn", mode): "fampnn" for mode in ("design", "fixed_backbone", "binder_design")},
    ("fampnn_child", "sequence_design"): "fampnn",
    **{("antibody_denovo", mode): "antibody" for mode in (
        "antibody_denovo_pipeline", "antibody_refinement_pipeline", "backbone", "sequence",
        "validation", "immunogenicity", "stability", "maturation")},
    **{("antibody_child", mode): "antibody" for mode in ("validation", "validation_batch")},
    ("protein_modification_experimental", "de_novo_design"): "protein_design",
    ("protein_modification_experimental", "region_redesign"): "local_redesign",
    ("protein_local_redesign", "local_redesign"): "local_redesign",
})



def reject_reserved_marker(payload: Any) -> None:
    """Reject the exact reserved key anywhere in an untrusted JSON payload."""
    pending = [payload]
    while pending:
        value = pending.pop()
        if isinstance(value, Mapping):
            reserved = {REVISION_KEY, 'core_protein_requested_params', 'esmf_msa_preparation',
                        'esmf_requested_settings_json', 'esmf_msa_preparation_json',
                        'fampnn_analysis_policy', 'fampnn_analysis_declaration',
                        'fampnn_analysis_declaration_path', 'fampnn_analysis_declaration_sha256'}
            forged = reserved.intersection(value)
            if forged:
                raise ValueError(f"{sorted(forged)[0]} is server-owned")
            pending.extend(value.values())
        elif isinstance(value, (list, tuple)):
            pending.extend(value)


def _revision(value: Any) -> int:
    if type(value) is not int or value != REVISION:
        raise ValueError("invalid core protein scientific contract revision")
    return REVISION


def revision_for_job(job: Any) -> int | None:
    """Read only trusted persisted Job.provenance; invalid is never legacy."""
    provenance = getattr(job, "provenance", None)
    if provenance is None:
        return None
    if not isinstance(provenance, Mapping):
        raise ValueError("invalid scientific revision provenance")
    return _revision(provenance[REVISION_KEY]) if REVISION_KEY in provenance else None


def _boltz_complex_has_non_protein(params: Mapping[str, Any] | None) -> bool:
    if not isinstance(params, Mapping):
        return False
    components = params.get("complex_components")
    if isinstance(components, (list, tuple)) and components:
        for comp in components:
            if isinstance(comp, Mapping):
                ctype = str(comp.get("type") or "").strip().lower()
                if ctype and ctype != "protein":
                    return True
    complex_json_path = params.get("complex_json_path")
    if isinstance(complex_json_path, str) and complex_json_path.strip():
        try:
            from pathlib import Path
            raw = Path(complex_json_path).read_text(encoding="utf-8")
            parsed = json.loads(raw)
            file_components = parsed.get("components") if isinstance(parsed, dict) else None
            if isinstance(file_components, list):
                for comp in file_components:
                    if isinstance(comp, Mapping):
                        ctype = str(comp.get("type") or "").strip().lower()
                        if ctype and ctype != "protein":
                            return True
        except (OSError, ValueError, TypeError):
            pass
    return False


def admission_revision(model_id: str, mode: str, *, parent: Any = None,
                       scientific_child: bool = False,
                       params: Mapping[str, Any] | None = None) -> int | None:
    """Assign the current contract to every new supported core-protein job.

    Parent/child metadata is not revision authority. Existing persisted rows and
    true same-attempt resumes use revision_for_job instead of this function.
    """
    caller = (model_id, mode)
    if caller not in SUPPORTED_CALLERS:
        return None
    if caller == ("boltz2", "complex") and _boltz_complex_has_non_protein(params):
        return None
    return REVISION


def admitted_payload(params: Mapping, provenance: Mapping, revision: int | None) -> tuple[dict, dict]:
    """Copy validated inputs; never copy results or modify historical rows."""
    reject_reserved_marker(params)
    reject_reserved_marker(provenance)
    new_params, new_provenance = deepcopy(dict(params)), deepcopy(dict(provenance))
    if revision is not None:
        new_params[REVISION_KEY] = new_provenance[REVISION_KEY] = _revision(revision)
    return new_params, new_provenance


def workflow_params(job: Any, params: Mapping) -> dict:
    """Rebuild the transport marker from persisted authority, without mutation."""
    result = deepcopy(dict(params))
    result.pop(REVISION_KEY, None)
    result.pop("remote_result_policy", None)
    result.pop('fampnn_analysis_declaration', None)
    result.pop('fampnn_analysis_policy', None)
    reject_reserved_marker(result)
    revision = revision_for_job(job)
    if revision is not None:
        result[REVISION_KEY] = revision
        if getattr(job, 'model_id', None) in {'boltzgen', 'boltzgen_child'}:
            from services.boltzgen_request_compatibility import compile_boltzgen_settings
            result = compile_boltzgen_settings(result, mode=getattr(job, 'mode', None))
        declaration = (getattr(job, 'provenance', None) or {}).get('fampnn_analysis_declaration')
        if declaration is not None:
            result['fampnn_analysis_declaration'] = deepcopy(declaration)
    return result


_DESCRIPTOR_KEYS = frozenset({"metric_key", "unit", "direction", "scope", "producer_version", "derivation_version"})
_SOURCE_KEYS = frozenset({"artifact_sha256", "candidate_id", "document_id"})
_METRIC_KEYS = _DESCRIPTOR_KEYS | {"state", "value", "reason_code", "source"}


def _closed(payload: Any, keys: frozenset | set, label: str) -> dict:
    if not isinstance(payload, Mapping) or set(payload) != keys:
        raise ValueError(f"{label} requires exact schema fields")
    return dict(payload)


def _text(value: Any, label: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} requires nonempty text")


def validate_descriptor(payload: Any) -> dict:
    """Same key/unit/direction/scope vocabulary as design_metrics.metric_record.

    No aliases or unit inference. Owner-supplied descriptors establish exact
    meaning; this foundation intentionally does not introduce a metric registry.
    """
    descriptor = _closed(payload, _DESCRIPTOR_KEYS, "metric descriptor")
    for key, value in descriptor.items():
        _text(value, key)
    if descriptor["direction"] not in {"lower_is_better", "higher_is_better", "neutral"}:
        raise ValueError("invalid metric direction")
    return descriptor


def _source(payload: Any) -> dict:
    source = _closed(payload, _SOURCE_KEYS, "metric source")
    for key, value in source.items():
        _text(value, key)
    if not re.fullmatch(r"[0-9a-f]{64}", source["artifact_sha256"]):
        raise ValueError("invalid source artifact SHA-256")
    return source


def validate_metric(payload: Any, *, expected_source: Mapping | None = None) -> dict:
    """Validate representation; external source authority is required at ingestion.

    Identity equality is necessary, not biological correspondence proof. The
    caller must establish candidate/document mapping, not infer it from filenames,
    sorting, lengths or hashes. No existing legacy records are rewritten here.
    """
    metric = _closed(payload, _METRIC_KEYS, "metric")
    validate_descriptor({key: metric[key] for key in _DESCRIPTOR_KEYS})
    state, value, reason = metric["state"], metric["value"], metric["reason_code"]
    if state == "ok":
        if type(value) not in (int, float) or (isinstance(value, float) and not math.isfinite(value)):
            raise ValueError("ok metric requires a finite real scalar, without coercion")
        if reason is not None:
            raise ValueError("ok metric requires null reason_code")
    elif state in ("unavailable", "invalid"):
        if value is not None:
            raise ValueError("non-ok metric requires null value")
        _text(reason, "reason_code")
    else:
        raise ValueError("invalid metric state")
    metric["source"] = _source(metric["source"])
    if expected_source is not None and metric["source"] != _source(expected_source):
        raise ValueError("metric source does not match trusted candidate/document/source authority")
    return metric


def validate_metrics(payloads: list, descriptors: list, *, expected_source: Mapping) -> list[dict]:
    """Validate an exact descriptor set and reject duplicate/conflicting IDs."""
    expected_source = _source(expected_source)
    if type(payloads) is not list or type(descriptors) is not list:
        raise ValueError("metrics and descriptors require lists")
    by_id = {}
    for payload in descriptors:
        descriptor = validate_descriptor(payload)
        key = descriptor["metric_key"]
        if key in by_id:
            raise ValueError("duplicate metric descriptor ID")
        by_id[key] = descriptor
    result, seen = [], set()
    for payload in payloads:
        metric = validate_metric(payload, expected_source=expected_source)
        key = metric["metric_key"]
        if key in seen:
            raise ValueError("duplicate metric ID")
        if {field: metric[field] for field in _DESCRIPTOR_KEYS} != by_id.get(key):
            raise ValueError("metric descriptor conflict or unknown metric ID")
        seen.add(key)
        result.append(metric)
    if seen != set(by_id):
        raise ValueError("missing required metric envelope")
    return result


_VERIFIED_ARTIFACT_STAMPS_LOCK = threading.Lock()
_VERIFIED_ARTIFACT_STAMPS: OrderedDict[tuple[Any, ...], int] = OrderedDict()
_VERIFIED_ARTIFACT_STAMPS_MAX = 4096
_READ_SCOPED_PUB_CACHE: "weakref.WeakKeyDictionary[Any, dict[tuple[str, str], Any]]" = weakref.WeakKeyDictionary()


def clear_verified_artifact_stamps() -> None:
    """Clear the process-level verified scientific artifact stamp cache."""
    with _VERIFIED_ARTIFACT_STAMPS_LOCK:
        _VERIFIED_ARTIFACT_STAMPS.clear()


def hydrate_candidate_publication(job: Any, *, cache_key_obj: Any = None) -> Any:
    """Hydrate Job.provenance['core_protein_candidate_publication'] once per request scope."""
    from services.storage_blobs import hydrate_if_blob_ref, is_blob_ref

    raw = (getattr(job, "provenance", None) or {}).get("core_protein_candidate_publication")
    if not is_blob_ref(raw):
        return raw
    if cache_key_obj is not None:
        try:
            bucket = _READ_SCOPED_PUB_CACHE.get(cache_key_obj)
        except TypeError:
            bucket = None
        cache_key = (str(getattr(job, "id", "")), str(raw.get("sha256", "")))
        if bucket is not None and cache_key in bucket:
            return bucket[cache_key]
        hydrated = hydrate_if_blob_ref(raw)
        try:
            if bucket is None:
                bucket = {}
                _READ_SCOPED_PUB_CACHE[cache_key_obj] = bucket
            bucket[cache_key] = hydrated
        except TypeError:
            pass
        return hydrated
    return hydrate_if_blob_ref(raw)


def verified_regular_artifact(
    root: Path,
    key: str,
    expected_sha256: str,
    *,
    expected_size: int | None = None,
    allow_empty: bool = False,
) -> tuple[dict[str, str], int]:
    """Verify one immutable regular file with O_NOFOLLOW traversal and full stat+inode+mode+ctime stamp.

    On warm hits for unchanged regular files, verifies O_NOFOLLOW component traversal,
    realpath containment, S_ISREG, and (dev, ino, mode, size, mtime_ns, ctime_ns)
    against the previously full-body-hashed digest without re-reading the body.
    Any change in inode, mode, size, mtime_ns, ctime_ns, realpath, or expected digest
    forces a full descriptor-bound SHA-256 read and verification.
    """
    if not isinstance(key, str) or not key or "\\" in key:
        raise ValueError("invalid publication artifact key")
    parts = PurePosixPath(key)
    if parts.is_absolute() or parts.as_posix() != key or any(p in (".", "..") for p in parts.parts):
        raise ValueError("noncanonical publication artifact key")
    root_path = Path(root)
    root_real = os.path.realpath(root_path)
    fd = os.open(root_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in parts.parts[:-1]:
            next_fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        data_fd = os.open(parts.parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)
    try:
        before = os.fstat(data_fd)
        if not stat.S_ISREG(before.st_mode) or (before.st_mode & 0o7000):
            raise ValueError("publication artifact is not regular")
        if not allow_empty and before.st_size == 0:
            raise ValueError("empty publication artifact")
        if expected_size is not None and before.st_size != expected_size:
            raise ValueError("changed native publication artifact")
        full_path = root_path / key
        real_target = os.path.realpath(full_path)
        if real_target != root_real and not real_target.startswith(root_real + os.sep):
            raise ValueError("publication artifact escapes root")
        stamp = (
            root_real,
            key,
            real_target,
            before.st_dev,
            before.st_ino,
            before.st_mode,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
            expected_sha256,
        )
        with _VERIFIED_ARTIFACT_STAMPS_LOCK:
            cached_size = _VERIFIED_ARTIFACT_STAMPS.get(stamp)
            if cached_size is not None:
                _VERIFIED_ARTIFACT_STAMPS.move_to_end(stamp)
                return {"path": str(full_path), "sha256": expected_sha256}, cached_size
        digest = hashlib.sha256()
        size = 0
        while True:
            chunk = os.read(data_fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
        if not allow_empty and size == 0:
            raise ValueError("empty publication artifact")
        if digest.hexdigest() != expected_sha256 or (expected_size is not None and size != expected_size):
            raise ValueError("changed native publication artifact")
        after = os.fstat(data_fd)
        if (
            (after.st_dev, after.st_ino, after.st_mode, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
            == (before.st_dev, before.st_ino, before.st_mode, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        ):
            with _VERIFIED_ARTIFACT_STAMPS_LOCK:
                _VERIFIED_ARTIFACT_STAMPS[stamp] = size
                _VERIFIED_ARTIFACT_STAMPS.move_to_end(stamp)
                while len(_VERIFIED_ARTIFACT_STAMPS) > _VERIFIED_ARTIFACT_STAMPS_MAX:
                    _VERIFIED_ARTIFACT_STAMPS.popitem(last=False)
        return {"path": str(full_path), "sha256": expected_sha256}, size
    finally:
        os.close(data_fd)


def _consumer_for_job(job: Any):
    if job is None or revision_for_job(job) != 1:
        raise ValueError('missing_native_spatial_authority')
    if job.model_id in ('boltz', 'boltz2'):
        from services import boltz_scientific_consumer
        return boltz_scientific_consumer
    if job.model_id == 'protenix':
        from services import protenix_scientific_consumer
        return protenix_scientific_consumer
    if job.model_id == 'opendde':
        from services import opendde_scientific_consumer
        return opendde_scientific_consumer
    if job.model_id == 'esmfold2':
        from services import esmfold2_scientific_consumer
        return esmfold2_scientific_consumer
    return None


async def native_spatial_consumer(design, session, *, job=None):
    """Model applicability comes from the owning Job, never the revision alone.

    Native token arrays and structure-residue axes stay distinct. Marked
    families must not borrow another model's B-factor or axis semantics.
    """
    from sqlalchemy import select
    from database import Job
    with session.no_autoflush:
        if job is None or str(getattr(job, 'id', None)) != str(design.job_id):
            job = await session.scalar(select(Job).where(Job.id == design.job_id))
        return _consumer_for_job(job)


async def scientific_document(design, session, *, job=None):
    """Only publish a spatial document for a proven model-native dialect."""
    from sqlalchemy import select
    from database import Job
    with session.no_autoflush:
        if job is None or str(getattr(job, 'id', None)) != str(design.job_id):
            job = await session.scalar(select(Job).where(Job.id == design.job_id))
        consumer = _consumer_for_job(job)
    if consumer is None:
        return None
    try:
        return await consumer.scientific_document(design, session, job=job)
    except TypeError:
        return await consumer.scientific_document(design, session)


async def scientific_documents(designs, session, *, owners=None):
    """Resolve documents for one Job's designs with a single publication check.

    Consumers that verify a whole producer publication expose a batch entry
    point; without this a list of N designs re-verified the same publication N
    times. Designs from different Jobs are resolved separately.
    """
    from sqlalchemy import select
    from database import Job

    documents = {}
    by_job: dict[str, list] = {}
    for design in designs:
        by_job.setdefault(design.job_id, []).append(design)
    if not by_job:
        return documents
    resolved_owners = dict(owners) if owners else {}
    missing_job_ids = [jid for jid in by_job if jid not in resolved_owners]
    if missing_job_ids:
        with session.no_autoflush:
            rows = (await session.execute(select(Job).where(Job.id.in_(missing_job_ids)))).scalars().all()
            for row in rows:
                resolved_owners[row.id] = row
    for job_id, group in by_job.items():
        owner = resolved_owners.get(job_id)
        consumer = _consumer_for_job(owner)
        batch = getattr(consumer, "scientific_documents", None)
        if batch is not None:
            try:
                documents.update(await batch(group, session, job=owner))
            except TypeError:
                documents.update(await batch(group, session))
            continue
        for design in group:
            if consumer is None:
                documents[design.id] = None
            else:
                try:
                    documents[design.id] = await consumer.scientific_document(design, session, job=owner)
                except TypeError:
                    documents[design.id] = await consumer.scientific_document(design, session)
    return documents


async def verified_native_spatial_design(
    design,
    session,
    *,
    structure_only=False,
    required_roles=None,
    parse_native=True,
    verify_only=False,
    job=None,
):
    from sqlalchemy import select
    from database import Job
    with session.no_autoflush:
        if job is None or str(getattr(job, 'id', None)) != str(design.job_id):
            job = await session.scalar(select(Job).where(Job.id == design.job_id))
        consumer = _consumer_for_job(job)
    if consumer is None:
        raise ValueError('unsupported_model_native_spatial_metric')
    kwargs = {'structure_only': structure_only}
    if required_roles is not None:
        kwargs['required_roles'] = required_roles
    if not parse_native:
        kwargs['parse_native'] = False
    if verify_only:
        kwargs['verify_only'] = True
    if job is not None:
        kwargs['job'] = job
    try:
        return await consumer.verified_native_design(design, session, **kwargs)
    except TypeError:
        return await consumer.verified_native_design(design, session, structure_only=structure_only)


async def compute_persisted_native_metric(design, metric, session, *, selected=None):
    consumer = await native_spatial_consumer(design, session)
    if consumer is not None:
        return await consumer.compute_persisted_native_metric(design, metric, session, selected=selected)
    from services.analysis_registry import unavailable_scientific_identity
    from services.scientific_viewer_contract import ScientificViewerMetric
    return ScientificViewerMetric.model_validate(unavailable_scientific_identity(
        design, metric, 'unsupported_model_native_spatial_metric'))


async def compute_persisted_pae(design, params, session, *, selected=None):
    consumer = await native_spatial_consumer(design, session)
    if consumer is not None:
        return await consumer.compute_persisted_pae(design, params, session, selected=selected)
    from services.analysis_registry import unavailable_scientific_identity
    result = unavailable_scientific_identity(design, 'pae', 'unsupported_model_native_spatial_metric')
    return result, {'status': result['status'], 'reason': result['reason']}, None


def canonical_metric_json(payload: Any) -> str:
    return json.dumps(validate_metric(payload), allow_nan=False, sort_keys=True, separators=(",", ":"))
