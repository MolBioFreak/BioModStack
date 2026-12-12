import { FrustrationSource } from '../subjects/StructureEvidence';
import { Suspense } from 'react';
import { CheckpointReview } from '../../components/CheckpointReview';
import { nativeSequenceResultKind } from '../../components/NativeSequenceResults';
import { themedInsetStyle, themedSelectedStyle } from '../../components/ProteinDesignWorkflow';
import { isNativeBinderGeneration } from '../../lib/nativeBinderResults';
import { readBinderCandidateDocuments } from '../../lib/binderContinuation';
import {
    BinderSelectedControls,
    BlindPoseSelectedControls,
    ConformationalMappingViewer,
    FrustratometerResultsViewer,
} from './lazyComponents';
import { hasExplicitBinderTargetRoles } from './metricHelpers';
import { useResultsViewModel } from './hooks/useResultsViewModel';
import { ResultsViewContext } from './resultsViewContext';
import { ResultsHeaderBar } from './components/ResultsHeaderBar';
import { ResultsActiveJobBody } from './components/ResultsActiveJobBody';

export function ResultsViewer() {
    return <Suspense fallback={<p role="status">Loading Results view…</p>}><ResultsViewerContent /></Suspense>;
}

function ResultsViewerContent() {
    const vm = useResultsViewModel();
    const {
        navigate,
        location,
        returnParams,
        isPopulationsView,
        requestedDesignId,
        destinationLaunchContextId,
        exactArtifactId,
        exactTargetState,
        selectedDesignIds,
        setSelectedDesignIds,
        selectedNativeSources,
        setSelectedNativeSources,
        mdRoute,
        jobId,
        scopedModelId,
        usesGenericDesignWorkbench,
        resultModelHierarchy,
        setResultSurface,
        selectedDesign,
        designsLoading,
        selectedDesignError,
        selectedDesignLoading,
        activeJob,
        primaryResultModelId,
        frustratometerSurfaceAvailable,
        isAntibodyContext,
        handleSelectJob,
        jobsLoading,
        jobsError,
        routedJobLoading,
        routedJobError,
        resultSurface,
        openPipelineReorchestration,
    } = vm;

    const showDataHubLanding = !activeJob
        && !isPopulationsView
        && !jobsError
        && !routedJobError
        && !(jobsLoading || (jobId && routedJobLoading));
    const viewerShellClassName = showDataHubLanding
        ? 'mx-auto w-full max-w-[1180px]'
        : 'w-full';
    const resultModelSelector = <>
        {activeJob?.status === 'awaiting_input' && activeJob.awaiting_payload?.component_checkpoint && <CheckpointReview key={`${activeJob.id}:${activeJob.awaiting_payload.component_checkpoint.checkpoint_sha256}`} job={activeJob} launchContextId={destinationLaunchContextId} />}
        {activeJob && resultModelHierarchy.length > 1 ? (
        <nav aria-label="Workflow model results" className="flex flex-wrap gap-2 text-xs">
            {resultModelHierarchy.map((item) => <button
                key={item.modelId}
                type="button"
                aria-pressed={resultSurface === item.modelId}
                onClick={() => setResultSurface(item.modelId)}
                className="rounded-lg border px-3 py-1.5 font-semibold transition-colors"
                style={resultSurface === item.modelId ? themedSelectedStyle('var(--accent-primary)') : themedInsetStyle}
            >{item.label}</button>)}
        </nav>
    ) : null}</>;

    if (activeJob && activeJob.model_id !== 'conformational_mapping'
        && !designsLoading && new URLSearchParams(location.search).has('result_model')
        && !resultModelHierarchy.some(item => item.modelId === resultSurface)) {
        return <div role="alert">Requested model {resultSurface} is unavailable in this Job lineage. {resultModelSelector}</div>;
    }
    if (requestedDesignId && usesGenericDesignWorkbench && (selectedDesignError || (!selectedDesignLoading && !selectedDesign)
        || (scopedModelId && selectedDesign && selectedDesign.provenance?.producer_model_id !== scopedModelId))) {
        return <div role="alert">Requested Design {requestedDesignId} is unavailable in this Job lineage. No other candidate has been selected.</div>;
    }

    if (activeJob?.model_id === 'conformational_mapping' && !isPopulationsView) {
        if (!activeJob.conformational_mapping_request_id) {
            return <div
                role="alert"
                className="mx-auto mt-12 max-w-3xl rounded-xl border p-6"
                style={{
                    borderColor: 'color-mix(in srgb, var(--error) 45%, var(--border-primary))',
                    backgroundColor: 'color-mix(in srgb, var(--error) 12%, var(--bg-secondary))',
                    color: 'var(--error)',
                }}
            >
                Conformational Mapping request identity is unavailable for this job.
            </div>;
        }
        return <ConformationalMappingViewer requestId={activeJob.conformational_mapping_request_id} title={activeJob.name} job={activeJob} />;
    }
    if (activeJob && frustratometerSurfaceAvailable && resultSurface === 'pytorch_frustratometer' && !isPopulationsView) {
        return <div className="min-h-screen bg-[var(--bg-primary)] text-[var(--text-primary)]">
            <div className="mx-auto max-w-[1800px] px-6 pt-4">{resultModelSelector}</div>
            <div className="px-6"><FrustrationSource jobId={activeJob.id}/></div>
            <Suspense fallback={<div className="p-8 text-sm text-[var(--text-secondary)]">Loading Frustration Results...</div>}>
                <FrustratometerResultsViewer
                    key={activeJob.id}
                    job={activeJob}
                    onBack={activeJob.model_id === 'pytorch_frustratometer'
                        ? () => navigate('/results')
                        : () => setResultSurface(primaryResultModelId)}
                    backLabel={activeJob.model_id === 'pytorch_frustratometer' ? 'Jobs' : 'Workflow result'}
                    onOpenJob={handleSelectJob}
                />
            </Suspense>
        </div>;
    }

    const showResultFamily = !!activeJob && (
        ['bindcraft2', 'boltzgen', 'ppiflow', 'rfantibody', 'template_antibody_denovo', 'binder_refinement'].includes(activeJob.model_id)
        || !!nativeSequenceResultKind(activeJob)
        || isNativeBinderGeneration(activeJob)
        || !!(activeJob.lineage_root_job_id || activeJob.selection_source_job_id || activeJob.source_stage_job_id
            || activeJob.params?.lineage_root_job_id || activeJob.params?.iteration_source_root_job_id));
    const selectedCandidateDocuments = activeJob ? { ...readBinderCandidateDocuments(activeJob.id), ...(exactArtifactId && requestedDesignId ? { [requestedDesignId]: { artifact_id: exactArtifactId, ...(exactTargetState !== null ? { target_state: exactTargetState } : {}), ...(returnParams.get('model_number') !== null ? { model: Number(returnParams.get('model_number')) } : {}) } } : {}) } : {};
    const selectedCandidateControls = activeJob && <>
        <BinderSelectedControls key={`binder-${activeJob.id}`}
            sourceJobId={activeJob.id} selectedDesignIds={selectedDesignIds} selectedNativeSources={selectedNativeSources}
            operationScope={['rfd4_proteina', 'complexa'].includes(activeJob.model_id) || ['disco', 'laproteina'].includes(activeJob.params?.backend ?? activeJob.params?.generator) ? 'whole_composition' : undefined}
            projectDraftRef={returnParams.get('project_id') && returnParams.get('setup_context_id') ? { project_id: returnParams.get('project_id')!, setup_context_id: returnParams.get('setup_context_id')! } : undefined}
            launchContextId={destinationLaunchContextId}
            candidateDocuments={selectedCandidateDocuments}
            inspectDesignId={exactArtifactId ? requestedDesignId : undefined}
            onLegacyFullLoop={() => openPipelineReorchestration()}
            onClearSelection={() => { setSelectedDesignIds([]); setSelectedNativeSources([]); }}
            onOpenJob={handleSelectJob} />
        {selectedDesignIds.length > 0 && !((activeJob.model_id === 'esmfold2' && activeJob.mode === 'blind_pose')
            || (activeJob.model_id === 'ligandmpnn' && activeJob.mode === 'interface_context')) && <BlindPoseSelectedControls
            key={activeJob.id}
            sourceJobId={activeJob.id}
            launchContextId={destinationLaunchContextId}
            sourceModelId={activeJob.model_id}
            sourceParams={activeJob.params}
            selectedDesignIds={selectedDesignIds}
            resultJob={activeJob}
            onOpenJob={handleSelectJob}
        />}
    </>;

    const mdHandoffAvailable = Boolean(activeJob && selectedDesign && activeJob.status === 'completed'
        && activeJob.model_id !== 'bindcraft2' && !isNativeBinderGeneration(activeJob)
        && !isAntibodyContext && !hasExplicitBinderTargetRoles(activeJob)
        && !activeJob.mode.includes('binder') && !activeJob.model_id.includes('binder')
        && !['blind_pose', 'interface_context'].includes(activeJob.mode)
        && !activeJob.provenance?.binder_round_request && !activeJob.provenance?.binder_round_step);
    const mdHandoffButton = (primary = false) => activeJob && selectedDesign ? (
        <button
            key={`md-handoff-${activeJob.id}:${selectedDesign.id}`}
            type="button"
            data-md-design-id={selectedDesign.id}
            onClick={() => {
                if (!selectedDesign || !activeJob) return;
                // The MD wire accepts a document only with an artifact_id; a lone model number rides on the source.
                const selected = selectedCandidateDocuments[selectedDesign.id];
                const model = returnParams.get('model_number') ? Number(returnParams.get('model_number')) : undefined;
                const withDocument = Boolean(selected?.artifact_id);
                navigate(mdRoute({
                    kind: 'design', job_id: selectedDesign.job_id ?? activeJob.id, design_id: selectedDesign.id,
                    ...(withDocument ? { document: { ...selected, ...(model !== undefined ? { model } : {}) } } : {}),
                }, withDocument ? undefined : model));
            }}
            className={primary ? 'spw-button spw-primary' : 'rounded-lg border px-2 py-1 font-semibold transition-colors'}
            style={primary ? undefined : themedSelectedStyle('var(--accent-primary)')}
        >
            Use as MD starting structure
        </button>
    ) : null;

    // Keep the query/selection owner mounted while a lazy workspace loads.
    // Suspending above this owner reconnects its scope-reset effects on reveal.
    return (
        <ResultsViewContext.Provider value={vm}>
        <Suspense fallback={<p role="status">Loading Results workspace…</p>}>
        <div className={`min-h-screen bg-[var(--bg-primary)] text-[var(--text-primary)] ${showResultFamily ? 'bms-binder-results' : ''}`}>
            {/* Ambient themed background */}
            <div className="fixed inset-0 pointer-events-none">
                <div
                    className="absolute top-0 left-0 w-1/2 h-1/2 rounded-full blur-[150px]"
                    style={{ backgroundColor: 'color-mix(in srgb, var(--accent-primary) 6%, transparent)' }}
                />
                <div
                    className="absolute bottom-0 right-0 w-1/2 h-1/2 rounded-full blur-[150px]"
                    style={{ backgroundColor: 'color-mix(in srgb, var(--accent-secondary) 6%, transparent)' }}
                />
            </div>

            <div className={`relative z-10 px-3 sm:px-4 lg:px-5 xl:px-6 2xl:px-8 ${viewerShellClassName}`}>
                <ResultsHeaderBar
                    key={`header:${activeJob?.id ?? 'no-job'}`}
                    resultModelSelector={resultModelSelector}
                    mdHandoffAvailable={mdHandoffAvailable}
                    mdHandoffButton={mdHandoffButton}
                />
                <ResultsActiveJobBody
                    key={`body:${activeJob?.id ?? 'no-job'}`}
                    showDataHubLanding={showDataHubLanding}
                    showResultFamily={showResultFamily}
                    selectedCandidateDocuments={selectedCandidateDocuments}
                    selectedCandidateControls={selectedCandidateControls}
                    mdHandoffAvailable={mdHandoffAvailable}
                    mdHandoffButton={mdHandoffButton}
                />
            </div>
        </div>
        </Suspense>
        </ResultsViewContext.Provider>
    );
}

export default ResultsViewer;
