import type { BoltzApiEstimateResponse, BoltzApiProviderStatus } from '../../lib/api';
import { BoltzApiNativeSettingsPanel } from '../../components/BoltzApiNativeSettings';
import { FoldCpTopologyControl } from '../../components/FoldCpTopologyControl';
import { ModelDocumentationLinks, type ModelDocumentationTopic } from '../../components/ModelDocumentationLinks';
import {
    BOLTZ_MAX_PARALLEL_SAMPLES_HELP_TEXT,
    BOLTZ_NUM_SAMPLES_HELP_TEXT,
    BOLTZ_QUALITY_PRESETS,
    resolveBoltzSamplingStepsFromSlider,
    type deriveBoltzCpGpuLaunchSettings,
    type getBoltzQualitySliderState,
} from '../../components/structurePredictionUiState.js';
import { clampRecyclingSteps, clampSamplingSteps } from './helpers';

interface BoltzApiPanelProps {
    structureDocumentationTopics?: ModelDocumentationTopic[];
    boltzApiStatus: BoltzApiProviderStatus | null;
    boltzUseMsa: boolean;
    setBoltzUseMsa: (v: boolean) => void;
    boltzNumSamples: number;
    setBoltzNumSamples: (v: number) => void;
    boltzApiEstimate: BoltzApiEstimateResponse | null;
    boltzApiEstimateApproved: boolean;
    setBoltzApiEstimateApproved: (v: boolean) => void;
    boltzApiEstimateError: string | null;
}

export function BoltzApiPanel({
    structureDocumentationTopics = ['boltz2'],
    boltzApiStatus,
    boltzUseMsa,
    setBoltzUseMsa,
    boltzNumSamples,
    setBoltzNumSamples,
    boltzApiEstimate,
    boltzApiEstimateApproved,
    setBoltzApiEstimateApproved,
    boltzApiEstimateError,
}: BoltzApiPanelProps) {
    return (
        <div className="border border-blue-500/40 bg-blue-500/5 rounded-lg p-4 space-y-4" data-bms-boltz-api-submit="true">
            <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                    <h3 className="text-sm font-semibold text-blue-300">Boltz API submission</h3>
                    <p className="mt-1 text-xs text-slate-400">Estimate and approve provider charge to queue a remote Boltz-2.1 run.</p>
                </div>
                <span className={`rounded-full border px-2.5 py-1 text-[11px] font-medium ${boltzApiStatus?.available
                    ? 'border-emerald-400/30 bg-emerald-500/10 text-emerald-200'
                    : 'border-amber-400/30 bg-amber-500/10 text-amber-200'
                }`}>
                    {boltzApiStatus?.available ? 'Provider configured' : 'Provider unavailable'}
                </span>
            </div>
            {boltzApiStatus && !boltzApiStatus.available && (
                <div className="rounded-lg border border-amber-500/25 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                    {boltzApiStatus.message}
                </div>
            )}
            <ModelDocumentationLinks
                topics={structureDocumentationTopics}
                summary="Remote Boltz-2.1 API execution; official Boltz docs and paper linked above."
                compact
            />
            <BoltzApiNativeSettingsPanel status={boltzApiStatus} />
            <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                <div>
                    <label className="text-xs text-slate-400 block mb-1">Provider model</label>
                    <div className="rounded border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white">Boltz-2.1</div>
                </div>
                <div>
                    <label className="text-xs text-slate-400 block mb-1">Use provider MSA</label>
                    <select
                        value={boltzUseMsa ? 'true' : 'false'}
                        onChange={(event) => setBoltzUseMsa(event.target.value === 'true')}
                        className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-2 text-white text-sm"
                    >
                        <option value="true">Yes</option>
                        <option value="false">No</option>
                    </select>
                </div>
                <div>
                    <label className="text-xs text-slate-400 block mb-1">Samples</label>
                    <input
                        type="number"
                        value={Math.min(10, boltzNumSamples)}
                        onChange={(event) => setBoltzNumSamples(Math.max(1, Math.min(10, Number.parseInt(event.target.value, 10) || 1)))}
                        min={1}
                        max={10}
                        className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-2 text-white text-sm"
                    />
                </div>
            </div>
            {boltzApiEstimate && (
                <div className="rounded-lg border border-emerald-500/25 bg-emerald-500/5 p-3 space-y-3">
                    <div className="text-xs font-medium text-emerald-200">Current provider estimate</div>
                    <pre className="overflow-x-auto whitespace-pre-wrap break-words text-xs text-slate-300">{JSON.stringify(boltzApiEstimate.estimate, null, 2)}</pre>
                    <label className="flex items-start gap-3 text-sm text-slate-200">
                        <input
                            type="checkbox"
                            checked={boltzApiEstimateApproved}
                            onChange={(event) => setBoltzApiEstimateApproved(event.target.checked)}
                            className="mt-0.5 h-4 w-4 rounded border-slate-600 bg-slate-900 text-blue-500"
                        />
                        <span>I approve this provider estimate and authorize queueing the remote job.</span>
                    </label>
                </div>
            )}
            {boltzApiEstimateError && (
                <div className="rounded-lg border border-red-500/25 bg-red-500/10 px-3 py-2 text-xs text-red-200">{boltzApiEstimateError}</div>
            )}
        </div>
    );
}

interface BoltzSettingsPanelProps {
    isBoltzCpLaunch: boolean;
    showMsaControls: boolean;
    structureDocumentationTopics: ModelDocumentationTopic[];
    boltzUsePotentials: boolean;
    setBoltzUsePotentials: (v: boolean) => void;
    boltzUseMsa: boolean;
    setBoltzUseMsa: (v: boolean) => void;
    boltzRecyclingSteps: number;
    setBoltzRecyclingSteps: (v: number) => void;
    boltzSamplingSteps: number;
    setBoltzSamplingSteps: (v: number) => void;
    boltzQualityState: ReturnType<typeof getBoltzQualitySliderState>;
    bcpCpTopology?: '2d' | '1d';
    setBcpCpTopology: (v: '2d' | '1d' | undefined) => void;
    bcpRequestedSizeCp: number;
    setBcpRequestedSizeCp: (v: number) => void;
    boltzCpGpuSettings: ReturnType<typeof deriveBoltzCpGpuLaunchSettings>;
    bcpOutputFormat: 'mmcif' | 'pdb';
    setBcpOutputFormat: (v: 'mmcif' | 'pdb') => void;
    bcpSeed: string;
    setBcpSeed: (v: string) => void;
    bcpWriteFullPae: boolean;
    setBcpWriteFullPae: (v: boolean) => void;
    boltzNumSamples: number;
    setBoltzNumSamples: (v: number) => void;
    boltzMaxParallelSamples: number;
    setBoltzMaxParallelSamples: (v: number) => void;
    boltzGpuCount?: number;
    setBoltzGpuCount?: (v: number) => void;
    boltzMethod: string;
    setBoltzMethod: (v: string) => void;
    conditioningMethods: string[];
}

export function BoltzSettingsPanel({
    isBoltzCpLaunch,
    showMsaControls,
    structureDocumentationTopics,
    boltzUsePotentials,
    setBoltzUsePotentials,
    boltzUseMsa,
    setBoltzUseMsa,
    boltzRecyclingSteps,
    setBoltzRecyclingSteps,
    boltzSamplingSteps,
    setBoltzSamplingSteps,
    boltzQualityState,
    bcpCpTopology,
    setBcpCpTopology,
    bcpRequestedSizeCp,
    setBcpRequestedSizeCp,
    boltzCpGpuSettings,
    bcpOutputFormat,
    setBcpOutputFormat,
    bcpSeed,
    setBcpSeed,
    bcpWriteFullPae,
    setBcpWriteFullPae,
    boltzNumSamples,
    setBoltzNumSamples,
    boltzMaxParallelSamples,
    setBoltzMaxParallelSamples,
    boltzGpuCount = 1,
    setBoltzGpuCount,
    boltzMethod,
    setBoltzMethod,
    conditioningMethods,
}: BoltzSettingsPanelProps) {
    return (
        <div className="border border-slate-700/50 rounded-lg p-4 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <h3 className="text-sm font-semibold text-blue-400">{isBoltzCpLaunch ? 'NVIDIA Fold-CP Settings' : 'Boltz-2 Settings'}</h3>
                <span className="rounded-full border border-blue-500/30 bg-blue-500/10 px-2.5 py-1 text-[11px] font-medium text-blue-200">
                    {isBoltzCpLaunch ? 'OEM context parallelism' : 'Model controls'}
                </span>
            </div>
            <ModelDocumentationLinks
                topics={structureDocumentationTopics}
                summary={isBoltzCpLaunch ? 'OEM DTensor context-parallel Boltz (2D / 1D).' : 'Runtime knobs below; model docs linked above.'}
                compact
            />

            {!isBoltzCpLaunch && (
                <div className="flex items-center gap-3 p-3 bg-slate-900/50 rounded-lg border border-slate-700/50">
                    <input
                        type="checkbox"
                        id="boltz-potentials"
                        checked={boltzUsePotentials}
                        onChange={(e) => setBoltzUsePotentials(e.target.checked)}
                        className="w-4 h-4 rounded bg-slate-900 border-slate-700 text-blue-600"
                    />
                    <label htmlFor="boltz-potentials" className="cursor-pointer">
                        <span className="text-slate-200 font-medium">Use Potentials (Boltz-2x)</span>
                        <p className="text-xs text-slate-500">physics/FK steering potentials; use batching for high sample counts.</p>
                    </label>
                </div>
            )}

            <div className={`grid grid-cols-1 ${showMsaControls ? 'md:grid-cols-2' : ''} gap-4`}>
                {showMsaControls && (
                    <div>
                        <label className="text-xs text-slate-400 block mb-1">Use MSA</label>
                        <select
                            value={boltzUseMsa ? 'true' : 'false'}
                            onChange={(e) => setBoltzUseMsa(e.target.value === 'true')}
                            className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                        >
                            <option value="true">Yes</option>
                            <option value="false">No</option>
                        </select>
                    </div>
                )}
                <div>
                    <label className="text-xs text-slate-400 block mb-1">Recycling Steps</label>
                    <input
                        type="number"
                        aria-label="Recycling Steps"
                        value={boltzRecyclingSteps}
                        onChange={(e) => setBoltzRecyclingSteps(clampRecyclingSteps(e.target.value, isBoltzCpLaunch ? 16 : 10))}
                        min={1}
                        max={isBoltzCpLaunch ? 16 : 10}
                        className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                    />
                </div>
            </div>

            <div className="rounded-lg border border-blue-500/20 bg-blue-500/5 p-4 space-y-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                        <label className="text-xs text-blue-100/80 block mb-1">Sampling Quality</label>
                        <div className="text-sm text-slate-200">{boltzQualityState.label} · {boltzSamplingSteps} sampling steps</div>
                        <p className="text-xs text-slate-400 mt-1">Default: 200-step High; custom step counts editable below.</p>
                    </div>
                    <div className="text-right text-xs text-slate-400">
                        <div>{boltzUseMsa ? 'MSA-enabled' : 'Sequence-only (No MSA)'}</div>
                    </div>
                </div>
                <div className="grid grid-cols-3 gap-2">
                    {BOLTZ_QUALITY_PRESETS.map((preset) => {
                        const isActive = boltzQualityState.presetId === preset.id;
                        return (
                            <button
                                key={preset.id}
                                type="button"
                                onClick={() => setBoltzSamplingSteps(clampSamplingSteps(preset.samplingSteps, isBoltzCpLaunch ? 500 : 1000))}
                                className={`rounded-lg border px-3 py-2 text-left transition-colors ${isActive
                                    ? 'border-blue-400 bg-blue-500/15 text-blue-100'
                                    : 'border-slate-700 bg-slate-900/70 text-slate-300 hover:border-slate-500'
                                }`}
                            >
                                <div className="text-sm font-medium">{preset.label}</div>
                                <div className="text-xs text-slate-400 mt-1">{preset.samplingSteps} steps</div>
                            </button>
                        );
                    })}
                </div>
                <div>
                    <input
                        type="range"
                        min={0}
                        max={boltzQualityState.sliderMax}
                        value={boltzQualityState.sliderValue}
                        onChange={(e) => setBoltzSamplingSteps(clampSamplingSteps(
                            resolveBoltzSamplingStepsFromSlider({ currentSamplingSteps: boltzSamplingSteps, sliderValue: Number(e.target.value) }),
                            isBoltzCpLaunch ? 500 : 1000,
                        ))}
                        className="w-full accent-blue-500"
                    />
                    <div className={`mt-2 grid text-[11px] text-slate-500 ${boltzQualityState.presetId === 'custom' ? 'grid-cols-4' : 'grid-cols-3'}`}>
                        {BOLTZ_QUALITY_PRESETS.map((preset) => (
                            <div key={preset.id} className="text-center">{preset.label}</div>
                        ))}
                        {boltzQualityState.presetId === 'custom' && <div className="text-center">Custom</div>}
                    </div>
                </div>
                <div className="max-w-xs">
                    <label className="text-xs text-slate-400 block mb-1">
                        {boltzQualityState.presetId === 'custom' ? 'Custom sampling steps' : 'Sampling Steps'}
                    </label>
                    <input
                        type="number"
                        aria-label="Sampling Steps"
                        value={boltzSamplingSteps}
                        onChange={(e) => setBoltzSamplingSteps(clampSamplingSteps(e.target.value, isBoltzCpLaunch ? 500 : 1000))}
                        min={1}
                        max={isBoltzCpLaunch ? 500 : 1000}
                        className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                    />
                </div>
            </div>

            {isBoltzCpLaunch && (
                <div className="rounded-lg border border-orange-500/20 bg-orange-500/5 p-4 space-y-4">
                    <FoldCpTopologyControl value={bcpCpTopology} onChange={setBcpCpTopology} />
                    <div>
                        <label className="text-xs text-orange-100 block mb-1">Context Parallel Size Request</label>
                        <input
                            type="number"
                            value={bcpRequestedSizeCp}
                            onChange={(e) => setBcpRequestedSizeCp(Math.max(1, Math.min(16, Number.parseInt(e.target.value || '1', 10) || 1)))}
                            min={1}
                            max={16}
                            className="w-full max-w-xs bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                        />
                        <p className="mt-2 text-xs text-slate-400">
                            Current GPU resolution: {boltzCpGpuSettings.gpuIds || 'unavailable'} → size_cp {boltzCpGpuSettings.sizeCp}.
                            {boltzCpGpuSettings.error && <span role="alert"> {boltzCpGpuSettings.error}</span>}
                        </p>
                    </div>
                    <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                        <div>
                            <label className="text-xs text-slate-400 block mb-1">Output Format</label>
                            <select
                                value={bcpOutputFormat}
                                onChange={(e) => setBcpOutputFormat(e.target.value === 'pdb' ? 'pdb' : 'mmcif')}
                                className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                            >
                                <option value="mmcif">mmCIF</option>
                                <option value="pdb">PDB</option>
                            </select>
                        </div>
                        <div>
                            <label className="text-xs text-slate-400 block mb-1">Seed</label>
                            <input
                                type="text"
                                value={bcpSeed}
                                onChange={(e) => setBcpSeed(e.target.value.replace(/[^0-9-]/g, ''))}
                                placeholder="optional"
                                className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                            />
                        </div>
                        <label className="flex items-center gap-3 rounded-lg border border-slate-700/60 bg-slate-900/40 px-3 py-2 text-sm text-slate-200">
                            <input
                                type="checkbox"
                                checked={bcpWriteFullPae}
                                onChange={(e) => setBcpWriteFullPae(e.target.checked)}
                                className="w-4 h-4 rounded bg-slate-900 border-slate-700 text-orange-500"
                            />
                            <span>Write full PAE matrix</span>
                        </label>
                    </div>
                </div>
            )}

            <div className={`grid ${isBoltzCpLaunch ? 'grid-cols-1' : 'grid-cols-2'} gap-4`}>
                <div>
                    <label className="text-xs text-slate-400 block mb-1">Num Samples</label>
                    <input
                        type="number"
                        value={boltzNumSamples}
                        onChange={(e) => setBoltzNumSamples(Math.max(1, Math.min(32, parseInt(e.target.value) || 1)))}
                        min={1}
                        max={32}
                        title={BOLTZ_NUM_SAMPLES_HELP_TEXT}
                        className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                    />
                    <p className="mt-1 text-[11px] leading-snug text-slate-500">Ranked candidates to generate (model_0 is top).</p>
                </div>
                {!isBoltzCpLaunch && (
                    <div>
                        <label className="text-xs text-slate-400 block mb-1">Denoiser Chunk Limit</label>
                        <input
                            type="number"
                            value={boltzMaxParallelSamples}
                            onChange={(e) => setBoltzMaxParallelSamples(Math.max(1, Math.min(boltzNumSamples, parseInt(e.target.value) || 1)))}
                            min={1}
                            max={boltzNumSamples}
                            title={BOLTZ_MAX_PARALLEL_SAMPLES_HELP_TEXT}
                            className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                        />
                        <p className="mt-1 text-[11px] leading-snug text-slate-500">Max parallel diffusion chunks per pass (lower cuts VRAM).</p>
                    </div>
                )}
            </div>

            {!isBoltzCpLaunch && (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div>
                        <label className="text-xs text-slate-400 block mb-1">Conditioning Method</label>
                        <select
                            value={boltzMethod}
                            onChange={(e) => setBoltzMethod(e.target.value)}
                            className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                        >
                            <option value="">None (Standard Folding)</option>
                            {Array.from(new Set([...conditioningMethods, boltzMethod])).filter(Boolean).map((method) => (
                                <option key={method} value={method}>{method}</option>
                            ))}
                        </select>
                    </div>
                    <div>
                        <label className="text-xs text-content-muted block mb-1">GPUs (Sharded)</label>
                        <input
                            type="number"
                            aria-label="Boltz-2 GPUs (Sharded)"
                            value={boltzGpuCount}
                            onChange={(e) => setBoltzGpuCount?.(Math.max(1, Math.min(16, Number.parseInt(e.target.value, 10) || 1)))}
                            min={1}
                            max={16}
                            step={1}
                            className="w-full bg-surface border border-border-primary rounded px-2 py-1.5 text-content-primary text-sm"
                        />
                        <p className="mt-1 text-[11px] leading-snug text-content-muted">Single-host multi-GPU sharding via colabfold-cuda (1–16).</p>
                    </div>
                </div>
            )}
        </div>
    );
}
