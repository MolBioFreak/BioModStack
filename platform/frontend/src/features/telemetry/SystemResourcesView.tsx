import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
    fetchSystemStatus,
    fetchPowerControl,
    setPowerControlManual,
    fetchSchedulerConfig,
    toggleGpuDisabled,
} from '../../lib/api';
import { CPUCard, GPUCard, GpuPowerControlCard, RAMCard } from './SystemResourceCards';
import { GPUSchedulerSettings } from './GpuSchedulerSettings';

export function GpuSchedulerControls({ className = '' }: { className?: string }) {
    const { data: systemData } = useQuery({
        queryKey: ['system'],
        queryFn: fetchSystemStatus,
        enabled: false,
        staleTime: Infinity,
    });

    const gpus = systemData?.data.gpus ?? [];

    return (
        <section className={className}>
            <GPUSchedulerSettings gpus={gpus} />
        </section>
    );
}

export function GpuPowerControls() {
    const queryClient = useQueryClient();

    const { data: systemData } = useQuery({
        queryKey: ['system'],
        queryFn: fetchSystemStatus,
        enabled: false,
        staleTime: Infinity,
    });

    const { data: powerControlData } = useQuery({
        queryKey: ['powerControl'],
        queryFn: fetchPowerControl,
        enabled: false,
        staleTime: Infinity,
    });

    const { data: schedulerConfigData } = useQuery({
        queryKey: ['schedulerConfig'],
        queryFn: fetchSchedulerConfig,
        enabled: false,
        staleTime: Infinity,
    });

    const manualMutation = useMutation({
        mutationFn: ({ gpuIndex, limitWatts }: { gpuIndex: number; limitWatts: number }) =>
            setPowerControlManual(gpuIndex, limitWatts),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['powerControl'] });
            queryClient.invalidateQueries({ queryKey: ['system'] });
        },
    });

    const toggleDisableMutation = useMutation({
        mutationFn: (gpuId: number) => toggleGpuDisabled(gpuId),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['schedulerConfig'] });
        },
    });

    const currentLimits = powerControlData?.data.limits ?? {};
    const gpuOverrides = schedulerConfigData?.data?.overrides ?? {};
    const gpus = systemData?.data.gpus ?? [];

    if (gpus.length === 0) return null;

    return (
        <section className="mb-6 rounded-2xl border border-slate-800 bg-slate-900/70 p-4 shadow-2xl shadow-black/20">
            <div className="mb-4 flex items-center justify-between gap-3">
                <div>
                    <h2 className="text-lg font-semibold text-slate-100">GPU Power Controls</h2>
                    <p className="mt-1 text-sm text-slate-400">
                        Manual power caps and enable state for each GPU.
                    </p>
                </div>
            </div>

            <div className="grid gap-3 xl:grid-cols-2">
                {gpus.map((gpu) => (
                    <GpuPowerControlCard
                        key={gpu.index}
                        gpu={gpu}
                        currentLimit={currentLimits[gpu.index] ?? gpu.power_limit_w}
                        onSetLimit={(watts) => manualMutation.mutate({ gpuIndex: gpu.index, limitWatts: watts })}
                        isPending={manualMutation.isPending}
                        disabled={gpuOverrides[String(gpu.index)]?.disabled ?? false}
                        onToggleDisable={() => toggleDisableMutation.mutate(gpu.index)}
                    />
                ))}
            </div>
        </section>
    );
}

export function SystemResources() {
    const queryClient = useQueryClient();

    const { data: systemData } = useQuery({
        queryKey: ['system'],
        queryFn: fetchSystemStatus,
        enabled: false,
        staleTime: Infinity,
    });

    const { data: powerControlData } = useQuery({
        queryKey: ['powerControl'],
        queryFn: fetchPowerControl,
        enabled: false,
        staleTime: Infinity,
    });

    const manualMutation = useMutation({
        mutationFn: ({ gpuIndex, limitWatts }: { gpuIndex: number; limitWatts: number }) =>
            setPowerControlManual(gpuIndex, limitWatts),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['powerControl'] });
            queryClient.invalidateQueries({ queryKey: ['system'] });
        },
    });

    const { data: schedulerConfigData } = useQuery({
        queryKey: ['schedulerConfig'],
        queryFn: fetchSchedulerConfig,
        enabled: false,
        staleTime: Infinity,
    });

    const toggleDisableMutation = useMutation({
        mutationFn: (gpuId: number) => toggleGpuDisabled(gpuId),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['schedulerConfig'] });
        },
    });

    const gpuOverrides = schedulerConfigData?.data?.overrides ?? {};
    const currentLimits = powerControlData?.data.limits ?? {};
    const gpus = systemData?.data.gpus ?? [];
    const gpuError = systemData?.data.gpu_error ?? null;
    const cpu = systemData?.data.cpu;
    const ram = systemData?.data.ram;
    const cpuHistory = systemData?.data.cpu_history ?? [];
    const ramHistory = systemData?.data.ram_history ?? [];
    const totalGpuPowerDraw = gpus.reduce((sum, gpu) => sum + gpu.power_draw_w, 0);
    const totalGpuPowerCap = gpus.reduce((sum, gpu) => sum + (currentLimits[gpu.index] ?? gpu.power_limit_w), 0);
    const totalObservedPower = totalGpuPowerDraw + (cpu?.power_watts ?? 0);

    if (!cpu && !ram && gpus.length === 0) {
        return <div className="animate-pulse h-32 bg-slate-800 rounded-xl mb-8 opactiy-50" />;
    }

    return (
        <>
            {(cpu || ram) && (
                <section className="mb-8">
                    <h2 className="text-xl font-semibold text-slate-200 mb-4">System Overview</h2>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                        {cpu && <CPUCard cpu={cpu} history={cpuHistory} />}
                        {ram && <RAMCard ram={ram} history={ramHistory} />}
                    </div>
                </section>
            )}

            <section className="mb-8">
                <div className="flex items-center justify-between mb-4">
                    <h2 className="text-xl font-semibold text-slate-200">GPU Status</h2>
                    {gpus.length > 0 && (
                        <div className="flex items-center gap-3">
                            <span
                                className="text-sm text-slate-400 cursor-help"
                                title={`GPU: ${totalGpuPowerDraw.toFixed(0)}W${cpu?.power_watts != null ? ` + CPU: ${cpu.power_watts.toFixed(0)}W` : ''}`}
                            >
                                {cpu?.power_watts != null
                                    ? `Total: ${totalObservedPower.toFixed(0)}W now / ${totalGpuPowerCap.toFixed(0)}W GPU cap`
                                    : `GPU: ${totalGpuPowerDraw.toFixed(0)}W / ${totalGpuPowerCap.toFixed(0)}W cap`}
                            </span>
                        </div>
                    )}
                </div>

                <GPUSchedulerSettings gpus={gpus} />

                <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                    {gpus.map((gpu) => (
                        <GPUCard
                            key={gpu.index}
                            gpu={gpu}
                            currentLimit={currentLimits[gpu.index] ?? gpu.power_limit_w}
                            onSetLimit={(watts) => manualMutation.mutate({ gpuIndex: gpu.index, limitWatts: watts })}
                            isPending={manualMutation.isPending}
                            disabled={gpuOverrides[String(gpu.index)]?.disabled ?? false}
                            onToggleDisable={() => toggleDisableMutation.mutate(gpu.index)}
                        />
                    ))}
                    {gpus.length === 0 && (
                        <div className="col-span-full text-center py-8">
                            <div className="text-slate-400">GPU telemetry unavailable</div>
                            {gpuError && (
                                <div className="mt-2 text-xs text-amber-400">
                                    {gpuError}
                                </div>
                            )}
                        </div>
                    )}
                </div>
            </section>
        </>
    );
}
