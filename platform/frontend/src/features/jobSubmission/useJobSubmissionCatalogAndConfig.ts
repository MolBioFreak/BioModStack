import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
    fetchInputPresets,
    fetchModelById,
    fetchModels,
    fetchTemplateById,
    fetchTemplates,
    type Job,
} from '../../lib/api';
import type { FrustratometerSettings } from '../../lib/frustratometerApi';
import {
    launcherExperimentalTemplates,
    launcherWorkflowTemplates,
    visibleLauncherTemplates,
} from '../../lib/launcherCatalog';
import {
    fetchNativeGenerationInventory,
    type NativeBinderModel,
} from '../../lib/nativeBinderAuthoring';
import { fampnnUserParams } from '../../components/FampnnAnalysisControls';
import {
    mergeFrustratometerLaunchParams,
    resolveFrustratometerWorkflowId,
} from '../../components/frustratometer/frustratometerLaunchParams';
import { isDedicatedLauncherTemplate } from '../../components/jobSubmissionTemplateState.js';
import type { LigandEntry } from '../../components/LigandSelector';
import { useModelIntegrationConfig } from '../../components/ModelIntegrationControl';
import {
    computeFampnnError,
    groupParamsByUiGroup,
    HIDDEN_MANUAL_MODEL_IDS,
    PREFERRED_WORKFLOW_ORDER,
} from './jobSubmissionHelpers';
import { buildWorkflowRequestPayload } from './jobSubmissionRequestBuilder';
import type { WizardMode } from './jobSubmissionRouting';

interface UseJobSubmissionCatalogAndConfigInput {
    wizardMode: WizardMode;
    selectedTemplateId: string | null;
    selectedModelId: string | null;
    selectedModeId: string | null;
    jobName: string;
    params: Record<string, UntypedApiValue>;
    ligands: LigandEntry[];
    explicitRunFrustratometer: boolean | undefined;
    frustratometerSettings: FrustratometerSettings;
    fampnnOverrides: UntypedApiValue;
}

export function useJobSubmissionCatalogAndConfig(input: UseJobSubmissionCatalogAndConfigInput) {
    const {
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
    } = input;

    const { data: modelsData } = useQuery({
        queryKey: ['models', 'compact'],
        queryFn: ({ signal }) => fetchModels(undefined, signal, true),
    });
    const { data: templatesData } = useQuery({
        queryKey: ['templates'],
        queryFn: () => fetchTemplates(),
    });

    const visibleApiTemplates = useMemo(() => visibleLauncherTemplates(
        templatesData?.data ?? [],
        Boolean((window as UntypedApiValue).__DEBUG_MODE__),
    ), [templatesData]);
    const workflowTemplateCards = useMemo(() => {
        const combined = [...visibleApiTemplates.filter((t: UntypedApiValue) => !t.experimental), ...launcherWorkflowTemplates];
        return combined.sort((left: UntypedApiValue, right: UntypedApiValue) => {
            const leftIdx = PREFERRED_WORKFLOW_ORDER.indexOf(left.id);
            const rightIdx = PREFERRED_WORKFLOW_ORDER.indexOf(right.id);
            return (leftIdx === -1 ? 999 : leftIdx) - (rightIdx === -1 ? 999 : rightIdx);
        });
    }, [visibleApiTemplates]);
    const experimentalTemplateCards = useMemo(
        () => [...visibleApiTemplates.filter((t: UntypedApiValue) => t.experimental), ...launcherExperimentalTemplates],
        [visibleApiTemplates],
    );

    const { data: selectedTemplateData } = useQuery({
        queryKey: ['template', selectedTemplateId],
        queryFn: () => selectedTemplateId ? fetchTemplateById(selectedTemplateId) : null,
        enabled: !!selectedTemplateId && !isDedicatedLauncherTemplate(selectedTemplateId),
    });
    const templateDetail = selectedTemplateData?.data?.data ?? selectedTemplateData?.data;

    const models = (modelsData?.data ?? []).filter((model: UntypedApiValue) => !HIDDEN_MANUAL_MODEL_IDS.includes(model.id));
    const isOpenDDEBackboneDesign = selectedModelId === 'opendde' && selectedModeId === 'design_backbone';
    const isNativeBinderGeneration = wizardMode === 'manual' && (
        (['ppiflow', 'boltzgen'].includes(selectedModelId ?? '') && !!selectedModeId)
        || isOpenDDEBackboneDesign
    );
    const hasProteinBinderRound = isNativeBinderGeneration && (
        ['protein_binder', 'peptide_binder', 'antibody_binder', 'nanobody_binder'].includes(selectedModeId ?? '')
        || isOpenDDEBackboneDesign
    );
    const hasNativeGenerationInventory = isNativeBinderGeneration && (
        selectedModelId === 'boltzgen'
        || ['protein_binder', 'peptide_binder', 'antibody_binder', 'nanobody_binder'].includes(selectedModeId ?? '')
        || isOpenDDEBackboneDesign
    );

    const selectedNativeModelQuery = useQuery({
        queryKey: ['model', selectedModelId],
        queryFn: ({ signal }) => fetchModelById(selectedModelId!, signal),
        enabled: wizardMode === 'manual' && !!selectedModelId,
    });
    const selectedModel = selectedNativeModelQuery.data?.data;
    const selectedMode = selectedModel?.modes.find((m: UntypedApiValue) => m.id === selectedModeId);
    const nativeGenerationQuery = useQuery({
        queryKey: ['native-generation-settings', selectedModelId, selectedModeId],
        queryFn: () => fetchNativeGenerationInventory(selectedModelId as NativeBinderModel, selectedModeId!),
        enabled: hasNativeGenerationInventory && !!selectedMode,
    });
    const nativeGenerationInventory = isNativeBinderGeneration ? nativeGenerationQuery.data : undefined;

    const resolvedFrustratometerWorkflowId = useMemo(() => {
        if (wizardMode === 'manual') {
            return resolveFrustratometerWorkflowId(selectedModelId, selectedModeId);
        }
        if (!selectedTemplateId || isDedicatedLauncherTemplate(selectedTemplateId) || !templateDetail) {
            return null;
        }
        const launchParams = { ...templateDetail.preset_params, ...params };
        let modelId = launchParams.template_model_id;
        let modeId = launchParams.template_mode_id;
        if (
            !(modelId && modeId)
            && launchParams.diffusion_method === 'boltzgen'
            && ligands.some((ligand) => ligand.type === 'dna' || ligand.type === 'rna')
        ) {
            modelId = 'boltz2';
            modeId = 'complex';
        }
        return resolveFrustratometerWorkflowId(modelId, modeId);
    }, [wizardMode, selectedModelId, selectedModeId, selectedTemplateId, templateDetail, params, ligands]);

    const frustratometerIntegrationQuery = useModelIntegrationConfig('pytorch_frustratometer', undefined, !!resolvedFrustratometerWorkflowId);
    const configuredFrustratometerWorkflow = resolvedFrustratometerWorkflowId
        ? frustratometerIntegrationQuery.data?.workflows?.[resolvedFrustratometerWorkflowId]
        : undefined;
    const frustratometerConfigurationReady = !resolvedFrustratometerWorkflowId || (
        !frustratometerIntegrationQuery.isFetching
        && !frustratometerIntegrationQuery.isError
        && configuredFrustratometerWorkflow !== undefined
    );
    const runFrustratometer = explicitRunFrustratometer
        ?? configuredFrustratometerWorkflow?.default_enabled
        ?? false;

    const isCalibyNative = selectedModelId === 'caliby_experimental' && ['ensemble_design', 'sidechain_pack'].includes(selectedModeId || '');
    const isLigandNative = selectedModelId === 'ligandmpnn' && ['ligand_aware', 'ntp_aware', 'metal_aware', 'dna_aware'].includes(selectedModeId || '');

    const visibleParams = useMemo(() => nativeGenerationInventory?.parameters ?? (selectedModel?.params || []).filter((p: UntypedApiValue) => {
        if (!selectedMode) return false;
        if (selectedMode.params && selectedMode.params.length > 0) {
            return selectedMode.params.includes(p.name);
        }
        return !p.hidden;
    }) ?? [], [selectedMode, selectedModel?.params, nativeGenerationInventory]);
    const groupedParams = useMemo(() => groupParamsByUiGroup(visibleParams), [visibleParams]);

    const isTemplateMode = wizardMode === 'templates' || wizardMode === 'experimental';
    const templateLaunchName = String(jobName || params.job_name || params.sequence_name || templateDetail?.name || selectedTemplateId || '').trim();

    const visibleTemplateParams = useMemo(() => {
        if (!templateDetail?.user_params) return [];
        return templateDetail.user_params.filter((param: UntypedApiValue) => {
            if (!param.condition) return true;
            const controllingParam = templateDetail.user_params.find((p: UntypedApiValue) => p.name === param.condition.param);
            const controllingValue = params[param.condition.param] !== undefined
                ? params[param.condition.param]
                : controllingParam?.default;
            return param.condition.values.includes(controllingValue);
        });
    }, [templateDetail, params]);

    const ligandPresetFields = isTemplateMode && !isDedicatedLauncherTemplate(selectedTemplateId)
        ? visibleTemplateParams
        : wizardMode === 'manual' && !isNativeBinderGeneration && !isLigandNative && !isCalibyNative
            ? visibleParams
            : [];
    const { data: ligandPresetsData } = useQuery({
        queryKey: ['presets', 'ligand'],
        queryFn: () => fetchInputPresets('ligand'),
        enabled: ligandPresetFields.some((field: UntypedApiValue) => field.preset_type === 'ligand'),
    });
    const ligandPresets = ligandPresetsData?.data ?? [];
    const groupedTemplateParams = useMemo(() => groupParamsByUiGroup(visibleTemplateParams), [visibleTemplateParams]);

    const templateManagerParams = useMemo(() => {
        const baseParams = isTemplateMode && templateDetail
            ? {
                ...(templateDetail.preset_params || {}),
                ...params,
                job_name: templateLaunchName,
            }
            : params;
        return configuredFrustratometerWorkflow
            ? mergeFrustratometerLaunchParams(fampnnUserParams(baseParams), runFrustratometer, frustratometerSettings)
            : fampnnUserParams(baseParams);
    }, [isTemplateMode, params, templateDetail, templateLaunchName, configuredFrustratometerWorkflow, runFrustratometer, frustratometerSettings]);

    const missingRequiredTemplateParams = isTemplateMode && templateDetail?.user_params
        ? templateDetail.user_params
            .filter((param: UntypedApiValue) => param.required)
            .filter((param: UntypedApiValue) => {
                const value = params[param.name] ?? param.default;
                return value === undefined || value === null || String(value).trim() === '';
            })
            .map((param: UntypedApiValue) => param.label || param.name)
        : [];

    const fampnnLaunchParams = isTemplateMode ? { ...templateDetail?.preset_params, ...params } : params;
    const usesFampnn = wizardMode === 'manual' && selectedModelId === 'fampnn';
    const unsupportedFampnnParent = isTemplateMode && !isDedicatedLauncherTemplate(selectedTemplateId)
        && (fampnnLaunchParams.seq_method === 'fampnn' || fampnnLaunchParams.seq_design_fampnn === true);
    const activeFampnnOverrides = fampnnLaunchParams.fampnn_analysis_overrides;
    const fampnnError = computeFampnnError(usesFampnn, unsupportedFampnnParent, activeFampnnOverrides);

    const nativeBinderModeMissing = wizardMode === 'manual' && (['boltzgen', 'ppiflow'].includes(selectedModelId ?? '') || isOpenDDEBackboneDesign) && !selectedMode;
    const isReady = !nativeBinderModeMissing && !fampnnError && frustratometerConfigurationReady && Boolean(
        (isTemplateMode && selectedTemplateId && templateLaunchName && templateDetail && missingRequiredTemplateParams.length === 0) ||
        (wizardMode === 'manual' && jobName && selectedModelId && selectedModeId),
    );
    const launchBlockedReason = nativeBinderModeMissing
        ? 'The selected native mode is not advertised by the current model registry.'
        : !frustratometerConfigurationReady
            ? 'PyTorch Frustratometer integration configuration is unavailable. Launch is blocked.'
            : !isReady
                ? (isTemplateMode && selectedTemplateId && missingRequiredTemplateParams.length > 0
                    ? `Required: ${missingRequiredTemplateParams.join(', ')}`
                    : 'Select a workflow and complete required fields')
                : '';

    const buildWorkflowRequest = (): Partial<Job> | null => buildWorkflowRequestPayload({
        isTemplateMode,
        templateDetail,
        selectedTemplateId,
        templateLaunchName,
        selectedModelId,
        selectedModeId,
        selectedMode,
        jobName,
        params,
        ligands,
        resolvedFrustratometerWorkflowId,
        runFrustratometer,
        frustratometerSettings,
        nativeBinderModeMissing,
        nativeGenerationInventory,
        isCalibyNative,
        isLigandNative,
        hasProteinBinderRound,
        fampnnOverrides,
    });
    const workflowRequest = (isTemplateMode && isDedicatedLauncherTemplate(selectedTemplateId)) || !frustratometerConfigurationReady || (usesFampnn && !!fampnnError)
        ? null
        : buildWorkflowRequest();

    return {
        visibleApiTemplates,
        workflowTemplateCards,
        experimentalTemplateCards,
        templateDetail,
        models,
        isNativeBinderGeneration,
        hasProteinBinderRound,
        hasNativeGenerationInventory,
        selectedNativeModelQuery,
        selectedModel,
        selectedMode,
        nativeGenerationQuery,
        nativeGenerationInventory,
        resolvedFrustratometerWorkflowId,
        frustratometerIntegrationQuery,
        configuredFrustratometerWorkflow,
        frustratometerConfigurationReady,
        runFrustratometer,
        isCalibyNative,
        isLigandNative,
        visibleParams,
        groupedParams,
        isTemplateMode,
        templateLaunchName,
        ligandPresets,
        groupedTemplateParams,
        templateManagerParams,
        usesFampnn,
        unsupportedFampnnParent,
        activeFampnnOverrides,
        fampnnError,
        isReady,
        launchBlockedReason,
        buildWorkflowRequest,
        workflowRequest,
    };
}
