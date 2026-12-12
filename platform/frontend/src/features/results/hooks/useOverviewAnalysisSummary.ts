import { useCallback, useMemo } from 'react';
import {
    buildOverviewAnalysisItems,
    buildStructureViewerAnalyses,
} from '../analysisSummaryBuilders';
import { formatApiErrorMessage } from '../metricHelpers';
import type { ResultsCoreState } from './useResultsCoreState';
import type { ResultsDesignsState } from './useResultsDesigns';
import type { DesignAnalysisQueriesState } from './useDesignAnalysisQueries';

export function useOverviewAnalysisSummary(core: ResultsCoreState, designsState: ResultsDesignsState, analysisQueries: DesignAnalysisQueriesState) {
    const { selectedDesignId, setOverviewAnalysisActionErrors } = core;
    const { selectedDesignSupportsStructureSummary, selectedDesignSupportsAntibodyAnalyzer, selectedDesignSupportsChainMetrics, selectedDesignSupportsIpsae, selectedDesignSupportsPaeMatrix, selectedDesignSupportsContactMap, selectedDesignCanRunStructureSummary, selectedDesignCanRunAntibodyAnalysis, selectedDesignCanRunChainMetrics, selectedDesignCanRunSequenceAnalysis, selectedDesignCanRunIpsae, selectedDesignCanRunPaeMatrix, selectedDesignCanRunContactMap } = designsState;
    const { structureAnalysis, runStructureAnalysis, structureAnalysisBusy, antibodyData, runAntibodyAnalysis, antibodyAnalysisBusy, chainMetricsAnalysis, runChainMetricsAnalysis, chainMetricsAnalysisBusy, fampnnPsceProfileAnalysis, fampnnPsceProfileAnalysisBusy, ipsaeAnalysis, runIpsaeAnalysis, ipsaeAnalysisBusy, paeMatrixSummary, paeMatrixAnalysis, runPaeMatrixAnalysis, paeMatrixAnalysisBusy, contactMapAnalysis, runContactMapAnalysis, contactMapAnalysisBusy, onRunChainMetricsAnalysis, onRunFampnnPsceProfileAnalysis, onRunPaeMatrixAnalysis, onRunIpsaeAnalysis, onRunContactMapAnalysis, onRunStructureSummaryAnalysis, structureAnalysisRun, structureAnalysisQueryError, antibodyAnalysisRun, antibodyAnalysisQueryError, chainMetricsAnalysisRun, chainMetricsAnalysisQueryError, fampnnPsceProfileAnalysisRun, ipsaeAnalysisRun, ipsaeAnalysisQueryError, paeMatrixAnalysisRun, paeMatrixAnalysisQueryError, contactMapAnalysisRun, contactMapAnalysisQueryError, chainPairIptmData, chainPairIptmLoading } = analysisQueries;
    const structureViewerAnalyses = useMemo(
        () => buildStructureViewerAnalyses({
            selectedDesignId,
            structureAnalysisRun,
            structureAnalysis,
            selectedDesignCanRunStructureSummary,
            onRunStructureSummaryAnalysis,
            structureAnalysisBusy,
            chainMetricsAnalysisRun,
            chainMetricsAnalysis,
            selectedDesignCanRunChainMetrics,
            onRunChainMetricsAnalysis,
            chainMetricsAnalysisBusy,
            fampnnPsceProfileAnalysisRun,
            fampnnPsceProfileAnalysis,
            selectedDesignCanRunSequenceAnalysis,
            onRunFampnnPsceProfileAnalysis,
            fampnnPsceProfileAnalysisBusy,
            paeMatrixAnalysisRun,
            paeMatrixAnalysis,
            selectedDesignCanRunPaeMatrix,
            onRunPaeMatrixAnalysis,
            paeMatrixAnalysisBusy,
            ipsaeAnalysisRun,
            ipsaeAnalysis,
            selectedDesignCanRunIpsae,
            onRunIpsaeAnalysis,
            ipsaeAnalysisBusy,
            contactMapAnalysisRun,
            contactMapAnalysis,
            selectedDesignCanRunContactMap,
            onRunContactMapAnalysis,
            contactMapAnalysisBusy,
            chainPairIptmData,
            chainPairIptmLoading,
        }),
        [
            chainMetricsAnalysis, chainMetricsAnalysisBusy, chainMetricsAnalysisRun,
            chainPairIptmData, chainPairIptmLoading,
            contactMapAnalysis, contactMapAnalysisBusy, contactMapAnalysisRun,
            fampnnPsceProfileAnalysis, fampnnPsceProfileAnalysisBusy, fampnnPsceProfileAnalysisRun,
            ipsaeAnalysis, ipsaeAnalysisBusy, ipsaeAnalysisRun,
            onRunChainMetricsAnalysis, onRunContactMapAnalysis, onRunFampnnPsceProfileAnalysis,
            onRunIpsaeAnalysis, onRunPaeMatrixAnalysis, onRunStructureSummaryAnalysis,
            paeMatrixAnalysis, paeMatrixAnalysisBusy, paeMatrixAnalysisRun,
            selectedDesignId, selectedDesignCanRunChainMetrics, selectedDesignCanRunContactMap,
            selectedDesignCanRunIpsae, selectedDesignCanRunPaeMatrix,
            selectedDesignCanRunSequenceAnalysis, selectedDesignCanRunStructureSummary,
            structureAnalysis, structureAnalysisBusy, structureAnalysisRun,
        ],
    );

    // Antibody selections for Molstar are sourced from backend-issued chain/range overlays.
    // Do not synthesize them from parent workflow hints.
    const antibodySelections = useMemo(() => {
        const overlaySelections = antibodyData?.overlay_selections;
        if (!overlaySelections?.length) return undefined;

        const regionColors: Record<string, { r: number; g: number; b: number }> = {
            H1: { r: 255, g: 50, b: 50 },
            H2: { r: 50, g: 255, b: 50 },
            H3: { r: 50, g: 100, b: 255 },
            L1: { r: 255, g: 255, b: 50 },
            L2: { r: 50, g: 255, b: 255 },
            L3: { r: 255, g: 50, b: 255 },
        };

        return overlaySelections.map((selection) => ({
            chain_id: selection.chain_id,
            start_residue_number: selection.start_residue_number,
            end_residue_number: selection.end_residue_number,
            color: regionColors[selection.region] ?? { r: 148, g: 163, b: 184 },
        }));
    }, [antibodyData?.overlay_selections]);

    const overviewAnalysisItems = useMemo(
        () => buildOverviewAnalysisItems({
            selectedDesignSupportsStructureSummary,
            selectedDesignCanRunStructureSummary,
            structureAnalysisRun,
            structureAnalysisQueryError,
            structureAnalysisBusy,
            structureAnalysis,
            runStructureAnalysis: () => runStructureAnalysis.mutateAsync(),
            selectedDesignSupportsAntibodyAnalyzer,
            selectedDesignCanRunAntibodyAnalysis,
            antibodyAnalysisRun,
            antibodyAnalysisQueryError,
            antibodyAnalysisBusy,
            antibodyData,
            runAntibodyAnalysis: () => runAntibodyAnalysis.mutateAsync(),
            selectedDesignSupportsChainMetrics,
            selectedDesignCanRunChainMetrics,
            chainMetricsAnalysisRun,
            chainMetricsAnalysisQueryError,
            chainMetricsAnalysisBusy,
            chainMetricsAnalysis,
            runChainMetricsAnalysis: () => runChainMetricsAnalysis.mutateAsync(),
            selectedDesignSupportsIpsae,
            selectedDesignCanRunIpsae,
            ipsaeAnalysisRun,
            ipsaeAnalysisQueryError,
            ipsaeAnalysisBusy,
            ipsaeAnalysis,
            runIpsaeAnalysis: () => runIpsaeAnalysis.mutateAsync(),
            selectedDesignSupportsPaeMatrix,
            selectedDesignCanRunPaeMatrix,
            paeMatrixAnalysisRun,
            paeMatrixAnalysisQueryError,
            paeMatrixAnalysisBusy,
            paeMatrixSummary,
            runPaeMatrixAnalysis: () => runPaeMatrixAnalysis.mutateAsync(),
            selectedDesignSupportsContactMap,
            selectedDesignCanRunContactMap,
            contactMapAnalysisRun,
            contactMapAnalysisQueryError,
            contactMapAnalysisBusy,
            contactMapAnalysis,
            runContactMapAnalysis: () => runContactMapAnalysis.mutateAsync(),
        }),
        [structureAnalysisRun, structureAnalysisQueryError, structureAnalysisBusy, structureAnalysis, antibodyAnalysisRun, antibodyAnalysisQueryError, antibodyAnalysisBusy, antibodyData, chainMetricsAnalysisRun, chainMetricsAnalysisQueryError, chainMetricsAnalysisBusy, chainMetricsAnalysis, ipsaeAnalysisRun, ipsaeAnalysisQueryError, ipsaeAnalysisBusy, ipsaeAnalysis, paeMatrixAnalysisRun, paeMatrixAnalysisQueryError, paeMatrixAnalysisBusy, paeMatrixSummary, contactMapAnalysisRun, contactMapAnalysisQueryError, contactMapAnalysisBusy, contactMapAnalysis, selectedDesignCanRunAntibodyAnalysis, selectedDesignCanRunChainMetrics, selectedDesignCanRunContactMap, selectedDesignCanRunIpsae, selectedDesignCanRunPaeMatrix, selectedDesignCanRunStructureSummary, selectedDesignSupportsAntibodyAnalyzer, selectedDesignSupportsChainMetrics, selectedDesignSupportsContactMap, selectedDesignSupportsIpsae, selectedDesignSupportsPaeMatrix, selectedDesignSupportsStructureSummary, runStructureAnalysis, runAntibodyAnalysis, runChainMetricsAnalysis, runIpsaeAnalysis, runPaeMatrixAnalysis, runContactMapAnalysis],
    );
    const overviewAnalysisCounts = useMemo(() => {
        if (!selectedDesignId) {
            return { cached: 0, running: 0, missing: 0, attention: 0 };
        }
        return overviewAnalysisItems.reduce((acc, item) => {
            if (item.status === 'completed') acc.cached += 1;
            else if (item.status === 'running' || item.status === 'queued') acc.running += 1;
            else if (item.status === 'failed' || item.status === 'stale' || item.status === 'cancelled') acc.attention += 1;
            else acc.missing += 1;
            return acc;
        }, { cached: 0, running: 0, missing: 0, attention: 0 });
    }, [overviewAnalysisItems, selectedDesignId]);
    const runMissingOverviewAnalyses = useCallback(async () => {
        if (!selectedDesignId) return;
        const pendingItems = overviewAnalysisItems.filter((item) => (
            !item.unavailableReason
            && (item.status === 'missing'
                || item.status === 'failed'
                || item.status === 'stale'
                || item.status === 'cancelled')
        ));
        if (!pendingItems.length) return;
        setOverviewAnalysisActionErrors((current) => {
            const next = { ...current };
            pendingItems.forEach((item) => {
                delete next[item.key];
            });
            return next;
        });
        const results = await Promise.allSettled(pendingItems.map((item) => item.run()));
        setOverviewAnalysisActionErrors((current) => {
            const next = { ...current };
            results.forEach((result, index) => {
                const item = pendingItems[index];
                if (result.status === 'rejected') {
                    next[item.key] = formatApiErrorMessage(result.reason);
                } else {
                    delete next[item.key];
                }
            });
            return next;
        });
    }, [overviewAnalysisItems, selectedDesignId, setOverviewAnalysisActionErrors]);
    const runOverviewAnalysisItem = useCallback(async (item: typeof overviewAnalysisItems[number]) => {
        if (!selectedDesignId || item.busy || item.unavailableReason) return;
        setOverviewAnalysisActionErrors((current) => {
            const next = { ...current };
            delete next[item.key];
            return next;
        });
        try {
            await item.run();
        } catch (error) {
            setOverviewAnalysisActionErrors((current) => ({
                ...current,
                [item.key]: formatApiErrorMessage(error),
            }));
        }
    }, [selectedDesignId, setOverviewAnalysisActionErrors]);
    return { structureViewerAnalyses, antibodySelections, overviewAnalysisItems, overviewAnalysisCounts, runMissingOverviewAnalyses, runOverviewAnalysisItem };
}

export type OverviewAnalysisSummaryState = ReturnType<typeof useOverviewAnalysisSummary>;
