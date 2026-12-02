import { useMutation } from '@tanstack/react-query';
import {
    exportNativeResults,
    fetchDesigns,
    type DesignFilters,
} from '../../../lib/api';
import { inferDesignOutputSource } from '../../../components/designOutputSource';
import { MAX_BULK_SELECTION_DESIGNS } from '../constants';
import { getErrorMessage } from '../metricHelpers';
import { buildBoltzgenClusters } from '../boltzgenClusterHelpers';
import type { BoltzgenClusterMode } from '../types';
import type { ResultsCoreState } from './useResultsCoreState';
import type { ResultsDesignsState } from './useResultsDesigns';
import type { ResultsTableProjectionState } from './useResultsTableProjection';

export function useResultsSelectionActions(core: ResultsCoreState, designsState: ResultsDesignsState, tableProjection: ResultsTableProjectionState) {
    const { selectedJobId, selectedDesignIds, setSelectedDesignIds, setIterationMessage, outputSourceFilter, nativeQuery, nativeExportScope } = core;
    const { reviewSelectionRequired, scopedModelId, nativeResults, isReviewStageJob, designQueryFilters, bulkSelectionFilters } = designsState;
    const { visibleDesignIds, parsedTopSelectionCount } = tableProjection;
    const toggleDesignSelection = (designId: string, selected: boolean) => {
        setSelectedDesignIds((current) => {
            const currentSet = new Set(current);
            if (selected) currentSet.add(designId);
            else currentSet.delete(designId);
            return Array.from(currentSet);
        });
    };

    const clearSelectedDesigns = () => {
        setSelectedDesignIds([]);
    };

    const selectVisibleDesigns = () => {
        setSelectedDesignIds((current) => Array.from(new Set([...current, ...visibleDesignIds])));
    };

    const bulkSelectionMutation = useMutation({
        mutationFn: async ({ mode, topN }: { mode: 'all_filtered' | 'top_ranked'; topN?: number }) => {
            if (!selectedJobId) {
                throw new Error('Select a job before building a working set.');
            }
            if (reviewSelectionRequired) {
                throw new Error('Select a live RF review set or saved dataset before building a working set.');
            }
            const response = await fetchDesigns(nativeResults ? {...bulkSelectionFilters, native_output: 'ids'} : bulkSelectionFilters);
            if (nativeResults) {
                const ids = response.data.scientific?.ids;
                if (!ids) throw new Error('Matching identities were not received; selection unchanged.');
                if (mode === 'top_ranked' && !nativeQuery?.order) throw new Error('Choose one native cohort and metric order for Top N.');
                return {ids: mode === 'top_ranked' ? ids.slice(0, Math.max(1, topN || 1)) : ids, partial: !response.data.scientific?.count_exact};
            }
            if (response.data.total > MAX_BULK_SELECTION_DESIGNS) {
                throw new Error(`Filtered result set exceeds ${MAX_BULK_SELECTION_DESIGNS.toLocaleString()} outputs. Narrow the filters first.`);
            }
            const scopedDesigns = outputSourceFilter === 'all'
                ? response.data.designs
                : response.data.designs.filter((design) => inferDesignOutputSource(design as UntypedApiValue) === outputSourceFilter);
            if (mode === 'top_ranked') {
                return {ids: scopedDesigns.slice(0, Math.max(1, topN || 1)).map((design) => design.id), partial: false};
            }
            return {ids: scopedDesigns.map((design) => design.id), partial: false};
        },
        onSuccess: ({ids: designIds, partial}, variables) => {
            setSelectedDesignIds((current) => Array.from(new Set([...current, ...designIds])));
            if (designIds.length === 0) {
                setIterationMessage({ kind: 'error', text: 'No outputs matched the current filtered set.' });
                return;
            }
            const message = partial ? `Added ${designIds.length.toLocaleString()} known matching identities from a partial scalar read; not a complete match set or global Top N.` : variables.mode === 'all_filtered'
                ? `Added ${designIds.length.toLocaleString()} filtered outputs to the antibody refinement set.`
                : `Added the top ${designIds.length.toLocaleString()} filtered outputs to the antibody refinement set.`;
            setIterationMessage({ kind: 'success', text: message });
        },
        onError: (error) => {
            setIterationMessage({ kind: 'error', text: getErrorMessage(error) });
        },
    });

    const clusterSelectionMutation = useMutation({
        mutationFn: async (mode: BoltzgenClusterMode) => {
            if (!selectedJobId) {
                throw new Error('Select a job before clustering a BoltzGen cohort.');
            }
            if (reviewSelectionRequired) {
                throw new Error('Select a live RF review set or saved dataset before clustering outputs.');
            }
            const response = await fetchDesigns(bulkSelectionFilters);
            if (response.data.total > MAX_BULK_SELECTION_DESIGNS) {
                throw new Error(`Filtered result set exceeds ${MAX_BULK_SELECTION_DESIGNS.toLocaleString()} outputs. Narrow the filters first.`);
            }
            const boltzgenDesigns = response.data.designs.filter((design) => inferDesignOutputSource(design as UntypedApiValue) === 'boltzgen');
            if (boltzgenDesigns.length === 0) {
                throw new Error('No BoltzGen outputs matched the current filtered set.');
            }
            const summary = buildBoltzgenClusters(boltzgenDesigns, mode);
            return {
                mode,
                representativeIds: summary.clusters.map((cluster) => cluster.representative.id),
                totalCount: summary.totalCount,
                uniqueCount: summary.uniqueCount,
                duplicateCount: summary.duplicateCount,
                largestClusterSize: summary.largestClusterSize,
            };
        },
        onSuccess: (result) => {
            setSelectedDesignIds((current) => Array.from(new Set([...current, ...result.representativeIds])));
            const clusterLabel = result.mode === 'exact_sequence'
                ? 'exact-sequence'
                : result.mode === 'cdr_h3_exact'
                    ? 'CDR-H3'
                    : result.mode === 'identity_95'
                        ? '95% identity'
                        : '90% identity';
            setIterationMessage({
                kind: 'success',
                text: `Added ${result.uniqueCount.toLocaleString()} / ${result.totalCount.toLocaleString()} BoltzGen reps (${clusterLabel}).`,
            });
        },
        onError: (error) => {
            setIterationMessage({ kind: 'error', text: getErrorMessage(error) });
        },
    });

    const selectAllFilteredDesigns = () => {
        setIterationMessage(null);
        bulkSelectionMutation.mutate({ mode: 'all_filtered' });
    };

    const selectTopRankedDesigns = () => {
        setIterationMessage(null);
        bulkSelectionMutation.mutate({ mode: 'top_ranked', topN: parsedTopSelectionCount });
    };

    const toggleVisibleSelection = (selected: boolean) => {
        if (selected) {
            selectVisibleDesigns();
            return;
        }
        setSelectedDesignIds((current) => current.filter((designId) => !visibleDesignIds.includes(designId)));
    };

    const nativeExportMutation = useMutation({
        mutationFn: async (format: 'csv' | 'json') => {
            const population: DesignFilters = {job_id: selectedJobId, model_id: scopedModelId,
                include_children: !isReviewStageJob, native: {}};
            const filters = nativeExportScope === 'matching' ? designQueryFilters
                : nativeExportScope === 'selected' ? {native: {}, design_ids: selectedDesignIds, include_children: true} : population;
            const response = await exportNativeResults(filters, format);
            const url = URL.createObjectURL(response.data);
            const link = document.createElement('a'); link.href = url;
            const partial = String(response.headers['content-disposition']).includes('partial');
            link.download = `native-results-${nativeExportScope}${partial ? '-partial' : ''}.${format}`; link.click(); URL.revokeObjectURL(url);
        },
        onError: error => setIterationMessage({kind: 'error', text: getErrorMessage(error)}),
    });

    const exportFasta = (mode: 'binder' | 'cdr') => {
        if (!selectedJobId) return;
        const url = `/api/designs/export/fasta?job_id=${encodeURIComponent(selectedJobId)}&mode=${mode}`;
        const a = document.createElement('a');
        a.href = url;
        a.download = '';
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
    };

    return { toggleDesignSelection, clearSelectedDesigns, selectVisibleDesigns, bulkSelectionMutation, clusterSelectionMutation, selectAllFilteredDesigns, selectTopRankedDesigns, toggleVisibleSelection, nativeExportMutation, exportFasta };
}

export type ResultsSelectionActionsState = ReturnType<typeof useResultsSelectionActions>;
