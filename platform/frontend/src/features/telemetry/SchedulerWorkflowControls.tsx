import { useState, useEffect, useMemo } from 'react';
import { listGpuCatalogEntries, type GpuCatalogLike } from '../../components/gpuCatalog';
import { WORKFLOWS } from './schedulerTypes';

export function WorkflowPinningSection({ gpuCatalog }: { gpuCatalog: GpuCatalogLike }) {
    const [workflowPins, setWorkflowPins] = useState<Record<string, number>>({});
    const [gpuLocks, setGpuLocks] = useState<Record<string, number>>({});
    const [expanded, setExpanded] = useState(false);
    const [saving, setSaving] = useState(false);
    const gpuOptions = useMemo(() => listGpuCatalogEntries(gpuCatalog), [gpuCatalog]);

    useEffect(() => {
        fetch('/api/gpu/workflow-pins')
            .then(res => res.json())
            .then(data => setWorkflowPins(data.workflow_pins || {}))
            .catch(console.error);

        fetch('/api/gpu/gpu-locks')
            .then(res => res.json())
            .then(data => setGpuLocks(data.gpu_locks || {}))
            .catch(console.error);
    }, []);

    const pinWorkflow = async (workflow: string, gpuId: number | null) => {
        setSaving(true);
        try {
            if (gpuId === null) {
                await fetch(`/api/gpu/workflow-pins/${workflow}`, { method: 'DELETE' });
                setWorkflowPins(prev => {
                    const next = { ...prev };
                    delete next[workflow];
                    return next;
                });
            } else {
                await fetch(`/api/gpu/workflow-pins/${workflow}/gpu/${gpuId}`, { method: 'POST' });
                setWorkflowPins(prev => ({ ...prev, [workflow]: gpuId }));
            }
        } catch (error) {
            console.error('Failed to update workflow pin:', error);
        }
        setSaving(false);
    };

    const unlockGpu = async (batchId: string) => {
        try {
            await fetch(`/api/gpu/gpu-locks/${batchId}`, { method: 'DELETE' });
            setGpuLocks(prev => {
                const next = { ...prev };
                delete next[batchId];
                return next;
            });
        } catch (error) {
            console.error('Failed to unlock GPU:', error);
        }
    };

    return (
        <div className="border-t border-slate-700 pt-4">
            <button
                onClick={() => setExpanded(!expanded)}
                className="flex items-center justify-between w-full text-left"
            >
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-400">Workflow GPU Pins</span>
                    {Object.keys(workflowPins).length > 0 && (
                        <span className="px-1.5 py-0.5 rounded text-xs bg-orange-500/20 text-orange-400">
                            {Object.keys(workflowPins).length} active
                        </span>
                    )}
                    {Object.keys(gpuLocks).length > 0 && (
                        <span className="px-1.5 py-0.5 rounded text-xs bg-red-500/20 text-red-400">
                            {Object.keys(gpuLocks).length} locks
                        </span>
                    )}
                </div>
                <span className="text-slate-500 text-xs">{expanded ? '▲' : '▼'}</span>
            </button>

            {expanded && (
                <div className="mt-3 space-y-2">
                    {/* Workflow Pins */}
                    <div className="grid grid-cols-2 gap-2">
                        {WORKFLOWS.map(workflow => (
                            <div key={workflow} className="flex items-center justify-between bg-slate-700/30 rounded px-2 py-1.5">
                                <span className="text-xs text-slate-300 capitalize">{workflow}</span>
                                <select
                                    value={workflowPins[workflow] ?? ''}
                                    onChange={(e) => pinWorkflow(workflow, e.target.value ? parseInt(e.target.value) : null)}
                                    disabled={saving}
                                    className="bg-slate-700 border border-slate-600 text-slate-300 text-xs rounded px-1.5 py-0.5 disabled:opacity-50"
                                >
                                    <option value="">Auto</option>
                                    {gpuOptions.length === 0 ? (
                                        <option value="" disabled>No live GPUs detected</option>
                                    ) : gpuOptions.map(gpu => (
                                        <option key={gpu.index} value={gpu.index}>{gpu.label}</option>
                                    ))}
                                </select>
                            </div>
                        ))}
                    </div>

                    {/* GPU Locks */}
                    {Object.keys(gpuLocks).length > 0 && (
                        <div className="mt-3 pt-3 border-t border-slate-700">
                            <div className="text-xs text-slate-400 mb-2">🔒 Active GPU Locks</div>
                            {Object.entries(gpuLocks).map(([batchId, gpuId]) => (
                                <div key={batchId} className="flex items-center justify-between bg-red-500/10 rounded px-2 py-1.5 mb-1">
                                    <span className="text-xs text-red-300">
                                        GPU {gpuId} locked by batch {batchId.slice(0, 8)}...
                                    </span>
                                    <button
                                        onClick={() => unlockGpu(batchId)}
                                        className="px-2 py-0.5 text-xs bg-red-500/20 text-red-400 hover:bg-red-500/30 rounded"
                                    >
                                        Unlock
                                    </button>
                                </div>
                            ))}
                        </div>
                    )}
                </div>
            )}
        </div>
    );
}

export function ConcurrencyLimitsSection() {
    const [limits, setLimits] = useState<Record<string, number | 'auto' | null>>({});
    const [localValues, setLocalValues] = useState<Record<string, string>>({});
    const [loading, setLoading] = useState(false);
    const [expanded, setExpanded] = useState(false);

    const refreshLimits = async () => {
        try {
            const res = await fetch('/api/gpu/concurrency-limits');
            if (!res.ok) return;
            const data = await res.json();
            const nextLimits = data.concurrency_limits || {};
            setLimits(nextLimits);
            setLocalValues(prev => {
                const next: Record<string, string> = { ...prev };
                Object.keys(nextLimits).forEach(key => {
                    if (nextLimits[key] == null || nextLimits[key] === 'auto') {
                        next[key] = '';
                    } else {
                        next[key] = String(nextLimits[key]);
                    }
                });
                return next;
            });
        } catch (error) {
            console.error('Failed to load concurrency limits:', error);
        }
    };

    useEffect(() => {
        refreshLimits();
    }, []);

    const updateLimit = async (modelType: string, override?: number | 'auto' | null) => {
        let limit: number | 'auto' | null;
        if (override !== undefined) {
            limit = override;
        } else {
            const raw = (localValues[modelType] ?? '').trim();
            if (raw === '') {
                limit = null;
            } else {
                const parsed = Number(raw);
                if (!Number.isFinite(parsed) || parsed < 1) return;
                limit = Math.floor(parsed);
            }
        }

        setLoading(true);
        try {
            const res = await fetch('/api/gpu/concurrency-limits', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ model_type: modelType, limit })
            });
            if (res.ok) {
                const data = await res.json();
                setLimits(data.concurrency_limits || {});
                setLocalValues(prev => ({ ...prev, [modelType]: limit == null || limit === 'auto' ? '' : String(limit) }));
            }
        } catch (error) {
            console.error('Failed to update concurrency limit:', error);
        } finally {
            setLoading(false);
        }
    };

    const models = Array.from(new Set([...WORKFLOWS, ...Object.keys(limits)])).sort();

    return (
        <div className="border-t border-slate-700 pt-4">
            <button
                onClick={() => setExpanded(!expanded)}
                className="w-full flex items-center justify-between text-left"
            >
                <div className="text-sm font-medium text-slate-200">Concurrency Limits</div>
                <span className="text-slate-500">{expanded ? '▲' : '▼'}</span>
            </button>

            {expanded && (
                <div className="mt-3 space-y-2">
                    <p className="text-xs text-slate-500">
                        Caps running jobs per model. Auto derives a VRAM-based cap; blank = unlimited.
                    </p>
                    {models.map(model => (
                        <div key={model} className="flex items-center justify-between bg-slate-700/30 rounded px-2 py-1.5">
                            <span className="text-xs text-slate-300 capitalize">{model}</span>
                            <div className="flex items-center gap-2">
                                {limits[model] === 'auto' && (
                                    <span className="px-2 py-0.5 rounded text-[10px] font-medium bg-cyan-500/20 text-cyan-300">
                                        auto
                                    </span>
                                )}
                                <input
                                    type="number"
                                    min="1"
                                    placeholder="auto"
                                    value={localValues[model] ?? (limits[model] == null ? '' : String(limits[model]))}
                                    onChange={(e) => setLocalValues(prev => ({ ...prev, [model]: e.target.value }))}
                                    className="w-20 bg-slate-800/60 border border-slate-600/50 rounded px-2 py-1 text-xs text-slate-200"
                                />
                                <button
                                    onClick={() => updateLimit(model, 'auto')}
                                    disabled={loading}
                                    className="px-2 py-1 rounded text-xs font-medium bg-cyan-500/20 text-cyan-300 hover:bg-cyan-500/30 disabled:opacity-50"
                                >
                                    Auto
                                </button>
                                <button
                                    onClick={() => updateLimit(model, null)}
                                    disabled={loading}
                                    className="px-2 py-1 rounded text-xs font-medium bg-slate-700/60 text-slate-200 hover:bg-slate-600/60 disabled:opacity-50"
                                >
                                    Unlimited
                                </button>
                                <button
                                    onClick={() => updateLimit(model)}
                                    disabled={loading}
                                    className="px-2 py-1 rounded text-xs font-medium bg-slate-600/60 text-slate-200 hover:bg-slate-500/60 disabled:opacity-50"
                                >
                                    Save
                                </button>
                            </div>
                        </div>
                    ))}
                </div>
            )}
        </div>
    );
}
