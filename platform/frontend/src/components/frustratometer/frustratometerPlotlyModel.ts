import {
    FRUSTRATOMETER_THRESHOLDS,
    formatResidueIdentityLabel,
    type FrustratometerContactMode,
    type FrustratometerModeSummary,
    type FrustratometerResidueRow,
    type FrustratometerSummary,
} from '../../lib/frustratometerApi';

export interface FrustratometerSummaryCardMetrics {
    total: number;
    scored: number;
    unavailable: number;
    highlyCount: number;
    neutralCount: number;
    minimallyCount: number;
    meanFrstIndex: number | null;
    medianFrstIndex: number | null;
    minFrstIndex: number | null;
    maxFrstIndex: number | null;
}

export interface FrustratometerPlotlyModel {
    residueLabels: string[];
    residueKeys: string[];
    residueScores: Array<number | null>;
    residueStates: Array<'highly' | 'neutral' | 'minimally' | 'unavailable'>;
    residueHoverText: string[];
    singleresidueSummary: FrustratometerSummaryCardMetrics | null;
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
        meanFrstIndex: summary.mean_frst_index,
        medianFrstIndex: summary.median_frst_index,
        minFrstIndex: summary.min_frst_index,
        maxFrstIndex: summary.max_frst_index,
    };
}

/**
 * Pure view model for PyTorch Frustratometer Plotly charts.
 * Reads precomputed aggregate summaries directly from the backend reader
 * (zero browser-side median calculation).
 */
export function buildFrustratometerPlotlyModel(
    summary: FrustratometerSummary | null | undefined,
    residues: readonly FrustratometerResidueRow[],
    preferredDensityMode: 'mutational' | 'configurational' = 'mutational',
): FrustratometerPlotlyModel {
    const residueLabels: string[] = [];
    const residueKeys: string[] = [];
    const residueScores: Array<number | null> = [];
    const residueStates: Array<'highly' | 'neutral' | 'minimally' | 'unavailable'> = [];
    const residueHoverText: string[] = [];

    const hasMutDens = residues.some(r => Boolean(r.mutational_5adens));
    const hasCfgDens = residues.some(r => Boolean(r.configurational_5adens));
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
        const observedScore = row.is_observed && row.frst_index != null && Number.isFinite(row.frst_index)
            ? row.frst_index
            : null;
        residueScores.push(observedScore);
        const state = observedScore == null
            ? 'unavailable'
            : (row.frst_state === 'highly' || row.frst_state === 'neutral' || row.frst_state === 'minimally'
                ? row.frst_state
                : 'unavailable');
        residueStates.push(state);

        const energyPart = row.native_energy != null && Number.isFinite(row.native_energy)
            ? `<br>Native energy: ${row.native_energy.toFixed(3)}`
            : '';
        const scorePart = observedScore != null
            ? `Calculated frustration index: ${observedScore.toFixed(3)} (${state})`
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

    const srThresholds = summary?.thresholds?.singleresidue ?? FRUSTRATOMETER_THRESHOLDS.singleresidue;
    return {
        residueLabels,
        residueKeys,
        residueScores,
        residueStates,
        residueHoverText,
        singleresidueSummary: toSummaryCardMetrics(summary?.mode_summaries?.singleresidue),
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
    };
}
