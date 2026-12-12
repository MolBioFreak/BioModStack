import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import type { Design } from '../../../lib/api';
import {
    inferDesignOutputSource,
    inferDesignResultSet,
    type AnalysisLens,
    type ResultSetFilter,
} from '../../../components/designOutputSource';
import {
    canonicalScalars,
    scalarEvidence,
    usePredictionScalars,
} from '../../../components/predictionScalarEvidence';
import {
    fetchNativeBinderGeneration,
    isNativeBinderGeneration,
} from '../../../lib/nativeBinderResults';
import { nativeSequenceResultKind } from '../../../components/NativeSequenceResults';
import {
    MAX_BULK_SELECTION_DESIGNS,
    RESULT_SET_BUTTON_LABELS,
    STRUCTURE_PREDICTION_MODELS,
} from '../constants';
import {
    inferPreferredOutputSource,
    isAnalysisLensOutputSource,
} from '../metricHelpers';
import { getAuthoritativeDesignLens, getRfReviewSetLabel } from '../reviewSortFilterHelpers';
import { buildBoltzgenClusters } from '../boltzgenClusterHelpers';
import type { ResultsCoreState } from './useResultsCoreState';
import type { ResultsJobsState } from './useResultsJobs';
import type { ResultsDesignsState } from './useResultsDesigns';

export function useResultsTableProjection(core: ResultsCoreState, jobsState: ResultsJobsState, designsState: ResultsDesignsState) {
    const { selectedJobId, activeTab, setSelectedDesignId, selectedDesignId, selectedDesignIds, outputSourceFilter, setOutputSourceFilter, resultSetFilter, antibodySourceFilter, setAntibodySourceFilter, manualOutputSourceSelectionRef, outputSourceSelectionJobRef, sortField, setSortField, sortDir, filterText, selectedBackboneId, setSelectedBackboneId, rfReviewSet, setRfReviewSet, nativeQuery, plddtMin, iptmMin, ipsaeMin, contactsMin, targetContactsMin, binderSizeMin, binderSizeMax, cdrH1Min, cdrH1Max, cdrH2Min, cdrH2Max, cdrH3Min, cdrH3Max, rogMin, rogMax, rfdRogMin, rfdRogMax, epitopeMaxDist, targetMaxDist, pageSize, currentPage, setCurrentPage, topSelectionCount, boltzgenClusterMode } = core;
    const { activeJob, showReviewWorkingSetPanel, appliedSavedReviewFilterSet } = jobsState;
    const { isPostRFantibodyReview, reviewSelectionRequired, nativeResults, useClientSourcePagination, nativeReadScope, displayedDesignsData, serverTotalDesigns, clientDerivedResultsBlocked, designs, orderedDesigns, selectedDesign, showingPreviousPage } = designsState;
    const priorNativeRead = useRef({scope: '', identity: ''});
    const [nativeReadChanged, setNativeReadChanged] = useState(false);
    const preferredAnalysisLens = useMemo<AnalysisLens | 'auto'>(() => {
        if (isAnalysisLensOutputSource(outputSourceFilter) && designs.some((design) => getAuthoritativeDesignLens(design) === outputSourceFilter)) {
            return outputSourceFilter;
        }
        if (isAnalysisLensOutputSource(antibodySourceFilter) && designs.some((design) => getAuthoritativeDesignLens(design) === antibodySourceFilter)) {
            return antibodySourceFilter;
        }
        return designs.map(getAuthoritativeDesignLens).find((lens): lens is AnalysisLens => lens !== null) ?? 'auto';
    }, [antibodySourceFilter, designs, outputSourceFilter]);
    const selectedDesignSet = useMemo(() => new Set(selectedDesignIds), [selectedDesignIds]);
    const resultSetCounts = useMemo(() => {
        const counts = new Map<ResultSetFilter, number>();
        counts.set('all', orderedDesigns.length);
        orderedDesigns.forEach((design) => {
            const setId = inferDesignResultSet(design as UntypedApiValue);
            if (!setId) return;
            counts.set(setId, (counts.get(setId) || 0) + 1);
        });
        return counts;
    }, [orderedDesigns]);
    const sourceScopedDesigns = useMemo(() => {
        if (nativeResults) return orderedDesigns;
        if (clientDerivedResultsBlocked) return [];
        const sourceFiltered = outputSourceFilter === 'all'
            ? orderedDesigns
            : orderedDesigns.filter((design) => inferDesignOutputSource(design as UntypedApiValue) === outputSourceFilter);
        const resultSetFiltered = resultSetFilter === 'all'
            ? sourceFiltered
            : sourceFiltered.filter((design) => inferDesignResultSet(design as UntypedApiValue) === resultSetFilter);
        return resultSetFiltered;
    }, [nativeResults, clientDerivedResultsBlocked, orderedDesigns, outputSourceFilter, resultSetFilter]);
    const boltzgenScopedDesigns = useMemo(
        () => sourceScopedDesigns.filter((design) => inferDesignOutputSource(design as UntypedApiValue) === 'boltzgen'),
        [sourceScopedDesigns],
    );
    const boltzgenClusterSummary = useMemo(
        () => buildBoltzgenClusters(boltzgenScopedDesigns, boltzgenClusterMode),
        [boltzgenClusterMode, boltzgenScopedDesigns],
    );
    const showBoltzgenClusterPanel = showReviewWorkingSetPanel && boltzgenScopedDesigns.length > 0;
    const totalDesigns = clientDerivedResultsBlocked
        ? serverTotalDesigns
        : (useClientSourcePagination ? sourceScopedDesigns.length : serverTotalDesigns);
    const totalPages = pageSize === 0 ? 1 : Math.ceil(totalDesigns / pageSize);
    const tableDesigns = useMemo(() => {
        if (!useClientSourcePagination || pageSize === 0) return sourceScopedDesigns;
        const start = Math.max(0, (currentPage - 1) * pageSize);
        return sourceScopedDesigns.slice(start, start + pageSize);
    }, [currentPage, pageSize, sourceScopedDesigns, useClientSourcePagination]);
    // A validator's producer owns its result semantics, not the enclosing workflow.
    const predictionModelId = String(selectedDesign?.provenance?.producer_model_id ?? activeJob?.model_id ?? '');
    const predictionDataTable = STRUCTURE_PREDICTION_MODELS.has(predictionModelId);
    const tableHasNativeConfidence = ['protenix', 'opendde', 'boltz2', 'boltz_cp_experimental', 'esmfold2'].includes(predictionModelId) || tableDesigns.some(canonicalScalars);
    const legacyTableScalars = usePredictionScalars(tableDesigns, activeTab === 'table' && !nativeResults);
    // Inspection uses the selected detail document; table cells stay page-bound.
    const inspectionDesigns = useMemo(() => {
        if (!selectedDesign) return tableDesigns;
        return tableDesigns.some(design => design.id === selectedDesign.id)
            ? tableDesigns.map(design => design.id === selectedDesign.id ? selectedDesign : design)
            : [selectedDesign, ...tableDesigns];
    }, [selectedDesign, tableDesigns]);
    const nativeEnvelope = displayedDesignsData?.data.scientific;
    const nativeReadIdentity = nativeEnvelope?.read_identity;
    const nativeMatchingIds = useMemo(() => new Set(nativeEnvelope?.ids ?? []), [nativeEnvelope?.ids]);
    useEffect(() => {
        if (!nativeReadIdentity || showingPreviousPage) return;
        const prior = priorNativeRead.current;
        setNativeReadChanged(prior.scope === nativeReadScope && prior.identity !== nativeReadIdentity);
        priorNativeRead.current = {scope: nativeReadScope, identity: nativeReadIdentity};
    }, [nativeReadIdentity, nativeReadScope, showingPreviousPage]);
    const nativePoints = new Map(nativeEnvelope?.points.map(point => [point.id, point]));
    const displayedSortField = nativeResults ? nativeQuery?.order ? (['complex_plddt', 'plddt'].includes(nativeQuery.metric_id ?? '') ? 'plddt_overall' : nativeQuery.metric_id) : 'name' : sortField;
    const displayedSortDir = nativeResults ? nativeQuery?.order ?? sortDir : sortDir;
    const nativeTableScalars = (design: Design) => nativeResults
        ? nativePoints.has(design.id) ? scalarEvidence(design, nativePoints.get(design.id)) : {entries: [], reason: 'No native scalar evidence in this read; legacy columns are not substituted.'}
        : legacyTableScalars(design);
    const predictionColumns = [...new Map(tableDesigns.flatMap(d => nativeTableScalars(d).entries).map(entry => [entry.key, { key: entry.key, label: entry.label, sortable: false }])).values()];
    const visibleDesignIds = useMemo(() => tableDesigns.map((design) => design.id), [tableDesigns]);
    const visibleSelectionRef = useRef<HTMLInputElement | null>(null);
    const tableScrollViewportRef = useRef<HTMLDivElement | null>(null);
    const tablePanStateRef = useRef({
        pointerId: null as number | null,
        startX: 0,
        startY: 0,
        scrollLeft: 0,
        scrollTop: 0,
        moved: false,
    });
    const tableSuppressClickUntilRef = useRef(0);
    const visibleSelectedCount = useMemo(
        () => visibleDesignIds.filter((designId) => selectedDesignSet.has(designId)).length,
        [selectedDesignSet, visibleDesignIds],
    );
    const allVisibleSelected = visibleDesignIds.length > 0 && visibleSelectedCount === visibleDesignIds.length;
    const someVisibleSelected = visibleSelectedCount > 0 && !allVisibleSelected;
    const parsedTopSelectionCount = Math.max(1, Math.min(nativeResults ? Number.MAX_SAFE_INTEGER : MAX_BULK_SELECTION_DESIGNS, Number(topSelectionCount) || 0));
    const activeReviewSetLabel = getRfReviewSetLabel(rfReviewSet);
    const loadedSavedReviewFilterSet = appliedSavedReviewFilterSet?.design_ids?.length
        ? appliedSavedReviewFilterSet
        : null;
    const loadedSavedDatasetDesignCount = loadedSavedReviewFilterSet?.design_ids?.length ?? 0;
    const activeLaunchReviewFilterSetId = selectedDesignIds.length === 0
        ? loadedSavedReviewFilterSet?.id
        : undefined;
    const activeLaunchDesignCount = selectedDesignIds.length > 0
        ? selectedDesignIds.length
        : loadedSavedDatasetDesignCount;
    const canLaunchWorkingSet = activeLaunchDesignCount > 0;
    const activeCurrentSetLabel = appliedSavedReviewFilterSet
        ? appliedSavedReviewFilterSet.name
        : rfReviewSet
            ? `${activeReviewSetLabel} set`
            : 'No review set selected';
    const activeResultSetLabel = RESULT_SET_BUTTON_LABELS.find(([value]) => value === resultSetFilter)?.[1] ?? 'All result sets';
    // Registered native generations publish records, not Design rows; design_count stays 0.
    const publishedNativeJob = isNativeBinderGeneration(activeJob);
    const publishedNativeTotalQuery = useQuery({
        queryKey: ['native-generation-total', activeJob?.id, activeJob?.status],
        queryFn: ({ signal }) => fetchNativeBinderGeneration(activeJob!.id, 0, 1, signal),
        enabled: publishedNativeJob && activeJob?.status === 'completed',
        retry: false, refetchOnWindowFocus: false,
    });
    // Reward-table and timing rows are observations, not generated candidates; the page reports the
    // molecular count separately, and the raw total is the fallback when it does not.
    const publishedNativeTotal = publishedNativeTotalQuery.data?.record_counts?.molecular_records ?? publishedNativeTotalQuery.data?.total;
    const publishedNativeReceipt = publishedNativeTotalQuery.data?.receipt as Record<string, unknown> | undefined;
    const activeBadgeLabel = useMemo(() => {
        if (activeJob?.model_id === 'bindcraft2') return 'Campaign results';
        if (nativeSequenceResultKind(activeJob)) return 'Native sequence results';
        if (publishedNativeJob) {
            if (activeJob?.model_id === 'boltzgen' && typeof publishedNativeReceipt?.final_count === 'number' && typeof publishedNativeReceipt?.input_count === 'number') {
                return `${publishedNativeReceipt.final_count.toLocaleString()} passed · ${publishedNativeReceipt.input_count.toLocaleString()} evaluated`;
            }
            return publishedNativeTotal == null ? 'Native results' : `${publishedNativeTotal.toLocaleString()} generated candidates`;
        }
        if (isPostRFantibodyReview && reviewSelectionRequired) {
            return 'Select a review source';
        }
        if (isPostRFantibodyReview) {
            return `${activeCurrentSetLabel} ${totalDesigns.toLocaleString()} outputs`;
        }
        if (outputSourceFilter !== 'all' && tableDesigns.length !== totalDesigns) {
            return `${tableDesigns.length.toLocaleString()} visible`;
        }
        return `${totalDesigns.toLocaleString()} designs`;
    }, [activeJob, publishedNativeJob, publishedNativeTotal, publishedNativeReceipt, activeCurrentSetLabel, isPostRFantibodyReview, outputSourceFilter, reviewSelectionRequired, tableDesigns.length, totalDesigns]);
    const paginationSubject = isPostRFantibodyReview
        ? reviewSelectionRequired
            ? 'outputs'
            : `${activeCurrentSetLabel.toLowerCase()} outputs`
        : outputSourceFilter !== 'all'
            ? `${outputSourceFilter} outputs`
            : 'designs';
    const beginTablePan = (event: React.PointerEvent<HTMLDivElement>) => {
        if (event.button !== 0) return;
        const target = event.target as HTMLElement | null;
        if (target?.closest('input, button, select, a, label, thead, th, [data-table-interactive="true"]')) return;
        const viewport = tableScrollViewportRef.current;
        if (!viewport) return;
        tablePanStateRef.current = {
            pointerId: event.pointerId,
            startX: event.clientX,
            startY: event.clientY,
            scrollLeft: viewport.scrollLeft,
            scrollTop: viewport.scrollTop,
            moved: false,
        };
        viewport.setPointerCapture?.(event.pointerId);
    };
    const moveTablePan = (event: React.PointerEvent<HTMLDivElement>) => {
        const viewport = tableScrollViewportRef.current;
        const state = tablePanStateRef.current;
        if (!viewport || state.pointerId !== event.pointerId) return;
        const deltaX = event.clientX - state.startX;
        const deltaY = event.clientY - state.startY;
        if (!state.moved && (Math.abs(deltaX) > 8 || Math.abs(deltaY) > 8)) {
            state.moved = true;
        }
        if (!state.moved) return;
        tableSuppressClickUntilRef.current = Date.now() + 75;
        viewport.scrollLeft = state.scrollLeft - deltaX;
        viewport.scrollTop = state.scrollTop - deltaY;
    };
    const endTablePan = (event: React.PointerEvent<HTMLDivElement>) => {
        const viewport = tableScrollViewportRef.current;
        const state = tablePanStateRef.current;
        if (state.pointerId !== event.pointerId) return;
        if (state.moved) {
            tableSuppressClickUntilRef.current = Date.now() + 75;
        }
        viewport?.releasePointerCapture?.(event.pointerId);
        tablePanStateRef.current = {
            pointerId: null,
            startX: 0,
            startY: 0,
            scrollLeft: 0,
            scrollTop: 0,
            moved: false,
        };
    };
    const shouldSuppressTableClick = () => Date.now() < tableSuppressClickUntilRef.current;

    // Fetch PDB content when design selected
    // Note: MolstarViewer now fetches structure directly from API URL

    // Auto-select first design
    useEffect(() => {
        if (reviewSelectionRequired) {
            if (selectedDesignId) setSelectedDesignId('');
            return;
        }
        if (designs.length > 0 && !selectedDesignId) {
            setSelectedDesignId(designs[0].id);
        }
    }, [designs, reviewSelectionRequired, selectedDesignId, setSelectedDesignId]);

    useEffect(() => {
        if (reviewSelectionRequired) return;
        if (activeTab !== 'structure') return;
        if (tableDesigns.length === 0) return;
        if (!selectedDesignId || !tableDesigns.some((design) => design.id === selectedDesignId)) {
            setSelectedDesignId(tableDesigns[0].id);
        }
    }, [activeTab, reviewSelectionRequired, tableDesigns, selectedDesignId, setSelectedDesignId]);

    useEffect(() => {
        if (!visibleSelectionRef.current) return;
        visibleSelectionRef.current.indeterminate = someVisibleSelected;
    }, [someVisibleSelected]);

    useEffect(() => {
        setCurrentPage(1);
    }, [
        selectedJobId,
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
        epitopeMaxDist,
        targetMaxDist,
        rogMin,
        rogMax,
        rfdRogMin,
        rfdRogMax,
        sortField,
        sortDir,
        outputSourceFilter,
        setCurrentPage,
    ]);

    useEffect(() => {
        if (manualOutputSourceSelectionRef.current && outputSourceSelectionJobRef.current === selectedJobId) {
            return;
        }
        if (!displayedDesignsData) return;
        const preferredSource = inferPreferredOutputSource(activeJob);
        // Source filtering is client-derived. Do not default a large cohort into
        // an unavailable bulk view; explicit operator/saved filters still win.
        const nextSource = serverTotalDesigns <= MAX_BULK_SELECTION_DESIGNS && preferredSource !== 'all' && designs.some((design) => inferDesignOutputSource(design as UntypedApiValue) === preferredSource)
            ? preferredSource
            : 'all';
        outputSourceSelectionJobRef.current = selectedJobId || null;
        setOutputSourceFilter(nextSource);
        setAntibodySourceFilter(nextSource);
    }, [selectedJobId, activeJob?.awaiting_stage, activeJob?.current_stage, activeJob?.awaiting_payload?.candidate_dir, designs, activeJob, displayedDesignsData, serverTotalDesigns, manualOutputSourceSelectionRef, outputSourceSelectionJobRef, setAntibodySourceFilter, setOutputSourceFilter]);

    useEffect(() => {
        setRfReviewSet(null);
        setSelectedBackboneId(null);
        setSelectedDesignId('');
    }, [selectedJobId, isPostRFantibodyReview, setRfReviewSet, setSelectedBackboneId, setSelectedDesignId]);

    useEffect(() => {
        if (!isPostRFantibodyReview) return;
        setSortField((current) => (current === 'name' ? 'backbone' : current));
    }, [selectedJobId, isPostRFantibodyReview, setSortField]);

    return { priorNativeRead, nativeReadChanged, setNativeReadChanged, preferredAnalysisLens, selectedDesignSet, resultSetCounts, sourceScopedDesigns, boltzgenScopedDesigns, boltzgenClusterSummary, showBoltzgenClusterPanel, totalDesigns, totalPages, tableDesigns, predictionModelId, predictionDataTable, tableHasNativeConfidence, legacyTableScalars, inspectionDesigns, nativeEnvelope, nativeReadIdentity, nativeMatchingIds, nativePoints, displayedSortField, displayedSortDir, nativeTableScalars, predictionColumns, visibleDesignIds, visibleSelectionRef, tableScrollViewportRef, tablePanStateRef, tableSuppressClickUntilRef, visibleSelectedCount, allVisibleSelected, someVisibleSelected, parsedTopSelectionCount, activeReviewSetLabel, loadedSavedReviewFilterSet, loadedSavedDatasetDesignCount, activeLaunchReviewFilterSetId, activeLaunchDesignCount, canLaunchWorkingSet, activeCurrentSetLabel, activeResultSetLabel, publishedNativeJob, publishedNativeTotalQuery, publishedNativeTotal, activeBadgeLabel, paginationSubject, beginTablePan, moveTablePan, endTablePan, shouldSuppressTableClick };
}

export type ResultsTableProjectionState = ReturnType<typeof useResultsTableProjection>;
