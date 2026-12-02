import React, { useEffect, useState } from 'react';
import {
    applyPpiFlowStageMode,
    getPpiFlowOptimizationScenario,
    normalizePpiFlowTuningProfile,
} from '../../components/qualitySettingsLogic';
import { PpiFlowCoreFields } from './PpiFlowCoreFields';
import { PpiFlowMaturationAndPathsFields } from './PpiFlowMaturationAndPathsFields';
import type {
    PPIFlowSettingsFieldsProps,
    PPIFlowStageMode,
    QualitySettings,
} from './types';

export const PPIFlowSettingsFields: React.FC<PPIFlowSettingsFieldsProps> = ({
    settings,
    onSettingsChange,
    allowPostPpiFlowRetry = false,
}) => {
    const updateSetting = <K extends keyof QualitySettings>(key: K, value: QualitySettings[K]) => {
        onSettingsChange({
            ...settings,
            [key]: value,
        });
    };
    const updateSettings = (updates: Partial<QualitySettings>) => {
        onSettingsChange({
            ...settings,
            ...updates,
        });
    };

    const defaultCheckpointPath = `/opt/ppiflow/ckpt/${settings.ppiflow_checkpoint}.ckpt`;
    const overridesEnabled = Boolean(
        settings.ppiflow_heavy_chain || settings.ppiflow_light_chain || settings.ppiflow_antigen_chain,
    );
    const [overrideEnabled, setOverrideEnabled] = useState(overridesEnabled);

    useEffect(() => {
        if (overridesEnabled && !overrideEnabled) {
            setOverrideEnabled(true);
        }
    }, [overridesEnabled, overrideEnabled]);

    const stageMode = (settings.ppiflow_stage_mode || (settings.run_maturation ? 'post_fampnn' : 'off')) as PPIFlowStageMode;
    const tuningProfile = normalizePpiFlowTuningProfile(settings.ppiflow_tuning_profile);
    const optimizationScenario = getPpiFlowOptimizationScenario(stageMode);
    const stageOptimizedAvailable = optimizationScenario !== null;
    const managedByStageProfile = tuningProfile === 'stage_optimized' && stageOptimizedAvailable;
    const stageModeLabel: Record<PPIFlowStageMode, string> = {
        off: 'Off',
        post_rfantibody: 'Pre-sequence backbone refine',
        post_ppiflow: 'Post-PPIFlow backbone reattempt',
        post_fampnn: 'Post FA-MPNN maturation',
        both: 'Both stages',
    };
    const updateStageMode = (next: PPIFlowStageMode) => {
        onSettingsChange(applyPpiFlowStageMode(settings, next));
    };
    const backboneStageEnabled = stageMode === 'post_rfantibody' || stageMode === 'post_ppiflow' || stageMode === 'both';
    const maturationStageEnabled = stageMode === 'post_fampnn' || stageMode === 'both';

    return (
        <div className="space-y-4">
            <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 text-sm font-medium text-teal-400">
                    PPIFlow Stage Control
                    <a
                        href="https://github.com/Mingchenchen/PPIFlow"
                        target="_blank"
                        rel="noreferrer"
                        className="text-xs text-slate-400 hover:text-teal-300 underline"
                    >
                        GitHub
                    </a>
                </div>
            </div>
            <p className="text-[11px] text-slate-500">
                Backbone refinement runs before sequence design. Maturation runs after FA-MPNN. Post-PPIFlow reattempt reuses existing PPIFlow outputs for another sequence-free pass and defaults strict anchors off. Leave loop scopes blank to inherit the workflow-selected CDR set.
            </p>

            <div className={`grid grid-cols-2 gap-2 ${allowPostPpiFlowRetry ? 'md:grid-cols-5' : 'md:grid-cols-4'}`}>
                {([
                    ['off', 'Off'],
                    ['post_rfantibody', 'Pre-sequence'],
                    ...(allowPostPpiFlowRetry ? [['post_ppiflow', 'Post PPIFlow']] as Array<[PPIFlowStageMode, string]> : []),
                    ['post_fampnn', 'Post FA-MPNN'],
                    ['both', 'Both'],
                ] as Array<[PPIFlowStageMode, string]>).map(([value, label]) => (
                    <button
                        key={value}
                        type="button"
                        onClick={() => updateStageMode(value)}
                        className={`rounded-lg border px-3 py-2 text-xs transition-colors ${stageMode === value
                            ? 'border-teal-400 bg-teal-500/15 text-teal-100'
                            : 'border-slate-700 bg-slate-900/70 text-slate-300 hover:border-slate-600'
                            }`}
                    >
                        <div className="font-medium">{label}</div>
                        <div className="mt-0.5 text-[10px] text-slate-500">{stageModeLabel[value]}</div>
                    </button>
                ))}
            </div>

            {stageMode === 'off' && (
                <div className="text-[10px] text-slate-600">
                    Select a PPIFlow stage to reveal the full refinement controls.
                </div>
            )}

            {stageMode !== 'off' && (
                <div className="space-y-4">
                    <PpiFlowCoreFields
                        settings={settings}
                        onSettingsChange={onSettingsChange}
                        updateSetting={updateSetting}
                        stageMode={stageMode}
                        tuningProfile={tuningProfile}
                        optimizationScenario={optimizationScenario}
                        stageOptimizedAvailable={stageOptimizedAvailable}
                        managedByStageProfile={managedByStageProfile}
                    />
                    <PpiFlowMaturationAndPathsFields
                        settings={settings}
                        updateSetting={updateSetting}
                        updateSettings={updateSettings}
                        defaultCheckpointPath={defaultCheckpointPath}
                        overrideEnabled={overrideEnabled}
                        setOverrideEnabled={setOverrideEnabled}
                        backboneStageEnabled={backboneStageEnabled}
                        maturationStageEnabled={maturationStageEnabled}
                    />
                </div>
            )}
        </div>
    );
};
