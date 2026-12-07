import React, { act } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { OntLiveDevice, OntProtocolSelectionParams } from '../../src/lib/api';

if (!('IS_REACT_ACT_ENVIRONMENT' in globalThis)) {
    Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', { configurable: true, value: true });
}

const ont = vi.hoisted(() => ({
    fetchDevice: vi.fn(),
    fetchOptions: vi.fn(),
    fetchNotifications: vi.fn(),
    markNotificationsRead: vi.fn(),
    requestPositionRefresh: vi.fn(),
    requestPositionReset: vi.fn(),
    setPositionTemperature: vi.fn(),
    setFlowCellIdentity: vi.fn(),
    incrementFlowCellWash: vi.fn(),
    addSimulatedDevice: vi.fn(),
    removeSimulatedDevice: vi.fn(),
    startFlowCellCheck: vi.fn(),
    fetchFlowCellChecks: vi.fn(),
    startHardwareCheck: vi.fn(),
    stopHardwareCheck: vi.fn(),
    fetchHardwareChecks: vi.fn(),
    fetchHardwareCheckReport: vi.fn(),
    fetchPositionMinknowRuns: vi.fn(),
    adoptPositionRun: vi.fn(),
    validateReference: vi.fn(),
    createIntent: vi.fn(),
    startIntent: vi.fn(),
    uploadFile: vi.fn(),
    fetchRuns: vi.fn(),
    fetchRunGeneration: vi.fn(),
    stopRun: vi.fn(),
    pauseRun: vi.fn(),
    resumeRun: vi.fn(),
    triggerRunMuxScan: vi.fn(),
    fetchRunUntil: vi.fn(),
    updateRunUntil: vi.fn(),
    fetchLive: vi.fn(),
    fetchRunReport: vi.fn(),
    fetchPositionActiveRunLive: vi.fn(),
    pausePositionActiveRun: vi.fn(),
    resumePositionActiveRun: vi.fn(),
    triggerPositionActiveRunMuxScan: vi.fn(),
    stopPositionActiveRun: vi.fn(),
    fetchPositionActiveRunUntil: vi.fn(),
    updatePositionActiveRunUntil: vi.fn(),
    fetchPositionMinknowRunReport: vi.fn(),
    requestMk1dReconnect: vi.fn(),
    requestBarcodeBasecallHandoff: vi.fn(),
    fetchPositionOutputDirectories: vi.fn(),
    setPositionReadsDirectory: vi.fn(),
    clearPositionHistory: vi.fn(),
    sendPositionLogNote: vi.fn(),
    dumpPositionState: vi.fn(),
    setPositionBiasVoltage: vi.fn(),
    setPositionSampleRate: vi.fn(),
    resetPositionDeviceSettings: vi.fn(),
    fetchPositionAnalysisState: vi.fn(),
    setPositionAnalysisState: vi.fn(),
    restartDeviceAdminService: vi.fn(),
}));

vi.mock('../../src/lib/api', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../src/lib/api')>();
    return {
        ...actual,
        fetchOntDeviceStatus: ont.fetchDevice,
        fetchOntProtocolOptions: ont.fetchOptions,
        fetchOntNotifications: ont.fetchNotifications,
        markOntNotificationsRead: ont.markNotificationsRead,
        requestOntPositionRefresh: ont.requestPositionRefresh,
        requestOntPositionReset: ont.requestPositionReset,
        setOntPositionTemperature: ont.setPositionTemperature,
        setOntFlowCellIdentity: ont.setFlowCellIdentity,
        incrementOntFlowCellWash: ont.incrementFlowCellWash,
        addOntSimulatedDevice: ont.addSimulatedDevice,
        removeOntSimulatedDevice: ont.removeSimulatedDevice,
        startOntFlowCellCheck: ont.startFlowCellCheck,
        fetchOntFlowCellChecks: ont.fetchFlowCellChecks,
        startOntHardwareCheck: ont.startHardwareCheck,
        stopOntHardwareCheck: ont.stopHardwareCheck,
        fetchOntHardwareChecks: ont.fetchHardwareChecks,
        fetchOntHardwareCheckReport: ont.fetchHardwareCheckReport,
        fetchOntPositionMinknowRuns: ont.fetchPositionMinknowRuns,
        adoptOntPositionRun: ont.adoptPositionRun,
        validateOntReference: ont.validateReference,
        createOntRunIntent: ont.createIntent,
        startOntRunIntent: ont.startIntent,
        uploadFile: ont.uploadFile,
        fetchOntInstrumentRuns: ont.fetchRuns,
        fetchOntInstrumentRunGeneration: ont.fetchRunGeneration,
        stopOntInstrumentRun: ont.stopRun,
        pauseOntInstrumentRun: ont.pauseRun,
        resumeOntInstrumentRun: ont.resumeRun,
        triggerOntRunMuxScan: ont.triggerRunMuxScan,
        fetchOntRunUntil: ont.fetchRunUntil,
        updateOntRunUntil: ont.updateRunUntil,
        fetchOntInstrumentRunLive: ont.fetchLive,
        fetchOntRunReport: ont.fetchRunReport,
        fetchOntPositionActiveRunLive: ont.fetchPositionActiveRunLive,
        pauseOntPositionActiveRun: ont.pausePositionActiveRun,
        resumeOntPositionActiveRun: ont.resumePositionActiveRun,
        triggerOntPositionActiveRunMuxScan: ont.triggerPositionActiveRunMuxScan,
        stopOntPositionActiveRun: ont.stopPositionActiveRun,
        fetchOntPositionActiveRunUntil: ont.fetchPositionActiveRunUntil,
        updateOntPositionActiveRunUntil: ont.updatePositionActiveRunUntil,
        fetchOntPositionMinknowRunReport: ont.fetchPositionMinknowRunReport,
        requestMk1dReconnect: ont.requestMk1dReconnect,
        requestOntBarcodeBasecallHandoff: ont.requestBarcodeBasecallHandoff,
        fetchOntPositionOutputDirectories: ont.fetchPositionOutputDirectories,
        setOntPositionReadsDirectory: ont.setPositionReadsDirectory,
        clearOntPositionHistory: ont.clearPositionHistory,
        sendOntPositionLogNote: ont.sendPositionLogNote,
        dumpOntPositionState: ont.dumpPositionState,
        setOntPositionBiasVoltage: ont.setPositionBiasVoltage,
        setOntPositionSampleRate: ont.setPositionSampleRate,
        resetOntPositionDeviceSettings: ont.resetPositionDeviceSettings,
        fetchOntPositionAnalysisState: ont.fetchPositionAnalysisState,
        setOntPositionAnalysisState: ont.setPositionAnalysisState,
        restartOntDeviceAdminService: ont.restartDeviceAdminService,
        fetchMolBioNgsSummaries: vi.fn().mockResolvedValue({
            items: [{ id: 'sample-1', current_revision_id: 'rev-1' }],
            next_cursor: null,
            total: 1,
        }),
        fetchOntRawSignalCapabilities: vi.fn().mockResolvedValue(null),
        fetchOntExternalPod5Candidates: vi.fn().mockResolvedValue({ candidates: [] }),
    };
});

import { GlobalExperimentProvider } from '../../src/components/experiments/GlobalExperimentContext';
import { listNativeProjectWorkspaces } from '../../src/lib/nativeProjectWorkspace';
vi.mock('../../src/lib/nativeProjectWorkspace', () => ({ listNativeProjectWorkspaces: vi.fn() }));
import { OntInstrumentPanel } from '../../src/components/ngs/OntInstrumentPanel';

const PROJECT_URL = '/ngs?section=instrument&workspace_id=workspace-test&global_experiment_id=g1&domain_experiment_id=domain-experiment-test';
const NO_PROJECT_URL = '/ngs?section=instrument';

const baseMk1dDevice: OntLiveDevice = {
    position: 'MD-105428',
    device_type: 'mk1d',
    device_id: 'MD-105428',
    is_simulated: false,
    state: 'READY',
    device_state: 'DEVICE_READY',
    flow_cell_connector: 'FCC_MINION_MK1',
    running: false,
    available_for_run: true,
    protocol_state: 'PROTOCOL_IDLE',
    flow_cell: {
        present: true,
        is_ctc: false,
        has_adapter: false,
        adapter_id: null,
        flow_cell_id: 'FAX12345',
        product_code: 'FLO-MIN114',
        sample_rate: 5000,
        channel_count: 512,
        wells_per_channel: 4,
        use_count: 2,
        use_count_limit: 4,
        asic_version: 'ASIC-4',
    },
    temperature: {
        current: 35.0,
        target: 35.0,
        heatsink: 34.4,
        asic: 35.1,
        can_set_temperature: true,
        fan_speed: 2400,
    },
    bias_voltage: -195,
    firmware_version: [{ component: 'FPGA', version: '2.0.3' }],
    current_protocol: null,
    last_flow_cell_check: {
        run_id: 'fcc-prev-1',
        flow_cell_id: 'FAX12345',
        product_code: 'FLO-MIN114',
        passed: true,
        total_pore_count: 1420,
        completed_at: 1764500000,
    },
    last_hardware_check: {
        run_id: 'hwc-prev-1',
        status: 'completed',
        overall_result: true,
        completed_at: 1764490000,
    },
    fake_or_demo_device: false,
};

const baseHostInfo = {
    minknow_version: '6.10.22',
    bream_version: '8.10.20',
    basecaller_version: '7.13.13',
    protocol_configuration_version: '6.11.1',
    live_basecalling_supported: true,
    adaptive_sampling_supported: true,
};

const baseDiskSpace = {
    bytes_available: 500_000_000_000,
    bytes_capacity: 1_000_000_000_000,
    bytes_used: 500_000_000_000,
    recommended_for_stopping: false,
    recommended_for_alert: false,
};

const baseOptionsResponse = {
    data: {
        position: 'MD-105428',
        can_start: true,
        blockers: [],
        flow_cell_present: true,
        basecalling_enabled: true,
        available_kits: ['SQK-LSK114', 'SQK-RBK114-24', 'SQK-RNA004'],
        kit_catalog: [
            { id: 'SQK-LSK114', filters: ['DNA'], is_barcoding: false, expansion_kits: ['EXP-NBD104', 'EXP-PBC001'] },
            { id: 'SQK-RBK114-24', filters: ['DNA', 'Multiplexing'], is_barcoding: true, expansion_kits: [], barcode_count: 24 },
            { id: 'SQK-RNA004', filters: ['RNA'], is_barcoding: false, expansion_kits: [] },
        ],
        expansion_kit_catalog: [
            { id: 'EXP-NBD104', is_barcoding: true, barcode_count: 12 },
            { id: 'EXP-PBC001', is_barcoding: true, barcode_count: 12 },
        ],
        output_subdirectories: ['existing_subdir'],
        options: [{
            option_id: 'ont-option-parity',
            option_receipt_id: 'ont-preflight-parity',
            expires_at: '2026-12-31T00:00:00Z',
            protocol_label: 'DNA Sequencing R10.4.1',
            basecalling_enabled: true,
            basecalling_choices: [
                { quality: 'fast', default: false, default_min_qscore: 8, versions: ['v5.0.0'], duplex_supported: false, modified_bases: [] },
                { quality: 'hac', default: true, default_min_qscore: 9, versions: ['v5.0.0', 'v4.3.0'], duplex_supported: true, modified_bases: [{ id: '6mA', canonical_base: 'A', context: 'A' }] },
                {
                    quality: 'sup',
                    default: false,
                    default_min_qscore: 10,
                    versions: ['v5.0.0', 'v4.3.0'],
                    duplex_supported: true,
                    modified_bases: [
                        { id: '6mA', canonical_base: 'A', context: 'A' },
                        { id: '5mCG_5hmCG', canonical_base: 'C', context: 'CG' },
                    ],
                },
            ],
            barcoding_supported: false,
            barcoding_kits_for_selection: [],
            channel_count: 512,
            output_policy_id: 'ont-output-policy-safe',
            output_policy_label: 'Server output policy',
        }],
        fake_or_demo_devices: false as const,
    },
};

const durableIntent = {
    id: 'ont-run-parity-001',
    position: 'MD-105428',
    status: 'armed',
    observed_generation: 1,
    handoff_ready: false,
    output_summary: { fastq: 0, pod5: 0, bam: 0 },
    events: [],
    fake_or_demo_devices: false as const,
};

let container: HTMLDivElement;
let root: Root;
let client: QueryClient;

async function flush() {
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
        await Promise.resolve();
    });
}

async function waitUntil(assertion: () => void, attempts = 15) {
    for (let attempt = 0; attempt < attempts; attempt += 1) {
        try {
            assertion();
            return;
        } catch {
            await flush();
        }
    }
    assertion();
}

function renderPanel(address = PROJECT_URL) {
    return (
        <MemoryRouter initialEntries={[address]}>
            <QueryClientProvider client={client}>
                <GlobalExperimentProvider>
                    <OntInstrumentPanel onAnalyzeExistingData={() => undefined} />
                </GlobalExperimentProvider>
            </QueryClientProvider>
        </MemoryRouter>
    );
}

function findButton(text: string | RegExp, scope: ParentNode = container): HTMLButtonElement | undefined {
    const buttons = Array.from(scope.querySelectorAll('button'));
    return buttons.find((b) => {
        const content = (b.textContent ?? '').trim();
        return typeof text === 'string' ? content === text : text.test(content);
    });
}

function findControlByLabel<T extends HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>(
    labelPattern: RegExp,
    scope: ParentNode = container,
): T {
    const labels = Array.from(scope.querySelectorAll('label'));
    const match = labels.find((l) => labelPattern.test((l.textContent ?? '').trim()));
    if (!match) {
        throw new Error(`Could not find label matching ${labelPattern}`);
    }
    const control = match.querySelector<T>('input, select, textarea');
    if (!control) {
        throw new Error(`Label matching ${labelPattern} has no input/select/textarea`);
    }
    return control;
}

async function setInputValue(el: HTMLInputElement | HTMLTextAreaElement, value: string) {
    await act(async () => {
        const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(proto, 'value')!.set!.call(el, value);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
    });
}

async function setSelectValue(el: HTMLSelectElement, value: string) {
    await act(async () => {
        el.value = value;
        el.dispatchEvent(new Event('change', { bubbles: true }));
    });
}

async function setCheckbox(el: HTMLInputElement, checked: boolean) {
    if (el.checked === checked) return;
    await act(async () => {
        el.click();
    });
}

async function uploadToInput(input: HTMLInputElement, file: File) {
    Object.defineProperty(input, 'files', { value: [file], configurable: true });
    await act(async () => {
        input.dispatchEvent(new Event('change', { bubbles: true }));
    });
}

function openDetails(summaryText: RegExp, scope: ParentNode = container): HTMLDetailsElement {
    const detailsList = Array.from(scope.querySelectorAll('details'));
    const details = detailsList.find((d) => summaryText.test((d.querySelector('summary')?.textContent ?? '').trim()));
    if (!details) throw new Error(`Could not find <details> with summary matching ${summaryText}`);
    details.open = true;
    return details;
}

function createTextFile(content: string, name: string, type = 'text/plain'): File {
    const file = new File([content], name, { type });
    if (typeof file.text !== 'function') {
        Object.defineProperty(file, 'text', { value: async () => content });
    }
    return file;
}

beforeEach(() => {
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    for (const fn of Object.values(ont)) {
        fn.mockReset();
    }
    ont.fetchDevice.mockResolvedValue({
        data: {
            implementation_status: 'configured',
            host_info: baseHostInfo,
            disk_space: baseDiskSpace,
            live_devices: [baseMk1dDevice],
            fake_or_demo_devices: false,
            message: 'MinKNOW device discovery is available.',
        },
    });
    ont.fetchOptions.mockResolvedValue(baseOptionsResponse);
    ont.fetchNotifications.mockResolvedValue({ data: { notifications: [], fake_or_demo_devices: false } });
    ont.markNotificationsRead.mockResolvedValue({ data: { marked: 1 } });
    ont.fetchRuns.mockResolvedValue([]);
    ont.fetchRunGeneration.mockResolvedValue(null);
    ont.fetchLive.mockResolvedValue({ data: { run_id: 'run-default', status: 'running', available: false } });
    ont.fetchPositionActiveRunLive.mockResolvedValue({ data: { run_id: 'ext-default', status: 'running', available: false } });
    ont.fetchFlowCellChecks.mockResolvedValue({ data: { position: 'MD-105428', checks: [], fake_or_demo_devices: false } });
    ont.fetchHardwareChecks.mockResolvedValue({ data: { hardware_checks: [], fake_or_demo_devices: false } });
    ont.fetchPositionMinknowRuns.mockResolvedValue({ data: { position: 'MD-105428', runs: [], fake_or_demo_devices: false } });
    ont.fetchPositionOutputDirectories.mockResolvedValue({ data: { position: 'MD-105428', output: '/var/lib/minknow/data', reads: '/var/lib/minknow/data/reads', logs: '/var/log/minknow', fake_or_demo_devices: false } });
    ont.fetchPositionAnalysisState.mockResolvedValue({ data: { position: 'MD-105428', enabled: true, fake_or_demo_devices: false } });
    ont.uploadFile.mockImplementation(async (directory: string, file: File) => ({ data: { path: `${directory}/${file.name}` } }));
    ont.createIntent.mockResolvedValue({ data: durableIntent });
    ont.startIntent.mockResolvedValue({ data: { ...durableIntent, status: 'running' } });

    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(['global-workspaces'], [{ id: 'workspace-test', name: 'Workspace Test' }]);
    client.setQueryData(['global-experiments', 'workspace-test'], [{ id: 'g1', workspace_id: 'workspace-test' }]);
    client.setQueryData(['molbio-ngs-project-domain-experiments', 'workspace-test'], [
        { project_id: 'workspace-test', global_experiment_id: 'g1', domain_experiment_id: 'domain-experiment-test' },
    ]);
    client.setQueryData(['ngs-molbio-binding', 'workspace-test', 'g1', 'domain-experiment-test'], {});
    vi.mocked(listNativeProjectWorkspaces).mockResolvedValue([
        { globalExperimentId: 'g1', domainExperimentId: 'domain-experiment-test', label: 'domain-experiment-test' },
    ]);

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

describe('ONT MinKNOW parity — Header, Host Health & Notifications', () => {
    it('renders MinKNOW/Bream/Basecaller versions, low disk space alert, and notifications drawer filtering & mark-read', async () => {
        ont.fetchDevice.mockResolvedValue({
            data: {
                implementation_status: 'configured',
                host_info: baseHostInfo,
                disk_space: {
                    bytes_available: 45_000_000_000,
                    bytes_capacity: 1_000_000_000_000,
                    bytes_used: 955_000_000_000,
                    recommended_for_alert: true,
                    recommended_for_stopping: false,
                },
                live_devices: [baseMk1dDevice],
                fake_or_demo_devices: false,
            },
        });
        ont.fetchNotifications.mockResolvedValue({
            data: {
                notifications: [
                    { id: 'n-1', severity: 'warning', code: 'DISK_LOW', message: 'Disk space below 50 GB', read: false, position: 'MD-105428', source: 'notification', created_at: 1764500000 },
                    { id: 'n-2', severity: 'error', code: 'TEMP_ERR', message: 'Heatsink temperature alert', read: false, position: 'MD-105428', source: 'user_message', created_at: 1764500100 },
                    { id: 'n-3', severity: 'info', code: 'MUX_OK', message: 'Mux scan finished normally', read: true, position: 'MD-105428', source: 'notification', created_at: 1764499000 },
                ],
                fake_or_demo_devices: false,
            },
        });

        await act(async () => root.render(renderPanel(NO_PROJECT_URL)));
        await waitUntil(() => expect(container.textContent).toContain('MinKNOW 6.10.22 · Bream 8.10.20 · Basecaller 7.13.13'));

        expect(container.textContent).toContain('Disk Space');
        expect(container.textContent).toContain('45.0 GB free');
        expect(container.textContent).toContain('1.00 TB');
        expect(container.textContent).toContain('Low Space');

        const notifBtn = findButton(/^Notifications\s*2$/)!;
        expect(notifBtn).toBeDefined();
        await act(async () => notifBtn.click());

        const dialog = container.querySelector('[role="dialog"][aria-label="MinKNOW notifications"]')!;
        expect(dialog).not.toBeNull();
        expect(dialog.textContent).toContain('2 unread · 3 total');
        expect(dialog.textContent).toContain('Disk space below 50 GB');
        expect(dialog.textContent).toContain('Heatsink temperature alert');
        expect(dialog.textContent).toContain('Mux scan finished normally');

        // Filter to Unread
        await act(async () => findButton('Unread (2)', dialog)!.click());
        expect(dialog.textContent).toContain('Disk space below 50 GB');
        expect(dialog.textContent).toContain('Heatsink temperature alert');
        expect(dialog.textContent).not.toContain('Mux scan finished normally');

        // Filter to Warnings & Errors
        await act(async () => findButton('Warnings & Errors', dialog)!.click());
        expect(dialog.textContent).toContain('DISK_LOW');
        expect(dialog.textContent).toContain('TEMP_ERR');
        expect(dialog.textContent).not.toContain('MUX_OK');

        // Mark individual notification read
        const markOneButtons = Array.from(dialog.querySelectorAll('button')).filter((b) => b.textContent?.trim() === 'Mark read');
        expect(markOneButtons).toHaveLength(2);
        await act(async () => markOneButtons[0].click());
        await waitUntil(() => expect(ont.markNotificationsRead).toHaveBeenCalledWith(['n-1']));

        // Mark all unread read
        await act(async () => findButton('Mark all read', dialog)!.click());
        await waitUntil(() => expect(ont.markNotificationsRead).toHaveBeenCalledWith(['n-1', 'n-2']));

        // Close drawer
        const closeBtn = dialog.querySelector<HTMLButtonElement>('[aria-label="Close notifications"]')!;
        await act(async () => closeBtn.click());
        expect(container.querySelector('[role="dialog"][aria-label="MinKNOW notifications"]')).toBeNull();
    });

    it('renders Stop Recommended indicator when disk space is critically low', async () => {
        ont.fetchDevice.mockResolvedValue({
            data: {
                implementation_status: 'configured',
                host_info: baseHostInfo,
                disk_space: {
                    bytes_available: 2_000_000_000,
                    bytes_capacity: 500_000_000_000,
                    bytes_used: 498_000_000_000,
                    recommended_for_alert: true,
                    recommended_for_stopping: true,
                },
                live_devices: [baseMk1dDevice],
                fake_or_demo_devices: false,
            },
        });

        await act(async () => root.render(renderPanel(NO_PROJECT_URL)));
        await waitUntil(() => expect(container.textContent).toContain('Stop Recommended'));
        expect(container.textContent).toContain('2.0 GB free');
    });
});

describe('ONT MinKNOW parity — Multi-Device Position Cockpit & Pre-Run Diagnostics (no Project/Experiment)', () => {
    it('renders Mk1D, Mk1B, Flongle adapter, and Simulated cards with telemetry without a Project selected', async () => {
        const mk1bDevice: OntLiveDevice = {
            ...baseMk1dDevice,
            position: 'MN44001',
            device_type: 'mk1b',
            device_id: 'MN44001',
            flow_cell: { present: true, flow_cell_id: 'FAW98765', product_code: 'FLO-MIN114', channel_count: 512, wells_per_channel: 4, use_count: 0 },
            temperature: { current: 34.0, target: 34.0, can_set_temperature: true },
            bias_voltage: -180,
            last_flow_cell_check: null,
            last_hardware_check: null,
        };
        const flongleDevice: OntLiveDevice = {
            ...baseMk1dDevice,
            position: 'MN44002',
            device_type: 'mk1b',
            device_id: 'MN44002',
            flow_cell: {
                present: true,
                has_adapter: true,
                adapter_id: 'ADP-FLG001',
                flow_cell_id: 'AEX555',
                product_code: 'FLO-FLG114',
                channel_count: 126,
                wells_per_channel: 1,
                use_count: 0,
            },
            temperature: { current: 34.5, target: 35.0, can_set_temperature: true },
            bias_voltage: -185,
            last_flow_cell_check: null,
            last_hardware_check: null,
        };
        const simDevice: OntLiveDevice = {
            ...baseMk1dDevice,
            position: 'MS00001',
            device_type: 'promethion',
            device_id: 'MS00001',
            is_simulated: true,
            flow_cell: { present: true, flow_cell_id: 'SIM0001', product_code: 'FLO-PRO114M', channel_count: 3000, wells_per_channel: 4, use_count: 1 },
            last_flow_cell_check: null,
            last_hardware_check: null,
        };

        ont.fetchDevice.mockResolvedValue({
            data: {
                implementation_status: 'configured',
                host_info: baseHostInfo,
                disk_space: baseDiskSpace,
                live_devices: [baseMk1dDevice, mk1bDevice, flongleDevice, simDevice],
                fake_or_demo_devices: false,
            },
        });

        await act(async () => root.render(renderPanel(NO_PROJECT_URL)));
        await waitUntil(() => expect(container.textContent).toContain('MD-105428'));

        // Standalone sequencing and Position Cockpit are both active without a Project
        expect(findButton('Start sequencing')!.disabled).toBe(false);
        expect(container.textContent).toContain('Position Cockpit · MD-105428');

        // Mk1D card details
        expect(container.textContent).toContain('FAX12345');
        expect(container.textContent).toContain('FLO-MIN114');
        expect(container.textContent).toContain('35.0°C');
        expect(container.textContent).toContain('-195 mV');
        expect(container.textContent).toContain('Wash uses: 2/4');
        expect(container.textContent).toContain('Flow Cell Check: 1,420 pores (Pass)');
        expect(container.textContent).toContain('HW Check: Pass');

        // Mk1B card
        expect(container.textContent).toContain('MN44001');
        expect(container.textContent).toContain('Mk1B');
        expect(container.textContent).toContain('FAW98765');

        // Flongle adapter card
        expect(container.textContent).toContain('MN44002');
        expect(container.textContent).toContain('Flongle adapter: ADP-FLG001');
        expect(container.textContent).toContain('AEX555');
        expect(container.textContent).toContain('FLO-FLG114');
        expect(container.textContent).toContain('126 ch');

        // Simulated device card
        expect(container.textContent).toContain('MS00001');
        expect(container.textContent).toContain('Simulated');
        expect(container.textContent).toContain('PromethION');
        expect(container.textContent).toContain('SIM0001');

        // Selecting another device updates Position Cockpit
        const flongleCard = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('MN44002'))!;
        await act(async () => flongleCard.click());
        expect(container.textContent).toContain('Position Cockpit · MN44002');
    });

    it('starts Flow Cell Check and displays Flow Cell Check History pore counts without a Project selected', async () => {
        ont.startFlowCellCheck.mockResolvedValue({
            data: {
                run_id: 'fcc-run-77',
                position: 'MD-105428',
                flow_cell_id: 'FAX12345',
                product_code: 'FLO-MIN114',
                status: 'starting',
                fake_or_demo_devices: false,
            },
        });
        ont.fetchFlowCellChecks.mockResolvedValue({
            data: {
                position: 'MD-105428',
                checks: [
                    { run_id: 'fcc-run-77', flow_cell_id: 'FAX12345', product_code: 'FLO-MIN114', passed: true, total_pore_count: 1588, state: 'completed', completed_at: 1764500000 },
                    { run_id: 'fcc-run-76', flow_cell_id: 'FAX12345', product_code: 'FLO-MIN114', passed: false, total_pore_count: 310, state: 'completed', completed_at: 1764400000 },
                ],
                fake_or_demo_devices: false,
            },
        });

        await act(async () => root.render(renderPanel(NO_PROJECT_URL)));
        await waitUntil(() => expect(findButton('Flow Cell Check')).toBeDefined());

        await act(async () => findButton('Flow Cell Check')!.click());
        await waitUntil(() => expect(ont.startFlowCellCheck).toHaveBeenCalledWith('MD-105428'));
        await waitUntil(() => expect(ont.fetchFlowCellChecks).toHaveBeenCalledWith('MD-105428'));
        await waitUntil(() => expect(container.querySelector('table[aria-label="Flow cell check history"]')).not.toBeNull());

        const historyTable = container.querySelector('table[aria-label="Flow cell check history"]')!;
        expect(historyTable.textContent).toContain('1,588');
        expect(historyTable.textContent).toContain('Passed');
        expect(historyTable.textContent).toContain('310');
        expect(historyTable.textContent).toContain('Failed');
    });

    it('starts Hardware Check, shows progress/pass-fail, stops an active check, and opens Hardware Check Report modal', async () => {
        ont.startHardwareCheck.mockResolvedValue({
            data: { hardware_check_id: 'hwc-live-1', position: 'MD-105428', status: 'running', fake_or_demo_devices: false },
        });
        ont.fetchHardwareChecks.mockResolvedValue({
            data: {
                hardware_checks: [
                    {
                        hardware_check_id: 'hwc-live-1',
                        state: 'running',
                        progress_percent: 45,
                        progress_eta_seconds: 90,
                        overall_result: null,
                        started_at: 1764500000,
                        positions: [{ position_id: 'MD-105428', device_type: 'mk1d', status: 'RUNNING' }],
                    },
                    {
                        hardware_check_id: 'hwc-done-0',
                        state: 'completed',
                        progress_percent: 100,
                        progress_eta_seconds: 0,
                        overall_result: true,
                        started_at: 1764490000,
                        completed_at: 1764490120,
                        positions: [{ position_id: 'MD-105428', device_type: 'mk1d', status: 'PASSED' }],
                    },
                ],
                fake_or_demo_devices: false,
            },
        });
        ont.stopHardwareCheck.mockResolvedValue({ data: { hardware_check_id: 'hwc-live-1', status: 'stopping' } });
        ont.fetchHardwareCheckReport.mockResolvedValue({
            data: {
                hardware_check_id: 'hwc-done-0',
                format: 'html',
                content: '<!doctype html><html><body><h1>Hardware Check Passed</h1></body></html>',
            },
        });

        await act(async () => root.render(renderPanel(NO_PROJECT_URL)));
        await waitUntil(() => expect(findButton('Hardware Check')).toBeDefined());

        await act(async () => findButton('Hardware Check')!.click());
        await waitUntil(() => expect(ont.startHardwareCheck).toHaveBeenCalledWith('MD-105428'));
        await waitUntil(() => expect(container.textContent).toContain('Hardware Check Running · 45%'));
        expect(container.textContent).toContain('ETA: 1m 30s');
        expect(container.textContent).toContain('hwc-done-0');
        expect(container.textContent).toContain('PASS');
        expect(container.textContent).toContain('PASSED');

        // Stop active hardware check
        await act(async () => findButton('Stop Check')!.click());
        await waitUntil(() => expect(ont.stopHardwareCheck).toHaveBeenCalledWith('hwc-live-1'));

        // Open Hardware Check report modal for completed check
        const reportButtons = Array.from(container.querySelectorAll('button')).filter(
            (b) => b.textContent?.trim() === 'View Hardware Report',
        );
        expect(reportButtons).toHaveLength(2);
        await act(async () => reportButtons[1].click());
        await waitUntil(() => expect(ont.fetchHardwareCheckReport).toHaveBeenCalledWith('hwc-done-0'));

        const dialog = container.querySelector('[role="dialog"]')!;
        expect(dialog).not.toBeNull();
        await waitUntil(() => expect(dialog.querySelector('iframe')).not.toBeNull());
        const iframe = dialog.querySelector('iframe')!;
        expect(iframe.getAttribute('sandbox')).toBe('allow-scripts');
        expect(iframe.getAttribute('referrerpolicy')).toBe('no-referrer');
        const srcDoc = iframe.getAttribute('srcdoc') ?? '';
        expect(srcDoc).toContain('http-equiv="Content-Security-Policy"');
        expect(srcDoc).toContain("default-src 'none'");
        expect(srcDoc).toContain("connect-src 'none'");
        expect(srcDoc).toContain('Hardware Check Passed');
    });

    it('runs Device Controls tray actions and Simulated Devices Add/Remove without a Project selected', async () => {
        const simDevice: OntLiveDevice = {
            ...baseMk1dDevice,
            position: 'MS00001',
            device_type: 'mk1b',
            is_simulated: true,
        };
        ont.fetchDevice.mockResolvedValue({
            data: {
                implementation_status: 'configured',
                host_info: baseHostInfo,
                disk_space: baseDiskSpace,
                live_devices: [baseMk1dDevice, simDevice],
                fake_or_demo_devices: false,
            },
        });
        ont.requestPositionRefresh.mockResolvedValue({ data: { action: 'refresh', detail: 'Refreshed MD-105428', position: baseMk1dDevice, fake_or_demo_devices: false } });
        ont.requestPositionReset.mockResolvedValue({ data: { action: 'restart', position: 'MD-105428', accepted: true, detail: 'Reset queued', fake_or_demo_devices: false } });
        ont.setPositionTemperature.mockResolvedValue({ data: { temperature: { current: 35.0, target: 37.5 }, detail: 'Target temperature set' } });
        ont.setFlowCellIdentity.mockResolvedValue({ data: { flow_cell: baseMk1dDevice.flow_cell, detail: 'Identity applied' } });
        ont.incrementFlowCellWash.mockResolvedValue({ data: { flow_cell: { ...baseMk1dDevice.flow_cell, use_count: 3 }, detail: 'Wash recorded' } });
        ont.addSimulatedDevice.mockResolvedValue({ data: { name: 'MS99999', device_type: 'promethion', added: true, fake_or_demo_devices: false } });
        ont.removeSimulatedDevice.mockResolvedValue({ data: { name: 'MS00001', removed: true, fake_or_demo_devices: false } });

        const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);

        await act(async () => root.render(renderPanel(NO_PROJECT_URL)));
        await waitUntil(() => expect(container.textContent).toContain('Device Controls & Maintenance (MD-105428)'));

        const controlsTray = openDetails(/Device Controls & Maintenance/i);

        // Refresh position
        await act(async () => findButton('Refresh Position', controlsTray)!.click());
        await waitUntil(() => expect(ont.requestPositionRefresh).toHaveBeenCalledWith('MD-105428'));

        // Reset position software with Force checked
        const forceCheckbox = findControlByLabel<HTMLInputElement>(/Force reset/i, controlsTray);
        await setCheckbox(forceCheckbox, true);
        await act(async () => findButton('Reset Position Software', controlsTray)!.click());
        await waitUntil(() => expect(ont.requestPositionReset).toHaveBeenCalledWith('MD-105428', { force: true }));
        expect(confirmSpy.mock.calls.some(([msg]) => String(msg).includes('(FORCED)'))).toBe(true);

        // Set Target Temperature
        const tempInput = controlsTray.querySelector<HTMLInputElement>('[aria-label="Target temperature in Celsius"]')!;
        await setInputValue(tempInput, '37.5');
        await act(async () => findButton('Set Temperature', controlsTray)!.click());
        await waitUntil(() => expect(ont.setPositionTemperature).toHaveBeenCalledWith('MD-105428', 37.5));

        // Manual Flow Cell ID / Product Code override
        const fcIdInput = controlsTray.querySelector<HTMLInputElement>('[aria-label="Manual flow cell ID"]')!;
        const prodCodeInput = controlsTray.querySelector<HTMLInputElement>('[aria-label="Manual product code"]')!;
        await setInputValue(fcIdInput, 'MANUAL-FC-99');
        await setInputValue(prodCodeInput, 'FLO-MIN114');
        await act(async () => findButton('Apply Identity', controlsTray)!.click());
        await waitUntil(() => expect(ont.setFlowCellIdentity).toHaveBeenCalledWith('MD-105428', {
            flow_cell_id: 'MANUAL-FC-99',
            product_code: 'FLO-MIN114',
        }));

        // Record Wash
        await act(async () => findButton('Record Wash / Increment Use Count', controlsTray)!.click());
        await waitUntil(() => expect(ont.incrementFlowCellWash).toHaveBeenCalledWith('MD-105428'));

        // Simulated Devices Manager Add & Remove
        const simTray = openDetails(/Simulated Devices Manager/i);
        const simTypeSelect = simTray.querySelector<HTMLSelectElement>('[aria-label="Simulated device type"]')!;
        const simNameInput = simTray.querySelector<HTMLInputElement>('[aria-label="Simulated device name"]')!;
        await setSelectValue(simTypeSelect, 'promethion');
        await setInputValue(simNameInput, 'MS99999');
        await act(async () => findButton('Add Simulated Position', simTray)!.click());
        await waitUntil(() => expect(ont.addSimulatedDevice).toHaveBeenCalledWith({
            device_type: 'promethion',
            name: 'MS99999',
        }));

        await act(async () => findButton('Remove', simTray)!.click());
        await waitUntil(() => expect(ont.removeSimulatedDevice).toHaveBeenCalledWith('MS00001'));
    });
});

describe('ONT MinKNOW parity — External MinKNOW Run Visibility & Adoption', () => {
    it('renders external live telemetry, Pause/Resume/Mux Scan/Stop controls, and adopts run into BMS Project', async () => {
        const externalDevice: OntLiveDevice = {
            ...baseMk1dDevice,
            running: true,
            available_for_run: false,
            protocol_state: 'PROTOCOL_RUNNING',
            current_protocol: {
                run_id: 'ext-mk-run-88',
                protocol_id: 'sequencing/sequencing_MIN114_DNA',
                purpose: 'sequencing',
                state: 'PROTOCOL_RUNNING',
                phase: 'PHASE_SEQUENCING',
                can_pause: true,
                can_trigger_mux_scan: true,
                sample_id: 'external_sample_A',
                hardware_check_like: false,
                platform_qc_like: false,
            },
        };
        ont.fetchDevice.mockResolvedValue({
            data: {
                implementation_status: 'configured',
                host_info: baseHostInfo,
                disk_space: baseDiskSpace,
                live_devices: [externalDevice],
                fake_or_demo_devices: false,
            },
        });
        ont.fetchRuns.mockResolvedValue([]);

        const liveTotals = {
            read_count: 5400,
            basecalled_pass_read_count: 4200,
            basecalled_fail_read_count: 200,
            basecalled_pass_bases: 12_000_000,
            basecalled_fail_bases: 500_000,
            estimated_selected_bases: 15_000_000,
        };
        ont.fetchPositionActiveRunLive.mockResolvedValue({
            data: {
                run_id: 'ext-mk-run-88',
                status: 'running',
                available: true,
                basecalling_enabled: true,
                fraction_basecalled: 0.9,
                protocol_phase: 'PHASE_SEQUENCING',
                can_pause: true,
                can_trigger_mux_scan: true,
                totals: liveTotals,
                barcodes: [],
            },
        });
        ont.pausePositionActiveRun.mockResolvedValue({ data: { detail: 'Paused' } });
        ont.resumePositionActiveRun.mockResolvedValue({ data: { detail: 'Resumed' } });
        ont.triggerPositionActiveRunMuxScan.mockResolvedValue({ data: { detail: 'Mux scan started' } });
        ont.stopPositionActiveRun.mockResolvedValue({ data: { detail: 'Stopped' } });
        ont.adoptPositionRun.mockResolvedValue({
            data: { ...durableIntent, id: 'bms-adopted-88', status: 'running' },
        });

        await act(async () => root.render(renderPanel(PROJECT_URL)));
        await waitUntil(() => expect(container.textContent).toContain('External Active MinKNOW Run on MD-105428'));
        await waitUntil(() => expect(container.textContent).toContain('5,400'));

        expect(ont.fetchPositionActiveRunLive).toHaveBeenCalledWith('MD-105428', undefined);

        // Pause external run
        await act(async () => findButton('Pause')!.click());
        await waitUntil(() => expect(ont.pausePositionActiveRun).toHaveBeenCalledWith('MD-105428'));

        // Trigger Mux Scan on external run
        await act(async () => findButton('Mux Scan')!.click());
        await waitUntil(() => expect(ont.triggerPositionActiveRunMuxScan).toHaveBeenCalledWith('MD-105428'));

        // Stop external run with selected data_action
        await act(async () => findButton('Stop options')!.click());
        const actionSelect = container.querySelector<HTMLSelectElement>('[aria-label="Stop data action"]')!;
        await setSelectValue(actionSelect, 'finish_processing');
        await act(async () => findButton('Confirm Stop')!.click());
        await waitUntil(() => expect(ont.stopPositionActiveRun).toHaveBeenCalledWith('MD-105428', 'finish_processing'));

        // Simulate paused phase and click Resume
        ont.fetchPositionActiveRunLive.mockResolvedValue({
            data: {
                run_id: 'ext-mk-run-88',
                status: 'paused',
                available: true,
                basecalling_enabled: true,
                protocol_phase: 'PHASE_PAUSED',
                can_pause: false,
                can_trigger_mux_scan: false,
                totals: liveTotals,
                barcodes: [],
            },
        });
        await act(async () => {
            await client.refetchQueries({ queryKey: ['ont-position-active-run-live', 'MD-105428'] });
        });
        await waitUntil(() => expect(findButton('Resume')).toBeDefined());
        await act(async () => findButton('Resume')!.click());
        await waitUntil(() => expect(ont.resumePositionActiveRun).toHaveBeenCalledWith('MD-105428'));

        // Attach to BMS Project
        await act(async () => findButton('Attach to BMS Project')!.click());
        await waitUntil(() => expect(ont.adoptPositionRun).toHaveBeenCalledWith('MD-105428', {
            minknow_run_id: 'ext-mk-run-88',
            experiment_group: 'domain-experiment-test',
        }));
    });

    it('lists recent MinKNOW runs on a position, opens position run report, and adopts an untracked run', async () => {
        ont.fetchPositionMinknowRuns.mockResolvedValue({
            data: {
                position: 'MD-105428',
                runs: [
                    {
                        minknow_run_id: 'mk-hist-run-7',
                        purpose: 'sequencing',
                        state: 'PROTOCOL_COMPLETED',
                        flow_cell_id: 'FAX12345',
                        product_code: 'FLO-MIN114',
                        sample_id: 'legacy_sample',
                        started_at: 1764480000,
                        already_tracked_bms_run_id: null,
                    },
                ],
                fake_or_demo_devices: false,
            },
        });
        ont.fetchPositionMinknowRunReport.mockResolvedValue({
            data: {
                run_id: 'mk-hist-run-7',
                format: 'html',
                content: '<!doctype html><html><body><h1>External MinKNOW Run Report</h1></body></html>',
                fake_or_demo_devices: false,
            },
        });
        ont.adoptPositionRun.mockResolvedValue({
            data: { ...durableIntent, id: 'bms-adopted-hist-7', status: 'completed' },
        });

        await act(async () => root.render(renderPanel(PROJECT_URL)));
        await waitUntil(() => expect(findButton('MinKNOW Runs on Position')).toBeDefined());

        await act(async () => findButton('MinKNOW Runs on Position')!.click());
        await waitUntil(() => expect(ont.fetchPositionMinknowRuns).toHaveBeenCalledWith('MD-105428'));
        await waitUntil(() => expect(container.textContent).toContain('mk-hist-run-7'));

        await act(async () => findButton('View Report')!.click());
        await waitUntil(() => expect(ont.fetchPositionMinknowRunReport).toHaveBeenCalledWith('MD-105428', 'mk-hist-run-7', 'html'));
        await waitUntil(() => expect(container.querySelector('[role="dialog"] iframe')?.getAttribute('srcdoc')).toContain('External MinKNOW Run Report'));
        await act(async () => container.querySelector<HTMLButtonElement>('[aria-label="Close report modal"]')!.click());

        await act(async () => findButton('Attach to BMS Project')!.click());
        await waitUntil(() => expect(ont.adoptPositionRun).toHaveBeenCalledWith('MD-105428', {
            minknow_run_id: 'mk-hist-run-7',
            experiment_group: 'domain-experiment-test',
        }));
    });
});

describe('ONT MinKNOW parity — Full Sequencing Setup Wizard', () => {
    it('re-queries protocol options with basecalling_enabled: false when Live Basecalling is OFF and starts a raw POD5-only run', async () => {
        ont.fetchOptions.mockImplementation(async (_pos: string, selection: OntProtocolSelectionParams = {}) => {
            const bcOn = selection.basecalling_enabled !== false;
            return {
                data: {
                    ...baseOptionsResponse.data,
                    basecalling_enabled: bcOn,
                    options: [{
                        ...baseOptionsResponse.data.options[0],
                        option_id: bcOn ? 'ont-option-bc-on' : 'ont-option-raw-pod5',
                        option_receipt_id: bcOn ? 'receipt-bc-on' : 'receipt-raw-pod5',
                        basecalling_enabled: bcOn,
                        basecalling_choices: bcOn ? baseOptionsResponse.data.options[0].basecalling_choices : [],
                    }],
                },
            };
        });
        const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);

        await act(async () => root.render(renderPanel(PROJECT_URL)));
        await waitUntil(() => expect(container.querySelector('[aria-label="Live basecalling"]')).not.toBeNull());

        const liveBcToggle = container.querySelector<HTMLInputElement>('[aria-label="Live basecalling"]')!;
        expect(liveBcToggle.checked).toBe(true);
        expect(container.querySelector('[data-testid="ont-live-basecalling"]')).not.toBeNull();

        await setCheckbox(liveBcToggle, false);
        await waitUntil(() => expect(ont.fetchOptions).toHaveBeenCalledWith(
            'MD-105428',
            expect.objectContaining({ basecalling_enabled: false }),
        ));
        await waitUntil(() => expect(container.textContent).toContain('Off (POD5 raw signal only)'));
        expect(container.querySelector('[data-testid="ont-live-basecalling"]')).toBeNull();
        expect(container.textContent).toContain('basecalling off');

        // Turn off FASTQ in Output & Storage so only POD5 is enabled
        const outputSection = openDetails(/Output & Storage/i);
        const fastqCheckbox = findControlByLabel<HTMLInputElement>(/^FASTQ$/i, outputSection);
        await setCheckbox(fastqCheckbox, false);

        const startBtn = findButton('Start sequencing')!;
        await waitUntil(() => expect(startBtn.disabled).toBe(false));
        await act(async () => startBtn.click());
        await waitUntil(() => expect(ont.createIntent).toHaveBeenCalled());

        expect(confirmSpy.mock.calls.at(-1)![0]).toContain('Live basecalling: off.');
        expect(ont.createIntent).toHaveBeenCalledWith('MD-105428', expect.objectContaining({
            option_id: 'ont-option-raw-pod5',
            option_receipt_id: 'receipt-raw-pod5',
            experiment_group: 'domain-experiment-test',
            basecalling: { enabled: false },
            output: { fastq: false },
        }));
        await waitUntil(() => expect(ont.startIntent).toHaveBeenCalledWith('ont-run-parity-001', {
            confirm_start: true,
            intent_generation: 1,
        }));
    });

    it('supports dynamic kit filtering, expansion kit selection, CSV sample sheet import with sample types, and barcoding options', async () => {
        ont.fetchOptions.mockImplementation(async (_pos: string, selection: OntProtocolSelectionParams = {}) => {
            const hasExp = Boolean(selection.expansion_kits?.includes('EXP-NBD104'));
            return {
                data: {
                    ...baseOptionsResponse.data,
                    kit: selection.kit || null,
                    selected_expansion_kits: selection.expansion_kits ?? [],
                    options: [{
                        ...baseOptionsResponse.data.options[0],
                        barcoding_supported: hasExp,
                        barcoding_kits_for_selection: hasExp ? ['EXP-NBD104'] : [],
                    }],
                },
            };
        });

        await act(async () => root.render(renderPanel(PROJECT_URL)));
        await waitUntil(() => expect(container.querySelector('[aria-label="Kit category filter"]')).not.toBeNull());

        // Filter kits by category
        const filterGroup = container.querySelector('[aria-label="Kit category filter"]')!;
        const kitSelect = container.querySelector<HTMLSelectElement>('[aria-label="Sequencing kit"]')!;
        await act(async () => findButton('RNA', filterGroup)!.click());
        expect(Array.from(kitSelect.options).map((o) => o.value)).toEqual(['', 'SQK-RNA004']);
        await act(async () => findButton('All', filterGroup)!.click());

        // Pick non-barcoding DNA kit SQK-LSK114
        await setSelectValue(kitSelect, 'SQK-LSK114');
        await flush();
        expect(container.querySelector('[aria-label="Barcode sample names"]')).toBeNull();

        // Check barcoding expansion kit EXP-NBD104
        const expSection = openDetails(/Expansion kits/i);
        const expCheckbox = findControlByLabel<HTMLInputElement>(/EXP-NBD104/i, expSection);
        await setCheckbox(expCheckbox, true);

        await waitUntil(() => expect(ont.fetchOptions).toHaveBeenCalledWith(
            'MD-105428',
            expect.objectContaining({ kit: 'SQK-LSK114', expansion_kits: ['EXP-NBD104'] }),
        ));
        await waitUntil(() => expect(container.querySelector('[aria-label="Barcode sample names"]')).not.toBeNull());

        // Import CSV sample sheet with header & sample types
        const csvInput = container.querySelector<HTMLInputElement>('[aria-label="Upload barcode CSV sample sheet"]')!;
        const csvFile = createTextFile(
            'barcode,alias,type\nbarcode01,sample_A,positive_control\nbarcode02,ctrl_neg,negative_control\n',
            'sample_sheet.csv',
            'text/csv',
        );
        await uploadToInput(csvInput, csvFile);
        await waitUntil(() => expect(container.textContent).toContain('Imported 2 barcode entries from sample_sheet.csv.'));

        // Adjust barcode02 sample type to no_template_control
        const sampleTypesDetails = openDetails(/Per-barcode sample types/i);
        const bc1Type = sampleTypesDetails.querySelector<HTMLSelectElement>('[aria-label="Sample type for barcode01"]')!;
        const bc2Type = sampleTypesDetails.querySelector<HTMLSelectElement>('[aria-label="Sample type for barcode02"]')!;
        expect(bc1Type.value).toBe('positive_control');
        expect(bc2Type.value).toBe('negative_control');
        await setSelectValue(bc2Type, 'no_template_control');

        // Enable barcoding options
        await setCheckbox(findControlByLabel<HTMLInputElement>(/Trim barcodes/i), true);
        await setCheckbox(findControlByLabel<HTMLInputElement>(/Require both ends/i), true);
        await setCheckbox(findControlByLabel<HTMLInputElement>(/Ignore unspecified/i), true);

        await act(async () => findButton('Start sequencing')!.click());
        await waitUntil(() => expect(ont.createIntent).toHaveBeenCalled());

        expect(ont.createIntent).toHaveBeenCalledWith('MD-105428', expect.objectContaining({
            barcode_samples: [
                { barcode: 'barcode01', alias: 'sample_A', sample_type: 'positive_control' },
                { barcode: 'barcode02', alias: 'ctrl_neg', sample_type: 'no_template_control' },
            ],
            barcoding: {
                enabled: true,
                kits: ['EXP-NBD104'],
                trim_barcodes: true,
                barcodes_both_ends: true,
                ignore_unspecified_barcodes: true,
            },
        }));
    });

    it('serializes advanced basecalling, validated live alignment, adaptive sampling, run-until criteria, sequencing params, and output toggles cleanly into createOntRunIntent', async () => {
        ont.validateReference.mockResolvedValue({
            data: {
                valid: true,
                reference: { valid: true, sequence_count: 3, total_length: 4_500_000, error: null },
                bed: { valid: true, error: null },
            },
        });

        await act(async () => root.render(renderPanel(PROJECT_URL)));
        await waitUntil(() => expect(container.querySelector('[aria-label="Basecalling accuracy"]')).not.toBeNull());

        // 1. Advanced Basecalling
        const bcBox = container.querySelector('[data-testid="ont-live-basecalling"]')!;
        await setSelectValue(bcBox.querySelector<HTMLSelectElement>('[aria-label="Basecalling accuracy"]')!, 'sup');
        await setSelectValue(bcBox.querySelector<HTMLSelectElement>('[aria-label="Basecalling model version"]')!, 'v5.0.0');
        await setCheckbox(bcBox.querySelector<HTMLInputElement>('[aria-label="Enable duplex basecalling"]')!, true);
        await setInputValue(bcBox.querySelector<HTMLInputElement>('[aria-label="Minimum read Q-score"]')!, '11');

        const advBc = openDetails(/Advanced basecalling & read filtering/i, bcBox);
        await setInputValue(findControlByLabel<HTMLInputElement>(/Min duplex Q-score/i, advBc), '15');
        await setSelectValue(findControlByLabel<HTMLSelectElement>(/Min read length/i, advBc), '200');
        await setSelectValue(findControlByLabel<HTMLSelectElement>(/^Read splitting(?! min score)/i, advBc), 'on');
        await setInputValue(findControlByLabel<HTMLInputElement>(/Min bases/i, advBc), '500');
        await setInputValue(findControlByLabel<HTMLInputElement>(/Max bases/i, advBc), '50000');
        await setInputValue(findControlByLabel<HTMLInputElement>(/Read splitting min score/i, advBc), '7.5');
        await setCheckbox(findControlByLabel<HTMLInputElement>(/Estimate poly\(A\) tail length/i, advBc), true);

        // 2. Live Alignment + validateOntReference
        const alignDetails = openDetails(/Live Alignment/i);
        const alignRefFile = createTextFile('>chr1\nACGTACGT\n', 'genome.fasta');
        const alignBedFile = createTextFile('chr1\t0\t8\n', 'regions.bed');
        await uploadToInput(alignDetails.querySelector<HTMLInputElement>('[aria-label="Live alignment reference"]')!, alignRefFile);
        await uploadToInput(alignDetails.querySelector<HTMLInputElement>('[aria-label="Live alignment BED"]')!, alignBedFile);

        await act(async () => findButton('Validate Reference / BED', alignDetails)!.click());
        await waitUntil(() => expect(ont.validateReference).toHaveBeenCalledTimes(1));
        await waitUntil(() => expect(alignDetails.textContent).toContain('Reference: Valid (3 seqs, 4.50 Mb)'));
        expect(alignDetails.textContent).toContain('BED: Valid');
        await setCheckbox(findControlByLabel<HTMLInputElement>(/Filter unaligned reads/i, alignDetails), true);

        // 3. Adaptive Sampling
        const adaptiveBox = container.querySelector('[data-testid="ont-adaptive-sampling"]')!;
        await setSelectValue(adaptiveBox.querySelector<HTMLSelectElement>('[aria-label="Adaptive sampling"]')!, 'enrich');
        await uploadToInput(
            adaptiveBox.querySelector<HTMLInputElement>('[aria-label="Adaptive sampling reference"]')!,
            createTextFile('>target\nACGT\n', 'panel.fasta'),
        );
        await uploadToInput(
            adaptiveBox.querySelector<HTMLInputElement>('[aria-label="Adaptive sampling target regions"]')!,
            createTextFile('target\t0\t4\n', 'panel.bed'),
        );
        await setInputValue(findControlByLabel<HTMLInputElement>(/First channel/i, adaptiveBox), '1');
        await setInputValue(findControlByLabel<HTMLInputElement>(/Last channel/i, adaptiveBox), '256');
        await setCheckbox(findControlByLabel<HTMLInputElement>(/Skip basecalling rejected reads/i, adaptiveBox), true);

        // 4. Run-Until Stop & Pause Criteria
        const runUntilDetails = openDetails(/Run Limits — Run-Until/i);
        await setInputValue(findControlByLabel<HTMLInputElement>(/Estimated bases \(Gb\)/i, runUntilDetails), '4');
        await setInputValue(findControlByLabel<HTMLInputElement>(/Available pores \(%\)/i, runUntilDetails), '15');
        await setInputValue(findControlByLabel<HTMLInputElement>(/^Read count$/i, runUntilDetails), '25000');

        await act(async () => findButton('Auto-Pause Criteria', runUntilDetails)!.click());
        await setInputValue(findControlByLabel<HTMLInputElement>(/Pause after runtime \(hours\)/i, runUntilDetails), '2');
        await setInputValue(findControlByLabel<HTMLInputElement>(/Passed bases \(Gb\)/i, runUntilDetails), '1.5');

        // 5. Sequencing & Hardware Parameters
        const seqDetails = openDetails(/Sequencing & Hardware Parameters/i);
        await setCheckbox(findControlByLabel<HTMLInputElement>(/Active channel selection/i, seqDetails), false);
        await setInputValue(findControlByLabel<HTMLInputElement>(/Mux scan period/i, seqDetails), '2');
        await setSelectValue(findControlByLabel<HTMLSelectElement>(/Reserve pores/i, seqDetails), 'on');
        await setInputValue(findControlByLabel<HTMLInputElement>(/Group change period/i, seqDetails), '6');
        await setInputValue(findControlByLabel<HTMLInputElement>(/Starting bias voltage/i, seqDetails), '-190');

        // 6. Output & Storage
        const outputDetails = openDetails(/Output & Storage/i);
        await setCheckbox(findControlByLabel<HTMLInputElement>(/Gzip FASTQ/i, outputDetails), false);
        await setCheckbox(findControlByLabel<HTMLInputElement>(/^BAM$/i, outputDetails), true);
        await setCheckbox(findControlByLabel<HTMLInputElement>(/Primary alignment only/i, outputDetails), true);
        await setCheckbox(findControlByLabel<HTMLInputElement>(/Split FASTQ\/BAM by barcode/i, outputDetails), true);
        await setCheckbox(findControlByLabel<HTMLInputElement>(/Split POD5 by barcode/i, outputDetails), true);

        // Batching inputs: 9 numeric inputs in order [POD5 r/b/d, FASTQ r/b/d, BAM r/b/d]
        const batchInputs = Array.from(outputDetails.querySelectorAll<HTMLInputElement>('input[type="number"]'));
        expect(batchInputs).toHaveLength(9);
        await setInputValue(batchInputs[0], '4000');
        await setInputValue(batchInputs[1], '100000');
        await setInputValue(batchInputs[2], '600');
        await setInputValue(batchInputs[3], '2000');
        await setInputValue(batchInputs[6], '1000');

        const subdirInput = outputDetails.querySelector<HTMLInputElement>('[aria-label="Output subdirectory name"]')!;
        await setInputValue(subdirInput, 'parity_run_01');

        // Submit run
        const startBtn = findButton('Start sequencing')!;
        await waitUntil(() => expect(startBtn.disabled).toBe(false));
        await act(async () => startBtn.click());
        await waitUntil(() => expect(ont.createIntent).toHaveBeenCalledTimes(1));

        // 2 uploads during alignment validation + 2 uploads for adaptive sampling = 4 (alignment files reused!)
        expect(ont.uploadFile).toHaveBeenCalledTimes(4);

        const [position, payload] = ont.createIntent.mock.calls[0];
        expect(position).toBe('MD-105428');
        expect(payload.option_id).toBe('ont-option-parity');
        expect(payload.option_receipt_id).toBe('ont-preflight-parity');
        expect(payload.basecalling).toEqual({
            quality: 'sup',
            modified_bases: [],
            min_qscore: 11,
            model_version: 'v5.0.0',
            duplex: true,
            min_duplex_qscore: 15,
            min_read_length: 200,
            min_bases: 500,
            max_bases: 50000,
            enable_read_splitting: true,
            min_score_read_splitting: 7.5,
            estimate_poly_a: true,
        });
        expect(payload.alignment).toEqual({
            reference_path: expect.stringMatching(/^inputs\/ont-alignment\/[0-9a-f-]+\/genome\.fasta$/),
            bed_path: expect.stringMatching(/^inputs\/ont-alignment\/[0-9a-f-]+\/regions\.bed$/),
            filter_unaligned: true,
        });
        expect(payload.adaptive_sampling).toEqual({
            mode: 'enrich',
            reference_path: expect.stringMatching(/^inputs\/ont-adaptive-sampling\/[0-9a-f-]+\/panel\.fasta$/),
            bed_path: expect.stringMatching(/^inputs\/ont-adaptive-sampling\/[0-9a-f-]+\/panel\.bed$/),
            first_channel: 1,
            last_channel: 256,
            skip_rejected_reads: true,
        });
        expect(payload.run_until).toEqual({
            stop_criteria: {
                estimated_bases: 4_000_000_000,
                available_pores_percent: 15,
                read_count: 25000,
            },
            pause_criteria: {
                runtime_seconds: 7200,
                passed_basecalled_bases: 1_500_000_000,
            },
        });
        expect(payload.sequencing).toEqual({
            active_channel_selection: false,
            mux_scan_period: 2,
            pore_reserve: true,
            group_change_period: 6,
            start_bias_voltage: -190,
        });
        expect(payload.output).toEqual({
            fastq_compress: false,
            bam: true,
            bam_only_primary_alignment: true,
            split_files_by_barcode: true,
            split_pod5_files_by_barcode: true,
            pod5_reads_per_file: 4000,
            pod5_bases_per_batch: 100000,
            pod5_batch_duration: 600,
            fastq_reads_per_file: 2000,
            bam_reads_per_file: 1000,
            output_subdirectory: 'parity_run_01',
        });
    });
});

describe('ONT MinKNOW parity — Expanded Live & Completed Telemetry Dashboard + Run Report', () => {
    const richTelemetry = {
        run_id: 'active-run-1',
        status: 'running',
        available: true,
        basecalling_enabled: true,
        fraction_basecalled: 0.92,
        protocol_phase: 'PHASE_SEQUENCING',
        can_pause: true,
        can_trigger_mux_scan: true,
        run_until: {
            stop_criteria: { estimated_bases: 5_000_000_000 },
            pause_criteria: { runtime_seconds: 3600 },
            eta_seconds: 5400,
        },
        totals: {
            read_count: 15000,
            basecalled_pass_read_count: 12000,
            basecalled_fail_read_count: 800,
            basecalled_pass_bases: 42_000_000,
            basecalled_fail_bases: 1_500_000,
            estimated_selected_bases: 50_000_000,
        },
        writer_throughput: {
            bytes_written: 2_500_000_000,
            reads_written: 12000,
            files_written: 6,
        },
        barcodes: [],
        mux_scans: [
            {
                timestamp_seconds: 0,
                counts: { single_pore: 410, reserved_pore: 60, unavailable: 25, saturated: 5, other: 12 },
            },
        ],
        alignment_summary: [
            { reference: 'chr1', barcode: 'barcode01', read_count: 800, pass_reads: 750, pass_bases: 4_200_000 },
        ],
        charts: {
            pore_activity: [
                { start_seconds: 0, sequencing: 0.65, pore: 0.2, recovering: 0.05, inactive: 0.05, unclassified: 0.05 },
                { start_seconds: 60, sequencing: 0.72, pore: 0.18, recovering: 0.04, inactive: 0.04, unclassified: 0.02 },
            ],
            cumulative: [
                { seconds: 60, read_count: 7500, basecalled_pass_read_count: 6000, basecalled_fail_read_count: 400, basecalled_pass_bases: 21_000_000, basecalled_fail_bases: 700_000, estimated_selected_bases: 25_000_000 },
                { seconds: 120, read_count: 15000, basecalled_pass_read_count: 12000, basecalled_fail_read_count: 800, basecalled_pass_bases: 42_000_000, basecalled_fail_bases: 1_500_000, estimated_selected_bases: 50_000_000 },
            ],
            read_lengths: { n50: 4800, buckets: [{ start: 0, end: 2000, value: 500 }, { start: 2000, end: 8000, value: 900 }] },
            q_scores: { buckets: [{ start: 8, end: 12, value: 300 }, { start: 12, end: 18, value: 900 }] },
            q_accuracy: { buckets: [{ start: 0.9, end: 0.95, value: 250 }, { start: 0.95, end: 1.0, value: 950 }] },
            q_score_boxplots: [
                { seconds: 60, min: 7, q25: 11, median: 14.5, q75: 17, max: 22 },
                { seconds: 120, min: 8, q25: 12, median: 15.2, q75: 18, max: 23 },
            ],
            speed_boxplots: [
                { seconds: 60, min: 350, q25: 390, median: 410, q75: 430, max: 460 },
                { seconds: 120, min: 345, q25: 385, median: 405, q75: 425, max: 455 },
            ],
            temperature: [
                { seconds: 60, current: 34.9, target: 35.0 },
                { seconds: 120, current: 35.1, target: 35.0 },
            ],
            bias_voltages: [
                { seconds: 60, voltage: -180 },
                { seconds: 120, voltage: -185 },
            ],
        },
    };

    const channelMapFixture = {
        width: 4,
        height: 2,
        channels: [
            { channel: 1, x: 0, y: 0, state: 'strand', group: 'sequencing' },
            { channel: 2, x: 1, y: 0, state: 'single_pore', group: 'pore' },
            { channel: 3, x: 2, y: 0, state: 'adapter', group: 'recovering' },
            { channel: 4, x: 3, y: 0, state: 'saturated', group: 'unavailable' },
            { channel: 5, x: 0, y: 1, state: 'zero', group: 'dead' },
            { channel: 6, x: 1, y: 1, state: 'unclassified', group: 'other' },
            { channel: 7, x: 2, y: 1, state: 'strand', group: 'sequencing' },
            { channel: 8, x: 3, y: 1, state: 'single_pore', group: 'pore' },
        ],
    };

    it('renders all extended SVG charts, Mux Scan Pore Health, Alignment Summary, Writer Throughput, and toggles Channel Pore Map with includeChannels', async () => {
        ont.fetchRuns.mockResolvedValue([
            { run_id: 'active-run-1', position_id: 'MD-105428', status: 'running', experiment_group: 'domain-experiment-test', observed_generation: 1, can_stop: true },
        ]);
        ont.fetchLive.mockImplementation(async (_runId: string, opts?: { includeChannels?: boolean }) => ({
            data: opts?.includeChannels
                ? { ...richTelemetry, channel_map: channelMapFixture }
                : richTelemetry,
        }));

        await act(async () => root.render(renderPanel(PROJECT_URL)));
        await waitUntil(() => expect(container.querySelector('[data-testid="ont-run-extended-charts"]')).not.toBeNull());

        // Initial poll omits includeChannels
        expect(ont.fetchLive).toHaveBeenCalledWith('active-run-1');

        // All 6 extended SVG charts
        expect(container.querySelector('svg[aria-label="Q-score histogram"]')).not.toBeNull();
        expect(container.querySelector('svg[aria-label="Q-accuracy histogram"]')).not.toBeNull();
        expect(container.querySelector('svg[aria-label="Q-score boxplot over time"]')).not.toBeNull();
        expect(container.querySelector('svg[aria-label="Translocation speed boxplot over time"]')).not.toBeNull();
        expect(container.querySelector('svg[aria-label="Flow cell temperature over time"]')).not.toBeNull();
        expect(container.querySelector('svg[aria-label="Bias voltage over time"]')).not.toBeNull();

        // Phase pill & ETA
        expect(container.textContent).toContain('Sequencing');
        expect(container.textContent).toContain('ETA 1h 30m');

        // Writer Throughput
        expect(container.textContent).toContain('Writer throughput');
        expect(container.textContent).toContain('2.50 GB');
        expect(container.textContent).toContain('12,000');

        // Mux Scan Pore Health table
        const muxTable = container.querySelector('table[aria-label="Mux scan pore health"]')!;
        expect(muxTable).not.toBeNull();
        expect(muxTable.textContent).toContain('410');
        expect(muxTable.textContent).toContain('60');
        expect(muxTable.textContent).toContain('25');
        expect(muxTable.textContent).toContain('12');

        // Alignment Summary table
        const alignTable = container.querySelector('table[aria-label="Live alignment summary"]')!;
        expect(alignTable).not.toBeNull();
        expect(alignTable.textContent).toContain('chr1');
        expect(alignTable.textContent).toContain('barcode01');
        expect(alignTable.textContent).toContain('800');
        expect(alignTable.textContent).toContain('750');
        expect(alignTable.textContent).toContain('4.20 Mb');

        // Toggle Channel Pore Map -> requests includeChannels: true and renders channel grid
        expect(container.querySelector('svg[aria-label="Channel pore map"]')).toBeNull();
        await act(async () => findButton('Pore Map')!.click());
        await waitUntil(() => expect(ont.fetchLive).toHaveBeenCalledWith('active-run-1', { includeChannels: true }));
        await waitUntil(() => expect(container.querySelector('svg[aria-label="Channel pore map"]')).not.toBeNull());
        const poreMapSvg = container.querySelector('svg[aria-label="Channel pore map"]')!;
        expect(poreMapSvg.querySelectorAll('rect')).toHaveLength(8);
        expect(container.textContent).toContain('Channel Pore Map (8 channels)');
    });

    it('sends include_channels: 1 query param from fetchOntInstrumentRunLive when includeChannels is true', async () => {
        const { api, fetchOntInstrumentRunLive } = await vi.importActual<typeof import('../../src/lib/api')>('../../src/lib/api');
        const getSpy = vi.spyOn(api, 'get').mockResolvedValue({ data: { run_id: 'r1', status: 'running', available: false } });
        await fetchOntInstrumentRunLive('r1', { includeChannels: true });
        expect(getSpy).toHaveBeenCalledWith('/api/ont/runs/r1/live', { params: { include_channels: 1 } });
    });

    it('executes active BMS mid-run controls: Pause, Resume, Mux Scan, Stop with data_action, and Edit Run-Until', async () => {
        ont.fetchRuns.mockResolvedValue([
            { run_id: 'active-run-1', position_id: 'MD-105428', status: 'running', experiment_group: 'domain-experiment-test', observed_generation: 1, can_stop: true },
        ]);
        ont.fetchLive.mockResolvedValue({ data: richTelemetry });
        ont.pauseRun.mockResolvedValue({ data: { ...durableIntent, id: 'active-run-1', status: 'paused' } });
        ont.resumeRun.mockResolvedValue({ data: { ...durableIntent, id: 'active-run-1', status: 'running' } });
        ont.triggerRunMuxScan.mockResolvedValue({ data: { run_id: 'active-run-1', triggered: true } });
        ont.stopRun.mockResolvedValue({ data: { ...durableIntent, id: 'active-run-1', status: 'stopped' } });
        ont.fetchRunUntil.mockResolvedValue({
            data: {
                stop_criteria: { estimated_bases: 5_000_000_000 },
                pause_criteria: { runtime_seconds: 3600 },
            },
        });
        ont.updateRunUntil.mockResolvedValue({
            data: {
                stop_criteria: { estimated_bases: 8_000_000_000 },
                pause_criteria: { runtime_seconds: 10800 },
            },
        });

        await act(async () => root.render(renderPanel(PROJECT_URL)));
        await waitUntil(() => expect(findButton('Pause')).toBeDefined());

        // Pause
        await act(async () => findButton('Pause')!.click());
        await waitUntil(() => expect(ont.pauseRun).toHaveBeenCalledWith('active-run-1'));

        // Mux Scan
        await act(async () => findButton('Mux Scan')!.click());
        await waitUntil(() => expect(ont.triggerRunMuxScan).toHaveBeenCalledWith('active-run-1'));

        // Edit Run-Until
        const liveCard = container.querySelector('[data-testid="ont-run-live"]')!;
        await act(async () => findButton('Edit Run-Until', liveCard)!.click());
        await waitUntil(() => expect(ont.fetchRunUntil).toHaveBeenCalledWith('active-run-1'));
        await waitUntil(() => expect(liveCard.textContent).toContain('Live Run-Until Criteria'));
        await waitUntil(() => expect(liveCard.textContent).not.toContain('Loading current targets'));
        await flush();

        const estInputs = Array.from(liveCard.querySelectorAll('label'))
            .filter((l) => /Estimated bases \(Gb\)/i.test(l.textContent ?? ''))
            .map((l) => l.querySelector<HTMLInputElement>('input')!);
        const runtimeInputs = Array.from(liveCard.querySelectorAll('label'))
            .filter((l) => /^Runtime \(hours\)/i.test((l.textContent ?? '').trim()))
            .map((l) => l.querySelector<HTMLInputElement>('input')!);
        // First column in Live Run-Until editor is Stop Criteria, second is Auto-Pause Criteria
        expect(estInputs).toHaveLength(2);
        expect(runtimeInputs).toHaveLength(2);
        await setInputValue(estInputs[0], '8');
        await setInputValue(runtimeInputs[1], '3');

        await act(async () => findButton('Apply Run-Until', liveCard)!.click());
        await waitUntil(() => expect(ont.updateRunUntil).toHaveBeenCalledWith('active-run-1', {
            stop_criteria: expect.objectContaining({ estimated_bases: 8_000_000_000 }),
            pause_criteria: expect.objectContaining({ runtime_seconds: 10800 }),
        }));

        // Stop with selected data_action
        await act(async () => findButton('Stop options')!.click());
        const actionSelect = container.querySelector<HTMLSelectElement>('[aria-label="Stop data action"]')!;
        await setSelectValue(actionSelect, 'keep_all_data');
        await act(async () => findButton('Confirm Stop')!.click());
        await waitUntil(() => expect(ont.stopRun).toHaveBeenCalledWith('active-run-1', 'keep_all_data'));

        // Switch run to paused state and trigger Resume
        ont.fetchRuns.mockResolvedValue([
            { run_id: 'active-run-1', position_id: 'MD-105428', status: 'paused', experiment_group: 'domain-experiment-test', observed_generation: 2, can_stop: true },
        ]);
        ont.fetchLive.mockResolvedValue({ data: { ...richTelemetry, status: 'paused', protocol_phase: 'PHASE_PAUSED', can_pause: false } });
        await act(async () => {
            await client.refetchQueries({ queryKey: ['ont-instrument-runs', 'domain-experiment-test'] });
            await client.refetchQueries({ queryKey: ['ont-instrument-run-live', 'active-run-1'] });
        });
        await waitUntil(() => expect(findButton('Resume')).toBeDefined());
        await act(async () => findButton('Resume')!.click());
        await waitUntil(() => expect(ont.resumeRun).toHaveBeenCalledWith('active-run-1'));
    });

    it('renders completed OntRunLiveStats charts when selecting a completed run in Run History and switches HTML/JSON in OntRunReportModal', async () => {
        ont.fetchRuns.mockResolvedValue([
            {
                run_id: 'completed-run-42',
                position_id: 'MD-105428',
                status: 'completed',
                experiment_group: 'domain-experiment-test',
                sample_id: 'sample-1',
                observed_generation: 3,
                can_stop: false,
            },
        ]);
        ont.fetchRunGeneration.mockResolvedValue({
            run_id: 'completed-run-42',
            position_id: 'MD-105428',
            status: 'completed',
            observed_generation: 3,
            experiment_group: 'domain-experiment-test',
            sample_id: 'sample-1',
            created_at: '2026-11-30T10:00:00Z',
            observed_at: '2026-11-30T14:00:00Z',
            terminal_manifest_sha256: 'deadbeef1234',
            output_counts: { pod5: 10, fastq: 10, bam: 2 },
        });
        ont.fetchLive.mockResolvedValue({
            data: { ...richTelemetry, run_id: 'completed-run-42', status: 'completed', protocol_phase: null, can_pause: false, can_trigger_mux_scan: false },
        });
        ont.fetchRunReport.mockImplementation(async (runId: string, format: 'html' | 'json') => ({
            data: format === 'html'
                ? { run_id: runId, format: 'html', content: '<!doctype html><html><body><h1>Official MinKNOW Run Report</h1></body></html>', fake_or_demo_devices: false }
                : { run_id: runId, format: 'json', content: JSON.stringify({ run_id: runId, reads_total: 15000 }), fake_or_demo_devices: false },
        }));

        await act(async () => root.render(renderPanel(PROJECT_URL)));
        await waitUntil(() => expect(container.textContent).toContain('1 run loaded'));

        // Select completed run in Run History dropdown
        const savedRunSelect = findControlByLabel<HTMLSelectElement>(/^Saved run/i);
        const completedOption = Array.from(savedRunSelect.options).find((o) => o.textContent?.includes('completed'));
        expect(completedOption).toBeDefined();
        await setSelectValue(savedRunSelect, completedOption!.value);

        await waitUntil(() => expect(ont.fetchRunGeneration).toHaveBeenCalledWith('completed-run-42', 3));
        await waitUntil(() => expect(container.textContent).toContain('Completed run telemetry · completed-run-42'));
        await waitUntil(() => expect(container.querySelector('svg[aria-label="Q-score histogram"]')).not.toBeNull());
        expect(container.querySelector('svg[aria-label="Pore activity over time"]')).not.toBeNull();

        // Mid-run mutation buttons must not appear in completed mode
        const liveCard = container.querySelector('[data-testid="ont-run-live"]')!;
        expect(findButton('Pause', liveCard)).toBeUndefined();
        expect(findButton('Mux Scan', liveCard)).toBeUndefined();
        expect(findButton('Edit Run-Until', liveCard)).toBeUndefined();
        expect(findButton('Stop options', liveCard)).toBeUndefined();

        // Open MinKNOW Run Report modal
        await act(async () => findButton('View MinKNOW Report')!.click());
        await waitUntil(() => expect(ont.fetchRunReport).toHaveBeenCalledWith('completed-run-42', 'html'));

        const dialog = container.querySelector('[role="dialog"]')!;
        expect(dialog).not.toBeNull();
        await waitUntil(() => expect(dialog.querySelector('iframe')).not.toBeNull());
        const iframe = dialog.querySelector('iframe')!;
        expect(iframe.getAttribute('sandbox')).toBe('allow-scripts');
        expect(iframe.getAttribute('referrerpolicy')).toBe('no-referrer');
        const srcDoc = iframe.getAttribute('srcdoc') ?? '';
        expect(srcDoc).toContain('http-equiv="Content-Security-Policy"');
        expect(srcDoc).toContain("default-src 'none'");
        expect(srcDoc).toContain("connect-src 'none'");
        expect(srcDoc).toContain('Official MinKNOW Run Report');

        // Switch to JSON Data tab
        await act(async () => findButton('JSON Data', dialog)!.click());
        await waitUntil(() => expect(ont.fetchRunReport).toHaveBeenCalledWith('completed-run-42', 'json'));
        await waitUntil(() => expect(dialog.querySelector('pre')).not.toBeNull());
        expect(dialog.querySelector('pre')!.textContent).toContain('"reads_total": 15000');

        // Close modal
        await act(async () => dialog.querySelector<HTMLButtonElement>('[aria-label="Close report modal"]')!.click());
        expect(container.querySelector('[role="dialog"]')).toBeNull();
    });

    it('displays live N50 in OntRunLiveStats preferring basecalled_n50 over estimated_n50', async () => {
        ont.fetchRuns.mockResolvedValue([
            { run_id: 'active-n50-1', position_id: 'MD-105428', status: 'running', experiment_group: 'domain-experiment-test', observed_generation: 1, can_stop: true },
        ]);
        ont.fetchLive.mockResolvedValue({
            data: {
                ...richTelemetry,
                run_id: 'active-n50-1',
                read_length_n50: { estimated_n50: 3200, basecalled_n50: 4600 },
            },
        });

        await act(async () => root.render(renderPanel(PROJECT_URL)));
        await waitUntil(() => expect(container.querySelector('[data-testid="ont-live-n50"]')).not.toBeNull());
        expect(container.querySelector('[data-testid="ont-live-n50"]')!.textContent).toContain('Read N50 (basecalled)');
        expect(container.querySelector('[data-testid="ont-live-n50"]')!.textContent).toContain('4.6 kb');

        ont.fetchLive.mockResolvedValue({
            data: {
                ...richTelemetry,
                run_id: 'active-n50-1',
                read_length_n50: { estimated_n50: 3200, basecalled_n50: null },
            },
        });
        await act(async () => {
            await client.refetchQueries({ queryKey: ['ont-instrument-run-live', 'active-n50-1'] });
        });
        await waitUntil(() => expect(container.querySelector('[data-testid="ont-live-n50"]')!.textContent).toContain('Read N50 (estimated)'));
        expect(container.querySelector('[data-testid="ont-live-n50"]')!.textContent).toContain('3.2 kb');
    });

    it('clears MinKNOW run history with clear_all and displays non-destructive metadata feedback', async () => {
        ont.fetchPositionMinknowRuns.mockResolvedValue({
            data: {
                position: 'MD-105428',
                runs: [
                    { minknow_run_id: 'mk-run-99', purpose: 'sequencing_run', state: 'PROTOCOL_COMPLETED', flow_cell_id: 'FAX12345', started_at: 1764500000 },
                ],
                fake_or_demo_devices: false,
            },
        });
        ont.clearPositionHistory.mockResolvedValue({
            data: { position: 'MD-105428', cleared: true, detail: 'Cleared 1 history entry.' },
        });

        await act(async () => root.render(renderPanel(NO_PROJECT_URL)));
        await waitUntil(() => expect(findButton('MinKNOW Runs on Position')).toBeDefined());
        await act(async () => findButton('MinKNOW Runs on Position')!.click());
        await waitUntil(() => expect(findButton('Clear History')).toBeDefined());

        await act(async () => findButton('Clear History')!.click());
        await waitUntil(() => expect(ont.clearPositionHistory).toHaveBeenCalledWith('MD-105428', { clear_all: true }));
        await waitUntil(() => expect(container.textContent).toContain('POD5/FASTQ files were not deleted'));
    });

    it('executes Advanced Instrument & Admin Controls actions inside OntPositionDeviceTray', async () => {
        ont.setPositionReadsDirectory.mockResolvedValue({ data: { position: 'MD-105428', path: '/data/ont/reads', detail: 'Reads directory updated.' } });
        ont.sendPositionLogNote.mockResolvedValue({ data: { position: 'MD-105428', sent: true, detail: 'Operator note recorded.' } });
        ont.dumpPositionState.mockResolvedValue({ data: { position: 'MD-105428', dump_id: 'dump-42', detail: 'State dump created (dump-42).' } });
        ont.setPositionBiasVoltage.mockResolvedValue({ data: { position: 'MD-105428', bias_voltage: -180, detail: 'Bias voltage set to -180 mV.' } });
        ont.setPositionSampleRate.mockResolvedValue({ data: { position: 'MD-105428', sample_rate: 4000, detail: 'Sample rate set to 4000 Hz.' } });
        ont.setPositionAnalysisState.mockResolvedValue({ data: { position: 'MD-105428', enabled: false, detail: 'Analysis pipeline disabled.' } });
        ont.resetPositionDeviceSettings.mockResolvedValue({ data: { position: 'MD-105428', reset: true, detail: 'Device settings reset.' } });
        ont.restartDeviceAdminService.mockResolvedValue({ data: { restarted: true, detail: 'Admin service restarting.' } });

        await act(async () => root.render(renderPanel(NO_PROJECT_URL)));
        await waitUntil(() => expect(container.textContent).toContain('Device Controls & Maintenance'));

        const tray = openDetails(/Device Controls & Maintenance/);
        const advDetails = Array.from(tray.querySelectorAll('details')).find((d) =>
            /Advanced Instrument & Admin Controls/.test(d.querySelector('summary')?.textContent ?? ''),
        )!;
        expect(advDetails).toBeDefined();
        await act(async () => {
            advDetails.open = true;
            advDetails.dispatchEvent(new Event('toggle'));
        });

        await waitUntil(() => expect(ont.fetchPositionOutputDirectories).toHaveBeenCalledWith('MD-105428'));
        await waitUntil(() => expect(ont.fetchPositionAnalysisState).toHaveBeenCalledWith('MD-105428'));
        await waitUntil(() => expect(advDetails.textContent).toContain('/var/lib/minknow/data/reads'));
        await waitUntil(() => expect(advDetails.textContent).toContain('Analysis pipeline: Enabled'));

        // Update Reads Directory
        const readsInput = advDetails.querySelector<HTMLInputElement>('[aria-label="Reads output directory"]')!;
        await setInputValue(readsInput, '/data/ont/reads');
        await act(async () => findButton('Update Reads Directory', advDetails)!.click());
        await waitUntil(() => expect(ont.setPositionReadsDirectory).toHaveBeenCalledWith('MD-105428', '/data/ont/reads'));

        // Operator Log Note
        const sevSelect = advDetails.querySelector<HTMLSelectElement>('[aria-label="Log note severity"]')!;
        const noteInput = advDetails.querySelector<HTMLInputElement>('[aria-label="Operator log note message"]')!;
        await setSelectValue(sevSelect, 'warning');
        await setInputValue(noteInput, 'Flow cell primed');
        await act(async () => findButton('Send Log Note', advDetails)!.click());
        await waitUntil(() => expect(ont.sendPositionLogNote).toHaveBeenCalledWith('MD-105428', { message: 'Flow cell primed', severity: 'warning' }));

        // Bias Voltage & Sample Rate
        const biasInput = advDetails.querySelector<HTMLInputElement>('[aria-label="Manual bias voltage (mV)"]')!;
        await setInputValue(biasInput, '-180');
        await act(async () => findButton('Set Bias Voltage', advDetails)!.click());
        await waitUntil(() => expect(ont.setPositionBiasVoltage).toHaveBeenCalledWith('MD-105428', -180));

        const rateInput = advDetails.querySelector<HTMLInputElement>('[aria-label="Manual sample rate (Hz)"]')!;
        await setInputValue(rateInput, '4000');
        await act(async () => findButton('Set Sample Rate', advDetails)!.click());
        await waitUntil(() => expect(ont.setPositionSampleRate).toHaveBeenCalledWith('MD-105428', 4000));

        // Analysis Pipeline Toggle & Dump State
        await act(async () => findButton('Disable Analysis Pipeline', advDetails)!.click());
        await waitUntil(() => expect(ont.setPositionAnalysisState).toHaveBeenCalledWith('MD-105428', false));

        await act(async () => findButton('Dump Device State', advDetails)!.click());
        await waitUntil(() => expect(ont.dumpPositionState).toHaveBeenCalledWith('MD-105428'));

        // Reset Settings & Restart Admin Service
        await act(async () => findButton('Reset Device Settings', advDetails)!.click());
        await waitUntil(() => expect(ont.resetPositionDeviceSettings).toHaveBeenCalledWith('MD-105428'));

        await act(async () => findButton('Restart Device Admin Service', advDetails)!.click());
        await waitUntil(() => expect(ont.restartDeviceAdminService).toHaveBeenCalledTimes(1));
    });

    it('wires the new MinKNOW gap API client functions to the exact backend endpoints and payloads', async () => {
        const actual = await vi.importActual<typeof import('../../src/lib/api')>('../../src/lib/api');
        const getSpy = vi.spyOn(actual.api, 'get').mockResolvedValue({ data: {} });
        const postSpy = vi.spyOn(actual.api, 'post').mockResolvedValue({ data: {} });

        await actual.fetchOntPositionOutputDirectories('MD-105428');
        expect(getSpy).toHaveBeenCalledWith('/api/ont/positions/MD-105428/output-directories');
        await actual.setOntPositionReadsDirectory('MD-105428', '/data/reads');
        expect(postSpy).toHaveBeenCalledWith('/api/ont/positions/MD-105428/reads-directory', { path: '/data/reads' });
        await actual.clearOntPositionHistory('MD-105428', { clear_all: true });
        expect(postSpy).toHaveBeenCalledWith('/api/ont/positions/MD-105428/clear-history', { clear_all: true });
        await actual.sendOntPositionLogNote('MD-105428', { message: 'hi', severity: 'info' });
        expect(postSpy).toHaveBeenCalledWith('/api/ont/positions/MD-105428/log-note', { message: 'hi', severity: 'info' });
        await actual.dumpOntPositionState('MD-105428');
        expect(postSpy).toHaveBeenCalledWith('/api/ont/positions/MD-105428/dump-state', {});
        await actual.setOntPositionBiasVoltage('MD-105428', -180);
        expect(postSpy).toHaveBeenCalledWith('/api/ont/positions/MD-105428/bias-voltage', { bias_voltage: -180 });
        await actual.setOntPositionSampleRate('MD-105428', 4000);
        expect(postSpy).toHaveBeenCalledWith('/api/ont/positions/MD-105428/sample-rate', { sample_rate: 4000 });
        await actual.resetOntPositionDeviceSettings('MD-105428');
        expect(postSpy).toHaveBeenCalledWith('/api/ont/positions/MD-105428/reset-settings', { confirm: true });
        await actual.fetchOntPositionAnalysisState('MD-105428');
        expect(getSpy).toHaveBeenCalledWith('/api/ont/positions/MD-105428/analysis-state');
        await actual.setOntPositionAnalysisState('MD-105428', false);
        expect(postSpy).toHaveBeenCalledWith('/api/ont/positions/MD-105428/analysis-state', { enable: false });
        await actual.restartOntDeviceAdminService();
        expect(postSpy).toHaveBeenCalledWith('/api/ont/devices/restart-admin', { confirm: true });
    });
});
