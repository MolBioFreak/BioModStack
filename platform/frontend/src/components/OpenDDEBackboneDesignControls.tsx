import React from 'react';
import {
    DEFAULT_OPENDDE_SETTINGS,
    hydrateOpenDDESettings,
    openddeSettingsErrors,
    serializeOpenDDEDistanceConstraint,
    serializeOpenDDETfgConstraint,
    type OpenDDEDistanceConstraint,
    type OpenDDEMsaBackend,
    type OpenDDESettings,
    type OpenDDETfgConstraint,
} from './openddeChemistry';

export type OpenDDEDesignTask = 'unconditional' | 'motif_scaffolding' | 'binder_design';
export type OpenDDEPolymerType = 'protein' | 'rna' | 'dna';

export interface OpenDDEBackboneDesignDraft extends OpenDDESettings {
    opendde_checkpoint: 'opendde_v2_co';
    opendde_design_task: OpenDDEDesignTask;
    opendde_target_lengths: string;
    opendde_masked_sequence: string;
    opendde_binder_polymer_type: OpenDDEPolymerType;
    opendde_binder_count: number;
    opendde_motif_structure_path: string;
    opendde_motif_contig: string;
    opendde_target_structure_path: string;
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
    const rawPoly = String(src.opendde_binder_polymer_type ?? 'protein').trim().toLowerCase();
    const poly: OpenDDEPolymerType = rawPoly === 'rna' || rawPoly === 'dna' ? rawPoly : 'protein';
    const rawCount = Number(src.opendde_binder_count ?? 1);
    return {
        ...base,
        opendde_checkpoint: 'opendde_v2_co',
        opendde_design_task: task,
        opendde_target_lengths: String(src.opendde_target_lengths ?? src.pcad_target_lengths ?? '100'),
        opendde_masked_sequence: String(src.opendde_masked_sequence ?? ''),
        opendde_binder_polymer_type: poly,
        opendde_binder_count: Number.isInteger(rawCount) && rawCount >= 1 && rawCount <= 8 ? rawCount : 1,
        opendde_motif_structure_path: String(src.opendde_motif_structure_path ?? ''),
        opendde_motif_contig: String(src.opendde_motif_contig ?? ''),
        opendde_target_structure_path: String(src.opendde_target_structure_path ?? ''),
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
        ...(src.distance_constraint && typeof src.distance_constraint === 'object' ? { distance_constraint: src.distance_constraint as OpenDDEDistanceConstraint } : {}),
        ...(src.constraint && typeof src.constraint === 'object' ? { constraint: src.constraint as OpenDDETfgConstraint } : {}),
    };
}

export function validateOpenDDEBackboneDesignDraft(draft: OpenDDEBackboneDesignDraft): string[] {
    const errors = [...openddeSettingsErrors(draft)];
    if ((draft.opendde_checkpoint as string) !== 'opendde_v2_co') {
        errors.push('Checkpoint opendde_v2_co is required for masked design.');
    }
    if (draft.opendde_design_task === 'unconditional' && !draft.opendde_masked_sequence.trim() && !draft.opendde_target_lengths.trim()) {
        errors.push('Specify target lengths or a masked sequence.');
    }
    if (draft.opendde_design_task === 'motif_scaffolding' && !draft.opendde_masked_sequence.trim() && !(draft.opendde_motif_structure_path.trim() && draft.opendde_motif_contig.trim())) {
        errors.push('Specify a mixed masked sequence or motif structure and contig.');
    }
    if (draft.opendde_design_task === 'binder_design') {
        const hasTarget = [
            draft.opendde_target_structure_path, draft.opendde_target_sequence, draft.opendde_target_dna_sequence,
            draft.opendde_target_rna_sequence, draft.opendde_target_ligand_smiles, draft.opendde_target_ligand_ccd,
            draft.opendde_target_ligand_sdf, draft.opendde_target_ion,
        ].some((v) => v.trim().length > 0);
        if (!hasTarget) errors.push('Specify at least one target structure, sequence, ligand, or ion.');
    }
    return errors;
}

export function buildOpenDDEBackboneDesignPayload(draft: OpenDDEBackboneDesignDraft): Record<string, unknown> {
    const cleanRigid = draft.opendde_tfg_rigid.map((v) => v.trim()).filter(Boolean);
    const dist = serializeOpenDDEDistanceConstraint(draft.distance_constraint);
    const tfg = serializeOpenDDETfgConstraint(draft.constraint);
    const opt = (s: string) => (s.trim() ? s.trim() : undefined);
    const payload: Record<string, unknown> = {
        pcad_backend: 'opendde_co',
        pcad_task: draft.opendde_design_task,
        opendde_checkpoint: 'opendde_v2_co',
        opendde_design_task: draft.opendde_design_task,
        opendde_target_lengths: draft.opendde_target_lengths.trim() || '100',
        opendde_masked_sequence: opt(draft.opendde_masked_sequence),
        opendde_binder_polymer_type: draft.opendde_binder_polymer_type,
        opendde_binder_count: draft.opendde_binder_count,
        opendde_motif_structure_path: opt(draft.opendde_motif_structure_path),
        opendde_motif_contig: opt(draft.opendde_motif_contig),
        opendde_target_structure_path: opt(draft.opendde_target_structure_path),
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
        ...(dist ? { distance_constraint: dist } : {}),
        ...(tfg ? { constraint: tfg } : {}),
    };
    return Object.fromEntries(Object.entries(payload).filter(([, v]) => v !== undefined));
}

export function OpenDDEBackboneDesignControls({ value, onChange }: { value: Record<string, unknown>; onChange: (next: Record<string, unknown>) => void }) {
    const draft = hydrateOpenDDEBackboneDesignDraft(value);
    const errors = validateOpenDDEBackboneDesignDraft(draft);
    const patch = (updates: Partial<OpenDDEBackboneDesignDraft>) => {
        const nextDraft: OpenDDEBackboneDesignDraft = { ...draft, ...updates, opendde_checkpoint: 'opendde_v2_co', opendde_preserve_original_unk_cif: true };
        onChange({ ...value, ...buildOpenDDEBackboneDesignPayload(nextDraft) });
    };

    return (
        <section className="space-y-4" data-testid="opendde-backbone-design-controls">
            <div>
                <h3 className="text-sm font-semibold">OpenDDE v2-CO Masked Backbone Design</h3>
                <p className="text-xs opacity-80">Checkpoint pinned to opendde_v2_co (OpenDDE-v2 Community License). Raw UNK mmCIF outputs are preserved in original/.</p>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
                <label className="block"><span>Design task</span>
                    <select aria-label="OpenDDE design task" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_design_task} onChange={(e) => patch({ opendde_design_task: e.target.value as OpenDDEDesignTask })}>
                        <option value="unconditional">Unconditional</option>
                        <option value="motif_scaffolding">Motif scaffolding</option>
                        <option value="binder_design">Target-conditioned</option>
                    </select>
                </label>
                <label className="block"><span>Polymer type</span>
                    <select aria-label="Designed polymer type" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_binder_polymer_type} onChange={(e) => patch({ opendde_binder_polymer_type: e.target.value as OpenDDEPolymerType })}>
                        <option value="protein">Protein (X -&gt; UNK)</option>
                        <option value="rna">RNA (N)</option>
                        <option value="dna">DNA (N)</option>
                    </select>
                </label>
                <label className="block"><span>Target lengths</span>
                    <input aria-label="Target lengths" type="text" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_target_lengths} onChange={(e) => patch({ opendde_target_lengths: e.target.value })} />
                </label>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
                <label className="block md:col-span-2"><span>Masked sequence</span>
                    <input aria-label="Masked sequence" type="text" className="mt-1 w-full rounded border px-2 py-1 font-mono" value={draft.opendde_masked_sequence} onChange={(e) => patch({ opendde_masked_sequence: e.target.value })} />
                </label>
                <label className="block"><span>Chain copies</span>
                    <input aria-label="Designed chain copies" type="number" min={1} max={8} className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_binder_count} onChange={(e) => patch({ opendde_binder_count: Number(e.target.value) || 1 })} />
                </label>
            </div>

            {draft.opendde_design_task === 'motif_scaffolding' && (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                    <label className="block"><span>Motif structure path</span><input aria-label="Motif structure path" type="text" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_motif_structure_path} onChange={(e) => patch({ opendde_motif_structure_path: e.target.value })} /></label>
                    <label className="block"><span>Motif contig</span><input aria-label="Motif contig" type="text" className="mt-1 w-full rounded border px-2 py-1 font-mono" value={draft.opendde_motif_contig} onChange={(e) => patch({ opendde_motif_contig: e.target.value })} /></label>
                </div>
            )}

            {draft.opendde_design_task === 'binder_design' && (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3 rounded border p-3 text-xs">
                    <label className="block"><span>Target structure path</span><input aria-label="Target structure path" type="text" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_target_structure_path} onChange={(e) => patch({ opendde_target_structure_path: e.target.value })} /></label>
                    <label className="block"><span>Target chains</span><input aria-label="Target chains" type="text" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_target_chains} onChange={(e) => patch({ opendde_target_chains: e.target.value })} /></label>
                    <label className="block"><span>Target sequence</span><input aria-label="Target protein sequence" type="text" className="mt-1 w-full rounded border px-2 py-1 font-mono" value={draft.opendde_target_sequence} onChange={(e) => patch({ opendde_target_sequence: e.target.value })} /></label>
                    <label className="block"><span>Target ligand SMILES</span><input aria-label="Target ligand SMILES" type="text" className="mt-1 w-full rounded border px-2 py-1 font-mono" value={draft.opendde_target_ligand_smiles} onChange={(e) => patch({ opendde_target_ligand_smiles: e.target.value })} /></label>
                    <label className="block"><span>Target ligand CCD</span><input aria-label="Target ligand CCD" type="text" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_target_ligand_ccd} onChange={(e) => patch({ opendde_target_ligand_ccd: e.target.value })} /></label>
                    <label className="block"><span>Target ion</span><input aria-label="Target ion" type="text" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_target_ion} onChange={(e) => patch({ opendde_target_ion: e.target.value })} /></label>
                    <label className="block"><span>Target DNA</span><input aria-label="Target DNA sequence" type="text" className="mt-1 w-full rounded border px-2 py-1 font-mono" value={draft.opendde_target_dna_sequence} onChange={(e) => patch({ opendde_target_dna_sequence: e.target.value })} /></label>
                    <label className="block"><span>Target RNA</span><input aria-label="Target RNA sequence" type="text" className="mt-1 w-full rounded border px-2 py-1 font-mono" value={draft.opendde_target_rna_sequence} onChange={(e) => patch({ opendde_target_rna_sequence: e.target.value })} /></label>
                </div>
            )}

            <div className="grid grid-cols-2 md:grid-cols-5 gap-3 text-xs">
                <label className="block"><span>Seeds</span><input aria-label="OpenDDE seeds" type="text" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_seeds} onChange={(e) => patch({ opendde_seeds: e.target.value })} /></label>
                <label className="block"><span>Samples/seed</span><input aria-label="Samples per seed" type="number" min={1} max={32} className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_n_sample} onChange={(e) => patch({ opendde_n_sample: Number(e.target.value) || 1 })} /></label>
                <label className="block"><span>Steps</span><input aria-label="Diffusion steps" type="number" min={1} max={1000} className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_n_step} onChange={(e) => patch({ opendde_n_step: Number(e.target.value) || 200 })} /></label>
                <label className="block"><span>Cycles</span><input aria-label="Recycling cycles" type="number" min={1} max={20} className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_n_cycle} onChange={(e) => patch({ opendde_n_cycle: Number(e.target.value) || 10 })} /></label>
                <label className="block"><span>Precision</span>
                    <select aria-label="Inference precision" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_dtype} onChange={(e) => patch({ opendde_dtype: e.target.value as 'bf16' | 'fp32' })}>
                        <option value="bf16">bf16</option><option value="fp32">fp32</option>
                    </select>
                </label>
            </div>

            <div className="flex flex-wrap gap-4 text-xs">
                <label className="inline-flex items-center gap-2"><input type="checkbox" checked={draft.opendde_emit_poly_gly_pdb} onChange={(e) => patch({ opendde_emit_poly_gly_pdb: e.target.checked })} /><span>Emit UNK-&gt;GLY PDBs (raw UNK CIF kept)</span></label>
                <label className="inline-flex items-center gap-2"><input type="checkbox" checked={draft.opendde_use_msa} onChange={(e) => patch({ opendde_use_msa: e.target.checked, opendde_msa_backend: e.target.checked && draft.opendde_msa_backend === 'none' ? 'auto' : draft.opendde_msa_backend })} /><span>Controller-prepared target MSA</span></label>
                {draft.opendde_use_msa && (
                    <select aria-label="OpenDDE MSA backend" className="rounded border px-2 py-1" value={draft.opendde_msa_backend} onChange={(e) => patch({ opendde_msa_backend: e.target.value as OpenDDEMsaBackend })}>
                        <option value="auto">auto</option><option value="neurosnap_api">neurosnap_api</option><option value="colabfold_api">colabfold_api</option><option value="none">none</option>
                    </select>
                )}
            </div>

            <details className="rounded border p-3 text-xs">
                <summary className="cursor-pointer font-medium">OpenDDE-Kernel, runtime, and context parallelism</summary>
                <div className="mt-3 grid grid-cols-2 md:grid-cols-4 gap-3">
                    <label className="block"><span>Kernel mode</span><select aria-label="OpenDDE kernel mode" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_kernel_mode} onChange={(e) => patch({ opendde_kernel_mode: e.target.value as 'auto' | '1' | '0' })}><option value="auto">auto</option><option value="1">1</option><option value="0">0</option></select></label>
                    <label className="block"><span>Numeric mode</span><select aria-label="OpenDDE numeric mode" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_numeric_mode} onChange={(e) => patch({ opendde_numeric_mode: e.target.value as 'default' | 'compat' })}><option value="default">default</option><option value="compat">compat</option></select></label>
                    <label className="block"><span>TriAtt kernel</span><select aria-label="TriAtt kernel" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_triatt_kernel} onChange={(e) => patch({ opendde_triatt_kernel: e.target.value as 'auto' | 'cuequivariance' | 'torch' })}><option value="auto">auto</option><option value="cuequivariance">cuequivariance</option><option value="torch">torch</option></select></label>
                    <label className="block"><span>TriMul kernel</span><select aria-label="TriMul kernel" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_trimul_kernel} onChange={(e) => patch({ opendde_trimul_kernel: e.target.value as 'auto' | 'cuequivariance' | 'torch' })}><option value="auto">auto</option><option value="cuequivariance">cuequivariance</option><option value="torch">torch</option></select></label>
                    <label className="block"><span>CP GPUs</span><input aria-label="Context parallel GPUs" type="number" min={1} max={8} className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_cp_size} onChange={(e) => patch({ opendde_cp_size: Number(e.target.value) || 1 })} /></label>
                    <label className="inline-flex items-center gap-2"><input type="checkbox" checked={draft.opendde_low_memory} onChange={(e) => patch({ opendde_low_memory: e.target.checked })} /><span>Low-memory</span></label>
                    <label className="inline-flex items-center gap-2"><input type="checkbox" checked={draft.opendde_enable_tf32} onChange={(e) => patch({ opendde_enable_tf32: e.target.checked })} /><span>TF32</span></label>
                    <label className="inline-flex items-center gap-2"><input type="checkbox" checked={draft.opendde_deterministic} onChange={(e) => patch({ opendde_deterministic: e.target.checked })} /><span>Deterministic</span></label>
                    <label className="inline-flex items-center gap-2"><input type="checkbox" checked={draft.opendde_enable_cache} onChange={(e) => patch({ opendde_enable_cache: e.target.checked })} /><span>Cache</span></label>
                    <label className="inline-flex items-center gap-2"><input type="checkbox" checked={draft.opendde_enable_fusion} onChange={(e) => patch({ opendde_enable_fusion: e.target.checked })} /><span>Fusion</span></label>
                    <label className="inline-flex items-center gap-2"><input type="checkbox" checked={draft.opendde_need_atom_confidence} onChange={(e) => patch({ opendde_need_atom_confidence: e.target.checked })} /><span>Atom confidence</span></label>
                </div>
            </details>

            <details className="rounded border p-3 text-xs">
                <summary className="cursor-pointer font-medium">Training-Free Guidance (TFG) &amp; Distance Constraints (&lt;= 32 A)</summary>
                <div className="mt-3 space-y-2">
                    <label className="inline-flex items-center gap-2"><input type="checkbox" checked={draft.opendde_use_tfg_guidance} onChange={(e) => patch({ opendde_use_tfg_guidance: e.target.checked })} /><span>Enable TFG guidance</span></label>
                    <label className="block"><span>TFG rigid overrides</span><input aria-label="TFG rigid overrides" type="text" className="mt-1 w-full rounded border px-2 py-1 font-mono" value={draft.opendde_tfg_rigid.join(', ')} onChange={(e) => patch({ opendde_tfg_rigid: e.target.value.split(',').map((s) => s.trim()).filter(Boolean) })} /></label>
                </div>
            </details>

            {errors.length > 0 && <div role="alert" className="rounded border border-red-500/40 bg-red-500/10 p-2 text-xs text-red-300">{errors[0]}</div>}
        </section>
    );
}
