import { readFileSync } from 'node:fs';
import path from 'node:path';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import type { InternalAxiosRequestConfig } from 'axios';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ColabWorkerFleet } from '../../src/components/ColabWorkerFleet';
import AlignmentEditor from '../../src/components/alignments/AlignmentEditor';
import { RemoteGpuTelemetry } from '../../src/components/RemoteGpuTelemetry';
import { useLiveGpuCatalog } from '../../src/components/useLiveGpuCatalog';
import {
    api,
    EXECUTION_TARGET_STORAGE_KEY,
    fetchExecutionTargets,
    type ColabAccountUsage,
    type ExecutionTarget,
    type RemoteGpuTelemetry as RemoteGpuTelemetryPayload,
} from '../../src/lib/api';

const makeResponse = (data: unknown, config: InternalAxiosRequestConfig, status = 200) => ({
    data,
    status,
    statusText: status === 202 ? 'Accepted' : 'OK',
    headers: {},
    config,
});

const defaultAdapter = api.defaults.adapter;

const colabTarget = (overrides: Partial<ExecutionTarget> = {}): ExecutionTarget => ({
    id: 'colab:m-s-hard1',
    provider: 'colab',
    provider_instance_id: 'm-s-hard1',
    name: 'Colab L4',
    state: 'ready',
    active: true,
    host: 'proxy.colab.googleusercontent.com',
    port: 443,
    username: 'root',
    remote_root: '/content/biomodstack',
    host_key_sha256: 'a'.repeat(64),
    capabilities: {
        gpu_count: 1,
        gpu_name: 'L4',
        accelerator: 'L4',
        machine_shape: 'hm',
        notebook_url: 'https://colab.research.google.com/#create=true',
        scheduling: {
            partition: {
                max_vram_mb: 24000,
                reserved_vram_mb: 1000,
                max_concurrent_jobs: 1,
                target_vram_fill: 0.82,
            },
        },
    },
    pricing: {},
    last_error: null,
    last_seen_at: '2026-11-30T00:00:00Z',
    activated_at: '2026-11-30T00:00:00Z',
    ...overrides,
});

const sampleUsage: ColabAccountUsage = {
    available: true,
    credential_configured: true,
    auth_mode: 'adc',
    current_balance: 50.0,
    consumption_rate_hourly: 1.5,
    assignments_count: 1,
    message: 'ok',
};

const flush = (ms = 25) => new Promise((resolve) => setTimeout(resolve, ms));

async function renderAndFlush(root: ReturnType<typeof createRoot>, node: Parameters<ReturnType<typeof createRoot>['render']>[0]): Promise<void> {
    await act(async () => {
        root.render(node);
    });
    await act(async () => {
        await flush(40);
    });
}

function setInputValue(input: HTMLInputElement | HTMLTextAreaElement, value: string): void {
    const proto = input instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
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

describe('Colab bridge UI hardening regressions', () => {
    beforeEach(() => {
        window.sessionStorage.clear();
        window.localStorage.clear();
        window.history.replaceState({}, '', '/');
    });

    afterEach(() => {
        document.body.replaceChildren();
        window.sessionStorage.clear();
        window.localStorage.clear();
        window.history.replaceState({}, '', '/');
        api.defaults.adapter = defaultAdapter;
        vi.restoreAllMocks();
        vi.useRealTimers();
    });

    it('PartitionEditor uses noValidate + step=1/any, preserves unsaved edits across background refetch, and syncs clean forms', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        let serverTarget = colabTarget();
        const patches: unknown[] = [];
        api.defaults.adapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/colab/usage') {
                return makeResponse(sampleUsage, config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return makeResponse([serverTarget], config);
            }
            if (config.method === 'patch' && config.url === '/api/execution-targets/colab%3Am-s-hard1/partition') {
                const body = JSON.parse(String(config.data));
                patches.push(body);
                serverTarget = colabTarget({
                    capabilities: { ...serverTarget.capabilities, scheduling: { partition: body } },
                });
                return makeResponse(serverTarget, config);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><ColabFleetHarness /></QueryClientProvider>);
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'GPU Partition')!.click();
            });

            const form = container.querySelector<HTMLFormElement>('form[aria-label^="GPU partition policy"]')!;
            const maxVram = container.querySelector<HTMLInputElement>('input[aria-label="Max VRAM (MB)"]')!;
            const reservedVram = container.querySelector<HTMLInputElement>('input[aria-label="Reserved VRAM (MB)"]')!;
            const targetFill = container.querySelector<HTMLInputElement>('input[aria-label="Target VRAM fill"]')!;
            expect(form.noValidate).toBe(true);
            expect(maxVram.step).toBe('1');
            expect(reservedVram.step).toBe('1');
            expect(targetFill.step).toBe('any');

            // Clean form syncs to background server updates.
            serverTarget = colabTarget({
                capabilities: {
                    ...serverTarget.capabilities,
                    scheduling: {
                        partition: { max_vram_mb: 40000, reserved_vram_mb: 2000, max_concurrent_jobs: 2, target_vram_fill: 0.78 },
                    },
                },
            });
            await act(async () => {
                await client.invalidateQueries({ queryKey: ['execution-targets'] });
                await flush(40);
            });
            expect(maxVram.value).toBe('40000');
            expect(reservedVram.value).toBe('2000');
            expect(targetFill.value).toBe('0.78');

            // Dirty form retains operator edits across background refetches.
            await act(async () => {
                setInputValue(maxVram, '10000');
                setInputValue(reservedVram, '1000');
                setInputValue(targetFill, '0.99');
            });
            serverTarget = colabTarget({
                capabilities: {
                    ...serverTarget.capabilities,
                    scheduling: {
                        partition: { max_vram_mb: 32000, reserved_vram_mb: 512, max_concurrent_jobs: 1, target_vram_fill: 0.7 },
                    },
                },
            });
            await act(async () => {
                await client.invalidateQueries({ queryKey: ['execution-targets'] });
                await flush(40);
            });
            expect(maxVram.value).toBe('10000');
            expect(reservedVram.value).toBe('1000');
            expect(targetFill.value).toBe('0.99');

            // Cross-field validation rejects reserved > max.
            await act(async () => {
                setInputValue(reservedVram, '12000');
            });
            const saveBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Save partition')!;
            await act(async () => {
                saveBtn.click();
                await flush(20);
            });
            expect(patches).toEqual([]);
            expect(container.querySelector('[role="alert"]')?.textContent).toContain('Reserved VRAM (MB) must be less than Max VRAM (MB)');

            // Valid save persists "Partition saved" across refetch with new policy.
            await act(async () => {
                setInputValue(reservedVram, '1000');
            });
            await act(async () => {
                saveBtn.click();
                await flush(50);
            });
            expect(patches).toEqual([{
                max_vram_mb: 10000,
                reserved_vram_mb: 1000,
                max_concurrent_jobs: 2,
                target_vram_fill: 0.99,
            }]);
            expect(container.textContent).toContain('Partition saved');
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('sends high_mem: true for L4 and clears stale success banners on new actions', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const createPayloads: unknown[] = [];
        api.defaults.adapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/colab/usage') {
                return makeResponse(sampleUsage, config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return makeResponse([], config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/colab/refresh') {
                return makeResponse({
                    provider: 'colab',
                    available: true,
                    credential_configured: true,
                    message: '0 runtimes',
                    instances: [],
                }, config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/colab/runtimes') {
                createPayloads.push(JSON.parse(String(config.data)));
                return makeResponse(colabTarget({ name: 'Colab L4' }), config);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><ColabFleetHarness /></QueryClientProvider>);

            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Discover Colab')!.click();
                await flush(40);
            });
            expect(container.textContent).toContain('Colab discovery complete: 0 runtimes');

            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Start Colab GPU')!.click();
            });
            const gpuSelect = container.querySelector<HTMLSelectElement>('select[aria-label="Colab GPU"]')!;
            const highMemCheckbox = container.querySelector<HTMLInputElement>('input[aria-label="High-RAM"]')!;
            await act(async () => { setSelectValue(gpuSelect, 'L4'); });
            expect(highMemCheckbox.checked).toBe(true);
            expect(highMemCheckbox.disabled).toBe(true);
            expect(container.textContent).toContain('(included on L4)');

            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Start runtime')!.click();
            });
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm start')!.click();
                await flush(40);
            });
            expect(createPayloads).toEqual([{ gpu: 'L4', high_mem: true, name: null, confirm: true }]);
            expect(container.textContent).toContain('Colab runtime started: Colab L4');
            expect(container.textContent).not.toContain('Colab discovery complete');
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('checks isAttaching before target.active, disables Stop during attach and active preload, prevents post-202 double-click, and preserves endpoint on re-attach', async () => {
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

            // Card 0: active=true + state='probing' must display "Checking readiness", NOT "Attached — runtime not ready".
            expect(cards[0].textContent).toContain('Checking readiness');
            expect(cards[0].textContent).not.toContain('Attached — runtime not ready');
            expect(cards[0].textContent).toContain('Setup · installing: Installing Apptainer');
            const coldStopBtn = [...cards[0].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Stop')!;
            expect(coldStopBtn.disabled).toBe(true);

            // Card 1: active preload must disable Stop.
            const preloadStopBtn = [...cards[1].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Stop')!;
            expect(preloadStopBtn.disabled).toBe(true);

            // Card 2: re-attaching an inactive worker must preserve username & remote_root AND block rapid post-202 double-click.
            const attachBtn = [...cards[2].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Attach worker')!;
            await act(async () => {
                attachBtn.click();
                attachBtn.click();
                await flush(30);
            });
            // 202 has returned, GET /execution-targets is still held -> button must STILL be disabled ("Attaching…").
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

    it('AlignmentEditor explicitly sends execution_target_id: null for Local even when sessionStorage holds a remote target on /submit', async () => {
        window.history.replaceState({}, '', '/submit');
        window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, 'colab:m-s-hard1');
        const postedJobs: Array<Record<string, unknown>> = [];
        api.defaults.adapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return makeResponse([colabTarget()], config);
            }
            if (config.method === 'get' && config.url === '/api/family-msa/settings-schema') {
                return makeResponse({ $defs: {} }, config);
            }
            if (config.method === 'post' && config.url === '/api/jobs') {
                const payload = JSON.parse(String(config.data)) as Record<string, unknown>;
                postedJobs.push(payload);
                return makeResponse({ id: 'align-local-1' }, config);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };

        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(
                root,
                <QueryClientProvider client={client}>
                    <MemoryRouter>
                        <AlignmentEditor model="family_msa_protein" />
                    </MemoryRouter>
                </QueryClientProvider>,
            );

            const textarea = container.querySelector<HTMLTextAreaElement>('textarea[aria-label="FASTA roster"]')!;
            await act(async () => {
                setInputValue(textarea, '>seq1\nMKTII\n>seq2\nMKTIL');
            });

            const startBtn = [...container.querySelectorAll('button')].find((b) => b.textContent === 'Start run')!;
            await act(async () => {
                startBtn.click();
                await flush(40);
            });

            expect(postedJobs).toHaveLength(1);
            expect(postedJobs[0]).toHaveProperty('execution_target_id', null);
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('RemoteGpuTelemetry shows Billed in Colab CCU for Colab without hourly_rate and Rate unavailable for Vast', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
        const basePayload = (target: ExecutionTarget): RemoteGpuTelemetryPayload => ({
            source: 'active_vast',
            provider: target.provider,
            available: true,
            target,
            observed_at: '2026-11-30T00:05:00Z',
            gpus: [],
            history: [],
        });
        client.setQueryData(['active-remote-gpu-telemetry', 'colab:m-s-hard1'], {
            data: basePayload(colabTarget({ pricing: {} })),
        });
        client.setQueryData(['active-remote-gpu-telemetry', 'vast:99'], {
            data: basePayload({
                ...colabTarget(),
                id: 'vast:99',
                provider: 'vast',
                provider_instance_id: '99',
                pricing: {},
            }),
        });

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await act(async () => {
                root.render(<QueryClientProvider client={client}><RemoteGpuTelemetry executionTargetId="colab:m-s-hard1" /></QueryClientProvider>);
                await flush();
            });
            expect(container.textContent).toContain('Billed in Colab CCU');
            expect(container.textContent).not.toContain('Rate unavailable');

            await act(async () => {
                root.render(<QueryClientProvider client={client}><RemoteGpuTelemetry executionTargetId="vast:99" /></QueryClientProvider>);
                await flush();
            });
            expect(container.textContent).toContain('Rate unavailable');
            expect(container.textContent).not.toContain('Billed in Colab CCU');
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('useLiveGpuCatalog keeps remote telemetry fresh at 25s and marks stale at 35s', async () => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date('2026-11-30T12:00:00Z'));
        window.history.replaceState({}, '', '/submit');
        window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, 'colab:m-s-hard1');

        const observedAge = (ageMs: number): RemoteGpuTelemetryPayload => ({
            source: 'active_vast',
            provider: 'colab',
            available: true,
            target: colabTarget(),
            observed_at: new Date(Date.now() - ageMs).toISOString(),
            gpus: [{
                id: 'colab:m-s-hard1:gpu:0',
                execution_target_id: 'colab:m-s-hard1',
                index: 0,
                uuid: 'GPU-l4',
                name: 'NVIDIA L4',
                utilization: 10,
                memory_used_mb: 1024,
                memory_total_mb: 23034,
                temperature: 45,
                power_draw_w: 50,
                controls: { fan: false, power: false },
            }],
        });

        const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
        client.setQueryData(['active-remote-gpu-telemetry', 'colab:m-s-hard1'], { data: observedAge(25_000) });
        client.setQueryData(['system'], { data: { gpus: [] } });

        let latestCatalog: ReturnType<typeof useLiveGpuCatalog> | null = null;
        function Probe() {
            latestCatalog = useLiveGpuCatalog({ enabled: true, requireFresh: true, followExecutionTarget: true });
            return <span>{latestCatalog.isStale ? 'stale' : 'fresh'}</span>;
        }

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await act(async () => {
                root.render(<QueryClientProvider client={client}><Probe /></QueryClientProvider>);
                await vi.advanceTimersByTimeAsync(10);
            });
            expect(latestCatalog?.isStale).toBe(false);
            expect(latestCatalog?.telemetryRefusal).toBeNull();
            expect(latestCatalog?.gpuOptions).toHaveLength(1);

            await act(async () => {
                client.setQueryData(['active-remote-gpu-telemetry', 'colab:m-s-hard1'], { data: observedAge(35_000) });
                await vi.advanceTimersByTimeAsync(10);
            });
            expect(latestCatalog?.isStale).toBe(true);
            expect(latestCatalog?.telemetryRefusal).toContain('stale or unavailable');
            expect(latestCatalog?.gpuOptions).toHaveLength(0);
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('configures 600s /api proxy timeouts in vite.config.ts and denies /api/execution-targets in tailnet-production-proxy.conf', () => {
        const frontendRoot = path.resolve(__dirname, '../..');
        const repoRoot = path.resolve(frontendRoot, '../..');
        const viteConfig = readFileSync(path.join(frontendRoot, 'vite.config.ts'), 'utf8');
        const apiProxyBlock = viteConfig.split("'/api': {", 2)[1]?.split('}', 2)[0] ?? '';
        expect(apiProxyBlock).toContain('timeout: 600_000');
        expect(apiProxyBlock).toContain('proxyTimeout: 600_000');

        const tailnetConf = readFileSync(path.join(repoRoot, 'docker/tailnet-production-proxy.conf'), 'utf8');
        const exactDeny = tailnetConf.split('location = /api/execution-targets {', 2)[1]?.split('}', 2)[0] ?? '';
        const prefixDeny = tailnetConf.split('location ^~ /api/execution-targets/ {', 2)[1]?.split('}', 2)[0] ?? '';
        expect(exactDeny).toContain('return 403;');
        expect(exactDeny).not.toContain('proxy_pass');
        expect(prefixDeny).toContain('return 403;');
        expect(prefixDeny).not.toContain('proxy_pass');
        expect(tailnetConf).toContain('location = /api/ont/devices/reconnect {');
    });
});
