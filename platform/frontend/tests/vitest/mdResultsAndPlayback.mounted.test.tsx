import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const apiMocks = vi.hoisted(() => ({
    fetchMDRun: vi.fn(),
    fetchMDSummary: vi.fn(),
    fetchMDArtifacts: vi.fn(),
    fetchMDAnalysis: vi.fn(),
    fetchMDTrajectoryFrameMap: vi.fn(),
}));

const viewerState = vi.hoisted(() => ({
    loadSceneCalls: 0,
    selectFrameCalls: [] as number[],
    lastLoadKey: '',
}));

vi.mock('react-plotly.js', () => ({
    default: () => <div data-testid="plotly-mock" />,
}));

vi.mock('../../src/lib/api', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../src/lib/api')>();
    return {
        ...actual,
        fetchMDRun: apiMocks.fetchMDRun,
        fetchMDSummary: apiMocks.fetchMDSummary,
        fetchMDArtifacts: apiMocks.fetchMDArtifacts,
        fetchMDAnalysis: apiMocks.fetchMDAnalysis,
        fetchMDTrajectoryFrameMap: apiMocks.fetchMDTrajectoryFrameMap,
    };
});

vi.mock('../../src/structureViewer/adapters/MolstarDirectAdapter', () => ({
    MolstarDirectAdapterCancelledError: class MolstarDirectAdapterCancelledError extends Error {},
    MolstarDirectAdapter: class MolstarDirectAdapter {
        async mount() { return undefined; }
        async setBackground() { return undefined; }
        dispose() { return undefined; }
        resetCamera() { return { status: 'ok', value: undefined }; }
    },
}));

vi.mock('../../src/structureViewer/runtime/StructureSceneController', () => ({
    StructureSceneController: class StructureSceneController {
        currentScene: unknown = null;
        async loadScene(scene: unknown) {
            this.currentScene = scene;
            viewerState.loadSceneCalls += 1;
            return { status: 'ok', value: undefined };
        }
        async reconcileScene() { return { status: 'ok', value: undefined }; }
        async selectMDSourceFrame(frame: number) {
            viewerState.selectFrameCalls.push(frame);
            return { status: 'ok', value: undefined };
        }
        subscribe() { return () => undefined; }
        subscribeMeasurementResults() { return () => undefined; }
        getMeasurementResults() { return []; }
        diagnostics() { return { completedSceneGeneration: 0 }; }
        getEntityType() { return undefined; }
        async dispose() { return undefined; }
    },
}));

import MDNativeAnalysis from '../../src/components/MDNativeAnalysis';
import MDResultsPane from '../../src/components/MDResultsPane';
import StructureViewerHost from '../../src/structureViewer/StructureViewerHost';

let root: Root;
let container: HTMLDivElement;

function wrap(node: React.ReactNode) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return (
        <MemoryRouter>
            <QueryClientProvider client={qc}>{node}</QueryClientProvider>
        </MemoryRouter>
    );
}

beforeEach(() => {
    vi.clearAllMocks();
    viewerState.loadSceneCalls = 0;
    viewerState.selectFrameCalls = [];
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
});

afterEach(async () => {
    vi.unstubAllGlobals();
    await act(async () => root.unmount());
    document.body.replaceChildren();
});

describe('MD results, convergence diagnostics, and Mol* in-place frame scrubbing', () => {
    it('MDNativeAnalysis hides empty WHAM section and uses clear heading', async () => {
        await act(async () => {
            root.render(
                <MDNativeAnalysis
                    analysis={{
                        schema: 'bms.md.analysis-report-set.v1',
                        status: 'completed',
                        job_id: 'j1',
                        reports: [{ replica: 0, status: 'completed', selection: 'protein', reason: 'ok', points: [] } as never],
                        wham: null,
                        retry: { active: false },
                    } as never}
                />,
            );
        });
        expect(container.textContent).toContain('Trajectory & specialized analysis');
        expect(container.textContent).not.toContain('Optional analysis');
        expect(container.textContent).not.toContain('Native 1D WHAM');
    });

    it('MDResultsPane renders promoted Convergence Diagnostics with tau_int, caveat, and scrubber range (not 10k buttons)', async () => {
        apiMocks.fetchMDRun.mockResolvedValue({
            data: {
                job_id: 'job-md-1',
                name: 'Lysozyme',
                phase: 'completed',
                job_status: 'completed',
                queue_status: 'completed',
                state_version: 2,
                engine: 'gromacs',
                chemistry: { profile_id: 'amber_ff19sb_opc_protein_v1' },
                simulated_time_ps: 100,
                requested_time_ps: 100,
                allowed_actions: [],
                controls_blocked: true,
                checkpoints: [],
                replicas: [{ id: 'r0', replica_index: 0, attempt: 0, state: 'completed', active: false, segments: [] }],
            },
        });
        apiMocks.fetchMDSummary.mockResolvedValue({
            data: {
                schema: 'bms.md.summary.v1',
                status: 'completed',
                job_id: 'job-md-1',
                replica_count: 1,
                trajectory_playback: {
                    supported: true,
                    replicas: [{
                        replica: 0,
                        trajectory_artifact_id: 'art-traj',
                        topology_artifact_id: 'art-top',
                        frame_map_artifact_id: 'art-fmap',
                        trajectory_format: 'xtc',
                        topology_format: 'pdb',
                        trajectory_sha256: 'a'.repeat(64),
                        topology_sha256: 'b'.repeat(64),
                        frame_count: 5000,
                        first_source_frame: 0,
                        last_source_frame: 4999,
                        first_time_ps: 0,
                        last_time_ps: 10000,
                    }],
                },
                replicas: [{
                    replica: 0,
                    status: 'completed',
                    engine: { name: 'gromacs', version: '2026.2', platform: 'CUDA' },
                    performance: { ns_per_day: 250 },
                }],
            },
        });
        apiMocks.fetchMDArtifacts.mockResolvedValue({
            data: {
                job_id: 'job-md-1',
                artifacts: [
                    { id: 'art-top', replica: 0, name: 'final.pdb', semantic_role: 'analysis_topology', format: 'pdb', bytes: 100, sha256: 'b'.repeat(64), atom_order_identity: 'ao-1', content_url: '/api/jobs/job-md-1/md/artifacts/art-top' },
                    { id: 'art-traj', replica: 0, name: 'prod.xtc', semantic_role: 'analysis_trajectory', format: 'xtc', bytes: 200, sha256: 'a'.repeat(64), atom_order_identity: 'ao-1', content_url: '/api/jobs/job-md-1/md/artifacts/art-traj' },
                    { id: 'art-fmap', replica: 0, name: 'trajectory-frame-map.json', semantic_role: 'trajectory_frame_map', format: 'json', bytes: 300, sha256: 'c'.repeat(64), content_url: '/api/jobs/job-md-1/md/artifacts/art-fmap' },
                ],
            },
        });
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
            ok: true,
            status: 200,
            json: async () => ({
                replica: 0,
                frames: Array.from({ length: 5000 }, (_, i) => ({
                    display_frame: i,
                    source_frame: i,
                    time_ps: i * 2,
                    step: i * 1000,
                })),
            }),
        }));
        apiMocks.fetchMDAnalysis.mockResolvedValue({
            data: {
                schema: 'bms.md.analysis-report-set.v1',
                status: 'completed',
                job_id: 'job-md-1',
                retry: { active: false },
                evidence: { status: 'insufficient_evidence', reason: 'Single replica only.' },
                ensemble: { completed_replicas: 1, mean_of_replica_mean_rmsd_angstrom: 0.6, sample_stdev_of_replica_mean_rmsd_angstrom: null },
                replica_states: [{ replica: 0, status: 'completed' }],
                reports: [{
                    replica: 0,
                    status: 'completed',
                    method: 'md_backbone_rmsd_v1',
                    inputs: { trajectory_sha256: 'a'.repeat(64) },
                    points: [
                        { replica: 0, source_frame: 0, time_ps: 0, rmsd_angstrom: 0, radius_of_gyration_angstrom: 14.1 },
                        { replica: 0, source_frame: 1, time_ps: 10, rmsd_angstrom: 1.2, radius_of_gyration_angstrom: 14.3 },
                    ],
                    summary: { count: 2, min: 0, mean: 0.6, max: 1.2, final: 1.2 },
                }],
                convergence_diagnostics: {
                    status: 'available',
                    stats_backend: 'stats_toolkit',
                    stats_tool_id: 'timeseries.convergence_diagnostics',
                    replicas: [{
                        replica: 0,
                        n_frames: 12,
                        tau_int_frames: 2.5,
                        statistical_inefficiency: 6.0,
                        effective_sample_size: 3.2,
                        block_sem: 0.05,
                        naive_sem: 0.02,
                        geweke_z: 0.2,
                        geweke_p_value: 0.84,
                        changepoint_time_ps: 0.0,
                        equilibrated_after_index: 0,
                        drift_slope_angstrom_per_ps: 0.0,
                        drift_p_value: 0.9,
                        converged: false,
                        convergence_caveat: 'insufficient_effective_sample_size',
                    }],
                },
            },
        });
        apiMocks.fetchMDTrajectoryFrameMap.mockResolvedValue({
            data: {
                replica: 0,
                frames: Array.from({ length: 100 }, (_, i) => ({
                    display_frame: i,
                    source_frame: i,
                    time_ps: i * 10,
                    step: i * 5000,
                })),
            },
        });

        await act(async () => {
            root.render(wrap(<MDResultsPane jobId="job-md-1" />));
        });
        await vi.waitFor(() => {
            const text = container.textContent ?? '';
            expect(text).toContain('Lifecycle controls are temporarily paused');
            expect(text).toContain('Convergence diagnostics (Stats Toolkit)');
            expect(text).toContain('τ_int (frames)');
            expect(text).toContain('2.50');
            expect(text).toContain('none detected');
            expect(text).toContain('insufficient effective sample size');
        });

        // Activate trajectory playback and verify a single range scrubber is used (never 100+ buttons)
        const loadBtn = Array.from(container.querySelectorAll('button')).find((b) =>
            /load trajectory/i.test(b.textContent ?? ''),
        );
        expect(loadBtn).toBeTruthy();
        await act(async () => {
            loadBtn!.click();
        });
        await vi.waitFor(() => {
            const range = container.querySelector('input[type="range"]') as HTMLInputElement | null;
            expect(range).toBeTruthy();
            const nonFigureToolButtons = Array.from(container.querySelectorAll('button')).filter(
                (btn) => !btn.closest('[data-plotly-figure-tools="true"]'),
            );
            expect(nonFigureToolButtons.length).toBeLessThan(25);
            expect(container.querySelectorAll('button').length).toBeLessThan(50);
        });
    });

    it('MolstarViewerImpl updates selectedFrame in-place via selectMDSourceFrame without reloading the scene', async () => {
        const makeMd = (frame: number) => ({
            activeReplica: 0,
            replicas: [{
                replica: 0,
                topologyArtifactId: 'top-1',
                trajectoryArtifactId: 'traj-1',
                atomOrderIdentity: 'atom-order-1',
                topologySha256: 'a'.repeat(64),
                trajectorySha256: 'b'.repeat(64),
                trajectoryFormat: 'xtc' as const,
            }],
            playbackCapability: { supported: true },
            playback: {
                state: 'paused' as const,
                framesPerSecond: 10,
                selectedFrame: { replica: 0, displayFrame: frame, sourceFrame: frame, timePs: frame * 10, step: frame * 5000 },
            },
        });
        await act(async () => {
            root.render(<StructureViewerHost molecularDynamics={makeMd(0)} label="MD Trajectory" />);
        });
        await vi.waitFor(() => {
            expect(viewerState.loadSceneCalls).toBe(1);
        });

        await act(async () => {
            root.render(<StructureViewerHost molecularDynamics={makeMd(5)} label="MD Trajectory" />);
        });
        await vi.waitFor(() => {
            expect(
                viewerState.selectFrameCalls.some(
                    (f) => (f as unknown as { sourceFrame: number }).sourceFrame === 5,
                ),
            ).toBe(true);
        });
        // Must NOT trigger a second heavy loadScene; must seek in-place!
        expect(viewerState.loadSceneCalls).toBe(1);
    });
});
