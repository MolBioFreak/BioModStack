import { useEffect, useMemo } from 'react';
import { isScopedOutputSourceFilter } from '../metricHelpers';
import {
    getDefaultSortDirection,
    savedReviewStatesEqual,
} from '../reviewSortFilterHelpers';
import type {
    ReviewSourceSelectorValue,
    RfReviewSet,
    SavedReviewFilterSet,
    SavedReviewFilterState,
} from '../types';
import type { ResultsCoreState } from './useResultsCoreState';
import type { ResultsJobsState } from './useResultsJobs';
import type { ResultsDesignsState } from './useResultsDesigns';
import type { ResultsTableProjectionState } from './useResultsTableProjection';

export function useResultsFilterActions(core: ResultsCoreState, jobsState: ResultsJobsState, designsState: ResultsDesignsState, tableProjection: ResultsTableProjectionState) {
    const { selectedJobId, setSelectedDesignId, setSelectedDesignIds, setIterationMessage, outputSourceFilter, setOutputSourceFilter, setAntibodySourceFilter, manualOutputSourceSelectionRef, outputSourceSelectionJobRef, sortField, setSortField, sortDir, setSortDir, filterText, setFilterText, selectedBackboneId, setSelectedBackboneId, rfReviewSet, setRfReviewSet, nativeQuery, setNativeQuery, setNativeRetryFilters, plddtMin, setPlddtMin, iptmMin, setIptmMin, ipsaeMin, setIpsaeMin, contactsMin, setContactsMin, targetContactsMin, setTargetContactsMin, binderSizeMin, setBinderSizeMin, binderSizeMax, setBinderSizeMax, cdrH1Min, setCdrH1Min, cdrH1Max, setCdrH1Max, cdrH2Min, setCdrH2Min, cdrH2Max, setCdrH2Max, cdrH3Min, setCdrH3Min, cdrH3Max, setCdrH3Max, rogMin, setRogMin, rogMax, setRogMax, rfdRogMin, setRfdRogMin, rfdRogMax, setRfdRogMax, epitopeMaxDist, setEpitopeMaxDist, targetMaxDist, setTargetMaxDist, setCurrentPage, setAppliedSavedFilterSetId, setFilterDraft } = core;
    const { rfRawCount, rfFilteredCount, savedReviewFilterSets, appliedSavedReviewFilterSet } = jobsState;
    const { isPostRFantibodyReview, nativeResultsAvailable, nativeResults } = designsState;
    const { nativeEnvelope } = tableProjection;
    const handleSort = (field: string) => {
        if (nativeResults) {
            const descriptors = nativeEnvelope?.cohorts[nativeQuery?.cohort_key ?? '']?.metric_descriptors ?? {};
            const metric = field === 'plddt_overall' ? ('complex_plddt' in descriptors ? 'complex_plddt' : 'plddt') : field;
            if (metric in descriptors) {
                setNativeQuery({cohort_key: nativeQuery?.cohort_key, metric_id: metric, unit: descriptors[metric].unit,
                    ...(nativeQuery?.metric_id === metric ? nativeQuery : {}), order: nativeQuery?.order === 'desc' ? 'asc' : 'desc'});
            } else if (field === 'name') {setNativeQuery({...nativeQuery, order: null}); setSortDir(sortDir === 'asc' ? 'desc' : 'asc');}
            else setIterationMessage({kind: 'error', text: 'Choose the owning native cohort and metric in Native controls to order these values.'});
            setCurrentPage(1);
            return;
        }
        const nextSortDir = sortField === field
            ? (sortDir === 'asc' ? 'desc' : 'asc')
            : getDefaultSortDirection(field);
        setCurrentPage(1);
        if (sortField === field) {
            setSortDir(nextSortDir);
        } else {
            setSortField(field);
            setSortDir(nextSortDir);
        }
        setFilterDraft((current) => ({
            ...current,
            sortField: field,
            sortDir: nextSortDir,
        }));
    };

    const currentSavedFilterState = useMemo<SavedReviewFilterState>(() => ({
        native: nativeResults ? nativeQuery : null,
        rf_review_set: rfReviewSet,
        output_source_filter: outputSourceFilter,
        sort_field: sortField,
        sort_dir: sortDir,
        filter_text: filterText,
        selected_backbone_id: selectedBackboneId,
        plddt_min: plddtMin,
        iptm_min: iptmMin,
        ipsae_min: ipsaeMin,
        contacts_min: contactsMin,
        target_contacts_min: targetContactsMin,
        binder_size_min: binderSizeMin,
        binder_size_max: binderSizeMax,
        cdr_h1_min: cdrH1Min,
        cdr_h1_max: cdrH1Max,
        cdr_h2_min: cdrH2Min,
        cdr_h2_max: cdrH2Max,
        cdr_h3_min: cdrH3Min,
        cdr_h3_max: cdrH3Max,
        rog_min: rogMin,
        rog_max: rogMax,
        rfd_rog_min: rfdRogMin,
        rfd_rog_max: rfdRogMax,
        epitope_max_dist: epitopeMaxDist,
        target_max_dist: targetMaxDist,
    }), [
        nativeResults, nativeQuery, rfReviewSet,
        outputSourceFilter,
        sortField,
        sortDir,
        filterText,
        selectedBackboneId,
        plddtMin,
        iptmMin,
        ipsaeMin,
        contactsMin,
        targetContactsMin,
        binderSizeMin,
        binderSizeMax,
        cdrH1Min,
        cdrH1Max,
        cdrH2Min,
        cdrH2Max,
        cdrH3Min,
        cdrH3Max,
        rogMin,
        rogMax,
        rfdRogMin,
        rfdRogMax,
        epitopeMaxDist,
        targetMaxDist,
    ]);
    useEffect(() => {
        if (!appliedSavedReviewFilterSet) return;
        if (!savedReviewStatesEqual(appliedSavedReviewFilterSet.filter_state, currentSavedFilterState)) {
            setAppliedSavedFilterSetId(null);
        }
    }, [appliedSavedReviewFilterSet, currentSavedFilterState, setAppliedSavedFilterSetId]);

    const applySavedReviewFilterSet = (filterSet: SavedReviewFilterSet) => {
        setNativeRetryFilters(null);
        const nextState = filterSet.filter_state || {};
        setNativeQuery(nextState.native ?? null);
        const nextSortField = typeof nextState.sort_field === 'string' && nextState.sort_field.trim()
            ? nextState.sort_field
            : 'name';
        const nextSortDir = nextState.sort_dir === 'desc' ? 'desc' : 'asc';
        const nextRfReviewSet = nextState.rf_review_set === 'raw' ? 'raw'
            : nextState.native != null && nextState.rf_review_set == null ? null : 'filtered';
        const nextOutputSourceFilter = ((typeof nextState.output_source_filter === 'string' && isScopedOutputSourceFilter(nextState.output_source_filter))
            || nextState.output_source_filter === 'all')
            ? nextState.output_source_filter
            : 'all';
        const nextBackboneId = typeof nextState.selected_backbone_id === 'number' && Number.isFinite(nextState.selected_backbone_id)
            ? nextState.selected_backbone_id
            : null;

        setRfReviewSet(nextRfReviewSet);
        manualOutputSourceSelectionRef.current = true;
        outputSourceSelectionJobRef.current = selectedJobId || null;
        setOutputSourceFilter(nextOutputSourceFilter);
        setAntibodySourceFilter(nextOutputSourceFilter);
        setSortField(nextSortField);
        setSortDir(nextSortDir);
        setFilterText(typeof nextState.filter_text === 'string' ? nextState.filter_text : '');
        setSelectedBackboneId(nextBackboneId);
        setSelectedDesignId('');
        setPlddtMin(typeof nextState.plddt_min === 'number' ? nextState.plddt_min : 0);
        setIptmMin(typeof nextState.iptm_min === 'number' ? nextState.iptm_min : 0);
        setIpsaeMin(typeof nextState.ipsae_min === 'number' ? nextState.ipsae_min : 0);
        setContactsMin(typeof nextState.contacts_min === 'number' ? nextState.contacts_min : 0);
        setTargetContactsMin(typeof nextState.target_contacts_min === 'number' ? nextState.target_contacts_min : 0);
        setBinderSizeMin(typeof nextState.binder_size_min === 'string' ? nextState.binder_size_min : '');
        setBinderSizeMax(typeof nextState.binder_size_max === 'string' ? nextState.binder_size_max : '');
        setCdrH1Min(typeof nextState.cdr_h1_min === 'string' ? nextState.cdr_h1_min : '');
        setCdrH1Max(typeof nextState.cdr_h1_max === 'string' ? nextState.cdr_h1_max : '');
        setCdrH2Min(typeof nextState.cdr_h2_min === 'string' ? nextState.cdr_h2_min : '');
        setCdrH2Max(typeof nextState.cdr_h2_max === 'string' ? nextState.cdr_h2_max : '');
        setCdrH3Min(typeof nextState.cdr_h3_min === 'string' ? nextState.cdr_h3_min : '');
        setCdrH3Max(typeof nextState.cdr_h3_max === 'string' ? nextState.cdr_h3_max : '');
        setRogMin(typeof nextState.rog_min === 'string' ? nextState.rog_min : '');
        setRogMax(typeof nextState.rog_max === 'string' ? nextState.rog_max : '');
        setRfdRogMin(typeof nextState.rfd_rog_min === 'string' ? nextState.rfd_rog_min : '');
        setRfdRogMax(typeof nextState.rfd_rog_max === 'string' ? nextState.rfd_rog_max : '');
        setEpitopeMaxDist(typeof nextState.epitope_max_dist === 'string' ? nextState.epitope_max_dist : '');
        setTargetMaxDist(typeof nextState.target_max_dist === 'string' ? nextState.target_max_dist : '');
        setFilterDraft({
            sortField: nextSortField,
            sortDir: nextSortDir,
            plddtMin: typeof nextState.plddt_min === 'number' ? nextState.plddt_min : 0,
            iptmMin: typeof nextState.iptm_min === 'number' ? nextState.iptm_min : 0,
            ipsaeMin: typeof nextState.ipsae_min === 'number' ? nextState.ipsae_min : 0,
            contactsMin: typeof nextState.contacts_min === 'number' ? nextState.contacts_min : 0,
            targetContactsMin: typeof nextState.target_contacts_min === 'number' ? nextState.target_contacts_min : 0,
            binderSizeMin: typeof nextState.binder_size_min === 'string' ? nextState.binder_size_min : '',
            binderSizeMax: typeof nextState.binder_size_max === 'string' ? nextState.binder_size_max : '',
            cdrH1Min: typeof nextState.cdr_h1_min === 'string' ? nextState.cdr_h1_min : '',
            cdrH1Max: typeof nextState.cdr_h1_max === 'string' ? nextState.cdr_h1_max : '',
            cdrH2Min: typeof nextState.cdr_h2_min === 'string' ? nextState.cdr_h2_min : '',
            cdrH2Max: typeof nextState.cdr_h2_max === 'string' ? nextState.cdr_h2_max : '',
            cdrH3Min: typeof nextState.cdr_h3_min === 'string' ? nextState.cdr_h3_min : '',
            cdrH3Max: typeof nextState.cdr_h3_max === 'string' ? nextState.cdr_h3_max : '',
            rogMin: typeof nextState.rog_min === 'string' ? nextState.rog_min : '',
            rogMax: typeof nextState.rog_max === 'string' ? nextState.rog_max : '',
            rfdRogMin: typeof nextState.rfd_rog_min === 'string' ? nextState.rfd_rog_min : '',
            rfdRogMax: typeof nextState.rfd_rog_max === 'string' ? nextState.rfd_rog_max : '',
            epitopeMaxDist: typeof nextState.epitope_max_dist === 'string' ? nextState.epitope_max_dist : '',
            targetMaxDist: typeof nextState.target_max_dist === 'string' ? nextState.target_max_dist : '',
        });
        setAppliedSavedFilterSetId(filterSet.id);
        if (!nativeResultsAvailable) setSelectedDesignIds([]);
        setCurrentPage(1);
        setIterationMessage({ kind: 'success', text: `Loaded saved dataset '${filterSet.name}'.` });
    };

    const clearReviewSourceSelection = () => {
        setAppliedSavedFilterSetId(null);
        setRfReviewSet(null);
        manualOutputSourceSelectionRef.current = true;
        outputSourceSelectionJobRef.current = selectedJobId || null;
        setOutputSourceFilter('all');
        setAntibodySourceFilter('all');
        setFilterText('');
        setSelectedBackboneId(null);
        setSelectedDesignId('');
        setSelectedDesignIds([]);
        setPlddtMin(0);
        setIptmMin(0);
        setIpsaeMin(0);
        setContactsMin(0);
        setTargetContactsMin(0);
        setBinderSizeMin('');
        setBinderSizeMax('');
        setCdrH1Min('');
        setCdrH1Max('');
        setCdrH2Min('');
        setCdrH2Max('');
        setCdrH3Min('');
        setCdrH3Max('');
        setEpitopeMaxDist('');
        setTargetMaxDist('');
        setRogMin('');
        setRogMax('');
        setRfdRogMin('');
        setRfdRogMax('');
        setFilterDraft((current) => ({
            ...current,
            plddtMin: 0,
            iptmMin: 0,
            ipsaeMin: 0,
            contactsMin: 0,
            targetContactsMin: 0,
            binderSizeMin: '',
            binderSizeMax: '',
            cdrH1Min: '',
            cdrH1Max: '',
            cdrH2Min: '',
            cdrH2Max: '',
            cdrH3Min: '',
            cdrH3Max: '',
            epitopeMaxDist: '',
            targetMaxDist: '',
            rogMin: '',
            rogMax: '',
            rfdRogMin: '',
            rfdRogMax: '',
        }));
        setCurrentPage(1);
        setIterationMessage({ kind: 'success', text: 'Cleared the active review source.' });
    };

    const clearRfaFilters = () => {
        setFilterText('');
        setPlddtMin(0);
        setIptmMin(0);
        setIpsaeMin(0);
        setContactsMin(0);
        setTargetContactsMin(0);
        setBinderSizeMin('');
        setBinderSizeMax('');
        setCdrH1Min('');
        setCdrH1Max('');
        setCdrH2Min('');
        setCdrH2Max('');
        setCdrH3Min('');
        setCdrH3Max('');
        setEpitopeMaxDist('');
        setTargetMaxDist('');
        setRogMin('');
        setRogMax('');
        setRfdRogMin('');
        setRfdRogMax('');
        setFilterDraft((current) => ({
            ...current,
            plddtMin: 0,
            iptmMin: 0,
            ipsaeMin: 0,
            contactsMin: 0,
            targetContactsMin: 0,
            binderSizeMin: '',
            binderSizeMax: '',
            cdrH1Min: '',
            cdrH1Max: '',
            cdrH2Min: '',
            cdrH2Max: '',
            cdrH3Min: '',
            cdrH3Max: '',
            epitopeMaxDist: '',
            targetMaxDist: '',
            rogMin: '',
            rogMax: '',
            rfdRogMin: '',
            rfdRogMax: '',
        }));
        setCurrentPage(1);
    };

    const selectLiveReviewSet = (nextRfReviewSet: RfReviewSet) => {
        setAppliedSavedFilterSetId(null);
        setRfReviewSet(nextRfReviewSet);
        manualOutputSourceSelectionRef.current = true;
        outputSourceSelectionJobRef.current = selectedJobId || null;
        setOutputSourceFilter('all');
        setAntibodySourceFilter('all');
        setFilterText('');
        setSelectedBackboneId(null);
        setSelectedDesignId('');
        setSelectedDesignIds([]);
        setCurrentPage(1);
        clearRfaFilters();
        setIterationMessage({
            kind: 'success',
            text: nextRfReviewSet === 'raw'
                ? `Loaded the live raw RF review set (${rfRawCount.toLocaleString()} outputs).`
                : `Loaded the live screened RF review set (${rfFilteredCount.toLocaleString()} outputs).`,
        });
    };

    const handleReviewSourceSelectionChange = (value: ReviewSourceSelectorValue) => {
        if (!isPostRFantibodyReview) return;
        setIterationMessage(null);
        if (!value) {
            clearReviewSourceSelection();
            return;
        }
        if (value === 'live:raw' || value === 'live:filtered') {
            selectLiveReviewSet(value === 'live:raw' ? 'raw' : 'filtered');
            return;
        }
        if (value.startsWith('saved:')) {
            const filterSetId = value.slice('saved:'.length);
            const filterSet = savedReviewFilterSets.find((entry) => entry.id === filterSetId);
            if (filterSet) {
                applySavedReviewFilterSet(filterSet);
            }
        }
    };

    return { handleSort, currentSavedFilterState, applySavedReviewFilterSet, clearReviewSourceSelection, clearRfaFilters, selectLiveReviewSet, handleReviewSourceSelectionChange };
}

export type ResultsFilterActionsState = ReturnType<typeof useResultsFilterActions>;
