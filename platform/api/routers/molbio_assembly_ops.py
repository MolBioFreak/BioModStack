"""Molecular biology assembly (ligation, Gibson, DNAWeaver, Golden Gate) and legacy mutagenesis routes."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Literal, Optional
import hashlib
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_serializer, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from molbio_database import get_molbio_session
from molbio_models import (
    MolecularDocument,
    MolecularOperation,
    MolecularRevision,
    NucleotideSequence,
)
from routers.molbio_ops_shared import (
    MolbioOperationResponse,
    NucleotideSequenceResponse,
    SavedSequenceMetadata,
    create_child_sequence,
    ops_attr,
    resolve_sequence,
)
from services.assembly.common import (
    fragment_provenance_payload,
    orient_fragment,
    reverse_complement_end,
)
from services.assembly.dnaweaver_gibson import DnaWeaverGibsonPlan, plan_vendor_gibson
from services.assembly.gibson import simulate_gibson
from services.assembly.golden_gate import (
    GoldenGateAnalysisLimitError,
    GoldenGateCatalogDigestMismatchError,
    GoldenGateCatalogNotFoundError,
    GoldenGateInvalidDNAError,
    golden_gate_options as catalog_golden_gate_options,
    resolve_golden_gate_enzyme,
    simulate_golden_gate,
)
from services.assembly.junction_sites import observe_junction_sites
from services.assembly.ligation import simulate_ligation
from services.assembly.ligation_schemas import (
    AssemblyFragmentEndSchema,
    AssemblyFragmentSchema,
    LigationAssemblyRequest,
)
from services.assembly.physical_ends import (
    with_unphosphorylated_blunt_ends,
    write_physical_ends,
)
from services.assembly.product_content import (
    FragmentSource,
    inline_original_length,
    map_product_features,
    slice_coordinates,
)
from services.assembly.pydna_gibson import design_gibson
from services.assembly.strandedness import assembled_strandedness
from services.assembly.types import (
    AssemblyError,
    AssemblyFragment,
    AssemblyJunction,
    AssemblyProduct,
    FragmentEnd,
    GibsonDesignResult,
    JunctionSpec,
)
from services.molbio_ops import apply_mutations, reverse_complement
from services.molbio_persistence import (
    add_operation_edges,
    begin_immediate_molbio_write,
    canonical_request_fingerprint,
    create_operation,
    current_molecular_revision,
    record_generated_sequence,
    resolve_sequence_operation_params,
)
from services.molbio_primers import (
    SequenceInput,
    clean_inline_sequence,
    normalize_sequence_type,
)
from services.nucleotide_validation import canonicalize_nucleotide_sequence

router = APIRouter(prefix="/api/molbio", tags=["molbio"])


class MutationSchema(BaseModel):
    pos: int
    to: str
    from_base: Optional[str] = Field(default=None, alias="from")

    model_config = ConfigDict(populate_by_name=True)


class MutagenesisRequest(SequenceInput):
    mutations: List[MutationSchema]
    save: bool = True
    new_name: Optional[str] = None


class AssemblyFragmentResponse(BaseModel):
    id: str
    name: str
    orientation: str
    role: Optional[str] = None
    source_sequence_id: Optional[str] = None
    source_name: Optional[str] = None
    source_revision: Optional[int] = None
    source_start: Optional[int] = None
    source_end: Optional[int] = None
    source_wraps_origin: bool = False
    left_end: Optional[AssemblyFragmentEndSchema] = None
    right_end: Optional[AssemblyFragmentEndSchema] = None
    metadata: Optional[dict[str, Any]] = None


class AssemblyJunctionResponse(BaseModel):
    left_fragment_id: str
    right_fragment_id: str
    left_fragment_name: str
    right_fragment_name: str
    mode: str
    left_end_type: Optional[str] = None
    right_end_type: Optional[str] = None
    overhang_sequence: Optional[str] = None
    overlap_sequence: Optional[str] = None
    overlap_length: int = 0
    junction_sequence: str
    validation: str = "validated"
    notes: List[str] = Field(default_factory=list)
    overlap_tm: Optional[float] = None
    overlap_tm_2_4: Optional[float] = None
    overlap_tm_model: Optional[str] = None
    overlap_gc: Optional[float] = None
    distribution: Optional[Literal["split", "left", "right", "homology"]] = None
    sealed: Literal["both", "one_strand", "none", "unknown"] = "unknown"

    @model_serializer(mode="wrap")
    def _omit_unknown_sealed(self, handler):
        data = handler(self)
        if isinstance(data, dict):
            if data.get("sealed") == "unknown":
                data.pop("sealed")
            for key in ("overlap_gc", "distribution"):
                if data.get(key) is None:
                    data.pop(key, None)
        return data


class GoldenGateCatalogAuthorityResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enzyme_id: str
    catalog_id: str
    catalog_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class AssemblyProductResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sequence: str
    circular: bool
    length: int
    mode: str
    fragments: List[AssemblyFragmentResponse]
    junctions: List[AssemblyJunctionResponse]
    warnings: List[str] = Field(default_factory=list)
    validation_notes: List[str] = Field(default_factory=list)
    golden_gate_authority: Optional[GoldenGateCatalogAuthorityResponse] = None

    @model_validator(mode="after")
    def validate_golden_gate_authority(self) -> "AssemblyProductResponse":
        if self.mode == "golden_gate" and self.golden_gate_authority is None:
            raise ValueError("Golden Gate products require catalog authority")
        if self.mode != "golden_gate" and self.golden_gate_authority is not None:
            raise ValueError("non-Golden-Gate products cannot carry Golden Gate authority")
        return self


class AssemblyOperationResponse(BaseModel):
    product: AssemblyProductResponse
    saved_sequence: NucleotideSequenceResponse | SavedSequenceMetadata | None = None
    message: str
    junction_sites: Optional[List[Dict[str, Any]]] = None  # information only; omitted when not requested

    @model_serializer(mode="wrap")
    def _omit_absent_junction_sites(self, handler):
        data = handler(self)
        if isinstance(data, dict) and data.get("junction_sites") is None:
            data.pop("junction_sites", None)
        return data


class GibsonAssemblyRequest(BaseModel):
    fragments: List[AssemblyFragmentSchema]
    circular: bool = True
    minimum_overlap: int = 20
    preferred_overlap: Optional[int] = 28
    maximum_overlap: Optional[int] = 80
    new_name: Optional[str] = None
    save_description: Optional[str] = None


def _requested_preferred_overlap(request: "GibsonAssemblyRequest") -> Optional[int]:
    """Preferred overlap for the warning: follows the caller's own overlap choice.

    When the caller set minimum_overlap but left preferred_overlap unset, the
    default 28 nt must not warn about overlaps at or above what they asked for.
    """
    if "preferred_overlap" not in request.model_fields_set and "minimum_overlap" in request.model_fields_set:
        return request.minimum_overlap
    return request.preferred_overlap


class DnaWeaverPlanRequest(BaseModel):
    target_sequence: str = Field(min_length=1, max_length=2_000_000)
    target_sequence_id: Optional[str] = None
    circular: bool = True
    min_fragment_length: int = Field(default=500, ge=60, le=100_000)
    max_fragment_length: int = Field(default=1500, ge=101, le=200_000)
    overlap_length: int = Field(default=30, ge=15, le=80)
    vendor_name: str = Field(
        default="Configured commercial DNA vendor", min_length=1, max_length=200
    )
    price_per_bp: float = Field(default=0.08, ge=0.0, le=1000.0, allow_inf_nan=False)
    lead_time_days: float = Field(default=10.0, ge=0.0, le=3650.0, allow_inf_nan=False)


class DnaWeaverPlanSaveRequest(DnaWeaverPlanRequest):
    computation_id: Optional[str] = None
    selected_plan_checksum: str = Field(min_length=64, max_length=64)
    new_name: Optional[str] = None
    save_description: Optional[str] = None


class DnaWeaverQualityCheckResponse(BaseModel):
    check_id: str
    status: str
    detail: str

    model_config = ConfigDict(extra="allow")


class DnaWeaverPlanResponse(BaseModel):
    computation_id: Optional[str] = None
    planner_engine: str
    planner_version: str
    validator_engine: str
    validator_version: str
    vendor_name: str
    estimated_price: Optional[float]
    estimated_lead_time_days: Optional[float]
    ordered_fragments: List[AssemblyFragmentSchema]
    quote: dict[str, Any]
    pydna_exact_candidate_count: int
    selected_product: AssemblyProductResponse
    target_checksum: str
    plan_checksum: str
    planning_parameters: dict[str, Any]
    manufacturability_profile: str
    quality_checks: List[DnaWeaverQualityCheckResponse]
    order_ready: bool
    warnings: List[str] = Field(default_factory=list)
    validation_notes: List[str] = Field(default_factory=list)
    saved_sequence: Optional[NucleotideSequenceResponse] = None
    message: str


class GibsonDesignFragmentSchema(AssemblyFragmentSchema):
    preparation: Literal["pcr", "ready_linear"] = "pcr"


class GibsonJunctionChoice(BaseModel):
    """One join the user shapes by hand; anything left null is automatic."""

    model_config = ConfigDict(extra="forbid")

    after_fragment_id: str = Field(min_length=1, max_length=200)
    overlap: Optional[int] = Field(default=None, ge=15, le=80)
    distribution: Optional[Literal["split", "left", "right"]] = None


class GibsonDesignRequest(BaseModel):
    computation_id: Optional[str] = None
    fragments: List[GibsonDesignFragmentSchema]
    circular: bool = True
    overlap: int = Field(default=30, ge=15, le=80)
    target_tm: float = Field(default=60.0, ge=45.0, le=72.0, allow_inf_nan=False)
    min_anneal: int = Field(default=13, ge=10, le=30)
    junctions: Optional[List[GibsonJunctionChoice]] = Field(default=None, max_length=50)
    selected_candidate_checksum: Optional[str] = None
    new_name: Optional[str] = None
    save_description: Optional[str] = None


class GibsonPrimerResponse(BaseModel):
    id: str
    fragment_id: str
    fragment_name: str
    direction: Literal["forward", "reverse"]
    full_sequence: str
    annealing_sequence: str
    tail_sequence: str
    tm: float
    warnings: List[str] = Field(default_factory=list)
    tm_model: str = ""
    tm_assumptions: dict[str, Any] = Field(default_factory=dict)
    template_site: Optional[dict[str, int]] = None
    product_site: Optional[dict[str, int]] = None


class GibsonDesignedFragmentResponse(BaseModel):
    id: str
    name: str
    preparation: Literal["pcr", "ready_linear"]
    sequence: str
    checksum: str
    primer_ids: List[str] = Field(default_factory=list)


class GibsonCandidateResponse(BaseModel):
    checksum: str
    product: AssemblyProductResponse
    exact_match: bool


class GibsonDesignResponse(BaseModel):
    computation_id: Optional[str] = None
    engine: str
    engine_version: str
    circular: bool
    overlap: int
    target_tm: float
    min_anneal: int
    primers: List[GibsonPrimerResponse]
    designed_fragments: List[GibsonDesignedFragmentResponse]
    candidates: List[GibsonCandidateResponse]
    selected_candidate_checksum: str
    selected_product: AssemblyProductResponse
    warnings: List[str] = Field(default_factory=list)
    source_provenance: List[dict[str, Any]] = Field(default_factory=list)
    saved_sequence: NucleotideSequenceResponse | SavedSequenceMetadata | None = None
    message: str


class GoldenGateAssemblyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    fragments: List[AssemblyFragmentSchema]
    circular: bool = True
    enzyme_id: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}$",
    )
    catalog_id: str = Field(min_length=1, max_length=128)
    expected_catalog_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    new_name: Optional[str] = None
    save_description: Optional[str] = None


def build_assembly_fragment(fragment: AssemblyFragmentSchema) -> AssemblyFragment:
    return AssemblyFragment(
        id=fragment.id,
        name=fragment.name,
        sequence=fragment.sequence,
        orientation=fragment.orientation,  # type: ignore[arg-type]
        circular=fragment.circular,
        role=fragment.role,
        source_sequence_id=fragment.source_sequence_id,
        source_name=fragment.source_name,
        source_revision=fragment.source_revision,
        source_start=fragment.source_start,
        source_end=fragment.source_end,
        source_wraps_origin=fragment.source_wraps_origin,
        left_end=None
        if fragment.left_end is None
        else FragmentEnd(
            type=fragment.left_end.type,  # type: ignore[arg-type]
            overhang=fragment.left_end.overhang,
            label=fragment.left_end.label,
            protruding_strand=fragment.left_end.protruding_strand,
            five_prime_phosphate=fragment.left_end.five_prime_phosphate,
        ),
        right_end=None
        if fragment.right_end is None
        else FragmentEnd(
            type=fragment.right_end.type,  # type: ignore[arg-type]
            overhang=fragment.right_end.overhang,
            label=fragment.right_end.label,
            protruding_strand=fragment.right_end.protruding_strand,
            five_prime_phosphate=fragment.right_end.five_prime_phosphate,
        ),
        metadata=fragment.metadata or {},
        features=fragment.features,
    )


def assembly_junction_to_response(
    junction: AssemblyJunction,
) -> AssemblyJunctionResponse:
    return AssemblyJunctionResponse(
        left_fragment_id=junction.left_fragment_id,
        right_fragment_id=junction.right_fragment_id,
        left_fragment_name=junction.left_fragment_name,
        right_fragment_name=junction.right_fragment_name,
        mode=junction.mode,
        left_end_type=junction.left_end_type,
        right_end_type=junction.right_end_type,
        overhang_sequence=junction.overhang_sequence,
        overlap_sequence=junction.overlap_sequence,
        overlap_length=junction.overlap_length,
        junction_sequence=junction.junction_sequence,
        validation=junction.validation,
        notes=junction.notes,
        overlap_tm=junction.overlap_tm,
        overlap_tm_2_4=junction.overlap_tm_2_4,
        overlap_tm_model=junction.overlap_tm_model,
        overlap_gc=junction.overlap_gc,
        distribution=junction.distribution,
        sealed=junction.sealed,
    )


def assembly_product_to_response(product: "AssemblyProduct") -> AssemblyProductResponse:
    return AssemblyProductResponse(
        sequence=product.sequence,
        circular=product.circular,
        length=len(product.sequence),
        mode=product.mode,
        fragments=[
            AssemblyFragmentResponse(
                id=fragment.id,
                name=fragment.name,
                orientation=fragment.orientation,
                role=fragment.role,
                source_sequence_id=fragment.source_sequence_id,
                source_name=fragment.source_name,
                source_revision=fragment.source_revision,
                source_start=fragment.source_start,
                source_end=fragment.source_end,
                source_wraps_origin=fragment.source_wraps_origin,
                left_end=None
                if fragment.left_end is None
                else AssemblyFragmentEndSchema(
                    type=fragment.left_end.type,
                    overhang=fragment.left_end.overhang,
                    label=fragment.left_end.label,
                    protruding_strand=fragment.left_end.protruding_strand,
                    five_prime_phosphate=fragment.left_end.five_prime_phosphate,
                ),
                right_end=None
                if fragment.right_end is None
                else AssemblyFragmentEndSchema(
                    type=fragment.right_end.type,
                    overhang=fragment.right_end.overhang,
                    label=fragment.right_end.label,
                    protruding_strand=fragment.right_end.protruding_strand,
                    five_prime_phosphate=fragment.right_end.five_prime_phosphate,
                ),
                metadata=fragment.metadata or None,
            )
            for fragment in product.fragments
        ],
        junctions=[
            assembly_junction_to_response(junction) for junction in product.junctions
        ],
        warnings=product.warnings,
        validation_notes=product.validation_notes,
        golden_gate_authority=(
            None
            if product.golden_gate_authority is None
            else GoldenGateCatalogAuthorityResponse(
                enzyme_id=product.golden_gate_authority.enzyme_id,
                catalog_id=product.golden_gate_authority.catalog_id,
                catalog_sha256=product.golden_gate_authority.catalog_sha256,
            )
        ),
    )


def gibson_design_to_response(
    result: GibsonDesignResult,
    *,
    saved_sequence: NucleotideSequence | NucleotideSequenceResponse | SavedSequenceMetadata | None = None,
    message: str = "Designed Gibson assembly",
) -> GibsonDesignResponse:
    if not result.selected_candidate_checksum:
        raise AssemblyError("Gibson design did not select an exact candidate")
    selected = next(
        (
            candidate
            for candidate in result.candidates
            if candidate.checksum == result.selected_candidate_checksum
        ),
        None,
    )
    if selected is None:
        raise AssemblyError(
            "Selected Gibson candidate is missing from the design result"
        )
    return GibsonDesignResponse(
        engine=result.engine,
        engine_version=result.engine_version,
        circular=result.circular,
        overlap=result.overlap,
        target_tm=result.target_tm,
        min_anneal=result.min_anneal,
        primers=[
            GibsonPrimerResponse(
                id=primer.id,
                fragment_id=primer.fragment_id,
                fragment_name=primer.fragment_name,
                direction=primer.direction,
                full_sequence=primer.full_sequence,
                annealing_sequence=primer.annealing_sequence,
                tail_sequence=primer.tail_sequence,
                tm=primer.tm,
                warnings=primer.warnings,
                tm_model=primer.tm_model,
                tm_assumptions=primer.tm_assumptions,
                template_site=primer.template_site,
                product_site=primer.product_site,
            )
            for primer in result.primers
        ],
        designed_fragments=[
            GibsonDesignedFragmentResponse(
                id=fragment.id,
                name=fragment.name,
                preparation=fragment.preparation,
                sequence=fragment.sequence,
                checksum=fragment.checksum,
                primer_ids=fragment.primer_ids,
            )
            for fragment in result.designed_fragments
        ],
        candidates=[
            GibsonCandidateResponse(
                checksum=candidate.checksum,
                product=ops_attr("assembly_product_to_response", assembly_product_to_response)(candidate.product),
                exact_match=candidate.exact_match,
            )
            for candidate in result.candidates
        ],
        selected_candidate_checksum=result.selected_candidate_checksum,
        selected_product=ops_attr("assembly_product_to_response", assembly_product_to_response)(selected.product),
        warnings=result.warnings,
        source_provenance=result.source_provenance,
        saved_sequence=saved_sequence,
        message=message,
    )


async def _assembly_source_revision(session: AsyncSession, sequence_id: str, revision_number: int | None):
    if revision_number is None:
        revision = await current_molecular_revision(session, sequence_id)
    else:
        revision = (await session.execute(select(MolecularRevision).where(
            MolecularRevision.document_id == sequence_id,
            MolecularRevision.revision_number == revision_number,
        ))).scalar_one_or_none()
    if revision is None:
        raise HTTPException(status_code=409, detail="Assembly source immutable revision is unavailable")
    snapshot = revision.snapshot if isinstance(revision.snapshot, dict) else {}
    sequence = snapshot.get("sequence")
    if not isinstance(sequence, str) or ops_attr("hashlib", hashlib).sha256(sequence.encode("utf-8")).hexdigest() != revision.content_sha256:
        raise HTTPException(status_code=409, detail="Assembly source immutable sequence is invalid")
    return revision, SimpleNamespace(
        sequence=sequence, length=len(sequence), name=snapshot.get("name", ""),
        is_circular=bool(snapshot.get("is_circular")), sequence_type=snapshot.get("sequence_type") or "dna",
        features=snapshot.get("features") or [],
        molecule_strandedness=snapshot.get("molecule_strandedness"),
    )


def _assembly_product_provenance(product: "AssemblyProduct") -> dict[str, Any]:
    """A linear product keeps its non-blunt external ends for the next operation."""
    provenance: dict[str, Any] = {"source": "api", "validated": True}
    if product.circular or not product.fragments:
        return provenance
    left, right = product.fragments[0].left_end, product.fragments[-1].right_end
    if any(end is not None and (end.type != "blunt" or end.five_prime_phosphate != "unknown") for end in (left, right)):
        provenance = write_physical_ends(provenance, left, right, "assembly_product")
    return provenance


async def persist_assembly_product(
    session: AsyncSession,
    *,
    product: "AssemblyProduct",
    name: Optional[str],
    save_description: Optional[str],
    extra_operation_params: Optional[dict[str, Any]] = None,
    product_primers: Optional[list[dict[str, Any]]] = None,
    features_override: Optional[list[dict[str, Any]]] = None,
):
    await begin_immediate_molbio_write(session)
    source_ids = [
        fragment.source_sequence_id
        for fragment in product.fragments
        if fragment.source_sequence_id
    ]
    distinct_source_ids = sorted(set(source_ids))
    # A retained child (digest fragment, intermediate, earlier product) has an
    # immutable revision but no shelf row; its revision is the source authority.
    source_rows: dict[str, NucleotideSequence] = {}
    for source_id in distinct_source_ids:
        source = await session.get(NucleotideSequence, source_id)
        if source is not None:
            source_rows[source_id] = source

    parent: Optional[NucleotideSequence] = (
        source_rows.get(distinct_source_ids[0]) if len(distinct_source_ids) == 1 else None
    )

    input_revisions = []
    inline_inputs = []
    # Transaction-local immutable source authority, never a cross-request cache.
    resolved_sources = {}
    source_keys = {(f.source_sequence_id, f.source_revision) for f in product.fragments if f.source_sequence_id}
    # Resolve heads first so an explicit reference to the same revision reuses it,
    # regardless of part order. Historical revisions remain distinct.
    for source_key in sorted(source_keys, key=lambda key: (key[0], key[1] is not None, key[1] or 0)):
        if source_key not in resolved_sources:
            resolved = await ops_attr("_assembly_source_revision", _assembly_source_revision)(session, *source_key)
            resolved_sources[source_key] = resolved
            resolved_sources[(source_key[0], resolved[0].revision_number)] = resolved
    content_sources: list[Optional[FragmentSource]] = []
    for fragment in product.fragments:
        fragment_snapshot = {
            "fragment": {
                "id": fragment.id,
                "name": fragment.name,
                "role": fragment.role,
                "orientation": fragment.orientation,
                "sequence_sha256": ops_attr("hashlib", hashlib).sha256(
                    fragment.sequence.encode("utf-8")
                ).hexdigest(),
                "sequence_length": len(fragment.sequence),
                "source_sequence_id": fragment.source_sequence_id,
                "source_start": fragment.source_start,
                "source_end": fragment.source_end,
                "source_wraps_origin": fragment.source_wraps_origin,
                "metadata": fragment.metadata or {},
            }
        }
        if fragment.source_sequence_id:
            source_key = (fragment.source_sequence_id, fragment.source_revision)
            source_revision, source = resolved_sources[source_key]
            start = fragment.source_start
            end = fragment.source_end
            if (start is None) != (end is None):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Assembly fragment '{fragment.name}' must provide both source_start "
                        "and source_end"
                    ),
                )
            if start is None and end is None:
                if fragment.source_wraps_origin:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Assembly fragment '{fragment.name}' claims a wrapped full-source slice",
                    )
                expected_sequence = source.sequence
            elif fragment.source_wraps_origin:
                assert start is not None and end is not None
                if (
                    not source.is_circular
                    or start < 0
                    or end < 0
                    or start >= source.length
                    or end >= source.length
                    or start < end
                ):
                    raise HTTPException(
                        status_code=409,
                        detail=f"Assembly fragment '{fragment.name}' has invalid wrapped source geometry",
                    )
                expected_sequence = source.sequence[start:] + source.sequence[:end]
            else:
                assert start is not None and end is not None
                if start < 0 or end > source.length or start >= end:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Assembly fragment '{fragment.name}' has invalid linear source geometry",
                    )
                expected_sequence = source.sequence[start:end]

            if fragment.orientation == "reverse" and any(
                end and end.protruding_strand for end in (fragment.left_end, fragment.right_end)
            ):
                expected_sequence = orient_fragment(AssemblyFragment(
                    id=fragment.id, name=fragment.name, sequence=expected_sequence,
                    orientation="reverse",
                    left_end=reverse_complement_end(fragment.right_end),
                    right_end=reverse_complement_end(fragment.left_end),
                )).sequence
            elif fragment.orientation == "reverse":
                expected_sequence = reverse_complement(expected_sequence, source.sequence_type or "dna")
            if fragment.sequence != expected_sequence:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Assembly fragment '{fragment.name}' does not match the attested source slice"
                    ),
                )
            # Display labels can change independently of the selected DNA.
            fragment.source_name = source.name
            fragment.source_revision = source_revision.revision_number
            fragment_snapshot["fragment"].update(
                {
                    "source_revision": source_revision.revision_number,
                    "source_revision_id": source_revision.id,
                    "source_revision_sha256": source_revision.content_sha256,
                }
            )
            input_revisions.append((source_revision, "fragment", fragment_snapshot))
            content_sources.append(FragmentSource(
                stored=getattr(source, "features", None), sequence=source.sequence,
                topology="circular" if source.is_circular else "linear",
                coords=slice_coordinates(source.length, start, end, fragment.source_wraps_origin),
            ))
        else:
            content_sources.append(FragmentSource(
                stored=fragment.features, sequence="N" * inline_original_length(fragment),
                topology="linear", coords=list(range(inline_original_length(fragment))),
            ) if fragment.features else None)
            inline_fragment = NucleotideSequence(
                id=str(uuid.uuid4()),
                name=fragment.name,
                description=None,
                sequence=fragment.sequence,
                sequence_type="dna",
                is_circular=False,
                length=len(fragment.sequence),
                features=[],
                primers=[],
                organism=None,
                accession=None,
                source_file=None,
                gc_content=round(
                    (
                        (fragment.sequence.count("G") + fragment.sequence.count("C"))
                        / max(len(fragment.sequence), 1)
                    )
                    * 100,
                    2,
                ),
                parent_id=None,
                operation=None,
                operation_params=None,
                version=1,
            )
            inline_inputs.append((inline_fragment, "fragment", fragment_snapshot))

    operation_params = {
        "mode": product.mode,
        "fragments": fragment_provenance_payload(product.fragments),
        "junctions": [
            junction.model_dump()
            for junction in [
                assembly_junction_to_response(item) for item in product.junctions
            ]
        ],
        "warnings": product.warnings,
        "validation_notes": product.validation_notes,
        "topology": "circular" if product.circular else "linear",
    }
    if extra_operation_params:
        operation_params.update(extra_operation_params)

    sequence_name = (
        name or ""
    ).strip() or f"{product.mode.replace('_', ' ').title()} product"
    product_features = (
        list(features_override) if features_override is not None
        else map_product_features(product, content_sources)
    )
    if parent is not None:
        sequence_row = create_child_sequence(
            parent=parent,
            sequence=product.sequence,
            name=sequence_name,
            circular=product.circular,
            operation=product.mode,
            operation_params=operation_params,
            features=product_features,
        )
        if save_description is not None:
            sequence_row.description = save_description
    else:
        sequence_row = NucleotideSequence(
            id=str(uuid.uuid4()),
            name=sequence_name,
            description=save_description,
            sequence=product.sequence,
            sequence_type="dna",
            is_circular=product.circular,
            length=len(product.sequence),
            features=product_features,
            primers=[],
            organism=None,
            accession=None,
            source_file=None,
            gc_content=round(
                (
                    (product.sequence.count("G") + product.sequence.count("C"))
                    / max(len(product.sequence), 1)
                )
                * 100,
                2,
            ),
            parent_id=None,
            operation=product.mode,
            operation_params=operation_params,
            version=1,
        )

    sequence_row.molecule_strandedness = assembled_strandedness(
        (resolved[1].molecule_strandedness for resolved in {id(v): v for v in resolved_sources.values()}.values())
    )
    sequence_row.primers = product_primers or []

    await record_generated_sequence(
        session,
        sequence_row,
        parent=parent,
        operation_kind=product.mode,
        implementation="services.assembly",
        parameters=operation_params,
        warnings=list(product.warnings),
        provenance=_assembly_product_provenance(product),
        input_revisions=input_revisions,
        inline_inputs=inline_inputs,
    )
    await session.commit()
    await session.refresh(sequence_row)
    return sequence_row


def _observed_junction_sites(product, request: LigationAssemblyRequest):
    if not request.observe_enzymes:
        return None
    try:
        return observe_junction_sites(product, request.observe_enzymes)
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/assembly/ligation/simulate", response_model=AssemblyOperationResponse)
async def simulate_ligation_assembly(request: LigationAssemblyRequest):
    try:
        product = await run_in_threadpool(simulate_ligation,
            [build_assembly_fragment(fragment) for fragment in request.fragments],
            circular=request.circular,
        )
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return ops_attr("AssemblyOperationResponse", AssemblyOperationResponse)(
        product=ops_attr("assembly_product_to_response", assembly_product_to_response)(product),
        message=f"Validated ligation across {len(product.fragments)} fragments",
        junction_sites=_observed_junction_sites(product, request),
    )


@router.post("/assembly/ligation/save", response_model=AssemblyOperationResponse)
async def save_ligation_assembly(
    request: LigationAssemblyRequest,
    session: AsyncSession = Depends(get_molbio_session),
    response_view: Literal["full", "compact"] = "full",
):
    try:
        product = await run_in_threadpool(simulate_ligation,
            [build_assembly_fragment(fragment) for fragment in request.fragments],
            circular=request.circular,
        )
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    saved = await ops_attr("persist_assembly_product", persist_assembly_product)(
        session,
        product=product,
        name=request.new_name,
        save_description=request.save_description,
        extra_operation_params={"assembly_request": request.model_dump(mode="json")},
    )
    return ops_attr("AssemblyOperationResponse", AssemblyOperationResponse)(
        product=ops_attr("assembly_product_to_response", assembly_product_to_response)(product),
        saved_sequence=(SavedSequenceMetadata.model_validate(saved) if response_view == "compact" else saved),
        message=f"Saved ligation product '{saved.name}'",
        junction_sites=_observed_junction_sites(product, request),
    )


@router.post("/mutagenesis", response_model=MolbioOperationResponse)
async def mutagenesis(
    request: MutagenesisRequest, session: AsyncSession = Depends(get_molbio_session)
):
    parent = await resolve_sequence(request, session)
    sequence_type = normalize_sequence_type(parent.sequence_type, parent.sequence)
    mutations: list[dict[str, Any]] = []
    for mutation in request.mutations:
        try:
            to_residue = canonicalize_nucleotide_sequence(
                mutation.to,
                sequence_type,
                allow_empty=False,
            )
            from_residue = (
                canonicalize_nucleotide_sequence(
                    mutation.from_base,
                    sequence_type,
                    allow_empty=False,
                )
                if mutation.from_base is not None
                else None
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if len(to_residue) != 1 or (
            from_residue is not None and len(from_residue) != 1
        ):
            raise HTTPException(
                status_code=400,
                detail="Mutations require exactly one source and one replacement residue",
            )
        mutations.append({"pos": mutation.pos, "from": from_residue, "to": to_residue})
    try:
        mutated = apply_mutations(parent.sequence, mutations)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not request.save:
        return MolbioOperationResponse(message="Mutagenesis complete")

    new_name = request.new_name or f"{parent.name}_mut"
    seq_obj = create_child_sequence(
        parent=parent if request.sequence_id else None,
        sequence=mutated,
        name=new_name,
        circular=parent.is_circular,
        operation="mutagenesis",
        operation_params={"mutations": mutations},
    )
    await record_generated_sequence(
        session,
        seq_obj,
        parent=parent if request.sequence_id else None,
        operation_kind="mutagenesis",
        implementation="services.molbio_ops.apply_mutations",
        parameters={"mutations": mutations},
        provenance={"source": "api"},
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
    await session.commit()
    await session.refresh(seq_obj)
    return MolbioOperationResponse(sequence=seq_obj, message="Mutagenesis complete")


def _assembly_request_fingerprint(request: BaseModel) -> str:
    values = request.model_dump(mode="json", exclude={
        "computation_id", "selected_candidate_checksum", "selected_plan_checksum", "new_name", "save_description",
    })
    for fragment in values.get("fragments", []):
        fragment.pop("source_name", None)
        fragment.pop("name", None)
    if "junctions" in values:
        choices = [item for item in (values["junctions"] or []) if item.get("overlap") is not None or item.get("distribution") is not None]
        if choices:
            values["junctions"] = sorted(choices, key=lambda item: item["after_fragment_id"])
        else:
            del values["junctions"]
    return ops_attr("canonical_request_fingerprint", canonical_request_fingerprint)(values)


async def _retain_assembly_result(session: AsyncSession, kind: str, request: BaseModel, result, input_revision_ids=()) -> str:
    payload = TypeAdapter(type(result)).dump_python(result, mode="json")
    operation = await ops_attr("create_operation", create_operation)(
        session, operation_kind=kind, implementation={"gibson_design": "services.assembly.pydna_gibson.design_gibson", "dnaweaver_plan": "services.assembly.dnaweaver_gibson.plan_vendor_gibson"}[kind],
        parameters={"result": payload, "result_sha256": ops_attr("canonical_request_fingerprint", canonical_request_fingerprint)(payload)},
        request_fingerprint=_assembly_request_fingerprint(request),
        provenance={"input_revision_ids": list(input_revision_ids), "result_owner": "server_computation"},
    )
    inputs = [await session.get(MolecularRevision, revision_id) for revision_id in dict.fromkeys(input_revision_ids)]
    await add_operation_edges(session, operation, input_revisions=[
        (revision, "source", {"content_sha256": revision.content_sha256}) for revision in inputs if revision is not None
    ])
    computation_id = operation.id
    await session.commit()
    return computation_id


async def _load_assembly_result(session: AsyncSession, kind: str, request: GibsonDesignRequest | DnaWeaverPlanSaveRequest, result_type):
    fingerprint = _assembly_request_fingerprint(request)
    if request.computation_id:
        operation = await session.get(MolecularOperation, request.computation_id)
    else:
        # Older clients can identify an already computed result by its inputs.
        query = select(MolecularOperation).where(
            MolecularOperation.operation_kind == kind,
            MolecularOperation.request_fingerprint == fingerprint,
        )
        if isinstance(request, DnaWeaverPlanSaveRequest):
            query = query.where(MolecularOperation.parameters["result"]["plan_checksum"].as_string() == request.selected_plan_checksum)
        else:
            candidates = func.json_each(MolecularOperation.parameters, "$.result.candidates").table_valued("value")
            query = query.where(select(1).select_from(candidates).where(
                func.json_extract(candidates.c.value, "$.checksum") == request.selected_candidate_checksum
            ).exists())
        operation = (await session.execute(query.order_by(MolecularOperation.created_at.desc()).limit(1))).scalar_one_or_none()
    if operation is None:
        raise AssemblyError("No server-generated result matches these inputs and selected checksum; compute the design before saving")
    if operation.operation_kind != kind or operation.request_fingerprint != fingerprint:
        raise AssemblyError("The selected computation belongs to different inputs or settings")
    parameters = operation.parameters
    payload = parameters.get("result")
    if not isinstance(payload, dict) or ops_attr("canonical_request_fingerprint", canonical_request_fingerprint)(payload) != parameters.get("result_sha256"):
        raise AssemblyError("The saved scientific computation is invalid")
    result = TypeAdapter(result_type).validate_python(payload)
    computation_id = operation.id
    await session.rollback()
    return result, computation_id


def _execute_gibson_design(request: GibsonDesignRequest) -> GibsonDesignResult:
    return ops_attr("design_gibson", design_gibson)(
        [build_assembly_fragment(fragment) for fragment in request.fragments],
        preparations=[fragment.preparation for fragment in request.fragments],
        circular=request.circular,
        overlap=request.overlap,
        target_tm=request.target_tm,
        min_anneal=request.min_anneal,
        junctions=[
            JunctionSpec(item.after_fragment_id, item.overlap, item.distribution) for item in request.junctions
        ] if request.junctions else None,
    )


def _gibson_design_operation_params(
    result: GibsonDesignResult,
    candidate_checksum: str,
) -> dict[str, Any]:
    return {
        "engine": result.engine,
        "engine_version": result.engine_version,
        "candidate_checksum": candidate_checksum,
        "overlap": result.overlap,
        "target_tm": result.target_tm,
        "min_anneal": result.min_anneal,
        "source_fragments": result.source_provenance,
        "circular": result.circular,
        "primers": [
            {
                "id": primer.id,
                "fragment_id": primer.fragment_id,
                "fragment_name": primer.fragment_name,
                "direction": primer.direction,
                "full_sequence": primer.full_sequence,
                "annealing_sequence": primer.annealing_sequence,
                "tail_sequence": primer.tail_sequence,
                "tm": primer.tm,
                "warnings": primer.warnings,
                "tm_model": primer.tm_model,
                "tm_assumptions": primer.tm_assumptions,
                "template_site": primer.template_site,
                "product_site": primer.product_site,
            }
            for primer in result.primers
        ],
        "designed_fragments": [
            {
                "id": fragment.id,
                "name": fragment.name,
                "preparation": fragment.preparation,
                "sequence": fragment.sequence,
                "checksum": fragment.checksum,
                "primer_ids": fragment.primer_ids,
            }
            for fragment in result.designed_fragments
        ],
        "validator": {
            "engine": "services.assembly.gibson.simulate_gibson",
            "validation": "exact_sequence_and_topology",
        },
        "design_warnings": result.warnings,
    }


def _dnaweaver_plan_to_response(
    plan: DnaWeaverGibsonPlan,
    *,
    vendor_name: str,
    saved_sequence: NucleotideSequence | NucleotideSequenceResponse | None = None,
    message: str = "Planned vendor Gibson fragments and validated the exact product with pydna",
) -> DnaWeaverPlanResponse:
    return DnaWeaverPlanResponse(
        planner_engine=plan.engine,
        planner_version=plan.engine_version,
        validator_engine=plan.validator_engine,
        validator_version=plan.validator_version,
        vendor_name=vendor_name,
        estimated_price=plan.estimated_price,
        estimated_lead_time_days=plan.lead_time_days,
        ordered_fragments=[
            AssemblyFragmentSchema(
                id=fragment.id,
                name=fragment.name,
                sequence=fragment.sequence,
                sequence_sha256=hashlib.sha256(
                    fragment.sequence.encode("ascii")
                ).hexdigest(),
                orientation=fragment.orientation,
                circular=False,
                role=fragment.role,
                source_sequence_id=fragment.source_sequence_id,
                source_name=fragment.source_name,
                source_revision=fragment.source_revision,
                source_start=fragment.source_start,
                source_end=fragment.source_end,
                source_wraps_origin=fragment.source_wraps_origin,
                metadata=fragment.metadata,
            )
            for fragment in plan.product.fragments
        ],
        quote={
            "vendor_name": vendor_name,
            "estimated_price": plan.estimated_price,
            "estimated_lead_time_days": plan.lead_time_days,
            "source_intervals": plan.source_intervals,
            "currency": "unspecified",
            "assumption": "Configured per-base price/lead-time model; obtain a vendor quote before ordering",
        },
        pydna_exact_candidate_count=plan.pydna_exact_candidate_count,
        selected_product=ops_attr("assembly_product_to_response", assembly_product_to_response)(plan.product),
        target_checksum=plan.target_checksum,
        plan_checksum=plan.plan_checksum,
        planning_parameters=plan.planning_parameters,
        manufacturability_profile=plan.manufacturability_profile,
        quality_checks=[
            DnaWeaverQualityCheckResponse(**item) for item in plan.quality_checks
        ],
        order_ready=plan.order_ready,
        warnings=plan.warnings,
        validation_notes=plan.product.validation_notes,
        saved_sequence=(
            NucleotideSequenceResponse.model_validate(saved_sequence)
            if saved_sequence
            else None
        ),
        message=message,
    )


def _execute_dnaweaver_plan(
    request: DnaWeaverPlanRequest, target_sequence: str
) -> DnaWeaverGibsonPlan:
    return plan_vendor_gibson(
        target_sequence,
        circular=request.circular,
        min_fragment_length=request.min_fragment_length,
        max_fragment_length=request.max_fragment_length,
        overlap_length=request.overlap_length,
        vendor_name=request.vendor_name,
        price_per_bp=request.price_per_bp,
        lead_time_days=request.lead_time_days,
    )


async def _resolve_dnaweaver_target(
    request: DnaWeaverPlanRequest,
    session: AsyncSession,
) -> tuple[str, Optional[NucleotideSequence]]:
    if not request.target_sequence_id:
        return request.target_sequence, None
    source = await session.get(NucleotideSequence, request.target_sequence_id)
    if source is None:
        raise AssemblyError("The selected target sequence no longer exists")
    requested = "".join(request.target_sequence.split()).upper()
    if requested != source.sequence.upper() or request.circular != source.is_circular:
        raise AssemblyError(
            "The selected target changed after it was loaded; reload it before planning or saving"
        )
    return source.sequence, source


async def _dnaweaver_target_features(session: AsyncSession, request: DnaWeaverPlanRequest, sequence: str) -> list[dict[str, Any]]:
    """The planned product is the selected target itself, so its annotations carry over unchanged."""
    source = await session.get(NucleotideSequence, request.target_sequence_id) if request.target_sequence_id else None
    if source is None or source.sequence.upper() != sequence.upper():
        return []
    return [dict(feature) for feature in (source.features or []) if isinstance(feature, dict)]


def _dnaweaver_operation_params(
    plan: DnaWeaverGibsonPlan,
    request: DnaWeaverPlanSaveRequest,
) -> dict[str, Any]:
    return {
        "engine": plan.engine,
        "engine_version": plan.engine_version,
        "validator_engine": plan.validator_engine,
        "validator_version": plan.validator_version,
        "plan_checksum": plan.plan_checksum,
        "candidate_checksum": hashlib.sha256(
            plan.product.sequence.encode("ascii")
        ).hexdigest(),
        "target_checksum": plan.target_checksum,
        "target_sequence_id": request.target_sequence_id,
        "planning_parameters": plan.planning_parameters,
        "manufacturability_profile": plan.manufacturability_profile,
        "quality_checks": plan.quality_checks,
        "order_ready": plan.order_ready,
        "estimated_price": plan.estimated_price,
        "estimated_lead_time_days": plan.lead_time_days,
        "pydna_exact_candidate_count": plan.pydna_exact_candidate_count,
        "source_intervals": plan.source_intervals,
        "ordered_fragments": [
            {
                "id": fragment.id,
                "name": fragment.name,
                "sequence": fragment.sequence,
                "sequence_sha256": ops_attr("hashlib", hashlib).sha256(
                    fragment.sequence.encode("ascii")
                ).hexdigest(),
                "length": len(fragment.sequence),
                "source_core_start": fragment.metadata.get("source_core_start"),
                "source_core_end": fragment.metadata.get("source_core_end"),
                "terminal_overlap_length": fragment.metadata.get(
                    "terminal_overlap_length"
                ),
                "preparation": "ready_linear",
                "procurement": "vendor_purchase",
            }
            for fragment in plan.product.fragments
        ],
    }


@router.post("/assembly/gibson/dnaweaver/plan", response_model=DnaWeaverPlanResponse)
async def plan_dnaweaver_gibson_assembly(
    request: DnaWeaverPlanRequest,
    session: AsyncSession = Depends(get_molbio_session),
):
    try:
        target, source = await _resolve_dnaweaver_target(request, session)
        revision = await current_molecular_revision(session, source.id) if source is not None else None
        revision_ids = [revision.id] if revision is not None else []
        await session.rollback()
        plan = await run_in_threadpool(_execute_dnaweaver_plan, request, target)
        response = _dnaweaver_plan_to_response(plan, vendor_name=request.vendor_name)
        response.computation_id = await ops_attr("_retain_assembly_result", _retain_assembly_result)(session, "dnaweaver_plan", request, plan, revision_ids)
        return response
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/assembly/gibson/dnaweaver/save", response_model=DnaWeaverPlanResponse)
async def save_dnaweaver_gibson_assembly(
    request: DnaWeaverPlanSaveRequest,
    session: AsyncSession = Depends(get_molbio_session),
):
    try:
        plan, computation_id = await _load_assembly_result(session, "dnaweaver_plan", request, DnaWeaverGibsonPlan)
        if request.selected_plan_checksum != plan.plan_checksum:
            raise AssemblyError(
                "Selected DNA Weaver plan checksum is stale or invalid; plan again before saving"
            )
        saved = await ops_attr("persist_assembly_product", persist_assembly_product)(
            session,
            product=plan.product,
            name=request.new_name,
            save_description=request.save_description,
            extra_operation_params={"computation_id": computation_id, **_dnaweaver_operation_params(plan, request)},
            features_override=await _dnaweaver_target_features(session, request, plan.product.sequence),
        )
        response = _dnaweaver_plan_to_response(
            plan,
            vendor_name=request.vendor_name,
            saved_sequence=NucleotideSequenceResponse.model_validate(saved).model_copy(update={
                "operation_params": await resolve_sequence_operation_params(session, saved.operation_params),
            }),
            message="Saved the computed and pydna-validated DNA Weaver purchase plan without replanning",
        )
        response.computation_id = computation_id
        return response
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/assembly/gibson/design", response_model=GibsonDesignResponse)
async def design_gibson_assembly(
    request: GibsonDesignRequest,
    session: AsyncSession = Depends(get_molbio_session),
):
    try:
        bound_request = request.model_copy(deep=True)
        revision_ids = []
        for fragment in bound_request.fragments:
            if fragment.source_sequence_id:
                revision, _source = await ops_attr("_assembly_source_revision", _assembly_source_revision)(session, fragment.source_sequence_id, fragment.source_revision)
                fragment.source_revision = revision.revision_number
                revision_ids.append(revision.id)
        await session.rollback()
        result = await run_in_threadpool(ops_attr("_execute_gibson_design", _execute_gibson_design), bound_request)
        response = gibson_design_to_response(result)
        response.computation_id = await ops_attr("_retain_assembly_result", _retain_assembly_result)(session, "gibson_design", request, result, revision_ids)
        return response
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _gibson_product_primers(result: GibsonDesignResult) -> list[dict[str, Any]]:
    primers = []
    for primer in result.primers:
        site = primer.product_site
        payload = {
            "id": primer.id,
            "name": f"{primer.fragment_name} {primer.direction}",
            "sequence": primer.full_sequence,
            "sequence_type": "dna",
            "start": site["start"] if site else 0,
            "end": site["end"] if site else 0,
            "strand": 1 if primer.direction == "forward" else -1,
            "tm": primer.tm if site else None,
            "notes": {
                "fragment_id": primer.fragment_id,
                "annealing_sequence": primer.annealing_sequence,
                "tail_sequence": primer.tail_sequence,
                "warnings": primer.warnings,
                "tm_model": primer.tm_model,
                "tm_assumptions": primer.tm_assumptions,
            },
        }
        if site is None:
            payload["binding_status"] = "needs_review"
        primers.append(payload)
    return primers


async def _save_gibson_children(session, saved, result: GibsonDesignResult, selected) -> None:
    from services.assembly.gibson_children import save_designed_fragments
    operation_id = (saved.operation_params or {}).get("operation_id")
    if not operation_id:
        return
    revisions = {}
    for fragment in selected.product.fragments:
        if fragment.source_sequence_id:
            revision, _ = await ops_attr("_assembly_source_revision", _assembly_source_revision)(session, fragment.source_sequence_id, fragment.source_revision)
            revisions[(fragment.source_sequence_id, fragment.source_revision)] = revision
    await save_designed_fragments(session, operation_id, result, selected.product.fragments, revisions)
    await session.commit()


@router.post("/assembly/gibson/design/save", response_model=GibsonDesignResponse)
async def save_designed_gibson_assembly(
    request: GibsonDesignRequest,
    session: AsyncSession = Depends(get_molbio_session),
    response_view: Literal["full", "compact"] = "full",
):
    if not request.selected_candidate_checksum:
        raise HTTPException(
            status_code=400, detail="A selected candidate checksum is required"
        )
    try:
        result, computation_id = await _load_assembly_result(session, "gibson_design", request, GibsonDesignResult)
        selected = next(
            (
                candidate
                for candidate in result.candidates
                if candidate.checksum == request.selected_candidate_checksum
            ),
            None,
        )
        if selected is None or not selected.exact_match:
            raise AssemblyError(
                "Selected candidate checksum is not a valid exact design candidate"
            )
        result.selected_candidate_checksum = request.selected_candidate_checksum
        saved = await ops_attr("persist_assembly_product", persist_assembly_product)(
            session,
            product=selected.product,
            name=request.new_name,
            save_description=request.save_description,
            extra_operation_params={"computation_id": computation_id, **_gibson_design_operation_params(
                result,
                request.selected_candidate_checksum,
            ), "design_request": request.model_dump(mode="json", exclude={
                "computation_id", "selected_candidate_checksum", "new_name", "save_description",
            })},
            product_primers=_gibson_product_primers(result),
        )
        await _save_gibson_children(session, saved, result, selected)
        response = gibson_design_to_response(
            result,
            saved_sequence=(SavedSequenceMetadata.model_validate(saved) if response_view == "compact" else NucleotideSequenceResponse.model_validate(saved).model_copy(update={
                "operation_params": await resolve_sequence_operation_params(session, saved.operation_params),
            })),
            message="Saved the computed Gibson assembly without replanning",
        )
        response.computation_id = computation_id
        return response
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/assembly/gibson/simulate", response_model=AssemblyOperationResponse)
async def simulate_gibson_assembly(request: GibsonAssemblyRequest):
    try:
        product = await run_in_threadpool(simulate_gibson,
            [build_assembly_fragment(fragment) for fragment in request.fragments],
            circular=request.circular,
            minimum_overlap=request.minimum_overlap,
            preferred_overlap=_requested_preferred_overlap(request),
            maximum_overlap=request.maximum_overlap,
        )
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return ops_attr("AssemblyOperationResponse", AssemblyOperationResponse)(
        product=ops_attr("assembly_product_to_response", assembly_product_to_response)(product),
        message=f"Validated Gibson assembly across {len(product.fragments)} fragments",
    )


@router.post("/assembly/gibson/save", response_model=AssemblyOperationResponse)
async def save_gibson_assembly(
    request: GibsonAssemblyRequest,
    session: AsyncSession = Depends(get_molbio_session),
    response_view: Literal["full", "compact"] = "full",
):
    try:
        product = await run_in_threadpool(simulate_gibson,
            [build_assembly_fragment(fragment) for fragment in request.fragments],
            circular=request.circular,
            minimum_overlap=request.minimum_overlap,
            preferred_overlap=_requested_preferred_overlap(request),
            maximum_overlap=request.maximum_overlap,
        )
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    saved = await ops_attr("persist_assembly_product", persist_assembly_product)(
        session,
        product=product,
        name=request.new_name,
        save_description=request.save_description,
    )
    return ops_attr("AssemblyOperationResponse", AssemblyOperationResponse)(
        product=ops_attr("assembly_product_to_response", assembly_product_to_response)(product),
        saved_sequence=(SavedSequenceMetadata.model_validate(saved) if response_view == "compact" else NucleotideSequenceResponse.model_validate(saved).model_copy(update={
                "operation_params": await resolve_sequence_operation_params(session, saved.operation_params),
            })),
        message=f"Saved Gibson product '{saved.name}'",
    )


@router.get("/assembly/golden-gate/options")
async def golden_gate_options():
    try:
        enzymes = catalog_golden_gate_options()
    except AssemblyError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    first = enzymes[0] if enzymes else None
    from services.assembly.golden_gate_workflow_types import REQUEST_ADAPTER, SaveDesignRequest
    from services.assembly.golden_gate_fidelity import discover_datasets
    return {
        "raw_design": {
            "schema_version": "bms.golden-gate-design.v1",
            "request_schema": REQUEST_ADAPTER.json_schema(),
            "save_schema": SaveDesignRequest.model_json_schema(),
            "raw_enzyme_adapters": sorted(enzyme.canonical_name for enzyme in enzymes),
            "datasets": discover_datasets(),
            "limitations": ["No kinetic or exhaustive competing-product simulation", "No shipped standard presets or combinatorial scheduler",
                "Raw adapters describe catalog cleavage geometry; substrate modification and enzyme activity requirements still apply"],
        },
        "catalog": (
            {
                "catalog_id": first.catalog_id,
                "catalog_sha256": first.catalog_sha256,
            }
            if first is not None
            else None
        ),
        "enzymes": [
            {
                "enzyme_id": enzyme.enzyme_id,
                "canonical_name": enzyme.canonical_name,
                "overhang_length": enzyme.overhang_length,
            }
            for enzyme in enzymes
        ],
    }


@router.post("/assembly/golden-gate/simulate", response_model=AssemblyOperationResponse)
async def simulate_golden_gate_assembly(request: GoldenGateAssemblyRequest):
    try:
        enzyme = resolve_golden_gate_enzyme(
            enzyme_id=request.enzyme_id,
            catalog_id=request.catalog_id,
            expected_catalog_sha256=request.expected_catalog_sha256,
        )
        product = await run_in_threadpool(ops_attr("simulate_golden_gate", simulate_golden_gate),
            [build_assembly_fragment(fragment) for fragment in request.fragments],
            enzyme=enzyme,
            circular=request.circular,
        )
    except GoldenGateCatalogNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except GoldenGateCatalogDigestMismatchError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except GoldenGateInvalidDNAError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except GoldenGateAnalysisLimitError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    authority = product.golden_gate_authority
    if authority is None:
        raise HTTPException(status_code=500, detail="Golden Gate authority is unavailable")
    return ops_attr("AssemblyOperationResponse", AssemblyOperationResponse)(
        product=ops_attr("assembly_product_to_response", assembly_product_to_response)(product),
        message=f"Validated {authority.enzyme_id} Golden Gate assembly across {len(product.fragments)} fragments",
    )


@router.post("/assembly/golden-gate/save", response_model=AssemblyOperationResponse)
async def save_golden_gate_assembly(
    request: GoldenGateAssemblyRequest,
    session: AsyncSession = Depends(get_molbio_session),
    response_view: Literal["full", "compact"] = "full",
):
    try:
        enzyme = resolve_golden_gate_enzyme(
            enzyme_id=request.enzyme_id,
            catalog_id=request.catalog_id,
            expected_catalog_sha256=request.expected_catalog_sha256,
        )
        product = await run_in_threadpool(ops_attr("simulate_golden_gate", simulate_golden_gate),
            [build_assembly_fragment(fragment) for fragment in request.fragments],
            enzyme=enzyme,
            circular=request.circular,
        )
    except GoldenGateCatalogNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except GoldenGateCatalogDigestMismatchError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except GoldenGateInvalidDNAError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except GoldenGateAnalysisLimitError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    authority = product.golden_gate_authority
    if authority is None:
        raise HTTPException(status_code=500, detail="Golden Gate authority is unavailable")
    saved = await ops_attr("persist_assembly_product", persist_assembly_product)(
        session,
        product=product,
        name=request.new_name,
        save_description=request.save_description,
        extra_operation_params={
            "assembly_request": request.model_dump(mode="json"),
            "enzyme_id": authority.enzyme_id,
            "catalog_id": authority.catalog_id,
            "catalog_sha256": authority.catalog_sha256,
        },
    )
    return ops_attr("AssemblyOperationResponse", AssemblyOperationResponse)(
        product=ops_attr("assembly_product_to_response", assembly_product_to_response)(product),
        saved_sequence=(SavedSequenceMetadata.model_validate(saved) if response_view == "compact" else saved),
        message=f"Saved Golden Gate product '{saved.name}'",
    )
