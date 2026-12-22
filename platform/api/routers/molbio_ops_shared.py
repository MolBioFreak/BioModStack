"""Shared schemas, sequence-resolution helpers, and facade dispatch for MolBio routers."""

from __future__ import annotations

import sys
import uuid
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from fastapi import HTTPException
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_serializer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from molbio_models import MolecularDocument, MolecularRevision, NucleotideSequence
from services.molbio_ngs_receipts import _snapshot_sequence
from services.molbio_ops import clean_sequence
from services.molbio_primers import (
    clean_inline_sequence,
    infer_primer_sequence_type,
    normalize_sequence_type,
)
from services.nucleotide_validation import canonicalize_nucleotide_sequence


_FACADE_DEFAULTS: dict[str, Any] = {}


def register_facade_defaults(mapping: dict[str, Any]) -> None:
    """Record the default bindings re-exported on routers.molbio_ops for patch detection."""
    _FACADE_DEFAULTS.update(mapping)


def ops_attr(name: str, current: Any) -> Any:
    """Resolve monkeypatched overrides applied to routers.molbio_ops while honoring direct module patches."""
    facade = sys.modules.get("routers.molbio_ops")
    if facade is not None:
        val = getattr(facade, name, current)
        if name in _FACADE_DEFAULTS and val is not _FACADE_DEFAULTS[name]:
            return val
    return current


class MolecularRevisionSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    revision_id: str
    sequence_id: str
    revision_number: int
    change_kind: str
    content_sha256: str
    content_length: int
    topology: Literal["circular", "linear"]
    created_at: datetime
    created_by: str | None
    is_current: bool


class MolecularRevisionDetailResponse(MolecularRevisionSummaryResponse):
    snapshot: dict[str, Any]
    provenance: dict[str, Any]
    operation_id: str | None


def _revision_summary(revision: MolecularRevision | SimpleNamespace, *, current_revision_id: str | None) -> dict[str, Any]:
    snapshot = revision.snapshot if isinstance(revision.snapshot, dict) else {}
    topology = str(snapshot.get("topology") or "").strip().lower()
    if topology not in {"circular", "linear"}:
        is_circular = snapshot.get("is_circular")
        if isinstance(is_circular, bool):
            topology = "circular" if is_circular else "linear"
        else:
            raise HTTPException(
                status_code=409,
                detail="Immutable molecular revision is missing a valid topology",
            )
    return {
        "id": revision.id,
        "revision_id": revision.id,
        "sequence_id": revision.document_id,
        "revision_number": revision.revision_number,
        "change_kind": revision.change_kind,
        "content_sha256": revision.content_sha256,
        "content_length": revision.content_length,
        "topology": topology,
        "created_at": revision.created_at,
        "created_by": revision.created_by,
        "is_current": revision.id == current_revision_id,
    }


async def _resolve_owned_molecular_revision(
    molbio_session: AsyncSession,
    sequence_id: str,
    revision_id: str,
) -> MolecularRevision:
    document = await molbio_session.get(MolecularDocument, sequence_id)
    revision = await molbio_session.get(MolecularRevision, revision_id)
    if (
        document is None
        or revision is None
        or revision.document_id != document.id
    ):
        raise HTTPException(
            status_code=404,
            detail="Saved molecular sequence or immutable revision not found",
        )
    try:
        _snapshot_sequence(revision)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return revision


class SavedSequenceMetadata(BaseModel):
    id: str
    name: str
    description: Optional[str]
    sequence_type: str
    is_circular: bool
    length: int
    features: Optional[List[Any]]
    primers: Optional[List[Any]]
    organism: Optional[str]
    accession: Optional[str]
    source_file: Optional[str]
    gc_content: Optional[float]
    parent_id: Optional[str]
    operation: Optional[str]
    operation_params: Optional[dict]
    version: int
    created_at: datetime
    updated_at: Optional[datetime]

    model_config = ConfigDict(from_attributes=True)


class NucleotideSequenceResponse(SavedSequenceMetadata):
    sequence: str


class PCRBindingSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: int = Field(ge=0, description="Zero-based start of the template footprint")
    anneal_length: int = Field(ge=1, description="Length of the maximal matching 3′ suffix")


class PCRBindingResponse(PCRBindingSelection):
    end: int
    overhang_length: int


class PCRPrimerResponse(BaseModel):
    sequence: str
    annealing_sequence: str
    tail_sequence: str
    binding: PCRBindingResponse
    annealing_tm: dict[str, Any]
    full_oligo_tm: dict[str, Any]


class PCRProductResponse(BaseModel):
    sequence: str
    start: int
    end: int
    length: int
    wraps_origin: bool
    # Optional only for reading existing immutable, pre-v2 results.
    template_span: Optional[int] = None
    min_anneal_length: Optional[int] = None
    method: Optional[str] = None
    forward_primer: Optional[PCRPrimerResponse] = None
    reverse_primer: Optional[PCRPrimerResponse] = None
    warnings: list[str] = Field(default_factory=list)


class MolbioOperationResponse(BaseModel):
    sequence: Optional[NucleotideSequenceResponse] = None
    product: Optional[PCRProductResponse] = None
    message: str
    experiment_id: Optional[str] = None
    experiment_revision_id: Optional[str] = None
    operation_id: Optional[str] = None
    reused: bool = False


async def resolve_sequence(
    data: SequenceInput, session: AsyncSession
) -> NucleotideSequence:
    if data.sequence_id:
        result = await session.execute(
            select(NucleotideSequence).where(NucleotideSequence.id == data.sequence_id)
        )
        seq = result.scalar_one_or_none()
        if not seq:
            raise HTTPException(status_code=404, detail="Sequence not found")
        return seq
    if not data.sequence:
        raise HTTPException(
            status_code=400, detail="Sequence or sequence_id is required"
        )
    sequence_type = normalize_sequence_type(data.sequence_type, data.sequence)
    seq_clean = clean_inline_sequence(data.sequence, sequence_type)
    if not seq_clean:
        raise HTTPException(
            status_code=400, detail="Sequence contains no valid nucleotides"
        )
    gc = 0.0
    if seq_clean:
        gc = round(
            ((seq_clean.count("G") + seq_clean.count("C")) / len(seq_clean)) * 100, 2
        )
    # Construct a temporary sequence object
    return NucleotideSequence(
        id=str(uuid.uuid4()),
        name=data.name or "Unnamed Sequence",
        description=None,
        sequence=seq_clean,
        sequence_type=sequence_type,
        is_circular=data.is_circular,
        length=len(seq_clean),
        features=[],
        primers=[],
        organism=None,
        accession=None,
        source_file=None,
        gc_content=gc,
        parent_id=None,
        operation=None,
        operation_params=None,
        version=1,
    )


def create_child_sequence(
    parent: Optional[NucleotideSequence],
    sequence: str,
    name: str,
    circular: bool,
    operation: str,
    operation_params: dict,
    sequence_type: Optional[str] = None,
    features: Optional[list[dict]] = None,
    primers: Optional[list[dict]] = None,
) -> NucleotideSequence:
    def calc_gc(seq: str) -> float:
        if not seq:
            return 0.0
        gc = seq.count("G") + seq.count("C")
        return round((gc / len(seq)) * 100, 2)

    parent_id = parent.id if parent else None
    version = (parent.version + 1) if parent and parent.version else 1
    return NucleotideSequence(
        id=str(uuid.uuid4()),
        name=name,
        description=parent.description if parent else None,
        sequence=sequence,
        sequence_type=normalize_sequence_type(
            sequence_type or (parent.sequence_type if parent else None), sequence
        ),
        molecule_strandedness=(parent.molecule_strandedness if parent else "unknown"),
        molecule_orientation=(parent.molecule_orientation if parent else "unknown"),
        is_circular=circular,
        length=len(sequence),
        features=features or [],
        primers=primers or [],
        analysis_tracks=[],
        organism=parent.organism if parent else None,
        accession=parent.accession if parent else None,
        source_file=None,
        gc_content=calc_gc(sequence),
        parent_id=parent_id,
        operation=operation,
        operation_params=operation_params,
        version=version,
    )


def normalize_primer_sequence(
    sequence: str, sequence_type: Optional[str] = None
) -> tuple[str, str]:
    resolved_type = normalize_sequence_type(
        sequence_type or infer_primer_sequence_type(sequence),
        sequence,
    )
    try:
        normalized = canonicalize_nucleotide_sequence(
            sequence,
            resolved_type,
            allow_empty=False,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return normalized, resolved_type
