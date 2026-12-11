import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, type QueuedJob } from '../../lib/api';
import type { MsaPrefetchOperation } from '../../lib/msaPrefetchApi';
import { JobQueuePanel } from '../JobQueuePanel';

const originalAdapter = api.defaults.adapter;
let root: Root | null = null;
let host: HTMLDivElement | null = null;
let client: QueryClient | null = null;

const flush = async (ms = 20) => {
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, ms));
    });
};

const makeQueuedJob = (overrides: Partial<QueuedJob> = {}): QueuedJob => ({
    id: 'job-q-1',
    name: 'Queued Fold',
    model_id: 'boltz2',
    mode: 'predict',
    queue_status: 'queued',
    paused: false,
    priority: 0,
    vram_estimate_mb: 16000,
    live_vram_mb: null,
    assigned_gpu: null,
    pinned_gpu: null,
    display_gpu_ids: null,
    execution_target_id: null,
    remote_state: null,
    sequence_length: null,
    batch_id: null,
    batch_name: null,
    retry_count: 0,
    max_retries: 0,
    created_at: '2026-12-11T00:00:00Z',
    started_at: null,
    current_stage: null,
    stage_progress: null,
    scheduler_required_mb: null,
    scheduler_candidate_gpus: null,
    scheduler_ready: null,
    scheduler_blockers: null,
    ...overrides,
});

const mountQueuePanel = async (queueJobs: QueuedJob[]) => {
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);
    client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } });
    client.setQueryData(['execution-targets'], { data: [] });
    client.setQueryData(['cancelledJobs'], { data: [] });
    client.setQueryData(['queue'], { data: queueJobs });
    client.setQueryData(['system'], {
        data: {
            gpus: [],
            gpu_error: null,
            cpu: { name: 'CPU', cores_physical: 4, cores_logical: 8, utilization: 0, per_core_utilization: [], frequency_current_mhz: 2000, frequency_max_mhz: 3000, temperature: null, power_watts: null },
            ram: { total_gb: 32, used_gb: 8, available_gb: 24, utilization: 25, swap_total_gb: 0, swap_used_gb: 0, swap_percent: 0 },
            timestamp: '2026-12-11T00:00:00Z',
            cpu_history: [],
            ram_history: [],
        },
    });
    await act(async () => {
        root!.render(
            <MemoryRouter>
                <QueryClientProvider client={client!}>
                    <JobQueuePanel />
                </QueryClientProvider>
            </MemoryRouter>,
        );
    });
    await flush();
    return host;
};

afterEach(async () => {
    if (root) {
        await act(async () => { root?.unmount(); });
        root = null;
    }
    host?.remove();
    host = null;
    client?.clear();
    client = null;
    api.defaults.adapter = originalAdapter;
    vi.restoreAllMocks();
});

describe('JobQueuePanel MSA prefetch strip', () => {
    it('hides the MSA prefetch strip when no queued jobs and no active prefetch operations exist', async () => {
        api.defaults.adapter = async (config) => {
            if (config.url === '/api/msa/prefetch') {
                return { data: { operations: [] }, status: 200, statusText: 'OK', headers: {}, config };
            }
            return { data: [], status: 200, statusText: 'OK', headers: {}, config };
        };
        const container = await mountQueuePanel([makeQueuedJob({ queue_status: 'running', started_at: '2026-12-11T00:01:00Z' })]);
        expect(container.querySelector('[data-testid="queue-msa-prefetch-strip"]')).toBeNull();
    });

    it('shows active running prefetch progress even when no queued jobs exist', async () => {
        api.defaults.adapter = async (config) => {
            if (config.url === '/api/msa/prefetch') {
                return {
                    data: {
                        operations: [{
                            operation_id: 'op-standalone-1',
                            status: 'running',
                            provider: 'colabfold_api',
                            endpoint: 'http://10.0.0.5:8080',
                            batch_size: 128,
                            total_unique: 100,
                            cached: 45,
                            missing: 80,
                            completed: 25,
                            failed: 0,
                            eta_seconds: 65,
                        }],
                    },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            return { data: [], status: 200, statusText: 'OK', headers: {}, config };
        };
        const container = await mountQueuePanel([]);
        const strip = container.querySelector('[data-testid="queue-msa-prefetch-strip"]');
        expect(strip).not.toBeNull();
        expect(strip!.textContent).toContain('Prefetching MSAs: 25/80 (45/100), ETA 1m 5s');
    });

    it('shows Prefetch queued MSAs button for queued jobs, starts with queued_all: true, and cancels cleanly', async () => {
        const startPayloads: unknown[] = [];
        let activeOps: MsaPrefetchOperation[] = [];
        api.defaults.adapter = async (config) => {
            if (config.url === '/api/msa/prefetch') {
                return { data: { operations: activeOps }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.method === 'post' && config.url === '/api/msa/prefetch/start') {
                const body = JSON.parse(String(config.data));
                startPayloads.push(body);
                const op: MsaPrefetchOperation = {
                    operation_id: 'op-q-1',
                    status: 'running',
                    provider: 'colabfold_api',
                    endpoint: 'https://api.colabfold.com',
                    batch_size: 16,
                    total_unique: 50,
                    cached: 10,
                    missing: 40,
                    completed: 4,
                    failed: 0,
                    eta_seconds: 125,
                };
                activeOps = [op];
                return { data: op, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.method === 'post' && config.url === '/api/msa/prefetch/op-q-1/cancel') {
                const cancelledOp: MsaPrefetchOperation = {
                    operation_id: 'op-q-1',
                    status: 'cancelled',
                    provider: 'colabfold_api',
                    endpoint: 'https://api.colabfold.com',
                    batch_size: 16,
                    total_unique: 50,
                    cached: 14,
                    missing: 40,
                    completed: 4,
                    failed: 0,
                };
                activeOps = [cancelledOp];
                return {
                    data: { cancelled: true, operation: cancelledOp },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            return { data: [], status: 200, statusText: 'OK', headers: {}, config };
        };

        const container = await mountQueuePanel([makeQueuedJob()]);
        const strip = container.querySelector('[data-testid="queue-msa-prefetch-strip"]');
        expect(strip).not.toBeNull();

        const prefetchBtn = Array.from(strip!.querySelectorAll('button')).find((b) => b.textContent?.includes('Prefetch queued MSAs'));
        expect(prefetchBtn).toBeTruthy();
        await act(async () => { prefetchBtn!.click(); });
        await flush();

        expect(startPayloads).toEqual([{ queued_all: true }]);
        expect(container.textContent).toContain('Prefetching MSAs: 4/40 (10/50), ETA 2m 5s');

        const cancelBtn = Array.from(strip!.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Cancel');
        expect(cancelBtn).toBeTruthy();
        await act(async () => { cancelBtn!.click(); });
        await flush();
        expect(container.textContent).toContain('Prefetch queued MSAs');
    });
});
