import type {
    CmBackend,
    CmBioEmu2Mode,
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
    type CmInitialValuesSource,
    type LauncherState,
} from './types';

const NON_EDITABLE_KEYS = new Set([
    'analysis', 'analysis_policy', 'frustratometerSelectionSourceId', 'frustratometer_requiredness',
    'frustratometer_selection', 'frustratometer_settings', 'bioemu2', 'opendde', 'request',
    'run_record', 'execution_target_id', 'execution_policy', '_cmAuthoritative', 'cm_request_path',
    'run_frustratometer', 'cm_admitted_request', 'cm_clone_error', 'source_job_id', 'targets',
    'protenix_snapshot_id', 'opendde_snapshot_id', 'bioemu2_snapshot_id', 'source', 'created_by',
    'request_sha256', 'schema_name', 'schema_version', 'request_id',
]);

const hasOwn = (obj: Record<string, unknown>, key: string): boolean =>
    Object.prototype.hasOwnProperty.call(obj, key);

const x0SourceIdsFromBioemu2 = (rawBioemu2: Record<string, unknown> | null): string[] | null => {
    const rawProp = asObject(rawBioemu2?.propagation);
    if (!rawProp || !Array.isArray(rawProp.x0_sources)) return null;
    return rawProp.x0_sources.flatMap((entry) => {
        const rec = asObject(entry);
        return typeof rec?.source_id === 'string' && rec.source_id.trim() ? [rec.source_id.trim()] : [];
    });
};

const resolveBioemu2Enum = <T extends string>(
    allowed: readonly T[],
    candidates: unknown[],
    fallback: T,
): T => {
    for (const candidate of candidates) {
        if (allowed.includes(candidate as T)) return candidate as T;
    }
    return fallback;
};

const resolveSeedsString = (obj: Record<string, unknown>): string | undefined => {
    if (Array.isArray(obj.ordered_seeds)) return obj.ordered_seeds.join(',');
    if (typeof obj.seeds === 'string') return obj.seeds;
    return undefined;
};

const resolveX0IdsFromScope = (scope: Record<string, unknown>, rawBioemu2: Record<string, unknown> | null): string[] | null => {
    if (Array.isArray(scope.registered_x0_artifact_ids)) return asStringArray(scope.registered_x0_artifact_ids);
    const fromProp = x0SourceIdsFromBioemu2(rawBioemu2);
    if (fromProp !== null) return fromProp;
    if (Array.isArray(scope.bioemu2X0Ids)) return asStringArray(scope.bioemu2X0Ids);
    return null;
};

const resolveFrustratometerEnabled = (
    scope: Record<string, unknown>,
    comparison: Record<string, unknown> | null,
): boolean | undefined => {
    if (scope.frustratometer_requiredness === 'disabled') return false;
    if (scope.frustratometer_requiredness === 'required' || scope.frustratometer_requiredness === 'optional') return true;
    if (typeof scope.frustratometerEnabled === 'boolean') return scope.frustratometerEnabled;
    if (asObject(scope.frustratometer_settings) !== null || asObject(scope.frustratometer_selection) !== null) return true;
    if (comparison && (comparison.mode === 'pairwise' || comparison.mode === 'reference')) return true;
    return undefined;
};

export const hydrateState = (
    values?: Record<string, unknown>,
    source?: CmInitialValuesSource,
): LauncherState => {
    let stored: Record<string, unknown> = {};
    try { stored = asObject(JSON.parse(sessionStorage.getItem(STATE_KEY) || '{}')) || {}; } catch { stored = {}; }
    const projectRequest = asObject(values?.request);
    const explicit: Record<string, unknown> = {
        ...(values || {}),
        ...(projectRequest || {}),
    };
    const hasProjectRequest = projectRequest !== null && Object.keys(projectRequest).length > 0;
    const isAuthoritative = source === 'project'
        || source === 'clone'
        || (source !== 'defaults' && (
            explicit._cmAuthoritative === true
            || hasProjectRequest
            || typeof explicit.backend === 'string'
            || typeof explicit.registered_snapshot_id === 'string'
            || typeof explicit.protenix_snapshot_id === 'string'
            || typeof explicit.opendde_snapshot_id === 'string'
            || typeof explicit.bioemu2_snapshot_id === 'string'
            || typeof explicit.registered_sequence_id === 'string'
            || Array.isArray(explicit.registered_artifact_ids)
            || Array.isArray(explicit.registered_x0_artifact_ids)
            || asObject(explicit.run_record) !== null
        ));
    const primary: Record<string, unknown> = source === 'defaults' ? stored : explicit;
    const secondary: Record<string, unknown> = source === 'defaults'
        ? explicit
        : isAuthoritative
            ? {}
            : stored;
    const merged: Record<string, unknown> = { ...secondary, ...primary };
    const editableState = Object.fromEntries(
        Object.entries(merged).filter(([key]) => !NON_EDITABLE_KEYS.has(key)),
    );
    const confornets = asObject(primary.confornets) || asObject(secondary.confornets) || {};
    const opendde = asObject(primary.opendde) || asObject(secondary.opendde) || {};
    const primaryBioemu2 = asObject(primary.bioemu2);
    const secondaryBioemu2 = asObject(secondary.bioemu2);
    const rawBioemu2 = primaryBioemu2 || secondaryBioemu2;
    const bioemu2 = normalizeBioEmu2TemplateDraft(rawBioemu2, { preserveInvalidContacts: true });
    const primaryFeature = asObject(primary.feature_policy);
    const secondaryFeature = asObject(secondary.feature_policy);
    const runtime = asObject(primary.runtime_policy) || asObject(secondary.runtime_policy) || {};
    const primaryComparison = asObject(primary.state_landscape_comparison);
    const secondaryComparison = asObject(secondary.state_landscape_comparison);
    const comparison = primaryComparison || secondaryComparison || {};
    const reference = asObject(comparison.reference_backend_coordinates) || {};
    const runRecord = asObject(primary.run_record) || asObject(secondary.run_record);
    const selectedInput = asObject(runRecord?.selected_input);

    const backend = resolveBioemu2Enum(
        CM_BACKENDS,
        [primary.backend, secondary.backend],
        DEFAULT_STATE.backend,
    );
    const defaultSeedsForBackend = backend === 'bioemu2_ensemble' ? DEFAULT_BIOEMU2_SEEDS : DEFAULT_STATE.seeds;
    const defaultSamplesForBackend = backend === 'bioemu2_ensemble' ? DEFAULT_BIOEMU2_SAMPLES : DEFAULT_STATE.samples;
    const orderedSeeds = resolveSeedsString(primary) ?? resolveSeedsString(secondary);
    const hydratedSeeds = typeof orderedSeeds === 'string' ? orderedSeeds : defaultSeedsForBackend;
    const firstSeed = hydratedSeeds.split(',')[0].trim();
    const savedSteps = Array.isArray(confornets.saved_steps)
        ? confornets.saved_steps.join(',')
        : (typeof primary.savedSteps === 'string' ? primary.savedSteps : secondary.savedSteps);
    const comparisonMode = comparison.mode === 'pairwise' || comparison.mode === 'reference'
        ? comparison.mode
        : (primary.stateComparisonMode === 'pairwise' || primary.stateComparisonMode === 'reference'
            ? primary.stateComparisonMode
            : (secondary.stateComparisonMode === 'pairwise' || secondary.stateComparisonMode === 'reference'
                ? secondary.stateComparisonMode
                : DEFAULT_STATE.stateComparisonMode));
    const referenceBackend = CM_BACKENDS.includes(String(reference.backend) as CmBackend)
        ? reference.backend as CmBackend : backend;

    const primaryProp = asObject(primaryBioemu2?.propagation);
    const secondaryProp = asObject(secondaryBioemu2?.propagation);
    const bioemu2Mode = resolveBioemu2Enum(
        BIOEMU2_MODES,
        [primaryBioemu2?.mode, primary.bioemu2Mode, secondaryBioemu2?.mode, secondary.bioemu2Mode],
        bioemu2.mode,
    );
    const bioemu2SamplerPreset = resolveBioemu2Enum(
        BIOEMU2_SAMPLER_PRESETS,
        [primaryBioemu2?.sampler_preset, primary.bioemu2SamplerPreset, secondaryBioemu2?.sampler_preset, secondary.bioemu2SamplerPreset],
        bioemu2.sampler_preset,
    );
    const bioemu2NumSteps = finite(
        primaryBioemu2?.num_steps ?? primary.bioemu2NumSteps ?? secondaryBioemu2?.num_steps ?? secondary.bioemu2NumSteps,
        bioemu2.num_steps,
    );
    const bioemu2BatchSize = finite(
        primaryBioemu2?.batch_size ?? primary.bioemu2BatchSize ?? secondaryBioemu2?.batch_size ?? secondary.bioemu2BatchSize,
        bioemu2.batch_size,
    );
    const bioemu2Precision = resolveBioemu2Enum(
        BIOEMU2_PRECISIONS,
        [primaryBioemu2?.precision, primary.bioemu2Precision, secondaryBioemu2?.precision, secondary.bioemu2Precision],
        bioemu2.precision,
    );
    const bioemu2MatmulPrecision = resolveBioemu2Enum(
        BIOEMU2_MATMUL_PRECISIONS,
        [primaryBioemu2?.matmul_precision, primary.bioemu2MatmulPrecision, secondaryBioemu2?.matmul_precision, secondary.bioemu2MatmulPrecision],
        bioemu2.matmul_precision,
    );
    const bioemu2PhysicalityFilterMode = resolveBioemu2Enum(
        BIOEMU2_PHYSICALITY_MODES,
        [primaryBioemu2?.physicality_filter_mode, primary.bioemu2PhysicalityFilterMode, secondaryBioemu2?.physicality_filter_mode, secondary.bioemu2PhysicalityFilterMode],
        bioemu2.physicality_filter_mode,
    );
    const bioemu2ComputePairwiseRmsd = typeof primaryBioemu2?.compute_pairwise_rmsd === 'boolean'
        ? primaryBioemu2.compute_pairwise_rmsd
        : typeof primary.bioemu2ComputePairwiseRmsd === 'boolean'
            ? primary.bioemu2ComputePairwiseRmsd
            : typeof secondaryBioemu2?.compute_pairwise_rmsd === 'boolean'
                ? secondaryBioemu2.compute_pairwise_rmsd
                : typeof secondary.bioemu2ComputePairwiseRmsd === 'boolean'
                    ? secondary.bioemu2ComputePairwiseRmsd
                    : bioemu2.compute_pairwise_rmsd;
    const bioemu2Contacts = primaryBioemu2 && Array.isArray(primaryBioemu2.contacts)
        ? toBioEmu2ContactDrafts(primaryBioemu2.contacts)
        : Array.isArray(primary.bioemu2Contacts)
            ? toBioEmu2ContactDrafts(primary.bioemu2Contacts)
            : secondaryBioemu2 && Array.isArray(secondaryBioemu2.contacts)
                ? toBioEmu2ContactDrafts(secondaryBioemu2.contacts)
                : Array.isArray(secondary.bioemu2Contacts)
                    ? toBioEmu2ContactDrafts(secondary.bioemu2Contacts)
                    : [];
    const bioemu2SamplingKind = resolveBioemu2Enum(
        BIOEMU2_SAMPLING_KINDS,
        [primaryBioemu2?.sampling_kind, primary.bioemu2SamplingKind, secondaryBioemu2?.sampling_kind, secondary.bioemu2SamplingKind],
        bioemu2.sampling_kind ?? 'equilibrium',
    );
    const resolvedBioemu2Mode: CmBioEmu2Mode = bioemu2SamplingKind === 'propagation' ? 'equilibrium' : bioemu2Mode;
    const bioemu2PropagationMode = resolveBioemu2Enum(
        BIOEMU2_PROPAGATION_MODES,
        [primaryProp?.propagation_mode, primary.bioemu2PropagationMode, secondaryProp?.propagation_mode, secondary.bioemu2PropagationMode],
        bioemu2.propagation?.propagation_mode ?? 'endpoints',
    );
    const bioemu2LagTimeNs = finite(
        primaryProp?.lag_time_ns ?? primary.bioemu2LagTimeNs ?? secondaryProp?.lag_time_ns ?? secondary.bioemu2LagTimeNs,
        bioemu2.propagation?.lag_time_ns ?? BIOEMU2_CM_DEFAULT_LAG_TIME_NS,
    );
    const bioemu2RolloutSteps = finite(
        (primaryProp?.propagation_mode === 'rollout' ? primaryProp.rollout_steps : undefined)
            ?? primary.bioemu2RolloutSteps
            ?? (secondaryProp?.propagation_mode === 'rollout' ? secondaryProp.rollout_steps : undefined)
            ?? secondary.bioemu2RolloutSteps,
        bioemu2.propagation?.propagation_mode === 'rollout'
            ? bioemu2.propagation.rollout_steps
            : BIOEMU2_CM_DEFAULT_ROLLOUT_STEPS,
    );
    const bioemu2X0Ids = (
        resolveX0IdsFromScope(primary, primaryBioemu2)
        ?? resolveX0IdsFromScope(secondary, secondaryBioemu2)
        ?? []
    ).slice(0, 64);

    const snapshotId = String(
        primary.registered_snapshot_id
        || primary.protenix_snapshot_id
        || primary.opendde_snapshot_id
        || primary.bioemu2_snapshot_id
        || (selectedInput?.source_kind === 'complex_snapshot' ? selectedInput.source_id : '')
        || primary.snapshotId
        || secondary.registered_snapshot_id
        || secondary.protenix_snapshot_id
        || secondary.opendde_snapshot_id
        || secondary.bioemu2_snapshot_id
        || secondary.snapshotId
        || '',
    );
    const sequenceId = String(
        primary.registered_sequence_id
        || (selectedInput?.source_kind === 'protein_sequence' ? selectedInput.source_id : '')
        || primary.sequenceId
        || secondary.registered_sequence_id
        || secondary.sequenceId
        || '',
    );
    const importIds = asStringArray(
        primary.registered_artifact_ids
        || (typeof primary.registered_artifact_id === 'string' ? [primary.registered_artifact_id] : undefined)
        || (backend === 'external_import' && typeof selectedInput?.source_id === 'string' ? [selectedInput.source_id] : undefined)
        || primary.importIds
        || secondary.registered_artifact_ids
        || (typeof secondary.registered_artifact_id === 'string' ? [secondary.registered_artifact_id] : undefined)
        || secondary.importIds,
    ).slice(0, 1);

    const primaryFrustraSelection = asObject(primary.frustratometer_selection);
    const secondaryFrustraSelection = asObject(secondary.frustratometer_selection);
    const frustratometerEnabled = resolveFrustratometerEnabled(primary, primaryComparison)
        ?? resolveFrustratometerEnabled(secondary, secondaryComparison)
        ?? false;
    const rawMaxCandidates = primaryFrustraSelection && hasOwn(primaryFrustraSelection, 'max_candidates')
        ? primaryFrustraSelection.max_candidates
        : hasOwn(primary, 'frustratometerMaxCandidates')
            ? primary.frustratometerMaxCandidates
            : secondaryFrustraSelection && hasOwn(secondaryFrustraSelection, 'max_candidates')
                ? secondaryFrustraSelection.max_candidates
                : secondary.frustratometerMaxCandidates;
    const frustratometerMaxCandidates = rawMaxCandidates === null || rawMaxCandidates === undefined || rawMaxCandidates === ''
        ? null
        : (typeof rawMaxCandidates === 'number' && Number.isFinite(rawMaxCandidates) ? rawMaxCandidates : null);
    const rawSelectionMode = primaryFrustraSelection?.selection_mode
        ?? primary.frustratometerSelectionMode
        ?? secondaryFrustraSelection?.selection_mode
        ?? secondary.frustratometerSelectionMode;
    const frustratometerSelectionMode: 'evenly_spaced' | 'first_n' = rawSelectionMode === 'first_n'
        ? 'first_n'
        : 'evenly_spaced';
    const frustratometerExcludePhysicalityRejected = typeof primaryFrustraSelection?.exclude_physicality_rejected === 'boolean'
        ? primaryFrustraSelection.exclude_physicality_rejected
        : typeof primary.frustratometerExcludePhysicalityRejected === 'boolean'
            ? primary.frustratometerExcludePhysicalityRejected
            : typeof secondaryFrustraSelection?.exclude_physicality_rejected === 'boolean'
                ? secondaryFrustraSelection.exclude_physicality_rejected
                : typeof secondary.frustratometerExcludePhysicalityRejected === 'boolean'
                    ? secondary.frustratometerExcludePhysicalityRejected
                    : false;
    const frustratometerSettings = enforceCmFrustratometerSettings(
        (primary.frustratometer_settings ?? primary.frustratometerSettings ?? secondary.frustratometer_settings ?? secondary.frustratometerSettings) as Partial<FrustratometerSettings> | Record<string, unknown> | undefined,
    );
    const resolvedName = typeof primary.name === 'string' && primary.name.trim()
        ? primary.name
        : typeof runRecord?.name === 'string' && runRecord.name.trim()
            ? runRecord.name
            : typeof secondary.name === 'string' && secondary.name.trim()
                ? secondary.name
                : DEFAULT_STATE.name;
    const resolvedNotes = typeof primary.notes === 'string'
        ? primary.notes
        : typeof runRecord?.notes === 'string'
            ? runRecord.notes
            : typeof secondary.notes === 'string'
                ? secondary.notes
                : DEFAULT_STATE.notes;

    return {
        ...DEFAULT_STATE,
        ...editableState,
        name: resolvedName,
        notes: resolvedNotes,
        backend,
        snapshotId,
        sequenceId,
        checkpointId: String(primary.registered_checkpoint_id || primary.checkpointId || secondary.registered_checkpoint_id || secondary.checkpointId || ''),
        configId: String(primary.registered_config_id || primary.configId || secondary.registered_config_id || secondary.configId || ''),
        transferId: String(primary.registered_transfer_id || primary.transferId || secondary.registered_transfer_id || secondary.transferId || ''),
        referenceIds: asStringArray(primary.registered_reference_ids || primary.referenceIds || secondary.registered_reference_ids || secondary.referenceIds),
        importIds,
        seeds: backend === 'confornets' && /^-?\d+$/.test(firstSeed) ? firstSeed : hydratedSeeds,
        samples: finite(primary.samples_per_seed ?? primary.samples ?? secondary.samples_per_seed ?? secondary.samples, defaultSamplesForBackend),
        featureMode: (primaryFeature?.mode || primary.featureMode || secondaryFeature?.mode || secondary.featureMode || DEFAULT_STATE.featureMode) as CmFeaturePolicy['mode'],
        proteinMsa: typeof primaryFeature?.protein_msa_enabled === 'boolean'
            ? primaryFeature.protein_msa_enabled
            : typeof primary.proteinMsa === 'boolean'
                ? primary.proteinMsa
                : typeof secondaryFeature?.protein_msa_enabled === 'boolean'
                    ? secondaryFeature.protein_msa_enabled
                    : Boolean(secondary.proteinMsa ?? DEFAULT_STATE.proteinMsa),
        templates: typeof primaryFeature?.templates_enabled === 'boolean'
            ? primaryFeature.templates_enabled
            : typeof primary.templates === 'boolean'
                ? primary.templates
                : typeof secondaryFeature?.templates_enabled === 'boolean'
                    ? secondaryFeature.templates_enabled
                    : Boolean(secondary.templates ?? DEFAULT_STATE.templates),
        rnaMsa: typeof primaryFeature?.rna_msa_enabled === 'boolean'
            ? primaryFeature.rna_msa_enabled
            : typeof primary.rnaMsa === 'boolean'
                ? primary.rnaMsa
                : typeof secondaryFeature?.rna_msa_enabled === 'boolean'
                    ? secondaryFeature.rna_msa_enabled
                    : Boolean(secondary.rnaMsa ?? DEFAULT_STATE.rnaMsa),
        msaSettings: hydrateHostedMsaSettings((
            asObject(primaryFeature?.msa_settings)
            || asObject(primary.msaSettings)
            || asObject(secondaryFeature?.msa_settings)
            || asObject(secondary.msaSettings)
            || {}
        ) as Partial<HostedMsaSettings>),
        defaultRuntime: typeof runtime.use_default_params === 'boolean' ? runtime.use_default_params : Boolean(primary.defaultRuntime ?? secondary.defaultRuntime ?? true),
        nCycle: finite(runtime.n_cycle ?? primary.nCycle ?? secondary.nCycle, DEFAULT_STATE.nCycle),
        nStep: finite(runtime.n_step ?? primary.nStep ?? secondary.nStep, DEFAULT_STATE.nStep),
        openddeDtype: (opendde.dtype === 'fp32' || primary.openddeDtype === 'fp32' || secondary.openddeDtype === 'fp32') ? 'fp32' : 'bf16',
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
        outputCount: hasOwn(confornets, 'output_count')
            ? finite(confornets.output_count, DEFAULT_OUTPUT_COUNT)
            : hasOwn(merged, 'outputCount')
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
