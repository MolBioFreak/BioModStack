import type React from 'react';
import type { RfScreeningScope } from '../../lib/api';
import type { Chain } from '../../utils/pdbUtils';
import type { SelectedTarget } from '../../components/TargetAntigenSelector';
import type { SelectedFramework } from '../../components/FrameworkBrowser';
import type { CDRDefinition } from '../../components/CDRRangeSelector';
import type {
    QualitySettings,
    PPIFlowRegionMode,
    PPIFlowObjectiveMode,
} from '../../components/QualitySettingsPanel';
import { PRESETS, normalizePpiFlowTuningProfile } from '../../components/qualitySettingsLogic';
import {
    OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM,
    type OpenDDEDistanceConstraint,
    type OpenDDELayerNormType,
    type OpenDDETfgConstraint,
} from '../opendde/chemistryModel/types';
import { hydrateInitialStageSelection } from '../../components/deNovoGeneratorSelection';
import {
    activeInvocationPlan,
    invocationNames,
    type InitialInvocationDraft,
} from '../../lib/binderInvocationPlan';
import type { SelectedRoundStage } from '../../lib/binderSelectedRound';
import type { LoopLengthRange } from './types';

export const normalizeRfScreeningScope = (value: unknown): RfScreeningScope =>
    value === 'whole_antibody' ? 'whole_antibody' : 'cdr_loops';

export const DEFAULT_RFA_LOOP_LENGTH_RANGES: Record<string, LoopLengthRange> = {
    H1: { min: 7, max: 10 },
    H2: { min: 6, max: 8 },
    H3: { min: 5, max: 15 },
    L1: { min: 8, max: 13 },
    L2: { min: 7, max: 7 },
    L3: { min: 9, max: 11 },
};

export const DEFAULT_BOLTZGEN_VHH_FRAMEWORK =
    'QVQLVESGGGLVQPGGSLRLSCAASGGSEYSYSTFSLGWFRQAPGQGLEAVAAIASMGGLTYYADSVKGRFTISRDNSKNTLYLQMNSLRAEDTAVYYCAAVRGYFMRLPSSHNFRYWGQGTLVTVS';

export const DEFAULT_BOLTZGEN_ENSEMBLE = ['3DWT', '5U64', '7EOW', '8Z8M'];

export const LEGACY_PPIFLOW_TUNING_KEYS: Array<keyof QualitySettings> = [
    'ppiflow_start_t',
    'ppiflow_samples_per_target',
    'ppiflow_retry_limit',
    'ppiflow_require_anchors',
    'ppiflow_objective_mode',
    'ppiflow_objective_threshold',
    'maturation_anchor_threshold',
    'maturation_anchor_distance_cutoff',
];

export const REFINEMENT_RF_OVERRIDE_KEYS = [
    'enable_rfantibody_filter',
    'rfantibody_screen_reference_scope',
    'rfantibody_min_epitope_contacts',
    'rfantibody_max_epitope_distance',
    'rfantibody_min_target_contacts',
    'rfantibody_max_target_distance',
    'rfantibody_max_epitope_centroid_distance',
    'rfantibody_contact_distance_threshold',
    'rfantibody_target_contact_distance_threshold',
] as const;

export const cloneDefaultLoopRanges = (): Record<string, LoopLengthRange> =>
    Object.fromEntries(
        Object.entries(DEFAULT_RFA_LOOP_LENGTH_RANGES).map(([loopId, range]) => [
            loopId,
            { ...range },
        ])
    );

export const parseLoopLengthRanges = (raw: unknown): Record<string, LoopLengthRange> => {
    const parsed = cloneDefaultLoopRanges();

    if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
        Object.entries(raw as Record<string, UntypedApiValue>).forEach(([loopId, value]) => {
            if (!parsed[loopId] || !value || typeof value !== 'object') return;
            const min = Number((value as UntypedApiValue).min);
            const max = Number((value as UntypedApiValue).max);
            if (Number.isFinite(min) && Number.isFinite(max) && min >= 1 && max >= min) {
                parsed[loopId] = { min, max };
            }
        });
        return parsed;
    }

    if (typeof raw === 'string') {
        const body = raw.trim().replace(/^\[/, '').replace(/\]$/, '');
        body.split(',').map((token) => token.trim()).filter(Boolean).forEach((token) => {
            const match = token.match(/^([HL][123]):(\d+)(?:-(\d+))?$/i);
            if (!match) return;
            const loopId = match[1].toUpperCase();
            const min = Number(match[2]);
            const max = Number(match[3] || match[2]);
            if (parsed[loopId] && Number.isFinite(min) && Number.isFinite(max) && min >= 1 && max >= min) {
                parsed[loopId] = { min, max };
            }
        });
    }

    return parsed;
};

export const normalizeLoopScopeInput = (raw: string | null | undefined): string | undefined => {
    if (!raw) return undefined;
    const loops = raw
        .split('[').join('').split(']').join('')
        .split(/[\s,;|]+/)
        .map((value) => value.trim().toUpperCase())
        .filter(Boolean);
    return loops.length > 0 ? Array.from(new Set(loops)).join(',') : undefined;
};

export const normalizePpiFlowRegionMode = (raw: unknown): PPIFlowRegionMode => {
    const normalized = String(raw || '').trim().toLowerCase();
    if (normalized === 'all_cdrs') return 'all_cdrs';
    if (normalized === 'framework_only' || normalized === 'framework') return 'framework_only';
    if (normalized === 'all_antibody' || normalized === 'whole_antibody' || normalized === 'full_antibody') return 'all_antibody';
    return 'selected_cdrs';
};

export const normalizePpiFlowObjectiveMode = (raw: unknown): PPIFlowObjectiveMode => {
    const normalized = String(raw || '').trim().toLowerCase();
    if (normalized === 'selected_interface') return 'selected_interface';
    if (normalized === 'loop_target') return 'loop_target';
    if (normalized === 'loop_epitope') return 'loop_epitope';
    return 'balanced';
};

export const buildManualCdrPositionsByLoop = (definitions: CDRDefinition[]): Record<string, number[]> | undefined => {
    const byLoop: Record<string, number[]> = {};
    definitions.forEach((definition) => {
        const loopId = String(definition.id || '').trim().toUpperCase();
        if (!loopId) return;
        const residues = Array.from(definition.residues || [])
            .map((token) => {
                const match = String(token).trim().toUpperCase();
                const parsed = match.slice(1);
                return /^\d+$/.test(parsed) ? Number(parsed) : null;
            })
            .filter((value): value is number => Number.isFinite(value));
        if (!residues.length) return;
        byLoop[loopId] = Array.from(new Set(residues)).sort((a, b) => a - b);
    });
    return Object.keys(byLoop).length > 0 ? byLoop : undefined;
};

export const normalizeProtenixModel = (model?: string): string => {
    void model;
    return 'protenix-v2';
};

export const normalizeProtenixMsaBackend = (raw: unknown): QualitySettings['protenix_msa_backend'] => {
    if (raw === 'colabfold_api' || raw === 'neurosnap_api') return raw;
    return 'auto';
};

const DEPRECATED_LOCAL_MSA_AND_TEMPLATE_KEYS = [
    'protenix_use_template',
    'msa_use_gpu',
    'msa_local_db',
    'msa_cache_dir',
    'msa_threads',
    'msa_gpu_mode',
    'msa_gpu_threshold',
    'msa_preferred_gpus',
    'msa_excluded_gpus',
    'msa_gpu_server_mode',
    'msa_gpu_server_wait_timeout',
    'msa_gpu_server_db_load_mode',
    'msa_gpu_server_startup_wait',
] as const;

export const normalizeOpenDDELayerNormType = (raw: unknown): OpenDDELayerNormType =>
    raw === 'fast_layernorm' ? 'fast_layernorm' : 'torch';

export const normalizeOpenDDETfgRigid = (raw: unknown): string[] => {
    if (!Array.isArray(raw)) return [];
    return raw.map((token) => String(token || '').trim()).filter(Boolean);
};

export const sanitizeOpenDDEDistanceConstraint = (raw: unknown): OpenDDEDistanceConstraint | undefined => {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
    const obj = raw as OpenDDEDistanceConstraint;
    const site = Array.isArray(obj.site) && obj.site.length > 0 ? structuredClone(obj.site) : undefined;
    const pair = Array.isArray(obj.pair) && obj.pair.length > 0 ? structuredClone(obj.pair) : undefined;
    if (!site && !pair) return undefined;
    return {
        ...(site ? { site } : {}),
        ...(pair ? { pair } : {}),
    };
};

export const sanitizeOpenDDETfgConstraint = (raw: unknown): OpenDDETfgConstraint | undefined => {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
    const obj = raw as OpenDDETfgConstraint;
    const movable_chains = Array.isArray(obj.movable_chains) && obj.movable_chains.length > 0
        ? structuredClone(obj.movable_chains)
        : undefined;
    const contact = Array.isArray(obj.contact) && obj.contact.length > 0
        ? structuredClone(obj.contact)
        : undefined;
    const epitope = obj.epitope && typeof obj.epitope === 'object' && Array.isArray(obj.epitope.residues) && obj.epitope.residues.length > 0
        ? {
            ...structuredClone(obj.epitope),
            residues: structuredClone(obj.epitope.residues).map((row) => {
                const rec = row as Record<string, unknown>;
                if ('copy_index' in rec) {
                    const ci = rec.copy_index;
                    delete rec.copy_index;
                    if (rec.copy === undefined && ci !== undefined) rec.copy = ci;
                }
                return row;
            }),
        }
        : undefined;
    if (!movable_chains && !contact && !epitope) return undefined;
    return {
        ...(movable_chains ? { movable_chains } : {}),
        ...(contact ? { contact } : {}),
        ...(epitope ? { epitope } : {}),
    };
};

export const mergeQualitySettingsFromParams = (params?: Record<string, UntypedApiValue>): QualitySettings => {
    const legacyPresetKey = typeof params?.quality_preset === 'string' && params.quality_preset in PRESETS
        ? (params.quality_preset as keyof typeof PRESETS)
        : 'balanced';
    const merged = {
        ...PRESETS[legacyPresetKey],
        ...(params?.quality_settings || params?.qualitySettings || {}),
    } as QualitySettings;

    if (!params) {
        return merged;
    }

    (Object.keys(PRESETS.balanced) as Array<keyof QualitySettings>).forEach((key) => {
        if (params[key] !== undefined) {
            if (
                (key === 'fampnn_checkpoint' || key === 'ppiflow_checkpoint') &&
                typeof params[key] === 'string' &&
                !params[key].trim()
            ) {
                return;
            }
            (merged as UntypedApiValue)[key] = key === 'protenix_model_weights'
                ? normalizeProtenixModel(params[key])
                : params[key];
        }
    });

    // Model-owned Caliby settings can grow independently of legacy quality presets.
    for (const [key, value] of Object.entries(params)) {
        if (key.startsWith('caliby_') && value !== undefined) merged[key as `caliby_${string}`] = value;
    }

    merged.ppiflow_objective_mode = normalizePpiFlowObjectiveMode(merged.ppiflow_objective_mode);
    if (!Number.isFinite(Number(merged.ppiflow_objective_threshold))) {
        merged.ppiflow_objective_threshold = 0;
    } else {
        merged.ppiflow_objective_threshold = Number(merged.ppiflow_objective_threshold);
    }
    const rawPpiFlowTuningProfile =
        params?.quality_settings?.ppiflow_tuning_profile
        ?? params?.qualitySettings?.ppiflow_tuning_profile
        ?? params?.ppiflow_tuning_profile;
    const hasLegacyExplicitPpiFlowControls = LEGACY_PPIFLOW_TUNING_KEYS.some((key) =>
        params?.[key] !== undefined
        || params?.quality_settings?.[key] !== undefined
        || params?.qualitySettings?.[key] !== undefined,
    );
    merged.ppiflow_tuning_profile = normalizePpiFlowTuningProfile(rawPpiFlowTuningProfile);
    if (rawPpiFlowTuningProfile === undefined && hasLegacyExplicitPpiFlowControls) {
        merged.ppiflow_tuning_profile = 'manual';
    }
    if (merged.ppiflow_tuning_profile === 'stage_optimized' && merged.ppiflow_stage_mode === 'both') {
        merged.ppiflow_tuning_profile = 'manual';
    }

    merged.protenix_msa_backend = normalizeProtenixMsaBackend(
        params.protenix_msa_backend ?? merged.protenix_msa_backend,
    );
    for (const deprecatedKey of DEPRECATED_LOCAL_MSA_AND_TEMPLATE_KEYS) {
        delete (merged as unknown as Record<string, unknown>)[deprecatedKey];
    }
    merged.opendde_layernorm_type = normalizeOpenDDELayerNormType(
        params.opendde_layernorm_type ?? merged.opendde_layernorm_type,
    );
    merged.opendde_enable_epitope_constraint = Boolean(
        params.opendde_enable_epitope_constraint ?? merged.opendde_enable_epitope_constraint,
    );
    const rawEpitopeMaxDist = Number(
        params.opendde_epitope_max_distance ?? merged.opendde_epitope_max_distance,
    );
    merged.opendde_epitope_max_distance = Number.isFinite(rawEpitopeMaxDist) && rawEpitopeMaxDist >= 1
        ? Math.min(OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM, rawEpitopeMaxDist)
        : 8.0;
    merged.opendde_tfg_rigid = normalizeOpenDDETfgRigid(
        params.opendde_tfg_rigid ?? merged.opendde_tfg_rigid,
    );
    merged.opendde_distance_constraint = sanitizeOpenDDEDistanceConstraint(
        params.opendde_distance_constraint
        ?? params.distance_constraint
        ?? params.quality_settings?.opendde_distance_constraint
        ?? params.qualitySettings?.opendde_distance_constraint
        ?? merged.opendde_distance_constraint,
    );
    merged.opendde_tfg_constraint = sanitizeOpenDDETfgConstraint(
        params.opendde_tfg_constraint
        ?? params.constraint
        ?? params.quality_settings?.opendde_tfg_constraint
        ?? params.qualitySettings?.opendde_tfg_constraint
        ?? merged.opendde_tfg_constraint,
    );

    return merged;
};

export const themedPanelStyle: React.CSSProperties = {
    backgroundColor: 'var(--bg-secondary)',
    borderColor: 'var(--border-primary)',
    color: 'var(--text-primary)',
};

export const themedInsetStyle: React.CSSProperties = {
    backgroundColor: 'color-mix(in srgb, var(--bg-tertiary) 58%, transparent)',
    borderColor: 'var(--border-primary)',
    color: 'var(--text-primary)',
};

export const themedMutedInsetStyle: React.CSSProperties = {
    backgroundColor: 'color-mix(in srgb, var(--bg-tertiary) 42%, transparent)',
    borderColor: 'var(--border-primary)',
    color: 'var(--text-secondary)',
};

export const themedSelectedStyle = (accent: string): React.CSSProperties => ({
    backgroundColor: `color-mix(in srgb, ${accent} 14%, transparent)`,
    borderColor: `color-mix(in srgb, ${accent} 72%, var(--border-primary))`,
    color: 'var(--text-primary)',
});

export const themedTagStyle = (accent: string): React.CSSProperties => ({
    backgroundColor: `color-mix(in srgb, ${accent} 12%, transparent)`,
    borderColor: `color-mix(in srgb, ${accent} 56%, var(--border-primary))`,
    color: 'var(--text-primary)',
});

export const residueKeyForChain = (chain: Chain, residue: Chain['residues'][number]): string =>
    `${chain.id}${residue.resNum}${residue.iCode || ''}`;

export const residueKeyMatchesChain = (
    residueKey: string,
    selectedChain: string,
    chains?: Chain[],
): boolean => {
    const trimmedKey = residueKey.trim();
    const trimmedChain = selectedChain.trim();
    if (!trimmedKey || !trimmedChain) return false;
    if (chains && chains.length > 0) {
        const matchedChain = chains.find((chain) => chain.id === trimmedChain);
        if (matchedChain) {
            if (matchedChain.residues.some((residue) => residueKeyForChain(matchedChain, residue) === trimmedKey)) {
                return true;
            }
            if (trimmedKey.includes(':')) {
                return trimmedKey.split(':')[0]?.trim() === trimmedChain;
            }
            return false;
        }
    }
    if (trimmedKey.includes(':')) {
        return trimmedKey.split(':')[0]?.trim() === trimmedChain;
    }
    const match = trimmedKey.match(/^([A-Za-z_][A-Za-z0-9_]*?)(-?[0-9]+[A-Za-z]?)$/);
    if (match) {
        return match[1] === trimmedChain;
    }
    return false;
};

export const buildAvailableResidueKeySet = (chains: Chain[]): Set<string> =>
    new Set(
        chains.flatMap((chain) => chain.residues.map((residue) => residueKeyForChain(chain, residue)))
    );

export const hydrateDeNovoStageSelection = hydrateInitialStageSelection;

export const hasLegacySavedBinderRound = (values?: Record<string, UntypedApiValue>): boolean => {
    if (!values) return false;
    if (values.invocation_draft) return false;
    const seqEnvelope = values.sequence_design as { schema_version?: number } | null | undefined;
    if (seqEnvelope && typeof seqEnvelope === 'object' && seqEnvelope.schema_version === 2) return false;
    return Boolean(values.binder_round && typeof values.binder_round === 'object' && !Array.isArray(values.binder_round));
};

export const hydrateInitialInvocationDraft = (values?: Record<string, UntypedApiValue>): InitialInvocationDraft => {
    const rawDraft = values?.invocation_draft as InitialInvocationDraft | undefined;
    if (rawDraft && typeof rawDraft === 'object' && Array.isArray(rawDraft.stages)) {
        return structuredClone(rawDraft);
    }
    const seqEnvelope = values?.sequence_design as {
        schema_version?: number;
        enabled?: boolean;
        round_plan?: { stages?: SelectedRoundStage[] };
    } | null | undefined;
    if (seqEnvelope && typeof seqEnvelope === 'object' && seqEnvelope.schema_version === 2) {
        const stages = Array.isArray(seqEnvelope.round_plan?.stages) ? seqEnvelope.round_plan.stages : [];
        return {
            enabled: Boolean(seqEnvelope.enabled),
            stages: stages.map((stage) => ({
                stage: structuredClone(stage),
                enabled: true,
                drafts: {},
            })),
        };
    }
    return { enabled: false, stages: [] };
};

const GENERATOR_STEP_NAMES: Record<string, string> = {
    bindcraft2: 'BindCraft2',
    ppiflow: 'PPIFlow',
    boltzgen: 'BoltzGen',
    opendde_co: 'OpenDDE v2-CO',
};

export const initialInvocationSteps = (
    generator: string | null,
    draft: InitialInvocationDraft,
): Array<{ title: string; detail: string; accent?: string; muted?: boolean; optional?: boolean }> => {
    const steps: Array<{ title: string; detail: string; accent?: string; muted?: boolean; optional?: boolean }> = [
        {
            title: GENERATOR_STEP_NAMES[generator ?? ''] ?? 'Generator',
            detail: 'Initial candidate generation',
        },
    ];
    if (!draft.enabled) return steps;
    const plan = activeInvocationPlan(draft.stages);
    for (const stage of plan.stages) {
        if (stage.kind === 'maturation') {
            steps.push({
                title: 'Maturation',
                detail: 'Post-generation binder maturation',
                optional: true,
            });
            continue;
        }
        for (const call of stage.models) {
            const detail = stage.kind === 'sequence_design'
                ? 'Post-generation sequence design'
                : stage.kind === 'md'
                    ? 'Post-generation molecular dynamics'
                    : 'Post-generation structure verification';
            steps.push({
                title: invocationNames[call.model_id] ?? call.model_id,
                detail,
                optional: true,
            });
        }
    }
    return steps;
};

export const isHistoricalAntibodyBoltzgenValues = (values?: Record<string, UntypedApiValue>): boolean =>
    Boolean(values && Object.keys(values).length > 0);

export const omitTargetFile = (target: SelectedTarget): Omit<SelectedTarget, 'file'> => {
    const copy: Partial<SelectedTarget> = { ...target };
    delete copy.file;
    return copy as Omit<SelectedTarget, 'file'>;
};

export const serializeSabdabFramework = (sabdabFramework: SelectedFramework | null) => (
    sabdabFramework ? {
        type: sabdabFramework.type,
        id: sabdabFramework.id,
        name: sabdabFramework.name,
        pdbCode: sabdabFramework.pdbCode,
        sequence: sabdabFramework.sequence,
        filePath: sabdabFramework.filePath,
        cdrH3Length: sabdabFramework.cdrH3Length,
        hChain: sabdabFramework.hChain,
        lChain: sabdabFramework.lChain,
        antigenChain: sabdabFramework.antigenChain,
    } : null
);

export const buildFilesApiUrl = (mode: 'download' | 'pdb', path: string): string =>
    `/api/files/${mode}/${encodeURIComponent(path)}`;

export const getSavedResidueSelection = (saved: Record<string, UntypedApiValue>): string[] => {
    if (Array.isArray(saved.selected_residues)) {
        return saved.selected_residues.map((res) => String(res).trim()).filter(Boolean);
    }
    if (typeof saved.epitope_residues === 'string') {
        return saved.epitope_residues
            .split(',')
            .map((res) => res.trim())
            .filter(Boolean);
    }
    return [];
};

export const getSavedTargetModelNumber = (saved: Record<string, UntypedApiValue>): number | null => {
    const raw = saved.target_model_number ?? saved.selected_target_model ?? saved.target_model;
    const parsed = Number(raw);
    return Number.isFinite(parsed) && parsed >= 1 ? parsed : null;
};

export const normalizeChainId = (chainId?: string | null): string => (chainId || '').trim().toUpperCase();

export const resolveFrameworkChains = (
    parsedFrameworkChains: Chain[],
    sabdabFramework: SelectedFramework | null,
): { heavyChain?: Chain; lightChain?: Chain } => {
    if (parsedFrameworkChains.length === 0) {
        return {};
    }

    const heavyChainId = normalizeChainId(sabdabFramework?.hChain);
    const lightChainId = normalizeChainId(sabdabFramework?.lChain || null);
    const antigenChains = new Set(
        (sabdabFramework?.antigenChain || '')
            .split(',')
            .map((c) => normalizeChainId(c))
            .filter(Boolean)
    );
    const findById = (id: string) =>
        parsedFrameworkChains.find((chain) => normalizeChainId(chain.id) === id);

    let heavyChain = heavyChainId ? findById(heavyChainId) : undefined;
    if (!heavyChain) {
        const nonAntigenChains = parsedFrameworkChains.filter(
            (chain) => !antigenChains.has(normalizeChainId(chain.id))
        );
        const pool = nonAntigenChains.length > 0 ? nonAntigenChains : parsedFrameworkChains;
        heavyChain = [...pool].sort((a, b) => b.length - a.length)[0];
    }

    let lightChain = lightChainId ? findById(lightChainId) : undefined;
    if (!lightChain) {
        lightChain = parsedFrameworkChains.find(
            (chain) =>
                (!heavyChain || normalizeChainId(chain.id) !== normalizeChainId(heavyChain.id)) &&
                !antigenChains.has(normalizeChainId(chain.id))
        );
    }

    return { heavyChain, lightChain };
};

export const collectResiduesFromDetectedRange = (
    chain: Chain | undefined,
    seqRange: [number, number] | null | undefined,
    imgtRange: [number, number] | null | undefined,
    chainIdFallback?: string,
): Set<string> => {
    const residues = new Set<string>();

    if (chain) {
        if (seqRange) {
            for (let i = seqRange[0]; i <= seqRange[1]; i++) {
                if (i < 0 || i >= chain.residues.length) continue;
                const res = chain.residues[i];
                residues.add(`${res.chainId}${res.resNum}${res.iCode || ''}`);
            }
            if (residues.size > 0) {
                return residues;
            }
        }

        if (imgtRange) {
            const [start, end] = imgtRange;
            for (const res of chain.residues) {
                if (res.resNum >= start && res.resNum <= end) {
                    residues.add(`${res.chainId}${res.resNum}${res.iCode || ''}`);
                }
            }
        }
    }

    if (residues.size === 0 && imgtRange && chainIdFallback) {
        const [start, end] = imgtRange;
        const chainId = normalizeChainId(chainIdFallback) || 'H';
        for (let pos = start; pos <= end; pos++) {
            residues.add(`${chainId}${pos}`);
        }
    }

    return residues;
};


export function resolveOpenDDEValidationEntityLayout(input: {
    isRefinementMode: boolean;
    deNovoGenerator: string | null;
    frameworkType: string;
    parsedFrameworkChains: Chain[];
    selectedChain: string | null;
    parsedChains: Chain[];
    selectedResidues: Set<string>;
}): {
    binderEntityIndices: number[];
    targetEntityIndex: number;
    targetChains: string[];
} {
    const singleChainGenerator = !input.isRefinementMode
        && (input.deNovoGenerator === 'boltzgen' || input.deNovoGenerator === 'ppiflow' || input.deNovoGenerator === 'bindcraft2');
    const twoChainBinder = !singleChainGenerator && (
        input.frameworkType === 'standard-fv'
        || (input.frameworkType !== 'nanobody' && input.parsedFrameworkChains.length >= 2)
    );
    const binderEntityIndices = twoChainBinder ? [1, 2] : [1];
    const targetEntityIndex = binderEntityIndices.length + 1;
    const parsedIds = input.parsedChains.map((c) => c.id);
    const selectedChain = input.selectedChain?.trim() || '';
    const hotspotChains = new Set<string>();
    for (const key of input.selectedResidues) {
        const trimmed = String(key || '').trim();
        const explicit = /^([^:]+):[0-9]+[A-Za-z]?$/.exec(trimmed);
        if (explicit) { hotspotChains.add(explicit[1].trim()); continue; }
        const compact = /^([A-Za-z_][A-Za-z0-9_]*?)[0-9]+[A-Za-z]?$/.exec(trimmed);
        if (compact) hotspotChains.add(compact[1].trim());
    }
    const spansMultiple = hotspotChains.size > 1 || (Boolean(selectedChain) && [...hotspotChains].some((ch) => ch !== selectedChain));
    const targetChains = (!spansMultiple && selectedChain)
        ? [selectedChain]
        : (parsedIds.length > 0 ? parsedIds : (selectedChain ? [selectedChain] : [...hotspotChains]));
    return { binderEntityIndices, targetEntityIndex, targetChains };
}
