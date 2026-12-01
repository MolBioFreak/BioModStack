export const DEDICATED_LAUNCHER_TEMPLATE_IDS = [
    'binder_design',
    'structure_prediction',
    'protein_modification_experimental',

    'molecular_dynamics',
    'conformational_mapping',
] as const;

export type DedicatedLauncherTemplateId = typeof DEDICATED_LAUNCHER_TEMPLATE_IDS[number];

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
    return initialValues ? { ...initialValues } : undefined;
};
