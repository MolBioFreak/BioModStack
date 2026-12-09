import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { CatalogProvisionPanel, WorkflowProvisionPanel } from './dashboard/IndependentProvisionPanel';
import { useExecutionPlacement } from '../contexts/ExecutionPlacementContext';

import {
    EXECUTION_TARGET_POOL_ANY_REMOTE,
    EXECUTION_TARGET_POOL_ANY_WORKER,
    EXECUTION_TARGET_STORAGE_KEY,
    fetchExecutionTargets,
    formatExecutionTargetPoolLabel,
    formatProviderLabel,
    inferExecutionTargetProvider,
    isExecutionTargetPool,
    prepareJobSubmission, prepareExecutionPlacement, type WorkflowProvisionRequest, type CatalogProvisionSelection, type WorkflowPackSelection,
} from '../lib/api';

interface ExecutionTargetPickerProps {
    value?: string | null;
    onChange?: (targetId: string | null) => void;
    pinnedGpu?: number | null;
    onPinnedGpuChange?: (gpu: number | null) => void;
    requiredGpus?: number;
    disabled?: boolean;
    compact?: boolean;
    workflowRequest?: WorkflowProvisionRequest | null;
    preloadSelection?: CatalogProvisionSelection | WorkflowPackSelection;
    submissionOptions?: { launchContext?: boolean };
}

export function ExecutionTargetPicker({ value, onChange, pinnedGpu, onPinnedGpuChange, requiredGpus = 1, disabled = false, compact = false, workflowRequest, preloadSelection, submissionOptions }: ExecutionTargetPickerProps = {}) {
    const placementContext = useExecutionPlacement();
    const [, policyChanged] = useState(0);
    useEffect(() => {
        const changed = () => policyChanged(version => version + 1);
        window.addEventListener('bms:execution-policy-change', changed);
        return () => window.removeEventListener('bms:execution-policy-change', changed);
    }, []);
    const controlled = value !== undefined;
    const [storedTargetId, setSelectedTargetId] = useState(() => (
        controlled || placementContext !== null || typeof window === 'undefined'
            ? ''
            : window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) || ''
    ));
    useEffect(() => {
        if (controlled || placementContext !== null) return;
        const changed = () => setSelectedTargetId(window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) || '');
        window.addEventListener('bms:execution-target-change', changed);
        return () => window.removeEventListener('bms:execution-target-change', changed);
    }, [controlled, placementContext]);
    const selectedTargetId = controlled
        ? value ?? ''
        : (placementContext ? placementContext.executionTargetId : storedTargetId);
    const localTargetsQuery = useQuery({
        queryKey: ['execution-targets'],
        queryFn: fetchExecutionTargets,
        refetchInterval: 15_000,
        enabled: placementContext === null,
    });
    const targetsQuery = placementContext ? placementContext.targetsQuery : localTargetsQuery;

    const targets = useMemo(() => (targetsQuery.isError ? [] : (targetsQuery.data?.data ?? [])), [targetsQuery.isError, targetsQuery.data?.data]);
    const activeTargets = useMemo(() => targets.filter(target => target.active), [targets]);
    const readyTargets = useMemo(
        () => activeTargets.filter((target) => target.state === 'ready'),
        [activeTargets],
    );

    const selectTarget = (targetId: string) => {
        if (targetId !== selectedTargetId) {
            onPinnedGpuChange?.(null);
        }
        if (controlled) { onChange?.(targetId || null); return; }
        if (placementContext) { placementContext.setExecutionTargetId(targetId); return; }
        setSelectedTargetId(targetId);
        if (targetId) {
            window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, targetId);
        } else {
            window.sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
        }
        window.dispatchEvent(new Event('bms:execution-target-change'));
    };

    const effectiveRequiredGpus = Number.isInteger(requiredGpus) && requiredGpus > 1 ? requiredGpus : 1;
    const selectedPoolLabel = formatExecutionTargetPoolLabel(selectedTargetId);
    const selectedPool = isExecutionTargetPool(selectedTargetId);
    const targetGpuCount = (target: typeof activeTargets[number] | undefined): number | null => {
        const count = Number(target?.capabilities?.gpu_count);
        return Number.isFinite(count) && count > 0 ? count : null;
    };
    const isUnderCapacity = (target: typeof activeTargets[number] | undefined): boolean => {
        if (effectiveRequiredGpus <= 1 || !target) return false;
        const count = targetGpuCount(target);
        return count !== null && count < effectiveRequiredGpus;
    };
    const matchingReadyTargets = useMemo(
        () => readyTargets.filter((target) => {
            if (effectiveRequiredGpus <= 1) return true;
            const count = Number(target?.capabilities?.gpu_count);
            return Number.isFinite(count) && count >= effectiveRequiredGpus;
        }),
        [readyTargets, effectiveRequiredGpus],
    );
    const remoteGpuOptions = (target: typeof readyTargets[number] | undefined): number[] => {
        const count = Number(target?.capabilities?.gpu_count ?? 0);
        return Number.isFinite(count) && count > 1 ? Array.from({ length: count }, (_, idx) => idx) : [];
    };

    if (compact) {
        const selectedReady = selectedTargetId && !selectedPool ? readyTargets.find(target => target.id === selectedTargetId) : undefined;
        const selectedAny = selectedTargetId && !selectedPool ? targets.find(item => item.id === selectedTargetId) : undefined;
        const compactRemoteGpus = remoteGpuOptions(selectedReady);
        return (
            <section className="flex min-w-0 flex-wrap items-center gap-2.5" aria-label="Execution target">
                <span className="whitespace-nowrap text-[11px] font-bold uppercase tracking-[0.05em] text-[var(--text-muted)]">
                    Execution Target
                </span>
                <div className="flex flex-wrap items-center gap-2">
                    <button
                        type="button"
                        onClick={() => selectTarget('')}
                        aria-pressed={selectedTargetId === ''}
                        disabled={disabled}
                        className={`inline-flex items-center gap-2 whitespace-nowrap rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors ${selectedTargetId === ''
                            ? 'border-[var(--accent-primary)]/60 bg-[var(--accent-primary)]/16 text-[var(--text-primary)]'
                            : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)] hover:border-[var(--border-secondary)]'}`}
                    >
                        <span
                            aria-hidden="true"
                            className={`h-2 w-2 rounded-full ${selectedTargetId === '' ? 'bg-[var(--success)] shadow-[0_0_0_3px_rgba(84,216,162,0.18)]' : 'bg-slate-500'}`}
                        />
                        Local
                    </button>
                    <button
                        type="button"
                        onClick={() => selectTarget(EXECUTION_TARGET_POOL_ANY_REMOTE)}
                        aria-pressed={selectedTargetId === EXECUTION_TARGET_POOL_ANY_REMOTE}
                        disabled={disabled}
                        title="Dispatch to any ready remote worker; never falls back to Local"
                        className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors ${selectedTargetId === EXECUTION_TARGET_POOL_ANY_REMOTE
                            ? 'border-[var(--accent-primary)]/60 bg-[var(--accent-primary)]/16 text-[var(--text-primary)]'
                            : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)] hover:border-[var(--border-secondary)]'}`}
                    >
                        Any Ready Remote
                    </button>
                    <button
                        type="button"
                        onClick={() => selectTarget(EXECUTION_TARGET_POOL_ANY_WORKER)}
                        aria-pressed={selectedTargetId === EXECUTION_TARGET_POOL_ANY_WORKER}
                        disabled={disabled}
                        title="Dispatch to any ready remote worker or overflow to Local"
                        className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors ${selectedTargetId === EXECUTION_TARGET_POOL_ANY_WORKER
                            ? 'border-[var(--accent-primary)]/60 bg-[var(--accent-primary)]/16 text-[var(--text-primary)]'
                            : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)] hover:border-[var(--border-secondary)]'}`}
                    >
                        Any Worker
                    </button>
                    {activeTargets.map((target) => {
                        const underCap = isUnderCapacity(target);
                        const gpuCount = targetGpuCount(target);
                        return (
                            <button
                                key={target.id}
                                type="button"
                                onClick={() => selectTarget(target.id)}
                                aria-pressed={selectedTargetId === target.id}
                                disabled={disabled || target.state !== 'ready'}
                                title={target.state !== 'ready'
                                    ? target.last_error || target.setup?.message || 'Runtime not ready'
                                    : underCap
                                        ? `Has ${gpuCount} GPU${gpuCount === 1 ? '' : 's'}; job requests ${effectiveRequiredGpus} GPUs`
                                        : undefined}
                                className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors ${selectedTargetId === target.id
                                    ? 'border-[var(--accent-primary)]/60 bg-[var(--accent-primary)]/16 text-[var(--text-primary)]'
                                    : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)] hover:border-[var(--border-secondary)]'}`}
                            >
                                {formatProviderLabel(inferExecutionTargetProvider(target))} · {target.name ?? target.provider_instance_id}
                                {target.state !== 'ready' && (
                                    <span className="text-[11px] font-normal text-[var(--text-muted)]">
                                        (not ready)
                                    </span>
                                )}
                                {underCap && (
                                    <span className="text-[11px] font-normal text-warning">
                                        ({gpuCount} GPU{gpuCount === 1 ? '' : 's'} · needs {effectiveRequiredGpus})
                                    </span>
                                )}
                            </button>
                        );
                    })}
                </div>
                {selectedReady && effectiveRequiredGpus <= 1 && onPinnedGpuChange && compactRemoteGpus.length > 1 && (
                    <select
                        aria-label="Remote GPU pin"
                        value={pinnedGpu ?? ''}
                        disabled={disabled}
                        onChange={(e) => onPinnedGpuChange(e.target.value === '' ? null : Number(e.target.value))}
                        className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                    >
                        <option value="">Auto GPU</option>
                        {compactRemoteGpus.map((idx) => (
                            <option key={idx} value={idx}>GPU {idx}</option>
                        ))}
                    </select>
                )}
                {selectedPool ? (
                    <span className="whitespace-nowrap text-xs text-[var(--text-secondary)]">
                        {selectedPoolLabel} · {effectiveRequiredGpus > 1
                            ? (selectedTargetId === EXECUTION_TARGET_POOL_ANY_WORKER
                                ? `${matchingReadyTargets.length} of ${readyTargets.length} remote ready with ≥${effectiveRequiredGpus} GPUs + Local`
                                : matchingReadyTargets.length === 0
                                    ? `0 of ${readyTargets.length} remote ready with ≥${effectiveRequiredGpus} GPUs · queued jobs wait for a worker`
                                    : `${matchingReadyTargets.length} of ${readyTargets.length} remote ready with ≥${effectiveRequiredGpus} GPUs`)
                            : (selectedTargetId === EXECUTION_TARGET_POOL_ANY_WORKER
                                ? `${readyTargets.length} remote ready + Local`
                                : readyTargets.length === 0
                                    ? '0 remote ready · queued jobs wait for a worker'
                                    : `${readyTargets.length} remote ${readyTargets.length === 1 ? 'worker' : 'workers'} ready`)}
                    </span>
                ) : selectedReady ? (
                    <>
                        <span className="whitespace-nowrap text-xs text-[var(--text-secondary)]">
                            {String(selectedReady.capabilities.gpu_count ?? '?')} × {String(selectedReady.capabilities.gpu_name ?? 'GPU')}
                        </span>
                        {isUnderCapacity(selectedReady) && (
                            <span role="alert" className="text-xs text-warning">
                                Selected worker has {targetGpuCount(selectedReady)} GPU{targetGpuCount(selectedReady) === 1 ? '' : 's'}, fewer than the requested {effectiveRequiredGpus} GPUs.
                            </span>
                        )}
                    </>
                ) : selectedTargetId ? (
                    <span role="alert" className="text-xs text-[var(--text-error)]">
                        Selected worker {selectedTargetId} is unavailable. Choose Local or a ready worker.
                    </span>
                ) : (
                    <span className="whitespace-nowrap text-xs text-[var(--text-muted)]">
                        {readyTargets.length === 0
                            ? '0 remote workers ready · jobs and history stay on this host'
                            : `${readyTargets.length} remote ${readyTargets.length === 1 ? 'worker' : 'workers'} ready`}
                    </span>
                )}
                {targetsQuery.error && (
                    <p role="alert" className="w-full text-xs text-[var(--text-error)]">
                        Execution targets could not be refreshed. The selected placement is preserved; unavailable remote capacity cannot fall back to Local.
                    </p>
                )}
                {workflowRequest && selectedAny && (
                    <div className="w-full pt-1">
                        <WorkflowProvisionPanel
                            target={selectedAny}
                            workflowRequest={'workflow_type' in workflowRequest
                                ? workflowRequest.workflow_type === 'molecular_dynamics'
                                    ? { ...workflowRequest, request: { ...workflowRequest.request, intent: prepareExecutionPlacement({ ...workflowRequest.request.intent, execution_target_id: selectedAny.id }) } }
                                    : { ...workflowRequest, request: prepareExecutionPlacement({ ...workflowRequest.request, execution_target_id: selectedAny.id }) }
                                : prepareJobSubmission({ ...workflowRequest, execution_target_id: selectedAny.id }, submissionOptions)}
                            onChanged={() => targetsQuery.refetch()}
                        />
                    </div>
                )}
                {preloadSelection && selectedAny && (
                    <div className="w-full pt-1">
                        <CatalogProvisionPanel
                            target={selectedAny}
                            selection={preloadSelection}
                            showStatus={!workflowRequest}
                            onChanged={() => targetsQuery.refetch()}
                        />
                    </div>
                )}
            </section>
        );
    }

    return (
        <section className="mb-5 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-4" aria-label="Execution target">
            <div>
                <h2 className="text-sm font-semibold text-[var(--text-primary)]">Execution target</h2>
                <p className="mt-1 text-xs text-[var(--text-secondary)]">
                    BioModStack keeps jobs, history and results on this system. A selected worker runs the analysis.
                </p>
            </div>

            <div className="mt-4 flex flex-wrap gap-2">
                <button
                    type="button"
                    onClick={() => selectTarget('')}
                    aria-pressed={selectedTargetId === ''}
                    disabled={disabled}
                    className={`rounded-lg border px-3 py-2 text-sm ${selectedTargetId === ''
                        ? 'border-[var(--accent-primary)] bg-[color-mix(in_srgb,var(--accent-primary)_12%,var(--bg-secondary))] text-[var(--text-primary)]'
                        : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)]'}`}
                >
                    Local
                </button>
                <button
                    type="button"
                    onClick={() => selectTarget(EXECUTION_TARGET_POOL_ANY_REMOTE)}
                    aria-pressed={selectedTargetId === EXECUTION_TARGET_POOL_ANY_REMOTE}
                    disabled={disabled}
                    title="Dispatch to any ready remote worker; never falls back to Local"
                    className={`rounded-lg border px-3 py-2 text-sm ${selectedTargetId === EXECUTION_TARGET_POOL_ANY_REMOTE
                        ? 'border-[var(--accent-primary)] bg-[color-mix(in_srgb,var(--accent-primary)_12%,var(--bg-secondary))] text-[var(--text-primary)]'
                        : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)]'}`}
                >
                    Any Ready Remote
                </button>
                <button
                    type="button"
                    onClick={() => selectTarget(EXECUTION_TARGET_POOL_ANY_WORKER)}
                    aria-pressed={selectedTargetId === EXECUTION_TARGET_POOL_ANY_WORKER}
                    disabled={disabled}
                    title="Dispatch to any ready remote worker or overflow to Local"
                    className={`rounded-lg border px-3 py-2 text-sm ${selectedTargetId === EXECUTION_TARGET_POOL_ANY_WORKER
                        ? 'border-[var(--accent-primary)] bg-[color-mix(in_srgb,var(--accent-primary)_12%,var(--bg-secondary))] text-[var(--text-primary)]'
                        : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)]'}`}
                >
                    Any Worker (Local + Remote)
                </button>
                {activeTargets.map((target) => {
                    const underCap = isUnderCapacity(target);
                    const gpuCount = targetGpuCount(target);
                    return (
                        <button
                            key={target.id}
                            type="button"
                            onClick={() => selectTarget(target.id)}
                            aria-pressed={selectedTargetId === target.id}
                            disabled={disabled || target.state !== 'ready'}
                            title={target.state !== 'ready'
                                ? target.last_error || target.setup?.message || 'Runtime not ready'
                                : underCap
                                    ? `Has ${gpuCount} GPU${gpuCount === 1 ? '' : 's'}; job requests ${effectiveRequiredGpus} GPUs`
                                    : undefined}
                            className={`rounded-lg border px-3 py-2 text-sm ${selectedTargetId === target.id
                                ? 'border-[var(--accent-primary)] bg-[color-mix(in_srgb,var(--accent-primary)_12%,var(--bg-secondary))] text-[var(--text-primary)]'
                                : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)]'}`}
                        >
                            {formatProviderLabel(inferExecutionTargetProvider(target))} · {target.name ?? target.provider_instance_id}
                            {target.state !== 'ready' && <span className="block text-xs">Runtime not ready: {target.last_error || target.setup?.message || 'Setup required'}</span>}
                            {underCap && (
                                <span className="block text-xs text-warning">
                                    {gpuCount} GPU{gpuCount === 1 ? '' : 's'} available · requires {effectiveRequiredGpus} GPUs
                                </span>
                            )}
                        </button>
                    );
                })}
            </div>

            {selectedTargetId && (() => {
                if (selectedPool) {
                    return (
                        <p className="mt-3 text-xs text-[var(--text-secondary)]">
                            {selectedPoolLabel} · {effectiveRequiredGpus > 1
                                ? (selectedTargetId === EXECUTION_TARGET_POOL_ANY_WORKER
                                    ? `${matchingReadyTargets.length} of ${readyTargets.length} remote ${readyTargets.length === 1 ? 'worker' : 'workers'} ready with ≥${effectiveRequiredGpus} GPUs + Local`
                                    : matchingReadyTargets.length === 0
                                        ? `0 of ${readyTargets.length} remote workers ready with ≥${effectiveRequiredGpus} GPUs · queued jobs wait until a worker connects (never falls back to Local)`
                                        : `${matchingReadyTargets.length} of ${readyTargets.length} remote ${readyTargets.length === 1 ? 'worker' : 'workers'} ready with ≥${effectiveRequiredGpus} GPUs · never falls back to Local`)
                                : (selectedTargetId === EXECUTION_TARGET_POOL_ANY_WORKER
                                    ? `${readyTargets.length} remote ${readyTargets.length === 1 ? 'worker' : 'workers'} ready + Local`
                                    : readyTargets.length === 0
                                        ? '0 remote workers ready · queued jobs wait until a worker connects (never falls back to Local)'
                                        : `${readyTargets.length} remote ${readyTargets.length === 1 ? 'worker' : 'workers'} ready · never falls back to Local`)}
                        </p>
                    );
                }
                const selected = readyTargets.find((target) => target.id === selectedTargetId);
                if (selected) {
                    const fullRemoteGpus = remoteGpuOptions(selected);
                    const selectedUnderCap = isUnderCapacity(selected);
                    const selectedGpuCount = targetGpuCount(selected);
                    return (
                        <div className="mt-3 space-y-1.5 text-xs text-[var(--text-secondary)]">
                            <div className="flex flex-wrap items-center gap-3">
                                <span>{String(selected.capabilities.gpu_count ?? '?')} × {String(selected.capabilities.gpu_name ?? 'GPU')}</span>
                                {effectiveRequiredGpus <= 1 && onPinnedGpuChange && fullRemoteGpus.length > 1 && (
                                    <label className="inline-flex items-center gap-1.5">
                                        <span>GPU</span>
                                        <select
                                            aria-label="Remote GPU pin"
                                            value={pinnedGpu ?? ''}
                                            disabled={disabled}
                                            onChange={(e) => onPinnedGpuChange(e.target.value === '' ? null : Number(e.target.value))}
                                            className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                                        >
                                            <option value="">Auto GPU</option>
                                            {fullRemoteGpus.map((idx) => (
                                                <option key={idx} value={idx}>GPU {idx}</option>
                                            ))}
                                        </select>
                                    </label>
                                )}
                            </div>
                            {selectedUnderCap && (
                                <p role="alert" className="text-xs text-warning">
                                    Selected worker has {selectedGpuCount} GPU{selectedGpuCount === 1 ? '' : 's'}, fewer than the requested {effectiveRequiredGpus} GPUs.
                                </p>
                            )}
                        </div>
                    );
                }
                if (targetsQuery.isLoading) {
                    return <p role="status" className="mt-3 text-xs text-[var(--text-secondary)]">Checking execution target {selectedTargetId}…</p>;
                }
                return (
                    <p role="alert" className="mt-3 text-xs text-[var(--text-error)]">Selected worker {selectedTargetId} is unavailable. Choose Local or a ready worker, or wait for inventory recovery.</p>
                );
            })()}
            {targetsQuery.error && (
                <p role="alert" className="mt-3 text-xs text-[var(--text-error)]">
                    Execution targets could not be refreshed. The selected placement is preserved; unavailable remote capacity cannot fall back to Local.
                </p>
            )}
            {workflowRequest !== undefined && (() => {
                const target = targets.find(item => item.id === selectedTargetId);
                return target && workflowRequest ? <WorkflowProvisionPanel target={target}
                    workflowRequest={'workflow_type' in workflowRequest
                        ? workflowRequest.workflow_type === 'molecular_dynamics'
                            ? { ...workflowRequest, request: { ...workflowRequest.request, intent: prepareExecutionPlacement({ ...workflowRequest.request.intent, execution_target_id: target.id }) } }
                            : { ...workflowRequest, request: prepareExecutionPlacement({ ...workflowRequest.request, execution_target_id: target.id }) }
                        : prepareJobSubmission({ ...workflowRequest, execution_target_id: target.id }, submissionOptions)}
                    onChanged={() => targetsQuery.refetch()} />
                    : <p className="mt-3 text-xs text-[var(--text-secondary)]">For current-request dependencies, select a worker and configure the workflow in its existing controls.</p>;
            })()}
            {preloadSelection && (() => {
                const target = targets.find(item => item.id === selectedTargetId);
                return target ? <CatalogProvisionPanel target={target} selection={preloadSelection} showStatus={!workflowRequest}
                    onChanged={() => targetsQuery.refetch()} /> : null;
            })()}
        </section>
    );
}
