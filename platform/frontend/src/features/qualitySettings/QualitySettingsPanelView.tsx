import React, { useEffect, useState } from 'react';
import { fetchModelById } from '../../lib/api';
import { MsaSettingsSection } from './MsaSettingsSection';
import { PPIFlowSettingsFields } from './PpiFlowSettingsFields';
import {
    PostValidationFilteringSection,
    PreValidationFilteringSection,
    RfantibodySettingsSection,
} from './RfantibodyAndFilteringSections';
import {
    CalibySettingsSection,
    FampnnSettingsSection,
} from './SequenceDesignSettingsSections';
import { StructureValidationSettingsSection } from './StructureValidationSettingsSection';
import type { QualitySettings, QualitySettingsPanelProps } from './types';

export const QualitySettingsPanel: React.FC<QualitySettingsPanelProps> = ({
    settings,
    onSettingsChange,
    structureValidator = 'boltz2',
    allowPostPpiFlowRetry = false,
    showRfantibodySettings = true,
    showStructureValidationSettings = true,
    showFampnnSettings = true,
    showCalibySettings = false,
    showPreValidationFiltering = true,
    showPostValidationFiltering = true,
    selectedHotspots,
    binderEntityIndices,
    targetEntityIndex,
    targetChains,
    targetChainResidues,
}) => {
    const [isExpanded, setIsExpanded] = useState(false);
    const [calibyFields, setCalibyFields] = useState<UntypedApiValue[]>([]);
    const [calibyError, setCalibyError] = useState<string | null>(null);

    useEffect(() => {
        if (!showCalibySettings) return;
        let current = true;
        setCalibyError(null);
        fetchModelById('caliby_binder').then(({ data }) => {
            if (!current) return;
            const mode = data.modes?.find((row: UntypedApiValue) => row.id === 'design');
            setCalibyFields((data.params ?? []).filter((field: UntypedApiValue) =>
                field.name.startsWith('caliby_') && !field.hidden
                && !['caliby_num_seqs_per_pdb', 'caliby_design_positions'].includes(field.name)
                && (!mode?.params?.length || mode.params.includes(field.name))));
        }).catch(reason => { if (current) setCalibyError(String(reason)); });
        return () => { current = false; };
    }, [showCalibySettings]);

    const updateSetting = <K extends keyof QualitySettings>(key: K, value: QualitySettings[K]) => {
        onSettingsChange({ ...settings, [key]: value });
    };

    const msaEnabled = structureValidator === 'protenix'
        ? settings.protenix_use_msa
        : structureValidator === 'opendde'
            ? settings.opendde_use_msa
            : settings.boltz_use_msa;

    return (
        <div className="bg-slate-900/50 border border-slate-700/50 rounded-lg overflow-hidden">
            <button
                onClick={() => setIsExpanded(!isExpanded)}
                className="w-full flex items-center justify-between p-4 hover:bg-slate-800/30 transition-colors"
            >
                <div className="flex items-center gap-3">
                    <div className="text-left">
                        <h3 className="text-sm font-medium text-slate-300">Quality Settings</h3>
                        <p className="text-xs text-slate-500">
                            Active workflow and model-specific controls only.
                        </p>
                    </div>
                </div>
                <span className={`text-slate-400 transition-transform ${isExpanded ? 'rotate-180' : ''}`}>
                    ▼
                </span>
            </button>

            {isExpanded && (
                <div className="px-4 pb-4 space-y-4">
                    {showRfantibodySettings && (
                        <RfantibodySettingsSection settings={settings} updateSetting={updateSetting} />
                    )}

                    {showStructureValidationSettings && (
                        <>
                            <StructureValidationSettingsSection
                                settings={settings}
                                structureValidator={structureValidator}
                                updateSetting={updateSetting}
                                onSettingsChange={onSettingsChange}
                                selectedHotspots={selectedHotspots}
                                binderEntityIndices={binderEntityIndices}
                                targetEntityIndex={targetEntityIndex}
                                targetChains={targetChains}
                                targetChainResidues={targetChainResidues}
                            />
                            {msaEnabled && (
                                <MsaSettingsSection
                                    settings={settings}
                                    onSettingsChange={onSettingsChange}
                                    structureValidator={structureValidator}
                                    updateSetting={updateSetting}
                                />
                            )}
                        </>
                    )}

                    {showFampnnSettings && (
                        <FampnnSettingsSection settings={settings} updateSetting={updateSetting} />
                    )}

                    {showCalibySettings && (
                        <CalibySettingsSection
                            settings={settings}
                            onSettingsChange={onSettingsChange}
                            updateSetting={updateSetting}
                            calibyFields={calibyFields}
                            calibyError={calibyError}
                        />
                    )}

                    <div className="space-y-3 pt-3 border-t border-slate-700/50">
                        <PPIFlowSettingsFields
                            settings={settings}
                            onSettingsChange={onSettingsChange}
                            allowPostPpiFlowRetry={allowPostPpiFlowRetry}
                        />
                    </div>

                    {showPreValidationFiltering && (
                        <PreValidationFilteringSection settings={settings} updateSetting={updateSetting} />
                    )}

                    {showPostValidationFiltering && (
                        <PostValidationFilteringSection
                            settings={settings}
                            onSettingsChange={onSettingsChange}
                            structureValidator={structureValidator}
                            updateSetting={updateSetting}
                        />
                    )}

                    {structureValidator !== 'protenix' && settings.boltz_use_potentials && (
                        <div className="p-3 bg-accent/10 border border-accent/30 rounded-lg">
                            <div className="flex items-start gap-2">
                                <div>
                                    <div className="text-sm font-medium text-accent">Boltz-2x Mode Active</div>
                                    <p className="text-xs text-slate-400">
                                        Physics-based potentials will improve structural quality but increase runtime.
                                    </p>
                                </div>
                            </div>
                        </div>
                    )}
                </div>
            )}
        </div>
    );
};

export default QualitySettingsPanel;
