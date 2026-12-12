import { useCallback, useEffect, useMemo } from 'react';
import { hashKey, useQuery } from '@tanstack/react-query';
import {
    fetchBackboneSummary,
    fetchDesignById,
    fetchDesigns,
    type DesignFilters,
    type DesignSortField,
} from '../../../lib/api';
import type { AnalysisLens } from '../../../components/designOutputSource';
import {
    getClientDerivedResultsPolicy,
    shouldFetchBackboneSummary,
} from '../../../lib/clientDerivedResultsPolicy';
import {
    getReviewColumnCapabilities,
    getUnsupportedResultReason,
    getVisibleReviewTabs,
    isAnalyzerAvailable,
    isUnsupportedResult,
    supportsAnalyzer,
    supportsViewerCapability,
} from '../../../lib/resultCapabilities';
import { isNativeBinderGeneration } from '../../../lib/nativeBinderResults';
import { nativeSequenceResultKind } from '../../../components/NativeSequenceResults';
import {
    updateWorkflowResultViewSearch,
    type WorkflowResultModel,
} from '../../../components/frustratometer/frustratometerResultSurface';
import { buildWorkflowModelResults } from '../../../components/frustratometer/frustratometerWorkflowModelResults';
import {
    CLIENT_RENDER_SORT_FIELDS,
    MAX_BULK_SELECTION_DESIGNS,
    REVIEW_TAB_DEFINITIONS,
    SERVER_SORT_FIELDS,
    SORT_OPTIONS,
    STRUCTURE_PREDICTION_MODELS,
} from '../constants';
import type { ReviewSourceSelectorValue, TabId } from '../types';
import {
    coerceGateBackboneSummary,
    compareDesignsByField,
    getAuthoritativeDesignLens,
    isPostRfantibodyStage,
    isStageReviewJob,
    isTableColumnSortable,
    sanitizeDesignForReview,
} from '../reviewSortFilterHelpers';
import { buildReviewBackboneRows } from '../overviewStatsBuilders';
import type { ResultsCoreState } from './useResultsCoreState';
import type { ResultsJobsState } from './useResultsJobs';

export function useResultsDesigns(core: ResultsCoreState, jobsState: ResultsJobsState) {
    const { navigate, location, queryClient, selectedJobId, activeTab, setActiveTab, requestedDesignId, exactJobScope, setSelectedDesignId, selectedDesignId, internalDesignSelection, outputSourceFilter, resultSetFilter, sortField, sortDir, filterText, selectedBackboneId, setSelectedBackboneId, rfReviewSet, nativeQuery, setNativeQuery, nativeRetryFilters, setNativeRetryFilters, plddtMin, iptmMin, ipsaeMin, contactsMin, targetContactsMin, binderSizeMin, binderSizeMax, cdrH1Min, cdrH1Max, cdrH2Min, cdrH2Max, cdrH3Min, cdrH3Max, rogMin, rogMax, rfdRogMin, rfdRogMax, epitopeMaxDist, targetMaxDist, pageSize, currentPage, setCurrentPage } = core;
    const { activeJob, primaryResultModelId, frustratometerSurfaceAvailable, isAntibodyContext, showReviewWorkingSetPanel, appliedSavedReviewFilterSet, resultSurface } = jobsState;
    const rogMinValue = rogMin.trim() === '' ? undefined : Number(rogMin);
    const rogMaxValue = rogMax.trim() === '' ? undefined : Number(rogMax);
    const rfdRogMinValue = rfdRogMin.trim() === '' ? undefined : Number(rfdRogMin);
    const rfdRogMaxValue = rfdRogMax.trim() === '' ? undefined : Number(rfdRogMax);
    const binderSizeMinValue = binderSizeMin.trim() === '' ? undefined : Number(binderSizeMin);
    const binderSizeMaxValue = binderSizeMax.trim() === '' ? undefined : Number(binderSizeMax);
    const cdrH1MinValue = cdrH1Min.trim() === '' ? undefined : Number(cdrH1Min);
    const cdrH1MaxValue = cdrH1Max.trim() === '' ? undefined : Number(cdrH1Max);
    const cdrH2MinValue = cdrH2Min.trim() === '' ? undefined : Number(cdrH2Min);
    const cdrH2MaxValue = cdrH2Max.trim() === '' ? undefined : Number(cdrH2Max);
    const cdrH3MinValue = cdrH3Min.trim() === '' ? undefined : Number(cdrH3Min);
    const cdrH3MaxValue = cdrH3Max.trim() === '' ? undefined : Number(cdrH3Max);
    const epitopeMaxDistValue = epitopeMaxDist.trim() === '' ? undefined : Number(epitopeMaxDist);
    const targetMaxDistValue = targetMaxDist.trim() === '' ? undefined : Number(targetMaxDist);
    const useClientRenderedValueSort = CLIENT_RENDER_SORT_FIELDS.has(sortField);
    const apiSortField = SERVER_SORT_FIELDS.has(sortField as DesignSortField) && !useClientRenderedValueSort
        ? sortField as DesignSortField
        : undefined;
    const isPostRFantibodyReview = isAntibodyContext && isPostRfantibodyStage(activeJob);
    const hasExplicitReviewSelection = !isPostRFantibodyReview || rfReviewSet !== null;
    const reviewSelectionRequired = isPostRFantibodyReview && !hasExplicitReviewSelection;
    const activeRfArtifactGroup = isPostRFantibodyReview && rfReviewSet ? rfReviewSet : undefined;
    const activeSavedSubsetDesignIds = useMemo(() => (
        hasExplicitReviewSelection && appliedSavedReviewFilterSet?.design_ids?.length
            ? appliedSavedReviewFilterSet.design_ids
            : appliedSavedReviewFilterSet?.filter_state.native_snapshot ? [] : undefined
    ), [appliedSavedReviewFilterSet, hasExplicitReviewSelection]);
    const activeReviewSourceSelection = useMemo<ReviewSourceSelectorValue>(() => {
        if (!isPostRFantibodyReview) return '';
        if (appliedSavedReviewFilterSet?.id) {
            return `saved:${appliedSavedReviewFilterSet.id}`;
        }
        if (rfReviewSet) {
            return `live:${rfReviewSet}`;
        }
        return '';
    }, [appliedSavedReviewFilterSet?.id, isPostRFantibodyReview, rfReviewSet]);
    const backboneFilterApplies = outputSourceFilter === 'all' || outputSourceFilter === 'rfantibody' || outputSourceFilter === 'boltzgen';
    const scopedModelId = resultSurface !== 'workflow' && resultSurface !== 'pytorch_frustratometer' && resultSurface !== primaryResultModelId
        ? resultSurface : undefined;
    const nativeResultsAvailable = ['boltz', 'boltz2', 'protenix', 'opendde', 'boltz_cp_experimental', 'esmfold2'].includes(scopedModelId ?? primaryResultModelId);
    const nativeResults = nativeResultsAvailable && nativeQuery !== null;
    const useClientSourcePagination = !nativeResults && (outputSourceFilter !== 'all' || resultSetFilter !== 'all');
    const requiresClientOnlySort = useClientRenderedValueSort
        || (!SERVER_SORT_FIELDS.has(sortField as DesignSortField) && isTableColumnSortable(sortField));
    const forceBulkLoadForSorting = !nativeResults && (useClientSourcePagination || requiresClientOnlySort);
    const selectedResultsReader = !activeJob
        ? 'design_workbench'
        : activeJob.model_id === 'conformational_mapping'
            ? 'conformational_mapping'
            : frustratometerSurfaceAvailable && resultSurface === 'pytorch_frustratometer'
                ? 'pytorch_frustratometer'
                : nativeSequenceResultKind(activeJob)
                    ? 'native_sequence'
                    : activeJob.model_id === 'bindcraft2'
                        ? 'bindcraft2'
                        : isNativeBinderGeneration(activeJob)
                            ? 'native_binder_generation'
                            : activeJob.model_id === 'molecular_dynamics'
                                ? 'molecular_dynamics'
                                : 'design_workbench';
    const usesGenericDesignWorkbench = Boolean(activeJob) && selectedResultsReader === 'design_workbench';
    const isReviewStageJob = isStageReviewJob(activeJob);
    const designQueryFilters = useMemo<DesignFilters>(() => ({
        native: nativeResults ? nativeQuery : undefined,
        job_id: selectedJobId,
        model_id: scopedModelId,
        include_children: !isReviewStageJob,
        design_ids: activeSavedSubsetDesignIds,
        q: filterText.trim() || undefined,
        limit: forceBulkLoadForSorting ? MAX_BULK_SELECTION_DESIGNS : pageSize,
        offset: forceBulkLoadForSorting ? 0 : (currentPage - 1) * pageSize,
        sort_by: nativeResults ? 'name' : apiSortField,
        sort_desc: sortDir === 'desc',
        backbone_id: backboneFilterApplies ? (selectedBackboneId ?? undefined) : undefined,
        plddt_min: !nativeResults && plddtMin > 0 ? plddtMin : undefined,
        iptm_min: !nativeResults && iptmMin > 0 ? iptmMin : undefined,
        ipsae_min: ipsaeMin > 0 ? ipsaeMin : undefined,
        epitope_contacts_min: contactsMin > 0 ? contactsMin : undefined,
        target_contacts_min: targetContactsMin > 0 ? targetContactsMin : undefined,
        epitope_max_dist: Number.isFinite(epitopeMaxDistValue) && epitopeMaxDistValue! > 0 ? epitopeMaxDistValue : undefined,
        target_max_dist: Number.isFinite(targetMaxDistValue) && targetMaxDistValue! > 0 ? targetMaxDistValue : undefined,
        binder_length_min: Number.isFinite(binderSizeMinValue) ? binderSizeMinValue : undefined,
        binder_length_max: Number.isFinite(binderSizeMaxValue) ? binderSizeMaxValue : undefined,
        cdr_h1_min: Number.isFinite(cdrH1MinValue) ? cdrH1MinValue : undefined,
        cdr_h1_max: Number.isFinite(cdrH1MaxValue) ? cdrH1MaxValue : undefined,
        cdr_h2_min: Number.isFinite(cdrH2MinValue) ? cdrH2MinValue : undefined,
        cdr_h2_max: Number.isFinite(cdrH2MaxValue) ? cdrH2MaxValue : undefined,
        cdr_h3_min: Number.isFinite(cdrH3MinValue) ? cdrH3MinValue : undefined,
        cdr_h3_max: Number.isFinite(cdrH3MaxValue) ? cdrH3MaxValue : undefined,
        rog_min: rogMinValue,
        rog_max: rogMaxValue,
        rfd_rog_min: rfdRogMinValue,
        rfd_rog_max: rfdRogMaxValue,
        artifact_group: activeRfArtifactGroup,
        include_summary: true,
        ...(nativeResults && nativeRetryFilters ? {job_id: nativeRetryFilters.job_id, model_id: nativeRetryFilters.model_id,
            include_children: nativeRetryFilters.include_children, design_ids: nativeRetryFilters.design_ids} : {}),
        ...(exactJobScope ? { include_children: false } : {}),
    }), [exactJobScope, nativeRetryFilters, nativeResults, nativeQuery, scopedModelId, selectedJobId, isReviewStageJob, filterText, pageSize, currentPage, apiSortField, sortDir, selectedBackboneId, plddtMin, iptmMin, ipsaeMin, contactsMin, targetContactsMin, epitopeMaxDistValue, targetMaxDistValue, binderSizeMinValue, binderSizeMaxValue, cdrH1MinValue, cdrH1MaxValue, cdrH2MinValue, cdrH2MaxValue, cdrH3MinValue, cdrH3MaxValue, rogMinValue, rogMaxValue, rfdRogMinValue, rfdRogMaxValue, activeRfArtifactGroup, activeSavedSubsetDesignIds, backboneFilterApplies, forceBulkLoadForSorting]);
    useEffect(() => { setSelectedDesignId(''); setCurrentPage(1); setNativeQuery({}); setNativeRetryFilters(null); }, [selectedJobId, resultSurface, setCurrentPage, setNativeQuery, setNativeRetryFilters, setSelectedDesignId]);
    const bulkSelectionFilters = useMemo<DesignFilters>(() => ({
        ...designQueryFilters,
        limit: MAX_BULK_SELECTION_DESIGNS,
        offset: 0,
    }), [designQueryFilters]);

    const nativeReadScope = hashKey([{...designQueryFilters, limit: undefined, offset: undefined}]);
    const {
        data: designsData,
        isPlaceholderData: showingPreviousPage,
        isLoading: designsLoading,
        isError: designsQueryFailed,
        isPaused: designsPaused,
        failureReason: designsFailureReason,
        error: designsQueryError,
        refetch: refetchDesigns,
    } = useQuery({
        queryKey: ['designs', designQueryFilters],
        queryFn: () => fetchDesigns(designQueryFilters),
        placeholderData: (previous, previousQuery) => nativeResults && hashKey([{...previousQuery?.queryKey[1] as DesignFilters, limit: undefined, offset: undefined}]) === nativeReadScope ? previous : undefined,
        enabled: usesGenericDesignWorkbench
            && !reviewSelectionRequired,
    });
    // A failed retry can be paused while hidden/offline. It is not still loading.
    const designsError = designsQueryFailed || (nativeResults && designsPaused && designsFailureReason !== null);
    // Reuse React Query's last successful page for this exact scope on a page
    // transport failure. It is visibly stale, never a replacement successful read.
    const retainedNativePage = nativeResults && designsError ? queryClient.getQueryCache().findAll({queryKey: ['designs']})
        .filter(query => query.state.data && hashKey([{...query.queryKey[1] as DesignFilters, limit: undefined, offset: undefined}]) === nativeReadScope)
        .sort((a, b) => b.state.dataUpdatedAt - a.state.dataUpdatedAt)[0]?.state.data as typeof designsData : undefined;
    const displayedDesignsData = designsData ?? retainedNativePage;
    const rawDesigns = useMemo(
        () => (displayedDesignsData?.data.designs ?? []).map(sanitizeDesignForReview),
        [displayedDesignsData?.data.designs],
    );
    const serverTotalDesigns = displayedDesignsData?.data.total ?? rawDesigns.length;
    const clientDerivedResultsPolicy = getClientDerivedResultsPolicy({
        total: serverTotalDesigns,
        loaded: rawDesigns.length,
        requiresClientDerivation: !nativeResults && (useClientSourcePagination || requiresClientOnlySort),
    });
    const clientDerivedResultsBlocked = !clientDerivedResultsPolicy.allowed;
    const canClientSortLoadedDesigns = clientDerivedResultsPolicy.allowed
        && (forceBulkLoadForSorting || serverTotalDesigns <= rawDesigns.length);
    // Design IDs, unlike display names, distinguish models, candidates and attempts.
    const designs = useMemo(() => Array.from(new Map(rawDesigns.map((design) => [design.id, design])).values()), [rawDesigns]);
    const orderedDesigns = useMemo(() => {
        if (nativeResults || !canClientSortLoadedDesigns) return designs;
        return [...designs].sort((left, right) => compareDesignsByField(left, right, sortField, sortDir));
    }, [nativeResults, canClientSortLoadedDesigns, designs, sortDir, sortField]);
    const resultModelHierarchy = useMemo(() => activeJob ? buildWorkflowModelResults({
        job: activeJob,
        modelCounts: designsData?.data.model_counts ?? {},
        frustratometerAvailable: frustratometerSurfaceAvailable,
    }) : [], [activeJob, frustratometerSurfaceAvailable, designsData?.data.model_counts]);
    const setResultSurface = useCallback((model: WorkflowResultModel) => {
        setCurrentPage(1);
        const params = new URLSearchParams(location.search);
        // An explicit model choice supersedes the previous model's exact Design.
        // Unavailable bookmarked IDs remain pinned until such an operator action.
        if (model !== resultSurface) params.delete('design_id');
        params.delete('artifact_id'); params.delete('target_state');
        navigate(`${location.pathname}${updateWorkflowResultViewSearch(params.toString(), { model })}`, { replace: true });
    }, [location.pathname, location.search, navigate, resultSurface, setCurrentPage]);
    const showPpiflowColumns = orderedDesigns.some((design) =>
        supportsViewerCapability(design, 'ppiflow_maturation_metrics')
    );

    const { data: selectedDesignDetailData, isError: selectedDesignError, isLoading: selectedDesignLoading } = useQuery({
        queryKey: ['design', selectedDesignId, selectedJobId],
        queryFn: () => (selectedDesignId ? fetchDesignById(selectedDesignId, selectedJobId).then((response) => response.data) : null),
        enabled: usesGenericDesignWorkbench && !!selectedDesignId,
        staleTime: 30_000,
    });
    const selectedDesign = selectedDesignError ? undefined : selectedDesignDetailData ?? designs.find(d => d.id === selectedDesignId);
    useEffect(() => {
        if (requestedDesignId && requestedDesignId !== internalDesignSelection.current && selectedDesignDetailData?.id === requestedDesignId && supportsViewerCapability(selectedDesignDetailData, 'structure_viewer')) setActiveTab('structure');
    }, [requestedDesignId, selectedDesignDetailData?.id]);
    const selectedDesignUnsupported = isUnsupportedResult(selectedDesign);
    const selectedDesignUnsupportedReason = getUnsupportedResultReason(selectedDesign);
    const selectedDesignSupportsStructureViewer = supportsViewerCapability(selectedDesign, 'structure_viewer');
    const selectedDesignSupportsAntibodyAnalysis = supportsViewerCapability(selectedDesign, 'antibody_backbone_metrics');
    const selectedDesignSupportsPpiFlowAnalysis = supportsViewerCapability(selectedDesign, 'ppiflow_maturation_metrics');
    const selectedDesignSupportsSequenceAnalysis = supportsViewerCapability(selectedDesign, 'sequence_design_metrics');
    const selectedDesignReviewCapabilities = getReviewColumnCapabilities(selectedDesign);
    const selectedDesignSupportsStructureSummary = supportsAnalyzer(selectedDesign, 'structure_summary');
    const selectedDesignSupportsAntibodyAnalyzer = supportsAnalyzer(selectedDesign, 'antibody_annotation_pack');
    const selectedDesignSupportsChainMetrics = supportsAnalyzer(selectedDesign, 'chain_metrics');
    const selectedDesignSupportsIpsae = supportsAnalyzer(selectedDesign, 'ipsae_interface');
    const hasNativeSpatialDocument = Boolean(selectedDesign?.scientific_structure_document);
    const selectedDesignSupportsPaeMatrix = !hasNativeSpatialDocument && supportsAnalyzer(selectedDesign, 'pae_matrix');
    const selectedDesignSupportsContactMap = supportsAnalyzer(selectedDesign, 'contact_map');
    const selectedDesignCanRunStructureSummary = isAnalyzerAvailable(selectedDesign, 'structure_summary');
    const selectedDesignCanRunAntibodyAnalysis = isAnalyzerAvailable(selectedDesign, 'antibody_annotation_pack');
    const selectedDesignCanRunChainMetrics = isAnalyzerAvailable(selectedDesign, 'chain_metrics');
    const selectedDesignCanRunSequenceAnalysis = isAnalyzerAvailable(selectedDesign, 'fampnn_psce_profile');
    const selectedDesignCanRunIpsae = isAnalyzerAvailable(selectedDesign, 'ipsae_interface');
    const selectedDesignCanRunPaeMatrix = !hasNativeSpatialDocument && isAnalyzerAvailable(selectedDesign, 'pae_matrix');
    const selectedDesignCanRunContactMap = isAnalyzerAvailable(selectedDesign, 'contact_map');
    const visibleReviewTabs = useMemo(() => {
        const visibleIds = new Set(getVisibleReviewTabs(selectedDesign));
        const tabs = REVIEW_TAB_DEFINITIONS.filter((tab) => visibleIds.has(tab.id));
        // Structure prediction reads inspection-first: Overview → Structure → Charts.
        const producer = String(selectedDesign?.provenance?.producer_model_id ?? '');
        if (!STRUCTURE_PREDICTION_MODELS.has(producer)) return tabs;
        const order: TabId[] = ['overview', 'structure', 'charts', 'table', 'compare_designs', 'compare'];
        return [...tabs].sort((a, b) => (order.indexOf(a.id) + 1 || 99) - (order.indexOf(b.id) + 1 || 99));
    }, [selectedDesign]);
    const tableReviewCapabilities = useMemo(
        () => orderedDesigns.reduce(
            (combined, design) => {
                const current = getReviewColumnCapabilities(design);
                return {
                    antibody: combined.antibody || current.antibody,
                    interface: combined.interface || current.interface,
                    sequenceDesign: combined.sequenceDesign || current.sequenceDesign,
                };
            },
            { antibody: false, interface: false, sequenceDesign: false },
        ),
        [orderedDesigns],
    );
    const availableSortOptions = useMemo(
        () => SORT_OPTIONS
            .filter((option) => {
                const key = option.value;
                if (/^(binding_tier|binder_|cdr_|epitope_|target_|affinity_score|rfa_)/.test(key)) {
                    return tableReviewCapabilities.antibody;
                }
                if (/^(ipsae_min|pdockq|pdockq2|lis|buried_sasa|interface_ddg)$/.test(key)) {
                    return (
                        tableReviewCapabilities.interface
                        || showPpiflowColumns
                        || orderedDesigns.some((design) => {
                            const v = (design as unknown as Record<string, unknown>)[key];
                            return typeof v === 'number' && Number.isFinite(v);
                        })
                    );
                }
                if (/^(ipsae|iptm|ligand_iptm|rmsd_binder|rmsd_target|maturation_|ppiflow_)/.test(key)) {
                    return tableReviewCapabilities.interface || showPpiflowColumns;
                }
                if (key === 'fampnn_psce') return tableReviewCapabilities.sequenceDesign;
                return true;
            })
            .filter((option) => !isPostRFantibodyReview || option.value !== 'binding_tier')
            .map((option) => option.value === 'plddt_overall' && isPostRFantibodyReview
                ? { ...option, label: 'RF pLDDT' }
                : option),
        [isPostRFantibodyReview, orderedDesigns, showPpiflowColumns, tableReviewCapabilities],
    );
    useEffect(() => {
        if (selectedDesign && !visibleReviewTabs.some((tab) => tab.id === activeTab)) {
            setActiveTab('overview');
        }
    }, [activeTab, selectedDesign, setActiveTab, visibleReviewTabs]);
    const selectedDesignLens = useMemo<AnalysisLens | null>(
        () => getAuthoritativeDesignLens(selectedDesign),
        [selectedDesign],
    );

    // Fetch backbone summary for toggle UI
    const { data: backboneSummaryData } = useQuery({
        queryKey: ['backboneSummary', selectedJobId, activeRfArtifactGroup],
        queryFn: () => fetchBackboneSummary(selectedJobId, activeRfArtifactGroup),
        enabled: shouldFetchBackboneSummary({
            active: usesGenericDesignWorkbench,
            showReviewWorkingSetPanel,
            reviewSelectionRequired,
        }),
    });
    const backboneSummary = backboneSummaryData?.data;
    const gateCandidateBackboneSummary = useMemo(
        () => coerceGateBackboneSummary(activeJob?.awaiting_payload?.candidate_backbone_summary),
        [activeJob?.awaiting_payload?.candidate_backbone_summary]
    );
    const gateRawBackboneSummary = useMemo(
        () => coerceGateBackboneSummary(activeJob?.awaiting_payload?.raw_backbone_summary),
        [activeJob?.awaiting_payload?.raw_backbone_summary]
    );
    const gateFilteredBackboneSummary = useMemo(
        () => coerceGateBackboneSummary(activeJob?.awaiting_payload?.filtered_backbone_summary),
        [activeJob?.awaiting_payload?.filtered_backbone_summary]
    );
    const currentGateBackboneSummary = useMemo(() => {
        if (reviewSelectionRequired) return null;
        if (!isPostRFantibodyReview) return gateCandidateBackboneSummary ?? backboneSummary ?? null;
        return rfReviewSet === 'raw'
            ? (gateRawBackboneSummary ?? backboneSummary ?? null)
            : (gateFilteredBackboneSummary ?? gateCandidateBackboneSummary ?? backboneSummary ?? null);
    }, [
        isPostRFantibodyReview,
        rfReviewSet,
        gateCandidateBackboneSummary,
        gateRawBackboneSummary,
        gateFilteredBackboneSummary,
        backboneSummary,
        reviewSelectionRequired,
    ]);
    const reviewBackboneRows = useMemo(
        () => buildReviewBackboneRows({
            reviewSelectionRequired,
            backboneSummary,
            currentGateBackboneSummary,
            gateCandidateBackboneSummary,
            gateRawBackboneSummary,
            gateFilteredBackboneSummary,
        }),
        [backboneSummary, currentGateBackboneSummary, gateCandidateBackboneSummary, gateRawBackboneSummary, gateFilteredBackboneSummary, reviewSelectionRequired],
    );
    const availableReviewBackboneFamilyCount = useMemo(() => {
        if (reviewBackboneRows.length > 0) return reviewBackboneRows.length;
        const fallbackBackbones =
            gateCandidateBackboneSummary?.backbones
            || gateFilteredBackboneSummary?.backbones
            || gateRawBackboneSummary?.backbones
            || backboneSummary?.backbones
            || null;
        return fallbackBackbones ? Object.keys(fallbackBackbones).length : 0;
    }, [backboneSummary?.backbones, gateCandidateBackboneSummary?.backbones, gateFilteredBackboneSummary?.backbones, gateRawBackboneSummary?.backbones, reviewBackboneRows.length]);
    const reviewBackboneTotal = useMemo(() => {
        if (reviewSelectionRequired) return 0;
        if (isPostRFantibodyReview) {
            if (rfReviewSet === 'raw') return gateRawBackboneSummary?.total ?? backboneSummary?.total ?? 0;
            return gateFilteredBackboneSummary?.total ?? gateCandidateBackboneSummary?.total ?? backboneSummary?.total ?? 0;
        }
        return backboneSummary?.total ?? 0;
    }, [isPostRFantibodyReview, rfReviewSet, gateCandidateBackboneSummary?.total, gateRawBackboneSummary?.total, gateFilteredBackboneSummary?.total, backboneSummary?.total, reviewSelectionRequired]);
    const selectedReviewBackbone = useMemo(
        () => (selectedBackboneId == null ? null : reviewBackboneRows.find((row) => row.id === selectedBackboneId) ?? null),
        [reviewBackboneRows, selectedBackboneId],
    );
    useEffect(() => {
        if (selectedBackboneId == null) return;
        if (!backboneFilterApplies || !reviewBackboneRows.some((row) => row.id === selectedBackboneId)) {
            setSelectedBackboneId(null);
        }
    }, [backboneFilterApplies, reviewBackboneRows, selectedBackboneId, setSelectedBackboneId]);

    return { rogMinValue, rogMaxValue, rfdRogMinValue, rfdRogMaxValue, binderSizeMinValue, binderSizeMaxValue, cdrH1MinValue, cdrH1MaxValue, cdrH2MinValue, cdrH2MaxValue, cdrH3MinValue, cdrH3MaxValue, epitopeMaxDistValue, targetMaxDistValue, useClientRenderedValueSort, apiSortField, isPostRFantibodyReview, hasExplicitReviewSelection, reviewSelectionRequired, activeRfArtifactGroup, activeSavedSubsetDesignIds, activeReviewSourceSelection, backboneFilterApplies, scopedModelId, nativeResultsAvailable, nativeResults, useClientSourcePagination, requiresClientOnlySort, forceBulkLoadForSorting, selectedResultsReader, usesGenericDesignWorkbench, isReviewStageJob, designQueryFilters, bulkSelectionFilters, nativeReadScope, designsError, retainedNativePage, displayedDesignsData, rawDesigns, serverTotalDesigns, clientDerivedResultsPolicy, clientDerivedResultsBlocked, canClientSortLoadedDesigns, designs, orderedDesigns, resultModelHierarchy, setResultSurface, showPpiflowColumns, selectedDesign, selectedDesignUnsupported, selectedDesignUnsupportedReason, selectedDesignSupportsStructureViewer, selectedDesignSupportsAntibodyAnalysis, selectedDesignSupportsPpiFlowAnalysis, selectedDesignSupportsSequenceAnalysis, selectedDesignReviewCapabilities, selectedDesignSupportsStructureSummary, selectedDesignSupportsAntibodyAnalyzer, selectedDesignSupportsChainMetrics, selectedDesignSupportsIpsae, hasNativeSpatialDocument, selectedDesignSupportsPaeMatrix, selectedDesignSupportsContactMap, selectedDesignCanRunStructureSummary, selectedDesignCanRunAntibodyAnalysis, selectedDesignCanRunChainMetrics, selectedDesignCanRunSequenceAnalysis, selectedDesignCanRunIpsae, selectedDesignCanRunPaeMatrix, selectedDesignCanRunContactMap, visibleReviewTabs, tableReviewCapabilities, availableSortOptions, selectedDesignLens, backboneSummary, gateCandidateBackboneSummary, gateRawBackboneSummary, gateFilteredBackboneSummary, currentGateBackboneSummary, reviewBackboneRows, availableReviewBackboneFamilyCount, reviewBackboneTotal, selectedReviewBackbone, designsData, showingPreviousPage, designsLoading, designsQueryFailed, designsPaused, designsFailureReason, designsQueryError, refetchDesigns, selectedDesignDetailData, selectedDesignError, selectedDesignLoading, backboneSummaryData };
}

export type ResultsDesignsState = ReturnType<typeof useResultsDesigns>;
