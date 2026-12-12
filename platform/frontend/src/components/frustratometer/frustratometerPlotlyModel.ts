import type { Data, Layout } from 'plotly.js';
import {
    CANONICAL_AMINO_ACIDS,
    FRUSTRATOMETER_MODES,
    FRUSTRATOMETER_THRESHOLDS,
    classifyFrustrationIndex,
    formatFrustrationStateLabel,
    formatResidueIdentityLabel,
    formatThresholdNote,
    type FrustratometerContactMode,
    type FrustratometerHistogram,
    type FrustratometerMode,
    type FrustratometerModeSummary,
    type FrustratometerModeThreshold,
    type FrustratometerMutationRow,
    type FrustratometerResidueRow,
    type FrustratometerState,
    type FrustratometerSummary,
} from '../../lib/frustratometerApi';
import { FRUSTRATOMETER_HEX } from './frustratometerViewerModel';

export interface FrustratometerSummaryCardMetrics {
    total: number;
    scored: number;
    unavailable: number;
    highlyCount: number;
    neutralCount: number;
    minimallyCount: number;
    meanFrstIndex: number | null;
    medianFrstIndex: number | null;
    stdFrstIndex: number | null;
    minFrstIndex: number | null;
    maxFrstIndex: number | null;
    q1FrstIndex: number | null;
    q3FrstIndex: number | null;
    iqrFrstIndex: number | null;
}

export interface FrustratometerHistogramModel {
    edges: number[];
    counts: number[];
    centers: number[];
    widths: number[];
    binRanges: string[];
}

export interface FrustratometerModeDistributionEntry {
    mode: FrustratometerMode;
    label: string;
    total: number;
    scored: number;
    unavailable: number;
    highlyCount: number;
    neutralCount: number;
    minimallyCount: number;
    mean: number | null;
    median: number | null;
    std: number | null;
    min: number | null;
    max: number | null;
    q1: number | null;
    q3: number | null;
    iqr: number | null;
    hasPrecomputedBox: boolean;
    histogram: FrustratometerHistogramModel | null;
    threshold: FrustratometerModeThreshold;
    thresholdNote: string;
}

export interface FrustratometerAminoAcidDistributionEntry {
    aa: string;
    count: number;
    mean: number | null;
    median: number | null;
    std: number | null;
    min: number | null;
    max: number | null;
    q1: number | null;
    q3: number | null;
    iqr: number | null;
    hasPrecomputedBox: boolean;
    rawScores: number[];
}

export interface FrustratometerMutationClassFractions {
    highly: number;
    neutral: number;
    minimally: number;
    unavailable: number;
    total: number;
}

export interface FrustratometerMutationLandscapeModel {
    aminoAcids: readonly string[];
    residueCount: number;
    mutationRowCount: number;
    heatmapScores: Array<Array<number | null>>;
    heatmapHoverText: string[][];
    heatmapCustomData: Array<Array<[string, string]>>;
    substitutionScores: Record<string, number[]>;
    aminoAcidDistributions: FrustratometerAminoAcidDistributionEntry[];
    hasAnyAminoAcidBoxStats: boolean;
    bestAlternativeDeltas: Array<number | null>;
    worstAlternativeDeltas: Array<number | null>;
    highAlternativeFractions: Array<number | null>;
    minimalAlternativeFractions: Array<number | null>;
    medianAlternativeScores: Array<number | null>;
    hasAnyMedianAlternative: boolean;
    perResidueAlternativesTruncated: boolean;
    nativeVsAlternativeHoverText: string[];
    substitutionClassFractions: Record<string, FrustratometerMutationClassFractions>;
}

export interface FrustratometerPlotlyModel {
    statsReady: boolean;
    statsStatus: string;
    statsUnavailableReason: string | null;
    residueLabels: string[];
    residueKeys: string[];
    residueScores: Array<number | null>;
    residueStates: Array<FrustratometerState>;
    residueHoverText: string[];
    singleresidueSummary: FrustratometerSummaryCardMetrics | null;
    modeDistributions: FrustratometerModeDistributionEntry[];
    hasAnyModeBoxStats: boolean;
    hasAnyModeHistogram: boolean;
    densityMode: 'mutational' | 'configurational' | null;
    densityLabels: string[];
    densityHighly: number[];
    densityNeutral: number[];
    densityMinimally: number[];
    contactModes: Array<{
        mode: FrustratometerContactMode;
        summary: FrustratometerModeSummary;
    }>;
    thresholds: {
        highlyMax: number;
        minimallyMin: number;
    };
    mutationLandscape: FrustratometerMutationLandscapeModel | null;
}

const MODE_LABELS: Readonly<Record<FrustratometerMode, string>> = {
    singleresidue: 'Single-residue',
    mutational: 'Mutational',
    configurational: 'Configurational',
    smooth: 'Smooth (inverted)',
};

export const MODE_PLOT_COLORS: Readonly<Record<FrustratometerMode, string>> = {
    singleresidue: '#06b6d4',
    mutational: '#f59e0b',
    configurational: '#a855f7',
    smooth: '#ec4899',
};

function finiteOrNull(value: number | null | undefined): number | null {
    return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function normalizeState(
    raw: string | null | undefined,
    score: number | null,
): FrustratometerState {
    if (score == null) return 'unavailable';
    if (raw === 'highly' || raw === 'neutral' || raw === 'minimally') return raw;
    return classifyFrustrationIndex('singleresidue', score);
}

function buildHistogramModel(hist: FrustratometerHistogram | null | undefined): FrustratometerHistogramModel | null {
    if (!hist) return null;
    const rawEdges = Array.isArray(hist.edges) && hist.edges.length > 0
        ? hist.edges
        : Array.isArray(hist.bin_edges)
            ? hist.bin_edges
            : [];
    const rawCounts = Array.isArray(hist.counts) ? hist.counts : [];
    if (rawCounts.length === 0 || rawEdges.length < rawCounts.length + 1) {
        return null;
    }
    const edges = rawEdges.filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
    const counts = rawCounts.filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
    if (counts.length === 0 || edges.length < counts.length + 1) {
        return null;
    }
    const centers: number[] = [];
    const widths: number[] = [];
    const binRanges: string[] = [];
    for (let i = 0; i < counts.length; i += 1) {
        const lo = edges[i];
        const hi = edges[i + 1];
        centers.push((lo + hi) / 2);
        const span = hi - lo;
        widths.push(span > 0 ? span : 0.1);
        binRanges.push(`${lo.toFixed(3)} to ${hi.toFixed(3)}`);
    }
    return { edges, counts, centers, widths, binRanges };
}

function toSummaryCardMetrics(summary: FrustratometerModeSummary | undefined): FrustratometerSummaryCardMetrics | null {
    if (!summary) return null;
    return {
        total: summary.total,
        scored: summary.scored,
        unavailable: summary.unavailable,
        highlyCount: summary.highly_count,
        neutralCount: summary.neutral_count,
        minimallyCount: summary.minimally_count,
        meanFrstIndex: finiteOrNull(summary.mean_frst_index),
        medianFrstIndex: finiteOrNull(summary.median_frst_index),
        stdFrstIndex: finiteOrNull(summary.std_frst_index),
        minFrstIndex: finiteOrNull(summary.min_frst_index),
        maxFrstIndex: finiteOrNull(summary.max_frst_index),
        q1FrstIndex: finiteOrNull(summary.q1_frst_index),
        q3FrstIndex: finiteOrNull(summary.q3_frst_index),
        iqrFrstIndex: finiteOrNull(summary.iqr_frst_index),
    };
}

export function buildModeBoxTraces(
    modeDistributions: readonly FrustratometerModeDistributionEntry[],
): Data[] {
    return modeDistributions
        .filter((entry) => entry.hasPrecomputedBox)
        .map((entry) => {
            const color = MODE_PLOT_COLORS[entry.mode];
            return {
                type: 'box',
                name: entry.label,
                x: [entry.label],
                q1: [entry.q1!],
                median: [entry.median!],
                q3: [entry.q3!],
                ...(entry.min != null ? { lowerfence: [entry.min] } : {}),
                ...(entry.max != null ? { upperfence: [entry.max] } : {}),
                ...(entry.mean != null ? { mean: [entry.mean] } : {}),
                ...(entry.std != null ? { sd: [entry.std] } : {}),
                boxpoints: false,
                boxmean: entry.std != null ? 'sd' : true,
                marker: { color },
                line: { color },
            } as unknown as Data;
        });
}

export function buildModeHistogramData(
    entry: FrustratometerModeDistributionEntry | null | undefined,
): Data[] {
    if (!entry?.histogram) return [];
    const color = MODE_PLOT_COLORS[entry.mode];
    const unit = entry.mode === 'singleresidue' ? 'Residues' : 'Contacts';
    return [{
        type: 'bar',
        name: entry.label,
        x: entry.histogram.centers,
        y: entry.histogram.counts,
        width: entry.histogram.widths,
        customdata: entry.histogram.binRanges,
        marker: {
            color,
            opacity: 0.8,
            line: { color: '#0f172a', width: 1 },
        },
        hovertemplate: `${entry.label} FrstIndex: %{customdata}<br>${unit}: %{y}<extra></extra>`,
    } as unknown as Data];
}

export function buildModeHistogramThresholdGuides(
    entry: FrustratometerModeDistributionEntry,
): { shapes: NonNullable<Layout['shapes']>; annotations: NonNullable<Layout['annotations']> } {
    const t = entry.threshold;
    if (t.inverted) {
        const highX = t.highly_min ?? 0.8;
        const minX = t.minimally_max ?? -1.2;
        return {
            shapes: [
                {
                    type: 'line',
                    xref: 'x',
                    x0: highX,
                    x1: highX,
                    yref: 'paper',
                    y0: 0,
                    y1: 1,
                    line: { color: FRUSTRATOMETER_HEX.highly, width: 1.5, dash: 'dash' },
                },
                {
                    type: 'line',
                    xref: 'x',
                    x0: minX,
                    x1: minX,
                    yref: 'paper',
                    y0: 0,
                    y1: 1,
                    line: { color: FRUSTRATOMETER_HEX.minimally, width: 1.5, dash: 'dash' },
                },
            ],
            annotations: [
                {
                    x: highX,
                    y: 1,
                    xref: 'x',
                    yref: 'paper',
                    text: `> ${highX} highly (inverted)`,
                    showarrow: false,
                    xanchor: 'left',
                    yanchor: 'bottom',
                    font: { size: 10, color: FRUSTRATOMETER_HEX.highly },
                },
                {
                    x: minX,
                    y: 1,
                    xref: 'x',
                    yref: 'paper',
                    text: `<= ${minX} minimally (inverted)`,
                    showarrow: false,
                    xanchor: 'right',
                    yanchor: 'bottom',
                    font: { size: 10, color: FRUSTRATOMETER_HEX.minimally },
                },
            ],
        };
    }
    const highX = t.highly_max ?? -1.0;
    const minX = t.minimally_min ?? (entry.mode === 'singleresidue' ? 0.55 : 0.78);
    return {
        shapes: [
            {
                type: 'line',
                xref: 'x',
                x0: highX,
                x1: highX,
                yref: 'paper',
                y0: 0,
                y1: 1,
                line: { color: FRUSTRATOMETER_HEX.highly, width: 1.5, dash: 'dash' },
            },
            {
                type: 'line',
                xref: 'x',
                x0: minX,
                x1: minX,
                yref: 'paper',
                y0: 0,
                y1: 1,
                line: { color: FRUSTRATOMETER_HEX.minimally, width: 1.5, dash: 'dash' },
            },
        ],
        annotations: [
            {
                x: highX,
                y: 1,
                xref: 'x',
                yref: 'paper',
                text: `<= ${highX} highly`,
                showarrow: false,
                xanchor: 'right',
                yanchor: 'bottom',
                font: { size: 10, color: FRUSTRATOMETER_HEX.highly },
            },
            {
                x: minX,
                y: 1,
                xref: 'x',
                yref: 'paper',
                text: `> ${minX} minimally`,
                showarrow: false,
                xanchor: 'left',
                yanchor: 'bottom',
                font: { size: 10, color: FRUSTRATOMETER_HEX.minimally },
            },
        ],
    };
}

export function buildAminoAcidBoxTraces(
    distributions: readonly FrustratometerAminoAcidDistributionEntry[],
): Data[] {
    return distributions
        .filter((entry) => entry.hasPrecomputedBox)
        .map((entry) => ({
            type: 'box',
            name: entry.aa,
            x: [entry.aa],
            y: [entry.rawScores],
            q1: [entry.q1!],
            median: [entry.median!],
            q3: [entry.q3!],
            ...(entry.min != null ? { lowerfence: [entry.min] } : {}),
            ...(entry.max != null ? { upperfence: [entry.max] } : {}),
            ...(entry.mean != null ? { mean: [entry.mean] } : {}),
            ...(entry.std != null ? { sd: [entry.std] } : {}),
            boxpoints: 'outliers',
            boxmean: entry.std != null ? 'sd' : true,
            marker: { size: 3, color: '#38bdf8' },
            line: { color: '#38bdf8' },
        } as unknown as Data));
}

/**
 * Pure view model for PyTorch Frustratometer Plotly charts.
 * All box-and-whisker quantiles, SDs, histograms, and per-residue non-native medians
 * come strictly from backend Stats Toolkit outputs (zero browser-side median, quartile,
 * IQR, or SD computation).
 */
export function buildFrustratometerPlotlyModel(
    summary: FrustratometerSummary | null | undefined,
    residues: readonly FrustratometerResidueRow[],
    preferredDensityMode: 'mutational' | 'configurational' = 'mutational',
    mutations?: readonly FrustratometerMutationRow[],
): FrustratometerPlotlyModel {
    const statsStatus = summary?.stats_status ?? 'not_computed';
    const statsReady = statsStatus === 'ready';
    const statsUnavailableReason = summary?.stats_unavailable_reason ?? null;

    const residueLabels: string[] = [];
    const residueKeys: string[] = [];
    const residueScores: Array<number | null> = [];
    const residueStates: Array<FrustratometerState> = [];
    const residueHoverText: string[] = [];

    const hasMutDens = residues.some((r) => Boolean(r.mutational_5adens));
    const hasCfgDens = residues.some((r) => Boolean(r.configurational_5adens));
    const densityMode: 'mutational' | 'configurational' | null =
        preferredDensityMode === 'configurational' && hasCfgDens
            ? 'configurational'
            : hasMutDens
                ? 'mutational'
                : hasCfgDens
                    ? 'configurational'
                    : null;

    const densityLabels: string[] = [];
    const densityHighly: number[] = [];
    const densityNeutral: number[] = [];
    const densityMinimally: number[] = [];

    for (const row of residues) {
        const label = formatResidueIdentityLabel(row);
        residueLabels.push(label);
        residueKeys.push(`${row.chain}:${row.res_idx}`);
        const observedScore = row.is_observed ? finiteOrNull(row.frst_index) : null;
        residueScores.push(observedScore);
        const state = normalizeState(row.frst_state, observedScore);
        residueStates.push(state);

        const energyPart = finiteOrNull(row.native_energy) != null
            ? `<br>Native energy: ${row.native_energy!.toFixed(3)}`
            : '';
        const scorePart = observedScore != null
            ? `Single-residue frustration index: ${observedScore.toFixed(3)} (${formatFrustrationStateLabel(state)})`
            : `Status: ${row.status} (unavailable / rebuilt)`;
        residueHoverText.push(`${label}${row.aa ? ` ${row.aa}` : ''}<br>${scorePart}${energyPart}`);

        if (densityMode) {
            const dens = densityMode === 'configurational' ? row.configurational_5adens : row.mutational_5adens;
            densityLabels.push(label);
            densityHighly.push(dens?.n_highly ?? 0);
            densityNeutral.push(dens?.n_neutral ?? 0);
            densityMinimally.push(dens?.n_minimally ?? 0);
        }
    }

    const contactModes: FrustratometerPlotlyModel['contactModes'] = [];
    for (const mode of ['mutational', 'configurational', 'smooth'] as const) {
        const modeSummary = summary?.mode_summaries?.[mode];
        if (modeSummary) {
            contactModes.push({ mode, summary: modeSummary });
        }
    }

    const modeDistributions: FrustratometerModeDistributionEntry[] = [];
    for (const mode of FRUSTRATOMETER_MODES) {
        const ms = summary?.mode_summaries?.[mode];
        if (!ms) continue;
        const q1 = statsReady ? finiteOrNull(ms.q1_frst_index) : null;
        const med = statsReady ? finiteOrNull(ms.median_frst_index) : null;
        const q3 = statsReady ? finiteOrNull(ms.q3_frst_index) : null;
        const avg = statsReady ? finiteOrNull(ms.mean_frst_index) : null;
        const sd = statsReady ? finiteOrNull(ms.std_frst_index) : null;
        const minVal = statsReady ? finiteOrNull(ms.min_frst_index) : null;
        const maxVal = statsReady ? finiteOrNull(ms.max_frst_index) : null;
        const iqr = statsReady ? finiteOrNull(ms.iqr_frst_index) : null;
        const threshold = summary?.thresholds?.[mode] ?? FRUSTRATOMETER_THRESHOLDS[mode];
        modeDistributions.push({
            mode,
            label: MODE_LABELS[mode],
            total: ms.total,
            scored: ms.scored,
            unavailable: ms.unavailable ?? 0,
            highlyCount: ms.highly_count,
            neutralCount: ms.neutral_count,
            minimallyCount: ms.minimally_count,
            mean: avg,
            median: med,
            std: sd,
            min: minVal,
            max: maxVal,
            q1,
            q3,
            iqr,
            hasPrecomputedBox: statsReady && q1 != null && med != null && q3 != null,
            histogram: statsReady ? buildHistogramModel(ms.histogram) : null,
            threshold,
            thresholdNote: formatThresholdNote(mode),
        });
    }

    let mutationLandscape: FrustratometerMutationLandscapeModel | null = null;
    if (mutations && mutations.length > 0 && residues.length > 0) {
        const byResidue = new Map<string, Map<string, FrustratometerMutationRow>>();
        for (const mut of mutations) {
            const rKey = `${mut.chain}:${mut.res_idx}`;
            let inner = byResidue.get(rKey);
            if (!inner) {
                inner = new Map<string, FrustratometerMutationRow>();
                byResidue.set(rKey, inner);
            }
            inner.set(String(mut.aa_mutant).toUpperCase(), mut);
        }

        const heatmapScores = CANONICAL_AMINO_ACIDS.map(() => [] as Array<number | null>);
        const heatmapHoverText = CANONICAL_AMINO_ACIDS.map(() => [] as string[]);
        const heatmapCustomData = CANONICAL_AMINO_ACIDS.map(() => [] as Array<[string, string]>);
        const substitutionScores: Record<string, number[]> = Object.fromEntries(
            CANONICAL_AMINO_ACIDS.map((aa) => [aa, [] as number[]]),
        );
        const substitutionClassCounts: Record<string, { highly: number; neutral: number; minimally: number; unavailable: number }> = Object.fromEntries(
            CANONICAL_AMINO_ACIDS.map((aa) => [aa, { highly: 0, neutral: 0, minimally: 0, unavailable: 0 }]),
        );
        const bestAlternativeDeltas: Array<number | null> = [];
        const worstAlternativeDeltas: Array<number | null> = [];
        const highAlternativeFractions: Array<number | null> = [];
        const minimalAlternativeFractions: Array<number | null> = [];
        const medianAlternativeScores: Array<number | null> = [];
        const nativeVsAlternativeHoverText: string[] = [];

        const mutStats = statsReady ? (summary?.mutation_scan_statistics ?? null) : null;
        const perAaStats = mutStats?.per_amino_acid ?? {};
        const perResAltStats = mutStats?.per_residue_alternatives ?? {};
        const perResidueAlternativesTruncated = Boolean(mutStats?.per_residue_alternatives_truncated);

        residues.forEach((row, residueIdx) => {
            const key = residueKeys[residueIdx];
            const label = residueLabels[residueIdx];
            const rowCells = byResidue.get(key);
            const firstCell = rowCells?.values().next().value as FrustratometerMutationRow | undefined;
            const wt = String(row.aa ?? firstCell?.aa_native ?? '').toUpperCase();
            const nativeCell = wt ? rowCells?.get(wt) : undefined;
            const nativeScore = residueScores[residueIdx] != null
                ? residueScores[residueIdx]
                : (row.is_observed && nativeCell?.is_observed ? finiteOrNull(nativeCell.frst_index) : null);

            const nonNativeDeltas: number[] = [];
            let nonNativeScored = 0;
            let nonNativeHighly = 0;
            let nonNativeMinimally = 0;

            CANONICAL_AMINO_ACIDS.forEach((aa, aaIdx) => {
                const cell = rowCells?.get(aa);
                const cellScore = cell && cell.is_observed ? finiteOrNull(cell.frst_index) : null;
                const cellState = normalizeState(cell?.frst_state, cellScore);
                const isNative = Boolean(wt && aa === wt);
                const delta = cellScore != null && nativeScore != null ? cellScore - nativeScore : null;

                heatmapScores[aaIdx].push(cellScore);
                heatmapCustomData[aaIdx].push([key, aa]);

                const nativeEnergy = finiteOrNull(cell?.native_energy ?? row.native_energy);
                const mutantEnergy = finiteOrNull(cell?.mutant_energy);
                const scoreText = cellScore != null ? cellScore.toFixed(3) : 'Unavailable';
                const deltaText = delta != null
                    ? `${delta >= 0 ? '+' : ''}${delta.toFixed(3)}`
                    : '—';
                const energyText = `Native energy: ${nativeEnergy != null ? nativeEnergy.toFixed(3) : '—'} · Mutant energy: ${mutantEnergy != null ? mutantEnergy.toFixed(3) : '—'}`;
                const statusSuffix = !row.is_observed
                    ? `<br>Status: ${row.status} (rebuilt / unavailable)`
                    : '';
                heatmapHoverText[aaIdx].push(
                    `Residue ${label}<br>WT ${wt || '?'} → ${aa}${isNative ? ' (native WT)' : ''}<br>Single-residue FrstIndex: ${scoreText}<br>Delta vs native: ${deltaText}<br>${energyText}<br>Class: ${formatFrustrationStateLabel(cellState)}${statusSuffix}`,
                );

                if (cellScore != null) {
                    substitutionScores[aa].push(cellScore);
                }
                substitutionClassCounts[aa][cellState] += 1;

                if (!isNative && cellScore != null) {
                    nonNativeScored += 1;
                    if (cellState === 'highly') nonNativeHighly += 1;
                    if (cellState === 'minimally') nonNativeMinimally += 1;
                    if (delta != null) nonNativeDeltas.push(delta);
                }
            });

            bestAlternativeDeltas.push(nonNativeDeltas.length > 0 ? Math.max(...nonNativeDeltas) : null);
            worstAlternativeDeltas.push(nonNativeDeltas.length > 0 ? Math.min(...nonNativeDeltas) : null);
            const highFrac = nonNativeScored > 0 ? nonNativeHighly / nonNativeScored : null;
            const minFrac = nonNativeScored > 0 ? nonNativeMinimally / nonNativeScored : null;
            highAlternativeFractions.push(highFrac);
            minimalAlternativeFractions.push(minFrac);

            const altStat = perResAltStats[key] ?? perResAltStats[`res_alt:${key}`];
            const medianAlt = altStat ? finiteOrNull(altStat.median) : null;
            medianAlternativeScores.push(medianAlt);

            const natText = nativeScore != null ? nativeScore.toFixed(3) : 'Unavailable';
            const medText = medianAlt != null ? medianAlt.toFixed(3) : 'Unavailable';
            const highPct = highFrac != null ? `${(highFrac * 100).toFixed(1)}%` : '—';
            const minPct = minFrac != null ? `${(minFrac * 100).toFixed(1)}%` : '—';
            nativeVsAlternativeHoverText.push(
                `Residue ${label}${wt ? ` (${wt})` : ''}<br>Native single-residue FrstIndex: ${natText}<br>Median non-native FrstIndex (Stats Toolkit): ${medText}<br>Highly frustrated alternatives: ${highPct}<br>Minimally frustrated alternatives: ${minPct}`,
            );
        });

        const aminoAcidDistributions: FrustratometerAminoAcidDistributionEntry[] = CANONICAL_AMINO_ACIDS.map((aa) => {
            const stat = perAaStats[aa] ?? perAaStats[`aa:${aa}`];
            const q1 = stat ? finiteOrNull(stat.q1) : null;
            const med = stat ? finiteOrNull(stat.median) : null;
            const q3 = stat ? finiteOrNull(stat.q3) : null;
            return {
                aa,
                count: stat?.count ?? substitutionScores[aa].length,
                mean: stat ? finiteOrNull(stat.mean) : null,
                median: med,
                std: stat ? finiteOrNull(stat.std) : null,
                min: stat ? finiteOrNull(stat.min) : null,
                max: stat ? finiteOrNull(stat.max) : null,
                q1,
                q3,
                iqr: stat ? finiteOrNull(stat.iqr) : null,
                hasPrecomputedBox: Boolean(mutStats && q1 != null && med != null && q3 != null),
                rawScores: substitutionScores[aa],
            };
        });

        const substitutionClassFractions: Record<string, FrustratometerMutationClassFractions> = Object.fromEntries(
            CANONICAL_AMINO_ACIDS.map((aa) => {
                const counts = substitutionClassCounts[aa];
                const total = counts.highly + counts.neutral + counts.minimally + counts.unavailable;
                return [aa, {
                    highly: total > 0 ? counts.highly / total : 0,
                    neutral: total > 0 ? counts.neutral / total : 0,
                    minimally: total > 0 ? counts.minimally / total : 0,
                    unavailable: total > 0 ? counts.unavailable / total : 0,
                    total,
                }];
            }),
        );

        mutationLandscape = {
            aminoAcids: CANONICAL_AMINO_ACIDS,
            residueCount: residues.length,
            mutationRowCount: mutations.length,
            heatmapScores,
            heatmapHoverText,
            heatmapCustomData,
            substitutionScores,
            aminoAcidDistributions,
            hasAnyAminoAcidBoxStats: aminoAcidDistributions.some((entry) => entry.hasPrecomputedBox),
            bestAlternativeDeltas,
            worstAlternativeDeltas,
            highAlternativeFractions,
            minimalAlternativeFractions,
            medianAlternativeScores,
            hasAnyMedianAlternative: medianAlternativeScores.some((v) => v != null),
            perResidueAlternativesTruncated,
            nativeVsAlternativeHoverText,
            substitutionClassFractions,
        };
    }

    const srThresholds = summary?.thresholds?.singleresidue ?? FRUSTRATOMETER_THRESHOLDS.singleresidue;
    return {
        statsReady,
        statsStatus,
        statsUnavailableReason,
        residueLabels,
        residueKeys,
        residueScores,
        residueStates,
        residueHoverText,
        singleresidueSummary: toSummaryCardMetrics(summary?.mode_summaries?.singleresidue),
        modeDistributions,
        hasAnyModeBoxStats: modeDistributions.some((entry) => entry.hasPrecomputedBox),
        hasAnyModeHistogram: modeDistributions.some((entry) => entry.histogram != null),
        densityMode,
        densityLabels,
        densityHighly,
        densityNeutral,
        densityMinimally,
        contactModes,
        thresholds: {
            highlyMax: srThresholds.highly_max ?? -1.0,
            minimallyMin: srThresholds.minimally_min ?? 0.55,
        },
        mutationLandscape,
    };
}
