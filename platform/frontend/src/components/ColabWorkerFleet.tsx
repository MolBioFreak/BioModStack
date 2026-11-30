import { useEffect, useRef, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query';
import {
    activateExecutionTarget,
    activeExecutionTargetJobIds,
    createColabRuntime,
    deactivateExecutionTarget,
    dismissExecutionTarget,
    EXECUTION_TARGET_STORAGE_KEY,
    fetchColabUsage,
    fetchExecutionTargets,
    refreshColabExecutionTargets,
    stopColabRuntime,
    updateExecutionTargetPartition,
    type ColabCreateRuntimeRequest,
    type ExecutionTarget,
    type TargetPartitionPolicy,
} from '../lib/api';

type ExecutionTargetsQuery = Pick<
    UseQueryResult<Awaited<ReturnType<typeof fetchExecutionTargets>>>,
    'data' | 'error' | 'isError' | 'isSuccess'
>;

const COLAB_GPU_OPTIONS: ReadonlyArray<ColabCreateRuntimeRequest['gpu']> = ['T4', 'L4', 'G4', 'A100', 'H100'];
const ACTIVE_PRELOAD_PHASES = new Set(['checking', 'transferring', 'verifying', 'cancelling', 'recovery_blocked']);

function colabOperationErrorMessage(error: unknown): string {
    const detail = (error as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail;
    if (typeof detail === 'string' && detail.trim()) return detail;
    if (Array.isArray(detail)) {
        const parts = detail
            .map((item) => {
                if (typeof item === 'string') return item.trim();
                if (!item || typeof item !== 'object') return '';
                const rec = item as { loc?: unknown; msg?: unknown; message?: unknown };
                const msg = typeof rec.msg === 'string'
                    ? rec.msg.trim()
                    : typeof rec.message === 'string'
                        ? rec.message.trim()
                        : '';
                if (!msg) return '';
                const locParts = Array.isArray(rec.loc)
                    ? rec.loc
                        .filter((seg): seg is string | number => typeof seg === 'string' || typeof seg === 'number')
                        .filter((seg, idx) => !(idx === 0 && (seg === 'body' || seg === 'query' || seg === 'path')))
                        .map(String)
                    : [];
                return locParts.length > 0 ? `${locParts.join('.')}: ${msg}` : msg;
            })
            .filter(Boolean);
        if (parts.length > 0) return parts.join('; ');
    }
    return error instanceof Error && error.message ? error.message : 'Unknown error';
}

function clearSelectedTargetStorage(targetId: string | null | undefined): void {
    if (!targetId || typeof window === 'undefined') return;
    if (window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) === targetId) {
        window.sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
        window.dispatchEvent(new Event('bms:execution-target-change'));
    }
}

function safeNotebookUrl(target: ExecutionTarget): string | null {
    const raw = target.capabilities.notebook_url;
    if (typeof raw !== 'string') return null;
    const trimmed = raw.trim();
    if (!trimmed) return null;
    try {
        const parsed = new URL(trimmed);
        return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? trimmed : null;
    } catch {
        return null;
    }
}

function readPartitionPolicy(target: ExecutionTarget): TargetPartitionPolicy {
    const scheduling = target.capabilities.scheduling;
    if (!scheduling || typeof scheduling !== 'object') return {};
    const partition = (scheduling as Record<string, unknown>).partition;
    if (!partition || typeof partition !== 'object') return {};
    const rec = partition as Record<string, unknown>;
    return {
        max_vram_mb: typeof rec.max_vram_mb === 'number' && Number.isFinite(rec.max_vram_mb) ? rec.max_vram_mb : null,
        reserved_vram_mb: typeof rec.reserved_vram_mb === 'number' && Number.isFinite(rec.reserved_vram_mb) ? rec.reserved_vram_mb : 0,
        max_concurrent_jobs: typeof rec.max_concurrent_jobs === 'number' && Number.isFinite(rec.max_concurrent_jobs) ? rec.max_concurrent_jobs : null,
        target_vram_fill: typeof rec.target_vram_fill === 'number' && Number.isFinite(rec.target_vram_fill) ? rec.target_vram_fill : null,
    };
}

function formatPartitionSummary(policy: TargetPartitionPolicy): string | null {
    const parts: string[] = [];
    if (policy.max_vram_mb != null) parts.push(`max ${policy.max_vram_mb} MB`);
    if (policy.reserved_vram_mb != null && policy.reserved_vram_mb > 0) parts.push(`reserve ${policy.reserved_vram_mb} MB`);
    if (policy.max_concurrent_jobs != null) parts.push(`max ${policy.max_concurrent_jobs} job${policy.max_concurrent_jobs === 1 ? '' : 's'}`);
    if (policy.target_vram_fill != null) parts.push(`fill ${Math.round(policy.target_vram_fill * 100)}%`);
    return parts.length > 0 ? `Partition: ${parts.join(' · ')}` : null;
}

function PartitionEditor({ target }: { target: ExecutionTarget }) {
    const queryClient = useQueryClient();
    const serverPolicy = readPartitionPolicy(target);
    const serverMaxVram = serverPolicy.max_vram_mb != null ? String(serverPolicy.max_vram_mb) : '';
    const serverReservedVram = String(serverPolicy.reserved_vram_mb ?? 0);
    const serverMaxJobs = serverPolicy.max_concurrent_jobs != null ? String(serverPolicy.max_concurrent_jobs) : '';
    const serverTargetFill = serverPolicy.target_vram_fill != null ? String(serverPolicy.target_vram_fill) : '';

    const [maxVramInput, setMaxVramInput] = useState(serverMaxVram);
    const [reservedVramInput, setReservedVramInput] = useState(serverReservedVram);
    const [maxJobsInput, setMaxJobsInput] = useState(serverMaxJobs);
    const [targetFillInput, setTargetFillInput] = useState(serverTargetFill);
    const [isDirty, setIsDirty] = useState(false);
    const [validationError, setValidationError] = useState<string | null>(null);
    const editVersionRef = useRef(0);

    useEffect(() => {
        if (isDirty) return;
        setMaxVramInput(serverMaxVram);
        setReservedVramInput(serverReservedVram);
        setMaxJobsInput(serverMaxJobs);
        setTargetFillInput(serverTargetFill);
    }, [isDirty, serverMaxVram, serverReservedVram, serverMaxJobs, serverTargetFill]);

    const saveMutation = useMutation({
        mutationFn: ({ policy }: { policy: TargetPartitionPolicy; version: number }) =>
            updateExecutionTargetPartition(target.id, policy),
        onSuccess: async (_response, variables) => {
            await queryClient.invalidateQueries({ queryKey: ['execution-targets'] });
            if (editVersionRef.current === variables.version) {
                setIsDirty(false);
            }
        },
    });

    const markDirty = () => {
        editVersionRef.current += 1;
        setIsDirty(true);
        setValidationError(null);
        if (saveMutation.isSuccess || saveMutation.isError) {
            saveMutation.reset();
        }
    };

    const failValidation = (message: string) => {
        if (saveMutation.isSuccess || saveMutation.isError) {
            saveMutation.reset();
        }
        setValidationError(message);
    };

    const handleSubmit = (event: FormEvent) => {
        event.preventDefault();
        setValidationError(null);

        const parseOptionalInt = (raw: string, label: string, min: number, max?: number): { ok: true; value: number | null } | { ok: false } => {
            const trimmed = raw.trim();
            if (!trimmed) return { ok: true, value: null };
            const parsed = Number(trimmed);
            if (!Number.isInteger(parsed) || parsed < min || (max != null && parsed > max)) {
                failValidation(`${label} must be an integer${max != null ? ` between ${min} and ${max}` : ` >= ${min}`}.`);
                return { ok: false };
            }
            return { ok: true, value: parsed };
        };

        const maxVram = parseOptionalInt(maxVramInput, 'Max VRAM (MB)', 512);
        if (!maxVram.ok) return;

        const reservedTrimmed = reservedVramInput.trim();
        const reservedVram = reservedTrimmed === '' ? 0 : Number(reservedTrimmed);
        if (!Number.isInteger(reservedVram) || reservedVram < 0) {
            failValidation('Reserved VRAM (MB) must be an integer >= 0.');
            return;
        }

        if (maxVram.value != null && reservedVram >= maxVram.value) {
            failValidation('Reserved VRAM (MB) must be less than Max VRAM (MB).');
            return;
        }

        const maxJobs = parseOptionalInt(maxJobsInput, 'Max concurrent jobs', 1, 64);
        if (!maxJobs.ok) return;

        const fillTrimmed = targetFillInput.trim();
        let targetFill: number | null = null;
        if (fillTrimmed !== '') {
            const parsedFill = Number(fillTrimmed);
            if (!Number.isFinite(parsedFill) || parsedFill < 0.05 || parsedFill > 0.99) {
                failValidation('Target VRAM fill must be between 0.05 and 0.99.');
                return;
            }
            targetFill = parsedFill;
        }

        saveMutation.mutate({
            policy: {
                max_vram_mb: maxVram.value,
                reserved_vram_mb: reservedVram,
                max_concurrent_jobs: maxJobs.value,
                target_vram_fill: targetFill,
            },
            version: editVersionRef.current,
        });
    };

    return (
        <form
            noValidate
            onSubmit={handleSubmit}
            aria-label={`GPU partition policy for ${target.name ?? target.provider_instance_id}`}
            className="mt-2 space-y-2 border-t border-[var(--border-primary)] pt-2 text-xs"
        >
            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                <label className="flex flex-col gap-1 text-[var(--text-secondary)]">
                    Max VRAM (MB)
                    <input
                        type="number"
                        min={512}
                        step={1}
                        value={maxVramInput}
                        onChange={(event) => {
                            markDirty();
                            setMaxVramInput(event.target.value);
                        }}
                        placeholder="Unbounded"
                        aria-label="Max VRAM (MB)"
                        className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                    />
                </label>
                <label className="flex flex-col gap-1 text-[var(--text-secondary)]">
                    Reserved VRAM (MB)
                    <input
                        type="number"
                        min={0}
                        step={1}
                        value={reservedVramInput}
                        onChange={(event) => {
                            markDirty();
                            setReservedVramInput(event.target.value);
                        }}
                        aria-label="Reserved VRAM (MB)"
                        className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                    />
                </label>
                <label className="flex flex-col gap-1 text-[var(--text-secondary)]">
                    Max concurrent jobs
                    <input
                        type="number"
                        min={1}
                        max={64}
                        step={1}
                        value={maxJobsInput}
                        onChange={(event) => {
                            markDirty();
                            setMaxJobsInput(event.target.value);
                        }}
                        placeholder="Unbounded"
                        aria-label="Max concurrent jobs"
                        className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                    />
                </label>
                <label className="flex flex-col gap-1 text-[var(--text-secondary)]">
                    Target VRAM fill
                    <input
                        type="number"
                        min={0.05}
                        max={0.99}
                        step="any"
                        value={targetFillInput}
                        onChange={(event) => {
                            markDirty();
                            setTargetFillInput(event.target.value);
                        }}
                        placeholder="Default"
                        aria-label="Target VRAM fill"
                        className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                    />
                </label>
            </div>
            <div className="flex flex-wrap items-center gap-2">
                <button
                    type="submit"
                    disabled={saveMutation.isPending}
                    className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1 text-xs font-semibold text-emerald-200 disabled:opacity-50"
                >
                    {saveMutation.isPending ? 'Saving…' : 'Save partition'}
                </button>
                {saveMutation.isSuccess && (
                    <span role="status" className="text-emerald-300">Partition saved</span>
                )}
                {(validationError || saveMutation.isError) && (
                    <span role="alert" className="text-red-300">
                        {validationError ?? `Partition update failed: ${colabOperationErrorMessage(saveMutation.error)}`}
                    </span>
                )}
            </div>
        </form>
    );
}

/** Google Colab workers: CCU usage, discovery, confirmed start/stop, attach/detach, and GPU partitioning. */
export function ColabWorkerFleet({
    executionTargetsQuery,
    compact = false,
}: {
    executionTargetsQuery: ExecutionTargetsQuery;
    compact?: boolean;
}) {
    const queryClient = useQueryClient();
    const [showStartForm, setShowStartForm] = useState(false);
    const [forceDetachTargetId, setForceDetachTargetId] = useState<string | null>(null);
    const [forceStopEndpoint, setForceStopEndpoint] = useState<string | null>(null);
    const [selectedGpu, setSelectedGpu] = useState<ColabCreateRuntimeRequest['gpu']>('T4');
    const [highMem, setHighMem] = useState(false);
    const [runtimeName, setRuntimeName] = useState('');
    const [confirmStartOpen, setConfirmStartOpen] = useState(false);
    const [confirmStopEndpoint, setConfirmStopEndpoint] = useState<string | null>(null);
    const [openPartitionTargetId, setOpenPartitionTargetId] = useState<string | null>(null);
    const submittingAttachRef = useRef<Set<string>>(new Set());
    const [submittingAttachIds, setSubmittingAttachIds] = useState<ReadonlySet<string>>(() => new Set());

    const isHighMemIncluded = selectedGpu === 'L4';
    const effectiveHighMem = isHighMemIncluded ? true : highMem;
    const trimmedName = runtimeName.trim();

    const usageQuery = useQuery({
        queryKey: ['colab-usage'],
        queryFn: ({ signal }) => fetchColabUsage(signal),
        retry: false,
        staleTime: 60_000,
        refetchOnWindowFocus: false,
    });

    const colabDiscoverMutation = useMutation({
        mutationFn: refreshColabExecutionTargets,
        onMutate: () => {
            resetActionFeedback('discover');
        },
        onSuccess: () => Promise.all([
            queryClient.invalidateQueries({ queryKey: ['execution-targets'] }),
            queryClient.invalidateQueries({ queryKey: ['colab-usage'] }),
        ]),
    });

    const startColabMutation = useMutation({
        mutationFn: (request: ColabCreateRuntimeRequest) => createColabRuntime(request),
        onMutate: () => {
            resetActionFeedback('start');
        },
        onSuccess: () => {
            setConfirmStartOpen(false);
            setShowStartForm(false);
            setRuntimeName('');
        },
        onSettled: () => Promise.all([
            queryClient.invalidateQueries({ queryKey: ['execution-targets'] }),
            queryClient.invalidateQueries({ queryKey: ['colab-usage'] }),
        ]),
    });

    const attachColabMutation = useMutation({
        mutationFn: (providerInstanceId: string) => {
            const target = executionTargetsQuery.data?.data.find(
                (item) => item.provider === 'colab' && item.provider_instance_id === providerInstanceId,
            );
            const preserveEndpoint = Boolean(
                target && (target.active || target.state !== 'discovered') && target.remote_root,
            );
            return activateExecutionTarget(
                providerInstanceId,
                preserveEndpoint && target
                    ? { username: target.username ?? undefined, remote_root: target.remote_root }
                    : undefined,
                'colab',
            );
        },
        onMutate: () => {
            resetActionFeedback('attach');
        },
        onSettled: async (_data, _error, providerInstanceId) => {
            try {
                await queryClient.invalidateQueries({ queryKey: ['execution-targets'] });
            } finally {
                submittingAttachRef.current.delete(providerInstanceId);
                setSubmittingAttachIds(new Set(submittingAttachRef.current));
            }
        },
    });

    useEffect(() => {
        if (
            attachColabMutation.isError
            && !executionTargetsQuery.isError
            && executionTargetsQuery.data?.data.some(
                (target) => target.provider === 'colab'
                    && target.provider_instance_id === attachColabMutation.variables
                    && target.active
                    && target.state === 'ready'
                    && target.setup?.phase === 'ready'
                    && !target.last_error,
            )
        ) {
            attachColabMutation.reset();
        }
    }, [
        attachColabMutation.isError,
        attachColabMutation.variables,
        attachColabMutation.reset,
        executionTargetsQuery.data,
        executionTargetsQuery.isError,
    ]);

    const detachColabMutation = useMutation({
        mutationFn: ({ targetId, force = false }: { targetId: string; force?: boolean }) =>
            deactivateExecutionTarget(targetId, force ? { force: true } : undefined),
        onMutate: ({ force }) => {
            resetActionFeedback('detach');
            if (!force) setForceDetachTargetId(null);
        },
        onSuccess: (response) => {
            setForceDetachTargetId(null);
            clearSelectedTargetStorage(response.data.id);
            return queryClient.invalidateQueries({ queryKey: ['execution-targets'] });
        },
        onError: (error, variables) => {
            const message = colabOperationErrorMessage(error);
            if (!variables.force && /unpulled|force=true/i.test(message)) {
                setForceDetachTargetId(variables.targetId);
            }
        },
    });

    const dismissColabMutation = useMutation({
        mutationFn: dismissExecutionTarget,
        onMutate: () => {
            resetActionFeedback('dismiss');
        },
        onSuccess: () => queryClient.invalidateQueries({ queryKey: ['execution-targets'] }),
    });

    const stopColabMutation = useMutation({
        mutationFn: ({ endpoint, force = false }: { endpoint: string; targetId: string; force?: boolean }) =>
            stopColabRuntime(endpoint, force ? { confirm: true, force: true } : { confirm: true }),
        onMutate: ({ force }) => {
            resetActionFeedback('stop');
            if (!force) setForceStopEndpoint(null);
        },
        onSuccess: (response, variables) => {
            clearSelectedTargetStorage(response.data.target_id ?? variables.targetId);
            setConfirmStopEndpoint(null);
            setForceStopEndpoint(null);
            return Promise.all([
                queryClient.invalidateQueries({ queryKey: ['execution-targets'] }),
                queryClient.invalidateQueries({ queryKey: ['colab-usage'] }),
            ]);
        },
        onError: (error, variables) => {
            const status = (error as { response?: { status?: number } } | null)?.response?.status;
            const message = colabOperationErrorMessage(error);
            if (
                !variables.force
                && (status == null || status === 409)
                && /unpulled remote results|unpulled|force=true/i.test(message)
            ) {
                setForceStopEndpoint(variables.endpoint);
            }
        },
    });

    const resetActionFeedback = (
        active: 'discover' | 'start' | 'attach' | 'detach' | 'dismiss' | 'stop',
    ) => {
        if (active !== 'discover') colabDiscoverMutation.reset();
        if (active !== 'start') startColabMutation.reset();
        if (active !== 'attach') attachColabMutation.reset();
        if (active !== 'detach') {
            detachColabMutation.reset();
            setForceDetachTargetId(null);
        }
        if (active !== 'dismiss') dismissColabMutation.reset();
        if (active !== 'stop') {
            stopColabMutation.reset();
            setForceStopEndpoint(null);
        }
    };

    const startAttach = (providerInstanceId: string) => {
        if (submittingAttachRef.current.has(providerInstanceId)) return;
        submittingAttachRef.current.add(providerInstanceId);
        setSubmittingAttachIds(new Set(submittingAttachRef.current));
        attachColabMutation.mutate(providerInstanceId);
    };

    const colabTargets = executionTargetsQuery.isError
        ? []
        : (executionTargetsQuery.data?.data ?? []).filter((target) => target.provider === 'colab');
    const usage = usageQuery.data?.data;

    return (
        <div
            className={compact ? 'space-y-2' : 'space-y-3'}
            aria-label="Google Colab workers"
            data-bms-colab-worker-fleet="true"
        >
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                    <h3 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-[var(--text-muted)]">
                        Google Colab
                    </h3>
                    {usage?.available ? (
                        <span className="text-xs tabular-nums text-[var(--text-secondary)]" aria-label="Colab compute usage">
                            CCU balance: {usage.current_balance != null ? `${usage.current_balance.toFixed(2)} CCU` : 'n/a'}
                            {' · '}
                            Burn: {usage.consumption_rate_hourly != null ? `${usage.consumption_rate_hourly.toFixed(2)} CCU/hr` : 'n/a'}
                        </span>
                    ) : usage ? (
                        <span className="text-xs text-[var(--text-muted)]">
                            {usage.message || (usage.credential_configured ? 'Colab usage unavailable' : 'Colab credentials not configured')}
                        </span>
                    ) : usageQuery.isError ? (
                        <span className="text-xs text-[var(--text-muted)]">Colab usage unavailable</span>
                    ) : null}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                    <button
                        type="button"
                        onClick={() => colabDiscoverMutation.mutate()}
                        disabled={colabDiscoverMutation.isPending}
                        className="rounded-lg border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-primary))] px-2.5 py-1 text-[11px] font-medium text-[var(--text-secondary)] transition-colors hover:text-[var(--text-primary)] disabled:cursor-wait disabled:opacity-60"
                        title="Query Google Colab for existing GPU runtimes"
                    >
                        {colabDiscoverMutation.isPending ? 'Discovering Colab...' : 'Discover Colab'}
                    </button>
                    <button
                        type="button"
                        aria-expanded={showStartForm}
                        disabled={startColabMutation.isPending}
                        onClick={() => {
                            setShowStartForm((open) => {
                                if (open) setConfirmStartOpen(false);
                                return !open;
                            });
                        }}
                        className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1 text-[11px] font-medium text-emerald-200 transition-colors hover:bg-emerald-500/20 disabled:opacity-50"
                    >
                        Start Colab GPU
                    </button>
                </div>
            </div>

            {showStartForm && (
                <div
                    aria-label="Start Colab GPU form"
                    className="space-y-2 rounded-2xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] p-3 text-xs"
                >
                    <div className="flex flex-wrap items-end gap-3">
                        <label className="flex flex-col gap-1 text-[var(--text-secondary)]">
                            GPU
                            <select
                                aria-label="Colab GPU"
                                value={selectedGpu}
                                disabled={startColabMutation.isPending}
                                onChange={(event) => {
                                    const nextGpu = event.target.value as ColabCreateRuntimeRequest['gpu'];
                                    setSelectedGpu(nextGpu);
                                    setConfirmStartOpen(false);
                                }}
                                className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)] disabled:opacity-50"
                            >
                                {COLAB_GPU_OPTIONS.map((gpu) => (
                                    <option key={gpu} value={gpu}>{gpu}</option>
                                ))}
                            </select>
                        </label>
                        <label className="flex items-center gap-1.5 pb-1 text-[var(--text-secondary)]">
                            <input
                                type="checkbox"
                                aria-label="High-RAM"
                                checked={effectiveHighMem}
                                disabled={isHighMemIncluded || startColabMutation.isPending}
                                onChange={(event) => {
                                    setHighMem(event.target.checked);
                                    setConfirmStartOpen(false);
                                }}
                            />
                            <span>High-RAM</span>
                            {isHighMemIncluded && (
                                <span className="text-[var(--text-muted)]">(included on L4)</span>
                            )}
                        </label>
                        <label className="flex min-w-[10rem] flex-1 flex-col gap-1 text-[var(--text-secondary)]">
                            Name (optional)
                            <input
                                type="text"
                                aria-label="Colab runtime name"
                                value={runtimeName}
                                maxLength={255}
                                disabled={startColabMutation.isPending}
                                placeholder="Optional name"
                                onChange={(event) => {
                                    setRuntimeName(event.target.value);
                                    setConfirmStartOpen(false);
                                }}
                                className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)] disabled:opacity-50"
                            />
                        </label>
                        {!confirmStartOpen && (
                            <button
                                type="button"
                                onClick={() => setConfirmStartOpen(true)}
                                disabled={startColabMutation.isPending}
                                className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-1.5 text-xs font-semibold text-emerald-200 disabled:opacity-50"
                            >
                                Start runtime
                            </button>
                        )}
                    </div>

                    {confirmStartOpen && (
                        <div
                            role="region"
                            aria-label="Confirm Colab runtime start"
                            className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-500/30 bg-amber-500/10 p-2.5 text-amber-100"
                        >
                            <span>
                                Confirm starting Colab {selectedGpu}{effectiveHighMem ? ' (high-RAM)' : ''}
                                {trimmedName ? ` (${trimmedName})` : ''}? This allocates a paid Colab runtime and consumes CCU.
                            </span>
                            <div className="flex items-center gap-2">
                                <button
                                    type="button"
                                    disabled={startColabMutation.isPending}
                                    onClick={() => startColabMutation.mutate({
                                        gpu: selectedGpu,
                                        high_mem: effectiveHighMem,
                                        name: trimmedName || null,
                                        confirm: true,
                                    })}
                                    className="rounded-lg border border-emerald-500/40 bg-emerald-500/20 px-2.5 py-1 text-xs font-semibold text-emerald-100 disabled:opacity-50"
                                >
                                    {startColabMutation.isPending ? 'Starting…' : 'Confirm start'}
                                </button>
                                <button
                                    type="button"
                                    disabled={startColabMutation.isPending}
                                    onClick={() => setConfirmStartOpen(false)}
                                    className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1 text-xs text-[var(--text-secondary)]"
                                >
                                    Cancel
                                </button>
                            </div>
                        </div>
                    )}
                </div>
            )}

            {colabDiscoverMutation.isError && (
                <div className="rounded-2xl border border-red-500/20 bg-red-500/10 p-3 text-sm text-red-200" role="alert">
                    Colab discovery failed: {colabOperationErrorMessage(colabDiscoverMutation.error)}
                </div>
            )}
            {colabDiscoverMutation.isSuccess && (
                <div
                    className={`rounded-2xl border p-3 text-sm ${colabDiscoverMutation.data.data.available
                        ? 'border-emerald-500/25 bg-emerald-500/10 text-emerald-200'
                        : 'border-amber-500/25 bg-amber-500/10 text-amber-200'}`}
                    role="status"
                >
                    {colabDiscoverMutation.data.data.available ? 'Colab discovery complete' : 'Colab inventory unavailable'}: {colabDiscoverMutation.data.data.message}
                </div>
            )}
            {startColabMutation.isSuccess && (
                <div className="rounded-2xl border border-emerald-500/25 bg-emerald-500/10 p-3 text-sm text-emerald-200" role="status">
                    Colab runtime started: {startColabMutation.data.data.name ?? startColabMutation.data.data.provider_instance_id}
                </div>
            )}
            {stopColabMutation.isSuccess && (
                <div className="rounded-2xl border border-emerald-500/25 bg-emerald-500/10 p-3 text-sm text-emerald-200" role="status">
                    Colab runtime stopped: {stopColabMutation.data.data.endpoint}
                </div>
            )}
            {executionTargetsQuery.isSuccess && colabTargets.length === 0 && (
                <div role="status" className="text-sm text-[var(--text-muted)]">
                    No owned Colab runtimes. Discover existing runtimes or start a Colab GPU.
                </div>
            )}
            {executionTargetsQuery.isError && (
                <div role="alert" className="text-sm text-amber-200">
                    Colab inventory unavailable or expired. Discover again; any selected worker is retained, not switched to Local.
                </div>
            )}

            {colabTargets.length > 0 && (
                <div className="grid gap-2 lg:grid-cols-2" aria-label="Colab workers">
                    {colabTargets.map((target) => {
                        const isReady = target.active && target.state === 'ready';
                        const isSubmittingAttach = submittingAttachIds.has(target.provider_instance_id);
                        const isAttaching = target.state === 'probing'
                            || isSubmittingAttach
                            || (attachColabMutation.isPending && attachColabMutation.variables === target.provider_instance_id);
                        const hasActivePreload = Boolean(target.preload?.recovery_required)
                            || ACTIVE_PRELOAD_PHASES.has(target.preload?.phase ?? '');
                        const stateLabel = isReady
                            ? 'Ready'
                            : isAttaching
                                ? 'Checking readiness'
                                : target.active
                                    ? 'Attached — runtime not ready'
                                    : target.state === 'unavailable'
                                        ? 'Unavailable'
                                        : target.state === 'inactive'
                                            ? 'Inactive'
                                            : 'Discovered';
                        const canAttach = !target.can_remove_from_list && !isReady && !isAttaching && Boolean(target.provider_instance_id);
                        const activeJobs = activeExecutionTargetJobIds(target).length;
                        const accelerator = typeof target.capabilities.accelerator === 'string' && target.capabilities.accelerator.trim()
                            ? target.capabilities.accelerator.trim()
                            : typeof target.capabilities.gpu_name === 'string' && target.capabilities.gpu_name.trim()
                                ? target.capabilities.gpu_name.trim()
                                : 'GPU';
                        const machineShape = typeof target.capabilities.machine_shape === 'string' && target.capabilities.machine_shape.trim()
                            ? target.capabilities.machine_shape.trim()
                            : null;
                        const notebookUrl = safeNotebookUrl(target);
                        const partitionPolicy = readPartitionPolicy(target);
                        const partitionSummary = formatPartitionSummary(partitionPolicy);
                        const isPartitionOpen = openPartitionTargetId === target.id;
                        const isConfirmingStop = confirmStopEndpoint === target.provider_instance_id;
                        const canForceStop = forceStopEndpoint === target.provider_instance_id;
                        const isStoppingThis = stopColabMutation.isPending
                            && stopColabMutation.variables?.endpoint === target.provider_instance_id;
                        const stopBlocked = isStoppingThis || isAttaching || hasActivePreload;

                        return (
                            <div
                                key={target.id}
                                className="flex flex-col gap-2 rounded-2xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] p-3"
                            >
                                <div className="flex flex-col items-stretch gap-3 sm:flex-row sm:items-center">
                                    <div className="min-w-0 flex-1 [overflow-wrap:anywhere] text-sm text-[var(--text-secondary)]">
                                        <div className="flex flex-wrap items-center gap-2">
                                            <span
                                                className={`h-2 w-2 shrink-0 rounded-full ${isReady ? 'bg-emerald-400' : isAttaching ? 'bg-sky-400 animate-pulse' : target.active ? 'bg-amber-400' : 'bg-slate-500'}`}
                                                aria-hidden="true"
                                            />
                                            <span className="font-semibold text-[var(--text-primary)]">
                                                {target.name ?? `Colab ${target.provider_instance_id}`}
                                            </span>
                                            <span className={isReady ? 'font-semibold text-emerald-300' : 'text-[var(--text-muted)]'}>
                                                {stateLabel}
                                            </span>
                                            {isReady && (
                                                <span className="text-xs text-[var(--text-muted)]">
                                                    {activeJobs === 0 ? 'idle' : `${activeJobs} active job${activeJobs === 1 ? '' : 's'}`}
                                                </span>
                                            )}
                                        </div>
                                        <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs">
                                            <span>
                                                {String(target.capabilities.gpu_count ?? 1)} × {accelerator}
                                                {machineShape ? ` · ${machineShape}` : ''}
                                            </span>
                                            {partitionSummary && (
                                                <span className="text-[var(--text-muted)]">· {partitionSummary}</span>
                                            )}
                                            {notebookUrl && (
                                                <a
                                                    href={notebookUrl}
                                                    target="_blank"
                                                    rel="noopener noreferrer"
                                                    className="underline decoration-dotted hover:text-[var(--text-primary)]"
                                                >
                                                    Open notebook
                                                </a>
                                            )}
                                        </div>
                                        {target.setup && (target.active || target.setup.phase !== 'ready') && (
                                            <div
                                                role="status"
                                                className={`mt-1 text-xs ${target.setup.phase === 'failed' ? 'text-red-300' : 'text-[var(--text-muted)]'}`}
                                            >
                                                Setup · {target.setup.phase}: {target.setup.message}
                                            </div>
                                        )}
                                        {target.last_error && target.last_error !== target.setup?.message && (
                                            <div className="mt-1 text-xs text-red-300">{target.last_error}</div>
                                        )}
                                    </div>
                                    <div
                                        role="group"
                                        aria-label="Colab worker actions"
                                        className="flex max-w-full shrink-0 flex-wrap items-center justify-end gap-2 sm:ml-auto"
                                    >
                                        {target.active && (
                                            <>
                                                <button
                                                    type="button"
                                                    onClick={() => detachColabMutation.mutate({ targetId: target.id })}
                                                    disabled={(detachColabMutation.isPending && detachColabMutation.variables?.targetId === target.id) || isAttaching}
                                                    className="shrink-0 whitespace-nowrap rounded-xl border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs font-semibold text-amber-200 disabled:opacity-50"
                                                >
                                                    {detachColabMutation.isPending && detachColabMutation.variables?.targetId === target.id ? 'Detaching…' : 'Detach'}
                                                </button>
                                                {forceDetachTargetId === target.id && (
                                                    <button
                                                        type="button"
                                                        onClick={() => detachColabMutation.mutate({ targetId: target.id, force: true })}
                                                        disabled={detachColabMutation.isPending && detachColabMutation.variables?.targetId === target.id}
                                                        className="shrink-0 whitespace-nowrap rounded-xl border border-red-500/50 bg-red-500/15 px-3 py-2 text-xs font-semibold text-red-200 disabled:opacity-50"
                                                    >
                                                        Force detach
                                                    </button>
                                                )}
                                            </>
                                        )}
                                        {target.can_remove_from_list && (
                                            <button
                                                type="button"
                                                onClick={() => dismissColabMutation.mutate(target.id)}
                                                disabled={dismissColabMutation.isPending}
                                                title="Hide this absent worker. Job history is retained."
                                                className="shrink-0 whitespace-nowrap rounded-xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-primary))] px-3 py-2 text-xs font-semibold text-[var(--text-secondary)] disabled:opacity-50"
                                            >
                                                {dismissColabMutation.isPending && dismissColabMutation.variables === target.id ? 'Removing…' : 'Remove from list'}
                                            </button>
                                        )}
                                        {!isReady && !target.can_remove_from_list && (
                                            <button
                                                type="button"
                                                onClick={() => startAttach(target.provider_instance_id)}
                                                disabled={!canAttach || isSubmittingAttach}
                                                className="shrink-0 whitespace-nowrap rounded-xl border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs font-semibold text-emerald-200 disabled:opacity-40"
                                            >
                                                {isAttaching ? 'Attaching…' : target.active ? 'Retry setup' : 'Attach worker'}
                                            </button>
                                        )}
                                        <button
                                            type="button"
                                            aria-expanded={isPartitionOpen}
                                            onClick={() => setOpenPartitionTargetId((current) => (current === target.id ? null : target.id))}
                                            className="shrink-0 whitespace-nowrap rounded-xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-primary))] px-3 py-2 text-xs font-semibold text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                                        >
                                            GPU Partition
                                        </button>
                                        {!target.can_remove_from_list && (
                                            <button
                                                type="button"
                                                onClick={() => {
                                                    setConfirmStopEndpoint(target.provider_instance_id);
                                                    setForceStopEndpoint(null);
                                                }}
                                                disabled={stopBlocked}
                                                title={isAttaching
                                                    ? 'Cannot stop while worker is attaching'
                                                    : hasActivePreload
                                                        ? 'Cannot stop while runtime preload is active'
                                                        : undefined}
                                                className="shrink-0 whitespace-nowrap rounded-xl border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs font-semibold text-red-200 disabled:opacity-50"
                                            >
                                                Stop
                                            </button>
                                        )}
                                    </div>
                                </div>

                                {isConfirmingStop && (
                                    <div
                                        role="region"
                                        aria-label="Confirm Colab runtime stop"
                                        className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-red-500/30 bg-red-500/10 p-2.5 text-xs text-red-100"
                                    >
                                        <span>
                                            {canForceStop
                                                ? `Force stop Colab runtime ${target.name ?? target.provider_instance_id}? Unpulled remote results on this worker will be permanently lost.`
                                                : `Stop Colab runtime ${target.name ?? target.provider_instance_id}? This terminates the runtime.${activeJobs > 0 ? ` (${activeJobs} active job${activeJobs === 1 ? '' : 's'} claimed)` : ''}`}
                                        </span>
                                        <div className="flex items-center gap-2">
                                            {canForceStop ? (
                                                <button
                                                    type="button"
                                                    disabled={stopBlocked}
                                                    onClick={() => stopColabMutation.mutate({
                                                        endpoint: target.provider_instance_id,
                                                        targetId: target.id,
                                                        force: true,
                                                    })}
                                                    className="rounded-lg border border-red-500/60 bg-red-500/25 px-2.5 py-1 text-xs font-semibold text-red-100 disabled:opacity-50"
                                                >
                                                    {isStoppingThis ? 'Stopping…' : 'Force stop'}
                                                </button>
                                            ) : (
                                                <button
                                                    type="button"
                                                    disabled={stopBlocked}
                                                    onClick={() => stopColabMutation.mutate({
                                                        endpoint: target.provider_instance_id,
                                                        targetId: target.id,
                                                    })}
                                                    className="rounded-lg border border-red-500/50 bg-red-500/20 px-2.5 py-1 text-xs font-semibold text-red-100 disabled:opacity-50"
                                                >
                                                    {isStoppingThis ? 'Stopping…' : 'Confirm stop'}
                                                </button>
                                            )}
                                            <button
                                                type="button"
                                                disabled={isStoppingThis}
                                                onClick={() => {
                                                    setConfirmStopEndpoint(null);
                                                    setForceStopEndpoint(null);
                                                }}
                                                className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1 text-xs text-[var(--text-secondary)]"
                                            >
                                                Cancel
                                            </button>
                                        </div>
                                    </div>
                                )}

                                {isPartitionOpen && (
                                    <PartitionEditor
                                        key={target.id}
                                        target={target}
                                    />
                                )}
                            </div>
                        );
                    })}
                </div>
            )}

            {(
                startColabMutation.isError
                || attachColabMutation.isError
                || detachColabMutation.isError
                || dismissColabMutation.isError
                || stopColabMutation.isError
            ) && (
                <div className="rounded-2xl border border-red-500/20 bg-red-500/10 p-3 text-sm text-red-200" role="alert">
                    {startColabMutation.isError
                        ? 'Start Colab GPU failed'
                        : stopColabMutation.isError
                            ? 'Stop Colab runtime failed'
                            : dismissColabMutation.isError
                                ? 'Remove failed'
                                : attachColabMutation.isError
                                    ? 'Attach failed'
                                    : 'Detach failed'}:{' '}
                    {colabOperationErrorMessage(
                        startColabMutation.error
                        ?? stopColabMutation.error
                        ?? dismissColabMutation.error
                        ?? attachColabMutation.error
                        ?? detachColabMutation.error,
                    )}
                </div>
            )}
        </div>
    );
}
