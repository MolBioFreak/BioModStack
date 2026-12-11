import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { focusManager, QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { DashboardTelemetry } from '../../src/components/dashboard/DashboardTelemetry';
import { RemoteDiagnosticsPrompt } from '../../src/components/RemoteDiagnosticsPrompt';
import { StructurePredictionTemplate } from '../../src/components/StructurePredictionTemplate';
import { useLiveGpuCatalog } from '../../src/components/useLiveGpuCatalog';
import {
    mergeRemoteTelemetry,
    remoteCadenceSeconds,
    remoteMetricSeries,
    remoteTelemetryDomain,
} from '../../src/components/remoteTelemetryHistory';
import {
    api,
    EXECUTION_TARGET_STORAGE_KEY,
    type ExecutionTarget,
    type Job,
    type RemoteDiagnosticsRecord,
    type RemoteGpuTelemetry,
    type RemoteTelemetrySample,
} from '../../src/lib/api';

vi.mock('../../src/components/InfraLiveTelemetry', () => ({
    InfraLiveTelemetry: () => <div data-testid="local-telemetry">Local fixture</div>,
}));
vi.mock('../../src/components/telemetryMetricPlot', () => ({ TimeSeriesPlot: () => null }));
vi.mock('../../src/components/MolstarViewer', () => ({ default: () => null }));
vi.mock('../../src/components/EpitopeMolstarViewer', () => ({ default: () => null }));
vi.mock('../../src/components/ModelIntegrationControl', () => ({
    ModelIntegrationControl: () => null,
    useModelIntegrationConfig: () => ({ data: { workflows: { structure_prediction: { default_enabled: false } } } }),
}));

const originalAdapter = api.defaults.adapter;
const ok = (data: unknown, config: any = {}) => ({ data, status: 200, statusText: 'OK', headers: {}, config });
const unconfiguredColabUsage = {
    available: false,
    credential_configured: false,
    auth_mode: 'adc',
    current_balance: null,
    consumption_rate_hourly: null,
    assignments_count: 0,
    message: 'Colab credentials not configured',
};

const makeWorker = (id: string, name = `Worker ${id}`, state: ExecutionTarget['state'] = 'ready'): ExecutionTarget => ({
    id: `vast:${id}`,
    provider: 'vast',
    provider_instance_id: id,
    name,
    active: true,
    state,
    host: '203.0.113.10',
    port: 22,
    username: 'root',
    remote_root: '/opt/biomodstack',
    host_key_sha256: 'a'.repeat(64),
    capabilities: { gpu_count: 1, gpu_name: 'RTX 4090' },
    pricing: {},
    last_error: null,
    last_seen_at: '2026-11-30T00:00:00Z',
    activated_at: '2026-11-30T00:00:00Z',
});

const cleanups: Array<() => Promise<void> | void> = [];
const settle = (ms = 20) => new Promise((resolve) => setTimeout(resolve, ms));

function mountNode(node: React.ReactNode, client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
    const container = document.createElement('div');
    document.body.append(container);
    const root: Root = createRoot(container);
    const render = (next: React.ReactNode) =>
        act(() => {
            root.render(
                <MemoryRouter>
                    <QueryClientProvider client={client}>{next}</QueryClientProvider>
                </MemoryRouter>,
            );
        });
    render(node);
    cleanups.push(async () => {
        await act(async () => root.unmount());
        container.remove();
        client.clear();
    });
    return { container, client, render };
}

afterEach(async () => {
    while (cleanups.length > 0) {
        await cleanups.pop()!();
    }
    api.defaults.adapter = originalAdapter;
    focusManager.setFocused(undefined);
    window.sessionStorage.clear();
    window.localStorage.clear();
    window.history.replaceState({}, '', '/');
    vi.restoreAllMocks();
    vi.useRealTimers();
});

// ---------------------------------------------------------------------------
// 1. Pure remote telemetry history helpers
// ---------------------------------------------------------------------------
describe('remoteTelemetryHistory helpers', () => {
    const sample = (sequence: number, ago = 0): RemoteTelemetrySample => ({
        sequence,
        observed_at: new Date(Date.now() - ago).toISOString(),
        available: true,
        gpus: [],
    });
    const payload = (history: RemoteTelemetrySample[], reset = false) =>
        ({ source: 'active_remote', available: true, target: { id: 'vast:8' }, gpus: [], history, reset }) as RemoteGpuTelemetry;

    it('merges deltas without duplicates, bounds one hour, and clears on reset or missing target', () => {
        const merged = mergeRemoteTelemetry(payload([sample(1, 3_700_000), sample(2)]), payload([sample(2), sample(3)]));
        expect(merged.history?.map(s => s.sequence)).toEqual([2, 3]);
        expect(mergeRemoteTelemetry(merged, payload([sample(4)], true)).history?.map(s => s.sequence)).toEqual([4]);
        expect(mergeRemoteTelemetry(merged, { ...payload([]), target: null }).history).toEqual([]);
    });

    it('retains measured values and explicit missing data and breaks long gaps', () => {
        const history = [sample(1, 40_000), sample(2, 30_000), sample(3)];
        history[0].cpu = { utilization: 45 };
        history[2].cpu = { utilization: 65 };
        expect(remoteMetricSeries(history, s => s.cpu?.utilization).y).toEqual([45, null, null, 65]);
    });

    it('keeps lines continuous across 15–23s jitter but breaks on an outage', () => {
        const history = [sample(1, 61_000), sample(2, 38_000), sample(3, 15_000), sample(4)];
        history.forEach((item, index) => { item.cpu = { utilization: index }; });
        expect(remoteMetricSeries(history, s => s.cpu?.utilization, 10).y).toEqual([0, 1, 2, 3]);
        expect(remoteMetricSeries(history, s => s.cpu?.utilization).y).toEqual([0, 1, 2, 3]);
        const outage = [sample(1, 60_000), sample(2, 10_000)];
        expect(remoteMetricSeries(outage, () => 1, 10).y).toEqual([1, null, 1]);
        expect(remoteMetricSeries(outage, () => 1, 30).y).toEqual([1, 1]);
    });

    it('reports payload sample cadence and defaults to 10s when omitted or non-positive', () => {
        expect(remoteCadenceSeconds(10)).toBe(10);
        expect(remoteCadenceSeconds(30)).toBe(30);
        expect(remoteCadenceSeconds(undefined)).toBe(10);
        expect(remoteCadenceSeconds(0)).toBe(10);
    });

    it('anchors xDomain right edge to latest sample while fresh and advances to now on outage', () => {
        const base = 1_700_000_000_000;
        const mk = (seq: number, offsetMs: number): RemoteTelemetrySample => ({
            sequence: seq,
            observed_at: new Date(base + offsetMs).toISOString(),
            available: true,
            gpus: [],
        });
        const young = [mk(1, 0), mk(2, 10_000), mk(3, 60_000)];
        const fresh = remoteTelemetryDomain(young, 3, 10, base + 69_000);
        expect(fresh.collecting).toBe(true);
        expect(fresh.xDomain).toEqual([base, base + 60_000]);
        expect(fresh.historySpanMs).toBe(60_000);

        const single = remoteTelemetryDomain([mk(1, 60_000)], 3, 10, base + 65_000);
        expect(single.xDomain).toEqual([base + 50_000, base + 60_000]);

        const full = [mk(1, 0), mk(2, 240_000)];
        const fullDomain = remoteTelemetryDomain(full, 3, 10, base + 248_000);
        expect(fullDomain.collecting).toBe(false);
        expect(fullDomain.xDomain).toEqual([base + 60_000, base + 240_000]);

        const stale = remoteTelemetryDomain(young, 3, 10, base + 100_000);
        expect(stale.xDomain).toEqual([base, base + 100_000]);
    });
});

// ---------------------------------------------------------------------------
// 2. Remote diagnostics prompt behavioral contracts
// ---------------------------------------------------------------------------
describe('RemoteDiagnosticsPrompt', () => {
    const identity: RemoteDiagnosticsRecord['identity'] = {
        schema: 'bms.remote-result-pull.v1',
        attempt_id: 'attempt',
        execution_target_id: 'vast:1',
        source_revision: 'revision',
        source_tree: 'tree',
        execution_envelope_sha256: 'a'.repeat(64),
    };
    const receipt = { ...identity, state: 'failed', exit_code: 1, result_manifest_sha256: 'd'.repeat(64) };
    const failedJob: Job = {
        id: 'job/id',
        name: 'Failed job',
        model_id: 'protenix',
        mode: 'structure_prediction',
        params: {},
        created_at: '2026-01-01',
        design_count: 0,
        output_dir: null,
        status: 'failed',
        remote_attempt_id: identity.attempt_id,
        execution_target_id: identity.execution_target_id,
        execution_source_revision: identity.source_revision,
        execution_source_tree: identity.source_tree,
        execution_bundle_sha256: identity.execution_envelope_sha256,
        provenance: { remote_execution_receipt: receipt },
    };

    function recorded(state: RemoteDiagnosticsRecord['state'], changes = {}): Job {
        return {
            ...failedJob,
            provenance: {
                ...failedJob.provenance,
                remote_diagnostics: {
                    state,
                    identity,
                    result_manifest_sha256: receipt.result_manifest_sha256,
                    error: state === 'failed' ? 'Transfer interrupted' : null,
                    output_dir: state === 'returned' ? '/controller/attempt/files' : null,
                    ...changes,
                },
            },
        };
    }

    function mountPrompt(job: Job, copies = 1) {
        return mountNode(
            <>
                {Array.from({ length: copies }, (_, i) => (
                    <RemoteDiagnosticsPrompt key={i} job={job} />
                ))}
            </>,
        );
    }

    beforeEach(() => {
        vi.spyOn(api, 'get').mockRejectedValue(new Error('Offline archive fixture'));
    });

    it('never auto-POSTs on mount, refresh, duplicate mounts, or persisted returning; explicit click retries once', async () => {
        const post = vi.spyOn(api, 'post').mockResolvedValue({ data: recorded('returning') });
        const view = mountPrompt(failedJob, 2);
        view.render(<RemoteDiagnosticsPrompt job={{ ...failedJob }} />);
        const restarted = mountPrompt(recorded('returning'));
        const retryButton = restarted.container.querySelector('button');
        expect(retryButton).not.toBeNull();
        expect(retryButton?.disabled).toBe(false);
        await act(async () => { await settle(); });
        expect(post).not.toHaveBeenCalled();

        act(() => retryButton!.click());
        await act(async () => { await settle(); });
        expect(post).toHaveBeenCalledTimes(1);
    });

    it('deduplicates same-tick clicks across duplicate mounts with URL-encoded job ID and requires explicit retry after error', async () => {
        const post = vi.spyOn(api, 'post').mockRejectedValue({ response: { data: { detail: 'Remote attempt controller is busy' } } });
        const view = mountPrompt(failedJob, 2);
        act(() => view.container.querySelectorAll('button').forEach(b => { b.click(); b.click(); }));
        await act(async () => { await settle(); });
        expect(post).toHaveBeenCalledTimes(1);
        expect(post).toHaveBeenCalledWith('/api/jobs/job%2Fid/remote-diagnostics/pull');
        expect(view.container.textContent).toContain('Remote attempt controller is busy');
        await act(async () => { await settle(); });
        expect(post).toHaveBeenCalledTimes(1);

        post.mockResolvedValue({ data: recorded('returning') });
        act(() => view.container.querySelector('button')!.click());
        await act(async () => { await settle(); });
        expect(post).toHaveBeenCalledTimes(2);
    });

    it('polls job detail while returning, surfaces manifest download link, and stops polling once returned', async () => {
        vi.useFakeTimers();
        const url = `/api/jobs/job%2Fid/remote-artifacts/download?path=_remote%2Fnextflow.log&attempt_id=attempt&manifest_sha256=${receipt.result_manifest_sha256}`;
        const get = vi.spyOn(api, 'get').mockImplementation(async path => ({
            data: String(path).includes('/remote-artifacts')
                ? { generation: 1, artifacts: [{ relative_path: '_remote/nextflow.log', size_bytes: 12, sha256: 'a'.repeat(64), download_url: url }] }
                : recorded('returned'),
        }));
        const post = vi.spyOn(api, 'post');
        const view = mountPrompt(recorded('returning'));

        await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
        expect(get).toHaveBeenCalledWith('/api/jobs/job%2Fid');
        await act(async () => { await vi.advanceTimersByTimeAsync(100); });
        expect(view.container.querySelector('a')?.getAttribute('href')).toBe(url);
        expect(view.container.querySelector('button')).toBeNull();
        expect(view.container.textContent).toContain('failed');

        const callsAtReturn = get.mock.calls.length;
        await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
        expect(get).toHaveBeenCalledTimes(callsAtReturn);
        expect(post).not.toHaveBeenCalled();
    });

    it('preserves failure state across remounts, hides mismatched or nonterminal receipts, and ignores stale returned archives', () => {
        const post = vi.spyOn(api, 'post');
        for (let i = 0; i < 2; i++) {
            const view = mountPrompt(recorded('failed'));
            expect(view.container.querySelector('[role="alert"]')?.textContent).toContain('Transfer interrupted');
            expect(view.container.querySelector('button')).not.toBeNull();
        }
        expect(mountPrompt(recorded('returned')).container.querySelector('button')).toBeNull();

        const hiddenChanges: Partial<Job>[] = [
            { status: 'completed' },
            { status: 'running' },
            { execution_target_id: null },
            { remote_attempt_id: 'new' },
            { execution_source_revision: 'new' },
            { execution_source_tree: 'new' },
            { execution_bundle_sha256: 'b'.repeat(64) },
            { provenance: null },
            ...[undefined, 'bad', 'D'.repeat(64)].map(digest => ({
                provenance: { remote_execution_receipt: { ...receipt, result_manifest_sha256: digest } },
            })),
        ];
        for (const change of hiddenChanges) {
            expect(mountPrompt({ ...failedJob, ...change }).container.textContent).toBe('');
        }
        expect(mountPrompt({ ...failedJob, status: 'cancelled' }).container.textContent).toContain('cancelled');

        for (const staleChange of [
            { identity: { ...identity, attempt_id: 'old' } },
            { identity: { ...identity, source_tree: 'old' } },
            { result_manifest_sha256: 'e'.repeat(64) },
        ]) {
            const view = mountPrompt(recorded('returned', staleChange));
            expect(view.container.querySelector('button')?.textContent).toBe('Pull diagnostics');
        }
        expect(post).not.toHaveBeenCalled();
    });
});

// ---------------------------------------------------------------------------
// 3. Fleet & Dashboard telemetry scope isolation
// ---------------------------------------------------------------------------
describe('DashboardTelemetry worker and scope isolation', () => {
    it('discards late telemetry replies from a previous worker, isolates cursors, and clears selection when the chosen worker disappears', async () => {
        const workers = [makeWorker('1', 'Worker 1'), makeWorker('2', 'Worker 2')];
        const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
        client.setQueryData(['execution-targets'], ok(workers));
        const reads: Array<{ id: string; since?: string }> = [];
        const pending = new Map<string, (value: unknown) => void>();
        const payload = (id: string) => ({
            source: 'active_remote',
            available: true,
            target: workers.find(w => w.id === id),
            gpus: [],
            history: [],
            cursor: `cursor-${id}`,
        });
        api.defaults.adapter = async config => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/colab/usage') return ok(unconfiguredColabUsage, config);
            if (config.method === 'get' && config.url === '/api/execution-targets/active/telemetry') {
                const id = config.params.execution_target_id;
                reads.push({ id, since: config.params.since });
                const data = await new Promise(resolve => pending.set(id, resolve));
                return ok(data, config);
            }
            if (config.method === 'get') return ok([], config);
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };

        const view = mountNode(<DashboardTelemetry />, client);
        const selectWorker = async (id: string) => {
            await act(async () => {
                const select = view.container.querySelector<HTMLSelectElement>('[aria-label="Telemetry worker"]')!;
                select.value = id;
                select.dispatchEvent(new Event('change', { bubbles: true }));
                await settle();
            });
        };
        const clickTab = async (matcher: RegExp) => {
            await act(async () => {
                [...view.container.querySelectorAll<HTMLButtonElement>('[role="tab"]')].find(b => matcher.test(b.textContent ?? ''))!.click();
                await settle();
            });
        };

        await act(async () => { await settle(); });
        expect(view.container.querySelector<HTMLSelectElement>('[aria-label="Telemetry worker"]')!.value).toBe('__all__');
        expect(reads).toEqual([]);

        await selectWorker('vast:1');
        await clickTab(/Worker 1/);
        expect(reads).toEqual([{ id: 'vast:1', since: undefined }]);

        await selectWorker('vast:2');
        expect(reads.at(-1)).toEqual({ id: 'vast:2', since: undefined });

        // Late reply from worker 1 must not appear while viewing worker 2.
        await act(async () => { pending.get('vast:1')!(payload('vast:1')); await settle(); });
        expect(view.container.textContent).not.toContain('Vast instance 1');

        await act(async () => { pending.get('vast:2')!(payload('vast:2')); await settle(); });
        expect(view.container.textContent).toContain('Vast instance 2');
        expect(view.container.textContent).not.toContain('Vast instance 1');

        // Cursor stays scoped per worker on subsequent refresh.
        await act(async () => { void client.invalidateQueries({ queryKey: ['active-remote-gpu-telemetry', 'vast:2'] }); await settle(); });
        expect(reads.at(-1)).toEqual({ id: 'vast:2', since: 'cursor-vast:2' });
        await act(async () => { pending.get('vast:2')!(payload('vast:2')); await settle(); });

        // Switching back to worker 1 then removing worker 1 clears selection to '' instead of silently switching to worker 2.
        await selectWorker('vast:1');
        expect(view.container.textContent).toContain('Vast instance 1');
        await act(async () => { client.setQueryData(['execution-targets'], ok([workers[1]])); await settle(); });
        expect(view.container.querySelector<HTMLSelectElement>('[aria-label="Telemetry worker"]')!.value).toBe('');
        expect(view.container.textContent).not.toContain('Vast instance 2');
    });

    it.each(['empty', 'error'] as const)('switches Local/Remote/Combined tabs and falls back to Local on inventory %s', async outcome => {
        const worker = makeWorker('123', 'Remote 4090');
        const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
        client.setQueryData(['execution-targets'], ok([worker]));
        client.setQueryData(['active-remote-gpu-telemetry', 'vast:123'], ok({
            source: 'active_remote',
            available: true,
            target: worker,
            gpus: [],
            history: [],
        }));
        api.defaults.adapter = async config => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/colab/usage') return ok(unconfiguredColabUsage, config);
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                if (outcome === 'error') throw new Error('inventory offline');
                return ok([], config);
            }
            if (config.method === 'get') return ok([], config);
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };

        const view = mountNode(<DashboardTelemetry />, client);
        await act(async () => { await settle(); });
        const tabs = () => [...view.container.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
        expect(view.container.querySelector('[data-testid="local-telemetry"]')).not.toBeNull();
        expect(view.container.querySelector('[data-bms-remote-telemetry="true"]')).toBeNull();

        await act(async () => { tabs().find(t => t.textContent?.includes('Remote 4090'))!.click(); await settle(); });
        expect(view.container.querySelector('[data-testid="local-telemetry"]')).toBeNull();
        expect(view.container.querySelector('[data-bms-remote-telemetry="true"]')).not.toBeNull();

        await act(async () => { tabs().find(t => t.textContent?.includes('Combined'))!.click(); await settle(); });
        expect(view.container.querySelector('[data-testid="local-telemetry"]')).not.toBeNull();
        expect(view.container.querySelector('[data-bms-remote-telemetry="true"]')).not.toBeNull();

        await act(async () => { await client.invalidateQueries({ queryKey: ['execution-targets'] }); await settle(); });
        expect(tabs()).toHaveLength(1);
        expect(view.container.querySelector('[data-testid="local-telemetry"]')).not.toBeNull();
        expect(view.container.querySelector('[data-bms-remote-telemetry="true"]')).toBeNull();
    });
});

// ---------------------------------------------------------------------------
// 4. Demand-gated GPU catalog staleness & Boltz API polling regressions
// ---------------------------------------------------------------------------
describe('Demand-gated telemetry freshness and Boltz API polling', () => {
    const worker = makeWorker('one', 'Worker one');

    function setupTelemetryFixture() {
        const reads: string[] = [];
        const estimates: unknown[] = [];
        api.defaults.adapter = async config => {
            if (config.method === 'post' && config.url === '/api/jobs/boltz-api/estimate') {
                estimates.push(JSON.parse(String(config.data)));
                throw new Error('Inert estimate captured');
            }
            if (config.method !== 'get') throw new Error(`Forbidden fixture write ${config.url}`);
            reads.push(String(config.url));
            if (config.url === '/api/execution-targets') return ok([worker], config);
            if (config.url === '/api/gpu/status') {
                return ok({
                    timestamp: new Date().toISOString(),
                    gpus: [{ index: 0, name: 'Fresh local GPU', memory_total_mb: 24000, utilization: 0, memory_used_mb: 0, reserved_memory_mb: 0, power_draw_w: 10, power_limit_w: 100, temperature: 30, processes: [] }],
                    cpu: { name: 'CPU', utilization: 0, frequency_current_mhz: 1000 },
                    ram: { used_gb: 1, available_gb: 7, utilization: 12.5, swap_percent: 0 },
                }, config);
            }
            if (config.url === '/api/execution-targets/active/telemetry') {
                return ok({
                    available: true,
                    observed_at: new Date().toISOString(),
                    target: worker,
                    gpus: [{ index: 0, name: 'Fresh remote GPU', memory_total_mb: 24000, execution_target_id: worker.id }],
                }, config);
            }
            if (config.url === '/api/jobs/boltz-api/status') {
                return ok({ available: true, cli_available: true, credential_configured: true, model: 'boltz-2.1', message: 'Provider ready' }, config);
            }
            if (config.url?.includes('msa')) return ok({ providers: {}, cache_entries: 0 }, config);
            if (config.url === '/api/execution-targets/provision/catalog') return ok([], config);
            return ok({}, config);
        };
        return { reads, estimates, count: (url: string) => reads.filter(r => r === url).length };
    }

    it.each([null, 'vast:one'])('useLiveGpuCatalog immediately marks expired cached telemetry stale on resumed demand until refresh completes (%s)', async target => {
        vi.useFakeTimers();
        focusManager.setFocused(true);
        window.history.replaceState({}, '', '/submit');
        if (target) window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, target);
        const fixture = setupTelemetryFixture();
        const tick = async (ms = 10) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };

        const latest: { catalog: ReturnType<typeof useLiveGpuCatalog> | null } = { catalog: null };
        function Probe({ enabled }: { enabled: boolean }) {
            latest.catalog = useLiveGpuCatalog({ enabled, requireFresh: true, followExecutionTarget: true });
            return <span>{latest.catalog.isStale ? 'stale' : 'fresh'}</span>;
        }

        const view = mountNode(<Probe enabled />);
        await tick();
        expect(latest.catalog?.isStale).toBe(false);
        expect(latest.catalog?.gpuOptions).toHaveLength(1);

        view.render(<Probe enabled={false} />);
        await tick();
        const prevLocal = fixture.count('/api/gpu/status');
        const prevRemote = fixture.count('/api/execution-targets/active/telemetry');
        await tick(60_000);
        expect(fixture.count('/api/gpu/status')).toBe(prevLocal);
        expect(fixture.count('/api/execution-targets/active/telemetry')).toBe(prevRemote);

        const freshAdapter = api.defaults.adapter!;
        const pending: Array<() => Promise<void>> = [];
        api.defaults.adapter = config => {
            if (config.url !== '/api/gpu/status' && config.url !== '/api/execution-targets/active/telemetry') {
                return freshAdapter(config);
            }
            return new Promise(resolve => { pending.push(async () => resolve(await freshAdapter(config))); });
        };

        view.render(<Probe enabled />);
        await tick();
        expect(latest.catalog?.isStale).toBe(true);
        expect(latest.catalog?.telemetryRefusal).toContain('stale or unavailable');
        expect(latest.catalog?.gpuOptions).toHaveLength(0);
        expect(pending.length).toBeGreaterThan(0);

        await act(async () => { await Promise.all(pending.map(fn => fn())); });
        await tick();
        expect(latest.catalog?.isStale).toBe(false);
        expect(latest.catalog?.telemetryRefusal).toBeNull();
        expect(latest.catalog?.gpuOptions).toHaveLength(1);
    });

    it.each([null, 'vast:one'])('boltz_api does not poll GPU status or remote telemetry until switched to a native GPU model (%s)', async target => {
        vi.useFakeTimers();
        focusManager.setFocused(true);
        window.history.replaceState({}, '', '/submit');
        if (target) window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, target);
        const fixture = setupTelemetryFixture();
        const tick = async (ms = 10) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
        const clickButton = async (prefix: string) => {
            const btn = [...view.container.querySelectorAll('button')].find(b => b.textContent?.trim().startsWith(prefix));
            expect(btn, prefix).toBeTruthy();
            await act(async () => { btn!.click(); });
            await tick();
        };

        const view = mountNode(
            <StructurePredictionTemplate
                onBack={() => {}}
                initialValues={{ pred_method: 'boltz_api', sequence: 'ACDE', boltz_use_msa: false, boltz_num_samples: 2, run_frustratometer: false }}
            />,
        );
        await tick();

        expect(fixture.count('/api/jobs/boltz-api/status')).toBeGreaterThan(0);
        expect(fixture.count('/api/gpu/status')).toBe(0);
        expect(fixture.count('/api/execution-targets/active/telemetry')).toBe(0);

        await clickButton('Estimate API cost');
        expect(fixture.estimates).toEqual([expect.objectContaining({ model: 'boltz-2.1', sequence: 'ACDE', num_samples: 2, use_msa: false })]);

        await tick(12_100);
        expect(fixture.count('/api/gpu/status')).toBe(0);
        expect(fixture.count('/api/execution-targets/active/telemetry')).toBe(0);

        // Switching to native Boltz enables live GPU polling; switching back stops it.
        await clickButton('Boltz');
        expect(fixture.count('/api/gpu/status')).toBeGreaterThan(0);
        if (target) expect(fixture.count('/api/execution-targets/active/telemetry')).toBeGreaterThan(0);
        expect(view.container.textContent).toContain(target ? 'Fresh remote GPU' : 'Fresh local GPU');

        await clickButton('Boltz API');
        const localAfterSwitch = fixture.count('/api/gpu/status');
        const remoteAfterSwitch = fixture.count('/api/execution-targets/active/telemetry');
        await tick(12_100);
        expect(fixture.count('/api/gpu/status')).toBe(localAfterSwitch);
        expect(fixture.count('/api/execution-targets/active/telemetry')).toBe(remoteAfterSwitch);
    });
});
