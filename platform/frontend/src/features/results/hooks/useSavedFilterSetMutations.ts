import { useMutation } from '@tanstack/react-query';
import {
    deleteReviewFilterSet,
    fetchDesigns,
    saveReviewFilterSet,
} from '../../../lib/api';
import { inferDesignOutputSource } from '../../../components/designOutputSource';
import { MAX_BULK_SELECTION_DESIGNS } from '../constants';
import { getErrorMessage } from '../metricHelpers';
import { coerceSavedReviewFilterSets } from '../reviewSortFilterHelpers';
import type { SavedReviewFilterState } from '../types';
import type { ResultsCoreState } from './useResultsCoreState';
import type { ResultsDesignsState } from './useResultsDesigns';
import type { ResultsTableProjectionState } from './useResultsTableProjection';
import type { ResultsFilterActionsState } from './useResultsFilterActions';

export function useSavedFilterSetMutations(core: ResultsCoreState, designsState: ResultsDesignsState, tableProjection: ResultsTableProjectionState, filterActions: ResultsFilterActionsState) {
    const { queryClient, selectedJobId, setIterationMessage, outputSourceFilter, setNativeRetryFilters, savedFilterSetName, setSavedFilterSetName, appliedSavedFilterSetId, setAppliedSavedFilterSetId, setSavedReviewFilterSetsOverride } = core;
    const { reviewSelectionRequired, nativeResults, bulkSelectionFilters, designsError, designs, designsFailureReason, designsQueryError } = designsState;
    const { nativeEnvelope } = tableProjection;
    const { currentSavedFilterState, clearReviewSourceSelection } = filterActions;
    const saveFilterSetMutation = useMutation({
        mutationFn: async () => {
            if (!selectedJobId) {
                throw new Error('Select a job before saving a dataset.');
            }
            if (reviewSelectionRequired) {
                throw new Error('Select a live RF review set or saved dataset before saving a dataset.');
            }
            if (nativeResults) {
                // Save the received page on a transport failure, not a fresh successful
                // IDs-only read that would conceal the failed page's coverage.
                const scientific = designsError ? nativeEnvelope
                    : (await fetchDesigns({...bulkSelectionFilters, native_output: 'ids'})).data.scientific;
                if (!scientific) throw new Error('No scalar read received to save.');
                const ids = designsError ? designs.map(design => design.id) : scientific.ids;
                if (!ids) throw new Error('No matching identities received.');
                const {count_exact, unread_ids, unresolved_ids, read_identity, population_count, evaluated_count, matching_count, scope} = scientific;
                const native_snapshot = {count_exact, unread_ids, unresolved_ids, read_identity, population_count, evaluated_count, matching_count, scope,
                    partial: designsError || !count_exact || unread_ids.length > 0 || unresolved_ids.length > 0,
                    ...(designsError ? {transport_error: getErrorMessage(designsQueryError ?? designsFailureReason)} : {}),
                    retry_filters: {...bulkSelectionFilters, limit: undefined, offset: undefined, native_output: undefined}};
                return saveReviewFilterSet(selectedJobId, {
                    name: savedFilterSetName.trim() || undefined, visible_count: ids.length,
                    source_total_count: scientific.population_count, design_ids: ids,
                    filter_state: {...currentSavedFilterState, native_snapshot} as Record<string, unknown>,
                });
            }
            const response = await fetchDesigns(bulkSelectionFilters);
            if (response.data.total > MAX_BULK_SELECTION_DESIGNS) {
                throw new Error(`Filtered result set exceeds ${MAX_BULK_SELECTION_DESIGNS.toLocaleString()} outputs. Narrow the filters first before saving a dataset.`);
            }
            const scopedDesigns = outputSourceFilter === 'all'
                ? response.data.designs
                : response.data.designs.filter((design) => inferDesignOutputSource(design as UntypedApiValue) === outputSourceFilter);
            if (scopedDesigns.length === 0) {
                throw new Error('No outputs matched the current filtered set.');
            }
            return saveReviewFilterSet(selectedJobId, {
                name: savedFilterSetName.trim() || undefined,
                visible_count: scopedDesigns.length,
                source_total_count: scopedDesigns.length,
                design_ids: scopedDesigns.map((design) => design.id),
                filter_state: currentSavedFilterState as Record<string, unknown>,
            });
        },
        onSuccess: (response) => {
            const nextFilterSets = coerceSavedReviewFilterSets(response.data.filter_sets);
            setSavedReviewFilterSetsOverride(nextFilterSets);
            setSavedFilterSetName('');
            const snapshot = (response.data.filter_set.filter_state as SavedReviewFilterState).native_snapshot;
            if (!snapshot?.partial) {setNativeRetryFilters(null); setAppliedSavedFilterSetId(response.data.filter_set.id);}
            setIterationMessage({ kind: 'success', text: snapshot?.partial
                ? `Saved partial snapshot: only ${response.data.filter_set.design_ids?.length ?? 0} received identities. Original scope remains active; Refresh scalar read retries it. Reopen the saved dataset explicitly to view its subset.`
                : response.data.message });
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            queryClient.invalidateQueries({ queryKey: ['jobs', 'include_children'] });
        },
        onError: (error) => {
            setIterationMessage({ kind: 'error', text: getErrorMessage(error) });
        },
    });

    const deleteFilterSetMutation = useMutation({
        mutationFn: async (filterSetId: string) => {
            if (!selectedJobId) {
                throw new Error('Select a job before deleting a saved dataset.');
            }
            return deleteReviewFilterSet(selectedJobId, filterSetId);
        },
        onSuccess: (response, filterSetId) => {
            setSavedReviewFilterSetsOverride(coerceSavedReviewFilterSets(response.data.filter_sets));
            if (appliedSavedFilterSetId === filterSetId) {
                clearReviewSourceSelection();
            } else {
                setIterationMessage({ kind: 'success', text: response.data.message });
            }
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            queryClient.invalidateQueries({ queryKey: ['jobs', 'include_children'] });
        },
        onError: (error) => {
            setIterationMessage({ kind: 'error', text: getErrorMessage(error) });
        },
    });

    return { saveFilterSetMutation, deleteFilterSetMutation };
}

export type SavedFilterSetMutationsState = ReturnType<typeof useSavedFilterSetMutations>;
