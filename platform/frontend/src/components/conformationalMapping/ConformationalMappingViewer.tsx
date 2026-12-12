import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useLocation, useNavigate } from 'react-router-dom';
import { mountedApplicationBase, sourceResultReturn } from '../../lib/sourceResultReturn';
import { BMS_CONTROL, BMS_PANEL_SURFACE_SOFT } from '../ui/bmsStyle';
import { sanitizeDisplayValue } from '../../lib/blobRefs';
import { InlineStatsToolkitEmbed } from '../InlineStatsToolkitEmbed';
import { fetchJobAnalysis, triggerJobAnalysis } from '../../lib/api';
import { parseWorkflowResultViewState, updateWorkflowResultViewSearch } from '../frustratometer/frustratometerResultSurface';

import { StructureWorkbench } from '../../structureViewer/StructureWorkbench';
import type { Job } from '../../lib/api';
import FrustratometerResultsViewer from '../frustratometer/FrustratometerResultsViewer';
import type { MetricLayer } from '../../structureViewer/metrics/metricContracts.js';
import type { ResidueRef } from '../../structureViewer/contracts/structureIdentity';
import type { StructureSceneController } from '../../structureViewer/runtime/StructureSceneController';
import { buildMolecularDynamicsCmCandidateRoute } from '../gen2StartingStructureState';

import {
    cancelCmRequest,
    cmApiError,
    cmArtifactUrl,
    cmBioEmu2RmsfUrl,
    getCmBioEmu2Rmsf,
    getCmFailureReceipts,
    getCmLandscape,
    parseCmLegacyLandscapePage,
    getCmLogs,
    getCmProgress,
    getCmRecordPage,
    getCmResults,
    recomputeCmAnalysis,
    getCmStateLandscapeAnalysis,
    getCmStateLandscapeAnalysisRows,
    getCmStatus,
    retryCmRequest,
    type CmStateLandscapeAnalysisRowsPage,
    type CmStateLandscapeRow,
    type CmSubmitReceipt,
} from './conformationalMappingApi';
import {
    APPROVED_CM_CONTRACTS,
    CANONICAL_AMINO_ACIDS,
    candidateLabel,
    candidateStructureArtifact,
    candidateStructureMap,
    canonicalBioEmu2Convergence,
    canonicalBioEmu2Mds,
    canonicalEnsemble,
    canonicalFrustratometerSummary,
    canonicalRequestFrustratometerRequiredness,
    CM_SCIENTIFIC_LIMIT,
    formatCoordinate,
    formatPropagationTimeNs,
    groupLegacyExact20Landscape,
    isBioEmu2PropagationCoordinate,
    isBioEmu2PropagationEnsemble,
    isFrustratometerSkipped,
    optionalCanonicalAnalysis,
    resolveBioEmu2MdsClusterDisplay,
    type CmAnalysisResult,
    type CmStructureMapRow,
    validateCanonicalAnalysisRows,
    validateStructureMapRows,
} from './conformationalMappingSemantics';
import { canonicalStateLandscapeAnalysis } from './stateLandscapeSemantics';
import { StateLandscapeStatusAlert, StateLandscapeWorkspacePanel, type StateLandscapeMetricName } from './StateLandscapeWorkspacePanel';
import {
    initialStateLandscapeWorkspaceState,
    clearStateLandscapeResidueSelectionForCandidate,
    resolveStateLandscapeResidueRef,
    selectStateLandscapeWorkspacePair,
    stateLandscapeWorkspaceEnabled,
    stateLandscapeRowKey,
    stateLandscapeWorkspaceTabs,
    validateStateLandscapeWorkspaceRowsPage,
    validateStateLandscapeWorkspaceSummary,
    type StateLandscapeWorkspaceTab,
} from './stateLandscapeWorkspace';
import { CmEvidencePage } from './CmEvidencePage';
import { BioEmu2PropagationPanel } from './BioEmu2PropagationPanel';
import {
    BioEmu2RmsfPanel,
    buildBioEmu2RmsfMetricLayer,
    type BioEmu2RmsfScope,
} from './BioEmu2RmsfPanel';
import {
    BioEmu2TrajectoryControls,
    buildBioEmu2MDSceneState,
    discoverBioEmu2Trajectories,
    type BioEmu2PlaybackSpeed,
    type BioEmu2ViewerMode,
} from './BioEmu2TrajectoryControls';
import { BioEmu2MdsScatterPlot, clusterColorForId } from './BioEmu2EnsembleCharts';
import { formatCandidateCardHeader, formatCandidateHumanLabel, hasMultipleX0Sources } from './bioemu2VisualHelpers';
import { CandidateNativeConfidence, CandidatePhysicalityBadge } from './CandidateNativeConfidence';
import { ProjectAttachmentDialog } from '../project-manager/ProjectAttachmentDialog';

interface Props {
    requestId: string;
    title?: string;
    job?: Job;
    services?: {
        getStatus?: typeof getCmStatus;
        getProgress?: typeof getCmProgress;
        getFailureReceipts?: typeof getCmFailureReceipts;
        getResults?: typeof getCmResults;
        getBioEmu2Rmsf?: typeof getCmBioEmu2Rmsf;
        getStateAnalysis?: typeof getCmStateLandscapeAnalysis;
        getStateAnalysisRows?: typeof getCmStateLandscapeAnalysisRows;
        getLogs?: typeof getCmLogs;
        getLandscape?: typeof getCmLandscape;
        artifactUrl?: typeof cmArtifactUrl;
        cancelRequest?: typeof cancelCmRequest;
        retryRequest?: typeof retryCmRequest;
    };
    Workbench?: typeof StructureWorkbench;
    FrustraWorkbench?: typeof FrustratometerResultsViewer;
}
type DetailTab = StateLandscapeWorkspaceTab;
type LifecycleTab = 'progress' | 'logs' | 'failures';
type ModelDataView = 'producer' | 'pytorch_frustratometer';

const TERMINAL = new Set(['completed', 'failed', 'cancelled']);
const pct = (value: unknown): string => typeof value === 'number' && Number.isFinite(value) ? `${(value * 100).toFixed(1)}%` : '—';
const scalar = (value: unknown): string => value == null ? '—' : typeof value === 'number' && Number.isFinite(value) ? value.toFixed(5).replace(/0+$/, '').replace(/\.$/, '') : String(value);
const shortHash = (value: unknown): string => typeof value === 'string' && value.length > 20 ? `${value.slice(0, 16)}…${value.slice(-8)}` : String(value ?? '—');
const json = (value: unknown) => <pre className="max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-slate-950 p-3 font-mono text-[11px] leading-5 text-slate-400">{JSON.stringify(sanitizeDisplayValue(value), null, 2)}</pre>;
const EMPTY_METRIC_LAYERS: readonly MetricLayer[] = [];
const EMPTY_OVERLAY_STRUCTURES: { id: string; structureUrl: string; format: 'cif'; label: string }[] = [];

const tabClass = (active: boolean) => `rounded-lg px-3 py-2 text-xs font-medium ${active ? 'bg-orange-500 text-slate-950' : 'border border-slate-700 text-slate-300 hover:border-slate-500'}`;


const analysisIdentity = (row: CmAnalysisResult): string => {
    const identity = row.identity;
    return `${String(identity.target_id)} · ${String(identity.auth_asym_id)}:${String(identity.auth_seq_id)}${String(identity.insertion_code || '')} · ${String(identity.validated_wt)}→${String(identity.substitution)}`;
};

interface PersistedCmLandscapeViewProps {
    requestId: string;
    candidateId: string;
    getLandscape: typeof getCmLandscape;
}

function PersistedCmLandscapeView({
    requestId,
    candidateId,
    getLandscape,
}: PersistedCmLandscapeViewProps) {
    const [offset, setOffset] = useState(0);
    const landscape = useQuery({
        queryKey: ['cm-persisted-landscape', requestId, candidateId, offset],
        queryFn: () => getLandscape(requestId, candidateId, offset, 1000),
        retry: false,
    });
    const parsed = useMemo(() => {
        if (!landscape.data) return {
            residues: [],
            provenance: null as Record<string, unknown> | null,
            error: null as string | null,
        };
        try {
            const page = parseCmLegacyLandscapePage(landscape.data);
            const expectedNextOffset = page.rows.length === page.limit
                ? page.offset + page.rows.length
                : null;
            if (page.request_id !== requestId || page.candidate_id !== candidateId
                || page.entity_instance_id !== null || page.sequence_start !== null
                || page.sequence_end !== null || page.offset !== offset || page.limit !== 1000
                || page.rows.length > page.limit || page.next_offset !== expectedNextOffset) {
                throw new Error('Landscape page identity does not match the selected candidate');
            }
            const residues = groupLegacyExact20Landscape(page.rows, candidateId);
            return {
                residues,
                provenance: residues[0]?.provenance ?? null,
                error: null as string | null,
            };
        } catch (value) {
            return {
                residues: [],
                provenance: null,
                error: value instanceof Error ? value.message : 'Landscape validation failed',
            };
        }
    }, [candidateId, landscape.data, offset, requestId]);
    const displayReady = !landscape.isLoading && !landscape.isError && !parsed.error;

    return (
        <section className="overflow-hidden rounded-2xl border border-slate-800 bg-slate-900/70">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 p-4">
                <div>
                    <h2 className="font-semibold text-white">Persisted exact-20 PyTorch Frustratometer landscape</h2>
                    <p className="mt-1 text-xs text-slate-500">Bounded canonical read-only view. Scores, missingness, classification, and provenance come from the canonical CM API.</p>
                    <p className="mt-1 font-mono text-[10px] text-slate-600">{candidateId}</p>
                </div>
                <div className="flex gap-2">
                    <button type="button" disabled={offset === 0 || landscape.isFetching || landscape.isError || Boolean(parsed.error)} onClick={() => setOffset(Math.max(0, offset - 1000))} className="rounded border border-slate-700 px-3 py-1.5 text-xs disabled:opacity-30">Previous 50 residues</button>
                    <button type="button" disabled={landscape.data?.next_offset == null || landscape.isFetching || landscape.isError || Boolean(parsed.error)} onClick={() => setOffset(landscape.data!.next_offset!)} className="rounded border border-slate-700 px-3 py-1.5 text-xs disabled:opacity-30">Next 50 residues</button>
                </div>
            </div>
            {(landscape.isError || parsed.error) && <div role="alert" className="m-4 rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-200">{parsed.error || cmApiError(landscape.error, 'Landscape page is unavailable.')}</div>}
            {landscape.isLoading && <p className="p-4 text-sm text-slate-500">Loading bounded landscape page…</p>}
            {displayReady && <div className="max-h-[650px] overflow-auto"><table className="min-w-[1500px] text-left text-[10px]"><thead className="sticky top-0 z-10 bg-slate-900 text-slate-400"><tr><th className="sticky left-0 z-20 bg-slate-900 p-2">Residue</th>{CANONICAL_AMINO_ACIDS.map((aminoAcid) => <th key={aminoAcid} className="p-2 text-center">{aminoAcid}</th>)}</tr></thead><tbody>{parsed.residues.map((residue) => <tr key={residue.key} className="border-t border-slate-800"><th className="sticky left-0 bg-slate-900 p-2 font-medium text-white">{residue.auth_asym_id}:{residue.auth_seq_id}{residue.insertion_code}<span className="ml-1 text-slate-500">{residue.wt}</span></th>{residue.slots.map((slot) => <td key={slot.mutation_aa} title={`${slot.status}${slot.reason ? ` · ${slot.reason}` : ''}`} className={`p-2 text-center font-mono ${slot.status !== 'ok' ? 'bg-slate-800/50 text-slate-500' : slot.class === 'high' ? 'bg-red-500/10 text-red-200' : slot.class === 'minimally_frustrated' ? 'bg-sky-500/10 text-sky-200' : 'bg-amber-500/10 text-amber-100'}`}>{slot.score == null ? 'missing' : scalar(slot.score)}{slot.mutation_aa === residue.wt && <span className="block text-[8px] text-slate-500">native</span>}</td>)}</tr>)}</tbody></table></div>}
            {displayReady && parsed.provenance && <details className="border-t border-slate-800 p-3"><summary className="cursor-pointer text-sm font-medium text-white">Landscape provenance identity</summary><div className="mt-3">{json(parsed.provenance)}</div></details>}
        </section>
    );
}

export function ConformationalMappingViewer({
    requestId,
    title = 'Conformational Mapping',
    job,
    services,
    Workbench = StructureWorkbench,
    FrustraWorkbench = FrustratometerResultsViewer,
}: Props) {
    const navigate = useNavigate();
    const location = useLocation();
    const queryClient = useQueryClient();
    const status = useQuery({
        queryKey: ['cm-status', requestId], queryFn: () => (services?.getStatus || getCmStatus)(requestId),
        refetchInterval: (query) => TERMINAL.has(query.state.data?.status || '') ? false : 2000,
        retry: false,
    });
    const params = new URLSearchParams(location.search);
    const selectedCandidateId = params.get('cm_candidate_id') || '';
    const frustratometerCandidateId = params.get('frustratometer_candidate') || '';
    const producerModelId = status.data?.backend === 'protenix_v2_ensemble'
        ? 'protenix_v2'
        : status.data?.backend === 'opendde_v2_ensemble'
            ? 'opendde_v2'
        : status.data?.backend === 'bioemu2_ensemble'
            ? 'bioemu2'
            : status.data?.backend === 'external_import'
                ? 'external_import'
                : 'confornets';
    const resultView = parseWorkflowResultViewState(location.search, { availableModelIds: [producerModelId, 'pytorch_frustratometer'], primaryModelId: frustratometerCandidateId ? 'pytorch_frustratometer' : producerModelId });
    const modelDataView: ModelDataView = resultView.model === 'pytorch_frustratometer' ? 'pytorch_frustratometer' : 'producer';
    const setModelDataView = (model: ModelDataView) => {
        const next = new URLSearchParams(updateWorkflowResultViewSearch(location.search, { model: model === 'producer' ? producerModelId : 'pytorch_frustratometer' }));
        if (model === 'pytorch_frustratometer') {
            const candidateId = selected?.candidate_id || (!parsed.data ? selectedCandidateId : '');
            if (candidateId) {
                next.set('cm_candidate_id', candidateId);
                next.set('frustratometer_candidate', candidateId);
            }
        }
        if (model === 'producer') {
            if (modelDataView === 'pytorch_frustratometer' && frustratometerCandidateId) {
                next.set('cm_candidate_id', frustratometerCandidateId);
            }
            next.delete('frustratometer_candidate');
        }
        navigate({ pathname: location.pathname, search: `?${next}` });
    };
    const setSelectedCandidateId = (candidateId: string, options?: { replace?: boolean }) => {
        const next = new URLSearchParams(location.search);
        next.set('cm_candidate_id', candidateId);
        next.delete('frustratometer_candidate');
        next.set('result_model', producerModelId);
        navigate({ pathname: location.pathname, search: `?${next}` }, options?.replace ? { replace: true } : undefined);
    };
    const [addToProjectOpen, setAddToProjectOpen] = useState(false);
    const [overlayIds, setOverlayIds] = useState<string[]>([]);
    const [detailTab, setDetailTab] = useState<DetailTab>('ensemble');
    const [lifecycleTab, setLifecycleTab] = useState<LifecycleTab>('progress');



    const [mappingFilter, setMappingFilter] = useState<'all' | 'mapped' | 'issues'>('all');
    const [expandedAnalysis, setExpandedAnalysis] = useState<string | null>(null);
    const [actionError, setActionError] = useState<string | null>(null);
    const [selectedPairId, setSelectedPairId] = useState('');
    const [selectedStateRowKey, setSelectedStateRowKey] = useState<string | null>(null);
    const [stateAnalysisOffset, setStateAnalysisOffset] = useState(0);
    const [selectedStateMetric, setSelectedStateMetric] = useState<StateLandscapeMetricName>('native_score');
    const [stateInspectorMinimized, setStateInspectorMinimized] = useState(false);
    const [stateAnalysisRows, setStateAnalysisRows] = useState<CmStateLandscapeAnalysisRowsPage | null>(null);
    const [stateAnalysisResidueSelections, setStateAnalysisResidueSelections] = useState<ResidueRef[]>([]);
    const [pendingStateResidue, setPendingStateResidue] = useState<{ candidateId: string; row: CmStateLandscapeRow } | null>(null);
    const [stateResidueSelectionReason, setStateResidueSelectionReason] = useState<string | null>(null);
    const [analysisRows, setAnalysisRows] = useState<CmAnalysisResult[]>([]);
    const [analysisNextOffset, setAnalysisNextOffset] = useState<number | null>(null);
    const [analysisPageRequested, setAnalysisPageRequested] = useState(false);
    const [structureMapRows, setStructureMapRows] = useState<CmStructureMapRow[]>([]);
    const [structureMapNextOffset, setStructureMapNextOffset] = useState<number | null>(null);

    const [viewerMode, setViewerMode] = useState<BioEmu2ViewerMode>('static');
    const [activeTrajectoryLaneId, setActiveTrajectoryLaneId] = useState<string | null>(null);
    const [trajectoryFrameIndex, setTrajectoryFrameIndex] = useState(0);
    const [trajectoryPlaying, setTrajectoryPlaying] = useState(false);
    const [trajectorySpeed, setTrajectorySpeed] = useState<BioEmu2PlaybackSpeed>(1);
    const [trajectoryLoop, setTrajectoryLoop] = useState(true);
    const [sceneController, setSceneController] = useState<StructureSceneController | null>(null);
    const [rmsfScope, setRmsfScope] = useState<BioEmu2RmsfScope>({ kind: 'all' });
    const [colorByRmsf, setColorByRmsf] = useState(false);
    const [rmsfResidueSelections, setRmsfResidueSelections] = useState<readonly ResidueRef[]>([]);
    const [isViewerFullscreen, setIsViewerFullscreen] = useState(false);
    const viewerShellRef = useRef<HTMLElement | null>(null);

    useEffect(() => {
        const syncFullscreen = () => {
            setIsViewerFullscreen(document.fullscreenElement === viewerShellRef.current);
            window.setTimeout(() => window.dispatchEvent(new Event('resize')), 0);
        };
        document.addEventListener('fullscreenchange', syncFullscreen);
        return () => document.removeEventListener('fullscreenchange', syncFullscreen);
    }, []);

    const toggleViewerFullscreen = useCallback(async () => {
        const shell = viewerShellRef.current;
        if (!shell) return;
        if (document.fullscreenElement === shell) {
            await document.exitFullscreen();
            return;
        }
        if (document.fullscreenElement) await document.exitFullscreen();
        await shell.requestFullscreen();
    }, []);

    const locationReceipt = (location.state as { cmSubmissionReceipt?: CmSubmitReceipt } | null)?.cmSubmissionReceipt;
    const receipt = locationReceipt?.request_id === requestId ? locationReceipt : null;
    const progress = useQuery({
        queryKey: ['cm-progress', requestId], queryFn: () => (services?.getProgress || getCmProgress)(requestId),
        enabled: Boolean(status.data),
        refetchInterval: TERMINAL.has(status.data?.status || '') ? false : 2000,
        retry: false,
    });
    const logs = useQuery({
        queryKey: ['cm-logs', status.data?.job_id], queryFn: () => (services?.getLogs || getCmLogs)(status.data!.job_id),
        enabled: Boolean(status.data?.job_id), refetchInterval: TERMINAL.has(status.data?.status || '') ? false : 4000,
        retry: false,
    });
    const failures = useQuery({
        queryKey: ['cm-failure-receipts', requestId], queryFn: () => (services?.getFailureReceipts || getCmFailureReceipts)(requestId),
        enabled: Boolean(status.data), retry: false,
    });
    const refetchFailureReceipts = failures.refetch;
    const previousStatus = useRef<string | null>(null);
    useEffect(() => {
        const nextStatus = status.data?.status;
        if (!nextStatus) return;
        const priorStatus = previousStatus.current;
        previousStatus.current = nextStatus;
        if (priorStatus && priorStatus !== nextStatus && TERMINAL.has(nextStatus)) {
            // A terminal transition is the authority boundary for durable
            // receipts. Refresh the receipt store even when the status object
            // itself does not carry a receipt.
            void refetchFailureReceipts();
        }
    }, [refetchFailureReceipts, status.data?.status]);
    const results = useQuery({
        queryKey: ['cm-results', requestId], queryFn: () => (services?.getResults || getCmResults)(requestId),
        enabled: status.data?.status === 'completed' && APPROVED_CM_CONTRACTS.has(status.data.result_contract_id), retry: false,
    });
    const cmJobId = status.data?.job_id || job?.id || '';
    const hasFrustratometerJob = Boolean(cmJobId);
    const recomputeCmStats = useMutation({
        mutationFn: () => recomputeCmAnalysis(requestId),
        onSuccess: () => {
            void queryClient.invalidateQueries({ queryKey: ['cm-results', requestId] });
            void queryClient.invalidateQueries({ queryKey: ['cm-bioemu2-rmsf', requestId] });
        },
    });
    const confornetsMdsQuery = useQuery({
        queryKey: ['job-analysis', cmJobId, 'confornets_mds'],
        queryFn: () => fetchJobAnalysis<{ coordinates?: Array<{ sample_id: string; x: number; y: number }>; sample_ids?: string[] }>(cmJobId, 'confornets_mds').then(r => r.data),
        enabled: Boolean(cmJobId && status.data?.status === 'completed' && status.data?.backend === 'confornets'),
        retry: false,
    });
    const recomputeConfornetsMds = useMutation({
        mutationFn: () => triggerJobAnalysis<{ coordinates?: Array<{ sample_id: string; x: number; y: number }>; sample_ids?: string[] }>(cmJobId, 'confornets_mds', {}, true).then(r => r.data),
        onSuccess: (updated) => {
            queryClient.setQueryData(['job-analysis', cmJobId, 'confornets_mds'], updated);
            void queryClient.invalidateQueries({ queryKey: ['job-analysis', cmJobId, 'confornets_mds'] });
        },
    });

    const parsed = useMemo(() => {
        if (!results.data) return { data: null, error: null as string | null };
        try {
            const value = results.data;
            if (value.request_id !== requestId) throw new Error('Canonical response request identity mismatch');
            const ensemble = canonicalEnsemble(value);
            const candidates = ensemble.candidates;
            const requestFrustratometerRequiredness = canonicalRequestFrustratometerRequiredness(value);
            const frustratometerSummary = canonicalFrustratometerSummary(value);
            if (frustratometerSummary && frustratometerSummary.total_candidates !== candidates.length) {
                throw new Error('Canonical frustratometer summary candidate count does not match ensemble');
            }
            const frustratometerSkipped = isFrustratometerSkipped(value, frustratometerSummary);
            let analysis: ReturnType<typeof optionalCanonicalAnalysis> = null;
            let analysisError: string | null = null;
            try { analysis = optionalCanonicalAnalysis(value, frustratometerSummary); }
            catch (error) { analysisError = error instanceof Error ? error.message : 'Canonical analysis unavailable'; }
            let bioemu2Mds: ReturnType<typeof canonicalBioEmu2Mds> = null;
            let bioemu2MdsError: string | null = null;
            try { bioemu2Mds = canonicalBioEmu2Mds(value); }
            catch (error) { bioemu2MdsError = error instanceof Error ? error.message : 'Canonical BioEmu2 MDS summary unavailable'; }
            let bioemu2Convergence: ReturnType<typeof canonicalBioEmu2Convergence> = null;
            let bioemu2ConvergenceError: string | null = null;
            try { bioemu2Convergence = canonicalBioEmu2Convergence(value); }
            catch (error) { bioemu2ConvergenceError = error instanceof Error ? error.message : 'Canonical BioEmu2 convergence summary unavailable'; }
            candidates.forEach((candidate) => {
                candidateStructureArtifact(candidate, value.artifacts);
            });
            return {
                data: {
                    value,
                    ensemble,
                    candidates,
                    analysis,
                    analysisError,
                    bioemu2Mds,
                    bioemu2MdsError,
                    bioemu2Convergence,
                    bioemu2ConvergenceError,
                    requestFrustratometerRequiredness,
                    frustratometerSummary,
                    frustratometerSkipped,
                },
                error: null,
            };
        } catch (value) {
            return { data: null, error: value instanceof Error ? value.message : 'Canonical response validation failed.' };
        }
    }, [results.data, requestId]);
    const isBioEmu2Propagation = Boolean(parsed.data && isBioEmu2PropagationEnsemble(parsed.data.ensemble));
    const firstPropagationCoord = useMemo(() => {
        if (!isBioEmu2Propagation || !parsed.data) return null;
        for (const candidate of parsed.data.candidates) {
            if (isBioEmu2PropagationCoordinate(candidate.backend_coordinates)) {
                return candidate.backend_coordinates;
            }
        }
        return null;
    }, [isBioEmu2Propagation, parsed.data]);
    const scrollToViewer = useCallback(() => {
        viewerShellRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
    }, []);
    const multiX0 = useMemo(() => (parsed.data ? hasMultipleX0Sources(parsed.data.candidates) : false), [parsed.data]);
    const candidateById = useMemo(
        () => new Map((parsed.data?.candidates ?? []).map((candidate) => [candidate.candidate_id, candidate])),
        [parsed.data?.candidates],
    );
    const bioemu2PropagationMode = isBioEmu2Propagation
        ? (parsed.data?.ensemble.propagation?.propagation_mode ?? firstPropagationCoord?.propagation_mode ?? 'endpoints')
        : null;
    const bioemu2LagTimeNs = isBioEmu2Propagation
        ? (parsed.data?.ensemble.propagation?.lag_time_ns ?? firstPropagationCoord?.lag_time_ns ?? null)
        : null;
    const isBioEmu2Rollout = isBioEmu2Propagation && bioemu2PropagationMode === 'rollout';
    const isBioEmu2Endpoints = isBioEmu2Propagation && bioemu2PropagationMode === 'endpoints';
    const frustratometerSummary = parsed.data?.frustratometerSummary ?? null;
    const frustratometerSkipped = Boolean(parsed.data?.frustratometerSkipped);
    const isPartialFrustratometer = frustratometerSummary?.status === 'partial';
    const scoredCandidateIdSet = useMemo(
        () => new Set(frustratometerSummary?.scored_candidate_ids ?? []),
        [frustratometerSummary],
    );
    const effectiveModelDataView: ModelDataView = frustratometerSkipped ? 'producer' : modelDataView;
    const hasGlobalFrustratometerData = Boolean(
        parsed.data && parsed.data.value.records.filter((record) => record.type === 'frustratometer_result_references').length
    );
    const hasPersistedLandscapeData = Boolean(
        parsed.data && parsed.data.value.records.filter((record) => record.type === 'landscape').length
    );
    const hasFrustratometerData = hasGlobalFrustratometerData || hasPersistedLandscapeData;
    const producerModelLabel = parsed.data?.ensemble.backend === 'confornets'
        ? 'ConforNets'
        : parsed.data?.ensemble.backend === 'protenix_v2_ensemble'
            ? 'Protenix V2'
            : parsed.data?.ensemble.backend === 'opendde_v2_ensemble'
                ? 'OpenDDE v2'
            : parsed.data?.ensemble.backend === 'bioemu2_ensemble'
                ? 'BioEmu2'
                : parsed.data?.ensemble.backend === 'external_import'
                    ? 'Imported structures'
                    : 'Structural producer';


    const analysisRecord = parsed.data?.value.records.find((record) => record.type === 'analysis') || null;
    useEffect(() => {
        setAnalysisRows(parsed.data?.analysis?.results || []);
        setAnalysisNextOffset(analysisRecord?.pages?.results?.next_offset ?? null);
        setAnalysisPageRequested(false);
    }, [analysisRecord, parsed.data]);
    const analysisPage = useQuery({
        queryKey: ['cm-analysis-results-page', requestId, analysisRecord?.key, analysisNextOffset],
        queryFn: () => getCmRecordPage(requestId, 'analysis', analysisRecord!.key, 'results', analysisNextOffset!, 100),
        enabled: detailTab === 'analysis' && analysisPageRequested && Boolean(analysisRecord && analysisNextOffset != null),
        retry: false,
    });
    useEffect(() => {
        if (!analysisPage.data) return;
        try {
            const rows = validateCanonicalAnalysisRows(analysisPage.data.rows);
            setAnalysisRows((current) => [...current, ...rows]);
            setAnalysisNextOffset(analysisPage.data.next_offset);
            setAnalysisPageRequested(false);
        } catch {
            setAnalysisPageRequested(false);
            setAnalysisNextOffset(null);
        }
    }, [analysisPage.data]);

    const stateLandscapeAuthority = useMemo(() => {
        if (!parsed.data) return { data: null, error: null as string | null };
        if (!parsed.data.value.records.some((record) => record.type === 'state_landscape_analysis')) return { data: null, error: null as string | null };
        try { return { data: canonicalStateLandscapeAnalysis(parsed.data.value), error: null as string | null }; }
        catch (value) { return { data: null, error: value instanceof Error ? value.message : 'Canonical state-analysis authority is malformed.' }; }
    }, [parsed.data]);
    const hasStateLandscapeRecord = Boolean(
        parsed.data?.value.records.some((record) => record.type === 'state_landscape_analysis'),
    );
    const stateAnalysisSummary = useQuery({
        queryKey: ['cm-state-landscape-analysis', requestId],
        queryFn: () => (services?.getStateAnalysis || getCmStateLandscapeAnalysis)(requestId),
        enabled: status.data?.status === 'completed'
            && APPROVED_CM_CONTRACTS.has(status.data.result_contract_id)
            && hasStateLandscapeRecord,
        retry: false,
    });
    const stateAnalysisSummaryParsed = useMemo(() => {
        if (!hasStateLandscapeRecord) {
            return { data: null, error: null as string | null };
        }
        if (stateAnalysisSummary.isError) {
            return { data: null, error: cmApiError(stateAnalysisSummary.error, 'State-analysis summary is unavailable.') };
        }
        if (!stateAnalysisSummary.data || stateLandscapeAuthority.error) return { data: null, error: stateLandscapeAuthority.error };
        try {
            const summary = validateStateLandscapeWorkspaceSummary(stateAnalysisSummary.data, stateLandscapeAuthority.data);
            if (summary.request_id !== requestId) throw new Error('State-analysis request identity mismatch');
            return { data: summary, error: null as string | null };
        }
        catch (value) { return { data: null, error: value instanceof Error ? value.message : 'State-analysis projection is malformed.' }; }
    }, [hasStateLandscapeRecord, requestId, stateAnalysisSummary.data, stateAnalysisSummary.error, stateAnalysisSummary.isError, stateLandscapeAuthority.data, stateLandscapeAuthority.error]);
    const stateAnalysisSummaryError = !hasStateLandscapeRecord
        ? null
        : (stateAnalysisSummaryParsed.error
            || (stateAnalysisSummary.isError ? cmApiError(stateAnalysisSummary.error, 'State-analysis summary is unavailable.') : null));
    const stateAnalysisPage = useQuery({
        queryKey: ['cm-state-landscape-analysis-rows', requestId, stateAnalysisSummaryParsed.data?.analysis_id, selectedPairId, stateAnalysisOffset],
        queryFn: () => (services?.getStateAnalysisRows || getCmStateLandscapeAnalysisRows)(requestId, stateAnalysisSummaryParsed.data!.analysis_id, selectedPairId, stateAnalysisOffset, 50),
        enabled: stateLandscapeWorkspaceEnabled(stateAnalysisSummaryParsed.data) && Boolean(selectedPairId),
        retry: false,
    });
    const stateAnalysisPageParsed = useMemo(() => {
        if (stateAnalysisPage.isError) {
            return { data: null, error: cmApiError(stateAnalysisPage.error, 'Bounded state-analysis rows are unavailable.') };
        }
        if (!stateAnalysisPage.data || !stateAnalysisSummaryParsed.data || !selectedPairId) return { data: null, error: null as string | null };
        try { return { data: validateStateLandscapeWorkspaceRowsPage(stateAnalysisPage.data, stateAnalysisSummaryParsed.data, selectedPairId, stateAnalysisOffset), error: null as string | null }; }
        catch (value) { return { data: null, error: value instanceof Error ? value.message : 'State-analysis rows are malformed.' }; }
    }, [selectedPairId, stateAnalysisOffset, stateAnalysisPage.data, stateAnalysisPage.error, stateAnalysisPage.isError, stateAnalysisSummaryParsed.data]);

    const exactCandidateId = effectiveModelDataView === 'pytorch_frustratometer' && frustratometerCandidateId ? frustratometerCandidateId : selectedCandidateId;
    const selected = exactCandidateId
        ? parsed.data?.candidates.find((candidate) => candidate.candidate_id === exactCandidateId) ?? null
        : parsed.data?.candidates[0] ?? null;
    const selectedCandidateScored = !frustratometerSkipped
        && (!isPartialFrustratometer || !parsed.data || (selected ? scoredCandidateIdSet.has(selected.candidate_id) : false));
    const selectedCandidateUnscored = Boolean(isPartialFrustratometer && selected && !scoredCandidateIdSet.has(selected.candidate_id));
    const openScoredCandidateFrustratometer = (candidateId: string) => {
        const next = new URLSearchParams(updateWorkflowResultViewSearch(location.search, { model: 'pytorch_frustratometer' }));
        next.set('cm_candidate_id', candidateId);
        next.set('frustratometer_candidate', candidateId);
        navigate({ pathname: location.pathname, search: `?${next}` });
    };
    const selectedStructureMapRecord = selected && parsed.data
        ? parsed.data.value.records.find((record) => record.type === 'structure_map' && record.key === selected.candidate_id) || null
        : null;
    const selectedMapping = useMemo(() => {
        if (!selected || !parsed.data) return { data: null, error: null };
        try {
            const mapping = candidateStructureMap(parsed.data.value, selected.candidate_id);
            if (mapping.original_cif_sha256 !== selected.authoritative_structure_sha256) throw new Error('Structure-map source does not match the selected candidate artifact.');
            return { data: mapping, error: null };
        }
        catch (error) { return { data: null, error: error instanceof Error ? error.message : 'Candidate mapping unavailable.' }; }
    }, [parsed.data, selected]);
    const selectedStructureMapBase = selectedMapping.data;
    useEffect(() => {
        setStructureMapRows(selectedStructureMapBase?.rows || []);
        setStructureMapNextOffset(selectedStructureMapBase ? selectedStructureMapRecord?.pages?.rows?.next_offset ?? null : null);
    }, [selected?.candidate_id, selectedStructureMapBase, selectedStructureMapRecord]);
    const structureMapPage = useQuery({
        queryKey: ['cm-structure-map-page', requestId, selectedStructureMapRecord?.key, structureMapNextOffset],
        queryFn: () => getCmRecordPage(
            requestId,
            'structure_map',
            selectedStructureMapRecord!.key,
            'rows',
            structureMapNextOffset!,
            100,
        ),
        enabled: Boolean(
            selectedStructureMapRecord
            && structureMapNextOffset != null
            && (detailTab === 'mapping' || pendingStateResidue?.candidateId === selected?.candidate_id),
        ),
        retry: false,
    });
    useEffect(() => {
        if (!structureMapPage.data) return;
        try {
            const rows = validateStructureMapRows(structureMapPage.data.rows);
            setStructureMapRows((current) => [...current, ...rows]);
            setStructureMapNextOffset(structureMapPage.data.next_offset);
        } catch {
            setStructureMapNextOffset(null);
        }
    }, [structureMapPage.data]);
    const structureMap = selectedStructureMapBase
        ? { ...selectedStructureMapBase, rows: structureMapRows.length ? structureMapRows : selectedStructureMapBase.rows }
        : null;
    const clearStateAnalysisResidueSelection = (candidateId: string) => {
        const reset = clearStateLandscapeResidueSelectionForCandidate(candidateId);
        setStateAnalysisResidueSelections(reset.residueSelections);
        setPendingStateResidue(null);
        setStateResidueSelectionReason(reset.residueSelectionReason);
        return reset.selectedCandidateId;
    };
    const selectCandidateForStateAnalysis = (candidateId: string) => {
        setSelectedCandidateId(clearStateAnalysisResidueSelection(candidateId));
    };

    useEffect(() => {
        setOverlayIds((current) => current.filter((id) => id !== selected?.candidate_id));
    }, [selected?.candidate_id]);
    useEffect(() => {
        if (!parsed.data || !selected) return;
        setOverlayIds((current) => {
            const retained = current.filter((id) => id !== selected.candidate_id && parsed.data!.candidates.some((candidate) => candidate.candidate_id === id));
            if (retained.length) return retained;
            const firstAlternative = parsed.data!.candidates.find((candidate) => candidate.candidate_id !== selected.candidate_id);
            return firstAlternative ? [firstAlternative.candidate_id] : retained;
        });
    }, [parsed.data, selected]);
    useEffect(() => {
        setSelectedPairId('');
        setSelectedStateRowKey(null);
        setStateAnalysisOffset(0);
        setStateAnalysisRows(null);
        setStateAnalysisResidueSelections([]);
        setPendingStateResidue(null);
        setStateResidueSelectionReason(null);
        setViewerMode('static');
        setActiveTrajectoryLaneId(null);
        setTrajectoryFrameIndex(0);
        setTrajectoryPlaying(false);
        setRmsfScope({ kind: 'all' });
        setColorByRmsf(false);
        setRmsfResidueSelections([]);
    }, [requestId]);
    useEffect(() => {
        if (!stateAnalysisSummaryParsed.data) return;
        const initial = initialStateLandscapeWorkspaceState(stateAnalysisSummaryParsed.data);
        setSelectedPairId(initial.selectedPairId);
        setSelectedStateRowKey(initial.selectedStateRowKey);
        setStateAnalysisOffset(initial.pageOffset);
        setStateAnalysisRows(null);
        setStateAnalysisResidueSelections([]);
        setPendingStateResidue(null);
        setStateResidueSelectionReason(null);
    }, [stateAnalysisSummaryParsed.data]);
    useEffect(() => {
        if (stateAnalysisPage.isError || stateAnalysisPageParsed.error) {
            setStateAnalysisRows(null);
            return;
        }
        const page = stateAnalysisPageParsed.data;
        if (!page) return;
        setStateAnalysisRows((current) => {
            if (page.offset === 0 || !current || current.selected_analysis_id !== page.selected_analysis_id || current.applied_filters.pair_id !== page.applied_filters.pair_id) return page;
            return { ...page, rows: [...current.rows, ...page.rows] };
        });
    }, [stateAnalysisPage.isError, stateAnalysisPageParsed.data, stateAnalysisPageParsed.error]);

    const selectedArtifact = selected && parsed.data ? candidateStructureArtifact(selected, parsed.data.value.artifacts) : null;
    useEffect(() => {
        if (!pendingStateResidue || selected?.candidate_id !== pendingStateResidue.candidateId) return;
        const residue = resolveStateLandscapeResidueRef(pendingStateResidue.row.identity, structureMap);
        if (!residue) {
            setStateAnalysisResidueSelections([]);
            setStateResidueSelectionReason('Exact author/entity/sequence identity is not mapped in this candidate structure.');
            return;
        }
        setStateAnalysisResidueSelections([residue]);
        setStateResidueSelectionReason(null);
    }, [pendingStateResidue, selected?.candidate_id, structureMap]);
    useEffect(() => {
        if (pendingStateResidue && selected?.candidate_id !== pendingStateResidue.candidateId) clearStateAnalysisResidueSelection(selected?.candidate_id || '');
    }, [pendingStateResidue, selected]);
    const overlays = useMemo(() => {
        if (!parsed.data || !selected) return [];
        return overlayIds.filter((id) => id !== selected.candidate_id).map((id) => {
            const candidate = parsed.data!.candidates.find((item) => item.candidate_id === id);
            if (!candidate) throw new Error('Overlay candidate is absent from API candidate order');
            const artifact = candidateStructureArtifact(candidate, parsed.data!.value.artifacts);
            return { id, structureUrl: (services?.artifactUrl || cmArtifactUrl)(requestId, artifact.artifact_id), format: 'cif' as const, label: candidateLabel(candidate) };
        });
    }, [overlayIds, parsed.data, requestId, selected, services?.artifactUrl]);
    const isBioEmu2Backend = parsed.data?.ensemble.backend === 'bioemu2_ensemble';
    const bioemu2RmsfQuery = useQuery({
        queryKey: ['cm-bioemu2-rmsf', requestId],
        queryFn: () => (services?.getBioEmu2Rmsf || getCmBioEmu2Rmsf)(requestId),
        enabled: Boolean(
            status.data?.status === 'completed'
            && isBioEmu2Backend
            && (!services || Boolean(services.getBioEmu2Rmsf)),
        ),
        retry: false,
    });

    const bioemu2TrajectoryLanes = useMemo(() => {
        if (!parsed.data || !isBioEmu2Backend || isBioEmu2Endpoints) return [];
        return discoverBioEmu2Trajectories(
            parsed.data.value.artifacts,
            parsed.data.candidates,
            parsed.data.bioemu2Mds,
            isBioEmu2Rollout,
        );
    }, [isBioEmu2Backend, isBioEmu2Endpoints, isBioEmu2Rollout, parsed.data]);

    const activeTrajectoryLane = useMemo(() => {
        if (bioemu2TrajectoryLanes.length === 0) return null;
        return bioemu2TrajectoryLanes.find((lane) => lane.laneId === activeTrajectoryLaneId) ?? bioemu2TrajectoryLanes[0];
    }, [activeTrajectoryLaneId, bioemu2TrajectoryLanes]);

    useEffect(() => {
        if (bioemu2TrajectoryLanes.length === 0) {
            if (viewerMode !== 'static') setViewerMode('static');
            if (activeTrajectoryLaneId !== null) setActiveTrajectoryLaneId(null);
            if (trajectoryPlaying) setTrajectoryPlaying(false);
            return;
        }
        if (!activeTrajectoryLaneId || !bioemu2TrajectoryLanes.some((lane) => lane.laneId === activeTrajectoryLaneId)) {
            setActiveTrajectoryLaneId(bioemu2TrajectoryLanes[0].laneId);
            setTrajectoryFrameIndex(0);
        }
    }, [activeTrajectoryLaneId, bioemu2TrajectoryLanes, trajectoryPlaying, viewerMode]);

    const activeTrajectoryMdScene = useMemo(() => {
        if (viewerMode !== 'trajectory' || !activeTrajectoryLane) return undefined;
        return buildBioEmu2MDSceneState(
            bioemu2TrajectoryLanes,
            activeTrajectoryLane.laneId,
            trajectoryFrameIndex,
            trajectoryPlaying ? 'playing' : 'paused',
            2 * trajectorySpeed,
        );
    }, [activeTrajectoryLane, bioemu2TrajectoryLanes, trajectoryFrameIndex, trajectoryPlaying, trajectorySpeed, viewerMode]);

    const effectiveTrajectoryMode = viewerMode === 'trajectory' && Boolean(activeTrajectoryMdScene);
    const activeStructureDocumentId = effectiveTrajectoryMode && activeTrajectoryLane
        ? `md:replica:${activeTrajectoryLane.replica}`
        : 'primary';

    const rmsfMetricLayer = useMemo(
        () => buildBioEmu2RmsfMetricLayer(bioemu2RmsfQuery.data, rmsfScope, { documentId: activeStructureDocumentId }),
        [activeStructureDocumentId, bioemu2RmsfQuery.data, rmsfScope],
    );

    const resolveCmArtifactUrl = useCallback(
        (artifactId: string) => (services?.artifactUrl || cmArtifactUrl)(requestId, artifactId),
        [requestId, services?.artifactUrl],
    );

    const syncTrajectoryToCandidate = useCallback((candidateId: string) => {
        for (const lane of bioemu2TrajectoryLanes) {
            const idx = lane.frames.findIndex((frame) => frame.candidateId === candidateId);
            if (idx >= 0) {
                setActiveTrajectoryLaneId(lane.laneId);
                setTrajectoryFrameIndex(idx);
                return;
            }
        }
    }, [bioemu2TrajectoryLanes]);

    const handleViewerModeChange = useCallback((nextMode: BioEmu2ViewerMode) => {
        setViewerMode(nextMode);
        if (nextMode !== 'trajectory') {
            setTrajectoryPlaying(false);
        } else if (selected) {
            syncTrajectoryToCandidate(selected.candidate_id);
        }
    }, [selected, syncTrajectoryToCandidate]);

    const handleTrajectorySelectCandidate = useCallback((candidateId: string) => {
        if (candidateId === selected?.candidate_id) return;
        setSelectedCandidateId(candidateId, { replace: true });
    }, [selected?.candidate_id, setSelectedCandidateId]);

    const handleSelectCandidateFromUi = (candidateId: string) => {
        selectCandidateForStateAnalysis(candidateId);
        if (viewerMode === 'trajectory') {
            setTrajectoryPlaying(false);
            syncTrajectoryToCandidate(candidateId);
        }
    };

    const mergedResidueSelections = useMemo<readonly ResidueRef[]>(() => {
        if (rmsfResidueSelections.length === 0) return stateAnalysisResidueSelections;
        const normalizedRmsf = rmsfResidueSelections.map((ref) => ({
            ...ref,
            documentId: activeStructureDocumentId,
        }));
        if (stateAnalysisResidueSelections.length === 0) return normalizedRmsf;
        return [...stateAnalysisResidueSelections, ...normalizedRmsf];
    }, [activeStructureDocumentId, rmsfResidueSelections, stateAnalysisResidueSelections]);

    const selectedCandidateHumanLabel = useMemo(() => {
        if (!selected) return '';
        return formatCandidateHumanLabel(selected, { multiX0 });
    }, [multiX0, selected]);

    const selectedCandidateMdRoute = useMemo(() => {
        if (!selected) return '';
        try {
            const rawCurrentRoute = `${location.pathname}${location.search}`;
            const normalizedReturnTo = sourceResultReturn(rawCurrentRoute) ?? rawCurrentRoute;
            return buildMolecularDynamicsCmCandidateRoute(requestId, selected.candidate_id, {
                returnTo: normalizedReturnTo,
                label: selectedCandidateHumanLabel || candidateLabel(selected),
            });
        } catch {
            return '';
        }
    }, [location.pathname, location.search, requestId, selected, selectedCandidateHumanLabel]);

    const selectedPropagationMeta = useMemo(() => {
        if (!selected || !isBioEmu2PropagationCoordinate(selected.backend_coordinates)) return null;
        const coords = selected.backend_coordinates as Record<string, unknown>;
        const x0Index = typeof coords.x0_index === 'number' ? coords.x0_index : null;
        const x0List = (parsed.data?.ensemble.propagation as { x0_sources?: Array<Record<string, unknown>> } | undefined)?.x0_sources;
        const matchedX0 = Array.isArray(x0List)
            ? (x0List.find((item) => item.x0_index === x0Index) ?? x0List[0] ?? null)
            : null;
        return {
            x0ArtifactId: (
                (typeof matchedX0?.source_id === 'string' ? matchedX0.source_id : null)
                ?? (typeof coords.x0_artifact_id === 'string' ? coords.x0_artifact_id : null)
                ?? (typeof coords.x0_source_sha256 === 'string' ? coords.x0_source_sha256.slice(0, 12) : null)
            ),
            x0SourceRequestId: (
                (typeof matchedX0?.x0_source_request_id === 'string' ? matchedX0.x0_source_request_id : null)
                ?? (typeof coords.x0_source_request_id === 'string' ? coords.x0_source_request_id : null)
            ),
            x0CandidateId: (
                (typeof matchedX0?.x0_candidate_id === 'string' ? matchedX0.x0_candidate_id : null)
                ?? (typeof coords.x0_candidate_id === 'string' ? coords.x0_candidate_id : null)
            ),
            rolloutStep: (
                typeof coords.step_index === 'number'
                    ? coords.step_index
                    : typeof coords.rollout_step === 'number'
                        ? coords.rollout_step
                        : null
            ),
        };
    }, [parsed.data?.ensemble.propagation, selected]);

    const relatedSourceInfo = useMemo(() => {
        const returnToRaw = new URLSearchParams(location.search).get('return_to');
        const safeReturn = sourceResultReturn(returnToRaw);
        const jobRecord = (job ?? null) as unknown as Record<string, unknown> | null;
        const provenance = jobRecord && typeof jobRecord.provenance === 'object' && jobRecord.provenance !== null
            ? (jobRecord.provenance as Record<string, unknown>)
            : null;
        const sourceStructure = (
            (provenance && typeof provenance.source_structure === 'object' && provenance.source_structure !== null
                ? (provenance.source_structure as Record<string, unknown>)
                : null)
            ?? (job?.source_structure && typeof job.source_structure === 'object'
                ? (job.source_structure as unknown as Record<string, unknown>)
                : null)
        );
        const sourceIdentity = provenance && typeof provenance.source_structure_identity === 'object' && provenance.source_structure_identity !== null
            ? (provenance.source_structure_identity as Record<string, unknown>)
            : null;
        const sourceJobId = (
            (typeof sourceStructure?.job_id === 'string' ? sourceStructure.job_id : null)
            ?? (typeof sourceIdentity?.source_job_id === 'string' ? sourceIdentity.source_job_id : null)
            ?? (typeof jobRecord?.selection_source_job_id === 'string' ? jobRecord.selection_source_job_id : null)
            ?? (typeof job?.source_stage_job_id === 'string' ? job.source_stage_job_id : null)
        );
        const sourceDesignId = typeof sourceStructure?.design_id === 'string' ? sourceStructure.design_id : null;
        const sourceArtifactId = (
            (typeof sourceStructure?.artifact_id === 'string' ? sourceStructure.artifact_id : null)
            ?? (typeof sourceIdentity?.source_artifact_id === 'string' ? sourceIdentity.source_artifact_id : null)
        );
        const sourceModelNumber = (
            (typeof sourceStructure?.model_number === 'number' ? sourceStructure.model_number : null)
            ?? (typeof sourceIdentity?.model_number === 'number' ? sourceIdentity.model_number : null)
        );
        const lineageRootJobId = (
            (typeof job?.lineage_root_job_id === 'string' ? job.lineage_root_job_id : null)
            ?? (typeof sourceIdentity?.lineage_root_job_id === 'string' ? sourceIdentity.lineage_root_job_id : null)
        );
        let route: string | null = null;
        let label = 'Reopen related source';
        if (selectedPropagationMeta?.x0SourceRequestId) {
            const q = new URLSearchParams();
            if (selectedPropagationMeta.x0CandidateId) q.set('cm_candidate_id', selectedPropagationMeta.x0CandidateId);
            const suffix = q.toString() ? `?${q.toString()}` : '';
            route = `/designs/${encodeURIComponent(selectedPropagationMeta.x0SourceRequestId)}${suffix}`;
            label = 'Reopen x0 source';
        } else if (safeReturn) {
            route = safeReturn;
            label = 'Return to source result';
        } else if (sourceJobId && sourceJobId !== requestId) {
            const q = new URLSearchParams();
            if (sourceDesignId) q.set('design_id', sourceDesignId);
            if (sourceArtifactId) q.set('artifact_id', sourceArtifactId);
            if (sourceModelNumber != null) q.set('model_number', String(sourceModelNumber));
            const suffix = q.toString() ? `?${q.toString()}` : '';
            route = `/designs/${encodeURIComponent(sourceJobId)}${suffix}`;
            label = 'Reopen related source';
        }
        return {
            route,
            label,
            sourceJobId,
            sourceDesignId,
            sourceArtifactId,
            sourceModelNumber,
            lineageRootJobId,
        };
    }, [job, location.search, requestId, selectedPropagationMeta]);

    const samplingBasis = useMemo(() => {
        const backend = parsed.data?.ensemble.backend ?? status.data?.backend ?? null;
        if (isBioEmu2Rollout) {
            return {
                kind: 'ordered_rollout_segments',
                label: 'Ordered rollout segments',
                description: 'Sequential rollout steps conditioned on verified starting conformation (x0). Starting state (x0 / step 0) and ordered rollout segments remain distinct from independent ensemble draws.',
            };
        }
        if (isBioEmu2Endpoints) {
            return {
                kind: 'conditional_endpoints',
                label: 'Conditional single-lag endpoints',
                description: 'Independent time-lagged endpoint draws conditioned on verified starting conformation (x0) at fixed Δt. Candidates are not ordered trajectory frames and do not form a continuous timeline.',
            };
        }
        if (backend === 'external_import') {
            return {
                kind: 'static_imported_structure',
                label: 'Static imported structure',
                description: 'Static reference conformation imported without temporal sampling. Candidate order does not imply elapsed simulation time or kinetic drift.',
            };
        }
        return {
            kind: 'independent_draws',
            label: 'Independent ensemble draws',
            description: 'Independent conformational draws rather than a time-resolved molecular dynamics trajectory. Candidate or file order does not imply a simulation timeline.',
        };
    }, [isBioEmu2Endpoints, isBioEmu2Rollout, parsed.data?.ensemble.backend, status.data?.backend]);


    const lifecycle = useMutation({
        mutationFn: async (action: 'cancel' | 'retry') => action === 'cancel'
            ? (services?.cancelRequest || cancelCmRequest)(requestId)
            : (services?.retryRequest || retryCmRequest)(requestId),
        onSuccess: async () => {
            setActionError(null);
            await Promise.all([
                queryClient.invalidateQueries({ queryKey: ['cm-status', requestId] }),
                queryClient.invalidateQueries({ queryKey: ['cm-progress', requestId] }),
                queryClient.invalidateQueries({ queryKey: ['cm-failure-receipts', requestId] }),
            ]);
        },
        onError: (value) => setActionError(cmApiError(value, 'Lifecycle action failed.')),
    });

    const statusLabel = status.data?.status || (status.isLoading ? 'loading' : 'unavailable');
    const statusContractError = status.data && !APPROVED_CM_CONTRACTS.has(status.data.result_contract_id)
        ? 'Typed status returned an unknown result contract. Canonical rendering is disabled.'
        : null;
    const completedCoordinates = progress.data?.progress.completed_coordinates ?? status.data?.progress.completed_coordinates;
    const expectedCoordinates = progress.data?.progress.expected_coordinates ?? status.data?.progress.expected_coordinates;
    const numericProgress = typeof completedCoordinates === 'number' && typeof expectedCoordinates === 'number' && expectedCoordinates > 0
        ? Math.max(0, Math.min(100, completedCoordinates / expectedCoordinates * 100)) : null;
    const currentFailureReceipts = [
        ...(status.data?.failure_receipt ? [{ receipt_id: 'current', sha256: '', payload: status.data.failure_receipt }] : []),
        ...(failures.data || []),
    ];
    const supportRecords = parsed.data ? parsed.data.value.records.filter((record) => record.type === 'support') : [];
    const missingnessRecords = parsed.data ? parsed.data.value.records.filter((record) => record.type === 'missingness') : [];
    const filteredMapRows = structureMap?.rows.filter((row) => mappingFilter === 'all' || (mappingFilter === 'mapped' ? row.status === 'mapped' : row.status !== 'mapped')) || [];
    const projectAdapterId = status.data?.backend === 'confornets'
        ? 'bms.cm.confornets.adapter.v1'
        : status.data?.backend === 'opendde_v2_ensemble'
            ? 'bms.cm.opendde_v2.adapter.v1'
        : status.data?.backend === 'bioemu2_ensemble'
            ? 'bms.cm.bioemu2.adapter.v1'
            : 'bms.cm.protenix_v2.adapter.v1';
    const frustratometerJob: Job = {
        ...(job ?? {
            id: requestId,
            name: title,
            status: statusLabel === 'failed' || statusLabel === 'cancelled' || statusLabel === 'running' || statusLabel === 'queued'
                ? statusLabel
                : 'completed',
            model_id: 'conformational_mapping',
            mode: 'analysis',
            params: { run_frustratometer: !frustratometerSkipped },
            created_at: '',
            design_count: 0,
            output_dir: null,
        }),
        id: status.data?.job_id || job?.id || requestId,
    };

    return (
        <div className="min-h-screen bg-slate-950 p-3 text-slate-200 sm:p-4 lg:p-6" data-bms-cm-viewer="canonical">
            <div className="mx-auto max-w-[1800px] space-y-4">
                <header className="rounded-2xl border border-slate-800 bg-slate-900/80 p-4 sm:p-5">
                    <div className="flex flex-wrap items-start justify-between gap-4">
                        <div><p className="text-xs font-semibold uppercase tracking-[0.18em] text-orange-300">Canonical ensemble lens</p><h1 className="mt-1 text-2xl font-semibold text-white">{title}</h1><p className="mt-1 break-all font-mono text-xs text-slate-500">{requestId}</p></div>
                        <div className="flex flex-wrap items-center gap-2"><button type="button" onClick={() => navigate('/designs')} className="rounded-lg border border-slate-700 px-3 py-2 text-xs hover:border-slate-500">All results</button><button type="button" onClick={() => setAddToProjectOpen(true)} className="rounded-lg border border-orange-500/40 px-3 py-2 text-xs text-orange-200 hover:border-orange-400">Add to Project / Experiment</button><button type="button" onClick={() => navigate('/submit')} className="rounded-lg border border-slate-700 px-3 py-2 text-xs hover:border-slate-500">New request</button><span className={`rounded-full border px-3 py-1.5 text-xs font-medium ${statusLabel === 'completed' ? 'border-emerald-500/40 text-emerald-200' : statusLabel === 'failed' ? 'border-red-500/40 text-red-200' : 'border-slate-700 text-slate-300'}`}>{statusLabel}</span>{['prepared', 'queued', 'running'].includes(statusLabel) && <button type="button" aria-label="Cancel request" disabled={lifecycle.isPending} onClick={() => { if (window.confirm('Cancel this conformational-mapping request?')) lifecycle.mutate('cancel'); }} className="rounded-lg border border-red-500/40 px-3 py-2 text-xs text-red-200 disabled:opacity-40">Cancel request</button>}{status.data?.retry_eligible && <button type="button" aria-label="Retry request" disabled={lifecycle.isPending} onClick={() => lifecycle.mutate('retry')} className="rounded-lg border border-blue-500/40 px-3 py-2 text-xs text-blue-200 disabled:opacity-40">Retry request</button>}</div>
                    </div>
                    {isBioEmu2Propagation ? (
                        <p
                            data-cm-propagation-banner="true"
                            data-cm-propagation-mode={bioemu2PropagationMode ?? undefined}
                            className="mt-4 rounded-lg border border-indigo-400/30 bg-indigo-500/10 p-3 text-xs leading-5 text-indigo-100"
                        >
                            {isBioEmu2Endpoints
                                ? `Independent time-lagged BioEmu2 endpoints conditioned on verified starting structures (x0) at ${bioemu2LagTimeNs !== null ? `Δt = ${formatPropagationTimeNs(bioemu2LagTimeNs)} ns` : 'fixed lag time Δt'}. Each candidate is an independent single-lag endpoint sample rather than an ordered sequential rollout step.`
                                : `Ordered sequential BioEmu2 rollout steps conditioned on verified starting structures (x0) at ${bioemu2LagTimeNs !== null ? `Δt = ${formatPropagationTimeNs(bioemu2LagTimeNs)} ns` : 'fixed lag time Δt'} per step. Rollout lanes preserve sequential step order independently; convergence diagnostics are reported from BioModStack Stats Toolkit when available.`}
                        </p>
                    ) : (
                        <p className="mt-4 rounded-lg border border-sky-500/20 bg-sky-500/5 p-3 text-xs leading-5 text-sky-100">{CM_SCIENTIFIC_LIMIT}</p>
                    )}
                    <section
                        data-bms-cm-sampling-provenance="true"
                        data-cm-sampling-basis={samplingBasis.kind}
                        aria-label="Sampling basis and source provenance"
                        className={`mt-3 ${BMS_PANEL_SURFACE_SOFT} space-y-1.5 p-3 text-xs text-content`}
                    >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <div>
                                <span className="font-semibold text-content">Sampling basis: {samplingBasis.label}</span>
                                <span className="ml-2 text-content-secondary">{samplingBasis.description}</span>
                            </div>
                            {relatedSourceInfo.route && (
                                <button
                                    type="button"
                                    data-testid="cm-reopen-related-source"
                                    onClick={() => navigate(relatedSourceInfo.route!)}
                                    className={`${BMS_CONTROL} px-2.5 py-1 text-xs text-content hover:border-border-primary`}
                                >
                                    {relatedSourceInfo.label}
                                </button>
                            )}
                        </div>
                        {(relatedSourceInfo.sourceJobId || selectedPropagationMeta?.x0ArtifactId) && (
                            <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-content-secondary">
                                {relatedSourceInfo.sourceJobId && (
                                    <span>
                                        Intended parent source: job <span className="font-mono">{relatedSourceInfo.sourceJobId}</span>
                                        {relatedSourceInfo.sourceArtifactId ? ` · artifact ${relatedSourceInfo.sourceArtifactId}` : ''}
                                        {relatedSourceInfo.sourceModelNumber != null ? ` · model ${relatedSourceInfo.sourceModelNumber}` : ''}
                                        {relatedSourceInfo.lineageRootJobId ? ` · lineage ${relatedSourceInfo.lineageRootJobId}` : ''}
                                    </span>
                                )}
                                {selectedPropagationMeta?.x0ArtifactId && (
                                    <span>
                                        Starting conformation (x0 / step 0): <span className="font-mono">{selectedPropagationMeta.x0ArtifactId}</span>
                                        {selectedPropagationMeta.rolloutStep != null ? ` · rollout step ${selectedPropagationMeta.rolloutStep}` : ''}
                                    </span>
                                )}
                            </div>
                        )}
                    </section>
                    {receipt && <div className="mt-3 rounded-xl border border-emerald-500/20 bg-emerald-500/5 p-3"><div className="text-xs font-semibold text-emerald-200">Authenticated submission receipt</div><div className="mt-2 grid gap-2 text-[11px] sm:grid-cols-2 lg:grid-cols-4"><div>Backend: <span className="font-mono text-slate-300">{receipt.backend}</span></div><div>Cardinality: <span className="text-slate-300">{receipt.expected_cardinality}</span></div><div title={receipt.request_sha256}>Request: <span className="font-mono text-slate-300">{shortHash(receipt.request_sha256)}</span></div><div title={receipt.coordinate_plan_sha256}>Coordinate plan: <span className="font-mono text-slate-300">{shortHash(receipt.coordinate_plan_sha256)}</span></div></div></div>}
                    {(status.isError || actionError || statusContractError) && <div role="alert" className="mt-3 rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-200">{actionError || statusContractError || cmApiError(status.error, 'Unable to open this authenticated typed request.')}</div>}
                </header>

                <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4" aria-labelledby="cm-lifecycle-heading">
                    <div className="flex flex-wrap items-center justify-between gap-3"><h2 id="cm-lifecycle-heading" className="font-semibold text-white">Lifecycle, progress, and diagnostics</h2><div className="flex flex-wrap gap-2">{(['progress', 'logs', 'failures'] as LifecycleTab[]).map((tab) => <button type="button" key={tab} aria-pressed={lifecycleTab === tab} onClick={() => setLifecycleTab(tab)} className={tabClass(lifecycleTab === tab)}>{tab === 'failures' ? `Failure receipts (${currentFailureReceipts.length})` : tab[0].toUpperCase() + tab.slice(1)}</button>)}</div></div>
                    {numericProgress != null && <div className="mt-4"><div className="mb-1 flex justify-between text-xs text-slate-400"><span>{String(progress.data?.progress.phase || status.data?.progress.phase || 'processing')}</span><span>{String(completedCoordinates)}/{String(expectedCoordinates)} coordinates</span></div><div className="h-2 overflow-hidden rounded-full bg-slate-800"><div className="h-full rounded-full bg-orange-500 transition-all" style={{ width: `${numericProgress}%` }} /></div></div>}
                    <div className="mt-4">
                        {lifecycleTab === 'progress' && <div className="grid gap-3 lg:grid-cols-2"><div><div className="mb-1 text-xs font-medium text-slate-400">Typed request progress</div>{json(progress.data?.progress || status.data?.progress || {})}</div><div><div className="mb-1 text-xs font-medium text-slate-400">Scheduler projection</div>{json({ job_status: status.data?.job_status, job_stage: progress.data?.job_stage, job_progress: progress.data?.job_progress, retry_eligible: status.data?.retry_eligible })}</div></div>}
                        {lifecycleTab === 'logs' && (logs.data ? <div className="grid gap-3 xl:grid-cols-3">{([['Command output', logs.data.command_log], ['Command errors', logs.data.command_err], ['Nextflow log', logs.data.nextflow_log]] as const).map(([label, value]) => <div key={label}><div className="mb-1 text-xs font-medium text-slate-400">{label}</div><pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-slate-950 p-3 font-mono text-[11px] text-slate-400">{value || 'No log content recorded.'}</pre></div>)}</div> : <p className="text-sm text-slate-500">{logs.isError ? cmApiError(logs.error, 'Job diagnostics are unavailable.') : 'Loading durable job diagnostics…'}</p>)}
                        {lifecycleTab === 'failures' && (failures.isError ? <div role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-200"><div className="font-medium">Unable to retrieve failure receipts</div><div className="mt-1 text-xs">{cmApiError(failures.error, 'The durable receipt store could not be read.')}</div></div> : currentFailureReceipts.length ? <div className="space-y-3">{currentFailureReceipts.map((item, index) => <details key={`${item.receipt_id}:${index}`} className="rounded-lg border border-red-500/20 bg-red-500/5 p-3"><summary className="cursor-pointer text-xs font-medium text-red-200">{item.receipt_id}{item.sha256 ? ` · ${shortHash(item.sha256)}` : ''}</summary><div className="mt-2">{json(item.payload)}</div></details>)}</div> : <p className="text-sm text-slate-500">No failure receipt is recorded for this request.</p>)}
                    </div>
                </section>

                {status.data?.status === 'completed' && !statusContractError && results.isLoading && <div className="rounded-xl border border-slate-800 p-5 text-sm text-slate-400">Loading and validating canonical Phase 11 records…</div>}
                {(results.isError || parsed.error) && <div role="alert" className="rounded-xl border border-red-500/30 bg-red-500/10 p-4 text-red-200"><div className="font-semibold">Canonical result validation failed closed</div><p className="mt-1 text-sm">{parsed.error || cmApiError(results.error, 'Results could not be loaded through the approved contract.')}</p></div>}
                {!statusContractError && parsed.data && parsed.data.candidates.length === 0 && <div role="alert" className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-4 text-amber-100"><div className="font-semibold">No canonical structural candidates were published</div><p className="mt-1 text-sm">This completed request has no governed candidate structure to display or overlay.</p></div>}

                {[['Analysis page', analysisPage], ['Structure-map page', structureMapPage]].map(([label, query]) => typeof query !== 'string' && query.isError && <div role="alert" key={String(label)}>{String(label)} unavailable: {cmApiError(query.error, 'Scientific section could not be read.')}</div>)}
                {parsed.data?.analysisError && <div role="alert">Analysis unavailable: {parsed.data.analysisError}</div>}
                {parsed.data?.bioemu2MdsError && <div role="alert">BioEmu2 MDS unavailable: {parsed.data.bioemu2MdsError}</div>}
                {parsed.data?.bioemu2ConvergenceError && <div role="alert">BioEmu2 rollout convergence unavailable: {parsed.data.bioemu2ConvergenceError}</div>}
                {results.data?.section_errors?.map((error) => <div role="alert" key={`${error.type}:${error.key}`}>Unavailable {error.type} · {error.key}: {error.detail}</div>)}
                {exactCandidateId && parsed.data && !selected && <div role="alert">The exact requested candidate is unavailable. No alternative candidate was selected.</div>}
                {stateAnalysisSummaryError && <StateLandscapeStatusAlert error={stateAnalysisSummaryError} />}
                    {(detailTab === 'state-analysis' || !parsed.data) && stateAnalysisSummaryParsed.data && <StateLandscapeWorkspacePanel
                        summary={stateAnalysisSummaryParsed.data}
                        page={stateAnalysisPage.isError || stateAnalysisPageParsed.error ? null : stateAnalysisRows}
                        selectedPairId={selectedPairId}
                        selectedStateRowKey={selectedStateRowKey}
                        selectedMetric={selectedStateMetric}
                        inspectorMinimized={stateInspectorMinimized}
                        loading={stateAnalysisPage.isLoading}
                        error={stateAnalysisPageParsed.error || (stateAnalysisPage.isError ? cmApiError(stateAnalysisPage.error, 'Bounded state-analysis rows are unavailable.') : null)}
                        residueSelectionReason={stateResidueSelectionReason}
                        onSelectPair={(pairId) => {
                            const next = selectStateLandscapeWorkspacePair({ selectedPairId, selectedStateRowKey, pageOffset: stateAnalysisOffset }, pairId);
                            setSelectedPairId(next.selectedPairId);
                            setSelectedStateRowKey(next.selectedStateRowKey);
                            setStateAnalysisOffset(next.pageOffset);
                            setStateAnalysisRows(null);
                            setStateAnalysisResidueSelections([]);
                            setPendingStateResidue(null);
                            setStateResidueSelectionReason(null);
                        }}
                        onSelectRow={(row) => {
                            setSelectedStateRowKey(stateLandscapeRowKey(row));
                            clearStateAnalysisResidueSelection(row.candidate_a_id);
                            setPendingStateResidue({ candidateId: row.candidate_a_id, row });
                            setSelectedCandidateId(row.candidate_a_id);
                        }}
                        onInspectCandidate={selectCandidateForStateAnalysis}
                        onSelectMetric={setSelectedStateMetric}
                        onToggleInspector={() => setStateInspectorMinimized((current) => !current)}
                        onLoadMore={() => { if (stateAnalysisRows?.next_offset != null) setStateAnalysisOffset(stateAnalysisRows.next_offset); }}
                    />}
                {!statusContractError && frustratometerSkipped && (
                    <div role="status" data-cm-frustratometer-status="skipped" className="rounded-xl border border-slate-700 bg-slate-900/80 p-3 text-xs text-slate-200">
                        <span className="font-semibold text-white">PyTorch Frustratometer skipped for this run</span>
                        <span className="ml-2 text-slate-400">Ensemble candidates, 3D structures, and native confidence metadata remain available.</span>
                    </div>
                )}
                {!statusContractError && isPartialFrustratometer && frustratometerSummary && (
                    <div role="status" data-cm-frustratometer-status="partial" className="rounded-xl border border-cyan-500/30 bg-cyan-500/10 p-3 text-xs text-cyan-100">
                        <span className="font-semibold text-white">PyTorch Frustratometer scored {frustratometerSummary.scored_candidate_ids.length} of {frustratometerSummary.total_candidates} candidates</span>
                        <span className="ml-2 text-cyan-200/80">Selection mode: {frustratometerSummary.selection_mode}{frustratometerSummary.max_candidates != null ? ` (max ${frustratometerSummary.max_candidates})` : ''}{frustratometerSummary.exclude_physicality_rejected ? ' · physicality-rejected frames excluded' : ''}. Skipped candidates display an explicit unscored state in the Frustratometer view.</span>
                    </div>
                )}
                {!statusContractError && <>
                    <nav className="flex flex-wrap gap-2 rounded-2xl border border-slate-800 bg-slate-900/70 p-3" aria-label="Workflow model data views">
                        <button type="button" aria-pressed={effectiveModelDataView === 'producer'} onClick={() => setModelDataView('producer')} className={tabClass(effectiveModelDataView === 'producer')}>{producerModelLabel} data</button>
                        {frustratometerSkipped ? (
                            <button type="button" disabled aria-disabled="true" data-cm-frustratometer-view="skipped" title="PyTorch Frustratometer skipped for this run" className="cursor-not-allowed rounded-lg border border-slate-800 px-3 py-2 text-xs font-medium text-slate-500 opacity-50">PyTorch Frustratometer (skipped)</button>
                        ) : (hasFrustratometerData || hasFrustratometerJob) && (
                            <button type="button" aria-pressed={effectiveModelDataView === 'pytorch_frustratometer'} onClick={() => setModelDataView('pytorch_frustratometer')} className={tabClass(effectiveModelDataView === 'pytorch_frustratometer')}>PyTorch Frustratometer data</button>
                        )}
                    </nav>
                    {effectiveModelDataView === 'pytorch_frustratometer' && selectedCandidateUnscored && selected && frustratometerSummary && (
                        <section role="status" data-cm-frustratometer-unscored="true" className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5">
                            <h2 className="text-base font-semibold text-white">Candidate not scored by PyTorch Frustratometer</h2>
                            <p className="mt-2 text-sm text-slate-300" title={selected.candidate_id}>
                                {formatCandidateHumanLabel(selected, { multiX0, includeTarget: true })} was skipped under the PyTorch Frustratometer candidate cap ({frustratometerSummary.scored_candidate_ids.length} of {frustratometerSummary.total_candidates} candidates scored).
                            </p>
                            <div className="mt-4 flex flex-wrap items-center gap-2">
                                {frustratometerSummary.scored_candidate_ids.map((candidateId) => {
                                    const scoredCand = candidateById.get(candidateId);
                                    const scoredLabel = scoredCand ? formatCandidateHumanLabel(scoredCand, { multiX0 }) : candidateId;
                                    return (
                                        <button
                                            key={candidateId}
                                            type="button"
                                            title={candidateId}
                                            onClick={() => openScoredCandidateFrustratometer(candidateId)}
                                            className="rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-3 py-1.5 text-xs text-cyan-100 hover:border-cyan-400"
                                        >
                                            Inspect scored: {scoredLabel}
                                        </button>
                                    );
                                })}
                                <button
                                    type="button"
                                    onClick={() => setModelDataView('producer')}
                                    className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-200 hover:border-slate-500"
                                >
                                    Back to {producerModelLabel} data
                                </button>
                            </div>
                        </section>
                    )}
                    {effectiveModelDataView === 'pytorch_frustratometer' && hasFrustratometerJob && selectedCandidateScored && (
                        <FrustraWorkbench
                            job={frustratometerJob}
                            onBack={() => setModelDataView('producer')}
                            backLabel={`${producerModelLabel} data`}
                            onOpenJob={(jobId) => { const next = new URLSearchParams(location.search); next.delete('cm_candidate_id'); next.delete('frustratometer_candidate'); next.delete('result_model'); const encoded = next.toString(); navigate(`/designs/${jobId}${encoded ? `?${encoded}` : ''}`); }}
                        />
                    )}
                </>}
                {!statusContractError && parsed.data && selected && selectedArtifact && <>
                    {effectiveModelDataView === 'producer' && <>
                    <section className="grid gap-4 xl:grid-cols-[360px_minmax(0,1fr)]">
                        <aside className="max-h-[760px] overflow-auto rounded-2xl border border-slate-800 bg-slate-900/70 p-3" aria-label={isBioEmu2Rollout ? 'Canonical sequential rollout conformations in API order' : isBioEmu2Endpoints ? 'Canonical time-lagged endpoints in API order' : 'Canonical structural hypotheses in API order'}><div className="sticky top-0 z-10 mb-2 bg-slate-900 pb-2"><h2 className="text-sm font-semibold text-white">{isBioEmu2Rollout ? 'Sequential rollout conformations in API order' : isBioEmu2Endpoints ? 'Time-lagged endpoints in API order' : 'Structural hypotheses in API order'}</h2><p className="mt-1 text-[11px] text-slate-500">{isBioEmu2Rollout ? 'Choose the primary ordered sequential rollout step conformation, then compare immutable alternative conformations as overlays.' : isBioEmu2Endpoints ? 'Choose the primary independent time-lagged endpoint conformation, then compare immutable alternative endpoint conformations as overlays.' : 'Choose the primary coordinate set, then compare immutable alternative candidate coordinates as overlays. These are predicted hypotheses, not time-resolved sampling or state populations.'}</p></div>{parsed.data.candidates.map((candidate, index) => { const isPrimary = candidate.candidate_id === selected.candidate_id; const header = formatCandidateCardHeader(candidate, index, { multiX0 }); return <div key={candidate.candidate_id} data-cm-candidate-card={candidate.candidate_id} className={`mb-2 rounded-lg border p-2 ${isPrimary ? 'border-orange-400/60 bg-orange-500/10' : 'border-slate-800'}`}><button type="button" title={candidate.candidate_id} onClick={() => handleSelectCandidateFromUi(candidate.candidate_id)} className="w-full text-left"><div className="flex flex-wrap items-center justify-between gap-1"><span className="text-xs font-medium text-white">{header.title}</span>{isPrimary && <span className="rounded border border-orange-400/50 bg-orange-500/20 px-1.5 py-0.5 text-[10px] font-medium text-orange-200">{isBioEmu2Rollout ? 'Primary step' : isBioEmu2Endpoints ? 'Primary endpoint' : 'Primary'}</span>}</div><div className="mt-0.5 text-[11px] leading-4 text-slate-400">{header.subtitle}</div><div className="mt-1.5 flex flex-wrap gap-1">{(parsed.data!.ensemble.backend === 'bioemu2_ensemble' || candidate.physicality) && <CandidatePhysicalityBadge physicality={candidate.physicality} />}{isPartialFrustratometer && (scoredCandidateIdSet.has(candidate.candidate_id) ? <span data-cm-candidate-frustra="scored" className="inline-block rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] text-emerald-200">Frustratometer scored</span> : <span data-cm-candidate-frustra="unscored" className="inline-block rounded border border-slate-700 bg-slate-800/70 px-1.5 py-0.5 text-[10px] text-slate-400">Unscored (Frustratometer skipped)</span>)}</div></button><label className="mt-2 flex items-center gap-2 text-[11px] text-slate-400"><input type="checkbox" checked={overlayIds.includes(candidate.candidate_id)} disabled={isPrimary || (!overlayIds.includes(candidate.candidate_id) && overlayIds.length >= 5)} onChange={(event) => setOverlayIds((current) => event.target.checked ? [...current, candidate.candidate_id] : current.filter((id) => id !== candidate.candidate_id))} />Compare as structural overlay</label></div>; })}</aside>
                        <div className="space-y-3">
                            <section
                                ref={viewerShellRef}
                                data-cm-viewer-fullscreen={isViewerFullscreen ? 'true' : 'false'}
                                className={`overflow-hidden rounded-2xl border border-slate-800 bg-slate-900/70 ${isViewerFullscreen ? 'flex h-full min-h-0 flex-col rounded-none border-0 bg-slate-950 p-4 md:p-6' : 'min-h-[720px]'}`}
                            >
                                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 p-3">
                                    <div>
                                        <span className="text-sm font-medium text-white">{isBioEmu2Rollout ? 'Primary sequential rollout step' : isBioEmu2Endpoints ? 'Primary time-lagged endpoint' : 'Primary structural hypothesis'}</span>
                                        <span className="ml-2 text-xs text-slate-500">{overlays.length ? `${overlays.length} immutable alternative coordinate overlay${overlays.length === 1 ? '' : 's'}` : 'no alternative selected'}</span>
                                        <p className="mt-1 text-[11px] text-slate-500">{isBioEmu2Rollout ? 'Overlay visibility compares registered sequential rollout conformations in 3D only.' : isBioEmu2Endpoints ? 'Overlay visibility compares registered independent time-lagged endpoints in 3D only.' : 'Overlay visibility compares registered candidate coordinates only; it does not estimate conformer populations, kinetics, thermodynamics, or trajectories.'}</p>
                                    </div>
                                    <div className="flex flex-wrap items-center gap-2">
                                        {rmsfMetricLayer && (
                                            <button
                                                type="button"
                                                data-testid="bioemu2-color-by-rmsf-toggle"
                                                aria-pressed={colorByRmsf}
                                                onClick={() => setColorByRmsf((current) => !current)}
                                                className={`rounded border px-3 py-1.5 text-xs font-medium transition ${
                                                    colorByRmsf
                                                        ? 'border-amber-400/70 bg-amber-500/20 text-amber-100'
                                                        : 'border-slate-700 bg-slate-950/60 text-slate-200 hover:border-amber-400/60'
                                                }`}
                                                title="Color 3D backbone by Kabsch CA-aligned per-residue RMSF (blue rigid -> red mobile)"
                                            >
                                                {colorByRmsf ? 'CA-RMSF colors: On' : 'Color by CA-RMSF'}
                                            </button>
                                        )}
                                        {selectedCandidateMdRoute && (
                                            <button
                                                type="button"
                                                data-testid="cm-run-in-gromacs-md"
                                                onClick={() => navigate(selectedCandidateMdRoute)}
                                                className="rounded border border-emerald-500/50 bg-emerald-500/15 px-3 py-1.5 text-xs font-medium text-emerald-100 hover:border-emerald-400 hover:bg-emerald-500/25"
                                                title={`Launch GROMACS Molecular Dynamics from pinned conformer ${selectedCandidateHumanLabel || selected.candidate_id}`}
                                            >
                                                Run in GROMACS MD
                                            </button>
                                        )}
                                        <button type="button" onClick={() => void toggleViewerFullscreen()} className="rounded border border-slate-700 px-3 py-1.5 text-xs text-slate-200 hover:border-orange-400" title={isViewerFullscreen ? 'Exit fullscreen' : 'Open fullscreen'}>{isViewerFullscreen ? 'Exit fullscreen' : 'Fullscreen'}</button>
                                    </div>
                                </div>
                                {bioemu2TrajectoryLanes.length > 0 && (
                                    <div className="border-b border-slate-800 bg-slate-950/50 px-3 py-2">
                                        <BioEmu2TrajectoryControls
                                            lanes={bioemu2TrajectoryLanes}
                                            mode={viewerMode}
                                            onModeChange={handleViewerModeChange}
                                            activeLaneId={activeTrajectoryLane?.laneId ?? null}
                                            onLaneChange={(laneId) => {
                                                setActiveTrajectoryLaneId(laneId);
                                                setTrajectoryFrameIndex(0);
                                            }}
                                            frameIndex={trajectoryFrameIndex}
                                            onFrameIndexChange={setTrajectoryFrameIndex}
                                            isPlaying={trajectoryPlaying}
                                            onPlayingChange={setTrajectoryPlaying}
                                            speed={trajectorySpeed}
                                            onSpeedChange={setTrajectorySpeed}
                                            loop={trajectoryLoop}
                                            onLoopChange={setTrajectoryLoop}
                                            controller={sceneController}
                                            onSelectCandidate={handleTrajectorySelectCandidate}
                                        />
                                    </div>
                                )}
                                <div className={`min-h-0 ${isViewerFullscreen ? 'flex-1' : 'h-[680px]'}`}>
                                    <Workbench
                                        mode="standard"
                                        structureUrl={effectiveTrajectoryMode ? undefined : resolveCmArtifactUrl(selectedArtifact.artifact_id)}
                                        format="cif"
                                        height="100%"
                                        label={effectiveTrajectoryMode && activeTrajectoryLane ? activeTrajectoryLane.label : candidateLabel(selected)}
                                        overlayStructures={effectiveTrajectoryMode ? EMPTY_OVERLAY_STRUCTURES : overlays}
                                        structureDocumentId={activeStructureDocumentId}
                                        molecularDynamics={effectiveTrajectoryMode ? activeTrajectoryMdScene : undefined}
                                        resolveArtifactUrl={bioemu2TrajectoryLanes.length > 0 ? resolveCmArtifactUrl : undefined}
                                        onSceneControllerChange={setSceneController}
                                        metricLayers={colorByRmsf && rmsfMetricLayer ? [rmsfMetricLayer] : EMPTY_METRIC_LAYERS}
                                        activeMetricId={colorByRmsf && rmsfMetricLayer ? rmsfMetricLayer.descriptor.id : undefined}
                                        showMetricWorkbench={false}
                                        showSequenceTrack={false}
                                        showComplexWorkbench={false}
                                        showM6Workbench={false}
                                        showMeasurements={false}
                                        residueSelections={mergedResidueSelections}
                                    />
                                </div>
                            </section>
                            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3 text-xs">
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                    <div className="font-medium text-white">Backend coordinates</div>
                                    {(parsed.data.ensemble.backend === 'bioemu2_ensemble' || selected.physicality) && (
                                        <div className="flex flex-wrap items-center gap-2">
                                            <CandidatePhysicalityBadge physicality={selected.physicality} />
                                            {selected.physicality?.mode && <span className="font-mono text-[10px] text-slate-500">mode {selected.physicality.mode}</span>}
                                        </div>
                                    )}
                                </div>
                                <p className="mt-1 break-words text-slate-400">{formatCoordinate(selected.backend_coordinates)}</p>
                            </div>
                        </div>
                    </section>

                    <nav className="flex flex-wrap gap-2 rounded-2xl border border-slate-800 bg-slate-900/70 p-3" aria-label="Conformational mapping result lenses">{stateLandscapeWorkspaceTabs(stateLandscapeWorkspaceEnabled(stateAnalysisSummaryParsed.data)).map((tab) => <button type="button" key={tab} aria-pressed={detailTab === tab} onClick={() => setDetailTab(tab)} className={tabClass(detailTab === tab)}>{tab === 'mapping' ? 'Residue mapping' : tab === 'state-analysis' ? 'State analysis' : tab[0].toUpperCase() + tab.slice(1)}</button>)}</nav>

                    {detailTab === 'ensemble' && parsed.data.ensemble.backend === 'confornets' && cmJobId && (
                        <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4" aria-label="ConforNets MDS embedding">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                                <div>
                                    <h2 className="font-semibold text-white">ConforNets pairwise RMSD MDS embedding</h2>
                                    <p className="mt-1 text-xs text-slate-400">2D classical MDS over pairwise conformer RMSD via BioModStack Stats Toolkit.</p>
                                </div>
                                <div className="flex flex-wrap items-center gap-2 text-xs has-[[data-inline-stats-panel=true]]:w-full">
                                    {confornetsMdsQuery.data?.stale && <span data-stats-stale="true" className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 font-medium text-amber-300">Stale</span>}
                                    {(confornetsMdsQuery.data?.status === 'unavailable' || confornetsMdsQuery.data?.reason === 'stats_toolkit_unavailable') && <span role="status" data-stats-unavailable="true" className="rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 font-medium text-rose-300">Stats unavailable</span>}
                                    {confornetsMdsQuery.data?.status === 'not_computed' && <span role="status" data-stats-not-computed="true" className="rounded border border-slate-500/40 bg-slate-500/15 px-1.5 py-0.5 font-medium text-slate-300">Not computed</span>}
                                    {confornetsMdsQuery.data?.stats_run?.run_id && (
                                        <a href={`${mountedApplicationBase()}stats?run_id=${encodeURIComponent(String(confornetsMdsQuery.data.stats_run.run_id))}`} data-open-in-stats="true" className="rounded border border-sky-400/40 bg-sky-500/10 px-2 py-1 text-xs text-sky-200 underline hover:bg-sky-500/20">Open in Stats</a>
                                    )}
                                    {confornetsMdsQuery.data?.stats_run?.run_id && (
                                        <InlineStatsToolkitEmbed
                                            runId={String(confornetsMdsQuery.data.stats_run.run_id)}
                                            title="ConforNets MDS embedding in Stats Toolkit"
                                        />
                                    )}
                                    <button type="button" disabled={recomputeConfornetsMds.isPending} onClick={() => recomputeConfornetsMds.mutate()} className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-200 hover:border-orange-400 disabled:opacity-50">
                                        {recomputeConfornetsMds.isPending ? 'Computing…' : confornetsMdsQuery.data?.status === 'not_computed' ? 'Compute' : 'Recompute'}
                                    </button>
                                </div>
                            </div>
                            {confornetsMdsQuery.data?.result?.coordinates?.length ? (
                                <div className="mt-3 grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-4">
                                    {confornetsMdsQuery.data.result.coordinates.map((pt) => (
                                        <div key={pt.sample_id} className="rounded border border-slate-800 bg-slate-950/50 p-2 font-mono">
                                            <div className="text-slate-400">{pt.sample_id}</div>
                                            <div className="mt-0.5 text-slate-100">MDS1 {pt.x.toFixed(3)} · MDS2 {pt.y.toFixed(3)}</div>
                                        </div>
                                    ))}
                                </div>
                            ) : (
                                <p className="mt-2 text-xs text-slate-500">
                                    {confornetsMdsQuery.data?.status === 'unavailable' ? 'Stats Toolkit unreachable; pairwise RMSD artifacts remain available.' : confornetsMdsQuery.data?.status === 'not_computed' ? 'MDS coordinates not computed yet — click Compute to run.' : 'No pairwise RMSD matrix with ≥3 samples recorded for this run.'}
                                </p>
                            )}
                        </section>
                    )}
                    {detailTab === 'ensemble' && (isBioEmu2Propagation || parsed.data.bioemu2Convergence) && (
                        <BioEmu2PropagationPanel
                            requestId={requestId}
                            ensemble={parsed.data.ensemble}
                            candidates={parsed.data.candidates}
                            artifacts={parsed.data.value.artifacts}
                            artifactUrl={services?.artifactUrl || cmArtifactUrl}
                            selectedCandidateId={selected.candidate_id}
                            onSelectCandidate={handleSelectCandidateFromUi}
                            onJumpToViewer={scrollToViewer}
                            convergence={parsed.data.bioemu2Convergence}
                        />
                    )}
                    {detailTab === 'ensemble' && isBioEmu2Backend && (
                        <BioEmu2RmsfPanel
                            rmsf={bioemu2RmsfQuery.data}
                            loading={bioemu2RmsfQuery.isLoading}
                            error={bioemu2RmsfQuery.isError ? cmApiError(bioemu2RmsfQuery.error, 'Per-residue CA-RMSF is unavailable.') : null}
                            documentId={activeStructureDocumentId}
                            scope={rmsfScope}
                            onScopeChange={setRmsfScope}
                            colorByRmsf={colorByRmsf}
                            onColorByRmsfChange={setColorByRmsf}
                            selectedResidues={rmsfResidueSelections}
                            onSelectResidues={(residues) => {
                                setStateAnalysisResidueSelections([]);
                                setRmsfResidueSelections(residues);
                                if (residues.length > 0) scrollToViewer();
                            }}
                            jsonDownloadUrl={cmBioEmu2RmsfUrl(requestId, 'json')}
                            csvDownloadUrl={cmBioEmu2RmsfUrl(requestId, 'csv')}
                        />
                    )}
                    {detailTab === 'ensemble' && parsed.data.bioemu2Mds && (() => {
                        const mds = parsed.data.bioemu2Mds;
                        const hasToolkitRun = Boolean(mds.stats_run?.run_id);
                        const clusterDisplay = resolveBioEmu2MdsClusterDisplay(mds);
                        const clusterCount = clusterDisplay.clusterCount;
                        const silhouetteValue = clusterDisplay.silhouette;
                        const medoids = clusterDisplay.medoids;
                        const clusterSizesEntries = clusterDisplay.clusterSizes;
                        const unavailableMessage = mds.reason === 'insufficient_candidates'
                            ? `2D MDS and clustering require at least ${mds.minimum_candidates ?? 3} candidates (${mds.candidate_ids.length} published). Raw pairwise CA-RMSD artifacts and candidate structures remain available.`
                            : mds.reason === 'exceeds_toolkit_limit'
                                ? `2D MDS and clustering support at most ${mds.maximum_candidates ?? 1000} candidates (${mds.candidate_ids.length} published). Raw pairwise CA-RMSD artifacts and candidate structures remain available.`
                                : mds.reason === 'stats_toolkit_unavailable'
                                    ? 'Stats service was unreachable for this BioEmu2 MDS request (stats_toolkit_unavailable). Raw pairwise CA-RMSD artifacts and candidate structures remain available.'
                                    : `BioEmu2 MDS is unavailable${mds.reason ? ` (${mds.reason})` : ''}. Raw pairwise CA-RMSD artifacts and candidate structures remain available.`;
                        return (
                            <section
                                className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4"
                                aria-label="BioEmu2 pairwise CA-RMSD MDS and clustering"
                                data-cm-bioemu2-mds={mds.status}
                                data-cm-bioemu2-mds-reason={mds.reason ?? undefined}
                            >
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                    <div>
                                        <h2 className="font-semibold text-white">BioEmu2 pairwise CA-RMSD MDS and clustering</h2>
                                        <p className="mt-1 text-xs text-slate-400">
                                            {hasToolkitRun
                                                ? 'Controller-computed 2D MDS and hierarchical clustering via BioModStack Stats Toolkit.'
                                                : 'Pairwise CA-RMSD 2D MDS and clustering summary.'}
                                        </p>
                                    </div>
                                    <div className="flex flex-wrap items-center gap-2 text-xs has-[[data-inline-stats-panel=true]]:w-full">
                                        {mds.stale && <span data-stats-stale="true" className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 font-medium text-amber-300">Stale</span>}
                                        {mds.status === 'available' && <span data-cm-bioemu2-mds-status="available" className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 font-medium text-emerald-200">Status: available</span>}
                                        {mds.status === 'unavailable' && (
                                            <span
                                                role="status"
                                                data-stats-unavailable={mds.reason === 'stats_toolkit_unavailable' ? 'true' : undefined}
                                                data-cm-bioemu2-mds-status="unavailable"
                                                className="rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 font-medium text-rose-300"
                                            >
                                                {mds.reason === 'insufficient_candidates'
                                                    ? 'Insufficient candidates'
                                                    : mds.reason === 'exceeds_toolkit_limit'
                                                        ? 'Exceeds candidate limit'
                                                        : mds.reason === 'stats_toolkit_unavailable'
                                                            ? 'Stats unavailable'
                                                            : 'MDS unavailable'}
                                            </span>
                                        )}
                                        {mds.status === 'failed' && <span role="status" data-cm-bioemu2-mds-status="failed" className="rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 font-medium text-rose-300">MDS failed</span>}
                                        {mds.status === 'not_computed' && <span role="status" data-stats-not-computed="true" data-cm-bioemu2-mds-status="not_computed" className="rounded border border-slate-500/40 bg-slate-500/15 px-1.5 py-0.5 font-medium text-slate-300">Not computed</span>}
                                        {hasToolkitRun && (
                                            <a
                                                href={`${mountedApplicationBase()}stats?run_id=${encodeURIComponent(mds.stats_run!.run_id)}`}
                                                data-open-in-stats="true"
                                                className="rounded border border-sky-400/40 bg-sky-500/10 px-2 py-1 text-xs text-sky-200 underline hover:bg-sky-500/20"
                                            >
                                                Open in Stats
                                            </a>
                                        )}
                                        {hasToolkitRun && (
                                            <InlineStatsToolkitEmbed
                                                runId={mds.stats_run!.run_id}
                                                title="BioEmu2 ensemble MDS in Stats Toolkit"
                                            />
                                        )}
                                    </div>
                                </div>
                                {mds.status === 'unavailable' ? (
                                    <div role="status" data-cm-bioemu2-mds-unavailable="true" className="mt-3 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-100">
                                        {unavailableMessage}
                                    </div>
                                ) : mds.status === 'failed' ? (
                                    <div role="status" data-cm-bioemu2-mds-failed="true" className="mt-3 rounded-lg border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-100">
                                        BioEmu2 MDS computation failed{mds.reason ? ` (${mds.reason})` : ''}{mds.error ? `: ${mds.error}` : ''}. Raw pairwise CA-RMSD artifacts and candidate structures remain available.
                                    </div>
                                ) : mds.status === 'not_computed' ? (
                                    <p role="status" className="mt-3 text-xs text-slate-400">
                                        BioEmu2 ensemble MDS was not computed{mds.reason ? ` (${mds.reason})` : ''}.
                                    </p>
                                ) : (
                                    <div className="mt-3 space-y-3">
                                        {!hasToolkitRun && (
                                            <p role="status" data-cm-bioemu2-mds-no-toolkit-run="true" className="text-xs text-amber-200">
                                                No Stats Toolkit run provenance was recorded for this MDS summary.
                                            </p>
                                        )}
                                        <div className="grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-4" data-cm-bioemu2-mds-summary="true">
                                            <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-2.5">
                                                <span className="text-slate-500">Embedded coordinates</span>
                                                <div className="mt-0.5 font-mono text-white">{mds.coordinates.length} / {mds.candidate_ids.length} candidates</div>
                                            </div>
                                            {clusterCount != null && (
                                                <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-2.5">
                                                    <span className="text-slate-500">Clusters</span>
                                                    <div className="mt-0.5 font-mono text-white">{clusterCount}</div>
                                                </div>
                                            )}
                                            {silhouetteValue != null && (
                                                <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-2.5">
                                                    <span className="text-slate-500">Silhouette</span>
                                                    <div className="mt-0.5 font-mono text-white">{scalar(silhouetteValue)}</div>
                                                </div>
                                            )}
                                            {medoids.length > 0 && (
                                                <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-2.5">
                                                    <span className="text-slate-500">Medoids</span>
                                                    <div className="mt-1 flex flex-wrap gap-1">
                                                        {medoids.map((medoidId) => {
                                                            const medoidCand = candidateById.get(medoidId);
                                                            const medoidLabel = medoidCand
                                                                ? formatCandidateHumanLabel(medoidCand, { multiX0 })
                                                                : medoidId;
                                                            return medoidCand ? (
                                                                <button
                                                                    key={medoidId}
                                                                    type="button"
                                                                    title={medoidId}
                                                                    data-cm-bioemu2-mds-medoid={medoidId}
                                                                    onClick={() => selectCandidateForStateAnalysis(medoidId)}
                                                                    className="rounded border border-emerald-500/35 bg-emerald-500/10 px-1.5 py-0.5 text-left text-[11px] text-emerald-100 hover:border-emerald-400"
                                                                >
                                                                    {medoidLabel}
                                                                </button>
                                                            ) : (
                                                                <span
                                                                    key={medoidId}
                                                                    title={medoidId}
                                                                    data-cm-bioemu2-mds-medoid={medoidId}
                                                                    className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[11px] text-slate-200"
                                                                >
                                                                    {medoidLabel}
                                                                </span>
                                                            );
                                                        })}
                                                    </div>
                                                </div>
                                            )}
                                        </div>
                                        {clusterSizesEntries.length > 0 && (
                                            <div className="flex flex-wrap gap-2 text-[11px] text-slate-300">
                                                {clusterSizesEntries.map(([clusterKey, size]) => (
                                                    <span key={clusterKey} className="inline-flex items-center gap-1.5 rounded border border-slate-800 bg-slate-950/50 px-2 py-0.5 font-mono">
                                                        <span
                                                            className="inline-block h-2 w-2 rounded-full"
                                                            style={{ backgroundColor: clusterColorForId(clusterKey, clusterSizesEntries.map(([k]) => k)) }}
                                                        />
                                                        Cluster {clusterKey}: {size}
                                                    </span>
                                                ))}
                                            </div>
                                        )}
                                        {mds.coordinates.length > 0 && (
                                            <BioEmu2MdsScatterPlot
                                                mds={mds}
                                                candidates={parsed.data!.candidates}
                                                selectedCandidateId={selected.candidate_id}
                                                onSelectCandidate={handleSelectCandidateFromUi}
                                                medoidCandidateIds={medoids}
                                                isRollout={isBioEmu2Rollout}
                                                onJumpToViewer={scrollToViewer}
                                            />
                                        )}
                                        {mds.coordinates.length > 0 ? (
                                            <div className="grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-3">
                                                {mds.coordinates.map((pt) => {
                                                    const matchingCandidate = candidateById.get(pt.candidate_id);
                                                    const displayLabel = matchingCandidate
                                                        ? formatCandidateHumanLabel(matchingCandidate, { multiX0 })
                                                        : pt.candidate_id;
                                                    const isSelectedPoint = pt.candidate_id === selected.candidate_id;
                                                    const isMedoidPoint = medoids.includes(pt.candidate_id);
                                                    const clusterKeysList = clusterSizesEntries.map(([k]) => k);
                                                    return (
                                                        <div
                                                            key={pt.candidate_id}
                                                            data-cm-bioemu2-mds-point={pt.candidate_id}
                                                            title={pt.candidate_id}
                                                            className={`rounded-lg border p-2.5 transition ${isSelectedPoint ? 'border-orange-400/60 bg-orange-500/10' : 'border-slate-800 bg-slate-950/50'}`}
                                                        >
                                                            <div className="flex flex-wrap items-center justify-between gap-1">
                                                                {matchingCandidate ? (
                                                                    <button
                                                                        type="button"
                                                                        onClick={() => selectCandidateForStateAnalysis(pt.candidate_id)}
                                                                        className="text-left text-xs font-medium text-orange-300 hover:text-orange-200 hover:underline"
                                                                    >
                                                                        {displayLabel}
                                                                    </button>
                                                                ) : (
                                                                    <div className="font-mono text-xs text-slate-400">{displayLabel}</div>
                                                                )}
                                                                {isMedoidPoint && (
                                                                    <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-200">
                                                                        Medoid
                                                                    </span>
                                                                )}
                                                            </div>
                                                            <div className="mt-1 flex flex-wrap items-center justify-between gap-2">
                                                                <span className="font-mono text-[11px] text-slate-200">MDS1 {pt.x.toFixed(3)} · MDS2 {pt.y.toFixed(3)}</span>
                                                                {pt.cluster_id != null && (
                                                                    <span className="inline-flex items-center gap-1 text-[11px] text-sky-300">
                                                                        <span
                                                                            className="inline-block h-2 w-2 rounded-full"
                                                                            style={{ backgroundColor: clusterColorForId(pt.cluster_id, clusterKeysList) }}
                                                                        />
                                                                        Cluster {String(pt.cluster_id)}
                                                                    </span>
                                                                )}
                                                            </div>
                                                        </div>
                                                    );
                                                })}
                                            </div>
                                        ) : (
                                            <p className="text-xs text-slate-500">No MDS coordinates recorded in this BioEmu2 MDS summary.</p>
                                        )}
                                    </div>
                                )}
                            </section>
                        );
                    })()}
                    {detailTab === 'ensemble' && (
                        <details
                            data-cm-provenance-block="true"
                            className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4"
                        >
                            <summary className="flex cursor-pointer flex-wrap items-center justify-between gap-2 text-sm font-semibold text-white">
                                <div className="flex flex-wrap items-center gap-2">
                                    <span>Canonical ensemble and provenance</span>
                                    <span className="rounded border border-slate-700 bg-slate-950/60 px-2 py-0.5 font-mono text-[11px] font-normal text-slate-300">
                                        {parsed.data.ensemble.backend}
                                    </span>
                                    <span className="rounded border border-slate-700 bg-slate-950/60 px-2 py-0.5 text-[11px] font-normal text-slate-300">
                                        {parsed.data.ensemble.expected_cardinality} candidates · {parsed.data.ensemble.terminal_status}
                                    </span>
                                    {parsed.data.ensemble.warnings.length > 0 && (
                                        <span className="rounded border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-[11px] font-medium text-amber-200">
                                            {parsed.data.ensemble.warnings.length} {parsed.data.ensemble.warnings.length === 1 ? 'warning' : 'warnings'}
                                        </span>
                                    )}
                                    {parsed.data.ensemble.omissions.length > 0 && (
                                        <span className="rounded border border-slate-600 bg-slate-800/80 px-2 py-0.5 text-[11px] font-normal text-slate-300">
                                            {parsed.data.ensemble.omissions.length} {parsed.data.ensemble.omissions.length === 1 ? 'omission' : 'omissions'}
                                        </span>
                                    )}
                                </div>
                                <span className="text-xs font-normal text-slate-400">SHA-256 digests &amp; runtime metadata</span>
                            </summary>
                            <div className="mt-4 grid gap-3 text-xs sm:grid-cols-2 lg:grid-cols-4">
                                <div className="rounded-lg border border-slate-800 p-3"><span className="text-slate-500">Backend</span><div className="mt-1 font-mono text-white">{parsed.data.ensemble.backend}</div></div>
                                <div className="rounded-lg border border-slate-800 p-3"><span className="text-slate-500">Runtime identity</span><div className="mt-1 break-words text-white">{parsed.data.ensemble.runtime_identity}</div></div>
                                <div className="rounded-lg border border-slate-800 p-3"><span className="text-slate-500">Expected candidates</span><div className="mt-1 text-white">{parsed.data.ensemble.expected_cardinality}</div></div>
                                <div className="rounded-lg border border-slate-800 p-3"><span className="text-slate-500">Terminal contract state</span><div className="mt-1 text-white">{parsed.data.ensemble.terminal_status}</div></div>
                                {[['Request SHA-256', parsed.data.ensemble.request_sha256], ['Snapshot SHA-256', parsed.data.ensemble.source_snapshot_sha256], ['Feature policy SHA-256', parsed.data.ensemble.feature_policy_sha256], ['Native manifest SHA-256', parsed.data.ensemble.native_manifest_sha256], ['Container digest', parsed.data.ensemble.container_digest], ['Checkpoint SHA-256', parsed.data.ensemble.checkpoint_sha256]].map(([label, value]) => <div key={label} className="rounded-lg border border-slate-800 p-3" title={value}><span className="text-slate-500">{label}</span><div className="mt-1 font-mono text-white">{shortHash(value)}</div></div>)}
                            </div>
                            <div className="mt-4 grid gap-3 lg:grid-cols-2">
                                <div className="rounded-xl border border-amber-500/20 p-3"><h3 className="text-sm font-medium text-amber-100">Producer warnings</h3>{parsed.data.ensemble.warnings.length ? <ul className="mt-2 list-disc space-y-1 pl-5 text-xs text-amber-200">{parsed.data.ensemble.warnings.map((item) => <li key={item}>{item}</li>)}</ul> : <p className="mt-2 text-xs text-slate-500">No producer warning recorded.</p>}</div>
                                <div className="rounded-xl border border-slate-800 p-3"><h3 className="text-sm font-medium text-white">Explicit omissions</h3>{parsed.data.ensemble.omissions.length ? <ul className="mt-2 list-disc space-y-1 pl-5 text-xs text-slate-400">{parsed.data.ensemble.omissions.map((item) => <li key={item}>{item}</li>)}</ul> : <p className="mt-2 text-xs text-slate-500">No omission recorded.</p>}</div>
                            </div>
                        </details>
                    )}



                    {detailTab === 'ensemble' && <CandidateNativeConfidence key={`${requestId}:${selected.candidate_id}`} requestId={requestId} backend={parsed.data.ensemble.backend} candidate={selected} artifacts={parsed.data.value.artifacts} artifactUrl={services?.artifactUrl || cmArtifactUrl} />}

                    {detailTab === 'mapping' && !selectedStructureMapRecord && (frustratometerSkipped || selectedCandidateUnscored) && <div role="status" className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4 text-sm text-slate-400">{frustratometerSkipped ? 'Residue mapping was not materialized because PyTorch Frustratometer was skipped for this run.' : 'Residue mapping was not materialized for this unscored candidate.'}</div>}
                    {detailTab === 'mapping' && selectedMapping.error && (Boolean(selectedStructureMapRecord) || (!frustratometerSkipped && !selectedCandidateUnscored)) && <p role="alert">Selected candidate mapping unavailable: {selectedMapping.error}</p>}
                    {detailTab === 'mapping' && structureMap && <section className="overflow-hidden rounded-2xl border border-slate-800 bg-slate-900/70"><div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 p-4"><div><h2 className="font-semibold text-white">Structure-map identity and residue mapping</h2><p className="mt-1 text-xs text-slate-500">{structureMap.source_format} · source model {structureMap.selected_source_model} · {structureMap.normalizer_version} · {structureMap.altloc_policy}</p></div><select value={mappingFilter} onChange={(event) => setMappingFilter(event.target.value as typeof mappingFilter)} className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs"><option value="all">All rows</option><option value="mapped">Mapped</option><option value="issues">Issues only</option></select></div><div className="grid gap-2 border-b border-slate-800 p-3 text-[11px] sm:grid-cols-3"><div>Original CIF: <span className="font-mono">{shortHash(structureMap.original_cif_sha256)}</span></div><div>Source: <span className="font-mono">{shortHash(structureMap.source_sha256)}</span></div><div>Normalized PDB: <span className="font-mono">{shortHash(structureMap.normalized_pdb_sha256)}</span></div></div><div className="max-h-[560px] overflow-auto"><table className="w-full text-left text-xs"><thead className="sticky top-0 bg-slate-900 text-slate-400"><tr><th className="p-2">Sequence</th><th className="p-2">Source identity</th><th className="p-2">Author identity</th><th className="p-2">Normalized PDB</th><th className="p-2">Backbone</th><th className="p-2">Status / reason</th></tr></thead><tbody>{filteredMapRows.map((row) => <tr key={`${row.entity_instance_id}:${row.sequence_index}`} className="border-t border-slate-800 align-top"><td className="p-2">{row.sequence_index} · {row.residue_name}</td><td className="p-2">{row.source_entity_id} · {row.label_asym_id}:{row.label_seq_id}</td><td className="p-2">{row.auth_asym_id}:{row.auth_seq_id}{row.insertion_code}</td><td className="p-2">{row.pdb_chain_id}:{row.pdb_residue_id}{row.pdb_insertion_code}</td><td className="p-2 font-mono text-[10px]">{Object.entries(row.backbone_atoms).map(([atom, value]) => `${atom}:${value || 'missing'}`).join(' ')}</td><td className="p-2"><span className={row.status === 'mapped' ? 'text-emerald-300' : 'text-amber-200'}>{row.status}</span>{row.reason && <div className="mt-1 text-slate-500">{row.reason}</div>}</td></tr>)}</tbody></table></div>{!filteredMapRows.length && <p className="p-4 text-sm text-slate-500">No mapping rows match this filter.</p>}</section>}

                    {detailTab === 'analysis' && !parsed.data.analysis && frustratometerSkipped && <section role="status" className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4"><h2 className="font-semibold text-white">Canonical analysis ranking</h2><p className="mt-2 text-sm text-slate-400">PyTorch Frustratometer skipped for this run. Cross-conformer frustration analysis is not generated when PyTorch Frustratometer is disabled.</p></section>}
                    {detailTab === 'analysis' && parsed.data.analysis && <section className="overflow-hidden rounded-2xl border border-slate-800 bg-slate-900/70"><div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-800 p-4"><div><h2 className="font-semibold text-white">Canonical analysis ranking</h2><p className="mt-1 text-xs text-slate-500">Server-persisted ranking order. Each row retains its reconstructable components, sort keys, support, and robustness status.</p></div><div className="flex flex-wrap items-center gap-2 text-xs has-[[data-inline-stats-panel=true]]:w-full">{parsed.data.analysis.stats_status === 'unavailable' && <span role="status" data-stats-unavailable="true" className="rounded border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 font-medium text-rose-300">Stats unavailable</span>}{parsed.data.analysis.stats_runs?.[0]?.run_id && <a href={`${mountedApplicationBase()}stats?run_id=${encodeURIComponent(parsed.data.analysis.stats_runs[0].run_id)}`} data-open-in-stats="true" className="rounded border border-sky-400/40 bg-sky-500/10 px-2 py-1 text-xs text-sky-200 underline hover:bg-sky-500/20">Open in Stats{parsed.data.analysis.stats_runs.length > 1 ? ` (${parsed.data.analysis.stats_runs.length} runs)` : ''}</a>}{parsed.data.analysis.stats_runs?.[0]?.run_id && <InlineStatsToolkitEmbed runId={parsed.data.analysis.stats_runs[0].run_id} title="Canonical analysis ranking in Stats Toolkit" />}<button type="button" disabled={recomputeCmStats.isPending} onClick={() => recomputeCmStats.mutate()} className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-200 hover:border-orange-400 disabled:opacity-50">{recomputeCmStats.isPending ? 'Recomputing…' : parsed.data.analysis.stats_status === 'unavailable' ? 'Compute' : 'Recompute'}</button></div></div><div className="grid gap-2 border-b border-slate-800 p-3 text-[11px] sm:grid-cols-3"><div>Analysis: <span className="font-mono">{parsed.data.analysis.analysis_id}</span></div><div>Formula: <span className="font-mono">{parsed.data.analysis.formula_version}</span></div><div>Expected strata: {parsed.data.analysis.expected_strata.length}</div></div><div className="max-h-[680px] overflow-auto"><table className="w-full min-w-[1100px] text-left text-xs"><thead className="sticky top-0 bg-slate-900 text-slate-400"><tr><th className="p-2">Rank / identity</th><th className="p-2">Robustness</th><th className="p-2">Valid support</th><th className="p-2">Outer</th><th className="p-2">Coordinate</th><th className="p-2">Hierarchical mean</th><th className="p-2">Hotspot</th><th className="p-2">Switch</th><th className="p-2">Components</th></tr></thead><tbody>{analysisRows.map((row, index) => <><tr key={row.source_row_key} className="border-t border-slate-800 align-top"><td className="p-2"><div className="font-medium text-white">{index + 1}. {analysisIdentity(row)}</div><div className="mt-1 max-w-64 truncate font-mono text-[10px] text-slate-600">{row.source_row_key}</div>{row.failure_reason && <div className="mt-1 text-red-300">{row.failure_reason}</div>}</td><td className={`p-2 ${row.status === 'robust' ? 'text-emerald-300' : row.status === 'conditional' ? 'text-amber-200' : 'text-red-200'}`}>{row.status}</td><td className="p-2">{row.valid_coordinate_count}/{row.expected_coordinate_count}</td><td className="p-2">{pct(row.outer_support_fraction)}</td><td className="p-2">{pct(row.coordinate_support_fraction)}</td><td className="p-2 font-mono">{scalar(row.hierarchical_mean)}</td><td className="p-2 font-mono">{scalar(row.hotspot_score)}</td><td className="p-2 font-mono">{scalar(row.switch_score)}</td><td className="p-2"><button type="button" onClick={() => setExpandedAnalysis((current) => current === row.source_row_key ? null : row.source_row_key)} className="rounded border border-slate-700 px-2 py-1 text-[10px]">{expandedAnalysis === row.source_row_key ? 'Hide' : 'Inspect'}</button></td></tr>{expandedAnalysis === row.source_row_key && <tr key={`${row.source_row_key}:detail`} className="border-t border-slate-800 bg-slate-950/40"><td colSpan={9} className="p-3"><div className="grid gap-3 lg:grid-cols-3"><div><div className="mb-1 text-[11px] text-slate-500">Persisted components</div>{json(row.components)}</div><div><div className="mb-1 text-[11px] text-slate-500">Persisted sort keys</div>{json(row.sort_keys)}</div><div><div className="mb-1 text-[11px] text-slate-500">Identity</div>{json(row.identity)}</div></div></td></tr>}</>)}</tbody></table></div><div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-800 p-3 text-xs text-slate-400"><span>Showing {analysisRows.length.toLocaleString()} of {(analysisRecord?.pages?.results?.total_count ?? analysisRows.length).toLocaleString()} ranking rows. Dense analysis data remains artifact-backed.</span>{analysisNextOffset != null && <button type="button" disabled={analysisPageRequested || analysisPage.isFetching} onClick={() => setAnalysisPageRequested(true)} className="rounded border border-slate-700 px-3 py-1.5 text-slate-200 disabled:opacity-40">{analysisPageRequested || analysisPage.isFetching ? 'Loading…' : 'Load next ranking page'}</button>}</div>{!analysisRows.length && <p className="p-4 text-sm text-slate-500">Canonical analysis is explicitly unavailable.</p>}<details className="border-t border-slate-800 p-4"><summary className="cursor-pointer text-sm font-medium text-slate-300">Ranking policy and exclusions</summary><div className="mt-3 grid gap-3 lg:grid-cols-2"><div>{json(parsed.data.analysis.ranking_policy)}</div><div>{json(parsed.data.analysis.exclusions)}</div></div></details></section>}

                    {detailTab === 'ensemble' && <section className="grid gap-3 lg:grid-cols-2"><details className="rounded-xl border border-slate-800 bg-slate-900/70 p-3"><summary className="cursor-pointer text-sm font-medium text-white">Selected candidate artifact provenance</summary><div className="mt-3">{json({ artifact_id: selectedArtifact.artifact_id, sha256: selectedArtifact.sha256, bytes: selectedArtifact.bytes, media_type: selectedArtifact.media_type, metadata: selectedArtifact.metadata })}</div></details><details className="rounded-xl border border-slate-800 bg-slate-900/70 p-3"><summary className="cursor-pointer text-sm font-medium text-white">Authoritative sidecar identities</summary><div className="mt-3">{json(selected.sidecar_paths)}</div></details></section>}

                    {detailTab === 'evidence' && <section className="grid gap-4 xl:grid-cols-2">
                        {[...supportRecords, ...missingnessRecords].map((record) => <CmEvidencePage key={`${record.type}:${record.key}`} requestId={requestId} record={record} collection={record.type === 'support' ? 'records' : 'result_records'} label={`${record.type} · ${record.key}`} />)}
                        {!supportRecords.length && <p>No separate support record available; see section errors and persisted analysis support.</p>}
                        {!missingnessRecords.length && <p>No separate missingness record available; absence of missing values is not established.</p>}
                        {analysisRecord && ['support_records', 'clash_records', 'pair_ledger'].map((collection) => <CmEvidencePage key={collection} requestId={requestId} record={analysisRecord} collection={collection} label={`Analysis ${collection.replaceAll('_', ' ')}`} />)}
                    </section>}

                    {detailTab === 'downloads' && <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4"><h2 className="font-semibold text-white">Native and canonical content-addressed downloads</h2><p className="mt-1 text-xs text-slate-500">Every link uses the authenticated artifact identity returned by the canonical API. Hash, byte count, role, and candidate binding are shown verbatim.</p><div className="mt-4 grid gap-2 md:grid-cols-2 xl:grid-cols-3">{parsed.data.value.artifacts.map((artifact) => <a key={artifact.artifact_id} href={cmArtifactUrl(requestId, artifact.artifact_id)} className="rounded-lg border border-slate-800 p-3 text-xs hover:border-slate-600 focus:border-orange-400"><div className="truncate font-medium text-slate-200">{artifact.relative_path}</div><div className="mt-1 text-slate-500">{artifact.role} · {artifact.bytes.toLocaleString()} bytes</div><div className="mt-1 truncate font-mono text-[10px] text-slate-600" title={artifact.sha256}>{artifact.sha256}</div><div className="mt-1 truncate font-mono text-[10px] text-slate-600">{artifact.candidate_id || 'request-level'}</div></a>)}</div></section>}
                    </>}
                    {effectiveModelDataView === 'pytorch_frustratometer' && !hasFrustratometerJob && !hasGlobalFrustratometerData && hasPersistedLandscapeData && selected && selectedCandidateScored && (
                        <PersistedCmLandscapeView
                            key={`${requestId}:${selected.candidate_id}`}
                            requestId={requestId}
                            candidateId={selected.candidate_id}
                            getLandscape={services?.getLandscape || getCmLandscape}
                        />
                    )}
                </>}
            </div>
            <ProjectAttachmentDialog
                open={addToProjectOpen}
                source={{ adapterId: projectAdapterId, entityId: requestId, label: title, availability: 'available' }}
                onClose={() => setAddToProjectOpen(false)}
            />
        </div>
    );
}

export default ConformationalMappingViewer;
