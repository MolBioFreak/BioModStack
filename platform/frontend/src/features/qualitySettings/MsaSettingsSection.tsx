import React, { useState } from 'react';
import { ColabfoldMsaControls } from '../../components/ColabfoldMsaControls';
import { NeurosnapMsaControls } from '../../components/NeurosnapMsaControls';
import {
    hydrateColabfoldMsaSettings,
    hydrateNeurosnapMsaSettings,
    MSA_POLICY,
} from '../../lib/msaPolicy';
import { MSA_PRESET_INFO, type QualitySettings, type UpdateQualitySetting } from './types';

interface MsaSettingsSectionProps {
    settings: QualitySettings;
    onSettingsChange: (settings: QualitySettings) => void;
    structureValidator: 'boltz2' | 'protenix' | 'esmfold2' | 'opendde';
    updateSetting: UpdateQualitySetting;
}

export const MsaSettingsSection: React.FC<MsaSettingsSectionProps> = ({
    settings,
    onSettingsChange,
    structureValidator,
    updateSetting,
}) => {
    const [showMsaRuntimeOverrides, setShowMsaRuntimeOverrides] = useState(false);
    const showProtenixMsaProvider = structureValidator === 'protenix' && settings.protenix_use_msa;
    const showOpenDDEMsaProvider = structureValidator === 'opendde' && settings.opendde_use_msa;
    const showRemoteMsaHost = (showProtenixMsaProvider && ['auto', 'colabfold_api'].includes(settings.protenix_msa_backend))
        || (showOpenDDEMsaProvider && ['auto', 'colabfold_api'].includes(settings.opendde_msa_backend));
    const showLocalMsaRuntime = false;

    return (
        <div className="space-y-3 pt-3 border-t border-slate-700/50">
            <div className="flex items-center gap-2 text-sm font-medium text-sky-400">
                MSA Settings
            </div>
            <p className="text-xs text-slate-500">
                {structureValidator === 'protenix'
                    ? 'MSA controls for Protenix validation. Provider/runtime only.'
                    : structureValidator === 'opendde'
                        ? 'MSA controls for OpenDDE v2 validation. Controller-prepared API providers only.'
                        : 'MSA controls for Boltz-2 validation.'}
            </p>

            <div>
                <label className="block text-xs text-slate-500 mb-2">MSA Search Mode</label>
                <div className="grid grid-cols-3 gap-2">
                    {(['maximum', 'balanced', 'fast'] as const).map((msaPreset) => {
                        const isActive = settings.msa_preset === msaPreset;
                        return (
                            <button
                                key={msaPreset}
                                type="button"
                                onClick={() => updateSetting('msa_preset', msaPreset)}
                                className={`rounded-lg border p-3 text-left transition-colors ${isActive
                                    ? 'border-sky-500 bg-sky-500/10 text-sky-200'
                                    : 'border-slate-700 bg-slate-900/60 text-slate-300 hover:border-slate-600'
                                    }`}
                            >
                                <div className="text-sm font-medium">{MSA_PRESET_INFO[msaPreset].label}</div>
                                <div className="mt-1 text-[10px] opacity-80">{MSA_PRESET_INFO[msaPreset].description}</div>
                            </button>
                        );
                    })}
                </div>
            </div>

            {showProtenixMsaProvider && (
                <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                    <div>
                        <label className="block text-xs text-slate-500 mb-1">MSA Provider</label>
                        <select
                            value={settings.protenix_msa_backend}
                            onChange={(e) => updateSetting('protenix_msa_backend', e.target.value as QualitySettings['protenix_msa_backend'])}
                            className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300"
                        >
                            <option value="auto">Auto → ColabFold API — external service</option>
                            <option value="local" disabled>Local search disabled — re-preview with API</option>
                            <option value="colabfold_api">{MSA_POLICY.label}</option>
                            <option value="neurosnap_api">Neurosnap API — external keyed service</option>
                        </select>
                        <p className="mt-1 text-[10px] text-slate-600">
                            {MSA_POLICY.local_disabled} {MSA_POLICY.disclosure}
                        </p>
                    </div>

                    {showRemoteMsaHost && (
                        <div>
                            <label className="block text-xs text-slate-500 mb-1">ColabFold API Host</label>
                            <input
                                type="text"
                                value={settings.colabfold_api_host}
                                onChange={(e) => updateSetting('colabfold_api_host', e.target.value)}
                                className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300 font-mono"
                            />
                            <p className="mt-1 text-[10px] text-slate-600">
                                Used when the provider resolves to `colabfold_api`.
                            </p>
                        </div>
                    )}
                </div>
            )}

            {showOpenDDEMsaProvider && (
                <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                    <div>
                        <label className="block text-xs text-slate-500 mb-1">OpenDDE v2 MSA Provider</label>
                        <select
                            aria-label="OpenDDE v2 MSA provider"
                            value={settings.opendde_msa_backend}
                            onChange={(e) => updateSetting('opendde_msa_backend', e.target.value as QualitySettings['opendde_msa_backend'])}
                            className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300"
                        >
                            <option value="auto">Auto (Neurosnap / ColabFold API)</option>
                            <option value="neurosnap_api">Neurosnap API — external keyed service</option>
                            <option value="colabfold_api">{MSA_POLICY.label}</option>
                            <option value="none">None (MSA off)</option>
                        </select>
                        <p className="mt-1 text-[10px] text-slate-600">
                            {MSA_POLICY.local_disabled} {MSA_POLICY.disclosure}
                        </p>
                    </div>
                    {showRemoteMsaHost && (
                        <div>
                            <label className="block text-xs text-slate-500 mb-1">ColabFold API Host</label>
                            <input
                                type="text"
                                value={settings.colabfold_api_host}
                                onChange={(e) => updateSetting('colabfold_api_host', e.target.value)}
                                className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300 font-mono"
                            />
                        </div>
                    )}
                </div>
            )}

            {showRemoteMsaHost && (
                <ColabfoldMsaControls
                    value={hydrateColabfoldMsaSettings(settings)}
                    onChange={value => onSettingsChange({ ...settings, ...value })}
                />
            )}
            {((showProtenixMsaProvider && settings.protenix_msa_backend === 'neurosnap_api') || (showOpenDDEMsaProvider && settings.opendde_msa_backend === 'neurosnap_api')) && (
                <NeurosnapMsaControls
                    value={hydrateNeurosnapMsaSettings(settings)}
                    onChange={value => onSettingsChange({ ...settings, ...value })}
                />
            )}
            {showLocalMsaRuntime && (
                <div className="rounded-lg border border-slate-800 overflow-hidden">
                    <button
                        type="button"
                        onClick={() => setShowMsaRuntimeOverrides((prev) => !prev)}
                        className="w-full flex items-center justify-between px-3 py-2 bg-slate-950/40 hover:bg-slate-900/60 transition-colors"
                    >
                        <span className="text-xs font-medium text-slate-300">
                            {structureValidator === 'protenix' ? 'Local MSA Runtime Overrides' : 'MSA Runtime Overrides'}
                        </span>
                        <span className="text-[10px] text-slate-500">
                            {showMsaRuntimeOverrides ? 'Hide' : 'Show'} advanced
                        </span>
                    </button>

                    {showMsaRuntimeOverrides && (
                        <div className="p-3 space-y-3 bg-slate-950/30">
                            <p className="text-[10px] text-slate-500">
                                These are workflow runtime overrides for the local MSA path. Leave them blank/default unless you are debugging scheduler or DB behavior.
                            </p>

                            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                                <div>
                                    <label className="block text-xs text-slate-500 mb-1">Threads Override</label>
                                    <input
                                        type="number"
                                        min={1}
                                        value={settings.msa_threads ?? ''}
                                        onChange={(e) => updateSetting('msa_threads', e.target.value ? Math.max(1, parseInt(e.target.value, 10) || 1) : null)}
                                        placeholder="task default"
                                        className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300"
                                    />
                                </div>

                                <div>
                                    <label className="block text-xs text-slate-500 mb-1">Use GPU for Local MSA</label>
                                    <label className="flex items-center gap-2 rounded border border-slate-700 bg-slate-900 px-3 py-2 cursor-pointer">
                                        <input
                                            type="checkbox"
                                            checked={settings.msa_use_gpu}
                                            onChange={(e) => updateSetting('msa_use_gpu', e.target.checked)}
                                            className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-sky-500 focus:ring-sky-500"
                                        />
                                        <span className="text-sm text-slate-300">Enable GPU path</span>
                                    </label>
                                </div>
                            </div>

                            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                                <div>
                                    <label className="block text-xs text-slate-500 mb-1">Local DB Path Override</label>
                                    <input
                                        type="text"
                                        value={settings.msa_local_db}
                                        onChange={(e) => updateSetting('msa_local_db', e.target.value)}
                                        placeholder="system default"
                                        className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300 font-mono"
                                    />
                                </div>

                                <div>
                                    <label className="block text-xs text-slate-500 mb-1">MSA Cache Dir Override</label>
                                    <input
                                        type="text"
                                        value={settings.msa_cache_dir}
                                        onChange={(e) => updateSetting('msa_cache_dir', e.target.value)}
                                        placeholder="system default"
                                        className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300 font-mono"
                                    />
                                </div>
                            </div>

                            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                                <div>
                                    <label className="block text-xs text-slate-500 mb-1">GPU Mode</label>
                                    <select
                                        value={settings.msa_gpu_mode}
                                        onChange={(e) => updateSetting('msa_gpu_mode', e.target.value)}
                                        className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300"
                                    >
                                        <option value="auto">Auto</option>
                                        <option value="opportunistic">Opportunistic</option>
                                        <option value="required">Required</option>
                                        <option value="cpu">CPU Only</option>
                                    </select>
                                </div>

                                <div>
                                    <label className="block text-xs text-slate-500 mb-1">GPU Threshold (%)</label>
                                    <input
                                        type="number"
                                        min={0}
                                        max={100}
                                        value={settings.msa_gpu_threshold}
                                        onChange={(e) => updateSetting('msa_gpu_threshold', Math.max(0, Math.min(100, parseInt(e.target.value, 10) || 0)))}
                                        className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300"
                                    />
                                </div>
                            </div>

                            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                                <div>
                                    <label className="block text-xs text-slate-500 mb-1">Preferred GPUs</label>
                                    <input
                                        type="text"
                                        value={settings.msa_preferred_gpus}
                                        onChange={(e) => updateSetting('msa_preferred_gpus', e.target.value.replace(/[^0-9,]/g, ''))}
                                        placeholder="0,1"
                                        className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300"
                                    />
                                </div>

                                <div>
                                    <label className="block text-xs text-slate-500 mb-1">Excluded GPUs</label>
                                    <input
                                        type="text"
                                        value={settings.msa_excluded_gpus}
                                        onChange={(e) => updateSetting('msa_excluded_gpus', e.target.value.replace(/[^0-9,]/g, ''))}
                                        placeholder="2,3"
                                        className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300"
                                    />
                                </div>
                            </div>

                            <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
                                <div>
                                    <label className="block text-xs text-slate-500 mb-1">GPU Server Mode</label>
                                    <select
                                        value={settings.msa_gpu_server_mode}
                                        onChange={(e) => updateSetting('msa_gpu_server_mode', e.target.value)}
                                        className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300"
                                    >
                                        <option value="auto">Auto</option>
                                        <option value="required">Required</option>
                                        <option value="persistent">Persistent</option>
                                        <option value="off">Off</option>
                                    </select>
                                </div>

                                <div>
                                    <label className="block text-xs text-slate-500 mb-1">GPU Server Wait Timeout (s)</label>
                                    <input
                                        type="number"
                                        min={-1}
                                        value={settings.msa_gpu_server_wait_timeout}
                                        onChange={(e) => {
                                            const parsed = parseInt(e.target.value, 10);
                                            updateSetting('msa_gpu_server_wait_timeout', Number.isFinite(parsed) ? Math.max(-1, parsed) : 120);
                                        }}
                                        className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300"
                                    />
                                </div>

                                <div>
                                    <label className="block text-xs text-slate-500 mb-1">GPU Server Startup Wait (s)</label>
                                    <input
                                        type="number"
                                        min={0}
                                        step={0.1}
                                        value={settings.msa_gpu_server_startup_wait}
                                        onChange={(e) => updateSetting('msa_gpu_server_startup_wait', Math.max(0, parseFloat(e.target.value) || 0))}
                                        className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300"
                                    />
                                </div>
                            </div>

                            <div>
                                <label className="block text-xs text-slate-500 mb-1">GPU Server DB Load Mode</label>
                                <input
                                    type="number"
                                    min={0}
                                    value={settings.msa_gpu_server_db_load_mode}
                                    onChange={(e) => updateSetting('msa_gpu_server_db_load_mode', Math.max(0, Math.min(3, parseInt(e.target.value, 10) || 0)))}
                                    className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300"
                                />
                            </div>
                        </div>
                    )}
                </div>
            )}
        </div>
    );
};
