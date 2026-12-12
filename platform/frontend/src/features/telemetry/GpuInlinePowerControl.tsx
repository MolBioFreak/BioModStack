import { useEffect, useState, type CSSProperties } from 'react';
import type { GPUStatus, PerGpuFanStatus } from '../../lib/api';
import {
    formatGpuProcessMemory,
    getEffectiveFanMode,
    getEffectiveFanTarget,
} from './infraTelemetryHelpers';

export function GpuProcessList({ gpu, compact = false }: { gpu: GPUStatus; compact?: boolean }) {
    const processes = [...gpu.processes].sort((a, b) => b.memory_mb - a.memory_mb);

    if (processes.length === 0) {
        return compact ? null : (
            <div className="mb-4 rounded-xl border border-dashed border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] px-3 py-3 text-sm text-[var(--text-muted)]">
                No active GPU processes.
            </div>
        );
    }

    if (compact) {
        return (
            <div className="mb-2.5 flex flex-wrap items-center gap-1.5 rounded-xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] px-2.5 py-2">
                <span className="text-[10px] font-semibold uppercase tracking-[0.16em] text-[var(--text-muted)]">
                    Processes
                </span>
                {processes.map((process) => (
                    <div
                        key={`${process.pid}-${process.name}`}
                        className="inline-flex min-w-0 items-center gap-1.5 rounded-lg border border-[var(--border-primary)] bg-[var(--surface-control-strong,var(--bg-tertiary))]/70 px-2 py-1"
                    >
                        <span className="max-w-[170px] truncate text-[11px] font-medium text-[var(--text-primary)]">
                            {process.name}
                        </span>
                        <span className="inline-flex min-w-[3.1rem] items-center justify-center rounded-md border border-accent/20 bg-accent/10 px-1.5 py-0.5 text-center text-[10px] font-medium text-accent">
                            {formatGpuProcessMemory(process.memory_mb)}
                        </span>
                    </div>
                ))}
            </div>
        );
    }

    return (
        <div className="mb-4">
            <div className="mb-2 flex items-center justify-between">
                <div className="text-xs font-semibold uppercase text-[var(--text-muted)]" style={{ letterSpacing: '0.16em' }}>
                    Active Processes
                </div>
                <div className="inline-flex min-w-[2rem] items-center justify-center rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs font-medium text-[var(--text-secondary)]">
                    {processes.length}
                </div>
            </div>
            <div className={`flex flex-wrap ${compact ? 'gap-1.5' : 'gap-2'}`}>
                {processes.map((process) => (
                    <div
                        key={`${process.pid}-${process.name}`}
                        className={`flex-1 rounded-xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] ${compact ? 'min-w-[135px] px-2.5 py-2' : 'min-w-[180px] px-3 py-3'}`}
                    >
                        <div className="flex items-start justify-between gap-3">
                            <div className="min-w-0">
                                <div className={`truncate font-medium text-[var(--text-primary)] ${compact ? 'text-xs' : 'text-sm'}`}>{process.name}</div>
                            </div>
                            <div className={`inline-flex min-w-[3.25rem] items-center justify-center rounded-md border border-accent/20 bg-accent/10 text-center font-medium text-accent ${compact ? 'px-1.5 py-0.5 text-[10px]' : 'px-2 py-1 text-xs'}`}>
                                {formatGpuProcessMemory(process.memory_mb)}
                            </div>
                        </div>
                    </div>
                ))}
            </div>
        </div>
    );
}

export function GpuCompactProcessChips({ gpu }: { gpu: GPUStatus }) {
    const processes = [...gpu.processes].sort((a, b) => b.memory_mb - a.memory_mb);
    if (processes.length === 0) {
        return null;
    }

    const visibleProcesses = processes.slice(0, 5);
    const hiddenCount = Math.max(0, processes.length - visibleProcesses.length);

    return (
        <div
            data-bms-gpu-process-chips="true"
            className="flex min-w-[14rem] flex-[1_1_16rem] flex-wrap items-center justify-end gap-1.5"
        >
            {visibleProcesses.map((process) => (
                <div
                    key={`${process.pid}-${process.name}`}
                    className="inline-flex min-w-0 max-w-[168px] items-center gap-1.5 overflow-hidden rounded-lg border border-[var(--border-primary)] bg-[var(--surface-control-strong,var(--bg-tertiary))]/65 px-2 py-1"
                >
                    <span className="min-w-0 flex-1 truncate text-[10px] font-medium text-[var(--text-primary)]">
                        {process.name}
                    </span>
                    <span
                        className="inline-flex shrink-0 whitespace-nowrap items-center justify-center rounded-md px-1.5 py-0.5 text-center text-[9px] font-medium"
                        style={{
                            color: 'var(--accent-primary)',
                            backgroundColor: 'color-mix(in srgb, var(--accent-primary) 12%, transparent)',
                            border: '1px solid color-mix(in srgb, var(--accent-primary) 24%, var(--border-primary))',
                        }}
                    >
                        {formatGpuProcessMemory(process.memory_mb)}
                    </span>
                </div>
            ))}
            {hiddenCount > 0 ? (
                <div className="inline-flex shrink-0 min-w-[2.1rem] items-center justify-center rounded-md border border-[var(--border-primary)] bg-[var(--surface-control-strong,var(--bg-tertiary))] px-2 py-1 text-[10px] font-medium text-[var(--text-secondary)]">
                    +{hiddenCount}
                </div>
            ) : null}
        </div>
    );
}

export interface GpuInlinePowerControlProps {
    gpu: GPUStatus;
    currentLimit: number;
    disabled: boolean;
    isPending: boolean;
    onSetLimit: (watts: number) => void;
    onToggleDisable: () => void;
    fan?: PerGpuFanStatus | null;
    onSetFanMode?: (mode: 'auto' | 'manual', targetPercent?: number) => void;
    onSetFanTarget?: (targetPercent: number) => void;
    compact?: boolean;
}

export function GpuInlinePowerControl({
    gpu,
    currentLimit,
    disabled,
    isPending,
    onSetLimit,
    onToggleDisable,
    fan,
    onSetFanMode,
    onSetFanTarget,
    compact = false,
}: GpuInlinePowerControlProps) {
    const [inputValue, setInputValue] = useState(String(Math.round(currentLimit)));
    const [fanInputValue, setFanInputValue] = useState(String(Math.round(getEffectiveFanTarget(fan))));

    useEffect(() => {
        setInputValue(String(Math.round(currentLimit)));
    }, [currentLimit]);

    useEffect(() => {
        setFanInputValue(String(Math.round(getEffectiveFanTarget(fan))));
    }, [fan]);

    const parsedValue = parseInt(inputValue, 10);
    const isOutOfRange =
        !Number.isNaN(parsedValue) && (parsedValue < gpu.min_power_watts || parsedValue > gpu.max_power_watts);
    const isDirty = parsedValue !== currentLimit;
    const fanMode = getEffectiveFanMode(fan);
    const fanTarget = getEffectiveFanTarget(fan);
    const parsedFanValue = parseInt(fanInputValue, 10);
    const fanMin = fan?.min_percent ?? 30;
    const fanMax = fan?.max_percent ?? 100;
    const fanIsOutOfRange =
        !Number.isNaN(parsedFanValue) && (parsedFanValue < fanMin || parsedFanValue > fanMax);
    const fanIsDirty = !Number.isNaN(parsedFanValue) && parsedFanValue !== fanTarget;
    const powerDraftValue = Number.isNaN(parsedValue) ? currentLimit : parsedValue;
    const fanDraftValue = Number.isNaN(parsedFanValue) ? fanTarget : parsedFanValue;

    const handleApply = () => {
        if (!Number.isNaN(parsedValue) && parsedValue >= gpu.min_power_watts && parsedValue <= gpu.max_power_watts) {
            onSetLimit(parsedValue);
        }
    };

    const stepValue = (delta: number) => {
        const current = Number.isNaN(parsedValue) ? currentLimit : parsedValue;
        const next = Math.min(gpu.max_power_watts, Math.max(gpu.min_power_watts, current + delta));
        setInputValue(String(next));
    };

    const stepFanValue = (delta: number) => {
        const current = Number.isNaN(parsedFanValue) ? fanTarget : parsedFanValue;
        const next = Math.min(fanMax, Math.max(fanMin, current + delta));
        setFanInputValue(String(next));
    };

    const handleApplyFan = () => {
        if (!fan || !onSetFanTarget || Number.isNaN(parsedFanValue) || fanIsOutOfRange) return;
        onSetFanTarget(parsedFanValue);
    };

    const commitPowerSlider = () => {
        if (isPending || isOutOfRange || powerDraftValue === currentLimit) return;
        onSetLimit(powerDraftValue);
    };

    const commitFanSlider = () => {
        if (!fan || !onSetFanTarget || isPending || fanIsOutOfRange || fanDraftValue === fanTarget) return;
        onSetFanTarget(fanDraftValue);
    };

    if (compact) {
        return (
            <div data-bms-gpu-inline-controls="true" className="mb-1 flex flex-wrap items-center gap-2 rounded-xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] px-2 py-1.5">
                <div className="flex min-w-[16rem] flex-[1.25] items-center gap-2">
                    <span className="inline-flex min-w-[3.2rem] items-center justify-center rounded-md border border-[var(--border-primary)] bg-[var(--surface-control-strong,var(--bg-tertiary))] px-2 py-1 text-center text-[10px] font-medium text-[var(--text-secondary)]">
                        {gpu.power_draw_w.toFixed(1)}W
                    </span>
                    <input
                        type="range"
                        min={gpu.min_power_watts}
                        max={gpu.max_power_watts}
                        step={1}
                        value={powerDraftValue}
                        onChange={(e) => setInputValue(e.target.value)}
                        onMouseUp={commitPowerSlider}
                        onTouchEnd={commitPowerSlider}
                        onKeyUp={commitPowerSlider}
                        disabled={isPending}
                        className="h-3 w-full min-w-[5rem]"
                        style={{ accentColor: 'var(--warning)', '--range-thumb': 'var(--warning)' } as CSSProperties}
                    />
                    <span className="w-9 text-right text-[10px] font-medium text-[var(--text-primary)]">
                        {powerDraftValue}
                    </span>
                    <span className="text-[10px] text-[var(--text-muted)]">cap</span>
                </div>

                {fan ? (
                    <div className="flex min-w-[18rem] flex-[1.4] items-center gap-1.5">
                        <span className="inline-flex min-w-[3.9rem] items-center justify-center rounded-md border border-[var(--border-primary)] bg-[var(--surface-control-strong,var(--bg-tertiary))] px-2 py-1 text-center text-[10px] font-medium text-[var(--text-secondary)]">
                            Fan {fan.current_percent != null ? `${fan.current_percent}%` : 'n/a'}
                        </span>
                        <button
                            type="button"
                            onClick={() => onSetFanMode?.('auto', fanTarget)}
                            disabled={isPending || !fan.writable}
                            className={`rounded border px-2 py-1 text-[10px] font-medium transition-colors disabled:opacity-50 ${
                                fanMode === 'auto'
                                    ? 'border-emerald-500/40 bg-emerald-500/12 text-emerald-300'
                                    : 'border-[var(--border-primary)] bg-[var(--surface-control-strong,var(--bg-tertiary))] text-[var(--text-secondary)] hover:bg-[var(--card-hover)]'
                            }`}
                        >
                            Auto
                        </button>
                        <button
                            type="button"
                            onClick={() => onSetFanMode?.('manual', fanDraftValue)}
                            disabled={isPending || !fan.writable}
                            className={`rounded border px-2 py-1 text-[10px] font-medium transition-colors disabled:opacity-50 ${
                                fanMode === 'manual'
                                    ? 'border-amber-500/40 bg-amber-500/12 text-amber-300'
                                    : 'border-[var(--border-primary)] bg-[var(--surface-control-strong,var(--bg-tertiary))] text-[var(--text-secondary)] hover:bg-[var(--card-hover)]'
                            }`}
                        >
                            Manual
                        </button>
                        <input
                            type="range"
                            min={fanMin}
                            max={fanMax}
                            step={1}
                            value={fanDraftValue}
                            onChange={(e) => setFanInputValue(e.target.value)}
                            onMouseUp={commitFanSlider}
                            onTouchEnd={commitFanSlider}
                            onKeyUp={commitFanSlider}
                            disabled={isPending || !fan.writable}
                            className="h-3 w-full min-w-[5rem] disabled:opacity-50"
                            style={{ accentColor: 'var(--accent-primary)', '--range-thumb': 'var(--accent-primary)' } as CSSProperties}
                        />
                        <span className="w-7 text-right text-[10px] font-medium text-[var(--text-primary)]">
                            {fanDraftValue}
                        </span>
                        <span className="text-[10px] text-[var(--text-muted)]">fan</span>
                    </div>
                ) : null}

                <GpuCompactProcessChips gpu={gpu} />
                <button
                    type="button"
                    onClick={onToggleDisable}
                    className="ml-auto shrink-0 rounded px-2 py-1 text-[10px] font-medium transition-colors"
                    style={disabled ? {
                        color: 'var(--success)',
                        backgroundColor: 'color-mix(in srgb, var(--success) 14%, transparent)',
                    } : {
                        color: 'var(--error)',
                        backgroundColor: 'color-mix(in srgb, var(--error) 14%, transparent)',
                    }}
                >
                    {disabled ? 'Enable' : 'Disable'}
                </button>
            </div>
        );
    }

    return (
        <div className={`flex flex-wrap items-center rounded-xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] ${compact ? 'mb-1 gap-1.5 px-2 py-1' : 'mb-2.5 gap-1.5 px-2.5 py-2'}`}>
            <span className={`inline-flex min-w-[3.4rem] items-center justify-center rounded-md border border-[var(--border-primary)] bg-[var(--surface-control-strong,var(--bg-tertiary))] px-2 py-1 text-center font-medium text-[var(--text-secondary)] ${compact ? 'text-[10px]' : 'text-[11px]'}`}>
                {gpu.power_draw_w.toFixed(1)}W
            </span>
            <button
                type="button"
                onClick={() => stepValue(-5)}
                className={`rounded border border-[var(--border-primary)] bg-[var(--surface-control-strong,var(--bg-tertiary))] text-[var(--text-secondary)] hover:bg-[var(--card-hover)] ${compact ? 'h-[1.375rem] w-[1.375rem] text-[10px]' : 'h-6 w-6 text-[11px]'}`}
            >
                −
            </button>
            <input
                type="text"
                inputMode="numeric"
                pattern="[0-9]*"
                value={inputValue}
                onChange={(e) => setInputValue(e.target.value.replace(/[^0-9]/g, ''))}
                className={`rounded border bg-[var(--surface-control-strong,var(--bg-tertiary))] px-2 py-1 text-center text-[var(--text-primary)] ${compact ? 'w-12 text-[10px]' : 'w-[3.25rem] text-[11px]'} ${
                    isOutOfRange ? 'border-red-500' : isDirty ? 'border-yellow-500' : 'border-[var(--border-primary)]'
                }`}
            />
            <button
                type="button"
                onClick={() => stepValue(5)}
                className={`rounded border border-[var(--border-primary)] bg-[var(--surface-control-strong,var(--bg-tertiary))] text-[var(--text-secondary)] hover:bg-[var(--card-hover)] ${compact ? 'h-[1.375rem] w-[1.375rem] text-[10px]' : 'h-6 w-6 text-[11px]'}`}
            >
                +
            </button>
            <span className={`text-[var(--text-muted)] ${compact ? 'text-[10px]' : 'text-[11px]'}`}>cap</span>
            {isDirty ? (
                <button
                    type="button"
                    onClick={handleApply}
                    disabled={isPending || isOutOfRange}
                    className={`rounded px-2 py-1 font-medium disabled:opacity-50 ${compact ? 'text-[10px]' : 'text-[11px]'}`}
                    style={{
                        color: 'var(--accent-primary)',
                        backgroundColor: 'color-mix(in srgb, var(--accent-primary) 14%, transparent)',
                    }}
                >
                    Apply
                </button>
            ) : null}
            {fan ? (
                <>
                    <span className={`inline-flex min-w-[4rem] items-center justify-center rounded-md border border-[var(--border-primary)] bg-[var(--surface-control-strong,var(--bg-tertiary))] px-2 py-1 text-center font-medium text-[var(--text-secondary)] ${compact ? 'text-[10px]' : 'text-[11px]'}`}>
                        Fan {fan.current_percent != null ? `${fan.current_percent}%` : 'n/a'}
                    </span>
                    <button
                        type="button"
                        onClick={() => onSetFanMode?.('auto', fanTarget)}
                        disabled={isPending || !fan.writable}
                        className={`rounded border px-2 py-1 font-medium transition-colors disabled:opacity-50 ${compact ? 'text-[10px]' : 'text-[11px]'} ${
                            fanMode === 'auto'
                                ? 'border-emerald-500/40 bg-emerald-500/12 text-emerald-300'
                                : 'border-[var(--border-primary)] bg-[var(--surface-control-strong,var(--bg-tertiary))] text-[var(--text-secondary)] hover:bg-[var(--card-hover)]'
                        }`}
                    >
                        Auto
                    </button>
                    <button
                        type="button"
                        onClick={() => onSetFanMode?.('manual', parsedFanValue || fanTarget)}
                        disabled={isPending || !fan.writable}
                        className={`rounded border px-2 py-1 font-medium transition-colors disabled:opacity-50 ${compact ? 'text-[10px]' : 'text-[11px]'} ${
                            fanMode === 'manual'
                                ? 'border-amber-500/40 bg-amber-500/12 text-amber-300'
                                : 'border-[var(--border-primary)] bg-[var(--surface-control-strong,var(--bg-tertiary))] text-[var(--text-secondary)] hover:bg-[var(--card-hover)]'
                        }`}
                    >
                        Manual
                    </button>
                    <button
                        type="button"
                        onClick={() => stepFanValue(-5)}
                        disabled={isPending || !fan.writable}
                        className={`rounded border border-[var(--border-primary)] bg-[var(--surface-control-strong,var(--bg-tertiary))] text-[var(--text-secondary)] hover:bg-[var(--card-hover)] disabled:opacity-50 ${compact ? 'h-[1.375rem] w-[1.375rem] text-[10px]' : 'h-6 w-6 text-[11px]'}`}
                    >
                        −
                    </button>
                    <input
                        type="text"
                        inputMode="numeric"
                        pattern="[0-9]*"
                        value={fanInputValue}
                        onChange={(e) => setFanInputValue(e.target.value.replace(/[^0-9]/g, ''))}
                        disabled={isPending || !fan.writable}
                        className={`rounded border bg-[var(--surface-control-strong,var(--bg-tertiary))] px-2 py-1 text-center text-[var(--text-primary)] disabled:opacity-50 ${compact ? 'w-10 text-[10px]' : 'w-[3rem] text-[11px]'} ${
                            fanIsOutOfRange ? 'border-red-500' : fanIsDirty ? 'border-yellow-500' : 'border-[var(--border-primary)]'
                        }`}
                    />
                    <button
                        type="button"
                        onClick={() => stepFanValue(5)}
                        disabled={isPending || !fan.writable}
                        className={`rounded border border-[var(--border-primary)] bg-[var(--surface-control-strong,var(--bg-tertiary))] text-[var(--text-secondary)] hover:bg-[var(--card-hover)] disabled:opacity-50 ${compact ? 'h-[1.375rem] w-[1.375rem] text-[10px]' : 'h-6 w-6 text-[11px]'}`}
                    >
                        +
                    </button>
                    <span className={`text-[var(--text-muted)] ${compact ? 'text-[10px]' : 'text-[11px]'}`}>fan</span>
                    {fanIsDirty ? (
                        <button
                            type="button"
                            onClick={handleApplyFan}
                            disabled={isPending || fanIsOutOfRange || !fan.writable}
                            className={`rounded px-2 py-1 font-medium disabled:opacity-50 ${compact ? 'text-[10px]' : 'text-[11px]'}`}
                            style={{
                                color: 'var(--accent-primary)',
                                backgroundColor: 'color-mix(in srgb, var(--accent-primary) 14%, transparent)',
                            }}
                        >
                            Apply
                        </button>
                    ) : null}
                </>
            ) : null}
            {compact ? <GpuCompactProcessChips gpu={gpu} /> : null}
            <button
                type="button"
                onClick={onToggleDisable}
                className={`rounded px-2 py-1 font-medium transition-colors ${compact ? 'text-[10px]' : 'text-[11px]'}`}
                style={disabled ? {
                    color: 'var(--success)',
                    backgroundColor: 'color-mix(in srgb, var(--success) 14%, transparent)',
                } : {
                    color: 'var(--error)',
                    backgroundColor: 'color-mix(in srgb, var(--error) 14%, transparent)',
                }}
            >
                {disabled ? 'Enable' : 'Disable'}
            </button>
        </div>
    );
}
