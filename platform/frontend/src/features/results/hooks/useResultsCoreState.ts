import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useLocation, useNavigate, useParams } from 'react-router-dom';
import type { DesignFilters, RfScreeningScope } from '../../../lib/api';
import type { NativeScalarQuery } from '../../../lib/scientificAnalytics';
import type { OutputSourceFilter, ResultSetFilter } from '../../../components/designOutputSource';
import { readRoundStorage, type CandidateRef } from '../../../lib/binderSelectedRound';
import {
    readBinderCandidateDocuments,
    readBinderNativeSources,
    readBinderSelection,
    writeBinderCandidateDocuments,
    writeBinderNativeSources,
    writeBinderSelection,
    type NativeCandidateSource,
} from '../../../lib/binderContinuation';
import { buildResultsViewerMolecularDynamicsRoute } from '../../../components/gen2StartingStructureState.js';
import { sourceResultReturn } from '../../../lib/sourceResultReturn';
import type {
    BoltzgenClusterMode,
    FilterDraftState,
    RfReviewSet,
    SavedReviewFilterSet,
    TabId,
} from '../types';

export function useResultsCoreState() {

    const { jobId } = useParams();
    const navigate = useNavigate();
    const location = useLocation();
    const queryClient = useQueryClient();

    // State
    const selectedJobId = jobId || ''; // The route is the sole Job selection authority.
    const [showOverviewAnalysisMenu, setShowOverviewAnalysisMenu] = useState(false);
    const [activeTab, setActiveTab] = useState<TabId>(() => new URLSearchParams(location.search).get('view') === 'structure' ? 'structure' : 'overview');
    const returnParams = useMemo(() => new URLSearchParams(location.search), [location.search]);
    const returnTo = returnParams.get('return_to') ?? '';
    const safeReturnTo = sourceResultReturn(returnTo);
    const isPopulationsView = returnParams.get('view') === 'populations';
    const populationRunId = (returnParams.get('population_run_id') ?? returnParams.get('population_run') ?? '').trim();
    const openPopulationsView = useCallback((runId?: string | null) => {
        const params = new URLSearchParams(location.search);
        params.set('view', 'populations');
        params.delete('population_run');
        if (typeof runId === 'string' && runId.trim()) {
            params.set('population_run_id', runId.trim());
        } else if (runId === null) {
            params.delete('population_run_id');
        }
        navigate(`${location.pathname}?${params.toString()}`);
    }, [location.pathname, location.search, navigate]);
    const closePopulationsView = useCallback(() => {
        const params = new URLSearchParams(location.search);
        params.delete('view');
        params.delete('population_run_id');
        params.delete('population_run');
        const query = params.toString();
        navigate(`${location.pathname}${query ? `?${query}` : ''}`);
    }, [location.pathname, location.search, navigate]);
    const setPopulationRunId = useCallback((runId: string | null) => {
        const params = new URLSearchParams(location.search);
        params.set('view', 'populations');
        params.delete('population_run');
        if (runId && runId.trim()) {
            params.set('population_run_id', runId.trim());
        } else {
            params.delete('population_run_id');
        }
        navigate(`${location.pathname}?${params.toString()}`, { replace: true });
    }, [location.pathname, location.search, navigate]);
    const requestedDesignId = new URLSearchParams(location.search).get('design_id')?.trim() ?? '';
    const exactJobScope = new URLSearchParams(location.search).get('include_children') === 'false';
    const destinationLaunchContextId = new URLSearchParams(location.search).get('launch_context_id');
    const exactArtifactId = new URLSearchParams(location.search).get('artifact_id');
    const exactTargetState = new URLSearchParams(location.search).get('target_state');
    const [localDesignId, setSelectedDesignId] = useState<string>('');
    const selectedDesignId = requestedDesignId || localDesignId;
    // In-page selections update design_id too; only an externally supplied link opens Structure.
    const internalDesignSelection = useRef<string | null>(null);
    const selectDesign = useCallback((id: string) => {
        internalDesignSelection.current = id;
        const params = new URLSearchParams(location.search);
        params.set('design_id', id);
        params.delete('artifact_id');
        params.delete('target_state');
        params.delete('model_number');
        params.delete('native_candidate');
        params.delete('native_scope');
        navigate(`${location.pathname}?${params}`, { replace: true });
    }, [location.pathname, location.search, navigate]);
    const [designSelection, setDesignSelection] = useState(() => ({ jobId: selectedJobId, ids: readBinderSelection(selectedJobId), changed: false }));
    const selectedDesignIds = designSelection.jobId === selectedJobId ? designSelection.ids : readBinderSelection(selectedJobId);
    const setSelectedDesignIds = useCallback((value: string[] | ((current: string[]) => string[])) => {
        setDesignSelection(current => {
            const previous = current.jobId === selectedJobId ? current.ids : readBinderSelection(selectedJobId);
            return { jobId: selectedJobId, ids: typeof value === 'function' ? value(previous) : value, changed: true };
        });
    }, [selectedJobId]);
    useEffect(() => { writeBinderSelection(designSelection.jobId, designSelection.ids); }, [designSelection]);
    const [nativeSelection, setNativeSelection] = useState(() => ({ jobId: selectedJobId, sources: readBinderNativeSources(selectedJobId), changed: false }));
    const selectedNativeSources = nativeSelection.jobId === selectedJobId ? nativeSelection.sources : readBinderNativeSources(selectedJobId);
    const setSelectedNativeSources = useCallback((sources: NativeCandidateSource[]) => {
        writeBinderNativeSources(selectedJobId, sources);
        setNativeSelection({ jobId: selectedJobId, sources, changed: true });
    }, [selectedJobId]);
    const [comparison, setComparison] = useState<{ jobId: string; ids: string[] }>();
    useEffect(() => {
        if (!requestedDesignId || !exactArtifactId) return;
        writeBinderCandidateDocuments(selectedJobId, { ...readBinderCandidateDocuments(selectedJobId), [requestedDesignId]: { artifact_id: exactArtifactId, ...(exactTargetState !== null ? { target_state: exactTargetState } : {}), ...(returnParams.get('model_number') !== null ? { model: Number(returnParams.get('model_number')) } : {}) } });
        const boundSelection = readRoundStorage<CandidateRef[]>(selectedJobId, 'selection', []);
        if (!boundSelection.some(ref => ref.kind === 'design' && ref.job_id === selectedJobId && ref.design_id === requestedDesignId && ref.document?.artifact_id === exactArtifactId && (ref.document?.target_state ?? null) === exactTargetState && (ref.document?.model ?? null) === (returnParams.get('model_number') === null ? null : Number(returnParams.get('model_number')))))
            setSelectedDesignIds(ids => ids.includes(requestedDesignId) ? ids : [...ids, requestedDesignId]);
    }, [selectedJobId, requestedDesignId, exactArtifactId, exactTargetState, returnParams, setSelectedDesignIds]);
    useEffect(() => {
        const syncDocumentRoute = (event: Event) => {
            const { jobId: owner, documents } = (event as CustomEvent).detail;
            if (owner !== selectedJobId || !requestedDesignId) return;
            const selector = documents[requestedDesignId];
            const params = new URLSearchParams(location.search);
            if (selector?.artifact_id) params.set('artifact_id', selector.artifact_id); else params.delete('artifact_id');
            if (selector?.target_state !== undefined) params.set('target_state', selector.target_state); else params.delete('target_state');
            if (selector?.model !== undefined) params.set('model_number', String(selector.model)); else params.delete('model_number');
            if (params.toString() !== new URLSearchParams(location.search).toString()) navigate(`${location.pathname}?${params}`, { replace: true });
        };
        window.addEventListener('bms:binder-documents', syncDocumentRoute);
        return () => window.removeEventListener('bms:binder-documents', syncDocumentRoute);
    }, [selectedJobId, requestedDesignId, location.pathname, location.search, navigate]);
    const mdRoute = (ref: CandidateRef, modelNumber?: number) => {
        const route = buildResultsViewerMolecularDynamicsRoute(ref.job_id, ref.kind === 'design' ? ref.design_id : null, {
            sourceRef: { kind: 'candidate', id: ref.job_id, candidate_ref: ref, ...(modelNumber !== undefined ? { model_number: modelNumber } : {}) },
            returnTo: `${location.pathname}${location.search}${location.hash}`,
        });
        return destinationLaunchContextId ? `${route}&launch_context_id=${encodeURIComponent(destinationLaunchContextId)}` : route;
    };
    const [iterationMessage, setIterationMessage] = useState<{ kind: 'success' | 'error'; text: string } | null>(null);
    const [overviewAnalysisActionErrors, setOverviewAnalysisActionErrors] = useState<Record<string, string>>({});
    const [outputSourceFilter, setOutputSourceFilter] = useState<OutputSourceFilter>('all');
    const [resultSetFilter, setResultSetFilter] = useState<ResultSetFilter>('all');
    const [antibodySourceFilter, setAntibodySourceFilter] = useState<OutputSourceFilter>('all');
    const manualOutputSourceSelectionRef = useRef(false);
    const outputSourceSelectionJobRef = useRef<string | null>(jobId || null);
    // Filter state
    const [sortField, setSortField] = useState<string>('name');
    const [sortDir, setSortDir] = useState<'asc' | 'desc'>('asc');
    const [filterText, setFilterText] = useState('');
    const [colorMode, setColorMode] = useState<'default' | 'plddt' | 'cdr' | 'frustration' | 'fampnn_psce'>('plddt');  // Structure coloring mode
    // Compare feature disabled for now:
    // const [showReferencePanel, setShowReferencePanel] = useState(false);
    // const [referenceStructures, setReferenceStructures] = useState<Array<{ url: string; format: 'pdb' | 'cif'; name: string }>>([]);
    const [selectedBackboneId, setSelectedBackboneId] = useState<number | null>(null);
    const [rfReviewSet, setRfReviewSet] = useState<RfReviewSet | null>(null);
    const [rfMetricScope, setRfMetricScope] = useState<RfScreeningScope>('cdr_loops');
    const [nativeQuery, setNativeQuery] = useState<NativeScalarQuery | null>({});
    const [nativeRetryFilters, setNativeRetryFilters] = useState<DesignFilters | null>(null);
    const [nativeExportScope, setNativeExportScope] = useState<'matching' | 'selected' | 'population'>('matching');
    const [plddtMin, setPlddtMin] = useState<number>(0);
    const [iptmMin, setIptmMin] = useState<number>(0);
    const [ipsaeMin, setIpsaeMin] = useState<number>(0);
    const [contactsMin, setContactsMin] = useState<number>(0);
    const [targetContactsMin, setTargetContactsMin] = useState<number>(0);
    const [binderSizeMin, setBinderSizeMin] = useState<string>('');
    const [binderSizeMax, setBinderSizeMax] = useState<string>('');
    const [cdrH1Min, setCdrH1Min] = useState<string>('');
    const [cdrH1Max, setCdrH1Max] = useState<string>('');
    const [cdrH2Min, setCdrH2Min] = useState<string>('');
    const [cdrH2Max, setCdrH2Max] = useState<string>('');
    const [cdrH3Min, setCdrH3Min] = useState<string>('');
    const [cdrH3Max, setCdrH3Max] = useState<string>('');
    const [rogMin, setRogMin] = useState<string>('');
    const [rogMax, setRogMax] = useState<string>('');
    const [rfdRogMin, setRfdRogMin] = useState<string>('');
    const [rfdRogMax, setRfdRogMax] = useState<string>('');
    const [epitopeMaxDist, setEpitopeMaxDist] = useState<string>('');
    const [targetMaxDist, setTargetMaxDist] = useState<string>('');
    // const MAX_COMPARE_VIEWERS = 3; // unused

    // Pagination state for large design sets
    const [pageSize, setPageSize] = useState<number>(100);
    const [currentPage, setCurrentPage] = useState<number>(1);
    const [topSelectionCount, setTopSelectionCount] = useState<string>('25');
    const [boltzgenClusterMode, setBoltzgenClusterMode] = useState<BoltzgenClusterMode>('exact_sequence');
    const [savedFilterSetName, setSavedFilterSetName] = useState<string>('');
    const [appliedSavedFilterSetId, setAppliedSavedFilterSetId] = useState<string | null>(null);
    const [savedReviewFilterSetsOverride, setSavedReviewFilterSetsOverride] = useState<SavedReviewFilterSet[] | null>(null);
    const [sequenceCopyFeedback, setSequenceCopyFeedback] = useState<'full' | 'fasta' | 'error' | null>(null);
    const [filterDraft, setFilterDraft] = useState<FilterDraftState>({
        sortField: 'name',
        sortDir: 'asc',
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
        rogMin: '',
        rogMax: '',
        rfdRogMin: '',
        rfdRogMax: '',
        epitopeMaxDist: '',
        targetMaxDist: '',
    });
    const jobSelectorRef = useRef<HTMLDivElement | null>(null);
    const overviewAnalysisMenuRef = useRef<HTMLDivElement | null>(null);

    useEffect(() => {
        setSequenceCopyFeedback(null);
        setOverviewAnalysisActionErrors({});
    }, [selectedDesignId]);

    useEffect(() => {
        if (!sequenceCopyFeedback) return undefined;
        const timeoutId = window.setTimeout(() => setSequenceCopyFeedback(null), 1800);
        return () => window.clearTimeout(timeoutId);
    }, [sequenceCopyFeedback]);

    const handleCopySequenceText = useCallback(async (text: string, kind: 'full' | 'fasta') => {
        try {
            await navigator.clipboard.writeText(text);
            setSequenceCopyFeedback(kind);
        } catch (error) {
            console.error('Failed to copy sequence text', error);
            setSequenceCopyFeedback('error');
        }
    }, []);

    useEffect(() => {
        if (!showOverviewAnalysisMenu) return;
        const handlePointerDown = (event: MouseEvent) => {
            const target = event.target as Node | null;
            if (!overviewAnalysisMenuRef.current?.contains(target)) {
                setShowOverviewAnalysisMenu(false);
            }
        };
        document.addEventListener('mousedown', handlePointerDown);
        return () => document.removeEventListener('mousedown', handlePointerDown);
    }, [showOverviewAnalysisMenu]);

    useEffect(() => {
        setIterationMessage(null);
        setSavedFilterSetName('');
    }, [selectedJobId, setSelectedDesignIds]);

    useEffect(() => {
        setShowOverviewAnalysisMenu(false);
    }, [selectedDesignId]);

    useEffect(() => {
        setAppliedSavedFilterSetId(null);
    }, [selectedJobId]);

    useEffect(() => {
        setSavedReviewFilterSetsOverride(null);
    }, [selectedJobId]);

    useEffect(() => {
        setFilterDraft({
            sortField,
            sortDir,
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
        });
    }, [
        sortField,
        sortDir,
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

    const updateFilterDraft = <K extends keyof FilterDraftState>(key: K, value: FilterDraftState[K]) => {
        setFilterDraft((current) => ({ ...current, [key]: value }));
    };

    const applyDraftFilters = () => {
        setSortField(filterDraft.sortField);
        setSortDir(filterDraft.sortDir);
        setPlddtMin(filterDraft.plddtMin);
        setIptmMin(filterDraft.iptmMin);
        setIpsaeMin(filterDraft.ipsaeMin);
        setContactsMin(filterDraft.contactsMin);
        setTargetContactsMin(filterDraft.targetContactsMin);
        setBinderSizeMin(filterDraft.binderSizeMin);
        setBinderSizeMax(filterDraft.binderSizeMax);
        setCdrH1Min(filterDraft.cdrH1Min);
        setCdrH1Max(filterDraft.cdrH1Max);
        setCdrH2Min(filterDraft.cdrH2Min);
        setCdrH2Max(filterDraft.cdrH2Max);
        setCdrH3Min(filterDraft.cdrH3Min);
        setCdrH3Max(filterDraft.cdrH3Max);
        setEpitopeMaxDist(filterDraft.epitopeMaxDist);
        setTargetMaxDist(filterDraft.targetMaxDist);
        setRogMin(filterDraft.rogMin);
        setRogMax(filterDraft.rogMax);
        setRfdRogMin(filterDraft.rfdRogMin);
        setRfdRogMax(filterDraft.rfdRogMax);
    };

    const filterDraftDirty = (
        filterDraft.sortField !== sortField ||
        filterDraft.sortDir !== sortDir ||
        filterDraft.plddtMin !== plddtMin ||
        filterDraft.iptmMin !== iptmMin ||
        filterDraft.ipsaeMin !== ipsaeMin ||
        filterDraft.contactsMin !== contactsMin ||
        filterDraft.targetContactsMin !== targetContactsMin ||
        filterDraft.binderSizeMin !== binderSizeMin ||
        filterDraft.binderSizeMax !== binderSizeMax ||
        filterDraft.cdrH1Min !== cdrH1Min ||
        filterDraft.cdrH1Max !== cdrH1Max ||
        filterDraft.cdrH2Min !== cdrH2Min ||
        filterDraft.cdrH2Max !== cdrH2Max ||
        filterDraft.cdrH3Min !== cdrH3Min ||
        filterDraft.cdrH3Max !== cdrH3Max ||
        filterDraft.rogMin !== rogMin ||
        filterDraft.rogMax !== rogMax ||
        filterDraft.rfdRogMin !== rfdRogMin ||
        filterDraft.rfdRogMax !== rfdRogMax ||
        filterDraft.epitopeMaxDist !== epitopeMaxDist ||
        filterDraft.targetMaxDist !== targetMaxDist
    );

    const handleDraftFilterKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
        if (event.key === 'Enter') {
            event.preventDefault();
            applyDraftFilters();
        }
    };

    return { navigate, location, queryClient, selectedJobId, showOverviewAnalysisMenu, setShowOverviewAnalysisMenu, activeTab, setActiveTab, returnParams, returnTo, safeReturnTo, isPopulationsView, populationRunId, openPopulationsView, closePopulationsView, setPopulationRunId, requestedDesignId, exactJobScope, destinationLaunchContextId, exactArtifactId, exactTargetState, localDesignId, setSelectedDesignId, selectedDesignId, internalDesignSelection, selectDesign, designSelection, setDesignSelection, selectedDesignIds, setSelectedDesignIds, nativeSelection, setNativeSelection, selectedNativeSources, setSelectedNativeSources, comparison, setComparison, mdRoute, iterationMessage, setIterationMessage, overviewAnalysisActionErrors, setOverviewAnalysisActionErrors, outputSourceFilter, setOutputSourceFilter, resultSetFilter, setResultSetFilter, antibodySourceFilter, setAntibodySourceFilter, manualOutputSourceSelectionRef, outputSourceSelectionJobRef, sortField, setSortField, sortDir, setSortDir, filterText, setFilterText, colorMode, setColorMode, selectedBackboneId, setSelectedBackboneId, rfReviewSet, setRfReviewSet, rfMetricScope, setRfMetricScope, nativeQuery, setNativeQuery, nativeRetryFilters, setNativeRetryFilters, nativeExportScope, setNativeExportScope, plddtMin, setPlddtMin, iptmMin, setIptmMin, ipsaeMin, setIpsaeMin, contactsMin, setContactsMin, targetContactsMin, setTargetContactsMin, binderSizeMin, setBinderSizeMin, binderSizeMax, setBinderSizeMax, cdrH1Min, setCdrH1Min, cdrH1Max, setCdrH1Max, cdrH2Min, setCdrH2Min, cdrH2Max, setCdrH2Max, cdrH3Min, setCdrH3Min, cdrH3Max, setCdrH3Max, rogMin, setRogMin, rogMax, setRogMax, rfdRogMin, setRfdRogMin, rfdRogMax, setRfdRogMax, epitopeMaxDist, setEpitopeMaxDist, targetMaxDist, setTargetMaxDist, pageSize, setPageSize, currentPage, setCurrentPage, topSelectionCount, setTopSelectionCount, boltzgenClusterMode, setBoltzgenClusterMode, savedFilterSetName, setSavedFilterSetName, appliedSavedFilterSetId, setAppliedSavedFilterSetId, savedReviewFilterSetsOverride, setSavedReviewFilterSetsOverride, sequenceCopyFeedback, setSequenceCopyFeedback, filterDraft, setFilterDraft, jobSelectorRef, overviewAnalysisMenuRef, handleCopySequenceText, updateFilterDraft, applyDraftFilters, filterDraftDirty, handleDraftFilterKeyDown, jobId };
}

export type ResultsCoreState = ReturnType<typeof useResultsCoreState>;
