import { lazy, Suspense, useCallback, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useResolvedBmsFeatures } from '../../../runtime/installFeatures';
import { ProjectAttachmentDialog } from '../../project-manager/ProjectAttachmentDialog';
import { FragmentChooser } from '../FragmentChooser';
import { useMapSettings } from '../mapSettings';
import { AlignmentPanel, AssemblyPanel, DigestPanel, PCRPanel, PrimerPanel, RnaStructurePanel } from '../panels';
import { MutagenesisPanel } from '../panels/MutagenesisPanel';
import {
    exportRnaDotBracket,
    exportRnaStructureSvg,
    RnaPredictedStemsCard,
    RnaThermodynamicKpiStrip,
} from '../panels/RnaStructurePanel';
import { RnaStructureViewer } from '../RnaStructureViewer';
import { SequenceHeader } from '../SequenceHeader';
import { SequenceViewer } from '../SequenceViewer';
import { CanvasBioLinterBar } from '../studio/CanvasBioLinterBar';
import { CanvasSelectionHud } from '../studio/CanvasSelectionHud';
import { PopOutStudioModal, type PopOutStudioTab } from '../studio/PopOutStudioModal';
import { StudioSessionProvider, useStudioSession } from '../studio/StudioSessionContext';
import type { ActivePanel, SavedAlignmentDetail } from '../types';
import { MobileWorkspaceView } from './MobileWorkspaceView';
import { SequenceLibrary } from './SequenceLibrary';
import { useMolecularDeepLinksAndRestore } from './useMolecularDeepLinksAndRestore';
import { useMolecularQuery } from './useMolecularQuery';
import { useRestrictionAuthority } from './useRestrictionAuthority';
import { useSequenceShelfAndPersistence } from './useSequenceShelfAndPersistence';
import { useWorkspaceEditingAndAnnotations } from './useWorkspaceEditingAndAnnotations';
import { useWorkspaceLayoutAndWorkups } from './useWorkspaceLayoutAndWorkups';
import { useWorkspaceTabs } from './useWorkspaceTabs';
import {
    ExactRevisionBanner,
    SequencingResultsBanner,
    StaleEditConflictBanner,
    WorkspaceNoticeBanner,
    WorkspaceTabs,
} from './WorkspaceChrome';
import { isEmptyWorkspace } from './workspaceHelpers';
import { NgsWorkupContinuation, WorkspaceOverlays } from './WorkspaceOverlays';
import { WorkspaceToolPanels } from './WorkspaceToolPanels';

const GoldenGateRetainedWorkspace = lazy(() => import('../panels/golden-gate/GoldenGateWorkflowWorkspace'));
const GCContentTrack = lazy(() => import('../GCContentTrack').then(module => ({ default: module.GCContentTrack })));

interface OptionalSavedAlignmentExtensions {
    savedAlignmentRecord?: SavedAlignmentDetail | null;
    clearSavedAlignmentRecord?: () => void;
}

function MolBioWorkspaceInner() {
    const [toolkitRootEl, setToolkitRootEl] = useState<HTMLDivElement | null>(null);
    const rnaStudioViewerRef = useRef<HTMLDivElement | null>(null);
    const studioSession = useStudioSession();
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
    const studioDigestOpen = !layout.isMobileMolBio && tabs.activePanel === 'digest';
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
        studioDigestOpen,
    });
    const editing = useWorkspaceEditingAndAnnotations({
        query,
        tabs,
        saveSequence: shelf.saveSequence,
        primerTmSettings: layout.primerTmSettings,
        onNotice: shelf.setWorkspaceNotice,
    });

    const queryExt = query as typeof query & OptionalSavedAlignmentExtensions;
    const deepLinksExt = deepLinks as typeof deepLinks & OptionalSavedAlignmentExtensions;
    const savedAlignmentRecord = deepLinksExt.savedAlignmentRecord ?? queryExt.savedAlignmentRecord ?? null;
    const clearSavedAlignmentRecord = deepLinksExt.clearSavedAlignmentRecord ?? queryExt.clearSavedAlignmentRecord;

    const currentSequenceRevisionId = tabs.selectedExactMolecularRevision?.revision_id
        ?? ('currentRevisionId' in tabs.sequenceData
            ? (tabs.sequenceData as { currentRevisionId?: string | null }).currentRevisionId ?? null
            : null);

    const ngsHandoffHref = query.contextHref('/ngs', {
        molbio_sequence_id: tabs.selectedSequenceId,
        molbio_revision_id: currentSequenceRevisionId,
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

    const tabDraft = studioSession.getDraft(tabs.activeWorkspaceId);
    const closeStudio = useCallback(() => {
        tabs.setActivePanel('view');
    }, [tabs]);

    const openPrimerStudio = useCallback(() => {
        const preferred = tabDraft.primerSubTab;
        if (tabs.isExactMolecularAuthority) {
            tabs.setActivePanel('pcr');
            return;
        }
        tabs.setActivePanel(preferred ?? 'primers');
    }, [tabDraft.primerSubTab, tabs]);

    const handleSdmDraftChange = useCallback(
        (sdmDraft: Parameters<typeof studioSession.updateDraft>[1]['sdmDraft']) => {
            studioSession.updateDraft(tabs.activeWorkspaceId, { sdmDraft });
        },
        [studioSession.updateDraft, tabs.activeWorkspaceId],
    );
    const handleAlignDraftChange = useCallback(
        (alignDraft: Parameters<typeof studioSession.updateDraft>[1]['alignDraft']) => {
            studioSession.updateDraft(tabs.activeWorkspaceId, { alignDraft });
        },
        [studioSession.updateDraft, tabs.activeWorkspaceId],
    );
    const handleDigestExcludedChange = useCallback(
        (digestExcludedKeys: string[]) => {
            studioSession.updateDraft(tabs.activeWorkspaceId, { digestExcludedKeys });
        },
        [studioSession.updateDraft, tabs.activeWorkspaceId],
    );
    const activeTabRnaResult = (tabDraft.rnaResult as typeof tabs.rnaStructureResult | undefined) ?? tabs.rnaStructureResult;
    const handleRnaResultChange = useCallback(
        (result: typeof tabs.rnaStructureResult) => {
            tabs.setRnaStructureResult(result);
            studioSession.updateDraft(tabs.activeWorkspaceId, { rnaResult: result });
        },
        [studioSession.updateDraft, tabs.activeWorkspaceId, tabs.setRnaStructureResult],
    );

    const handleSelectPrimerStudioTab = useCallback((tabId: string) => {
        if (tabId === 'primers' || tabId === 'pcr' || tabId === 'sdm') {
            studioSession.updateDraft(tabs.activeWorkspaceId, { primerSubTab: tabId });
            tabs.setActivePanel(tabId);
        }
    }, [studioSession, tabs]);

    const handleExportRnaDotBracket = useCallback(() => {
        if (!activeTabRnaResult) return;
        exportRnaDotBracket(activeTabRnaResult, tabs.rnaDisplayMode, tabs.sequenceData.name);
    }, [activeTabRnaResult, tabs.rnaDisplayMode, tabs.sequenceData.name]);

    const handleExportRnaSvg = useCallback(() => {
        if (!activeTabRnaResult) return;
        exportRnaStructureSvg(rnaStudioViewerRef.current, tabs.sequenceData.name);
    }, [activeTabRnaResult, tabs.sequenceData.name]);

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

    const activePanel = tabs.activePanel;
    const isCloningStudioOpen = activePanel === 'assembly';
    const isDigestStudioOpen = activePanel === 'digest';
    const isPrimerStudioOpen = activePanel === 'primers' || activePanel === 'pcr' || activePanel === 'sdm';
    const isRnaStudioOpen = activePanel === 'rna' && !tabs.isExactMolecularAuthority;
    const isAlignStudioOpen = activePanel === 'align';

    const primerStudioTabs: PopOutStudioTab[] = [
        {
            id: 'primers',
            label: 'Primers',
            disabled: tabs.isExactMolecularAuthority,
            badge: (tabs.sequenceData.primers ?? []).length || undefined,
            title: tabs.isExactMolecularAuthority ? 'Exact immutable molecular revisions are read-only.' : undefined,
        },
        {
            id: 'pcr',
            label: 'PCR',
        },
        {
            id: 'sdm',
            label: 'Mutagenesis (SDM)',
            disabled: tabs.isExactMolecularAuthority || tabs.sequenceData.sequenceType !== 'dna',
            badge: tabDraft.sdmDraft?.edits.length || undefined,
            title: tabs.isExactMolecularAuthority
                ? 'Exact immutable molecular revisions are read-only.'
                : tabs.sequenceData.sequenceType !== 'dna'
                    ? 'Site-directed mutagenesis requires a DNA construct.'
                    : undefined,
        },
    ];

    const openPanelOrStudio = (panel: ActivePanel) => {
        if (panel === 'primers' || panel === 'pcr' || panel === 'sdm') {
            studioSession.updateDraft(tabs.activeWorkspaceId, { primerSubTab: panel });
        }
        tabs.setActivePanel(panel);
    };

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

                    {/* Desktop Pop-Out Studio Launcher Bar */}
                    {!layout.isViewerFullscreen && tabs.sequenceData.sequence && (
                        <div
                            data-molbio-studio-bar="true"
                            className="flex flex-wrap items-center gap-1.5 border-b border-slate-700/80 bg-slate-900/90 px-3 py-1.5 text-xs"
                        >
                            <span className="mr-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                                Studios
                            </span>
                            <button
                                type="button"
                                data-studio-launcher="cloning"
                                aria-pressed={isCloningStudioOpen}
                                onClick={() => tabs.setActivePanel('assembly')}
                                className={`rounded-md border px-2.5 py-1 font-medium transition-colors ${
                                    isCloningStudioOpen
                                        ? 'border-indigo-400 bg-indigo-600 text-white'
                                        : 'border-slate-700 bg-slate-800/80 text-slate-200 hover:border-indigo-500/60 hover:bg-slate-800'
                                }`}
                            >
                                Cloning
                            </button>
                            {tabs.sequenceData.sequenceType === 'dna' && (
                                <button
                                    type="button"
                                    data-studio-launcher="digest"
                                    aria-pressed={isDigestStudioOpen}
                                    onClick={() => tabs.setActivePanel('digest')}
                                    className={`rounded-md border px-2.5 py-1 font-medium transition-colors ${
                                        isDigestStudioOpen
                                            ? 'border-cyan-400 bg-cyan-600 text-white'
                                            : 'border-slate-700 bg-slate-800/80 text-slate-200 hover:border-cyan-500/60 hover:bg-slate-800'
                                    }`}
                                >
                                    Digest &amp; Gel
                                </button>
                            )}
                            <button
                                type="button"
                                data-studio-launcher="primers"
                                aria-pressed={isPrimerStudioOpen}
                                onClick={openPrimerStudio}
                                className={`rounded-md border px-2.5 py-1 font-medium transition-colors ${
                                    isPrimerStudioOpen
                                        ? 'border-emerald-400 bg-emerald-600 text-white'
                                        : 'border-slate-700 bg-slate-800/80 text-slate-200 hover:border-emerald-500/60 hover:bg-slate-800'
                                }`}
                            >
                                Primers / PCR / SDM
                            </button>
                            {tabs.sequenceData.sequenceType === 'rna' && !tabs.isExactMolecularAuthority && (
                                <button
                                    type="button"
                                    data-studio-launcher="rna"
                                    aria-pressed={isRnaStudioOpen}
                                    onClick={() => tabs.setActivePanel('rna')}
                                    className={`rounded-md border px-2.5 py-1 font-medium transition-colors ${
                                        isRnaStudioOpen
                                            ? 'border-violet-400 bg-violet-600 text-white'
                                            : 'border-slate-700 bg-slate-800/80 text-slate-200 hover:border-violet-500/60 hover:bg-slate-800'
                                    }`}
                                >
                                    RNA
                                </button>
                            )}
                            <button
                                type="button"
                                data-studio-launcher="align"
                                aria-pressed={isAlignStudioOpen}
                                onClick={() => tabs.setActivePanel('align')}
                                className={`rounded-md border px-2.5 py-1 font-medium transition-colors ${
                                    isAlignStudioOpen
                                        ? 'border-sky-400 bg-sky-600 text-white'
                                        : 'border-slate-700 bg-slate-800/80 text-slate-200 hover:border-sky-500/60 hover:bg-slate-800'
                                }`}
                            >
                                Align
                            </button>
                        </div>
                    )}

                    {/* Advisory Type IIS bio-linter bar */}
                    {!layout.isViewerFullscreen && tabs.sequenceData.sequence && (
                        <CanvasBioLinterBar
                            sequence={tabs.sequenceData.sequence}
                            sequenceType={tabs.sequenceData.sequenceType}
                            circular={tabs.sequenceData.circular}
                            onOpenCloningStudio={() => tabs.setActivePanel('assembly')}
                        />
                    )}

                    {shelf.workspaceNotice && !layout.isViewerFullscreen && (
                        <WorkspaceNoticeBanner
                            notice={shelf.workspaceNotice}
                            onDismiss={shelf.dismissWorkspaceNotice}
                        />
                    )}

                    {shelf.staleConflict && !layout.isViewerFullscreen && (
                        <StaleEditConflictBanner
                            conflict={shelf.staleConflict}
                            busy={shelf.loading}
                            onSaveCopy={shelf.resolveStaleConflictSaveCopy}
                            onReloadLatest={shelf.resolveStaleConflictReloadLatest}
                            onOverwrite={shelf.resolveStaleConflictOverwrite}
                            onDismiss={shelf.dismissStaleConflict}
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
                            ngsHandoffHref={ngsHandoffHref}
                            continuation={ngsWorkupContinuation}
                            isDirty={tabs.isDirty}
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
                                    <p className="text-sm mt-1">or expand &quot;Demo Plasmids&quot; to try one</p>
                                </div>
                            </div>
                        )}
                    </div>

                    {!layout.isViewerFullscreen && tabs.selection && (
                        <CanvasSelectionHud
                            sequenceData={tabs.sequenceData}
                            selection={tabs.selection}
                            selectionLength={editing.selectionLength}
                            hasRangeSelection={editing.hasRangeSelection}
                            selectionCoordinateLabel={editing.selectionCoordinateLabel}
                            readOnly={tabs.isExactMolecularAuthority}
                            onOpenPanel={openPanelOrStudio}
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

            {/* 1. Cloning Pop-Out Studio */}
            <PopOutStudioModal
                open={isCloningStudioOpen}
                studioId="cloning"
                title="Cloning Studio"
                subtitle={tabs.sequenceData.name || 'Assembly, Gibson & Golden Gate'}
                onClose={closeStudio}
                portalTarget={toolkitRootEl}
                footer={(
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                        <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-700 bg-slate-900/80 px-2.5 py-1 text-[11px] font-medium text-slate-300">
                            Immutable revision provenance · advisory QC only
                        </span>
                        <div className="flex items-center gap-2">
                            <button
                                type="button"
                                onClick={closeStudio}
                                className="rounded-lg border border-slate-600 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-100 transition-colors hover:bg-slate-700"
                            >
                                Close Studio
                            </button>
                        </div>
                    </div>
                )}
            >
                <div className="space-y-4">
                    <AssemblyPanel
                        transferredFragments={editing.digestAssemblyFragments}
                        sequenceData={tabs.sequenceData}
                        selection={tabs.selection}
                        selectedSequenceId={tabs.selectedSequenceId}
                        onLoadProduct={shelf.handleLoadAssemblyProduct}
                        onLoadSavedWorkup={shelf.guardedLoadSequence}
                    />
                    <div className="rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                        <FragmentChooser onPick={(item) => { void editing.onAddChooserFragment(item); }} />
                    </div>
                </div>
            </PopOutStudioModal>

            {/* 2. Digest & Virtual Gel Pop-Out Studio */}
            <PopOutStudioModal
                open={isDigestStudioOpen}
                studioId="digest"
                title="Digest & Virtual Gel Studio"
                subtitle={tabs.sequenceData.name || 'Restriction Analysis'}
                onClose={closeStudio}
                portalTarget={toolkitRootEl}
                footer={(
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                        <div className="flex flex-wrap items-center gap-2">
                            <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-700 bg-slate-900/80 px-2.5 py-1 font-mono text-[11px] font-medium text-slate-300">
                                {restriction.selectedEnzymes.length} {restriction.selectedEnzymes.length === 1 ? 'enzyme' : 'enzymes'} · {restriction.restrictionDigest?.fragments.length ?? 0} {(restriction.restrictionDigest?.fragments.length ?? 0) === 1 ? 'fragment' : 'fragments'}
                            </span>
                        </div>
                        <div className="flex items-center gap-2">
                            <button
                                type="button"
                                disabled={restriction.selectedEnzymes.length === 0 || restriction.restrictionDigestLoading}
                                onClick={() => restriction.runRestrictionDigest(
                                    restriction.selectedEnzymes,
                                    tabDraft.digestExcludedKeys?.length ? tabDraft.digestExcludedKeys : undefined,
                                )}
                                className="rounded-lg bg-cyan-600 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-cyan-500 disabled:cursor-not-allowed disabled:opacity-40"
                            >
                                {restriction.restrictionDigestLoading ? 'Running Digest…' : 'Run Digest'}
                            </button>
                            <button
                                type="button"
                                onClick={closeStudio}
                                className="rounded-lg border border-slate-600 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-100 transition-colors hover:bg-slate-700"
                            >
                                Close
                            </button>
                        </div>
                    </div>
                )}
            >
                <DigestPanel
                    onUseInAssembly={(fragments) => { editing.setDigestAssemblyFragments(fragments); tabs.setActivePanel('assembly'); }}
                    sequenceData={tabs.sequenceData}
                    sequenceId={tabs.selectedSequenceId}
                    selection={tabs.selection}
                    onHighlight={tabs.setHighlightedRegions}
                    selectedEnzymes={restriction.selectedEnzymes}
                    onEnzymesChange={restriction.setSelectedEnzymes}
                    groupSameSiteLabels={restriction.groupSameSiteLabels}
                    onGroupSameSiteLabelsChange={restriction.setGroupSameSiteLabels}
                    onMapVisibilityRequest={editing.ensureCutSitesVisible}
                    catalog={restriction.restrictionCatalog}
                    productEvidence={restriction.restrictionProductEvidence}
                    catalogRecords={restriction.restrictionCatalogRecords}
                    onReadEnzymeDetails={restriction.readRestrictionDetails}
                    analysis={restriction.restrictionAnalysis}
                    authorityLoading={restriction.restrictionAuthorityLoading}
                    authorityError={restriction.restrictionAuthorityError}
                    digestSimulation={restriction.restrictionDigest}
                    digestLoading={restriction.restrictionDigestLoading}
                    digestError={restriction.restrictionDigestError}
                    onDigestSelectionChange={restriction.handleRestrictionDigestSelection}
                    onSimulateDigest={restriction.runRestrictionDigest}
                    onAnalyzeAll={restriction.requestFullRestrictionAnalysis}
                    initialExcluded={tabDraft.digestExcludedKeys}
                    onExcludedChange={handleDigestExcludedChange}
                />
            </PopOutStudioModal>

            {/* 3. Primer / PCR / Mutagenesis Pop-Out Studio */}
            <PopOutStudioModal
                open={isPrimerStudioOpen}
                studioId="primers"
                title="Primer / PCR / Mutagenesis Studio"
                subtitle={tabs.sequenceData.name || 'Oligos, PCR & Site-Directed Mutagenesis'}
                tabs={primerStudioTabs}
                activeTabId={activePanel ?? 'primers'}
                onSelectTab={handleSelectPrimerStudioTab}
                onClose={closeStudio}
                portalTarget={toolkitRootEl}
                footer={(
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                        <div className="flex flex-wrap items-center gap-2">
                            <span className="rounded-full border border-emerald-500/40 bg-emerald-950/40 px-2.5 py-1 text-[11px] font-medium text-emerald-200">
                                {activePanel === 'sdm' ? 'Mutagenesis (SDM)' : activePanel === 'pcr' ? 'PCR' : 'Primers'}
                            </span>
                            <span className="inline-flex items-center rounded-full border border-slate-700 bg-slate-900/80 px-2.5 py-1 text-[11px] font-medium text-slate-300">
                                ViennaRNA Mathews 2004 · advisory only, never blocks
                            </span>
                        </div>
                        <div className="flex items-center gap-2">
                            <button
                                type="button"
                                onClick={closeStudio}
                                className="rounded-lg border border-slate-600 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-100 transition-colors hover:bg-slate-700"
                            >
                                Close Studio
                            </button>
                        </div>
                    </div>
                )}
            >
                {activePanel === 'primers' && !tabs.isExactMolecularAuthority && (
                    <PrimerPanel
                        sequenceData={tabs.sequenceData}
                        selection={tabs.selection}
                        onHighlight={tabs.setHighlightedRegions}
                        onAddPrimer={editing.handleAddPrimer}
                        onAddPrimers={editing.handleAddPrimers}
                        onRemovePrimer={editing.handleRemovePrimer}
                        tmOptions={layout.primerTmOptions}
                        tmSettings={layout.primerTmSettings}
                        onTmSettingsChange={layout.setPrimerTmSettings}
                    />
                )}
                {activePanel === 'pcr' && (
                    <PCRPanel
                        sequenceData={tabs.sequenceData}
                        sequenceId={tabs.isExactMolecularAuthority ? null : tabs.selectedSequenceId}
                        onHighlight={tabs.setHighlightedRegions}
                        tmOptions={layout.primerTmOptions}
                        tmSettings={layout.primerTmSettings}
                        onTmSettingsChange={layout.setPrimerTmSettings}
                    />
                )}
                {activePanel === 'sdm' && !tabs.isExactMolecularAuthority && (
                    <MutagenesisPanel
                        sequenceData={tabs.sequenceData}
                        sequenceId={tabs.selectedSequenceId}
                        parentRevisionId={currentSequenceRevisionId}
                        selection={tabs.selection}
                        readOnly={tabs.isExactMolecularAuthority}
                        tmSettings={layout.primerTmSettings}
                        onHighlight={tabs.setHighlightedRegions}
                        onLoadProduct={shelf.handleLoadAssemblyProduct}
                        initialDraft={tabDraft.sdmDraft ?? null}
                        onDraftChange={handleSdmDraftChange}
                    />
                )}
            </PopOutStudioModal>

            {/* 4. RNA Structure Pop-Out Studio */}
            <PopOutStudioModal
                open={isRnaStudioOpen}
                studioId="rna"
                title="RNA Structure Studio"
                subtitle={tabs.sequenceData.name || 'ViennaRNA Folding & Evidence'}
                onClose={closeStudio}
                portalTarget={toolkitRootEl}
                footer={(
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                        <div className="flex flex-wrap items-center gap-2">
                            <span className="rounded-full border border-violet-500/40 bg-violet-950/40 px-2.5 py-1 font-mono text-[11px] font-medium text-violet-200">
                                {tabs.sequenceData.sequence.length.toLocaleString()} nt
                            </span>
                            <span className="inline-flex items-center rounded-full border border-slate-700 bg-slate-900/80 px-2.5 py-1 text-[11px] font-medium text-slate-300">
                                No silent truncation · exact ViennaRNA
                            </span>
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                            <button
                                type="button"
                                disabled={!activeTabRnaResult}
                                onClick={handleExportRnaDotBracket}
                                className="rounded-lg border border-slate-600 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-100 transition-colors hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-40"
                            >
                                Export Dot-Bracket (.dbn)
                            </button>
                            <button
                                type="button"
                                disabled={!activeTabRnaResult}
                                onClick={handleExportRnaSvg}
                                className="rounded-lg border border-violet-500/50 bg-violet-950/60 px-3 py-1.5 text-xs font-medium text-violet-100 transition-colors hover:bg-violet-900/70 disabled:cursor-not-allowed disabled:opacity-40"
                            >
                                Export SVG Arcs (.svg)
                            </button>
                            <button
                                type="button"
                                onClick={closeStudio}
                                className="rounded-lg border border-slate-600 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-100 transition-colors hover:bg-slate-700"
                            >
                                Close
                            </button>
                        </div>
                    </div>
                )}
            >
                <div className="grid gap-4 @4xl:grid-cols-[minmax(320px,420px)_minmax(0,1fr)]">
                    <RnaStructurePanel
                        sequenceData={tabs.sequenceData}
                        structureResult={activeTabRnaResult}
                        displayMode={tabs.rnaDisplayMode}
                        onDisplayModeChange={tabs.setRnaDisplayMode}
                        onStructureResultChange={handleRnaResultChange}
                        selectedTrackId={tabs.selectedRnaTrackId}
                        onSelectedTrackChange={tabs.setSelectedRnaTrackId}
                        onAnalysisTracksChange={editing.handleAnalysisTracksChange}
                        hideSummaryCards
                    />
                    {activeTabRnaResult ? (
                        <div className="@container min-w-0 space-y-3">
                            <div
                                ref={rnaStudioViewerRef}
                                className="rna-structure-viewer min-h-[380px] overflow-hidden rounded-xl border border-slate-700 bg-slate-950/60"
                            >
                                <RnaStructureViewer
                                    result={activeTabRnaResult}
                                    displayMode={tabs.rnaDisplayMode}
                                    evidenceTrack={tabs.selectedRnaEvidenceTrack}
                                />
                            </div>
                            <RnaThermodynamicKpiStrip result={activeTabRnaResult} />
                            <RnaPredictedStemsCard result={activeTabRnaResult} />
                        </div>
                    ) : (
                        <div className="flex min-h-[320px] items-center justify-center rounded-xl border border-dashed border-slate-700 bg-slate-900/30 p-6 text-center text-xs text-slate-400">
                            <p className="max-w-md leading-relaxed">
                                Run <strong className="text-slate-200">Fold + Partition</strong> or <strong className="text-slate-200">MFE Only</strong> to inspect ViennaRNA base-pair arcs, thermodynamic KPIs, and predicted helical stems.
                            </p>
                        </div>
                    )}
                </div>
            </PopOutStudioModal>

            {/* 5. Alignment Pop-Out Studio */}
            <PopOutStudioModal
                open={isAlignStudioOpen}
                studioId="align"
                title="Alignment Studio"
                subtitle={tabs.sequenceData.name || 'Pairwise & Clone Verification Alignment'}
                onClose={closeStudio}
                portalTarget={toolkitRootEl}
                footer={(
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                        <div className="flex flex-wrap items-center gap-2">
                            <span className="truncate max-w-[260px] font-medium text-slate-200">
                                {tabs.sequenceData.name || 'Untitled construct'}
                            </span>
                            <span className={`inline-flex items-center rounded-full border px-2.5 py-1 text-[11px] font-medium ${
                                savedAlignmentRecord || tabs.isExactMolecularAuthority
                                    ? 'border-amber-500/40 bg-amber-950/40 text-amber-200'
                                    : 'border-emerald-500/40 bg-emerald-950/40 text-emerald-200'
                            }`}>
                                {savedAlignmentRecord
                                    ? 'Read-only saved alignment'
                                    : tabs.isExactMolecularAuthority
                                        ? 'Read-only exact revision'
                                        : 'Editable construct'}
                            </span>
                        </div>
                        <div className="flex items-center gap-2">
                            <button
                                type="button"
                                onClick={closeStudio}
                                className="rounded-lg border border-slate-600 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-100 transition-colors hover:bg-slate-700"
                            >
                                Close Studio
                            </button>
                        </div>
                    </div>
                )}
            >
                <AlignmentPanel
                    sequenceData={tabs.sequenceData}
                    selection={tabs.selection}
                    onHighlight={tabs.setHighlightedRegions}
                    onAddFeatures={editing.handleAddFeatures}
                    comparisonTargets={tabs.alignmentTargets}
                    selectedSequenceId={tabs.selectedSequenceId}
                    selectedExactRevisionId={tabs.selectedExactMolecularRevision?.revision_id ?? null}
                    isDirty={tabs.isDirty}
                    readOnly={tabs.isExactMolecularAuthority}
                    sequencingEnabled={sequencingEnabled}
                    ngsHandoffHref={ngsHandoffHref}
                    savedAlignmentRecord={savedAlignmentRecord}
                    onClearSavedAlignmentRecord={clearSavedAlignmentRecord}
                    initialDraft={tabDraft.alignDraft ?? null}
                    onDraftChange={handleAlignDraftChange}
                />
            </PopOutStudioModal>

            <WorkspaceOverlays query={query} tabs={tabs} shelf={shelf} editing={editing} toolkitRootEl={toolkitRootEl} />
        </>
    );
}

export function MolBioToolkitV2() {
    return (
        <StudioSessionProvider>
            <MolBioWorkspaceInner />
        </StudioSessionProvider>
    );
}
