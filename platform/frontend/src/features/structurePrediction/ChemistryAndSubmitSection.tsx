import { BoltzChemistryControls } from '../../components/BoltzChemistryControls';
import { Esmfold2ChemistryControls } from '../../components/Esmfold2ChemistryControls';
import { FrustratometerSettingsPanel } from '../../components/frustratometer/FrustratometerSettingsPanel';
import { LigandSelector } from '../../components/LigandSelector';
import { ModelIntegrationControl } from '../../components/ModelIntegrationControl';
import { OpenDDEChemistryControls } from '../../components/OpenDDEChemistryControls';
import { ProtenixChemistryControls } from '../../components/ProtenixChemistryControls';
import { protenixEntityKey, updateProtenixComponent } from '../../components/protenixChemistry';
import type { useStructurePredictionController } from './useStructurePredictionController';

interface ChemistryAndSubmitSectionProps {
    ctrl: ReturnType<typeof useStructurePredictionController>;
}

export function ChemistryAndSubmitSection({ ctrl }: ChemistryAndSubmitSectionProps) {
    return (
        <>
            {ctrl.chemistryErrors.map((error) => (
                <p role="alert" key={error} className="rounded-lg border border-red-500/40 bg-red-950/40 px-3 py-2 text-xs text-red-200">
                    {error}
                </p>
            ))}
            {(ctrl.usesBoltz || ctrl.usesFoldCp) && !ctrl.isBoltzApi && (
                <BoltzChemistryControls
                    components={ctrl.chemistryComponents}
                    onComponentChange={ctrl.changeChemistryComponent}
                    constraints={ctrl.boltzConstraints}
                    onConstraintsChange={ctrl.setBoltzConstraints}
                    properties={ctrl.boltzProperties}
                    onPropertiesChange={ctrl.setBoltzProperties}
                    seed={ctrl.boltzSeed}
                    onSeedChange={ctrl.setBoltzSeed}
                    hideSeed={ctrl.isBoltzCpLaunch}
                />
            )}
            {ctrl.usesEsmFold2 && (
                <Esmfold2ChemistryControls
                    components={ctrl.chemistryComponents}
                    settings={ctrl.esmComponents}
                    onComponentChange={(key, patch) => {
                        if (key === protenixEntityKey(ctrl.primaryChemistry)) ctrl.setPrimaryChemistry((previous) => updateProtenixComponent(previous, patch));
                        else ctrl.setLigands((previous) => previous.map((c) => protenixEntityKey(c) === key ? { ...updateProtenixComponent(c, patch), name: c.name } : c));
                    }}
                    onChange={(key, value) => ctrl.setEsmComponents((previous) => ({ ...previous, [key]: value }))}
                    bonds={ctrl.esmBonds}
                    onBondsChange={ctrl.setEsmBonds}
                    distograms={ctrl.esmDistograms}
                    onDistogramsChange={ctrl.setEsmDistograms}
                />
            )}
            {ctrl.usesProtenix && (
                <ProtenixChemistryControls
                    components={ctrl.chemistryComponents}
                    onComponentChange={ctrl.changeChemistryComponent}
                    bonds={ctrl.protenixBonds}
                    onBondsChange={ctrl.setProtenixBonds}
                    constraint={ctrl.protenixConstraint}
                    onConstraintChange={ctrl.setProtenixConstraint}
                />
            )}
            {ctrl.usesOpendde && (
                <OpenDDEChemistryControls
                    settings={ctrl.openddeSettings}
                    onSettingsChange={ctrl.handleOpenddeSettingsChange}
                    components={ctrl.chemistryComponents}
                    onComponentChange={ctrl.changeChemistryComponent}
                    bonds={ctrl.protenixBonds}
                    onBondsChange={ctrl.setProtenixBonds}
                    distanceConstraint={ctrl.openddeDistanceConstraint}
                    onDistanceConstraintChange={ctrl.setOpenddeDistanceConstraint}
                    tfgConstraint={ctrl.openddeTfgConstraint}
                    onTfgConstraintChange={ctrl.setOpenddeTfgConstraint}
                    onImportStructure={ctrl.handleImportOpenDDEStructure}
                    hideRuntimeControls
                    hideValidationAlerts
                />
            )}
            {ctrl.chemistryComponents.some((c) => ctrl.sequenceAnnotationOrigins[protenixEntityKey(c)] !== undefined && ctrl.sequenceAnnotationOrigins[protenixEntityKey(c)] !== c.sequence) && (
                <div role="status" className="rounded-lg border border-amber-500/40 bg-amber-950/40 p-3 text-xs text-amber-200 space-y-2">
                    <p>Sequence changed: previous alignments and template paths were cleared. Retained modifications and bond/contact/pocket residue positions are not remapped; review their positional intent in the model-native controls. Submission behavior is unchanged.</p>
                    <button
                        type="button"
                        className="rounded border border-amber-400/50 bg-amber-500/15 px-2.5 py-1 text-xs font-medium text-amber-100 hover:bg-amber-500/25"
                        onClick={() => ctrl.setSequenceAnnotationOrigins(Object.fromEntries(ctrl.chemistryComponents.filter((c) => c.sequence).map((c) => [protenixEntityKey(c), c.sequence!])))}
                    >
                        Keep reviewed positions on this sequence
                    </button>
                </div>
            )}
            <LigandSelector
                countedCopies={true}
                ligands={ctrl.ligands}
                setLigands={ctrl.setLigands}
                showCustomSmiles={true}
                onImportProtein={ctrl.targetModal.openAdditionalProteinModal}
            />

            {ctrl.launchError && (
                <p role="alert" className="mb-3 rounded-lg border border-red-500/40 bg-red-950/40 p-3 text-sm text-red-100">
                    {ctrl.launchError}
                </p>
            )}
            {!ctrl.isBoltzApi && !ctrl.continuationChains && (
                <div className="rounded-xl border border-slate-700/60 bg-slate-900/50 p-4">
                    <ModelIntegrationControl
                        modelId="pytorch_frustratometer"
                        workflowId="structure_prediction"
                        checked={ctrl.runFrustratometer}
                        onChange={ctrl.updateRunFrustratometer}
                        fallbackLabel="Frustration analysis"
                        integration={ctrl.frustratometerIntegration}
                        settingsControl={<FrustratometerSettingsPanel value={ctrl.frustratometerSettings} onChange={ctrl.setFrustratometerSettings} />}
                    />
                </div>
            )}
            <div className={`sticky bottom-3 z-20 flex flex-wrap ${ctrl.isBoltzApi ? 'justify-end' : 'justify-between'} items-center gap-4 rounded-xl border border-slate-700/80 bg-slate-900/95 px-4 py-3 shadow-xl backdrop-blur`}>
                {!ctrl.isBoltzApi && (
                    <div className="flex flex-wrap items-center gap-5">
                        <label className="flex items-center gap-2 cursor-pointer text-slate-400 hover:text-slate-300">
                            <input
                                type="checkbox"
                                checked={ctrl.allowRetries}
                                onChange={(e) => ctrl.setAllowRetries(e.target.checked)}
                                className="w-4 h-4 rounded border-slate-600 bg-slate-800 text-amber-500 focus:ring-amber-500"
                            />
                            <span className="text-sm">Allow Retries</span>
                            <span className="text-xs text-slate-500">(retry OOM errors)</span>
                        </label>
                    </div>
                )}
                <button
                    onClick={ctrl.handleSubmit}
                    disabled={!ctrl.resolvedPredictorSelection.valid || Boolean(ctrl.sequenceError) || (!ctrl.sequence && !ctrl.hasBatchEntries) || ctrl.submitMutation.isPending || ctrl.boltzApiSubmitMutation.isPending || ctrl.boltzApiEstimating || (ctrl.isBoltzApi && (!ctrl.boltzApiStatus || ctrl.boltzApiStatus.available === false))}
                    className="px-6 py-3 bg-gradient-to-r from-blue-600 to-accent-secondary hover:from-blue-500 hover:to-accent disabled:opacity-50 disabled:grayscale text-white font-bold rounded-lg shadow-lg shadow-accent/20 transition-all transform active:scale-95"
                >
                    {ctrl.isBoltzApi
                        ? (ctrl.boltzApiSubmitMutation.isPending
                            ? 'Queueing Boltz API job...'
                            : ctrl.boltzApiEstimating
                                ? 'Estimating API cost...'
                                : ctrl.boltzApiEstimate
                                    ? 'Queue Boltz API job'
                                    : 'Estimate API cost')
                        : (ctrl.submitMutation.isPending ? 'Submitting...' : 'Launch Prediction')}
                </button>
            </div>
        </>
    );
}
