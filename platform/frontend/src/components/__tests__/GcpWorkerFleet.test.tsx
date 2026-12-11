import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import type { AxiosAdapter, InternalAxiosRequestConfig } from 'axios';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { GcpWorkerFleet } from '../GcpWorkerFleet';
import { DashboardTelemetry } from '../dashboard/DashboardTelemetry';
import { ExecutionTargetPicker } from '../ExecutionTargetPicker';
import { InfraLiveTelemetry } from '../InfraLiveTelemetry';
import { JobQueuePanel } from '../JobQueuePanel';
import { RemoteGpuTelemetry } from '../RemoteGpuTelemetry';
import {
    api,
    EXECUTION_TARGET_STORAGE_KEY,
    fetchExecutionTargets,
    formatProviderLabel,
    inferExecutionTargetProvider,
    validateGcpCreateInput,
    type ExecutionTarget,
    type GcpProviderConfigStatus,
    type RemoteGpuTelemetry as RemoteGpuTelemetryPayload,
} from '../../lib/api';

const makeResponse = (data: unknown, config: InternalAxiosRequestConfig, status = 200) => ({
    data,
    status,
    statusText: status === 201 ? 'Created' : status === 202 ? 'Accepted' : 'OK',
    headers: {},
    config,
});

const defaultAdapter = api.defaults.adapter;

const sampleGcpConfig = (overrides: Partial<GcpProviderConfigStatus> = {}): GcpProviderConfigStatus => ({
    configured: true,
    available: true,
    project: 'example-bms-project',
    auth_mode: 'adc_user',
    default_zones: ['us-central1-b', 'us-central1-c', 'us-central1-f'],
    default_g2_zones: ['us-central1-a', 'us-central1-b', 'us-central1-c'],
    all_us_g4_zones: ['us-central1-b', 'us-central1-c', 'us-central1-f', 'us-south1-a', 'us-east5-a'],
    all_us_g2_zones: ['us-central1-a', 'us-central1-b', 'us-central1-c', 'us-east5-a'],
    ssh_user: 'bmsworker',
    image_uri: 'projects/deeplearning-platform-release/global/images/family/common-cu129-ubuntu-2404-nvidia-580',
    quotas: {
        quotas_available: true,
        gpus_all_regions: 2,
        rtx_pro_6000_preemptible: { 'us-central1': 1, 'us-south1': 1, 'us-east5': 1 },
        rtx_pro_6000_standard: { 'us-central1': 0, 'us-south1': 0, 'us-east5': 0 },
        l4_preemptible: { 'us-central1': 1, 'us-east5': 1 },
        l4_standard: { 'us-central1': 1, 'us-east5': 1 },
        hyperdisk_balanced_gb: { 'us-central1': 500, 'us-south1': 500, 'us-east5': 500 },
        local_ssd_g4_gb: { 'us-central1': -1, 'us-south1': -1, 'us-east5': -1 },
        local_ssd_g2_gb: { 'us-central1': -1, 'us-east5': -1 },
        provisioning_availability: {
            g4: { SPOT: true, FLEX_START: true, STANDARD: false },
            g2: { SPOT: true, FLEX_START: true, STANDARD: true },
        },
        notice: null,
    },
    presets: [
        {
            machine_type: 'g4-standard-48',
            label: 'G4 · 1× RTX PRO 6000 (96 GB)',
            family: 'g4',
            gpu_name: 'NVIDIA RTX PRO 6000 Blackwell',
            gpu_count: 1,
            gpu_vram_mb: 98304,
            vcpus: 48,
            memory_gb: 180,
            disk_type: 'hyperdisk-balanced',
            fractional: false,
            max_local_ssds: 4,
            candidate_zones: ['us-central1-b', 'us-central1-c', 'us-central1-f', 'us-south1-a'],
            estimated_hourly_usd: { SPOT: 1.738, FLEX_START: 2.25, STANDARD: 4.5 },
            advisory: null,
        },
        {
            machine_type: 'g4-standard-24',
            label: 'G4 · 0.5× RTX PRO 6000 (48 GB)',
            family: 'g4',
            gpu_name: 'NVIDIA RTX PRO 6000 Blackwell',
            gpu_count: 1,
            gpu_vram_mb: 49152,
            vcpus: 24,
            memory_gb: 90,
            disk_type: 'hyperdisk-balanced',
            fractional: true,
            max_local_ssds: 2,
            candidate_zones: ['us-central1-b'],
            estimated_hourly_usd: { SPOT: 0.999, FLEX_START: 1.294, STANDARD: 2.588 },
            advisory: 'Fractional G4 requires -grid-gcp vGPU guest driver in supported zones (e.g. us-central1-b).',
        },
        {
            machine_type: 'g2-standard-8',
            label: 'G2 · 1× L4 (24 GB)',
            family: 'g2',
            gpu_name: 'NVIDIA L4',
            gpu_count: 1,
            gpu_vram_mb: 24576,
            vcpus: 8,
            memory_gb: 32,
            disk_type: 'pd-balanced',
            fractional: false,
            max_local_ssds: 1,
            candidate_zones: ['us-central1-a', 'us-central1-b', 'us-central1-c'],
            estimated_hourly_usd: { SPOT: 0.511, FLEX_START: 0.854, STANDARD: 0.854 },
            advisory: 'G2 Flex-start bills at standard on-demand rates (no DWS discount).',
        },
    ],
    message: 'GCP Compute Engine configured',
    ...overrides,
});

const gcpTarget = (overrides: Partial<ExecutionTarget> = {}): ExecutionTarget => ({
    id: 'gcp:us-central1-b:bms-g4-1',
    provider: 'gcp',
    provider_instance_id: 'us-central1-b:bms-g4-1',
    name: 'bms-g4-1',
    state: 'ready',
    active: true,
    host: '203.0.113.20',
    port: 22,
    username: 'bmsworker',
    remote_root: '/opt/biomodstack',
    host_key_sha256: 'c'.repeat(64),
    capabilities: {
        gpu_count: 1,
        gpu_name: 'NVIDIA RTX PRO 6000 Blackwell',
        gpu_vram_mb: 98304,
        zone: 'us-central1-b',
        machine_type: 'g4-standard-48',
        provisioning_model: 'SPOT',
        gcp_status: 'RUNNING',
        preempted: false,
        rate_source: 'estimate',
        disk_size_gb: 200,
        gcp_instance_id: '1234567890123456789',
        container_backend: 'apptainer',
    },
    pricing: { hourly_rate: 1.738, provider_started_at: '2026-12-06T00:00:00Z' },
    last_error: null,
    last_seen_at: '2026-12-06T00:05:00Z',
    activated_at: '2026-12-06T00:01:00Z',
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
    last_seen_at: '2026-12-06T00:00:00Z',
    activated_at: '2026-12-06T00:00:00Z',
    ...overrides,
});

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
    capabilities: { gpu_count: 1, gpu_name: 'A100', accelerator: 'A100' },
    pricing: {},
    last_error: null,
    last_seen_at: '2026-12-06T00:00:00Z',
    activated_at: '2026-12-06T00:00:00Z',
    ...overrides,
});

const flush = (ms = 20) => new Promise((resolve) => setTimeout(resolve, ms));

async function renderAndFlush(
    root: ReturnType<typeof createRoot>,
    node: Parameters<ReturnType<typeof createRoot>['render']>[0],
): Promise<void> {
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

function GcpFleetHarness() {
    const query = useQuery({
        queryKey: ['execution-targets'],
        queryFn: fetchExecutionTargets,
        retry: false,
    });
    return <GcpWorkerFleet executionTargetsQuery={query} />;
}

describe('GcpWorkerFleet', () => {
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

    it('infers and formats gcp provider labels cleanly', () => {
        expect(inferExecutionTargetProvider({ provider: 'gcp', id: 'gcp:us-central1-b:vm1' })).toBe('gcp');
        expect(inferExecutionTargetProvider({ id: 'gcp:us-central1-b:vm1' })).toBe('gcp');
        expect(inferExecutionTargetProvider(null, 'gcp')).toBe('gcp');
        expect(formatProviderLabel('gcp')).toBe('GCP');
    });

    it('starts collapsed to avoid dashboard clutter, toggles Show GCP drawer, and exposes presets, quotas, region picker, workload advisor, and cost estimator in the Create VM modal', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const adapter: AxiosAdapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/gcp/config') {
                return makeResponse(sampleGcpConfig(), config);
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
            await renderAndFlush(root, <QueryClientProvider client={client}><GcpFleetHarness /></QueryClientProvider>);
            expect(container.querySelector('[data-bms-gcp-worker-fleet="true"]')).not.toBeNull();
            expect(container.querySelector('[data-bms-worker-fleet]')).toBeNull();
            // Collapsed by default: only header bar + status pill + VM count, zero preset wall / quota box / empty state.
            expect(container.textContent).toContain('GCP Compute Engine');
            expect(container.textContent).toContain('0 VMs');
            expect(container.querySelector('#bms-gcp-workers-panel')).toBeNull();
            expect(container.querySelector('[role="dialog"]')).toBeNull();
            expect(container.querySelector('[aria-label="GCP machine presets"]')).toBeNull();
            expect(container.textContent).not.toContain('Attach worker');

            // Expand Show GCP drawer to inspect project/auth, clean 4-tile quota cards, and quick-launch role CTAs.
            const showBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Show GCP')!;
            await act(async () => { showBtn.click(); });
            expect(container.querySelector('#bms-gcp-workers-panel')).not.toBeNull();
            expect(container.textContent).toContain('example-bms-project');
            expect(container.textContent).toContain('adc_user');
            expect(container.textContent).toContain('Global GPU Cap');
            expect(container.textContent).toContain('G4 Blackwell');
            expect(container.textContent).toContain('Spot/Flex: 1/reg');
            expect(container.textContent).toContain('Hyperdisk: 500 GB');
            expect(container.textContent).toContain('Launch Compute Worker');
            expect(container.textContent).toContain('Launch MSA Server');

            // Clicking Launch MSA Server opens the Create VM modal pre-selected to MSA Server mode.
            const launchMsaBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.includes('Launch MSA Server'))!;
            await act(async () => { launchMsaBtn.click(); });
            expect(container.querySelector('[role="dialog"] [aria-label="GCP instance role"] button[aria-pressed="true"]')?.textContent).toContain('MSA Server');
            await act(async () => { window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })); });
            expect(container.querySelector('[role="dialog"]')).toBeNull();

            // Collapse again cleanly.
            const hideBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Hide GCP')!;
            await act(async () => { hideBtn.click(); });
            expect(container.querySelector('#bms-gcp-workers-panel')).toBeNull();

            // Open Create GCP VM modal dialog: presets, quotas, workload advisor, region->zone filtering, and cost estimator live inside the popup.
            const createBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Create GCP VM')!;
            await act(async () => { createBtn.click(); });
            const dialog = container.querySelector('[role="dialog"]')!;
            expect(dialog).not.toBeNull();
            expect(dialog.textContent).toContain('G4 · 1× RTX PRO 6000 (96 GB)');
            expect(dialog.textContent).toContain('Fractional G4 requires -grid-gcp vGPU guest driver');
            expect(dialog.textContent).toContain('G2 Flex-start bills at standard on-demand rates');
            expect(dialog.querySelector('[aria-label="GCP cost and quota estimate"]')?.textContent).toContain('Estimated cost');

            // G4 Standard has 0 quota and must be disabled on G4 presets; G2 Standard has quota and stays enabled.
            const presetCards = [...dialog.querySelectorAll('[aria-label="GCP machine presets"] > div')];
            expect(presetCards).toHaveLength(3);
            const g4StandardBtn = [...presetCards[0].querySelectorAll('button')].find((b) => b.textContent?.includes('Standard'))!;
            const g4SpotBtn = [...presetCards[0].querySelectorAll('button')].find((b) => b.textContent?.includes('Spot'))!;
            const g2StandardBtn = [...presetCards[2].querySelectorAll('button')].find((b) => b.textContent?.includes('Standard'))!;
            expect(g4StandardBtn.disabled).toBe(true);
            expect(g4StandardBtn.textContent).toContain('0 quota');
            expect(g4SpotBtn.disabled).toBe(false);
            expect(g4SpotBtn.textContent).toContain('est. $1.738/hr');
            expect(g2StandardBtn.disabled).toBe(false);

            // Region scope -> single region filters Zone dropdown (defaulting to auto) and updates regional quota headroom.
            const scopeSelect = dialog.querySelector<HTMLSelectElement>('select[aria-label="GCP region scope"]')!;
            const zoneSelect = dialog.querySelector<HTMLSelectElement>('select[aria-label="GCP zone"]')!;
            expect(scopeSelect.value).toBe('all_us');
            await act(async () => { setSelectValue(scopeSelect, 'single_region'); });
            const regionSelect = dialog.querySelector<HTMLSelectElement>('select[aria-label="GCP region"]')!;
            expect([...regionSelect.options].some((o) => o.value === 'us-south1' && o.textContent?.includes('Dallas'))).toBe(true);
            await act(async () => { setSelectValue(regionSelect, 'us-south1'); });
            expect([...zoneSelect.options].map((o) => o.value)).toEqual(['auto', 'us-south1-a']);
            expect(zoneSelect.value).toBe('auto');
            expect(dialog.querySelector('[aria-label="GCP cost and quota estimate"]')?.textContent).toContain('Quota headroom (us-south1)');
            expect(dialog.querySelector('[aria-label="GCP cost and quota estimate"]')?.textContent).toContain('Unlimited');

            // Workload advisor sets recommended machine, provisioning model, and disk size.
            const mdAdvisorBtn = [...dialog.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'MD / Long Trajectories')!;
            await act(async () => { mdAdvisorBtn.click(); });
            expect(dialog.querySelector<HTMLSelectElement>('select[aria-label="GCP provisioning model"]')!.value).toBe('FLEX_START');
            expect(dialog.querySelector<HTMLInputElement>('input[aria-label="Flex-start max run duration (seconds)"]')!.value).toBe('28800');
            expect(dialog.textContent).toContain('Best match');

            const budgetAdvisorBtn = [...dialog.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Budget / Light Inference')!;
            await act(async () => { budgetAdvisorBtn.click(); });
            expect(dialog.querySelector<HTMLSelectElement>('select[aria-label="GCP machine type"]')!.value).toBe('g2-standard-8');
            expect(dialog.querySelector<HTMLInputElement>('input[aria-label="GCP boot disk size (GB)"]')!.value).toBe('120');

            // Preset filter pill filters visible cards cleanly.
            const g2FilterBtn = [...dialog.querySelectorAll<HTMLButtonElement>('[aria-label="Filter GCP presets"] button')].find((b) => b.textContent?.trim() === 'G2 L4')!;
            await act(async () => { g2FilterBtn.click(); });
            expect(dialog.querySelectorAll('[aria-label="GCP machine presets"] > div')).toHaveLength(1);

            // Escape closes the modal cleanly.
            await act(async () => { window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })); });
            expect(container.querySelector('[role="dialog"]')).toBeNull();
            expect(container.querySelector('[role="alert"]')).toBeNull();
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('degrades gracefully when quotas_available is false, config endpoint errors, or config returns [] / {} with zero role=alert', async () => {
        for (const mode of ['quotas_unavailable', 'config_error', 'empty_array', 'empty_object'] as const) {
            const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
            api.defaults.adapter = async (config) => {
                if (config.method === 'get' && config.url === '/api/execution-targets') {
                    return makeResponse([], config);
                }
                if (config.method === 'get' && config.url === '/api/execution-targets/providers/gcp/config') {
                    if (mode === 'config_error') throw new Error('offline test dependency');
                    if (mode === 'empty_array') return makeResponse([], config);
                    if (mode === 'empty_object') return makeResponse({}, config);
                    return makeResponse(sampleGcpConfig({
                        quotas: {
                            quotas_available: false,
                            gpus_all_regions: null,
                            rtx_pro_6000_preemptible: {},
                            rtx_pro_6000_standard: {},
                            l4_preemptible: {},
                            l4_standard: {},
                            hyperdisk_balanced_gb: {},
                            provisioning_availability: {},
                            notice: 'Cloud Quotas API returned 403; VM refresh and creation remain available.',
                        },
                    }), config);
                }
                throw new Error(`Unexpected request: ${config.method} ${config.url}`);
            };

            const container = document.createElement('div');
            document.body.appendChild(container);
            const root = createRoot(container);
            try {
                await renderAndFlush(root, <QueryClientProvider client={client}><GcpFleetHarness /></QueryClientProvider>);
                expect(container.querySelector('[role="alert"]')).toBeNull();
                if (mode === 'quotas_unavailable') {
                    await act(async () => {
                        [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Create GCP VM')!.click();
                    });
                    expect(container.querySelector('[role="alert"]')).toBeNull();
                    expect(container.textContent).toContain('Cloud Quotas API returned 403');
                    // Preset Standard button must NOT be disabled when quotas_available is false.
                    const g4Card = container.querySelector('[aria-label="GCP machine presets"] > div')!;
                    const g4StandardBtn = [...g4Card.querySelectorAll('button')].find((b) => b.textContent?.includes('Standard'))!;
                    expect(g4StandardBtn.disabled).toBe(false);
                } else {
                    expect(container.textContent).toContain('GCP status unavailable');
                }
            } finally {
                await act(async () => root.unmount());
                client.clear();
                container.remove();
            }
        }
    });

    it('gates Create GCP VM behind explicit two-step confirmation with zone, disk, Flex-start duration, and custom name', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const createPayloads: unknown[] = [];
        let configFetches = 0;
        let targetFetches = 0;
        const adapter: AxiosAdapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/gcp/config') {
                configFetches += 1;
                return makeResponse(sampleGcpConfig(), config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                targetFetches += 1;
                return makeResponse([], config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/gcp/instances') {
                createPayloads.push(JSON.parse(String(config.data)));
                return makeResponse(gcpTarget({
                    id: 'gcp:us-central1-b:my-flex-vm',
                    provider_instance_id: 'us-central1-b:my-flex-vm',
                    name: 'my-flex-vm',
                    active: false,
                    state: 'discovered',
                    capabilities: {
                        ...gcpTarget().capabilities,
                        provisioning_model: 'FLEX_START',
                        gcp_status: 'PROVISIONING',
                        disk_size_gb: 300,
                    },
                }), config, 201);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };
        api.defaults.adapter = adapter;

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><GcpFleetHarness /></QueryClientProvider>);
            const initialConfigFetches = configFetches;
            const initialTargetFetches = targetFetches;

            const toggleBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Create GCP VM')!;
            await act(async () => { toggleBtn.click(); });

            const machineSelect = container.querySelector<HTMLSelectElement>('select[aria-label="GCP machine type"]')!;
            const modelSelect = container.querySelector<HTMLSelectElement>('select[aria-label="GCP provisioning model"]')!;
            const termSelect = container.querySelector<HTMLSelectElement>('select[aria-label="GCP termination action"]')!;
            const zoneSelect = container.querySelector<HTMLSelectElement>('select[aria-label="GCP zone"]')!;
            const diskInput = container.querySelector<HTMLInputElement>('input[aria-label="GCP boot disk size (GB)"]')!;
            const nameInput = container.querySelector<HTMLInputElement>('input[aria-label="GCP VM name"]')!;

            expect(machineSelect.value).toBe('g4-standard-48');
            expect(modelSelect.value).toBe('SPOT');
            expect(termSelect.value).toBe('DELETE');
            expect(zoneSelect.value).toBe('auto');
            expect(diskInput.value).toBe('200');
            expect(container.textContent).toContain('3,000 IOPS / 140 MiB/s');

            // G4 Standard option is disabled when quota is 0.
            const stdOption = [...modelSelect.options].find((o) => o.value === 'STANDARD')!;
            expect(stdOption.disabled).toBe(true);

            // Switch to FLEX_START: request_valid_for is locked to 0 when zone === 'auto'.
            await act(async () => { setSelectValue(modelSelect, 'FLEX_START'); });
            const maxRunInput = container.querySelector<HTMLInputElement>('input[aria-label="Flex-start max run duration (seconds)"]')!;
            const reqValidInput = container.querySelector<HTMLInputElement>('input[aria-label="Flex-start request valid for (seconds)"]')!;
            expect(maxRunInput.value).toBe('14400');
            expect(reqValidInput.disabled).toBe(true);
            expect(reqValidInput.value).toBe('0');

            // Switch to explicit single zone: request_valid_for becomes editable and validates 0 or 90..7200.
            await act(async () => {
                setSelectValue(zoneSelect, 'us-central1-b');
                setSelectValue(termSelect, 'STOP');
                setInputValue(diskInput, '300');
                setInputValue(maxRunInput, '28800');
                setInputValue(nameInput, 'my-flex-vm');
            });
            expect(reqValidInput.disabled).toBe(false);
            await act(async () => { setInputValue(reqValidInput, '45'); });

            const reviewBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Review & create VM')!;
            await act(async () => { reviewBtn.click(); await flush(); });
            expect(createPayloads).toEqual([]);
            expect(container.querySelector('[role="alert"]')?.textContent).toContain('0 or an integer between 90 and 7200');

            await act(async () => { setInputValue(reqValidInput, '300'); });
            await act(async () => { reviewBtn.click(); await flush(); });
            expect(createPayloads).toEqual([]);
            expect(container.querySelector('[aria-label="Confirm GCP VM creation"]')).not.toBeNull();

            const confirmBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm create')!;
            await act(async () => { confirmBtn.click(); await flush(40); });

            expect(createPayloads).toEqual([{
                machine_type: 'g4-standard-48',
                provisioning_model: 'FLEX_START',
                termination_action: 'STOP',
                zone: 'us-central1-b',
                role: 'compute_worker',
                boot_disk_gb: 300,
                max_run_duration_seconds: 28800,
                request_valid_for_seconds: 300,
                name: 'my-flex-vm',
                confirm: true,
            }]);
            expect(container.textContent).toContain('GCP VM created: my-flex-vm');
            expect(container.textContent).toContain('Attach worker');
            expect(configFetches).toBeGreaterThan(initialConfigFetches);
            expect(targetFetches).toBeGreaterThan(initialTargetFetches);
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('disables Attach on TERMINATED/PENDING/STAGING VMs, enables Attach on RUNNING VMs with provider gcp, and blocks double-clicks', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const targets: ExecutionTarget[] = [
            gcpTarget({
                id: 'gcp:us-central1-b:vm-terminated',
                provider_instance_id: 'us-central1-b:vm-terminated',
                name: 'vm-terminated',
                active: false,
                state: 'inactive',
                host: null,
                capabilities: { ...gcpTarget().capabilities, gcp_status: 'TERMINATED', preempted: true },
            }),
            gcpTarget({
                id: 'gcp:us-central1-b:vm-pending',
                provider_instance_id: 'us-central1-b:vm-pending',
                name: 'vm-pending',
                active: false,
                state: 'discovered',
                host: null,
                capabilities: { ...gcpTarget().capabilities, gcp_status: 'PENDING', provisioning_model: 'FLEX_START' },
            }),
            gcpTarget({
                id: 'gcp:us-central1-b:vm-staging',
                provider_instance_id: 'us-central1-b:vm-staging',
                name: 'vm-staging',
                active: false,
                state: 'discovered',
                host: '203.0.113.21',
                capabilities: { ...gcpTarget().capabilities, gcp_status: 'STAGING' },
            }),
            gcpTarget({
                id: 'gcp:us-central1-b:vm-running',
                provider_instance_id: 'us-central1-b:vm-running',
                name: 'vm-running',
                active: false,
                state: 'discovered',
                host: '203.0.113.22',
                username: 'bmsworker',
                remote_root: '/opt/biomodstack',
                capabilities: { ...gcpTarget().capabilities, gcp_status: 'RUNNING' },
            }),
        ];
        const activatePayloads: unknown[] = [];
        api.defaults.adapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/gcp/config') {
                return makeResponse(sampleGcpConfig(), config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return makeResponse(targets, config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/activate') {
                activatePayloads.push(JSON.parse(String(config.data)));
                return makeResponse({ ...targets[3], active: true, state: 'probing' }, config, 202);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><GcpFleetHarness /></QueryClientProvider>);
            expect(container.textContent).toContain('4 VMs');
            expect(container.querySelector('[aria-label="GCP workers"]')).toBeNull();
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Show GCP')!.click();
            });
            const cards = [...container.querySelectorAll('[aria-label="GCP workers"] > div')];
            expect(cards).toHaveLength(4);

            // TERMINATED shows Preempted badge and disabled Attach worker button + Start button.
            expect(cards[0].textContent).toContain('Preempted');
            expect(cards[0].textContent).toContain('TERMINATED');
            expect([...cards[0].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Attach worker')!.disabled).toBe(true);
            expect([...cards[0].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Start')).toBeTruthy();

            // PENDING and STAGING disable Attach worker.
            expect([...cards[1].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Attach worker')!.disabled).toBe(true);
            expect([...cards[2].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Attach worker')!.disabled).toBe(true);

            // RUNNING with host enables Attach worker, sends provider: 'gcp' + {username, remote_root} without host/port, and deduplicates double-clicks.
            const attachBtn = [...cards[3].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Attach worker')!;
            expect(attachBtn.disabled).toBe(false);
            await act(async () => {
                attachBtn.click();
                attachBtn.click();
                await flush(40);
            });
            expect(activatePayloads).toEqual([{
                provider: 'gcp',
                provider_instance_id: 'us-central1-b:vm-running',
                username: 'bmsworker',
                remote_root: '/opt/biomodstack',
            }]);
            expect(activatePayloads[0]).not.toHaveProperty('host');
            expect(activatePayloads[0]).not.toHaveProperty('port');
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('handles Discover, Start (ephemeral IP notice), Stop (409 -> Force stop), Delete (409 -> Force delete), Dismiss, and URL-encodes zone:name', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        let targets: ExecutionTarget[] = [
            gcpTarget({
                id: 'gcp:us-central1-b:bms-g4-stopped',
                provider_instance_id: 'us-central1-b:bms-g4-stopped',
                name: 'bms-g4-stopped',
                active: false,
                state: 'inactive',
                host: null,
                capabilities: { ...gcpTarget().capabilities, gcp_status: 'TERMINATED' },
            }),
            gcpTarget({
                id: 'gcp:us-central1-b:bms-g4-live',
                provider_instance_id: 'us-central1-b:bms-g4-live',
                name: 'bms-g4-live',
                active: true,
                state: 'ready',
                capabilities: { ...gcpTarget().capabilities, gcp_status: 'RUNNING' },
            }),
            gcpTarget({
                id: 'gcp:us-central1-b:bms-g4-gone',
                provider_instance_id: 'us-central1-b:bms-g4-gone',
                name: 'bms-g4-gone',
                active: false,
                state: 'inactive',
                can_remove_from_list: true,
                capabilities: { ...gcpTarget().capabilities, gcp_status: 'TERMINATED' },
            }),
        ];
        const calls: Array<{ url: string; body?: unknown }> = [];
        let targetChangeEvents = 0;
        const onTargetChange = () => { targetChangeEvents += 1; };
        window.addEventListener('bms:execution-target-change', onTargetChange);

        api.defaults.adapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/gcp/config') {
                return makeResponse(sampleGcpConfig(), config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return makeResponse(targets, config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/gcp/refresh') {
                calls.push({ url: config.url });
                return makeResponse({
                    provider: 'gcp',
                    available: true,
                    credential_configured: true,
                    message: '3 GCP VMs discovered',
                    instances: [],
                }, config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/gcp/instances/us-central1-b%3Abms-g4-stopped/start') {
                const body = JSON.parse(String(config.data));
                calls.push({ url: config.url, body });
                return makeResponse({
                    action: 'start',
                    ok: true,
                    instance_id: 'us-central1-b:bms-g4-stopped',
                    target_id: 'gcp:us-central1-b:bms-g4-stopped',
                    requires_reattach: true,
                    message: 'Start operation completed.',
                }, config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/gcp/instances/us-central1-b%3Abms-g4-live/stop') {
                const body = JSON.parse(String(config.data));
                calls.push({ url: config.url, body });
                if (!body.force) {
                    throw Object.assign(new Error('Request failed with status code 409'), {
                        response: { status: 409, data: { detail: 'Worker has unpulled remote results; retry with force=true' } },
                    });
                }
                return makeResponse({
                    action: 'stop',
                    ok: true,
                    instance_id: 'us-central1-b:bms-g4-live',
                    target_id: 'gcp:us-central1-b:bms-g4-live',
                    requires_reattach: false,
                    message: 'VM stopped; persistent disk remains billed.',
                }, config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/gcp/instances/us-central1-b%3Abms-g4-live/delete') {
                const body = JSON.parse(String(config.data));
                calls.push({ url: config.url, body });
                if (!body.force) {
                    throw Object.assign(new Error('Request failed with status code 409'), {
                        response: { status: 409, data: { detail: 'Cannot delete VM with unpulled remote results; confirm with force=true' } },
                    });
                }
                targets = targets.filter((t) => t.id !== 'gcp:us-central1-b:bms-g4-live');
                return makeResponse({
                    action: 'delete',
                    ok: true,
                    instance_id: 'us-central1-b:bms-g4-live',
                    target_id: 'gcp:us-central1-b:bms-g4-live',
                    requires_reattach: false,
                    message: 'VM deleted.',
                }, config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/gcp%3Aus-central1-b%3Abms-g4-gone/dismiss') {
                calls.push({ url: config.url });
                targets = targets.filter((t) => t.id !== 'gcp:us-central1-b:bms-g4-gone');
                return makeResponse(targets[0] ?? gcpTarget(), config);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><GcpFleetHarness /></QueryClientProvider>);

            // Discover GCP VMs
            const discoverBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Discover GCP VMs')!;
            await act(async () => { discoverBtn.click(); await flush(40); });
            expect(container.textContent).toContain('GCP discovery complete: 3 GCP VMs discovered');

            const getCards = () => [...container.querySelectorAll('[aria-label="GCP workers"] > div')];
            expect(getCards()).toHaveLength(3);

            // Absent VM (can_remove_from_list) hides GPU Partition / Start / Stop / Delete and shows Remove from list.
            const absentButtons = [...getCards()[2].querySelectorAll('button')].map((b) => b.textContent?.trim());
            expect(absentButtons).toEqual(['Remove from list']);

            // Start stopped VM -> inline confirm -> ephemeral IP notice
            await act(async () => {
                [...getCards()[0].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Start')!.click();
            });
            const startConfirm = container.querySelector('[aria-label="Confirm GCP VM start"]')!;
            expect(startConfirm.textContent).toContain('new ephemeral IP');
            await act(async () => {
                [...startConfirm.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm start')!.click();
                await flush(40);
            });
            expect(container.textContent).toContain('GCP VM started: us-central1-b:bms-g4-stopped');
            expect(container.textContent).toContain('new ephemeral IP');

            // Stop running VM -> inline confirm -> 409 -> Force stop + clear sessionStorage
            window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, 'gcp:us-central1-b:bms-g4-live');
            await act(async () => {
                [...getCards()[1].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Stop')!.click();
            });
            const stopConfirm = container.querySelector('[aria-label="Confirm GCP VM stop"]')!;
            expect(stopConfirm.textContent).toContain('persistent boot disk billing continues');
            await act(async () => {
                [...stopConfirm.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm stop')!.click();
                await flush(40);
            });
            expect(container.querySelector('[role="alert"]')?.textContent).toContain('Stop GCP VM failed: Worker has unpulled remote results');
            const forceStopBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Force stop')!;
            await act(async () => { forceStopBtn.click(); await flush(40); });
            expect(window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY)).toBeNull();
            expect(targetChangeEvents).toBe(1);
            expect(container.textContent).toContain('GCP VM stopped: us-central1-b:bms-g4-live');

            // Delete VM -> inline confirm -> 409 -> Force delete + clear sessionStorage
            window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, 'gcp:us-central1-b:bms-g4-live');
            await act(async () => {
                [...getCards()[1].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Delete')!.click();
            });
            const deleteConfirm = container.querySelector('[aria-label="Confirm GCP VM delete"]')!;
            expect(deleteConfirm.textContent).toContain('boot disk, and cached assets will be permanently destroyed');
            await act(async () => {
                [...deleteConfirm.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm delete')!.click();
                await flush(40);
            });
            expect(container.querySelector('[role="alert"]')?.textContent).toContain('Delete GCP VM failed');
            const forceDeleteBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Force delete')!;
            await act(async () => { forceDeleteBtn.click(); await flush(40); });
            expect(window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY)).toBeNull();
            expect(targetChangeEvents).toBe(2);
            expect(container.textContent).toContain('GCP VM deleted: us-central1-b:bms-g4-live');

            // Dismiss absent VM
            const removeBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Remove from list')!;
            await act(async () => { removeBtn.click(); await flush(40); });
            expect(container.textContent).not.toContain('bms-g4-gone');

            expect(calls).toEqual([
                { url: '/api/execution-targets/providers/gcp/refresh' },
                { url: '/api/execution-targets/providers/gcp/instances/us-central1-b%3Abms-g4-stopped/start', body: { confirm: true } },
                { url: '/api/execution-targets/providers/gcp/instances/us-central1-b%3Abms-g4-live/stop', body: { confirm: true } },
                { url: '/api/execution-targets/providers/gcp/instances/us-central1-b%3Abms-g4-live/stop', body: { confirm: true, force: true } },
                { url: '/api/execution-targets/providers/gcp/instances/us-central1-b%3Abms-g4-live/delete', body: { confirm: true } },
                { url: '/api/execution-targets/providers/gcp/instances/us-central1-b%3Abms-g4-live/delete', body: { confirm: true, force: true } },
                { url: '/api/execution-targets/gcp%3Aus-central1-b%3Abms-g4-gone/dismiss' },
            ]);
        } finally {
            window.removeEventListener('bms:execution-target-change', onTargetChange);
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('blocks Stop and Delete during active attach or preload and formats FastAPI 422 array errors', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const targets: ExecutionTarget[] = [
            gcpTarget({
                id: 'gcp:us-central1-b:vm-probing',
                provider_instance_id: 'us-central1-b:vm-probing',
                name: 'vm-probing',
                active: true,
                state: 'probing',
                setup: { phase: 'installing', message: 'Installing Apptainer' },
            }),
            gcpTarget({
                id: 'gcp:us-central1-b:vm-preloading',
                provider_instance_id: 'us-central1-b:vm-preloading',
                name: 'vm-preloading',
                active: true,
                state: 'ready',
                preload: {
                    artifact_summary: { total_count: 4, verified_count: 1, total_bytes: 4000, verified_bytes: 1000 },
                    cached_artifact_count: 1,
                    operation_id: 'op-gcp-1',
                    source_revision: 'a'.repeat(40),
                    source_tree: 'b'.repeat(40),
                    request_sha256: 'c'.repeat(64),
                    phase: 'transferring',
                    artifact: 'model.pt',
                    message: 'Downloading from Hugging Face',
                    started_at: '2026-12-06T00:00:00Z',
                    updated_at: '2026-12-06T00:01:00Z',
                },
            }),
        ];
        api.defaults.adapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/gcp/config') {
                return makeResponse(sampleGcpConfig(), config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return makeResponse(targets, config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/gcp/instances') {
                throw Object.assign(new Error('Request failed with status code 422'), {
                    response: {
                        status: 422,
                        data: { detail: [{ loc: ['body', 'boot_disk_gb'], msg: 'Input should be <= 450' }] },
                    },
                });
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><GcpFleetHarness /></QueryClientProvider>);
            expect(container.textContent).toContain('1 active · 2 VMs');
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Show GCP')!.click();
            });
            const cards = [...container.querySelectorAll('[aria-label="GCP workers"] > div')];
            expect(cards).toHaveLength(2);
            for (const card of cards) {
                expect([...card.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Stop')!.disabled).toBe(true);
                expect([...card.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Delete')!.disabled).toBe(true);
            }

            // Trigger 422 validation detail formatting on Create
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Create GCP VM')!.click();
            });
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Review & create VM')!.click();
            });
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm create')!.click();
                await flush(40);
            });
            expect(container.querySelector('[role="alert"]')?.textContent).toContain('boot_disk_gb: Input should be <= 450');
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('supports role switching between Compute Worker (workflow packs + auto disk) and MSA Server (g4-standard-48, FLEX_START, NVMe SSDs, VRAM warning)', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const createPayloads: unknown[] = [];
        api.defaults.adapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/gcp/config') {
                return makeResponse(sampleGcpConfig(), config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return makeResponse([], config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/gcp/instances') {
                const body = JSON.parse(String(config.data));
                createPayloads.push(body);
                return makeResponse(gcpTarget({ name: body.role === 'msa_server' ? 'bms-msa-1' : 'bms-cw-1', active: false, state: 'discovered' }), config, 201);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><GcpFleetHarness /></QueryClientProvider>);

            // 1. Compute Worker: toggle Structure Prediction (+120 GB) and De Novo Design (+100 GB) -> auto-sizes boot disk to 310 GB.
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Create GCP VM')!.click();
            });
            const dialog = container.querySelector('[role="dialog"]')!;
            const packsGroup = dialog.querySelector('[aria-label="Workflow packs to provision"]')!;
            const spLabel = [...packsGroup.querySelectorAll('label')].find((l) => l.textContent?.includes('Structure Prediction'))!;
            const dnLabel = [...packsGroup.querySelectorAll('label')].find((l) => l.textContent?.includes('De Novo Design'))!;
            await act(async () => {
                spLabel.querySelector('input')!.click();
                dnLabel.querySelector('input')!.click();
            });
            expect(dialog.querySelector<HTMLInputElement>('input[aria-label="GCP boot disk size (GB)"]')!.value).toBe('310');
            await act(async () => {
                [...dialog.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Review & create VM')!.click();
            });
            expect(dialog.querySelector('[aria-label="Confirm GCP VM creation"]')?.textContent).toContain('Structure Prediction, De Novo Design');
            await act(async () => {
                [...dialog.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm create')!.click();
                await flush(40);
            });
            expect(createPayloads[0]).toEqual({
                machine_type: 'g4-standard-48',
                provisioning_model: 'SPOT',
                termination_action: 'DELETE',
                zone: 'auto',
                role: 'compute_worker',
                workflow_packs: ['structure_prediction', 'de_novo_design'],
                boot_disk_gb: 310,
                name: null,
                confirm: true,
            });
            expect(container.querySelector('[role="alert"]')).toBeNull();

            // 2. MSA Server: auto-selects g4-standard-48, FLEX_START (28800s), 2 × 375 GiB NVMe, 200 GB boot disk; warns on <48 GB VRAM shapes.
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Create GCP VM')!.click();
            });
            const msaDialog = container.querySelector('[role="dialog"]')!;
            const roleGroup = msaDialog.querySelector('[aria-label="GCP instance role"]')!;
            const msaBtn = [...roleGroup.querySelectorAll('button')].find((b) => b.textContent?.includes('MSA Server'))!;
            await act(async () => { msaBtn.click(); });
            expect(msaDialog.querySelector<HTMLSelectElement>('select[aria-label="GCP machine type"]')!.value).toBe('g4-standard-48');
            expect(msaDialog.querySelector<HTMLSelectElement>('select[aria-label="GCP provisioning model"]')!.value).toBe('FLEX_START');
            expect(msaDialog.querySelector<HTMLInputElement>('input[aria-label="Flex-start max run duration (seconds)"]')!.value).toBe('28800');
            expect(msaDialog.querySelector<HTMLSelectElement>('select[aria-label="GCP Local NVMe SSDs"]')!.value).toBe('4');
            expect(msaDialog.querySelector<HTMLInputElement>('input[aria-label="GCP boot disk size (GB)"]')!.value).toBe('200');
            expect(msaDialog.textContent).toContain('Neurosnap remains the active BMS MSA provider');

            // Switch to 24 GB L4 -> warns on <48 GB VRAM and <750 GiB NVMe scratch with zero role=alert.
            await act(async () => {
                setSelectValue(msaDialog.querySelector<HTMLSelectElement>('select[aria-label="GCP machine type"]')!, 'g2-standard-8');
            });
            expect(msaDialog.querySelector('[aria-label="MSA Server guidance"]')?.textContent).toContain('24 GB VRAM; Full MSA (UniRef30 + EnvDB) uses ~44.2 GB VRAM');
            expect(msaDialog.querySelector('[aria-label="MSA Server guidance"]')?.textContent).toContain('< 750 GiB');
            expect(container.querySelector('[role="alert"]')).toBeNull();

            // Toggle Fast MSA (half-card g4-standard-24, 2 NVMe, no EnvDB) then back to Full MSA (default g4-standard-48, 4 NVMe, +EnvDB).
            const fastMsaBtn = [...msaDialog.querySelectorAll('button')].find((b) => b.textContent?.includes('Fast MSA (no EnvDB)'))!;
            const fullMsaBtn = [...msaDialog.querySelectorAll('button')].find((b) => b.textContent?.includes('Full MSA (default)'))!;
            expect(fastMsaBtn).toBeTruthy();
            expect(fullMsaBtn).toBeTruthy();
            await act(async () => { fastMsaBtn.click(); });
            expect(fastMsaBtn.getAttribute('aria-pressed')).toBe('true');
            expect(msaDialog.querySelector<HTMLSelectElement>('select[aria-label="GCP machine type"]')?.value).toBe('g4-standard-24');
            expect(msaDialog.querySelector<HTMLSelectElement>('select[aria-label="GCP Local NVMe SSDs"]')!.value).toBe('2');

            // Re-click MSA Server / Full MSA to restore default g4-standard-48 + 4 NVMe SSDs and submit.
            await act(async () => { msaBtn.click(); });
            expect(fullMsaBtn.getAttribute('aria-pressed')).toBe('true');
            await act(async () => {
                [...msaDialog.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Review & create VM')!.click();
            });
            expect(msaDialog.querySelector('[aria-label="Confirm GCP VM creation"]')?.textContent).toContain('Full MSA (+EnvDB)');
            expect(msaDialog.querySelector('[aria-label="Confirm GCP VM creation"]')?.textContent).toContain('4 × 375 GiB NVMe');
            await act(async () => {
                [...msaDialog.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm create')!.click();
                await flush(40);
            });
            expect(createPayloads[1]).toEqual({
                machine_type: 'g4-standard-48',
                provisioning_model: 'FLEX_START',
                termination_action: 'DELETE',
                zone: 'auto',
                role: 'msa_server',
                msa_server_profile: 'full',
                local_ssd_count: 4,
                boot_disk_gb: 200,
                max_run_duration_seconds: 28800,
                request_valid_for_seconds: 0,
                name: null,
                confirm: true,
            });
            expect(container.querySelector('[role="alert"]')).toBeNull();
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('supports single_region, custom multi_region chips, exact single zone override, and validates region/Local SSD constraints', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const createPayloads: unknown[] = [];
        api.defaults.adapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/gcp/config') {
                return makeResponse(sampleGcpConfig(), config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return makeResponse([], config);
            }
            if (config.method === 'post' && config.url === '/api/execution-targets/providers/gcp/instances') {
                createPayloads.push(JSON.parse(String(config.data)));
                return makeResponse(gcpTarget({ active: false, state: 'discovered' }), config, 201);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><GcpFleetHarness /></QueryClientProvider>);

            // 1. single_region (us-south1) with zone='auto' sends regions: ['us-south1'], zone: 'auto'.
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Create GCP VM')!.click();
            });
            let dialog = container.querySelector('[role="dialog"]')!;
            await act(async () => {
                setSelectValue(dialog.querySelector<HTMLSelectElement>('select[aria-label="GCP region scope"]')!, 'single_region');
            });
            await act(async () => {
                setSelectValue(dialog.querySelector<HTMLSelectElement>('select[aria-label="GCP region"]')!, 'us-south1');
            });
            expect(dialog.querySelector<HTMLSelectElement>('select[aria-label="GCP zone"]')!.value).toBe('auto');
            await act(async () => {
                [...dialog.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Review & create VM')!.click();
            });
            await act(async () => {
                [...dialog.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm create')!.click();
                await flush(40);
            });
            expect(createPayloads[0]).toMatchObject({ regions: ['us-south1'], zone: 'auto', role: 'compute_worker' });

            // 2. multi_region custom chips (us-central1 + us-east5) with zone='auto'.
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Create GCP VM')!.click();
            });
            dialog = container.querySelector('[role="dialog"]')!;
            await act(async () => {
                setSelectValue(dialog.querySelector<HTMLSelectElement>('select[aria-label="GCP region scope"]')!, 'multi_region');
            });
            const chips = dialog.querySelector('[aria-label="Custom GCP regions"]')!;
            const iowaChip = [...chips.querySelectorAll('button')].find((b) => b.textContent?.includes('us-central1'))!;
            const columbusChip = [...chips.querySelectorAll('button')].find((b) => b.textContent?.includes('us-east5'))!;
            await act(async () => {
                iowaChip.click();
                columbusChip.click();
            });
            expect(dialog.querySelector<HTMLSelectElement>('select[aria-label="GCP zone"]')!.value).toBe('auto');
            await act(async () => {
                [...dialog.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Review & create VM')!.click();
            });
            await act(async () => {
                [...dialog.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm create')!.click();
                await flush(40);
            });
            expect(createPayloads[1]).toMatchObject({ regions: ['us-central1', 'us-east5'], zone: 'auto' });

            // 3. Exact single zone override (us-central1-b) from all_us scope.
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Create GCP VM')!.click();
            });
            dialog = container.querySelector('[role="dialog"]')!;
            await act(async () => {
                setSelectValue(dialog.querySelector<HTMLSelectElement>('select[aria-label="GCP zone"]')!, 'us-central1-b');
            });
            await act(async () => {
                [...dialog.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Review & create VM')!.click();
            });
            await act(async () => {
                [...dialog.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Confirm create')!.click();
                await flush(40);
            });
            expect(createPayloads[2]).toMatchObject({ zone: 'us-central1-b' });
            expect(createPayloads[2]).not.toHaveProperty('regions');

            // 4. Direct validation edge cases for regions and Local SSD limits.
            expect(validateGcpCreateInput({
                machineType: 'g4-standard-48', family: 'g4', model: 'SPOT', modelAvail: true, termination: 'DELETE',
                zone: 'auto', regions: ['US_INVALID'], diskGb: '200', maxRun: '14400', reqValid: '0', name: '',
            }).ok).toBe(false);
            expect(validateGcpCreateInput({
                machineType: 'g4-standard-48', family: 'g4', model: 'SPOT', modelAvail: true, termination: 'DELETE',
                zone: 'us-south1-a', regions: ['us-central1'], diskGb: '200', maxRun: '14400', reqValid: '0', name: '',
            }).ok).toBe(false);
            expect(validateGcpCreateInput({
                machineType: 'g4-standard-6', family: 'g4', model: 'SPOT', modelAvail: true, termination: 'DELETE',
                zone: 'auto', localSsdCount: 1, maxLocalSsds: 0, diskGb: '200', maxRun: '14400', reqValid: '0', name: '',
            }).ok).toBe(false);
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('renders role, Local NVMe SSD, and intended packs on VM cards and lazily mounts IndependentProvisionPanel on ready Compute Workers', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const targets: ExecutionTarget[] = [
            gcpTarget({
                id: 'gcp:us-central1-b:bms-cw-1',
                provider_instance_id: 'us-central1-b:bms-cw-1',
                name: 'bms-cw-1',
                active: true,
                state: 'ready',
                capabilities: {
                    ...gcpTarget().capabilities,
                    worker_role: 'compute_worker',
                    intended_packs: ['structure_prediction', 'de_novo_design'],
                    local_ssd_count: 2,
                },
            }),
            gcpTarget({
                id: 'gcp:us-south1-a:bms-msa-1',
                provider_instance_id: 'us-south1-a:bms-msa-1',
                name: 'bms-msa-1',
                active: true,
                state: 'ready',
                capabilities: {
                    ...gcpTarget().capabilities,
                    zone: 'us-south1-a',
                    worker_role: 'msa_server',
                    msa_server_profile: 'fast',
                    msa_use_env: false,
                    local_ssd_count: 4,
                },
            }),
        ];
        let catalogFetches = 0;
        api.defaults.adapter = async (config) => {
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/gcp/config') {
                return makeResponse(sampleGcpConfig(), config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return makeResponse(targets, config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets/provision/catalog') {
                catalogFetches += 1;
                return makeResponse([
                    { kind: 'workflow_pack', workflow_id: 'structure_prediction', components: [{ model_id: 'boltz2', label: 'Boltz-2', selected_by_default: true }] },
                ], config);
            }
            if (config.method === 'get' && config.url === '/api/execution-targets/providers/huggingface') {
                return makeResponse({ configured: true, available: true, bucket: 'org/bms-assets', mode: 'hf_preferred', credential_configured: true, allow_publish: false, message: 'OK' }, config);
            }
            if (config.method === 'get' && config.url === '/api/models') {
                return makeResponse([], config);
            }
            if (config.method === 'get' && config.url === '/api/templates') {
                return makeResponse([], config);
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(root, <QueryClientProvider client={client}><GcpFleetHarness /></QueryClientProvider>);
            await act(async () => {
                [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Show GCP')!.click();
                await flush(30);
            });
            const cards = [...container.querySelectorAll('[aria-label="GCP workers"] > div')];
            expect(cards).toHaveLength(2);

            // Compute Worker card: role pill, Local SSD pill, intended packs line, and collapsed Provision toggle (zero catalog queries at rest).
            expect(cards[0].textContent).toContain('Compute Worker');
            expect(cards[0].textContent).toContain('2 × 375 GiB NVMe');
            expect(cards[0].textContent).toContain('Intended packs: Structure Prediction, De Novo Design');
            const provBtn = [...cards[0].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Provision')!;
            expect(provBtn).toBeDefined();
            expect(provBtn.getAttribute('aria-expanded')).toBe('false');
            expect(catalogFetches).toBe(0);
            expect(cards[0].querySelector('[aria-label="Independent worker provisioning"]')).toBeNull();

            // MSA Server card: MSA Server pill, 4 × 375 GiB NVMe pill, and NO Provision toggle.
            expect(cards[1].textContent).toContain('MSA Server');
            expect(cards[1].textContent).toContain('4 × 375 GiB NVMe');
            expect([...cards[1].querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Provision')).toBeUndefined();

            // Clicking Provision lazily mounts IndependentProvisionPanel and collapses cleanly on second click.
            await act(async () => { provBtn.click(); await flush(40); });
            expect(provBtn.getAttribute('aria-expanded')).toBe('true');
            expect(cards[0].querySelector('[aria-label="Independent worker provisioning"]')).not.toBeNull();
            expect(catalogFetches).toBeGreaterThan(0);
            expect(container.querySelector('[role="alert"]')).toBeNull();

            await act(async () => { provBtn.click(); });
            expect(provBtn.getAttribute('aria-expanded')).toBe('false');
            expect(cards[0].querySelector('[aria-label="Independent worker provisioning"]')).toBeNull();
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });
});

describe('GCP cross-surface parity', () => {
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

    it('renders GCP in ExecutionTargetPicker, JobQueuePanel, and RemoteGpuTelemetry (estimated rate and GCP fallback)', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
        const liveGcp = gcpTarget();
        const unpricedGcp = gcpTarget({
            id: 'gcp:us-central1-c:bms-g4-2',
            provider_instance_id: 'us-central1-c:bms-g4-2',
            name: 'bms-g4-2',
            pricing: {},
        });
        client.setQueryData(['execution-targets'], { data: [liveGcp, vastTarget(), colabTarget()] });
        client.setQueryData(['system'], {
            data: {
                gpus: [],
                gpu_error: null,
                cpu: { name: 'CPU', cores_physical: 4, cores_logical: 8, utilization: 0, per_core_utilization: [], frequency_current_mhz: 2000, frequency_max_mhz: 3000, temperature: null, power_watts: null },
                ram: { total_gb: 32, used_gb: 8, available_gb: 24, utilization: 25, swap_total_gb: 0, swap_used_gb: 0, swap_percent: 0 },
                timestamp: '2026-12-06T00:00:00Z',
                cpu_history: [],
                ram_history: [],
            },
        });
        client.setQueryData(['cancelledJobs'], { data: [] });
        client.setQueryData(['queue'], {
            data: [{
                id: 'job-gcp-1', name: 'GCP fold job', model_id: 'boltz2', mode: 'predict',
                queue_status: 'running', paused: false, priority: 0, vram_estimate_mb: 16000,
                live_vram_mb: null, assigned_gpu: null, pinned_gpu: null, display_gpu_ids: null,
                execution_target_id: liveGcp.id, remote_state: 'running',
                sequence_length: null, batch_id: null, batch_name: null, retry_count: 0, max_retries: 0,
                created_at: '2026-12-06T00:00:00Z', started_at: '2026-12-06T00:01:00Z',
                current_stage: null, stage_progress: null, scheduler_required_mb: null,
                scheduler_candidate_gpus: null, scheduler_ready: null, scheduler_blockers: null,
            }],
        });
        const telemetryFor = (target: ExecutionTarget): RemoteGpuTelemetryPayload => ({
            source: 'active_remote',
            provider: 'gcp',
            available: true,
            target,
            observed_at: '2026-12-06T00:05:00Z',
            gpus: [],
            history: [],
        });
        client.setQueryData(['active-remote-gpu-telemetry', liveGcp.id], { data: telemetryFor(liveGcp) });
        client.setQueryData(['active-remote-gpu-telemetry', unpricedGcp.id], { data: telemetryFor(unpricedGcp) });

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(
                root,
                <MemoryRouter>
                    <QueryClientProvider client={client}>
                        <ExecutionTargetPicker />
                        <JobQueuePanel />
                        <RemoteGpuTelemetry executionTargetId={liveGcp.id} />
                    </QueryClientProvider>
                </MemoryRouter>,
            );
            const pickerLabels = [...container.querySelectorAll('button')].map((b) => b.textContent?.trim() ?? '');
            expect(pickerLabels.some((label) => label.includes('GCP · bms-g4-1'))).toBe(true);
            expect(pickerLabels.some((label) => label.includes('Vast · Vast 4090'))).toBe(true);
            expect(pickerLabels.some((label) => label.includes('Colab · Colab A100'))).toBe(true);
            expect(container.textContent).toContain('GCP · running');
            expect(container.textContent).toContain('GCP instance us-central1-b:bms-g4-1');
            expect(container.textContent).toContain('est. $1.738/hr (Spot)');

            await renderAndFlush(
                root,
                <QueryClientProvider client={client}>
                    <RemoteGpuTelemetry executionTargetId={unpricedGcp.id} />
                </QueryClientProvider>,
            );
            expect(container.textContent).toContain('Billed by GCP');
            expect(container.textContent).not.toContain('Rate unavailable');
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('mounts GcpWorkerFleet cleanly alongside Vast and Colab in DashboardTelemetry and InfraLiveTelemetry', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
        const liveGcp = gcpTarget();
        const systemPayload = {
            gpus: [],
            gpu_error: null,
            cpu: { name: 'CPU', cores_physical: 4, cores_logical: 8, utilization: 0, per_core_utilization: [], frequency_current_mhz: 2000, frequency_max_mhz: 3000, temperature: null, power_watts: null },
            ram: { total_gb: 32, used_gb: 8, available_gb: 24, utilization: 25, swap_total_gb: 0, swap_used_gb: 0, swap_percent: 0 },
            timestamp: '2026-12-06T00:00:00Z',
            cpu_history: [],
            ram_history: [],
        };
        client.setQueryData(['execution-targets'], { data: [liveGcp] });
        client.setQueryData(['gcp-provider-config'], sampleGcpConfig());
        client.setQueryData(['system'], { data: systemPayload });
        client.setQueryData(['active-remote-gpu-telemetry', liveGcp.id], {
            data: {
                source: 'active_remote',
                provider: 'gcp',
                available: true,
                target: liveGcp,
                observed_at: '2026-12-06T00:05:00Z',
                gpus: [],
                history: [],
            },
        });
        api.defaults.adapter = async (config) => {
            if (config.url === '/api/gpu/status') return makeResponse(systemPayload, config);
            if (config.url === '/api/telemetry/chart-history') {
                return makeResponse({ generated_at_ms: Date.now(), next_cursor_ms: null, points: [] }, config);
            }
            if (config.url === '/api/execution-targets/providers/gcp/config') {
                return makeResponse(sampleGcpConfig(), config);
            }
            return makeResponse({}, config);
        };

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await renderAndFlush(
                root,
                <MemoryRouter>
                    <QueryClientProvider client={client}>
                        <DashboardTelemetry />
                    </QueryClientProvider>
                </MemoryRouter>,
            );
            expect(container.querySelector('[data-bms-worker-fleet="true"]')).not.toBeNull();
            expect(container.querySelector('[data-bms-colab-worker-fleet="true"]')).not.toBeNull();
            expect(container.querySelector('[data-bms-gcp-worker-fleet="true"]')).not.toBeNull();

            const gcpTab = [...container.querySelectorAll<HTMLButtonElement>('[role="tab"]')]
                .find((btn) => btn.textContent?.includes('GCP · bms-g4-1'))!;
            expect(gcpTab).toBeDefined();
            await act(async () => { gcpTab.click(); await flush(); });
            expect(container.querySelector('[aria-label="Remote preload and activity"]')).not.toBeNull();
            expect(container.querySelector('[data-bms-remote-telemetry="true"]')).not.toBeNull();

            // Standalone InfraLiveTelemetry mounts all 3 worker fleets and emits zero alerts even when provider config errors.
            const infraClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
            api.defaults.adapter = async (config) => {
                if (config.url === '/api/execution-targets') return makeResponse([liveGcp], config);
                if (config.url === '/api/gpu/status') return makeResponse(systemPayload, config);
                if (config.url === '/api/telemetry/chart-history') {
                    return makeResponse({ generated_at_ms: Date.now(), next_cursor_ms: null, points: [] }, config);
                }
                throw new Error('offline test dependency');
            };
            await renderAndFlush(
                root,
                <QueryClientProvider client={infraClient}>
                    <InfraLiveTelemetry variant="infra" />
                </QueryClientProvider>,
            );
            expect(container.querySelector('[data-bms-worker-fleet="true"]')).not.toBeNull();
            expect(container.querySelector('[data-bms-colab-worker-fleet="true"]')).not.toBeNull();
            expect(container.querySelector('[data-bms-gcp-worker-fleet="true"]')).not.toBeNull();
            expect(container.querySelector('[role="alert"]')).toBeNull();
            infraClient.clear();
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });
});
