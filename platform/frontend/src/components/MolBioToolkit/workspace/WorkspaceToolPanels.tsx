import { DUPLEX_EDIT_REASON } from '../../../lib/retainedDigestFragment';
import { FragmentChooser } from '../FragmentChooser';
import { MapSettingsPanel } from '../MapSettingsPanel';
import type { MapSettings } from '../mapSettings';
import { AlignmentPanel, AssemblyPanel, DigestPanel, EditPanel, FeaturePanel, HistoryPanel, PCRPanel, PrimerPanel, RnaStructurePanel, SearchPanel } from '../panels';
import { VisibilityPanel } from '../VisibilityPanel';
import { normalizeFeatureList } from '../utils/sequenceRecord';
import type { useMolecularQuery } from './useMolecularQuery';
import type { useRestrictionAuthority } from './useRestrictionAuthority';
import type { useSequenceShelfAndPersistence } from './useSequenceShelfAndPersistence';
import type { useWorkspaceEditingAndAnnotations } from './useWorkspaceEditingAndAnnotations';
import type { useWorkspaceLayoutAndWorkups } from './useWorkspaceLayoutAndWorkups';
import type { useWorkspaceTabs } from './useWorkspaceTabs';
import { PanelTabs } from './WorkspaceChrome';

interface WorkspaceToolPanelsProps {
    query: ReturnType<typeof useMolecularQuery>;
    tabs: ReturnType<typeof useWorkspaceTabs>;
    shelf: ReturnType<typeof useSequenceShelfAndPersistence>;
    layout: ReturnType<typeof useWorkspaceLayoutAndWorkups>;
    restriction: ReturnType<typeof useRestrictionAuthority>;
    editing: ReturnType<typeof useWorkspaceEditingAndAnnotations>;
    mapSettings: MapSettings;
    onMapSettingsChange: (patch: Partial<MapSettings>) => void;
    onMapSettingsReset: () => void;
}

export function WorkspaceToolPanels({
    query,
    tabs,
    shelf,
    layout,
    restriction,
    editing,
    mapSettings,
    onMapSettingsChange,
    onMapSettingsReset,
}: WorkspaceToolPanelsProps) {
    const { activePanel, sequenceData, isExactMolecularAuthority } = tabs;

    return (
        <>
            {layout.viewerLayout.showToolResizeHandle && (
                <button
                    type="button"
                    data-molbio-panel-resize-handle="right"
                    aria-label="Resize toolkit panels"
                    title="Resize toolkit panels"
                    onPointerDown={layout.startPanelResize('right')}
                    className="touch-none w-4 md:w-1.5 flex-shrink-0 cursor-col-resize bg-slate-950/80 transition-colors hover:bg-blue-500/60"
                />
            )}
            <div
                className={`flex-shrink-0 max-w-full border-l border-slate-700 bg-slate-800 flex flex-col overflow-hidden transition-[width] duration-200 ${layout.viewerLayout.overlayPanels ? 'absolute inset-y-0 right-0 z-30 shadow-xl' : ''}`}
                style={{ width: `${layout.viewerLayout.rightPanelWidth}px` }}
            >
                {layout.viewerLayout.overlayPanels && (
                    <button type="button" className="shrink-0 px-3 py-2 text-left text-sm text-blue-300" onClick={layout.toggleToolPanel}>
                        Close Tools
                    </button>
                )}
                <PanelTabs
                    active={activePanel}
                    onChange={tabs.setActivePanel}
                    sequenceType={sequenceData.sequenceType}
                    readOnlyAuthority={isExactMolecularAuthority}
                />

                <div className="flex-1 overflow-y-auto">
                    {(activePanel === 'view' || activePanel === null) && (
                        <VisibilityPanel
                            visibility={tabs.visibility}
                            onChange={editing.handleVisibilityChange}
                            colorPalette={tabs.colorPalette}
                            onColorPaletteChange={tabs.setColorPalette}
                            visibleFrames={tabs.visibleFrames}
                            onVisibleFramesChange={tabs.setVisibleFrames}
                        />
                    )}
                    {activePanel === 'settings' && (
                        <MapSettingsPanel
                            settings={mapSettings}
                            onChange={onMapSettingsChange}
                            onReset={onMapSettingsReset}
                            complementStrand={tabs.visibility.reverseComplement}
                            onToggleComplementStrand={() => editing.handleVisibilityChange('reverseComplement')}
                        />
                    )}
                    {activePanel === 'search' && (
                        <SearchPanel
                            sequenceData={sequenceData}
                            onHighlight={tabs.setHighlightedRegions}
                            onOrfsFound={tabs.setDerivedTranslations}
                        />
                    )}
                    {!isExactMolecularAuthority && activePanel === 'align' && (
                        <AlignmentPanel
                            sequenceData={sequenceData}
                            selection={tabs.selection}
                            onHighlight={tabs.setHighlightedRegions}
                            onAddFeatures={editing.handleAddFeatures}
                            comparisonTargets={tabs.alignmentTargets}
                        />
                    )}
                    {activePanel === 'history' && (
                        <HistoryPanel
                            sequenceData={sequenceData}
                            selectedSequenceId={tabs.selectedSequenceId}
                            historyJournal={tabs.historyJournal}
                            workspaces={tabs.workspaceSummaries}
                            activeWorkspaceId={tabs.activeWorkspaceId}
                            onActivateWorkspace={shelf.activateWorkspace}
                            revisionHref={(sequenceId, revisionId) => query.contextHref(query.location.pathname, {
                                molbio_sequence_id: sequenceId,
                                molbio_revision_id: revisionId,
                            })}
                            exactRevisionId={tabs.selectedExactMolecularRevision?.revision_id ?? null}
                            relativeActions={{
                                operationHref: (operationId) => query.contextHref(query.location.pathname, {
                                    molbio_operation_id: operationId,
                                    molbio_sequence_id: null,
                                    molbio_revision_id: null,
                                }),
                                onUseInAssembly: (edge) => { void editing.useRelativeInAssembly(edge); },
                                onOpenForPanel: editing.openRelativeForPanel,
                            }}
                        />
                    )}
                    {activePanel === 'assembly' && (
                        <>
                            <AssemblyPanel
                                transferredFragments={editing.digestAssemblyFragments}
                                sequenceData={sequenceData}
                                selection={tabs.selection}
                                selectedSequenceId={tabs.selectedSequenceId}
                                onLoadProduct={shelf.handleLoadAssemblyProduct}
                                onLoadSavedWorkup={shelf.guardedLoadSequence}
                            />
                            <div className="px-3 pb-3">
                                <FragmentChooser onPick={(item) => { void editing.onAddChooserFragment(item); }} />
                            </div>
                        </>
                    )}
                    {!isExactMolecularAuthority && activePanel === 'edit' && (
                        sequenceData.digestFragment ? <p role="alert">{DUPLEX_EDIT_REASON}</p> : (
                            <EditPanel
                                sequenceData={sequenceData}
                                selection={tabs.selection}
                                onSequenceChange={(newData, actionLabel) => {
                                    if (tabs.isExactAuthorityNow()) return;
                                    tabs.setSequenceData({
                                        ...newData,
                                        features: normalizeFeatureList(newData.features || []),
                                    }, actionLabel);
                                    tabs.setIsDirty(true);
                                }}
                            />
                        )
                    )}
                    {activePanel === 'digest' && (
                        <DigestPanel
                            onUseInAssembly={(fragments) => { editing.setDigestAssemblyFragments(fragments); tabs.setActivePanel('assembly'); }}
                            sequenceData={sequenceData}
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
                        />
                    )}
                    {activePanel === 'pcr' && (
                        <PCRPanel
                            sequenceData={sequenceData}
                            sequenceId={isExactMolecularAuthority ? null : tabs.selectedSequenceId}
                            onHighlight={tabs.setHighlightedRegions}
                            tmOptions={layout.primerTmOptions}
                            tmSettings={layout.primerTmSettings}
                            onTmSettingsChange={layout.setPrimerTmSettings}
                        />
                    )}
                    {!isExactMolecularAuthority && activePanel === 'primers' && (
                        <PrimerPanel
                            sequenceData={sequenceData}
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
                    {!isExactMolecularAuthority && activePanel === 'rna' && (
                        <RnaStructurePanel
                            sequenceData={sequenceData}
                            structureResult={tabs.rnaStructureResult}
                            displayMode={tabs.rnaDisplayMode}
                            onDisplayModeChange={tabs.setRnaDisplayMode}
                            onStructureResultChange={tabs.setRnaStructureResult}
                            selectedTrackId={tabs.selectedRnaTrackId}
                            onSelectedTrackChange={tabs.setSelectedRnaTrackId}
                            onAnalysisTracksChange={editing.handleAnalysisTracksChange}
                        />
                    )}
                    {!isExactMolecularAuthority && activePanel === 'features' && (
                        <FeaturePanel
                            sequenceData={sequenceData}
                            selection={tabs.selection}
                            onHighlight={tabs.setHighlightedRegions}
                            onAddFeature={editing.handleAddFeature}
                            onRemoveFeature={editing.handleRemoveFeature}
                            onRemoveFeatures={editing.handleRemoveFeatures}
                            onUpdateFeature={editing.handleUpdateFeature}
                        />
                    )}
                </div>

                {shelf.error && (
                    <div role="alert" className="p-3 bg-red-900/50 border-t border-red-800 text-red-200 text-sm flex-shrink-0">
                        <strong className="block">MolBio request unavailable</strong>
                        <span className="mt-1 block">Retry the action. {String(shelf.error).replace(/\s*\(?HTTP\s+\d+\)?/gi, '').trim()}</span>
                    </div>
                )}
            </div>
        </>
    );
}
