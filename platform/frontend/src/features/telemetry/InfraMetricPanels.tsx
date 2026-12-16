import { TimeSeriesPlot } from '../../components/telemetryMetricPlot';
import { PanelFrame, legendName, METRIC_COLORS, PLOT_TICK } from '../../components/telemetryCards';
import type { GPUStatus, SystemStatus } from '../../lib/api';
import { resolveCpuPowerScaleWatts } from '../../components/infraTelemetryScaling';
import type { LiveSample } from '../../components/infraTelemetryHistory';
import { buildGapAwareTraceData, toPercent } from './infraTelemetryHelpers';
import { GpuInlinePowerControl, GpuProcessList, type GpuInlinePowerControlProps } from './GpuInlinePowerControl';

export function TotalPowerBar({
    payload,
    currentLimits,
    samples = [],
    compact = false,
}: {
    payload: SystemStatus;
    currentLimits: Record<number, number>;
    /** Chart-window samples: the CPU share of the cap follows the window, not one poll. */
    samples?: LiveSample[];
    compact?: boolean;
}) {
    const gpuDraw = payload.gpus.reduce((sum, gpu) => sum + gpu.power_draw_w, 0);
    const cpuDraw = payload.cpu.power_watts ?? 0;
    const totalDraw = gpuDraw + cpuDraw;
    const totalGpuPowerCap = payload.gpus.reduce(
        (sum, gpu) => sum + (currentLimits[gpu.index] ?? gpu.power_limit_w),
        0,
    );
    const cpuCap = resolveCpuPowerScaleWatts(payload.cpu, samples) ?? 0;
    const totalCap = totalGpuPowerCap + cpuCap;
    const fillPercent = Math.max(0, Math.min(100, toPercent(totalDraw, totalCap)));
    const cpuPowerLabel = payload.cpu.power_watts != null
        ? ` of ${totalGpuPowerCap.toFixed(0)}W + CPU ${cpuDraw.toFixed(0)}W of ${cpuCap.toFixed(0)}W`
        : ' + CPU unavailable';
    const capLabel = payload.cpu.power_watts != null
        ? `${totalCap.toFixed(0)}W cap`
        : `GPU cap ${totalGpuPowerCap.toFixed(0)}W`;

    return (
        <section className={`rounded-2xl border border-[var(--border-primary)] bg-[var(--surface-card,var(--bg-secondary))] shadow-[var(--shadow-card)] ${compact ? 'p-3' : 'p-4'}`}>
            <div className="mb-2 flex items-center justify-between gap-3">
                <div>
                    <h2 className={`font-semibold text-[var(--text-primary)] ${compact ? 'text-sm' : 'text-base'}`}>Total Power Draw</h2>
                    <p className={`text-[var(--text-muted)] ${compact ? 'text-[11px]' : 'text-sm'}`}>
                        GPU {gpuDraw.toFixed(0)}W{cpuPowerLabel} · {capLabel}
                    </p>
                </div>
                <div className="text-right">
                    <div className={`font-semibold text-[var(--text-primary)] ${compact ? 'text-base' : 'text-lg'}`}>
                        {totalDraw.toFixed(0)}W
                    </div>
                    <div className={`text-[var(--text-muted)] ${compact ? 'text-[11px]' : 'text-xs'}`}>
                        {fillPercent.toFixed(0)}%
                    </div>
                </div>
            </div>
            <div className={`overflow-hidden rounded-full border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-primary))] ${compact ? 'h-2.5' : 'h-3'}`}>
                <div
                    className="h-full rounded-full transition-all duration-300"
                    style={{
                        width: `${fillPercent}%`,
                        background: `linear-gradient(90deg, ${METRIC_COLORS.utilization} 0%, ${METRIC_COLORS.power} 72%, #ef4444 100%)`,
                    }}
                />
            </div>
        </section>
    );
}

export function CpuPanel({
    current,
    samples,
    showXAxisLabels,
    compact = false,
    panelHeight,
    plotHeight,
    gapBreakMs,
    xDomain,
}: {
    current: SystemStatus['cpu'];
    samples: LiveSample[];
    showXAxisLabels: boolean;
    compact?: boolean;
    panelHeight?: number;
    plotHeight?: number;
    gapBreakMs: number;
    xDomain: [number, number];
}) {
    const cpuPowerSubtitle = current.power_telemetry && !current.power_telemetry.available
        ? `CPU power n/a: ${current.power_telemetry.message}` : undefined;
    const cpuUtilTrace = buildGapAwareTraceData(samples, gapBreakMs, (sample) => sample.cpuUtil);
    const cpuFreqTrace = buildGapAwareTraceData(
        samples,
        gapBreakMs,
        (sample) => sample.cpuFreqMhz / 1000,
    );
    const cpuPowerTrace = buildGapAwareTraceData(
        samples,
        gapBreakMs,
        (sample) => sample.cpuPower,
    );
    const cpuTempTrace = buildGapAwareTraceData(
        samples,
        gapBreakMs,
        (sample) => sample.cpuTemp ?? null,
    );

    return (
        <PanelFrame title={current.name} subtitle={cpuPowerSubtitle} compact={compact}>
            <div style={{ minHeight: panelHeight ?? (compact ? 270 : 288) }}>
                <TimeSeriesPlot
                    height={plotHeight ?? (compact ? 270 : 288)}
                    samples={samples}
                    yAxis={{ title: 'Metrics', color: PLOT_TICK, range: [0, 100], suffix: '%' }}
                    xDomain={xDomain}
                    series={[
                        {
                            x: cpuUtilTrace.x,
                            y: cpuUtilTrace.y,
                            axis: { title: 'CPU utilization', color: PLOT_TICK, suffix: ' %', range: [0, 100] },
                            name: legendName('Util', `${current.utilization.toFixed(1)}%`),
                            line: { color: METRIC_COLORS.utilization, width: 1.55 },
                        },
                        {
                            x: cpuFreqTrace.x,
                            y: cpuFreqTrace.y,
                            axis: { title: 'Frequency', color: PLOT_TICK, suffix: ' GHz' },
                            name: legendName('Freq', `${(current.frequency_current_mhz / 1000).toFixed(2)} GHz`),
                            line: { color: METRIC_COLORS.memory, width: 1.4 },
                        },
                        {
                            x: cpuPowerTrace.x,
                            y: cpuPowerTrace.y,
                            axis: { title: 'Package power', color: PLOT_TICK, suffix: ' W' },
                            name: legendName('Power', current.power_watts != null ? `${current.power_watts.toFixed(0)}W` : 'n/a'),
                            line: { color: METRIC_COLORS.power, width: 1.4 },
                        },
                        {
                            x: cpuTempTrace.x,
                            y: cpuTempTrace.y,
                            axis: { title: 'Temperature', color: PLOT_TICK, suffix: ' °C' },
                            name: legendName('Temp', current.temperature != null ? `${current.temperature.toFixed(1)}C` : 'n/a'),
                            line: { color: METRIC_COLORS.temperature, width: 1.4 },
                        },
                    ]}
                    showXAxisLabels={showXAxisLabels}
                />
            </div>
        </PanelFrame>
    );
}

export function RamPanel({
    current,
    samples,
    showXAxisLabels,
    compact = false,
    panelHeight,
    plotHeight,
    gapBreakMs,
    xDomain,
}: {
    current: SystemStatus['ram'];
    samples: LiveSample[];
    showXAxisLabels: boolean;
    compact?: boolean;
    panelHeight?: number;
    plotHeight?: number;
    gapBreakMs: number;
    xDomain: [number, number];
}) {
    const ramUsedTrace = buildGapAwareTraceData(samples, gapBreakMs, (sample) => sample.ramUsed);
    const ramFreeTrace = buildGapAwareTraceData(samples, gapBreakMs, (sample) => sample.ramFree);
    const ramUtilTrace = buildGapAwareTraceData(samples, gapBreakMs, (sample) => sample.ramUtil);
    const ramSwapTrace = buildGapAwareTraceData(samples, gapBreakMs, (sample) => sample.ramSwap);

    return (
        <PanelFrame title="System Memory" compact={compact}>
            <div style={{ minHeight: panelHeight ?? (compact ? 270 : 288) }}>
                <TimeSeriesPlot
                    height={plotHeight ?? (compact ? 270 : 288)}
                    samples={samples}
                    yAxis={{ title: 'Metrics', color: PLOT_TICK, range: [0, 100], suffix: '%' }}
                    xDomain={xDomain}
                    series={[
                        {
                            x: ramUsedTrace.x,
                            y: ramUsedTrace.y,
                            axis: { title: 'Used memory', color: PLOT_TICK, suffix: ' GB' },
                            name: legendName('Used', `${current.used_gb.toFixed(1)} GB`),
                            line: { color: METRIC_COLORS.memory, width: 1.55 },
                        },
                        {
                            x: ramFreeTrace.x,
                            y: ramFreeTrace.y,
                            axis: { title: 'Available memory', color: PLOT_TICK, suffix: ' GB' },
                            name: legendName('Free', `${current.available_gb.toFixed(1)} GB`),
                            line: { color: METRIC_COLORS.utilization, width: 1.4 },
                        },
                        {
                            x: ramUtilTrace.x,
                            y: ramUtilTrace.y,
                            axis: { title: 'RAM utilization', color: PLOT_TICK, suffix: ' %', range: [0, 100] },
                            name: legendName('Util', `${current.utilization.toFixed(1)}%`),
                            line: { color: METRIC_COLORS.power, width: 1.4 },
                        },
                        {
                            x: ramSwapTrace.x,
                            y: ramSwapTrace.y,
                            axis: { title: 'Swap utilization', color: PLOT_TICK, suffix: ' %', range: [0, 100] },
                            name: legendName('Swap', `${current.swap_percent.toFixed(1)}%`),
                            line: { color: METRIC_COLORS.secondary, width: 1.4 },
                        },
                    ]}
                    showXAxisLabels={showXAxisLabels}
                />
            </div>
        </PanelFrame>
    );
}

export function GpuPanel({
    gpu,
    samples,
    showXAxisLabels,
    compact = false,
    panelHeight,
    plotHeight,
    powerControls,
    gapBreakMs,
    xDomain,
}: {
    gpu: GPUStatus;
    samples: LiveSample[];
    showXAxisLabels: boolean;
    compact?: boolean;
    panelHeight?: number;
    plotHeight?: number;
    powerControls?: GpuInlinePowerControlProps;
    gapBreakMs: number;
    xDomain: [number, number];
}) {
    const totalGb = gpu.memory_total_mb / 1024;
    // Hardware ceilings, so a 3 GB load on a 16 GB card does not fill the strip.
    const powerCeiling = powerControls?.currentLimit ?? gpu.power_limit_w;
    const currentVramGb = (gpu.memory_used_mb + gpu.reserved_memory_mb) / 1024;
    const gpuUtilTrace = buildGapAwareTraceData(samples, gapBreakMs, (sample) => sample.gpu[gpu.index]?.util ?? null);
    const gpuVramTrace = buildGapAwareTraceData(samples, gapBreakMs, (sample) => sample.gpu[gpu.index]?.vram ?? null);
    const gpuPowerTrace = buildGapAwareTraceData(samples, gapBreakMs, (sample) => sample.gpu[gpu.index]?.power ?? null);
    const gpuTempTrace = buildGapAwareTraceData(samples, gapBreakMs, (sample) => sample.gpu[gpu.index]?.temp ?? null);

    return (
        <PanelFrame title={gpu.name} compact={compact}>
            {powerControls ? <GpuInlinePowerControl {...powerControls} compact={compact} /> : null}
            {!compact ? <GpuProcessList gpu={gpu} compact={compact} /> : null}
            {compact && !powerControls ? <GpuProcessList gpu={gpu} compact /> : null}

            <div style={{ minHeight: panelHeight ?? (compact ? 240 : 256) }}>
                <TimeSeriesPlot
                    height={plotHeight ?? (compact ? 240 : 256)}
                    samples={samples}
                    yAxis={{ title: 'Metrics', color: PLOT_TICK, range: [0, 100], suffix: '%' }}
                    xDomain={xDomain}
                    series={[
                        {
                            x: gpuUtilTrace.x,
                            y: gpuUtilTrace.y,
                            axis: { title: 'GPU utilization', color: PLOT_TICK, suffix: ' %', range: [0, 100] },
                            name: legendName('Util', `${gpu.utilization.toFixed(0)}%`),
                            line: { color: METRIC_COLORS.utilization, width: 1.55 },
                        },
                        {
                            x: gpuVramTrace.x,
                            y: gpuVramTrace.y,
                            axis: { title: 'VRAM used + reserved', color: PLOT_TICK, suffix: ' GB', decimals: 1, ...(totalGb > 0 ? { range: [0, totalGb] as [number, number] } : {}) },
                            name: legendName('VRAM', `${currentVramGb.toFixed(1)} / ${totalGb.toFixed(1)} GB`),
                            line: { color: METRIC_COLORS.memory, width: 1.4 },
                        },
                        {
                            x: gpuPowerTrace.x,
                            y: gpuPowerTrace.y,
                            axis: { title: 'Power draw', color: PLOT_TICK, suffix: ' W', decimals: 0, ...(powerCeiling > 0 ? { range: [0, powerCeiling] as [number, number] } : {}) },
                            name: legendName('Power', `${gpu.power_draw_w.toFixed(1)}W`),
                            line: { color: METRIC_COLORS.power, width: 1.4 },
                        },
                        {
                            x: gpuTempTrace.x,
                            y: gpuTempTrace.y,
                            axis: { title: 'Temperature', color: PLOT_TICK, suffix: ' °C', decimals: 0, range: [0, 100] },
                            name: legendName('Temp', `${gpu.temperature.toFixed(0)}C`),
                            line: { color: METRIC_COLORS.temperature, width: 1.4 },
                        },
                    ]}
                    showXAxisLabels={showXAxisLabels}
                />
            </div>
        </PanelFrame>
    );
}

export function HistoricalTelemetryFallback({
    samples,
    showXAxisLabels,
    compact,
    gapBreakMs,
    xDomain,
}: {
    samples: LiveSample[];
    showXAxisLabels: boolean;
    compact: boolean;
    gapBreakMs: number;
    xDomain: [number, number];
}) {
    const cpuTrace = buildGapAwareTraceData(samples, gapBreakMs, (sample) => sample.cpuUtil);
    const ramTrace = buildGapAwareTraceData(samples, gapBreakMs, (sample) => sample.ramUtil);
    const gpuIndexes = [...new Set(
        samples.flatMap((sample) => Object.keys(sample.gpu).map(Number)),
    )].sort((left, right) => left - right);
    const gpuColors = [METRIC_COLORS.utilization, METRIC_COLORS.memory, METRIC_COLORS.power, METRIC_COLORS.secondary, METRIC_COLORS.temperature, '#a78bfa'];

    return (
        <div className={compact ? 'space-y-2' : 'space-y-6'}>
            <PanelFrame title="Historical CPU and RAM Utilization" compact={compact}>
                <TimeSeriesPlot
                    height={compact ? 168 : 256}
                    samples={samples}
                    yAxis={{ title: 'Utilization', color: PLOT_TICK, range: [0, 100], suffix: '%' }}
                    xDomain={xDomain}
                    series={[
                        {
                            x: cpuTrace.x,
                            y: cpuTrace.y,
                            name: 'CPU',
                            line: { color: METRIC_COLORS.utilization, width: 1.55 },
                        },
                        {
                            x: ramTrace.x,
                            y: ramTrace.y,
                            name: 'RAM',
                            line: { color: METRIC_COLORS.memory, width: 1.4 },
                        },
                    ]}
                    showXAxisLabels={showXAxisLabels}
                />
            </PanelFrame>

            {gpuIndexes.length > 0 ? (
                <PanelFrame title="Historical GPU Utilization" compact={compact}>
                    <TimeSeriesPlot
                        height={compact ? 168 : 256}
                        samples={samples}
                        yAxis={{ title: 'Utilization', color: PLOT_TICK, range: [0, 100], suffix: '%' }}
                        xDomain={xDomain}
                        series={gpuIndexes.map((gpuIndex, position) => {
                            const trace = buildGapAwareTraceData(
                                samples,
                                gapBreakMs,
                                (sample) => sample.gpu[gpuIndex]?.util ?? null,
                            );
                            return {
                                x: trace.x,
                                y: trace.y,
                                name: `GPU ${gpuIndex}`,
                                line: {
                                    color: gpuColors[position % gpuColors.length],
                                    width: 1.45,
                                },
                            };
                        })}
                        showXAxisLabels={showXAxisLabels}
                    />
                </PanelFrame>
            ) : null}
        </div>
    );
}
