import { mountedApplicationBase } from '../../lib/sourceResultReturn';
import { resolveApiResourceUrl } from '../../runtime/tailnetEnvironment';

export const PROTEIN_STATS_API_PREFIX = '/api/analytics/protein-stats';

export const PROTEIN_STATS_METRICS = [
    { value: 'ipsae', label: 'ipSAE', lowerIsBetter: false },
    { value: 'ipsae_min', label: 'ipSAE (min)', lowerIsBetter: false },
    { value: 'ipsae_target_to_binder', label: 'ipSAE (target→binder)', lowerIsBetter: false },
    { value: 'ipsae_binder_to_target', label: 'ipSAE (binder→target)', lowerIsBetter: false },
    { value: 'pair_iptm_AB', label: 'pair ipTM (A↔B)', lowerIsBetter: false },
    { value: 'iptm', label: 'ipTM', lowerIsBetter: false },
    { value: 'ptm', label: 'pTM', lowerIsBetter: false },
    { value: 'pdockq', label: 'pDockQ', lowerIsBetter: false },
    { value: 'pdockq2', label: 'pDockQ2', lowerIsBetter: false },
    { value: 'lis', label: 'LIS', lowerIsBetter: false },
    { value: 'ranking_score', label: 'Ranking Score', lowerIsBetter: false },
    { value: 'buried_sasa', label: 'Buried SASA (Å²)', lowerIsBetter: false },
    { value: 'interface_ddg', label: 'Interface ΔΔG (↓)', lowerIsBetter: true },
    { value: 'conf_score', label: 'Confidence Score', lowerIsBetter: false },
    { value: 'complex_ipde', label: 'complex ipDE / gPDE (↓)', lowerIsBetter: true },
    { value: 'score', label: 'Score', lowerIsBetter: false },
    { value: 'plddt', label: 'pLDDT', lowerIsBetter: false },
    { value: 'rmsd', label: 'RMSD (↓)', lowerIsBetter: true },
    { value: 'pae', label: 'PAE (↓)', lowerIsBetter: true },
] as const;

export type ProteinStatsMetric = (typeof PROTEIN_STATS_METRICS)[number]['value'];
export type RandomEffectGrouping = 'seed' | 'parent_design' | 'none';
export type StatsToolkitStatus = 'ready' | 'partial' | 'unavailable';
export type CapabilitiesStatus = 'ready' | 'unavailable';
export type SectionExecutionStatus = 'completed' | 'skipped' | 'unavailable';

export interface ProteinStatsRunRef {
    run_id?: string | null;
    workspace_id?: string | null;
    tool_id?: string | null;
    method_version?: string | null;
    status?: string | null;
}

export interface ProteinStatsCapabilitiesResponse {
    stats_toolkit_status: CapabilitiesStatus;
    reason: string | null;
    available_tools: string[];
    missing_tools: string[];
}

export interface EnsembleInferenceRequest {
    job_ids: string[];
    reference_job_id?: string | null;
    metric: string;
    random_effect: RandomEffectGrouping;
    n_bootstrap?: number;
    n_permutations?: number;
    alpha?: number;
}

export interface BootstrapCiResult {
    estimate: number | null;
    ci_low: number | null;
    ci_high: number | null;
    statistic?: string | null;
    stats_run?: ProteinStatsRunRef | null;
}

export interface EnsembleGroupSummary {
    job_id: string;
    job_name: string;
    n_observations: number;
    n_clusters: number;
    bootstrap_ci?: BootstrapCiResult | null;
}

export interface MixedEffectsFixedEffectRow {
    term?: string;
    name?: string;
    predictor?: string;
    parameter?: string;
    estimate?: number | null;
    coefficient?: number | null;
    beta?: number | null;
    std_error?: number | null;
    se?: number | null;
    t_value?: number | null;
    z_value?: number | null;
    statistic?: number | null;
    p_value?: number | null;
    ci_low?: number | null;
    ci_high?: number | null;
    [key: string]: unknown;
}

export interface MixedEffectsResult {
    status: SectionExecutionStatus;
    reason?: string | null;
    fixed_effects: MixedEffectsFixedEffectRow[];
    random_effect_variance: number | null;
    residual_variance: number | null;
    icc: number | null;
    raw_result?: Record<string, unknown> | null;
    stats_run?: ProteinStatsRunRef | null;
}

export interface PairwiseVsReferenceStatsRuns {
    permutation?: ProteinStatsRunRef | null;
    distribution?: ProteinStatsRunRef | null;
    fdr?: ProteinStatsRunRef | null;
    [key: string]: ProteinStatsRunRef | null | undefined;
}

export interface PairwiseVsReferenceRow {
    job_id: string;
    job_name: string;
    permutation_p: number | null;
    permutation_fdr_q: number | null;
    effect_diff: number | null;
    wasserstein_distance: number | null;
    ks_statistic: number | null;
    ks_p: number | null;
    js_divergence: number | null;
    stats_runs?: PairwiseVsReferenceStatsRuns | null;
}

export interface EnsembleInferenceResponse {
    stats_toolkit_status: StatsToolkitStatus;
    reason: string | null;
    metric: string;
    reference_job_id: string | null;
    random_effect: RandomEffectGrouping | string;
    groups: EnsembleGroupSummary[];
    mixed_effects: MixedEffectsResult | null;
    pairwise_vs_reference: PairwiseVsReferenceRow[];
    tools_invoked: string[];
}

export interface PairedCompareInputPair {
    pair_id: string;
    job_id_a?: string | null;
    job_id_b?: string | null;
    value_a?: number | null;
    value_b?: number | null;
}

export interface PairedCompareRequest {
    label_a: string;
    label_b: string;
    metric: string;
    pairs: PairedCompareInputPair[];
    alpha?: number;
}

export interface PairedCompareOutputPair {
    pair_id: string;
    value_a: number;
    value_b: number;
    delta: number;
}

export interface WilcoxonResult {
    statistic: number | null;
    p_value: number | null;
    raw_result?: Record<string, unknown> | null;
    stats_run?: ProteinStatsRunRef | null;
}

export interface PairedTResult {
    statistic: number | null;
    p_value: number | null;
    ci_low: number | null;
    ci_high: number | null;
    raw_result?: Record<string, unknown> | null;
    stats_run?: ProteinStatsRunRef | null;
}

export interface PairedCompareResponse {
    stats_toolkit_status: StatsToolkitStatus;
    reason: string | null;
    label_a: string;
    label_b: string;
    metric: string;
    n_pairs: number;
    pairs: PairedCompareOutputPair[];
    wilcoxon: WilcoxonResult | null;
    paired_t: PairedTResult | null;
    delta_bootstrap_ci: BootstrapCiResult | null;
    tools_invoked: string[];
}

export interface CalibrationRecordInput {
    record_id: string;
    label_positive: boolean;
    assay_value?: number | null;
    category?: string | null;
    metrics: Record<string, number>;
}

export interface CalibrationScreeningRequest {
    positive_job_ids?: string[];
    negative_job_ids?: string[];
    records?: CalibrationRecordInput[];
    metrics: string[];
    enrichment_category?: string | null;
    top_k_fraction?: number;
    regression_metric?: string | null;
    exclude_groups?: string[];
    aggregation_unit?: 'design_sample' | 'job_median' | 'seed_mean';
    alpha?: number;
}

export interface ClassificationLeaderboardRow {
    metric: string;
    roc_auc: number | null;
    roc_auc_ci_low: number | null;
    roc_auc_ci_high: number | null;
    pr_auc: number | null;
    youden_j: number | null;
    optimal_threshold: number | null;
    enrichment_factors?: Record<string, number | null> | null;
    inverted_for_roc?: boolean;
    roc_curve?: Array<{ fpr: number; tpr: number; threshold?: number }>;
    pr_curve?: Array<{ recall: number; precision: number; threshold?: number }>;
    raw_result?: Record<string, unknown> | null;
    stats_run?: ProteinStatsRunRef | null;
}

export interface HypergeometricEnrichmentResult {
    status: SectionExecutionStatus;
    reason?: string | null;
    category: string | null;
    p_value: number | null;
    fold_enrichment: number | null;
    raw_result?: Record<string, unknown> | null;
    stats_run?: ProteinStatsRunRef | null;
}

export interface LogisticOddsRatioRow {
    feature?: string;
    term?: string;
    name?: string;
    predictor?: string;
    odds_ratio?: number | null;
    or?: number | null;
    estimate?: number | null;
    ci_low?: number | null;
    ci_high?: number | null;
    p_value?: number | null;
    [key: string]: unknown;
}

export interface LogisticRegressionResult {
    status: SectionExecutionStatus;
    reason?: string | null;
    odds_ratios: LogisticOddsRatioRow[];
    raw_result?: Record<string, unknown> | null;
    stats_run?: ProteinStatsRunRef | null;
}

export interface RobustLinearResult {
    status: SectionExecutionStatus;
    reason?: string | null;
    metric: string | null;
    slope: number | null;
    intercept: number | null;
    raw_result?: Record<string, unknown> | null;
    stats_run?: ProteinStatsRunRef | null;
}

export interface CalibrationScreeningResponse {
    analysis_run_id?: string | null;
    cache_hit?: boolean;
    stats_toolkit_status: StatsToolkitStatus;
    reason: string | null;
    n_total: number;
    n_positive: number;
    n_negative: number;
    aggregation_unit?: 'design_sample' | 'job_median' | 'seed_mean';
    excluded_groups?: string[];
    roc_overlay_stats_run?: ProteinStatsRunRef | null;
    classification_leaderboard: ClassificationLeaderboardRow[];
    enrichment: HypergeometricEnrichmentResult | null;
    logistic_regression: LogisticRegressionResult | null;
    robust_linear: RobustLinearResult | null;
    tools_invoked: string[];
}

export interface ProteinStatsRequestOptions {
    signal?: AbortSignal;
    fetchImpl?: typeof fetch;
}

/** Builds BMS mount-relative /stats?run_id=... deep-links consumed by StatsToolkitLauncher. */
export function buildStatsToolkitRunUrl(runId?: string | null): string | null {
    const trimmed = typeof runId === 'string' ? runId.trim() : '';
    if (!trimmed) return null;
    const base = mountedApplicationBase();
    const normalizedBase = base.endsWith('/') ? base : `${base}/`;
    return `${normalizedBase}stats?run_id=${encodeURIComponent(trimmed)}`;
}

export function formatStatNum(value: number | null | undefined, digits = 3): string {
    return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : '—';
}

export function formatSignedStat(value: number | null | undefined, digits = 3): string {
    return typeof value === 'number' && Number.isFinite(value) ? `${value > 0 ? '+' : ''}${value.toFixed(digits)}` : '—';
}

export function formatPVal(value: number | null | undefined): string {
    if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
    return value > 0 && value < 0.0001 ? value.toExponential(2) : value.toFixed(4);
}

export function readFiniteNumber(...candidates: Array<unknown>): number | null {
    for (const c of candidates) if (typeof c === 'number' && Number.isFinite(c)) return c;
    return null;
}

export function readNonEmptyString(fallback: string, ...candidates: Array<unknown>): string {
    for (const c of candidates) if (typeof c === 'string' && c.trim()) return c.trim();
    return fallback;
}

export function formatCiBounds(low: number | null | undefined, high: number | null | undefined, digits = 3): string {
    const lo = readFiniteNumber(low), hi = readFiniteNumber(high);
    return lo !== null && hi !== null ? `[${formatStatNum(lo, digits)}, ${formatStatNum(hi, digits)}]` : '—';
}

export function buildFixedEffectCells(row: MixedEffectsFixedEffectRow, idx: number) {
    return {
        term: readNonEmptyString(`term_${idx + 1}`, row.term, row.name, row.predictor, row.parameter),
        estimate: formatStatNum(readFiniteNumber(row.estimate, row.coefficient, row.beta), 4),
        se: formatStatNum(readFiniteNumber(row.std_error, row.se), 4),
        stat: formatStatNum(readFiniteNumber(row.t_value, row.z_value, row.statistic), 3),
        p: formatPVal(readFiniteNumber(row.p_value)),
        ci: formatCiBounds(row.ci_low, row.ci_high, 3),
    };
}

export function buildOddsRatioCells(row: LogisticOddsRatioRow, idx: number) {
    return {
        feature: readNonEmptyString(`feature_${idx + 1}`, row.feature, row.term, row.name, row.predictor),
        oddsRatio: formatStatNum(readFiniteNumber(row.odds_ratio, row.or, row.estimate), 3),
        ci: formatCiBounds(row.ci_low, row.ci_high, 3),
        p: formatPVal(readFiniteNumber(row.p_value)),
    };
}

export function parsePastedNumericPairs(raw: string): { pairs: PairedCompareInputPair[]; error: string | null } {
    const lines = raw.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    if (lines.length === 0) return { pairs: [], error: 'Enter at least one paired numeric row (two columns: value_a, value_b).' };
    const pairs: PairedCompareInputPair[] = [];
    for (let i = 0; i < lines.length; i += 1) {
        const parts = lines[i].split(/[\t,;\s]+/).filter(Boolean);
        if (parts.length < 2) return { pairs: [], error: `Line ${i + 1} needs at least two numeric columns (got ${parts.length}).` };
        const hasLabel = parts.length >= 3 && Number.isNaN(Number(parts[0]));
        const valA = Number(hasLabel ? parts[1] : parts[0]);
        const valB = Number(hasLabel ? parts[2] : parts[1]);
        if (!Number.isFinite(valA) || !Number.isFinite(valB)) {
            if (i === 0) continue;
            return { pairs: [], error: `Line ${i + 1} contains a non-numeric value.` };
        }
        pairs.push({ pair_id: hasLabel ? parts[0] : `pair_${pairs.length + 1}`, job_id_a: null, job_id_b: null, value_a: valA, value_b: valB });
    }
    return pairs.length === 0 ? { pairs: [], error: 'No valid numeric pairs were found.' } : { pairs, error: null };
}

function parseBooleanCell(raw: string): boolean | null {
    const n = raw.trim().toLowerCase();
    if (['1', 'true', 't', 'yes', 'y', 'pos', 'positive'].includes(n)) return true;
    if (['0', 'false', 'f', 'no', 'n', 'neg', 'negative'].includes(n)) return false;
    return null;
}

export function parsePastedCalibrationRecords(raw: string): { records: CalibrationRecordInput[]; error: string | null } {
    const lines = raw.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    if (lines.length === 0) return { records: [], error: null };
    const delimiter = lines[0].includes('\t') ? '\t' : ',';
    const headers = lines[0].split(delimiter).map((c) => c.trim());
    if (lines.length < 2) return { records: [], error: 'Pasted CSV/TSV needs a header row plus at least one data row.' };
    const lower = headers.map((h) => h.toLowerCase());
    const idIdx = lower.findIndex((h) => h === 'record_id' || h === 'id' || h === 'name');
    const labelIdx = lower.findIndex((h) => h === 'label_positive' || h === 'positive' || h === 'label');
    const assayIdx = lower.findIndex((h) => h === 'assay_value' || h === 'assay');
    const catIdx = lower.findIndex((h) => h === 'category' || h === 'group' || h === 'scaffold');
    if (labelIdx === -1) return { records: [], error: 'CSV/TSV header must include a label_positive (or label/positive) column.' };
    const reserved = new Set([idIdx, labelIdx, assayIdx, catIdx].filter((idx) => idx >= 0));
    const records: CalibrationRecordInput[] = [];
    for (let r = 1; r < lines.length; r += 1) {
        const cells = lines[r].split(delimiter).map((c) => c.trim());
        const labelVal = parseBooleanCell(cells[labelIdx] ?? '');
        if (labelVal === null) return { records: [], error: `Row ${r + 1} has invalid label_positive value "${cells[labelIdx] ?? ''}".` };
        const assayRaw = assayIdx >= 0 ? (cells[assayIdx] ?? '') : '';
        const assayParsed = assayRaw === '' ? null : Number(assayRaw);
        if (assayRaw !== '' && !Number.isFinite(assayParsed)) return { records: [], error: `Row ${r + 1} has non-numeric assay_value "${assayRaw}".` };
        const metrics: Record<string, number> = {};
        for (let c = 0; c < headers.length; c += 1) {
            if (reserved.has(c) || !cells[c]) continue;
            const num = Number(cells[c]);
            if (Number.isFinite(num)) metrics[headers[c]] = num;
        }
        records.push({
            record_id: idIdx >= 0 && cells[idIdx] ? cells[idIdx] : `rec_${r}`,
            label_positive: labelVal,
            assay_value: assayParsed,
            category: catIdx >= 0 && cells[catIdx] ? cells[catIdx] : null,
            metrics,
        });
    }
    return { records, error: null };
}

export function computeBootstrapStripLayout(groups: EnsembleGroupSummary[], referenceJobId: string | null) {
    const plotted = groups.filter((g) => g.bootstrap_ci && typeof g.bootstrap_ci.estimate === 'number' && Number.isFinite(g.bootstrap_ci.estimate));
    if (plotted.length === 0) return null;
    const bounds = plotted.flatMap((g) => [g.bootstrap_ci?.ci_low, g.bootstrap_ci?.estimate, g.bootstrap_ci?.ci_high]).filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
    let minVal = Math.min(...bounds), maxVal = Math.max(...bounds);
    if (minVal === maxVal) { const pad = minVal === 0 ? 0.5 : Math.abs(minVal) * 0.1; minVal -= pad; maxVal += pad; }
    const width = 620, plotLeft = 175, plotRight = 475, rowHeight = 32, topPad = 18, bottomPad = 26;
    const height = topPad + plotted.length * rowHeight + bottomPad;
    const scaleX = (v: number) => plotLeft + ((v - minVal) / (maxVal - minVal)) * (plotRight - plotLeft);
    return {
        width, height, topPad, bottomPad, plotRight,
        ticks: [minVal, (minVal + maxVal) / 2, maxVal].map((value) => ({ value, x: scaleX(value) })),
        rows: plotted.map((g, i) => {
            const ci = g.bootstrap_ci!;
            const xEst = scaleX(ci.estimate!);
            const isRef = referenceJobId !== null && g.job_id === referenceJobId;
            return {
                jobId: g.job_id, y: topPad + i * rowHeight + rowHeight / 2, isRef, xEst,
                label: `${g.job_name.slice(0, 18)}${isRef ? ' (Ref)' : ''}`,
                xLow: typeof ci.ci_low === 'number' && Number.isFinite(ci.ci_low) ? scaleX(ci.ci_low) : xEst,
                xHigh: typeof ci.ci_high === 'number' && Number.isFinite(ci.ci_high) ? scaleX(ci.ci_high) : xEst,
                stroke: isRef ? 'var(--accent-secondary, #b28cff)' : 'var(--accent-primary, #83a7ff)',
                text: `${formatStatNum(ci.estimate, 3)} [${formatStatNum(ci.ci_low, 2)}, ${formatStatNum(ci.ci_high, 2)}]`,
            };
        }),
    };
}

export function computePairedSlopeLayout(pairs: PairedCompareOutputPair[]) {
    if (pairs.length === 0) return null;
    const values = pairs.flatMap((p) => [p.value_a, p.value_b]).filter(Number.isFinite);
    let minVal = Math.min(...values), maxVal = Math.max(...values);
    if (minVal === maxVal) { minVal -= 0.5; maxVal += 0.5; }
    const maxAbsDelta = Math.max(0.01, ...pairs.map((p) => Math.abs(p.delta)).filter(Number.isFinite));
    const width = 620, topPad = 26, bottomPad = 24, slopeLeft = 62, slopeRight = 250, deltaLeft = 360, deltaRight = 560;
    const deltaZeroX = (deltaLeft + deltaRight) / 2;
    const plotHeight = Math.max(120, Math.min(240, pairs.length * 26 + 32));
    const height = topPad + plotHeight + bottomPad;
    const scaleY = (v: number) => topPad + plotHeight - ((v - minVal) / (maxVal - minVal)) * plotHeight;
    const scaleDeltaX = (d: number) => deltaZeroX + (d / maxAbsDelta) * ((deltaRight - deltaLeft) / 2);
    const rowStep = plotHeight / Math.max(pairs.length, 1);
    return {
        width, height, topPad, plotHeight, slopeLeft, slopeRight, deltaLeft, deltaRight, deltaZeroX, minVal, maxVal,
        rows: pairs.map((p, i) => ({
            pairId: p.pair_id, shortLabel: p.pair_id.slice(0, 12), yA: scaleY(p.value_a), yB: scaleY(p.value_b),
            deltaY: topPad + i * rowStep + rowStep / 2, xDelta: scaleDeltaX(p.delta), deltaText: formatSignedStat(p.delta, 3),
            color: p.delta > 0 ? 'var(--success, #54d8a2)' : p.delta < 0 ? 'var(--error, #ff6b78)' : 'var(--text-muted, #939fb6)',
        })),
    };
}

async function parseErrorDetail(response: Response): Promise<string> {
    if ((response.headers.get('content-type') ?? '').includes('application/json')) {
        try {
            const payload = (await response.json()) as { detail?: unknown; message?: unknown };
            if (typeof payload.detail === 'string' && payload.detail.trim()) return payload.detail;
            if (typeof payload.message === 'string' && payload.message.trim()) return payload.message;
        } catch { /* fall through */ }
    }
    try { const text = (await response.text()).trim(); if (text) return text; } catch { /* ignore */ }
    return response.statusText || `HTTP ${response.status}`;
}

async function requestJson<TResponse>(path: string, init: RequestInit, options?: ProteinStatsRequestOptions): Promise<TResponse> {
    const fetchFn = options?.fetchImpl ?? globalThis.fetch;
    const response = await fetchFn(resolveApiResourceUrl(path), { ...init, signal: options?.signal });
    if (!response.ok) throw new Error(`Protein stats request failed (${response.status}): ${await parseErrorDetail(response)}`);
    return (await response.json()) as TResponse;
}

const JSON_HEADERS = { 'Content-Type': 'application/json', Accept: 'application/json' };

export function fetchProteinStatsCapabilities(options?: ProteinStatsRequestOptions): Promise<ProteinStatsCapabilitiesResponse> {
    return requestJson(`${PROTEIN_STATS_API_PREFIX}/capabilities`, { method: 'GET', cache: 'no-store', headers: { Accept: 'application/json' } }, options);
}

export function runEnsembleInference(payload: EnsembleInferenceRequest, options?: ProteinStatsRequestOptions): Promise<EnsembleInferenceResponse> {
    return requestJson(`${PROTEIN_STATS_API_PREFIX}/ensemble-inference`, { method: 'POST', headers: JSON_HEADERS, body: JSON.stringify(payload) }, options);
}

export function runPairedCompare(payload: PairedCompareRequest, options?: ProteinStatsRequestOptions): Promise<PairedCompareResponse> {
    return requestJson(`${PROTEIN_STATS_API_PREFIX}/paired-compare`, { method: 'POST', headers: JSON_HEADERS, body: JSON.stringify(payload) }, options);
}

export function runCalibrationScreening(payload: CalibrationScreeningRequest, options?: ProteinStatsRequestOptions): Promise<CalibrationScreeningResponse> {
    return requestJson(`${PROTEIN_STATS_API_PREFIX}/calibration-screening`, { method: 'POST', headers: JSON_HEADERS, body: JSON.stringify(payload) }, options);
}
