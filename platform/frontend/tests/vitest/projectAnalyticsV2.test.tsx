// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const httpMock = vi.hoisted(() => ({
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
}));

vi.mock('../../src/lib/api/http', () => ({
    api: httpMock,
}));

vi.mock('../../src/components/MolstarViewer', () => ({
    default: () => <div data-testid="mock-molstar" />,
}));

import {StatsToolkitLauncher} from '../../src/components/StatsToolkitLauncher';
vi.mock('../../src/runtime/statsToolkitThemeBridge',()=>({buildStatsThemePayload:()=>({}),resolveExactTargetOrigin:()=>'*',isStatsThemeReadyPayload:()=>false}));
vi.mock('../../src/components/themeContext',()=>({useTheme:()=>({theme:'midnight'})}));
import ProjectAnalyticsPage from '../../src/features/projectAnalytics/ProjectAnalyticsPage';

async function flushUi(rounds = 6) {
    for (let i = 0; i < rounds; i++) {
        await act(async () => {
            await new Promise((r) => setTimeout(r, 15));
        });
    }
}

describe('Project Analytics v2: pagination, saved-run hydration, run selector, and Cohort Group Stats', () => {
    let root: Root | null = null;
    let container: HTMLDivElement | null = null;

    afterEach(async () => {
        if (root) {
            await act(async () => {
                root?.unmount();
            });
            root = null;
        }
        container?.remove();
        container = null;
        httpMock.get.mockReset();
        httpMock.post.mockReset();
        httpMock.put.mockReset();
    });

    it('combines all completed structural parts without double-counting the shared reference', async()=>{
        const {combinedStructuralRows}=await import('../../src/features/projectAnalytics/projectAnalyticsApi');
        httpMock.get.mockImplementation(async (url:string)=>({data:{status:'completed',jobs:[{job_id:'ref'},{job_id:url.endsWith('/one')?'a':'b'}]}}));
        const rows=await combinedStructuralRows(['one','two'],false,['ref','a','b']);
        expect(rows.map(r=>r[0])).toEqual(['ref','a','b']);
        await expect(combinedStructuralRows(['one'],false,['ref','a','b'])).rejects.toThrow(/incomplete/i);
    });

    it('opens a named saved project result rather than the default workbook', async () => {
        vi.stubGlobal('fetch',vi.fn(async()=>({ok:true,json:async()=>({available:true,entry_url:'http://localhost:18180/stats/'})})));
        httpMock.get.mockImplementation(async(url:string)=>({data:url.includes('/hub')?{
            sections:{in_silico:[],analytics_runs:[{id:'run_a',title:'Species pairing',kind:'stats_toolkit_run'}]},next_cursor:null,
        }:{items:[{id:'p1',name:'Project one'}]}}));
        container=document.createElement('div'); document.body.appendChild(container);root=createRoot(container);
        const client=new QueryClient({defaultOptions:{queries:{retry:false}}});
        try {
            await act(async()=>root?.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/stats?project=p1']}><StatsToolkitLauncher/></MemoryRouter></QueryClientProvider>));
            await flushUi();
            expect(container.querySelector('iframe')?.src).toContain('run_id=run_a&view=run');
            expect(container.textContent).toContain('Species pairing');
        } finally {vi.unstubAllGlobals();}
    });

    it('paginates all project hub pages beyond 500 and hydrates saved structural surface runs from URL without tab=structural', async () => {
        httpMock.get.mockImplementation(async (url: string, cfg?: { params?: Record<string, unknown> }) => {
            if (url.includes('/hub')) {
                const cursor = cfg?.params?.cursor;
                if (!cursor) {
                    return {
                        data: {
                            project: { id: 'p1', name: 'Large Panel Project', experiments: [] },
                            counts: { in_silico: 4, analytics_runs: 1, molecular_sequences: 0, molecular_operations: 0, ngs_ont: 0, alignments: 0 },
                            next_cursor: 'page-2',
                            sections: {
                                in_silico: [
                                    { id: 'j1', title: 'sp1_Ba_GTD', kind: 'in_silico', status: 'completed', batch_name: 'Batch A', mode: 'analyze', badges: [], open_href: '/designs/j1' },
                                    { id: 'j2', title: 'sp1_Bb_GTD', kind: 'in_silico', status: 'completed', batch_name: 'Batch A', mode: 'analyze', badges: [], open_href: '/designs/j2' },
                                ],
                                analytics_runs: [
                                    {
                                        id: 'surf-99',
                                        title: 'Saved Surface ESP Run',
                                        subtitle: 'structural_surface_v1 · 2 runs',
                                        kind: 'analysis_run',
                                        tool_id: 'structural_surface_v1',
                                        status: 'running',
                                        badges: ['running'],
                                        open_href: '/projects/p1/analytics?tab=structural&analysis_run_id=surf-99',
                                    },
                                ],
                                molecular_sequences: [],
                                molecular_operations: [],
                                ngs_ont_and_alignments: [],
                            },
                        },
                    };
                }
                return {
                    data: {
                        project: { id: 'p1', name: 'Large Panel Project', experiments: [] },
                        counts: { in_silico: 4, analytics_runs: 1, molecular_sequences: 0, molecular_operations: 0, ngs_ont: 0, alignments: 0 },
                        next_cursor: null,
                        sections: {
                            in_silico: [
                                { id: 'j3', title: 'sp2_Ba_GTD', kind: 'in_silico', status: 'completed', batch_name: 'Batch B', mode: 'complex', badges: [], open_href: '/designs/j3' },
                                { id: 'j4', design_count:0, title: 'sp2_Bb_GTD', kind: 'in_silico', status: 'completed', batch_name: 'Batch B', mode: 'complex', badges: [], open_href: '/designs/j4' },
                            ],
                            analytics_runs: [],
                            molecular_sequences: [],
                            molecular_operations: [],
                            ngs_ont_and_alignments: [],
                        },
                    },
                };
            }
            if (url === '/api/jobs') {
                return {
                    data: [
                        { id: 'j1', name: 'sp1_Ba_GTD', status: 'completed', model_id: 'protenix', mode: 'analyze', params: {} },
                        { id: 'j2', name: 'sp1_Bb_GTD', status: 'completed', model_id: 'protenix', mode: 'analyze', params: {} },
                        { id: 'j3', name: 'sp2_Ba_GTD', status: 'completed', model_id: 'protenix', mode: 'complex', params: {} },
                        { id: 'j4', name: 'sp2_Bb_GTD', status: 'completed', model_id: 'protenix', mode: 'complex', params: {} },
                    ],
                };
            }
            if (url.includes('/analytics/config')) {
                return {
                    data: {
                        project_id: 'p1',
                        record_id: 'rec-1',
                        config: {
                            schema: 'bms.project.analytics-config.v1',
                            title: 'Config',
                            reference_offset: 1,
                            rigid_core_plddt_cutoff: 80,
                            exclude_ranges: [],
                            factor_rows: [],
                            subdomains: [],
                            pocket_pairs: [],
                            residue_crosswalk: {},
                            saved_cohorts: [],
                        },
                    },
                };
            }
            if (url === '/api/analyses/surf-99') {
                return {
                    data: {
                        run_id: 'surf-99',
                        analysis_type: 'structural_surface_v1',
                        subject_kind: 'selection',
                        subject_id: 'sig-1',
                        status: 'completed',
                        params: { cross_analysis_run_id: 'cross-88' },
                        cache_hit: true,
                        summary: {},
                        result: null,
                        error_message: null,
                        completed_at: '2026-12-12T00:00:00Z',
                    },
                };
            }
            if (url === '/api/analytics/structural-surface/surf-99') {
                return {
                    data: {
                        run_id: 'surf-99',
                        status: 'completed',
                        cache_hit: true,
                        selection_signature: 'sig-1',
                        pairwise_mode: 'reference_vs_each',
                        config: {},
                        physics: { debye_length_angstrom: 7.85 },
                        patch_definitions: {},
                        jobs: [
                            {
                                job_id: 'j1',
                                job_name: 'sp1_Ba_GTD',
                                whole_domain: { sasa: 16500, exposed_net_charge: -3.2, total_net_charge: -4.0, pos_sasa: 2800, neg_sasa: 3900, hydrophobic_sasa: 4100, mean_esp_kTe: -0.22, residue_count: 380, exposed_residue_count: 210 },
                                subdomains: {},
                                patches: {},
                                dipole_magnitude_debye: 410,
                                salt_bridge_count: 12,
                            },
                            {
                                job_id: 'j2',
                                job_name: 'sp1_Bb_GTD',
                                whole_domain: { sasa: 16900, exposed_net_charge: 8.6, total_net_charge: 9.0, pos_sasa: 4900, neg_sasa: 1900, hydrophobic_sasa: 4000, mean_esp_kTe: 0.44, residue_count: 380, exposed_residue_count: 215 },
                                subdomains: {},
                                patches: {},
                                dipole_magnitude_debye: 590,
                                salt_bridge_count: 14,
                            },
                        ],
                        pairwise_charge_diffs: [],
                        residue_surface: [],
                        interface_complementarity: [],
                        parquet_artifacts: {},
                        stats_toolkit_status: 'ready',
                        stats_toolkit: {},
                    },
                };
            }
            if (url === '/api/analytics/structural-cross-analysis/cross-88') {
                return {
                    data: {
                        run_id: 'cross-88',
                        status: 'completed',
                        cache_hit: true,
                        selection_signature: 'sig-c',
                        pairwise_mode: 'reference_vs_each',
                        config: {},
                        jobs: [
                            { job_id: 'j1', job_name: 'sp1_Ba_GTD', n_models: 5, mean_rmsf_angstrom: 0.72, peak_rmsf_angstrom: 2.1, within_rmsd_summary: { median: 0.55 }, helix_spans: [] },
                        ],
                        pairwise_comparisons: [],
                        pocket_widths: [],
                        residue_rmsf: [],
                        parquet_artifacts: {},
                        stats_toolkit_status: 'ready',
                        stats_toolkit: {},
                    },
                };
            }
            return { data: {} };
        });

        const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        container = document.createElement('div');
        document.body.appendChild(container);
        root = createRoot(container);

        await act(async () => {
            root!.render(
                <QueryClientProvider client={qc}>
                    <MemoryRouter initialEntries={['/projects/p1/analytics?analysis_run_id=surf-99']}>
                        <Routes>
                            <Route path="/projects/:projectId/analytics" element={<ProjectAnalyticsPage />} />
                        </Routes>
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });
        await flushUi(8);

        const text = container.textContent ?? '';
        // All 4 runs across both paginated hub pages are scoped
        expect(text).toContain('4 project runs scoped');
        // Automatically switched to Tab 3 (Structural) and hydrated BOTH surface and linked cross runs!
        expect(text).toContain('Surface ESP: completed');
        expect(text).toContain('3D comparison: completed');
        expect(text).toContain('Large-cohort mode active');
        expect(text).toContain('Saved Analyses (1)');
        expect(text).toContain('1 running');
        expect(text).toContain('3 structural runs · 1 completed runs without designs excluded');
    });

    it('runs Tab 5 Cohort Group & Biophysical Stats and displays results table + PCA', async () => {
        httpMock.get.mockImplementation(async (url: string) => {
            if (url.includes('/hub')) {
                return {
                    data: {
                        project: { id: 'p2', name: 'Cohort Stats Project', experiments: [] },
                        counts: { in_silico: 4, analytics_runs: 0, molecular_sequences: 0, molecular_operations: 0, ngs_ont: 0, alignments: 0 },
                        next_cursor: null,
                        sections: {
                            in_silico: [
                                { id: 'j1', title: 'sp1_Ba', kind: 'in_silico', status: 'completed', batch_name: 'Wave1', mode: 'analyze', badges: [], open_href: '/designs/j1' },
                                { id: 'j2', title: 'sp1_Bb', kind: 'in_silico', status: 'completed', batch_name: 'Wave1', mode: 'analyze', badges: [], open_href: '/designs/j2' },
                                { id: 'j3', title: 'sp2_Ba', kind: 'in_silico', status: 'completed', batch_name: 'Wave1', mode: 'analyze', badges: [], open_href: '/designs/j3' },
                                { id: 'j4', title: 'sp2_Bb', kind: 'in_silico', status: 'completed', batch_name: 'Wave1', mode: 'analyze', badges: [], open_href: '/designs/j4' },
                            ],
                            analytics_runs: [],
                            molecular_sequences: [],
                            molecular_operations: [],
                            ngs_ont_and_alignments: [],
                        },
                    },
                };
            }
            if (url === '/api/jobs') return { data: [] };
            if (url.includes('/analytics/config')) {
                return {
                    data: {
                        project_id: 'p2',
                        record_id: null,
                        config: {
                            schema: 'bms.project.analytics-config.v1',
                            title: 'Cfg',
                            reference_offset: 1,
                            rigid_core_plddt_cutoff: 80,
                            exclude_ranges: [],
                            factor_rows: [],
                            subdomains: [],
                            pocket_pairs: [],
                            residue_crosswalk: {},
                            saved_cohorts: [],
                        },
                    },
                };
            }
            return { data: {} };
        });

        httpMock.post.mockImplementation(async (url: string) => {
            if (url === '/api/analytics/protein-stats/cohort-group-compare') {
                return {
                    data: {
                        analysis_run_id: 'cg-run-1',
                        cache_hit: false,
                        stats_toolkit_status: 'ready',
                        grouping_mode: 'batch',
                        target_granularity: 'job',
                        pairing_mode: 'none',
                        groups: ['Ba', 'Bb'],
                        group_counts: { Ba: 2, Bb: 2 },
                        n_jobs_input: 4,
                        n_units_total: 4,
                        n_units_grouped: 4,
                        n_units_unmatched: 0,
                        n_matched_pairs: 0,
                        available_metrics: [{ metric: 'ipsae', label: 'ipSAE', source: 'confidence' }],
                        metric_summaries: [
                            {
                                metric: 'ipsae',
                                label: 'ipSAE',
                                group_stats: { Ba: { n: 2, mean: 0.72, median: 0.72 }, Bb: { n: 2, mean: 0.85, median: 0.85 } },
                                test_family: 'unpaired_2group',
                                primary_test: 'Mann-Whitney U',
                                p_value: 0.0042,
                                q_value: 0.0042,
                                delta_mean: 0.13,
                                effect_size: 0.91,
                                effect_size_label: 'Rank-biserial r',
                                n_pairs: 0,
                                post_hoc: [],
                                stats_run: { run_id: 'st-mw-1', tool_id: 'inference.mann_whitney_u' },
                            },
                        ],
                        pca: {
                            status: 'completed',
                            feature_names: ['ipsae', 'iptm'],
                            explained_variance_ratio: [0.74, 0.26],
                            points: [
                                { unit_id: 'j1', job_id: 'j1', label: 'sp1_Ba', group: 'Ba', pc1: -1.5, pc2: 0.2 },
                                { unit_id: 'j2', job_id: 'j2', label: 'sp1_Bb', group: 'Bb', pc1: 1.4, pc2: -0.1 },
                                { unit_id: 'j3', job_id: 'j3', label: 'sp2_Ba', group: 'Ba', pc1: -1.3, pc2: -0.2 },
                                { unit_id: 'j4', job_id: 'j4', label: 'sp2_Bb', group: 'Bb', pc1: 1.5, pc2: 0.3 },
                            ],
                            centroids: { Ba: { n: 2, pc1_mean: -1.4, pc2_mean: 0.0 }, Bb: { n: 2, pc1_mean: 1.45, pc2_mean: 0.1 } },
                            loadings: [],
                            stats_run: { run_id: 'st-pca-1', tool_id: 'multivariate.pca' },
                        },
                        correlation: null,
                        units: [
                            { unit_id: 'j1', job_id: 'j1', label: 'sp1_Ba', group: 'Ba', n_models: 5, metrics: { ipsae: 0.71 } },
                            { unit_id: 'j2', job_id: 'j2', label: 'sp1_Bb', group: 'Bb', n_models: 5, metrics: { ipsae: 0.84 } },
                            { unit_id: 'j3', job_id: 'j3', label: 'sp2_Ba', group: 'Ba', n_models: 5, metrics: { ipsae: 0.73 } },
                            { unit_id: 'j4', job_id: 'j4', label: 'sp2_Bb', group: 'Bb', n_models: 5, metrics: { ipsae: 0.86 } },
                        ],
                        paired_rows: [],
                        tools_invoked: ['descriptive.summary', 'inference.mann_whitney_u', 'multivariate.pca'],
                    },
                };
            }
            return { data: { receipt_id: 'rcpt-1' } };
        });

        const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        container = document.createElement('div');
        document.body.appendChild(container);
        root = createRoot(container);

        await act(async () => {
            root!.render(
                <QueryClientProvider client={qc}>
                    <MemoryRouter initialEntries={['/projects/p2/analytics?tab=cohort_stats']}>
                        <Routes>
                            <Route path="/projects/:projectId/analytics" element={<ProjectAnalyticsPage />} />
                        </Routes>
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });
        await flushUi(5);

        // Switch grouping mode to batch so Run button is enabled without typing patterns
        const select = container.querySelector('select[aria-label="Grouping mode"]') as HTMLSelectElement;
        expect(select).toBeTruthy();
        await act(async () => {
            const setter = Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value')!.set!;
            setter.call(select, 'batch');
            select.dispatchEvent(new Event('change', { bubbles: true }));
        });
        await flushUi(2);

        const runBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.includes('Run Cohort Group Stats')) as HTMLButtonElement;
        expect(runBtn).toBeTruthy();
        expect(runBtn.disabled).toBe(false);
        await act(async () => {
            runBtn.click();
        });
        await flushUi(6);

        const text = container.textContent ?? '';
        expect(text).toContain('Mann-Whitney U');
        expect(text).toContain('0.0042');
        expect(text).toContain('Multi-Metric Standardized PCA');
        expect(text).toContain('Export Units TSV');
    });
});
