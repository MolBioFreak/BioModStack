"""Standalone FastAPI router for the BMS Advanced Protein Statistics Pack."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_session
from experiment_database import get_experiment_session
from services.protein_advanced_stats import (
    CalibrationScreeningRequest,
    CalibrationScreeningResponse,
    CapabilitiesResponse,
    EnsembleInferenceRequest,
    EnsembleInferenceResponse,
    FactorialMatrixRequest,
    FactorialMatrixResponse,
    PairedCompareRequest,
    PairedCompareResponse,
    ProteinStatsInputError,
    ProteinStatsNotFoundError,
    SuggestFactorTableRequest,
    SuggestFactorTableResponse,
    discover_capabilities,
    run_calibration_screening,
    run_ensemble_inference,
    run_factorial_matrix,
    run_paired_compare,
    suggest_factor_table,
)
from services.project_cohort_stats import (
    CohortGroupCompareRequest,
    CohortGroupCompareResponse,
    run_cohort_group_compare,
)
from services.stats_toolkit_client import StatsToolkitClient, get_stats_toolkit_client

router = APIRouter(prefix="/api/analytics/protein-stats", tags=["analytics"])


def get_toolkit_client() -> StatsToolkitClient:
    """FastAPI dependency returning a configured StatsToolkitClient."""
    return get_stats_toolkit_client()


@router.get("/capabilities", response_model=CapabilitiesResponse)
async def get_protein_stats_capabilities(
    client: StatsToolkitClient = Depends(get_toolkit_client),
) -> CapabilitiesResponse:
    """Report live Stats Toolkit readiness and protein-stats tool availability."""
    return await asyncio.to_thread(discover_capabilities, client)


@router.post("/ensemble-inference", response_model=EnsembleInferenceResponse)
async def post_ensemble_inference(
    req: EnsembleInferenceRequest,
    session: AsyncSession = Depends(get_session),
    client: StatsToolkitClient = Depends(get_toolkit_client),
) -> EnsembleInferenceResponse:
    """Run clustered mixed-effects, bootstrap CI, permutation, distribution, and BH-FDR inference."""
    try:
        return await run_ensemble_inference(session, req, client=client)
    except ProteinStatsNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProteinStatsInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/paired-compare", response_model=PairedCompareResponse)
async def post_paired_compare(
    req: PairedCompareRequest,
    session: AsyncSession = Depends(get_session),
    client: StatsToolkitClient = Depends(get_toolkit_client),
) -> PairedCompareResponse:
    """Run paired Wilcoxon signed-rank, paired t-test, and delta bootstrap CI."""
    try:
        return await run_paired_compare(session, req, client=client)
    except ProteinStatsNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProteinStatsInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/calibration-screening", response_model=CalibrationScreeningResponse)
async def post_calibration_screening(
    req: CalibrationScreeningRequest,
    session: AsyncSession = Depends(get_session),
    client: StatsToolkitClient = Depends(get_toolkit_client),
) -> CalibrationScreeningResponse:
    """Run ROC/PR leaderboard, hypergeometric enrichment, logistic, and robust linear calibration."""
    try:
        return await run_calibration_screening(session, req, client=client)
    except ProteinStatsNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProteinStatsInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/factorial-matrix", response_model=FactorialMatrixResponse)
async def post_factorial_matrix(
    req: FactorialMatrixRequest,
    session: AsyncSession = Depends(get_session),
    client: StatsToolkitClient = Depends(get_toolkit_client),
) -> FactorialMatrixResponse:
    """Run factorial matrix summaries, factorial ANOVA, PCA, clustering, and Mann-Whitney contrasts."""
    try:
        return await run_factorial_matrix(session, req, client=client)
    except ProteinStatsNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProteinStatsInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@router.post("/suggest-factor-table", response_model=SuggestFactorTableResponse)
async def post_suggest_factor_table(
    req: SuggestFactorTableRequest,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
) -> SuggestFactorTableResponse:
    """Auto-suggest a 2-factor factorial table read-only from project job metadata."""
    try:
        return await suggest_factor_table(
            session, req, experiment_session=experiment_session
        )
    except ProteinStatsNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProteinStatsInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/cohort-group-compare", response_model=CohortGroupCompareResponse)
async def post_cohort_group_compare(
    req: CohortGroupCompareRequest,
    session: AsyncSession = Depends(get_session),
    client: StatsToolkitClient = Depends(get_toolkit_client),
) -> CohortGroupCompareResponse:
    """Run Stats Toolkit group/paired/biophysical comparison + PCA + correlation across large project cohorts."""
    try:
        return await run_cohort_group_compare(session, req, client=client)
    except ProteinStatsNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProteinStatsInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
