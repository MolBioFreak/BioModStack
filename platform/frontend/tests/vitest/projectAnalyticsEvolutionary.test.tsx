// @vitest-environment jsdom
Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', { configurable: true, writable: true, value: true });
import { afterEach, describe, expect, it, vi } from 'vitest';
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { StructureResidueColorTrack } from '../../src/structureViewer/contracts/scenePresentation';

const httpMock = vi.hoisted(() => ({
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
}));

const molstarState = vi.hoisted(() => ({
    lastResidueColorTrack: null as StructureResidueColorTrack | null,
}));

vi.mock('../../src/lib/api/http', () => ({
    api: httpMock,
}));

vi.mock('../../src/components/MolstarViewer', () => ({
    default: (props: { residueColorTrack?: StructureResidueColorTrack | null }) => {
        molstarState.lastResidueColorTrack = props.residueColorTrack ?? null;
        return (
            <div
                data-testid="mock-molstar"
                data-track-id={props.residueColorTrack?.trackId ?? ''}
            />
        );
    },
}));

import ProjectAnalyticsPage from '../../src/features/projectAnalytics/ProjectAnalyticsPage';

function setInputValue(input: HTMLInputElement | HTMLSelectElement, value: string): void {
    const proto = input instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
    setter?.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
}

function makeBaseHub() {
    return {
        next_cursor: null,
        capabilities: { has_in_silico: true, has_molbio: false, has_ngs_ont: false, has_stats: true },
        project: {
            id: 'proj-evo',
            name: 'Paralog Evolution Cohort',
            description: 'Generic comparative cohort',
            lifecycle_state: 'active',
            project_scope: 'global',
            created_at: '2026-12-01T00:00:00Z',
            updated_at: '2026-12-06T00:00:00Z',
            experiments: [],
            linked_local_projects: [],
        },
        counts: { in_silico: 3, analytics_runs: 0, molecular_sequences: 0, molecular_operations: 0, ngs_ont: 0, alignments: 1 },
        sections: {
            in_silico: [
                { id: 'job_a', title: 'VariantA__Partner1', kind: 'in_silico', status: 'completed', badges: [], open_href: '/designs/job_a' },
                { id: 'job_b', title: 'VariantB__Partner1', kind: 'in_silico', status: 'completed', badges: [], open_href: '/designs/job_b' },
                { id: 'job_out', title: 'Outgroup__Partner1', kind: 'in_silico', status: 'completed', badges: [], open_href: '/designs/job_out' },
            ],
            analytics_runs: [],
            molecular_sequences: [],
            molecular_operations: [],
            ngs_ont_and_alignments: [],
        },
    };
}

function makeBaseJobs() {
    return [
        { id: 'job_a', name: 'VariantA__Partner1', status: 'completed', model_id: 'protenix', mode: 'complex', created_at: '2026-12-06T00:00:00Z', design_count: 15, params: {} },
        { id: 'job_b', name: 'VariantB__Partner1', status: 'completed', model_id: 'protenix', mode: 'complex', created_at: '2026-12-06T00:00:00Z', design_count: 15, params: {} },
        { id: 'job_out', name: 'Outgroup__Partner1', status: 'completed', model_id: 'protenix', mode: 'complex', created_at: '2026-12-06T00:00:00Z', design_count: 15, params: {} },
    ];
}

function makeConfig(factorRows: Array<Record<string, unknown>> = []) {
    return {
        project_id: 'proj-evo',
        record_id: 'rec-evo-1',
        supersedes_record_id: null,
        created_at: '2026-12-06T00:00:00Z',
        author: 'local',
        config: {
            schema: 'bms.project.analytics-config.v1',
            title: 'Comparative Config',
            reference_label: 'RefModel',
            reference_offset: 1,
            rigid_core_plddt_cutoff: 80,
            exclude_ranges: [],
            factor_rows: factorRows,
            subdomains: [{ name: 'Domain-1', ranges: [[10, 120]] }],
            pocket_pairs: [],
            residue_crosswalk: {},
            linked_msa_receipt_id: null,
        },
    };
}

describe('Project Analytics Wave 2 Evolutionary UI (R1-R6)', () => {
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
        molstarState.lastResidueColorTrack = null;
        httpMock.get.mockReset();
        httpMock.post.mockReset();
        httpMock.put.mockReset();
    });

    async function renderAnalytics(initialEntry = '/projects/proj-evo/analytics?jobs=job_a,job_b,job_out') {
        container = document.createElement('div');
        document.body.appendChild(container);
        root = createRoot(container);
        const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        await act(async () => {
            root!.render(
                <QueryClientProvider client={qc}>
                    <MemoryRouter initialEntries={[initialEntry]}>
                        <Routes>
                            <Route path="/projects/:projectId/analytics" element={<ProjectAnalyticsPage />} />
                        </Routes>
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });
    }

    it('R6 + R4: auto-suggests & applies factor table, then renders calibration bands and seed spread', async () => {
        let currentConfig = makeConfig([]);

        httpMock.get.mockImplementation((url: string) => {
            if (url.includes('/api/projects/proj-evo/hub')) return Promise.resolve({ data: makeBaseHub() });
            if (url.includes('/api/projects/proj-evo/analytics/config')) return Promise.resolve({ data: currentConfig });
            if (url.includes('/api/jobs')) return Promise.resolve({ data: { jobs: makeBaseJobs() } });
            return Promise.resolve({ data: {} });
        });

        httpMock.put.mockImplementation((url: string, body: Record<string, unknown>) => {
            if (url.includes('/api/projects/proj-evo/analytics/config')) {
                currentConfig = { ...currentConfig, config: body as typeof currentConfig.config };
                return Promise.resolve({ data: currentConfig });
            }
            return Promise.resolve({ data: {} });
        });

        httpMock.post.mockImplementation((url: string) => {
            if (url.includes('/api/analytics/protein-stats/suggest-factor-table')) {
                return Promise.resolve({
                    data: {
                        project_id: 'proj-evo',
                        suggested_rows: [
                            { job_id: 'job_a', row_factor: 'VariantA', col_factor: 'Partner1', label: 'VariantA__Partner1', expected_positive: true },
                            { job_id: 'job_b', row_factor: 'VariantB', col_factor: 'Partner1', label: 'VariantB__Partner1', expected_positive: false },
                        ],
                        row_factors: ['VariantA', 'VariantB'],
                        col_factors: ['Partner1'],
                        unmatched_job_ids: ['job_out'],
                        strategy: 'double_underscore_delimiter',
                        confidence_note: 'Parsed 2/3 completed jobs cleanly.',
                    },
                });
            }
            if (url.includes('/api/analytics/protein-stats/factorial-matrix')) {
                return Promise.resolve({
                    data: {
                        stats_toolkit_status: 'ready',
                        metric: 'ipsae',
                        aggregation_unit: 'seed_mean',
                        row_levels: ['VariantA', 'VariantB'],
                        col_levels: ['Partner1'],
                        matrix_cells: [
                            {
                                job_id: 'job_a', row_factor: 'VariantA', col_factor: 'Partner1', expected_positive: true,
                                n_designs: 15, n_seeds: 3, n_units: 3, mean: 0.84, median: 0.85, std: 0.02, iqr: 0.03,
                                summary_value: 0.85, seed_min: 0.81, seed_max: 0.87, seed_iqr: 0.03,
                                seed_values: [0.81, 0.85, 0.87], calibration_band: 'above',
                            },
                            {
                                job_id: 'job_b', row_factor: 'VariantB', col_factor: 'Partner1', expected_positive: false,
                                n_designs: 15, n_seeds: 3, n_units: 3, mean: 0.58, median: 0.58, std: 0.04, iqr: 0.05,
                                summary_value: 0.58, seed_min: 0.54, seed_max: 0.62, seed_iqr: 0.05,
                                seed_values: [0.54, 0.58, 0.62], calibration_band: 'gray_zone',
                            },
                        ],
                        anova_subgrid: null,
                        factorial_anova: { status: 'skipped', reason: 'Single column' },
                        pca: { status: 'skipped', reason: 'Need >=2 columns' },
                        clustering: { status: 'skipped' },
                        contrasts: { status: 'completed', items: [] },
                        tools_invoked: ['descriptive.summary'],
                    },
                });
            }
            return Promise.resolve({ data: {} });
        });

        await renderAnalytics();
        await vi.waitFor(() => {
            expect(container!.textContent).toContain('Auto-Suggest Factor Table');
        });

        // Click Auto-Suggest Factor Table
        const suggestBtn = Array.from(container!.querySelectorAll('button')).find((b) =>
            b.textContent?.includes('Auto-Suggest Factor Table'),
        )!;
        await act(async () => { suggestBtn.click(); });

        await vi.waitFor(() => {
            expect(container!.textContent).toContain('2 matched jobs');
            expect(container!.textContent).toContain('Parsed 2/3 completed jobs cleanly.');
        });

        // Explicitly apply suggested rows
        const applyBtn = Array.from(container!.querySelectorAll('button')).find((b) =>
            b.textContent?.includes('Apply Suggested Factor Table'),
        )!;
        await act(async () => { applyBtn.click(); });

        await vi.waitFor(() => {
            expect(httpMock.put).toHaveBeenCalledWith(
                '/api/projects/proj-evo/analytics/config',
                expect.objectContaining({
                    factor_rows: expect.arrayContaining([
                        expect.objectContaining({ job_id: 'job_a', row_factor: 'VariantA', col_factor: 'Partner1' }),
                    ]),
                }),
            );
            expect(container!.textContent).toContain('Factor Table (2)');
        });

        // Enter calibration threshold + gray margin and run factorial matrix
        const thresholdInput = container!.querySelector('input[aria-label="Calibration threshold"]') as HTMLInputElement;
        const marginInput = container!.querySelector('input[aria-label="Calibration gray margin"]') as HTMLInputElement;
        await act(async () => {
            setInputValue(thresholdInput, '0.60');
            setInputValue(marginInput, '0.05');
        });

        const runBtn = Array.from(container!.querySelectorAll('button')).find((b) =>
            b.textContent?.includes('Run Factorial & PCA'),
        )!;
        await act(async () => { runBtn.click(); });

        await vi.waitFor(() => {
            expect(httpMock.post).toHaveBeenCalledWith(
                '/api/analytics/protein-stats/factorial-matrix',
                expect.objectContaining({
                    calibration_threshold: 0.6,
                    calibration_gray_margin: 0.05,
                }),
                expect.anything(),
            );
            expect(container!.textContent).toContain('Above');
            expect(container!.textContent).toContain('Gray');
            expect(container!.textContent).toContain('IQR 0.03');
            expect(container!.textContent).toContain('S1: 0.810');
            expect(container!.textContent).toContain('S3: 0.870');
        });
    });

    it('R3-metric: runs paired compare with outgroup reference and displays polarity badges', async () => {
        httpMock.get.mockImplementation((url: string) => {
            if (url.includes('/api/projects/proj-evo/hub')) return Promise.resolve({ data: makeBaseHub() });
            if (url.includes('/api/projects/proj-evo/analytics/config')) return Promise.resolve({ data: makeConfig([]) });
            if (url.includes('/api/jobs')) return Promise.resolve({ data: { jobs: makeBaseJobs() } });
            return Promise.resolve({ data: {} });
        });

        httpMock.post.mockImplementation((url: string) => {
            if (url.includes('/api/analytics/protein-stats/paired-compare')) {
                return Promise.resolve({
                    data: {
                        stats_toolkit_status: 'ready',
                        reason: null,
                        label_a: 'Paralog / Variant A',
                        label_b: 'Paralog / Variant B',
                        metric: 'ipsae',
                        n_pairs: 2,
                        pairs: [
                            {
                                pair_id: 'pair_1', value_a: 0.82, value_b: 0.41, delta: -0.41,
                                outgroup_value: 0.80, delta_a_vs_outgroup: 0.02, delta_b_vs_outgroup: -0.39,
                                polarity: 'derived_b',
                            },
                            {
                                pair_id: 'pair_2', value_a: 0.79, value_b: 0.78, delta: -0.01,
                                outgroup_value: 0.80, delta_a_vs_outgroup: -0.01, delta_b_vs_outgroup: -0.02,
                                polarity: 'ancestral_retained',
                            },
                        ],
                        wilcoxon: { statistic: 0, p_value: 0.042, stats_run: { run_id: 'st-wilc-1', tool_id: 'inference.wilcoxon_signed_rank' } },
                        paired_t: null,
                        delta_bootstrap_ci: { estimate: -0.21, ci_low: -0.4, ci_high: -0.02 },
                        tools_invoked: ['inference.wilcoxon_signed_rank'],
                    },
                });
            }
            return Promise.resolve({ data: {} });
        });

        await renderAnalytics('/projects/proj-evo/analytics?jobs=job_a,job_b,job_out&tab=calibration');
        await vi.waitFor(() => {
            expect(container!.textContent).toContain('Paired Condition Δ & Outgroup Polarity');
            expect(container!.textContent).toContain('No outgroup');
            expect(container!.textContent).toContain('VariantA__Partner1');
        });

        const selectA = container!.querySelector('select[aria-label="Paralog / Variant A jobs"]') as HTMLSelectElement;
        const selectB = container!.querySelector('select[aria-label="Paralog / Variant B jobs"]') as HTMLSelectElement;
        const outgroupRefInput = container!.querySelector('input[aria-label="Outgroup reference value"]') as HTMLInputElement;

        await act(async () => {
            selectA.options[0]!.selected = true;
            selectA.options[1]!.selected = true;
            selectA.dispatchEvent(new Event('change', { bubbles: true }));
            selectB.options[1]!.selected = true;
            selectB.options[2]!.selected = true;
            selectB.dispatchEvent(new Event('change', { bubbles: true }));
            setInputValue(outgroupRefInput, '0.80');
        });

        const runPairedBtn = Array.from(container!.querySelectorAll('button')).find((b) =>
            b.textContent?.includes('Run Paired Δ'),
        )!;
        await act(async () => { runPairedBtn.click(); });

        await vi.waitFor(() => {
            expect(httpMock.post).toHaveBeenCalledWith(
                '/api/analytics/protein-stats/paired-compare',
                expect.objectContaining({
                    outgroup_reference_value: 0.8,
                    outgroup_tolerance: 0.05,
                }),
                expect.anything(),
            );
            expect(container!.textContent).toContain('Derived B');
            expect(container!.textContent).toContain('Ancestral retained');
        });
    });

    it('R2 + R3-structural + R5: renders paralog contact diff, Mol* diff coloring, and interface ESP complementarity', async () => {
        httpMock.get.mockImplementation((url: string) => {
            if (url.includes('/api/projects/proj-evo/hub')) return Promise.resolve({ data: makeBaseHub() });
            if (url.includes('/api/projects/proj-evo/analytics/config')) return Promise.resolve({ data: makeConfig([]) });
            if (url.includes('/api/jobs')) return Promise.resolve({ data: { jobs: makeBaseJobs() } });
            if (url.includes('/api/analytics/structural-cross-analysis/cross-evo-1')) {
                return Promise.resolve({
                    data: {
                        run_id: 'cross-evo-1',
                        status: 'completed',
                        cache_hit: false,
                        selection_signature: 'sig-evo-1',
                        config: {},
                        jobs: [
                            {
                                job_id: 'job_a', job_name: 'VariantA__Partner1', anchor_chain: 'A', is_reference: true,
                                n_models: 15, anchor_length: 200, mapped_canonical_residues: 200, medoid_index: 0,
                                medoid_design_id: 'd1', medoid_design_name: 's1', medoid_display_label: 'seed1',
                                medoid_plddt: 93, medoid_selection_method: 'stats_toolkit', mean_rmsf_angstrom: 0.5,
                                peak_rmsf_angstrom: 1.8, helix_spans: [],
                            },
                        ],
                        pairwise_comparisons: [],
                        pocket_widths: [],
                        residue_rmsf: [],
                        paralog_diff: {
                            summary: {
                                gained_contacts: 2,
                                lost_contacts: 1,
                                gained_salt_bridges: 1,
                                lost_salt_bridges: 1,
                                retained_contacts: 8,
                            },
                            contact_diffs: [
                                {
                                    ref_pos: 42, partner_pos: 18, interaction_type: 'salt_bridge',
                                    persistence_a: 0.9, persistence_b: 0.1, persistence_outgroup: 0.85,
                                    delta_persistence: -0.8, status: 'lost', polarity: 'derived_b',
                                },
                            ],
                            residue_deltas: [],
                            molstar_diff_values: { '42': -0.8, '55': 0.6 },
                        },
                        stats_toolkit_status: 'ready',
                    },
                });
            }
            if (url.includes('/api/analytics/structural-surface/surf-evo-1')) {
                return Promise.resolve({
                    data: {
                        run_id: 'surf-evo-1',
                        status: 'completed',
                        cache_hit: false,
                        selection_signature: 'sig-surf-1',
                        physics: { ionic_strength_mM: 150 },
                        jobs: [],
                        pairwise_charge_diffs: [],
                        residue_surface: [],
                        interface_complementarity: [
                            {
                                job_id: 'job_a', job_name: 'VariantA__Partner1', design_id: 'd1', is_reference: true,
                                status: 'completed', receptor_chain: 'A', partner_chain: 'B', n_interface_pairs: 14,
                                pearson_r: -0.742, cosine_similarity: -0.68, opposing_charge_fraction: 0.79,
                                net_charge_product: -12, interface_salt_bridge_count: 3, delta_vs_reference: 0.0,
                            },
                            {
                                job_id: 'job_out', job_name: 'Outgroup__Monomer', design_id: 'd3', is_reference: false,
                                status: 'monomer', receptor_chain: 'A', partner_chain: null, n_interface_pairs: 0,
                                pearson_r: null, cosine_similarity: null, opposing_charge_fraction: null,
                                net_charge_product: null, interface_salt_bridge_count: 0, delta_vs_reference: null,
                            },
                        ],
                        stats_toolkit_status: 'ready',
                    },
                });
            }
            return Promise.resolve({ data: {} });
        });

        httpMock.post.mockImplementation((url: string) => {
            if (url.includes('/api/analytics/structural-cross-analysis')) {
                return Promise.resolve({ data: { run_id: 'cross-evo-1', status: 'queued' } });
            }
            if (url.includes('/api/analytics/structural-surface')) {
                return Promise.resolve({ data: { run_id: 'surf-evo-1', status: 'queued' } });
            }
            return Promise.resolve({ data: {} });
        });

        await renderAnalytics('/projects/proj-evo/analytics?jobs=job_a,job_b,job_out&tab=structural');
        await vi.waitFor(() => {
            expect(container!.textContent).toContain('Contact Persistence & Paralog Diff');
            expect(container!.textContent).toContain('VariantA__Partner1');
        });

        // Select Paralog A, B, Outgroup and enable Interface ESP complementarity
        const jobASelect = container!.querySelector('select[aria-label="Paralog diff Job A"]') as HTMLSelectElement;
        const jobBSelect = container!.querySelector('select[aria-label="Paralog diff Job B"]') as HTMLSelectElement;
        const outSelect = container!.querySelector('select[aria-label="Paralog diff Outgroup"]') as HTMLSelectElement;
        const espCheckbox = container!.querySelector('input[aria-label="Interface ESP complementarity"]') as HTMLInputElement;

        await act(async () => {
            setInputValue(jobASelect, 'job_a');
            setInputValue(jobBSelect, 'job_b');
            setInputValue(outSelect, 'job_out');
            espCheckbox.click();
        });

        const runCrossBtn = Array.from(container!.querySelectorAll('button')).find((b) =>
            b.textContent?.includes('Run Medoids, RMSF & Hinge'),
        )!;
        const runSurfBtn = Array.from(container!.querySelectorAll('button')).find((b) =>
            b.textContent?.includes('Run Surface SASA & ESP'),
        )!;
        await act(async () => {
            runCrossBtn.click();
            runSurfBtn.click();
        });

        await vi.waitFor(() => {
            expect(httpMock.post).toHaveBeenCalledWith(
                '/api/analytics/structural-cross-analysis',
                expect.objectContaining({
                    compute_contact_persistence: true,
                    paralog_diff_pair: expect.objectContaining({
                        job_a_id: 'job_a',
                        job_b_id: 'job_b',
                        outgroup_job_id: 'job_out',
                    }),
                }),
            );
            expect(httpMock.post).toHaveBeenCalledWith(
                '/api/analytics/structural-surface',
                expect.objectContaining({
                    compute_interface_complementarity: true,
                }),
            );
            expect(container!.textContent).toContain('+2 gained');
            expect(container!.textContent).toContain('−1 lost');
            expect(container!.textContent).toContain('Derived B');
            expect(container!.textContent).toContain('-0.742');
            expect(container!.textContent).toContain('79%');
            expect(container!.textContent).toContain('Monomer (no interface)');
        });

        // Color Mol* by Contact Diff
        const colorDiffBtn = Array.from(container!.querySelectorAll('button')).find((b) =>
            b.textContent?.includes('Color Mol* by Contact Diff'),
        )!;
        await act(async () => { colorDiffBtn.click(); });

        await vi.waitFor(() => {
            expect(molstarState.lastResidueColorTrack?.trackId).toContain('contact-diff:');
            expect(molstarState.lastResidueColorTrack?.colorByResidueKey['A:42']).toBeDefined();
        });
    });

    it('R1: computes MSA clade-contrast SDP split and projects JSD onto Mol* 3D', async () => {
        httpMock.get.mockImplementation((url: string) => {
            if (url.includes('/api/projects/proj-evo/hub')) return Promise.resolve({ data: makeBaseHub() });
            if (url.includes('/api/projects/proj-evo/analytics/config')) return Promise.resolve({ data: makeConfig([]) });
            if (url.includes('/api/jobs')) return Promise.resolve({ data: { jobs: makeBaseJobs() } });
            if (url.includes('/api/family-msa/projects/proj-evo/linkable-msas')) {
                return Promise.resolve({
                    data: {
                        items: [{
                            receipt_id: 'msa-rcpt-1',
                            entity_kind: 'family_msa_import',
                            title: 'Homolog Family Alignment',
                            molecule: 'protein',
                            sequence_count: 24,
                            alignment_length: 210,
                        }],
                    },
                });
            }
            return Promise.resolve({ data: {} });
        });

        httpMock.post.mockImplementation((url: string) => {
            if (url.includes('/api/family-msa/projects/proj-evo/conservation-projection')) {
                return Promise.resolve({
                    data: {
                        receipt_id: 'msa-rcpt-1',
                        entity_kind: 'family_msa_import',
                        title: 'Homolog Family Alignment',
                        matched_row_id: 'seq_a1',
                        matched_row_label: 'seq_a1',
                        match_method: 'semi_global',
                        sequence_identity: 0.96,
                        coverage: 0.98,
                        n_taxa: 24,
                        n_columns: 210,
                        mapped_count: 200,
                        total_positions: 200,
                        tracks: [
                            { aligned_pos: 10, residue: 'D', column_index: 9, consensus: 'D', occupancy: 1.0, shannon_entropy: 0.1, conservation_entropy: 0.9, gap_weighted_conservation: 0.9 },
                            { aligned_pos: 88, residue: 'K', column_index: 87, consensus: 'K', occupancy: 1.0, shannon_entropy: 0.4, conservation_entropy: 0.6, gap_weighted_conservation: 0.6 },
                        ],
                        clade_contrast: {
                            clade_a_label: 'Clade A',
                            clade_b_label: 'Clade B',
                            clade_a_count: 10,
                            clade_b_count: 11,
                            ambiguous_count: 1,
                            status: 'completed',
                            warning: null,
                            molstar_jsd_values: { '88': 0.92, '10': 0.12 },
                            stats_toolkit_status: 'ready',
                            stats_run_ref: { run_id: 'st-sdp-1', tool_id: 'clade_contrast_sdp' },
                            sites: [
                                {
                                    rank: 1, ref_pos: 88, column_index: 87, ref_residue: 'K', jsd_score: 0.92,
                                    clade_a_entropy: 0.05, clade_b_entropy: 0.08, clade_a_consensus: 'K', clade_b_consensus: 'E',
                                    clade_a_consensus_freq: 0.95, clade_b_consensus_freq: 0.91, divergence_type: 'type_ii',
                                    is_interface: true, outgroup_residue: 'K', outgroup_polarity: 'derived_b',
                                },
                            ],
                        },
                    },
                });
            }
            return Promise.resolve({ data: {} });
        });

        await renderAnalytics('/projects/proj-evo/analytics?jobs=job_a,job_b,job_out&tab=contacts');
        await vi.waitFor(() => {
            expect(container!.textContent).toContain('Homolog Family Alignment');
        });

        const msaSelect = container!.querySelector('select[aria-label="Link project Family MSA"]') as HTMLSelectElement;
        const patternsA = container!.querySelector('input[aria-label="Clade A patterns"]') as HTMLInputElement;
        const patternsB = container!.querySelector('input[aria-label="Clade B patterns"]') as HTMLInputElement;
        const seqIdsA = container!.querySelector('input[aria-label="Clade A sequence IDs"]') as HTMLInputElement;
        const outgroupInput = container!.querySelector('input[aria-label="Outgroup sequence ID"]') as HTMLInputElement;
        const persistCb = container!.querySelector('input[aria-label="Persist to Stats Toolkit"]') as HTMLInputElement;

        await act(async () => {
            setInputValue(msaSelect, 'msa-rcpt-1');
            setInputValue(patternsA, '^groupA_');
            setInputValue(patternsB, '^groupB_');
            setInputValue(seqIdsA, 'seq_a1, seq_a2');
            setInputValue(outgroupInput, 'seq_out_1');
            persistCb.click();
        });

        const projectBtn = Array.from(container!.querySelectorAll('button')).find((b) =>
            b.textContent?.includes('Project MSA Conservation'),
        )!;
        await act(async () => { projectBtn.click(); });

        await vi.waitFor(() => {
            expect(httpMock.post).toHaveBeenCalledWith(
                '/api/family-msa/projects/proj-evo/conservation-projection',
                expect.objectContaining({
                    receipt_id: 'msa-rcpt-1',
                    clade_a_patterns: ['^groupA_'],
                    clade_b_patterns: ['^groupB_'],
                    clade_a_sequence_ids: ['seq_a1', 'seq_a2'],
                    outgroup_sequence_id: 'seq_out_1',
                    persist_to_stats_toolkit: true,
                }),
                expect.anything(),
            );
            expect(container!.textContent).toContain('Type II');
            expect(container!.textContent).toContain('0.920');
            expect(container!.textContent).toContain('K (derived_b)');
            expect(container!.querySelector('svg[aria-label="Conservation vs Clade JSD track"]')).not.toBeNull();
        });

        // Project JSD onto Mol* 3D -> switches to Tab 3 and sets JSD color track
        const jsdMolBtn = Array.from(container!.querySelectorAll('button')).find((b) =>
            b.textContent?.includes('Project JSD onto Mol* 3D'),
        )!;
        await act(async () => { jsdMolBtn.click(); });

        await vi.waitFor(() => {
            expect(container!.textContent).toContain('Aligned 3D Medoid Superposition (Mol*)');
            expect(molstarState.lastResidueColorTrack?.trackId).toBe('jsd:msa-rcpt-1');
            expect(molstarState.lastResidueColorTrack?.colorByResidueKey['A:88']).toBeDefined();
        });
    });
});
