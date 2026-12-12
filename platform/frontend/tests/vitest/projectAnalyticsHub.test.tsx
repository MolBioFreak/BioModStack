import { afterEach, describe, expect, it, vi } from 'vitest';
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { Job } from '../../src/lib/api';
import { buildJobSelectorOptions } from '../../src/features/results/jobSelectorHelpers';
import { safeProjectNavigationReturn, verifiedProjectReturnUri } from '../../src/lib/projectManager';
import {
    parseFactorRowsFromTsv,
    serializeFactorRowsToTsv,
} from '../../src/features/projectAnalytics/projectAnalyticsApi';
import {
    BMS_RESIDUE_SCALAR_COLOR_THEME_NAME,
    parseHexToMolstarColor,
} from '../../src/structureViewer/runtime/BmsResidueScalarColorTheme';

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

import { ProjectHubPage } from '../../src/components/project-manager/ProjectHubPage';
import ProjectAnalyticsPage from '../../src/features/projectAnalytics/ProjectAnalyticsPage';

describe('Project Analytics Hub & Slice 0/1 frontend primitives', () => {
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

    it('keeps non-MSA batch jobs visible with individual design counts in jobSelectorHelpers', () => {
        const makeJob = (overrides: Partial<Job>): Job => ({
            id: 'j1',
            name: 'job_1',
            status: 'completed',
            model_id: 'protenix',
            mode: 'complex',
            created_at: '2026-12-06T12:00:00Z',
            design_count: 25,
            params: {},
            ...overrides,
        } as Job);

        const jobs: Job[] = [
            makeJob({ id: 'a1', name: '01_complex_A', batch_id: 'batch-modern', design_count: 25 }),
            makeJob({ id: 'a2', name: '02_complex_B', batch_id: 'batch-modern', design_count: 25 }),
            makeJob({ id: 'm0', name: 'legacy_msa', batch_id: 'batch-legacy', mode: 'msa_generation', design_count: 0 }),
            makeJob({ id: 'm1', name: 'legacy_child_1', batch_id: 'batch-legacy', design_count: 10 }),
        ];
        const byId = new Map(jobs.map((j) => [j.id, j]));
        const options = buildJobSelectorOptions(jobs, byId, new Set());
        const ids = options.map((o) => o.value);
        expect(ids).toContain('a1');
        expect(ids).toContain('a2');
        expect(ids).toContain('m0');
        expect(ids).not.toContain('m1');
        const optA1 = options.find((o) => o.value === 'a1')!;
        expect(optA1.detail).toContain('25 designs');
        expect(optA1.detail).not.toContain('variants');
        const optM0 = options.find((o) => o.value === 'm0')!;
        expect(optM0.detail).toContain('1 variants');
        expect(optM0.detail).toContain('10 designs');
    });

    it('allows /projects/:projectId/analytics in safeProjectNavigationReturn and verifiedProjectReturnUri', () => {
        expect(safeProjectNavigationReturn('/projects/proj-1/analytics?jobs=j1,j2&tab=factorial')).toBe(
            '/projects/proj-1/analytics?jobs=j1,j2&tab=factorial',
        );
        expect(safeProjectNavigationReturn('/projects/proj-1/unknown')).toBeNull();
        expect(
            verifiedProjectReturnUri({
                project_id: 'proj-1',
                global_experiment_id: 'exp-1',
                domain_experiment_id: 'dom-1',
                return_uri: '/projects/proj-1/analytics?tab=structural',
            }),
        ).toBe('/projects/proj-1/analytics?tab=structural');
    });

    it('round-trips factor table TSV and parses Mol* residue scalar colors cleanly', () => {
        const rows = [
            { job_id: 'j1', row_factor: 'zf_MyoVBb', col_factor: 'Rab11a', expected_positive: true, subgroup: 'ZF', label: 'bb_rab11' },
            { job_id: 'j2', row_factor: 'zf_MyoVBb', col_factor: 'Mlpha', expected_positive: false, subgroup: 'ZF', label: 'bb_mlpha' },
        ];
        const parsed = parseFactorRowsFromTsv(serializeFactorRowsToTsv(rows));
        expect(parsed).toEqual(rows);
        expect(BMS_RESIDUE_SCALAR_COLOR_THEME_NAME).toBe('bms-residue-scalar');
        expect(parseHexToMolstarColor('#54d8a2')).toBe(0x54d8a2);
    });

    it('renders Project Hub multi-select cohort chips, Saved Analytics receipts, and navigates to /projects/:id/analytics', async () => {
        httpMock.get.mockImplementation((url: string) => {
            if (url.includes('/api/projects/proj-1/hub')) {
                return Promise.resolve({
                    data: {
                        next_cursor: null,
                        capabilities: { has_in_silico: true, has_molbio: true, has_ngs_ont: false, has_stats: true },
                        project: {
                            id: 'proj-1',
                            name: 'Zebrafish Myosin V',
                            description: 'Test project',
                            lifecycle_state: 'active',
                            project_scope: 'global',
                            created_at: '2026-12-01T00:00:00Z',
                            updated_at: '2026-12-06T00:00:00Z',
                            experiments: [],
                            linked_local_projects: [],
                        },
                        counts: {
                            in_silico: 2,
                            analytics_runs: 1,
                            molecular_sequences: 0,
                            molecular_operations: 0,
                            ngs_ont: 0,
                            alignments: 0,
                        },
                        sections: {
                            in_silico: [
                                {
                                    id: 'j1',
                                    title: '01_zf_MyoVBb__Rab11a',
                                    subtitle: 'complex · 25 designs · ipSAE 0.858',
                                    kind: 'in_silico',
                                    batch_id: 'b1',
                                    batch_name: 'Tranche 2A',
                                    mode: 'complex',
                                    badges: ['protenix'],
                                    status: 'completed',
                                    experiment_id: null,
                                    updated_at: '2026-12-06T00:00:00Z',
                                    open_href: '/designs/j1',
                                    detach: null,
                                },
                                {
                                    id: 'j2',
                                    title: '02_zf_MyoVBa__Rab11a',
                                    subtitle: 'complex · 25 designs · ipSAE 0.794',
                                    kind: 'in_silico',
                                    batch_id: 'b1',
                                    batch_name: 'Tranche 2A',
                                    mode: 'complex',
                                    badges: ['protenix'],
                                    status: 'completed',
                                    experiment_id: null,
                                    updated_at: '2026-12-06T00:00:00Z',
                                    open_href: '/designs/j2',
                                    detach: null,
                                },
                            ],
                            analytics_runs: [
                                {
                                    id: 'run_anova_1',
                                    receipt_id: 'rcpt-1',
                                    title: 'ZF 6x5 Factorial ANOVA',
                                    subtitle: 'inference.factorial_anova · 2 runs',
                                    kind: 'stats_toolkit_run',
                                    verified: true,
                                    badges: ['Verified', 'Stats Toolkit'],
                                    status: 'verified',
                                    experiment_id: null,
                                    updated_at: '2026-12-06T00:00:00Z',
                                    open_href: '/stats?run_id=run_anova_1',
                                    analytics_href: '/projects/proj-1/analytics?jobs=j1,j2',
                                    detach: null,
                                },
                            ],
                            molecular_sequences: [],
                            molecular_operations: [],
                            ngs_ont_and_alignments: [],
                        },
                    },
                });
            }
            if (url.includes('/api/projects/proj-1/analytics/config')) {
                return Promise.resolve({
                    data: {
                        project_id: 'proj-1',
                        record_id: null,
                        supersedes_record_id: null,
                        created_at: null,
                        author: null,
                        config: {
                            schema: 'bms.project.analytics-config.v1',
                            title: 'GTD Config',
                            reference_offset: 1,
                            rigid_core_plddt_cutoff: 80,
                            exclude_ranges: [],
                            factor_rows: [],
                            subdomains: [{ name: 'SD-I', ranges: [[1475, 1623], [1828, 1844]] }],
                            pocket_pairs: [],
                            residue_crosswalk: {},
                        },
                    },
                });
            }
            if (url.includes('/job-cards')) {
                return Promise.resolve({
                    data: {
                        type_groups: [],
                        unimported_setups: [],
                        targets: { local_gpus: [], remote_targets: [] },
                    },
                });
            }
            return Promise.resolve({ data: { jobs: [], items: [] } });
        });

        container = document.createElement('div');
        document.body.appendChild(container);
        root = createRoot(container);
        const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });

        await act(async () => {
            root!.render(
                <QueryClientProvider client={qc}>
                    <MemoryRouter initialEntries={['/projects/proj-1']}>
                        <Routes>
                            <Route path="/projects/:projectId" element={<ProjectHubPage projectId="proj-1" />} />
                            <Route path="/projects/:projectId/analytics" element={<ProjectAnalyticsPage />} />
                        </Routes>
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });

        await vi.waitFor(() => {
            expect(container!.textContent).toContain('Saved Analytics & Stats Runs');
            expect(container!.textContent).toContain('Project Analytics');
        });

        // Open In silico section and click batch cohort chip
        const inSilicoBtn = container.querySelector('#section-in-silico-heading') as HTMLButtonElement;
        await act(async () => { inSilicoBtn.click(); });
        expect(container.textContent).toContain('Tranche 2A (2)');

        const chipBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('Tranche 2A (2)'))!;
        await act(async () => { chipBtn.click(); });
        const analyzeBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('Analyze Selected (2)'))!;
        await act(async () => { analyzeBtn.click(); });

        await vi.waitFor(() => {
            expect(container!.textContent).toContain('Zebrafish Myosin V — Project Analytics');
            expect(container!.textContent).toContain('1. Factorial Matrix & Clade PCA');
            expect(container!.textContent).toContain('4. Pose Geometry, Contacts & MSA');
        });
    });

    it('reconciles Tabs 1 & 3 against exact Slice 2/3/4 backend response shapes', async () => {
        httpMock.get.mockImplementation((url: string) => {
            if (url.includes('/api/projects/proj-1/hub')) {
                return Promise.resolve({
                    data: {
                        next_cursor: null,
                        capabilities: { has_in_silico: true, has_molbio: false, has_ngs_ont: false, has_stats: true },
                        project: {
                            id: 'proj-1',
                            name: 'Zebrafish Myosin V',
                            description: '',
                            lifecycle_state: 'active',
                            project_scope: 'global',
                            created_at: '2026-12-01T00:00:00Z',
                            updated_at: '2026-12-06T00:00:00Z',
                            experiments: [],
                            linked_local_projects: [],
                        },
                        counts: { in_silico: 2, analytics_runs: 0, molecular_sequences: 0, molecular_operations: 0, ngs_ont: 0, alignments: 0 },
                        sections: {
                            in_silico: [
                                { id: 'j1', title: 'zf_MyoVBb__Rab11a', kind: 'in_silico', status: 'completed', badges: [], open_href: '/designs/j1' },
                                { id: 'j2', title: 'zf_MyoVBa__Rab11a', kind: 'in_silico', status: 'completed', badges: [], open_href: '/designs/j2' },
                            ],
                            analytics_runs: [],
                            molecular_sequences: [],
                            molecular_operations: [],
                            ngs_ont_and_alignments: [],
                        },
                    },
                });
            }
            if (url.includes('/api/projects/proj-1/analytics/config')) {
                return Promise.resolve({
                    data: {
                        project_id: 'proj-1',
                        record_id: 'rec-1',
                        supersedes_record_id: null,
                        created_at: '2026-12-06T00:00:00Z',
                        author: 'local',
                        config: {
                            schema: 'bms.project.analytics-config.v1',
                            title: 'ZF GTD',
                            reference_label: '4LX0',
                            reference_offset: 1467,
                            rigid_core_plddt_cutoff: 80,
                            exclude_ranges: [[1624, 1652]],
                            factor_rows: [
                                { job_id: 'j1', row_factor: 'zf_MyoVBb', col_factor: 'Rab11a', expected_positive: true, subgroup: 'ZF', label: 'bb' },
                                { job_id: 'j2', row_factor: 'zf_MyoVBa', col_factor: 'Rab11a', expected_positive: true, subgroup: 'ZF', label: 'ba' },
                            ],
                            subdomains: [
                                { name: 'SD-I', ranges: [[1475, 1623], [1828, 1844]] },
                                { name: 'SD-II', ranges: [[1653, 1815]] },
                            ],
                            pocket_pairs: [{ label: 'Pocket_1', pos_a: 1510, pos_b: 1710 }],
                            residue_crosswalk: {},
                        },
                    },
                });
            }
            if (url.includes('/api/jobs')) {
                return Promise.resolve({
                    data: {
                        jobs: [
                            { id: 'j1', name: 'zf_MyoVBb__Rab11a', status: 'completed', model_id: 'protenix', mode: 'complex', created_at: '2026-12-06T00:00:00Z', design_count: 25, params: {} },
                            { id: 'j2', name: 'zf_MyoVBa__Rab11a', status: 'completed', model_id: 'protenix', mode: 'complex', created_at: '2026-12-06T00:00:00Z', design_count: 25, params: {} },
                        ],
                    },
                });
            }
            if (url.includes('/api/analytics/structural-cross-analysis/cross-1')) {
                return Promise.resolve({
                    data: {
                        run_id: 'cross-1',
                        status: 'completed',
                        cache_hit: false,
                        selection_signature: 'sig-1',
                        config: {},
                        jobs: [
                            {
                                job_id: 'j1', job_name: 'zf_MyoVBb', anchor_chain: 'A', is_reference: true, n_models: 25, anchor_length: 390,
                                mapped_canonical_residues: 390, medoid_index: 0, medoid_design_id: 'd1', medoid_design_name: 's1',
                                medoid_display_label: 'seed1', medoid_plddt: 94, medoid_selection_method: 'stats_toolkit',
                                within_rmsd_summary: { mean: 0.42 }, mean_rmsf_angstrom: 0.51, peak_rmsf_angstrom: 2.3, helix_spans: [{}],
                            },
                            {
                                job_id: 'j2', job_name: 'zf_MyoVBa', anchor_chain: 'A', is_reference: false, n_models: 25, anchor_length: 390,
                                mapped_canonical_residues: 390, medoid_index: 2, medoid_design_id: 'd2', medoid_design_name: 's2',
                                medoid_display_label: 'seed2', medoid_plddt: 92, medoid_selection_method: 'stats_toolkit',
                                within_rmsd_summary: { mean: 0.58 }, mean_rmsf_angstrom: 0.63, peak_rmsf_angstrom: 2.8, helix_spans: [{}],
                            },
                        ],
                        pairwise_comparisons: [{
                            job_a_id: 'j1', job_a_name: 'zf_MyoVBb', job_b_id: 'j2', job_b_name: 'zf_MyoVBa',
                            n_common: 380, n_rigid_core: 320, seq_identity_pct: 71.8, rmsd_all_angstrom: 1.9,
                            rigid_core_rmsd_angstrom: 1.15, subdomains_combined_rmsd_angstrom: 1.12,
                            subdomain_rmsds: { 'SD-I': { name: 'SD-I', n_residues: 160, rmsd_angstrom: 0.78 }, 'SD-II': { name: 'SD-II', n_residues: 155, rmsd_angstrom: 0.65 } },
                            hinge_angle_deg: 9.4, com_shift_angstrom: 1.3,
                            shift_peaks: [{ start_pos: 1705, end_pos: 1712, peak_pos: 1709, max_shift_angstrom: 4.6, n_residues: 8, mean_plddt_a: 90, mean_plddt_b: 88, mean_rmsf_a: 0.5, mean_rmsf_b: 0.6 }],
                        }],
                        pocket_widths: [{ label: 'Pocket_1', pos_a: 1510, pos_b: 1710, per_job: { j1: { medoid_distance_angstrom: 16.4, n_models: 25 } } }],
                        residue_rmsf: [{ canonical_pos: 1510, canonical_label: '4LX0:D1510', subdomain: 'SD-I', per_job_rmsf: { j1: 0.45 }, per_job_plddt: { j1: 95 } }],
                        stats_toolkit_status: 'ready',
                    },
                });
            }
            if (url.includes('/api/analytics/structural-surface/surf-1')) {
                return Promise.resolve({
                    data: {
                        run_id: 'surf-1',
                        status: 'completed',
                        cache_hit: false,
                        selection_signature: 'sig-2',
                        physics: { ionic_strength_mM: 150 },
                        jobs: [{
                            job_id: 'j1', job_name: 'zf_MyoVBb', anchor_chain: 'A', is_reference: true, design_id: 'd1', design_name: 's1',
                            design_selection_source: 'cross_analysis_medoid',
                            whole_domain: { sasa: 17120, exposed_net_charge: -4.0, total_net_charge: -5.0, pos_sasa: 3100, neg_sasa: 3800, hydrophobic_sasa: 4200, mean_esp_kTe: -0.245, residue_count: 390, exposed_residue_count: 220 },
                            subdomains: {}, patches: {}, dipole_magnitude_debye: 522, salt_bridge_count: 23, salt_bridges: [],
                        }],
                        pairwise_charge_diffs: [{
                            job_a_id: 'j1', job_a_name: 'zf_MyoVBb', job_b_id: 'j2', job_b_name: 'zf_MyoVBa',
                            n_exposed_charge_shifts: 1, n_full_reversals: 1,
                            reversals: [{ canonical_pos: 1708, canonical_label: '4LX0:D1708', subdomain: 'SD-II', aa_a: 'D', aa_b: 'K', charge_a: -1, charge_b: 1, delta_charge: 2, delta_esp_kTe: 1.42, is_full_reversal: true }],
                            exposed_shifts: [],
                        }],
                        residue_surface: [{ canonical_pos: 1708, canonical_label: '4LX0:D1708', subdomain: 'SD-II', per_job_aa: { j1: 'D' }, per_job_sasa: { j1: 68.5 }, per_job_esp_kTe: { j1: -0.82 } }],
                        stats_toolkit_status: 'ready',
                    },
                });
            }
            return Promise.resolve({ data: {} });
        });
        httpMock.post.mockImplementation((url: string) => {
            if (url.includes('/api/analytics/protein-stats/factorial-matrix')) {
                return Promise.resolve({
                    data: {
                        stats_toolkit_status: 'ready',
                        metric: 'ipsae',
                        aggregation_unit: 'seed_mean',
                        row_levels: ['zf_MyoVBb', 'zf_MyoVBa'],
                        col_levels: ['Rab11a'],
                        matrix_cells: [
                            { job_id: 'j1', row_factor: 'zf_MyoVBb', col_factor: 'Rab11a', expected_positive: true, n_designs: 25, n_seeds: 5, n_units: 5, mean: 0.858, median: 0.861, std: 0.012, iqr: 0.01, summary_value: 0.858 },
                            { job_id: 'j2', row_factor: 'zf_MyoVBa', col_factor: 'Rab11a', expected_positive: true, n_designs: 25, n_seeds: 5, n_units: 5, mean: 0.794, median: 0.795, std: 0.015, iqr: 0.02, summary_value: 0.794 },
                        ],
                        anova_subgrid: { rows: ['zf_MyoVBb', 'zf_MyoVBa'], cols: ['Rab11a'], dropped_rows: [], dropped_cols: [], selection_mode: 'full', n_cells: 2, n_observations: 10, design_columns: 2, df_resid: 8 },
                        factorial_anova: { status: 'completed', anova_table: [{ term: 'row_factor', degrees_of_freedom: 1, f_statistic: 42.5, p_value: 0.0002, partial_eta_squared: 0.841 }], stats_run: { run_id: 'st-anova-1', tool_id: 'inference.factorial_anova' } },
                        pca: { status: 'skipped', reason: 'Need >=2 columns' },
                        clustering: { status: 'skipped' },
                        contrasts: { status: 'completed', items: [{ contrast_id: 'c1', row_a: 'zf_MyoVBb', row_b: 'zf_MyoVBa', col_factor: 'Rab11a', status: 'completed', n_a: 5, n_b: 5, median_a: 0.861, median_b: 0.795, u_statistic: 25, p_value: 0.008, fdr_q: 0.008, significant: true, cliffs_delta: 1.0, rank_biserial_correlation: 1.0 }] },
                        tools_invoked: ['descriptive.summary', 'inference.factorial_anova'],
                    },
                });
            }
            if (url.includes('/api/analytics/structural-cross-analysis')) {
                return Promise.resolve({ data: { run_id: 'cross-1', status: 'queued' } });
            }
            if (url.includes('/api/analytics/structural-surface')) {
                return Promise.resolve({ data: { run_id: 'surf-1', status: 'queued' } });
            }
            return Promise.resolve({ data: {} });
        });

        container = document.createElement('div');
        document.body.appendChild(container);
        root = createRoot(container);
        const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });

        await act(async () => {
            root!.render(
                <QueryClientProvider client={qc}>
                    <MemoryRouter initialEntries={['/projects/proj-1/analytics?jobs=j1,j2']}>
                        <Routes>
                            <Route path="/projects/:projectId/analytics" element={<ProjectAnalyticsPage />} />
                        </Routes>
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });

        await vi.waitFor(() => {
            expect(container!.textContent).toContain('Factor Table (2)');
        });

        const runFacBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('Run Factorial & PCA'))!;
        await act(async () => { runFacBtn.click(); });
        await vi.waitFor(() => {
            expect(container!.textContent).toContain('0.858');
            expect(container!.textContent).toContain('F = 42.5');
            expect(container!.textContent).toContain('zf_MyoVBb vs zf_MyoVBa (Rab11a)');
        });

        const tab3Btn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('3. 3D Cross-Analysis'))!;
        await act(async () => { tab3Btn.click(); });
        const runCrossBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('Run Medoids, RMSF & Hinge'))!;
        const runSurfBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('Run Surface SASA & ESP'))!;
        await act(async () => { runCrossBtn.click(); runSurfBtn.click(); });

        await vi.waitFor(() => {
            expect(container!.textContent).toContain('9.4°');
            expect(container!.textContent).toContain('1705–1712 (4.6 Å)');
            expect(container!.textContent).toContain('Pocket_1 (1510–1710): 16.4 Å');
            expect(container!.textContent).toContain('522 D');
            expect(container!.textContent).toContain('4LX0:D1708: D→K (+1.42 kT/e)');
        });
    });
});
