import React, { act } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { OntLiveDevice } from '../../src/lib/api';

if (!('IS_REACT_ACT_ENVIRONMENT' in globalThis)) {
    Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', { configurable: true, value: true });
}

const mocks = vi.hoisted(() => ({
    fetchDevice: vi.fn(),
    fetchOptions: vi.fn(),
    createIntent: vi.fn(),
    startIntent: vi.fn(),
    fetchRuns: vi.fn(),
    fetchRunGeneration: vi.fn(),
    requestBarcodeBasecallHandoff: vi.fn(),
    listNativeProjectWorkspaces: vi.fn(),
}));

vi.mock('../../src/lib/api', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../src/lib/api')>();
    return {
        ...actual,
        fetchOntDeviceStatus: mocks.fetchDevice,
        fetchOntProtocolOptions: mocks.fetchOptions,
        fetchOntNotifications: vi.fn().mockResolvedValue({ data: { notifications: [], fake_or_demo_devices: false } }),
        createOntRunIntent: mocks.createIntent,
        startOntRunIntent: mocks.startIntent,
        fetchOntInstrumentRuns: mocks.fetchRuns,
        fetchOntInstrumentRunGeneration: mocks.fetchRunGeneration,
        fetchOntInstrumentRunLive: vi.fn().mockResolvedValue({ data: { run_id: 'run-1', status: 'completed', available: false } }),
        requestOntBarcodeBasecallHandoff: mocks.requestBarcodeBasecallHandoff,
        fetchMolBioNgsSummaries: vi.fn().mockResolvedValue({ items: [], next_cursor: null, total: 0 }),
        fetchOntFlowCellChecks: vi.fn().mockResolvedValue({ data: { position: 'MD-105428', checks: [], fake_or_demo_devices: false } }),
        fetchOntHardwareChecks: vi.fn().mockResolvedValue({ data: { hardware_checks: [], fake_or_demo_devices: false } }),
        fetchOntPositionMinknowRuns: vi.fn().mockResolvedValue({ data: { position: 'MD-105428', runs: [], fake_or_demo_devices: false } }),
    };
});

vi.mock('../../src/lib/nativeProjectWorkspace', () => ({ listNativeProjectWorkspaces: mocks.listNativeProjectWorkspaces }));

import { GlobalExperimentProvider } from '../../src/components/experiments/GlobalExperimentContext';
import { OntInstrumentPanel } from '../../src/components/ngs/OntInstrumentPanel';

const baseDevice: OntLiveDevice = {
    position: 'MD-105428', device_type: 'mk1d', device_id: 'MD-105428', is_simulated: false,
    state: 'READY', device_state: 'DEVICE_READY', running: false, available_for_run: true,
    protocol_state: 'PROTOCOL_IDLE', fake_or_demo_device: false,
    flow_cell: { present: true, flow_cell_id: 'FAX12345', product_code: 'FLO-MIN114', channel_count: 512, wells_per_channel: 4 },
};

const baseOptions = {
    data: {
        position: 'MD-105428', can_start: true, blockers: [], flow_cell_present: true, basecalling_enabled: true,
        available_kits: ['SQK-LSK114'], expansion_kit_catalog: [], output_subdirectories: [],
        kit_catalog: [{ id: 'SQK-LSK114', filters: ['DNA'], is_barcoding: false, expansion_kits: [] }],
        options: [{
            option_id: 'opt-1', option_receipt_id: 'rcpt-1', expires_at: '2026-12-31T00:00:00Z',
            protocol_label: 'DNA Sequencing R10.4.1', basecalling_enabled: true, output_policy_id: 'default',
            basecalling_choices: [{ quality: 'sup', default: true, default_min_qscore: 10, modified_bases: [] }],
        }],
    },
};

let container: HTMLDivElement;
let root: Root;
let client: QueryClient;

async function waitUntil(assertion: () => void, timeoutMs = 3000): Promise<void> {
    const deadline = Date.now() + timeoutMs;
    let lastError: unknown;
    while (Date.now() < deadline) {
        try { assertion(); return; } catch (error) { lastError = error; await act(async () => { await new Promise((r) => setTimeout(r, 20)); }); }
    }
    throw lastError;
}

function findButton(label: string | RegExp): HTMLButtonElement | undefined {
    return Array.from(container.querySelectorAll('button')).find((b) => {
        const t = b.textContent?.trim() ?? '';
        return typeof label === 'string' ? t === label : label.test(t);
    });
}

async function setInputValue(input: HTMLInputElement, value: string): Promise<void> {
    await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value);
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
    });
}

async function setSelectValue(select: HTMLSelectElement, value: string): Promise<void> {
    await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!.call(select, value);
        select.dispatchEvent(new Event('change', { bubbles: true }));
    });
}

function renderPanel(url: string, onAnalyzeExistingData = vi.fn()) {
    return (
        <QueryClientProvider client={client}>
            <MemoryRouter key={url} initialEntries={[url]}>
                <GlobalExperimentProvider>
                    <OntInstrumentPanel onAnalyzeExistingData={onAnalyzeExistingData} />
                </GlobalExperimentProvider>
            </MemoryRouter>
        </QueryClientProvider>
    );
}

beforeEach(() => {
    vi.clearAllMocks();
    mocks.fetchDevice.mockResolvedValue({ data: { implementation_status: 'configured', live_devices: [baseDevice], fake_or_demo_devices: false } });
    mocks.fetchOptions.mockResolvedValue(baseOptions);
    mocks.fetchRuns.mockResolvedValue([]);
    mocks.fetchRunGeneration.mockResolvedValue(null);
    mocks.createIntent.mockResolvedValue({ data: { id: 'run-standalone-1', status: 'created', observed_generation: 1 } });
    mocks.startIntent.mockResolvedValue({ data: { id: 'run-standalone-1', status: 'running', observed_generation: 1 } });
    mocks.listNativeProjectWorkspaces.mockResolvedValue([{ globalExperimentId: 'g1', domainExperimentId: 'domain-exp-1', label: 'Sequencing Exp' }]);

    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(['global-workspaces'], [{ id: 'proj-1', name: 'Demo Project' }]);
    client.setQueryData(['global-experiments', 'proj-1'], [{ id: 'g1', workspace_id: 'proj-1' }]);
    client.setQueryData(['molbio-ngs-project-domain-experiments', 'proj-1'], [{ project_id: 'proj-1', global_experiment_id: 'g1', domain_experiment_id: 'domain-exp-1' }]);
    client.setQueryData(['ngs-molbio-binding', 'proj-1', 'g1', 'domain-exp-1'], {});

    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
});

afterEach(async () => {
    vi.restoreAllMocks();
    await act(async () => root.unmount());
    client.clear();
    document.body.replaceChildren();
});

describe('ONT Instrument UX contracts', () => {
    it('starts a standalone sequencing run without Project/Experiment and toggles Run History scope', async () => {
        vi.spyOn(window, 'confirm').mockReturnValue(true);
        mocks.fetchRuns.mockResolvedValue([{ run_id: 'run-solo', position_id: 'MD-105428', status: 'completed', sample_id: 'solo_sample', observed_generation: 1, can_stop: false }]);
        await act(async () => root.render(renderPanel('/ngs?section=instrument')));
        await waitUntil(() => expect(findButton('Start sequencing')?.disabled).toBe(false));

        await setInputValue(container.querySelector<HTMLInputElement>('[aria-label="Sample / Run Name"]')!, 'plasmid_prep_01');
        await act(async () => findButton('Start sequencing')!.click());
        await waitUntil(() => expect(mocks.createIntent).toHaveBeenCalledTimes(1));
        expect(mocks.createIntent.mock.calls[0][1]).toMatchObject({ sample_id: 'plasmid_prep_01' });
        expect(mocks.createIntent.mock.calls[0][1]).not.toHaveProperty('experiment_group');
        expect(mocks.fetchRuns).toHaveBeenCalledWith(100, { offset: 0 });
    });

    it('renders host_agent_timeout diagnostics clearly and hands off completed runs to EPI2ME', async () => {
        mocks.fetchDevice.mockResolvedValue({ data: { implementation_status: 'host_agent_timeout', message: 'Host agent timed out after 10s.', live_devices: [], fake_or_demo_devices: false } });
        await act(async () => root.render(renderPanel('/ngs?section=instrument')));
        await waitUntil(() => expect(container.textContent).toContain('Host agent timed out after 10s.'));

        const onAnalyze = vi.fn();
        mocks.fetchDevice.mockResolvedValue({ data: { implementation_status: 'configured', live_devices: [baseDevice], fake_or_demo_devices: false } });
        mocks.fetchRuns.mockResolvedValue([{ run_id: 'run-done-7', position_id: 'MD-105428', status: 'completed', sample_id: 'ecoli_01', observed_generation: 2, can_stop: false }]);
        mocks.fetchRunGeneration.mockResolvedValue({
            run_id: 'run-done-7', position_id: 'MD-105428', status: 'completed', observed_generation: 2, sample_id: 'ecoli_01',
            experiment_group: null, created_at: '2026-12-07T01:00:00Z', observed_at: '2026-12-07T02:00:00Z',
            terminal_manifest_sha256: 'abc123', output_counts: { pod5: 4, fastq: 4, bam: 0 },
        });
        mocks.requestBarcodeBasecallHandoff.mockResolvedValue({ data: { pod5_dir: '/data/runs/run-done-7/pod5', barcode_kit: 'SQK-RBK114-24', sample_sheet: 'barcode01,ecoli_01' } });

        await act(async () => root.render(renderPanel('/ngs?section=instrument&t=2', onAnalyze)));
        await waitUntil(() => expect(container.textContent).toContain('1 run loaded'));
        const runSelect = Array.from(container.querySelectorAll('select')).find((s) => Array.from(s.options).some((o) => o.textContent?.includes('ecoli_01')))!;
        await setSelectValue(runSelect, Array.from(runSelect.options).find((o) => o.textContent?.includes('ecoli_01'))!.value);
        await waitUntil(() => expect(container.querySelector('[aria-label="Analyze run workflow"]')).not.toBeNull());
        await setSelectValue(container.querySelector<HTMLSelectElement>('[aria-label="Analyze run workflow"]')!, 'bacterialGenomes');
        await act(async () => findButton('Analyze run')!.click());
        await waitUntil(() => expect(onAnalyze).toHaveBeenCalledWith(expect.objectContaining({
            selectedWorkflow: 'bacterialGenomes', inputSource: 'pod5', pod5Dir: '/data/runs/run-done-7/pod5', barcodeKit: 'SQK-RBK114-24',
        })));
    });
});
