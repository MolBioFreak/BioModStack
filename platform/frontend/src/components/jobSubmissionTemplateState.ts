import type {
    CmBioEmu2Contact,
    CmBioEmu2MatmulPrecision,
    CmBioEmu2Mode,
    CmBioEmu2PhysicalityMode,
    CmBioEmu2Precision,
    CmBioEmu2PropagationMode,
    CmBioEmu2PropagationSettings,
    CmBioEmu2SamplerPreset,
    CmBioEmu2SamplingKind,
    CmBioEmu2Settings,
} from './conformationalMapping/conformationalMappingApi';

export const DEDICATED_LAUNCHER_TEMPLATE_IDS = [
    'binder_design',
    'structure_prediction',
    'protein_modification_experimental',

    'molecular_dynamics',
    'conformational_mapping',
] as const;

export type DedicatedLauncherTemplateId = typeof DEDICATED_LAUNCHER_TEMPLATE_IDS[number];

export const BIOEMU2_CM_DEFAULT_ORDERED_SEEDS = [42] as const;
export const BIOEMU2_CM_DEFAULT_SAMPLES_PER_SEED = 16;
export const BIOEMU2_CM_DEFAULT_LAG_TIME_NS = 10;
export const BIOEMU2_CM_DEFAULT_ROLLOUT_STEPS = 12;
export const BIOEMU2_CONTACT_MIN_MAX_DISTANCE = 4.0;
export const BIOEMU2_CONTACT_MAX_MAX_DISTANCE = 20.0;
export const BIOEMU2_CM_DEFAULT_SETTINGS: CmBioEmu2Settings = {
    mode: 'equilibrium',
    sampler_preset: 'default',
    num_steps: 200,
    batch_size: 4,
    precision: 'bf16-mixed',
    matmul_precision: 'high',
    physicality_filter_mode: 'high_quality',
    contacts: [],
    compute_pairwise_rmsd: true,
};

const BIOEMU2_MODES: readonly CmBioEmu2Mode[] = ['equilibrium', 'structure'];
const BIOEMU2_SAMPLING_KINDS: readonly CmBioEmu2SamplingKind[] = ['equilibrium', 'propagation'];
const BIOEMU2_PROPAGATION_MODES: readonly CmBioEmu2PropagationMode[] = ['endpoints', 'rollout'];
const BIOEMU2_SAMPLER_PRESETS: readonly CmBioEmu2SamplerPreset[] = ['default', 'physicality'];
const BIOEMU2_PRECISIONS: readonly CmBioEmu2Precision[] = ['bf16-mixed', '32-true'];
const BIOEMU2_MATMUL_PRECISIONS: readonly CmBioEmu2MatmulPrecision[] = ['high', 'highest', 'medium'];
const BIOEMU2_PHYSICALITY_MODES: readonly CmBioEmu2PhysicalityMode[] = [
    'high_quality',
    'high_quality_per_residue',
    'no_violations',
    'no_filter',
];

export interface NormalizeBioEmu2DraftOptions {
    preserveInvalidContacts?: boolean;
}

const normalizeContactRow = (entry: unknown, preserveInvalid: boolean): CmBioEmu2Contact | Record<string, unknown> | null => {
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return null;
    const item = entry as Record<string, unknown>;
    const chain_a = typeof item.chain_a === 'string' ? item.chain_a.trim() : '';
    const chain_b = typeof item.chain_b === 'string' ? item.chain_b.trim() : '';
    const residue_a = typeof item.residue_a === 'number' && Number.isInteger(item.residue_a) && item.residue_a >= 1
        ? item.residue_a
        : null;
    const residue_b = typeof item.residue_b === 'number' && Number.isInteger(item.residue_b) && item.residue_b >= 1
        ? item.residue_b
        : null;
    const maxRaw = item.max_distance_angstrom;
    const maxValid = typeof maxRaw === 'number'
        && Number.isFinite(maxRaw)
        && maxRaw >= BIOEMU2_CONTACT_MIN_MAX_DISTANCE
        && maxRaw <= BIOEMU2_CONTACT_MAX_MAX_DISTANCE;
    const minRaw = item.min_distance_angstrom;
    const minMissingOrZero = minRaw === undefined || minRaw === null || minRaw === '' || minRaw === 0 || minRaw === '0';
    if (chain_a && chain_b && residue_a !== null && residue_b !== null && maxValid && minMissingOrZero) {
        return {
            chain_a,
            residue_a,
            chain_b,
            residue_b,
            max_distance_angstrom: maxRaw as number,
        };
    }
    if (!preserveInvalid) {
        return null;
    }
    const preserved: Record<string, unknown> = {
        chain_a: item.chain_a == null ? '' : item.chain_a,
        residue_a: item.residue_a == null ? '' : item.residue_a,
        chain_b: item.chain_b == null ? '' : item.chain_b,
        residue_b: item.residue_b == null ? '' : item.residue_b,
        max_distance_angstrom: item.max_distance_angstrom == null ? '' : item.max_distance_angstrom,
    };
    if (!minMissingOrZero) {
        preserved.min_distance_angstrom = minRaw;
    }
    return preserved;
};

export const normalizeBioEmu2TemplateDraft = (raw: unknown, options?: NormalizeBioEmu2DraftOptions): CmBioEmu2Settings => {
    const source = raw && typeof raw === 'object' && !Array.isArray(raw)
        ? raw as Record<string, unknown>
        : {};
    const mode = BIOEMU2_MODES.includes(source.mode as CmBioEmu2Mode)
        ? source.mode as CmBioEmu2Mode
        : BIOEMU2_CM_DEFAULT_SETTINGS.mode;
    const sampler_preset = BIOEMU2_SAMPLER_PRESETS.includes(source.sampler_preset as CmBioEmu2SamplerPreset)
        ? source.sampler_preset as CmBioEmu2SamplerPreset
        : BIOEMU2_CM_DEFAULT_SETTINGS.sampler_preset;
    const num_steps = typeof source.num_steps === 'number' && Number.isInteger(source.num_steps) && source.num_steps >= 1 && source.num_steps <= 2000
        ? source.num_steps
        : BIOEMU2_CM_DEFAULT_SETTINGS.num_steps;
    const batch_size = typeof source.batch_size === 'number' && Number.isInteger(source.batch_size) && source.batch_size >= 1 && source.batch_size <= 128
        ? source.batch_size
        : BIOEMU2_CM_DEFAULT_SETTINGS.batch_size;
    const precision = BIOEMU2_PRECISIONS.includes(source.precision as CmBioEmu2Precision)
        ? source.precision as CmBioEmu2Precision
        : BIOEMU2_CM_DEFAULT_SETTINGS.precision;
    const matmul_precision = BIOEMU2_MATMUL_PRECISIONS.includes(source.matmul_precision as CmBioEmu2MatmulPrecision)
        ? source.matmul_precision as CmBioEmu2MatmulPrecision
        : BIOEMU2_CM_DEFAULT_SETTINGS.matmul_precision;
    const physicality_filter_mode = BIOEMU2_PHYSICALITY_MODES.includes(source.physicality_filter_mode as CmBioEmu2PhysicalityMode)
        ? source.physicality_filter_mode as CmBioEmu2PhysicalityMode
        : BIOEMU2_CM_DEFAULT_SETTINGS.physicality_filter_mode;
    const compute_pairwise_rmsd = typeof source.compute_pairwise_rmsd === 'boolean'
        ? source.compute_pairwise_rmsd
        : BIOEMU2_CM_DEFAULT_SETTINGS.compute_pairwise_rmsd;
    const preserveInvalid = Boolean(options?.preserveInvalidContacts);
    const contacts: CmBioEmu2Contact[] = Array.isArray(source.contacts)
        ? source.contacts.flatMap((entry) => {
            const row = normalizeContactRow(entry, preserveInvalid);
            return row ? [row as CmBioEmu2Contact] : [];
        })
        : [];
    const samplingKind = BIOEMU2_SAMPLING_KINDS.includes(source.sampling_kind as CmBioEmu2SamplingKind)
        ? source.sampling_kind as CmBioEmu2SamplingKind
        : 'equilibrium';
    const base: CmBioEmu2Settings = {
        mode: samplingKind === 'propagation' ? 'equilibrium' : mode,
        sampler_preset,
        num_steps,
        batch_size,
        precision,
        matmul_precision,
        physicality_filter_mode,
        contacts,
        compute_pairwise_rmsd,
    };
    if (samplingKind !== 'propagation') {
        return base;
    }
    const rawProp = source.propagation && typeof source.propagation === 'object' && !Array.isArray(source.propagation)
        ? source.propagation as Record<string, unknown>
        : {};
    const propagation_mode: CmBioEmu2PropagationMode = BIOEMU2_PROPAGATION_MODES.includes(rawProp.propagation_mode as CmBioEmu2PropagationMode)
        ? rawProp.propagation_mode as CmBioEmu2PropagationMode
        : 'endpoints';
    const lag_time_ns = typeof rawProp.lag_time_ns === 'number'
        && Number.isFinite(rawProp.lag_time_ns)
        && rawProp.lag_time_ns > 0
        && rawProp.lag_time_ns <= 1_000_000
        ? rawProp.lag_time_ns
        : BIOEMU2_CM_DEFAULT_LAG_TIME_NS;
    const rollout_steps = propagation_mode === 'endpoints'
        ? 1
        : (typeof rawProp.rollout_steps === 'number'
            && Number.isInteger(rawProp.rollout_steps)
            && rawProp.rollout_steps >= 1
            && rawProp.rollout_steps <= 2000
            ? rawProp.rollout_steps
            : BIOEMU2_CM_DEFAULT_ROLLOUT_STEPS);
    const propagation: CmBioEmu2PropagationSettings = {
        propagation_mode,
        lag_time_ns,
        rollout_steps,
    };
    return {
        ...base,
        sampling_kind: 'propagation',
        propagation,
    };
};

export const serializeConformationalMappingTemplateDraft = (
    backend: string,
    payload: Record<string, unknown>,
): Record<string, unknown> => {
    const copy = { ...payload };
    if (Object.prototype.hasOwnProperty.call(copy, 'execution_target_id')) {
        const rawTarget = copy.execution_target_id;
        copy.execution_target_id = typeof rawTarget === 'string' && rawTarget.trim()
            ? rawTarget.trim()
            : null;
    }
    if (Object.prototype.hasOwnProperty.call(copy, 'execution_policy')) {
        const rawPolicy = copy.execution_policy && typeof copy.execution_policy === 'object' && !Array.isArray(copy.execution_policy)
            ? copy.execution_policy as Record<string, unknown>
            : {};
        copy.execution_policy = {
            remote_result_policy: rawPolicy.remote_result_policy === 'automatic' ? 'automatic' : 'manual',
        };
    }
    if (backend === 'bioemu2_ensemble') {
        const normalizedBioemu2 = normalizeBioEmu2TemplateDraft(copy.bioemu2, { preserveInvalidContacts: true });
        copy.bioemu2 = normalizedBioemu2;
        if (normalizedBioemu2.sampling_kind === 'propagation') {
            const rawX0 = Array.isArray(copy.registered_x0_artifact_ids)
                ? copy.registered_x0_artifact_ids.filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
                : [];
            copy.registered_x0_artifact_ids = Array.from(new Set(rawX0)).slice(0, 64);
        } else {
            delete copy.registered_x0_artifact_ids;
        }
    } else {
        delete copy.bioemu2;
        delete copy.registered_x0_artifact_ids;
    }
    return copy;
};

export const canonicalLauncherTemplateId = (templateId: string | null | undefined): string | null => {
    if (!templateId) return null;
    if (templateId === 'antibody_denovo') return 'binder_design';
    return templateId;
};

type DedicatedTemplateInitialValues = Record<string, unknown>;

const DEDICATED_TEMPLATE_INITIAL_VALUES: Partial<Record<DedicatedLauncherTemplateId, DedicatedTemplateInitialValues>> = {
    conformational_mapping: {
        name: 'Conformational mapping',
        backend: 'protenix_v2_ensemble',
        ordered_seeds: [101, 202, 303, 404, 505],
        samples_per_seed: 5,
        feature_policy: {
            mode: 'regenerate_mutated_protein_v1',
            protein_msa_enabled: true,
            templates_enabled: false,
            rna_msa_enabled: false,
        },
        runtime_policy: { use_default_params: true },
        confornets: {
            task: 'diversity',
            runs: 2, saved_steps: [5, 10, 15, 20], confornet_count: 2, samples: 5, output_count: 5, max_steps: 20,
            num_recycles: 0, num_diffusion_steps: 200, learning_rate: 0.001, gradient_clip: 10,
            skip_msa: false, compute_confidence: true, save_full_confidence: false, compute_evaluation: true,
        },
        bioemu2: {
            ...BIOEMU2_CM_DEFAULT_SETTINGS,
            contacts: [],
        },
    },
};

export const isDedicatedLauncherTemplate = (templateId: string | null | undefined): templateId is DedicatedLauncherTemplateId => (
    typeof templateId === 'string'
    && DEDICATED_LAUNCHER_TEMPLATE_IDS.includes(templateId as DedicatedLauncherTemplateId)
);

export const getDedicatedTemplateInitialValues = (templateId: string | null | undefined): DedicatedTemplateInitialValues | undefined => {
    if (!isDedicatedLauncherTemplate(templateId)) {
        return undefined;
    }

    const initialValues = DEDICATED_TEMPLATE_INITIAL_VALUES[templateId];
    if (!initialValues) {
        return undefined;
    }
    const copy: DedicatedTemplateInitialValues = { ...initialValues };
    if (Array.isArray(initialValues.ordered_seeds)) {
        copy.ordered_seeds = [...initialValues.ordered_seeds];
    }
    if (initialValues.bioemu2 && typeof initialValues.bioemu2 === 'object' && !Array.isArray(initialValues.bioemu2)) {
        copy.bioemu2 = normalizeBioEmu2TemplateDraft(initialValues.bioemu2);
    }
    return copy;
};
