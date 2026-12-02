import { useQuery } from '@tanstack/react-query';
import { fetchDesignAnalysis } from '../../../lib/api';
import { jobPollingInterval } from '../../../lib/queryPolling';

// Overview cards consume persisted counts, not residue/document payloads. Historical
// summaries lacking those fields retain the full reader rather than inventing values.
export const useOverviewAnalysis = <T,>(
    designId: string | null,
    analysisType: string,
    enabled: boolean,
    overview: boolean,
    summaryFields: string[],
    params?: Record<string, unknown>,
    summaryKeys: string[] = [],
) => {
    const summary = useQuery({
        queryKey: ['design-analysis', analysisType, designId, 'summary'],
        queryFn: () => fetchDesignAnalysis<T>(designId!, analysisType, { ...params, include_result: false }).then(response => response.data),
        enabled: enabled && overview,
        staleTime: analysisType === 'structure_summary' ? 0 : 60000,
        refetchInterval: (query) => {
            const status = query.state.data?.status;
            return status === 'queued' || status === 'running' ? jobPollingInterval(1500, query) : false;
        },
    });
    const needsHistoricalDetail = summary.data?.status === 'completed'
        && (summaryFields.some(field => typeof summary.data?.summary?.[field] !== 'number')
            || summaryKeys.some(field => !Object.prototype.hasOwnProperty.call(summary.data?.summary, field)));
    const full = useQuery({
        queryKey: ['design-analysis', analysisType, designId],
        queryFn: () => fetchDesignAnalysis<T>(designId!, analysisType, params).then(response => response.data),
        enabled: enabled && (!overview || needsHistoricalDetail),
        staleTime: analysisType === 'structure_summary' ? 0 : 60000,
        refetchInterval: (query) => {
            const status = query.state.data?.status;
            return status === 'queued' || status === 'running' ? jobPollingInterval(1500, query) : false;
        },
    });
    return overview
        ? needsHistoricalDetail ? { ...full, data: full.data ?? summary.data } : summary
        : full;
};
