import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query';
import {
    activateExecutionTarget, activeExecutionTargetJobIds, createGcpInstance, deactivateExecutionTarget,
    deleteGcpInstance, dismissExecutionTarget, EXECUTION_TARGET_STORAGE_KEY, fetchExecutionTargets,
    formatGcpActionConfirmMessage, formatGcpProvisioningModelLabel, formatGcpQuotaEntries, formatRemoteTargetApiError,
    getGcpConfig, inferExecutionTargetProvider, isGcpModelAvailableForFamily, isValidGcpMachinePreset,
    isValidGcpProviderConfig, readGcpTargetSummary, refreshGcpExecutionTargets, startGcpInstance, stopGcpInstance,
    validateGcpCreateInput,
    type GcpCreateInstanceRequest, type GcpMachinePreset, type GcpProvisioningModel, type GcpTerminationAction,
} from '../lib/api';
import { ExecutionTargetPartitionEditor, formatPartitionSummary, readPartitionPolicy } from './ExecutionTargetPartitionEditor';

type ExecutionTargetsQuery = Pick<UseQueryResult<Awaited<ReturnType<typeof fetchExecutionTargets>>>, 'data' | 'error' | 'isError' | 'isSuccess'>;
type VmActionKind = 'start' | 'stop' | 'delete';
type CardConfirmState = { kind: VmActionKind; instanceId: string; force: boolean } | null;
type CreateFormState = {
    open: boolean; machineOption: string; customMachine: string; model: GcpProvisioningModel;
    termination: GcpTerminationAction; zone: string; diskGb: string; maxRun: string;
    reqValid: string; name: string; error: string | null; confirmOpen: boolean;
};

const INITIAL_FORM: CreateFormState = {
    open: false, machineOption: 'g4-standard-48', customMachine: '', model: 'SPOT',
    termination: 'DELETE', zone: 'auto', diskGb: '200', maxRun: '14400',
    reqValid: '0', name: '', error: null, confirmOpen: false,
};
const MODELS: ReadonlyArray<GcpProvisioningModel> = ['SPOT', 'FLEX_START', 'STANDARD'];
const ACTIVE_PRELOAD = new Set(['checking', 'transferring', 'verifying', 'cancelling', 'recovery_blocked']);
const CUSTOM_MACHINE = '__custom__';
const FLEX_PRESETS = [{ label: '1h', s: 3600 }, { label: '4h', s: 14400 }, { label: '8h', s: 28800 }, { label: '24h', s: 86400 }, { label: '7d', s: 604800 }] as const;
const INPUT_CLS = 'rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)] disabled:opacity-50';
const CARD_CLS = 'flex flex-col gap-2 rounded-2xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] p-3';
const ACT_BTN = 'shrink-0 whitespace-nowrap rounded-xl border px-3 py-2 text-xs font-semibold disabled:opacity-50';
const LBL_CLS = 'flex flex-col gap-1 text-[var(--text-secondary)]';
const STATUS_CLS = 'rounded-2xl border border-emerald-500/25 bg-emerald-500/10 p-3 text-sm text-emerald-200';

const numVal = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const inferFamily = (mt: string, preset?: GcpMachinePreset) => preset?.family || (mt.startsWith('g2-') ? 'g2' : mt.startsWith('g4-') ? 'g4' : mt.split('-')[0] || 'g4');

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

/** GCP Compute Engine workers: quota summary, presets, confirmed VM lifecycle, attach/detach, and GPU partitioning. */
export function GcpWorkerFleet({ executionTargetsQuery, compact = false }: { executionTargetsQuery: ExecutionTargetsQuery; compact?: boolean }) {
    const queryClient = useQueryClient();
    const [form, setForm] = useState<CreateFormState>(INITIAL_FORM);
    const [cardConfirm, setCardConfirm] = useState<CardConfirmState>(null);
    const [forceDetachTargetId, setForceDetachTargetId] = useState<string | null>(null);
    const [openPartitionTargetId, setOpenPartitionTargetId] = useState<string | null>(null);
    const submittingAttachRef = useRef<Set<string>>(new Set());
    const [submittingAttachIds, setSubmittingAttachIds] = useState<ReadonlySet<string>>(() => new Set());

    const patchForm = (patch: Partial<CreateFormState>) => setForm((prev) => ({ ...prev, confirmOpen: false, error: null, ...patch }));
    const gcpConfigQuery = useQuery({
        queryKey: ['gcp-provider-config'],
        queryFn: ({ signal }) => getGcpConfig(signal),
        retry: false, staleTime: 60_000, refetchOnWindowFocus: false,
    });
    const config = isValidGcpProviderConfig(gcpConfigQuery.data) ? gcpConfigQuery.data : null;
    const presets = config ? config.presets.filter(isValidGcpMachinePreset) : [];
    const quotas = config ? config.quotas : null;

    const resolvedMachineOption = form.machineOption === CUSTOM_MACHINE
        ? CUSTOM_MACHINE
        : presets.length === 0 || presets.some((p) => p.machine_type === form.machineOption) ? form.machineOption : presets[0].machine_type;
    const effectiveMachineType = resolvedMachineOption === CUSTOM_MACHINE ? form.customMachine.trim() : resolvedMachineOption;
    const selectedPreset = presets.find((p) => p.machine_type === effectiveMachineType);
    const selectedFamily = inferFamily(effectiveMachineType, selectedPreset);
    const selectedDiskType = selectedPreset?.disk_type ?? (selectedFamily === 'g2' ? 'pd-balanced' : 'hyperdisk-balanced');
    const rawZones = selectedPreset?.candidate_zones.length ? selectedPreset.candidate_zones
        : selectedFamily === 'g2' && Array.isArray(config?.default_g2_zones) ? config.default_g2_zones
            : Array.isArray(config?.default_zones) ? config.default_zones : [];
    const candidateZones = rawZones.filter((z): z is string => typeof z === 'string' && Boolean(z.trim()));
    const selectedModelAvail = isGcpModelAvailableForFamily(quotas, selectedFamily, form.model);
    const selectedEstRate = selectedPreset ? numVal(selectedPreset.estimated_hourly_usd[form.model]) : null;
    const trimmedName = form.name.trim();

    const invalidateAll = () => Promise.all([
        queryClient.invalidateQueries({ queryKey: ['execution-targets'] }),
        queryClient.invalidateQueries({ queryKey: ['gcp-provider-config'] }),
    ]);

    const discoverMut = useMutation({ mutationFn: refreshGcpExecutionTargets, onMutate: () => resetFeedback('discover'), onSuccess: invalidateAll });
    const createMut = useMutation({
        mutationFn: (req: GcpCreateInstanceRequest) => createGcpInstance(req),
        onMutate: () => resetFeedback('create'),
        onSuccess: () => setForm((prev) => ({ ...prev, open: false, confirmOpen: false, name: '', error: null })),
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
    const selectPreset = (preset: GcpMachinePreset, preferred?: GcpProvisioningModel) => {
        const nextModel = preferred ?? (isGcpModelAvailableForFamily(quotas, preset.family, form.model) === false
            ? (MODELS.find((m) => isGcpModelAvailableForFamily(quotas, preset.family, m) !== false) ?? form.model) : form.model);
        patchForm({
            open: true, machineOption: preset.machine_type, customMachine: '', model: nextModel,
            zone: form.zone !== 'auto' && !preset.candidate_zones.includes(form.zone) ? 'auto' : form.zone,
        });
    };
    const validateForm = () => validateGcpCreateInput({
        machineType: effectiveMachineType, family: selectedFamily, model: form.model, modelAvail: selectedModelAvail,
        termination: form.termination, zone: form.zone, diskGb: form.diskGb, maxRun: form.maxRun, reqValid: form.reqValid, name: form.name,
    });

    const gcpTargets = executionTargetsQuery.isError ? [] : (executionTargetsQuery.data?.data ?? []).filter((t) => inferExecutionTargetProvider(t) === 'gcp');
    const quotaEntries = formatGcpQuotaEntries(quotas);
    const mutErr = createMut.error ?? vmActionMut.error ?? dismissMut.error ?? attachMut.error ?? detachMut.error;
    const vmErrPrefix = vmActionMut.variables?.kind === 'start' ? 'Start GCP VM failed' : vmActionMut.variables?.kind === 'stop' ? 'Stop GCP VM failed' : 'Delete GCP VM failed';
    const mutErrPrefix = createMut.isError ? 'Create GCP VM failed' : vmActionMut.isError ? vmErrPrefix
        : dismissMut.isError ? 'Remove failed' : attachMut.isError ? 'Attach failed' : 'Detach failed';

    return (
        <div className={compact ? 'space-y-2' : 'space-y-3'} aria-label="GCP Compute Engine workers" data-bms-gcp-worker-fleet="true">
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
                    <h3 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-[var(--text-muted)]">GCP Compute Engine</h3>
                    {config ? (
                        <>
                            <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${config.configured && config.available ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200' : config.configured ? 'border-amber-500/40 bg-amber-500/15 text-amber-200' : 'border-slate-500/40 bg-slate-500/15 text-slate-300'}`}>
                                {config.configured && config.available ? 'Configured' : config.configured ? 'Unavailable' : 'Not configured'}
                            </span>
                            {config.project && <span className="text-xs text-[var(--text-secondary)]">Project: {config.project}</span>}
                            {config.auth_mode && <span className="text-xs text-[var(--text-muted)]">Auth: {config.auth_mode}</span>}
                            {(!config.configured || !config.available) && config.message && <span className="text-xs text-[var(--text-muted)]">{config.message}</span>}
                        </>
                    ) : gcpConfigQuery.isError || gcpConfigQuery.isSuccess ? (
                        <span className="text-xs text-[var(--text-muted)]">GCP status unavailable</span>
                    ) : null}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                    <button type="button" onClick={() => discoverMut.mutate()} disabled={discoverMut.isPending} title="Query GCP Compute Engine for owned GPU VMs"
                        className="rounded-lg border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-primary))] px-2.5 py-1 text-[11px] font-medium text-[var(--text-secondary)] transition-colors hover:text-[var(--text-primary)] disabled:cursor-wait disabled:opacity-60">
                        {discoverMut.isPending ? 'Discovering GCP...' : 'Discover GCP VMs'}
                    </button>
                    <button type="button" aria-expanded={form.open} disabled={createMut.isPending || (config != null && !config.configured)}
                        title={config != null && !config.configured ? 'Configure GCP project/credentials first' : undefined}
                        onClick={() => patchForm({ open: !form.open })}
                        className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1 text-[11px] font-medium text-emerald-200 transition-colors hover:bg-emerald-500/20 disabled:opacity-50">
                        Create GCP VM
                    </button>
                </div>
            </div>

            {config?.configured && quotas && (quotas.quotas_available ? (
                <div aria-label="GCP quota summary" className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] px-3 py-2 text-xs text-[var(--text-secondary)]">
                    <span className="font-semibold text-[var(--text-primary)]">Quotas</span>
                    {quotaEntries.map(([lbl, val]) => <span key={lbl} className="tabular-nums"><span className="text-[var(--text-muted)]">{lbl}:</span> {val}</span>)}
                    {quotas.notice && <span className="text-[var(--text-muted)]">{quotas.notice}</span>}
                </div>
            ) : (
                <div aria-label="GCP quota notice" className="rounded-xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] px-3 py-2 text-xs text-[var(--text-muted)]">
                    {quotas.notice || 'Cloud Quotas unavailable; refresh and VM creation remain enabled.'}
                </div>
            ))}

            {config?.configured && presets.length > 0 && (
                <div aria-label="GCP machine presets" className="grid gap-2 md:grid-cols-2 xl:grid-cols-4">
                    {presets.map((preset) => (
                        <div key={preset.machine_type} className="flex flex-col justify-between gap-1 rounded-2xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] p-2.5 text-xs">
                            <div className="flex flex-wrap items-center justify-between gap-1">
                                <span className="font-semibold text-[var(--text-primary)]">{preset.label}</span>
                                {preset.machine_type === 'g4-standard-48' && <span className="rounded-full border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-200">Default</span>}
                            </div>
                            <div className="font-mono text-[11px] text-[var(--text-muted)]">{preset.machine_type} · {preset.disk_type}</div>
                            <div className="text-[11px] text-[var(--text-secondary)]">{preset.gpu_count} × {preset.gpu_name} · {Math.round(preset.gpu_vram_mb / 1024)} GB VRAM · {preset.vcpus} vCPU · {preset.memory_gb} GB RAM</div>
                            <div className="flex flex-wrap gap-1 pt-0.5">
                                {MODELS.map((model) => {
                                    const rate = numVal(preset.estimated_hourly_usd[model]);
                                    const noQuota = isGcpModelAvailableForFamily(quotas, preset.family, model) === false;
                                    return (
                                        <button key={model} type="button" disabled={noQuota || createMut.isPending} onClick={() => selectPreset(preset, model)}
                                            title={noQuota ? `${formatGcpProvisioningModelLabel(model)} has 0 quota for ${preset.family.toUpperCase()}` : `Configure ${preset.machine_type} (${formatGcpProvisioningModelLabel(model)})`}
                                            className={`rounded-lg border px-2 py-0.5 text-[11px] tabular-nums transition-colors ${noQuota ? 'cursor-not-allowed border-slate-600/40 bg-slate-800/40 text-slate-500 line-through' : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)] hover:border-emerald-500/40 hover:text-[var(--text-primary)]'}`}>
                                            {formatGcpProvisioningModelLabel(model)} {rate != null ? `est. $${rate.toFixed(3)}/hr` : 'n/a'}{noQuota ? ' (0 quota)' : ''}
                                        </button>
                                    );
                                })}
                            </div>
                            {preset.advisory && <p className="text-[11px] text-amber-200/90">{preset.advisory}</p>}
                        </div>
                    ))}
                </div>
            )}

            {form.open && (
                <div aria-label="Create GCP VM form" className="space-y-3 rounded-2xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] p-3 text-xs">
                    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                        <label className={LBL_CLS}>Machine type
                            <select aria-label="GCP machine type" value={resolvedMachineOption} disabled={createMut.isPending} className={INPUT_CLS} onChange={(e) => {
                                const next = e.target.value; const np = presets.find((p) => p.machine_type === next);
                                patchForm({ machineOption: next, zone: form.zone !== 'auto' && np && !np.candidate_zones.includes(form.zone) ? 'auto' : form.zone });
                            }}>
                                {presets.length > 0 ? presets.map((p) => <option key={p.machine_type} value={p.machine_type}>{p.label} ({p.machine_type})</option>)
                                    : <option value="g4-standard-48">G4 · 1× RTX PRO 6000 (g4-standard-48)</option>}
                                <option value={CUSTOM_MACHINE}>Custom machine type…</option>
                            </select>
                        </label>
                        {form.machineOption === CUSTOM_MACHINE && (
                            <label className={LBL_CLS}>Custom machine type
                                <input type="text" aria-label="Custom GCP machine type" value={form.customMachine} maxLength={63} disabled={createMut.isPending} placeholder="e.g. g4-standard-96" className={INPUT_CLS}
                                    onChange={(e) => patchForm({ customMachine: e.target.value })} />
                            </label>
                        )}
                        <label className={LBL_CLS}>Provisioning model
                            <select aria-label="GCP provisioning model" value={form.model} disabled={createMut.isPending} className={INPUT_CLS}
                                onChange={(e) => patchForm({ model: e.target.value as GcpProvisioningModel })}>
                                {MODELS.map((m) => {
                                    const noQuota = isGcpModelAvailableForFamily(quotas, selectedFamily, m) === false;
                                    const r = selectedPreset ? numVal(selectedPreset.estimated_hourly_usd[m]) : null;
                                    return <option key={m} value={m} disabled={noQuota}>{formatGcpProvisioningModelLabel(m)}{r != null ? ` · est. $${r.toFixed(3)}/hr` : ''}{noQuota ? ' (0 quota)' : ''}</option>;
                                })}
                            </select>
                        </label>
                        <label className={LBL_CLS}>Termination action
                            <select aria-label="GCP termination action" value={form.termination} disabled={createMut.isPending} className={INPUT_CLS}
                                onChange={(e) => patchForm({ termination: e.target.value as GcpTerminationAction })}>
                                <option value="DELETE">DELETE (destroy VM &amp; disk)</option>
                                <option value="STOP">STOP (keep boot disk)</option>
                            </select>
                        </label>
                        <label className={LBL_CLS}>Zone
                            <select aria-label="GCP zone" value={form.zone} disabled={createMut.isPending} className={INPUT_CLS}
                                onChange={(e) => patchForm({ zone: e.target.value, ...(e.target.value === 'auto' ? { reqValid: '0' } : {}) })}>
                                <option value="auto">Auto (fail-fast verified zones)</option>
                                {candidateZones.map((z) => <option key={z} value={z}>{z}</option>)}
                            </select>
                        </label>
                        <label className={LBL_CLS}>Boot disk size (GB, 50–450)
                            <input type="number" aria-label="GCP boot disk size (GB)" min={50} max={450} step={1} value={form.diskGb} disabled={createMut.isPending} className={INPUT_CLS}
                                onChange={(e) => patchForm({ diskGb: e.target.value })} />
                            <span className="text-[11px] text-[var(--text-muted)]">
                                {selectedDiskType === 'hyperdisk-balanced' ? 'Hyperdisk Balanced (free 3,000 IOPS / 140 MiB/s baseline)' : `${selectedDiskType} persistent boot disk`}
                            </span>
                        </label>
                        <label className={LBL_CLS}>VM name (optional)
                            <input type="text" aria-label="GCP VM name" value={form.name} maxLength={63} disabled={createMut.isPending} placeholder="Auto-generated if blank" className={INPUT_CLS}
                                onChange={(e) => patchForm({ name: e.target.value })} />
                        </label>
                    </div>
                    {form.model === 'FLEX_START' && (
                        <div className="grid gap-3 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)]/50 p-2.5 sm:grid-cols-2">
                            <div className="space-y-1.5">
                                <label className={LBL_CLS}>Max run duration (seconds, 600–604800)
                                    <input type="number" aria-label="Flex-start max run duration (seconds)" min={600} max={604800} step={60} value={form.maxRun} disabled={createMut.isPending} className={INPUT_CLS}
                                        onChange={(e) => patchForm({ maxRun: e.target.value })} />
                                </label>
                                <div className="flex flex-wrap gap-1">
                                    {FLEX_PRESETS.map((p) => (
                                        <button key={p.label} type="button" disabled={createMut.isPending} onClick={() => patchForm({ maxRun: String(p.s) })}
                                            className={`rounded border px-2 py-0.5 text-[11px] ${form.maxRun === String(p.s) ? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-200' : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-muted)]'}`}>
                                            {p.label}
                                        </button>
                                    ))}
                                </div>
                            </div>
                            <label className={LBL_CLS}>Request valid for (seconds, 0 or 90–7200)
                                <input type="number" aria-label="Flex-start request valid for (seconds)" min={0} max={7200} step={1} value={form.zone === 'auto' ? '0' : form.reqValid}
                                    disabled={form.zone === 'auto' || createMut.isPending} className={INPUT_CLS} onChange={(e) => patchForm({ reqValid: e.target.value })} />
                                <span className="text-[11px] text-[var(--text-muted)]">
                                    {form.zone === 'auto' ? '0s enforced for auto multi-zone fail-fast sweep.' : 'Use 0 for immediate fail-fast or 90–7200s to queue in this single zone.'}
                                </span>
                            </label>
                        </div>
                    )}
                    <div className="space-y-1 text-[11px] text-[var(--text-muted)]">
                        {selectedPreset?.advisory && <p className="text-amber-200">{selectedPreset.advisory}</p>}
                        {selectedModelAvail === false && <p className="text-amber-200">{formatGcpProvisioningModelLabel(form.model)} has 0 quota for {selectedFamily.toUpperCase()} in configured regions. Select a provisioning model with available quota.</p>}
                        <p>{form.termination === 'DELETE' ? 'On preemption or max-run termination, DELETE destroys the VM and boot disk so no idle disk charges accrue.' : 'STOP retains the boot disk after preemption or manual stop; persistent disk storage billing continues until the VM is deleted.'}</p>
                    </div>
                    {form.error && <div role="alert" className="rounded-xl border border-red-500/30 bg-red-500/10 p-2 text-xs text-red-200">{form.error}</div>}
                    {!form.confirmOpen ? (
                        <div className="flex flex-wrap items-center gap-2">
                            <button type="button" disabled={createMut.isPending || selectedModelAvail === false} onClick={() => {
                                const res = validateForm();
                                setForm((prev) => res.ok ? { ...prev, error: null, confirmOpen: true } : { ...prev, error: res.error, confirmOpen: false });
                            }} className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-1.5 text-xs font-semibold text-emerald-200 disabled:opacity-50">Review &amp; create VM</button>
                            <button type="button" disabled={createMut.isPending} onClick={() => patchForm({ open: false })}
                                className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1.5 text-xs text-[var(--text-secondary)]">Cancel</button>
                        </div>
                    ) : (
                        <InlineConfirm label="Confirm GCP VM creation" tone="amber" pending={createMut.isPending} disabled={createMut.isPending}
                            confirmText={createMut.isPending ? 'Creating…' : 'Confirm create'} onCancel={() => setForm((p) => ({ ...p, confirmOpen: false }))}
                            onConfirm={() => { const res = validateForm(); if (res.ok) createMut.mutate(res.payload); else setForm((p) => ({ ...p, error: res.error, confirmOpen: false })); }}
                            message={`Confirm creating GCP ${effectiveMachineType} (${formatGcpProvisioningModelLabel(form.model)}${selectedEstRate != null ? `, est. $${selectedEstRate.toFixed(3)}/hr` : ''}, ${form.termination}, zone ${form.zone}, ${form.diskGb.trim()} GB ${selectedDiskType}${form.model === 'FLEX_START' ? `, max ${form.maxRun.trim()}s` : ''}${trimmedName ? `, name ${trimmedName}` : ''})? This allocates a paid GCP Compute Engine VM.`} />
                    )}
                </div>
            )}

            {discoverMut.isError && <div className="rounded-2xl border border-red-500/20 bg-red-500/10 p-3 text-sm text-red-200" role="alert">GCP discovery failed: {formatRemoteTargetApiError(discoverMut.error)}</div>}
            {discoverMut.isSuccess && (
                <div className={`rounded-2xl border p-3 text-sm ${discoverMut.data.available ? 'border-emerald-500/25 bg-emerald-500/10 text-emerald-200' : 'border-amber-500/25 bg-amber-500/10 text-amber-200'}`} role="status">
                    {discoverMut.data.available ? 'GCP discovery complete' : 'GCP inventory unavailable'}: {discoverMut.data.message}
                </div>
            )}
            {createMut.isSuccess && <div className={STATUS_CLS} role="status">GCP VM created: {createMut.data.name ?? createMut.data.provider_instance_id}. Once GCE status is RUNNING, click Attach worker to verify SSH and runtime.</div>}
            {vmActionMut.isSuccess && vmActionMut.data.action === 'start' && (
                <div className={STATUS_CLS} role="status">GCP VM started: {vmActionMut.data.instance_id}.{vmActionMut.data.message ? ` ${vmActionMut.data.message}` : ''} A new ephemeral IP is assigned; click Attach worker once GCE status is RUNNING.</div>
            )}
            {vmActionMut.isSuccess && vmActionMut.data.action !== 'start' && (
                <div className={STATUS_CLS} role="status">GCP VM {vmActionMut.data.action === 'stop' ? 'stopped' : 'deleted'}: {vmActionMut.data.instance_id}{vmActionMut.data.message ? ` · ${vmActionMut.data.message}` : ''}</div>
            )}
            {executionTargetsQuery.isSuccess && gcpTargets.length === 0 && <div role="status" className="text-sm text-[var(--text-muted)]">No owned GCP VMs. Discover existing VMs or create a GCP GPU VM.</div>}
            {executionTargetsQuery.isError && <div role="alert" className="text-sm text-amber-200">GCP inventory unavailable or expired. Discover again; any selected worker is retained, not switched to Local.</div>}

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
                        const isPartOpen = openPartitionTargetId === target.id && !target.can_remove_from_list;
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
                                            {meta.gcpStatus && <span className={`rounded-full border px-1.5 py-0.5 text-[10px] font-semibold ${gceBadgeCls(meta.gcpStatus)}`}>{meta.gcpStatus}</span>}
                                            {meta.modelLabel && <span className="rounded-full border border-[var(--border-primary)] bg-[var(--bg-primary)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--text-secondary)]">{meta.modelLabel}</span>}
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
                            </div>
                        );
                    })}
                </div>
            )}

            {(createMut.isError || attachMut.isError || detachMut.isError || dismissMut.isError || vmActionMut.isError) && (
                <div className="rounded-2xl border border-red-500/20 bg-red-500/10 p-3 text-sm text-red-200" role="alert">
                    {mutErrPrefix}: {formatRemoteTargetApiError(mutErr)}
                </div>
            )}
        </div>
    );
}
