import {
    protenixEntityKey,
    transportProtenixComponent,
} from '../../components/protenixChemistry';
import { projectEsmfold2Component } from '../../components/Esmfold2ChemistryControls';
import { buildEsmfold2Params, esmfold2SettingsError } from '../../components/esmfold2Settings';
import {
    buildOpenDDEParams,
    openddeChemistryErrors,
    openddeSettingsErrors,
} from '../../components/openddeChemistry';
import { isExecutionTargetPool, submitJob } from '../../lib/api';
import { formatEntriesAsFasta, type BatchChunkPlan } from '../../lib/bulkBatchParser';
import { MSA_POLICY } from '../../lib/msaPolicy';
import { clampColabfoldBatchSize, DEFAULT_COLABFOLD_API_HOST } from '../../lib/msaPrefetchApi';
import {
    buildBoltzCpSubmitParams,
    buildStructureFrustratometerSubmitParams,
    buildStructureMsaSubmitParams,
    resolveStructureSubmitTarget,
} from '../../components/structurePredictionUiState.js';
import { sanitizeSequenceInput } from './helpers';
import { buildTemplateDraftParams, type StructureTemplateParamsInput } from './draftParamsBuilder';

export { buildTemplateDraftParams, type StructureTemplateParamsInput };

export function resolveStructureRequestedGpuCount(input: {
    isBoltzCpLaunch: boolean;
    boltzCpSizeCp?: number;
    bcpRequestedSizeCp?: number;
    usesOpendde: boolean;
    openddeCpSize?: number;
    usesBoltz: boolean;
    isBoltzApi?: boolean;
    boltzGpuCount?: number;
    usesProtenix: boolean;
    protenixGpuCount?: number;
    usesEsmFold2: boolean;
    esmfold2GpuCount?: number;
}): number {
    if (input.isBoltzCpLaunch) {
        return Math.max(1, Math.min(16, Math.trunc(Number(input.boltzCpSizeCp ?? input.bcpRequestedSizeCp ?? 4)) || 1));
    }
    let count = 1;
    if (input.usesOpendde) count = Math.max(count, Math.min(8, Math.trunc(Number(input.openddeCpSize ?? 1)) || 1));
    if (input.usesBoltz && !input.isBoltzApi) count = Math.max(count, Math.min(16, Math.trunc(Number(input.boltzGpuCount ?? 1)) || 1));
    if (input.usesProtenix) count = Math.max(count, Math.min(16, Math.trunc(Number(input.protenixGpuCount ?? 1)) || 1));
    if (input.usesEsmFold2) count = Math.max(count, Math.min(16, Math.trunc(Number(input.esmfold2GpuCount ?? 1)) || 1));
    return count;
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
        for (const [key, value] of Object.entries(buildEsmfold2Params(input.esmfold2Settings))) params[key] = input.currentTemplateParams[key] ?? value;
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
        if (!input.isBoltzApi) params.boltz_gpu_count = input.boltzGpuCount ?? 1;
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
        params.protenix_gpu_count = input.protenixGpuCount ?? 1;
        params.protenix_use_msa = input.protenixUseMsa;
        if (input.savedProtenixUseTemplate !== undefined) params.protenix_use_template = input.savedProtenixUseTemplate;
        params.protenix_msa_backend = input.msaBackend;
        params.protenix_target_geometry_mode = input.protenixTargetGeometryMode;
    }

    if (input.usesOpendde) {
        const settingsErrors = openddeSettingsErrors(input.openddeSettings);
        if (settingsErrors.length > 0) throw new Error(settingsErrors[0]);
        const chemErrors = openddeChemistryErrors(
            input.chemistryComponents.map((c) => c.id),
            input.protenixBonds,
            input.openddeDistanceConstraint,
            input.openddeTfgConstraint,
        );
        if (chemErrors.length > 0) throw new Error(chemErrors[0]);
        Object.assign(params, buildOpenDDEParams(input.openddeSettings, {
            bonds: input.protenixBonds,
            distanceConstraint: input.openddeDistanceConstraint,
            tfgConstraint: input.openddeTfgConstraint,
        }));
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

    if (input.chainLabels && Object.keys(input.chainLabels).length > 0) {
        // Presentation-only display labels; never mutates model inference payloads.
        params.chain_labels = { ...input.chainLabels };
    }

    if (batchEntries.length > 0) {
        params.sequence_batch_entries = batchEntries.map(({ name, sequence }) => ({ name, sequence }));
        params.sequence_batch_input = input.sequenceBatchInput;
        params.sequence_batch_prefix = input.sequenceBatchPrefix;
        if (input.complexMode) params.sequence_batch_component_id = input.resolvedSequenceBatchComponentId;
    }

    const launchContextActive = Boolean(new URLSearchParams(window.location.search).get('launch_context_id'));
    const pinnedIncludesLockGpus = Object.prototype.hasOwnProperty.call(input.initialValues || {}, 'lock_gpus');
    const pinnedIncludesAllowRetries = Object.prototype.hasOwnProperty.call(input.initialValues || {}, 'allow_retries');
    const isPoolTarget = isExecutionTargetPool(input.executionTargetId);
    const requestedGpuCount = resolveStructureRequestedGpuCount({
        isBoltzCpLaunch: input.isBoltzCpLaunch,
        boltzCpSizeCp: input.boltzCpSizeCp,
        bcpRequestedSizeCp: input.bcpRequestedSizeCp,
        usesOpendde: input.usesOpendde,
        openddeCpSize: input.openddeSettings.opendde_cp_size,
        usesBoltz: input.usesBoltz,
        isBoltzApi: input.isBoltzApi,
        boltzGpuCount: input.boltzGpuCount,
        usesProtenix: input.usesProtenix,
        protenixGpuCount: input.protenixGpuCount,
        usesEsmFold2: input.usesEsmFold2,
        esmfold2GpuCount: input.esmfold2Settings.esmfold2_gpu_count,
    });
    const effectivePinnedGpus = isPoolTarget ? [] : input.pinnedGpus;
    const effectivePinnedGpu = !isPoolTarget && requestedGpuCount <= 1 && effectivePinnedGpus.length === 1
        ? effectivePinnedGpus[0]
        : null;
    const jobRequest = {
        source_structure: input.continuationSource,
        name: input.jobName,
        execution_target_id: input.executionTargetId ?? null,
        model_id: input.submitTarget.modelId,
        mode: input.submitTarget.mode,
        params: {
            ...params,
            target_source: input.targetSource || undefined,
            pinned_gpus: effectivePinnedGpus.length > 0 ? effectivePinnedGpus : undefined,
            lock_gpus: launchContextActive && !pinnedIncludesLockGpus ? undefined : input.lockGpus && effectivePinnedGpus.length > 0,
            allow_retries: launchContextActive && !pinnedIncludesAllowRetries ? undefined : input.allowRetries,
        },
        pinned_gpu: effectivePinnedGpu,
    };
    return { jobRequest, remoteComponents, remotePrimaryChainId, targetConditioningRequested };
}

export function buildChunkedStructureJobRequests<
    T extends { name: string; params: Record<string, UntypedApiValue> },
>(
    baseJobRequest: T,
    chunkPlan: BatchChunkPlan,
    sharedBatchName: string,
    sharedBatchId?: string,
): Array<
    Omit<T, 'params'> & {
        batch_id: string;
        batch_name: string;
        params: T['params'] & {
            sequence_batch_entries: Array<{ name: string; sequence: string }>;
            sequence_batch_input: string;
        };
    }
> {
    const rawBatchName = (sharedBatchName || baseJobRequest.name || 'structure_prediction').trim() || 'structure_prediction';
    const batchName = rawBatchName.slice(0, 220);
    const batchId = sharedBatchId || crypto.randomUUID();
    const padWidth = Math.max(2, String(chunkPlan.chunkCount).length);
    return chunkPlan.chunks.map((chunk) => {
        const chunkNum = String(chunk.index + 1).padStart(padWidth, '0');
        const totalNum = String(chunk.totalChunks).padStart(padWidth, '0');
        const entries = chunk.entries.map(({ name, sequence }) => ({ name, sequence }));
        return {
            ...baseJobRequest,
            name: `${batchName}_chunk_${chunkNum}of${totalNum}`,
            batch_id: batchId,
            batch_name: rawBatchName,
            params: {
                ...baseJobRequest.params,
                sequence_batch_entries: entries,
                sequence_batch_input: formatEntriesAsFasta(entries),
            },
        };
    });
}

export async function submitStructureJobRequests(
    requests: UntypedApiValue | UntypedApiValue[],
    onPartialError?: () => void,
): Promise<Awaited<ReturnType<typeof submitJob>>> {
    const list = Array.isArray(requests) ? requests : [requests];
    if (list.length === 1) return submitJob(list[0]);
    let firstResponse: Awaited<ReturnType<typeof submitJob>> | null = null;
    for (let i = 0; i < list.length; i += 1) {
        try {
            const response = await submitJob(list[i], { launchContext: i === 0 });
            if (!firstResponse) firstResponse = response;
        } catch (error: unknown) {
            if (i > 0) {
                onPartialError?.();
                const msg = error instanceof Error ? error.message : 'Request failed';
                throw new Error(`Submitted ${i} of ${list.length} batch chunks before error: ${msg}`);
            }
            throw error;
        }
    }
    return firstResponse!;
}
