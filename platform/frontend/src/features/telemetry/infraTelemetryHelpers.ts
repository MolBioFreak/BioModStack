import type { QueryClient } from '@tanstack/react-query';
import { fetchTelemetryChartHistory } from '../../lib/api';
import type { PerGpuFanStatus } from '../../lib/api';
import {
    mergeTelemetryChartHistory,
    resolveTelemetryChartCursor,
    type TelemetryChartHistoryResponse,
    type TelemetryChartPoint,
} from '../../lib/telemetryChart';
import {
    isValidPollPreset,
    resolveTelemetryWindowBounds,
    type LiveSample,
    type PollPreset,
    type WindowPreset,
} from '../../components/infraTelemetryHistory';

export function clamp01(value: number): number {
    if (Number.isNaN(value)) return 0;
    return Math.max(0, Math.min(1, value));
}

function sampleGapAllowance(previous: LiveSample, current: LiveSample, defaultGapBreakMs: number): number {
    const previousPoll = isValidPollPreset(previous.pollIntervalMs) ? previous.pollIntervalMs : defaultGapBreakMs;
    const currentPoll = isValidPollPreset(current.pollIntervalMs) ? current.pollIntervalMs : defaultGapBreakMs;
    return Math.max(defaultGapBreakMs, Math.round(previousPoll * 6), Math.round(currentPoll * 6));
}

function shouldBreakBetweenSamples(previous: LiveSample, current: LiveSample, defaultGapBreakMs: number): boolean {
    return current.timestampMs - previous.timestampMs > sampleGapAllowance(previous, current, defaultGapBreakMs);
}

export function buildGapAwareTraceData(
    samples: LiveSample[],
    gapBreakMs: number,
    valueForSample: (sample: LiveSample) => number | null,
): { x: string[]; y: Array<number | null> } {
    const x: string[] = [];
    const y: Array<number | null> = [];

    for (let index = 0; index < samples.length; index += 1) {
        const sample = samples[index];
        const previous = index > 0 ? samples[index - 1] : null;
        if (previous && shouldBreakBetweenSamples(previous, sample, gapBreakMs)) {
            x.push(sample.timestamp);
            y.push(null);
        }

        x.push(sample.timestamp);
        y.push(valueForSample(sample));
    }

    return { x, y };
}

export function toPercent(value: number, maxValue: number): number {
    if (!Number.isFinite(value) || !Number.isFinite(maxValue) || maxValue <= 0) return 0;
    return clamp01(value / maxValue) * 100;
}

export function formatGpuProcessMemory(memoryMb: number): string {
    if (memoryMb >= 1024) {
        return `${(memoryMb / 1024).toFixed(1)} GB`;
    }
    return `${memoryMb} MB`;
}

export function getEffectiveFanMode(fan: PerGpuFanStatus | null | undefined): 'auto' | 'manual' {
    if (!fan) return 'auto';
    return fan.mode === 'manual' || fan.profile_mode === 'manual' ? 'manual' : 'auto';
}

export function getEffectiveFanTarget(fan: PerGpuFanStatus | null | undefined): number {
    if (!fan) return 35;
    return fan.target_percent ?? fan.profile_target_percent ?? fan.current_percent ?? fan.min_percent ?? 35;
}

export function buildChartSample(point: TelemetryChartPoint, pollIntervalMs: PollPreset): LiveSample {
    const gpu: LiveSample['gpu'] = {};
    point.gpus.forEach((item) => {
        gpu[item.index] = {
            util: item.utilization!,
            vram: item.vram_gb!,
            power: item.power_draw_w!,
            temp: item.temperature!,
        };
    });
    const timestamp = new Date(point.timestamp_ms).toISOString();
    return {
        timestamp,
        timestampMs: point.timestamp_ms,
        pollIntervalMs,
        cpuUtil: point.cpu_utilization!,
        cpuFreqMhz: point.cpu_frequency_current_mhz!,
        cpuPower: point.cpu_power_watts,
        cpuTemp: point.cpu_temperature,
        ramUsed: point.ram_used_gb!,
        ramFree: point.ram_available_gb!,
        ramUtil: point.ram_utilization!,
        ramSwap: point.ram_swap_percent!,
        gpu,
    };
}

let observedServerClockOffsetMs = 0;

export async function fetchTelemetryWindowHistory(
    queryClient: QueryClient,
    historyQueryKey: readonly unknown[],
    windowMinutes: WindowPreset,
    displayIntervalMs: number,
    bucketIntervalMs: number,
): Promise<TelemetryChartHistoryResponse> {
    const nowMs = Date.now() + observedServerClockOffsetMs;
    const [stableStartMs, stableEndMs] = resolveTelemetryWindowBounds(
        nowMs,
        windowMinutes,
        displayIntervalMs,
    );
    const requestEndMs = stableEndMs;
    const previous = queryClient.getQueryData<TelemetryChartHistoryResponse>(historyQueryKey);
    const cursor = resolveTelemetryChartCursor(
        previous,
        stableStartMs,
        requestEndMs,
        bucketIntervalMs,
    );
    const chartHistory = await fetchTelemetryChartHistory(
        stableStartMs,
        requestEndMs,
        bucketIntervalMs,
        cursor,
    );
    const serverGeneratedAtMs = chartHistory.data.generated_at_ms;
    if (Number.isFinite(serverGeneratedAtMs)) {
        observedServerClockOffsetMs = serverGeneratedAtMs - Date.now();
    }
    const [mergedStartMs, mergedEndMs] = Number.isFinite(serverGeneratedAtMs)
        ? resolveTelemetryWindowBounds(serverGeneratedAtMs, windowMinutes, displayIntervalMs)
        : [stableStartMs, stableEndMs];
    return mergeTelemetryChartHistory(
        cursor == null ? undefined : previous,
        chartHistory.data,
        mergedStartMs,
        mergedEndMs,
    );
}

export function slicePlaceholderTelemetryHistory(
    previousData: TelemetryChartHistoryResponse | undefined,
    windowMinutes: WindowPreset,
    displayIntervalMs: number,
): TelemetryChartHistoryResponse | undefined {
    if (!previousData) return undefined;
    const [stableStartMs, stableEndMs] = resolveTelemetryWindowBounds(
        Date.now() + observedServerClockOffsetMs,
        windowMinutes,
        displayIntervalMs,
    );
    return mergeTelemetryChartHistory(
        undefined,
        previousData,
        stableStartMs,
        stableEndMs,
    );
}
