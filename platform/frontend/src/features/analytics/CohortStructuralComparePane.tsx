import { useCallback, useEffect, useMemo, useRef, useState, type ComponentType } from 'react';
import MolstarViewer, { type MolstarViewerProps } from '../../components/MolstarViewer';
import type { MolstarDirectResidueClick } from '../../structureViewer/adapters/MolstarDirectAdapter';
import type { ResidueRef } from '../../structureViewer/contracts/structureIdentity';
import type { StructureSceneController } from '../../structureViewer/runtime/StructureSceneController';
import { mountedApplicationBase } from '../../lib/sourceResultReturn';
import {
    buildCohortAlignedCifUrl,
    buildCohortExportTsvUrl,
    createCohortCompare,
    isTerminalCohortStatus,
    normalizeTransformMatrix4x4,
    pollCohortCompare,
    type CohortAlignmentMode,
    type CohortCompareRequest,
    type CohortCompareResponse,
    type CohortContactRow,
    type CohortContactRunCell,
    type CohortModelEntry,
    type CohortRunSummary,
    type StatsCorrelationPair,
    type StatsDescriptiveColumn,
    type StatsPairwiseResult,
} from './cohortCompareApi';
import './CohortStructuralComparePane.css';

export const MAX_SUPERPOSED_STRUCTURES = 6;

const RUN_PALETTE = [
    '#38bdf8',
    '#f59e0b',
    '#34d399',
    '#f472b6',
    '#a78bfa',
    '#fb923c',
] as const;

const SEED_COLORS = [
    '#38bdf8',
    '#fbbf24',
    '#34d399',
    '#f472b6',
    '#c084fc',
    '#fb7185',
    '#2dd4bf',
    '#60a5fa',
] as const;

export interface CohortCompareJobOption {
    id: string;
    name: string;
    model_id?: string;
    mode?: string;
    design_count?: number;
    chain_labels?: Record<string, string>;
    params?: Record<string, unknown>;
}

export interface CohortOverlayStructurePayload {
    id: string;
    structureUrl: string;
    format: 'cif' | 'pdb' | 'sdf';
    label: string;
    transformRowMajor4x4: readonly number[];
    jobId: string;
    designId: string | null;
    isReference: boolean;
    colorHex: string;
}

export interface CohortStructuralComparePaneProps {
    jobIds: string[];
    jobs?: CohortCompareJobOption[];
    allJobs?: CohortCompareJobOption[];
    pollIntervalMs?: number;
    ViewerComponent?: ComponentType<MolstarViewerProps>;
}

interface FocusedResidueState {
    canonicalLabel: string;
    alignedPos: number;
    chainId: string;
    resNum: number;
    jobId: string;
    runName: string;
}

type DispersionMetricKey =
    | 'partner_lrmsd'
    | 'core_rmsd'
    | 'partner_tilt_deg'
    | 'iptm'
    | 'ptm'
    | 'interface_contact_count';

const DISPERSION_METRICS: ReadonlyArray<{ key: DispersionMetricKey; label: string; unit: string; digits: number }> = [
    { key: 'partner_lrmsd', label: 'Partner L-RMSD', unit: 'Å', digits: 2 },
    { key: 'core_rmsd', label: 'Core RMSD', unit: 'Å', digits: 2 },
    { key: 'partner_tilt_deg', label: 'Partner Tilt', unit: '°', digits: 1 },
    { key: 'iptm', label: 'ipTM', unit: '', digits: 3 },
    { key: 'ptm', label: 'pTM', unit: '', digits: 3 },
    { key: 'interface_contact_count', label: 'Interface Contacts', unit: '', digits: 0 },
];

function isFiniteNumber(value: unknown): value is number {
    return typeof value === 'number' && Number.isFinite(value);
}

function isRecord(value: unknown): value is Record<string, unknown> {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isAbortError(error: unknown): boolean {
    if (error instanceof DOMException && error.name === 'AbortError') return true;
    if (isRecord(error) && (error.name === 'AbortError' || error.name === 'CanceledError' || error.code === 'ERR_CANCELED')) {
        return true;
    }
    return false;
}

function formatNum(value: number | null | undefined, digits = 2): string {
    if (!isFiniteNumber(value)) return '—';
    return value.toFixed(digits);
}

function formatPValue(value: number | null | undefined): string {
    if (!isFiniteNumber(value)) return '—';
    if (value < 0.0001) return '<1e-4';
    if (value < 0.001) return value.toExponential(1);
    return value.toFixed(3);
}

function formatPercent(value: number | null | undefined, digits = 0): string {
    if (!isFiniteNumber(value)) return '—';
    return `${(value * 100).toFixed(digits)}%`;
}

function inferStructureFormat(url: string | null | undefined): 'cif' | 'pdb' | 'sdf' {
    if (!url) return 'cif';
    const lower = url.toLowerCase();
    if (lower.includes('.pdb') || lower.includes('format=pdb')) return 'pdb';
    if (lower.includes('.sdf')) return 'sdf';
    return 'cif';
}

function extractJobChainLabels(job: CohortCompareJobOption | undefined): Record<string, string> {
    const merged: Record<string, string> = {};
    if (!job) return merged;
    const params = isRecord(job.params) ? job.params : null;
    const complexComponents = params?.complex_components;
    if (Array.isArray(complexComponents)) {
        complexComponents.forEach((component, idx) => {
            if (!isRecord(component)) return;
            const rawChain = typeof component.chain_id === 'string'
                ? component.chain_id
                : typeof component.chain === 'string'
                    ? component.chain
                    : String.fromCharCode(65 + idx);
            const rawName = typeof component.name === 'string'
                ? component.name.trim()
                : typeof component.label === 'string'
                    ? component.label.trim()
                    : '';
            if (rawChain && rawName) merged[rawChain] = rawName;
        });
    }
    if (params && isRecord(params.chain_labels)) {
        for (const [chain, label] of Object.entries(params.chain_labels)) {
            if (typeof label === 'string' && label.trim()) merged[chain] = label.trim();
        }
    }
    if (job.chain_labels) {
        for (const [chain, label] of Object.entries(job.chain_labels)) {
            if (typeof label === 'string' && label.trim()) merged[chain] = label.trim();
        }
    }
    return merged;
}

function formatChainDisplay(chainId: string, labels: Record<string, string>): string {
    const name = labels[chainId];
    return name ? `${chainId} — ${name}` : `Chain ${chainId}`;
}

function formatRunChainSummary(run: CohortRunSummary): string {
    const entries = Object.entries(run.chain_labels ?? {}).filter(([, label]) => Boolean(label?.trim()));
    if (entries.length === 0) {
        const parts = [run.anchor_chain ? `Anchor ${run.anchor_chain}` : null, run.partner_chain ? `Partner ${run.partner_chain}` : null].filter(Boolean);
        return parts.join(' · ') || 'Chains auto';
    }
    return entries.map(([chain, label]) => `${chain}: ${label}`).join(' · ');
}

function isIdentityMatrix(matrix: readonly number[]): boolean {
    if (matrix.length !== 16) return true;
    const identity = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
    return matrix.every((val, idx) => Math.abs(val - identity[idx]!) < 1e-6);
}

function contactCellColors(persistence: number): { backgroundColor: string; color: string } {
    const clamped = Math.max(0, Math.min(1, persistence));
    if (clamped <= 0.001) {
        return { backgroundColor: 'rgba(30, 41, 59, 0.55)', color: '#94a3b8' };
    }
    if (clamped < 0.35) {
        const alpha = 0.2 + clamped * 0.65;
        return { backgroundColor: `rgba(56, 189, 248, ${alpha.toFixed(2)})`, color: '#e0f2fe' };
    }
    if (clamped < 0.7) {
        const alpha = 0.28 + (clamped - 0.35) * 0.9;
        return { backgroundColor: `rgba(20, 184, 166, ${alpha.toFixed(2)})`, color: '#f0fdfa' };
    }
    const alpha = 0.52 + (clamped - 0.7) * 1.1;
    return { backgroundColor: `rgba(16, 185, 129, ${Math.min(0.88, alpha).toFixed(2)})`, color: '#ecfdf5' };
}

function extractDescriptiveColumn(
    descriptiveByRun: Record<string, Record<string, unknown>> | undefined,
    jobId: string,
    metricKey: string,
): StatsDescriptiveColumn | null {
    if (!descriptiveByRun) return null;
    const runEntry = descriptiveByRun[jobId];
    if (!isRecord(runEntry)) return null;
    const columns = isRecord(runEntry.columns) ? runEntry.columns : runEntry;
    const candidate = columns[metricKey];
    if (!isRecord(candidate)) return null;
    return candidate as StatsDescriptiveColumn;
}

function extractSeedStratifiedEntry(
    seedStratified: Record<string, unknown> | undefined,
    jobId: string,
    metricKey: string,
): Record<string, unknown> | null {
    if (!isRecord(seedStratified)) return null;
    const byJob = seedStratified[jobId];
    if (isRecord(byJob)) {
        const seriesResults = isRecord(byJob.series_results) ? byJob.series_results : byJob;
        if (isRecord(seriesResults[metricKey])) return seriesResults[metricKey] as Record<string, unknown>;
        if (isFiniteNumber(byJob.between_range) || isFiniteNumber(byJob.stratum_mean_median)) return byJob;
    }
    const byMetric = seedStratified[metricKey];
    if (isRecord(byMetric)) {
        if (isRecord(byMetric[jobId])) {
            return byMetric[jobId] as Record<string, unknown>;
        }
        // Backend descriptive.hierarchical_summary emits outer strata keyed `${jobId}::${seedLabel}`.
        const strataObj = isRecord(byMetric.strata) ? byMetric.strata : byMetric;
        const prefix = `${jobId}::`;
        const seedMeans: number[] = [];
        const withinStds: number[] = [];
        for (const [k, rawVal] of Object.entries(strataObj)) {
            if (!k.startsWith(prefix) || !isRecord(rawVal)) continue;
            const meanVal = isFiniteNumber(rawVal.mean) ? rawVal.mean : isFiniteNumber(rawVal.median) ? rawVal.median : null;
            if (meanVal !== null) seedMeans.push(meanVal);
            if (isFiniteNumber(rawVal.std)) withinStds.push(rawVal.std);
        }
        if (seedMeans.length > 0) {
            seedMeans.sort((a, b) => a - b);
            const mid = Math.floor(seedMeans.length / 2);
            const median = seedMeans.length % 2 === 1 ? seedMeans[mid] : (seedMeans[mid - 1] + seedMeans[mid]) / 2;
            const meanWithin = withinStds.length > 0
                ? withinStds.reduce((acc, v) => acc + v, 0) / withinStds.length
                : null;
            return {
                stratum_count: seedMeans.length,
                stratum_mean_median: median,
                between_range: seedMeans[seedMeans.length - 1] - seedMeans[0],
                within_std_mean: meanWithin,
            };
        }
    }
    return null;
}

interface ParsedGroupTest {
    metric: string;
    omnibusTest: string;
    statistic: number | null;
    pValue: number | null;
    epsilonSquared: number | null;
    significant: boolean;
    pairwise: Array<{
        pairLabel: string;
        method: string;
        pValue: number | null;
        adjustedP: number | null;
        significant: boolean;
    }>;
}

function parseGroupTests(
    groupTests: Record<string, unknown> | undefined,
    runNameById: ReadonlyMap<string, string>,
): ParsedGroupTest[] {
    if (!isRecord(groupTests)) return [];
    const formatLevel = (level: string | undefined): string => {
        if (!level) return '?';
        return runNameById.get(level) ?? level;
    };
    const results: ParsedGroupTest[] = [];
    for (const [metric, rawEntry] of Object.entries(groupTests)) {
        if (!isRecord(rawEntry)) continue;
        const kw = isRecord(rawEntry.kruskal_wallis) ? rawEntry.kruskal_wallis : rawEntry;
        const statistic = isFiniteNumber(kw.statistic)
            ? kw.statistic
            : isFiniteNumber(kw.h_statistic)
                ? kw.h_statistic
                : null;
        const pValue = isFiniteNumber(kw.p_value) ? kw.p_value : null;
        const epsilonSquared = isFiniteNumber(kw.epsilon_squared) ? kw.epsilon_squared : null;
        const significant = Boolean(kw.significant ?? (pValue !== null && pValue < 0.05));
        const rawPairwise: unknown[] = Array.isArray(rawEntry.mann_whitney)
            ? rawEntry.mann_whitney
            : Array.isArray(rawEntry.pairwise)
                ? rawEntry.pairwise
                : Array.isArray(kw.pairwise)
                    ? kw.pairwise
                    : isRecord(rawEntry.mann_whitney_vs_ref)
                        ? Object.entries(rawEntry.mann_whitney_vs_ref)
                            .filter(([, v]) => isRecord(v))
                            .map(([jid, v]) => ({
                                ...(v as Record<string, unknown>),
                                first_level: (v as Record<string, unknown>).first_level ?? jid,
                                second_level: (v as Record<string, unknown>).second_level ?? 'reference',
                                method: (v as Record<string, unknown>).method ?? 'Mann-Whitney U',
                            }))
                        : [];
        const pairwise = rawPairwise
            .filter(isRecord)
            .map((entry) => {
                const item = entry as StatsPairwiseResult;
                const left = item.first_level ?? item.group_a ?? item.run_a;
                const right = item.second_level ?? item.group_b ?? item.run_b;
                const p = isFiniteNumber(item.p_value) ? item.p_value : null;
                const adj = isFiniteNumber(item.adjusted_p_value)
                    ? item.adjusted_p_value
                    : isFiniteNumber(item.q_value)
                        ? item.q_value
                        : null;
                return {
                    pairLabel: `${formatLevel(left)} vs ${formatLevel(right)}`,
                    method: typeof item.method === 'string' ? item.method : (Array.isArray(rawEntry.mann_whitney) ? 'Mann-Whitney' : 'Pairwise'),
                    pValue: p,
                    adjustedP: adj,
                    significant: Boolean(item.significant ?? item.reject ?? ((adj ?? p) !== null && (adj ?? p)! < 0.05)),
                };
            });
        if (statistic !== null || pValue !== null || pairwise.length > 0) {
            results.push({
                metric,
                omnibusTest: typeof kw.test === 'string' ? kw.test : 'Kruskal-Wallis',
                statistic,
                pValue,
                epsilonSquared,
                significant,
                pairwise,
            });
        }
    }
    return results;
}

function extractCorrelationPairs(correlations: Record<string, unknown> | undefined): StatsCorrelationPair[] {
    if (!isRecord(correlations)) return [];
    if (Array.isArray(correlations.pairs)) {
        return correlations.pairs.filter(isRecord).map((pair) => ({
            var_a: String(pair.var_a ?? ''),
            var_b: String(pair.var_b ?? ''),
            statistic: isFiniteNumber(pair.statistic) ? pair.statistic : null,
            p_value: isFiniteNumber(pair.p_value) ? pair.p_value : null,
            adjusted_p_value: isFiniteNumber(pair.adjusted_p_value) ? pair.adjusted_p_value : null,
            ci_low: isFiniteNumber(pair.ci_low) ? pair.ci_low : null,
            ci_high: isFiniteNumber(pair.ci_high) ? pair.ci_high : null,
            significant: Boolean(pair.significant),
        })).filter((pair) => Boolean(pair.var_a && pair.var_b));
    }
    const keys = Array.isArray(correlations.keys) ? correlations.keys.map(String) : [];
    const matrix = Array.isArray(correlations.correlation_matrix) ? correlations.correlation_matrix : [];
    const pMatrix = Array.isArray(correlations.p_value_matrix) ? correlations.p_value_matrix : [];
    const adjMatrix = Array.isArray(correlations.adjusted_p_value_matrix) ? correlations.adjusted_p_value_matrix : [];
    const out: StatsCorrelationPair[] = [];
    for (let i = 0; i < keys.length; i += 1) {
        for (let j = i + 1; j < keys.length; j += 1) {
            const row = Array.isArray(matrix[i]) ? matrix[i] : [];
            const pRow = Array.isArray(pMatrix[i]) ? pMatrix[i] : [];
            const adjRow = Array.isArray(adjMatrix[i]) ? adjMatrix[i] : [];
            const stat = isFiniteNumber(row[j]) ? row[j] : null;
            const p = isFiniteNumber(pRow[j]) ? pRow[j] : null;
            const adj = isFiniteNumber(adjRow[j]) ? adjRow[j] : null;
            if (stat !== null || p !== null) {
                out.push({
                    var_a: keys[i]!,
                    var_b: keys[j]!,
                    statistic: stat,
                    p_value: p,
                    adjusted_p_value: adj,
                    significant: (adj ?? p ?? 1) < 0.05,
                });
            }
        }
    }
    return out;
}

function extractStatsToolkitRunId(runsMap: Record<string, unknown> | undefined): string | null {
    if (!isRecord(runsMap)) return null;
    for (const value of Object.values(runsMap)) {
        if (typeof value === 'string' && value.trim()) return value.trim();
        if (isRecord(value) && typeof value.run_id === 'string' && value.run_id.trim()) {
            return value.run_id.trim();
        }
    }
    return null;
}

function metricLabelForKey(key: string): string {
    const found = DISPERSION_METRICS.find((m) => m.key === key);
    if (found) return found.label;
    return key.replace(/_/g, ' ');
}

export function CohortStructuralComparePane({
    jobIds,
    jobs = [],
    allJobs,
    pollIntervalMs = 1500,
    ViewerComponent = MolstarViewer,
}: CohortStructuralComparePaneProps) {
    const jobIdSignature = useMemo(() => jobIds.join(','), [jobIds]);
    const jobOptionMap = useMemo(() => {
        const map = new Map<string, CohortCompareJobOption>();
        for (const job of allJobs ?? jobs) map.set(job.id, job);
        for (const job of jobs) map.set(job.id, job);
        return map;
    }, [allJobs, jobs]);

    const apoCandidateJobs = useMemo(() => {
        const pool = allJobs && allJobs.length > 0 ? allJobs : jobs;
        return pool;
    }, [allJobs, jobs]);

    // Top controls state
    const [referenceJobId, setReferenceJobId] = useState<string>(() => jobIds[0] ?? '');
    const [anchorChain, setAnchorChain] = useState<string>('A');
    const [partnerChain, setPartnerChain] = useState<string>('B');
    const [alignmentMode, setAlignmentMode] = useState<CohortAlignmentMode>('sequence_global');
    const [plddtThreshold, setPlddtThreshold] = useState<number>(80);
    const [apoJobId, setApoJobId] = useState<string>('');
    const [referenceLabel, setReferenceLabel] = useState<string>('');
    const [referenceOffset, setReferenceOffset] = useState<number>(1);
    const [referenceSequence, setReferenceSequence] = useState<string>('');
    const [recomputeNonce, setRecomputeNonce] = useState<number>(0);
    const forceRefreshNextRef = useRef<boolean>(false);

    // Keep referenceJobId valid when selected jobIds change
    useEffect(() => {
        if (jobIds.length === 0) return;
        setReferenceJobId((prev) => (prev && jobIds.includes(prev) ? prev : jobIds[0]!));
    }, [jobIdSignature, jobIds]);

    // Async comparison state
    const [compareData, setCompareData] = useState<CohortCompareResponse | null>(null);
    const [isSubmitting, setIsSubmitting] = useState<boolean>(false);
    const [requestError, setRequestError] = useState<string | null>(null);

    // Viewer & interactive inspection state
    const [visibleRunIds, setVisibleRunIds] = useState<string[]>([]);
    const [focusedResidue, setFocusedResidue] = useState<FocusedResidueState | null>(null);
    const [dispersionMetric, setDispersionMetric] = useState<DispersionMetricKey>('partner_lrmsd');
    const [contactFilter, setContactFilter] = useState<'all' | '0.25' | '0.5' | 'sig'>('all');
    const [plddtChartMode, setPlddtChartMode] = useState<'delta' | 'absolute'>('delta');
    const sceneControllerRef = useRef<StructureSceneController | null>(null);

    const effectiveReferenceJobId = referenceJobId && jobIds.includes(referenceJobId)
        ? referenceJobId
        : (jobIds[0] ?? null);

    const requestPayload = useMemo<CohortCompareRequest>(() => ({
        job_ids: jobIds,
        reference_job_id: effectiveReferenceJobId,
        anchor_chain: anchorChain || null,
        partner_chain: partnerChain || null,
        apo_job_ids: apoJobId ? [apoJobId] : [],
        plddt_threshold: plddtThreshold,
        contact_cutoff_angstrom: 4.5,
        alignment_mode: alignmentMode,
        reference_sequence: referenceSequence.trim() ? referenceSequence.trim() : null,
        reference_numbering_offset: Number.isFinite(referenceOffset) ? referenceOffset : 1,
        reference_label: referenceLabel.trim() ? referenceLabel.trim() : null,
        force_refresh: false,
    }), [
        alignmentMode,
        anchorChain,
        apoJobId,
        effectiveReferenceJobId,
        jobIds,
        partnerChain,
        plddtThreshold,
        referenceLabel,
        referenceOffset,
        referenceSequence,
    ]);

    const requestKey = useMemo(() => JSON.stringify(requestPayload), [requestPayload]);

    useEffect(() => {
        if (jobIds.length < 2) {
            setCompareData(null);
            setRequestError(null);
            setIsSubmitting(false);
            return undefined;
        }
        const controller = new AbortController();
        const shouldForceRefresh = forceRefreshNextRef.current;
        forceRefreshNextRef.current = false;

        let active = true;
        setIsSubmitting(true);
        setRequestError(null);

        void (async () => {
            try {
                const { data: initial } = await createCohortCompare(
                    { ...requestPayload, force_refresh: shouldForceRefresh },
                    controller.signal,
                );
                if (!active || controller.signal.aborted) return;
                setCompareData(initial);
                if (!isTerminalCohortStatus(initial.status) && initial.run_id) {
                    const settled = await pollCohortCompare(initial.run_id, {
                        intervalMs: pollIntervalMs,
                        signal: controller.signal,
                        onUpdate: (snapshot) => {
                            if (active && !controller.signal.aborted) {
                                setCompareData(snapshot);
                            }
                        },
                    });
                    if (active && !controller.signal.aborted) {
                        setCompareData(settled);
                    }
                }
            } catch (error) {
                if (!active || controller.signal.aborted || isAbortError(error)) return;
                const message = error instanceof Error && error.message
                    ? error.message
                    : 'Failed to run structural cohort comparison.';
                setRequestError(message);
            } finally {
                if (active && !controller.signal.aborted) {
                    setIsSubmitting(false);
                }
            }
        })();

        return () => {
            active = false;
            controller.abort();
        };
    }, [jobIdSignature, pollIntervalMs, recomputeNonce, requestKey]);

    // Initialize bounded visible run selection (max 6) whenever a new completed run arrives
    const completedRunKey = compareData?.status === 'completed'
        ? `${compareData.run_id}:${compareData.runs.map((r) => r.job_id).join(',')}`
        : '';

    useEffect(() => {
        if (!compareData || compareData.status !== 'completed') return;
        const ordered = [...compareData.runs].sort((a, b) => Number(b.is_reference) - Number(a.is_reference));
        const initialVisible = ordered.slice(0, MAX_SUPERPOSED_STRUCTURES).map((run) => run.job_id);
        setVisibleRunIds(initialVisible);
        setFocusedResidue(null);
        // Choose sensible default dispersion metric based on returned values
        const hasPartnerLrmsd = compareData.models.some((m) => isFiniteNumber(m.partner_lrmsd));
        if (!hasPartnerLrmsd && compareData.models.some((m) => isFiniteNumber(m.core_rmsd))) {
            setDispersionMetric('core_rmsd');
        }
    }, [completedRunKey]);

    // Named chain labels merged across job metadata and completed cohort runs
    const knownChainLabels = useMemo(() => {
        const merged: Record<string, string> = {};
        for (const id of jobIds) {
            Object.assign(merged, extractJobChainLabels(jobOptionMap.get(id)));
        }
        for (const run of compareData?.runs ?? []) {
            for (const [chain, label] of Object.entries(run.chain_labels ?? {})) {
                if (label && label.trim()) merged[chain] = label.trim();
            }
        }
        return merged;
    }, [compareData?.runs, jobIds, jobOptionMap]);

    const chainChoices = useMemo(() => {
        const set = new Set<string>(['A', 'B']);
        for (const chain of Object.keys(knownChainLabels)) set.add(chain);
        for (const run of compareData?.runs ?? []) {
            if (run.anchor_chain) set.add(run.anchor_chain);
            if (run.partner_chain) set.add(run.partner_chain);
        }
        if (anchorChain) set.add(anchorChain);
        if (partnerChain) set.add(partnerChain);
        return [...set].sort();
    }, [anchorChain, compareData?.runs, knownChainLabels, partnerChain]);

    const runs = compareData?.runs ?? [];
    const models = compareData?.models ?? [];
    const contacts = compareData?.contacts ?? [];
    const residuePlddt = compareData?.residue_plddt ?? [];
    const statsToolkit = compareData?.stats_toolkit;

    const runColorMap = useMemo(() => {
        const map = new Map<string, string>();
        runs.forEach((run, idx) => {
            map.set(run.job_id, RUN_PALETTE[idx % RUN_PALETTE.length]!);
        });
        return map;
    }, [runs]);

    const runNameById = useMemo(() => {
        const map = new Map<string, string>();
        for (const run of runs) map.set(run.job_id, run.job_name);
        for (const id of jobIds) {
            if (!map.has(id)) map.set(id, jobOptionMap.get(id)?.name ?? id.slice(0, 8));
        }
        return map;
    }, [jobIds, jobOptionMap, runs]);

    // Superposition structures (strictly bounded at MAX_SUPERPOSED_STRUCTURES = 6)
    const visibleRuns = useMemo(() => {
        const selected = runs.filter((run) => visibleRunIds.includes(run.job_id));
        const sorted = [...selected].sort((a, b) => Number(b.is_reference) - Number(a.is_reference));
        return sorted.slice(0, MAX_SUPERPOSED_STRUCTURES);
    }, [runs, visibleRunIds]);

    const primaryRun = visibleRuns[0] ?? runs.find((r) => r.is_reference) ?? runs[0] ?? null;
    const primaryRunUrl = primaryRun
        ? (primaryRun.aligned_cif_url || primaryRun.representative_pdb_url || undefined)
        : undefined;
    const primaryRunFormat = primaryRun?.aligned_cif_url
        ? 'cif'
        : inferStructureFormat(primaryRun?.representative_pdb_url);

    const overlayStructures = useMemo<CohortOverlayStructurePayload[]>(() => {
        if (!primaryRun) return [];
        return visibleRuns
            .filter((run) => run.job_id !== primaryRun.job_id)
            .slice(0, MAX_SUPERPOSED_STRUCTURES - 1)
            .map((run) => {
                const url = run.aligned_cif_url || run.representative_pdb_url || '';
                return {
                    id: run.job_id,
                    structureUrl: url,
                    format: run.aligned_cif_url ? 'cif' : inferStructureFormat(run.representative_pdb_url),
                    label: `${run.job_name} (${formatRunChainSummary(run)})`,
                    transformRowMajor4x4: normalizeTransformMatrix4x4(run.transform_row_major_4x4),
                    jobId: run.job_id,
                    designId: run.representative_design_id,
                    isReference: run.is_reference,
                    colorHex: runColorMap.get(run.job_id) ?? RUN_PALETTE[0],
                };
            })
            .filter((entry) => Boolean(entry.structureUrl));
    }, [primaryRun, runColorMap, visibleRuns]);

    const handleSceneControllerChange = useCallback((controller: StructureSceneController | null) => {
        sceneControllerRef.current = controller;
    }, []);

    const focusResidueInViewer = useCallback((target: FocusedResidueState) => {
        setFocusedResidue(target);
        const controller = sceneControllerRef.current;
        if (controller && typeof controller.focus === 'function') {
            const documentId = primaryRun && target.jobId === primaryRun.job_id
                ? primaryRun.job_id
                : `overlay:${target.jobId}`;
            void controller.focus({
                documentId,
                labelAsymId: target.chainId,
                authAsymId: target.chainId,
                labelSeqId: target.resNum,
                authSeqId: target.resNum,
            });
        }
    }, [primaryRun]);

    const handleViewerResidueClick = useCallback((click: MolstarDirectResidueClick) => {
        const clickedJobId = click.documentId.startsWith('overlay:')
            ? click.documentId.slice('overlay:'.length)
            : click.documentId;
        const run = runs.find((r) => r.job_id === clickedJobId) ?? primaryRun;
        const matchingContact = contacts.find((row) => {
            const cell = run ? row.per_run[run.job_id] : undefined;
            return cell?.res_num === click.authSeqId || cell?.res_num === click.labelSeqId;
        });
        setFocusedResidue({
            canonicalLabel: matchingContact?.canonical_label ?? `${click.authAsymId}:${click.authSeqId}`,
            alignedPos: matchingContact?.aligned_pos ?? click.authSeqId,
            chainId: click.authAsymId || click.labelAsymId,
            resNum: click.authSeqId ?? click.labelSeqId,
            jobId: run?.job_id ?? clickedJobId,
            runName: run?.job_name ?? clickedJobId,
        });
    }, [contacts, primaryRun, runs]);

    const viewerSelections = useMemo<NonNullable<MolstarViewerProps['selections']>>(() => {
        if (!focusedResidue) return [];
        return [{
            chain_id: focusedResidue.chainId,
            start_residue_number: focusedResidue.resNum,
            end_residue_number: focusedResidue.resNum,
            color: { r: 245, g: 158, b: 11 },
            focus: true,
        }];
    }, [focusedResidue]);

    const viewerResidueSelections = useMemo<readonly ResidueRef[]>(() => {
        if (!focusedResidue) return [];
        const documentId = primaryRun && focusedResidue.jobId === primaryRun.job_id
            ? primaryRun.job_id
            : `overlay:${focusedResidue.jobId}`;
        return [{
            documentId,
            labelAsymId: focusedResidue.chainId,
            authAsymId: focusedResidue.chainId,
            labelSeqId: focusedResidue.resNum,
            authSeqId: focusedResidue.resNum,
        }];
    }, [focusedResidue, primaryRun]);

    const toggleRunVisibility = (jobId: string) => {
        setVisibleRunIds((prev) => {
            if (prev.includes(jobId)) {
                return prev.filter((id) => id !== jobId);
            }
            if (prev.length >= MAX_SUPERPOSED_STRUCTURES) {
                return prev;
            }
            return [...prev, jobId];
        });
    };

    const handleRecompute = () => {
        forceRefreshNextRef.current = true;
        setRecomputeNonce((value) => value + 1);
    };

    // Exports
    const isCompleted = compareData?.status === 'completed';
    const isPolling = compareData?.status === 'queued' || compareData?.status === 'running';
    const exportTsvUrl = compareData?.run_id && isCompleted
        ? buildCohortExportTsvUrl(compareData.run_id)
        : null;
    const primaryAlignedCifUrl = compareData?.run_id && isCompleted && primaryRun
        ? (primaryRun.aligned_cif_url || buildCohortAlignedCifUrl(compareData.run_id, primaryRun.job_id, primaryRun.representative_design_id))
        : null;

    // Apo-to-holo delta-pLDDT availability
    const hasDeltaPlddt = useMemo(() => (
        residuePlddt.some((row) => Object.values(row.per_run_delta_plddt ?? {}).some(isFiniteNumber))
    ), [residuePlddt]);
    const effectivePlddtMode: 'delta' | 'absolute' = hasDeltaPlddt ? plddtChartMode : 'absolute';

    // Contact filtering
    const filteredContacts = useMemo(() => {
        return contacts.filter((row) => {
            const cells = Object.values(row.per_run ?? {});
            if (contactFilter === 'all') return true;
            if (contactFilter === '0.25') return cells.some((c) => c.persistence >= 0.25);
            if (contactFilter === '0.5') return cells.some((c) => c.persistence >= 0.5);
            return cells.some((c) => (c.fdr_q !== null && c.fdr_q < 0.05) || (c.fdr_q === null && c.fisher_p !== null && c.fisher_p < 0.05));
        });
    }, [contactFilter, contacts]);

    // Stats Toolkit parsed structures
    const statsUnavailable = statsToolkit?.status === 'unavailable';
    const parsedGroupTests = useMemo(
        () => (statsUnavailable ? [] : parseGroupTests(statsToolkit?.group_tests, runNameById)),
        [runNameById, statsToolkit?.group_tests, statsUnavailable],
    );
    const correlationPairs = useMemo(
        () => (statsUnavailable ? [] : extractCorrelationPairs(statsToolkit?.correlations)),
        [statsToolkit?.correlations, statsUnavailable],
    );
    const statsRunIdForLink = useMemo(
        () => (statsUnavailable ? null : extractStatsToolkitRunId(statsToolkit?.runs)),
        [statsToolkit?.runs, statsUnavailable],
    );

    // Unique seeds across models for color-coding dispersion dots
    const uniqueSeeds = useMemo(() => {
        const set = new Set<string>();
        for (const model of models) {
            set.add(model.seed !== null && model.seed !== undefined ? String(model.seed) : 'unseeded');
        }
        return [...set].sort();
    }, [models]);

    // Pareto front rows resolved against models or front_models
    const paretoRows = useMemo(() => {
        if (statsUnavailable || !statsToolkit?.pareto) return [];
        const pareto = statsToolkit.pareto;
        if (Array.isArray(pareto.front_models) && pareto.front_models.length > 0) {
            return pareto.front_models.map((item, idx) => ({
                key: String(item.design_id ?? idx),
                label: String(item.display_label ?? item.design_name ?? item.design_id ?? `Model ${idx + 1}`),
                runName: String(item.job_name ?? runNameById.get(String(item.job_id ?? '')) ?? ''),
                rank: isFiniteNumber(item.front_rank) ? item.front_rank : 1,
                desirability: isFiniteNumber(item.desirability) ? item.desirability : null,
                iptm: isFiniteNumber(item.iptm) ? item.iptm : null,
                partnerLrmsd: isFiniteNumber(item.partner_lrmsd) ? item.partner_lrmsd : null,
            }));
        }
        const ranks = Array.isArray(pareto.front_ranks) ? pareto.front_ranks : [];
        const desirability = Array.isArray(pareto.desirability_scores) ? pareto.desirability_scores : [];
        const rowIds = Array.isArray(pareto.design_ids)
            ? pareto.design_ids
            : Array.isArray(pareto.row_ids)
                ? pareto.row_ids
                : [];
        const modelByDesignId = new Map<string, CohortModelEntry>(models.map((m) => [m.design_id, m]));
        const indices = Array.isArray(pareto.pareto_indices) && pareto.pareto_indices.length > 0
            ? pareto.pareto_indices
            : ranks.flatMap((rank, idx) => (rank === 1 ? [idx] : []));
        return indices.slice(0, 12).map((idx) => {
            const designId = rowIds[idx];
            const model = (designId ? modelByDesignId.get(designId) : undefined) ?? models[idx];
            return {
                key: model?.design_id ?? designId ?? String(idx),
                label: model ? `${model.display_label} (${model.design_name})` : (designId ?? `Row #${idx + 1}`),
                runName: model?.job_name ?? '—',
                rank: isFiniteNumber(ranks[idx]) ? ranks[idx]! : 1,
                desirability: isFiniteNumber(desirability[idx]) ? desirability[idx]! : null,
                iptm: model?.iptm ?? null,
                partnerLrmsd: model?.partner_lrmsd ?? null,
            };
        });
    }, [models, runNameById, statsToolkit?.pareto, statsUnavailable]);

    if (jobIds.length < 2) {
        return (
            <section className="cohort-compare-card text-sm text-slate-400" aria-label="Structural cohort comparison">
                Select at least 2 structure-bearing jobs to run Structural Cohort Compare.
            </section>
        );
    }

    return (
        <section className="cohort-compare-root" aria-label="Structural cohort comparison" data-cohort-compare-pane="true">
            {/* Top Controls Bar */}
            <div className="cohort-compare-card">
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                    <div>
                        <h3 className="text-base font-semibold text-white">Structural Cohort Compare</h3>
                        <p className="text-xs text-slate-400">
                            Sequence-aligned Kabsch superposition, per-seed convergence, interface contact persistence (&lt;4.5 Å), and Stats Toolkit inference.
                        </p>
                    </div>
                    {compareData && (
                        <div className="flex flex-wrap items-center gap-2 text-xs">
                            <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-slate-300">
                                Run {compareData.run_id.slice(0, 8)}
                            </span>
                            {compareData.cache_hit && (
                                <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 text-emerald-300">
                                    Cache hit
                                </span>
                            )}
                            {compareData.config?.reference_label && (
                                <span className="rounded border border-cyan-500/40 bg-cyan-500/15 px-2 py-0.5 text-cyan-200">
                                    Ref: {compareData.config.reference_label}
                                </span>
                            )}
                        </div>
                    )}
                </div>

                <div className="cohort-controls-grid">
                    <label className="cohort-control-field">
                        <span>Reference run</span>
                        <select
                            aria-label="Reference run"
                            value={effectiveReferenceJobId ?? ''}
                            onChange={(event) => setReferenceJobId(event.target.value)}
                        >
                            {jobIds.map((id) => (
                                <option key={id} value={id}>
                                    {runNameById.get(id) ?? id}
                                </option>
                            ))}
                        </select>
                    </label>

                    <label className="cohort-control-field">
                        <span>Anchor chain</span>
                        <select
                            aria-label="Anchor chain"
                            value={anchorChain}
                            onChange={(event) => setAnchorChain(event.target.value)}
                        >
                            {chainChoices.map((chain) => (
                                <option key={chain} value={chain}>
                                    {formatChainDisplay(chain, knownChainLabels)}
                                </option>
                            ))}
                        </select>
                    </label>

                    <label className="cohort-control-field">
                        <span>Partner chain</span>
                        <select
                            aria-label="Partner chain"
                            value={partnerChain}
                            onChange={(event) => setPartnerChain(event.target.value)}
                        >
                            <option value="">None / auto</option>
                            {chainChoices.map((chain) => (
                                <option key={chain} value={chain}>
                                    {formatChainDisplay(chain, knownChainLabels)}
                                </option>
                            ))}
                        </select>
                    </label>

                    <label className="cohort-control-field">
                        <span>Alignment mode</span>
                        <select
                            aria-label="Alignment mode"
                            value={alignmentMode}
                            onChange={(event) => setAlignmentMode(event.target.value as CohortAlignmentMode)}
                        >
                            <option value="sequence_global">Sequence-Aligned Global</option>
                            <option value="residue_number">Residue Number</option>
                        </select>
                    </label>

                    <label className="cohort-control-field">
                        <span>Confidence core filter</span>
                        <select
                            aria-label="Confidence core filter"
                            value={String(plddtThreshold)}
                            onChange={(event) => setPlddtThreshold(Number(event.target.value))}
                        >
                            <option value="80">pLDDT &gt;= 80</option>
                            <option value="70">pLDDT &gt;= 70</option>
                            <option value="0">All residues</option>
                        </select>
                    </label>

                    <label className="cohort-control-field">
                        <span>Apo baseline (ΔpLDDT)</span>
                        <select
                            aria-label="Apo baseline"
                            value={apoJobId}
                            onChange={(event) => setApoJobId(event.target.value)}
                        >
                            <option value="">None (absolute pLDDT)</option>
                            {apoCandidateJobs.map((job) => (
                                <option key={job.id} value={job.id}>
                                    {job.name}
                                </option>
                            ))}
                        </select>
                    </label>
                </div>

                {/* Optional Reference Numbering Disclosure */}
                <details className="cohort-ref-numbering">
                    <summary>Reference PDB numbering (optional)</summary>
                    <div className="cohort-ref-numbering-body">
                        <label className="cohort-control-field">
                            <span>Reference label (e.g. 4LX0)</span>
                            <input
                                type="text"
                                aria-label="Reference label"
                                placeholder="4LX0"
                                value={referenceLabel}
                                onChange={(event) => setReferenceLabel(event.target.value)}
                            />
                        </label>
                        <label className="cohort-control-field">
                            <span>Numbering offset</span>
                            <input
                                type="number"
                                aria-label="Reference numbering offset"
                                value={referenceOffset}
                                onChange={(event) => setReferenceOffset(Number(event.target.value))}
                            />
                        </label>
                        <label className="cohort-control-field" style={{ gridColumn: '1 / -1' }}>
                            <span>Reference sequence (optional FASTA or amino acid sequence)</span>
                            <textarea
                                rows={2}
                                aria-label="Reference sequence"
                                placeholder="Paste reference anchor sequence to map canonical residue numbering..."
                                value={referenceSequence}
                                onChange={(event) => setReferenceSequence(event.target.value)}
                            />
                        </label>
                    </div>
                </details>

                {/* Actions Row */}
                <div className="cohort-actions-row">
                    <div className="flex flex-wrap items-center gap-2">
                        <button
                            type="button"
                            onClick={handleRecompute}
                            disabled={isSubmitting || isPolling}
                            className="rounded-md bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-blue-500 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                            {isSubmitting || isPolling ? 'Computing…' : 'Recompute'}
                        </button>
                        {exportTsvUrl ? (
                            <a
                                href={exportTsvUrl}
                                download={`cohort-compare-${compareData!.run_id}.tsv`}
                                data-cohort-download-tsv="true"
                                className="rounded-md border border-slate-600 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-blue-400 hover:text-white"
                            >
                                Download TSV
                            </a>
                        ) : (
                            <span className="rounded-md border border-slate-800 px-3 py-1.5 text-xs text-slate-500" aria-disabled="true">
                                Download TSV
                            </span>
                        )}
                        {primaryAlignedCifUrl ? (
                            <a
                                href={primaryAlignedCifUrl}
                                download={`cohort-aligned-${primaryRun!.job_name}.cif`}
                                data-cohort-download-cif="true"
                                className="rounded-md border border-slate-600 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-blue-400 hover:text-white"
                            >
                                Download Aligned CIF
                            </a>
                        ) : (
                            <span className="rounded-md border border-slate-800 px-3 py-1.5 text-xs text-slate-500" aria-disabled="true">
                                Download Aligned CIF
                            </span>
                        )}
                    </div>
                    {compareData && isCompleted && (
                        <span className="text-xs text-slate-400">
                            {runs.length} runs · {compareData.models_total} models ({models.length} loaded)
                        </span>
                    )}
                </div>
            </div>

            {/* Async Status & Error Banners */}
            {(isSubmitting || isPolling) && (
                <div
                    role="status"
                    data-cohort-status={compareData?.status ?? 'submitting'}
                    className="cohort-compare-card flex items-center gap-3 border-blue-500/40 bg-blue-950/30 text-sm text-blue-200"
                >
                    <span className="inline-block h-4 w-4 animate-spin rounded-full border-2 border-blue-400 border-t-transparent" aria-hidden="true" />
                    <span>
                        {compareData?.status === 'queued'
                            ? `Cohort analysis queued (${compareData.run_id.slice(0, 8)}) — polling for results…`
                            : compareData?.status === 'running'
                                ? `Running Kabsch superposition, contact persistence, and Stats Toolkit analysis (${compareData.run_id.slice(0, 8)})…`
                                : 'Submitting structural cohort comparison…'}
                    </span>
                </div>
            )}

            {(requestError || compareData?.status === 'failed') && (
                <div
                    role="alert"
                    className="cohort-compare-card flex flex-wrap items-center justify-between gap-3 border-rose-500/50 bg-rose-950/40 text-sm text-rose-200"
                >
                    <span>{requestError ?? compareData?.error_message ?? 'Structural cohort comparison failed.'}</span>
                    <button
                        type="button"
                        onClick={handleRecompute}
                        className="rounded border border-rose-400/50 px-2.5 py-1 text-xs font-medium text-rose-100 hover:bg-rose-900/50"
                    >
                        Retry
                    </button>
                </div>
            )}

            {/* Completed Results */}
            {isCompleted && compareData && (
                <>
                    {/* 1. Multi-Job 3D Superposition Viewer */}
                    <section className="cohort-compare-card" aria-label="3D Superposition Viewer">
                        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                            <div>
                                <h4 className="text-sm font-semibold text-white">Multi-Job 3D Superposition (Mol*)</h4>
                                <p className="text-xs text-slate-400">
                                    Representative structures aligned via anchor-core Kabsch 4×4 transform (WebGL cap: max {MAX_SUPERPOSED_STRUCTURES} concurrent structures).
                                </p>
                            </div>
                            <div className="flex flex-wrap items-center gap-2 text-xs">
                                <span
                                    data-superposed-count={visibleRuns.length}
                                    className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-slate-300"
                                >
                                    {visibleRuns.length} / {MAX_SUPERPOSED_STRUCTURES} structures active
                                </span>
                                {focusedResidue && (
                                    <span
                                        data-focused-residue={focusedResidue.canonicalLabel}
                                        className="inline-flex items-center gap-1.5 rounded border border-amber-500/50 bg-amber-500/15 px-2 py-0.5 text-amber-200"
                                    >
                                        Focus: {focusedResidue.canonicalLabel} (Chain {focusedResidue.chainId} · res {focusedResidue.resNum})
                                        <button
                                            type="button"
                                            onClick={() => setFocusedResidue(null)}
                                            className="ml-1 underline hover:text-white"
                                        >
                                            Clear
                                        </button>
                                    </span>
                                )}
                            </div>
                        </div>

                        <div className="cohort-superposition-grid">
                            <div className="cohort-viewer-shell">
                                <ViewerComponent
                                    structureUrl={primaryRunUrl}
                                    format={primaryRunFormat}
                                    structureDocumentId={primaryRun?.job_id ?? 'primary'}
                                    label={primaryRun ? `${primaryRun.job_name}${primaryRun.is_reference ? ' (Reference)' : ''} — ${formatRunChainSummary(primaryRun)}` : 'Cohort superposition'}
                                    overlayStructures={overlayStructures}
                                    selections={viewerSelections}
                                    residueSelections={viewerResidueSelections}
                                    height={520}
                                    hideControls={false}
                                    showMetricWorkbench={false}
                                    showSequenceTrack={false}
                                    showComplexWorkbench={false}
                                    showM6Workbench={false}
                                    showMeasurements={false}
                                    onSceneControllerChange={handleSceneControllerChange}
                                    onResidueClick={handleViewerResidueClick}
                                />
                            </div>

                            <div className="cohort-run-toggle-list" aria-label="Superposed structures">
                                {runs.map((run) => {
                                    const checked = visibleRunIds.includes(run.job_id);
                                    const atCap = !checked && visibleRunIds.length >= MAX_SUPERPOSED_STRUCTURES;
                                    const color = runColorMap.get(run.job_id) ?? RUN_PALETTE[0];
                                    const matrix = normalizeTransformMatrix4x4(run.transform_row_major_4x4);
                                    const runCifUrl = run.aligned_cif_url
                                        || buildCohortAlignedCifUrl(compareData.run_id, run.job_id, run.representative_design_id);
                                    return (
                                        <div
                                            key={run.job_id}
                                            className="cohort-run-toggle-item"
                                            data-active={checked ? 'true' : 'false'}
                                        >
                                            <label className="flex cursor-pointer items-center justify-between gap-2 text-xs">
                                                <span className="flex min-w-0 items-center gap-2">
                                                    <input
                                                        type="checkbox"
                                                        checked={checked}
                                                        disabled={atCap}
                                                        aria-label={`Toggle 3D structure for ${run.job_name}`}
                                                        onChange={() => toggleRunVisibility(run.job_id)}
                                                    />
                                                    <span
                                                        className="cohort-run-swatch"
                                                        style={{ backgroundColor: color }}
                                                        aria-hidden="true"
                                                    />
                                                    <span className="truncate font-semibold text-slate-100">
                                                        {run.job_name}
                                                    </span>
                                                    {run.is_reference && (
                                                        <span className="rounded bg-cyan-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-cyan-200">
                                                            REF
                                                        </span>
                                                    )}
                                                </span>
                                                <a
                                                    href={runCifUrl}
                                                    download={`aligned-${run.job_name}.cif`}
                                                    className="shrink-0 text-[11px] text-sky-300 underline hover:text-sky-200"
                                                >
                                                    Aligned CIF
                                                </a>
                                            </label>
                                            <div className="text-[11px] text-slate-400">
                                                {formatRunChainSummary(run)}
                                            </div>
                                            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[11px] text-slate-300">
                                                <span>Core {formatNum(run.core_rmsd_median)} Å</span>
                                                <span>L-RMSD {formatNum(run.partner_lrmsd_median)} Å</span>
                                                <span>{isIdentityMatrix(matrix) ? 'Identity 4×4' : 'Kabsch 4×4'}</span>
                                            </div>
                                        </div>
                                    );
                                })}
                                {runs.length > MAX_SUPERPOSED_STRUCTURES && (
                                    <p className="text-[11px] text-amber-300">
                                        WebGL cap limits simultaneous 3D structures to {MAX_SUPERPOSED_STRUCTURES}. Uncheck an active run to view another.
                                    </p>
                                )}
                            </div>
                        </div>
                    </section>

                    {/* 2. Per-Seed Dispersion Strip Plot & Ensemble Convergence Summary */}
                    <section className="cohort-compare-card space-y-4" aria-label="Per-seed dispersion and convergence">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <div>
                                <h4 className="text-sm font-semibold text-white">Per-Seed Dispersion &amp; Ensemble Convergence</h4>
                                <p className="text-xs text-slate-400">
                                    Individual seed/sample models plotted against Stats Toolkit medians, IQRs, and omnibus/pairwise significance tests.
                                </p>
                            </div>
                            <label className="inline-flex items-center gap-2 text-xs text-slate-300">
                                <span>Strip metric</span>
                                <select
                                    aria-label="Dispersion plot metric"
                                    value={dispersionMetric}
                                    onChange={(event) => setDispersionMetric(event.target.value as DispersionMetricKey)}
                                    className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-xs text-slate-100"
                                >
                                    {DISPERSION_METRICS.map((metric) => (
                                        <option key={metric.key} value={metric.key}>
                                            {metric.label}{metric.unit ? ` (${metric.unit})` : ''}
                                        </option>
                                    ))}
                                </select>
                            </label>
                        </div>

                        <DispersionStripPlot
                            runs={runs}
                            models={models}
                            metricKey={dispersionMetric}
                            uniqueSeeds={uniqueSeeds}
                            descriptiveByRun={statsUnavailable ? undefined : statsToolkit?.descriptive_by_run}
                        />

                        {/* Ensemble Convergence Summary Table */}
                        <div className="cohort-table-scroll">
                            <table className="cohort-data-table" data-cohort-convergence-table="true">
                                <thead>
                                    <tr>
                                        <th>Run</th>
                                        <th>Models / Seeds</th>
                                        <th>Aligned / Core</th>
                                        <th>Core RMSD (Å)</th>
                                        <th>Partner L-RMSD (Å)</th>
                                        <th>Partner Tilt (°)</th>
                                        <th>ipTM / pTM</th>
                                        <th>Seed Spread (Hierarchical)</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {runs.map((run) => {
                                        const coreDesc = statsUnavailable
                                            ? null
                                            : extractDescriptiveColumn(statsToolkit?.descriptive_by_run, run.job_id, 'core_rmsd');
                                        const lrmsdDesc = statsUnavailable
                                            ? null
                                            : extractDescriptiveColumn(statsToolkit?.descriptive_by_run, run.job_id, 'partner_lrmsd');
                                        const tiltDesc = statsUnavailable
                                            ? null
                                            : extractDescriptiveColumn(statsToolkit?.descriptive_by_run, run.job_id, 'partner_tilt_deg');
                                        const seedEntry = statsUnavailable
                                            ? null
                                            : extractSeedStratifiedEntry(statsToolkit?.seed_stratified, run.job_id, dispersionMetric);
                                        const seedMedian = seedEntry && isFiniteNumber(seedEntry.stratum_mean_median)
                                            ? seedEntry.stratum_mean_median
                                            : null;
                                        const seedIqr = seedEntry && isFiniteNumber(seedEntry.stratum_mean_iqr)
                                            ? seedEntry.stratum_mean_iqr
                                            : null;
                                        const seedRange = seedEntry && isFiniteNumber(seedEntry.between_range)
                                            ? seedEntry.between_range
                                            : null;
                                        return (
                                            <tr key={run.job_id}>
                                                <td>
                                                    <div className="flex items-center gap-2">
                                                        <span
                                                            className="cohort-run-swatch"
                                                            style={{ backgroundColor: runColorMap.get(run.job_id) ?? RUN_PALETTE[0] }}
                                                            aria-hidden="true"
                                                        />
                                                        <span className="font-medium text-slate-100">{run.job_name}</span>
                                                        {run.is_reference && (
                                                            <span className="rounded bg-cyan-500/20 px-1 py-0.5 text-[10px] text-cyan-200">REF</span>
                                                        )}
                                                    </div>
                                                    <div className="text-[11px] text-slate-400">{formatRunChainSummary(run)}</div>
                                                </td>
                                                <td className="font-mono">{run.n_models} / {run.n_seeds}</td>
                                                <td className="font-mono">{run.aligned_residues} / {run.core_residues}</td>
                                                <td className="font-mono">
                                                    {formatNum(coreDesc?.median ?? run.core_rmsd_median)}
                                                    {coreDesc && isFiniteNumber(coreDesc.iqr) && (
                                                        <span className="ml-1 text-[11px] text-slate-400">(IQR {formatNum(coreDesc.iqr)})</span>
                                                    )}
                                                </td>
                                                <td className="font-mono">
                                                    {formatNum(lrmsdDesc?.median ?? run.partner_lrmsd_median)}
                                                    {lrmsdDesc && isFiniteNumber(lrmsdDesc.iqr) && (
                                                        <span className="ml-1 text-[11px] text-slate-400">(IQR {formatNum(lrmsdDesc.iqr)})</span>
                                                    )}
                                                </td>
                                                <td className="font-mono">
                                                    {formatNum(tiltDesc?.median ?? run.partner_tilt_deg_median, 1)}
                                                    {tiltDesc && isFiniteNumber(tiltDesc.iqr) && (
                                                        <span className="ml-1 text-[11px] text-slate-400">(IQR {formatNum(tiltDesc.iqr, 1)})</span>
                                                    )}
                                                </td>
                                                <td className="font-mono">
                                                    {formatNum(run.iptm_median, 3)} / {formatNum(run.ptm_median, 3)}
                                                </td>
                                                <td className="font-mono text-xs">
                                                    {seedMedian !== null
                                                        ? `${formatNum(seedMedian)} ± ${formatNum(seedIqr)}${seedRange !== null ? ` (range ${formatNum(seedRange)})` : ''}`
                                                        : seedRange !== null
                                                            ? `range ${formatNum(seedRange)}`
                                                            : '—'}
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </div>

                        {/* Kruskal-Wallis & Mann-Whitney Group Tests */}
                        {!statsUnavailable && parsedGroupTests.length > 0 && (
                            <div className="space-y-2" data-cohort-group-tests="true">
                                <h5 className="text-xs font-semibold uppercase tracking-wide text-slate-400">
                                    Group Difference Tests (Kruskal-Wallis / Mann-Whitney)
                                </h5>
                                <div className="flex flex-wrap gap-2">
                                    {parsedGroupTests.map((test) => (
                                        <div
                                            key={test.metric}
                                            className="rounded-lg border border-slate-700/80 bg-slate-900/70 px-3 py-2 text-xs"
                                        >
                                            <div className="flex flex-wrap items-center gap-2">
                                                <span className="font-semibold text-slate-100">{metricLabelForKey(test.metric)}</span>
                                                <span className="font-mono text-slate-300">
                                                    {test.omnibusTest} H={formatNum(test.statistic, 2)} · p={formatPValue(test.pValue)}
                                                </span>
                                                {test.epsilonSquared !== null && (
                                                    <span className="font-mono text-slate-400">ε²={formatNum(test.epsilonSquared, 3)}</span>
                                                )}
                                                <span
                                                    className={test.significant
                                                        ? 'rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-amber-200'
                                                        : 'rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-400'}
                                                >
                                                    {test.significant ? 'Significant' : 'n.s.'}
                                                </span>
                                            </div>
                                            {test.pairwise.length > 0 && (
                                                <div className="mt-1.5 flex flex-wrap gap-1.5 text-[11px]">
                                                    {test.pairwise.map((pair) => (
                                                        <span
                                                            key={`${test.metric}:${pair.pairLabel}`}
                                                            className={pair.significant
                                                                ? 'rounded border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 font-mono text-amber-100'
                                                                : 'rounded border border-slate-700 bg-slate-950/60 px-2 py-0.5 font-mono text-slate-300'}
                                                        >
                                                            {pair.pairLabel}: p={formatPValue(pair.pValue)}
                                                            {pair.adjustedP !== null ? ` (adj ${formatPValue(pair.adjustedP)})` : ''}
                                                        </span>
                                                    ))}
                                                </div>
                                            )}
                                        </div>
                                    ))}
                                </div>
                            </div>
                        )}
                    </section>

                    {/* 3. Interactive <4.5 A Contact Persistence Heatmap */}
                    <section className="cohort-compare-card space-y-3" aria-label="Interface contact persistence heatmap">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <div>
                                <h4 className="text-sm font-semibold text-white">
                                    &lt;{compareData.config?.contact_cutoff_angstrom ?? 4.5} Å Contact Persistence Heatmap
                                </h4>
                                <p className="text-xs text-slate-400">
                                    Aligned canonical residues across runs (k/N persistence, Fisher exact + BH-FDR q-value, 95% Clopper-Pearson CI). Click any cell to focus in 3D.
                                </p>
                            </div>
                            <label className="inline-flex items-center gap-2 text-xs text-slate-300">
                                <span>Filter contacts</span>
                                <select
                                    aria-label="Contact persistence filter"
                                    value={contactFilter}
                                    onChange={(event) => setContactFilter(event.target.value as 'all' | '0.25' | '0.5' | 'sig')}
                                    className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-xs text-slate-100"
                                >
                                    <option value="all">All ({contacts.length})</option>
                                    <option value="0.25">Persistence &gt;= 25%</option>
                                    <option value="0.5">Persistence &gt;= 50%</option>
                                    <option value="sig">Differential (q &lt; 0.05)</option>
                                </select>
                            </label>
                        </div>

                        {filteredContacts.length === 0 ? (
                            <p className="text-xs text-slate-400">No interface contacts match the active persistence filter.</p>
                        ) : (
                            <div className="cohort-table-scroll">
                                <table className="cohort-heatmap-table" data-cohort-contact-heatmap="true">
                                    <thead>
                                        <tr>
                                            <th>Canonical Residue</th>
                                            {runs.map((run) => (
                                                <th key={run.job_id}>
                                                    <span className="inline-flex items-center gap-1.5">
                                                        <span
                                                            className="cohort-run-swatch"
                                                            style={{ backgroundColor: runColorMap.get(run.job_id) ?? RUN_PALETTE[0] }}
                                                            aria-hidden="true"
                                                        />
                                                        <span>{run.job_name}</span>
                                                    </span>
                                                </th>
                                            ))}
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {filteredContacts.map((row: CohortContactRow) => (
                                            <tr key={`${row.aligned_pos}:${row.canonical_label}`}>
                                                <td className="cohort-heatmap-residue-cell">
                                                    {row.canonical_label}
                                                    {row.reference_residue && row.reference_residue !== row.canonical_label && (
                                                        <span className="ml-1 text-[10px] font-normal text-slate-400">
                                                            ({row.reference_residue})
                                                        </span>
                                                    )}
                                                </td>
                                                {runs.map((run) => {
                                                    const cell: CohortContactRunCell | undefined = row.per_run[run.job_id];
                                                    if (!cell) {
                                                        return (
                                                            <td key={run.job_id} className="text-center font-mono text-xs text-slate-500">
                                                                —
                                                            </td>
                                                        );
                                                    }
                                                    const colors = contactCellColors(cell.persistence);
                                                    const chainForFocus = run.anchor_chain || anchorChain || 'A';
                                                    const resNumForFocus = cell.res_num ?? row.aligned_pos;
                                                    const isFocused = focusedResidue?.alignedPos === row.aligned_pos
                                                        && focusedResidue?.jobId === run.job_id;
                                                    const hasFdr = !statsUnavailable && isFiniteNumber(cell.fdr_q);
                                                    const hasFisher = !statsUnavailable && isFiniteNumber(cell.fisher_p);
                                                    const isSignificant = hasFdr
                                                        ? cell.fdr_q! < 0.05
                                                        : hasFisher && cell.fisher_p! < 0.05;
                                                    const ciText = !statsUnavailable && isFiniteNumber(cell.ci_low) && isFiniteNumber(cell.ci_high)
                                                        ? `95% Clopper-Pearson CI [${formatPercent(cell.ci_low)}–${formatPercent(cell.ci_high)}]`
                                                        : 'CI unavailable';
                                                    const statsText = hasFdr
                                                        ? `, Fisher p=${formatPValue(cell.fisher_p)}, BH-FDR q=${formatPValue(cell.fdr_q)}`
                                                        : hasFisher
                                                            ? `, Fisher p=${formatPValue(cell.fisher_p)}`
                                                            : '';
                                                    const tooltip = `${row.canonical_label} (${run.job_name} · ${cell.residue}): ${cell.k}/${cell.n} (${formatPercent(cell.persistence)}), ${ciText}, min dist median ${formatNum(cell.min_dist_median, 2)} Å${statsText} — click to focus in 3D`;

                                                    return (
                                                        <td key={run.job_id}>
                                                            <button
                                                                type="button"
                                                                className="cohort-heatmap-btn"
                                                                style={colors}
                                                                title={tooltip}
                                                                aria-label={tooltip}
                                                                data-contact-cell="true"
                                                                data-aligned-pos={row.aligned_pos}
                                                                data-job-id={run.job_id}
                                                                data-res-num={resNumForFocus}
                                                                data-focused={isFocused ? 'true' : 'false'}
                                                                onClick={() => focusResidueInViewer({
                                                                    canonicalLabel: row.canonical_label,
                                                                    alignedPos: row.aligned_pos,
                                                                    chainId: chainForFocus,
                                                                    resNum: resNumForFocus,
                                                                    jobId: run.job_id,
                                                                    runName: run.job_name,
                                                                })}
                                                            >
                                                                <span>
                                                                    {cell.k}/{cell.n} ({formatPercent(cell.persistence)})
                                                                </span>
                                                                {cell.residue && cell.residue !== row.canonical_label && (
                                                                    <span className="text-[10px] opacity-85">{cell.residue}</span>
                                                                )}
                                                                {(hasFdr || hasFisher) && (
                                                                    <span
                                                                        className="cohort-q-badge"
                                                                        data-significant={isSignificant ? 'true' : 'false'}
                                                                    >
                                                                        {hasFdr ? `q=${formatPValue(cell.fdr_q)}` : `p=${formatPValue(cell.fisher_p)}`}
                                                                    </span>
                                                                )}
                                                            </button>
                                                        </td>
                                                    );
                                                })}
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                        )}
                    </section>

                    {/* 4. Apo-to-Holo ΔpLDDT / Absolute Aligned pLDDT Overlay */}
                    <section className="cohort-compare-card space-y-3" aria-label="Residue pLDDT overlay">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <div>
                                <h4 className="text-sm font-semibold text-white">
                                    {effectivePlddtMode === 'delta'
                                        ? 'Apo-to-Holo ΔpLDDT Overlay'
                                        : 'Aligned Residue pLDDT Overlay'}
                                </h4>
                                <p className="text-xs text-slate-400">
                                    {effectivePlddtMode === 'delta'
                                        ? 'Positive ΔpLDDT indicates local stabilization upon complex formation relative to the selected apo baseline.'
                                        : `Aligned anchor residue pLDDT profiles across runs (core threshold ${compareData.config?.plddt_threshold ?? plddtThreshold}).`}
                                </p>
                            </div>
                            {hasDeltaPlddt && (
                                <div className="inline-flex rounded-md border border-slate-700 bg-slate-900 p-0.5 text-xs">
                                    <button
                                        type="button"
                                        aria-pressed={effectivePlddtMode === 'delta'}
                                        onClick={() => setPlddtChartMode('delta')}
                                        className={effectivePlddtMode === 'delta'
                                            ? 'rounded bg-blue-600 px-2.5 py-1 font-medium text-white'
                                            : 'rounded px-2.5 py-1 text-slate-300 hover:text-white'}
                                    >
                                        ΔpLDDT (Holo − Apo)
                                    </button>
                                    <button
                                        type="button"
                                        aria-pressed={effectivePlddtMode === 'absolute'}
                                        onClick={() => setPlddtChartMode('absolute')}
                                        className={effectivePlddtMode === 'absolute'
                                            ? 'rounded bg-blue-600 px-2.5 py-1 font-medium text-white'
                                            : 'rounded px-2.5 py-1 text-slate-300 hover:text-white'}
                                    >
                                        Absolute pLDDT
                                    </button>
                                </div>
                            )}
                        </div>

                        <ResiduePlddtOverlayChart
                            rows={residuePlddt}
                            runs={runs}
                            runColorMap={runColorMap}
                            mode={effectivePlddtMode}
                            plddtThreshold={Number(compareData.config?.plddt_threshold ?? plddtThreshold)}
                            focusedAlignedPos={focusedResidue?.alignedPos ?? null}
                            onFocusResidue={(alignedPos, canonicalLabel) => {
                                if (!primaryRun) return;
                                const matchingContact = contacts.find((c) => c.aligned_pos === alignedPos);
                                const resNum = matchingContact?.per_run[primaryRun.job_id]?.res_num ?? alignedPos;
                                focusResidueInViewer({
                                    canonicalLabel,
                                    alignedPos,
                                    chainId: primaryRun.anchor_chain || anchorChain || 'A',
                                    resNum,
                                    jobId: primaryRun.job_id,
                                    runName: primaryRun.job_name,
                                });
                            }}
                        />
                    </section>

                    {/* 5. Stats Toolkit Analytics Section */}
                    <section className="cohort-compare-card space-y-3" aria-label="Stats Toolkit analytics" data-cohort-stats-section="true">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-2">
                                <h4 className="text-sm font-semibold text-white">Stats Toolkit Analytics</h4>
                                {statsToolkit?.status === 'ready' && (
                                    <span
                                        data-stats-toolkit-status="ready"
                                        className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 text-xs font-medium text-emerald-300"
                                    >
                                        Stats Toolkit: Ready
                                    </span>
                                )}
                                {statsToolkit?.status === 'partial' && (
                                    <span
                                        data-stats-toolkit-status="partial"
                                        className="rounded border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-xs font-medium text-amber-200"
                                    >
                                        Stats Toolkit: Partial
                                    </span>
                                )}
                                {statsUnavailable && (
                                    <span
                                        data-stats-toolkit-status="unavailable"
                                        className="rounded border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 text-xs font-medium text-rose-200"
                                    >
                                        Stats Toolkit: Unavailable
                                    </span>
                                )}
                            </div>
                            {statsRunIdForLink && (
                                <a
                                    href={`${mountedApplicationBase()}stats?run_id=${encodeURIComponent(statsRunIdForLink)}`}
                                    className="rounded border border-slate-600 px-2.5 py-1 text-xs text-sky-300 underline hover:text-sky-200"
                                >
                                    Open in Stats
                                </a>
                            )}
                        </div>

                        {statsUnavailable ? (
                            <div
                                role="status"
                                data-stats-toolkit-unavailable="true"
                                className="rounded-lg border border-rose-500/40 bg-rose-950/30 p-3 text-xs text-rose-100"
                            >
                                <div className="font-semibold">Stats Toolkit is unavailable</div>
                                <p className="mt-1 text-rose-200/90">
                                    {statsToolkit?.reason || 'BioModStack Stats Toolkit service could not be reached.'} Local statistical fallbacks are disabled by contract; 3D superposition, contact persistence counts (k/N), and aligned pLDDT overlays above remain fully interactive.
                                </p>
                            </div>
                        ) : (
                            <>
                                {statsToolkit?.status === 'partial' && statsToolkit.reason && (
                                    <p role="status" className="rounded border border-amber-500/40 bg-amber-950/30 px-3 py-2 text-xs text-amber-200">
                                        Partial Stats Toolkit result: {statsToolkit.reason}
                                    </p>
                                )}

                                {(statsToolkit?.tools_invoked?.length ?? 0) > 0 && (
                                    <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                                        <span className="text-slate-400">Tools invoked:</span>
                                        {statsToolkit!.tools_invoked.map((toolId) => (
                                            <span
                                                key={toolId}
                                                className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-slate-300"
                                            >
                                                {toolId}
                                            </span>
                                        ))}
                                    </div>
                                )}

                                <div className="cohort-stats-grid">
                                    {/* Correlations Card */}
                                    <div className="cohort-stats-subcard" data-stats-correlations="true">
                                        <h5 className="mb-2 text-xs font-semibold text-slate-100">
                                            Metric Correlations
                                            {typeof statsToolkit?.correlations?.method === 'string' && (
                                                <span className="ml-1.5 font-normal text-slate-400">({statsToolkit.correlations.method})</span>
                                            )}
                                        </h5>
                                        {correlationPairs.length === 0 ? (
                                            <p className="text-xs text-slate-400">No correlation pairs reported.</p>
                                        ) : (
                                            <div className="cohort-table-scroll">
                                                <table className="cohort-data-table">
                                                    <thead>
                                                        <tr>
                                                            <th>Pair</th>
                                                            <th>r / ρ</th>
                                                            <th>p / q</th>
                                                        </tr>
                                                    </thead>
                                                    <tbody>
                                                        {correlationPairs.slice(0, 10).map((pair) => (
                                                            <tr key={`${pair.var_a}:${pair.var_b}`}>
                                                                <td>
                                                                    {metricLabelForKey(pair.var_a)} × {metricLabelForKey(pair.var_b)}
                                                                </td>
                                                                <td className="font-mono">{formatNum(pair.statistic, 3)}</td>
                                                                <td className="font-mono">
                                                                    {formatPValue(pair.p_value)}
                                                                    {isFiniteNumber(pair.adjusted_p_value) && (
                                                                        <span className="ml-1 text-[11px] text-slate-400">(q={formatPValue(pair.adjusted_p_value)})</span>
                                                                    )}
                                                                </td>
                                                            </tr>
                                                        ))}
                                                    </tbody>
                                                </table>
                                            </div>
                                        )}
                                    </div>

                                    {/* Pareto Front Card */}
                                    <div className="cohort-stats-subcard" data-stats-pareto="true">
                                        <div className="mb-2 flex items-center justify-between gap-2">
                                            <h5 className="text-xs font-semibold text-slate-100">Pareto Front Ranks</h5>
                                            {isFiniteNumber(statsToolkit?.pareto?.pareto_count) && (
                                                <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 font-mono text-[11px] text-emerald-200">
                                                    {statsToolkit!.pareto.pareto_count} / {statsToolkit!.pareto.n_rows ?? models.length} front
                                                </span>
                                            )}
                                        </div>
                                        {paretoRows.length === 0 ? (
                                            <p className="text-xs text-slate-400">No Pareto ranking returned.</p>
                                        ) : (
                                            <div className="cohort-table-scroll">
                                                <table className="cohort-data-table">
                                                    <thead>
                                                        <tr>
                                                            <th>Rank</th>
                                                            <th>Model</th>
                                                            <th>Run</th>
                                                            <th>Desirability</th>
                                                        </tr>
                                                    </thead>
                                                    <tbody>
                                                        {paretoRows.map((row) => (
                                                            <tr key={row.key}>
                                                                <td className="font-mono font-semibold text-emerald-300">#{row.rank}</td>
                                                                <td>{row.label}</td>
                                                                <td>{row.runName}</td>
                                                                <td className="font-mono">{formatNum(row.desirability, 3)}</td>
                                                            </tr>
                                                        ))}
                                                    </tbody>
                                                </table>
                                            </div>
                                        )}
                                    </div>

                                    {/* PCA Summary Card */}
                                    <div className="cohort-stats-subcard" data-stats-pca="true">
                                        <h5 className="mb-2 text-xs font-semibold text-slate-100">PCA Summary</h5>
                                        <PcaSummaryCard
                                            pca={statsToolkit?.pca}
                                            models={models}
                                            runColorMap={runColorMap}
                                        />
                                    </div>
                                </div>
                            </>
                        )}
                    </section>
                </>
            )}
        </section>
    );
}

function DispersionStripPlot({
    runs,
    models,
    metricKey,
    uniqueSeeds,
    descriptiveByRun,
}: {
    runs: CohortRunSummary[];
    models: CohortModelEntry[];
    metricKey: DispersionMetricKey;
    uniqueSeeds: string[];
    descriptiveByRun?: Record<string, Record<string, unknown>>;
}) {
    const metricDef = DISPERSION_METRICS.find((m) => m.key === metricKey) ?? DISPERSION_METRICS[0]!;
    const values = models
        .map((model) => model[metricKey])
        .filter(isFiniteNumber);

    if (runs.length === 0 || values.length === 0) {
        return <p className="text-xs text-slate-400">No numeric values available for {metricDef.label}.</p>;
    }

    const minVal = Math.min(...values);
    const maxVal = Math.max(...values);
    const span = maxVal - minVal || 1;
    const pad = span * 0.08;
    const domainMin = minVal - pad;
    const domainMax = maxVal + pad;

    const width = 680;
    const leftMargin = 132;
    const rightMargin = 24;
    const topMargin = 18;
    const bottomMargin = 34;
    const trackHeight = 42;
    const height = topMargin + bottomMargin + runs.length * trackHeight;
    const plotWidth = width - leftMargin - rightMargin;

    const xScale = (val: number) => leftMargin + ((val - domainMin) / (domainMax - domainMin)) * plotWidth;
    const ticks = [0, 0.25, 0.5, 0.75, 1].map((frac) => domainMin + frac * (domainMax - domainMin));

    const seedColor = (seed: number | null): string => {
        const key = seed !== null && seed !== undefined ? String(seed) : 'unseeded';
        const idx = uniqueSeeds.indexOf(key);
        return SEED_COLORS[(idx >= 0 ? idx : 0) % SEED_COLORS.length]!;
    };

    return (
        <div className="cohort-svg-panel">
            <svg
                viewBox={`0 0 ${width} ${height}`}
                role="img"
                aria-label={`Per-seed dispersion strip plot for ${metricDef.label}`}
                data-cohort-dispersion-plot="true"
                className="cohort-svg-chart"
            >
                {/* Gridlines & X ticks */}
                {ticks.map((tick, idx) => {
                    const x = xScale(tick);
                    return (
                        <g key={idx}>
                            <line
                                x1={x}
                                y1={topMargin}
                                x2={x}
                                y2={height - bottomMargin}
                                stroke="rgba(148, 163, 184, 0.2)"
                                strokeDasharray="3 3"
                            />
                            <text
                                x={x}
                                y={height - bottomMargin + 16}
                                textAnchor="middle"
                                fill="#94a3b8"
                                fontSize="10"
                            >
                                {tick.toFixed(metricDef.digits)}
                            </text>
                        </g>
                    );
                })}

                <text
                    x={leftMargin + plotWidth / 2}
                    y={height - 4}
                    textAnchor="middle"
                    fill="#cbd5e1"
                    fontSize="11"
                >
                    {metricDef.label}{metricDef.unit ? ` (${metricDef.unit})` : ''}
                </text>

                {runs.map((run, runIdx) => {
                    const cy = topMargin + runIdx * trackHeight + trackHeight / 2;
                    const runModels = models.filter((m) => m.job_id === run.job_id && isFiniteNumber(m[metricKey]));
                    const desc = extractDescriptiveColumn(descriptiveByRun, run.job_id, metricKey);
                    const q1 = desc && isFiniteNumber(desc.q1) ? desc.q1 : null;
                    const q3 = desc && isFiniteNumber(desc.q3) ? desc.q3 : null;
                    const backendMedian =
                        metricKey === 'core_rmsd' ? run.core_rmsd_median
                            : metricKey === 'partner_lrmsd' ? run.partner_lrmsd_median
                                : metricKey === 'partner_tilt_deg' ? run.partner_tilt_deg_median
                                    : metricKey === 'iptm' ? run.iptm_median
                                        : metricKey === 'ptm' ? run.ptm_median
                                            : null;
                    const median = desc && isFiniteNumber(desc.median) ? desc.median : backendMedian;

                    return (
                        <g key={run.job_id}>
                            <line
                                x1={leftMargin}
                                y1={cy}
                                x2={width - rightMargin}
                                y2={cy}
                                stroke="rgba(148, 163, 184, 0.14)"
                            />
                            <text
                                x={leftMargin - 10}
                                y={cy + 4}
                                textAnchor="end"
                                fill="#e2e8f0"
                                fontSize="11"
                                fontWeight="600"
                            >
                                {run.job_name.length > 16 ? `${run.job_name.slice(0, 15)}…` : run.job_name}
                            </text>

                            {/* Stats Toolkit IQR band */}
                            {q1 !== null && q3 !== null && (
                                <rect
                                    x={xScale(q1)}
                                    y={cy - 10}
                                    width={Math.max(2, xScale(q3) - xScale(q1))}
                                    height={20}
                                    rx={3}
                                    fill="rgba(56, 189, 248, 0.16)"
                                    stroke="rgba(56, 189, 248, 0.5)"
                                />
                            )}

                            {/* Median tick */}
                            {isFiniteNumber(median) && (
                                <line
                                    x1={xScale(median)}
                                    y1={cy - 13}
                                    x2={xScale(median)}
                                    y2={cy + 13}
                                    stroke="#f8fafc"
                                    strokeWidth={2}
                                />
                            )}

                            {/* Individual seed/sample points */}
                            {runModels.map((model, idx) => {
                                const val = model[metricKey]!;
                                const seedIndex = uniqueSeeds.indexOf(
                                    model.seed !== null && model.seed !== undefined ? String(model.seed) : 'unseeded',
                                );
                                const jitter = ((seedIndex >= 0 ? seedIndex : idx) % 5 - 2) * 3.8 + ((idx % 3) - 1) * 1.4;
                                return (
                                    <circle
                                        key={model.design_id}
                                        cx={xScale(val)}
                                        cy={cy + jitter}
                                        r={4}
                                        fill={seedColor(model.seed)}
                                        fillOpacity={0.88}
                                        stroke="#0f172a"
                                        strokeWidth={0.8}
                                        data-model-point={model.design_id}
                                        data-seed={model.seed !== null && model.seed !== undefined ? String(model.seed) : 'unseeded'}
                                    >
                                        <title>
                                            {`${run.job_name} · ${model.display_label} (seed ${model.seed ?? '—'}): ${val.toFixed(metricDef.digits)}${metricDef.unit ? ` ${metricDef.unit}` : ''}`}
                                        </title>
                                    </circle>
                                );
                            })}
                        </g>
                    );
                })}
            </svg>

            {uniqueSeeds.length > 0 && (
                <div className="mt-1 flex flex-wrap items-center gap-3 text-[11px] text-slate-400">
                    <span>Seeds:</span>
                    {uniqueSeeds.slice(0, 8).map((seed, idx) => (
                        <span key={seed} className="inline-flex items-center gap-1">
                            <span
                                className="cohort-run-swatch"
                                style={{ backgroundColor: SEED_COLORS[idx % SEED_COLORS.length] }}
                                aria-hidden="true"
                            />
                            <span>{seed === 'unseeded' ? 'Unseeded' : `s${seed}`}</span>
                        </span>
                    ))}
                </div>
            )}
        </div>
    );
}

function ResiduePlddtOverlayChart({
    rows,
    runs,
    runColorMap,
    mode,
    plddtThreshold,
    focusedAlignedPos,
    onFocusResidue,
}: {
    rows: CohortCompareResponse['residue_plddt'];
    runs: CohortRunSummary[];
    runColorMap: ReadonlyMap<string, string>;
    mode: 'delta' | 'absolute';
    plddtThreshold: number;
    focusedAlignedPos: number | null;
    onFocusResidue: (alignedPos: number, canonicalLabel: string) => void;
}) {
    if (rows.length === 0 || runs.length === 0) {
        return <p className="text-xs text-slate-400">No aligned per-residue pLDDT profile returned.</p>;
    }

    const sortedRows = [...rows].sort((a, b) => a.aligned_pos - b.aligned_pos);
    const allValues: number[] = [];
    for (const row of sortedRows) {
        const source = mode === 'delta' ? row.per_run_delta_plddt : row.per_run_plddt;
        for (const run of runs) {
            const val = source?.[run.job_id];
            if (isFiniteNumber(val)) allValues.push(val);
        }
    }
    if (allValues.length === 0) {
        return (
            <p className="text-xs text-slate-400">
                {mode === 'delta'
                    ? 'Select an apo baseline job to compute apo-to-holo ΔpLDDT.'
                    : 'Per-residue pLDDT values are unavailable.'}
            </p>
        );
    }

    let yMin = 0;
    let yMax = 100;
    if (mode === 'delta') {
        const maxAbs = Math.max(5, ...allValues.map((v) => Math.abs(v)));
        const bound = Math.ceil(maxAbs / 5) * 5;
        yMin = -bound;
        yMax = bound;
    }

    const width = 720;
    const height = 240;
    const leftMargin = 48;
    const rightMargin = 20;
    const topMargin = 16;
    const bottomMargin = 38;
    const plotWidth = width - leftMargin - rightMargin;
    const plotHeight = height - topMargin - bottomMargin;

    const xScale = (idx: number) => (
        sortedRows.length <= 1
            ? leftMargin + plotWidth / 2
            : leftMargin + (idx / (sortedRows.length - 1)) * plotWidth
    );
    const yScale = (val: number) => topMargin + ((yMax - val) / (yMax - yMin || 1)) * plotHeight;

    const yTicks = mode === 'delta'
        ? [yMin, yMin / 2, 0, yMax / 2, yMax]
        : [0, 25, 50, 75, 100];
    const xTickStep = Math.max(1, Math.ceil(sortedRows.length / 8));

    return (
        <div className="space-y-2">
            <div className="cohort-svg-panel">
                <svg
                    viewBox={`0 0 ${width} ${height}`}
                    role="img"
                    aria-label={mode === 'delta' ? 'Apo-to-holo delta pLDDT chart' : 'Aligned residue pLDDT chart'}
                    data-cohort-plddt-chart={mode}
                    className="cohort-svg-chart"
                >
                    {yTicks.map((tick, idx) => {
                        const y = yScale(tick);
                        return (
                            <g key={idx}>
                                <line
                                    x1={leftMargin}
                                    y1={y}
                                    x2={width - rightMargin}
                                    y2={y}
                                    stroke={tick === 0 && mode === 'delta' ? 'rgba(248, 250, 252, 0.5)' : 'rgba(148, 163, 184, 0.18)'}
                                    strokeDasharray={tick === 0 && mode === 'delta' ? '4 3' : '2 3'}
                                />
                                <text x={leftMargin - 8} y={y + 3} textAnchor="end" fill="#94a3b8" fontSize="10">
                                    {tick > 0 && mode === 'delta' ? `+${tick.toFixed(0)}` : tick.toFixed(0)}
                                </text>
                            </g>
                        );
                    })}

                    {mode === 'absolute' && plddtThreshold > 0 && plddtThreshold < 100 && (
                        <line
                            x1={leftMargin}
                            y1={yScale(plddtThreshold)}
                            x2={width - rightMargin}
                            y2={yScale(plddtThreshold)}
                            stroke="rgba(245, 158, 11, 0.55)"
                            strokeDasharray="5 3"
                        />
                    )}

                    {/* X ticks */}
                    {sortedRows.map((row, idx) => {
                        if (idx % xTickStep !== 0 && idx !== sortedRows.length - 1) return null;
                        const x = xScale(idx);
                        return (
                            <text
                                key={row.aligned_pos}
                                x={x}
                                y={height - bottomMargin + 16}
                                textAnchor="middle"
                                fill="#94a3b8"
                                fontSize="10"
                            >
                                {row.canonical_label}
                            </text>
                        );
                    })}

                    {/* Focused residue vertical guide */}
                    {focusedAlignedPos !== null && (() => {
                        const focusIdx = sortedRows.findIndex((r) => r.aligned_pos === focusedAlignedPos);
                        if (focusIdx < 0) return null;
                        const fx = xScale(focusIdx);
                        return (
                            <line
                                x1={fx}
                                y1={topMargin}
                                x2={fx}
                                y2={height - bottomMargin}
                                stroke="#f59e0b"
                                strokeWidth={1.5}
                                strokeDasharray="3 2"
                            />
                        );
                    })()}

                    {/* Per-run series paths */}
                    {runs.map((run) => {
                        const color = runColorMap.get(run.job_id) ?? RUN_PALETTE[0];
                        const segments: string[] = [];
                        let currentSegment: string[] = [];
                        sortedRows.forEach((row, idx) => {
                            const source = mode === 'delta' ? row.per_run_delta_plddt : row.per_run_plddt;
                            const val = source?.[run.job_id];
                            if (isFiniteNumber(val)) {
                                const cmd = currentSegment.length === 0 ? 'M' : 'L';
                                currentSegment.push(`${cmd}${xScale(idx).toFixed(1)},${yScale(val).toFixed(1)}`);
                            } else if (currentSegment.length > 0) {
                                segments.push(currentSegment.join(' '));
                                currentSegment = [];
                            }
                        });
                        if (currentSegment.length > 0) segments.push(currentSegment.join(' '));
                        const d = segments.join(' ');
                        if (!d) return null;
                        return (
                            <g key={run.job_id} data-plddt-series={run.job_id}>
                                <path d={d} fill="none" stroke={color} strokeWidth={2} strokeLinejoin="round" />
                                {sortedRows.map((row, idx) => {
                                    // For long chains (>60 residues), keep transparent click hit targets while rendering visible dots on stride/focus.
                                    const source = mode === 'delta' ? row.per_run_delta_plddt : row.per_run_plddt;
                                    const val = source?.[run.job_id];
                                    if (!isFiniteNumber(val)) return null;
                                    const isFocused = focusedAlignedPos === row.aligned_pos;
                                    const showDot = sortedRows.length <= 60 || isFocused;
                                    return (
                                        <circle
                                            key={`${run.job_id}:${row.aligned_pos}`}
                                            cx={xScale(idx)}
                                            cy={yScale(val)}
                                            r={isFocused ? 4.5 : showDot ? 2.6 : 4}
                                            fill={showDot ? color : 'transparent'}
                                            style={{ cursor: 'pointer' }}
                                            onClick={() => onFocusResidue(row.aligned_pos, row.canonical_label)}
                                        >
                                            <title>
                                                {`${run.job_name} · ${row.canonical_label}: ${mode === 'delta' ? 'ΔpLDDT ' : 'pLDDT '}${val > 0 && mode === 'delta' ? '+' : ''}${val.toFixed(1)}`}
                                            </title>
                                        </circle>
                                    );
                                })}
                            </g>
                        );
                    })}

                    <text
                        x={leftMargin + plotWidth / 2}
                        y={height - 6}
                        textAnchor="middle"
                        fill="#cbd5e1"
                        fontSize="11"
                    >
                        Aligned canonical residue
                    </text>
                </svg>
            </div>

            <div className="flex flex-wrap items-center gap-3 text-xs text-slate-300">
                {runs.map((run) => (
                    <span key={run.job_id} className="inline-flex items-center gap-1.5">
                        <span
                            className="cohort-run-swatch"
                            style={{ backgroundColor: runColorMap.get(run.job_id) ?? RUN_PALETTE[0] }}
                            aria-hidden="true"
                        />
                        <span>{run.job_name}</span>
                    </span>
                ))}
            </div>
        </div>
    );
}

function PcaSummaryCard({
    pca,
    models,
    runColorMap,
}: {
    pca: CohortCompareResponse['stats_toolkit']['pca'] | undefined;
    models: CohortModelEntry[];
    runColorMap: ReadonlyMap<string, string>;
}) {
    const evr = Array.isArray(pca?.explained_variance_ratio) ? pca.explained_variance_ratio : [];
    const cum = Array.isArray(pca?.cumulative_explained_variance_ratio) ? pca.cumulative_explained_variance_ratio : [];
    const scores = Array.isArray(pca?.plot_scores) && pca.plot_scores.length > 0
        ? pca.plot_scores
        : Array.isArray(pca?.scores)
            ? pca.scores
            : [];
    const featureNames = Array.isArray(pca?.feature_names) ? pca.feature_names : [];
    const loadings = Array.isArray(pca?.loadings) ? pca.loadings : [];

    if (evr.length === 0 && scores.length === 0) {
        return <p className="text-xs text-slate-400">No PCA projection returned.</p>;
    }

    const has2dScores = scores.length > 0 && scores.every((row) => Array.isArray(row) && row.length >= 2 && isFiniteNumber(row[0]) && isFiniteNumber(row[1]));

    return (
        <div className="space-y-3 text-xs">
            <div className="flex flex-wrap gap-3 text-[11px] text-slate-400">
                {isFiniteNumber(pca?.n_samples) && <span>n={pca!.n_samples} models</span>}
                {isFiniteNumber(pca?.n_features) && <span>{pca!.n_features} features</span>}
                {isFiniteNumber(pca?.n_components) && <span>{pca!.n_components} PCs</span>}
            </div>

            {evr.length > 0 && (
                <div className="space-y-1.5">
                    {evr.slice(0, 4).map((ratio, idx) => (
                        <div key={idx} className="space-y-0.5">
                            <div className="flex justify-between font-mono text-[11px]">
                                <span className="text-slate-200">PC{idx + 1}</span>
                                <span className="text-slate-300">
                                    {formatPercent(ratio, 1)}
                                    {isFiniteNumber(cum[idx]) ? ` (cum ${formatPercent(cum[idx], 1)})` : ''}
                                </span>
                            </div>
                            <div className="cohort-pca-bar-track">
                                <div
                                    className="cohort-pca-bar-fill"
                                    style={{ width: `${Math.max(2, Math.min(100, ratio * 100))}%` }}
                                />
                            </div>
                        </div>
                    ))}
                </div>
            )}

            {has2dScores && (() => {
                const xs = scores.map((s) => s[0]!);
                const ys = scores.map((s) => s[1]!);
                const minX = Math.min(...xs);
                const maxX = Math.max(...xs);
                const minY = Math.min(...ys);
                const maxY = Math.max(...ys);
                const spanX = maxX - minX || 1;
                const spanY = maxY - minY || 1;
                const w = 240;
                const h = 140;
                const pad = 18;
                const sx = (v: number) => pad + ((v - minX) / spanX) * (w - pad * 2);
                const sy = (v: number) => h - pad - ((v - minY) / spanY) * (h - pad * 2);
                return (
                    <svg viewBox={`0 0 ${w} ${h}`} role="img" aria-label="PCA PC1 vs PC2 score plot" className="cohort-svg-chart rounded bg-slate-950/60">
                        <line x1={pad} y1={h / 2} x2={w - pad} y2={h / 2} stroke="rgba(148,163,184,0.18)" strokeDasharray="2 2" />
                        <line x1={w / 2} y1={pad} x2={w / 2} y2={h - pad} stroke="rgba(148,163,184,0.18)" strokeDasharray="2 2" />
                        {scores.map((row, idx) => {
                            const jobId = Array.isArray(pca?.job_ids) ? pca.job_ids[idx] : models[idx]?.job_id;
                            const color = (jobId ? runColorMap.get(jobId) : undefined) ?? RUN_PALETTE[0];
                            return (
                                <circle
                                    key={idx}
                                    cx={sx(row[0]!)}
                                    cy={sy(row[1]!)}
                                    r={3.2}
                                    fill={color}
                                    fillOpacity={0.85}
                                >
                                    <title>{`PC1=${row[0]!.toFixed(2)}, PC2=${row[1]!.toFixed(2)}`}</title>
                                </circle>
                            );
                        })}
                        <text x={w - pad} y={h - 4} textAnchor="end" fill="#94a3b8" fontSize="9">PC1</text>
                        <text x={pad + 2} y={pad - 5} fill="#94a3b8" fontSize="9">PC2</text>
                    </svg>
                );
            })()}

            {featureNames.length > 0 && Array.isArray(loadings[0]) && (
                <div className="text-[11px] text-slate-400">
                    Top PC1 loadings:{' '}
                    {featureNames
                        .map((name, idx) => ({ name, val: loadings[0]![idx] ?? 0 }))
                        .sort((a, b) => Math.abs(b.val) - Math.abs(a.val))
                        .slice(0, 3)
                        .map((item) => `${metricLabelForKey(item.name)} (${item.val >= 0 ? '+' : ''}${item.val.toFixed(2)})`)
                        .join(', ')}
                </div>
            )}
        </div>
    );
}
