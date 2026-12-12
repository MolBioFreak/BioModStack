import React from 'react';
import { ParamField } from '../../components/ModelParameterField';
import { SequenceDesignerSettings } from '../../components/SequenceDesignerSettings';
import {
    FAMPNN_CHECKPOINT_OPTIONS,
    FAMPNN_TEMPERATURE_PRESETS,
    type QualitySettings,
    type UpdateQualitySetting,
} from './types';

interface FampnnSettingsSectionProps {
    settings: QualitySettings;
    updateSetting: UpdateQualitySetting;
}

export const FampnnSettingsSection: React.FC<FampnnSettingsSectionProps> = ({
    settings,
    updateSetting,
}) => (
    <div className="space-y-3 pt-3 border-t border-slate-700/50">
        <div className="flex items-center gap-2 text-sm font-medium text-blue-400">
            Sequence Design (FAMPNN)
        </div>

        <div className="grid grid-cols-2 gap-4">
            <div>
                <label className="block text-xs text-slate-500 mb-1">Checkpoint</label>
                <select
                    value={settings.fampnn_checkpoint}
                    onChange={(e) => updateSetting('fampnn_checkpoint', e.target.value)}
                    className="w-full bg-slate-800 border border-slate-700 rounded px-2 py-1 text-sm text-slate-300"
                >
                    <option value="">Default: FAMPNN (0.0A)</option>
                    {FAMPNN_CHECKPOINT_OPTIONS.map((option) => (
                        <option key={option.value} value={option.value}>{option.label}</option>
                    ))}
                </select>
                <p className="mt-1 text-[10px] text-slate-600">
                    Defaults to FAMPNN (0.0A). Pick a different checkpoint or override path if needed.
                </p>
            </div>

            <div>
                <label className="block text-xs text-slate-500 mb-1">Checkpoint Path Override</label>
                <input
                    type="text"
                    value={settings.fampnn_checkpoint_path}
                    onChange={(e) => updateSetting('fampnn_checkpoint_path', e.target.value)}
                    placeholder="/app/fampnn/weights/custom.pt"
                    className="w-full bg-slate-800 border border-slate-700 rounded px-2 py-1 text-sm text-slate-300 font-mono"
                />
                <p className="mt-1 text-[10px] text-slate-600">
                    Optional manual path. If set, this overrides the checkpoint dropdown.
                </p>
            </div>
        </div>

        <div className="rounded-lg border border-slate-700/50 bg-slate-950/40 px-3 py-2">
            <div className="text-[11px] font-medium text-slate-300">Checkpoint guidance</div>
            <div className="mt-1 space-y-1 text-[10px] text-slate-500">
                {FAMPNN_CHECKPOINT_OPTIONS.map((option) => (
                    <div key={option.value}>
                        <code className="text-slate-300">{option.value}</code>: {option.description}
                    </div>
                ))}
            </div>
        </div>

        <div className="grid grid-cols-2 gap-4">
            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Temperature <span className="text-slate-600">({settings.fampnn_temperature.toFixed(4)})</span>
                </label>
                <input
                    type="range"
                    min={-4}
                    max={0}
                    step={0.1}
                    value={Math.log10(settings.fampnn_temperature)}
                    onChange={(e) => updateSetting('fampnn_temperature', Math.pow(10, parseFloat(e.target.value)))}
                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-blue-500"
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>0.0001</span>
                    <span>0.01</span>
                    <span>1.0</span>
                </div>
                <div className="mt-2 flex flex-wrap gap-2">
                    {FAMPNN_TEMPERATURE_PRESETS.map((preset) => {
                        const isActive = Math.abs(settings.fampnn_temperature - preset.value) < 1e-9;
                        return (
                            <button
                                key={preset.label}
                                type="button"
                                onClick={() => updateSetting('fampnn_temperature', preset.value)}
                                className={`rounded border px-2 py-1 text-[10px] transition-colors ${isActive
                                    ? 'border-blue-500 bg-blue-500/15 text-blue-300'
                                    : 'border-slate-700 bg-slate-900/60 text-slate-400 hover:border-slate-600'
                                    }`}
                            >
                                {preset.label} {preset.value}
                            </button>
                        );
                    })}
                </div>
                <p className="mt-2 text-[10px] text-slate-600">
                    Temperature is always controlled explicitly here and will not be reset by other controls.
                </p>
            </div>

            <div>
                <label className="block text-xs text-slate-500 mb-1">
                    Denoising Steps <span className="text-slate-600">({settings.fampnn_num_steps})</span>
                </label>
                <input
                    type="range"
                    min={50}
                    max={500}
                    step={50}
                    value={settings.fampnn_num_steps}
                    onChange={(e) => updateSetting('fampnn_num_steps', parseInt(e.target.value))}
                    className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-blue-500"
                />
                <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                    <span>50</span>
                    <span>250</span>
                    <span>500</span>
                </div>
            </div>
        </div>

        <div>
            <label className="block text-xs text-slate-500 mb-1">
                PSCE Threshold <span className="text-slate-600">({settings.fampnn_psce_threshold.toFixed(2)})</span>
            </label>
            <input
                type="range"
                min={0.1}
                max={0.5}
                step={0.05}
                value={settings.fampnn_psce_threshold}
                onChange={(e) => updateSetting('fampnn_psce_threshold', parseFloat(e.target.value))}
                className="w-full h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-blue-500"
            />
            <div className="flex justify-between text-[10px] text-slate-600 mt-1">
                <span>0.1 (strict)</span>
                <span>0.3</span>
                <span>0.5 (permissive)</span>
            </div>
        </div>

        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <label className="flex items-start gap-3 rounded-lg border border-slate-700/60 bg-slate-950/40 px-3 py-3 text-sm text-slate-300">
                <input
                    type="checkbox"
                    checked={settings.lock_target_chains}
                    onChange={(e) => updateSetting('lock_target_chains', e.target.checked)}
                    className="mt-0.5 h-4 w-4 rounded border-slate-600 bg-slate-800 text-blue-500 focus:ring-blue-500"
                />
                <span>
                    <span className="font-medium text-slate-200">Lock target chains</span>
                    <span className="mt-1 block text-[10px] text-slate-500">
                        Keeps all non-antibody protein chains sequence-fixed during FAMPNN and maturation redesign so the antigen is never mutated.
                    </span>
                </span>
            </label>

            <label className="flex items-start gap-3 rounded-lg border border-slate-700/60 bg-slate-950/40 px-3 py-3 text-sm text-slate-300">
                <input
                    type="checkbox"
                    checked={settings.lock_antibody_framework}
                    onChange={(e) => updateSetting('lock_antibody_framework', e.target.checked)}
                    className="mt-0.5 h-4 w-4 rounded border-slate-600 bg-slate-800 text-blue-500 focus:ring-blue-500"
                />
                <span>
                    <span className="font-medium text-slate-200">Lock framework outside active CDRs</span>
                    <span className="mt-1 block text-[10px] text-slate-500">
                        Applies to CDR-focused redesign modes. Disable only if you explicitly want framework drift during FAMPNN/PPIFlow redesign.
                    </span>
                </span>
            </label>
        </div>
    </div>
);

interface CalibySettingsSectionProps {
    settings: QualitySettings;
    onSettingsChange: (settings: QualitySettings) => void;
    updateSetting: UpdateQualitySetting;
    calibyFields: UntypedApiValue[];
    calibyError: string | null;
}

export const CalibySettingsSection: React.FC<CalibySettingsSectionProps> = ({
    settings,
    onSettingsChange,
    updateSetting,
    calibyFields,
    calibyError,
}) => (
    <div className="space-y-3 pt-3 border-t border-slate-700/50">
        <div className="flex items-center gap-2 text-sm font-medium text-teal-300">
            Sequence Design (Caliby Experimental)
            <a
                href="https://github.com/ProteinDesignLab/caliby"
                target="_blank"
                rel="noreferrer"
                className="text-xs text-slate-400 underline hover:text-teal-200"
            >
                GitHub
            </a>
        </div>
        <p className="text-xs text-slate-500">
            Structure-conditioned Potts sequence design for hard or non-ideal backbones. In the nanobody workflow this is intended as an experimental alternative to FA-MPNN for CDR-focused redesign.
        </p>

        {calibyError && <p role="status">Caliby settings unavailable: {calibyError}. Saved settings are retained.</p>}
        {!calibyFields.length && !calibyError && <p role="status">Loading Caliby settings…</p>}
        <SequenceDesignerSettings
            fields={calibyFields}
            renderField={field => (
                <ParamField
                    param={field}
                    params={settings}
                    updateParam={(key, value) => onSettingsChange({ ...settings, [key]: value })}
                    setShowFileBrowser={() => {}}
                    setActiveSequenceField={() => {}}
                    setShowSequenceManager={() => {}}
                    ligandPresets={[]}
                />
            )}
        />
        {settings.caliby_sampling_overrides_json && (
            <p className="text-xs text-slate-500">
                Historical sampling overrides are retained for server normalization; new edits use the typed model settings above.
            </p>
        )}

        <div className="rounded-lg border border-slate-700/60 bg-slate-900/40 p-3">
            <label className="flex items-start gap-3">
                <input
                    type="checkbox"
                    checked={settings.enable_caliby_filter}
                    onChange={(e) => updateSetting('enable_caliby_filter', e.target.checked)}
                    className="mt-0.5 h-4 w-4 rounded border-slate-600 bg-slate-800 text-teal-500 focus:ring-teal-500"
                />
                <span>
                    <span className="font-medium text-slate-200">Pre-validation Caliby filter</span>
                    <span className="mt-1 block text-[10px] text-slate-500">
                        Gate Caliby candidates on Potts energy and optional self-consistency metrics before Boltz or Protenix.
                    </span>
                </span>
            </label>
            <div className="mt-3 grid grid-cols-3 gap-4">
                <div>
                    <label className="block text-xs text-slate-500 mb-1">Max Potts Energy</label>
                    <input
                        type="number"
                        step="0.01"
                        value={settings.caliby_max_potts_energy ?? ''}
                        disabled={!settings.enable_caliby_filter}
                        onChange={(e) => updateSetting('caliby_max_potts_energy', e.target.value === '' ? null : parseFloat(e.target.value))}
                        className="w-full rounded border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-300 disabled:opacity-50"
                    />
                </div>
                <div>
                    <label className="block text-xs text-slate-500 mb-1">Min SC pLDDT</label>
                    <input
                        type="number"
                        step="0.1"
                        min="0"
                        max="100"
                        value={settings.caliby_min_sc_plddt ?? ''}
                        disabled={!settings.enable_caliby_filter || !settings.caliby_run_self_consistency_eval}
                        onChange={(e) => updateSetting('caliby_min_sc_plddt', e.target.value === '' ? null : parseFloat(e.target.value))}
                        className="w-full rounded border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-300 disabled:opacity-50"
                    />
                </div>
                <div>
                    <label className="block text-xs text-slate-500 mb-1">Max SC RMSD</label>
                    <input
                        type="number"
                        step="0.01"
                        min="0"
                        value={settings.caliby_max_sc_rmsd ?? ''}
                        disabled={!settings.enable_caliby_filter || !settings.caliby_run_self_consistency_eval}
                        onChange={(e) => updateSetting('caliby_max_sc_rmsd', e.target.value === '' ? null : parseFloat(e.target.value))}
                        className="w-full rounded border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-300 disabled:opacity-50"
                    />
                </div>
            </div>
        </div>
    </div>
);
