import React, { act, type ReactElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
    ProteinAdvancedStatsPanel,
    type ProteinAdvancedStatsJobOption,
} from '../../src/features/analytics/ProteinAdvancedStatsPanel';
import {
    buildStatsToolkitRunUrl,
    type CalibrationScreeningResponse,
    type EnsembleInferenceResponse,
    type PairedCompareResponse,
    type ProteinStatsCapabilitiesResponse,
} from '../../src/features/analytics/proteinAdvancedStatsApi';

const SAMPLE_JOBS: ProteinAdvancedStatsJobOption[] = [
    { id: 'job-ba', name: '22_Ba', model_id: 'boltz2', design_count: 25 },
    { id: 'job-bb', name: '24_Bb', model_id: 'boltz2', design_count: 25 },
    { id: 'job-neg', name: '25_NegCtrl', model_id: 'boltz2', design_count: 20 },
];

const READY_CAPABILITIES: ProteinStatsCapabilitiesResponse = {
    stats_toolkit_status: 'ready',
    reason: null,
    available_tools: [
        'models.linear_mixed_effects',
        'inference.bootstrap_interval',
        'inference.permutation_test',
        'inference.distribution_comparison',
        'inference.adjust_p_values',
        'inference.wilcoxon_signed_rank',
        'inference.paired_t',
        'ranking.classification_metrics',
        'inference.hypergeometric_enrichment',
        'models.logistic_regression',
        'models.robust_linear',
    ],
    missing_tools: [],
};

const ENSEMBLE_RESPONSE: EnsembleInferenceResponse = {
    stats_toolkit_status: 'ready',
    reason: null,
    metric: 'iptm',
    reference_job_id: 'job-ba',
    random_effect: 'seed',
    groups: [
        {
            job_id: 'job-ba',
            job_name: '22_Ba',
            n_observations: 25,
            n_clusters: 5,
            bootstrap_ci: {
                estimate: 0.87,
                ci_low: 0.85,
                ci_high: 0.89,
                statistic: 'median',
                stats_run: { run_id: 'run-boot-ba', workspace_id: 'ws-1', tool_id: 'inference.bootstrap_interval' },
            },
        },
        {
            job_id: 'job-bb',
            job_name: '24_Bb',
            n_observations: 25,
            n_clusters: 5,
            bootstrap_ci: {
                estimate: 0.81,
                ci_low: 0.78,
                ci_high: 0.84,
                statistic: 'median',
                stats_run: { run_id: 'run-boot-bb', workspace_id: 'ws-1', tool_id: 'inference.bootstrap_interval' },
            },
        },
    ],
    mixed_effects: {
        status: 'completed',
        reason: null,
        fixed_effects: [
            {
                term: 'Intercept',
                estimate: 0.8712,
                std_error: 0.0114,
                t_value: 76.42,
                p_value: 0.00001,
                ci_low: 0.849,
                ci_high: 0.893,
            },
            {
                term: 'group[24_Bb]',
                estimate: -0.0615,
                std_error: 0.0162,
                t_value: -3.796,
                p_value: 0.0012,
                ci_low: -0.093,
                ci_high: -0.03,
            },
        ],
        random_effect_variance: 0.0018,
        residual_variance: 0.0042,
        icc: 0.3,
        raw_result: {},
        stats_run: { run_id: 'run-lmm-1', workspace_id: 'ws-1', tool_id: 'models.linear_mixed_effects' },
    },
    pairwise_vs_reference: [
        {
            job_id: 'job-bb',
            job_name: '24_Bb',
            permutation_p: 0.012,
            permutation_fdr_q: 0.024,
            effect_diff: -0.06,
            wasserstein_distance: 0.058,
            ks_statistic: 0.44,
            ks_p: 0.018,
            js_divergence: 0.21,
            stats_runs: {
                permutation: { run_id: 'run-perm-1', tool_id: 'inference.permutation_test' },
                distribution: { run_id: 'run-dist-1', tool_id: 'inference.distribution_comparison' },
                fdr: { run_id: 'run-fdr-1', tool_id: 'inference.adjust_p_values' },
            },
        },
    ],
    tools_invoked: [
        'models.linear_mixed_effects',
        'inference.bootstrap_interval',
        'inference.permutation_test',
        'inference.distribution_comparison',
        'inference.adjust_p_values',
    ],
};

const PAIRED_RESPONSE: PairedCompareResponse = {
    stats_toolkit_status: 'ready',
    reason: null,
    label_a: 'Apo',
    label_b: 'Holo',
    metric: 'iptm',
    n_pairs: 3,
    pairs: [
        { pair_id: 'Ba', value_a: 0.72, value_b: 0.87, delta: 0.15 },
        { pair_id: 'Bb', value_a: 0.65, value_b: 0.79, delta: 0.14 },
        { pair_id: 'Bc', value_a: 0.78, value_b: 0.75, delta: -0.03 },
    ],
    wilcoxon: {
        statistic: 2.0,
        p_value: 0.009,
        raw_result: {},
        stats_run: { run_id: 'run-wilcoxon-1', tool_id: 'inference.wilcoxon_signed_rank' },
    },
    paired_t: {
        statistic: 3.8,
        p_value: 0.004,
        ci_low: 0.06,
        ci_high: 0.22,
        raw_result: {},
        stats_run: { run_id: 'run-paired-t-1', tool_id: 'inference.paired_t' },
    },
    delta_bootstrap_ci: {
        estimate: 0.14,
        ci_low: 0.07,
        ci_high: 0.21,
        stats_run: { run_id: 'run-delta-ci-1', tool_id: 'inference.bootstrap_interval' },
    },
    tools_invoked: ['inference.wilcoxon_signed_rank', 'inference.paired_t', 'inference.bootstrap_interval'],
};

const CALIBRATION_RESPONSE: CalibrationScreeningResponse = {
    stats_toolkit_status: 'ready',
    reason: null,
    n_total: 50,
    n_positive: 20,
    n_negative: 30,
    classification_leaderboard: [
        {
            metric: 'iptm',
            roc_auc: 0.91,
            roc_auc_ci_low: 0.82,
            roc_auc_ci_high: 0.98,
            pr_auc: 0.88,
            youden_j: 0.72,
            optimal_threshold: 0.79,
            enrichment_factors: { top_20pct: 2.5 },
            raw_result: {},
            stats_run: { run_id: 'run-cls-iptm', tool_id: 'ranking.classification_metrics' },
        },
    ],
    enrichment: {
        status: 'completed',
        category: 'scaffold_A',
        p_value: 0.003,
        fold_enrichment: 2.6,
        raw_result: {},
        stats_run: { run_id: 'run-enrich-1', tool_id: 'inference.hypergeometric_enrichment' },
    },
    logistic_regression: {
        status: 'completed',
        odds_ratios: [
            { feature: 'iptm', odds_ratio: 4.25, ci_low: 1.9, ci_high: 9.5, p_value: 0.0014 },
        ],
        raw_result: {},
        stats_run: { run_id: 'run-logit-1', tool_id: 'models.logistic_regression' },
    },
    robust_linear: {
        status: 'completed',
        metric: 'iptm',
        slope: 2.145,
        intercept: -0.412,
        raw_result: {},
        stats_run: { run_id: 'run-robust-1', tool_id: 'models.robust_linear' },
    },
    tools_invoked: [
        'ranking.classification_metrics',
        'inference.hypergeometric_enrichment',
        'models.logistic_regression',
        'models.robust_linear',
    ],
};

function jsonResponse(body: unknown, status = 200): Response {
    return new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
    });
}

let host: HTMLDivElement | null = null;
let root: Root | null = null;

afterEach(async () => {
    if (root) {
        await act(async () => {
            root?.unmount();
        });
        root = null;
    }
    host?.remove();
    host = null;
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

async function mount(node: ReactElement) {
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);
    await act(async () => {
        root?.render(node);
    });
}

function setInputValue(el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement, value: string) {
    const proto =
        el instanceof HTMLSelectElement
            ? HTMLSelectElement.prototype
            : el instanceof HTMLTextAreaElement
                ? HTMLTextAreaElement.prototype
                : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
    setter?.call(el, value);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
}

function clickButtonByText(container: HTMLElement, text: string) {
    const btn = Array.from(container.querySelectorAll('button')).find((b) =>
        b.textContent?.trim().includes(text),
    );
    if (!btn) {
        throw new Error(`Button containing "${text}" not found`);
    }
    btn.click();
}

describe('ProteinAdvancedStatsPanel', () => {
    it('builds mount-relative /stats?run_id=... provenance links', () => {
        expect(buildStatsToolkitRunUrl('run-abc-123')).toBe('/stats?run_id=run-abc-123');
        expect(buildStatsToolkitRunUrl('run with space')).toBe('/stats?run_id=run%20with%20space');
        expect(buildStatsToolkitRunUrl('')).toBeNull();
        expect(buildStatsToolkitRunUrl(null)).toBeNull();
    });

    it('starts collapsed without firing requests, then expands and renders Ensemble Inference with provenance links', async () => {
        const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
            const url = String(input);
            if (url.endsWith('/api/analytics/protein-stats/capabilities')) {
                return jsonResponse(READY_CAPABILITIES);
            }
            if (url.endsWith('/api/analytics/protein-stats/ensemble-inference')) {
                const body = JSON.parse(String(init?.body ?? '{}'));
                expect(body).toMatchObject({
                    job_ids: ['job-ba', 'job-bb'],
                    reference_job_id: 'job-ba',
                    metric: 'ptm',
                    random_effect: 'parent_design',
                });
                return jsonResponse(ENSEMBLE_RESPONSE);
            }
            throw new Error(`Unexpected fetch: ${url}`);
        });
        vi.stubGlobal('fetch', fetchMock);

        await mount(
            <ProteinAdvancedStatsPanel
                jobs={SAMPLE_JOBS}
                selectedJobIds={['job-ba', 'job-bb']}
                referenceJobId="job-ba"
                defaultMetric="iptm"
            />,
        );

        // Starts collapsed and makes zero network requests until expanded
        expect(fetchMock).not.toHaveBeenCalled();
        expect(host?.querySelector('[role="tablist"]')).toBeNull();

        // Expand panel
        const disclosure = host?.querySelector<HTMLButtonElement>('[data-pas-disclosure="true"]');
        expect(disclosure).not.toBeNull();
        await act(async () => {
            disclosure?.click();
        });
        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(host?.textContent).toContain('Stats Toolkit ready');

        // Change metric & random effect, then click Run
        const metricSelect = host?.querySelector<HTMLSelectElement>('select[aria-label="Ensemble metric"]');
        const reSelect = host?.querySelector<HTMLSelectElement>('select[aria-label="Random effect"]');
        await act(async () => {
            setInputValue(metricSelect!, 'ptm');
            setInputValue(reSelect!, 'parent_design');
        });
        await act(async () => {
            clickButtonByText(host!, 'Run Ensemble Inference');
        });

        // Mixed-Effects fixed effects & ICC card
        expect(host?.textContent).toContain('0.300');
        expect(host?.textContent).toContain('0.0018');
        expect(host?.textContent).toContain('0.0042');
        expect(host?.textContent).toContain('group[24_Bb]');
        expect(host?.textContent).toContain('-0.0615');

        // Bootstrap 95% CI SVG strip across groups
        const bootSvg = host?.querySelector('[data-bootstrap-ci-svg="true"]');
        expect(bootSvg).not.toBeNull();
        expect(bootSvg?.querySelectorAll('[data-ci-group]').length).toBe(2);

        // Pairwise vs Reference table (Permutation p, BH-FDR q, Wasserstein, KS, JS)
        const pairwiseCard = host?.querySelector('[data-pas-pairwise-card="true"]');
        expect(pairwiseCard?.textContent).toContain('0.0120');
        expect(pairwiseCard?.textContent).toContain('0.0240');
        expect(pairwiseCard?.textContent).toContain('0.0580');
        expect(pairwiseCard?.textContent).toContain('0.440 / 0.0180');
        expect(pairwiseCard?.textContent).toContain('0.2100');

        // /stats?run_id=... provenance links
        const statsLinks = Array.from(host?.querySelectorAll<HTMLAnchorElement>('a[data-open-in-stats="true"]') ?? []);
        const hrefs = statsLinks.map((a) => a.getAttribute('href'));
        expect(hrefs).toContain('/stats?run_id=run-lmm-1');
        expect(hrefs).toContain('/stats?run_id=run-boot-ba');
        expect(hrefs).toContain('/stats?run_id=run-boot-bb');
        expect(hrefs).toContain('/stats?run_id=run-perm-1');
        expect(hrefs).toContain('/stats?run_id=run-dist-1');
        expect(hrefs).toContain('/stats?run_id=run-fdr-1');
    });

    it('runs Paired Comparison in both job-pair and pasted-numeric modes with slope/delta SVG and provenance links', async () => {
        const requests: Array<{ url: string; body: unknown }> = [];
        const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
            const url = String(input);
            if (url.endsWith('/api/analytics/protein-stats/capabilities')) {
                return jsonResponse(READY_CAPABILITIES);
            }
            if (url.endsWith('/api/analytics/protein-stats/paired-compare')) {
                requests.push({ url, body: JSON.parse(String(init?.body ?? '{}')) });
                return jsonResponse(PAIRED_RESPONSE);
            }
            throw new Error(`Unexpected fetch: ${url}`);
        });
        vi.stubGlobal('fetch', fetchMock);

        await mount(
            <ProteinAdvancedStatsPanel
                jobs={SAMPLE_JOBS}
                selectedJobIds={['job-ba', 'job-bb']}
                defaultExpanded
            />,
        );

        // Switch to Paired Comparison tab
        await act(async () => {
            clickButtonByText(host!, 'Paired Comparison');
        });

        // Run default job-pair builder
        await act(async () => {
            clickButtonByText(host!, 'Run Paired Comparison');
        });
        expect(requests).toHaveLength(1);
        expect(requests[0].body).toMatchObject({
            label_a: 'Apo',
            label_b: 'Holo',
            metric: 'iptm',
            pairs: [{ pair_id: 'pair_1', job_id_a: 'job-ba', job_id_b: 'job-bb', value_a: null, value_b: null }],
        });

        // Wilcoxon, Paired t-test, Bootstrap Delta CI cards & SVG slope/delta chart
        expect(host?.querySelector('[data-pas-wilcoxon-card="true"]')?.textContent).toContain('0.0090');
        expect(host?.querySelector('[data-pas-paired-t-card="true"]')?.textContent).toContain('3.800');
        expect(host?.querySelector('[data-pas-paired-t-card="true"]')?.textContent).toContain('0.0040');
        expect(host?.querySelector('[data-pas-delta-ci-card="true"]')?.textContent).toContain('+0.140');
        const slopeSvg = host?.querySelector('[data-paired-slope-svg="true"]');
        expect(slopeSvg).not.toBeNull();
        expect(slopeSvg?.querySelectorAll('[data-paired-row]').length).toBe(3);

        const hrefs = Array.from(host?.querySelectorAll<HTMLAnchorElement>('a[data-open-in-stats="true"]') ?? []).map(
            (a) => a.getAttribute('href'),
        );
        expect(hrefs).toContain('/stats?run_id=run-wilcoxon-1');
        expect(hrefs).toContain('/stats?run_id=run-paired-t-1');
        expect(hrefs).toContain('/stats?run_id=run-delta-ci-1');

        // Switch to Paste Numeric Pairs mode and submit two-column numeric pairs
        await act(async () => {
            clickButtonByText(host!, 'Paste Numeric Pairs');
        });
        const textarea = host?.querySelector<HTMLTextAreaElement>('textarea[aria-label="Paste paired numeric values"]');
        expect(textarea).not.toBeNull();
        await act(async () => {
            setInputValue(textarea!, '0.72, 0.87\n0.65, 0.79');
        });
        await act(async () => {
            clickButtonByText(host!, 'Run Paired Comparison');
        });
        expect(requests).toHaveLength(2);
        expect(requests[1].body).toMatchObject({
            pairs: [
                { pair_id: 'pair_1', job_id_a: null, job_id_b: null, value_a: 0.72, value_b: 0.87 },
                { pair_id: 'pair_2', job_id_a: null, job_id_b: null, value_a: 0.65, value_b: 0.79 },
            ],
        });
    });

    it('runs Control Calibration & Enrichment with control tagging, pasted assay CSV, leaderboard, enrichment, logistic, and robust cards', async () => {
        let capturedPayload: unknown = null;
        const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
            const url = String(input);
            if (url.endsWith('/api/analytics/protein-stats/capabilities')) {
                return jsonResponse(READY_CAPABILITIES);
            }
            if (url.endsWith('/api/analytics/protein-stats/calibration-screening')) {
                capturedPayload = JSON.parse(String(init?.body ?? '{}'));
                return jsonResponse(CALIBRATION_RESPONSE);
            }
            throw new Error(`Unexpected fetch: ${url}`);
        });
        vi.stubGlobal('fetch', fetchMock);

        await mount(
            <ProteinAdvancedStatsPanel
                jobs={SAMPLE_JOBS}
                selectedJobIds={['job-ba', 'job-neg']}
                defaultExpanded
            />,
        );

        await act(async () => {
            clickButtonByText(host!, 'Control Calibration');
        });

        const posCheckbox = host?.querySelector<HTMLInputElement>('input[aria-label="Tag 22_Ba as Known Positive"]');
        const negCheckbox = host?.querySelector<HTMLInputElement>('input[aria-label="Tag 25_NegCtrl as Negative Control"]');
        const catInput = host?.querySelector<HTMLInputElement>('input[aria-label="Enrichment category"]');
        const csvArea = host?.querySelector<HTMLTextAreaElement>('textarea[aria-label="Paste CSV/TSV assay values"]');

        await act(async () => {
            posCheckbox?.click();
            negCheckbox?.click();
            setInputValue(catInput!, 'scaffold_A');
            setInputValue(
                csvArea!,
                'record_id,label_positive,assay_value,category,iptm,ptm\nr1,true,1.8,scaffold_A,0.88,0.84',
            );
        });

        await act(async () => {
            clickButtonByText(host!, 'Run Control Calibration');
        });

        expect(capturedPayload).toMatchObject({
            positive_job_ids: ['job-ba'],
            negative_job_ids: ['job-neg'],
            enrichment_category: 'scaffold_A',
            records: [
                {
                    record_id: 'r1',
                    label_positive: true,
                    assay_value: 1.8,
                    category: 'scaffold_A',
                    metrics: { iptm: 0.88, ptm: 0.84 },
                },
            ],
        });

        // Classification leaderboard (ROC-AUC DeLong CI, PR-AUC, Youden J, Optimal Cutoff)
        const leaderboard = host?.querySelector('[data-pas-calibration-leaderboard="true"]');
        expect(leaderboard?.textContent).toContain('0.910 [0.820, 0.980]');
        expect(leaderboard?.textContent).toContain('0.880');
        expect(leaderboard?.textContent).toContain('0.720');
        expect(leaderboard?.textContent).toContain('0.790');
        expect(leaderboard?.textContent).toContain('top_20pct: 2.50x');

        // Enrichment, Logistic Regression, Robust Linear cards
        expect(host?.querySelector('[data-pas-enrichment-card="true"]')?.textContent).toContain('scaffold_A');
        expect(host?.querySelector('[data-pas-enrichment-card="true"]')?.textContent).toContain('2.60x');
        expect(host?.querySelector('[data-pas-enrichment-card="true"]')?.textContent).toContain('0.0030');
        expect(host?.querySelector('[data-pas-logistic-card="true"]')?.textContent).toContain('4.250');
        expect(host?.querySelector('[data-pas-robust-linear-card="true"]')?.textContent).toContain('2.1450');
        expect(host?.querySelector('[data-pas-robust-linear-card="true"]')?.textContent).toContain('-0.4120');

        // Provenance links
        const hrefs = Array.from(host?.querySelectorAll<HTMLAnchorElement>('a[data-open-in-stats="true"]') ?? []).map(
            (a) => a.getAttribute('href'),
        );
        expect(hrefs).toContain('/stats?run_id=run-cls-iptm');
        expect(hrefs).toContain('/stats?run_id=run-enrich-1');
        expect(hrefs).toContain('/stats?run_id=run-logit-1');
        expect(hrefs).toContain('/stats?run_id=run-robust-1');
    });

    it('renders honest offline unavailable banner when Stats Toolkit capabilities report unavailable', async () => {
        const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
            const url = String(input);
            if (url.endsWith('/api/analytics/protein-stats/capabilities')) {
                return jsonResponse({
                    stats_toolkit_status: 'unavailable',
                    reason: 'Stats Toolkit container at 127.0.0.1:18181 is unreachable',
                    available_tools: [],
                    missing_tools: ['models.linear_mixed_effects'],
                });
            }
            throw new Error(`Unexpected fetch while unavailable: ${url}`);
        });
        vi.stubGlobal('fetch', fetchMock);

        await mount(
            <ProteinAdvancedStatsPanel
                jobs={SAMPLE_JOBS}
                selectedJobIds={['job-ba', 'job-bb']}
                defaultExpanded
            />,
        );

        const banner = host?.querySelector('[data-stats-unavailable="true"]');
        expect(banner).not.toBeNull();
        expect(banner?.textContent).toContain('Stats Toolkit unavailable — statistical tests cannot run while offline');
        expect(banner?.textContent).toContain('127.0.0.1:18181 is unreachable');

        const runButton = Array.from(host?.querySelectorAll('button') ?? []).find((b) =>
            b.textContent?.includes('Run Ensemble Inference'),
        );
        expect(runButton?.disabled).toBe(true);
        expect(host?.querySelector('[data-pas-mixed-effects-card="true"]')).toBeNull();
        expect(host?.querySelector('[data-bootstrap-ci-svg="true"]')).toBeNull();
    });

    it('renders honest offline banner if an endpoint responds with stats_toolkit_status=unavailable mid-session', async () => {
        const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
            const url = String(input);
            if (url.endsWith('/api/analytics/protein-stats/capabilities')) {
                return jsonResponse(READY_CAPABILITIES);
            }
            if (url.endsWith('/api/analytics/protein-stats/ensemble-inference')) {
                return jsonResponse({
                    stats_toolkit_status: 'unavailable',
                    reason: 'Toolkit shut down during execution',
                    metric: 'iptm',
                    reference_job_id: 'job-ba',
                    random_effect: 'seed',
                    groups: [],
                    mixed_effects: null,
                    pairwise_vs_reference: [],
                    tools_invoked: [],
                });
            }
            throw new Error(`Unexpected fetch: ${url}`);
        });
        vi.stubGlobal('fetch', fetchMock);

        await mount(
            <ProteinAdvancedStatsPanel
                jobs={SAMPLE_JOBS}
                selectedJobIds={['job-ba', 'job-bb']}
                defaultExpanded
            />,
        );

        await act(async () => {
            clickButtonByText(host!, 'Run Ensemble Inference');
        });

        const banner = host?.querySelector('[data-stats-unavailable="true"]');
        expect(banner).not.toBeNull();
        expect(banner?.textContent).toContain('Stats Toolkit unavailable — statistical tests cannot run while offline');
        expect(banner?.textContent).toContain('Toolkit shut down during execution');
        expect(host?.querySelector('[data-pas-mixed-effects-card="true"]')).toBeNull();

        // Rechecking capabilities once Stats Toolkit recovers clears the offline banner
        await act(async () => {
            clickButtonByText(host!, 'Recheck status');
        });
        expect(host?.querySelector('[data-stats-unavailable="true"]')).toBeNull();
    });

    it('handles partial responses and skipped statistical sections without fabricating numbers', async () => {
        const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
            const url = String(input);
            if (url.endsWith('/api/analytics/protein-stats/capabilities')) {
                return jsonResponse(READY_CAPABILITIES);
            }
            if (url.endsWith('/api/analytics/protein-stats/ensemble-inference')) {
                return jsonResponse({
                    stats_toolkit_status: 'partial',
                    reason: 'Mixed-effects model skipped because fewer than 2 clusters were present',
                    metric: 'iptm',
                    reference_job_id: 'job-ba',
                    random_effect: 'seed',
                    groups: ENSEMBLE_RESPONSE.groups,
                    mixed_effects: {
                        status: 'skipped',
                        reason: 'Requires at least 2 seed clusters',
                        fixed_effects: [],
                        random_effect_variance: null,
                        residual_variance: null,
                        icc: null,
                        raw_result: {},
                        stats_run: {},
                    },
                    pairwise_vs_reference: [],
                    tools_invoked: ['inference.bootstrap_interval'],
                } satisfies EnsembleInferenceResponse);
            }
            throw new Error(`Unexpected fetch: ${url}`);
        });
        vi.stubGlobal('fetch', fetchMock);

        await mount(
            <ProteinAdvancedStatsPanel
                jobs={SAMPLE_JOBS}
                selectedJobIds={['job-ba', 'job-bb']}
                defaultExpanded
            />,
        );

        await act(async () => {
            clickButtonByText(host!, 'Run Ensemble Inference');
        });

        expect(host?.textContent).toContain('Partial results: Mixed-effects model skipped');
        expect(host?.querySelector('[data-pas-mixed-effects-card="true"]')?.textContent).toContain(
            'Requires at least 2 seed clusters',
        );
        expect(host?.querySelector('[data-bootstrap-ci-svg="true"]')).not.toBeNull();
    });
});
