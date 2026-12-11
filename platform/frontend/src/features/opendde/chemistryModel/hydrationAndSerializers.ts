import { identifyProtenixComponent, protenixEntityKey, transportProtenixComponent } from '../../../components/protenixChemistry';
import { blobRefToRelPath, safeInlineMsaString } from '../../../lib/blobRefs';
import {
    DEFAULT_OPENDDE_SETTINGS,
    OPENDDE_DTYPES,
    OPENDDE_KERNEL_MODES,
    OPENDDE_LAYERNORM_TYPES,
    OPENDDE_MSA_BACKENDS,
    OPENDDE_NUMERIC_MODES,
    OPENDDE_TRIANGLE_KERNELS,
    normalizeOpenDDECheckpoint,
    type OpenDDEBond,
    type OpenDDEComponent,
    type OpenDDEDistanceConstraint,
    type OpenDDEDistanceSelector,
    type OpenDDEPairConstraint,
    type OpenDDESettings,
    type OpenDDESiteConstraint,
    type OpenDDETfgConstraint,
    type OpenDDETfgContact,
    type OpenDDETfgEpitope,
    type OpenDDETfgEpitopeResidue,
} from './types';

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
        opendde_use_template: toBoolean(source.opendde_use_template, DEFAULT_OPENDDE_SETTINGS.opendde_use_template),
        opendde_use_rna_msa: toBoolean(source.opendde_use_rna_msa, DEFAULT_OPENDDE_SETTINGS.opendde_use_rna_msa),
        opendde_layernorm_type: toEnum(source.opendde_layernorm_type, OPENDDE_LAYERNORM_TYPES, DEFAULT_OPENDDE_SETTINGS.opendde_layernorm_type),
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
        opendde_use_template: settings.opendde_use_template,
        opendde_use_rna_msa: settings.opendde_use_rna_msa,
        opendde_layernorm_type: settings.opendde_layernorm_type,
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
                    ...(safeInlineMsaString(component.pairedMsa) !== undefined ? { pairedMsa: safeInlineMsaString(component.pairedMsa) } : {}),
                    ...(safeInlineMsaString(component.unpairedMsa) !== undefined ? { unpairedMsa: safeInlineMsaString(component.unpairedMsa) } : {}),
                    ...((component.pairedMsaPath || blobRefToRelPath(component.pairedMsa)) ? { pairedMsaPath: component.pairedMsaPath || blobRefToRelPath(component.pairedMsa) } : {}),
                    ...((component.unpairedMsaPath || blobRefToRelPath(component.unpairedMsa)) ? { unpairedMsaPath: component.unpairedMsaPath || blobRefToRelPath(component.unpairedMsa) } : {}),
                    ...(component.templatesPath ? { templatesPath: component.templatesPath } : {}),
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
                    ...(safeInlineMsaString(component.unpairedMsa) !== undefined ? { unpairedMsa: safeInlineMsaString(component.unpairedMsa) } : {}),
                    ...((component.unpairedMsaPath || blobRefToRelPath(component.unpairedMsa)) ? { unpairedMsaPath: component.unpairedMsaPath || blobRefToRelPath(component.unpairedMsa) } : {}),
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

export function prepareImportedOpenDDERoster(
    importedComponents: OpenDDEComponent[],
    importedBonds: OpenDDEBond[] | undefined,
): {
    primary: OpenDDEComponent;
    others: Array<OpenDDEComponent & { name: string }>;
    keys: string[];
    bonds: OpenDDEBond[] | undefined;
    annotationOrigins: Record<string, string>;
} | null {
    if (!Array.isArray(importedComponents) || importedComponents.length === 0) return null;
    const stamped = importedComponents.map((comp, index) =>
        identifyProtenixComponent(structuredClone(comp), `opendde-import:${index}`),
    );
    const primaryIndex = stamped.findIndex((c) => c.type === 'protein' || c.type === 'peptide');
    const chosen = primaryIndex >= 0 ? stamped[primaryIndex] : stamped[0];
    const others = stamped
        .filter((c) => c !== chosen)
        .map((c) => ({ ...c, name: c.name ?? '' }));
    const keys = stamped.map(protenixEntityKey);
    const annotationOrigins = Object.fromEntries(
        stamped.filter((c) => c.sequence).map((c) => [protenixEntityKey(c), c.sequence!]),
    );
    return {
        primary: chosen,
        others,
        keys,
        bonds: importedBonds && importedBonds.length > 0 ? structuredClone(importedBonds) : undefined,
        annotationOrigins,
    };
}
