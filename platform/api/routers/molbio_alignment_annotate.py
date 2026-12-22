"""Molecular biology pairwise sequence alignment and pLannotate auto-annotation routes."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
import hashlib
import json
import os

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from molbio_database import get_molbio_session
from molbio_models import (
    MolecularOperation,
    MolecularOperationInput,
    MolecularRevision,
    NucleotideSequence,
)
from routers.molbio_ops_shared import ops_attr
from services.molbio_persistence import (
    add_operation_edges,
    begin_immediate_molbio_write,
    canonical_request_fingerprint,
    create_operation,
    current_molecular_revision,
)
from services.sequence_alignment import (
    AlignmentSettings,
    SequenceAlignmentError,
    align_sequences,
)

router = APIRouter(prefix="/api/molbio", tags=["molbio"])


class AlignmentSettingsSchema(BaseModel):
    mode: str = "placement"
    strand: str = "auto"
    reference_is_circular: bool = False
    match_score: float = Field(default=2.0, gt=0, allow_inf_nan=False)
    mismatch_score: float = Field(default=-1.0, le=0, allow_inf_nan=False)
    gap_open_score: float = Field(default=-6.0, lt=0, allow_inf_nan=False)
    gap_extend_score: float = Field(default=-1.0, le=0, allow_inf_nan=False)


class SequenceAlignmentRequest(BaseModel):
    reference_name: Optional[str] = None
    reference_sequence: str
    query_name: Optional[str] = None
    query_sequence: str
    settings: AlignmentSettingsSchema = Field(default_factory=AlignmentSettingsSchema)


class AlignmentVariantResponse(BaseModel):
    type: str
    start: int
    end: int
    reference_wraps_origin: bool = False
    query_start: int
    query_end: int
    reference: str
    query: str
    label: str
    length: int


class SequenceAlignmentResponse(BaseModel):
    reference_name: Optional[str] = None
    query_name: Optional[str] = None
    reference_sequence: str
    query_sequence: str
    reference_aligned: str
    query_aligned: str
    midline: str
    score: float
    mode: str
    strand: str
    reference_start: int
    reference_end: int
    reference_wraps_origin: bool
    query_start: int
    query_end: int
    query_coordinate_system: Literal["input", "reverse_complement"]
    query_input_start: int
    query_input_end: int
    query_soft_clip_left: int = 0
    query_soft_clip_right: int = 0
    reference_flank_left: int = 0
    reference_flank_right: int = 0
    alignment_length: int
    matches: int
    mismatches: int
    gap_columns: int
    aligned_columns: int
    reference_aligned_bases: int
    query_aligned_bases: int
    identity_pct: float
    ungapped_identity: float
    reference_coverage: float
    query_coverage: float
    variants: List[AlignmentVariantResponse] = Field(default_factory=list)


class SavedSequenceAlignmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=255)
    reference_sequence_id: str = Field(min_length=1, max_length=128)
    reference_revision_id: str = Field(min_length=1, max_length=128)
    query_sequence_id: str = Field(min_length=1, max_length=128)
    query_revision_id: str = Field(min_length=1, max_length=128)
    reference_start: Optional[int] = Field(default=None, ge=0)
    reference_end: Optional[int] = Field(default=None, ge=1)
    settings: AlignmentSettingsSchema = Field(default_factory=AlignmentSettingsSchema)
    idempotency_key: str = Field(min_length=1, max_length=255)


class SavedSequenceAlignmentResponse(BaseModel):
    persistence: Literal["saved"] = "saved"
    operation_id: str
    operation_kind: Literal["alignment"] = "alignment"
    title: str
    reference_sequence_id: str
    reference_revision_id: str
    query_sequence_id: str
    query_revision_id: str
    score: float
    identity_pct: float
    variant_count: int
    created_at: datetime
    reopen_href: str


class SavedAlignmentDetail(BaseModel):
    operation_id: str
    operation_kind: Literal["alignment"] = "alignment"
    title: str
    created_at: datetime
    reference_sequence_id: str
    reference_revision_id: str
    reference_name: str
    query_sequence_id: str
    query_revision_id: str
    query_name: str
    reference_start: Optional[int] = None
    reference_end: Optional[int] = None
    settings: dict[str, Any] = Field(default_factory=dict)
    score: float
    identity_pct: float
    variant_count: int
    has_full_result: bool
    result: Optional[dict[str, Any]] = None
    reopen_href: str


@router.post("/alignment", response_model=SequenceAlignmentResponse)
async def align_molecular_sequences(request: SequenceAlignmentRequest):
    """Align two nucleotide sequences and return rendered alignment plus variant events."""
    try:
        result = await run_in_threadpool(
            ops_attr("align_sequences", align_sequences),
            request.reference_sequence,
            request.query_sequence,
            AlignmentSettings(
                mode=request.settings.mode,
                strand=request.settings.strand,
                reference_is_circular=request.settings.reference_is_circular,
                match_score=request.settings.match_score,
                mismatch_score=request.settings.mismatch_score,
                gap_open_score=request.settings.gap_open_score,
                gap_extend_score=request.settings.gap_extend_score,
            ),
        )
    except SequenceAlignmentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return SequenceAlignmentResponse(
        reference_name=request.reference_name,
        query_name=request.query_name,
        **result,
    )


def _saved_alignment_response(operation: MolecularOperation) -> SavedSequenceAlignmentResponse:
    summary = dict(operation.parameters or {}).get("summary")
    if not isinstance(summary, dict):
        raise HTTPException(status_code=500, detail="saved alignment summary is invalid")
    return SavedSequenceAlignmentResponse(
        operation_id=operation.id,
        title=str(summary["title"]),
        reference_sequence_id=str(summary["reference_sequence_id"]),
        reference_revision_id=str(summary["reference_revision_id"]),
        query_sequence_id=str(summary["query_sequence_id"]),
        query_revision_id=str(summary["query_revision_id"]),
        score=float(summary["score"]),
        identity_pct=float(summary["identity_pct"]),
        variant_count=int(summary["variant_count"]),
        created_at=operation.created_at,
        reopen_href=f"/designer?section=experiments&molbio_operation_id={operation.id}",
    )


@router.post("/alignment/save", response_model=SavedSequenceAlignmentResponse, status_code=201)
async def save_molecular_alignment(
    request: SavedSequenceAlignmentRequest,
    session: AsyncSession = Depends(get_molbio_session),
) -> SavedSequenceAlignmentResponse:
    """Persist an alignment summary and exact immutable input lineage only on explicit save."""
    fingerprint = canonical_request_fingerprint(request.model_dump(mode="json"))
    existing = (
        await session.execute(
            select(MolecularOperation).where(
                MolecularOperation.idempotency_key == request.idempotency_key
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.request_fingerprint != fingerprint:
            await session.rollback()
            raise HTTPException(status_code=409, detail="idempotency key conflicts with another saved alignment")
        response = _saved_alignment_response(existing)
        await session.rollback()
        return response

    reference = await session.get(MolecularRevision, request.reference_revision_id)
    query = await session.get(MolecularRevision, request.query_revision_id)
    if reference is None or reference.document_id != request.reference_sequence_id:
        await session.rollback()
        raise HTTPException(status_code=404, detail="exact reference molecular revision not found")
    if query is None or query.document_id != request.query_sequence_id:
        await session.rollback()
        raise HTTPException(status_code=404, detail="exact query molecular revision not found")
    reference_sequence = reference.snapshot.get("sequence") if isinstance(reference.snapshot, dict) else None
    query_sequence = query.snapshot.get("sequence") if isinstance(query.snapshot, dict) else None
    if not isinstance(reference_sequence, str) or not isinstance(query_sequence, str):
        await session.rollback()
        raise HTTPException(status_code=409, detail="exact molecular revision snapshot is invalid")

    reference_revision_id = reference.id
    query_revision_id = query.id
    reference_name = (
        str(reference.snapshot.get("name") or "").strip()
        if isinstance(reference.snapshot, dict)
        else ""
    ) or request.reference_sequence_id
    query_name = (
        str(query.snapshot.get("name") or "").strip()
        if isinstance(query.snapshot, dict)
        else ""
    ) or request.query_sequence_id

    ref_start = request.reference_start
    ref_end = request.reference_end
    aligned_reference_sequence = reference_sequence
    if ref_start is not None or ref_end is not None:
        slice_start = 0 if ref_start is None else ref_start
        slice_end = len(reference_sequence) if ref_end is None else ref_end
        if slice_start < 0 or slice_end > len(reference_sequence) or slice_start >= slice_end:
            await session.rollback()
            raise HTTPException(
                status_code=400,
                detail="Invalid reference_start/reference_end alignment window",
            )
        aligned_reference_sequence = reference_sequence[slice_start:slice_end]

    # Immutable inputs can be computed without reserving SQLite's writer (or
    # retaining a read snapshot) while unrelated edits are being saved.
    await session.rollback()
    try:
        result = await run_in_threadpool(
            ops_attr("align_sequences", align_sequences),
            aligned_reference_sequence,
            query_sequence,
            AlignmentSettings(**request.settings.model_dump()),
        )
        full_result = {
            **result,
            "reference_name": reference_name,
            "query_name": query_name,
            "slice_reference_start": ref_start,
            "slice_reference_end": ref_end,
            "scope": "selection" if ref_start is not None and ref_end is not None else "full",
            "reference_revision_id": reference_revision_id,
            "query_revision_id": query_revision_id,
        }
        await begin_immediate_molbio_write(session)
        # A concurrent identical save may have published while we computed.
        existing = (await session.execute(select(MolecularOperation).where(
            MolecularOperation.idempotency_key == request.idempotency_key
        ))).scalar_one_or_none()
        if existing is not None:
            if existing.request_fingerprint != fingerprint:
                await session.rollback()
                raise HTTPException(status_code=409, detail="idempotency key conflicts with another saved alignment")
            response = _saved_alignment_response(existing)
            await session.rollback()
            return response
        reference = await session.get(MolecularRevision, request.reference_revision_id)
        query = await session.get(MolecularRevision, request.query_revision_id)
        if reference is None or query is None:
            await session.rollback()
            raise HTTPException(status_code=409, detail="immutable alignment inputs are unavailable")
        summary = {
            "title": request.title,
            "reference_sequence_id": request.reference_sequence_id,
            "reference_revision_id": reference.id,
            "reference_name": reference_name,
            "query_sequence_id": request.query_sequence_id,
            "query_revision_id": query.id,
            "query_name": query_name,
            "reference_start": ref_start,
            "reference_end": ref_end,
            "score": result["score"],
            "identity_pct": result["identity_pct"],
            "variant_count": len(result["variants"]),
        }
        operation = await create_operation(
            session,
            operation_kind="alignment",
            implementation="services.sequence_alignment.align_sequences",
            parameters={
                "settings": request.settings.model_dump(mode="json"),
                "summary": summary,
                "reference_name": reference_name,
                "query_name": query_name,
                "reference_start": ref_start,
                "reference_end": ref_end,
                "result": full_result,
                "result_digest_sha256": hashlib.sha256(
                    json.dumps(result, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
                ).hexdigest(),
            },
            provenance={"save_contract": "explicit", "lineage": "exact_molecular_revisions"},
            idempotency_key=request.idempotency_key,
            request_fingerprint=fingerprint,
        )
        await add_operation_edges(
            session,
            operation,
            input_revisions=[
                (reference, "reference", {"content_sha256": reference.content_sha256}),
                (query, "query", {"content_sha256": query.content_sha256}),
            ],
        )
        await session.commit()
        return _saved_alignment_response(operation)
    except SequenceAlignmentError as exc:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="saved alignment idempotency conflict") from exc


@router.get("/alignment/saved/{operation_id}", response_model=SavedAlignmentDetail)
async def get_saved_molecular_alignment(
    operation_id: str,
    session: AsyncSession = Depends(get_molbio_session),
) -> SavedAlignmentDetail:
    """Read back a persisted alignment operation, including full result when stored."""
    operation = await session.get(MolecularOperation, operation_id)
    if operation is None or operation.operation_kind != "alignment":
        raise HTTPException(status_code=404, detail="saved alignment not found")

    params = dict(operation.parameters or {})
    summary = params.get("summary")
    if not isinstance(summary, dict):
        raise HTTPException(status_code=500, detail="saved alignment summary is invalid")

    stored_result = params.get("result")
    has_full_result = isinstance(stored_result, dict)

    ref_seq_id = str(summary["reference_sequence_id"])
    ref_rev_id = str(summary["reference_revision_id"])
    qry_seq_id = str(summary["query_sequence_id"])
    qry_rev_id = str(summary["query_revision_id"])

    reference_name = str(
        params.get("reference_name")
        or summary.get("reference_name")
        or (stored_result.get("reference_name") if has_full_result else "")
        or ""
    ).strip()
    query_name = str(
        params.get("query_name")
        or summary.get("query_name")
        or (stored_result.get("query_name") if has_full_result else "")
        or ""
    ).strip()

    if not reference_name:
        ref_rev = await session.get(MolecularRevision, ref_rev_id)
        if ref_rev is not None and isinstance(ref_rev.snapshot, dict):
            reference_name = str(ref_rev.snapshot.get("name") or "").strip()
        if not reference_name:
            reference_name = ref_seq_id

    if not query_name:
        qry_rev = await session.get(MolecularRevision, qry_rev_id)
        if qry_rev is not None and isinstance(qry_rev.snapshot, dict):
            query_name = str(qry_rev.snapshot.get("name") or "").strip()
        if not query_name:
            query_name = qry_seq_id

    ref_start = params.get("reference_start", summary.get("reference_start"))
    ref_end = params.get("reference_end", summary.get("reference_end"))
    settings = params.get("settings") if isinstance(params.get("settings"), dict) else {}

    return SavedAlignmentDetail(
        operation_id=operation.id,
        operation_kind="alignment",
        title=str(summary["title"]),
        created_at=operation.created_at,
        reference_sequence_id=ref_seq_id,
        reference_revision_id=ref_rev_id,
        reference_name=reference_name,
        query_sequence_id=qry_seq_id,
        query_revision_id=qry_rev_id,
        query_name=query_name,
        reference_start=ref_start if isinstance(ref_start, int) else None,
        reference_end=ref_end if isinstance(ref_end, int) else None,
        settings=settings,
        score=float(summary["score"]),
        identity_pct=float(summary["identity_pct"]),
        variant_count=int(summary["variant_count"]),
        has_full_result=has_full_result,
        result=stored_result if has_full_result else None,
        reopen_href=f"/designer?section=experiments&molbio_operation_id={operation.id}",
    )


class AutoAnnotateRequest(BaseModel):
    """Request for automatic feature detection using pLannotate."""

    sequence: str = Field(..., description="DNA sequence to annotate")
    is_linear: bool = Field(
        False, description="Whether the sequence is linear (default: circular)"
    )
    detailed: bool = Field(
        False, description="Use detailed search mode (more hits, more false positives)"
    )
    min_identity: float = Field(
        50.0, description="Minimum percent identity threshold for features"
    )


class DetectedFeature(BaseModel):
    """A feature detected by pLannotate."""

    name: str
    type: str
    start: int
    end: int
    strand: int  # 1 or -1
    identity_pct: float
    match_length_pct: float
    is_fragment: bool
    database: str
    description: str


class AutoAnnotateResponse(BaseModel):
    """Response from auto-annotation."""

    features: List[DetectedFeature]
    message: str


def _resolve_plannotate_executable(configured: str | None = None) -> str | None:
    """Return an executable path/name when pLannotate tooling is available."""
    import os
    import shutil

    if not configured:
        return None
    if os.path.sep in configured:
        return configured if os.path.exists(configured) else None
    return shutil.which(configured) or None


def _build_plannotate_command(
    *,
    input_file: str,
    output_dir: str,
    is_linear: bool,
    detailed: bool,
) -> list[str]:
    """Build the pLannotate command for either micromamba or direct installs."""
    import os
    import shutil
    from pathlib import Path

    sensitive_yaml = os.getenv(
        "BMS_PLANNOTATE_SENSITIVE_YAML",
        str(Path.home() / ".plannotate_sensitive.yml"),
    )
    plannotate_bin = _resolve_plannotate_executable(os.getenv("BMS_PLANNOTATE_BIN"))
    micromamba_bin = _resolve_plannotate_executable(
        os.getenv("BMS_MICROMAMBA_BIN")
    ) or shutil.which("micromamba")
    micromamba_root_prefix = os.getenv("BMS_MICROMAMBA_ROOT_PREFIX")
    plannotate_env = os.getenv("BMS_PLANNOTATE_ENV", "plannotate")

    if micromamba_bin:
        cmd = [micromamba_bin, "run"]
        if micromamba_root_prefix:
            cmd.extend(["--root-prefix", micromamba_root_prefix])
        cmd.extend(["-n", plannotate_env, "plannotate"])
    else:
        plannotate_bin = plannotate_bin or shutil.which("plannotate")
        if not plannotate_bin:
            raise HTTPException(
                status_code=503,
                detail=(
                    "pLannotate is not available in this runtime: neither micromamba nor "
                    "plannotate is on PATH. Rebuild bms-api with pLannotate support, or set "
                    "BMS_MICROMAMBA_BIN/BMS_PLANNOTATE_BIN and BMS_PLANNOTATE_ENV."
                ),
            )
        cmd = [plannotate_bin]

    cmd.extend(
        [
            "batch",
            "-i",
            input_file,
            "-o",
            output_dir,
            "--csv",
        ]
    )
    if os.path.exists(sensitive_yaml):
        cmd.extend(["-y", sensitive_yaml])
    if is_linear:
        cmd.append("-l")
    if detailed:
        cmd.append("-d")
    return cmd


def _plannotate_error_means_no_features(stderr: str, stdout: str) -> bool:
    """pLannotate can exit non-zero on valid non-plasmid/no-hit inputs."""
    combined = f"{stderr}\n{stdout}"
    no_feature_markers = [
        "Cannot set a DataFrame without columns to the column feat loc",
        "no features",
        "no annotations",
    ]
    return any(marker.lower() in combined.lower() for marker in no_feature_markers)


@router.post("/auto-annotate", response_model=AutoAnnotateResponse)
async def auto_annotate(request: AutoAnnotateRequest):
    """
    Auto-detect plasmid features using pLannotate.

    Uses BLAST-based detection to identify common plasmid components like:
    - Origins of replication (ori, ColE1, etc.)
    - Antibiotic resistance genes (KanR, AmpR, CmR, etc.)
    - Promoters and terminators
    - Common tags and reporters

    Requires pLannotate to be available directly or through the configured micromamba env.
    """
    import subprocess
    import tempfile
    import csv
    import os

    # Validate sequence
    sequence = request.sequence.upper().replace(" ", "").replace("\n", "")
    if not sequence:
        raise HTTPException(status_code=400, detail="Empty sequence provided")

    if not all(c in "ATGCNRYSWKMBDHV" for c in sequence):
        raise HTTPException(status_code=400, detail="Invalid DNA sequence characters")

    # Create temporary files for input/output
    with tempfile.TemporaryDirectory() as tmpdir:
        input_file = os.path.join(tmpdir, "input.fasta")
        output_dir = tmpdir

        # Write input FASTA
        with open(input_file, "w") as f:
            f.write(">input_sequence\n")
            # Write sequence in 60-char lines
            for i in range(0, len(sequence), 60):
                f.write(sequence[i : i + 60] + "\n")

        # Build pLannotate command with optional sensitive search config.
        cmd = ops_attr("_build_plannotate_command", _build_plannotate_command)(
            input_file=input_file,
            output_dir=output_dir,
            is_linear=request.is_linear,
            detailed=request.detailed,
        )

        # Run pLannotate
        try:
            result = await run_in_threadpool(
                subprocess.run,
                cmd,
                capture_output=True,
                text=True,
                timeout=120,  # 2 minute timeout
            )
        except subprocess.TimeoutExpired:
            raise HTTPException(status_code=504, detail="pLannotate timed out")
        except FileNotFoundError as e:
            raise HTTPException(
                status_code=503,
                detail=f"pLannotate runtime unavailable: {str(e)}",
            ) from e
        except Exception as e:
            raise HTTPException(
                status_code=500, detail=f"pLannotate execution failed: {str(e)}"
            )

        if result.returncode != 0:
            stderr = (result.stderr or "").strip()
            stdout = (result.stdout or "").strip()
            if ops_attr("_plannotate_error_means_no_features", _plannotate_error_means_no_features)(stderr, stdout):
                return AutoAnnotateResponse(features=[], message="No features detected")
            detail = (
                stderr or stdout or f"pLannotate exited with status {result.returncode}"
            )
            raise HTTPException(status_code=500, detail=detail[:1000])

        # Find and parse CSV output
        csv_files = [f for f in os.listdir(output_dir) if f.endswith("_pLann.csv")]
        if not csv_files:
            # pLannotate ran but found no features
            return AutoAnnotateResponse(features=[], message="No features detected")

        csv_path = os.path.join(output_dir, csv_files[0])
        features = []

        try:
            with open(csv_path, "r") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    identity = float(row.get("percent identity", 0))

                    # Skip features below identity threshold
                    if identity < request.min_identity:
                        continue

                    strand_str = row.get("strand", "+")
                    strand = 1 if strand_str == "1" or strand_str == "+" else -1

                    is_fragment = row.get("fragment", "False").lower() == "true"

                    features.append(
                        DetectedFeature(
                            name=row.get("Feature", "Unknown"),
                            type=row.get("Type", "misc_feature"),
                            start=int(row.get("start location", 0)),
                            end=int(row.get("end location", 0)),
                            strand=strand,
                            identity_pct=identity,
                            match_length_pct=float(row.get("percent match length", 0)),
                            is_fragment=is_fragment,
                            database=row.get("database", "unknown"),
                            description=row.get("Description", "")[
                                :500
                            ],  # Truncate long descriptions
                        )
                    )
        except Exception as e:
            raise HTTPException(
                status_code=500, detail=f"Failed to parse pLannotate output: {str(e)}"
            )

        # Sort by start position
        features.sort(key=lambda f: f.start)

        return AutoAnnotateResponse(
            features=features, message=f"Detected {len(features)} features"
        )
