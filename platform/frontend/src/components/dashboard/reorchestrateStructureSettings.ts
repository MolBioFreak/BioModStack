import { hydrateEsmfold2Settings, buildEsmfold2Params, esmfold2SettingsError, type Esmfold2Settings } from '../esmfold2Settings';
import { buildOpenDDEParams, hydrateOpenDDESettings, openddeSettingsErrors, type OpenDDESettings } from '../openddeChemistry';
import { hydrateColabfoldMsaSettings, type ColabfoldMsaSettings, hydrateMsaProvider, hydrateNeurosnapMsaSettings, type NeurosnapMsaSettings, type SavedMsaProvider } from '../../lib/msaPolicy';
import type { Job } from '../../lib/api.js';
import {
    buildBoltzCpSubmitParams,
    deriveBoltzCpGpuLaunchSettings,
    getBoltzQualityPresetValues,
    getPredictorFamiliesForSelection,

    normalizeMsaTargetShardMinSizeGb,
    normalizeMsaTargetShardMode,
    normalizeMsaTargetShards,
    parseBoltzCpGpuIds,
    type StructureMsaTargetShardMode,
    type StructurePredictionMode,
    type StructurePredictorFamily,
} from '../structurePredictionUiState.js';

export type StructurePredictor = StructurePredictorFamily;
export type StructureMsaProvider = SavedMsaProvider;
export type StructureMsaPreset = 'maximum' | 'balanced' | 'fast';
export type StructureBoltzCpOutputFormat = 'mmcif' | 'pdb';

type StructureRetryJob = Pick<Job, 'model_id' | 'mode' | 'params'>;

// Placement is narrower than legacy predictor-hint retry controls.
export const canChangeStructureExecutionTarget = (job: Job): boolean => (
    ['failed', 'cancelled'].includes(job.status)
    && ((['boltz2', 'protenix', 'opendde', 'esmfold2'].includes(job.model_id) && ['predict', 'complex'].includes(job.mode))
        || (job.model_id === 'boltz_cp_experimental' && job.mode === 'design'))
    && !job.parent_job_id && !job.child_stage && !job.awaiting_input
    && !isLegacyEnsembleStructureJob(job)
);

export interface StructureReorchestrateSettings {
    predictors: StructurePredictor[];
    esmfold2: Esmfold2Settings;
    msaProvider: StructureMsaProvider;
    neurosnapMsa: NeurosnapMsaSettings;
    colabfoldMsa: ColabfoldMsaSettings;
    msaPreset: StructureMsaPreset;
    msaTargetShardMode: StructureMsaTargetShardMode;
    msaTargetShards: number;
    msaTargetShardMinSizeGb: number;
    skipMsa: boolean;
    msaAllowEmptyFallback: boolean;
    boltz: {
        useMsa: boolean;
        recyclingSteps: number;
        samplingSteps: number;
        numSamples: number;
        maxParallelSamples: number;
        usePotentials: boolean;
        gpuCount: number;
    };
    boltzCp: {
        enabled: boolean;
        pinnedGpus: number[];
        lockGpus: boolean;
        sizeCp: number;
        cpTopology?: '2d' | '1d';
        outputFormat: StructureBoltzCpOutputFormat;
        writeFullPae: boolean;
        seed: string;
    };

    protenix: {
        useMsa: boolean;
        modelWeights: string;
        seeds: string;
        nSample: number;
        nStep: number;
        nCycle: number;
        gpuCount: number;
    };
    opendde: OpenDDESettings;
}

const DEFAULTS: StructureReorchestrateSettings = {
    predictors: ['boltz'],
    esmfold2: hydrateEsmfold2Settings(),
    msaProvider: 'colabfold_api',
    neurosnapMsa: hydrateNeurosnapMsaSettings({}),
    colabfoldMsa: hydrateColabfoldMsaSettings({}),
    msaPreset: 'fast',
    msaTargetShardMode: 'auto',
    msaTargetShards: 4,
    msaTargetShardMinSizeGb: 1,
    skipMsa: false,
    msaAllowEmptyFallback: false,
    boltz: {
        useMsa: true,
        recyclingSteps: 3,
        samplingSteps: getBoltzQualityPresetValues('max').samplingSteps,
        numSamples: 1,
        maxParallelSamples: 1,
        usePotentials: false,
        gpuCount: 1,
    },
    boltzCp: {
        enabled: false,
        pinnedGpus: [],
        lockGpus: false,
        sizeCp: 4,
        outputFormat: 'mmcif',
        writeFullPae: false,
        seed: '',
    },

    protenix: {
        useMsa: true,
        modelWeights: 'protenix-v2',
        seeds: '42',
        nSample: 5,
        nStep: 200,
        nCycle: 10,
        gpuCount: 1,
    },
    opendde: hydrateOpenDDESettings(),
};

const PREDICTOR_ORDER: StructurePredictor[] = ['boltz', 'fold_cp', 'protenix', 'opendde', 'esmfold2'];

const toBoolean = (value: unknown, fallback: boolean): boolean => {
    if (typeof value === 'boolean') return value;
    if (typeof value === 'number') return value !== 0;
    if (typeof value === 'string') {
        const normalized = value.trim().toLowerCase();
        if (['true', '1', 'yes', 'on'].includes(normalized)) return true;
        if (['false', '0', 'no', 'off'].includes(normalized)) return false;
    }
    return fallback;
};

const toInteger = (value: unknown, fallback: number, min = 1): number => {
    const parsed = Number.parseInt(String(value), 10);
    return Number.isFinite(parsed) ? Math.max(min, parsed) : fallback;
};

const normalizeMsaProvider = hydrateMsaProvider;

const normalizeMsaPreset = (value: unknown): StructureMsaPreset => {
    if (value === 'maximum' || value === 'balanced' || value === 'fast') return value;
    return 'fast';
};

const normalizeBoltzCpOutputFormat = (value: unknown): StructureBoltzCpOutputFormat => (
    String(value || '').trim().toLowerCase() === 'pdb' ? 'pdb' : 'mmcif'
);

const normalizeBoltzCpSeed = (value: unknown): string => {
    if (value === null || value === undefined) return '';
    const normalized = String(value).trim();
    return normalized;
};

const normalizeBoltzCpSizeCp = (params: Record<string, unknown>): number => {
    const direct = Number.parseInt(String(params.bcp_size_cp ?? params.size_cp ?? ''), 10);
    if (Number.isFinite(direct) && direct > 0) return Math.min(16, direct);
    const historicalPlan = String(params.bcp_shard_plan_id ?? params.shard_plan_id ?? '').trim().toLowerCase();
    if (historicalPlan === '1x1') return 1;
    if (historicalPlan === '4x4') return 16;
    return 4;
};

const normalizeProtenixModel = (): string => 'protenix-v2';

const hasPredictorHints = (params: Record<string, unknown>, predictor: StructurePredictor): boolean => {
    if (predictor === 'boltz') {
        return [
            'boltz_use_msa',
            'boltz_recycling_steps',
            'boltz_sampling_steps',
            'boltz_num_samples',
            'boltz_max_parallel_samples',
            'boltz_use_potentials',
            'boltz_gpu_count',
        ].some((key) => key in params);
    }
    if (predictor === 'opendde') {
        return [
            'opendde_checkpoint',
            'opendde_use_msa',
            'opendde_seeds',
            'opendde_n_sample',
            'opendde_n_step',
            'opendde_n_cycle',
            'opendde_dtype',
            'opendde_kernel_mode',
            'opendde_cp_size',
        ].some((key) => key in params);
    }
    return [
        'protenix_use_msa',
        'protenix_model_weights',
        'protenix_seeds',
        'protenix_n_sample',
        'protenix_n_step',
        'protenix_n_cycle',
        'protenix_gpu_count',
    ].some((key) => key in params);
};

const isBoltzCpLaunch = (job: StructureRetryJob): boolean => {
    const params = job.params || {};
    const modelId = String(job.model_id || '').trim().toLowerCase();
    const launchVariant = String(params.structure_launch_variant || '').trim().toLowerCase();
    return modelId === 'boltz_cp_experimental' || launchVariant === 'boltz_cp_experimental';
};

const resolveBoltzCpAutoFallbackGpuIds = (job: StructureRetryJob): string | null => {
    const params = job.params || {};
    const explicitPinned = parseBoltzCpGpuIds(params.pinned_gpus);
    if (explicitPinned.length > 0) {
        return null;
    }
    const rawFallback = String(params.gpu_ids ?? params.bcp_gpu_ids ?? '').trim();
    return rawFallback || null;
};

const sameValue = (left: unknown, right: unknown): boolean => {
    if (Array.isArray(left) && Array.isArray(right)) {
        return left.length === right.length && left.every((value, index) => value === right[index]);
    }
    return left === right;
};

const resolvePredictors = (job: StructureRetryJob): StructurePredictor[] => {
    const params = job.params || {};
    const explicit = String(params.pred_method || '').trim().toLowerCase();
    const predictionMode: StructurePredictionMode = String(job.mode || '').trim().toLowerCase() === 'complex' ? 'complex' : 'predict';
    if (predictionMode === 'complex' && (explicit === 'both' || explicit === 'all')) {
        return ['boltz', 'protenix'];
    }
    if (isLegacyEnsembleStructureJob(job)) {
        return [];
    }
    if (explicit) {
        const explicitPredictors = getPredictorFamiliesForSelection(predictionMode, explicit);
        if (explicitPredictors.length > 0) {
            return PREDICTOR_ORDER.filter((predictor) => explicitPredictors.includes(predictor));
        }
        return [];
    }

    const validator = String(params.structure_validator || '').trim().toLowerCase();
    const modelId = String(job.model_id || '').trim().toLowerCase();
    const hinted = new Set<StructurePredictor>();

    if (validator.includes('boltz') || modelId.includes('boltz') || hasPredictorHints(params, 'boltz')) {
        hinted.add('boltz');
    }
    if (validator.includes('protenix') || modelId.includes('protenix') || hasPredictorHints(params, 'protenix')) {
        hinted.add('protenix');
    }
    if (validator.includes('opendde') || modelId.includes('opendde') || hasPredictorHints(params, 'opendde')) {
        hinted.add('opendde');
    }
    if (isBoltzCpLaunch(job)) {
        hinted.add('fold_cp');
    }
    if (validator.includes('esmfold2') || modelId.includes('esmfold2') || 'esmfold2_gpu_count' in params) {
        hinted.add('esmfold2');
    }

    const hintedPredictors = PREDICTOR_ORDER.filter((predictor) => hinted.has(predictor));
    return hintedPredictors;
};

export const isLegacyEnsembleStructureJob = (job: StructureRetryJob): boolean => {
    const params = job.params || {};
    const explicit = String(params.pred_method || '').trim().toLowerCase();
    const predictionMode: StructurePredictionMode = String(job.mode || '').trim().toLowerCase() === 'complex' ? 'complex' : 'predict';
    return predictionMode === 'predict' && (explicit === 'both' || explicit === 'all');
};

export const isStructureReorchestrateJob = (job: StructureRetryJob): boolean => resolvePredictors(job).length > 0;

export const deriveStructureReorchestrateSettings = (job: StructureRetryJob): StructureReorchestrateSettings => {
    const params = job.params || {};
    const predictors = resolvePredictors(job);
    const boltzCpEnabled = isBoltzCpLaunch(job);
    const boltzCpPinnedGpus = boltzCpEnabled ? parseBoltzCpGpuIds(params.pinned_gpus) : [];

    const settings: StructureReorchestrateSettings = {
        predictors: predictors.length > 0 ? predictors : DEFAULTS.predictors,
        msaProvider: normalizeMsaProvider(params.msa_provider ?? (['none', 'esm'].includes(String(params.protenix_msa_backend)) ? undefined : params.protenix_msa_backend) ?? (String(params.opendde_msa_backend) === 'none' ? undefined : params.opendde_msa_backend)),
        neurosnapMsa: hydrateNeurosnapMsaSettings(params),
        colabfoldMsa: hydrateColabfoldMsaSettings(params),
        msaPreset: normalizeMsaPreset(params.msa_preset),
        msaTargetShardMode: normalizeMsaTargetShardMode(params.msa_target_shard_mode),
        msaTargetShards: normalizeMsaTargetShards(params.msa_target_shards),
        msaTargetShardMinSizeGb: normalizeMsaTargetShardMinSizeGb(params.msa_target_shard_min_size_gb),
        skipMsa: false,
        esmfold2: hydrateEsmfold2Settings(params),
        msaAllowEmptyFallback: toBoolean(params.msa_allow_empty_fallback, DEFAULTS.msaAllowEmptyFallback),
        boltz: {
            useMsa: toBoolean(params.boltz_use_msa, DEFAULTS.boltz.useMsa),
            recyclingSteps: toInteger(params.boltz_recycling_steps, DEFAULTS.boltz.recyclingSteps),
            samplingSteps: toInteger(params.boltz_sampling_steps, DEFAULTS.boltz.samplingSteps),
            numSamples: toInteger(params.boltz_num_samples, DEFAULTS.boltz.numSamples),
            maxParallelSamples: toInteger(params.boltz_max_parallel_samples, DEFAULTS.boltz.maxParallelSamples),
            usePotentials: toBoolean(params.boltz_use_potentials, DEFAULTS.boltz.usePotentials),
            gpuCount: Math.min(16, toInteger(params.boltz_gpu_count, DEFAULTS.boltz.gpuCount)),
        },
        boltzCp: {
            enabled: boltzCpEnabled,
            pinnedGpus: boltzCpPinnedGpus,
            lockGpus: boltzCpPinnedGpus.length > 0 && toBoolean(params.lock_gpus, DEFAULTS.boltzCp.lockGpus),
            sizeCp: normalizeBoltzCpSizeCp(params),
            cpTopology: (params.bcp_cp_topology ?? params.cp_topology) as '2d' | '1d' | undefined,
            outputFormat: normalizeBoltzCpOutputFormat(params.bcp_output_format ?? params.output_format),
            writeFullPae: toBoolean(params.bcp_write_full_pae ?? params.write_full_pae, DEFAULTS.boltzCp.writeFullPae),
            seed: normalizeBoltzCpSeed(params.bcp_seed ?? params.seed),
        },

        protenix: {
            useMsa: toBoolean(params.protenix_use_msa, DEFAULTS.protenix.useMsa),
            modelWeights: normalizeProtenixModel(),
            seeds: typeof params.protenix_seeds === 'string' && params.protenix_seeds.trim() ? params.protenix_seeds : DEFAULTS.protenix.seeds,
            nSample: toInteger(params.protenix_n_sample, DEFAULTS.protenix.nSample),
            nStep: toInteger(params.protenix_n_step, DEFAULTS.protenix.nStep),
            nCycle: toInteger(params.protenix_n_cycle, DEFAULTS.protenix.nCycle),
            gpuCount: Math.min(16, toInteger(params.protenix_gpu_count, DEFAULTS.protenix.gpuCount)),
        },
        opendde: hydrateOpenDDESettings(params),
    };

    const activeUseMsa = settings.predictors.map((predictor) => {
        if (predictor === 'boltz' || predictor === 'fold_cp') return settings.boltz.useMsa;
        if (predictor === 'protenix') return settings.protenix.useMsa;
        if (predictor === 'opendde') return settings.opendde.opendde_use_msa;
        if (predictor === 'esmfold2') return settings.esmfold2.use_msa;
        return false;
    });
    settings.skipMsa = activeUseMsa.length > 0 && activeUseMsa.every((value) => value === false);

    return settings;
};

export const buildStructureReorchestrateOverrides = (
    job: StructureRetryJob,
    next: StructureReorchestrateSettings,
    targetFallbackGpuIds?: string,
): Record<string, unknown> => {
    if (isLegacyEnsembleStructureJob(job)) {
        throw new Error('Legacy predict ensemble jobs are retained for historical result review only and cannot be retried.');
    }
    const previous = deriveStructureReorchestrateSettings(job);
    const overrides: Record<string, unknown> = {};

    const maybeSet = (key: string, value: unknown, prior: unknown) => {
        if (!sameValue(value, prior)) {
            overrides[key] = value;
        }
    };

    // This value comes from an explicit visible control. Always submit it so a
    // summary-row modal cannot silently inherit the source job's provider.
    overrides.msa_provider = next.msaProvider;
    if (next.msaProvider === 'neurosnap_api') Object.assign(overrides, next.neurosnapMsa);
    if (next.msaProvider === 'colabfold_api' || next.msaProvider === 'auto') {
        for (const [name, value] of Object.entries(next.colabfoldMsa)) {
            if (name in (job.params ?? {}) || value !== previous.colabfoldMsa[name as keyof ColabfoldMsaSettings] || next.msaProvider !== previous.msaProvider) overrides[name] = value;
        }
        if ('msa_use_env' in (job.params ?? {})) overrides.msa_use_env = next.colabfoldMsa.colabfold_use_env;
    }
    if (next.predictors.includes('protenix') && next.msaProvider !== previous.msaProvider) {
        overrides.protenix_msa_backend = next.msaProvider;
    }
    maybeSet('msa_preset', next.msaPreset, previous.msaPreset);
    maybeSet('msa_target_shard_mode', next.msaTargetShardMode, previous.msaTargetShardMode);
    maybeSet('msa_target_shards', next.msaTargetShards, previous.msaTargetShards);
    maybeSet('msa_target_shard_min_size_gb', next.msaTargetShardMinSizeGb, previous.msaTargetShardMinSizeGb);
    maybeSet('msa_allow_empty_fallback', next.msaAllowEmptyFallback, previous.msaAllowEmptyFallback);

    if (next.predictors.includes('boltz') || next.predictors.includes('fold_cp')) {
        maybeSet('boltz_use_msa', next.skipMsa ? false : previous.skipMsa ? true : next.boltz.useMsa, previous.boltz.useMsa);
        maybeSet('boltz_recycling_steps', next.boltz.recyclingSteps, previous.boltz.recyclingSteps);
        maybeSet('boltz_sampling_steps', next.boltz.samplingSteps, previous.boltz.samplingSteps);
        maybeSet('boltz_num_samples', next.boltz.numSamples, previous.boltz.numSamples);
        maybeSet('boltz_max_parallel_samples', next.boltz.maxParallelSamples, previous.boltz.maxParallelSamples);
        maybeSet('boltz_use_potentials', next.boltz.usePotentials, previous.boltz.usePotentials);
        if (next.predictors.includes('boltz') && !next.boltzCp.enabled) {
            maybeSet('boltz_gpu_count', Math.max(1, Math.min(16, next.boltz.gpuCount)), previous.boltz.gpuCount);
        }
    }

    if (next.boltzCp.enabled) {
        const fallbackGpuIds = resolveBoltzCpAutoFallbackGpuIds(job);
        const previousLaunch = deriveBoltzCpGpuLaunchSettings({
            pinnedGpus: previous.boltzCp.pinnedGpus,
            requestedSizeCp: previous.boltzCp.sizeCp,
            cpTopology: previous.boltzCp.cpTopology,
            fallbackGpuIds,
        });
        const nextLaunch = deriveBoltzCpGpuLaunchSettings({
            pinnedGpus: next.boltzCp.pinnedGpus,
            requestedSizeCp: next.boltzCp.sizeCp,
            cpTopology: next.boltzCp.cpTopology,
            fallbackGpuIds: targetFallbackGpuIds ?? fallbackGpuIds,
        });
        const previousParams = buildBoltzCpSubmitParams({
            outputFormat: previous.boltzCp.outputFormat,
            writeFullPae: previous.boltzCp.writeFullPae,
            seed: previous.boltzCp.seed,
            gpuIds: previousLaunch.gpuIds,
            sizeCp: previousLaunch.sizeCp,
            cpTopology: previous.boltzCp.cpTopology,
        });
        const nextParams = buildBoltzCpSubmitParams({
            outputFormat: next.boltzCp.outputFormat,
            writeFullPae: next.boltzCp.writeFullPae,
            seed: next.boltzCp.seed,
            gpuIds: nextLaunch.gpuIds,
            sizeCp: nextLaunch.sizeCp,
            cpTopology: next.boltzCp.cpTopology,
        });

        maybeSet(
            'pinned_gpus',
            next.boltzCp.pinnedGpus.length > 0 ? next.boltzCp.pinnedGpus : null,
            previous.boltzCp.pinnedGpus.length > 0 ? previous.boltzCp.pinnedGpus : null,
        );
        maybeSet(
            'lock_gpus',
            next.boltzCp.pinnedGpus.length > 0 ? next.boltzCp.lockGpus : false,
            previous.boltzCp.pinnedGpus.length > 0 ? previous.boltzCp.lockGpus : false,
        );
        if (targetFallbackGpuIds !== undefined) {
            // Ordinal equality across workers does not preserve physical placement.
            overrides.bcp_size_cp = nextParams.bcp_size_cp;
            overrides.bcp_gpu_ids = nextParams.bcp_gpu_ids ?? null;
        } else {
            maybeSet('bcp_size_cp', nextParams.bcp_size_cp, previousParams.bcp_size_cp);
            maybeSet('bcp_gpu_ids', nextParams.bcp_gpu_ids ?? null, previousParams.bcp_gpu_ids ?? null);
        }
        if (next.boltzCp.cpTopology !== undefined) overrides.bcp_cp_topology = next.boltzCp.cpTopology;
        maybeSet('bcp_output_format', nextParams.bcp_output_format, previousParams.bcp_output_format);
        maybeSet('bcp_write_full_pae', nextParams.bcp_write_full_pae, previousParams.bcp_write_full_pae);
        maybeSet('bcp_seed', nextParams.bcp_seed ?? null, previousParams.bcp_seed ?? null);
    }


    if (next.predictors.includes('esmfold2')) {
        const settings = { ...next.esmfold2, use_msa: next.skipMsa ? false : previous.skipMsa ? true : next.esmfold2.use_msa };
        const error = esmfold2SettingsError(settings);
        if (error) throw new Error(error);
        const prior = buildEsmfold2Params(previous.esmfold2);
        for (const [key, value] of Object.entries(buildEsmfold2Params(settings))) maybeSet(key, value, prior[key]);
    }

    if (next.predictors.includes('protenix')) {
        maybeSet('protenix_use_msa', next.skipMsa ? false : previous.skipMsa ? true : next.protenix.useMsa, previous.protenix.useMsa);
        if (!next.skipMsa && previous.skipMsa && ['none', 'esm'].includes(String(job.params?.protenix_msa_backend))) {
            overrides.protenix_msa_backend = next.msaProvider;
        }
        maybeSet('protenix_model_weights', next.protenix.modelWeights, previous.protenix.modelWeights);
        maybeSet('protenix_seeds', next.protenix.seeds, previous.protenix.seeds);
        maybeSet('protenix_n_sample', next.protenix.nSample, previous.protenix.nSample);
        maybeSet('protenix_n_step', next.protenix.nStep, previous.protenix.nStep);
        maybeSet('protenix_n_cycle', next.protenix.nCycle, previous.protenix.nCycle);
        maybeSet('protenix_gpu_count', Math.max(1, Math.min(16, next.protenix.gpuCount)), previous.protenix.gpuCount);
    }

    if (next.predictors.includes('opendde')) {
        const effectiveOpendde: OpenDDESettings = {
            ...next.opendde,
            opendde_use_msa: next.skipMsa ? false : previous.skipMsa ? true : next.opendde.opendde_use_msa,
        };
        const errors = openddeSettingsErrors(effectiveOpendde);
        if (errors.length > 0) throw new Error(errors[0]);
        const priorParams = buildOpenDDEParams(previous.opendde);
        const nextParams = buildOpenDDEParams(effectiveOpendde);
        const allKeys = new Set([...Object.keys(priorParams), ...Object.keys(nextParams)]);
        for (const key of allKeys) {
            maybeSet(key, nextParams[key] ?? null, priorParams[key] ?? null);
        }
        if (next.msaProvider !== previous.msaProvider && effectiveOpendde.opendde_msa_backend !== 'none' && next.msaProvider !== 'local') {
            overrides.opendde_msa_backend = next.msaProvider;
        }
        if (!next.skipMsa && previous.skipMsa && String(job.params?.opendde_msa_backend) === 'none' && next.msaProvider !== 'local') {
            overrides.opendde_msa_backend = next.msaProvider;
        }
    }

    return overrides;
};

export const resolveReorchestrateRequiredGpus = (settings: StructureReorchestrateSettings): number => {
    if (settings.boltzCp.enabled) {
        return Math.max(1, Math.min(16, settings.boltzCp.sizeCp || 1));
    }
    let count = 1;
    if (settings.predictors.includes('boltz')) count = Math.max(count, Math.min(16, settings.boltz.gpuCount || 1));
    if (settings.predictors.includes('protenix')) count = Math.max(count, Math.min(16, settings.protenix.gpuCount || 1));
    if (settings.predictors.includes('esmfold2')) count = Math.max(count, Math.min(16, settings.esmfold2.esmfold2_gpu_count || 1));
    if (settings.predictors.includes('opendde')) count = Math.max(count, Math.min(8, settings.opendde.opendde_cp_size || 1));
    return count;
};
