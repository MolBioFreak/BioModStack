import { PrimerTmSettingsPanel } from '../../PrimerTmSettingsPanel';
import { PrimerDesignTab } from './PrimerDesignTab';
import type { PrimerPanelProps } from './primerHelpers';
import { PrimerLibraryTab, PrimerQcTab } from './PrimerQcAndLibraryTabs';
import { PrimerSequenceTab } from './PrimerSequenceTab';
import { usePrimerController } from './usePrimerController';

export function PrimerPanel({
    sequenceData,
    selection,
    onHighlight,
    onAddPrimer,
    onAddPrimers,
    onRemovePrimer,
    tmOptions,
    tmSettings,
    onTmSettingsChange,
}: PrimerPanelProps) {
    const ctrl = usePrimerController({
        sequenceData, selection, onHighlight, onAddPrimer, onAddPrimers, tmOptions, tmSettings,
    });
    const primers = sequenceData.primers || [];
    const draftTmWarnings = ctrl.draftTmResult?.warnings || [];
    const draftTmLabel = ctrl.draftBinding && ctrl.draftBinding.overhangLength > 0 ? 'Annealing Tm' : 'Tm';
    const sequenceLength = Math.max(1, sequenceData.sequence.length);
    const productSliderMax = Math.max(ctrl.designProductMinLength, sequenceLength);

    return (
        <div className="primer-panel p-3 space-y-3">
            <h4 className="font-semibold text-slate-200">Primers</h4>
            <div className="flex gap-1 text-xs">
                {([
                    ['sequence', `Sequence (${primers.length})`],
                    ['design', 'Design'],
                    ['qc', 'QC'],
                    ['library', 'Library'],
                ] as const).map(([tab, label]) => (
                    <button
                        key={tab}
                        onClick={() => ctrl.setActiveTab(tab)}
                        className={`px-3 py-1.5 rounded transition-colors ${ctrl.activeTab === tab ? 'bg-blue-600 text-white' : 'bg-slate-700 hover:bg-slate-600 text-slate-300'}`}
                    >
                        {label}
                    </button>
                ))}
            </div>

            {ctrl.error && (
                <div className="rounded border border-red-800 bg-red-900/40 px-3 py-2 text-sm text-red-300">
                    {ctrl.error}
                </div>
            )}

            <PrimerTmSettingsPanel
                sequenceType={ctrl.sequenceType}
                options={tmOptions}
                settings={tmSettings}
                onChange={onTmSettingsChange}
                defaultCollapsed
            />

            {ctrl.activeTab === 'sequence' && (
                <PrimerSequenceTab
                    selectedRegion={ctrl.selectedRegion}
                    unitLabel={ctrl.unitLabel}
                    newPrimerName={ctrl.newPrimerName}
                    newPrimerSeq={ctrl.newPrimerSeq}
                    isReverse={ctrl.isReverse}
                    saveToLibrary={ctrl.saveToLibrary}
                    cleanedDraftPrimer={ctrl.cleanedDraftPrimer}
                    draftBinding={ctrl.draftBinding}
                    draftTmLabel={draftTmLabel}
                    draftTmLoading={ctrl.draftTmLoading}
                    draftTmResult={ctrl.draftTmResult}
                    draftTmWarnings={draftTmWarnings}
                    draftQc={ctrl.draftQc}
                    qcRequestProfile={ctrl.qcRequestProfile}
                    selectionPrimerDraft={ctrl.selectionPrimerDraft}
                    tmSettings={tmSettings}
                    primers={primers}
                    hoveredPrimerId={ctrl.hoveredPrimerId}
                    addingPrimer={ctrl.addingPrimer}
                    onSelectionAsPrimer={ctrl.handleSelectionAsPrimer}
                    onNewPrimerNameChange={ctrl.setNewPrimerName}
                    onNewPrimerSeqChange={(value) => { ctrl.setNewPrimerSeq(value); ctrl.setSelectionPrimerDraft(null); }}
                    onIsReverseChange={(value) => { ctrl.setIsReverse(value); ctrl.setSelectionPrimerDraft(null); }}
                    onSaveToLibraryChange={ctrl.setSaveToLibrary}
                    onAddPrimer={() => void ctrl.addPrimer()}
                    onHighlightPrimer={ctrl.highlightPrimer}
                    onHoverPrimer={ctrl.setHoveredPrimerId}
                    onRemovePrimer={onRemovePrimer}
                />
            )}

            {ctrl.activeTab === 'design' && (
                <PrimerDesignTab
                    selectedRegion={ctrl.selectedRegion}
                    unitLabel={ctrl.unitLabel}
                    sequenceLength={sequenceLength}
                    productSliderMax={productSliderMax}
                    hasSequence={Boolean(sequenceData.sequence)}
                    sequenceType={ctrl.sequenceType}
                    designRequestProfile={ctrl.designRequestProfile}
                    designTargetStart={ctrl.designTargetStart}
                    designTargetEnd={ctrl.designTargetEnd}
                    designPrimerMinLength={ctrl.designPrimerMinLength}
                    designPrimerMaxLength={ctrl.designPrimerMaxLength}
                    designProductMinLength={ctrl.designProductMinLength}
                    designProductMaxLength={ctrl.designProductMaxLength}
                    designGcMin={ctrl.designGcMin}
                    designGcMax={ctrl.designGcMax}
                    designTargetTm={ctrl.designTargetTm}
                    designTmDelta={ctrl.designTmDelta}
                    designFlankSearch={ctrl.designFlankSearch}
                    designMaxPairs={ctrl.designMaxPairs}
                    designGcClampMin={ctrl.designGcClampMin}
                    designMaxPolyX={ctrl.designMaxPolyX}
                    designOverhangForward={ctrl.designOverhangForward}
                    designOverhangReverse={ctrl.designOverhangReverse}
                    designLoading={ctrl.designLoading}
                    designResult={ctrl.designResult}
                    onUseSelectionAsTarget={ctrl.useSelectionAsDesignTarget}
                    onTargetStartChange={(value) => { ctrl.setDesignTargetStart(value); if (value > ctrl.designTargetEnd) ctrl.setDesignTargetEnd(value); }}
                    onTargetEndChange={(value) => { ctrl.setDesignTargetEnd(value); if (value < ctrl.designTargetStart) ctrl.setDesignTargetStart(value); }}
                    onPrimerMinChange={(value) => { ctrl.setDesignPrimerMinLength(value); if (value > ctrl.designPrimerMaxLength) ctrl.setDesignPrimerMaxLength(value); }}
                    onPrimerMaxChange={(value) => { ctrl.setDesignPrimerMaxLength(value); if (value < ctrl.designPrimerMinLength) ctrl.setDesignPrimerMinLength(value); }}
                    onProductMinChange={(value) => { ctrl.setDesignProductMinLength(value); if (value > ctrl.designProductMaxLength) ctrl.setDesignProductMaxLength(value); }}
                    onProductMaxChange={(value) => { ctrl.setDesignProductMaxLength(value); if (value < ctrl.designProductMinLength) ctrl.setDesignProductMinLength(value); }}
                    onGcMinChange={(value) => { ctrl.setDesignGcMin(value); if (value > ctrl.designGcMax) ctrl.setDesignGcMax(value); }}
                    onGcMaxChange={(value) => { ctrl.setDesignGcMax(value); if (value < ctrl.designGcMin) ctrl.setDesignGcMin(value); }}
                    onTargetTmChange={ctrl.setDesignTargetTm}
                    onTmDeltaChange={ctrl.setDesignTmDelta}
                    onFlankSearchChange={ctrl.setDesignFlankSearch}
                    onMaxPairsChange={ctrl.setDesignMaxPairs}
                    onGcClampMinChange={ctrl.setDesignGcClampMin}
                    onMaxPolyXChange={ctrl.setDesignMaxPolyX}
                    onOverhangForwardChange={ctrl.setDesignOverhangForward}
                    onOverhangReverseChange={ctrl.setDesignOverhangReverse}
                    onRunDesign={() => void ctrl.runPrimerDesign()}
                    onHighlight={onHighlight}
                    onAddDesignedPair={ctrl.addDesignedPair}
                />
            )}

            {ctrl.activeTab === 'qc' && (
                <PrimerQcTab
                    qcProfile={ctrl.qcRequestProfile}
                    qcError={ctrl.qcError}
                    qcLoading={ctrl.qcLoading}
                    sequenceQc={ctrl.sequenceQc}
                    primers={primers}
                    tmSettings={tmSettings}
                    sequenceName={sequenceData.name}
                    sequenceLength={sequenceData.sequence.length}
                    circular={sequenceData.circular}
                />
            )}

            {ctrl.activeTab === 'library' && (
                <PrimerLibraryTab
                    librarySearch={ctrl.librarySearch}
                    showFavoritesOnly={ctrl.showFavoritesOnly}
                    libraryLoading={ctrl.libraryLoading}
                    libraryPrimers={ctrl.libraryPrimers}
                    libraryHasMore={ctrl.libraryHasMore}
                    onSearchChange={ctrl.setLibrarySearch}
                    onToggleFavoritesFilter={() => ctrl.setShowFavoritesOnly(!ctrl.showFavoritesOnly)}
                    onAddLibraryPrimer={(primer) => void ctrl.addLibraryPrimerToSequence(primer)}
                    onToggleFavorite={(primerId) => void ctrl.handleToggleFavorite(primerId)}
                    onDeleteFromLibrary={(primerId) => void ctrl.handleDeleteFromLibrary(primerId)}
                    onLoadMore={() => void ctrl.loadLibrary(true)}
                />
            )}
        </div>
    );
}
