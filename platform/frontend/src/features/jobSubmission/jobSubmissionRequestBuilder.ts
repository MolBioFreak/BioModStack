import { EXECUTION_TARGET_STORAGE_KEY, type Job } from '../../lib/api';
import { sourceResultReturn } from '../../lib/sourceResultReturn';
import { hydrateBinderRound } from '../../lib/binderRound';
import { buildOpenDDEBackboneDesignPayload, hydrateOpenDDEBackboneDesignDraft } from '../opendde/backboneDesign/OpenDDEBackboneDesignModel';
import type { FrustratometerSettings } from '../../lib/frustratometerApi';
import { fampnnOverridePayload, fampnnUserParams } from '../../components/FampnnAnalysisControls';
import { mergeFrustratometerLaunchParams } from '../../components/frustratometer/frustratometerLaunchParams';
import type { LigandEntry } from '../../components/LigandSelector';

export interface BuildWorkflowRequestInput {
    isTemplateMode: boolean;
    templateDetail: UntypedApiValue;
    selectedTemplateId: string | null;
    templateLaunchName: string;
    selectedModelId: string | null;
    selectedModeId: string | null;
    selectedMode: UntypedApiValue;
    jobName: string;
    params: Record<string, UntypedApiValue>;
    ligands: LigandEntry[];
    resolvedFrustratometerWorkflowId: string | null;
    runFrustratometer: boolean;
    frustratometerSettings: FrustratometerSettings;
    nativeBinderModeMissing: boolean;
    nativeGenerationInventory: { parameters: Array<{ name: string; aliases?: string[] }> } | undefined;
    isCalibyNative: boolean;
    isLigandNative: boolean;
    hasProteinBinderRound: boolean;
    fampnnOverrides: UntypedApiValue;
}

export const buildWorkflowRequestPayload = (input: BuildWorkflowRequestInput): Partial<Job> | null => {
    const {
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
    } = input;

    if (isTemplateMode && templateDetail) {
        const mergedParams = fampnnUserParams({ ...templateDetail.preset_params, ...params });
        delete mergedParams.fampnn_analysis_overrides;
        delete mergedParams.source_structure;
        delete mergedParams._source_prepared;
        delete mergedParams._source_native_prepared;
        const templateModelIdOverride = mergedParams.template_model_id;
        const templateModeIdOverride = mergedParams.template_mode_id;
        delete mergedParams.template_model_id;
        delete mergedParams.template_mode_id;

        let nextflowProfile = '';
        let effectiveModelId = 'template_' + (selectedTemplateId || 'unknown');

        if (templateModelIdOverride && templateModeIdOverride) {
            effectiveModelId = templateModelIdOverride;
            nextflowProfile = templateModeIdOverride;
        } else if (mergedParams.diffusion_method === 'boltzgen') {
            const hasNucleicAcid = ligands.some((l) => l.type === 'dna' || l.type === 'rna');
            if (hasNucleicAcid) {
                nextflowProfile = 'complex';
                effectiveModelId = 'boltz2';
            } else {
                nextflowProfile = 'boltzgen';
                effectiveModelId = 'boltzgen';
            }
        } else if (mergedParams.pred_method) {
            const structurePredictionMethodMap: Record<string, { model_id: string; mode: string }> = {
                boltz: { model_id: 'boltz2', mode: 'predict' },
                fold_cp: { model_id: 'boltz_cp_experimental', mode: 'design' },
                boltz_api: { model_id: 'boltz_api', mode: 'predict' },
                protenix: { model_id: 'protenix', mode: 'predict' },
                opendde: { model_id: 'opendde', mode: 'predict' },
                esmfold2: { model_id: 'esmfold2', mode: 'predict' },
                boltz_protenix: { model_id: 'boltz2', mode: 'complex' },
            };
            const compatibilityMethodMap: Record<string, { model_id: string; mode: string }> = {
                boltz: { model_id: 'boltz2', mode: 'predict' },
                protenix: { model_id: 'protenix', mode: 'predict' },
                both: { model_id: 'boltz2', mode: 'predict' },
                all: { model_id: 'boltz2', mode: 'predict' },
            };
            const predMethodMap = selectedTemplateId === 'structure_prediction'
                ? structurePredictionMethodMap
                : compatibilityMethodMap;
            const mapping = predMethodMap[mergedParams.pred_method];
            if (mapping) {
                effectiveModelId = mapping.model_id;
                nextflowProfile = mapping.mode;
            } else if (selectedTemplateId === 'structure_prediction') {
                return null;
            } else {
                nextflowProfile = mergedParams.pred_method;
            }
        } else if (mergedParams.skip_rfd === true) {
            nextflowProfile = 'fampnn_predict';
            effectiveModelId = 'proteinmpnn';
        } else {
            nextflowProfile = selectedTemplateId || 'binder_denovo';
        }

        const governedMergedParams = resolvedFrustratometerWorkflowId
            ? mergeFrustratometerLaunchParams(mergedParams, runFrustratometer, frustratometerSettings)
            : mergedParams;

        const finalParams = ligands.length > 0 ? {
            ...governedMergedParams,
            complex_components: [
                { type: 'protein', id: 'A', sequence: governedMergedParams.sequence || params.sequence },
                ...ligands.map((l) => ({ type: l.type, id: l.id, ccd: l.ccd, smiles: l.smiles, sequence: l.sequence, name: l.name })),
            ],
        } : governedMergedParams;

        return {
            name: templateLaunchName,
            source_structure: params.source_structure,
            execution_target_id: sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) || null,
            model_id: effectiveModelId,
            mode: nextflowProfile,
            params: finalParams,
        };
    } else if (selectedModelId && selectedModeId) {
        if (nativeBinderModeMissing) return null;

        const isOpenDDEBackboneDesign = selectedModelId === 'opendde' && selectedModeId === 'design_backbone';
        const isNativeBinderGeneration = ['boltzgen', 'ppiflow'].includes(selectedModelId) || isOpenDDEBackboneDesign;
        const sourceParams: Record<string, UntypedApiValue> = isOpenDDEBackboneDesign
            ? { ...params, ...buildOpenDDEBackboneDesignPayload(hydrateOpenDDEBackboneDesignDraft(params)) }
            : params;
        const filteredParams: Record<string, UntypedApiValue> = {};
        if (selectedMode && selectedMode.params) {
            const allowedParamNames = isOpenDDEBackboneDesign
                ? [...new Set([...selectedMode.params, ...(nativeGenerationInventory?.parameters.flatMap((parameter) => [parameter.name, ...(parameter.aliases || [])]) || [])])]
                : (nativeGenerationInventory?.parameters.flatMap((parameter) => [parameter.name, ...(parameter.aliases || [])]) || selectedMode.params);
            allowedParamNames.forEach((paramName: string) => {
                const preserveNativeEmpty = isCalibyNative || isLigandNative || ['protonpottsmpnn', 'fampnn', 'proteinmpnn', 'boltzgen', 'ppiflow'].includes(selectedModelId);
                if (sourceParams[paramName] !== undefined && (sourceParams[paramName] !== '' || preserveNativeEmpty)) {
                    filteredParams[paramName] = sourceParams[paramName];
                }
            });
        } else {
            Object.assign(filteredParams, sourceParams);
        }
        if (isNativeBinderGeneration) {
            filteredParams.native_generation_authoring = true;
        }
        if (isOpenDDEBackboneDesign) {
            filteredParams.opendde_checkpoint = 'opendde_v2_co';
            filteredParams.opendde_preserve_original_unk_cif = true;
            delete filteredParams.pcad_backend;
            delete filteredParams.pcad_task;
            delete filteredParams.binder_round;
            delete filteredParams.binder_round_drafts;
            delete filteredParams.binder_source_handoff;
            delete filteredParams.target_source;
            delete filteredParams.target_pdb_source_reference;
            delete filteredParams.opendde_target_structure_path_source_reference;
            delete filteredParams.opendde_motif_structure_path_source_reference;
        }

        delete filteredParams.binder_native_drafts;
        delete filteredParams.sequence_continuation;
        delete filteredParams.source_structure;
        delete filteredParams._source_prepared;
        delete filteredParams._continuation_chains;
        delete filteredParams._source_native_prepared;
        delete filteredParams._source_sequence_only;
        if (selectedModelId === 'caliby_experimental') {
            for (const alias of ['binder_chains', 'design_chain', 'designed_chains', 'binder_chain', 'target_chains', 'target_chain']) {
                delete filteredParams[alias];
            }
        }
        for (const key of Object.keys(filteredParams)) {
            if (!(key in fampnnUserParams(filteredParams)) || key === 'fampnn_analysis_overrides') delete filteredParams[key];
        }

        if (!isLigandNative && filteredParams['ntp_type'] === '') {
            delete filteredParams['ntp_type'];
        }

        const governedFilteredParams = resolvedFrustratometerWorkflowId
            ? mergeFrustratometerLaunchParams(filteredParams, runFrustratometer, frustratometerSettings)
            : filteredParams;

        const proteinSeq = governedFilteredParams.sequence || governedFilteredParams.protein_sequence;
        const finalParams = ligands.length > 0 ? {
            ...governedFilteredParams,
            complex_components: [
                { type: 'protein', id: 'A', sequence: proteinSeq },
                ...ligands.map((l) => ({ type: l.type, id: l.id, ccd: l.ccd, smiles: l.smiles, sequence: l.sequence, name: l.name })),
            ],
        } : governedFilteredParams;

        const continuationReturnTo = typeof window !== 'undefined'
            ? sourceResultReturn(new URLSearchParams(window.location.search).get('return_to'))
            : null;
        const paramsWithReturn = continuationReturnTo && params.source_structure
            ? { ...finalParams, _return_to: continuationReturnTo }
            : finalParams;
        return {
            name: jobName,
            source_structure: params.source_structure,
            execution_target_id: sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) || null,
            model_id: selectedModelId,
            mode: selectedModeId,
            ...(hasProteinBinderRound ? { binder_round: hydrateBinderRound(params).binder_round } : {}),
            params: paramsWithReturn,
            ...(selectedModelId === 'fampnn' ? fampnnOverridePayload(fampnnOverrides) : {}),
        };
    }
    return null;
};
