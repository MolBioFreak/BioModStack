import React from 'react';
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
    const showProtenixMsaProvider = structureValidator === 'protenix' && settings.protenix_use_msa;
    const showOpenDDEMsaProvider = structureValidator === 'opendde' && settings.opendde_use_msa;
    const isLegacyLocalProtenixBackend = String(settings.protenix_msa_backend) === 'local';
    const effectiveProtenixBackend: QualitySettings['protenix_msa_backend'] =
        settings.protenix_msa_backend === 'colabfold_api' || settings.protenix_msa_backend === 'neurosnap_api'
            ? settings.protenix_msa_backend
            : 'auto';
    const showRemoteMsaHost = (showProtenixMsaProvider && ['auto', 'colabfold_api'].includes(effectiveProtenixBackend))
        || (showOpenDDEMsaProvider && ['auto', 'colabfold_api'].includes(settings.opendde_msa_backend));

    return (
        <div className="space-y-3 pt-3 border-t border-slate-700/50">
            <div className="flex items-center gap-2 text-sm font-medium text-sky-400">
                MSA Settings
            </div>
            <p className="text-xs text-slate-500">
                {structureValidator === 'protenix'
                    ? 'MSA controls for Protenix validation. Controller-prepared hosted API providers only.'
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
                            aria-label="Protenix MSA provider"
                            value={effectiveProtenixBackend}
                            onChange={(e) => updateSetting('protenix_msa_backend', e.target.value as QualitySettings['protenix_msa_backend'])}
                            className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-sm text-slate-300"
                        >
                            <option value="auto">Auto → ColabFold API — external service</option>
                            <option value="colabfold_api">{MSA_POLICY.label}</option>
                            <option value="neurosnap_api">Neurosnap API — external keyed service</option>
                        </select>
                        {isLegacyLocalProtenixBackend && (
                            <p className="mt-1 text-[10px] text-amber-300" data-legacy-local-msa-notice="true">
                                Saved payload referenced deprecated local MSA search; fresh launches use hosted API selection.
                            </p>
                        )}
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
            {((showProtenixMsaProvider && effectiveProtenixBackend === 'neurosnap_api') || (showOpenDDEMsaProvider && settings.opendde_msa_backend === 'neurosnap_api')) && (
                <NeurosnapMsaControls
                    value={hydrateNeurosnapMsaSettings(settings)}
                    onChange={value => onSettingsChange({ ...settings, ...value })}
                />
            )}
        </div>
    );
};
