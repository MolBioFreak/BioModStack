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
import { hydrateInitialStageSelection } from '../../components/deNovoGeneratorSelection';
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

export const buildAvailableResidueKeySet = (chains: Chain[]): Set<string> =>
    new Set(
        chains.flatMap((chain) => chain.residues.map((residue) => residueKeyForChain(chain, residue)))
    );

export const hydrateDeNovoStageSelection = hydrateInitialStageSelection;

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
