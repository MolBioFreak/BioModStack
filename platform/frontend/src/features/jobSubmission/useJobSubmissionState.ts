import { useCallback, useMemo, useRef, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { api, submitJob, type Job } from '../../lib/api';
import { binderEngineSearch } from '../../lib/binderShell';
import { stripBlobRefsForResubmission } from '../../lib/blobRefs';
import { deNovoAuthoringEnvelope } from '../../lib/deNovoAuthoring';
import { continuationRoleDefaults, nativeSequenceInput } from '../../lib/deNovoContinuation';
import { initialExecutionPolicy, normalizeResultPolicy } from '../../lib/executionPolicy';
import { cloneDefaultFrustratometerSettings, type FrustratometerSettings } from '../../lib/frustratometerApi';
import { submitNativeBinderRequest } from '../../lib/nativeBinderAuthoring';
import { getLaunchContext, type JsonObject } from '../../lib/projectManager';
import { sourceResultReturn } from '../../lib/sourceResultReturn';
import {
    DE_NOVO_ROUTE_KEYS,
    DE_NOVO_TEMPLATE,
    deNovoNavigation,
    isDeNovoModel,
} from '../../components/deNovoWorkflowRoute';
import { useLauncherSavedTemplates } from '../../components/JobLauncherQuickStart';
import {
    canonicalLauncherTemplateId,
    getDedicatedTemplateInitialValues,
    isDedicatedLauncherTemplate,
} from '../../components/jobSubmissionTemplateState.js';
import type { LigandEntry } from '../../components/LigandSelector';
import {
    applyParamUpdate,
    DEDICATED_TEMPLATES,
    omitBinderNativeDrafts,
    parseBc2DirectInitialValues,
    type TemplateManagerContext,
} from './jobSubmissionHelpers';
import { resolveConformationalMappingCloneData } from './cmCloneHydration';
import {
    applyClonedJobDataAction,
    routeUserTemplateAction,
    type JobSubmissionRoutingSetters,
    type WizardMode,
} from './jobSubmissionRouting';
import { useJobSubmissionCatalogAndConfig } from './useJobSubmissionCatalogAndConfig';
import { useJobSubmissionLaunchEffects } from './useJobSubmissionLaunchEffects';
import { useJobSubmissionSyncEffects } from './useJobSubmissionSyncEffects';

export function useJobSubmissionState() {
    const [initialReturnPolicy, setInitialReturnPolicy] = useState(initialExecutionPolicy);
    const launch = useJobSubmissionLaunchEffects();
    const {
        queryClient,
        navigate,
        searchParams,
        setSearchParams,
        projectSetup,
        projectCard,
        projectDraftValues,
        setProjectActionError,
        setProjectActionBusy,
        retainedBinderSession,
        mdHandoffInitialValues,
        launchContextId,
        bc2DirectEntry,
        bc2DirectMode,
        routeTemplateId,
        continuationSource,
        continuationDestination,
        continuationKey,
        appliedContinuation,
        deNovoDraftRef,
        deNovoRoute,
        navigateDeNovo,
        deNovoPreparation,
        setDeNovoCaptureError,
    } = launch;

    const [wizardMode, setWizardMode] = useState<WizardMode>(() =>
        searchParams.has('model') && !bc2DirectEntry && !isDeNovoModel(searchParams.get('model')) ? 'manual' : 'templates',
    );
    const [selectedTemplateId, setSelectedTemplateIdInternal] = useState<string | null>(routeTemplateId);
    const [engineChooserOpen, setEngineChooserOpen] = useState(false);
    const pendingTemplateRoute = useRef<string | null | undefined>(undefined);
    const setSelectedTemplateId = useCallback((id: string | null) => {
        const canonicalId = id === 'mutagenesis' ? 'structure_prediction' : canonicalLauncherTemplateId(id);
        pendingTemplateRoute.current = canonicalId;
        setSelectedTemplateIdInternal(canonicalId);
        setEngineChooserOpen(false);
        const next = new URLSearchParams(searchParams);
        if (canonicalId) next.set('template', canonicalId);
        else next.delete('template');
        next.delete('model');
        next.delete('mode');
        next.delete('engine');
        if (canonicalId !== DE_NOVO_TEMPLATE) DE_NOVO_ROUTE_KEYS.forEach((key) => next.delete(key));
        setSearchParams(next, { replace: true });
    }, [searchParams, setSearchParams]);

    const [selectedModelId, setSelectedModelId] = useState<string | null>(() => bc2DirectEntry ? null : searchParams.get('model'));
    const [selectedModeId, setSelectedModeId] = useState<string | null>(() => bc2DirectEntry ? null : searchParams.get('mode'));
    const [jobName, setJobName] = useState<string>(retainedBinderSession?.job_name ?? '');
    const [params, setParams] = useState<Record<string, UntypedApiValue>>({});
    const fampnnOverrides = params.fampnn_analysis_overrides;
    const setFampnnOverrides = (value: unknown) => setParams((previous) => ({ ...previous, fampnn_analysis_overrides: value }));

    const [explicitRunFrustratometer, setExplicitRunFrustratometer] = useState<boolean | undefined>(undefined);
    const [frustratometerSettings, setFrustratometerSettings] = useState<FrustratometerSettings>(() => cloneDefaultFrustratometerSettings());
    const [showFileBrowser, setShowFileBrowser] = useState<string | null>(null);
    const [showSequenceManager, setShowSequenceManager] = useState(false);
    const [showTemplateManager, setShowTemplateManager] = useState(false);
    const [sequenceToSave, setSequenceToSave] = useState<{ sequence: string; name?: string } | null>(null);
    const [activeSequenceField, setActiveSequenceField] = useState<string>('sequence');
    const [ligands, setLigands] = useState<LigandEntry[]>([]);
    const [showAdvanced, setShowAdvanced] = useState(false);
    const [clonedValues, setClonedValues] = useState<Record<string, UntypedApiValue> | undefined>(() =>
        retainedBinderSession ?? (bc2DirectEntry ? parseBc2DirectInitialValues(searchParams, bc2DirectMode) : undefined),
    );
    const binderDraftRef = useRef<Record<string, UntypedApiValue> | undefined>(retainedBinderSession?.binder_workflow_draft);
    const [binderInitialDraft, setBinderInitialDraft] = useState<Record<string, UntypedApiValue> | undefined>(undefined);
    const binderNativeDrafts = useRef<Record<string, Record<string, UntypedApiValue>>>(retainedBinderSession?.binder_native_drafts ?? {});
    const hydratedProjectSetup = useRef<string | null>(null);
    const [dedicatedTemplateVersion, setDedicatedTemplateVersion] = useState(0);
    const [templateManagerContext, setTemplateManagerContext] = useState<TemplateManagerContext>({});
    const [cloningJobId, setCloningJobId] = useState<string | null>(null);
    const [pendingCmClone, setPendingCmClone] = useState(false);
    const [sequencePreparationError, setSequencePreparationError] = useState<string | null>(null);

    const catalog = useJobSubmissionCatalogAndConfig({
        wizardMode,
        selectedTemplateId,
        selectedModelId,
        selectedModeId,
        jobName,
        params,
        ligands,
        explicitRunFrustratometer,
        frustratometerSettings,
        fampnnOverrides,
    });
    const { visibleApiTemplates, isNativeBinderGeneration, isReady, buildWorkflowRequest } = catalog;

    const deNovoInitialValues = useMemo(() => ({ ...deNovoRoute, ...clonedValues }), [deNovoRoute, clonedValues]);
    const molecularDynamicsInitialValues = useMemo<Record<string, UntypedApiValue>>(
        () => ({ ...(clonedValues || {}), ...(mdHandoffInitialValues || {}) }),
        [clonedValues, mdHandoffInitialValues],
    );
    const isSequenceContinuation = continuationDestination === 'sequence' || Boolean(params.sequence_continuation);

    const routingSetters = useMemo<JobSubmissionRoutingSetters>(() => ({
        setWizardMode,
        setSelectedTemplateId,
        setSelectedTemplateIdInternal,
        pendingTemplateRoute,
        setSelectedModelId,
        setSelectedModeId,
        setJobName,
        setClonedValues,
        setParams,
        setDedicatedTemplateVersion,
        setInitialReturnPolicy,
        navigateDeNovo,
        setBinderInitialDraft,
        binderDraftRef,
        binderNativeDrafts,
    }), [navigateDeNovo, setSelectedTemplateId]);

    const applyClonedJobData = useCallback((rawData: UntypedApiValue) => {
        applyClonedJobDataAction(rawData, routingSetters);
    }, [routingSetters]);

    const routeUserTemplate = useCallback((template: UntypedApiValue) => {
        routeUserTemplateAction(template, visibleApiTemplates, routingSetters);
    }, [visibleApiTemplates, routingSetters]);

    useJobSubmissionSyncEffects({
        launch,
        catalog,
        wizardMode,
        setWizardMode,
        selectedTemplateId,
        setSelectedTemplateId,
        setSelectedTemplateIdInternal,
        setEngineChooserOpen,
        pendingTemplateRoute,
        selectedModelId,
        setSelectedModelId,
        selectedModeId,
        setSelectedModeId,
        jobName,
        setJobName,
        params,
        setParams,
        clonedValues,
        setClonedValues,
        setInitialReturnPolicy,
        setExplicitRunFrustratometer,
        setFrustratometerSettings,
        setDedicatedTemplateVersion,
        setBinderInitialDraft,
        binderDraftRef,
        binderNativeDrafts,
        hydratedProjectSetup,
        setSequencePreparationError,
        setPendingCmClone,
        applyClonedJobData,
        isSequenceContinuation,
    });

    const handleCloneRecentJob = useCallback(async (job: Job) => {
        setCloningJobId(job.id);
        try {
            let detailedJob: Job = job;
            if (api && typeof api.get === 'function') {
                try {
                    const res = await api.get<Job>(`/api/jobs/${encodeURIComponent(job.id)}`);
                    if (res?.data) detailedJob = res.data;
                } catch {
                    // Fall back to summary job payload if detail hydration fails.
                }
            }
            const cloneData = {
                name: `${detailedJob.name}_clone`,
                model_id: detailedJob.model_id,
                mode: detailedJob.mode,
                source_job_id: detailedJob.id,
                source_structure: detailedJob.source_structure,
                execution_target_id: detailedJob.execution_target_id ?? null,
                execution_policy: detailedJob.execution_policy ?? { remote_result_policy: 'manual' },
                params: stripBlobRefsForResubmission(detailedJob.params || {}),
                binder_round: detailedJob.binder_round,
                sequence_design: detailedJob.sequence_design,
                pinned_gpu: detailedJob.pinned_gpu ?? null,
            };
            const hydratedClone = cloneData.model_id === 'conformational_mapping'
                ? await resolveConformationalMappingCloneData(cloneData as unknown as Record<string, unknown>)
                : cloneData;
            if (cloneData.execution_policy) {
                setInitialReturnPolicy({ remote_result_policy: normalizeResultPolicy(cloneData.execution_policy.remote_result_policy) });
            }
            applyClonedJobData(hydratedClone);
        } finally {
            setCloningJobId(null);
        }
    }, [applyClonedJobData]);

    const openTemplateManager = async (context: TemplateManagerContext) => {
        const deNovo = isDeNovoModel(context.currentModelId) || context.baseTemplateId === DE_NOVO_TEMPLATE;
        setDeNovoCaptureError('');
        try {
            const prepare = deNovo ? deNovoPreparation.current : null;
            if (prepare) await prepare();
            setTemplateManagerContext(deNovo
                ? { ...context, currentParams: deNovoAuthoringEnvelope(prepare ? deNovoDraftRef.current ?? context.currentParams ?? {} : context.currentParams ?? {}) }
                : context);
            setShowTemplateManager(true);
        } catch (cause) {
            setDeNovoCaptureError(cause instanceof Error ? cause.message : String(cause));
        }
    };

    const handleDedicatedTemplateBack = () => {
        const returnTo = sourceResultReturn(searchParams.get('return_to'));
        if (returnTo) { navigate(returnTo); return; }
        if (selectedTemplateId === 'binder_design') setBinderInitialDraft(binderDraftRef.current);
        setSelectedTemplateId(null);
        setClonedValues(undefined);
    };

    const handleTemplateCardSelect = (templateId: string) => {
        const canonicalTemplateId = canonicalLauncherTemplateId(templateId) ?? templateId;
        const retainedDeNovo = canonicalTemplateId === DE_NOVO_TEMPLATE ? deNovoDraftRef.current : undefined;
        const projectTemplate = canonicalLauncherTemplateId(
            projectSetup.setup ? new URLSearchParams(projectSetup.setup.setup_destination.split('?')[1] ?? '').get('template') : null,
        );
        const projectCardTemplate = canonicalLauncherTemplateId(
            projectCard.card ? new URLSearchParams(projectCard.card.native_route.split('?')[1] ?? '').get('template') : null,
        );
        const retainedProject = ((projectSetup.active && projectTemplate === canonicalTemplateId)
            || (projectCard.isEditMode && projectCardTemplate === canonicalTemplateId))
            ? projectDraftValues.editor_state ?? projectDraftValues
            : undefined;
        setClonedValues(retainedProject ?? retainedDeNovo ?? getDedicatedTemplateInitialValues(canonicalTemplateId));
        if (isDedicatedLauncherTemplate(canonicalTemplateId)) setDedicatedTemplateVersion((prev) => prev + 1);
        if (retainedDeNovo) {
            pendingTemplateRoute.current = DE_NOVO_TEMPLATE;
            setSelectedTemplateIdInternal(DE_NOVO_TEMPLATE);
            navigateDeNovo(deNovoNavigation(retainedDeNovo), true);
            return;
        }
        if (canonicalTemplateId === 'binder_design') {
            const retained = binderDraftRef.current;
            if (retained?.model_id === 'bindcraft2' && retained.mode && retained.mode !== 'campaign') {
                setClonedValues(retained);
                setSelectedTemplateIdInternal(canonicalTemplateId);
                pendingTemplateRoute.current = canonicalTemplateId;
                const next = new URLSearchParams(searchParams);
                next.delete('template'); next.delete('engine');
                next.set('model', 'bindcraft2'); next.set('mode', retained.mode);
                setSearchParams(next, { replace: true });
                return;
            }
            if (retained?.denovo_generator) {
                pendingTemplateRoute.current = canonicalTemplateId;
                setSelectedTemplateIdInternal(canonicalTemplateId);
                setEngineChooserOpen(false);
                setSearchParams(new URLSearchParams(binderEngineSearch(searchParams.toString(), retained.denovo_generator)), { replace: true });
                return;
            }
            setSelectedTemplateId(canonicalTemplateId);
            setEngineChooserOpen(!retained && !clonedValues && Object.keys(binderNativeDrafts.current).length === 0 && !projectSetup.active && !projectCard.isEditMode && !searchParams.has('engine'));
            return;
        }
        setSelectedTemplateId(canonicalTemplateId);
    };

    const submitBinderRequest = async (jobData: Partial<Job>, draft = projectDraftValues) => {
        if (!projectSetup.active) return submitNativeBinderRequest({ ...jobData, ...(launchContextId ? { launch_context_id: launchContextId } : {}) });
        setProjectActionError(null);
        setProjectActionBusy(true);
        try {
            const prepared = await projectSetup.startRun(JSON.parse(JSON.stringify({ ...draft, binder_native_drafts: binderNativeDrafts.current, native_job_request: jobData })) as JsonObject, { stayInEditor: true });
            const contextId = prepared.launch_context_id;
            if (!contextId) throw new Error('The native Project workflow did not return a launch context.');
            const context = await getLaunchContext(contextId);
            const request = context.pinned_scheduler as Partial<Job> | undefined;
            const response = await submitNativeBinderRequest({ ...(request ?? jobData), launch_context_id: contextId });
            const binding = await api.post<{ return_uri: string }>(`/api/launch-contexts/${encodeURIComponent(contextId)}/bind`, { job_id: response.data.id });
            return { ...response, data: { ...response.data, return_uri: binding.data.return_uri } };
        } catch (error) {
            setProjectActionError(error instanceof Error ? error.message : String(error));
            throw error;
        } finally {
            setProjectActionBusy(false);
        }
    };

    const submitMutation = useMutation({
        mutationFn: (jobData: Partial<Job>) => (
            ['ppiflow', 'boltzgen', 'bindcraft2'].includes(jobData.model_id ?? '')
            || (jobData.model_id === 'opendde' && jobData.mode === 'design_backbone')
        )
            ? submitBinderRequest(jobData)
            : submitJob(jobData),
        onSuccess: (response) => {
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            const returnUri = response.data?.return_uri;
            if (typeof returnUri === 'string' && returnUri.startsWith('/projects/') && !returnUri.startsWith('//')) {
                navigate(returnUri);
                return;
            }
            const back = sourceResultReturn(searchParams.get('return_to'));
            const jobId = typeof response.data?.id === 'string' && response.data.id ? response.data.id : null;
            if (back && jobId) {
                navigate(`/designs/${encodeURIComponent(jobId)}?return_to=${encodeURIComponent(back)}`);
            } else {
                navigate('/');
            }
        },
        onError: (error: UntypedApiValue) => {
            console.error('Job submission failed:', error);
            const detail = error.response?.data?.detail;
            const message = typeof detail === 'object' ? JSON.stringify(detail, null, 2) : (detail || error.message || error);
            window.alert('Job Submission Failed:\n' + message);
        },
    });

    const sequenceDraft = () => {
        const active = omitBinderNativeDrafts(params);
        return {
            ...active,
            sequence_continuation: true,
            job_name: jobName,
            model_id: selectedModelId,
            mode: selectedModeId,
            binder_native_drafts: { ...binderNativeDrafts.current, [`${selectedModelId}:${selectedModeId}`]: active },
        };
    };

    const switchSequenceModel = (model: string, mode: string) => {
        const active = omitBinderNativeDrafts(params);
        binderNativeDrafts.current[`${selectedModelId}:${selectedModeId}`] = active;
        const next = binderNativeDrafts.current[`${model}:${mode}`] || {
            sequence_continuation: true,
            source_structure: params.source_structure,
            _source_prepared: params._source_prepared,
            _source_native_prepared: params._source_native_prepared,
            _continuation_chains: params._continuation_chains,
            ...(params._source_native_prepared ? continuationRoleDefaults(params._source_native_prepared, 'sequence') : {}),
            ...(params._source_prepared ? nativeSequenceInput(model, params._source_prepared, params._source_native_prepared, mode) : {}),
        };
        setClonedValues(next);
        setParams(next);
        setSelectedModelId(model);
        setSelectedModeId(mode);
    };

    const updateParam = (key: string, value: UntypedApiValue) => {
        appliedContinuation.current = continuationKey;
        setParams((prev) => applyParamUpdate(prev, key, value, binderNativeDrafts.current, selectedModelId, selectedModeId, jobName));
    };

    const saveBinderNativeDraft = useCallback((key: string, draft: Record<string, UntypedApiValue>) => {
        binderNativeDrafts.current[key] = draft;
    }, []);

    const handleSubmit = () => {
        if (!isReady) return;
        const request = buildWorkflowRequest();
        if (request) submitMutation.mutate(request);
    };

    const showMainHeader = !isNativeBinderGeneration && (!selectedTemplateId || !DEDICATED_TEMPLATES.includes(selectedTemplateId));
    const hasPendingCloneOrRoute = Boolean(
        routeTemplateId
        || continuationSource
        || (typeof window !== 'undefined' && window.localStorage.getItem('clonedJobData')),
    );
    const isChooserLanding = showMainHeader && !selectedTemplateId && wizardMode !== 'manual' && !isSequenceContinuation && !hasPendingCloneOrRoute;
    const savedTemplatesQuery = useLauncherSavedTemplates(isChooserLanding && !projectSetup.active);

    return {
        ...launch,
        ...catalog,
        initialReturnPolicy,
        wizardMode,
        setWizardMode,
        selectedTemplateId,
        setSelectedTemplateId,
        engineChooserOpen,
        setEngineChooserOpen,
        selectedModelId,
        setSelectedModelId,
        selectedModeId,
        setSelectedModeId,
        jobName,
        setJobName,
        params,
        setParams,
        setFampnnOverrides,
        setExplicitRunFrustratometer,
        frustratometerSettings,
        setFrustratometerSettings,
        showFileBrowser,
        setShowFileBrowser,
        showSequenceManager,
        setShowSequenceManager,
        showTemplateManager,
        setShowTemplateManager,
        sequenceToSave,
        setSequenceToSave,
        activeSequenceField,
        setActiveSequenceField,
        ligands,
        setLigands,
        showAdvanced,
        setShowAdvanced,
        clonedValues,
        setClonedValues,
        binderDraftRef,
        binderInitialDraft,
        setBinderInitialDraft,
        binderNativeDrafts,
        saveBinderNativeDraft,
        hydratedProjectSetup,
        dedicatedTemplateVersion,
        templateManagerContext,
        setTemplateManagerContext,
        cloningJobId,
        pendingCmClone,
        isSequenceContinuation,
        sequencePreparationError,
        deNovoInitialValues,
        molecularDynamicsInitialValues,
        openTemplateManager,
        handleDedicatedTemplateBack,
        handleTemplateCardSelect,
        handleCloneRecentJob,
        routeUserTemplate,
        submitBinderRequest,
        submitMutation,
        sequenceDraft,
        switchSequenceModel,
        updateParam,
        handleSubmit,
        showMainHeader,
        isChooserLanding,
        savedTemplatesQuery,
    };
}

export type JobSubmissionState = ReturnType<typeof useJobSubmissionState>;
