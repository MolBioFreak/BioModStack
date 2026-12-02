import type { ReactNode } from 'react';
import { SelectedStructureAnalysis } from '../../../components/frustratometer/SelectedStructureAnalysis';
import {
    AnalyticsDashboard,
    BatchComparePane,
    DesignComparePane,
    StructurePredictionResults,
    StructureViewerPane,
} from '../lazyComponents';
import { getMetricColor } from '../metricHelpers';
import { useResultsView } from '../resultsViewContext';
import { PostRfAntibodyBar } from './PostRfAntibodyBar';
import { OverviewTab } from './OverviewTab';
import { AntibodyTab } from './AntibodyTab';
import { ResultsTableTab } from './ResultsTableTab';

interface ResultsTabContentProps {
    mdHandoffAvailable: boolean;
    mdHandoffButton: (primary?: boolean) => ReactNode;
}

export function ResultsTabContent({ mdHandoffAvailable, mdHandoffButton }: ResultsTabContentProps) {
    const {
        antibodyData,
        structureViewerAnalyses,
        antibodySelections,
        selectedJobId,
        activeTab,
        destinationLaunchContextId,
        exactArtifactId,
        selectedDesignId,
        selectDesign,
        selectedDesignIds,
        setSelectedDesignIds,
        colorMode,
        setColorMode,
        rfMetricScope,
        setRfMetricScope,
        reviewSelectionRequired,
        nativeResults,
        designs,
        selectedDesign,
        selectedDesignSupportsStructureViewer,
        selectedDesignSupportsAntibodyAnalysis,
        activeJob,
        handleSelectJob,
        preferredAnalysisLens,
        predictionModelId,
        inspectionDesigns,
        structureFormat,
        isLoading,
    } = useResultsView();
    return (
        <div className="bg-slate-900/50 rounded-xl border border-slate-800 min-h-[600px]">
            {isLoading && activeTab !== 'table' ? (
                <div className="flex items-center justify-center h-96">
                    <div className="animate-spin rounded-full h-10 w-10 border-b-2 border-blue-500" />
                </div>
            ) : (
                <>
                    <PostRfAntibodyBar />
                    {reviewSelectionRequired ? (
                        <div className="flex min-h-[360px] items-center justify-center px-6 py-12">
                            <div className="max-w-xl rounded-xl border border-slate-700/60 bg-slate-900/60 p-6 text-center">
                                <div className="text-sm font-semibold text-slate-100">Select a review source to load data</div>
                                <p className="mt-2 text-sm leading-6 text-slate-400">
                                    Nothing is rendered by default for paused RF review jobs. Choose a live raw set, live screened set, or saved dataset from the selector above, and the previously analyzed outputs will be reloaded for that exact selection.
                                </p>
                            </div>
                        </div>
                    ) : (
                        <>
                            {activeTab === 'overview' && (
                                <OverviewTab
                                    mdHandoffAvailable={mdHandoffAvailable}
                                    mdHandoffButton={mdHandoffButton}
                                />
                            )}
                    {activeTab === 'structure' && exactArtifactId && <p>Exact native document {exactArtifactId} is inspected in Selected candidate workspace → Sources. The Design primary structure is not substituted.</p>}
                    {activeTab === 'structure' && !exactArtifactId && selectedDesignSupportsStructureViewer && (
                        <div className="p-4 space-y-3">
                            <StructurePredictionResults
                                modelId={predictionModelId}
                                fullPaeRequested={typeof activeJob?.params?.write_full_pae === 'boolean' ? activeJob.params.write_full_pae : typeof activeJob?.params?.opendde_need_atom_confidence === 'boolean' ? activeJob.params.opendde_need_atom_confidence : undefined}
                                enabled={['protenix', 'opendde', 'boltz2', 'boltz_cp_experimental', 'esmfold2'].includes(predictionModelId)}
                                designs={inspectionDesigns} selectedDesignId={selectedDesignId} onSelectDesign={selectDesign}
                                structure={(selection, onSelection, companion) => <StructureViewerPane
                                confidenceCharts={companion}
                                confidenceSelection={selection} onConfidenceSelection={onSelection}
                                confidenceCompanion={['protenix', 'opendde', 'boltz2', 'boltz_cp_experimental', 'esmfold2'].includes(predictionModelId)}
                                selectedDesignId={selectedDesignId}
                                setSelectedDesignId={selectDesign}
                                designs={inspectionDesigns}
                                selectedDesign={selectedDesign}
                                colorMode={colorMode}
                                setColorMode={setColorMode}
                                structureFormat={structureFormat}
                                antibodySelections={antibodySelections}
                                antibodyStructureUrl={antibodyData?.imgt_pdb_url}
                                viewerAnalyses={structureViewerAnalyses}
                                activeJob={activeJob}
                                getMetricColor={getMetricColor}
                                rfMetricScope={rfMetricScope}
                                setRfMetricScope={setRfMetricScope}
                            />} />
                            {activeJob?.status === 'completed' && selectedDesign?.job_id === activeJob.id && selectedDesign.id === selectedDesignId && selectedDesign.pdb_path && (
                                <SelectedStructureAnalysis key={selectedDesign.id}
                                    jobId={selectedDesign.job_id} designId={selectedDesign.id}
                                    launchContextId={destinationLaunchContextId}
                                    onOpenJob={handleSelectJob} />
                            )}
                        </div>
                    )}
                            {activeTab === 'antibody' && selectedDesignSupportsAntibodyAnalysis && (
                                <AntibodyTab />
                            )}
                            {activeTab === 'table' && <ResultsTableTab />}
                    {activeTab === 'compare' && (
                        <BatchComparePane initialJobId={selectedJobId} nativeMetrics={['protenix', 'opendde', 'boltz2', 'boltz_cp_experimental', 'esmfold2'].includes(predictionModelId)} />
                    )}

                    {/* Compare Designs Pane */}
                    {activeTab === 'compare_designs' && <>
                        <DesignComparePane
                            designs={designs}
                            selectedDesignIds={selectedDesignIds}
                            onSelectedDesignIdsChange={setSelectedDesignIds}
                        />
                    </>}

                    {/* CHARTS TAB - Full Analytics Dashboard */}
                    {activeTab === 'charts' && (
                        <AnalyticsDashboard
                            designs={nativeResults ? inspectionDesigns : selectedDesign && !designs.some(design => design.id === selectedDesign.id) ? [selectedDesign, ...designs] : designs}
                            fullPaeRequested={typeof activeJob?.params?.write_full_pae === 'boolean' ? activeJob.params.write_full_pae : typeof activeJob?.params?.opendde_need_atom_confidence === 'boolean' ? activeJob.params.opendde_need_atom_confidence : undefined}
                            modelId={predictionModelId}
                            selectedDesignId={selectedDesignId}
                            onSelectDesign={selectDesign}
                            structure={(selection, onSelection) => selectedDesignSupportsStructureViewer && !exactArtifactId ? <StructureViewerPane confidenceCompanion
                                confidenceSelection={selection} onConfidenceSelection={onSelection}
                                selectedDesignId={selectedDesignId} setSelectedDesignId={selectDesign}
                                designs={nativeResults ? inspectionDesigns : designs} selectedDesign={selectedDesign}
                                colorMode={colorMode} setColorMode={setColorMode} structureFormat={structureFormat}
                                viewerAnalyses={structureViewerAnalyses} activeJob={activeJob} getMetricColor={getMetricColor}
                            /> : <p>Structure document unavailable for this selection.</p>}
                            jobName={activeJob?.name}
                            jobId={activeJob?.id}
                            preferredAnalysisLens={preferredAnalysisLens}
                            loadedDesignCount={designs.length}
                        />
                    )}
                        </>
                    )}
                </>
            )}
        </div>
    );
}
