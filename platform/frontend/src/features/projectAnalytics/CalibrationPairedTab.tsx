import { useEffect, useMemo, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { Play, ExternalLink } from 'lucide-react';
import type { Job } from '../../lib/api';
import { Button } from '../../components/ui/Button';
import { InlineStatsToolkitEmbed } from '../../components/InlineStatsToolkitEmbed';
import {
    PROTEIN_STATS_METRICS,
    buildStatsToolkitRunUrl,
    runCalibrationScreening,
    type CalibrationScreeningResponse,
} from '../analytics/proteinAdvancedStatsApi';
import {
    runProjectPairedCompare,
    type OutgroupPolarity,
    type ProjectAnalyticsConfig,
    type ProjectPairedCompareResponse,
} from './projectAnalyticsApi';
import type { CalibratedThresholdSelection } from './ProjectAnalyticsPage';

interface CalibrationPairedTabProps {
    config: ProjectAnalyticsConfig;
    jobs: readonly Job[];
    hydratedCalibrationResult?: CalibrationScreeningResponse | null;
    hydratedPairedResult?: ProjectPairedCompareResponse | null;
    onYoudenThresholdChange?: (selection: CalibratedThresholdSelection | null) => void;
    onActiveStatsRunChange?: (runRef: { runId: string; toolId: string; title: string; entityKind?: 'stats_toolkit_run' | 'analysis_run' } | null) => void;
}

const ROC_COLORS = ['#83a7ff', '#54d8a2', '#b28cff', '#ffb84a', '#ff6b78', '#22d3ee'];

function polarityBadgeMeta(polarity: OutgroupPolarity | null | undefined): { label: string; className: string } {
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

export function CalibrationPairedTab({
    config,
    jobs,
    hydratedCalibrationResult = null,
    hydratedPairedResult = null,
    onYoudenThresholdChange,
    onActiveStatsRunChange,
}: CalibrationPairedTabProps) {
    const [excludedSubgroup, setExcludedSubgroup] = useState<string>('');
    const [aggUnit, setAggUnit] = useState<'job_median' | 'seed_mean' | 'design_sample'>('job_median');
    const [rocResult, setRocResult] = useState<CalibrationScreeningResponse | null>(hydratedCalibrationResult);

    const [pairedMetric, setPairedMetric] = useState<string>('ipsae');
    const [pairAIds, setPairAIds] = useState<string[]>([]);
    const [pairBIds, setPairBIds] = useState<string[]>([]);
    const [outgroupJobId, setOutgroupJobId] = useState<string>('');
    const [outgroupRefValue, setOutgroupRefValue] = useState<string>('');
    const [outgroupTolerance, setOutgroupTolerance] = useState<string>('0.05');
    const [pairedResult, setPairedResult] = useState<ProjectPairedCompareResponse | null>(hydratedPairedResult);

    useEffect(() => {
        if (hydratedCalibrationResult) setRocResult(hydratedCalibrationResult);
    }, [hydratedCalibrationResult]);

    useEffect(() => {
        if (hydratedPairedResult) setPairedResult(hydratedPairedResult);
    }, [hydratedPairedResult]);

    const subgroups = useMemo(() => {
        const set = new Set<string>();
        for (const r of config.factor_rows) {
            if (r.subgroup) set.add(r.subgroup);
            if (r.row_factor) set.add(r.row_factor);
        }
        return [...set].sort();
    }, [config.factor_rows]);

    const { positiveJobIds, negativeJobIds } = useMemo(() => {
        const pos: string[] = [];
        const neg: string[] = [];
        for (const row of config.factor_rows) {
            if (excludedSubgroup && (row.subgroup === excludedSubgroup || row.row_factor === excludedSubgroup)) {
                continue;
            }
            if (row.expected_positive === true) pos.push(row.job_id);
            else if (row.expected_positive === false) neg.push(row.job_id);
        }
        return { positiveJobIds: pos, negativeJobIds: neg };
    }, [config.factor_rows, excludedSubgroup]);

    const rocMutation = useMutation({
        mutationFn: async () => runCalibrationScreening({
            positive_job_ids: positiveJobIds,
            negative_job_ids: negativeJobIds,
            metrics: ['ipsae_target_to_binder', 'pair_iptm_AB', 'conf_score', 'iptm', 'complex_ipde', 'ipsae'],
            exclude_groups: excludedSubgroup ? [excludedSubgroup] : [],
            aggregation_unit: aggUnit,
        }),
        onSuccess: (data) => {
            setRocResult(data);
            const bestRow = data.classification_leaderboard.find(
                (row) => typeof row.optimal_threshold === 'number' && Number.isFinite(row.optimal_threshold),
            );
            if (bestRow && bestRow.optimal_threshold != null) {
                onYoudenThresholdChange?.({
                    metric: bestRow.metric,
                    threshold: bestRow.optimal_threshold,
                    youdenJ: bestRow.youden_j ?? null,
                });
            }
            if (onActiveStatsRunChange) {
                if (data.analysis_run_id) {
                    onActiveStatsRunChange({
                        runId: data.analysis_run_id,
                        toolId: 'protein_calibration_screening_v1',
                        title: `Calibration ROC (${excludedSubgroup ? `Ex-${excludedSubgroup}` : 'All'})`,
                        entityKind: 'analysis_run',
                    });
                } else {
                    const runId = data.roc_overlay_stats_run?.run_id ?? data.classification_leaderboard[0]?.stats_run?.run_id;
                    if (runId) {
                        onActiveStatsRunChange({
                            runId,
                            toolId: 'ranking.classification_metrics',
                            title: `Calibration ROC (${excludedSubgroup ? `Ex-${excludedSubgroup}` : 'All'})`,
                            entityKind: 'stats_toolkit_run',
                        });
                    }
                }
            }
        },
    });

    const parsedOutgroupRef = useMemo(() => {
        const trimmed = outgroupRefValue.trim();
        if (!trimmed) return null;
        const n = Number(trimmed);
        return Number.isFinite(n) ? n : null;
    }, [outgroupRefValue]);

    const parsedOutgroupTol = useMemo(() => {
        const trimmed = outgroupTolerance.trim();
        if (!trimmed) return undefined;
        const n = Number(trimmed);
        return Number.isFinite(n) && n >= 0 ? n : undefined;
    }, [outgroupTolerance]);

    const hasOutgroupConfigured = Boolean(outgroupJobId) || parsedOutgroupRef !== null;

    const pairedMutation = useMutation({
        mutationFn: async () => {
            const count = pairAIds.length;
            const pairs = Array.from({ length: count }, (_, idx) => ({
                pair_id: `pair_${idx + 1}`,
                job_id_a: pairAIds[idx]!,
                job_id_b: pairBIds[idx]!,
                ...(outgroupJobId ? { outgroup_job_id: outgroupJobId } : {}),
            }));
            return runProjectPairedCompare({
                label_a: 'Paralog / Variant A',
                label_b: 'Paralog / Variant B',
                metric: pairedMetric,
                pairs,
                ...(parsedOutgroupRef !== null ? { outgroup_reference_value: parsedOutgroupRef } : {}),
                ...(parsedOutgroupTol !== undefined ? { outgroup_tolerance: parsedOutgroupTol } : {}),
            });
        },
        onSuccess: (data) => {
            setPairedResult(data);
            if (onActiveStatsRunChange) {
                if (data.analysis_run_id) {
                    onActiveStatsRunChange({
                        runId: data.analysis_run_id,
                        toolId: 'protein_paired_compare_v1',
                        title: `Paired Condition Δ (${data.metric})`,
                        entityKind: 'analysis_run',
                    });
                } else {
                    const runId = data.wilcoxon?.stats_run?.run_id;
                    if (runId) {
                        onActiveStatsRunChange({
                            runId,
                            toolId: 'inference.wilcoxon_signed_rank',
                            title: `Paired Condition Δ (${data.metric})`,
                            entityKind: 'stats_toolkit_run',
                        });
                    }
                }
            }
        },
    });

    const rocRunId = rocResult?.roc_overlay_stats_run?.run_id
        ?? rocResult?.classification_leaderboard[0]?.stats_run?.run_id
        ?? null;
    const wilcoxonRunId = pairedResult?.wilcoxon?.stats_run?.run_id ?? null;
    const isLowerBetterPaired = PROTEIN_STATS_METRICS.some((m) => m.value === pairedMetric && m.lowerIsBetter);

    return (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
            {/* Left: Multi-Metric ROC Overlay & Leaderboard */}
            <section className="min-w-0 space-y-3 rounded-xl border border-border-primary bg-surface-secondary p-4 xl:col-span-6">
                <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0">
                        <h2 className="text-sm font-bold text-content-primary">Calibration ROC Overlay &amp; Leaderboard</h2>
                        <p className="text-xs text-content-muted">
                            Centralized <code className="font-mono">ranking.classification_metrics</code> · {positiveJobIds.length} pos / {negativeJobIds.length} neg labeled jobs
                        </p>
                    </div>
                    <Button
                        size="sm"
                        disabled={rocMutation.isPending || positiveJobIds.length === 0 || negativeJobIds.length === 0}
                        onClick={() => rocMutation.mutate()}
                    >
                        <Play className="h-3.5 w-3.5" />
                        {rocMutation.isPending ? 'Evaluating…' : 'Run Calibration ROC'}
                    </Button>
                </div>

                <div className="flex flex-wrap items-center gap-2 text-xs">
                    <label className="flex items-center gap-1.5">
                        <span className="text-content-muted">Subgroup exclusion</span>
                        <select
                            aria-label="Exclude subgroup"
                            value={excludedSubgroup}
                            onChange={(e) => setExcludedSubgroup(e.target.value)}
                            className="rounded-lg border border-border-primary bg-surface-tertiary px-2 py-1 text-xs text-content-primary"
                        >
                            <option value="">All labeled jobs</option>
                            {subgroups.map((sg) => (
                                <option key={sg} value={sg}>Exclude {sg}</option>
                            ))}
                        </select>
                    </label>
                    <label className="flex items-center gap-1.5">
                        <span className="text-content-muted">Unit</span>
                        <select
                            aria-label="ROC aggregation unit"
                            value={aggUnit}
                            onChange={(e) => setAggUnit(e.target.value as 'job_median' | 'seed_mean' | 'design_sample')}
                            className="rounded-lg border border-border-primary bg-surface-tertiary px-2 py-1 text-xs text-content-primary"
                        >
                            <option value="job_median">Per-job medians</option>
                            <option value="seed_mean">Seed means</option>
                            <option value="design_sample">All design samples</option>
                        </select>
                    </label>
                </div>

                {rocMutation.isError && (
                    <div role="alert" className="rounded-lg border border-error/50 bg-error/10 px-3 py-2 text-xs text-error">
                        {rocMutation.error instanceof Error ? rocMutation.error.message : 'Calibration screening failed.'}
                    </div>
                )}

                {rocResult && (
                    <>
                        <RocOverlaySvg rows={rocResult.classification_leaderboard} />
                        <div className="overflow-x-auto">
                            <table className="w-full border-collapse text-xs">
                                <thead>
                                    <tr className="border-b border-border-primary text-content-muted">
                                        <th className="py-1.5 text-left">Metric</th>
                                        <th className="py-1.5 text-right">ROC-AUC (95% CI)</th>
                                        <th className="py-1.5 text-right">PR-AUC</th>
                                        <th className="py-1.5 text-right">Youden J</th>
                                        <th className="py-1.5 text-right">Threshold</th>
                                    </tr>
                                </thead>
                                <tbody className="divide-y divide-border-primary">
                                    {rocResult.classification_leaderboard.map((row, idx) => (
                                        <tr key={row.metric}>
                                            <td className="py-1.5 font-semibold text-content-primary">
                                                <span
                                                    className="mr-1.5 inline-block h-2.5 w-2.5 rounded-full"
                                                    style={{ backgroundColor: ROC_COLORS[idx % ROC_COLORS.length] }}
                                                />
                                                {row.metric}{row.inverted_for_roc ? ' (↓)' : ''}
                                            </td>
                                            <td className="py-1.5 text-right font-mono font-bold text-content-primary">
                                                {row.roc_auc != null ? row.roc_auc.toFixed(3) : '—'}
                                                {row.roc_auc_ci_low != null && row.roc_auc_ci_high != null && (
                                                    <span className="ml-1 font-normal text-content-muted">
                                                        [{row.roc_auc_ci_low.toFixed(2)}, {row.roc_auc_ci_high.toFixed(2)}]
                                                    </span>
                                                )}
                                            </td>
                                            <td className="py-1.5 text-right font-mono text-content-primary">
                                                {row.pr_auc != null ? row.pr_auc.toFixed(3) : '—'}
                                            </td>
                                            <td className="py-1.5 text-right font-mono text-content-primary">
                                                {row.youden_j != null ? row.youden_j.toFixed(3) : '—'}
                                            </td>
                                            <td className="py-1.5 text-right font-mono text-content-primary">
                                                {row.optimal_threshold != null ? (
                                                    <button
                                                        type="button"
                                                        onClick={() => onYoudenThresholdChange?.({
                                                            metric: row.metric,
                                                            threshold: row.optimal_threshold!,
                                                            youdenJ: row.youden_j ?? null,
                                                        })}
                                                        className="rounded border border-accent/40 bg-accent/10 px-1.5 py-0.5 text-[11px] font-semibold text-accent hover:bg-accent/20"
                                                        title="Send threshold to Factorial Matrix"
                                                    >
                                                        {row.optimal_threshold.toFixed(3)}
                                                    </button>
                                                ) : '—'}
                                            </td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                        {rocRunId && (
                            <div className="space-y-2">
                                <a
                                    href={buildStatsToolkitRunUrl(rocRunId) ?? '/stats'}
                                    className="inline-flex items-center gap-1 text-xs font-semibold text-accent hover:underline"
                                >
                                    Open Multi-ROC in Stats Toolkit <ExternalLink className="h-3.5 w-3.5" />
                                </a>
                                <InlineStatsToolkitEmbed
                                    runId={rocRunId}
                                    title="Calibration ROC / PR Curves (Stats Toolkit)"
                                    buttonLabel="Expand Stats Toolkit ROC/PR Overlay"
                                    height={400}
                                />
                            </div>
                        )}
                    </>
                )}
            </section>

            {/* Right: Paired Condition Delta (Wilcoxon + Outgroup Polarity) */}
            <section className="min-w-0 space-y-3 rounded-xl border border-border-primary bg-surface-secondary p-4 xl:col-span-6">
                <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                            <h2 className="text-sm font-bold text-content-primary">Paired Condition Δ &amp; Outgroup Polarity</h2>
                            {!hasOutgroupConfigured && (
                                <span className="rounded-full border border-border-primary bg-surface px-2 py-0.5 text-[11px] text-content-muted">
                                    No outgroup
                                </span>
                            )}
                        </div>
                        <p className="text-xs text-content-muted">
                            Centralized <code className="font-mono">inference.wilcoxon_signed_rank</code> · Δ = Paralog / Variant B − Paralog / Variant A
                        </p>
                    </div>
                    <Button
                        size="sm"
                        disabled={pairedMutation.isPending || pairAIds.length < 2 || pairAIds.length !== pairBIds.length}
                        onClick={() => pairedMutation.mutate()}
                    >
                        <Play className="h-3.5 w-3.5" />
                        {pairedMutation.isPending ? 'Comparing…' : 'Run Paired Δ'}
                    </Button>
                </div>

                {(pairAIds.length>0 || pairBIds.length>0) && <div className="text-xs">
                    <strong>Manual pairs in selection list order. Review before running.</strong>
                    {pairAIds.length!==pairBIds.length && <p>Unequal groups. Choose a counterpart for each row.</p>}
                    {Array.from({length:Math.max(pairAIds.length,pairBIds.length)},(_,i)=><p key={i}>{jobs.find(j=>j.id===pairAIds[i])?.name??'Missing A'} ↔ {jobs.find(j=>j.id===pairBIds[i])?.name??'Missing B'}</p>)}
                </div>}
                <div className="grid grid-cols-1 gap-2 text-xs sm:grid-cols-3">
                    <label className="min-w-0 space-y-1">
                        <span className="text-content-muted">Metric</span>
                        <select
                            aria-label="Paired delta metric"
                            value={pairedMetric}
                            onChange={(e) => setPairedMetric(e.target.value)}
                            className="w-full rounded-lg border border-border-primary bg-surface-tertiary px-2 py-1.5 text-xs text-content-primary"
                        >
                            {PROTEIN_STATS_METRICS.map((m) => (
                                <option key={m.value} value={m.value}>{m.label}</option>
                            ))}
                        </select>
                    </label>
                    <label className="min-w-0 space-y-1">
                        <span className="text-content-muted">Paralog / Variant A ({pairAIds.length})</span>
                        <select
                            multiple
                            aria-label="Paralog / Variant A jobs"
                            value={pairAIds}
                            onChange={(e) => setPairAIds(Array.from(e.target.selectedOptions, (o) => o.value))}
                            className="h-20 w-full rounded-lg border border-border-primary bg-surface-tertiary p-1 text-xs text-content-primary"
                        >
                            {jobs.map((j) => (
                                <option key={j.id} value={j.id}>{j.name}</option>
                            ))}
                        </select>
                    </label>
                    <label className="min-w-0 space-y-1">
                        <span className="text-content-muted">Paralog / Variant B ({pairBIds.length})</span>
                        <select
                            multiple
                            aria-label="Paralog / Variant B jobs"
                            value={pairBIds}
                            onChange={(e) => setPairBIds(Array.from(e.target.selectedOptions, (o) => o.value))}
                            className="h-20 w-full rounded-lg border border-border-primary bg-surface-tertiary p-1 text-xs text-content-primary"
                        >
                            {jobs.map((j) => (
                                <option key={j.id} value={j.id}>{j.name}</option>
                            ))}
                        </select>
                    </label>
                </div>

                <div className="grid grid-cols-1 gap-2 rounded-lg border border-border-primary bg-surface p-2.5 text-xs sm:grid-cols-3">
                    <label className="min-w-0 space-y-1">
                        <span className="text-content-muted">Outgroup (optional)</span>
                        <select
                            aria-label="Outgroup job"
                            value={outgroupJobId}
                            onChange={(e) => setOutgroupJobId(e.target.value)}
                            className="w-full rounded-lg border border-border-primary bg-surface-tertiary px-2 py-1 text-xs text-content-primary"
                        >
                            <option value="">No outgroup job</option>
                            {jobs.map((j) => (
                                <option key={j.id} value={j.id}>{j.name}</option>
                            ))}
                        </select>
                    </label>
                    <label className="min-w-0 space-y-1">
                        <span className="text-content-muted">Outgroup ref value</span>
                        <input
                            type="number"
                            step="0.01"
                            aria-label="Outgroup reference value"
                            placeholder="Optional scalar"
                            value={outgroupRefValue}
                            onChange={(e) => setOutgroupRefValue(e.target.value)}
                            className="w-full rounded-lg border border-border-primary bg-surface-tertiary px-2 py-1 font-mono text-xs text-content-primary"
                        />
                    </label>
                    <label className="min-w-0 space-y-1">
                        <span className="text-content-muted">Outgroup tolerance</span>
                        <input
                            type="number"
                            step="0.01"
                            min="0"
                            aria-label="Outgroup tolerance"
                            value={outgroupTolerance}
                            onChange={(e) => setOutgroupTolerance(e.target.value)}
                            className="w-full rounded-lg border border-border-primary bg-surface-tertiary px-2 py-1 font-mono text-xs text-content-primary"
                        />
                    </label>
                </div>

                {pairedMutation.isError && (
                    <div role="alert" className="rounded-lg border border-error/50 bg-error/10 px-3 py-2 text-xs text-error">
                        {pairedMutation.error instanceof Error ? pairedMutation.error.message : 'Paired compare failed.'}
                    </div>
                )}

                {pairedResult && (
                    <>
                        <div className="grid grid-cols-3 gap-2 text-xs">
                            <div className="rounded-lg border border-border-primary bg-surface p-2.5">
                                <div className="text-content-muted">Pairs</div>
                                <div className="font-mono text-sm font-bold text-content-primary">{pairedResult.n_pairs}</div>
                            </div>
                            <div className="rounded-lg border border-border-primary bg-surface p-2.5">
                                <div className="text-content-muted">Wilcoxon p</div>
                                <div className="font-mono text-sm font-bold text-accent">
                                    {pairedResult.wilcoxon?.p_value != null ? pairedResult.wilcoxon.p_value.toPrecision(3) : '—'}
                                </div>
                            </div>
                            <div className="rounded-lg border border-border-primary bg-surface p-2.5">
                                <div className="text-content-muted">Mean Δ (95% CI)</div>
                                <div className="font-mono text-sm font-bold text-success">
                                    {pairedResult.delta_bootstrap_ci?.estimate != null
                                        ? `${pairedResult.delta_bootstrap_ci.estimate > 0 ? '+' : ''}${pairedResult.delta_bootstrap_ci.estimate.toFixed(4)}`
                                        : '—'}
                                </div>
                            </div>
                        </div>

                        <PairedDeltaSvg pairs={pairedResult.pairs} lowerIsBetter={isLowerBetterPaired} />

                        <div className="overflow-x-auto">
                            <table className="w-full border-collapse text-xs">
                                <thead>
                                    <tr className="border-b border-border-primary text-content-muted">
                                        <th className="py-1.5 text-left">Pair</th>
                                        <th className="py-1.5 text-right">A</th>
                                        <th className="py-1.5 text-right">B</th>
                                        <th className="py-1.5 text-right">Δ</th>
                                        <th className="py-1.5 text-right">Outgroup</th>
                                        <th className="py-1.5 text-right">Polarity</th>
                                    </tr>
                                </thead>
                                <tbody className="divide-y divide-border-primary">
                                    {pairedResult.pairs.map((pair) => {
                                        const badge = polarityBadgeMeta(pair.polarity);
                                        return (
                                            <tr key={pair.pair_id}>
                                                <td className="py-1.5 font-medium text-content-primary">{pair.pair_id}</td>
                                                <td className="py-1.5 text-right font-mono text-content-primary">{pair.value_a.toFixed(3)}</td>
                                                <td className="py-1.5 text-right font-mono text-content-primary">{pair.value_b.toFixed(3)}</td>
                                                <td className="py-1.5 text-right font-mono font-semibold text-content-primary">
                                                    {pair.delta > 0 ? '+' : ''}{pair.delta.toFixed(3)}
                                                </td>
                                                <td className="py-1.5 text-right font-mono text-content-muted">
                                                    {pair.outgroup_value != null ? pair.outgroup_value.toFixed(3) : '—'}
                                                </td>
                                                <td className="py-1.5 text-right">
                                                    <span
                                                        className={`inline-block rounded-full border px-2 py-0.5 text-[11px] font-semibold ${badge.className}`}
                                                        title={
                                                            pair.delta_a_vs_outgroup != null && pair.delta_b_vs_outgroup != null
                                                                ? `ΔA=${pair.delta_a_vs_outgroup.toFixed(3)}, ΔB=${pair.delta_b_vs_outgroup.toFixed(3)}`
                                                                : undefined
                                                        }
                                                    >
                                                        {badge.label}
                                                    </span>
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </div>

                        {wilcoxonRunId && (
                            <InlineStatsToolkitEmbed
                                runId={wilcoxonRunId}
                                title="Wilcoxon Paired-Lines & Delta Bars (Stats Toolkit)"
                                buttonLabel="Expand Stats Toolkit Paired-Lines & Delta Plot"
                                height={400}
                            />
                        )}
                    </>
                )}
            </section>
        </div>
    );
}

function RocOverlaySvg({ rows }: { rows: CalibrationScreeningResponse['classification_leaderboard'] }) {
    const W = 440;
    const H = 240;
    const pad = 34;
    const sx = (x: number) => pad + x * (W - 2 * pad);
    const sy = (y: number) => H - pad - y * (H - 2 * pad);
    return (
        <div className="rounded-lg border border-border-primary bg-surface p-2">
            <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full">
                <rect x={pad} y={pad} width={W - 2 * pad} height={H - 2 * pad} fill="none" stroke="currentColor" strokeOpacity={0.2} rx={4} />
                <line x1={sx(0)} y1={sy(0)} x2={sx(1)} y2={sy(1)} stroke="currentColor" strokeOpacity={0.25} strokeDasharray="4 4" />
                {rows.map((row, idx) => {
                    const rawCurve = row.roc_curve
                        ?? (Array.isArray(row.raw_result?.roc_curve) ? row.raw_result.roc_curve as Array<{ fpr: number; tpr: number }> : []);
                    if (rawCurve.length < 2) return null;
                    const d = rawCurve
                        .map((pt, i) => `${i === 0 ? 'M' : 'L'}${sx(pt.fpr).toFixed(1)},${sy(pt.tpr).toFixed(1)}`)
                        .join(' ');
                    return (
                        <path
                            key={row.metric}
                            d={d}
                            fill="none"
                            stroke={ROC_COLORS[idx % ROC_COLORS.length]}
                            strokeWidth={2.2}
                            strokeLinejoin="round"
                        />
                    );
                })}
            </svg>
        </div>
    );
}

function PairedDeltaSvg({
    pairs,
    lowerIsBetter,
}: {
    pairs: ProjectPairedCompareResponse['pairs'];
    lowerIsBetter: boolean;
}) {
    const sorted = [...pairs].sort((a, b) => (lowerIsBetter ? a.delta - b.delta : b.delta - a.delta));
    const maxAbs = Math.max(0.01, ...sorted.map((p) => Math.abs(p.delta)));
    const W = 460;
    const rowH = 20;
    const H = Math.max(120, sorted.length * rowH + 30);
    const left = 130;
    const right = 24;
    const zeroX = left + (W - left - right) / 2;
    const halfSpan = (W - left - right) / 2;
    return (
        <div className="rounded-lg border border-border-primary bg-surface p-2">
            <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full">
                <line x1={zeroX} y1={8} x2={zeroX} y2={H - 16} stroke="currentColor" strokeOpacity={0.35} />
                {sorted.map((p, idx) => {
                    const y = 12 + idx * rowH;
                    const barW = (Math.abs(p.delta) / maxAbs) * halfSpan;
                    const x = p.delta >= 0 ? zeroX : zeroX - barW;
                    const improved = lowerIsBetter ? p.delta < 0 : p.delta > 0;
                    return (
                        <g key={p.pair_id}>
                            <text x={left - 6} y={y + 12} textAnchor="end" fontSize={11} fill="currentColor" opacity={0.8}>
                                {p.pair_id.slice(0, 18)}
                            </text>
                            <rect
                                x={x}
                                y={y + 2}
                                width={Math.max(2, barW)}
                                height={12}
                                rx={3}
                                fill={improved ? '#54d8a2' : '#ff6b78'}
                                fillOpacity={0.85}
                            >
                                <title>{`${p.pair_id}: Δ=${p.delta > 0 ? '+' : ''}${p.delta.toFixed(4)}`}</title>
                            </rect>
                        </g>
                    );
                })}
            </svg>
        </div>
    );
}
