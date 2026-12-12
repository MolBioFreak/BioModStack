import { lazy, Suspense, type ReactNode } from 'react';
import { BMS_PANEL_SURFACE } from '../../../components/ui/bmsStyle';
import { RemoteResultsPrompt } from '../../../components/RemoteResultsPrompt';
import { RemoteDiagnosticsPrompt } from '../../../components/RemoteDiagnosticsPrompt';
import { BinderPredictionEvidence } from '../../../components/BinderPredictionEvidence';
import { CandidateRoundProgress } from '../../../components/CandidateRoundProgress';
import { ProteinDesignPanel, themedInsetStyle } from '../../../components/ProteinDesignWorkflow';
import NativeSequenceResults, { nativeSequenceResultKind } from '../../../components/NativeSequenceResults';
import { isNativeBinderGeneration, nativeCandidateRoute } from '../../../lib/nativeBinderResults';
import { BinderResultFamily } from '../../../components/BinderResultFamily';
import {
    BindCraft2JobResults,
    BinderResultComparison,
    BlindPoseSelectedControls,
    DataViewerLanding,
    MDResultsPane,
    NativeBinderGenerationResults,
} from '../lazyComponents';
import { useResultsView } from '../resultsViewContext';
import { DataViewerQueryError, SelectedCandidateOperations } from './ResultsPrimitives';
import { ResultsPaginationBar } from './ResultsPaginationBar';
import { ReviewWorkingSetPanel } from './ReviewWorkingSetPanel';
import { CdrIndelModal } from './CdrIndelModal';
import { ManualMutagenesisModal } from './ManualMutagenesisModal';
import { ResultsTabContent } from './ResultsTabContent';

const PopulationsWorkbench = lazy(() =>
    import('../../populations').then((module) => ({ default: module.PopulationsWorkbench })),
);

interface ResultsActiveJobBodyProps {
    showDataHubLanding: boolean;
    showResultFamily: boolean;
    selectedCandidateDocuments: Record<string, { artifact_id?: string; target_state?: string; model?: number }>;
    selectedCandidateControls: ReactNode;
    mdHandoffAvailable: boolean;
    mdHandoffButton: (primary?: boolean) => ReactNode;
}

export function ResultsActiveJobBody({ showDataHubLanding, showResultFamily, selectedCandidateDocuments, selectedCandidateControls, mdHandoffAvailable, mdHandoffButton }: ResultsActiveJobBodyProps) {
    const {
        navigate,
        selectedJobId,
        activeTab,
        setActiveTab,
        returnParams,
        safeReturnTo,
        isPopulationsView,
        populationRunId,
        openPopulationsView,
        closePopulationsView,
        setPopulationRunId,
        requestedDesignId,
        destinationLaunchContextId,
        exactArtifactId,
        exactTargetState,
        designSelection,
        selectedDesignIds,
        setSelectedDesignIds,
        nativeSelection,
        selectedNativeSources,
        setSelectedNativeSources,
        comparison,
        setComparison,
        isPostRFantibodyReview,
        nativeResults,
        designsError,
        clientDerivedResultsPolicy,
        clientDerivedResultsBlocked,
        selectedDesign,
        visibleReviewTabs,
        gateCandidateBackboneSummary,
        gateRawBackboneSummary,
        gateFilteredBackboneSummary,
        availableReviewBackboneFamilyCount,
        designsQueryError,
        refetchDesigns,
        setShowJobSelectorMenu,
        setJobSelectorSearch,
        nonNgsJobs,
        activeJob,
        handleSelectJob,
        jobsLoading,
        jobsError,
        jobsQueryError,
        refetchJobs,
        routedJobError,
        routedJobQueryError,
        refetchRoutedJob,
        predictionModelId,
    } = useResultsView();
    if (isPopulationsView) {
        return (
            <Suspense
                fallback={(
                    <div role="status" className={`p-6 text-sm text-[var(--text-secondary)] ${BMS_PANEL_SURFACE}`}>
                        Loading Populations workbench…
                    </div>
                )}
            >
                <PopulationsWorkbench
                    key={`populations:${selectedJobId || 'hub'}`}
                    jobId={selectedJobId || null}
                    activeJob={activeJob ?? null}
                    selectedDesign={selectedDesign ?? null}
                    selectedDesignIds={selectedDesignIds}
                    selectedNativeSources={selectedNativeSources}
                    selectedCandidateDocuments={selectedCandidateDocuments}
                    populationRunId={populationRunId || null}
                    onSelectRunId={setPopulationRunId}
                    onExitPopulations={closePopulationsView}
                    returnTo={safeReturnTo}
                    launchContextId={destinationLaunchContextId}
                    projectId={returnParams.get('project_id')}
                    setupContextId={returnParams.get('setup_context_id')}
                />
            </Suspense>
        );
    }

    return (
        <>
            {activeJob && (
                <>
                    <RemoteResultsPrompt job={activeJob} />
                    <RemoteDiagnosticsPrompt job={activeJob} />
                </>
            )}

            {!activeJob && routedJobError && (
                <DataViewerQueryError
                    title="Result unavailable"
                    error={routedJobQueryError}
                    onRetry={() => { void refetchRoutedJob(); }}
                />
            )}

            {!activeJob && !routedJobError && jobsError && (
                <DataViewerQueryError
                    title="Jobs could not be loaded"
                    error={jobsQueryError}
                    onRetry={() => { void refetchJobs(); }}
                />
            )}

            {showDataHubLanding && (
                <DataViewerLanding
                    jobs={nonNgsJobs}
                    jobsLoading={jobsLoading}
                    onBrowseJobs={() => {
                        setShowJobSelectorMenu(true);
                        setJobSelectorSearch('');
                    }}
                    onSelectJob={handleSelectJob}
                    onImportComplete={(job) => handleSelectJob(job.id)}
                />
            )}

            {showResultFamily && <BinderResultFamily key={`family-${selectedJobId}`}
                jobId={selectedJobId} launchContextId={destinationLaunchContextId} onOpenJob={handleSelectJob}
                onCompareJobs={ids => setComparison({ jobId: selectedJobId, ids })} />}
            {showResultFamily && !isNativeBinderGeneration(activeJob) && <BinderResultComparison key={`comparison-${selectedJobId}`}
                jobId={selectedJobId} jobIds={comparison?.jobId === selectedJobId ? comparison.ids : undefined}
                // An untouched empty table is not a command to erase the comparison's saved selection.
                selectedDesignIds={selectedDesignIds.length || (designSelection.jobId === selectedJobId && designSelection.changed) ? selectedDesignIds : undefined}
                selectedNativeSources={selectedNativeSources.length || (nativeSelection.jobId === selectedJobId && nativeSelection.changed) ? selectedNativeSources : undefined}
                candidateDocuments={Object.keys(selectedCandidateDocuments).length || (designSelection.jobId === selectedJobId && designSelection.changed) || (nativeSelection.jobId === selectedJobId && nativeSelection.changed) ? selectedCandidateDocuments : undefined}
                launchContextId={destinationLaunchContextId} />}

            {activeJob?.sequence_design && !isNativeBinderGeneration(activeJob) && (
                <ProteinDesignPanel title="Sequence design" description="Generation results remain unchanged. Each follow-on opens in its model’s native result view.">
                    <CandidateRoundProgress key={`sequence-${activeJob.id}`} jobId={activeJob.id} kind="sequence" />
                </ProteinDesignPanel>
            )}
            {activeJob && activeJob.model_id === 'template_antibody_denovo' && (
                <BinderPredictionEvidence jobId={selectedDesign?.job_id || selectedJobId} sourceDesignId={selectedDesign?.job_id ? selectedDesign.id : undefined} launchContextId={destinationLaunchContextId} />
            )}
            {activeJob && ((activeJob.model_id === 'esmfold2' && activeJob.mode === 'blind_pose')
                || (activeJob.model_id === 'ligandmpnn' && activeJob.mode === 'interface_context')) &&
                <BlindPoseSelectedControls key={activeJob.id} sourceJobId={activeJob.id}
                    launchContextId={destinationLaunchContextId}
                        sourceModelId={activeJob.model_id} sourceParams={activeJob.params}
                    selectedDesignIds={selectedDesignIds} resultJob={activeJob} onOpenJob={handleSelectJob} />}
            {activeJob && (
                nativeSequenceResultKind(activeJob) ? (
                    <><NativeSequenceResults key={activeJob.id} job={activeJob} launchContextId={destinationLaunchContextId} />{selectedCandidateControls}</>
                ) : activeJob.model_id === 'bindcraft2' ? (
                    <>
                        <BindCraft2JobResults key={selectedJobId} jobId={selectedJobId} status={activeJob.status}
                            launchContextId={destinationLaunchContextId} selectedDesignId={requestedDesignId}
                            selectedDesignIds={selectedDesignIds} onSelectedDesignIdsChange={setSelectedDesignIds}
                            selectedNativeSources={selectedNativeSources} onSelectedNativeSourcesChange={setSelectedNativeSources}
                            artifactId={exactArtifactId} targetState={exactTargetState}
                            onInspectDocument={(row, document) => { const route = new URL(nativeCandidateRoute(selectedJobId, row.design_id ?? '', document, destinationLaunchContextId), window.location.origin);
                                if (!row.design_id) route.searchParams.delete('design_id');
                                if (row.candidate_key) route.searchParams.set('native_candidate', row.candidate_key);
                                const nativeScope = new URLSearchParams(window.location.search).get('native_scope');
                                if (nativeScope) route.searchParams.set('native_scope', nativeScope);
                                navigate(`${route.pathname}${route.search}`, { replace: true }); }} />
                        <SelectedCandidateOperations count={selectedDesignIds.length + selectedNativeSources.length}>{selectedCandidateControls}</SelectedCandidateOperations>
                    </>
                ) : isNativeBinderGeneration(activeJob) ? (
                    <>
                        <NativeBinderGenerationResults key={selectedJobId}
                            jobId={selectedJobId} status={activeJob.status}
                            launchContextId={destinationLaunchContextId}
                            selectedDesignId={requestedDesignId}
                            selectedDesignIds={selectedDesignIds}
                            onSelectedDesignIdsChange={setSelectedDesignIds}
                            selectedNativeSources={selectedNativeSources} onSelectedNativeSourcesChange={setSelectedNativeSources}
                            artifactId={exactArtifactId} targetState={exactTargetState}
                            onInspectDocument={(row, document) => {
                                const route = new URL(nativeCandidateRoute(selectedJobId, row.design_id ?? '', document, destinationLaunchContextId), window.location.origin);
                                if (!row.design_id) route.searchParams.delete('design_id');
                                if (row.candidate_key) route.searchParams.set('native_candidate', row.candidate_key);
                                const nativeScope = new URLSearchParams(window.location.search).get('native_scope');
                                if (nativeScope) route.searchParams.set('native_scope', nativeScope);
                                navigate(`${route.pathname}${route.search}`, { replace: true });
                            }} />
                        <div className="mt-3 grid gap-2 md:grid-cols-2">
                            {showResultFamily && <BinderResultComparison key={`comparison-${selectedJobId}`}
                                jobId={selectedJobId} jobIds={comparison?.jobId === selectedJobId ? comparison.ids : undefined}
                                selectedDesignIds={selectedDesignIds.length || (designSelection.jobId === selectedJobId && designSelection.changed) ? selectedDesignIds : undefined}
                                selectedNativeSources={selectedNativeSources.length || (nativeSelection.jobId === selectedJobId && nativeSelection.changed) ? selectedNativeSources : undefined}
                                candidateDocuments={Object.keys(selectedCandidateDocuments).length || (designSelection.jobId === selectedJobId && designSelection.changed) || (nativeSelection.jobId === selectedJobId && nativeSelection.changed) ? selectedCandidateDocuments : undefined}
                                launchContextId={destinationLaunchContextId} />}
                            {activeJob?.sequence_design && (
                                <details className="rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                                    <summary className="cursor-pointer text-sm font-semibold text-slate-200">Sequence design</summary>
                                    <div className="mt-2"><ProteinDesignPanel title="Sequence design" description="Generation results remain unchanged. Each follow-on opens in its model’s native result view.">
                                        <CandidateRoundProgress key={`sequence-${activeJob.id}`} jobId={activeJob.id} kind="sequence" />
                                    </ProteinDesignPanel></div>
                                </details>
                            )}
                        </div>
                        <details className="mt-3 rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                            <summary className="cursor-pointer text-sm font-semibold text-slate-200">Selected candidate operations ({selectedDesignIds.length + selectedNativeSources.length})</summary>
                            <div className="mt-3">{selectedCandidateControls}</div>
                        </details>
                    </>
                ) : activeJob.model_id === 'molecular_dynamics' ? (
                    <MDResultsPane key={activeJob.id} jobId={activeJob.id} returnTo={typeof activeJob.params?.intent === 'object' && activeJob.params.intent !== null && 'return_to' in activeJob.params.intent && typeof activeJob.params.intent.return_to === 'string' ? activeJob.params.intent.return_to : undefined} />
                ) : designsError && !nativeResults ? (
                    <DataViewerQueryError
                        title="Results could not be loaded"
                        error={designsQueryError}
                        onRetry={() => { void refetchDesigns(); }}
                    />
                ) : (
                <>
                    {isPostRFantibodyReview && <p className="mb-3 text-sm text-slate-300">
                        Paused after RFantibody backbone generation.
                        {gateRawBackboneSummary?.total != null && <> Raw {gateRawBackboneSummary.total}.</>}
                        {(gateFilteredBackboneSummary?.total != null || gateCandidateBackboneSummary?.total != null) && <> Screened {gateFilteredBackboneSummary?.total ?? gateCandidateBackboneSummary?.total}.</>}
                        {' '}{availableReviewBackboneFamilyCount} backbone families.
                    </p>}

                    {clientDerivedResultsBlocked && (
                        <div role="alert" className="mb-4 rounded-lg border border-amber-500/50 bg-amber-500/10 px-4 py-3 text-sm text-amber-100">
                            {clientDerivedResultsPolicy.message}
                        </div>
                    )}

                    {['protenix', 'opendde', 'boltz2', 'boltz_cp_experimental', 'esmfold2'].includes(predictionModelId) && !exactArtifactId
                        ? <SelectedCandidateOperations key={`prediction-operations-${activeJob.id}`} count={selectedDesignIds.length + selectedNativeSources.length}>{selectedCandidateControls}</SelectedCandidateOperations>
                        : selectedCandidateControls}

                    {/* Tabs */}
                    <div className="flex gap-1 mb-6 border-b border-slate-800 pb-px overflow-x-auto">
                        {visibleReviewTabs.map(tab => (
                            <button
                                key={tab.id}
                                onClick={() => setActiveTab(tab.id)}
                                className={`px-5 py-2.5 text-sm font-medium rounded-t-lg transition-colors flex items-center gap-2 ${activeTab === tab.id
                                    ? 'bg-slate-800 text-white border-b-2 border-blue-500 -mb-px'
                                    : 'text-slate-400 hover:text-white hover:bg-slate-800/50'
                                    }`}
                            >
                                {tab.icon && <span className="opacity-70 text-xs uppercase tracking-wider">{tab.icon}</span>}
                                {tab.label}
                            </button>
                        ))}
                        <button
                            type="button"
                            data-testid="results-tab-populations"
                            onClick={() => openPopulationsView(populationRunId || undefined)}
                            className="ml-auto rounded-t-lg border px-4 py-2 text-sm font-medium transition-colors"
                            style={themedInsetStyle}
                        >
                            Populations
                        </button>
                    </div>
                        <ResultsPaginationBar />
                        <ReviewWorkingSetPanel />
                        <CdrIndelModal />
                        <ManualMutagenesisModal />
                        <ResultsTabContent
                            mdHandoffAvailable={mdHandoffAvailable}
                            mdHandoffButton={mdHandoffButton}
                        />
                    </>
                    )
                )}
        </>
    );
}
