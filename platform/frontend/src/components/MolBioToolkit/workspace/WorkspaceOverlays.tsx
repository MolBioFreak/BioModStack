import { useEffect, useState } from 'react';
import { AutoAnnotatePanel } from '../AutoAnnotatePanel';
import { isSequenceAnnotation } from '../featureCatalog';
import { MolecularInputModal } from '../MolecularInputModal';
import { SelectionActionDialog } from '../SelectionActionDialog';
import type { ActivePanel, SelectionInfo, SequenceData } from '../types';
import { didFocusLeaveContainer } from '../utils/focusManagement';
import { sequenceUnitLabel } from '../utils/nucleotides';
import type { useMolecularQuery } from './useMolecularQuery';
import type { useSequenceShelfAndPersistence } from './useSequenceShelfAndPersistence';
import type { useWorkspaceEditingAndAnnotations } from './useWorkspaceEditingAndAnnotations';
import type { useWorkspaceTabs } from './useWorkspaceTabs';

export function NgsWorkupContinuation({
    workupCount,
    hasNextPage,
    isError,
    isFetching,
    onFetchNextPage,
    onRefetch,
}: {
    workupCount: number;
    hasNextPage: boolean;
    isError: boolean;
    isFetching: boolean;
    onFetchNextPage: () => void;
    onRefetch: () => void;
}) {
    return (
        <div className="p-2 text-xs text-slate-400">
            {hasNextPage && <p>{workupCount} workups loaded; more candidate history remains.</p>}
            {isError && <p role="alert">Workup history could not be loaded completely.</p>}
            {(hasNextPage || isError) && (
                <button
                    type="button"
                    className="min-h-12 rounded-lg border border-slate-600 px-3 text-sm text-slate-100"
                    disabled={isFetching}
                    onClick={() => {
                        if (hasNextPage) onFetchNextPage();
                        else onRefetch();
                    }}
                >
                    {isFetching ? 'Loading workups…' : isError ? 'Retry workup history' : 'Load more workups'}
                </button>
            )}
        </div>
    );
}

export function SelectionStatusBar({
    selection,
    selectionLength,
    hasRangeSelection,
    selectionCoordinateLabel,
    sequenceType,
    isExactMolecularAuthority,
    onOpenPanel,
    onClearSelection,
}: {
    selection: SelectionInfo;
    selectionLength: number;
    hasRangeSelection: boolean;
    selectionCoordinateLabel: string;
    sequenceType: SequenceData['sequenceType'];
    isExactMolecularAuthority: boolean;
    onOpenPanel: (panel: ActivePanel) => void;
    onClearSelection: () => void;
}) {
    return (
        <div className="border-t border-slate-700 bg-slate-800 px-4 py-2 text-sm text-slate-300 flex-shrink-0">
            <div className="flex items-center justify-between gap-3">
                <div className="min-w-0">
                    {selectionLength === 0
                        ? `Cursor: ${selection.start + 1}`
                        : `Selected: ${selectionCoordinateLabel} (${selectionLength} ${sequenceUnitLabel(sequenceType === 'rna' ? 'rna' : 'dna')})`}
                </div>
                <div className="flex items-center gap-2">
                    {hasRangeSelection && !isExactMolecularAuthority && (
                        <>
                            <button onClick={() => onOpenPanel('primers')} className="rounded-md bg-emerald-600 px-2.5 py-1 text-xs font-medium text-white transition-colors hover:bg-emerald-500" title="Open primer tools for the selected span">Primer</button>
                            <button onClick={() => onOpenPanel('features')} className="rounded-md bg-violet-600 px-2.5 py-1 text-xs font-medium text-white transition-colors hover:bg-violet-500" title="Open feature tools for the selected span">Marker</button>
                            <button onClick={() => onOpenPanel('edit')} className="rounded-md bg-amber-600 px-2.5 py-1 text-xs font-medium text-white transition-colors hover:bg-amber-500" title="Edit the selected span">Edit</button>
                            <button onClick={() => onOpenPanel('align')} className="rounded-md bg-sky-600 px-2.5 py-1 text-xs font-medium text-white transition-colors hover:bg-sky-500" title="Compare the selected span in alignment tools">Align</button>
                            <button onClick={() => onOpenPanel('pcr')} className="rounded-md bg-cyan-600 px-2.5 py-1 text-xs font-medium text-white transition-colors hover:bg-cyan-500" title="Use the selected span in PCR tools">PCR</button>
                            <button onClick={() => onOpenPanel('assembly')} className="rounded-md bg-indigo-600 px-2.5 py-1 text-xs font-medium text-white transition-colors hover:bg-indigo-500" title="Send the selected span into assembly workflows">Assembly</button>
                        </>
                    )}
                    <button onClick={onClearSelection} className="rounded-md border border-slate-600 px-2.5 py-1 text-xs text-slate-300 transition-colors hover:bg-slate-700" title="Clear current selection">Clear</button>
                </div>
            </div>
        </div>
    );
}

interface WorkspaceOverlaysProps {
    query: ReturnType<typeof useMolecularQuery>;
    tabs: ReturnType<typeof useWorkspaceTabs>;
    shelf: ReturnType<typeof useSequenceShelfAndPersistence>;
    editing: ReturnType<typeof useWorkspaceEditingAndAnnotations>;
    toolkitRootEl: HTMLDivElement | null;
}

export function WorkspaceOverlays({ query, tabs, shelf, editing, toolkitRootEl }: WorkspaceOverlaysProps) {
    const { sequenceData, isExactMolecularAuthority } = tabs;
    const { quickAddMenu, selectionAction } = editing;
    const [quickAddMenuEl, setQuickAddMenuEl] = useState<HTMLDivElement | null>(null);

    useEffect(() => {
        if (!quickAddMenu || !quickAddMenuEl) return;
        const frame = window.requestAnimationFrame(() => {
            quickAddMenuEl.querySelector<HTMLButtonElement>('[role="menuitem"]:not(:disabled)')?.focus();
        });
        return () => window.cancelAnimationFrame(frame);
    }, [quickAddMenu, quickAddMenuEl]);

    return (
        <>
            {quickAddMenu && (
                <>
                    <button
                        type="button"
                        aria-label="Close quick add menu"
                        className="fixed inset-0 z-[80] cursor-default bg-transparent"
                        onClick={editing.closeQuickAddMenuAndRestoreFocus}
                    />
                    <div
                        ref={setQuickAddMenuEl}
                        role="menu"
                        aria-label="Selection actions"
                        onKeyDown={editing.handleQuickAddMenuKeyDown}
                        onBlur={(event) => {
                            if (didFocusLeaveContainer(event.currentTarget, event.relatedTarget)) {
                                editing.closeQuickAddMenuAndRestoreFocus();
                            }
                        }}
                        className="fixed z-[85] w-64 overflow-y-auto rounded-xl border border-slate-700 bg-slate-900/95 p-2 shadow-2xl backdrop-blur"
                        style={{
                            left: Math.max(12, Math.min(quickAddMenu.x, window.innerWidth - 280)),
                            top: Math.max(12, Math.min(quickAddMenu.y, window.innerHeight - 280)),
                            maxHeight: Math.max(0, window.innerHeight - Math.max(12, Math.min(quickAddMenu.y, window.innerHeight - 280)) - 12),
                        }}
                    >
                        <div className="border-b border-slate-700 px-2 pb-2">
                            <div className="text-xs font-semibold uppercase tracking-[0.12em] text-slate-400">Quick Add</div>
                            <div className="mt-1 text-sm text-slate-200">
                                {quickAddMenu.snapshot?.coordinateLabel ?? 'No range selected'}
                            </div>
                            <div className="mt-1 text-[11px] text-slate-500">
                                {quickAddMenu.snapshot
                                    ? `${quickAddMenu.snapshot.length} ${sequenceUnitLabel(sequenceData.sequenceType === 'rna' ? 'rna' : 'dna')} selected and locked`
                                    : 'Drag a span in the viewer, then right-click to add primers or features.'}
                            </div>
                        </div>
                        <div className="space-y-1 px-1 py-2">
                            <button type="button" role="menuitem" onClick={() => editing.openSelectionAction('forward_primer')} disabled={!quickAddMenu.snapshot} className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm text-slate-200 transition-colors hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40"><span>Configure Forward Primer…</span></button>
                            <button type="button" role="menuitem" onClick={() => editing.openSelectionAction('reverse_primer')} disabled={!quickAddMenu.snapshot} className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm text-slate-200 transition-colors hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40"><span>Configure Reverse Primer…</span></button>
                            <button type="button" role="menuitem" onClick={() => editing.openSelectionAction('feature')} disabled={!quickAddMenu.snapshot} className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm text-slate-200 transition-colors hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40"><span>Configure Marker / Feature…</span></button>
                        </div>
                        <div className="border-t border-slate-700 px-1 pt-2">
                            <button type="button" role="menuitem" onClick={() => { tabs.setActivePanel('primers'); editing.closeQuickAddMenuAndRestoreFocus(); }} className="w-full rounded-lg px-3 py-2 text-left text-sm text-slate-300 transition-colors hover:bg-slate-800">Open Primer Workspace</button>
                            {!isExactMolecularAuthority && sequenceData.sequenceType === 'dna' && (
                                <button type="button" role="menuitem" onClick={() => { tabs.setActivePanel('sdm'); editing.closeQuickAddMenuAndRestoreFocus(); }} className="w-full rounded-lg px-3 py-2 text-left text-sm text-slate-300 transition-colors hover:bg-slate-800">Open Mutagenesis Studio</button>
                            )}
                            <button type="button" role="menuitem" onClick={() => { tabs.setActivePanel('features'); editing.closeQuickAddMenuAndRestoreFocus(); }} className="w-full rounded-lg px-3 py-2 text-left text-sm text-slate-300 transition-colors hover:bg-slate-800">Open Feature Workspace</button>
                            <button type="button" role="menuitem" onClick={() => { tabs.setActivePanel('assembly'); editing.closeQuickAddMenuAndRestoreFocus(); }} className="w-full rounded-lg px-3 py-2 text-left text-sm text-slate-300 transition-colors hover:bg-slate-800">Open Assembly Workspace</button>
                            <button type="button" role="menuitem" onClick={() => { tabs.setSelection(null); editing.closeQuickAddMenuAndRestoreFocus(); }} className="w-full rounded-lg px-3 py-2 text-left text-sm text-slate-400 transition-colors hover:bg-slate-800">Clear Selection</button>
                        </div>
                    </div>
                </>
            )}

            {!isExactMolecularAuthority && selectionAction && (
                <SelectionActionDialog
                    action={selectionAction.action}
                    snapshot={selectionAction.snapshot}
                    sequenceType={sequenceData.sequenceType}
                    busy={editing.quickAddBusy !== null}
                    error={editing.selectionActionError}
                    returnFocusTarget={editing.quickAddInvokerEl}
                    fallbackFocusTarget={toolkitRootEl}
                    onClose={editing.closeSelectionAction}
                    onConfirmFeature={editing.handleQuickAddFeature}
                    onConfirmPrimer={(input) => { void editing.handleQuickAddPrimer(input); }}
                />
            )}

            <AutoAnnotatePanel
                isOpen={!isExactMolecularAuthority && editing.showAnnotatePanel}
                onClose={() => editing.setShowAnnotatePanel(false)}
                onAnnotate={editing.runAutoAnnotate}
                onClearAnnotations={editing.clearAnnotations}
                onImportAnnotations={editing.importAnnotationsFromFile}
                onRetrieveNcbi={editing.retrieveNcbiAnnotations}
                onRetrieveAddgene={editing.retrieveAddgeneAnnotations}
                annotationSourceStatus={editing.annotationSourceStatus}
                isAnnotating={editing.isAnnotating}
                hasSequence={!!sequenceData.sequence}
                featureCount={sequenceData.features.filter(isSequenceAnnotation).length}
                sequenceLength={sequenceData.sequence.length}
                isCircular={sequenceData.circular}
            />

            {tabs.pendingWorkspaceTransition && (
                <div className="fixed inset-0 z-[90] flex items-center justify-center bg-black/70 p-4" role="dialog" aria-modal="true" aria-label="Unsaved molecular workspace">
                    <div className="w-full max-w-md rounded-xl border border-amber-700 bg-slate-900 p-5 shadow-2xl">
                        <h3 className="text-base font-semibold text-amber-200">Unsaved molecular changes</h3>
                        <p className="mt-2 text-sm text-slate-300">Save or discard changes before you {tabs.pendingWorkspaceTransition.description}.</p>
                        {tabs.workspaceTransitionError && <p role="alert" className="mt-3 text-sm text-red-300">{tabs.workspaceTransitionError}</p>}
                        <div className="mt-5 flex flex-wrap justify-end gap-2">
                            <button type="button" onClick={() => { void shelf.completeWorkspaceTransition('stay'); }} className="rounded border border-slate-600 px-3 py-2 text-sm text-slate-200 hover:bg-slate-800">Stay</button>
                            <button type="button" onClick={() => { void shelf.completeWorkspaceTransition('discard'); }} className="rounded border border-red-700 px-3 py-2 text-sm text-red-200 hover:bg-red-950">Discard and continue</button>
                            <button type="button" onClick={() => { void shelf.completeWorkspaceTransition('save'); }} className="rounded bg-cyan-700 px-3 py-2 text-sm font-medium text-white hover:bg-cyan-600">Save and continue</button>
                        </div>
                    </div>
                </div>
            )}

            <MolecularInputModal
                isOpen={!isExactMolecularAuthority && query.showInputModal}
                onClose={() => query.setShowInputModal(false)}
                onSelectSequence={shelf.guardedLoadSequence}
                onImportFile={shelf.handleImport}
                onCreateSequence={shelf.handlePasteSequence}
                onLoadDemo={shelf.guardedLoadDemo}
                onAddPrimerToCurrentSequence={editing.handleAddPrimer}
                onOpenPrimerAsConstruct={shelf.handleOpenPrimerAsConstruct}
                hasOpenSequence={Boolean(sequenceData.sequence)}
                currentSequenceData={sequenceData.sequence ? sequenceData : null}
                onDemoIntent={shelf.requestDemos}
                demos={shelf.demoPlasmids}
            />
        </>
    );
}
