import React from 'react';
import type { PPIFlowRegionMode, QualitySettings, UpdateQualitySetting } from './types';

interface PpiFlowMaturationAndPathsFieldsProps {
    settings: QualitySettings;
    updateSetting: UpdateQualitySetting;
    updateSettings: (updates: Partial<QualitySettings>) => void;
    defaultCheckpointPath: string;
    overrideEnabled: boolean;
    setOverrideEnabled: (value: boolean) => void;
    backboneStageEnabled: boolean;
    maturationStageEnabled: boolean;
}

export const PpiFlowMaturationAndPathsFields: React.FC<PpiFlowMaturationAndPathsFieldsProps> = ({
    settings,
    updateSetting,
    updateSettings,
    defaultCheckpointPath,
    overrideEnabled,
    setOverrideEnabled,
    backboneStageEnabled,
    maturationStageEnabled,
}) => (
    <>
        <div className="grid grid-cols-2 gap-4">
            <div>
                <div className="mb-1 flex items-center justify-between gap-3">
                    <label className="block text-xs text-slate-500">
                        Redesign Temperature <span className="text-slate-600">({settings.maturation_redesign_temp.toFixed(4)})</span>
                    </label>
                    <input
                        type="number"
                        min={0.0001}
                        max={1}
                        step={0.0001}
                        value={settings.maturation_redesign_temp}
                        onChange={(e) => {
                            const next = Number(e.target.value);
                            if (!Number.isFinite(next)) return;
                            updateSetting('maturation_redesign_temp', Math.min(1, Math.max(0.0001, next)));
                        }}
                        className="w-28 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-right text-xs text-slate-200 outline-none focus:border-teal-500"
                    />
                </div>
                <input
                    type="range"
                    min={-4}
                    max={0}
                    step={0.1}
                    value={Math.log10(settings.maturation_redesign_temp)}
                    onChange={(e) => updateSetting('maturation_redesign_temp', Math.pow(10, parseFloat(e.target.value)))}
                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-teal-500"
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>0.0001</span>
                    <span>0.01</span>
                    <span>1.0</span>
                </div>
                <p className="text-[10px] text-slate-600 mt-1">
                    Lower temperature = more conservative redesign.
                </p>
            </div>

            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Redesign Steps <span className="text-slate-600">({settings.maturation_redesign_steps})</span>
                </label>
                <input
                    type="range"
                    min={50}
                    max={500}
                    step={50}
                    value={settings.maturation_redesign_steps}
                    onChange={(e) => updateSetting('maturation_redesign_steps', parseInt(e.target.value))}
                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-teal-500"
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>50</span>
                    <span>250</span>
                    <span>500</span>
                </div>
                <p className="text-[10px] text-slate-600 mt-1">
                    More steps increases refinement fidelity but costs time.
                </p>
            </div>
        </div>

        <div className="grid grid-cols-2 gap-4">
            <div>
                <label className="flex items-center gap-2 text-xs text-slate-400">
                    <input
                        type="checkbox"
                        checked={settings.maturation_redesign_enabled}
                        onChange={(e) => updateSetting('maturation_redesign_enabled', e.target.checked)}
                        className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-teal-600 focus:ring-teal-500"
                    />
                    Redesign after partial flow
                </label>
                <p className="text-[10px] text-slate-600 mt-1">
                    Runs a second FAMPNN pass to refresh non-anchor residues.
                </p>
            </div>

            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Redesign Top N <span className="text-slate-600">({settings.maturation_redesign_top_n})</span>
                </label>
                <input
                    type="range"
                    min={0}
                    max={50}
                    step={1}
                    value={settings.maturation_redesign_top_n}
                    onChange={(e) => updateSetting('maturation_redesign_top_n', parseInt(e.target.value))}
                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-teal-500"
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>0 (all)</span>
                    <span>25</span>
                    <span>50</span>
                </div>
                <p className="text-[10px] text-slate-600 mt-1">
                    Selects top designs by the active partial-flow objective.
                </p>
            </div>
        </div>

        <div className="grid grid-cols-2 gap-4">
            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Filter Percentile <span className="text-slate-600">({settings.maturation_filter_percentile || 0}%)</span>
                </label>
                <input
                    type="range"
                    min={0}
                    max={50}
                    step={5}
                    value={settings.maturation_filter_percentile}
                    onChange={(e) => updateSetting('maturation_filter_percentile', parseInt(e.target.value))}
                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-teal-500"
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>0 (off)</span>
                    <span>25</span>
                    <span>50</span>
                </div>
                <p className="text-[10px] text-slate-600 mt-1">
                    Keep only the top percentile of matured designs by the active objective score.
                </p>
            </div>

            <div>
                <label className="block text-xs text-slate-500 mb-1">Maturation Design Mode</label>
                <select
                    value={settings.maturation_design_mode}
                    onChange={(e) => updateSetting('maturation_design_mode', e.target.value)}
                    className="w-full bg-slate-800 border border-slate-700 rounded px-2 py-1 text-sm text-slate-300"
                >
                    <option value="inherit">Inherit from workflow</option>
                    <option value="cdr_only">CDR Only</option>
                    <option value="cdr_selective">CDR Selective</option>
                    <option value="framework_allowed">Framework Allowed</option>
                    <option value="full_design">Full Design</option>
                </select>
                <p className="text-[10px] text-slate-600 mt-1">
                    Inherit uses the main workflow design mode. Override only if needed.
                </p>
                <p className="text-[10px] text-slate-600 mt-1">
                    PPIFlow redesign also honors the sequence-design protection toggles below: target chains can stay locked, and framework residues can remain fixed outside active CDRs.
                </p>
            </div>
        </div>

        <div className="grid grid-cols-2 gap-4">
            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Designs per Maturation Job <span className="text-slate-600">({settings.maturation_designs_per_job})</span>
                </label>
                <input
                    type="range"
                    min={1}
                    max={1000}
                    step={1}
                    value={settings.maturation_designs_per_job}
                    onChange={(e) => updateSetting('maturation_designs_per_job', parseInt(e.target.value))}
                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-teal-500"
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>1</span>
                    <span>500</span>
                    <span>1000</span>
                </div>
                <p className="text-[10px] text-slate-600 mt-1">
                    Controls orchestration batching only.
                </p>
            </div>

            <div>
                <label className="block text-xs text-slate-500 mb-1">Checkpoint</label>
                <select
                    value={settings.ppiflow_checkpoint}
                    onChange={(e) => updateSetting('ppiflow_checkpoint', e.target.value)}
                    className="w-full bg-slate-800 border border-slate-700 rounded px-2 py-1 text-sm text-slate-300"
                >
                    <option value="nanobody">Nanobody</option>
                    <option value="antibody">Antibody</option>
                    <option value="binder">Binder</option>
                </select>
                <p className="text-[10px] text-slate-600 mt-1">
                    Selects which PPIFlow weights to use. Override below for a specific ckpt path.
                </p>
            </div>
        </div>

        <div className="space-y-2">
            <label className="flex items-center gap-2 text-xs text-slate-400">
                <input
                    type="checkbox"
                    checked={overrideEnabled}
                    onChange={(e) => {
                        if (e.target.checked) {
                            setOverrideEnabled(true);
                            return;
                        }
                        setOverrideEnabled(false);
                        updateSettings({
                            ppiflow_heavy_chain: '',
                            ppiflow_light_chain: '',
                            ppiflow_antigen_chain: '',
                        });
                    }}
                    className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-teal-600 focus:ring-teal-500"
                />
                Override chain IDs (leave unchecked for auto-detect)
            </label>
            <div className="grid grid-cols-3 gap-3">
                <div>
                    <label className="block text-xs text-slate-500 mb-1">Heavy Chain Override</label>
                    <input
                        type="text"
                        value={settings.ppiflow_heavy_chain}
                        onChange={(e) => updateSetting('ppiflow_heavy_chain', e.target.value.toUpperCase())}
                        placeholder="auto"
                        disabled={!overrideEnabled}
                        className={`w-full bg-slate-900 border border-slate-700 rounded px-2 py-1 text-sm font-mono ${overrideEnabled ? 'text-slate-300' : 'text-slate-600 opacity-70'}`}
                    />
                </div>
                <div>
                    <label className="block text-xs text-slate-500 mb-1">Light Chain Override</label>
                    <input
                        type="text"
                        value={settings.ppiflow_light_chain}
                        onChange={(e) => updateSetting('ppiflow_light_chain', e.target.value.toUpperCase())}
                        placeholder="auto"
                        disabled={!overrideEnabled}
                        className={`w-full bg-slate-900 border border-slate-700 rounded px-2 py-1 text-sm font-mono ${overrideEnabled ? 'text-slate-300' : 'text-slate-600 opacity-70'}`}
                    />
                </div>
                <div>
                    <label className="block text-xs text-slate-500 mb-1">Antigen Chain Override</label>
                    <input
                        type="text"
                        value={settings.ppiflow_antigen_chain}
                        onChange={(e) => updateSetting('ppiflow_antigen_chain', e.target.value.toUpperCase())}
                        placeholder="auto"
                        disabled={!overrideEnabled}
                        className={`w-full bg-slate-900 border border-slate-700 rounded px-2 py-1 text-sm font-mono ${overrideEnabled ? 'text-slate-300' : 'text-slate-600 opacity-70'}`}
                    />
                </div>
            </div>
            <p className="text-[10px] text-slate-600">
                Auto-detect uses `antibody_chains` for heavy/light and infers antigen chains from the complex PDB.
            </p>
        </div>

        <div className="space-y-3">
            <div>
                <label className="block text-xs text-slate-500 mb-1">Weights Directory</label>
                <input
                    type="text"
                    value={settings.ppiflow_weights_dir}
                    onChange={(e) => updateSetting('ppiflow_weights_dir', e.target.value)}
                    className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300 font-mono"
                />
                <p className="text-[10px] text-slate-600 mt-1">
                    Host path mounted into the PPIFlow container (leave blank to use BMS_WEIGHTS/ppiflow).
                </p>
            </div>
            <div>
                <label className="block text-xs text-slate-500 mb-1">Checkpoint Override (optional)</label>
                <input
                    type="text"
                    value={settings.ppiflow_checkpoint_path}
                    onChange={(e) => updateSetting('ppiflow_checkpoint_path', e.target.value)}
                    placeholder={defaultCheckpointPath}
                    className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300 font-mono"
                />
                <p className="text-[10px] text-slate-600 mt-1">
                    Auto path: {defaultCheckpointPath}
                </p>
            </div>
            <div>
                <label className="block text-xs text-slate-500 mb-1">Config Path</label>
                <input
                    type="text"
                    value={settings.ppiflow_config}
                    onChange={(e) => updateSetting('ppiflow_config', e.target.value)}
                    className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300 font-mono"
                />
                <p className="text-[10px] text-slate-600 mt-1">
                    YAML config inside the container.
                </p>
            </div>
        </div>

        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            {backboneStageEnabled && (
                <div>
                    <label className="block text-xs text-slate-500 mb-1">
                        Backbone refine region
                    </label>
                    <select
                        value={settings.ppiflow_backbone_region_mode}
                        onChange={(e) => updateSetting('ppiflow_backbone_region_mode', e.target.value as PPIFlowRegionMode)}
                        className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300"
                    >
                        <option value="selected_cdrs">Selected CDRs</option>
                        <option value="all_cdrs">All CDRs</option>
                        <option value="framework_only">Framework Only</option>
                        <option value="all_antibody">Whole Antibody</option>
                    </select>
                    {settings.ppiflow_backbone_region_mode === 'selected_cdrs' && (
                        <>
                            <input
                                type="text"
                                value={settings.ppiflow_backbone_loop_scope}
                                onChange={(e) => updateSetting('ppiflow_backbone_loop_scope', e.target.value.toUpperCase())}
                                placeholder="H1,H2,H3"
                                className="mt-2 w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300 font-mono"
                            />
                            <p className="text-[10px] text-slate-600 mt-1">
                                Comma-separated loop IDs for partial flow after RFantibody. Blank inherits the workflow-selected loop set.
                            </p>
                        </>
                    )}
                    {settings.ppiflow_backbone_region_mode !== 'selected_cdrs' && (
                        <p className="text-[10px] text-slate-600 mt-1">
                            Partial flow follows this antibody region directly and does not depend on sequence-design loop settings.
                        </p>
                    )}
                </div>
            )}

            {maturationStageEnabled && (
                <div>
                    <label className="block text-xs text-slate-500 mb-1">
                        Maturation region
                    </label>
                    <select
                        value={settings.ppiflow_maturation_region_mode}
                        onChange={(e) => updateSetting('ppiflow_maturation_region_mode', e.target.value as PPIFlowRegionMode)}
                        className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300"
                    >
                        <option value="selected_cdrs">Selected CDRs</option>
                        <option value="all_cdrs">All CDRs</option>
                        <option value="framework_only">Framework Only</option>
                        <option value="all_antibody">Whole Antibody</option>
                    </select>
                    {settings.ppiflow_maturation_region_mode === 'selected_cdrs' && (
                        <>
                            <input
                                type="text"
                                value={settings.ppiflow_maturation_loop_scope}
                                onChange={(e) => updateSetting('ppiflow_maturation_loop_scope', e.target.value.toUpperCase())}
                                placeholder="H1,H2,H3"
                                className="mt-2 w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300 font-mono"
                            />
                            <p className="text-[10px] text-slate-600 mt-1">
                                Comma-separated loop IDs for partial flow after FA-MPNN. Blank inherits the workflow-selected loop set.
                            </p>
                        </>
                    )}
                    {settings.ppiflow_maturation_region_mode !== 'selected_cdrs' && (
                        <p className="text-[10px] text-slate-600 mt-1">
                            Partial flow follows this antibody region directly. Redesign settings remain independent.
                        </p>
                    )}
                </div>
            )}
        </div>
    </>
);
