import { useRef, useState } from 'react';
import '../../components/StructurePredictionResults.css';
import ChainDetailsPanel from '../../components/ChainDetailsPanel';
import { useThemeColors } from '../../components/useThemeColors';
import { StructureWorkbench } from '../../structureViewer/StructureWorkbench';
import { AnalyticsSidebar } from './AnalyticsSidebar';
import { FullscreenAnalyticsOverlay } from './FullscreenAnalyticsOverlay';
import { LEGACY_ANALYTICS_ENABLED } from './helpers';
import { ReferenceDockWindow } from './ReferenceDockWindow';
import type { StructureViewerPaneProps } from './types';
import { useReferenceDock } from './useReferenceDock';
import { useStructureViewerData } from './useStructureViewerData';
import { ViewerToolbar } from './ViewerToolbar';

export default function StructureViewerPane(props: StructureViewerPaneProps) {
    const {
        confidenceCompanion = false,
        confidenceCharts,
        confidenceSelection,
        onConfidenceSelection,
        selectedDesignId,
        setSelectedDesignId,
        designs,
        selectedDesign,
        antibodySelections,
        activeJob,
        setRfMetricScope,
    } = props;

    const [companionOpen, setCompanionOpen] = useState(false);
    const [analyticsPanelOpen, setAnalyticsPanelOpen] = useState(!confidenceCompanion);
    const containerRef = useRef<HTMLDivElement>(null);
    const viewerAreaRef = useRef<HTMLDivElement>(null);
    const themeColors = useThemeColors();
    const dock = useReferenceDock(containerRef, viewerAreaRef);
    const data = useStructureViewerData(props);

    const metricStatus = (data.nativeMetrics || data.scientificPae || data.requiresBoundMetrics)
        && (data.nativeResidue.status !== 'ok' || data.nativeChains.status !== 'ok' || data.scientificPae?.status === 'unavailable')
        && (
            <div
                role="status"
                className={confidenceCompanion || dock.isFullscreen
                    ? 'mt-2 rounded-lg border border-[var(--border-primary)] p-2 text-xs text-[var(--text-secondary)]'
                    : 'absolute bottom-2 left-2 right-2 bg-slate-950/90 p-2 text-xs text-amber-200'
                }
            >
                {data.scientificPae?.status === 'unavailable' ? `${data.scientificPae.reason}. ` : ''}Structure viewing remains available.
                {data.residueQuery.isPending ? ' Loading confidence…' : data.residueQuery.isError ? ' Confidence request failed.' : data.nativeResidue.status === 'unavailable' ? ` Confidence unavailable: ${data.nativeResidue.reason}` : ''}
                {!data.nativeMetrics ? '' : data.chainQuery.isPending ? ' Loading chain metrics…' : data.chainQuery.isError ? ' Chain metric request failed.' : data.nativeChains.status === 'unavailable' ? ` Chain metrics unavailable: ${data.nativeChains.reason}` : ''}
            </div>
        );

    return (
        <div
            ref={containerRef}
            data-structure-viewer-analytics-open={analyticsPanelOpen ? 'true' : 'false'}
            className={`prediction-viewer-pane ${dock.isFullscreen ? 'prediction-viewer-fullscreen bg-slate-950' : confidenceCompanion ? 'min-w-0' : 'p-4'}`}
        >
            <div
                data-structure-viewer-layout={dock.viewerLayout.isStacked ? 'stacked' : 'split'}
                className={dock.isFullscreen ? 'prediction-fullscreen-flow' : confidenceCompanion || dock.viewerLayout.isStacked ? 'flex flex-col gap-4' : 'flex gap-4'}
            >
                <div
                    ref={viewerAreaRef}
                    className={dock.isFullscreen ? 'prediction-fullscreen-molecule' : dock.viewerLayout.isStacked ? 'min-w-0' : 'flex-[2] min-w-0'}
                    style={dock.isFullscreen && dock.viewportWidth < 700 ? { flex: '0 0 auto' } : undefined}
                >
                    <ViewerToolbar
                        isCompact={confidenceCompanion || dock.isFullscreen || dock.viewerLayout.isStacked}
                        confidenceCompanion={confidenceCompanion}
                        isFullscreen={dock.isFullscreen}
                        selectedDesignId={selectedDesignId}
                        setSelectedDesignId={setSelectedDesignId}
                        designs={designs}
                        conforNetsConformerSet={data.conforNetsConformerSet}
                        conforNetsNavigation={data.conforNetsNavigation}
                        resolvedConforNetsOverlayIds={data.resolvedConforNetsOverlayIds}
                        selectConforNetsConformerByIndex={data.selectConforNetsConformerByIndex}
                        toggleConforNetsOverlay={data.toggleConforNetsOverlay}
                        sourceBackboneReference={data.sourceBackboneReference}
                        showSelectedReference={dock.showSelectedReference}
                        showReferenceDock={dock.showReferenceDock}
                        closeReferenceDock={dock.closeReferenceDock}
                        selectedReference={dock.selectedReference}
                        setReferenceDockMode={dock.setReferenceDockMode}
                        setShowReferenceDock={dock.setShowReferenceDock}
                        positionReferenceWindow={dock.positionReferenceWindow}
                        openReferenceSelector={dock.openReferenceSelector}
                        toggleFullscreen={dock.toggleFullscreen}
                        fampnnPsceProfile={data.fampnnPsceProfile}
                        designLens={data.designLens}
                        fampnnPsceBusy={data.fampnnPsceBusy}
                        onRunFampnnPsceProfile={data.onRunFampnnPsceProfile}
                        psceChainDraft={data.psceChainDraft}
                        setPsceChainDraft={data.setPsceChainDraft}
                        psceCbetaDraft={data.psceCbetaDraft}
                        setPsceCbetaDraft={data.setPsceCbetaDraft}
                        structureAnalysis={data.structureAnalysis}
                        chainMetrics={data.chainMetrics}
                        fampnnPsceChainIds={data.fampnnPsceChainIds}
                        fampnnPsceProfileRun={data.fampnnPsceProfileRun}
                    />

                    <div
                        className={dock.isFullscreen
                            ? 'prediction-fullscreen-canvas relative'
                            : 'prediction-embedded-canvas relative rounded-lg border border-slate-700'
                        }
                        style={dock.isFullscreen
                            ? dock.viewportWidth < 700 ? { height: dock.metricWorkbenchOpen ? '1320px' : '820px', flex: '0 0 auto' } : undefined
                            : { minHeight: confidenceCompanion ? (dock.viewportWidth < 700 ? (dock.metricWorkbenchOpen ? '1320px' : '820px') : 'clamp(560px, 72vh, 800px)') : dock.viewerLayout.viewerHeight }
                        }
                    >
                        {data.awaitingGovernedWorkbenchIdentity ? (
                            <div className="flex h-full items-center justify-center text-sm text-slate-400">Preparing governed structure resources…</div>
                        ) : (
                            <StructureWorkbench
                                mode="standard"
                                key={data.requiresBoundMetrics ? `${selectedDesignId}:${data.viewerStructureUrl}` : undefined}
                                structureUrl={data.viewerStructureUrl}
                                format={data.viewerStructureFormat}
                                alphafoldView={!data.requiresBoundMetrics && !data.nativeMetrics && data.effectiveColorMode === 'plddt' && !data.plddtResidueColors}
                                selections={data.effectiveColorMode === 'cdr' ? antibodySelections : undefined}
                                overlayStructures={data.viewerOverlayStructures}
                                residueMetricLayer={data.residueMetricLayer}
                                metricLayers={data.allMetricLayers}
                                residueSelections={confidenceCompanion ? confidenceSelection : undefined}
                                onMetricSelection={confidenceCompanion ? onConfidenceSelection : undefined}
                                controlledResidueSelection={confidenceCompanion && confidenceSelection !== undefined}
                                showComplexWorkbench={false}
                                showM6Workbench={dock.metricWorkbenchOpen}
                                showMeasurements={dock.metricWorkbenchOpen}
                                jobId={data.governedWorkbenchContext?.jobId ?? activeJob?.id}
                                artifactJobId={data.governedWorkbenchContext?.artifactJobId ?? activeJob?.id}
                                structureDocumentId={data.nativeDocument?.documentId ?? data.governedWorkbenchContext?.structureDocumentId}
                                structureContentSha256={data.nativeDocument?.contentSha256}
                                derivedComponents={data.derivedComponents}
                                activeMetricId={data.overlayView === 'pae' ? 'pae' : data.nativeResidueLayer?.descriptor.id ?? data.residueMetricLayer?.descriptor.id}
                                showMetricWorkbench={dock.metricWorkbenchOpen}
                                metricDetails={selectedDesign && data.nativeChains.status === 'ok' ? (
                                    <details className="rounded border border-slate-700 bg-slate-900/95 p-2 text-xs">
                                        <summary className="cursor-pointer font-semibold">Chain metrics</summary>
                                        <ChainDetailsPanel design={selectedDesign} chainMetrics={null} nativeMetric={data.nativeChains} />
                                    </details>
                                ) : undefined}
                                onMetricWorkbenchVisibilityChange={dock.setMetricWorkbenchOpen}
                                showSequenceTrack={dock.metricWorkbenchOpen}
                                height="100%"
                                backgroundColor={themeColors.bgPrimary}
                            />
                        )}

                        {!confidenceCompanion && !dock.isFullscreen && metricStatus}
                        {dock.showReferenceDock && (
                            <ReferenceDockWindow
                                referenceWindow={dock.referenceWindow}
                                referenceDockMode={dock.referenceDockMode}
                                selectedReference={dock.selectedReference}
                                selectedDesignId={selectedDesignId}
                                metricWorkbenchOpen={dock.metricWorkbenchOpen}
                                bgSecondary={themeColors.bgSecondary}
                                startReferenceDrag={dock.startReferenceDrag}
                                startReferenceResize={dock.startReferenceResize}
                                closeReferenceDock={dock.closeReferenceDock}
                                showSelectedReference={dock.showSelectedReference}
                                setSelectedReference={dock.setSelectedReference}
                            />
                        )}
                    </div>
                    {(confidenceCompanion || dock.isFullscreen) && metricStatus}
                </div>

                {confidenceCharts && <section className={`prediction-companion ${dock.isFullscreen ? 'prediction-companion-fullscreen' : ''}`} aria-label="Optional confidence charts">
                    <button type="button" aria-expanded={companionOpen} onClick={() => setCompanionOpen((open) => !open)} className="rounded border border-[var(--border-primary)] px-3 py-2 text-sm">
                        {companionOpen ? 'Hide companion charts' : 'Show companion charts · PAE & pLDDT'}
                    </button>
                    {companionOpen && confidenceCharts}
                </section>}

                {LEGACY_ANALYTICS_ENABLED && !dock.isFullscreen && analyticsPanelOpen && (
                    <AnalyticsSidebar
                        viewerLayout={dock.viewerLayout}
                        selectedDesign={selectedDesign}
                        activeJob={activeJob}
                        antibodySelections={antibodySelections}
                        setRfMetricScope={setRfMetricScope}
                        onClose={() => setAnalyticsPanelOpen(false)}
                        data={data}
                    />
                )}
            </div>

            {LEGACY_ANALYTICS_ENABLED && dock.isFullscreen && analyticsPanelOpen && (
                <div className={dock.fullscreenAnalyticsLayout.frameClassName}>
                    <FullscreenAnalyticsOverlay
                        fullscreenAnalyticsLayout={dock.fullscreenAnalyticsLayout}
                        selectedDesign={selectedDesign}
                        activeJob={activeJob}
                        setRfMetricScope={setRfMetricScope}
                        onMinimize={() => setAnalyticsPanelOpen(false)}
                        data={data}
                    />
                </div>
            )}
        </div>
    );
}
