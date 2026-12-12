import { ExecutionPlanApproval } from '../../../components/ExecutionPlanApproval';
import { ExecutionPolicyControl } from '../../../components/ExecutionPolicyControl';
import { ExecutionTargetPicker } from '../../../components/ExecutionTargetPicker';
import { NanoporeWorkflowChooser } from '../../../components/ngs/NanoporeWorkflowChooser';
import { AnalysisSettingsSection } from './AnalysisSettingsSection';
import { BasecallingSection } from './BasecallingSection';
import { Epi2meWave1ParamsSection } from './Epi2meWave1ParamsSection';
import { Epi2meWave23ParamsSection } from './Epi2meWave23ParamsSection';
import { HistoricalReferencePanel } from './HistoricalReferencePanel';
import { JobInputSection } from './JobInputSection';
import { PathPickerModal } from './PathPickerModal';
import { PooledReferenceAssignmentPanel } from './PooledReferenceAssignmentPanel';
import { ReferenceSection } from './ReferenceSection';
import { ReviewSubmitBar } from './ReviewSubmitBar';
import { type NanoporeTemplateProps } from './types';
import { useNanoporeTemplateState } from './useNanoporeTemplateState';

function NanoporeIcon() {
    return (
        <svg className="w-8 h-8" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
            <rect x="4" y="3" width="16" height="18" rx="2" />
            <path d="M8 7h8M8 11h8" strokeDasharray="2 2" />
            <circle cx="12" cy="16" r="2" />
            <path d="M4 7h-2M4 11h-2M22 7h-2M22 11h-2" strokeWidth="1" />
        </svg>
    );
}

export function NanoporeTemplate({ onBack, initialValues }: NanoporeTemplateProps) {
    const state = useNanoporeTemplateState(initialValues);
    const { refs, submission } = state;

    return (
        <div className="nanopore-template mx-auto w-full max-w-[1480px] space-y-6 rounded-2xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-4 text-[var(--text-primary)] shadow-[var(--shadow-card)] lg:p-6">
            {submission.review && submission.review.key === submission.requestKey && (
                <ExecutionPlanApproval preview={submission.review.prepared.preview} finish={submission.review.finish} />
            )}

            {/* Header */}
            <div className="flex items-center justify-between">
                <div className="flex items-center gap-3">
                    <button
                        onClick={onBack}
                        aria-label="Back to NGS runs"
                        className="p-2 hover:bg-[var(--bg-tertiary)] rounded-lg transition-colors text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                    >
                        <svg className="w-5 h-5" viewBox="0 0 20 20" fill="currentColor">
                            <path fillRule="evenodd" d="M17 10a.75.75 0 01-.75.75H5.612l4.158 3.96a.75.75 0 11-1.04 1.08l-5.5-5.25a.75.75 0 010-1.08l5.5-5.25a.75.75 0 111.04 1.08L5.612 9.25H16.25A.75.75 0 0117 10z" clipRule="evenodd" />
                        </svg>
                    </button>
                    <div className="text-[var(--text-action)]">
                        <NanoporeIcon />
                    </div>
                    <div>
                        <h2 className="text-2xl font-bold text-[var(--text-primary)]">Data analysis</h2>
                    </div>
                </div>
            </div>

            {initialValues?.workflowUnrecognized === true && !state.workflowNoticeDismissed && (
                <div role="status" className="rounded-lg border border-[color-mix(in_srgb,var(--warning)_45%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] p-3 text-sm text-[var(--text-primary)]">
                    This saved job used workflow <code>{String(initialValues.ontWorkflowId || 'unknown')}</code>, which this version does not recognize. The form below shows the closest available workflow; check the selection before submitting.
                </div>
            )}

            <NanoporeWorkflowChooser
                selectedWorkflow={state.selectedWorkflow}
                onSelect={(workflow) => { state.setWorkflowNoticeDismissed(true); state.selectWorkflow(workflow); }}
            />

            <details className="rounded-xl border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3" open={state.executionTargetId ? true : undefined}>
                <summary className="cursor-pointer text-sm font-medium">Compute location · {state.executionTargetId ? 'Remote worker selected' : 'Local'}</summary>
                <div className="mt-3">
                    <ExecutionTargetPicker value={state.executionTargetId} onChange={state.setExecutionTargetId} />
                    {state.inputSource === 'pod5' && (
                        <div>
                            <label className="text-xs text-[var(--text-secondary)] mb-1 block" htmlFor="dorado-device">Basecalling device</label>
                            <select
                                id="dorado-device"
                                aria-label="Basecalling device"
                                value={state.effectiveDoradoDevice}
                                onChange={(e) => state.setDoradoDevice(e.target.value)}
                                className="w-48 bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-3 py-1.5 text-[var(--text-primary)] text-sm"
                            >
                                {state.doradoDeviceOptions.map((option) => (
                                    <option key={option.value} value={option.value}>{option.label}</option>
                                ))}
                            </select>
                            <p className="mt-1 text-xs text-[var(--text-secondary)]">
                                {state.executionTargetId
                                    ? 'Device applies to the selected worker, not this controller. CUDA is assigned by its scheduler; availability is reported at execution.'
                                    : state.basecallDevicesQuery.data && !state.basecallDevicesQuery.data.cuda_available
                                        ? 'No CUDA device was observed on the controller. The selected device remains explicit; native execution reports availability.'
                                        : 'CPU works anywhere but is much slower than a CUDA GPU.'}
                            </p>
                        </div>
                    )}
                    {state.executionTargetId && <ExecutionPolicyControl initialPolicy={state.initialReturnPolicy} onChange={state.setReturnPolicy} />}
                </div>
            </details>

            {state.selectedWorkflow === 'pooledAssignment' ? (
                <PooledReferenceAssignmentPanel
                    executionTargetId={state.executionTargetId}
                    executionPolicy={state.initialReturnPolicy}
                    fastqPath={state.fastqPath}
                    sequences={refs.molbioSequences}
                    onFastqBrowse={() => state.openPathPicker({ field: 'fastqPath', title: 'Select FASTQ File', mode: 'file', filter: 'fastq' })}
                />
            ) : (
                <>
                    <div className="grid grid-cols-1 xl:grid-cols-2 gap-4 items-start">
                        <JobInputSection
                            jobName={state.jobName}
                            onJobNameChange={state.setJobName}
                            executionTargetId={state.executionTargetId}
                            inputSource={state.inputSource}
                            effectiveDoradoDevice={state.effectiveDoradoDevice}
                            pinnedGpus={state.pinnedGpus}
                            onPinnedGpusChange={state.setPinnedGpus}
                            gpuOptions={state.gpuOptions}
                            inputOptions={state.inputOptions}
                            selectedInputKey={state.selectedInputKey}
                            rawSignalOrigin={state.rawSignalOrigin}
                            onSelectInputOption={(key) => {
                                if (key === 'blow5') { state.setRawSignalOrigin(true); state.setInputSource('pod5'); state.setPod5Dir(''); }
                                else { if (state.rawSignalOrigin) state.setPod5Dir(''); state.setRawSignalOrigin(false); state.setInputSource(key); }
                            }}
                            exactDomainExperimentId={state.exactDomainExperimentId}
                            pod5Dir={state.pod5Dir}
                            onPod5DirChange={state.setPod5Dir}
                            pod5Uploading={state.pod5Uploading}
                            onPod5UploadingChange={state.setPod5Uploading}
                            bamPath={state.bamPath}
                            onBamPathChange={state.setBamPath}
                            fastqPath={state.fastqPath}
                            onFastqPathChange={state.setFastqPath}
                            onOpenPathPicker={state.openPathPicker}
                        />

                        <ReferenceSection
                            selectedWorkflow={state.selectedWorkflow}
                            requiresReference={refs.requiresReference}
                            assembleOnly={refs.assembleOnly}
                            showOptionalReference={refs.showOptionalReference}
                            onShowOptionalReferenceChange={refs.setShowOptionalReference}
                            onToggleAssembleOnly={() => {
                                if (refs.assembleOnly) { refs.setNoExpectedReference(false); return; }
                                refs.setSelectedMolbioSequenceId(''); refs.setSelectedMolbioRevisionId('');
                                refs.setSelectedManagedReferenceRevisionId(''); refs.setApprovedComparisonPanelId('');
                                refs.setNoExpectedReference(true);
                            }}
                            onClearReferenceToBasecallingOnly={() => {
                                refs.setSelectedMolbioSequenceId(''); refs.setSelectedMolbioRevisionId('');
                                refs.setSelectedManagedReferenceRevisionId(''); refs.setApprovedComparisonPanelId('');
                                refs.setShowOptionalReference(false);
                            }}
                            exactDomainExperimentId={state.exactDomainExperimentId}
                            molbioSequences={refs.molbioSequences}
                            molbioSequencesLoading={refs.molbioSequencesQuery.isLoading}
                            molbioSequenceSearch={refs.molbioSequenceSearch}
                            onMolbioSequenceSearchChange={refs.setMolbioSequenceSearch}
                            molbioSequencesHasMore={Boolean(refs.molbioSequencesQuery.hasNextPage)}
                            molbioSequencesFetchingMore={refs.molbioSequencesQuery.isFetchingNextPage}
                            onLoadMoreMolbioSequences={() => void refs.molbioSequencesQuery.fetchNextPage()}
                            includeAllLibrarySequences={refs.includeAllLibrarySequences}
                            onIncludeAllLibrarySequencesChange={refs.setIncludeAllLibrarySequences}
                            exactStateRevisionLoading={refs.exactStateRevisionQuery.isLoading}
                            selectedMolbioSequenceId={refs.selectedMolbioSequenceId}
                            onSelectMolbioSequenceId={(sequenceId) => {
                                refs.setSelectedMolbioSequenceId(sequenceId);
                                refs.setSelectedMolbioRevisionId('');
                                refs.setApprovedComparisonPanelId('');
                            }}
                            molbioRevisions={refs.molbioRevisions}
                            molbioRevisionsLoading={refs.molbioRevisionsQuery.isLoading}
                            molbioRevisionsError={refs.molbioRevisionsQuery.isError}
                            selectedMolbioRevisionId={refs.selectedMolbioRevisionId}
                            onSelectMolbioRevisionId={refs.setSelectedMolbioRevisionId}
                            selectedManagedReferenceRevisionId={refs.selectedManagedReferenceRevisionId}
                            selectedMolbioSequence={refs.selectedMolbioSequence}
                            selectedMolbioRevision={refs.selectedMolbioRevision}
                            projectSequenceSummariesError={refs.projectSequenceSummaries.isError}
                            onRetryProjectSequenceSummaries={() => void refs.projectSequenceSummaries.refetch()}
                            comparisonPanelSelectable={state.comparisonPanelSelectable}
                            approvedComparisonPanelId={refs.approvedComparisonPanelId}
                            onSelectApprovedComparisonPanelId={refs.setApprovedComparisonPanelId}
                            approvedComparisonPanels={refs.approvedComparisonPanels}
                            approvedComparisonAbsenceLabel={refs.approvedPanelResponse?.absence_label}
                            onReferencesAdded={(records, nextStateId) => {
                                if (nextStateId) state.experimentContext.setStateRevisionId(nextStateId);
                                if (records.length === 1 && (nextStateId || !state.exactDomainExperimentId) && records[0].revision_id) {
                                    refs.setSelectedMolbioSequenceId(records[0].sequence_id);
                                    refs.setSelectedMolbioRevisionId(records[0].revision_id);
                                    refs.setApprovedComparisonPanelId('');
                                }
                            }}
                        />

                        {Boolean(initialValues?.ngsReferenceRevisionId) && (
                            <HistoricalReferencePanel
                                workspaceId={state.workspaceId}
                                globalExperimentId={state.globalExperimentId}
                                exactDomainExperimentId={state.exactDomainExperimentId}
                                exactStateRevisionId={state.exactStateRevisionId}
                                canMutateDomain={state.availability.canMutateDomain}
                                availabilityReason={state.availability.reason}
                                usesMolBioReceiptLane={refs.usesMolBioReceiptLane}
                                selectedMolbioSequenceId={refs.selectedMolbioSequenceId}
                                managedReferenceBlocker={refs.managedReferenceBlocker}
                                selectedManagedReferenceRevisionId={refs.selectedManagedReferenceRevisionId}
                                onSelectManagedReferenceRevisionId={refs.setSelectedManagedReferenceRevisionId}
                                selectedManagedReference={refs.selectedManagedReference}
                                managedReferenceOptions={refs.managedReferenceOptions}
                                exactStateReferenceRevisionIds={refs.exactStateReferenceRevisionIds}
                                pagedReferenceCount={refs.pagedReferenceOptions.length}
                                totalManagedReferences={refs.managedReferencesQuery.data ? refs.managedReferencesQuery.data.pages[0].total : null}
                                hasNextPage={refs.managedReferencesQuery.hasNextPage}
                                isFetchingNextPage={refs.managedReferencesQuery.isFetchingNextPage}
                                isError={refs.managedReferencesQuery.isError}
                                onFetchNextPage={() => void refs.managedReferencesQuery.fetchNextPage()}
                                onRetry={() => void (refs.managedReferencesQuery.hasNextPage ? refs.managedReferencesQuery.fetchNextPage() : refs.managedReferencesQuery.refetch())}
                            />
                        )}

                        {(state.inputSource !== 'fastq' || state.cloneValidationControlsActive) && (
                            <BasecallingSection
                                selectedWorkflow={state.selectedWorkflow}
                                inputSource={state.inputSource}
                                cloneValidationControlsActive={state.cloneValidationControlsActive}
                                doradoMolecule={state.doradoMolecule}
                                doradoMode={state.doradoMode}
                                onDoradoModeChange={(value) => { state.setDoradoMode(value); if (value === 'duplex') state.setTrimAdapters(true); }}
                                doradoModel={state.doradoModel}
                                onDoradoModelChange={state.setDoradoModel}
                                duplexPairs={state.duplexPairs}
                                onDuplexPairsChange={state.setDuplexPairs}
                                barcodeKit={state.barcodeKit}
                                onBarcodeKitChange={(value) => {
                                    state.setBarcodeKit(value);
                                    if (value) { state.setRunModkit(false); state.setRunAssembly(false); }
                                    else state.setSampleSheet('');
                                }}
                                nativeBarcodeKit={state.nativeBarcodeKit}
                                barcodeBothEnds={state.barcodeBothEnds}
                                onBarcodeBothEndsChange={state.setBarcodeBothEnds}
                                sampleSheet={state.sampleSheet}
                                onSampleSheetChange={state.setSampleSheet}
                                onSampleSheetBlockerChange={state.setSampleSheetBlocker}
                                selectedModifications={state.selectedModifications}
                                onSelectedModificationsChange={state.setSelectedModifications}
                                modifiedBases={state.modifiedBases}
                                canRunModkit={state.canRunModkit}
                                runModkit={state.runModkit}
                                onRunModkitChange={state.setRunModkit}
                                modkitFilterThreshold={state.modkitFilterThreshold}
                                onModkitFilterThresholdChange={state.setModkitFilterThreshold}
                                wfCloneBasecallerModel={state.wfCloneBasecallerModel}
                                declaredCloneModel={state.declaredCloneModel}
                                onWfCloneBasecallerModelChange={state.setWfCloneBasecallerModel}
                                pinnedBasecallerModel={state.pinnedBasecallerModel}
                                minQscore={state.minQscore}
                                onMinQscoreChange={state.setMinQscore}
                                bamMinMapq={state.bamMinMapq}
                                onBamMinMapqChange={state.setBamMinMapq}
                            />
                        )}

                        <AnalysisSettingsSection
                            selectedWorkflow={state.selectedWorkflow}
                            inputSource={state.inputSource}
                            doradoMolecule={state.doradoMolecule}
                            doradoMode={state.doradoMode}
                            allowMultiplePod5Runs={state.allowMultiplePod5Runs}
                            onAllowMultiplePod5RunsChange={state.setAllowMultiplePod5Runs}
                            trimAdapters={state.trimAdapters}
                            onTrimAdaptersChange={state.setTrimAdapters}
                            estimatePolyA={state.estimatePolyA}
                            onEstimatePolyAChange={state.setEstimatePolyA}
                            polyAContext={state.polyAContext}
                            onPolyAContextChange={state.setPolyAContext}
                            polyAFrontFlank={state.polyAFrontFlank}
                            onPolyAFrontFlankChange={state.setPolyAFrontFlank}
                            polyARearFlank={state.polyARearFlank}
                            onPolyARearFlankChange={state.setPolyARearFlank}
                            bamForceRealign={state.bamForceRealign}
                            onBamForceRealignChange={state.setBamForceRealign}
                            runAssembly={state.runAssembly}
                            onRunAssemblyChange={state.setRunAssembly}
                            usesExpectedPlasmidSize={state.usesExpectedPlasmidSize}
                            samtoolsConsensusConfig={state.samtoolsConsensusConfig}
                            onSamtoolsConsensusConfigChange={state.setSamtoolsConsensusConfig}
                            fastqQcSettingAvailable={state.fastqQcSettingAvailable}
                            runFastqQc={state.runFastqQc}
                            onRunFastqQcChange={state.setRunFastqQc}
                            autoExpectedPlasmidSize={state.autoExpectedPlasmidSize}
                            onAutoExpectedPlasmidSizeChange={state.setAutoExpectedPlasmidSize}
                            expectedReferenceLength={refs.expectedReferenceLength}
                            expectedPlasmidSize={state.expectedPlasmidSize}
                            onExpectedPlasmidSizeChange={state.setExpectedPlasmidSize}
                            minFastqReadLength={state.minFastqReadLength}
                            onMinFastqReadLengthChange={state.setMinFastqReadLength}
                            fastqMinimap2Preset={state.fastqMinimap2Preset}
                            onFastqMinimap2PresetChange={state.setFastqMinimap2Preset}
                            fastqMinimap2AllowSecondary={state.fastqMinimap2AllowSecondary}
                            onFastqMinimap2AllowSecondaryChange={state.setFastqMinimap2AllowSecondary}
                            advancedProps={{
                                selectedWorkflow: state.selectedWorkflow,
                                inputSource: state.inputSource,
                                doradoMode: state.doradoMode,
                                barcodeKit: state.barcodeKit,
                                cloneValidationControlsActive: state.cloneValidationControlsActive,
                                runFastqQc: state.runFastqQc,
                                showAdvanced: state.showAdvanced,
                                onToggleShowAdvanced: () => state.setShowAdvanced(!state.showAdvanced),
                                batchSizeDraft: state.batchSizeDraft,
                                onBatchSizeDraftChange: state.setBatchSizeDraft,
                                validBatchSize: state.validBatchSize,
                                emitSummary: state.emitSummary,
                                onEmitSummaryChange: state.setEmitSummary,
                                emitMoves: state.emitMoves,
                                onEmitMovesChange: state.setEmitMoves,
                                igvTrackWindowBp: state.igvTrackWindowBp,
                                onIgvTrackWindowBpChange: state.setIgvTrackWindowBp,
                                igvReportMaxSites: state.igvReportMaxSites,
                                onIgvReportMaxSitesChange: state.setIgvReportMaxSites,
                                igvReportFlankingBp: state.igvReportFlankingBp,
                                onIgvReportFlankingBpChange: state.setIgvReportFlankingBp,
                                enableRotatingReferenceFrames: state.enableRotatingReferenceFrames,
                                onEnableRotatingReferenceFramesChange: state.setEnableRotatingReferenceFrames,
                                rotationScanStepBp: state.rotationScanStepBp,
                                onRotationScanStepBpChange: state.setRotationScanStepBp,
                                singleRefSplitMinMapq: state.singleRefSplitMinMapq,
                                onSingleRefSplitMinMapqChange: state.setSingleRefSplitMinMapq,
                                singleRefSplitMinSegmentBp: state.singleRefSplitMinSegmentBp,
                                onSingleRefSplitMinSegmentBpChange: state.setSingleRefSplitMinSegmentBp,
                                singleRefSplitMaxQueryGapBp: state.singleRefSplitMaxQueryGapBp,
                                onSingleRefSplitMaxQueryGapBpChange: state.setSingleRefSplitMaxQueryGapBp,
                                assemblyTool: state.assemblyTool,
                                onAssemblyToolChange: state.setAssemblyTool,
                                assemblyApproxSize: state.assemblyApproxSize,
                                onAssemblyApproxSizeChange: state.setAssemblyApproxSize,
                                assemblyCoverage: state.assemblyCoverage,
                                onAssemblyCoverageChange: state.setAssemblyCoverage,
                                assemblyMinQuality: state.assemblyMinQuality,
                                onAssemblyMinQualityChange: state.setAssemblyMinQuality,
                                assemblyTrimLength: state.assemblyTrimLength,
                                onAssemblyTrimLengthChange: state.setAssemblyTrimLength,
                                wfCloneSample: state.wfCloneSample,
                                onWfCloneSampleChange: state.setWfCloneSample,
                                cloneFiles: state.cloneFiles,
                                onSetPathFieldValue: state.setPathFieldValue,
                                onOpenPathPicker: state.openPathPicker,
                                wfCloneFlyeQuality: state.wfCloneFlyeQuality,
                                onWfCloneFlyeQualityChange: state.setWfCloneFlyeQuality,
                                wfCloneExpectedCoverage: state.wfCloneExpectedCoverage,
                                onWfCloneExpectedCoverageChange: state.setWfCloneExpectedCoverage,
                                wfCloneExpectedIdentity: state.wfCloneExpectedIdentity,
                                onWfCloneExpectedIdentityChange: state.setWfCloneExpectedIdentity,
                                wfCloneCutsiteMismatch: state.wfCloneCutsiteMismatch,
                                onWfCloneCutsiteMismatchChange: state.setWfCloneCutsiteMismatch,
                                wfClonePrimerMismatch: state.wfClonePrimerMismatch,
                                onWfClonePrimerMismatchChange: state.setWfClonePrimerMismatch,
                                wfCloneNonUniformCoverage: state.wfCloneNonUniformCoverage,
                                onWfCloneNonUniformCoverageChange: state.setWfCloneNonUniformCoverage,
                                wfCloneCanuFast: state.wfCloneCanuFast,
                                onWfCloneCanuFastChange: state.setWfCloneCanuFast,
                                wfCloneLargeConstruct: state.wfCloneLargeConstruct,
                                onWfCloneLargeConstructChange: state.setWfCloneLargeConstruct,
                            }}
                        />
                    </div>

                    <Epi2meWave1ParamsSection
                        selectedWorkflow={state.selectedWorkflow}
                        params={state.epi2meWave1Params}
                        onChange={state.updateEpi2meWave1Param}
                    />

                    <Epi2meWave23ParamsSection
                        selectedWorkflow={state.selectedWorkflow}
                        params={state.epi2meWave23Params}
                        onChange={state.updateEpi2meWave23Param}
                    />

                    <ReviewSubmitBar
                        jobName={state.jobName}
                        inputSource={state.inputSource}
                        reviewWorkflowLabel={state.reviewWorkflowLabel}
                        reviewInputReady={state.reviewInputReady}
                        reviewModeLabel={state.reviewModeLabel}
                        reviewModelLabel={state.reviewModelLabel}
                        reviewGpuLabel={state.reviewGpuLabel}
                        reviewReferenceReady={state.reviewReferenceReady}
                        reviewReferenceLabel={state.reviewReferenceLabel}
                        canSubmit={state.canSubmit}
                        submissionPending={submission.submissionPending}
                        reviewBlocker={state.reviewBlocker}
                        error={state.error}
                        onValidate={submission.handleValidate}
                        onSubmit={submission.handleSubmit}
                    />
                </>
            )}

            {state.pathPicker && (
                <PathPickerModal
                    key={`${state.pathPicker.state.field}:${state.pathPicker.initialPath}`}
                    pathPicker={state.pathPicker.state}
                    initialPath={state.pathPicker.initialPath}
                    onSelect={state.selectPathFromBrowser}
                    onClose={state.closePathPicker}
                />
            )}
        </div>
    );
}
