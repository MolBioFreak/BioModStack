import React from 'react';
import type { QualitySettings, UpdateQualitySetting } from './types';

interface OpenDDEValidationSettingsSectionProps {
    settings: QualitySettings;
    updateSetting: UpdateQualitySetting;
}

export const OpenDDEValidationSettingsSection: React.FC<OpenDDEValidationSettingsSectionProps> = ({
    settings,
    updateSetting,
}) => (
    <>
        <div className="flex items-center gap-2 text-sm font-medium text-violet-300">
            Structure Validation (OpenDDE v2)
        </div>
        <p className="text-xs text-slate-500">
            OpenDDE v2 refolding (v2-only, OpenDDE-v2 Community License weights). Templates, local RNA MSA, and local MSA search are disabled; controller-prepared API MSAs only.
        </p>
        <div className="grid grid-cols-2 gap-4">
            <div>
                <label className="block text-xs text-slate-500 mb-1">Checkpoint (v2-only)</label>
                <select
                    aria-label="OpenDDE v2 checkpoint"
                    value={settings.opendde_checkpoint}
                    onChange={(e) => updateSetting('opendde_checkpoint', e.target.value as 'opendde_v2' | 'opendde_v2_co')}
                    className="w-full bg-slate-800 border border-slate-700 rounded px-2 py-1 text-sm text-slate-300"
                >
                    <option value="opendde_v2">opendde_v2 (structure prediction)</option>
                    <option value="opendde_v2_co">opendde_v2_co (co-design / masked)</option>
                </select>
            </div>
            <div>
                <label className="block text-xs text-slate-500 mb-1">Seeds</label>
                <input
                    aria-label="OpenDDE v2 seeds"
                    type="text"
                    value={settings.opendde_seeds}
                    onChange={(e) => updateSetting('opendde_seeds', e.target.value.replace(/[^0-9,]/g, ''))}
                    placeholder="101"
                    className="w-full bg-slate-800 border border-slate-700 rounded px-2 py-1 text-sm text-slate-300"
                />
            </div>
        </div>
        <div className="grid grid-cols-3 gap-4">
            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Samples / Seed <span className="text-slate-600">({settings.opendde_n_sample})</span>
                </label>
                <input
                    aria-label="OpenDDE samples per seed"
                    type="number"
                    min={1}
                    max={32}
                    value={settings.opendde_n_sample}
                    onChange={(e) => updateSetting('opendde_n_sample', Math.max(1, Math.min(32, parseInt(e.target.value, 10) || 1)))}
                    className="w-full bg-slate-800 border border-slate-700 rounded px-2 py-1 text-sm text-slate-300"
                />
            </div>
            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Diffusion Steps <span className="text-slate-600">({settings.opendde_n_step})</span>
                </label>
                <input
                    aria-label="OpenDDE diffusion steps"
                    type="number"
                    min={1}
                    max={1000}
                    value={settings.opendde_n_step}
                    onChange={(e) => updateSetting('opendde_n_step', Math.max(1, Math.min(1000, parseInt(e.target.value, 10) || 200)))}
                    className="w-full bg-slate-800 border border-slate-700 rounded px-2 py-1 text-sm text-slate-300"
                />
            </div>
            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Recycle Iterations <span className="text-slate-600">({settings.opendde_n_cycle})</span>
                </label>
                <input
                    aria-label="OpenDDE recycling cycles"
                    type="number"
                    min={1}
                    max={20}
                    value={settings.opendde_n_cycle}
                    onChange={(e) => updateSetting('opendde_n_cycle', Math.max(1, Math.min(20, parseInt(e.target.value, 10) || 10)))}
                    className="w-full bg-slate-800 border border-slate-700 rounded px-2 py-1 text-sm text-slate-300"
                />
            </div>
        </div>
        <div className="grid grid-cols-2 gap-4">
            <label className="flex items-center gap-2 cursor-pointer">
                <input
                    aria-label="OpenDDE use MSA"
                    type="checkbox"
                    checked={settings.opendde_use_msa}
                    onChange={(e) => updateSetting('opendde_use_msa', e.target.checked)}
                    className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-violet-500"
                />
                <span className="text-sm text-slate-300">Use controller-prepared MSA</span>
            </label>
            <div>
                <label className="block text-xs text-slate-500 mb-1">Precision</label>
                <select
                    aria-label="OpenDDE precision"
                    value={settings.opendde_dtype}
                    onChange={(e) => updateSetting('opendde_dtype', e.target.value as 'bf16' | 'fp32')}
                    className="w-full bg-slate-800 border border-slate-700 rounded px-2 py-1 text-sm text-slate-300"
                >
                    <option value="bf16">bf16</option>
                    <option value="fp32">fp32</option>
                </select>
            </div>
        </div>
        <details className="rounded-lg border border-slate-800 bg-slate-950/40 p-3 text-xs text-slate-300">
            <summary className="cursor-pointer font-medium">OpenDDE-Kernel, runtime &amp; context parallelism</summary>
            <div className="mt-3 grid grid-cols-2 md:grid-cols-3 gap-3">
                <label className="block"><span>Kernel mode</span>
                    <select aria-label="OpenDDE kernel mode" value={settings.opendde_kernel_mode} onChange={(e) => updateSetting('opendde_kernel_mode', e.target.value as 'auto' | '1' | '0')} className="mt-1 w-full bg-slate-900 border border-slate-700 rounded px-2 py-1">
                        <option value="auto">auto</option><option value="1">1</option><option value="0">0</option>
                    </select>
                </label>
                <label className="block"><span>Numeric mode</span>
                    <select aria-label="OpenDDE numeric mode" value={settings.opendde_numeric_mode} onChange={(e) => updateSetting('opendde_numeric_mode', e.target.value as 'default' | 'compat')} className="mt-1 w-full bg-slate-900 border border-slate-700 rounded px-2 py-1">
                        <option value="default">default</option><option value="compat">compat</option>
                    </select>
                </label>
                <label className="block"><span>CP GPUs</span>
                    <input aria-label="OpenDDE CP GPUs" type="number" min={1} max={8} value={settings.opendde_cp_size} onChange={(e) => updateSetting('opendde_cp_size', Math.max(1, Math.min(8, parseInt(e.target.value, 10) || 1)))} className="mt-1 w-full bg-slate-900 border border-slate-700 rounded px-2 py-1" />
                </label>
                <label className="block"><span>TriAtt kernel</span>
                    <select aria-label="OpenDDE TriAtt kernel" value={settings.opendde_triatt_kernel} onChange={(e) => updateSetting('opendde_triatt_kernel', e.target.value as 'auto' | 'cuequivariance' | 'torch')} className="mt-1 w-full bg-slate-900 border border-slate-700 rounded px-2 py-1">
                        <option value="auto">auto</option><option value="cuequivariance">cuequivariance</option><option value="torch">torch</option>
                    </select>
                </label>
                <label className="block"><span>TriMul kernel</span>
                    <select aria-label="OpenDDE TriMul kernel" value={settings.opendde_trimul_kernel} onChange={(e) => updateSetting('opendde_trimul_kernel', e.target.value as 'auto' | 'cuequivariance' | 'torch')} className="mt-1 w-full bg-slate-900 border border-slate-700 rounded px-2 py-1">
                        <option value="auto">auto</option><option value="cuequivariance">cuequivariance</option><option value="torch">torch</option>
                    </select>
                </label>
                <label className="flex items-center gap-2"><input type="checkbox" checked={settings.opendde_low_memory} onChange={(e) => updateSetting('opendde_low_memory', e.target.checked)} />Low memory</label>
                <label className="flex items-center gap-2"><input type="checkbox" checked={settings.opendde_enable_cache} onChange={(e) => updateSetting('opendde_enable_cache', e.target.checked)} />Cache</label>
                <label className="flex items-center gap-2"><input type="checkbox" checked={settings.opendde_enable_fusion} onChange={(e) => updateSetting('opendde_enable_fusion', e.target.checked)} />Fusion</label>
                <label className="flex items-center gap-2"><input type="checkbox" checked={settings.opendde_enable_tf32} onChange={(e) => updateSetting('opendde_enable_tf32', e.target.checked)} />TF32</label>
                <label className="flex items-center gap-2"><input type="checkbox" checked={settings.opendde_deterministic} onChange={(e) => updateSetting('opendde_deterministic', e.target.checked)} />Deterministic</label>
                <label className="flex items-center gap-2"><input type="checkbox" checked={settings.opendde_use_tfg_guidance} onChange={(e) => updateSetting('opendde_use_tfg_guidance', e.target.checked)} />TFG guidance</label>
                <label
                    className="flex items-center gap-2 text-slate-400 cursor-not-allowed"
                    title="Atom confidence and full PAE outputs are required for ipSAE scoring in batch validation"
                >
                    <input
                        aria-label="OpenDDE atom confidence"
                        type="checkbox"
                        checked={true}
                        disabled={true}
                        readOnly
                    />
                    Atom confidence (required for ipSAE)
                </label>
            </div>
        </details>
    </>
);
