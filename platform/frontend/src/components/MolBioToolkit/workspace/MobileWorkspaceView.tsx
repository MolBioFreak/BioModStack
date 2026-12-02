import type { ReactNode } from 'react';
import type { MapSettings } from '../mapSettings';
import { MobileMolBioReadPanel, MobileMolBioWorkspace } from '../MobileMolBioWorkspace';
import { DigestPanel } from '../panels';
import { SequenceViewer } from '../SequenceViewer';
import { SequenceLibrary } from './SequenceLibrary';
import type { useMolecularDeepLinksAndRestore } from './useMolecularDeepLinksAndRestore';
import type { useMolecularQuery } from './useMolecularQuery';
import type { useRestrictionAuthority } from './useRestrictionAuthority';
import type { useSequenceShelfAndPersistence } from './useSequenceShelfAndPersistence';
import type { useWorkspaceEditingAndAnnotations } from './useWorkspaceEditingAndAnnotations';
import type { useWorkspaceLayoutAndWorkups } from './useWorkspaceLayoutAndWorkups';
import type { useWorkspaceTabs } from './useWorkspaceTabs';
import type { ViewMode } from './workspaceHelpers';

interface MobileWorkspaceViewProps {
    query: ReturnType<typeof useMolecularQuery>;
    tabs: ReturnType<typeof useWorkspaceTabs>;
    shelf: ReturnType<typeof useSequenceShelfAndPersistence>;
    layout: ReturnType<typeof useWorkspaceLayoutAndWorkups>;
    deepLinks: ReturnType<typeof useMolecularDeepLinksAndRestore>;
    restriction: ReturnType<typeof useRestrictionAuthority>;
    editing: ReturnType<typeof useWorkspaceEditingAndAnnotations>;
    mapSettings: MapSettings;
    ngsWorkupContinuation: ReactNode;
}

export function MobileWorkspaceView({
    query,
    tabs,
    shelf,
    layout,
    deepLinks,
    restriction,
    editing,
    mapSettings,
    ngsWorkupContinuation,
}: MobileWorkspaceViewProps) {
    const { sequenceData } = tabs;
    const mobileMapViewMode: ViewMode = sequenceData.circular ? 'circular' : 'linear';
    const renderMobileViewer = (mode: ViewMode) => (
        <div className="h-full min-h-0 overflow-hidden">
            <SequenceViewer
                sequenceData={tabs.viewerSequenceData}
                visibility={tabs.visibility}
                selectedEnzymes={restriction.selectedEnzymes}
                restrictionAnalysis={restriction.restrictionAnalysis}
                groupSameSiteLabels={restriction.groupSameSiteLabels}
                selection={tabs.selection}
                onSelection={editing.handleSelection}
                highlightedRegions={tabs.highlightedRegions}
                viewMode={mode}
                colorPalette={tabs.colorPalette}
                visibleFrames={tabs.visibleFrames}
                activeDisplayStrand={tabs.activeDisplayStrand}
                mapSettings={mapSettings}
            />
        </div>
    );

    return (
        <MobileMolBioWorkspace
            constructName={sequenceData.name}
            digestIdentity={`${tabs.activeWorkspaceId}:${tabs.selectedSequenceId ?? sequenceData.name}:${sequenceData.sequence.length}`}
            digestAvailable={!tabs.isExactMolecularAuthority}
            qcAvailable={!tabs.isExactMolecularAuthority}
            error={shelf.error}
            hasSequence={Boolean(sequenceData.sequence)}
            constructPickerOpen={layout.mobileConstructPickerOpen}
            surface={layout.mobileSurface}
            onBack={layout.handleMobileBack}
            onOpenConstructs={() => layout.setMobileConstructPickerOpen(true)}
            onSurfaceChange={layout.setMobileSurface}
            constructs={(
                <div className="flex h-full min-h-0 overflow-hidden">
                    <SequenceLibrary
                        mobile
                        sequences={shelf.sequences}
                        demos={shelf.demoPlasmids}
                        demoLoading={shelf.demoLoading}
                        onDemoIntent={shelf.requestDemos}
                        onAlign={deepLinks.handleAlignSequences}
                        alignmentBusy={deepLinks.alignmentBusy}
                        alignmentError={deepLinks.alignmentError}
                        selectedId={tabs.selectedSequenceId}
                        onSelect={(sequence) => deepLinks.handleMobileSelectSequence(sequence.id)}
                        onRefresh={shelf.loadLibrary}
                        onDeleted={shelf.handleDeleteFromShelf}
                        onLoadDemo={deepLinks.handleMobileLoadDemo}
                        loading={shelf.libraryLoading}
                        width={layout.viewportWidth}
                        projectScoped={Boolean(query.activeShelfProjectId)}
                        showAllConstructs={query.showAllConstructs}
                        onToggleAllConstructs={() => shelf.handleShelfSourceChange(query.showAllConstructs ? (query.urlProjectId ? `project:${query.urlProjectId}` : 'unassigned') : 'unassigned')}
                        shelfSourceValue={query.shelfSourceValue}
                        activeProjectId={query.activeShelfProjectId}
                        projectOptions={query.shelfProjectOptions}
                        onShelfSourceChange={shelf.handleShelfSourceChange}
                    />
                </div>
            )}
            map={renderMobileViewer(mobileMapViewMode)}
            sequence={renderMobileViewer('linear')}
            details={(
                <MobileMolBioReadPanel mode="details" sequenceData={sequenceData} workups={layout.ngsWorkups} workupsStatus={layout.ngsWorkupStatus}>
                    {ngsWorkupContinuation}
                </MobileMolBioReadPanel>
            )}
            digest={(
                <DigestPanel
                    onUseInAssembly={(fragments) => { editing.setDigestAssemblyFragments(fragments); tabs.setActivePanel('assembly'); }}
                    mobile
                    compactLandscape={layout.viewportWidth > layout.viewportHeight && layout.viewportHeight <= 500}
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
            qc={(
                layout.ngsWorkupQuery.hasNextPage && layout.ngsWorkups.length === 0 ? (
                    <div className="h-full overflow-y-auto overscroll-contain">
                        <p className="p-3">No valid workups in the loaded page; continue to check older history.</p>
                        {ngsWorkupContinuation}
                    </div>
                ) : (
                    <MobileMolBioReadPanel mode="qc" sequenceData={sequenceData} workups={layout.ngsWorkups} workupsStatus={layout.ngsWorkupStatus}>
                        {ngsWorkupContinuation}
                    </MobileMolBioReadPanel>
                )
            )}
        />
    );
}
