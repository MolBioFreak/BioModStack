import React, { act, useEffect } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { MolstarViewerProps } from '../../src/components/MolstarViewer';
import type { StructureSceneController } from '../../src/structureViewer/runtime/StructureSceneController';
import type { CohortCompareRequest, CohortCompareResponse, CohortRunSummary } from '../../src/features/analytics/cohortCompareApi';

const httpMock = vi.hoisted(() => ({
    post: vi.fn(),
    get: vi.fn(),
}));

const viewerState = vi.hoisted(() => ({
    lastProps: null as MolstarViewerProps | null,
    focusCalls: [] as Array<Record<string, unknown>>,
}));

vi.mock('../../src/lib/api/http', () => ({
    api: {
        post: httpMock.post,
        get: httpMock.get,
        interceptors: { request: { use: vi.fn() } },
    },
}));

vi.mock('../../src/components/MolstarViewer', () => ({
    default: function MockMolstarViewer(props: MolstarViewerProps) {
        viewerState.lastProps = props;
        useEffect(() => {
            const fakeController = {
                focus: (residue: Record<string, unknown>) => {
                    viewerState.focusCalls.push(residue);
                    return Promise.resolve({ status: 'ok', value: undefined });
                },
            } as unknown as StructureSceneController;
            props.onSceneControllerChange?.(fakeController);
            return () => {
                props.onSceneControllerChange?.(null);
            };
        }, [props.onSceneControllerChange]);
        return (
            <div
                data-mock-molstar-viewer="true"
                data-structure-url={props.structureUrl ?? ''}
                data-overlay-count={String(props.overlayStructures?.length ?? 0)}
                data-selection-count={String(props.selections?.length ?? 0)}
            >
                {props.label}
            </div>
        );
    },
}));

import {
    CohortStructuralComparePane,
    MAX_SUPERPOSED_STRUCTURES,
    type CohortOverlayStructurePayload,
} from '../../src/features/analytics/CohortStructuralComparePane';
import { BatchComparePane } from '../../src/components/BatchComparePane';

const IDENTITY_4X4 = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
const KABSCH_4X4_RUN2 = [0.866, -0.5, 0, 1.25, 0.5, 0.866, 0, -0.75, 0, 0, 1, 0.4, 0, 0, 0, 1];

function makeRun(idx: number, overrides: Partial<CohortRunSummary> = {}): CohortRunSummary {
    const jobId = `job-${idx}`;
    const designId = `design-${idx}`;
    return {
        job_id: jobId,
        job_name: idx === 1 ? '22_Ba' : idx === 2 ? '23_Bb' : `Run_${idx}`,
        chain_labels: { A: 'MyoVBa_GTD', B: 'Rab11a' },
        anchor_chain: 'A',
        partner_chain: 'B',
        n_models: 25,
        n_seeds: 5,
        anchor_length: 396,
        aligned_residues: 386,
        core_residues: 333,
        representative_design_id: designId,
        representative_design_name: `model_${idx}_s101_0`,
        representative_pdb_url: `/api/designs/${designId}/structure`,
        aligned_cif_url: `/api/analytics/cohort-compare/cohort-run-1/aligned-cif?job_id=${jobId}&design_id=${designId}`,
        transform_row_major_4x4: idx === 1 ? IDENTITY_4X4 : [
            0.9, -0.436, 0, idx * 0.5,
            0.436, 0.9, 0, -idx * 0.25,
            0, 0, 1, idx * 0.1,
            0, 0, 0, 1,
        ],
        is_reference: idx === 1,
        core_rmsd_median: idx === 1 ? 0.0 : 1.42 + idx * 0.1,
        partner_lrmsd_median: idx === 1 ? 0.0 : 1.85 + idx * 0.2,
        partner_tilt_deg_median: idx === 1 ? 0.0 : 5.6 + idx,
        iptm_median: 0.89 - idx * 0.02,
        ptm_median: 0.86 - idx * 0.01,
        ...overrides,
    };
}

function makeCompletedResponse(overrides: Partial<CohortCompareResponse> = {}): CohortCompareResponse {
    const run1 = makeRun(1, { transform_row_major_4x4: IDENTITY_4X4 });
    const run2 = makeRun(2, { transform_row_major_4x4: KABSCH_4X4_RUN2 });
    return {
        run_id: 'cohort-run-1',
        status: 'completed',
        cache_hit: false,
        selection_signature: 'sig-abc123',
        error_message: null,
        config: {
            job_ids: ['job-1', 'job-2'],
            reference_job_id: 'job-1',
            anchor_chain: 'A',
            partner_chain: 'B',
            apo_job_ids: ['apo-1'],
            plddt_threshold: 80,
            contact_cutoff_angstrom: 4.5,
            alignment_mode: 'sequence_global',
            reference_label: null,
            reference_numbering_offset: 1,
        },
        runs: [run1, run2],
        models: [
            {
                job_id: 'job-1',
                job_name: '22_Ba',
                design_id: 'design-1a',
                design_name: 'ba_s101_0',
                display_label: 's101 · #1',
                seed: 101,
                sample: 0,
                iptm: 0.89,
                ptm: 0.86,
                conf_score: 0.88,
                core_rmsd: 0.82,
                partner_lrmsd: 1.12,
                partner_tilt_deg: 3.4,
                interface_contact_count: 29,
                mean_anchor_plddt: 92.4,
                mean_interface_plddt: 90.1,
                transform_row_major_4x4: IDENTITY_4X4,
            },
            {
                job_id: 'job-1',
                job_name: '22_Ba',
                design_id: 'design-1b',
                design_name: 'ba_s202_0',
                display_label: 's202 · #1',
                seed: 202,
                sample: 0,
                iptm: 0.87,
                ptm: 0.85,
                conf_score: 0.86,
                core_rmsd: 0.94,
                partner_lrmsd: 1.38,
                partner_tilt_deg: 4.1,
                interface_contact_count: 27,
                mean_anchor_plddt: 91.8,
                mean_interface_plddt: 89.4,
                transform_row_major_4x4: IDENTITY_4X4,
            },
            {
                job_id: 'job-2',
                job_name: '23_Bb',
                design_id: 'design-2a',
                design_name: 'bb_s101_0',
                display_label: 's101 · #1',
                seed: 101,
                sample: 0,
                iptm: 0.83,
                ptm: 0.84,
                conf_score: 0.83,
                core_rmsd: 1.54,
                partner_lrmsd: 2.25,
                partner_tilt_deg: 7.2,
                interface_contact_count: 22,
                mean_anchor_plddt: 90.2,
                mean_interface_plddt: 87.6,
                transform_row_major_4x4: KABSCH_4X4_RUN2,
            },
            {
                job_id: 'job-2',
                job_name: '23_Bb',
                design_id: 'design-2b',
                design_name: 'bb_s202_0',
                display_label: 's202 · #1',
                seed: 202,
                sample: 0,
                iptm: 0.81,
                ptm: 0.82,
                conf_score: 0.81,
                core_rmsd: 1.72,
                partner_lrmsd: 2.61,
                partner_tilt_deg: 8.5,
                interface_contact_count: 20,
                mean_anchor_plddt: 89.5,
                mean_interface_plddt: 86.2,
                transform_row_major_4x4: KABSCH_4X4_RUN2,
            },
        ],
        models_total: 4,
        models_offset: 0,
        models_limit: 500,
        contacts: [
            {
                aligned_pos: 254,
                canonical_label: 'W254',
                reference_residue: 'W254',
                per_run: {
                    'job-1': {
                        residue: 'W254',
                        res_num: 254,
                        k: 25,
                        n: 25,
                        persistence: 1.0,
                        min_dist_median: 3.15,
                        ci_low: 0.86,
                        ci_high: 1.0,
                        fisher_p: null,
                        fdr_q: null,
                    },
                    'job-2': {
                        residue: 'W246',
                        res_num: 246,
                        k: 14,
                        n: 25,
                        persistence: 0.56,
                        min_dist_median: 3.85,
                        ci_low: 0.35,
                        ci_high: 0.76,
                        fisher_p: 0.004,
                        fdr_q: 0.012,
                    },
                },
            },
            {
                aligned_pos: 261,
                canonical_label: 'D261',
                reference_residue: 'D261',
                per_run: {
                    'job-1': {
                        residue: 'D261',
                        res_num: 261,
                        k: 22,
                        n: 25,
                        persistence: 0.88,
                        min_dist_median: 3.42,
                        ci_low: 0.69,
                        ci_high: 0.97,
                        fisher_p: null,
                        fdr_q: null,
                    },
                    'job-2': {
                        residue: 'D253',
                        res_num: 253,
                        k: 20,
                        n: 25,
                        persistence: 0.8,
                        min_dist_median: 3.55,
                        ci_low: 0.59,
                        ci_high: 0.93,
                        fisher_p: 0.7,
                        fdr_q: 0.7,
                    },
                },
            },
        ],
        residue_plddt: [
            {
                aligned_pos: 250,
                canonical_label: 'G250',
                per_run_plddt: { 'job-1': 91.5, 'job-2': 89.2 },
                per_run_delta_plddt: { 'job-1': 2.1, 'job-2': 0.8 },
            },
            {
                aligned_pos: 254,
                canonical_label: 'W254',
                per_run_plddt: { 'job-1': 94.2, 'job-2': 91.4 },
                per_run_delta_plddt: { 'job-1': 4.6, 'job-2': 1.5 },
            },
            {
                aligned_pos: 261,
                canonical_label: 'D261',
                per_run_plddt: { 'job-1': 88.6, 'job-2': 84.1 },
                per_run_delta_plddt: { 'job-1': -1.2, 'job-2': -3.4 },
            },
        ],
        parquet_artifacts: {
            models: { path: '/tmp/models.parquet', sha256: 'a'.repeat(64), rows: 4 },
            contacts: { path: '/tmp/contacts.parquet', sha256: 'b'.repeat(64), rows: 4 },
            residue_plddt: { path: '/tmp/plddt.parquet', sha256: 'c'.repeat(64), rows: 6 },
        },
        stats_toolkit: {
            status: 'ready',
            reason: null,
            tools_invoked: [
                'descriptive.summary',
                'descriptive.hierarchical_summary',
                'inference.kruskal_wallis',
                'inference.two_proportion_test',
                'inference.binomial_exact',
                'inference.adjust_p_values',
                'inference.correlation_matrix',
                'ranking.pareto_front',
                'multivariate.pca',
            ],
            runs: { summary: { run_id: 'stats-run-77' } },
            descriptive_by_run: {
                'job-1': {
                    columns: {
                        core_rmsd: { median: 0.88, q1: 0.82, q3: 0.94, iqr: 0.12 },
                        partner_lrmsd: { median: 1.25, q1: 1.12, q3: 1.38, iqr: 0.26 },
                        partner_tilt_deg: { median: 3.75, q1: 3.4, q3: 4.1, iqr: 0.7 },
                    },
                },
                'job-2': {
                    columns: {
                        core_rmsd: { median: 1.63, q1: 1.54, q3: 1.72, iqr: 0.18 },
                        partner_lrmsd: { median: 2.43, q1: 2.25, q3: 2.61, iqr: 0.36 },
                        partner_tilt_deg: { median: 7.85, q1: 7.2, q3: 8.5, iqr: 1.3 },
                    },
                },
            },
            seed_stratified: {
                'job-1': {
                    series_results: {
                        partner_lrmsd: { stratum_mean_median: 1.25, stratum_mean_iqr: 0.18, between_range: 0.26 },
                    },
                },
                'job-2': {
                    series_results: {
                        partner_lrmsd: { stratum_mean_median: 2.43, stratum_mean_iqr: 0.22, between_range: 0.36 },
                    },
                },
            },
            group_tests: {
                partner_lrmsd: {
                    kruskal_wallis: {
                        statistic: 11.42,
                        p_value: 0.0007,
                        epsilon_squared: 0.612,
                        significant: true,
                    },
                    mann_whitney: [
                        {
                            group_a: 'job-1',
                            group_b: 'job-2',
                            p_value: 0.002,
                            adjusted_p_value: 0.004,
                            significant: true,
                        },
                    ],
                },
            },
            correlations: {
                method: 'spearman',
                pairs: [
                    {
                        var_a: 'iptm',
                        var_b: 'partner_lrmsd',
                        statistic: -0.92,
                        p_value: 0.003,
                        adjusted_p_value: 0.006,
                        significant: true,
                    },
                ],
            },
            pareto: {
                n_rows: 4,
                pareto_count: 1,
                front_ranks: [1, 2, 2, 3],
                desirability_scores: [0.95, 0.81, 0.55, 0.42],
                pareto_indices: [0],
                design_ids: ['design-1a', 'design-1b', 'design-2a', 'design-2b'],
            },
            pca: {
                n_samples: 4,
                n_features: 3,
                n_components: 2,
                feature_names: ['iptm', 'core_rmsd', 'partner_lrmsd'],
                explained_variance_ratio: [0.74, 0.21],
                cumulative_explained_variance_ratio: [0.74, 0.95],
                loadings: [
                    [0.62, -0.54, -0.57],
                    [0.31, 0.78, -0.54],
                ],
                scores: [
                    [-1.2, 0.4],
                    [-0.8, -0.2],
                    [0.9, 0.3],
                    [1.1, -0.5],
                ],
                job_ids: ['job-1', 'job-1', 'job-2', 'job-2'],
            },
        },
        ...overrides,
    };
}

let root: Root;
let container: HTMLDivElement;

beforeEach(() => {
    httpMock.post.mockReset();
    httpMock.get.mockReset();
    viewerState.lastProps = null;
    viewerState.focusCalls = [];
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
});

afterEach(async () => {
    await act(async () => {
        root.unmount();
    });
    document.body.replaceChildren();
});

describe('CohortStructuralComparePane', () => {
    it('polls queued -> running -> completed AnalysisRun smoothly and renders completed panels', async () => {
        vi.useFakeTimers();
        try {
            const completed = makeCompletedResponse();
            httpMock.post.mockResolvedValueOnce({
                status: 202,
                data: { ...completed, status: 'queued', runs: [], models: [], contacts: [], residue_plddt: [] },
            });
            httpMock.get
                .mockResolvedValueOnce({
                    status: 200,
                    data: { ...completed, status: 'running', runs: [], models: [], contacts: [], residue_plddt: [] },
                })
                .mockResolvedValueOnce({
                    status: 200,
                    data: completed,
                });

            await act(async () => {
                root.render(
                    <CohortStructuralComparePane
                        jobIds={['job-1', 'job-2']}
                        jobs={[
                            { id: 'job-1', name: '22_Ba', chain_labels: { A: 'MyoVBa_GTD', B: 'Rab11a' } },
                            { id: 'job-2', name: '23_Bb', chain_labels: { A: 'MyoVBa_GTD', B: 'Rab11a' } },
                        ]}
                        pollIntervalMs={25}
                    />,
                );
                await Promise.resolve();
            });

            // First poll happens immediately after queued POST response and moves to running
            expect(container.querySelector('[data-cohort-status="running"]')).not.toBeNull();

            // Advance timer to trigger second poll which returns completed
            await act(async () => {
                await vi.advanceTimersByTimeAsync(30);
            });

            expect(container.querySelector('[data-cohort-convergence-table="true"]')).not.toBeNull();
            expect(httpMock.post).toHaveBeenCalledTimes(1);
            expect(httpMock.get).toHaveBeenCalledTimes(2);
            expect(httpMock.get).toHaveBeenCalledWith(
                '/api/analytics/cohort-compare/cohort-run-1',
                expect.any(Object),
            );
            expect(container.querySelector('[data-cohort-status]')).toBeNull();
        } finally {
            vi.useRealTimers();
        }
    });

    it('hands representative structures + transformRowMajor4x4 to Molstar and enforces WebGL cap of 6', async () => {
        const sevenRuns = [1, 2, 3, 4, 5, 6, 7].map((i) => makeRun(i));
        const completed = makeCompletedResponse({
            runs: sevenRuns,
            config: {
                job_ids: sevenRuns.map((r) => r.job_id),
                reference_job_id: 'job-1',
                anchor_chain: 'A',
                partner_chain: 'B',
                plddt_threshold: 80,
                contact_cutoff_angstrom: 4.5,
                alignment_mode: 'sequence_global',
            },
        });
        httpMock.post.mockResolvedValueOnce({ status: 200, data: completed });

        await act(async () => {
            root.render(
                <CohortStructuralComparePane
                    jobIds={sevenRuns.map((r) => r.job_id)}
                    jobs={sevenRuns.map((r) => ({ id: r.job_id, name: r.job_name, chain_labels: r.chain_labels }))}
                />,
            );
        });

        await vi.waitFor(() => {
            expect(viewerState.lastProps?.overlayStructures?.length).toBe(MAX_SUPERPOSED_STRUCTURES - 1);
        });

        // Named chain labels appear in anchor/partner selectors
        const anchorSelect = container.querySelector('select[aria-label="Anchor chain"]') as HTMLSelectElement;
        expect(anchorSelect.textContent).toContain('A — MyoVBa_GTD');
        const partnerSelect = container.querySelector('select[aria-label="Partner chain"]') as HTMLSelectElement;
        expect(partnerSelect.textContent).toContain('B — Rab11a');

        // Verify primary URL and transformRowMajor4x4 handoff
        expect(viewerState.lastProps?.structureUrl).toBe(sevenRuns[0]!.aligned_cif_url);
        expect(viewerState.lastProps?.hideControls).toBe(false);
        const overlays = viewerState.lastProps?.overlayStructures as unknown as CohortOverlayStructurePayload[];
        expect(overlays).toHaveLength(5);
        expect(overlays[0]!.id).toBe('job-2');
        expect(overlays[0]!.transformRowMajor4x4).toEqual(sevenRuns[1]!.transform_row_major_4x4);

        // 7th checkbox is disabled at cap of 6
        const cb7 = container.querySelector('input[aria-label="Toggle 3D structure for Run_7"]') as HTMLInputElement;
        const cb2 = container.querySelector('input[aria-label="Toggle 3D structure for 23_Bb"]') as HTMLInputElement;
        expect(cb7.checked).toBe(false);
        expect(cb7.disabled).toBe(true);

        // Uncheck run 2 -> run 7 becomes toggleable and enters Molstar overlays with its 4x4 transform
        await act(async () => {
            cb2.click();
        });
        expect(cb7.disabled).toBe(false);
        await act(async () => {
            cb7.click();
        });
        const updatedOverlays = viewerState.lastProps?.overlayStructures as unknown as CohortOverlayStructurePayload[];
        expect(updatedOverlays).toHaveLength(5);
        const overlay7 = updatedOverlays.find((o) => o.id === 'job-7');
        expect(overlay7?.transformRowMajor4x4).toEqual(sevenRuns[6]!.transform_row_major_4x4);
    });

    it('renders per-seed dispersion plot, convergence table, Kruskal-Wallis/Mann-Whitney badges, and focuses 3D residue on contact heatmap click', async () => {
        const completed = makeCompletedResponse();
        httpMock.post.mockResolvedValueOnce({ status: 200, data: completed });

        await act(async () => {
            root.render(<CohortStructuralComparePane jobIds={['job-1', 'job-2']} />);
        });

        await vi.waitFor(() => {
            expect(container.querySelector('[data-cohort-dispersion-plot="true"]')).not.toBeNull();
        });

        // Per-seed dispersion plot points
        const dots = container.querySelectorAll('[data-model-point]');
        expect(dots.length).toBe(4);
        expect(container.textContent).toContain('s101');
        expect(container.textContent).toContain('s202');

        // Convergence summary + Kruskal-Wallis / Mann-Whitney badges
        const groupTests = container.querySelector('[data-cohort-group-tests="true"]');
        expect(groupTests?.textContent).toContain('Kruskal-Wallis');
        expect(groupTests?.textContent).toContain('11.42');
        expect(groupTests?.textContent).toContain('22_Ba vs 23_Bb');

        // Contact persistence heatmap badges & Clopper-Pearson CI tooltip
        const w254Run2Btn = container.querySelector(
            'button[data-contact-cell="true"][data-aligned-pos="254"][data-job-id="job-2"]',
        ) as HTMLButtonElement;
        expect(w254Run2Btn).not.toBeNull();
        expect(w254Run2Btn.textContent).toContain('14/25 (56%)');
        expect(w254Run2Btn.textContent).toContain('q=0.012');
        expect(w254Run2Btn.title).toContain('95% Clopper-Pearson CI [35%–76%]');

        // Click contact cell -> focuses residue 246 on Chain A in Molstar (both declarative selection & controller.focus)
        await act(async () => {
            w254Run2Btn.click();
        });
        expect(container.querySelector('[data-focused-residue="W254"]')?.textContent).toContain('Chain A · res 246');
        expect(viewerState.lastProps?.selections).toEqual([
            expect.objectContaining({
                chain_id: 'A',
                start_residue_number: 246,
                end_residue_number: 246,
                focus: true,
            }),
        ]);
        expect(viewerState.focusCalls).toContainEqual(
            expect.objectContaining({
                documentId: 'overlay:job-2',
                labelAsymId: 'A',
                authAsymId: 'A',
                labelSeqId: 246,
                authSeqId: 246,
            }),
        );
    });

    it('renders apo-to-holo delta-pLDDT chart and falls back to absolute aligned pLDDT when no apo baseline exists', async () => {
        const withApo = makeCompletedResponse();
        httpMock.post.mockResolvedValueOnce({ status: 200, data: withApo });

        await act(async () => {
            root.render(<CohortStructuralComparePane jobIds={['job-1', 'job-2']} />);
        });

        await vi.waitFor(() => {
            expect(container.querySelector('[data-cohort-plddt-chart="delta"]')).not.toBeNull();
        });
        expect(container.textContent).toContain('Apo-to-Holo ΔpLDDT Overlay');
        expect(container.querySelectorAll('[data-plddt-series]').length).toBe(2);

        // Re-render without apo delta values -> falls back to absolute pLDDT overlay
        const noApo = makeCompletedResponse({
            run_id: 'cohort-run-no-apo',
            config: { ...withApo.config, apo_job_ids: [] },
            residue_plddt: withApo.residue_plddt.map((row) => ({
                ...row,
                per_run_delta_plddt: {},
            })),
        });
        httpMock.post.mockResolvedValueOnce({ status: 200, data: noApo });

        await act(async () => {
            root.render(<CohortStructuralComparePane jobIds={['job-1', 'job-3']} />);
        });

        await vi.waitFor(() => {
            expect(container.querySelector('[data-cohort-plddt-chart="absolute"]')).not.toBeNull();
        });
        expect(container.textContent).toContain('Aligned Residue pLDDT Overlay');
    });

    it('displays Stats Toolkit ready badges (correlations/Pareto/PCA) vs honest unavailable state keeping 3D and contacts intact', async () => {
        const ready = makeCompletedResponse();
        httpMock.post.mockResolvedValueOnce({ status: 200, data: ready });

        await act(async () => {
            root.render(<CohortStructuralComparePane jobIds={['job-1', 'job-2']} />);
        });

        await vi.waitFor(() => {
            expect(container.querySelector('[data-stats-toolkit-status="ready"]')).not.toBeNull();
        });
        expect(container.querySelector('[data-stats-correlations="true"]')?.textContent).toContain('-0.920');
        expect(container.querySelector('[data-stats-pareto="true"]')?.textContent).toContain('#1');
        expect(container.querySelector('[data-stats-pareto="true"]')?.textContent).toContain('s101 · #1');
        expect(container.querySelector('[data-stats-pca="true"]')?.textContent).toContain('74.0%');
        expect(container.querySelector('a[href*="stats?run_id=stats-run-77"]')).not.toBeNull();

        // Now test Stats Toolkit unavailable state
        const offline = makeCompletedResponse({
            run_id: 'cohort-run-offline',
            stats_toolkit: {
                status: 'unavailable',
                reason: 'stats_toolkit_offline',
                tools_invoked: [],
                runs: {},
                descriptive_by_run: {},
                seed_stratified: {},
                group_tests: {},
                correlations: {},
                pareto: {},
                pca: {},
            },
        });
        httpMock.post.mockResolvedValueOnce({ status: 200, data: offline });

        await act(async () => {
            root.render(<CohortStructuralComparePane jobIds={['job-1', 'job-4']} />);
        });

        await vi.waitFor(() => {
            expect(container.querySelector('[data-stats-toolkit-unavailable="true"]')).not.toBeNull();
        });
        expect(container.querySelector('[data-stats-toolkit-status="unavailable"]')).not.toBeNull();
        expect(container.querySelector('[data-stats-toolkit-unavailable="true"]')?.textContent).toContain('stats_toolkit_offline');
        expect(container.querySelector('[data-stats-correlations="true"]')).toBeNull();
        expect(container.querySelector('[data-stats-pareto="true"]')).toBeNull();
        expect(container.querySelector('[data-stats-pca="true"]')).toBeNull();
        expect(container.querySelector('[data-cohort-group-tests="true"]')).toBeNull();

        // 3D superposition & contact k/N persistence remain fully intact
        expect(container.querySelector('[data-mock-molstar-viewer="true"]')).not.toBeNull();
        expect(container.querySelector('[data-cohort-contact-heatmap="true"]')?.textContent).toContain('25/25 (100%)');
        expect(container.querySelector('[data-cohort-contact-heatmap="true"]')?.textContent).toContain('14/25 (56%)');
    });

    it('wires TSV and aligned-CIF download links and forwards updated control parameters on Recompute', async () => {
        const completed = makeCompletedResponse();
        httpMock.post.mockResolvedValue({ status: 200, data: completed });

        await act(async () => {
            root.render(<CohortStructuralComparePane jobIds={['job-1', 'job-2']} />);
        });

        await vi.waitFor(() => {
            expect(container.querySelector('[data-cohort-download-tsv="true"]')).not.toBeNull();
        });

        const tsvLink = container.querySelector('[data-cohort-download-tsv="true"]') as HTMLAnchorElement;
        const cifLink = container.querySelector('[data-cohort-download-cif="true"]') as HTMLAnchorElement;
        expect(tsvLink.getAttribute('href')).toBe('/api/analytics/cohort-compare/cohort-run-1/export.tsv');
        expect(cifLink.getAttribute('href')).toBe(
            '/api/analytics/cohort-compare/cohort-run-1/aligned-cif?job_id=job-1&design_id=design-1',
        );

        // Update alignment mode, confidence filter, and reference PDB numbering disclosure
        const alignSelect = container.querySelector('select[aria-label="Alignment mode"]') as HTMLSelectElement;
        const plddtSelect = container.querySelector('select[aria-label="Confidence core filter"]') as HTMLSelectElement;
        const refLabelInput = container.querySelector('input[aria-label="Reference label"]') as HTMLInputElement;
        const refOffsetInput = container.querySelector('input[aria-label="Reference numbering offset"]') as HTMLInputElement;

        const setValue = (el: HTMLInputElement | HTMLSelectElement, val: string) => {
            const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
            Object.getOwnPropertyDescriptor(proto, 'value')?.set?.call(el, val);
            el.dispatchEvent(new Event('change', { bubbles: true }));
            el.dispatchEvent(new Event('input', { bubbles: true }));
        };

        await act(async () => {
            setValue(alignSelect, 'residue_number');
            setValue(plddtSelect, '70');
            setValue(refLabelInput, '4LX0');
            setValue(refOffsetInput, '12');
        });

        const recomputeBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Recompute')!;
        await act(async () => {
            recomputeBtn.click();
        });

        await vi.waitFor(() => {
            const payloads = httpMock.post.mock.calls.map((call) => call[1] as CohortCompareRequest);
            expect(payloads.some((p) => (
                p.alignment_mode === 'residue_number'
                && p.plddt_threshold === 70
                && p.reference_label === '4LX0'
                && p.reference_numbering_offset === 12
                && p.force_refresh === true
            ))).toBe(true);
        });
    });
});

describe('BatchComparePane Structural Cohort Compare integration', () => {
    it('exposes Structural Cohort Compare tab when >=2 structure-bearing jobs are selected while preserving existing metrics view', async () => {
        const completed = makeCompletedResponse();
        httpMock.get.mockImplementation((url: string) => {
            if (url === '/api/jobs') {
                return Promise.resolve({
                    status: 200,
                    headers: {},
                    data: {
                        total: 3,
                        jobs: [
                            {
                                id: 'job-1',
                                name: '22_Ba',
                                status: 'completed',
                                model_id: 'boltz2',
                                mode: 'complex',
                                params: { chain_labels: { A: 'MyoVBa_GTD', B: 'Rab11a' } },
                                created_at: '2026-12-01T00:00:00Z',
                                design_count: 25,
                                output_dir: '/tmp/j1',
                            },
                            {
                                id: 'job-2',
                                name: '23_Bb',
                                status: 'completed',
                                model_id: 'boltz2',
                                mode: 'complex',
                                params: { chain_labels: { A: 'MyoVBa_GTD', B: 'Rab11a' } },
                                created_at: '2026-12-02T00:00:00Z',
                                design_count: 25,
                                output_dir: '/tmp/j2',
                            },
                            {
                                id: 'job-empty',
                                name: 'Empty_Job',
                                status: 'failed',
                                model_id: 'boltz2',
                                mode: 'complex',
                                params: {},
                                created_at: '2026-12-02T00:00:00Z',
                                design_count: 0,
                                output_dir: '/tmp/je',
                            },
                        ],
                    },
                });
            }
            return Promise.resolve({ status: 200, headers: {}, data: {} });
        });
        httpMock.post.mockImplementation((url: string) => {
            if (url === '/api/analytics/cohort-compare') {
                return Promise.resolve({ status: 200, data: completed });
            }
            if (url.includes('/api/analytics/batch')) {
                return Promise.resolve({
                    status: 200,
                    data: {
                        job_ids: ['job-1', 'job-2'],
                        metrics_summary: {
                            plddt_overall: { 'job-1': 91.2, 'job-2': 89.4 },
                            pae_overall: { 'job-1': 4.1, 'job-2': 5.3 },
                            ptm: { 'job-1': 0.86, 'job-2': 0.84 },
                        },
                        scientific_cohorts: [],
                    },
                });
            }
            return Promise.resolve({ status: 200, data: {} });
        });

        const queryClient = new QueryClient({
            defaultOptions: { queries: { retry: false } },
        });

        // With 1 job selected: Structural Cohort Compare tab must NOT appear
        await act(async () => {
            root.render(
                <QueryClientProvider client={queryClient}>
                    <BatchComparePane jobIds={['job-1']} />
                </QueryClientProvider>,
            );
        });
        await act(async () => {
            await vi.waitFor(() => {
                expect(container.textContent).toContain('Summary Statistics');
                expect(container.textContent).toContain('22_Ba');
            });
        });
        expect(container.querySelector('[role="tablist"]')).toBeNull();

        // With 1 structure-bearing job + 1 zero-design job: Structural Cohort Compare tab stays hidden
        await act(async () => {
            root.render(
                <QueryClientProvider client={queryClient}>
                    <BatchComparePane jobIds={['job-1', 'job-empty']} />
                </QueryClientProvider>,
            );
        });
        await act(async () => {
            await vi.waitFor(() => {
                expect(container.textContent).toContain('Summary Statistics');
            });
        });
        expect(container.querySelector('[role="tablist"]')).toBeNull();

        // With 2 structure-bearing jobs selected: both tabs appear, metrics stays default and intact
        await act(async () => {
            root.render(
                <QueryClientProvider client={queryClient}>
                    <BatchComparePane jobIds={['job-1', 'job-2']} />
                </QueryClientProvider>,
            );
        });
        await act(async () => {
            await vi.waitFor(() => {
                expect(container.querySelector('[role="tablist"]')).not.toBeNull();
                expect(container.textContent).toContain('Summary Statistics');
            });
        });

        // Click Structural Cohort Compare tab -> mounts CohortStructuralComparePane
        const structuralTab = Array.from(container.querySelectorAll('button[role="tab"]'))
            .find((b) => b.textContent?.includes('Structural Cohort Compare')) as HTMLButtonElement;
        expect(structuralTab).toBeDefined();
        await act(async () => {
            structuralTab.click();
        });
        await act(async () => {
            await vi.waitFor(() => {
                expect(container.querySelector('[data-cohort-compare-pane="true"]')).not.toBeNull();
                expect(container.querySelector('[data-cohort-contact-heatmap="true"]')).not.toBeNull();
            });
        });

        // Switch back to Metrics & Binder Compare -> existing summary table remains intact
        const metricsTab = Array.from(container.querySelectorAll('button[role="tab"]'))
            .find((b) => b.textContent?.includes('Metrics & Binder Compare')) as HTMLButtonElement;
        expect(metricsTab).toBeDefined();
        await act(async () => {
            metricsTab.click();
        });
        await act(async () => {
            await vi.waitFor(() => {
                expect(container.textContent).toContain('Summary Statistics');
            });
        });
    });
});
