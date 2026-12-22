"""Molecular biology sequence import, revision history, operations, and annotation-source routes."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Literal, Optional
import os

from fastapi import APIRouter, Depends, HTTPException, Header, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from molbio_database import get_molbio_session
from molbio_models import (
    MolecularDocument,
    MolecularOperation,
    MolecularOperationInput,
    MolecularOperationOutput,
    MolecularRevision,
    NucleotideSequence,
)
from routers.molbio_ops_shared import (
    MolecularRevisionDetailResponse,
    MolecularRevisionSummaryResponse,
    _revision_summary,
    ops_attr,
)
from services.annotation_sources import (
    AnnotationSourceAmbiguityError,
    AnnotationSourceAuthenticationError,
    AnnotationSourceConfigurationError,
    AnnotationSourceError,
    AnnotationSourceResponseError,
    AnnotationSourceValidationError,
    fetch_addgene_genbank,
    fetch_ncbi_genbank,
)
from services.molbio_persistence import (
    IdempotencyConflictError,
    resolve_sequence_operation_params,
)
from services.molbio_sequence_import import (
    SequenceImportInputError,
    SequenceImportRequest,
    build_sequence_import_preview,
    commit_sequence_import,
)

router = APIRouter(prefix="/api/molbio", tags=["molbio"])


@router.post("/sequences/import/preview")
async def preview_sequence_import(payload: SequenceImportRequest) -> dict[str, Any]:
    """Parse a bounded import source without mutating either MolBio data plane."""

    try:
        return await run_in_threadpool(build_sequence_import_preview, payload)
    except ValueError as exc:
        # Request-model validation handles shape errors. This guard covers only
        # bounded canonicalization failures raised while building the report.
        raise HTTPException(status_code=422, detail="sequence import preview failed validation") from exc


@router.post("/sequences/import/commit", status_code=201)
async def commit_sequence_import_route(
    payload: SequenceImportRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    molbio_session: AsyncSession = Depends(get_molbio_session),
) -> dict[str, Any]:
    """Commit a valid server preview as one MolBio SQLite transaction."""

    try:
        return await commit_sequence_import(
            molbio_session,
            payload,
            idempotency_key=idempotency_key,
        )
    except SequenceImportInputError as exc:
        await molbio_session.rollback()
        detail = exc.preview if exc.preview is not None else {
            "code": exc.code, "message": str(exc), "record_ordinal": exc.record_ordinal,
        }
        raise HTTPException(status_code=422, detail=detail) from exc
    except IdempotencyConflictError as exc:
        await molbio_session.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "IDEMPOTENCY_CONFLICT", "message": str(exc)},
        ) from exc
    except ValueError as exc:
        await molbio_session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/sequences/{sequence_id}/revisions",
    response_model=list[MolecularRevisionSummaryResponse],
)
async def list_sequence_revisions(
    sequence_id: str,
    molbio_session: AsyncSession = Depends(get_molbio_session),
    limit: Optional[int] = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    document = await molbio_session.get(MolecularDocument, sequence_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Molecular document not found")
    if offset < 0 or (limit is not None and not 1 <= limit <= 500):
        raise HTTPException(status_code=422, detail="offset must be nonnegative and limit must be 1..500")
    fields = ("id", "document_id", "revision_number", "change_kind", "content_sha256",
              "content_length", "created_at", "created_by")
    query = select(
        *(getattr(MolecularRevision, field) for field in fields),
        MolecularRevision.snapshot["topology"].label("topology"),
        MolecularRevision.snapshot["is_circular"].label("is_circular"),
        func.json_type(MolecularRevision.snapshot, "$.is_circular").label("circular_type"),
    ).where(MolecularRevision.document_id == sequence_id).order_by(
        MolecularRevision.revision_number.desc()
    ).offset(offset)
    if limit is not None:
        query = query.limit(limit)
    rows = (await molbio_session.execute(query)).mappings()
    return [
        _revision_summary(SimpleNamespace(
            **{field: row[field] for field in fields},
            snapshot={"topology": row["topology"], "is_circular":
                      row["circular_type"] == "true" if row["circular_type"] in {"true", "false"}
                      else row["is_circular"]},
        ), current_revision_id=document.current_revision_id)
        for row in rows
    ]


@router.get(
    "/sequences/{sequence_id}/revisions/{revision_id}",
    response_model=MolecularRevisionDetailResponse,
)
async def get_sequence_revision(
    sequence_id: str,
    revision_id: str,
    molbio_session: AsyncSession = Depends(get_molbio_session),
) -> dict[str, Any]:
    revision = await molbio_session.get(MolecularRevision, revision_id)
    if revision is None or revision.document_id != sequence_id:
        raise HTTPException(status_code=404, detail="Saved molecular sequence revision not found")
    document = await molbio_session.get(MolecularDocument, sequence_id)
    detail = _revision_summary(
        revision,
        current_revision_id=document.current_revision_id if document is not None else None,
    )
    snapshot = dict(revision.snapshot)
    if "operation_params" in snapshot:
        snapshot["operation_params"] = await resolve_sequence_operation_params(
            molbio_session, snapshot["operation_params"],
        )
    detail.update(
        {
            "snapshot": snapshot,
            "provenance": revision.provenance,
            "operation_id": revision.operation_id,
        }
    )
    return detail


def _annotation_source_http_error(error: Exception) -> HTTPException:
    if isinstance(error, AnnotationSourceValidationError):
        return HTTPException(status_code=400, detail=str(error))
    if isinstance(error, AnnotationSourceAmbiguityError):
        return HTTPException(status_code=409, detail=str(error))
    if isinstance(error, AnnotationSourceConfigurationError):
        return HTTPException(status_code=503, detail=str(error))
    if isinstance(
        error, (AnnotationSourceAuthenticationError, AnnotationSourceResponseError)
    ):
        return HTTPException(status_code=502, detail=str(error))
    return HTTPException(status_code=502, detail="Annotation source retrieval failed")


@router.get("/annotation-sources/status")
async def annotation_source_status() -> dict[str, dict[str, bool]]:
    return {
        "ncbi": {"available": True},
        "addgene": {"available": bool(os.environ.get("ADDGENE_API_TOKEN", "").strip())},
    }


@router.get("/annotation-sources/ncbi/{accession}")
async def retrieve_ncbi_annotation_source(accession: str) -> dict[str, Any]:
    try:
        artifact = await ops_attr("fetch_ncbi_genbank", fetch_ncbi_genbank)(
            accession,
            api_key=os.environ.get("NCBI_API_KEY"),
            email=os.environ.get("NCBI_EMAIL"),
        )
    except AnnotationSourceError as error:
        raise _annotation_source_http_error(error) from error
    return artifact.to_dict()


@router.get("/annotation-sources/addgene/{plasmid_id}")
async def retrieve_addgene_annotation_source(plasmid_id: int) -> dict[str, Any]:
    try:
        artifact = await ops_attr("fetch_addgene_genbank", fetch_addgene_genbank)(
            plasmid_id,
            token=os.environ.get("ADDGENE_API_TOKEN", ""),
        )
    except AnnotationSourceError as error:
        raise _annotation_source_http_error(error) from error
    return artifact.to_dict()


@router.get("/sequences/{sequence_id}/project-export-history")
async def read_project_export_history(
    sequence_id: str,
    revision_id: str = Query(min_length=1, max_length=128),
    session: AsyncSession = Depends(get_molbio_session),
) -> dict[str, Any]:
    from services.molbio_project_history import project_export_history
    try:
        return await project_export_history(session, sequence_id, revision_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OverflowError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc


@router.get("/operations/{operation_id}")
async def get_molecular_operation(
    operation_id: str,
    session: AsyncSession = Depends(get_molbio_session),
) -> dict[str, Any]:
    operation = await session.get(MolecularOperation, operation_id)
    if operation is None:
        raise HTTPException(status_code=404, detail="molecular operation not found")
    inputs = list(
        (
            await session.scalars(
                select(MolecularOperationInput)
                .where(MolecularOperationInput.operation_id == operation_id)
                .order_by(MolecularOperationInput.position, MolecularOperationInput.id)
            )
        ).all()
    )
    outputs = list(
        (
            await session.scalars(
                select(MolecularOperationOutput)
                .where(MolecularOperationOutput.operation_id == operation_id)
                .order_by(MolecularOperationOutput.position, MolecularOperationOutput.id)
            )
        ).all()
    )
    output_documents = {}
    if outputs:
        output_documents = dict((await session.execute(
            select(MolecularRevision.id, MolecularRevision.document_id)
            .where(MolecularRevision.id.in_([item.revision_id for item in outputs]))
        )).all())
    payload: dict[str, Any] = {
        "operation_id": operation.id,
        "operation_type": operation.operation_kind,
        "status": operation.status,
        "request_fingerprint_sha256": operation.request_fingerprint,
        "inputs": [
            {"revision_id": item.revision_id, "role": item.role, "ordinal": item.position}
            for item in inputs
        ],
        "outputs": [
            {"revision_id": item.revision_id, "document_id": output_documents.get(item.revision_id),
             "role": item.role, "ordinal": item.position}
            for item in outputs
        ],
    }
    if operation.operation_kind == "alignment":
        params = dict(operation.parameters or {})
        payload["summary"] = params.get("summary")
        payload["has_full_result"] = isinstance(params.get("result"), dict)
    return payload
