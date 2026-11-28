import {
    cloneDefaultFrustratometerSettings,
    hydrateFrustratometerSettings,
    type FrustratometerSettings,
} from '../../lib/frustratometerApi';

const SUPPORTED_WORKFLOW_BY_MODEL_MODE: Record<string, string> = {
    'boltz2:predict': 'structure_prediction',
    'boltz2:complex': 'complex_prediction',
    'boltz_cp_experimental:predict': 'boltz_cp_experimental',
    'boltz_cp_experimental:complex': 'boltz_cp_experimental',
    'protenix:predict': 'structure_prediction',
    'protenix:complex': 'complex_prediction',
    'esmfold2:predict': 'structure_prediction',
    'fold_cp:predict': 'structure_prediction',
    'rfdiffusion:design': 'protein_design',
    'proteinmpnn:design': 'protein_design',
    'fampnn:design': 'protein_design',
    'fampnn:binder_design': 'protein_design',
    'caliby:design': 'protein_design',
    'ligandmpnn:design': 'protein_design',
    'antibody_denovo:design': 'antibody_denovo',
    'template_antibody_denovo:design': 'antibody_denovo',
    'boltzgen:design': 'antibody_denovo',
    'ppiflow:design': 'antibody_denovo',
    'mutagenesis:scan': 'mutagenesis',
    'mutagenesis:library': 'mutagenesis',
    'conformational_mapping:map': 'conformational_mapping',
};

export function resolveFrustratometerWorkflowId(
    modelId: string | null | undefined,
    modeId: string | null | undefined,
): string | null {
    const m = (modelId ?? '').trim().toLowerCase();
    const mode = (modeId ?? '').trim().toLowerCase();
    if (!m || m === 'pytorch_frustratometer') return null;
    if (m === 'structure_prediction') return mode === 'complex' ? 'complex_prediction' : 'structure_prediction';
    if (m === 'boltz_cp_experimental') return 'boltz_cp_experimental';
    if (m === 'antibody_denovo' || m === 'template_antibody_denovo') return 'antibody_denovo';
    if (m === 'mutagenesis') return 'mutagenesis';
    if (m === 'conformational_mapping') return 'conformational_mapping';
    return SUPPORTED_WORKFLOW_BY_MODEL_MODE[`${m}:${mode}`] ?? null;
}

export function buildFrustratometerLaunchParams(
    enabled: boolean,
    settings?: Partial<FrustratometerSettings> | null,
): { run_frustratometer: boolean; frustratometer_settings?: FrustratometerSettings } {
    if (!enabled) {
        return { run_frustratometer: false };
    }
    return {
        run_frustratometer: true,
        frustratometer_settings: settings
            ? hydrateFrustratometerSettings(settings)
            : cloneDefaultFrustratometerSettings(),
    };
}

export function mergeFrustratometerLaunchParams<T extends Record<string, unknown>>(
    base: T,
    enabled: boolean,
    settings?: Partial<FrustratometerSettings> | null,
): T & { run_frustratometer: boolean; frustratometer_settings?: FrustratometerSettings } {
    const next = { ...base } as Record<string, unknown>;
    delete next.run_frustrampnn;
    delete next.frustrampnn_settings;
    delete next.frustrampnn_requiredness;
    delete next.frustratometer_settings;
    return {
        ...(next as T),
        ...buildFrustratometerLaunchParams(enabled, settings),
    };
}
