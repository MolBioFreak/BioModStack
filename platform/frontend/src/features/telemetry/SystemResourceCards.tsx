import { useState } from 'react';
import type { GPUStatus, CPUStatus, RAMStatus } from '../../lib/api';

function Sparkline({ data, color, height = 24 }: { data: number[]; color: string; height?: number }) {
    if (data.length < 2) return null;

    const width = 100;
    const max = Math.max(...data, 100);
    const min = Math.min(...data, 0);
    const range = max - min || 1;

    const points = data.map((value, i) => {
        const x = (i / (data.length - 1)) * width;
        const y = height - ((value - min) / range) * height;
        return `${x},${y}`;
    }).join(' ');

    const colorMap: Record<string, string> = {
        green: '#22c55e',
        purple: '#a855f7',
        blue: '#3b82f6',
        yellow: '#eab308'
    };

    return (
        <svg width="100%" height={height} viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none">
            <polyline
                fill="none"
                stroke={colorMap[color] || color}
                strokeWidth="1.5"
                points={points}
            />
        </svg>
    );
}

export function CPUCard({ cpu, history }: { cpu: CPUStatus; history: number[] }) {
    return (
        <div className="bg-slate-800/50 backdrop-blur-sm border border-slate-700 rounded-xl p-5">
            <div className="flex items-center justify-between mb-3">
                <span className="text-sm text-slate-400">CPU</span>
                <div className="flex gap-2">
                    {cpu.power_watts !== null && (
                        <span className="px-2 py-1 rounded-full text-xs font-medium bg-orange-500/20 text-orange-400">
                            {cpu.power_watts.toFixed(0)}W
                        </span>
                    )}
                    {cpu.temperature !== null && (
                        <span className={`px-2 py-1 rounded-full text-xs font-medium ${cpu.temperature > 80 ? 'bg-red-500/20 text-red-400' :
                            cpu.temperature > 60 ? 'bg-yellow-500/20 text-yellow-400' :
                                'bg-blue-500/20 text-blue-400'
                            }`}>
                            {cpu.temperature.toFixed(0)}°C
                        </span>
                    )}
                    <span className={`px-2 py-1 rounded-full text-xs font-medium ${cpu.utilization > 80 ? 'bg-red-500/20 text-red-400' : cpu.utilization > 50 ? 'bg-yellow-500/20 text-yellow-400' : 'bg-green-500/20 text-green-400'}`}>
                        {cpu.utilization.toFixed(1)}%
                    </span>
                </div>
            </div>
            <h3 className="text-sm font-medium text-white truncate mb-3">{cpu.name}</h3>

            <div className="grid grid-cols-2 gap-3 text-xs">
                <div>
                    <span className="text-slate-400">Cores:</span>
                    <span className="text-slate-200 ml-1">{cpu.cores_physical}P / {cpu.cores_logical}T</span>
                </div>
                <div>
                    <span className="text-slate-400">Freq:</span>
                    <span className="text-slate-200 ml-1">{cpu.frequency_current_mhz.toFixed(0)} MHz</span>
                </div>
            </div>

            {/* CPU Load Sparkline */}
            {history.length > 1 && (
                <div className="mt-3">
                    <Sparkline data={history} color="green" height={24} />
                </div>
            )}

            {/* Per-core utilization mini bars */}
            <div className="mt-3 flex gap-0.5">
                {cpu.per_core_utilization.slice(0, 24).map((util, i) => (
                    <div
                        key={i}
                        className="flex-1 bg-slate-700 rounded-sm h-3 overflow-hidden"
                        title={`Core ${i}: ${util.toFixed(0)}%`}
                    >
                        <div
                            className={`h-full transition-all ${util > 80 ? 'bg-red-500' : util > 50 ? 'bg-yellow-500' : 'bg-green-500'}`}
                            style={{ height: `${util}%` }}
                        />
                    </div>
                ))}
            </div>
        </div>
    );
}

export function RAMCard({ ram, history }: { ram: RAMStatus; history: number[] }) {
    return (
        <div className="bg-slate-800/50 backdrop-blur-sm border border-slate-700 rounded-xl p-5">
            <div className="flex items-center justify-between mb-3">
                <span className="text-sm text-slate-400">Memory</span>
                <div className="flex gap-2">
                    {ram.swap_percent > 0 && (
                        <span className="px-2 py-1 rounded-full text-xs font-medium bg-orange-500/20 text-orange-400">
                            Swap: {ram.swap_percent.toFixed(0)}%
                        </span>
                    )}
                    <span className={`px-2 py-1 rounded-full text-xs font-medium ${ram.utilization > 90 ? 'bg-red-500/20 text-red-400' : ram.utilization > 70 ? 'bg-yellow-500/20 text-yellow-400' : 'bg-green-500/20 text-green-400'}`}>
                        {ram.utilization.toFixed(1)}%
                    </span>
                </div>
            </div>

            <div className="grid grid-cols-3 gap-2 text-center mb-3">
                <div>
                    <div className="text-lg font-semibold text-white">{ram.used_gb}</div>
                    <div className="text-xs text-slate-400">Used GB</div>
                </div>
                <div>
                    <div className="text-lg font-semibold text-green-400">{ram.available_gb}</div>
                    <div className="text-xs text-slate-400">Free GB</div>
                </div>
                <div>
                    <div className="text-lg font-semibold text-slate-300">{ram.total_gb}</div>
                    <div className="text-xs text-slate-400">Total GB</div>
                </div>
            </div>

            {/* RAM Usage Sparkline */}
            {history.length > 1 && (
                <div className="mb-3">
                    <Sparkline data={history} color="purple" height={24} />
                </div>
            )}

            <div className="w-full bg-slate-700 rounded-full h-3">
                <div
                    className={`h-3 rounded-full transition-all ${ram.utilization > 90 ? 'bg-red-500' : ram.utilization > 70 ? 'bg-yellow-500' : 'bg-green-500'}`}
                    style={{ width: `${ram.utilization}%` }}
                />
            </div>
        </div>
    );
}

export function GPUCard({ gpu, currentLimit, onSetLimit, isPending, disabled, onToggleDisable }: {
    gpu: GPUStatus;
    currentLimit: number;
    onSetLimit: (watts: number) => void;
    isPending: boolean;
    disabled: boolean;
    onToggleDisable: () => void;
}) {
    const [inputValue, setInputValue] = useState(String(Math.round(currentLimit)));
    const memoryPercent = (gpu.memory_used_mb / gpu.memory_total_mb) * 100;
    const powerPercent = currentLimit > 0 ? (gpu.power_draw_w / currentLimit) * 100 : 0;
    const visibleProcessLimit = gpu.processes.length > 2 ? 5 : 2;

    const handleApply = () => {
        const watts = parseInt(inputValue, 10);
        if (!isNaN(watts) && watts >= gpu.min_power_watts && watts <= gpu.max_power_watts) {
            onSetLimit(watts);
        }
    };

    const handleIncrement = () => {
        const current = parseInt(inputValue, 10) || currentLimit;
        const newVal = Math.min(current + 5, gpu.max_power_watts);
        setInputValue(String(newVal));
    };

    const handleDecrement = () => {
        const current = parseInt(inputValue, 10) || currentLimit;
        const newVal = Math.max(current - 5, gpu.min_power_watts);
        setInputValue(String(newVal));
    };

    const isOutOfRange = (() => {
        const v = parseInt(inputValue, 10);
        return !isNaN(v) && (v < gpu.min_power_watts || v > gpu.max_power_watts);
    })();

    const isDirty = parseInt(inputValue, 10) !== currentLimit;

    return (
        <div className={`bg-slate-800/50 backdrop-blur-sm border rounded-lg p-3 transition-all duration-300 ${disabled ? 'border-red-500/50 opacity-60' : 'border-slate-700 hover:border-accent/50'
            }`}>
            {/* Header - compact */}
            <div className="flex items-center justify-between mb-1">
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-500">GPU {gpu.index}</span>
                    <span className="text-sm font-medium text-white truncate">{gpu.name}</span>
                    {disabled && (
                        <span className="px-1.5 py-0.5 rounded text-xs font-medium bg-red-500/20 text-red-400">
                            Disabled
                        </span>
                    )}
                </div>
                <div className="flex items-center gap-2">
                    <button
                        onClick={onToggleDisable}
                        className={`px-2 py-0.5 rounded text-xs font-medium transition-colors ${disabled
                            ? 'bg-green-500/20 text-green-400 hover:bg-green-500/30'
                            : 'bg-red-500/20 text-red-400 hover:bg-red-500/30'
                            }`}
                        title={disabled ? 'Enable GPU for inference' : 'Disable GPU from inference'}
                    >
                        {disabled ? 'Enable' : 'Disable'}
                    </button>
                    <span
                        className={`px-1.5 py-0.5 rounded text-xs font-medium ${gpu.utilization > 80
                            ? 'bg-green-500/20 text-green-400'
                            : gpu.utilization > 20
                                ? 'bg-yellow-500/20 text-yellow-400'
                                : 'bg-slate-500/20 text-slate-400'
                            }`}
                    >
                        {gpu.utilization}%
                    </span>
                </div>
            </div>

            {/* Stats Row - inline compact */}
            <div className="flex items-center gap-3 text-xs mb-2">
                <span className={`${gpu.temperature > 80 ? 'text-red-400' : gpu.temperature > 60 ? 'text-yellow-400' : 'text-green-400'}`}>
                    {gpu.temperature}°C
                </span>
                <span className="text-blue-400">{gpu.fan_speed}% Fan</span>
                <span className="text-accent">{gpu.clock_graphics_mhz}MHz</span>
            </div>

            {/* VRAM Bar - compact */}
            <div className="mb-2">
                <div className="flex justify-between text-xs text-slate-500 mb-0.5">
                    <span>VRAM</span>
                    <span>{((gpu.memory_used_mb + gpu.reserved_memory_mb) / 1024).toFixed(1)}/{(gpu.memory_total_mb / 1024).toFixed(0)}GB</span>
                </div>
                <div className="w-full bg-slate-700 rounded-full h-1.5 relative overflow-hidden">
                    <div
                        className="absolute top-0 left-0 h-full bg-gradient-to-r from-blue-500 to-accent rounded-full transition-all z-20"
                        style={{ width: `${memoryPercent}%` }}
                    />
                    {gpu.reserved_memory_mb > 0 && (
                        <div
                            className="absolute top-0 h-full bg-orange-500/30 z-10"
                            style={{ left: `${memoryPercent}%`, width: `${(gpu.reserved_memory_mb / gpu.memory_total_mb) * 100}%` }}
                        />
                    )}
                </div>
            </div>

            {/* Power Row - inline compact */}
            <div className="flex items-center justify-between text-xs">
                <div className="flex items-center gap-2">
                    <span className="text-orange-400 font-medium">{gpu.power_draw_w}W</span>
                    <div className="w-16 bg-slate-700 rounded-full h-1">
                        <div
                            className={`h-1 rounded-full ${powerPercent > 90 ? 'bg-red-500' : powerPercent > 70 ? 'bg-yellow-500' : 'bg-orange-500'}`}
                            style={{ width: `${Math.min(powerPercent, 100)}%` }}
                        />
                    </div>
                </div>
                <div className="flex items-center gap-1">
                    <button onClick={handleDecrement} className="w-5 h-5 flex items-center justify-center bg-slate-700 hover:bg-slate-600 rounded text-slate-300 text-xs">−</button>
                    <input
                        type="text"
                        inputMode="numeric"
                        pattern="[0-9]*"
                        value={inputValue}
                        onChange={(e) => setInputValue(e.target.value.replace(/[^0-9]/g, ''))}
                        className={`w-12 px-1 py-0.5 bg-slate-700 border rounded text-white text-xs text-center ${isOutOfRange ? 'border-red-500' : isDirty ? 'border-yellow-500' : 'border-slate-600'}`}
                    />
                    <button onClick={handleIncrement} className="w-5 h-5 flex items-center justify-center bg-slate-700 hover:bg-slate-600 rounded text-slate-300 text-xs">+</button>
                    {isDirty && (
                        <button
                            onClick={handleApply}
                            disabled={isPending || isOutOfRange}
                            className="px-2 py-0.5 bg-blue-500/20 text-blue-400 hover:bg-blue-500/30 rounded text-xs disabled:opacity-50"
                        >
                            ✓
                        </button>
                    )}
                </div>
            </div>

            {/* Processes - minimal */}
            {gpu.processes.length > 0 && (
                <div className="border-t border-slate-700/50 pt-1.5 mt-2 text-xs text-slate-400">
                    {gpu.processes.slice(0, visibleProcessLimit).map((proc) => (
                        <div key={proc.pid} className="flex justify-between truncate">
                            <span className="truncate max-w-[70%]">{proc.name}</span>
                            <span className="text-slate-500">{proc.memory_mb}MB</span>
                        </div>
                    ))}
                    {gpu.processes.length > visibleProcessLimit && (
                        <span className="text-slate-500">+{gpu.processes.length - visibleProcessLimit} more</span>
                    )}
                </div>
            )}
        </div>
    );
}

export function GpuPowerControlCard({
    gpu,
    currentLimit,
    onSetLimit,
    isPending,
    disabled,
    onToggleDisable,
}: {
    gpu: GPUStatus;
    currentLimit: number;
    onSetLimit: (watts: number) => void;
    isPending: boolean;
    disabled: boolean;
    onToggleDisable: () => void;
}) {
    const [inputValue, setInputValue] = useState(String(Math.round(currentLimit)));
    const powerPercent = currentLimit > 0 ? (gpu.power_draw_w / currentLimit) * 100 : 0;

    const handleApply = () => {
        const watts = parseInt(inputValue, 10);
        if (!Number.isNaN(watts) && watts >= gpu.min_power_watts && watts <= gpu.max_power_watts) {
            onSetLimit(watts);
        }
    };

    const handleIncrement = () => {
        const current = parseInt(inputValue, 10) || currentLimit;
        setInputValue(String(Math.min(current + 5, gpu.max_power_watts)));
    };

    const handleDecrement = () => {
        const current = parseInt(inputValue, 10) || currentLimit;
        setInputValue(String(Math.max(current - 5, gpu.min_power_watts)));
    };

    const parsedValue = parseInt(inputValue, 10);
    const isOutOfRange = !Number.isNaN(parsedValue) && (parsedValue < gpu.min_power_watts || parsedValue > gpu.max_power_watts);
    const isDirty = parsedValue !== currentLimit;

    return (
        <div className={`rounded-xl border bg-slate-900/80 p-3 transition-colors ${disabled ? 'border-red-500/40' : 'border-slate-800 hover:border-accent/40'}`}>
            <div className="mb-2 flex items-center justify-between gap-3">
                <div className="min-w-0">
                    <div className="truncate text-sm font-medium text-slate-100">{gpu.name}</div>
                    <div className="mt-1 flex items-center gap-2 text-xs text-slate-500">
                        <span>{gpu.power_draw_w.toFixed(1)}W draw</span>
                        <span>{currentLimit}W cap</span>
                    </div>
                </div>
                <button
                    onClick={onToggleDisable}
                    className={`rounded px-2 py-1 text-xs font-medium transition-colors ${disabled ? 'bg-green-500/20 text-green-400 hover:bg-green-500/30' : 'bg-red-500/20 text-red-400 hover:bg-red-500/30'}`}
                    title={disabled ? 'Enable GPU for inference' : 'Disable GPU from inference'}
                >
                    {disabled ? 'Enable' : 'Disable'}
                </button>
            </div>

            <div className="mb-3 h-1.5 rounded-full bg-slate-800">
                <div
                    className={`h-1.5 rounded-full ${powerPercent > 90 ? 'bg-red-500' : powerPercent > 70 ? 'bg-yellow-500' : 'bg-orange-500'}`}
                    style={{ width: `${Math.min(powerPercent, 100)}%` }}
                />
            </div>

            <div className="flex items-center gap-1.5">
                <button onClick={handleDecrement} className="h-7 w-7 rounded bg-slate-800 text-sm text-slate-300 hover:bg-slate-700">−</button>
                <input
                    type="text"
                    inputMode="numeric"
                    pattern="[0-9]*"
                    value={inputValue}
                    onChange={(e) => setInputValue(e.target.value.replace(/[^0-9]/g, ''))}
                    className={`w-16 rounded border bg-slate-800 px-2 py-1.5 text-center text-sm text-slate-100 ${isOutOfRange ? 'border-red-500' : isDirty ? 'border-yellow-500' : 'border-slate-700'}`}
                />
                <button onClick={handleIncrement} className="h-7 w-7 rounded bg-slate-800 text-sm text-slate-300 hover:bg-slate-700">+</button>
                <span className="ml-1 text-xs text-slate-500">W</span>
                {isDirty && (
                    <button
                        onClick={handleApply}
                        disabled={isPending || isOutOfRange}
                        className="ml-auto rounded bg-accent/15 px-2.5 py-1.5 text-xs font-medium text-accent hover:bg-accent/25 disabled:opacity-50"
                    >
                        Apply
                    </button>
                )}
            </div>
        </div>
    );
}
