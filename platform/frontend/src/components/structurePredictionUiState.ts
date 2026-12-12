import { hydrateColabfoldMsaSettings, type ColabfoldMsaSettings, resolveMsaSearchBackend, hydrateNeurosnapMsaSettings, type NeurosnapMsaSettings, type SavedMsaProvider } from '../lib/msaPolicy';
import { buildFrustratometerLaunchParams } from './frustratometer/frustratometerLaunchParams';
import type { FrustratometerSettings } from '../lib/frustratometerApi';

export type StructurePredictionMode = 'predict' | 'complex';
export type StructurePredictorFamily = 'boltz' | 'fold_cp' | 'protenix' | 'opendde' | 'esmfold2';
export type LegacyStructurePredictorSelection = 'both' | 'all';
export type StructurePredictorSelection = StructurePredictorFamily | 'boltz_api' | 'boltz_protenix';
export type StructurePredictorRequest = StructurePredictorSelection | LegacyStructurePredictorSelection;
export type BoltzQualityPresetId = 'quick' | 'balanced' | 'max' | 'custom';
export type StructureLaunchVariant = 'default' | 'boltz_cp_experimental';
export type StructureMsaProvider = SavedMsaProvider;
export type StructureMsaPreset = 'maximum' | 'balanced' | 'fast';
export type StructureMsaTargetShardMode = 'auto' | 'required' | 'off';

export const BOLTZ_NUM_SAMPLES_HELP_TEXT = 'Generates this many final ranked candidate structures from the same input. model_0 is the top-ranked candidate; additional samples are alternative candidates.';
export const BOLTZ_MAX_PARALLEL_SAMPLES_HELP_TEXT = 'Caps the denoiser-forward chunk size across already-requested Boltz diffusion/FK particles. Lower can reduce neural-network VRAM spikes, but this is not a full one-at-a-time job guarantee.';

export interface StructurePredictorOption {
    id: StructurePredictorSelection;
    name: string;
    desc: string;
    color: 'blue' | 'green' | 'violet' | 'purple' | 'amber' | 'indigo';
    disabled?: boolean;
    disabledReason?: string;
}

export interface ResolvedStructurePredictorSelection {
    requestedSelection: string;
    canonicalSelection: StructurePredictorSelection;
    families: StructurePredictorFamily[];
    valid: boolean;
    error?: string;
}

export interface BoltzQualitySliderState {
    presetId: BoltzQualityPresetId;
    sliderValue: number;
    sliderMax: number;
    label: string;
    samplingSteps: number;
}

export interface TargetPreviewSelection {
    chain_id: string;
    color: { r: number; g: number; b: number };
    focus: boolean;
}

export interface TargetPreviewSourceInput {
    previewUrl?: string | null;
    stagedPath?: string | null;
    detectedFormat?: 'pdb' | 'cif' | 'mmcif' | string | null;
    contentType?: string | null;
    targetSource?: {
        name?: string | null;
        url?: string | null;
        path?: string | null;
        format?: string | null;
        contentType?: string | null;
        document?: {
            format?: string | null;
            logical_path?: string | null;
            download_url?: string | null;
        } | null;
    } | null;
}

export interface StructureLaunchConfig {
    variant: StructureLaunchVariant;
    submitModelId: 'boltz2' | 'boltz_cp_experimental';
    submitMode: 'predict' | 'design';
    allowPredictorSelection: boolean;
    showParallelJobs: boolean;
    showSequenceBatch: boolean;
    showMsaControls: boolean;
    forcedPredictor: StructurePredictorFamily | null;
}

export interface BoltzCpGpuLaunchInput {
    pinnedGpus: number[];
    cpTopology?: '2d' | '1d';
    requestedSizeCp?: number | null;
    fallbackGpuIds?: string | null;
}

export interface StructureSubmitTarget {
    modelId: 'boltz2' | 'boltz_api' | 'protenix' | 'opendde' | 'esmfold2' | 'boltz_cp_experimental';
    mode: 'predict' | 'complex' | 'design';
}

export interface ResolveStructureSubmitTargetInput {
    launchConfig: StructureLaunchConfig;
    predictionMode: StructurePredictionMode;
    predictorSelection: StructurePredictorSelection | string | null | undefined;
}

export interface BoltzCpSubmitParamsInput {
    cpTopology?: '2d' | '1d';
    outputFormat: 'mmcif' | 'pdb';
    writeFullPae: boolean;
    seed?: string | null;
    gpuIds?: string | null;
    sizeCp: number;
}

export interface StructureMsaSubmitParamsInput {
    provider: StructureMsaProvider;
    neurosnap?: Partial<NeurosnapMsaSettings>;
    colabfold?: Partial<ColabfoldMsaSettings>;
    preset: StructureMsaPreset;
    targetShardMode?: StructureMsaTargetShardMode | string | null;
    targetShards?: number | string | null;
    targetShardMinSizeGb?: number | string | null;
}

export interface BoltzApiStructureRequestInput {
    name: string;
    clientRequestId: string;
    sequence: string;
    primaryChainId: string;
    complexComponents: Array<Record<string, unknown>>;
    numSamples: number;
    useMsa: boolean;
    // This field is deliberately not serialized. It keeps the payload boundary
    // explicit when a caller has local-only controls in scope.
    localControls?: {
        pinnedGpus?: number[];
        diffusionSamplingSteps?: number;
        recyclingSteps?: number;
        usePotentials?: boolean;
        denoiserChunkLimit?: number;
    };
}

const TARGET_PREVIEW_HIGHLIGHT = { r: 59, g: 130, b: 246 };
type StructureInitialValues = Record<string, unknown>;
type BoltzCpSubmitParams = Record<string, string | number | boolean>;
type StructureMsaSubmitParams = Record<string, string | number | boolean>;

export const DEFAULT_STRUCTURE_MSA_TARGET_SHARD_MODE: StructureMsaTargetShardMode = 'auto';
export const DEFAULT_STRUCTURE_MSA_TARGET_SHARDS = 4;
export const DEFAULT_STRUCTURE_MSA_TARGET_SHARD_MIN_SIZE_GB = 1;
export const DEFAULT_STRUCTURE_MSA_PROVIDER: StructureMsaProvider = 'colabfold_api';

const toBoltzApiNativeComponents = (components: Array<Record<string, unknown>>) => components.map((component) => {
    const type = String(component.type || '').toLowerCase();
    const providerType = type === 'peptide' ? 'protein'
        : type === 'ion' || (type === 'ligand' && component.ccd) ? 'ligand_ccd'
        : type === 'ligand' ? 'ligand_smiles'
        : type;
    const value = providerType === 'ligand_ccd'
        ? component.ccd
        : providerType === 'ligand_smiles'
            ? component.smiles
            : component.sequence;
    const rawChainIds = component.chain_ids ?? component.id;
    const chainIds = Array.isArray(rawChainIds) ? rawChainIds : [rawChainIds];
    return { type: providerType, value, chain_ids: chainIds };
});

/** Build the narrow provider request; local runtime controls never cross this boundary. */
export const buildBoltzApiStructureRequest = ({
    name,
    clientRequestId,
    sequence,
    primaryChainId,
    complexComponents,
    numSamples,
    useMsa,
}: BoltzApiStructureRequestInput) => ({
    name,
    client_request_id: clientRequestId,
    model: 'boltz-2.1' as const,
    sequence,
    primary_chain_id: primaryChainId,
    complex_components: toBoltzApiNativeComponents(complexComponents),
    num_samples: Math.max(1, Math.min(10, Math.floor(Number(numSamples) || 1))),
    use_msa: useMsa,
});

export const normalizeMsaTargetShardMode = (value: unknown): StructureMsaTargetShardMode => {
    const normalized = String(value || '').trim().toLowerCase();
    if (normalized === 'required' || normalized === 'off') {
        return normalized;
    }
    return DEFAULT_STRUCTURE_MSA_TARGET_SHARD_MODE;
};

export const normalizeMsaTargetShards = (value: unknown): number => {
    const parsed = Number.parseInt(String(value), 10);
    return Number.isFinite(parsed) ? Math.max(1, parsed) : DEFAULT_STRUCTURE_MSA_TARGET_SHARDS;
};

export const normalizeMsaTargetShardMinSizeGb = (value: unknown): number => {
    const parsed = Number.parseFloat(String(value));
    return Number.isFinite(parsed) ? Math.max(0, parsed) : DEFAULT_STRUCTURE_MSA_TARGET_SHARD_MIN_SIZE_GB;
};

const toStructureLaunchVariant = (initialValues?: StructureInitialValues | null): StructureLaunchVariant => {
    const normalized = String(
        initialValues?.structure_launch_variant
        || initialValues?.template_model_id
        || initialValues?.model_id
        || ''
    ).trim().toLowerCase();
    if (normalized === 'boltz_cp_experimental') return 'boltz_cp_experimental';
    return 'default';
};

export const parseBoltzCpGpuIds = (value: unknown): number[] => {
    const rawValues = Array.isArray(value)
        ? value
        : String(value || '')
            .split(',')
            .map((token) => token.trim())
            .filter(Boolean);

    const seen = new Set<number>();
    const parsed: number[] = [];
    for (const rawValue of rawValues) {
        const gpuId = Number.parseInt(String(rawValue), 10);
        if (!Number.isFinite(gpuId) || gpuId < 0 || seen.has(gpuId)) {
            continue;
        }
        seen.add(gpuId);
        parsed.push(gpuId);
    }
    return parsed;
};

const getLargestSquareDivisor = (gpuCount: number, requestedSizeCp?: number | null): number => {
    if (!Number.isFinite(gpuCount) || gpuCount < 1) {
        return 1;
    }

    const preferred = Number.parseInt(String(requestedSizeCp ?? gpuCount), 10);
    const requested = Number.isFinite(preferred) && preferred > 0 ? preferred : gpuCount;

    let best = 1;
    for (let candidate = 1; candidate <= gpuCount; candidate += 1) {
        if (gpuCount % candidate !== 0) {
            continue;
        }
        const root = Math.sqrt(candidate);
        if (!Number.isInteger(root) || candidate > requested) {
            continue;
        }
        best = candidate;
    }
    return best;
};

export const resolveStructureLaunchConfig = (initialValues?: StructureInitialValues | null): StructureLaunchConfig => {
    const variant = toStructureLaunchVariant(initialValues);
    if (variant === 'boltz_cp_experimental') {
        return {
            variant,
            submitModelId: 'boltz_cp_experimental',
            submitMode: 'design',
            allowPredictorSelection: true,
            showParallelJobs: false,
            showSequenceBatch: true,
            showMsaControls: true,
            forcedPredictor: 'fold_cp',
        };
    }


    return {
        variant: 'default',
        submitModelId: 'boltz2',
        submitMode: 'predict',
        allowPredictorSelection: true,
        showParallelJobs: true,
        showSequenceBatch: true,
        showMsaControls: true,
        forcedPredictor: null,
    };
};

export const deriveBoltzCpGpuLaunchSettings = ({
    pinnedGpus,
    requestedSizeCp,
    fallbackGpuIds,
    cpTopology = '2d',
}: BoltzCpGpuLaunchInput): { gpuIds: string; sizeCp: number; error?: string } => {
    const resolvedGpuIds = parseBoltzCpGpuIds(
        Array.isArray(pinnedGpus) && pinnedGpus.length > 0 ? pinnedGpus : fallbackGpuIds
    );
    const sizeCp = requestedSizeCp ?? (cpTopology === '1d'
        ? Array.from({ length: 16 }, (_, index) => 16 - index)
            .find(candidate => resolvedGpuIds.length > 0 && resolvedGpuIds.length % candidate === 0) ?? 1
        : getLargestSquareDivisor(resolvedGpuIds.length));
    const invalid = !Number.isInteger(sizeCp) || sizeCp < 1 || sizeCp > 16
        || (resolvedGpuIds.length === 0 && sizeCp > 1)
        || (cpTopology === '1d'
            ? resolvedGpuIds.length > 0 && resolvedGpuIds.length % sizeCp !== 0
            : getLargestSquareDivisor(resolvedGpuIds.length, sizeCp) !== sizeCp);
    return {
        gpuIds: resolvedGpuIds.join(','),
        sizeCp,
        ...(invalid
            ? { error: `Fold-CP size_cp ${requestedSizeCp} requires a nonempty GPU selection divisible by that ${cpTopology === '2d' ? 'square ' : ''}CP size. Select compatible GPUs; CP will not be reduced automatically.` } : {}),
    };
};

export const resolveStructureSubmitTarget = ({
    predictionMode,
    predictorSelection,
}: ResolveStructureSubmitTargetInput): StructureSubmitTarget => {
    const resolvedSelection = resolveStructurePredictorSelection(predictionMode, predictorSelection);
    return {
        modelId: resolvedSelection.canonicalSelection === 'boltz_api'
            ? 'boltz_api'
            : resolvedSelection.canonicalSelection === 'fold_cp'
                ? 'boltz_cp_experimental'
                : resolvedSelection.canonicalSelection === 'protenix'
                    ? 'protenix'
                    : resolvedSelection.canonicalSelection === 'opendde'
                        ? 'opendde'
                        : resolvedSelection.canonicalSelection === 'esmfold2'
                            ? 'esmfold2'
                            : 'boltz2',
        mode: resolvedSelection.canonicalSelection === 'fold_cp'
            ? 'design'
            : resolvedSelection.canonicalSelection === 'esmfold2' ? 'predict' : predictionMode,
    };
};

export const buildBoltzCpSubmitParams = ({
    outputFormat,
    writeFullPae,
    seed,
    gpuIds,
    sizeCp,
    cpTopology,
}: BoltzCpSubmitParamsInput): BoltzCpSubmitParams => {
    const params: BoltzCpSubmitParams = {
        num_parallel_jobs: 1,
        bcp_input_format: 'config_files',
        bcp_output_format: outputFormat,
        bcp_write_full_pae: writeFullPae,
        bcp_size_cp: sizeCp,
        ...(cpTopology !== undefined ? { bcp_cp_topology: cpTopology } : {}),
    };
    if (gpuIds && gpuIds.trim()) {
        params.bcp_gpu_ids = gpuIds.trim();
    }
    const normalizedSeed = String(seed || '').trim();
    if (normalizedSeed) {
        const parsedSeed = Number.parseInt(normalizedSeed, 10);
        params.bcp_seed = Number.isFinite(parsedSeed) ? parsedSeed : normalizedSeed;
    }
    return params;
};

export type StructureFrustratometerSubmitParams =
    | {
        run_frustratometer: true;
        frustratometer_settings: FrustratometerSettings;
    }
    | {
        run_frustratometer: false;
    };

export const buildStructureFrustratometerSubmitParams = (
    enabled: boolean | undefined,
    settings: FrustratometerSettings,
): StructureFrustratometerSubmitParams => (
    enabled !== false
        ? { run_frustratometer: true, frustratometer_settings: buildFrustratometerLaunchParams(true, settings).frustratometer_settings! }
        : { run_frustratometer: false }
);

export const buildStructureMsaSubmitParams = ({
    provider,
    preset,
    neurosnap,
    colabfold,
}: StructureMsaSubmitParamsInput): StructureMsaSubmitParams => {
    const normalizedProvider = resolveMsaSearchBackend(provider);
    const params: StructureMsaSubmitParams = {
        msa_provider: provider,
        ...(normalizedProvider === 'neurosnap_api' || neurosnap ? hydrateNeurosnapMsaSettings(neurosnap ?? {}) : {}),
        ...(colabfold ? hydrateColabfoldMsaSettings(colabfold) : {}),
        ...(normalizedProvider === 'colabfold_api' ? { msa_preset: preset } : {}),
    };

    return params;
};

export const BOLTZ_QUALITY_PRESETS = [
    { id: 'quick' as const, label: 'Quick', samplingSteps: 50 },
    { id: 'balanced' as const, label: 'Balanced', samplingSteps: 100 },
    { id: 'max' as const, label: 'High', samplingSteps: 200 },
];

const PREDICT_MODE_OPTIONS: StructurePredictorOption[] = [
    { id: 'boltz', name: 'Boltz-2', desc: 'Fast, SOTA accuracy', color: 'blue' },
    { id: 'fold_cp', name: 'NVIDIA Fold-CP', desc: 'Multi-GPU Boltz (2D / 1D)', color: 'amber' },
    { id: 'boltz_api', name: 'Boltz API', desc: 'Remote Boltz-2.1 queue', color: 'blue' },
    { id: 'protenix', name: 'Protenix', desc: 'AF3-level, multi-modal', color: 'violet' },
    { id: 'opendde', name: 'OpenDDE v2', desc: '1B all-atom co-folding & constraints', color: 'indigo' },
    { id: 'esmfold2', name: 'ESMFold2', desc: 'Fast local all-atom folding', color: 'blue' },
    { id: 'boltz_protenix', name: 'Boltz + Protenix', desc: 'Run Boltz-2 and Protenix together', color: 'amber' },
];

const COMPLEX_MODE_OPTIONS: StructurePredictorOption[] = [
    { id: 'boltz', name: 'Boltz-2', desc: 'Complexes with target conditioning', color: 'blue' },
    { id: 'fold_cp', name: 'NVIDIA Fold-CP', desc: 'Multi-GPU complex (2D / 1D)', color: 'amber' },
    { id: 'boltz_api', name: 'Boltz API', desc: 'Remote Boltz-2.1 queue', color: 'blue' },
    { id: 'protenix', name: 'Protenix', desc: 'AF3-level multi-modal complex', color: 'violet' },
    { id: 'opendde', name: 'OpenDDE v2', desc: '1B co-folding, distance & TFG constraints', color: 'indigo' },
    { id: 'esmfold2', name: 'ESMFold2', desc: 'All-atom co-folding, optional MSA', color: 'blue' },
    { id: 'boltz_protenix', name: 'Boltz + Protenix', desc: 'Run Boltz-2 and Protenix together', color: 'amber' },
];

export const isLegacyStructurePredictorSelection = (
    value: string | null | undefined,
): value is LegacyStructurePredictorSelection => {
    const normalized = String(value || '').trim().toLowerCase();
    return normalized === 'both' || normalized === 'all';
};

const toPredictorSelection = (value: string | null | undefined): string => {
    const normalized = String(value || '').trim().toLowerCase();
    if (isLegacyStructurePredictorSelection(normalized)) {
        return normalized;
    }
    if (normalized === 'boltz_api' || normalized === 'fold_cp' || normalized === 'protenix' || normalized === 'opendde' || normalized === 'esmfold2' || normalized === 'boltz_protenix') {
        return normalized;
    }
    return normalized === 'boltz2' || !normalized ? 'boltz' : normalized;
};

export const getStructurePredictorOptions = (mode: StructurePredictionMode): StructurePredictorOption[] => (
    mode === 'complex' ? COMPLEX_MODE_OPTIONS : PREDICT_MODE_OPTIONS
);

export const resolveStructurePredictorSelection = (
    mode: StructurePredictionMode,
    selection: StructurePredictorSelection | string | null | undefined,
): ResolvedStructurePredictorSelection => {
    const requestedSelection = toPredictorSelection(selection);

    if (!['boltz', 'boltz_api', 'fold_cp', 'protenix', 'opendde', 'esmfold2', 'boltz_protenix', 'both', 'all'].includes(requestedSelection)) {
        return { requestedSelection, canonicalSelection: 'boltz', families: [], valid: false,
            error: `Unknown saved predictor ${requestedSelection}. Select a supported predictor explicitly.` };
    }
    if (requestedSelection === 'boltz_protenix') {
        return {
            requestedSelection,
            canonicalSelection: 'boltz_protenix',
            families: ['boltz', 'protenix'],
            valid: true,
        };
    }

    // Match the existing complex API interpretation, retaining the literal saved token.
    if (mode === 'complex' && (requestedSelection === 'both' || requestedSelection === 'all')) {
        return { requestedSelection, canonicalSelection: 'boltz_protenix',
            families: ['boltz', 'protenix'], valid: true };
    }
    if (isLegacyStructurePredictorSelection(requestedSelection)) {
        return {
            requestedSelection,
            canonicalSelection: 'boltz',
            families: [],
            valid: false,
            error: `Saved ${requestedSelection} has no established non-complex replay interpretation. Its original token is retained; select a current predictor explicitly.`,
        };
    }

    if (mode === 'complex') {
        if (requestedSelection === 'fold_cp') {
            return {
                requestedSelection,
                canonicalSelection: 'fold_cp',
                families: ['fold_cp'],
                valid: true,
            };
        }
        if (requestedSelection === 'boltz_api') {
            return {
                requestedSelection,
                canonicalSelection: 'boltz_api',
                families: ['boltz'],
                valid: true,
            };
        }

        if (requestedSelection === 'esmfold2') {
            return {
                requestedSelection,
                canonicalSelection: 'esmfold2',
                families: ['esmfold2'],
                valid: true,
            };
        }
        if (requestedSelection === 'protenix') {
            return {
                requestedSelection,
                canonicalSelection: 'protenix',
                families: ['protenix'],
                valid: true,
            };
        }
        if (requestedSelection === 'opendde') {
            return {
                requestedSelection,
                canonicalSelection: 'opendde',
                families: ['opendde'],
                valid: true,
            };
        }
        return {
            requestedSelection,
            canonicalSelection: 'boltz',
            families: ['boltz'],
            valid: true,
        };
    }

    if (requestedSelection === 'fold_cp') {
        return {
            requestedSelection,
            canonicalSelection: 'fold_cp',
            families: ['fold_cp'],
            valid: true,
        };
    }
    if (requestedSelection === 'boltz_api') {
        return {
            requestedSelection,
            canonicalSelection: 'boltz_api',
            families: ['boltz'],
            valid: true,
        };
    }

    if (requestedSelection === 'protenix') {
        return {
            requestedSelection,
            canonicalSelection: 'protenix',
            families: ['protenix'],
            valid: true,
        };
    }

    if (requestedSelection === 'opendde') {
        return {
            requestedSelection,
            canonicalSelection: 'opendde',
            families: ['opendde'],
            valid: true,
        };
    }

    if (requestedSelection === 'esmfold2') {
        return {
            requestedSelection,
            canonicalSelection: 'esmfold2',
            families: ['esmfold2'],
            valid: true,
        };
    }
    return {
        requestedSelection,
        canonicalSelection: 'boltz',
        families: ['boltz'],
        valid: true,
    };
};

export const getPredictorFamiliesForSelection = (
    mode: StructurePredictionMode,
    selection: StructurePredictorSelection | string | null | undefined,
): StructurePredictorFamily[] => {
    const resolved = resolveStructurePredictorSelection(mode, selection);
    return resolved.families;
};

export const getBoltzQualityPresetValues = (presetId: Exclude<BoltzQualityPresetId, 'custom'>): { samplingSteps: number } => {
    const preset = BOLTZ_QUALITY_PRESETS.find((entry) => entry.id === presetId) || BOLTZ_QUALITY_PRESETS[0];
    return { samplingSteps: preset.samplingSteps };
};

export const getBoltzQualitySliderState = ({ samplingSteps }: { samplingSteps: number; recyclingSteps?: number }): BoltzQualitySliderState => {
    const matchedPreset = BOLTZ_QUALITY_PRESETS.find((preset) => preset.samplingSteps === samplingSteps);
    if (matchedPreset) {
        const sliderValue = BOLTZ_QUALITY_PRESETS.findIndex((preset) => preset.id === matchedPreset.id);
        return {
            presetId: matchedPreset.id,
            sliderValue,
            sliderMax: BOLTZ_QUALITY_PRESETS.length - 1,
            label: matchedPreset.label,
            samplingSteps: matchedPreset.samplingSteps,
        };
    }

    return {
        presetId: 'custom',
        sliderValue: BOLTZ_QUALITY_PRESETS.length,
        sliderMax: BOLTZ_QUALITY_PRESETS.length,
        label: 'Custom legacy',
        samplingSteps,
    };
};

export const resolveBoltzSamplingStepsFromSlider = ({
    currentSamplingSteps,
    sliderValue,
}: {
    currentSamplingSteps: number;
    sliderValue: number;
}): number => {
    const currentState = getBoltzQualitySliderState({ samplingSteps: currentSamplingSteps });
    if (currentState.presetId === 'custom' && sliderValue === currentState.sliderValue) {
        return currentSamplingSteps;
    }
    const clampedSliderValue = Math.max(0, Math.min(BOLTZ_QUALITY_PRESETS.length - 1, sliderValue));
    return BOLTZ_QUALITY_PRESETS[clampedSliderValue]?.samplingSteps ?? BOLTZ_QUALITY_PRESETS[BOLTZ_QUALITY_PRESETS.length - 1].samplingSteps;
};

const detectTargetStructureFormatSignal = (value: string | null | undefined): 'pdb' | 'cif' | null => {
    const normalized = String(value || '').trim().toLowerCase();
    if (!normalized) return null;

    if (normalized === 'cif' || normalized === 'mmcif') return 'cif';
    if (normalized === 'pdb') return 'pdb';

    if (
        normalized.startsWith('chemical/x-mmcif')
        || normalized.startsWith('chemical/x-cif')
        || normalized.includes('mmcif')
    ) {
        return 'cif';
    }
    if (normalized.startsWith('chemical/x-pdb')) {
        return 'pdb';
    }

    const queryMatch = normalized.match(/(?:^|[?&])format=([^&#]+)/);
    if (queryMatch) {
        const queryFormat = queryMatch[1].trim().toLowerCase();
        if (queryFormat === 'cif' || queryFormat === 'mmcif') return 'cif';
        if (queryFormat === 'pdb') return 'pdb';
    }

    const pathOnly = normalized.split(/[?#]/, 1)[0];
    if (pathOnly.endsWith('.cif') || pathOnly.endsWith('.mmcif')) {
        return 'cif';
    }
    if (pathOnly.endsWith('.pdb') || pathOnly.endsWith('.ent')) {
        return 'pdb';
    }

    return null;
};

export const inferTargetStructureFormat = (value: string | null | undefined): 'pdb' | 'cif' => (
    detectTargetStructureFormatSignal(value) ?? 'pdb'
);

export const resolveTargetPreviewSource = ({
    previewUrl,
    stagedPath,
    detectedFormat,
    contentType,
    targetSource,
}: TargetPreviewSourceInput): { structureUrl: string | null; format: 'pdb' | 'cif' } => {
    const structureUrl =
        previewUrl
        || targetSource?.url
        || targetSource?.document?.download_url
        || stagedPath
        || targetSource?.path
        || null;
    const formatCandidates = [
        detectedFormat,
        targetSource?.document?.format,
        targetSource?.format,
        contentType,
        targetSource?.contentType,
        targetSource?.document?.logical_path,
        stagedPath,
        targetSource?.name,
        targetSource?.url,
        targetSource?.document?.download_url,
        targetSource?.path,
        previewUrl,
    ];
    for (const candidate of formatCandidates) {
        const detected = detectTargetStructureFormatSignal(candidate);
        if (detected) {
            return { structureUrl, format: detected };
        }
    }
    return {
        structureUrl,
        format: 'pdb',
    };
};

export const buildTargetPreviewSelections = (
    chainIds: Array<string | null | undefined>,
): TargetPreviewSelection[] => {
    const seen = new Set<string>();
    const normalizedChainIds = chainIds
        .map((value) => String(value || '').trim())
        .filter((value) => {
            if (!value || seen.has(value)) {
                return false;
            }
            seen.add(value);
            return true;
        });

    return normalizedChainIds.map((chainId, index) => ({
        chain_id: chainId,
        color: TARGET_PREVIEW_HIGHLIGHT,
        focus: index === 0,
    }));
};

export const buildTargetPreviewSelection = (primaryChainId: string | null | undefined): TargetPreviewSelection[] => (
    buildTargetPreviewSelections([primaryChainId])
);
