import {
    protenixEntityKey,
    transportProtenixComponent,
    type ProtenixBond,
    type ProtenixComponent,
} from './protenixChemistry';

export const OPENDDE_MODEL_ID = 'opendde' as const;
export const OPENDDE_V2_CHECKPOINTS = ['opendde_v2', 'opendde_v2_co'] as const;
export type OpenDDECheckpoint = (typeof OPENDDE_V2_CHECKPOINTS)[number];

export const OPENDDE_CHECKPOINT_LABELS: Record<OpenDDECheckpoint, string> = {
    opendde_v2: 'OpenDDE v2 (opendde_v2.pt — general structure & constraints)',
    opendde_v2_co: 'OpenDDE v2 CO (opendde_v2_co.pt — design-optimized)',
};

export const OPENDDE_DTYPES = ['bf16', 'fp32'] as const;
export type OpenDDEDtype = (typeof OPENDDE_DTYPES)[number];

export const OPENDDE_KERNEL_MODES = ['auto', '1', '0'] as const;
export type OpenDDEKernelMode = (typeof OPENDDE_KERNEL_MODES)[number];

export const OPENDDE_NUMERIC_MODES = ['default', 'compat'] as const;
export type OpenDDENumericMode = (typeof OPENDDE_NUMERIC_MODES)[number];

export const OPENDDE_TRIANGLE_KERNELS = ['auto', 'cuequivariance', 'torch'] as const;
export type OpenDDETriangleKernel = (typeof OPENDDE_TRIANGLE_KERNELS)[number];

export const OPENDDE_MSA_BACKENDS = ['auto', 'colabfold_api', 'neurosnap_api', 'none'] as const;
export type OpenDDEMsaBackend = (typeof OPENDDE_MSA_BACKENDS)[number];

export const OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM = 32;
export const OPENDDE_WEIGHTS_LICENSE = 'OpenDDE-v2 Community License';
export const OPENDDE_CODE_LICENSE = 'Apache-2.0';

export type OpenDDEComponent = ProtenixComponent;
export type OpenDDEBond = ProtenixBond;

export interface OpenDDESettings {
    opendde_checkpoint: OpenDDECheckpoint;
    opendde_use_msa: boolean;
    opendde_msa_backend: OpenDDEMsaBackend;
    opendde_seeds: string;
    opendde_n_sample: number;
    opendde_n_step: number;
    opendde_n_cycle: number;
    opendde_dtype: OpenDDEDtype;
    opendde_enable_cache: boolean;
    opendde_enable_fusion: boolean;
    opendde_enable_tf32: boolean;
    opendde_deterministic: boolean;
    opendde_kernel_mode: OpenDDEKernelMode;
    opendde_low_memory: boolean;
    opendde_numeric_mode: OpenDDENumericMode;
    opendde_triatt_kernel: OpenDDETriangleKernel;
    opendde_trimul_kernel: OpenDDETriangleKernel;
    opendde_use_tfg_guidance: boolean;
    opendde_tfg_rigid: string[];
    opendde_need_atom_confidence: boolean;
    opendde_cp_size: number;
}

export const DEFAULT_OPENDDE_SETTINGS: OpenDDESettings = {
    opendde_checkpoint: 'opendde_v2',
    opendde_use_msa: true,
    opendde_msa_backend: 'auto',
    opendde_seeds: '101',
    opendde_n_sample: 5,
    opendde_n_step: 200,
    opendde_n_cycle: 10,
    opendde_dtype: 'bf16',
    opendde_enable_cache: true,
    opendde_enable_fusion: true,
    opendde_enable_tf32: true,
    opendde_deterministic: false,
    opendde_kernel_mode: 'auto',
    opendde_low_memory: false,
    opendde_numeric_mode: 'default',
    opendde_triatt_kernel: 'auto',
    opendde_trimul_kernel: 'auto',
    opendde_use_tfg_guidance: false,
    opendde_tfg_rigid: [],
    opendde_need_atom_confidence: true,
    opendde_cp_size: 1,
};

export interface OpenDDEDistanceSelector {
    entity?: number;
    copy?: number;
    positions?: number[];
}

export interface OpenDDESiteConstraint {
    source: OpenDDEDistanceSelector[];
    site: OpenDDEDistanceSelector[];
    max_distance?: number;
}

export interface OpenDDEPairConstraint {
    left: OpenDDEDistanceSelector[];
    right: OpenDDEDistanceSelector[];
    min_distance?: number;
    max_distance?: number;
}

export interface OpenDDEDistanceConstraint {
    site?: OpenDDESiteConstraint[];
    pair?: OpenDDEPairConstraint[];
}

export interface OpenDDETfgContact {
    entity1?: number | string;
    copy1?: number;
    position1?: number | string;
    atom1?: string | number;
    entity2?: number | string;
    copy2?: number;
    position2?: number | string;
    atom2?: string | number;
    min_distance?: number;
    max_distance?: number;
}

export interface OpenDDETfgEpitopeResidue {
    entity?: number | string;
    copy?: number;
    position?: number | string;
    residue?: string;
}

export type OpenDDETfgParatope =
    | 'all'
    | 'cdr'
    | { windows: Record<string, Array<[number, number]>> };

export interface OpenDDETfgEpitope {
    residues: OpenDDETfgEpitopeResidue[];
    paratope?: OpenDDETfgParatope;
    min_fraction?: number;
}

export interface OpenDDETfgConstraint {
    movable_chains?: string[];
    contact?: OpenDDETfgContact[];
    epitope?: OpenDDETfgEpitope;
}

export function isAllowedOpenDDECheckpoint(value: unknown): value is OpenDDECheckpoint {
    return typeof value === 'string' && (OPENDDE_V2_CHECKPOINTS as readonly string[]).includes(value);
}

export function normalizeOpenDDECheckpoint(value: unknown): OpenDDECheckpoint {
    const normalized = String(value ?? '').trim().toLowerCase();
    if (normalized === 'opendde_v2_co') return 'opendde_v2_co';
    return 'opendde_v2';
}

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

const toEnum = <T extends string>(value: unknown, allowed: readonly T[], fallback: T): T => {
    const normalized = String(value ?? '').trim().toLowerCase();
    return (allowed as readonly string[]).includes(normalized) ? (normalized as T) : fallback;
};

const toNumberOrFallback = (value: unknown, fallback: number): number => {
    if (value === undefined || value === null || value === '') return fallback;
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : fallback;
};

const toStringList = (value: unknown): string[] => {
    if (Array.isArray(value)) {
        return value.map((item) => String(item ?? '').trim()).filter(Boolean);
    }
    if (typeof value === 'string' && value.trim()) {
        return value.split(/[\n,]/).map((item) => item.trim()).filter(Boolean);
    }
    return [];
};

export function hydrateOpenDDESettings(saved?: Record<string, unknown> | null): OpenDDESettings {
    const source = saved ?? {};
    const rawSeeds = source.opendde_seeds;
    const seeds = Array.isArray(rawSeeds)
        ? rawSeeds.map((item) => String(item).trim()).filter(Boolean).join(',') || DEFAULT_OPENDDE_SETTINGS.opendde_seeds
        : typeof rawSeeds === 'string' && rawSeeds.trim()
            ? rawSeeds.trim()
            : typeof rawSeeds === 'number' && Number.isFinite(rawSeeds)
                ? String(Math.trunc(rawSeeds))
                : DEFAULT_OPENDDE_SETTINGS.opendde_seeds;
    const rawBackend = source.opendde_msa_backend ?? source.msa_provider;
    return {
        opendde_checkpoint: normalizeOpenDDECheckpoint(source.opendde_checkpoint),
        opendde_use_msa: toBoolean(source.opendde_use_msa, DEFAULT_OPENDDE_SETTINGS.opendde_use_msa),
        opendde_msa_backend: toEnum(rawBackend, OPENDDE_MSA_BACKENDS, DEFAULT_OPENDDE_SETTINGS.opendde_msa_backend),
        opendde_seeds: seeds,
        opendde_n_sample: toNumberOrFallback(source.opendde_n_sample, DEFAULT_OPENDDE_SETTINGS.opendde_n_sample),
        opendde_n_step: toNumberOrFallback(source.opendde_n_step, DEFAULT_OPENDDE_SETTINGS.opendde_n_step),
        opendde_n_cycle: toNumberOrFallback(source.opendde_n_cycle, DEFAULT_OPENDDE_SETTINGS.opendde_n_cycle),
        opendde_dtype: toEnum(source.opendde_dtype, OPENDDE_DTYPES, DEFAULT_OPENDDE_SETTINGS.opendde_dtype),
        opendde_enable_cache: toBoolean(source.opendde_enable_cache, DEFAULT_OPENDDE_SETTINGS.opendde_enable_cache),
        opendde_enable_fusion: toBoolean(source.opendde_enable_fusion, DEFAULT_OPENDDE_SETTINGS.opendde_enable_fusion),
        opendde_enable_tf32: toBoolean(source.opendde_enable_tf32, DEFAULT_OPENDDE_SETTINGS.opendde_enable_tf32),
        opendde_deterministic: toBoolean(source.opendde_deterministic, DEFAULT_OPENDDE_SETTINGS.opendde_deterministic),
        opendde_kernel_mode: toEnum(source.opendde_kernel_mode, OPENDDE_KERNEL_MODES, DEFAULT_OPENDDE_SETTINGS.opendde_kernel_mode),
        opendde_low_memory: toBoolean(source.opendde_low_memory, DEFAULT_OPENDDE_SETTINGS.opendde_low_memory),
        opendde_numeric_mode: toEnum(source.opendde_numeric_mode, OPENDDE_NUMERIC_MODES, DEFAULT_OPENDDE_SETTINGS.opendde_numeric_mode),
        opendde_triatt_kernel: toEnum(source.opendde_triatt_kernel, OPENDDE_TRIANGLE_KERNELS, DEFAULT_OPENDDE_SETTINGS.opendde_triatt_kernel),
        opendde_trimul_kernel: toEnum(source.opendde_trimul_kernel, OPENDDE_TRIANGLE_KERNELS, DEFAULT_OPENDDE_SETTINGS.opendde_trimul_kernel),
        opendde_use_tfg_guidance: toBoolean(source.opendde_use_tfg_guidance, DEFAULT_OPENDDE_SETTINGS.opendde_use_tfg_guidance),
        opendde_tfg_rigid: toStringList(source.opendde_tfg_rigid),
        opendde_need_atom_confidence: toBoolean(source.opendde_need_atom_confidence, DEFAULT_OPENDDE_SETTINGS.opendde_need_atom_confidence),
        opendde_cp_size: toNumberOrFallback(source.opendde_cp_size, DEFAULT_OPENDDE_SETTINGS.opendde_cp_size),
    };
}

export function parseOpenDDESeeds(raw: string): number[] | null {
    const tokens = String(raw ?? '').split(',').map((token) => token.trim()).filter(Boolean);
    if (tokens.length === 0) return null;
    const parsed: number[] = [];
    for (const token of tokens) {
        if (!/^-?\d+$/.test(token)) return null;
        const value = Number.parseInt(token, 10);
        if (!Number.isSafeInteger(value)) return null;
        parsed.push(value);
    }
    return parsed;
}

export function parsePositionList(raw: string): number[] | undefined {
    const tokens = raw.split(/[\s,]+/).map((token) => token.trim()).filter(Boolean);
    if (tokens.length === 0) return undefined;
    const positions = tokens
        .map((token) => Number.parseInt(token, 10))
        .filter((value) => Number.isInteger(value) && value >= 1);
    return positions.length > 0 ? positions : undefined;
}

export function formatPositionList(positions?: number[]): string {
    return Array.isArray(positions) && positions.length > 0 ? positions.join(', ') : '';
}

export function parseTfgParatopeWindows(raw: string): Record<string, Array<[number, number]>> {
    const result: Record<string, Array<[number, number]>> = {};
    const chunks = raw.split(/[,;\n]+/).map((chunk) => chunk.trim()).filter(Boolean);
    for (const chunk of chunks) {
        const match = /^([^:\s]+)\s*:\s*(\d+)\s*[-:]\s*(\d+)$/.exec(chunk);
        if (!match) continue;
        const chain = match[1].trim();
        const start = Number.parseInt(match[2], 10);
        const end = Number.parseInt(match[3], 10);
        if (!chain || !Number.isInteger(start) || !Number.isInteger(end) || start < 1 || end < start) continue;
        (result[chain] ??= []).push([start, end]);
    }
    return result;
}

export function formatTfgParatopeWindows(windows?: Record<string, Array<[number, number]>>): string {
    if (!windows) return '';
    const parts: string[] = [];
    for (const [chain, ranges] of Object.entries(windows)) {
        for (const [start, end] of ranges) {
            parts.push(`${chain}:${start}-${end}`);
        }
    }
    return parts.join(', ');
}

const cleanDistanceSelector = (selector: OpenDDEDistanceSelector): OpenDDEDistanceSelector => {
    const out: OpenDDEDistanceSelector = {};
    if (selector.entity !== undefined && Number.isFinite(selector.entity)) out.entity = selector.entity;
    if (selector.copy !== undefined && Number.isFinite(selector.copy)) out.copy = selector.copy;
    if (Array.isArray(selector.positions) && selector.positions.length > 0) {
        out.positions = [...selector.positions];
    }
    return out;
};

export function serializeOpenDDEDistanceConstraint(
    constraint?: OpenDDEDistanceConstraint | null,
): OpenDDEDistanceConstraint | undefined {
    if (!constraint) return undefined;
    const site = (constraint.site ?? []).map((entry) => {
        const out: OpenDDESiteConstraint = {
            source: (entry.source ?? []).map(cleanDistanceSelector),
            site: (entry.site ?? []).map(cleanDistanceSelector),
        };
        if (entry.max_distance !== undefined && Number.isFinite(entry.max_distance)) {
            out.max_distance = entry.max_distance;
        }
        return out;
    });
    const pair = (constraint.pair ?? []).map((entry) => {
        const out: OpenDDEPairConstraint = {
            left: (entry.left ?? []).map(cleanDistanceSelector),
            right: (entry.right ?? []).map(cleanDistanceSelector),
        };
        if (entry.min_distance !== undefined && Number.isFinite(entry.min_distance)) {
            out.min_distance = entry.min_distance;
        }
        if (entry.max_distance !== undefined && Number.isFinite(entry.max_distance)) {
            out.max_distance = entry.max_distance;
        }
        return out;
    });
    if (site.length === 0 && pair.length === 0) return undefined;
    return {
        ...(site.length > 0 ? { site } : {}),
        ...(pair.length > 0 ? { pair } : {}),
    };
}

export function serializeOpenDDETfgConstraint(
    constraint?: OpenDDETfgConstraint | null,
): OpenDDETfgConstraint | undefined {
    if (!constraint) return undefined;
    const movableChains = (constraint.movable_chains ?? [])
        .map((chain) => String(chain ?? '').trim())
        .filter(Boolean);
    const contact = (constraint.contact ?? []).map((row) => {
        const out: OpenDDETfgContact = {};
        for (const [key, value] of Object.entries(row)) {
            if (value !== undefined && value !== '' && !(typeof value === 'number' && !Number.isFinite(value))) {
                (out as Record<string, unknown>)[key] = value;
            }
        }
        return out;
    });
    let epitope: OpenDDETfgEpitope | undefined;
    if (constraint.epitope) {
        const residues = (constraint.epitope.residues ?? []).map((res) => {
            const out: OpenDDETfgEpitopeResidue = {};
            if (res.entity !== undefined && res.entity !== '') out.entity = res.entity;
            if (res.copy !== undefined && Number.isFinite(res.copy)) out.copy = res.copy;
            if (res.position !== undefined && res.position !== '') out.position = res.position;
            if (res.residue !== undefined && String(res.residue).trim() !== '') {
                out.residue = String(res.residue).trim().toUpperCase();
            }
            return out;
        });
        if (residues.length > 0) {
            epitope = { residues };
            if (constraint.epitope.paratope !== undefined) {
                epitope.paratope = constraint.epitope.paratope;
            }
            if (constraint.epitope.min_fraction !== undefined && Number.isFinite(constraint.epitope.min_fraction)) {
                epitope.min_fraction = constraint.epitope.min_fraction;
            }
        }
    }
    if (movableChains.length === 0 && contact.length === 0 && !epitope) return undefined;
    return {
        ...(movableChains.length > 0 ? { movable_chains: movableChains } : {}),
        ...(contact.length > 0 ? { contact } : {}),
        ...(epitope ? { epitope } : {}),
    };
}

export function openddeSettingsErrors(settings: OpenDDESettings): string[] {
    const errors: string[] = [];
    if (!isAllowedOpenDDECheckpoint(settings.opendde_checkpoint)) {
        errors.push('Unsupported OpenDDE checkpoint; BioModStack supports v2 checkpoints only (opendde_v2 or opendde_v2_co).');
    }
    if (!parseOpenDDESeeds(settings.opendde_seeds)) {
        errors.push('OpenDDE seeds must be a comma-separated list of integer seeds (e.g. 101 or 101,202).');
    }
    const bounds: Array<[keyof OpenDDESettings, string, number, number]> = [
        ['opendde_n_sample', 'Diffusion samples per seed', 1, 32],
        ['opendde_n_step', 'Diffusion steps', 1, 1000],
        ['opendde_n_cycle', 'Recycling cycles', 1, 20],
        ['opendde_cp_size', 'Context-parallel GPU count', 1, 8],
    ];
    for (const [key, label, min, max] of bounds) {
        const value = settings[key] as number;
        if (!Number.isInteger(value) || value < min || value > max) {
            errors.push(`OpenDDE ${label} must be an integer from ${min} to ${max}.`);
        }
    }
    if (!(OPENDDE_DTYPES as readonly string[]).includes(settings.opendde_dtype)) {
        errors.push('OpenDDE precision must be bf16 or fp32.');
    }
    if (!(OPENDDE_KERNEL_MODES as readonly string[]).includes(settings.opendde_kernel_mode)) {
        errors.push('OpenDDE kernel mode must be auto, 1, or 0.');
    }
    if (!(OPENDDE_NUMERIC_MODES as readonly string[]).includes(settings.opendde_numeric_mode)) {
        errors.push('OpenDDE numeric mode must be default or compat.');
    }
    if (!(OPENDDE_TRIANGLE_KERNELS as readonly string[]).includes(settings.opendde_triatt_kernel)) {
        errors.push('OpenDDE triangle attention kernel must be auto, cuequivariance, or torch.');
    }
    if (!(OPENDDE_TRIANGLE_KERNELS as readonly string[]).includes(settings.opendde_trimul_kernel)) {
        errors.push('OpenDDE triangle multiplication kernel must be auto, cuequivariance, or torch.');
    }
    if (!(OPENDDE_MSA_BACKENDS as readonly string[]).includes(settings.opendde_msa_backend)) {
        errors.push('OpenDDE MSA backend must be auto, colabfold_api, neurosnap_api, or none.');
    }
    if (Number.isInteger(settings.opendde_cp_size) && settings.opendde_cp_size > 1 && settings.opendde_kernel_mode === '0') {
        errors.push('Multi-GPU context parallelism (opendde_cp_size > 1) requires OpenDDE-Kernel mode != 0.');
    }
    for (const rawEntry of settings.opendde_tfg_rigid) {
        const token = String(rawEntry ?? '').trim();
        if (!token) continue;
        const eq = token.indexOf('=');
        if (eq <= 0 || eq === token.length - 1) {
            errors.push(`Invalid TFG rigid override '${token}'; expected KEY=VALUE (e.g. contact=off).`);
        }
    }
    return errors;
}

const parseOrdinal = (value: number | string | undefined): number | undefined => {
    if (value === undefined || value === '') return undefined;
    const parsed = typeof value === 'number' ? value : Number.parseInt(String(value).trim(), 10);
    return Number.isInteger(parsed) ? parsed : Number.NaN;
};

const remapEntityOrdinal = (previous: string[], next: string[], value: number | undefined): number | undefined => {
    if (value === undefined) return value;
    const id = previous[value - 1];
    return id && previous.filter((x) => x === id).length === 1 && next.filter((x) => x === id).length === 1
        ? next.indexOf(id) + 1
        : 0;
};

const remapEntityValue = (previous: string[], next: string[], value: number | string | undefined): number | string | undefined => {
    if (value === undefined || value === '') return value;
    const ordinal = parseOrdinal(value);
    if (ordinal === undefined || !Number.isInteger(ordinal)) return 0;
    const mapped = remapEntityOrdinal(previous, next, ordinal);
    if (mapped === undefined) return undefined;
    return typeof value === 'string' ? String(mapped) : mapped;
};

export function remapOpenDDEEndpoints(
    previous: string[],
    next: string[],
    bonds?: OpenDDEBond[],
    distanceConstraint?: OpenDDEDistanceConstraint,
    tfgConstraint?: OpenDDETfgConstraint,
): {
    bonds?: OpenDDEBond[];
    distanceConstraint?: OpenDDEDistanceConstraint;
    tfgConstraint?: OpenDDETfgConstraint;
} {
    const rebaseBond = (bond: OpenDDEBond): OpenDDEBond => {
        const result = { ...bond } as Record<string, unknown>;
        for (const key of ['left_entity', 'right_entity', 'entity1', 'entity2']) {
            if (key in result) result[key] = remapEntityOrdinal(previous, next, result[key] as number | undefined);
        }
        return result as OpenDDEBond;
    };
    const rebaseSelector = (selector: OpenDDEDistanceSelector): OpenDDEDistanceSelector => ({
        ...selector,
        ...(selector.entity !== undefined ? { entity: remapEntityOrdinal(previous, next, selector.entity) } : {}),
    });
    const nextDistance = distanceConstraint
        ? {
            ...distanceConstraint,
            ...(distanceConstraint.site
                ? {
                    site: distanceConstraint.site.map((entry) => ({
                        ...entry,
                        source: entry.source.map(rebaseSelector),
                        site: entry.site.map(rebaseSelector),
                    })),
                }
                : {}),
            ...(distanceConstraint.pair
                ? {
                    pair: distanceConstraint.pair.map((entry) => ({
                        ...entry,
                        left: entry.left.map(rebaseSelector),
                        right: entry.right.map(rebaseSelector),
                    })),
                }
                : {}),
        }
        : undefined;
    const nextTfg = tfgConstraint
        ? {
            ...tfgConstraint,
            ...(tfgConstraint.contact
                ? {
                    contact: tfgConstraint.contact.map((row) => ({
                        ...row,
                        ...('entity1' in row ? { entity1: remapEntityValue(previous, next, row.entity1) } : {}),
                        ...('entity2' in row ? { entity2: remapEntityValue(previous, next, row.entity2) } : {}),
                    })),
                }
                : {}),
            ...(tfgConstraint.epitope
                ? {
                    epitope: {
                        ...tfgConstraint.epitope,
                        residues: tfgConstraint.epitope.residues.map((res) => ({
                            ...res,
                            ...('entity' in res ? { entity: remapEntityValue(previous, next, res.entity) } : {}),
                        })),
                    },
                }
                : {}),
        }
        : undefined;
    return {
        bonds: bonds?.map(rebaseBond),
        distanceConstraint: nextDistance,
        tfgConstraint: nextTfg,
    };
}

export function openddeChemistryErrors(
    ids: string[],
    bonds?: OpenDDEBond[],
    distanceConstraint?: OpenDDEDistanceConstraint,
    tfgConstraint?: OpenDDETfgConstraint,
): string[] {
    const errors: string[] = [];
    if (new Set(ids).size !== ids.length) {
        errors.push('Duplicate component IDs: assign a unique ID to each entity.');
    }
    const checkOrdinal = (value: number | string | undefined, label: string) => {
        const parsed = parseOrdinal(value);
        if (parsed === undefined || !Number.isInteger(parsed) || parsed < 1 || parsed > ids.length) {
            errors.push(`${label}: unresolved entity endpoint. Update the endpoint or remove the affected bond/constraint.`);
        }
    };
    bonds?.forEach((bond, i) => {
        for (const key of ['left_entity', 'right_entity', 'entity1', 'entity2'] as const) {
            if (key in bond) checkOrdinal(bond[key], `Bond ${i + 1} ${key}`);
        }
    });
    distanceConstraint?.site?.forEach((entry, i) => {
        if (!entry.source.length) errors.push(`Site constraint ${i + 1}: at least one source selector is required.`);
        if (!entry.site.length) errors.push(`Site constraint ${i + 1}: at least one site selector is required.`);
        entry.source.forEach((selector, j) => checkOrdinal(selector.entity, `Site constraint ${i + 1} source ${j + 1}`));
        entry.site.forEach((selector, j) => checkOrdinal(selector.entity, `Site constraint ${i + 1} site ${j + 1}`));
        if (entry.max_distance !== undefined) {
            if (!Number.isFinite(entry.max_distance) || entry.max_distance <= 0 || entry.max_distance > OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM) {
                errors.push(`Site constraint ${i + 1} max_distance must be between 0 and ${OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM} Å.`);
            }
        }
    });
    distanceConstraint?.pair?.forEach((entry, i) => {
        if (!entry.left.length) errors.push(`Pair constraint ${i + 1}: at least one left selector is required.`);
        if (!entry.right.length) errors.push(`Pair constraint ${i + 1}: at least one right selector is required.`);
        entry.left.forEach((selector, j) => checkOrdinal(selector.entity, `Pair constraint ${i + 1} left ${j + 1}`));
        entry.right.forEach((selector, j) => checkOrdinal(selector.entity, `Pair constraint ${i + 1} right ${j + 1}`));
        if (entry.min_distance !== undefined && (!Number.isFinite(entry.min_distance) || entry.min_distance < 0 || entry.min_distance > OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM)) {
            errors.push(`Pair constraint ${i + 1} min_distance must be between 0 and ${OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM} Å.`);
        }
        if (entry.max_distance !== undefined && (!Number.isFinite(entry.max_distance) || entry.max_distance <= 0 || entry.max_distance > OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM)) {
            errors.push(`Pair constraint ${i + 1} max_distance must be between 0 and ${OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM} Å.`);
        }
        if (
            entry.min_distance !== undefined
            && entry.max_distance !== undefined
            && Number.isFinite(entry.min_distance)
            && Number.isFinite(entry.max_distance)
            && entry.min_distance > entry.max_distance
        ) {
            errors.push(`Pair constraint ${i + 1}: min_distance cannot exceed max_distance.`);
        }
    });
    tfgConstraint?.contact?.forEach((contact, i) => {
        if ('entity1' in contact) checkOrdinal(contact.entity1, `TFG contact ${i + 1} entity1`);
        if ('entity2' in contact) checkOrdinal(contact.entity2, `TFG contact ${i + 1} entity2`);
        if (contact.min_distance !== undefined && (!Number.isFinite(contact.min_distance) || contact.min_distance < 0)) {
            errors.push(`TFG contact ${i + 1} min_distance must be >= 0 Å.`);
        }
        if (contact.max_distance !== undefined && (!Number.isFinite(contact.max_distance) || contact.max_distance <= 0)) {
            errors.push(`TFG contact ${i + 1} max_distance must be > 0 Å.`);
        }
        if (
            contact.min_distance !== undefined
            && contact.max_distance !== undefined
            && Number.isFinite(contact.min_distance)
            && Number.isFinite(contact.max_distance)
            && contact.min_distance > contact.max_distance
        ) {
            errors.push(`TFG contact ${i + 1}: min_distance cannot exceed max_distance.`);
        }
    });
    if (tfgConstraint?.epitope) {
        if (!tfgConstraint.epitope.residues.length) {
            errors.push('TFG epitope: add at least one epitope residue or remove the TFG epitope section.');
        }
        tfgConstraint.epitope.residues.forEach((residue, i) => {
            checkOrdinal(residue.entity, `TFG epitope residue ${i + 1} entity`);
        });
        if (
            tfgConstraint.epitope.min_fraction !== undefined
            && (!Number.isFinite(tfgConstraint.epitope.min_fraction)
                || tfgConstraint.epitope.min_fraction < 0
                || tfgConstraint.epitope.min_fraction > 1)
        ) {
            errors.push('TFG epitope min_fraction must be between 0 and 1.');
        }
    }
    return errors;
}

export function buildOpenDDEParams(
    settings: OpenDDESettings,
    extras?: {
        bonds?: OpenDDEBond[];
        distanceConstraint?: OpenDDEDistanceConstraint;
        tfgConstraint?: OpenDDETfgConstraint;
    },
): Record<string, unknown> {
    const cleanRigid = settings.opendde_tfg_rigid.map((item) => item.trim()).filter(Boolean);
    const serializedDistance = serializeOpenDDEDistanceConstraint(extras?.distanceConstraint);
    const serializedTfg = serializeOpenDDETfgConstraint(extras?.tfgConstraint);
    return {
        opendde_checkpoint: settings.opendde_checkpoint,
        opendde_use_msa: settings.opendde_use_msa,
        opendde_msa_backend: settings.opendde_msa_backend,
        opendde_seeds: settings.opendde_seeds.trim(),
        opendde_n_sample: settings.opendde_n_sample,
        opendde_n_step: settings.opendde_n_step,
        opendde_n_cycle: settings.opendde_n_cycle,
        opendde_dtype: settings.opendde_dtype,
        opendde_enable_cache: settings.opendde_enable_cache,
        opendde_enable_fusion: settings.opendde_enable_fusion,
        opendde_enable_tf32: settings.opendde_enable_tf32,
        opendde_deterministic: settings.opendde_deterministic,
        opendde_kernel_mode: settings.opendde_kernel_mode,
        opendde_low_memory: settings.opendde_low_memory,
        opendde_numeric_mode: settings.opendde_numeric_mode,
        opendde_triatt_kernel: settings.opendde_triatt_kernel,
        opendde_trimul_kernel: settings.opendde_trimul_kernel,
        opendde_use_tfg_guidance: settings.opendde_use_tfg_guidance,
        ...(cleanRigid.length > 0 ? { opendde_tfg_rigid: cleanRigid } : {}),
        opendde_need_atom_confidence: settings.opendde_need_atom_confidence,
        opendde_cp_size: settings.opendde_cp_size,
        ...(extras?.bonds !== undefined ? { covalent_bonds: extras.bonds } : {}),
        ...(serializedDistance ? { distance_constraint: serializedDistance } : {}),
        ...(serializedTfg ? { constraint: serializedTfg } : {}),
    };
}

const formatOpenDDELigandValue = (component: OpenDDEComponent): string => {
    if (component.ligand_file) return component.ligand_file.startsWith('FILE_') ? component.ligand_file : `FILE_${component.ligand_file}`;
    if (component.smiles) return component.smiles;
    if (Array.isArray(component.ccd)) {
        const codes = component.ccd.map((code) => code.trim().replace(/^CCD_/i, '')).filter(Boolean);
        return codes.length > 0 ? `CCD_${codes.join('_')}` : '';
    }
    if (typeof component.ccd === 'string' && component.ccd.trim()) {
        const trimmed = component.ccd.trim();
        return trimmed.startsWith('CCD_') ? trimmed : `CCD_${trimmed}`;
    }
    return '';
};

export function toOpenDDESequenceEntries(components: OpenDDEComponent[]): Array<Record<string, unknown>> {
    return components.map((raw) => {
        const component = transportProtenixComponent(raw);
        const count = component.count ?? (component.copy_ids?.length || 1);
        const id = component.copy_ids?.length ? [...component.copy_ids] : [component.id];
        if (component.type === 'protein' || component.type === 'peptide') {
            const modifications = (component.modifications ?? []).filter(
                (mod): mod is { ptmPosition: number; ptmType: string } => 'ptmPosition' in mod,
            );
            return {
                proteinChain: {
                    sequence: component.sequence ?? '',
                    count,
                    id,
                    ...(modifications.length > 0 ? { modifications } : {}),
                    ...(component.pairedMsa !== undefined ? { pairedMsa: component.pairedMsa } : {}),
                    ...(component.unpairedMsa !== undefined ? { unpairedMsa: component.unpairedMsa } : {}),
                    ...(component.pairedMsaPath ? { pairedMsaPath: component.pairedMsaPath } : {}),
                    ...(component.unpairedMsaPath ? { unpairedMsaPath: component.unpairedMsaPath } : {}),
                    ...(component.msa?.precomputed_msa_dir ? { msa: component.msa } : {}),
                },
            };
        }
        if (component.type === 'dna') {
            const modifications = (component.modifications ?? []).filter(
                (mod): mod is { basePosition: number; modificationType: string } => 'basePosition' in mod,
            );
            return {
                dnaSequence: {
                    sequence: component.sequence ?? '',
                    count,
                    id,
                    ...(modifications.length > 0 ? { modifications } : {}),
                },
            };
        }
        if (component.type === 'rna') {
            const modifications = (component.modifications ?? []).filter(
                (mod): mod is { basePosition: number; modificationType: string } => 'basePosition' in mod,
            );
            return {
                rnaSequence: {
                    sequence: component.sequence ?? '',
                    count,
                    id,
                    ...(modifications.length > 0 ? { modifications } : {}),
                    ...(component.unpairedMsa !== undefined ? { unpairedMsa: component.unpairedMsa } : {}),
                    ...(component.unpairedMsaPath ? { unpairedMsaPath: component.unpairedMsaPath } : {}),
                },
            };
        }
        if (component.type === 'ion') {
            const ionCode = component.ion || (typeof component.ccd === 'string' ? component.ccd : '') || component.element || '';
            return {
                ion: {
                    ion: ionCode,
                    count,
                    id,
                },
            };
        }
        return {
            ligand: {
                ligand: formatOpenDDELigandValue(component),
                count,
                id,
            },
        };
    });
}

export { protenixEntityKey as openddeEntityKey };
