import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { useMutation, useQuery } from '@tanstack/react-query';
import StructuralParts from './StructuralParts';
import { Play, Layers, ChevronDown, ChevronRight, Download } from 'lucide-react';
import type { Job } from '../../lib/api';
import { Button } from '../../components/ui/Button';
import MolstarViewer from '../../components/MolstarViewer';
import type { StructureResidueColorTrack } from '../../structureViewer/contracts/scenePresentation';
import {
    MAX_CROSS_ANALYSIS_JOBS,
    MAX_SURFACE_ANALYSIS_JOBS,
    downloadTsv,
    getStructuralCrossAlignedCifUrl,
    getStructuralCrossAnalysis,
    getStructuralSurface,
    startStructuralBatch,
    startStructuralCrossAnalysis,
    startStructuralSurface,
    type InterfaceComplementaritySummary,
    type MsaConservationProjection,
    type ProjectAnalyticsConfig,
} from './projectAnalyticsApi';

export type MolColorMode = 'uniform' | 'esp' | 'shift' | 'rmsf' | 'conservation' | 'jsd' | 'contact_diff';

interface StructuralSurfaceTabProps {
    jobs: readonly Job[];
    focusDesignId?: string;
    config: ProjectAnalyticsConfig;
    cohortRunId: string | null;
    initialCrossRunId?: string | null;
    initialSurfaceRunId?: string | null;
    onSelectCrossRun?: (runId: string) => void;
    onSelectSurfaceRun?: (runId: string) => void;
    msaProjection: MsaConservationProjection | null;
    focusedResidueRange: [number, number] | null;
    onFocusResidueRange: (range: [number, number] | null) => void;
    requestedColorMode?: MolColorMode | null;
    onRequestedColorModeApplied?: () => void;
    onAnalysisRunReady?: (runRef: { runId: string; toolId: string; ids:string[]; title: string }) => void;
}

const MEDOID_PALETTE = ['#54d8a2', '#ffb84a', '#83a7ff', '#b28cff', '#ff6b78', '#22d3ee'];

function scalarToDivergingHex(val: number, maxAbs: number): string {
    const t = Math.max(-1, Math.min(1, val / Math.max(1e-6, maxAbs)));
    if (t < 0) {
        const k = Math.round(255 * (1 + t));
        return `#ff${k.toString(16).padStart(2, '0')}${k.toString(16).padStart(2, '0')}`;
    }
    const k = Math.round(255 * (1 - t));
    return `#${k.toString(16).padStart(2, '0')}${k.toString(16).padStart(2, '0')}ff`;
}

function scalarToHeatHex(val: number, maxVal: number): string {
    const t = Math.max(0, Math.min(1, val / Math.max(1e-6, maxVal)));
    const r = Math.round(70 + t * 185);
    const g = Math.round(130 + (1 - Math.abs(t - 0.5) * 2) * 90);
    const b = Math.round(240 * (1 - t));
    return `#${r.toString(16).padStart(2, '0')}${g.toString(16).padStart(2, '0')}${b.toString(16).padStart(2, '0')}`;
}

function addResidueColor(map: Record<string, string>, chain: string, canonPos: number, offset: number, hex: string): void {
    const cropPos = offset > 1 ? canonPos - (offset - 1) : canonPos;
    map[`${chain}:${cropPos}`] = hex;
    map[String(cropPos)] = hex;
    if (cropPos !== canonPos) {
        map[`${chain}:${canonPos}`] = hex;
        map[String(canonPos)] = hex;
    }
}

function contactPolarityBadge(polarity: string | null | undefined): { label: string; className: string } {
    switch (polarity) {
        case 'ancestral_retained':
            return { label: 'Ancestral retained', className: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300' };
        case 'derived_a':
            return { label: 'Derived A', className: 'border-sky-500/40 bg-sky-500/15 text-sky-300' };
        case 'derived_b':
            return { label: 'Derived B', className: 'border-amber-500/40 bg-amber-500/15 text-amber-300' };
        case 'divergent_both':
            return { label: 'Divergent both', className: 'border-rose-500/40 bg-rose-500/15 text-rose-300' };
        default:
            return { label: 'No outgroup', className: 'border-border-primary bg-surface-tertiary text-content-muted' };
    }
}

function isMonomerComplementarity(item: InterfaceComplementaritySummary): boolean {
    return item.status === 'monomer'
        || item.status === 'no_interface'
        || item.n_interface_pairs === 0
        || item.pearson_r == null;
}

export function StructuralSurfaceTab({
    jobs,
    focusDesignId,
    config,
    cohortRunId,
    initialCrossRunId = null,
    initialSurfaceRunId = null,
    onSelectCrossRun,
    onSelectSurfaceRun,
    msaProjection,
    focusedResidueRange,
    onFocusResidueRange,
    requestedColorMode,
    onRequestedColorModeApplied,
    onAnalysisRunReady,
}: StructuralSurfaceTabProps) {
    const [crossRunId, setCrossRunId] = useState<string | null>(initialCrossRunId);
    const [surfaceRunId, setSurfaceRunId] = useState<string | null>(initialSurfaceRunId);

    useEffect(() => {
        setCrossRunId(initialCrossRunId);
    }, [initialCrossRunId]);

    useEffect(() => {
        setSurfaceRunId(initialSurfaceRunId);
    }, [initialSurfaceRunId]);
    const [reference,setReference]=useState('');
    const [anchorChain, setAnchorChain] = useState('A');
    const [receptorChain, setReceptorChain] = useState('A');
    const [partnerChain, setPartnerChain] = useState('B');
    const [colorMode, setColorMode] = useState<MolColorMode>('esp');
    const [showSurface, setShowSurface] = useState(true);
    const [hiddenJobIds, setHiddenJobIds] = useState<Set<string>>(() => new Set());
    const [selectedPairKey, setSelectedPairKey] = useState<string | null>(null);

    // R2 + R3-structural controls
    const [paralogPanelOpen, setParalogPanelOpen] = useState(true);
    const [computeContactPersistence, setComputeContactPersistence] = useState(false);
    const [contactCutoff, setContactCutoff] = useState('4.5');
    const [paralogJobA, setParalogJobA] = useState('');
    const [paralogJobB, setParalogJobB] = useState('');
    const [paralogOutgroupJob, setParalogOutgroupJob] = useState('');

    // R5 controls
    const [computeInterfaceComplementarity, setComputeInterfaceComplementarity] = useState(false);
    const [interfaceCutoff, setInterfaceCutoff] = useState('6.0');

    useEffect(() => {
        if (!requestedColorMode) return;
        setColorMode(requestedColorMode);
        onRequestedColorModeApplied?.();
    }, [requestedColorMode, onRequestedColorModeApplied]);

    const jobIds = useMemo(() => jobs.map((j) => j.id), [jobs]);
    const jobNameMap = useMemo(() => new Map(jobs.map((j) => [j.id, j.name])), [jobs]);
    const refOffset = config.reference_offset || 1;

    const hasValidParalogPair = Boolean(paralogJobA && paralogJobB && paralogJobA !== paralogJobB);

    const [progress,setProgress]=useState('');
    async function submitParts(payload:Record<string,unknown>, kind:'cross'|'surface', display:(id:string)=>void) {
        const cross = kind==='cross';
        const limit = cross ? MAX_CROSS_ANALYSIS_JOBS : MAX_SURFACE_ANALYSIS_JOBS;
        const title = cross ? 'Structural Cross-Analysis' : 'Surface SASA & Screened ESP';
        const toolId = cross ? 'structural_cross_analysis_v1' : 'structural_surface_v1';
        setProgress('Submitting selection…');
        try {
            const parts = jobIds.length > limit ? await startStructuralBatch(kind,payload)
                : [{...await (cross ? startStructuralCrossAnalysis : startStructuralSurface)(payload), job_ids:[...jobIds]}];
            display(parts[0].run_id);
            parts.forEach((part,index)=>onAnalysisRunReady?.({
                runId:part.run_id, toolId, ids:part.job_ids,
                title:`${config.title || 'Project'} · ${title}${parts.length>1?` · part ${index+1}/${parts.length}`:''}`,
            }));
            setProgress(`${jobIds.length} runs · ${parts.length} ${parts.length===1?'part':'parts'} submitted. You can leave this page.`);
        } catch (error) {
            setProgress('Submission not confirmed. Check project activity before retrying.');
            throw error;
        }
    }
    const crossStart = useMutation({
        mutationFn: async () => {
            const shouldComputeContacts = computeContactPersistence || hasValidParalogPair;
            const parsedCutoff = Number(contactCutoff);
            const payload: Record<string, unknown> = {
                job_ids: jobIds,
                reference_job_id: jobIds.includes(reference)?reference:jobIds[0],
                anchor_chain: anchorChain,
                cohort_run_id: cohortRunId,
                reference_label: config.reference_label,
                reference_numbering_offset: config.reference_offset,
                rigid_core_plddt_cutoff: config.rigid_core_plddt_cutoff,
                subdomains: config.subdomains,
                exclude_ranges: config.exclude_ranges,
                pocket_pairs: config.pocket_pairs,
                residue_crosswalk: Object.keys(config.residue_crosswalk ?? {}).length > 0 ? config.residue_crosswalk : undefined,
            };
            if (shouldComputeContacts) {
                payload.compute_contact_persistence = true;
                payload.contact_distance_cutoff_angstrom = Number.isFinite(parsedCutoff) && parsedCutoff > 0 ? parsedCutoff : 4.5;
                payload.receptor_chain = receptorChain.trim() || anchorChain;
                payload.partner_chain = partnerChain.trim() || null;
            }
            if (hasValidParalogPair) {
                payload.paralog_diff_pair = {
                    job_a_id: paralogJobA,
                    job_b_id: paralogJobB,
                    outgroup_job_id: paralogOutgroupJob || null,
                    receptor_chain: receptorChain.trim() || anchorChain,
                    partner_chain: partnerChain.trim() || null,
                };
            }
            return submitParts(payload, 'cross', setCrossRunId);
        },
    });

    const surfaceStart = useMutation({
        mutationFn: async () => {
            const parsedIfaceCutoff = Number(interfaceCutoff);
            const payload: Record<string, unknown> = {
                job_ids: jobIds,
                reference_job_id: jobIds.includes(reference)?reference:jobIds[0],
                anchor_chain: anchorChain,
                cross_analysis_run_id: jobIds.length<=MAX_CROSS_ANALYSIS_JOBS ? crossRunId : null,
                cohort_run_id: cohortRunId,
                reference_label: config.reference_label,
                reference_numbering_offset: config.reference_offset,
                subdomains: config.subdomains,
                residue_crosswalk: Object.keys(config.residue_crosswalk ?? {}).length > 0 ? config.residue_crosswalk : undefined,
            };
            if (computeInterfaceComplementarity) {
                payload.compute_interface_complementarity = true;
                payload.receptor_chain = receptorChain.trim() || anchorChain;
                payload.partner_chain = partnerChain.trim() || null;
                payload.interface_distance_cutoff_angstrom = Number.isFinite(parsedIfaceCutoff) && parsedIfaceCutoff > 0 ? parsedIfaceCutoff : 6.0;
            }
            return submitParts(payload, 'surface', setSurfaceRunId);
        },
    });

    const crossQuery = useQuery({
        queryKey: ['structural-cross-analysis', crossRunId],
        enabled: Boolean(crossRunId),
        queryFn: ({ signal }) => getStructuralCrossAnalysis(crossRunId!, signal),
        refetchInterval: (q) => {
            const st = q.state.data?.status;
            return st && ['completed', 'failed', 'cancelled'].includes(st) ? false : 2000;
        },
    });

    const surfaceQuery = useQuery({
        queryKey: ['structural-surface', surfaceRunId],
        enabled: Boolean(surfaceRunId),
        queryFn: ({ signal }) => getStructuralSurface(surfaceRunId!, signal),
        refetchInterval: (q) => {
            const st = q.state.data?.status;
            return st && ['completed', 'failed', 'cancelled'].includes(st) ? false : 2000;
        },
    });

    const crossData = crossQuery.data?.status === 'completed' ? crossQuery.data : null;
    const surfaceData = surfaceQuery.data?.status === 'completed' ? surfaceQuery.data : null;

    const ensembles = useMemo(() => crossData?.jobs ?? [], [crossData]);
    const pairComparisons = useMemo(() => crossData?.pairwise_comparisons ?? [], [crossData]);
    const pocketWidths = useMemo(() => crossData?.pocket_widths ?? [], [crossData]);
    const paralogDiff = crossData?.paralog_diff ?? null;
    const surfaceJobs = useMemo(() => {
        const rows=surfaceData?.jobs ?? [];
        return focusDesignId ? [...rows].sort((a,b)=>Number(b.design_id===focusDesignId)-Number(a.design_id===focusDesignId)) : rows;
    }, [surfaceData,focusDesignId]);
    const chargeDiffs = useMemo(() => surfaceData?.pairwise_charge_diffs ?? [], [surfaceData]);
    const interfaceComplementarity = useMemo(() => surfaceData?.interface_complementarity ?? [], [surfaceData]);
    const surfaceOnlyReopen = Boolean(surfaceRunId && !crossRunId && jobIds.length === 0);

    const visibleEnsembles = ensembles.slice(0, 6);
    const primaryEnsemble = visibleEnsembles[0];
    const primaryJobId = primaryEnsemble?.job_id ?? surfaceJobs[0]?.job_id ?? null;

    const overlayStructures = useMemo(
        () => visibleEnsembles.slice(1).map((ens, idx) => ({
            id: ens.job_id,
            structureUrl: ens.aligned_cif_url || getStructuralCrossAlignedCifUrl(crossRunId!, ens.job_id),
            format: 'cif' as const,
            label: ens.job_name || jobNameMap.get(ens.job_id) || ens.job_id,
            colorHex: MEDOID_PALETTE[(idx + 1) % MEDOID_PALETTE.length],
        })),
        [visibleEnsembles, crossRunId, jobNameMap],
    );

    const hiddenDocumentIds = useMemo(() => {
        const out: string[] = [];
        if (primaryEnsemble && hiddenJobIds.has(primaryEnsemble.job_id)) out.push('primary');
        for (const ens of visibleEnsembles.slice(1)) {
            if (hiddenJobIds.has(ens.job_id)) out.push(`overlay:${ens.job_id}`);
        }
        return out;
    }, [hiddenJobIds, primaryEnsemble, visibleEnsembles]);

    const selectedPair = useMemo(
        () => pairComparisons.find((p) => `${p.job_a_id}::${p.job_b_id}` === selectedPairKey) ?? pairComparisons[0] ?? null,
        [pairComparisons, selectedPairKey],
    );

    const residueColorTrack = useMemo<StructureResidueColorTrack | null>(() => {
        if (colorMode === 'uniform') return null;
        const map: Record<string, string> = {};
        if (colorMode === 'esp' && surfaceData && primaryJobId) {
            for (const row of surfaceData.residue_surface) {
                const val = row.per_job_esp_kTe[primaryJobId];
                if (typeof val === 'number' && Number.isFinite(val)) {
                    addResidueColor(map, anchorChain, row.canonical_pos, refOffset, scalarToDivergingHex(val, 1.0));
                }
            }
            return Object.keys(map).length > 0 ? { trackId: `esp:${primaryJobId}`, colorByResidueKey: map, polymerOnly: true } : null;
        }
        if (colorMode === 'rmsf' && crossData && primaryJobId) {
            for (const row of crossData.residue_rmsf) {
                const val = row.per_job_rmsf[primaryJobId];
                if (typeof val === 'number' && Number.isFinite(val)) {
                    addResidueColor(map, anchorChain, row.canonical_pos, refOffset, scalarToHeatHex(val, 4.0));
                }
            }
            return Object.keys(map).length > 0 ? { trackId: `rmsf:${primaryJobId}`, colorByResidueKey: map, polymerOnly: true } : null;
        }
        if (colorMode === 'shift' && selectedPair) {
            for (const pk of selectedPair.shift_peaks) {
                const hex = scalarToHeatHex(pk.max_shift_angstrom, 6.0);
                for (let p = pk.start_pos; p <= pk.end_pos; p += 1) {
                    addResidueColor(map, anchorChain, p, refOffset, hex);
                }
            }
            return Object.keys(map).length > 0
                ? { trackId: `shift:${selectedPair.job_a_id}:${selectedPair.job_b_id}`, colorByResidueKey: map, polymerOnly: true }
                : null;
        }
        if (colorMode === 'conservation' && msaProjection) {
            for (const pt of msaProjection.tracks) {
                if (pt.conservation_entropy !== null && Number.isFinite(pt.conservation_entropy)) {
                    addResidueColor(map, anchorChain, pt.aligned_pos, refOffset, scalarToHeatHex(pt.conservation_entropy, 1.0));
                }
            }
            return Object.keys(map).length > 0 ? { trackId: `msa:${msaProjection.receipt_id}`, colorByResidueKey: map, polymerOnly: true } : null;
        }
        if (colorMode === 'jsd' && msaProjection?.clade_contrast?.molstar_jsd_values) {
            for (const [posKey, val] of Object.entries(msaProjection.clade_contrast.molstar_jsd_values)) {
                const pos = Number(posKey);
                if (Number.isFinite(pos) && typeof val === 'number' && Number.isFinite(val)) {
                    addResidueColor(map, anchorChain, pos, refOffset, scalarToHeatHex(val, 1.0));
                }
            }
            return Object.keys(map).length > 0 ? { trackId: `jsd:${msaProjection.receipt_id}`, colorByResidueKey: map, polymerOnly: true } : null;
        }
        if (colorMode === 'contact_diff' && paralogDiff?.molstar_diff_values) {
            for (const [posKey, val] of Object.entries(paralogDiff.molstar_diff_values)) {
                const pos = Number(posKey);
                if (Number.isFinite(pos) && typeof val === 'number' && Number.isFinite(val)) {
                    addResidueColor(map, anchorChain, pos, refOffset, scalarToDivergingHex(val, 1.0));
                }
            }
            return Object.keys(map).length > 0 ? { trackId: `contact-diff:${crossRunId ?? 'run'}`, colorByResidueKey: map, polymerOnly: true } : null;
        }
        return null;
    }, [anchorChain, colorMode, crossData, crossRunId, msaProjection, paralogDiff, primaryJobId, refOffset, selectedPair, surfaceData]);

    const selections = useMemo(() => {
        if (!focusedResidueRange) return undefined;
        const startCrop = refOffset > 1 ? Math.max(1, focusedResidueRange[0] - (refOffset - 1)) : focusedResidueRange[0];
        const endCrop = refOffset > 1 ? Math.max(startCrop, focusedResidueRange[1] - (refOffset - 1)) : focusedResidueRange[1];
        return [{
            chain_id: anchorChain,
            start_residue_number: startCrop,
            end_residue_number: endCrop,
            color: { r: 255, g: 184, b: 74 },
            focus: true,
        }];
    }, [anchorChain, focusedResidueRange, refOffset]);

    const toggleJobVisibility = (jobId: string) => {
        setHiddenJobIds((prev) => {
            const next = new Set(prev);
            if (next.has(jobId)) next.delete(jobId);
            else next.add(jobId);
            return next;
        });
    };

    const subdomainNames = useMemo(() => config.subdomains.map((s) => s.name), [config.subdomains]);

    return (
        <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border-primary bg-surface-secondary p-3 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                    {!surfaceOnlyReopen && <>
                    <span className="font-bold text-content-primary">Structure settings</span>
                    <label className="flex items-center gap-1">
                        <span className="text-content-muted">Anchor chain</span>
                        <input
                            aria-label="Anchor chain"
                            value={anchorChain}
                            onChange={(e) => setAnchorChain(e.target.value.trim() || 'A')}
                            className="w-12 rounded border border-border-primary bg-surface-tertiary px-1.5 py-1 text-center font-mono text-xs text-content-primary"
                        />
                    </label>
                    <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-border-primary bg-surface px-2.5 py-1 text-content-primary">
                        <input
                            type="checkbox"
                            aria-label="Interface ESP complementarity"
                            checked={computeInterfaceComplementarity}
                            onChange={(e) => setComputeInterfaceComplementarity(e.target.checked)}
                        />
                        <span>Interface ESP complementarity</span>
                    </label>
                    {computeInterfaceComplementarity && (
                        <label className="flex items-center gap-1">
                            <span className="text-content-muted">Interface cutoff (Å)</span>
                            <input
                                type="number"
                                step="0.5"
                                min="2"
                                aria-label="Interface distance cutoff"
                                value={interfaceCutoff}
                                onChange={(e) => setInterfaceCutoff(e.target.value)}
                                className="w-16 rounded border border-border-primary bg-surface-tertiary px-1.5 py-1 text-center font-mono text-xs text-content-primary"
                            />
                        </label>
                    )}
                    <span className="rounded-full border border-border-primary bg-surface px-2.5 py-0.5 font-mono text-content-muted">
                        3D comparison: {crossQuery.data?.status ?? (crossRunId?'loading':'none selected')}
                    </span>
                    </>}
                    <span className="rounded-full border border-border-primary bg-surface px-2.5 py-0.5 font-mono text-content-muted">
                        Surface ESP: {surfaceQuery.data?.status ?? (surfaceRunId?'loading':'none selected')}
                    </span>
                </div>
                {crossRunId && <StructuralParts runId={crossRunId} open={onSelectCrossRun ?? setCrossRunId}/>}
                {surfaceRunId && <StructuralParts runId={surfaceRunId} open={onSelectSurfaceRun ?? setSurfaceRunId}/>}
                <div className="flex flex-wrap items-center gap-2">
                    {jobIds.length>0 && <><label className="text-xs">Reference <select className="max-w-72 bg-surface-secondary" value={jobIds.includes(reference)?reference:jobIds[0]??''} onChange={e=>setReference(e.target.value)}>{jobs.map(j=><option key={j.id} value={j.id}>{j.name}</option>)}</select></label>
                    <span className="text-xs">{jobIds.length>24?'Reference versus each':'All pairs'}</span>
                    <Button size="sm" disabled={crossStart.isPending || surfaceStart.isPending || !jobIds.length || (hasValidParalogPair && jobIds.length > MAX_CROSS_ANALYSIS_JOBS)} onClick={() => crossStart.mutate()}>
                        <Play className="h-3.5 w-3.5" /> Run Medoids, RMSF &amp; Hinge ({jobIds.length})
                    </Button>
                    <Button size="sm" variant="secondary" disabled={surfaceStart.isPending || crossStart.isPending || !jobIds.length} onClick={() => surfaceStart.mutate()}>
                        <Layers className="h-3.5 w-3.5" /> Run Surface SASA &amp; ESP ({jobIds.length})
                    </Button></>}
                    {crossData && ensembles.length > 0 && (
                        <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => {
                                downloadTsv(
                                    `structural_cross_${crossRunId?.slice(0, 8) ?? 'run'}.tsv`,
                                    ['job_id', 'job_name', 'n_models', 'within_rmsd_median_A', 'mean_rmsf_A', 'peak_rmsf_A'],
                                    ensembles.map((e) => [
                                        e.job_id,
                                        e.job_name,
                                        e.n_models,
                                        e.within_rmsd_summary?.median ?? '',
                                        e.mean_rmsf_angstrom ?? '',
                                        e.peak_rmsf_angstrom ?? '',
                                    ]),
                                );
                            }}
                        >
                            <Download className="h-3.5 w-3.5" /> Cross TSV
                        </Button>
                    )}
                    {surfaceData && surfaceJobs.length > 0 && (
                        <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => {
                                downloadTsv(
                                    `structural_surface_${surfaceRunId?.slice(0, 8) ?? 'run'}.tsv`,
                                    ['job_id', 'design_id', 'job_name', 'exposed_net_charge', 'total_net_charge', 'mean_esp_kTe', 'sasa_A2', 'dipole_D', 'salt_bridges'],
                                    surfaceJobs.map((s) => [
                                        s.job_id,
                                        s.design_id,
                                        s.job_name,
                                        s.whole_domain?.exposed_net_charge ?? '',
                                        s.whole_domain?.total_net_charge ?? '',
                                        s.whole_domain?.mean_esp_kTe ?? '',
                                        s.whole_domain?.sasa ?? '',
                                        s.dipole_magnitude_debye ?? '',
                                        s.salt_bridge_count ?? '',
                                    ]),
                                );
                            }}
                        >
                            <Download className="h-3.5 w-3.5" /> Surface TSV
                        </Button>
                    )}
                </div>
            </div>
            {(crossStart.error||surfaceStart.error||crossQuery.error||surfaceQuery.error) && <p role="alert">{String(crossStart.error||surfaceStart.error||crossQuery.error||surfaceQuery.error)}</p>}
            {[crossQuery.data,surfaceQuery.data].map(run=>run?.status==='failed' && <p key={run.run_id} role="alert" className="text-error">
                {run.error_message?.trim().split('\n').pop() || 'Analysis failed'}
            </p>)}
            {progress && <p role="status">{progress}</p>}
            {(jobIds.length > MAX_CROSS_ANALYSIS_JOBS || crossData?.pairwise_mode === 'reference_vs_each' || surfaceData?.pairwise_mode === 'reference_vs_each') && (
                <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                    {jobIds.length > MAX_CROSS_ANALYSIS_JOBS && (
                        <span>
                            {jobIds.length} runs are currently scoped. Large selections run in separate parts (up to {MAX_CROSS_ANALYSIS_JOBS} cross or {MAX_SURFACE_ANALYSIS_JOBS} surface jobs each), with one shared reference. The server queues all parts together. Each part has its own results; this is not an all-pairs matrix. Choose a single part for a paralog diff.{' '}
                        </span>
                    )}
                    {(crossData?.pairwise_mode === 'reference_vs_each' || surfaceData?.pairwise_mode === 'reference_vs_each') && (
                        <span>
                            Large-cohort mode active (&gt;24 jobs): pairwise comparisons are anchored against the reference structure (O(N)) while all per-job surface/subdomain metrics and Parquet artifacts cover every job.
                        </span>
                    )}
                </div>
            )}

            <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
                {!surfaceOnlyReopen && (
                <section className="min-w-0 space-y-3 rounded-xl border border-border-primary bg-surface-secondary p-4 xl:col-span-5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="min-w-0">
                            <h2 className="text-sm font-bold text-content-primary">Aligned 3D Medoid Superposition (Mol*)</h2>
                            <p className="text-xs text-content-muted">Select a structure to inspect its overlay</p>
                        </div>
                        <label className="inline-flex cursor-pointer items-center gap-1.5 text-xs font-semibold text-content-primary">
                            <input type="checkbox" checked={showSurface} onChange={(e) => setShowSurface(e.target.checked)} />
                            Molecular Surface
                        </label>
                    </div>

                    <div className="flex flex-wrap gap-1.5 text-xs">
                        {([
                            ['esp', 'Screened ESP (kT/e)'],
                            ['shift', 'Per-Res Cα Shift'],
                            ['rmsf', 'Within-Ens RMSF'],
                            ['conservation', 'MSA Conservation'],
                            ['jsd', 'Clade JSD (SDP)'],
                            ['contact_diff', 'Contact Diff'],
                            ['uniform', 'Per-Medoid Color'],
                        ] as const).map(([mode, label]) => (
                            <button
                                key={mode}
                                type="button"
                                onClick={() => setColorMode(mode)}
                                className={`rounded-lg border px-2.5 py-1 font-semibold transition ${
                                    colorMode === mode
                                        ? 'border-accent bg-accent/15 text-accent'
                                        : 'border-border-primary bg-surface text-content-muted hover:text-content-primary'
                                }`}
                            >
                                {label}
                            </button>
                        ))}
                    </div>

                    <div className="overflow-hidden rounded-lg border border-border-primary">
                        <MolstarViewer
                            structureUrl={primaryEnsemble && crossRunId
                                ? (primaryEnsemble.aligned_cif_url || getStructuralCrossAlignedCifUrl(crossRunId, primaryEnsemble.job_id))
                                : undefined}
                            format="cif"
                            height={380}
                            overlayStructures={overlayStructures}
                            hiddenDocumentIds={hiddenDocumentIds}
                            showMolecularSurface={showSurface}
                            surfaceOpacity={0.62}
                            residueColorTrack={residueColorTrack}
                            selections={selections}
                        />
                    </div>

                    {visibleEnsembles.length > 0 && (
                        <div className="grid grid-cols-2 gap-1.5 text-xs">
                            {visibleEnsembles.map((ens, idx) => {
                                const visible = !hiddenJobIds.has(ens.job_id);
                                return (
                                    <button
                                        key={ens.job_id}
                                        type="button"
                                        onClick={() => toggleJobVisibility(ens.job_id)}
                                        className={`flex min-w-0 items-center justify-between gap-2 rounded-lg border px-2.5 py-1.5 text-left ${
                                            visible
                                                ? 'border-accent/50 bg-surface text-content-primary'
                                                : 'border-border-primary bg-surface text-content-muted opacity-55'
                                        }`}
                                    >
                                        <span className="flex min-w-0 items-center gap-1.5">
                                            <span className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ backgroundColor: MEDOID_PALETTE[idx % MEDOID_PALETTE.length] }} />
                                            <span className="truncate font-medium">{ens.job_name || ens.job_id}</span>
                                        </span>
                                        <span className="shrink-0 font-mono text-[11px] text-content-muted">
                                            {ens.within_rmsd_summary?.mean != null ? `${ens.within_rmsd_summary.mean.toFixed(2)}Å` : `${ens.helix_spans.length}H`}
                                        </span>
                                    </button>
                                );
                            })}
                        </div>
                    )}
                </section>
                )}

                <div className={`min-w-0 space-y-4 ${surfaceOnlyReopen ? 'xl:col-span-12' : 'xl:col-span-7'}`}>
                    {!surfaceOnlyReopen && (
                    <>
                    <section className="min-w-0 space-y-2 rounded-xl border border-border-primary bg-surface-secondary p-4">
                        <h2 className="text-sm font-bold text-content-primary">
                            Rigid-Core, Multi-Segment Subdomain RMSD &amp; Hinge Matrix
                        </h2>
                        {pairComparisons.length === 0 ? (
                            <p className="text-xs text-content-muted">
                                Run <code className="font-mono">structural_cross_analysis_v1</code> to compute Stats-Toolkit medoids, rigid-core/subdomain RMSD, inter-subdomain hinge rotation, Cα shift peaks, pocket widths, and helix spans.
                            </p>
                        ) : (
                            <div className="overflow-x-auto">
                                <table className="w-full border-collapse text-xs">
                                    <thead>
                                        <tr className="border-b border-border-primary text-content-muted">
                                            <th className="py-1.5 text-left">Medoid Pair</th>
                                            <th className="py-1.5 text-right">Seq ID</th>
                                            <th className="py-1.5 text-right">Rigid Core</th>
                                            {subdomainNames.slice(0, 2).map((sd) => (
                                                <th key={sd} className="py-1.5 text-right">{sd}</th>
                                            ))}
                                            <th className="py-1.5 text-right">Hinge</th>
                                            <th className="py-1.5 pl-3 text-left">Top Cα Shift Peak</th>
                                        </tr>
                                    </thead>
                                    <tbody className="divide-y divide-border-primary">
                                        {pairComparisons.map((row) => {
                                            const key = `${row.job_a_id}::${row.job_b_id}`;
                                            const topPeak = row.shift_peaks[0];
                                            return (
                                                <tr
                                                    key={key}
                                                    onClick={() => {
                                                        setSelectedPairKey(key);
                                                        if (topPeak) onFocusResidueRange([topPeak.start_pos, topPeak.end_pos]);
                                                    }}
                                                    className={`cursor-pointer hover:bg-surface ${selectedPairKey === key ? 'bg-accent/10' : ''}`}
                                                >
                                                    <td className="py-1.5 font-semibold text-content-primary">{row.job_a_name} vs {row.job_b_name}</td>
                                                    <td className="py-1.5 text-right font-mono text-content-primary">{row.seq_identity_pct != null ? `${row.seq_identity_pct.toFixed(1)}%` : '—'}</td>
                                                    <td className="py-1.5 text-right font-mono font-bold text-content-primary">{row.rigid_core_rmsd_angstrom != null ? `${row.rigid_core_rmsd_angstrom.toFixed(2)} Å` : '—'}</td>
                                                    {subdomainNames.slice(0, 2).map((sd) => (
                                                        <td key={sd} className="py-1.5 text-right font-mono text-content-muted">
                                                            {row.subdomain_rmsds[sd]?.rmsd_angstrom != null ? `${row.subdomain_rmsds[sd]!.rmsd_angstrom!.toFixed(2)} Å` : '—'}
                                                        </td>
                                                    ))}
                                                    <td className="py-1.5 text-right font-mono font-bold text-warning">{row.hinge_angle_deg != null ? `${row.hinge_angle_deg.toFixed(1)}°` : '—'}</td>
                                                    <td className="py-1.5 pl-3 text-content-muted">
                                                        {topPeak ? `${topPeak.start_pos}–${topPeak.end_pos} (${topPeak.max_shift_angstrom.toFixed(1)} Å)` : '—'}
                                                    </td>
                                                </tr>
                                            );
                                        })}
                                    </tbody>
                                </table>
                            </div>
                        )}

                        {pocketWidths.length > 0 && (
                            <div className="border-t border-border-primary pt-2 text-xs">
                                <div className="mb-1 font-semibold text-content-muted">Pocket Cα–Cα Widths (medoid Å)</div>
                                <div className="flex flex-wrap gap-2">
                                    {pocketWidths.map((pk) => {
                                        const firstVal = primaryJobId ? pk.per_job[primaryJobId]?.medoid_distance_angstrom : null;
                                        return (
                                            <span key={pk.label} className="rounded border border-border-primary bg-surface px-2 py-0.5 font-mono text-content-primary">
                                                {pk.label} ({pk.pos_a}–{pk.pos_b}): {firstVal != null ? `${firstVal.toFixed(1)} Å` : '—'}
                                            </span>
                                        );
                                    })}
                                </div>
                            </div>
                        )}
                    </section>

                    {/* R2 + R3-structural: Contact Persistence & Paralog Diff */}
                    <section className="min-w-0 space-y-3 rounded-xl border border-border-primary bg-surface-secondary p-4">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <button
                                type="button"
                                onClick={() => setParalogPanelOpen((prev) => !prev)}
                                className="flex items-center gap-1.5 text-left text-sm font-bold text-content-primary"
                            >
                                {paralogPanelOpen ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
                                Contact Persistence &amp; Paralog Diff
                            </button>
                            {paralogDiff && (
                                <Button
                                    size="sm"
                                    variant={colorMode === 'contact_diff' ? 'primary' : 'secondary'}
                                    onClick={() => setColorMode('contact_diff')}
                                >
                                    Color Mol* by Contact Diff
                                </Button>
                            )}
                        </div>

                        {paralogPanelOpen && (
                            <div className="space-y-3 text-xs">
                                <div className="grid grid-cols-1 gap-2 rounded-lg border border-border-primary bg-surface p-3 sm:grid-cols-2 lg:grid-cols-3">
                                    <label className="min-w-0 space-y-1">
                                        <span className="text-content-muted">Paralog / Variant A</span>
                                        <select
                                            aria-label="Paralog diff Job A"
                                            value={paralogJobA}
                                            onChange={(e) => setParalogJobA(e.target.value)}
                                            className="w-full rounded border border-border-primary bg-surface-tertiary px-2 py-1 text-xs text-content-primary"
                                        >
                                            <option value="">Select Paralog / Variant A…</option>
                                            {jobs.map((j) => (
                                                <option key={j.id} value={j.id}>{j.name}</option>
                                            ))}
                                        </select>
                                    </label>
                                    <label className="min-w-0 space-y-1">
                                        <span className="text-content-muted">Paralog / Variant B</span>
                                        <select
                                            aria-label="Paralog diff Job B"
                                            value={paralogJobB}
                                            onChange={(e) => setParalogJobB(e.target.value)}
                                            className="w-full rounded border border-border-primary bg-surface-tertiary px-2 py-1 text-xs text-content-primary"
                                        >
                                            <option value="">Select Paralog / Variant B…</option>
                                            {jobs.map((j) => (
                                                <option key={j.id} value={j.id}>{j.name}</option>
                                            ))}
                                        </select>
                                    </label>
                                    <label className="min-w-0 space-y-1">
                                        <span className="text-content-muted">Outgroup (optional)</span>
                                        <select
                                            aria-label="Paralog diff Outgroup"
                                            value={paralogOutgroupJob}
                                            onChange={(e) => setParalogOutgroupJob(e.target.value)}
                                            className="w-full rounded border border-border-primary bg-surface-tertiary px-2 py-1 text-xs text-content-primary"
                                        >
                                            <option value="">No outgroup</option>
                                            {jobs.map((j) => (
                                                <option key={j.id} value={j.id}>{j.name}</option>
                                            ))}
                                        </select>
                                    </label>
                                    <label className="min-w-0 space-y-1">
                                        <span className="text-content-muted">Receptor chain</span>
                                        <input
                                            aria-label="Receptor chain"
                                            value={receptorChain}
                                            onChange={(e) => setReceptorChain(e.target.value)}
                                            className="w-full rounded border border-border-primary bg-surface-tertiary px-2 py-1 font-mono text-xs text-content-primary"
                                        />
                                    </label>
                                    <label className="min-w-0 space-y-1">
                                        <span className="text-content-muted">Partner chain</span>
                                        <input
                                            aria-label="Partner chain"
                                            value={partnerChain}
                                            onChange={(e) => setPartnerChain(e.target.value)}
                                            className="w-full rounded border border-border-primary bg-surface-tertiary px-2 py-1 font-mono text-xs text-content-primary"
                                        />
                                    </label>
                                    <div className="flex min-w-0 flex-wrap items-end gap-2">
                                        <label className="flex items-center gap-1.5 text-content-primary">
                                            <input
                                                type="checkbox"
                                                aria-label="Compute contact persistence"
                                                checked={computeContactPersistence || hasValidParalogPair}
                                                onChange={(e) => setComputeContactPersistence(e.target.checked)}
                                            />
                                            <span>Contacts</span>
                                        </label>
                                        <label className="flex items-center gap-1">
                                            <span className="text-content-muted">Cutoff (Å)</span>
                                            <input
                                                type="number"
                                                step="0.5"
                                                min="2"
                                                aria-label="Contact distance cutoff"
                                                value={contactCutoff}
                                                onChange={(e) => setContactCutoff(e.target.value)}
                                                className="w-16 rounded border border-border-primary bg-surface-tertiary px-1.5 py-1 text-center font-mono text-xs text-content-primary"
                                            />
                                        </label>
                                    </div>
                                </div>

                                {paralogDiff ? (
                                    <>
                                        <div className="flex flex-wrap gap-1.5">
                                            <span className="rounded-full border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-0.5 font-mono font-semibold text-emerald-300">
                                                +{paralogDiff.summary.gained_contacts} gained
                                            </span>
                                            <span className="rounded-full border border-rose-500/40 bg-rose-500/15 px-2.5 py-0.5 font-mono font-semibold text-rose-300">
                                                −{paralogDiff.summary.lost_contacts} lost
                                            </span>
                                            <span className="rounded-full border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-0.5 font-mono text-emerald-300">
                                                +{paralogDiff.summary.gained_salt_bridges} gained SB
                                            </span>
                                            <span className="rounded-full border border-rose-500/40 bg-rose-500/10 px-2.5 py-0.5 font-mono text-rose-300">
                                                −{paralogDiff.summary.lost_salt_bridges} lost SB
                                            </span>
                                            <span className="rounded-full border border-border-primary bg-surface px-2.5 py-0.5 font-mono text-content-muted">
                                                {paralogDiff.summary.retained_contacts} retained
                                            </span>
                                        </div>

                                        {paralogDiff.contact_diffs.length > 0 ? (
                                            <div className="max-h-64 overflow-auto">
                                                <table className="w-full border-collapse text-xs">
                                                    <thead>
                                                        <tr className="border-b border-border-primary text-content-muted">
                                                            <th className="py-1.5 text-left">Ref Pos</th>
                                                            <th className="py-1.5 text-left">Partner</th>
                                                            <th className="py-1.5 text-left">Type</th>
                                                            <th className="py-1.5 text-right">A</th>
                                                            <th className="py-1.5 text-right">B</th>
                                                            <th className="py-1.5 text-right">Out</th>
                                                            <th className="py-1.5 text-right">Δ</th>
                                                            <th className="py-1.5 text-left">Status</th>
                                                            <th className="py-1.5 text-right">Polarity</th>
                                                        </tr>
                                                    </thead>
                                                    <tbody className="divide-y divide-border-primary">
                                                        {paralogDiff.contact_diffs.slice(0, 40).map((diff, idx) => {
                                                            const pol = contactPolarityBadge(diff.polarity);
                                                            return (
                                                                <tr
                                                                    key={`${diff.ref_pos}-${diff.partner_pos}-${diff.interaction_type}-${idx}`}
                                                                    onClick={() => onFocusResidueRange([diff.ref_pos, diff.ref_pos])}
                                                                    className="cursor-pointer hover:bg-surface"
                                                                >
                                                                    <td className="py-1.5 font-mono font-semibold text-content-primary">{diff.ref_pos}</td>
                                                                    <td className="py-1.5 font-mono text-content-muted">{diff.partner_pos}</td>
                                                                    <td className="py-1.5 text-content-muted">{diff.interaction_type}</td>
                                                                    <td className="py-1.5 text-right font-mono text-content-primary">{Math.round(diff.persistence_a * 100)}%</td>
                                                                    <td className="py-1.5 text-right font-mono text-content-primary">{Math.round(diff.persistence_b * 100)}%</td>
                                                                    <td className="py-1.5 text-right font-mono text-content-muted">
                                                                        {diff.persistence_outgroup != null ? `${Math.round(diff.persistence_outgroup * 100)}%` : '—'}
                                                                    </td>
                                                                    <td className={`py-1.5 text-right font-mono font-semibold ${diff.delta_persistence > 0 ? 'text-emerald-300' : diff.delta_persistence < 0 ? 'text-rose-300' : 'text-content-muted'}`}>
                                                                        {diff.delta_persistence > 0 ? '+' : ''}{Math.round(diff.delta_persistence * 100)}%
                                                                    </td>
                                                                    <td className="py-1.5 text-content-primary">{diff.status}</td>
                                                                    <td className="py-1.5 text-right">
                                                                        <span className={`inline-block rounded-full border px-2 py-0.5 text-[10px] font-semibold ${pol.className}`}>
                                                                            {pol.label}
                                                                        </span>
                                                                    </td>
                                                                </tr>
                                                            );
                                                        })}
                                                    </tbody>
                                                </table>
                                            </div>
                                        ) : (
                                            <p className="text-content-muted">No interface contact differences detected for the selected pair.</p>
                                        )}
                                    </>
                                ) : (
                                    <p className="text-content-muted">
                                        Select Paralog / Variant A and B (plus an optional Outgroup) and run <code className="font-mono">structural_cross_analysis_v1</code> to compute crosswalked contact persistence diffs and outgroup polarity.
                                    </p>
                                )}
                            </div>
                        )}
                    </section>
                    </>
                    )}

                    <section className="min-w-0 space-y-2 rounded-xl border border-border-primary bg-surface-secondary p-4">
                        <h2 className="text-sm font-bold text-content-primary">
                            Surface SASA, Screened Debye–Hückel ESP ({surfaceData?.physics.ionic_strength_mM ?? 150} mM), Dipole &amp; Salt Bridges
                        </h2>
                        {surfaceJobs.length === 0 ? (
                            <p className="text-xs text-content-muted">
                                Run <code className="font-mono">structural_surface_v1</code> to compute per-residue Shrake–Rupley SASA, screened ESP, dipole moments, salt bridges (≤ 4.0 Å), and exposed charge-reversal diffs.
                            </p>
                        ) : (
                            <>
                                <div className="overflow-x-auto">
                                    <table className="w-full min-w-[640px] border-collapse text-xs">
                                        <thead>
                                            <tr className="border-b border-border-primary text-content-muted">
                                                <th className="py-1.5 pr-3 text-left">Structure</th>
                                                <th className="px-2.5 py-1.5 text-right whitespace-nowrap">SASA (Å²)</th>
                                                <th className="px-2.5 py-1.5 text-right whitespace-nowrap">Exp Net Q</th>
                                                <th className="px-2.5 py-1.5 text-right whitespace-nowrap">Whole ESP</th>
                                                <th className="px-2.5 py-1.5 text-right whitespace-nowrap">Dipole</th>
                                                <th className="pl-2.5 py-1.5 text-right whitespace-nowrap">Salt Br.</th>
                                            </tr>
                                        </thead>
                                        <tbody className="divide-y divide-border-primary">
                                            {surfaceJobs.map((st) => {
                                                const netQ = st.whole_domain.exposed_net_charge;
                                                return (
                                                    <tr key={st.design_id} data-model={st.design_id} className={st.design_id===focusDesignId?'bg-accent/10':''}>
                                                        <td className="py-1.5 pr-3 font-semibold text-content-primary break-all">
                                                            <Link className="text-accent" to={`/subjects/${encodeURIComponent('structure:'+st.design_id)}`} title={st.design_name}>
                                                                {st.design_id===focusDesignId?'Selected · ':''}{st.job_name || st.job_id}
                                                            </Link>
                                                        </td>
                                                        <td className="px-2.5 py-1.5 text-right font-mono whitespace-nowrap text-content-primary">{st.whole_domain.sasa.toFixed(0)}</td>
                                                        <td className={`px-2.5 py-1.5 text-right font-mono font-bold whitespace-nowrap ${netQ >= 0 ? 'text-success' : 'text-error'}`}>
                                                            {netQ >= 0 ? `+${netQ.toFixed(1)}` : netQ.toFixed(1)}
                                                        </td>
                                                        <td className="px-2.5 py-1.5 text-right font-mono whitespace-nowrap text-content-primary">
                                                            {st.whole_domain.mean_esp_kTe >= 0 ? '+' : ''}{st.whole_domain.mean_esp_kTe.toFixed(3)}
                                                        </td>
                                                        <td className="px-2.5 py-1.5 text-right font-mono whitespace-nowrap text-content-primary">{st.dipole_magnitude_debye.toFixed(0)} D</td>
                                                        <td className="pl-2.5 py-1.5 text-right font-mono whitespace-nowrap text-content-primary">{st.salt_bridge_count}</td>
                                                    </tr>
                                                );
                                            })}
                                        </tbody>
                                    </table>
                                </div>
                                {!surfaceOnlyReopen && chargeDiffs.some((d) => d.reversals.length > 0) && (() => {
                                    const allReversals = chargeDiffs.flatMap((d) =>
                                        d.reversals.slice(0, 6).map((rev) => ({ d, rev })),
                                    );
                                    const shownReversals = allReversals.slice(0, 48);
                                    return (
                                        <div className="border-t border-border-primary pt-2 text-xs">
                                            <div className="mb-1 font-semibold text-content-muted">Exposed Charge Reversals (+ ↔ −, click to focus)</div>
                                            <div className="flex flex-wrap gap-1.5">
                                                {shownReversals.map(({ d, rev }) => (
                                                    <button
                                                        key={`${d.job_a_id}:${d.job_b_id}:${rev.canonical_pos}`}
                                                        type="button"
                                                        onClick={() => onFocusResidueRange([rev.canonical_pos, rev.canonical_pos])}
                                                        className="rounded border border-warning/40 bg-warning/10 px-2 py-0.5 font-mono text-warning hover:bg-warning/20"
                                                    >
                                                        {rev.canonical_label}: {rev.aa_a}→{rev.aa_b} ({rev.delta_esp_kTe >= 0 ? '+' : ''}{rev.delta_esp_kTe.toFixed(2)} kT/e)
                                                    </button>
                                                ))}
                                                {allReversals.length > shownReversals.length && (
                                                    <span className="self-center text-content-muted">
                                                        +{allReversals.length - shownReversals.length} more in Surface TSV
                                                    </span>
                                                )}
                                            </div>
                                        </div>
                                    );
                                })()}
                            </>
                        )}

                        {/* R5: Interface Electrostatic Complementarity Card Grid */}
                        {interfaceComplementarity.length > 0 && (
                            <div className="space-y-2 border-t border-border-primary pt-3">
                                <h3 className="text-xs font-bold text-content-primary">
                                    Interface Electrostatic Complementarity
                                </h3>
                                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
                                    {interfaceComplementarity.map((item) => {
                                        const monomer = isMonomerComplementarity(item);
                                        return (
                                            <div
                                                key={item.job_id}
                                                className="min-w-0 space-y-1.5 rounded-lg border border-border-primary bg-surface p-3 text-xs"
                                            >
                                                <div className="flex items-center justify-between gap-1.5">
                                                    <span className="truncate font-bold text-content-primary" title={item.job_name || item.job_id}>
                                                        {item.job_name || item.job_id}
                                                    </span>
                                                    {item.is_reference && (
                                                        <span className="shrink-0 rounded-full border border-accent/40 bg-accent/10 px-1.5 py-0.5 text-[10px] font-semibold text-accent">
                                                            Ref
                                                        </span>
                                                    )}
                                                </div>
                                                {monomer ? (
                                                    <div className="pt-1">
                                                        <span className="inline-block rounded-full border border-border-primary bg-surface-secondary px-2 py-0.5 text-[11px] text-content-muted">
                                                            Monomer (no interface)
                                                        </span>
                                                    </div>
                                                ) : (
                                                    <div className="grid grid-cols-2 gap-x-2 gap-y-1 font-mono text-[11px]">
                                                        <div className="text-content-muted">Pearson r</div>
                                                        <div className="text-right font-bold text-content-primary">
                                                            {item.pearson_r != null ? item.pearson_r.toFixed(3) : '—'}
                                                        </div>
                                                        <div className="text-content-muted">Opposing Q</div>
                                                        <div className="text-right text-content-primary">
                                                            {item.opposing_charge_fraction != null ? `${Math.round(item.opposing_charge_fraction * 100)}%` : '—'}
                                                        </div>
                                                        <div className="text-content-muted">Interface SB</div>
                                                        <div className="text-right text-content-primary">
                                                            {item.interface_salt_bridge_count}
                                                        </div>
                                                        <div className="text-content-muted">Δ vs Ref</div>
                                                        <div className="text-right text-content-primary">
                                                            {item.delta_vs_reference != null
                                                                ? `${item.delta_vs_reference > 0 ? '+' : ''}${item.delta_vs_reference.toFixed(3)}`
                                                                : '—'}
                                                        </div>
                                                    </div>
                                                )}
                                            </div>
                                        );
                                    })}
                                </div>
                            </div>
                        )}
                    </section>
                </div>
            </div>
        </div>
    );
}
