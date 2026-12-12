import { useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { downloadDesignPdb, type Design, type Job } from '../lib/api';
import {
    buildDisplayCifUrl,
    formatChainDisplay,
    MAX_CHAIN_LABEL_LENGTH,
    patchJobChainLabels,
    resolveJobChainLabels,
} from '../lib/api/proteinChainLabels';
import { extractPredictionSeedSample, predictionDisplayLabel, predictionJobLabel } from '../lib/designFriendlyLabel';
import { ResultsViewContext } from '../features/results/resultsViewContext';
import { parseScientificNativeMetric } from '../lib/scientificViewerIdentity';
import { resolveApiResourceUrl } from '../runtime/tailnetEnvironment';
import { StructureWorkbench } from '../structureViewer/StructureWorkbench';
import {
    getMolstarDirectInterfaceResiduesForElement,
    setMolstarDirectChainLabelsForElement,
    type MolstarInterfaceResidue,
} from '../structureViewer/adapters/MolstarDirectAdapter';
import { nativePlddtLayers, PLDDT_BANDS } from '../structureViewer/metrics/nativeConfidenceLayer';
import type { AtomRef } from '../structureViewer/contracts/structureIdentity';
import type { MetricLayer, MetricSelection } from '../structureViewer/metrics/metricContracts';
import { ConfidenceProfile, type ConfidenceChainMetric } from './ConfidenceProfile';
import { NativeArtifactDownloads, useConfidenceChains } from './StructurePredictionResults';
import { usePredictionScalars, type ScalarEvidence } from './predictionScalarEvidence';
import { useThemeColors } from './useThemeColors';
import './StructurePredictionWorkspace.css';

const MODEL_LABELS: Record<string, string> = {
    protenix: 'Protenix',
    opendde: 'OpenDDE v2',
    boltz2: 'Boltz-2',
    boltz_cp_experimental: 'Boltz-2 via Fold-CP',
    esmfold2: 'Biohub ESMFold2',
};
const PLDDT_KEYS = ['complex_plddt', 'plddt', 'plddt_mean', 'plddt_overall'];
const PDE_KEYS = ['gpde', 'complex_pde'];
const RANK_KEYS = ['ranking_score', 'pb_ranking_score_vdw_penalized', 'pb_ranking_score', 'confidence_score'];
const PRIMARY_KEYS = new Set([...PLDDT_KEYS, 'ptm', 'iptm', ...PDE_KEYS, ...RANK_KEYS]);

const CHAIN_PALETTE = [
    { hex: '#60a5fa', rgb: { r: 96, g: 165, b: 250 } },
    { hex: '#2dd4bf', rgb: { r: 45, g: 212, b: 191 } },
    { hex: '#f59e0b', rgb: { r: 245, g: 158, b: 11 } },
    { hex: '#a78bfa', rgb: { r: 167, g: 139, b: 250 } },
    { hex: '#f472b6', rgb: { r: 244, g: 114, b: 182 } },
    { hex: '#34d399', rgb: { r: 52, g: 211, b: 153 } },
] as const;

type ColoringMode = 'plddt' | 'chain' | 'interface';
type Entry = ScalarEvidence['entries'][number];

const asRecord = (value: unknown): Record<string, unknown> | null =>
    value != null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null;
const pick = (evidence: ScalarEvidence, keys: string[]) =>
    keys.map(key => evidence.entries.find(entry => entry.key === key)).find(Boolean);
/** Numeric value in the displayed scale (pLDDT 0–100); never a fabricated zero. */
const shown = (entry?: Entry) => { const n = entry ? Number(entry.display) : NaN; return Number.isFinite(n) ? n : undefined; };
const band = (plddt?: number) => plddt === undefined ? undefined : PLDDT_BANDS[plddt >= 90 ? 0 : plddt >= 70 ? 1 : plddt >= 50 ? 2 : 3];
const bandText = (plddt?: number) => plddt === undefined ? '' : plddt >= 90 ? 'Very high' : plddt >= 70 ? 'Confident' : plddt >= 50 ? 'Low' : 'Very low';
const fmt = (entry: Entry | undefined, digits: number) => { const n = shown(entry); return n === undefined ? entry?.display ?? '—' : n.toFixed(digits); };
const producerRank = (design: Design) => {
    const rank = design.native_sample?.producer_rank ?? asRecord(design.provenance?.native_producer)?.producer_rank;
    return typeof rank === 'number' && Number.isFinite(rank) ? rank : undefined;
};

/** Molecular composition from the saved request; absent components stay unknown. */
function composition(job: Job) {
    const components = Array.isArray(job.params?.complex_components) ? job.params.complex_components as Record<string, unknown>[] : [];
    if (!components.length) {
        const sequence = typeof job.params?.sequence === 'string' ? job.params.sequence : '';
        return sequence ? { chains: 1, residues: sequence.length, protein: true } : null;
    }
    let chains = 0, residues = 0;
    for (const component of components) {
        const count = typeof component.count === 'number' ? component.count : 1;
        chains += count;
        if (component.type === 'protein' && typeof component.sequence === 'string') residues += component.sequence.length * count;
    }
    return { chains, residues, protein: residues > 0 };
}

function jobChainIds(job: Job): string[] {
    const ids: string[] = [];
    const push = (raw: unknown) => {
        if (typeof raw === 'string' && raw.trim() && !ids.includes(raw.trim())) ids.push(raw.trim());
    };
    const components = Array.isArray(job.params?.complex_components)
        ? job.params.complex_components as Array<Record<string, unknown>>
        : [];
    for (const component of components) {
        if (!component || typeof component !== 'object') continue;
        if (Array.isArray(component.copy_ids) && component.copy_ids.length > 0) {
            component.copy_ids.forEach(push);
        } else if (Array.isArray(component.id)) {
            component.id.forEach(push);
        } else {
            push(component.id);
        }
    }
    const labels = resolveJobChainLabels(job);
    Object.keys(labels).forEach(push);
    return ids;
}

function Tile({ label, entry, value, subtitle, bar, muted = false, wide = false, extra }: {
    label: string; entry?: Entry; value: string; subtitle?: string;
    bar?: { fraction: number; color: string }; muted?: boolean; wide?: boolean; extra?: ReactNode;
}) {
    return <div className={`spw-tile${wide ? ' spw-tile-wide' : ''}`} data-muted={muted || undefined}>
        <div className="spw-tile-label"><span>{label}</span><span className="spw-info" title={entry ? `${entry.label}: ${entry.title}` : 'Not reported by this prediction.'} aria-label={`${label} source`}>ⓘ</span></div>
        <div className="spw-tile-value">{value}{extra}</div>
        {subtitle && <div className="spw-tile-sub">{subtitle}</div>}
        {bar && <div className="spw-bar" aria-hidden><span style={{ width: `${Math.max(0, Math.min(1, bar.fraction)) * 100}%`, background: bar.color }} /></div>}
    </div>;
}

export interface StructurePredictionWorkspaceProps {
    job: Job;
    designs: Design[];
    totalDesigns: number;
    selectedDesignId?: string | null;
    onSelectDesign: (id: string) => void;
    onOpenStructure: () => void;
    onCompare: () => void;
    onCompareCohort?: () => void;
    actions?: ReactNode;
    operationIds: readonly string[];
    onOperationToggle: (id: string, selected: boolean) => void;
}

/** Overview for standalone structure prediction (Protenix, Boltz-2, Fold-CP, ESMFold2 and its alias). */
export function StructurePredictionWorkspace(props: StructurePredictionWorkspaceProps) {
    const { job, designs, totalDesigns, selectedDesignId } = props;
    const queryClient = useQueryClient();
    const resultsView = useContext(ResultsViewContext);
    const scalarsFor = usePredictionScalars(designs);
    const modelId = String(designs[0]?.provenance?.producer_model_id ?? job.model_id);
    const molecule = composition(job);
    const seeds = job.params?.opendde_seeds ?? job.params?.protenix_seeds ?? job.params?.seed ?? job.params?.seeds;
    const openddeCheckpoint = modelId === 'opendde'
        ? (String(job.params?.opendde_checkpoint || 'opendde_v2') === 'opendde_v2_co' ? 'opendde_v2_co' : 'opendde_v2')
        : null;

    const initialResolvedLabels = useMemo(() => resolveJobChainLabels(job), [job]);
    const [chainLabels, setChainLabels] = useState<Record<string, string>>(initialResolvedLabels);
    const [seedFilter, setSeedFilter] = useState<string>('all');

    useEffect(() => {
        setChainLabels(initialResolvedLabels);
    }, [job.id, initialResolvedLabels]);

    const ranked = useMemo(() => {
        const rows = designs.map((design, index) => ({
            design,
            index,
            scalars: scalarsFor(design),
            seed: extractPredictionSeedSample(design).seed,
        }));
        const score = (row: typeof rows[number]) => shown(pick(row.scalars, RANK_KEYS));
        if (rows.length > 1 && rows.every(row => score(row) !== undefined)) {
            return { by: 'producer score' as const, rows: [...rows].sort((a, b) => score(b)! - score(a)! || a.index - b.index) };
        }
        if (rows.length > 1 && rows.every(row => producerRank(row.design) !== undefined)) {
            return { by: 'producer rank' as const, rows: [...rows].sort((a, b) => producerRank(a.design)! - producerRank(b.design)! || a.index - b.index) };
        }
        return { by: 'saved order' as const, rows };
    }, [designs, scalarsFor]);

    const distinctSeeds = useMemo(() => {
        const set = new Set<number>();
        for (const row of ranked.rows) {
            if (row.seed !== null) set.add(row.seed);
        }
        return Array.from(set).sort((a, b) => a - b);
    }, [ranked.rows]);

    useEffect(() => {
        if (seedFilter !== 'all' && !distinctSeeds.some(s => String(s) === seedFilter)) {
            setSeedFilter('all');
        }
    }, [distinctSeeds, seedFilter]);

    const filteredRows = useMemo(() => (
        seedFilter === 'all'
            ? ranked.rows
            : ranked.rows.filter(row => String(row.seed) === seedFilter)
    ), [ranked.rows, seedFilter]);

    const selected =
        ranked.rows.find(row => row.design.id === selectedDesignId)
        ?? filteredRows[0]
        ?? ranked.rows[0];
    const external = selected ? asRecord(selected.design.provenance?.external_import) : null;
    const modelLabel = external?.provider === 'boltz_api' ? 'Boltz API' : MODEL_LABELS[modelId] ?? 'Structure prediction';
    const statusClass = job.status === 'completed' ? 'spw-chip-ok' : job.status === 'failed' ? 'spw-chip-bad' : '';

    const handleCompareCohort = () => {
        if (props.onCompareCohort) {
            props.onCompareCohort();
            return;
        }
        if (resultsView) {
            resultsView.setActiveTab('compare');
            return;
        }
        props.onCompare();
    };

    const renameMutation = useMutation({
        mutationFn: async (nextLabels: Record<string, string>) => (await patchJobChainLabels(job.id, nextLabels)).data,
        onSuccess: async (data) => {
            setChainLabels(data.chain_labels);
            await Promise.all([
                queryClient.invalidateQueries({ queryKey: ['job', job.id] }),
                queryClient.invalidateQueries({ queryKey: ['jobs'] }),
            ]);
        },
    });

    return <section aria-label="Structure prediction workspace" className="spw text-[var(--text-primary)]">
        <header className="spw-header">
            <div className="min-w-0">
                <h2 className="spw-title" title={job.name}>{predictionJobLabel(job)}</h2>
                <div className="spw-chips">
                    <span className="spw-chip">{modelLabel}</span>
                    {openddeCheckpoint && <span className="spw-chip">{openddeCheckpoint}</span>}
                    {seeds != null && seeds !== '' && <span className="spw-chip">seed {Array.isArray(seeds) ? seeds.join(', ') : String(seeds)}</span>}
                    <span className="spw-chip">{totalDesigns} {totalDesigns === 1 ? 'sample' : 'samples'}</span>
                    {molecule && <span className="spw-chip">{molecule.chains} {molecule.chains === 1 ? 'chain' : 'chains'}{molecule.protein ? ` · ${molecule.residues} aa` : ''}</span>}
                    <span className={`spw-chip ${statusClass}`}>{job.status === 'completed' ? 'Completed' : job.status}</span>
                </div>
            </div>
            <div className="spw-actions">
                {selected && <details className="spw-menu"><summary className="spw-button">Download ▾</summary>
                    <div className="spw-menu-body">
                        <a className="underline" href={resolveApiResourceUrl(buildDisplayCifUrl(job.id, selected.design.id))} download>
                            Download Display mmCIF · {predictionDisplayLabel(selected.design, selected.index)}
                        </a>
                        <a className="underline" href={downloadDesignPdb(selected.design.id)}>
                            Selected structure · {predictionDisplayLabel(selected.design, selected.index)}
                        </a>
                        <NativeArtifactDownloads key={`menu-${selected.design.id}`} design={selected.design} />
                    </div>
                </details>}
                <button type="button" data-testid="spw-compare-cohort" className="spw-button spw-primary" onClick={handleCompareCohort}>
                    Compare Cohort
                </button>
                <button type="button" className="spw-button" onClick={props.onCompare}>Compare…</button>
                {props.actions}
            </div>
        </header>
        {!selected ? <p role="status">No saved predictions loaded.</p> : (
            <SelectedOverview
                key={selected.design.id}
                {...props}
                selected={selected}
                ranked={ranked}
                filteredRows={filteredRows}
                distinctSeeds={distinctSeeds}
                seedFilter={seedFilter}
                onSeedFilterChange={setSeedFilter}
                molecule={molecule}
                chainLabels={chainLabels}
                onSaveChainLabels={(draft) => renameMutation.mutateAsync(draft)}
                savingChainLabels={renameMutation.isPending}
                saveChainLabelsError={renameMutation.error instanceof Error ? renameMutation.error.message : null}
            />
        )}
    </section>;
}

type RankedRow = { design: Design; index: number; scalars: ScalarEvidence; seed: number | null };

interface ChainPairMatrixData {
    chains: Array<{ chainId: string; residues?: readonly AtomRef[] }>;
    values: Array<Array<number | null>>;
    topPair: { rowChain: string; colChain: string; value: number } | null;
}

function buildChainPairMatrix(
    design: Design,
    nativeChainRaw: unknown,
    orderedChainIds: string[],
): ChainPairMatrixData | null {
    const parsedNative = parseScientificNativeMetric(nativeChainRaw, design.scientific_structure_document, 'chain_metrics', design.id);
    if (parsedNative.status === 'ok' && parsedNative.chains.length >= 2) {
        const chains = parsedNative.chains.map(entry => ({ chainId: entry.chainId, residues: entry.residues }));
        const values = parsedNative.chains.map(a =>
            parsedNative.chains.map(b => {
                const v = parsedNative.pairChainsIptm[a.providerIndex]?.[b.providerIndex];
                return typeof v === 'number' && Number.isFinite(v) ? v : null;
            }),
        );
        let topPair: ChainPairMatrixData['topPair'] = null;
        for (let r = 0; r < chains.length; r += 1) {
            for (let c = 0; c < chains.length; c += 1) {
                if (r === c) continue;
                const val = values[r][c];
                if (val !== null && (!topPair || val > topPair.value)) {
                    topPair = { rowChain: chains[r].chainId, colChain: chains[c].chainId, value: val };
                }
            }
        }
        return { chains, values, topPair };
    }

    const fallback = design.pair_chains_iptm;
    if (!fallback) return null;

    if (Array.isArray(fallback) && fallback.length >= 2) {
        const chains = fallback.map((_, idx) => ({
            chainId: orderedChainIds[idx] ?? String.fromCharCode(65 + idx),
        }));
        const values = fallback.map(row =>
            Array.isArray(row)
                ? row.map(v => (typeof v === 'number' && Number.isFinite(v) ? v : null))
                : [],
        );
        let topPair: ChainPairMatrixData['topPair'] = null;
        for (let r = 0; r < chains.length; r += 1) {
            for (let c = 0; c < chains.length; c += 1) {
                if (r === c) continue;
                const val = values[r]?.[c] ?? null;
                if (val !== null && (!topPair || val > topPair.value)) {
                    topPair = { rowChain: chains[r].chainId, colChain: chains[c].chainId, value: val };
                }
            }
        }
        return { chains, values, topPair };
    }

    if (typeof fallback === 'object' && !Array.isArray(fallback)) {
        const rawKeys = Object.keys(fallback);
        if (rawKeys.length < 2) return null;
        const allNumeric = rawKeys.every(k => /^\d+$/.test(k));
        const chains = rawKeys.map((key, idx) => ({
            rawKey: key,
            chainId: allNumeric ? (orderedChainIds[Number(key)] ?? orderedChainIds[idx] ?? String.fromCharCode(65 + idx)) : key,
        }));
        const values = chains.map(row =>
            chains.map(col => {
                const v = (fallback as Record<string, Record<string, number | null> | null>)[row.rawKey]?.[col.rawKey];
                return typeof v === 'number' && Number.isFinite(v) ? v : null;
            }),
        );
        let topPair: ChainPairMatrixData['topPair'] = null;
        for (let r = 0; r < chains.length; r += 1) {
            for (let c = 0; c < chains.length; c += 1) {
                if (r === c) continue;
                const val = values[r][c];
                if (val !== null && (!topPair || val > topPair.value)) {
                    topPair = { rowChain: chains[r].chainId, colChain: chains[c].chainId, value: val };
                }
            }
        }
        return { chains: chains.map(({ chainId }) => ({ chainId })), values, topPair };
    }

    return null;
}

function SelectedOverview({
    job,
    selected,
    ranked,
    filteredRows,
    distinctSeeds,
    seedFilter,
    onSeedFilterChange,
    molecule,
    chainLabels,
    onSaveChainLabels,
    savingChainLabels,
    saveChainLabelsError,
    onSelectDesign,
    onOpenStructure,
    operationIds,
    onOperationToggle,
    totalDesigns,
    designs,
}: StructurePredictionWorkspaceProps & {
    selected: RankedRow;
    ranked: { by: 'producer score' | 'producer rank' | 'saved order'; rows: RankedRow[] };
    filteredRows: RankedRow[];
    distinctSeeds: number[];
    seedFilter: string;
    onSeedFilterChange: (seed: string) => void;
    molecule: ReturnType<typeof composition>;
    chainLabels: Record<string, string>;
    onSaveChainLabels: (nextLabels: Record<string, string>) => Promise<unknown>;
    savingChainLabels: boolean;
    saveChainLabelsError: string | null;
}) {
    const colors = useThemeColors();
    const design = selected.design;
    const label = predictionDisplayLabel(design, selected.index);
    const { residue, chain, profile, chains } = useConfidenceChains(design);
    const [inspection, setInspection] = useState<readonly AtomRef[]>([]);
    const [focusedChainId, setFocusedChainId] = useState<string | null>(null);
    const [colorMode, setColorMode] = useState<ColoringMode>('plddt');
    const [renameOpen, setRenameOpen] = useState(false);
    const [draftLabels, setDraftLabels] = useState<Record<string, string>>({});
    const [viewerLoadedEpoch, setViewerLoadedEpoch] = useState(0);
    const [interfaceResidues, setInterfaceResidues] = useState<MolstarInterfaceResidue[]>([]);
    const canvasContainerRef = useRef<HTMLDivElement>(null);

    const document = design.scientific_structure_document;
    const documentId = document?.documentId ?? 'primary';
    const native = parseScientificNativeMetric(residue.data, document, 'residue_plddt', design.id);
    const layers = useMemo(() => nativePlddtLayers(native), [residue.data, design.id]); // eslint-disable-line react-hooks/exhaustive-deps
    const bound = Boolean(document || design.core_protein_scientific_contract === 1);

    const orderedChainIds = useMemo(() => {
        const ids: string[] = [];
        const push = (id: string) => {
            const clean = id.trim();
            if (clean && clean !== 'unmapped' && !ids.includes(clean)) ids.push(clean);
        };
        Object.keys(chains).sort().forEach(push);
        jobChainIds(job).forEach(push);
        Object.keys(chainLabels).sort().forEach(push);
        if (ids.length === 0 && molecule?.chains === 1) ids.push('A');
        return ids;
    }, [chains, job, chainLabels, molecule?.chains]);

    const chainColorMap = useMemo(() => {
        const map = new Map<string, typeof CHAIN_PALETTE[number]>();
        orderedChainIds.forEach((cid, idx) => {
            map.set(cid, CHAIN_PALETTE[idx % CHAIN_PALETTE.length]);
        });
        return map;
    }, [orderedChainIds]);

    const pairMatrix = useMemo(
        () => buildChainPairMatrix(design, chain.data, orderedChainIds),
        [design, chain.data, orderedChainIds],
    );

    const handleViewerLoadStateChange = useCallback((state: 'loading' | 'loaded' | 'failed') => {
        if (state === 'loaded') setViewerLoadedEpoch((epoch) => epoch + 1);
    }, []);

    const syncChainLabelsToMolstar = useCallback(() => {
        const mountEl = canvasContainerRef.current?.querySelector<HTMLElement>('[data-bms-molstar-mount="true"]');
        if (mountEl) {
            setMolstarDirectChainLabelsForElement(mountEl, chainLabels);
        }
    }, [chainLabels]);

    useEffect(() => {
        syncChainLabelsToMolstar();
    }, [syncChainLabelsToMolstar, viewerLoadedEpoch]);

    useEffect(() => {
        if (viewerLoadedEpoch === 0) return;
        const mountEl = canvasContainerRef.current?.querySelector<HTMLElement>('[data-bms-molstar-mount="true"]');
        if (!mountEl) return;
        setInterfaceResidues(getMolstarDirectInterfaceResiduesForElement(mountEl, 4.5));
    }, [viewerLoadedEpoch, design.id]);

    const byChainLayer = useMemo<MetricLayer | null>(() => {
        const values: Array<{ identity: AtomRef; value: number; displayColor: { r: number; g: number; b: number } }> = [];
        orderedChainIds.forEach((cid, chainIdx) => {
            const metric = chains[cid];
            const palette = CHAIN_PALETTE[chainIdx % CHAIN_PALETTE.length];
            if (!metric) return;
            if (metric.identities && metric.identities.length > 0) {
                metric.identities.forEach((identity) => {
                    values.push({ identity, value: chainIdx + 1, displayColor: palette.rgb });
                });
            } else if (Array.isArray(metric.residue_numbers) && metric.residue_numbers.length > 0) {
                metric.residue_numbers.forEach((resNum) => {
                    values.push({
                        identity: { documentId, authAsymId: cid, labelAsymId: cid, authSeqId: resNum, labelSeqId: resNum },
                        value: chainIdx + 1,
                        displayColor: palette.rgb,
                    });
                });
            }
        });
        if (values.length === 0) return null;
        return {
            descriptor: {
                id: 'by-chain',
                label: 'Chain identity',
                dimension: 'residue-scalar',
                units: null,
                direction: 'neutral',
                projectionPolicy: 'direct',
                normalization: 'none',
                valueRange: [1, Math.max(1, orderedChainIds.length)],
                provenance: { source: 'Chain display assignment' },
            },
            values,
        } as MetricLayer;
    }, [chains, orderedChainIds, documentId]);

    const interfaceLayer = useMemo<MetricLayer | null>(() => {
        if (interfaceResidues.length === 0) return null;
        return {
            descriptor: {
                id: 'interface-4.5a',
                label: 'Interface <4.5 Å',
                dimension: 'residue-scalar',
                units: 'Å',
                direction: 'lower_is_better',
                valueRange: [0, 4.5],
                projectionPolicy: 'direct',
                normalization: 'none',
                palette: { colors: ['#f43f5e', '#fb923c'], missingColor: '#475569' },
                provenance: { source: 'Inter-chain heavy-atom contacts (<4.5 Å)' },
            },
            values: interfaceResidues.map((entry) => ({
                identity: {
                    documentId: entry.documentId || documentId,
                    authAsymId: entry.authAsymId,
                    labelAsymId: entry.labelAsymId,
                    authSeqId: entry.authSeqId,
                    labelSeqId: entry.labelSeqId,
                    ...(entry.insertionCode ? { insertionCode: entry.insertionCode } : {}),
                },
                value: entry.minDistance,
                displayColor: { r: 244, g: 63, b: 94 },
            })),
        } as MetricLayer;
    }, [interfaceResidues, documentId]);

    const metricLayers = useMemo(() => {
        if (colorMode === 'chain') {
            return byChainLayer ? [byChainLayer] : [];
        }
        if (colorMode === 'interface') {
            return interfaceLayer ? [interfaceLayer] : [];
        }
        return [layers.residue, layers.atomTokens].filter((layer): layer is MetricLayer => layer !== null);
    }, [colorMode, byChainLayer, interfaceLayer, layers]);

    const activeMetricId = colorMode === 'chain'
        ? (byChainLayer ? 'by-chain' : undefined)
        : colorMode === 'interface'
            ? (interfaceLayer ? 'interface-4.5a' : undefined)
            : (layers.residue ? 'native-plddt' : undefined);

    const chainFallbackSelections = useMemo(() => {
        if (colorMode !== 'chain' || byChainLayer || orderedChainIds.length === 0) return undefined;
        return orderedChainIds.map((cid, idx) => ({
            chain_id: cid,
            color: CHAIN_PALETTE[idx % CHAIN_PALETTE.length].rgb,
        }));
    }, [colorMode, byChainLayer, orderedChainIds]);

    const labeledChains = useMemo<Record<string, ConfidenceChainMetric>>(() => (
        Object.fromEntries(
            Object.entries(chains).map(([cid, metric]) => [
                cid,
                { ...metric, label: cid === 'unmapped' ? metric.label : formatChainDisplay(cid, chainLabels) },
            ]),
        )
    ), [chains, chainLabels]);

    const chainRangeSummaries = useMemo(() => (
        Object.entries(labeledChains)
            .filter(([cid, metric]) => cid !== 'unmapped' && metric.type !== 'ligand')
            .sort(([a], [b]) => a.localeCompare(b))
            .map(([cid, metric], idx) => {
                const nums = metric.residue_numbers ?? [];
                const first = nums.length > 0 ? nums[0] : 1;
                const last = nums.length > 0 ? nums[nums.length - 1] : metric.length;
                return {
                    chainId: cid,
                    displayLabel: metric.label ?? formatChainDisplay(cid, chainLabels),
                    color: chainColorMap.get(cid)?.hex ?? CHAIN_PALETTE[idx % CHAIN_PALETTE.length].hex,
                    first,
                    last,
                    length: metric.length,
                    avgPlddt: metric.avg_plddt,
                    identities: metric.identities,
                };
            })
    ), [labeledChains, chainLabels, chainColorMap]);

    const highlightChain = (cid: string) => {
        if (focusedChainId === cid) {
            setFocusedChainId(null);
            setInspection([]);
            return;
        }
        setFocusedChainId(cid);
        const metric = chains[cid];
        if (metric?.identities && metric.identities.length > 0) {
            setInspection(metric.identities);
        } else if (metric?.residue_numbers?.length) {
            setInspection(metric.residue_numbers.map((resNum) => ({
                documentId,
                authAsymId: cid,
                labelAsymId: cid,
                authSeqId: resNum,
                labelSeqId: resNum,
            })));
        }
    };

    const openRenameEditor = () => {
        const initial: Record<string, string> = {};
        for (const cid of orderedChainIds) {
            initial[cid] = chainLabels[cid] ?? '';
        }
        setDraftLabels(initial);
        setRenameOpen(true);
    };

    const submitRename = async () => {
        const payload: Record<string, string> = {};
        for (const cid of orderedChainIds) {
            payload[cid] = (draftLabels[cid] ?? '').trim().slice(0, MAX_CHAIN_LABEL_LENGTH);
        }
        try {
            await onSaveChainLabels(payload);
            setRenameOpen(false);
        } catch {
            // Error surfaced inline via saveChainLabelsError.
        }
    };

    const scalars = selected.scalars;
    const plddt = pick(scalars, PLDDT_KEYS);
    const ptm = pick(scalars, ['ptm']);
    const iptm = pick(scalars, ['iptm']);
    const pde = pick(scalars, PDE_KEYS);
    const rank = pick(scalars, RANK_KEYS);
    const monomer = (molecule?.chains === 1 || orderedChainIds.length === 1) && orderedChainIds.length <= 1;
    const rankPosition = ranked.by === 'producer score' ? ranked.rows.findIndex(row => row.design.id === design.id) + 1 : 0;
    const extras = scalars.entries.filter(entry => !PRIMARY_KEYS.has(entry.key));
    const acceptSelection = (selection: MetricSelection) => setInspection(selection.identities.flatMap(identity =>
        'first' in identity && 'second' in identity
            ? [identity.first, identity.second] as AtomRef[]
            : 'authSeqId' in identity || 'labelSeqId' in identity
                ? [identity as AtomRef]
                : []));
    const loadedNote = designs.length < totalDesigns ? ` · ${designs.length} of ${totalDesigns} loaded` : '';
    const coloringLabel = colorMode === 'chain' ? 'coloured by Chain' : colorMode === 'interface' ? 'Interface <4.5 Å' : 'coloured by pLDDT';

    return <>
        {orderedChainIds.length > 0 && (
            <div className="spw-chain-bar" aria-label="Chain legend">
                <div className="spw-chain-pills">
                    {orderedChainIds.map((cid, idx) => (
                        <button
                            key={cid}
                            type="button"
                            aria-pressed={focusedChainId === cid}
                            className="spw-chain-pill"
                            onClick={() => highlightChain(cid)}
                            title={`Highlight ${formatChainDisplay(cid, chainLabels)}`}
                        >
                            <span
                                className="spw-chain-swatch"
                                style={{ background: chainColorMap.get(cid)?.hex ?? CHAIN_PALETTE[idx % CHAIN_PALETTE.length].hex }}
                                aria-hidden
                            />
                            <span>{formatChainDisplay(cid, chainLabels)}</span>
                        </button>
                    ))}
                </div>
                <button
                    type="button"
                    className="spw-button spw-button-sm"
                    aria-expanded={renameOpen}
                    onClick={() => (renameOpen ? setRenameOpen(false) : openRenameEditor())}
                >
                    Rename chains
                </button>
                {renameOpen && (
                    <form
                        className="spw-rename-form"
                        aria-label="Rename chains editor"
                        onSubmit={(event) => {
                            event.preventDefault();
                            void submitRename();
                        }}
                    >
                        <div className="spw-rename-grid">
                            {orderedChainIds.map((cid) => (
                                <label key={cid} className="spw-rename-field">
                                    <span>Chain {cid}</span>
                                    <input
                                        type="text"
                                        aria-label={`Chain ${cid} label`}
                                        maxLength={MAX_CHAIN_LABEL_LENGTH}
                                        value={draftLabels[cid] ?? ''}
                                        placeholder={`Display name for chain ${cid}`}
                                        onChange={(event) => setDraftLabels((prev) => ({ ...prev, [cid]: event.target.value }))}
                                        className="spw-rename-input"
                                    />
                                </label>
                            ))}
                        </div>
                        {saveChainLabelsError && <p role="alert" className="spw-caption text-rose-300">{saveChainLabelsError}</p>}
                        <div className="spw-rename-actions">
                            <button type="submit" disabled={savingChainLabels} className="spw-button spw-button-sm spw-primary">
                                {savingChainLabels ? 'Saving…' : 'Save chain names'}
                            </button>
                            <button type="button" className="spw-button spw-button-sm" onClick={() => setRenameOpen(false)}>
                                Cancel
                            </button>
                            <span className="spw-caption">Presentation metadata only; raw structures remain untouched.</span>
                        </div>
                    </form>
                )}
            </div>
        )}

        <div className="spw-grid">
            <section className="spw-card spw-samples" aria-label="Prediction samples">
                <div className="spw-card-head">
                    <h3 className="spw-heading">Samples · {ranked.by === 'saved order' ? 'saved order' : `ranked by ${ranked.by}`}{loadedNote}</h3>
                </div>
                {distinctSeeds.length > 1 && (
                    <div className="spw-seed-bar" role="group" aria-label="Filter by seed">
                        <button
                            type="button"
                            className="spw-seed-pill"
                            aria-pressed={seedFilter === 'all'}
                            onClick={() => onSeedFilterChange('all')}
                        >
                            All ({ranked.rows.length})
                        </button>
                        {distinctSeeds.map((seed) => (
                            <button
                                key={seed}
                                type="button"
                                className="spw-seed-pill"
                                aria-pressed={seedFilter === String(seed)}
                                onClick={() => onSeedFilterChange(String(seed))}
                            >
                                s{seed}
                            </button>
                        ))}
                    </div>
                )}
                <div className="spw-table-wrap"><table className="spw-table">
                    <thead><tr><th>Sample</th><th>ipTM</th><th>pLDDT</th><th>pTM</th><th>{rank?.key === 'confidence_score' ? 'Conf' : 'Rank'}</th></tr></thead>
                    <tbody>{filteredRows.map((row, position) => {
                        const rowPlddt = shown(pick(row.scalars, PLDDT_KEYS));
                        const active = row.design.id === design.id;
                        return <tr key={row.design.id} aria-selected={active} data-active={active || undefined} onClick={() => onSelectDesign(row.design.id)} title={row.design.name}>
                            <td><button type="button" onClick={event => { event.stopPropagation(); onSelectDesign(row.design.id); }}>
                                <span className="spw-rank">{position + 1}</span>
                                <span className="spw-dot" style={{ background: band(rowPlddt)?.color ?? 'var(--border-primary)' }} aria-hidden />
                                <span className="spw-name">{predictionDisplayLabel(row.design, row.index)}</span></button></td>
                            {[pick(row.scalars, ['iptm']), pick(row.scalars, PLDDT_KEYS), pick(row.scalars, ['ptm']), pick(row.scalars, RANK_KEYS)].map((entry, column) =>
                                <td key={column} title={entry ? `${entry.label}: ${entry.title}` : row.scalars.reason ?? 'Not reported'}>{fmt(entry, column === 1 ? 1 : column === 3 ? 4 : 3)}</td>)}
                        </tr>;
                    })}</tbody>
                </table></div>
                {selected.scalars.reason && <p role="status" className="spw-caption">{selected.scalars.reason}</p>}
                <div className="spw-samples-footer">
                    <label><input type="checkbox" checked={operationIds.includes(design.id)} onChange={event => onOperationToggle(design.id, event.target.checked)} /> Select {label} for operations</label>
                    <NativeArtifactDownloads key={`footer-${design.id}`} design={design} />
                </div>
            </section>

            <section className="spw-card spw-viewer" aria-label="Selected prediction structure preview">
                <div className="spw-card-head">
                    <h3 className="spw-heading">{label} · {coloringLabel}</h3>
                    <div className="flex flex-wrap items-center gap-1.5">
                        <div className="spw-color-toggle" role="group" aria-label="Structure coloring mode">
                            <button type="button" className="spw-color-btn" aria-pressed={colorMode === 'chain'} onClick={() => setColorMode('chain')}>By Chain</button>
                            <button type="button" className="spw-color-btn" aria-pressed={colorMode === 'plddt'} onClick={() => setColorMode('plddt')}>pLDDT</button>
                            <button type="button" className="spw-color-btn" aria-pressed={colorMode === 'interface'} onClick={() => setColorMode('interface')}>Interface &lt;4.5 Å</button>
                        </div>
                        <button type="button" className="spw-button spw-button-sm" onClick={onOpenStructure}>Open in Structure ↗</button>
                    </div>
                </div>
                <div ref={canvasContainerRef} className="spw-canvas">
                    <StructureWorkbench
                        mode="compact"
                        structureUrl={`/api/designs/${design.id}/pdb`}
                        format={/\.(cif|mmcif)$/i.test(design.pdb_path || '') || document?.sourceKind === 'mmcif' ? 'cif' : 'pdb'}
                        alphafoldView={colorMode === 'plddt' && !bound}
                        metricLayers={metricLayers}
                        activeMetricId={activeMetricId}
                        selections={chainFallbackSelections}
                        residueSelections={inspection}
                        onMetricSelection={acceptSelection}
                        controlledResidueSelection
                        jobId={design.job_id}
                        artifactJobId={design.job_id}
                        structureDocumentId={document?.documentId}
                        structureContentSha256={document?.contentSha256}
                        showM6Workbench={false}
                        showMeasurements={false}
                        showComplexWorkbench={false}
                        showSequenceTrack={false}
                        onLoadStateChange={handleViewerLoadStateChange}
                        height="100%"
                        backgroundColor={colors.bgPrimary}
                        label={label}
                    />
                </div>
                {colorMode === 'plddt' && (
                    <div className="spw-legend" aria-label="pLDDT colour bands">
                        {PLDDT_BANDS.map(item => <span key={item.key}><i style={{ background: item.color }} />{item.label}</span>)}
                    </div>
                )}
                {colorMode === 'chain' && (
                    <div className="spw-legend" aria-label="Chain colour legend">
                        {orderedChainIds.map((cid, idx) => (
                            <span key={cid}>
                                <i style={{ background: chainColorMap.get(cid)?.hex ?? CHAIN_PALETTE[idx % CHAIN_PALETTE.length].hex }} />
                                {formatChainDisplay(cid, chainLabels)}
                            </span>
                        ))}
                    </div>
                )}
                {colorMode === 'interface' && (
                    <div className="spw-legend" aria-label="Interface contact legend">
                        <span><i style={{ background: '#f43f5e' }} />Interface &lt;4.5 Å ({interfaceResidues.length} residues)</span>
                        <span><i style={{ background: '#475569' }} />Non-interface</span>
                    </div>
                )}
                {colorMode === 'plddt' && bound && native.status !== 'ok' && (
                    <p role="status" className="spw-caption">
                        {residue.isPending ? 'Loading native confidence…' : `Native confidence colouring unavailable: ${native.reason}. The structure remains available.`}
                    </p>
                )}
                {colorMode === 'interface' && monomer && (
                    <p role="status" className="spw-caption">Single chain — no inter-chain interface (&lt;4.5 Å).</p>
                )}
                {colorMode === 'interface' && !monomer && interfaceResidues.length === 0 && (
                    <p role="status" className="spw-caption">
                        {viewerLoadedEpoch === 0 ? 'Waiting for 3D structure coordinates to detect <4.5 Å contacts…' : 'No inter-chain heavy-atom contacts detected within 4.5 Å.'}
                    </p>
                )}
            </section>

            <section className="spw-card spw-confidence" aria-label="Selected prediction confidence">
                <h3 className="spw-heading">{label} confidence</h3>
                <div className="spw-tiles">
                    <Tile label={plddt?.key === 'complex_plddt' ? 'Complex pLDDT' : 'Mean pLDDT'} entry={plddt} value={fmt(plddt, 1)}
                        subtitle={shown(plddt) === undefined ? 'Not reported' : `${bandText(shown(plddt))} (0–100)`}
                        bar={shown(plddt) === undefined ? undefined : { fraction: shown(plddt)! / 100, color: band(shown(plddt))!.color }} />
                    <Tile label="pTM" entry={ptm} value={fmt(ptm, 3)} subtitle={ptm ? 'Global fold' : 'Not reported'}
                        bar={shown(ptm) === undefined ? undefined : { fraction: shown(ptm)!, color: 'var(--accent-primary)' }} />
                    <Tile label="ipTM" entry={iptm} value={fmt(iptm, 3)} muted={!iptm || (monomer && shown(iptm) === 0)}
                        subtitle={!iptm ? 'Not reported' : monomer ? '1 chain, no interface' : 'Interface placement'} />
                    <Tile label={pde?.key === 'complex_pde' ? 'Complex PDE' : 'gPDE'} entry={pde} value={pde ? `${fmt(pde, 2)} Å` : '—'} subtitle={pde ? 'Lower is better' : 'Not reported'} />
                    {rank && <Tile wide label={rank.key === 'confidence_score' ? 'Producer confidence score' : 'Producer rank score'} entry={rank} value={fmt(rank, 4)}
                        extra={<span className="spw-tile-inline">{rankPosition ? `rank ${rankPosition} of ${ranked.rows.length}` : ''}{producerRank(design) !== undefined ? ` · native sample index ${producerRank(design)}` : ''}</span>} />}
                </div>
                {extras.length > 0 && (
                    <details className="spw-disclosure">
                        <summary>Additional scores ({extras.length})</summary>
                        <div className="spw-disclosure-body spw-tiles">
                            {extras.map(entry => <Tile key={entry.key} label={entry.label} entry={entry} value={entry.display} />)}
                        </div>
                    </details>
                )}
                <p className="spw-caption">pLDDT is not a probability of correctness; ipTM scores interface placement, not binding.</p>
            </section>
        </div>

        {pairMatrix && (
            <details className="spw-disclosure" aria-label="Chain-pair ipTM matrix">
                <summary>
                    Chain-pair ipTM matrix
                    {pairMatrix.topPair && (
                        <span>
                            {' '}· top pair {formatChainDisplay(pairMatrix.topPair.rowChain, chainLabels)} × {formatChainDisplay(pairMatrix.topPair.colChain, chainLabels)}: {pairMatrix.topPair.value.toFixed(3)}
                        </span>
                    )}
                </summary>
                <div className="spw-disclosure-body">
                    <p className="spw-caption">Directional chain-pair ipTM retained as published (no symmetrization). Click an entry to highlight both chains in 3D.</p>
                    <div className="spw-matrix-wrap">
                        <table className="spw-matrix-table">
                            <thead>
                                <tr>
                                    <th>Row \ Col</th>
                                    {pairMatrix.chains.map(col => (
                                        <th key={col.chainId}>{formatChainDisplay(col.chainId, chainLabels)}</th>
                                    ))}
                                </tr>
                            </thead>
                            <tbody>
                                {pairMatrix.chains.map((row, rowIdx) => (
                                    <tr key={row.chainId}>
                                        <th>{formatChainDisplay(row.chainId, chainLabels)}</th>
                                        {pairMatrix.chains.map((col, colIdx) => {
                                            const value = pairMatrix.values[rowIdx]?.[colIdx] ?? null;
                                            const isDiag = rowIdx === colIdx;
                                            return (
                                                <td key={col.chainId} data-diag={isDiag || undefined}>
                                                    <button
                                                        type="button"
                                                        className="spw-matrix-cell"
                                                        onClick={() => {
                                                            const refs: AtomRef[] = [];
                                                            if (row.residues) refs.push(...row.residues);
                                                            if (col.residues && col.chainId !== row.chainId) refs.push(...col.residues);
                                                            if (refs.length > 0) setInspection(refs);
                                                            else highlightChain(row.chainId);
                                                        }}
                                                    >
                                                        {value !== null ? value.toFixed(3) : '—'}
                                                    </button>
                                                </td>
                                            );
                                        })}
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                </div>
            </details>
        )}

        <section className="spw-card" aria-label="Per-residue pLDDT">
            <div className="spw-card-head">
                <h3 className="spw-heading">Per-residue pLDDT · {label}</h3>
                {chainRangeSummaries.length > 0 && (
                    <div className="spw-chain-ranges" aria-label="Named chain residue ranges">
                        {chainRangeSummaries.map((range) => (
                            <button
                                key={range.chainId}
                                type="button"
                                className="spw-chain-range-btn"
                                onClick={() => highlightChain(range.chainId)}
                            >
                                <span className="spw-chain-swatch" style={{ background: range.color }} aria-hidden />
                                <span>{range.displayLabel}</span>
                                <span>({range.first}–{range.last}{range.avgPlddt != null ? ` · ${range.avgPlddt.toFixed(1)}` : ''})</span>
                            </button>
                        ))}
                    </div>
                )}
            </div>
            {Object.keys(labeledChains).length
                ? <ConfidenceProfile chainMetrics={labeledChains} height={220} onInspect={ref => setInspection([ref])} />
                : <p role="status" className="spw-caption">{residue.isPending || chain.isPending ? 'Loading confidence…' : profile.reason ?? 'Per-residue confidence was not retained.'}</p>}
            {Object.keys(labeledChains).length > 0 && <p className="spw-caption">{profile.description.replace(/\.$/, '')}. Click a residue to highlight it in the viewer; drag to zoom.</p>}
            {inspection.length > 0 && (
                <p className="spw-caption" aria-label="Overview confidence selection">
                    Highlighted {inspection.slice(0, 6).map(ref => `${ref.authAsymId ?? ref.labelAsymId ?? ''}:${ref.authSeqId ?? ref.labelSeqId}${ref.insertionCode ?? ''}`).join(', ')}
                    {inspection.length > 6 ? ` (+${inspection.length - 6} more)` : ''}{' '}
                    <button type="button" className="underline" onClick={() => { setInspection([]); setFocusedChainId(null); }}>Clear</button>
                </p>
            )}
        </section>
    </>;
}
