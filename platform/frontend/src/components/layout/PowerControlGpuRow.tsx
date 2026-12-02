import { Button } from '../ui';
import type { FanControlState, HardwarePowerLimits, PerGpuFanStatus } from './powerControlTypes';

export interface PowerControlGpuRowProps {
    gpuKey: string;
    hw: HardwarePowerLimits;
    currentW: number;
    fanState: FanControlState | null;
    fan: PerGpuFanStatus | undefined;
    fanMode: 'auto' | 'manual';
    fanTarget: number;
    loading: string | null;
    coolerControlActive: boolean;
    onDraftLimitChange: (gpuKey: string, watts: number) => void;
    onCommitSlider: (gpuKey: string) => void;
    onSetGpuLimit: (gpuKey: string, watts: number, source: string) => void;
    onSetFanMode: (gpuKey: string, mode: 'auto' | 'manual') => void;
    onDraftFanChange: (gpuKey: string, pct: number) => void;
    onCommitFanSlider: (gpuKey: string) => void;
    onCommitFanPreset: (gpuKey: string, pct: number) => void;
}

export function PowerControlGpuRow({
    gpuKey,
    hw,
    currentW,
    fanState,
    fan,
    fanMode,
    fanTarget,
    loading,
    coolerControlActive,
    onDraftLimitChange,
    onCommitSlider,
    onSetGpuLimit,
    onSetFanMode,
    onDraftFanChange,
    onCommitFanSlider,
    onCommitFanPreset,
}: PowerControlGpuRowProps) {
    const minW = Number(hw.min);
    const maxW = Number(hw.max);
    const defaultW = Number(hw.default);
    const ecoW = Number(hw.eco);
    const range = Math.max(1, maxW - minW);
    const currentPct = Math.round(((currentW - minW) / range) * 100);
    const stockPct = ((defaultW - minW) / range) * 100;
    const isPowerLoading = Boolean(loading?.endsWith(`-${gpuKey}`) && !loading.startsWith('fan-'));
    const fanMin = Number(fan?.min_percent ?? 30);
    const fanMax = Number(fan?.max_percent ?? 100);
    const fanCurrent = fan?.current_percent != null ? `${fan.current_percent}%` : 'n/a';
    const fanRpm = fan?.current_rpm != null ? `${fan.current_rpm} rpm` : 'n/a';
    const isFanLoading = Boolean(loading?.startsWith('fan-') && loading?.endsWith(`-${gpuKey}`));
    const isGlobalPowerLoading = Boolean(loading?.startsWith('preset-'));
    const disablePowerControls = isPowerLoading || isGlobalPowerLoading;
    const disableFanControls = isFanLoading;

    return (
        <div className="grid grid-cols-[2fr_1.1fr_1.8fr_3.2fr_3.6fr] gap-2 items-center bg-slate-900/60 border border-slate-700 rounded-lg px-2 py-2">
            <div className="text-sm text-slate-200">
                <span className="text-slate-400 mr-2">GPU {gpuKey}</span>
                <span className="text-slate-200">| {hw.name || `GPU ${gpuKey}`}</span>
            </div>

            <div className="text-sm text-slate-100">
                {currentW}W <span className="text-slate-400">({currentPct}%)</span>
            </div>

            <div className="flex items-center gap-1">
                <Button
                    variant="outline"
                    size="xs"
                    onClick={() => onSetGpuLimit(gpuKey, minW, 'quick-min')}
                    disabled={disablePowerControls}
                    className="h-auto px-1.5 py-0.5 text-[11px] border-slate-600 text-slate-300 hover:bg-slate-700"
                >
                    Min
                </Button>
                <Button
                    variant="outline"
                    size="xs"
                    onClick={() => onSetGpuLimit(gpuKey, ecoW, 'quick-eco')}
                    disabled={disablePowerControls}
                    className="h-auto px-1.5 py-0.5 text-[11px] border-emerald-500/40 text-emerald-300 hover:bg-emerald-500/15"
                >
                    Eco
                </Button>
                <Button
                    variant="outline"
                    size="xs"
                    onClick={() => onSetGpuLimit(gpuKey, defaultW, 'quick-stock')}
                    disabled={disablePowerControls}
                    className="h-auto px-1.5 py-0.5 text-[11px] border-slate-500/50 text-slate-200 hover:bg-slate-700"
                >
                    Stock
                </Button>
                <Button
                    variant="outline"
                    size="xs"
                    onClick={() => onSetGpuLimit(gpuKey, maxW, 'quick-max')}
                    disabled={disablePowerControls}
                    className="h-auto px-1.5 py-0.5 text-[11px] border-amber-500/40 text-amber-300 hover:bg-amber-500/15"
                >
                    Max
                </Button>
            </div>

            <div className="space-y-1">
                <div className="relative">
                    <div
                        className="absolute inset-y-0 pointer-events-none"
                        style={{ left: `${Math.max(0, Math.min(100, stockPct))}%` }}
                    >
                        <div className="h-full w-px bg-slate-300/80" />
                    </div>
                    <input
                        type="range"
                        min={minW}
                        max={maxW}
                        step={1}
                        value={currentW}
                        onChange={(e) => onDraftLimitChange(gpuKey, Number(e.target.value))}
                        onMouseUp={() => onCommitSlider(gpuKey)}
                        onTouchEnd={() => onCommitSlider(gpuKey)}
                        onKeyUp={(e) => {
                            if (e.key === 'Enter') {
                                onCommitSlider(gpuKey);
                            }
                        }}
                        disabled={disablePowerControls}
                        className="w-full accent-cyan-400 disabled:opacity-50"
                    />
                </div>
                <div className="flex items-center justify-between text-[11px] text-slate-500">
                    <span>{minW}W</span>
                    <span>Stock {defaultW}W</span>
                    <span>{maxW}W</span>
                </div>
                {isPowerLoading && (
                    <div className="text-[11px] text-cyan-300">Applying...</div>
                )}
            </div>

            <div className="space-y-1">
                {!fanState?.supported || !fan ? (
                    <div className="text-[11px] text-slate-500">
                        {fanState?.message || 'Fan control unavailable'}
                    </div>
                ) : (
                    <>
                        <div className="flex items-center gap-1 flex-wrap">
                            <Button
                                variant="outline"
                                size="xs"
                                onClick={() => onSetFanMode(gpuKey, 'auto')}
                                disabled={disableFanControls || !fan.writable}
                                className={`h-auto px-1.5 py-0.5 text-[11px] ${fanMode === 'auto' ? 'border-emerald-500/50 text-emerald-300 bg-emerald-500/15 hover:bg-emerald-500/20' : 'border-slate-600 text-slate-300 hover:bg-slate-700'}`}
                            >
                                Auto
                            </Button>
                            <Button
                                variant="outline"
                                size="xs"
                                onClick={() => onSetFanMode(gpuKey, 'manual')}
                                disabled={disableFanControls || !fan.writable}
                                className={`h-auto px-1.5 py-0.5 text-[11px] ${fanMode === 'manual' ? 'border-amber-500/50 text-amber-300 bg-amber-500/15 hover:bg-amber-500/20' : 'border-slate-600 text-slate-300 hover:bg-slate-700'}`}
                            >
                                Manual
                            </Button>
                            <span className="border-l border-slate-600 h-4 mx-0.5" />
                            {[25, 50, 75].map((pct) => (
                                <Button
                                    key={pct}
                                    variant="outline"
                                    size="xs"
                                    onClick={() => onCommitFanPreset(gpuKey, pct)}
                                    disabled={disableFanControls || !fan.writable}
                                    className="h-auto px-1.5 py-0.5 text-[11px] border-slate-600 text-slate-300 hover:bg-slate-700"
                                >
                                    {pct}%
                                </Button>
                            ))}
                            <span className="text-[11px] text-slate-500 ml-1">
                                now {fanCurrent} ({fanRpm})
                            </span>
                        </div>

                        <input
                            type="range"
                            min={fanMin}
                            max={fanMax}
                            step={1}
                            value={fanTarget}
                            disabled={disableFanControls}
                            onChange={(e) => onDraftFanChange(gpuKey, Number(e.target.value))}
                            onMouseUp={() => onCommitFanSlider(gpuKey)}
                            onTouchEnd={() => onCommitFanSlider(gpuKey)}
                            onKeyUp={(e) => {
                                if (e.key === 'Enter') onCommitFanSlider(gpuKey);
                            }}
                            className="w-full accent-amber-400 disabled:opacity-50"
                        />
                        <div className="flex items-center justify-between text-[11px] text-slate-500">
                            <span>{fanMin}%</span>
                            <span>target {fanTarget}%</span>
                            <span>{fanMax}%</span>
                        </div>
                        {coolerControlActive ? (
                            <div className="text-[10px] text-cyan-300/90">
                                CoolerControl channels: {fan.fan_targets && fan.fan_targets.length > 0 ? fan.fan_targets.join(',') : 'none'}
                            </div>
                        ) : (
                            <div className="text-[10px] text-slate-500">
                                map gpu:{fan.settings_gpu_target != null ? fan.settings_gpu_target : 'n/a'} fans:{fan.fan_targets && fan.fan_targets.length > 0 ? fan.fan_targets.join(',') : 'none'} ({fan.mapping_source || 'n/a'})
                            </div>
                        )}
                        {fan.warning && (
                            <div className="text-[11px] text-amber-300">{fan.warning}</div>
                        )}
                        {isFanLoading && (
                            <div className="text-[11px] text-amber-300">Applying...</div>
                        )}
                    </>
                )}
            </div>
        </div>
    );
}
