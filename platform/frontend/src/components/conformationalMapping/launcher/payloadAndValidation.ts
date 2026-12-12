import {
    CANONICAL_CM_ANALYSIS_POLICY,
    compileCmRuntimePolicy,
    type CmBackendCoordinates,
    type CmBioEmu2Contact,
    type CmFeaturePolicy,
    type CmSource,
    type CmSubmitRequest,
} from '../conformationalMappingApi';
import { enforceCmFrustratometerSettings, serializeBioEmu2ContactDrafts } from './helpers';
import { BIOEMU2_PROPAGATION_MODES, type LauncherState } from './types';

export interface ValidateLauncherInput {
    form: LauncherState;
    frustratometerConfigurationReady: boolean;
    frustratometerRequestedSourceId: string;
    frustratometerSelectionSourceId: string;
    frustratometerInspectionReady: boolean;
    seedValues: number[] | null;
    stepValues: number[] | null;
    selectedSnapshot: CmSource | undefined;
    snapshotTargetIds: string[];
    structureSources: CmSource[];
    parsedBioEmu2ContactsErrors: string[];
    selectedSource: CmSource | undefined;
    selectedCheckpoint: CmSource | undefined;
    selectedConfig: CmSource | undefined;
    selectedTransfer: CmSource | undefined;
    referenceSourcesCount: number;
    candidatePoolCount: number;
    expectedCount: number;
}

export function validateLauncherState(input: ValidateLauncherInput): string[] {
    const {
        form, frustratometerConfigurationReady, frustratometerRequestedSourceId, frustratometerSelectionSourceId,
        frustratometerInspectionReady, seedValues, stepValues, selectedSnapshot, snapshotTargetIds,
        structureSources, parsedBioEmu2ContactsErrors, selectedSource, selectedCheckpoint,
        selectedConfig, selectedTransfer, referenceSourcesCount, candidatePoolCount, expectedCount,
    } = input;
    const errors: string[] = [];
    if (form.frustratometerEnabled) {
        if (!frustratometerConfigurationReady) {
            errors.push('PyTorch Frustratometer integration configuration is unavailable. Launch is blocked.');
        }
        if (form.frustratometerSettings.chains && form.frustratometerSettings.chains.length > 0) {
            if (!frustratometerRequestedSourceId || frustratometerSelectionSourceId !== frustratometerRequestedSourceId) {
                errors.push('Source-specific PyTorch Frustratometer chain selection is not bound to the selected source.');
            }
            if (!frustratometerInspectionReady) {
                errors.push('Source-specific PyTorch Frustratometer chain selection requires a current exact source inspection.');
            }
        }
        if (form.frustratometerMaxCandidates !== null && (!Number.isInteger(form.frustratometerMaxCandidates) || form.frustratometerMaxCandidates < 1)) {
            errors.push('Max candidates to score must be a positive integer or left blank for all candidates.');
        }
    }
    if (!form.name.trim()) errors.push('Request name is required.');
    if (form.notes.length > 4000) errors.push('Notes cannot exceed 4,000 characters.');
    if (!['regenerate_mutated_protein_v1', 'paired_regenerate_changed_protein_v1', 'features_disabled_control_v1'].includes(form.featureMode)) {
        errors.push('Feature policy mode is not an approved contract value.');
    }
    if (!Number.isInteger(form.samples) || form.samples < 1 || form.samples > 100) errors.push('Samples must be an integer from 1 to 100.');
    if (form.backend !== 'external_import') {
        if (!seedValues?.length || new Set(seedValues).size !== seedValues.length) errors.push('Ordered seeds must be unique integers.');
        if (seedValues?.some((seed) => seed < -2147483648 || seed > 2147483647)) errors.push('Seeds must be signed 32-bit integers.');
    }
    if (form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble') {
        if (!selectedSnapshot) errors.push('Select a registered complete-complex snapshot.');
        const effectiveTemplates = form.backend === 'opendde_v2_ensemble' ? false : form.templates;
        const effectiveRnaMsa = form.backend === 'opendde_v2_ensemble' ? false : form.rnaMsa;
        if (form.featureMode === 'features_disabled_control_v1' && (form.proteinMsa || effectiveTemplates || effectiveRnaMsa)) {
            errors.push('The feature-disabled control cannot enable MSA or templates.');
        }
        if (!form.defaultRuntime && (![form.nCycle, form.nStep].every((value) => Number.isInteger(value) && value > 0))) {
            errors.push('Exact cycle and step controls must be positive integers.');
        }
        if (form.backend === 'opendde_v2_ensemble' && (!Number.isInteger(form.openddeCpSize) || form.openddeCpSize < 1 || form.openddeCpSize > 8)) {
            errors.push('OpenDDE v2 context-parallel GPU count must be an integer from 1 to 8.');
        }
    }
    if (form.backend === 'bioemu2_ensemble') {
        if (!selectedSnapshot) errors.push('Select a registered complete-complex snapshot.');
        if (form.featureMode === 'features_disabled_control_v1' && form.proteinMsa) {
            errors.push('The feature-disabled control cannot enable MSA or templates.');
        }
        if (!Number.isInteger(form.bioemu2NumSteps) || form.bioemu2NumSteps < 1 || form.bioemu2NumSteps > 2000) {
            errors.push('BioEmu2 denoising steps must be an integer from 1 to 2000.');
        }
        if (!Number.isInteger(form.bioemu2BatchSize) || form.bioemu2BatchSize < 1 || form.bioemu2BatchSize > 128) {
            errors.push('BioEmu2 batch size must be an integer from 1 to 128.');
        }
        if (form.bioemu2SamplingKind === 'propagation') {
            if (snapshotTargetIds.length > 1) errors.push('BioEmu2 time-lagged propagation requires a single target complex.');
            if (form.bioemu2Mode !== 'equilibrium') errors.push('BioEmu2 time-lagged propagation requires equilibrium mode.');
            if (!BIOEMU2_PROPAGATION_MODES.includes(form.bioemu2PropagationMode)) errors.push('BioEmu2 propagation mode must be endpoints or rollout.');
            if (typeof form.bioemu2LagTimeNs !== 'number' || !Number.isFinite(form.bioemu2LagTimeNs) || form.bioemu2LagTimeNs <= 0 || form.bioemu2LagTimeNs > 1_000_000) {
                errors.push('BioEmu2 lag time (ns) must be a positive finite number up to 1,000,000.');
            }
            if (form.bioemu2PropagationMode === 'rollout' && (!Number.isInteger(form.bioemu2RolloutSteps) || form.bioemu2RolloutSteps < 1 || form.bioemu2RolloutSteps > 2000)) {
                errors.push('BioEmu2 rollout steps must be an integer from 1 to 2000.');
            }
            if (form.bioemu2X0Ids.length < 1) {
                errors.push('Select at least one registered mmCIF starting conformation (x0).');
            } else if (form.bioemu2X0Ids.length > 64) {
                errors.push('BioEmu2 propagation supports at most 64 starting conformations (x0).');
            } else {
                if (new Set(form.bioemu2X0Ids).size !== form.bioemu2X0Ids.length) {
                    errors.push('Starting conformation (x0) selections must be unique.');
                }
                const admissibleX0Ids = new Set(structureSources.map((source) => source.source_id));
                if (form.bioemu2X0Ids.some((id) => !admissibleX0Ids.has(id))) {
                    errors.push('Starting conformations (x0) must be registered mmCIF structure uploads or prior run structure artifacts.');
                }
            }
        }
        errors.push(...parsedBioEmu2ContactsErrors);
    }
    if (form.backend === 'external_import') {
        if (form.importIds.length !== 1) errors.push('Select exactly one registered mmCIF handle.');
        if (new Set(form.importIds).size !== form.importIds.length) errors.push('Ordered import handles must be unique.');
        const admissibleIds = new Set(structureSources.map((source) => source.source_id));
        if (form.importIds.some((id) => !admissibleIds.has(id))) {
            errors.push('External import accepts registered mmCIF handles only.');
        }
    }
    if (form.backend === 'confornets') {
        if (!['diversity', 'mse', 'transfer'].includes(form.task)) errors.push('ConforNets task is not supported.');
        if (!form.sequenceId) errors.push('Select a registered single-chain protein sequence.');
        if (!selectedSource?.submission_policy) errors.push('Server-derived ConforNets submission policy is unavailable.');
        if (!selectedCheckpoint) errors.push('Select the installed managed checkpoint.');
        if (form.configId && !selectedConfig) errors.push('Select a registered ConforNets config.');
        if (!Number.isInteger(form.runs) || form.runs < 1) errors.push('Runs must be a positive integer.');
        if (!Number.isInteger(form.samples) || form.samples < 1) errors.push('Samples must be a positive integer.');
        if (!Number.isInteger(form.maxSteps) || form.maxSteps < 1) errors.push('Maximum steps must be a positive integer.');
        if (form.task === 'diversity') {
            if (!Number.isInteger(form.networks) || form.networks < 2) errors.push('Diversity requires at least two networks.');
            if (form.outputCount !== null && (!Number.isInteger(form.outputCount) || form.outputCount < 1 || form.outputCount > candidatePoolCount)) {
                errors.push('Returned outputs must be a positive integer no greater than the configured candidate pool.');
            }
            if (!stepValues?.length || new Set(stepValues).size !== stepValues.length || stepValues.some((step) => step < 0 || step > form.maxSteps)) {
                errors.push('Saved steps must be unique non-negative integers no greater than maximum steps.');
            }
        }
        if (form.task === 'mse' && (form.referenceIds.length < 1 || form.referenceIds.length > 2 || referenceSourcesCount !== form.referenceIds.length)) {
            errors.push('MSE requires one or two registered references.');
        }
        if (form.task === 'transfer' && !selectedTransfer) errors.push('Transfer requires a registered transfer-state handle.');
        if (![form.numRecycles, form.numDiffusionSteps].every(Number.isInteger) || form.numRecycles < 0 || form.numDiffusionSteps < 1) {
            errors.push('Recycle and diffusion-step controls are invalid.');
        }
        if (form.learningRate <= 0 || form.gradientClip <= 0) errors.push('Learning rate and gradient clip must be positive.');
        if (!seedValues || seedValues.length !== 1) errors.push('ConforNets requires exactly one explicit seed.');
    }
    if (form.frustratometerEnabled && form.stateComparisonMode !== 'off') {
        if (form.backend === 'external_import') {
            errors.push('State-landscape comparison requires at least two planned coordinates.');
        } else if (!form.stateComparisonTargetId.trim()) {
            errors.push('State-landscape comparison target is required.');
        } else if (form.stateComparisonMode === 'reference') {
            if (form.referenceBackend !== form.backend) errors.push('Reference coordinates must use the selected backend.');
            if ((form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble' || form.backend === 'bioemu2_ensemble') && (!Number.isInteger(form.referenceOrderedSeed) || !Number.isInteger(form.referenceSampleIndex))) {
                errors.push('Reference seed and sample must be integers.');
            }
            if (form.backend === 'confornets' && (![form.referenceRunIndex, form.referenceSavedStep, form.referenceConfornetIndex, form.referenceSampleIndex].every(Number.isInteger) || (form.referenceTask === 'mse' && !form.referenceId))) {
                errors.push('Reference ConforNets coordinates are incomplete.');
            }
        }
    }
    if (expectedCount < 1) errors.push('The current controls produce no candidate coordinates.');
    return errors;
}

export interface BuildCmSubmitPayloadInput {
    form: LauncherState;
    idempotencyKey: string;
    validationErrors: string[];
    seedValues: number[] | null;
    stepValues: number[] | null;
    parsedBioEmu2Contacts: CmBioEmu2Contact[];
    candidatePoolCount: number;
    requireValid?: boolean;
}

export function buildCmSubmitPayload({
    form, idempotencyKey, validationErrors, seedValues, stepValues, parsedBioEmu2Contacts, candidatePoolCount, requireValid = true,
}: BuildCmSubmitPayloadInput): CmSubmitRequest {
    if (requireValid && validationErrors.length) throw new Error(validationErrors.join(' '));
    const featurePolicy: CmFeaturePolicy = form.backend === 'protenix_v2_ensemble'
        ? { mode: form.featureMode, protein_msa_enabled: form.proteinMsa, templates_enabled: form.templates, rna_msa_enabled: form.rnaMsa, msa_settings: form.msaSettings }
        : form.backend === 'opendde_v2_ensemble' || form.backend === 'bioemu2_ensemble'
            ? { mode: form.featureMode, protein_msa_enabled: form.proteinMsa, templates_enabled: false, rna_msa_enabled: false, msa_settings: form.msaSettings }
            : { mode: form.featureMode, ...(form.backend === 'confornets' ? { msa_settings: form.msaSettings } : {}) };
    const excludePhysicalityRejected = form.backend === 'bioemu2_ensemble' && form.frustratometerExcludePhysicalityRejected;
    const hasFrustratometerSelection = form.frustratometerMaxCandidates !== null || excludePhysicalityRejected;
    const payload: CmSubmitRequest = {
        name: form.name.trim(), notes: form.notes.trim(), idempotency_key: idempotencyKey, backend: form.backend,
        ordered_seeds: form.backend === 'external_import' ? [0] : seedValues!,
        samples_per_seed: form.backend === 'external_import' ? 1 : form.samples,
        feature_policy: featurePolicy,
        runtime_policy: compileCmRuntimePolicy(form.backend, form.defaultRuntime, form.nCycle, form.nStep),
        analysis_policy: CANONICAL_CM_ANALYSIS_POLICY,
        frustratometer_requiredness: !form.frustratometerEnabled ? 'disabled' : hasFrustratometerSelection ? 'optional' : 'required',
    };
    if (form.frustratometerEnabled) {
        payload.frustratometer_settings = enforceCmFrustratometerSettings(form.frustratometerSettings);
        if (hasFrustratometerSelection) {
            payload.frustratometer_selection = {
                max_candidates: form.frustratometerMaxCandidates,
                selection_mode: form.frustratometerMaxCandidates === null ? 'all' : form.frustratometerSelectionMode,
                exclude_physicality_rejected: excludePhysicalityRejected,
            };
        }
    }
    if (form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble') {
        payload.registered_snapshot_id = form.snapshotId;
        if (form.backend === 'opendde_v2_ensemble') {
            payload.opendde = {
                checkpoint: 'opendde_v2',
                dtype: form.openddeDtype,
                kernel_mode: form.openddeKernelMode,
                low_memory: form.openddeLowMemory,
                numeric_mode: form.openddeNumericMode,
                enable_tf32: form.openddeEnableTf32,
                enable_cache: form.openddeEnableCache,
                enable_fusion: form.openddeEnableFusion,
                deterministic: form.openddeDeterministic,
                triatt_kernel: form.openddeTriattKernel,
                trimul_kernel: form.openddeTrimulKernel,
                cp_size: form.openddeCpSize,
            };
        }
        if (form.frustratometerEnabled && form.stateComparisonMode !== 'off' && form.stateComparisonTargetId.trim()) {
            const targetId = form.stateComparisonTargetId.trim();
            if (form.stateComparisonMode === 'reference') {
                const referenceCoordinates: CmBackendCoordinates = {
                    backend: form.backend, target_id: targetId,
                    ordered_seed: form.referenceOrderedSeed, sample_index: form.referenceSampleIndex,
                };
                payload.state_landscape_comparison = {
                    mode: 'reference', target_id: targetId, scope: 'all_other_within_target', reference_backend_coordinates: referenceCoordinates,
                };
            } else if (form.stateComparisonMode === 'pairwise') {
                payload.state_landscape_comparison = { mode: 'pairwise', target_id: targetId, scope: 'all_within_target' };
            }
        }
    }
    if (form.backend === 'bioemu2_ensemble') {
        payload.registered_snapshot_id = form.snapshotId;
        const effectiveContacts = requireValid
            ? parsedBioEmu2Contacts
            : (serializeBioEmu2ContactDrafts(form.bioemu2Contacts) as unknown as CmBioEmu2Contact[]);
        const baseBioemu2 = {
            sampler_preset: form.bioemu2SamplerPreset, num_steps: form.bioemu2NumSteps, batch_size: form.bioemu2BatchSize,
            precision: form.bioemu2Precision, matmul_precision: form.bioemu2MatmulPrecision,
            physicality_filter_mode: form.bioemu2PhysicalityFilterMode, contacts: effectiveContacts,
            compute_pairwise_rmsd: form.bioemu2ComputePairwiseRmsd,
        };
        if (form.bioemu2SamplingKind === 'propagation') {
            payload.registered_x0_artifact_ids = [...form.bioemu2X0Ids];
            payload.bioemu2 = {
                ...baseBioemu2, mode: 'equilibrium', sampling_kind: 'propagation',
                propagation: {
                    propagation_mode: form.bioemu2PropagationMode, lag_time_ns: form.bioemu2LagTimeNs,
                    rollout_steps: form.bioemu2PropagationMode === 'endpoints' ? 1 : form.bioemu2RolloutSteps,
                },
            };
        } else {
            payload.bioemu2 = { ...baseBioemu2, mode: form.bioemu2Mode };
        }
        if (form.frustratometerEnabled && form.stateComparisonMode !== 'off' && form.stateComparisonTargetId.trim()) {
            const targetId = form.stateComparisonTargetId.trim();
            if (form.stateComparisonMode === 'reference') {
                const referenceCoordinates: CmBackendCoordinates = {
                    backend: 'bioemu2_ensemble', target_id: targetId,
                    ordered_seed: form.referenceOrderedSeed, sample_index: form.referenceSampleIndex,
                };
                payload.state_landscape_comparison = {
                    mode: 'reference', target_id: targetId, scope: 'all_other_within_target', reference_backend_coordinates: referenceCoordinates,
                };
            } else if (form.stateComparisonMode === 'pairwise') {
                payload.state_landscape_comparison = { mode: 'pairwise', target_id: targetId, scope: 'all_within_target' };
            }
        }
    }
    if (form.backend === 'external_import') payload.registered_artifact_ids = [form.importIds[0]];
    if (form.backend === 'confornets') {
        payload.registered_sequence_id = form.sequenceId;
        payload.registered_checkpoint_id = form.checkpointId;
        if (form.configId) payload.registered_config_id = form.configId;
        if (form.task === 'mse') payload.registered_reference_ids = form.referenceIds;
        if (form.task === 'transfer') payload.registered_transfer_id = form.transferId;
        const confornets: NonNullable<CmSubmitRequest['confornets']> = {
            task: form.task, runs: form.task === 'transfer' ? 1 : form.runs,
            saved_steps: form.task === 'mse' ? [form.maxSteps] : form.task === 'transfer' ? [0] : stepValues!,
            confornet_count: form.task === 'diversity' ? form.networks : 1,
            samples: form.samples, max_steps: form.maxSteps, num_recycles: form.numRecycles,
            num_diffusion_steps: form.numDiffusionSteps, learning_rate: form.learningRate, gradient_clip: form.gradientClip,
            skip_msa: form.skipMsa, compute_confidence: form.computeConfidence,
            save_full_confidence: form.saveFullConfidence, compute_evaluation: form.computeEvaluation,
        };
        if (form.task !== 'diversity' || form.outputCount !== null) {
            confornets.output_count = form.task === 'diversity' ? form.outputCount! : candidatePoolCount;
        }
        payload.confornets = confornets;
        if (form.frustratometerEnabled && form.stateComparisonMode !== 'off' && form.stateComparisonTargetId.trim()) {
            const targetId = form.stateComparisonTargetId.trim();
            if (form.stateComparisonMode === 'pairwise') {
                payload.state_landscape_comparison = { mode: 'pairwise', target_id: targetId, scope: 'all_within_target' };
            } else {
                const referenceCoordinates: CmBackendCoordinates = {
                    backend: 'confornets', target_id: targetId, task: form.referenceTask,
                    test_case_id: 'bms-canonical-monomer', reference_id: form.referenceTask === 'mse' ? (form.referenceId || null) : null,
                    run_index: form.referenceRunIndex, saved_step: form.referenceSavedStep,
                    confornet_index: form.referenceConfornetIndex, sample_index: form.referenceSampleIndex,
                };
                payload.state_landscape_comparison = {
                    mode: 'reference', target_id: targetId, scope: 'all_other_within_target', reference_backend_coordinates: referenceCoordinates,
                };
            }
        }
    }
    return payload;
}

export function buildLauncherSummaries({
    effectivePayload, selectedSource, selectedCheckpoint, selectedConfig, structureSources, sourceRegistry, candidatePoolCount,
}: {
    effectivePayload: CmSubmitRequest | null;
    selectedSource: CmSource | undefined;
    selectedCheckpoint: CmSource | undefined;
    selectedConfig: CmSource | undefined;
    structureSources: CmSource[];
    sourceRegistry: CmSource[];
    candidatePoolCount: number;
}) {
    const analysisPolicySummary = effectivePayload
        ? `analysis ${effectivePayload.analysis_policy.clash_detector_id}/${effectivePayload.analysis_policy.clash_detector_version} · zero ε ${effectivePayload.analysis_policy.sign_zero_epsilon} · support ${effectivePayload.analysis_policy.outer_support_minimum}/${effectivePayload.analysis_policy.inner_support_minimum} · sign ${effectivePayload.analysis_policy.sign_consistency_minimum} · clash-free ${effectivePayload.analysis_policy.clash_free_minimum} · rank ${effectivePayload.analysis_policy.rank_stability_minimum} · common universe ${effectivePayload.analysis_policy.minimum_common_ranked_universe_size}`
        : 'analysis unresolved';
    const scientificSummary = effectivePayload ? (() => {
        if (effectivePayload.backend === 'protenix_v2_ensemble' || effectivePayload.backend === 'opendde_v2_ensemble') {
            const feature = effectivePayload.feature_policy;
            const featureSummary = feature.mode === 'features_disabled_control_v1'
                ? feature.mode
                : `${feature.mode} · protein MSA ${feature.protein_msa_enabled ? 'on' : 'off'} · templates ${feature.templates_enabled ? 'on' : 'off'} · RNA MSA ${feature.rna_msa_enabled ? 'on' : 'off'}`;
            const runtime = effectivePayload.runtime_policy.use_default_params
                ? 'installed runtime defaults'
                : `${effectivePayload.runtime_policy.n_cycle} cycles / ${effectivePayload.runtime_policy.n_step} steps`;
            const comparison = effectivePayload.state_landscape_comparison
                ? `state comparison ${effectivePayload.state_landscape_comparison.target_id}` : 'state comparison off';
            return `${effectivePayload.ordered_seeds.join(', ')} ordered seeds · ${effectivePayload.samples_per_seed} samples/seed · ${featureSummary} · ${runtime} · ${comparison} · ${analysisPolicySummary}`;
        }
        if (effectivePayload.backend === 'bioemu2_ensemble') {
            const settings = effectivePayload.bioemu2;
            const feature = effectivePayload.feature_policy;
            const featureSummary = feature.mode === 'features_disabled_control_v1'
                ? feature.mode : `${feature.mode} · protein MSA ${feature.protein_msa_enabled ? 'on' : 'off'}`;
            const comparison = effectivePayload.state_landscape_comparison
                ? `state comparison ${effectivePayload.state_landscape_comparison.target_id}` : 'state comparison off';
            const propagationSummary = settings?.sampling_kind === 'propagation' && settings.propagation
                ? `time-lagged propagation (${settings.propagation.propagation_mode}${settings.propagation.propagation_mode === 'rollout' ? `, ${settings.propagation.rollout_steps} rollout steps` : ''}, Δt=${settings.propagation.lag_time_ns} ns, ${(effectivePayload.registered_x0_artifact_ids || []).length} x0 source${(effectivePayload.registered_x0_artifact_ids || []).length === 1 ? '' : 's'}) · `
                : '';
            return `${propagationSummary}${effectivePayload.ordered_seeds.join(', ')} ordered seeds · ${effectivePayload.samples_per_seed} samples/seed · mode ${String(settings?.mode || 'equilibrium')} · sampler ${String(settings?.sampler_preset || 'default')} · ${String(settings?.num_steps ?? 200)} steps · batch ${String(settings?.batch_size ?? 4)} · ${String(settings?.precision || 'bf16-mixed')} / matmul ${String(settings?.matmul_precision || 'high')} · physicality ${String(settings?.physicality_filter_mode || 'high_quality')} · ${settings?.contacts.length ?? 0} contacts · pairwise CA-RMSD ${settings?.compute_pairwise_rmsd ? 'on' : 'off'} · ${featureSummary} · ${comparison} · ${analysisPolicySummary}`;
        }
        if (effectivePayload.backend === 'confornets') {
            const settings = effectivePayload.confornets;
            const policy = selectedSource?.submission_policy;
            const references = (effectivePayload.registered_reference_ids || []).map((sourceId) => {
                const source = structureSources.find((item) => item.source_id === sourceId);
                return source ? `${source.source_id}@${source.sha256}` : `${sourceId}@unresolved`;
            }).join(', ') || 'none';
            const transfer = effectivePayload.registered_transfer_id
                ? `${effectivePayload.registered_transfer_id}@${sourceRegistry.find((source) => source.source_id === effectivePayload.registered_transfer_id)?.sha256 || 'unresolved'}`
                : 'none';
            const returnedOutputs = settings?.output_count ?? candidatePoolCount;
            const outputPolicy = settings?.output_count === undefined ? 'full configured pool' : 'explicit returned-output limit';
            return `${String(settings?.task || 'task unresolved')} · seed ${effectivePayload.ordered_seeds[0]} · ${String(returnedOutputs)} returned outputs from ${candidatePoolCount} configured candidates (${outputPolicy}) · ${effectivePayload.samples_per_seed} diffusion samples/network checkpoint · ${String(settings?.runs ?? 'unresolved')} runs · scientific k=${String(settings?.confornet_count ?? 'unresolved')} · steps ${Array.isArray(settings?.saved_steps) ? settings.saved_steps.join(', ') : 'unresolved'} · checkpoint ${selectedCheckpoint ? `${selectedCheckpoint.source_id}@${selectedCheckpoint.sha256}` : 'unresolved'} · config ${selectedConfig ? `${selectedConfig.source_id}@${selectedConfig.sha256}` : 'installed defaults'} · chain ${policy?.chain_id || 'unresolved'} · test ${policy?.test_case_id || 'unresolved'} · benchmark ${policy?.benchmark_name || 'unresolved'} · references ${references} · transfer ${transfer} · ${String(settings?.num_recycles ?? 'unresolved')} recycles · ${String(settings?.num_diffusion_steps ?? 'unresolved')} diffusion steps · LR ${String(settings?.learning_rate ?? 'unresolved')} · clip ${String(settings?.gradient_clip ?? 'unresolved')} · MSA ${settings?.skip_msa ? 'skipped' : 'enabled'} · confidence ${settings?.compute_confidence ? 'on' : 'off'} · full confidence ${settings?.save_full_confidence ? 'on' : 'off'} · evaluation ${settings?.compute_evaluation ? 'on' : 'off'} · ${analysisPolicySummary}`;
        }
        return `${selectedSource ? `${selectedSource.source_id}@${selectedSource.sha256}` : 'source unresolved'} · immutable mmCIF normalized at admission · ${effectivePayload.feature_policy.mode} · installed runtime defaults · ${analysisPolicySummary}`;
    })() : 'Resolve blocking issues to compile the normalized request.';
    const excludeRejectedNote = effectivePayload?.frustratometer_selection?.exclude_physicality_rejected
        ? ' (excluding physicality-rejected frames)' : '';
    const frustratometerOutputsSummary = effectivePayload?.frustratometer_requiredness === 'disabled'
        ? 'PyTorch Frustratometer skipped'
        : effectivePayload?.frustratometer_requiredness === 'optional' && effectivePayload.frustratometer_selection?.max_candidates != null
            ? `PyTorch Frustratometer landscapes (up to ${effectivePayload.frustratometer_selection.max_candidates} candidates via ${effectivePayload.frustratometer_selection.selection_mode}${excludeRejectedNote}) · support and ranking receipts`
            : `PyTorch Frustratometer landscapes${excludeRejectedNote} · support and ranking receipts`;
    const expectedOutputsSummary = effectivePayload?.backend === 'confornets'
        ? `Native structures · saved-step artifacts · residue maps${effectivePayload.confornets?.compute_confidence ? ' · confidence' : ''}${effectivePayload.confornets?.compute_evaluation ? ' · evaluation' : ''} · ${frustratometerOutputsSummary}`
        : effectivePayload?.backend === 'bioemu2_ensemble'
            ? `${effectivePayload.bioemu2?.sampling_kind === 'propagation' ? 'Time-lagged propagation all-atom conformations' : 'All-atom structures'} · ${effectivePayload.bioemu2?.physicality_filter_mode === 'no_filter' ? 'physicality inspection disabled (no_filter)' : 'physicality annotations'}${effectivePayload.bioemu2?.sampling_kind === 'propagation' && effectivePayload.bioemu2.propagation?.propagation_mode === 'rollout' ? ' · rollout CA-RMSD (Stats Toolkit convergence diagnostics)' : ''}${effectivePayload.bioemu2?.compute_pairwise_rmsd ? ' · pairwise CA-RMSD (Stats Toolkit MDS)' : ''} · ${frustratometerOutputsSummary}`
            : effectivePayload?.backend === 'external_import'
                ? `Normalized structure snapshot · residue map · ${frustratometerOutputsSummary}`
                : `Native structures · residue maps · ${frustratometerOutputsSummary}`;
    return { scientificSummary, expectedOutputsSummary };
}
