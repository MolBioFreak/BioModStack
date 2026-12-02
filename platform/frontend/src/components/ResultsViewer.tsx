import { SelectedStructureAnalysis } from './frustratometer/SelectedStructureAnalysis';
import { resolveApiResourceUrl } from '../runtime/tailnetEnvironment';
import type { NativeScalarQuery } from '../lib/scientificAnalytics';
import { MSA_POLICY } from '../lib/msaPolicy';
import { predictionDisplayLabel, predictionJobLabel } from '../lib/designFriendlyLabel';
import { canonicalScalars, scalarCell, scalarEvidence, NativeScalarControls, usePredictionScalars } from './predictionScalarEvidence';
import { Fragment, Suspense, useState, useEffect, useMemo, useRef, useCallback } from 'react';
import { MaturationEvidence } from './MaturationEvidence';
import { parseScientificPae } from '../lib/scientificViewerIdentity';
import { hashKey, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useParams, useNavigate, useLocation } from 'react-router-dom';

import { CheckpointReview } from './CheckpointReview';
import { RemoteResultsPrompt } from './RemoteResultsPrompt';
import { RemoteDiagnosticsPrompt } from './RemoteDiagnosticsPrompt';
import { buildFileDownloadUrl, buildFileStreamUrl, fetchJobs, fetchJobById, fetchDesignById, fetchDesigns, exportNativeResults, fetchDesignAnalysis, triggerDesignAnalysis, fetchBackboneSummary, launchAntibodyIteration, launchManualMutagenesis, saveReviewFilterSet, deleteReviewFilterSet, continueProteinLocalReview, analyzeLoopCandidates, fetchChainPairIptm } from '../lib/api';
import { ExecutionTargetPicker } from './ExecutionTargetPicker';
import { isNgsJob, ngsResultHref } from '../lib/ngsResultRouting';
import { isCategoryVisible, jobCategory } from '../lib/jobCategories';
import { useJobCategoryVisibility } from '../lib/useJobCategoryVisibility';
import { JobCategoryFilter } from './dashboard/JobCategoryFilter';
import type {
    AntibodyData,
    AntibodyCdrIndelConfig,
    AntibodyIterationAction,
    ChainMetric,
    ContactMapData,
    Design,
    FampnnPsceProfile,
    IpsaeInterfaceAnalysis,
    DesignFilters,
    DesignSortField,
    Job,
    ManualMutagenesisConfig,
    PersistedAnalysisRun,
    RfScreeningScope,
    StructureAnalysis,
} from '../lib/api';
import { isAntibodyRefinementMode } from '../lib/antibodyRefinementMode';
import {
    getOutputSourceBadgeClass,
    getOutputSourceLabel,
    inferDesignResultSet,
    inferDesignOutputSource,
    type AnalysisLens,
    type OutputSourceFilter,
    type ResultSetFilter,
} from './designOutputSource';
import {
    getClientDerivedResultsPolicy,
    shouldFetchBackboneSummary,
} from '../lib/clientDerivedResultsPolicy';
import { jobPollingInterval } from '../lib/queryPolling';
import {
    getReviewColumnCapabilities,
    getUnsupportedResultReason,
    getVisibleReviewTabs,
    isAnalyzerAvailable,
    isUnsupportedResult,
    supportsAnalyzer,
    supportsViewerCapability,
} from '../lib/resultCapabilities';

import { BinderPredictionEvidence } from './BinderPredictionEvidence';
import { CandidateRoundProgress } from './CandidateRoundProgress';
import { ProteinDesignPanel } from './ProteinDesignWorkflow';
import { readRoundStorage, type CandidateRef } from '../lib/binderSelectedRound';
import NativeSequenceResults, { nativeSequenceResultKind } from './NativeSequenceResults';
import { fetchNativeBinderGeneration, isNativeBinderGeneration, nativeCandidateRoute } from '../lib/nativeBinderResults';
import { readBinderSelection, writeBinderSelection, readBinderCandidateDocuments, writeBinderCandidateDocuments, readBinderNativeSources, writeBinderNativeSources, type NativeCandidateSource } from '../lib/binderContinuation';
import { BinderResultFamily } from './BinderResultFamily';
import {
    hasFrustratometerResultSurface,
    parseWorkflowResultViewState,
    updateWorkflowResultViewSearch,
    type WorkflowResultModel,
} from './frustratometer/frustratometerResultSurface';
import { buildWorkflowModelResults, primaryWorkflowResultModel } from './frustratometer/frustratometerWorkflowModelResults';
import { buildResultsViewerMolecularDynamicsRoute } from './gen2StartingStructureState.js';
import { ModelIntegrationControl, useModelIntegrationConfig } from './ModelIntegrationControl';
import {
    cloneDefaultFrustratometerSettings,
    hydrateFrustratometerSettings,
    type FrustratometerSettings,
} from '../lib/frustratometerApi';
import { buildAntibodyContinuationParamOverrides } from './antibodyContinuationParams.js';
import {
    saveAntibodyRefinementLaunchState,
    type AntibodyRefinementLaunchState,
} from '../lib/refinementLaunchState';
import {
    AnalyticsDashboard,
    BatchComparePane,
    BindCraft2JobResults,
    BinderResultComparison,
    BinderSelectedControls,
    BlindPoseSelectedControls,
    ConformationalMappingViewer,
    DataViewerLanding,
    DesignComparePane,
    FrustratometerResultsViewer,
    FrustratometerSettingsPanel,
    MDResultsPane,
    MolstarViewer,
    NativeBinderGenerationResults,
    StabilityHeatmap,
    StructurePredictionResults,
    StructurePredictionWorkspace,
    StructureViewerPane,
} from '../features/results/lazyComponents';
import {
    CLIENT_RENDER_SORT_FIELDS,
    MAX_BULK_SELECTION_DESIGNS,
    OUTPUT_SOURCE_BUTTON_LABELS,
    OUTPUT_SOURCE_FILTER_ORDER,
    PAGE_SIZE_OPTIONS,
    RESULT_SET_BUTTON_LABELS,
    REVIEW_TAB_DEFINITIONS,
    RF_SCOPE_LABELS,
    SCOPED_OUTPUT_SOURCE_FILTERS,
    SERVER_SORT_FIELDS,
    SORT_OPTIONS,
    STRUCTURE_PREDICTION_MODELS,
} from '../features/results/constants';
import type {
    AntibodyLoopRow,
    BoltzgenClusterMode,
    FilterDraftState,
    ReviewSourceSelectorValue,
    RfReviewSet,
    SavedReviewFilterSet,
    SavedReviewFilterState,
    TabId,
} from '../features/results/types';
import {
    compareRfEngagement,
    formatApiErrorMessage,
    formatMetric,
    formatMetricRange,
    formatPersistedAnalysisStatus,
    getBindingTier,
    getDesignSelectorMetricLabel,
    getFriendlyDesignName,
    getMetricColor,
    getPersistedAnalysisStatusClass,
    getRfScreenStatus,
    hasExplicitBinderTargetRoles,
    inferPreferredOutputSource,
    isAnalysisLensOutputSource,
    isScopedOutputSourceFilter,
} from '../features/results/metricHelpers';
import {
    asRecord,
    formatLineagePathSummary,
    formatSequenceViewerText,
    formatSourceSummary,
    getAvailableCdrLoopIds,
    getCalibyScalar,
    getFampnnMaxResiduePsce,
    getFampnnRecord,
    getPpiflowAnchorRecord,
    getPpiflowRecord,
    getPpiflowSampleIndex,
    getPpiflowScoreRecord,
    getPpiflowSourceKey,
    getPpiflowSourceName,
    getPpiflowSourceOrdinal,
    parseStageSequenceEntries,
} from '../features/results/modelRecordHelpers';
import {
    coerceGateBackboneSummary,
    coerceSavedReviewFilterSets,
    compareDesignsByField,
    getAuthoritativeDesignLens,
    getDefaultSortDirection,
    getLineageFamily,
    getPreferredRfMetricScope,
    getRfLoopEntries,
    getRfLoopSummary,
    getRfReviewSetLabel,
    isFiniteNumber,
    isPostRfantibodyStage,
    isStageReviewJob,
    isTableColumnSortable,
    normalizeLoopScopeLabel,
    sanitizeDesignForReview,
    savedReviewStatesEqual,
} from '../features/results/reviewSortFilterHelpers';
import { buildBoltzgenClusters } from '../features/results/boltzgenClusterHelpers';
import {
    buildJobSelectorOptions,
    filterJobSelectorOptions,
    groupJobSelectorOptions,
} from '../features/results/jobSelectorHelpers';
import {
    buildSelectedDesignLineageRows,
    buildSelectedDesignPpiflowLoopRows,
    buildSelectedDesignPpiflowSummaryRows,
    buildSelectedDesignSequenceSource,
    buildSelectedDesignStageSettings,
    buildSelectedDesignStageSettingsRows,
} from '../features/results/designDetailBuilders';
import { buildSelectedDesignMetricCards } from '../features/results/designMetricCardBuilders';
import {
    buildOverviewStats,
    buildReviewBackboneRows,
    buildRfReviewFallbackStats,
} from '../features/results/overviewStatsBuilders';
import {
    buildOverviewAnalysisItems,
    buildStructureViewerAnalyses,
} from '../features/results/analysisSummaryBuilders';
import { useOverviewAnalysis } from '../features/results/hooks/useOverviewAnalysis';

export function ResultsViewer() {
    return <Suspense fallback={<p role="status">Loading Results view…</p>}><ResultsViewerContent /></Suspense>;
}

function ResultsViewerContent() {
    const { jobId } = useParams();
    const navigate = useNavigate();
    const location = useLocation();
    const frustratometerIntegrationQuery = useModelIntegrationConfig('pytorch_frustratometer');
    const queryClient = useQueryClient();

    // State
    const selectedJobId = jobId || ''; // The route is the sole Job selection authority.
    const [categoryVisibility, setCategoryVisibility] = useJobCategoryVisibility('results', { ngs: false, alignments: true });
    const [showJobSelectorMenu, setShowJobSelectorMenu] = useState(false);
    const [jobSelectorSearch, setJobSelectorSearch] = useState('');
    const [debouncedJobSelectorSearch, setDebouncedJobSelectorSearch] = useState('');
    const [showOverviewAnalysisMenu, setShowOverviewAnalysisMenu] = useState(false);
    const [activeTab, setActiveTab] = useState<TabId>(() => new URLSearchParams(location.search).get('view') === 'structure' ? 'structure' : 'overview');
    const returnParams = new URLSearchParams(location.search);
    const returnTo = returnParams.get('return_to') ?? '';
    const safeReturnTo = /^\/designs\/[^\\\s?#]+(?:[?#][^\\\r\n]*)?$/.test(returnTo) ? returnTo : null;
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
        params.delete('artifact_id'); params.delete('target_state');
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
    }, [selectedJobId, requestedDesignId, exactArtifactId, exactTargetState, setSelectedDesignIds]);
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
    const [showCdrIndelModal, setShowCdrIndelModal] = useState(false);
    const [showManualMutagenesisModal, setShowManualMutagenesisModal] = useState(false);
    const [cdrIndelConfig, setCdrIndelConfig] = useState<AntibodyCdrIndelConfig>({
        loop_ids: [],
        variants_per_design: 10,
        allow_insertions: true,
        allow_deletions: true,
        indel_sizes: [1, 2],
        indel_probability: 0.1,
        allowed_aas: [], // Empty means all allowed
        predictor: 'protenix',
        msa_provider: 'colabfold_api',
    });
    const [manualMutagenesisConfig, setManualMutagenesisConfig] = useState<ManualMutagenesisConfig & { mutation_sets_text: string }>({
        chain_id: '',
        mutation_sets: [],
        mutation_sets_text: '',
        predictor: 'protenix',
        msa_provider: 'colabfold_api',
    });

    const [pipelineOverrides, setPipelineOverrides] = useState({
        run_structure_validation: false,
        structure_validator: 'boltz2',
        run_ppiflow: false,
        maturation_redesign_temp: 0.01,
        lock_target_chains: true,
        lock_antibody_framework: true,
        run_frustratometer: false,
        interactive_gating: true,
    });
    const [frustratometerSettings, setFrustratometerSettings] = useState<FrustratometerSettings>(() => (
        cloneDefaultFrustratometerSettings()
    ));
    const frustratometerSettingsControl = (
        <Suspense fallback={null}>
            <FrustratometerSettingsPanel
                value={frustratometerSettings}
                onChange={setFrustratometerSettings}
                compact
            />
        </Suspense>
    );
    const workflowOnlyRefinement = true;
    const [showParamOverrides, setShowParamOverrides] = useState(false);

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
        const timer = window.setTimeout(
            () => setDebouncedJobSelectorSearch(jobSelectorSearch.trim()),
            250,
        );
        return () => window.clearTimeout(timer);
    }, [jobSelectorSearch]);

    // Fetch a recent working set, then ask the server when the operator searches.
    const {
        data: jobsData,
        isLoading: jobsLoading,
        isError: jobsError,
        error: jobsQueryError,
        refetch: refetchJobs,
    } = useQuery({
        queryKey: ['jobs', 'include_children', 'summary', debouncedJobSelectorSearch, categoryVisibility.ngs, categoryVisibility.alignments],
        queryFn: ({ signal }) => fetchJobs({
            include_children: true,
            limit: 100,
            summary: true,
            q: debouncedJobSelectorSearch || undefined,
            exclude_ngs: !categoryVisibility.ngs,
            exclude_alignments: !categoryVisibility.alignments,
        }, undefined, signal),
    });
    const {
        data: routedJobData,
        isLoading: routedJobLoading,
        isError: routedJobError,
        error: routedJobQueryError,
        refetch: refetchRoutedJob,
    } = useQuery({
        queryKey: ['job', jobId, 'direct'],
        queryFn: () => fetchJobById(jobId!),
        enabled: Boolean(jobId),
        retry: false,
        refetchInterval: (query) => {
            const job = query.state.data?.data;
            if (nativeSequenceResultKind(job) || isNativeBinderGeneration(job) || (job?.model_id === 'esmfold2' && job.mode === 'blind_pose')
                || (job?.model_id === 'ligandmpnn' && job.mode === 'interface_context')) {
                return job?.status === 'queued' || job?.status === 'running' ? jobPollingInterval(1500, query) : false;
            }
            return false;
        },
    });
    const routedJob = routedJobData?.data;
    const jobs = useMemo(() => {
        const baseJobs = jobsData?.data.jobs ?? [];
        if (!routedJob) {
            return baseJobs;
        }
        if (!baseJobs.some((job: Job) => job.id === routedJob.id)) {
            return [routedJob, ...baseJobs];
        }
        return baseJobs.map((job: Job) => job.id === routedJob.id ? routedJob : job);
    }, [jobsData?.data.jobs, routedJob]);
    const selectorJobs = useMemo(() => jobs.filter((j: Job) => isCategoryVisible(j, categoryVisibility)), [jobs, categoryVisibility]);
    // Native NGS and family alignment results have their own workspaces.
    const nonNgsJobs = useMemo(() => jobs.filter((j: Job) => !isNgsJob(j) && jobCategory(j) !== 'alignments'), [jobs]);
    const jobsById = useMemo(
        () => new Map(nonNgsJobs.map((job: Job) => [job.id, job])),
        [nonNgsJobs],
    );
    const activeJob = useMemo(
        () => nonNgsJobs.find((j: Job) => j.id === selectedJobId),
        [nonNgsJobs, selectedJobId]
    );
    const primaryResultModelId = activeJob ? primaryWorkflowResultModel(activeJob) : 'workflow';
    const { model: resultSurface } = parseWorkflowResultViewState(location.search, { availableModelIds: [], primaryModelId: primaryResultModelId });
    useEffect(() => {
        const params = activeJob?.params;
        if (!params) return;
        const persisted = params.frustratometer_settings;
        if (persisted !== undefined) {
            try {
                setFrustratometerSettings(hydrateFrustratometerSettings(persisted));
            } catch {
                setFrustratometerSettings(cloneDefaultFrustratometerSettings());
            }
        }
        if (typeof params.run_frustratometer === 'boolean') {
            setPipelineOverrides((current) => ({
                ...current,
                run_frustratometer: params.run_frustratometer as boolean,
            }));
        }
    }, [activeJob?.id]);
    const frustratometerSurfaceAvailable = hasFrustratometerResultSurface(activeJob);
    const activeParentJob = useMemo(
        () => activeJob?.parent_job_id ? nonNgsJobs.find((j: Job) => j.id === activeJob.parent_job_id) : undefined,
        [nonNgsJobs, activeJob?.parent_job_id]
    );
    const activeChildJobs = useMemo(
        () => activeJob
            ? nonNgsJobs.filter((job: Job) => job.parent_job_id === activeJob.id)
            : [],
        [activeJob, nonNgsJobs],
    );
    const activeJobHasDesignBearingChildren = useMemo(
        () => activeChildJobs.some((job) => (job.design_count || 0) > 0),
        [activeChildJobs],
    );
    const selectableLineageChildJobs = useMemo(
        () => nonNgsJobs.filter((job: Job) => {
            if (!job.parent_job_id || (job.design_count || 0) <= 0) return false;
            const parentJob = jobsById.get(job.parent_job_id);
            if (!parentJob) return true;
            return Boolean(parentJob.awaiting_input) || parentJob.status === 'awaiting_input' || (parentJob.design_count || 0) === 0;
        }),
        [jobsById, nonNgsJobs],
    );
    const selectableLineageChildJobIds = useMemo(
        () => new Set(selectableLineageChildJobs.map((job) => job.id)),
        [selectableLineageChildJobs],
    );
    const selectedLineageGroupKey = useMemo(() => {
        if (!activeJob?.parent_job_id || !selectableLineageChildJobIds.has(activeJob.id)) return null;
        return `${activeJob.parent_job_id}:${getLineageFamily(activeJob)}`;
    }, [activeJob, selectableLineageChildJobIds]);
    const jobSelectorOptions = useMemo(
        () => buildJobSelectorOptions(selectorJobs, jobsById, selectableLineageChildJobIds),
        [jobsById, selectorJobs, selectableLineageChildJobIds],
    );
    const filteredJobSelectorOptions = useMemo(
        () => filterJobSelectorOptions(jobSelectorOptions, jobSelectorSearch),
        [jobSelectorOptions, jobSelectorSearch],
    );
    const groupedJobSelectorOptions = useMemo(
        () => groupJobSelectorOptions(filteredJobSelectorOptions),
        [filteredJobSelectorOptions],
    );
    const isAntibodyContext = useMemo(() => {
        if (!activeJob) return false;
        const modelId = (activeJob.model_id || '').toLowerCase();
        const mode = (activeJob.mode || '').toLowerCase();
        return (
            modelId === 'rfantibody' ||
            modelId === 'rfantibody2' ||
            modelId === 'fampnn_child' ||
            modelId === 'ppiflow' ||
            (modelId === 'boltzgen' && mode === 'nanobody_binder') ||
            isAntibodyRefinementMode(mode)
        );
    }, [activeJob]);
    // A Resequence loop paused at its validation gate reuses the working-set panel (select designs,
    // Continue Workflow, optional PyTorch Frustratometer). Antibody jobs keep their own refinement wording.
    const isResequenceReviewContext = Boolean(activeJob?.awaiting_input)
        && String(activeJob?.awaiting_stage || '').toLowerCase() === 'post_structure_validation'
        && activeJob?.model_id === 'protein_modification_experimental'
        && activeJob?.mode === 'region_redesign';
    const showReviewWorkingSetPanel = isAntibodyContext || isResequenceReviewContext;
    const showBinderTargetConfidence = useMemo(() => hasExplicitBinderTargetRoles(activeJob), [activeJob]);
    const rfRawCount = Number(activeJob?.awaiting_payload?.raw_candidate_count || 0);
    const rfFilteredCount = Number(activeJob?.awaiting_payload?.filtered_candidate_count || 0);
    const persistedSavedReviewFilterSets = useMemo(
        () => coerceSavedReviewFilterSets(activeJob?.saved_selection_sets ?? activeJob?.awaiting_payload?.review_filter_sets),
        [activeJob?.awaiting_payload?.review_filter_sets, activeJob?.saved_selection_sets],
    );
    const savedReviewFilterSets = useMemo(
        () => savedReviewFilterSetsOverride ?? persistedSavedReviewFilterSets,
        [persistedSavedReviewFilterSets, savedReviewFilterSetsOverride],
    );
    const appliedSavedReviewFilterSet = useMemo(
        () => (appliedSavedFilterSetId
            ? savedReviewFilterSets.find((filterSet) => filterSet.id === appliedSavedFilterSetId) ?? null
            : null),
        [appliedSavedFilterSetId, savedReviewFilterSets],
    );
    const availableCdrLoopIds = useMemo(() => getAvailableCdrLoopIds(activeJob), [activeJob]);

    useEffect(() => {
        const heavyLoops = availableCdrLoopIds.filter((loopId) => loopId.startsWith('H'));
        const preferredLoop = heavyLoops.includes('H3') ? ['H3'] : heavyLoops.slice(0, 1);
        const fallbackLoops = preferredLoop.length > 0 ? preferredLoop : availableCdrLoopIds.slice(0, 1);
        setCdrIndelConfig((current) => ({
            ...current,
            loop_ids: (() => {
                const kept = current.loop_ids.filter((loopId) => availableCdrLoopIds.includes(loopId));
                return kept.length > 0 ? kept : fallbackLoops;
            })(),
        }));
    }, [availableCdrLoopIds]);

    useEffect(() => {
        const antibodyChains = String(activeJob?.params?.antibody_chains || '')
            .split(',')
            .map((value) => value.trim().toUpperCase())
            .filter(Boolean);
        const preferredChain = antibodyChains[0] || '';
        if (!preferredChain) return;
        setManualMutagenesisConfig((current) => current.chain_id ? current : { ...current, chain_id: preferredChain });
    }, [activeJob?.params?.antibody_chains]);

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
        if (routedJob && isNgsJob(routedJob)) {
            navigate(ngsResultHref(routedJob.id, location.search), { replace: true });
        } else if (routedJob && jobCategory(routedJob) === 'alignments') {
            navigate(`/alignments/jobs/${encodeURIComponent(routedJob.id)}${location.search}`, { replace: true });
        }
    }, [routedJob, location.search, navigate]);

    useEffect(() => {
        if (requestedDesignId || !activeJob?.parent_job_id || !activeParentJob) return;
        if ((activeJob.design_count || 0) > 0) return;
        const parentOwnsInteractiveReview = Boolean(activeParentJob.awaiting_input) || activeParentJob.status === 'awaiting_input';
        if (!parentOwnsInteractiveReview) return;
        if (selectedJobId === activeParentJob.id) return;
        setSelectedDesignId('');
        setCurrentPage(1);
        navigate(`/designs/${activeParentJob.id}${location.search}`, { replace: true });
    }, [
        activeJob?.design_count,
        activeJob?.id,
        activeJob?.parent_job_id,
        activeParentJob,
        navigate,
        selectedJobId,
        requestedDesignId,
        location.search,
    ]);

    useEffect(() => {
        if (requestedDesignId || !activeJob) return;
        if (Boolean(activeJob.awaiting_input) || activeJob.status === 'awaiting_input') return;
        if ((activeJob.design_count || 0) > 0) return;

        const designBearingChildren = activeChildJobs.filter((job) => (job.design_count || 0) > 0);
        if (designBearingChildren.length !== 1) return;

        const childJob = designBearingChildren[0];
        if (!childJob?.id || selectedJobId === childJob.id) return;

        setSelectedDesignId('');
        setCurrentPage(1);
        navigate(`/designs/${childJob.id}${location.search}`, { replace: true });
    }, [
        activeChildJobs,
        activeJob,
        navigate,
        selectedJobId,
        requestedDesignId,
        location.search,
    ]);

    const handleSelectJob = useCallback((newId: string, replace = false) => {
        setSelectedDesignId('');
        setCurrentPage(1); // Reset pagination when switching jobs
        setShowJobSelectorMenu(false);
        setJobSelectorSearch('');
        if (newId) {
            const params = new URLSearchParams(location.search);
            if (newId !== selectedJobId) {
                ['design_id', 'artifact_id', 'target_state', 'native_candidate', 'native_scope', 'native_page', 'result_model', 'frustratometer_candidate', 'candidate_id', 'invocation_id'].forEach(key => params.delete(key));
            }
            const query = params.toString();
            const selected = jobs.find(job => job.id === newId);
            const destination = selected && jobCategory(selected) === 'alignments'
                ? `/alignments/jobs/${encodeURIComponent(newId)}${query ? `?${query}` : ''}`
                : selected && isNgsJob(selected)
                    ? ngsResultHref(newId, query ? `?${query}` : '')
                    : `/designs/${newId}${query ? `?${query}` : ''}`;
            navigate(destination, replace ? { replace: true } : undefined);
        } else {
            navigate('/designs', replace ? { replace: true } : undefined);
        }
    }, [navigate, location.search, selectedJobId, jobs]);
    useEffect(() => {
        if (!showJobSelectorMenu) return;
        const handlePointerDown = (event: MouseEvent) => {
            const target = event.target as Node | null;
            if (!jobSelectorRef.current?.contains(target)) {
                setShowJobSelectorMenu(false);
                setJobSelectorSearch('');
            }
        };
        document.addEventListener('mousedown', handlePointerDown);
        return () => document.removeEventListener('mousedown', handlePointerDown);
    }, [showJobSelectorMenu]);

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
    const activeSavedSubsetDesignIds = hasExplicitReviewSelection && appliedSavedReviewFilterSet?.design_ids?.length
        ? appliedSavedReviewFilterSet.design_ids
        : appliedSavedReviewFilterSet?.filter_state.native_snapshot ? [] : undefined;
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
    const nativeResultsAvailable = ['boltz', 'boltz2', 'protenix', 'boltz_cp_experimental', 'esmfold2'].includes(scopedModelId ?? primaryResultModelId);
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
    }), [exactJobScope, nativeRetryFilters, nativeResults, nativeQuery, scopedModelId, selectedJobId, isReviewStageJob, filterText, pageSize, currentPage, apiSortField, sortDir, selectedBackboneId, plddtMin, iptmMin, ipsaeMin, contactsMin, targetContactsMin, epitopeMaxDistValue, targetMaxDistValue, binderSizeMinValue, binderSizeMaxValue, cdrH1MinValue, cdrH1MaxValue, cdrH2MinValue, cdrH2MaxValue, cdrH3MinValue, cdrH3MaxValue, rogMinValue, rogMaxValue, rfdRogMinValue, rfdRogMaxValue, activeRfArtifactGroup, activeSavedSubsetDesignIds, activeJob?.design_count, activeJobHasDesignBearingChildren, backboneFilterApplies, forceBulkLoadForSorting]);
    useEffect(() => { setSelectedDesignId(''); setCurrentPage(1); setNativeQuery({}); setNativeRetryFilters(null); }, [selectedJobId, resultSurface]);
    const bulkSelectionFilters = useMemo<DesignFilters>(() => ({
        ...designQueryFilters,
        limit: MAX_BULK_SELECTION_DESIGNS,
        offset: 0,
    }), [designQueryFilters]);

    const nativeReadScope = hashKey([{...designQueryFilters, limit: undefined, offset: undefined}]);
    const priorNativeRead = useRef({scope: '', identity: ''});
    const [nativeReadChanged, setNativeReadChanged] = useState(false);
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
    }, [location.pathname, location.search, navigate, resultSurface]);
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
        [isPostRFantibodyReview, showPpiflowColumns, tableReviewCapabilities],
    );
    useEffect(() => {
        if (selectedDesign && !visibleReviewTabs.some((tab) => tab.id === activeTab)) {
            setActiveTab('overview');
        }
    }, [activeTab, visibleReviewTabs, selectedDesign]);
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
    }, [backboneFilterApplies, selectedBackboneId, reviewBackboneRows]);

    const { data: structureAnalysisRun, error: structureAnalysisQueryError } = useOverviewAnalysis<StructureAnalysis>(
        selectedDesignId, 'structure_summary',
        !!selectedDesignId && selectedDesignCanRunStructureSummary && (activeTab === 'structure' || activeTab === 'overview'),
        activeTab === 'overview', ['residue_count', 'chain_count'],
    );
    const structureAnalysis = structureAnalysisRun?.status === 'completed'
        ? (structureAnalysisRun.result as StructureAnalysis | null)
        : null;
    const runStructureAnalysis = useMutation({
        mutationFn: async () => {
            if (!selectedDesignId) {
                throw new Error('No design selected');
            }
            const response = await triggerDesignAnalysis<StructureAnalysis>(selectedDesignId, 'structure_summary');
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['design-analysis', 'structure_summary', selectedDesignId] });
        },
    });
    const structureAnalysisBusy = runStructureAnalysis.isPending
        || structureAnalysisRun?.status === 'queued'
        || structureAnalysisRun?.status === 'running';
    const structureViewerAnalysisEnabled = !!selectedDesignId && selectedDesignSupportsStructureViewer && (activeTab === 'overview' || activeTab === 'structure');

    const { data: antibodyAnalysisRun, error: antibodyAnalysisQueryError } = useQuery({
        queryKey: ['design-analysis', 'antibody_annotation_pack', selectedDesignId],
        queryFn: () => (
            selectedDesignId
                ? fetchDesignAnalysis<AntibodyData>(selectedDesignId, 'antibody_annotation_pack').then((response) => response.data)
                : null
        ),
        enabled: !!selectedDesignId && selectedDesignCanRunAntibodyAnalysis && (activeTab === 'antibody' || activeTab === 'structure' || activeTab === 'overview'),
        retry: false,
        refetchInterval: (query) => {
            const status = (query.state.data as PersistedAnalysisRun<AntibodyData> | null | undefined)?.status;
            return status === 'queued' || status === 'running' ? jobPollingInterval(1500, query) : false;
        },
    });
    const antibodyData = antibodyAnalysisRun?.status === 'completed'
        ? (antibodyAnalysisRun.result as AntibodyData | null)
        : null;
    const runAntibodyAnalysis = useMutation({
        mutationFn: async () => {
            if (!selectedDesignId) {
                throw new Error('No design selected');
            }
            const response = await triggerDesignAnalysis<AntibodyData>(selectedDesignId, 'antibody_annotation_pack');
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['design-analysis', 'antibody_annotation_pack', selectedDesignId] });
        },
    });
    const antibodyAnalysisBusy = runAntibodyAnalysis.isPending
        || antibodyAnalysisRun?.status === 'queued'
        || antibodyAnalysisRun?.status === 'running';
    const antibodyAnalysisStatus = antibodyAnalysisRun?.status ?? 'missing';
    const antibodyAnalysisStatusCopy = antibodyAnalysisStatus === 'completed'
        ? 'Cached'
        : antibodyAnalysisStatus === 'running'
            ? 'Running'
            : antibodyAnalysisStatus === 'queued'
                ? 'Queued'
                : antibodyAnalysisStatus === 'failed'
                    ? 'Failed'
                    : 'Not computed';
    const autoTriggeredAntibodyAnalysisRef = useRef<Set<string>>(new Set());
    useEffect(() => {
        if (activeTab !== 'antibody' || !selectedDesignId || !selectedDesignCanRunAntibodyAnalysis) return;
        if (antibodyAnalysisStatus !== 'missing' || antibodyAnalysisBusy) return;
        if (autoTriggeredAntibodyAnalysisRef.current.has(selectedDesignId)) return;
        autoTriggeredAntibodyAnalysisRef.current.add(selectedDesignId);
        runAntibodyAnalysis.mutate();
    }, [activeTab, selectedDesignId, selectedDesignCanRunAntibodyAnalysis, antibodyAnalysisBusy, antibodyAnalysisStatus, runAntibodyAnalysis]);

    const { data: chainMetricsAnalysisRun, error: chainMetricsAnalysisQueryError } = useOverviewAnalysis<Record<string, ChainMetric>>(
        selectedDesignId, 'chain_metrics',
        structureViewerAnalysisEnabled && selectedDesignCanRunChainMetrics,
        activeTab === 'overview', ['chain_count'],
    );
    const chainMetricsAnalysis = chainMetricsAnalysisRun?.status === 'completed'
        ? (chainMetricsAnalysisRun.result as Record<string, ChainMetric> | null)
        : null;
    const runChainMetricsAnalysis = useMutation({
        mutationFn: async () => {
            if (!selectedDesignId) {
                throw new Error('No design selected');
            }
            const response = await triggerDesignAnalysis<Record<string, ChainMetric>>(selectedDesignId, 'chain_metrics');
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['design-analysis', 'chain_metrics', selectedDesignId] });
        },
    });
    const chainMetricsAnalysisBusy = runChainMetricsAnalysis.isPending
        || chainMetricsAnalysisRun?.status === 'queued'
        || chainMetricsAnalysisRun?.status === 'running';

    const [fampnnRequestedPolicy, setFampnnRequestedPolicy] = useState<{ designId: string; params: Record<string, unknown> } | null>(null);
    const fampnnActiveParams = fampnnRequestedPolicy?.designId === selectedDesignId ? fampnnRequestedPolicy.params : {};
    const { data: fampnnPsceProfileAnalysisRun } = useQuery({
        queryKey: ['design-analysis', 'fampnn_psce_profile', selectedDesignId, fampnnActiveParams],
        queryFn: () => (
            selectedDesignId
                ? fetchDesignAnalysis<FampnnPsceProfile>(selectedDesignId, 'fampnn_psce_profile', fampnnActiveParams).then((response) => response.data)
                : null
        ),
        enabled: structureViewerAnalysisEnabled && selectedDesignCanRunSequenceAnalysis && selectedDesignLens === 'fampnn',
        staleTime: 60000,
        refetchInterval: (query) => {
            const status = (query.state.data as PersistedAnalysisRun<FampnnPsceProfile> | null | undefined)?.status;
            return status === 'queued' || status === 'running' ? jobPollingInterval(1500, query) : false;
        },
    });
    const fampnnPsceProfileAnalysis = fampnnPsceProfileAnalysisRun?.status === 'completed'
        ? (fampnnPsceProfileAnalysisRun.result as FampnnPsceProfile | null)
        : null;
    const runFampnnPsceProfileAnalysis = useMutation({
        mutationFn: async (params: Record<string, unknown> = {}) => {
            if (!selectedDesignId) {
                throw new Error('No design selected');
            }
            const response = await triggerDesignAnalysis<FampnnPsceProfile>(selectedDesignId, 'fampnn_psce_profile', params);
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['design-analysis', 'fampnn_psce_profile', selectedDesignId] });
        },
    });
    const fampnnPsceProfileAnalysisBusy = runFampnnPsceProfileAnalysis.isPending
        || fampnnPsceProfileAnalysisRun?.status === 'queued'
        || fampnnPsceProfileAnalysisRun?.status === 'running';

    const { data: ipsaeAnalysisRun, error: ipsaeAnalysisQueryError } = useOverviewAnalysis<IpsaeInterfaceAnalysis>(
        selectedDesignId, 'ipsae_interface',
        structureViewerAnalysisEnabled && selectedDesignCanRunIpsae,
        activeTab === 'overview', ['ipsae'], undefined, ['ipsae_chain_pair'],
    );
    const ipsaeAnalysis = ipsaeAnalysisRun?.status === 'completed'
        ? (ipsaeAnalysisRun.result as IpsaeInterfaceAnalysis | null)
        : null;
    const runIpsaeAnalysis = useMutation({
        mutationFn: async () => {
            if (!selectedDesignId) {
                throw new Error('No design selected');
            }
            const response = await triggerDesignAnalysis<IpsaeInterfaceAnalysis>(selectedDesignId, 'ipsae_interface');
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['design-analysis', 'ipsae_interface', selectedDesignId] });
        },
    });
    const ipsaeAnalysisBusy = runIpsaeAnalysis.isPending
        || ipsaeAnalysisRun?.status === 'queued'
        || ipsaeAnalysisRun?.status === 'running';

    const { data: paeMatrixAnalysisRun, error: paeMatrixAnalysisQueryError } = useQuery({
        queryKey: ['design-analysis', 'pae_matrix', selectedDesignId],
        queryFn: () => (
            selectedDesignId
                ? fetchDesignAnalysis<unknown>(selectedDesignId, 'pae_matrix', { max_size: 200 }).then((response) => response.data)
                : null
        ),
        enabled: structureViewerAnalysisEnabled && selectedDesignCanRunPaeMatrix,
        staleTime: 60000,
        refetchInterval: (query) => {
            const status = (query.state.data as PersistedAnalysisRun<unknown> | null | undefined)?.status;
            return status === 'queued' || status === 'running' ? jobPollingInterval(1500, query) : false;
        },
    });
    const paeMatrixSummary = useMemo(() => {
        const raw = !hasNativeSpatialDocument && paeMatrixAnalysisRun?.status === 'completed' ? paeMatrixAnalysisRun.result : null;
        if (!raw) return null;
        if (typeof raw === 'object' && 'schema_name' in raw && raw.schema_name === 'core_protein_viewer_metric') {
            const parsed = parseScientificPae(raw, selectedDesign?.scientific_structure_document,selectedDesignId ?? undefined);
            return parsed.status === 'ok' ? `${parsed.matrix.length} × ${parsed.matrix[0].length} matrix` : parsed.reason;
        }
        return typeof raw === 'object' && 'size' in raw && typeof raw.size === 'number' && Number.isSafeInteger(raw.size)
            ? `${raw.size} × ${raw.size} matrix` : null;
    }, [hasNativeSpatialDocument, paeMatrixAnalysisRun, selectedDesignId, selectedDesign?.scientific_structure_document]);
    const paeMatrixAnalysis = !hasNativeSpatialDocument && paeMatrixAnalysisRun?.status === 'completed'
        ? (paeMatrixAnalysisRun.result ?? null)
        : null;
    const runPaeMatrixAnalysis = useMutation({
        mutationFn: async () => {
            if (!selectedDesignId) {
                throw new Error('No design selected');
            }
            if (hasNativeSpatialDocument) throw new Error('Native PAE is read directly from the retained result');
            const response = await triggerDesignAnalysis<unknown>(selectedDesignId, 'pae_matrix', { max_size: 200 });
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['design-analysis', 'pae_matrix', selectedDesignId] });
        },
    });
    const paeMatrixAnalysisBusy = runPaeMatrixAnalysis.isPending
        || paeMatrixAnalysisRun?.status === 'queued'
        || paeMatrixAnalysisRun?.status === 'running';

    const { data: contactMapAnalysisRun, error: contactMapAnalysisQueryError } = useOverviewAnalysis<ContactMapData>(
        selectedDesignId, 'contact_map',
        structureViewerAnalysisEnabled && selectedDesignCanRunContactMap,
        activeTab === 'overview', ['size'], { max_size: 300 },
    );
    const contactMapAnalysis = contactMapAnalysisRun?.status === 'completed'
        ? (contactMapAnalysisRun.result as ContactMapData | null)
        : null;
    const runContactMapAnalysis = useMutation({
        mutationFn: async () => {
            if (!selectedDesignId) {
                throw new Error('No design selected');
            }
            const response = await triggerDesignAnalysis<ContactMapData>(selectedDesignId, 'contact_map', { max_size: 300 });
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['design-analysis', 'contact_map', selectedDesignId] });
        },
    });
    const contactMapAnalysisBusy = runContactMapAnalysis.isPending
        || contactMapAnalysisRun?.status === 'queued'
        || contactMapAnalysisRun?.status === 'running';

    const { data: chainPairIptmData, isLoading: chainPairIptmLoading } = useQuery({
        queryKey: ['design-chain-pair-iptm', selectedDesignId],
        queryFn: () => (
            selectedDesignId
                ? fetchChainPairIptm(selectedDesignId).then((response) => response.data)
                : null
        ),
        enabled: structureViewerAnalysisEnabled && selectedDesignCanRunIpsae,
        staleTime: 60000,
    });

    const onRunChainMetricsAnalysis = useCallback(() => {
        if (!selectedDesignId || chainMetricsAnalysisBusy) return;
        runChainMetricsAnalysis.mutate();
    }, [chainMetricsAnalysisBusy, runChainMetricsAnalysis, selectedDesignId]);
    const onRunFampnnPsceProfileAnalysis = useCallback((params: { chain_id: string; ignore_cbeta: boolean } | Record<string, never> = {}) => {
        if (!selectedDesignId || fampnnPsceProfileAnalysisBusy) return;
        setFampnnRequestedPolicy({ designId: selectedDesignId, params });
        runFampnnPsceProfileAnalysis.mutate(params);
    }, [fampnnPsceProfileAnalysisBusy, runFampnnPsceProfileAnalysis, selectedDesignId]);
    const onRunPaeMatrixAnalysis = useCallback(() => {
        if (!selectedDesignId || paeMatrixAnalysisBusy) return;
        runPaeMatrixAnalysis.mutate();
    }, [paeMatrixAnalysisBusy, runPaeMatrixAnalysis, selectedDesignId]);
    const onRunIpsaeAnalysis = useCallback(() => {
        if (!selectedDesignId || ipsaeAnalysisBusy) return;
        runIpsaeAnalysis.mutate();
    }, [ipsaeAnalysisBusy, runIpsaeAnalysis, selectedDesignId]);
    const onRunContactMapAnalysis = useCallback(() => {
        if (!selectedDesignId || contactMapAnalysisBusy) return;
        runContactMapAnalysis.mutate();
    }, [contactMapAnalysisBusy, runContactMapAnalysis, selectedDesignId]);
    const onRunStructureSummaryAnalysis = useCallback(() => {
        if (!selectedDesignId || structureAnalysisBusy) return;
        runStructureAnalysis.mutate();
    }, [runStructureAnalysis, selectedDesignId, structureAnalysisBusy]);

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
    const tableHasNativeConfidence = ['protenix', 'boltz2', 'boltz_cp_experimental', 'esmfold2'].includes(predictionModelId) || tableDesigns.some(canonicalScalars);
    const legacyTableScalars = usePredictionScalars(tableDesigns, activeTab === 'table' && !nativeResults);
    // Inspection uses the selected detail document; table cells stay page-bound.
    const inspectionDesigns = useMemo(() => {
        if (!selectedDesign) return tableDesigns;
        return tableDesigns.some(design => design.id === selectedDesign.id)
            ? tableDesigns.map(design => design.id === selectedDesign.id ? selectedDesign : design)
            : [selectedDesign, ...tableDesigns];
    }, [selectedDesign, tableDesigns]);
    const nativeEnvelope = displayedDesignsData?.data.scientific;
    const nativeMatchingIds = useMemo(() => new Set(nativeEnvelope?.ids ?? []), [nativeEnvelope?.ids]);
    useEffect(() => {
        if (!nativeEnvelope || showingPreviousPage) return;
        const prior = priorNativeRead.current;
        setNativeReadChanged(prior.scope === nativeReadScope && prior.identity !== nativeEnvelope.read_identity);
        priorNativeRead.current = {scope: nativeReadScope, identity: nativeEnvelope.read_identity};
    }, [nativeEnvelope?.read_identity, nativeReadScope, showingPreviousPage]);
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
    const activeBadgeLabel = useMemo(() => {
        if (activeJob?.model_id === 'bindcraft2') return 'Campaign results';
        if (nativeSequenceResultKind(activeJob)) return 'Native sequence results';
        if (publishedNativeJob) return publishedNativeTotal == null ? 'Native results' : `${publishedNativeTotal.toLocaleString()} generated candidates`;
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
    }, [activeJob, publishedNativeJob, publishedNativeTotal, activeCurrentSetLabel, isPostRFantibodyReview, outputSourceFilter, reviewSelectionRequired, tableDesigns.length, totalDesigns]);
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
    }, [designs, reviewSelectionRequired, selectedDesignId]);

    useEffect(() => {
        if (reviewSelectionRequired) return;
        if (activeTab !== 'structure') return;
        if (tableDesigns.length === 0) return;
        if (!selectedDesignId || !tableDesigns.some((design) => design.id === selectedDesignId)) {
            setSelectedDesignId(tableDesigns[0].id);
        }
    }, [activeTab, reviewSelectionRequired, tableDesigns, selectedDesignId]);

    useEffect(() => {
        if (!visibleSelectionRef.current) return;
        visibleSelectionRef.current.indeterminate = someVisibleSelected;
    }, [someVisibleSelected]);

    useEffect(() => {
        setIterationMessage(null);
        setSavedFilterSetName('');
    }, [selectedJobId, setSelectedDesignIds]);

    useEffect(() => {
        setShowOverviewAnalysisMenu(false);
    }, [selectedDesignId]);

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
    }, [selectedJobId, activeJob?.awaiting_stage, activeJob?.current_stage, activeJob?.awaiting_payload?.candidate_dir, designs, activeJob, displayedDesignsData, serverTotalDesigns]);

    useEffect(() => {
        setRfReviewSet(null);
        setSelectedBackboneId(null);
        setSelectedDesignId('');
    }, [selectedJobId, isPostRFantibodyReview]);

    useEffect(() => {
        if (!isPostRFantibodyReview) return;
        setSortField((current) => (current === 'name' ? 'backbone' : current));
    }, [selectedJobId, isPostRFantibodyReview]);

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

    const preferredRfMetricScope = useMemo(
        () => getPreferredRfMetricScope(activeJob, designs[0] || null),
        [activeJob, designs],
    );
    const selectedDesignRfLoopEntries = useMemo(() => getRfLoopEntries(selectedDesign), [selectedDesign]);
    const selectedDesignRfLoopSummary = useMemo(() => getRfLoopSummary(selectedDesign), [selectedDesign]);
    const rfMetricLabels = RF_SCOPE_LABELS[rfMetricScope];

    useEffect(() => {
        if (!isPostRFantibodyReview) return;
        setRfMetricScope(preferredRfMetricScope);
    }, [isPostRFantibodyReview, preferredRfMetricScope, selectedJobId]);
    const hasCdrAnnotation = Boolean(
        selectedDesign && (
            selectedDesign.cdr_h1_length ||
            selectedDesign.cdr_h2_length ||
            selectedDesign.cdr_h3_length ||
            selectedDesign.cdr_l1_length ||
            selectedDesign.cdr_l2_length ||
            selectedDesign.cdr_l3_length ||
            antibodyData?.cdr_lengths?.H1 ||
            antibodyData?.cdr_lengths?.H2 ||
            antibodyData?.cdr_lengths?.H3 ||
            antibodyData?.cdr_lengths?.L1 ||
            antibodyData?.cdr_lengths?.L2 ||
            antibodyData?.cdr_lengths?.L3
        )
    );
    const hasCdrOverlay = Boolean(antibodySelections?.length);
    useEffect(() => {
        if (selectedDesignLens === 'fampnn') {
            setColorMode('fampnn_psce');
            return;
        }
        if (selectedDesignLens === 'pytorch_frustratometer') {
            setColorMode('default');
            return;
        }
        if (selectedDesignLens === 'validation' || selectedDesignLens === 'protenix') {
            setColorMode('plddt');
            return;
        }
        if (hasCdrAnnotation && hasCdrOverlay) {
            setColorMode('cdr');
            return;
        }
        setColorMode('default');
    }, [hasCdrAnnotation, hasCdrOverlay, selectedDesignLens, selectedJobId]);
    const antibodyDesignGroups = useMemo(() => {
        const grouped: Record<OutputSourceFilter, typeof designs> = { all: [], rfantibody: [], boltzgen: [], fampnn: [], caliby: [], ppiflow: [], confornets: [], esmfold2: [], imported: [], validation: [] };
        for (const design of orderedDesigns) {
            if (!supportsViewerCapability(design, 'antibody_backbone_metrics')) continue;
            const source = inferDesignOutputSource(design);
            grouped.all.push(design);
            if (source !== 'all') grouped[source].push(design);
        }
        grouped.ppiflow.sort((a, b) => {
            const ordinalDelta = (getPpiflowSourceOrdinal(a) ?? Number.MAX_SAFE_INTEGER) - (getPpiflowSourceOrdinal(b) ?? Number.MAX_SAFE_INTEGER);
            if (ordinalDelta !== 0) return ordinalDelta;
            const sourceDelta = getPpiflowSourceKey(a).localeCompare(getPpiflowSourceKey(b));
            if (sourceDelta !== 0) return sourceDelta;
            return (getPpiflowSampleIndex(a) ?? Number.MAX_SAFE_INTEGER) - (getPpiflowSampleIndex(b) ?? Number.MAX_SAFE_INTEGER);
        });
        return grouped;
    }, [orderedDesigns]);
    const antibodyTabDesigns = useMemo(() => {
        if (antibodySourceFilter === 'all') return antibodyDesignGroups.all;
        return antibodyDesignGroups[antibodySourceFilter] || [];
    }, [antibodyDesignGroups, antibodySourceFilter]);
    const selectedDesignSource = selectedDesign ? inferDesignOutputSource(selectedDesign) : 'all';
    const selectedDesignProvenance = useMemo(() => asRecord(selectedDesign?.provenance), [selectedDesign?.provenance]);
    const selectedDesignFampnnPayload = useMemo(() => (
        getFampnnRecord(selectedDesign)
    ), [selectedDesign]);
    const selectedDesignFampnnMaxResiduePsce = useMemo(
        () => getFampnnMaxResiduePsce(selectedDesign),
        [selectedDesign],
    );
    const selectedDesignCalibyPottsEnergy = useMemo(
        () => getCalibyScalar(selectedDesign, 'caliby_potts_energy', 'U'),
        [selectedDesign],
    );
    const selectedDesignCalibyScPlddt = useMemo(
        () => getCalibyScalar(selectedDesign, 'caliby_sc_plddt', 'sc_plddt', 'avg_plddt', 'mean_plddt', 'plddt'),
        [selectedDesign],
    );
    const selectedDesignCalibyScRmsd = useMemo(
        () => getCalibyScalar(selectedDesign, 'caliby_sc_rmsd', 'sc_rmsd', 'rmsd', 'ca_rmsd', 'bb_rmsd', 'backbone_rmsd'),
        [selectedDesign],
    );
    const selectedDesignPpiflowRecord = useMemo(() => (
        getPpiflowRecord(selectedDesign)
    ), [selectedDesign]);
    const selectedDesignHasPpiflowLens = selectedDesignLens === 'ppiflow' || Boolean(selectedDesignPpiflowRecord);
    const selectedDesignSequenceSource = useMemo(
        () => buildSelectedDesignSequenceSource(activeJob, selectedDesign, selectedDesignFampnnPayload),
        [activeJob, selectedDesign, selectedDesignFampnnPayload],
    );
    const selectedDesignSequenceEntries = useMemo(
        () => parseStageSequenceEntries(
            selectedDesignSequenceSource.sequence,
            selectedDesignFampnnPayload?.chain_avg_psce,
            selectedDesign?.detected_antibody_chains,
        ),
        [selectedDesign?.detected_antibody_chains, selectedDesignFampnnPayload, selectedDesignSequenceSource],
    );
    const selectedDesignSequenceSourceLabel = selectedDesignSequenceSource.kind === 'stage'
        ? 'Stage-native sequence output'
        : 'Structure-derived binder sequence';
    const selectedDesignFullSequence = useMemo(
        () => selectedDesignSequenceEntries.map((entry) => entry.sequence).join(''),
        [selectedDesignSequenceEntries],
    );
    const selectedDesignFullSequenceFasta = useMemo(() => {
        if (selectedDesignSequenceEntries.length === 0) return '';
        const recordName = selectedDesign?.name?.trim() || 'selected_design';
        return selectedDesignSequenceEntries
            .map((entry) => `>${recordName}|chain_${entry.chain}\n${entry.sequence}`)
            .join('\n');
    }, [selectedDesign?.name, selectedDesignSequenceEntries]);
    const selectedDesignSequenceChainSummary = useMemo(
        () => selectedDesignSequenceEntries.map((entry) => `${entry.chain} (${entry.length} aa)`).join(' • '),
        [selectedDesignSequenceEntries],
    );
    const selectedDesignSequenceViewerText = useMemo(
        () => formatSequenceViewerText(selectedDesignSequenceEntries),
        [selectedDesignSequenceEntries],
    );
    const selectedDesignStageSettings = useMemo(
        () => buildSelectedDesignStageSettings(
            activeJob,
            selectedDesignHasPpiflowLens,
            selectedDesignPpiflowRecord,
            selectedDesignProvenance,
            selectedDesignSource,
        ),
        [activeJob, selectedDesignHasPpiflowLens, selectedDesignPpiflowRecord, selectedDesignProvenance, selectedDesignSource],
    );
    const activeJobSelectedLoops = useMemo(
        () => normalizeLoopScopeLabel(activeJob?.selected_loop_scope) || '',
        [activeJob?.selected_loop_scope]
    );
    const selectedDesignStageSettingsRows = useMemo(
        () => buildSelectedDesignStageSettingsRows(
            selectedDesignStageSettings,
            selectedDesignSource,
            selectedDesignPpiflowRecord,
            activeJobSelectedLoops,
        ),
        [activeJobSelectedLoops, selectedDesignPpiflowRecord, selectedDesignSource, selectedDesignStageSettings],
    );
    const selectedDesignPpiflowSummaryRows = useMemo(
        () => buildSelectedDesignPpiflowSummaryRows(
            selectedDesign,
            selectedDesignHasPpiflowLens,
            selectedDesignPpiflowRecord,
        ),
        [selectedDesign, selectedDesignHasPpiflowLens, selectedDesignPpiflowRecord],
    );
    const selectedDesignLineageRows = useMemo(
        () => buildSelectedDesignLineageRows(activeJob, selectedDesign),
        [activeJob, selectedDesign],
    );
    const selectedDesignPpiflowLoopRows = useMemo(
        () => buildSelectedDesignPpiflowLoopRows(selectedDesign, selectedDesignSupportsPpiFlowAnalysis),
        [selectedDesign, selectedDesignSupportsPpiFlowAnalysis],
    );

    const selectedDesignMetricCards = useMemo(
        () => buildSelectedDesignMetricCards({
            selectedDesign,
            selectedDesignSupportsPpiFlowAnalysis,
            selectedDesignSupportsAntibodyAnalysis,
            selectedDesignSupportsSequenceAnalysis,
            selectedDesignReviewCapabilities,
            selectedDesignSource,
            selectedDesignPpiflowRecord,
            selectedDesignProvenance,
            selectedDesignFampnnMaxResiduePsce,
            selectedDesignCalibyPottsEnergy,
            selectedDesignCalibyScPlddt,
            selectedDesignCalibyScRmsd,
            antibodyData,
            rfMetricScope,
            rfMetricLabels,
        }),
        [antibodyData, rfMetricLabels, rfMetricScope, selectedDesign, selectedDesignCalibyPottsEnergy, selectedDesignCalibyScPlddt, selectedDesignCalibyScRmsd, selectedDesignFampnnMaxResiduePsce, selectedDesignPpiflowRecord, selectedDesignProvenance, selectedDesignReviewCapabilities, selectedDesignSource, selectedDesignSupportsAntibodyAnalysis, selectedDesignSupportsPpiFlowAnalysis, selectedDesignSupportsSequenceAnalysis],
    );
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
    }, [overviewAnalysisItems, selectedDesignId]);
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
    }, [overviewAnalysisItems, selectedDesignId]);
    useEffect(() => {
        if (reviewSelectionRequired) return;
        if (activeTab !== 'antibody') return;
        if (!selectedDesignId && antibodyTabDesigns.length > 0) {
            setSelectedDesignId(antibodyTabDesigns[0].id);
            return;
        }
        if (selectedDesignId && antibodyTabDesigns.length > 0 && !antibodyTabDesigns.some((d) => d.id === selectedDesignId)) {
            setSelectedDesignId(antibodyTabDesigns[0].id);
        }
    }, [activeTab, antibodyTabDesigns, reviewSelectionRequired, selectedDesignId]);
    const antibodyLoopRows = useMemo<AntibodyLoopRow[]>(() => {
        if (!selectedDesign) return [];
        const rows: AntibodyLoopRow[] = [
            { chain: 'H', region: 'H1', sequence: selectedDesign.cdr_h1 ?? antibodyData?.cdrs?.H1 ?? null, length: selectedDesign.cdr_h1_length ?? antibodyData?.cdr_lengths?.H1 ?? antibodyData?.cdrs?.H1?.length ?? null },
            { chain: 'H', region: 'H2', sequence: selectedDesign.cdr_h2 ?? antibodyData?.cdrs?.H2 ?? null, length: selectedDesign.cdr_h2_length ?? antibodyData?.cdr_lengths?.H2 ?? antibodyData?.cdrs?.H2?.length ?? null },
            { chain: 'H', region: 'H3', sequence: selectedDesign.cdr_h3 ?? antibodyData?.cdrs?.H3 ?? null, length: selectedDesign.cdr_h3_length ?? antibodyData?.cdr_lengths?.H3 ?? antibodyData?.cdrs?.H3?.length ?? null },
            { chain: 'L', region: 'L1', sequence: selectedDesign.cdr_l1 ?? antibodyData?.cdrs?.L1 ?? null, length: selectedDesign.cdr_l1_length ?? antibodyData?.cdr_lengths?.L1 ?? antibodyData?.cdrs?.L1?.length ?? null },
            { chain: 'L', region: 'L2', sequence: selectedDesign.cdr_l2 ?? antibodyData?.cdrs?.L2 ?? null, length: selectedDesign.cdr_l2_length ?? antibodyData?.cdr_lengths?.L2 ?? antibodyData?.cdrs?.L2?.length ?? null },
            { chain: 'L', region: 'L3', sequence: selectedDesign.cdr_l3 ?? antibodyData?.cdrs?.L3 ?? null, length: selectedDesign.cdr_l3_length ?? antibodyData?.cdr_lengths?.L3 ?? antibodyData?.cdrs?.L3?.length ?? null },
        ];
        return rows.filter((row) => row.sequence || row.length || row.chain === 'H');
    }, [selectedDesign, antibodyData]);
    const antibodyTopFrustrationResidues = useMemo(() => {
        const rows = Array.isArray(selectedDesign?.frustration_residues) ? selectedDesign.frustration_residues : [];
        return [...rows]
            .filter((row) => row && typeof row.pos === 'number' && isFiniteNumber(row.frust))
            .sort((a, b) => Math.abs(b.frust) - Math.abs(a.frust))
            .slice(0, 8);
    }, [selectedDesign]);
    const antibodyHasAnnotation = antibodyLoopRows.some((row) => Boolean(row.sequence));
    // Detect structure format from file extension
    const structureFormat = selectedDesign?.pdb_path?.endsWith('.cif') ? 'cif' : 'pdb';
    const isLoading = designsLoading;

    // Quick stats for overview
    const statsDesigns = useClientSourcePagination ? sourceScopedDesigns : designs;
    const stats = useMemo(
        () => buildOverviewStats({
            nativeResults,
            statsDesigns,
            serverSummary: designsData?.data.summary,
            totalDesigns,
            useClientSourcePagination,
        }),
        [nativeResults, statsDesigns, designsData?.data.summary, totalDesigns, useClientSourcePagination],
    );
    const rfReviewFallbackStats = useMemo(
        () => buildRfReviewFallbackStats({
            isPostRFantibodyReview,
            reviewSelectionRequired,
            reviewBackboneRows,
            reviewBackboneTotal,
            rfReviewSet,
            rfFilteredCount,
        }),
        [isPostRFantibodyReview, reviewBackboneRows, reviewBackboneTotal, reviewSelectionRequired, rfFilteredCount, rfReviewSet],
    );
    const overviewStats = reviewSelectionRequired ? null : (stats ?? rfReviewFallbackStats);
    const usingReviewRepresentativeFallback = !stats && !!rfReviewFallbackStats;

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
    }, [appliedSavedReviewFilterSet, currentSavedFilterState]);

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

    const openPipelineReorchestration = (savedFilterSet?: SavedReviewFilterSet | null) => {
        if (!activeJob) {
            setIterationMessage({ kind: 'error', text: 'Select a job before opening Antibody Refinement.' });
            return;
        }
        if (reviewSelectionRequired && !savedFilterSet) {
            setIterationMessage({ kind: 'error', text: 'Select a live RF review set or saved dataset before opening Antibody Refinement.' });
            return;
        }

        const launchDesignIds = savedFilterSet ? [] : selectedDesignIds;
        const resolvedSavedFilterSet = savedFilterSet ?? (launchDesignIds.length === 0 ? loadedSavedReviewFilterSet : null);
        if (launchDesignIds.length === 0 && !resolvedSavedFilterSet) {
            setIterationMessage({
                kind: 'error',
                text: 'Select at least one design or load a saved dataset before opening Antibody Refinement.',
            });
            return;
        }

        const savedFilterState = resolvedSavedFilterSet?.filter_state ?? {};
        const savedSourceArtifactGroup = savedFilterState.rf_review_set === 'raw'
            ? 'raw'
            : savedFilterState.rf_review_set === 'filtered'
                ? 'filtered'
                : null;
        const savedSourceOutputFilter = typeof savedFilterState.output_source_filter === 'string'
            ? savedFilterState.output_source_filter
            : null;
        const savedSourceSortField = typeof savedFilterState.sort_field === 'string'
            ? savedFilterState.sort_field
            : null;
        const savedSourceSortDir = savedFilterState.sort_dir === 'desc' ? 'desc' : 'asc';
        const savedDatasetCount = resolvedSavedFilterSet?.design_ids?.length
            ?? resolvedSavedFilterSet?.visible_count
            ?? null;
        const launchDesignIdSet = launchDesignIds.length > 0 ? new Set(launchDesignIds) : null;
        const selectedLaunchDesigns = launchDesignIdSet
            ? designs.filter((design) => launchDesignIdSet.has(design.id))
            : [];
        const selectedLaunchSourceFilters = Array.from(new Set(
            selectedLaunchDesigns.map((design) => inferDesignOutputSource(design as UntypedApiValue))
        ));
        const launchSourceOutputFilter = resolvedSavedFilterSet
            ? savedSourceOutputFilter
            : selectedLaunchSourceFilters.length === 1
                ? selectedLaunchSourceFilters[0]
                : outputSourceFilter;
        const refinementLaunchState: AntibodyRefinementLaunchState = {
            refinementMode: true,
            sourceJobId: activeJob.id,
            sourceArtifactGroup: resolvedSavedFilterSet ? savedSourceArtifactGroup : activeRfArtifactGroup,
            sourceOutputSourceFilter: launchSourceOutputFilter,
            sourceSortField: resolvedSavedFilterSet ? savedSourceSortField : sortField,
            sourceSortDir: resolvedSavedFilterSet ? savedSourceSortDir : sortDir,
            sourceVisibleCount: resolvedSavedFilterSet ? savedDatasetCount : tableDesigns.length,
            sourceTotalCount: resolvedSavedFilterSet ? savedDatasetCount : totalDesigns,
            selectedDesignIds: launchDesignIds.length > 0 ? launchDesignIds : undefined,
            sourceSavedFilterSetId: resolvedSavedFilterSet?.id,
            sourceSavedFilterSetName: resolvedSavedFilterSet?.name,
            sourceSavedFilterSetCreatedAt: resolvedSavedFilterSet?.created_at,
            sourceSavedFilterSetDesignCount: savedDatasetCount,
            reviewFilterSetId: resolvedSavedFilterSet?.id,
            reviewFilterSetName: resolvedSavedFilterSet?.name,
            reviewFilterSetCreatedAt: resolvedSavedFilterSet?.created_at,
            reviewFilterSetDesignCount: savedDatasetCount,
        };

        saveAntibodyRefinementLaunchState(refinementLaunchState);

        const refinementQuery = new URLSearchParams({ template: 'binder_design', refinement: '1', return_to: `${location.pathname}${location.search}${location.hash}` });
        for (const key of ['launch_context_id', 'project_id', 'setup_context_id']) {
            const value = new URLSearchParams(location.search).get(key);
            if (value) refinementQuery.set(key, value);
        }
        navigate(`/submit?${refinementQuery}`, {
            state: {
                refinementMode: true,
                sourceJobId: activeJob.id,
                sourceArtifactGroup: refinementLaunchState.sourceArtifactGroup,
                sourceOutputSourceFilter: refinementLaunchState.sourceOutputSourceFilter,
                sourceSortField: refinementLaunchState.sourceSortField,
                sourceSortDir: refinementLaunchState.sourceSortDir,
                sourceVisibleCount: refinementLaunchState.sourceVisibleCount,
                sourceTotalCount: refinementLaunchState.sourceTotalCount,
                sourceSavedFilterSetId: refinementLaunchState.sourceSavedFilterSetId,
                sourceSavedFilterSetName: refinementLaunchState.sourceSavedFilterSetName,
                sourceSavedFilterSetCreatedAt: refinementLaunchState.sourceSavedFilterSetCreatedAt,
                sourceSavedFilterSetDesignCount: refinementLaunchState.sourceSavedFilterSetDesignCount,
                reviewFilterSetId: refinementLaunchState.reviewFilterSetId,
                reviewFilterSetName: refinementLaunchState.reviewFilterSetName,
                reviewFilterSetCreatedAt: refinementLaunchState.reviewFilterSetCreatedAt,
                reviewFilterSetDesignCount: refinementLaunchState.reviewFilterSetDesignCount,
            }
        });
    };

    const getErrorMessage = (error: unknown): string => {
        const detail = (error as UntypedApiValue)?.response?.data?.detail;
        if (typeof detail === 'string') return detail;
        if (Array.isArray(detail)) return detail.join(', ');
        if (detail && typeof detail === 'object') return JSON.stringify(detail);
        if (error instanceof Error) return error.message;
        return 'Launch failed';
    };

    const launchIterationMutation = useMutation({
        mutationFn: async ({
            action,
            cdrIndelConfig,
            paramOverrides,
            frustratometerSettings: iterationFrustratometerSettings,
        }: {
            action: AntibodyIterationAction;
            cdrIndelConfig?: AntibodyCdrIndelConfig;
            paramOverrides?: Record<string, unknown>;
            frustratometerSettings?: FrustratometerSettings;
        }) => {
            if (!selectedJobId) {
                throw new Error('Select a job before launching a new round.');
            }
            if (!canLaunchWorkingSet) {
                throw new Error('Select at least one design or load a saved dataset before launching a new round.');
            }
            return launchAntibodyIteration({
                source_job_id: selectedJobId,
                design_ids: selectedDesignIds,
                review_filter_set_id: activeLaunchReviewFilterSetId,
                action,
                cdr_indel_config: cdrIndelConfig,
                param_overrides: paramOverrides,
                frustratometer_settings: iterationFrustratometerSettings,
            });
        },
        onSuccess: (response) => {
            const launchedJobs = response.data.launched_jobs.length > 0
                ? response.data.launched_jobs
                : [response.data.launched_job];
            const launchedSummary = launchedJobs
                .map((job) => `${job.name} (${job.id})`)
                .join(', ');
            setIterationMessage({
                kind: 'success',
                text: `${response.data.message} New jobs: ${launchedSummary}.`,
            });
            setShowCdrIndelModal(false);
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            queryClient.invalidateQueries({ queryKey: ['jobs', 'include_children'] });
        },
        onError: (error) => {
            setIterationMessage({
                kind: 'error',
                text: getErrorMessage(error),
            });
        },
    });

    const launchManualMutagenesisMutation = useMutation({
        mutationFn: async () => {
            if (!selectedJobId) {
                throw new Error('Select a job before launching a new round.');
            }
            if (!canLaunchWorkingSet) {
                throw new Error('Select at least one design or load a saved dataset before launching a new round.');
            }
            const mutationSets = manualMutagenesisConfig.mutation_sets_text
                .split('\n')
                .map((entry) => entry.trim())
                .filter(Boolean);
            if (mutationSets.length === 0) {
                throw new Error('Add at least one manual mutation set, one per line.');
            }
            return launchManualMutagenesis({
                source_job_id: selectedJobId,
                design_ids: selectedDesignIds,
                review_filter_set_id: activeLaunchReviewFilterSetId,
                config: {
                    chain_id: manualMutagenesisConfig.chain_id?.trim() || undefined,
                    mutation_sets: mutationSets,
                    predictor: manualMutagenesisConfig.predictor,
                    msa_provider: manualMutagenesisConfig.msa_provider,
                },
            });
        },
        onSuccess: (response) => {
            const launchedJob = response.data.launched_job;
            setIterationMessage({
                kind: 'success',
                text: `${response.data.message} New job: ${launchedJob.name} (${launchedJob.id}).`,
            });
            setShowManualMutagenesisModal(false);
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            queryClient.invalidateQueries({ queryKey: ['jobs', 'include_children'] });
        },
        onError: (error) => {
            setIterationMessage({
                kind: 'error',
                text: getErrorMessage(error),
            });
        },
    });

    const continueProteinLocalReviewMutation = useMutation({
        mutationFn: async () => {
            if (!selectedJobId) {
                throw new Error('Select a paused Protein Local Redesign job before continuing.');
            }
            const designIds = selectedDesignIds.length > 0
                ? selectedDesignIds
                : (loadedSavedReviewFilterSet?.design_ids ?? []);
            if (!designIds.length) {
                throw new Error('Select at least one design or load a saved dataset before continuing.');
            }
            return continueProteinLocalReview(selectedJobId, designIds);
        },
        onSuccess: (response) => {
            setIterationMessage({
                kind: 'success',
                text: `${response.data.message} New job: ${response.data.new_job_name} (${response.data.new_job_id}).`,
            });
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            queryClient.invalidateQueries({ queryKey: ['jobs', 'include_children'] });
        },
        onError: (error) => {
            setIterationMessage({
                kind: 'error',
                text: getErrorMessage(error),
            });
        },
    });

    const [frustraLoopTarget, setFrustraLoopTarget] = useState<string | null>(null);
    const frustraLoopMutation = useMutation({
        mutationFn: async () => {
            if (!selectedJobId) throw new Error('Select a resequence job first.');
            const chosen = new Set(selectedDesignIds);
            const validDesignIds = designs.filter(design => chosen.has(design.id) && design.pdb_path).map(design => design.id);
            const designIds = validDesignIds.length > 0 ? validDesignIds : selectedDesignIds;
            if (!designIds.length) throw new Error('Select at least one design to analyze.');
            return analyzeLoopCandidates(selectedJobId, designIds, {
                execution_target_id: frustraLoopTarget,
                launch_context_id: destinationLaunchContextId,
                settings: frustratometerSettings,
            });
        },
        onSuccess: (response) => {
            setIterationMessage({ kind: 'success', text: `PyTorch Frustratometer analysis queued for ${response.data.analyses.length} design(s).` });
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
        },
        onError: (error) => setIterationMessage({ kind: 'error', text: getErrorMessage(error) }),
    });

    const launchBusy = launchIterationMutation.isPending || launchManualMutagenesisMutation.isPending || continueProteinLocalReviewMutation.isPending;
    const manualMutationSetCount = manualMutagenesisConfig.mutation_sets_text
        .split('\n')
        .map((entry) => entry.trim())
        .filter(Boolean).length;
    const showDataHubLanding = !activeJob
        && !jobsError
        && !routedJobError
        && !(jobsLoading || (jobId && routedJobLoading));
    const viewerShellClassName = showDataHubLanding
        ? 'mx-auto w-full max-w-[1180px]'
        : 'w-full';
    const resultModelSelector = <>
        {activeJob?.status === 'awaiting_input' && activeJob.awaiting_payload?.component_checkpoint && <CheckpointReview key={`${activeJob.id}:${activeJob.awaiting_payload.component_checkpoint.checkpoint_sha256}`} job={activeJob} launchContextId={destinationLaunchContextId} />}
        {activeJob && resultModelHierarchy.length > 1 ? (
        <nav aria-label="Workflow model results" className="flex flex-wrap gap-2 text-xs">
            {resultModelHierarchy.map((item) => <button
                key={item.modelId}
                type="button"
                aria-pressed={resultSurface === item.modelId}
                onClick={() => setResultSurface(item.modelId)}
                className={`rounded-lg border px-3 py-1.5 font-semibold ${resultSurface === item.modelId ? 'border-cyan-400/60 bg-cyan-500/15 text-cyan-100' : 'border-slate-700 text-slate-300 hover:border-slate-500'}`}
            >{item.label}</button>)}
        </nav>
    ) : null}</>;

    if (activeJob && activeJob.model_id !== 'conformational_mapping'
        && !designsLoading && new URLSearchParams(location.search).has('result_model')
        && !resultModelHierarchy.some(item => item.modelId === resultSurface)) {
        return <div role="alert">Requested model {resultSurface} is unavailable in this Job lineage. {resultModelSelector}</div>;
    }
    if (requestedDesignId && usesGenericDesignWorkbench && (selectedDesignError || (!selectedDesignLoading && !selectedDesign)
        || (scopedModelId && selectedDesign && selectedDesign.provenance?.producer_model_id !== scopedModelId))) {
        return <div role="alert">Requested Design {requestedDesignId} is unavailable in this Job lineage. No other candidate has been selected.</div>;
    }

    if (activeJob?.model_id === 'conformational_mapping') {
        if (!activeJob.conformational_mapping_request_id) {
            return <div role="alert" className="mx-auto mt-12 max-w-3xl rounded-xl border border-red-500/30 bg-red-500/10 p-6 text-red-200">
                Conformational Mapping request identity is unavailable for this job.
            </div>;
        }
        return <ConformationalMappingViewer requestId={activeJob.conformational_mapping_request_id} title={activeJob.name} job={activeJob} />;
    }
    if (activeJob && frustratometerSurfaceAvailable && resultSurface === 'pytorch_frustratometer') {
        return <div className="min-h-screen bg-slate-950 text-slate-200">
            <div className="mx-auto max-w-[1800px] px-6 pt-4">{resultModelSelector}</div>
            <Suspense fallback={<div className="p-8 text-sm text-slate-400">Loading Frustration Results...</div>}>
                <FrustratometerResultsViewer
                    key={activeJob.id}
                    job={activeJob}
                    onBack={activeJob.model_id === 'pytorch_frustratometer'
                        ? () => navigate('/results')
                        : () => setResultSurface(primaryResultModelId)}
                    backLabel={activeJob.model_id === 'pytorch_frustratometer' ? 'Jobs' : 'Workflow result'}
                    onOpenJob={handleSelectJob}
                />
            </Suspense>
        </div>;
    }

    const showResultFamily = !!activeJob && (
        ['bindcraft2', 'boltzgen', 'ppiflow', 'rfantibody', 'template_antibody_denovo', 'binder_refinement'].includes(activeJob.model_id)
        || !!nativeSequenceResultKind(activeJob)
        || isNativeBinderGeneration(activeJob)
        || !!(activeJob.lineage_root_job_id || activeJob.selection_source_job_id || activeJob.source_stage_job_id
            || activeJob.params?.lineage_root_job_id || activeJob.params?.iteration_source_root_job_id));
    const selectedCandidateDocuments = activeJob ? { ...readBinderCandidateDocuments(activeJob.id), ...(exactArtifactId && requestedDesignId ? { [requestedDesignId]: { artifact_id: exactArtifactId, ...(exactTargetState !== null ? { target_state: exactTargetState } : {}), ...(returnParams.get('model_number') !== null ? { model: Number(returnParams.get('model_number')) } : {}) } } : {}) } : {};
    const selectedCandidateControls = activeJob && <>
        <BinderSelectedControls key={`binder-${activeJob.id}`}
            sourceJobId={activeJob.id} selectedDesignIds={selectedDesignIds} selectedNativeSources={selectedNativeSources}
            operationScope={['rfd4_proteina', 'complexa'].includes(activeJob.model_id) || ['disco', 'laproteina'].includes(activeJob.params?.backend ?? activeJob.params?.generator) ? 'whole_composition' : undefined}
            projectDraftRef={returnParams.get('project_id') && returnParams.get('setup_context_id') ? { project_id: returnParams.get('project_id')!, setup_context_id: returnParams.get('setup_context_id')! } : undefined}
            launchContextId={destinationLaunchContextId}
            candidateDocuments={selectedCandidateDocuments}
            inspectDesignId={exactArtifactId ? requestedDesignId : undefined}
            onLegacyFullLoop={() => openPipelineReorchestration()}
            onClearSelection={() => { setSelectedDesignIds([]); setSelectedNativeSources([]); }}
            onOpenJob={handleSelectJob} />
        {selectedDesignIds.length > 0 && !((activeJob.model_id === 'esmfold2' && activeJob.mode === 'blind_pose')
            || (activeJob.model_id === 'ligandmpnn' && activeJob.mode === 'interface_context')) && <BlindPoseSelectedControls
            key={activeJob.id}
            sourceJobId={activeJob.id}
            launchContextId={destinationLaunchContextId}
            sourceModelId={activeJob.model_id}
            sourceParams={activeJob.params}
            selectedDesignIds={selectedDesignIds}
            resultJob={activeJob}
            onOpenJob={handleSelectJob}
        />}
    </>;

    const mdHandoffAvailable = Boolean(activeJob && selectedDesign && activeJob.status === 'completed'                                     && activeJob.model_id !== 'bindcraft2' && !isNativeBinderGeneration(activeJob)                                     && !isAntibodyContext && !hasExplicitBinderTargetRoles(activeJob)                                     && !activeJob.mode.includes('binder') && !activeJob.model_id.includes('binder')                                     && !['blind_pose', 'interface_context'].includes(activeJob.mode)                                     && !activeJob.provenance?.binder_round_request && !activeJob.provenance?.binder_round_step);
    const mdHandoffButton = (primary = false) => activeJob && selectedDesign ? (
                                    <button
                                        type="button"
                                        onClick={() => {
                                            if (!selectedDesign || !activeJob) return;
                                            // The MD wire accepts a document only with an artifact_id; a lone model number rides on the source.
                                            const selected = selectedCandidateDocuments[selectedDesign.id];
                                            const model = returnParams.get('model_number') ? Number(returnParams.get('model_number')) : undefined;
                                            const withDocument = Boolean(selected?.artifact_id);
                                            navigate(mdRoute({
                                                kind: 'design', job_id: selectedDesign.job_id ?? activeJob.id, design_id: selectedDesign.id,
                                                ...(withDocument ? { document: { ...selected, ...(model !== undefined ? { model } : {}) } } : {}),
                                            }, withDocument ? undefined : model));
                                        }}
                                        className={primary ? "spw-button spw-primary" : "rounded-lg border border-cyan-500/50 bg-cyan-500/10 px-2 py-1 font-semibold text-cyan-100 hover:bg-cyan-500/20"}
                                    >
                                        Use as MD starting structure
                                    </button>
    ) : null;

    // Keep the query/selection owner mounted while a lazy workspace loads.
    // Suspending above this owner reconnects its scope-reset effects on reveal.
    return (
        <Suspense fallback={<p role="status">Loading Results workspace…</p>}>
        <div className={`min-h-screen bg-slate-950 text-slate-200 ${showResultFamily ? 'bms-binder-results' : ''}`}>
            {/* Background */}
            <div className="fixed inset-0 pointer-events-none">
                <div className="absolute top-0 left-0 w-1/2 h-1/2 bg-blue-500/5 rounded-full blur-[150px]" />
                <div className="absolute bottom-0 right-0 w-1/2 h-1/2 bg-violet-500/5 rounded-full blur-[150px]" />
            </div>

            <div className={`relative z-10 px-3 sm:px-4 lg:px-5 xl:px-6 2xl:px-8 ${viewerShellClassName}`}>
                {/* Header */}
                <div className={`flex flex-col md:flex-row justify-between items-start md:items-center gap-4 ${predictionDataTable ? 'mb-2' : 'mb-6'}`}>
                    <div className="min-w-0 max-w-full">
                        <h1 className={`${predictionDataTable ? 'text-xl' : 'text-3xl'} font-bold text-white`}>Results Viewer</h1>
                        {safeReturnTo && <Link className="text-sm text-cyan-300" to={safeReturnTo}>← {returnParams.get('return_label')?.slice(0, 100) || 'Source candidate'}</Link>}
                        <p className={`text-slate-400 text-sm mt-1 [overflow-wrap:anywhere] ${predictionDataTable ? 'hidden' : ''}`}>
                            {activeJob ? <span title={activeJob.name}>{predictionDataTable ? predictionJobLabel(activeJob) : activeJob.name} • {activeJob.model_id}</span> : 'Import a dataset or open an existing workflow'}
                        </p>
                        <div className="mt-3">{resultModelSelector}</div>
                        {activeJob && (
                            <div className="mt-2 flex flex-wrap gap-2 text-[11px] text-slate-300">
                                {mdHandoffAvailable && !(predictionDataTable && activeTab === 'overview') && mdHandoffButton()}
                                {formatLineagePathSummary(
                                    activeJob.stage_family,
                                    activeJob.stage_mode,
                                    activeJob.source_stage_family,
                                    activeJob.source_stage_mode,
                                ) && (
                                    <span className="rounded-lg border border-slate-700 bg-slate-900/70 px-2 py-1">
                                        Path {formatLineagePathSummary(
                                            activeJob.stage_family,
                                            activeJob.stage_mode,
                                            activeJob.source_stage_family,
                                            activeJob.source_stage_mode,
                                        )}
                                    </span>
                                )}
                                {formatSourceSummary(activeJob) && (
                                    <span className="rounded-lg border border-slate-700 bg-slate-900/70 px-2 py-1">
                                        Source {formatSourceSummary(activeJob)}
                                    </span>
                                )}
                            </div>
                        )}
                    </div>

                    {/* Smart Job Selector */}
                    <div className="flex w-full flex-wrap items-center gap-3 md:w-auto md:flex-nowrap">
                        <div className="relative min-w-0 w-full md:w-auto" ref={jobSelectorRef}>
                            <button
                                type="button"
                                onClick={() => setShowJobSelectorMenu((current) => !current)}
                                className="flex w-full items-center justify-between gap-3 rounded-2xl border border-slate-700 bg-slate-900/80 px-4 py-3 text-left shadow-xl shadow-slate-950/30 transition-all hover:border-cyan-500/40 hover:bg-slate-900 md:w-[420px] md:min-w-[420px]"
                            >
                                <div className="min-w-0">
                                    <div className="truncate text-sm font-medium text-white">
                                        {activeJob ? <span title={activeJob.name}>{predictionDataTable ? predictionJobLabel(activeJob) : activeJob.name}</span> : 'Select a job...'}
                                    </div>
                                    <div className="truncate text-[11px] text-slate-400">
                                        {activeJob
                                            ? `${activeJob.model_id || activeJob.mode} • ${activeBadgeLabel}`
                                            : 'Search workflows or downstream stage groups'}
                                    </div>
                                </div>
                                <svg
                                    className={`h-5 w-5 shrink-0 text-slate-400 transition-transform ${showJobSelectorMenu ? 'rotate-180' : ''}`}
                                    fill="none"
                                    stroke="currentColor"
                                    viewBox="0 0 24 24"
                                >
                                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 9l-7 7-7-7" />
                                </svg>
                            </button>

                            {showJobSelectorMenu && (
                                <div className="absolute right-0 z-50 mt-2 w-[min(520px,calc(100vw-2rem))] overflow-hidden rounded-2xl border border-slate-700 bg-slate-900/98 shadow-2xl shadow-slate-950/70 backdrop-blur">
                                    <div className="border-b border-slate-800 p-3">
                                        <JobCategoryFilter value={categoryVisibility} onChange={setCategoryVisibility} />
                                        <input
                                            autoFocus
                                            type="text"
                                            value={jobSelectorSearch}
                                            onChange={(event) => setJobSelectorSearch(event.target.value)}
                                            placeholder="Search jobs, lineages, or stage families..."
                                            className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white outline-none placeholder:text-slate-500 focus:border-blue-500"
                                        />
                                    </div>
                                    <div className="max-h-[70vh] overflow-y-auto p-2">
                                        {jobsError ? (
                                            <DataViewerQueryError
                                                title="Job search failed"
                                                error={jobsQueryError}
                                                onRetry={() => { void refetchJobs(); }}
                                            />
                                        ) : groupedJobSelectorOptions.length === 0 ? (
                                            <div className="rounded-xl border border-slate-800 bg-slate-950/60 px-3 py-6 text-center text-sm text-slate-400">
                                                No jobs match this search.
                                            </div>
                                        ) : (
                                            <div className="space-y-3">
                                                {groupedJobSelectorOptions.map((group) => (
                                                    <div key={group.key}>
                                                        <div className="px-2 pb-1 text-[10px] font-semibold uppercase tracking-[0.18em] text-slate-500">
                                                            {group.label}
                                                        </div>
                                                        <div className="space-y-1">
                                                            {group.options.map((option) => {
                                                                const isSelected = option.value === selectedJobId || option.groupKey === selectedLineageGroupKey;
                                                                return (
                                                                    <button
                                                                        key={option.key}
                                                                        type="button"
                                                                        onClick={() => handleSelectJob(option.value)}
                                                                        className={`w-full rounded-xl border px-3 py-2 text-left transition-colors ${isSelected
                                                                            ? 'border-blue-500/60 bg-blue-500/12 text-white'
                                                                            : 'border-slate-800 bg-slate-950/50 text-slate-200 hover:border-slate-700 hover:bg-slate-900'
                                                                            }`}
                                                                    >
                                                                        <div className="truncate text-sm font-medium">
                                                                            {option.title}
                                                                        </div>
                                                                        <div className="truncate text-[11px] text-slate-400">
                                                                            {option.detail}
                                                                        </div>
                                                                    </button>
                                                                );
                                                            })}
                                                        </div>
                                                    </div>
                                                ))}
                                            </div>
                                        )}
                                    </div>
                                </div>
                            )}
                        </div>

                        {/* Quick job info badge */}
                        {activeJob && (
                            <div className="flex items-center gap-2 px-3 py-2 bg-slate-800/60 border border-slate-700 rounded-lg text-xs">
                                <span className={`w-2 h-2 rounded-full ${activeJob.status === 'completed' ? 'bg-emerald-400' :
                                    activeJob.status === 'running' ? 'bg-blue-400 animate-pulse' :
                                        activeJob.status === 'failed' ? 'bg-red-400' : 'bg-slate-400'
                                    }`}></span>
                                <span className="text-slate-300 font-medium">{activeBadgeLabel}</span>
                            </div>
                        )}
                    </div>
                </div>

                {activeJob && (
                    <>
                        <RemoteResultsPrompt job={activeJob} />
                        <RemoteDiagnosticsPrompt job={activeJob} />
                    </>
                )}

                {!activeJob && routedJobError && (
                    <DataViewerQueryError
                        title="Result unavailable"
                        error={routedJobQueryError}
                        onRetry={() => { void refetchRoutedJob(); }}
                    />
                )}

                {!activeJob && !routedJobError && jobsError && (
                    <DataViewerQueryError
                        title="Jobs could not be loaded"
                        error={jobsQueryError}
                        onRetry={() => { void refetchJobs(); }}
                    />
                )}

                {showDataHubLanding && (
                    <DataViewerLanding
                        jobs={nonNgsJobs}
                        jobsLoading={jobsLoading}
                        onBrowseJobs={() => {
                            setShowJobSelectorMenu(true);
                            setJobSelectorSearch('');
                        }}
                        onSelectJob={handleSelectJob}
                        onImportComplete={(job) => handleSelectJob(job.id)}
                    />
                )}

                {showResultFamily && <BinderResultFamily key={`family-${selectedJobId}`}
                    jobId={selectedJobId} launchContextId={destinationLaunchContextId} onOpenJob={handleSelectJob}
                    onCompareJobs={ids => setComparison({ jobId: selectedJobId, ids })} />}
                {showResultFamily && !isNativeBinderGeneration(activeJob) && <BinderResultComparison key={`comparison-${selectedJobId}`}
                    jobId={selectedJobId} jobIds={comparison?.jobId === selectedJobId ? comparison.ids : undefined}
                    // An untouched empty table is not a command to erase the comparison's saved selection.
                    selectedDesignIds={selectedDesignIds.length || (designSelection.jobId === selectedJobId && designSelection.changed) ? selectedDesignIds : undefined}
                    selectedNativeSources={selectedNativeSources.length || (nativeSelection.jobId === selectedJobId && nativeSelection.changed) ? selectedNativeSources : undefined}
                    candidateDocuments={Object.keys(selectedCandidateDocuments).length || (designSelection.jobId === selectedJobId && designSelection.changed) || (nativeSelection.jobId === selectedJobId && nativeSelection.changed) ? selectedCandidateDocuments : undefined}
                    launchContextId={destinationLaunchContextId} />}

                {activeJob?.sequence_design && !isNativeBinderGeneration(activeJob) && (
                    <ProteinDesignPanel title="Sequence design" description="Generation results remain unchanged. Each follow-on opens in its model’s native result view.">
                        <CandidateRoundProgress key={`sequence-${activeJob.id}`} jobId={activeJob.id} kind="sequence" />
                    </ProteinDesignPanel>
                )}
                {activeJob && activeJob.model_id === 'template_antibody_denovo' && (
                    <BinderPredictionEvidence jobId={selectedDesign?.job_id || selectedJobId} sourceDesignId={selectedDesign?.job_id ? selectedDesign.id : undefined} launchContextId={destinationLaunchContextId} />
                )}
                {activeJob && ((activeJob.model_id === 'esmfold2' && activeJob.mode === 'blind_pose')
                    || (activeJob.model_id === 'ligandmpnn' && activeJob.mode === 'interface_context')) &&
                    <BlindPoseSelectedControls key={activeJob.id} sourceJobId={activeJob.id}
                        launchContextId={destinationLaunchContextId}
                            sourceModelId={activeJob.model_id} sourceParams={activeJob.params}
                        selectedDesignIds={selectedDesignIds} resultJob={activeJob} onOpenJob={handleSelectJob} />}
                {activeJob && (
                    nativeSequenceResultKind(activeJob) ? (
                        <><NativeSequenceResults key={activeJob.id} job={activeJob} launchContextId={destinationLaunchContextId} />{selectedCandidateControls}</>
                    ) : activeJob.model_id === 'bindcraft2' ? (
                        <>
                            <BindCraft2JobResults key={selectedJobId} jobId={selectedJobId} status={activeJob.status}
                                launchContextId={destinationLaunchContextId} selectedDesignId={requestedDesignId}
                                selectedDesignIds={selectedDesignIds} onSelectedDesignIdsChange={setSelectedDesignIds}
                                selectedNativeSources={selectedNativeSources} onSelectedNativeSourcesChange={setSelectedNativeSources}
                                artifactId={exactArtifactId} targetState={exactTargetState}
                                onInspectDocument={(row, document) => { const route = new URL(nativeCandidateRoute(selectedJobId, row.design_id ?? '', document, destinationLaunchContextId), window.location.origin);
                                    if (!row.design_id) route.searchParams.delete('design_id');
                                    if (row.candidate_key) route.searchParams.set('native_candidate', row.candidate_key);
                                    const nativeScope = new URLSearchParams(window.location.search).get('native_scope');
                                    if (nativeScope) route.searchParams.set('native_scope', nativeScope);
                                    navigate(`${route.pathname}${route.search}`, { replace: true }); }} />
                            <SelectedCandidateOperations count={selectedDesignIds.length + selectedNativeSources.length}>{selectedCandidateControls}</SelectedCandidateOperations>
                        </>
                    ) : isNativeBinderGeneration(activeJob) ? (
                        <>
                            <NativeBinderGenerationResults key={selectedJobId}
                                jobId={selectedJobId} status={activeJob.status}
                                launchContextId={destinationLaunchContextId}
                                selectedDesignId={requestedDesignId}
                                selectedDesignIds={selectedDesignIds}
                                onSelectedDesignIdsChange={setSelectedDesignIds}
                                selectedNativeSources={selectedNativeSources} onSelectedNativeSourcesChange={setSelectedNativeSources}
                                artifactId={exactArtifactId} targetState={exactTargetState}
                                onInspectDocument={(row, document) => {
                                    const route = new URL(nativeCandidateRoute(selectedJobId, row.design_id ?? '', document, destinationLaunchContextId), window.location.origin);
                                    if (!row.design_id) route.searchParams.delete('design_id');
                                    if (row.candidate_key) route.searchParams.set('native_candidate', row.candidate_key);
                                    const nativeScope = new URLSearchParams(window.location.search).get('native_scope');
                                    if (nativeScope) route.searchParams.set('native_scope', nativeScope);
                                    navigate(`${route.pathname}${route.search}`, { replace: true });
                                }} />
                            <div className="mt-3 grid gap-2 md:grid-cols-2">
                                {showResultFamily && <BinderResultComparison key={`comparison-${selectedJobId}`}
                                    jobId={selectedJobId} jobIds={comparison?.jobId === selectedJobId ? comparison.ids : undefined}
                                    selectedDesignIds={selectedDesignIds.length || (designSelection.jobId === selectedJobId && designSelection.changed) ? selectedDesignIds : undefined}
                                    selectedNativeSources={selectedNativeSources.length || (nativeSelection.jobId === selectedJobId && nativeSelection.changed) ? selectedNativeSources : undefined}
                                    candidateDocuments={Object.keys(selectedCandidateDocuments).length || (designSelection.jobId === selectedJobId && designSelection.changed) || (nativeSelection.jobId === selectedJobId && nativeSelection.changed) ? selectedCandidateDocuments : undefined}
                                    launchContextId={destinationLaunchContextId} />}
                                {activeJob?.sequence_design && (
                                    <details className="rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                                        <summary className="cursor-pointer text-sm font-semibold text-slate-200">Sequence design</summary>
                                        <div className="mt-2"><ProteinDesignPanel title="Sequence design" description="Generation results remain unchanged. Each follow-on opens in its model’s native result view.">
                                            <CandidateRoundProgress key={`sequence-${activeJob.id}`} jobId={activeJob.id} kind="sequence" />
                                        </ProteinDesignPanel></div>
                                    </details>
                                )}
                            </div>
                            <details className="mt-3 rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                                <summary className="cursor-pointer text-sm font-semibold text-slate-200">Selected candidate operations ({selectedDesignIds.length + selectedNativeSources.length})</summary>
                                <div className="mt-3">{selectedCandidateControls}</div>
                            </details>
                        </>
                    ) : activeJob.model_id === 'molecular_dynamics' ? (
                        <MDResultsPane key={activeJob.id} jobId={activeJob.id} returnTo={typeof activeJob.params?.intent === 'object' && activeJob.params.intent !== null && 'return_to' in activeJob.params.intent && typeof activeJob.params.intent.return_to === 'string' ? activeJob.params.intent.return_to : undefined} />
                    ) : designsError && !nativeResults ? (
                        <DataViewerQueryError
                            title="Results could not be loaded"
                            error={designsQueryError}
                            onRetry={() => { void refetchDesigns(); }}
                        />
                    ) : (
                    <>
                        {isPostRFantibodyReview && <p className="mb-3 text-sm text-slate-300">
                            Paused after RFantibody backbone generation.
                            {gateRawBackboneSummary?.total != null && <> Raw {gateRawBackboneSummary.total}.</>}
                            {(gateFilteredBackboneSummary?.total != null || gateCandidateBackboneSummary?.total != null) && <> Screened {gateFilteredBackboneSummary?.total ?? gateCandidateBackboneSummary?.total}.</>}
                            {' '}{availableReviewBackboneFamilyCount} backbone families.
                        </p>}

                        {clientDerivedResultsBlocked && (
                            <div role="alert" className="mb-4 rounded-lg border border-amber-500/50 bg-amber-500/10 px-4 py-3 text-sm text-amber-100">
                                {clientDerivedResultsPolicy.message}
                            </div>
                        )}

                        {['protenix', 'boltz2', 'boltz_cp_experimental', 'esmfold2'].includes(predictionModelId) && !exactArtifactId
                            ? <SelectedCandidateOperations key={`prediction-operations-${activeJob.id}`} count={selectedDesignIds.length + selectedNativeSources.length}>{selectedCandidateControls}</SelectedCandidateOperations>
                            : selectedCandidateControls}

                        {/* Tabs */}
                        <div className="flex gap-1 mb-6 border-b border-slate-800 pb-px overflow-x-auto">
                            {visibleReviewTabs.map(tab => (
                                <button
                                    key={tab.id}
                                    onClick={() => setActiveTab(tab.id)}
                                    className={`px-5 py-2.5 text-sm font-medium rounded-t-lg transition-colors flex items-center gap-2 ${activeTab === tab.id
                                        ? 'bg-slate-800 text-white border-b-2 border-blue-500 -mb-px'
                                        : 'text-slate-400 hover:text-white hover:bg-slate-800/50'
                                        }`}
                                >
                                    {tab.icon && <span className="opacity-70 text-xs uppercase tracking-wider">{tab.icon}</span>}
                                    {tab.label}
                                </button>
                            ))}
                        </div>

                        {/* Global Pagination Bar - table/chart working sets only */}
                        {totalDesigns > 0 && activeTab !== 'structure' && (
                            <div className="flex items-center justify-between px-4 py-2 mb-2 bg-gradient-to-r from-slate-800/60 to-slate-900/60 rounded-lg border border-slate-700/50">
                                <div className="flex items-center gap-3">
                                    <span className="text-xs text-slate-400">
                                        {pageSize === 0 ? (
                                            <>Showing <span className="text-blue-400 font-semibold">all {totalDesigns.toLocaleString()}</span> {paginationSubject}</>
                                        ) : (
                                            <>Showing <span className="text-white font-medium">{((currentPage - 1) * pageSize) + 1}-{Math.min(currentPage * pageSize, totalDesigns)}</span> of <span className="text-blue-400 font-semibold">{totalDesigns.toLocaleString()}</span> {paginationSubject}</>
                                        )}
                                        {sortField !== 'name' && <span className="ml-2 text-emerald-400">(sorted by {sortField} {sortDir})</span>}
                                    </span>
                                    <select
                                        value={pageSize}
                                        onChange={(e) => {
                                            setPageSize(Number(e.target.value));
                                            setCurrentPage(1);
                                        }}
                                        className="bg-slate-700 border border-slate-600 rounded px-2 py-0.5 text-xs text-white cursor-pointer"
                                    >
                                        {PAGE_SIZE_OPTIONS.map(size => (
                                            <option key={size} value={size}>{size === 0 ? 'All' : `${size} per page`}</option>
                                        ))}
                                    </select>
                                </div>
                                {/* Only show nav if not viewing all */}
                                {pageSize !== 0 && totalPages > 1 && (
                                    <div className="flex items-center gap-1">
                                        <button
                                            onClick={() => setCurrentPage(1)}
                                            disabled={currentPage === 1}
                                            className="px-2 py-0.5 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded"
                                        >
                                            ⏮
                                        </button>
                                        <button
                                            onClick={() => setCurrentPage(p => Math.max(1, p - 1))}
                                            disabled={currentPage === 1}
                                            className="px-2 py-0.5 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded"
                                        >
                                            ←
                                        </button>
                                        <span className="px-2 py-0.5 text-xs text-white bg-blue-600/30 rounded border border-blue-500/40">
                                            {currentPage} / {totalPages}
                                        </span>
                                        <button
                                            onClick={() => setCurrentPage(p => Math.min(totalPages, p + 1))}
                                            disabled={currentPage >= totalPages}
                                            className="px-2 py-0.5 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded"
                                        >
                                            →
                                        </button>
                                        <button
                                            onClick={() => setCurrentPage(totalPages)}
                                            disabled={currentPage >= totalPages}
                                            className="px-2 py-0.5 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded"
                                        >
                                            ⏭
                                        </button>
                                    </div>
                                )}
                            </div>
                        )}

                        {showReviewWorkingSetPanel && (
                            <div className="mb-4 rounded-xl border border-indigo-500/25 bg-indigo-500/5 p-4">
                                <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
                                        <div>
                                            <div className="text-sm font-medium text-indigo-100">
                                                {isAntibodyContext ? 'Antibody Refinement' : 'Review Working Set'}
                                            </div>
                                            <p className="mt-1 text-xs text-slate-400">
                                                {isAntibodyContext
                                                    ? 'Promote visible, filtered, or top-ranked outputs into antibody refinement.'
                                                    : 'Select designs, then continue the paused workflow or optionally analyze them with PyTorch Frustratometer.'}
                                            </p>
                                        <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
                                            <span className="rounded-full border border-indigo-500/30 bg-slate-900/70 px-2 py-1 text-indigo-100">
                                                {selectedDesignIds.length} selected
                                            </span>
                                            {loadedSavedReviewFilterSet && (
                                                <span className="rounded-full border border-sky-500/30 bg-sky-500/10 px-2 py-1 text-sky-100">
                                                    Loaded dataset '{loadedSavedReviewFilterSet.name}' ({loadedSavedDatasetDesignCount.toLocaleString()} outputs)
                                                </span>
                                            )}
                                            <span className="rounded-full border border-slate-700 bg-slate-900/70 px-2 py-1 text-slate-400">
                                                {reviewSelectionRequired && isPostRFantibodyReview
                                                    ? 'No RF review source selected'
                                                    : `${tableDesigns.length} visible in ${activeResultSetLabel}`}
                                            </span>
                                            {loadedSavedReviewFilterSet && (
                                                <span className="rounded-full border border-sky-500/30 bg-sky-500/10 px-2 py-1 text-sky-100">
                                                    Saved dataset
                                                </span>
                                            )}
                                            {loadedSavedReviewFilterSet && selectedDesignIds.length > 0 && (
                                                <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-amber-200">
                                                    Manual selection overrides the loaded dataset at launch
                                                </span>
                                            )}
                                            {isPostRFantibodyReview && (
                                                <>
                                                    <span className={`rounded-full border px-2 py-1 ${activeReviewSourceSelection === 'live:raw' ? 'border-blue-500/30 bg-blue-500/10 text-blue-200' : 'border-slate-700 bg-slate-900/70 text-slate-400'}`}>
                                                        Raw {rfRawCount.toLocaleString()}
                                                    </span>
                                                    <span className={`rounded-full border px-2 py-1 ${activeReviewSourceSelection === 'live:filtered' ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200' : 'border-slate-700 bg-slate-900/70 text-slate-400'}`}>
                                                        Screened {rfFilteredCount.toLocaleString()}
                                                    </span>
                                                </>
                                            )}
                                            {!isPostRFantibodyReview && (
                                                <span className="rounded-full border border-slate-700 bg-slate-900/70 px-2 py-1 text-slate-400">
                                                    {totalDesigns.toLocaleString()} total after filters
                                                </span>
                                            )}
                                            {launchBusy && (
                                                <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-amber-200">
                                                    {continueProteinLocalReviewMutation.isPending
                                                        ? 'Continuing protein local redesign...'
                                                        : `Launching ${launchIterationMutation.isPending
                                                            ? launchIterationMutation.variables?.action
                                                            : 'manual_mutagenesis'}...`}
                                                </span>
                                            )}
                                            {bulkSelectionMutation.isPending && (
                                                <span className="rounded-full border border-sky-500/30 bg-sky-500/10 px-2 py-1 text-sky-200">
                                                    Building working set...
                                                </span>
                                            )}
                                            {clusterSelectionMutation.isPending && (
                                                <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-amber-200">
                                                    Building BoltzGen representative set...
                                                </span>
                                            )}
                                        </div>
                                        {showBoltzgenClusterPanel && (
                                            <div className="mt-3 rounded-xl border border-amber-500/20 bg-amber-500/5 p-3">
                                                <div className="flex flex-col gap-3 xl:flex-row xl:items-start xl:justify-between">
                                                    <div>
                                                        <div className="text-xs font-semibold uppercase tracking-[0.18em] text-amber-200">
                                                            BoltzGen Cohort Triage
                                                        </div>
                                                        <p className="mt-1 max-w-3xl text-[11px] text-slate-400">
                                                            Reduce near-duplicate BoltzGen binders before refinement. The stats below reflect the currently loaded BoltzGen rows; the clustering action re-queries the full filtered BoltzGen cohort for the current job/output-source scope.
                                                        </p>
                                                        <div className="mt-3 grid gap-2 sm:grid-cols-2 xl:grid-cols-6">
                                                            <div className="rounded-lg border border-slate-700/70 bg-slate-900/70 px-3 py-2">
                                                                <div className="text-[10px] uppercase tracking-[0.12em] text-slate-500">Loaded BoltzGen</div>
                                                                <div className="mt-1 text-sm font-semibold text-white">{boltzgenClusterSummary.totalCount.toLocaleString()}</div>
                                                            </div>
                                                            <div className="rounded-lg border border-slate-700/70 bg-slate-900/70 px-3 py-2">
                                                                <div className="text-[10px] uppercase tracking-[0.12em] text-slate-500">Unique Sequences</div>
                                                                <div className="mt-1 text-sm font-semibold text-white">{boltzgenClusterSummary.uniqueSequenceCount.toLocaleString()}</div>
                                                            </div>
                                                            <div className="rounded-lg border border-slate-700/70 bg-slate-900/70 px-3 py-2">
                                                                <div className="text-[10px] uppercase tracking-[0.12em] text-slate-500">Unique CDR-H3</div>
                                                                <div className="mt-1 text-sm font-semibold text-white">{boltzgenClusterSummary.uniqueCdrH3Count.toLocaleString()}</div>
                                                            </div>
                                                            <div className="rounded-lg border border-slate-700/70 bg-slate-900/70 px-3 py-2">
                                                                <div className="text-[10px] uppercase tracking-[0.12em] text-slate-500">Largest Cluster</div>
                                                                <div className="mt-1 text-sm font-semibold text-white">{boltzgenClusterSummary.largestClusterSize.toLocaleString()}</div>
                                                            </div>
                                                            <div className="rounded-lg border border-slate-700/70 bg-slate-900/70 px-3 py-2">
                                                                <div className="text-[10px] uppercase tracking-[0.12em] text-slate-500">Median Conf / Affinity</div>
                                                                <div className="mt-1 text-sm font-semibold text-white">
                                                                    {boltzgenClusterSummary.medianConfidence != null ? boltzgenClusterSummary.medianConfidence.toFixed(2) : '—'}
                                                                    <span className="mx-1 text-slate-500">/</span>
                                                                    {boltzgenClusterSummary.medianAffinity != null ? boltzgenClusterSummary.medianAffinity.toFixed(2) : '—'}
                                                                </div>
                                                            </div>
                                                            <div className="rounded-lg border border-slate-700/70 bg-slate-900/70 px-3 py-2">
                                                                <div className="text-[10px] uppercase tracking-[0.12em] text-slate-500">Median Prob / Size</div>
                                                                <div className="mt-1 text-sm font-semibold text-white">
                                                                    {boltzgenClusterSummary.medianBinderProbability != null ? boltzgenClusterSummary.medianBinderProbability.toFixed(2) : '—'}
                                                                    <span className="mx-1 text-slate-500">/</span>
                                                                    {boltzgenClusterSummary.medianBinderLength != null ? boltzgenClusterSummary.medianBinderLength.toFixed(0) : '—'}
                                                                </div>
                                                            </div>
                                                        </div>
                                                    </div>
                                                    <div className="min-w-[280px] rounded-xl border border-slate-700/70 bg-slate-950/40 p-3">
                                                        <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-300">
                                                            Representative Selection
                                                        </div>
                                                        <div className="mt-2 flex flex-wrap gap-2">
                                                            {([
                                                                ['exact_sequence', 'Exact Sequence'],
                                                                ['identity_95', '95% Identity'],
                                                                ['identity_90', '90% Identity'],
                                                                ['cdr_h3_exact', 'CDR-H3 Exact'],
                                                            ] as Array<[BoltzgenClusterMode, string]>).map(([value, label]) => (
                                                                <button
                                                                    key={value}
                                                                    type="button"
                                                                    onClick={() => setBoltzgenClusterMode(value)}
                                                                    className={`rounded-lg border px-3 py-1.5 text-[11px] transition-colors ${boltzgenClusterMode === value
                                                                        ? 'border-amber-400/60 bg-amber-500/15 text-amber-100'
                                                                        : 'border-slate-700 bg-slate-900/70 text-slate-300 hover:border-slate-600'
                                                                        }`}
                                                                >
                                                                    {label}
                                                                </button>
                                                            ))}
                                                        </div>
                                                        <div className="mt-3 text-[11px] text-slate-400">
                                                            Current mode yields <span className="font-semibold text-amber-100">{boltzgenClusterSummary.uniqueCount.toLocaleString()}</span> representatives and removes <span className="font-semibold text-amber-100">{boltzgenClusterSummary.duplicateCount.toLocaleString()}</span> duplicates from the loaded cohort.
                                                        </div>
                                                        <button
                                                            type="button"
                                                            onClick={() => {
                                                                setIterationMessage(null);
                                                                clusterSelectionMutation.mutate(boltzgenClusterMode);
                                                            }}
                                                            disabled={clusterSelectionMutation.isPending || boltzgenClusterSummary.totalCount === 0}
                                                            className="mt-3 w-full rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs font-semibold text-amber-100 transition-colors hover:border-amber-400 hover:bg-amber-500/20 disabled:cursor-not-allowed disabled:opacity-50"
                                                        >
                                                            {clusterSelectionMutation.isPending ? 'Selecting Representatives…' : 'Add Cluster Representatives'}
                                                        </button>
                                                    </div>
                                                </div>
                                            </div>
                                        )}
                                        <div className="mt-3 flex flex-wrap items-center gap-2">
                                            <input
                                                type="text"
                                                value={savedFilterSetName}
                                                onChange={(event) => setSavedFilterSetName(event.target.value)}
                                                placeholder="Save current dataset..."
                                                className="min-w-[220px] rounded-lg border border-slate-700 bg-slate-900/70 px-3 py-2 text-xs text-slate-100 outline-none placeholder:text-slate-500"
                                            />
                                            <button
                                                type="button"
                                                onClick={() => {
                                                    setIterationMessage(null);
                                                    saveFilterSetMutation.mutate();
                                                }}
                                                disabled={!selectedJobId || saveFilterSetMutation.isPending || reviewSelectionRequired}
                                                className="rounded-lg border border-indigo-500/40 bg-indigo-500/10 px-3 py-2 text-xs text-indigo-100 transition-colors hover:border-indigo-400 disabled:cursor-not-allowed disabled:opacity-50"
                                            >
                                                {saveFilterSetMutation.isPending ? 'Saving…' : 'Save Dataset'}
                                            </button>
                                            {isPostRFantibodyReview && (
                                                <>
                                                    <select
                                                        value={activeReviewSourceSelection}
                                                        onChange={(event) => handleReviewSourceSelectionChange(event.target.value as ReviewSourceSelectorValue)}
                                                        className="min-w-[220px] rounded-lg border border-slate-700 bg-slate-900/70 px-3 py-2 text-xs text-slate-100 outline-none disabled:cursor-not-allowed disabled:opacity-50"
                                                    >
                                                        <option value="">Select review source...</option>
                                                        <option value="live:filtered">Live screened ({rfFilteredCount.toLocaleString()})</option>
                                                        <option value="live:raw">Live raw ({rfRawCount.toLocaleString()})</option>
                                                        {savedReviewFilterSets.length > 0 && (
                                                            <optgroup label="Saved datasets">
                                                                {savedReviewFilterSets.map((filterSet) => (
                                                                    <option key={filterSet.id} value={`saved:${filterSet.id}`}>
                                                                        {filterSet.name} ({filterSet.design_ids?.length ?? filterSet.visible_count ?? 0})
                                                                    </option>
                                                                ))}
                                                            </optgroup>
                                                        )}
                                                    </select>
                                                    {!!activeReviewSourceSelection && (
                                                        <button
                                                            type="button"
                                                            onClick={clearReviewSourceSelection}
                                                            className="rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-2 text-xs text-slate-200 transition-colors hover:border-slate-600"
                                                        >
                                                            Clear Selection
                                                        </button>
                                                    )}
                                                </>
                                            )}
                                        </div>
                                        {savedReviewFilterSets.length > 0 && (
                                            <div className="mt-3 flex flex-wrap gap-2">
                                                {savedReviewFilterSets.map((filterSet) => (
                                                    <div key={filterSet.id} className="min-w-[220px] rounded-xl border border-slate-700/70 bg-slate-900/65 px-3 py-2 text-xs">
                                                        <div className="flex items-start justify-between gap-3">
                                                                <div>
                                                                    <div className="font-medium text-slate-100">{filterSet.name}</div>
                                                                    <div className="mt-1 flex flex-wrap gap-2 text-[10px] text-slate-400">
                                                                        <span>{filterSet.filter_state.rf_review_set === 'raw' ? 'Raw' : 'Screened'}</span>
                                                                        {filterSet.filter_state.selected_backbone_id != null && (
                                                                            <span>BB {filterSet.filter_state.selected_backbone_id}</span>
                                                                        )}
                                                                        {filterSet.design_ids?.length ? (
                                                                            <span>{filterSet.design_ids.length.toLocaleString()} frozen outputs</span>
                                                                        ) : filterSet.visible_count != null && (
                                                                            <span>{filterSet.visible_count.toLocaleString()} visible</span>
                                                                        )}
                                                                    </div>
                                                                </div>
                                                                <div className="flex gap-2">
                                                                    <button
                                                                        type="button"
                                                                        onClick={() => applySavedReviewFilterSet(filterSet)}
                                                                        className="rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-1 text-[10px] text-emerald-100"
                                                                    >
                                                                        {appliedSavedFilterSetId === filterSet.id ? 'Loaded' : 'Load Dataset'}
                                                                    </button>
                                                                    {isAntibodyContext && (
                                                                    <button
                                                                        type="button"
                                                                        onClick={() => openPipelineReorchestration(filterSet)}
                                                                        className="rounded border border-indigo-500/40 bg-indigo-500/10 px-2 py-1 text-[10px] text-indigo-100"
                                                                    >
                                                                        Refine Dataset
                                                                    </button>
                                                                    )}

                                                                    <button
                                                                        type="button"
                                                                        onClick={() => {
                                                                            setIterationMessage(null);
                                                                        deleteFilterSetMutation.mutate(filterSet.id);
                                                                    }}
                                                                    disabled={deleteFilterSetMutation.isPending}
                                                                    className="rounded border border-slate-700 bg-slate-800 px-2 py-1 text-[10px] text-slate-300 disabled:cursor-not-allowed disabled:opacity-50"
                                                                >
                                                                    Delete
                                                                </button>
                                                            </div>
                                                        </div>
                                                    </div>
                                                ))}
                                            </div>
                                        )}
                                    </div>

                                    <div className="flex flex-wrap gap-2">
                                        <button
                                            type="button"
                                            onClick={selectVisibleDesigns}
                                            disabled={visibleDesignIds.length === 0}
                                            className="rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-2 text-xs text-slate-200 transition-colors hover:border-slate-600 disabled:cursor-not-allowed disabled:opacity-50"
                                        >
                                            {allVisibleSelected ? 'Visible Rows Selected' : 'Add Visible Rows'}
                                        </button>
                                        <button
                                            type="button"
                                            onClick={selectAllFilteredDesigns}
                                            disabled={totalDesigns === 0 || bulkSelectionMutation.isPending}
                                            className="rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-2 text-xs text-slate-200 transition-colors hover:border-slate-600 disabled:cursor-not-allowed disabled:opacity-50"
                                        >
                                            Select All Filtered
                                        </button>
                                        <div className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/70 px-2 py-1.5">
                                            <input
                                                type="number"
                                                min={1}
                                                max={MAX_BULK_SELECTION_DESIGNS}
                                                value={topSelectionCount}
                                                onChange={(event) => setTopSelectionCount(event.target.value)}
                                                className="w-16 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-100 outline-none"
                                            />
                                            <button
                                                type="button"
                                                onClick={selectTopRankedDesigns}
                                                disabled={totalDesigns === 0 || bulkSelectionMutation.isPending || parsedTopSelectionCount < 1}
                                                className="text-xs font-medium text-slate-200 transition-colors hover:text-white disabled:cursor-not-allowed disabled:opacity-50"
                                            >
                                                Select Top N
                                            </button>
                                        </div>
                                        <button
                                            type="button"
                                            onClick={clearSelectedDesigns}
                                            disabled={selectedDesignIds.length === 0}
                                            className="rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-2 text-xs text-slate-200 transition-colors hover:border-slate-600 disabled:cursor-not-allowed disabled:opacity-50"
                                        >
                                            Clear
                                        </button>
                                        {isAntibodyContext ? (
                                            <button
                                                type="button"
                                                onClick={() => openPipelineReorchestration()}
                                                disabled={!canLaunchWorkingSet}
                                                className="flex items-center gap-1.5 rounded-lg border border-indigo-500/60 bg-indigo-500/20 px-4 py-2 text-xs font-semibold text-indigo-100 transition-colors hover:border-indigo-400 hover:bg-indigo-500/30 disabled:cursor-not-allowed disabled:opacity-50 shadow-sm shadow-indigo-900/20"
                                                title={selectedDesignIds.length > 0
                                                    ? 'Open the antibody refinement workflow using the highlighted outputs as the locked input set.'
                                                    : loadedSavedReviewFilterSet
                                                        ? `Open antibody refinement from the loaded saved dataset '${loadedSavedReviewFilterSet.name}'.`
                                                        : 'Load a saved dataset or select outputs before opening antibody refinement.'}
                                            >
                                                Open Antibody Refinement
                                            </button>
                                        ) : (
                                            <button
                                                type="button"
                                                onClick={() => continueProteinLocalReviewMutation.mutate()}
                                                disabled={!canLaunchWorkingSet || continueProteinLocalReviewMutation.isPending}
                                                className="flex items-center gap-1.5 rounded-lg border border-emerald-500/60 bg-emerald-500/20 px-4 py-2 text-xs font-semibold text-emerald-100 transition-colors hover:border-emerald-400 hover:bg-emerald-500/30 disabled:cursor-not-allowed disabled:opacity-50 shadow-sm shadow-emerald-900/20"
                                                title={selectedDesignIds.length > 0
                                                    ? 'Continue the paused Protein Local Redesign workflow from the highlighted outputs.'
                                                    : loadedSavedReviewFilterSet
                                                        ? `Continue from the loaded saved dataset '${loadedSavedReviewFilterSet.name}'.`
                                                        : 'Load a saved dataset or select outputs before continuing.'}
                                            >
                                                Continue Workflow
                                            </button>
                                        )}
                                        {!isAntibodyContext && activeJob?.awaiting_stage === 'post_structure_validation' && (
                                            <><ExecutionTargetPicker value={frustraLoopTarget ?? ''} onChange={setFrustraLoopTarget} disabled={frustraLoopMutation.isPending} />
                                            <button
                                                type="button"
                                                onClick={() => frustraLoopMutation.mutate()}
                                                disabled={selectedDesignIds.length === 0 || frustraLoopMutation.isPending}
                                                className="flex items-center gap-1.5 rounded-lg border border-cyan-500/60 bg-cyan-500/20 px-4 py-2 text-xs font-semibold text-cyan-100 disabled:opacity-50"
                                                title="Optional: run PyTorch Frustratometer on the highlighted designs for guidance. Does not change this workflow."
                                            >
                                                Analyze with Frustratometer
                                            </button></>
                                        )}
                                        {!workflowOnlyRefinement && isAntibodyContext && (
                                            <>
                                                <button
                                                    type="button"
                                                    onClick={() => setShowParamOverrides(!showParamOverrides)}
                                                    className={`rounded-lg border px-3 py-2 text-xs transition-colors ${showParamOverrides ? 'border-indigo-500/40 bg-indigo-500/10 text-indigo-200' : 'border-slate-700 bg-slate-800/80 text-slate-200 hover:border-slate-600'}`}
                                                    title="Override pipeline parameters for the next round (JSON format)"
                                                >
                                                    ⚙️ Overrides
                                                </button>
                                                {([
                                                    ['validate_boltz2', 'Boltz-2'],
                                                    ['validate_protenix', 'Protenix'],
                                                    ['ppiflow_backbone_refine', 'PPIFlow Backbone'],
                                                    ['ppiflow_maturation', 'PPIFlow Maturation'],
                                                    ['fampnn_redesign', 'FAMPNN'],
                                                    ['pytorch_frustratometer', 'Frustration analysis'],
                                                ] as Array<[AntibodyIterationAction, string]>).map(([action, label]) => (
                                                    <button
                                                        key={action}
                                                        type="button"
                                                        onClick={() => {
                                                            setIterationMessage(null);
                                                            let paramOverrides: Record<string, unknown> | undefined = undefined;

                                                            if (showParamOverrides) {
                                                                paramOverrides = buildAntibodyContinuationParamOverrides({
                                                                    ...(pipelineOverrides.run_structure_validation && {
                                                                        run_structure_validation: true,
                                                                        structure_validator: pipelineOverrides.structure_validator,
                                                                        interactive_gate_stage: 'post_structure_validation'
                                                                    }),
                                                                    ...(pipelineOverrides.run_ppiflow && {
                                                                        run_ppiflow_maturation: true,
                                                                        run_maturation: true,
                                                                        ppiflow_stage_mode: 'post_fampnn',
                                                                        run_post_validation_maturation: false,
                                                                        run_post_boltz_maturation: false,
                                                                        maturation_redesign_temp: pipelineOverrides.maturation_redesign_temp,
                                                                    }),
                                                                    lock_target_chains: pipelineOverrides.lock_target_chains,
                                                                    lock_antibody_framework: pipelineOverrides.lock_antibody_framework,
                                                                    interactive_gating: pipelineOverrides.interactive_gating
                                                                }, pipelineOverrides.run_frustratometer, frustratometerSettings);
                                                            }

                                                            launchIterationMutation.mutate({
                                                                action,
                                                                paramOverrides: action === 'pytorch_frustratometer' ? undefined : paramOverrides,
                                                                frustratometerSettings: action === 'pytorch_frustratometer'
                                                                    ? frustratometerSettings
                                                                    : undefined,
                                                            });
                                                        }}
                                                        disabled={!canLaunchWorkingSet || launchBusy}
                                                        className="hidden"
                                                    >
                                                        {label}
                                                    </button>
                                                ))}
                                            </>
                                        )}
                                    </div>
                                </div>

                                {!workflowOnlyRefinement && showParamOverrides && (
                                    <div className="mt-4 border-t border-slate-700/50 pt-4">
                                        <div className="text-xs text-indigo-300 font-medium mb-3">Pipeline Add-ons & Overrides</div>
                                        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-7 gap-4">
                                            <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600 cursor-pointer">
                                                <input
                                                    type="checkbox"
                                                    checked={pipelineOverrides.run_structure_validation}
                                                    onChange={(e) => setPipelineOverrides(prev => ({ ...prev, run_structure_validation: e.target.checked }))}
                                                    className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-indigo-500 focus:ring-indigo-500 focus:ring-offset-slate-900"
                                                />
                                                Structure Validation
                                            </label>

                                            <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600 cursor-pointer">
                                                <span className="text-slate-400">Validator:</span>
                                                <select
                                                    value={pipelineOverrides.structure_validator}
                                                    onChange={(e) => setPipelineOverrides(prev => ({ ...prev, structure_validator: e.target.value }))}
                                                    disabled={!pipelineOverrides.run_structure_validation}
                                                    className="bg-transparent border-none text-indigo-300 focus:ring-0 p-0 text-xs w-full disabled:opacity-50 outline-none"
                                                >
                                                    <option value="boltz2">Boltz-2</option>
                                                    <option value="protenix">Protenix</option>
                                                </select>
                                            </label>

                                            <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600 cursor-pointer">
                                                <input
                                                    type="checkbox"
                                                    checked={pipelineOverrides.run_ppiflow}
                                                    onChange={(e) => setPipelineOverrides(prev => ({ ...prev, run_ppiflow: e.target.checked }))}
                                                    className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-indigo-500 focus:ring-indigo-500 focus:ring-offset-slate-900"
                                                />
                                                PPIFlow Maturation
                                            </label>

                                            <label className="rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600">
                                                <div className="flex items-center justify-between gap-3">
                                                    <span className="text-slate-400">Redesign temp</span>
                                                    <input
                                                        type="number"
                                                        min={0.0001}
                                                        max={1}
                                                        step={0.0001}
                                                        value={pipelineOverrides.maturation_redesign_temp}
                                                        onChange={(e) => {
                                                            const next = Number(e.target.value);
                                                            setPipelineOverrides(prev => ({
                                                                ...prev,
                                                                maturation_redesign_temp: Number.isFinite(next)
                                                                    ? Math.min(1, Math.max(0.0001, next))
                                                                    : prev.maturation_redesign_temp,
                                                            }));
                                                        }}
                                                        disabled={!pipelineOverrides.run_ppiflow}
                                                        className="w-24 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-right text-xs text-slate-200 outline-none focus:border-indigo-500 disabled:opacity-50"
                                                    />
                                                </div>
                                                <div className="mt-1 text-[10px] text-slate-500">
                                                    Sent as `maturation_redesign_temp` with quick PPIFlow launches.
                                                </div>
                                            </label>

                                            <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600 cursor-pointer">
                                                <input
                                                    type="checkbox"
                                                    checked={pipelineOverrides.lock_target_chains}
                                                    onChange={(e) => setPipelineOverrides(prev => ({ ...prev, lock_target_chains: e.target.checked }))}
                                                    className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-indigo-500 focus:ring-indigo-500 focus:ring-offset-slate-900"
                                                />
                                                Lock Target Chains
                                            </label>

                                            <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600 cursor-pointer">
                                                <input
                                                    type="checkbox"
                                                    checked={pipelineOverrides.lock_antibody_framework}
                                                    onChange={(e) => setPipelineOverrides(prev => ({ ...prev, lock_antibody_framework: e.target.checked }))}
                                                    className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-indigo-500 focus:ring-indigo-500 focus:ring-offset-slate-900"
                                                />
                                                Lock Framework
                                            </label>

                                            <div className="rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300">
                                                <ModelIntegrationControl
                                                    modelId="pytorch_frustratometer"
                                                    workflowId="antibody_design"
                                                    checked={pipelineOverrides.run_frustratometer}
                                                    onChange={(checked) => setPipelineOverrides(prev => ({ ...prev, run_frustratometer: checked }))}
                                                    fallbackLabel="Frustration analysis"
                                                    integration={frustratometerIntegrationQuery.data}
                                                    settingsControl={frustratometerSettingsControl}
                                                />
                                            </div>

                                            <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600 cursor-pointer">
                                                <input
                                                    type="checkbox"
                                                    checked={pipelineOverrides.interactive_gating}
                                                    onChange={(e) => setPipelineOverrides(prev => ({ ...prev, interactive_gating: e.target.checked }))}
                                                    className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-indigo-500 focus:ring-indigo-500 focus:ring-offset-slate-900"
                                                />
                                                Interactive Gating
                                            </label>
                                        </div>
                                        <p className="mt-3 text-[10px] text-slate-500">
                                            These settings will augment the base preset of the action button you click below.
                                            For example, checking "Structure Validation" and clicking "FAMPNN" will run FAMPNN followed immediately by your chosen validator.
                                        </p>
                                    </div>
                                )}

                                {iterationMessage && (
                                    <div
                                        className={`mt-3 rounded-lg border px-3 py-2 text-xs ${iterationMessage.kind === 'success'
                                            ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200'
                                            : 'border-red-500/30 bg-red-500/10 text-red-200'
                                            }`}
                                    >
                                        {iterationMessage.text}
                                    </div>
                                )}
                            </div>
                        )}

                        {!workflowOnlyRefinement && showCdrIndelModal && isAntibodyContext && (
                            <div className="mb-4 rounded-xl border border-fuchsia-500/30 bg-slate-950/95 p-4 shadow-2xl">
                                <div className="flex items-start justify-between gap-4">
                                    <div>
                                        <div className="text-sm font-medium text-fuchsia-200">CDR Indel Round</div>
                                        <p className="mt-1 text-xs text-slate-400">
                                            Generate explicit insertion/deletion variants on the selected CDR loops, preserve the full complex context, then launch a new validation round.
                                        </p>
                                    </div>
                                    <button
                                        type="button"
                                        onClick={() => setShowCdrIndelModal(false)}
                                        className="rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs text-slate-300 transition-colors hover:border-slate-600"
                                    >
                                        Close
                                    </button>
                                </div>

                                <div className="mt-4 grid grid-cols-1 lg:grid-cols-2 gap-4">
                                    <div className="space-y-4">
                                        <div>
                                            <div className="text-xs text-slate-500 mb-2">Target loops</div>
                                            <div className="flex flex-wrap gap-2">
                                                {availableCdrLoopIds.map((loopId) => {
                                                    const selected = cdrIndelConfig.loop_ids.includes(loopId);
                                                    return (
                                                        <button
                                                            key={loopId}
                                                            type="button"
                                                            onClick={() => {
                                                                setCdrIndelConfig((current) => {
                                                                    const next = new Set(current.loop_ids);
                                                                    if (next.has(loopId)) next.delete(loopId);
                                                                    else next.add(loopId);
                                                                    return { ...current, loop_ids: Array.from(next).sort() };
                                                                });
                                                            }}
                                                            className={`rounded-lg border px-3 py-2 text-xs transition-colors ${selected
                                                                ? 'border-fuchsia-400 bg-fuchsia-400/10 text-fuchsia-200'
                                                                : 'border-slate-700 bg-slate-800/70 text-slate-300 hover:border-slate-600'
                                                                }`}
                                                        >
                                                            {loopId}
                                                        </button>
                                                    );
                                                })}
                                            </div>
                                            <p className="mt-2 text-[11px] text-slate-500">
                                                Keep all loops on one chain family per round. Mixed H/L indels are rejected because variant generation is chain-specific.
                                            </p>
                                        </div>

                                        <div className="grid grid-cols-2 gap-3">
                                            <label className="text-xs text-slate-500">
                                                Variants / design
                                                <input
                                                    type="number"
                                                    min={1}
                                                    max={200}
                                                    value={cdrIndelConfig.variants_per_design}
                                                    onChange={(e) => setCdrIndelConfig((current) => ({
                                                        ...current,
                                                        variants_per_design: Math.max(1, Math.min(200, Number(e.target.value) || 1)),
                                                    }))}
                                                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                                                />
                                            </label>
                                            <label className="text-xs text-slate-500">
                                                Indel sizes
                                                <input
                                                    type="text"
                                                    value={cdrIndelConfig.indel_sizes.join(',')}
                                                    onChange={(e) => {
                                                        const sizes = e.target.value
                                                            .split(',')
                                                            .map((token) => Number(token.trim()))
                                                            .filter((value) => Number.isFinite(value) && value > 0)
                                                            .map((value) => Math.floor(value));
                                                        setCdrIndelConfig((current) => ({
                                                            ...current,
                                                            indel_sizes: sizes.length > 0 ? Array.from(new Set(sizes)).sort((a, b) => a - b) : [1],
                                                        }));
                                                    }}
                                                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                                                    placeholder="1,2,3"
                                                />
                                            </label>
                                        </div>

                                        <div className="grid grid-cols-2 gap-3">
                                            <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300">
                                                <input
                                                    type="checkbox"
                                                    checked={cdrIndelConfig.allow_insertions}
                                                    onChange={(e) => setCdrIndelConfig((current) => ({ ...current, allow_insertions: e.target.checked }))}
                                                    className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-fuchsia-500"
                                                />
                                                Allow insertions
                                            </label>
                                            <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300">
                                                <input
                                                    type="checkbox"
                                                    checked={cdrIndelConfig.allow_deletions}
                                                    onChange={(e) => setCdrIndelConfig((current) => ({ ...current, allow_deletions: e.target.checked }))}
                                                    className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-fuchsia-500"
                                                />
                                                Allow deletions
                                            </label>
                                        </div>

                                        <label className="block text-xs text-slate-500">
                                            Allowed insertion amino acids
                                            <input
                                                type="text"
                                                value={(cdrIndelConfig.allowed_aas || []).join('')}
                                                onChange={(e) => {
                                                    const aas = Array.from(new Set(
                                                        e.target.value.toUpperCase().replace(/[^A-Z]/g, '').split('')
                                                    )).filter((aa) => 'ACDEFGHIKLMNPQRSTVWY'.includes(aa));
                                                    setCdrIndelConfig((current) => ({ ...current, allowed_aas: aas }));
                                                }}
                                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                                                placeholder="Leave blank for full AA set"
                                            />
                                        </label>
                                    </div>

                                    <div className="space-y-4">
                                        <div className="grid grid-cols-2 gap-3">
                                            <label className="text-xs text-slate-500">
                                                Validator
                                                <select
                                                    value={cdrIndelConfig.predictor}
                                                    onChange={(e) => setCdrIndelConfig((current) => ({
                                                        ...current,
                                                        predictor: e.target.value === 'boltz2' ? 'boltz2' : 'protenix',
                                                    }))}
                                                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                                                >
                                                    <option value="protenix">Protenix</option>
                                                    <option value="boltz2">Boltz-2</option>
                                                </select>
                                            </label>
                                            <label className="text-xs text-slate-500">
                                                MSA provider
                                                <select
                                                    value={cdrIndelConfig.msa_provider}
                                                    onChange={(e) => setCdrIndelConfig((current) => ({
                                                        ...current,
                                                        msa_provider: e.target.value as 'local' | 'colabfold_api' | 'neurosnap_api',
                                                    }))}
                                                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                                                >
                                                    <option value="local" disabled>Local search disabled — re-preview with API</option>
                                                    <option value="colabfold_api">{MSA_POLICY.label}</option>
                                                <option value="neurosnap_api">Neurosnap API — external keyed service</option>
                                                </select>
                                            </label>
                                        </div>

                                        <label className="block text-xs text-slate-500">
                                            Indel probability
                                            <input
                                                type="number"
                                                min={0}
                                                max={1}
                                                step={0.05}
                                                value={cdrIndelConfig.indel_probability}
                                                onChange={(e) => setCdrIndelConfig((current) => ({
                                                    ...current,
                                                    indel_probability: Math.max(0, Math.min(1, Number(e.target.value) || 0)),
                                                }))}
                                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                                            />
                                        </label>

                                        <div className="rounded-lg border border-slate-700/60 bg-slate-900/60 p-3 text-xs text-slate-400">
                                            <div className="text-slate-200 font-medium mb-1">Launch summary</div>
                                            <div>{activeLaunchDesignCount} input design{activeLaunchDesignCount === 1 ? '' : 's'}</div>
                                            <div>{cdrIndelConfig.variants_per_design} variant{cdrIndelConfig.variants_per_design === 1 ? '' : 's'} per design</div>
                                            <div className="mt-1 text-fuchsia-200">
                                                {activeLaunchDesignCount * cdrIndelConfig.variants_per_design} total variant predictions
                                            </div>
                                            {cdrIndelConfig.msa_provider === 'colabfold_api' && activeLaunchDesignCount * cdrIndelConfig.variants_per_design > 1 && (
                                                <div className="mt-2 text-amber-300">
                                                    API batch search is blocked; no local fallback. {MSA_POLICY.disclosure}
                                                </div>
                                            )}
                                        </div>

                                        <div className="flex justify-end gap-2">
                                            <button
                                                type="button"
                                                onClick={() => setShowCdrIndelModal(false)}
                                                className="rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600"
                                            >
                                                Cancel
                                            </button>
                                            <button
                                                type="button"
                                                onClick={() => {
                                                    setIterationMessage(null);
                                                    let paramOverrides: Record<string, unknown> | undefined = undefined;

                                                    if (showParamOverrides) {
                                                        paramOverrides = {
                                                            ...(pipelineOverrides.run_structure_validation && {
                                                                run_structure_validation: true,
                                                                structure_validator: pipelineOverrides.structure_validator,
                                                                interactive_gate_stage: 'post_structure_validation'
                                                            }),
                                                            ...(pipelineOverrides.run_ppiflow && {
                                                                run_ppiflow_maturation: true,
                                                                run_maturation: true,
                                                                ppiflow_stage_mode: 'post_fampnn',
                                                                run_post_validation_maturation: false,
                                                                run_post_boltz_maturation: false,
                                                                maturation_redesign_temp: pipelineOverrides.maturation_redesign_temp,
                                                            }),
                                                            lock_target_chains: pipelineOverrides.lock_target_chains,
                                                            lock_antibody_framework: pipelineOverrides.lock_antibody_framework,
                                                            ...(pipelineOverrides.run_frustratometer && {
                                                                run_frustratometer: true,
                                                                frustratometer_settings: frustratometerSettings,
                                                            }),
                                                            interactive_gating: pipelineOverrides.interactive_gating
                                                        };
                                                    }

                                                    launchIterationMutation.mutate({
                                                        action: 'cdr_indel_round',
                                                        cdrIndelConfig,
                                                        paramOverrides,
                                                    });
                                                }}
                                                disabled={
                                                    launchBusy ||
                                                    !canLaunchWorkingSet ||
                                                    cdrIndelConfig.loop_ids.length === 0 ||
                                                    (!cdrIndelConfig.allow_insertions && !cdrIndelConfig.allow_deletions)
                                                }
                                                className="rounded-lg border border-fuchsia-500/40 bg-fuchsia-500/10 px-3 py-2 text-xs text-fuchsia-200 transition-colors hover:border-fuchsia-400 disabled:cursor-not-allowed disabled:opacity-50"
                                            >
                                                Launch CDR Indel Round
                                            </button>
                                        </div>
                                    </div>
                                </div>
                            </div>
                        )}

                        {!workflowOnlyRefinement && showManualMutagenesisModal && (
                            <div className="mb-4 rounded-xl border border-emerald-500/30 bg-slate-950/95 p-4 shadow-2xl">
                                <div className="flex items-start justify-between gap-4">
                                    <div>
                                        <div className="text-sm font-medium text-emerald-200">Manual Mutagenesis Round</div>
                                        <p className="mt-1 text-xs text-slate-400">
                                            Apply explicit substitution sets to one protein chain while preserving every other protein chain exactly as-is.
                                        </p>
                                    </div>
                                    <button
                                        type="button"
                                        onClick={() => setShowManualMutagenesisModal(false)}
                                        className="rounded-lg border border-slate-700 bg-slate-900/70 px-3 py-1.5 text-xs text-slate-300 transition-colors hover:border-slate-600"
                                    >
                                        Close
                                    </button>
                                </div>

                                <div className="mt-4 grid gap-4 lg:grid-cols-[1.3fr_0.7fr]">
                                    <div className="space-y-4">
                                        <label className="block text-xs text-slate-500">
                                            Mutation sets
                                            <textarea
                                                value={manualMutagenesisConfig.mutation_sets_text}
                                                onChange={(e) => setManualMutagenesisConfig((current) => ({
                                                    ...current,
                                                    mutation_sets_text: e.target.value,
                                                }))}
                                                placeholder={'One variant set per line\nS31Y\nS31Y,K58R'}
                                                className="mt-1 h-40 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none"
                                            />
                                            <span className="mt-1 block text-[10px] text-slate-500">
                                                Use one substitution set per line. Format each mutation as `W52A` or comma-separate multiple substitutions on a line.
                                            </span>
                                        </label>
                                    </div>

                                    <div className="space-y-4">
                                        <label className="block text-xs text-slate-500">
                                            Chain to mutate
                                            <input
                                                type="text"
                                                value={manualMutagenesisConfig.chain_id || ''}
                                                onChange={(e) => setManualMutagenesisConfig((current) => ({
                                                    ...current,
                                                    chain_id: e.target.value.toUpperCase().slice(0, 2),
                                                }))}
                                                placeholder="H"
                                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none"
                                            />
                                            <span className="mt-1 block text-[10px] text-slate-500">
                                                Leave blank only for single-chain designs. Antibody jobs default to the binder chain when available.
                                            </span>
                                        </label>

                                        <div className="grid grid-cols-2 gap-3">
                                            <label className="text-xs text-slate-500">
                                                Validator
                                                <select
                                                    value={manualMutagenesisConfig.predictor}
                                                    onChange={(e) => setManualMutagenesisConfig((current) => ({
                                                        ...current,
                                                        predictor: e.target.value === 'boltz2' ? 'boltz2' : 'protenix',
                                                    }))}
                                                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none"
                                                >
                                                    <option value="protenix">Protenix</option>
                                                    <option value="boltz2">Boltz-2</option>
                                                </select>
                                            </label>

                                            <label className="text-xs text-slate-500">
                                                MSA provider
                                                <select
                                                    value={manualMutagenesisConfig.msa_provider}
                                                    onChange={(e) => setManualMutagenesisConfig((current) => ({
                                                        ...current,
                                                        msa_provider: e.target.value as 'local' | 'colabfold_api' | 'neurosnap_api',
                                                    }))}
                                                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none"
                                                >
                                                    <option value="local" disabled>Local search disabled — re-preview with API</option>
                                                    <option value="colabfold_api">{MSA_POLICY.label}</option>
                                                <option value="neurosnap_api">Neurosnap API — external keyed service</option>
                                                </select>
                                            </label>
                                        </div>

                                        <div className="rounded-lg border border-slate-700/60 bg-slate-900/60 p-3 text-xs text-slate-400">
                                            <div className="text-slate-200 font-medium mb-1">Launch summary</div>
                                            <div>{activeLaunchDesignCount} input design{activeLaunchDesignCount === 1 ? '' : 's'}</div>
                                            <div>{manualMutationSetCount} manual variant set{manualMutationSetCount === 1 ? '' : 's'}</div>
                                            <div className="mt-1 text-emerald-200">
                                                {activeLaunchDesignCount * manualMutationSetCount} total variant predictions
                                            </div>
                                            {manualMutagenesisConfig.msa_provider === 'colabfold_api' && (
                                                <div className="mt-2 text-amber-300">
                                                    API batch search is blocked; no local fallback. {MSA_POLICY.disclosure}
                                                </div>
                                            )}
                                        </div>

                                        <div className="flex justify-end gap-2">
                                            <button
                                                type="button"
                                                onClick={() => setShowManualMutagenesisModal(false)}
                                                className="rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600"
                                            >
                                                Cancel
                                            </button>
                                            <button
                                                type="button"
                                                onClick={() => {
                                                    setIterationMessage(null);
                                                    launchManualMutagenesisMutation.mutate();
                                                }}
                                                disabled={launchBusy || !canLaunchWorkingSet || manualMutationSetCount === 0}
                                                className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200 transition-colors hover:border-emerald-400 disabled:cursor-not-allowed disabled:opacity-50"
                                            >
                                                Launch Manual Mutation Round
                                            </button>
                                        </div>
                                    </div>
                                </div>
                            </div>
                        )}

                        {/* Content */}
                        <div className="bg-slate-900/50 rounded-xl border border-slate-800 min-h-[600px]">
                            {isLoading && activeTab !== 'table' ? (
                                <div className="flex items-center justify-center h-96">
                                    <div className="animate-spin rounded-full h-10 w-10 border-b-2 border-blue-500" />
                                </div>
                            ) : (
                                <>
                                    {isPostRFantibodyReview && (
                                        <div className="border-b border-slate-800/80 px-6 py-3">
                                            <div className="flex flex-wrap items-center gap-3">
                                                <span className="text-xs text-slate-400">Review source</span>
                                                <select
                                                    value={activeReviewSourceSelection}
                                                    onChange={(event) => handleReviewSourceSelectionChange(event.target.value as ReviewSourceSelectorValue)}
                                                    className="min-w-[280px] rounded-lg border border-slate-700 bg-slate-900/70 px-3 py-2 text-xs text-slate-100 outline-none"
                                                >
                                                    <option value="">Select review source...</option>
                                                    <option value="live:filtered">Live screened ({rfFilteredCount.toLocaleString()})</option>
                                                    <option value="live:raw">Live raw ({rfRawCount.toLocaleString()})</option>
                                                    {savedReviewFilterSets.length > 0 && (
                                                        <optgroup label="Saved datasets">
                                                            {savedReviewFilterSets.map((filterSet) => (
                                                                <option key={filterSet.id} value={`saved:${filterSet.id}`}>
                                                                    {filterSet.name} ({filterSet.design_ids?.length ?? filterSet.visible_count ?? 0})
                                                                </option>
                                                            ))}
                                                        </optgroup>
                                                    )}
                                                </select>
                                                {!!activeReviewSourceSelection && (
                                                    <button
                                                        type="button"
                                                        onClick={clearReviewSourceSelection}
                                                        className="rounded-lg border border-slate-700 bg-slate-900/70 px-3 py-2 text-xs text-slate-200 transition-colors hover:border-slate-600"
                                                    >
                                                        Clear
                                                    </button>
                                                )}
                                                <span className="text-xs text-slate-500">
                                                    {reviewSelectionRequired
                                                        ? 'Select a live review set or saved dataset to render the cached RF review data.'
                                                        : loadedSavedReviewFilterSet
                                                            ? `Viewing '${loadedSavedReviewFilterSet.name}' on ${rfReviewSet === 'filtered' ? 'screened' : 'raw'} RF backbones.`
                                                            : rfReviewSet === 'filtered'
                                                                ? 'Viewing the live screened RF backbones.'
                                                                : 'Viewing the live raw RF backbones.'}
                                                </span>
                                            </div>
                                            {savedReviewFilterSets.length > 0 && (
                                                <div className="mt-3 flex flex-wrap gap-2">
                                                    {savedReviewFilterSets.map((filterSet) => (
                                                        <button
                                                            key={filterSet.id}
                                                            type="button"
                                                            onClick={() => applySavedReviewFilterSet(filterSet)}
                                                            className={`rounded-full border px-3 py-1 text-[11px] transition-colors ${loadedSavedReviewFilterSet?.id === filterSet.id
                                                                ? 'border-sky-500/40 bg-sky-500/15 text-sky-100'
                                                                : 'border-slate-700 bg-slate-900/70 text-slate-300 hover:border-slate-600 hover:text-slate-100'
                                                                }`}
                                                        >
                                                            {filterSet.name}
                                                            {filterSet.visible_count != null ? ` (${filterSet.visible_count})` : ''}
                                                        </button>
                                                    ))}
                                                </div>
                                            )}
                                        </div>
                                    )}

                                    {reviewSelectionRequired ? (
                                        <div className="flex min-h-[360px] items-center justify-center px-6 py-12">
                                            <div className="max-w-xl rounded-xl border border-slate-700/60 bg-slate-900/60 p-6 text-center">
                                                <div className="text-sm font-semibold text-slate-100">Select a review source to load data</div>
                                                <p className="mt-2 text-sm leading-6 text-slate-400">
                                                    Nothing is rendered by default for paused RF review jobs. Choose a live raw set, live screened set, or saved dataset from the selector above, and the previously analyzed outputs will be reloaded for that exact selection.
                                                </p>
                                            </div>
                                        </div>
                                    ) : (
                                        <>
                                    {/* OVERVIEW TAB */}
                                    {activeTab === 'overview' && predictionDataTable && activeJob && <div className="p-4"><StructurePredictionWorkspace job={activeJob}
                                        designs={inspectionDesigns} totalDesigns={totalDesigns} selectedDesignId={selectedDesignId} onSelectDesign={selectDesign}
                                        onOpenStructure={() => setActiveTab('structure')} onCompare={() => setActiveTab('compare_designs')}
                                        actions={mdHandoffAvailable ? mdHandoffButton(true) : null}
                                        operationIds={selectedDesignIds} onOperationToggle={(id, checked) => setSelectedDesignIds(ids => checked ? (ids.includes(id) ? ids : [...ids, id]) : ids.filter(item => item !== id))} /></div>}
                                    {activeTab === 'overview' && !['protenix', 'boltz2', 'boltz_cp_experimental', 'esmfold2'].includes(predictionModelId) && overviewStats && (
                                        <div className="p-6 space-y-6">
                                            <div className="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-8 gap-4">
                                                {selectedDesignSupportsAntibodyAnalysis && isPostRFantibodyReview ? (
                                                    <>
                                                        <StatCard label="Outputs in Set" value={overviewStats.total.toLocaleString()} />
                                                        <StatCard
                                                            label="Current Set"
                                                            value={loadedSavedReviewFilterSet?.name || (rfReviewSet === 'filtered' ? 'Screened' : 'Raw')}
                                                            color={loadedSavedReviewFilterSet ? 'text-sky-300' : (rfReviewSet === 'filtered' ? 'text-emerald-300' : 'text-blue-300')}
                                                        />
                                                        <StatCard label="Avg RF pLDDT" value={formatMetric(overviewStats.avgPlddt, 1)} color="text-blue-400" />
                                                        <StatCard label="Avg Epi Cts" value={formatMetric(overviewStats.avgEpitopeContacts, 1)} color="text-lime-400" />
                                                        <StatCard label="Avg Tgt Cts" value={formatMetric(overviewStats.avgTargetContacts, 1)} color="text-emerald-400" />
                                                        <StatCard label="Avg Epi Dist" value={overviewStats.avgEpitopeDistance != null ? `${overviewStats.avgEpitopeDistance.toFixed(1)} Å` : '—'} color="text-amber-300" />
                                                        <StatCard label="Avg Tgt Dist" value={overviewStats.avgTargetDistance != null ? `${overviewStats.avgTargetDistance.toFixed(1)} Å` : '—'} color="text-cyan-300" />
                                                        <StatCard label="Avg Hotspot Cov" value={formatMetric(overviewStats.avgHotspotCoverage, 1)} color="text-violet-300" />
                                                    </>
                                                ) : selectedDesignSupportsPpiFlowAnalysis ? (
                                                    <>
                                                        <StatCard label="Total Outputs" value={overviewStats.total.toLocaleString()} />
                                                        <StatCard label="Source Backbones" value={overviewStats.ppiflowUniqueSources ?? 0} color="text-cyan-300" />
                                                        <StatCard label="Avg ΔIface" value={formatMetric(overviewStats.avgPpiflowDeltaInterface, 2)} color="text-fuchsia-300" />
                                                        <StatCard label="Improved" value={overviewStats.ppiflowImproved ?? 0} subtitle="ΔIface < 0" color="text-emerald-300" />
                                                        <StatCard label="Avg RMSD" value={overviewStats.avgPpiflowRmsd != null ? `${overviewStats.avgPpiflowRmsd.toFixed(2)} Å` : '—'} color="text-cyan-300" />
                                                        <StatCard label="Avg Seq ID" value={formatMetric(overviewStats.avgPpiflowSeqIdentity, 2)} color="text-slate-200" />
                                                        <StatCard label="Zero CA Clash" value={overviewStats.ppiflowZeroClash ?? 0} color="text-emerald-300" />
                                                        <StatCard label="Avg Anchors" value={formatMetric(overviewStats.avgPpiflowAnchors, 1)} color="text-amber-300" />
                                                    </>
                                                ) : (
                                                    <>
                                                        <StatCard label="Total Designs" value={overviewStats.total.toLocaleString()} />
                                                        <StatCard label="Favorites" value={overviewStats.favorites} color="text-yellow-400" />
                                                        <StatCard label="Avg pLDDT" value={formatMetric(overviewStats.avgPlddt, 1)} color="text-blue-400" />
                                                        {tableReviewCapabilities.interface ? (
                                                            <>
                                                                <StatCard label="Avg iPTM" value={formatMetric(overviewStats.avgIptm, 2)} color="text-fuchsia-300" />
                                                                <StatCard label="Avg ipSAE" value={formatMetric(overviewStats.avgIpsae, 3)} color="text-cyan-300" />
                                                                <StatCard label="Avg pTM" value={formatMetric(overviewStats.avgPtm, 2)} color="text-violet-400" />
                                                                <StatCard label="Avg PAE" value={formatMetric(overviewStats.avgPae, 1)} color="text-amber-300" />
                                                                {tableReviewCapabilities.antibody && (
                                                                    <>
                                                                        <StatCard label="Avg Contacts" value={formatMetric(overviewStats.avgEpitopeContacts, 1)} color="text-lime-400" />
                                                                        <StatCard label="High Contacts" value={overviewStats.highContacts} subtitle="≥5 epitope" color="text-lime-400" />
                                                                    </>
                                                                )}
                                                            </>
                                                        ) : tableReviewCapabilities.antibody ? (
                                                            <>
                                                                <StatCard label="Avg pSCE" value={formatMetric(overviewStats.avgPsce, 2)} subtitle="FAMPNN" color="text-cyan-400" />
                                                                <StatCard label="Avg Affinity" value={formatMetric(overviewStats.avgAffinity, 2)} color="text-emerald-400" />
                                                                <StatCard label="Avg Binder %" value={overviewStats.avgBinderProb ? (overviewStats.avgBinderProb * 100).toFixed(0) + '%' : '—'} color="text-emerald-400" />
                                                                <StatCard label="Avg Contacts" value={formatMetric(overviewStats.avgEpitopeContacts, 1)} color="text-lime-400" />
                                                            </>
                                                        ) : tableReviewCapabilities.sequenceDesign ? (
                                                            <StatCard label="Avg pSCE" value={formatMetric(overviewStats.avgPsce, 2)} subtitle="Sequence design" color="text-cyan-400" />
                                                        ) : (
                                                            <StatCard label="Avg pTM" value={formatMetric(overviewStats.avgPtm, 2)} color="text-violet-400" />
                                                        )}
                                                        {overviewStats.annotatedWithFrustration > 0 && (
                                                            <>
                                                                <StatCard label="Avg High Frust" value={formatMetric(overviewStats.avgFrustrationHigh, 1)} color="text-red-400" />
                                                                <StatCard label="Avg % High Frust" value={overviewStats.avgFrustrationPctHigh != null ? `${overviewStats.avgFrustrationPctHigh.toFixed(1)}%` : '—'} color="text-orange-400" />
                                                            </>
                                                        )}
                                                    </>
                                                )}
                                            </div>
                                            {usingReviewRepresentativeFallback && (
                                                <div className="rounded-lg border border-cyan-500/20 bg-cyan-500/5 px-3 py-2 text-xs text-cyan-100">
                                                    Detailed review rows have not been materialized yet for this paused RF stage, so the overview is currently derived from backbone-family representatives and gate metadata instead of persisted design rows.
                                                </div>
                                            )}

                                            <div className="bg-gradient-to-br from-slate-800/60 to-slate-900/60 rounded-xl p-5 border border-slate-700/50">
                                                {selectedDesignSupportsAntibodyAnalysis && isPostRFantibodyReview ? (
                                                    <>
                                                        <h3 className="text-sm font-semibold text-slate-300 mb-4 flex items-center gap-2">
                                                            <span>🧭</span>
                                                            Workflow Screening Summary
                                                            <span className="text-xs text-slate-500 font-normal">(persisted RFA screen outputs)</span>
                                                        </h3>
                                                        <div className="grid grid-cols-4 gap-3">
                                                            <div className="bg-emerald-500/20 rounded-lg p-3 text-center border border-emerald-500/30">
                                                                <div className="text-2xl font-bold text-emerald-300">{overviewStats.screenPassed}</div>
                                                                <div className="text-xs text-emerald-400 font-medium">Passed Screen</div>
                                                                <div className="text-[10px] text-slate-500">workflow-filtered keepers</div>
                                                            </div>
                                                            <div className="bg-amber-500/20 rounded-lg p-3 text-center border border-amber-500/30">
                                                                <div className="text-2xl font-bold text-amber-300">{overviewStats.screenFailed}</div>
                                                                <div className="text-xs text-amber-400 font-medium">Filtered Out</div>
                                                                <div className="text-[10px] text-slate-500">persisted workflow rejects</div>
                                                            </div>
                                                            <div className="bg-cyan-500/20 rounded-lg p-3 text-center border border-cyan-500/30">
                                                                <div className="text-2xl font-bold text-cyan-300">{overviewStats.highContacts}</div>
                                                                <div className="text-xs text-cyan-400 font-medium">High Epi Contact</div>
                                                                <div className="text-[10px] text-slate-500">≥5 epitope contacts</div>
                                                            </div>
                                                            <div className="bg-violet-500/20 rounded-lg p-3 text-center border border-violet-500/30">
                                                                <div className="text-2xl font-bold text-violet-300">{overviewStats.topScreeningReasons.length}</div>
                                                                <div className="text-xs text-violet-400 font-medium">Tracked Reasons</div>
                                                                <div className="text-[10px] text-slate-500">distinct screening labels</div>
                                                            </div>
                                                        </div>
                                                        {overviewStats.topScreeningReasons.length > 0 && (
                                                            <div className="mt-3 grid gap-2 md:grid-cols-2">
                                                                {overviewStats.topScreeningReasons.map(([reason, count]) => (
                                                                    <div key={reason} className="flex items-center justify-between rounded-lg border border-slate-700/50 bg-slate-900/50 px-3 py-2 text-xs">
                                                                        <span className="truncate text-slate-300">{reason}</span>
                                                                        <span className="font-mono text-slate-400">{count}</span>
                                                                    </div>
                                                                ))}
                                                            </div>
                                                        )}
                                                    </>
                                                ) : preferredAnalysisLens === 'fampnn' ? (
                                                    <>
                                                        <h3 className="text-sm font-semibold text-slate-300 mb-4 flex items-center gap-2">
                                                            <span>🧬</span>
                                                            FA-MPNN pSCE Distribution
                                                            <span className="text-xs text-slate-500 font-normal">(average vs worst residue)</span>
                                                        </h3>
                                                        <div className="space-y-4">
                                                            <div>
                                                                <div className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-slate-500">Average pSCE</div>
                                                                <div className="grid grid-cols-4 gap-3">
                                                                    <div className="bg-emerald-500/20 rounded-lg p-3 text-center border border-emerald-500/30">
                                                                        <div className="text-2xl font-bold text-emerald-300">{overviewStats.psceExcellent ?? 0}</div>
                                                                        <div className="text-xs text-emerald-400 font-medium">Excellent</div>
                                                                        <div className="text-[10px] text-slate-500">≤ 0.90</div>
                                                                    </div>
                                                                    <div className="bg-cyan-500/20 rounded-lg p-3 text-center border border-cyan-500/30">
                                                                        <div className="text-2xl font-bold text-cyan-300">{overviewStats.psceGood ?? 0}</div>
                                                                        <div className="text-xs text-cyan-400 font-medium">Good</div>
                                                                        <div className="text-[10px] text-slate-500">0.90 - 1.20</div>
                                                                    </div>
                                                                    <div className="bg-amber-500/20 rounded-lg p-3 text-center border border-amber-500/30">
                                                                        <div className="text-2xl font-bold text-amber-300">{overviewStats.psceModerate ?? 0}</div>
                                                                        <div className="text-xs text-amber-400 font-medium">Moderate</div>
                                                                        <div className="text-[10px] text-slate-500">1.20 - 1.60</div>
                                                                    </div>
                                                                    <div className="bg-rose-500/20 rounded-lg p-3 text-center border border-rose-500/30">
                                                                        <div className="text-2xl font-bold text-rose-300">{overviewStats.psceReview ?? 0}</div>
                                                                        <div className="text-xs text-rose-400 font-medium">Review</div>
                                                                        <div className="text-[10px] text-slate-500">&gt; 1.60</div>
                                                                    </div>
                                                                </div>
                                                            </div>
                                                            <div>
                                                                <div className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-slate-500">Worst Residue pSCE</div>
                                                                <div className="grid grid-cols-4 gap-3">
                                                                    <div className="bg-emerald-500/20 rounded-lg p-3 text-center border border-emerald-500/30">
                                                                        <div className="text-2xl font-bold text-emerald-300">{overviewStats.worstPsceClean ?? 0}</div>
                                                                        <div className="text-xs text-emerald-400 font-medium">Clean</div>
                                                                        <div className="text-[10px] text-slate-500">≤ 1.60</div>
                                                                    </div>
                                                                    <div className="bg-cyan-500/20 rounded-lg p-3 text-center border border-cyan-500/30">
                                                                        <div className="text-2xl font-bold text-cyan-300">{overviewStats.worstPsceWatch ?? 0}</div>
                                                                        <div className="text-xs text-cyan-400 font-medium">Watch</div>
                                                                        <div className="text-[10px] text-slate-500">1.60 - 2.40</div>
                                                                    </div>
                                                                    <div className="bg-amber-500/20 rounded-lg p-3 text-center border border-amber-500/30">
                                                                        <div className="text-2xl font-bold text-amber-300">{overviewStats.worstPsceOutlier ?? 0}</div>
                                                                        <div className="text-xs text-amber-400 font-medium">Outlier</div>
                                                                        <div className="text-[10px] text-slate-500">2.40 - 3.00</div>
                                                                    </div>
                                                                    <div className="bg-rose-500/20 rounded-lg p-3 text-center border border-rose-500/30">
                                                                        <div className="text-2xl font-bold text-rose-300">{overviewStats.worstPsceSevere ?? 0}</div>
                                                                        <div className="text-xs text-rose-400 font-medium">Severe</div>
                                                                        <div className="text-[10px] text-slate-500">&gt; 3.00</div>
                                                                    </div>
                                                                </div>
                                                            </div>
                                                        </div>
                                                        <div className="mt-3 text-xs text-slate-500 flex items-center gap-3">
                                                            <span>Average pSCE captures overall sidechain confidence; worst-residue pSCE surfaces local outliers. Lower is better for both.</span>
                                                        </div>
                                                    </>
                                                ) : selectedDesignSupportsPpiFlowAnalysis ? (
                                                    <>
                                                        <h3 className="text-sm font-semibold text-slate-300 mb-4 flex items-center gap-2">
                                                            <span>🌀</span>
                                                            PPIFlow Refinement Summary
                                                            <span className="text-xs text-slate-500 font-normal">(refined outputs in the current set)</span>
                                                        </h3>
                                                        <div className="grid grid-cols-4 gap-3">
                                                            <div className="bg-emerald-500/20 rounded-lg p-3 text-center border border-emerald-500/30">
                                                                <div className="text-2xl font-bold text-emerald-300">{overviewStats.ppiflowImproved ?? 0}</div>
                                                                <div className="text-xs text-emerald-400 font-medium">Improved</div>
                                                                <div className="text-[10px] text-slate-500">ΔIface &lt; 0</div>
                                                            </div>
                                                            <div className="bg-blue-500/20 rounded-lg p-3 text-center border border-blue-500/30">
                                                                <div className="text-2xl font-bold text-blue-300">{overviewStats.ppiflowLowDrift ?? 0}</div>
                                                                <div className="text-xs text-blue-400 font-medium">Low Drift</div>
                                                                <div className="text-[10px] text-slate-500">RMSD ≤ 1.0 Å</div>
                                                            </div>
                                                            <div className="bg-cyan-500/20 rounded-lg p-3 text-center border border-cyan-500/30">
                                                                <div className="text-2xl font-bold text-cyan-300">{overviewStats.ppiflowZeroClash ?? 0}</div>
                                                                <div className="text-xs text-cyan-400 font-medium">Zero CA Clash</div>
                                                                <div className="text-[10px] text-slate-500">clean local geometry</div>
                                                            </div>
                                                            <div className="bg-rose-500/20 rounded-lg p-3 text-center border border-rose-500/30">
                                                                <div className="text-2xl font-bold text-rose-300">{overviewStats.ppiflowDegraded ?? 0}</div>
                                                                <div className="text-xs text-rose-400 font-medium">Strong Loss</div>
                                                                <div className="text-[10px] text-slate-500">ΔIface &gt; 25</div>
                                                            </div>
                                                        </div>
                                                        <div className="mt-3 text-xs text-slate-500 flex items-center gap-3">
                                                            <span>Lower ΔIface is better. Use RMSD and CA clash to separate local refinement from bad backbone drift.</span>
                                                        </div>
                                                    </>
                                                ) : (tableReviewCapabilities.antibody || tableReviewCapabilities.interface) ? (
                                                    <>
                                                        <h3 className="text-sm font-semibold text-slate-300 mb-4 flex items-center gap-2">
                                                            <span>🔗</span>
                                                            Binding Quality Distribution
                                                            <span className="text-xs text-slate-500 font-normal">(based on {overviewStats.bindingMetricLabel})</span>
                                                        </h3>
                                                        <div className="grid grid-cols-4 gap-3">
                                                            <div className="bg-emerald-500/20 rounded-lg p-3 text-center border border-emerald-500/30">
                                                                <div className="text-2xl font-bold text-emerald-300">{overviewStats.tierA}</div>
                                                                <div className="text-xs text-emerald-400 font-medium">Tier A</div>
                                                                <div className="text-[10px] text-slate-500">Excellent</div>
                                                            </div>
                                                            <div className="bg-blue-500/20 rounded-lg p-3 text-center border border-blue-500/30">
                                                                <div className="text-2xl font-bold text-blue-300">{overviewStats.tierB}</div>
                                                                <div className="text-xs text-blue-400 font-medium">Tier B</div>
                                                                <div className="text-[10px] text-slate-500">Good</div>
                                                            </div>
                                                            <div className="bg-amber-500/20 rounded-lg p-3 text-center border border-amber-500/30">
                                                                <div className="text-2xl font-bold text-amber-300">{overviewStats.tierC}</div>
                                                                <div className="text-xs text-amber-400 font-medium">Tier C</div>
                                                                <div className="text-[10px] text-slate-500">Moderate</div>
                                                            </div>
                                                            <div className="bg-red-500/20 rounded-lg p-3 text-center border border-red-500/30">
                                                                <div className="text-2xl font-bold text-red-300">{overviewStats.tierD}</div>
                                                                <div className="text-xs text-red-400 font-medium">Tier D</div>
                                                                <div className="text-[10px] text-slate-500">Low</div>
                                                            </div>
                                                        </div>
                                                        <div className="mt-3 text-xs text-slate-500 flex items-center gap-3">
                                                            <span>{overviewStats.bindingMetricThresholds}</span>
                                                            <span className="text-amber-500/80">{overviewStats.bindingMetricDetail}</span>
                                                        </div>
                                                    </>
                                                ) : (
                                                    <div className="text-sm text-slate-400">
                                                        Binding-quality tiers are not applicable to this review profile.
                                                    </div>
                                                )}
                                            </div>
                                            {pageSize !== 0 && totalDesigns > designs.length && (
                                                <div className="rounded-lg border border-amber-500/20 bg-amber-500/5 px-3 py-2 text-xs text-amber-100">
                                                    Overview cards and distributions are computed from the currently loaded page of {designs.length} designs, not the full {totalDesigns.toLocaleString()}-design set. Use the page controls to inspect other results or choose a larger page (up to 500).
                                                </div>
                                            )}
                                            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
                                                {/* Top Designs */}
                                                <div className="bg-slate-800/50 rounded-xl p-4 border border-slate-700/50">
                                                    <h3 className="text-sm font-semibold text-slate-300 mb-4">
                                                        {isPostRFantibodyReview
                                                            ? 'Top Backbones by Target Engagement'
                                                            : preferredAnalysisLens === 'fampnn'
                                                                ? 'Top Designs by pSCE'
                                                                : preferredAnalysisLens === 'ppiflow'
                                                                    ? 'Top Refined Backbones by ΔIface'
                                                                    : 'Top Designs by pLDDT'}
                                                    </h3>
                                                    <div className="space-y-2">
                                                        {(isPostRFantibodyReview
                                                            ? [...reviewBackboneRows]
                                                                .sort((a, b) => compareRfEngagement(
                                                                    a.representative || {},
                                                                    b.representative || {},
                                                                ))
                                                                .slice(0, 5)
                                                                .map((row) => (
                                                                    <div key={row.id} className="flex justify-between items-center py-2 px-3 bg-slate-900/50 rounded-lg">
                                                                        <span className="text-sm truncate flex-1">#{row.id}{row.representative?.name ? ` • ${row.representative.name}` : ''}</span>
                                                                        <span className="text-sm font-mono text-emerald-300">
                                                                            {row.representative?.target_contact_count ?? 0} cts • {row.representative?.target_min_distance != null ? row.representative.target_min_distance.toFixed(1) : '—'} Å
                                                                        </span>
                                                                    </div>
                                                                ))
                                                            : [...designs]
                                                                .sort((a, b) => (
                                                                    preferredAnalysisLens === 'fampnn'
                                                                        ? (a.fampnn_psce ?? Number.POSITIVE_INFINITY) - (b.fampnn_psce ?? Number.POSITIVE_INFINITY)
                                                                        : preferredAnalysisLens === 'ppiflow'
                                                                            ? ((a.maturation_delta_interface ?? Number.POSITIVE_INFINITY) - (b.maturation_delta_interface ?? Number.POSITIVE_INFINITY))
                                                                        : (b.plddt_overall ?? 0) - (a.plddt_overall ?? 0)
                                                                ))
                                                                .slice(0, 5)
                                                                .map((d) => (
                                                                    <div key={d.id} className="flex justify-between items-center py-2 px-3 bg-slate-900/50 rounded-lg">
                                                                        <span className="text-sm truncate flex-1">
                                                                            {preferredAnalysisLens === 'ppiflow'
                                                                                ? `${getPpiflowSourceName(d as UntypedApiValue) ?? d.name}${getPpiflowSampleIndex(d as UntypedApiValue) != null ? ` • sample ${getPpiflowSampleIndex(d as UntypedApiValue)}` : ''}`
                                                                                : d.name}
                                                                        </span>
                                                                        <span className={`text-sm font-mono ${preferredAnalysisLens === 'fampnn'
                                                                            ? getMetricColor('fampnn_psce', d.fampnn_psce)
                                                                            : preferredAnalysisLens === 'ppiflow'
                                                                                ? ((d.maturation_delta_interface ?? 0) < 0 ? 'text-emerald-300' : (d.maturation_delta_interface ?? 0) > 0 ? 'text-rose-300' : 'text-slate-300')
                                                                                : getMetricColor('plddt_overall', d.plddt_overall)}`}>
                                                                            {preferredAnalysisLens === 'fampnn'
                                                                                ? formatMetric(d.fampnn_psce, 2)
                                                                                : preferredAnalysisLens === 'ppiflow'
                                                                                    ? formatMetric(d.maturation_delta_interface, 2)
                                                                                : formatMetric(d.plddt_overall, 1)}
                                                                        </span>
                                                                    </div>
                                                                )))}
                                                    </div>
                                                </div>

                                                {/* Model Info */}
                                                <div className="bg-slate-800/50 rounded-xl p-4 border border-slate-700/50">
                                                    <h3 className="text-sm font-semibold text-slate-300 mb-4">Job Information</h3>
                                                    <dl className="space-y-3 text-sm">
                                                        <div className="flex justify-between"><dt className="text-slate-500">Job Name</dt><dd>{activeJob?.name}</dd></div>
                                                        <div className="flex justify-between"><dt className="text-slate-500">Model</dt><dd>{activeJob?.model_id}</dd></div>
                                                        <div className="flex justify-between"><dt className="text-slate-500">Mode</dt><dd>{activeJob?.mode}</dd></div>
                                                        <div className="flex justify-between"><dt className="text-slate-500">Status</dt><dd className="text-emerald-400">{activeJob?.status}</dd></div>
                                                        <div className="flex justify-between"><dt className="text-slate-500">Output Dir</dt><dd className="truncate max-w-[200px]">{activeJob?.output_dir}</dd></div>
                                                    </dl>
                                                </div>
                                            </div>

                                            <div className="bg-slate-800/50 rounded-xl p-4 border border-slate-700/50">
                                                <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
                                                    <div>
                                                        <h3 className="text-sm font-semibold text-slate-300">Analysis Control</h3>
                                                        <p className="mt-2 text-xs leading-5 text-slate-400">
                                                            Run the persisted per-output analyses from one place. These are separate from stage-native metrics like RF review, FA-MPNN pSCE, and PPIFlow outputs.
                                                        </p>
                                                        <div className="mt-3 flex flex-wrap gap-2 text-[11px]">
                                                            <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-emerald-200">
                                                                Cached {overviewAnalysisCounts.cached}
                                                            </span>
                                                            <span className="rounded-full border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-1 text-cyan-200">
                                                                Running {overviewAnalysisCounts.running}
                                                            </span>
                                                            <span className="rounded-full border border-slate-700 bg-slate-900/70 px-2.5 py-1 text-slate-300">
                                                                Missing {overviewAnalysisCounts.missing}
                                                            </span>
                                                            {overviewAnalysisCounts.attention > 0 && (
                                                                <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2.5 py-1 text-amber-200">
                                                                    Attention {overviewAnalysisCounts.attention}
                                                                </span>
                                                            )}
                                                        </div>
                                                    </div>
                                                    <div className="relative flex items-center gap-2 self-start" ref={overviewAnalysisMenuRef}>
                                                        {tableReviewCapabilities.antibody && (
                                                            <button
                                                                type="button"
                                                                onClick={() => runAntibodyAnalysis.mutate()}
                                                                disabled={!selectedDesignId || antibodyAnalysisBusy}
                                                                className={`inline-flex items-center gap-2 rounded-lg border px-3 py-2 text-xs font-semibold transition-colors ${selectedDesignId && !antibodyAnalysisBusy
                                                                    ? 'border-amber-500/40 bg-amber-500/10 text-amber-100 hover:bg-amber-500/20'
                                                                    : 'cursor-not-allowed border-slate-700 bg-slate-900/70 text-slate-500'
                                                                    }`}
                                                                title="Run persisted ANARCII/CDR annotation for the selected output"
                                                            >
                                                                {antibodyAnalysisBusy ? 'Running ANARCII…' : antibodyHasAnnotation ? 'Refresh ANARCII' : 'Run ANARCII'}
                                                            </button>
                                                        )}
                                                        <button
                                                            type="button"
                                                            onClick={() => setShowOverviewAnalysisMenu((current) => !current)}
                                                            disabled={!selectedDesignId}
                                                            className={`inline-flex items-center gap-2 rounded-lg border px-3 py-2 text-xs font-semibold transition-colors ${selectedDesignId
                                                                ? 'border-cyan-500/40 bg-cyan-500/10 text-cyan-200 hover:bg-cyan-500/20'
                                                                : 'cursor-not-allowed border-slate-700 bg-slate-900/70 text-slate-500'
                                                                }`}
                                                        >
                                                            Analyses
                                                            <span className={`text-[10px] transition-transform ${showOverviewAnalysisMenu ? 'rotate-180' : ''}`}>▾</span>
                                                        </button>
                                                        {showOverviewAnalysisMenu && (
                                                            <div className="absolute right-0 z-20 mt-2 w-[430px] rounded-xl border border-slate-700/80 bg-slate-950/95 p-3 shadow-2xl backdrop-blur">
                                                                <div className="border-b border-slate-800/80 pb-3">
                                                                    <div className="text-xs font-semibold uppercase tracking-[0.2em] text-slate-500">Selected Output</div>
                                                                    <div className="mt-2 text-sm font-medium text-white">
                                                                        {selectedDesign ? getFriendlyDesignName(selectedDesign as UntypedApiValue) : 'No output selected'}
                                                                    </div>
                                                                    <div className="mt-1 text-[11px] text-slate-400">
                                                                        {selectedDesign ? `${getOutputSourceLabel(selectedDesign)} • ${selectedDesignSource === 'rfantibody' ? 'RF metrics auto' : 'analyses persist'}` : 'Choose an output first.'}
                                                                    </div>
                                                                </div>
                                                                <div className="mt-3 space-y-2">
                                                                    {overviewAnalysisItems.map((item) => {
                                                                        const statusCopy = formatPersistedAnalysisStatus(item.status);
                                                                        const actionError = overviewAnalysisActionErrors[item.key];
                                                                        const displayedError = actionError || item.error;
                                                                        const canRun = Boolean(selectedDesignId) && !item.busy && !item.unavailableReason;
                                                                        return (
                                                                            <div key={item.key} className="rounded-lg border border-slate-800/80 bg-slate-900/70 p-3">
                                                                                <div className="flex items-start justify-between gap-3">
                                                                                    <div className="min-w-0 flex-1">
                                                                                        <div className="flex flex-wrap items-center gap-2">
                                                                                            <div className="text-sm font-medium text-slate-100">{item.label}</div>
                                                                                            <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider ${getPersistedAnalysisStatusClass(item.status)}`}>
                                                                                                {statusCopy}
                                                                                            </span>
                                                                                        </div>
                                                                                        <div className="mt-1 text-[11px] text-slate-500">{item.scope}</div>
                                                                                        {item.summary && (
                                                                                            <div className="mt-2 text-[11px] text-slate-300">{item.summary}</div>
                                                                                        )}
                                                                                        {displayedError && (
                                                                                            <div className="mt-2 text-[11px] text-rose-300">Last error: {displayedError}</div>
                                                                                        )}
                                                                                    </div>
                                                                                    <button
                                                                                        type="button"
                                                                                        onClick={() => { void runOverviewAnalysisItem(item); }}
                                                                                        disabled={!canRun}
                                                                                        className={`shrink-0 rounded border px-2.5 py-1.5 text-[10px] font-semibold uppercase tracking-wider transition-colors ${canRun
                                                                                            ? 'border-cyan-500/40 bg-cyan-500/10 text-cyan-200 hover:bg-cyan-500/20'
                                                                                            : 'cursor-wait border-slate-700 bg-slate-800 text-slate-500'
                                                                                            }`}
                                                                                    >
                                                                                        {item.busy ? 'Running…' : item.status === 'completed' ? 'Refresh' : 'Run'}
                                                                                    </button>
                                                                                </div>
                                                                            </div>
                                                                        );
                                                                    })}
                                                                </div>
                                                                <div className="mt-3 flex items-center justify-between gap-3 border-t border-slate-800/80 pt-3">
                                                                    <div className="text-[11px] text-slate-500">
                                                                        Run only what you need. Results persist and are reused across tabs.
                                                                    </div>
                                                                    <button
                                                                        type="button"
                                                                        onClick={() => { void runMissingOverviewAnalyses(); }}
                                                                        disabled={!selectedDesignId || overviewAnalysisItems.every((item) => item.status === 'completed' || item.unavailableReason)}
                                                                        className={`rounded border px-3 py-1.5 text-[10px] font-semibold uppercase tracking-wider transition-colors ${selectedDesignId && overviewAnalysisItems.some((item) => item.status !== 'completed' && !item.unavailableReason)
                                                                            ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200 hover:bg-emerald-500/20'
                                                                            : 'cursor-not-allowed border-slate-700 bg-slate-900/70 text-slate-500'
                                                                            }`}
                                                                    >
                                                                        Run Missing
                                                                    </button>
                                                                </div>
                                                            </div>
                                                        )}
                                                    </div>
                                                </div>
                                            </div>
                                        </div>
                                    )}
                                    {activeTab === 'overview' && !['protenix', 'boltz2', 'boltz_cp_experimental', 'esmfold2'].includes(predictionModelId) && !overviewStats && (
                                        <div className="flex min-h-[360px] items-center justify-center px-6 py-12">
                                            <div className="max-w-xl rounded-xl border border-slate-700/60 bg-slate-900/60 p-6 text-center">
                                                <div className="text-sm font-semibold text-slate-100">No overview data loaded</div>
                                                <p className="mt-2 text-sm leading-6 text-slate-400">
                                                    No persisted design rows or review-summary metadata are available for this view. Check this job’s retained results and status for available outputs.
                                                </p>
                                            </div>
                                        </div>
                                    )}

                                    {/* STRUCTURE TAB - Fullscreen-Aware with Overlays */}
                                    {activeTab === 'structure' && exactArtifactId && <p>Exact native document {exactArtifactId} is inspected in Selected candidate workspace → Sources. The Design primary structure is not substituted.</p>}
                                    {activeTab === 'structure' && !exactArtifactId && selectedDesignSupportsStructureViewer && (
                                        <div className="p-4 space-y-3">
                                            <StructurePredictionResults
                                                modelId={predictionModelId}
                                                fullPaeRequested={typeof activeJob?.params?.write_full_pae === 'boolean' ? activeJob.params.write_full_pae : undefined}
                                                enabled={['protenix', 'boltz2', 'boltz_cp_experimental', 'esmfold2'].includes(predictionModelId)}
                                                designs={inspectionDesigns} selectedDesignId={selectedDesignId} onSelectDesign={selectDesign}
                                                structure={(selection, onSelection, companion) => <StructureViewerPane
                                                confidenceCharts={companion}
                                                confidenceSelection={selection} onConfidenceSelection={onSelection}
                                                confidenceCompanion={['protenix', 'boltz2', 'boltz_cp_experimental', 'esmfold2'].includes(predictionModelId)}
                                                selectedDesignId={selectedDesignId}
                                                setSelectedDesignId={selectDesign}
                                                designs={inspectionDesigns}
                                                selectedDesign={selectedDesign}
                                                colorMode={colorMode}
                                                setColorMode={setColorMode}
                                                structureFormat={structureFormat}
                                                antibodySelections={antibodySelections}
                                                antibodyStructureUrl={antibodyData?.imgt_pdb_url}
                                                viewerAnalyses={structureViewerAnalyses}
                                                activeJob={activeJob}
                                                getMetricColor={getMetricColor}
                                                rfMetricScope={rfMetricScope}
                                                setRfMetricScope={setRfMetricScope}
                                            />} />
                                            {activeJob?.status === 'completed' && selectedDesign?.job_id === activeJob.id && selectedDesign.id === selectedDesignId && selectedDesign.pdb_path && (
                                                <SelectedStructureAnalysis key={selectedDesign.id}
                                                    jobId={selectedDesign.job_id} designId={selectedDesign.id}
                                                    launchContextId={destinationLaunchContextId}
                                                    onOpenJob={handleSelectJob} />
                                            )}
                                        </div>
                                    )}

                                    {/* ANTIBODY TAB */}
                                    {activeTab === 'antibody' && selectedDesignSupportsAntibodyAnalysis && (
                                        <div className="p-6 space-y-6">
                                            {!selectedDesign ? (
                                                <div className="flex flex-col items-center justify-center py-20 text-slate-500">
                                                    <div className="text-4xl mb-4">🧬</div>
                                                    <p>Select an antibody design to inspect.</p>
                                                </div>
                                            ) : (
                                                <>
                                                    {!selectedDesignCanRunAntibodyAnalysis && (
                                                        <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-4 text-sm text-amber-100">
                                                            Antibody review applies to this result, but the required structure artifact is unavailable. Analysis actions are disabled.
                                                        </div>
                                                    )}
                                                    <div className="rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                                                        <div className="flex flex-col gap-4">
                                                            <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
                                                                <div>
                                                                    <div className="text-sm font-semibold text-white">Binder Info Inspector</div>
                                                                    <div className="mt-1 text-xs text-slate-400">
                                                                        Inspect CDR annotation, validation metrics, frustration hotspots, and antibody-specific structure overlays for the selected design.
                                                                    </div>
                                                                </div>
                                                                <div className="relative">
                                                                    <select
                                                                        value={selectedDesignId ?? ''}
                                                                        onChange={(e) => selectDesign(e.target.value)}
                                                                        className="appearance-none rounded-lg border border-slate-600/50 bg-slate-700/60 px-3 py-2 pr-8 text-xs text-blue-300 transition-colors hover:bg-slate-600/60 min-w-[280px]"
                                                                    >
                                                                        {SCOPED_OUTPUT_SOURCE_FILTERS
                                                                            .filter((source) => antibodyDesignGroups[source].length > 0 && (antibodySourceFilter === 'all' || antibodySourceFilter === source))
                                                                            .map((source) => (
                                                                                <optgroup key={source} label={`${getOutputSourceLabel(antibodyDesignGroups[source][0])} (${antibodyDesignGroups[source].length})`}>
                                                                                    {antibodyDesignGroups[source].map((d) => (
                                                                                        <option key={d.id} value={d.id}>
                                                                                            {getFriendlyDesignName(d)}{getDesignSelectorMetricLabel(d) ? ` | ${getDesignSelectorMetricLabel(d)}` : ''}
                                                                                        </option>
                                                                                    ))}
                                                                                </optgroup>
                                                                            ))}
                                                                    </select>
                                                                    <div className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 text-slate-400 text-xs">▾</div>
                                                                </div>
                                                            </div>
                                                            <div className="flex flex-wrap gap-2">
                                                                {OUTPUT_SOURCE_FILTER_ORDER.map((source) => {
                                                                    const count = source === 'all' ? antibodyDesignGroups.all.length : antibodyDesignGroups[source].length;
                                                                    if (source !== 'all' && count === 0) return null;
                                                                    const active = antibodySourceFilter === source;
                                                                    return (
                                                                        <button
                                                                            key={source}
                                                                            type="button"
                                                                            onClick={() => setAntibodySourceFilter(source)}
                                                                            className={`rounded-lg border px-3 py-1.5 text-xs transition-colors ${active ? getOutputSourceBadgeClass(source) : 'border-slate-700 bg-slate-900/50 text-slate-400 hover:border-slate-600'}`}
                                                                        >
                                                                            {source === 'all' ? 'All Outputs' : getOutputSourceLabel(antibodyDesignGroups[source][0] || selectedDesign || {})} <span className="opacity-70">{count}</span>
                                                                        </button>
                                                                    );
                                                                })}
                                                            </div>
                                                            <div className="text-[11px] text-slate-500">
                                                                Current set: {antibodyTabDesigns.length} design{antibodyTabDesigns.length === 1 ? '' : 's'}{selectedDesign ? ` • inspecting ${getOutputSourceLabel(selectedDesign)}` : ''}.
                                                            </div>
                                                            <div className="flex flex-wrap items-center gap-3 rounded-lg border border-slate-700/50 bg-slate-900/50 p-3">
                                                                    <label className="flex items-center gap-2 text-xs text-slate-400">
                                                                        <span>Sort by</span>
                                                                        <select
                                                                        value={filterDraft.sortField}
                                                                        onChange={(e) => {
                                                                            const field = e.target.value;
                                                                            setFilterDraft((current) => ({
                                                                                ...current,
                                                                                sortField: field,
                                                                                sortDir: getDefaultSortDirection(field),
                                                                            }));
                                                                        }}
                                                                        className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-white"
                                                                    >
                                                                        {availableSortOptions.map((option) => (
                                                                            <option key={option.value} value={option.value}>{tableHasNativeConfidence && ['plddt_overall', 'ptm', 'iptm'].includes(option.value) ? `Legacy ${option.label}` : option.label}</option>
                                                                        ))}
                                                                    </select>
                                                                </label>
                                                                <button
                                                                    type="button"
                                                                    onClick={() => updateFilterDraft('sortDir', filterDraft.sortDir === 'asc' ? 'desc' : 'asc')}
                                                                    className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200"
                                                                >
                                                                    {filterDraft.sortDir === 'asc' ? 'Asc ↑' : 'Desc ↓'}
                                                                </button>
                                                                <label className="flex items-center gap-2 text-xs text-slate-400">
                                                                    <span>{isPostRFantibodyReview ? 'CDR Epi Cts ≥' : 'Epi Cts ≥'}</span>
                                                                    <input
                                                                        type="number"
                                                                        min="0"
                                                                        value={filterDraft.contactsMin}
                                                                        onChange={(e) => updateFilterDraft('contactsMin', Number(e.target.value || 0))}
                                                                        onKeyDown={handleDraftFilterKeyDown}
                                                                        className="w-14 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
                                                                    />
                                                                </label>
                                                                <label className="flex items-center gap-2 text-xs text-slate-400">
                                                                    <span>{isPostRFantibodyReview ? 'CDR Tgt Cts ≥' : 'Any Tgt Cts ≥'}</span>
                                                                    <input
                                                                        type="number"
                                                                        min="0"
                                                                        value={filterDraft.targetContactsMin}
                                                                        onChange={(e) => updateFilterDraft('targetContactsMin', Number(e.target.value || 0))}
                                                                        onKeyDown={handleDraftFilterKeyDown}
                                                                        className="w-14 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
                                                                    />
                                                                </label>
                                                                <label className="flex items-center gap-2 text-xs text-slate-400">
                                                                    <span>{isPostRFantibodyReview ? 'CDR Epi Dist ≤' : 'Epi Dist ≤'}</span>
                                                                    <input
                                                                        type="number"
                                                                        min="0"
                                                                        step="0.5"
                                                                        value={filterDraft.epitopeMaxDist}
                                                                        onChange={(e) => updateFilterDraft('epitopeMaxDist', e.target.value)}
                                                                        onKeyDown={handleDraftFilterKeyDown}
                                                                        className="w-16 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
                                                                    />
                                                                </label>
                                                                <label className="flex items-center gap-2 text-xs text-slate-400">
                                                                    <span>{isPostRFantibodyReview ? 'CDR-Tgt Dist ≤' : 'Any-Tgt Dist ≤'}</span>
                                                                    <input
                                                                        type="number"
                                                                        min="0"
                                                                        step="0.5"
                                                                        value={filterDraft.targetMaxDist}
                                                                        onChange={(e) => updateFilterDraft('targetMaxDist', e.target.value)}
                                                                        onKeyDown={handleDraftFilterKeyDown}
                                                                        className="w-16 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
                                                                    />
                                                                </label>
                                                                <label className="flex items-center gap-2 text-xs text-slate-400">
                                                                    <span>H3</span>
                                                                    <input
                                                                        type="number"
                                                                        min="0"
                                                                        value={filterDraft.cdrH3Min}
                                                                        onChange={(e) => updateFilterDraft('cdrH3Min', e.target.value)}
                                                                        onKeyDown={handleDraftFilterKeyDown}
                                                                        placeholder="min"
                                                                        className="w-14 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
                                                                    />
                                                                    <span>–</span>
                                                                    <input
                                                                        type="number"
                                                                        min="0"
                                                                        value={filterDraft.cdrH3Max}
                                                                        onChange={(e) => updateFilterDraft('cdrH3Max', e.target.value)}
                                                                        onKeyDown={handleDraftFilterKeyDown}
                                                                        placeholder="max"
                                                                        className="w-14 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
                                                                    />
                                                                </label>
                                                                <button
                                                                    type="button"
                                                                    onClick={applyDraftFilters}
                                                                    disabled={!filterDraftDirty}
                                                                    className={`rounded border px-2 py-1 text-xs transition-colors ${filterDraftDirty ? 'border-blue-500/50 bg-blue-500/10 text-blue-200 hover:bg-blue-500/20' : 'border-slate-700 bg-slate-950 text-slate-500'}`}
                                                                >
                                                                    Apply Filters
                                                                </button>
                                                                <button
                                                                    type="button"
                                                                    onClick={clearRfaFilters}
                                                                    className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-300"
                                                                >
                                                                    Clear
                                                                </button>
                                                            </div>
                                                            <div className="text-[11px] text-slate-500">
                                                                {selectedDesignSource === 'rfantibody'
                                                                    ? `${rfMetricLabels.short} engagement shown. Whole-antibody lens includes framework contacts.`
                                                                    : 'Any-Target: whole target. Epitope: selected residues.'}
                                                            </div>
                                                        </div>
                                                    </div>

                                                    {selectedDesignSource === 'rfantibody' && (
                                                        <div className="mb-4 rounded-xl border border-violet-500/20 bg-violet-500/5 p-4">
                                                            <div className="flex flex-wrap items-center justify-between gap-3">
                                                                <div>
                                                                    <div className="text-[11px] uppercase tracking-wider text-violet-200">RF Screening Lens</div>
                                                                    <div className="mt-1 text-sm text-slate-300">
                                                                        Headline engagement metrics are currently showing <span className="font-semibold text-white">{rfMetricLabels.short}</span>.
                                                                    </div>
                                                                </div>
                                                                <div className="inline-flex rounded-lg border border-slate-700/70 bg-slate-950/60 p-1">
                                                                    {(['cdr_loops', 'whole_antibody'] as RfScreeningScope[]).map((scope) => {
                                                                        const active = rfMetricScope === scope;
                                                                        return (
                                                                            <button
                                                                                key={scope}
                                                                                type="button"
                                                                                onClick={() => setRfMetricScope(scope)}
                                                                                className={`rounded-md px-3 py-1.5 text-xs transition-colors ${active
                                                                                    ? 'bg-violet-500/20 text-violet-100'
                                                                                    : 'text-slate-400 hover:text-slate-200'}`}
                                                                            >
                                                                                {RF_SCOPE_LABELS[scope].short}
                                                                            </button>
                                                                        );
                                                                    })}
                                                                </div>
                                                            </div>
                                                            {Array.isArray(selectedDesignRfLoopSummary?.redesign_candidate_loops) && selectedDesignRfLoopSummary.redesign_candidate_loops.length > 0 && (
                                                                <div className="mt-3 text-xs text-amber-200">
                                                                    Suggested redesign loops: {(selectedDesignRfLoopSummary.redesign_candidate_loops as string[]).join(', ')}
                                                                </div>
                                                            )}
                                                        </div>
                                                    )}

                                                    {selectedDesign && (
                                                        <div className={`mb-4 rounded-xl border p-4 ${selectedDesignUnsupported ? 'border-amber-500/30 bg-amber-500/10' : 'border-slate-700/50 bg-slate-800/40'}`}>
                                                            <div className="flex flex-wrap items-start justify-between gap-3">
                                                                <div>
                                                                    <div className="text-[11px] uppercase tracking-wider text-slate-500">Result Contract</div>
                                                                    <div className="mt-1 text-sm text-slate-200">
                                                                        {selectedDesign.analysis_contract_id || 'Unsupported / raw result'}
                                                                    </div>
                                                                    {selectedDesignUnsupported && (
                                                                        <div className="mt-1 text-xs text-amber-100">{selectedDesignUnsupportedReason}</div>
                                                                    )}
                                                                </div>
                                                                <div className="flex flex-wrap gap-2 text-[11px]">
                                                                    {selectedDesignSupportsStructureViewer && <span className="rounded-full border border-sky-500/30 bg-sky-500/10 px-2 py-1 text-sky-100">structure viewer</span>}
                                                                    {selectedDesignSupportsAntibodyAnalysis && <span className="rounded-full border border-violet-500/30 bg-violet-500/10 px-2 py-1 text-violet-100">antibody analysis</span>}
                                                                    {selectedDesignSupportsSequenceAnalysis && <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-1 text-emerald-100">sequence metrics</span>}
                                                                    {selectedDesignSupportsPpiFlowAnalysis && <span className="rounded-full border border-fuchsia-500/30 bg-fuchsia-500/10 px-2 py-1 text-fuchsia-100">PPIFlow maturation</span>}
                                                                    {selectedDesignUnsupported && <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-amber-100">generic metadata only</span>}
                                                                </div>
                                                            </div>
                                                        </div>
                                                    )}

                                                    <div className="grid grid-cols-2 xl:grid-cols-4 gap-4">
                                                        {selectedDesignMetricCards.map((card) => (
                                                            <div key={card.label} className="rounded-xl border border-slate-700/50 bg-slate-800/50 p-4">
                                                                <div className="text-[11px] uppercase tracking-wider text-slate-500">{card.label}</div>
                                                                <div className={`mt-2 text-lg font-semibold ${card.tone}`}>{card.value as UntypedApiValue}</div>
                                                            </div>
                                                        ))}
                                                    </div>

                                                    {selectedDesignSequenceEntries.length > 0 && (
                                                        <div className="mt-4 rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                                                            <div className="flex flex-wrap items-start justify-between gap-3">
                                                                <div>
                                                                    <div className="text-[11px] uppercase tracking-wider text-slate-500">
                                                                        {selectedDesignHasPpiflowLens ? 'PPIFlow Sequence Record' : 'FAMPNN Sequence Record'}
                                                                    </div>
                                                                    <div className="mt-2 text-xs font-semibold text-white">Full Amino-Acid Sequence</div>
                                                                    <div className="mt-1 text-[11px] text-slate-400">
                                                                        {selectedDesignSequenceSourceLabel} • {selectedDesignSequenceChainSummary || 'stage-native order'} • {selectedDesignFullSequence.length} aa total
                                                                    </div>
                                                                </div>
                                                                <div className="flex flex-wrap items-center gap-2">
                                                                    <button
                                                                        type="button"
                                                                        onClick={() => void handleCopySequenceText(selectedDesignFullSequence, 'full')}
                                                                        disabled={!selectedDesignFullSequence}
                                                                        className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3 py-1.5 text-[11px] font-medium text-emerald-100 transition-colors hover:bg-emerald-500/20"
                                                                    >
                                                                        {sequenceCopyFeedback === 'full' ? 'Copied Full Sequence' : 'Copy Full Sequence'}
                                                                    </button>
                                                                    <button
                                                                        type="button"
                                                                        onClick={() => void handleCopySequenceText(selectedDesignFullSequenceFasta, 'fasta')}
                                                                        disabled={!selectedDesignFullSequenceFasta}
                                                                        className="rounded-md border border-slate-600 bg-slate-900/60 px-3 py-1.5 text-[11px] font-medium text-slate-200 transition-colors hover:border-slate-500 hover:bg-slate-900"
                                                                    >
                                                                        {sequenceCopyFeedback === 'fasta' ? 'Copied FASTA' : 'Copy FASTA'}
                                                                    </button>
                                                                </div>
                                                            </div>
                                                            <div className="mt-3 overflow-x-auto rounded-lg border border-slate-700/40 bg-slate-950/55 p-4">
                                                                <pre className="font-mono text-xs leading-6 text-slate-100 whitespace-pre">
                                                                    {selectedDesignSequenceViewerText}
                                                                </pre>
                                                            </div>
                                                            <div className="mt-3 flex flex-wrap gap-2">
                                                                {selectedDesignSequenceEntries.map((entry) => (
                                                                    <div key={`${entry.chain}:${entry.length}`} className="rounded-full border border-slate-700/50 bg-slate-950/40 px-3 py-1 text-[11px] text-slate-300">
                                                                        Chain {entry.chain} • {entry.length} aa{entry.psce != null ? ` • pSCE ${entry.psce.toFixed(2)}` : ''}
                                                                    </div>
                                                                ))}
                                                            </div>
                                                            <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
                                                                <span>Wrapped in 10-aa blocks with line ranges for manual inspection.</span>
                                                                <span className={sequenceCopyFeedback === 'error' ? 'text-rose-300' : 'text-slate-500'}>
                                                                    {sequenceCopyFeedback === 'error'
                                                                        ? 'Clipboard write failed. Manual select/copy still works.'
                                                                        : 'Use FASTA copy to preserve explicit chain boundaries.'}
                                                                </span>
                                                            </div>
                                                        </div>
                                                    )}

                                                    {(selectedDesignStageSettingsRows.length > 0 || selectedDesignPpiflowSummaryRows.length > 0 || selectedDesignLineageRows.length > 0 || selectedDesignPpiflowLoopRows.length > 0) && (
                                                        <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-4">
                                                            {selectedDesignLineageRows.length > 0 && (
                                                                <div className="rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                                                                    <div className="text-[11px] uppercase tracking-wider text-slate-500">Lineage & Source</div>
                                                                    <div className="mt-3 space-y-2 text-xs">
                                                                        {selectedDesignLineageRows.map((entry) => {
                                                                            const [label, value] = entry;
                                                                            return (
                                                                            <div key={label ?? 'lineage'} className="flex items-start justify-between gap-3 rounded-lg bg-slate-950/40 px-3 py-2">
                                                                                <span className="text-slate-500">{label}</span>
                                                                                <span className="max-w-[60%] break-words text-right font-mono text-slate-200">{value}</span>
                                                                            </div>
                                                                            );
                                                                        })}
                                                                    </div>
                                                                </div>
                                                            )}

                                                            {selectedDesignStageSettingsRows.length > 0 && (
                                                                <div className="rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                                                                    <div className="text-[11px] uppercase tracking-wider text-slate-500">
                                                                        {selectedDesignSource === 'fampnn' ? 'FAMPNN Settings' : selectedDesignSource === 'caliby' ? 'Caliby Settings' : 'PPIFlow Settings'}
                                                                    </div>
                                                                    <div className="mt-3 space-y-2 text-xs">
                                                                        {selectedDesignStageSettingsRows.map(([label, value]) => (
                                                                            <div key={label} className="flex items-start justify-between gap-3 rounded-lg bg-slate-950/40 px-3 py-2">
                                                                                <span className="text-slate-500">{label}</span>
                                                                                <span className="max-w-[60%] break-words text-right font-mono text-slate-200">{value}</span>
                                                                            </div>
                                                                        ))}
                                                                    </div>
                                                                </div>
                                                            )}

                                                            {selectedDesignPpiflowSummaryRows.length > 0 && (
                                                                <div className="rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                                                                    <div className="text-[11px] uppercase tracking-wider text-slate-500">PPIFlow Refinement Record</div>
                                                                    <MaturationEvidence
                                                                        comparisons={selectedDesign.confidence_metrics?.maturation_comparisons}
                                                                        completeness={selectedDesign.metric_completeness?.ppiflow}
                                                                    />
                                                                    <div className="mt-3 space-y-2 text-xs">
                                                                        {selectedDesignPpiflowSummaryRows.map(([label, value]) => (
                                                                            <div key={label} className="flex items-start justify-between gap-3 rounded-lg bg-slate-950/40 px-3 py-2">
                                                                                <span className="text-slate-500">{label}</span>
                                                                                <span className="max-w-[60%] break-words text-right font-mono text-slate-200">{value}</span>
                                                                            </div>
                                                                        ))}
                                                                    </div>
                                                                </div>
                                                            )}

                                                            {selectedDesignPpiflowLoopRows.length > 0 && (
                                                                <div className="rounded-xl border border-slate-700/50 bg-slate-800/40 p-4 xl:col-span-4">
                                                                    <div className="text-[11px] uppercase tracking-wider text-slate-500">PPIFlow Loop Deltas</div>
                                                                    <div className="mt-3 overflow-x-auto rounded-lg border border-slate-700/40 bg-slate-950/40">
                                                                        <table className="min-w-full text-xs">
                                                                            <thead className="bg-slate-900/80 text-slate-400">
                                                                                <tr>
                                                                                    <th className="px-3 py-2 text-left font-medium">Loop</th>
                                                                                    <th className="px-3 py-2 text-left font-medium">Selected</th>
                                                                                    <th className="px-3 py-2 text-left font-medium">Objective</th>
                                                                                    <th className="px-3 py-2 text-left font-medium">ΔIface</th>
                                                                                    <th className="px-3 py-2 text-left font-medium">RMSD</th>
                                                                                    <th className="px-3 py-2 text-left font-medium">ΔTgt Cts</th>
                                                                                    <th className="px-3 py-2 text-left font-medium">ΔTgt Dist</th>
                                                                                    <th className="px-3 py-2 text-left font-medium">ΔEpi Cts</th>
                                                                                    <th className="px-3 py-2 text-left font-medium">ΔEpi Dist</th>
                                                                                </tr>
                                                                            </thead>
                                                                            <tbody>
                                                                                {selectedDesignPpiflowLoopRows.map((row) => (
                                                                                    <tr key={row.loopId} className="border-t border-slate-800/70">
                                                                                        <td className="px-3 py-2 font-mono text-slate-200">{row.loopId}</td>
                                                                                        <td className={`px-3 py-2 ${row.selected ? 'text-emerald-300' : 'text-slate-500'}`}>{row.selected ? 'yes' : 'no'}</td>
                                                                                        <td className={`px-3 py-2 font-mono ${row.objectiveScore != null ? (row.objectiveScore <= 0 ? 'text-emerald-300' : 'text-rose-300') : 'text-slate-500'}`}>{formatMetric(row.objectiveScore, 2)}</td>
                                                                                        <td className={`px-3 py-2 font-mono ${row.deltaInterface != null ? (row.deltaInterface < 0 ? 'text-emerald-300' : row.deltaInterface > 0 ? 'text-rose-300' : 'text-slate-300') : 'text-slate-500'}`}>{formatMetric(row.deltaInterface, 2)}</td>
                                                                                        <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(row.rmsd, 2)}</td>
                                                                                        <td className={`px-3 py-2 font-mono ${row.targetContactDelta != null ? (row.targetContactDelta > 0 ? 'text-emerald-300' : row.targetContactDelta < 0 ? 'text-rose-300' : 'text-slate-300') : 'text-slate-500'}`}>{row.targetContactDelta != null ? (row.targetContactDelta > 0 ? `+${row.targetContactDelta}` : String(row.targetContactDelta)) : '—'}</td>
                                                                                        <td className={`px-3 py-2 font-mono ${row.targetDistanceDelta != null ? (row.targetDistanceDelta > 0 ? 'text-emerald-300' : row.targetDistanceDelta < 0 ? 'text-rose-300' : 'text-slate-300') : 'text-slate-500'}`}>{formatMetric(row.targetDistanceDelta, 2)}</td>
                                                                                        <td className={`px-3 py-2 font-mono ${row.epitopeContactDelta != null ? (row.epitopeContactDelta > 0 ? 'text-emerald-300' : row.epitopeContactDelta < 0 ? 'text-rose-300' : 'text-slate-300') : 'text-slate-500'}`}>{row.epitopeContactDelta != null ? (row.epitopeContactDelta > 0 ? `+${row.epitopeContactDelta}` : String(row.epitopeContactDelta)) : '—'}</td>
                                                                                        <td className={`px-3 py-2 font-mono ${row.epitopeDistanceDelta != null ? (row.epitopeDistanceDelta > 0 ? 'text-emerald-300' : row.epitopeDistanceDelta < 0 ? 'text-rose-300' : 'text-slate-300') : 'text-slate-500'}`}>{formatMetric(row.epitopeDistanceDelta, 2)}</td>
                                                                                    </tr>
                                                                                ))}
                                                                            </tbody>
                                                                        </table>
                                                                    </div>
                                                                </div>
                                                            )}
                                                        </div>
                                                    )}

                                                    {selectedDesignSource === 'rfantibody' && selectedDesignRfLoopEntries.length > 0 && (
                                                        <div className="mt-4 rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                                                            <div className="flex items-center justify-between gap-3">
                                                                <div className="text-[11px] uppercase tracking-wider text-slate-500">Per-Loop RF Engagement</div>
                                                                <div className="text-[11px] text-slate-500">Spot detached loops before PPIFlow or redesign.</div>
                                                            </div>
                                                            <div className="mt-3 grid grid-cols-1 gap-3 xl:grid-cols-3">
                                                                {selectedDesignRfLoopEntries.map(({ loopId, metrics }) => {
                                                                    const status = String(metrics.screening_status || metrics.screening_note || '').trim();
                                                                    return (
                                                                        <div key={loopId} className={`rounded-lg border p-3 ${metrics.redesign_candidate ? 'border-amber-500/30 bg-amber-500/10' : 'border-slate-700/50 bg-slate-900/40'}`}>
                                                                            <div className="flex items-center justify-between gap-2">
                                                                                <div className="text-sm font-semibold text-white">{loopId}</div>
                                                                                {status && (
                                                                                    <span className={`rounded-full px-2 py-0.5 text-[10px] uppercase tracking-wider ${metrics.redesign_candidate ? 'bg-amber-500/20 text-amber-100' : 'bg-emerald-500/20 text-emerald-100'}`}>
                                                                                        {status.replace(/_/g, ' ')}
                                                                                    </span>
                                                                                )}
                                                                            </div>
                                                                            <div className="mt-3 grid grid-cols-2 gap-2 text-xs">
                                                                                <div className="rounded bg-slate-950/60 px-2 py-2 text-slate-300">
                                                                                    <div className="text-[10px] uppercase tracking-wider text-slate-500">Epi Cts</div>
                                                                                    <div className="mt-1 font-mono text-sm text-white">{metrics.epitope_contact_count ?? '—'}</div>
                                                                                </div>
                                                                                <div className="rounded bg-slate-950/60 px-2 py-2 text-slate-300">
                                                                                    <div className="text-[10px] uppercase tracking-wider text-slate-500">Target Cts</div>
                                                                                    <div className="mt-1 font-mono text-sm text-white">{metrics.target_contact_count ?? '—'}</div>
                                                                                </div>
                                                                                <div className="rounded bg-slate-950/60 px-2 py-2 text-slate-300">
                                                                                    <div className="text-[10px] uppercase tracking-wider text-slate-500">Epi Dist</div>
                                                                                    <div className="mt-1 font-mono text-sm text-white">{metrics.epitope_min_distance != null ? `${metrics.epitope_min_distance.toFixed(2)} Å` : '—'}</div>
                                                                                </div>
                                                                                <div className="rounded bg-slate-950/60 px-2 py-2 text-slate-300">
                                                                                    <div className="text-[10px] uppercase tracking-wider text-slate-500">Target Dist</div>
                                                                                    <div className="mt-1 font-mono text-sm text-white">{metrics.target_min_distance != null ? `${metrics.target_min_distance.toFixed(2)} Å` : '—'}</div>
                                                                                </div>
                                                                            </div>
                                                                            {metrics.screening_note && metrics.screening_note !== metrics.screening_status && (
                                                                                <div className="mt-3 text-[11px] text-slate-400">
                                                                                    {metrics.screening_note}
                                                                                </div>
                                                                            )}
                                                                            {metrics.redesign_candidate && (
                                                                                <div className="mt-3 text-[11px] text-amber-200">
                                                                                    Candidate for PPIFlow/redesign triage.
                                                                                </div>
                                                                            )}
                                                                        </div>
                                                                    );
                                                                })}
                                                            </div>
                                                        </div>
                                                    )}

                                                    <div className="mt-4 grid grid-cols-1 xl:grid-cols-2 gap-4">
                                                        <div className="rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                                                            <div className="text-[11px] uppercase tracking-wider text-slate-500">Nearest Epitope Pair</div>
                                                            <div className="mt-2 text-sm text-slate-200">
                                                                {selectedDesign.epitope_nearest_antibody_residue && selectedDesign.epitope_nearest_target_residue
                                                                    ? `${selectedDesign.epitope_nearest_antibody_residue} ↔ ${selectedDesign.epitope_nearest_target_residue}`
                                                                    : '—'}
                                                            </div>
                                                            <div className="mt-2 text-xs text-slate-500">
                                                                Atom pair: {selectedDesign.epitope_nearest_antibody_atom && selectedDesign.epitope_nearest_target_atom
                                                                    ? `${selectedDesign.epitope_nearest_antibody_atom} ↔ ${selectedDesign.epitope_nearest_target_atom}`
                                                                    : '—'}
                                                            </div>
                                                        </div>
                                                        <div className="rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                                                            <div className="text-[11px] uppercase tracking-wider text-slate-500">Nearest Target Pair</div>
                                                            <div className="mt-2 text-sm text-slate-200">
                                                                {selectedDesign.target_nearest_antibody_residue && selectedDesign.target_nearest_target_residue
                                                                    ? `${selectedDesign.target_nearest_antibody_residue} ↔ ${selectedDesign.target_nearest_target_residue}`
                                                                    : '—'}
                                                            </div>
                                                            <div className="mt-2 text-xs text-slate-500">
                                                                Atom pair: {selectedDesign.target_nearest_antibody_atom && selectedDesign.target_nearest_target_atom
                                                                    ? `${selectedDesign.target_nearest_antibody_atom} ↔ ${selectedDesign.target_nearest_target_atom}`
                                                                    : '—'}
                                                            </div>
                                                        </div>
                                                    </div>

                                                    {!antibodyHasAnnotation && (
                                                        <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-4 text-xs text-amber-100">
                                                            <div className="flex flex-wrap items-center justify-between gap-3">
                                                                <div>
                                                                    <div className="font-semibold uppercase tracking-wider text-amber-200">Binder Annotation</div>
                                                                    <div className="mt-1 text-amber-100/90">
                                                                        CDR annotation is now on-demand and persisted. Run it once for this design to cache loops, overlays, and framework-contact regions.
                                                                    </div>
                                                                </div>
                                                                <div className="flex items-center gap-3">
                                                                    <span className="text-[11px] uppercase tracking-wider text-amber-200/80">{antibodyAnalysisStatusCopy}</span>
                                                                    <button
                                                                        type="button"
                                                                        onClick={() => runAntibodyAnalysis.mutate()}
                                                                        disabled={antibodyAnalysisBusy}
                                                                        className={`rounded-lg border px-3 py-1.5 text-[11px] font-semibold uppercase tracking-wider transition-colors ${antibodyAnalysisBusy
                                                                            ? 'cursor-wait border-amber-500/20 bg-amber-500/10 text-amber-300/50'
                                                                            : 'border-amber-400/50 bg-amber-400/15 text-amber-100 hover:bg-amber-400/25'
                                                                            }`}
                                                                    >
                                                                        {antibodyAnalysisBusy ? 'Running…' : 'Run Annotation'}
                                                                    </button>
                                                                </div>
                                                            </div>
                                                            {antibodyAnalysisRun?.error_message && (
                                                                <div className="mt-3 text-[11px] text-rose-200">Last error: {antibodyAnalysisRun.error_message}</div>
                                                            )}
                                                        </div>
                                                    )}

                                                    <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
                                                        <div className="xl:col-span-2 rounded-xl border border-slate-700/50 bg-slate-800/50 overflow-hidden">
                                                            <div className="flex items-center justify-between border-b border-slate-700/50 bg-slate-800/80 px-4 py-3">
                                                                <h3 className="text-sm font-semibold text-white">CDR Loops</h3>
                                                                <div className="text-[11px] text-slate-500">{antibodyData?.imgt_pdb_url ? 'IMGT renumbered view available' : 'Using original structure numbering'}</div>
                                                            </div>
                                                            <div className="overflow-x-auto p-4">
                                                                <table className="w-full text-sm">
                                                                    <thead>
                                                                        <tr className="border-b border-slate-700/50 text-left text-xs uppercase tracking-wider text-slate-400">
                                                                            <th className="pb-2">Chain</th>
                                                                            <th className="pb-2">Region</th>
                                                                            <th className="pb-2">Sequence</th>
                                                                            <th className="pb-2 text-right">Length</th>
                                                                        </tr>
                                                                    </thead>
                                                                    <tbody className="divide-y divide-slate-700/30 font-mono">
                                                                        {antibodyLoopRows.map((row) => (
                                                                            <tr key={row.region} className="hover:bg-slate-700/20">
                                                                                <td className="py-2 text-slate-500">{row.chain}</td>
                                                                                <td className="py-2 font-bold text-slate-300">{row.region}</td>
                                                                                <td className="py-2 text-white break-all">{row.sequence || '—'}</td>
                                                                                <td className="py-2 text-right text-slate-500">{row.length ?? '—'}</td>
                                                                            </tr>
                                                                        ))}
                                                                    </tbody>
                                                                </table>
                                                            </div>
                                                        </div>

                                                        <div className="space-y-6">
                                                            <div className="rounded-xl border border-slate-700/50 bg-slate-800/50 p-4">
                                                                <h3 className="text-sm font-semibold text-white">Framework Contact Hotspots</h3>
                                                                <div className="mt-3 space-y-2 text-xs">
                                                                    {[
                                                                        ['FR2', selectedDesign.fr2_contacts ?? antibodyData?.framework_regions?.fr2_contacts],
                                                                        ['DE', selectedDesign.de_loop ?? antibodyData?.framework_regions?.de_loop],
                                                                        ['FR3', selectedDesign.fr3_contacts ?? antibodyData?.framework_regions?.fr3_contacts],
                                                                        ['FR4', selectedDesign.fr4_contacts ?? antibodyData?.framework_regions?.fr4_contacts],
                                                                    ].map(([label, value]) => (
                                                                        <div key={label} className="flex items-center justify-between rounded-lg bg-slate-900/50 px-3 py-2">
                                                                            <span className="text-slate-500">{label}</span>
                                                                            <span className="font-mono text-slate-200">{(value as string) || '—'}</span>
                                                                        </div>
                                                                    ))}
                                                                </div>
                                                            </div>

                                                            <div className="rounded-xl border border-slate-700/50 bg-slate-800/50 p-4">
                                                                <div className="flex items-center justify-between gap-3">
                                                                    <h3 className="text-sm font-semibold text-white">Frustration analysis hotspots</h3>
                                                                    {selectedDesign.frustration_csv_relpath && (
                                                                        <div className="flex items-center gap-2">
                                                                            <a
                                                                                href={resolveApiResourceUrl(buildFileStreamUrl(selectedDesign.frustration_csv_relpath))}
                                                                                target="_blank"
                                                                                rel="noreferrer"
                                                                                className="rounded-lg border border-slate-600 px-2.5 py-1 text-[11px] font-medium text-slate-300 transition-colors hover:border-slate-500 hover:text-white"
                                                                            >
                                                                                Open CSV
                                                                            </a>
                                                                            <a
                                                                                href={resolveApiResourceUrl(buildFileDownloadUrl(selectedDesign.frustration_csv_relpath))}
                                                                                className="rounded-lg border border-slate-600 px-2.5 py-1 text-[11px] font-medium text-slate-300 transition-colors hover:border-slate-500 hover:text-white"
                                                                            >
                                                                                Download CSV
                                                                            </a>
                                                                        </div>
                                                                    )}
                                                                </div>
                                                                <div className="mt-3 space-y-2 text-xs">
                                                                    {antibodyTopFrustrationResidues.length > 0 ? antibodyTopFrustrationResidues.map((row: UntypedApiValue) => (
                                                                        <div key={`${row.chain}:${row.pos}`} className="flex items-center justify-between rounded-lg bg-slate-900/50 px-3 py-2">
                                                                            <span className="font-mono text-slate-300">{row.chain}{row.pos}</span>
                                                                            <span className={`${row.frust <= -1 ? 'text-amber-300' : row.frust > 0.55 ? 'text-red-300' : 'text-slate-400'}`}>{row.frust.toFixed(2)} {row.frustClass}</span>
                                                                        </div>
                                                                    )) : (
                                                                        <div className="rounded-lg bg-slate-900/50 px-3 py-3 text-slate-500">No frustration annotation on this design.</div>
                                                                    )}
                                                                </div>
                                                            </div>
                                                        </div>
                                                    </div>

                                                    <div className="h-[500px] overflow-hidden rounded-xl border border-slate-700/50 bg-slate-900 relative">
                                                        <div className="absolute top-3 left-3 z-10 rounded bg-slate-900/80 px-3 py-1 text-xs text-slate-300 pointer-events-none">
                                                            {getFriendlyDesignName(selectedDesign)} • {antibodyData?.imgt_pdb_url ? 'IMGT Renumbered Structure' : 'Original Structure'}
                                                        </div>
                                                        <MolstarViewer
                                                            structureUrl={antibodyData?.imgt_pdb_url || (selectedDesignId ? `/api/designs/${selectedDesignId}/pdb` : undefined)}
                                                            format="pdb"
                                                            alphafoldView={false}
                                                            height="100%"
                                                            backgroundColor="#0f172a"
                                                            hideControls={true}
                                                            selections={antibodySelections}
                                                            label="CDR overlay: H1 red, H2 green, H3 blue, L1 yellow, L2 cyan, L3 magenta"
                                                        />
                                                    </div>

                                                    {antibodyData?.stability_data && (
                                                        <div className="rounded-xl border border-slate-700/50 bg-slate-800/50 p-6">
                                                            <h3 className="mb-4 flex items-center gap-2 text-sm font-semibold text-white">
                                                                <div className="h-2 w-2 rounded-full bg-accent-secondary"></div>
                                                                ThermoMPNN Stability Scan (ddG)
                                                            </h3>
                                                            <div className="flex h-[400px] w-full items-center justify-center rounded-lg border border-slate-800 bg-slate-900/50">
                                                                <StabilityHeatmap data={antibodyData.stability_data} width={800} height={380} />
                                                            </div>
                                                        </div>
                                                    )}
                                                </>
                                            )}
                                        </div>
                                    )}

                                    {/* DATA TABLE TAB */}
                                    {activeTab === 'table' && (
                                        <div className="p-4">
                                            {isLoading && <p role="status">Loading matching results…</p>}
                                            {/* Backbone / Family Toggle Bar */}
                                            {reviewBackboneRows.length > 0 && backboneFilterApplies && (
                                                <div className="mb-4 p-3 bg-slate-800/50 rounded-xl border border-slate-700/50">
                                                    <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
                                                        <div>
                                                            <div className="text-xs font-medium text-slate-200">
                                                                {isPostRFantibodyReview ? 'Backbone families' : 'Backbone'}
                                                            </div>
                                                            <div className="mt-2 flex flex-wrap gap-2 text-[11px]">
                                                                <span className={`rounded-full border px-2 py-1 ${selectedBackboneId == null ? 'border-blue-500/40 bg-blue-500/15 text-blue-100' : 'border-slate-700 bg-slate-900/70 text-slate-400'}`}>
                                                                    All {reviewBackboneTotal}
                                                                </span>
                                                            {selectedReviewBackbone && (
                                                                <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-1 text-emerald-100">
                                                                    ID {selectedReviewBackbone.id} | {selectedReviewBackbone.count} in current set
                                                                </span>
                                                            )}
                                                                {isPostRFantibodyReview && selectedReviewBackbone && (
                                                                    <span className="rounded-full border border-slate-700 bg-slate-900/70 px-2 py-1 text-slate-300">
                                                                        S {selectedReviewBackbone.filteredCount ?? selectedReviewBackbone.candidateCount ?? 0} | R {selectedReviewBackbone.rawCount ?? 0}
                                                                    </span>
                                                                )}
                                                            </div>
                                                            {selectedReviewBackbone && (
                                                                <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-300">
                                                                    <span>
                                                                        <span className="text-slate-500">Avg Any</span>{' '}
                                                                        {formatMetricRange(
                                                                            selectedReviewBackbone.avgTargetContacts,
                                                                            selectedReviewBackbone.minTargetContacts,
                                                                            selectedReviewBackbone.maxTargetContacts,
                                                                            1,
                                                                        )}
                                                                    </span>
                                                                    <span>
                                                                        <span className="text-slate-500">Avg Epi</span>{' '}
                                                                        {formatMetricRange(
                                                                            selectedReviewBackbone.avgEpitopeContacts,
                                                                            selectedReviewBackbone.minEpitopeContacts,
                                                                            selectedReviewBackbone.maxEpitopeContacts,
                                                                            1,
                                                                        )}
                                                                    </span>
                                                                    <span>
                                                                        <span className="text-slate-500">Avg Epi Dist</span>{' '}
                                                                        {formatMetricRange(
                                                                            selectedReviewBackbone.avgEpitopeDistance,
                                                                            selectedReviewBackbone.minEpitopeDistance,
                                                                            selectedReviewBackbone.maxEpitopeDistance,
                                                                            1,
                                                                            ' Å',
                                                                        )}
                                                                    </span>
                                                                </div>
                                                            )}
                                                        </div>
                                                        {isPostRFantibodyReview && (
                                                            <div className="text-[11px] text-slate-400">
                                                                Screened / raw counts come from the paused stage gate payload.
                                                            </div>
                                                        )}
                                                    </div>
                                                    <div className="mt-3 grid max-h-64 grid-cols-1 gap-2 overflow-y-auto pr-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5">
                                                        <button
                                                            onClick={() => setSelectedBackboneId(null)}
                                                            className={`rounded-xl border px-3 py-2 text-left transition-colors ${selectedBackboneId === null
                                                                ? 'border-blue-500/40 bg-blue-500/15 text-blue-100'
                                                                : 'border-slate-700 bg-slate-900/60 text-slate-300 hover:border-slate-600 hover:bg-slate-800/70'
                                                                }`}
                                                        >
                                                            <div className="flex items-center justify-between gap-2">
                                                                <span className="text-xs font-semibold uppercase tracking-wider">All</span>
                                                                <span className="rounded-full bg-slate-950/80 px-2 py-0.5 text-[10px] font-medium text-slate-300">
                                                                    {reviewBackboneTotal}
                                                                </span>
                                                            </div>
                                                            <div className="mt-1 text-[11px] text-slate-400">
                                                                Entire current review set
                                                            </div>
                                                        </button>
                                                        {reviewBackboneRows.map((row) => (
                                                            <button
                                                                key={row.id}
                                                                onClick={() => setSelectedBackboneId(row.id)}
                                                                className={`rounded-xl border px-3 py-3 text-left transition-colors ${selectedBackboneId === row.id
                                                                    ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-100 shadow-sm shadow-emerald-950/30'
                                                                    : 'border-slate-700 bg-slate-900/60 text-slate-300 hover:border-slate-600 hover:bg-slate-800/70'
                                                                    }`}
                                                                title={
                                                                    row.representative?.name
                                                                        ? `Representative: ${row.representative.name} | Avg Any: ${formatMetricRange(row.avgTargetContacts, row.minTargetContacts, row.maxTargetContacts, 1)} | Avg Epi: ${formatMetricRange(row.avgEpitopeContacts, row.minEpitopeContacts, row.maxEpitopeContacts, 1)}`
                                                                        : `Avg Any: ${formatMetricRange(row.avgTargetContacts, row.minTargetContacts, row.maxTargetContacts, 1)} | Avg Epi: ${formatMetricRange(row.avgEpitopeContacts, row.minEpitopeContacts, row.maxEpitopeContacts, 1)}`
                                                                }
                                                            >
                                                                <div className="flex items-start justify-between gap-3">
                                                                    <div>
                                                                        <div className="text-sm font-semibold text-slate-100">
                                                                            ID {row.id}
                                                                        </div>
                                                                        <div className="mt-1 text-[11px] text-slate-400">
                                                                            {row.count} in current set
                                                                        </div>
                                                                    </div>
                                                                    <span className="rounded-full bg-slate-950/80 px-2 py-0.5 text-[10px] font-medium text-slate-300">
                                                                        {row.count}
                                                                    </span>
                                                                </div>
                                                                {isPostRFantibodyReview && (
                                                                    <div className="mt-3 space-y-2">
                                                                        <div className="text-[10px] text-slate-400">
                                                                            S {row.filteredCount ?? row.candidateCount ?? 0}
                                                                            {row.rawCount != null ? ` | R ${row.rawCount}` : ''}
                                                                        </div>
                                                                        <div className="grid gap-1.5 text-[11px]">
                                                                            <div className="flex items-center justify-between gap-3">
                                                                                <span className="text-slate-500">Avg Any</span>
                                                                                <span className="font-mono text-emerald-200">
                                                                                    {formatMetricRange(row.avgTargetContacts, row.minTargetContacts, row.maxTargetContacts, 1)}
                                                                                </span>
                                                                            </div>
                                                                            <div className="flex items-center justify-between gap-3">
                                                                                <span className="text-slate-500">Avg Epi</span>
                                                                                <span className="font-mono text-cyan-200">
                                                                                    {formatMetricRange(row.avgEpitopeContacts, row.minEpitopeContacts, row.maxEpitopeContacts, 1)}
                                                                                </span>
                                                                            </div>
                                                                            <div className="flex items-center justify-between gap-3">
                                                                                <span className="text-slate-500">Avg Epi Dist</span>
                                                                                <span className="font-mono text-amber-200">
                                                                                    {formatMetricRange(row.avgEpitopeDistance, row.minEpitopeDistance, row.maxEpitopeDistance, 1, ' Å')}
                                                                                </span>
                                                                            </div>
                                                                        </div>
                                                                    </div>
                                                                )}
                                                                {!isPostRFantibodyReview && (
                                                                    <div className="mt-2 text-[10px] text-slate-500">
                                                                        pLDDT {row.avgPlddt ?? '—'}
                                                                        {row.avgH3 != null ? ` | H3 ${row.avgH3}` : ''}
                                                                    </div>
                                                                )}
                                                            </button>
                                                        ))}
                                                    </div>
                                                </div>
                                            )}

                                            {/* Quality Filters */}
                                            <div className="mb-4 p-3 bg-slate-800/50 rounded-xl border border-slate-700/50">
                                                {nativeResults && <>
                                                    {iterationMessage && <p role="status">{iterationMessage.text}</p>}
                                                    {designsError && <p role="status">Scalar read failed; any displayed rows are the previous successfully loaded page, not the requested page. Selected IDs and independent Structure/Charts remain available. Refresh to retry.</p>}
                                                    {showingPreviousPage && !designsError && <p role="status">Loading requested page; showing the previous page meanwhile.</p>}
                                                    {nativeReadChanged && <p role="status">Population or scalar evidence changed since the preceding read. These pages are not a snapshot; refresh or export in one read.</p>}
                                                    {nativeRetryFilters && <p role="status">Retrying the original live scope, not the saved subset.</p>}
                                                    {appliedSavedReviewFilterSet?.filter_state.native_snapshot?.partial && <p role="status">
                                                        Partial snapshot: only received identities are shown; {appliedSavedReviewFilterSet.filter_state.native_snapshot.unread_ids.length} unread and {appliedSavedReviewFilterSet.filter_state.native_snapshot.unresolved_ids.length} unresolved identities at save. Read identity: {appliedSavedReviewFilterSet.filter_state.native_snapshot.read_identity}.
                                                        {appliedSavedReviewFilterSet.filter_state.native_snapshot.transport_error && <> Page transport failed: {appliedSavedReviewFilterSet.filter_state.native_snapshot.transport_error}. The saved subset contains the last received page, not a complete matching read; counts and read identity above belong to that preceding read.</>}
                                                        <button onClick={() => {
                                                            const snapshot = appliedSavedReviewFilterSet.filter_state.native_snapshot!;
                                                            setNativeRetryFilters(snapshot.retry_filters); setNativeQuery(snapshot.retry_filters.native ?? {});
                                                            setAppliedSavedFilterSetId(null); setCurrentPage(1);
                                                            queryClient.invalidateQueries({queryKey: ['designs']});
                                                        }}>Retry original live scope</button>
                                                    </p>}
                                                    <NativeScalarControls query={nativeQuery!} result={nativeEnvelope} jobLabel={id => { const job = jobsById.get(id); return job ? predictionDataTable ? predictionJobLabel(job) : job.name : undefined; }} onChange={query => {setNativeQuery(query); setCurrentPage(1);}} />
                                                    <div className="mt-2 flex flex-wrap gap-2 text-xs">
                                                        <button onClick={selectVisibleDesigns}>Select visible</button>
                                                        <button onClick={selectAllFilteredDesigns}>Select all matching</button>
                                                        <input aria-label="Native Top N" className="w-16 bg-slate-900" value={topSelectionCount} onChange={e => setTopSelectionCount(e.target.value)} />
                                                        <button onClick={selectTopRankedDesigns}>Top N in chosen cohort</button>
                                                        <span>{selectedDesignIds.length} selected · {selectedDesignIds.filter(id => !nativeMatchingIds.has(id)).length} outside current matches</span>
                                                        <select aria-label="Scalar export scope" className="bg-slate-900" value={nativeExportScope} onChange={e => setNativeExportScope(e.target.value as typeof nativeExportScope)}>
                                                            <option value="matching">Matching scalar rows</option><option value="selected">Explicit selection (including off-page)</option><option value="population">All in job/model population</option>
                                                        </select>
                                                        <button onClick={() => nativeExportMutation.mutate('csv')}>Scalar CSV</button>
                                                        <button onClick={() => nativeExportMutation.mutate('json')}>Scalar JSON</button>
                                                        <button onClick={() => refetchDesigns()}>Refresh scalar read</button>
                                                        <input aria-label="Native dataset name" className="bg-slate-900" placeholder="Dataset name" value={savedFilterSetName} onChange={e => setSavedFilterSetName(e.target.value)} />
                                                        <button onClick={() => saveFilterSetMutation.mutate()}>Save matching dataset</button>
                                                        <select aria-label="Saved native dataset" className="bg-slate-900" value={appliedSavedFilterSetId ?? ''} onChange={e => {
                                                            const saved = savedReviewFilterSets.find(item => item.id === e.target.value);
                                                            if (saved) applySavedReviewFilterSet(saved); else {setAppliedSavedFilterSetId(null); setNativeRetryFilters(null); setCurrentPage(1);}
                                                        }}>
                                                            <option value="">Live population</option>
                                                            {savedReviewFilterSets.map(saved => <option key={saved.id} value={saved.id}>{saved.name}{saved.filter_state.native_snapshot?.partial ? ' (partial snapshot)' : ''}{saved.filter_state.native == null ? ' (legacy filters)' : ''}</option>)}
                                                        </select>
                                                    </div>
                                                </>}
                                                {!nativeResults && tableHasNativeConfidence && <p className="mb-3 text-xs text-[var(--text-secondary)]">Legacy saved filters use stored scores, not native confidence. {nativeResultsAvailable && <button onClick={() => {setNativeQuery({}); setCurrentPage(1);}}>Use native controls (clear legacy interpretation)</button>}</p>}
                                                <div className={nativeResults ? 'hidden' : 'flex items-center gap-4 flex-wrap'}>
                                                    <label className="flex items-center gap-2">
                                                        <span className="text-xs text-slate-500">Sort by</span>
                                                        <select
                                                            value={filterDraft.sortField}
                                                            onChange={(e) => {
                                                                const field = e.target.value;
                                                                setFilterDraft((current) => ({
                                                                    ...current,
                                                                    sortField: field,
                                                                    sortDir: getDefaultSortDirection(field),
                                                                }));
                                                            }}
                                                            className="rounded border border-slate-700 bg-slate-800 px-2 py-1 text-xs text-slate-200"
                                                        >
                                                            {availableSortOptions.map((option) => (
                                                                <option key={option.value} value={option.value}>{tableHasNativeConfidence && ['plddt_overall', 'ptm', 'iptm'].includes(option.value) ? `Legacy ${option.label}` : option.label}</option>
                                                            ))}
                                                        </select>
                                                    </label>
                                                    <button
                                                        type="button"
                                                        onClick={() => updateFilterDraft('sortDir', filterDraft.sortDir === 'asc' ? 'desc' : 'asc')}
                                                        className="rounded border border-slate-700 bg-slate-800 px-2 py-1 text-xs text-slate-300"
                                                    >
                                                        {filterDraft.sortDir === 'asc' ? 'Asc ↑' : 'Desc ↓'}
                                                    </button>
                                                    <div className="flex items-center gap-2">
                                                        <span className="text-xs text-slate-500">{isPostRFantibodyReview ? 'RF pLDDT ≥' : tableHasNativeConfidence ? 'Legacy pLDDT ≥' : 'pLDDT ≥'}</span>
                                                        <input
                                                            type="range"
                                                            min="0"
                                                            max="100"
                                                            value={filterDraft.plddtMin}
                                                            onChange={(e) => updateFilterDraft('plddtMin', Number(e.target.value))}
                                                            className="w-24 h-1 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-blue-500"
                                                        />
                                                        <span className="text-xs text-blue-400 font-mono w-8">{filterDraft.plddtMin}</span>
                                                    </div>
                                                    {tableReviewCapabilities.interface && (
                                                        <>
                                                    <div className="flex items-center gap-2">
                                                        <span className="text-xs text-slate-500">{tableHasNativeConfidence ? 'Legacy iPTM ≥' : 'iPTM ≥'}</span>
                                                        <input
                                                            type="range"
                                                            min="0"
                                                            max="1"
                                                            step="0.05"
                                                            value={filterDraft.iptmMin}
                                                            onChange={(e) => updateFilterDraft('iptmMin', Number(e.target.value))}
                                                            className="w-24 h-1 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-emerald-500"
                                                        />
                                                        <span className="text-xs text-emerald-400 font-mono w-8">{filterDraft.iptmMin.toFixed(2)}</span>
                                                    </div>
                                                    <div className="flex items-center gap-2">
                                                        <span className="text-xs text-slate-500">ipSAE ≥</span>
                                                        <input
                                                            type="range"
                                                            min="0"
                                                            max="1"
                                                            step="0.05"
                                                            value={filterDraft.ipsaeMin}
                                                            onChange={(e) => updateFilterDraft('ipsaeMin', Number(e.target.value))}
                                                            className="w-24 h-1 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-cyan-500"
                                                        />
                                                        <span className="text-xs text-cyan-400 font-mono w-8">{filterDraft.ipsaeMin.toFixed(2)}</span>
                                                    </div>
                                                    <div className="flex items-center gap-2">
                                                        <span className="text-xs text-slate-500">Contacts ≥</span>
                                                        <input
                                                            type="range"
                                                            min="0"
                                                            max="20"
                                                            value={filterDraft.contactsMin}
                                                            onChange={(e) => updateFilterDraft('contactsMin', Number(e.target.value))}
                                                            className="w-24 h-1 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-amber-500"
                                                        />
                                                        <span className="text-xs text-amber-400 font-mono w-8">{filterDraft.contactsMin}</span>
                                                    </div>
                                                    <div className="flex items-center gap-2">
                                                        <span className="text-xs text-slate-500">Any Tgt Cts ≥</span>
                                                        <input
                                                            type="range"
                                                            min="0"
                                                            max="80"
                                                            value={filterDraft.targetContactsMin}
                                                            onChange={(e) => updateFilterDraft('targetContactsMin', Number(e.target.value))}
                                                            className="w-24 h-1 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-lime-500"
                                                        />
                                                        <span className="text-xs text-lime-400 font-mono w-8">{filterDraft.targetContactsMin}</span>
                                                    </div>
                                                    <div className="flex items-center gap-2">
                                                        <span className="text-xs text-slate-500" title="Maximum nearest CA distance from the binder to the selected epitope residues">Epi Dist ≤</span>
                                                        <input
                                                            type="number"
                                                            min="0"
                                                            step="0.5"
                                                            value={filterDraft.epitopeMaxDist}
                                                            onChange={(e) => updateFilterDraft('epitopeMaxDist', e.target.value)}
                                                            onKeyDown={handleDraftFilterKeyDown}
                                                            placeholder="max (Å)"
                                                            className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                                                        />
                                                    </div>
                                                    <div className="flex items-center gap-2">
                                                        <span className="text-xs text-slate-500" title="Maximum nearest CA distance from the binder to unknown target residue">Any-Tgt Dist ≤</span>
                                                        <input
                                                            type="number"
                                                            min="0"
                                                            step="0.5"
                                                            value={filterDraft.targetMaxDist}
                                                            onChange={(e) => updateFilterDraft('targetMaxDist', e.target.value)}
                                                            onKeyDown={handleDraftFilterKeyDown}
                                                            placeholder="max (Å)"
                                                            className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                                                        />
                                                    </div>
                                                        </>
                                                    )}
                                                    {tableReviewCapabilities.antibody && (
                                                        <>
                                                    <div className="flex items-center gap-2">
                                                        <span className="text-xs text-slate-500">Size</span>
                                                        <input
                                                            type="number"
                                                            min="0"
                                                            step="1"
                                                            value={filterDraft.binderSizeMin}
                                                            onChange={(e) => updateFilterDraft('binderSizeMin', e.target.value)}
                                                            onKeyDown={handleDraftFilterKeyDown}
                                                            placeholder="min"
                                                            className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                                                        />
                                                        <span className="text-xs text-slate-500">–</span>
                                                        <input
                                                            type="number"
                                                            min="0"
                                                            step="1"
                                                            value={filterDraft.binderSizeMax}
                                                            onChange={(e) => updateFilterDraft('binderSizeMax', e.target.value)}
                                                            onKeyDown={handleDraftFilterKeyDown}
                                                            placeholder="max"
                                                            className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                                                        />
                                                    </div>
                                                    <div className="flex items-center gap-2">
                                                        <span className="text-xs text-slate-500">H1</span>
                                                        <input
                                                            type="number"
                                                            min="0"
                                                            step="1"
                                                            value={filterDraft.cdrH1Min}
                                                            onChange={(e) => updateFilterDraft('cdrH1Min', e.target.value)}
                                                            onKeyDown={handleDraftFilterKeyDown}
                                                            placeholder="min"
                                                            className="w-14 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                                                        />
                                                        <span className="text-xs text-slate-500">–</span>
                                                        <input
                                                            type="number"
                                                            min="0"
                                                            step="1"
                                                            value={filterDraft.cdrH1Max}
                                                            onChange={(e) => updateFilterDraft('cdrH1Max', e.target.value)}
                                                            onKeyDown={handleDraftFilterKeyDown}
                                                            placeholder="max"
                                                            className="w-14 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                                                        />
                                                    </div>
                                                    <div className="flex items-center gap-2">
                                                        <span className="text-xs text-slate-500">H2</span>
                                                        <input
                                                            type="number"
                                                            min="0"
                                                            step="1"
                                                            value={filterDraft.cdrH2Min}
                                                            onChange={(e) => updateFilterDraft('cdrH2Min', e.target.value)}
                                                            onKeyDown={handleDraftFilterKeyDown}
                                                            placeholder="min"
                                                            className="w-14 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                                                        />
                                                        <span className="text-xs text-slate-500">–</span>
                                                        <input
                                                            type="number"
                                                            min="0"
                                                            step="1"
                                                            value={filterDraft.cdrH2Max}
                                                            onChange={(e) => updateFilterDraft('cdrH2Max', e.target.value)}
                                                            onKeyDown={handleDraftFilterKeyDown}
                                                            placeholder="max"
                                                            className="w-14 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                                                        />
                                                    </div>
                                                    <div className="flex items-center gap-2">
                                                        <span className="text-xs text-slate-500">H3</span>
                                                        <input
                                                            type="number"
                                                            min="0"
                                                            step="1"
                                                            value={filterDraft.cdrH3Min}
                                                            onChange={(e) => updateFilterDraft('cdrH3Min', e.target.value)}
                                                            onKeyDown={handleDraftFilterKeyDown}
                                                            placeholder="min"
                                                            className="w-14 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                                                        />
                                                        <span className="text-xs text-slate-500">–</span>
                                                        <input
                                                            type="number"
                                                            min="0"
                                                            step="1"
                                                            value={filterDraft.cdrH3Max}
                                                            onChange={(e) => updateFilterDraft('cdrH3Max', e.target.value)}
                                                            onKeyDown={handleDraftFilterKeyDown}
                                                            placeholder="max"
                                                            className="w-14 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                                                        />
                                                    </div>
                                                        </>
                                                    )}
                                                    <div className="flex items-center gap-2">
                                                        <span className="text-xs text-slate-500">RoG</span>
                                                        <input
                                                            type="number"
                                                            min="0"
                                                            step="0.1"
                                                            value={filterDraft.rogMin}
                                                            onChange={(e) => updateFilterDraft('rogMin', e.target.value)}
                                                            onKeyDown={handleDraftFilterKeyDown}
                                                            placeholder="min"
                                                            className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                                                        />
                                                        <span className="text-xs text-slate-500">–</span>
                                                        <input
                                                            type="number"
                                                            min="0"
                                                            step="0.1"
                                                            value={filterDraft.rogMax}
                                                            onChange={(e) => updateFilterDraft('rogMax', e.target.value)}
                                                            onKeyDown={handleDraftFilterKeyDown}
                                                            placeholder="max"
                                                            className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                                                        />
                                                    </div>
                                                    <div className="flex items-center gap-2">
                                                        <span className="text-xs text-slate-500">RFD RoG</span>
                                                        <input
                                                            type="number"
                                                            min="0"
                                                            step="0.1"
                                                            value={filterDraft.rfdRogMin}
                                                            onChange={(e) => updateFilterDraft('rfdRogMin', e.target.value)}
                                                            onKeyDown={handleDraftFilterKeyDown}
                                                            placeholder="min"
                                                            className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                                                        />
                                                        <span className="text-xs text-slate-500">–</span>
                                                        <input
                                                            type="number"
                                                            min="0"
                                                            step="0.1"
                                                            value={filterDraft.rfdRogMax}
                                                            onChange={(e) => updateFilterDraft('rfdRogMax', e.target.value)}
                                                            onKeyDown={handleDraftFilterKeyDown}
                                                            placeholder="max"
                                                            className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                                                        />
                                                    </div>
                                                    <button
                                                        type="button"
                                                        onClick={applyDraftFilters}
                                                        disabled={!filterDraftDirty}
                                                        className={`rounded border px-2 py-1 text-xs transition-colors ${filterDraftDirty ? 'border-blue-500/50 bg-blue-500/10 text-blue-200 hover:bg-blue-500/20' : 'border-slate-700 bg-slate-800 text-slate-500'}`}
                                                    >
                                                        Apply Filters
                                                    </button>
                                                    <button
                                                        type="button"
                                                        onClick={clearRfaFilters}
                                                        className="rounded border border-slate-700 bg-slate-800 px-2 py-1 text-xs text-slate-300"
                                                    >
                                                        Clear Filters
                                                    </button>
                                                    <span className="text-xs text-slate-500 ml-auto">
                                                        Page {currentPage} • Showing {tableDesigns.length} of {totalDesigns.toLocaleString()} designs
                                                    </span>
                                                </div>
                                                <div className="mt-2 text-[11px] text-slate-500">
                                                    {selectedDesignSource === 'rfantibody'
                                                        ? `RF lens: ${rfMetricLabels.short}. Toggle loop/whole-antibody in review.`
                                                        : predictionDataTable ? 'Native confidence scores; original identities remain in row details.' : 'Any-Target uses whole target; Epitope uses selected residues.'}
                                                </div>
                                            </div>
                                            {/* Text Filter + Annotate CDRs */}
                                            <div className="mb-4 flex items-center gap-4">
                                                <input
                                                    type="text"
                                                    placeholder="Filter by name..."
                                                    value={filterText}
                                                    onChange={e => setFilterText(e.target.value)}
                                                    className="bg-slate-800 border border-slate-700 rounded-lg px-4 py-2 text-sm w-64"
                                                />
                                                <span className="text-xs text-slate-500">
                                                    Check rows to build a launch set. The header checkbox now selects all visible rows, and row clicks still open the structure view.
                                                </span>
                                            </div>
                                            <div className={nativeResults ? 'hidden' : 'mb-4 flex flex-wrap items-center gap-2'}>
                                                {OUTPUT_SOURCE_BUTTON_LABELS.filter(([value]) => (
                                                    (value !== 'rfantibody' || tableReviewCapabilities.antibody)
                                                    && (value !== 'ppiflow' || showPpiflowColumns)
                                                )).map(([value, label]) => (
                                                    <button
                                                        key={value}
                                                        type="button"
                                                        onClick={() => {
                                                            manualOutputSourceSelectionRef.current = true;
                                                            outputSourceSelectionJobRef.current = selectedJobId || null;
                                                            setOutputSourceFilter(value);
                                                            setCurrentPage(1);
                                                        }}
                                                        className={`rounded-lg border px-3 py-1.5 text-xs transition-colors ${outputSourceFilter === value
                                                            ? 'border-cyan-500/40 bg-cyan-500/10 text-cyan-200'
                                                            : 'border-slate-700 bg-slate-800 text-slate-300 hover:border-slate-600'
                                                            }`}
                                                    >
                                                        {label}
                                                    </button>
                                                ))}
                                                <span className="mx-1 h-5 w-px bg-slate-700" aria-hidden="true" />
                                                {RESULT_SET_BUTTON_LABELS.filter(([value]) => (
                                                    (value !== 'rfantibody_backbones' || tableReviewCapabilities.antibody)
                                                    && (value !== 'ppiflow_candidates' || showPpiflowColumns)
                                                    && (value !== 'sequence_designs' || tableReviewCapabilities.sequenceDesign)
                                                )).map(([value, label]) => {
                                                    const count = value === 'all' ? orderedDesigns.length : (resultSetCounts.get(value) || 0);
                                                    const disabled = value !== 'all' && count === 0;
                                                    return (
                                                        <button
                                                            key={value}
                                                            type="button"
                                                            onClick={() => {
                                                                if (disabled) return;
                                                                setResultSetFilter(value);
                                                                setCurrentPage(1);
                                                            }}
                                                            disabled={disabled}
                                                            className={`rounded-lg border px-3 py-1.5 text-xs transition-colors ${resultSetFilter === value
                                                                ? 'border-fuchsia-500/40 bg-fuchsia-500/10 text-fuchsia-200'
                                                                : 'border-slate-700 bg-slate-800 text-slate-300 hover:border-slate-600 disabled:cursor-not-allowed disabled:opacity-40'
                                                                }`}
                                                            title={`${label} (${count.toLocaleString()})`}
                                                        >
                                                            {label}
                                                            {value !== 'all' ? ` · ${count.toLocaleString()}` : ''}
                                                        </button>
                                                    );
                                                })}
                                                <span className="text-xs text-slate-500">
                                                    {pageSize === 0
                                                        ? `${tableDesigns.length} rows in current output set`
                                                        : `${tableDesigns.length} rows loaded in current output set • ${totalDesigns.toLocaleString()} total after filters`}
                                                </span>
                                                {tableReviewCapabilities.antibody && (
                                                    <span className="flex items-center gap-1.5 ml-auto">
                                                    <button
                                                        type="button"
                                                        onClick={() => exportFasta('binder')}
                                                        disabled={!selectedJobId}
                                                        className="flex items-center gap-1 rounded border border-teal-500/40 bg-teal-500/10 px-2 py-1 text-[11px] text-teal-200 transition-colors hover:border-teal-400 hover:bg-teal-500/20 disabled:opacity-40 disabled:cursor-not-allowed"
                                                        title="Export full binder sequences for all designs in this job as FASTA"
                                                    >
                                                        <svg className="w-3 h-3" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" /></svg>
                                                        Binder FASTA
                                                    </button>
                                                    <button
                                                        type="button"
                                                        onClick={() => exportFasta('cdr')}
                                                        disabled={!selectedJobId}
                                                        className="flex items-center gap-1 rounded border border-teal-500/40 bg-teal-500/10 px-2 py-1 text-[11px] text-teal-200 transition-colors hover:border-teal-400 hover:bg-teal-500/20 disabled:opacity-40 disabled:cursor-not-allowed"
                                                        title="Export CDR loop sequences for all designs in this job as FASTA"
                                                    >
                                                        <svg className="w-3 h-3" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" /></svg>
                                                        CDR FASTA
                                                    </button>
                                                    </span>
                                                )}
                                            </div>
                                            {/* Table */}
                                            <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-700/50 bg-slate-900/40 px-3 py-2 text-[11px] text-slate-400">
                                                <span>{predictionDataTable ? 'Only retained native scalar scores are shown. A missing scalar PAE does not mean the PAE matrix is missing; inspect Charts for the matrix.' : 'Drag inside the table to pan horizontally or vertically. Scrollbars still work.'}</span>
                                                <span>{pageSize === 0 ? 'Windowed table view enabled' : 'Use page size + drag-to-pan for dense scans'}</span>
                                            </div>
                                            <div
                                                ref={tableScrollViewportRef}
                                                onPointerDown={beginTablePan}
                                                onPointerMove={moveTablePan}
                                                onPointerUp={endTablePan}
                                                onPointerCancel={endTablePan}
                                                className="w-full max-h-[70vh] overflow-auto rounded-xl border border-slate-700/60 bg-slate-950/30 pb-2 cursor-grab active:cursor-grabbing select-none [scrollbar-width:thin] [&_table]:text-[11px] [&_table]:leading-tight [&_thead_th]:sticky [&_thead_th]:top-0 [&_thead_th]:z-10 [&_thead_th]:bg-slate-950/95 [&_thead_th]:backdrop-blur [&_th]:px-2 [&_th]:py-1.5 [&_th]:text-[10px] [&_th]:uppercase [&_th]:tracking-[0.04em] [&_td]:px-2 [&_td]:py-1.5"
                                            >
                                                <table className={predictionDataTable ? "w-full" : "w-full min-w-[2700px]"}>
                                                    <thead>
                                                        <tr className="border-b border-slate-700">
                                                            {[
                                                                {
                                                                    key: 'selected', label: (
                                                <input
                                                                            type="checkbox"
                                                                            ref={visibleSelectionRef}
                                                                            checked={allVisibleSelected}
                                                                            onChange={(e) => toggleVisibleSelection(e.target.checked)}
                                                                            className="h-4 w-4 rounded border-slate-600 bg-slate-900 text-cyan-500"
                                                                            aria-label={allVisibleSelected ? 'Clear all visible rows' : 'Select all visible rows'}
                                                                            title={allVisibleSelected ? 'Clear all visible rows' : someVisibleSelected ? `Add remaining visible rows (${visibleDesignIds.length.toLocaleString()} total)` : `Select all visible rows (${visibleDesignIds.length.toLocaleString()})`}
                                                                        />
                                                                    )
                                                                },
                                                                { key: 'name', label: 'Output' },
                                                                ...(predictionDataTable ? predictionColumns : [
                                                                ...(tableReviewCapabilities.antibody ? [
                                                                    { key: 'binding_tier', label: isPostRFantibodyReview ? 'Screen' : 'Binding' },
                                                                    { key: 'binder_length', label: 'Size' },
                                                                    { key: 'cdr_h1_length', label: 'CDR-H1' },
                                                                    { key: 'cdr_h2_length', label: 'CDR-H2' },
                                                                    { key: 'cdr_h3_length', label: 'CDR-H3' },
                                                                    { key: 'epitope_contact_count', label: isPostRFantibodyReview ? 'CDR Epi Cts' : 'Epi Cts' },
                                                                    { key: 'target_contact_count', label: isPostRFantibodyReview ? 'CDR Tgt Cts' : 'Any Tgt Cts' },
                                                                    { key: 'epitope_min_distance', label: isPostRFantibodyReview ? 'CDR Epi Dist' : 'Epi Dist' },
                                                                    { key: 'target_min_distance', label: isPostRFantibodyReview ? 'CDR-Tgt Dist' : 'Any-Tgt Dist' },
                                                                    { key: 'epitope_centroid_distance', label: isPostRFantibodyReview ? 'CDR Epi Cent' : 'Epi Cent' },
                                                                    { key: 'target_centroid_distance', label: isPostRFantibodyReview ? 'CDR Tgt Cent' : 'Any-Tgt Cent' },
                                                                    { key: 'affinity_score', label: 'Affinity' },
                                                                    { key: 'binder_probability', label: 'Binder %' },
                                                                ] : []),
                                                                ...(tableReviewCapabilities.sequenceDesign ? [
                                                                    { key: 'fampnn_psce', label: 'pSCE' },
                                                                ] : []),
                                                                ...(tableReviewCapabilities.interface ? [
                                                                    { key: 'ipsae', label: 'ipSAE' },
                                                                ] : []),
                                                                { key: 'plddt_overall', label: isPostRFantibodyReview ? 'RF pLDDT Glob' : 'pLDDT' },
                                                                ...(isPostRFantibodyReview ? [
                                                                    { key: 'rfa_plddt_selected', label: 'RF pLDDT Sel' },
                                                                ] : []),
                                                                ...(showBinderTargetConfidence && tableReviewCapabilities.antibody ? [
                                                                    { key: 'plddt_binder', label: 'pLDDT Binder' },
                                                                    { key: 'plddt_target', label: 'pLDDT Target' },
                                                                ] : []),
                                                                { key: 'pae_overall', label: 'PAE' },
                                                                { key: 'ptm', label: 'pTM' },
                                                                ...(tableReviewCapabilities.interface ? [
                                                                    { key: 'pae_interaction', label: 'iPAE' },
                                                                    { key: 'iptm', label: 'iPTM' },
                                                                    { key: 'ligand_iptm', label: 'Lig iPTM' },
                                                                    { key: 'rmsd_binder', label: 'Val RMSD Bd' },
                                                                    { key: 'rmsd_target', label: 'Val RMSD Tgt' },
                                                                ] : []),
                                                                { key: 'conf_score', label: 'Conf' },
                                                                { key: 'rmsd_overall', label: 'Val RMSD All' },
                                                                ...(tableReviewCapabilities.antibody ? [
                                                                    { key: 'screening_reason', label: 'RFA Screen' },
                                                                ] : []),
                                                                { key: 'frustration_high_count', label: 'Frust High' },
                                                                { key: 'frustration_pct_high', label: '% High Frust' },
                                                                { key: 'has_clash', label: 'Clash' },
                                                                ...(showPpiflowColumns ? [
                                                                    { key: 'maturation_selected_delta_interface', label: 'ΔIface Sel' },
                                                                    { key: 'maturation_delta_interface', label: 'ΔIface Glob' },
                                                                    { key: 'maturation_selected_rmsd', label: 'RMSD Sel' },
                                                                    { key: 'maturation_rmsd', label: 'RMSD Glob' },
                                                                ] : []),
                                                                ...(showPpiflowColumns ? [
                                                                    { key: 'ppiflow_source_name', label: 'PPI Src' },
                                                                    { key: 'ppiflow_sample_index', label: 'Sample' },
                                                                    { key: 'ppiflow_objective_score', label: 'Obj' },
                                                                    { key: 'ppiflow_primary_loop', label: 'Loop' },
                                                                    { key: 'ppiflow_primary_loop_rmsd', label: 'Loop RMSD' },
                                                                    { key: 'ppiflow_primary_loop_target_contact_delta', label: 'ΔTgt Cts' },
                                                                    { key: 'ppiflow_primary_loop_target_distance_delta', label: 'ΔTgt Dist' },
                                                                    { key: 'ppiflow_primary_loop_epitope_contact_delta', label: 'ΔEpi Cts' },
                                                                    { key: 'ppiflow_primary_loop_epitope_distance_delta', label: 'ΔEpi Dist' },
                                                                    { key: 'maturation_selected_interface_score', label: 'Iface Sel' },
                                                                    { key: 'maturation_interface_score', label: 'Iface Glob' },
                                                                    { key: 'ppiflow_seq_identity', label: 'Seq ID' },
                                                                    { key: 'ppiflow_anchor_count', label: 'Anchors' },
                                                                    { key: 'ppiflow_clash_count', label: 'CA Clash' },
                                                                ] : []),
                                                                { key: 'rog', label: 'RoG' },
                                                                { key: 'rfd_rog', label: 'RFD RoG' },
                                                                ...(tableReviewCapabilities.antibody ? [
                                                                    { key: 'fr2_contacts', label: 'FR2' },
                                                                ] : []),
                                                                { key: 'is_favorite', label: '★' },
                                                                ]),
                                                            ].map(col => {
                                                                const sortable = isTableColumnSortable(
                                                                    col.key,
                                                                    'sortable' in col && typeof col.sortable === 'boolean' ? col.sortable : undefined,
                                                                );
                                                                return (
                                                                    <th
                                                                        key={col.key}
                                                                        data-table-interactive="true"
                                                                        onClick={sortable ? () => handleSort(col.key) : undefined}
                                                                        className={`px-3 py-2 text-left font-medium text-slate-400 ${sortable ? 'cursor-pointer hover:text-white' : ''}`}
                                                                    >
                                                                        {col.label}
                                                                        {sortable && displayedSortField === col.key && (
                                                                            <span className="ml-1">{displayedSortDir === 'asc' ? '▲' : '▼'}</span>
                                                                        )}
                                                                    </th>
                                                                );
                                                            })}
                                                        </tr>
                                                    </thead>
                                                    <tbody>
                                                        {tableDesigns.map(d => {
                                                            const rowPpiflowScore = getPpiflowScoreRecord(d);
                                                            const rowPpiflowAnchors = getPpiflowAnchorRecord(d);
                                                            return (
                                                            <tr
                                                                key={d.id}
                                                                className={`border-b border-slate-800 cursor-pointer hover:bg-slate-800/30 ${selectedDesignSet.has(d.id) || selectedDesignId === d.id ? 'bg-cyan-500/5' : ''
                                                                    }`}
                                                                onClick={() => {
                                                                    if (shouldSuppressTableClick()) return;
                                                                    selectDesign(d.id);
                                                                    setActiveTab('structure');
                                                                }}
                                                            >
                                                                <td className="px-3 py-2">
                                                                    <input
                                                                        type="checkbox"
                                                                        checked={selectedDesignSet.has(d.id)}
                                                                        onChange={(e) => toggleDesignSelection(d.id, e.target.checked)}
                                                                        onClick={(e) => e.stopPropagation()}
                                                                        className="h-4 w-4 rounded border-slate-600 bg-slate-900 text-cyan-500"
                                                                    />
                                                                </td>
                                                                <td className="px-3 py-2 max-w-[260px]">
                                                                    <div className="flex items-center gap-2">
                                                                        <span className={`px-2 py-0.5 text-[10px] font-semibold rounded border ${getOutputSourceBadgeClass(inferDesignOutputSource(d as UntypedApiValue))}`}>
                                                                            {getOutputSourceLabel(d as UntypedApiValue)}
                                                                        </span>
                                                                        {d.frustration_high_count != null && (
                                                                            <span className="px-2 py-0.5 text-[10px] font-semibold rounded border border-amber-500/40 bg-amber-500/10 text-amber-200">
                                                                                Frustra
                                                                            </span>
                                                                        )}
                                                                        <span className="font-medium truncate">{predictionDataTable ? predictionDisplayLabel(d, tableDesigns.indexOf(d)) : getFriendlyDesignName(d as UntypedApiValue)}</span>
                                                                    </div>
                                                                    {predictionDataTable ? <details className="mt-1 text-[11px] text-slate-500"><summary className="cursor-pointer">Original identity</summary><span className="break-all">{d.name}</span></details> : <div className="mt-1 truncate text-[11px] text-slate-500" title={d.name}>{d.name}</div>}
                                                                </td>

                                                                {predictionDataTable ? predictionColumns.map(col => <Fragment key={col.key}>{scalarCell(nativeTableScalars(d), [col.key])}</Fragment>) : <>
                                                                {tableReviewCapabilities.antibody && (
                                                                    <>
                                                                {/* Binding Quality Tier */}
                                                                <td className="px-3 py-2">
                                                                    {(() => {
                                                                        if (isPostRFantibodyReview) {
                                                                            const screenStatus = getRfScreenStatus(d);
                                                                            return (
                                                                                <span
                                                                                    className={`px-2 py-0.5 text-xs font-bold rounded border ${screenStatus.bgColor} ${screenStatus.color}`}
                                                                                    title={screenStatus.tooltip}
                                                                                >
                                                                                    {screenStatus.label}
                                                                                </span>
                                                                            );
                                                                        }
                                                                        const tier = getBindingTier(d);
                                                                        const bonusNote = tier.metric.contactBonus > 0
                                                                            ? `, Bonus: +${tier.metric.contactBonus.toFixed(2)}`
                                                                            : '';
                                                                        return (
                                                                            <span
                                                                                className={`px-2 py-0.5 text-xs font-bold rounded border ${tier.bgColor} ${tier.color}`}
                                                                                title={`${tier.label} binding (${tier.metric.label}: ${tier.metric.rawValue?.toFixed(2) ?? '—'}, Score: ${tier.metric.scoreValue?.toFixed(2) ?? '—'}, Contacts: ${d.epitope_contact_count ?? '—'}${bonusNote})`}
                                                                            >
                                                                                {tier.tier}
                                                                            </span>
                                                                        );
                                                                    })()}
                                                                </td>

                                                                {/* Binder Size (AA count) */}
                                                                <td className="px-3 py-2 font-mono text-slate-400">
                                                                    {(d as UntypedApiValue).binder_length ?? '—'}
                                                                </td>

                                                                {/* CDR-H1 Length */}
                                                                <td className="px-3 py-2 font-mono text-violet-400">
                                                                    {(d as UntypedApiValue).cdr_h1_length ?? '—'}
                                                                </td>

                                                                {/* CDR-H2 Length */}
                                                                <td className="px-3 py-2 font-mono text-violet-400">
                                                                    {(d as UntypedApiValue).cdr_h2_length ?? '—'}
                                                                </td>

                                                                {/* CDR-H3 Length */}
                                                                <td className="px-3 py-2 font-mono text-violet-400">
                                                                    {(d as UntypedApiValue).cdr_h3_length ?? '—'}
                                                                </td>

                                                                {/* Epitope Contact Count */}
                                                                <td className={`px-3 py-2 font-mono ${(d.epitope_contact_count ?? 0) >= 5 ? 'text-emerald-400' :
                                                                    (d.epitope_contact_count ?? 0) > 0 ? 'text-amber-400' : 'text-slate-500'}`}>
                                                                    {d.epitope_contact_count ?? '—'}
                                                                </td>

                                                                {/* Target Contact Count */}
                                                                <td className={`px-3 py-2 font-mono ${((d as UntypedApiValue).target_contact_count ?? 0) >= 5 ? 'text-emerald-400' :
                                                                    ((d as UntypedApiValue).target_contact_count ?? 0) > 0 ? 'text-amber-400' : 'text-slate-500'}`}>
                                                                    {(d as UntypedApiValue).target_contact_count ?? '—'}
                                                                </td>

                                                                {/* Epitope Min Distance */}
                                                                <td className={`px-3 py-2 font-mono ${d.epitope_min_distance != null && d.epitope_min_distance <= 4 ? 'text-emerald-400' :
                                                                    d.epitope_min_distance != null && d.epitope_min_distance <= 8 ? 'text-amber-400' : 'text-slate-500'}`}>
                                                                    {formatMetric(d.epitope_min_distance, 1)}
                                                                </td>
                                                                <td className={`px-3 py-2 font-mono ${d.target_min_distance != null && d.target_min_distance <= 4 ? 'text-emerald-400' :
                                                                    d.target_min_distance != null && d.target_min_distance <= 8 ? 'text-amber-400' : 'text-slate-500'}`}>
                                                                    {formatMetric(d.target_min_distance, 1)}
                                                                </td>
                                                                <td className={`px-3 py-2 font-mono ${d.epitope_centroid_distance != null && d.epitope_centroid_distance <= 6 ? 'text-emerald-400' :
                                                                    d.epitope_centroid_distance != null && d.epitope_centroid_distance <= 10 ? 'text-amber-400' : 'text-slate-500'}`}>
                                                                    {formatMetric(d.epitope_centroid_distance, 1)}
                                                                </td>
                                                                <td className={`px-3 py-2 font-mono ${d.target_centroid_distance != null && d.target_centroid_distance <= 6 ? 'text-emerald-400' :
                                                                    d.target_centroid_distance != null && d.target_centroid_distance <= 10 ? 'text-amber-400' : 'text-slate-500'}`}>
                                                                    {formatMetric(d.target_centroid_distance, 1)}
                                                                </td>

                                                                {/* Affinity */}
                                                                <td className={`px-3 py-2 font-mono ${d.affinity_score != null && d.affinity_score > 6 ? 'text-emerald-400' :
                                                                    d.affinity_score != null && d.affinity_score > 4 ? 'text-white' : 'text-slate-500'}`}>
                                                                    {formatMetric(d.affinity_score, 2)}
                                                                </td>

                                                                {/* Binder Prob */}
                                                                <td className={`px-3 py-2 font-mono ${d.binder_probability != null && d.binder_probability > 0.8 ? 'text-emerald-400' :
                                                                    d.binder_probability != null && d.binder_probability > 0.5 ? 'text-amber-400' : 'text-slate-500'}`}>
                                                                    {d.binder_probability ? (d.binder_probability * 100).toFixed(0) + '%' : '—'}
                                                                </td>
                                                                    </>
                                                                )}

                                                                {tableReviewCapabilities.sequenceDesign && (
                                                                    <td className={`px-3 py-2 font-mono ${getMetricColor('fampnn_psce', d.fampnn_psce)}`}>
                                                                        {formatMetric(d.fampnn_psce, 2)}
                                                                    </td>
                                                                )}
                                                                {tableReviewCapabilities.interface && (
                                                                    <td className={`px-3 py-2 font-mono ${getMetricColor('ipsae', d.ipsae)}`}>
                                                                        {formatMetric(d.ipsae, 2)}
                                                                    </td>
                                                                )}
                                                                {(nativeResults || canonicalScalars(d)) ? scalarCell(nativeTableScalars(d), ['complex_plddt', 'plddt', 'plddt_mean', 'plddt_overall']) : <td className={`px-3 py-2 font-mono ${getMetricColor('plddt_overall', d.plddt_overall)}`}>
                                                                    {formatMetric(d.plddt_overall, 1)}
                                                                </td>}
                                                                {isPostRFantibodyReview && (
                                                                    <td className={`px-3 py-2 font-mono ${getMetricColor('plddt_overall', d.rfa_plddt_selected ?? null)}`}>
                                                                        {formatMetric(d.rfa_plddt_selected, 1)}
                                                                    </td>
                                                                )}
                                                                {showBinderTargetConfidence && tableReviewCapabilities.antibody && (
                                                                    <>
                                                                        <td className={`px-3 py-2 font-mono ${getMetricColor('plddt_binder', d.plddt_binder)}`}>
                                                                            {formatMetric(d.plddt_binder, 1)}
                                                                        </td>
                                                                        <td className={`px-3 py-2 font-mono ${getMetricColor('plddt_target', d.plddt_target)}`}>
                                                                            {formatMetric(d.plddt_target, 1)}
                                                                        </td>
                                                                    </>
                                                                )}
                                                                <td className={`px-3 py-2 font-mono ${getMetricColor('pae_overall', d.pae_overall)}`}>
                                                                    {formatMetric(d.pae_overall, 1)}
                                                                </td>
                                                                {(nativeResults || canonicalScalars(d)) ? scalarCell(nativeTableScalars(d), ['ptm']) : <td className={`px-3 py-2 font-mono ${getMetricColor('ptm', d.ptm)}`}>
                                                                    {formatMetric(d.ptm, 2)}
                                                                </td>}
                                                                {tableReviewCapabilities.interface && (
                                                                    <>
                                                                        <td className={`px-3 py-2 font-mono ${getMetricColor('pae_interaction', d.pae_interaction)}`}>
                                                                            {formatMetric(d.pae_interaction, 1)}
                                                                        </td>
                                                                        {(nativeResults || canonicalScalars(d)) ? scalarCell(nativeTableScalars(d), ['iptm']) : <td className={`px-3 py-2 font-mono ${d.iptm != null && d.iptm > 0.7 ? 'text-emerald-400' : d.iptm != null && d.iptm > 0.5 ? 'text-blue-400' : 'text-slate-500'}`}>
                                                                            {formatMetric(d.iptm, 2)}
                                                                        </td>}
                                                                        <td className={`px-3 py-2 font-mono ${d.ligand_iptm != null && d.ligand_iptm > 0.8 ? 'text-emerald-400' : 'text-slate-500'}`}>
                                                                            {formatMetric(d.ligand_iptm, 2)}
                                                                        </td>
                                                                        <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.rmsd_binder, 2)}</td>
                                                                        <td className="px-3 py-2 font-mono text-slate-300">{formatMetric((d as UntypedApiValue).rmsd_target, 2)}</td>
                                                                    </>
                                                                )}
                                                                <td className={`px-3 py-2 font-mono ${getMetricColor('conf_score', d.conf_score)}`}>
                                                                    {formatMetric(d.conf_score, 2)}
                                                                </td>
                                                                <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.rmsd_overall, 2)}</td>
                                                                {tableReviewCapabilities.antibody && (
                                                                    <td className="px-3 py-2 max-w-[180px] truncate text-xs text-slate-400" title={(d as UntypedApiValue).screening_reason ?? ''}>
                                                                        {(d as UntypedApiValue).screening_reason ?? '—'}
                                                                    </td>
                                                                )}
                                                                <td className={`px-3 py-2 font-mono ${d.frustration_high_count != null
                                                                    ? d.frustration_high_count > 5
                                                                        ? 'text-red-400'
                                                                        : 'text-emerald-400'
                                                                    : 'text-slate-500'
                                                                    }`}>
                                                                    {d.frustration_high_count ?? '—'}
                                                                </td>
                                                                <td className={`px-3 py-2 font-mono ${d.frustration_pct_high != null
                                                                    ? d.frustration_pct_high > 10
                                                                        ? 'text-orange-400'
                                                                        : 'text-emerald-400'
                                                                    : 'text-slate-500'
                                                                    }`}>
                                                                    {d.frustration_pct_high != null ? `${d.frustration_pct_high.toFixed(1)}%` : '—'}
                                                                </td>
                                                                <td className={`px-3 py-2 font-mono ${d.has_clash ? 'text-red-400' : d.has_clash === false ? 'text-green-400' : 'text-slate-500'}`}>
                                                                    {d.has_clash == null ? '—' : d.has_clash ? '✗' : '✓'}
                                                                </td>
                                                                {showPpiflowColumns && (
                                                                    <>
                                                                        <td className={`px-3 py-2 font-mono ${d.maturation_selected_delta_interface != null && d.maturation_selected_delta_interface < 0 ? 'text-emerald-400' :
                                                                            d.maturation_selected_delta_interface != null && d.maturation_selected_delta_interface > 0 ? 'text-red-400' : 'text-slate-500'}`}
                                                                            title={d.maturation_selected_delta_interface != null ? `Selected ΔInterface: ${d.maturation_selected_delta_interface.toFixed(1)} REU` : '—'}>
                                                                            {formatMetric(d.maturation_selected_delta_interface ?? rowPpiflowScore?.selected_delta_interface_score, 1)}
                                                                        </td>
                                                                        <td className={`px-3 py-2 font-mono ${d.maturation_delta_interface != null && d.maturation_delta_interface < 0 ? 'text-emerald-400' :
                                                                            d.maturation_delta_interface != null && d.maturation_delta_interface > 0 ? 'text-red-400' : 'text-slate-500'}`}
                                                                            title={d.maturation_delta_interface != null ? `Global ΔInterface: ${d.maturation_delta_interface.toFixed(1)} REU` : '—'}>
                                                                            {formatMetric(d.maturation_delta_interface, 1)}
                                                                        </td>
                                                                        <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.maturation_selected_rmsd ?? rowPpiflowScore?.selected_rmsd_backbone, 2)}</td>
                                                                        <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.maturation_rmsd, 2)}</td>
                                                                    </>
                                                                )}
                                                                {showPpiflowColumns && (
                                                                    <>
                                                                        <td className="px-3 py-2 max-w-[200px] truncate text-xs text-slate-300" title={getPpiflowSourceName(d as UntypedApiValue) ?? ''}>
                                                                            {getPpiflowSourceName(d as UntypedApiValue) ?? '—'}
                                                                        </td>
                                                                        <td className="px-3 py-2 font-mono text-slate-300">{getPpiflowSampleIndex(d as UntypedApiValue) ?? '—'}</td>
                                                                        <td className={`px-3 py-2 font-mono ${(d.ppiflow_objective_score ?? rowPpiflowScore?.objective_score) != null ? ((d.ppiflow_objective_score ?? rowPpiflowScore?.objective_score) <= 0 ? 'text-emerald-400' : 'text-rose-400') : 'text-slate-500'}`}>
                                                                            {formatMetric(d.ppiflow_objective_score ?? rowPpiflowScore?.objective_score, 2)}
                                                                        </td>
                                                                        <td className="px-3 py-2 font-mono text-slate-300">{d.ppiflow_primary_loop ?? rowPpiflowScore?.primary_loop ?? '—'}</td>
                                                                        <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.ppiflow_primary_loop_rmsd ?? rowPpiflowScore?.primary_loop_rmsd, 2)}</td>
                                                                        <td className={`px-3 py-2 font-mono ${(d.ppiflow_primary_loop_target_contact_delta ?? rowPpiflowScore?.primary_loop_target_contact_delta) != null ? ((d.ppiflow_primary_loop_target_contact_delta ?? rowPpiflowScore?.primary_loop_target_contact_delta) > 0 ? 'text-emerald-400' : (d.ppiflow_primary_loop_target_contact_delta ?? rowPpiflowScore?.primary_loop_target_contact_delta) < 0 ? 'text-rose-400' : 'text-slate-300') : 'text-slate-500'}`}>
                                                                            {(d.ppiflow_primary_loop_target_contact_delta ?? rowPpiflowScore?.primary_loop_target_contact_delta) != null ? (() => {
                                                                                const value = d.ppiflow_primary_loop_target_contact_delta ?? rowPpiflowScore?.primary_loop_target_contact_delta;
                                                                                return value > 0 ? `+${value}` : String(value);
                                                                            })() : '—'}
                                                                        </td>
                                                                        <td className={`px-3 py-2 font-mono ${(d.ppiflow_primary_loop_target_distance_delta ?? rowPpiflowScore?.primary_loop_target_distance_delta) != null ? ((d.ppiflow_primary_loop_target_distance_delta ?? rowPpiflowScore?.primary_loop_target_distance_delta) > 0 ? 'text-emerald-400' : (d.ppiflow_primary_loop_target_distance_delta ?? rowPpiflowScore?.primary_loop_target_distance_delta) < 0 ? 'text-rose-400' : 'text-slate-300') : 'text-slate-500'}`}>
                                                                            {formatMetric(d.ppiflow_primary_loop_target_distance_delta ?? rowPpiflowScore?.primary_loop_target_distance_delta, 2)}
                                                                        </td>
                                                                        <td className={`px-3 py-2 font-mono ${(d.ppiflow_primary_loop_epitope_contact_delta ?? rowPpiflowScore?.primary_loop_epitope_contact_delta) != null ? ((d.ppiflow_primary_loop_epitope_contact_delta ?? rowPpiflowScore?.primary_loop_epitope_contact_delta) > 0 ? 'text-emerald-400' : (d.ppiflow_primary_loop_epitope_contact_delta ?? rowPpiflowScore?.primary_loop_epitope_contact_delta) < 0 ? 'text-rose-400' : 'text-slate-300') : 'text-slate-500'}`}>
                                                                            {(d.ppiflow_primary_loop_epitope_contact_delta ?? rowPpiflowScore?.primary_loop_epitope_contact_delta) != null ? (() => {
                                                                                const value = d.ppiflow_primary_loop_epitope_contact_delta ?? rowPpiflowScore?.primary_loop_epitope_contact_delta;
                                                                                return value > 0 ? `+${value}` : String(value);
                                                                            })() : '—'}
                                                                        </td>
                                                                        <td className={`px-3 py-2 font-mono ${(d.ppiflow_primary_loop_epitope_distance_delta ?? rowPpiflowScore?.primary_loop_epitope_distance_delta) != null ? ((d.ppiflow_primary_loop_epitope_distance_delta ?? rowPpiflowScore?.primary_loop_epitope_distance_delta) > 0 ? 'text-emerald-400' : (d.ppiflow_primary_loop_epitope_distance_delta ?? rowPpiflowScore?.primary_loop_epitope_distance_delta) < 0 ? 'text-rose-400' : 'text-slate-300') : 'text-slate-500'}`}>
                                                                            {formatMetric(d.ppiflow_primary_loop_epitope_distance_delta ?? rowPpiflowScore?.primary_loop_epitope_distance_delta, 2)}
                                                                        </td>
                                                                        <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.maturation_selected_interface_score ?? rowPpiflowScore?.selected_interface_score_matured, 1)}</td>
                                                                        <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.maturation_interface_score ?? rowPpiflowScore?.interface_score_matured, 1)}</td>
                                                                        <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(rowPpiflowScore?.sequence_identity, 2)}</td>
                                                                        <td className="px-3 py-2 font-mono text-slate-300">{rowPpiflowAnchors?.anchor_count ?? '—'}</td>
                                                                        <td className={`px-3 py-2 font-mono ${rowPpiflowScore?.clash_count_ca != null ? (rowPpiflowScore.clash_count_ca > 0 ? 'text-red-400' : 'text-emerald-400') : 'text-slate-500'}`}>
                                                                            {rowPpiflowScore?.clash_count_ca ?? '—'}
                                                                        </td>
                                                                    </>
                                                                )}
                                                                <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.rog, 1)}</td>
                                                                <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.rfd_rog, 1)}</td>
                                                                {tableReviewCapabilities.antibody && (
                                                                    <td className="px-3 py-2 font-mono text-accent" title={`FR2: ${d.fr2_contacts || '—'}`}>
                                                                        {d.fr2_contacts || '—'}
                                                                    </td>
                                                                )}
                                                                <td className="px-3 py-2">{d.is_favorite ? '★' : ''}</td>
                                                                </>}
                                                            </tr>
                                                        )})}
                                                    </tbody>
                                                </table>
                                            </div>

                                            {/* Pagination Controls */}
                                            <div className="mt-4 flex items-center justify-between px-4 py-3 bg-slate-800/50 rounded-lg border border-slate-700/50">
                                                {/* Page Size Selector */}
                                                <div className="flex items-center gap-2">
                                                    <span className="text-xs text-slate-400">Per page:</span>
                                                    <select
                                                        value={pageSize}
                                                        onChange={(e) => {
                                                            setPageSize(Number(e.target.value));
                                                            setCurrentPage(1); // Reset to page 1 on size change
                                                        }}
                                                        className="bg-slate-700 border border-slate-600 rounded px-2 py-1 text-xs text-white cursor-pointer"
                                                    >
                                                        {PAGE_SIZE_OPTIONS.map(size => (
                                                            <option key={size} value={size}>{size}</option>
                                                        ))}
                                                    </select>
                                                </div>

                                                {/* Page Info */}
                                                <div className="text-xs text-slate-400">
                                                    Showing {((currentPage - 1) * pageSize) + 1} - {Math.min(currentPage * pageSize, totalDesigns)} of {totalDesigns.toLocaleString()}
                                                </div>

                                                {/* Navigation Buttons */}
                                                <div className="flex items-center gap-2">
                                                    <button
                                                        onClick={() => setCurrentPage(1)}
                                                        disabled={currentPage === 1}
                                                        className="px-2 py-1 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded border border-slate-600"
                                                    >
                                                        ⏮
                                                    </button>
                                                    <button
                                                        onClick={() => setCurrentPage(p => Math.max(1, p - 1))}
                                                        disabled={currentPage === 1}
                                                        className="px-3 py-1 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded border border-slate-600"
                                                    >
                                                        ← Prev
                                                    </button>
                                                    <span className="px-3 py-1 text-xs text-white bg-blue-600/30 rounded border border-blue-500/40">
                                                        Page {currentPage} / {totalPages}
                                                    </span>
                                                    <button
                                                        onClick={() => setCurrentPage(p => Math.min(totalPages, p + 1))}
                                                        disabled={currentPage >= totalPages}
                                                        className="px-3 py-1 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded border border-slate-600"
                                                    >
                                                        Next →
                                                    </button>
                                                    <button
                                                        onClick={() => setCurrentPage(totalPages)}
                                                        disabled={currentPage >= totalPages}
                                                        className="px-2 py-1 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded border border-slate-600"
                                                    >
                                                        ⏭
                                                    </button>
                                                </div>
                                            </div>
                                        </div>
                                    )}

                                    {/* COMPARE TAB */}
                                    {activeTab === 'compare' && (
                                        <BatchComparePane initialJobId={selectedJobId} nativeMetrics={['protenix', 'boltz2', 'boltz_cp_experimental', 'esmfold2'].includes(predictionModelId)} />
                                    )}

                                    {/* Compare Designs Pane */}
                                    {activeTab === 'compare_designs' && <>
                                        <DesignComparePane
                                            designs={designs}
                                            selectedDesignIds={selectedDesignIds}
                                            onSelectedDesignIdsChange={setSelectedDesignIds}
                                        />
                                    </>}

                                    {/* CHARTS TAB - Full Analytics Dashboard */}
                                    {activeTab === 'charts' && (
                                        <AnalyticsDashboard
                                            designs={nativeResults ? inspectionDesigns : selectedDesign && !designs.some(design => design.id === selectedDesign.id) ? [selectedDesign, ...designs] : designs}
                                            fullPaeRequested={typeof activeJob?.params?.write_full_pae === 'boolean' ? activeJob.params.write_full_pae : undefined}
                                            modelId={predictionModelId}
                                            selectedDesignId={selectedDesignId}
                                            onSelectDesign={selectDesign}
                                            structure={(selection, onSelection) => selectedDesignSupportsStructureViewer && !exactArtifactId ? <StructureViewerPane confidenceCompanion
                                                confidenceSelection={selection} onConfidenceSelection={onSelection}
                                                selectedDesignId={selectedDesignId} setSelectedDesignId={selectDesign}
                                                designs={nativeResults ? inspectionDesigns : designs} selectedDesign={selectedDesign}
                                                colorMode={colorMode} setColorMode={setColorMode} structureFormat={structureFormat}
                                                viewerAnalyses={structureViewerAnalyses} activeJob={activeJob} getMetricColor={getMetricColor}
                                            /> : <p>Structure document unavailable for this selection.</p>}
                                            jobName={activeJob?.name}
                                            jobId={activeJob?.id}
                                            preferredAnalysisLens={preferredAnalysisLens}
                                            loadedDesignCount={designs.length}
                                        />
                                    )}
                                        </>
                                    )}
                                </>
                            )}
                        </div>
                    </>
                    )
                )}
            </div >
        </div >
        </Suspense>
    );
}

function SelectedCandidateOperations({ count, children }: { count: number; children: import('react').ReactNode }) {
    const [opened, setOpened] = useState(false);
    return <details className="my-4 rounded-xl border border-slate-700 bg-slate-900/50 p-4"
        onToggle={event => { if (event.currentTarget.open) setOpened(true); }}>
        <summary className="cursor-pointer text-sm font-semibold text-slate-200">Selected candidate operations ({count})</summary>
        {opened && <div className="mt-4"><Suspense fallback={<p role="status">Loading candidate operations…</p>}>{children}</Suspense></div>}
    </details>;
}

// Shared explicit failure state for job, routed-result, and design queries.
function DataViewerQueryError({
    title,
    error,
    onRetry,
}: {
    title: string;
    error: unknown;
    onRetry: () => void;
}) {
    return (
        <div role="alert" data-testid="data-viewer-query-error" className="mb-4 rounded-xl border border-rose-500/30 bg-rose-500/10 p-4">
            <div className="text-sm font-semibold text-rose-100">{title}</div>
            <div className="mt-1 text-xs text-rose-200">{formatApiErrorMessage(error, 'The request failed.')}</div>
            <button type="button" onClick={onRetry} className="mt-3 rounded-lg border border-rose-400/40 bg-rose-500/15 px-3 py-1.5 text-xs font-medium text-rose-100 hover:bg-rose-500/25">Retry</button>
        </div>
    );
}

// Stat Card Component
function StatCard({ label, value, subtitle, color = 'text-white' }: { label: string; value: string | number; subtitle?: string; color?: string }) {
    return (
        <div className="bg-slate-800/50 rounded-lg p-4 border border-slate-700/50">
            <div className="text-xs text-slate-500 uppercase tracking-wider mb-1">{label}</div>
            <div className={`text-2xl font-bold ${color}`}>{value}</div>
            {subtitle && <div className="text-xs text-slate-500 mt-1">{subtitle}</div>}
        </div>
    );
}

export default ResultsViewer;
