import {MeasurementImport} from './MeasurementImport';
import type {CohortGroupCompareRequest} from './projectAnalyticsTypes';
import { useEffect, useMemo, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { ChevronDown, ChevronRight, Download, ExternalLink, Play, Plus, Trash2 } from 'lucide-react';
import type { ProjectHubItem } from '../../lib/projectManager';
import { Button } from '../../components/ui/Button';
import { buildStatsToolkitRunUrl } from '../analytics/proteinAdvancedStatsApi';
import {
    downloadTsv,
    runCohortGroupCompare,
    type CohortGroupCompareResponse,
    type CohortGroupRule,
} from './projectAnalyticsApi';

interface CohortGroupStatsTabProps {
    projectId: string;
    hubItems: readonly ProjectHubItem[];
    selectedJobIds: readonly string[];
    savedAnalyticsRuns: readonly ProjectHubItem[];
    hydratedResult?: CohortGroupCompareResponse | null;
    onAnalysisRunReady?: (runRef: { runId: string; toolId: string; title: string; entityKind: 'analysis_run' }) => void;
}

const GROUP_COLORS = ['#38bdf8', '#f87171', '#34d399', '#fbbf24', '#a78bfa', '#fb923c', '#22d3ee', '#e879f9'];

const CONFIDENCE_METRICS: Array<{ key: string; label: string }> = [
    { key: 'ipsae', label: 'ipSAE' },
    { key: 'ipsae_t2b', label: 'ipSAE (t2b)' },
    { key: 'iptm', label: 'ipTM' },
    { key: 'pair_iptm_AB', label: 'Chain-Pair ipTM (A-B)' },
    { key: 'ptm', label: 'pTM' },
    { key: 'plddt', label: 'pLDDT' },
    { key: 'pae', label: 'PAE' },
    { key: 'conf_score', label: 'Conf Score' },
];

const SURFACE_METRICS: Array<{ key: string; label: string }> = [
    { key: 'exposed_net_charge', label: 'Exposed Net Charge (e)' },
    { key: 'mean_esp_kTe', label: 'Mean Surface ESP (kT/e)' },
    { key: 'dipole_magnitude_debye', label: 'Dipole Moment (D)' },
    { key: 'salt_bridge_count', label: 'Salt Bridges' },
    { key: 'interface_esp_cosine_sim', label: 'Interface ESP Cosine' },
];

const CROSS_METRICS: Array<{ key: string; label: string }> = [
    { key: 'whole_rmsd_A', label: 'Whole RMSD vs Ref (Å)' },
    { key: 'rigid_core_rmsd_A', label: 'Rigid-Core RMSD (Å)' },
    { key: 'hinge_angle_deg', label: 'Hinge Angle (°)' },
    { key: 'hinge_com_shift_A', label: 'Hinge COM Shift (Å)' },
    { key: 'mean_rmsf_angstrom', label: 'Mean RMSF (Å)' },
];

function fmtNum(v: number | null | undefined, digits = 3): string {
    if (v == null || !Number.isFinite(v)) return '—';
    return v.toFixed(digits);
}

function fmtP(v: number | null | undefined): string {
    if (v == null || !Number.isFinite(v)) return '—';
    if (v === 0) return '< 1e-300';
    if (v < 0.001) return v.toExponential(2);
    return v.toFixed(4);
}

export function CohortGroupStatsTab({
    projectId,
    hubItems,
    selectedJobIds,
    savedAnalyticsRuns,
    hydratedResult,
    onAnalysisRunReady,
}: CohortGroupStatsTabProps) {
    const [groupingMode, setGroupingMode] = useState<'pattern_rules' | 'batch' | 'mode' | 'model'>('pattern_rules');
    const [rules, setRules] = useState<CohortGroupRule[]>([
        { name: 'Group A', pattern: '', is_regex: false },
        { name: 'Group B', pattern: '', is_regex: false },
    ]);
    const [targetGranularity, setTargetGranularity] = useState<'job' | 'target'>('job');
    const [pairingMode, setPairingMode] = useState<'none' | 'strip_group_token' | 'regex_capture'>('none');
    const [pairingRegex, setPairingRegex] = useState('');
    const [selectedMetrics, setSelectedMetrics] = useState<string[]>(['ipsae', 'iptm', 'ptm', 'plddt']);
    const [surfaceParts,setSurfaceParts]=useState<string[]>([]);
    const surfaceRunId=surfaceParts[0]??'';
    const [crossParts,setCrossParts]=useState<string[]>([]);
    const crossRunId=crossParts[0]??'';
    const [correlateX, setCorrelateX] = useState<string>('');
    const [correlateY, setCorrelateY] = useState<string>('');
    const [runPca, setRunPca] = useState<boolean>(true);
    const [forceRefresh, setForceRefresh] = useState<boolean>(false);
    const [result, setResult] = useState<CohortGroupCompareResponse | null>(null);
    const [activePlotMetric, setActivePlotMetric] = useState<string>('');
    const [unitsOpen, setUnitsOpen] = useState<boolean>(false);

    useEffect(() => {
        if (hydratedResult) {
            setResult(hydratedResult);
            if (hydratedResult.metric_summaries.length > 0) {
                setActivePlotMetric(hydratedResult.metric_summaries[0].metric);
            }
        }
    }, [hydratedResult]);

    const savedSurfaceRuns = useMemo(
        () => savedAnalyticsRuns.filter((r) => r.tool_id === 'structural_surface_v1'),
        [savedAnalyticsRuns],
    );
    const savedCrossRuns = useMemo(
        () => savedAnalyticsRuns.filter((r) => r.tool_id === 'structural_cross_analysis_v1'),
        [savedAnalyticsRuns],
    );

    const selectedItems = useMemo(() => {
        const set = new Set(selectedJobIds);
        return hubItems.filter((item) => set.has(item.id));
    }, [hubItems, selectedJobIds]);

    // Live client-side match preview (job-level) before hitting backend
    const previewCounts = useMemo(() => {
        const counts = new Map<string, number>();
        let unmatched = 0;
        const compiled = rules
            .filter((r) => r.name.trim() && r.pattern.trim())
            .map((r) => {
                let rx: RegExp | null = null;
                if (r.is_regex) {
                    try {
                        rx = new RegExp(r.pattern.trim(), 'i');
                    } catch {
                        rx = null;
                    }
                }
                return { name: r.name.trim(), pat: r.pattern.trim().toLowerCase(), is_regex: Boolean(r.is_regex), rx };
            });

        for (const item of selectedItems) {
            let grp: string | null = null;
            if (groupingMode === 'batch') {
                grp = item.batch_name || item.batch_id || '(No Batch)';
            } else if (groupingMode === 'mode') {
                grp = item.mode || '(Unknown)';
            } else if (groupingMode === 'model') {
                grp = item.model_id || '(Unknown)';
            } else {
                const titleLow = item.title.toLowerCase();
                for (const c of compiled) {
                    if (c.is_regex) {
                        if (c.rx && c.rx.test(item.title)) {
                            grp = c.name;
                            break;
                        }
                    } else if (titleLow.includes(c.pat)) {
                        grp = c.name;
                        break;
                    }
                }
            }
            if (grp) {
                counts.set(grp, (counts.get(grp) ?? 0) + 1);
            } else {
                unmatched += 1;
            }
        }
        return { counts: [...counts.entries()], unmatched };
    }, [selectedItems, groupingMode, rules]);

    const availableMetricChoices = useMemo(() => {
        const list = [...CONFIDENCE_METRICS];
        if (surfaceRunId) list.push(...SURFACE_METRICS);
        if (crossRunId) list.push(...CROSS_METRICS);
        return list;
    }, [surfaceRunId, crossRunId]);

    const toggleMetric = (mKey: string) => {
        setSelectedMetrics((prev) =>
            prev.includes(mKey) ? prev.filter((k) => k !== mKey) : [...prev, mKey],
        );
    };

    const mutation = useMutation({
        mutationFn: (table?: CohortGroupCompareRequest) => {
            if(table) return runCohortGroupCompare({...table,project_id:projectId,force_refresh:forceRefresh});
            const activeRules = rules
                .filter((r) => r.name.trim() && r.pattern.trim())
                .map((r) => ({ name: r.name.trim(), pattern: r.pattern.trim(), is_regex: Boolean(r.is_regex) }));
            const metricsToRun = [...new Set([
                ...selectedMetrics,
                ...(surfaceRunId ? ['exposed_net_charge', 'mean_esp_kTe'] : []),
                ...(crossRunId ? ['whole_rmsd_A', 'hinge_angle_deg'] : []),
            ])];
            return runCohortGroupCompare({
                project_id: projectId,
                job_ids: [...selectedJobIds],
                grouping_mode: groupingMode,
                group_rules: groupingMode === 'pattern_rules' ? activeRules : [],
                target_granularity: targetGranularity,
                pairing_mode: pairingMode,
                pairing_regex: pairingMode === 'regex_capture' ? pairingRegex.trim() : null,
                metrics: metricsToRun.length > 0 ? metricsToRun : ['ipsae', 'iptm'],
                surface_run_id: surfaceRunId || null,
                surface_run_ids: surfaceParts,
                cross_run_id: crossRunId || null,
                cross_run_ids: crossParts,
                correlate_x: correlateX || null,
                correlate_y: correlateY || null,
                run_pca: runPca,
                force_refresh: forceRefresh,
            });
        },
        onSuccess: (data) => {
            setResult(data);
            if (data.metric_summaries.length > 0) {
                setActivePlotMetric(data.metric_summaries[0].metric);
            }
            if (data.analysis_run_id && onAnalysisRunReady) {
                const groupTag = data.groups.slice(0, 4).join(' vs ');
                onAnalysisRunReady({
                    runId: data.analysis_run_id,
                    toolId: 'protein_cohort_group_compare_v1',
                    title: `Cohort Group Stats: ${groupTag} (${data.n_units_grouped} units)`,
                    entityKind: 'analysis_run',
                });
            }
        },
    });

    const canRun = selectedJobIds.length >= 2 && (
        groupingMode !== 'pattern_rules'
        || rules.filter((r) => r.name.trim() && r.pattern.trim()).length >= 2
    );

    const activeSummary = useMemo(
        () => result?.metric_summaries.find((m) => m.metric === activePlotMetric) ?? result?.metric_summaries[0] ?? null,
        [result, activePlotMetric],
    );

    const groupColorMap = useMemo(() => {
        const map = new Map<string, string>();
        (result?.groups ?? []).forEach((g, idx) => map.set(g, GROUP_COLORS[idx % GROUP_COLORS.length]));
        return map;
    }, [result]);

    const handleExportUnitsTsv = () => {
        if (!result) return;
        const metricKeys = result.metric_summaries.map((m) => m.metric);
        const headers = ['unit_id', 'job_id', 'label', 'group', 'pair_key', 'batch_name', 'n_models', ...metricKeys];
        const rows = result.units.map((u) => [
            u.unit_id,
            u.job_id,
            u.label,
            u.group,
            u.pair_key ?? '',
            u.batch_name ?? '',
            u.n_models,
            ...metricKeys.map((k) => u.metrics[k] ?? ''),
        ]);
        downloadTsv(`cohort_group_units_${projectId.slice(0, 8)}.tsv`, headers, rows);
    };

    const handleExportPairsTsv = () => {
        if (!result || result.paired_rows.length === 0) return;
        const metricKeys = result.metric_summaries.map((m) => m.metric);
        const headers = [
            'pair_key',
            'label_a',
            'label_b',
            ...metricKeys.flatMap((k) => [`${k}_a`, `${k}_b`, `${k}_delta`]),
        ];
        const rows = result.paired_rows.map((pr) => [
            pr.pair_key,
            pr.label_a,
            pr.label_b,
            ...metricKeys.flatMap<string|number>((k) => {
                const cell = pr.metrics[k];
                return cell ? [cell.a, cell.b, cell.delta] : ['', '', ''];
            }),
        ]);
        downloadTsv(`cohort_paired_deltas_${projectId.slice(0, 8)}.tsv`, headers, rows);
    };

    return (
        <div className="space-y-4">
            {/* Configuration Card */}
            <section className="space-y-3 rounded-xl border border-border-primary bg-surface-secondary p-4 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                        <h2 className="text-sm font-bold text-content-primary">Cohort Group, Paired &amp; Biophysical Statistics</h2>
                        <p className="text-xs text-content-muted">
                            Compare any 2+ groups across {selectedJobIds.length} scoped runs via Stats Toolkit (Wilcoxon, Mann-Whitney, Kruskal-Wallis + Dunn-Holm, BH-FDR, PCA, Spearman).
                        </p>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                        <label className="inline-flex items-center gap-1 text-[11px] text-content-muted">
                            <input type="checkbox" checked={forceRefresh} onChange={(e) => setForceRefresh(e.target.checked)} />
                            Force recompute
                        </label>
                        <Button size="sm" disabled={mutation.isPending || !canRun} onClick={() => mutation.mutate(undefined)}>
                            <Play className="h-3.5 w-3.5" /> {mutation.isPending ? 'Running Stats Toolkit…' : 'Run Cohort Group Stats'}
                        </Button>
                    </div>
                </div>

                <MeasurementImport ids={selectedJobIds} busy={mutation.isPending} submit={request=>mutation.mutate(request)}/>
                {/* Row 1: Grouping mode, granularity, pairing */}
                <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                    <label className="space-y-1">
                        <span className="font-semibold text-content-muted">Group By</span>
                        <select
                            aria-label="Grouping mode"
                            value={groupingMode}
                            onChange={(e) => setGroupingMode(e.target.value as typeof groupingMode)}
                            className="w-full rounded-lg border border-border-primary bg-surface-tertiary px-2.5 py-1.5 text-xs text-content-primary"
                        >
                            <option value="pattern_rules">Name pattern rules (substring or regex)</option>
                            <option value="batch">Batch / Tranche name</option>
                            <option value="mode">Job mode (analyze vs complex)</option>
                            <option value="model">Structure model</option>
                        </select>
                    </label>

                    <label className="space-y-1">
                        <span className="font-semibold text-content-muted">Aggregation Unit</span>
                        <select
                            aria-label="Target granularity"
                            value={targetGranularity}
                            onChange={(e) => setTargetGranularity(e.target.value as 'job' | 'target')}
                            className="w-full rounded-lg border border-border-primary bg-surface-tertiary px-2.5 py-1.5 text-xs text-content-primary"
                        >
                            <option value="job">Per Job (seed mean)</option>
                            <option value="target">Per Target inside batch jobs (seed mean)</option>
                        </select>
                    </label>

                    <label className="space-y-1">
                        <span className="font-semibold text-content-muted">Pairing (2-Group Tests)</span>
                        <select
                            aria-label="Pairing mode"
                            value={pairingMode}
                            onChange={(e) => setPairingMode(e.target.value as typeof pairingMode)}
                            className="w-full rounded-lg border border-border-primary bg-surface-tertiary px-2.5 py-1.5 text-xs text-content-primary"
                        >
                            <option value="none">Unpaired (Mann-Whitney + Welch t)</option>
                            <option value="strip_group_token">Auto-pair by stripping group token (Wilcoxon + Paired t)</option>
                            <option value="regex_capture">Pair by custom regex capture group</option>
                        </select>
                    </label>
                </div>

                {pairingMode === 'regex_capture' && (
                    <label className="block space-y-1">
                        <span className="font-semibold text-content-muted">Pairing Regex (capture group 1 = pair key, e.g. <code>^([^_]+)_</code> or <code>taxid_(\d+)</code>)</span>
                        <input
                            type="text"
                            value={pairingRegex}
                            onChange={(e) => setPairingRegex(e.target.value)}
                            placeholder="e.g. ^([A-Za-z0-9]+)_"
                            className="w-full max-w-md rounded-lg border border-border-primary bg-surface-tertiary px-2.5 py-1.5 font-mono text-xs text-content-primary"
                        />
                    </label>
                )}

                {/* Pattern Rules Builder */}
                {groupingMode === 'pattern_rules' && (
                    <div className="space-y-2 rounded-lg border border-border-primary bg-surface/60 p-3">
                        <div className="flex items-center justify-between">
                            <span className="font-semibold text-content-muted">Group Pattern Rules (matched in order against run/target name)</span>
                            <Button
                                size="sm"
                                variant="secondary"
                                onClick={() => setRules((prev) => [...prev, { name: `Group ${prev.length + 1}`, pattern: '', is_regex: false }])}
                            >
                                <Plus className="h-3 w-3" /> Add Group
                            </Button>
                        </div>
                        <div className="space-y-1.5">
                            {rules.map((rule, idx) => (
                                <div key={idx} className="flex flex-wrap items-center gap-2">
                                    <input
                                        type="text"
                                        aria-label={`Group ${idx + 1} name`}
                                        value={rule.name}
                                        onChange={(e) => setRules((prev) => prev.map((r, i) => (i === idx ? { ...r, name: e.target.value } : r)))}
                                        placeholder="Group label"
                                        className="w-36 rounded border border-border-primary bg-surface-tertiary px-2 py-1 text-xs text-content-primary"
                                    />
                                    <input
                                        type="text"
                                        aria-label={`Group ${idx + 1} pattern`}
                                        value={rule.pattern}
                                        onChange={(e) => setRules((prev) => prev.map((r, i) => (i === idx ? { ...r, pattern: e.target.value } : r)))}
                                        placeholder="Match substring or regex (e.g. _Ba_ or _WT)"
                                        className="flex-1 min-w-[200px] rounded border border-border-primary bg-surface-tertiary px-2 py-1 font-mono text-xs text-content-primary"
                                    />
                                    <label className="inline-flex items-center gap-1 text-[11px] text-content-muted">
                                        <input
                                            type="checkbox"
                                            checked={Boolean(rule.is_regex)}
                                            onChange={(e) => setRules((prev) => prev.map((r, i) => (i === idx ? { ...r, is_regex: e.target.checked } : r)))}
                                        />
                                        Regex
                                    </label>
                                    {rules.length > 2 && (
                                        <button
                                            type="button"
                                            aria-label={`Remove group ${idx + 1}`}
                                            onClick={() => setRules((prev) => prev.filter((_, i) => i !== idx))}
                                            className="text-content-muted hover:text-error"
                                        >
                                            <Trash2 className="h-3.5 w-3.5" />
                                        </button>
                                    )}
                                </div>
                            ))}
                        </div>
                    </div>
                )}

                {/* Live match preview */}
                <div className="flex flex-wrap items-center gap-2 text-[11px] text-content-muted">
                    <span className="font-semibold">Job-level preview:</span>
                    {previewCounts.counts.map(([g, n]) => (
                        <span key={g} className="rounded-full border border-border-primary bg-surface-tertiary px-2 py-0.5 text-content-primary">
                            {g}: <span className="font-mono font-semibold">{n}</span>
                        </span>
                    ))}
                    {previewCounts.unmatched > 0 && (
                        <span>Unmatched: {previewCounts.unmatched}</span>
                    )}
                    {targetGranularity === 'target' && (
                        <span className="text-accent">(Target-level splitting happens on backend across batch designs)</span>
                    )}
                </div>

                {/* Optional Biophysical Joins + Metrics + Correlation */}
                <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                    <label className="space-y-1">
                        <span className="font-semibold text-content-muted">Join saved surface results (select compatible parts)</span>
                        <select
                            aria-label="Join saved surface run"
                            multiple value={surfaceParts}
                            onChange={(e)=>setSurfaceParts(Array.from(e.target.selectedOptions,o=>o.value).filter(Boolean))}
                            className="w-full rounded-lg border border-border-primary bg-surface-tertiary px-2.5 py-1.5 text-xs text-content-primary"
                        >
                            <option value="">None (confidence metrics only)</option>
                            {savedSurfaceRuns.map((r) => (
                                <option key={r.id} value={r.id}>{r.title}</option>
                            ))}
                        </select>
                    </label>
                    <label className="space-y-1">
                        <span className="font-semibold text-content-muted">Join saved cross-analysis results (select compatible parts)</span>
                        <select
                            aria-label="Join saved cross-analysis run"
                            multiple value={crossParts}
                            onChange={(e)=>setCrossParts(Array.from(e.target.selectedOptions,o=>o.value).filter(Boolean))}
                            className="w-full rounded-lg border border-border-primary bg-surface-tertiary px-2.5 py-1.5 text-xs text-content-primary"
                        >
                            <option value="">None</option>
                            {savedCrossRuns.map((r) => (
                                <option key={r.id} value={r.id}>{r.title}</option>
                            ))}
                        </select>
                    </label>
                </div>

                {/* Metric selection chips + Correlation pickers */}
                <div className="space-y-2">
                    <div className="font-semibold text-content-muted">Metrics to Compare</div>
                    <div className="flex flex-wrap gap-1.5">
                        {availableMetricChoices.map((m) => {
                            const active = selectedMetrics.includes(m.key);
                            return (
                                <button
                                    key={m.key}
                                    type="button"
                                    onClick={() => toggleMetric(m.key)}
                                    className={`rounded-full border px-2.5 py-0.5 text-[11px] transition ${
                                        active
                                            ? 'border-accent bg-accent/20 font-semibold text-accent'
                                            : 'border-border-primary bg-surface-tertiary text-content-muted hover:text-content-primary'
                                    }`}
                                >
                                    {m.label}
                                </button>
                            );
                        })}
                    </div>
                </div>

                <div className="flex flex-wrap items-center gap-3 pt-1">
                    <label className="inline-flex items-center gap-1.5 text-content-muted">
                        <input type="checkbox" checked={runPca} onChange={(e) => setRunPca(e.target.checked)} />
                        Compute multi-metric PCA
                    </label>
                    <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-content-muted">Correlate X vs Y:</span>
                        <select
                            aria-label="Correlate X metric"
                            value={correlateX}
                            onChange={(e) => setCorrelateX(e.target.value)}
                            className="rounded border border-border-primary bg-surface-tertiary px-2 py-1 text-[11px] text-content-primary"
                        >
                            <option value="">(None)</option>
                            {availableMetricChoices.map((m) => (
                                <option key={m.key} value={m.key}>{m.label}</option>
                            ))}
                        </select>
                        <span className="text-content-muted">vs</span>
                        <select
                            aria-label="Correlate Y metric"
                            value={correlateY}
                            onChange={(e) => setCorrelateY(e.target.value)}
                            className="rounded border border-border-primary bg-surface-tertiary px-2 py-1 text-[11px] text-content-primary"
                        >
                            <option value="">(None)</option>
                            {availableMetricChoices.map((m) => (
                                <option key={m.key} value={m.key}>{m.label}</option>
                            ))}
                        </select>
                    </div>
                </div>
            </section>

            {mutation.isError && (
                <div role="alert" className="rounded-lg border border-error/50 bg-error/10 px-4 py-2 text-xs text-error">
                    {mutation.error instanceof Error ? mutation.error.message : 'Cohort group comparison failed.'}
                </div>
            )}

            {/* Results Area */}
            {result && (
                <div className="space-y-4">
                    {!!result.ambiguous_keys?.length && <p>Ambiguous keys excluded from pairs: {result.ambiguous_keys.join(', ')}</p>}
                    {result.grouping_mode==='table' && <p>Imported observations · {result.groups.join(' / ')} · {result.n_units_grouped} rows</p>}
                    {Object.entries(result.mixed_effects??{}).map(([metric,model])=><details key={metric}><summary>Mixed effects · {metric}</summary><pre className="overflow-auto text-xs">{JSON.stringify(model,null,2)}</pre></details>)}
                    {!!activeSummary?.post_hoc?.length && <details><summary>Dunn–Holm comparisons · {activeSummary.label}</summary>
                        {activeSummary.post_hoc.map((row,i)=><p key={i}>{String(row.first_level)} vs {String(row.second_level)} · adjusted p = {fmtP(Number(row.adjusted_p_value))}</p>)}
                    </details>}
                    {!!result.pca?.loadings?.length && <details><summary>PCA loadings · PC1 / PC2</summary>{result.pca.loadings.map(r=><p key={r.feature}>{r.label}: {r.pc1} / {r.pc2}</p>)}</details>}
                    {/* Result Summary Header */}
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border-primary bg-surface-secondary px-4 py-2.5 text-xs">
                        <div className="flex flex-wrap items-center gap-2">
                            {result.groups.map((g) => (
                                <span
                                    key={g}
                                    className="inline-flex items-center gap-1.5 rounded-full border border-border-primary bg-surface-tertiary px-2.5 py-0.5 font-semibold text-content-primary"
                                >
                                    <span
                                        className="h-2 w-2 rounded-full"
                                        style={{ backgroundColor: groupColorMap.get(g) ?? '#94a3b8' }}
                                    />
                                    {g}: {result.group_counts[g] ?? 0}
                                </span>
                            ))}
                            {result.n_matched_pairs > 0 && (
                                <span className="rounded-full border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-0.5 font-mono text-emerald-300">
                                    {result.n_matched_pairs} matched pairs
                                </span>
                            )}
                            {result.cache_hit && (
                                <span className="rounded-full border border-accent/40 bg-accent/10 px-2 py-0.5 font-mono text-[11px] text-accent">
                                    Cached result
                                </span>
                            )}
                            {result.analysis_run_id && (
                                <span className="font-mono text-[11px] text-content-muted">
                                    Run {result.analysis_run_id.slice(0, 12)}
                                </span>
                            )}
                        </div>
                        <div className="flex items-center gap-2">
                            <Button size="sm" variant="secondary" onClick={handleExportUnitsTsv}>
                                <Download className="h-3.5 w-3.5" /> Export Units TSV
                            </Button>
                            {result.paired_rows.length > 0 && (
                                <Button size="sm" variant="secondary" onClick={handleExportPairsTsv}>
                                    <Download className="h-3.5 w-3.5" /> Export Pairs TSV
                                </Button>
                            )}
                        </div>
                    </div>

                    {/* Statistical Tests Table */}
                    <section className="overflow-x-auto rounded-xl border border-border-primary bg-surface-secondary">
                        <table className="w-full border-collapse text-left text-xs">
                            <thead className="border-b border-border-primary bg-surface-tertiary text-content-muted">
                                <tr>
                                    <th className="px-3 py-2">Metric</th>
                                    {result.groups.map((g) => (
                                        <th key={g} className="px-3 py-2 text-right">{g} (mean / med)</th>
                                    ))}
                                    <th className="px-3 py-2">Test</th>
                                    <th className="px-3 py-2 text-right">Δ Mean</th>
                                    <th className="px-3 py-2 text-right">p-value</th>
                                    <th className="px-3 py-2 text-right">BH-FDR q</th>
                                    <th className="px-3 py-2 text-right">Effect</th>
                                    <th className="px-3 py-2 text-right">Receipt</th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-border-primary/60">
                                {result.metric_summaries.map((ms) => {
                                    const isSelected = activeSummary?.metric === ms.metric;
                                    return (
                                        <tr
                                            key={ms.metric}
                                            onClick={() => setActivePlotMetric(ms.metric)}
                                            className={`cursor-pointer hover:bg-surface-tertiary/60 ${isSelected ? 'bg-accent/10' : ''}`}
                                        >
                                            <td className="px-3 py-2 font-semibold text-content-primary">{ms.label}</td>
                                            {result.groups.map((g) => {
                                                const st = ms.group_stats[g];
                                                return (
                                                    <td key={g} className="px-3 py-2 text-right font-mono text-content-primary">
                                                        {st ? `${fmtNum(st.mean, 3)} / ${fmtNum(st.median, 3)}` : '—'}
                                                    </td>
                                                );
                                            })}
                                            <td className="px-3 py-2 text-content-muted">
                                                {ms.primary_test ?? ms.reason ?? '—'}
                                                {ms.n_pairs > 0 ? ` (n=${ms.n_pairs})` : ''}
                                            </td>
                                            <td className="px-3 py-2 text-right font-mono text-content-primary">
                                                {ms.delta_mean != null ? `${ms.delta_mean >= 0 ? '+' : ''}${ms.delta_mean.toFixed(3)}` : '—'}
                                                {ms.frac_b_gt_a != null ? ` (${(ms.frac_b_gt_a * 100).toFixed(0)}%)` : ''}
                                            </td>
                                            <td className="px-3 py-2 text-right font-mono text-content-primary">{fmtP(ms.p_value)}</td>
                                            <td className="px-3 py-2 text-right font-mono font-semibold text-accent">{fmtP(ms.q_value)}</td>
                                            <td className="px-3 py-2 text-right font-mono text-content-muted">
                                                {ms.effect_size != null ? `${ms.effect_size.toFixed(2)} ${ms.effect_size_label ?? ''}` : '—'}
                                            </td>
                                            <td className="px-3 py-2 text-right">
                                                {ms.stats_run?.run_id ? (
                                                    <a
                                                        href={buildStatsToolkitRunUrl(ms.stats_run.run_id)??undefined}
                                                        target="_blank"
                                                        rel="noreferrer"
                                                        onClick={(e) => e.stopPropagation()}
                                                        className="inline-flex items-center gap-1 text-accent hover:underline"
                                                    >
                                                        View <ExternalLink className="h-3 w-3" />
                                                    </a>
                                                ) : '—'}
                                            </td>
                                        </tr>
                                    );
                                })}
                            </tbody>
                        </table>
                    </section>

                    {/* Visual Charts Grid */}
                    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                        {/* Chart 1: Active metric group comparison or Paired A-vs-B */}
                        {activeSummary && (
                            <section className="space-y-2 rounded-xl border border-border-primary bg-surface-secondary p-4">
                                <div className="flex items-center justify-between gap-2">
                                    <h3 className="text-xs font-bold text-content-primary">
                                        {activeSummary.label} — {activeSummary.test_family === 'paired_2group' ? 'Paired Comparison' : 'Group Distribution'}
                                    </h3>
                                    <span className="font-mono text-[11px] text-content-muted">
                                        p = {fmtP(activeSummary.p_value)} · q = {fmtP(activeSummary.q_value)}
                                    </span>
                                </div>
                                {activeSummary.test_family === 'paired_2group' && result.paired_rows.length >= 2 ? (
                                    <PairedScatterSvg
                                        pairedRows={result.paired_rows}
                                        metricKey={activeSummary.metric}
                                        labelA={result.groups[0]}
                                        labelB={result.groups[1]}
                                    />
                                ) : (
                                    <GroupStripSvg
                                        units={result.units}
                                        groups={result.groups}
                                        metricKey={activeSummary.metric}
                                        groupColorMap={groupColorMap}
                                    />
                                )}
                            </section>
                        )}

                        {/* Chart 2: Multi-metric PCA Biplot */}
                        {result.pca?.status === 'completed' && result.pca.points.length >= 4 && (
                            <section className="space-y-2 rounded-xl border border-border-primary bg-surface-secondary p-4">
                                <div className="flex items-center justify-between gap-2">
                                    <h3 className="text-xs font-bold text-content-primary">
                                        Multi-Metric Standardized PCA ({result.pca.feature_names.length} features)
                                    </h3>
                                    {result.pca.stats_run?.run_id && (
                                        <a
                                            href={buildStatsToolkitRunUrl(result.pca.stats_run.run_id)??undefined}
                                            target="_blank"
                                            rel="noreferrer"
                                            className="inline-flex items-center gap-1 text-[11px] text-accent hover:underline"
                                        >
                                            Stats Toolkit <ExternalLink className="h-3 w-3" />
                                        </a>
                                    )}
                                </div>
                                <PcaScatterSvg pca={result.pca} groupColorMap={groupColorMap} />
                            </section>
                        )}

                        {/* Chart 3: X vs Y Cross-Metric Correlation */}
                        {result.correlation?.status === 'completed' && result.correlation.points.length >= 4 && (
                            <section className="space-y-2 rounded-xl border border-border-primary bg-surface-secondary p-4">
                                <div className="flex items-center justify-between gap-2">
                                    <h3 className="text-xs font-bold text-content-primary">
                                        Correlation: {result.correlation.metric_x} vs {result.correlation.metric_y}
                                    </h3>
                                    <span className="font-mono text-[11px] text-accent">
                                        Spearman ρ = {fmtNum(result.correlation.spearman_rho, 3)} (p={fmtP(result.correlation.spearman_p)})
                                    </span>
                                </div>
                                <CorrelationScatterSvg corr={result.correlation} groupColorMap={groupColorMap} />
                            </section>
                        )}
                    </div>

                    {/* Collapsible Units Table */}
                    <section className="rounded-xl border border-border-primary bg-surface-secondary p-3 text-xs">
                        <button
                            type="button"
                            onClick={() => setUnitsOpen((prev) => !prev)}
                            className="flex w-full items-center justify-between font-semibold text-content-primary"
                        >
                            <span className="inline-flex items-center gap-1.5">
                                {unitsOpen ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
                                Per-Unit Metric Table ({result.units.length} rows — click Export TSV for all)
                            </span>
                        </button>
                        {unitsOpen && (
                            <div className="mt-2 max-h-72 overflow-auto rounded border border-border-primary bg-surface">
                                <table className="w-full border-collapse text-left text-[11px]">
                                    <thead className="sticky top-0 bg-surface-tertiary text-content-muted">
                                        <tr>
                                            <th className="px-2 py-1.5">Label</th>
                                            <th className="px-2 py-1.5">Group</th>
                                            <th className="px-2 py-1.5">Pair Key</th>
                                            <th className="px-2 py-1.5 text-right">Models</th>
                                            {result.metric_summaries.map((m) => (
                                                <th key={m.metric} className="px-2 py-1.5 text-right">{m.metric}</th>
                                            ))}
                                        </tr>
                                    </thead>
                                    <tbody className="divide-y divide-border-primary/50">
                                        {result.units.slice(0, 100).map((u) => (
                                            <tr key={u.unit_id}>
                                                <td className="max-w-[260px] truncate px-2 py-1 text-content-primary" title={u.label}>{u.label}</td>
                                                <td className="px-2 py-1 font-semibold" style={{ color: groupColorMap.get(u.group) }}>{u.group}</td>
                                                <td className="max-w-[160px] truncate px-2 py-1 font-mono text-content-muted">{u.pair_key ?? '—'}</td>
                                                <td className="px-2 py-1 text-right font-mono text-content-muted">{u.n_models}</td>
                                                {result.metric_summaries.map((m) => (
                                                    <td key={m.metric} className="px-2 py-1 text-right font-mono text-content-primary">
                                                        {fmtNum(u.metrics[m.metric], 3)}
                                                    </td>
                                                ))}
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                        )}
                    </section>
                </div>
            )}
        </div>
    );
}

function GroupStripSvg({
    units,
    groups,
    metricKey,
    groupColorMap,
}: {
    units: CohortGroupCompareResponse['units'];
    groups: string[];
    metricKey: string;
    groupColorMap: Map<string, string>;
}) {
    const vals = units.map((u) => u.metrics[metricKey]).filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
    if (vals.length === 0) return <div className="py-6 text-center text-xs text-content-muted">No finite values.</div>;
    const minV = Math.min(...vals);
    const maxV = Math.max(...vals);
    const span = Math.max(1e-6, maxV - minV);
    const W = 480;
    const H = 220;
    const padL = 48;
    const padR = 16;
    const padT = 16;
    const padB = 34;
    const innerW = W - padL - padR;
    const innerH = H - padT - padB;
    const yScale = (v: number) => padT + innerH - ((v - minV) / span) * innerH;

    return (
        <svg viewBox={`0 0 ${W} ${H}`} className="h-56 w-full rounded-lg bg-surface/60">
            {[0, 0.25, 0.5, 0.75, 1].map((t) => {
                const v = minV + t * span;
                const y = yScale(v);
                return (
                    <g key={t}>
                        <line x1={padL} y1={y} x2={W - padR} y2={y} stroke="#334155" strokeDasharray="2 2" strokeWidth={0.7} />
                        <text x={padL - 6} y={y + 3} textAnchor="end" fill="#94a3b8" fontSize={9}>
                            {v.toFixed(Math.abs(v) >= 10 ? 1 : 2)}
                        </text>
                    </g>
                );
            })}
            {groups.map((g, gi) => {
                const cx = padL + ((gi + 0.5) / Math.max(1, groups.length)) * innerW;
                const gVals = units
                    .filter((u) => u.group === g && typeof u.metrics[metricKey] === 'number')
                    .map((u) => u.metrics[metricKey])
                    .sort((a, b) => a - b);
                const col = groupColorMap.get(g) ?? '#38bdf8';
                const med = gVals.length > 0 ? gVals[Math.floor(gVals.length / 2)] : null;
                const q1 = gVals.length > 0 ? gVals[Math.floor(gVals.length * 0.25)] : null;
                const q3 = gVals.length > 0 ? gVals[Math.floor(gVals.length * 0.75)] : null;
                return (
                    <g key={g}>
                        {q1 != null && q3 != null && (
                            <rect
                                x={cx - 14}
                                y={yScale(q3)}
                                width={28}
                                height={Math.max(2, yScale(q1) - yScale(q3))}
                                fill={col}
                                fillOpacity={0.22}
                                stroke={col}
                                strokeWidth={1.2}
                            />
                        )}
                        {med != null && (
                            <line x1={cx - 16} y1={yScale(med)} x2={cx + 16} y2={yScale(med)} stroke="#f8fafc" strokeWidth={2} />
                        )}
                        {gVals.slice(0, 120).map((v, vi) => {
                            const jitter = (((vi * 37) % 21) - 10) * 1.1;
                            return <circle key={vi} cx={cx + jitter} cy={yScale(v)} r={2.4} fill={col} fillOpacity={0.72} />;
                        })}
                        <text x={cx} y={H - 12} textAnchor="middle" fill="#e2e8f0" fontSize={10} fontWeight="600">
                            {g.length > 14 ? `${g.slice(0, 12)}…` : g}
                        </text>
                    </g>
                );
            })}
        </svg>
    );
}

function PairedScatterSvg({
    pairedRows,
    metricKey,
    labelA,
    labelB,
}: {
    pairedRows: CohortGroupCompareResponse['paired_rows'];
    metricKey: string;
    labelA: string;
    labelB: string;
}) {
    const pts = pairedRows
        .map((pr) => ({ key: pr.pair_key, a: pr.metrics[metricKey]?.a, b: pr.metrics[metricKey]?.b }))
        .filter((p): p is { key: string; a: number; b: number } => typeof p.a === 'number' && typeof p.b === 'number');
    if (pts.length === 0) return null;
    const allV = pts.flatMap((p) => [p.a, p.b]);
    const minV = Math.min(...allV);
    const maxV = Math.max(...allV);
    const span = Math.max(1e-6, maxV - minV);
    const W = 460;
    const H = 220;
    const padL = 48;
    const padR = 20;
    const padT = 16;
    const padB = 34;
    const innerW = W - padL - padR;
    const innerH = H - padT - padB;
    const xS = (v: number) => padL + ((v - minV) / span) * innerW;
    const yS = (v: number) => padT + innerH - ((v - minV) / span) * innerH;

    return (
        <svg viewBox={`0 0 ${W} ${H}`} className="h-56 w-full rounded-lg bg-surface/60">
            <line x1={xS(minV)} y1={yS(minV)} x2={xS(maxV)} y2={yS(maxV)} stroke="#64748b" strokeDasharray="4 3" strokeWidth={1.1} />
            {pts.map((p) => (
                <circle key={p.key} cx={xS(p.a)} cy={yS(p.b)} r={3.2} fill={p.b > p.a ? '#f87171' : '#38bdf8'} fillOpacity={0.82}>
                    <title>{`${p.key}: ${labelA}=${p.a.toFixed(3)}, ${labelB}=${p.b.toFixed(3)}`}</title>
                </circle>
            ))}
            <text x={W / 2} y={H - 8} textAnchor="middle" fill="#cbd5e1" fontSize={10}>{labelA}</text>
            <text x={14} y={H / 2} textAnchor="middle" fill="#cbd5e1" fontSize={10} transform={`rotate(-90 14 ${H / 2})`}>{labelB}</text>
        </svg>
    );
}

function PcaScatterSvg({
    pca,
    groupColorMap,
}: {
    pca: NonNullable<CohortGroupCompareResponse['pca']>;
    groupColorMap: Map<string, string>;
}) {
    const xs = pca.points.map((p) => p.pc1);
    const ys = pca.points.map((p) => p.pc2);
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    const minY = Math.min(...ys);
    const maxY = Math.max(...ys);
    const spanX = Math.max(1e-6, maxX - minX);
    const spanY = Math.max(1e-6, maxY - minY);
    const W = 460;
    const H = 220;
    const padL = 44;
    const padR = 18;
    const padT = 16;
    const padB = 32;
    const xS = (v: number) => padL + ((v - minX) / spanX) * (W - padL - padR);
    const yS = (v: number) => padT + (H - padT - padB) - ((v - minY) / spanY) * (H - padT - padB);
    const pc1Pct = ((pca.explained_variance_ratio[0] ?? 0) * 100).toFixed(1);
    const pc2Pct = ((pca.explained_variance_ratio[1] ?? 0) * 100).toFixed(1);

    return (
        <svg viewBox={`0 0 ${W} ${H}`} className="h-56 w-full rounded-lg bg-surface/60">
            {pca.points.map((p) => (
                <circle key={p.unit_id} cx={xS(p.pc1)} cy={yS(p.pc2)} r={3} fill={groupColorMap.get(p.group) ?? '#38bdf8'} fillOpacity={0.78}>
                    <title>{`${p.label} (${p.group}): PC1=${p.pc1}, PC2=${p.pc2}`}</title>
                </circle>
            ))}
            {Object.entries(pca.centroids).map(([g, c]) => (
                <g key={g}>
                    <circle cx={xS(c.pc1_mean)} cy={yS(c.pc2_mean)} r={5.5} fill="none" stroke="#ffffff" strokeWidth={1.6} />
                    <text x={xS(c.pc1_mean) + 7} y={yS(c.pc2_mean) + 3} fill="#f8fafc" fontSize={9.5} fontWeight="700">{g}</text>
                </g>
            ))}
            <text x={W / 2} y={H - 8} textAnchor="middle" fill="#cbd5e1" fontSize={10}>PC1 ({pc1Pct}%)</text>
            <text x={14} y={H / 2} textAnchor="middle" fill="#cbd5e1" fontSize={10} transform={`rotate(-90 14 ${H / 2})`}>PC2 ({pc2Pct}%)</text>
        </svg>
    );
}

function CorrelationScatterSvg({
    corr,
    groupColorMap,
}: {
    corr: NonNullable<CohortGroupCompareResponse['correlation']>;
    groupColorMap: Map<string, string>;
}) {
    const xs = corr.points.map((p) => p.x);
    const ys = corr.points.map((p) => p.y);
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    const minY = Math.min(...ys);
    const maxY = Math.max(...ys);
    const spanX = Math.max(1e-6, maxX - minX);
    const spanY = Math.max(1e-6, maxY - minY);
    const W = 460;
    const H = 220;
    const padL = 46;
    const padR = 18;
    const padT = 16;
    const padB = 32;
    const xS = (v: number) => padL + ((v - minX) / spanX) * (W - padL - padR);
    const yS = (v: number) => padT + (H - padT - padB) - ((v - minY) / spanY) * (H - padT - padB);

    return (
        <svg viewBox={`0 0 ${W} ${H}`} className="h-56 w-full rounded-lg bg-surface/60">
            {corr.points.map((p) => (
                <circle key={p.unit_id} cx={xS(p.x)} cy={yS(p.y)} r={3.1} fill={groupColorMap.get(p.group) ?? '#38bdf8'} fillOpacity={0.8}>
                    <title>{`${p.label} (${p.group}): ${p.x.toFixed(3)}, ${p.y.toFixed(3)}`}</title>
                </circle>
            ))}
            <text x={W / 2} y={H - 8} textAnchor="middle" fill="#cbd5e1" fontSize={10}>{corr.metric_x}</text>
            <text x={14} y={H / 2} textAnchor="middle" fill="#cbd5e1" fontSize={10} transform={`rotate(-90 14 ${H / 2})`}>{corr.metric_y}</text>
        </svg>
    );
}
