export const WORKFLOWS = ['boltz', 'fampnn', 'rfantibody', 'boltzgen'];

export interface SchedulerGpuOverride {
    force_available?: boolean;
    quick_enable?: boolean;
    threshold?: number | null;
    disabled?: boolean;
    priority_tier?: number | null;
    vram_safety_margin_mb?: number | null;
    max_concurrent_jobs?: number | null;
}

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
        force_available: boolean;
        quick_enable: boolean;
        threshold: number | null;
        disabled?: boolean;
        priority_tier?: number | null;
        vram_safety_margin_mb?: number | null;
        max_concurrent_jobs?: number | null;
    }>;
}

export interface LocalGpuOverride {
    vramLimitMb: number;
    priorityTier: number | null;
    maxConcurrentJobs: number | null;
}

export function isSchedulerConfigPayload(value: unknown): value is SchedulerConfig {
    if (!value || typeof value !== 'object') return false;
    const candidate = value as { global?: unknown; overrides?: unknown };
    return Boolean(
        candidate.global &&
        typeof candidate.global === 'object' &&
        candidate.overrides &&
        typeof candidate.overrides === 'object' &&
        !Array.isArray(candidate.overrides)
    );
}
