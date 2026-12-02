import type {
    CmBackend,
    CmBioEmu2MatmulPrecision,
    CmBioEmu2Mode,
    CmBioEmu2PhysicalityMode,
    CmBioEmu2Precision,
    CmBioEmu2PropagationMode,
    CmBioEmu2SamplerPreset,
    CmBioEmu2SamplingKind,
    CmFeaturePolicy,
    CmOpenDDEControls,
    CmTask,
} from '../conformationalMappingApi';
import type { FrustratometerSettings } from '../../../lib/frustratometerApi';
import { hydrateHostedMsaSettings, type HostedMsaSettings } from '../../../lib/msaPolicy';
import {
    BIOEMU2_CM_DEFAULT_LAG_TIME_NS,
    BIOEMU2_CM_DEFAULT_ROLLOUT_STEPS,
    normalizeBioEmu2TemplateDraft,
} from '../../jobSubmissionTemplateState';
import {
    asObject,
    asStringArray,
    enforceCmFrustratometerSettings,
    finite,
    toBioEmu2ContactDrafts,
} from './helpers';
import {
    BIOEMU2_MATMUL_PRECISIONS,
    BIOEMU2_MODES,
    BIOEMU2_PHYSICALITY_MODES,
    BIOEMU2_PRECISIONS,
    BIOEMU2_PROPAGATION_MODES,
    BIOEMU2_SAMPLER_PRESETS,
    BIOEMU2_SAMPLING_KINDS,
    CM_BACKENDS,
    DEFAULT_BIOEMU2_SAMPLES,
    DEFAULT_BIOEMU2_SEEDS,
    DEFAULT_OUTPUT_COUNT,
    DEFAULT_STATE,
    STATE_KEY,
    type LauncherState,
} from './types';

export const hydrateState = (values?: Record<string, unknown>): LauncherState => {
    let stored: Record<string, unknown> = {};
    try { stored = asObject(JSON.parse(sessionStorage.getItem(STATE_KEY) || '{}')) || {}; } catch { stored = {}; }
    const projectRequest = asObject(values?.request) || {};
    const merged = { ...(values || {}), ...projectRequest, ...stored };
    const editableState = Object.fromEntries(
        Object.entries(merged).filter(([key]) => key !== 'analysis'
            && key !== 'analysis_policy'
            && key !== 'frustratometerSelectionSourceId'
            && key !== 'frustratometer_requiredness'
            && key !== 'frustratometer_selection'
            && key !== 'frustratometer_settings'
            && key !== 'bioemu2'
            && key !== 'opendde'),
    );
    const confornets = asObject(merged.confornets) || {};
    const opendde = asObject(merged.opendde) || {};
    const rawBioemu2 = asObject(merged.bioemu2);
    const bioemu2 = normalizeBioEmu2TemplateDraft(rawBioemu2);
    const feature = asObject(merged.feature_policy) || {};
    const runtime = asObject(merged.runtime_policy) || {};
    const comparison = asObject(merged.state_landscape_comparison) || {};
    const reference = asObject(comparison.reference_backend_coordinates) || {};
    const orderedSeeds = Array.isArray(merged.ordered_seeds) ? merged.ordered_seeds.join(',') : merged.seeds;
    const savedSteps = Array.isArray(confornets.saved_steps) ? confornets.saved_steps.join(',') : merged.savedSteps;
    const backend = CM_BACKENDS.includes(String(merged.backend) as CmBackend)
        ? merged.backend as CmBackend
        : DEFAULT_STATE.backend;
    const defaultSeedsForBackend = backend === 'bioemu2_ensemble' ? DEFAULT_BIOEMU2_SEEDS : DEFAULT_STATE.seeds;
    const defaultSamplesForBackend = backend === 'bioemu2_ensemble' ? DEFAULT_BIOEMU2_SAMPLES : DEFAULT_STATE.samples;
    const hydratedSeeds = typeof orderedSeeds === 'string' ? orderedSeeds : defaultSeedsForBackend;
    const firstSeed = hydratedSeeds.split(',')[0].trim();
    const comparisonMode = comparison.mode === 'pairwise' || comparison.mode === 'reference'
        ? comparison.mode : (merged.stateComparisonMode === 'pairwise' || merged.stateComparisonMode === 'reference'
            ? merged.stateComparisonMode : DEFAULT_STATE.stateComparisonMode);
    const referenceBackend = CM_BACKENDS.includes(String(reference.backend) as CmBackend)
        ? reference.backend as CmBackend : backend;
    const bioemu2Mode = BIOEMU2_MODES.includes(stored.bioemu2Mode as CmBioEmu2Mode)
        ? stored.bioemu2Mode as CmBioEmu2Mode
        : rawBioemu2 && BIOEMU2_MODES.includes(rawBioemu2.mode as CmBioEmu2Mode)
            ? bioemu2.mode
            : BIOEMU2_MODES.includes(merged.bioemu2Mode as CmBioEmu2Mode)
                ? merged.bioemu2Mode as CmBioEmu2Mode
                : bioemu2.mode;
    const bioemu2SamplerPreset = BIOEMU2_SAMPLER_PRESETS.includes(stored.bioemu2SamplerPreset as CmBioEmu2SamplerPreset)
        ? stored.bioemu2SamplerPreset as CmBioEmu2SamplerPreset
        : rawBioemu2 && BIOEMU2_SAMPLER_PRESETS.includes(rawBioemu2.sampler_preset as CmBioEmu2SamplerPreset)
            ? bioemu2.sampler_preset
            : BIOEMU2_SAMPLER_PRESETS.includes(merged.bioemu2SamplerPreset as CmBioEmu2SamplerPreset)
                ? merged.bioemu2SamplerPreset as CmBioEmu2SamplerPreset
                : bioemu2.sampler_preset;
    const bioemu2NumSteps = finite(
        stored.bioemu2NumSteps ?? (rawBioemu2 ? rawBioemu2.num_steps : undefined) ?? merged.bioemu2NumSteps,
        bioemu2.num_steps,
    );
    const bioemu2BatchSize = finite(
        stored.bioemu2BatchSize ?? (rawBioemu2 ? rawBioemu2.batch_size : undefined) ?? merged.bioemu2BatchSize,
        bioemu2.batch_size,
    );
    const bioemu2Precision = BIOEMU2_PRECISIONS.includes(stored.bioemu2Precision as CmBioEmu2Precision)
        ? stored.bioemu2Precision as CmBioEmu2Precision
        : rawBioemu2 && BIOEMU2_PRECISIONS.includes(rawBioemu2.precision as CmBioEmu2Precision)
            ? bioemu2.precision
            : BIOEMU2_PRECISIONS.includes(merged.bioemu2Precision as CmBioEmu2Precision)
                ? merged.bioemu2Precision as CmBioEmu2Precision
                : bioemu2.precision;
    const bioemu2MatmulPrecision = BIOEMU2_MATMUL_PRECISIONS.includes(stored.bioemu2MatmulPrecision as CmBioEmu2MatmulPrecision)
        ? stored.bioemu2MatmulPrecision as CmBioEmu2MatmulPrecision
        : rawBioemu2 && BIOEMU2_MATMUL_PRECISIONS.includes(rawBioemu2.matmul_precision as CmBioEmu2MatmulPrecision)
            ? bioemu2.matmul_precision
            : BIOEMU2_MATMUL_PRECISIONS.includes(merged.bioemu2MatmulPrecision as CmBioEmu2MatmulPrecision)
                ? merged.bioemu2MatmulPrecision as CmBioEmu2MatmulPrecision
                : bioemu2.matmul_precision;
    const bioemu2PhysicalityFilterMode = BIOEMU2_PHYSICALITY_MODES.includes(stored.bioemu2PhysicalityFilterMode as CmBioEmu2PhysicalityMode)
        ? stored.bioemu2PhysicalityFilterMode as CmBioEmu2PhysicalityMode
        : rawBioemu2 && BIOEMU2_PHYSICALITY_MODES.includes(rawBioemu2.physicality_filter_mode as CmBioEmu2PhysicalityMode)
            ? bioemu2.physicality_filter_mode
            : BIOEMU2_PHYSICALITY_MODES.includes(merged.bioemu2PhysicalityFilterMode as CmBioEmu2PhysicalityMode)
                ? merged.bioemu2PhysicalityFilterMode as CmBioEmu2PhysicalityMode
                : bioemu2.physicality_filter_mode;
    const bioemu2ComputePairwiseRmsd = typeof stored.bioemu2ComputePairwiseRmsd === 'boolean'
        ? stored.bioemu2ComputePairwiseRmsd
        : rawBioemu2 && typeof rawBioemu2.compute_pairwise_rmsd === 'boolean'
            ? rawBioemu2.compute_pairwise_rmsd
            : typeof merged.bioemu2ComputePairwiseRmsd === 'boolean'
                ? merged.bioemu2ComputePairwiseRmsd
                : bioemu2.compute_pairwise_rmsd;
    const bioemu2Contacts = Array.isArray(stored.bioemu2Contacts)
        ? toBioEmu2ContactDrafts(stored.bioemu2Contacts)
        : rawBioemu2 && Array.isArray(rawBioemu2.contacts)
            ? toBioEmu2ContactDrafts(bioemu2.contacts)
            : Array.isArray(merged.bioemu2Contacts)
                ? toBioEmu2ContactDrafts(merged.bioemu2Contacts)
                : [];
    const rawBioemu2Propagation = asObject(rawBioemu2?.propagation);
    const bioemu2SamplingKind: CmBioEmu2SamplingKind = BIOEMU2_SAMPLING_KINDS.includes(stored.bioemu2SamplingKind as CmBioEmu2SamplingKind)
        ? stored.bioemu2SamplingKind as CmBioEmu2SamplingKind
        : rawBioemu2 && BIOEMU2_SAMPLING_KINDS.includes(rawBioemu2.sampling_kind as CmBioEmu2SamplingKind)
            ? rawBioemu2.sampling_kind as CmBioEmu2SamplingKind
            : BIOEMU2_SAMPLING_KINDS.includes(merged.bioemu2SamplingKind as CmBioEmu2SamplingKind)
                ? merged.bioemu2SamplingKind as CmBioEmu2SamplingKind
                : (bioemu2.sampling_kind ?? 'equilibrium');
    const resolvedBioemu2Mode: CmBioEmu2Mode = bioemu2SamplingKind === 'propagation' ? 'equilibrium' : bioemu2Mode;
    const bioemu2PropagationMode: CmBioEmu2PropagationMode = BIOEMU2_PROPAGATION_MODES.includes(stored.bioemu2PropagationMode as CmBioEmu2PropagationMode)
        ? stored.bioemu2PropagationMode as CmBioEmu2PropagationMode
        : rawBioemu2Propagation && BIOEMU2_PROPAGATION_MODES.includes(rawBioemu2Propagation.propagation_mode as CmBioEmu2PropagationMode)
            ? rawBioemu2Propagation.propagation_mode as CmBioEmu2PropagationMode
            : BIOEMU2_PROPAGATION_MODES.includes(merged.bioemu2PropagationMode as CmBioEmu2PropagationMode)
                ? merged.bioemu2PropagationMode as CmBioEmu2PropagationMode
                : (bioemu2.propagation?.propagation_mode ?? 'endpoints');
    const bioemu2LagTimeNs = finite(
        stored.bioemu2LagTimeNs ?? rawBioemu2Propagation?.lag_time_ns ?? merged.bioemu2LagTimeNs,
        bioemu2.propagation?.lag_time_ns ?? BIOEMU2_CM_DEFAULT_LAG_TIME_NS,
    );
    const bioemu2RolloutSteps = finite(
        stored.bioemu2RolloutSteps
            ?? (rawBioemu2Propagation?.propagation_mode === 'rollout' ? rawBioemu2Propagation.rollout_steps : undefined)
            ?? merged.bioemu2RolloutSteps,
        bioemu2.propagation?.propagation_mode === 'rollout'
            ? bioemu2.propagation.rollout_steps
            : BIOEMU2_CM_DEFAULT_ROLLOUT_STEPS,
    );
    const bioemu2X0Ids = asStringArray(
        stored.bioemu2X0Ids
        || merged.registered_x0_artifact_ids
        || merged.bioemu2X0Ids,
    ).slice(0, 64);
    const snapshotId = String(merged.registered_snapshot_id || merged.snapshotId || '');
    const sequenceId = String(merged.registered_sequence_id || merged.sequenceId || '');
    const importIds = asStringArray(
        merged.registered_artifact_ids
        || (typeof merged.registered_artifact_id === 'string' ? [merged.registered_artifact_id] : undefined)
        || merged.importIds,
    ).slice(0, 1);
    const frustratometerSelection = asObject(merged.frustratometer_selection);
    const hasSavedFrustratometerSettings = asObject(values?.frustratometer_settings) !== null
        || asObject(projectRequest.frustratometer_settings) !== null;
    const hasSavedStateComparison = comparison.mode === 'pairwise' || comparison.mode === 'reference';
    const frustratometerEnabled = typeof stored.frustratometerEnabled === 'boolean'
        ? stored.frustratometerEnabled
        : merged.frustratometer_requiredness === 'disabled'
            ? false
            : (merged.frustratometer_requiredness === 'required' || merged.frustratometer_requiredness === 'optional')
                ? true
                : typeof merged.frustratometerEnabled === 'boolean'
                    ? merged.frustratometerEnabled
                    : (hasSavedFrustratometerSettings || frustratometerSelection !== null || hasSavedStateComparison);
    const rawMaxCandidates = Object.prototype.hasOwnProperty.call(stored, 'frustratometerMaxCandidates')
        ? stored.frustratometerMaxCandidates
        : frustratometerSelection && Object.prototype.hasOwnProperty.call(frustratometerSelection, 'max_candidates')
            ? frustratometerSelection.max_candidates
            : merged.frustratometerMaxCandidates;
    const frustratometerMaxCandidates = rawMaxCandidates === null || rawMaxCandidates === undefined || rawMaxCandidates === ''
        ? null
        : (typeof rawMaxCandidates === 'number' && Number.isFinite(rawMaxCandidates) ? rawMaxCandidates : null);
    const rawSelectionMode = stored.frustratometerSelectionMode
        ?? frustratometerSelection?.selection_mode
        ?? merged.frustratometerSelectionMode;
    const frustratometerSelectionMode: 'evenly_spaced' | 'first_n' = rawSelectionMode === 'first_n'
        ? 'first_n'
        : 'evenly_spaced';
    const frustratometerExcludePhysicalityRejected = typeof stored.frustratometerExcludePhysicalityRejected === 'boolean'
        ? stored.frustratometerExcludePhysicalityRejected
        : typeof frustratometerSelection?.exclude_physicality_rejected === 'boolean'
            ? frustratometerSelection.exclude_physicality_rejected
            : typeof merged.frustratometerExcludePhysicalityRejected === 'boolean'
                ? merged.frustratometerExcludePhysicalityRejected
                : false;
    const frustratometerSettings = enforceCmFrustratometerSettings(
        (merged.frustratometer_settings ?? merged.frustratometerSettings) as Partial<FrustratometerSettings> | Record<string, unknown> | undefined,
    );
    return {
        ...DEFAULT_STATE,
        ...editableState,
        name: typeof merged.name === 'string' ? merged.name : DEFAULT_STATE.name,
        notes: typeof merged.notes === 'string' ? merged.notes : DEFAULT_STATE.notes,
        backend,
        snapshotId,
        sequenceId,
        checkpointId: String(merged.registered_checkpoint_id || merged.checkpointId || ''),
        configId: String(merged.registered_config_id || merged.configId || ''),
        transferId: String(merged.registered_transfer_id || merged.transferId || ''),
        referenceIds: asStringArray(merged.registered_reference_ids || merged.referenceIds),
        importIds,
        seeds: backend === 'confornets' && /^-?\d+$/.test(firstSeed) ? firstSeed : hydratedSeeds,
        samples: finite(merged.samples_per_seed ?? merged.samples, defaultSamplesForBackend),
        featureMode: (feature.mode || merged.featureMode || DEFAULT_STATE.featureMode) as CmFeaturePolicy['mode'],
        proteinMsa: typeof feature.protein_msa_enabled === 'boolean' ? feature.protein_msa_enabled : Boolean(merged.proteinMsa ?? DEFAULT_STATE.proteinMsa),
        templates: typeof feature.templates_enabled === 'boolean' ? feature.templates_enabled : Boolean(merged.templates ?? DEFAULT_STATE.templates),
        rnaMsa: typeof feature.rna_msa_enabled === 'boolean' ? feature.rna_msa_enabled : Boolean(merged.rnaMsa ?? DEFAULT_STATE.rnaMsa),
        msaSettings: hydrateHostedMsaSettings((asObject(merged.msaSettings) || asObject(feature.msa_settings) || {}) as Partial<HostedMsaSettings>),
        defaultRuntime: typeof runtime.use_default_params === 'boolean' ? runtime.use_default_params : Boolean(merged.defaultRuntime ?? true),
        nCycle: finite(runtime.n_cycle ?? merged.nCycle, DEFAULT_STATE.nCycle),
        nStep: finite(runtime.n_step ?? merged.nStep, DEFAULT_STATE.nStep),
        openddeDtype: (opendde.dtype === 'fp32' || merged.openddeDtype === 'fp32') ? 'fp32' : 'bf16',
        openddeKernelMode: (['auto', '1', '0'].includes(String(opendde.kernel_mode ?? merged.openddeKernelMode)) ? String(opendde.kernel_mode ?? merged.openddeKernelMode) : 'auto') as CmOpenDDEControls['kernel_mode'],
        openddeLowMemory: Boolean(opendde.low_memory ?? merged.openddeLowMemory ?? false),
        openddeNumericMode: (opendde.numeric_mode === 'compat' || merged.openddeNumericMode === 'compat') ? 'compat' : 'default',
        openddeEnableTf32: Boolean(opendde.enable_tf32 ?? merged.openddeEnableTf32 ?? true),
        openddeEnableCache: Boolean(opendde.enable_cache ?? merged.openddeEnableCache ?? true),
        openddeEnableFusion: Boolean(opendde.enable_fusion ?? merged.openddeEnableFusion ?? true),
        openddeDeterministic: Boolean(opendde.deterministic ?? merged.openddeDeterministic ?? false),
        openddeTriattKernel: (['auto', 'cuequivariance', 'torch'].includes(String(opendde.triatt_kernel ?? merged.openddeTriattKernel)) ? String(opendde.triatt_kernel ?? merged.openddeTriattKernel) : 'auto') as CmOpenDDEControls['triatt_kernel'],
        openddeTrimulKernel: (['auto', 'cuequivariance', 'torch'].includes(String(opendde.trimul_kernel ?? merged.openddeTrimulKernel)) ? String(opendde.trimul_kernel ?? merged.openddeTrimulKernel) : 'auto') as CmOpenDDEControls['trimul_kernel'],
        openddeCpSize: finite(opendde.cp_size ?? merged.openddeCpSize, 1),
        task: (confornets.task || merged.task || DEFAULT_STATE.task) as CmTask,
        runs: finite(confornets.runs ?? merged.runs, DEFAULT_STATE.runs),
        networks: finite(confornets.confornet_count ?? merged.networks, DEFAULT_STATE.networks),
        outputCount: Object.prototype.hasOwnProperty.call(confornets, 'output_count')
            ? finite(confornets.output_count, DEFAULT_OUTPUT_COUNT)
            : Object.prototype.hasOwnProperty.call(merged, 'outputCount')
                ? merged.outputCount === null ? null : finite(merged.outputCount, DEFAULT_OUTPUT_COUNT)
                : backend === 'confornets' ? null : DEFAULT_STATE.outputCount,
        savedSteps: typeof savedSteps === 'string' ? savedSteps : DEFAULT_STATE.savedSteps,
        maxSteps: finite(confornets.max_steps ?? merged.maxSteps, DEFAULT_STATE.maxSteps),
        numRecycles: finite(confornets.num_recycles ?? merged.numRecycles, DEFAULT_STATE.numRecycles),
        numDiffusionSteps: finite(confornets.num_diffusion_steps ?? merged.numDiffusionSteps, DEFAULT_STATE.numDiffusionSteps),
        learningRate: finite(confornets.learning_rate ?? merged.learningRate, DEFAULT_STATE.learningRate),
        gradientClip: finite(confornets.gradient_clip ?? merged.gradientClip, DEFAULT_STATE.gradientClip),
        skipMsa: Boolean(confornets.skip_msa ?? merged.skipMsa ?? DEFAULT_STATE.skipMsa),
        computeConfidence: Boolean(confornets.compute_confidence ?? merged.computeConfidence ?? DEFAULT_STATE.computeConfidence),
        saveFullConfidence: Boolean(confornets.save_full_confidence ?? merged.saveFullConfidence ?? DEFAULT_STATE.saveFullConfidence),
        computeEvaluation: Boolean(confornets.compute_evaluation ?? merged.computeEvaluation ?? DEFAULT_STATE.computeEvaluation),
        stateComparisonMode: frustratometerEnabled ? comparisonMode : 'off',
        stateComparisonTargetId: String(comparison.target_id || merged.stateComparisonTargetId || ''),
        referenceBackend,
        referenceOrderedSeed: finite(reference.ordered_seed ?? merged.referenceOrderedSeed, backend === 'bioemu2_ensemble' ? 42 : DEFAULT_STATE.referenceOrderedSeed),
        referenceSampleIndex: finite(reference.sample_index ?? merged.referenceSampleIndex, DEFAULT_STATE.referenceSampleIndex),
        referenceTask: (reference.task || merged.referenceTask || DEFAULT_STATE.referenceTask) as CmTask,
        referenceId: String(reference.reference_id || merged.referenceId || ''),
        referenceRunIndex: finite(reference.run_index ?? merged.referenceRunIndex, DEFAULT_STATE.referenceRunIndex),
        referenceSavedStep: finite(reference.saved_step ?? merged.referenceSavedStep, DEFAULT_STATE.referenceSavedStep),
        referenceConfornetIndex: finite(reference.confornet_index ?? merged.referenceConfornetIndex, DEFAULT_STATE.referenceConfornetIndex),
        referenceStagedIndex: finite(reference.staged_index ?? merged.referenceStagedIndex, DEFAULT_STATE.referenceStagedIndex),
        referenceSourceContentSha256: String(reference.source_content_sha256 || merged.referenceSourceContentSha256 || ''),
        referenceStagedReceiptSha256: String(reference.staged_receipt_sha256 || merged.referenceStagedReceiptSha256 || ''),
        frustratometerEnabled,
        frustratometerMaxCandidates,
        frustratometerSelectionMode,
        frustratometerExcludePhysicalityRejected,
        frustratometerSettings,
        bioemu2Mode: resolvedBioemu2Mode,
        bioemu2SamplerPreset,
        bioemu2NumSteps,
        bioemu2BatchSize,
        bioemu2Precision,
        bioemu2MatmulPrecision,
        bioemu2PhysicalityFilterMode,
        bioemu2ComputePairwiseRmsd,
        bioemu2Contacts,
        bioemu2SamplingKind,
        bioemu2PropagationMode,
        bioemu2LagTimeNs,
        bioemu2RolloutSteps,
        bioemu2X0Ids,
    };
};
