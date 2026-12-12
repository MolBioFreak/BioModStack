import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query';
import {
    activateExecutionTarget, activeExecutionTargetJobIds, createGcpInstance, deactivateExecutionTarget,
    deleteGcpInstance, dismissExecutionTarget, EXECUTION_TARGET_STORAGE_KEY, fetchExecutionTargets,
    formatGcpActionConfirmMessage, formatRemoteTargetApiError, getGcpConfig,
    inferExecutionTargetProvider, isValidGcpMachinePreset, isValidGcpProviderConfig, readGcpTargetSummary,
    refreshGcpExecutionTargets, startGcpInstance, stopGcpInstance, type GcpCreateInstanceRequest, type GcpWorkerRole,
} from '../lib/api';
import { formatGcpMsaProfileLabel, formatGcpWorkflowPackLabel, LOCAL_SSD_GIB_PER_DISK, summarizeGcpQuotaTiles } from '../lib/api/gcpAdvisor';
import { ExecutionTargetPartitionEditor, formatPartitionSummary, readPartitionPolicy } from './ExecutionTargetPartitionEditor';
import { GcpCreateVmModal } from './GcpCreateVmModal';
import { GcpQuotaTiles } from './GcpQuotaTiles';
import { IndependentProvisionPanel } from './dashboard/IndependentProvisionPanel';

type ExecutionTargetsQuery = Pick<UseQueryResult<Awaited<ReturnType<typeof fetchExecutionTargets>>>, 'data' | 'error' | 'isError' | 'isSuccess'>;
type VmActionKind = 'start' | 'stop' | 'delete';
type CardConfirmState = { kind: VmActionKind; instanceId: string; force: boolean } | null;

const ACTIVE_PRELOAD = new Set(['checking', 'transferring', 'verifying', 'cancelling', 'recovery_blocked']);
const CARD_CLS = 'flex flex-col gap-2 rounded-2xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] p-3';
const ACT_BTN = 'shrink-0 whitespace-nowrap rounded-xl border px-3 py-2 text-xs font-semibold disabled:opacity-50';
const STATUS_CLS = 'rounded-2xl border border-emerald-500/25 bg-emerald-500/10 p-3 text-sm text-emerald-200';

function clearSelectedTargetStorage(targetId: string | null | undefined): void {
    if (!targetId || typeof window === 'undefined') return;
    if (window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) === targetId) {
        window.sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
        window.dispatchEvent(new Event('bms:execution-target-change'));
    }
}

function gceBadgeCls(status: string): string {
    if (status === 'RUNNING') return 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200';
    if (status === 'PENDING' || status === 'PROVISIONING' || status === 'STAGING') return 'border-sky-500/40 bg-sky-500/15 text-sky-200';
    if (status === 'STOPPING' || status === 'SUSPENDING') return 'border-amber-500/40 bg-amber-500/15 text-amber-200';
    return 'border-slate-500/40 bg-slate-500/15 text-slate-300';
}

function InlineConfirm({ label, tone, message, confirmText, pending, disabled, onConfirm, onCancel }: {
    label: string; tone: 'sky' | 'amber' | 'red'; message: string; confirmText: string;
    pending: boolean; disabled: boolean; onConfirm: () => void; onCancel: () => void;
}) {
    const box = tone === 'sky' ? 'border-sky-500/30 bg-sky-500/10 text-sky-100'
        : tone === 'amber' ? 'border-amber-500/30 bg-amber-500/10 text-amber-100' : 'border-red-500/30 bg-red-500/10 text-red-100';
    const btn = tone === 'sky' ? 'border-sky-500/50 bg-sky-500/20 text-sky-100'
        : tone === 'amber' ? 'border-amber-500/50 bg-amber-500/20 text-amber-100' : 'border-red-500/60 bg-red-500/25 text-red-100';
    return (
        <div role="region" aria-label={label} className={`flex flex-wrap items-center justify-between gap-2 rounded-xl border p-2.5 text-xs ${box}`}>
            <span>{message}</span>
            <div className="flex items-center gap-2">
                <button type="button" disabled={disabled} onClick={onConfirm} className={`rounded-lg border px-2.5 py-1 text-xs font-semibold disabled:opacity-50 ${btn}`}>{confirmText}</button>
                <button type="button" disabled={pending} onClick={onCancel} className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1 text-xs text-[var(--text-secondary)]">Cancel</button>
            </div>
        </div>
    );
}

/** Collapsible GCP Compute Engine fleet row + popup Create VM modal to keep dashboard uncluttered. */
export function GcpWorkerFleet({ executionTargetsQuery, compact = false }: { executionTargetsQuery: ExecutionTargetsQuery; compact?: boolean }) {
    const queryClient = useQueryClient();
    const [panelOpen, setPanelOpen] = useState(false);
    const [createModalOpen, setCreateModalOpen] = useState(false);
    const [createInitialRole, setCreateInitialRole] = useState<GcpWorkerRole>('compute_worker');
    const [cardConfirm, setCardConfirm] = useState<CardConfirmState>(null);
    const [forceDetachTargetId, setForceDetachTargetId] = useState<string | null>(null);
    const [openPartitionTargetId, setOpenPartitionTargetId] = useState<string | null>(null);
    const [openProvisionTargetId, setOpenProvisionTargetId] = useState<string | null>(null);
    const submittingAttachRef = useRef<Set<string>>(new Set());
    const [submittingAttachIds, setSubmittingAttachIds] = useState<ReadonlySet<string>>(() => new Set());

    const gcpConfigQuery = useQuery({
        queryKey: ['gcp-provider-config'],
        queryFn: ({ signal }) => getGcpConfig(signal),
        retry: false, staleTime: 60_000, refetchOnWindowFocus: false,
    });
    const config = isValidGcpProviderConfig(gcpConfigQuery.data) ? gcpConfigQuery.data : null;
    const presets = config ? config.presets.filter(isValidGcpMachinePreset) : [];
    const quotas = config ? config.quotas : null;

    const invalidateAll = () => Promise.all([
        queryClient.invalidateQueries({ queryKey: ['execution-targets'] }),
        queryClient.invalidateQueries({ queryKey: ['gcp-provider-config'] }),
    ]);

    const discoverMut = useMutation({
        mutationFn: refreshGcpExecutionTargets,
        onMutate: () => resetFeedback('discover'),
        onSuccess: () => {
            setPanelOpen(true);
            return invalidateAll();
        },
    });
    const createMut = useMutation({
        mutationFn: (req: GcpCreateInstanceRequest) => createGcpInstance(req),
        onMutate: () => resetFeedback('create'),
        onSuccess: () => { setCreateModalOpen(false); setPanelOpen(true); },
        onSettled: invalidateAll,
    });
    const attachMut = useMutation({
        mutationFn: (instanceId: string) => {
            const target = executionTargetsQuery.data?.data.find((t) => inferExecutionTargetProvider(t) === 'gcp' && t.provider_instance_id === instanceId);
            const endpoint = target?.remote_root ? { ...(target.username ? { username: target.username } : {}), remote_root: target.remote_root } : undefined;
            return activateExecutionTarget(instanceId, endpoint, 'gcp');
        },
        onMutate: () => resetFeedback('attach'),
        onSettled: async (_d, _e, instanceId) => {
            try { await queryClient.invalidateQueries({ queryKey: ['execution-targets'] }); }
            finally { submittingAttachRef.current.delete(instanceId); setSubmittingAttachIds(new Set(submittingAttachRef.current)); }
        },
    });
    const { isError: attachIsError, variables: attachVars, reset: resetAttach } = attachMut;
    useEffect(() => {
        if (attachIsError && !executionTargetsQuery.isError && executionTargetsQuery.data?.data.some(
            (t) => inferExecutionTargetProvider(t) === 'gcp' && t.provider_instance_id === attachVars
                && t.active && t.state === 'ready' && t.setup?.phase === 'ready' && !t.last_error,
        )) resetAttach();
    }, [attachIsError, attachVars, resetAttach, executionTargetsQuery.data, executionTargetsQuery.isError]);

    const detachMut = useMutation({
        mutationFn: ({ targetId, force = false }: { targetId: string; force?: boolean }) => deactivateExecutionTarget(targetId, force ? { force: true } : undefined),
        onMutate: ({ force }) => { resetFeedback('detach'); if (!force) setForceDetachTargetId(null); },
        onSuccess: (res) => { setForceDetachTargetId(null); clearSelectedTargetStorage(res.data.id); return queryClient.invalidateQueries({ queryKey: ['execution-targets'] }); },
        onError: (err, vars) => { if (!vars.force && /unpulled|force=true/i.test(formatRemoteTargetApiError(err))) setForceDetachTargetId(vars.targetId); },
    });
    const dismissMut = useMutation({
        mutationFn: dismissExecutionTarget, onMutate: () => resetFeedback('dismiss'),
        onSuccess: () => queryClient.invalidateQueries({ queryKey: ['execution-targets'] }),
    });
    const vmActionMut = useMutation({
        mutationFn: ({ kind, instanceId, force = false }: { kind: VmActionKind; instanceId: string; targetId: string; force?: boolean }) => {
            const req = force ? { confirm: true, force: true } : { confirm: true };
            return kind === 'start' ? startGcpInstance(instanceId, { confirm: true })
                : kind === 'stop' ? stopGcpInstance(instanceId, req) : deleteGcpInstance(instanceId, req);
        },
        onMutate: ({ kind, force }) => { resetFeedback('vmAction'); if (!force && kind !== 'start') setCardConfirm((c) => (c ? { ...c, force: false } : null)); },
        onSuccess: (res, vars) => {
            if (vars.kind !== 'start') clearSelectedTargetStorage(res.target_id ?? vars.targetId);
            setCardConfirm(null);
            return invalidateAll();
        },
        onError: (err, vars) => {
            if (vars.kind === 'start' || vars.force) return;
            const st = (err as { response?: { status?: number } } | null)?.response?.status;
            if ((st == null || st === 409) && /unpulled remote results|unpulled|force=true/i.test(formatRemoteTargetApiError(err))) {
                setCardConfirm({ kind: vars.kind, instanceId: vars.instanceId, force: true });
            }
        },
    });

    const resetFeedback = (active: 'discover' | 'create' | 'attach' | 'detach' | 'dismiss' | 'vmAction') => {
        if (active !== 'discover') discoverMut.reset();
        if (active !== 'create') createMut.reset();
        if (active !== 'attach') attachMut.reset();
        if (active !== 'detach') { detachMut.reset(); setForceDetachTargetId(null); }
        if (active !== 'dismiss') dismissMut.reset();
        if (active !== 'vmAction') vmActionMut.reset();
    };
    const startAttach = (instanceId: string) => {
        if (submittingAttachRef.current.has(instanceId)) return;
        submittingAttachRef.current.add(instanceId);
        setSubmittingAttachIds(new Set(submittingAttachRef.current));
        attachMut.mutate(instanceId);
    };

    const gcpTargets = executionTargetsQuery.isError ? [] : (executionTargetsQuery.data?.data ?? []).filter((t) => inferExecutionTargetProvider(t) === 'gcp');
    const activeCount = gcpTargets.filter((t) => t.active && t.state === 'ready').length;
    const quotaSummary = summarizeGcpQuotaTiles(quotas);
    const openCreateModal = (role: GcpWorkerRole = 'compute_worker') => {
        createMut.reset();
        setCreateInitialRole(role);
        setCreateModalOpen(true);
    };
    const panelErr = vmActionMut.error ?? dismissMut.error ?? attachMut.error ?? detachMut.error;
    const vmErrPrefix = vmActionMut.variables?.kind === 'start' ? 'Start GCP VM failed' : vmActionMut.variables?.kind === 'stop' ? 'Stop GCP VM failed' : 'Delete GCP VM failed';
    const panelErrPrefix = vmActionMut.isError ? vmErrPrefix : dismissMut.isError ? 'Remove failed' : attachMut.isError ? 'Attach failed' : 'Detach failed';

    return (
        <div className={compact ? 'space-y-2' : 'space-y-3'} aria-label="GCP Compute Engine workers" data-bms-gcp-worker-fleet="true">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] px-3.5 py-2.5">
                <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
                    <button
                        type="button"
                        aria-expanded={panelOpen}
                        aria-controls="bms-gcp-workers-panel"
                        onClick={() => setPanelOpen((prev) => !prev)}
                        className="inline-flex items-center gap-1.5 text-left text-[11px] font-semibold uppercase tracking-[0.16em] text-[var(--text-secondary)] transition-colors hover:text-[var(--text-primary)]"
                    >
                        <span aria-hidden="true" className="text-[10px] text-[var(--text-muted)]">{panelOpen ? '▾' : '▸'}</span>
                        <span>GCP Compute Engine</span>
                    </button>
                    {config ? (
                        <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${config.configured && config.available ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200' : config.configured ? 'border-amber-500/40 bg-amber-500/15 text-amber-200' : 'border-slate-500/40 bg-slate-500/15 text-slate-300'}`}>
                            {config.configured && config.available ? 'Configured' : config.configured ? 'Unavailable' : 'Not configured'}
                        </span>
                    ) : gcpConfigQuery.isError || gcpConfigQuery.isSuccess ? (
                        <span className="text-xs text-[var(--text-muted)]">GCP status unavailable</span>
                    ) : null}
                    <span className={`rounded-full border px-2 py-0.5 text-[10px] font-medium tabular-nums ${activeCount > 0 ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200' : gcpTargets.length > 0 ? 'border-sky-500/40 bg-sky-500/10 text-sky-200' : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-muted)]'}`}>
                        {gcpTargets.length === 0 ? '0 VMs' : activeCount > 0 ? `${activeCount} active · ${gcpTargets.length} VM${gcpTargets.length === 1 ? '' : 's'}` : `${gcpTargets.length} VM${gcpTargets.length === 1 ? '' : 's'}`}
                    </span>
                    {quotaSummary?.compactBadge && (
                        <span className="hidden text-[11px] text-[var(--text-muted)] sm:inline">{quotaSummary.compactBadge}</span>
                    )}
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                    <button
                        type="button"
                        aria-expanded={panelOpen}
                        aria-controls="bms-gcp-workers-panel"
                        onClick={() => setPanelOpen((prev) => !prev)}
                        className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1 text-[11px] font-medium text-[var(--text-secondary)] transition-colors hover:text-[var(--text-primary)]"
                    >
                        {panelOpen ? 'Hide GCP' : 'Show GCP'}
                    </button>
                    <button type="button" onClick={() => discoverMut.mutate()} disabled={discoverMut.isPending} title="Query GCP Compute Engine for owned GPU VMs"
                        className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1 text-[11px] font-medium text-[var(--text-secondary)] transition-colors hover:text-[var(--text-primary)] disabled:cursor-wait disabled:opacity-60">
                        {discoverMut.isPending ? 'Discovering GCP...' : 'Discover GCP VMs'}
                    </button>
                    <button type="button" aria-haspopup="dialog" aria-expanded={createModalOpen} disabled={createMut.isPending || (config != null && !config.configured)}
                        title={config != null && !config.configured ? 'Configure GCP project/credentials first' : 'Open GCP VM presets, regions, quotas, and launch modal'}
                        onClick={() => openCreateModal('compute_worker')}
                        className="rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-3 py-1 text-[11px] font-semibold text-emerald-200 transition-colors hover:bg-emerald-500/25 disabled:opacity-50">
                        Create GCP VM
                    </button>
                </div>
            </div>

            {discoverMut.isError && <div className="rounded-2xl border border-red-500/20 bg-red-500/10 p-3 text-sm text-red-200" role="alert">GCP discovery failed: {formatRemoteTargetApiError(discoverMut.error)}</div>}
            {discoverMut.isSuccess && (
                <div className={`rounded-2xl border p-3 text-sm ${discoverMut.data.available ? 'border-emerald-500/25 bg-emerald-500/10 text-emerald-200' : 'border-amber-500/25 bg-amber-500/10 text-amber-200'}`} role="status">
                    {discoverMut.data.available ? 'GCP discovery complete' : 'GCP inventory unavailable'}: {discoverMut.data.message}
                </div>
            )}
            {createMut.isSuccess && <div className={STATUS_CLS} role="status">GCP VM created: {createMut.data.name ?? createMut.data.provider_instance_id}. Once GCE status is RUNNING, click Attach worker to verify SSH and runtime.</div>}

            {panelOpen && (
                <div id="bms-gcp-workers-panel" className="space-y-3 rounded-2xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))]/60 p-3">
                    {config && (
                        <div className="space-y-2.5">
                            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--text-secondary)]">
                                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                                    {config.project && <span><span className="text-[var(--text-muted)]">Project:</span> <span className="font-mono text-[11px] text-[var(--text-primary)]">{config.project}</span></span>}
                                    {config.auth_mode && <span><span className="text-[var(--text-muted)]">Auth:</span> <span className="font-mono text-[11px]">{config.auth_mode}</span></span>}
                                    {(!config.configured || !config.available) && config.message && <span className="text-[var(--text-muted)]">{config.message}</span>}
                                </div>
                                <span className="text-[11px] text-[var(--text-muted)]">Hover quota tiles for per-region breakdown</span>
                            </div>
                            {config.configured && <GcpQuotaTiles quotas={quotas} />}
                        </div>
                    )}

                    {vmActionMut.isSuccess && vmActionMut.data.action === 'start' && (
                        <div className={STATUS_CLS} role="status">GCP VM started: {vmActionMut.data.instance_id}.{vmActionMut.data.message ? ` ${vmActionMut.data.message}` : ''} A new ephemeral IP is assigned; click Attach worker once GCE status is RUNNING.</div>
                    )}
                    {vmActionMut.isSuccess && vmActionMut.data.action !== 'start' && (
                        <div className={STATUS_CLS} role="status">GCP VM {vmActionMut.data.action === 'stop' ? 'stopped' : 'deleted'}: {vmActionMut.data.instance_id}{vmActionMut.data.message ? ` · ${vmActionMut.data.message}` : ''}</div>
                    )}
                    {executionTargetsQuery.isSuccess && gcpTargets.length === 0 && (
                        <div role="status" className="grid gap-2 sm:grid-cols-2">
                            <button type="button" disabled={createMut.isPending || (config != null && !config.configured)} onClick={() => openCreateModal('compute_worker')}
                                className="flex flex-col items-start gap-1 rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-3 text-left transition-colors hover:border-emerald-500/50 hover:bg-emerald-500/10 disabled:opacity-50">
                                <span className="text-xs font-semibold text-emerald-200">Launch Compute Worker →</span>
                                <span className="text-[11px] text-[var(--text-muted)]">Folding, De Novo Design, Antibody, MD, CM, or ONT · pick regions, workflow packs &amp; GPU shape</span>
                            </button>
                            <button type="button" disabled={createMut.isPending || (config != null && !config.configured)} onClick={() => openCreateModal('msa_server')}
                                className="flex flex-col items-start gap-1 rounded-xl border border-violet-500/30 bg-violet-500/5 p-3 text-left transition-colors hover:border-violet-500/50 hover:bg-violet-500/10 disabled:opacity-50">
                                <span className="text-xs font-semibold text-violet-200">Launch MSA Server →</span>
                                <span className="text-[11px] text-[var(--text-muted)]">ColabFold / MMseqs2 GPU · pre-sets 96 GB G4, Flex-start &amp; Titanium NVMe scratch disks</span>
                            </button>
                        </div>
                    )}
                    {executionTargetsQuery.isError && (
                        <div role="alert" className="text-sm text-amber-200">GCP inventory unavailable or expired. Discover again; any selected worker is retained, not switched to Local.</div>
                    )}

                    {gcpTargets.length > 0 && (
                        <div className="grid gap-2 lg:grid-cols-2" aria-label="GCP workers">
                            {gcpTargets.map((target) => {
                                const meta = readGcpTargetSummary(target);
                                const isReady = target.active && target.state === 'ready';
                                const isSubAttach = submittingAttachIds.has(target.provider_instance_id);
                                const isAttaching = target.state === 'probing' || isSubAttach || (attachMut.isPending && attachMut.variables === target.provider_instance_id);
                                const hasPreload = Boolean(target.preload?.recovery_required) || ACTIVE_PRELOAD.has(target.preload?.phase ?? '');
                                const stateLabel = isReady ? 'Ready' : isAttaching ? 'Checking readiness' : target.active ? 'Attached — runtime not ready'
                                    : target.state === 'unavailable' ? 'Unavailable' : target.state === 'inactive' ? 'Inactive' : 'Discovered';
                                const mutating = vmActionMut.isPending && vmActionMut.variables?.instanceId === target.provider_instance_id;
                                const canAttach = !target.can_remove_from_list && !isReady && !isAttaching && !mutating && meta.isRunning && Boolean(target.host);
                                const activeJobs = activeExecutionTargetJobIds(target).length;
                                const partSummary = formatPartitionSummary(readPartitionPolicy(target));
                                const isMsaServer = meta.workerRole === 'msa_server';
                                const isPartOpen = openPartitionTargetId === target.id && !target.can_remove_from_list;
                                const canProvision = isReady && !target.can_remove_from_list && !isMsaServer;
                                const isProvisionOpen = canProvision && openProvisionTargetId === target.id;
                                const blocked = mutating || isAttaching || hasPreload;
                                const displayName = target.name ?? target.provider_instance_id;
                                const activeConfirm = cardConfirm?.instanceId === target.provider_instance_id ? cardConfirm : null;

                                return (
                                    <div key={target.id} className={CARD_CLS}>
                                        <div className="flex flex-col items-stretch gap-3 sm:flex-row sm:items-center">
                                            <div className="min-w-0 flex-1 [overflow-wrap:anywhere] text-sm text-[var(--text-secondary)]">
                                                <div className="flex flex-wrap items-center gap-1.5">
                                                    <span className={`h-2 w-2 shrink-0 rounded-full ${isReady ? 'bg-emerald-400' : isAttaching ? 'bg-sky-400 animate-pulse' : target.active ? 'bg-amber-400' : 'bg-slate-500'}`} aria-hidden="true" />
                                                    <span className="font-semibold text-[var(--text-primary)]">{target.name ?? `GCP ${target.provider_instance_id}`}</span>
                                                    <span className={isReady ? 'font-semibold text-emerald-300' : 'text-[var(--text-muted)]'}>{stateLabel}</span>
                                                    <span className={`rounded-full border px-1.5 py-0.5 text-[10px] font-semibold ${isMsaServer ? 'border-violet-500/40 bg-violet-500/15 text-violet-200' : 'border-sky-500/35 bg-sky-500/10 text-sky-200'}`}>
                                                        {isMsaServer ? 'MSA Server' : 'Compute Worker'}
                                                    </span>
                                                    {isMsaServer && meta.msaServerProfile && (
                                                        <span className="rounded-full border border-fuchsia-500/40 bg-fuchsia-500/15 px-1.5 py-0.5 text-[10px] font-medium text-fuchsia-200">
                                                            {formatGcpMsaProfileLabel(meta.msaServerProfile)}
                                                        </span>
                                                    )}
                                                    {meta.gcpStatus && <span className={`rounded-full border px-1.5 py-0.5 text-[10px] font-semibold ${gceBadgeCls(meta.gcpStatus)}`}>{meta.gcpStatus}</span>}
                                                    {meta.modelLabel && <span className="rounded-full border border-[var(--border-primary)] bg-[var(--bg-primary)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--text-secondary)]">{meta.modelLabel}</span>}
                                                    {meta.localSsdCount != null && meta.localSsdCount > 0 && (
                                                        <span className="rounded-full border border-cyan-500/40 bg-cyan-500/10 px-1.5 py-0.5 text-[10px] font-medium text-cyan-200">
                                                            {meta.localSsdCount} × {LOCAL_SSD_GIB_PER_DISK} GiB NVMe
                                                        </span>
                                                    )}
                                                    {meta.preempted && <span className="rounded-full border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-amber-200">Preempted</span>}
                                                    {isReady && <span className="text-xs text-[var(--text-muted)]">{activeJobs === 0 ? 'idle' : `${activeJobs} active job${activeJobs === 1 ? '' : 's'}`}</span>}
                                                </div>
                                                <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs">
                                                    {meta.zone && <span>{meta.zone}</span>}
                                                    {meta.machineType && <span className="font-mono text-[11px]">{meta.machineType}</span>}
                                                    <span>{meta.gpuCount != null ? `${meta.gpuCount} × ` : ''}{meta.gpuName}{meta.gpuVramMb != null ? ` (${Math.round(meta.gpuVramMb / 1024)} GB)` : ''}</span>
                                                    {meta.diskSizeGb != null && <span className="text-[var(--text-muted)]">· {meta.diskSizeGb} GB disk</span>}
                                                    {meta.hourlyRate != null && <span className="tabular-nums">· {meta.rateSource === 'estimate' ? `est. $${meta.hourlyRate.toFixed(3)}/hr` : `$${meta.hourlyRate.toFixed(3)}/hr`}</span>}
                                                    {isReady && meta.containerBackend && <span className="text-[var(--text-muted)]">· {meta.containerBackend}</span>}
                                                    {partSummary && <span className="text-[var(--text-muted)]">· {partSummary}</span>}
                                                </div>
                                                {meta.intendedPacks.length > 0 && (
                                                    <div className="mt-1 text-xs text-[var(--text-muted)]">
                                                        Intended packs: {meta.intendedPacks.map(formatGcpWorkflowPackLabel).join(', ')}
                                                    </div>
                                                )}
                                                {target.setup && (target.active || target.setup.phase !== 'ready') && (
                                                    <div role="status" className={`mt-1 text-xs ${target.setup.phase === 'failed' ? 'text-red-300' : 'text-[var(--text-muted)]'}`}>Setup · {target.setup.phase}: {target.setup.message}</div>
                                                )}
                                                {hasPreload && target.preload && <div role="status" className="mt-1 text-xs text-[var(--text-muted)]">Preload · {target.preload.phase}: {target.preload.message}</div>}
                                                {target.last_error && target.last_error !== target.setup?.message && <div className="mt-1 text-xs text-red-300">{target.last_error}</div>}
                                            </div>
                                            <div role="group" aria-label="GCP worker actions" className="flex max-w-full shrink-0 flex-wrap items-center justify-end gap-2 sm:ml-auto">
                                                {target.active && (
                                                    <>
                                                        <button type="button" onClick={() => detachMut.mutate({ targetId: target.id })} disabled={(detachMut.isPending && detachMut.variables?.targetId === target.id) || isAttaching}
                                                            className={`${ACT_BTN} border-amber-500/40 bg-amber-500/10 text-amber-200`}>
                                                            {detachMut.isPending && detachMut.variables?.targetId === target.id ? 'Detaching…' : 'Detach'}
                                                        </button>
                                                        {forceDetachTargetId === target.id && (
                                                            <button type="button" onClick={() => detachMut.mutate({ targetId: target.id, force: true })} disabled={detachMut.isPending && detachMut.variables?.targetId === target.id}
                                                                className={`${ACT_BTN} border-red-500/50 bg-red-500/15 text-red-200`}>Force detach</button>
                                                        )}
                                                    </>
                                                )}
                                                {target.can_remove_from_list && (
                                                    <button type="button" onClick={() => dismissMut.mutate(target.id)} disabled={dismissMut.isPending} title="Hide this absent worker. Job history is retained."
                                                        className={`${ACT_BTN} border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-primary))] text-[var(--text-secondary)]`}>
                                                        {dismissMut.isPending && dismissMut.variables === target.id ? 'Removing…' : 'Remove from list'}
                                                    </button>
                                                )}
                                                {!isReady && !target.can_remove_from_list && (
                                                    <button type="button" onClick={() => startAttach(target.provider_instance_id)} disabled={!canAttach || isSubAttach}
                                                        title={!meta.isRunning ? `VM must be RUNNING before attaching (GCE status: ${meta.gcpStatus ?? 'unknown'})` : !target.host ? 'Waiting for external IP address before attaching' : undefined}
                                                        className={`${ACT_BTN} border-emerald-500/40 bg-emerald-500/10 text-emerald-200 disabled:opacity-40`}>
                                                        {isAttaching ? 'Attaching…' : target.active ? 'Retry setup' : 'Attach worker'}
                                                    </button>
                                                )}
                                                {canProvision && (
                                                    <button type="button" aria-expanded={isProvisionOpen} onClick={() => setOpenProvisionTargetId((c) => (c === target.id ? null : target.id))}
                                                        className={`${ACT_BTN} border-emerald-500/35 bg-emerald-500/10 text-emerald-200 hover:bg-emerald-500/20`}>
                                                        Provision
                                                    </button>
                                                )}
                                                {!target.can_remove_from_list && (
                                                    <button type="button" aria-expanded={isPartOpen} onClick={() => setOpenPartitionTargetId((c) => (c === target.id ? null : target.id))}
                                                        className={`${ACT_BTN} border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-primary))] text-[var(--text-secondary)] hover:text-[var(--text-primary)]`}>
                                                        GPU Partition
                                                    </button>
                                                )}
                                                {!target.can_remove_from_list && meta.isStopped && (
                                                    <button type="button" disabled={mutating || isAttaching} onClick={() => setCardConfirm({ kind: 'start', instanceId: target.provider_instance_id, force: false })}
                                                        className={`${ACT_BTN} border-sky-500/40 bg-sky-500/10 text-sky-200`}>Start</button>
                                                )}
                                                {!target.can_remove_from_list && meta.isRunning && (
                                                    <button type="button" disabled={blocked} title={isAttaching ? 'Cannot stop while worker is attaching' : hasPreload ? 'Cannot stop while runtime preload is active' : undefined}
                                                        onClick={() => setCardConfirm({ kind: 'stop', instanceId: target.provider_instance_id, force: false })}
                                                        className={`${ACT_BTN} border-amber-500/40 bg-amber-500/10 text-amber-200`}>Stop</button>
                                                )}
                                                {!target.can_remove_from_list && (
                                                    <button type="button" disabled={blocked} title={isAttaching ? 'Cannot delete while worker is attaching' : hasPreload ? 'Cannot delete while runtime preload is active' : undefined}
                                                        onClick={() => setCardConfirm({ kind: 'delete', instanceId: target.provider_instance_id, force: false })}
                                                        className={`${ACT_BTN} border-red-500/40 bg-red-500/10 text-red-200`}>Delete</button>
                                                )}
                                            </div>
                                        </div>
                                        {activeConfirm && (
                                            <InlineConfirm
                                                label={`Confirm GCP VM ${activeConfirm.kind}`}
                                                tone={activeConfirm.kind === 'start' ? 'sky' : activeConfirm.kind === 'stop' && !activeConfirm.force ? 'amber' : 'red'}
                                                pending={mutating}
                                                disabled={activeConfirm.kind === 'start' ? mutating : blocked}
                                                confirmText={mutating
                                                    ? (activeConfirm.kind === 'start' ? 'Starting…' : activeConfirm.kind === 'stop' ? 'Stopping…' : 'Deleting…')
                                                    : activeConfirm.force ? `Force ${activeConfirm.kind}` : `Confirm ${activeConfirm.kind}`}
                                                onCancel={() => setCardConfirm(null)}
                                                onConfirm={() => vmActionMut.mutate({ kind: activeConfirm.kind, instanceId: target.provider_instance_id, targetId: target.id, ...(activeConfirm.force ? { force: true } : {}) })}
                                                message={formatGcpActionConfirmMessage(activeConfirm.kind, activeConfirm.force, displayName, activeJobs)}
                                            />
                                        )}
                                        {isPartOpen && <ExecutionTargetPartitionEditor key={target.id} target={target} formatError={formatRemoteTargetApiError} />}
                                        {isProvisionOpen && (
                                            <IndependentProvisionPanel
                                                target={target}
                                                onChanged={() => queryClient.invalidateQueries({ queryKey: ['execution-targets'] })}
                                                inventoryVisible={isProvisionOpen}
                                            />
                                        )}
                                    </div>
                                );
                            })}
                        </div>
                    )}

                    {(attachMut.isError || detachMut.isError || dismissMut.isError || vmActionMut.isError) && (
                        <div className="rounded-2xl border border-red-500/20 bg-red-500/10 p-3 text-sm text-red-200" role="alert">
                            {panelErrPrefix}: {formatRemoteTargetApiError(panelErr)}
                        </div>
                    )}
                </div>
            )}

            <GcpCreateVmModal
                key={`${createModalOpen ? 'open' : 'closed'}-${createInitialRole}`}
                open={createModalOpen}
                initialRole={createInitialRole}
                config={config}
                presets={presets}
                isPending={createMut.isPending}
                errorMessage={createMut.isError ? formatRemoteTargetApiError(createMut.error) : null}
                onSubmit={(payload) => createMut.mutate(payload)}
                onClose={() => { createMut.reset(); setCreateModalOpen(false); }}
            />
        </div>
    );
}
