import { useMemo } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
    fetchDesignAnalysis,
    triggerDesignAnalysis,
    type ChainMetric,
    type Design,
    type PAEData,
    type PersistedAnalysisRun,
} from '../../lib/api';
import { jobPollingInterval } from '../../lib/queryPolling';
import { isAnalyzerAvailable, supportsAnalyzer } from '../../lib/resultCapabilities';

export interface ChainRegion {
    id: string;
    label: string;
    type: ChainMetric['type'];
    start: number;
    end: number;
    color: string;
}

function formatRunStatusCopy(status: string): string {
    if (status === 'completed') return 'Cached';
    if (status === 'running') return 'Running';
    if (status === 'queued') return 'Queued';
    if (status === 'failed') return 'Failed';
    return 'Not computed';
}

export function useDesignStructuralAnalysis(activeDesignId: string, activeDesign: Design | null) {
    const queryClient = useQueryClient();
    const supportsChainMetrics = supportsAnalyzer(activeDesign, 'chain_metrics');
    const supportsPaeMatrix = supportsAnalyzer(activeDesign, 'pae_matrix');
    const canRunChainMetrics = isAnalyzerAvailable(activeDesign, 'chain_metrics');
    const canRunPaeMatrix = isAnalyzerAvailable(activeDesign, 'pae_matrix');

    const { data: chainMetricsRun } = useQuery({
        queryKey: ['analytics-chain-metrics', activeDesignId],
        queryFn: () => fetchDesignAnalysis<Record<string, ChainMetric>>(activeDesignId, 'chain_metrics').then((response) => response.data),
        enabled: !!activeDesignId && canRunChainMetrics,
        staleTime: 60_000,
        refetchInterval: (query) => {
            const status = (query.state.data as PersistedAnalysisRun<Record<string, ChainMetric>> | null | undefined)?.status;
            return status === 'queued' || status === 'running' ? jobPollingInterval(1500, query) : false;
        },
    });
    const chainMetrics = chainMetricsRun?.status === 'completed'
        ? (chainMetricsRun.result as Record<string, ChainMetric> | null)
        : null;
    const runChainMetrics = useMutation({
        mutationFn: async () => {
            if (!activeDesignId || !canRunChainMetrics) throw new Error('Chain metrics are unavailable for this review profile');
            const response = await triggerDesignAnalysis<Record<string, ChainMetric>>(activeDesignId, 'chain_metrics');
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['analytics-chain-metrics', activeDesignId] });
        },
    });
    const chainLoading = runChainMetrics.isPending
        || chainMetricsRun?.status === 'queued'
        || chainMetricsRun?.status === 'running';
    const chainMetricsStatusCopy = formatRunStatusCopy(chainMetricsRun?.status ?? 'missing');

    const { data: paeRun } = useQuery({
        queryKey: ['analytics-pae-data', activeDesignId],
        queryFn: () => fetchDesignAnalysis<PAEData>(activeDesignId, 'pae_matrix', { max_size: 200 }).then((response) => response.data),
        enabled: !!activeDesignId && canRunPaeMatrix,
        staleTime: 60_000,
        refetchInterval: (query) => {
            const status = (query.state.data as PersistedAnalysisRun<PAEData> | null | undefined)?.status;
            return status === 'queued' || status === 'running' ? jobPollingInterval(1500, query) : false;
        },
    });
    const paeMatrix = paeRun?.status === 'completed'
        ? (paeRun.result as PAEData | null)
        : null;
    const runPaeMatrix = useMutation({
        mutationFn: async () => {
            if (!activeDesignId || !canRunPaeMatrix) throw new Error('PAE matrix is unavailable for this review profile');
            const response = await triggerDesignAnalysis<PAEData>(activeDesignId, 'pae_matrix', { max_size: 200 });
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['analytics-pae-data', activeDesignId] });
        },
    });
    const paeLoading = runPaeMatrix.isPending
        || paeRun?.status === 'queued'
        || paeRun?.status === 'running';
    const paeStatusCopy = formatRunStatusCopy(paeRun?.status ?? 'missing');

    const chainRegions = useMemo<ChainRegion[]>(() => {
        if (!chainMetrics) return [];

        const ordered = Object.entries(chainMetrics)
            .filter(([, metric]) => metric.type !== 'ligand')
            .sort(([leftId, leftMetric], [rightId, rightMetric]) => {
                const order: Record<string, number> = { protein: 0, dna: 1, rna: 2, ligand: 3 };
                return (order[leftMetric.type] ?? 4) - (order[rightMetric.type] ?? 4) || leftId.localeCompare(rightId);
            });

        let cursor = 0;
        return ordered.map(([chainId, metric], index) => {
            const start = cursor;
            cursor += metric.length;
            const colors = ['#60a5fa', '#2dd4bf', '#f59e0b', '#a78bfa'];
            return {
                id: chainId,
                label: `Chain ${chainId}`,
                type: metric.type,
                start,
                end: cursor,
                color: colors[index % colors.length],
            };
        });
    }, [chainMetrics]);

    return {
        supportsChainMetrics,
        supportsPaeMatrix,
        chainMetricsRun,
        chainMetrics,
        runChainMetrics,
        chainLoading,
        chainMetricsStatusCopy,
        paeRun,
        paeMatrix,
        runPaeMatrix,
        paeLoading,
        paeStatusCopy,
        chainRegions,
    };
}
