import type { TelemetryChartHistoryResponse } from '../telemetryChart';
import { api } from './http';

export interface GPUProcess {
    pid: number;
    name: string;
    memory_mb: number;
}

export interface GPUStatus {
    index: number;
    name: string;
    utilization: number;
    memory_utilization: number;
    memory_used_mb: number;
    memory_total_mb: number;
    reserved_memory_mb: number;
    power_draw_w: number;
    power_limit_w: number;
    min_power_watts: number;
    default_power_watts: number;
    max_power_watts: number;
    temperature: number;
    fan_speed: number;
    clock_graphics_mhz: number;
    clock_memory_mhz: number;
    clock_max_graphics_mhz: number;
    clock_max_memory_mhz: number;
    processes: GPUProcess[];
}

export interface CPUPowerTelemetry {
    source: 'rapl' | string;
    available: boolean;
    status: 'ok' | 'priming' | 'unreadable' | 'no_sources' | 'read_error' | string;
    message: string;
    discovered_sources: number;
    readable_sources: number;
    setup_hint?: string | null;
}

export interface CPUStatus {
    name: string;
    cores_physical: number;
    cores_logical: number;
    utilization: number;
    per_core_utilization: number[];
    frequency_current_mhz: number;
    frequency_max_mhz: number;
    temperature: number | null;
    power_watts: number | null;  // Package power via RAPL
    power_telemetry?: CPUPowerTelemetry;
}

export interface RAMStatus {
    total_gb: number;
    used_gb: number;
    available_gb: number;
    utilization: number;
    swap_total_gb: number;
    swap_used_gb: number;
    swap_percent: number;
}

export interface SystemStatus {
    gpus: GPUStatus[];
    gpu_error?: string | null;
    cpu: CPUStatus;
    ram: RAMStatus;
    timestamp: string;
    cpu_history: number[];
    ram_history: number[];
}

export interface PowerProfile {
    eco_mode: boolean;
    message: string;
}

export interface PowerControlState {
    limits: Record<number, number>;
    eco_mode: boolean;
    power_percentage: number;
    total_current_watts: number;
    total_max_watts: number;
    hardware_limits: Record<number, {
        min: number;
        default: number;
        max: number;
        eco: number;
        name: string;
    }>;
}

export interface PowerControlResponse {
    success: boolean;
    message: string;
    limits: Record<number, number>;
    eco_mode: boolean;
}

export interface PerGpuFanStatus {
    gpu_index: number;
    gpu_name: string;
    settings_gpu_target?: number | null;
    fan_targets?: string[];
    mapping_source?: string;
    mode: 'auto' | 'manual' | 'unknown';
    target_percent: number | null;
    current_percent: number | null;
    current_rpm: number | null;
    min_percent: number;
    max_percent: number;
    profile_mode: 'auto' | 'manual' | 'unknown';
    profile_target_percent: number;
    writable: boolean;
    warning?: string | null;
}

export interface FanControlState {
    supported: boolean;
    message: string;
    backend: string;
    available_modes: string[];
    gpus: Record<string, PerGpuFanStatus>;
}

export interface FanControlResponse {
    success: boolean;
    message: string;
    fan_control: FanControlState;
}

export interface HardwareDiscoveryResponse {
    success: boolean;
    message: string;
    gpu_count: number;
    gpu_error?: string | null;
    cpu_power_telemetry: CPUPowerTelemetry;
    power_control: PowerControlState;
    fan_control: FanControlState;
    timestamp: string;
}

export interface TelemetryHistoryPoint {
    timestamp_ms: number;
    sample_count: number;
    payload: SystemStatus & { timestamp_ms?: number };
}

export interface TelemetryHistoryResponse {
    source: 'immutable_server_telemetry';
    database: 'dedicated_telemetry_store';
    resolution: 'raw' | 'minute';
    start_ms: number;
    end_ms: number;
    generated_at_ms: number;
    points: TelemetryHistoryPoint[];
}

export const fetchSystemStatus = () => api.get<SystemStatus>('/api/gpu/status', { timeout: 10_000 });

export const fetchTelemetryHistory = (startMs: number, endMs: number, resolution: 'raw' | 'minute', limit = 4000) =>
    api.get<TelemetryHistoryResponse>('/api/telemetry/history', {
        params: { start_ms: startMs, end_ms: endMs, resolution, limit },
        timeout: 10_000,
    });

export const fetchTelemetryChartHistory = (
    startMs: number,
    endMs: number,
    bucketMs: number,
    sinceMs: number | null,
) => api.get<TelemetryChartHistoryResponse>('/api/telemetry/chart-history', {
    params: {
        start_ms: startMs,
        end_ms: endMs,
        bucket_ms: bucketMs,
        ...(sinceMs == null ? {} : { since_ms: sinceMs }),
    },
    timeout: 10_000,
});

export const fetchPowerProfile = () =>
    api.get<PowerProfile>('/api/gpu/power-profile');

export const setPowerProfile = (enableEco: boolean) =>
    api.post<PowerProfile>('/api/gpu/power-profile', null, {
        params: { enable_eco: enableEco }
    });

export const fetchPowerControl = () =>
    api.get<PowerControlState>('/api/gpu/power-control');

export const setPowerControlPreset = (preset: 'eco' | 'stock') =>
    api.post<PowerControlResponse>('/api/gpu/power-control', { preset });

export const setPowerControlManual = (gpuIndex: number, limitWatts: number) =>
    api.post<PowerControlResponse>('/api/gpu/power-control', {
        gpu_index: gpuIndex,
        limit_watts: limitWatts
    });

export const fetchFanControl = () =>
    api.get<FanControlState>('/api/gpu/fan-control');

export const setFanControl = (
    gpuIndex: number,
    mode: 'auto' | 'manual',
    targetPercent?: number
) =>
    api.post<FanControlResponse>('/api/gpu/fan-control', {
        gpu_index: gpuIndex,
        mode,
        ...(targetPercent != null ? { target_percent: targetPercent } : {}),
    });

export const discoverHardware = () =>
    api.post<HardwareDiscoveryResponse>('/api/gpu/hardware/discover');

export interface SchedulerConfig {
    global: {
        busy_threshold: number;
        cooldown_ms: number;
        cpu_threads_per_job: number;
        auto_cpu_threads: boolean;
        auto_cpu_thread_job_threshold: number;
        enabled: boolean;
        target_vram_fill: number;
        vram_safety_margin_mb: number;
        nanopore_vram_fraction?: number;
        capacity_weight: number;
        emptiness_weight: number;
        max_launches_per_cycle: number;
        msa_concurrency_limit: number;
        msa_preferred_gpu_ids?: number[];
        msa_avoid_heavy_gpus?: boolean;
        force_run_excluded_gpu_ids?: number[];
    };
    overrides: Record<string, {
        disabled?: boolean;
        force_available?: boolean;
        quick_enable?: boolean;
        threshold?: number | null;
        priority_tier?: number | null;
        vram_safety_margin_mb?: number | null;
        max_concurrent_jobs?: number | null;
    }>;
}

export const fetchSchedulerConfig = () =>
    api.get<SchedulerConfig>('/api/gpu/scheduler-config');

export const toggleGpuDisabled = (gpuId: number) =>
    api.post(`/api/gpu/scheduler-config/gpu/${gpuId}/toggle-disable`);
