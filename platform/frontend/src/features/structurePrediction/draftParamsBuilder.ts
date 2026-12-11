import type { BoltzConstraint, BoltzProperty } from '../../components/BoltzChemistryControls';
import { isExecutionTargetPool } from '../../lib/api';
import type { ContinuationRecipe } from '../../lib/deNovoContinuation';
import {
    protenixEntityKey,
    type ProtenixBond,
    type ProtenixComponent,
    type ProtenixConstraint,
} from '../../components/protenixChemistry';
import type {
    Esmfold2Bond,
    Esmfold2ComponentSettings,
    Esmfold2Distogram,
} from '../../components/Esmfold2ChemistryControls';
import { buildEsmfold2Params, type Esmfold2Settings } from '../../components/esmfold2Settings';
import {
    buildOpenDDEParams,
    type OpenDDEDistanceConstraint,
    type OpenDDESettings,
    type OpenDDETfgConstraint,
} from '../../components/openddeChemistry';
import type { ColabfoldMsaSettings, NeurosnapMsaSettings, SavedMsaProvider } from '../../lib/msaPolicy';
import { clampColabfoldBatchSize, DEFAULT_COLABFOLD_API_HOST } from '../../lib/msaPrefetchApi';
import type { SelectedTarget } from '../../components/TargetAntigenSelector';
import type { FrustratometerSettings } from '../../lib/frustratometerApi';
import {
    buildBoltzCpSubmitParams,
    buildStructureFrustratometerSubmitParams,
    buildStructureMsaSubmitParams,
    resolveStructureLaunchConfig,
    resolveStructurePredictorSelection,
} from '../../components/structurePredictionUiState.js';
import type { ContinuationChainItem, TargetGeometryMode } from './types';

export interface StructureTemplateParamsInput {
    initialValues?: Record<string, UntypedApiValue>;
    jobName: string;
    primaryInput: string;
    primarySequenceError?: string;
    sequence: string;
    sequenceName: string;
    primaryChainId: string;
    executionTargetId: string | null | undefined;
    continuationSource: UntypedApiValue;
    continuationCandidateSource: UntypedApiValue;
    continuationRecipe?: ContinuationRecipe;
    continuationChains?: ContinuationChainItem[];
    continuationChain: string;
    resolvedPredictorSelection: ReturnType<typeof resolveStructurePredictorSelection>;
    launchConfig: ReturnType<typeof resolveStructureLaunchConfig>;
    numParallelJobs: number;
    pinnedGpus: number[];
    lockGpus: boolean;
    allowRetries: boolean;
    runFrustratometer: boolean;
    frustratometerSettings: FrustratometerSettings;
    isBoltzCpLaunch: boolean;
    usesFoldCp: boolean;
    usesOpendde: boolean;
    esmfold2Settings: Esmfold2Settings;
    openddeSettings: OpenDDESettings;
    openddeDistanceConstraint?: OpenDDEDistanceConstraint;
    openddeTfgConstraint?: OpenDDETfgConstraint;
    chemistryComponents: ProtenixComponent[];
    esmComponents: Record<string, Esmfold2ComponentSettings>;
    esmBonds?: Esmfold2Bond[];
    esmDistograms?: Esmfold2Distogram[];
    sequenceAnnotationOrigins: Record<string, string>;
    bcpRequestedSizeCp: number;
    bcpOutputFormat: 'mmcif' | 'pdb';
    bcpWriteFullPae: boolean;
    bcpSeed: string;
    bcpCpTopology?: '2d' | '1d';
    boltzCpGpuIds: string;
    boltzCpSizeCp: number;
    boltzSeed: string;
    boltzConstraints?: BoltzConstraint[];
    boltzProperties?: BoltzProperty[];
    boltzUseMsa: boolean;
    boltzRecyclingSteps: number;
    boltzSamplingSteps: number;
    boltzNumSamples: number;
    boltzUsePotentials: boolean;
    boltzMaxParallelSamples: number;
    boltzGpuCount?: number;
    boltzTargetGeometryMode: TargetGeometryMode;
    boltzMethod: string;
    protenixBonds?: ProtenixBond[];
    protenixConstraint?: ProtenixConstraint;
    protenixModelWeights: string;
    protenixSeeds: string;
    protenixNSample: number;
    protenixNStep: number;
    protenixNCycle: number;
    protenixGpuCount?: number;
    protenixUseMsa: boolean;
    savedProtenixUseTemplate?: boolean;
    msaBackend: string;
    protenixTargetGeometryMode: TargetGeometryMode;
    msaProvider: SavedMsaProvider;
    msaPreset: 'maximum' | 'balanced' | 'fast';
    neurosnapMsa: NeurosnapMsaSettings;
    colabfoldMsa: ColabfoldMsaSettings;
    msaCacheOnly: boolean;
    msaAllowEmptyFallback: boolean;
    msaPrefetchFirst?: boolean;
    colabfoldEndpointConfigurable: boolean;
    colabfoldApiHost: string;
    colabfoldBatchSize?: number;
    colabfoldApiMinInterval: number;
    colabfoldApiPollInterval: number;
    targetSource: SelectedTarget | null;
    targetSourcePath: string | null;
    targetSourceChainId: string | null;
    selectedTargetModel: number | null;
    targetSourceSequence: string;
    complexMode: boolean;
    buildComplexComponents: (editorIdentity?: boolean) => {
        components: ProtenixComponent[];
        resolvedPrimaryId: string;
        binderIds: string[];
    };
    sequenceBatchInput: string;
    sequenceBatchPrefix: string;
    sequenceBatchChunkSize?: number;
    sequenceBatchAutoSplit?: boolean;
    batchEntriesPreview: Array<{ name: string; sequence: string }>;
    batchError?: string;
    resolvedSequenceBatchComponentId: string;
    chainLabels?: Record<string, string>;
}

export function buildTemplateDraftParams(input: StructureTemplateParamsInput): Record<string, UntypedApiValue> {
    const isPoolTarget = isExecutionTargetPool(input.executionTargetId);
    const params: Record<string, UntypedApiValue> = {
        boltz_seed: input.boltzSeed === '' ? undefined : Number(input.boltzSeed),
        constraints: input.boltzConstraints,
        properties: input.boltzProperties,
        templates: input.initialValues?.templates,
        esmfold2_editor_settings: input.esmfold2Settings,
        esmfold2_component_settings: Object.fromEntries(input.chemistryComponents.map((c) => [c.id, input.esmComponents[protenixEntityKey(c)] ?? {}])),
        esmf_covalent_bonds: input.esmBonds,
        esmf_distogram_conditioning: input.esmDistograms,
        opendde_editor_settings: input.openddeSettings,
        opendde_distance_constraint: input.openddeDistanceConstraint,
        opendde_tfg_constraint: input.openddeTfgConstraint,
        protenix_constraint: input.usesOpendde ? input.protenixConstraint : undefined,
        bcp_size_cp: input.bcpRequestedSizeCp,
        bcp_output_format: input.bcpOutputFormat,
        bcp_write_full_pae: input.bcpWriteFullPae,
        bcp_seed: input.bcpSeed,
        bcp_cp_topology: input.bcpCpTopology,
        sequence_annotation_origins: Object.fromEntries(input.chemistryComponents.filter((c) => c.sequence).map((c) => [c.id, input.sequenceAnnotationOrigins[protenixEntityKey(c)] ?? c.sequence])),
        name: input.jobName,
        job_name: input.jobName,
        saved_pred_method: input.initialValues?.saved_pred_method ?? input.initialValues?.pred_method,
        source_structure: input.continuationSource,
        _source_prepared: input.initialValues?._source_prepared,
        _continuation_source: input.continuationCandidateSource,
        _continuation_recipe: input.continuationRecipe,
        _continuation_chains: input.continuationChains,
        _continuation_chain: input.continuationChain,
        primary_chain_id: input.continuationChain ? input.primaryChainId : undefined,
        execution_target_id: input.executionTargetId ?? null,
        sequence: input.primarySequenceError ? input.primaryInput : input.sequence,
        sequence_name: input.sequenceName,
        pred_method: input.resolvedPredictorSelection.requestedSelection,
        num_parallel_jobs: input.launchConfig.showParallelJobs && !input.isBoltzCpLaunch ? input.numParallelJobs : 1,
        pinned_gpus: isPoolTarget ? [] : input.pinnedGpus,
        lock_gpus: !isPoolTarget && input.lockGpus && input.pinnedGpus.length > 0,
        allow_retries: input.allowRetries,
        ...buildStructureFrustratometerSubmitParams(input.runFrustratometer, input.frustratometerSettings),
    };

    if (input.isBoltzCpLaunch) params.structure_launch_variant = 'boltz_cp_experimental';

    // Retain inactive settings in editor persistence; submission remains model-specific.
    Object.assign(params, buildEsmfold2Params(input.esmfold2Settings));

    // Native Fold-CP save keys remain compatible; its seed cannot overwrite
    // the separately retained inactive ESMFold2 settings.
    if (input.isBoltzCpLaunch) {
        Object.assign(params, buildBoltzCpSubmitParams({
            outputFormat: input.bcpOutputFormat,
            writeFullPae: input.bcpWriteFullPae,
            seed: input.bcpSeed,
            gpuIds: input.boltzCpGpuIds,
            sizeCp: input.boltzCpSizeCp,
            cpTopology: input.bcpCpTopology,
        }));
    }

    if (typeof input.initialValues?.workflow_adapter === 'string' && input.initialValues.workflow_adapter.trim()) {
        params.workflow_adapter = input.initialValues.workflow_adapter.trim();
    }

    params.boltz_use_msa = input.boltzUseMsa;
    params.boltz_recycling_steps = input.boltzRecyclingSteps;
    params.boltz_sampling_steps = input.boltzSamplingSteps;
    params.boltz_num_samples = input.boltzNumSamples;
    params.boltz_use_potentials = input.boltzUsePotentials;
    params.boltz_max_parallel_samples = input.boltzMaxParallelSamples;
    params.boltz_gpu_count = input.boltzGpuCount ?? 1;
    params.boltz_target_geometry_mode = input.boltzTargetGeometryMode;
    if (input.boltzMethod) params.boltz_method = input.boltzMethod;

    if (input.usesFoldCp) {
        params.boltz_use_msa = input.boltzUseMsa;
        params.boltz_recycling_steps = input.boltzRecyclingSteps;
        params.boltz_sampling_steps = input.boltzSamplingSteps;
        params.boltz_num_samples = input.boltzNumSamples;
    }

    params.covalent_bonds = input.protenixBonds;
    params.constraint = input.protenixConstraint;
    params.protenix_model_weights = input.protenixModelWeights;
    params.protenix_seeds = input.protenixSeeds;
    params.protenix_n_sample = input.protenixNSample;
    params.protenix_n_step = input.protenixNStep;
    params.protenix_n_cycle = input.protenixNCycle;
    params.protenix_gpu_count = input.protenixGpuCount ?? 1;
    params.protenix_use_msa = input.protenixUseMsa;
    if (input.savedProtenixUseTemplate !== undefined) params.protenix_use_template = input.savedProtenixUseTemplate;
    params.protenix_msa_backend = input.msaBackend;
    params.protenix_target_geometry_mode = input.protenixTargetGeometryMode;

    Object.assign(params, buildOpenDDEParams(input.openddeSettings));

    // Preserve historical local draft intent; submission rejects it below.
    if (input.msaProvider === 'local') {
        Object.assign(params, { msa_provider: input.msaProvider, msa_preset: input.msaPreset });
    } else {
        Object.assign(params, buildStructureMsaSubmitParams({
            provider: input.msaProvider,
            neurosnap: input.neurosnapMsa,
            colabfold: input.colabfoldMsa,
            preset: input.msaPreset,
        }));
    }
    if (input.msaCacheOnly) params.msa_cache_only = true;
    if (input.msaAllowEmptyFallback) params.msa_allow_empty_fallback = true;
    if (input.msaPrefetchFirst) params.msa_prefetch_first = true;
    if (input.msaProvider === 'colabfold_api' || input.msaProvider === 'auto') {
        const trimmedHost = input.colabfoldApiHost.trim();
        const hasCustomHost = Boolean(trimmedHost) && trimmedHost !== DEFAULT_COLABFOLD_API_HOST;
        params.colabfold_api_host = trimmedHost || DEFAULT_COLABFOLD_API_HOST;
        if (input.colabfoldBatchSize !== undefined && Number.isFinite(Number(input.colabfoldBatchSize))) {
            params.colabfold_batch_size = clampColabfoldBatchSize(input.colabfoldBatchSize);
        }
        if (input.colabfoldEndpointConfigurable || hasCustomHost || input.initialValues?.colabfold_api_host !== undefined) {
            params.colabfold_api_min_interval = Math.max(0, Number(input.colabfoldApiMinInterval) || 0);
            params.colabfold_api_poll_interval = Math.max(1, Number(input.colabfoldApiPollInterval) || 6);
        }
    }

    if (input.targetSource) {
        params.target_source = {
            type: input.targetSource.type,
            url: input.targetSource.url,
            path: input.targetSource.path,
            designId: input.targetSource.designId,
            pdbId: input.targetSource.pdbId,
            name: input.targetSource.name,
            document: input.targetSource.document,
        };
    }
    if (input.targetSourcePath) params.fixed_target_source_path = input.targetSourcePath;
    if (input.targetSourceChainId) params.fixed_target_source_chains = input.targetSourceChainId;
    if (input.selectedTargetModel) params.fixed_target_model_number = input.selectedTargetModel;
    if (input.targetSourceSequence) params.fixed_target_source_sequence = input.targetSourceSequence;

    if (input.complexMode) {
        const { components, resolvedPrimaryId, binderIds } = input.buildComplexComponents(false);
        params.complex_components = components;
        params.primary_chain_id = resolvedPrimaryId;
        params.target_chains = resolvedPrimaryId;
        if (binderIds.length > 0) params.binder_chains = binderIds.join(',');
    }

    if (input.chainLabels && Object.keys(input.chainLabels).length > 0) {
        params.chain_labels = input.chainLabels;
    }

    if (input.sequenceBatchInput) {
        if (!input.batchError) {
            params.sequence_batch_entries = input.batchEntriesPreview.map(({ name, sequence }) => ({ name, sequence }));
        }
        params.sequence_batch_input = input.sequenceBatchInput;
        params.sequence_batch_prefix = input.sequenceBatchPrefix;
        if (input.sequenceBatchChunkSize !== undefined) params.sequence_batch_chunk_size = input.sequenceBatchChunkSize;
        if (input.sequenceBatchAutoSplit !== undefined) params.sequence_batch_auto_split = input.sequenceBatchAutoSplit;
        if (input.complexMode) params.sequence_batch_component_id = input.resolvedSequenceBatchComponentId;
    }

    return Object.fromEntries(
        Object.entries(params).filter(([, value]) => value !== undefined),
    );
}

