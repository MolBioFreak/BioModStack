import React from 'react';
import { OpenDDEValidationSettingsSection } from './OpenDDEValidationSettingsSection';
import type { ChainResidueIndexEntry } from '../opendde/chemistry/OpenDDEBinderConstraintEditor';
import { normalizeProtenixModel, type QualitySettings, type UpdateQualitySetting } from './types';

interface StructureValidationSettingsSectionProps {
    settings: QualitySettings;
    structureValidator: 'boltz2' | 'protenix' | 'esmfold2' | 'opendde';
    updateSetting: UpdateQualitySetting;
    onSettingsChange?: (settings: QualitySettings) => void;
    selectedHotspots?: string[];
    binderEntityIndices?: number[];
    targetEntityIndex?: number;
    targetChains?: string[];
    targetChainResidues?: ChainResidueIndexEntry[];
}

export const StructureValidationSettingsSection: React.FC<StructureValidationSettingsSectionProps> = ({
    settings,
    structureValidator,
    updateSetting,
    onSettingsChange,
    selectedHotspots,
    binderEntityIndices,
    targetEntityIndex,
    targetChains,
    targetChainResidues,
}) => (
    <div className="space-y-3 pt-3 border-t border-slate-700/50">
        {structureValidator === 'protenix' ? (
            <>
                <div className="flex items-center gap-2 text-sm font-medium text-cyan-300">
                    Structure Validation (Protenix)
                    <a
                        href="https://github.com/bytedance/Protenix"
                        target="_blank"
                        rel="noreferrer"
                        className="text-xs text-slate-400 underline hover:text-cyan-200"
                    >
                        GitHub
                    </a>
                </div>
                <p className="text-xs text-slate-500">
                    These controls cover the Protenix inference CLI, anchored-target template conditioning, and optional OOM retry behavior:
                    <code className="ml-1">--model_name</code>, <code>--sample</code>, <code>--step</code>, <code>--cycle</code>,
                    <code> --use_msa</code>, <code>--enable_cache</code>, and <code>--enable_fusion</code>.
                    Shared workflow MSA settings live in the separate MSA section below.
                </p>

                <div className="grid grid-cols-2 gap-4">
                    <div>
                        <label className="block text-xs text-slate-500 mb-1">Model Variant</label>
                        <select
                            value={normalizeProtenixModel()}
                            onChange={(e) => updateSetting('protenix_model_weights', e.target.value)}
                            className="w-full bg-slate-800 border border-slate-700 rounded px-2 py-1 text-sm text-slate-300"
                        >
                            <option value="protenix-v2">Protenix v2 (required)</option>
                        </select>
                        <p className="mt-1 text-[10px] text-slate-600">
                            Protenix is pinned to the staged V2 checkpoint for every run.
                        </p>
                    </div>

                    <div>
                        <label className="block text-xs text-slate-500 mb-1">Seeds</label>
                        <input
                            type="text"
                            value={settings.protenix_seeds}
                            onChange={(e) => updateSetting('protenix_seeds', e.target.value.replace(/[^0-9,]/g, ''))}
                            placeholder="42"
                            className="w-full bg-slate-800 border border-slate-700 rounded px-2 py-1 text-sm text-slate-300"
                        />
                        <p className="mt-1 text-[10px] text-slate-600">
                            Comma-separated random seeds. More seeds broaden search but also multiply runtime.
                        </p>
                    </div>
                </div>

                <div className="grid grid-cols-3 gap-4">
                    <div>
                        <label className="block text-xs text-slate-500 mb-1">
                            Samples / Seed <span className="text-slate-600">({settings.protenix_n_sample})</span>
                        </label>
                        <input
                            type="range"
                            min={1}
                            max={12}
                            step={1}
                            value={settings.protenix_n_sample}
                            onChange={(e) => updateSetting('protenix_n_sample', parseInt(e.target.value))}
                            className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-cyan-500"
                        />
                        <div className="mt-1 flex justify-between text-[10px] text-slate-600">
                            <span>1</span>
                            <span>6</span>
                            <span>12</span>
                        </div>
                    </div>
                    <div>
                        <label className="block text-xs text-slate-500 mb-1">
                            Diffusion Steps <span className="text-slate-600">({settings.protenix_n_step})</span>
                        </label>
                        <input
                            type="range"
                            min={50}
                            max={400}
                            step={25}
                            value={settings.protenix_n_step}
                            onChange={(e) => updateSetting('protenix_n_step', parseInt(e.target.value))}
                            className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-cyan-500"
                        />
                        <div className="mt-1 flex justify-between text-[10px] text-slate-600">
                            <span>50</span>
                            <span>200</span>
                            <span>400</span>
                        </div>
                    </div>
                    <div>
                        <label className="block text-xs text-slate-500 mb-1">
                            Recycle Iterations <span className="text-slate-600">({settings.protenix_n_cycle})</span>
                        </label>
                        <input
                            type="range"
                            min={1}
                            max={16}
                            step={1}
                            value={settings.protenix_n_cycle}
                            onChange={(e) => updateSetting('protenix_n_cycle', parseInt(e.target.value))}
                            className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-cyan-500"
                        />
                        <div className="mt-1 flex justify-between text-[10px] text-slate-600">
                            <span>1</span>
                            <span>8</span>
                            <span>16</span>
                        </div>
                    </div>
                </div>

                <div className="grid grid-cols-2 gap-4">
                    <label className="flex items-center gap-2 cursor-pointer">
                        <input
                            type="checkbox"
                            checked={settings.protenix_use_msa}
                            onChange={(e) => {
                                updateSetting('protenix_use_msa', e.target.checked);
                            }}
                            className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-cyan-500 focus:ring-cyan-500"
                        />
                        <span className="text-sm text-slate-300">
                            Use MSA <span className="text-xs text-slate-500">(higher fidelity, more memory)</span>
                        </span>
                    </label>

                    <label className="flex items-center gap-2 cursor-pointer">
                        <input
                            type="checkbox"
                            checked={settings.protenix_anchor_target}
                            onChange={(e) => updateSetting('protenix_anchor_target', e.target.checked)}
                            className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-cyan-500 focus:ring-cyan-500"
                        />
                        <span className="text-sm text-slate-300">
                            Anchor Experimental Target <span className="text-xs text-slate-500">(task-local target templates)</span>
                        </span>
                    </label>

                    <label className="flex items-center gap-2 cursor-pointer">
                        <input
                            type="checkbox"
                            checked={settings.protenix_enable_cache}
                            onChange={(e) => updateSetting('protenix_enable_cache', e.target.checked)}
                            className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-cyan-500 focus:ring-cyan-500"
                        />
                        <span className="text-sm text-slate-300">
                            Enable Cache <span className="text-xs text-slate-500">(recommended default)</span>
                        </span>
                    </label>

                    <label className="flex items-center gap-2 cursor-pointer">
                        <input
                            type="checkbox"
                            checked={settings.protenix_enable_fusion}
                            onChange={(e) => updateSetting('protenix_enable_fusion', e.target.checked)}
                            className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-cyan-500 focus:ring-cyan-500"
                        />
                        <span className="text-sm text-slate-300">
                            Enable Fusion <span className="text-xs text-slate-500">(recommended default)</span>
                        </span>
                    </label>
                </div>

                <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-3 space-y-3">
                    <div className="text-xs font-medium text-slate-400">OOM Retry Guardrail (default off)</div>
                    <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                        <label className="flex items-center gap-2 cursor-pointer">
                            <input
                                type="checkbox"
                                checked={settings.protenix_auto_oom_retry}
                                onChange={(e) => updateSetting('protenix_auto_oom_retry', e.target.checked)}
                                className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-cyan-500 focus:ring-cyan-500"
                            />
                            <span className="text-sm text-slate-300">
                                Auto OOM Retry <span className="text-xs text-slate-500">(downshifts samples/MSA on retry)</span>
                            </span>
                        </label>

                        <div>
                            <label className="block text-xs text-slate-500 mb-1">Retry Attempts</label>
                            <input
                                type="number"
                                min={0}
                                max={3}
                                value={settings.protenix_oom_retry_attempts}
                                onChange={(e) => updateSetting('protenix_oom_retry_attempts', Math.max(0, Math.min(3, parseInt(e.target.value, 10) || 0)))}
                                disabled={!settings.protenix_auto_oom_retry}
                                className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300 disabled:opacity-50"
                            />
                        </div>
                    </div>
                    <div className="max-w-xs">
                        <label className="block text-xs text-content-muted mb-1">GPUs (Sharded)</label>
                        <input
                            type="number"
                            aria-label="Protenix GPUs (Sharded)"
                            min={1}
                            max={16}
                            value={settings.protenix_gpu_count ?? 1}
                            onChange={(e) => updateSetting('protenix_gpu_count', Math.max(1, Math.min(16, Number.parseInt(e.target.value, 10) || 1)))}
                            className="w-full bg-surface border border-border-primary rounded px-3 py-2 text-sm text-content-primary"
                        />
                    </div>
                </div>

                {settings.protenix_anchor_target && (
                    <div className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-3 py-2 text-xs text-cyan-100">
                        Anchored Protenix keeps the current sequence-only co-fold path but stages a task-local template DB built from the experimental target chains. The binder remains free while the target is template-conditioned.
                    </div>
                )}
            </>
        ) : structureValidator === 'opendde' ? (
            <OpenDDEValidationSettingsSection
                settings={settings}
                updateSetting={updateSetting}
                onSettingsChange={onSettingsChange}
                selectedHotspots={selectedHotspots}
                binderEntityIndices={binderEntityIndices}
                targetEntityIndex={targetEntityIndex}
                targetChains={targetChains}
                targetChainResidues={targetChainResidues}
            />
        ) : (
            <>
                <div className="flex items-center gap-2 text-sm font-medium text-accent">
                    Structure Prediction (Boltz-2)
                </div>

                <div className="grid grid-cols-2 gap-4">
                    <div>
                        <label className="block text-xs text-slate-500 mb-1">
                            Sampling Steps <span className="text-slate-600">({settings.boltz_sampling_steps})</span>
                        </label>
                        <input
                            type="range"
                            min={50}
                            max={1000}
                            step={50}
                            value={settings.boltz_sampling_steps}
                            onChange={(e) => updateSetting('boltz_sampling_steps', parseInt(e.target.value))}
                            className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-accent"
                        />
                        <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                            <span>50</span>
                            <span>500</span>
                            <span>1000</span>
                        </div>
                    </div>

                    <div>
                        <label className="block text-xs text-slate-500 mb-1">
                            Recycling Steps <span className="text-slate-600">({settings.boltz_recycling_steps})</span>
                        </label>
                        <input
                            type="range"
                            min={1}
                            max={10}
                            step={1}
                            value={settings.boltz_recycling_steps}
                            onChange={(e) => updateSetting('boltz_recycling_steps', parseInt(e.target.value))}
                            className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-accent"
                        />
                        <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                            <span>1</span>
                            <span>5</span>
                            <span>10</span>
                        </div>
                    </div>
                </div>

                <div>
                    <label className="block text-xs text-slate-500 mb-1">
                        Diffusion Samples <span className="text-slate-600">({settings.boltz_num_samples})</span>
                    </label>
                    <input
                        type="range"
                        min={1}
                        max={10}
                        step={1}
                        value={settings.boltz_num_samples}
                        onChange={(e) => updateSetting('boltz_num_samples', parseInt(e.target.value))}
                        className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-accent"
                    />
                    <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                        <span>1 (fastest)</span>
                        <span>5</span>
                        <span>10 (most diverse)</span>
                    </div>
                </div>

                <div className="flex gap-4">
                    <label className="flex items-center gap-2 cursor-pointer">
                        <input
                            type="checkbox"
                            checked={settings.boltz_use_potentials}
                            onChange={(e) => updateSetting('boltz_use_potentials', e.target.checked)}
                            className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-accent focus:ring-accent"
                        />
                        <span className="text-sm text-slate-300">
                            Boltz-2x <span className="text-xs text-slate-500">(physics potentials)</span>
                        </span>
                    </label>

                    <label className="flex items-center gap-2 cursor-pointer">
                        <input
                            type="checkbox"
                            checked={settings.boltz_use_msa}
                            onChange={(e) => updateSetting('boltz_use_msa', e.target.checked)}
                            className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-accent focus:ring-accent"
                        />
                        <span className="text-sm text-slate-300">
                            Use MSA <span className="text-xs text-slate-500">(better accuracy)</span>
                        </span>
                    </label>

                    <label className="flex items-center gap-2 cursor-pointer">
                        <input
                            type="checkbox"
                            checked={settings.boltz_predict_affinity}
                            onChange={(e) => updateSetting('boltz_predict_affinity', e.target.checked)}
                            className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-accent focus:ring-accent"
                        />
                        <span className="text-sm text-slate-300">
                            Predict Affinity <span className="text-xs text-slate-500">(log₁₀ IC50)</span>
                        </span>
                    </label>
                </div>

                <div className="flex gap-4">
                    <label className="flex items-center gap-2 cursor-pointer">
                        <input
                            type="checkbox"
                            checked={settings.boltz_anchor_target}
                            onChange={(e) => updateSetting('boltz_anchor_target', e.target.checked)}
                            className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-accent focus:ring-accent"
                        />
                        <span className="text-sm text-slate-300">
                            Anchor Experimental Target <span className="text-xs text-slate-500">(target templates only)</span>
                        </span>
                    </label>
                </div>

                <div className="max-w-xs">
                    <label className="block text-xs text-content-muted mb-1">GPUs (Sharded)</label>
                    <input
                        type="number"
                        aria-label="Boltz-2 GPUs (Sharded)"
                        min={1}
                        max={16}
                        value={settings.boltz_gpu_count ?? 1}
                        onChange={(e) => updateSetting('boltz_gpu_count', Math.max(1, Math.min(16, Number.parseInt(e.target.value, 10) || 1)))}
                        className="w-full bg-surface border border-border-primary rounded px-3 py-2 text-sm text-content-primary"
                    />
                </div>

                {settings.boltz_anchor_target && (
                    <div className="rounded-lg border border-accent/30 bg-accent/10 px-3 py-2 text-xs text-slate-200">
                        Anchored Boltz injects templates only on the target chains and leaves the binder flexible.
                    </div>
                )}
            </>
        )}
    </div>
);
