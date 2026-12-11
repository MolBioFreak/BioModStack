import { lazy, Suspense, useState } from 'react';
import { Link } from 'react-router-dom';
import { useResolvedBmsFeatures } from '../../../runtime/installFeatures';
import { ProjectAttachmentDialog } from '../../project-manager/ProjectAttachmentDialog';
import { useMapSettings } from '../mapSettings';
import { RnaStructureViewer } from '../RnaStructureViewer';
import { SequenceHeader } from '../SequenceHeader';
import { SequenceViewer } from '../SequenceViewer';
import { MobileWorkspaceView } from './MobileWorkspaceView';
import { SequenceLibrary } from './SequenceLibrary';
import { useMolecularDeepLinksAndRestore } from './useMolecularDeepLinksAndRestore';
import { useMolecularQuery } from './useMolecularQuery';
import { useRestrictionAuthority } from './useRestrictionAuthority';
import { useSequenceShelfAndPersistence } from './useSequenceShelfAndPersistence';
import { useWorkspaceEditingAndAnnotations } from './useWorkspaceEditingAndAnnotations';
import { useWorkspaceLayoutAndWorkups } from './useWorkspaceLayoutAndWorkups';
import { useWorkspaceTabs } from './useWorkspaceTabs';
import { ExactRevisionBanner, SequencingResultsBanner, WorkspaceTabs } from './WorkspaceChrome';
import { isEmptyWorkspace } from './workspaceHelpers';
import { NgsWorkupContinuation, SelectionStatusBar, WorkspaceOverlays } from './WorkspaceOverlays';
import { WorkspaceToolPanels } from './WorkspaceToolPanels';

const GoldenGateRetainedWorkspace = lazy(() => import('../panels/golden-gate/GoldenGateWorkflowWorkspace'));
const GCContentTrack = lazy(() => import('../GCContentTrack').then(module => ({ default: module.GCContentTrack })));

export function MolBioToolkitV2() {
    const [toolkitRootEl, setToolkitRootEl] = useState<HTMLDivElement | null>(null);
    const { settings: mapSettings, update: updateMapSettings, reset: resetMapSettings } = useMapSettings();
    const query = useMolecularQuery();
    const tabs = useWorkspaceTabs({
        exactMolecularRevision: query.exactMolecularRevision,
        requestedMolecularSequenceId: query.requestedMolecularSequenceId,
        requestedMolecularRevisionId: query.requestedMolecularRevisionId,
        hasExactMolecularPair: query.hasExactMolecularPair,
        molecularOpenRequestApproved: query.molecularOpenRequestApproved,
        setMolecularQueryForWorkspace: query.setMolecularQueryForWorkspace,
    });
    const { features: bmsFeatures, resolved: bmsFeaturesResolved, known: bmsFeaturesKnown } = useResolvedBmsFeatures();
    const sequencingEnabled = !(bmsFeaturesResolved && bmsFeaturesKnown && !bmsFeatures.ngs_ont);
    const shelf = useSequenceShelfAndPersistence(query, tabs);
    const layout = useWorkspaceLayoutAndWorkups({
        activeWorkspaceId: tabs.activeWorkspaceId,
        activePanel: tabs.activePanel,
        selectedSequenceId: sequencingEnabled ? tabs.selectedSequenceId : null,
        sequenceData: tabs.sequenceData,
        setWorkspaceRestoreNotice: tabs.setWorkspaceRestoreNotice,
    });
    const deepLinks = useMolecularDeepLinksAndRestore(query, tabs, shelf, layout.handleMobileSequenceActivated);
    const restriction = useRestrictionAuthority({
        activeWorkspaceId: tabs.activeWorkspaceId,
        activePanel: tabs.activePanel,
        selectedSequenceId: tabs.selectedSequenceId,
        selectedExactMolecularRevision: tabs.selectedExactMolecularRevision,
        isDirty: tabs.isDirty,
        sequenceData: tabs.sequenceData,
        cutsitesVisible: tabs.visibility.cutsites,
        isMobileMolBio: layout.isMobileMolBio,
        mobileSurface: layout.mobileSurface,
        isToolPanelCollapsed: layout.isToolPanelCollapsed,
    });
    const editing = useWorkspaceEditingAndAnnotations({
        query,
        tabs,
        saveSequence: shelf.saveSequence,
        primerTmSettings: layout.primerTmSettings,
    });

    const ngsWorkupContinuation = sequencingEnabled ? (
        <NgsWorkupContinuation
            workupCount={layout.ngsWorkups.length}
            hasNextPage={Boolean(layout.ngsWorkupQuery.hasNextPage)}
            isError={layout.ngsWorkupQuery.isError}
            isFetching={layout.ngsWorkupQuery.isFetching}
            onFetchNextPage={() => { void layout.ngsWorkupQuery.fetchNextPage(); }}
            onRefetch={() => { void layout.ngsWorkupQuery.refetch(); }}
        />
    ) : null;

    if (layout.isMobileMolBio) {
        return (
            <MobileWorkspaceView
                query={query}
                tabs={tabs}
                shelf={shelf}
                layout={layout}
                deepLinks={deepLinks}
                restriction={restriction}
                editing={editing}
                mapSettings={mapSettings}
                ngsWorkupContinuation={ngsWorkupContinuation}
            />
        );
    }

    return (
        <>
            {query.goldenGateLinkedOperation && (
                <section>
                    <button onClick={() => query.setShowLinkedGoldenGate(!query.showLinkedGoldenGate)}>
                        Open retained Golden Gate operation
                    </button>
                    {query.showLinkedGoldenGate && (
                        <Suspense fallback={<p>Loading retained Golden Gate workup…</p>}>
                            <GoldenGateRetainedWorkspace
                                sequenceData={tabs.sequenceData}
                                options={null}
                                operationId={query.goldenGateLinkedOperation}
                                onLoadProduct={shelf.handleLoadAssemblyProduct}
                            />
                        </Suspense>
                    )}
                </section>
            )}
            {(query.deepLinkOperationId || query.deepLinkReceiptId) && (
                <aside className="border-b border-slate-700 bg-slate-950 px-4 py-2 text-xs text-slate-200" aria-label="Exact MolBio source context">
                    {query.deepLinkOperationId && (
                        <span className="mr-3">
                            Operation <code>{query.deepLinkOperationId}</code>{' '}
                            <strong>{query.deepLinkOperationState ?? 'loading'}</strong>
                        </span>
                    )}
                    {query.deepLinkReceiptId && (
                        <span>
                            Receipt <code>{query.deepLinkReceiptId}</code>{' '}
                            <strong>
                                {query.deepLinkReceiptId === query.deepLinkRevisionId || query.deepLinkReceiptId === query.deepLinkOperationId
                                    ? 'loaded'
                                    : 'unavailable'}
                            </strong>
                        </span>
                    )}
                </aside>
            )}

            <div
                ref={setToolkitRootEl}
                tabIndex={-1}
                className={`molbio-toolkit w-full flex bg-slate-900 text-slate-100 overflow-hidden ${layout.isViewerFullscreen ? 'fixed inset-0 z-[70] h-full' : 'relative flex-1 min-h-0'}`}
                data-molbio-viewer-fullscreen={layout.isViewerFullscreen ? 'true' : 'false'}
                data-molbio-viewer-desktop={!layout.isMobileMolBio ? 'true' : 'false'}
            >
                {layout.viewerLayout.showLibraryPanel && (
                    <div className={layout.viewerLayout.overlayPanels ? 'absolute inset-y-0 left-0 z-30 flex max-w-full flex-col bg-slate-800 shadow-xl [&>.sequence-library]:min-h-0 [&>.sequence-library]:flex-1' : 'contents'}>
                        {layout.viewerLayout.overlayPanels && (
                            <button type="button" className="shrink-0 px-3 py-2 text-left text-sm text-blue-300" onClick={layout.toggleLibraryPanel}>
                                Close Shelf
                            </button>
                        )}
                        <SequenceLibrary
                            sequences={shelf.sequences}
                            demos={shelf.demoPlasmids}
                            demoLoading={shelf.demoLoading}
                            onDemoIntent={shelf.requestDemos}
                            onAlign={deepLinks.handleAlignSequences}
                            alignmentBusy={deepLinks.alignmentBusy}
                            alignmentError={deepLinks.alignmentError}
                            selectedId={tabs.selectedSequenceId}
                            onSelect={(sequence) => {
                                if (sequence.revision_id && sequence.is_head_editable === false) {
                                    tabs.requestWorkspaceTransition('open an immutable revision', () => {
                                        query.approveMolecularOpenRequest({ kind: 'exact', sequenceId: sequence.id, revisionId: sequence.revision_id! });
                                        query.updateQueryParams({ molbio_sequence_id: sequence.id, molbio_revision_id: sequence.revision_id });
                                    }, { dirty: tabs.isDirty, workspaceId: tabs.activeWorkspaceId, discard: tabs.discardActiveWorkspace });
                                    return;
                                }
                                shelf.guardedLoadSequence(sequence.id);
                            }}
                            onRefresh={shelf.loadLibrary}
                            onDeleted={shelf.handleDeleteFromShelf}
                            onLoadDemo={shelf.guardedLoadDemo}
                            loading={shelf.libraryLoading}
                            width={layout.viewerLayout.leftPanelWidth}
                            projectScoped={Boolean(query.activeShelfProjectId)}
                            showAllConstructs={query.showAllConstructs}
                            onToggleAllConstructs={() => shelf.handleShelfSourceChange(query.showAllConstructs ? (query.urlProjectId ? `project:${query.urlProjectId}` : 'unassigned') : 'unassigned')}
                            shelfSourceValue={query.shelfSourceValue}
                            activeProjectId={query.activeShelfProjectId}
                            projectOptions={query.shelfProjectOptions}
                            onShelfSourceChange={shelf.handleShelfSourceChange}
                        />
                        {layout.viewerLayout.showLibraryResizeHandle && (
                            <button
                                type="button"
                                data-molbio-panel-resize-handle="left"
                                aria-label="Resize construct shelf"
                                title="Resize construct shelf"
                                onPointerDown={layout.startPanelResize('left')}
                                className="touch-none w-4 md:w-1.5 flex-shrink-0 cursor-col-resize bg-slate-950/80 transition-colors hover:bg-blue-500/60"
                            />
                        )}
                    </div>
                )}

                <div data-molbio-workspace className="relative flex-1 flex flex-col min-w-0 min-h-0 overflow-y-auto [&>*]:shrink-0">
                    {!layout.isViewerFullscreen && (deepLinks.projectExportHref || deepLinks.projectAttachmentError) && (
                        <div className="flex flex-wrap items-center justify-end gap-2 border-b border-slate-700 px-3 py-2">
                            {deepLinks.projectExportHref && (
                                <span role="status" className="text-xs text-emerald-300">
                                    Exported. <Link to={deepLinks.projectExportHref} className="underline">Open destination Project</Link>
                                </span>
                            )}
                            {deepLinks.projectAttachmentError && <span role="alert" className="text-xs text-red-300">{deepLinks.projectAttachmentError}</span>}
                        </div>
                    )}
                    <ProjectAttachmentDialog
                        open={deepLinks.projectAttachmentSource !== null}
                        source={deepLinks.projectAttachmentSource ?? undefined}
                        initialProjectId={(query.activeShelfProjectId ?? query.workspaceId) ?? undefined}
                        destination={query.globalExperimentId && query.domainExperimentId ? { globalExperimentId: query.globalExperimentId, domainExperimentId: query.domainExperimentId, stateRevisionId: query.stateRevisionId } : undefined}
                        onClose={() => deepLinks.setProjectAttachmentSource(null)}
                        onAttached={(_receiptId, revisionId, destination) => {
                            deepLinks.setProjectAttachmentSource(null);
                            if (destination) {
                                deepLinks.setProjectExportHref(`/projects/${destination.projectId}?${new URLSearchParams({ selected: `domain_experiment:${destination.domainExperimentId}`, ...(revisionId ? { state_revision_id: revisionId } : {}) })}`);
                            }
                            if (revisionId && destination?.projectId === query.workspaceId && destination.domainExperimentId === query.domainExperimentId) {
                                query.updateQueryParams({ state_revision_id: revisionId });
                            }
                            void shelf.loadLibrary();
                        }}
                    />
                    {!layout.isViewerFullscreen && (
                        <SequenceHeader
                            sequenceData={tabs.sequenceData}
                            onSave={tabs.isExactMolecularAuthority ? undefined : shelf.saveSequence}
                            onFocusViewer={tabs.sequenceData.circular ? layout.toggleViewerFullscreen : undefined}
                            onExportToProject={() => void deepLinks.openProjectExport()}
                            projectExportDisabled={!(tabs.selectedExactMolecularRevision || tabs.selectedSequenceId) || tabs.isDirty}
                            onExportBranch={deepLinks.exportBranch}
                            branchExportDisabled={!(tabs.selectedExactMolecularRevision || tabs.selectedSequenceId) || tabs.isDirty}
                            onUndo={tabs.isExactMolecularAuthority ? undefined : tabs.undo}
                            onRedo={tabs.isExactMolecularAuthority ? undefined : tabs.redo}
                            onAutoAnnotate={tabs.isExactMolecularAuthority ? undefined : editing.handleAutoAnnotate}
                            canUndo={!tabs.isExactMolecularAuthority && tabs.canUndo}
                            canRedo={!tabs.isExactMolecularAuthority && tabs.canRedo}
                            isDirty={!tabs.isExactMolecularAuthority && tabs.isDirty}
                            loading={shelf.loading}
                            isAnnotating={editing.isAnnotating}
                            viewMode={tabs.viewMode}
                            onViewModeChange={tabs.setViewMode}
                            activeDisplayStrand={tabs.activeDisplayStrand}
                            sourceDisplayStrand={tabs.sourceDisplayStrand}
                            onDisplayStrandChange={tabs.handleDisplayStrandChange}
                            showGCTrack={layout.showGCTrack}
                            onGCTrackToggle={() => layout.setShowGCTrack(prev => !prev)}
                            onOpenLibrary={tabs.isExactMolecularAuthority ? undefined : () => query.setShowInputModal(true)}
                            isLibraryPanelCollapsed={layout.isLibraryPanelCollapsed}
                            isToolPanelCollapsed={layout.isToolPanelCollapsed}
                            onToggleLibraryPanel={layout.toggleLibraryPanel}
                            onToggleToolPanel={layout.toggleToolPanel}
                            historyJournal={tabs.historyJournal}
                        />
                    )}

                    {tabs.workspaceRestoreNotice && !layout.isViewerFullscreen && (
                        <div role="status" className="mx-3 mt-2 flex items-center justify-between gap-3 rounded border border-amber-700 bg-amber-950/40 px-3 py-2 text-xs text-amber-200">
                            <span>{tabs.workspaceRestoreNotice}</span>
                            <button type="button" onClick={() => tabs.setWorkspaceRestoreNotice(null)} className="text-amber-100 hover:text-white">Dismiss</button>
                        </div>
                    )}

                    {!layout.isViewerFullscreen && (query.hasIncompleteMolecularPair || query.exactMolecularLoading || query.exactMolecularError || tabs.selectedExactMolecularRevision) && (
                        <ExactRevisionBanner
                            hasIncompleteMolecularPair={query.hasIncompleteMolecularPair}
                            exactMolecularLoading={query.exactMolecularLoading}
                            exactMolecularError={query.exactMolecularError}
                            selectedExactMolecularRevision={tabs.selectedExactMolecularRevision}
                            onOpenLatestEditable={shelf.openCurrentEditableProjection}
                        />
                    )}

                    {sequencingEnabled && !layout.isViewerFullscreen && tabs.selectedSequenceId && (
                        <SequencingResultsBanner
                            selectedSequenceId={tabs.selectedSequenceId}
                            selectedExactMolecularRevision={tabs.selectedExactMolecularRevision}
                            ngsWorkups={layout.ngsWorkups}
                            ngsWorkupStatus={layout.ngsWorkupStatus}
                            hasNextPage={Boolean(layout.ngsWorkupQuery.hasNextPage)}
                            locationSearch={query.location.search}
                            ngsHandoffHref={query.contextHref('/ngs', {
                                molbio_sequence_id: tabs.selectedSequenceId,
                                molbio_revision_id: tabs.selectedExactMolecularRevision?.revision_id ?? null,
                            })}
                            continuation={ngsWorkupContinuation}
                        />
                    )}

                    {!layout.isViewerFullscreen && tabs.workspaceTabs.some((tab) => !isEmptyWorkspace(tab)) && (
                        <WorkspaceTabs
                            tabs={tabs.workspaceTabs.filter((tab) => !isEmptyWorkspace(tab))}
                            activeId={tabs.activeWorkspaceId}
                            onActivate={shelf.activateWorkspace}
                            onClose={shelf.closeWorkspace}
                        />
                    )}

                    <div className="relative flex-1 flex flex-col">
                        {tabs.sequenceData.circular && layout.isViewerFullscreen && (
                            <div style={{ left: 'calc(env(safe-area-inset-left) + 0.75rem)', top: 'calc(env(safe-area-inset-top) + 0.75rem)' }} className="pointer-events-none absolute z-20 flex items-center gap-2">
                                <button type="button" data-molbio-focus-exit="true" onClick={() => layout.setIsViewerFullscreen(false)} className="pointer-events-auto min-h-12 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-4 text-sm font-semibold text-[var(--text-primary)] shadow-[var(--shadow-card)] hover:bg-[var(--bg-tertiary)]" title="Exit focused plasmid view">
                                    Exit Focus
                                </button>
                            </div>
                        )}
                        {tabs.sequenceData.sequence ? (
                            <>
                                {!layout.isViewerFullscreen && layout.showGCTrack && (
                                    <Suspense fallback={<div role="status">Loading GC track…</div>}>
                                        <GCContentTrack
                                            onRestrictionAnalysisRequested={restriction.requestDiagnosticRestrictionAnalysis}
                                            sequence={tabs.sequenceData.sequence}
                                            sequenceType={tabs.sequenceData.sequenceType === 'rna' ? 'rna' : 'dna'}
                                            reverseCoordinates={tabs.sourceDisplayStrand !== tabs.activeDisplayStrand}
                                            circular={tabs.sequenceData.circular}
                                            selectedEnzymes={restriction.selectedEnzymes}
                                            restrictionOccurrences={restriction.restrictionAnalysis?.analysis.occurrences ?? []}
                                            selection={tabs.selection}
                                            onSelectionChange={editing.handleSelection}
                                            onClearSelection={() => tabs.setSelection(null)}
                                            windowSize={Math.max(20, Math.min(100, Math.floor(tabs.sequenceData.sequence.length / 50)))}
                                            height={108}
                                        />
                                    </Suspense>
                                )}
                                {tabs.showRnaStructureViewer ? (
                                    <div data-molbio-sequence-canvas className="flex-1 overflow-hidden grid grid-rows-[minmax(220px,42%)_minmax(280px,58%)]" style={{ flex: '1 0 32rem', minHeight: '32rem' }}>
                                        <div className="min-h-0 overflow-hidden">
                                            <SequenceViewer
                                                sequenceData={tabs.viewerSequenceData}
                                                visibility={tabs.visibility}
                                                selectedEnzymes={restriction.selectedEnzymes}
                                                restrictionAnalysis={restriction.restrictionAnalysis}
                                                groupSameSiteLabels={restriction.groupSameSiteLabels}
                                                selection={tabs.selection}
                                                onSelection={editing.handleSelection}
                                                onContextMenu={tabs.isExactMolecularAuthority ? undefined : editing.handleViewerContextMenu}
                                                highlightedRegions={tabs.highlightedRegions}
                                                viewMode={tabs.viewMode}
                                                colorPalette={tabs.colorPalette}
                                                visibleFrames={tabs.visibleFrames}
                                                activeDisplayStrand={tabs.activeDisplayStrand}
                                                mapSettings={mapSettings}
                                            />
                                        </div>
                                        {tabs.rnaStructureResult && (
                                            <div className="min-h-0 overflow-hidden border-t border-slate-700">
                                                <RnaStructureViewer result={tabs.rnaStructureResult} displayMode={tabs.rnaDisplayMode} evidenceTrack={tabs.selectedRnaEvidenceTrack} />
                                            </div>
                                        )}
                                    </div>
                                ) : (
                                    <div data-molbio-sequence-canvas className="overflow-hidden" style={layout.isViewerFullscreen ? { flex: '1 1 0%', minHeight: 0 } : { flex: '1 0 24rem', minHeight: '24rem' }}>
                                        <SequenceViewer
                                            sequenceData={tabs.viewerSequenceData}
                                            visibility={tabs.visibility}
                                            selectedEnzymes={restriction.selectedEnzymes}
                                            restrictionAnalysis={restriction.restrictionAnalysis}
                                            groupSameSiteLabels={restriction.groupSameSiteLabels}
                                            selection={tabs.selection}
                                            onSelection={editing.handleSelection}
                                            onContextMenu={tabs.isExactMolecularAuthority ? undefined : editing.handleViewerContextMenu}
                                            highlightedRegions={tabs.highlightedRegions}
                                            viewMode={tabs.viewMode}
                                            colorPalette={tabs.colorPalette}
                                            visibleFrames={tabs.visibleFrames}
                                            activeDisplayStrand={tabs.activeDisplayStrand}
                                            mapSettings={mapSettings}
                                        />
                                    </div>
                                )}
                            </>
                        ) : (
                            <div className="flex items-center justify-center h-full text-slate-500">
                                <div className="text-center">
                                    <svg className="w-16 h-16 mx-auto mb-4 opacity-50" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
                                    </svg>
                                    <p className="text-lg">Select a sequence from the library</p>
                                    <p className="text-sm mt-1">or expand "Demo Plasmids" to try one</p>
                                </div>
                            </div>
                        )}
                    </div>

                    {!layout.isViewerFullscreen && tabs.selection && (
                        <SelectionStatusBar
                            selection={tabs.selection}
                            selectionLength={editing.selectionLength}
                            hasRangeSelection={editing.hasRangeSelection}
                            selectionCoordinateLabel={editing.selectionCoordinateLabel}
                            sequenceType={tabs.sequenceData.sequenceType}
                            isExactMolecularAuthority={tabs.isExactMolecularAuthority}
                            onOpenPanel={tabs.setActivePanel}
                            onClearSelection={() => tabs.setSelection(null)}
                        />
                    )}
                </div>

                {layout.viewerLayout.showToolPanel && (
                    <WorkspaceToolPanels
                        query={query}
                        tabs={tabs}
                        shelf={shelf}
                        layout={layout}
                        restriction={restriction}
                        editing={editing}
                        mapSettings={mapSettings}
                        onMapSettingsChange={updateMapSettings}
                        onMapSettingsReset={resetMapSettings}
                    />
                )}
            </div>

            <WorkspaceOverlays query={query} tabs={tabs} shelf={shelf} editing={editing} toolkitRootEl={toolkitRootEl} />
        </>
    );
}
