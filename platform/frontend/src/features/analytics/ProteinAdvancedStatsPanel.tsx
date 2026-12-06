import { useCallback, useEffect, useId, useMemo, useState, type ReactNode } from 'react';
import { InlineStatsToolkitEmbed } from '../../components/InlineStatsToolkitEmbed';
import {
    PROTEIN_STATS_METRICS, buildFixedEffectCells, buildOddsRatioCells, buildStatsToolkitRunUrl,
    computeBootstrapStripLayout, computePairedSlopeLayout, fetchProteinStatsCapabilities, formatPVal,
    formatSignedStat, formatStatNum, parsePastedCalibrationRecords, parsePastedNumericPairs,
    runCalibrationScreening, runEnsembleInference, runPairedCompare,
    type CalibrationScreeningResponse, type EnsembleGroupSummary, type EnsembleInferenceResponse,
    type PairedCompareInputPair, type PairedCompareOutputPair, type PairedCompareResponse,
    type ProteinStatsCapabilitiesResponse, type ProteinStatsRunRef, type RandomEffectGrouping,
} from './proteinAdvancedStatsApi';
import './ProteinAdvancedStatsPanel.css';

export interface ProteinAdvancedStatsJobOption { id: string; name: string; model_id?: string | null; design_count?: number; }
export interface ProteinAdvancedStatsPanelProps {
    jobs: ProteinAdvancedStatsJobOption[]; selectedJobIds: string[];
    referenceJobId?: string | null; defaultMetric?: string; defaultExpanded?: boolean;
}

type WorkbenchTab = 'ensemble' | 'paired' | 'calibration';
type PairedInputMode = 'jobs' | 'numeric';
type ControlTag = 'none' | 'positive' | 'negative';
interface JobPairDraft { id: string; pairId: string; jobIdA: string; jobIdB: string; }

const UNAVAILABLE_NOTICE = 'Stats Toolkit unavailable — statistical tests cannot run while offline';

function StatsRunLink({ statsRun, label = 'Open in Stats' }: { statsRun?: ProteinStatsRunRef | null; label?: string }) {
    const href = buildStatsToolkitRunUrl(statsRun?.run_id);
    if (!href) return null;
    return <a href={href} className="pas-stats-link" data-open-in-stats="true" data-stats-run-id={statsRun?.run_id ?? undefined}>{label}</a>;
}

function Kpi({ label, value }: { label: string; value: string | number }) {
    return <div className="pas-kpi"><div className="pas-kpi-label">{label}</div><div className="pas-kpi-value">{value}</div></div>;
}

function SectionCard({ title, subtitle, status, statsRun, right, dataAttr, children }: {
    title: string; subtitle?: string; status?: string | null; statsRun?: ProteinStatsRunRef | null;
    right?: ReactNode; dataAttr?: Record<string, string>; children: ReactNode;
}) {
    return (
        <div className="pas-card" {...dataAttr}>
            <div className="pas-card-header">
                <div><h4 className="pas-card-title">{title}</h4>{subtitle && <p className="pas-card-subtitle">{subtitle}</p>}</div>
                {(status || statsRun?.run_id || right) && (
                    <div className="pas-link-group">
                        {status && <span className={`pas-pill pas-pill--${status}`}>{status}</span>}
                        <StatsRunLink statsRun={statsRun} />
                        {right}
                    </div>
                )}
            </div>
            {children}
            {statsRun?.run_id && (
                <div className="mt-2">
                    <InlineStatsToolkitEmbed
                        runId={statsRun.run_id}
                        title={`${title} (Stats Toolkit)`}
                        buttonLabel="Preview in Stats Toolkit"
                        height={360}
                    />
                </div>
            )}
        </div>
    );
}

function PartialBanner({ status, reason }: { status: string; reason: string | null }) {
    return status === 'partial' && reason ? <div className="pas-banner pas-banner--partial" role="status"><span>Partial results: {reason}</span></div> : null;
}

function ToolsFooter({ tools }: { tools: string[] }) {
    if (tools.length === 0) return null;
    return <div className="pas-tools-footer"><span>Tools invoked:</span>{tools.map((t) => <span key={t} className="pas-pill">{t}</span>)}</div>;
}

function BootstrapIntervalStripSvg({ groups, referenceJobId, metric }: { groups: EnsembleGroupSummary[]; referenceJobId: string | null; metric: string }) {
    const layout = computeBootstrapStripLayout(groups, referenceJobId);
    if (!layout) return <p className="pas-empty">No bootstrap confidence intervals returned by Stats Toolkit.</p>;
    return (
        <div className="pas-svg-wrap">
            <svg className="pas-svg" viewBox={`0 0 ${layout.width} ${layout.height}`} role="img" aria-label={`Bootstrap 95% CI interval strip for ${metric}`} data-bootstrap-ci-svg="true">
                {layout.ticks.map((t, i) => (
                    <g key={i}>
                        <line x1={t.x} y1={layout.topPad - 4} x2={t.x} y2={layout.height - layout.bottomPad} stroke="var(--chart-grid, #293a59)" strokeDasharray="3 3" />
                        <text x={t.x} y={layout.height - 8} textAnchor="middle" fontSize="10" fill="var(--chart-axis, #939fb6)">{formatStatNum(t.value, 3)}</text>
                    </g>
                ))}
                {layout.rows.map((r) => (
                    <g key={r.jobId} data-ci-group={r.jobId}>
                        <text x={8} y={r.y + 4} fontSize="11" fontWeight={r.isRef ? '700' : '500'} fill="var(--text-primary, #eef4ff)">{r.label}</text>
                        <line x1={r.xLow} y1={r.y} x2={r.xHigh} y2={r.y} stroke={r.stroke} strokeWidth="2.5" />
                        <line x1={r.xLow} y1={r.y - 5} x2={r.xLow} y2={r.y + 5} stroke={r.stroke} strokeWidth="2" />
                        <line x1={r.xHigh} y1={r.y - 5} x2={r.xHigh} y2={r.y + 5} stroke={r.stroke} strokeWidth="2" />
                        <circle cx={r.xEst} cy={r.y} r={4.5} fill={r.stroke} />
                        <text x={layout.plotRight + 10} y={r.y + 4} fontSize="10.5" fill="var(--text-secondary, #a6b3ca)">{r.text}</text>
                    </g>
                ))}
            </svg>
        </div>
    );
}

function PairedSlopeDeltaSvg({ pairs, labelA, labelB }: { pairs: PairedCompareOutputPair[]; labelA: string; labelB: string }) {
    const layout = computePairedSlopeLayout(pairs);
    if (!layout) return <p className="pas-empty">No paired rows returned by Stats Toolkit.</p>;
    return (
        <div className="pas-svg-wrap">
            <svg className="pas-svg" viewBox={`0 0 ${layout.width} ${layout.height}`} role="img" aria-label={`Paired slope and delta chart for ${labelA} vs ${labelB}`} data-paired-slope-svg="true">
                <text x={layout.slopeLeft} y={14} textAnchor="middle" fontSize="11" fontWeight="600" fill="var(--text-primary, #eef4ff)">{labelA}</text>
                <text x={layout.slopeRight} y={14} textAnchor="middle" fontSize="11" fontWeight="600" fill="var(--text-primary, #eef4ff)">{labelB}</text>
                <text x={layout.deltaZeroX} y={14} textAnchor="middle" fontSize="11" fontWeight="600" fill="var(--text-primary, #eef4ff)">Delta ({labelB} - {labelA})</text>
                <line x1={layout.slopeLeft} y1={layout.topPad} x2={layout.slopeLeft} y2={layout.topPad + layout.plotHeight} stroke="var(--chart-grid, #293a59)" />
                <line x1={layout.slopeRight} y1={layout.topPad} x2={layout.slopeRight} y2={layout.topPad + layout.plotHeight} stroke="var(--chart-grid, #293a59)" />
                <line x1={layout.deltaZeroX} y1={layout.topPad} x2={layout.deltaZeroX} y2={layout.topPad + layout.plotHeight} stroke="var(--chart-axis, #939fb6)" strokeDasharray="3 3" />
                <text x={layout.slopeLeft - 8} y={layout.topPad + 4} textAnchor="end" fontSize="10" fill="var(--chart-axis, #939fb6)">{formatStatNum(layout.maxVal, 2)}</text>
                <text x={layout.slopeLeft - 8} y={layout.topPad + layout.plotHeight} textAnchor="end" fontSize="10" fill="var(--chart-axis, #939fb6)">{formatStatNum(layout.minVal, 2)}</text>
                <text x={layout.deltaZeroX} y={layout.height - 6} textAnchor="middle" fontSize="10" fill="var(--chart-axis, #939fb6)">0</text>
                {layout.rows.map((r) => (
                    <g key={r.pairId} data-paired-row={r.pairId}>
                        <line x1={layout.slopeLeft} y1={r.yA} x2={layout.slopeRight} y2={r.yB} stroke={r.color} strokeWidth="2" opacity="0.85" />
                        <circle cx={layout.slopeLeft} cy={r.yA} r={3.5} fill={r.color} />
                        <circle cx={layout.slopeRight} cy={r.yB} r={3.5} fill={r.color} />
                        <text x={layout.deltaLeft - 8} y={r.deltaY + 4} textAnchor="end" fontSize="10" fill="var(--text-secondary, #a6b3ca)">{r.shortLabel}</text>
                        <line x1={layout.deltaZeroX} y1={r.deltaY} x2={r.xDelta} y2={r.deltaY} stroke={r.color} strokeWidth="3" />
                        <circle cx={r.xDelta} cy={r.deltaY} r={3.5} fill={r.color} />
                        <text x={layout.deltaRight + 8} y={r.deltaY + 4} fontSize="10" fill="var(--text-secondary, #a6b3ca)">{r.deltaText}</text>
                    </g>
                ))}
            </svg>
        </div>
    );
}

function buildInitialJobPairs(jobs: ProteinAdvancedStatsJobOption[], selectedJobIds: string[]): JobPairDraft[] {
    const preferred = selectedJobIds.length >= 2 ? selectedJobIds : jobs.map((j) => j.id);
    const jobIdA = preferred[0] ?? jobs[0]?.id ?? '';
    return [{ id: 'pair-draft-1', pairId: 'pair_1', jobIdA, jobIdB: preferred[1] ?? jobIdA }];
}

const renderFixedEffectRow = (row: Parameters<typeof buildFixedEffectCells>[0], idx: number) => {
    const c = buildFixedEffectCells(row, idx);
    return <tr key={`${c.term}-${idx}`}><td>{c.term}</td><td className="pas-num">{c.estimate}</td><td className="pas-num">{c.se}</td><td className="pas-num">{c.stat}</td><td className="pas-num">{c.p}</td><td className="pas-num">{c.ci}</td></tr>;
};

const renderOddsRatioRow = (row: Parameters<typeof buildOddsRatioCells>[0], idx: number) => {
    const c = buildOddsRatioCells(row, idx);
    return <tr key={`${c.feature}-${idx}`}><td>{c.feature}</td><td className="pas-num">{c.oddsRatio}</td><td className="pas-num">{c.ci}</td><td className="pas-num">{c.p}</td></tr>;
};

export function ProteinAdvancedStatsPanel({
    jobs, selectedJobIds, referenceJobId = null, defaultMetric = 'iptm', defaultExpanded = false,
}: ProteinAdvancedStatsPanelProps) {
    const bodyId = useId();
    const [expanded, setExpanded] = useState(defaultExpanded);
    const [activeTab, setActiveTab] = useState<WorkbenchTab>('ensemble');
    const [caps, setCaps] = useState<{ data: ProteinStatsCapabilitiesResponse | null; loading: boolean; error: string | null; checked: boolean }>({
        data: null, loading: false, error: null, checked: false,
    });

    const metricOptions = useMemo(() => {
        const known = PROTEIN_STATS_METRICS.map((m) => ({ value: m.value as string, label: m.label as string }));
        return defaultMetric && !known.some((m) => m.value === defaultMetric) ? [{ value: defaultMetric, label: defaultMetric }, ...known] : known;
    }, [defaultMetric]);
    const activeJobIds = useMemo(() => (selectedJobIds.length > 0 ? selectedJobIds : jobs.map((j) => j.id)), [jobs, selectedJobIds]);
    const jobById = useMemo(() => new Map(jobs.map((j) => [j.id, j])), [jobs]);

    const [ensembleMetric, setEnsembleMetric] = useState(defaultMetric || 'iptm');
    const [randomEffect, setRandomEffect] = useState<RandomEffectGrouping>('seed');
    const [ensembleRefJobId, setEnsembleRefJobId] = useState(referenceJobId || activeJobIds[0] || '');
    const [ensembleState, setEnsembleState] = useState<{ loading: boolean; error: string | null; result: EnsembleInferenceResponse | null }>({ loading: false, error: null, result: null });

    const [pairedMode, setPairedMode] = useState<PairedInputMode>('jobs');
    const [labelA, setLabelA] = useState('Apo');
    const [labelB, setLabelB] = useState('Holo');
    const [pairedMetric, setPairedMetric] = useState(defaultMetric || 'iptm');
    const [jobPairs, setJobPairs] = useState<JobPairDraft[]>(() => buildInitialJobPairs(jobs, selectedJobIds));
    const [numericPairsText, setNumericPairsText] = useState('');
    const [pairedState, setPairedState] = useState<{ loading: boolean; error: string | null; result: PairedCompareResponse | null }>({ loading: false, error: null, result: null });

    const [controlTags, setControlTags] = useState<Record<string, ControlTag>>({});
    const [calibrationMetrics, setCalibrationMetrics] = useState<string[]>(() => {
        const defaults = ['iptm', 'ptm', 'conf_score'];
        return defaultMetric && !defaults.includes(defaultMetric) ? [defaultMetric, ...defaults] : defaults;
    });
    const [enrichmentCategory, setEnrichmentCategory] = useState('');
    const [regressionMetric, setRegressionMetric] = useState(defaultMetric || 'iptm');
    const [topKFraction, setTopKFraction] = useState('0.2');
    const [assayRecordsText, setAssayRecordsText] = useState('');
    const [calState, setCalState] = useState<{ loading: boolean; error: string | null; result: CalibrationScreeningResponse | null }>({ loading: false, error: null, result: null });

    useEffect(() => {
        if (referenceJobId && activeJobIds.includes(referenceJobId)) setEnsembleRefJobId(referenceJobId);
        else if (!activeJobIds.includes(ensembleRefJobId)) setEnsembleRefJobId(activeJobIds[0] ?? '');
    }, [activeJobIds, ensembleRefJobId, referenceJobId]);

    useEffect(() => {
        if (activeJobIds.length === 0) return;
        setJobPairs((prev) => (prev.length === 1 && !prev[0].jobIdA && !prev[0].jobIdB ? buildInitialJobPairs(jobs, selectedJobIds) : prev));
    }, [activeJobIds.length, jobs, selectedJobIds]);

    const loadCapabilities = useCallback(async () => {
        setCaps((p) => ({ ...p, loading: true, error: null }));
        try {
            const data = await fetchProteinStatsCapabilities();
            setCaps({ data, loading: false, error: null, checked: true });
            if (data.stats_toolkit_status === 'ready') {
                setEnsembleState((p) => (p.result?.stats_toolkit_status === 'unavailable' ? { ...p, result: null } : p));
                setPairedState((p) => (p.result?.stats_toolkit_status === 'unavailable' ? { ...p, result: null } : p));
                setCalState((p) => (p.result?.stats_toolkit_status === 'unavailable' ? { ...p, result: null } : p));
            }
        } catch (err) {
            setCaps((p) => ({ ...p, loading: false, checked: true, error: err instanceof Error ? err.message : 'Failed to inspect Stats Toolkit capabilities.' }));
        }
    }, []);

    useEffect(() => { if (expanded && !caps.checked && !caps.loading) void loadCapabilities(); }, [expanded, caps.checked, caps.loading, loadCapabilities]);

    const activeResult = activeTab === 'ensemble' ? ensembleState.result : activeTab === 'paired' ? pairedState.result : calState.result;
    const isToolkitUnavailable = caps.data?.stats_toolkit_status === 'unavailable' || activeResult?.stats_toolkit_status === 'unavailable';
    const unavailableReason = (activeResult?.stats_toolkit_status === 'unavailable' ? activeResult.reason : null) || caps.data?.reason || null;
    const offlineLocked = caps.data?.stats_toolkit_status === 'unavailable';

    const calibrationJobs = useMemo(() => {
        if (selectedJobIds.length === 0) return jobs;
        const s = new Set(selectedJobIds);
        return [...jobs.filter((j) => s.has(j.id)), ...jobs.filter((j) => !s.has(j.id))];
    }, [jobs, selectedJobIds]);
    const positiveJobIds = useMemo(() => Object.entries(controlTags).filter(([, t]) => t === 'positive').map(([id]) => id), [controlTags]);
    const negativeJobIds = useMemo(() => Object.entries(controlTags).filter(([, t]) => t === 'negative').map(([id]) => id), [controlTags]);

    const handleRunEnsemble = async () => {
        if (activeJobIds.length === 0) { setEnsembleState((p) => ({ ...p, error: 'Select at least one job to run ensemble inference.' })); return; }
        setEnsembleState((p) => ({ ...p, loading: true, error: null }));
        try {
            const result = await runEnsembleInference({
                job_ids: activeJobIds, reference_job_id: ensembleRefJobId || activeJobIds[0] || null,
                metric: ensembleMetric, random_effect: randomEffect, n_bootstrap: 1000, n_permutations: 1000, alpha: 0.05,
            });
            setEnsembleState({ loading: false, error: null, result });
        } catch (err) {
            setEnsembleState((p) => ({ ...p, loading: false, error: err instanceof Error ? err.message : 'Ensemble inference request failed.' }));
        }
    };

    const handleRunPaired = async () => {
        let pairsPayload: PairedCompareInputPair[] = [];
        if (pairedMode === 'jobs') {
            const valid = jobPairs.filter((r) => r.jobIdA && r.jobIdB);
            if (valid.length === 0) { setPairedState((p) => ({ ...p, error: 'Add at least one Job A vs Job B pair before running.' })); return; }
            pairsPayload = valid.map((r, i) => ({ pair_id: r.pairId.trim() || `pair_${i + 1}`, job_id_a: r.jobIdA, job_id_b: r.jobIdB, value_a: null, value_b: null }));
        } else {
            const parsed = parsePastedNumericPairs(numericPairsText);
            if (parsed.error) { setPairedState((p) => ({ ...p, error: parsed.error })); return; }
            pairsPayload = parsed.pairs;
        }
        setPairedState((p) => ({ ...p, loading: true, error: null }));
        try {
            const result = await runPairedCompare({ label_a: labelA.trim() || 'Condition A', label_b: labelB.trim() || 'Condition B', metric: pairedMetric, pairs: pairsPayload, alpha: 0.05 });
            setPairedState({ loading: false, error: null, result });
        } catch (err) {
            setPairedState((p) => ({ ...p, loading: false, error: err instanceof Error ? err.message : 'Paired comparison request failed.' }));
        }
    };

    const handleRunCalibration = async () => {
        const parsed = parsePastedCalibrationRecords(assayRecordsText);
        if (parsed.error) { setCalState((p) => ({ ...p, error: parsed.error })); return; }
        if (positiveJobIds.length === 0 && negativeJobIds.length === 0 && parsed.records.length === 0) {
            setCalState((p) => ({ ...p, error: 'Tag positive/negative control jobs or paste labeled CSV/TSV assay records.' })); return;
        }
        if (calibrationMetrics.length === 0) { setCalState((p) => ({ ...p, error: 'Select at least one metric to evaluate.' })); return; }
        const topK = Number(topKFraction);
        setCalState((p) => ({ ...p, loading: true, error: null }));
        try {
            const result = await runCalibrationScreening({
                positive_job_ids: positiveJobIds, negative_job_ids: negativeJobIds,
                records: parsed.records.length > 0 ? parsed.records : undefined,
                metrics: calibrationMetrics, enrichment_category: enrichmentCategory.trim() || null,
                top_k_fraction: Number.isFinite(topK) && topK > 0 && topK <= 1 ? topK : 0.2,
                regression_metric: regressionMetric || null, alpha: 0.05,
            });
            setCalState({ loading: false, error: null, result });
        } catch (err) {
            setCalState((p) => ({ ...p, loading: false, error: err instanceof Error ? err.message : 'Control calibration request failed.' }));
        }
    };

    const ensembleRes = ensembleState.result;
    const pairedRes = pairedState.result;
    const calRes = calState.result;

    return (
        <section className="pas-panel" data-protein-advanced-stats-panel="true">
            <button type="button" className="pas-disclosure-btn" aria-expanded={expanded} aria-controls={bodyId} data-pas-disclosure="true" onClick={() => setExpanded((p) => !p)}>
                <span className="pas-disclosure-title-group">
                    <span className="pas-disclosure-title">Advanced Protein Statistics</span>
                    <span className="pas-disclosure-subtitle">Stats Toolkit · Mixed-Effects, Paired &amp; Calibration</span>
                </span>
                <span className="pas-disclosure-meta">
                    <span className="pas-pill">{activeJobIds.length} jobs</span>
                    {caps.data && <span className={`pas-pill pas-pill--${caps.data.stats_toolkit_status}`} data-pas-capabilities-status={caps.data.stats_toolkit_status}>{caps.data.stats_toolkit_status === 'ready' ? 'Stats Toolkit ready' : 'Stats Toolkit unavailable'}</span>}
                    <span className="pas-chevron">{expanded ? 'Hide ▴' : 'Open ▾'}</span>
                </span>
            </button>

            {expanded && (
                <div id={bodyId} className="pas-body">
                    {caps.error && (
                        <div className="pas-banner pas-banner--error" role="alert">
                            <div className="pas-banner-text"><span className="pas-banner-title">Could not check Stats Toolkit status</span><span className="pas-banner-detail">{caps.error}</span></div>
                            <button type="button" className="pas-btn pas-btn--sm" onClick={() => void loadCapabilities()}>Retry</button>
                        </div>
                    )}
                    {isToolkitUnavailable && (
                        <div className="pas-banner pas-banner--unavailable" role="status" data-stats-unavailable="true">
                            <div className="pas-banner-text"><span className="pas-banner-title">{UNAVAILABLE_NOTICE}</span>{unavailableReason && <span className="pas-banner-detail">{unavailableReason}</span>}</div>
                            <button type="button" className="pas-btn pas-btn--sm" disabled={caps.loading} onClick={() => void loadCapabilities()}>{caps.loading ? 'Checking…' : 'Recheck status'}</button>
                        </div>
                    )}

                    <div className="pas-tablist" role="tablist" aria-label="Advanced protein statistics workbenches">
                        {(['ensemble', 'paired', 'calibration'] as const).map((tab) => (
                            <button key={tab} type="button" role="tab" aria-selected={activeTab === tab} className={`pas-tab ${activeTab === tab ? 'pas-tab--active' : ''}`} onClick={() => setActiveTab(tab)}>
                                {tab === 'ensemble' ? 'Seed/Backbone Ensemble Inference' : tab === 'paired' ? 'Paired Comparison' : 'Control Calibration & Enrichment'}
                            </button>
                        ))}
                    </div>

                    {activeTab === 'ensemble' && (
                        <div className="pas-tabpanel" role="tabpanel" aria-label="Seed/Backbone Ensemble Inference">
                            <div className="pas-controls-row">
                                <label className="pas-field"><span className="pas-label">Metric</span><select aria-label="Ensemble metric" className="pas-select" value={ensembleMetric} onChange={(e) => setEnsembleMetric(e.target.value)}>{metricOptions.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}</select></label>
                                <label className="pas-field"><span className="pas-label">Random Effect</span><select aria-label="Random effect" className="pas-select" value={randomEffect} onChange={(e) => setRandomEffect(e.target.value as RandomEffectGrouping)}><option value="seed">Seed</option><option value="parent_design">Parent Design</option><option value="none">None</option></select></label>
                                <label className="pas-field pas-field--grow"><span className="pas-label">Reference Job</span><select aria-label="Reference job" className="pas-select" value={ensembleRefJobId} onChange={(e) => setEnsembleRefJobId(e.target.value)}>{activeJobIds.map((id) => <option key={id} value={id}>{jobById.get(id)?.name ?? id}</option>)}</select></label>
                                <button type="button" className="pas-btn pas-btn--primary" disabled={ensembleState.loading || offlineLocked || activeJobIds.length === 0} onClick={() => void handleRunEnsemble()}>{ensembleState.loading ? 'Running…' : 'Run Ensemble Inference'}</button>
                            </div>
                            {ensembleState.error && <div className="pas-banner pas-banner--error" role="alert"><span>{ensembleState.error}</span></div>}
                            {ensembleRes && ensembleRes.stats_toolkit_status !== 'unavailable' && (
                                <>
                                    <PartialBanner status={ensembleRes.stats_toolkit_status} reason={ensembleRes.reason} />
                                    <SectionCard title="Mixed-Effects Model & Variance Components" subtitle={`Metric: ${ensembleRes.metric} · Random effect: ${ensembleRes.random_effect}`} status={ensembleRes.mixed_effects?.status} statsRun={ensembleRes.mixed_effects?.stats_run} dataAttr={{ 'data-pas-mixed-effects-card': 'true' }}>
                                        {ensembleRes.mixed_effects?.status === 'completed' ? (
                                            <>
                                                <div className="pas-kpi-row">
                                                    <Kpi label="ICC" value={formatStatNum(ensembleRes.mixed_effects.icc, 3)} />
                                                    <Kpi label="Random Effect Var" value={formatStatNum(ensembleRes.mixed_effects.random_effect_variance, 4)} />
                                                    <Kpi label="Residual Var" value={formatStatNum(ensembleRes.mixed_effects.residual_variance, 4)} />
                                                </div>
                                                {ensembleRes.mixed_effects.fixed_effects.length > 0 && (
                                                    <div className="pas-table-wrap"><table className="pas-table"><thead><tr><th>Fixed Effect Term</th><th className="pas-num">Estimate</th><th className="pas-num">SE</th><th className="pas-num">Stat</th><th className="pas-num">p-value</th><th className="pas-num">95% CI</th></tr></thead><tbody>{ensembleRes.mixed_effects.fixed_effects.map(renderFixedEffectRow)}</tbody></table></div>
                                                )}
                                            </>
                                        ) : <p className="pas-empty">{ensembleRes.mixed_effects?.reason || `Mixed-effects model ${ensembleRes.mixed_effects?.status ?? 'unavailable'}.`}</p>}
                                    </SectionCard>
                                    <SectionCard title="Bootstrap 95% CI Across Groups" subtitle={`${ensembleRes.groups.length} groups evaluated by Stats Toolkit`} dataAttr={{ 'data-pas-bootstrap-card': 'true' }}>
                                        <BootstrapIntervalStripSvg groups={ensembleRes.groups} referenceJobId={ensembleRes.reference_job_id} metric={ensembleRes.metric} />
                                        {ensembleRes.groups.length > 0 && (
                                            <div className="pas-table-wrap"><table className="pas-table"><thead><tr><th>Group</th><th className="pas-num">n Obs</th><th className="pas-num">Clusters</th><th className="pas-num">Statistic</th><th className="pas-num">Estimate (95% CI)</th><th>Provenance</th></tr></thead><tbody>
                                                {ensembleRes.groups.map((g) => (
                                                    <tr key={g.job_id}>
                                                        <td>{g.job_name} {g.job_id === ensembleRes.reference_job_id && <span className="pas-pill pas-pill--accent">Ref</span>}</td>
                                                        <td className="pas-num">{g.n_observations}</td><td className="pas-num">{g.n_clusters}</td><td className="pas-num">{g.bootstrap_ci?.statistic ?? '—'}</td>
                                                        <td className="pas-num">{g.bootstrap_ci ? `${formatStatNum(g.bootstrap_ci.estimate, 3)} [${formatStatNum(g.bootstrap_ci.ci_low, 3)}, ${formatStatNum(g.bootstrap_ci.ci_high, 3)}]` : '—'}</td>
                                                        <td><StatsRunLink statsRun={g.bootstrap_ci?.stats_run} /></td>
                                                    </tr>
                                                ))}
                                            </tbody></table></div>
                                        )}
                                    </SectionCard>
                                    <SectionCard title="Pairwise vs Reference Distribution & Permutation Tests" subtitle={`Reference: ${jobById.get(ensembleRes.reference_job_id ?? '')?.name ?? ensembleRes.reference_job_id ?? '—'}`} dataAttr={{ 'data-pas-pairwise-card': 'true' }}>
                                        {ensembleRes.pairwise_vs_reference.length > 0 ? (
                                            <div className="pas-table-wrap"><table className="pas-table"><thead><tr><th>Group</th><th className="pas-num">Effect Diff</th><th className="pas-num">Permutation p</th><th className="pas-num">BH-FDR q</th><th className="pas-num">Wasserstein</th><th className="pas-num">KS Stat / p</th><th className="pas-num">JS Divergence</th><th>Provenance</th></tr></thead><tbody>
                                                {ensembleRes.pairwise_vs_reference.map((row) => (
                                                    <tr key={row.job_id}>
                                                        <td>{row.job_name}</td><td className="pas-num">{formatSignedStat(row.effect_diff, 3)}</td><td className="pas-num">{formatPVal(row.permutation_p)}</td><td className="pas-num">{formatPVal(row.permutation_fdr_q)}</td>
                                                        <td className="pas-num">{formatStatNum(row.wasserstein_distance, 4)}</td><td className="pas-num">{formatStatNum(row.ks_statistic, 3)} / {formatPVal(row.ks_p)}</td><td className="pas-num">{formatStatNum(row.js_divergence, 4)}</td>
                                                        <td>{row.stats_runs?.permutation?.run_id || row.stats_runs?.distribution?.run_id || row.stats_runs?.fdr?.run_id ? (
                                                            <div className="pas-link-group"><StatsRunLink statsRun={row.stats_runs?.permutation} label="Open in Stats (Perm)" /><StatsRunLink statsRun={row.stats_runs?.distribution} label="Open in Stats (Dist)" /><StatsRunLink statsRun={row.stats_runs?.fdr} label="Open in Stats (FDR)" /></div>
                                                        ) : '—'}</td>
                                                    </tr>
                                                ))}
                                            </tbody></table></div>
                                        ) : <p className="pas-empty">Select two or more jobs for pairwise comparisons vs reference.</p>}
                                    </SectionCard>
                                    <ToolsFooter tools={ensembleRes.tools_invoked} />
                                </>
                            )}
                        </div>
                    )}

                    {activeTab === 'paired' && (
                        <div className="pas-tabpanel" role="tabpanel" aria-label="Paired Comparison">
                            <div className="pas-controls-row">
                                <div className="pas-field"><span className="pas-label">Input Mode</span>
                                    <div className="pas-segmented" role="group" aria-label="Paired input mode">
                                        <button type="button" className={`pas-segmented-btn ${pairedMode === 'jobs' ? 'pas-segmented-btn--active' : ''}`} aria-pressed={pairedMode === 'jobs'} onClick={() => setPairedMode('jobs')}>Match Jobs</button>
                                        <button type="button" className={`pas-segmented-btn ${pairedMode === 'numeric' ? 'pas-segmented-btn--active' : ''}`} aria-pressed={pairedMode === 'numeric'} onClick={() => setPairedMode('numeric')}>Paste Numeric Pairs</button>
                                    </div>
                                </div>
                                <label className="pas-field"><span className="pas-label">Label A</span><input type="text" aria-label="Condition A label" className="pas-input" value={labelA} onChange={(e) => setLabelA(e.target.value)} /></label>
                                <label className="pas-field"><span className="pas-label">Label B</span><input type="text" aria-label="Condition B label" className="pas-input" value={labelB} onChange={(e) => setLabelB(e.target.value)} /></label>
                                <label className="pas-field"><span className="pas-label">Metric</span><select aria-label="Paired metric" className="pas-select" value={pairedMetric} onChange={(e) => setPairedMetric(e.target.value)}>{metricOptions.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}</select></label>
                                <button type="button" className="pas-btn pas-btn--primary" disabled={pairedState.loading || offlineLocked} onClick={() => void handleRunPaired()}>{pairedState.loading ? 'Running…' : 'Run Paired Comparison'}</button>
                            </div>
                            {pairedMode === 'jobs' ? (
                                <SectionCard title={`Job Pair Builder (${labelA} vs ${labelB})`} right={<button type="button" className="pas-btn pas-btn--sm" onClick={() => { const n = jobPairs.length + 1; const a = activeJobIds[0] ?? jobs[0]?.id ?? ''; setJobPairs((p) => [...p, { id: `pair-draft-${Date.now()}-${n}`, pairId: `pair_${n}`, jobIdA: a, jobIdB: activeJobIds[1] ?? jobs[1]?.id ?? a }]); }}>+ Add Pair</button>}>
                                    <div className="pas-pair-builder">
                                        {jobPairs.map((pair, idx) => (
                                            <div key={pair.id} className="pas-pair-row">
                                                <input type="text" aria-label={`Pair ${idx + 1} ID`} className="pas-input" value={pair.pairId} placeholder="Pair ID" onChange={(e) => setJobPairs((p) => p.map((r) => (r.id === pair.id ? { ...r, pairId: e.target.value } : r)))} />
                                                <select aria-label={`Pair ${idx + 1} Job A`} className="pas-select" value={pair.jobIdA} onChange={(e) => setJobPairs((p) => p.map((r) => (r.id === pair.id ? { ...r, jobIdA: e.target.value } : r)))}><option value="">Select Job A…</option>{jobs.map((j) => <option key={j.id} value={j.id}>{j.name}</option>)}</select>
                                                <select aria-label={`Pair ${idx + 1} Job B`} className="pas-select" value={pair.jobIdB} onChange={(e) => setJobPairs((p) => p.map((r) => (r.id === pair.id ? { ...r, jobIdB: e.target.value } : r)))}><option value="">Select Job B…</option>{jobs.map((j) => <option key={j.id} value={j.id}>{j.name}</option>)}</select>
                                                <button type="button" className="pas-btn pas-btn--sm" disabled={jobPairs.length <= 1} onClick={() => setJobPairs((p) => (p.length > 1 ? p.filter((r) => r.id !== pair.id) : p))}>Remove</button>
                                            </div>
                                        ))}
                                    </div>
                                </SectionCard>
                            ) : (
                                <SectionCard title="Paste Two-Column Numeric Pairs" subtitle="One pair per line: value_a, value_b or pair_id, value_a, value_b">
                                    <textarea aria-label="Paste paired numeric values" className="pas-textarea" placeholder="Ba, 0.72, 0.87\nBb, 0.65, 0.81" value={numericPairsText} onChange={(e) => setNumericPairsText(e.target.value)} />
                                </SectionCard>
                            )}
                            {pairedState.error && <div className="pas-banner pas-banner--error" role="alert"><span>{pairedState.error}</span></div>}
                            {pairedRes && pairedRes.stats_toolkit_status !== 'unavailable' && (
                                <>
                                    <PartialBanner status={pairedRes.stats_toolkit_status} reason={pairedRes.reason} />
                                    <div className="pas-card-grid">
                                        <SectionCard title="Wilcoxon Signed-Rank" statsRun={pairedRes.wilcoxon?.stats_run} dataAttr={{ 'data-pas-wilcoxon-card': 'true' }}>
                                            <div className="pas-kpi-row"><Kpi label="W Statistic" value={formatStatNum(pairedRes.wilcoxon?.statistic, 3)} /><Kpi label="p-value" value={formatPVal(pairedRes.wilcoxon?.p_value)} /></div>
                                        </SectionCard>
                                        <SectionCard title="Paired t-Test" statsRun={pairedRes.paired_t?.stats_run} dataAttr={{ 'data-pas-paired-t-card': 'true' }}>
                                            <div className="pas-kpi-row"><Kpi label="t Statistic" value={formatStatNum(pairedRes.paired_t?.statistic, 3)} /><Kpi label="p-value" value={formatPVal(pairedRes.paired_t?.p_value)} /><Kpi label="95% CI" value={`[${formatStatNum(pairedRes.paired_t?.ci_low, 3)}, ${formatStatNum(pairedRes.paired_t?.ci_high, 3)}]`} /></div>
                                        </SectionCard>
                                        <SectionCard title="Bootstrap Delta CI" statsRun={pairedRes.delta_bootstrap_ci?.stats_run} dataAttr={{ 'data-pas-delta-ci-card': 'true' }}>
                                            <div className="pas-kpi-row"><Kpi label={`Estimate (n=${pairedRes.n_pairs})`} value={formatSignedStat(pairedRes.delta_bootstrap_ci?.estimate, 3)} /><Kpi label="95% CI" value={`[${formatSignedStat(pairedRes.delta_bootstrap_ci?.ci_low, 3)}, ${formatSignedStat(pairedRes.delta_bootstrap_ci?.ci_high, 3)}]`} /></div>
                                        </SectionCard>
                                    </div>
                                    <SectionCard title="Paired Slope & Delta Chart" subtitle={`${pairedRes.label_a} vs ${pairedRes.label_b} · ${pairedRes.metric} (${pairedRes.n_pairs} pairs)`}>
                                        <PairedSlopeDeltaSvg pairs={pairedRes.pairs} labelA={pairedRes.label_a} labelB={pairedRes.label_b} />
                                        {pairedRes.pairs.length > 0 && (
                                            <div className="pas-table-wrap"><table className="pas-table"><thead><tr><th>Pair</th><th className="pas-num">{pairedRes.label_a}</th><th className="pas-num">{pairedRes.label_b}</th><th className="pas-num">Delta</th></tr></thead><tbody>
                                                {pairedRes.pairs.map((p) => <tr key={p.pair_id}><td>{p.pair_id}</td><td className="pas-num">{formatStatNum(p.value_a, 3)}</td><td className="pas-num">{formatStatNum(p.value_b, 3)}</td><td className="pas-num">{formatSignedStat(p.delta, 3)}</td></tr>)}
                                            </tbody></table></div>
                                        )}
                                    </SectionCard>
                                    <ToolsFooter tools={pairedRes.tools_invoked} />
                                </>
                            )}
                        </div>
                    )}

                    {activeTab === 'calibration' && (
                        <div className="pas-tabpanel" role="tabpanel" aria-label="Control Calibration & Enrichment">
                            <SectionCard title="Tag Control Jobs" subtitle="Mark jobs as Known Positive or Negative Control" right={<><span className="pas-pill pas-pill--ready">Pos: {positiveJobIds.length}</span><span className="pas-pill pas-pill--unavailable">Neg: {negativeJobIds.length}</span></>}>
                                {calibrationJobs.length > 0 ? (
                                    <div className="pas-control-tagger">
                                        {calibrationJobs.map((job) => {
                                            const tag = controlTags[job.id] ?? 'none';
                                            return (
                                                <div key={job.id} className="pas-control-row">
                                                    <span>{job.name}{typeof job.design_count === 'number' ? ` (${job.design_count} designs)` : ''}</span>
                                                    <div className="pas-control-checks">
                                                        <label className="pas-check-label"><input type="checkbox" aria-label={`Tag ${job.name} as Known Positive`} checked={tag === 'positive'} onChange={() => setControlTags((p) => ({ ...p, [job.id]: p[job.id] === 'positive' ? 'none' : 'positive' }))} /><span>Known Positive</span></label>
                                                        <label className="pas-check-label"><input type="checkbox" aria-label={`Tag ${job.name} as Negative Control`} checked={tag === 'negative'} onChange={() => setControlTags((p) => ({ ...p, [job.id]: p[job.id] === 'negative' ? 'none' : 'negative' }))} /><span>Negative Control</span></label>
                                                    </div>
                                                </div>
                                            );
                                        })}
                                    </div>
                                ) : <p className="pas-empty">No jobs available to tag; paste labeled CSV/TSV records below.</p>}
                            </SectionCard>
                            <div className="pas-controls-row">
                                <div className="pas-field pas-field--grow"><span className="pas-label">Metrics to Rank</span>
                                    <div className="pas-metric-chips">{metricOptions.map((o) => <label key={o.value} className="pas-metric-chip"><input type="checkbox" checked={calibrationMetrics.includes(o.value)} onChange={() => setCalibrationMetrics((p) => (p.includes(o.value) ? p.filter((x) => x !== o.value) : [...p, o.value]))} /><span>{o.label}</span></label>)}</div>
                                </div>
                                <label className="pas-field"><span className="pas-label">Enrichment Category (optional)</span><input type="text" aria-label="Enrichment category" className="pas-input" placeholder="e.g. scaffold_A" value={enrichmentCategory} onChange={(e) => setEnrichmentCategory(e.target.value)} /></label>
                                <label className="pas-field"><span className="pas-label">Regression Metric</span><select aria-label="Regression metric" className="pas-select" value={regressionMetric} onChange={(e) => setRegressionMetric(e.target.value)}>{metricOptions.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}</select></label>
                                <label className="pas-field"><span className="pas-label">Top-K Fraction</span><input type="number" min="0.05" max="1" step="0.05" aria-label="Top-K fraction" className="pas-input" value={topKFraction} onChange={(e) => setTopKFraction(e.target.value)} /></label>
                                <button type="button" className="pas-btn pas-btn--primary" disabled={calState.loading || offlineLocked} onClick={() => void handleRunCalibration()}>{calState.loading ? 'Running…' : 'Run Control Calibration'}</button>
                            </div>
                            <SectionCard title="Optional Assay CSV/TSV Records" subtitle="Columns: record_id,label_positive,assay_value,category,iptm,ptm">
                                <textarea aria-label="Paste CSV/TSV assay values" className="pas-textarea" placeholder="record_id,label_positive,assay_value,category,iptm,ptm\nr1,true,1.8,scaffold_A,0.88,0.84" value={assayRecordsText} onChange={(e) => setAssayRecordsText(e.target.value)} />
                            </SectionCard>
                            {calState.error && <div className="pas-banner pas-banner--error" role="alert"><span>{calState.error}</span></div>}
                            {calRes && calRes.stats_toolkit_status !== 'unavailable' && (
                                <>
                                    <PartialBanner status={calRes.stats_toolkit_status} reason={calRes.reason} />
                                    <div className="pas-kpi-row"><Kpi label="Total Records" value={calRes.n_total} /><Kpi label="Known Positives" value={calRes.n_positive} /><Kpi label="Negative Controls" value={calRes.n_negative} /></div>
                                    <SectionCard title="Classification & Cutoff Leaderboard" subtitle="ROC-AUC (DeLong 95% CI), PR-AUC, and Youden J optimal cutoff" dataAttr={{ 'data-pas-calibration-leaderboard': 'true' }}>
                                        {calRes.classification_leaderboard.length > 0 ? (
                                            <div className="pas-table-wrap"><table className="pas-table"><thead><tr><th>Metric</th><th className="pas-num">ROC-AUC (DeLong 95% CI)</th><th className="pas-num">PR-AUC</th><th className="pas-num">Youden J</th><th className="pas-num">Optimal Cutoff</th><th>Enrichment Factors</th><th>Provenance</th></tr></thead><tbody>
                                                {calRes.classification_leaderboard.map((row) => {
                                                    const ef = Object.entries(row.enrichment_factors ?? {}).filter(([, v]) => typeof v === 'number' && Number.isFinite(v));
                                                    return (
                                                        <tr key={row.metric}>
                                                            <td>{row.metric}</td><td className="pas-num">{formatStatNum(row.roc_auc, 3)} [{formatStatNum(row.roc_auc_ci_low, 3)}, {formatStatNum(row.roc_auc_ci_high, 3)}]</td>
                                                            <td className="pas-num">{formatStatNum(row.pr_auc, 3)}</td><td className="pas-num">{formatStatNum(row.youden_j, 3)}</td><td className="pas-num">{formatStatNum(row.optimal_threshold, 3)}</td>
                                                            <td>{ef.length > 0 ? <div className="pas-link-group">{ef.map(([k, v]) => <span key={k} className="pas-pill">{k}: {formatStatNum(v, 2)}x</span>)}</div> : '—'}</td>
                                                            <td><StatsRunLink statsRun={row.stats_run} /></td>
                                                        </tr>
                                                    );
                                                })}
                                            </tbody></table></div>
                                        ) : <p className="pas-empty">No classification metrics returned.</p>}
                                    </SectionCard>
                                    <div className="pas-card-grid">
                                        <SectionCard title="Hypergeometric Enrichment" status={calRes.enrichment?.status} statsRun={calRes.enrichment?.stats_run} dataAttr={{ 'data-pas-enrichment-card': 'true' }}>
                                            {calRes.enrichment?.status === 'completed' ? (
                                                <div className="pas-kpi-row"><Kpi label="Category" value={calRes.enrichment.category ?? '—'} /><Kpi label="Fold Enrichment" value={`${formatStatNum(calRes.enrichment.fold_enrichment, 2)}x`} /><Kpi label="p-value" value={formatPVal(calRes.enrichment.p_value)} /></div>
                                            ) : <p className="pas-empty">{calRes.enrichment?.reason || `Enrichment ${calRes.enrichment?.status ?? 'skipped'}.`}</p>}
                                        </SectionCard>
                                        <SectionCard title="Logistic Regression Odds Ratios" status={calRes.logistic_regression?.status} statsRun={calRes.logistic_regression?.stats_run} dataAttr={{ 'data-pas-logistic-card': 'true' }}>
                                            {calRes.logistic_regression?.status === 'completed' && calRes.logistic_regression.odds_ratios.length > 0 ? (
                                                <div className="pas-table-wrap"><table className="pas-table"><thead><tr><th>Feature</th><th className="pas-num">Odds Ratio</th><th className="pas-num">95% CI</th><th className="pas-num">p-value</th></tr></thead><tbody>{calRes.logistic_regression.odds_ratios.map(renderOddsRatioRow)}</tbody></table></div>
                                            ) : <p className="pas-empty">{calRes.logistic_regression?.reason || `Logistic regression ${calRes.logistic_regression?.status ?? 'skipped'}.`}</p>}
                                        </SectionCard>
                                        <SectionCard title="Robust Linear Regression" status={calRes.robust_linear?.status} statsRun={calRes.robust_linear?.stats_run} dataAttr={{ 'data-pas-robust-linear-card': 'true' }}>
                                            {calRes.robust_linear?.status === 'completed' ? (
                                                <div className="pas-kpi-row"><Kpi label="Metric" value={calRes.robust_linear.metric ?? '—'} /><Kpi label="Slope" value={formatStatNum(calRes.robust_linear.slope, 4)} /><Kpi label="Intercept" value={formatStatNum(calRes.robust_linear.intercept, 4)} /></div>
                                            ) : <p className="pas-empty">{calRes.robust_linear?.reason || `Robust linear regression ${calRes.robust_linear?.status ?? 'skipped'}.`}</p>}
                                        </SectionCard>
                                    </div>
                                    <ToolsFooter tools={calRes.tools_invoked} />
                                </>
                            )}
                        </div>
                    )}
                </div>
            )}
        </section>
    );
}
