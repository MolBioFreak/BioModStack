import type { Job } from '../../lib/api';
import { nativeBinderDraft } from '../../lib/nativeBinderAuthoring';
import type { getLaunchContext } from '../../lib/projectManager';
import { hydrateFampnnOverrides } from '../../components/FampnnAnalysisControls';
import { isModelDocumentationTopic, type ModelDocumentationTopic } from '../../components/ModelDocumentationLinks';
import { getWorkflowModelTopics } from '../../components/workflowModelInventory.js';

type LaunchContextData = Awaited<ReturnType<typeof getLaunchContext>>;

export const DEDICATED_TEMPLATES = [
    'binder_design',
    'structure_prediction',
    'protein_modification_experimental',
    'molecular_dynamics',
    'conformational_mapping',
];

export const DEDICATED_TEMPLATE_BY_MODEL_ID: Record<string, string> = {
    template_antibody_denovo: 'binder_design',
    bindcraft2: 'binder_design',
    protein_modification_experimental: 'protein_modification_experimental',
    protein_local_redesign: 'protein_modification_experimental',
    protein_cad_experimental: 'protein_modification_experimental',
    boltz_cp_experimental: 'structure_prediction',
    conformational_mapping: 'conformational_mapping',
    esmfold2: 'structure_prediction',
    opendde: 'structure_prediction',
};

export const HIDDEN_MANUAL_MODEL_IDS = [
    'protein_modification_experimental',
    'protein_cad_experimental',
    'protein_local_redesign',
    'boltz_cp_experimental',
    'conformational_mapping',
    'esmfold2',
];

export const PREFERRED_WORKFLOW_ORDER = [
    'structure_prediction',
    'binder_design',
    'protein_modification_experimental',
    'conformational_mapping',
    'molecular_dynamics',
];

const DIRECT_MODEL_DOCUMENTATION_TOPICS: Record<string, ModelDocumentationTopic[]> = {
    boltz2: ['boltz2'],
    boltz_cp_experimental: ['fold_cp', 'boltz2'],
    protenix: ['protenix'],
    opendde: ['opendde'],
    esmfold2: ['esmfold2'],
    boltzgen: ['boltzgen'],
    boltzgen_child: ['boltzgen'],
    ppiflow: ['ppiflow'],
    bindcraft2: ['bindcraft2', 'alphafold2', 'proteinmpnn'],
    rfantibody: ['rfantibody'],
    fampnn: ['fampnn'],
    fampnn_child: ['fampnn'],
    caliby: ['caliby'],
    caliby_experimental: ['caliby'],
    caliby_binder: ['caliby'],
    proteinmpnn: ['proteinmpnn'],
    ligandmpnn: ['ligandmpnn', 'foundry'],
    protonpottsmpnn: ['protonpottsmpnn'],
    rfd4_proteina: ['rfd4_proteina', 'openfold3', 'alphafold2'],
    complexa: ['complexa'],
    laproteina: ['laproteina'],
    disco: ['disco'],
    bioemu2: ['bioemu2'],
    confornets: ['confornets'],
    pytorch_frustratometer: ['pytorch_frustratometer'],
};

export interface TemplateManagerContext {
    currentParams?: Record<string, UntypedApiValue>;
    currentModelId?: string;
    currentMode?: string;
    baseTemplateId?: string;
}

export interface PreparedStructureScheduler {
    context: LaunchContextData;
    name: string;
    modelId: string;
    mode: string;
    params: Record<string, UntypedApiValue>;
}

export const getTemplateDocumentationTopics = (
    template: UntypedApiValue | null | undefined,
    launchParams?: UntypedApiValue | null,
): ModelDocumentationTopic[] => {
    const selectedTopic = String(
        launchParams?.workflow_model_topic
        || launchParams?.model_documentation_topic
        || launchParams?.mapping_model
        || template?.preset_params?.workflow_model_topic
        || template?.preset_params?.model_documentation_topic
        || ''
    ).trim() as ModelDocumentationTopic;
    if (isModelDocumentationTopic(selectedTopic)) return [selectedTopic];

    const workflowTopics = getWorkflowModelTopics(template?.id || template?.model_id);
    if (workflowTopics.length > 0) return workflowTopics;

    const identity = `${template?.id || ''} ${template?.model_id || ''} ${template?.name || ''}`.toLowerCase();
    if (identity.includes('boltz_cp_experimental') || identity.includes('fold-cp')) return ['fold_cp', 'boltz2'];
    if (identity.includes('conformational_mapping')) return ['protenix', 'opendde', 'bioemu2', 'confornets', 'pytorch_frustratometer'];
    if (identity.includes('bioemu2')) return ['bioemu2'];
    if (identity.includes('confornets')) return ['confornets'];
    if (identity.includes('esmfold2')) return ['esmfold2'];
    if (identity.includes('opendde')) return ['opendde'];
    if (identity.includes('protein_modification_experimental') || identity.includes('protein_local_redesign') || identity.includes('local redesign')) return getWorkflowModelTopics('protein_modification_experimental');
    if (identity.includes('binder_design') || identity.includes('antibody_denovo') || identity.includes('nanobody') || identity.includes('rfantibody')) return getWorkflowModelTopics('binder_design');
    if (identity.includes('structure_prediction') || identity.includes('structure prediction')) return getWorkflowModelTopics('structure_prediction');
    if (identity.includes('molecular_dynamics') || identity.includes('gromacs')) return getWorkflowModelTopics('molecular_dynamics');
    if (identity.includes('nanopore') || identity.includes('dorado')) return getWorkflowModelTopics('nanopore');
    if (identity.includes('boltz')) return ['boltz2'];
    return [];
};

export const getModelDocumentationTopics = (model: UntypedApiValue | null | undefined): ModelDocumentationTopic[] => {
    const modelId = String(model?.id || '').trim().toLowerCase();
    if (modelId && DIRECT_MODEL_DOCUMENTATION_TOPICS[modelId]) {
        return DIRECT_MODEL_DOCUMENTATION_TOPICS[modelId];
    }
    const workflowTopics = getWorkflowModelTopics(model?.id);
    if (workflowTopics.length > 0) return workflowTopics;

    const identity = `${model?.id || ''} ${model?.name || ''} ${model?.category || ''}`.toLowerCase();
    if (identity.includes('boltz_cp_experimental') || identity.includes('fold-cp')) return ['fold_cp', 'boltz2'];
    if (identity.includes('bioemu2')) return ['bioemu2'];
    if (identity.includes('confornets')) return ['confornets'];
    if (identity.includes('esmfold2')) return ['esmfold2'];
    if (identity.includes('protenix')) return ['protenix'];
    if (identity.includes('opendde')) return ['opendde'];
    if (identity.includes('rfd4_proteina') || identity.includes('rfd4-proteina')) return ['rfd4_proteina', 'openfold3', 'alphafold2'];
    if (identity.includes('complexa')) return ['complexa'];
    if (identity.includes('laproteina') || identity.includes('la-proteina')) return ['laproteina'];
    if (identity.includes('disco')) return ['disco'];
    if (identity.includes('bindcraft2')) return ['bindcraft2', 'alphafold2', 'proteinmpnn'];
    if (identity.includes('ppiflow')) return ['ppiflow'];
    if (identity.includes('protonpottsmpnn')) return ['protonpottsmpnn'];
    if (identity.includes('fampnn') || identity.includes('full-atom mpnn')) return ['fampnn'];
    if (identity.includes('caliby')) return ['caliby'];
    if (identity.includes('ligandmpnn')) return ['ligandmpnn', 'foundry'];
    if (identity.includes('proteinmpnn')) return ['proteinmpnn'];
    if (identity.includes('frustratometer')) return ['pytorch_frustratometer'];
    if (identity.includes('binder_refinement')) return getWorkflowModelTopics('binder_refinement');
    if (identity.includes('family_msa_protein')) return getWorkflowModelTopics('family_msa_protein');
    if (identity.includes('family_msa_nucleic')) return getWorkflowModelTopics('family_msa_nucleic');
    if (identity.includes('molecular_dynamics') || identity.includes('gromacs')) return getWorkflowModelTopics('molecular_dynamics');
    if (identity.includes('nanopore') || identity.includes('dorado')) return getWorkflowModelTopics('nanopore');
    if (identity.includes('rfantibody')) return ['rfantibody'];
    if (identity.includes('antibody')) return getWorkflowModelTopics('binder_design');
    if (identity.includes('boltzgen')) return ['boltzgen'];
    if (identity.includes('boltz2') || identity.includes('boltz-2')) return ['boltz2'];
    return [];
};

export const getCompactTemplateDescription = (template: UntypedApiValue): string => {
    switch (template.id) {
        case 'structure_prediction':
            return 'Predict proteins, nucleic acids, and complexes.';
        case 'binder_design':
        case 'antibody_denovo':
            return 'Generate, refine, validate, and review binder candidates.';
        case 'protein_modification_experimental':
        case 'protein_local_redesign':
            return 'Generate new proteins or remodel regions of an existing structure.';
        case 'boltz_cp_experimental':
            return 'NVIDIA Fold-CP predictor inside Structure Prediction.';
        case 'conformational_mapping':
            return 'Protenix v2 ensembles, ConforNets/imports, and Frustratometer landscapes.';
        case 'molecular_dynamics':
            return 'CUDA molecular dynamics with GROMACS, AmberTools prep, and trajectory analysis.';
        case 'esmfold2':
            return 'ESMFold2 engine inside Structure Prediction.';
        default:
            return template.short_description || template.summary || template.description || '';
    }
};

export const getCompactStageTools = (template: UntypedApiValue): string[] => {
    switch (template.id) {
        case 'molecular_dynamics':
            return ['GROMACS', 'AmberTools', 'MDAnalysis'];
        case 'conformational_mapping':
            return ['Protenix v2', 'ConforNets / Import', 'Frustratometer'];
        default:
            return (template.stages ?? []).map((stage: UntypedApiValue) => String(stage?.tool ?? '')).filter(Boolean);
    }
};

export const getTemplateIconLabel = (template: UntypedApiValue): string => {
    if (template.id === 'boltz_cp_experimental') return 'CP';
    if (template.id === 'conformational_mapping') return 'CM';
    if (template.id === 'molecular_dynamics') return 'MD';

    return template.icon === 'target' ? 'TG'
        : template.icon === 'flask' ? 'RF'
            : template.icon === 'dna' ? 'MU'
                : template.icon === 'microscope' ? 'SP'
                    : template.icon === 'pill' ? 'BG'
                        : template.icon === 'binder' ? 'BC'
                            : template.icon === 'cube' ? 'PL'
                                : 'OL';
};

export const omitBinderNativeDrafts = (params: Record<string, UntypedApiValue>): Record<string, UntypedApiValue> => {
    const active = { ...params };
    delete active.binder_native_drafts;
    return active;
};

export const groupParamsByUiGroup = (items: UntypedApiValue[]): Record<string, UntypedApiValue[]> => {
    const groups: Record<string, UntypedApiValue[]> = {};
    items.forEach((p: UntypedApiValue) => {
        const group = p.ui_group || 'General';
        if (!groups[group]) groups[group] = [];
        groups[group].push(p);
    });
    Object.values(groups).forEach((grp) => {
        grp.sort((a, b) => (a.ui_order ?? 99) - (b.ui_order ?? 99));
    });
    return groups;
};

export const parseBc2DirectInitialValues = (
    searchParams: URLSearchParams,
    bc2DirectMode: string,
): Record<string, UntypedApiValue> => ({
    model_id: 'bindcraft2',
    mode: bc2DirectMode,
    denovo_generator: 'bindcraft2',
    ...(searchParams.has('bc2_source_job_id') ? { bc2_source_job_id: searchParams.get('bc2_source_job_id') } : {}),
    ...(searchParams.has('bc2_action_options')
        ? {
            bc2_action_options: (() => {
                try {
                    return JSON.parse(searchParams.get('bc2_action_options')!);
                } catch {
                    return searchParams.get('bc2_action_options');
                }
            })(),
        }
        : {}),
});

export const computeFampnnError = (
    usesFampnn: boolean,
    unsupportedFampnnParent: boolean,
    activeFampnnOverrides: UntypedApiValue,
): string => {
    let errorMessage = '';
    if (usesFampnn) {
        try {
            hydrateFampnnOverrides(activeFampnnOverrides);
        } catch (error) {
            errorMessage = String(error);
        }
    }
    if (unsupportedFampnnParent) {
        errorMessage = 'This general/binder template is not an admitted FA-MPNN caller. Launch remains disabled; use the standalone or local-redesign launcher.';
    }
    return errorMessage;
};

export const applyParamUpdate = (
    prev: Record<string, UntypedApiValue>,
    key: string,
    value: UntypedApiValue,
    binderNativeDrafts: Record<string, Record<string, UntypedApiValue>>,
    selectedModelId: string | null,
    selectedModeId: string | null,
    jobName: string,
): Record<string, UntypedApiValue> => {
    const next = { ...prev, [key]: value };
    const ensemblePaths = (ensembles: UntypedApiValue) => (ensembles || []).flatMap((ensemble: UntypedApiValue) => (ensemble?.states || []).map((state: UntypedApiValue) => state?.path));
    const structurePaths = (structures: UntypedApiValue) => (structures || []).map((state: UntypedApiValue) => state?.path);
    const replaced = key === 'input_pdb' ? value !== prev.input_pdb
        : key === 'target_pdb' ? value !== prev.target_pdb
            : key === 'ensembles' ? JSON.stringify(ensemblePaths(value)) !== JSON.stringify(ensemblePaths(prev.ensembles))
                : key === 'structures' && JSON.stringify(structurePaths(value)) !== JSON.stringify(structurePaths(prev.structures));
    if (replaced) {
        const paths = (key === 'input_pdb' || key === 'target_pdb') ? [value]
            : key === 'ensembles' ? ensemblePaths(value)
                : structurePaths(value);
        next.source_structure = paths.length === 1 && paths[0] ? { path: paths[0], output_format: 'native' } : undefined;
        next._source_prepared = undefined;
        next._source_native_prepared = undefined;
        next._continuation_chains = undefined;
        if (key === 'target_pdb' && 'input_pdb' in next) delete next.input_pdb;
        if (key === 'input_pdb' && 'target_pdb' in next) delete next.target_pdb;
        for (const draft of Object.values(binderNativeDrafts)) {
            delete draft.source_structure;
            delete draft._source_prepared;
            delete draft._source_native_prepared;
            delete draft._continuation_chains;
            delete draft.input_pdb;
            delete draft.target_pdb;
            delete draft.ensembles;
            delete draft.structures;
        }
    }
    if (selectedModelId && selectedModeId) {
        binderNativeDrafts[`${selectedModelId}:${selectedModeId}`] = nativeBinderDraft(next, jobName);
    }
    return next;
};

export const resolvePreparedStructureScheduler = (
    context: LaunchContextData | undefined,
): PreparedStructureScheduler | null => {
    const scheduler = context?.pinned_scheduler;
    if (!scheduler || typeof scheduler !== 'object' || Array.isArray(scheduler)) return null;
    const modelId = scheduler.model_id;
    const mode = scheduler.mode;
    const name = scheduler.name;
    const pinnedParams = scheduler.params;
    if (
        !context?.launch_context_id
        || context.state !== 'reserved'
        || !['boltz2', 'protenix', 'opendde'].includes(String(modelId))
        || mode !== 'predict'
        || typeof name !== 'string'
        || !name.trim()
        || !pinnedParams
        || typeof pinnedParams !== 'object'
        || Array.isArray(pinnedParams)
    ) return null;
    return {
        context,
        name,
        modelId: String(modelId),
        mode: String(mode),
        params: pinnedParams as Record<string, UntypedApiValue>,
    };
};

export const buildPreparedStructureRequest = (
    scheduler: PreparedStructureScheduler | null,
): Partial<Job> | null => {
    if (!scheduler) return null;
    return {
        name: scheduler.name,
        model_id: scheduler.modelId,
        mode: scheduler.mode,
        params: scheduler.params,
        launch_context_id: scheduler.context.launch_context_id,
        ...(scheduler.context.pinned_gpu === null
            ? {}
            : { pinned_gpu: scheduler.context.pinned_gpu }),
    };
};
