import { ExecutionTargetPicker } from '../../components/ExecutionTargetPicker';
import { BoltzApiPanel, BoltzSettingsPanel } from './BoltzSettingsPanel';
import { ChemistryAndSubmitSection } from './ChemistryAndSubmitSection';
import { ContinuationVerificationSection } from './ContinuationVerificationSection';
import { HeaderAndPredictorSection } from './HeaderAndPredictorSection';
import { MsaOptionsPanel } from './MsaOptionsPanel';
import type { OpenDDEMsaBackend } from '../../components/openddeChemistry';
import { Esmfold2SettingsPanel, OpenDDESettingsPanel, ProtenixSettingsPanel } from './ProtenixAndEsmSettingsPanel';
import { SequenceAndBatchSection } from './SequenceAndBatchSection';
import { TargetGeometrySection } from './TargetGeometrySection';
import type { StructurePredictionTemplateProps } from './types';
import { UnifiedInputModal } from './UnifiedInputModal';
import { useStructurePredictionController } from './useStructurePredictionController';

export function StructurePredictionTemplate(props: StructurePredictionTemplateProps) {
    const { onBack, onOpenTemplateManager } = props;
    const ctrl = useStructurePredictionController(props);
    const showBoltzParams = (ctrl.usesBoltz || ctrl.usesFoldCp) && !ctrl.isBoltzApi;
    const showProtenixParams = ctrl.usesProtenix;
    const showOpenddeParams = ctrl.usesOpendde;
    const showEsmFold2Params = ctrl.usesEsmFold2;

    return (
        <div className="bg-slate-800/30 border border-slate-700 rounded-xl p-6 animate-in fade-in slide-in-from-bottom-4 duration-500">
            <ExecutionTargetPicker workflowRequest={ctrl.workflowRequest} requiredGpus={ctrl.requestedGpuCount} />
            {ctrl.continuationChains && (
                <ContinuationVerificationSection
                    continuationChains={ctrl.continuationChains}
                    continuationRecipe={ctrl.continuationRecipe}
                    continuationChain={ctrl.continuationChain}
                    authorResidues={ctrl.initialValues?._source_prepared?.author_residues}
                    onClear={ctrl.handleClearContinuation}
                    onSelectChain={ctrl.handleSelectContinuationChain}
                    onAdoptRecipe={ctrl.handleAdoptContinuationRecipe}
                />
            )}

            <div className="space-y-6">
                <HeaderAndPredictorSection
                    onBack={onBack}
                    onOpenTemplateManager={onOpenTemplateManager}
                    resolvedPredictorSelection={ctrl.resolvedPredictorSelection}
                    submitTarget={ctrl.submitTarget}
                    currentTemplateParams={ctrl.currentTemplateParams}
                    sequenceHandoffLoading={ctrl.sequenceHandoffLoading}
                    sequenceHandoffError={ctrl.sequenceHandoffError}
                    jobName={ctrl.jobName}
                    setJobName={ctrl.setJobName}
                    isBoltzApi={ctrl.isBoltzApi}
                    pinnedGpus={ctrl.pinnedGpus}
                    setPinnedGpus={ctrl.setPinnedGpus}
                    clearGpuPinning={ctrl.clearGpuPinning}
                    gpuOptions={ctrl.gpuOptions}
                    lockGpus={ctrl.lockGpus}
                    setLockGpus={ctrl.setLockGpus}
                    boltzCpPlacementError={ctrl.boltzCpPlacementError}
                    isBoltzCpLaunch={ctrl.isBoltzCpLaunch}
                    isPoolTarget={ctrl.isPoolTarget}
                    requestedGpuCount={ctrl.requestedGpuCount}
                    refreshGpuTelemetry={ctrl.refreshGpuTelemetry}
                    launchConfig={ctrl.launchConfig}
                    predictorOptions={ctrl.predictorOptions}
                    selectedPredictorId={ctrl.selectedPredictorId}
                    predictor={ctrl.predictor}
                    setPredictor={ctrl.setPredictor}
                    initialValues={ctrl.initialValues}
                    predictionMode={ctrl.predictionMode}
                />

                <SequenceAndBatchSection
                    primaryInput={ctrl.primaryInput}
                    sequence={ctrl.sequence}
                    sequenceName={ctrl.sequenceName}
                    setSequenceName={ctrl.setSequenceName}
                    primaryChainId={ctrl.primaryChainId}
                    chainDisplayItems={ctrl.chainDisplayItems}
                    onChainLabelChange={ctrl.setChainDisplayLabel}
                    sequenceError={ctrl.sequenceError}
                    geometryResetNotice={ctrl.targetModal.geometryResetNotice}
                    onPrimarySequenceEdit={ctrl.targetModal.handlePrimarySequenceEdit}
                    onOpenImportModal={ctrl.targetModal.openPrimaryInputModal}
                    onOpenSaveModal={ctrl.targetModal.openSaveToLibraryModal}
                    showParallelJobs={ctrl.launchConfig.showParallelJobs && !ctrl.isBoltzApi && !ctrl.isBoltzCpLaunch}
                    numParallelJobs={ctrl.numParallelJobs}
                    setNumParallelJobs={ctrl.setNumParallelJobs}
                    hasBatchEntries={ctrl.hasBatchEntries}
                    showSequenceBatch={ctrl.launchConfig.showSequenceBatch && !ctrl.isBoltzApi}
                    activeBatchTargetSequence={ctrl.activeBatchTargetSequence}
                    activeBatchTargetChainId={ctrl.activeBatchTargetChainId}
                    activeBatchTargetChain={ctrl.activeBatchTargetChain}
                    selectedSeqPositions={ctrl.targetModal.selectedSeqPositions}
                    setSelectedSeqPositions={ctrl.targetModal.setSelectedSeqPositions}
                    focusedResidue={ctrl.targetModal.focusedResidue}
                    onApplyVariantsToBatch={ctrl.handleApplyVariantsToBatch}
                    initialMutagenesisVariants={ctrl.initialMutagenesisVariants}
                    defaultMutagenesisOpen={Boolean(ctrl.initialValues?.open_mutagenesis_panel || ctrl.initialMutagenesisVariants.length > 0)}
                    sequenceBatchPrefix={ctrl.sequenceBatchPrefix}
                    setSequenceBatchPrefix={ctrl.setSequenceBatchPrefix}
                    complexMode={ctrl.complexMode}
                    proteinBatchTargets={ctrl.proteinBatchTargets}
                    replacementError={ctrl.replacementError}
                    resolvedSequenceBatchComponentId={ctrl.resolvedSequenceBatchComponentId}
                    setSequenceBatchComponentId={ctrl.setSequenceBatchComponentId}
                    batchEntriesPreview={ctrl.batchEntriesPreview}
                    sequenceBatchInput={ctrl.sequenceBatchInput}
                    setSequenceBatchInput={ctrl.setSequenceBatchInput}
                    batchFormat={ctrl.batchFormat}
                    batchChainCount={ctrl.batchChainCount}
                    batchUniqueMonomerCount={ctrl.batchUniqueMonomerCount}
                    showBatchChunkingControls={ctrl.showBatchChunkingControls}
                    sequenceBatchAutoSplit={ctrl.sequenceBatchAutoSplit}
                    setSequenceBatchAutoSplit={ctrl.setSequenceBatchAutoSplit}
                    sequenceBatchChunkSize={ctrl.sequenceBatchChunkSize}
                    setSequenceBatchChunkSize={ctrl.setSequenceBatchChunkSize}
                />

                {ctrl.targetModal.targetSource && (
                    <TargetGeometrySection
                        targetSource={ctrl.targetModal.targetSource}
                        targetSourceChainId={ctrl.targetModal.targetSourceChainId}
                        primaryChainId={ctrl.primaryChainId}
                        targetSourcePath={ctrl.targetModal.targetSourcePath}
                        targetStructure={ctrl.targetModal.targetStructure}
                        selectedTargetModel={ctrl.targetModal.selectedTargetModel}
                        setSelectedTargetModel={ctrl.targetModal.setSelectedTargetModel}
                        targetPreview={ctrl.targetModal.targetPreview}
                        selectedResidueRefs={ctrl.targetModal.selectedResidueRefs}
                        on3DResidueClick={ctrl.targetModal.handle3DResidueClick}
                        activeTargetChain={ctrl.targetModal.activeTargetChain}
                        sequence={ctrl.sequence}
                        selectedSeqPositions={ctrl.targetModal.selectedSeqPositions}
                        setSelectedSeqPositions={ctrl.targetModal.setSelectedSeqPositions}
                        setFocusedResidue={ctrl.targetModal.setFocusedResidue}
                        complexMode={ctrl.complexMode}
                        usesBoltz={ctrl.usesBoltz}
                        isBoltzApi={ctrl.isBoltzApi}
                        usesProtenix={ctrl.usesProtenix}
                        boltzTargetGeometryMode={ctrl.boltzTargetGeometryMode}
                        setBoltzTargetGeometryMode={ctrl.setBoltzTargetGeometryMode}
                        protenixTargetGeometryMode={ctrl.protenixTargetGeometryMode}
                        setProtenixTargetGeometryMode={ctrl.setProtenixTargetGeometryMode}
                        onClearSource={ctrl.targetModal.clearTargetSource}
                    />
                )}

                {ctrl.isBoltzApi && (
                    <BoltzApiPanel
                        structureDocumentationTopics={['boltz2']}
                        boltzApiStatus={ctrl.boltzApiStatus}
                        boltzUseMsa={ctrl.boltzUseMsa}
                        setBoltzUseMsa={ctrl.setBoltzUseMsa}
                        boltzNumSamples={ctrl.boltzNumSamples}
                        setBoltzNumSamples={ctrl.setBoltzNumSamples}
                        boltzApiEstimate={ctrl.boltzApiEstimate}
                        boltzApiEstimateApproved={ctrl.boltzApiEstimateApproved}
                        setBoltzApiEstimateApproved={ctrl.setBoltzApiEstimateApproved}
                        boltzApiEstimateError={ctrl.boltzApiEstimateError}
                    />
                )}

                {showBoltzParams && (
                    <BoltzSettingsPanel
                        isBoltzCpLaunch={ctrl.isBoltzCpLaunch}
                        showMsaControls={ctrl.launchConfig.showMsaControls}
                        structureDocumentationTopics={showProtenixParams ? ['boltz2'] : ctrl.structureDocumentationTopics}
                        boltzUsePotentials={ctrl.boltzUsePotentials}
                        setBoltzUsePotentials={ctrl.setBoltzUsePotentials}
                        boltzUseMsa={ctrl.boltzUseMsa}
                        setBoltzUseMsa={ctrl.setBoltzUseMsa}
                        boltzRecyclingSteps={ctrl.boltzRecyclingSteps}
                        setBoltzRecyclingSteps={ctrl.setBoltzRecyclingSteps}
                        boltzSamplingSteps={ctrl.boltzSamplingSteps}
                        setBoltzSamplingSteps={ctrl.setBoltzSamplingSteps}
                        boltzQualityState={ctrl.boltzQualityState}
                        bcpCpTopology={ctrl.bcpCpTopology}
                        setBcpCpTopology={ctrl.setBcpCpTopology}
                        bcpRequestedSizeCp={ctrl.bcpRequestedSizeCp}
                        setBcpRequestedSizeCp={ctrl.setBcpRequestedSizeCp}
                        boltzCpGpuSettings={ctrl.boltzCpGpuSettings}
                        bcpOutputFormat={ctrl.bcpOutputFormat}
                        setBcpOutputFormat={ctrl.setBcpOutputFormat}
                        bcpSeed={ctrl.bcpSeed}
                        setBcpSeed={ctrl.setBcpSeed}
                        bcpWriteFullPae={ctrl.bcpWriteFullPae}
                        setBcpWriteFullPae={ctrl.setBcpWriteFullPae}
                        boltzNumSamples={ctrl.boltzNumSamples}
                        setBoltzNumSamples={ctrl.setBoltzNumSamples}
                        boltzMaxParallelSamples={ctrl.boltzMaxParallelSamples}
                        setBoltzMaxParallelSamples={ctrl.setBoltzMaxParallelSamples}
                        boltzGpuCount={ctrl.boltzGpuCount}
                        setBoltzGpuCount={ctrl.setBoltzGpuCount}
                        boltzMethod={ctrl.boltzMethod}
                        setBoltzMethod={ctrl.setBoltzMethod}
                        conditioningMethods={ctrl.conditioningMethods}
                    />
                )}

                {showEsmFold2Params && (
                    <Esmfold2SettingsPanel
                        structureDocumentationTopics={ctrl.structureDocumentationTopics}
                        esmfold2Settings={ctrl.esmfold2Settings}
                        setEsmfold2Settings={ctrl.setEsmfold2Settings}
                    />
                )}

                {showProtenixParams && (
                    <ProtenixSettingsPanel
                        structureDocumentationTopics={showBoltzParams ? ['protenix'] : ctrl.structureDocumentationTopics}
                        protenixModelWeights={ctrl.protenixModelWeights}
                        setProtenixModelWeights={ctrl.setProtenixModelWeights}
                        protenixUseMsa={ctrl.protenixUseMsa}
                        setProtenixUseMsa={ctrl.setProtenixUseMsa}
                        protenixTargetGeometryMode={ctrl.protenixTargetGeometryMode}
                        setProtenixTargetGeometryMode={ctrl.setProtenixTargetGeometryMode}
                        protenixSeeds={ctrl.protenixSeeds}
                        setProtenixSeeds={ctrl.setProtenixSeeds}
                        protenixNSample={ctrl.protenixNSample}
                        setProtenixNSample={ctrl.setProtenixNSample}
                        protenixNStep={ctrl.protenixNStep}
                        setProtenixNStep={ctrl.setProtenixNStep}
                        protenixNCycle={ctrl.protenixNCycle}
                        setProtenixNCycle={ctrl.setProtenixNCycle}
                        protenixGpuCount={ctrl.protenixGpuCount}
                        setProtenixGpuCount={ctrl.setProtenixGpuCount}
                    />
                )}

                {showOpenddeParams && (
                    <OpenDDESettingsPanel
                        structureDocumentationTopics={ctrl.structureDocumentationTopics}
                        openddeSettings={ctrl.openddeSettings}
                        onOpenddeSettingsChange={ctrl.handleOpenddeSettingsChange}
                    />
                )}

                {((showBoltzParams && ctrl.boltzUseMsa) || (showProtenixParams && ctrl.protenixUseMsa) || (showOpenddeParams && ctrl.openddeSettings.opendde_use_msa && ctrl.openddeSettings.opendde_msa_backend !== 'none') || (showEsmFold2Params && ctrl.esmfold2Settings.use_msa)) && (
                    <MsaOptionsPanel
                        showMsaOptions={ctrl.showMsaOptions}
                        setShowMsaOptions={ctrl.setShowMsaOptions}
                        msaCacheSummary={ctrl.msaCacheSummary}
                        msaCacheLoading={ctrl.msaCacheLoading}
                        msaCacheError={ctrl.msaCacheError}
                        msaCacheReady={ctrl.msaCacheReady}
                        msaProvider={ctrl.msaProvider}
                        onSelectMsaProvider={(next) => {
                            ctrl.setMsaProvider(next);
                            ctrl.setMsaBackend(next);
                            if (next !== 'local') {
                                ctrl.setOpenddeSettings((prev) => (prev.opendde_msa_backend === 'none' ? prev : { ...prev, opendde_msa_backend: next as OpenDDEMsaBackend }));
                            }
                        }}
                        colabfoldMsa={ctrl.colabfoldMsa}
                        setColabfoldMsa={ctrl.setColabfoldMsa}
                        neurosnapMsa={ctrl.neurosnapMsa}
                        setNeurosnapMsa={ctrl.setNeurosnapMsa}
                        colabfoldEndpointConfigurable={ctrl.colabfoldEndpointConfigurable}
                        colabfoldApiHost={ctrl.colabfoldApiHost}
                        setColabfoldApiHost={ctrl.setColabfoldApiHost}
                        colabfoldBatchSize={ctrl.colabfoldBatchSize}
                        setColabfoldBatchSize={ctrl.setColabfoldBatchSize}
                        colabfoldApiMinInterval={ctrl.colabfoldApiMinInterval}
                        setColabfoldApiMinInterval={ctrl.setColabfoldApiMinInterval}
                        colabfoldApiPollInterval={ctrl.colabfoldApiPollInterval}
                        setColabfoldApiPollInterval={ctrl.setColabfoldApiPollInterval}
                        msaCacheOnly={ctrl.msaCacheOnly}
                        setMsaCacheOnly={ctrl.setMsaCacheOnly}
                        msaForceRefresh={ctrl.msaForceRefresh}
                        setMsaForceRefresh={ctrl.setMsaForceRefresh}
                        msaAllowEmptyFallback={ctrl.msaAllowEmptyFallback}
                        setMsaAllowEmptyFallback={ctrl.setMsaAllowEmptyFallback}
                        msaPrefetchFirst={ctrl.msaPrefetchFirst}
                        setMsaPrefetchFirst={ctrl.setMsaPrefetchFirst}
                        hasBatchEntries={ctrl.hasBatchEntries}
                        msaPrefetch={ctrl.msaPrefetch}
                    />
                )}

                <ChemistryAndSubmitSection ctrl={ctrl} />
            </div>

            {ctrl.targetModal.showInputModal && (
                <UnifiedInputModal
                    inputModalTab={ctrl.targetModal.inputModalTab}
                    setInputModalTab={ctrl.targetModal.setInputModalTab}
                    onClose={ctrl.targetModal.closeInputModal}
                    sequenceToSave={ctrl.targetModal.sequenceToSave}
                    onSelectLibrarySequence={ctrl.targetModal.handleLibrarySequenceSelect}
                    importError={ctrl.targetModal.importError}
                    parsedChains={ctrl.targetModal.parsedChains}
                    closePdbModalState={ctrl.targetModal.closePdbModalState}
                    modalParsedStructure={ctrl.targetModal.modalParsedStructure}
                    modalSelectedModel={ctrl.targetModal.modalSelectedModel}
                    setModalSelectedModel={ctrl.targetModal.setModalSelectedModel}
                    modalPreview={ctrl.targetModal.modalPreview}
                    modalPreviewSelections={ctrl.targetModal.modalPreviewSelections}
                    selectedChainIndices={ctrl.targetModal.selectedChainIndices}
                    toggleChainSelection={ctrl.targetModal.toggleChainSelection}
                    onMultiChainImport={ctrl.targetModal.handleMultiChainImport}
                    onPdbSelect={ctrl.targetModal.handlePdbSelect}
                    targetSource={ctrl.targetModal.targetSource}
                />
            )}
        </div>
    );
}

export default StructurePredictionTemplate;
