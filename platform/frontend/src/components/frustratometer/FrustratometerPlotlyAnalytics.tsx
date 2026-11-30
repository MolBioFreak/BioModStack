import { memo, useMemo, useState } from 'react';
import { InspectablePlot } from '../InspectablePlot';
import type { Data, Layout, PlotMouseEvent } from 'plotly.js';
import {
    formatThresholdNote,
    type FrustratometerResidueRow,
    type FrustratometerSummary,
} from '../../lib/frustratometerApi';
import { StatsPanelControls, type SummaryRecomputeOptions } from '../StatsPanelControls';
import { useThemeColors, useThemePlotlyLayout } from '../useThemeColors';
import { buildFrustratometerPlotlyModel } from './frustratometerPlotlyModel';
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
    selectedResidueKey?: string | null;
    onSelectResidue?: (residueKey: string) => void;
    isRecomputingSummary?: boolean;
    onRecomputeSummary?: (options: SummaryRecomputeOptions) => void;
}

function FrustratometerPlotlyAnalytics({
    summary,
    residues,
    selectedResidueKey,
    onSelectResidue,
    isRecomputingSummary,
    onRecomputeSummary,
}: FrustratometerPlotlyAnalyticsProps) {
    const [preferredDensityMode, setPreferredDensityMode] = useState<'mutational' | 'configurational'>('mutational');
    const model = useMemo(
        () => buildFrustratometerPlotlyModel(summary, residues, preferredDensityMode),
        [summary, residues, preferredDensityMode],
    );
    const colors = useThemeColors();
    const baseLayout = useThemePlotlyLayout();

    const hasMutDens = useMemo(() => residues.some((r) => Boolean(r.mutational_5adens)), [residues]);
    const hasCfgDens = useMemo(() => residues.some((r) => Boolean(r.configurational_5adens)), [residues]);

    const {
        profileData,
        profileLayout,
        densityData,
        densityLayout,
        modesData,
        modesLayout,
    } = useMemo(() => {
        const markerColors = model.residueStates.map((st) => FRUSTRATOMETER_HEX[st]);
        const markerSizes = model.residueKeys.map((key) => (key === selectedResidueKey ? 10 : 5));
        const commonLayout: Partial<Layout> = {
            ...baseLayout,
            margin: { l: 56, r: 20, t: 38, b: 56 },
            autosize: true,
            hovermode: 'closest',
        };

        const profileData: Data[] = [{
            type: 'scatter',
            mode: 'lines+markers',
            name: 'Calculated frustration index',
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
            title: { text: 'Single-residue calculated frustration index', font: { color: colors.textPrimary, size: 13 } },
            yaxis: {
                ...baseLayout.yaxis,
                title: { text: 'Calculated frustration index', font: { color: colors.textSecondary } },
            },
            xaxis: {
                ...baseLayout.xaxis,
                title: { text: 'Residue (author identity)', font: { color: colors.textSecondary } },
            },
            shapes: [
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
            ],
        };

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
        };

        const modeEntries: Array<{ name: string; highly: number; neutral: number; minimally: number }> = [];
        if (model.singleresidueSummary) {
            modeEntries.push({
                name: 'singleresidue',
                highly: model.singleresidueSummary.highlyCount,
                neutral: model.singleresidueSummary.neutralCount,
                minimally: model.singleresidueSummary.minimallyCount,
            });
        }
        for (const item of model.contactModes) {
            modeEntries.push({
                name: item.mode,
                highly: item.summary.highly_count,
                neutral: item.summary.neutral_count,
                minimally: item.summary.minimally_count,
            });
        }
        const modeLabels = modeEntries.map((e) => e.name);
        const modesData: Data[] = [
            { type: 'bar', name: 'Highly frustrated', x: modeLabels, y: modeEntries.map((e) => e.highly), marker: { color: FRUSTRATOMETER_HEX.highly } },
            { type: 'bar', name: 'Neutral', x: modeLabels, y: modeEntries.map((e) => e.neutral), marker: { color: FRUSTRATOMETER_HEX.neutral } },
            { type: 'bar', name: 'Minimally frustrated', x: modeLabels, y: modeEntries.map((e) => e.minimally), marker: { color: FRUSTRATOMETER_HEX.minimally } },
        ];
        const modesLayout: Partial<Layout> = {
            ...commonLayout,
            barmode: 'stack',
            title: { text: 'Class counts across computed modes', font: { color: colors.textPrimary, size: 13 } },
            yaxis: {
                ...baseLayout.yaxis,
                title: { text: 'Count (residues / contacts)', font: { color: colors.textSecondary } },
            },
        };

        return { profileData, profileLayout, densityData, densityLayout, modesData, modesLayout };
    }, [baseLayout, colors, model, selectedResidueKey]);

    const handleProfileClick = (event: Readonly<PlotMouseEvent>) => {
        const key = event.points?.[0]?.customdata;
        if (typeof key === 'string' && key && onSelectResidue) {
            onSelectResidue(key);
        }
    };

    return (
        <div className="space-y-4" data-frustratometer-plotly-analytics>
            {model.singleresidueSummary && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs text-slate-300">
                    <span>{formatThresholdNote('singleresidue')}</span>
                    <div className="flex flex-wrap items-center gap-3">
                        <span className="font-mono text-slate-400">
                            Mean {model.singleresidueSummary.meanFrstIndex?.toFixed(3) ?? '—'} · Median {model.singleresidueSummary.medianFrstIndex?.toFixed(3) ?? '—'} · Range [{model.singleresidueSummary.minFrstIndex?.toFixed(3) ?? '—'}, {model.singleresidueSummary.maxFrstIndex?.toFixed(3) ?? '—'}]
                        </span>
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

            {model.residueLabels.length > 0 && (
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                    <InspectablePlot
                        figureLabel="Single-residue frustration profile"
                        data={profileData}
                        layout={profileLayout}
                        config={PLOT_CONFIG}
                        style={{ width: '100%', height: 320 }}
                        useResizeHandler
                        onClick={handleProfileClick}
                    />
                </div>
            )}

            {model.densityMode && densityData.length > 0 && (
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 space-y-2">
                    {hasMutDens && hasCfgDens && (
                        <div className="flex items-center justify-end gap-1.5 text-xs">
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
                    <InspectablePlot
                        figureLabel={`5A ${model.densityMode} frustration density`}
                        data={densityData}
                        layout={densityLayout}
                        config={PLOT_CONFIG}
                        style={{ width: '100%', height: 300 }}
                        useResizeHandler
                    />
                </div>
            )}

            {(model.singleresidueSummary || model.contactModes.length > 0) && (
                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                    <InspectablePlot
                        figureLabel="Frustration mode distribution"
                        data={modesData}
                        layout={modesLayout}
                        config={PLOT_CONFIG}
                        style={{ width: '100%', height: 260 }}
                        useResizeHandler
                    />
                </div>
            )}
        </div>
    );
}

export default memo(FrustratometerPlotlyAnalytics);
