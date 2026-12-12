import {
    OPENDDE_DTYPES,
    OPENDDE_KERNEL_MODES,
    OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM,
    OPENDDE_LAYERNORM_TYPES,
    OPENDDE_MSA_BACKENDS,
    OPENDDE_NUMERIC_MODES,
    OPENDDE_TRIANGLE_KERNELS,
    isAllowedOpenDDECheckpoint,
    type OpenDDEBond,
    type OpenDDEDistanceConstraint,
    type OpenDDEDistanceSelector,
    type OpenDDESettings,
    type OpenDDETfgConstraint,
} from './types';
import { parseOpenDDESeeds } from './hydrationAndSerializers';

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
    if (!(OPENDDE_LAYERNORM_TYPES as readonly string[]).includes(settings.opendde_layernorm_type)) {
        errors.push('OpenDDE LayerNorm backend must be torch or fast_layernorm.');
    }
    if (settings.opendde_use_rna_msa && (!settings.opendde_use_msa || settings.opendde_msa_backend === 'none')) {
        errors.push('OpenDDE RNA MSA (opendde_use_rna_msa) requires opendde_use_msa to be enabled with a non-none MSA backend.');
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
