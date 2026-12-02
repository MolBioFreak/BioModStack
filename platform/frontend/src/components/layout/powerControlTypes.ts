export interface HardwarePowerLimits {
    min: number;
    default: number;
    max: number;
    eco: number;
    name?: string;
}

export interface PerGpuPowerStatus {
    current_watts: number;
    saved_watts: number;
    min_watts: number;
    default_watts: number;
    max_watts: number;
    eco_watts: number;
    percentage: number;
    name?: string;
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

export interface PowerControlState {
    limits: Record<string, number>;
    saved_limits: Record<string, number>;
    enabled: boolean;
    eco_mode: boolean;
    power_percentage: number;
    total_current_watts: number;
    total_max_watts: number;
    total_default_watts?: number;
    hardware_limits: Record<string, HardwarePowerLimits>;
    per_gpu: Record<string, PerGpuPowerStatus>;
}

export interface FanControlState {
    supported: boolean;
    message: string;
    backend: string;
    available_modes: string[];
    gpus: Record<string, PerGpuFanStatus>;
}

export const toNumericRecord = (value: UntypedApiValue): Record<string, number> => {
    if (!value || typeof value !== 'object') return {};
    const out: Record<string, number> = {};
    Object.entries(value).forEach(([k, v]) => {
        const parsed = Number(v);
        if (!Number.isNaN(parsed)) out[String(k)] = parsed;
    });
    return out;
};

export const normalizePowerState = (raw: UntypedApiValue): PowerControlState => {
    return {
        limits: toNumericRecord(raw?.limits),
        saved_limits: toNumericRecord(raw?.saved_limits),
        enabled: Boolean(raw?.enabled),
        eco_mode: Boolean(raw?.eco_mode),
        power_percentage: Number(raw?.power_percentage ?? 0),
        total_current_watts: Number(raw?.total_current_watts ?? 0),
        total_max_watts: Number(raw?.total_max_watts ?? 0),
        total_default_watts: Number(raw?.total_default_watts ?? 0),
        hardware_limits: (raw?.hardware_limits || {}) as Record<string, HardwarePowerLimits>,
        per_gpu: (raw?.per_gpu || {}) as Record<string, PerGpuPowerStatus>,
    };
};

export const normalizeFanState = (raw: UntypedApiValue): FanControlState => {
    const gpus: Record<string, PerGpuFanStatus> = {};
    if (raw?.gpus && typeof raw.gpus === 'object') {
        Object.entries(raw.gpus).forEach(([key, value]: [string, UntypedApiValue]) => {
            gpus[String(key)] = {
                gpu_index: Number(value?.gpu_index ?? Number(key)),
                gpu_name: String(value?.gpu_name || `GPU ${key}`),
                settings_gpu_target: value?.settings_gpu_target != null ? Number(value.settings_gpu_target) : null,
                fan_targets: Array.isArray(value?.fan_targets)
                    ? value.fan_targets.map((v: UntypedApiValue) => String(v)).filter((v: string) => v.length > 0)
                    : [],
                mapping_source: value?.mapping_source ? String(value.mapping_source) : '',
                mode: (value?.mode || 'unknown') as 'auto' | 'manual' | 'unknown',
                target_percent: value?.target_percent != null ? Number(value.target_percent) : null,
                current_percent: value?.current_percent != null ? Number(value.current_percent) : null,
                current_rpm: value?.current_rpm != null ? Number(value.current_rpm) : null,
                min_percent: Number(value?.min_percent ?? 30),
                max_percent: Number(value?.max_percent ?? 100),
                profile_mode: (value?.profile_mode || 'unknown') as 'auto' | 'manual' | 'unknown',
                profile_target_percent: Number(value?.profile_target_percent ?? 35),
                writable: Boolean(value?.writable),
                warning: value?.warning ? String(value.warning) : null,
            };
        });
    }
    return {
        supported: Boolean(raw?.supported),
        message: String(raw?.message || ''),
        backend: String(raw?.backend || 'unknown'),
        available_modes: Array.isArray(raw?.available_modes)
            ? raw.available_modes.map((m: UntypedApiValue) => String(m)).filter((m: string) => m.length > 0)
            : [],
        gpus,
    };
};

export const formatHardwareControlError = (error: unknown): string => {
    if (typeof error === 'object' && error && 'response' in error) {
        const typed = error as UntypedApiValue;
        return String(typed.response?.data?.detail || typed.response?.data?.message || typed.message || error);
    }
    if (error instanceof Error) {
        return error.message;
    }
    return String(error);
};
