import { lazy } from 'react';
import { binderAuthoringKey, writeBinderAuthoringSession } from '../../lib/binderAuthoringSession';
import { DeNovoDraftPreparationContext } from '../../lib/deNovoDocumentCapture';
import { ExecutionPolicyControl } from '../../components/ExecutionPolicyControl';
import { getDedicatedTemplateInitialValues } from '../../components/jobSubmissionTemplateState.js';
import { buildBinderNativeRouteDestination } from './jobSubmissionRouting';
import type { JobSubmissionState } from './useJobSubmissionState';

const BindCraft2LifecycleDraft = lazy(() => import('../../components/BindCraft2Campaign').then((m) => ({ default: m.BindCraft2LifecycleDraft })));
const AntibodyDenovoTemplate = lazy(() => import('../../components/AntibodyDenovoTemplate').then((m) => ({ default: m.AntibodyDenovoTemplate })));
const StructurePredictionTemplate = lazy(() => import('../../components/StructurePredictionTemplate').then((m) => ({ default: m.StructurePredictionTemplate })));
const ProteinModificationTemplate = lazy(() => import('../../components/ProteinModificationTemplate').then((m) => ({ default: m.ProteinModificationTemplate })));
const MolecularDynamicsTemplate = lazy(() => import('../../components/MolecularDynamicsTemplate').then((m) => ({ default: m.MolecularDynamicsTemplate })));
const ConformationalMappingLauncher = lazy(() => import('../../components/conformationalMapping/ConformationalMappingLauncher').then((m) => ({ default: m.ConformationalMappingLauncher })));

interface DedicatedTemplateSectionProps {
    state: JobSubmissionState;
}

export function DedicatedTemplateSection({ state }: DedicatedTemplateSectionProps) {
    const {
        selectedTemplateId,
        clonedValues,
        dedicatedTemplateVersion,
        handleDedicatedTemplateBack,
        binderDraftRef,
        projectSetup,
        projectCard,
        setProjectDraftValues,
        submitBinderRequest,
        binderInitialDraft,
        setBinderInitialDraft,
        engineChooserOpen,
        routeUserTemplate,
        location,
        binderNativeDrafts,
        setClonedValues,
        setParams,
        setJobName,
        setWizardMode,
        setSelectedTemplateId,
        setSelectedModelId,
        setSelectedModeId,
        durableMdDetour,
        mdHandoff,
        searchParams,
        navigate,
        openTemplateManager,
        legacyMutagenesisRoute,
        deNovoPreparation,
        deNovoCaptureError,
        launchContextId,
        deNovoInitialValues,
        deNovoNavigationState,
        navigateDeNovo,
        reportDeNovoDraft,
        initialReturnPolicy,
        molecularDynamicsInitialValues,
        templateDetail,
    } = state;

    const projectDraftActive = projectSetup.active || projectCard.active;

    if (selectedTemplateId === 'binder_design' && clonedValues?.model_id === 'bindcraft2' && clonedValues.mode && clonedValues.mode !== 'campaign') {
        return (
            <BindCraft2LifecycleDraft
                key={`bc2-action:${dedicatedTemplateVersion}:${clonedValues.mode}`}
                initialValues={clonedValues}
                onBack={handleDedicatedTemplateBack}
                onDraftChange={(draft) => {
                    binderDraftRef.current = draft;
                    if (projectDraftActive) setProjectDraftValues(draft);
                }}
                onSubmitRequest={submitBinderRequest}
            />
        );
    }

    if (selectedTemplateId === 'binder_design') {
        return (
            <AntibodyDenovoTemplate
                key={`binder_design:${dedicatedTemplateVersion}`}
                onBack={handleDedicatedTemplateBack}
                initialValues={clonedValues}
                initialDraft={binderInitialDraft}
                initialEngineChooserOpen={engineChooserOpen}
                onLoadTemplate={routeUserTemplate}
                onSubmitRequest={submitBinderRequest}
                onDraftChange={(draft) => {
                    binderDraftRef.current = draft;
                    if (!projectDraftActive) {
                        writeBinderAuthoringSession(sessionStorage, binderAuthoringKey(location.search), { ...draft, binder_native_drafts: binderNativeDrafts.current });
                    }
                    if (projectDraftActive) {
                        setProjectDraftValues({ ...draft, binder_native_drafts: binderNativeDrafts.current });
                    }
                }}
                onOpenNativeRoute={(route) => {
                    setBinderInitialDraft(binderDraftRef.current);
                    const destination = buildBinderNativeRouteDestination(route, binderDraftRef.current, binderNativeDrafts.current);
                    setClonedValues(destination);
                    setParams(destination);
                    if (typeof destination.job_name === 'string') setJobName(destination.job_name);
                    if ('templateId' in route) {
                        setWizardMode('experimental');
                        setSelectedTemplateId(route.templateId);
                    } else {
                        setWizardMode('manual');
                        setSelectedTemplateId(null);
                        setSelectedModelId(route.modelId);
                        setSelectedModeId(route.mode);
                    }
                }}
            />
        );
    }

    if (selectedTemplateId === 'structure_prediction') {
        return (
            <StructurePredictionTemplate
                key={`${selectedTemplateId}:${dedicatedTemplateVersion}`}
                onBack={durableMdDetour.data && mdHandoff.route?.draftId ? () => {
                    const back = new URLSearchParams(searchParams);
                    back.set('template', 'molecular_dynamics');
                    back.delete('source_sequence_id');
                    back.delete('return_template');
                    navigate(`/submit?${back}`);
                } : handleDedicatedTemplateBack}
                onOpenTemplateManager={openTemplateManager}
                initialValues={durableMdDetour.data
                    ? { ...durableMdDetour.data.composition, md_exact_sequence: durableMdDetour.data.composition.sequence }
                    : (clonedValues ?? (legacyMutagenesisRoute ? { open_mutagenesis_panel: true } : undefined))}
                onDraftChange={projectDraftActive ? setProjectDraftValues : undefined}
                sourceSequenceId={durableMdDetour.data ? null : mdHandoff.route?.sourceSequenceId ?? null}
                mdDraftId={mdHandoff.route?.draftId ?? null}
                returnTemplate={mdHandoff.route?.returnTemplate ?? null}
            />
        );
    }

    if (selectedTemplateId === 'protein_modification_experimental') {
        return (
            <DeNovoDraftPreparationContext.Provider value={deNovoPreparation}>
                {deNovoCaptureError && <p role="alert">{deNovoCaptureError}</p>}
                <ProteinModificationTemplate
                    launchContextId={launchContextId}
                    key={`de-novo:${dedicatedTemplateVersion}`}
                    onBack={handleDedicatedTemplateBack}
                    initialValues={deNovoInitialValues}
                    navigationState={deNovoNavigationState}
                    onNavigationChange={navigateDeNovo}
                    onOpenTemplateManager={openTemplateManager}
                    onDraftChange={reportDeNovoDraft}
                    runDetails={(
                        <details className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
                            <summary className="cursor-pointer text-sm text-[var(--text-secondary)]">Transfer policy</summary>
                            <ExecutionPolicyControl initialPolicy={initialReturnPolicy} />
                        </details>
                    )}
                />
            </DeNovoDraftPreparationContext.Provider>
        );
    }

    if (selectedTemplateId === 'molecular_dynamics') {
        return (
            <MolecularDynamicsTemplate
                key={`molecular_dynamics:${dedicatedTemplateVersion}`}
                onBack={handleDedicatedTemplateBack}
                initialValues={molecularDynamicsInitialValues}
                onDraftChange={projectDraftActive ? setProjectDraftValues : undefined}
                launchContextId={launchContextId}
            />
        );
    }

    if (selectedTemplateId === 'conformational_mapping') {
        const isProjectCmDraft = projectDraftActive && Boolean(clonedValues && Object.keys(clonedValues).length > 0);
        const isCloneCmDraft = Boolean(clonedValues?._cmAuthoritative);
        const cmInitialValues = isProjectCmDraft || isCloneCmDraft
            ? (clonedValues as Record<string, unknown>)
            : {
                ...(getDedicatedTemplateInitialValues('conformational_mapping') || {}),
                ...(templateDetail?.preset_params || {}),
                ...(clonedValues || {}),
            };
        const cmInitialSource = isProjectCmDraft
            ? 'project'
            : isCloneCmDraft
                ? 'clone'
                : 'defaults';
        return (
            <ConformationalMappingLauncher
                key={`conformational_mapping:${dedicatedTemplateVersion}`}
                onBack={handleDedicatedTemplateBack}
                initialValues={cmInitialValues}
                initialValuesSource={cmInitialSource}
                onDraftChange={projectDraftActive ? setProjectDraftValues : undefined}
            />
        );
    }

    return null;
}
