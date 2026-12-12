import { useEffect, useRef, type Dispatch, type MutableRefObject, type SetStateAction } from 'react';
import { EXECUTION_TARGET_STORAGE_KEY, materializeExactStructure } from '../../lib/api';
import { binderAuthoringKey, writeBinderAuthoringSession } from '../../lib/binderAuthoringSession';
import type { BC2ShellSourceHandoff } from '../../lib/binderShell';
import { nativeSequenceInput, prepareSequencePredictionContinuation } from '../../lib/deNovoContinuation';
import { type initialExecutionPolicy, normalizeResultPolicy, setDraftExecutionPolicy } from '../../lib/executionPolicy';
import { hasEmbeddedCmRequestAuthority, resolveConformationalMappingCloneData } from './cmCloneHydration';
import { hydrateFrustratometerSettings, type FrustratometerSettings } from '../../lib/frustratometerApi';
import { nativeBinderDraft, nativeBinderField } from '../../lib/nativeBinderAuthoring';
import { isDedicatedLauncherTemplate } from '../../components/jobSubmissionTemplateState.js';
import { DE_NOVO_TEMPLATE, deNovoNavigation } from '../../components/deNovoWorkflowRoute';
import { canonicalBindCraft2Entry } from '../../components/tabs/BindCraft2Tab';
import type { WizardMode } from './jobSubmissionRouting';
import {
    extractCardHydrationDraft,
    extractDraftLauncherName,
    resolveCardLauncherRoute,
} from './useProjectJobCard';
import type { useJobSubmissionCatalogAndConfig } from './useJobSubmissionCatalogAndConfig';
import type { useJobSubmissionLaunchEffects } from './useJobSubmissionLaunchEffects';

interface UseJobSubmissionSyncEffectsInput {
    launch: ReturnType<typeof useJobSubmissionLaunchEffects>;
    catalog: ReturnType<typeof useJobSubmissionCatalogAndConfig>;
    wizardMode: WizardMode;
    setWizardMode: Dispatch<SetStateAction<WizardMode>>;
    selectedTemplateId: string | null;
    setSelectedTemplateId: (id: string | null) => void;
    setSelectedTemplateIdInternal: Dispatch<SetStateAction<string | null>>;
    setEngineChooserOpen: Dispatch<SetStateAction<boolean>>;
    pendingTemplateRoute: MutableRefObject<string | null | undefined>;
    selectedModelId: string | null;
    setSelectedModelId: Dispatch<SetStateAction<string | null>>;
    selectedModeId: string | null;
    setSelectedModeId: Dispatch<SetStateAction<string | null>>;
    jobName: string;
    setJobName: Dispatch<SetStateAction<string>>;
    params: Record<string, UntypedApiValue>;
    setParams: Dispatch<SetStateAction<Record<string, UntypedApiValue>>>;
    clonedValues: Record<string, UntypedApiValue> | undefined;
    setClonedValues: Dispatch<SetStateAction<Record<string, UntypedApiValue> | undefined>>;
    setInitialReturnPolicy: Dispatch<SetStateAction<ReturnType<typeof initialExecutionPolicy>>>;
    setExplicitRunFrustratometer: Dispatch<SetStateAction<boolean | undefined>>;
    setFrustratometerSettings: Dispatch<SetStateAction<FrustratometerSettings>>;
    setDedicatedTemplateVersion: Dispatch<SetStateAction<number>>;
    setBinderInitialDraft: Dispatch<SetStateAction<Record<string, UntypedApiValue> | undefined>>;
    binderDraftRef: MutableRefObject<Record<string, UntypedApiValue> | undefined>;
    binderNativeDrafts: MutableRefObject<Record<string, Record<string, UntypedApiValue>>>;
    hydratedProjectSetup: MutableRefObject<string | null>;
    setSequencePreparationError: Dispatch<SetStateAction<string | null>>;
    setPendingCmClone: Dispatch<SetStateAction<boolean>>;
    applyClonedJobData: (rawData: UntypedApiValue) => void;
    isSequenceContinuation: boolean;
}

export function useJobSubmissionSyncEffects(input: UseJobSubmissionSyncEffectsInput) {
    const {
        launch,
        catalog,
        wizardMode,
        setWizardMode,
        selectedTemplateId,
        setSelectedTemplateId,
        setSelectedTemplateIdInternal,
        setEngineChooserOpen,
        pendingTemplateRoute: pendingTemplateRouteRef,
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
        binderNativeDrafts: binderNativeDraftsRef,
        hydratedProjectSetup: hydratedProjectSetupRef,
        setSequencePreparationError,
        setPendingCmClone,
        applyClonedJobData,
        isSequenceContinuation,
    } = input;

    const {
        location,
        searchParams,
        setSearchParams,
        projectSetup,
        projectCard,
        projectDraftValues,
        setProjectDraftValues,
        launchContextQuery,
        routeTemplateId,
        continuationSource,
        continuationSequence,
        parsedContinuationSequence,
        hasValidStructureContinuation,
        hasValidSequenceContinuation,
        continuationDestination,
        continuationKey,
        appliedContinuation: appliedContinuationRef,
        continuationQuery,
        navigateDeNovo,
    } = launch;

    const {
        visibleApiTemplates,
        templateDetail,
        isNativeBinderGeneration,
        hasNativeGenerationInventory,
        selectedModel,
        nativeGenerationInventory,
    } = catalog;

    const hydratedLaunchContextRef = useRef<string | null>(null);
    const initializedModelParams = useRef<{ id: string | null; clone: typeof clonedValues } | null>(null);
    const initializedTemplateParams = useRef<{ id: string | null; clone: typeof clonedValues } | null>(null);

    useEffect(() => {
        const canonical = canonicalBindCraft2Entry(location.search);
        if (canonical !== location.search) setSearchParams(new URLSearchParams(canonical), { replace: true });
    }, [location.search, setSearchParams]);

    useEffect(() => {
        if (wizardMode !== 'manual' || !selectedModelId) return;
        const next = new URLSearchParams(searchParams);
        next.delete('template');
        next.delete('engine');
        next.set('model', selectedModelId);
        if (selectedModeId) next.set('mode', selectedModeId);
        else next.delete('mode');
        if (next.toString() !== searchParams.toString()) {
            pendingTemplateRouteRef.current = null;
            setSearchParams(next, { replace: true });
        }
    }, [wizardMode, selectedModelId, selectedModeId, searchParams, setSearchParams, pendingTemplateRouteRef]);

    const stripStaleContinuationKeys = (settings: Record<string, UntypedApiValue>) => {
        const stale = new Set([
            'source_structure', 'native_sources', 'input_structure', 'input_pdb', 'target_pdb', 'pdb_path',
            'ensembles', 'structures', 'rfd4_request', 'complexa_request', 'native_recipe',
            '_source_prepared', '_source_native_prepared', '_continuation_chains', '_continuation_recipe',
            '_redesign_source', '_source_sequence_only', 'sequence', 'complex_components',
            'sequence_continuation', 'model_id', 'mode', 'design_chains', 'context_chains',
            'binder_chains', 'design_chain', 'designed_chains', 'binder_chain', 'target_chains', 'target_chain',
        ]);
        return Object.fromEntries(Object.entries(settings).filter(([key]) => !stale.has(key)));
    };

    useEffect(() => {
        if (!continuationQuery.data || appliedContinuationRef.current === continuationKey || (projectSetup.active && !projectSetup.setup)) return;
        appliedContinuationRef.current = continuationKey;
        const preparedValues = continuationDestination === 'sequence'
            ? { sequence_continuation: true, ...continuationQuery.data, ...nativeSequenceInput(selectedModelId || 'proteinmpnn', continuationQuery.data._source_prepared, continuationQuery.data._source_native_prepared, selectedModeId || undefined) }
            : {
                ...continuationQuery.data,
                ...(continuationDestination?.startsWith('rfd4_') ? {
                    native_recipe: continuationDestination === 'rfd4_partial' ? 'partial'
                        : continuationDestination === 'rfd4_inverse' ? 'inverse' : 'annotated',
                } : {}),
            };
        // Explicit URL continuation takes precedence over stale Project setup source bindings.
        const values = projectSetup.active
            ? { ...stripStaleContinuationKeys(projectSetup.settings as Record<string, UntypedApiValue>), ...preparedValues }
            : preparedValues;
        setClonedValues(values);
        setParams(values);
        setDedicatedTemplateVersion((version) => version + 1);
    }, [appliedContinuationRef, continuationDestination, continuationKey, continuationQuery.data, projectSetup.active, projectSetup.settings, projectSetup.setup, selectedModelId, selectedModeId, setClonedValues, setDedicatedTemplateVersion, setParams]);

    useEffect(() => {
        if (!hasValidSequenceContinuation || !parsedContinuationSequence || appliedContinuationRef.current === continuationKey || (projectSetup.active && !projectSetup.setup)) return;
        appliedContinuationRef.current = continuationKey;
        const preparedValues = prepareSequencePredictionContinuation(parsedContinuationSequence);
        const values = projectSetup.active
            ? { ...stripStaleContinuationKeys(projectSetup.settings as Record<string, UntypedApiValue>), ...preparedValues }
            : preparedValues;
        setWizardMode('templates');
        setSelectedTemplateId('structure_prediction');
        setClonedValues(values);
        setParams(values);
        setDedicatedTemplateVersion((version) => version + 1);
    }, [appliedContinuationRef, continuationKey, hasValidSequenceContinuation, parsedContinuationSequence, projectSetup.active, projectSetup.settings, projectSetup.setup, setClonedValues, setDedicatedTemplateVersion, setParams, setSelectedTemplateId, setWizardMode]);

    useEffect(() => {
        if (clonedValues?.binder_native_drafts && typeof clonedValues.binder_native_drafts === 'object') {
            binderNativeDraftsRef.current = { ...clonedValues.binder_native_drafts };
        }
    }, [clonedValues, binderNativeDraftsRef]);

    useEffect(() => {
        if (!projectSetup.active || !projectSetup.setup) { hydratedProjectSetupRef.current = null; return; }
        const identity = `${projectSetup.setup.project_id}:${projectSetup.setup.setup_context_id}`;
        if (hydratedProjectSetupRef.current === identity) return;
        hydratedProjectSetupRef.current = identity;
        setBinderInitialDraft(undefined);
        binderDraftRef.current = undefined;
        setClonedValues((projectSetup.settings.editor_state ?? projectSetup.settings) as Record<string, UntypedApiValue>);
        setProjectDraftValues(projectSetup.settings as Record<string, UntypedApiValue>);
        const draft = (projectSetup.settings.editor_state ?? projectSetup.settings) as Record<string, UntypedApiValue>;
        if ((draft.modification_mode || draft.generator) && draft.execution_policy) {
            setInitialReturnPolicy({ remote_result_policy: normalizeResultPolicy(draft.execution_policy.remote_result_policy) });
        }
        const cmDraftRequest = draft.request && typeof draft.request === 'object' && !Array.isArray(draft.request)
            ? draft.request as Record<string, UntypedApiValue>
            : null;
        const cmPlacement = cmDraftRequest && (Object.hasOwn(cmDraftRequest, 'execution_target_id') || Object.hasOwn(cmDraftRequest, 'execution_policy'))
            ? cmDraftRequest
            : (typeof draft.backend === 'string' && (Object.hasOwn(draft, 'execution_target_id') || Object.hasOwn(draft, 'execution_policy')) ? draft : null);
        if (cmPlacement?.execution_policy) {
            const policy = { remote_result_policy: normalizeResultPolicy(cmPlacement.execution_policy.remote_result_policy) };
            setInitialReturnPolicy(policy);
            setDraftExecutionPolicy(policy);
        }
        if (cmPlacement && Object.hasOwn(cmPlacement, 'execution_target_id')) {
            if (cmPlacement.execution_target_id) sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, String(cmPlacement.execution_target_id));
            else sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
            window.dispatchEvent(new Event('bms:execution-target-change'));
        }
        if ((draft.model_id === 'protonpottsmpnn' || draft.modification_mode || draft.generator) && Object.hasOwn(draft, 'execution_target_id')) {
            if (draft.execution_target_id) sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, draft.execution_target_id);
            else sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
            window.dispatchEvent(new Event('bms:execution-target-change'));
        }
        const hasExplicitUrlContinuation = hasValidStructureContinuation || hasValidSequenceContinuation;
        if (draft.sequence_continuation && !hasExplicitUrlContinuation) appliedContinuationRef.current = continuationKey;
        binderNativeDraftsRef.current = { ...draft.binder_native_drafts };
        if (draft.binder_workflow_draft) binderDraftRef.current = draft.binder_workflow_draft;
        if (!hasExplicitUrlContinuation && (
            ['protonpottsmpnn', 'ppiflow', 'boltzgen', 'proteinmpnn', 'fampnn'].includes(String(draft.model_id))
            || (draft.model_id === 'opendde' && draft.mode === 'design_backbone')
            || (draft.model_id === 'caliby_experimental' && ['ensemble_design', 'sidechain_pack'].includes(draft.mode))
            || (draft.model_id === 'ligandmpnn' && ['ligand_aware', 'ntp_aware', 'metal_aware', 'dna_aware'].includes(draft.mode))
        ) && typeof draft.mode === 'string') {
            setWizardMode('manual');
            setSelectedTemplateId(null);
            setSelectedModelId(draft.model_id);
            setSelectedModeId(draft.mode);
            setParams(draft);
            setJobName(typeof draft.job_name === 'string' ? draft.job_name : '');
        }
    }, [appliedContinuationRef, binderDraftRef, binderNativeDraftsRef, continuationKey, hydratedProjectSetupRef, projectSetup.active, projectSetup.settings, projectSetup.setup, setBinderInitialDraft, setClonedValues, setInitialReturnPolicy, setJobName, setParams, setProjectDraftValues, setSelectedModeId, setSelectedModelId, setSelectedTemplateId, setWizardMode]);

    useEffect(() => {
        if (!projectCard.isEditMode || !projectCard.card || !projectCard.identity) {
            if (!projectCard.active) {
                projectCard.hydratedIdentityRef.current = null;
            }
            return;
        }
        if (projectCard.hydratedIdentityRef.current === projectCard.identity) return;
        projectCard.hydratedIdentityRef.current = projectCard.identity;

        const card = projectCard.card;
        const draft = extractCardHydrationDraft(card);
        const routeTarget = resolveCardLauncherRoute(card, draft);

        if (card.execution_target_id) {
            sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, card.execution_target_id);
        } else {
            sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
        }
        window.dispatchEvent(new Event('bms:execution-target-change'));

        const normalizedPolicy = {
            remote_result_policy: normalizeResultPolicy(card.execution_policy?.remote_result_policy),
        };
        setInitialReturnPolicy(normalizedPolicy);
        setDraftExecutionPolicy(normalizedPolicy);

        setBinderInitialDraft(undefined);
        binderDraftRef.current = draft.binder_workflow_draft as Record<string, UntypedApiValue> | undefined;
        binderNativeDraftsRef.current = draft.binder_native_drafts && typeof draft.binder_native_drafts === 'object' && !Array.isArray(draft.binder_native_drafts)
            ? { ...(draft.binder_native_drafts as Record<string, Record<string, UntypedApiValue>>) }
            : {};

        const resolvedName = String(card.name || draft.job_name || draft.name || '');
        setJobName(resolvedName);
        projectCard.hydrateCardMetadata(card, resolvedName);
        setClonedValues(draft as Record<string, UntypedApiValue>);
        const hasSubmissionPayload = card.submission_payload && typeof card.submission_payload === 'object' && Object.keys(card.submission_payload).length > 0;
        setProjectDraftValues(
            card.payload_kind === 'cm_request'
                ? draft as Record<string, UntypedApiValue>
                : {
                    editor_state: draft,
                    ...(card.payload_kind === 'core_job' && hasSubmissionPayload ? { native_job_request: card.submission_payload } : {}),
                } as Record<string, UntypedApiValue>,
        );

        if (routeTarget.kind === 'conformational_mapping') {
            sessionStorage.removeItem('bms.conformational-mapping.launcher.v1');
            setWizardMode('templates');
            if (selectedTemplateId === 'conformational_mapping') {
                pendingTemplateRouteRef.current = 'conformational_mapping';
                setSelectedTemplateIdInternal('conformational_mapping');
            } else {
                setSelectedTemplateId('conformational_mapping');
            }
            setSelectedModelId(null);
            setSelectedModeId(null);
        } else if (routeTarget.kind === 'de_novo') {
            setWizardMode('templates');
            pendingTemplateRouteRef.current = DE_NOVO_TEMPLATE;
            setSelectedTemplateIdInternal(DE_NOVO_TEMPLATE);
            setSelectedModelId(null);
            setSelectedModeId(null);
            navigateDeNovo(deNovoNavigation(draft), true);
        } else if (routeTarget.kind === 'template') {
            setWizardMode('templates');
            if (selectedTemplateId === routeTarget.templateId) {
                pendingTemplateRouteRef.current = routeTarget.templateId;
                setSelectedTemplateIdInternal(routeTarget.templateId);
            } else {
                setSelectedTemplateId(routeTarget.templateId);
            }
            setSelectedModelId(null);
            setSelectedModeId(null);
            if (!isDedicatedLauncherTemplate(routeTarget.templateId)) {
                setParams(draft as Record<string, UntypedApiValue>);
            }
        } else {
            setWizardMode('manual');
            setSelectedTemplateId(null);
            setSelectedModelId(routeTarget.modelId);
            setSelectedModeId(routeTarget.mode);
            setParams(draft as Record<string, UntypedApiValue>);
        }
        setDedicatedTemplateVersion((version) => version + 1);
    }, [
        binderDraftRef,
        binderNativeDraftsRef,
        navigateDeNovo,
        pendingTemplateRouteRef,
        projectCard.active,
        projectCard.card,
        projectCard.hydrateCardMetadata,
        projectCard.hydratedIdentityRef,
        projectCard.identity,
        projectCard.isEditMode,
        selectedTemplateId,
        setBinderInitialDraft,
        setClonedValues,
        setDedicatedTemplateVersion,
        setInitialReturnPolicy,
        setJobName,
        setParams,
        setProjectDraftValues,
        setSelectedModeId,
        setSelectedModelId,
        setSelectedTemplateId,
        setSelectedTemplateIdInternal,
        setWizardMode,
    ]);

    useEffect(() => {
        const context = launchContextQuery.data;
        const scheduler = context?.pinned_scheduler as UntypedApiValue | null | undefined;
        const schedulerParams = scheduler?.params;
        if (
            !context?.launch_context_id
            || hydratedLaunchContextRef.current === context.launch_context_id
            || !scheduler
            || !['esmfold2', 'boltz2', 'protenix', 'opendde', 'molecular_dynamics'].includes(String(scheduler.model_id))
            || !schedulerParams
            || typeof schedulerParams !== 'object'
            || Array.isArray(schedulerParams)
        ) return;
        const paramsFromContext = schedulerParams as Record<string, UntypedApiValue>;
        const isMdContext = scheduler.model_id === 'molecular_dynamics';
        const loadedJobName = typeof scheduler.name === 'string' && scheduler.name.trim()
            ? scheduler.name
            : String(paramsFromContext.name || paramsFromContext.job_name || (isMdContext ? 'molecular_dynamics' : 'structure_prediction'));
        const nextValues: Record<string, UntypedApiValue> = isMdContext
            ? { name: loadedJobName, job_name: loadedJobName, model_id: scheduler.model_id, mode: scheduler.mode, intent: paramsFromContext }
            : { ...paramsFromContext, name: loadedJobName, job_name: loadedJobName, model_id: scheduler.model_id, mode: scheduler.mode };
        hydratedLaunchContextRef.current = context.launch_context_id;
        setClonedValues(nextValues);
        setParams(nextValues);
        setJobName(loadedJobName);
        if (isMdContext) {
            setWizardMode('templates');
            setSelectedTemplateId('molecular_dynamics');
            setSelectedModelId(null);
            setSelectedModeId(null);
        } else {
            setSelectedModelId(String(scheduler.model_id));
            setSelectedModeId(typeof scheduler.mode === 'string' ? scheduler.mode : null);
        }
        setDedicatedTemplateVersion((version) => version + 1);
    }, [launchContextQuery.data, setClonedValues, setDedicatedTemplateVersion, setJobName, setParams, setSelectedModeId, setSelectedModelId, setSelectedTemplateId, setWizardMode]);

    useEffect(() => {
        if (continuationSource || continuationSequence) return;
        const stored = localStorage.getItem('clonedJobData');
        if (!stored) return;
        try {
            const parsed = JSON.parse(stored) as Record<string, unknown>;
            localStorage.removeItem('clonedJobData');
            if (parsed?.model_id === 'conformational_mapping' && !hasEmbeddedCmRequestAuthority(parsed)) {
                setPendingCmClone(true);
                void resolveConformationalMappingCloneData(parsed)
                    .then((resolved) => { applyClonedJobData(resolved); })
                    .finally(() => { setPendingCmClone(false); });
                return;
            }
            applyClonedJobData(parsed);
        } catch (e) {
            console.error('Failed to parse cloned job data', e);
        }
    }, [applyClonedJobData, continuationSource, setPendingCmClone]);

    useEffect(() => {
        setExplicitRunFrustratometer(typeof params.run_frustratometer === 'boolean' ? params.run_frustratometer : undefined);
        setFrustratometerSettings(hydrateFrustratometerSettings(params.frustratometer_settings));
    }, [params.run_frustratometer, params.frustratometer_settings, setExplicitRunFrustratometer, setFrustratometerSettings]);

    useEffect(() => {
        if (pendingTemplateRouteRef.current !== undefined) {
            if (routeTemplateId !== pendingTemplateRouteRef.current) return;
            pendingTemplateRouteRef.current = undefined;
        }
        if (!routeTemplateId || routeTemplateId === selectedTemplateId) return;
        setEngineChooserOpen(false);
        if (routeTemplateId === 'boltz_cp_experimental') {
            setSelectedTemplateIdInternal('structure_prediction');
            setClonedValues((previous: UntypedApiValue) => ({ ...(previous || {}), pred_method: 'fold_cp' }));
            setWizardMode('templates');
            return;
        }
        const apiTemplate = visibleApiTemplates.find((template: UntypedApiValue) => template.id === routeTemplateId);
        if (!isDedicatedLauncherTemplate(routeTemplateId) && !apiTemplate) return;
        setSelectedTemplateIdInternal(routeTemplateId);
        setWizardMode(apiTemplate?.experimental ? 'experimental' : 'templates');
    }, [pendingTemplateRouteRef, routeTemplateId, selectedTemplateId, setClonedValues, setEngineChooserOpen, setSelectedTemplateIdInternal, setWizardMode, visibleApiTemplates]);

    useEffect(() => {
        if (wizardMode === 'manual' && selectedModel) {
            initializedTemplateParams.current = null;
            const defaults: Record<string, UntypedApiValue> = {};
            const definitions = hasNativeGenerationInventory ? nativeGenerationInventory?.parameters || [] : selectedModel.params || [];
            const prior = initializedModelParams.current;
            const sameDraft = prior?.id === selectedModelId && prior?.clone === clonedValues;
            setParams((previous) => {
                const saved = sameDraft ? previous : (continuationDestination === 'sequence' || clonedValues?.sequence_continuation)
                    ? { ...clonedValues, ...previous }
                    : clonedValues || {};
                definitions.forEach((p: UntypedApiValue) => {
                    if (p.default !== undefined && !(p.aliases || []).some((alias: string) => Object.hasOwn(saved, alias))) defaults[p.name] = p.default;
                });
                const handoff = saved.binder_source_handoff as BC2ShellSourceHandoff | undefined;
                if (selectedModelId === 'boltzgen' && handoff?.framework) {
                    const field = definitions.find((p: UntypedApiValue) => nativeBinderField(p.name) === 'scaffold_path');
                    if (field && !Object.hasOwn(saved, field.name) && !(field.aliases || []).some((alias: string) => Object.hasOwn(saved, alias))) {
                        defaults[field.name] = handoff.framework.path;
                        const reference = handoff.bc2?.references.scaffold;
                        if (reference?.path === handoff.framework.path) defaults[`${field.name}_source_reference`] = { ...reference.source, path: reference.path };
                    }
                }
                return { ...defaults, ...saved };
            });
            initializedModelParams.current = { id: selectedModelId, clone: clonedValues };
        }
    }, [wizardMode, selectedModel, selectedModelId, clonedValues, nativeGenerationInventory, hasNativeGenerationInventory, continuationDestination, setParams]);

    useEffect(() => {
        if (wizardMode !== 'manual' && templateDetail?.user_params) {
            initializedModelParams.current = null;
            const defaults: Record<string, UntypedApiValue> = {};
            templateDetail.user_params.forEach((p: UntypedApiValue) => {
                if (p.default !== undefined) defaults[p.name] = p.default;
            });
            const nextParams = { ...defaults, ...(clonedValues || {}) };
            const prior = initializedTemplateParams.current;
            const sameDraft = prior?.id === selectedTemplateId && prior?.clone === clonedValues;
            setParams((previous) => sameDraft ? { ...defaults, ...previous } : nextParams);
            initializedTemplateParams.current = { id: selectedTemplateId, clone: clonedValues };
            const defaultTemplateName = nextParams.job_name || nextParams.name || nextParams.sequence_name || templateDetail.name || selectedTemplateId || '';
            if (defaultTemplateName && !sameDraft) {
                setJobName((prev) => (clonedValues?.name || clonedValues?.job_name) ? String(defaultTemplateName) : (prev.trim() ? prev : String(defaultTemplateName)));
            }
        }
    }, [wizardMode, templateDetail, selectedTemplateId, clonedValues, setJobName, setParams]);

    useEffect(() => {
        if (!selectedTemplateId || isDedicatedLauncherTemplate(selectedTemplateId)) return;
        const matchedTemplate = visibleApiTemplates.find((template: UntypedApiValue) => template.id === selectedTemplateId);
        if (matchedTemplate) setWizardMode(matchedTemplate.experimental ? 'experimental' : 'templates');
    }, [selectedTemplateId, setWizardMode, visibleApiTemplates]);

    useEffect(() => {
        if (
            projectSetup.active && wizardMode === 'manual'
            && ((selectedModelId === 'caliby_experimental' && ['ensemble_design', 'sidechain_pack'].includes(selectedModeId || ''))
                || (selectedModelId === 'ligandmpnn' && ['ligand_aware', 'ntp_aware', 'metal_aware', 'dna_aware'].includes(selectedModeId || ''))
                || selectedModelId === 'protonpottsmpnn')
            && clonedValues && initializedModelParams.current?.clone === clonedValues
        ) {
            setProjectDraftValues({ ...params, job_name: jobName, model_id: selectedModelId, mode: selectedModeId });
        }
        if (projectSetup.active && wizardMode === 'manual' && selectedModelId && (['boltzgen', 'ppiflow'].includes(selectedModelId) || (selectedModelId === 'opendde' && selectedModeId === 'design_backbone'))) {
            setProjectDraftValues({
                ...nativeBinderDraft(params, jobName),
                model_id: selectedModelId,
                mode: selectedModeId,
                native_generation_authoring: true,
                binder_workflow_draft: binderDraftRef.current,
                binder_native_drafts: { ...binderNativeDraftsRef.current, [`${selectedModelId}:${selectedModeId}`]: nativeBinderDraft(params, jobName) },
            });
        }
    }, [binderDraftRef, binderNativeDraftsRef, clonedValues, jobName, params, projectSetup.active, selectedModeId, selectedModelId, setProjectDraftValues, wizardMode]);

    useEffect(() => {
        if (!projectCard.active) return;
        if (projectCard.isEditMode && projectCard.hydratedIdentityRef.current !== projectCard.identity) return;
        if (wizardMode === 'manual' && selectedModelId) {
            if (['boltzgen', 'ppiflow'].includes(selectedModelId) || (selectedModelId === 'opendde' && selectedModeId === 'design_backbone')) {
                setProjectDraftValues({
                    ...nativeBinderDraft(params, jobName),
                    model_id: selectedModelId,
                    mode: selectedModeId,
                    native_generation_authoring: true,
                    binder_workflow_draft: binderDraftRef.current,
                    binder_native_drafts: { ...binderNativeDraftsRef.current, [`${selectedModelId}:${selectedModeId}`]: nativeBinderDraft(params, jobName) },
                });
            } else {
                setProjectDraftValues({
                    ...params,
                    job_name: jobName,
                    name: jobName,
                    model_id: selectedModelId,
                    mode: selectedModeId,
                });
            }
        } else if (wizardMode !== 'manual' && selectedTemplateId && !isDedicatedLauncherTemplate(selectedTemplateId)) {
            setProjectDraftValues({
                ...params,
                job_name: jobName,
                name: jobName,
            });
        }
    }, [
        binderDraftRef,
        binderNativeDraftsRef,
        jobName,
        params,
        projectCard.active,
        projectCard.hydratedIdentityRef,
        projectCard.identity,
        projectCard.isEditMode,
        selectedModeId,
        selectedModelId,
        selectedTemplateId,
        setProjectDraftValues,
        wizardMode,
    ]);

    useEffect(() => {
        if (!projectCard.active) return;
        if (projectCard.isEditMode && projectCard.hydratedIdentityRef.current !== projectCard.identity) return;
        const isDedicated = Boolean(selectedTemplateId && isDedicatedLauncherTemplate(selectedTemplateId));
        const emittedName = isDedicated
            ? extractDraftLauncherName(projectDraftValues)
            : (jobName.trim() || null);
        projectCard.syncLauncherName(emittedName);
    }, [
        jobName,
        projectCard.active,
        projectCard.hydratedIdentityRef,
        projectCard.identity,
        projectCard.isEditMode,
        projectCard.syncLauncherName,
        projectDraftValues,
        selectedTemplateId,
    ]);

    useEffect(() => {
        if (projectSetup.active || projectCard.active) return;
        const persist = () => {
            if (isNativeBinderGeneration && initializedModelParams.current?.clone === clonedValues) {
                writeBinderAuthoringSession(sessionStorage, binderAuthoringKey(location.search), { ...nativeBinderDraft(params, jobName), binder_workflow_draft: binderDraftRef.current, binder_native_drafts: binderNativeDraftsRef.current });
            } else if (selectedTemplateId === 'binder_design' && binderDraftRef.current) {
                writeBinderAuthoringSession(sessionStorage, binderAuthoringKey(location.search), { ...binderDraftRef.current, binder_native_drafts: binderNativeDraftsRef.current });
            }
        };
        persist();
        window.addEventListener('bms:execution-target-change', persist);
        return () => window.removeEventListener('bms:execution-target-change', persist);
    }, [binderDraftRef, binderNativeDraftsRef, clonedValues, isNativeBinderGeneration, jobName, location.search, params, projectCard.active, projectSetup.active, selectedTemplateId]);

    useEffect(() => {
        setSequencePreparationError(null);
        const native = params._source_native_prepared;
        if (!isSequenceContinuation || !native || selectedModelId === 'caliby_experimental' || params.input_pdb || params.target_pdb) return;
        // LigandMPNN and ProtonPottsMPNN consume mmCIF/CIF and PDB natively without lossy PDB conversion.
        if (selectedModelId === 'ligandmpnn' || selectedModelId === 'protonpottsmpnn') {
            const nativeConsumable = native.native_format === 'bcif'
                ? native.decoded_path
                : (native.native_path || native.path);
            if (nativeConsumable) {
                setParams((previous) => ({
                    ...previous,
                    input_pdb: nativeConsumable,
                    target_pdb: nativeConsumable,
                    _source_prepared: native,
                }));
                return;
            }
        }
        let current = true;
        const preparation = native.format === 'pdb'
            ? Promise.resolve(native)
            : materializeExactStructure({ path: native.path, expected_sha256: native.sha256, output_format: 'pdb', ...(native.model_number == null ? {} : { model_number: native.model_number }) });
        preparation.then((prepared) => {
            if (current) {
                setParams((previous) => ({
                    ...previous,
                    input_pdb: prepared.path,
                    ...(selectedModelId === 'ligandmpnn' || selectedModelId === 'protonpottsmpnn' ? { target_pdb: prepared.path } : {}),
                    _source_prepared: prepared,
                }));
            }
        }).catch((error) => {
            if (current) setSequencePreparationError(String(error));
        });
        return () => { current = false; };
    }, [clonedValues, isSequenceContinuation, params._source_native_prepared, params.input_pdb, params.target_pdb, selectedModeId, selectedModelId, setParams, setSequencePreparationError]);
}
