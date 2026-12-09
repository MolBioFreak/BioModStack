import type { Dispatch, SetStateAction } from 'react';
import type {
    StructurePredictionMode,
    StructurePredictorSelection,
    getStructurePredictorOptions,
    resolveStructureLaunchConfig,
    resolveStructurePredictorSelection,
    resolveStructureSubmitTarget,
} from '../../components/structurePredictionUiState.js';
import type { StructurePredictionTemplateProps } from './types';

interface HeaderAndPredictorSectionProps {
    onBack: () => void;
    onOpenTemplateManager?: StructurePredictionTemplateProps['onOpenTemplateManager'];
    resolvedPredictorSelection: ReturnType<typeof resolveStructurePredictorSelection>;
    submitTarget: ReturnType<typeof resolveStructureSubmitTarget>;
    currentTemplateParams: Record<string, UntypedApiValue>;
    sequenceHandoffLoading: boolean;
    sequenceHandoffError: string;
    jobName: string;
    setJobName: (name: string) => void;
    isBoltzApi: boolean;
    pinnedGpus: number[];
    setPinnedGpus: Dispatch<SetStateAction<number[]>>;
    clearGpuPinning: () => void;
    gpuOptions: Array<{ index: number; label: string }>;
    lockGpus: boolean;
    setLockGpus: (lock: boolean) => void;
    boltzCpPlacementError?: string;
    isBoltzCpLaunch: boolean;
    isPoolTarget?: boolean;
    requestedGpuCount?: number;
    refreshGpuTelemetry: () => Promise<unknown>;
    launchConfig: ReturnType<typeof resolveStructureLaunchConfig>;
    predictorOptions: ReturnType<typeof getStructurePredictorOptions>;
    selectedPredictorId: StructurePredictorSelection;
    predictor: StructurePredictorSelection;
    setPredictor: (p: StructurePredictorSelection) => void;
    initialValues?: Record<string, UntypedApiValue>;
    predictionMode: StructurePredictionMode;
}

export function HeaderAndPredictorSection({
    onBack,
    onOpenTemplateManager,
    resolvedPredictorSelection,
    submitTarget,
    currentTemplateParams,
    sequenceHandoffLoading,
    sequenceHandoffError,
    jobName,
    setJobName,
    isBoltzApi,
    pinnedGpus,
    setPinnedGpus,
    clearGpuPinning,
    gpuOptions,
    lockGpus,
    setLockGpus,
    boltzCpPlacementError,
    isBoltzCpLaunch,
    isPoolTarget = false,
    requestedGpuCount = 1,
    refreshGpuTelemetry,
    launchConfig,
    predictorOptions,
    selectedPredictorId,
    predictor,
    setPredictor,
    initialValues,
    predictionMode,
}: HeaderAndPredictorSectionProps) {
    const structureTemplateBaseId = 'structure_prediction';

    return (
        <>
            <div className="flex items-center justify-between mb-6">
                <div className="flex items-center gap-3">
                    <button onClick={onBack} className="p-2 hover:bg-slate-700 rounded-lg transition-colors">← Back</button>
                    <div>
                        <h2 className="text-lg font-semibold text-slate-200">Structure Prediction</h2>
                        <p className="text-sm text-slate-500">Predict 3D structure from amino acid sequence</p>
                    </div>
                </div>
                {onOpenTemplateManager && resolvedPredictorSelection.valid && (
                    <div className="flex items-center gap-2">
                        <button
                            type="button"
                            onClick={() => onOpenTemplateManager({
                                currentModelId: submitTarget.modelId,
                                currentMode: submitTarget.mode,
                                baseTemplateId: structureTemplateBaseId,
                            })}
                            className="rounded-lg border border-slate-600 bg-slate-900/60 px-3 py-2 text-sm font-medium text-slate-200 transition-colors hover:bg-slate-800"
                        >
                            Load Template
                        </button>
                        <button
                            type="button"
                            onClick={() => onOpenTemplateManager({
                                currentParams: currentTemplateParams,
                                currentModelId: submitTarget.modelId,
                                currentMode: submitTarget.mode,
                                baseTemplateId: structureTemplateBaseId,
                            })}
                            className="rounded-lg border border-slate-600 bg-slate-900/60 px-3 py-2 text-sm font-medium text-slate-200 transition-colors hover:bg-slate-800"
                        >
                            Save Template
                        </button>
                    </div>
                )}
            </div>

            {sequenceHandoffLoading && <div role="status" className="mb-4 rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-4 py-3 text-sm text-cyan-200">Loading the durable saved sequence…</div>}
            {sequenceHandoffError && <div role="alert" className="mb-4 rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-200">{sequenceHandoffError}</div>}

            <div className="flex flex-wrap gap-6">
                <div className="flex-1 min-w-[220px]">
                    <label className="block text-sm font-medium text-slate-400 mb-2">Job Name</label>
                    <input
                        type="text"
                        value={jobName}
                        onChange={(e) => setJobName(e.target.value)}
                        className="w-full bg-slate-900 border border-slate-700 rounded-lg px-4 py-2.5 text-white focus:ring-2 focus:ring-blue-500 outline-none"
                        placeholder="structure_prediction"
                    />
                </div>
                {!isBoltzApi && (
                    <div>
                        <label className="block text-sm font-medium text-slate-400 mb-2">
                            GPU Pinning {!isPoolTarget && pinnedGpus.length > 0 && <span className="text-blue-400">({pinnedGpus.length} selected)</span>}
                        </label>
                        {isPoolTarget ? (
                            <div className="rounded-lg border border-border-primary bg-surface-secondary px-3 py-2 text-xs text-content-muted">
                                GPU Pinning is disabled for worker pool targets; the scheduler assigns GPUs automatically
                                {requestedGpuCount > 1 ? ` (${requestedGpuCount} GPUs requested)` : ''}.
                            </div>
                        ) : (
                            <>
                                <div className="flex flex-wrap gap-2">
                                    <button
                                        onClick={clearGpuPinning}
                                        className={`px-3 py-2 rounded-lg font-medium text-sm transition-all ${pinnedGpus.length === 0 ? 'bg-slate-600 text-white ring-2 ring-slate-400' : 'bg-slate-800 text-slate-400 hover:bg-slate-700'}`}
                                    >
                                        Auto
                                    </button>
                                    {gpuOptions.map((gpu) => (
                                        <button
                                            key={gpu.index}
                                            onClick={() => setPinnedGpus((prev) => prev.includes(gpu.index) ? prev.filter((g) => g !== gpu.index) : [...prev, gpu.index].sort((a, b) => a - b))}
                                            className={`px-3 py-2 rounded-lg font-medium text-sm transition-all ${pinnedGpus.includes(gpu.index) ? 'bg-blue-600 text-white ring-2 ring-blue-400' : 'bg-slate-800 text-slate-400 hover:bg-slate-700'}`}
                                        >
                                            {gpu.label}
                                        </button>
                                    ))}
                                </div>
                                {pinnedGpus.length > 0 && (
                                    <label className="flex items-center gap-2 mt-3 cursor-pointer">
                                        <input
                                            type="checkbox"
                                            checked={lockGpus}
                                            onChange={(e) => setLockGpus(e.target.checked)}
                                            className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-blue-500 focus:ring-blue-500"
                                        />
                                        <span className="text-sm text-slate-400">Lock selected GPU(s) exclusively during workflow</span>
                                    </label>
                                )}
                                {!isBoltzCpLaunch && requestedGpuCount > 1 && (
                                    gpuOptions.length > 0 && gpuOptions.length < requestedGpuCount ? (
                                        <p role="alert" className="mt-2 text-xs text-warning">
                                            Requested {requestedGpuCount} GPUs, but the selected target currently reports {gpuOptions.length} GPU{gpuOptions.length === 1 ? '' : 's'}.
                                        </p>
                                    ) : pinnedGpus.length > 0 && pinnedGpus.length !== requestedGpuCount ? (
                                        <p role="alert" className="mt-2 text-xs text-warning">
                                            Selected {pinnedGpus.length} pinned GPU{pinnedGpus.length === 1 ? '' : 's'}, but this predictor requests {requestedGpuCount} GPUs. Select {requestedGpuCount} GPUs or switch GPU Pinning to Auto.
                                        </p>
                                    ) : pinnedGpus.length === 0 ? (
                                        <p className="mt-2 text-xs text-content-muted">
                                            Auto-assigning {requestedGpuCount} GPUs on the selected target.
                                        </p>
                                    ) : (
                                        <p className="mt-2 text-xs text-content-muted">
                                            Pinned to {requestedGpuCount} GPUs ({pinnedGpus.map((id) => `GPU ${id}`).join(', ')}).
                                        </p>
                                    )
                                )}
                            </>
                        )}
                        {boltzCpPlacementError && <p role="alert" className="mt-2 text-xs text-amber-200">{boltzCpPlacementError}</p>}
                        {isBoltzCpLaunch && <button type="button" onClick={() => { void refreshGpuTelemetry(); }} className="mt-2 rounded border border-slate-600 px-2 py-1 text-xs text-slate-200">Refresh GPU telemetry</button>}
                    </div>
                )}
            </div>

            <div>
                <label className="block text-sm font-medium text-slate-400 mb-3">Structure Predictor</label>
                {launchConfig.allowPredictorSelection ? (
                    <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-7 gap-3">
                        {predictorOptions.map((pred) => {
                            const isSelected = selectedPredictorId === pred.id || predictor === pred.id;
                            const selectedClass = pred.color === 'blue'
                                ? 'bg-blue-600/20 border-blue-500 text-blue-300'
                                : pred.color === 'green'
                                    ? 'bg-green-600/20 border-green-500 text-green-300'
                                    : pred.color === 'violet'
                                        ? 'bg-violet-600/20 border-violet-500 text-violet-300'
                                        : pred.color === 'indigo'
                                            ? 'bg-indigo-600/20 border-indigo-500 text-indigo-300'
                                            : pred.color === 'amber'
                                                ? 'bg-amber-600/20 border-amber-500 text-amber-300'
                                                : 'bg-accent/20 border-accent text-accent';
                            return (
                                <button
                                    key={pred.id}
                                    type="button"
                                    onClick={() => { if (!pred.disabled) setPredictor(pred.id); }}
                                    disabled={pred.disabled}
                                    title={pred.disabledReason}
                                    className={`p-3 rounded-lg border text-left transition-all ${isSelected ? selectedClass : pred.disabled ? 'bg-slate-900/60 border-slate-800 text-slate-600 cursor-not-allowed' : 'bg-slate-900 border-slate-700 text-slate-400 hover:border-slate-600'}`}
                                >
                                    <div className="font-medium mb-1 flex items-center justify-between gap-2">
                                        <span>{pred.name}</span>
                                        {pred.disabled && <span className="text-[10px] uppercase tracking-wide text-slate-500">Unavailable</span>}
                                    </div>
                                    <div className="text-xs opacity-70">{pred.desc}</div>
                                    {pred.disabledReason && <div className="text-[11px] text-amber-200 mt-2 leading-snug">{pred.disabledReason}</div>}
                                </button>
                            );
                        })}
                    </div>
                ) : (
                    <div className="rounded-lg border border-orange-500/30 bg-orange-500/10 px-4 py-3 text-sm text-orange-100">
                        <div className="font-medium">Fixed predictor</div>
                        <div className="mt-1 text-xs text-orange-100">Fixed predictor variant.</div>
                    </div>
                )}
                {(['both', 'all'].includes(String(initialValues?.saved_pred_method ?? initialValues?.pred_method ?? resolvedPredictorSelection.requestedSelection)) && predictionMode === 'complex') && (
                    <p className="mt-3 text-sm text-amber-100">Saved token: {initialValues?.saved_pred_method ?? initialValues?.pred_method ?? resolvedPredictorSelection.requestedSelection}. For both/all the current complex API executes Boltz + Protenix; this is not a reconstruction of historical engines. Current selection: {resolvedPredictorSelection.requestedSelection}.</p>
                )}
                {!resolvedPredictorSelection.valid && (
                    <div role="alert" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-sm text-amber-100">
                        <div className="font-semibold">Saved predictor in this launch context</div>
                        <div className="mt-1 text-xs text-amber-100">{resolvedPredictorSelection.error}</div>
                    </div>
                )}
            </div>
        </>
    );
}
