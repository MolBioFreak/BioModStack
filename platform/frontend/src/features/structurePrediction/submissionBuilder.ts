import type { BoltzConstraint, BoltzProperty } from '../../components/BoltzChemistryControls';
import type { ContinuationRecipe } from '../../lib/deNovoContinuation';
import {
    protenixEntityKey,
    transportProtenixComponent,
    type ProtenixBond,
    type ProtenixComponent,
    type ProtenixConstraint,
} from '../../components/protenixChemistry';
import {
    projectEsmfold2Component,
    type Esmfold2Bond,
    type Esmfold2ComponentSettings,
    type Esmfold2Distogram,
} from '../../components/Esmfold2ChemistryControls';
import { buildEsmfold2Params, esmfold2SettingsError, type Esmfold2Settings } from '../../components/esmfold2Settings';
import { MSA_POLICY, type ColabfoldMsaSettings, type NeurosnapMsaSettings, type SavedMsaProvider } from '../../lib/msaPolicy';
import type { SelectedTarget } from '../../components/TargetAntigenSelector';
import type { FrustratometerSettings } from '../../lib/frustratometerApi';
import {
    buildBoltzCpSubmitParams,
    buildStructureFrustratometerSubmitParams,
    buildStructureMsaSubmitParams,
    resolveStructureLaunchConfig,
    resolveStructurePredictorSelection,
    resolveStructureSubmitTarget,
} from '../../components/structurePredictionUiState.js';
import { sanitizeSequenceInput } from './helpers';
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
    esmfold2Settings: Esmfold2Settings;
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
    boltzTargetGeometryMode: TargetGeometryMode;
    boltzMethod: string;
    protenixBonds?: ProtenixBond[];
    protenixConstraint?: ProtenixConstraint;
    protenixModelWeights: string;
    protenixSeeds: string;
    protenixNSample: number;
    protenixNStep: number;
    protenixNCycle: number;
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
    colabfoldEndpointConfigurable: boolean;
    colabfoldApiHost: string;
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
    batchEntriesPreview: Array<{ name: string; sequence: string }>;
    batchError?: string;
    resolvedSequenceBatchComponentId: string;
}

export function buildTemplateDraftParams(input: StructureTemplateParamsInput): Record<string, UntypedApiValue> {
    const params: Record<string, UntypedApiValue> = {
        boltz_seed: input.boltzSeed === '' ? undefined : Number(input.boltzSeed),
        constraints: input.boltzConstraints,
        properties: input.boltzProperties,
        templates: input.initialValues?.templates,
        esmfold2_editor_settings: input.esmfold2Settings,
        esmfold2_component_settings: Object.fromEntries(input.chemistryComponents.map((c) => [c.id, input.esmComponents[protenixEntityKey(c)] ?? {}])),
        esmf_covalent_bonds: input.esmBonds,
        esmf_distogram_conditioning: input.esmDistograms,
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
        pinned_gpus: input.pinnedGpus,
        lock_gpus: input.lockGpus && input.pinnedGpus.length > 0,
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
    params.protenix_use_msa = input.protenixUseMsa;
    if (input.savedProtenixUseTemplate !== undefined) params.protenix_use_template = input.savedProtenixUseTemplate;
    params.protenix_msa_backend = input.msaBackend;
    params.protenix_target_geometry_mode = input.protenixTargetGeometryMode;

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
    if ((input.msaProvider === 'colabfold_api' || input.msaProvider === 'auto') && (input.colabfoldEndpointConfigurable || input.initialValues?.colabfold_api_host !== undefined)) {
        params.colabfold_api_host = input.colabfoldApiHost.trim() || 'https://api.colabfold.com';
        params.colabfold_api_min_interval = Math.max(0, Number(input.colabfoldApiMinInterval) || 0);
        params.colabfold_api_poll_interval = Math.max(1, Number(input.colabfoldApiPollInterval) || 6);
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

    if (input.sequenceBatchInput) {
        if (!input.batchError) params.sequence_batch_entries = input.batchEntriesPreview;
        params.sequence_batch_input = input.sequenceBatchInput;
        params.sequence_batch_prefix = input.sequenceBatchPrefix;
        if (input.complexMode) params.sequence_batch_component_id = input.resolvedSequenceBatchComponentId;
    }

    return Object.fromEntries(
        Object.entries(params).filter(([, value]) => value !== undefined),
    );
}

export interface StructureSubmissionInput extends StructureTemplateParamsInput {
    currentTemplateParams: Record<string, UntypedApiValue>;
    submitTarget: ReturnType<typeof resolveStructureSubmitTarget>;
    usesBoltz: boolean;
    usesProtenix: boolean;
    usesEsmFold2: boolean;
    isBoltzApi: boolean;
    msaNeeded: boolean;
    msaForceRefresh: boolean;
    fixedTargetAvailable: boolean;
    sequenceHandoffLoading: boolean;
    sequenceHandoffError: string;
    sequenceError?: string;
    boltzCpPlacementError?: string;
}

export function buildStructureSubmission(
    input: StructureSubmissionInput,
    resolvedSourcePath: string | null,
    requireSource = true,
    launchOnly = false,
    placementChanged = false,
) {
    if (launchOnly && placementChanged) throw new Error('Execution target changed; GPU placement is being refreshed.');
    if (launchOnly && input.boltzCpPlacementError) throw new Error(input.boltzCpPlacementError);
    if (input.sequenceHandoffLoading || input.sequenceHandoffError) {
        throw new Error(input.sequenceHandoffError || 'The selected saved sequence is still loading.');
    }
    const batchEntries = input.batchEntriesPreview;
    if (input.sequenceError) throw new Error(input.sequenceError);
    if (!input.sequence.trim() && batchEntries.length === 0) {
        throw new Error('Please enter an amino acid sequence');
    }
    if (!input.resolvedPredictorSelection.valid) {
        throw new Error(input.resolvedPredictorSelection.error || 'The selected structure predictor cannot be launched in this mode.');
    }

    const params: Record<string, UntypedApiValue> = {
        sequence: input.sequence.trim(),
        sequence_name: input.sequenceName,
        pred_method: input.resolvedPredictorSelection.requestedSelection,
        num_parallel_jobs: input.launchConfig.showParallelJobs && !input.isBoltzCpLaunch ? input.numParallelJobs : 1,
        ...buildStructureFrustratometerSubmitParams(input.runFrustratometer, input.frustratometerSettings),
    };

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

    if (input.usesEsmFold2) {
        params.esmf_covalent_bonds = input.esmBonds;
        params.esmf_distogram_conditioning = input.esmDistograms;
        const error = esmfold2SettingsError(input.esmfold2Settings);
        if (error) throw new Error(error);
        for (const key of Object.keys(buildEsmfold2Params(input.esmfold2Settings))) params[key] = input.currentTemplateParams[key];
        if (typeof input.initialValues?.workflow_adapter === 'string' && input.initialValues.workflow_adapter.trim()) {
            params.workflow_adapter = input.initialValues.workflow_adapter.trim();
        }
    }

    if (input.usesBoltz) {
        params.boltz_use_msa = input.boltzUseMsa;
        params.boltz_recycling_steps = input.boltzRecyclingSteps;
        params.boltz_sampling_steps = input.boltzSamplingSteps;
        params.boltz_num_samples = input.boltzNumSamples;
        params.boltz_use_potentials = input.boltzUsePotentials;
        params.boltz_max_parallel_samples = input.boltzMaxParallelSamples;
        params.boltz_target_geometry_mode = input.boltzTargetGeometryMode;
        if (input.boltzMethod) params.boltz_method = input.boltzMethod;
    }

    if (input.usesFoldCp) {
        params.boltz_use_msa = input.boltzUseMsa;
        params.boltz_recycling_steps = input.boltzRecyclingSteps;
        params.boltz_sampling_steps = input.boltzSamplingSteps;
        params.boltz_num_samples = input.boltzNumSamples;
    }

    if (input.usesBoltz || input.usesFoldCp) {
        if (!input.isBoltzCpLaunch) params.boltz_seed = input.boltzSeed === '' ? undefined : Number(input.boltzSeed);
        params.constraints = input.boltzConstraints;
        params.properties = input.boltzProperties;
        params.templates = input.initialValues?.templates;
    }

    if (input.usesProtenix) {
        params.covalent_bonds = input.protenixBonds;
        params.constraint = input.protenixConstraint;
        params.protenix_model_weights = input.protenixModelWeights;
        params.protenix_seeds = input.protenixSeeds;
        params.protenix_n_sample = input.protenixNSample;
        params.protenix_n_step = input.protenixNStep;
        params.protenix_n_cycle = input.protenixNCycle;
        params.protenix_use_msa = input.protenixUseMsa;
        if (input.savedProtenixUseTemplate !== undefined) params.protenix_use_template = input.savedProtenixUseTemplate;
        params.protenix_msa_backend = input.msaBackend;
        params.protenix_target_geometry_mode = input.protenixTargetGeometryMode;
    }

    if (input.msaNeeded && input.msaProvider === 'local') throw new Error(MSA_POLICY.local_disabled);
    if (input.msaNeeded && (input.msaProvider === 'colabfold_api' || input.msaProvider === 'auto') && input.numParallelJobs > 1) {
        throw new Error('ColabFold API MSA provider currently supports only single-job submissions (num_parallel_jobs=1).');
    }

    if (input.msaNeeded) {
        Object.assign(params, buildStructureMsaSubmitParams({
            provider: input.msaProvider,
            neurosnap: input.neurosnapMsa,
            colabfold: input.colabfoldMsa,
            preset: input.msaPreset,
        }));
        if (input.msaForceRefresh && !input.msaCacheOnly) params.msa_force_refresh = true;
        if (input.msaCacheOnly) params.msa_cache_only = true;
        if (input.msaAllowEmptyFallback) params.msa_allow_empty_fallback = true;
        if ((input.msaProvider === 'colabfold_api' || input.msaProvider === 'auto') && (input.colabfoldEndpointConfigurable || input.initialValues?.colabfold_api_host !== undefined)) {
            params.colabfold_api_host = input.colabfoldApiHost.trim() || 'https://api.colabfold.com';
            params.colabfold_api_min_interval = Math.max(0, Number(input.colabfoldApiMinInterval) || 0);
            params.colabfold_api_poll_interval = Math.max(1, Number(input.colabfoldApiPollInterval) || 6);
        }
    }

    if (input.usesEsmFold2) {
        for (const [key, value] of Object.entries(input.currentTemplateParams)) {
            if (key.startsWith('msa_') || key.startsWith('colabfold_')) params[key] = value;
        }
    }

    const targetConditioningRequested = (!input.isBoltzApi && input.usesBoltz && input.boltzTargetGeometryMode !== 'flexible')
        || (input.usesProtenix && input.protenixTargetGeometryMode !== 'flexible');
    if (targetConditioningRequested && !input.complexMode) {
        throw new Error('Target conditioning needs a shared target or complex component.');
    }
    if (targetConditioningRequested && !input.fixedTargetAvailable) {
        throw new Error('Fixed-target anchoring requires importing the primary target from a PDB source first.');
    }
    if (targetConditioningRequested) {
        const normalizedCurrentSequence = sanitizeSequenceInput(input.sequence);
        const normalizedSourceSequence = sanitizeSequenceInput(input.targetSourceSequence);
        if (!normalizedSourceSequence || normalizedCurrentSequence !== normalizedSourceSequence) {
            throw new Error('Fixed-target anchoring requires the primary sequence to exactly match the imported target source chain.');
        }
    }

    let remoteComponents: Array<Record<string, unknown>> = [];
    let remotePrimaryChainId = input.primaryChainId || 'A';

    if (input.complexMode) {
        const built = input.buildComplexComponents(true);
        const { resolvedPrimaryId, binderIds } = built;
        const components = built.components.map((c) => input.usesEsmFold2 ? projectEsmfold2Component(c, input.esmComponents[protenixEntityKey(c)]) : transportProtenixComponent(c));
        remoteComponents = components.map((component) => ({ ...component }));
        remotePrimaryChainId = resolvedPrimaryId;
        params.complex_components = components;
        params.primary_chain_id = resolvedPrimaryId;
        params.target_chains = resolvedPrimaryId;
        if (binderIds.length > 0) params.binder_chains = binderIds.join(',');

        if (targetConditioningRequested) {
            if (requireSource && !resolvedSourcePath) throw new Error('Prepare the fixed target source before dependency provisioning.');
            params.fixed_target_source_path = resolvedSourcePath || undefined;
            params.fixed_target_source_chains = input.targetSourceChainId;
            params.fixed_target_model_number = input.selectedTargetModel || undefined;
            params.fixed_target_source_sequence = input.targetSourceSequence || undefined;
        }
    }

    if (batchEntries.length > 0) {
        params.sequence_batch_entries = batchEntries;
        params.sequence_batch_input = input.sequenceBatchInput;
        params.sequence_batch_prefix = input.sequenceBatchPrefix;
        if (input.complexMode) params.sequence_batch_component_id = input.resolvedSequenceBatchComponentId;
    }

    const launchContextActive = Boolean(new URLSearchParams(window.location.search).get('launch_context_id'));
    const pinnedIncludesLockGpus = Object.prototype.hasOwnProperty.call(input.initialValues || {}, 'lock_gpus');
    const pinnedIncludesAllowRetries = Object.prototype.hasOwnProperty.call(input.initialValues || {}, 'allow_retries');
    const jobRequest = {
        source_structure: input.continuationSource,
        name: input.jobName,
        execution_target_id: input.executionTargetId ?? null,
        model_id: input.submitTarget.modelId,
        mode: input.submitTarget.mode,
        params: {
            ...params,
            target_source: input.targetSource || undefined,
            pinned_gpus: input.pinnedGpus.length > 0 ? input.pinnedGpus : undefined,
            lock_gpus: launchContextActive && !pinnedIncludesLockGpus ? undefined : input.lockGpus && input.pinnedGpus.length > 0,
            allow_retries: launchContextActive && !pinnedIncludesAllowRetries ? undefined : input.allowRetries,
        },
        pinned_gpu: input.pinnedGpus.length === 1 ? input.pinnedGpus[0] : null,
    };
    return { jobRequest, remoteComponents, remotePrimaryChainId, targetConditioningRequested };
}
