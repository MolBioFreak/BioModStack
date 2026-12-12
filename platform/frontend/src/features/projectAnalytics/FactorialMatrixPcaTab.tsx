import { useEffect, useMemo, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { Play, ExternalLink, SlidersHorizontal, Sparkles } from 'lucide-react';
import { Button } from '../../components/ui/Button';
import { InlineStatsToolkitEmbed } from '../../components/InlineStatsToolkitEmbed';
import { PROTEIN_STATS_METRICS, buildStatsToolkitRunUrl } from '../analytics/proteinAdvancedStatsApi';
import {
    runFactorialMatrix,
    type CalibrationBand,
    type FactorialMatrixCell,
    type FactorialMatrixResponse,
    type ProjectAnalyticsConfig,
} from './projectAnalyticsApi';
import type { CalibratedThresholdSelection } from './ProjectAnalyticsPage';

interface FactorialMatrixPcaTabProps {
    projectId: string;
    config: ProjectAnalyticsConfig;
    calibratedThreshold?: CalibratedThresholdSelection | null;
    hydratedResult?: FactorialMatrixResponse | null;
    suggestingFactors?: boolean;
    onSuggestFactors?: () => void;
    onOpenConfig: () => void;
    onActiveStatsRunChange?: (runRef: { runId: string; toolId: string; title: string; entityKind?: 'stats_toolkit_run' | 'analysis_run' } | null) => void;
}

const CLUSTER_COLORS = ['#83a7ff', '#54d8a2', '#b28cff', '#ffb84a', '#ff6b78', '#22d3ee'];

function formatP(p: number | null | undefined): string {
    if (p === null || p === undefined || !Number.isFinite(p)) return '—';
    return p < 0.001 ? p.toExponential(1) : p.toFixed(4);
}

function cellBackgroundStyle(value: number | null, lowerIsBetter: boolean): string {
    if (value === null || !Number.isFinite(value)) return 'transparent';
    const norm = lowerIsBetter
        ? Math.max(0, Math.min(1, (1.0 - value) / 0.6))
        : Math.max(0, Math.min(1, value / 0.9));
    if (norm >= 0.72) return `rgba(84, 216, 162, ${(0.12 + norm * 0.24).toFixed(2)})`;
    if (norm >= 0.35) return `rgba(131, 167, 255, ${(0.10 + norm * 0.20).toFixed(2)})`;
    return 'rgba(147, 159, 182, 0.12)';
}

function calibrationBandMeta(band: CalibrationBand | null | undefined): { label: string; className: string } | null {
    if (band === 'above') {
        return { label: 'Above', className: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300' };
    }
    if (band === 'gray_zone') {
        return { label: 'Gray', className: 'border-amber-500/40 bg-amber-500/15 text-amber-300' };
    }
    if (band === 'below') {
        return { label: 'Below', className: 'border-slate-500/40 bg-slate-500/15 text-slate-300' };
    }
    return null;
}

export function FactorialMatrixPcaTab({
    projectId,
    config,
    calibratedThreshold,
    hydratedResult = null,
    suggestingFactors = false,
    onSuggestFactors,
    onOpenConfig,
    onActiveStatsRunChange,
}: FactorialMatrixPcaTabProps) {
    const [metric, setMetric] = useState<string>('ipsae');
    const [aggregationUnit, setAggregationUnit] = useState<'seed_mean' | 'design_sample' | 'job_median'>('seed_mean');
    const [pcaK, setPcaK] = useState<number>(4);
    const [calibrationThresholdInput, setCalibrationThresholdInput] = useState<string>('');
    const [calibrationGrayMarginInput, setCalibrationGrayMarginInput] = useState<string>('0.05');
    const [selectedCell, setSelectedCell] = useState<FactorialMatrixCell | null>(null);
    const [result, setResult] = useState<FactorialMatrixResponse | null>(hydratedResult);

    useEffect(() => {
        if (hydratedResult) {
            setResult(hydratedResult);
            setSelectedCell(hydratedResult.matrix_cells[0] ?? null);
        }
    }, [hydratedResult]);

    const lowerIsBetter = useMemo(
        () => PROTEIN_STATS_METRICS.some((m) => m.value === metric && m.lowerIsBetter),
        [metric],
    );

    const parsedThreshold = useMemo(() => {
        const trimmed = calibrationThresholdInput.trim();
        if (!trimmed) return null;
        const n = Number(trimmed);
        return Number.isFinite(n) ? n : null;
    }, [calibrationThresholdInput]);

    const parsedGrayMargin = useMemo(() => {
        const trimmed = calibrationGrayMarginInput.trim();
        if (!trimmed) return null;
        const n = Number(trimmed);
        return Number.isFinite(n) && n >= 0 ? n : null;
    }, [calibrationGrayMarginInput]);

    const mutation = useMutation({
        mutationFn: async (nextK?: number) => runFactorialMatrix({
            project_id: projectId,
            factor_rows: config.factor_rows,
            metric,
            aggregation_unit: aggregationUnit,
            pca_n_clusters: nextK ?? pcaK,
            calibration_threshold: parsedThreshold,
            calibration_gray_margin: parsedThreshold !== null ? parsedGrayMargin : null,
        }),
        onSuccess: (data) => {
            setResult(data);
            setSelectedCell(data.matrix_cells[0] ?? null);
            if (onActiveStatsRunChange) {
                if (data.analysis_run_id) {
                    onActiveStatsRunChange({
                        runId: data.analysis_run_id,
                        toolId: 'protein_factorial_matrix_v1',
                        title: `${config.title || 'Project'} · Factorial Matrix (${data.metric})`,
                        entityKind: 'analysis_run',
                    });
                } else {
                    const runId = data.factorial_anova?.stats_run?.run_id ?? data.pca?.stats_run?.run_id;
                    if (runId) {
                        onActiveStatsRunChange({
                            runId,
                            toolId: data.factorial_anova?.stats_run?.tool_id ?? 'inference.factorial_anova',
                            title: `${config.title || 'Project'} · Factorial Matrix (${data.metric})`,
                            entityKind: 'stats_toolkit_run',
                        });
                    }
                }
            }
        },
    });

    const cellMap = useMemo(() => {
        const map = new Map<string, FactorialMatrixCell>();
        for (const cell of result?.matrix_cells ?? []) {
            map.set(`${cell.row_factor}||${cell.col_factor}`, cell);
        }
        return map;
    }, [result]);

    const anovaRowSet = useMemo(() => new Set(result?.anova_subgrid?.rows ?? []), [result]);
    const anovaColSet = useMemo(() => new Set(result?.anova_subgrid?.cols ?? []), [result]);

    const anovaRunId = result?.factorial_anova?.stats_run?.run_id ?? null;
    const pcaRunId = result?.pca?.stats_run?.run_id ?? null;

    const selectedSeedValues = selectedCell?.seed_values ?? selectedCell?.seed_means ?? [];
    const selectedBandMeta = calibrationBandMeta(selectedCell?.calibration_band);

    return (
        <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border-primary bg-surface-secondary p-3">
                <div className="flex flex-wrap items-center gap-2 text-xs">
                    <label className="flex items-center gap-1.5">
                        <span className="text-content-muted">Metric</span>
                        <select
                            aria-label="Factorial metric"
                            value={metric}
                            onChange={(e) => setMetric(e.target.value)}
                            className="rounded-lg border border-border-primary bg-surface-tertiary px-2.5 py-1.5 text-xs text-content-primary"
                        >
                            {PROTEIN_STATS_METRICS.map((m) => (
                                <option key={m.value} value={m.value}>{m.label}</option>
                            ))}
                        </select>
                    </label>
                    <label className="flex items-center gap-1.5">
                        <span className="text-content-muted">Aggregation</span>
                        <select
                            aria-label="Aggregation unit"
                            value={aggregationUnit}
                            onChange={(e) => setAggregationUnit(e.target.value as 'seed_mean' | 'design_sample' | 'job_median')}
                            className="rounded-lg border border-border-primary bg-surface-tertiary px-2.5 py-1.5 text-xs text-content-primary"
                        >
                            <option value="seed_mean">Seed means (zero pseudoreplication)</option>
                            <option value="job_median">Per-job medians</option>
                            <option value="design_sample">All design samples</option>
                        </select>
                    </label>
                    <label className="flex items-center gap-1.5">
                        <span className="text-content-muted">Clades (k)</span>
                        <select
                            aria-label="PCA cluster count"
                            value={String(pcaK)}
                            onChange={(e) => setPcaK(Number(e.target.value))}
                            className="rounded-lg border border-border-primary bg-surface-tertiary px-2.5 py-1.5 text-xs text-content-primary"
                        >
                            {[2, 3, 4, 5, 6].map((k) => (
                                <option key={k} value={String(k)}>k = {k}</option>
                            ))}
                        </select>
                    </label>
                    <label className="flex items-center gap-1.5">
                        <span className="text-content-muted">Calibration threshold</span>
                        <input
                            type="number"
                            step="0.01"
                            aria-label="Calibration threshold"
                            placeholder="Optional"
                            value={calibrationThresholdInput}
                            onChange={(e) => setCalibrationThresholdInput(e.target.value)}
                            className="w-24 rounded-lg border border-border-primary bg-surface-tertiary px-2 py-1.5 font-mono text-xs text-content-primary"
                        />
                    </label>
                    <label className="flex items-center gap-1.5">
                        <span className="text-content-muted">Gray margin</span>
                        <input
                            type="number"
                            step="0.01"
                            min="0"
                            aria-label="Calibration gray margin"
                            value={calibrationGrayMarginInput}
                            onChange={(e) => setCalibrationGrayMarginInput(e.target.value)}
                            className="w-20 rounded-lg border border-border-primary bg-surface-tertiary px-2 py-1.5 font-mono text-xs text-content-primary"
                        />
                    </label>
                    {calibratedThreshold ? (
                        <Button
                            variant="secondary"
                            size="sm"
                            onClick={() => setCalibrationThresholdInput(calibratedThreshold.threshold.toFixed(4))}
                        >
                            Import Youden ({calibratedThreshold.threshold.toFixed(3)})
                        </Button>
                    ) : parsedThreshold === null ? (
                        <span className="rounded-full border border-border-primary bg-surface px-2 py-0.5 text-[11px] text-content-muted">
                            Uncalibrated
                        </span>
                    ) : null}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                    <Button variant="secondary" size="sm" onClick={onOpenConfig}>
                        <SlidersHorizontal className="h-3.5 w-3.5" /> Factor Table ({config.factor_rows.length})
                    </Button>
                    <Button
                        size="sm"
                        disabled={mutation.isPending || config.factor_rows.length < 2}
                        onClick={() => mutation.mutate(pcaK)}
                    >
                        <Play className="h-3.5 w-3.5" />
                        {mutation.isPending ? 'Computing in Stats Toolkit…' : 'Run Factorial & PCA'}
                    </Button>
                </div>
            </div>

            {config.factor_rows.length < 2 && (
                <div className="rounded-xl border border-dashed border-border-primary bg-surface-secondary p-6 text-center text-sm text-content-muted">
                    Assign at least 2 jobs in the project Factor Table (<code className="font-mono">row_factor × col_factor</code>) to compute the two-way factorial matrix, 2-way ANOVA, and clade PCA biplot.
                    <div className="mt-3 flex flex-wrap items-center justify-center gap-2">
                        {onSuggestFactors && (
                            <Button size="sm" variant="secondary" disabled={suggestingFactors} onClick={onSuggestFactors}>
                                <Sparkles className="h-3.5 w-3.5" />
                                {suggestingFactors ? 'Suggesting…' : 'Auto-Suggest Factor Table'}
                            </Button>
                        )}
                        <Button size="sm" onClick={onOpenConfig}>Configure Factor Table</Button>
                    </div>
                </div>
            )}

            {mutation.isError && (
                <div role="alert" className="rounded-xl border border-error/50 bg-error/10 px-4 py-3 text-xs text-error">
                    {mutation.error instanceof Error ? mutation.error.message : 'Factorial matrix request failed.'}
                </div>
            )}

            {result && (
                <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
                    <section className="min-w-0 space-y-3 rounded-xl border border-border-primary bg-surface-secondary p-4 xl:col-span-7">
                        <div className="flex flex-wrap items-start justify-between gap-2">
                            <div className="min-w-0">
                                <h2 className="text-sm font-bold text-content-primary">
                                    Factor Specificity Matrix &amp; Two-Way Factorial ANOVA
                                </h2>
                                <p className="text-xs text-content-muted">
                                    Centralized Stats Toolkit (<code className="font-mono">descriptive.summary</code> → <code className="font-mono">inference.factorial_anova</code>) · status: {result.stats_toolkit_status}
                                </p>
                            </div>
                            <div className="flex flex-wrap items-center gap-1.5">
                                {parsedThreshold === null ? (
                                    <span className="rounded-full border border-border-primary bg-surface px-2.5 py-0.5 text-xs text-content-muted">
                                        Uncalibrated
                                    </span>
                                ) : (
                                    <span className="rounded-full border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-0.5 font-mono text-xs text-emerald-300">
                                        Threshold: {parsedThreshold.toFixed(3)}{parsedGrayMargin != null ? ` ±${parsedGrayMargin.toFixed(2)}` : ''}
                                    </span>
                                )}
                                {result.anova_subgrid && (
                                    <span className="rounded-full border border-accent/40 bg-accent/10 px-2.5 py-0.5 font-mono text-xs font-semibold text-accent">
                                        ANOVA Sub-grid: {result.anova_subgrid.rows.length}×{result.anova_subgrid.cols.length} ({result.anova_subgrid.n_cells} complete)
                                    </span>
                                )}
                            </div>
                        </div>

                        <div className="overflow-x-auto">
                            <div
                                className="min-w-[520px] space-y-1.5"
                                style={{ display: 'grid' }}
                            >
                                <div
                                    className="grid gap-1.5 text-center text-xs font-semibold text-content-muted"
                                    style={{ gridTemplateColumns: `140px repeat(${result.col_levels.length}, minmax(84px, 1fr))` }}
                                >
                                    <div className="text-left">Row factor</div>
                                    {result.col_levels.map((col) => (
                                        <div key={col} className="truncate" title={col}>{col}</div>
                                    ))}
                                </div>
                                {result.row_levels.map((row) => (
                                    <div
                                        key={row}
                                        className="grid items-center gap-1.5"
                                        style={{ gridTemplateColumns: `140px repeat(${result.col_levels.length}, minmax(84px, 1fr))` }}
                                    >
                                        <div className="truncate pr-1 text-xs font-semibold text-content-primary" title={row}>
                                            {row}
                                        </div>
                                        {result.col_levels.map((col) => {
                                            const cell = cellMap.get(`${row}||${col}`);
                                            if (!cell) {
                                                return (
                                                    <div
                                                        key={`${row}-${col}`}
                                                        className="flex min-h-[3.25rem] items-center justify-center rounded-md border border-border-primary bg-surface text-xs text-content-muted opacity-50"
                                                    >
                                                        —
                                                    </div>
                                                );
                                            }
                                            const displayVal = cell.summary_value ?? cell.median ?? cell.mean;
                                            const isSelected = selectedCell?.job_id === cell.job_id;
                                            const outOfSubgrid = anovaRowSet.size > 0
                                                && anovaColSet.size > 0
                                                && !(anovaRowSet.has(cell.row_factor) && anovaColSet.has(cell.col_factor));
                                            const band = calibrationBandMeta(cell.calibration_band);
                                            const spreadIqr = cell.seed_iqr ?? cell.iqr;
                                            const hasRange = cell.seed_min != null && cell.seed_max != null;
                                            return (
                                                <button
                                                    key={cell.job_id}
                                                    type="button"
                                                    onClick={() => setSelectedCell(cell)}
                                                    style={{ backgroundColor: cellBackgroundStyle(displayVal, lowerIsBetter) }}
                                                    className={`flex min-h-[3.25rem] flex-col items-center justify-center gap-0.5 rounded-md border px-1 py-1 font-mono text-xs font-semibold text-content-primary transition ${
                                                        cell.expected_positive === true
                                                            ? 'border-success'
                                                            : 'border-border-primary'
                                                    } ${isSelected ? 'ring-2 ring-warning' : ''} ${outOfSubgrid ? 'opacity-50' : ''}`}
                                                >
                                                    <span>{displayVal !== null ? displayVal.toFixed(3) : 'NA'}</span>
                                                    {(spreadIqr != null || hasRange) && (
                                                        <span className="text-[10px] font-normal text-content-muted">
                                                            {spreadIqr != null
                                                                ? `IQR ${spreadIqr.toFixed(2)}`
                                                                : `${cell.seed_min!.toFixed(2)}–${cell.seed_max!.toFixed(2)}`}
                                                        </span>
                                                    )}
                                                    {band && (
                                                        <span className={`rounded border px-1 py-0 text-[10px] font-semibold leading-tight ${band.className}`}>
                                                            {band.label}
                                                        </span>
                                                    )}
                                                </button>
                                            );
                                        })}
                                    </div>
                                ))}
                            </div>
                        </div>

                        {result.factorial_anova?.anova_table && result.factorial_anova.anova_table.length > 0 ? (
                            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                                {result.factorial_anova.anova_table.slice(0, 3).map((term) => (
                                    <div key={term.term} className="min-w-0 rounded-lg border border-border-primary bg-surface p-2.5 text-xs">
                                        <div className="truncate text-content-muted">{term.term}</div>
                                        <div className="font-mono text-sm font-bold text-content-primary">
                                            F = {term.f_statistic !== null ? term.f_statistic.toFixed(1) : '—'}
                                        </div>
                                        <div className="font-mono text-content-muted">
                                            p = {formatP(term.p_value)}
                                            {term.partial_eta_squared !== null ? ` · η²p=${term.partial_eta_squared.toFixed(3)}` : ''}
                                        </div>
                                    </div>
                                ))}
                            </div>
                        ) : result.factorial_anova?.reason ? (
                            <p className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
                                Factorial ANOVA skipped: {result.factorial_anova.reason}
                            </p>
                        ) : null}

                        {selectedCell && (
                            <div className="space-y-2 rounded-lg border border-border-primary bg-surface p-3 text-xs">
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                    <div className="flex flex-wrap items-center gap-2">
                                        <span className="font-bold text-content-primary">
                                            {selectedCell.row_factor} × {selectedCell.col_factor}
                                        </span>
                                        {selectedBandMeta ? (
                                            <span className={`rounded-full border px-2 py-0.5 text-[11px] font-semibold ${selectedBandMeta.className}`}>
                                                Band: {selectedBandMeta.label}
                                            </span>
                                        ) : (
                                            <span className="rounded-full border border-border-primary bg-surface-secondary px-2 py-0.5 text-[11px] text-content-muted">
                                                Uncalibrated
                                            </span>
                                        )}
                                    </div>
                                    {anovaRunId && (
                                        <a
                                            href={buildStatsToolkitRunUrl(anovaRunId) ?? '/stats'}
                                            className="inline-flex items-center gap-1 font-semibold text-accent hover:underline"
                                        >
                                            Open ANOVA in Stats <ExternalLink className="h-3.5 w-3.5" />
                                        </a>
                                    )}
                                </div>
                                <div className="font-mono text-content-muted">
                                    median={selectedCell.median?.toFixed(3) ?? '—'} · mean={selectedCell.mean?.toFixed(3) ?? '—'} · std={selectedCell.std?.toFixed(3) ?? '—'} · IQR={(selectedCell.seed_iqr ?? selectedCell.iqr)?.toFixed(3) ?? '—'}
                                    {selectedCell.seed_min != null && selectedCell.seed_max != null
                                        ? ` · range=[${selectedCell.seed_min.toFixed(3)}, ${selectedCell.seed_max.toFixed(3)}]`
                                        : ''}
                                    {' '}· n_seeds={selectedCell.n_seeds} · n_designs={selectedCell.n_designs}
                                </div>
                                {selectedSeedValues.length > 0 && (
                                    <div className="space-y-1 pt-1">
                                        <div className="text-[11px] font-semibold text-content-muted">Individual Seed Values</div>
                                        <div className="flex flex-wrap gap-1.5">
                                            {selectedSeedValues.map((val, idx) => (
                                                <span
                                                    key={idx}
                                                    className="rounded border border-border-primary bg-surface-secondary px-2 py-0.5 font-mono text-[11px] text-content-primary"
                                                >
                                                    S{idx + 1}: {val.toFixed(3)}
                                                </span>
                                            ))}
                                        </div>
                                    </div>
                                )}
                            </div>
                        )}

                        {anovaRunId && (
                            <InlineStatsToolkitEmbed
                                runId={anovaRunId}
                                title="Two-Way Factorial ANOVA (Stats Toolkit)"
                                buttonLabel="Expand Stats Toolkit Factorial Heatmap & Interaction Plot"
                                height={420}
                            />
                        )}
                    </section>

                    <section className="flex min-w-0 flex-col justify-between space-y-3 rounded-xl border border-border-primary bg-surface-secondary p-4 xl:col-span-5">
                        <div className="space-y-2">
                            <div className="flex flex-wrap items-start justify-between gap-2">
                                <div className="min-w-0">
                                    <h2 className="text-sm font-bold text-content-primary">Clade PCA Biplot</h2>
                                    <p className="text-xs text-content-muted">
                                        {result.pca?.explained_variance_ratio && result.pca.explained_variance_ratio.length >= 2
                                            ? `PC1 ${(result.pca.explained_variance_ratio[0]! * 100).toFixed(1)}% · PC2 ${(result.pca.explained_variance_ratio[1]! * 100).toFixed(1)}%`
                                            : 'Stats Toolkit multivariate.pca + distance_clustering'}
                                        {result.clustering?.silhouette_mean != null
                                            ? ` · silhouette ${result.clustering.silhouette_mean.toFixed(2)}`
                                            : ''}
                                    </p>
                                </div>
                                {pcaRunId && (
                                    <a
                                        href={buildStatsToolkitRunUrl(pcaRunId) ?? '/stats'}
                                        className="inline-flex items-center gap-1 text-xs font-semibold text-accent hover:underline"
                                    >
                                        Open PCA <ExternalLink className="h-3.5 w-3.5" />
                                    </a>
                                )}
                            </div>

                            {result.pca?.scores && result.pca.scores.length >= 2 ? (
                                <PcaBiplotSvg
                                    scores={result.pca.scores}
                                    labels={result.pca.row_labels ?? result.row_levels}
                                    loadings={result.pca.loadings ?? []}
                                    featureNames={result.pca.feature_names ?? []}
                                    clusterLabels={result.clustering?.labels ?? []}
                                />
                            ) : (
                                <div className="rounded-lg border border-border-primary bg-surface p-4 text-xs text-content-muted">
                                    {result.pca?.reason || 'PCA requires at least 2 rows and 2 complete columns.'}
                                </div>
                            )}

                            {pcaRunId && (
                                <InlineStatsToolkitEmbed
                                    runId={pcaRunId}
                                    title="PCA Biplot & Loadings (Stats Toolkit)"
                                    buttonLabel="Expand Stats Toolkit PCA Biplot"
                                    height={380}
                                />
                            )}
                        </div>

                        {result.contrasts && result.contrasts.items.length > 0 && (
                            <div className="space-y-2 border-t border-border-primary pt-3">
                                <h3 className="text-xs font-bold text-content-primary">
                                    Pairwise Seed-Level Contrasts (Mann-Whitney U + BH-FDR)
                                </h3>
                                <div className="max-h-52 overflow-y-auto">
                                    <table className="w-full border-collapse text-xs">
                                        <thead>
                                            <tr className="border-b border-border-primary text-content-muted">
                                                <th className="py-1 text-left">Contrast</th>
                                                <th className="py-1 text-right">Δ median</th>
                                                <th className="py-1 text-right">BH q</th>
                                            </tr>
                                        </thead>
                                        <tbody className="divide-y divide-border-primary">
                                            {result.contrasts.items.slice(0, 10).map((c) => {
                                                const diff = c.median_a != null && c.median_b != null ? c.median_a - c.median_b : null;
                                                return (
                                                    <tr key={c.contrast_id}>
                                                        <td className="py-1 pr-2 font-medium text-content-primary">
                                                            {c.row_a} vs {c.row_b} ({c.col_factor})
                                                        </td>
                                                        <td className="py-1 text-right font-mono text-content-primary">
                                                            {diff != null ? `${diff > 0 ? '+' : ''}${diff.toFixed(3)}` : '—'}
                                                        </td>
                                                        <td className="py-1 text-right font-mono font-semibold text-content-primary">
                                                            {formatP(c.fdr_q ?? c.p_value)}
                                                        </td>
                                                    </tr>
                                                );
                                            })}
                                        </tbody>
                                    </table>
                                </div>
                            </div>
                        )}
                    </section>
                </div>
            )}
        </div>
    );
}

function PcaBiplotSvg({
    scores,
    labels,
    loadings,
    featureNames,
    clusterLabels,
}: {
    scores: number[][];
    labels: string[];
    loadings: number[][];
    featureNames: string[];
    clusterLabels: number[];
}) {
    const xs = scores.map((s) => s[0] ?? 0);
    const ys = scores.map((s) => s[1] ?? 0);
    const maxAbsX = Math.max(0.2, ...xs.map(Math.abs)) * 1.25;
    const maxAbsY = Math.max(0.2, ...ys.map(Math.abs)) * 1.25;
    const W = 440;
    const H = 260;
    const pad = 36;
    const sx = (v: number) => pad + ((v + maxAbsX) / (2 * maxAbsX)) * (W - 2 * pad);
    const sy = (v: number) => H - pad - ((v + maxAbsY) / (2 * maxAbsY)) * (H - 2 * pad);
    const cx0 = sx(0);
    const cy0 = sy(0);

    return (
        <div className="rounded-lg border border-border-primary bg-surface p-2">
            <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full">
                <line x1={pad} y1={cy0} x2={W - pad} y2={cy0} stroke="currentColor" strokeOpacity={0.2} strokeDasharray="4 4" />
                <line x1={cx0} y1={pad} x2={cx0} y2={H - pad} stroke="currentColor" strokeOpacity={0.2} strokeDasharray="4 4" />
                {loadings.length >= 2 && featureNames.map((fname, idx) => {
                    const lx = (loadings[0]?.[idx] ?? 0) * maxAbsX * 0.65;
                    const ly = (loadings[1]?.[idx] ?? 0) * maxAbsY * 0.65;
                    return (
                        <g key={fname}>
                            <line x1={cx0} y1={cy0} x2={sx(lx)} y2={sy(ly)} stroke="#83a7ff" strokeWidth={1.6} strokeOpacity={0.85} />
                            <text x={sx(lx)} y={sy(ly) - 4} fontSize={11} fill="#83a7ff" textAnchor={lx < 0 ? 'end' : 'start'}>
                                {fname}
                            </text>
                        </g>
                    );
                })}
                {scores.map((pt, idx) => {
                    const cl = clusterLabels[idx] ?? 1;
                    const color = CLUSTER_COLORS[(Math.max(1, cl) - 1) % CLUSTER_COLORS.length]!;
                    const x = sx(pt[0] ?? 0);
                    const y = sy(pt[1] ?? 0);
                    return (
                        <g key={`${labels[idx] ?? idx}`}>
                            <circle cx={x} cy={y} r={5.5} fill={color} stroke="#0b1020" strokeWidth={1.2}>
                                <title>{`${labels[idx] ?? `Item ${idx + 1}`}: PC1=${(pt[0] ?? 0).toFixed(3)}, PC2=${(pt[1] ?? 0).toFixed(3)}`}</title>
                            </circle>
                            <text x={x + 7} y={y + 3} fontSize={11} fill="currentColor" opacity={0.88}>
                                {labels[idx] ?? `S${idx + 1}`}
                            </text>
                        </g>
                    );
                })}
            </svg>
        </div>
    );
}
