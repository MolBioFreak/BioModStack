"""Site-Directed Mutagenesis (SDM) API router."""
from __future__ import annotations

import uuid
from typing import Any, List, Optional

from Bio.SeqUtils import gc_fraction
from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from molbio_database import get_molbio_session
from molbio_models import MolecularOperation, MolecularRevision, NucleotideSequence, Primer
from services.molbio_persistence import (
    add_operation_edges,
    begin_immediate_molbio_write,
    canonical_request_fingerprint,
    create_operation,
    current_molecular_revision,
    record_primer_revision,
    record_sequence_revision,
)
from services.molbio_sdm import (
    SdmDesignError,
    SdmDesignRequest,
    SdmDesignResponse,
    design_sdm,
)

router = APIRouter(prefix="/api/molbio/sdm", tags=["molbio"])


class SdmSaveRequest(SdmDesignRequest):
    mutant_name: str = Field(min_length=1, max_length=255)
    description: Optional[str] = Field(default=None, max_length=2000)
    save_primers: bool = True
    idempotency_key: str = Field(min_length=1, max_length=255)
    parent_revision_id: Optional[str] = None


class SdmSaveResponse(BaseModel):
    operation_id: str
    sequence_id: str
    revision_id: str
    mutant_name: str
    saved_primer_ids: List[str] = Field(default_factory=list)
    design: SdmDesignResponse
    reopen_href: str


async def _resolve_template(
    request: SdmDesignRequest,
    session: AsyncSession,
    *,
    parent_revision_id: Optional[str] = None,
) -> tuple[Optional[NucleotideSequence], Optional[MolecularRevision], str, str, bool, List[dict[str, Any]]]:
    parent_seq: Optional[NucleotideSequence] = None
    parent_rev: Optional[MolecularRevision] = None

    if parent_revision_id:
        parent_rev = await session.get(MolecularRevision, parent_revision_id)
        if parent_rev is None:
            raise HTTPException(status_code=404, detail="Parent molecular revision not found")
        if request.sequence_id and parent_rev.document_id != request.sequence_id:
            raise HTTPException(status_code=404, detail="Parent molecular revision does not match sequence_id")
        parent_seq = await session.get(NucleotideSequence, parent_rev.document_id)
        snap = parent_rev.snapshot if isinstance(parent_rev.snapshot, dict) else {}
        seq_str = str(snap.get("sequence") or (parent_seq.sequence if parent_seq else ""))
        name_str = str(snap.get("name") or (parent_seq.name if parent_seq else "Construct"))
        circ = bool(snap.get("is_circular", parent_seq.is_circular if parent_seq else True))
        feats = list(snap.get("features") or (parent_seq.features if parent_seq and parent_seq.features else []))
        return parent_seq, parent_rev, seq_str, name_str, circ, feats

    if request.sequence_id:
        parent_seq = await session.get(NucleotideSequence, request.sequence_id)
        if parent_seq is None:
            raise HTTPException(status_code=404, detail="Sequence not found")
        parent_rev = await current_molecular_revision(session, parent_seq.id)
        return (
            parent_seq,
            parent_rev,
            parent_seq.sequence,
            parent_seq.name,
            bool(parent_seq.is_circular),
            list(parent_seq.features or []),
        )

    if not request.sequence:
        raise HTTPException(status_code=400, detail="Either sequence_id or inline sequence is required")

    return (
        None,
        None,
        request.sequence,
        request.name or "Construct",
        True if request.is_circular is None else bool(request.is_circular),
        list(request.features or []),
    )


def _replay_response_from_operation(operation: MolecularOperation) -> SdmSaveResponse:
    params = dict(operation.parameters or {})
    saved = params.get("save_response")
    if not isinstance(saved, dict):
        raise HTTPException(status_code=500, detail="Saved SDM operation payload is invalid")
    return SdmSaveResponse.model_validate(saved)


@router.post("/design", response_model=SdmDesignResponse)
async def design_sdm_route(
    request: SdmDesignRequest,
    session: AsyncSession = Depends(get_molbio_session),
) -> SdmDesignResponse:
    """Statelessly design SDM primers, mutant sequence, REBASE diff, and thermo QC."""
    _, _, seq_str, name_str, circ, feats = await _resolve_template(request, session)
    try:
        return await run_in_threadpool(
            design_sdm,
            request,
            resolved_sequence=seq_str,
            resolved_name=name_str,
            resolved_is_circular=circ,
            resolved_features=feats,
        )
    except SdmDesignError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/save", response_model=SdmSaveResponse, status_code=201)
async def save_sdm_route(
    request: SdmSaveRequest,
    session: AsyncSession = Depends(get_molbio_session),
) -> SdmSaveResponse:
    """Explicitly persist an SDM mutant construct, immutable revision, operation, and optional primers."""
    fingerprint = canonical_request_fingerprint(request.model_dump(mode="json"))

    existing = (
        await session.execute(
            select(MolecularOperation).where(
                MolecularOperation.idempotency_key == request.idempotency_key
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.operation_kind != "sdm" or existing.request_fingerprint != fingerprint:
            await session.rollback()
            raise HTTPException(status_code=409, detail="idempotency key conflicts with another saved SDM operation")
        resp = _replay_response_from_operation(existing)
        await session.rollback()
        return resp

    parent_seq, parent_rev, seq_str, name_str, circ, feats = await _resolve_template(
        request,
        session,
        parent_revision_id=request.parent_revision_id,
    )
    parent_seq_id = parent_seq.id if parent_seq is not None else None
    parent_rev_id = parent_rev.id if parent_rev is not None else None

    # Release read snapshot before CPU design work
    await session.rollback()

    design_req = SdmDesignRequest(
        sequence_id=request.sequence_id,
        sequence=request.sequence,
        name=request.name,
        is_circular=request.is_circular,
        features=request.features,
        strategy=request.strategy,
        host_organism=request.host_organism,
        edits=request.edits,
        target_tm_c=request.target_tm_c,
        tm_settings=request.tm_settings,
    )
    try:
        design = await run_in_threadpool(
            design_sdm,
            design_req,
            resolved_sequence=seq_str,
            resolved_name=name_str,
            resolved_is_circular=circ,
            resolved_features=feats,
        )
    except (SdmDesignError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    mutant_name = request.mutant_name.strip()[:255]
    design = design.model_copy(update={"mutant_name": mutant_name})

    try:
        await begin_immediate_molbio_write(session)

        # Re-check idempotency key under write lock
        existing = (
            await session.execute(
                select(MolecularOperation).where(
                    MolecularOperation.idempotency_key == request.idempotency_key
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing.operation_kind != "sdm" or existing.request_fingerprint != fingerprint:
                await session.rollback()
                raise HTTPException(status_code=409, detail="idempotency key conflicts with another saved SDM operation")
            resp = _replay_response_from_operation(existing)
            await session.rollback()
            return resp

        resolved_parent_rev = (
            await session.get(MolecularRevision, parent_rev_id) if parent_rev_id else None
        )
        seq_id = str(uuid.uuid4())
        revision_id = str(uuid.uuid4())
        operation_id = str(uuid.uuid4())
        gc_pct = round(float(gc_fraction(design.mutant_sequence) * 100.0), 2) if design.mutant_sequence else 0.0
        description = (
            (request.description or "").strip()
            or f"Site-directed mutagenesis ({design.strategy.upper()}) from {name_str}: "
            + ", ".join(e.label for e in design.edit_summaries)
        )

        # Pre-allocate primer IDs so MolecularOperation can be inserted immutably first
        primer_specs: List[tuple[str, str, str, float, float, int, str, str]] = []
        if request.save_primers:
            for pair in design.primers:
                for p_name, p_seq, p_tm, p_gc, p_strand in (
                    (pair.forward_name, pair.forward_sequence, pair.forward_tm_nn, pair.forward_gc_pct, 1),
                    (pair.reverse_name, pair.reverse_sequence, pair.reverse_tm_nn, pair.reverse_gc_pct, -1),
                ):
                    primer_specs.append(
                        (str(uuid.uuid4()), p_name, p_seq, p_tm, p_gc, p_strand, pair.strategy, pair.site_label)
                    )
        saved_primer_ids = [spec[0] for spec in primer_specs]

        response_payload = SdmSaveResponse(
            operation_id=operation_id,
            sequence_id=seq_id,
            revision_id=revision_id,
            mutant_name=mutant_name,
            saved_primer_ids=saved_primer_ids,
            design=design,
            reopen_href=f"/designer?molbio_sequence_id={seq_id}",
        )

        operation = await create_operation(
            session,
            operation_id=operation_id,
            operation_kind="sdm",
            implementation="services.molbio_sdm.design_sdm",
            parameters={
                "strategy": design.strategy,
                "host_organism": design.host_organism,
                "mutant_name": mutant_name,
                "saved_primer_ids": saved_primer_ids,
                "save_response": response_payload.model_dump(mode="json"),
            },
            warnings=list(design.advisories),
            provenance={
                "save_contract": "explicit",
                "parent_sequence_id": parent_seq_id,
                "parent_revision_id": parent_rev_id,
            },
            idempotency_key=request.idempotency_key,
            request_fingerprint=fingerprint,
        )

        mutant_seq = NucleotideSequence(
            id=seq_id,
            name=mutant_name,
            description=description,
            sequence=design.mutant_sequence,
            sequence_type="dna",
            molecule_strandedness="double",
            molecule_orientation="both",
            is_circular=design.is_circular,
            length=design.mutant_length,
            features=design.remapped_features,
            primers=[],
            analysis_tracks=[],
            parent_id=parent_seq_id,
            operation="sdm",
            operation_params={
                "strategy": design.strategy,
                "host_organism": design.host_organism,
                "edits": [e.model_dump(mode="json") for e in design.edit_summaries],
                "operation_id": operation_id,
            },
            version=1,
            gc_content=gc_pct,
        )
        session.add(mutant_seq)
        await session.flush()

        for primer_id, p_name, p_seq, p_tm, p_gc, p_strand, p_strategy, p_site in primer_specs:
            primer_row = Primer(
                id=primer_id,
                name=p_name[:255],
                sequence=p_seq[:500],
                sequence_type="dna",
                length=len(p_seq),
                tm=p_tm,
                gc_percent=p_gc,
                tm_algorithm="nn_santalucia_hicks_2004",
                tm_salt_correction="owczarzy_2008",
                tm_settings=request.tm_settings,
                primer_type="mutagenesis",
                description=f"SDM {p_strategy.upper()} primer for {p_site} on {mutant_name}",
                target_sequence_id=seq_id,
                binding_strand=p_strand,
                tags=["sdm", p_strategy, p_site],
            )
            session.add(primer_row)
            await session.flush()
            await record_primer_revision(
                session,
                primer_row,
                change_kind="create",
                provenance={
                    "source": "api",
                    "endpoint": "POST /api/molbio/sdm/save",
                    "sdm_operation_id": operation_id,
                    "site_label": p_site,
                },
            )

        revision = await record_sequence_revision(
            session,
            mutant_seq,
            change_kind="sdm",
            operation_id=operation_id,
            revision_id=revision_id,
            provenance={
                "source": "api",
                "endpoint": "POST /api/molbio/sdm/save",
                "strategy": design.strategy,
                "parent_sequence_id": parent_seq_id,
                "parent_revision_id": parent_rev_id,
            },
        )

        input_edges = (
            [(resolved_parent_rev, "template", {"content_sha256": resolved_parent_rev.content_sha256})]
            if resolved_parent_rev is not None
            else []
        )
        await add_operation_edges(
            session,
            operation,
            input_revisions=input_edges,
            output_revisions=[(revision, "mutant", {"content_sha256": revision.content_sha256})],
        )

        await session.commit()
        return response_payload
    except IntegrityError as exc:
        await session.rollback()
        concurrent = (
            await session.execute(
                select(MolecularOperation).where(
                    MolecularOperation.idempotency_key == request.idempotency_key
                )
            )
        ).scalar_one_or_none()
        if concurrent is None:
            raise HTTPException(status_code=409, detail="SDM save failed due to database integrity error") from exc
        if concurrent.operation_kind != "sdm" or concurrent.request_fingerprint != fingerprint:
            raise HTTPException(status_code=409, detail="idempotency key conflicts with another saved SDM operation") from exc
        return _replay_response_from_operation(concurrent)
    except HTTPException:
        await session.rollback()
        raise
    except Exception:
        await session.rollback()
        raise
