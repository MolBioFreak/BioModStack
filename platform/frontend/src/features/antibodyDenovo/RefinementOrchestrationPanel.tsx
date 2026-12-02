import type { PPIFlowStageMode } from '../../components/QualitySettingsPanel';
import { applyPpiFlowStageMode } from '../../components/qualitySettingsLogic';
import { ModelIntegrationControl } from '../../components/ModelIntegrationControl';
import { FrustratometerSettingsPanel } from '../../components/frustratometer/FrustratometerSettingsPanel';
import { ManualMutagenesisPanel } from './ManualMutagenesisPanel';
import type { RefinementPreset, SeqDesigner } from './types';
import type { AntibodyDenovoController } from './useAntibodyDenovoController';

interface RefinementOrchestrationPanelProps {
    controller: AntibodyDenovoController;
}

export const RefinementOrchestrationPanel = ({ controller }: RefinementOrchestrationPanelProps) => {
    const {
        initialValues, applyRefinementPreset, seqDesigner, setSeqDesigner, frustratometerIntegrationQuery, runFrustratometer,
        updateRunFrustratometer, frustratometerSettings, setFrustratometerSettings, runStructureValidation, setRunStructureValidation,
        structureValidator, setStructureValidator, qualitySettings, setQualitySettings, ppiflowStageMode,
        anyPpiFlowStageEnabled,
    } = controller;
    const {
        isRefinementMode, refinementSourceIsPpiFlow, refinementBlocksImmediatePpiFlowBackbone, refinementPreset, setRefinementPreset,
        useManualMutagenesis, setUseManualMutagenesis, setMutagenesisLaunchMode,
    } = controller.refinement;
    if (!isRefinementMode) return null;
    return (
        <div className="mb-6 rounded-lg border border-indigo-500/20 bg-indigo-500/5 p-4">
            <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
                <div>
                    <h3 className="text-sm font-medium text-indigo-200">Refinement Orchestration</h3>
                    <p className="mt-1 text-xs text-slate-400">
                        Use this form as the single approved relaunch path for selected designs. Stage presets below map onto the same workflow orchestrator used for full antibody runs.
                    </p>
                </div>
                <div className="flex flex-wrap gap-2">
                    {([
                        ['full_loop', 'Full Loop'],
                        ['fampnn_only', 'FAMPNN Only'],
                        ['validation_only', structureValidator === 'protenix' ? 'Protenix Only' : structureValidator === 'opendde' ? 'OpenDDE v2 Only' : structureValidator === 'esmfold2' ? 'ESMFold2 Only' : 'Boltz2 Only'],
                        ['ppiflow_only', 'PPIFlow Only'],
                        ['manual_mutagenesis', 'Manual Mutagenesis'],
                    ] as Array<[RefinementPreset, string]>).map(([preset, label]) => (
                        <button
                            key={preset}
                            type="button"
                            onClick={() => applyRefinementPreset(preset)}
                            className={`rounded-lg border px-3 py-2 text-xs transition-colors ${refinementPreset === preset
                                ? 'border-indigo-400 bg-indigo-500/20 text-indigo-100'
                                : 'border-slate-700 bg-slate-900/70 text-slate-300 hover:border-slate-600'
                                }`}
                        >
                            {label}
                        </button>
                    ))}
                </div>
            </div>

            <div className="mt-4 grid grid-cols-1 gap-3 lg:grid-cols-2 xl:grid-cols-4">
                <label className="rounded-lg border border-slate-700 bg-slate-900/70 px-3 py-2 text-xs text-slate-300">
                    <div className="flex items-center justify-between gap-3">
                        <span>Sequence redesign</span>
                        <input
                            type="checkbox"
                            checked={seqDesigner !== 'none'}
                            onChange={(e) => {
                                setRefinementPreset('custom');
                                setUseManualMutagenesis(false);
                                setSeqDesigner(e.target.checked ? 'fampnn' : 'none');
                            }}
                            className="h-4 w-4 rounded border-slate-700 bg-slate-950 text-indigo-500 focus:ring-indigo-500"
                        />
                    </div>
                    <select
                        value={seqDesigner}
                        onChange={(e) => {
                            const next = e.target.value as SeqDesigner;
                            setRefinementPreset('custom');
                            setUseManualMutagenesis(false);
                            setSeqDesigner(next);
                        }}
                        className="mt-2 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200 disabled:opacity-50"
                        disabled={seqDesigner === 'none'}
                    >
                        <option value="fampnn">FAMPNN</option>
                        <option value="caliby">Caliby</option>
                        {(seqDesigner === 'antifold' || initialValues?.seq_design_antifold === true) && <option value="antifold">AntiFold (saved antibody operation)</option>}
                        <option value="proteinmpnn">ProteinMPNN</option>
                    </select>
                </label>

                <label className="rounded-lg border border-slate-700 bg-slate-900/70 px-3 py-2 text-xs text-slate-300">
                    <div className="flex items-center justify-between gap-3">
                        <span>PPIFlow stage</span>
                    </div>
                    <select
                        value={ppiflowStageMode}
                        onChange={(e) => {
                            const next = e.target.value as PPIFlowStageMode;
                            setRefinementPreset('custom');
                            setUseManualMutagenesis(false);
                            setQualitySettings((current) => applyPpiFlowStageMode(current, next));
                        }}
                        className="mt-2 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200"
                    >
                        <option value="off">Off</option>
                        <option value="post_rfantibody" disabled={refinementBlocksImmediatePpiFlowBackbone}>
                            Backbone refine after RFantibody
                        </option>
                        {refinementSourceIsPpiFlow && (
                            <option value="post_ppiflow">
                                Reattempt from PPIFlow output
                            </option>
                        )}
                        <option value="post_fampnn">Maturation after FA-MPNN</option>
                        <option value="both" disabled={refinementBlocksImmediatePpiFlowBackbone}>
                            Run both stages
                        </option>
                    </select>
                    <div className="mt-2 text-[11px] text-slate-500">
                        Sequence-free backbone refinement runs before FA-MPNN. Maturation runs after FA-MPNN on sequenced candidates.
                    </div>
                    {refinementSourceIsPpiFlow && (
                        <div className="mt-2 text-[11px] text-amber-300">
                            This relaunch starts from prior PPIFlow outputs. Use the post-PPIFlow reattempt mode for another sequence-free pass.
                            Strict anchor requirement defaults off there to avoid the zero-anchor failure seen on recursive backbone-refine launches.
                        </div>
                    )}
                    {refinementBlocksImmediatePpiFlowBackbone && (
                        <div className="mt-2 text-[11px] text-amber-300">
                            This relaunch starts from downstream outputs, so immediate post-RFantibody PPIFlow backbone refinement is disabled here.
                            Use sequence design first, then optionally run post-FA-MPNN PPIFlow maturation.
                        </div>
                    )}
                    {anyPpiFlowStageEnabled && (
                        <div className="mt-2 text-[11px] text-teal-300">
                            Orchestrated child jobs • {qualitySettings.maturation_designs_per_job} PDB{qualitySettings.maturation_designs_per_job === 1 ? '' : 's'} per PPIFlow child
                        </div>
                    )}
                </label>

                <label className="rounded-lg border border-slate-700 bg-slate-900/70 px-3 py-2 text-xs text-slate-300">
                    <div className="flex items-center justify-between gap-3">
                        <span>Structure validation</span>
                        <input
                            type="checkbox"
                            checked={runStructureValidation}
                            onChange={(e) => {
                                setRefinementPreset('custom');
                                setUseManualMutagenesis(false);
                                setRunStructureValidation(e.target.checked);
                            }}
                            className="h-4 w-4 rounded border-slate-700 bg-slate-950 text-indigo-500 focus:ring-indigo-500"
                        />
                    </div>
                    <select
                        value={structureValidator}
                        onChange={(e) => {
                            setRefinementPreset('custom');
                            setStructureValidator(e.target.value as 'boltz2' | 'protenix' | 'esmfold2' | 'opendde');
                        }}
                        className="mt-2 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200 disabled:opacity-50"
                        disabled={!runStructureValidation}
                    >
                        <option value="boltz2">Boltz-2</option>
                        <option value="protenix">Protenix</option>
                        <option value="opendde">OpenDDE v2</option>
                        <option value="esmfold2">ESMFold2</option>
                    </select>
                </label>

                <div className="rounded-lg border border-slate-700 bg-slate-900/70 px-3 py-2 text-xs text-slate-300">
                    <ModelIntegrationControl
                        modelId="pytorch_frustratometer"
                        workflowId="antibody_design"
                        checked={runFrustratometer}
                        onChange={(checked) => {
                            setRefinementPreset('custom');
                            setUseManualMutagenesis(false);
                            updateRunFrustratometer(checked);
                        }}
                        fallbackLabel="Frustration analysis"
                        integration={frustratometerIntegrationQuery.data}
                        settingsControl=<FrustratometerSettingsPanel value={frustratometerSettings} onChange={setFrustratometerSettings} />
                    />
                </div>
            </div>

            <div className="mt-4 rounded-lg border border-emerald-500/20 bg-slate-950/70 p-3">
                <label className="flex items-center justify-between gap-3 text-xs text-emerald-200">
                    <span>Mutation methodology</span>
                    <input
                        type="checkbox"
                        checked={useManualMutagenesis}
                        onChange={(e) => {
                            const enabled = e.target.checked;
                            setUseManualMutagenesis(enabled);
                            setRefinementPreset(enabled ? 'manual_mutagenesis' : 'custom');
                            if (enabled) {
                                setMutagenesisLaunchMode('seeded_refinement');
                            }
                        }}
                        className="h-4 w-4 rounded border-slate-700 bg-slate-950 text-emerald-500 focus:ring-emerald-500"
                    />
                </label>
                <p className="mt-1 text-[11px] text-slate-500">
                    Launch manual sequence variants from this workflow UI. Substitutions keep sequence length fixed. CDR indels change loop length and rely on the predictor to rebuild the resulting backbone.
                </p>

                    <ManualMutagenesisPanel controller={controller} />
                </div>
            </div>
    );
};
