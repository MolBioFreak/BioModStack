import React from 'react';
import { applyPpiFlowTuningProfile } from '../../components/qualitySettingsLogic';
import type {
    PPIFlowObjectiveMode,
    PPIFlowStageMode,
    PPIFlowTuningProfile,
    QualitySettings,
    UpdateQualitySetting,
} from './types';

interface PpiFlowCoreFieldsProps {
    settings: QualitySettings;
    onSettingsChange: (settings: QualitySettings) => void;
    updateSetting: UpdateQualitySetting;
    stageMode: PPIFlowStageMode;
    tuningProfile: PPIFlowTuningProfile;
    optimizationScenario: 'pre_sequence' | 'post_sequence' | null;
    stageOptimizedAvailable: boolean;
    managedByStageProfile: boolean;
}

export const PpiFlowCoreFields: React.FC<PpiFlowCoreFieldsProps> = ({
    settings,
    onSettingsChange,
    updateSetting,
    stageMode,
    tuningProfile,
    optimizationScenario,
    stageOptimizedAvailable,
    managedByStageProfile,
}) => (
    <>
        <div className="rounded-lg border border-slate-800 bg-slate-950/30 p-3">
            <div className="flex flex-col gap-3 md:flex-row md:items-start md:justify-between">
                <div className="space-y-1">
                    <div className="text-xs text-slate-300">Stage setup strategy</div>
                    <p className="text-[10px] text-slate-500">
                        Stage presets tune start_t, samples, ranking, and anchor strictness.
                    </p>
                    {stageMode === 'both' && (
                        <p className="text-[10px] text-amber-300">
                            `Both` shares one set of core PPIFlow knobs across two different stages, so stage-optimized defaults are disabled there. Switch to `Manual` to tune the shared settings directly.
                        </p>
                    )}
                </div>
                <div className="inline-flex rounded-lg border border-slate-700 bg-slate-900/70 p-1">
                    <button
                        type="button"
                        disabled={!stageOptimizedAvailable}
                        onClick={() => onSettingsChange(applyPpiFlowTuningProfile(settings, 'stage_optimized'))}
                        className={`rounded px-3 py-1 text-xs transition-colors ${tuningProfile === 'stage_optimized'
                            ? 'bg-teal-500/15 text-teal-100'
                            : 'text-slate-300 hover:text-slate-100'
                            } ${!stageOptimizedAvailable ? 'cursor-not-allowed opacity-50' : ''}`}
                    >
                        Stage optimized
                    </button>
                    <button
                        type="button"
                        onClick={() => onSettingsChange(applyPpiFlowTuningProfile(settings, 'manual'))}
                        className={`rounded px-3 py-1 text-xs transition-colors ${tuningProfile === 'manual'
                            ? 'bg-slate-700 text-slate-100'
                            : 'text-slate-300 hover:text-slate-100'
                            }`}
                    >
                        Manual
                    </button>
                </div>
            </div>
            {managedByStageProfile && (
                <div className="mt-2 text-[10px] text-teal-300">
                    Stage preset owns these controls. Switch to Manual to override.
                </div>
            )}
        </div>

        <div className="grid grid-cols-2 gap-4">
            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Partial Flow Start t <span className="text-slate-600">({settings.ppiflow_start_t.toFixed(2)})</span>
                </label>
                <input
                    type="range"
                    min={0.3}
                    max={0.95}
                    step={0.05}
                    value={settings.ppiflow_start_t}
                    disabled={managedByStageProfile}
                    onChange={(e) => updateSetting('ppiflow_start_t', parseFloat(e.target.value))}
                    className={`w-full h-2 bg-slate-700 rounded-lg appearance-none accent-teal-500 ${managedByStageProfile ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'}`}
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>0.3 (diverse)</span>
                    <span>0.8</span>
                    <span>0.95 (refine)</span>
                </div>
                <p className="text-[10px] text-slate-600 mt-1">
                    Higher t preserves input backbone; lower t increases exploration.
                </p>
            </div>

            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Samples per Target <span className="text-slate-600">({settings.ppiflow_samples_per_target})</span>
                </label>
                <input
                    type="range"
                    min={1}
                    max={10}
                    step={1}
                    value={settings.ppiflow_samples_per_target}
                    disabled={managedByStageProfile}
                    onChange={(e) => updateSetting('ppiflow_samples_per_target', parseInt(e.target.value))}
                    className={`w-full h-2 bg-slate-700 rounded-lg appearance-none accent-teal-500 ${managedByStageProfile ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'}`}
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>1</span>
                    <span>5</span>
                    <span>10</span>
                </div>
                <p className="text-[10px] text-slate-600 mt-1">
                    More samples improves odds of better refinements but costs GPU time.
                </p>
            </div>
        </div>

        <div className="grid grid-cols-2 gap-4">
            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Retry Limit <span className="text-slate-600">({settings.ppiflow_retry_limit})</span>
                </label>
                <input
                    type="range"
                    min={1}
                    max={20}
                    step={1}
                    value={settings.ppiflow_retry_limit}
                    onChange={(e) => updateSetting('ppiflow_retry_limit', parseInt(e.target.value))}
                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-teal-500"
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>1</span>
                    <span>10</span>
                    <span>20</span>
                </div>
                <p className="text-[10px] text-slate-600 mt-1">
                    Extra retries help recover from filter failures.
                </p>
            </div>

            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Interface Pair Cutoff <span className="text-slate-600">({settings.maturation_anchor_distance_cutoff.toFixed(1)} Å)</span>
                </label>
                <input
                    type="range"
                    min={4}
                    max={12}
                    step={0.5}
                    value={settings.maturation_anchor_distance_cutoff}
                    onChange={(e) => updateSetting('maturation_anchor_distance_cutoff', parseFloat(e.target.value))}
                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-teal-500"
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>4</span>
                    <span>8</span>
                    <span>12</span>
                </div>
                <p className="text-[10px] text-slate-600 mt-1">
                    Distance used when summing negative binder-target pair energies for anchor selection.
                </p>
            </div>
        </div>

        <div className="grid grid-cols-2 gap-4">
            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Anchor Energy Threshold <span className="text-slate-600">({settings.maturation_anchor_threshold.toFixed(1)})</span>
                </label>
                <input
                    type="range"
                    min={-10}
                    max={0}
                    step={0.5}
                    value={settings.maturation_anchor_threshold}
                    onChange={(e) => updateSetting('maturation_anchor_threshold', parseFloat(e.target.value))}
                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-teal-500"
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>-10 (strict)</span>
                    <span>-5</span>
                    <span>0 (loose)</span>
                </div>
                <p className="text-[10px] text-slate-600 mt-1">
                    More negative = stricter anchor selection.
                </p>
            </div>

            <div>
                <label className="block text-xs text-slate-500 mb-1">Ranking Objective</label>
                <select
                    value={settings.ppiflow_objective_mode}
                    disabled={managedByStageProfile}
                    onChange={(e) => updateSetting('ppiflow_objective_mode', e.target.value as PPIFlowObjectiveMode)}
                    className={`w-full rounded border border-slate-700 px-2 py-1 text-sm ${managedByStageProfile ? 'cursor-not-allowed bg-slate-900/60 text-slate-500' : 'bg-slate-800 text-slate-300'}`}
                >
                    <option value="balanced">Balanced loop-target + epitope</option>
                    <option value="loop_epitope">Epitope-focused</option>
                    <option value="loop_target">Whole-target-focused</option>
                    <option value="selected_interface">Selected-interface only</option>
                </select>
                <p className="text-[10px] text-slate-600 mt-1">
                    Controls how partial-flow samples are ranked after generation. Loop-aware modes track per-loop contact and distance deltas against the target patch instead of only coarse interface energy.
                </p>
            </div>
        </div>

        <div className="grid grid-cols-2 gap-4">
            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    {settings.ppiflow_objective_mode === 'selected_interface' ? 'Min Interface Improvement' : 'Objective Threshold'} <span className="text-slate-600">({(settings.ppiflow_objective_mode === 'selected_interface' ? settings.maturation_min_improvement : settings.ppiflow_objective_threshold).toFixed(1)})</span>
                </label>
                <input
                    type="range"
                    min={settings.ppiflow_objective_mode === 'selected_interface' ? -5 : -10}
                    max={settings.ppiflow_objective_mode === 'selected_interface' ? 0 : 10}
                    step={0.5}
                    value={settings.ppiflow_objective_mode === 'selected_interface' ? settings.maturation_min_improvement : settings.ppiflow_objective_threshold}
                    disabled={managedByStageProfile}
                    onChange={(e) => {
                        const nextValue = parseFloat(e.target.value);
                        if (settings.ppiflow_objective_mode === 'selected_interface') {
                            updateSetting('maturation_min_improvement', nextValue);
                        } else {
                            updateSetting('ppiflow_objective_threshold', nextValue);
                        }
                    }}
                    className={`w-full h-2 bg-slate-700 rounded-lg appearance-none accent-teal-500 ${managedByStageProfile ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'}`}
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    {settings.ppiflow_objective_mode === 'selected_interface' ? (
                        <>
                            <span>-5 (strict)</span>
                            <span>-1</span>
                            <span>0 (off)</span>
                        </>
                    ) : (
                        <>
                            <span>-10</span>
                            <span>0</span>
                            <span>10</span>
                        </>
                    )}
                </div>
                <p className="text-[10px] text-slate-600 mt-1">
                    {settings.ppiflow_objective_mode === 'selected_interface'
                        ? 'Legacy gate on selected delta interface score. More negative is better.'
                        : 'Loop-aware objective gate. Lower is better.'}
                </p>
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-950/30 p-3">
                <div className="text-xs text-slate-300">Objective semantics</div>
                <div className="mt-2 space-y-1 text-[10px] text-slate-500">
                    <div><span className="text-slate-300">Balanced:</span> mixes loop epitope and whole-target gains with RMSD/clash penalties.</div>
                    <div><span className="text-slate-300">Epitope:</span> prioritize loop movement toward the selected epitope patch.</div>
                    <div><span className="text-slate-300">Whole target:</span> prioritize loop engagement anywhere on the target surface.</div>
                    <div><span className="text-slate-300">Selected iface:</span> old coarse interface-only ranking.</div>
                </div>
            </div>
        </div>

        <div className="grid grid-cols-2 gap-4">
            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Rotamer Shell <span className="text-slate-600">({settings.ppiflow_rotamer_shell_cutoff.toFixed(1)} Å)</span>
                </label>
                <input
                    type="range"
                    min={8}
                    max={24}
                    step={0.5}
                    value={settings.ppiflow_rotamer_shell_cutoff}
                    onChange={(e) => updateSetting('ppiflow_rotamer_shell_cutoff', parseFloat(e.target.value))}
                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-teal-500"
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>8</span>
                    <span>20</span>
                    <span>24</span>
                </div>
                <p className="text-[10px] text-slate-600 mt-1">
                    Local relax/repack shell used for interface rotamer enrichment before anchor selection.
                </p>
            </div>

            <div className="space-y-3 rounded-lg border border-slate-800 bg-slate-950/30 p-3">
                <label className="flex items-center justify-between gap-3 text-xs text-slate-300">
                    <span>Interface Rotamer Enrichment</span>
                    <input
                        type="checkbox"
                        checked={settings.ppiflow_rotamer_enrichment_enabled}
                        onChange={(e) => updateSetting('ppiflow_rotamer_enrichment_enabled', e.target.checked)}
                        className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-teal-500 focus:ring-teal-500"
                    />
                </label>
                <label className="flex items-center justify-between gap-3 text-xs text-slate-300">
                    <span>Require Non-Movable Anchors</span>
                    <input
                        type="checkbox"
                        checked={settings.ppiflow_require_anchors}
                        disabled={managedByStageProfile}
                        onChange={(e) => updateSetting('ppiflow_require_anchors', e.target.checked)}
                        className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-teal-500 focus:ring-teal-500"
                    />
                </label>
                <p className="text-[10px] text-slate-600">
                    {managedByStageProfile && optimizationScenario === 'pre_sequence'
                        ? 'Pre-sequence: anchor scoring on; zero-anchor rejection off.'
                        : managedByStageProfile && optimizationScenario === 'post_sequence'
                            ? 'Post-FA-MPNN: strict anchors on.'
                            : 'Default: repack interface; fail if anchors are absent.'}
                </p>
            </div>
        </div>
    </>
);
