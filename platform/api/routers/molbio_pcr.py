"""Molecular biology PCR simulation and PCR experiment revision/review routes."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
import hashlib
import os

from fastapi import APIRouter, Depends, HTTPException, Header, Query, Request
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StrictBool, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only
from starlette.concurrency import run_in_threadpool

from molbio_database import get_molbio_session
from molbio_models import PCRExperiment, PCRExperimentRevision
from routers.molbio_ops_shared import (
    MolbioOperationResponse,
    NucleotideSequenceResponse,
    PCRBindingResponse,
    PCRBindingSelection,
    PCRPrimerResponse,
    PCRProductResponse,
    create_child_sequence,
    normalize_primer_sequence,
    ops_attr,
    resolve_sequence,
)
from services.assembly.physical_ends import with_unphosphorylated_blunt_ends
from services.assembly.product_content import pcr_product_content
from services.molbio_ops import pcr_product
from services.molbio_persistence import (
    IdempotencyConflictError,
    begin_immediate_molbio_write,
    canonical_request_fingerprint,
    current_molecular_revision,
    get_pcr_by_idempotency_key,
    persist_pcr_experiment,
    record_generated_sequence,
    revise_pcr_review_state,
    sequence_snapshot,
    tm_model_revision_identity,
)
from services.molbio_primers import (
    PrimerTmSettings,
    SequenceInput,
    TM_ALGORITHM_DEFS,
    TM_SALT_CORRECTION_DEFS,
    calculate_primer_tm_result,
    default_tm_settings_for_sequence_type,
)
from services.nucleotide_validation import canonicalize_nucleotide_sequence

router = APIRouter(prefix="/api/molbio", tags=["molbio"])


class PCRReactionMetadata(BaseModel):
    """Recorded conditions only; not inputs to an amplification-yield model."""
    model_config = ConfigDict(extra="forbid")
    volume_uL: Optional[float] = Field(default=None, gt=0, le=10000, allow_inf_nan=False,
        validation_alias=AliasChoices("volume_uL", "reaction_volume_uL"))


class PCRCyclingMetadata(BaseModel):
    """Recorded cycling conditions; the sequence model does not simulate kinetics."""
    model_config = ConfigDict(extra="forbid")
    cycles: Optional[int] = Field(default=None, ge=1, le=100)
    extension_seconds: Optional[float] = Field(default=None, ge=0, le=86400, allow_inf_nan=False)


class PCRRequest(SequenceInput):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["pcr-v2"] = "pcr-v2"
    min_anneal_length: int = Field(default=8, ge=8, le=100, description="Minimum exact IUPAC-compatible 3′ match, in nucleotides. Search threshold, not a guarantee of amplification.")
    forward_binding: Optional[PCRBindingSelection] = None
    reverse_binding: Optional[PCRBindingSelection] = None
    primer_fwd: str
    primer_rev: str
    new_name: Optional[str] = None
    save: bool = True
    persist_experiment: bool = True
    idempotency_key: Optional[str] = Field(default=None, max_length=255)
    tm_settings: PrimerTmSettings = Field(default_factory=PrimerTmSettings)
    polymerase_preset_revision_id: Optional[str] = None
    reaction_settings: PCRReactionMetadata = Field(default_factory=PCRReactionMetadata)
    cycling_assumptions: PCRCyclingMetadata = Field(default_factory=PCRCyclingMetadata)
    notes: Optional[str] = None
    review_state: str = Field(
        default="draft", pattern="^(draft|in_review|approved|rejected)$"
    )
    provenance: dict[str, Any] = Field(default_factory=dict)


class PCRReviewStateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_state: str = Field(pattern="^(draft|in_review|approved|rejected)$")
    notes: Optional[str] = None
    provenance: dict[str, Any] = Field(default_factory=dict)


class PCRRevisionReopenParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experiment_id: str
    revision_id: str


class PCRRevisionReopenDestination(BaseModel):
    model_config = ConfigDict(extra="forbid")

    surface: Literal["molbio-pcr-experiment-revision"]
    params: PCRRevisionReopenParams


class PCRExperimentRevisionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    experiment_id: str
    revision_number: int
    payload_sha256: str
    parent_revision_id: Optional[str]
    relation: Literal["current", "historical"]
    operation_id: str
    template_document_id: Optional[str]
    template_revision_id: Optional[str]
    template_sha256: str
    template_snapshot: dict[str, Any]
    forward_primer_snapshot: dict[str, Any]
    reverse_primer_snapshot: dict[str, Any]
    tm_model_revision_id: str
    tm_snapshot: dict[str, Any]
    polymerase_preset_revision_id: Optional[str]
    polymerase_snapshot: Optional[dict[str, Any]]
    reaction_settings: dict[str, Any]
    cycling_assumptions: dict[str, Any]
    product_document_id: Optional[str]
    product_revision_id: Optional[str]
    product_snapshot: dict[str, Any]
    warnings: list[str]
    notes: Optional[str]
    review_state: Literal["draft", "in_review", "approved", "rejected"]
    provenance: dict[str, Any]
    created_by: Optional[str]
    created_at: datetime
    reopen_destination: PCRRevisionReopenDestination


async def authenticated_molbio_reviewer(request: Request) -> Optional[str]:
    """Resolve only server-authenticated reviewer/admin identities from middleware state."""

    principal = getattr(request.state, "authenticated_principal", None)
    if principal is None:
        return None
    if isinstance(principal, dict):
        actor = principal.get("id") or principal.get("subject")
        roles = principal.get("roles") or []
    else:
        actor = getattr(principal, "id", None) or getattr(principal, "subject", None)
        roles = getattr(principal, "roles", [])
    normalized_roles = {str(role).strip().lower() for role in roles}
    if not actor or not normalized_roles.intersection({"reviewer", "admin"}):
        return None
    return str(actor)


def _pcr_replay_response(existing: Any) -> MolbioOperationResponse:
    if not existing.product_snapshot:
        raise HTTPException(
            status_code=409,
            detail="Idempotent PCR record has no immutable product snapshot",
        )
    saved_sequence = (
        NucleotideSequenceResponse.model_validate(existing.product_sequence_snapshot)
        if existing.product_sequence_snapshot
        else None
    )
    return MolbioOperationResponse(
        sequence=saved_sequence,
        product=PCRProductResponse.model_validate(existing.product_snapshot),
        message="PCR complete (idempotent replay)",
        experiment_id=existing.experiment_id,
        experiment_revision_id=existing.experiment_revision_id,
        operation_id=existing.operation_id,
        reused=True,
    )


def _is_pcr_idempotency_integrity_error(exc: IntegrityError) -> bool:
    message = str(exc)
    return (
        "molecular_operations.idempotency_key" in message
        or "pcr_experiment_revisions.idempotency_key" in message
    )


@router.post("/pcr", response_model=MolbioOperationResponse)
async def pcr(request: PCRRequest, session: AsyncSession = Depends(get_molbio_session)):
    parent = await resolve_sequence(request, session)
    if parent.sequence_type != "dna":
        raise HTTPException(status_code=400, detail="PCR prediction requires a DNA template. Convert RNA to cDNA in a reverse-transcription workflow first.")
    forward_primer, _ = normalize_primer_sequence(request.primer_fwd, "dna")
    reverse_primer, _ = normalize_primer_sequence(request.primer_rev, "dna")
    try:
        resolved_tm_settings = PrimerTmSettings.model_validate(request.tm_settings)
        reaction_metadata = PCRReactionMetadata.model_validate(request.reaction_settings).model_dump(exclude_none=True)
        cycling_metadata = PCRCyclingMetadata.model_validate(request.cycling_assumptions).model_dump(exclude_none=True)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"Invalid PCR settings: {exc}"
        ) from exc

    try:
        product = await run_in_threadpool(
            pcr_product, parent.sequence, forward_primer, reverse_primer,
            circular=parent.is_circular, sequence_type="dna",
            min_anneal_length=request.min_anneal_length,
            forward_binding=(request.forward_binding.start, request.forward_binding.anneal_length) if request.forward_binding else None,
            reverse_binding=(request.reverse_binding.start, request.reverse_binding.anneal_length) if request.reverse_binding else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    forward_anneal = forward_primer[-product.forward_binding.anneal_length:]
    reverse_anneal = reverse_primer[-product.reverse_binding.anneal_length:]

    _tm_fn = ops_attr("calculate_primer_tm_result", calculate_primer_tm_result)
    forward_tm = await run_in_threadpool(_tm_fn,
        forward_anneal,
        sequence_type="dna",
        settings=resolved_tm_settings,
    )
    reverse_tm = await run_in_threadpool(_tm_fn,
        reverse_anneal,
        sequence_type="dna",
        settings=resolved_tm_settings,
    )
    forward_full_tm = forward_tm if forward_anneal == forward_primer else await run_in_threadpool(
        _tm_fn, forward_primer, sequence_type="dna", settings=resolved_tm_settings,
    )
    reverse_full_tm = reverse_tm if reverse_anneal == reverse_primer else await run_in_threadpool(
        _tm_fn, reverse_primer, sequence_type="dna", settings=resolved_tm_settings,
    )
    forward_details = PCRPrimerResponse(
        sequence=forward_primer, annealing_sequence=forward_anneal,
        tail_sequence=forward_primer[:product.forward_binding.overhang_length],
        binding=PCRBindingResponse(**vars(product.forward_binding)),
        annealing_tm=forward_tm.model_dump(), full_oligo_tm=forward_full_tm.model_dump(),
    )
    reverse_details = PCRPrimerResponse(
        sequence=reverse_primer, annealing_sequence=reverse_anneal,
        tail_sequence=reverse_primer[:product.reverse_binding.overhang_length],
        binding=PCRBindingResponse(**vars(product.reverse_binding)),
        annealing_tm=reverse_tm.model_dump(), full_oligo_tm=reverse_full_tm.model_dump(),
    )
    search_settings = {
        "method": "exact-3prime-suffix-v2", "min_anneal_length": request.min_anneal_length,
        "requested_forward_binding": request.forward_binding.model_dump() if request.forward_binding else None,
        "requested_reverse_binding": request.reverse_binding.model_dump() if request.reverse_binding else None,
        "forward_binding": forward_details.binding.model_dump(),
        "reverse_binding": reverse_details.binding.model_dump(),
    }
    provenance = dict(request.provenance)
    provenance.update(
        {
            "source": "api",
            "endpoint": "POST /api/molbio/pcr",
            "template_input": "stored_sequence"
            if request.sequence_id
            else "inline_sequence",
        }
    )

    forward_snapshot: dict[str, Any] = {}
    reverse_snapshot: dict[str, Any] = {}
    tm_snapshot: dict[str, Any] = {}
    request_fingerprint = ""
    if request.persist_experiment:
        forward_snapshot = {
            "sequence": forward_primer,
            "sha256": ops_attr("hashlib", hashlib).sha256(forward_primer.encode("utf-8")).hexdigest(),
            "tm": forward_tm.model_dump(),
            **forward_details.model_dump(),
        }
        reverse_snapshot = {
            "sequence": reverse_primer,
            "sha256": ops_attr("hashlib", hashlib).sha256(reverse_primer.encode("utf-8")).hexdigest(),
            "tm": reverse_tm.model_dump(),
            **reverse_details.model_dump(),
        }
        tm_snapshot = {
            "settings": resolved_tm_settings.model_dump(),
            "scope": "Tm of selected template-annealing suffix; full-oligo Tm is recorded separately",
            "search_settings": search_settings,
            "forward": forward_tm.model_dump(),
            "reverse": reverse_tm.model_dump(),
            "algorithm_definition": TM_ALGORITHM_DEFS.get(resolved_tm_settings.algorithm),
            "salt_correction_definition": TM_SALT_CORRECTION_DEFS.get(
                resolved_tm_settings.salt_correction
            ),
        }
        template_revision = (
            await ops_attr("current_molecular_revision", current_molecular_revision)(session, parent.id)
            if request.sequence_id
            else None
        )
        template_projection_snapshot = ops_attr("sequence_snapshot", sequence_snapshot)(parent)
        if not request.sequence_id:
            # The generated ORM identity is not part of an inline request.
            template_projection_snapshot.pop("id", None)
            template_projection_snapshot.pop("created_at", None)
            template_projection_snapshot.pop("updated_at", None)
        request_fingerprint = ops_attr("canonical_request_fingerprint", canonical_request_fingerprint)(
            {
                "schema": request.schema_version,
                "template": {
                    "document_id": request.sequence_id,
                    "revision_id": template_revision.id if template_revision else None,
                    "revision_sha256": template_revision.content_sha256
                    if template_revision
                    else None,
                    "revision_snapshot": template_revision.snapshot
                    if template_revision
                    else None,
                    "projection_sha256": ops_attr("hashlib", hashlib).sha256(
                        parent.sequence.encode("utf-8")
                    ).hexdigest(),
                    "projection_snapshot": template_projection_snapshot,
                },
                "forward_primer_snapshot": forward_snapshot,
                "reverse_primer_snapshot": reverse_snapshot,
                "tm_snapshot": tm_snapshot,
                "tm_model_revision": ops_attr("tm_model_revision_identity", tm_model_revision_identity)(tm_snapshot),
                "polymerase_preset_revision_id": request.polymerase_preset_revision_id,
                "reaction_settings": reaction_metadata,
                "cycling_assumptions": cycling_metadata,
                "save_intent": {
                    "save": request.save,
                    "persist_experiment": request.persist_experiment,
                    "new_name": request.new_name,
                },
                "experiment": {
                    "notes": request.notes,
                    "review_state": request.review_state,
                },
                "provenance": provenance,
                "search_settings": search_settings,
                "implementation": "services.molbio_ops.pcr_product:v2",
            }
        )

        if request.idempotency_key:
            try:
                existing = await get_pcr_by_idempotency_key(
                    session,
                    request.idempotency_key,
                    request_fingerprint=request_fingerprint,
                )
            except IdempotencyConflictError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            if existing is not None:
                return _pcr_replay_response(existing)
            # Release the read snapshot before persistence acquires SQLite's writer
            # lock. Loaded immutable identity data remains available because the
            # Mol Bio session factory uses expire_on_commit=False.
            await session.commit()

    # Unmodified primers leave a blunt product with 5'-OH ends (kept off the fingerprint above).
    product_provenance = with_unphosphorylated_blunt_ends(provenance, "pcr_product")
    product_payload = PCRProductResponse(
        sequence=product.sequence,
        start=product.start,
        end=product.end,
        length=product.length,
        wraps_origin=product.wraps_origin,
        template_span=product.template_span,
        min_anneal_length=request.min_anneal_length,
        method="exact-3prime-suffix-v2",
        forward_primer=forward_details,
        reverse_primer=reverse_details,
    )
    warnings = list(dict.fromkeys(list(forward_tm.warnings) + list(reverse_tm.warnings)))
    warnings.append("Sequence prediction from exact 3′ matches; amplification yield, efficiency and specificity under laboratory conditions are not simulated.")
    if any(base not in "ACGT" for base in parent.sequence + forward_primer + reverse_primer):
        warnings.append("IUPAC symbols represent compatible possible bases, not guaranteed template binding or a single resolved molecule.")
    if product.wraps_origin:
        warnings.append("PCR product crosses the circular sequence origin.")
    product_payload.warnings = warnings
    saved_sequence = None
    operation_id = None
    if request.save:
        amplicon_features, amplicon_primers = pcr_product_content(
            parent.features, parent.sequence, bool(parent.is_circular), product, forward_primer, reverse_primer,
            forward_tm=forward_tm.tm, reverse_tm=reverse_tm.tm, tm_settings=resolved_tm_settings.model_dump(),
        )
        saved_sequence = create_child_sequence(
            parent=parent if request.sequence_id else None,
            sequence=product.sequence,
            name=request.new_name or f"{parent.name}_PCR",
            circular=False,
            operation="pcr",
            operation_params={
                "primer_fwd": forward_primer,
                "primer_rev": reverse_primer,
                "tm_settings": resolved_tm_settings.model_dump(),
                "search_settings": search_settings,
            },
            features=amplicon_features,
            primers=amplicon_primers,
        )
        saved_sequence.molecule_strandedness = "double"
        saved_sequence.molecule_orientation = "both"

    if request.persist_experiment:
        try:
            persisted = await ops_attr("persist_pcr_experiment", persist_pcr_experiment)(
                session,
                template=parent,
                template_was_persisted=bool(request.sequence_id),
                forward_primer_snapshot=forward_snapshot,
                reverse_primer_snapshot=reverse_snapshot,
                tm_snapshot=tm_snapshot,
                polymerase_preset_revision_id=request.polymerase_preset_revision_id,
                reaction_settings=reaction_metadata,
                cycling_assumptions=cycling_metadata,
                product_snapshot={
                    **product_payload.model_dump(),
                    "sha256": ops_attr("hashlib", hashlib).sha256(product.sequence.encode("utf-8")).hexdigest(),
                },
                warnings=warnings,
                notes=request.notes,
                review_state=request.review_state,
                provenance=provenance,
                product_provenance=product_provenance,
                idempotency_key=request.idempotency_key,
                request_fingerprint=request_fingerprint,
                product_sequence=saved_sequence,
            )
            await session.commit()
        except IdempotencyConflictError as exc:
            await session.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except IntegrityError as exc:
            await session.rollback()
            if not request.idempotency_key or not _is_pcr_idempotency_integrity_error(
                exc
            ):
                raise
            try:
                raced = await get_pcr_by_idempotency_key(
                    session,
                    request.idempotency_key,
                    request_fingerprint=request_fingerprint,
                )
            except IdempotencyConflictError as conflict:
                raise HTTPException(status_code=409, detail=str(conflict)) from conflict
            if raced is None:
                raise
            return _pcr_replay_response(raced)
        except ValueError as exc:
            await session.rollback()
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if persisted.reused:
            return _pcr_replay_response(persisted)
        if saved_sequence is not None:
            await session.refresh(saved_sequence)
        return MolbioOperationResponse(
            sequence=saved_sequence,
            product=product_payload,
            message="PCR sequence predicted",
            experiment_id=persisted.experiment_id,
            experiment_revision_id=persisted.experiment_revision_id,
            operation_id=persisted.operation_id,
            reused=persisted.reused,
        )

    if saved_sequence is not None:
        await begin_immediate_molbio_write(session)
        operation, _ = await record_generated_sequence(
            session,
            saved_sequence,
            parent=parent if request.sequence_id else None,
            operation_kind="pcr",
            implementation="services.molbio_ops.pcr_product",
            parameters={
                "primer_fwd": forward_primer,
                "primer_rev": reverse_primer,
                "tm_settings": resolved_tm_settings.model_dump(),
                "search_settings": search_settings,
            },
            warnings=warnings,
            provenance=provenance,
            product_provenance=product_provenance,
            inline_inputs=(
                [
                    (
                        parent,
                        "template",
                        {
                            "request_source": "inline",
                            "declared_name": request.name,
                            "declared_sequence_type": request.sequence_type,
                            "declared_circular": request.is_circular,
                        },
                    )
                ]
                if request.sequence_id is None
                else []
            ),
        )
        operation_id = operation.id
        await session.commit()
        await session.refresh(saved_sequence)

    return MolbioOperationResponse(
        sequence=saved_sequence,
        product=product_payload,
        message="PCR sequence predicted",
        operation_id=operation_id,
    )


_PCR_SUMMARY_FIELDS = (
    "id", "experiment_id", "revision_number", "operation_id", "template_document_id",
    "template_revision_id", "template_sha256", "product_document_id", "product_revision_id",
    "review_state", "created_by", "created_at",
)


def _pcr_revision_summary(revision: PCRExperimentRevision) -> dict[str, Any]:
    return {field: getattr(revision, field) for field in _PCR_SUMMARY_FIELDS}


def _pcr_revision_payload(revision: PCRExperimentRevision) -> dict[str, Any]:
    from services.molbio_ngs_member_receipts import pcr_experiment_revision_payload_sha256

    return {
        "id": revision.id,
        "experiment_id": revision.experiment_id,
        "revision_number": revision.revision_number,
        "payload_sha256": pcr_experiment_revision_payload_sha256(revision),
        "operation_id": revision.operation_id,
        "template_document_id": revision.template_document_id,
        "template_revision_id": revision.template_revision_id,
        "template_sha256": revision.template_sha256,
        "template_snapshot": revision.template_snapshot,
        "forward_primer_snapshot": revision.forward_primer_snapshot,
        "reverse_primer_snapshot": revision.reverse_primer_snapshot,
        "tm_model_revision_id": revision.tm_model_revision_id,
        "tm_snapshot": revision.tm_snapshot,
        "polymerase_preset_revision_id": revision.polymerase_preset_revision_id,
        "polymerase_snapshot": revision.polymerase_snapshot,
        "reaction_settings": revision.reaction_settings,
        "cycling_assumptions": revision.cycling_assumptions,
        "product_document_id": revision.product_document_id,
        "product_revision_id": revision.product_revision_id,
        "product_snapshot": revision.product_snapshot,
        "warnings": revision.warnings,
        "notes": revision.notes,
        "review_state": revision.review_state,
        "provenance": revision.provenance,
        "created_by": revision.created_by,
        "created_at": revision.created_at,
    }


def _pcr_revision_response(
    experiment: PCRExperiment,
    revision: PCRExperimentRevision,
    *,
    parent_revision_id: Optional[str],
) -> PCRExperimentRevisionResponse:
    payload = _pcr_revision_payload(revision)
    template_snapshot = payload.get("template_snapshot")
    if not isinstance(template_snapshot, dict):
        raise ValueError("immutable PCR template snapshot is not an object")
    raw_sequence = template_snapshot.get("sequence")
    if not isinstance(raw_sequence, str):
        raise ValueError("immutable PCR template snapshot has no sequence")
    sequence_type = str(template_snapshot.get("sequence_type") or "dna")
    canonical_sequence = canonicalize_nucleotide_sequence(
        raw_sequence,
        sequence_type,
        allow_empty=False,
    )
    if canonical_sequence != raw_sequence:
        raise ValueError("immutable PCR template snapshot is not canonical")
    if hashlib.sha256(raw_sequence.encode("utf-8")).hexdigest() != revision.template_sha256:
        raise ValueError("immutable PCR template snapshot digest is invalid")
    return PCRExperimentRevisionResponse(
        **payload,
        parent_revision_id=parent_revision_id,
        relation="current" if experiment.current_revision_id == revision.id else "historical",
        reopen_destination=PCRRevisionReopenDestination(
            surface="molbio-pcr-experiment-revision",
            params=PCRRevisionReopenParams(
                experiment_id=experiment.id,
                revision_id=revision.id,
            ),
        ),
    )


@router.get("/pcr-experiments")
async def list_pcr_experiments(
    limit: int = 100,
    session: AsyncSession = Depends(get_molbio_session),
    offset: int = 0,
    summary: bool = False,
):
    bounded_limit = max(1, min(limit, 500))
    if offset < 0:
        raise HTTPException(status_code=422, detail="offset must be nonnegative")
    query = (
        select(PCRExperiment, PCRExperimentRevision)
        .outerjoin(PCRExperimentRevision, PCRExperiment.current_revision_id == PCRExperimentRevision.id)
        .order_by(PCRExperiment.updated_at.desc(), PCRExperiment.id)
        .offset(offset).limit(bounded_limit + 1)
    )
    if summary:
        query = query.options(load_only(*(getattr(PCRExperimentRevision, field) for field in _PCR_SUMMARY_FIELDS)))
    rows = (await session.execute(query)).all()
    has_more = len(rows) > bounded_limit
    items = []
    for experiment, current in rows[:bounded_limit]:
        items.append({
            "id": experiment.id, "name": experiment.name,
            "review_state": experiment.review_state,
            "current_revision_id": experiment.current_revision_id,
            "created_at": experiment.created_at, "updated_at": experiment.updated_at,
            "current_revision": (_pcr_revision_summary(current) if summary else _pcr_revision_payload(current)) if current else None,
        })
    return {"items": items, "count": len(items), "limit": bounded_limit,
            "offset": offset, "has_more": has_more,
            "next_offset": offset + len(items) if has_more else None, "summary": summary}


@router.get("/pcr-experiments/{experiment_id}")
async def get_pcr_experiment(
    experiment_id: str,
    session: AsyncSession = Depends(get_molbio_session),
    limit: Optional[int] = None,
    offset: int = 0,
    summary: bool = False,
):
    experiment = await session.get(PCRExperiment, experiment_id)
    if experiment is None:
        raise HTTPException(status_code=404, detail="PCR experiment not found")
    if offset < 0 or (limit is not None and not 1 <= limit <= 500):
        raise HTTPException(status_code=422, detail="offset must be nonnegative and limit must be 1..500")
    query = (select(PCRExperimentRevision)
             .where(PCRExperimentRevision.experiment_id == experiment.id)
             .order_by(PCRExperimentRevision.revision_number.desc())
             .offset(offset))
    if limit is not None:
        query = query.limit(limit + 1)
    if summary:
        query = query.options(load_only(*(getattr(PCRExperimentRevision, field) for field in _PCR_SUMMARY_FIELDS)))
    revisions = list((await session.execute(query)).scalars())
    has_more = limit is not None and len(revisions) > limit
    if limit is not None:
        revisions = revisions[:limit]
    return {
        "id": experiment.id,
        "name": experiment.name,
        "review_state": experiment.review_state,
        "current_revision_id": experiment.current_revision_id,
        "created_at": experiment.created_at,
        "updated_at": experiment.updated_at,
        "revisions": [(_pcr_revision_summary(revision) if summary else _pcr_revision_payload(revision)) for revision in revisions],
        "limit": limit, "offset": offset, "summary": summary, "has_more": has_more,
        "next_offset": offset + len(revisions) if has_more else None,
    }


@router.get(
    "/pcr-experiments/{experiment_id}/revisions",
    response_model=list[PCRExperimentRevisionResponse],
)
async def list_pcr_experiment_revisions(
    experiment_id: str,
    limit: int = Query(100, ge=1, le=500),
    session: AsyncSession = Depends(get_molbio_session),
    before_revision: Optional[int] = None,
) -> list[PCRExperimentRevisionResponse]:
    experiment = await session.get(PCRExperiment, experiment_id)
    if experiment is None:
        raise HTTPException(status_code=404, detail="PCR experiment not found")
    revisions = list(
        (
            await session.execute(
                select(PCRExperimentRevision)
                .where(PCRExperimentRevision.experiment_id == experiment.id)
                .where(PCRExperimentRevision.revision_number < before_revision if before_revision is not None else True)
                .order_by(PCRExperimentRevision.revision_number.desc())
                .limit(limit)
            )
        ).scalars()
    )
    revision_ids_by_number = {
        revision.revision_number: revision.id for revision in revisions
    }
    minimum_number = min((revision.revision_number for revision in revisions), default=1)
    if minimum_number > 1 and minimum_number - 1 not in revision_ids_by_number:
        previous_id = (
            await session.execute(
                select(PCRExperimentRevision.id).where(
                    PCRExperimentRevision.experiment_id == experiment.id,
                    PCRExperimentRevision.revision_number == minimum_number - 1,
                )
            )
        ).scalar_one_or_none()
        if previous_id is not None:
            revision_ids_by_number[minimum_number - 1] = previous_id
    try:
        return [
            _pcr_revision_response(
                experiment,
                revision,
                parent_revision_id=revision_ids_by_number.get(
                    revision.revision_number - 1
                ),
            )
            for revision in revisions
        ]
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get(
    "/pcr-experiments/{experiment_id}/revisions/{revision_id}",
    response_model=PCRExperimentRevisionResponse,
)
async def get_pcr_experiment_revision(
    experiment_id: str,
    revision_id: str,
    session: AsyncSession = Depends(get_molbio_session),
) -> PCRExperimentRevisionResponse:
    experiment = await session.get(PCRExperiment, experiment_id)
    revision = await session.get(PCRExperimentRevision, revision_id)
    if experiment is None or revision is None or revision.experiment_id != experiment.id:
        raise HTTPException(status_code=404, detail="PCR experiment revision not found")
    parent_revision_id = None
    if revision.revision_number > 1:
        parent_revision_id = (
            await session.execute(
                select(PCRExperimentRevision.id).where(
                    PCRExperimentRevision.experiment_id == experiment.id,
                    PCRExperimentRevision.revision_number == revision.revision_number - 1,
                )
            )
        ).scalar_one_or_none()
    try:
        return _pcr_revision_response(
            experiment,
            revision,
            parent_revision_id=parent_revision_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.patch("/pcr-experiments/{experiment_id}/review-state")
async def update_pcr_experiment_review_state(
    experiment_id: str,
    request: PCRReviewStateRequest,
    session: AsyncSession = Depends(get_molbio_session),
    authenticated_actor: Optional[str] = Depends(authenticated_molbio_reviewer),
):
    trusted_actor = (
        authenticated_actor if isinstance(authenticated_actor, str) else None
    )
    if request.review_state in {"approved", "rejected"} and trusted_actor is None:
        raise HTTPException(
            status_code=403,
            detail="An authenticated reviewer or administrator is required for this decision",
        )
    try:
        await begin_immediate_molbio_write(session)
        review_provenance = dict(request.provenance)
        revision = await revise_pcr_review_state(
            session,
            experiment_id=experiment_id,
            review_state=request.review_state,
            notes=request.notes,
            provenance=review_provenance,
        )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        status = 404 if "not found" in str(exc).lower() else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return _pcr_revision_payload(revision)
