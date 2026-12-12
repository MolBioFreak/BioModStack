import type { Dispatch, MutableRefObject, SetStateAction } from 'react';
import { EXECUTION_TARGET_STORAGE_KEY } from '../../lib/api';
import { isAntibodyPipelineMode } from '../../lib/antibodyModes';
import { hydrateBinderRound } from '../../lib/binderRound';
import { stripBlobRefsForResubmission } from '../../lib/blobRefs';
import type { BC2ShellSourceHandoff } from '../../lib/binderShell';
import { deNovoEditorState } from '../../lib/deNovoAuthoring';
import { type initialExecutionPolicy, normalizeResultPolicy, setDraftExecutionPolicy } from '../../lib/executionPolicy';
import { buildConformationalMappingCloneInitialValues } from './cmCloneHydration';
import { fampnnUserParams } from '../../components/FampnnAnalysisControls';
import {
    DE_NOVO_TEMPLATE,
    deNovoNavigation,
    deNovoSavedValues,
    isDeNovoModel,
    type DeNovoNavigationState,
} from '../../components/deNovoWorkflowRoute';
import {
    canonicalLauncherTemplateId,
    isDedicatedLauncherTemplate,
} from '../../components/jobSubmissionTemplateState.js';
import { DEDICATED_TEMPLATE_BY_MODEL_ID } from './jobSubmissionHelpers';

export type WizardMode = 'templates' | 'experimental' | 'manual';

export interface JobSubmissionRoutingSetters {
    setWizardMode: Dispatch<SetStateAction<WizardMode>>;
    setSelectedTemplateId: (id: string | null) => void;
    setSelectedTemplateIdInternal: Dispatch<SetStateAction<string | null>>;
    pendingTemplateRoute: MutableRefObject<string | null | undefined>;
    setSelectedModelId: Dispatch<SetStateAction<string | null>>;
    setSelectedModeId: Dispatch<SetStateAction<string | null>>;
    setJobName: Dispatch<SetStateAction<string>>;
    setClonedValues: Dispatch<SetStateAction<Record<string, UntypedApiValue> | undefined>>;
    setParams: Dispatch<SetStateAction<Record<string, UntypedApiValue>>>;
    setDedicatedTemplateVersion: Dispatch<SetStateAction<number>>;
    setInitialReturnPolicy: Dispatch<SetStateAction<ReturnType<typeof initialExecutionPolicy>>>;
    navigateDeNovo: (state: DeNovoNavigationState, replace?: boolean) => void;
    setBinderInitialDraft: Dispatch<SetStateAction<Record<string, UntypedApiValue> | undefined>>;
    binderDraftRef: MutableRefObject<Record<string, UntypedApiValue> | undefined>;
    binderNativeDrafts: MutableRefObject<Record<string, Record<string, UntypedApiValue>>>;
}

export const applyClonedJobDataAction = (
    rawData: UntypedApiValue,
    setters: JobSubmissionRoutingSetters,
): void => {
    const {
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
    } = setters;

    const data = { ...rawData };
    // A saved Local choice must clear any unrelated launcher target.
    if (data.execution_target_id) {
        sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, data.execution_target_id);
    } else {
        sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
    }
    window.dispatchEvent(new Event('bms:execution-target-change'));
    delete data.execution_plan_approval;
    data.params = stripBlobRefsForResubmission(fampnnUserParams(data.params || {}));
    if (['bindcraft2', 'boltzgen', 'ppiflow', 'antibody_denovo', 'template_antibody_denovo'].includes(data.model_id)
        || (data.model_id === 'opendde' && data.mode === 'design_backbone')) {
        data.params.binder_round = data.binder_round ?? null;
    } else if (data.binder_round) {
        data.params.binder_round = data.binder_round;
    }
    if (data.sequence_design !== undefined) data.params.sequence_design = data.sequence_design;
    if (data.source_structure) data.params.source_structure = data.source_structure;
    delete data.params.remote_result_policy;
    console.log('Loading cloned job data:', data);

    if (data.name) setJobName(data.name);

    if (data.model_id === 'bindcraft2') {
        setWizardMode('templates');
        setSelectedTemplateId('binder_design');
        setClonedValues({ ...data.params, name: data.name, job_name: data.name, model_id: data.model_id, denovo_generator: 'bindcraft2', mode: data.mode });
    } else if (
        data.model_id === 'antibody_denovo'
        || data.model_id === 'template_antibody_denovo'
        || data.mode === 'antibody_denovo'
        || isAntibodyPipelineMode(data.mode)
        || data.params?.antibody_pipeline_steps
    ) {
        setWizardMode('templates');
        setSelectedTemplateId('binder_design');
        setClonedValues({ ...data.params, name: data.name, ...(data.mode !== undefined ? { mode: data.mode } : {}) });
    } else if (
        (data.params?.mutagenesis_variants || data.params?.mutation_variant)
        && ['boltz2', 'esmfold2', 'protenix', 'opendde', 'boltz_cp_experimental'].includes(data.model_id)
        && !(data.model_id === 'opendde' && data.mode === 'design_backbone')
    ) {
        setWizardMode('templates');
        setSelectedTemplateId('structure_prediction');
        // Expanded child Jobs retain only their own sequence and components, not the library.
        const variants = data.params.mutation_variant && data.params.sequence
            ? [{
                ...data.params.mutation_variant,
                name: data.params.sequence_name || data.params.mutation_variant.name,
                sequence: data.params.sequence,
                mutations: [],
                complex_components: data.params.complex_components,
            }]
            : data.params.mutagenesis_variants;
        const predMethod = data.model_id === 'esmfold2'
            ? 'esmfold2'
            : data.model_id === 'protenix'
                ? 'protenix'
                : data.model_id === 'opendde'
                    ? 'opendde'
                    : data.model_id === 'boltz_cp_experimental'
                        ? 'fold_cp'
                        : 'boltz';
        setClonedValues({
            ...data.params,
            name: data.name,
            model_id: data.model_id,
            pred_method: predMethod,
            mutagenesis_variants: variants,
            open_mutagenesis_panel: true,
        });
        setDedicatedTemplateVersion((version) => version + 1);
    } else if (data.model_id === 'boltz_cp_experimental') {
        // 3. Fold-CP reopens as a predictor inside Structure Prediction.
        setWizardMode('templates');
        setSelectedTemplateId('structure_prediction');
        setClonedValues({
            ...data.params,
            ...(Object.hasOwn(data, 'source_structure') && data.source_structure !== undefined ? { source_structure: data.source_structure } : {}),
            name: data.name,
            pred_method: 'fold_cp',
            execution_target_id: data.execution_target_id ?? null,
        });
        setDedicatedTemplateVersion((version) => version + 1);
    } else if (data.model_id === 'esmfold2') {
        // 4. ESMFold2 compatibility IDs reopen the parent Structure Prediction workflow.
        setWizardMode('templates');
        setSelectedTemplateId('structure_prediction');
        setClonedValues({
            ...data.params,
            ...(Object.hasOwn(data, 'source_structure') && data.source_structure !== undefined ? { source_structure: data.source_structure } : {}),
            name: data.name,
            pred_method: 'esmfold2',
        });
        setDedicatedTemplateVersion((version) => version + 1);
    } else if (data.model_id === 'molecular_dynamics') {
        setWizardMode('templates');
        setSelectedTemplateId('molecular_dynamics');
        setClonedValues({
            ...data.params,
            name: data.name,
            job_name: data.name,
            source_job_id: data.source_job_id,
            execution_target_id: data.execution_target_id ?? null,
            execution_policy: data.execution_policy ?? { remote_result_policy: 'manual' },
        });
    } else if (data.model_id === 'boltzgen' && data.mode === 'nanobody_binder' && !data.params?.native_generation_authoring) {
        setWizardMode('templates');
        setSelectedTemplateId('binder_design');
        setClonedValues({ ...data.params, name: data.name, denovo_generator: 'boltzgen' });
    } else if (data.model_id === 'conformational_mapping') {
        // 6. Canonical conformational-mapping jobs reopen from admitted CM request authority.
        sessionStorage.removeItem('bms.conformational-mapping.launcher.v1');
        const cmInitialValues = buildConformationalMappingCloneInitialValues(data);
        if (cmInitialValues.execution_target_id && typeof cmInitialValues.execution_target_id === 'string') {
            sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, cmInitialValues.execution_target_id);
        } else {
            sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
        }
        window.dispatchEvent(new Event('bms:execution-target-change'));
        const cmPolicy = cmInitialValues.execution_policy as { remote_result_policy?: unknown } | undefined;
        if (cmPolicy) {
            const normalizedPolicy = { remote_result_policy: normalizeResultPolicy(cmPolicy.remote_result_policy) };
            setInitialReturnPolicy(normalizedPolicy);
            setDraftExecutionPolicy(normalizedPolicy);
        }
        setWizardMode('templates');
        setSelectedTemplateId('conformational_mapping');
        setClonedValues(cmInitialValues as Record<string, UntypedApiValue>);
        setDedicatedTemplateVersion((version) => version + 1);
        setJobName(String(cmInitialValues.name || data.name || 'Conformational mapping'));
    } else if (isDeNovoModel(data.model_id) || isDeNovoModel(data.params?.template_model_id)) {
        const draft = deNovoSavedValues(data.model_id, data.mode, {
            ...data.params,
            pinned_gpu: data.pinned_gpu,
            ...(Object.hasOwn(data, 'sequence_design') ? { sequence_design: data.sequence_design } : {}),
            ...(!Object.hasOwn(data, 'sequence_design') && !Object.hasOwn(data.params, 'sequence_design') ? { sequence_design_omitted: true } : {}),
            ...(Object.hasOwn(data, 'native_sources') ? { native_sources: data.native_sources } : {}),
            ...(Object.hasOwn(data, 'source_structure') ? { source_structure: data.source_structure } : {}),
            ...(Object.hasOwn(data, 'execution_policy') ? { execution_policy: data.execution_policy } : {}),
            execution_target_id: data.execution_target_id ?? null,
            name: data.name,
            job_name: data.name,
        });
        setWizardMode('templates');
        pendingTemplateRoute.current = DE_NOVO_TEMPLATE;
        setSelectedTemplateIdInternal(DE_NOVO_TEMPLATE);
        setSelectedModelId(null);
        setSelectedModeId(null);
        if (data.execution_policy) {
            setInitialReturnPolicy({ remote_result_policy: normalizeResultPolicy(data.execution_policy.remote_result_policy) });
        }
        setClonedValues(draft);
        setDedicatedTemplateVersion((version) => version + 1);
        navigateDeNovo(deNovoNavigation(draft), true);
    } else if (data.model_id === 'opendde' && data.mode === 'design_backbone') {
        const cloned = {
            ...(data.params ?? {}),
            ...(Object.hasOwn(data, 'source_structure') && data.source_structure !== undefined ? { source_structure: data.source_structure } : {}),
        };
        setWizardMode('manual');
        setSelectedTemplateId(null);
        setSelectedModelId('opendde');
        setSelectedModeId('design_backbone');
        setClonedValues(cloned);
        setParams(cloned);
    } else if (['boltz2', 'protenix', 'opendde'].includes(data.model_id) && (data.source_structure || ['predict', 'complex'].includes(data.mode))) {
        setWizardMode('templates');
        setSelectedTemplateId('structure_prediction');
        setClonedValues({
            ...data.params,
            ...(Object.hasOwn(data, 'source_structure') && data.source_structure !== undefined ? { source_structure: data.source_structure } : {}),
            name: data.name,
            pred_method: data.params.pred_method ?? (data.model_id === 'boltz2' ? 'boltz' : data.model_id === 'opendde' ? 'opendde' : 'protenix'),
        });
        setDedicatedTemplateVersion((version) => version + 1);
    } else {
        // 7. Manual Mode
        const cloned = {
            ...(data.params ?? {}),
            ...(Object.hasOwn(data, 'source_structure') && data.source_structure !== undefined ? { source_structure: data.source_structure } : {}),
        };
        setWizardMode('manual');
        setSelectedTemplateId(null);
        setSelectedModelId(data.model_id);
        setSelectedModeId(data.mode);
        setClonedValues(cloned);
        setParams(cloned);
    }
};

export const routeUserTemplateAction = (
    rawTemplate: UntypedApiValue,
    visibleApiTemplates: UntypedApiValue[],
    setters: JobSubmissionRoutingSetters,
): void => {
    const {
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
    } = setters;

    let template = rawTemplate;
    if (isDeNovoModel(template.model_id) || isDeNovoModel(template.base_template_id)) {
        template = { ...template, params: deNovoEditorState(template.params ?? {}) };
    }
    const loadedJobName = Object.hasOwn(template.params ?? {}, 'job_name') ? String(template.params.job_name ?? '')
        : Object.hasOwn(template.params ?? {}, 'name') ? String(template.params.name ?? '') : String(template.name ?? '');
    // Explicit Load replaces the whole authoring envelope. Cross-engine drafts
    // are navigation history, never an override of an explicitly loaded file.
    setBinderInitialDraft(undefined);
    binderDraftRef.current = template.params?.binder_workflow_draft;
    binderNativeDrafts.current = { ...template.params?.binder_native_drafts };
    if (Object.hasOwn(template.params ?? {}, 'execution_target_id')) {
        if (template.params.execution_target_id) sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, template.params.execution_target_id);
        else sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
        window.dispatchEvent(new Event('bms:execution-target-change'));
    }
    if (template.model_id === 'bindcraft2' && template.mode && template.mode !== 'campaign') {
        setWizardMode('templates');
        setSelectedTemplateId('binder_design');
        setClonedValues({ ...template.params, model_id: 'bindcraft2', mode: template.mode });
        setDedicatedTemplateVersion((version) => version + 1);
        return;
    }
    if (isDeNovoModel(template.model_id) || isDeNovoModel(template.base_template_id)) {
        if (template.params?.execution_policy) {
            setInitialReturnPolicy({ remote_result_policy: normalizeResultPolicy(template.params.execution_policy.remote_result_policy) });
        }
        const draft = deNovoSavedValues(template.model_id ?? template.base_template_id, template.mode, {
            ...template.params,
            job_name: loadedJobName,
        });
        setWizardMode('templates');
        pendingTemplateRoute.current = DE_NOVO_TEMPLATE;
        setSelectedTemplateIdInternal(DE_NOVO_TEMPLATE);
        setSelectedModelId(null);
        setSelectedModeId(null);
        setClonedValues(draft);
        setDedicatedTemplateVersion((version) => version + 1);
        navigateDeNovo(deNovoNavigation(draft), true);
        return;
    }
    // Historical generic BoltzGen templates can carry the old antibody card
    // identity. The explicit native model/mode remains the scientific owner.
    if (template.model_id === 'boltzgen' && template.mode && template.mode !== 'nanobody_binder') {
        setWizardMode('manual');
        setSelectedTemplateId(null);
        setSelectedModelId(template.model_id);
        setSelectedModeId(template.mode);
        setClonedValues(template.params || {});
        setParams(template.params || {});
        setJobName(loadedJobName);
        return;
    }
    // OpenDDE v2-CO masked backbone design templates route to Binder/Backbone Design, never Structure Prediction.
    if (
        template.model_id === 'opendde'
        && (template.mode === 'design_backbone' || template.params?.opendde_design_task || template.params?.denovo_generator === 'opendde_co')
    ) {
        setWizardMode('manual');
        setSelectedTemplateId(null);
        setSelectedModelId('opendde');
        setSelectedModeId('design_backbone');
        setClonedValues(template.params || {});
        setParams(template.params || {});
        setJobName(loadedJobName);
        return;
    }
    const rawApiTemplateId = typeof template.base_template_id === 'string' ? template.base_template_id : null;
    const apiTemplateId = rawApiTemplateId === 'boltz_cp_experimental'
        ? 'structure_prediction'
        : canonicalLauncherTemplateId(rawApiTemplateId);
    const matchedApiTemplate = apiTemplateId
        ? visibleApiTemplates.find((candidate: UntypedApiValue) => candidate.id === apiTemplateId)
        : null;
    if (matchedApiTemplate) {
        if (apiTemplateId === 'conformational_mapping') {
            sessionStorage.removeItem('bms.conformational-mapping.launcher.v1');
        }
        setWizardMode(matchedApiTemplate.experimental ? 'experimental' : 'templates');
        setSelectedTemplateId(apiTemplateId);
        setClonedValues({
            ...(matchedApiTemplate.preset_params || {}),
            ...(template.params || {}),
            job_name: loadedJobName,
            name: loadedJobName,
        });
        setParams({ ...(matchedApiTemplate.preset_params || {}), ...(template.params || {}) });
        setJobName(loadedJobName);
        setSelectedModelId(null);
        setSelectedModeId(null);
        return;
    }

    const dedicatedTemplateId =
        (isDedicatedLauncherTemplate(apiTemplateId) && apiTemplateId) ||
        (template.model_id === 'boltzgen' && template.mode === 'nanobody_binder' && !template.params?.native_generation_authoring
            ? 'binder_design'
            : template.model_id
                ? DEDICATED_TEMPLATE_BY_MODEL_ID[template.model_id]
                : null);

    if (dedicatedTemplateId) {
        const templateModelId = template.model_id || template.params?.template_model_id;
        const isLegacyEsmfold2 = templateModelId === 'esmfold2';
        const isOpenDDEBackbone = templateModelId === 'opendde'
            && (template.mode === 'design_backbone' || Boolean(template.params?.opendde_design_task) || template.params?.denovo_generator === 'opendde_co');
        const isLegacyOpendde = templateModelId === 'opendde' && !isOpenDDEBackbone;
        const isLegacyFoldCp = templateModelId === 'boltz_cp_experimental' || rawApiTemplateId === 'boltz_cp_experimental';
        const isLegacyBoltzGen = templateModelId === 'boltzgen';
        if (dedicatedTemplateId === 'conformational_mapping') {
            sessionStorage.removeItem('bms.conformational-mapping.launcher.v1');
        }
        setWizardMode('templates');
        setSelectedTemplateId(dedicatedTemplateId);
        setDedicatedTemplateVersion((prev) => prev + 1);
        setClonedValues({
            ...template.params,
            name: loadedJobName,
            job_name: loadedJobName,
            template_model_id: isLegacyEsmfold2 || isLegacyOpendde || isLegacyFoldCp || isLegacyBoltzGen ? undefined : templateModelId,
            modification_mode: templateModelId === 'protein_local_redesign'
                ? 'redesign_structure'
                : template.params?.modification_mode,
            ...(isLegacyEsmfold2 ? { pred_method: 'esmfold2' } : {}),
            ...(isLegacyOpendde ? { pred_method: 'opendde' } : {}),
            ...(isLegacyFoldCp ? { pred_method: 'fold_cp' } : {}),
            ...(isLegacyBoltzGen ? { denovo_generator: 'boltzgen' } : {}),
            ...(templateModelId === 'bindcraft2' ? { denovo_generator: 'bindcraft2', model_id: 'bindcraft2', mode: template.mode ?? template.params?.mode ?? 'campaign' } : {}),
            structure_launch_variant: template.params?.structure_launch_variant,
        });
        setJobName(loadedJobName);
        setSelectedModelId(null);
        setSelectedModeId(null);
        setParams({});
        return;
    }

    setWizardMode('manual');
    setSelectedTemplateId(null);
    setClonedValues(fampnnUserParams(template.params || {}));
    setParams(fampnnUserParams(template.params || {}));
    if (template.model_id) setSelectedModelId(template.model_id);
    if (template.mode) setSelectedModeId(template.mode);
    setJobName(loadedJobName);
};

export const buildBinderNativeRouteDestination = (
    route: UntypedApiValue,
    binderDraft: Record<string, UntypedApiValue> | undefined,
    binderNativeDrafts: Record<string, Record<string, UntypedApiValue>>,
): Record<string, UntypedApiValue> => {
    const destinationKey = 'templateId' in route ? route.templateId : `${route.modelId}:${route.mode}`;
    const inherited: Record<string, UntypedApiValue> = binderDraft ? hydrateBinderRound(binderDraft) : {};
    const sources = route.sources as BC2ShellSourceHandoff | undefined;
    if (sources?.bc2 || sources?.framework) inherited.binder_source_handoff = sources;
    const boltzgenHandoffModes = [
        'protein_binder', 'antibody_binder', 'nanobody_binder', 'peptide', 'peptide_binder',
        'ligand_binder', 'ntp_binder', 'scaffold_around_ligand',
    ];
    const ppiflowHandoffModes = ['protein_binder', 'antibody_binder', 'nanobody_binder', 'peptide', 'peptide_binder'];
    const isBoltzgenHandoff = 'modelId' in route && route.modelId === 'boltzgen' && boltzgenHandoffModes.includes(route.mode);
    const isPpiflowHandoff = 'modelId' in route && route.modelId === 'ppiflow' && ppiflowHandoffModes.includes(route.mode);
    const isOpenDDEHandoff = 'modelId' in route && route.modelId === 'opendde' && route.mode === 'design_backbone';
    // Only native fields shared by these contracts inherit sources.
    // Never turn context into a seed complex or infer binder chain roles.
    if (isBoltzgenHandoff || isPpiflowHandoff || isOpenDDEHandoff) {
        const target = route.sources?.target;
        if (isOpenDDEHandoff) {
            inherited.opendde_checkpoint = 'opendde_v2_co';
            inherited.opendde_design_task = 'binder_design';
            inherited.opendde_preserve_original_unk_cif = true;
        }
        if (target) {
            const targetReference = {
                name: target.name || target.path,
                ...target.reference,
                path: target.path,
                ...(target.modelNumber == null ? {} : { modelNumber: target.modelNumber }),
            };
            const alreadyMaterializedModel = Boolean(
                target.reference?.derivedFrom && target.modelNumber != null && target.reference.modelNumber === target.modelNumber,
            );
            const deferNativeModelMaterialization = route.modelId === 'boltzgen' && target.modelNumber != null && !alreadyMaterializedModel;
            if (target.reference || deferNativeModelMaterialization) {
                inherited.target_source = target.reference
                    ? { ...target.reference, path: target.reference.path || target.path, name: target.reference.name || target.name || target.path }
                    : { name: target.name || target.path, path: target.path };
            }
            if ('modelNumber' in target) inherited.target_model_number = target.modelNumber;
            if ('chain' in target) inherited.selected_chain = target.chain;
            if ('residues' in target) inherited.selected_residues = target.residues;
            if (isOpenDDEHandoff) {
                inherited.opendde_target_structure_path = target.path;
                inherited.opendde_target_structure_path_source_reference = targetReference;
                if (target.modelNumber != null) inherited.opendde_target_model_number = target.modelNumber;
                if (target.chain) inherited.opendde_target_chains = target.chain;
            } else {
                if (target.chain && route.modelId === 'boltzgen') inherited.target_chains = target.chain;
                if (target.chain && route.modelId === 'ppiflow' && route.mode === 'protein_binder') inherited.target_chain = target.chain;
                if (!deferNativeModelMaterialization) {
                    inherited.target_pdb = target.path;
                    inherited.target_pdb_source_reference = targetReference;
                }
            }
        }
        if (route.sources?.framework) {
            const reference = sources?.bc2?.references.scaffold;
            const frameworkRef = reference && reference.path === route.sources.framework.path
                ? { ...reference.source, path: reference.path }
                : { name: route.sources.framework.name || 'Scaffold framework', path: route.sources.framework.path };
            if (route.modelId === 'ppiflow' && ['antibody_binder', 'nanobody_binder'].includes(route.mode)) {
                inherited.framework_pdb = route.sources.framework.path;
                inherited.framework_pdb_source_reference = frameworkRef;
            } else if (route.modelId === 'boltzgen' && ['scaffold_around_ligand', 'antibody_binder', 'nanobody_binder'].includes(route.mode)) {
                inherited.scaffold_path = route.sources.framework.path;
                inherited.scaffold_path_source_reference = frameworkRef;
            } else if (isOpenDDEHandoff) {
                inherited.framework_pdb = route.sources.framework.path;
                inherited.framework_pdb_source_reference = frameworkRef;
            }
        }
        if (route.modelId === 'ppiflow' && ['antibody_binder', 'nanobody_binder'].includes(route.mode) && route.sources?.target?.chain) {
            inherited.antigen_chain = route.sources.target.chain;
        }
    }
    const destination = { ...inherited, ...(binderNativeDrafts[destinationKey] ?? {}), ...route.initialDraft };
    for (const field of ['target_pdb', 'framework_pdb', 'scaffold_path', 'opendde_target_structure_path', 'opendde_motif_structure_path']) {
        const reference = destination[`${field}_source_reference`];
        if (reference?.path !== destination[field]) delete destination[`${field}_source_reference`];
    }
    const activeTargetPath = destination.target_pdb ?? destination.boltzgen_target_pdb_path ?? destination.opendde_target_structure_path;
    if (activeTargetPath) {
        if (destination.target_source?.path !== activeTargetPath) delete destination.target_source;
    } else if (destination.target_model_number == null) {
        delete destination.target_source;
    }
    return destination;
};
