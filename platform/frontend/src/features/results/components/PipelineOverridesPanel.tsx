import { Suspense } from 'react';
import { ModelIntegrationControl } from '../../../components/ModelIntegrationControl';
import { FrustratometerSettingsPanel } from '../lazyComponents';
import { useResultsView } from '../resultsViewContext';

export function PipelineOverridesPanel() {
    const {
        frustratometerIntegrationQuery,
        pipelineOverrides,
        setPipelineOverrides,
        frustratometerSettings,
        setFrustratometerSettings,
        workflowOnlyRefinement,
        showParamOverrides,
    } = useResultsView();
    const frustratometerSettingsControl = (
        <Suspense fallback={null}>
            <FrustratometerSettingsPanel
                value={frustratometerSettings}
                onChange={setFrustratometerSettings}
                compact
            />
        </Suspense>
    );
    if (workflowOnlyRefinement || !showParamOverrides) return null;
    return (
        <div className="mt-4 border-t border-slate-700/50 pt-4">
            <div className="text-xs text-indigo-300 font-medium mb-3">Pipeline Add-ons & Overrides</div>
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-7 gap-4">
                <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600 cursor-pointer">
                    <input
                        type="checkbox"
                        checked={pipelineOverrides.run_structure_validation}
                        onChange={(e) => setPipelineOverrides(prev => ({ ...prev, run_structure_validation: e.target.checked }))}
                        className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-indigo-500 focus:ring-indigo-500 focus:ring-offset-slate-900"
                    />
                    Structure Validation
                </label>

                <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600 cursor-pointer">
                    <span className="text-slate-400">Validator:</span>
                    <select
                        value={pipelineOverrides.structure_validator}
                        onChange={(e) => setPipelineOverrides(prev => ({ ...prev, structure_validator: e.target.value }))}
                        disabled={!pipelineOverrides.run_structure_validation}
                        className="bg-transparent border-none text-indigo-300 focus:ring-0 p-0 text-xs w-full disabled:opacity-50 outline-none"
                    >
                        <option value="boltz2">Boltz-2</option>
                        <option value="protenix">Protenix</option>
                    </select>
                </label>

                <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600 cursor-pointer">
                    <input
                        type="checkbox"
                        checked={pipelineOverrides.run_ppiflow}
                        onChange={(e) => setPipelineOverrides(prev => ({ ...prev, run_ppiflow: e.target.checked }))}
                        className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-indigo-500 focus:ring-indigo-500 focus:ring-offset-slate-900"
                    />
                    PPIFlow Maturation
                </label>

                <label className="rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600">
                    <div className="flex items-center justify-between gap-3">
                        <span className="text-slate-400">Redesign temp</span>
                        <input
                            type="number"
                            min={0.0001}
                            max={1}
                            step={0.0001}
                            value={pipelineOverrides.maturation_redesign_temp}
                            onChange={(e) => {
                                const next = Number(e.target.value);
                                setPipelineOverrides(prev => ({
                                    ...prev,
                                    maturation_redesign_temp: Number.isFinite(next)
                                        ? Math.min(1, Math.max(0.0001, next))
                                        : prev.maturation_redesign_temp,
                                }));
                            }}
                            disabled={!pipelineOverrides.run_ppiflow}
                            className="w-24 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-right text-xs text-slate-200 outline-none focus:border-indigo-500 disabled:opacity-50"
                        />
                    </div>
                    <div className="mt-1 text-[10px] text-slate-500">
                        Sent as `maturation_redesign_temp` with quick PPIFlow launches.
                    </div>
                </label>

                <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600 cursor-pointer">
                    <input
                        type="checkbox"
                        checked={pipelineOverrides.lock_target_chains}
                        onChange={(e) => setPipelineOverrides(prev => ({ ...prev, lock_target_chains: e.target.checked }))}
                        className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-indigo-500 focus:ring-indigo-500 focus:ring-offset-slate-900"
                    />
                    Lock Target Chains
                </label>

                <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600 cursor-pointer">
                    <input
                        type="checkbox"
                        checked={pipelineOverrides.lock_antibody_framework}
                        onChange={(e) => setPipelineOverrides(prev => ({ ...prev, lock_antibody_framework: e.target.checked }))}
                        className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-indigo-500 focus:ring-indigo-500 focus:ring-offset-slate-900"
                    />
                    Lock Framework
                </label>

                <div className="rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300">
                    <ModelIntegrationControl
                        modelId="pytorch_frustratometer"
                        workflowId="antibody_design"
                        checked={pipelineOverrides.run_frustratometer}
                        onChange={(checked) => setPipelineOverrides(prev => ({ ...prev, run_frustratometer: checked }))}
                        fallbackLabel="Frustration analysis"
                        integration={frustratometerIntegrationQuery.data}
                        settingsControl={frustratometerSettingsControl}
                    />
                </div>

                <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600 cursor-pointer">
                    <input
                        type="checkbox"
                        checked={pipelineOverrides.interactive_gating}
                        onChange={(e) => setPipelineOverrides(prev => ({ ...prev, interactive_gating: e.target.checked }))}
                        className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-indigo-500 focus:ring-indigo-500 focus:ring-offset-slate-900"
                    />
                    Interactive Gating
                </label>
            </div>
            <p className="mt-3 text-[10px] text-slate-500">
                These settings will augment the base preset of the action button you click below.
                For example, checking "Structure Validation" and clicking "FAMPNN" will run FAMPNN followed immediately by your chosen validator.
            </p>
        </div>
    );
}
