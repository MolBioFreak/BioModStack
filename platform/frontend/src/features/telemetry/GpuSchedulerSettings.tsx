import { useState } from 'react';
import type { GPUStatus } from '../../lib/api';
import { BMS_PANEL_SURFACE_SOFT } from '../../components/ui/bmsStyle';
import { ConcurrencyLimitsSection, WorkflowPinningSection } from './SchedulerWorkflowControls';
import { GpuSchedulerPerGpuControls } from './GpuSchedulerPerGpuControls';
import { useGpuSchedulerState } from './useGpuSchedulerState';

export function GPUSchedulerSettings({ gpus }: { gpus: GPUStatus[] }) {
    const [expanded, setExpanded] = useState(false);
    const [debugExpanded, setDebugExpanded] = useState(false);
    const {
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
    } = useGpuSchedulerState(gpus);

    if (!config) return null;

    return (
        <div className={`${BMS_PANEL_SURFACE_SOFT} p-4 mb-4`}>
            <div
                className="flex items-center justify-between cursor-pointer"
                onClick={() => setExpanded(!expanded)}
            >
                <div className="flex items-center gap-3">
                    <span className="text-sm font-medium text-slate-200">GPU Scheduler</span>
                    <span className="px-2 py-0.5 rounded text-xs font-medium bg-green-500/20 text-green-400">
                        {gpus.length} GPUs
                    </span>
                    <span className="px-2 py-0.5 rounded text-xs font-medium bg-cyan-500/20 text-cyan-400">
                        Cap: {config.global.capacity_weight ?? 3.0}
                    </span>
                </div>
                <span className="text-slate-500">{expanded ? '▲' : '▼'}</span>
            </div>

            {expanded && (
                <div className="mt-4 space-y-4">
                    <div className="border-t border-slate-700 pt-4">
                        <div className="text-xs text-slate-400 mb-3">Global Packing Controls</div>

                        <div className="mb-4">
                            <div className="flex justify-between text-xs text-slate-400 mb-1">
                                <span>Target Fill</span>
                                <span className="text-cyan-400 font-medium">{localThreshold}%</span>
                            </div>
                            <input
                                type="range"
                                min="50"
                                max="95"
                                step="1"
                                value={localThreshold}
                                onChange={(e) => setLocalThreshold(parseInt(e.target.value, 10) || 50)}
                                className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-cyan-500"
                            />
                            <div className="flex justify-between text-xs text-slate-500 mt-1">
                                <span>50%</span>
                                <span>95%</span>
                            </div>
                        </div>

                        <div className="mb-4">
                            <div className="flex justify-between text-xs text-slate-400 mb-1">
                                <span>Dorado basecalling VRAM (share of card)</span>
                                <span className="text-cyan-400 font-medium">{localNanoporeVram}%</span>
                            </div>
                            <input
                                type="range"
                                aria-label="Dorado basecalling VRAM share"
                                min="25"
                                max="95"
                                step="5"
                                value={localNanoporeVram}
                                onChange={(e) => setLocalNanoporeVram(parseInt(e.target.value, 10) || 75)}
                                className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-cyan-500"
                            />
                            <div className="flex justify-between text-xs text-slate-500 mt-1">
                                <span>25%</span>
                                <span>95%</span>
                            </div>
                        </div>

                        <div className="mb-4">
                            <div className="flex justify-between text-xs text-slate-400 mb-1">
                                <span>Busy Threshold</span>
                                <span className="text-violet-400 font-medium">{localBusyThreshold}% util</span>
                            </div>
                            <input
                                type="range"
                                min="0"
                                max="100"
                                step="5"
                                value={localBusyThreshold}
                                onChange={(e) => setLocalBusyThreshold(parseInt(e.target.value, 10) || 0)}
                                className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-violet-500"
                            />
                            <div className="flex justify-between text-xs text-slate-500 mt-1">
                                <span>0% (ignore)</span>
                                <span>100% (block only at max)</span>
                            </div>
                        </div>

                        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                            <div>
                                <div className="flex justify-between text-xs text-slate-400 mb-1">
                                    <span>Launch Cooldown</span>
                                    <span className="text-amber-400 font-medium">{localCooldown}s</span>
                                </div>
                                <input
                                    type="range"
                                    min="0"
                                    max="30"
                                    step="1"
                                    value={localCooldown}
                                    onChange={(e) => setLocalCooldown(parseInt(e.target.value, 10) || 0)}
                                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-amber-500"
                                />
                            </div>

                            <div>
                                <div className="flex justify-between text-xs text-slate-400 mb-1">
                                    <span>{localAutoCpuThreads ? 'Max CPU Threads / GPU Job' : 'Fixed CPU Threads / GPU Job'}</span>
                                    <span className="text-sky-400 font-medium">{localCpuThreadsPerJob}</span>
                                </div>
                                <input
                                    type="range"
                                    min="1"
                                    max="24"
                                    step="1"
                                    value={localCpuThreadsPerJob}
                                    onChange={(e) => setLocalCpuThreadsPerJob(parseInt(e.target.value, 10) || 1)}
                                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-sky-500"
                                />
                                <div className="flex justify-between text-xs text-slate-500 mt-1">
                                    <span>1</span>
                                    <span>24</span>
                                </div>
                                <label className="mt-3 flex items-center justify-between gap-3 rounded-lg border border-slate-700/80 bg-slate-900/40 px-3 py-2 text-xs text-slate-300">
                                    <span className="min-w-0">
                                        <span className="block font-medium text-slate-200">Auto CPU allotment</span>
                                        <span className="block text-[11px] text-slate-500">
                                            Use the max above until concurrent GPU jobs exceed the threshold, then downshift automatically.
                                        </span>
                                    </span>
                                    <input
                                        type="checkbox"
                                        checked={localAutoCpuThreads}
                                        onChange={(e) => setLocalAutoCpuThreads(e.target.checked)}
                                        className="h-4 w-4 rounded border-slate-600 bg-slate-800 text-sky-500 focus:ring-sky-500"
                                    />
                                </label>
                                <div className={`mt-3 transition-opacity ${localAutoCpuThreads ? 'opacity-100' : 'opacity-50'}`}>
                                    <div className="flex justify-between text-xs text-slate-400 mb-1">
                                        <span>Auto Downshift After Jobs</span>
                                        <span className="text-cyan-400 font-medium">{localAutoCpuThreadJobThreshold}</span>
                                    </div>
                                    <input
                                        type="range"
                                        min="1"
                                        max="16"
                                        step="1"
                                        value={localAutoCpuThreadJobThreshold}
                                        onChange={(e) => setLocalAutoCpuThreadJobThreshold(parseInt(e.target.value, 10) || 1)}
                                        disabled={!localAutoCpuThreads}
                                        className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-cyan-500 disabled:cursor-not-allowed disabled:opacity-60"
                                    />
                                    <div className="flex justify-between text-xs text-slate-500 mt-1">
                                        <span>1</span>
                                        <span>16</span>
                                    </div>
                                </div>
                            </div>

                            <div>
                                <div className="flex justify-between text-xs text-slate-400 mb-1">
                                    <span>Launch Burst</span>
                                    <span className="text-emerald-400 font-medium">{localMaxLaunchesPerCycle}/cycle</span>
                                </div>
                                <input
                                    type="range"
                                    min="1"
                                    max="20"
                                    step="1"
                                    value={localMaxLaunchesPerCycle}
                                    onChange={(e) => setLocalMaxLaunchesPerCycle(parseInt(e.target.value, 10) || 1)}
                                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-emerald-500"
                                />
                            </div>
                        </div>

                        <p className="text-xs text-slate-500 mt-3">
                            A cycle is one scheduler pass, currently about every 3 seconds. Launch burst limits how many queued jobs can start per pass.
                        </p>
                    </div>

                    {/* VRAM Preset Buttons - Set all GPUs at once */}
                    <div className="flex items-center justify-between">
                        <span className="text-sm text-slate-400">VRAM Presets</span>
                        <div className="flex items-center gap-2">
                            {[25, 50, 75, 95].map(pct => (
                                <button
                                    key={pct}
                                    onClick={() => applyVramPreset(pct)}
                                    disabled={loading}
                                    className="px-3 py-1.5 rounded text-xs font-medium bg-slate-700/50 text-slate-300 hover:bg-cyan-500/30 hover:text-cyan-300 transition-colors disabled:opacity-50"
                                >
                                    {pct}%
                                </button>
                            ))}
                        </div>
                    </div>

                    <WorkflowPinningSection gpuCatalog={gpuCatalog} />
                    <ConcurrencyLimitsSection />

                    {/* GPU Priority Weights Section */}
                    <div className="border-t border-slate-700 pt-4">
                        <div className="text-xs text-slate-400 mb-3">GPU Priority Weights</div>

                        <div className="mb-4">
                            <div className="flex justify-between text-xs text-slate-400 mb-1">
                                <span>Capacity Weight <span className="text-slate-600">(prefer bigger GPUs)</span></span>
                                <span className="text-emerald-400 font-medium">{localCapacityWeight.toFixed(1)}</span>
                            </div>
                            <input
                                type="range"
                                min="0"
                                max="10"
                                step="0.5"
                                value={localCapacityWeight}
                                onChange={(e) => setLocalCapacityWeight(parseFloat(e.target.value))}
                                className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-emerald-500"
                            />
                            <div className="flex justify-between text-xs text-slate-500 mt-1">
                                <span>0 (ignore size)</span>
                                <span>10 (strongly prefer big)</span>
                            </div>
                        </div>

                        <div>
                            <div className="flex justify-between text-xs text-slate-400 mb-1">
                                <span>Emptiness Weight <span className="text-slate-600">(prefer idle GPUs)</span></span>
                                <span className="text-amber-400 font-medium">{localEmptinessWeight.toFixed(1)}</span>
                            </div>
                            <input
                                type="range"
                                min="0"
                                max="10"
                                step="0.5"
                                value={localEmptinessWeight}
                                onChange={(e) => setLocalEmptinessWeight(parseFloat(e.target.value))}
                                className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-amber-500"
                            />
                            <div className="flex justify-between text-xs text-slate-500 mt-1">
                                <span>0 (pack tight)</span>
                                <span>10 (spread out)</span>
                            </div>
                        </div>

                        <p className="text-xs text-slate-500 mt-3">
                            <span className="text-emerald-400">↑ Capacity</span> = prefer GPUs with larger discovered VRAM<br />
                            <span className="text-amber-400">↑ Emptiness</span> = prefer idle GPUs over partially-full ones
                        </p>
                    </div>

                    {isDirty && (
                        <button
                            onClick={updateGlobal}
                            disabled={loading}
                            className="w-full py-2 bg-cyan-500/20 text-cyan-400 hover:bg-cyan-500/30 rounded-lg text-sm font-medium transition-colors disabled:opacity-50"
                        >
                            {loading ? 'Saving...' : 'Apply Changes'}
                        </button>
                    )}

                    <GpuSchedulerPerGpuControls
                        gpus={gpus}
                        config={config}
                        gpuCatalog={gpuCatalog}
                        debugExpanded={debugExpanded}
                        onToggleDebugExpanded={() => setDebugExpanded(!debugExpanded)}
                        getMaxVramMb={getMaxVramMb}
                        getLocalGpuOverride={getLocalGpuOverride}
                        updateLocalGpuOverride={updateLocalGpuOverride}
                        saveGpuOverride={saveGpuOverride}
                        toggleQuickEnable={toggleQuickEnable}
                        toggleForceAvailable={toggleForceAvailable}
                    />
                </div>
            )}
        </div>
    );
}
