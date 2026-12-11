import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import type { AxiosAdapter, InternalAxiosRequestConfig } from 'axios';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ColabWorkerFleet } from '../ColabWorkerFleet';
import { DashboardTelemetry } from '../dashboard/DashboardTelemetry';
import { ExecutionTargetPicker } from '../ExecutionTargetPicker';
import { JobQueuePanel } from '../JobQueuePanel';
import { RemoteGpuTelemetry } from '../RemoteGpuTelemetry';
import { useLiveGpuCatalog } from '../useLiveGpuCatalog';
import {
    api,
    assertLocalOnlySubmission,
    EXECUTION_TARGET_POOL_ANY_REMOTE,
    EXECUTION_TARGET_POOL_ANY_WORKER,
    EXECUTION_TARGET_STORAGE_KEY,
    fetchExecutionTargets,
    type ColabAccountUsage,
    type ExecutionTarget,
    type RemoteGpuTelemetry as RemoteGpuTelemetryPayload,
} from '../../lib/api';

const makeResponse = (data: unknown, config: InternalAxiosRequestConfig, status = 200) => ({
    data,
    status,
    statusText: status === 202 ? 'Accepted' : 'OK',
    headers: {},
    config,
});

const defaultAdapter = api.defaults.adapter;

const colabTarget = (overrides: Partial<ExecutionTarget> = {}): ExecutionTarget => ({
    id: 'colab:m-s-abc123',
    provider: 'colab',
    provider_instance_id: 'm-s-abc123',
    name: 'Colab A100',
    state: 'ready',
    active: true,
    host: 'proxy.colab.googleusercontent.com',
    port: 443,
    username: 'root',
    remote_root: '/content/biomodstack',
    host_key_sha256: 'a'.repeat(64),
    capabilities: {
        gpu_count: 1,
        gpu_name: 'A100',
        accelerator: 'A100',
        machine_shape: 'hm',
        notebook_url: 'https://colab.research.google.com/#create=true',
        scheduling: {
            partition: {
                max_vram_mb: 32768,
                reserved_vram_mb: 2048,
                max_concurrent_jobs: 1,
                target_vram_fill: 0.8,
            },
        },
    },
    pricing: {},
    last_error: null,
    last_seen_at: '2026-11-29T00:00:00Z',
    activated_at: '2026-11-29T00:00:00Z',
    ...overrides,
});

const vastTarget = (overrides: Partial<ExecutionTarget> = {}): ExecutionTarget => ({
    id: 'vast:42',
    provider: 'vast',
    provider_instance_id: '42',
    name: 'Vast 4090',
    state: 'ready',
    active: true,
    host: '203.0.113.10',
    port: 22,
    username: 'root',
    remote_root: '/opt/biomodstack',
    host_key_sha256: 'b'.repeat(64),
    capabilities: { gpu_count: 1, gpu_name: 'RTX 4090' },
    pricing: { hourly_rate: 0.25 },
    last_error: null,
    last_seen_at: '2026-11-29T00:00:00Z',
    activated_at: '2026-11-29T00:00:00Z',
    ...overrides,
});

const sampleUsage: ColabAccountUsage = {
    available: true,
    credential_configured: true,
    auth_mode: 'adc',
    current_balance: 84.5,
    consumption_rate_hourly: 1.96,
    assignments_count: 1,
    message: 'ok',
};

const flush = (ms = 20) => new Promise((resolve) => setTimeout(resolve, ms));

async function renderAndFlush(root: ReturnType<typeof createRoot>, node: Parameters<ReturnType<typeof createRoot>['render']>[0]): Promise<void> {
    await act(async () => {
        root.render(node);
    });
    await act(async () => {
        await flush(30);
    });
}

function setInputValue(input: HTMLInputElement, value: string): void {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
    setter?.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
}

function setSelectValue(select: HTMLSelectElement, value: string): void {
    const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')?.set;
    setter?.call(select, value);
    select.dispatchEvent(new Event('change', { bubbles: true }));
}

function ColabFleetHarness() {
    const query = useQuery({
        queryKey: ['execution-targets'],
        queryFn: fetchExecutionTargets,
        retry: false,
    });
    return <ColabWorkerFleet executionTargetsQuery={query} />;
}

describe('ColabWorkerFleet', () => {
    beforeEach(() => {
        window.sessionStorage.clear();
        window.localStorage.clear();
        window.history.replaceState({}, '', '/');
    });

    afterEach(() => {
        document.body.replaceChildren();
        window.sessionStorage.clear();
        window.localStorage.clear();
        api.defaults.adapter = defaultAdapter;
        vi.restoreAllMocks();
        vi.useRealTimers();
    });

    it('displays CCU balance and hourly burn rate from GET /providers/colab/usage', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const adapter: AxiosAdapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/colab/usage') {
                return makeResponse(sampleUsage, config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return makeResponse([], config);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };
        api.defaults.adapter = adapter;

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><ColabFleetHarness /></QueryClientProvider>);
            expect(container.textContent).toContain('Google Colab');
            expect(container.textContent).toContain('84.50 CCU');
            expect(container.textContent).toContain('1.96 CCU/hr');
            expect(container.textContent).toContain('No owned Colab runtimes');
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('discovers Colab runtimes, renders accelerator/shape/notebook link, attaches with colab provider, and clears sessionStorage on detach', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        let targets: ExecutionTarget[] = [];
        const activatePayloads: unknown[] = [];
        const adapter: AxiosAdapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/colab/usage') {
                return makeResponse(sampleUsage, config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return makeResponse(targets, config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/colab/refresh') {
                targets = [colabTarget({ active: false, state: 'discovered' })];
                return makeResponse({
                    provider: 'colab',
                    available: true,
                    credential_configured: true,
                    message: '1 Colab runtime found',
                    instances: [],
                }, config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/activate') {
                activatePayloads.push(JSON.parse(String(config.data)));
                targets = [colabTarget({ active: true, state: 'ready' })];
                return makeResponse(targets[0], config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/colab%3Am-s-abc123/deactivate') {
                targets = [colabTarget({ active: false, state: 'inactive' })];
                return makeResponse(targets[0], config);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };
        api.defaults.adapter = adapter;

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><ColabFleetHarness /></QueryClientProvider>);
            const discoverBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Discover Colab');
            expect(discoverBtn).toBeTruthy();
            await act(async () => {
                discoverBtn?.click();
                await flush(40);
            });
            expect(container.textContent).toContain('Colab discovery complete: 1 Colab runtime found');
            expect(container.textContent).toContain('Colab A100');
            expect(container.textContent).toContain('A100');
            expect(container.textContent).toContain('hm');
            expect(container.textContent).toContain('Discovered');
            const notebookLink = container.querySelector<HTMLAnchorElement>('a[href="https://colab.research.google.com/#create=true"]');
            expect(notebookLink).not.toBeNull();
            expect(notebookLink?.target).toBe('_blank');

            const attachBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Attach worker');
            expect(attachBtn).toBeTruthy();
            await act(async () => {
                attachBtn?.click();
                await flush(40);
            });
            expect(activatePayloads).toEqual([{ provider: 'colab', provider_instance_id: 'm-s-abc123' }]);
            expect(container.textContent).toContain('Ready');

            window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, 'colab:m-s-abc123');
            const detachBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Detach');
            expect(detachBtn).toBeTruthy();
            await act(async () => {
                detachBtn?.click();
                await flush(40);
            });
            expect(window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY)).toBeNull();
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('gates Start Colab GPU behind explicit confirmation, marks L4 high_mem included, and sends confirm: true', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const createPosts: unknown[] = [];
        const adapter: AxiosAdapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/colab/usage') {
                return makeResponse(sampleUsage, config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return makeResponse([], config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/colab/runtimes') {
                createPosts.push(JSON.parse(String(config.data)));
                return makeResponse(colabTarget({ name: 'Binder A100' }), config);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };
        api.defaults.adapter = adapter;

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><ColabFleetHarness /></QueryClientProvider>);
            const toggleBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Start Colab GPU');
            await act(async () => {
                toggleBtn?.click();
            });

            const gpuSelect = container.querySelector<HTMLSelectElement>('select[aria-label="Colab GPU"]')!;
            const highMemCheckbox = container.querySelector<HTMLInputElement>('input[aria-label="High-RAM"]')!;
            const nameInput = container.querySelector<HTMLInputElement>('input[aria-label="Colab runtime name"]')!;
            expect([...gpuSelect.options].map((o) => o.value)).toEqual(['T4', 'L4', 'G4', 'A100', 'H100']);
            expect(highMemCheckbox.checked).toBe(false);

            await act(async () => {
                setSelectValue(gpuSelect, 'L4');
            });
            expect(highMemCheckbox.disabled).toBe(true);
            expect(highMemCheckbox.checked).toBe(true);
            expect(container.textContent).toContain('included on L4');
            expect(container.textContent).not.toContain('not available on L4');

            await act(async () => {
                setSelectValue(gpuSelect, 'G4');
            });
            expect(highMemCheckbox.disabled).toBe(true);
            expect(highMemCheckbox.checked).toBe(true);
            expect(container.textContent).toContain('included on G4');

            await act(async () => {
                setSelectValue(gpuSelect, 'A100');
            });
            expect(highMemCheckbox.disabled).toBe(false);
            expect(highMemCheckbox.checked).toBe(false);
            await act(async () => {
                highMemCheckbox.click();
                setInputValue(nameInput, 'Binder A100');
            });
            expect(highMemCheckbox.checked).toBe(true);

            const reviewBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Start runtime');
            await act(async () => {
                reviewBtn?.click();
                await flush();
            });
            expect(createPosts).toEqual([]);
            expect(container.querySelector('[aria-label="Confirm Colab runtime start"]')).not.toBeNull();

            const confirmBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm start');
            await act(async () => {
                confirmBtn?.click();
                await flush(40);
            });
            expect(createPosts).toEqual([{
                gpu: 'A100',
                high_mem: true,
                name: 'Binder A100',
                confirm: true,
            }]);
            expect(container.textContent).toContain('Colab runtime started: Binder A100');
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('gates Stop runtime behind explicit confirmation and sends confirm: true', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        let targets: ExecutionTarget[] = [colabTarget()];
        const stopCalls: Array<{ url: string; body: unknown }> = [];
        const adapter: AxiosAdapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/colab/usage') {
                return makeResponse(sampleUsage, config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return makeResponse(targets, config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/colab/runtimes/m-s-abc123/stop') {
                stopCalls.push({ url: config.url, body: JSON.parse(String(config.data)) });
                targets = [];
                return makeResponse({ stopped: true, endpoint: 'm-s-abc123', target_id: 'colab:m-s-abc123' }, config);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };
        api.defaults.adapter = adapter;
        window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, 'colab:m-s-abc123');

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><ColabFleetHarness /></QueryClientProvider>);
            const stopBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Stop');
            expect(stopBtn).toBeTruthy();
            await act(async () => {
                stopBtn?.click();
                await flush();
            });
            expect(stopCalls).toEqual([]);
            expect(container.querySelector('[aria-label="Confirm Colab runtime stop"]')).not.toBeNull();

            const confirmStopBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm stop');
            await act(async () => {
                confirmStopBtn?.click();
                await flush(40);
            });
            expect(stopCalls).toEqual([{
                url: '/api/execution-targets/providers/colab/runtimes/m-s-abc123/stop',
                body: { confirm: true },
            }]);
            expect(window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY)).toBeNull();
            expect(container.textContent).toContain('Colab runtime stopped: m-s-abc123');
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('syncs clean partition inputs, preserves dirty edits across refetch, rejects reserved >= max, and saves via PATCH', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        let currentTarget = colabTarget();
        const patchCalls: Array<{ url: string; body: unknown }> = [];
        const adapter: AxiosAdapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/colab/usage') {
                return makeResponse(sampleUsage, config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return makeResponse([currentTarget], config);
            }
            if (config.method === 'patch' && config.url === '/api/execution-targets/colab%3Am-s-abc123/partition') {
                const body = JSON.parse(String(config.data));
                patchCalls.push({ url: config.url, body });
                currentTarget = colabTarget({
                    capabilities: { ...currentTarget.capabilities, scheduling: { partition: body } },
                });
                return makeResponse(currentTarget, config);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };
        api.defaults.adapter = adapter;

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><ColabFleetHarness /></QueryClientProvider>);
            expect(container.querySelector('input[aria-label="Max VRAM (MB)"]')).toBeNull();

            const partitionBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'GPU Partition')!;
            await act(async () => { partitionBtn.click(); });

            const form = container.querySelector<HTMLFormElement>('form[aria-label^="GPU partition policy"]')!;
            expect(form.noValidate).toBe(true);
            const maxVram = container.querySelector<HTMLInputElement>('input[aria-label="Max VRAM (MB)"]')!;
            const reservedVram = container.querySelector<HTMLInputElement>('input[aria-label="Reserved VRAM (MB)"]')!;
            const maxJobs = container.querySelector<HTMLInputElement>('input[aria-label="Max concurrent jobs"]')!;
            const targetFill = container.querySelector<HTMLInputElement>('input[aria-label="Target VRAM fill"]')!;
            const saveBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Save partition')!;
            expect([maxVram.value, reservedVram.value, maxJobs.value, targetFill.value]).toEqual(['32768', '2048', '1', '0.8']);

            // Clean form syncs to background server updates.
            currentTarget = colabTarget({
                capabilities: {
                    ...currentTarget.capabilities,
                    scheduling: { partition: { max_vram_mb: 40000, reserved_vram_mb: 2000, max_concurrent_jobs: 2, target_vram_fill: 0.78 } },
                },
            });
            await act(async () => { await client.invalidateQueries({ queryKey: ['execution-targets'] }); await flush(40); });
            expect([maxVram.value, reservedVram.value, maxJobs.value, targetFill.value]).toEqual(['40000', '2000', '2', '0.78']);

            // Dirty edits survive subsequent background refetches.
            await act(async () => {
                setInputValue(maxVram, '16000');
                setInputValue(reservedVram, '16000');
                setInputValue(targetFill, '0.99');
            });
            currentTarget = colabTarget({
                capabilities: {
                    ...currentTarget.capabilities,
                    scheduling: { partition: { max_vram_mb: 32000, reserved_vram_mb: 512, max_concurrent_jobs: 1, target_vram_fill: 0.7 } },
                },
            });
            await act(async () => { await client.invalidateQueries({ queryKey: ['execution-targets'] }); await flush(40); });
            expect([maxVram.value, reservedVram.value, targetFill.value]).toEqual(['16000', '16000', '0.99']);

            // Cross-field validation rejects reserved >= max.
            await act(async () => { saveBtn.click(); await flush(20); });
            expect(patchCalls).toEqual([]);
            expect(container.querySelector('[role="alert"]')?.textContent).toContain('Reserved VRAM (MB) must be less than Max VRAM (MB)');

            // Valid realistic values (24000, 2000, 2, 0.99) PATCH and retain "Partition saved" after refetch.
            await act(async () => {
                setInputValue(maxVram, '24000');
                setInputValue(reservedVram, '2000');
            });
            await act(async () => { saveBtn.click(); await flush(50); });
            expect(patchCalls).toEqual([{
                url: '/api/execution-targets/colab%3Am-s-abc123/partition',
                body: { max_vram_mb: 24000, reserved_vram_mb: 2000, max_concurrent_jobs: 2, target_vram_fill: 0.99 },
            }]);
            expect(container.textContent).toContain('Partition saved');
            expect(container.textContent).toContain('max 24000 MB');
            expect(container.textContent).toContain('fill 99%');
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('locks Start Colab GPU inputs while pending and refreshes targets + usage on error', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        let targetFetches = 0;
        let usageFetches = 0;
        let rejectCreate!: (err: unknown) => void;
        const adapter: AxiosAdapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/colab/usage') {
                usageFetches += 1;
                return makeResponse(sampleUsage, config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                targetFetches += 1;
                return makeResponse([], config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/colab/runtimes') {
                return await new Promise((_resolve, reject) => { rejectCreate = reject; });
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };
        api.defaults.adapter = adapter;

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><ColabFleetHarness /></QueryClientProvider>);
            const initialTargets = targetFetches;
            const initialUsage = usageFetches;

            const toggleBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Start Colab GPU')!;
            await act(async () => { toggleBtn.click(); });
            const reviewBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Start runtime')!;
            await act(async () => { reviewBtn.click(); });
            const confirmBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm start')!;
            await act(async () => { confirmBtn.click(); await flush(10); });

            expect(toggleBtn.disabled).toBe(true);
            expect(container.querySelector<HTMLSelectElement>('select[aria-label="Colab GPU"]')!.disabled).toBe(true);
            expect(container.querySelector<HTMLInputElement>('input[aria-label="High-RAM"]')!.disabled).toBe(true);
            expect(container.querySelector<HTMLInputElement>('input[aria-label="Colab runtime name"]')!.disabled).toBe(true);

            await act(async () => {
                rejectCreate(Object.assign(new Error('Request failed with status code 412'), {
                    response: { status: 412, data: { detail: 'Colab assign timed out after allocation' } },
                }));
                await flush(50);
            });
            expect(targetFetches).toBeGreaterThan(initialTargets);
            expect(usageFetches).toBeGreaterThan(initialUsage);
            expect(container.querySelector('[role="alert"]')?.textContent).toContain('Colab assign timed out after allocation');
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('supports 1-click Force stop and Force detach on 409 unpulled results, dispatches target change, and formats 422 errors without masking', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        let targets: ExecutionTarget[] = [colabTarget()];
        const stopBodies: unknown[] = [];
        const detachUrls: string[] = [];
        let targetChangeEvents = 0;
        const onTargetChange = () => { targetChangeEvents += 1; };
        window.addEventListener('bms:execution-target-change', onTargetChange);

        const adapter: AxiosAdapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/colab/usage') {
                return makeResponse(sampleUsage, config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return makeResponse(targets, config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/colab/runtimes') {
                throw Object.assign(new Error('Request failed with status code 422'), {
                    response: {
                        status: 422,
                        data: { detail: [{ loc: ['body', 'gpu'], msg: 'Input should be valid GPU' }] },
                    },
                });
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/colab%3Am-s-abc123/deactivate') {
                const force = Boolean(config.params?.force);
                detachUrls.push(force ? 'force' : 'normal');
                if (!force) {
                    throw Object.assign(new Error('Request failed with status code 409'), {
                        response: { status: 409, data: { detail: 'Worker has unpulled remote results; retry with force=true' } },
                    });
                }
                return makeResponse(colabTarget({ active: false, state: 'inactive' }), config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/colab/runtimes/m-s-abc123/stop') {
                const body = JSON.parse(String(config.data));
                stopBodies.push(body);
                if (!body.force) {
                    throw Object.assign(new Error('Request failed with status code 409'), {
                        response: { status: 409, data: { detail: 'Cannot stop runtime with unpulled remote results' } },
                    });
                }
                targets = [];
                return makeResponse({ stopped: true, endpoint: 'm-s-abc123', target_id: 'colab:m-s-abc123' }, config);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };
        api.defaults.adapter = adapter;

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><ColabFleetHarness /></QueryClientProvider>);

            // Trigger a 422 Start failure first to confirm formatting and that it does NOT mask later errors.
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Start Colab GPU')!.click();
            });
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Start runtime')!.click();
            });
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm start')!.click();
                await flush(40);
            });
            expect(container.querySelector('[role="alert"]')?.textContent).toContain('gpu: Input should be valid GPU');

            // Detach 409 must replace the earlier Start failure (not be masked by it) and reveal Force detach.
            window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, 'colab:m-s-abc123');
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Detach')!.click();
                await flush(40);
            });
            expect(container.querySelector('[role="alert"]')?.textContent).toContain('Detach failed: Worker has unpulled remote results');
            const forceDetachBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Force detach')!;
            expect(forceDetachBtn).toBeTruthy();
            await act(async () => {
                forceDetachBtn.click();
                await flush(40);
            });
            expect(detachUrls).toEqual(['normal', 'force']);
            expect(window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY)).toBeNull();
            expect(targetChangeEvents).toBe(1);

            // Stop 409 mentioning unpulled remote results must offer 1-click Force stop.
            window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, 'colab:m-s-abc123');
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Stop')!.click();
            });
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm stop')!.click();
                await flush(40);
            });
            expect(container.querySelector('[role="alert"]')?.textContent).toContain('Stop Colab runtime failed: Cannot stop runtime with unpulled remote results');
            const forceStopBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Force stop')!;
            expect(forceStopBtn).toBeTruthy();
            await act(async () => {
                forceStopBtn.click();
                await flush(40);
            });
            expect(stopBodies).toEqual([{ confirm: true }, { confirm: true, force: true }]);
            expect(window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY)).toBeNull();
            expect(targetChangeEvents).toBe(2);
            expect(container.textContent).toContain('Colab runtime stopped: m-s-abc123');
        } finally {
            window.removeEventListener('bms:execution-target-change', onTargetChange);
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('prioritizes attaching state over active, disables Stop during attach/preload, blocks post-202 double-click, and preserves endpoint on re-attach', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        let targets: ExecutionTarget[] = [
            colabTarget({
                id: 'colab:ep-cold',
                provider_instance_id: 'ep-cold',
                name: 'Cold Attach',
                active: true,
                state: 'probing',
                setup: { phase: 'installing', message: 'Installing Apptainer' },
            }),
            colabTarget({
                id: 'colab:ep-preload',
                provider_instance_id: 'ep-preload',
                name: 'Preloading Worker',
                active: true,
                state: 'ready',
                preload: {
                    artifact_summary: { total_count: 10, verified_count: 2, total_bytes: 1000, verified_bytes: 200 },
                    cached_artifact_count: 2,
                    operation_id: 'op-1',
                    source_revision: 'a'.repeat(40),
                    source_tree: 'b'.repeat(40),
                    request_sha256: 'c'.repeat(64),
                    phase: 'transferring',
                    artifact: 'weights.bin',
                    message: 'Transferring weights',
                    started_at: '2026-11-30T00:00:00Z',
                    updated_at: '2026-11-30T00:00:05Z',
                },
            }),
            colabTarget({
                id: 'colab:ep-inactive',
                provider_instance_id: 'ep-inactive',
                name: 'Reattach Worker',
                active: false,
                state: 'inactive',
                username: 'colabuser',
                remote_root: '/content/custom-root',
            }),
        ];
        const activatePayloads: unknown[] = [];
        let holdTargetRefetch = false;
        let releaseTargetRefetch: (() => void) | null = null;
        api.defaults.adapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/colab/usage') {
                return makeResponse(sampleUsage, config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                if (holdTargetRefetch) {
                    await new Promise<void>((resolve) => { releaseTargetRefetch = resolve; });
                }
                return makeResponse(targets, config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/activate') {
                activatePayloads.push(JSON.parse(String(config.data)));
                holdTargetRefetch = true;
                const updated = { ...targets[2], state: 'probing' as const, active: true };
                targets = [targets[0], targets[1], updated];
                return makeResponse(updated, config, 202);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><ColabFleetHarness /></QueryClientProvider>);

            const cards = [...container.querySelectorAll('[aria-label="Colab workers"] > div')];
            expect(cards).toHaveLength(3);

            // active=true + state='probing' shows attaching status, not runtime-not-ready.
            expect(cards[0].textContent).toContain('Checking readiness');
            expect(cards[0].textContent).not.toContain('Attached — runtime not ready');
            expect(cards[0].textContent).toContain('Installing Apptainer');
            expect([...cards[0].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Stop')!.disabled).toBe(true);

            // Active preload disables Stop.
            expect([...cards[1].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Stop')!.disabled).toBe(true);

            // Re-attaching an inactive worker preserves username & remote_root and blocks post-202 double-click.
            const attachBtn = [...cards[2].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Attach worker')!;
            await act(async () => {
                attachBtn.click();
                attachBtn.click();
                await flush(30);
            });
            const post202Btn = [...cards[2].querySelectorAll('button')].find((b) => /Attach/.test(b.textContent ?? ''))!;
            expect(post202Btn.disabled).toBe(true);
            await act(async () => {
                post202Btn.click();
                await flush(20);
            });
            expect(activatePayloads).toEqual([{
                provider: 'colab',
                provider_instance_id: 'ep-inactive',
                username: 'colabuser',
                remote_root: '/content/custom-root',
            }]);

            holdTargetRefetch = false;
            await act(async () => {
                releaseTargetRefetch?.();
                await flush(40);
            });
            expect(cards[2].textContent).toContain('Checking readiness');
            expect(container.querySelector('[role="alert"]')).toBeNull();
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('useLiveGpuCatalog keeps remote telemetry fresh at 25s and marks stale at 35s', async () => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date('2026-11-30T12:00:00Z'));
        window.history.replaceState({}, '', '/submit');
        window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, 'colab:m-s-abc123');

        const observedAge = (ageMs: number): RemoteGpuTelemetryPayload => ({
            source: 'active_remote',
            provider: 'colab',
            available: true,
            target: colabTarget(),
            observed_at: new Date(Date.now() - ageMs).toISOString(),
            gpus: [{
                id: 'colab:m-s-abc123:gpu:0',
                execution_target_id: 'colab:m-s-abc123',
                index: 0,
                uuid: 'GPU-a100',
                name: 'NVIDIA A100',
                utilization: 10,
                memory_used_mb: 1024,
                memory_total_mb: 40960,
                temperature: 45,
                power_draw_w: 50,
                controls: { fan: false, power: false },
            }],
        });

        const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
        client.setQueryData(['active-remote-gpu-telemetry', 'colab:m-s-abc123'], { data: observedAge(25_000) });
        client.setQueryData(['system'], { data: { gpus: [] } });

        const latest: { catalog: ReturnType<typeof useLiveGpuCatalog> | null } = { catalog: null };
        function Probe() {
            latest.catalog = useLiveGpuCatalog({ enabled: true, requireFresh: true, followExecutionTarget: true });
            return <span>{latest.catalog.isStale ? 'stale' : 'fresh'}</span>;
        }

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await act(async () => {
                root.render(<QueryClientProvider client={client}><Probe /></QueryClientProvider>);
                await vi.advanceTimersByTimeAsync(10);
            });
            expect(latest.catalog?.isStale).toBe(false);
            expect(latest.catalog?.telemetryRefusal).toBeNull();
            expect(latest.catalog?.gpuOptions).toHaveLength(1);

            await act(async () => {
                client.setQueryData(['active-remote-gpu-telemetry', 'colab:m-s-abc123'], { data: observedAge(35_000) });
                await vi.advanceTimersByTimeAsync(10);
            });
            expect(latest.catalog?.isStale).toBe(true);
            expect(latest.catalog?.telemetryRefusal).toContain('stale or unavailable');
            expect(latest.catalog?.gpuOptions).toHaveLength(0);
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });
});

describe('Provider-aware remote surfaces', () => {
    beforeEach(() => {
        window.sessionStorage.clear();
        window.localStorage.clear();
        window.history.replaceState({}, '', '/');
    });

    afterEach(() => {
        document.body.replaceChildren();
        window.sessionStorage.clear();
        window.localStorage.clear();
        api.defaults.adapter = defaultAdapter;
        vi.restoreAllMocks();
        vi.useRealTimers();
    });

    it('renders Colab and Vast options in ExecutionTargetPicker and CCU vs hourly billing in RemoteGpuTelemetry', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
        client.setQueryData(['execution-targets'], { data: [colabTarget(), vastTarget()] });
        const telemetryFor = (target: ExecutionTarget): RemoteGpuTelemetryPayload => ({
            source: 'active_remote',
            provider: target.provider,
            available: true,
            target,
            observed_at: '2026-11-29T00:05:00Z',
            gpus: [],
            history: [],
        });
        client.setQueryData(['active-remote-gpu-telemetry', 'colab:m-s-abc123'], { data: telemetryFor(colabTarget({ pricing: {} })) });
        client.setQueryData(['active-remote-gpu-telemetry', 'vast:42'], { data: telemetryFor(vastTarget({ pricing: {} })) });

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await act(async () => {
                root.render(
                    <QueryClientProvider client={client}>
                        <ExecutionTargetPicker />
                        <RemoteGpuTelemetry executionTargetId="colab:m-s-abc123" />
                    </QueryClientProvider>,
                );
                await flush();
            });
            const labels = [...container.querySelectorAll('button')].map((b) => b.textContent?.trim());
            expect(labels.some((l) => l === 'Local')).toBe(true);
            expect(labels.some((l) => l?.includes('Colab') && l?.includes('Colab A100'))).toBe(true);
            expect(labels.some((l) => l?.includes('Vast') && l?.includes('Vast 4090'))).toBe(true);
            expect(container.textContent).toContain('Colab instance m-s-abc123');
            expect(container.textContent).toContain('CCU');
            expect(container.textContent).not.toContain('Rate unavailable');

            await act(async () => {
                root.render(<QueryClientProvider client={client}><RemoteGpuTelemetry executionTargetId="vast:42" /></QueryClientProvider>);
                await flush();
            });
            expect(container.textContent).toContain('Rate unavailable');
            expect(container.textContent).not.toContain('CCU');
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('renders Colab and fallback Remote provider labels in JobQueuePanel and mounts ColabWorkerFleet in DashboardTelemetry', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
        const systemPayload = {
            gpus: [],
            gpu_error: null,
            cpu: { name: 'CPU', cores_physical: 4, cores_logical: 8, utilization: 0, per_core_utilization: [], frequency_current_mhz: 2000, frequency_max_mhz: 3000, temperature: null, power_watts: null },
            ram: { total_gb: 32, used_gb: 8, available_gb: 24, utilization: 25, swap_total_gb: 0, swap_used_gb: 0, swap_percent: 0 },
            timestamp: '2026-11-29T00:00:00Z',
            cpu_history: [],
            ram_history: [],
        };
        client.setQueryData(['execution-targets'], { data: [colabTarget()] });
        client.setQueryData(['colab-usage'], { data: sampleUsage });
        client.setQueryData(['system'], { data: systemPayload });
        client.setQueryData(['cancelledJobs'], { data: [] });
        client.setQueryData(['queue'], {
            data: [
                {
                    id: 'job-colab', name: 'Colab job', model_id: 'boltz2', mode: 'predict',
                    queue_status: 'running', paused: false, priority: 0, vram_estimate_mb: 16000,
                    live_vram_mb: null, assigned_gpu: null, pinned_gpu: null, display_gpu_ids: null,
                    execution_target_id: 'colab:m-s-abc123', remote_state: 'running',
                    sequence_length: null, batch_id: null, batch_name: null, retry_count: 0, max_retries: 0,
                    created_at: '2026-11-29T00:00:00Z', started_at: '2026-11-29T00:01:00Z',
                    current_stage: null, stage_progress: null, scheduler_required_mb: null,
                    scheduler_candidate_gpus: null, scheduler_ready: null, scheduler_blockers: null,
                },
                {
                    id: 'job-unknown', name: 'Generic remote job', model_id: 'boltz2', mode: 'predict',
                    queue_status: 'queued', paused: false, priority: 0, vram_estimate_mb: 16000,
                    live_vram_mb: null, assigned_gpu: null, pinned_gpu: null, display_gpu_ids: null,
                    execution_target_id: 'custom-worker-1', remote_state: 'waiting_remote_gpu',
                    sequence_length: null, batch_id: null, batch_name: null, retry_count: 0, max_retries: 0,
                    created_at: '2026-11-29T00:00:00Z', started_at: null,
                    current_stage: null, stage_progress: null, scheduler_required_mb: null,
                    scheduler_candidate_gpus: null, scheduler_ready: null, scheduler_blockers: null,
                },
            ],
        });
        api.defaults.adapter = async (config) => {
            if (config.url === '/api/gpu/status') {
                return makeResponse({
                    gpus: [], gpu_error: null,
                    cpu: { name: 'CPU', cores_physical: 4, cores_logical: 8, utilization: 0, per_core_utilization: [], frequency_current_mhz: 2000, frequency_max_mhz: 3000, temperature: null, power_watts: null },
                    ram: { total_gb: 32, used_gb: 8, available_gb: 24, utilization: 25, swap_total_gb: 0, swap_used_gb: 0, swap_percent: 0 },
                    timestamp: '2026-11-29T00:00:00Z', cpu_history: [], ram_history: [],
                }, config);
            }
            if (config.url === '/api/telemetry/chart-history') {
                return makeResponse({ generated_at_ms: Date.now(), next_cursor_ms: null, points: [] }, config);
            }
            return makeResponse({}, config);
        };

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await act(async () => {
                root.render(
                    <MemoryRouter>
                        <QueryClientProvider client={client}>
                            <JobQueuePanel />
                            <DashboardTelemetry />
                        </QueryClientProvider>
                    </MemoryRouter>,
                );
                await flush();
            });
            expect(container.textContent).toContain('Colab · running');
            expect(container.textContent).toContain('Remote · waiting_remote_gpu');
            expect(container.querySelector('[data-bms-colab-worker-fleet="true"]')).not.toBeNull();
            expect(container.textContent).toContain('84.50 CCU');
            const tabs = [...container.querySelectorAll<HTMLButtonElement>('[role="tab"]')].map((b) => b.textContent?.trim() ?? '');
            expect(tabs.some((label) => label.includes('Colab A100'))).toBe(true);
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('renders telemetry analytics for all active remote workers in Combined and Remote tabs and allows narrowing to one worker', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
        const workerA = colabTarget({ id: 'colab:vm-a', provider_instance_id: 'vm-a', name: 'Colab Worker A' });
        const workerB = colabTarget({ id: 'colab:vm-b', provider_instance_id: 'vm-b', name: 'Colab Worker B' });
        const workerC = colabTarget({ id: 'colab:vm-c', provider_instance_id: 'vm-c', name: 'Colab Worker C' });
        const targetsById = new Map([workerA, workerB, workerC].map((t) => [t.id, t]));
        const systemPayload = {
            gpus: [],
            gpu_error: null,
            cpu: { name: 'CPU', cores_physical: 4, cores_logical: 8, utilization: 0, per_core_utilization: [], frequency_current_mhz: 2000, frequency_max_mhz: 3000, temperature: null, power_watts: null },
            ram: { total_gb: 32, used_gb: 8, available_gb: 24, utilization: 25, swap_total_gb: 0, swap_used_gb: 0, swap_percent: 0 },
            timestamp: '2026-11-29T00:00:00Z',
            cpu_history: [],
            ram_history: [],
        };
        client.setQueryData(['execution-targets'], { data: [workerA, workerB, workerC] });
        client.setQueryData(['colab-usage'], { data: sampleUsage });
        client.setQueryData(['system'], { data: systemPayload });
        const requestedTargets: string[] = [];
        api.defaults.adapter = async (config) => {
            if (config.url === '/api/gpu/status') {
                return makeResponse(systemPayload, config);
            }
            if (config.url === '/api/telemetry/chart-history') {
                return makeResponse({ generated_at_ms: Date.now(), next_cursor_ms: null, points: [] }, config);
            }
            if (config.url === '/api/execution-targets/active/telemetry') {
                const targetId = String((config.params as Record<string, unknown> | undefined)?.execution_target_id ?? '');
                requestedTargets.push(targetId);
                const target = targetsById.get(targetId) ?? workerA;
                return makeResponse({
                    available: true,
                    provider: 'colab',
                    target,
                    gpus: [],
                    cpu: null,
                    ram: null,
                    disks: [],
                    sample_interval_seconds: 10,
                    cursor: 1,
                    history: [],
                }, config);
            }
            return makeResponse({}, config);
        };

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await act(async () => {
                root.render(
                    <MemoryRouter>
                        <QueryClientProvider client={client}>
                            <DashboardTelemetry />
                        </QueryClientProvider>
                    </MemoryRouter>,
                );
                await flush();
            });
            const select = container.querySelector<HTMLSelectElement>('select[aria-label="Telemetry worker"]');
            expect(select).not.toBeNull();
            expect(select!.value).toBe('__all__');
            expect([...select!.options].map((opt) => opt.textContent?.trim())).toContain('All active workers (3)');
            const tabs = [...container.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
            const remoteTab = tabs.find((b) => (b.textContent ?? '').includes('Colab (3 workers)'));
            const combinedTab = tabs.find((b) => (b.textContent ?? '').trim() === 'Combined');
            expect(remoteTab).toBeDefined();
            expect(combinedTab).toBeDefined();

            await act(async () => {
                combinedTab!.click();
                await flush();
            });
            const combinedSections = [...container.querySelectorAll<HTMLElement>('[data-bms-telemetry-worker]')];
            expect(combinedSections.map((el) => el.getAttribute('data-bms-telemetry-worker'))).toEqual([
                'colab:vm-a', 'colab:vm-b', 'colab:vm-c',
            ]);
            expect(container.querySelectorAll('[data-bms-remote-telemetry="true"]').length).toBe(3);
            expect(new Set(requestedTargets)).toEqual(new Set(['colab:vm-a', 'colab:vm-b', 'colab:vm-c']));

            await act(async () => {
                remoteTab!.click();
                await flush();
            });
            expect(container.querySelector('[data-bms-telemetry-remote-fleet="true"]')).not.toBeNull();
            expect(container.querySelectorAll('[data-bms-remote-telemetry="true"]').length).toBe(3);

            await act(async () => {
                const valueSetter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!;
                valueSetter.call(select!, 'colab:vm-b');
                select!.dispatchEvent(new Event('change', { bubbles: true }));
                await flush();
            });
            expect(container.querySelectorAll('[data-bms-remote-telemetry="true"]').length).toBe(1);
            const narrowedTabs = [...container.querySelectorAll<HTMLButtonElement>('[role="tab"]')].map((b) => b.textContent?.trim() ?? '');
            expect(narrowedTabs.some((label) => label.includes('Colab Worker B'))).toBe(true);
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('assertLocalOnlySubmission rejects active Colab placement and permits Local', () => {
        window.history.replaceState({}, '', '/submit');
        expect(() => assertLocalOnlySubmission('Boltz API')).not.toThrow();
        window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, 'colab:m-s-abc123');
        expect(() => assertLocalOnlySubmission('Boltz API')).toThrow(/Local/i);
    });

    it('renders pool options and multi-GPU remote pin selector in ExecutionTargetPicker and keeps useLiveGpuCatalog unblocked for pools', async () => {
        window.history.replaceState({}, '', '/submit');
        const dualVast = vastTarget({
            id: 'vast:dual-99',
            capabilities: { gpu_count: 2, gpu_name: 'RTX 5090', gpu_vram_mb: 32768 },
        });
        const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
        client.setQueryData(['execution-targets'], { data: [dualVast] });
        client.setQueryData(['system'], { data: { gpus: [] } });

        let chosenTarget: string | null = null;
        let chosenPin: number | null = null;
        const latest: { catalog: ReturnType<typeof useLiveGpuCatalog> | null } = { catalog: null };
        function PoolCatalogProbe() {
            latest.catalog = useLiveGpuCatalog({ enabled: true, requireFresh: true, followExecutionTarget: true });
            return <span data-probe-refusal={latest.catalog.telemetryRefusal ?? 'none'} />;
        }

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await act(async () => {
                root.render(
                    <QueryClientProvider client={client}>
                        <ExecutionTargetPicker
                            value={dualVast.id}
                            onChange={(t) => { chosenTarget = t; }}
                            pinnedGpu={chosenPin}
                            onPinnedGpuChange={(g) => { chosenPin = g; }}
                        />
                        <PoolCatalogProbe />
                    </QueryClientProvider>,
                );
                await flush();
            });
            const buttons = [...container.querySelectorAll('button')];
            const anyRemoteBtn = buttons.find((b) => b.textContent?.includes('Any Ready Remote'));
            const anyWorkerBtn = buttons.find((b) => b.textContent?.includes('Any Worker'));
            expect(anyRemoteBtn).toBeDefined();
            expect(anyWorkerBtn).toBeDefined();

            const pinSelect = container.querySelector<HTMLSelectElement>('select[aria-label="Remote GPU pin"]');
            expect(pinSelect).not.toBeNull();
            await act(async () => {
                const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!;
                setter.call(pinSelect!, '1');
                pinSelect!.dispatchEvent(new Event('change', { bubbles: true }));
                await flush();
            });
            expect(chosenPin).toBe(1);

            await act(async () => {
                anyRemoteBtn!.click();
                await flush();
            });
            expect(chosenTarget).toBe(EXECUTION_TARGET_POOL_ANY_REMOTE);
            expect(chosenPin).toBeNull();

            await act(async () => {
                anyWorkerBtn!.click();
                await flush();
            });
            expect(chosenTarget).toBe(EXECUTION_TARGET_POOL_ANY_WORKER);

            // useLiveGpuCatalog must NOT emit a telemetryRefusal for pool targets
            await act(async () => {
                window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, EXECUTION_TARGET_POOL_ANY_REMOTE);
                window.dispatchEvent(new Event('bms:execution-target-change'));
                await flush();
            });
            expect(latest.catalog?.telemetryRefusal).toBeNull();
            expect(latest.catalog?.gpuOptions).toEqual([]);

            await act(async () => {
                window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, EXECUTION_TARGET_POOL_ANY_WORKER);
                window.dispatchEvent(new Event('bms:execution-target-change'));
                await flush();
            });
            expect(latest.catalog?.telemetryRefusal).toBeNull();
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('renders pool labels and remote GPU badge in JobQueuePanel and PIDs telemetry card in RemoteGpuTelemetry', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
        const dualVast = vastTarget({
            id: 'vast:dual-7',
            capabilities: { gpu_count: 2, gpu_name: 'RTX 4090', gpu_vram_mb: 24576 },
        });
        client.setQueryData(['execution-targets'], { data: [dualVast] });
        client.setQueryData(['system'], {
            data: {
                gpus: [], gpu_error: null,
                cpu: { name: 'CPU', cores_physical: 4, cores_logical: 8, utilization: 0, per_core_utilization: [], frequency_current_mhz: 2000, frequency_max_mhz: 3000, temperature: null, power_watts: null },
                ram: { total_gb: 32, used_gb: 8, available_gb: 24, utilization: 25, swap_total_gb: 0, swap_used_gb: 0, swap_percent: 0 },
                timestamp: '2026-11-29T00:00:00Z', cpu_history: [], ram_history: [],
            },
        });
        client.setQueryData(['cancelledJobs'], { data: [] });
        client.setQueryData(['queue'], {
            data: [
                {
                    id: 'job-pool-ar', name: 'Pool remote job', model_id: 'boltz2', mode: 'predict',
                    queue_status: 'queued', paused: false, priority: 0, vram_estimate_mb: 6000,
                    live_vram_mb: null, assigned_gpu: null, pinned_gpu: null, display_gpu_ids: null,
                    execution_target_id: EXECUTION_TARGET_POOL_ANY_REMOTE, remote_state: 'waiting_remote_target',
                    sequence_length: null, batch_id: null, batch_name: null, retry_count: 0, max_retries: 0,
                    created_at: '2026-11-29T00:00:00Z', started_at: null,
                    current_stage: null, stage_progress: null, scheduler_required_mb: null,
                    scheduler_candidate_gpus: null, scheduler_ready: null, scheduler_blockers: null,
                },
                {
                    id: 'job-vast-pin', name: 'Vast pinned job', model_id: 'boltz2', mode: 'predict',
                    queue_status: 'queued', paused: false, priority: 0, vram_estimate_mb: 6000,
                    live_vram_mb: null, assigned_gpu: null, pinned_gpu: 1, display_gpu_ids: null,
                    execution_target_id: 'vast:dual-7', remote_state: 'queued',
                    sequence_length: null, batch_id: null, batch_name: null, retry_count: 0, max_retries: 0,
                    created_at: '2026-11-29T00:00:00Z', started_at: null,
                    current_stage: null, stage_progress: null, scheduler_required_mb: null,
                    scheduler_candidate_gpus: null, scheduler_ready: null, scheduler_blockers: null,
                },
            ],
        });
        client.setQueryData(['active-remote-gpu-telemetry', 'vast:dual-7'], {
            data: {
                source: 'active_remote',
                provider: 'vast',
                available: true,
                target: dualVast,
                observed_at: '2026-11-29T00:05:00Z',
                gpus: [],
                history: [
                    {
                        ts: 1700000000,
                        cpu: { used_percent: 25, allocated_cores: 16 },
                        ram: { used_bytes: 8 * 1024**3, limit_bytes: 64 * 1024**3 },
                        disk: { path: '/workspace', free_bytes: 200 * 1024**3, total_bytes: 400 * 1024**3 },
                        pids: { scope: 'cgroup_v2', current: 84, limit: 2048, events_max: 1, percent: 4.1 },
                    },
                ],
            },
        });

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await act(async () => {
                root.render(
                    <MemoryRouter>
                        <QueryClientProvider client={client}>
                            <JobQueuePanel />
                            <RemoteGpuTelemetry executionTargetId="vast:dual-7" />
                        </QueryClientProvider>
                    </MemoryRouter>,
                );
                await flush();
            });
            expect(container.textContent).toContain('Any Ready Remote');
            expect(container.textContent).toContain('Vast · Pin GPU 1 · queued');
            expect(container.textContent).toContain('Processes (PIDs)');
            expect(container.textContent).toContain('84 / 2048 (1 limit hits)');
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });
});
