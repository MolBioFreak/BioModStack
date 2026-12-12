import { useEffect, useRef, useState, type FormEvent } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import {
    updateExecutionTargetPartition,
    type ExecutionTarget,
    type TargetPartitionPolicy,
} from '../lib/api';

function defaultOperationErrorMessage(error: unknown): string {
    const detail = (error as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail;
    if (typeof detail === 'string' && detail.trim()) return detail;
    return error instanceof Error && error.message ? error.message : 'Unknown error';
}

export function readPartitionPolicy(target: ExecutionTarget): TargetPartitionPolicy {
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

export function formatPartitionSummary(policy: TargetPartitionPolicy): string | null {
    const parts: string[] = [];
    if (policy.max_vram_mb != null) parts.push(`max ${policy.max_vram_mb} MB`);
    if (policy.reserved_vram_mb != null && policy.reserved_vram_mb > 0) parts.push(`reserve ${policy.reserved_vram_mb} MB`);
    if (policy.max_concurrent_jobs != null) parts.push(`max ${policy.max_concurrent_jobs} job${policy.max_concurrent_jobs === 1 ? '' : 's'}`);
    if (policy.target_vram_fill != null) parts.push(`fill ${Math.round(policy.target_vram_fill * 100)}%`);
    return parts.length > 0 ? `Partition: ${parts.join(' · ')}` : null;
}

export function ExecutionTargetPartitionEditor({
    target,
    formatError = defaultOperationErrorMessage,
}: {
    target: ExecutionTarget;
    formatError?: (error: unknown) => string;
}) {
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

    const rawGpuCount = target.capabilities.gpu_count;
    const gpuCount = typeof rawGpuCount === 'number' && Number.isInteger(rawGpuCount) && rawGpuCount > 1 ? rawGpuCount : 1;

    return (
        <form
            noValidate
            onSubmit={handleSubmit}
            aria-label={`GPU partition policy for ${target.name ?? target.provider_instance_id}`}
            className="mt-2 space-y-2 border-t border-[var(--border-primary)] pt-2 text-xs"
        >
            {gpuCount > 1 && (
                <p className="text-[11px] text-[var(--text-muted)]">
                    VRAM limits apply per GPU; max concurrent jobs applies across all {gpuCount} GPUs.
                </p>
            )}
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
                        {validationError ?? `Partition update failed: ${formatError(saveMutation.error)}`}
                    </span>
                )}
            </div>
        </form>
    );
}
