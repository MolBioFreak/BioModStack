import React from 'react';
import type { QualitySettings, UpdateQualitySetting } from './types';

interface RfantibodySettingsSectionProps {
    settings: QualitySettings;
    updateSetting: UpdateQualitySetting;
}

export const RfantibodySettingsSection: React.FC<RfantibodySettingsSectionProps> = ({
    settings,
    updateSetting,
}) => (
    <div className="space-y-3">
        <div className="flex items-center gap-2 text-sm font-medium text-accent-secondary">
            Backbone Design (RFantibody)
        </div>

        <div className="grid grid-cols-2 gap-4">
            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Diffusion Steps <span className="text-slate-600">({settings.rfantibody_diffusion_steps})</span>
                </label>
                <input
                    type="range"
                    min={20}
                    max={200}
                    step={5}
                    aria-label="Diffusion steps slider"
                    value={settings.rfantibody_diffusion_steps}
                    onChange={(e) => updateSetting('rfantibody_diffusion_steps', parseInt(e.target.value))}
                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-pink-500"
                />
                <input
                    type="number"
                    aria-label="Diffusion steps exact"
                    step="1"
                    value={settings.rfantibody_diffusion_steps}
                    onChange={event => {
                        if (event.target.value !== '') updateSetting('rfantibody_diffusion_steps', Number(event.target.value));
                    }}
                    className="mt-2 w-full rounded border border-[var(--border-primary)] bg-[var(--surface-control)] p-2 text-[var(--text-primary)]"
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>20 (fast)</span>
                    <span>50 (default ceiling)</span>
                    <span>200 (extended)</span>
                </div>
            </div>

            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Guide Scale <span className="text-slate-600">({settings.rfantibody_guide_scale})</span>
                </label>
                <input
                    type="range"
                    min={1}
                    max={50}
                    step={1}
                    aria-label="Guide scale slider"
                    value={settings.rfantibody_guide_scale}
                    onChange={(e) => updateSetting('rfantibody_guide_scale', parseFloat(e.target.value))}
                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-pink-500"
                />
                <input
                    type="number"
                    aria-label="Guide scale exact"
                    step="any"
                    value={settings.rfantibody_guide_scale}
                    onChange={event => {
                        if (event.target.value !== '') updateSetting('rfantibody_guide_scale', Number(event.target.value));
                    }}
                    className="mt-2 w-full rounded border border-[var(--border-primary)] bg-[var(--surface-control)] p-2 text-[var(--text-primary)]"
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>1 (weak)</span>
                    <span>25</span>
                    <span>50 (strong)</span>
                </div>
            </div>
        </div>

        <div className="grid grid-cols-2 gap-4">
            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Noise Scale (CA) <span className="text-slate-600">({settings.rfantibody_noise_scale_ca})</span>
                </label>
                <input
                    type="range"
                    min={0.5}
                    max={2.0}
                    step={0.1}
                    aria-label="Noise scale CA slider"
                    value={settings.rfantibody_noise_scale_ca}
                    onChange={(e) => updateSetting('rfantibody_noise_scale_ca', parseFloat(e.target.value))}
                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-pink-500"
                />
                <input
                    type="number"
                    aria-label="Noise scale CA exact"
                    step="any"
                    value={settings.rfantibody_noise_scale_ca}
                    onChange={event => {
                        if (event.target.value !== '') updateSetting('rfantibody_noise_scale_ca', Number(event.target.value));
                    }}
                    className="mt-2 w-full rounded border border-[var(--border-primary)] bg-[var(--surface-control)] p-2 text-[var(--text-primary)]"
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>0.5 (consistent)</span>
                    <span>1.0</span>
                    <span>2.0 (diverse)</span>
                </div>
            </div>

            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Noise Scale (Frame) <span className="text-slate-600">({settings.rfantibody_noise_scale_frame})</span>
                </label>
                <input
                    type="range"
                    min={0.5}
                    max={2.0}
                    step={0.1}
                    aria-label="Noise scale frame slider"
                    value={settings.rfantibody_noise_scale_frame}
                    onChange={(e) => updateSetting('rfantibody_noise_scale_frame', parseFloat(e.target.value))}
                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-pink-500"
                />
                <input
                    type="number"
                    aria-label="Noise scale frame exact"
                    step="any"
                    value={settings.rfantibody_noise_scale_frame}
                    onChange={event => {
                        if (event.target.value !== '') updateSetting('rfantibody_noise_scale_frame', Number(event.target.value));
                    }}
                    className="mt-2 w-full rounded border border-[var(--border-primary)] bg-[var(--surface-control)] p-2 text-[var(--text-primary)]"
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>0.5 (consistent)</span>
                    <span>1.0</span>
                    <span>2.0 (diverse)</span>
                </div>
            </div>
        </div>

        <div className="grid grid-cols-2 gap-4">
            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Checkpoint Override
                </label>
                <input
                    type="text"
                    value={settings.rfantibody_ckpt_override}
                    onChange={(e) => updateSetting('rfantibody_ckpt_override', e.target.value)}
                    placeholder="optional .pt override path"
                    className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300 font-mono"
                />
                <p className="text-[10px] text-slate-600 mt-1">
                    Advanced/dev override for the RFantibody checkpoint path.
                </p>
            </div>

            <div className="rounded-lg border border-slate-700/50 bg-slate-900/30 p-3">
                <label className="flex items-center justify-between text-sm text-slate-300">
                    <span>Debug Repo Overlay</span>
                    <input
                        type="checkbox"
                        checked={settings.rfantibody_debug_repo_overlay}
                        onChange={(e) => updateSetting('rfantibody_debug_repo_overlay', e.target.checked)}
                        className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-pink-500 focus:ring-pink-500"
                    />
                </label>
                <p className="mt-2 text-[10px] text-slate-600">
                    Advanced/dev mode. Use the local RFantibody repo overlay instead of the normal packaged code path.
                </p>
            </div>
        </div>
    </div>
);

interface PreValidationFilteringSectionProps {
    settings: QualitySettings;
    updateSetting: UpdateQualitySetting;
}

export const PreValidationFilteringSection: React.FC<PreValidationFilteringSectionProps> = ({
    settings,
    updateSetting,
}) => (
    <div className="space-y-3 pt-3 border-t border-slate-700/50">
        <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm font-medium text-green-400">
                Pre-Validation Filtering
                <span className="text-xs text-slate-500 font-normal">(saves compute)</span>
            </div>
            <label className="flex items-center gap-2 cursor-pointer">
                <input
                    type="checkbox"
                    checked={settings.fampnn_max_psce !== null}
                    onChange={(e) => updateSetting('fampnn_max_psce', e.target.checked ? 2.0 : null)}
                    className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-green-600 focus:ring-green-500"
                />
                <span className="text-sm text-slate-300">Enable</span>
            </label>
        </div>

        {(settings.fampnn_max_psce !== null || settings.fampnn_max_residue_psce !== null) && (
            <div className="space-y-4">
                <div>
                    <div className="flex items-center justify-between mb-1">
                        <label className="block text-xs text-slate-500">
                            Max Avg PSCE <span className="text-slate-600">({settings.fampnn_max_psce?.toFixed(1) ?? 'off'})</span>
                        </label>
                        <label className="flex items-center gap-1 cursor-pointer">
                            <input
                                type="checkbox"
                                checked={settings.fampnn_max_psce !== null}
                                onChange={(e) => updateSetting('fampnn_max_psce', e.target.checked ? 2.5 : null)}
                                className="w-3 h-3 rounded border-slate-600 bg-slate-800 text-green-600"
                            />
                            <span className="text-[10px] text-slate-500">Enable</span>
                        </label>
                    </div>
                    {settings.fampnn_max_psce !== null && (
                        <input
                            type="range"
                            min={1.0}
                            max={4.0}
                            step={0.5}
                            value={settings.fampnn_max_psce}
                            onChange={(e) => updateSetting('fampnn_max_psce', parseFloat(e.target.value))}
                            className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-green-500"
                        />
                    )}
                </div>

                <div>
                    <div className="flex items-center justify-between mb-1">
                        <label className="block text-xs text-slate-500">
                            Max Residue PSCE <span className="text-slate-600">({settings.fampnn_max_residue_psce?.toFixed(1) ?? 'off'})</span>
                        </label>
                        <label className="flex items-center gap-1 cursor-pointer">
                            <input
                                type="checkbox"
                                checked={settings.fampnn_max_residue_psce !== null}
                                onChange={(e) => updateSetting('fampnn_max_residue_psce', e.target.checked ? 5.0 : null)}
                                className="w-3 h-3 rounded border-slate-600 bg-slate-800 text-green-600"
                            />
                            <span className="text-[10px] text-slate-500">Enable</span>
                        </label>
                    </div>
                    {settings.fampnn_max_residue_psce !== null && (
                        <input
                            type="range"
                            min={2.0}
                            max={8.0}
                            step={0.5}
                            value={settings.fampnn_max_residue_psce}
                            onChange={(e) => updateSetting('fampnn_max_residue_psce', parseFloat(e.target.value))}
                            className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-green-500"
                        />
                    )}
                    <p className="text-[10px] text-slate-600 mt-1">
                        Catches individual bad residues even if avg is OK
                    </p>
                </div>
            </div>
        )}
    </div>
);

interface PostValidationFilteringSectionProps {
    settings: QualitySettings;
    onSettingsChange: (settings: QualitySettings) => void;
    structureValidator: 'boltz2' | 'protenix' | 'esmfold2' | 'opendde';
    updateSetting: UpdateQualitySetting;
}

export const PostValidationFilteringSection: React.FC<PostValidationFilteringSectionProps> = ({
    settings,
    onSettingsChange,
    structureValidator,
    updateSetting,
}) => (
    <div className="space-y-3 pt-3 border-t border-slate-700/50">
        <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm font-medium text-orange-400">
                Post-Validation Filtering
                <span className="text-xs text-slate-500 font-normal">(after {structureValidator === 'protenix' ? 'Protenix' : 'Boltz-2'})</span>
            </div>
            <label className="flex items-center gap-2 cursor-pointer">
                <input
                    type="checkbox"
                    checked={settings.boltz_max_binder_rmsd !== null || settings.boltz_min_ptm_interface !== null}
                    onChange={(e) => {
                        onSettingsChange({
                            ...settings,
                            boltz_max_binder_rmsd: e.target.checked ? (settings.boltz_max_binder_rmsd ?? 2.0) : null,
                            boltz_min_ptm_interface: e.target.checked ? (settings.boltz_min_ptm_interface ?? 0.5) : null,
                        });
                    }}
                    className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-orange-600 focus:ring-orange-500"
                />
                <span className="text-sm text-slate-300">Enable</span>
            </label>
        </div>

        {(settings.boltz_max_binder_rmsd !== null || settings.boltz_min_ptm_interface !== null) && (
            <div className="space-y-4">
                <p className="text-xs text-slate-500">
                    Filters designs after structure validation based on self-consistency (RMSD) and interface confidence (iPTM).
                </p>

                <div className="grid grid-cols-2 gap-4">
                    <div>
                        <div className="flex items-center justify-between mb-1">
                            <label className="block text-xs text-slate-500">
                                Max RMSD (Å) <span className="text-slate-600">({settings.boltz_max_binder_rmsd?.toFixed(1) ?? 'off'})</span>
                            </label>
                            <label className="flex items-center gap-1 cursor-pointer">
                                <input
                                    type="checkbox"
                                    checked={settings.boltz_max_binder_rmsd !== null}
                                    onChange={(e) => updateSetting('boltz_max_binder_rmsd', e.target.checked ? 2.0 : null)}
                                    className="w-3 h-3 rounded border-slate-600 bg-slate-800 text-orange-600"
                                />
                                <span className="text-[10px] text-slate-500">Enable</span>
                            </label>
                        </div>
                        {settings.boltz_max_binder_rmsd !== null && (
                            <>
                                <input
                                    type="range"
                                    min={0.5}
                                    max={5.0}
                                    step={0.5}
                                    value={settings.boltz_max_binder_rmsd}
                                    onChange={(e) => updateSetting('boltz_max_binder_rmsd', parseFloat(e.target.value))}
                                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-orange-500"
                                />
                                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                                    <span>0.5 (strict)</span>
                                    <span>2.0</span>
                                    <span>5.0 (permissive)</span>
                                </div>
                            </>
                        )}
                    </div>

                    <div>
                        <div className="flex items-center justify-between mb-1">
                            <label className="block text-xs text-slate-500">
                                Min iPTM <span className="text-slate-600">({settings.boltz_min_ptm_interface?.toFixed(2) ?? 'off'})</span>
                            </label>
                            <label className="flex items-center gap-1 cursor-pointer">
                                <input
                                    type="checkbox"
                                    checked={settings.boltz_min_ptm_interface !== null}
                                    onChange={(e) => updateSetting('boltz_min_ptm_interface', e.target.checked ? 0.5 : null)}
                                    className="w-3 h-3 rounded border-slate-600 bg-slate-800 text-orange-600"
                                />
                                <span className="text-[10px] text-slate-500">Enable</span>
                            </label>
                        </div>
                        {settings.boltz_min_ptm_interface !== null && (
                            <>
                                <input
                                    type="range"
                                    min={0.3}
                                    max={0.8}
                                    step={0.05}
                                    value={settings.boltz_min_ptm_interface}
                                    onChange={(e) => updateSetting('boltz_min_ptm_interface', parseFloat(e.target.value))}
                                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-orange-500"
                                />
                                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                                    <span>0.30 (permissive)</span>
                                    <span>0.55</span>
                                    <span>0.80 (strict)</span>
                                </div>
                            </>
                        )}
                    </div>
                </div>
            </div>
        )}
    </div>
);
