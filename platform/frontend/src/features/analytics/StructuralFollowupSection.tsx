import type { Annotations, Data, Shape } from 'plotly.js';
import { ConfidenceProfile } from '../../components/ConfidenceProfile';
import { InspectablePlot } from '../../components/InspectablePlot';
import { AXIS_COLOR, CHART_BG, DEFAULT_PLOT_CONFIG, FONT_COLOR, PLOT_BG } from './analyticsTypes';
import { PlotCard, SectionHeader } from './AnalyticsPlotPrimitives';
import type { LegacyAnalyticsState } from './useLegacyAnalyticsState';

export function StructuralFollowupSection({ state }: { state: LegacyAnalyticsState }) {
    const {
        activeDesignId,
        designPickerQuery,
        setDesignPickerQuery,
        designPickerMatchCount,
        designPickerOptions,
        setSelectedDesignId,
        getLensPickerMetricLabel,
        structural,
    } = state;
    const {
        supportsChainMetrics,
        supportsPaeMatrix,
        chainMetricsRun,
        chainMetrics,
        runChainMetrics,
        chainLoading,
        chainMetricsStatusCopy,
        paeRun,
        paeMatrix,
        runPaeMatrix,
        paeLoading,
        paeStatusCopy,
        chainRegions,
    } = structural;

    return (
        <section className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <SectionHeader
                    title="Per-Residue Validation Confidence"
                    description="Chain-resolved validator confidence and PAE for the selected design."
                    count={chainMetrics ? Object.keys(chainMetrics).length : 0}
                    accentClass="border-slate-700 bg-slate-800/70 text-slate-200"
                />
                <div className="flex flex-wrap items-center gap-3">
                    <input
                        type="search"
                        value={designPickerQuery}
                        onChange={(event) => setDesignPickerQuery(event.target.value)}
                        placeholder="Search designs by name or ID"
                        className="min-w-[18rem] rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500"
                    />
                    <span className="rounded-full border border-slate-700 bg-slate-900/70 px-3 py-1 text-xs font-medium text-slate-300">
                        {designPickerMatchCount.toLocaleString()} matches
                    </span>
                    <select
                        value={activeDesignId}
                        onChange={(event) => setSelectedDesignId(event.target.value)}
                        className="min-w-[22rem] rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-100"
                    >
                        {designPickerOptions.map((design) => (
                            <option key={design.id} value={design.id}>
                                {design.name}
                                {getLensPickerMetricLabel(design) ? ` (${getLensPickerMetricLabel(design)})` : ''}
                            </option>
                        ))}
                    </select>
                </div>
            </div>

            {(supportsChainMetrics || supportsPaeMatrix) && (
                <div className="grid grid-cols-1 gap-3 rounded-2xl border border-slate-700/60 bg-slate-900/50 p-4 shadow-xl shadow-slate-950/20 md:grid-cols-2">
                    {supportsChainMetrics && (
                        <div className="flex items-start justify-between gap-3">
                            <div>
                                <div className="text-xs font-semibold uppercase tracking-wider text-slate-500">Chain Metrics</div>
                                <div className="mt-1 text-sm text-slate-200">{chainMetricsStatusCopy}</div>
                                <div className="mt-1 text-xs text-slate-500">Persisted per-chain pLDDT traces and residue numbering for this design.</div>
                                {chainMetricsRun?.error_message && (
                                    <div className="mt-2 text-xs text-rose-300">Last error: {chainMetricsRun.error_message}</div>
                                )}
                            </div>
                            <button
                                type="button"
                                onClick={() => runChainMetrics.mutate()}
                                disabled={chainLoading}
                                className={`rounded border px-3 py-2 text-[11px] font-semibold uppercase tracking-wider transition-colors ${chainLoading
                                    ? 'cursor-wait border-slate-700 bg-slate-800 text-slate-500'
                                    : 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/20'
                                    }`}
                            >
                                {chainLoading ? 'Running…' : chainMetrics ? 'Refresh' : 'Run'}
                            </button>
                        </div>
                    )}
                    {supportsPaeMatrix && (
                        <div className="flex items-start justify-between gap-3">
                            <div>
                                <div className="text-xs font-semibold uppercase tracking-wider text-slate-500">PAE Matrix</div>
                                <div className="mt-1 text-sm text-slate-200">{paeStatusCopy}</div>
                                <div className="mt-1 text-xs text-slate-500">Persisted aligned-error matrix for this design.</div>
                                {paeRun?.error_message && (
                                    <div className="mt-2 text-xs text-rose-300">Last error: {paeRun.error_message}</div>
                                )}
                            </div>
                            <button
                                type="button"
                                onClick={() => runPaeMatrix.mutate()}
                                disabled={paeLoading}
                                className={`rounded border px-3 py-2 text-[11px] font-semibold uppercase tracking-wider transition-colors ${paeLoading
                                    ? 'cursor-wait border-slate-700 bg-slate-800 text-slate-500'
                                    : 'border-fuchsia-500/40 bg-fuchsia-500/10 text-fuchsia-300 hover:bg-fuchsia-500/20'
                                    }`}
                            >
                                {paeLoading ? 'Running…' : paeMatrix ? 'Refresh' : 'Run'}
                            </button>
                        </div>
                    )}
                </div>
            )}

            {supportsChainMetrics && (
                <PlotCard
                    title="Per-Residue pLDDT Profile"
                    description="Chain-by-chain confidence curves for the selected design."
                    hasData={!!chainMetrics && Object.keys(chainMetrics).length > 0}
                    emptyMessage="No cached chain metrics are available for the selected design. Run Chain Metrics above to persist them."
                >
                    {chainLoading ? (
                        <div className="flex h-[380px] items-center justify-center text-slate-400">Loading per-chain confidence...</div>
                    ) : (
                        <ConfidenceProfile chainMetrics={chainMetrics || {}} />
                    )}
                </PlotCard>
            )}

            {supportsPaeMatrix && (
                <PlotCard
                    title="Predicted Aligned Error"
                    description="PAE matrix; chain bands when available."
                    hasData={!!paeMatrix}
                    emptyMessage="No cached PAE matrix is available for the selected design. Run PAE Matrix above to persist it."
                >
                    {paeLoading ? (
                        <div className="flex h-[560px] items-center justify-center text-slate-400">Loading PAE matrix...</div>
                    ) : paeMatrix ? (
                        (() => {
                            const totalResidues = chainRegions.reduce((sum, region) => sum + (region.end - region.start), 0);
                            const scale = totalResidues > 0 ? paeMatrix.size / totalResidues : 1;
                            const scaledRegions = chainRegions.map((region) => ({
                                ...region,
                                start: region.start * scale,
                                end: region.end * scale,
                            }));

                            const dividerShapes: Partial<Shape>[] = scaledRegions.slice(1).flatMap((region) => ([
                                { type: 'line' as const, x0: region.start, x1: region.start, y0: 0, y1: paeMatrix.size, line: { color: '#ffffff', width: 1.5 } },
                                { type: 'line' as const, x0: 0, x1: paeMatrix.size, y0: region.start, y1: region.start, line: { color: '#ffffff', width: 1.5 } },
                            ]));

                            const bandShapes: Partial<Shape>[] = scaledRegions.flatMap((region) => ([
                                {
                                    type: 'rect' as const,
                                    x0: region.start,
                                    x1: region.end,
                                    y0: -8,
                                    y1: -2,
                                    fillcolor: region.color,
                                    line: { width: 0 },
                                    yref: 'y' as const,
                                },
                                {
                                    type: 'rect' as const,
                                    x0: -8,
                                    x1: -2,
                                    y0: region.start,
                                    y1: region.end,
                                    fillcolor: region.color,
                                    line: { width: 0 },
                                    xref: 'x' as const,
                                },
                            ]));

                            const annotations: Partial<Annotations>[] = scaledRegions.flatMap((region) => ([
                                {
                                    x: (region.start + region.end) / 2,
                                    y: paeMatrix.size + 14,
                                    text: `<b>${region.label}</b>`,
                                    showarrow: false,
                                    font: { size: 11, color: region.color },
                                },
                                {
                                    x: -18,
                                    y: (region.start + region.end) / 2,
                                    text: `<b>${region.label}</b>`,
                                    showarrow: false,
                                    font: { size: 11, color: region.color },
                                    textangle: '-90',
                                },
                            ]));

                            return (
                                <InspectablePlot
                                    figureLabel="Predicted Aligned Error"
                                    hideScales
                                    data={[{
                                        type: 'heatmap',
                                        z: paeMatrix.pae_matrix,
                                        colorscale: [
                                            [0, '#0d1f2d'],
                                            [0.15, '#1d4f62'],
                                            [0.35, '#2f8b83'],
                                            [0.55, '#71bf93'],
                                            [0.75, '#d9e8b4'],
                                            [1, '#f6dcc8'],
                                        ],
                                        zmin: 0,
                                        zmax: 30,
                                        hovertemplate: 'Residue %{x} and Residue %{y}<br>PAE: %{z:.2f} A<extra></extra>',
                                        colorbar: {
                                            title: { text: 'PAE (A)', font: { color: FONT_COLOR } },
                                            tickfont: { color: AXIS_COLOR },
                                        },
                                    } as Data]}
                                    layout={{
                                        paper_bgcolor: CHART_BG,
                                        plot_bgcolor: PLOT_BG,
                                        font: { color: FONT_COLOR },
                                        margin: { l: 84, r: 80, t: 24, b: 84 },
                                        xaxis: {
                                            title: { text: 'Scored Residue', font: { color: AXIS_COLOR } },
                                            color: AXIS_COLOR,
                                            scaleanchor: 'y',
                                        },
                                        yaxis: {
                                            title: { text: 'Aligned Residue', font: { color: AXIS_COLOR } },
                                            color: AXIS_COLOR,
                                            autorange: 'reversed',
                                        },
                                        shapes: [...dividerShapes, ...bandShapes],
                                        annotations,
                                    }}
                                    config={DEFAULT_PLOT_CONFIG}
                                    style={{ width: '100%', height: '560px' }}
                                />
                            );
                        })()
                    ) : null}
                </PlotCard>
            )}
        </section>
    );
}
