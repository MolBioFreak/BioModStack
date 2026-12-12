import { memo, useMemo, useState } from 'react';
import type { Data, Datum, Layout, PlotMouseEvent } from 'plotly.js';
import {
    CANONICAL_AMINO_ACIDS,
    formatThresholdNote,
    type FrustratometerMode,
    type FrustratometerMutationRow,
    type FrustratometerResidueRow,
    type FrustratometerSummary,
} from '../../lib/frustratometerApi';
import { InspectablePlot } from '../InspectablePlot';
import { StatsPanelControls, type SummaryRecomputeOptions } from '../StatsPanelControls';
import { useThemeColors, useThemePlotlyLayout } from '../useThemeColors';
import {
    buildAminoAcidBoxTraces,
    buildFrustratometerPlotlyModel,
    buildModeBoxTraces,
    buildModeHistogramData,
    buildModeHistogramThresholdGuides,
} from './frustratometerPlotlyModel';
import { FRUSTRATOMETER_HEX } from './frustratometerViewerModel';

const PLOT_CONFIG = {
    responsive: true,
    displaylogo: false,
    scrollZoom: true,
    modeBarButtonsToRemove: ['lasso2d', 'select2d'] as never[],
    toImageButtonOptions: { format: 'png' as const, filename: 'pytorch-frustratometer' },
};

export interface FrustratometerPlotlyAnalyticsProps {
    summary: FrustratometerSummary | null | undefined;
    residues: readonly FrustratometerResidueRow[];
    mutations?: readonly FrustratometerMutationRow[];
    isLoadingMutations?: boolean;
    selectedResidueKey?: string | null;
    onSelectResidue?: (residueKey: string) => void;
    onSelectMutation?: (residueKey: string, mutantAa: string) => void;
    isRecomputingSummary?: boolean;
    onRecomputeSummary?: (options: SummaryRecomputeOptions) => void;
}

function StatsRequiredNotice({
    testId,
    statsStatus,
    reason,
    detail,
}: {
    testId: string;
    statsStatus: string;
    reason?: string | null;
    detail: string;
}) {
    const isBusy = statsStatus === 'queued' || statsStatus === 'running';
    const isUnavailable = statsStatus === 'unavailable' || reason === 'stats_toolkit_unavailable';
    const isReadyButMissing = statsStatus === 'ready';
    return (
        <div
            role="status"
            data-stats-toolkit-required={testId}
            className="rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-4 text-xs text-slate-300"
        >
            <p className="font-medium text-slate-200">
                {isUnavailable
                    ? 'Stats Toolkit is currently unavailable.'
                    : isBusy
                        ? 'Stats Toolkit statistics are computing…'
                        : isReadyButMissing
                            ? 'Stats Toolkit distribution data is unavailable for this selection.'
                            : 'Stats Toolkit statistics have not been computed yet.'}
            </p>
            <p className="mt-1 text-slate-400">
                {detail}{' '}
                {!isUnavailable && !isBusy && (
                    isReadyButMissing
                        ? 'Click Recompute in the Stats Toolkit bar above to refresh statistics.'
                        : 'Click Compute in the Stats Toolkit bar above to calculate quantiles, SD, and histograms.'
                )}
            </p>
        </div>
    );
}

function FrustratometerPlotlyAnalytics({
    summary,
    residues,
    mutations,
    isLoadingMutations = false,
    selectedResidueKey,
    onSelectResidue,
    onSelectMutation,
    isRecomputingSummary,
    onRecomputeSummary,
}: FrustratometerPlotlyAnalyticsProps) {
    const [preferredDensityMode, setPreferredDensityMode] = useState<'mutational' | 'configurational'>('mutational');
    const [selectedHistogramMode, setSelectedHistogramMode] = useState<FrustratometerMode>('singleresidue');

    const model = useMemo(
        () => buildFrustratometerPlotlyModel(summary, residues, preferredDensityMode, mutations),
        [summary, residues, preferredDensityMode, mutations],
    );
    const colors = useThemeColors();
    const baseLayout = useThemePlotlyLayout();

    const hasMutDens = useMemo(() => residues.some((r) => Boolean(r.mutational_5adens)), [residues]);
    const hasCfgDens = useMemo(() => residues.some((r) => Boolean(r.configurational_5adens)), [residues]);

    const activeHistogramEntry = useMemo(() => {
        if (model.modeDistributions.length === 0) return null;
        return model.modeDistributions.find((entry) => entry.mode === selectedHistogramMode)
            ?? model.modeDistributions[0];
    }, [model.modeDistributions, selectedHistogramMode]);

    const {
        profileData,
        profileLayout,
        modeBoxData,
        modeBoxLayout,
        modeHistogramData,
        modeHistogramLayout,
        densityData,
        densityLayout,
        modesData,
        modesLayout,
        heatmapData,
        heatmapLayout,
        aaBoxData,
        aaBoxLayout,
        alternativeEnvelopeData,
        alternativeEnvelopeLayout,
        alternativeBurdenData,
        alternativeBurdenLayout,
        nativeVsAltData,
        nativeVsAltLayout,
        aaCompositionData,
        aaCompositionLayout,
    } = useMemo(() => {
        const markerColors = model.residueStates.map((st) => FRUSTRATOMETER_HEX[st]);
        const markerSizes = model.residueKeys.map((key) => (key === selectedResidueKey ? 10 : 5));
        const commonLayout: Partial<Layout> = {
            ...baseLayout,
            margin: { l: 58, r: 22, t: 42, b: 56 },
            autosize: true,
            hovermode: 'closest',
        };

        const srThresholdShapes: NonNullable<Layout['shapes']> = [
            {
                type: 'line',
                xref: 'paper',
                x0: 0,
                x1: 1,
                yref: 'y',
                y0: model.thresholds.highlyMax,
                y1: model.thresholds.highlyMax,
                line: { color: FRUSTRATOMETER_HEX.highly, width: 1.5, dash: 'dash' },
            },
            {
                type: 'line',
                xref: 'paper',
                x0: 0,
                x1: 1,
                yref: 'y',
                y0: model.thresholds.minimallyMin,
                y1: model.thresholds.minimallyMin,
                line: { color: FRUSTRATOMETER_HEX.minimally, width: 1.5, dash: 'dash' },
            },
        ];

        // 1) Single-residue frustration index along sequence
        const profileData: Data[] = [{
            type: 'scatter',
            mode: 'lines+markers',
            name: 'Single-residue frustration index',
            x: model.residueLabels,
            y: model.residueScores,
            text: model.residueHoverText,
            customdata: model.residueKeys,
            hovertemplate: '%{text}<extra></extra>',
            line: { color: colors.textMuted, width: 1 },
            marker: { color: markerColors, size: markerSizes },
            connectgaps: false,
        }];

        const profileLayout: Partial<Layout> = {
            ...commonLayout,
            title: { text: 'Single-residue frustration index along sequence', font: { color: colors.textPrimary, size: 13 } },
            yaxis: {
                ...baseLayout.yaxis,
                title: { text: 'Single-residue frustration index', font: { color: colors.textSecondary } },
            },
            xaxis: {
                ...baseLayout.xaxis,
                title: { text: 'Residue (author identity)', font: { color: colors.textSecondary } },
            },
            shapes: srThresholdShapes,
        };

        // 2a) Side-by-side box-and-whisker across computed modes (Stats Toolkit only)
        const modeBoxData: Data[] = buildModeBoxTraces(model.modeDistributions);
        const modeBoxLayout: Partial<Layout> = {
            ...commonLayout,
            title: { text: 'Mode frustration score distributions (Stats Toolkit)', font: { color: colors.textPrimary, size: 13 } },
            yaxis: {
                ...baseLayout.yaxis,
                title: { text: 'Frustration index', font: { color: colors.textSecondary } },
            },
            xaxis: {
                ...baseLayout.xaxis,
                title: { text: 'Computed mode', font: { color: colors.textSecondary } },
            },
            showlegend: false,
        };

        // 2b) Interactive mode-selectable Stats Toolkit histogram
        const modeHistogramData: Data[] = buildModeHistogramData(activeHistogramEntry);
        const histGuides = activeHistogramEntry ? buildModeHistogramThresholdGuides(activeHistogramEntry) : null;
        const modeHistogramLayout: Partial<Layout> = {
            ...commonLayout,
            margin: { l: 58, r: 22, t: 54, b: 56 },
            title: {
                text: activeHistogramEntry
                    ? `${activeHistogramEntry.label} frustration histogram (Stats Toolkit)`
                    : 'Mode frustration histogram',
                font: { color: colors.textPrimary, size: 13 },
            },
            xaxis: {
                ...baseLayout.xaxis,
                title: { text: 'Frustration index', font: { color: colors.textSecondary } },
            },
            yaxis: {
                ...baseLayout.yaxis,
                title: {
                    text: activeHistogramEntry?.mode === 'singleresidue' ? 'Residue count' : 'Contact count',
                    font: { color: colors.textSecondary },
                },
            },
            shapes: histGuides?.shapes ?? [],
            annotations: histGuides?.annotations ?? [],
            showlegend: false,
        };

        // 3) 5A contact frustration density along sequence
        const densityData: Data[] = model.densityMode ? [
            {
                type: 'bar',
                name: 'Highly frustrated',
                x: model.densityLabels,
                y: model.densityHighly,
                marker: { color: FRUSTRATOMETER_HEX.highly },
            },
            {
                type: 'bar',
                name: 'Neutral',
                x: model.densityLabels,
                y: model.densityNeutral,
                marker: { color: FRUSTRATOMETER_HEX.neutral },
            },
            {
                type: 'bar',
                name: 'Minimally frustrated',
                x: model.densityLabels,
                y: model.densityMinimally,
                marker: { color: FRUSTRATOMETER_HEX.minimally },
            },
        ] : [];

        const densityLayout: Partial<Layout> = {
            ...commonLayout,
            barmode: 'stack',
            title: {
                text: `5Å contact frustration density (${model.densityMode ?? 'mutational'})`,
                font: { color: colors.textPrimary, size: 13 },
            },
            yaxis: {
                ...baseLayout.yaxis,
                title: { text: 'Contacts within 5Å', font: { color: colors.textSecondary } },
            },
            xaxis: {
                ...baseLayout.xaxis,
                title: { text: 'Residue (author identity)', font: { color: colors.textSecondary } },
            },
            legend: { orientation: 'h', y: 1.12 },
        };

        // 4) Class counts across computed modes
        const modeLabels = model.modeDistributions.map((e) => e.label);
        const hasAnyUnavailable = model.modeDistributions.some((e) => e.unavailable > 0);
        const modesData: Data[] = [
            {
                type: 'bar',
                name: 'Highly frustrated',
                x: modeLabels,
                y: model.modeDistributions.map((e) => e.highlyCount),
                marker: { color: FRUSTRATOMETER_HEX.highly },
            },
            {
                type: 'bar',
                name: 'Neutral',
                x: modeLabels,
                y: model.modeDistributions.map((e) => e.neutralCount),
                marker: { color: FRUSTRATOMETER_HEX.neutral },
            },
            {
                type: 'bar',
                name: 'Minimally frustrated',
                x: modeLabels,
                y: model.modeDistributions.map((e) => e.minimallyCount),
                marker: { color: FRUSTRATOMETER_HEX.minimally },
            },
            ...(hasAnyUnavailable ? [{
                type: 'bar' as const,
                name: 'Unavailable',
                x: modeLabels,
                y: model.modeDistributions.map((e) => e.unavailable),
                marker: { color: FRUSTRATOMETER_HEX.unavailable },
            }] : []),
        ];
        const modesLayout: Partial<Layout> = {
            ...commonLayout,
            barmode: 'stack',
            title: { text: 'Class counts across computed modes', font: { color: colors.textPrimary, size: 13 } },
            yaxis: {
                ...baseLayout.yaxis,
                title: { text: 'Count (residues / contacts)', font: { color: colors.textSecondary } },
            },
            legend: { orientation: 'h', y: 1.12 },
        };

        // 5) Full 20-AA Single-Residue Mutation Landscape Suite
        const ml = model.mutationLandscape;
        const heatmapData: Data[] = ml ? [{
            type: 'heatmap',
            x: model.residueLabels,
            y: [...CANONICAL_AMINO_ACIDS],
            z: ml.heatmapScores,
            text: ml.heatmapHoverText as unknown as string[],
            customdata: ml.heatmapCustomData as unknown as Datum[][],
            colorscale: 'RdBu',
            reversescale: true,
            zmid: 0,
            zsmooth: false,
            colorbar: { title: { text: 'Single-residue FrstIndex' } },
            hovertemplate: '%{text}<extra></extra>',
        } as unknown as Data] : [];

        const heatmapLayout: Partial<Layout> = {
            ...commonLayout,
            title: { text: 'Complete 20-AA single-residue score heatmap', font: { color: colors.textPrimary, size: 13 } },
            xaxis: {
                ...baseLayout.xaxis,
                title: { text: 'Residue (author identity)', font: { color: colors.textSecondary } },
                nticks: 24,
            },
            yaxis: {
                ...baseLayout.yaxis,
                title: { text: 'Mutant amino acid (incl. WT)', font: { color: colors.textSecondary } },
                autorange: 'reversed',
            },
        };

        const aaBoxData: Data[] = ml ? buildAminoAcidBoxTraces(ml.aminoAcidDistributions) : [];
        const aaBoxLayout: Partial<Layout> = {
            ...commonLayout,
            title: { text: 'Score distributions by amino acid (Stats Toolkit)', font: { color: colors.textPrimary, size: 13 } },
            xaxis: {
                ...baseLayout.xaxis,
                title: { text: 'Amino acid', font: { color: colors.textSecondary } },
            },
            yaxis: {
                ...baseLayout.yaxis,
                title: { text: 'Single-residue frustration index', font: { color: colors.textSecondary } },
            },
            shapes: srThresholdShapes,
            showlegend: false,
        };

        const alternativeEnvelopeData: Data[] = ml ? [
            {
                type: 'scatter',
                mode: 'lines',
                name: 'Best non-native Δ',
                x: model.residueLabels,
                y: ml.bestAlternativeDeltas,
                customdata: model.residueKeys,
                line: { color: FRUSTRATOMETER_HEX.minimally, width: 1.5 },
                hovertemplate: 'Residue %{x}<br>Best non-native Δ %{y:+.3f}<extra></extra>',
            },
            {
                type: 'scatter',
                mode: 'lines',
                name: 'Worst non-native Δ',
                x: model.residueLabels,
                y: ml.worstAlternativeDeltas,
                customdata: model.residueKeys,
                line: { color: FRUSTRATOMETER_HEX.highly, width: 1.5 },
                hovertemplate: 'Residue %{x}<br>Worst non-native Δ %{y:+.3f}<extra></extra>',
            },
        ] : [];

        const alternativeEnvelopeLayout: Partial<Layout> = {
            ...commonLayout,
            title: { text: 'Best and worst alternatives along sequence', font: { color: colors.textPrimary, size: 13 } },
            xaxis: {
                ...baseLayout.xaxis,
                title: { text: 'Residue (author identity)', font: { color: colors.textSecondary } },
                nticks: 24,
            },
            yaxis: {
                ...baseLayout.yaxis,
                title: { text: 'Delta (mutant − native FrstIndex)', font: { color: colors.textSecondary } },
                zeroline: true,
                zerolinecolor: colors.textMuted,
                zerolinewidth: 1.5,
            },
            legend: { orientation: 'h', y: 1.12 },
        };

        const alternativeBurdenData: Data[] = ml ? [
            {
                type: 'scatter',
                mode: 'lines',
                name: 'Highly frustrated alternatives',
                x: model.residueLabels,
                y: ml.highAlternativeFractions,
                customdata: model.residueKeys,
                line: { color: FRUSTRATOMETER_HEX.highly, width: 1.5 },
                hovertemplate: 'Residue %{x}<br>Highly frustrated alternatives %{y:.1%}<extra></extra>',
            },
            {
                type: 'scatter',
                mode: 'lines',
                name: 'Minimally frustrated alternatives',
                x: model.residueLabels,
                y: ml.minimalAlternativeFractions,
                customdata: model.residueKeys,
                line: { color: FRUSTRATOMETER_HEX.minimally, width: 1.5 },
                hovertemplate: 'Residue %{x}<br>Minimally frustrated alternatives %{y:.1%}<extra></extra>',
            },
        ] : [];

        const alternativeBurdenLayout: Partial<Layout> = {
            ...commonLayout,
            title: { text: 'Frustration classes among alternatives', font: { color: colors.textPrimary, size: 13 } },
            xaxis: {
                ...baseLayout.xaxis,
                title: { text: 'Residue (author identity)', font: { color: colors.textSecondary } },
                nticks: 16,
            },
            yaxis: {
                ...baseLayout.yaxis,
                title: { text: 'Fraction of scored non-native alternatives', font: { color: colors.textSecondary } },
                tickformat: '.0%',
                range: [0, 1],
            },
            legend: { orientation: 'h', y: 1.12 },
        };

        const scatterSizes = model.residueKeys.map((key) => (key === selectedResidueKey ? 11 : 7));
        const nativeVsAltData: Data[] = ml ? [{
            type: 'scatter',
            mode: 'markers',
            name: 'Residues',
            x: model.residueScores,
            y: ml.medianAlternativeScores,
            text: ml.nativeVsAlternativeHoverText,
            customdata: model.residueKeys,
            hovertemplate: '%{text}<extra></extra>',
            marker: {
                color: ml.highAlternativeFractions as unknown as number[],
                colorscale: 'YlOrRd',
                cmin: 0,
                cmax: 1,
                size: scatterSizes,
                opacity: 0.8,
                colorbar: { title: { text: 'High-alt fraction' } },
            },
        }] : [];

        const nativeVsAltLayout: Partial<Layout> = {
            ...commonLayout,
            title: { text: 'Native versus typical alternative (Stats Toolkit)', font: { color: colors.textPrimary, size: 13 } },
            xaxis: {
                ...baseLayout.xaxis,
                title: { text: 'Native single-residue frustration index', font: { color: colors.textSecondary } },
            },
            yaxis: {
                ...baseLayout.yaxis,
                title: { text: 'Median non-native frustration index', font: { color: colors.textSecondary } },
            },
            shapes: [
                ...srThresholdShapes,
                {
                    type: 'line',
                    xref: 'x',
                    x0: model.thresholds.highlyMax,
                    x1: model.thresholds.highlyMax,
                    yref: 'paper',
                    y0: 0,
                    y1: 1,
                    line: { color: FRUSTRATOMETER_HEX.highly, width: 1, dash: 'dot' },
                },
                {
                    type: 'line',
                    xref: 'x',
                    x0: model.thresholds.minimallyMin,
                    x1: model.thresholds.minimallyMin,
                    yref: 'paper',
                    y0: 0,
                    y1: 1,
                    line: { color: FRUSTRATOMETER_HEX.minimally, width: 1, dash: 'dot' },
                },
            ],
            showlegend: false,
        };

        const aaCompositionData: Data[] = ml ? ([
            ['highly', 'Highly frustrated', FRUSTRATOMETER_HEX.highly],
            ['neutral', 'Neutral', FRUSTRATOMETER_HEX.neutral],
            ['minimally', 'Minimally frustrated', FRUSTRATOMETER_HEX.minimally],
            ['unavailable', 'Unavailable', FRUSTRATOMETER_HEX.unavailable],
        ] as const).map(([key, label, color]) => ({
            type: 'bar',
            name: label,
            x: [...CANONICAL_AMINO_ACIDS],
            y: CANONICAL_AMINO_ACIDS.map((aa) => ml.substitutionClassFractions[aa][key]),
            marker: { color },
            hovertemplate: `${label}<br>Amino acid %{x}<br>Fraction %{y:.1%}<extra></extra>`,
        })) : [];

        const aaCompositionLayout: Partial<Layout> = {
            ...commonLayout,
            barmode: 'stack',
            title: { text: 'Frustration classes by amino acid', font: { color: colors.textPrimary, size: 13 } },
            xaxis: {
                ...baseLayout.xaxis,
                title: { text: 'Amino acid', font: { color: colors.textSecondary } },
            },
            yaxis: {
                ...baseLayout.yaxis,
                title: { text: 'Fraction of residues', font: { color: colors.textSecondary } },
                tickformat: '.0%',
                range: [0, 1],
            },
            legend: { orientation: 'h', y: 1.12 },
        };

        return {
            profileData,
            profileLayout,
            modeBoxData,
            modeBoxLayout,
            modeHistogramData,
            modeHistogramLayout,
            densityData,
            densityLayout,
            modesData,
            modesLayout,
            heatmapData,
            heatmapLayout,
            aaBoxData,
            aaBoxLayout,
            alternativeEnvelopeData,
            alternativeEnvelopeLayout,
            alternativeBurdenData,
            alternativeBurdenLayout,
            nativeVsAltData,
            nativeVsAltLayout,
            aaCompositionData,
            aaCompositionLayout,
        };
    }, [activeHistogramEntry, baseLayout, colors, model, selectedResidueKey]);

    const handleResiduePointClick = (event: Readonly<PlotMouseEvent>) => {
        const key = event.points?.[0]?.customdata;
        if (typeof key === 'string' && key && onSelectResidue) {
            onSelectResidue(key);
        }
    };

    const handleHeatmapClick = (event: Readonly<PlotMouseEvent>) => {
        const payload = event.points?.[0]?.customdata;
        if (Array.isArray(payload) && typeof payload[0] === 'string' && typeof payload[1] === 'string') {
            if (onSelectMutation) {
                onSelectMutation(payload[0], payload[1]);
            } else if (onSelectResidue) {
                onSelectResidue(payload[0]);
            }
        }
    };

    const ml = model.mutationLandscape;

    return (
        <div className="space-y-4" data-frustratometer-plotly-analytics>
            {(summary || model.singleresidueSummary) && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs text-slate-300">
                    <span>
                        {model.singleresidueSummary
                            ? formatThresholdNote('singleresidue')
                            : 'PyTorch Frustratometer mode distributions (Stats Toolkit)'}
                    </span>
                    <div className="flex flex-wrap items-center gap-3">
                        {model.singleresidueSummary && (
                            <span className="font-mono text-slate-400">
                                Mean {model.singleresidueSummary.meanFrstIndex?.toFixed(3) ?? '—'} · Median {model.singleresidueSummary.medianFrstIndex?.toFixed(3) ?? '—'} · Range [{model.singleresidueSummary.minFrstIndex?.toFixed(3) ?? '—'}, {model.singleresidueSummary.maxFrstIndex?.toFixed(3) ?? '—'}]
                            </span>
                        )}
                        <StatsPanelControls
                            kind="summary"
                            statsRunId={summary?.stats_run?.run_id}
                            stale={summary?.stale}
                            status={summary?.stats_status}
                            reason={summary?.stats_unavailable_reason}
                            histogramBins={summary?.histogram_bins}
                            sharedBins={summary?.shared_bins}
                            isRecomputing={isRecomputingSummary}
                            onRecompute={onRecomputeSummary}
                        />
                    </div>
                </div>
            )}

            {/* 1) Single-residue frustration index along sequence */}
            {model.residueLabels.length > 0 && (
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 space-y-1">
                    <div className="px-1">
                        <h3 className="text-sm font-semibold text-slate-100">Single-residue frustration index along sequence</h3>
                        <p className="text-xs text-slate-400">
                            Dashed lines mark native single-residue thresholds (&lt;= {model.thresholds.highlyMax} highly frustrated, &gt; {model.thresholds.minimallyMin} minimally frustrated). Click a point to select its residue.
                        </p>
                    </div>
                    <InspectablePlot
                        figureLabel="Single-residue frustration index along sequence"
                        data={profileData}
                        layout={profileLayout}
                        config={PLOT_CONFIG}
                        style={{ width: '100%', height: 320 }}
                        useResizeHandler
                        onClick={handleResiduePointClick}
                    />
                </div>
            )}

            {/* 2) Mode frustration score distributions: (a) box-and-whisker + (b) interactive histogram */}
            {model.modeDistributions.length > 0 && (
                <div className="grid gap-4 xl:grid-cols-2" data-frustratometer-mode-distributions>
                    <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 space-y-2">
                        <div className="px-1">
                            <h3 className="text-sm font-semibold text-slate-100">Mode frustration score distributions</h3>
                            <p className="text-xs text-slate-400">
                                Side-by-side box-and-whisker quantiles (Q1, median, Q3, min–max, mean ± SD) across computed modes from Stats Toolkit.
                                {model.modeDistributions.some((entry) => entry.mode === 'smooth')
                                    ? ' Smooth uses an inverted scale (> 0.8 highly frustrated, <= -1.2 minimally frustrated).'
                                    : ''}
                            </p>
                        </div>
                        {model.statsReady && model.hasAnyModeBoxStats ? (
                            <InspectablePlot
                                figureLabel="Mode frustration score distributions"
                                data={modeBoxData}
                                layout={modeBoxLayout}
                                config={PLOT_CONFIG}
                                style={{ width: '100%', height: 320 }}
                                useResizeHandler
                            />
                        ) : (
                            <StatsRequiredNotice
                                testId="mode-box"
                                statsStatus={model.statsStatus}
                                reason={model.statsUnavailableReason}
                                detail="Mode box-and-whisker quantiles are computed strictly by backend Stats Toolkit (no client-side quartile or SD fallback)."
                            />
                        )}
                    </div>

                    <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 space-y-2">
                        <div className="flex flex-wrap items-start justify-between gap-2 px-1">
                            <div>
                                <h3 className="text-sm font-semibold text-slate-100">Mode frustration histogram</h3>
                                {activeHistogramEntry && (
                                    <p className="text-xs text-slate-400">
                                        {activeHistogramEntry.thresholdNote}
                                    </p>
                                )}
                            </div>
                            <div className="flex flex-wrap items-center gap-1 text-xs" role="group" aria-label="Histogram mode selector">
                                {model.modeDistributions.map((entry) => (
                                    <button
                                        key={entry.mode}
                                        type="button"
                                        aria-pressed={activeHistogramEntry?.mode === entry.mode}
                                        onClick={() => setSelectedHistogramMode(entry.mode)}
                                        className={`rounded border px-2 py-0.5 ${
                                            activeHistogramEntry?.mode === entry.mode
                                                ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
                                                : 'border-slate-700 text-slate-400 hover:text-slate-200'
                                        }`}
                                    >
                                        {entry.label}
                                    </button>
                                ))}
                            </div>
                        </div>
                        {activeHistogramEntry && model.statsReady && activeHistogramEntry.histogram ? (
                            <>
                                <div className="flex flex-wrap gap-3 px-1 font-mono text-[11px] text-slate-400">
                                    <span>n={activeHistogramEntry.scored}</span>
                                    <span>Median {activeHistogramEntry.median?.toFixed(3) ?? '—'}</span>
                                    <span>Mean {activeHistogramEntry.mean?.toFixed(3) ?? '—'}</span>
                                    <span>IQR [{activeHistogramEntry.q1?.toFixed(3) ?? '—'}, {activeHistogramEntry.q3?.toFixed(3) ?? '—'}]</span>
                                    <span>SD {activeHistogramEntry.std?.toFixed(3) ?? '—'}</span>
                                </div>
                                <InspectablePlot
                                    figureLabel={`${activeHistogramEntry.label} frustration histogram`}
                                    data={modeHistogramData}
                                    layout={modeHistogramLayout}
                                    config={PLOT_CONFIG}
                                    style={{ width: '100%', height: 300 }}
                                    useResizeHandler
                                />
                            </>
                        ) : (
                            <StatsRequiredNotice
                                testId="mode-histogram"
                                statsStatus={model.statsStatus}
                                reason={model.statsUnavailableReason}
                                detail="Mode histograms are binned strictly by backend Stats Toolkit (no client-side histogram fallback)."
                            />
                        )}
                    </div>
                </div>
            )}

            {/* 3) 5A contact frustration density along sequence */}
            {model.densityMode && densityData.length > 0 && (
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2 px-1">
                        <div>
                            <h3 className="text-sm font-semibold text-slate-100">5Å contact frustration density along sequence</h3>
                            <p className="text-xs text-slate-400">
                                Stacked counts of highly, neutral, and minimally frustrated contacts within 5Å of each residue.
                            </p>
                        </div>
                        {hasMutDens && hasCfgDens && (
                            <div className="flex items-center gap-1.5 text-xs">
                                <span className="text-slate-400">5Å density source:</span>
                                {(['mutational', 'configurational'] as const).map((m) => (
                                    <button
                                        key={m}
                                        type="button"
                                        aria-pressed={model.densityMode === m}
                                        onClick={() => setPreferredDensityMode(m)}
                                        className={`rounded border px-2 py-0.5 ${
                                            model.densityMode === m
                                                ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
                                                : 'border-slate-700 text-slate-400 hover:text-slate-200'
                                        }`}
                                    >
                                        {m}
                                    </button>
                                ))}
                            </div>
                        )}
                    </div>
                    <InspectablePlot
                        figureLabel={`5A ${model.densityMode} contact frustration density`}
                        data={densityData}
                        layout={densityLayout}
                        config={PLOT_CONFIG}
                        style={{ width: '100%', height: 300 }}
                        useResizeHandler
                    />
                </div>
            )}

            {/* 4) Class counts across computed modes */}
            {model.modeDistributions.length > 0 && (
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 space-y-1">
                    <div className="px-1">
                        <h3 className="text-sm font-semibold text-slate-100">Class counts across computed modes</h3>
                        <p className="text-xs text-slate-400">
                            Native class totals per mode using each mode&apos;s PyTorch Frustratometer thresholds.
                        </p>
                    </div>
                    <InspectablePlot
                        figureLabel="Class counts across computed modes"
                        data={modesData}
                        layout={modesLayout}
                        config={PLOT_CONFIG}
                        style={{ width: '100%', height: 260 }}
                        useResizeHandler
                    />
                </div>
            )}

            {/* 5) Full 20-AA Single-Residue Mutation Landscape Suite */}
            {isLoadingMutations && !ml && summary?.available_scans?.singleresidue_mutations && (
                <div role="status" className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs text-slate-400">
                    Loading single-residue 20-AA mutation scan landscape…
                </div>
            )}

            {ml && (
                <section
                    aria-label="Single-residue 20-AA mutation landscape analytics"
                    data-frustratometer-mutation-landscape
                    className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/60"
                >
                    <div className="border-b border-slate-800 px-4 py-3">
                        <h2 className="text-sm font-semibold text-slate-100">Single-residue 20-AA mutation landscape</h2>
                        <p className="mt-0.5 text-xs text-slate-400">
                            Covers {ml.residueCount.toLocaleString()} residues × 20 canonical amino acids ({(ml.residueCount * 20).toLocaleString()} slots, including native WT). Native single-residue thresholds: &lt;= {model.thresholds.highlyMax} highly frustrated, &gt; {model.thresholds.minimallyMin} minimally frustrated.
                        </p>
                    </div>

                    <div className="grid gap-4 p-3 xl:grid-cols-2">
                        {/* 5a) Complete 20-AA score heatmap */}
                        <article className="rounded-lg border border-slate-800 bg-slate-950/40 p-3 space-y-1 xl:col-span-2">
                            <h3 className="text-sm font-medium text-slate-100">Complete 20-AA score heatmap</h3>
                            <p className="text-xs text-slate-400">
                                Single-residue frustration index for every residue and canonical amino acid (including native WT). RdBu diverging scale centered at 0 (red = highly frustrated, blue = minimally frustrated). Click any cell to inspect that substitution.
                            </p>
                            <InspectablePlot
                                figureLabel="Complete 20-AA single-residue score heatmap"
                                data={heatmapData}
                                layout={heatmapLayout}
                                config={PLOT_CONFIG}
                                style={{ width: '100%', height: 460 }}
                                useResizeHandler
                                onClick={handleHeatmapClick}
                            />
                        </article>

                        {/* 5b) Score distributions by amino acid */}
                        <article className="rounded-lg border border-slate-800 bg-slate-950/40 p-3 space-y-2 xl:col-span-2">
                            <div>
                                <h3 className="text-sm font-medium text-slate-100">Score distributions by amino acid</h3>
                                <p className="text-xs text-slate-400">
                                    Box-and-whisker distributions per canonical amino acid (A–Y, including native WT) using Stats Toolkit Q1, median, Q3, min–max, mean, and SD with native thresholds ({model.thresholds.highlyMax}, {model.thresholds.minimallyMin}).
                                </p>
                            </div>
                            {model.statsReady && ml.hasAnyAminoAcidBoxStats ? (
                                <InspectablePlot
                                    figureLabel="Score distributions by amino acid"
                                    data={aaBoxData}
                                    layout={aaBoxLayout}
                                    config={PLOT_CONFIG}
                                    style={{ width: '100%', height: 380 }}
                                    useResizeHandler
                                />
                            ) : (
                                <StatsRequiredNotice
                                    testId="aa-box"
                                    statsStatus={model.statsStatus}
                                    reason={model.statsUnavailableReason}
                                    detail="Per-amino-acid box-and-whisker quartiles and SD require Stats Toolkit mutation_scan_statistics (no client-side quartile or SD fallback)."
                                />
                            )}
                        </article>

                        {/* 5c) Best and worst alternatives along sequence */}
                        <article className="rounded-lg border border-slate-800 bg-slate-950/40 p-3 space-y-1 xl:col-span-2">
                            <h3 className="text-sm font-medium text-slate-100">Best and worst alternatives along sequence</h3>
                            <p className="text-xs text-slate-400">
                                Highest and lowest scored non-native single-residue frustration index shifts relative to native. Delta = mutant - native frustration index; not a redesign recommendation.
                            </p>
                            <InspectablePlot
                                figureLabel="Best and worst alternatives along sequence"
                                data={alternativeEnvelopeData}
                                layout={alternativeEnvelopeLayout}
                                config={PLOT_CONFIG}
                                style={{ width: '100%', height: 340 }}
                                useResizeHandler
                                onClick={handleResiduePointClick}
                            />
                        </article>

                        {/* 5d) Frustration classes among alternatives */}
                        <article className="rounded-lg border border-slate-800 bg-slate-950/40 p-3 space-y-1">
                            <h3 className="text-sm font-medium text-slate-100">Frustration classes among alternatives</h3>
                            <p className="text-xs text-slate-400">
                                Per-residue fraction of scored non-native substitutions that are highly frustrated (&lt;= {model.thresholds.highlyMax}) versus minimally frustrated (&gt; {model.thresholds.minimallyMin}).
                            </p>
                            <InspectablePlot
                                figureLabel="Frustration classes among alternatives"
                                data={alternativeBurdenData}
                                layout={alternativeBurdenLayout}
                                config={PLOT_CONFIG}
                                style={{ width: '100%', height: 360 }}
                                useResizeHandler
                                onClick={handleResiduePointClick}
                            />
                        </article>

                        {/* 5e) Native versus typical alternative scatter */}
                        <article className="rounded-lg border border-slate-800 bg-slate-950/40 p-3 space-y-2">
                            <div>
                                <h3 className="text-sm font-medium text-slate-100">Native versus typical alternative</h3>
                                <p className="text-xs text-slate-400">
                                    One point per residue: native single-residue frustration index versus Stats Toolkit median non-native alternative frustration index, colored by highly frustrated alternative fraction. Click a point to select its residue.
                                </p>
                            </div>
                            {!model.statsReady || !summary?.mutation_scan_statistics ? (
                                <StatsRequiredNotice
                                    testId="native-vs-alt"
                                    statsStatus={model.statsStatus}
                                    reason={model.statsUnavailableReason}
                                    detail="Per-residue median non-native scores come strictly from Stats Toolkit mutation_scan_statistics (no client-side median fallback)."
                                />
                            ) : ml.perResidueAlternativesTruncated && !ml.hasAnyMedianAlternative ? (
                                <div
                                    role="status"
                                    data-per-residue-alternatives-truncated="true"
                                    className="rounded-lg border border-amber-500/40 bg-amber-950/25 px-3 py-4 text-xs text-amber-200"
                                >
                                    Per-residue non-native alternative statistics were omitted by the backend Stats Toolkit column budget (per_residue_alternatives_truncated). No client-side median fallback is computed.
                                </div>
                            ) : (
                                <>
                                    {ml.perResidueAlternativesTruncated && (
                                        <div
                                            role="status"
                                            data-per-residue-alternatives-truncated="true"
                                            className="rounded-lg border border-amber-500/40 bg-amber-950/25 px-3 py-2 text-xs text-amber-200"
                                        >
                                            Per-residue non-native alternative statistics were truncated by the Stats Toolkit column budget; only residues returned by Stats Toolkit are plotted.
                                        </div>
                                    )}
                                    <InspectablePlot
                                        figureLabel="Native versus typical alternative"
                                        data={nativeVsAltData}
                                        layout={nativeVsAltLayout}
                                        config={PLOT_CONFIG}
                                        style={{ width: '100%', height: 360 }}
                                        useResizeHandler
                                        onClick={handleResiduePointClick}
                                    />
                                </>
                            )}
                        </article>

                        {/* 5f) Frustration classes by amino acid */}
                        <article className="rounded-lg border border-slate-800 bg-slate-950/40 p-3 space-y-1 xl:col-span-2">
                            <h3 className="text-sm font-medium text-slate-100">Frustration classes by amino acid</h3>
                            <p className="text-xs text-slate-400">
                                100% stacked frustration class breakdown per canonical amino acid (A–Y) across all residues, including native WT and unavailable slots.
                            </p>
                            <InspectablePlot
                                figureLabel="Frustration classes by amino acid"
                                data={aaCompositionData}
                                layout={aaCompositionLayout}
                                config={PLOT_CONFIG}
                                style={{ width: '100%', height: 360 }}
                                useResizeHandler
                            />
                        </article>
                    </div>
                </section>
            )}
        </div>
    );
}

export default memo(FrustratometerPlotlyAnalytics);
