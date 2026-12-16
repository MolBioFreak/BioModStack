import { useEffect, useMemo, useState } from 'react';
import { VastWorkerFleet } from '../../components/VastWorkerFleet';
import { ColabWorkerFleet } from '../../components/ColabWorkerFleet';
import { GcpWorkerFleet } from '../../components/GcpWorkerFleet';
import { SegmentedControl } from '../../components/telemetryCards';
import { useTelemetryChartRefresh } from '../../components/useTelemetryChartRefresh';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
    discoverHardware,
    fetchExecutionTargets,
    fetchSystemStatus,
    setFanControl,
    setPowerControlManual,
    toggleGpuDisabled,
} from '../../lib/api';
import { isRenderableTelemetryChartPoint } from '../../lib/telemetryChart';
import {
    isTelemetryHistoryFresh,
    loadPersistedTelemetryPreferences,
    parseTelemetryTimestampMs,
    persistTelemetryPreferences,
    resolveTelemetryBucketIntervalMs,
    resolveTelemetryDisplayIntervalMs,
    resolveTelemetryFreshnessObservedAtMs,
    resolveTelemetryGapBreakMs,
    resolveTelemetryNominalDomain,
    resolveTelemetryPlotDomain,
    resolveTelemetryStaleAfterMs,
    type PollPreset,
    type WindowPreset,
} from '../../components/infraTelemetryHistory';
import { useSystemStatus } from '../../lib/useSystemStatus';
import { usePowerControl, useFanControl, useSchedulerConfig } from '../../lib/useControlState';
import {
    DASHBOARD_SIZING,
    EMPTY_HISTORY_POINTS,
    POLL_PRESETS,
    SHARED_FAN_CONTROL_QUERY_KEY,
    SHARED_POWER_CONTROL_QUERY_KEY,
    SHARED_SCHEDULER_CONFIG_QUERY_KEY,
    SHARED_SYSTEM_QUERY_KEY,
    WINDOW_PRESETS,
    type ExecutionTargetsQuery,
    type InfraLiveTelemetryProps,
} from './infraTelemetryTypes';
import {
    buildChartSample,
    fetchTelemetryWindowHistory,
    slicePlaceholderTelemetryHistory,
} from './infraTelemetryHelpers';
import {
    CpuPanel,
    GpuPanel,
    HistoricalTelemetryFallback,
    RamPanel,
    TotalPowerBar,
} from './InfraMetricPanels';

export type { InfraLiveTelemetryProps } from './infraTelemetryTypes';

export function InfraLiveTelemetry(props: InfraLiveTelemetryProps = {}) {
    return props.executionTargetsQuery
        ? <InfraLiveTelemetryPanel {...props} executionTargetsQuery={props.executionTargetsQuery} />
        : <StandaloneInfraLiveTelemetry {...props} />;
}

function StandaloneInfraLiveTelemetry(props: InfraLiveTelemetryProps) {
    const executionTargetsQuery = useQuery({
        queryKey: ['execution-targets'],
        queryFn: fetchExecutionTargets,
        refetchInterval: 5_000,
        retry: false,
    });
    return <InfraLiveTelemetryPanel {...props} executionTargetsQuery={executionTargetsQuery} />;
}

function InfraLiveTelemetryPanel({
    executionTargetsQuery,
    showXAxisLabels = true,
    defaultPollIntervalMs = 1000,
    defaultWindowMinutes = 3,
    variant = 'infra',
    dashboardSize = 'standard',
    showWorkerFleet = true,
}: InfraLiveTelemetryProps & { executionTargetsQuery: ExecutionTargetsQuery }) {
    const compact = variant === 'dashboard';
    const dashboardSizing = DASHBOARD_SIZING[dashboardSize];
    const queryClient = useQueryClient();
    const [restoredState] = useState(() =>
        loadPersistedTelemetryPreferences(defaultPollIntervalMs, defaultWindowMinutes),
    );
    const [pollIntervalMs, setPollIntervalMs] = useState<PollPreset>(restoredState.pollIntervalMs);
    const [windowMinutes, setWindowMinutes] = useState<WindowPreset>(restoredState.windowMinutes);
    const usesRangeAwareDisplay = windowMinutes >= 10;
    const displayIntervalMs = resolveTelemetryDisplayIntervalMs(windowMinutes, pollIntervalMs);
    const bucketIntervalMs = resolveTelemetryBucketIntervalMs(windowMinutes, pollIntervalMs);
    const historyQueryKey = [
        'compact-telemetry-chart-history',
        windowMinutes,
        displayIntervalMs,
        bucketIntervalMs,
    ] as const;
    const historyQuery = useQuery({
        queryKey: historyQueryKey,
        queryFn: () =>
            fetchTelemetryWindowHistory(
                queryClient,
                historyQueryKey,
                windowMinutes,
                displayIntervalMs,
                bucketIntervalMs,
            ),
        placeholderData: (previousData) =>
            slicePlaceholderTelemetryHistory(previousData, windowMinutes, displayIntervalMs),
        refetchInterval: usesRangeAwareDisplay ? false : displayIntervalMs,
        refetchIntervalInBackground: false,
        refetchOnWindowFocus: false,
    });
    const chartRefreshLabel = useTelemetryChartRefresh(
        historyQuery, usesRangeAwareDisplay, displayIntervalMs, windowMinutes,
    );
    const liveStatusQuery = useSystemStatus(pollIntervalMs);
    const historyPoints = historyQuery.data?.points ?? EMPTY_HISTORY_POINTS;
    const samples = useMemo(() => historyPoints
        .filter(isRenderableTelemetryChartPoint)
        .map((point) => buildChartSample(point, 1000)), [historyPoints]);
    const latestPoint = historyPoints.at(-1);
    const payload = liveStatusQuery.data?.data;
    const latestTimestampMs = historyQuery.data?.next_cursor_ms ?? latestPoint?.timestamp_ms ?? null;
    const staleAfterMs = resolveTelemetryStaleAfterMs(pollIntervalMs);
    const collectionFreshnessObservedAtMs = resolveTelemetryFreshnessObservedAtMs(
        historyQuery.data?.generated_at_ms ?? historyQuery.dataUpdatedAt,
    );
    const domainObservedAtMs = resolveTelemetryFreshnessObservedAtMs(
        historyQuery.data?.generated_at_ms ?? historyQuery.dataUpdatedAt,
        liveStatusQuery.data?.data.timestamp
            ? parseTelemetryTimestampMs(liveStatusQuery.data.data.timestamp)
            : Number.NaN,
        historyQuery.isError ? historyQuery.errorUpdatedAt : Number.NaN,
        liveStatusQuery.isError ? liveStatusQuery.errorUpdatedAt : Number.NaN,
    );
    const historyIsFresh = isTelemetryHistoryFresh(
        latestTimestampMs ?? undefined,
        collectionFreshnessObservedAtMs,
        staleAfterMs,
    );
    const historyIsStale = Boolean(latestPoint) && !historyIsFresh;
    const nominalXDomain = resolveTelemetryNominalDomain(
        historyQuery.data?.start_ms,
        historyQuery.data?.end_ms,
        domainObservedAtMs,
        windowMinutes,
        displayIntervalMs,
        historyQuery.isError || historyIsStale,
    );
    const [nominalStartMs, nominalEndMs] = nominalXDomain;
    const visibleSamples = useMemo(() => samples.filter((sample) =>
        sample.timestampMs >= nominalStartMs && sample.timestampMs <= nominalEndMs),
    [samples, nominalStartMs, nominalEndMs]);
    const xDomain = resolveTelemetryPlotDomain(
        nominalXDomain,
        visibleSamples.at(-1)?.timestampMs,
        historyIsFresh && !historyQuery.isError,
        visibleSamples[0]?.timestampMs,
        bucketIntervalMs,
    );

    const { data: powerControlData } = usePowerControl();
    const { data: fanControlData } = useFanControl();
    const { data: schedulerConfigData } = useSchedulerConfig();

    const manualMutation = useMutation({
        mutationFn: ({ gpuIndex, limitWatts }: { gpuIndex: number; limitWatts: number }) =>
            setPowerControlManual(gpuIndex, limitWatts),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: SHARED_POWER_CONTROL_QUERY_KEY });
            queryClient.invalidateQueries({ queryKey: SHARED_SYSTEM_QUERY_KEY });
        },
    });

    const toggleDisableMutation = useMutation({
        mutationFn: (gpuId: number) => toggleGpuDisabled(gpuId),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: SHARED_SCHEDULER_CONFIG_QUERY_KEY });
        },
    });

    const fanMutation = useMutation({
        mutationFn: ({
            gpuIndex,
            mode,
            targetPercent,
        }: {
            gpuIndex: number;
            mode: 'auto' | 'manual';
            targetPercent?: number;
        }) => setFanControl(gpuIndex, mode, targetPercent),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: SHARED_FAN_CONTROL_QUERY_KEY });
        },
    });

    const discoverMutation = useMutation({
        mutationFn: async () => {
            const discovery = await discoverHardware();
            const system = await fetchSystemStatus();
            return { discovery, system };
        },
        onSuccess: ({ discovery, system }) => {
            queryClient.setQueryData(SHARED_SYSTEM_QUERY_KEY, system);
            queryClient.setQueryData(SHARED_POWER_CONTROL_QUERY_KEY, { data: discovery.data.power_control });
            queryClient.setQueryData(SHARED_FAN_CONTROL_QUERY_KEY, { data: discovery.data.fan_control });
            queryClient.invalidateQueries({ queryKey: SHARED_SYSTEM_QUERY_KEY });
            queryClient.invalidateQueries({ queryKey: SHARED_POWER_CONTROL_QUERY_KEY });
            queryClient.invalidateQueries({ queryKey: SHARED_FAN_CONTROL_QUERY_KEY });
        },
    });
    useEffect(() => {
        if (typeof window === 'undefined') return undefined;
        persistTelemetryPreferences(pollIntervalMs, windowMinutes);
        return undefined;
    }, [pollIntervalMs, windowMinutes]);

    const gapBreakMs = resolveTelemetryGapBreakMs(bucketIntervalMs, pollIntervalMs);
    const currentLimits = powerControlData?.data.limits ?? {};
    const currentFanControls = fanControlData?.data.gpus ?? {};
    const gpuOverrides = schedulerConfigData?.data?.overrides ?? {};

    return (
        <section className={variant === 'infra'
            ? 'mb-6 rounded-3xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-primary))]/96 p-5 shadow-2xl shadow-black/10'
            : dashboardSizing.outerSpacingClass
        }>
            <div className={variant === 'infra'
                ? 'mb-5 flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between'
                : `flex flex-col ${dashboardSizing.headerGapClass} lg:flex-row lg:items-center lg:justify-between`
            }>
                {variant === 'infra' ? (
                    <div>
                        <h2 className="text-3xl font-bold text-[var(--text-primary)]">Live BMS Telemetry</h2>
                        <p className="mt-2 max-w-4xl text-sm text-[var(--text-muted)]">
                            Live CPU, RAM, and per-GPU charts rendered directly from the BMS telemetry API with no external monitor in the loop.
                        </p>
                    </div>
                ) : null}

                <div className={`flex flex-wrap items-start justify-end ${dashboardSizing.controlsGapClass}`}>
                    <SegmentedControl
                        label={usesRangeAwareDisplay ? 'Base poll' : 'Poll'}
                        value={pollIntervalMs}
                        options={POLL_PRESETS}
                        onChange={setPollIntervalMs}
                        compact={compact}
                    />
                    <SegmentedControl
                        label="Window"
                        value={windowMinutes}
                        options={WINDOW_PRESETS}
                        onChange={setWindowMinutes}
                        compact={compact}
                    />
                    {usesRangeAwareDisplay ? (
                        <div title="Long-window charts fetch and repaint at a range-aware cadence while host telemetry collection remains live.">
                            <div className={`font-semibold uppercase text-[var(--text-muted)] ${compact ? 'mb-1 text-[9px]' : 'mb-2 text-xs'}`}>
                                Display
                            </div>
                            <div className={`rounded-xl border border-[var(--border-primary)] bg-[var(--bg-secondary)] font-semibold text-[var(--text-primary)] ${compact ? 'px-2.5 py-1.5 text-[10px]' : 'px-3 py-2 text-sm'}`}>
                                {displayIntervalMs / 1000}s
                                <span className="ml-2 tabular-nums" data-bms-telemetry-refresh="true">
                                    {chartRefreshLabel}
                                </span>
                            </div>
                        </div>
                    ) : null}
                    <div>
                        <div
                            className={`font-semibold uppercase text-[var(--text-muted)] ${compact ? 'mb-1 text-[9px]' : 'mb-2 text-xs'}`}
                            style={{ letterSpacing: '0.16em' }}
                        >
                            Discovery
                        </div>
                        <div className={`flex flex-wrap ${compact ? 'gap-1' : 'gap-2'}`}>
                            <button
                                type="button"
                                onClick={() => discoverMutation.mutate()}
                                disabled={discoverMutation.isPending}
                                className={`rounded-xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-primary))] font-medium text-[var(--text-secondary)] transition-colors hover:border-accent/40 hover:text-[var(--text-primary)] disabled:cursor-wait disabled:opacity-60 ${compact ? 'px-2.5 py-1.5 text-[10px]' : 'px-3 py-2 text-sm'}`}
                                title="Refresh GPU, fan, power, and CPU RAPL capability discovery from the live host"
                            >
                                {discoverMutation.isPending ? 'Discovering...' : 'Discover hardware'}
                            </button>
                        </div>
                    </div>
                </div>
            </div>

            {discoverMutation.isError && (
                <div className="mb-3 rounded-2xl border border-red-500/20 bg-red-500/10 p-3 text-sm text-red-200">
                    Hardware discovery failed: {discoverMutation.error instanceof Error ? discoverMutation.error.message : 'unknown error'}
                </div>
            )}
            {discoverMutation.isSuccess && (
                <div className="mb-3 rounded-2xl border border-emerald-500/25 bg-emerald-500/10 p-3 text-sm text-emerald-200" role="status">
                    Hardware discovery complete: {discoverMutation.data.discovery.data.message}
                </div>
            )}
            {showWorkerFleet && (
                <div className="mb-4 space-y-3">
                    <VastWorkerFleet executionTargetsQuery={executionTargetsQuery} compact={compact} />
                    <ColabWorkerFleet executionTargetsQuery={executionTargetsQuery} compact={compact} />
                    <GcpWorkerFleet executionTargetsQuery={executionTargetsQuery} compact={compact} />
                </div>
            )}

            {!payload && liveStatusQuery.isPending && historyPoints.length === 0 && (
                <div className="rounded-2xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] p-5 text-sm text-[var(--text-secondary)]">
                    Loading live telemetry...
                </div>
            )}

            {historyQuery.isError && (
                <div className="rounded-2xl border border-red-500/20 bg-red-500/10 p-5 text-sm text-red-200">
                    Failed to fetch live telemetry from the BMS API. Persisted chart data may be stale.
                </div>
            )}

            {!historyQuery.isPending && !historyQuery.isError && !payload && historyPoints.length === 0 && (
                <div className="rounded-2xl border border-amber-500/20 bg-amber-500/10 p-5 text-sm text-amber-100">
                    No telemetry samples are available for this window.
                </div>
            )}

            {liveStatusQuery.isError && historyPoints.length > 0 && (
                <div className="mb-3 rounded-2xl border border-amber-500/20 bg-amber-500/10 p-3 text-sm text-amber-100">
                    Live status unavailable. Historical charts remain available.
                </div>
            )}

            {!payload && historyPoints.length > 0 && (
                <HistoricalTelemetryFallback
                    samples={visibleSamples}
                    showXAxisLabels={showXAxisLabels}
                    compact={compact && dashboardSizing.compactFrame}
                    gapBreakMs={gapBreakMs}
                    xDomain={xDomain}
                />
            )}

            {historyIsStale && (
                <div className="mb-3 rounded-2xl border border-amber-500/20 bg-amber-500/10 p-3 text-sm text-amber-100">
                    Telemetry collection is stale. The charts show the last persisted samples and preserve the collection gap.
                </div>
            )}

            {payload && (
                <div className={compact ? dashboardSizing.outerSpacingClass : 'space-y-6'}>
                    {compact && (
                        <TotalPowerBar
                            payload={payload}
                            currentLimits={currentLimits}
                            samples={visibleSamples}
                            compact={compact}
                        />
                    )}
                    <div className={`grid xl:grid-cols-2 ${compact ? dashboardSizing.layoutGapClass : 'gap-6'}`}>
                        <CpuPanel
                            current={payload.cpu}
                            samples={visibleSamples}
                            showXAxisLabels={showXAxisLabels}
                            compact={compact && dashboardSizing.compactFrame}
                            panelHeight={compact ? dashboardSizing.cpuPanelHeight : undefined}
                            plotHeight={compact ? dashboardSizing.cpuPlotHeight : undefined}
                            gapBreakMs={gapBreakMs}
                            xDomain={xDomain}
                        />
                        <RamPanel
                            current={payload.ram}
                            samples={visibleSamples}
                            showXAxisLabels={showXAxisLabels}
                            compact={compact && dashboardSizing.compactFrame}
                            panelHeight={compact ? dashboardSizing.ramPanelHeight : undefined}
                            plotHeight={compact ? dashboardSizing.ramPlotHeight : undefined}
                            gapBreakMs={gapBreakMs}
                            xDomain={xDomain}
                        />
                    </div>

                    <div className={`grid xl:grid-cols-2 ${compact ? dashboardSizing.layoutGapClass : 'gap-6'}`}>
                        {payload.gpus.length === 0 && (
                            <div role={payload.gpu_error || liveStatusQuery.isError ? 'alert' : 'status'}
                                className="col-span-full text-sm text-[var(--text-secondary)]">
                                {liveStatusQuery.isError ? 'GPU status unavailable' : payload.gpu_error
                                    ? `GPU telemetry unavailable: ${payload.gpu_error}` : 'No NVIDIA GPU installed'}
                            </div>
                        )}
                        {payload.gpus.map((gpu) => (
                            <GpuPanel
                                key={gpu.index}
                                gpu={gpu}
                                samples={visibleSamples}
                                showXAxisLabels={showXAxisLabels}
                                compact={compact && dashboardSizing.compactFrame}
                                panelHeight={compact ? dashboardSizing.gpuPanelHeight : undefined}
                                plotHeight={compact ? dashboardSizing.gpuPlotHeight : undefined}
                                gapBreakMs={gapBreakMs}
                                xDomain={xDomain}
                                powerControls={compact ? {
                                    gpu,
                                    currentLimit: currentLimits[gpu.index] ?? gpu.power_limit_w,
                                    disabled: gpuOverrides[String(gpu.index)]?.disabled ?? false,
                                    isPending: manualMutation.isPending || toggleDisableMutation.isPending || fanMutation.isPending,
                                    fan: currentFanControls[String(gpu.index)] ?? null,
                                    onSetLimit: (watts) => manualMutation.mutate({ gpuIndex: gpu.index, limitWatts: watts }),
                                    onSetFanMode: (mode, targetPercent) => fanMutation.mutate({ gpuIndex: gpu.index, mode, targetPercent }),
                                    onSetFanTarget: (targetPercent) => fanMutation.mutate({ gpuIndex: gpu.index, mode: 'manual', targetPercent }),
                                    onToggleDisable: () => toggleDisableMutation.mutate(gpu.index),
                                } : undefined}
                            />
                        ))}
                    </div>
                </div>
            )}
        </section>
    );
}

export default InfraLiveTelemetry;
