import { useCallback, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useSearchParams } from 'react-router-dom';
import {
    createProjectJobCard,
    EXECUTION_TARGET_STORAGE_KEY,
    getProjectJobCard,
    updateProjectJobCard,
    type CreateProjectJobCardRequest,
    type Job,
    type ProjectJobCard,
    type ProjectJobCardExecutionPolicy,
    type ProjectJobCardPayloadKind,
    type ProjectJobCardState,
    type UpdateProjectJobCardRequest,
} from '../../lib/api';
import { isAntibodyPipelineMode } from '../../lib/antibodyModes';
import { stripBlobRefsForResubmission } from '../../lib/blobRefs';
import { normalizeResultPolicy, submissionExecutionPolicy } from '../../lib/executionPolicy';
import {
    getProjectHub,
    projectManagerErrorMessage,
    type ProjectHubExperimentSummary,
} from '../../lib/projectManager';
import {
    DE_NOVO_TEMPLATE,
    deNovoSavedValues,
    isDeNovoModel,
} from '../../components/deNovoWorkflowRoute';
import {
    canonicalLauncherTemplateId,
    isDedicatedLauncherTemplate,
} from '../../components/jobSubmissionTemplateState.js';
import { DEDICATED_TEMPLATES } from './jobSubmissionHelpers';
import type { WizardMode } from './jobSubmissionRouting';

const STRUCTURE_PREDICTION_MODELS = new Set([
    'protenix',
    'boltz2',
    'boltz_cp_experimental',
    'esmfold2',
    'boltz_api',
]);

const BINDER_EDITOR_ENVELOPE_KEYS = new Set([
    'binder_native_drafts',
    'binder_workflow_draft',
    'native_job_request',
    'sequence_design',
    'binder_round',
    'execution_target_id',
    'execution_policy',
    'model_id',
    'mode',
]);

function asRecord(value: unknown): Record<string, unknown> | null {
    if (value && typeof value === 'object' && !Array.isArray(value)) {
        return value as Record<string, unknown>;
    }
    return null;
}

function nonEmptyString(value: unknown): string | null {
    if (typeof value !== 'string') return null;
    const trimmed = value.trim();
    return trimmed.length > 0 ? trimmed : null;
}

function normalizeTargetId(value: unknown): string | null {
    return nonEmptyString(value);
}

function readSessionExecutionTarget(): string | null {
    if (typeof window === 'undefined') return null;
    return normalizeTargetId(window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY));
}

function normalizePinnedGpu(value: unknown): number | null {
    if (typeof value === 'number' && Number.isInteger(value) && value >= 0) return value;
    return null;
}

function derivePinnedGpuFromDraft(
    explicitPinnedGpu: number | null | undefined,
    nativeReq: Record<string, unknown> | null,
    editorState: Record<string, unknown>,
    existingCard?: ProjectJobCard | null,
): number | null {
    if (explicitPinnedGpu !== undefined) return normalizePinnedGpu(explicitPinnedGpu);
    const fromNative = normalizePinnedGpu(nativeReq?.pinned_gpu);
    if (fromNative !== null) return fromNative;
    const fromEditor = normalizePinnedGpu(editorState.pinned_gpu);
    if (fromEditor !== null) return fromEditor;
    if (Array.isArray(editorState.pinned_gpus) && editorState.pinned_gpus.length === 1) {
        const single = normalizePinnedGpu(editorState.pinned_gpus[0]);
        if (single !== null) return single;
    }
    const nativeParams = asRecord(nativeReq?.params);
    if (Array.isArray(nativeParams?.pinned_gpus) && nativeParams.pinned_gpus.length === 1) {
        const single = normalizePinnedGpu(nativeParams.pinned_gpus[0]);
        if (single !== null) return single;
    }
    if (Array.isArray(editorState.pinned_gpus) && editorState.pinned_gpus.length === 0) {
        return null;
    }
    return normalizePinnedGpu(existingCard?.pinned_gpu);
}

function mergeDefined(
    base: Record<string, unknown>,
    overlay: Record<string, unknown>,
): Record<string, unknown> {
    const result: Record<string, unknown> = { ...base };
    for (const [key, value] of Object.entries(overlay)) {
        if (value !== undefined) {
            result[key] = value;
        }
    }
    return result;
}

function unwrapEditorState(raw: unknown): Record<string, unknown> {
    const outer = asRecord(raw);
    if (!outer) return {};
    const inner = asRecord(outer.editor_state);
    if (inner) {
        const { editor_state: _nested, native_job_request: _req, ...rest } = outer;
        return mergeDefined(rest, inner);
    }
    const { native_job_request: _req, ...rest } = outer;
    return { ...rest };
}

function parseRouteSearch(nativeRoute: string | null | undefined): URLSearchParams {
    if (!nativeRoute) return new URLSearchParams();
    const queryIndex = nativeRoute.indexOf('?');
    if (queryIndex === -1) return new URLSearchParams();
    return new URLSearchParams(nativeRoute.slice(queryIndex + 1));
}

function derivePredMethodFromModelId(modelId: unknown): string | null {
    switch (String(modelId ?? '').trim()) {
        case 'protenix':
            return 'protenix';
        case 'boltz2':
            return 'boltz';
        case 'boltz_cp_experimental':
            return 'fold_cp';
        case 'esmfold2':
            return 'esmfold2';
        case 'opendde':
            return 'opendde';
        case 'boltz_api':
            return 'boltz_api';
        default:
            return null;
    }
}

function deriveStructureModelFromPredMethod(
    predMethod: string,
    hasComplex: boolean,
): { modelId: string; mode: string } {
    switch (predMethod) {
        case 'protenix':
            return { modelId: 'protenix', mode: hasComplex ? 'complex' : 'predict' };
        case 'fold_cp':
            return { modelId: 'boltz_cp_experimental', mode: 'design' };
        case 'esmfold2':
            return { modelId: 'esmfold2', mode: 'predict' };
        case 'opendde':
            return { modelId: 'opendde', mode: hasComplex ? 'complex' : 'predict' };
        case 'boltz_api':
            return { modelId: 'boltz_api', mode: hasComplex ? 'complex' : 'predict' };
        case 'boltz_protenix':
            return { modelId: 'boltz2', mode: 'complex' };
        case 'boltz':
        default:
            return { modelId: 'boltz2', mode: hasComplex ? 'complex' : 'predict' };
    }
}

function mdFormToRequestedSettings(mdForm: Record<string, unknown>): Record<string, unknown> {
    const settings: Record<string, unknown> = {};
    const map: Array<[string, string]> = [
        ['replicas', 'replicas'],
        ['randomSeed', 'random_seed'],
        ['paddingNm', 'padding_nm'],
        ['saltMolar', 'salt_molar'],
        ['neutralize', 'neutralize'],
        ['temperatureK', 'temperature_k'],
        ['pressureBar', 'pressure_bar'],
        ['timestepFs', 'timestep_fs'],
        ['minimizationSteps', 'minimization_steps'],
        ['nvtPs', 'nvt_ps'],
        ['nptPs', 'npt_ps'],
        ['productionNs', 'production_ns'],
        ['trajectoryIntervalPs', 'trajectory_interval_ps'],
        ['energyIntervalPs', 'energy_interval_ps'],
        ['checkpointIntervalMinutes', 'checkpoint_interval_minutes'],
        ['ntomp', 'ntomp'],
    ];
    for (const [from, to] of map) {
        if (mdForm[from] !== undefined) settings[to] = mdForm[from];
    }
    return settings;
}

function isStructurePredictionCard(modelId: string, mode: string, routeTemplate: string | null): boolean {
    if (routeTemplate === 'structure_prediction') return true;
    if (STRUCTURE_PREDICTION_MODELS.has(modelId)) return true;
    if (modelId === 'opendde' && mode !== 'design_backbone') return true;
    return false;
}

function isBinderTemplateCard(
    modelId: string,
    mode: string,
    routeTemplate: string | null,
    draft: Record<string, unknown>,
): boolean {
    if (modelId === 'bindcraft2') return true;
    if (modelId === 'antibody_denovo' || modelId === 'template_antibody_denovo') return true;
    if (isAntibodyPipelineMode(mode)) return true;
    if (modelId === 'boltzgen' && mode === 'nanobody_binder' && !draft.native_generation_authoring) return true;
    if (routeTemplate === 'binder_design') {
        const isManualNativeBinder = (modelId === 'opendde' && mode === 'design_backbone')
            || modelId === 'ppiflow'
            || (modelId === 'boltzgen' && (mode !== 'nanobody_binder' || Boolean(draft.native_generation_authoring)));
        return !isManualNativeBinder;
    }
    return false;
}

export type CardLauncherRoute =
    | { kind: 'conformational_mapping' }
    | { kind: 'de_novo' }
    | { kind: 'template'; templateId: string }
    | { kind: 'manual'; modelId: string; mode: string };

export function resolveCardLauncherRoute(
    card: ProjectJobCard,
    hydratedDraft: Record<string, unknown>,
): CardLauncherRoute {
    const routeParams = parseRouteSearch(card.native_route);
    const rawRouteTemplate = routeParams.get('template');
    const routeTemplate = rawRouteTemplate === 'boltz_cp_experimental'
        ? 'structure_prediction'
        : canonicalLauncherTemplateId(rawRouteTemplate);
    const modelId = nonEmptyString(card.model_id) ?? nonEmptyString(hydratedDraft.model_id) ?? '';
    const mode = nonEmptyString(card.mode) ?? nonEmptyString(hydratedDraft.mode) ?? '';

    if (card.payload_kind === 'md_intent' || modelId === 'molecular_dynamics' || routeTemplate === 'molecular_dynamics') {
        return { kind: 'template', templateId: 'molecular_dynamics' };
    }
    if (card.payload_kind === 'cm_request' || modelId === 'conformational_mapping' || routeTemplate === 'conformational_mapping') {
        return { kind: 'conformational_mapping' };
    }
    if (
        isDeNovoModel(modelId)
        || isDeNovoModel(hydratedDraft.template_model_id)
        || routeTemplate === DE_NOVO_TEMPLATE
    ) {
        return { kind: 'de_novo' };
    }
    if (isBinderTemplateCard(modelId, mode, routeTemplate, hydratedDraft)) {
        return { kind: 'template', templateId: 'binder_design' };
    }
    if (isStructurePredictionCard(modelId, mode, routeTemplate)) {
        return { kind: 'template', templateId: 'structure_prediction' };
    }
    if (routeTemplate && isDedicatedLauncherTemplate(routeTemplate)) {
        return { kind: 'template', templateId: routeTemplate };
    }
    if (modelId) {
        return { kind: 'manual', modelId, mode: mode || 'default' };
    }
    if (routeTemplate) {
        return { kind: 'template', templateId: routeTemplate };
    }
    return { kind: 'manual', modelId: routeParams.get('model') || 'boltz2', mode: routeParams.get('mode') || 'predict' };
}

export function extractDraftLauncherName(draft: Record<string, unknown> | undefined | null): string | null {
    const root = asRecord(draft);
    if (!root) return null;
    const editorState = asRecord(root.editor_state);
    const requestObj = asRecord(root.request);
    const nativeReq = asRecord(root.native_job_request);
    const mdForm = asRecord(editorState?.md_form) ?? asRecord(root.md_form);
    return nonEmptyString(editorState?.job_name)
        ?? nonEmptyString(editorState?.name)
        ?? nonEmptyString(mdForm?.jobName)
        ?? nonEmptyString(requestObj?.name)
        ?? nonEmptyString(root.job_name)
        ?? nonEmptyString(root.name)
        ?? nonEmptyString(nativeReq?.name);
}

export function extractCardHydrationDraft(card: ProjectJobCard): Record<string, unknown> {
    const editorState = stripBlobRefsForResubmission(unwrapEditorState(card.editor_state));
    const submissionPayload = stripBlobRefsForResubmission(asRecord(card.submission_payload) ?? {});
    const routeParams = parseRouteSearch(card.native_route);
    const routeTemplate = canonicalLauncherTemplateId(routeParams.get('template'));
    const executionTargetId = normalizeTargetId(card.execution_target_id);
    const executionPolicy: ProjectJobCardExecutionPolicy = {
        remote_result_policy: normalizeResultPolicy(card.execution_policy?.remote_result_policy),
    };
    const pinnedGpu = normalizePinnedGpu(card.pinned_gpu);
    const modelId = nonEmptyString(card.model_id) ?? nonEmptyString(submissionPayload.model_id) ?? nonEmptyString(editorState.model_id) ?? '';
    const mode = nonEmptyString(card.mode) ?? nonEmptyString(submissionPayload.mode) ?? nonEmptyString(editorState.mode) ?? '';

    const resolvedName = nonEmptyString(card.name)
        ?? nonEmptyString(editorState.job_name)
        ?? nonEmptyString(editorState.name)
        ?? nonEmptyString(asRecord(submissionPayload.request)?.name)
        ?? nonEmptyString(submissionPayload.name)
        ?? '';

    if (card.payload_kind === 'md_intent' || modelId === 'molecular_dynamics') {
        const payloadIntent = asRecord(submissionPayload.intent)
            ?? (Object.keys(submissionPayload).length > 0 ? submissionPayload : null);
        const editorIntent = asRecord(editorState.intent);
        const mergedIntent: Record<string, unknown> | undefined = payloadIntent || editorIntent
            ? {
                ...(payloadIntent ?? {}),
                ...(editorIntent ?? {}),
                ...(resolvedName ? { name: resolvedName } : {}),
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
            }
            : undefined;

        const fallback: Record<string, unknown> = {};
        const intentInput = asRecord(mergedIntent?.input);
        const profileId = nonEmptyString(mergedIntent?.chemistry_profile_id)
            ?? nonEmptyString(intentInput?.chemistry_profile_id);
        const profileDigest = nonEmptyString(mergedIntent?.chemistry_profile_sha256)
            ?? nonEmptyString(intentInput?.chemistry_profile_sha256);
        if (profileId) fallback.md_selected_profile_id = profileId;
        if (profileDigest) fallback.md_selected_profile_digest = profileDigest;

        const sourceRef = asRecord(mergedIntent?.source_ref) ?? asRecord(intentInput?.source_ref);
        const sourceKind = nonEmptyString(sourceRef?.kind);
        const sourceId = nonEmptyString(sourceRef?.id);
        if (sourceKind === 'rcsb' && sourceId) {
            fallback.md_source_mode = 'rcsb';
            fallback.md_rcsb_id = sourceId;
        } else if (sourceKind === 'prediction' && sourceId) {
            fallback.md_source_mode = 'prediction';
            fallback.md_prediction_job_id = sourceId;
        } else if (sourceKind === 'design' && sourceId) {
            fallback.md_source_mode = 'design';
            fallback.md_design_id = sourceId;
        } else if (sourceKind === 'prior_md_input' && sourceId) {
            fallback.md_source_mode = 'prior_md_input';
            fallback.md_prior_job_id = sourceId;
        } else if (sourceKind === 'cm_candidate' && sourceId) {
            fallback.md_source_mode = 'cm_candidate';
            fallback.source_cm_request_id = sourceId;
            if (nonEmptyString(sourceRef?.cm_candidate_id)) {
                fallback.source_cm_candidate_id = sourceRef!.cm_candidate_id;
            }
        }

        const merged = mergeDefined(fallback, editorState);
        const mdForm = asRecord(merged.md_form);
        if (mdForm && resolvedName) {
            merged.md_form = { ...mdForm, jobName: resolvedName };
        }
        if (mergedIntent) merged.intent = mergedIntent;
        merged.name = resolvedName;
        merged.job_name = resolvedName;
        merged.model_id = modelId || 'molecular_dynamics';
        merged.mode = mode || 'simulate';
        merged.execution_target_id = executionTargetId;
        merged.execution_policy = executionPolicy;
        if (pinnedGpu !== null) merged.pinned_gpu = pinnedGpu;
        return merged;
    }

    if (card.payload_kind === 'cm_request' || modelId === 'conformational_mapping') {
        const payloadReq = asRecord(submissionPayload.request) ?? submissionPayload;
        const editorReq = asRecord(editorState.request);
        const backend = nonEmptyString(editorState.backend)
            ?? nonEmptyString(editorReq?.backend)
            ?? nonEmptyString(submissionPayload.backend)
            ?? nonEmptyString(payloadReq.backend)
            ?? (mode && mode !== 'map' ? mode : null);
        const mergedRequest: Record<string, unknown> = {
            ...mergeDefined(payloadReq, editorReq ?? {}),
            ...(backend ? { backend } : {}),
            ...(resolvedName ? { name: resolvedName } : {}),
            execution_target_id: executionTargetId,
            execution_policy: executionPolicy,
        };
        const merged = mergeDefined(payloadReq, editorState);
        if (backend) merged.backend = backend;
        merged.request = mergedRequest;
        merged.name = resolvedName;
        merged.job_name = resolvedName;
        merged.execution_target_id = executionTargetId;
        merged.execution_policy = executionPolicy;
        merged._cmAuthoritative = true;
        if (pinnedGpu !== null) merged.pinned_gpu = pinnedGpu;
        return merged;
    }

    const rawPayloadParams = asRecord(submissionPayload.params);
    const fallbackParams: Record<string, unknown> = rawPayloadParams
        ? { ...rawPayloadParams }
        : Object.fromEntries(
            Object.entries(submissionPayload).filter(([key]) =>
                !['name', 'model_id', 'mode', 'execution_target_id', 'execution_policy', 'pinned_gpu'].includes(key),
            ),
        );
    delete fallbackParams.remote_result_policy;

    if (submissionPayload.source_structure !== undefined && fallbackParams.source_structure === undefined) {
        fallbackParams.source_structure = submissionPayload.source_structure;
    }
    if (submissionPayload.sequence_design !== undefined && fallbackParams.sequence_design === undefined) {
        fallbackParams.sequence_design = submissionPayload.sequence_design;
    }
    if (submissionPayload.binder_round !== undefined && fallbackParams.binder_round === undefined) {
        fallbackParams.binder_round = submissionPayload.binder_round;
    }
    if (submissionPayload.native_sources !== undefined && fallbackParams.native_sources === undefined) {
        fallbackParams.native_sources = submissionPayload.native_sources;
    }

    const isDeNovo = isDeNovoModel(modelId)
        || isDeNovoModel(fallbackParams.template_model_id)
        || routeTemplate === DE_NOVO_TEMPLATE;

    if (isStructurePredictionCard(modelId, mode, routeTemplate)) {
        const inferredPredMethod = nonEmptyString(fallbackParams.pred_method)
            ?? nonEmptyString(routeParams.get('pred_method'))
            ?? derivePredMethodFromModelId(modelId);
        if (inferredPredMethod && fallbackParams.pred_method === undefined) {
            fallbackParams.pred_method = inferredPredMethod;
        }
        if (modelId === 'boltz_cp_experimental') {
            fallbackParams.pred_method = fallbackParams.pred_method ?? 'fold_cp';
            fallbackParams.structure_launch_variant = fallbackParams.structure_launch_variant ?? 'boltz_cp_experimental';
        }
    } else if (modelId === 'bindcraft2') {
        if (fallbackParams.denovo_generator === undefined) fallbackParams.denovo_generator = 'bindcraft2';
        fallbackParams.model_id = 'bindcraft2';
        fallbackParams.mode = mode || 'campaign';
    } else if (modelId === 'antibody_denovo' || modelId === 'template_antibody_denovo') {
        if (fallbackParams.denovo_generator === undefined) {
            if (mode === 'generator_backbone_refine') fallbackParams.denovo_generator = 'ppiflow';
            else if (mode === 'nanobody_binder' && (fallbackParams.diffusion_method === 'boltzgen' || fallbackParams.run_boltzgen_only)) {
                fallbackParams.denovo_generator = 'boltzgen';
            }
        }
    } else if (modelId === 'boltzgen' && mode === 'nanobody_binder' && !fallbackParams.native_generation_authoring && !editorState.native_generation_authoring) {
        if (fallbackParams.denovo_generator === undefined) fallbackParams.denovo_generator = 'boltzgen';
    }

    let merged = mergeDefined(fallbackParams, editorState);

    if (isDeNovo) {
        merged = deNovoSavedValues(modelId || merged.template_model_id || DE_NOVO_TEMPLATE, mode, {
            ...merged,
            pinned_gpu: pinnedGpu,
            execution_target_id: executionTargetId,
            execution_policy: executionPolicy,
            name: resolvedName,
            job_name: resolvedName,
        });
    }

    if (resolvedName) {
        merged.name = resolvedName;
        merged.job_name = resolvedName;
    } else {
        merged.name = merged.name ?? '';
        merged.job_name = merged.job_name ?? '';
    }

    if (modelId && merged.model_id === undefined) merged.model_id = modelId;
    if (mode && merged.mode === undefined) merged.mode = mode;
    if (modelId === 'bindcraft2') {
        merged.model_id = 'bindcraft2';
        merged.mode = nonEmptyString(editorState.mode) ?? (mode || 'campaign');
    }

    merged.execution_target_id = executionTargetId;
    merged.execution_policy = executionPolicy;
    merged.pinned_gpu = pinnedGpu;
    if (pinnedGpu !== null && (!Array.isArray(merged.pinned_gpus) || merged.pinned_gpus.length === 0)) {
        merged.pinned_gpus = [pinnedGpu];
    }

    return merged;
}

export interface BuildCardSaveRequestInput {
    cardName?: string;
    description?: string | null;
    experimentId?: string | null;
    cardState: ProjectJobCardState;
    draft: Record<string, unknown>;
    wizardMode: WizardMode;
    selectedTemplateId: string | null;
    selectedModelId: string | null;
    selectedModeId: string | null;
    jobName: string;
    params: Record<string, unknown>;
    workflowRequest?: Partial<Job> | null;
    executionTargetId?: string | null;
    executionPolicy?: ProjectJobCardExecutionPolicy;
    pinnedGpu?: number | null;
    existingCard?: ProjectJobCard | null;
}

export function buildCardSaveRequest(input: BuildCardSaveRequestInput): CreateProjectJobCardRequest {
    const {
        cardName,
        description,
        experimentId,
        cardState,
        draft,
        wizardMode,
        selectedTemplateId,
        selectedModelId,
        selectedModeId,
        jobName,
        params,
        workflowRequest,
        existingCard,
    } = input;

    const draftRecord = asRecord(draft) ?? {};
    const unwrappedEditor = unwrapEditorState(draftRecord);
    const nativeReq = asRecord(draftRecord.native_job_request);
    const isBc2Lifecycle = selectedTemplateId === 'binder_design'
        && unwrappedEditor.model_id === 'bindcraft2'
        && typeof unwrappedEditor.mode === 'string'
        && unwrappedEditor.mode !== 'campaign';

    const executionTargetId: string | null = input.executionTargetId !== undefined
        ? normalizeTargetId(input.executionTargetId)
        : isBc2Lifecycle && Object.hasOwn(unwrappedEditor, 'execution_target_id')
            ? normalizeTargetId(unwrappedEditor.execution_target_id)
            : readSessionExecutionTarget();

    const rawDraftPolicy = asRecord(asRecord(draftRecord.request)?.execution_policy)
        ?? asRecord(asRecord(unwrappedEditor.intent)?.execution_policy)
        ?? asRecord(unwrappedEditor.execution_policy)
        ?? asRecord(nativeReq?.execution_policy);
    const executionPolicy: ProjectJobCardExecutionPolicy = input.executionPolicy !== undefined
        ? { remote_result_policy: normalizeResultPolicy(input.executionPolicy.remote_result_policy) }
        : rawDraftPolicy
            ? { remote_result_policy: normalizeResultPolicy(rawDraftPolicy.remote_result_policy) }
            : submissionExecutionPolicy();

    const resolvedPinnedGpu = derivePinnedGpuFromDraft(input.pinnedGpu, nativeReq, unwrappedEditor, existingCard);

    const baseMetadata = {
        ...(description !== undefined ? { description } : {}),
        ...(experimentId !== undefined ? { experiment_id: experimentId } : {}),
        card_state: cardState,
        execution_target_id: executionTargetId,
        execution_policy: executionPolicy,
        pinned_gpu: resolvedPinnedGpu,
    };

    const fallbackName = nonEmptyString(cardName)
        ?? nonEmptyString(jobName)
        ?? extractDraftLauncherName(draftRecord)
        ?? nonEmptyString(existingCard?.name);

    if (
        selectedTemplateId === 'molecular_dynamics'
        || (!selectedTemplateId && wizardMode !== 'manual' && existingCard?.payload_kind === 'md_intent')
    ) {
        const resolvedName = fallbackName ?? 'molecular_dynamics';
        const existingIntent = existingCard?.payload_kind === 'md_intent'
            ? (asRecord(existingCard.submission_payload?.intent) ?? asRecord(existingCard.submission_payload))
            : null;
        const rawIntent = asRecord(unwrappedEditor.intent)
            ?? asRecord(draftRecord.intent)
            ?? existingIntent;
        const mdForm = asRecord(unwrappedEditor.md_form);
        const submissionPayload: Record<string, unknown> = rawIntent && Object.keys(rawIntent).length > 0
            ? {
                ...rawIntent,
                name: resolvedName,
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
            }
            : {
                schema_version: 'bms.md.launch-intent.v1',
                name: resolvedName,
                ...(nonEmptyString(unwrappedEditor.md_selected_profile_id) ? { chemistry_profile_id: unwrappedEditor.md_selected_profile_id } : {}),
                ...(nonEmptyString(unwrappedEditor.md_selected_profile_digest) ? { chemistry_profile_sha256: unwrappedEditor.md_selected_profile_digest } : {}),
                ...(mdForm ? { requested_settings: mdFormToRequestedSettings(mdForm) } : {}),
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
            };
        const isReady = Boolean(
            rawIntent
            && (
                rawIntent.schema_version === 'bms.md.launch-intent.v2'
                || (asRecord(rawIntent.source_ref) && nonEmptyString(rawIntent.chemistry_profile_id))
            ),
        );
        const editorState: Record<string, unknown> = {
            ...unwrappedEditor,
            name: resolvedName,
            job_name: resolvedName,
            ...(mdForm ? { md_form: { ...mdForm, jobName: resolvedName } } : {}),
            intent: submissionPayload,
            execution_target_id: executionTargetId,
            execution_policy: executionPolicy,
        };
        return {
            ...baseMetadata,
            name: resolvedName,
            payload_kind: 'md_intent' as ProjectJobCardPayloadKind,
            model_id: 'molecular_dynamics',
            mode: nonEmptyString(existingCard?.mode) ?? 'simulate',
            native_route: '/submit?template=molecular_dynamics',
            editor_state: editorState,
            submission_payload: submissionPayload,
            is_ready: isReady,
        };
    }

    if (
        selectedTemplateId === 'conformational_mapping'
        || (!selectedTemplateId && wizardMode !== 'manual' && existingCard?.payload_kind === 'cm_request')
    ) {
        const resolvedName = fallbackName ?? 'conformational_mapping';
        const existingReq = existingCard?.payload_kind === 'cm_request'
            ? (asRecord(existingCard.submission_payload?.request) ?? asRecord(existingCard.submission_payload) ?? {})
            : {};
        const rawReq = asRecord(draftRecord.request) ?? asRecord(unwrappedEditor.request) ?? existingReq;
        const backend = nonEmptyString(draftRecord.backend)
            ?? nonEmptyString(rawReq.backend)
            ?? nonEmptyString(existingCard?.mode)
            ?? 'protenix_v2_ensemble';
        const normalizedRequest: Record<string, unknown> = {
            ...rawReq,
            backend,
            name: resolvedName,
            execution_target_id: executionTargetId,
            execution_policy: executionPolicy,
        };
        const submissionPayload: Record<string, unknown> = {
            backend,
            request: normalizedRequest,
        };
        const editorState: Record<string, unknown> = {
            ...unwrappedEditor,
            backend,
            name: resolvedName,
            job_name: resolvedName,
            request: normalizedRequest,
            execution_target_id: executionTargetId,
            execution_policy: executionPolicy,
        };
        const isReady = Boolean(
            backend && (
                nonEmptyString(normalizedRequest.registered_snapshot_id)
                || nonEmptyString(normalizedRequest.registered_sequence_id)
                || nonEmptyString(normalizedRequest.protenix_snapshot_id)
                || nonEmptyString(normalizedRequest.opendde_snapshot_id)
                || nonEmptyString(normalizedRequest.bioemu2_snapshot_id)
                || (Array.isArray(normalizedRequest.registered_artifact_ids) && normalizedRequest.registered_artifact_ids.length > 0)
                || asRecord(normalizedRequest.run_record) !== null
            ),
        );
        return {
            ...baseMetadata,
            name: resolvedName,
            payload_kind: 'cm_request' as ProjectJobCardPayloadKind,
            model_id: 'conformational_mapping',
            mode: backend,
            native_route: '/submit?template=conformational_mapping',
            editor_state: editorState,
            submission_payload: submissionPayload,
            is_ready: isReady,
        };
    }

    if (selectedTemplateId === 'structure_prediction') {
        const resolvedName = fallbackName ?? 'structure_prediction';
        const editorFallback = Object.keys(unwrappedEditor).length > 0
            ? unwrappedEditor
            : (existingCard ? extractCardHydrationDraft(existingCard) : {});
        const existingSub = Object.keys(unwrappedEditor).length === 0 && existingCard?.payload_kind === 'core_job'
            ? asRecord(existingCard.submission_payload)
            : null;
        const effectiveNative = nativeReq ?? existingSub;
        const hasComplex = Array.isArray(editorFallback.complex_components) && editorFallback.complex_components.length > 0;
        const predMethod = nonEmptyString(editorFallback.pred_method)
            ?? derivePredMethodFromModelId(effectiveNative?.model_id ?? existingCard?.model_id)
            ?? 'boltz';
        const derivedTarget = deriveStructureModelFromPredMethod(predMethod, hasComplex);
        const resolvedModelId = nonEmptyString(effectiveNative?.model_id) ?? derivedTarget.modelId;
        const resolvedMode = nonEmptyString(effectiveNative?.mode) ?? derivedTarget.mode;
        const nativeRoute = `/submit?template=structure_prediction&pred_method=${encodeURIComponent(predMethod)}`;
        const submissionPayload: Record<string, unknown> = effectiveNative
            ? {
                ...effectiveNative,
                name: resolvedName,
                model_id: resolvedModelId,
                mode: resolvedMode,
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
                pinned_gpu: resolvedPinnedGpu,
            }
            : {
                name: resolvedName,
                model_id: resolvedModelId,
                mode: resolvedMode,
                params: { ...editorFallback },
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
                pinned_gpu: resolvedPinnedGpu,
            };
        const subParams = asRecord(submissionPayload.params) ?? {};
        const isReady = Boolean(
            effectiveNative
            && (
                nonEmptyString(subParams.sequence)
                || (Array.isArray(subParams.complex_components) && subParams.complex_components.length > 0)
                || (Array.isArray(subParams.sequence_batch_entries) && subParams.sequence_batch_entries.length > 0)
            ),
        );
        const editorState: Record<string, unknown> = {
            ...editorFallback,
            name: resolvedName,
            job_name: resolvedName,
            pred_method: predMethod,
            execution_target_id: executionTargetId,
            execution_policy: executionPolicy,
            pinned_gpu: resolvedPinnedGpu,
        };
        return {
            ...baseMetadata,
            name: resolvedName,
            payload_kind: 'core_job',
            model_id: resolvedModelId,
            mode: resolvedMode,
            native_route: nativeRoute,
            editor_state: editorState,
            submission_payload: submissionPayload,
            is_ready: isReady,
        };
    }

    if (selectedTemplateId === 'binder_design') {
        const editorFallback = Object.keys(unwrappedEditor).length > 0
            ? unwrappedEditor
            : (existingCard ? extractCardHydrationDraft(existingCard) : {});
        const resolvedName = fallbackName ?? (isBc2Lifecycle ? `BindCraft2 ${String(editorFallback.mode || 'action')}` : 'binder_design');
        const resolvedModelId = nonEmptyString(nativeReq?.model_id)
            ?? nonEmptyString(editorFallback.model_id)
            ?? nonEmptyString(existingCard?.model_id)
            ?? (editorFallback.denovo_generator === 'bindcraft2' ? 'bindcraft2' : editorFallback.denovo_generator === 'boltzgen' ? 'boltzgen' : 'antibody_denovo');
        const resolvedMode = nonEmptyString(nativeReq?.mode)
            ?? nonEmptyString(editorFallback.mode)
            ?? nonEmptyString(existingCard?.mode)
            ?? (resolvedModelId === 'bindcraft2' ? 'campaign' : 'antibody_denovo_pipeline');

        let submissionPayload: Record<string, unknown>;
        let isReady: boolean;
        if (nativeReq) {
            submissionPayload = {
                ...nativeReq,
                name: resolvedName,
                model_id: resolvedModelId,
                mode: resolvedMode,
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
                pinned_gpu: resolvedPinnedGpu,
            };
            isReady = true;
        } else if (isBc2Lifecycle) {
            const actionOptions = asRecord(editorFallback.bc2_action_options) ?? {};
            submissionPayload = {
                name: resolvedName,
                model_id: 'bindcraft2',
                mode: resolvedMode,
                params: {
                    bc2_source_job_id: editorFallback.bc2_source_job_id ?? '',
                    bc2_action_options: actionOptions,
                },
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
                pinned_gpu: resolvedPinnedGpu,
            };
            isReady = Boolean(nonEmptyString(editorFallback.bc2_source_job_id));
        } else if (resolvedModelId === 'bindcraft2') {
            const bc2Settings = asRecord(editorFallback.bindcraft2_settings) ?? {};
            submissionPayload = {
                name: resolvedName,
                model_id: 'bindcraft2',
                mode: resolvedMode,
                params: {
                    bindcraft2_settings: bc2Settings,
                    ...(nonEmptyString(editorFallback.target_pdb) ? { target_pdb: editorFallback.target_pdb } : {}),
                },
                ...(editorFallback.sequence_design !== undefined ? { sequence_design: editorFallback.sequence_design } : {}),
                ...(editorFallback.binder_round !== undefined ? { binder_round: editorFallback.binder_round } : {}),
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
                pinned_gpu: resolvedPinnedGpu,
            };
            isReady = Boolean(
                nonEmptyString(editorFallback.target_pdb)
                || nonEmptyString(bc2Settings.starting_pdb)
                || nonEmptyString(bc2Settings.target_pdb)
                || asRecord(bc2Settings.target) !== null,
            );
        } else {
            const cleanedParams = Object.fromEntries(
                Object.entries(editorFallback).filter(([key, value]) => !BINDER_EDITOR_ENVELOPE_KEYS.has(key) && value !== undefined),
            );
            submissionPayload = {
                name: resolvedName,
                model_id: resolvedModelId,
                mode: resolvedMode,
                params: cleanedParams,
                ...(editorFallback.sequence_design !== undefined ? { sequence_design: editorFallback.sequence_design } : {}),
                ...(editorFallback.binder_round !== undefined ? { binder_round: editorFallback.binder_round } : {}),
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
                pinned_gpu: resolvedPinnedGpu,
            };
            isReady = Boolean(
                nonEmptyString(editorFallback.target_pdb)
                || nonEmptyString(editorFallback.ppiflow_seed_complex_path)
                || nonEmptyString(editorFallback.ppiflow_seed_input_dir),
            );
        }

        const editorState: Record<string, unknown> = {
            ...editorFallback,
            name: resolvedName,
            job_name: resolvedName,
            model_id: resolvedModelId,
            mode: resolvedMode,
            execution_target_id: executionTargetId,
            execution_policy: executionPolicy,
            pinned_gpu: resolvedPinnedGpu,
        };
        return {
            ...baseMetadata,
            name: resolvedName,
            payload_kind: 'core_job',
            model_id: resolvedModelId,
            mode: resolvedMode,
            native_route: '/submit?template=binder_design',
            editor_state: editorState,
            submission_payload: submissionPayload,
            is_ready: isReady,
        };
    }

    if (selectedTemplateId === DE_NOVO_TEMPLATE) {
        const editorFallback = Object.keys(unwrappedEditor).length > 0
            ? unwrappedEditor
            : (existingCard ? extractCardHydrationDraft(existingCard) : {});
        const resolvedName = fallbackName ?? 'de_novo_design';
        const resolvedModelId = nonEmptyString(nativeReq?.model_id)
            ?? nonEmptyString(editorFallback.generator)
            ?? nonEmptyString(existingCard?.model_id)
            ?? DE_NOVO_TEMPLATE;
        const resolvedMode = nonEmptyString(nativeReq?.mode)
            ?? nonEmptyString(editorFallback.native_mode)
            ?? nonEmptyString(editorFallback.modification_mode)
            ?? nonEmptyString(existingCard?.mode)
            ?? 'generate';
        const submissionPayload: Record<string, unknown> = nativeReq
            ? {
                ...nativeReq,
                name: resolvedName,
                model_id: resolvedModelId,
                mode: resolvedMode,
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
                pinned_gpu: resolvedPinnedGpu,
            }
            : {
                name: resolvedName,
                model_id: resolvedModelId,
                mode: resolvedMode,
                params: { ...editorFallback },
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
                pinned_gpu: resolvedPinnedGpu,
            };
        const editorState: Record<string, unknown> = {
            ...editorFallback,
            name: resolvedName,
            job_name: resolvedName,
            execution_target_id: executionTargetId,
            execution_policy: executionPolicy,
            pinned_gpu: resolvedPinnedGpu,
        };
        return {
            ...baseMetadata,
            name: resolvedName,
            payload_kind: 'core_job',
            model_id: resolvedModelId,
            mode: resolvedMode,
            native_route: `/submit?template=${DE_NOVO_TEMPLATE}`,
            editor_state: editorState,
            submission_payload: submissionPayload,
            is_ready: Boolean(nativeReq && nonEmptyString(nativeReq.model_id) && nonEmptyString(nativeReq.mode)),
        };
    }

    if (wizardMode === 'manual' && selectedModelId) {
        const resolvedMode = nonEmptyString(selectedModeId)
            ?? nonEmptyString(workflowRequest?.mode)
            ?? nonEmptyString(existingCard?.mode)
            ?? 'default';
        const resolvedName = fallbackName ?? `${selectedModelId}_${resolvedMode}`;
        const nativeRoute = `/submit?model=${encodeURIComponent(selectedModelId)}&mode=${encodeURIComponent(resolvedMode)}`;
        const editorState: Record<string, unknown> = {
            ...unwrappedEditor,
            ...params,
            name: resolvedName,
            job_name: resolvedName,
            model_id: selectedModelId,
            mode: resolvedMode,
            execution_target_id: executionTargetId,
            execution_policy: executionPolicy,
            pinned_gpu: resolvedPinnedGpu,
        };
        const submissionPayload: Record<string, unknown> = workflowRequest
            ? {
                ...(workflowRequest as Record<string, unknown>),
                name: resolvedName,
                model_id: selectedModelId,
                mode: resolvedMode,
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
                pinned_gpu: resolvedPinnedGpu,
            }
            : {
                name: resolvedName,
                model_id: selectedModelId,
                mode: resolvedMode,
                params: { ...params },
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
                pinned_gpu: resolvedPinnedGpu,
            };
        return {
            ...baseMetadata,
            name: resolvedName,
            payload_kind: 'core_job',
            model_id: selectedModelId,
            mode: resolvedMode,
            native_route: nativeRoute,
            editor_state: editorState,
            submission_payload: submissionPayload,
            is_ready: Boolean(workflowRequest && nonEmptyString(resolvedName)),
        };
    }

    if (selectedTemplateId && !DEDICATED_TEMPLATES.includes(selectedTemplateId)) {
        const resolvedModelId = nonEmptyString(workflowRequest?.model_id) ?? `template_${selectedTemplateId}`;
        const resolvedMode = nonEmptyString(workflowRequest?.mode) ?? selectedTemplateId;
        const resolvedName = fallbackName ?? selectedTemplateId;
        const submissionPayload: Record<string, unknown> = workflowRequest
            ? {
                ...(workflowRequest as Record<string, unknown>),
                name: resolvedName,
                model_id: resolvedModelId,
                mode: resolvedMode,
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
                pinned_gpu: resolvedPinnedGpu,
            }
            : {
                name: resolvedName,
                model_id: resolvedModelId,
                mode: resolvedMode,
                params: { ...params },
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
                pinned_gpu: resolvedPinnedGpu,
            };
        return {
            ...baseMetadata,
            name: resolvedName,
            payload_kind: 'core_job',
            model_id: resolvedModelId,
            mode: resolvedMode,
            native_route: `/submit?template=${encodeURIComponent(selectedTemplateId)}`,
            editor_state: {
                ...unwrappedEditor,
                ...params,
                name: resolvedName,
                job_name: resolvedName,
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
                pinned_gpu: resolvedPinnedGpu,
            },
            submission_payload: submissionPayload,
            is_ready: Boolean(workflowRequest),
        };
    }

    if (existingCard) {
        const resolvedName = fallbackName ?? existingCard.name;
        return {
            ...baseMetadata,
            name: resolvedName,
            payload_kind: existingCard.payload_kind,
            model_id: existingCard.model_id,
            mode: existingCard.mode,
            native_route: existingCard.native_route,
            editor_state: {
                ...existingCard.editor_state,
                name: resolvedName,
                job_name: resolvedName,
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
            },
            submission_payload: {
                ...existingCard.submission_payload,
                name: resolvedName,
                execution_target_id: executionTargetId,
                execution_policy: executionPolicy,
            },
            is_ready: existingCard.is_ready,
        };
    }

    const resolvedName = fallbackName ?? 'job_card';
    return {
        ...baseMetadata,
        name: resolvedName,
        payload_kind: 'core_job',
        model_id: 'boltz2',
        mode: 'predict',
        native_route: '/submit?template=structure_prediction',
        editor_state: { ...unwrappedEditor, name: resolvedName, job_name: resolvedName },
        submission_payload: {
            name: resolvedName,
            model_id: 'boltz2',
            mode: 'predict',
            params: { ...params },
            execution_target_id: executionTargetId,
            execution_policy: executionPolicy,
            pinned_gpu: resolvedPinnedGpu,
        },
        is_ready: false,
    };
}

export interface SaveProjectJobCardOptions {
    draft: Record<string, unknown>;
    wizardMode: WizardMode;
    selectedTemplateId: string | null;
    selectedModelId: string | null;
    selectedModeId: string | null;
    jobName: string;
    params: Record<string, unknown>;
    workflowRequest?: Partial<Job> | null;
    cardName?: string;
    description?: string | null;
    experimentId?: string | null;
    executionTargetId?: string | null;
    executionPolicy?: ProjectJobCardExecutionPolicy;
    pinnedGpu?: number | null;
}

export function useProjectJobCard() {
    const [searchParams, setSearchParams] = useSearchParams();
    const queryClient = useQueryClient();

    const projectId = nonEmptyString(searchParams.get('project_id'));
    const cardId = nonEmptyString(searchParams.get('project_card_id'));
    const setupContextId = nonEmptyString(searchParams.get('setup_context_id'));
    const newCardFlag = searchParams.get('new_card');
    const isNewCardParam = newCardFlag === '1' || newCardFlag === 'true';

    const active = Boolean(projectId && (cardId || isNewCardParam) && !setupContextId);
    const isEditMode = active && Boolean(cardId);
    const isCreateMode = active && !cardId && isNewCardParam;

    const cardQuery = useQuery({
        queryKey: ['project-job-card', projectId, cardId],
        queryFn: ({ signal }) => getProjectJobCard(projectId as string, cardId as string, signal),
        enabled: isEditMode,
        retry: false,
        staleTime: 10_000,
    });

    const hubQuery = useQuery({
        queryKey: ['project-job-card-hub', projectId],
        queryFn: async ({ signal }) => {
            try {
                return await getProjectHub(projectId as string, { signal });
            } catch {
                return null;
            }
        },
        enabled: active,
        retry: false,
        staleTime: 30_000,
    });

    const card = isEditMode ? cardQuery.data : undefined;
    const identity = isEditMode && card && projectId ? `${projectId}:${card.id}` : null;
    const hydratedIdentityRef = useRef<string | null>(null);

    const [cardName, setCardName] = useState<string>('');
    const [experimentId, setExperimentId] = useState<string | null>(null);
    const [saving, setSaving] = useState(false);
    const [saveError, setSaveError] = useState<string | null>(null);
    const [saveConfirmation, setSaveConfirmation] = useState<string | null>(null);
    const lastLauncherNameRef = useRef<string | null>(null);

    const hydrateCardMetadata = useCallback((loadedCard: ProjectJobCard, resolvedName: string) => {
        setCardName(resolvedName);
        setExperimentId(loadedCard.experiment_id ?? null);
        lastLauncherNameRef.current = resolvedName;
        setSaveError(null);
        setSaveConfirmation(null);
    }, []);

    const updateCardName = useCallback((nextName: string) => {
        setCardName(nextName);
        setSaveConfirmation(null);
    }, []);

    const syncLauncherName = useCallback((emittedName: string | null) => {
        if (!emittedName) return;
        if (lastLauncherNameRef.current === emittedName) return;
        lastLauncherNameRef.current = emittedName;
        setCardName(emittedName);
    }, []);

    const updateExperimentId = useCallback((nextExperimentId: string | null) => {
        setExperimentId(nextExperimentId);
        setSaveConfirmation(null);
    }, []);

    const clearFeedback = useCallback(() => {
        setSaveError(null);
        setSaveConfirmation(null);
    }, []);

    const saveCard = useCallback(async (
        targetState: ProjectJobCardState,
        options: SaveProjectJobCardOptions,
    ): Promise<ProjectJobCard | null> => {
        if (!active || !projectId) {
            setSaveError('No active Project job card context.');
            return null;
        }
        setSaving(true);
        setSaveError(null);
        setSaveConfirmation(null);
        try {
            const effectiveName = options.cardName !== undefined ? options.cardName : cardName;
            const effectiveExperimentId = options.experimentId !== undefined ? options.experimentId : experimentId;
            const requestPayload = buildCardSaveRequest({
                ...options,
                cardName: effectiveName,
                experimentId: effectiveExperimentId,
                cardState: targetState,
                executionPolicy: options.executionPolicy ?? submissionExecutionPolicy(),
                existingCard: card ?? null,
            });

            const saveAsNewTemplate = Boolean(isEditMode && cardId && targetState === 'template' && card && card.card_state !== 'template');
            if (!isEditMode || !cardId || saveAsNewTemplate) {
                const created = await createProjectJobCard(projectId, requestPayload);
                await queryClient.invalidateQueries({ queryKey: ['project-job-cards', projectId] });
                await queryClient.invalidateQueries({ queryKey: ['project-hub', projectId] });

                if (!saveAsNewTemplate) {
                    const createdIdentity = `${projectId}:${created.id}`;
                    hydratedIdentityRef.current = createdIdentity;
                    queryClient.setQueryData(['project-job-card', projectId, created.id], created);
                    setCardName(created.name);
                    setExperimentId(created.experiment_id ?? null);
                    const nextParams = new URLSearchParams(searchParams);
                    nextParams.set('project_id', projectId);
                    nextParams.set('project_card_id', created.id);
                    nextParams.delete('new_card');
                    setSearchParams(nextParams, { replace: true });
                    setSaveConfirmation(
                        targetState === 'staged'
                            ? `Created & staged ${created.name}.`
                            : targetState === 'template'
                                ? `Saved template ${created.name}.`
                                : `Saved draft ${created.name}.`,
                    );
                } else {
                    setSaveConfirmation(`Saved new template ${created.name}.`);
                }
                return created;
            }

            const updatePayload: UpdateProjectJobCardRequest = {
                name: requestPayload.name,
                description: requestPayload.description,
                experiment_id: requestPayload.experiment_id,
                card_state: requestPayload.card_state,
                payload_kind: requestPayload.payload_kind,
                model_id: requestPayload.model_id,
                mode: requestPayload.mode,
                native_route: requestPayload.native_route,
                editor_state: requestPayload.editor_state,
                submission_payload: requestPayload.submission_payload,
                execution_target_id: requestPayload.execution_target_id,
                execution_policy: requestPayload.execution_policy,
                pinned_gpu: requestPayload.pinned_gpu,
                is_ready: requestPayload.is_ready,
            };
            const updated = await updateProjectJobCard(projectId, cardId, updatePayload);
            queryClient.setQueryData(['project-job-card', projectId, cardId], updated);
            await queryClient.invalidateQueries({ queryKey: ['project-job-cards', projectId] });
            await queryClient.invalidateQueries({ queryKey: ['project-hub', projectId] });
            setCardName(updated.name);
            setExperimentId(updated.experiment_id ?? null);
            setSaveConfirmation(
                targetState === 'staged'
                    ? `Saved & staged ${updated.name}.`
                    : targetState === 'template'
                        ? `Updated template ${updated.name}.`
                        : `Saved draft ${updated.name}.`,
            );
            return updated;
        } catch (error) {
            setSaveError(projectManagerErrorMessage(error));
            return null;
        } finally {
            setSaving(false);
        }
    }, [active, card, cardId, cardName, experimentId, isEditMode, projectId, queryClient, searchParams, setSearchParams]);

    const projectName = hubQuery.data?.project?.name || projectId || '';
    const experiments: ProjectHubExperimentSummary[] = useMemo(
        () => hubQuery.data?.project?.experiments ?? [],
        [hubQuery.data?.project?.experiments],
    );

    return {
        active,
        isEditMode,
        isCreateMode,
        projectId,
        cardId,
        card,
        identity,
        hydratedIdentityRef,
        isLoading: isEditMode && cardQuery.isLoading,
        error: isEditMode ? cardQuery.error : null,
        projectName,
        experiments,
        cardName,
        experimentId,
        saving,
        saveError,
        saveConfirmation,
        hydrateCardMetadata,
        updateCardName,
        syncLauncherName,
        updateExperimentId,
        clearFeedback,
        saveCard,
    };
}
