import { StatsPanelControls } from '../../components/StatsPanelControls';
import {
    ANALYSIS_LENS_ORDER,
    COLOR_SCALE_OPTIONS,
    FAMILY_META,
    MAX_POINT_SIZE,
    MIN_POINT_SIZE,
    type ColorScaleName,
} from './analyticsTypes';
import { SectionHeader } from './AnalyticsPlotPrimitives';
import type { LegacyAnalyticsState } from './useLegacyAnalyticsState';

interface AnalyticsHeaderCardProps {
    jobName?: string;
    jobId?: string | null;
    designCount: number;
    state: LegacyAnalyticsState;
}

export function AnalyticsHeaderCard({ jobName, jobId, designCount, state }: AnalyticsHeaderCardProps) {
    const {
        colorScale, setColorScale,
        reverseColorScale, setReverseColorScale,
        pointSize, setPointSize, formattedPointSize,
        analysisLensOverride, setAnalysisLensOverride,
        showAdvancedCharts, setShowAdvancedCharts,
        showPlotlyLab, setShowPlotlyLab,
        sourceDesignCount, isDesignSampled,
        jobAnalyticsData, jobAnalyticsError,
        storedCorrelationRun, correlationRunError,
        recomputeJobSummary, recomputeJobCorrelation,
        getMetricLabel,
        familyMetricKeys, familyDesignCounts,
        autoDetectedAnalysisLens, resolvedAnalysisLens, orderedLensSummary,
    } = state;

    return (
        <div className="rounded-2xl border border-slate-800 bg-slate-900/55 p-5 shadow-xl shadow-slate-950/20">
            <div className="flex flex-wrap items-start justify-between gap-4">
                <div>
                    <h1 className="text-lg font-semibold text-slate-100">
                        Analytics Dashboard
                        {jobName ? <span className="font-normal text-slate-400"> - {jobName}</span> : null}
                    </h1>
                    <p className="mt-2 max-w-4xl text-sm text-slate-400">
                        Plotly analytics are now keyed off the flattened metric surface from the results API instead of a Boltz-only schema.
                        Existing RFA, FAMPNN, PPIFlow, PyTorch Frustratometer, and Protenix signals render directly, and new numeric keys from stage outputs will appear in the custom lab without another dashboard rewrite.
                    </p>
                </div>
                <div className="flex flex-wrap items-center gap-3">
                    {jobId && (
                        <StatsPanelControls
                            kind="summary"
                            statsRunId={jobAnalyticsData?.stats_run?.run_id}
                            stale={Boolean(jobAnalyticsData?.stale)}
                            status={jobAnalyticsError ? 'unavailable' : jobAnalyticsData?.stats_status}
                            reason={jobAnalyticsData?.reason}
                            histogramBins={jobAnalyticsData?.histogram_bins}
                            sharedBins={jobAnalyticsData?.shared_bins}
                            onRecompute={(opts) => recomputeJobSummary.mutate(opts)}
                            isRecomputing={recomputeJobSummary.isPending}
                        />
                    )}
                    {jobAnalyticsData?.metrics && jobAnalyticsData.stats_run && (
                        <details className="text-xs" data-job-metric-summary="true">
                            <summary>Saved job statistics</summary>
                            <table><thead><tr><th>Metric</th><th>Count</th><th>Sample SD</th></tr></thead>
                                <tbody>{Object.entries(jobAnalyticsData.metrics).map(([key, dist]) => dist && (
                                    <tr key={key} data-summary-metric={key}><th>{getMetricLabel(key)}</th>
                                        <td>{dist.count ?? '—'}</td><td>{dist.std_dev ?? '—'}</td></tr>
                                ))}</tbody>
                            </table>
                        </details>
                    )}
                    {jobId && showAdvancedCharts && (
                        <StatsPanelControls
                            kind="correlation"
                            statsRunId={storedCorrelationRun?.stats_run?.run_id}
                            stale={Boolean(storedCorrelationRun?.stale)}
                            status={correlationRunError ? 'unavailable' : storedCorrelationRun?.status}
                            reason={storedCorrelationRun?.reason}
                            method={storedCorrelationRun?.result?.method ?? (storedCorrelationRun?.params?.method as string | undefined)}
                            pAdjustMethod={storedCorrelationRun?.result?.p_adjust_method ?? (storedCorrelationRun?.params?.p_adjust_method as string | undefined)}
                            onRecompute={(opts) => recomputeJobCorrelation.mutate(opts)}
                            isRecomputing={recomputeJobCorrelation.isPending}
                        />
                    )}
                    <button
                        type="button"
                        className="rounded-lg border px-3 py-2 text-sm"
                        aria-expanded={showPlotlyLab}
                        onClick={() => setShowPlotlyLab(value => !value)}
                    >
                        {showPlotlyLab ? 'Close custom charts' : 'Open custom charts'}
                    </button>
                    <button
                        type="button"
                        onClick={() => setShowAdvancedCharts((current) => !current)}
                        className={`rounded-lg border px-3 py-2 text-xs font-medium transition-colors ${
                            showAdvancedCharts
                                ? 'border-violet-500/40 bg-violet-500/15 text-violet-100'
                                : 'border-slate-700 bg-slate-900/70 text-slate-300 hover:bg-slate-800'
                        }`}
                    >
                        {showAdvancedCharts ? 'Hide Advanced Charts' : 'Show Advanced Charts'}
                    </button>
                    <label className="text-xs font-medium uppercase tracking-wide text-slate-500" htmlFor="analytics-color-scale">
                        Color Scale
                    </label>
                    <select
                        id="analytics-color-scale"
                        value={colorScale}
                        onChange={(event) => setColorScale(event.target.value as ColorScaleName)}
                        className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-100"
                    >
                        {COLOR_SCALE_OPTIONS.map((option) => (
                            <option key={option.value} value={option.value}>{option.label}</option>
                        ))}
                    </select>
                    <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-200">
                        <input
                            type="checkbox"
                            checked={reverseColorScale}
                            onChange={(event) => setReverseColorScale(event.target.checked)}
                            className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-violet-500 focus:ring-violet-500 focus:ring-offset-slate-900"
                        />
                        Reverse
                    </label>
                    <label className="text-xs font-medium uppercase tracking-wide text-slate-500" htmlFor="analytics-point-size">
                        Point Size
                    </label>
                    <input
                        id="analytics-point-size"
                        type="range"
                        min={MIN_POINT_SIZE}
                        max={MAX_POINT_SIZE}
                        step={0.5}
                        value={pointSize}
                        onChange={(event) => setPointSize(Number(event.target.value))}
                        className="h-2 w-28 cursor-pointer accent-violet-400"
                    />
                    <span className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-100">
                        {formattedPointSize}px
                    </span>
                </div>
            </div>
            <div className="mt-4 flex flex-wrap gap-2">
                {orderedLensSummary.map((family) => {
                    const meta = FAMILY_META[family];
                    const count = familyDesignCounts[family];
                    if (!count && !familyMetricKeys[family].length) return null;
                    return (
                        <button
                            key={family}
                            type="button"
                            onClick={() => setAnalysisLensOverride(family)}
                            className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${meta.accent} ${resolvedAnalysisLens === family ? 'ring-1 ring-white/30' : 'opacity-80 hover:opacity-100'}`}
                        >
                            {meta.title}: {count}
                        </button>
                    );
                })}
                <button
                    type="button"
                    onClick={() => setAnalysisLensOverride('auto')}
                    className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${analysisLensOverride === 'auto' ? 'border-slate-500 bg-slate-700 text-slate-100 ring-1 ring-white/20' : 'border-slate-700 bg-slate-800/60 text-slate-300 hover:bg-slate-800'}`}
                >
                    Auto Focus: {FAMILY_META[autoDetectedAnalysisLens].title}
                </button>
                <span className="rounded-full border border-slate-700 bg-slate-800/60 px-3 py-1 text-xs font-medium text-slate-300">
                    {designCount} charted designs
                </span>
                {isDesignSampled && (
                    <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-3 py-1 text-xs font-medium text-amber-200">
                        Sampling {designCount} of {sourceDesignCount} loaded designs
                    </span>
                )}
            </div>
        </div>
    );
}

export function AnalyticsFocusedSummarySection({ designCount, state }: { designCount: number; state: LegacyAnalyticsState }) {
    const {
        analysisLensOverride, setAnalysisLensOverride,
        familyDesignCounts,
        rankedAvailableAnalysisLenses,
        resolvedAnalysisLens,
        focusMeta, focusDescription, focusMetricPreview,
        lensPrimaryMetricKey, lensPrimaryMetricDescription,
        getMetricLabel,
    } = state;

    return (
        <section className="space-y-4">
            <SectionHeader
                title={`Focused Analysis - ${focusMeta.title}`}
                description={focusDescription}
                count={familyDesignCounts[resolvedAnalysisLens] || designCount}
                accentClass={focusMeta.accent}
            />
            <div className="flex flex-wrap gap-2">
                <button
                    type="button"
                    onClick={() => setAnalysisLensOverride('auto')}
                    className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${analysisLensOverride === 'auto' ? 'border-slate-500 bg-slate-700 text-slate-100' : 'border-slate-700 bg-slate-900 text-slate-300 hover:bg-slate-800'}`}
                >
                    Auto
                </button>
                {ANALYSIS_LENS_ORDER.filter((lens) => rankedAvailableAnalysisLenses.includes(lens)).map((lens) => (
                    <button
                        key={lens}
                        type="button"
                        onClick={() => setAnalysisLensOverride(lens)}
                        className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${resolvedAnalysisLens === lens ? FAMILY_META[lens].accent : 'border-slate-700 bg-slate-900 text-slate-300 hover:bg-slate-800'}`}
                    >
                        {FAMILY_META[lens].title}
                    </button>
                ))}
            </div>
            <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
                <div className="rounded-2xl border border-slate-700/60 bg-slate-900/55 p-4 shadow-xl shadow-slate-950/20">
                    <div className="text-sm font-semibold text-slate-100">Current Lens</div>
                    <p className="mt-2 text-sm text-slate-300">{focusMeta.title}</p>
                    <p className="mt-2 text-xs leading-5 text-slate-400">
                        Lens-native metrics first.
                    </p>
                </div>
                <div className="rounded-2xl border border-slate-700/60 bg-slate-900/55 p-4 shadow-xl shadow-slate-950/20">
                    <div className="text-sm font-semibold text-slate-100">Detected Metrics</div>
                    {focusMetricPreview.length > 0 ? (
                        <div className="mt-3 flex flex-wrap gap-2">
                            {focusMetricPreview.map((key) => (
                                <span key={key} className="rounded-full border border-slate-700 bg-slate-800/70 px-2.5 py-1 text-[11px] text-slate-300">
                                    {getMetricLabel(key)}
                                </span>
                            ))}
                        </div>
                    ) : (
                        <p className="mt-2 text-xs leading-5 text-slate-500">
                            No lens-specific metrics are persisted yet for this family.
                        </p>
                    )}
                </div>
                <div className="rounded-2xl border border-slate-700/60 bg-slate-900/55 p-4 shadow-xl shadow-slate-950/20">
                    <div className="text-sm font-semibold text-slate-100">Primary Signal</div>
                    <p className="mt-2 text-sm text-slate-300">
                        {lensPrimaryMetricKey ? getMetricLabel(lensPrimaryMetricKey) : 'Lens-native metrics'}
                    </p>
                    <p className="mt-2 text-xs leading-5 text-slate-400">
                        {lensPrimaryMetricDescription}
                    </p>
                </div>
            </div>
        </section>
    );
}
