import type { UseQueryResult } from '@tanstack/react-query';
import type { fetchExecutionTargets } from '../../lib/api';
import type { TelemetryChartPoint } from '../../lib/telemetryChart';
import type { PollPreset, WindowPreset } from '../../components/infraTelemetryHistory';

export const SHARED_SYSTEM_QUERY_KEY = ['system'];
export const SHARED_POWER_CONTROL_QUERY_KEY = ['powerControl'];
export const SHARED_FAN_CONTROL_QUERY_KEY = ['fanControl'];
export const SHARED_SCHEDULER_CONFIG_QUERY_KEY = ['schedulerConfig'];
export const EMPTY_HISTORY_POINTS: TelemetryChartPoint[] = [];

export const POLL_PRESETS: ReadonlyArray<{ value: PollPreset; label: string }> = [
    { value: 1000, label: '1s' },
    { value: 2000, label: '2s' },
    { value: 5000, label: '5s' },
];

export const WINDOW_PRESETS: ReadonlyArray<{ value: WindowPreset; label: string }> = [
    { value: 1, label: '1m' },
    { value: 3, label: '3m' },
    { value: 5, label: '5m' },
    { value: 10, label: '10m' },
    { value: 15, label: '15m' },
    { value: 30, label: '30m' },
    { value: 60, label: '1h' },
];

export type ExecutionTargetsQuery = Pick<
    UseQueryResult<Awaited<ReturnType<typeof fetchExecutionTargets>>>,
    'data' | 'error' | 'isError' | 'isSuccess'
>;

export interface InfraLiveTelemetryProps {
    executionTargetsQuery?: ExecutionTargetsQuery;
    showXAxisLabels?: boolean;
    defaultPollIntervalMs?: PollPreset;
    defaultWindowMinutes?: WindowPreset;
    variant?: 'infra' | 'dashboard';
    /** The Dashboard renders the worker fleet once, above every telemetry scope. */
    showWorkerFleet?: boolean;
    dashboardSize?: 'micro' | 'compact' | 'standard' | 'large' | 'xlarge';
}

export interface DashboardSizingConfig {
    compactFrame: boolean;
    controlsGapClass: string;
    layoutGapClass: string;
    outerSpacingClass: string;
    headerGapClass: string;
    cpuPanelHeight: number;
    cpuPlotHeight: number;
    ramPanelHeight: number;
    ramPlotHeight: number;
    gpuPanelHeight: number;
    gpuPlotHeight: number;
}

export const DASHBOARD_SIZING: Record<NonNullable<InfraLiveTelemetryProps['dashboardSize']>, DashboardSizingConfig> = {
    micro: {
        compactFrame: true,
        controlsGapClass: 'gap-1',
        layoutGapClass: 'gap-1',
        outerSpacingClass: 'space-y-1',
        headerGapClass: 'gap-2',
        cpuPanelHeight: 118,
        cpuPlotHeight: 118,
        ramPanelHeight: 118,
        ramPlotHeight: 118,
        gpuPanelHeight: 96,
        gpuPlotHeight: 96,
    },
    compact: {
        compactFrame: true,
        controlsGapClass: 'gap-1.5',
        layoutGapClass: 'gap-1.5',
        outerSpacingClass: 'space-y-1.5',
        headerGapClass: 'gap-2.5',
        cpuPanelHeight: 168,
        cpuPlotHeight: 168,
        ramPanelHeight: 168,
        ramPlotHeight: 168,
        gpuPanelHeight: 132,
        gpuPlotHeight: 132,
    },
    standard: {
        compactFrame: true,
        controlsGapClass: 'gap-2',
        layoutGapClass: 'gap-2',
        outerSpacingClass: 'space-y-2',
        headerGapClass: 'gap-4',
        cpuPanelHeight: 228,
        cpuPlotHeight: 228,
        ramPanelHeight: 228,
        ramPlotHeight: 228,
        gpuPanelHeight: 196,
        gpuPlotHeight: 196,
    },
    large: {
        compactFrame: true,
        controlsGapClass: 'gap-2',
        layoutGapClass: 'gap-3',
        outerSpacingClass: 'space-y-3',
        headerGapClass: 'gap-4',
        cpuPanelHeight: 286,
        cpuPlotHeight: 286,
        ramPanelHeight: 286,
        ramPlotHeight: 286,
        gpuPanelHeight: 244,
        gpuPlotHeight: 244,
    },
    xlarge: {
        compactFrame: true,
        controlsGapClass: 'gap-2.5',
        layoutGapClass: 'gap-4',
        outerSpacingClass: 'space-y-4',
        headerGapClass: 'gap-4',
        cpuPanelHeight: 360,
        cpuPlotHeight: 360,
        ramPanelHeight: 360,
        ramPlotHeight: 360,
        gpuPanelHeight: 310,
        gpuPlotHeight: 310,
    },
};
