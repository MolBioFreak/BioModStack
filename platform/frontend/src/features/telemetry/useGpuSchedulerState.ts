import { useState, useEffect, useMemo, useCallback } from 'react';
import type { GPUStatus } from '../../lib/api';
import {
    buildGpuCatalog,
    getGpuMemoryTotalMb,
    listGpuCatalogEntries,
} from '../../components/gpuCatalog';
import {
    effectiveVramLimitMb,
    thresholdFromEffectiveVramLimit,
} from '../../lib/gpuSchedulerMath';
import {
    isSchedulerConfigPayload,
    type LocalGpuOverride,
    type SchedulerConfig,
} from './schedulerTypes';

export function useGpuSchedulerState(gpus: GPUStatus[]) {
    const [config, setConfig] = useState<SchedulerConfig | null>(null);
    const [loading, setLoading] = useState(false);
    const [localThreshold, setLocalThreshold] = useState(75);
    const [localNanoporeVram, setLocalNanoporeVram] = useState(75);
    const [localBusyThreshold, setLocalBusyThreshold] = useState(50);
    const [localCooldown, setLocalCooldown] = useState(10);
    const [localCpuThreadsPerJob, setLocalCpuThreadsPerJob] = useState(24);
    const [localAutoCpuThreads, setLocalAutoCpuThreads] = useState(true);
    const [localAutoCpuThreadJobThreshold, setLocalAutoCpuThreadJobThreshold] = useState(2);
    const [localCapacityWeight, setLocalCapacityWeight] = useState(3.0);
    const [localEmptinessWeight, setLocalEmptinessWeight] = useState(5.0);
    const [localMaxLaunchesPerCycle, setLocalMaxLaunchesPerCycle] = useState(3);
    const [localGpuOverrides, setLocalGpuOverrides] = useState<Record<string, LocalGpuOverride>>({});

    const gpuCatalog = useMemo(() => buildGpuCatalog(gpus), [gpus]);
    const liveGpuEntries = useMemo(() => listGpuCatalogEntries(gpuCatalog), [gpuCatalog]);
    const getMaxVramMb = useCallback(
        (gpuId: number): number => Math.max(getGpuMemoryTotalMb(gpuId, gpuCatalog) ?? 0, 1024),
        [gpuCatalog],
    );

    useEffect(() => {
        fetch('/api/gpu/scheduler-config')
            .then(async (res) => {
                const data: unknown = await res.json();
                if (!res.ok || !isSchedulerConfigPayload(data)) {
                    console.warn('GPU scheduler config unavailable; hiding scheduler panel', {
                        status: res.status,
                        payload: data,
                    });
                    return null;
                }
                return data;
            })
            .then(data => {
                if (!data) return;
                setConfig(data);
                setLocalThreshold(Math.round((data.global?.target_vram_fill ?? 0.75) * 100));
                setLocalNanoporeVram(Math.round((data.global?.nanopore_vram_fraction ?? 0.75) * 100));
                setLocalBusyThreshold(Math.round((data.global?.busy_threshold ?? 0.5) * 100));
                setLocalCooldown(Math.round((data.global?.cooldown_ms ?? 10000) / 1000));
                setLocalCpuThreadsPerJob(data.global?.cpu_threads_per_job ?? 24);
                setLocalAutoCpuThreads(data.global?.auto_cpu_threads ?? true);
                setLocalAutoCpuThreadJobThreshold(data.global?.auto_cpu_thread_job_threshold ?? 2);
                setLocalCapacityWeight(data.global?.capacity_weight ?? 3.0);
                setLocalEmptinessWeight(data.global?.emptiness_weight ?? 5.0);
                setLocalMaxLaunchesPerCycle(data.global?.max_launches_per_cycle ?? 3);
            })
            .catch(error => {
                console.warn('GPU scheduler config unavailable; hiding scheduler panel', error);
            });
    }, []);

    useEffect(() => {
        if (!config) return;
        const gpuStates: Record<string, LocalGpuOverride> = {};
        for (const gpuEntry of liveGpuEntries) {
            const gpuIdStr = String(gpuEntry.index);
            const override = config.overrides[gpuIdStr] || {};
            const maxVram = getMaxVramMb(gpuEntry.index);
            const thresholdPct = override.threshold ?? (config.global?.target_vram_fill ?? 0.75);
            const safetyMb = override.vram_safety_margin_mb ?? config.global.vram_safety_margin_mb;
            gpuStates[gpuIdStr] = {
                vramLimitMb: effectiveVramLimitMb(maxVram, thresholdPct, safetyMb),
                priorityTier: override.priority_tier ?? null,
                maxConcurrentJobs: override.max_concurrent_jobs ?? null,
            };
        }
        setLocalGpuOverrides(gpuStates);
    }, [config, getMaxVramMb, liveGpuEntries]);

    const getLocalGpuOverride = (gpuId: string): LocalGpuOverride => {
        const gpuIdx = parseInt(gpuId, 10);
        const maxVram = getMaxVramMb(gpuIdx);

        if (localGpuOverrides[gpuId]) return localGpuOverrides[gpuId];

        const override = (config?.overrides[gpuId] || {}) as {
            threshold?: number | null;
            vram_safety_margin_mb?: number | null;
            priority_tier?: number | null;
            max_concurrent_jobs?: number | null;
        };

        const thresholdPct = override.threshold ?? (config?.global?.target_vram_fill ?? 0.75);
        const safetyMb = override.vram_safety_margin_mb ?? config?.global?.vram_safety_margin_mb ?? 2048;

        return {
            vramLimitMb: effectiveVramLimitMb(maxVram, thresholdPct, safetyMb),
            priorityTier: override.priority_tier ?? null,
            maxConcurrentJobs: (config?.overrides[gpuId] || {}).max_concurrent_jobs ?? null,
        };
    };

    const updateLocalGpuOverride = (gpuId: string, field: keyof LocalGpuOverride, value: number | null) => {
        setLocalGpuOverrides(prev => ({
            ...prev,
            [gpuId]: {
                ...getLocalGpuOverride(gpuId),
                [field]: value,
            }
        }));
    };

    const saveGpuOverride = async (gpuId: string) => {
        if (!config) return;
        const local = getLocalGpuOverride(gpuId);
        const existing = config.overrides[gpuId] || {};
        const gpuIdx = parseInt(gpuId, 10);
        const maxVram = getMaxVramMb(gpuIdx);

        const safetyMb = existing.vram_safety_margin_mb ?? config.global.vram_safety_margin_mb;
        const thresholdPct = thresholdFromEffectiveVramLimit(
            maxVram,
            local.vramLimitMb,
            safetyMb,
            existing.threshold ?? config.global.target_vram_fill,
        );

        try {
            const res = await fetch(`/api/gpu/scheduler-config/gpu/${gpuId}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    force_available: existing.force_available ?? false,
                    quick_enable: existing.quick_enable ?? false,
                    threshold: thresholdPct,
                    disabled: existing.disabled ?? false,
                    priority_tier: local.priorityTier,
                    vram_safety_margin_mb: existing.vram_safety_margin_mb ?? null,
                    max_concurrent_jobs: local.maxConcurrentJobs,
                })
            });
            if (res.ok) {
                const data = await res.json();
                setConfig(prev => prev ? { ...prev, overrides: data.overrides } : null);
            }
        } catch (error) {
            console.error('Failed to update GPU override:', error);
        }
    };

    const applyVramPreset = async (percentage: number) => {
        if (!config) return;
        setLoading(true);

        for (const gpu of gpus) {
            const gpuId = String(gpu.index);
            const maxVram = getMaxVramMb(gpu.index);
            const vramLimitMb = Math.max(1024, Math.round(maxVram * (percentage / 100)));
            const thresholdPct = percentage / 100;
            const existing = config.overrides[gpuId] || {};

            try {
                await fetch(`/api/gpu/scheduler-config/gpu/${gpuId}`, {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        force_available: existing.force_available ?? false,
                        quick_enable: existing.quick_enable ?? false,
                        threshold: thresholdPct,
                        disabled: existing.disabled ?? false,
                        priority_tier: existing.priority_tier ?? null,
                        vram_safety_margin_mb: existing.vram_safety_margin_mb ?? null,
                        max_concurrent_jobs: existing.max_concurrent_jobs ?? null,
                    })
                });

                setLocalGpuOverrides(prev => ({
                    ...prev,
                    [gpuId]: {
                        vramLimitMb,
                        priorityTier: existing.priority_tier ?? null,
                        maxConcurrentJobs: existing.max_concurrent_jobs ?? null,
                    }
                }));
            } catch (error) {
                console.error(`Failed to set preset for GPU ${gpuId}:`, error);
            }
        }

        const res = await fetch('/api/gpu/scheduler-config');
        if (res.ok) {
            const data = await res.json();
            setConfig(data);
        }
        setLoading(false);
    };

    const updateGlobal = async () => {
        setLoading(true);
        try {
            const res = await fetch('/api/gpu/scheduler-config', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    busy_threshold: localBusyThreshold / 100,
                    cooldown_ms: localCooldown * 1000,
                    cpu_threads_per_job: localCpuThreadsPerJob,
                    auto_cpu_threads: localAutoCpuThreads,
                    auto_cpu_thread_job_threshold: localAutoCpuThreadJobThreshold,
                    enabled: config?.global?.enabled ?? true,
                    target_vram_fill: localThreshold / 100,
                    vram_safety_margin_mb: config?.global?.vram_safety_margin_mb ?? 2048,
                    nanopore_vram_fraction: localNanoporeVram / 100,
                    capacity_weight: localCapacityWeight,
                    emptiness_weight: localEmptinessWeight,
                    max_launches_per_cycle: localMaxLaunchesPerCycle,
                    msa_concurrency_limit: config?.global?.msa_concurrency_limit ?? 1,
                    msa_preferred_gpu_ids: config?.global?.msa_preferred_gpu_ids ?? [],
                    msa_avoid_heavy_gpus: config?.global?.msa_avoid_heavy_gpus ?? false,
                    force_run_excluded_gpu_ids: config?.global?.force_run_excluded_gpu_ids ?? [],
                })
            });
            if (res.ok) {
                const data = await res.json();
                setConfig({ global: data.global, overrides: data.overrides });
            }
        } catch (error) {
            console.error('Failed to update scheduler config:', error);
        } finally {
            setLoading(false);
        }
    };

    const toggleQuickEnable = async (gpuId: string) => {
        if (!config) return;
        const current = config.overrides[gpuId]?.quick_enable ?? false;
        try {
            const res = await fetch(`/api/gpu/scheduler-config/gpu/${gpuId}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    force_available: config.overrides[gpuId]?.force_available ?? false,
                    quick_enable: !current,
                    threshold: config.overrides[gpuId]?.threshold ?? null,
                    disabled: config.overrides[gpuId]?.disabled ?? false,
                    priority_tier: config.overrides[gpuId]?.priority_tier ?? null,
                    vram_safety_margin_mb: config.overrides[gpuId]?.vram_safety_margin_mb ?? null,
                    max_concurrent_jobs: config.overrides[gpuId]?.max_concurrent_jobs ?? null,
                })
            });
            if (res.ok) {
                const data = await res.json();
                setConfig(prev => prev ? { ...prev, overrides: data.overrides } : null);
            }
        } catch (error) {
            console.error('Failed to toggle quick enable:', error);
        }
    };

    const toggleForceAvailable = async (gpuId: string) => {
        if (!config) return;
        const current = config.overrides[gpuId]?.force_available ?? false;
        try {
            const res = await fetch(`/api/gpu/scheduler-config/gpu/${gpuId}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    force_available: !current,
                    quick_enable: config.overrides[gpuId]?.quick_enable ?? false,
                    threshold: config.overrides[gpuId]?.threshold ?? null,
                    disabled: config.overrides[gpuId]?.disabled ?? false,
                    priority_tier: config.overrides[gpuId]?.priority_tier ?? null,
                    vram_safety_margin_mb: config.overrides[gpuId]?.vram_safety_margin_mb ?? null,
                    max_concurrent_jobs: config.overrides[gpuId]?.max_concurrent_jobs ?? null,
                })
            });
            if (res.ok) {
                const data = await res.json();
                setConfig(prev => prev ? { ...prev, overrides: data.overrides } : null);
            }
        } catch (error) {
            console.error('Failed to toggle force available:', error);
        }
    };

    const isDirty = Boolean(config && (
        localThreshold !== Math.round((config.global.target_vram_fill ?? 0.75) * 100) ||
        localNanoporeVram !== Math.round((config.global.nanopore_vram_fraction ?? 0.75) * 100) ||
        localBusyThreshold !== Math.round((config.global.busy_threshold ?? 0.5) * 100) ||
        localCooldown !== Math.round(config.global.cooldown_ms / 1000) ||
        localCpuThreadsPerJob !== (config.global.cpu_threads_per_job ?? 24) ||
        localAutoCpuThreads !== (config.global.auto_cpu_threads ?? true) ||
        localAutoCpuThreadJobThreshold !== (config.global.auto_cpu_thread_job_threshold ?? 2) ||
        localCapacityWeight !== (config.global.capacity_weight ?? 3.0) ||
        localEmptinessWeight !== (config.global.emptiness_weight ?? 5.0) ||
        localMaxLaunchesPerCycle !== (config.global.max_launches_per_cycle ?? 3)
    ));

    return {
        config,
        loading,
        gpuCatalog,
        getMaxVramMb,
        localThreshold, setLocalThreshold,
        localNanoporeVram, setLocalNanoporeVram,
        localBusyThreshold, setLocalBusyThreshold,
        localCooldown, setLocalCooldown,
        localCpuThreadsPerJob, setLocalCpuThreadsPerJob,
        localAutoCpuThreads, setLocalAutoCpuThreads,
        localAutoCpuThreadJobThreshold, setLocalAutoCpuThreadJobThreshold,
        localCapacityWeight, setLocalCapacityWeight,
        localEmptinessWeight, setLocalEmptinessWeight,
        localMaxLaunchesPerCycle, setLocalMaxLaunchesPerCycle,
        getLocalGpuOverride,
        updateLocalGpuOverride,
        saveGpuOverride,
        applyVramPreset,
        updateGlobal,
        toggleQuickEnable,
        toggleForceAvailable,
        isDirty,
    };
}
