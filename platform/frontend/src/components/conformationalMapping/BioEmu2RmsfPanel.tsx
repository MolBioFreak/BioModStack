import { useCallback, useMemo, useState } from 'react';
import { Download } from 'lucide-react';
import { canonicalResidueRefKey, type ResidueRef } from '../../structureViewer/contracts/structureIdentity';
import type { MetricLayer, MetricValue } from '../../structureViewer/metrics/metricContracts';

export type CmBioEmu2RmsfStatus = 'available' | 'insufficient_conformers' | 'unavailable';

export interface CmBioEmu2RmsfSummary {
    mean_rmsf_angstrom: number;
    median_rmsf_angstrom: number;
    min_rmsf_angstrom: number;
    max_rmsf_angstrom: number;
    peak_chain_id: string;
    peak_seq_id: number;
    peak_res_name: string;
}

export interface CmBioEmu2RmsfResidue {
    chain_id: string;
    auth_chain_id: string;
    seq_id: number;
    auth_seq_id: number;
    res_name: string;
    rmsf_angstrom: number;
}

export interface CmBioEmu2RmsfRollout {
    rollout_id: string;
    label: string;
    n_conformers: number;
    rmsf_angstrom: number[];
}

export interface CmBioEmu2RmsfCluster {
    cluster_id: string;
    label: string;
    n_conformers: number;
    rmsf_angstrom: number[];
}

export interface CmBioEmu2RmsfMobileRegion {
    chain_id: string;
    start_seq_id: number;
    end_seq_id: number;
    start_res_name: string;
    end_res_name: string;
    mean_rmsf_angstrom: number;
    max_rmsf_angstrom: number;
    peak_seq_id: number;
    peak_res_name: string;
}

export interface CmBioEmu2RmsfResponse {
    schema_name: 'bioemu2_rmsf';
    schema_version: 1;
    status: CmBioEmu2RmsfStatus;
    reason: string | null;
    request_id: string;
    atom_selection: string;
    units: string;
    alignment_method: string;
    reference_candidate_id: string | null;
    n_conformers: number;
    n_residues: number;
    summary: CmBioEmu2RmsfSummary | null;
    residues: CmBioEmu2RmsfResidue[];
    rollouts: CmBioEmu2RmsfRollout[];
    clusters: CmBioEmu2RmsfCluster[];
    mobile_regions: CmBioEmu2RmsfMobileRegion[];
}

export type BioEmu2RmsfScope =
    | { readonly kind: 'all' }
    | { readonly kind: 'rollout'; readonly rolloutId: string }
    | { readonly kind: 'cluster'; readonly clusterId: string };

export type BioEmu2RmsfResidueMetricLayer = Extract<
    MetricLayer,
    { readonly descriptor: { readonly dimension: 'residue-scalar' } }
>;

/** Continuous blue -> teal -> amber -> red ramp shared between the 2D RMSF chart and 3D Mol* layer. */
export const BIOEMU2_RMSF_PALETTE = [
    '#2563eb',
    '#0d9488',
    '#f59e0b',
    '#dc2626',
] as const;

const parseHexRgb = (hex: string): [number, number, number] => {
    const clean = hex.replace('#', '');
    const packed = Number.parseInt(clean, 16);
    return [(packed >> 16) & 255, (packed >> 8) & 255, packed & 255];
};

const PALETTE_RGB = BIOEMU2_RMSF_PALETTE.map(parseHexRgb);

export function rmsfRampColor(value: number, min: number, max: number): string {
    const span = max > min ? max - min : 1;
    const frac = Math.max(0, Math.min(1, (value - min) / span));
    const scaled = frac * (PALETTE_RGB.length - 1);
    const lo = Math.floor(scaled);
    const hi = Math.min(PALETTE_RGB.length - 1, lo + 1);
    const t = scaled - lo;
    const c0 = PALETTE_RGB[lo];
    const c1 = PALETTE_RGB[hi];
    const r = Math.round(c0[0] + (c1[0] - c0[0]) * t);
    const g = Math.round(c0[1] + (c1[1] - c0[1]) * t);
    const b = Math.round(c0[2] + (c1[2] - c0[2]) * t);
    return `rgb(${r}, ${g}, ${b})`;
}

const residueToRef = (residue: CmBioEmu2RmsfResidue, documentId: string): ResidueRef => ({
    documentId,
    labelAsymId: residue.chain_id,
    authAsymId: residue.auth_chain_id || residue.chain_id,
    labelSeqId: residue.seq_id,
    authSeqId: Number.isInteger(residue.auth_seq_id) ? residue.auth_seq_id : residue.seq_id,
    componentId: residue.res_name || undefined,
});

interface ResolvedScopeSeries {
    readonly scopeKind: 'all' | 'rollout' | 'cluster';
    readonly scopeId: string;
    readonly scopeLabel: string;
    readonly nConformers: number;
    readonly values: readonly (number | null)[];
}

const resolveScopeSeries = (
    rmsf: CmBioEmu2RmsfResponse,
    scope: BioEmu2RmsfScope,
): ResolvedScopeSeries => {
    if (scope.kind === 'rollout') {
        const found = rmsf.rollouts.find((item) => item.rollout_id === scope.rolloutId) ?? rmsf.rollouts[0];
        if (found) {
            return {
                scopeKind: 'rollout',
                scopeId: found.rollout_id,
                scopeLabel: found.label,
                nConformers: found.n_conformers,
                values: rmsf.residues.map((_, idx) => {
                    const v = found.rmsf_angstrom[idx];
                    return typeof v === 'number' && Number.isFinite(v) ? v : null;
                }),
            };
        }
    }
    if (scope.kind === 'cluster') {
        const found = rmsf.clusters.find((item) => item.cluster_id === scope.clusterId) ?? rmsf.clusters[0];
        if (found) {
            return {
                scopeKind: 'cluster',
                scopeId: found.cluster_id,
                scopeLabel: found.label,
                nConformers: found.n_conformers,
                values: rmsf.residues.map((_, idx) => {
                    const v = found.rmsf_angstrom[idx];
                    return typeof v === 'number' && Number.isFinite(v) ? v : null;
                }),
            };
        }
    }
    return {
        scopeKind: 'all',
        scopeId: 'all',
        scopeLabel: 'All conformers',
        nConformers: rmsf.n_conformers,
        values: rmsf.residues.map((res) => (Number.isFinite(res.rmsf_angstrom) ? res.rmsf_angstrom : null)),
    };
};

/**
 * Build a StructureViewerHost residue-scalar MetricLayer for BioEmu2 per-residue CA-RMSF.
 * Guaranteed to pass MetricRegistry validation when rmsf.status === 'available' and finite values exist.
 */
export function buildBioEmu2RmsfMetricLayer(
    rmsf: CmBioEmu2RmsfResponse | null | undefined,
    scope: BioEmu2RmsfScope = { kind: 'all' },
    options?: { readonly documentId?: string },
): BioEmu2RmsfResidueMetricLayer | null {
    if (!rmsf || rmsf.status !== 'available' || rmsf.residues.length === 0) return null;
    const documentId = options?.documentId?.trim() || 'primary';
    const resolved = resolveScopeSeries(rmsf, scope);

    const seenKeys = new Set<string>();
    const metricValues: MetricValue<ResidueRef>[] = [];
    const finiteNums: number[] = [];

    for (let i = 0; i < rmsf.residues.length; i += 1) {
        const residue = rmsf.residues[i];
        if (!residue.chain_id || !Number.isInteger(residue.seq_id)) continue;
        const identity = residueToRef(residue, documentId);
        const key = canonicalResidueRefKey(identity);
        if (seenKeys.has(key)) continue;
        seenKeys.add(key);
        const raw = resolved.values[i];
        if (typeof raw === 'number' && Number.isFinite(raw)) {
            finiteNums.push(raw);
            metricValues.push({ identity, value: raw });
        } else {
            metricValues.push({ identity, value: null, missingness: 'not_computed' });
        }
    }

    if (finiteNums.length === 0) return null;
    const maxVal = Math.max(...finiteNums);
    const domainMax = Math.max(maxVal, 0.5);

    return {
        descriptor: {
            id: 'bioemu2-ca-rmsf',
            label: 'Backbone CA-RMSF (Å)',
            dimension: 'residue-scalar',
            units: 'Å',
            direction: 'neutral',
            description: `Per-residue CA root-mean-square fluctuation (${resolved.scopeLabel}, n=${resolved.nConformers} conformers).`,
            valueRange: [0, domainMax],
            projectionPolicy: 'direct',
            normalization: 'linear',
            palette: {
                colors: [...BIOEMU2_RMSF_PALETTE],
                domain: [0, domainMax],
                missingColor: '#475569',
            },
            provenance: {
                source: 'bioemu2_ca_rmsf',
                parameters: {
                    request_id: rmsf.request_id,
                    atom_selection: rmsf.atom_selection,
                    alignment_method: rmsf.alignment_method,
                    scope_kind: resolved.scopeKind,
                    scope_id: resolved.scopeId,
                    n_conformers: resolved.nConformers,
                },
            },
        },
        values: metricValues,
    };
}

const DQUOTE = String.fromCharCode(34);
const NEWLINE = String.fromCharCode(10);
const CARRIAGE = String.fromCharCode(13);

const csvEscape = (value: string | number): string => {
    const str = String(value);
    if (str.includes(',') || str.includes(DQUOTE) || str.includes(NEWLINE) || str.includes(CARRIAGE)) {
        return `${DQUOTE}${str.split(DQUOTE).join(DQUOTE + DQUOTE)}${DQUOTE}`;
    }
    return str;
};

/** Format Contract 1 CSV: scope,scope_id,chain_id,seq_id,res_name,rmsf_angstrom,n_conformers */
export function formatBioEmu2RmsfCsv(rmsf: CmBioEmu2RmsfResponse): string {
    const lines: string[] = ['scope,scope_id,chain_id,seq_id,res_name,rmsf_angstrom,n_conformers'];
    for (const res of rmsf.residues) {
        lines.push([
            'all',
            'all',
            csvEscape(res.chain_id),
            res.seq_id,
            csvEscape(res.res_name),
            res.rmsf_angstrom.toFixed(6),
            rmsf.n_conformers,
        ].join(','));
    }
    for (const rollout of rmsf.rollouts) {
        for (let i = 0; i < rmsf.residues.length; i += 1) {
            const res = rmsf.residues[i];
            const val = rollout.rmsf_angstrom[i];
            if (typeof val !== 'number' || !Number.isFinite(val)) continue;
            lines.push([
                'rollout',
                csvEscape(rollout.rollout_id),
                csvEscape(res.chain_id),
                res.seq_id,
                csvEscape(res.res_name),
                val.toFixed(6),
                rollout.n_conformers,
            ].join(','));
        }
    }
    for (const cluster of rmsf.clusters) {
        for (let i = 0; i < rmsf.residues.length; i += 1) {
            const res = rmsf.residues[i];
            const val = cluster.rmsf_angstrom[i];
            if (typeof val !== 'number' || !Number.isFinite(val)) continue;
            lines.push([
                'cluster',
                csvEscape(cluster.cluster_id),
                csvEscape(res.chain_id),
                res.seq_id,
                csvEscape(res.res_name),
                val.toFixed(6),
                cluster.n_conformers,
            ].join(','));
        }
    }
    return `${lines.join(NEWLINE)}${NEWLINE}`;
}

const downloadTextFile = (content: string, mimeType: string, filename: string): void => {
    const blob = new Blob([content], { type: mimeType });
    const url = URL.createObjectURL(blob);
    try {
        const link = document.createElement('a');
        link.href = url;
        link.download = filename;
        link.click();
    } finally {
        URL.revokeObjectURL(url);
    }
};

const computeSeriesStats = (
    residues: readonly CmBioEmu2RmsfResidue[],
    values: readonly (number | null)[],
): CmBioEmu2RmsfSummary | null => {
    const pairs: Array<{ residue: CmBioEmu2RmsfResidue; value: number }> = [];
    for (let i = 0; i < residues.length; i += 1) {
        const val = values[i];
        if (typeof val === 'number' && Number.isFinite(val)) {
            pairs.push({ residue: residues[i], value: val });
        }
    }
    if (pairs.length === 0) return null;
    const sortedVals = pairs.map((p) => p.value).sort((a, b) => a - b);
    const mid = Math.floor(sortedVals.length / 2);
    const median = sortedVals.length % 2 === 1
        ? sortedVals[mid]
        : (sortedVals[mid - 1] + sortedVals[mid]) / 2;
    const sum = sortedVals.reduce((acc, v) => acc + v, 0);
    let peak = pairs[0];
    for (const pair of pairs) {
        if (pair.value > peak.value) peak = pair;
    }
    return {
        mean_rmsf_angstrom: sum / pairs.length,
        median_rmsf_angstrom: median,
        min_rmsf_angstrom: sortedVals[0],
        max_rmsf_angstrom: sortedVals[sortedVals.length - 1],
        peak_chain_id: peak.residue.chain_id,
        peak_seq_id: peak.residue.seq_id,
        peak_res_name: peak.residue.res_name,
    };
};

const buildYAxisTicks = (maxVal: number): number[] => {
    const top = Math.max(maxVal, 0.5);
    const count = 4;
    const ticks: number[] = [];
    for (let i = 0; i <= count; i += 1) {
        ticks.push((top * i) / count);
    }
    return ticks;
};

const formatTick = (value: number): string => {
    if (Math.abs(value) < 1e-9) return '0';
    if (value >= 10) return value.toFixed(1);
    return value.toFixed(2);
};

export interface BioEmu2RmsfPanelProps {
    readonly rmsf: CmBioEmu2RmsfResponse | null | undefined;
    readonly loading?: boolean;
    readonly error?: string | null;
    readonly documentId?: string;
    readonly scope?: BioEmu2RmsfScope;
    readonly onScopeChange?: (scope: BioEmu2RmsfScope) => void;
    readonly onSelectResidues?: (residues: readonly ResidueRef[]) => void;
    readonly colorByRmsf?: boolean;
    readonly onColorByRmsfChange?: (enabled: boolean) => void;
    readonly jsonDownloadUrl?: string;
    readonly csvDownloadUrl?: string;
    readonly selectedResidues?: readonly ResidueRef[];
}

const CHART_WIDTH = 720;
const CHART_HEIGHT = 230;
const PAD_LEFT = 54;
const PAD_RIGHT = 20;
const PAD_TOP = 18;
const PAD_BOTTOM = 40;
const PLOT_W = CHART_WIDTH - PAD_LEFT - PAD_RIGHT;
const PLOT_H = CHART_HEIGHT - PAD_TOP - PAD_BOTTOM;

export function BioEmu2RmsfPanel({
    rmsf,
    loading = false,
    error = null,
    documentId = 'primary',
    scope: controlledScope,
    onScopeChange,
    onSelectResidues,
    colorByRmsf,
    onColorByRmsfChange,
    jsonDownloadUrl,
    csvDownloadUrl,
    selectedResidues,
}: BioEmu2RmsfPanelProps) {
    const [localScope, setLocalScope] = useState<BioEmu2RmsfScope>({ kind: 'all' });
    const [hoveredIndex, setHoveredIndex] = useState<number | null>(null);

    const rawScope = controlledScope ?? localScope;

    const hasRollouts = Boolean(rmsf && rmsf.rollouts.length > 0);
    const hasClusters = Boolean(rmsf && rmsf.clusters.length > 0);

    const activeScope = useMemo<BioEmu2RmsfScope>(() => {
        if (rawScope.kind === 'rollout' && hasRollouts) {
            const exists = rmsf!.rollouts.some((r) => r.rollout_id === rawScope.rolloutId);
            return { kind: 'rollout', rolloutId: exists ? rawScope.rolloutId : rmsf!.rollouts[0].rollout_id };
        }
        if (rawScope.kind === 'cluster' && hasClusters) {
            const exists = rmsf!.clusters.some((c) => c.cluster_id === rawScope.clusterId);
            return { kind: 'cluster', clusterId: exists ? rawScope.clusterId : rmsf!.clusters[0].cluster_id };
        }
        return { kind: 'all' };
    }, [hasClusters, hasRollouts, rawScope, rmsf]);

    const commitScope = useCallback((next: BioEmu2RmsfScope) => {
        setLocalScope(next);
        onScopeChange?.(next);
    }, [onScopeChange]);

    const selectedKeySet = useMemo(() => {
        const set = new Set<string>();
        for (const ref of selectedResidues ?? []) {
            set.add(`${ref.labelAsymId ?? ref.authAsymId ?? ''}:${ref.labelSeqId ?? ref.authSeqId ?? ''}`);
        }
        return set;
    }, [selectedResidues]);

    const resolvedSeries = useMemo(
        () => (rmsf && rmsf.status === 'available' ? resolveScopeSeries(rmsf, activeScope) : null),
        [activeScope, rmsf],
    );

    const activeStats = useMemo(() => {
        if (!rmsf || !resolvedSeries) return null;
        if (resolvedSeries.scopeKind === 'all' && rmsf.summary) return rmsf.summary;
        return computeSeriesStats(rmsf.residues, resolvedSeries.values);
    }, [resolvedSeries, rmsf]);

    const rankedRegions = useMemo(() => {
        if (!rmsf?.mobile_regions.length) return [];
        return [...rmsf.mobile_regions].sort((a, b) => {
            if (b.max_rmsf_angstrom !== a.max_rmsf_angstrom) return b.max_rmsf_angstrom - a.max_rmsf_angstrom;
            if (b.mean_rmsf_angstrom !== a.mean_rmsf_angstrom) return b.mean_rmsf_angstrom - a.mean_rmsf_angstrom;
            return a.start_seq_id - b.start_seq_id;
        });
    }, [rmsf?.mobile_regions]);

    const handleSelectRegion = useCallback((region: CmBioEmu2RmsfMobileRegion) => {
        if (!onSelectResidues || !rmsf) return;
        const matched = rmsf.residues
            .filter((res) => res.chain_id === region.chain_id && res.seq_id >= region.start_seq_id && res.seq_id <= region.end_seq_id)
            .map((res) => residueToRef(res, documentId));
        if (matched.length > 0) {
            onSelectResidues(matched);
            return;
        }
        const fallback: ResidueRef[] = [];
        for (let seq = region.start_seq_id; seq <= region.end_seq_id; seq += 1) {
            fallback.push({
                documentId,
                labelAsymId: region.chain_id,
                authAsymId: region.chain_id,
                labelSeqId: seq,
                authSeqId: seq,
            });
        }
        onSelectResidues(fallback);
    }, [documentId, onSelectResidues, rmsf]);

    const handleDownloadJson = () => {
        if (!rmsf) return;
        downloadTextFile(
            JSON.stringify(rmsf, null, 2),
            'application/json',
            `bioemu2-${rmsf.request_id}-rmsf.json`,
        );
    };

    const handleDownloadCsv = () => {
        if (!rmsf) return;
        downloadTextFile(
            formatBioEmu2RmsfCsv(rmsf),
            'text/csv;charset=utf-8',
            `bioemu2-${rmsf.request_id}-rmsf.csv`,
        );
    };

    if (loading) {
        return (
            <section
                data-bioemu2-rmsf-panel="loading"
                className="rounded-2xl border border-slate-800 bg-slate-900/75 p-4 text-xs text-slate-400"
            >
                Computing per-residue CA-RMSF flexibility profile…
            </section>
        );
    }

    if (error) {
        return (
            <section
                role="alert"
                data-bioemu2-rmsf-panel="error"
                className="rounded-2xl border border-rose-500/35 bg-rose-950/30 p-4 text-xs text-rose-200"
            >
                BioEmu2 CA-RMSF unavailable: {error}
            </section>
        );
    }

    if (!rmsf) {
        return (
            <section
                data-bioemu2-rmsf-panel="empty"
                className="rounded-2xl border border-slate-800 bg-slate-900/75 p-4 text-xs text-slate-400"
            >
                Per-residue CA-RMSF profile is not available for this request.
            </section>
        );
    }

    if (rmsf.status !== 'available' || !resolvedSeries || rmsf.residues.length === 0) {
        return (
            <section
                role="status"
                data-bioemu2-rmsf-panel={rmsf.status}
                className="rounded-2xl border border-slate-800 bg-slate-900/75 p-4 text-xs text-slate-300 space-y-1"
            >
                <div className="font-semibold text-white">Per-residue CA-RMSF flexibility</div>
                <p className="text-slate-400">
                    {rmsf.status === 'insufficient_conformers'
                        ? 'At least 2 aligned conformers are required to compute per-residue CA-RMSF.'
                        : 'Per-residue CA-RMSF is unavailable for this ensemble.'}
                    {rmsf.reason ? ` (${rmsf.reason})` : ''}
                </p>
            </section>
        );
    }

    const residues = rmsf.residues;
    const values = resolvedSeries.values;
    const finiteValues = values.filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
    const rawMax = finiteValues.length > 0 ? Math.max(...finiteValues) : 1;
    const yMax = Math.max(rawMax * 1.12, 0.5);
    const colorDomainMax = Math.max(rawMax, 0.5);
    const yTicks = buildYAxisTicks(yMax);

    const barStep = PLOT_W / Math.max(1, residues.length);
    const barWidth = Math.max(1.5, Math.min(18, barStep * 0.78));
    const xForIndex = (idx: number): number => PAD_LEFT + (idx + 0.5) * barStep;
    const yForValue = (val: number): number => PAD_TOP + PLOT_H - (Math.max(0, val) / yMax) * PLOT_H;

    const polylinePoints = residues
        .map((_, idx) => {
            const v = values[idx];
            if (typeof v !== 'number' || !Number.isFinite(v)) return null;
            return `${xForIndex(idx).toFixed(2)},${yForValue(v).toFixed(2)}`;
        })
        .filter((pt): pt is string => pt !== null)
        .join(' ');

    const baselinePoints = resolvedSeries.scopeKind !== 'all'
        ? residues
            .map((res, idx) => (
                Number.isFinite(res.rmsf_angstrom)
                    ? `${xForIndex(idx).toFixed(2)},${yForValue(res.rmsf_angstrom).toFixed(2)}`
                    : null
            ))
            .filter((pt): pt is string => pt !== null)
            .join(' ')
        : '';

    const xTickCount = Math.min(residues.length, 8);
    const xTickIndices: number[] = [];
    if (residues.length === 1) {
        xTickIndices.push(0);
    } else if (xTickCount > 1) {
        for (let i = 0; i < xTickCount; i += 1) {
            const idx = Math.round((i * (residues.length - 1)) / (xTickCount - 1));
            if (xTickIndices[xTickIndices.length - 1] !== idx) xTickIndices.push(idx);
        }
    }

    const chainBoundaries: Array<{ index: number; chainId: string }> = [];
    const uniqueChains = new Set(residues.map((r) => r.chain_id));
    if (uniqueChains.size > 1) {
        for (let i = 1; i < residues.length; i += 1) {
            if (residues[i].chain_id !== residues[i - 1].chain_id) {
                chainBoundaries.push({ index: i, chainId: residues[i].chain_id });
            }
        }
    }

    const hoveredResidue = hoveredIndex !== null ? residues[hoveredIndex] ?? null : null;
    const hoveredValue = hoveredIndex !== null ? values[hoveredIndex] ?? null : null;
    const meanY = activeStats ? yForValue(activeStats.mean_rmsf_angstrom) : null;

    return (
        <section
            data-bioemu2-rmsf-panel="available"
            data-bioemu2-rmsf-scope={resolvedSeries.scopeKind}
            aria-label="BioEmu2 per-residue CA-RMSF flexibility"
            className="rounded-2xl border border-slate-800 bg-slate-900/75 p-4 space-y-4"
        >
            <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-800 pb-3">
                <div>
                    <div className="flex flex-wrap items-center gap-2">
                        <h3 className="text-sm font-semibold text-white">
                            Backbone CA-RMSF flexibility
                        </h3>
                        <span className="rounded border border-slate-700 bg-slate-950/70 px-2 py-0.5 font-mono text-[10px] text-slate-300">
                            {rmsf.atom_selection} · {resolvedSeries.nConformers} conformers · {rmsf.n_residues} residues
                        </span>
                    </div>
                    <p className="mt-1 text-[11px] text-slate-400">
                        Per-residue backbone root-mean-square fluctuation ({rmsf.alignment_method.replace(/_/g, ' ')}). Click any residue bar or mobile region to highlight in 3D.
                    </p>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                    {onColorByRmsfChange && (
                        <button
                            type="button"
                            data-bioemu2-rmsf-color-toggle="true"
                            aria-pressed={Boolean(colorByRmsf)}
                            onClick={() => onColorByRmsfChange(!colorByRmsf)}
                            className={`rounded-lg border px-2.5 py-1 text-[11px] font-medium transition-colors ${
                                colorByRmsf
                                    ? 'border-sky-400/50 bg-sky-500/20 text-sky-100'
                                    : 'border-slate-700 bg-slate-950/80 text-slate-300 hover:border-slate-500'
                            }`}
                        >
                            {colorByRmsf ? '3D colored by CA-RMSF' : 'Color 3D by CA-RMSF'}
                        </button>
                    )}

                    {jsonDownloadUrl ? (
                        <a
                            href={jsonDownloadUrl}
                            download
                            data-bioemu2-rmsf-download="json"
                            className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950/80 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-slate-500 hover:bg-slate-800"
                        >
                            <Download className="h-3 w-3" aria-hidden="true" />
                            Download JSON
                        </a>
                    ) : (
                        <button
                            type="button"
                            data-bioemu2-rmsf-download="json"
                            onClick={handleDownloadJson}
                            className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950/80 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-slate-500 hover:bg-slate-800"
                        >
                            <Download className="h-3 w-3" aria-hidden="true" />
                            Download JSON
                        </button>
                    )}

                    {csvDownloadUrl ? (
                        <a
                            href={csvDownloadUrl}
                            download
                            data-bioemu2-rmsf-download="csv"
                            className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950/80 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-slate-500 hover:bg-slate-800"
                        >
                            <Download className="h-3 w-3" aria-hidden="true" />
                            Download CSV
                        </a>
                    ) : (
                        <button
                            type="button"
                            data-bioemu2-rmsf-download="csv"
                            onClick={handleDownloadCsv}
                            className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950/80 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-slate-500 hover:bg-slate-800"
                        >
                            <Download className="h-3 w-3" aria-hidden="true" />
                            Download CSV
                        </button>
                    )}
                </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="inline-flex rounded-lg border border-slate-700 bg-slate-950/70 p-0.5" role="tablist" aria-label="CA-RMSF scope">
                    <button
                        type="button"
                        role="tab"
                        aria-selected={activeScope.kind === 'all'}
                        data-rmsf-scope-tab="all"
                        onClick={() => commitScope({ kind: 'all' })}
                        className={`rounded-md px-2.5 py-1 text-[11px] font-medium transition-colors ${
                            activeScope.kind === 'all'
                                ? 'bg-sky-500/20 text-sky-200 border border-sky-400/40'
                                : 'text-slate-400 hover:text-slate-200 border border-transparent'
                        }`}
                    >
                        All conformers
                    </button>
                    {hasRollouts && (
                        <button
                            type="button"
                            role="tab"
                            aria-selected={activeScope.kind === 'rollout'}
                            data-rmsf-scope-tab="rollout"
                            onClick={() => commitScope({ kind: 'rollout', rolloutId: rmsf.rollouts[0].rollout_id })}
                            className={`rounded-md px-2.5 py-1 text-[11px] font-medium transition-colors ${
                                activeScope.kind === 'rollout'
                                    ? 'bg-sky-500/20 text-sky-200 border border-sky-400/40'
                                    : 'text-slate-400 hover:text-slate-200 border border-transparent'
                            }`}
                        >
                            Per rollout ({rmsf.rollouts.length})
                        </button>
                    )}
                    {hasClusters && (
                        <button
                            type="button"
                            role="tab"
                            aria-selected={activeScope.kind === 'cluster'}
                            data-rmsf-scope-tab="cluster"
                            onClick={() => commitScope({ kind: 'cluster', clusterId: rmsf.clusters[0].cluster_id })}
                            className={`rounded-md px-2.5 py-1 text-[11px] font-medium transition-colors ${
                                activeScope.kind === 'cluster'
                                    ? 'bg-sky-500/20 text-sky-200 border border-sky-400/40'
                                    : 'text-slate-400 hover:text-slate-200 border border-transparent'
                            }`}
                        >
                            Per cluster ({rmsf.clusters.length})
                        </button>
                    )}
                </div>

                {activeScope.kind === 'rollout' && rmsf.rollouts.length > 0 && (
                    <label className="inline-flex items-center gap-1.5 text-[11px] text-slate-400">
                        <span>Rollout</span>
                        <select
                            aria-label="RMSF rollout scope"
                            data-rmsf-rollout-select="true"
                            value={activeScope.rolloutId}
                            onChange={(event) => commitScope({ kind: 'rollout', rolloutId: event.target.value })}
                            className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-100"
                        >
                            {rmsf.rollouts.map((rollout) => (
                                <option key={rollout.rollout_id} value={rollout.rollout_id}>
                                    {rollout.label} ({rollout.n_conformers})
                                </option>
                            ))}
                        </select>
                    </label>
                )}

                {activeScope.kind === 'cluster' && rmsf.clusters.length > 0 && (
                    <label className="inline-flex items-center gap-1.5 text-[11px] text-slate-400">
                        <span>Cluster</span>
                        <select
                            aria-label="RMSF cluster scope"
                            data-rmsf-cluster-select="true"
                            value={activeScope.clusterId}
                            onChange={(event) => commitScope({ kind: 'cluster', clusterId: event.target.value })}
                            className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-100"
                        >
                            {rmsf.clusters.map((cluster) => (
                                <option key={cluster.cluster_id} value={cluster.cluster_id}>
                                    {cluster.label} ({cluster.n_conformers})
                                </option>
                            ))}
                        </select>
                    </label>
                )}
            </div>

            {activeStats && (
                <div className="grid grid-cols-2 gap-2 text-xs sm:grid-cols-4">
                    <div className="rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2">
                        <div className="text-[10px] uppercase tracking-wider text-slate-500">Mean CA-RMSF</div>
                        <div className="mt-0.5 font-mono text-sm font-semibold text-white">
                            {activeStats.mean_rmsf_angstrom.toFixed(2)} Å
                        </div>
                    </div>
                    <div className="rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2">
                        <div className="text-[10px] uppercase tracking-wider text-slate-500">Median CA-RMSF</div>
                        <div className="mt-0.5 font-mono text-sm font-semibold text-white">
                            {activeStats.median_rmsf_angstrom.toFixed(2)} Å
                        </div>
                    </div>
                    <div className="rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2">
                        <div className="text-[10px] uppercase tracking-wider text-slate-500">Max CA-RMSF</div>
                        <div className="mt-0.5 font-mono text-sm font-semibold text-rose-300">
                            {activeStats.max_rmsf_angstrom.toFixed(2)} Å
                        </div>
                    </div>
                    <div className="rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2">
                        <div className="text-[10px] uppercase tracking-wider text-slate-500">Most mobile residue</div>
                        <div className="mt-0.5 font-mono text-sm font-semibold text-amber-300">
                            {activeStats.peak_chain_id}:{activeStats.peak_res_name}{activeStats.peak_seq_id}
                        </div>
                    </div>
                </div>
            )}

            <div className="rounded-xl border border-slate-800 bg-slate-950/80 p-3 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                    <span className="font-medium text-slate-300">
                        {resolvedSeries.scopeLabel}
                    </span>
                    <div
                        data-bioemu2-rmsf-hover-readout="true"
                        className="min-h-[16px] font-mono text-[11px] text-slate-300"
                    >
                        {hoveredResidue ? (
                            <span>
                                Chain {hoveredResidue.chain_id} · {hoveredResidue.res_name} {hoveredResidue.seq_id}
                                {hoveredResidue.auth_seq_id !== hoveredResidue.seq_id ? ` (auth ${hoveredResidue.auth_seq_id})` : ''}
                                {' · '}
                                <strong className="text-sky-300">
                                    {hoveredValue !== null ? `${hoveredValue.toFixed(3)} Å` : 'n/a'}
                                </strong>
                            </span>
                        ) : (
                            <span className="text-slate-500">Hover or click a residue bar to inspect &amp; highlight in 3D</span>
                        )}
                    </div>
                </div>

                <svg
                    viewBox={`0 0 ${CHART_WIDTH} ${CHART_HEIGHT}`}
                    role="img"
                    aria-label="Per-residue backbone CA-RMSF chart"
                    data-bioemu2-rmsf-chart="true"
                    className="w-full h-auto select-none"
                    onMouseLeave={() => setHoveredIndex(null)}
                >
                    {yTicks.map((tick, idx) => {
                        const y = yForValue(tick);
                        return (
                            <g key={idx}>
                                <line
                                    x1={PAD_LEFT}
                                    x2={CHART_WIDTH - PAD_RIGHT}
                                    y1={y}
                                    y2={y}
                                    stroke="#1e293b"
                                    strokeWidth={1}
                                />
                                <text
                                    x={PAD_LEFT - 8}
                                    y={y + 3.5}
                                    textAnchor="end"
                                    fill="#94a3b8"
                                    fontSize={10}
                                    fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                                >
                                    {formatTick(tick)}
                                </text>
                            </g>
                        );
                    })}

                    {chainBoundaries.map((boundary) => {
                        const x = PAD_LEFT + boundary.index * barStep;
                        return (
                            <g key={`${boundary.chainId}-${boundary.index}`}>
                                <line
                                    x1={x}
                                    x2={x}
                                    y1={PAD_TOP}
                                    y2={PAD_TOP + PLOT_H}
                                    stroke="#475569"
                                    strokeDasharray="3 3"
                                    strokeWidth={1}
                                />
                                <text
                                    x={x + 4}
                                    y={PAD_TOP + 10}
                                    fill="#94a3b8"
                                    fontSize={9}
                                >
                                    Chain {boundary.chainId}
                                </text>
                            </g>
                        );
                    })}

                    {meanY !== null && (
                        <g>
                            <line
                                x1={PAD_LEFT}
                                x2={CHART_WIDTH - PAD_RIGHT}
                                y1={meanY}
                                y2={meanY}
                                stroke="#38bdf8"
                                strokeOpacity={0.45}
                                strokeDasharray="4 3"
                                strokeWidth={1}
                            />
                        </g>
                    )}

                    {baselinePoints && (
                        <polyline
                            fill="none"
                            stroke="#64748b"
                            strokeOpacity={0.55}
                            strokeDasharray="3 3"
                            strokeWidth={1.25}
                            points={baselinePoints}
                            pointerEvents="none"
                        />
                    )}

                    <g data-bioemu2-rmsf-bars="true">
                        {residues.map((residue, idx) => {
                            const val = values[idx];
                            const numericVal = typeof val === 'number' && Number.isFinite(val) ? val : 0;
                            const cx = xForIndex(idx);
                            const y = yForValue(numericVal);
                            const height = Math.max(1, PAD_TOP + PLOT_H - y);
                            const isHovered = hoveredIndex === idx;
                            const isSelected = selectedKeySet.has(`${residue.chain_id}:${residue.seq_id}`);
                            const fill = val !== null
                                ? rmsfRampColor(numericVal, 0, colorDomainMax)
                                : '#334155';
                            return (
                                <rect
                                    key={`${residue.chain_id}:${residue.seq_id}:${idx}`}
                                    data-rmsf-bar={`${residue.chain_id}:${residue.seq_id}`}
                                    x={cx - barWidth / 2}
                                    y={y}
                                    width={barWidth}
                                    height={height}
                                    rx={Math.min(2, barWidth / 2)}
                                    fill={fill}
                                    fillOpacity={isHovered || isSelected ? 1 : 0.82}
                                    stroke={isSelected ? '#fb923c' : isHovered ? '#f8fafc' : 'none'}
                                    strokeWidth={isSelected || isHovered ? 1.5 : 0}
                                    className="cursor-pointer"
                                    role="button"
                                    tabIndex={0}
                                    aria-label={`Select ${residue.chain_id}:${residue.res_name}${residue.seq_id}, CA-RMSF ${val !== null ? `${val.toFixed(2)} Å` : 'unavailable'}`}
                                    onMouseEnter={() => setHoveredIndex(idx)}
                                    onFocus={() => setHoveredIndex(idx)}
                                    onBlur={() => setHoveredIndex((curr) => (curr === idx ? null : curr))}
                                    onClick={() => onSelectResidues?.([residueToRef(residue, documentId)])}
                                    onKeyDown={(event) => {
                                        if (event.key === 'Enter' || event.key === ' ') {
                                            event.preventDefault();
                                            onSelectResidues?.([residueToRef(residue, documentId)]);
                                        }
                                    }}
                                />
                            );
                        })}
                    </g>

                    {polylinePoints && (
                        <polyline
                            data-bioemu2-rmsf-line="true"
                            fill="none"
                            stroke="#e2e8f0"
                            strokeOpacity={0.75}
                            strokeWidth={1.35}
                            strokeLinejoin="round"
                            points={polylinePoints}
                            pointerEvents="none"
                        />
                    )}

                    <line
                        x1={PAD_LEFT}
                        x2={PAD_LEFT}
                        y1={PAD_TOP}
                        y2={PAD_TOP + PLOT_H}
                        stroke="#475569"
                        strokeWidth={1}
                    />
                    <line
                        x1={PAD_LEFT}
                        x2={CHART_WIDTH - PAD_RIGHT}
                        y1={PAD_TOP + PLOT_H}
                        y2={PAD_TOP + PLOT_H}
                        stroke="#475569"
                        strokeWidth={1}
                    />

                    {xTickIndices.map((idx) => {
                        const res = residues[idx];
                        const x = xForIndex(idx);
                        return (
                            <g key={idx}>
                                <line
                                    x1={x}
                                    x2={x}
                                    y1={PAD_TOP + PLOT_H}
                                    y2={PAD_TOP + PLOT_H + 4}
                                    stroke="#475569"
                                />
                                <text
                                    x={x}
                                    y={PAD_TOP + PLOT_H + 16}
                                    textAnchor="middle"
                                    fill="#94a3b8"
                                    fontSize={10}
                                    fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                                >
                                    {uniqueChains.size > 1 ? `${res.chain_id}:${res.seq_id}` : String(res.seq_id)}
                                </text>
                            </g>
                        );
                    })}

                    <text
                        transform={`translate(15, ${PAD_TOP + PLOT_H / 2}) rotate(-90)`}
                        textAnchor="middle"
                        fill="#cbd5e1"
                        fontSize={11}
                        fontWeight={600}
                    >
                        CA-RMSF (Å)
                    </text>

                    <text
                        x={PAD_LEFT + PLOT_W / 2}
                        y={CHART_HEIGHT - 6}
                        textAnchor="middle"
                        fill="#cbd5e1"
                        fontSize={11}
                        fontWeight={600}
                    >
                        Residue index
                    </text>
                </svg>

                <div className="flex items-center justify-between gap-3 text-[10px] text-slate-400">
                    <span>0.00 Å (rigid)</span>
                    <div
                        className="h-2 flex-1 rounded-full"
                        style={{
                            background: `linear-gradient(to right, ${BIOEMU2_RMSF_PALETTE.join(', ')})`,
                        }}
                        aria-hidden="true"
                    />
                    <span>{colorDomainMax.toFixed(2)} Å (mobile)</span>
                </div>
            </div>

            {rankedRegions.length > 0 && (
                <div className="space-y-2">
                    <div className="flex items-center justify-between">
                        <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                            Top Mobile Regions
                        </h4>
                        <span className="text-[11px] text-slate-500">
                            Click a region to highlight span in 3D
                        </span>
                    </div>
                    <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3" data-bioemu2-mobile-regions="true">
                        {rankedRegions.map((region, rankIdx) => (
                            <button
                                key={`${region.chain_id}:${region.start_seq_id}-${region.end_seq_id}`}
                                type="button"
                                data-rmsf-mobile-region={`${region.chain_id}:${region.start_seq_id}-${region.end_seq_id}`}
                                onClick={() => handleSelectRegion(region)}
                                className="rounded-xl border border-slate-800 bg-slate-950/70 p-3 text-left transition-colors hover:border-amber-400/50 hover:bg-slate-900/90"
                            >
                                <div className="flex items-center justify-between gap-2">
                                    <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-white">
                                        <span className="rounded bg-rose-500/20 px-1.5 py-0.5 font-mono text-[10px] text-rose-200">
                                            #{rankIdx + 1}
                                        </span>
                                        Chain {region.chain_id} · {region.start_res_name}{region.start_seq_id}–{region.end_res_name}{region.end_seq_id}
                                    </span>
                                </div>
                                <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 font-mono text-[11px]">
                                    <span className="text-rose-300">Max {region.max_rmsf_angstrom.toFixed(2)} Å</span>
                                    <span className="text-slate-400">Mean {region.mean_rmsf_angstrom.toFixed(2)} Å</span>
                                </div>
                                <div className="mt-1 text-[10px] text-amber-300/90">
                                    Peak: {region.peak_res_name} {region.peak_seq_id}
                                </div>
                            </button>
                        ))}
                    </div>
                </div>
            )}
        </section>
    );
}
