import { Suspense } from 'react';
import { Link } from 'react-router-dom';
import { EXECUTION_TARGET_STORAGE_KEY } from '../../lib/api';
import { newJobExecutionPolicy } from '../../lib/executionPolicy';
import { nativeBinderDraft } from '../../lib/nativeBinderAuthoring';
import type { JsonObject } from '../../lib/projectManager';
import { sourceResultReturn } from '../../lib/sourceResultReturn';
import { DE_NOVO_TEMPLATE } from '../../components/deNovoWorkflowRoute';
import { ExecutionPolicyControl } from '../../components/ExecutionPolicyControl';
import { ExecutionTargetPicker } from '../../components/ExecutionTargetPicker';
import { FileBrowser } from '../../components/FileBrowser';
import { isDedicatedLauncherTemplate } from '../../components/jobSubmissionTemplateState.js';
import { ProjectTechnicalDetails, ProjectWorkflowSetupBanner } from '../../components/project-manager/ProjectWorkflowSetup';
import { SequenceContinuationWorkbenchHeader } from '../../components/SequenceContinuationWorkbenchHeader';
import { SequenceManagerModal } from '../../components/SequenceManagerModal';
import { TemplateManagerModal } from '../../components/TemplateManagerModal';
import { DedicatedTemplateSection } from './DedicatedTemplateSection';
import { GenericTemplateConfigSection } from './GenericTemplateConfigSection';
import { DEDICATED_TEMPLATES } from './jobSubmissionHelpers';
import { ManualModelConfigSection } from './ManualModelConfigSection';
import { PreparedStructureConfirmView } from './PreparedStructureConfirmView';
import { ProjectJobCardBar } from './ProjectJobCardBar';
import { TemplateChooserLanding } from './TemplateCardGrid';
import { useJobSubmissionState } from './useJobSubmissionState';

export function JobSubmission() {
    const state = useJobSubmissionState();
    const {
        searchParams,
        projectSetup,
        projectCard,
        projectDraftValues,
        projectActionError,
        setProjectActionError,
        projectActionBusy,
        setProjectActionBusy,
        mdHandoff,
        operationProject,
        operationSetup,
        standaloneMdOperation,
        durableMdDetour,
        launchContextId,
        launchContextQuery,
        hasValidStructureContinuation,
        hasValidSequenceContinuation,
        continuationRouteError,
        continuationDestination,
        continuationKey,
        appliedContinuation,
        continuationQuery,
        prepareDeNovoDraft,
        isPreparedStructureFamily,
        preparedStructureScheduler,
        workflowTemplateCards,
        experimentalTemplateCards,
        templateDetail,
        models,
        isNativeBinderGeneration,
        selectedNativeModelQuery,
        selectedModel,
        isTemplateMode,
        templateManagerParams,
        isReady,
        launchBlockedReason,
        workflowRequest,
        buildWorkflowRequest,
        initialReturnPolicy,
        wizardMode,
        setWizardMode,
        selectedTemplateId,
        setSelectedTemplateId,
        selectedModelId,
        setSelectedModelId,
        selectedModeId,
        setSelectedModeId,
        jobName,
        setJobName,
        params,
        showFileBrowser,
        setShowFileBrowser,
        showSequenceManager,
        setShowSequenceManager,
        showTemplateManager,
        setShowTemplateManager,
        sequenceToSave,
        setSequenceToSave,
        activeSequenceField,
        setClonedValues,
        binderDraftRef,
        binderNativeDrafts,
        hydratedProjectSetup,
        templateManagerContext,
        setTemplateManagerContext,
        pendingCmClone,
        isSequenceContinuation,
        sequencePreparationError,
        openTemplateManager,
        handleDedicatedTemplateBack,
        routeUserTemplate,
        submitMutation,
        sequenceDraft,
        switchSequenceModel,
        updateParam,
        handleSubmit,
        showMainHeader,
        isChooserLanding,
        savedTemplatesQuery,
    } = state;

    if (continuationRouteError) {
        return <div role="alert" className="min-h-screen bg-[var(--bg-primary)] p-6 text-red-400">{continuationRouteError}</div>;
    }
    if (projectSetup.active && (projectSetup.isLoading || (projectSetup.setup && hydratedProjectSetup.current !== `${projectSetup.setup.project_id}:${projectSetup.setup.setup_context_id}`))) {
        return <div className="min-h-screen bg-[var(--bg-primary)] p-6 text-[var(--text-primary)]">Loading Project workflow setup…</div>;
    }
    if (projectSetup.active && (projectSetup.error || !projectSetup.setup)) {
        return <div role="alert" className="min-h-screen bg-[var(--bg-primary)] p-6 text-red-400">Project workflow setup is unavailable or invalid.</div>;
    }
    if (projectCard.isEditMode && (projectCard.isLoading || (projectCard.card && projectCard.hydratedIdentityRef.current !== projectCard.identity))) {
        return <div role="status" className="min-h-screen bg-[var(--bg-primary)] p-6 text-[var(--text-primary)]">Loading Project job card...</div>;
    }
    if (projectCard.isEditMode && (projectCard.error || !projectCard.card)) {
        return <div role="alert" className="min-h-screen bg-[var(--bg-primary)] p-6 text-red-400">Project job card is unavailable or invalid.</div>;
    }
    if (continuationDestination !== 'sequence' && hasValidStructureContinuation && (continuationQuery.isLoading || (continuationQuery.data && appliedContinuation.current !== continuationKey))) {
        return <p role="status">Preparing selected structure for the editor…</p>;
    }
    if (continuationDestination !== 'sequence' && hasValidStructureContinuation && continuationQuery.isError) {
        return <p role="alert">{String(continuationQuery.error)}</p>;
    }
    if (hasValidSequenceContinuation && appliedContinuation.current !== continuationKey) {
        return <p role="status">Preparing selected sequence for structure prediction…</p>;
    }
    if (preparedStructureScheduler && !projectSetup.active && !projectCard.active) {
        return <PreparedStructureConfirmView state={state} />;
    }
    if (launchContextId && launchContextQuery.isLoading) {
        return <div className="min-h-screen bg-[var(--bg-primary)] p-6 text-[var(--text-primary)]"><main className="mx-auto max-w-3xl rounded-2xl border border-[var(--accent-primary)]/40 bg-[var(--bg-secondary)] p-5">Resolving immutable Project launch authority…</main></div>;
    }
    if (launchContextId && launchContextQuery.isError) {
        return <div className="min-h-screen bg-[var(--bg-primary)] p-6 text-[var(--text-primary)]"><main role="alert" className="mx-auto max-w-3xl rounded-2xl border border-red-500/40 bg-red-950/40 p-5">Project launch is blocked because the launch context is invalid, expired, claimed, or unavailable.</main></div>;
    }
    if (isPreparedStructureFamily) {
        return <div className="min-h-screen bg-[var(--bg-primary)] p-6 text-[var(--text-primary)]"><main role="alert" className="mx-auto max-w-3xl rounded-2xl border border-red-500/40 bg-red-950/40 p-5">Project launch is blocked because the prepared Boltz-2/Protenix scheduler authority is incomplete or is not reserved by a Project Run Group.</main></div>;
    }
    if ((standaloneMdOperation || (operationProject && operationSetup)) && durableMdDetour.isPending) {
        return <p>Loading saved MD operation…</p>;
    }
    if (durableMdDetour.error) {
        return <p role="alert">{String(durableMdDetour.error)}</p>;
    }
    if (pendingCmClone) {
        return <div role="status" className="min-h-screen bg-[var(--bg-primary)] p-6 text-[var(--text-primary)]">Loading cloned conformational-mapping request…</div>;
    }

    const browserDefaultPolicy = newJobExecutionPolicy().remote_result_policy;
    const savedTemplates = savedTemplatesQuery.data ?? [];
    const isDedicatedSelected = Boolean(selectedTemplateId && DEDICATED_TEMPLATES.includes(selectedTemplateId));

    const resolveProjectActionPayload = async (): Promise<JsonObject> => {
        if (selectedTemplateId === DE_NOVO_TEMPLATE) return (await prepareDeNovoDraft()) as unknown as JsonObject;
        if (isSequenceContinuation) return sequenceDraft() as JsonObject;
        if (selectedModelId === 'protonpottsmpnn') {
            return { ...projectDraftValues, execution_target_id: sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) || null } as JsonObject;
        }
        return projectDraftValues as JsonObject;
    };

    return (
        <Suspense fallback={<p role="status">Loading selected editor…</p>}>
            <div className="min-h-screen px-4 py-5 sm:px-6">
                <div className={`${selectedTemplateId === 'protein_modification_experimental' ? 'max-w-none' : 'max-w-[2240px]'} mx-auto w-full`}>
                    {!isSequenceContinuation && sourceResultReturn(searchParams.get('return_to')) && (
                        <button type="button" onClick={handleDedicatedTemplateBack} className="mb-3 rounded-lg border border-[var(--border-color)] bg-[var(--bg-tertiary)] px-3 py-2 text-sm font-medium text-[var(--text-primary)] transition-colors hover:border-[var(--accent-primary)]">
                            Back to selected result
                        </button>
                    )}
                    {isSequenceContinuation && (
                        <SequenceContinuationWorkbenchHeader
                            selectedModelId={selectedModelId ?? 'proteinmpnn'}
                            selectedModeId={selectedModeId ?? 'design'}
                            onSelectModelMode={(model, mode) => switchSequenceModel(model, mode)}
                            sourceStructure={params.source_structure}
                            chains={Array.isArray(params._continuation_chains) ? params._continuation_chains : undefined}
                            designChain={
                                selectedModelId === 'ligandmpnn' ? params.designed_chains
                                    : selectedModelId === 'protonpottsmpnn' ? params.binder_chain
                                        : selectedModelId === 'caliby_binder' ? params.binder_chains
                                            : selectedModelId === 'caliby_experimental' ? undefined
                                                : (params.design_chain ?? params.chains_to_design)
                            }
                            targetChain={
                                selectedModelId === 'ligandmpnn' ? params.fixed_chains
                                    : selectedModelId === 'caliby_binder' ? params.target_chains
                                        : (selectedModelId === 'protonpottsmpnn' || selectedModelId === 'caliby_experimental') ? undefined
                                            : params.target_chain
                            }
                            onBack={sourceResultReturn(searchParams.get('return_to')) ? handleDedicatedTemplateBack : undefined}
                        />
                    )}
                    {isSequenceContinuation && (sequencePreparationError || continuationQuery.error) && (
                        <p role="alert">{sequencePreparationError || String(continuationQuery.error)}</p>
                    )}
                    {projectSetup.setup && (
                        <>
                            <ProjectWorkflowSetupBanner setup={projectSetup.setup} />
                            <section className="mb-4 mt-4 flex flex-wrap items-center gap-2 rounded-xl border border-blue-500/30 bg-blue-950/20 p-3">
                                <button
                                    type="button"
                                    className="rounded-lg border border-blue-400 px-3 py-2 text-xs font-semibold text-blue-200"
                                    disabled={projectActionBusy}
                                    onClick={async () => {
                                        setProjectActionBusy(true);
                                        setProjectActionError(null);
                                        try {
                                            await projectSetup.saveDraft(await resolveProjectActionPayload());
                                        } catch (error) {
                                            setProjectActionError(error instanceof Error ? error.message : String(error));
                                        } finally {
                                            setProjectActionBusy(false);
                                        }
                                    }}
                                >
                                    Save draft
                                </button>
                                {selectedTemplateId === 'binder_design' ? (
                                    <span className="text-xs text-blue-200">Launch with the native editor below; this Project remains the destination.</span>
                                ) : (
                                    <button
                                        type="button"
                                        className="rounded-lg bg-blue-500 px-3 py-2 text-xs font-semibold text-white"
                                        disabled={projectActionBusy || (isNativeBinderGeneration && !isReady)}
                                        onClick={async () => {
                                            if (isNativeBinderGeneration) { handleSubmit(); return; }
                                            setProjectActionBusy(true);
                                            setProjectActionError(null);
                                            try {
                                                await projectSetup.startRun(await resolveProjectActionPayload());
                                            } catch (error) {
                                                setProjectActionError(error instanceof Error ? error.message : String(error));
                                            } finally {
                                                setProjectActionBusy(false);
                                            }
                                        }}
                                    >
                                        Start run
                                    </button>
                                )}
                                {projectActionError && <p role="alert">{projectActionError}</p>}
                                <ProjectTechnicalDetails setup={projectSetup.setup} />
                            </section>
                        </>
                    )}
                    {projectCard.active && projectCard.projectId && (
                        <ProjectJobCardBar
                            projectId={projectCard.projectId}
                            projectName={projectCard.projectName}
                            isCreateMode={projectCard.isCreateMode}
                            effectiveState={projectCard.card?.effective_state ?? null}
                            cardName={projectCard.cardName}
                            onCardNameChange={(nextName) => {
                                projectCard.updateCardName(nextName);
                                setJobName(nextName);
                            }}
                            experimentId={projectCard.experimentId}
                            experiments={projectCard.experiments}
                            onExperimentChange={projectCard.updateExperimentId}
                            canSave={Boolean(selectedTemplateId || (wizardMode === 'manual' && selectedModelId) || projectCard.card)}
                            saving={projectCard.saving}
                            saveConfirmation={projectCard.saveConfirmation}
                            saveError={projectCard.saveError}
                            onSave={async (targetState) => {
                                const rawDraft = await resolveProjectActionPayload();
                                const liveWorkflowRequest = !isDedicatedSelected ? buildWorkflowRequest() : null;
                                await projectCard.saveCard(targetState, {
                                    draft: rawDraft as Record<string, unknown>,
                                    wizardMode,
                                    selectedTemplateId,
                                    selectedModelId,
                                    selectedModeId,
                                    jobName,
                                    params,
                                    workflowRequest: liveWorkflowRequest,
                                });
                            }}
                        />
                    )}
                    {!isChooserLanding && !isNativeBinderGeneration && !(isTemplateMode && isDedicatedSelected) && (
                        <ExecutionTargetPicker workflowRequest={workflowRequest} />
                    )}
                    {!isChooserLanding && !isNativeBinderGeneration && selectedTemplateId !== DE_NOVO_TEMPLATE && selectedTemplateId !== 'binder_design' && (
                        <ExecutionPolicyControl initialPolicy={initialReturnPolicy} />
                    )}
                    {launchContextId && (
                        <aside className="mb-4 rounded-lg border border-blue-500/40 bg-blue-950/40 px-4 py-3 text-sm text-blue-100" aria-label="Project launch destination">
                            {launchContextQuery.isLoading && 'Resolving Project launch destination…'}
                            {launchContextQuery.isError && 'Project launch destination is invalid, expired, claimed, or unavailable.'}
                            {launchContextQuery.data && (
                                <>
                                    <div className="font-semibold">Verified Project launch destination</div>
                                    <div className="mt-1 font-mono text-xs">
                                        Project {launchContextQuery.data.project_id} · Global Experiment {launchContextQuery.data.global_experiment_id} · Domain Experiment {launchContextQuery.data.domain_experiment_id}
                                    </div>
                                </>
                            )}
                        </aside>
                    )}
                    {mdHandoff.error && (
                        <aside role="alert" className="mb-4 rounded-lg border border-red-500/40 bg-red-950/40 px-4 py-3 text-sm text-red-100">
                            {mdHandoff.error}
                        </aside>
                    )}

                    {showMainHeader && (
                        <header className="mb-4 flex flex-wrap items-center justify-between gap-3">
                            <div className="flex min-w-0 items-center gap-3.5">
                                <Link
                                    to="/"
                                    className="inline-flex items-center whitespace-nowrap rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)]/80 px-3 py-1.5 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:border-[var(--border-secondary)] hover:text-[var(--text-primary)]"
                                >
                                    &larr; Dashboard
                                </Link>
                                <div className="min-w-0">
                                    <h1 className="text-2xl font-bold tracking-tight text-[var(--text-primary)]">New Experiment</h1>
                                    <p className="mt-0.5 text-sm text-[var(--text-secondary)]">
                                        Choose a workflow to configure inputs and launch a job.
                                    </p>
                                </div>
                            </div>
                            <div className="flex flex-wrap items-center gap-2.5">
                                <div
                                    className="inline-flex items-center gap-0.5 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)]/75 p-0.5 text-xs font-semibold"
                                    role="group"
                                    aria-label="Launcher mode"
                                >
                                    <button
                                        type="button"
                                        data-count={workflowTemplateCards.length}
                                        onClick={() => {
                                            setWizardMode('templates');
                                            setSelectedModelId(null);
                                            setSelectedModeId(null);
                                            setSelectedTemplateId(null);
                                            setClonedValues(undefined);
                                        }}
                                        className={`inline-flex items-center whitespace-nowrap rounded-md px-3 py-1.5 transition-colors after:ml-1.5 after:rounded-full after:bg-[var(--accent-primary)]/20 after:px-1.5 after:py-0.5 after:text-[11px] after:tabular-nums after:text-[var(--text-primary)] after:content-[attr(data-count)] ${wizardMode === 'templates'
                                            ? 'bg-[var(--accent-primary)]/18 text-[#a9c2ff] ring-1 ring-inset ring-[var(--accent-primary)]/45'
                                            : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                                        }`}
                                    >
                                        Workflows
                                    </button>
                                    <button
                                        type="button"
                                        data-count={experimentalTemplateCards.length}
                                        onClick={() => {
                                            setWizardMode('experimental');
                                            setSelectedModelId(null);
                                            setSelectedModeId(null);
                                            setSelectedTemplateId(null);
                                            setClonedValues(undefined);
                                        }}
                                        className={`inline-flex items-center whitespace-nowrap rounded-md px-3 py-1.5 transition-colors after:ml-1.5 after:rounded-full after:bg-slate-400/15 after:px-1.5 after:py-0.5 after:text-[11px] after:tabular-nums after:text-[var(--text-secondary)] after:content-[attr(data-count)] ${wizardMode === 'experimental'
                                            ? 'bg-orange-500/15 text-orange-200 ring-1 ring-inset ring-orange-400/45'
                                            : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                                        }`}
                                    >
                                        Experimental
                                    </button>
                                </div>
                                {isChooserLanding && (
                                    <button
                                        type="button"
                                        data-count={!savedTemplatesQuery.isLoading ? savedTemplates.length : undefined}
                                        onClick={() => openTemplateManager({})}
                                        className={`inline-flex items-center whitespace-nowrap rounded-lg border border-[var(--border-secondary)] bg-[var(--bg-secondary)] px-3 py-1.5 text-xs font-semibold text-[var(--text-primary)] transition-colors hover:bg-[var(--bg-tertiary)] ${!savedTemplatesQuery.isLoading
                                            ? 'after:ml-1.5 after:rounded-full after:bg-slate-400/15 after:px-1.5 after:py-0.5 after:text-[11px] after:tabular-nums after:text-[var(--text-secondary)] after:content-[attr(data-count)]'
                                            : ''}`}
                                    >
                                        Template Manager
                                    </button>
                                )}
                            </div>
                        </header>
                    )}

                    {isChooserLanding && !isNativeBinderGeneration && (
                        <div
                            aria-label="Execution defaults"
                            className="mb-5 flex flex-wrap items-center justify-between gap-4 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-secondary)]/92 px-4 py-2.5"
                        >
                            <ExecutionTargetPicker compact workflowRequest={workflowRequest} />
                            <div className="hidden h-6 w-px bg-[var(--border-primary)] xl:block" aria-hidden="true" />
                            <ExecutionPolicyControl compact initialPolicy={initialReturnPolicy} />
                        </div>
                    )}

                    <main className="w-full space-y-6">
                        {wizardMode === 'manual' && selectedModelId && (!selectedModel || selectedNativeModelQuery.isError) && (
                            <div role={selectedNativeModelQuery.isError ? 'alert' : 'status'}>
                                {selectedNativeModelQuery.isError
                                    ? (selectedModel ? 'Selected model settings refresh failed. Retaining last successful settings.' : 'Selected model settings unavailable.')
                                    : `Loading ${models.find((model: UntypedApiValue) => model.id === selectedModelId)?.name ?? selectedModelId} settings…`}
                                {selectedNativeModelQuery.isError && (
                                    <button type="button" onClick={() => void selectedNativeModelQuery.refetch()}>Retry model settings</button>
                                )}
                            </div>
                        )}
                        <section>
                            {isTemplateMode && (
                                <div className="space-y-4">
                                    {isDedicatedSelected ? (
                                        <DedicatedTemplateSection state={state} />
                                    ) : (
                                        <TemplateChooserLanding
                                            state={state}
                                            browserDefaultPolicy={browserDefaultPolicy}
                                            savedTemplates={savedTemplates}
                                        />
                                    )}
                                </div>
                            )}
                        </section>
                        {selectedTemplateId === 'binder_design' && <ExecutionPolicyControl initialPolicy={initialReturnPolicy} />}

                        <GenericTemplateConfigSection state={state} />
                        <ManualModelConfigSection state={state} />

                        {isNativeBinderGeneration && (
                            <section aria-label="Native binder execution settings" className="space-y-4">
                                <ExecutionTargetPicker workflowRequest={workflowRequest} />
                                <ExecutionPolicyControl initialPolicy={initialReturnPolicy} />
                            </section>
                        )}

                        {!isDedicatedLauncherTemplate(selectedTemplateId) && !isChooserLanding && (
                            <div className="flex justify-end gap-3 pt-4 pb-12">
                                {(isTemplateMode || (wizardMode === 'manual' && selectedModelId)) && (
                                    <button
                                        onClick={() => openTemplateManager({
                                            currentParams: isNativeBinderGeneration
                                                ? {
                                                    ...nativeBinderDraft(templateManagerParams, jobName),
                                                    execution_target_id: sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) || null,
                                                    native_generation_authoring: true,
                                                    binder_workflow_draft: binderDraftRef.current,
                                                    binder_native_drafts: { ...binderNativeDrafts.current, [`${selectedModelId}:${selectedModeId}`]: nativeBinderDraft(params, jobName) },
                                                }
                                                : templateManagerParams,
                                            currentModelId: selectedModelId || templateDetail?.preset_params?.template_model_id || undefined,
                                            currentMode: selectedModeId || templateDetail?.preset_params?.template_mode_id || undefined,
                                            baseTemplateId: selectedTemplateId || undefined,
                                        })}
                                        className="inline-flex min-w-[12rem] items-center justify-center rounded-xl border border-slate-600 bg-slate-900/60 px-6 py-3.5 text-sm font-semibold text-slate-100 transition-all hover:bg-slate-800"
                                    >
                                        Template Manager
                                    </button>
                                )}
                                <button
                                    onClick={handleSubmit}
                                    disabled={!isReady || submitMutation.isPending}
                                    title={!isReady ? launchBlockedReason : undefined}
                                    className={`inline-flex min-w-[12rem] items-center justify-center rounded-xl border px-6 py-3.5 text-sm font-semibold transition-all ${isReady
                                        ? 'border-blue-500/40 bg-blue-500/15 text-blue-200 hover:bg-blue-500/20'
                                        : 'border-slate-700 bg-slate-900/60 text-slate-500 cursor-not-allowed'
                                    }`}
                                >
                                    {submitMutation.isPending ? 'Launching Job...' : 'Launch Experiment'}
                                </button>
                                {!isReady && launchBlockedReason && selectedTemplateId && (
                                    <div className="self-center text-xs text-slate-500">{launchBlockedReason}</div>
                                )}
                            </div>
                        )}
                    </main>
                </div>

                {showFileBrowser && (
                    <FileBrowser
                        onSelect={(path) => {
                            updateParam(showFileBrowser, path);
                            setShowFileBrowser(null);
                        }}
                        onCancel={() => setShowFileBrowser(null)}
                    />
                )}

                <SequenceManagerModal
                    isOpen={showSequenceManager}
                    onClose={() => {
                        setShowSequenceManager(false);
                        setSequenceToSave(null);
                    }}
                    onSelect={(seq) => {
                        updateParam(activeSequenceField, seq.sequence);
                        if (seq.name && activeSequenceField === 'sequence') updateParam('sequence_name', seq.name);
                    }}
                    initialSequence={sequenceToSave?.sequence || ''}
                    initialName={sequenceToSave?.name || ''}
                />

                <TemplateManagerModal
                    isOpen={showTemplateManager}
                    onClose={() => {
                        setShowTemplateManager(false);
                        setTemplateManagerContext({});
                    }}
                    onSelect={routeUserTemplate}
                    currentParams={templateManagerContext.currentParams}
                    currentModelId={templateManagerContext.currentModelId}
                    currentMode={templateManagerContext.currentMode}
                    baseTemplateId={templateManagerContext.baseTemplateId}
                />
            </div>
        </Suspense>
    );
}
