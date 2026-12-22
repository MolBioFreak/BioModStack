"""Molecular biology primer Tm, QC, thermodynamics, design, and CRUD routes."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
import uuid

from Bio.SeqUtils import gc_fraction
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_serializer, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from molbio_database import get_molbio_session
from molbio_models import NucleotideSequence, Primer
from routers.molbio_ops_shared import normalize_primer_sequence, ops_attr, resolve_sequence
from services.molbio_ops import clean_sequence, reverse_complement
from services.molbio_persistence import begin_immediate_molbio_write, record_primer_revision
from services.molbio_primers import (
    DEFAULT_TM_SETTINGS_BY_SEQUENCE_TYPE,
    PrimerDesignRequest,
    PrimerDesignResponse,
    PrimerTmBatchRequest,
    PrimerTmOption,
    PrimerTmOptionsResponse,
    PrimerTmResult,
    PrimerTmSaltCorrectionOption,
    PrimerTmSettings,
    TM_ALGORITHM_DEFS,
    TM_SALT_CORRECTION_DEFS,
    calculate_primer_tm_result,
    clean_inline_sequence,
    clean_primer_sequence,
    default_tm_settings_for_sequence_type,
    design_primer_pairs_for_request,
    infer_primer_sequence_type,
    normalize_sequence_type,
    tm_algorithm_capabilities,
)
from services.primer_qc import (
    PRIMER_QC_PROFILE,
    PrimerQcProfile,
    _evaluate_primer_qc_canonical,
    evaluate_primer_pair_qc,
    evaluate_primer_qc,
)
from services.primer_thermo import (
    PrimerThermoError,
    PrimerThermoRequest,
    PrimerThermoResponse,
    analyze_primer_thermo,
)

router = APIRouter(prefix="/api/molbio", tags=["molbio"])


async def validate_primer_binding_geometry(
    session: AsyncSession,
    *,
    target_sequence_id: Optional[str],
    binding_start: Optional[int],
    binding_end: Optional[int],
    binding_strand: int,
) -> None:
    if binding_strand not in (-1, 1):
        raise HTTPException(status_code=400, detail="binding_strand must be -1 or 1")
    if target_sequence_id is None:
        if binding_start is not None or binding_end is not None:
            raise HTTPException(
                status_code=400,
                detail="Binding coordinates require target_sequence_id",
            )
        return
    if (binding_start is None) != (binding_end is None):
        raise HTTPException(
            status_code=400,
            detail="binding_start and binding_end must be provided together",
        )

    target = await session.get(NucleotideSequence, target_sequence_id)
    if target is None:
        raise HTTPException(status_code=400, detail="Target sequence not found")
    if binding_start is None or binding_end is None:
        return
    if not (0 <= binding_start < target.length and 0 <= binding_end <= target.length):
        raise HTTPException(
            status_code=400,
            detail=f"Binding coordinates must be within target length {target.length}",
        )
    if target.is_circular:
        if binding_start == binding_end:
            raise HTTPException(
                status_code=400, detail="Circular binding geometry cannot be empty"
            )
    elif binding_start >= binding_end:
        raise HTTPException(
            status_code=400,
            detail="Linear binding geometry requires binding_start < binding_end",
        )


def build_primer_response(primer: Primer) -> "PrimerResponse":
    return PrimerResponse(
        id=primer.id,
        name=primer.name,
        sequence=primer.sequence,
        sequence_type=primer.sequence_type
        or infer_primer_sequence_type(primer.sequence),
        length=primer.length,
        tm=primer.tm,
        gc_percent=primer.gc_percent,
        tm_algorithm=primer.tm_algorithm,
        tm_salt_correction=primer.tm_salt_correction,
        tm_settings=primer.tm_settings,
        primer_type=primer.primer_type,
        description=primer.description,
        target_sequence_id=primer.target_sequence_id,
        binding_start=primer.binding_start,
        binding_end=primer.binding_end,
        binding_strand=primer.binding_strand or 1,
        tags=primer.tags,
        is_favorite=primer.is_favorite,
        created_at=primer.created_at,
        updated_at=primer.updated_at,
    )


class PrimerCreate(BaseModel):
    """Request to create a new primer."""

    name: str
    sequence: str
    sequence_type: Optional[str] = None
    primer_type: str = "general"
    description: Optional[str] = None
    target_sequence_id: Optional[str] = None
    binding_start: Optional[int] = None
    binding_end: Optional[int] = None
    binding_strand: int = 1
    tags: Optional[List[str]] = None
    tm_settings: Optional[PrimerTmSettings] = None


class PrimerUpdate(BaseModel):
    """Request to update an existing primer."""

    name: Optional[str] = None
    sequence: Optional[str] = None
    sequence_type: Optional[str] = None
    primer_type: Optional[str] = None
    description: Optional[str] = None
    target_sequence_id: Optional[str] = None
    binding_start: Optional[int] = None
    binding_end: Optional[int] = None
    binding_strand: Optional[int] = None
    tags: Optional[List[str]] = None
    is_favorite: Optional[bool] = None
    tm_settings: Optional[PrimerTmSettings] = None


class PrimerResponse(BaseModel):
    """Primer library entry response."""

    id: str
    name: str
    sequence: str
    sequence_type: str
    length: int
    tm: Optional[float]
    gc_percent: Optional[float]
    tm_algorithm: Optional[str]
    tm_salt_correction: Optional[str]
    tm_settings: Optional[dict[str, Any]]
    primer_type: str
    description: Optional[str]
    target_sequence_id: Optional[str]
    binding_start: Optional[int]
    binding_end: Optional[int]
    binding_strand: int
    tags: Optional[List[str]]
    is_favorite: bool
    created_at: datetime
    updated_at: Optional[datetime]


class PrimerQcPosition(BaseModel):
    start: int
    end: int
    strand: int
    anneal_length: int
    overhang_length: int
    reverse_primer_binding: bool


class PrimerQcResultResponse(BaseModel):
    sequence: str
    sequence_type: str
    length: int
    gc_percent: float
    max_self_complement: Optional[int]
    three_prime_self_complement: Optional[int]
    max_hairpin_stem: Optional[int]
    hairpin_loop_size: Optional[int] = None
    binding_site_count: Optional[int] = None
    off_target_site_count: Optional[int] = None
    binding_positions: List[PrimerQcPosition] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class PrimerPairQcResultResponse(BaseModel):
    heterodimer_complement: Optional[int]
    three_prime_heterodimer: Optional[int]
    warnings: List[str] = Field(default_factory=list)


class PrimerQcEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Optional[str] = None
    name: Optional[str] = None
    sequence: str
    sequence_type: Optional[Literal["dna", "rna"]] = None

    intended_binding_start: Optional[int] = Field(default=None, ge=0)
    intended_binding_end: Optional[int] = Field(default=None, ge=0)
    intended_binding_strand: Optional[Literal[-1, 1]] = None

    @model_validator(mode="after")
    def complete_intended_site(self):
        fields = (self.intended_binding_start, self.intended_binding_end, self.intended_binding_strand)
        if any(value is not None for value in fields) and not all(value is not None for value in fields):
            raise ValueError("Intended binding start, end and strand must be supplied together")
        return self


class PrimerQcRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["primer-qc-v1"] = "primer-qc-v1"
    profile: PrimerQcProfile = Field(default_factory=PrimerQcProfile)
    primers: List[PrimerQcEntry]
    template_sequence: Optional[str] = None
    template_sequence_type: Optional[Literal["dna", "rna"]] = None
    template_is_circular: bool = False
    include_pairwise: bool = True


class PrimerQcEntryResponse(BaseModel):
    id: Optional[str] = None
    name: Optional[str] = None
    qc: PrimerQcResultResponse


class PrimerQcBatchResponse(BaseModel):
    schema_version: Literal["primer-qc-result-v1"] = "primer-qc-result-v1"
    effective_request: PrimerQcRequest
    profile: PrimerQcProfile = Field(default_factory=PrimerQcProfile)
    primers: List[PrimerQcEntryResponse]
    pairwise: List[dict[str, Any]] = Field(default_factory=list)


@router.get("/primer-tm/options", response_model=PrimerTmOptionsResponse)
async def primer_tm_options():
    """Return supported Tm algorithms, salt corrections, and default settings."""
    return PrimerTmOptionsResponse(
        algorithms=[
            PrimerTmOption(
                id=option_id,
                label=definition["label"],
                description=definition["description"],
                sequence_types=definition["sequence_types"],
                polymer_pairing=definition.get("polymer_pairing"),
                **tm_algorithm_capabilities(option_id),
            )
            for option_id, definition in TM_ALGORITHM_DEFS.items()
        ],
        salt_corrections=[
            PrimerTmSaltCorrectionOption(
                id=option_id,
                label=definition["label"],
                description=definition["description"],
            )
            for option_id, definition in TM_SALT_CORRECTION_DEFS.items()
        ],
        defaults={
            sequence_type: PrimerTmSettings(**settings)
            for sequence_type, settings in DEFAULT_TM_SETTINGS_BY_SEQUENCE_TYPE.items()
        },
    )


@router.post("/primer-tm/calculate", response_model=List[PrimerTmResult])
async def calculate_primer_tm_batch(request: PrimerTmBatchRequest):
    return await run_in_threadpool(_calculate_primer_tm_batch, request)


def _calculate_primer_tm_batch(request: PrimerTmBatchRequest):
    """Calculate Tm for one or more primers using selectable thermodynamic models."""
    results: List[PrimerTmResult] = []
    for primer in request.primers:
        resolved_sequence_type = primer.sequence_type or infer_primer_sequence_type(
            primer.sequence
        )
        settings = request.settings or default_tm_settings_for_sequence_type(
            resolved_sequence_type
        )
        result = ops_attr("calculate_primer_tm_result", calculate_primer_tm_result)(
            sequence=primer.sequence,
            sequence_type=resolved_sequence_type,
            settings=settings,
            complement_sequence=primer.complement_sequence,
            shift=primer.shift,
        )
        result.id = primer.id
        result.name = primer.name
        result.effective_input = result.effective_input.model_copy(update={"id": primer.id, "name": primer.name})
        results.append(result)
    return results


@router.post("/primer-qc", response_model=PrimerQcBatchResponse)
async def calculate_primer_qc(request: PrimerQcRequest):
    return await run_in_threadpool(_calculate_primer_qc, request)


def _calculate_primer_qc(request: PrimerQcRequest):
    """Calculate exact complementarity and template-binding QC metrics for primers or oligos."""
    template_sequence = None
    template_sequence_type = normalize_sequence_type(
        request.template_sequence_type, request.template_sequence or ""
    )
    if request.template_sequence:
        template_sequence = clean_inline_sequence(
            request.template_sequence, template_sequence_type
        )

    primer_results: List[PrimerQcEntryResponse] = []
    normalized_sequences: List[tuple[Optional[str], Optional[str], str, str]] = []
    for primer in request.primers:
        sequence_type = primer.sequence_type or infer_primer_sequence_type(
            primer.sequence
        )
        qc = _evaluate_primer_qc_canonical(
            clean_sequence(primer.sequence),
            sequence_type=sequence_type,  # type: ignore[arg-type]
            template_sequence=template_sequence,
            circular_template=request.template_is_circular,
            min_binding_anneal_length=PRIMER_QC_PROFILE.binding_core_bases,
            intended_binding=(primer.intended_binding_start, primer.intended_binding_end, primer.intended_binding_strand)
                if all(value is not None for value in (primer.intended_binding_start, primer.intended_binding_end, primer.intended_binding_strand)) else None,
        )
        primer_results.append(
            PrimerQcEntryResponse(
                id=primer.id,
                name=primer.name,
                qc=PrimerQcResultResponse(
                    sequence=qc.sequence,
                    sequence_type=qc.sequence_type,
                    length=qc.length,
                    gc_percent=qc.gc_percent,
                    max_self_complement=qc.max_self_complement,
                    three_prime_self_complement=qc.three_prime_self_complement,
                    max_hairpin_stem=qc.max_hairpin_stem,
                    hairpin_loop_size=qc.hairpin_loop_size,
                    binding_site_count=qc.binding_site_count,
                    off_target_site_count=qc.off_target_site_count,
                    binding_positions=[
                        PrimerQcPosition(**position)
                        for position in qc.binding_positions
                    ],
                    warnings=qc.warnings,
                ),
            )
        )
        normalized_sequences.append(
            (primer.id, primer.name, qc.sequence, qc.sequence_type)
        )

    pairwise: List[dict[str, Any]] = []
    if request.include_pairwise and len(normalized_sequences) >= 2:
        for index, left in enumerate(normalized_sequences[:-1]):
            for right in normalized_sequences[index + 1 :]:
                pair_qc = evaluate_primer_pair_qc(left[2], right[2])
                pairwise.append(
                    {
                        "left_id": left[0],
                        "left_name": left[1],
                        "right_id": right[0],
                        "right_name": right[1],
                        "heterodimer_complement": pair_qc.heterodimer_complement,
                        "three_prime_heterodimer": pair_qc.three_prime_heterodimer,
                        "warnings": pair_qc.warnings,
                    }
                )

    return PrimerQcBatchResponse(
        profile=request.profile,
        effective_request=request.model_copy(update={"template_sequence": template_sequence, "template_sequence_type": template_sequence_type, "primers": [entry.model_copy(update={"sequence": qc.qc.sequence, "sequence_type": qc.qc.sequence_type}) for entry, qc in zip(request.primers, primer_results)]}),
        primers=primer_results,
        pairwise=pairwise,
    )


@router.post("/primer-thermo", response_model=PrimerThermoResponse)
async def calculate_primer_thermo(request: PrimerThermoRequest):
    """Informational hairpin / self-dimer / pair-dimer delta-G (ViennaRNA, DNA parameters)."""
    try:
        return await run_in_threadpool(analyze_primer_thermo, request)
    except PrimerThermoError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/primer-design", response_model=PrimerDesignResponse)
async def design_primers(
    request: PrimerDesignRequest,
    session: AsyncSession = Depends(get_molbio_session),
):
    """Design PCR primer pairs around a target region using the configured Tm model."""
    sequence_name = request.name
    if request.sequence_id:
        sequence = await resolve_sequence(request, session)
        request = request.model_copy(
            update={
                "sequence": sequence.sequence,
                "sequence_type": sequence.sequence_type,
                "is_circular": sequence.is_circular,
                "name": sequence.name,
            }
        )
        sequence_name = sequence.name

    return await run_in_threadpool(design_primer_pairs_for_request, request, sequence_name)


@router.get("/primers", response_model=List[PrimerResponse])
async def list_primers(
    search: Optional[str] = None,
    primer_type: Optional[str] = None,
    favorites_only: bool = False,
    target_sequence_id: Optional[str] = None,
    session: AsyncSession = Depends(get_molbio_session),
    limit: Optional[int] = None,
    offset: int = 0,
):
    """List all primers with optional filtering."""
    query = (
        select(Primer)
        .where(Primer.deleted_at.is_(None))
        .order_by(Primer.created_at.desc(), Primer.id)
    )

    if favorites_only:
        query = query.where(Primer.is_favorite.is_(True))
    if primer_type:
        query = query.where(Primer.primer_type == primer_type)
    if target_sequence_id:
        query = query.where(Primer.target_sequence_id == target_sequence_id)

    if search:
        # instr is literal (%, _ and backslash have no wildcard meaning).
        query = query.where(or_(*(
            func.instr(func.bms_unicode_lower(column), search.lower()) > 0
            for column in (Primer.name, Primer.sequence, Primer.description)
        )))
    if offset < 0 or (limit is not None and not 1 <= limit <= 500):
        raise HTTPException(status_code=422, detail="offset must be nonnegative and limit must be 1..500")
    if limit is not None:
        query = query.limit(limit)
    query = query.offset(offset)
    result = await session.execute(query)
    primers = result.scalars().all()

    return [build_primer_response(p) for p in primers]


@router.post("/primers", response_model=PrimerResponse)
async def create_primer(
    request: PrimerCreate, session: AsyncSession = Depends(get_molbio_session)
):
    """Create a new primer in the library."""
    await begin_immediate_molbio_write(session)
    # Validate and canonicalize sequence and placement before persistence.
    sequence, sequence_type = normalize_primer_sequence(
        request.sequence,
        request.sequence_type,
    )
    await validate_primer_binding_geometry(
        session,
        target_sequence_id=request.target_sequence_id,
        binding_start=request.binding_start,
        binding_end=request.binding_end,
        binding_strand=request.binding_strand,
    )
    tm_settings = request.tm_settings or default_tm_settings_for_sequence_type(
        sequence_type
    )
    tm_result = ops_attr("calculate_primer_tm_result", calculate_primer_tm_result)(
        sequence, sequence_type=sequence_type, settings=tm_settings
    )

    primer = Primer(
        id=str(uuid.uuid4()),
        name=request.name,
        sequence=sequence,
        sequence_type=sequence_type,
        length=len(sequence),
        tm=tm_result.tm,
        gc_percent=tm_result.gc_percent,
        tm_algorithm=tm_result.algorithm,
        tm_salt_correction=tm_result.salt_correction,
        tm_settings=tm_settings.model_dump(),
        primer_type=request.primer_type,
        description=request.description,
        target_sequence_id=request.target_sequence_id,
        binding_start=request.binding_start,
        binding_end=request.binding_end,
        binding_strand=request.binding_strand,
        tags=request.tags,
        is_favorite=False,
        created_at=datetime.utcnow(),
    )

    session.add(primer)
    await record_primer_revision(
        session,
        primer,
        change_kind="create",
        provenance={"source": "api", "endpoint": "POST /api/molbio/primers"},
    )
    await session.commit()
    await session.refresh(primer)

    return build_primer_response(primer)


@router.get("/primers/{primer_id}", response_model=PrimerResponse)
async def get_primer(
    primer_id: str, session: AsyncSession = Depends(get_molbio_session)
):
    """Get a specific primer by ID."""
    result = await session.execute(
        select(Primer).where(Primer.id == primer_id, Primer.deleted_at.is_(None))
    )
    primer = result.scalar_one_or_none()

    if not primer:
        raise HTTPException(status_code=404, detail="Primer not found")

    return build_primer_response(primer)


@router.patch("/primers/{primer_id}", response_model=PrimerResponse)
async def update_primer(
    primer_id: str,
    request: PrimerUpdate,
    session: AsyncSession = Depends(get_molbio_session),
):
    """Update an existing primer with field-presence and geometry validation."""
    await begin_immediate_molbio_write(session)
    result = await session.execute(
        select(Primer).where(Primer.id == primer_id, Primer.deleted_at.is_(None))
    )
    primer = result.scalar_one_or_none()

    if not primer:
        raise HTTPException(status_code=404, detail="Primer not found")

    provided_fields = request.model_fields_set
    if "name" in provided_fields and request.name is None:
        raise HTTPException(status_code=400, detail="Primer name cannot be null")
    if "sequence" in provided_fields and request.sequence is None:
        raise HTTPException(status_code=400, detail="Primer sequence cannot be null")
    if "primer_type" in provided_fields and request.primer_type is None:
        raise HTTPException(status_code=400, detail="Primer type cannot be null")

    requested_sequence = (
        request.sequence if "sequence" in provided_fields else primer.sequence
    )
    requested_sequence_type = (
        request.sequence_type
        if "sequence_type" in provided_fields
        else primer.sequence_type
    )
    normalized_sequence, normalized_sequence_type = normalize_primer_sequence(
        requested_sequence or "",
        requested_sequence_type,
    )

    target_was_cleared = (
        "target_sequence_id" in provided_fields and request.target_sequence_id is None
    )
    next_target_sequence_id = (
        request.target_sequence_id
        if "target_sequence_id" in provided_fields
        else primer.target_sequence_id
    )
    next_binding_start = (
        request.binding_start
        if "binding_start" in provided_fields
        else None
        if target_was_cleared
        else primer.binding_start
    )
    next_binding_end = (
        request.binding_end
        if "binding_end" in provided_fields
        else None
        if target_was_cleared
        else primer.binding_end
    )
    next_binding_strand = (
        request.binding_strand
        if "binding_strand" in provided_fields and request.binding_strand is not None
        else primer.binding_strand or 1
    )
    await validate_primer_binding_geometry(
        session,
        target_sequence_id=next_target_sequence_id,
        binding_start=next_binding_start,
        binding_end=next_binding_end,
        binding_strand=next_binding_strand,
    )

    if "name" in provided_fields:
        primer.name = request.name
    if "primer_type" in provided_fields:
        primer.primer_type = request.primer_type
    if "description" in provided_fields:
        primer.description = request.description
    if "tags" in provided_fields:
        primer.tags = request.tags
    if "is_favorite" in provided_fields and request.is_favorite is not None:
        primer.is_favorite = request.is_favorite

    primer.target_sequence_id = next_target_sequence_id
    primer.binding_start = next_binding_start
    primer.binding_end = next_binding_end
    primer.binding_strand = next_binding_strand

    recalculate_tm = bool(
        {"sequence", "sequence_type", "tm_settings"}.intersection(provided_fields)
    )
    if recalculate_tm:
        tm_settings = (
            request.tm_settings
            if request.tm_settings is not None
            else default_tm_settings_for_sequence_type(normalized_sequence_type)
            if "tm_settings" in provided_fields
            else PrimerTmSettings(**primer.tm_settings)
            if primer.tm_settings
            else default_tm_settings_for_sequence_type(normalized_sequence_type)
        )
        tm_result = ops_attr("calculate_primer_tm_result", calculate_primer_tm_result)(
            normalized_sequence,
            sequence_type=normalized_sequence_type,
            settings=tm_settings,
        )
        primer.sequence = normalized_sequence
        primer.sequence_type = normalized_sequence_type
        primer.length = len(normalized_sequence)
        primer.tm = tm_result.tm
        primer.gc_percent = tm_result.gc_percent
        primer.tm_algorithm = tm_result.algorithm
        primer.tm_salt_correction = tm_result.salt_correction
        primer.tm_settings = tm_settings.model_dump()

    primer.updated_at = datetime.utcnow()
    await record_primer_revision(
        session,
        primer,
        change_kind="update",
        provenance={"source": "api", "fields": sorted(provided_fields)},
    )
    await session.commit()
    await session.refresh(primer)

    return build_primer_response(primer)


@router.delete("/primers/{primer_id}")
async def delete_primer(
    primer_id: str, session: AsyncSession = Depends(get_molbio_session)
):
    """Soft-delete a primer while preserving its immutable revision history."""
    await begin_immediate_molbio_write(session)
    result = await session.execute(
        select(Primer).where(Primer.id == primer_id, Primer.deleted_at.is_(None))
    )
    primer = result.scalar_one_or_none()

    if not primer:
        raise HTTPException(status_code=404, detail="Primer not found")

    primer.deleted_at = datetime.utcnow()
    primer.updated_at = primer.deleted_at
    await record_primer_revision(
        session,
        primer,
        change_kind="delete",
        provenance={
            "source": "api",
            "endpoint": "DELETE /api/molbio/primers/{primer_id}",
        },
    )
    await session.commit()

    return {"message": f"Primer '{primer.name}' deleted"}


@router.post("/primers/{primer_id}/toggle-favorite", response_model=PrimerResponse)
async def toggle_primer_favorite(
    primer_id: str, session: AsyncSession = Depends(get_molbio_session)
):
    """Toggle favorite status for a primer."""
    await begin_immediate_molbio_write(session)
    result = await session.execute(
        select(Primer).where(Primer.id == primer_id, Primer.deleted_at.is_(None))
    )
    primer = result.scalar_one_or_none()

    if not primer:
        raise HTTPException(status_code=404, detail="Primer not found")

    primer.is_favorite = not primer.is_favorite
    primer.updated_at = datetime.utcnow()
    await record_primer_revision(
        session,
        primer,
        change_kind="favorite_toggle",
        provenance={"source": "api", "is_favorite": primer.is_favorite},
    )
    await session.commit()
    await session.refresh(primer)

    return build_primer_response(primer)
