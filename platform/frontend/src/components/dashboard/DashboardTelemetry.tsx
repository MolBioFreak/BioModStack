import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';

import { fetchExecutionTargets, formatProviderLabel, inferExecutionTargetProvider, type Job } from '../../lib/api';
import { RemotePreloadPanel } from './RemotePreloadPanel';
import { InfraLiveTelemetry } from '../InfraLiveTelemetry';
import { RemoteGpuTelemetry } from '../RemoteGpuTelemetry';
import { VastWorkerFleet } from '../VastWorkerFleet';
import { ColabWorkerFleet } from '../ColabWorkerFleet';
import { GcpWorkerFleet } from '../GcpWorkerFleet';

const DASHBOARD_TELEMETRY_COMPACT_KEY = 'bms_dashboard_telemetry_compact_v1';
const ALL_REMOTE_TARGETS = '__all__';
type TelemetryPanelSize = 'micro' | 'compact' | 'standard' | 'large' | 'xlarge';
type TelemetryScope = 'local' | 'remote' | 'combined';
const TELEMETRY_SIZE_OPTIONS: ReadonlyArray<{ value: TelemetryPanelSize; label: string; title: string }> = [
    { value: 'micro', label: 'XS', title: 'Very compact telemetry' },
    { value: 'compact', label: 'S', title: 'Compact telemetry' },
    { value: 'standard', label: 'M', title: 'Standard telemetry' },
    { value: 'large', label: 'L', title: 'Large telemetry' },
    { value: 'xlarge', label: 'XL', title: 'Maximum telemetry size' },
];

const readTelemetrySizePreference = (): TelemetryPanelSize => {
    try {
        const stored = localStorage.getItem(DASHBOARD_TELEMETRY_COMPACT_KEY);
        if (stored === 'true') return 'compact';
        if (stored === 'false' || stored == null) return 'standard';
        if (TELEMETRY_SIZE_OPTIONS.some((option) => option.value === stored)) {
            return stored as TelemetryPanelSize;
        }
    } catch {
        // Fall back to the default below.
    }
    return 'standard';
};

export function DashboardTelemetry({ jobs = [] }: { jobs?: Pick<Job, 'id' | 'model_id' | 'name'>[] }) {
    const [telemetrySize, setTelemetrySize] = useState<TelemetryPanelSize>('standard');
    const [scope, setScope] = useState<TelemetryScope>('local');
    const targetsQuery = useQuery({
        queryKey: ['execution-targets'],
        queryFn: fetchExecutionTargets,
        refetchInterval: 5_000,
        retry: false,
    });
    const [selectedTargetId, setSelectedTargetId] = useState<string>('');
    const [otherProvidersOpen, setOtherProvidersOpen] = useState(false);
    const registeredTargets = targetsQuery.isError ? [] : (targetsQuery.data?.data ?? []);
    const vastWorkerCount = registeredTargets.filter((target) => inferExecutionTargetProvider(target) === 'vast').length;
    const gcpWorkerCount = registeredTargets.filter((target) => inferExecutionTargetProvider(target) === 'gcp').length;
    // Idle providers fold to one line; any registered Vast or GCP worker keeps them open.
    const otherProvidersInUse = vastWorkerCount + gcpWorkerCount > 0;
    const showOtherProviders = otherProvidersOpen || otherProvidersInUse;
    const activeTargets = targetsQuery.isError ? []
        : (targetsQuery.data?.data ?? []).filter((target) => target.active);
    const hasActiveTargets = activeTargets.length > 0;
    const explicitlySelectedSingle = Boolean(selectedTargetId && selectedTargetId !== ALL_REMOTE_TARGETS);
    const selectedTarget = explicitlySelectedSingle
        ? activeTargets.find((target) => target.id === selectedTargetId)
        : undefined;
    // When multiple remote workers are active, show analytics for all of them by default
    // unless the operator explicitly narrows the view to a single worker. If an explicitly
    // chosen single worker disappears, clear the remote view rather than silently switching.
    // This selection only affects telemetry display, never scientific execution placement.
    const showingAllRemoteTargets = activeTargets.length > 1 && !explicitlySelectedSingle;
    const visibleRemoteTargets = showingAllRemoteTargets
        ? activeTargets
        : (explicitlySelectedSingle
            ? (selectedTarget ? [selectedTarget] : [])
            : activeTargets.slice(0, 1));
    const hasVisibleRemoteTargets = visibleRemoteTargets.length > 0;
    const activeRemoteTarget = visibleRemoteTargets.length === 1 ? visibleRemoteTargets[0] : undefined;
    const formatTargetLabel = (target: (typeof activeTargets)[number]) => (
        target.name?.trim() || `Instance ${target.provider_instance_id}`
    );
    const remoteTabLabel = (() => {
        if (showingAllRemoteTargets) {
            const providers = new Set(
                activeTargets.map((target) => formatProviderLabel(inferExecutionTargetProvider(target))),
            );
            const prefix = providers.size === 1 ? [...providers][0] : 'Remote';
            return `${prefix} (${activeTargets.length} workers)`;
        }
        if (activeRemoteTarget) {
            return `${formatProviderLabel(inferExecutionTargetProvider(activeRemoteTarget))} · ${formatTargetLabel(activeRemoteTarget)}`;
        }
        return 'Active Remote';
    })();
    const workerSelectValue = showingAllRemoteTargets
        ? ALL_REMOTE_TARGETS
        : (activeRemoteTarget?.id ?? '');

    useEffect(() => {
        setTelemetrySize(readTelemetrySizePreference());
    }, []);

    useEffect(() => {
        if (!hasVisibleRemoteTargets && scope !== 'local') setScope('local');
    }, [hasVisibleRemoteTargets, scope]);

    const setTelemetrySizePreference = (nextSize: TelemetryPanelSize) => {
        setTelemetrySize(nextSize);
        try {
            localStorage.setItem(DASHBOARD_TELEMETRY_COMPACT_KEY, nextSize);
        } catch {
            // Ignore localStorage write failures and keep in-memory state.
        }
    };

    const localTelemetry = (
        <InfraLiveTelemetry
            executionTargetsQuery={targetsQuery}
            showXAxisLabels={false}
            defaultPollIntervalMs={1000}
            defaultWindowMinutes={3}
            variant="dashboard"
            dashboardSize={telemetrySize}
            showWorkerFleet={false}
        />
    );

    return (
        <section className="mb-6 rounded-3xl border border-[var(--border-primary)] bg-[var(--bg-secondary)]/78 p-4 shadow-2xl shadow-black/10">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
                <div
                    className="inline-flex flex-wrap items-center gap-1 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-1"
                    role="tablist"
                    aria-label="Telemetry source"
                >
                    <button
                        type="button"
                        role="tab"
                        aria-selected={scope === 'local'}
                        onClick={() => setScope('local')}
                        className={`rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors ${scope === 'local'
                            ? 'border-[var(--accent-primary)] text-[var(--text-primary)]'
                            : 'border-transparent text-[var(--text-secondary)] hover:bg-[var(--card-hover)]'}`}
                    >
                        Local
                    </button>
                    {hasVisibleRemoteTargets && (
                        <button
                            type="button"
                            role="tab"
                            aria-selected={scope === 'remote'}
                            onClick={() => setScope('remote')}
                            className={`rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors ${scope === 'remote'
                                ? 'border-[var(--success)] text-[var(--text-primary)]'
                                : 'border-transparent text-[var(--text-secondary)] hover:bg-[var(--card-hover)]'}`}
                        >
                            {remoteTabLabel}
                        </button>
                    )}
                    {hasVisibleRemoteTargets && (
                        <button
                            type="button"
                            role="tab"
                            aria-selected={scope === 'combined'}
                            onClick={() => setScope('combined')}
                            className={`rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors ${scope === 'combined'
                                ? 'border-[var(--accent-secondary)] text-[var(--text-primary)]'
                                : 'border-transparent text-[var(--text-secondary)] hover:bg-[var(--card-hover)]'}`}
                        >
                            Combined
                        </button>
                    )}
                </div>

                {hasActiveTargets && (
                    <label className="text-xs text-[var(--text-secondary)]">
                        Telemetry worker
                        <select aria-label="Telemetry worker" value={workerSelectValue}
                            onChange={(event) => setSelectedTargetId(event.target.value)}
                            className="ml-2 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] p-2">
                            {workerSelectValue === '' && (
                                <option value="" disabled>Select a worker</option>
                            )}
                            {activeTargets.length > 1 && (
                                <option value={ALL_REMOTE_TARGETS}>
                                    All active workers ({activeTargets.length})
                                </option>
                            )}
                            {activeTargets.map((target) => <option key={target.id} value={target.id}>
                                {formatTargetLabel(target)} · {target.id}
                            </option>)}
                        </select>
                    </label>
                )}
                <div className="flex items-center gap-2">
                    <span className="text-[11px] uppercase tracking-[0.16em] text-[var(--text-muted)]">
                        Panel Size
                    </span>
                    <div className="inline-flex flex-wrap items-center gap-1 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-1">
                        {TELEMETRY_SIZE_OPTIONS.map((option) => {
                            const active = telemetrySize === option.value;
                            return (
                                <button
                                    key={option.value}
                                    type="button"
                                    onClick={() => setTelemetrySizePreference(option.value)}
                                    className={`min-w-9 rounded-lg border px-2.5 py-1.5 text-[11px] font-semibold transition-colors ${
                                        active
                                            ? 'border-[var(--accent-primary)] text-[var(--text-primary)]'
                                            : 'border-[var(--border-primary)] bg-[var(--bg-tertiary)] text-[var(--text-secondary)] hover:bg-[var(--card-hover)]'
                                    }`}
                                    style={active ? {
                                        backgroundColor: 'color-mix(in srgb, var(--accent-primary) 18%, var(--bg-tertiary))',
                                    } : undefined}
                                    title={option.title}
                                >
                                    {option.label}
                                </button>
                            );
                        })}
                    </div>
                </div>
            </div>

            <div className="mb-3 space-y-3">
                <ColabWorkerFleet executionTargetsQuery={targetsQuery} compact />
                {!otherProvidersInUse && (
                    <button
                        type="button"
                        aria-expanded={showOtherProviders}
                        onClick={() => setOtherProvidersOpen((open) => !open)}
                        className="flex flex-wrap items-center gap-2 text-left text-xs text-[var(--text-muted)] hover:text-[var(--text-secondary)]"
                    >
                        <span aria-hidden="true">{showOtherProviders ? '▾' : '▸'}</span>
                        <span className="text-[11px] font-semibold uppercase tracking-[0.16em]">Other providers</span>
                        <span>Vast: {vastWorkerCount} workers</span>
                        <span aria-hidden="true">·</span>
                        <span>GCP: {gcpWorkerCount} VMs</span>
                    </button>
                )}
                {showOtherProviders && <VastWorkerFleet executionTargetsQuery={targetsQuery} compact />}
                {showOtherProviders && <GcpWorkerFleet executionTargetsQuery={targetsQuery} compact />}
            </div>
            {activeRemoteTarget && (scope === 'remote' || scope === 'combined') && (
                <RemotePreloadPanel key={activeRemoteTarget.id} target={activeRemoteTarget} jobs={jobs} onChanged={() => targetsQuery.refetch()} />
            )}
            {scope === 'local' && localTelemetry}
            {scope === 'remote' && visibleRemoteTargets.length === 1 && (
                <RemoteGpuTelemetry
                    key={`telemetry:${visibleRemoteTargets[0].id}`}
                    executionTargetId={visibleRemoteTargets[0].id}
                    dashboardSize={telemetrySize}
                />
            )}
            {scope === 'remote' && visibleRemoteTargets.length > 1 && (
                <div className="space-y-5" data-bms-telemetry-remote-fleet="true">
                    {visibleRemoteTargets.map((target, index) => (
                        <section
                            key={target.id}
                            data-bms-telemetry-worker={target.id}
                            className={`space-y-3 ${index > 0 ? 'border-t border-[var(--border-primary)] pt-5' : ''}`}
                        >
                            <h2 className="text-xs font-semibold uppercase tracking-[0.16em] text-[var(--text-muted)]">
                                {formatProviderLabel(inferExecutionTargetProvider(target))} · {formatTargetLabel(target)}
                            </h2>
                            <RemotePreloadPanel key={target.id} target={target} jobs={jobs} onChanged={() => targetsQuery.refetch()} />
                            <RemoteGpuTelemetry key={`telemetry:${target.id}`} executionTargetId={target.id} dashboardSize={telemetrySize} />
                        </section>
                    ))}
                </div>
            )}
            {scope === 'combined' && visibleRemoteTargets.length > 0 && (
                <div className="space-y-5" data-bms-telemetry-combined="true">
                    <section className="space-y-3">
                        <h2 className="text-xs font-semibold uppercase tracking-[0.16em] text-[var(--text-muted)]">
                            Local workstation
                        </h2>
                        {localTelemetry}
                    </section>
                    {visibleRemoteTargets.map((target) => (
                        <section
                            key={target.id}
                            data-bms-telemetry-worker={target.id}
                            className="space-y-3 border-t border-[var(--border-primary)] pt-5"
                        >
                            <h2 className="text-xs font-semibold uppercase tracking-[0.16em] text-[var(--text-muted)]">
                                {formatProviderLabel(inferExecutionTargetProvider(target))} · {formatTargetLabel(target)}
                            </h2>
                            {visibleRemoteTargets.length > 1 && (
                                <RemotePreloadPanel key={target.id} target={target} jobs={jobs} onChanged={() => targetsQuery.refetch()} />
                            )}
                            <RemoteGpuTelemetry key={`telemetry:${target.id}`} executionTargetId={target.id} dashboardSize={telemetrySize} />
                        </section>
                    ))}
                </div>
            )}
        </section>
    );
}

export default DashboardTelemetry;
