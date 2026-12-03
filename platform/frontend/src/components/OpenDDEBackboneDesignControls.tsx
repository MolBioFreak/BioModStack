import { useContext, useMemo, useState, type ReactNode } from 'react';
import { QueryClient, QueryClientContext, QueryClientProvider } from '@tanstack/react-query';
import type { StructureToOpenDDEJsonResponse } from '../lib/api';
import { createBC2SourceSession, type BC2Document } from '../lib/bindcraft2StructureInputs';
import { FileBrowser } from './FileBrowser';
import { TargetAntigenSelector, type SelectedTarget } from './TargetAntigenSelector';
import type { OpenDDELayerNormType, OpenDDEMsaBackend } from './openddeChemistry';
import { OpenDDEDistanceConstraintsSection } from '../features/opendde/chemistry/OpenDDEDistanceConstraintsSection';
import { OpenDDEStructureImportSection } from '../features/opendde/chemistry/OpenDDEStructureImportSection';
import { OpenDDETfgGuidanceSection } from '../features/opendde/chemistry/OpenDDETfgGuidanceSection';
import { OpenDDEStructureInspector } from '../features/opendde/backboneDesign/OpenDDEStructureInspector';
import {
    applyOpenDDEBackboneDesignDraft,
    buildOpenDDEBackboneEntityLegend,
    draftIncludesNucleicDesign,
    hydrateOpenDDEBackboneDesignDraft,
    resolveOpenDDEBackboneDesignedChainIds,
    validateOpenDDEBackboneDesignDraft,
    type OpenDDEBackboneDesignDraft,
    type OpenDDEDesignTask,
    type OpenDDEPolymerType,
} from '../features/opendde/backboneDesign/OpenDDEBackboneDesignModel';
import { OpenDDEMaskedChainsEditor } from '../features/opendde/backboneDesign/OpenDDEMaskedChainsEditor';

/* eslint-disable react-refresh/only-export-components */
export {
    DEFAULT_OPENDDE_BACKBONE_DESIGN_DRAFT,
    applyOpenDDEBackboneDesignDraft,
    buildOpenDDEBackboneDesignPayload,
    buildOpenDDEBackboneEntityLegend,
    draftIncludesNucleicDesign,
    hydrateOpenDDEBackboneDesignDraft,
    validateOpenDDEBackboneDesignDraft,
    type OpenDDEBackboneDesignDraft,
    type OpenDDEBackboneEntityLegendItem,
    type OpenDDEDesignTask,
    type OpenDDEMaskedChainDraft,
    type OpenDDEPolymerType,
} from '../features/opendde/backboneDesign/OpenDDEBackboneDesignModel';
/* eslint-enable react-refresh/only-export-components */

type BrowseField = 'opendde_motif_structure_path' | 'opendde_target_structure_path' | 'opendde_target_ligand_sdf';
type PickerField = 'opendde_motif_structure_path' | 'opendde_target_structure_path';

const BROWSE_CONFIG: Record<BrowseField, { title: string; accept: string }> = {
    opendde_motif_structure_path: { title: 'Select Motif Structure (PDB / mmCIF)', accept: '.pdb,.ent,.cif,.mmcif' },
    opendde_target_structure_path: { title: 'Select Target Structure (PDB / mmCIF)', accept: '.pdb,.ent,.cif,.mmcif' },
    opendde_target_ligand_sdf: { title: 'Select Target Ligand File (SDF / MOL / MOL2 / PDB)', accept: '.sdf,.mol,.mol2,.pdb' },
};

function SafeQueryBoundary({ children }: { children: ReactNode }) {
    const existing = useContext(QueryClientContext);
    const fallback = useMemo(() => (existing ? null : new QueryClient({ defaultOptions: { queries: { retry: false } } })), [existing]);
    if (existing) return <>{children}</>;
    return <QueryClientProvider client={fallback!}>{children}</QueryClientProvider>;
}

export function OpenDDEBackboneDesignControls({ value, onChange }: { value: Record<string, unknown>; onChange: (next: Record<string, unknown>) => void }) {
    const [browsingField, setBrowsingField] = useState<BrowseField | null>(null);
    const [pickingField, setPickingField] = useState<PickerField | null>(null);
    const [pickerBusy, setPickerBusy] = useState(false);
    const [pickerError, setPickerError] = useState<string | null>(null);
    const [acquiredDocs, setAcquiredDocs] = useState<Partial<Record<PickerField, BC2Document>>>({});
    const [sourceSession] = useState(createBC2SourceSession);
    const draft = hydrateOpenDDEBackboneDesignDraft(value);
    const errors = validateOpenDDEBackboneDesignDraft(draft);
    const entityLegend = buildOpenDDEBackboneEntityLegend(draft);
    const hasNucleicDesign = draftIncludesNucleicDesign(draft);

    const patch = (updates: Partial<OpenDDEBackboneDesignDraft>) => {
        const nextDraft: OpenDDEBackboneDesignDraft = { ...draft, ...updates, opendde_checkpoint: 'opendde_v2_co', opendde_preserve_original_unk_cif: true };
        onChange(applyOpenDDEBackboneDesignDraft(value, nextDraft));
    };

    const modelNumberFieldFor = (field: PickerField) =>
        field === 'opendde_target_structure_path' ? 'opendde_target_model_number' : 'opendde_motif_model_number';

    const handlePickedTarget = async (field: PickerField, selected: SelectedTarget | null) => {
        setPickerError(null);
        const modelField = modelNumberFieldFor(field);
        if (!selected) {
            setAcquiredDocs((prev) => ({ ...prev, [field]: undefined }));
            patch({ [field]: '', [modelField]: undefined } as Partial<OpenDDEBackboneDesignDraft>);
            return;
        }
        setPickerBusy(true);
        try {
            const acquired = await sourceSession.acquire(selected);
            setAcquiredDocs((prev) => ({ ...prev, [field]: acquired.document }));
            patch({
                [field]: acquired.path,
                [modelField]: acquired.document.source?.modelNumber,
            } as Partial<OpenDDEBackboneDesignDraft>);
            setPickingField(null);
        } catch (err) {
            setPickerError(err instanceof Error ? err.message : String(err));
        } finally {
            setPickerBusy(false);
        }
    };

    const handleStructureImport = (result: StructureToOpenDDEJsonResponse) => {
        patch({
            ...(draft.opendde_design_task === 'unconditional' ? { opendde_design_task: 'binder_design' as const } : {}),
            complex_components: result.complex_components,
            covalent_bonds: result.covalent_bonds,
        });
    };

    const mergeTargetChains = (existingCsv: string, addChains: string[]) => {
        const existing = existingCsv.split(',').map((c) => c.trim()).filter(Boolean);
        return [...new Set([...existing, ...addChains])].join(',');
    };

    const resolvePostMergeInspectorEntities = (chainIds: string[]) => {
        const nextTargetChains = chainIds.length > 0
            ? mergeTargetChains(draft.opendde_target_chains, chainIds)
            : draft.opendde_target_chains;
        const nextDraft: OpenDDEBackboneDesignDraft = { ...draft, opendde_target_chains: nextTargetChains };
        const nextLegend = buildOpenDDEBackboneEntityLegend(nextDraft);
        const firstTarget = nextLegend.find((item) => item.label.startsWith('Target structure') || item.label.startsWith('Target '))?.entity ?? 1;
        const designedEntities = nextLegend
            .filter((item) => !item.label.startsWith('Target ') && !item.label.startsWith('Imported '))
            .map((item) => item.entity);
        const binderEntities = designedEntities.length > 0 ? designedEntities : [Math.max(2, nextLegend.length)];
        const entityForChain = (chainId: string): number => {
            const matched = nextLegend.find((item) => item.label === `Target structure chain ${chainId}`);
            return matched?.entity ?? firstTarget;
        };
        return { nextDraft, nextTargetChains, binderEntities, entityForChain };
    };

    const handleAddSiteConstraintFromInspector = (byChainPositions: Record<string, number[]>, chainIds: string[]) => {
        const { nextTargetChains, binderEntities, entityForChain } = resolvePostMergeInspectorEntities(chainIds);
        const siteSelectors = Object.entries(byChainPositions)
            .filter(([, positions]) => positions.length > 0)
            .map(([chainId, positions]) => ({ entity: entityForChain(chainId), positions }));
        if (siteSelectors.length === 0) return;
        const existingSites = draft.distance_constraint?.site ?? [];
        const existingPairs = draft.distance_constraint?.pair ?? [];
        patch({
            ...(chainIds.length > 0 ? { opendde_target_chains: nextTargetChains } : {}),
            distance_constraint: {
                site: [...existingSites, { source: binderEntities.map((entity) => ({ entity })), site: siteSelectors, max_distance: 8.0 }],
                ...(existingPairs.length > 0 ? { pair: existingPairs } : {}),
            },
        });
    };

    const handleAddTfgEpitopeFromInspector = (byChainPositions: Record<string, number[]>, chainIds: string[]) => {
        const { nextDraft, nextTargetChains, entityForChain } = resolvePostMergeInspectorEntities(chainIds);
        const residues = Object.entries(byChainPositions).flatMap(([chainId, positions]) => {
            const entity = entityForChain(chainId);
            return positions.map((position) => ({ entity, copy: 1, position }));
        });
        if (residues.length === 0) return;
        const existing = draft.constraint ?? {};
        const movableChains = existing.movable_chains && existing.movable_chains.length > 0
            ? existing.movable_chains
            : resolveOpenDDEBackboneDesignedChainIds(nextDraft);
        patch({
            ...(chainIds.length > 0 ? { opendde_target_chains: nextTargetChains } : {}),
            opendde_use_tfg_guidance: true,
            constraint: {
                ...existing,
                ...(movableChains.length > 0 ? { movable_chains: movableChains } : {}),
                epitope: {
                    residues,
                    paratope: existing.epitope?.paratope ?? 'all',
                    min_fraction: existing.epitope?.min_fraction ?? 0.3,
                },
            },
        });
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

            {hasNucleicDesign && (
                <p role="note" className="rounded border border-sky-500/40 bg-sky-950/30 px-3 py-2 text-xs text-sky-200">
                    Nucleic-acid masked backbones (RNA/DNA N) publish native mmCIF outputs directly. Protein UNK-&gt;GLY inverse-folding PDB conversion does not apply to RNA/DNA-only designs.
                </p>
            )}

            <OpenDDEMaskedChainsEditor
                chains={draft.opendde_masked_chains}
                defaultPolymer={draft.opendde_binder_polymer_type}
                onChange={(next) => patch({ opendde_masked_chains: next })}
            />

            {draft.opendde_design_task === 'motif_scaffolding' && (
                <div className="space-y-3">
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                        <label className="block"><span>Motif structure path</span>
                            <div className="mt-1 flex gap-1.5">
                                <input aria-label="Motif structure path" type="text" className="w-full rounded border px-2 py-1" value={draft.opendde_motif_structure_path} onChange={(e) => patch({ opendde_motif_structure_path: e.target.value, opendde_motif_model_number: undefined })} />
                                <button type="button" aria-label="Browse motif structure" className="shrink-0 rounded border px-2 py-1" onClick={() => setBrowsingField('opendde_motif_structure_path')}>Browse</button>
                                <button type="button" aria-label="Pick motif structure source" className="shrink-0 rounded border px-2 py-1" onClick={() => setPickingField((prev) => (prev === 'opendde_motif_structure_path' ? null : 'opendde_motif_structure_path'))}>Pick / RCSB</button>
                            </div>
                        </label>
                        <label className="block"><span>Motif contig</span><input aria-label="Motif contig" type="text" className="mt-1 w-full rounded border px-2 py-1 font-mono" value={draft.opendde_motif_contig} onChange={(e) => patch({ opendde_motif_contig: e.target.value })} /></label>
                    </div>
                    {pickingField === 'opendde_motif_structure_path' && (
                        <div className="rounded border border-slate-700 p-3 space-y-2" data-testid="opendde-motif-structure-picker">
                            <SafeQueryBoundary><TargetAntigenSelector label="Motif structure" onSelect={(selected) => { void handlePickedTarget('opendde_motif_structure_path', selected); }} /></SafeQueryBoundary>
                            {pickerBusy && <p role="status" className="text-xs opacity-75">Preparing managed motif structure...</p>}
                            {pickerError && <p role="alert" className="text-xs text-red-300">{pickerError}</p>}
                        </div>
                    )}
                    <OpenDDEStructureInspector role="motif" path={draft.opendde_motif_structure_path} initialDocument={acquiredDocs.opendde_motif_structure_path} modelNumber={draft.opendde_motif_model_number} onModelNumberChange={(nextModelNumber) => patch({ opendde_motif_model_number: nextModelNumber })} entityLegend={entityLegend} onApplyMotifContig={(contig) => patch({ opendde_motif_contig: contig })} />
                </div>
            )}

            {draft.opendde_design_task === 'binder_design' && (<>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3 rounded border p-3 text-xs">
                    <label className="block"><span>Target structure path</span>
                        <div className="mt-1 flex gap-1.5">
                            <input aria-label="Target structure path" type="text" className="w-full rounded border px-2 py-1" value={draft.opendde_target_structure_path} onChange={(e) => patch({ opendde_target_structure_path: e.target.value, opendde_target_model_number: undefined })} />
                            <button type="button" aria-label="Browse target structure" className="shrink-0 rounded border px-2 py-1" onClick={() => setBrowsingField('opendde_target_structure_path')}>Browse</button>
                            <button type="button" aria-label="Pick target structure source" className="shrink-0 rounded border px-2 py-1" onClick={() => setPickingField((prev) => (prev === 'opendde_target_structure_path' ? null : 'opendde_target_structure_path'))}>Pick / RCSB</button>
                        </div>
                    </label>
                    <label className="block"><span>Target chains</span><input aria-label="Target chains" type="text" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_target_chains} onChange={(e) => patch({ opendde_target_chains: e.target.value })} /></label>
                    <label className="block"><span>Target sequence</span><input aria-label="Target protein sequence" type="text" className="mt-1 w-full rounded border px-2 py-1 font-mono" value={draft.opendde_target_sequence} onChange={(e) => patch({ opendde_target_sequence: e.target.value })} /></label>
                    <label className="block"><span>Target ligand SMILES</span><input aria-label="Target ligand SMILES" type="text" className="mt-1 w-full rounded border px-2 py-1 font-mono" value={draft.opendde_target_ligand_smiles} onChange={(e) => patch({ opendde_target_ligand_smiles: e.target.value })} /></label>
                    <label className="block"><span>Target ligand CCD</span><input aria-label="Target ligand CCD" type="text" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_target_ligand_ccd} onChange={(e) => patch({ opendde_target_ligand_ccd: e.target.value })} /></label>
                    <label className="block"><span>Target ligand file (SDF/MOL/PDB)</span>
                        <div className="mt-1 flex gap-1.5">
                            <input aria-label="Target ligand file" type="text" className="w-full rounded border px-2 py-1" value={draft.opendde_target_ligand_sdf} onChange={(e) => patch({ opendde_target_ligand_sdf: e.target.value })} />
                            <button type="button" aria-label="Browse target ligand file" className="shrink-0 rounded border px-2 py-1" onClick={() => setBrowsingField('opendde_target_ligand_sdf')}>Browse</button>
                        </div>
                    </label>
                    <label className="block"><span>Target ion</span><input aria-label="Target ion" type="text" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_target_ion} onChange={(e) => patch({ opendde_target_ion: e.target.value })} /></label>
                    <label className="block"><span>Target DNA</span><input aria-label="Target DNA sequence" type="text" className="mt-1 w-full rounded border px-2 py-1 font-mono" value={draft.opendde_target_dna_sequence} onChange={(e) => patch({ opendde_target_dna_sequence: e.target.value })} /></label>
                    <label className="block"><span>Target RNA</span><input aria-label="Target RNA sequence" type="text" className="mt-1 w-full rounded border px-2 py-1 font-mono" value={draft.opendde_target_rna_sequence} onChange={(e) => patch({ opendde_target_rna_sequence: e.target.value })} /></label>
                </div>
                {pickingField === 'opendde_target_structure_path' && (
                    <div className="rounded border border-slate-700 p-3 space-y-2" data-testid="opendde-target-structure-picker">
                        <SafeQueryBoundary><TargetAntigenSelector label="Target structure" onSelect={(selected) => { void handlePickedTarget('opendde_target_structure_path', selected); }} /></SafeQueryBoundary>
                        {pickerBusy && <p role="status" className="text-xs opacity-75">Preparing managed target structure...</p>}
                        {pickerError && <p role="alert" className="text-xs text-red-300">{pickerError}</p>}
                    </div>
                )}
                <OpenDDEStructureInspector role="target" path={draft.opendde_target_structure_path} initialDocument={acquiredDocs.opendde_target_structure_path} modelNumber={draft.opendde_target_model_number} onModelNumberChange={(nextModelNumber) => patch({ opendde_target_model_number: nextModelNumber })} entityLegend={entityLegend} currentTargetChains={draft.opendde_target_chains} onAddTargetChains={(chainsCsv) => patch({ opendde_target_chains: chainsCsv })} onAddDistanceSiteConstraint={handleAddSiteConstraintFromInspector} onAddTfgEpitopeConstraint={handleAddTfgEpitopeFromInspector} />
            </>)}

            <OpenDDEStructureImportSection onImportStructure={handleStructureImport} />
            {draft.complex_components && draft.complex_components.length > 0 && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-emerald-500/40 bg-emerald-950/25 px-3 py-2 text-xs text-emerald-200" data-testid="opendde-imported-entities-summary">
                    <span>Imported target chemistry: {draft.complex_components.length} complex component(s) and {draft.covalent_bonds?.length ?? 0} covalent bond(s).</span>
                    <button type="button" className="rounded border border-emerald-500/50 px-2 py-0.5 text-[11px] hover:bg-emerald-900/40" onClick={() => patch({ complex_components: undefined, covalent_bonds: undefined })}>Clear imported entities</button>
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
                    <label className="block"><span>LayerNorm</span><select aria-label="OpenDDE LayerNorm backend" className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_layernorm_type} onChange={(e) => patch({ opendde_layernorm_type: e.target.value as OpenDDELayerNormType })}><option value="torch">torch</option><option value="fast_layernorm">fast_layernorm</option></select></label>
                    <label className="block"><span>CP GPUs</span><input aria-label="Context parallel GPUs" type="number" min={1} max={8} className="mt-1 w-full rounded border px-2 py-1" value={draft.opendde_cp_size} onChange={(e) => patch({ opendde_cp_size: Number(e.target.value) || 1 })} /></label>
                    <label className="inline-flex items-center gap-2"><input type="checkbox" checked={draft.opendde_low_memory} onChange={(e) => patch({ opendde_low_memory: e.target.checked })} /><span>Low-memory</span></label>
                    <label className="inline-flex items-center gap-2"><input type="checkbox" checked={draft.opendde_enable_tf32} onChange={(e) => patch({ opendde_enable_tf32: e.target.checked })} /><span>TF32</span></label>
                    <label className="inline-flex items-center gap-2"><input type="checkbox" checked={draft.opendde_deterministic} onChange={(e) => patch({ opendde_deterministic: e.target.checked })} /><span>Deterministic</span></label>
                    <label className="inline-flex items-center gap-2"><input type="checkbox" checked={draft.opendde_enable_cache} onChange={(e) => patch({ opendde_enable_cache: e.target.checked })} /><span>Cache</span></label>
                    <label className="inline-flex items-center gap-2"><input type="checkbox" checked={draft.opendde_enable_fusion} onChange={(e) => patch({ opendde_enable_fusion: e.target.checked })} /><span>Fusion</span></label>
                    <label className="inline-flex items-center gap-2"><input type="checkbox" checked={draft.opendde_need_atom_confidence} onChange={(e) => patch({ opendde_need_atom_confidence: e.target.checked })} /><span>Atom confidence</span></label>
                    <label className="inline-flex items-center gap-2"><input type="checkbox" aria-label="OpenDDE use supplied templates" checked={draft.opendde_use_template} onChange={(e) => patch({ opendde_use_template: e.target.checked })} /><span>Use supplied templates</span></label>
                    <label className="inline-flex items-center gap-2"><input type="checkbox" aria-label="OpenDDE use supplied RNA MSA" checked={draft.opendde_use_rna_msa} onChange={(e) => patch({ opendde_use_rna_msa: e.target.checked })} /><span>Use supplied RNA MSA</span></label>
                </div>
            </details>

            <div className="rounded border border-slate-700/60 bg-slate-900/30 px-3 py-2 text-xs" data-testid="opendde-backbone-entity-legend">
                <span className="font-medium">Constraint entity index legend (1-based): </span>
                <span className="opacity-85">
                    {entityLegend.map((item) => `Entity ${item.entity}: ${item.label}`).join(' | ')}
                </span>
            </div>

            <OpenDDEDistanceConstraintsSection
                componentCount={entityLegend.length}
                distanceConstraint={draft.distance_constraint}
                onDistanceConstraintChange={(next) => patch({ distance_constraint: next })}
            />

            <OpenDDETfgGuidanceSection
                settings={draft}
                onSettingsChange={(nextSettings) => patch({ ...nextSettings, opendde_checkpoint: 'opendde_v2_co' })}
                componentCount={entityLegend.length}
                tfgConstraint={draft.constraint}
                onTfgConstraintChange={(next) => patch({ constraint: next })}
            />

            {errors.length > 0 && (
                <div role="alert" className="space-y-1 rounded border border-red-500/40 bg-red-500/10 p-2 text-xs text-red-300">
                    {errors.map((err) => <p key={err}>{err}</p>)}
                </div>
            )}

            {browsingField && (
                <SafeQueryBoundary>
                    <FileBrowser
                        title={BROWSE_CONFIG[browsingField].title}
                        accept={BROWSE_CONFIG[browsingField].accept}
                        onSelect={(selectedPath) => {
                            const modelReset = browsingField === 'opendde_target_structure_path'
                                ? { opendde_target_model_number: undefined }
                                : browsingField === 'opendde_motif_structure_path'
                                    ? { opendde_motif_model_number: undefined }
                                    : {};
                            patch({ [browsingField]: selectedPath, ...modelReset } as Partial<OpenDDEBackboneDesignDraft>);
                            setBrowsingField(null);
                        }}
                        onCancel={() => setBrowsingField(null)}
                    />
                </SafeQueryBoundary>
            )}
        </section>
    );
}
