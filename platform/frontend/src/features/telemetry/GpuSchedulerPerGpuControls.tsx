import type { GPUStatus } from '../../lib/api';
import { formatGpuLabel, type GpuCatalogLike } from '../../components/gpuCatalog';
import type { LocalGpuOverride, SchedulerConfig } from './schedulerTypes';

interface GpuSchedulerPerGpuControlsProps {
    gpus: GPUStatus[];
    config: SchedulerConfig;
    gpuCatalog: GpuCatalogLike;
    debugExpanded: boolean;
    onToggleDebugExpanded: () => void;
    getMaxVramMb: (gpuId: number) => number;
    getLocalGpuOverride: (gpuId: string) => LocalGpuOverride;
    updateLocalGpuOverride: (gpuId: string, field: keyof LocalGpuOverride, value: number | null) => void;
    saveGpuOverride: (gpuId: string) => void;
    toggleQuickEnable: (gpuId: string) => void;
    toggleForceAvailable: (gpuId: string) => void;
}

export function GpuSchedulerPerGpuControls({
    gpus,
    config,
    gpuCatalog,
    debugExpanded,
    onToggleDebugExpanded,
    getMaxVramMb,
    getLocalGpuOverride,
    updateLocalGpuOverride,
    saveGpuOverride,
    toggleQuickEnable,
    toggleForceAvailable,
}: GpuSchedulerPerGpuControlsProps) {
    return (
        <div className="border-t border-slate-700 pt-4">
            <button
                onClick={onToggleDebugExpanded}
                className="flex items-center justify-between w-full text-left"
            >
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-400">Per-GPU Controls</span>
                    <span className="text-xs px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-400">Debug</span>
                </div>
                <span className="text-slate-500 text-xs">{debugExpanded ? '▲ Hide' : '▼ Show'}</span>
            </button>

            {debugExpanded && (
                <div className="mt-4 space-y-4">
                    {gpus.map(gpu => {
                        const gpuId = String(gpu.index);
                        const override = config.overrides[gpuId] || {};
                        const isForced = override.force_available ?? false;
                        const isQuickEnabled = override.quick_enable ?? false;
                        const isDisabled = override.disabled ?? false;
                        const memoryUsed = ((gpu.memory_used_mb / gpu.memory_total_mb) * 100).toFixed(0);

                        const gpuName = formatGpuLabel(gpu.index, gpuCatalog);
                        const localOverride = getLocalGpuOverride(gpuId);
                        const maxVram = getMaxVramMb(gpu.index);
                        const minVram = 1024;

                        const serverOverride = config.overrides[gpuId] || {};
                        const serverThreshold = serverOverride.threshold ?? (config.global?.target_vram_fill ?? 0.75);
                        const serverSafetyMb = serverOverride.vram_safety_margin_mb ?? config.global.vram_safety_margin_mb;
                        const serverVramLimitMb = Math.round(maxVram * serverThreshold - serverSafetyMb);
                        const serverPriorityTier = serverOverride.priority_tier ?? null;
                        const serverMaxConcurrentJobs = serverOverride.max_concurrent_jobs ?? null;

                        const hasUnsavedChanges =
                            localOverride.vramLimitMb !== serverVramLimitMb ||
                            localOverride.priorityTier !== serverPriorityTier ||
                            localOverride.maxConcurrentJobs !== serverMaxConcurrentJobs;

                        return (
                            <div key={gpu.index} className={`bg-slate-800/50 rounded-lg px-4 py-4 ${isDisabled ? 'opacity-50' : ''}`}>
                                {/* Header Row */}
                                <div className="flex items-center justify-between mb-3">
                                    <div className="flex items-center gap-2">
                                        <span className="text-sm font-medium text-slate-200">{gpuName}</span>
                                        <span className={`text-xs px-1.5 py-0.5 rounded ${Number(memoryUsed) > 50 ? 'bg-yellow-500/20 text-yellow-400' : 'bg-green-500/20 text-green-400'}`}>
                                            {memoryUsed}%
                                        </span>
                                        {isDisabled && (
                                            <span className="text-xs px-1.5 py-0.5 rounded bg-red-500/20 text-red-400">Disabled</span>
                                        )}
                                    </div>
                                    <div className="flex items-center gap-2">
                                        <button
                                            onClick={() => toggleQuickEnable(gpuId)}
                                            className={`px-2 py-1 rounded text-xs font-medium transition-colors ${isQuickEnabled
                                                ? 'bg-cyan-500/40 text-cyan-200'
                                                : 'bg-cyan-500/20 text-cyan-400 hover:bg-cyan-500/30'
                                                }`}
                                        >
                                            {isQuickEnabled ? '✓ Queued' : '+ Enable'}
                                        </button>
                                        <label className="flex items-center gap-1 text-xs text-slate-500 cursor-pointer">
                                            <input
                                                type="checkbox"
                                                checked={isForced}
                                                onChange={() => toggleForceAvailable(gpuId)}
                                                className="w-3 h-3 accent-red-500"
                                            />
                                            <span className={isForced ? 'text-red-400' : ''}>Force</span>
                                        </label>
                                    </div>
                                </div>

                                {/* Sliders Row - 2 columns now */}
                                <div className="grid grid-cols-2 gap-4 text-xs">
                                    {/* Priority Tier Slider */}
                                    <div>
                                        <div className="flex justify-between text-slate-500 mb-1">
                                            <span>Priority</span>
                                            <span className="text-emerald-400">
                                                {localOverride.priorityTier !== null ? localOverride.priorityTier : 'Auto'}
                                            </span>
                                        </div>
                                        <input
                                            type="range"
                                            min="0"
                                            max="10"
                                            value={localOverride.priorityTier ?? 5}
                                            onChange={(e) => {
                                                const val = parseInt(e.target.value);
                                                updateLocalGpuOverride(gpuId, 'priorityTier', val);
                                            }}
                                            className="w-full h-1.5 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-emerald-500"
                                        />
                                        <div className="flex justify-between text-slate-600 mt-0.5">
                                            <span>Low</span>
                                            <button
                                                onClick={() => updateLocalGpuOverride(gpuId, 'priorityTier', null)}
                                                className="text-slate-500 hover:text-emerald-400"
                                            >
                                                Reset
                                            </button>
                                            <span>High</span>
                                        </div>
                                    </div>

                                    {/* VRAM Limit Slider (merged) */}
                                    <div>
                                        <div className="flex justify-between text-slate-500 mb-1">
                                            <span>VRAM Limit</span>
                                            <span className="text-cyan-400">{(localOverride.vramLimitMb / 1024).toFixed(1)}GB</span>
                                        </div>
                                        <input
                                            type="range"
                                            min={minVram}
                                            max={maxVram}
                                            step="512"
                                            value={localOverride.vramLimitMb}
                                            onChange={(e) => updateLocalGpuOverride(gpuId, 'vramLimitMb', parseInt(e.target.value))}
                                            className="w-full h-1.5 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-cyan-500"
                                        />
                                        <div className="flex justify-between text-slate-600 mt-0.5">
                                            <span>1GB</span>
                                            <span>{(maxVram / 1024).toFixed(0)}GB</span>
                                        </div>
                                    </div>
                                </div>

                                <div className="mt-3 text-xs">
                                    <div className="flex justify-between text-slate-500 mb-1">
                                        <span>Max Concurrent Jobs</span>
                                        <span className="text-slate-300">
                                            {localOverride.maxConcurrentJobs ?? 'Unlimited'}
                                        </span>
                                    </div>
                                    <div className="flex items-center gap-2">
                                        <input
                                            type="number"
                                            min="1"
                                            placeholder="Unlimited"
                                            value={localOverride.maxConcurrentJobs ?? ''}
                                            onChange={(e) => {
                                                const raw = e.target.value.trim();
                                                updateLocalGpuOverride(gpuId, 'maxConcurrentJobs', raw === '' ? null : Math.max(1, parseInt(raw, 10) || 1));
                                            }}
                                            className="w-32 bg-slate-800/60 border border-slate-600/50 rounded px-2 py-1 text-xs text-slate-200"
                                        />
                                        <button
                                            onClick={() => updateLocalGpuOverride(gpuId, 'maxConcurrentJobs', null)}
                                            className="px-2 py-1 rounded text-xs font-medium bg-slate-700/60 text-slate-200 hover:bg-slate-600/60"
                                        >
                                            Unlimited
                                        </button>
                                    </div>
                                </div>

                                {/* Save Button for this GPU */}
                                {hasUnsavedChanges && (
                                    <button
                                        onClick={() => saveGpuOverride(gpuId)}
                                        className="mt-3 w-full py-1.5 bg-emerald-500/20 text-emerald-400 hover:bg-emerald-500/30 rounded text-xs font-medium transition-colors"
                                    >
                                        Save {gpuName} Settings
                                    </button>
                                )}
                            </div>
                        );
                    })}

                    <p className="text-xs text-slate-500">
                        <span className="text-emerald-400">Priority</span>: Higher = preferred for jobs (Auto uses GPU capacity).<br />
                        <span className="text-cyan-400">VRAM Limit</span>: Per-GPU packing cap used instead of the global fill target.<br />
                        <span className="text-slate-300">Max Concurrent</span>: Hard cap on launches assigned to that GPU.
                    </p>
                </div>
            )}
        </div>
    );
}
