import {
    DEFAULT_OPENDDE_SETTINGS,
    hydrateOpenDDESettings,
    openddeChemistryErrors,
    openddeSettingsErrors,
    serializeOpenDDEDistanceConstraint,
    serializeOpenDDETfgConstraint,
    type OpenDDEBond,
    type OpenDDEComponent,
    type OpenDDEDistanceConstraint,
    type OpenDDESettings,
    type OpenDDETfgConstraint,
} from '../../../components/openddeChemistry';

export type OpenDDEDesignTask = 'unconditional' | 'motif_scaffolding' | 'binder_design';
export type OpenDDEPolymerType = 'protein' | 'rna' | 'dna';

export interface OpenDDEMaskedChainDraft {
    sequence: string;
    polymer_type: OpenDDEPolymerType;
    count: number;
    name?: string;
}

export interface OpenDDEBackboneEntityLegendItem {
    entity: number;
    id: string;
    label: string;
}

export interface OpenDDEBackboneDesignDraft extends OpenDDESettings {
    opendde_checkpoint: 'opendde_v2_co';
    opendde_design_task: OpenDDEDesignTask;
    opendde_target_lengths: string;
    opendde_masked_sequence: string;
    opendde_masked_chains: OpenDDEMaskedChainDraft[];
    opendde_binder_polymer_type: OpenDDEPolymerType;
    opendde_binder_count: number;
    opendde_motif_structure_path: string;
    opendde_motif_model_number?: number;
    opendde_motif_contig: string;
    opendde_target_structure_path: string;
    opendde_target_model_number?: number;
    opendde_target_chains: string;
    opendde_target_sequence: string;
    opendde_target_dna_sequence: string;
    opendde_target_rna_sequence: string;
    opendde_target_ligand_smiles: string;
    opendde_target_ligand_ccd: string;
    opendde_target_ligand_sdf: string;
    opendde_target_ion: string;
    opendde_emit_poly_gly_pdb: boolean;
    opendde_preserve_original_unk_cif: true;
    complex_components?: OpenDDEComponent[];
    covalent_bonds?: OpenDDEBond[];
    distance_constraint?: OpenDDEDistanceConstraint;
    constraint?: OpenDDETfgConstraint;
}

export const DEFAULT_OPENDDE_BACKBONE_DESIGN_DRAFT: OpenDDEBackboneDesignDraft = {
    ...DEFAULT_OPENDDE_SETTINGS,
    opendde_checkpoint: 'opendde_v2_co',
    opendde_use_msa: false,
    opendde_msa_backend: 'none',
    opendde_design_task: 'unconditional',
    opendde_target_lengths: '100',
    opendde_masked_sequence: '',
    opendde_masked_chains: [],
    opendde_binder_polymer_type: 'protein',
    opendde_binder_count: 1,
    opendde_motif_structure_path: '',
    opendde_motif_contig: '',
    opendde_target_structure_path: '',
    opendde_target_chains: '',
    opendde_target_sequence: '',
    opendde_target_dna_sequence: '',
    opendde_target_rna_sequence: '',
    opendde_target_ligand_smiles: '',
    opendde_target_ligand_ccd: '',
    opendde_target_ligand_sdf: '',
    opendde_target_ion: '',
    opendde_emit_poly_gly_pdb: true,
    opendde_preserve_original_unk_cif: true,
};

const parseModelNumber = (raw: unknown): number | undefined => {
    if (raw === null || raw === undefined || raw === '') return undefined;
    const parsed = Number(raw);
    return Number.isInteger(parsed) && parsed >= 1 ? parsed : undefined;
};

const parsePoly = (raw: unknown, fallback: OpenDDEPolymerType = 'protein'): OpenDDEPolymerType => {
    const norm = String(raw ?? fallback).trim().toLowerCase();
    return norm === 'rna' || norm === 'dna' ? norm : 'protein';
};

const parseJsonArray = <T,>(raw: unknown): T[] => {
    let parsed = raw;
    if (typeof raw === 'string' && raw.trim()) { try { parsed = JSON.parse(raw); } catch { parsed = []; } }
    return Array.isArray(parsed) ? (parsed as T[]) : [];
};

const hydrateMaskedChains = (raw: unknown, defaultPoly: OpenDDEPolymerType): OpenDDEMaskedChainDraft[] => {
    let parsed = raw;
    if (typeof raw === 'string' && raw.trim()) {
        try {
            parsed = JSON.parse(raw);
        } catch {
            parsed = [];
        }
    }
    if (!Array.isArray(parsed)) return [];
    return parsed
        .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === 'object'))
        .map((item) => {
            const rawCount = Number(item.count ?? 1);
            return {
                sequence: String(item.sequence ?? ''),
                polymer_type: parsePoly(item.polymer_type, defaultPoly),
                count: Number.isInteger(rawCount) && rawCount >= 1 && rawCount <= 8 ? rawCount : 1,
                ...(item.name ? { name: String(item.name) } : {}),
            };
        });
};

export function hydrateOpenDDEBackboneDesignDraft(raw?: Record<string, unknown> | null): OpenDDEBackboneDesignDraft {
    const src = raw && typeof raw === 'object' ? raw : {};
    const base = hydrateOpenDDESettings({
        ...src,
        opendde_checkpoint: 'opendde_v2_co',
        opendde_use_msa: src.opendde_use_msa ?? false,
        opendde_msa_backend: src.opendde_msa_backend ?? 'none',
    });
    const rawTask = String(src.opendde_design_task ?? src.pcad_task ?? 'unconditional').trim().toLowerCase();
    const task: OpenDDEDesignTask = rawTask === 'motif_scaffolding' || rawTask === 'binder_design' ? rawTask : 'unconditional';
    const poly = parsePoly(src.opendde_binder_polymer_type, 'protein');
    const rawCount = Number(src.opendde_binder_count ?? 1);
    const motifModelNumber = parseModelNumber(src.opendde_motif_model_number);
    const targetModelNumber = parseModelNumber(src.opendde_target_model_number);
    return {
        ...base,
        opendde_checkpoint: 'opendde_v2_co',
        opendde_design_task: task,
        opendde_target_lengths: String(src.opendde_target_lengths ?? src.pcad_target_lengths ?? '100'),
        opendde_masked_sequence: String(src.opendde_masked_sequence ?? ''),
        opendde_masked_chains: hydrateMaskedChains(src.opendde_masked_chains ?? src.masked_chains, poly),
        opendde_binder_polymer_type: poly,
        opendde_binder_count: Number.isInteger(rawCount) && rawCount >= 1 && rawCount <= 8 ? rawCount : 1,
        opendde_motif_structure_path: String(src.opendde_motif_structure_path ?? ''),
        ...(motifModelNumber !== undefined ? { opendde_motif_model_number: motifModelNumber } : {}),
        opendde_motif_contig: String(src.opendde_motif_contig ?? ''),
        opendde_target_structure_path: String(src.opendde_target_structure_path ?? ''),
        ...(targetModelNumber !== undefined ? { opendde_target_model_number: targetModelNumber } : {}),
        opendde_target_chains: String(src.opendde_target_chains ?? ''),
        opendde_target_sequence: String(src.opendde_target_sequence ?? ''),
        opendde_target_dna_sequence: String(src.opendde_target_dna_sequence ?? ''),
        opendde_target_rna_sequence: String(src.opendde_target_rna_sequence ?? ''),
        opendde_target_ligand_smiles: String(src.opendde_target_ligand_smiles ?? ''),
        opendde_target_ligand_ccd: String(src.opendde_target_ligand_ccd ?? ''),
        opendde_target_ligand_sdf: String(src.opendde_target_ligand_sdf ?? ''),
        opendde_target_ion: String(src.opendde_target_ion ?? ''),
        opendde_emit_poly_gly_pdb: src.opendde_emit_poly_gly_pdb !== false,
        opendde_preserve_original_unk_cif: true,
        opendde_tfg_rigid: Array.isArray(src.opendde_tfg_rigid) ? src.opendde_tfg_rigid.map((item) => String(item ?? String())) : base.opendde_tfg_rigid,
        ...(parseJsonArray<OpenDDEComponent>(src.complex_components ?? src.target_components).length > 0 ? { complex_components: parseJsonArray<OpenDDEComponent>(src.complex_components ?? src.target_components) } : {}),
        ...(parseJsonArray<OpenDDEBond>(src.covalent_bonds).length > 0 ? { covalent_bonds: parseJsonArray<OpenDDEBond>(src.covalent_bonds) } : {}),
        ...(src.distance_constraint && typeof src.distance_constraint === 'object' ? { distance_constraint: src.distance_constraint as OpenDDEDistanceConstraint } : {}),
        ...(src.constraint && typeof src.constraint === 'object' ? { constraint: src.constraint as OpenDDETfgConstraint } : {}),
    };
}

export function buildOpenDDEBackboneEntityLegend(draft: OpenDDEBackboneDesignDraft): OpenDDEBackboneEntityLegendItem[] {
    const items: OpenDDEBackboneEntityLegendItem[] = [];
    const push = (label: string) => {
        const entity = items.length + 1;
        items.push({ entity, id: `E${entity}`, label });
    };
    if (draft.opendde_design_task === 'binder_design') {
        if (draft.opendde_target_structure_path.trim()) {
            const chains = draft.opendde_target_chains.split(',').map((c) => c.trim()).filter(Boolean);
            if (chains.length > 0) {
                chains.forEach((ch) => push(`Target structure chain ${ch}`));
            } else {
                push('Target structure chain(s)');
            }
        }
        if (draft.complex_components && draft.complex_components.length > 0) {
            draft.complex_components.forEach((comp, idx) => push(`Imported ${comp.type} (${comp.id || comp.name || `entity ${idx + 1}`})`));
        }
        if (draft.opendde_target_sequence.trim()) push('Target protein');
        if (draft.opendde_target_dna_sequence.trim()) push('Target DNA');
        if (draft.opendde_target_rna_sequence.trim()) push('Target RNA');
        if (draft.opendde_target_ligand_smiles.trim() || draft.opendde_target_ligand_ccd.trim() || draft.opendde_target_ligand_sdf.trim()) {
            push('Target ligand');
        }
        if (draft.opendde_target_ion.trim()) push(`Target ion (${draft.opendde_target_ion.trim()})`);
    }
    if (draft.opendde_masked_chains.length > 0) {
        draft.opendde_masked_chains.forEach((mc, idx) => {
            const tag = mc.name?.trim() || `Designed chain ${idx + 1}`;
            push(`${tag} (${mc.polymer_type}, x${mc.count})`);
        });
    } else {
        push(`Designed ${draft.opendde_binder_polymer_type} (x${draft.opendde_binder_count})`);
    }
    return items;
}

function nextSequentialChainLabel(index: number): string {
    const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ';
    let n = index;
    let out = '';
    while (true) {
        out = alphabet[n % 26] + out;
        n = Math.floor(n / 26) - 1;
        if (n < 0) break;
    }
    return out;
}

/** Resolve deterministic designed chain IDs matching scripts/opendde_chemistry.py:_resolve_chain_ids. */
export function resolveOpenDDEBackboneDesignedChainIds(draft: OpenDDEBackboneDesignDraft): string[] {
    type Slot = { count: number; explicit?: string[]; designed: boolean };
    const slots: Slot[] = [];
    if (draft.opendde_design_task === 'binder_design') {
        if (draft.opendde_target_structure_path.trim()) {
            const chains = draft.opendde_target_chains.split(',').map((c) => c.trim()).filter(Boolean);
            if (chains.length > 0) {
                chains.forEach((ch) => slots.push({ count: 1, explicit: [ch], designed: false }));
            } else {
                slots.push({ count: 1, designed: false });
            }
        }
        if (draft.complex_components && draft.complex_components.length > 0) {
            draft.complex_components.forEach((comp) => {
                const rawCount = Number(comp.count ?? 1);
                const count = Number.isInteger(rawCount) && rawCount >= 1 ? rawCount : 1;
                const explicit = Array.isArray(comp.copy_ids) && comp.copy_ids.length > 0
                    ? comp.copy_ids.map((id) => String(id).trim()).filter(Boolean)
                    : undefined;
                slots.push({ count, explicit, designed: false });
            });
        }
        if (draft.opendde_target_sequence.trim()) slots.push({ count: 1, designed: false });
        if (draft.opendde_target_dna_sequence.trim()) slots.push({ count: 1, designed: false });
        if (draft.opendde_target_rna_sequence.trim()) slots.push({ count: 1, designed: false });
        if (draft.opendde_target_ligand_smiles.trim() || draft.opendde_target_ligand_ccd.trim() || draft.opendde_target_ligand_sdf.trim()) {
            slots.push({ count: 1, designed: false });
        }
        if (draft.opendde_target_ion.trim()) slots.push({ count: 1, designed: false });
    }
    if (draft.opendde_masked_chains.length > 0) {
        draft.opendde_masked_chains.forEach((mc) => {
            const count = Number.isInteger(mc.count) && mc.count >= 1 ? mc.count : 1;
            const rawCopyIds = (mc as { copy_ids?: unknown }).copy_ids;
            const explicit = Array.isArray(rawCopyIds) && rawCopyIds.length > 0
                ? rawCopyIds.map((id) => String(id).trim()).filter(Boolean)
                : undefined;
            slots.push({ count, explicit, designed: true });
        });
    } else {
        const count = Number.isInteger(draft.opendde_binder_count) && draft.opendde_binder_count >= 1 ? draft.opendde_binder_count : 1;
        slots.push({ count, designed: true });
    }

    const explicitUsed = new Set<string>();
    for (const slot of slots) {
        if (slot.explicit) slot.explicit.forEach((id) => explicitUsed.add(id));
    }
    let nextIdx = 0;
    const alloc = (): string => {
        while (true) {
            const candidate = nextSequentialChainLabel(nextIdx);
            nextIdx += 1;
            if (!explicitUsed.has(candidate)) return candidate;
        }
    };

    const designedIds: string[] = [];
    for (const slot of slots) {
        const ids = slot.explicit && slot.explicit.length > 0
            ? slot.explicit
            : Array.from({ length: slot.count }, () => alloc());
        if (slot.designed) {
            designedIds.push(...ids);
        }
    }
    return designedIds;
}

export function draftIncludesNucleicDesign(draft: OpenDDEBackboneDesignDraft): boolean {
    if (draft.opendde_masked_chains.length > 0) {
        return draft.opendde_masked_chains.some((mc) => mc.polymer_type === 'rna' || mc.polymer_type === 'dna');
    }
    return draft.opendde_binder_polymer_type === 'rna' || draft.opendde_binder_polymer_type === 'dna';
}

export function validateOpenDDEBackboneDesignDraft(draft: OpenDDEBackboneDesignDraft): string[] {
    const errors = [...openddeSettingsErrors(draft)];
    if ((draft.opendde_checkpoint as string) !== 'opendde_v2_co') {
        errors.push('Checkpoint opendde_v2_co is required for masked design.');
    }
    const hasMulti = draft.opendde_masked_chains.length > 0;
    if (hasMulti) {
        let hasWildcard = false;
        let hasFixed = false;
        draft.opendde_masked_chains.forEach((mc, idx) => {
            const seq = mc.sequence.trim().toUpperCase();
            const wc = mc.polymer_type === 'protein' ? 'X' : 'N';
            if (!seq) errors.push(`Masked chain ${idx + 1} requires a sequence.`);
            if (!Number.isInteger(mc.count) || mc.count < 1 || mc.count > 8) {
                errors.push(`Masked chain ${idx + 1} copies must be between 1 and 8.`);
            }
            if (seq.includes(wc)) hasWildcard = true;
            if ([...seq].some((ch) => ch !== wc)) hasFixed = true;
        });
        if (!hasWildcard) errors.push('Multi-chain masked design must include at least one wildcard (X for protein, N for RNA/DNA).');
        if (draft.opendde_design_task === 'motif_scaffolding' && !hasFixed) {
            errors.push('Motif scaffolding multi-chain design must contain at least one fixed residue.');
        }
    } else {
        if (draft.opendde_design_task === 'unconditional' && !draft.opendde_masked_sequence.trim() && !draft.opendde_target_lengths.trim()) {
            errors.push('Specify target lengths, a masked sequence, or multi-chain masked sequences.');
        }
        if (draft.opendde_design_task === 'motif_scaffolding' && !draft.opendde_masked_sequence.trim() && !(draft.opendde_motif_structure_path.trim() && draft.opendde_motif_contig.trim())) {
            errors.push('Specify a mixed masked sequence, multi-chain masked sequences, or motif structure and contig.');
        }
    }
    if (draft.opendde_design_task === 'binder_design') {
        const hasTarget = [
            draft.opendde_target_structure_path, draft.opendde_target_sequence, draft.opendde_target_dna_sequence,
            draft.opendde_target_rna_sequence, draft.opendde_target_ligand_smiles, draft.opendde_target_ligand_ccd,
            draft.opendde_target_ligand_sdf, draft.opendde_target_ion,
        ].some((v) => v.trim().length > 0) || Boolean(draft.complex_components && draft.complex_components.length > 0);
        if (!hasTarget) errors.push('Specify at least one target structure, sequence, ligand, or ion.');
    }
    const legend = buildOpenDDEBackboneEntityLegend(draft);
    errors.push(
        ...openddeChemistryErrors(
            legend.map((entry) => entry.id),
            draft.covalent_bonds,
            draft.distance_constraint,
            draft.constraint,
        ),
    );
    return errors;
}

export function buildOpenDDEBackboneDesignPayload(draft: OpenDDEBackboneDesignDraft): Record<string, unknown> {
    const cleanRigid = draft.opendde_tfg_rigid.map((v) => v.trim()).filter(Boolean);
    const dist = serializeOpenDDEDistanceConstraint(draft.distance_constraint);
    const tfg = serializeOpenDDETfgConstraint(draft.constraint);
    const opt = (s: string) => (s.trim() ? s.trim() : undefined);
    const cleanMaskedChains = draft.opendde_masked_chains
        .filter((mc) => mc.sequence.trim().length > 0)
        .map((mc) => ({
            sequence: mc.sequence.trim(),
            polymer_type: mc.polymer_type,
            count: mc.count,
            ...(mc.name?.trim() ? { name: mc.name.trim() } : {}),
        }));
    const payload: Record<string, unknown> = {
        pcad_backend: 'opendde_co',
        pcad_task: draft.opendde_design_task,
        opendde_checkpoint: 'opendde_v2_co',
        opendde_design_task: draft.opendde_design_task,
        opendde_target_lengths: draft.opendde_target_lengths.trim() || '100',
        opendde_masked_sequence: opt(draft.opendde_masked_sequence),
        ...(cleanMaskedChains.length > 0 ? { opendde_masked_chains: cleanMaskedChains } : {}),
        opendde_binder_polymer_type: draft.opendde_binder_polymer_type,
        opendde_binder_count: draft.opendde_binder_count,
        opendde_motif_structure_path: opt(draft.opendde_motif_structure_path),
        ...(opt(draft.opendde_motif_structure_path) && draft.opendde_motif_model_number !== undefined
            ? { opendde_motif_model_number: draft.opendde_motif_model_number }
            : {}),
        opendde_motif_contig: opt(draft.opendde_motif_contig),
        opendde_target_structure_path: opt(draft.opendde_target_structure_path),
        ...(opt(draft.opendde_target_structure_path) && draft.opendde_target_model_number !== undefined
            ? { opendde_target_model_number: draft.opendde_target_model_number }
            : {}),
        opendde_target_chains: opt(draft.opendde_target_chains),
        opendde_target_sequence: opt(draft.opendde_target_sequence),
        opendde_target_dna_sequence: opt(draft.opendde_target_dna_sequence),
        opendde_target_rna_sequence: opt(draft.opendde_target_rna_sequence),
        opendde_target_ligand_smiles: opt(draft.opendde_target_ligand_smiles),
        opendde_target_ligand_ccd: opt(draft.opendde_target_ligand_ccd),
        opendde_target_ligand_sdf: opt(draft.opendde_target_ligand_sdf),
        opendde_target_ion: opt(draft.opendde_target_ion),
        opendde_emit_poly_gly_pdb: draft.opendde_emit_poly_gly_pdb,
        opendde_preserve_original_unk_cif: true,
        opendde_use_msa: draft.opendde_use_msa,
        opendde_msa_backend: draft.opendde_msa_backend,
        opendde_use_template: draft.opendde_use_template,
        opendde_use_rna_msa: draft.opendde_use_rna_msa,
        opendde_layernorm_type: draft.opendde_layernorm_type,
        opendde_seeds: draft.opendde_seeds.trim() || '101',
        opendde_n_sample: draft.opendde_n_sample,
        opendde_n_step: draft.opendde_n_step,
        opendde_n_cycle: draft.opendde_n_cycle,
        opendde_dtype: draft.opendde_dtype,
        opendde_enable_cache: draft.opendde_enable_cache,
        opendde_enable_fusion: draft.opendde_enable_fusion,
        opendde_enable_tf32: draft.opendde_enable_tf32,
        opendde_deterministic: draft.opendde_deterministic,
        opendde_kernel_mode: draft.opendde_kernel_mode,
        opendde_low_memory: draft.opendde_low_memory,
        opendde_numeric_mode: draft.opendde_numeric_mode,
        opendde_triatt_kernel: draft.opendde_triatt_kernel,
        opendde_trimul_kernel: draft.opendde_trimul_kernel,
        opendde_use_tfg_guidance: draft.opendde_use_tfg_guidance,
        ...(cleanRigid.length > 0 ? { opendde_tfg_rigid: cleanRigid } : {}),
        opendde_need_atom_confidence: draft.opendde_need_atom_confidence,
        opendde_cp_size: draft.opendde_cp_size,
        ...(draft.complex_components && draft.complex_components.length > 0 ? { complex_components: draft.complex_components } : {}),
        ...(draft.covalent_bonds && draft.covalent_bonds.length > 0 ? { covalent_bonds: draft.covalent_bonds } : {}),
        ...(dist ? { distance_constraint: dist } : {}),
        ...(tfg ? { constraint: tfg } : {}),
    };
    return Object.fromEntries(Object.entries(payload).filter(([, v]) => v !== undefined));
}

const CLEARABLE_BACKBONE_KEYS = [
    'opendde_masked_sequence',
    'opendde_masked_chains',
    'masked_chains',
    'opendde_motif_structure_path',
    'opendde_motif_model_number',
    'opendde_motif_contig',
    'opendde_target_structure_path',
    'opendde_target_model_number',
    'opendde_target_chains',
    'opendde_target_sequence',
    'opendde_target_dna_sequence',
    'opendde_target_rna_sequence',
    'opendde_target_ligand_smiles',
    'opendde_target_ligand_ccd',
    'opendde_target_ligand_sdf',
    'opendde_target_ion',
    'opendde_tfg_rigid',
    'complex_components',
    'covalent_bonds',
    'distance_constraint',
    'constraint',
] as const;

export function applyOpenDDEBackboneDesignDraft(
    base: Record<string, unknown>,
    draft: OpenDDEBackboneDesignDraft,
): Record<string, unknown> {
    const next: Record<string, unknown> = { ...base };
    for (const key of CLEARABLE_BACKBONE_KEYS) {
        delete next[key];
    }
    const rawOpt = (s: string) => (s.length > 0 ? s : undefined);
    const draftFields: Record<string, unknown> = {
        pcad_backend: 'opendde_co',
        pcad_task: draft.opendde_design_task,
        opendde_checkpoint: 'opendde_v2_co',
        opendde_design_task: draft.opendde_design_task,
        opendde_target_lengths: draft.opendde_target_lengths,
        opendde_masked_sequence: rawOpt(draft.opendde_masked_sequence),
        ...(draft.opendde_masked_chains.length > 0 ? { opendde_masked_chains: draft.opendde_masked_chains } : {}),
        opendde_binder_polymer_type: draft.opendde_binder_polymer_type,
        opendde_binder_count: draft.opendde_binder_count,
        opendde_motif_structure_path: rawOpt(draft.opendde_motif_structure_path),
        ...(draft.opendde_motif_structure_path.trim() && draft.opendde_motif_model_number !== undefined
            ? { opendde_motif_model_number: draft.opendde_motif_model_number }
            : {}),
        opendde_motif_contig: rawOpt(draft.opendde_motif_contig),
        opendde_target_structure_path: rawOpt(draft.opendde_target_structure_path),
        ...(draft.opendde_target_structure_path.trim() && draft.opendde_target_model_number !== undefined
            ? { opendde_target_model_number: draft.opendde_target_model_number }
            : {}),
        opendde_target_chains: rawOpt(draft.opendde_target_chains),
        opendde_target_sequence: rawOpt(draft.opendde_target_sequence),
        opendde_target_dna_sequence: rawOpt(draft.opendde_target_dna_sequence),
        opendde_target_rna_sequence: rawOpt(draft.opendde_target_rna_sequence),
        opendde_target_ligand_smiles: rawOpt(draft.opendde_target_ligand_smiles),
        opendde_target_ligand_ccd: rawOpt(draft.opendde_target_ligand_ccd),
        opendde_target_ligand_sdf: rawOpt(draft.opendde_target_ligand_sdf),
        opendde_target_ion: rawOpt(draft.opendde_target_ion),
        opendde_emit_poly_gly_pdb: draft.opendde_emit_poly_gly_pdb,
        opendde_preserve_original_unk_cif: true,
        opendde_use_msa: draft.opendde_use_msa,
        opendde_msa_backend: draft.opendde_msa_backend,
        opendde_use_template: draft.opendde_use_template,
        opendde_use_rna_msa: draft.opendde_use_rna_msa,
        opendde_layernorm_type: draft.opendde_layernorm_type,
        opendde_seeds: draft.opendde_seeds,
        opendde_n_sample: draft.opendde_n_sample,
        opendde_n_step: draft.opendde_n_step,
        opendde_n_cycle: draft.opendde_n_cycle,
        opendde_dtype: draft.opendde_dtype,
        opendde_enable_cache: draft.opendde_enable_cache,
        opendde_enable_fusion: draft.opendde_enable_fusion,
        opendde_enable_tf32: draft.opendde_enable_tf32,
        opendde_deterministic: draft.opendde_deterministic,
        opendde_kernel_mode: draft.opendde_kernel_mode,
        opendde_low_memory: draft.opendde_low_memory,
        opendde_numeric_mode: draft.opendde_numeric_mode,
        opendde_triatt_kernel: draft.opendde_triatt_kernel,
        opendde_trimul_kernel: draft.opendde_trimul_kernel,
        opendde_use_tfg_guidance: draft.opendde_use_tfg_guidance,
        ...(draft.opendde_tfg_rigid.length > 0 ? { opendde_tfg_rigid: draft.opendde_tfg_rigid } : {}),
        opendde_need_atom_confidence: draft.opendde_need_atom_confidence,
        opendde_cp_size: draft.opendde_cp_size,
        ...(draft.complex_components && draft.complex_components.length > 0 ? { complex_components: draft.complex_components } : {}),
        ...(draft.covalent_bonds && draft.covalent_bonds.length > 0 ? { covalent_bonds: draft.covalent_bonds } : {}),
        ...(draft.distance_constraint ? { distance_constraint: draft.distance_constraint } : {}),
        ...(draft.constraint ? { constraint: draft.constraint } : {}),
    };
    for (const [k, v] of Object.entries(draftFields)) {
        if (v !== undefined) next[k] = v;
    }
    return next;
}
