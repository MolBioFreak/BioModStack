import { useCallback, useEffect, useMemo, useState } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useLocation } from 'react-router-dom';
import {
    createOntRunIntent,
    fetchMolBioNgsReferenceRevision,
    fetchMolBioNgsSampleRevision,
    fetchMolBioNgsSummaries,
    fetchOntDeviceStatus,
    fetchOntInstrumentRunGeneration,
    fetchOntInstrumentRuns,
    fetchOntNotifications,
    fetchOntProtocolOptions,
    markOntNotificationsRead,
    requestMk1dReconnect,
    startOntRunIntent,
    stopOntInstrumentRun,
    type OntInstrumentRun,
    type OntProtocolOption,
    type OntProtocolSelectionParams,
    type OntRunIntentPayload,
    type OntRunSummary,
} from '../../lib/api';
import { listNativeProjectWorkspaces, type NativeWorkspace } from '../../lib/nativeProjectWorkspace';
import { createDomainExperiment, createGlobalExperiment } from '../../lib/projectManager';
import { jobPollingInterval } from '../../lib/queryPolling';
import { useGlobalExperimentContext } from '../experiments/GlobalExperimentContext';

import OntNotificationsDrawer from './OntNotificationsDrawer';
import OntPositionControls from './OntPositionControls';
import OntRunAnalyzeHandoff from './OntRunAnalyzeHandoff';
import OntRunLiveStats from './OntRunLiveStats';
import OntRunReportModal, { type OntReportModalTarget } from './OntRunReportModal';
import OntRunSetupWizard from './OntRunSetupWizard';

const RUN_HISTORY_PAGE_SIZE = 100;

interface OntInstrumentPanelProps {
    onAnalyzeExistingData: (values?: Record<string, unknown>) => void;
}

interface SelectedRunGeneration {
    runId: string;
    observedGeneration: number;
}

type ExactUrlRevisionPair = {
    resourceId: string;
    revisionId: string;
};

type ParsedExactUrlRevisionPair = {
    value: ExactUrlRevisionPair | null;
    error: string | null;
};

function parseExactUrlRevisionPair(
    resourceId: string | null,
    revisionId: string | null,
    label: string,
): ParsedExactUrlRevisionPair {
    if (resourceId === null && revisionId === null) return { value: null, error: null };
    if (
        resourceId === null
        || revisionId === null
        || resourceId.trim().length === 0
        || revisionId.trim().length === 0
    ) {
        return {
            value: null,
            error: `${label} pinned revision URL requires both the resource ID and revision ID.`,
        };
    }
    return { value: { resourceId, revisionId }, error: null };
}

function statusLabel(status?: string): string {
    switch (status) {
        case 'configured': return 'Connected';
        case 'host_agent_timeout': return 'Host agent timed out';
        case 'host_agent_unavailable': return 'Host agent unreachable';
        case 'unreachable': return 'MinKNOW service stopped';
        case 'not_configured': return 'MinKNOW not configured';
        case 'client_missing': return 'MinKNOW client missing';
        case 'auth_error': return 'MinKNOW auth error';
        default: return status || 'Unknown';
    }
}

function statusBadgeClass(status?: string): string {
    if (status === 'configured') {
        return 'border-[color-mix(in_srgb,var(--accent-primary)_40%,transparent)] bg-[color-mix(in_srgb,var(--accent-primary)_12%,transparent)] text-[var(--accent-primary)]';
    }
    if (status === 'host_agent_timeout' || status === 'host_agent_unavailable' || status === 'unreachable' || status === 'auth_error') {
        return 'border-[color-mix(in_srgb,var(--warning)_45%,transparent)] bg-[color-mix(in_srgb,var(--warning)_15%,transparent)] text-[var(--warning)]';
    }
    return 'border-[var(--border-primary)] bg-[var(--bg-secondary)] text-[var(--text-secondary)]';
}

function formatStorageBytes(bytes: number): string {
    if (bytes >= 1e12) return `${(bytes / 1e12).toFixed(2)} TB`;
    if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(1)} GB`;
    if (bytes >= 1e6) return `${(bytes / 1e6).toFixed(1)} MB`;
    return `${bytes} B`;
}

function responseDetail(error: unknown): string | undefined {
    if (!error || typeof error !== 'object') return undefined;
    const response = (error as { response?: unknown }).response;
    if (!response || typeof response !== 'object') return undefined;
    const data = (response as { data?: unknown }).data;
    if (!data || typeof data !== 'object') return undefined;
    const detail = (data as { detail?: unknown }).detail;
    if (typeof detail === 'string') return detail;
    if (detail && typeof detail === 'object') {
        const message = (detail as { message?: unknown }).message;
        if (typeof message === 'string') return message;
    }
    return undefined;
}

function errorMessage(error: unknown, fallback: string): string {
    return responseDetail(error) ?? (error instanceof Error ? error.message : fallback);
}

function runSelectionKey(run: { run_id: string; observed_generation: number }): string {
    return `${run.run_id}\u0000${run.observed_generation}`;
}

export function OntInstrumentPanel({ onAnalyzeExistingData }: OntInstrumentPanelProps) {
    const {
        selectedDomainExperiment, workspaceId, workspaces, globalExperimentId, domainExperimentId,
        updateQueryParams,
        contextHref,
    } = useGlobalExperimentContext();
    const location = useLocation();
    const queryClient = useQueryClient();
    const exactDomainExperimentId = selectedDomainExperiment?.domain_experiment_id ?? null;
    const projectId = workspaceId ?? new URLSearchParams(location.search).get('project_id');
    const projects = workspaces.filter((project) => project.lifecycle_state !== 'archived');
    const project = projects.find((item) => item.id === projectId);
    const destinations = useQuery({
        queryKey: ['project-manager', 'attachment-workspaces', projectId],
        queryFn: () => listNativeProjectWorkspaces(projectId!),
        enabled: Boolean(project),
        retry: false,
    });
    const choices = destinations.data ?? [];
    const destination = choices.find((item) => item.domainExperimentId === domainExperimentId && item.globalExperimentId === globalExperimentId);
    const chooseDestination = useCallback((id: string | null, choice?: NativeWorkspace, replace = false) => {
        updateQueryParams({
            section: 'instrument',
            project_id: null,
            workspace_id: id,
            global_experiment_id: choice?.globalExperimentId,
            domain_experiment_id: choice?.domainExperimentId,
            state_revision_id: null,
            sample_id: null,
            sample_revision_id: null,
            reference_id: null,
            reference_revision_id: null,
            run_id: null,
            observed_generation: null,
        }, { replace });
    }, [updateQueryParams]);
    const sole = choices.length === 1 ? choices[0] : null;
    useEffect(() => {
        // Never silently replace an explicit (possibly stale) experiment from a shared URL.
        if (project && !domainExperimentId && sole && (!globalExperimentId || globalExperimentId === sole.globalExperimentId) && destinations.isSuccess && !destinations.isFetching) {
            chooseDestination(project.id, sole, true);
        }
    }, [project, domainExperimentId, globalExperimentId, sole, destinations.isSuccess, destinations.isFetching, chooseDestination]);

    const requestedRunGeneration = useMemo<SelectedRunGeneration | null>(() => {
        const params = new URLSearchParams(location.search);
        const runId = params.get('run_id')?.trim() ?? '';
        const observedGeneration = Number(params.get('observed_generation'));
        return runId && Number.isInteger(observedGeneration) && observedGeneration > 0
            ? { runId, observedGeneration }
            : null;
    }, [location.search]);

    const requestedPinnedRevisions = useMemo(() => {
        const params = new URLSearchParams(location.search);
        return {
            sample: parseExactUrlRevisionPair(
                params.get('sample_id'),
                params.get('sample_revision_id'),
                'Sample',
            ),
            reference: parseExactUrlRevisionPair(
                params.get('reference_id'),
                params.get('reference_revision_id'),
                'Reference',
            ),
        };
    }, [location.search]);
    const requestedSampleRevision = requestedPinnedRevisions.sample.value;
    const requestedReferenceRevision = requestedPinnedRevisions.reference.value;

    const [selectedPosition, setSelectedPosition] = useState('');
    const [selectedKit, setSelectedKit] = useState('');
    const [selectedExpansionKits, setSelectedExpansionKits] = useState<string[]>([]);
    const [selectedProtocolId, setSelectedProtocolId] = useState('');
    const [basecallingEnabled, setBasecallingEnabled] = useState(true);
    const [runHours, setRunHours] = useState(24);
    const [sampleSelection, setSampleSelection] = useState<{ domainId: string; sampleId: string } | null>(null);
    useEffect(() => {
        setSampleSelection((current) => (current?.domainId === domainExperimentId ? current : null));
    }, [domainExperimentId]);
    const [selectedRunGeneration, setSelectedRunGeneration] = useState<SelectedRunGeneration | null>(null);
    const [historyScope, setHistoryScope] = useState<'all' | 'experiment'>('all');
    const [message, setMessage] = useState('');
    const [notificationsOpen, setNotificationsOpen] = useState(false);
    const [reportTarget, setReportTarget] = useState<OntReportModalTarget | null>(null);

    useEffect(() => {
        setSelectedRunGeneration(requestedRunGeneration);
    }, [exactDomainExperimentId, requestedRunGeneration]);

    const deviceStatus = useQuery({
        queryKey: ['ont-device-status'],
        queryFn: async () => (await fetchOntDeviceStatus()).data,
        refetchInterval: (query) => jobPollingInterval(10000, query),
    });
    const data = deviceStatus.isError ? undefined : deviceStatus.data;
    const devices = useMemo(() => data?.live_devices ?? [], [data?.live_devices]);
    const selectedDevice = devices.find((device) => device.position === selectedPosition) ?? devices[0];
    const selectedPositionForQuery = selectedDevice?.position ?? '';
    const minknowReachable = !deviceStatus.isLoading && data?.implementation_status === 'configured';

    const protocolOptions = useQuery({
        queryKey: [
            'ont-protocol-options',
            selectedPositionForQuery,
            selectedKit,
            runHours,
            selectedExpansionKits.join(','),
            selectedProtocolId,
            basecallingEnabled,
        ],
        queryFn: async () => {
            const selection: OntProtocolSelectionParams = {
                kit: selectedKit,
                run_hours: runHours,
            };
            if (selectedExpansionKits.length > 0) selection.expansion_kits = selectedExpansionKits;
            if (selectedProtocolId) selection.protocol_id = selectedProtocolId;
            if (!basecallingEnabled) selection.basecalling_enabled = false;
            return (await fetchOntProtocolOptions(selectedPositionForQuery, selection)).data;
        },
        enabled: Boolean(selectedPositionForQuery),
        refetchInterval: (query) => jobPollingInterval(10000, query),
    });
    const instrumentEvidenceError = deviceStatus.isError || protocolOptions.isError;
    const effectiveProtocolOptions = instrumentEvidenceError ? undefined : protocolOptions.data;
    const selectedOption: OntProtocolOption | undefined = effectiveProtocolOptions?.options[0];

    const notificationsQuery = useQuery({
        queryKey: ['ont-notifications'],
        queryFn: async () => (await fetchOntNotifications()).data,
        enabled: minknowReachable && typeof fetchOntNotifications === 'function' && (notificationsOpen || Boolean(data?.host_info)),
        retry: false,
        refetchInterval: notificationsOpen ? 15000 : 30000,
    });
    const notifications = useMemo(
        () => notificationsQuery.data?.notifications ?? [],
        [notificationsQuery.data?.notifications],
    );
    const unreadNotificationCount = useMemo(
        () => notifications.filter((item) => !item.read).length,
        [notifications],
    );
    const markReadMutation = useMutation({
        mutationFn: async (ids: string[]) => (await markOntNotificationsRead(ids)).data,
        onSuccess: () => void notificationsQuery.refetch(),
    });

    const samplesQuery = useInfiniteQuery({
        queryKey: ['molbio-ngs-summaries', exactDomainExperimentId, 'samples'],
        initialPageParam: undefined as string | undefined,
        queryFn: ({ pageParam, signal }) => fetchMolBioNgsSummaries(exactDomainExperimentId as string, 'samples', { limit: 50, cursor: pageParam }, signal),
        getNextPageParam: (page) => page.next_cursor ?? undefined,
        enabled: exactDomainExperimentId !== null,
        retry: false,
    });
    const currentSamples = useMemo(
        () => (samplesQuery.data?.pages.flatMap((page) => page.items) ?? []).filter((sample) => Boolean(sample.current_revision_id)),
        [samplesQuery.data],
    );
    const selectedSample = exactDomainExperimentId && sampleSelection?.domainId === exactDomainExperimentId
        ? currentSamples.find((sample) => sample.id === sampleSelection.sampleId) ?? null
        : null;

    const pinnedSampleRevisionQuery = useQuery({
        queryKey: [
            'molbio-ngs-pinned-sample-revision',
            exactDomainExperimentId,
            requestedSampleRevision?.resourceId,
            requestedSampleRevision?.revisionId,
        ],
        queryFn: async () => {
            if (!exactDomainExperimentId || !requestedSampleRevision) {
                throw new Error('Exact Domain Experiment, sample ID, and sample revision ID are required.');
            }
            const revision = await fetchMolBioNgsSampleRevision(
                exactDomainExperimentId,
                requestedSampleRevision.resourceId,
                requestedSampleRevision.revisionId,
            );
            if (
                revision.sample_id !== requestedSampleRevision.resourceId
                || revision.id !== requestedSampleRevision.revisionId
                || revision.global_domain_experiment_id !== exactDomainExperimentId
            ) {
                throw new Error('Pinned sample revision response does not match the exact URL-owned identity.');
            }
            return revision;
        },
        enabled: exactDomainExperimentId !== null && requestedSampleRevision !== null,
        retry: false,
    });
    const pinnedReferenceRevisionQuery = useQuery({
        queryKey: [
            'molbio-ngs-pinned-reference-revision',
            requestedReferenceRevision?.resourceId,
            requestedReferenceRevision?.revisionId,
        ],
        queryFn: async () => {
            if (!requestedReferenceRevision) {
                throw new Error('Reference ID and reference revision ID are required.');
            }
            const revision = await fetchMolBioNgsReferenceRevision(
                requestedReferenceRevision.resourceId,
                requestedReferenceRevision.revisionId,
            );
            if (
                revision.reference_id !== requestedReferenceRevision.resourceId
                || revision.id !== requestedReferenceRevision.revisionId
                || (exactDomainExperimentId !== null && revision.global_domain_experiment_id !== exactDomainExperimentId)
            ) {
                throw new Error('Pinned reference revision response does not match the exact URL-owned identity.');
            }
            return revision;
        },
        enabled: requestedReferenceRevision !== null,
        retry: false,
    });

    const filterByExperiment = Boolean(exactDomainExperimentId) && historyScope === 'experiment';
    const queryExperimentGroup = filterByExperiment ? (exactDomainExperimentId as string) : undefined;

    const durableRunsQuery = useInfiniteQuery({
        queryKey: ['ont-instrument-runs', queryExperimentGroup ?? 'all'],
        initialPageParam: 0,
        queryFn: ({ pageParam }) => fetchOntInstrumentRuns(RUN_HISTORY_PAGE_SIZE, {
            ...(queryExperimentGroup ? { experimentGroup: queryExperimentGroup } : {}),
            offset: pageParam,
        }),
        getNextPageParam: (lastPage, pages) => (lastPage.length < RUN_HISTORY_PAGE_SIZE
            ? undefined
            : pages.reduce((count, page) => count + page.length, 0)),
        enabled: true,
        retry: false,
        refetchInterval: (query) => (query.state.data?.pages.some((page) => page.some((run) =>
            (!filterByExperiment || run.experiment_group === exactDomainExperimentId)
            && ['starting', 'running', 'paused', 'stopping', 'unknown'].includes(run.status as string)))
            ? jobPollingInterval(3000, query)
            : false),
    });
    const durableRuns = useMemo(() => {
        const flat = durableRunsQuery.data?.pages.flat() ?? [];
        return filterByExperiment && exactDomainExperimentId
            ? flat.filter((run) => run.experiment_group === exactDomainExperimentId)
            : flat;
    }, [durableRunsQuery.data, filterByExperiment, exactDomainExperimentId]);
    const effectiveSelectedRunGeneration = selectedRunGeneration ?? requestedRunGeneration;
    const selectedGenerationQuery = useQuery({
        queryKey: [
            'ont-instrument-run-generation',
            queryExperimentGroup ?? 'all',
            effectiveSelectedRunGeneration?.runId,
            effectiveSelectedRunGeneration?.observedGeneration,
        ],
        queryFn: async () => {
            const generation = await fetchOntInstrumentRunGeneration(
                effectiveSelectedRunGeneration?.runId as string,
                effectiveSelectedRunGeneration?.observedGeneration as number,
            );
            if (filterByExperiment && generation.experiment_group !== exactDomainExperimentId) {
                throw new Error('Persisted run generation is not bound to the selected experiment.');
            }
            return generation;
        },
        enabled: effectiveSelectedRunGeneration !== null,
        retry: false,
    });

    const refreshDurableRuns = (run?: OntInstrumentRun) => {
        if (run) {
            setSelectedRunGeneration({ runId: run.id, observedGeneration: run.observed_generation });
        }
        void queryClient.invalidateQueries({ queryKey: ['ont-instrument-runs'] });
        void durableRunsQuery.refetch();
    };

    const reconnectMk1d = useMutation({
        mutationFn: async () => (await requestMk1dReconnect()).data,
        onSuccess: () => void deviceStatus.refetch(),
    });

    const startRun = useMutation({
        mutationFn: async (buildPayload: () => Promise<OntRunIntentPayload>) => {
            if (!selectedDevice?.position) throw new Error('No instrument position selected.');
            const payload = await buildPayload();
            const intent = await createOntRunIntent(selectedDevice.position, payload);
            // Select and refresh the durable BMS ledger immediately. The subsequent
            // physical-start revalidation never becomes the sole run-history authority.
            refreshDurableRuns(intent.data);
            setMessage(`Starting run ${intent.data.id} in MinKNOW…`);
            const started = await startOntRunIntent(intent.data.id, {
                confirm_start: true,
                intent_generation: intent.data.observed_generation,
            });
            return started.data;
        },
        onSuccess: (run) => {
            refreshDurableRuns(run);
            setMessage(`Run ${run.id} started in MinKNOW (${run.status}).`);
            void deviceStatus.refetch();
        },
        onError: (error) => {
            setMessage(errorMessage(error, 'The run could not be started'));
            void durableRunsQuery.refetch();
        },
    });

    const createExperimentMutation = useMutation({
        mutationFn: async (name: string) => {
            if (!project) throw new Error('Choose a Project first.');
            const global = await createGlobalExperiment(project.id, {
                schema: 'bms.global-experiment.v2',
                name,
                objective: '',
                description: 'ONT sequencing experiment',
                status: 'active',
                tags: ['bns-project-workspace'],
                change_summary: 'Created from ONT instrument panel',
            });
            const domain = await createDomainExperiment(project.id, global.id, {
                schema: 'bms.domain-experiment.v4',
                domain_kind: 'ngs_molbio',
                domain_contract_version: '3',
                name,
                objective: '',
                status: 'draft',
                tags: ['bns-project-workspace'],
                source_receipt_ids: [],
                dataset_revision_ids: [],
                change_summary: 'Created from ONT instrument panel',
                domain_payload: {
                    schema: 'bms.ngs-molbio-experiment.v2',
                    experiment_mode: 'molecular_design',
                    scientific_objective: '',
                    planned_capability_ids: [],
                    grouping_intent: [],
                    acceptance_criteria: [],
                    evidence_plan: [],
                },
            });
            return { projectId: project.id, globalExperimentId: global.id, domainExperimentId: domain.id, label: name };
        },
        onSuccess: (created) => {
            void queryClient.invalidateQueries({ queryKey: ['global-experiments', created.projectId] });
            void queryClient.invalidateQueries({ queryKey: ['molbio-ngs-project-domain-experiments', created.projectId] });
            void queryClient.invalidateQueries({ queryKey: ['project-manager', 'attachment-workspaces', created.projectId] });
            chooseDestination(created.projectId, {
                globalExperimentId: created.globalExperimentId,
                domainExperimentId: created.domainExperimentId,
                label: created.label,
            });
        },
    });

    const stopRun = useMutation({
        mutationFn: async (runId: string) => (await stopOntInstrumentRun(runId)).data,
        onSuccess: (run) => {
            refreshDurableRuns(run);
            setMessage(`Stop sent to MinKNOW for run ${run.id} (${run.status}). Data collected so far is kept.`);
            void deviceStatus.refetch();
        },
        onError: (error) => setMessage(errorMessage(error, 'The run could not be stopped')),
    });

    const initialLinkExpanded = Boolean(projectId || globalExperimentId || domainExperimentId);
    const destinationNote = !project
        ? null
        : destinations.isError
            ? `Experiments could not be loaded: ${errorMessage(destinations.error, 'unknown error')}. You can still start a standalone run.`
            : destinations.isLoading
                ? 'Loading experiments for this Project…'
                : !choices.length
                    ? 'No experiment in this Project yet. Create one above or start a standalone run.'
                    : !destination
                        ? 'Run will start standalone unless you select an Experiment above.'
                        : !exactDomainExperimentId
                            ? 'Run will start standalone and can be linked to an experiment later.'
                            : null;

    const activeRuns = durableRuns.filter((run) => run.can_stop || run.status === 'stopping' || (run.status as string) === 'paused');
    const trackedActivePositions = useMemo(
        () => new Set(activeRuns.map((run) => run.position_id).filter(Boolean)),
        [activeRuns],
    );
    const availableCount = useMemo(() => devices.filter((device) => device.available_for_run).length, [devices]);
    const selectedGeneration = selectedGenerationQuery.data;

    const diskSpace = data?.disk_space;
    const diskUsedPercent = diskSpace && diskSpace.bytes_capacity > 0
        ? Math.min(100, Math.round((diskSpace.bytes_used / diskSpace.bytes_capacity) * 100))
        : 0;
    const hostInfo = data?.host_info;
    const versionParts = [
        hostInfo?.minknow_version ? `MinKNOW ${hostInfo.minknow_version}` : null,
        hostInfo?.bream_version ? `Bream ${hostInfo.bream_version}` : null,
        hostInfo?.basecaller_version ? `Basecaller ${hostInfo.basecaller_version}` : null,
    ].filter(Boolean);

    const selectedGenerationIsCompleted = Boolean(
        selectedGeneration
        && ['completed', 'stopped', 'failed'].includes(selectedGeneration.status)
        && !activeRuns.some((r) => r.run_id === selectedGeneration.run_id),
    );

    const samplesLoadedCount = samplesQuery.data
        ? samplesQuery.data.pages.reduce((count, page) => count + page.items.length, 0)
        : 0;
    const samplesTotalCount = samplesQuery.data ? samplesQuery.data.pages[0].total : null;

    return (
        <section className="space-y-5 rounded-2xl border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-5 shadow-lg shadow-black/10">
            <div className="flex flex-wrap items-start justify-between gap-4">
                <div className="space-y-2">
                    <div className="flex flex-wrap items-center gap-2">
                        <h2 className="text-xl font-semibold text-[var(--text-primary)]">ONT instrument control</h2>
                        <span className="rounded-full border border-[color-mix(in_srgb,var(--accent-primary)_40%,transparent)] bg-[color-mix(in_srgb,var(--accent-primary)_10%,transparent)] px-2 py-1 text-xs font-semibold uppercase tracking-wide text-[var(--accent-primary)]">
                            Mk1D / MinKNOW
                        </span>
                    </div>
                    <p className="max-w-2xl text-sm text-[var(--text-secondary)]">
                        Pick an ONT position, run diagnostics or configure a sequencing run, and monitor live MinKNOW telemetry. BNS tracks the run and picks up its reads when it finishes. Reconnect only works on this computer, not over Tailnet.
                    </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                    <button
                        type="button"
                        onClick={() => setNotificationsOpen(true)}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-2 text-sm text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]"
                    >
                        <span>Notifications</span>
                        {unreadNotificationCount > 0 ? (
                            <span className="rounded-full bg-[var(--warning)] px-1.5 py-0.5 text-[10px] font-bold leading-none text-black">
                                {unreadNotificationCount}
                            </span>
                        ) : null}
                    </button>
                    <button
                        type="button"
                        onClick={() => onAnalyzeExistingData()}
                        className="rounded-lg border border-[var(--border-primary)] px-3 py-2 text-sm text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]"
                    >
                        Data Analysis
                    </button>
                    <button
                        type="button"
                        disabled={reconnectMk1d.isPending}
                        onClick={() => {
                            if (window.confirm('Reconnect Mk1D is a fixed recovery action for this local BNS host only. It starts MinKNOW only when inactive and recreates bms-host-agent. It does not start sequencing, a hardware check, alter a flow cell, or restart active MinKNOW. Continue?')) {
                                reconnectMk1d.mutate();
                            }
                        }}
                        className="rounded-lg border border-[color-mix(in_srgb,var(--accent-primary)_40%,transparent)] px-3 py-2 text-sm font-semibold text-[var(--accent-primary)] hover:bg-[color-mix(in_srgb,var(--accent-primary)_10%,transparent)] disabled:cursor-not-allowed disabled:opacity-50"
                    >
                        {reconnectMk1d.isPending ? 'Reconnecting Mk1D…' : 'Reconnect Mk1D (local host)'}
                    </button>
                </div>
            </div>

            {requestedSampleRevision || requestedReferenceRevision || requestedPinnedRevisions.sample.error || requestedPinnedRevisions.reference.error ? (
                <details className="space-y-3 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-4" open>
                    <summary className="cursor-pointer text-sm font-semibold text-[var(--text-primary)]">Saved sample and reference versions</summary>
                    <div>
                        <p className="mt-1 text-xs text-[var(--text-secondary)]">
                            These saved versions are read-only. Opening this link keeps the recorded versions selected.
                        </p>
                    </div>
                    {requestedPinnedRevisions.sample.error ? (
                        <p role="alert" className="rounded-lg border border-[color-mix(in_srgb,var(--warning)_40%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] p-3 text-sm text-[var(--warning)]">{requestedPinnedRevisions.sample.error} No exact sample revision was fetched.</p>
                    ) : null}
                    {requestedPinnedRevisions.reference.error ? (
                        <p role="alert" className="rounded-lg border border-[color-mix(in_srgb,var(--warning)_40%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] p-3 text-sm text-[var(--warning)]">{requestedPinnedRevisions.reference.error} No exact reference revision was fetched.</p>
                    ) : null}
                    {requestedSampleRevision && !exactDomainExperimentId ? (
                        <p role="alert" className="rounded-lg border border-[color-mix(in_srgb,var(--warning)_40%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] p-3 text-sm text-[var(--warning)]">Exact pinned sample revision requires the URL-owned Domain Experiment context. No exact sample revision was fetched.</p>
                    ) : null}
                    {pinnedSampleRevisionQuery.isLoading ? <p className="text-sm text-[var(--text-secondary)]">Loading exact pinned sample revision…</p> : null}
                    {pinnedSampleRevisionQuery.isError ? (
                        <p role="alert" className="rounded-lg border border-[color-mix(in_srgb,var(--warning)_40%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] p-3 text-sm text-[var(--warning)]">Exact pinned sample revision could not be loaded: {errorMessage(pinnedSampleRevisionQuery.error, 'unknown pinned sample revision failure')}</p>
                    ) : null}
                    {pinnedSampleRevisionQuery.data ? (
                        <div className="space-y-2 rounded-lg border border-[color-mix(in_srgb,var(--accent-primary)_30%,transparent)] bg-[color-mix(in_srgb,var(--accent-primary)_5%,transparent)] p-3 text-xs text-[var(--text-secondary)]">
                            <div className="font-semibold text-[var(--text-primary)]">Exact pinned sample revision</div>
                            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                                <div>Sample ID: <span className="break-all font-mono text-[var(--text-primary)]">{pinnedSampleRevisionQuery.data.sample_id}</span></div>
                                <div>Revision ID: <span className="break-all font-mono text-[var(--text-primary)]">{pinnedSampleRevisionQuery.data.id}</span></div>
                                <div>Revision number: <span className="text-[var(--text-primary)]">{pinnedSampleRevisionQuery.data.revision_number}</span></div>
                                <div>Domain Experiment ID: <span className="break-all font-mono text-[var(--text-primary)]">{pinnedSampleRevisionQuery.data.global_domain_experiment_id}</span></div>
                                <div>Name: <span className="text-[var(--text-primary)]">{pinnedSampleRevisionQuery.data.payload.name}</span></div>
                                <div>Sample kind: <span className="text-[var(--text-primary)]">{pinnedSampleRevisionQuery.data.payload.sample_kind}</span></div>
                                <div>Created at: <span className="text-[var(--text-primary)]">{pinnedSampleRevisionQuery.data.created_at}</span></div>
                                <div>Payload SHA-256: <span className="break-all font-mono text-[var(--text-primary)]">{pinnedSampleRevisionQuery.data.payload_sha256}</span></div>
                            </div>
                        </div>
                    ) : null}
                    {pinnedReferenceRevisionQuery.isLoading ? <p className="text-sm text-[var(--text-secondary)]">Loading exact pinned reference revision…</p> : null}
                    {pinnedReferenceRevisionQuery.isError ? (
                        <p role="alert" className="rounded-lg border border-[color-mix(in_srgb,var(--warning)_40%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] p-3 text-sm text-[var(--warning)]">Exact pinned reference revision could not be loaded: {errorMessage(pinnedReferenceRevisionQuery.error, 'unknown pinned reference revision failure')}</p>
                    ) : null}
                    {pinnedReferenceRevisionQuery.data ? (
                        <div className="space-y-2 rounded-lg border border-[color-mix(in_srgb,var(--accent-primary)_30%,transparent)] bg-[color-mix(in_srgb,var(--accent-primary)_5%,transparent)] p-3 text-xs text-[var(--text-secondary)]">
                            <div className="font-semibold text-[var(--text-primary)]">Exact pinned reference revision</div>
                            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                                <div>Reference ID: <span className="break-all font-mono text-[var(--text-primary)]">{pinnedReferenceRevisionQuery.data.reference_id}</span></div>
                                <div>Revision ID: <span className="break-all font-mono text-[var(--text-primary)]">{pinnedReferenceRevisionQuery.data.id}</span></div>
                                <div>Revision number: <span className="text-[var(--text-primary)]">{pinnedReferenceRevisionQuery.data.revision_number}</span></div>
                                <div>Domain Experiment ID: <span className="break-all font-mono text-[var(--text-primary)]">{pinnedReferenceRevisionQuery.data.global_domain_experiment_id}</span></div>
                                <div>Molecule type: <span className="text-[var(--text-primary)]">{pinnedReferenceRevisionQuery.data.molecule_type}</span></div>
                                <div>Topology: <span className="text-[var(--text-primary)]">{pinnedReferenceRevisionQuery.data.topology}</span></div>
                                <div>Canonical FASTA SHA-256: <span className="break-all font-mono text-[var(--text-primary)]">{pinnedReferenceRevisionQuery.data.canonical_fasta_sha256}</span></div>
                                <div>Payload SHA-256: <span className="break-all font-mono text-[var(--text-primary)]">{pinnedReferenceRevisionQuery.data.payload_sha256}</span></div>
                            </div>
                        </div>
                    ) : null}
                </details>
            ) : null}

            {/* Host Status, Positions, Available, Disk Space */}
            <div className={`grid gap-3 ${diskSpace ? 'md:grid-cols-4' : 'md:grid-cols-3'}`}>
                <div className="rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-3">
                    <div className="flex items-center justify-between gap-2 text-xs uppercase tracking-wide text-[var(--text-secondary)]">
                        <span>MinKNOW link</span>
                        {!deviceStatus.isLoading && data?.implementation_status ? (
                            <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold normal-case tracking-normal ${statusBadgeClass(data.implementation_status)}`}>
                                {statusLabel(data.implementation_status)}
                            </span>
                        ) : null}
                    </div>
                    <div className="mt-1 text-base font-semibold text-[var(--text-primary)]">
                        {deviceStatus.isLoading ? 'Checking…' : statusLabel(data?.implementation_status)}
                    </div>
                    {versionParts.length ? (
                        <div className="mt-1 text-[11px] text-[var(--text-secondary)]">{versionParts.join(' · ')}</div>
                    ) : null}
                </div>
                <div className="rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-3">
                    <div className="text-xs uppercase tracking-wide text-[var(--text-secondary)]">Positions</div>
                    <div className="mt-1 text-base font-semibold text-[var(--text-primary)]">
                        {minknowReachable ? devices.length : '—'}
                    </div>
                </div>
                <div className="rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-3">
                    <div className="text-xs uppercase tracking-wide text-[var(--text-secondary)]">Available</div>
                    <div className="mt-1 text-base font-semibold text-[var(--text-primary)]">
                        {minknowReachable ? availableCount : '—'}
                    </div>
                </div>
                {diskSpace ? (
                    <div className="rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-3">
                        <div className="flex items-center justify-between gap-2 text-xs uppercase tracking-wide text-[var(--text-secondary)]">
                            <span>Disk Space</span>
                            {diskSpace.recommended_for_stopping ? (
                                <span className="rounded-full border border-[color-mix(in_srgb,var(--error)_45%,transparent)] bg-[color-mix(in_srgb,var(--error)_15%,transparent)] px-1.5 py-0.5 text-[10px] font-bold text-[var(--error)]">
                                    Stop Recommended
                                </span>
                            ) : diskSpace.recommended_for_alert ? (
                                <span className="rounded-full border border-[color-mix(in_srgb,var(--warning)_45%,transparent)] bg-[color-mix(in_srgb,var(--warning)_15%,transparent)] px-1.5 py-0.5 text-[10px] font-bold text-[var(--warning)]">
                                    Low Space
                                </span>
                            ) : null}
                        </div>
                        <div className="mt-1 text-sm font-semibold text-[var(--text-primary)]">
                            {formatStorageBytes(diskSpace.bytes_available)} free
                            <span className="ml-1 text-xs font-normal text-[var(--text-secondary)]">
                                / {formatStorageBytes(diskSpace.bytes_capacity)}
                            </span>
                        </div>
                        <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-secondary)]">
                            <div
                                className="h-full transition-all"
                                style={{
                                    width: `${diskUsedPercent}%`,
                                    background: diskSpace.recommended_for_stopping
                                        ? 'var(--error)'
                                        : diskSpace.recommended_for_alert
                                            ? 'var(--warning)'
                                            : 'var(--accent-primary)',
                                }}
                            />
                        </div>
                    </div>
                ) : null}
            </div>

            {!deviceStatus.isLoading && data && data.implementation_status !== 'configured' ? (
                <div
                    role="status"
                    className="rounded-lg border border-[color-mix(in_srgb,var(--warning)_40%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] p-3 text-sm text-[var(--warning)]"
                >
                    <span className="font-semibold">{statusLabel(data.implementation_status)}:</span>{' '}
                    {data.message || 'Check the local MinKNOW service and host agent connection.'}
                </div>
            ) : null}

            {instrumentEvidenceError ? (
                <p role="alert" className="rounded-lg border border-[color-mix(in_srgb,var(--warning)_40%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] p-3 text-sm text-[var(--warning)]">
                    Device or protocol status could not be refreshed. Refresh the connection before starting sequencing.
                </p>
            ) : null}

            {reconnectMk1d.isPending || reconnectMk1d.data || reconnectMk1d.isError ? (
                <div className="rounded-xl border border-[color-mix(in_srgb,var(--accent-primary)_40%,transparent)] bg-[color-mix(in_srgb,var(--accent-primary)_10%,transparent)] p-4 text-sm text-[var(--accent-primary)]">
                    <div className="font-semibold">Reconnect result</div>
                    {reconnectMk1d.isPending ? <p className="mt-1">Reconnecting MinKNOW and the host agent…</p> : null}
                    {reconnectMk1d.data ? (
                        <div className="mt-2 space-y-1 text-xs">
                            <div>Receipt: {reconnectMk1d.data.receipt.receipt_id} · {reconnectMk1d.data.receipt.status}</div>
                            <div>MinKNOW stage: {reconnectMk1d.data.receipt.minknow}</div>
                            <div>Host-agent recreate: {reconnectMk1d.data.receipt.host_agent_recreate} · read-only health/status verification: {reconnectMk1d.data.receipt.host_agent_health}</div>
                            <div>Post-action device status observed: {reconnectMk1d.data.device_status_observed ? 'yes' : 'no'}</div>
                            {reconnectMk1d.data.connected
                                ? <div>Connection is confirmed by a post-recovery Mk1D observation with no connection error.</div>
                                : <div>Mk1D is not confirmed connected until a post-recovery device status is observed with no connection error.</div>}
                        </div>
                    ) : null}
                    {reconnectMk1d.isError ? <p className="mt-1 text-[var(--warning)]">Reconnect failed. Check the local API and reconnect helper.</p> : null}
                </div>
            ) : null}

            <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_400px]">
                <OntPositionControls
                    devices={devices}
                    selectedDevice={selectedDevice}
                    onSelectPosition={setSelectedPosition}
                    minknowReachable={minknowReachable}
                    statusMessage={data?.message}
                    onRefreshDevices={() => void deviceStatus.refetch()}
                    trackedActivePositions={trackedActivePositions}
                    exactDomainExperimentId={exactDomainExperimentId}
                    selectedSampleId={selectedSample?.id ?? null}
                    onRunAdopted={(run) => {
                        refreshDurableRuns(run);
                        void deviceStatus.refetch();
                    }}
                    onOpenReport={setReportTarget}
                />

                <OntRunSetupWizard
                    projects={projects}
                    selectedProject={project}
                    choices={choices}
                    destination={destination}
                    destinationsLoading={destinations.isLoading}
                    destinationsError={destinations.isError}
                    onRetryDestinations={() => void destinations.refetch()}
                    onChooseDestination={(id, choice) => chooseDestination(id, choice)}
                    domainIntentBlocker={null}
                    destinationNote={destinationNote}
                    initialLinkExpanded={initialLinkExpanded}
                    onCreateExperiment={async (name) => {
                        await createExperimentMutation.mutateAsync(name);
                    }}
                    creatingExperiment={createExperimentMutation.isPending}
                    createExperimentError={createExperimentMutation.isError ? errorMessage(createExperimentMutation.error, 'Experiment could not be created') : null}
                    exactDomainExperimentId={exactDomainExperimentId}
                    samples={currentSamples}
                    samplesLoadedCount={samplesLoadedCount}
                    samplesTotalCount={samplesTotalCount}
                    samplesLoading={samplesQuery.isLoading}
                    samplesHasNextPage={Boolean(samplesQuery.hasNextPage)}
                    samplesFetchingNextPage={samplesQuery.isFetchingNextPage}
                    samplesErrorMessage={samplesQuery.isError ? errorMessage(samplesQuery.error, 'unknown sample query failure') : null}
                    onFetchMoreSamples={() => void samplesQuery.fetchNextPage()}
                    selectedSample={selectedSample}
                    onSelectSample={(sampleId) => setSampleSelection(
                        exactDomainExperimentId && sampleId ? { domainId: exactDomainExperimentId, sampleId } : null,
                    )}
                    selectedDevice={selectedDevice}
                    hostInfo={hostInfo}
                    effectiveProtocolOptions={effectiveProtocolOptions}
                    selectedOption={selectedOption}
                    instrumentEvidenceError={instrumentEvidenceError}
                    selectedKit={selectedKit}
                    onSelectKit={setSelectedKit}
                    selectedExpansionKits={selectedExpansionKits}
                    onChangeExpansionKits={setSelectedExpansionKits}
                    selectedProtocolId={selectedProtocolId}
                    onSelectProtocolId={setSelectedProtocolId}
                    basecallingEnabled={basecallingEnabled}
                    onChangeBasecallingEnabled={setBasecallingEnabled}
                    runHours={runHours}
                    onChangeRunHours={setRunHours}
                    startPending={startRun.isPending}
                    onSubmitRun={(buildPayload) => startRun.mutate(buildPayload)}
                    activeRuns={activeRuns}
                    stopPending={stopRun.isPending}
                    onStopRun={(runId) => stopRun.mutate(runId)}
                    message={message}
                />
            </div>

            {activeRuns.map((run) => (
                <OntRunLiveStats
                    key={run.run_id}
                    runId={run.run_id}
                    mode="active"
                    runStatus={run.status}
                    canStop={run.can_stop}
                    onRunMutated={() => {
                        void deviceStatus.refetch();
                        void durableRunsQuery.refetch();
                    }}
                    onOpenReport={() => setReportTarget({ kind: 'bms', runId: run.run_id })}
                />
            ))}

            <div className="space-y-4 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                        <h3 className="text-sm font-semibold uppercase tracking-wide text-[var(--text-secondary)]">Run history</h3>
                        <p className="mt-1 text-xs text-[var(--text-secondary)]">
                            {filterByExperiment ? 'Sequencing runs saved to the selected experiment.' : 'All recent Mk1D sequencing runs.'}
                        </p>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                        {exactDomainExperimentId ? (
                            <div className="inline-flex rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-0.5 text-xs">
                                <button
                                    type="button"
                                    onClick={() => setHistoryScope('all')}
                                    className={`rounded-md px-2.5 py-1 font-medium ${historyScope === 'all' ? 'bg-[var(--accent-primary)] text-[var(--text-on-accent)]' : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}`}
                                >
                                    All runs
                                </button>
                                <button
                                    type="button"
                                    onClick={() => setHistoryScope('experiment')}
                                    className={`rounded-md px-2.5 py-1 font-medium ${historyScope === 'experiment' ? 'bg-[var(--accent-primary)] text-[var(--text-on-accent)]' : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}`}
                                >
                                    Selected experiment only
                                </button>
                            </div>
                        ) : null}
                        <button
                            type="button"
                            onClick={() => void durableRunsQuery.refetch()}
                            className="text-sm text-[var(--text-action)] disabled:cursor-not-allowed disabled:opacity-50"
                        >
                            Refresh history
                        </button>
                    </div>
                </div>
                {durableRunsQuery.isError ? (
                    <p role="alert" className="rounded-lg border border-[color-mix(in_srgb,var(--warning)_40%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] p-3 text-sm text-[var(--warning)]">
                        Durable ONT runs could not be loaded: {errorMessage(durableRunsQuery.error, 'unknown run-ledger failure')}
                    </p>
                ) : null}
                <label className="block text-xs font-semibold text-[var(--text-secondary)]">Saved run
                    <select
                        value={effectiveSelectedRunGeneration ? runSelectionKey({ run_id: effectiveSelectedRunGeneration.runId, observed_generation: effectiveSelectedRunGeneration.observedGeneration }) : ''}
                        onChange={(event) => {
                            const run = durableRuns.find((candidate) => runSelectionKey(candidate) === event.target.value);
                            setSelectedRunGeneration(run ? { runId: run.run_id, observedGeneration: run.observed_generation } : null);
                        }}
                        disabled={durableRunsQuery.isLoading}
                        className="mt-1 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-sm text-[var(--text-primary)] disabled:opacity-50"
                    >
                        <option value="">Choose a run…</option>
                        {durableRuns.map((run: OntRunSummary) => (
                            <option key={runSelectionKey(run)} value={runSelectionKey(run)}>
                                {run.sample_id || run.run_id} · {run.status} · version {run.observed_generation}
                            </option>
                        ))}
                    </select>
                </label>
                {durableRunsQuery.isSuccess ? (
                    <div className="flex flex-wrap items-center gap-3 text-xs text-[var(--text-secondary)]">
                        <span>{durableRuns.length} {durableRuns.length === 1 ? 'run' : 'runs'} loaded{durableRunsQuery.hasNextPage ? ' · older runs available' : ''}</span>
                        {durableRunsQuery.hasNextPage ? (
                            <button
                                type="button"
                                disabled={durableRunsQuery.isFetchingNextPage}
                                onClick={() => void durableRunsQuery.fetchNextPage()}
                                className="text-sm text-[var(--text-action)] disabled:cursor-not-allowed disabled:opacity-50"
                            >
                                {durableRunsQuery.isFetchingNextPage ? 'Loading older runs…' : 'Load older runs'}
                            </button>
                        ) : null}
                    </div>
                ) : null}
                {requestedRunGeneration ? (
                    <p className="text-xs text-[var(--text-secondary)]">
                        Reopening URL-owned exact run generation {requestedRunGeneration.runId} · {requestedRunGeneration.observedGeneration}.
                    </p>
                ) : null}
                {selectedGenerationQuery.isLoading ? <p className="text-sm text-[var(--text-secondary)]">Loading exact persisted run generation…</p> : null}
                {selectedGenerationQuery.isError ? (
                    <p role="alert" className="rounded-lg border border-[color-mix(in_srgb,var(--warning)_40%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] p-3 text-sm text-[var(--warning)]">
                        Exact run generation could not be reopened: {errorMessage(selectedGenerationQuery.error, 'unknown generation query failure')}
                    </p>
                ) : null}
                {selectedGeneration ? (
                    <div className="space-y-3 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-4 text-xs text-[var(--text-secondary)]">
                        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                            <div><div className="uppercase tracking-wide">Run ID</div><div className="mt-1 break-all font-mono text-[var(--text-primary)]">{selectedGeneration.run_id}</div></div>
                            <div><div className="uppercase tracking-wide">Status</div><div className="mt-1 text-[var(--text-primary)]">{selectedGeneration.status}</div></div>
                            <div><div className="uppercase tracking-wide">Observed generation</div><div className="mt-1 text-[var(--text-primary)]">{selectedGeneration.observed_generation}</div></div>
                            <div><div className="uppercase tracking-wide">Position ID</div><div className="mt-1 break-all font-mono text-[var(--text-primary)]">{selectedGeneration.position_id}</div></div>
                            <div><div className="uppercase tracking-wide">Created at</div><div className="mt-1 text-[var(--text-primary)]">{selectedGeneration.created_at}</div></div>
                            <div><div className="uppercase tracking-wide">Observed at</div><div className="mt-1 text-[var(--text-primary)]">{selectedGeneration.observed_at}</div></div>
                            <div><div className="uppercase tracking-wide">Stable sample ID</div><div className="mt-1 break-all font-mono text-[var(--text-primary)]">{selectedGeneration.sample_id ?? 'not bound'}</div></div>
                            <div><div className="uppercase tracking-wide">Experiment group / Domain ID</div><div className="mt-1 break-all font-mono text-[var(--text-primary)]">{selectedGeneration.experiment_group ?? 'not bound'}</div></div>
                        </div>
                        <div>Terminal manifest SHA-256: <span className="break-all font-mono text-[var(--text-primary)]">{selectedGeneration.terminal_manifest_sha256 ?? 'not published'}</span></div>

                        <div className="flex flex-wrap gap-2">
                            <Link
                                to={contextHref('/ngs', { section: 'raw-signal', run_id: selectedGeneration.run_id })}
                                className="inline-flex rounded-lg border border-[var(--border-primary)] px-3 py-2 font-semibold text-[var(--text-action)] hover:bg-[var(--bg-tertiary)]"
                            >
                                Raw signal for this run
                            </Link>
                            {['completed', 'stopped'].includes(selectedGeneration.status) && selectedGeneration.output_counts.pod5 > 0 ? (
                                <OntRunAnalyzeHandoff
                                    runId={selectedGeneration.run_id}
                                    onAnalyzeExistingData={onAnalyzeExistingData}
                                    onErrorMessage={setMessage}
                                />
                            ) : null}
                            <button
                                type="button"
                                onClick={() => setReportTarget({ kind: 'bms', runId: selectedGeneration.run_id })}
                                className="inline-flex rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-2 font-semibold text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]"
                            >
                                View MinKNOW Report
                            </button>
                            <Link
                                to={contextHref('/ngs', {
                                    section: 'instrument-runs',
                                    run_id: selectedGeneration.run_id,
                                    observed_generation: String(selectedGeneration.observed_generation),
                                })}
                                className="inline-flex rounded-lg border border-[var(--border-primary)] px-3 py-2 font-semibold text-[var(--text-action)] hover:bg-[var(--bg-tertiary)]"
                            >
                                Reopen exact persisted generation
                            </Link>
                        </div>

                        {selectedGenerationIsCompleted ? (
                            <div className="pt-2">
                                <OntRunLiveStats
                                    runId={selectedGeneration.run_id}
                                    mode="completed"
                                    runStatus={selectedGeneration.status}
                                    onOpenReport={() => setReportTarget({ kind: 'bms', runId: selectedGeneration.run_id })}
                                />
                            </div>
                        ) : null}
                    </div>
                ) : null}
            </div>

            <OntNotificationsDrawer
                open={notificationsOpen}
                onClose={() => setNotificationsOpen(false)}
                notifications={notifications}
                isLoading={notificationsQuery.isLoading}
                isError={notificationsQuery.isError}
                onRefresh={() => void notificationsQuery.refetch()}
                onMarkRead={(ids) => markReadMutation.mutate(ids)}
                markingRead={markReadMutation.isPending}
            />

            <OntRunReportModal
                target={reportTarget}
                onClose={() => setReportTarget(null)}
            />
        </section>
    );
}
