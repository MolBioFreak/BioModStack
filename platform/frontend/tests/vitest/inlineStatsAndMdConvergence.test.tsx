import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', { configurable: true, value: true });

const apiMocks = vi.hoisted(() => ({
    fetchMDRun: vi.fn(),
    fetchMDSummary: vi.fn(),
    fetchMDArtifacts: vi.fn(),
    fetchMDAnalysis: vi.fn(),
}));

vi.mock('react-plotly.js', () => import('./analyticsPlotHarness'));

vi.mock('../../src/lib/api', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../src/lib/api')>();
    return {
        ...actual,
        fetchMDRun: apiMocks.fetchMDRun,
        fetchMDSummary: apiMocks.fetchMDSummary,
        fetchMDArtifacts: apiMocks.fetchMDArtifacts,
        fetchMDAnalysis: apiMocks.fetchMDAnalysis,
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
        async loadScene(scene: unknown) { this.currentScene = scene; return { status: 'ok', value: undefined }; }
        async reconcileScene() { return { status: 'ok', value: undefined }; }
        async selectMDSourceFrame() { return { status: 'ok', value: undefined }; }
        subscribe() { return () => undefined; }
        subscribeMeasurementResults() { return () => undefined; }
        getMeasurementResults() { return []; }
        diagnostics() { return { completedSceneGeneration: 0 }; }
        getEntityType() { return undefined; }
        async dispose() { return undefined; }
    },
}));

import { plots } from './analyticsPlotHarness';
import { InlineStatsToolkitEmbed } from '../../src/components/InlineStatsToolkitEmbed';
import { StatsPanelControls } from '../../src/components/StatsPanelControls';
import MDResultsPane from '../../src/components/MDResultsPane';
import { ThemeContext, THEMES } from '../../src/components/themeContext';
import {
    BMS_STATS_THEME_MESSAGE_TYPE,
    BMS_STATS_THEME_READY_MESSAGE_TYPE,
    BMS_STATS_THEME_TOKEN_NAMES,
} from '../../src/runtime/statsToolkitThemeBridge';

let root: Root;
let container: HTMLDivElement;
let queryClient: QueryClient;

const flush = async () => {
    for (let i = 0; i < 8; i += 1) {
        await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 0));
        });
    }
};

function seedThemeTokens() {
    for (const token of BMS_STATS_THEME_TOKEN_NAMES) {
        document.documentElement.style.setProperty(token, `val-${token.slice(2)}`);
    }
}

function mockMdLifecycleBase(jobId: string) {
    apiMocks.fetchMDRun.mockResolvedValue({
        data: {
            job_id: jobId,
            name: 'Convergence MD',
            phase: 'completed',
            job_status: 'completed',
            queue_status: 'completed',
            state_version: 2,
            engine: 'gromacs',
            chemistry: { profile_id: 'amber_ff19sb_opc_protein_v1' },
            simulated_time_ps: 640,
            requested_time_ps: 640,
            allowed_actions: [],
            controls_blocked: false,
            checkpoints: [],
            replicas: [
                { id: 'r0', replica_index: 0, attempt: 0, state: 'completed', active: false, segments: [] },
            ],
        },
    });
    apiMocks.fetchMDSummary.mockResolvedValue({
        data: {
            schema: 'bms.md.summary.v1',
            status: 'completed',
            job_id: jobId,
            replica_count: 1,
            trajectory_playback: { supported: false, reason: 'not requested', replicas: [] },
            replicas: [
                {
                    replica: 0,
                    status: 'completed',
                    engine: { name: 'gromacs', version: '2026.2', platform: 'CUDA' },
                    performance: { ns_per_day: 210 },
                },
            ],
        },
    });
    apiMocks.fetchMDArtifacts.mockResolvedValue({
        data: { job_id: jobId, artifacts: [] },
    });
}

beforeEach(() => {
    vi.clearAllMocks();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    delete window.__BMS_API_BASE_URL__;
    document.documentElement.style.cssText = '';
});

afterEach(async () => {
    vi.unstubAllGlobals();
    await act(async () => root.unmount());
    queryClient.clear();
    delete window.__BMS_API_BASE_URL__;
    document.documentElement.style.cssText = '';
    document.body.replaceChildren();
});

describe('InlineStatsToolkitEmbed', () => {
    it('lazily mounts only after click, resolves exact run_id embed URL, and completes theme postMessage handshake', async () => {
        seedThemeTokens();
        window.__BMS_API_BASE_URL__ = 'https://bigboy.tailnet.ts.net';
        const fetchMock = vi.fn().mockResolvedValue({
            ok: true,
            status: 200,
            json: async () => ({
                available: true,
                entry_url: '/stats/embed/',
                detail: 'ok',
            }),
        });
        vi.stubGlobal('fetch', fetchMock);

        const nordTheme = THEMES.find((item) => item.id === 'nord')!;
        await act(async () => {
            root.render(
                <QueryClientProvider client={queryClient}>
                    <ThemeContext.Provider value={{ theme: 'nord', setTheme: () => {}, themeConfig: nordTheme }}>
                        <InlineStatsToolkitEmbed
                            runId="sr-inline-42"
                            title="Inline convergence preview"
                            height={460}
                        />
                    </ThemeContext.Provider>
                </QueryClientProvider>,
            );
        });
        await flush();

        // Passive view: zero network calls and zero iframes
        const toggle = container.querySelector('button[data-inline-stats-toggle="true"]') as HTMLButtonElement;
        expect(toggle).toBeTruthy();
        expect(toggle.textContent).toBe('Preview in Stats');
        expect(toggle.getAttribute('aria-expanded')).toBe('false');
        expect(container.querySelector('iframe')).toBeNull();
        expect(fetchMock).not.toHaveBeenCalled();

        // Expand on click
        await act(async () => {
            toggle.click();
        });
        await vi.waitFor(() => {
            expect(container.querySelector('iframe')).toBeTruthy();
        });

        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(fetchMock).toHaveBeenCalledWith('/api/system/stats-toolkit', { cache: 'no-store' });
        expect(toggle.textContent).toBe('Hide Stats preview');
        expect(toggle.getAttribute('aria-expanded')).toBe('true');

        const iframe = container.querySelector('iframe') as HTMLIFrameElement;
        expect(iframe.getAttribute('src')).toBe('https://bigboy.tailnet.ts.net/stats/embed/?run_id=sr-inline-42');
        expect(iframe.getAttribute('title')).toBe('Inline convergence preview');
        expect(iframe.style.height).toBe('460px');

        // Theme postMessage handshake on ready signal from exact origin
        const postMessage = vi.fn();
        const fakeFrameWindow = { postMessage } as unknown as Window;
        Object.defineProperty(iframe, 'contentWindow', { value: fakeFrameWindow, configurable: true });

        // Wrong origin must be ignored
        await act(async () => {
            window.dispatchEvent(
                new MessageEvent('message', {
                    source: fakeFrameWindow,
                    origin: 'https://untrusted.example',
                    data: { type: BMS_STATS_THEME_READY_MESSAGE_TYPE },
                }),
            );
            await new Promise((resolve) => setTimeout(resolve, 30));
        });
        expect(postMessage).not.toHaveBeenCalled();

        // Exact origin ready message triggers exact bms-theme-v1 token payload
        await act(async () => {
            window.dispatchEvent(
                new MessageEvent('message', {
                    source: fakeFrameWindow,
                    origin: 'https://bigboy.tailnet.ts.net',
                    data: { type: BMS_STATS_THEME_READY_MESSAGE_TYPE },
                }),
            );
            await new Promise((resolve) => setTimeout(resolve, 30));
        });
        expect(postMessage).toHaveBeenCalledTimes(1);
        const [payload, targetOrigin] = postMessage.mock.calls[0];
        expect(targetOrigin).toBe('https://bigboy.tailnet.ts.net');
        expect(payload.type).toBe(BMS_STATS_THEME_MESSAGE_TYPE);
        expect(payload.theme).toBe('nord');
        expect(Object.keys(payload.tokens)).toEqual([...BMS_STATS_THEME_TOKEN_NAMES]);
        expect(payload.tokens['--accent-primary']).toBe('val-accent-primary');

        // Collapse unmounts the iframe cleanly
        await act(async () => {
            toggle.click();
        });
        expect(toggle.getAttribute('aria-expanded')).toBe('false');
        expect(toggle.textContent).toBe('Preview in Stats');
        expect(container.querySelector('iframe')).toBeNull();
    });

    it('renders a graceful inline unavailable notice when Stats Toolkit is unreachable', async () => {
        const fetchMock = vi.fn().mockResolvedValue({
            ok: true,
            status: 200,
            json: async () => ({
                available: false,
                entry_url: '/stats/embed/',
                detail: 'Stats Toolkit service unreachable',
            }),
        });
        vi.stubGlobal('fetch', fetchMock);

        await act(async () => {
            root.render(
                <QueryClientProvider client={queryClient}>
                    <InlineStatsToolkitEmbed runId="sr-offline-1" />
                </QueryClientProvider>,
            );
        });
        expect(fetchMock).not.toHaveBeenCalled();

        const toggle = container.querySelector('button[data-inline-stats-toggle="true"]') as HTMLButtonElement;
        await act(async () => {
            toggle.click();
        });
        await vi.waitFor(() => {
            const notice = container.querySelector('[data-inline-stats-unavailable="true"]');
            expect(notice).toBeTruthy();
            expect(notice?.textContent).toContain('BioModStack Stats Toolkit unavailable');
            expect(notice?.textContent).toContain('Stats Toolkit service unreachable');
        });
        expect(container.querySelector('iframe')).toBeNull();

        const retryBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Retry connection');
        expect(retryBtn).toBeTruthy();
        await act(async () => {
            retryBtn!.click();
        });
        await vi.waitFor(() => {
            expect(fetchMock).toHaveBeenCalledTimes(2);
        });
    });

    it('wires Preview in Stats next to Open in Stats in StatsPanelControls summary and correlation modes without passive fetches', async () => {
        const fetchMock = vi.fn();
        vi.stubGlobal('fetch', fetchMock);

        await act(async () => {
            root.render(
                <QueryClientProvider client={queryClient}>
                    <StatsPanelControls kind="summary" statsRunId="sr-sum-5" />
                    <StatsPanelControls kind="correlation" statsRunId="sr-corr-9" />
                </QueryClientProvider>,
            );
        });
        await flush();

        expect(container.querySelectorAll('a[data-open-in-stats="true"]')).toHaveLength(2);
        expect(container.querySelectorAll('button[data-inline-stats-toggle="true"]')).toHaveLength(2);
        expect(container.querySelector('iframe')).toBeNull();
        expect(fetchMock).not.toHaveBeenCalled();
    });
});

describe('MDResultsPane inline convergence charts', () => {
    it('renders Flyvbjerg-Petersen Block-SEM and ACF plots with 95% CI lines when curves exist', async () => {
        const fetchMock = vi.fn();
        vi.stubGlobal('fetch', fetchMock);
        mockMdLifecycleBase('job-md-curves');
        apiMocks.fetchMDAnalysis.mockResolvedValue({
            data: {
                schema: 'bms.md.analysis-report-set.v1',
                status: 'completed',
                job_id: 'job-md-curves',
                bounded: true,
                retry: { eligible: false, active: false, reason: 'done' },
                evidence: { status: 'insufficient_evidence', reason: 'Single replica only.', frames_are_independent_replicates: false },
                ensemble: {
                    statistical_unit: 'replica',
                    frame_pooling: false,
                    completed_replicas: 1,
                    mean_of_replica_mean_rmsd_angstrom: 1.2,
                    sample_stdev_of_replica_mean_rmsd_angstrom: null,
                    mean_of_replica_final_rmsd_angstrom: 1.25,
                    sample_stdev_of_replica_final_rmsd_angstrom: null,
                },
                replica_states: [{ replica: 0, status: 'completed' }],
                reports: [{
                    schema: 'bms.md.analysis.v1',
                    replica: 0,
                    status: 'completed',
                    method: 'md_backbone_rmsd_v1',
                    inputs: { manifest_sha256: 'a'.repeat(64), trajectory_sha256: 'b'.repeat(64) },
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
                    stats_run: { run_id: 'sr-md-conv-1', workspace_id: 'ws-1', tool_id: 'timeseries.convergence_diagnostics' },
                    replicas: [{
                        replica: 0,
                        n_frames: 64,
                        tau_int_frames: 1.75,
                        statistical_inefficiency: 4.5,
                        effective_sample_size: 14.2,
                        block_sem: 0.031,
                        naive_sem: 0.015,
                        geweke_z: 0.3,
                        geweke_p_value: 0.76,
                        changepoint_time_ps: 0,
                        equilibrated_after_index: 0,
                        drift_slope_angstrom_per_ps: 0.0001,
                        drift_p_value: 0.85,
                        converged: true,
                        block_curve: [
                            { block_size: 1, n_blocks: 64, block_sem: 0.015, sem_error: 0.0013 },
                            { block_size: 2, n_blocks: 32, block_sem: 0.022, sem_error: 0.0028 },
                            { block_size: 4, n_blocks: 16, block_sem: 0.029, sem_error: 0.0053 },
                            { block_size: 8, n_blocks: 8, block_sem: 0.031, sem_error: 0.0083 },
                        ],
                        acf_lags: [1.0, 0.58, 0.27, 0.09, -0.04],
                    }],
                },
            },
        });

        await act(async () => {
            root.render(
                <MemoryRouter>
                    <QueryClientProvider client={queryClient}>
                        <MDResultsPane jobId="job-md-curves" />
                    </QueryClientProvider>
                </MemoryRouter>,
            );
        });
        await vi.waitFor(() => {
            expect(container.querySelector('[data-bms-md-block-sem-chart="true"]')).toBeTruthy();
            expect(container.querySelector('[data-bms-md-acf-chart="true"]')).toBeTruthy();
        });

        // Inline Stats preview toggle sits beside Open in Stats without passive fetches
        const convSection = container.querySelector('[data-bms-md-convergence="true"]')!;
        expect(convSection.querySelector('a[data-open-in-stats="true"]')?.getAttribute('href')).toBe('/stats?run_id=sr-md-conv-1');
        expect(convSection.querySelector('button[data-inline-stats-toggle="true"]')?.textContent).toBe('Preview in Stats');
        expect(convSection.querySelector('iframe')).toBeNull();
        expect(fetchMock).not.toHaveBeenCalled();

        // Verify Flyvbjerg-Petersen Block-SEM curve + dashed Naive SEM reference trace
        const blockCard = container.querySelector('[data-bms-md-block-sem-chart="true"]')!;
        const blockPlots = plots(blockCard);
        expect(blockPlots).toHaveLength(1);
        expect(blockPlots[0].data).toHaveLength(2);
        expect(blockPlots[0].data[0]).toMatchObject({
            type: 'scatter',
            mode: 'lines+markers',
            x: [1, 2, 4, 8],
            y: [0.015, 0.022, 0.029, 0.031],
        });
        expect(blockPlots[0].data[0].error_y.array).toEqual([0.0013, 0.0028, 0.0053, 0.0083]);
        expect(blockPlots[0].data[1]).toMatchObject({
            type: 'scatter',
            mode: 'lines',
            x: [1, 8],
            y: [0.015, 0.015],
            line: { dash: 'dash' },
        });
        expect(blockPlots[0].layout.xaxis.type).toBe('log');

        // Verify ACF lag bars + +-1.96/sqrt(N) 95% confidence reference lines
        const acfCard = container.querySelector('[data-bms-md-acf-chart="true"]')!;
        const acfPlots = plots(acfCard);
        expect(acfPlots).toHaveLength(1);
        expect(acfPlots[0].data).toHaveLength(1);
        expect(acfPlots[0].data[0]).toMatchObject({
            type: 'bar',
            x: [0, 1, 2, 3, 4],
            y: [1.0, 0.58, 0.27, 0.09, -0.04],
        });
        const expectedBound = 1.96 / Math.sqrt(64);
        expect(acfPlots[0].layout.shapes).toHaveLength(2);
        expect(acfPlots[0].layout.shapes[0].y0).toBeCloseTo(expectedBound, 6);
        expect(acfPlots[0].layout.shapes[1].y0).toBeCloseTo(-expectedBound, 6);
    });

    it('falls back cleanly to the convergence table when legacy results omit curve arrays', async () => {
        mockMdLifecycleBase('job-md-legacy');
        apiMocks.fetchMDAnalysis.mockResolvedValue({
            data: {
                schema: 'bms.md.analysis-report-set.v1',
                status: 'completed',
                job_id: 'job-md-legacy',
                bounded: true,
                retry: { eligible: false, active: false, reason: 'done' },
                evidence: { status: 'insufficient_evidence', reason: 'Single replica only.', frames_are_independent_replicates: false },
                ensemble: {
                    statistical_unit: 'replica',
                    frame_pooling: false,
                    completed_replicas: 1,
                    mean_of_replica_mean_rmsd_angstrom: 0.9,
                    sample_stdev_of_replica_mean_rmsd_angstrom: null,
                    mean_of_replica_final_rmsd_angstrom: 0.95,
                    sample_stdev_of_replica_final_rmsd_angstrom: null,
                },
                replica_states: [{ replica: 0, status: 'completed' }],
                reports: [{
                    schema: 'bms.md.analysis.v1',
                    replica: 0,
                    status: 'completed',
                    method: 'md_backbone_rmsd_v1',
                    inputs: { manifest_sha256: 'a'.repeat(64), trajectory_sha256: 'b'.repeat(64) },
                    points: [
                        { replica: 0, source_frame: 0, time_ps: 0, rmsd_angstrom: 0, radius_of_gyration_angstrom: 14.1 },
                        { replica: 0, source_frame: 1, time_ps: 10, rmsd_angstrom: 0.95, radius_of_gyration_angstrom: 14.2 },
                    ],
                    summary: { count: 2, min: 0, mean: 0.475, max: 0.95, final: 0.95 },
                }],
                convergence_diagnostics: {
                    status: 'available',
                    stats_backend: 'stats_toolkit',
                    stats_tool_id: 'timeseries.convergence_diagnostics',
                    replicas: [{
                        replica: 0,
                        n_frames: 24,
                        tau_int_frames: 1.5,
                        statistical_inefficiency: 4.0,
                        effective_sample_size: 6.0,
                        block_sem: 0.042,
                        naive_sem: 0.021,
                        geweke_z: 0.12,
                        geweke_p_value: 0.90,
                        changepoint_time_ps: 0,
                        equilibrated_after_index: 0,
                        drift_slope_angstrom_per_ps: 0.0,
                        drift_p_value: 0.95,
                        converged: true,
                    }],
                },
            },
        });

        await act(async () => {
            root.render(
                <MemoryRouter>
                    <QueryClientProvider client={queryClient}>
                        <MDResultsPane jobId="job-md-legacy" />
                    </QueryClientProvider>
                </MemoryRouter>,
            );
        });
        await vi.waitFor(() => {
            const text = container.textContent ?? '';
            expect(text).toContain('Convergence diagnostics (Stats Toolkit)');
            expect(text).toContain('0.0420');
            expect(text).toContain('0.0210');
        });
        expect(container.querySelector('[data-bms-md-convergence-charts="true"]')).toBeNull();
        expect(container.querySelector('[data-bms-md-block-sem-chart="true"]')).toBeNull();
        expect(container.querySelector('[data-bms-md-acf-chart="true"]')).toBeNull();
    });
});
