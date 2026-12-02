import { type ReadAndSignalWorkbenchProps } from './types';
import { useWorkbenchState } from './useWorkbenchState';
import { ReadLocusSection } from './ReadLocusSection';
import { SignalViewSection } from './SignalViewSection';
import { TechnicalDetailsSection } from './TechnicalDetailsSection';

export function ReadAndSignalWorkbench(props: ReadAndSignalWorkbenchProps) {
    const {
        datasetId,
        runId,
        observedGeneration,
        alignmentSession,
        referenceRevisionId,
        viewerSession,
        onViewerSessionChange,
    } = props;
    const state = useWorkbenchState(props);

    return (
        <aside
            data-signal-workbench-panel
            className="absolute right-0 top-0 bottom-0 z-20 w-full lg:w-[560px] min-w-0 border-l border-[var(--border-primary)] bg-[var(--bg-secondary)]/98 shadow-2xl flex flex-col"
        >
            <header className="border-b border-[var(--border-primary)] px-3 py-2 space-y-2">
                <div className="flex items-center justify-between gap-2">
                    <h2 className="text-sm font-semibold text-[var(--text-primary)]">Read and signal</h2>
                    <button type="button" onClick={() => void state.persistSession()} disabled={state.busy || !viewerSession} className="rounded border border-[var(--border-primary)] px-2 py-1 text-[11px] disabled:opacity-40">
                        Save session
                    </button>
                </div>
                {state.error && <div role="alert" className="rounded border border-[color-mix(in_srgb,var(--error)_40%,transparent)] bg-[color-mix(in_srgb,var(--error)_10%,transparent)] px-2 py-1 text-[11px] text-[var(--error)]">{state.error}</div>}
            </header>

            <div data-signal-workbench-scroll onWheel={(event) => event.stopPropagation()} className="flex-1 min-h-0 overflow-y-scroll overscroll-contain [scrollbar-gutter:stable] p-3 space-y-3">
                <ReadLocusSection
                    busy={state.busy}
                    alignmentSession={alignmentSession}
                    readFilterPreset={state.readFilterPreset}
                    onReadFilterPresetChange={state.setReadFilterPreset}
                    readSearch={state.readSearch}
                    onReadSearchChange={state.setReadSearch}
                    contig={state.contig}
                    onContigChange={state.setContig}
                    start={state.start}
                    onStartChange={state.setStart}
                    end={state.end}
                    onEndChange={state.setEnd}
                    readId={state.readId}
                    onReadIdChange={state.setReadId}
                    selectedRead={state.selectedRead}
                    onSelectRead={(read) => { state.setReadId(read.read_id); state.setSelectedRead(read); }}
                    eligibleReads={state.eligibleReads}
                    filteredEligibleReads={state.filteredEligibleReads}
                    onLoadLocusReads={() => void state.loadLocusReads()}
                    onMoveRead={state.moveRead}
                    onLocateRead={state.locateRead}
                    onOpenMappedLocus={state.openMappedLocus}
                    onInspectExactRead={() => void state.inspectExactRead()}
                />

                <SignalViewSection
                    datasetId={datasetId}
                    runId={runId}
                    observedGeneration={observedGeneration}
                    referenceRevisionId={referenceRevisionId}
                    viewerSession={viewerSession}
                    onViewerSessionChange={onViewerSessionChange}
                    identityKey={state.identityKey}
                    activeRawRepresentationId={state.activeRawRepresentationId}
                    capabilities={state.capabilities}
                    compatibleProfile={state.compatibleProfile}
                    profileBaseShiftValue={state.profileBaseShiftValue}
                    referenceMapping={state.referenceMapping}
                    persistedReferenceMappingJobId={state.persistedReferenceMappingJobId}
                    mappingArtifact={state.mappingArtifact}
                    squiggleStep={state.squiggleStep}
                    mode={state.mode}
                    onModeChange={state.setMode}
                    renderParams={state.renderParams}
                    setRenderParams={state.setRenderParams}
                    advancedOpen={state.advancedOpen}
                    onToggleAdvanced={() => state.setAdvancedOpen((value) => !value)}
                    readId={state.readId}
                    contig={state.contig}
                    start={state.start}
                    end={state.end}
                    busy={state.busy}
                    viewJob={state.viewJob}
                    artifactUrl={state.artifactUrl}
                    onStartSquiggleStep={state.startSquiggleStep}
                    onRender={() => void state.render()}
                    onCancelView={(job) => void state.cancelViewForIdentity(job)}
                />

                <TechnicalDetailsSection
                    datasetId={datasetId}
                    runId={runId}
                    observedGeneration={observedGeneration}
                    alignmentSession={alignmentSession}
                    referenceRevisionId={referenceRevisionId}
                    viewerSession={viewerSession}
                    capabilities={state.capabilities}
                    activeRawRepresentationId={state.activeRawRepresentationId}
                    externalMoveBamCandidates={state.externalMoveBamCandidates}
                    externalMoveBamCandidateId={state.externalMoveBamCandidateId}
                    onExternalMoveBamCandidateIdChange={state.setExternalMoveBamCandidateId}
                    externalMoveBamMoleculeType={state.externalMoveBamMoleculeType}
                    onExternalMoveBamMoleculeTypeChange={state.setExternalMoveBamMoleculeType}
                    externalMoveBamAvailability={state.externalMoveBamAvailability}
                    moveSources={state.moveSources}
                    displayedActiveExternalMoveSource={state.displayedActiveExternalMoveSource}
                    externalMoveSourceHistory={state.externalMoveSourceHistory}
                    retryableJobMoveSources={state.retryableJobMoveSources}
                    compatibleSource={state.compatibleSource}
                    compatibleProfile={state.compatibleProfile}
                    calibration={state.calibration}
                    readMapping={state.readMapping}
                    referenceMapping={state.referenceMapping}
                    mappingForMode={state.mappingForMode}
                    viewJob={state.viewJob}
                    preparationMode={state.preparationMode}
                    onPreparationModeChange={state.setPreparationMode}
                    profileBaseShiftValue={state.profileBaseShiftValue}
                    onProfileBaseShiftValueChange={state.setProfileBaseShiftValue}
                    busy={state.busy}
                    onRegisterExternalMoveBam={() => void state.registerExternalMoveBam()}
                    onCreateFreshMoveSourceAttempt={(id) => void state.createFreshExternalMoveSourceAttempt(id)}
                    onPrepareMapping={(nextMode) => void state.prepareMapping(nextMode)}
                    onCancelMapping={(mapping, target) => void state.cancelMappingForIdentity(mapping, target)}
                    onCancelCalibration={(job) => void state.cancelCalibrationForIdentity(job)}
                />
            </div>
        </aside>
    );
}
