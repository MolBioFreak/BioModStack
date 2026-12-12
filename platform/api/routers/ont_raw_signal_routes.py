"""ONT raw-signal POD5, BLOW5, and waveform derivation API endpoints."""

from __future__ import annotations
from typing import (
    Any,
    Literal,
)
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from database import get_session
from molbio_ngs_database import get_molbio_ngs_session
from services import ont_raw_signal

router = APIRouter()


class OntRawSignalExternalRegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["pod5", "slow5", "blow5"]
    input_file_id: str = Field(min_length=1, max_length=36)
    index_input_file_id: str | None = Field(default=None, min_length=1, max_length=36)
    source_fidelity: Literal["unknown", "native", "known_degraded", "verified_exact_samples"] = "unknown"

class OntRawSignalExternalRunRequest(OntRawSignalExternalRegisterRequest):
    sample_id: str | None = Field(default=None, max_length=255)
    experiment_group: str | None = Field(default=None, max_length=255)

class OntExternalPod5CandidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    experiment_group: str = Field(min_length=1, max_length=255)
    sample_id: str | None = Field(default=None, max_length=255)

class OntRawSignalUploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_path: str = Field(min_length=1, max_length=512)
    format: Literal["pod5", "slow5", "blow5"]
    index_file_path: str | None = Field(default=None, max_length=512)
    experiment_group: str = Field(min_length=1, max_length=255)
    sample_id: str | None = Field(default=None, max_length=255)

class OntRawSignalDerivationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_representation_id: str = Field(min_length=1, max_length=96)
    consumer_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
    representation_preference: Literal["auto", "blow5"] = "auto"

class OntRawSignalWaveformRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    representation_id: str = Field(min_length=1, max_length=96)
    read_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")

class OntRawSignalRetentionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy: Literal["pod5_and_blow5", "blow5_only"]

@router.post("/runs/{run_id}/generations/{observed_generation}/raw-signal/{representation_id}/restore-pod5", status_code=202)
async def ont_restore_pod5(
    run_id: str, observed_generation: int, representation_id: str,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Rebuild POD5 from a ready BLOW5 representation so it can be basecalled."""
    from database import OntRawSignalRepresentation
    from services import ont_pod5_restore
    representation = await session.get(OntRawSignalRepresentation, representation_id)
    if representation is None or representation.run_id != run_id or representation.observed_generation != observed_generation:
        raise HTTPException(status_code=404, detail="BLOW5 representation not found for this run generation")
    try:
        return await ont_pod5_restore.request_restore(representation)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

@router.get("/runs/{run_id}/generations/{observed_generation}/raw-signal/{representation_id}/restore-pod5")
async def ont_restore_pod5_status(run_id: str, observed_generation: int, representation_id: str) -> dict[str, Any]:
    from services import ont_pod5_restore
    status = ont_pod5_restore.restore_status(representation_id)
    if status.get("run_id") not in (None, run_id):
        raise HTTPException(status_code=404, detail="restore belongs to a different run")
    return status

@router.get("/raw-signal/retention")
async def ont_raw_signal_retention() -> dict[str, Any]:
    """Whether converted POD5 is kept beside its verified BLOW5."""
    return ont_raw_signal.retention_settings()

@router.put("/raw-signal/retention")
async def ont_set_raw_signal_retention(request: OntRawSignalRetentionRequest) -> dict[str, Any]:
    """Applies to conversions that finish after the change; existing files are untouched."""
    return ont_raw_signal.save_raw_signal_retention_policy(request.policy)

@router.get("/raw-signal/external-pod5-candidates")
async def ont_list_external_pod5_candidates() -> dict[str, Any]:
    """List path-opaque POD5 candidates from the single governed server root."""
    try:
        return {"candidates": ont_raw_signal.list_external_pod5_candidates()}
    except (OSError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail="external POD5 source is unavailable") from exc

@router.post("/raw-signal/external-pod5-candidates/register", status_code=201)
async def ont_register_external_pod5_candidate(
    request: OntExternalPod5CandidateRequest,
    session: AsyncSession = Depends(get_session),
    domain_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> dict[str, Any]:
    """Register one governed POD5 candidate as a sealed, durable run generation."""
    try:
        result = await ont_raw_signal.register_external_pod5_candidate(
            session,
            domain_session,
            candidate_id=request.candidate_id,
            sample_id=request.sample_id,
            experiment_group=request.experiment_group,
        )
        await session.commit()
        return result
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="external POD5 candidate not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="external POD5 registration conflict") from exc
    except (OSError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail="external POD5 source is unavailable") from exc
    finally:
        if session.in_transaction():
            await session.rollback()

@router.post("/raw-signal/import", status_code=201)
async def ont_import_uploaded_raw_signal(
    request: OntRawSignalUploadRequest,
    session: AsyncSession = Depends(get_session),
    domain_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> dict[str, Any]:
    try:
        result = await ont_raw_signal.import_uploaded_raw_signal(
            session, domain_session, **request.model_dump(),
        )
        await session.commit()
        return result
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="raw-signal upload not found") from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

@router.post("/raw-signal/external-runs", status_code=201)
async def ont_create_external_raw_signal_run(
    request: OntRawSignalExternalRunRequest,
    session: AsyncSession = Depends(get_session),
    domain_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> dict[str, Any]:
    """Create one sealed external SLOW5/BLOW5/POD5 generation without invented ancestry."""
    try:
        result = await ont_raw_signal.create_external_run_registration(
            session,
            domain_session=domain_session,
            format=request.format,
            input_file_id=request.input_file_id,
            index_input_file_id=request.index_input_file_id,
            source_fidelity=request.source_fidelity,
            sample_id=request.sample_id,
            experiment_group=request.experiment_group,
        )
        await session.commit()
        return result
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="tracked input not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

@router.get("/runs/{run_id}/generations/{observed_generation}/raw-signal")
async def ont_get_raw_signal_capabilities(
    run_id: str,
    observed_generation: int,
    representation_preference: Literal["auto", "pod5", "blow5"] = Query("auto"),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Return independent, typed raw-signal readiness for one exact generation."""
    try:
        response = await ont_raw_signal.capabilities(
            session,
            run_id=run_id,
            observed_generation=observed_generation,
            preference=representation_preference,
        )
        return response
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown ONT run generation") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

@router.post("/runs/{run_id}/generations/{observed_generation}/raw-signal/external", status_code=201)
async def ont_register_external_raw_signal(
    run_id: str,
    observed_generation: int,
    request: OntRawSignalExternalRegisterRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Register external native evidence through opaque tracked input IDs."""
    try:
        result = await ont_raw_signal.register_external_source(
            session,
            run_id=run_id,
            observed_generation=observed_generation,
            format=request.format,
            input_file_id=request.input_file_id,
            index_input_file_id=request.index_input_file_id,
            source_fidelity=request.source_fidelity,
        )
        await session.commit()
        return result
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="run generation or tracked input not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

@router.post("/runs/{run_id}/generations/{observed_generation}/raw-signal/derive-blow5", status_code=202)
async def ont_request_blow5_derivation(
    run_id: str,
    observed_generation: int,
    request: OntRawSignalDerivationRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Create a durable fail-closed derivation request outside the HTTP worker."""
    try:
        result = await ont_raw_signal.request_blow5_derivation(
            session,
            run_id=run_id,
            observed_generation=observed_generation,
            source_representation_id=request.source_representation_id,
            consumer_id=request.consumer_id,
            preference=request.representation_preference,
        )
        await session.commit()
        return result
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown ONT run generation") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

@router.post("/runs/{run_id}/generations/{observed_generation}/raw-signal/waveforms", status_code=202)
async def ont_request_raw_signal_waveform(
    run_id: str,
    observed_generation: int,
    request: OntRawSignalWaveformRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        return await ont_raw_signal.request_waveform_lookup(
            session, run_id=run_id, observed_generation=observed_generation,
            representation_id=request.representation_id, read_id=request.read_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

@router.get("/raw-signal/waveforms/{lookup_id}")
async def ont_get_raw_signal_waveform(
    lookup_id: str,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        return await ont_raw_signal.get_waveform_lookup(session, lookup_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown raw-signal waveform lookup") from exc

@router.get("/raw-signal/sources")
async def ont_list_raw_signal_sources(
    experiment_group: str = Query(min_length=1, max_length=256),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Runs and imported files of one Project that hold raw signal. Reads BMS records only."""
    return {"sources": await ont_raw_signal.list_signal_sources(session, experiment_group=experiment_group)}

@router.get("/runs/{run_id}/generations/{observed_generation}/raw-signal/waveform-lookups")
async def ont_list_raw_signal_waveform_lookups(
    run_id: str, observed_generation: int, session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return {"lookups": await ont_raw_signal.list_waveform_lookups(
        session, run_id=run_id, observed_generation=observed_generation)}

@router.get("/runs/{run_id}/generations/{observed_generation}/raw-signal/{representation_id}/reads")
async def ont_list_raw_signal_reads(
    run_id: str, observed_generation: int, representation_id: str,
    offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=500),
    q: str | None = Query(None, max_length=128, pattern=r"^[A-Za-z0-9_.-]*$"),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Read IDs held by one ready indexed BLOW5, sorted and paged."""
    try:
        return await ont_raw_signal.list_representation_reads(
            session, run_id=run_id, observed_generation=observed_generation,
            representation_id=representation_id, offset=offset, limit=limit, query=q)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown raw-signal file") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

@router.post("/raw-signal/derivations/{job_id}/cancel", status_code=202)
async def ont_cancel_raw_signal_derivation(
    job_id: str,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Request durable cancellation without accepting process or path controls."""
    try:
        return await ont_raw_signal.cancel_derivation(session, job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown raw-signal derivation") from exc
