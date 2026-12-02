import { useCallback, useEffect, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useFanControl, usePowerControl } from '../../lib/useControlState';
import {
    SHARED_FAN_CONTROL_QUERY_KEY,
    SHARED_POWER_CONTROL_QUERY_KEY,
} from '../infraTelemetryQueryKeys';
import {
    fetchFanControl,
    fetchPowerControl,
    setFanControl,
    setPowerControlManual,
    setPowerControlPreset,
} from '../../lib/api';
import { Button } from '../ui';
import { PowerControlGpuRow } from './PowerControlGpuRow';
import {
    type FanControlState,
    formatHardwareControlError,
    normalizeFanState,
    normalizePowerState,
    type PowerControlState,
} from './powerControlTypes';

export function PowerControlMenu() {
    const queryClient = useQueryClient();
    const [isOpen, setIsOpen] = useState(false);
    const [loading, setLoading] = useState<string | null>(null);
    const [state, setState] = useState<PowerControlState | null>(null);
    const [fanState, setFanState] = useState<FanControlState | null>(null);
    const [draftLimits, setDraftLimits] = useState<Record<string, number>>({});
    const [draftFanTargets, setDraftFanTargets] = useState<Record<string, number>>({});
    const [draftFanModes, setDraftFanModes] = useState<Record<string, 'auto' | 'manual'>>({});
    const [message, setMessage] = useState<string | null>(null);

    const { data: powerControlData } = usePowerControl(isOpen);
    const { data: fanControlData } = useFanControl(isOpen);

    const syncFanDrafts = useCallback((nextFanState: FanControlState) => {
        const nextTargets: Record<string, number> = {};
        const nextModes: Record<string, 'auto' | 'manual'> = {};
        Object.entries(nextFanState.gpus).forEach(([gpuKey, gpu]) => {
            const liveMode: 'auto' | 'manual' = gpu.mode === 'manual' ? 'manual' : 'auto';
            const fallbackTarget = liveMode === 'manual'
                ? (gpu.target_percent ?? gpu.profile_target_percent ?? gpu.min_percent ?? 35)
                : (gpu.current_percent ?? gpu.min_percent ?? 35);
            nextTargets[gpuKey] = Number(fallbackTarget);
            nextModes[gpuKey] = liveMode;
        });
        setDraftFanTargets(nextTargets);
        setDraftFanModes(nextModes);
    }, []);

    const syncPowerFromCache = useCallback((syncDrafts: boolean) => {
        const cached = queryClient.getQueryData<UntypedApiValue>(SHARED_POWER_CONTROL_QUERY_KEY);
        if (!cached?.data) return;
        const normalized = normalizePowerState(cached.data);
        setState(normalized);
        if (syncDrafts) {
            setDraftLimits(normalized.limits);
        }
    }, [queryClient]);

    const syncFanFromCache = useCallback((syncDrafts: boolean) => {
        const cached = queryClient.getQueryData<UntypedApiValue>(SHARED_FAN_CONTROL_QUERY_KEY);
        if (!cached?.data) return;
        const normalized = normalizeFanState(cached.data);
        setFanState(normalized);
        if (syncDrafts) {
            syncFanDrafts(normalized);
        }
    }, [queryClient, syncFanDrafts]);

    const refreshHardwareState = useCallback(async (syncDrafts: boolean) => {
        try {
            await Promise.all([
                queryClient.fetchQuery({ queryKey: SHARED_POWER_CONTROL_QUERY_KEY, queryFn: fetchPowerControl, staleTime: 0 }),
                queryClient.fetchQuery({ queryKey: SHARED_FAN_CONTROL_QUERY_KEY, queryFn: fetchFanControl, staleTime: 0 }),
            ]);
            syncPowerFromCache(syncDrafts);
            syncFanFromCache(syncDrafts);
        } catch (error) {
            console.error('Failed to refresh hardware control state:', error);
        }
    }, [queryClient, syncFanFromCache, syncPowerFromCache]);

    useEffect(() => {
        if (!powerControlData?.data) return;
        syncPowerFromCache(false);
    }, [powerControlData, queryClient, syncPowerFromCache]);

    useEffect(() => {
        if (!fanControlData?.data) return;
        syncFanFromCache(false);
    }, [fanControlData, queryClient, syncFanFromCache]);

    useEffect(() => {
        if (!isOpen) return;
        setMessage(null);
        syncPowerFromCache(true);
        syncFanFromCache(true);
        void refreshHardwareState(true);
    }, [isOpen, refreshHardwareState, syncFanFromCache, syncPowerFromCache]);

    const applyPowerControl = async (payload: Record<string, UntypedApiValue>, loadingKey: string) => {
        setLoading(loadingKey);
        setMessage(null);
        try {
            const response = payload.preset === 'eco' || payload.preset === 'stock'
                ? await setPowerControlPreset(payload.preset)
                : await setPowerControlManual(Number(payload.gpu_index), Number(payload.limit_watts));
            await queryClient.invalidateQueries({ queryKey: SHARED_POWER_CONTROL_QUERY_KEY });
            syncPowerFromCache(true);
            const ok = response.data?.success !== false;
            setMessage(`${ok ? '✓' : '✗'} ${response.data?.message || 'Updated power limits'}`);
        } catch (error) {
            setMessage(`✗ ${formatHardwareControlError(error)}`);
        } finally {
            setLoading(null);
        }
    };

    const applyFanControl = async (payload: Record<string, UntypedApiValue>, loadingKey: string) => {
        setLoading(loadingKey);
        setMessage(null);
        try {
            const response = await setFanControl(
                Number(payload.gpu_index),
                payload.mode,
                payload.target_percent != null ? Number(payload.target_percent) : undefined,
            );
            await queryClient.invalidateQueries({ queryKey: SHARED_FAN_CONTROL_QUERY_KEY });
            syncFanFromCache(true);
            const ok = response.data?.success !== false;
            setMessage(`${ok ? '✓' : '✗'} ${response.data?.message || 'Updated fan control'}`);
        } catch (error) {
            setMessage(`✗ ${formatHardwareControlError(error)}`);
        } finally {
            setLoading(null);
        }
    };

    const setPreset = async (preset: 'eco' | 'stock') => {
        await applyPowerControl({ preset }, `preset-${preset}`);
    };

    const setGpuLimit = async (gpuKey: string, watts: number, source: string) => {
        await applyPowerControl(
            { gpu_index: Number(gpuKey), limit_watts: watts },
            `${source}-${gpuKey}`,
        );
    };

    const commitSlider = async (gpuKey: string) => {
        if (!state) return;
        const current = Number(state.limits[gpuKey]);
        const draft = Number(draftLimits[gpuKey]);
        if (Number.isNaN(current) || Number.isNaN(draft) || current === draft) return;
        await setGpuLimit(gpuKey, draft, 'slider');
    };

    const setFanMode = async (gpuKey: string, mode: 'auto' | 'manual') => {
        const currentTarget = Number(
            draftFanTargets[gpuKey]
            ?? fanState?.gpus[gpuKey]?.target_percent
            ?? fanState?.gpus[gpuKey]?.profile_target_percent
            ?? 35,
        );
        setDraftFanModes((prev) => ({ ...prev, [gpuKey]: mode }));
        await applyFanControl(
            { gpu_index: Number(gpuKey), mode, target_percent: currentTarget },
            `fan-mode-${gpuKey}`,
        );
    };

    const commitFanSlider = async (gpuKey: string) => {
        const fan = fanState?.gpus[gpuKey];
        if (!fan) return;
        const draftTarget = Number(draftFanTargets[gpuKey]);
        if (Number.isNaN(draftTarget)) return;
        if (!fan.writable) {
            setMessage(`✗ Fan control is not writable on GPU ${gpuKey}`);
            return;
        }
        const effectiveMode = (fan.mode === 'manual' || fan.profile_mode === 'manual') ? 'manual' : 'auto';
        const current = Number(fan.target_percent ?? fan.profile_target_percent ?? draftTarget);
        if (effectiveMode === 'manual' && current === draftTarget) return;
        await applyFanControl(
            { gpu_index: Number(gpuKey), mode: 'manual', target_percent: draftTarget },
            `fan-slider-${gpuKey}`,
        );
    };

    const commitFanPreset = async (gpuKey: string, pct: number) => {
        const fan = fanState?.gpus[gpuKey];
        if (!fan) return;
        if (!fan.writable) {
            setMessage(`✗ Fan control is not writable on GPU ${gpuKey}`);
            return;
        }
        const fanMin = Number(fan.min_percent ?? 30);
        const fanMax = Number(fan.max_percent ?? 100);
        const clamped = Math.max(fanMin, Math.min(fanMax, pct));
        setDraftFanTargets((prev) => ({ ...prev, [gpuKey]: clamped }));
        setDraftFanModes((prev) => ({ ...prev, [gpuKey]: 'manual' }));
        await applyFanControl(
            { gpu_index: Number(gpuKey), mode: 'manual', target_percent: clamped },
            `fan-preset-${gpuKey}`,
        );
    };

    const rows = state
        ? Object.keys(state.hardware_limits).sort((a, b) => Number(a) - Number(b))
        : [];

    const anyFanManual = fanState
        ? Object.values(fanState.gpus).some((g) => g.mode === 'manual' || g.profile_mode === 'manual')
        : false;
    const fanBackend = fanState?.backend || 'unknown';
    const fanBackendLabel = fanBackend === 'coolercontrol' ? 'CoolerControl' : fanBackend;
    const coolerControlActive = fanBackend === 'coolercontrol';
    const controlsEnabled = Boolean(state?.enabled || anyFanManual);
    const buttonIndicatorClass = controlsEnabled ? 'bg-emerald-400' : 'bg-slate-600';
    const buttonClass = controlsEnabled
        ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40 hover:bg-emerald-500/25'
        : 'bg-slate-800 text-slate-300 border-slate-700 hover:border-slate-500';

    return (
        <div className="relative">
            <button
                type="button"
                onClick={() => setIsOpen(!isOpen)}
                className={`flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs font-semibold uppercase tracking-wider transition-all border ${buttonClass}`}
            >
                <div className={`w-2 h-2 rounded-full ${buttonIndicatorClass}`} />
                POWER LIMITS
            </button>

            {isOpen && (
                <>
                    <div className="fixed inset-0 z-40" data-bms-drag-scroll-ignore="true" onClick={() => setIsOpen(false)} />
                    <div
                        className="fixed right-2 top-12 w-[min(1060px,calc(100vw-1rem))] max-h-[calc(100vh-4rem)] overflow-y-auto bg-slate-800 border border-slate-700 rounded-lg shadow-xl z-50 p-3 space-y-3"
                        data-bms-drag-scroll-ignore="true"
                    >
                        <div className="flex items-center justify-between border-b border-slate-700 pb-2">
                            <div>
                                <p className="text-xs font-semibold text-slate-300 uppercase tracking-wider">GPU Hardware Controls</p>
                                <p className="text-[11px] text-slate-400 leading-4">
                                    {state
                                        ? `${state.total_current_watts}W current / ${state.total_max_watts}W max`
                                        : 'Loading...'}
                                    {fanState ? ` | Fan backend: ${fanBackendLabel}` : ''}
                                    {fanState && !fanState.supported ? ` | Fan control unavailable: ${fanState.message || 'unsupported'}` : ''}
                                </p>
                            </div>
                            <div className="flex items-center gap-2">
                                <Button
                                    variant="outline"
                                    size="xs"
                                    onClick={() => {
                                        void refreshHardwareState(true);
                                    }}
                                    disabled={loading !== null}
                                    className="h-auto px-2 py-1 border-slate-600 text-slate-300 hover:bg-slate-700"
                                >
                                    Refresh
                                </Button>
                                <Button
                                    variant="outline"
                                    size="xs"
                                    onClick={() => void setPreset('eco')}
                                    disabled={loading !== null}
                                    className="h-auto px-2.5 py-1 border-emerald-500/40 text-emerald-300 hover:bg-emerald-500/20"
                                >
                                    Eco All
                                </Button>
                                <Button
                                    variant="outline"
                                    size="xs"
                                    onClick={() => void setPreset('stock')}
                                    disabled={loading !== null}
                                    className="h-auto px-2.5 py-1 border-slate-500/50 text-slate-200 hover:bg-slate-700"
                                >
                                    Stock All
                                </Button>
                            </div>
                        </div>

                        {coolerControlActive && (
                            <div className="rounded border border-cyan-500/40 bg-cyan-500/10 px-2 py-1.5 text-[11px] text-cyan-100">
                                <span className="font-semibold text-cyan-200">CoolerControl active.</span>{' '}
                                Per-GPU channel control.
                                {fanState?.available_modes?.length ? (
                                    <span className="text-cyan-200"> Modes available: {fanState.available_modes.join(', ')}</span>
                                ) : null}
                            </div>
                        )}

                        <div className="grid grid-cols-[2fr_1.1fr_1.8fr_3.2fr_3.6fr] gap-2 px-1 text-[11px] uppercase tracking-wider text-slate-400">
                            <div>GPU</div>
                            <div>Power</div>
                            <div>Power Quick</div>
                            <div>Power Slider (stock marker shown as |)</div>
                            <div>Fan Control</div>
                        </div>

                        <div className="max-h-[420px] overflow-auto space-y-2 pr-1">
                            {rows.map((gpuKey) => {
                                const hw = state?.hardware_limits[gpuKey];
                                if (!hw) return null;
                                const fan = fanState?.gpus[gpuKey];
                                const currentW = Number(draftLimits[gpuKey] ?? state?.limits[gpuKey] ?? Number(hw.default));
                                const fanMode = draftFanModes[gpuKey] || (fan?.mode === 'manual' ? 'manual' : 'auto');
                                const fanTarget = Number(
                                    draftFanTargets[gpuKey]
                                    ?? fan?.target_percent
                                    ?? fan?.profile_target_percent
                                    ?? 35,
                                );
                                return (
                                    <PowerControlGpuRow
                                        key={gpuKey}
                                        gpuKey={gpuKey}
                                        hw={hw}
                                        currentW={currentW}
                                        fanState={fanState}
                                        fan={fan}
                                        fanMode={fanMode}
                                        fanTarget={fanTarget}
                                        loading={loading}
                                        coolerControlActive={coolerControlActive}
                                        onDraftLimitChange={(key, next) => setDraftLimits((prev) => ({ ...prev, [key]: next }))}
                                        onCommitSlider={(key) => void commitSlider(key)}
                                        onSetGpuLimit={(key, watts, source) => void setGpuLimit(key, watts, source)}
                                        onSetFanMode={(key, mode) => void setFanMode(key, mode)}
                                        onDraftFanChange={(key, next) => {
                                            setDraftFanTargets((prev) => ({ ...prev, [key]: next }));
                                            setDraftFanModes((prev) => ({ ...prev, [key]: 'manual' }));
                                        }}
                                        onCommitFanSlider={(key) => void commitFanSlider(key)}
                                        onCommitFanPreset={(key, pct) => void commitFanPreset(key, pct)}
                                    />
                                );
                            })}
                        </div>

                        {message && (
                            <div className={`text-xs ${message.startsWith('✗') ? 'text-rose-300' : 'text-emerald-300'}`}>
                                {message}
                            </div>
                        )}
                    </div>
                </>
            )}
        </div>
    );
}
