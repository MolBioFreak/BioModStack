"""
Nucleotide Sequences API for BioDesigner.

Provides CRUD operations for DNA/RNA sequences with feature annotations.
"""

from fastapi import APIRouter, HTTPException, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import Annotated, Optional, List, Any, Literal
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_, func, case
from datetime import datetime, timezone
import hashlib
import re
import uuid
import math

from molbio_database import get_molbio_session
from molbio_models import MolecularDocument, MolecularRevision, NucleotideSequence, Primer
from molbio_ngs_database import get_molbio_ngs_session
from molbio_ngs_models import MolBioNGSDomainState, MolBioNGSDomainStateMember, MolBioNGSMemberReceipt
from services.molbio_persistence import (
    begin_immediate_molbio_write,
    record_primer_revision,
    record_sequence_deletion,
    record_sequence_revision,
    resolve_sequence_operation_params,
)
from services.nucleotide_validation import canonicalize_nucleotide_sequence


router = APIRouter(prefix="/api/sequences", tags=["sequences"])


def _sortable_timestamp(value: Optional[datetime]) -> datetime:
    """Return one UTC-aware value so mixed legacy timestamps remain sortable."""
    if value is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


# ═══════════════════════════════════════════════════════════════════════════════
# PYDANTIC SCHEMAS
# ═══════════════════════════════════════════════════════════════════════════════

class FeatureSchema(BaseModel):
    """Feature annotation on a sequence."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    name: str
    type: str = "misc_feature"
    start: Optional[int] = None
    end: Optional[int] = None
    strand: int = 1  # 1 for forward, -1 for reverse
    color: Optional[str] = None
    description: Optional[str] = None
    notes: Optional[dict] = None
    qualifiers: Optional[dict] = None
    provenance: Optional[dict] = None
    segments: Optional[List[dict[str, int]]] = None


class PrimerSiteSchema(BaseModel):
    """Validated binding-site placement while preserving optional provenance."""
    start: int
    end: int
    strand: Optional[int] = None
    tm: Optional[float] = None
    note: Optional[str] = None

    model_config = ConfigDict(extra="allow")


class PrimerSchema(BaseModel):
    """Primer associated with a sequence."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    name: str
    sequence: str
    sequence_type: Optional[str] = None
    start: int
    end: int
    strand: int = 1
    binding_status: Optional[Literal["needs_review"]] = None
    binding_warning: Optional[str] = None
    tm: Optional[float] = None
    gc_percent: Optional[float] = None
    tm_algorithm: Optional[str] = None
    tm_salt_correction: Optional[str] = None
    tm_settings: Optional[dict] = None
    notes: Optional[dict] = None
    provenance: Optional[dict] = None
    sites: Optional[List[PrimerSiteSchema]] = None


class AnalysisTrackSchema(BaseModel):
    """Analysis/evidence track aligned to a nucleotide sequence."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    name: str
    kind: str = "custom"
    description: Optional[str] = None
    color: Optional[str] = None
    source_format: Optional[str] = None
    source_name: Optional[str] = None
    source_url: Optional[str] = None
    normalization: Optional[str] = None
    values: List[Optional[float]] = Field(default_factory=list)
    min_value: Optional[float] = None
    max_value: Optional[float] = None
    created_at: Optional[str] = None

    @field_validator("values")
    @classmethod
    def values_must_be_finite(
        cls, values: Optional[List[Optional[float]]]
    ) -> Optional[List[Optional[float]]]:
        if values is not None and any(
            value is not None and not math.isfinite(value) for value in values
        ):
            raise ValueError("Analysis track values must be finite")
        return values

    @field_validator("min_value", "max_value")
    @classmethod
    def bounds_must_be_finite(cls, value: Optional[float]) -> Optional[float]:
        if value is not None and not math.isfinite(value):
            raise ValueError("Analysis track bounds must be finite")
        return value


class NucleotideSequenceCreate(BaseModel):
    """Schema for creating a new sequence."""
    name: str
    description: Optional[str] = None
    sequence: str
    sequence_type: str = "dna"
    molecule_strandedness: Optional[str] = None
    molecule_orientation: Optional[str] = None
    is_circular: bool = False
    features: Optional[List[FeatureSchema]] = None
    primers: Optional[List[PrimerSchema]] = None
    analysis_tracks: Optional[List[AnalysisTrackSchema]] = None
    organism: Optional[str] = None
    accession: Optional[str] = None
    source_file: Optional[str] = None


class NucleotideSequenceUpdate(BaseModel):
    """Schema for updating an existing sequence."""
    name: Optional[str] = None
    description: Optional[str] = None
    sequence: Optional[str] = None
    sequence_type: Optional[str] = None
    molecule_strandedness: Optional[str] = None
    molecule_orientation: Optional[str] = None
    is_circular: Optional[bool] = None
    features: Optional[List[FeatureSchema]] = None
    primers: Optional[List[PrimerSchema]] = None
    analysis_tracks: Optional[List[AnalysisTrackSchema]] = None
    organism: Optional[str] = None
    accession: Optional[str] = None
    source_file: Optional[str] = None
    expected_version: Optional[int] = None
    expected_revision_id: Optional[str] = None


class NucleotideSequenceResponse(BaseModel):
    """Schema for sequence response."""
    id: str
    name: str
    description: Optional[str]
    sequence: str
    sequence_type: str
    molecule_strandedness: str
    molecule_orientation: str
    molecule_label: str
    is_circular: bool
    length: int
    features: Optional[List[Any]]
    primers: Optional[List[Any]]
    analysis_tracks: Optional[List[Any]]
    organism: Optional[str]
    accession: Optional[str]
    source_file: Optional[str]
    gc_content: Optional[float]
    parent_id: Optional[str]
    operation: Optional[str]
    operation_params: Optional[dict]
    version: Optional[int]
    current_revision_id: Optional[str] = None
    entity_kind: str
    topology: str
    created_at: datetime
    updated_at: Optional[datetime]

    model_config = ConfigDict(from_attributes=True)


class NucleotideSequenceListItem(BaseModel):
    """Schema for sequence list response (lighter)."""
    id: str
    name: str
    description: Optional[str]
    sequence_type: str
    molecule_strandedness: str
    molecule_orientation: str
    molecule_label: str
    is_circular: bool
    length: int
    gc_content: Optional[float]
    feature_count: int
    organism: Optional[str]
    accession: Optional[str]
    source_file: Optional[str]
    entity_kind: str
    topology: str
    created_at: datetime
    updated_at: Optional[datetime]


class SavedGibsonWorkupListItem(BaseModel):
    """Small read model for construct-backed, server-persisted Gibson workups."""
    id: str
    name: str
    description: Optional[str]
    length: int
    topology: str
    engine: Optional[str]
    engine_version: Optional[str]
    fragment_count: int
    primer_count: int
    created_at: datetime
    updated_at: Optional[datetime]


class MolecularRevisionReopenParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sequence_id: str
    revision_id: str


class MolecularRevisionReopenDestination(BaseModel):
    model_config = ConfigDict(extra="forbid")

    surface: Literal["molbio-sequence-revision"]
    params: MolecularRevisionReopenParams


class MolecularRevisionResponse(BaseModel):
    """Exact immutable molecular snapshot with a server-authored reopen identity."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    sequence_id: str
    document_kind: str
    document_name: str
    revision_id: str
    revision_number: int
    parent_revision_id: Optional[str]
    change_kind: str
    relation: Literal["current", "historical"]
    snapshot: dict[str, Any]
    content_sha256: str
    content_length: int
    operation_id: Optional[str]
    provenance: dict[str, Any]
    created_at: datetime
    created_by: Optional[str]
    reopen_destination: MolecularRevisionReopenDestination


# ═══════════════════════════════════════════════════════════════════════════════
# HELPER FUNCTIONS
# ═══════════════════════════════════════════════════════════════════════════════

def calculate_gc_content(sequence: str) -> float:
    """Calculate GC content percentage."""
    seq = sequence.upper()
    gc_count = seq.count('G') + seq.count('C')
    total = len(seq)
    if total == 0:
        return 0.0
    return round((gc_count / total) * 100, 2)


def clean_sequence(sequence: str, seq_type: str = "dna") -> str:
    """Clean, canonicalize, and validate a DNA/RNA nucleotide sequence."""
    return canonicalize_nucleotide_sequence(sequence, seq_type, allow_empty=True)


def normalize_sequence_type(sequence_type: Optional[str], sequence: str) -> str:
    """Normalize a requested sequence type or infer one from sequence content."""
    normalized = (sequence_type or "").strip().lower()
    if normalized in {"dna", "rna"}:
        return normalized
    if "rna" in normalized:
        return "rna"
    if "dna" in normalized:
        return "dna"

    upper = sequence.upper()
    if "U" in upper and "T" not in upper:
        return "rna"
    return "dna"


def normalize_molecule_strandedness(strandedness: Optional[str], sequence_type: str) -> str:
    """Normalize molecule strandedness, preserving explicit ss/ds metadata when present."""
    token = (strandedness or "").strip().lower().replace("_", "-").replace(" ", "-")
    if token in {
        "ss",
        "single",
        "single-stranded",
        "single-strand",
        "single-stranded-dna",
        "single-stranded-rna",
        "ss-dna",
        "ss-rna",
        "ssdna",
        "ssrna",
    } or "single-strand" in token or "ssrna" in token or "ssdna" in token or "ss-rna" in token or "ss-dna" in token:
        return "single"
    if token in {
        "ds",
        "double",
        "double-stranded",
        "double-strand",
        "double-stranded-dna",
        "double-stranded-rna",
        "ds-dna",
        "ds-rna",
        "dsdna",
        "dsrna",
    } or "double-strand" in token or "dsrna" in token or "dsdna" in token or "ds-rna" in token or "ds-dna" in token:
        return "double"
    if token in {"unknown", "not-known", "na", "n/a"}:
        return "unknown"

    # Legacy imports did not carry strandedness. These defaults match the common
    # construct assumptions while still allowing ssDNA/dsRNA to be explicit.
    return "single" if sequence_type == "rna" else "double"


def normalize_molecule_orientation(orientation: Optional[str], strandedness: str) -> str:
    """Normalize single-strand sense/orientation metadata."""
    if strandedness == "double":
        return "not_applicable"

    token = (orientation or "").strip().lower().replace("_", "-").replace(" ", "-")
    if token in {"+", "plus", "positive", "positive-sense", "positive-strand", "plus-sense", "plus-strand", "+sense", "sense", "coding"}:
        return "positive"
    if token in {"-", "minus", "negative", "negative-sense", "negative-strand", "minus-sense", "minus-strand", "-sense", "antisense", "anti-sense"}:
        return "negative"
    if token in {"ambisense", "ambi-sense", "+/-", "-/+"}:
        return "ambisense"
    if token in {"not-applicable", "not_applicable", "n/a", "na"}:
        return "not_applicable"
    return "unknown"


def molecule_label_for(sequence_type: str, strandedness: str, orientation: str) -> str:
    polymer = "RNA" if sequence_type == "rna" else "DNA"
    if strandedness == "double":
        return f"ds{polymer}"
    if strandedness == "single":
        if orientation == "positive":
            return f"(+)ss{polymer}"
        if orientation == "negative":
            return f"(-)ss{polymer}"
        if orientation == "ambisense":
            return f"ambisense ss{polymer}"
        return f"ss{polymer}"
    return polymer


def entity_kind_for(sequence_type: str, is_circular: bool, strandedness: str = "unknown", orientation: str = "unknown") -> str:
    """Derive a UI-friendly construct kind without requiring consumers to infer labels."""
    if sequence_type == "dna" and is_circular and strandedness in {"unknown", "double"}:
        return "plasmid"
    label = molecule_label_for(sequence_type, strandedness, orientation).lower()
    label = label.replace("(+)", "positive_").replace("(-)", "negative_").replace(" ", "_")
    return f"circular_{label}" if is_circular else label


def topology_for(is_circular: bool) -> str:
    return "circular" if is_circular else "linear"


async def _molecular_revision_response(
    document: MolecularDocument,
    revision: MolecularRevision,
    *,
    session: AsyncSession,
    parent_revision_id: Optional[str],
) -> MolecularRevisionResponse:
    snapshot = revision.snapshot
    if not isinstance(snapshot, dict):
        raise ValueError("immutable molecular revision snapshot is not an object")
    raw_sequence = snapshot.get("sequence")
    if not isinstance(raw_sequence, str):
        raise ValueError("immutable molecular revision snapshot has no sequence")
    sequence_type = str(snapshot.get("sequence_type") or document.document_kind or "dna")
    canonical_sequence = canonicalize_nucleotide_sequence(
        raw_sequence,
        sequence_type,
        allow_empty=False,
    )
    if canonical_sequence != raw_sequence:
        raise ValueError("immutable molecular revision snapshot is not canonical")
    content_sha256 = hashlib.sha256(raw_sequence.encode("utf-8")).hexdigest()
    if (
        content_sha256 != revision.content_sha256
        or len(raw_sequence) != revision.content_length
    ):
        raise ValueError("immutable molecular revision content digest or length is invalid")
    snapshot = dict(snapshot)
    if "operation_params" in snapshot:
        snapshot["operation_params"] = await resolve_sequence_operation_params(
            session, snapshot["operation_params"],
        )
    return MolecularRevisionResponse(
        document_id=document.id,
        sequence_id=document.id,
        document_kind=document.document_kind,
        document_name=document.name,
        revision_id=revision.id,
        revision_number=revision.revision_number,
        parent_revision_id=parent_revision_id,
        change_kind=revision.change_kind,
        relation="current" if document.current_revision_id == revision.id else "historical",
        snapshot=dict(snapshot),
        content_sha256=revision.content_sha256,
        content_length=revision.content_length,
        operation_id=revision.operation_id,
        provenance=dict(revision.provenance or {}),
        created_at=revision.created_at,
        created_by=revision.created_by,
        reopen_destination=MolecularRevisionReopenDestination(
            surface="molbio-sequence-revision",
            params=MolecularRevisionReopenParams(
                sequence_id=document.id,
                revision_id=revision.id,
            ),
        ),
    )


async def _latest_revision_id(
    session: AsyncSession,
    sequence_id: str,
) -> Optional[str]:
    """Return the latest immutable MolecularRevision.id for sequence_id, if any."""
    return (
        await session.execute(
            select(MolecularRevision.id)
            .where(MolecularRevision.document_id == sequence_id)
            .order_by(MolecularRevision.revision_number.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


def serialize_sequence(
    seq: NucleotideSequence,
    current_revision_id: Optional[str] = None,
) -> NucleotideSequenceResponse:
    """Serialize a DB sequence row with computed frontend-facing metadata."""
    strandedness = normalize_molecule_strandedness(getattr(seq, "molecule_strandedness", None), seq.sequence_type)
    orientation = normalize_molecule_orientation(getattr(seq, "molecule_orientation", None), strandedness)
    molecule_label = molecule_label_for(seq.sequence_type, strandedness, orientation)
    return NucleotideSequenceResponse(
        id=seq.id,
        name=seq.name,
        description=seq.description,
        sequence=seq.sequence,
        sequence_type=seq.sequence_type,
        molecule_strandedness=strandedness,
        molecule_orientation=orientation,
        molecule_label=molecule_label,
        is_circular=seq.is_circular,
        length=seq.length,
        features=normalize_feature_payloads(seq.features, seq.length),
        primers=seq.primers,
        analysis_tracks=seq.analysis_tracks,
        organism=seq.organism,
        accession=seq.accession,
        source_file=seq.source_file,
        gc_content=seq.gc_content,
        parent_id=seq.parent_id,
        operation=seq.operation,
        operation_params=seq.operation_params,
        version=seq.version,
        current_revision_id=current_revision_id,
        entity_kind=entity_kind_for(seq.sequence_type, seq.is_circular, strandedness, orientation),
        topology=topology_for(seq.is_circular),
        created_at=seq.created_at,
        updated_at=seq.updated_at,
    )


def normalize_analysis_tracks(
    tracks: Optional[List[AnalysisTrackSchema]],
    sequence_length: int,
) -> List[dict]:
    """Validate and serialize aligned analysis/evidence tracks."""
    if not tracks:
        return []

    normalized: List[dict] = []
    for track in tracks:
        payload = track.model_dump()
        values = payload.get("values") or []
        if len(values) != sequence_length:
            raise HTTPException(
                status_code=400,
                detail=f"Analysis track '{payload.get('name', 'unnamed')}' has {len(values)} values but sequence length is {sequence_length}",
            )

        numeric_values = [value for value in values if value is not None]
        if any(not math.isfinite(value) for value in numeric_values):
            raise HTTPException(
                status_code=400,
                detail=f"Analysis track '{payload.get('name', 'unnamed')}' contains a non-finite value",
            )
        for bound_name in ("min_value", "max_value"):
            bound = payload.get(bound_name)
            if bound is not None and not math.isfinite(bound):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Analysis track '{payload.get('name', 'unnamed')}' "
                        f"contains a non-finite {bound_name}"
                    ),
                )
        if numeric_values:
            payload["min_value"] = min(numeric_values) if payload.get("min_value") is None else payload["min_value"]
            payload["max_value"] = max(numeric_values) if payload.get("max_value") is None else payload["max_value"]

        normalized.append(payload)

    return normalized


def normalize_feature_type(feature_type: Optional[str]) -> str:
    """Normalize common UTR aliases to canonical INSDC feature keys."""

    trimmed = (feature_type or "").strip()
    if not trimmed:
        return "misc_feature"
    compact = (
        trimmed.replace("′", "'")
        .replace("’", "'")
        .replace("`", "'")
        .lower()
    )
    compact = re.sub(r"[\s_'\-]", "", compact)
    if compact in {"5utr", "5primeutr"}:
        return "5'UTR"
    if compact in {"3utr", "3primeutr"}:
        return "3'UTR"
    return trimmed


def normalize_feature_payloads(
    features: Optional[List[Any]],
    sequence_length: Optional[int] = None,
) -> List[dict]:
    if not features:
        return []

    normalized: List[dict] = []
    for raw_feature in features:
        payload = raw_feature.model_dump() if isinstance(raw_feature, BaseModel) else dict(raw_feature)
        payload["type"] = normalize_feature_type(payload.get("type"))
        segments = payload.get("segments") or []
        if not segments:
            start = payload.get("start")
            end = payload.get("end")
            if start is None or end is None:
                raise HTTPException(status_code=400, detail=f"Feature '{payload.get('name', 'unnamed')}' is missing both segments and start/end coordinates")
            segments = [{"start": int(start), "end": int(end)}]

        normalized_segments: List[dict[str, int]] = []
        for segment in segments:
            start = int(segment.get("start"))
            end = int(segment.get("end"))
            if end <= start:
                raise HTTPException(
                    status_code=400,
                    detail=f"Feature '{payload.get('name', 'unnamed')}' contains an invalid segment {start}-{end}",
                )
            if sequence_length is not None and (start < 0 or end > sequence_length):
                raise HTTPException(
                    status_code=400,
                    detail=f"Feature '{payload.get('name', 'unnamed')}' segment {start}-{end} exceeds sequence length {sequence_length}",
                )
            normalized_segments.append({"start": start, "end": end})

        payload["segments"] = normalized_segments
        payload["start"] = min(segment["start"] for segment in normalized_segments)
        payload["end"] = max(segment["end"] for segment in normalized_segments)
        payload["strand"] = -1 if int(payload.get("strand", 1)) == -1 else 1
        if payload.get("qualifiers") is None and payload.get("notes") is not None:
            payload["qualifiers"] = payload["notes"]
        if payload.get("notes") is None and payload.get("qualifiers") is not None:
            payload["notes"] = payload["qualifiers"]
        normalized.append(payload)

    return normalized


def normalize_primer_payloads(
    primers: Optional[List[Any]],
    sequence_length: int,
    is_circular: bool,
    sequence: Optional[str] = None,
) -> List[dict]:
    """Validate primer placement and serialize canonical binding-site segments."""

    if not primers:
        return []
    if sequence_length <= 0:
        raise HTTPException(status_code=400, detail="Primer placement requires a non-empty sequence")

    normalized: List[dict] = []
    for raw_primer in primers:
        payload = raw_primer.model_dump() if isinstance(raw_primer, BaseModel) else dict(raw_primer)
        primer_name = str(payload.get("name") or "unnamed")
        try:
            start = int(str(payload.get("start")))
            end = int(str(payload.get("end")))
            strand = int(str(payload.get("strand", 1)))
        except (TypeError, ValueError) as error:
            raise HTTPException(
                status_code=400,
                detail=f"Primer '{primer_name}' has non-integer placement coordinates",
            ) from error

        if strand not in {-1, 1}:
            raise HTTPException(
                status_code=400,
                detail=f"Primer '{primer_name}' strand must be +1 or -1",
            )
        if payload.get("binding_status") == "needs_review":
            if start != 0 or end != 0 or payload.get("sites"):
                raise HTTPException(status_code=400, detail=f"Unplaced primer '{primer_name}' must not retain binding coordinates")
            payload.update(start=0, end=0, sites=[], strand=strand)
            payload["binding_warning"] = payload.get("binding_warning") or "Review this primer binding after template changes."
            for key in ("tm", "tm_algorithm", "tm_salt_correction", "tm_settings"):
                payload[key] = None
            normalized.append(payload)
            continue
        if not (0 <= start < sequence_length and 0 <= end <= sequence_length):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Primer '{primer_name}' placement {start}-{end} exceeds "
                    f"sequence length {sequence_length}"
                ),
            )
        if start == end:
            raise HTTPException(
                status_code=400,
                detail=f"Primer '{primer_name}' placement must contain at least one base",
            )
        if not is_circular and end <= start:
            raise HTTPException(
                status_code=400,
                detail=f"Primer '{primer_name}' cannot wrap on a linear sequence",
            )

        if start < end:
            expected_ranges = [(start, end)]
        else:
            expected_ranges = [(start, sequence_length)]
            if end > 0:
                expected_ranges.append((0, end))

        raw_sites = payload.get("sites") or [
            {"start": site_start, "end": site_end, "strand": strand}
            for site_start, site_end in expected_ranges
        ]
        normalized_sites: List[dict[str, Any]] = []
        for raw_site in raw_sites:
            site = raw_site.model_dump(exclude_none=True) if isinstance(raw_site, BaseModel) else {
                key: value for key, value in dict(raw_site).items() if value is not None
            }
            try:
                site_start = int(str(site.get("start")))
                site_end = int(str(site.get("end")))
                site_strand_value = site.get("strand")
                site_strand = (
                    strand
                    if site_strand_value is None
                    else int(str(site_strand_value))
                )
            except (TypeError, ValueError) as error:
                raise HTTPException(
                    status_code=400,
                    detail=f"Primer '{primer_name}' contains non-integer site coordinates",
                ) from error
            if site_strand not in {-1, 1}:
                raise HTTPException(
                    status_code=400,
                    detail=f"Primer '{primer_name}' site strand must be +1 or -1",
                )
            if site_strand != strand:
                raise HTTPException(
                    status_code=400,
                    detail=f"Primer '{primer_name}' site strand does not match primer strand",
                )
            if not (0 <= site_start < site_end <= sequence_length):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Primer '{primer_name}' site {site_start}-{site_end} exceeds "
                        f"sequence length {sequence_length} or is empty/reversed"
                    ),
                )
            site["start"] = site_start
            site["end"] = site_end
            site["strand"] = site_strand
            normalized_sites.append(site)

        actual_ranges = [
            (site["start"], site["end"])
            for site in normalized_sites
        ]
        if actual_ranges != expected_ranges:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Primer '{primer_name}' sites {actual_ranges} do not match "
                    f"placement {expected_ranges}"
                ),
            )

        payload["start"] = start
        payload["end"] = end
        payload["strand"] = strand
        payload["sites"] = normalized_sites
        if sequence is not None:
            # An edit can leave legal coordinates that no longer describe this
            # oligo. Preserve the ordered primer but withdraw its binding claim.
            from Bio.Data.IUPACData import ambiguous_dna_values
            from Bio.Seq import Seq

            target = "".join(sequence[a:b] for a, b in expected_ranges).upper().replace("U", "T")
            if strand == -1:
                target = str(Seq(target).reverse_complement())
            oligo = str(payload.get("sequence") or "").upper().replace("U", "T")
            compatible = len(oligo) >= len(target) and bool(target) and all(
                set(ambiguous_dna_values.get(a, "")) & set(ambiguous_dna_values.get(b, ""))
                for a, b in zip(oligo[-len(target):], target)
            )
            if not compatible:
                payload.update(start=0, end=0, sites=[], binding_status="needs_review",
                               binding_warning="Template changes invalidated this primer binding. Review or re-add the primer.")
                for key in ("tm", "tm_algorithm", "tm_salt_correction", "tm_settings"):
                    payload[key] = None
        normalized.append(payload)

    return normalized


# ═══════════════════════════════════════════════════════════════════════════════
# API ENDPOINTS
# ═══════════════════════════════════════════════════════════════════════════════

@router.get("/", response_model=List[NucleotideSequenceListItem])
async def list_sequences(
    session: AsyncSession = Depends(get_molbio_session),
    native: AsyncSession = Depends(get_molbio_ngs_session),
    search: Optional[str] = Query(None, description="Search by name, description, accession, organism, or source file"),
    sequence_type: Optional[str] = Query(None, description="Filter by polymer type: dna or rna"),
    topology: str = Query("all", description="Filter by topology: all, circular, linear"),
    sort_by: str = Query("updated_at", description="Sort by updated_at, created_at, name, length, gc_content, or feature_count"),
    sort_desc: bool = Query(True, description="Sort descending"),
    sequence_ids: Annotated[Optional[str], Query(max_length=10000, description="Comma-separated exact sequence IDs, at most 256")] = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    project_membership: Annotated[Literal["all", "unassigned"], Query(description="Unassigned excludes sequences in any current Project state")] = "all",
    response: Response = None,
):
    """List all nucleotide sequences."""
    # Match the viewer's annotation count without hydrating sequence blobs.
    # GenBank source records are retained metadata, not map annotations.
    feature_entries = func.json_each(NucleotideSequence.features).table_valued("value", "type")
    feature_count = (
        select(func.count()).select_from(feature_entries)
        .where(feature_entries.c.type == "object")
        .where(func.lower(func.trim(func.coalesce(func.json_extract(feature_entries.c.value, "$.type"), ""))) != "source")
        .correlate(NucleotideSequence).scalar_subquery()
    )
    summary_fields = (
        "id", "name", "description", "sequence_type", "molecule_strandedness",
        "molecule_orientation", "is_circular", "length", "gc_content", "organism",
        "accession", "source_file", "created_at", "updated_at",
    )
    query = select(
        *(getattr(NucleotideSequence, field) for field in summary_fields),
        feature_count.label("feature_count"),
    )

    if sequence_ids is not None:
        exact_ids = sequence_ids.split(",")
        if not exact_ids or len(exact_ids) > 256 or any(not item or item != item.strip() or len(item) > 100 for item in exact_ids):
            raise HTTPException(status_code=422, detail="sequence_ids must contain 1–256 exact non-empty IDs")
        query = query.where(NucleotideSequence.id.in_(exact_ids))

    normalized_type = sequence_type.strip().lower() if sequence_type else None
    if normalized_type in {"dna", "rna"}:
        query = query.where(NucleotideSequence.sequence_type == normalized_type)

    if topology == "circular":
        query = query.where(NucleotideSequence.is_circular.is_(True))
    elif topology == "linear":
        query = query.where(NucleotideSequence.is_circular.is_(False))

    if search:
        search_pattern = f"%{search.strip()}%"
        query = query.where(or_(
            NucleotideSequence.name.ilike(search_pattern),
            NucleotideSequence.description.ilike(search_pattern),
            NucleotideSequence.organism.ilike(search_pattern),
            NucleotideSequence.accession.ilike(search_pattern),
            NucleotideSequence.source_file.ilike(search_pattern),
        ))

    sort_expression = {
        "name": func.bms_unicode_lower(func.coalesce(NucleotideSequence.name, "")),
        "length": func.coalesce(NucleotideSequence.length, 0),
        "gc_content": func.coalesce(NucleotideSequence.gc_content, 0.0),
        "feature_count": feature_count,
        "created_at": func.coalesce(func.julianday(NucleotideSequence.created_at), 0),
    }.get(sort_by, func.coalesce(func.julianday(func.coalesce(
        NucleotideSequence.updated_at, NucleotideSequence.created_at,
    )), 0))
    query = query.order_by(
        sort_expression.desc() if sort_desc else sort_expression.asc(),
        NucleotideSequence.id.asc(),
    )
    if project_membership == "unassigned":
        if response is not None:
            response.headers["X-BNS-Sequence-Scope"] = "unassigned"
        # The two stores have separate ownership. Resolve current membership for
        # bounded candidate batches, then page the filtered result. Filtering only
        # an already limited recent page would hide older unassigned sequences.
        paginated = []
        scan_offset = 0
        remaining_offset = offset
        batch_size = max(100, limit)
        receipt_sequence_id = func.json_extract(MolBioNGSMemberReceipt.reopen_destination, "$.params.sequence_id")
        while len(paginated) < limit:
            candidates = (await session.execute(query.offset(scan_offset).limit(batch_size))).all()
            if not candidates:
                break
            skip_native_check = False
            if getattr(native, "_is_lazy_molbio_ngs_session", False):
                from biomodstack_runtime_profile import install_feature_enabled
                skip_native_check = not install_feature_enabled("ngs_ont")
            if skip_native_check:
                assigned = set()
            else:
                assigned = set((await native.scalars(
                    select(receipt_sequence_id).select_from(MolBioNGSMemberReceipt)
                    .join(MolBioNGSDomainStateMember, MolBioNGSDomainStateMember.receipt_id == MolBioNGSMemberReceipt.receipt_id)
                    .join(MolBioNGSDomainState, MolBioNGSDomainState.current_state_revision_id == MolBioNGSDomainStateMember.state_revision_id)
                    .where(MolBioNGSMemberReceipt.entity_kind == "molecular_revision",
                           receipt_sequence_id.in_([candidate.id for candidate in candidates]))
                    .distinct()
                )).all())
            for candidate in candidates:
                if candidate.id in assigned:
                    continue
                if remaining_offset:
                    remaining_offset -= 1
                    continue
                paginated.append(candidate)
                if len(paginated) == limit:
                    break
            scan_offset += len(candidates)
            if len(candidates) < batch_size:
                break
    else:
        paginated = (await session.execute(query.offset(offset).limit(limit))).all()

    return [
        NucleotideSequenceListItem(
            id=seq.id,
            name=seq.name,
            description=seq.description,
            sequence_type=seq.sequence_type,
            molecule_strandedness=(strandedness := normalize_molecule_strandedness(getattr(seq, "molecule_strandedness", None), seq.sequence_type)),
            molecule_orientation=(orientation := normalize_molecule_orientation(getattr(seq, "molecule_orientation", None), strandedness)),
            molecule_label=molecule_label_for(seq.sequence_type, strandedness, orientation),
            is_circular=seq.is_circular,
            length=seq.length,
            gc_content=seq.gc_content,
            feature_count=seq.feature_count,
            organism=seq.organism,
            accession=seq.accession,
            source_file=seq.source_file,
            entity_kind=entity_kind_for(seq.sequence_type, seq.is_circular, strandedness, orientation),
            topology=topology_for(seq.is_circular),
            created_at=seq.created_at,
            updated_at=seq.updated_at,
        )
        for seq in paginated
    ]


@router.get("/assembly-workups", response_model=List[SavedGibsonWorkupListItem])
async def list_saved_gibson_workups(
    session: AsyncSession = Depends(get_molbio_session),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """Page historical Gibson summaries without materializing DNA or replay blobs."""
    params = case(
        (func.json_valid(NucleotideSequence.operation_params), NucleotideSequence.operation_params),
        else_="{}",
    )

    def text_field(key):
        path = f"$.{key}"
        return case((func.json_type(params, path) == "text", func.json_extract(params, path)), else_=None)

    def array_count(key):
        path = f"$.{key}"
        return case((func.json_type(params, path) == "array", func.json_array_length(params, path)), else_=0)

    # Missing keys fall through; explicit null/wrong types must not fall through.
    fragment_count = case(
        (or_(NucleotideSequence.operation == 'golden_gate_design', text_field('schema') == 'bms.gibson-workup-ref.v1'), func.coalesce(func.json_extract(params, '$.fragment_count'), 0)),
        (func.json_type(params, "$.ordered_fragments").is_not(None), array_count("ordered_fragments")),
        (func.json_type(params, "$.source_fragments").is_not(None), array_count("source_fragments")),
        else_=array_count("fragments"),
    )
    rows = (await session.execute(
        select(
            NucleotideSequence.id, NucleotideSequence.name, NucleotideSequence.description,
            NucleotideSequence.length, NucleotideSequence.is_circular,
            NucleotideSequence.created_at, NucleotideSequence.updated_at,
            text_field("engine").label("engine"), text_field("engine_version").label("engine_version"),
            fragment_count.label("fragment_count"), case(
                (or_(NucleotideSequence.operation == 'golden_gate_design', text_field('schema') == 'bms.gibson-workup-ref.v1'), func.coalesce(func.json_extract(params, '$.primer_count'), 0)),
                else_=array_count('primers')).label('primer_count'),
        )
        .where(NucleotideSequence.operation.in_(['gibson', 'golden_gate_design']))
        .order_by(NucleotideSequence.updated_at.desc(), NucleotideSequence.created_at.desc(), NucleotideSequence.id.asc())
        .offset(offset).limit(limit)
    )).all()
    return [SavedGibsonWorkupListItem(
        id=row.id, name=row.name, description=row.description, length=row.length,
        topology=topology_for(row.is_circular), engine=row.engine, engine_version=row.engine_version,
        fragment_count=row.fragment_count, primer_count=row.primer_count,
        created_at=row.created_at, updated_at=row.updated_at,
    ) for row in rows]


@router.get(
    "/{sequence_id}/revisions",
    response_model=List[MolecularRevisionResponse],
)
async def list_molecular_revisions(
    sequence_id: str,
    session: AsyncSession = Depends(get_molbio_session),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> List[MolecularRevisionResponse]:
    """List immutable revisions without consulting the mutable sequence projection."""
    document = await session.get(MolecularDocument, sequence_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Molecular document not found")
    revisions = list(
        (
            await session.execute(
                select(MolecularRevision)
                .where(MolecularRevision.document_id == document.id)
                .order_by(MolecularRevision.revision_number.desc())
                .offset(offset if isinstance(offset, int) else 0)
                .limit(limit)
            )
        ).scalars()
    )
    revision_ids_by_number = {
        revision.revision_number: revision.id for revision in revisions
    }
    # A bounded page can begin after its parent. Resolve that one immutable ID
    # directly rather than consulting the mutable NucleotideSequence projection.
    minimum_number = min((revision.revision_number for revision in revisions), default=1)
    if minimum_number > 1 and minimum_number - 1 not in revision_ids_by_number:
        previous_id = (
            await session.execute(
                select(MolecularRevision.id).where(
                    MolecularRevision.document_id == document.id,
                    MolecularRevision.revision_number == minimum_number - 1,
                )
            )
        ).scalar_one_or_none()
        if previous_id is not None:
            revision_ids_by_number[minimum_number - 1] = previous_id
    try:
        return [
            await _molecular_revision_response(
                document,
                revision,
                session=session,
                parent_revision_id=revision_ids_by_number.get(
                    revision.revision_number - 1
                ),
            )
            for revision in revisions
        ]
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.get(
    "/{sequence_id}/revisions/{revision_id}",
    response_model=MolecularRevisionResponse,
)
async def get_molecular_revision(
    sequence_id: str,
    revision_id: str,
    session: AsyncSession = Depends(get_molbio_session),
) -> MolecularRevisionResponse:
    """Read one exact immutable revision even when its mutable projection is absent."""
    document = await session.get(MolecularDocument, sequence_id)
    revision = await session.get(MolecularRevision, revision_id)
    if document is None or revision is None or revision.document_id != document.id:
        raise HTTPException(status_code=404, detail="Molecular revision not found")
    parent_revision_id = None
    if revision.revision_number > 1:
        parent_revision_id = (
            await session.execute(
                select(MolecularRevision.id).where(
                    MolecularRevision.document_id == document.id,
                    MolecularRevision.revision_number == revision.revision_number - 1,
                )
            )
        ).scalar_one_or_none()
    try:
        return await _molecular_revision_response(
            document,
            revision,
            session=session,
            parent_revision_id=parent_revision_id,
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.post("/", response_model=NucleotideSequenceResponse)
async def create_sequence(
    data: NucleotideSequenceCreate,
    session: AsyncSession = Depends(get_molbio_session)
):
    """Create a new nucleotide sequence."""
    # Clean and validate sequence
    normalized_type = normalize_sequence_type(data.sequence_type, data.sequence)
    try:
        cleaned_seq = clean_sequence(data.sequence, normalized_type)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    if not cleaned_seq:
        raise HTTPException(status_code=400, detail="Invalid sequence: no valid nucleotides found")
    
    # Create new sequence record
    strandedness = normalize_molecule_strandedness(data.molecule_strandedness, normalized_type)
    orientation = normalize_molecule_orientation(data.molecule_orientation, strandedness)
    seq_id = str(uuid.uuid4())
    seq = NucleotideSequence(
        id=seq_id,
        name=data.name,
        description=data.description,
        sequence=cleaned_seq,
        sequence_type=normalized_type,
        molecule_strandedness=strandedness,
        molecule_orientation=orientation,
        is_circular=data.is_circular,
        length=len(cleaned_seq),
        features=normalize_feature_payloads(data.features, len(cleaned_seq)),
        primers=normalize_primer_payloads(
            data.primers,
            len(cleaned_seq),
            data.is_circular,
        ),
        analysis_tracks=normalize_analysis_tracks(data.analysis_tracks, len(cleaned_seq)),
        organism=data.organism,
        accession=data.accession,
        source_file=data.source_file,
        gc_content=calculate_gc_content(cleaned_seq)
    )
    
    await begin_immediate_molbio_write(session)
    session.add(seq)
    await record_sequence_revision(
        session,
        seq,
        change_kind="create",
        provenance={"source": "api", "endpoint": "POST /api/sequences/"},
    )
    await session.commit()
    await session.refresh(seq)
    current_rev_id = await _latest_revision_id(session, seq.id)
    
    return serialize_sequence(seq, current_revision_id=current_rev_id)


@router.get("/{sequence_id}", response_model=NucleotideSequenceResponse)
async def get_sequence(
    sequence_id: str,
    session: AsyncSession = Depends(get_molbio_session)
):
    """Get a specific sequence by ID."""
    result = await session.execute(
        select(NucleotideSequence).where(NucleotideSequence.id == sequence_id)
    )
    seq = result.scalar_one_or_none()
    
    if not seq:
        raise HTTPException(status_code=404, detail="Sequence not found")
    
    current_rev_id = await _latest_revision_id(session, seq.id)
    response = serialize_sequence(seq, current_revision_id=current_rev_id)
    response.operation_params = await resolve_sequence_operation_params(session, seq.operation_params)
    return response


@router.put("/{sequence_id}", response_model=NucleotideSequenceResponse)
async def update_sequence(
    sequence_id: str,
    data: NucleotideSequenceUpdate,
    session: AsyncSession = Depends(get_molbio_session)
):
    """Update an existing sequence."""
    await begin_immediate_molbio_write(session)
    result = await session.execute(
        select(NucleotideSequence).where(NucleotideSequence.id == sequence_id)
    )
    seq = result.scalar_one_or_none()
    
    if not seq:
        raise HTTPException(status_code=404, detail="Sequence not found")

    if data.expected_version is not None or data.expected_revision_id is not None:
        current_rev_id = await _latest_revision_id(session, seq.id)
        current_version = seq.version or 1
        if (
            (data.expected_version is not None and current_version != data.expected_version)
            or (data.expected_revision_id is not None and current_rev_id != data.expected_revision_id)
        ):
            current_name = seq.name
            current_updated_at = seq.updated_at.isoformat() if seq.updated_at else None
            await session.rollback()
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "stale_sequence_revision",
                    "message": "This construct was modified elsewhere since you loaded it.",
                    "expected_version": data.expected_version,
                    "expected_revision_id": data.expected_revision_id,
                    "current_version": current_version,
                    "current_revision_id": current_rev_id,
                    "current_name": current_name,
                    "current_updated_at": current_updated_at,
                },
            )

    provided_fields = data.model_fields_set
    values: dict[str, Any] = {}
    next_sequence_type = (
        normalize_sequence_type(data.sequence_type or seq.sequence_type, data.sequence or seq.sequence)
        if data.sequence is not None or data.sequence_type is not None else seq.sequence_type
    )
    next_sequence = seq.sequence
    if data.sequence is not None or next_sequence_type != seq.sequence_type:
        try:
            next_sequence = clean_sequence(
                data.sequence if data.sequence is not None else seq.sequence, next_sequence_type,
            )
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        if not next_sequence:
            raise HTTPException(status_code=400, detail="Invalid sequence: no valid nucleotides found")
    sequence_changed = next_sequence != seq.sequence
    type_changed = next_sequence_type != seq.sequence_type
    next_is_circular = data.is_circular if data.is_circular is not None else seq.is_circular
    topology_changed = next_is_circular != seq.is_circular
    if sequence_changed:
        values.update(sequence=next_sequence, length=len(next_sequence),
                      gc_content=calculate_gc_content(next_sequence))
    if type_changed:
        values["sequence_type"] = next_sequence_type
    if topology_changed:
        values["is_circular"] = next_is_circular
    for field in ("name", "description", "organism", "accession", "source_file"):
        if field in provided_fields and (field != "name" or data.name is not None):
            values[field] = getattr(data, field)
    if data.molecule_strandedness is not None or type_changed:
        values["molecule_strandedness"] = normalize_molecule_strandedness(
            data.molecule_strandedness or seq.molecule_strandedness, next_sequence_type,
        )
    if data.molecule_orientation is not None or "molecule_strandedness" in values:
        values["molecule_orientation"] = normalize_molecule_orientation(
            data.molecule_orientation if data.molecule_orientation is not None else seq.molecule_orientation,
            values.get("molecule_strandedness", seq.molecule_strandedness),
        )
    if "features" in provided_fields or sequence_changed or type_changed:
        values["features"] = normalize_feature_payloads(
            (data.features or []) if "features" in provided_fields else seq.features, len(next_sequence),
        )
    if "primers" in provided_fields or sequence_changed or type_changed or topology_changed:
        values["primers"] = normalize_primer_payloads(
            (data.primers or []) if "primers" in provided_fields else seq.primers,
            len(next_sequence), next_is_circular,
            sequence=next_sequence if sequence_changed or type_changed or topology_changed else None,
        )
    if "analysis_tracks" in provided_fields:
        values["analysis_tracks"] = normalize_analysis_tracks(data.analysis_tracks, len(next_sequence))
    elif sequence_changed:
        values["analysis_tracks"] = []
    changed = False
    for field, value in values.items():
        if getattr(seq, field) != value:
            setattr(seq, field, value)
            changed = True

    if changed:
        seq.version = (seq.version or 1) + 1
        seq.updated_at = datetime.utcnow()
        await record_sequence_revision(
            session,
            seq,
            change_kind="update",
            provenance={"source": "api", "endpoint": "PUT /api/sequences/{sequence_id}"},
        )

    await session.commit()
    await session.refresh(seq)
    current_rev_id = await _latest_revision_id(session, seq.id)
    
    response = serialize_sequence(seq, current_revision_id=current_rev_id)
    response.operation_params = await resolve_sequence_operation_params(session, seq.operation_params)
    return response


@router.delete("/{sequence_id}")
async def delete_sequence(
    sequence_id: str,
    session: AsyncSession = Depends(get_molbio_session)
):
    """Delete a sequence after resolving all restricting projection references."""
    await begin_immediate_molbio_write(session)
    result = await session.execute(
        select(NucleotideSequence).where(NucleotideSequence.id == sequence_id)
    )
    seq = result.scalar_one_or_none()

    if not seq:
        raise HTTPException(status_code=404, detail="Sequence not found")

    child = (
        await session.execute(
            select(NucleotideSequence.id)
            .where(NucleotideSequence.parent_id == sequence_id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if child is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Sequence has derived child '{child}' and cannot be deleted",
        )

    dependent_primers = (
        await session.execute(select(Primer).where(Primer.target_sequence_id == sequence_id))
    ).scalars().all()
    active_primers = [primer.id for primer in dependent_primers if primer.deleted_at is None]
    if active_primers:
        raise HTTPException(
            status_code=409,
            detail=f"Sequence is targeted by active primers: {active_primers}",
        )
    for primer in dependent_primers:
        primer.target_sequence_id = None
        primer.binding_start = None
        primer.binding_end = None
        primer.updated_at = datetime.utcnow()
        await record_primer_revision(
            session,
            primer,
            change_kind="target_detach",
            provenance={
                "source": "api",
                "endpoint": "DELETE /api/sequences/{sequence_id}",
                "deleted_target_sequence_id": sequence_id,
            },
        )

    await record_sequence_deletion(
        session,
        seq,
        provenance={"source": "api", "endpoint": "DELETE /api/sequences/{sequence_id}"},
    )
    await session.delete(seq)
    await session.commit()

    return {"status": "deleted", "id": sequence_id}


@router.post("/{sequence_id}/features", response_model=NucleotideSequenceResponse)
async def add_feature(
    sequence_id: str,
    feature: FeatureSchema,
    session: AsyncSession = Depends(get_molbio_session)
):
    """Add a feature to a sequence."""
    await begin_immediate_molbio_write(session)
    result = await session.execute(
        select(NucleotideSequence).where(NucleotideSequence.id == sequence_id)
    )
    seq = result.scalar_one_or_none()
    
    if not seq:
        raise HTTPException(status_code=404, detail="Sequence not found")
    
    # Initialize features if None
    if seq.features is None:
        seq.features = []
    
    # Add the new feature
    features = list(seq.features)
    features.append(feature)
    seq.features = normalize_feature_payloads(features, seq.length)
    seq.version = (seq.version or 1) + 1
    seq.updated_at = datetime.utcnow()
    await record_sequence_revision(
        session,
        seq,
        change_kind="feature_add",
        provenance={"source": "api", "feature_id": feature.id},
    )

    await session.commit()
    await session.refresh(seq)
    current_rev_id = await _latest_revision_id(session, seq.id)
    
    response = serialize_sequence(seq, current_revision_id=current_rev_id)
    response.operation_params = await resolve_sequence_operation_params(session, seq.operation_params)
    return response


@router.delete("/{sequence_id}/features/{feature_id}")
async def delete_feature(
    sequence_id: str,
    feature_id: str,
    session: AsyncSession = Depends(get_molbio_session)
):
    """Delete a feature from a sequence."""
    await begin_immediate_molbio_write(session)
    result = await session.execute(
        select(NucleotideSequence).where(NucleotideSequence.id == sequence_id)
    )
    seq = result.scalar_one_or_none()
    
    if not seq:
        raise HTTPException(status_code=404, detail="Sequence not found")
    
    if seq.features:
        previous_count = len(seq.features)
        seq.features = [f for f in seq.features if f.get("id") != feature_id]
        if len(seq.features) != previous_count:
            seq.version = (seq.version or 1) + 1
            seq.updated_at = datetime.utcnow()
            await record_sequence_revision(
                session,
                seq,
                change_kind="feature_delete",
                provenance={"source": "api", "feature_id": feature_id},
            )
            await session.commit()
    
    return {"status": "deleted", "feature_id": feature_id}
