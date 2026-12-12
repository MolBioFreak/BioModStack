import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';

import {
    api,
    fetchFullJob,
    fetchJobLogs,
    fetchJobStages,
    fetchJobs,
    fetchOntSignalViewerSession,
    fetchPooledAssignmentManifest,
    type Job,
    type JobLogs,
} from '../../../lib/api';
import {
    bindAlignmentSessionsToResultAuthority,
    fetchAlignmentSessions,
    type AlignmentSession,
} from '../../../lib/ngsAlignmentSession';
import { hasPublishedReadsBam, ngsArtifactUrl, useNgsArtifacts } from '../../../lib/ngsArtifacts';
import {
    NGS_MODEL_IDS_LIST,
    isNgsJob,
    ngsJobShouldPoll,
    ngsToolkitSearchForView,
    ngsToolkitViewFromSearch,
} from '../../../lib/ngsResultRouting';
import { jobPollingInterval } from '../../../lib/queryPolling';
import { useGlobalExperimentContext } from '../../../components/experiments/GlobalExperimentContext';
import { useOntFastqQcResult } from '../../../components/ngs/useOntFastqQcResult';
import { useSequenceQcManifest } from '../../../components/ngs/useSequenceQcManifest';
import { hasMeaningfulValue, resolveIgvArtifacts, resolveMethylationArtifacts } from './artifactPaths';
import { resolveMultimerArtifacts } from './multimerArtifacts';
import { type LogTab, type StageOutputsMap, type ToolkitView } from './types';

const WORKFLOW_ID_ALIASES: Record<string, string> = {
    fastq_qc: 'ont_fastq_qc',
    basecall_dna: 'ont_basecall_dna',
    basecall_rna: 'ont_basecall_rna',
    plasmid_qc: 'ont_plasmid_qc',
    construct_screening: 'ont_construct_screening',
    methylation_analysis: 'ont_methylation_analysis',
    pooled_reference_assignment: 'ont_pooled_reference_assignment',
    clone_validation: 'wf_clone_validation',
    wf_clone: 'wf_clone_validation',
};

function normalizeOntWorkflowId(raw: unknown): string | null {
    if (typeof raw !== 'string') return null;
    const trimmed = raw.trim().toLowerCase();
    if (!trimmed) return null;
    return WORKFLOW_ID_ALIASES[trimmed] ?? trimmed;
}

export function useNgsJobsAndSelection() {
    const queryClient = useQueryClient();
    const { workspaceId, updateQueryParams, contextHref, domainExperimentId, stateRevisionId } = useGlobalExperimentContext();
    const location = useLocation();
    const navigate = useNavigate();
    const searchParams = useMemo(() => new URLSearchParams(location.search), [location.search]);
    const requestedJobId = searchParams.get('job_id') || searchParams.get('source_job_id');
    const requestedRunId = searchParams.get('run_id');
    const requestedReferenceSetId = searchParams.get('reference_set_id');
    const requestedAssignmentId = searchParams.get('assignment_id');
    const requestedViewerSessionId = searchParams.get('viewer_session_id')?.trim() || null;
    const signalWorkbenchRequested = searchParams.get('view') === 'workbench';

    const requestedViewerSessionQuery = useQuery({
        queryKey: ['ont-signal-viewer-session', requestedViewerSessionId],
        queryFn: () => fetchOntSignalViewerSession(requestedViewerSessionId as string),
        enabled: Boolean(requestedViewerSessionId),
        retry: false,
    });
    const requestedRunQuery = useQuery({
        queryKey: ['ont-run', requestedRunId],
        queryFn: () => api.get<Record<string, unknown>>(`/api/ont/runs/${encodeURIComponent(requestedRunId as string)}`),
        enabled: Boolean(requestedRunId),
    });
    const requestedReferenceSetQuery = useQuery({
        queryKey: ['ont-reference-set', requestedJobId, requestedReferenceSetId],
        queryFn: () => api.get<Record<string, unknown>>(
            `/api/jobs/${encodeURIComponent(requestedJobId as string)}/reference-sets/${encodeURIComponent(requestedReferenceSetId as string)}`,
        ),
        enabled: Boolean(requestedJobId && requestedReferenceSetId),
    });
    const requestedAssignmentQuery = useQuery({
        queryKey: ['ont-pooled-assignment', requestedJobId, requestedAssignmentId],
        queryFn: () => fetchPooledAssignmentManifest(requestedJobId as string),
        enabled: Boolean(requestedJobId && requestedAssignmentId),
    });

    const view = ngsToolkitViewFromSearch(location.search);
    const [initialValues, setInitialValues] = useState<Record<string, unknown> | undefined>(undefined);
    const [search, setSearch] = useState('');
    const [statusFilter, setStatusFilter] = useState('all');
    const [page, setPage] = useState(0);
    const pageSize = 100;
    const selectedJobId = requestedJobId?.trim()
        || (signalWorkbenchRequested ? requestedViewerSessionQuery.data?.alignment_job_id : null)
        || null;

    useEffect(() => {
        const viewerJobId = requestedViewerSessionQuery.data?.alignment_job_id;
        if (signalWorkbenchRequested && !requestedJobId && viewerJobId) {
            updateQueryParams({ job_id: viewerJobId }, { replace: true });
        }
    }, [requestedJobId, requestedViewerSessionQuery.data?.alignment_job_id, signalWorkbenchRequested, updateQueryParams]);

    const selectedJobIdRef = useRef<string | null>(selectedJobId);
    const alignmentAccessRecoveryGenerationRef = useRef(0);
    const runInspectorRef = useRef<HTMLDivElement | null>(null);
    useLayoutEffect(() => {
        if (selectedJobIdRef.current === selectedJobId) return;
        selectedJobIdRef.current = selectedJobId;
        alignmentAccessRecoveryGenerationRef.current += 1;
    }, [selectedJobId]);

    const selectView = useCallback((nextView: ToolkitView) => {
        navigate({
            pathname: location.pathname,
            search: ngsToolkitSearchForView(location.search, nextView),
        });
    }, [location.pathname, location.search, navigate]);

    const [logsModalOpen, setLogsModalOpen] = useState(false);
    const [logsLoading, setLogsLoading] = useState(false);
    const [logsData, setLogsData] = useState<JobLogs | null>(null);
    const [activeLogTab, setActiveLogTab] = useState<LogTab>('parsed');

    const {
        data: jobsData,
        isLoading,
        isError: jobsQueryIsError,
        error: jobsQueryError,
    } = useQuery({
        queryKey: ['jobs', 'ngs', search.trim(), statusFilter, page],
        queryFn: ({ queryKey, signal }) => fetchJobs({
            model_ids: [...NGS_MODEL_IDS_LIST],
            include_children: true,
            summary: true,
            q: search.trim(),
            q_ignore_case_id: true,
            status: statusFilter === 'all' ? undefined : statusFilter,
            limit: pageSize,
            offset: page * pageSize,
        }, queryClient.getQueryData(queryKey), signal),
        enabled: view === 'runs',
        refetchInterval: (query) => view === 'runs' ? jobPollingInterval(5000, query) : false,
    });

    const nanoporeJobs = useMemo(() => jobsData?.data.jobs || [], [jobsData?.data.jobs]);
    const filteredJobs = nanoporeJobs;
    const totalJobs = jobsData?.data.total ?? 0;

    const selectedJobSummary = useMemo(() => {
        if (!selectedJobId) return null;
        return nanoporeJobs.find((job) => job.id === selectedJobId) || null;
    }, [selectedJobId, nanoporeJobs]);

    const fullJobQuery = useQuery({
        queryKey: ['full-job', selectedJobId],
        queryFn: () => fetchFullJob(selectedJobId as string),
        enabled: Boolean(selectedJobId),
        retry: false,
        refetchInterval: (query) => {
            const currentJob = query.state.data as Job | undefined;
            const status = currentJob?.status ?? selectedJobSummary?.status;
            return ngsJobShouldPoll(status) ? jobPollingInterval(4000, query) : false;
        },
    });
    const selectedJob = fullJobQuery.data && isNgsJob(fullJobQuery.data) ? fullJobQuery.data : null;

    useEffect(() => {
        if (view !== 'runs' || requestedJobId) return;
        if (!selectedJobId && filteredJobs.length > 0) {
            updateQueryParams({ job_id: filteredJobs[0].id }, { replace: true });
        }
    }, [filteredJobs, requestedJobId, selectedJobId, updateQueryParams, view]);

    useEffect(() => {
        if (view !== 'runs' || !selectedJobId || selectedJob?.id !== selectedJobId) return;
        const inspector = runInspectorRef.current;
        if (!inspector) return;
        inspector.focus({ preventScroll: true });
        inspector.scrollIntoView({ block: 'start', behavior: 'smooth' });
    }, [selectedJob?.id, selectedJobId, view]);

    const { data: stagesData, isLoading: stagesLoading } = useQuery({
        queryKey: ['job-stages', selectedJobId],
        queryFn: () => fetchJobStages(selectedJobId as string),
        enabled: selectedJob?.id === selectedJobId,
        refetchInterval: (query) => selectedJob?.status === 'running'
            ? jobPollingInterval(4000, query)
            : false,
    });

    const stagePayload = stagesData?.data && stagesData.data.job_id === selectedJobId
        ? stagesData.data
        : null;
    const stageOutputs = useMemo(
        () => (stagePayload?.stage_outputs || selectedJob?.stage_outputs || {}) as StageOutputsMap,
        [selectedJob?.stage_outputs, stagePayload?.stage_outputs],
    );
    const selectedJobParams = (selectedJob?.params || {}) as Record<string, unknown>;
    const signalDatasetId = typeof selectedJobParams.dataset_id === 'string' && selectedJobParams.dataset_id.trim()
        ? selectedJobParams.dataset_id.trim()
        : '';
    const signalReferenceRevisionId = typeof selectedJobParams.ngs_reference_revision_id === 'string'
        ? selectedJobParams.ngs_reference_revision_id.trim() || null
        : null;
    const rawSignalRunId = typeof selectedJobParams.source_instrument_run_id === 'string'
        ? selectedJobParams.source_instrument_run_id.trim()
        : '';
    const rawSignalObservedGeneration = typeof selectedJobParams.source_instrument_observed_generation === 'number'
        && Number.isInteger(selectedJobParams.source_instrument_observed_generation)
        && selectedJobParams.source_instrument_observed_generation > 0
        ? selectedJobParams.source_instrument_observed_generation
        : null;
    const selectedReferenceFastaPath = typeof selectedJobParams.reference_fasta === 'string'
        ? selectedJobParams.reference_fasta
        : null;
    const hasFastqInput = hasMeaningfulValue(selectedJobParams.fastq_path);
    const hasBamInput = hasMeaningfulValue(selectedJobParams.bam_path);
    const hasPod5Input = hasMeaningfulValue(selectedJobParams.pod5_dir);
    const isFastqOnlyRun = hasFastqInput && !hasBamInput && !hasPod5Input;
    const selectedOntWorkflowId = normalizeOntWorkflowId(selectedJobParams.ont_workflow_id)
        ?? normalizeOntWorkflowId(selectedJobParams.ont_request_workflow_id)
        ?? normalizeOntWorkflowId(selectedJobParams.workflow_id)
        ?? normalizeOntWorkflowId(selectedJob?.model_id !== 'nanopore' ? selectedJob?.model_id : null)
        ?? normalizeOntWorkflowId(selectedJob?.mode);
    const isBasecallOnlyRun = (selectedOntWorkflowId === 'ont_basecall_dna' || selectedOntWorkflowId === 'ont_basecall_rna')
        && !hasMeaningfulValue(selectedJobParams.reference_fasta)
        && !hasMeaningfulValue(selectedJobParams.ngs_reference_revision_id)
        && !hasMeaningfulValue(selectedJobParams.molbio_ngs_receipt_id)
        && !hasMeaningfulValue(selectedJobParams.reference_molbio_sequence_id);

    const {
        data: unboundAlignmentSessions = [],
        error: alignmentSessionsQueryError,
        isFetched: alignmentSessionsFetched,
        refetch: refetchAlignmentSessions,
    } = useQuery<AlignmentSession[]>({
        queryKey: ['ngs-alignment-sessions', selectedJobId],
        queryFn: () => fetchAlignmentSessions(selectedJobId as string),
        enabled: !!selectedJobId && selectedJob?.status === 'completed' && !isBasecallOnlyRun,
        retry: false,
        staleTime: 30_000,
    });

    const [alignmentAccessRecoveryState, setAlignmentAccessRecoveryState] = useState<{
        jobId: string | null;
        pending: boolean;
        error: string | null;
    }>({ jobId: null, pending: false, error: null });
    const alignmentAccessRecoveryPending = (
        alignmentAccessRecoveryState.jobId === selectedJobId
        && alignmentAccessRecoveryState.pending
    );
    const alignmentAccessRecoveryError = alignmentAccessRecoveryState.jobId === selectedJobId
        ? alignmentAccessRecoveryState.error
        : null;
    // Per Decision D2, capability-cookie denial/rotation is retired.
    const alignmentAccessDenied = false;

    const restoreAlignmentAccess = useCallback(async () => {
        if (!selectedJobId || alignmentAccessRecoveryPending) return;
        const recoveryJobId = selectedJobId;
        setAlignmentAccessRecoveryState({ jobId: recoveryJobId, pending: true, error: null });
        try {
            await refetchAlignmentSessions({ throwOnError: false });
            await queryClient.invalidateQueries({ queryKey: ['sequence-qc-manifest', recoveryJobId] });
            await queryClient.invalidateQueries({ queryKey: ['ont-fastq-qc-result', recoveryJobId] });
        } catch (reason: unknown) {
            setAlignmentAccessRecoveryState({
                jobId: recoveryJobId,
                pending: false,
                error: reason instanceof Error ? reason.message : String(reason),
            });
        } finally {
            setAlignmentAccessRecoveryState((current) => (
                current.jobId === recoveryJobId ? { ...current, pending: false } : current
            ));
        }
    }, [alignmentAccessRecoveryPending, queryClient, refetchAlignmentSessions, selectedJobId]);

    const barcodeSignalJobId = selectedJob?.status === 'completed' && selectedOntWorkflowId === 'wf_clone_validation'
        && selectedJobParams.source_ont_job_id && selectedJobParams.source_barcode_unit
        && !(signalDatasetId && rawSignalRunId && rawSignalObservedGeneration) ? selectedJob.id : null;
    const fastqQcStageSelected = selectedJobParams.run_fastq_qc != null
        ? selectedJobParams.run_fastq_qc !== false
        : selectedJobParams.run_multimer_qc !== false;
    const isCanonicalFastqQcRun = isFastqOnlyRun && selectedOntWorkflowId === 'ont_fastq_qc' && fastqQcStageSelected;
    const sequenceQcManifestState = useSequenceQcManifest(selectedJob?.id, selectedJob?.status);
    const ontFastqQcResultState = useOntFastqQcResult(
        selectedJob?.id,
        selectedJob?.status,
        isCanonicalFastqQcRun ? selectedOntWorkflowId : null,
    );
    // W4-G1: never wipe valid alignment sessions or inject fake integrity errors while /ngs-result loads or is unavailable.
    const alignmentAuthorityBinding = useMemo(() => {
        const result = ontFastqQcResultState.result;
        if (!isCanonicalFastqQcRun || !result) {
            return { sessions: unboundAlignmentSessions, error: null as Error | null };
        }
        try {
            return {
                sessions: bindAlignmentSessionsToResultAuthority(
                    unboundAlignmentSessions, result.authority, result.alignment_sessions,
                ),
                error: null as Error | null,
            };
        } catch {
            return { sessions: unboundAlignmentSessions, error: null as Error | null };
        }
    }, [isCanonicalFastqQcRun, ontFastqQcResultState.result, unboundAlignmentSessions]);
    const alignmentSessions = alignmentAuthorityBinding.sessions;
    const alignmentSessionsError = alignmentSessionsQueryError ?? alignmentAuthorityBinding.error;
    const hasAuthoritativeMethylation = Boolean(
        ontFastqQcResultState.result?.methylation_summary
        && ontFastqQcResultState.result.methylation_summary.source_mode !== 'unavailable',
    );
    const hasAuthoritativeMultimer = Boolean(
        ontFastqQcResultState.result?.multimer_summary
        && ontFastqQcResultState.result.multimer_summary.source_mode !== 'unavailable',
    );
    const shouldShowMethylationInspector = !isFastqOnlyRun || hasAuthoritativeMethylation;
    const artifactQuery = useNgsArtifacts(selectedJob?.id || null);
    const packageArtifacts = artifactQuery.data?.artifacts;
    // W4-G3: fallback on artifactQuery.isError covers wf_clone_validation and FASTQ non-QC alignment runs too.
    const showOntReadReport = !isCanonicalFastqQcRun && selectedJob?.status === 'completed'
        && (packageArtifacts ? hasPublishedReadsBam(packageArtifacts)
            : artifactQuery.isError && !!selectedOntWorkflowId
                && (/^(ont_|wf_)/.test(selectedOntWorkflowId))
                && !isBasecallOnlyRun
                && (hasPod5Input || hasBamInput || hasFastqInput));
    const toStreamHref = useCallback((path: string, jobId?: string) => ngsArtifactUrl(path, jobId, packageArtifacts), [packageArtifacts]);
    const igvArtifacts = useMemo(
        () => resolveIgvArtifacts(selectedJob, stageOutputs, packageArtifacts || []),
        [selectedJob, stageOutputs, packageArtifacts],
    );
    const multimerArtifacts = useMemo(
        () => resolveMultimerArtifacts(selectedJob, stageOutputs, packageArtifacts || []),
        [selectedJob, stageOutputs, packageArtifacts],
    );
    const methylationArtifacts = useMemo(
        () => resolveMethylationArtifacts(selectedJob, stageOutputs, packageArtifacts || []),
        [selectedJob, stageOutputs, packageArtifacts],
    );
    const shouldShowMultimerInspector = hasFastqInput || hasAuthoritativeMultimer || Boolean(
        multimerArtifacts.summaryUrl || multimerArtifacts.lengthsUrl || multimerArtifacts.candidatesUrl || multimerArtifacts.dimerSummaryUrl,
    );

    const handleViewLogs = async (jobId: string) => {
        setLogsModalOpen(true);
        setLogsLoading(true);
        setLogsData(null);
        setActiveLogTab('parsed');
        try {
            const response = await fetchJobLogs(jobId);
            setLogsData(response.data);
        } catch (error) {
            console.error('Failed to fetch logs:', error);
            setLogsData(null);
        } finally {
            setLogsLoading(false);
        }
    };

    return {
        queryClient, workspaceId, updateQueryParams, contextHref, domainExperimentId, stateRevisionId, navigate,
        requestedJobId, requestedRunId, requestedReferenceSetId, requestedAssignmentId,
        requestedViewerSessionId, signalWorkbenchRequested,
        requestedViewerSessionQuery, requestedRunQuery, requestedReferenceSetQuery, requestedAssignmentQuery,
        view, selectView, initialValues, setInitialValues,
        search, setSearch, statusFilter, setStatusFilter, page, setPage, pageSize,
        selectedJobId, alignmentAccessRecoveryGenerationRef, runInspectorRef,
        isLoading, jobsQueryIsError, jobsQueryError, filteredJobs, totalJobs,
        selectedJobSummary, fullJobQuery, selectedJob,
        stagesLoading, stagePayload, stageOutputs, selectedJobParams,
        alignmentSessions, alignmentSessionsError, alignmentSessionsFetched,
        alignmentAccessDenied, alignmentAccessRecoveryPending, alignmentAccessRecoveryError, restoreAlignmentAccess,
        signalDatasetId, signalReferenceRevisionId, rawSignalRunId, rawSignalObservedGeneration,
        selectedReferenceFastaPath, isCanonicalFastqQcRun, barcodeSignalJobId,
        sequenceQcManifestState, ontFastqQcResultState,
        shouldShowMethylationInspector, shouldShowMultimerInspector,
        artifactQuery, packageArtifacts, showOntReadReport, toStreamHref,
        igvArtifacts, multimerArtifacts, methylationArtifacts,
        logsModalOpen, setLogsModalOpen, logsLoading, logsData, setLogsData, activeLogTab, setActiveLogTab, handleViewLogs,
    };
}
