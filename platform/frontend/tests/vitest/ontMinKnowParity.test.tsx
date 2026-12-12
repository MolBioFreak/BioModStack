import React, { act } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { OntLiveDevice } from '../../src/lib/api';

if (!('IS_REACT_ACT_ENVIRONMENT' in globalThis)) {
    Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', { configurable: true, value: true });
}

const ont = vi.hoisted(() => ({
    fetchDevice: vi.fn(),
    fetchOptions: vi.fn(),
    fetchNotifications: vi.fn(),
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
    fetchRunOutputFiles: vi.fn(),
    fetchNucleotideSequences: vi.fn(),
}));

vi.mock('../../src/lib/api', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../src/lib/api')>();
    return {
        ...actual,
        fetchOntDeviceStatus: ont.fetchDevice,
        fetchOntProtocolOptions: ont.fetchOptions,
        fetchOntNotifications: ont.fetchNotifications,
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
        fetchOntRunOutputFiles: ont.fetchRunOutputFiles,
        fetchNucleotideSequences: ont.fetchNucleotideSequences,
        fetchOntFlowCellChecks: vi.fn().mockResolvedValue({ data: { position: 'MD-105428', checks: [], fake_or_demo_devices: false } }),
        fetchOntHardwareChecks: vi.fn().mockResolvedValue({ data: { hardware_checks: [], fake_or_demo_devices: false } }),
        fetchOntPositionMinknowRuns: vi.fn().mockResolvedValue({ data: { position: 'MD-105428', runs: [], fake_or_demo_devices: false } }),
        fetchOntPositionActiveRunLive: vi.fn().mockResolvedValue({ data: { run_id: 'ext', status: 'running', available: false } }),
        fetchMolBioNgsSummaries: vi.fn().mockResolvedValue({ items: [{ id: 'sample-1', current_revision_id: 'rev-1' }], next_cursor: null, total: 1 }),
        fetchOntRawSignalCapabilities: vi.fn().mockResolvedValue(null),
        fetchOntExternalPod5Candidates: vi.fn().mockResolvedValue({ candidates: [] }),
    };
});

import { GlobalExperimentProvider } from '../../src/components/experiments/GlobalExperimentContext';
import { listNativeProjectWorkspaces } from '../../src/lib/nativeProjectWorkspace';
vi.mock('../../src/lib/nativeProjectWorkspace', () => ({ listNativeProjectWorkspaces: vi.fn() }));
import { OntInstrumentPanel } from '../../src/components/ngs/OntInstrumentPanel';

const PROJECT_URL = '/ngs?section=instrument&workspace_id=workspace-test&global_experiment_id=g1&domain_experiment_id=domain-experiment-test';

const baseMk1dDevice: OntLiveDevice = {
    position: 'MD-105428', device_type: 'mk1d', device_id: 'MD-105428', is_simulated: false,
    state: 'READY', device_state: 'DEVICE_READY', running: false, available_for_run: true,
    protocol_state: 'PROTOCOL_IDLE', fake_or_demo_device: false,
    flow_cell: { present: true, flow_cell_id: 'FAX12345', product_code: 'FLO-MIN114', sample_rate: 5000, channel_count: 512, wells_per_channel: 4 },
};

const baseOptionsResponse = {
    data: {
        position: 'MD-105428', can_start: true, blockers: [], flow_cell_present: true, basecalling_enabled: true,
        available_kits: ['SQK-LSK114'], expansion_kit_catalog: [], output_subdirectories: [],
        kit_catalog: [{ id: 'SQK-LSK114', filters: ['DNA'], is_barcoding: false, expansion_kits: [] }],
        options: [{
            option_id: 'ont-option-parity', option_receipt_id: 'ont-preflight-parity', expires_at: '2026-12-31T00:00:00Z',
            protocol_label: 'DNA Sequencing R10.4.1', basecalling_enabled: true, channel_count: 512,
            output_policy_id: 'ont-output-policy-safe', output_policy_label: 'Server output policy',
            barcoding_supported: false, barcoding_kits_for_selection: [],
            basecalling_choices: [
                { quality: 'hac', default: true, default_min_qscore: 9, versions: ['v5.0.0'], duplex_supported: true, modified_bases: [] },
                { quality: 'sup', default: false, default_min_qscore: 10, versions: ['v5.0.0'], duplex_supported: true, modified_bases: [] },
            ],
        }],
        fake_or_demo_devices: false as const,
    },
};

const durableIntent = {
    id: 'ont-run-parity-001', position: 'MD-105428', status: 'armed', observed_generation: 1,
    handoff_ready: false, output_summary: { fastq: 0, pod5: 0, bam: 0 }, events: [], fake_or_demo_devices: false as const,
};

let container: HTMLDivElement;
let root: Root;
let client: QueryClient;

async function flush() {
    await act(async () => {
        await new Promise((r) => setTimeout(r, 0));
        await Promise.resolve();
    });
}

async function waitUntil(assertion: () => void, attempts = 15) {
    for (let i = 0; i < attempts; i += 1) {
        try { assertion(); return; } catch { await flush(); }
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
    return Array.from(scope.querySelectorAll('button')).find((b) => {
        const content = (b.textContent ?? '').trim();
        return typeof text === 'string' ? content === text : text.test(content);
    });
}

function findControlByLabel<T extends HTMLInputElement | HTMLSelectElement>(labelPattern: RegExp, scope: ParentNode = container): T {
    const match = Array.from(scope.querySelectorAll('label')).find((l) => labelPattern.test((l.textContent ?? '').trim()));
    if (!match) throw new Error(`Missing label ${labelPattern}`);
    const control = match.querySelector<T>('input, select');
    if (!control) throw new Error(`Missing control for ${labelPattern}`);
    return control;
}

async function setInputValue(el: HTMLInputElement, value: string) {
    await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, value);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
    });
}

async function setSelectValue(el: HTMLSelectElement, value: string) {
    await act(async () => { el.value = value; el.dispatchEvent(new Event('change', { bubbles: true })); });
}

async function setCheckbox(el: HTMLInputElement, checked: boolean) {
    if (el.checked !== checked) await act(async () => { el.click(); });
}

function openDetails(summaryText: RegExp, scope: ParentNode = container): HTMLDetailsElement {
    const d = Array.from(scope.querySelectorAll('details')).find((el) => summaryText.test((el.querySelector('summary')?.textContent ?? '').trim()));
    if (!d) throw new Error(`Missing details ${summaryText}`);
    d.open = true;
    return d;
}

beforeEach(() => {
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    for (const fn of Object.values(ont)) fn.mockReset();
    ont.fetchDevice.mockResolvedValue({ data: { implementation_status: 'configured', live_devices: [baseMk1dDevice], fake_or_demo_devices: false } });
    ont.fetchOptions.mockResolvedValue(baseOptionsResponse);
    ont.fetchNotifications.mockResolvedValue({ data: { notifications: [], fake_or_demo_devices: false } });
    ont.fetchRuns.mockResolvedValue([]);
    ont.fetchRunGeneration.mockResolvedValue(null);
    ont.fetchLive.mockResolvedValue({ data: { run_id: 'run-default', status: 'running', available: false } });
    ont.uploadFile.mockImplementation(async (dir: string, file: File) => ({ data: { path: `${dir}/${file.name}` } }));
    ont.createIntent.mockResolvedValue({ data: durableIntent });
    ont.startIntent.mockResolvedValue({ data: { ...durableIntent, status: 'running' } });

    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(['global-workspaces'], [{ id: 'workspace-test', name: 'Workspace Test' }]);
    client.setQueryData(['global-experiments', 'workspace-test'], [{ id: 'g1', workspace_id: 'workspace-test' }]);
    client.setQueryData(['molbio-ngs-project-domain-experiments', 'workspace-test'], [{ project_id: 'workspace-test', global_experiment_id: 'g1', domain_experiment_id: 'domain-experiment-test' }]);
    client.setQueryData(['ngs-molbio-binding', 'workspace-test', 'g1', 'domain-experiment-test'], {});
    vi.mocked(listNativeProjectWorkspaces).mockResolvedValue([{ globalExperimentId: 'g1', domainExperimentId: 'domain-experiment-test', label: 'domain-experiment-test' }]);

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

describe('ONT MinKNOW parity — Core Contract Behavior (F-03, F-08, F-09, F-13, F-16, F-18, F-19, Contract C)', () => {
    it('serializes F-03 mutually exclusive batching, F-09 splitFilesByBarcode default/false, F-18 no read_splitting, and Run-Until criteria', async () => {
        await act(async () => root.render(renderPanel(PROJECT_URL)));
        await waitUntil(() => expect(container.querySelector('[aria-label="Basecalling accuracy"]')).not.toBeNull());

        const bcBox = container.querySelector('[data-testid="ont-live-basecalling"]')!;
        await setSelectValue(bcBox.querySelector<HTMLSelectElement>('[aria-label="Basecalling accuracy"]')!, 'sup');
        await setCheckbox(bcBox.querySelector<HTMLInputElement>('[aria-label="Enable duplex basecalling"]')!, true);
        const advBc = openDetails(/Advanced basecalling & read filtering/i, bcBox);
        expect(advBc.textContent).not.toMatch(/read splitting/i);
        await setInputValue(findControlByLabel<HTMLInputElement>(/Min duplex Q-score/i, advBc), '15');
        await setCheckbox(findControlByLabel<HTMLInputElement>(/Estimate poly\(A\) tail length/i, advBc), true);

        const runUntilDetails = openDetails(/Run Limits — Run-Until/i);
        await setInputValue(findControlByLabel<HTMLInputElement>(/Estimated bases \(Gb\)/i, runUntilDetails), '4');
        await act(async () => findButton('Auto-Pause Criteria', runUntilDetails)!.click());
        await setInputValue(findControlByLabel<HTMLInputElement>(/Pause after runtime \(hours\)/i, runUntilDetails), '2');

        const outputDetails = openDetails(/Output & Storage/i);
        const splitFastqBam = findControlByLabel<HTMLInputElement>(/Split FASTQ\/BAM by barcode/i, outputDetails);
        expect(splitFastqBam.checked).toBe(true);
        await setCheckbox(splitFastqBam, false);
        await setInputValue(outputDetails.querySelector<HTMLInputElement>('[aria-label="POD5 reads per file"]')!, '4000');
        await setSelectValue(outputDetails.querySelector<HTMLSelectElement>('[aria-label="FASTQ batch size mode"]')!, 'bases');
        await setInputValue(outputDetails.querySelector<HTMLInputElement>('[aria-label="FASTQ bases per batch"]')!, '500000');
        await setInputValue(outputDetails.querySelector<HTMLInputElement>('[aria-label="Output subdirectory name"]')!, 'parity_run_01');

        const startBtn = findButton('Start sequencing')!;
        await waitUntil(() => expect(startBtn.disabled).toBe(false));
        await act(async () => startBtn.click());
        await waitUntil(() => expect(ont.createIntent).toHaveBeenCalledTimes(1));

        const [, payload] = ont.createIntent.mock.calls[0];
        expect(payload.basecalling).toMatchObject({ quality: 'sup', duplex: true, min_duplex_qscore: 15, estimate_poly_a: true });
        expect(payload.basecalling).not.toHaveProperty('enable_read_splitting');
        expect(payload.run_until).toEqual({ stop_criteria: { estimated_bases: 4_000_000_000 }, pause_criteria: { runtime_seconds: 7200 } });
        expect(payload.output).toMatchObject({
            split_files_by_barcode: false,
            pod5_reads_per_file: 4000,
            fastq_bases_per_batch: 500000,
            output_subdirectory: 'parity_run_01',
        });
        expect(payload.output).not.toHaveProperty('pod5_bases_per_batch');
        expect(payload.output).not.toHaveProperty('fastq_reads_per_file');
    });

    it('falls back to estimated_n50 when basecalled_n50 == 0 and displays modal Q & writer produced bytes (F-08, F-13)', async () => {
        const baseLive = {
            run_id: 'active-n50-1', status: 'running', available: true, basecalling_enabled: true,
            totals: { read_count: 1000, basecalled_pass_read_count: 850, basecalled_fail_read_count: 150, basecalled_pass_bases: 3_200_000, basecalled_fail_bases: 150_000, estimated_selected_bases: 3_350_000 },
            charts: { pore_activity: [], cumulative: [], q_scores: { buckets: [{ start: 8, end: 12, value: 300 }, { start: 12, end: 18, value: 900 }], modal_q_score: 14.2 } },
            writer_throughput: { bytes_written: 2_500_000_000, reads_written: 12000, bytes_to_write_produced: 2_600_000_000, bytes_to_write_failed: 0 },
        };
        ont.fetchRuns.mockResolvedValue([{ run_id: 'active-n50-1', position_id: 'MD-105428', status: 'running', experiment_group: 'domain-experiment-test', observed_generation: 1, can_stop: true }]);
        ont.fetchLive.mockResolvedValue({ data: { ...baseLive, read_length_n50: { estimated_n50: 3200, basecalled_n50: 4600 } } });

        await act(async () => root.render(renderPanel(PROJECT_URL)));
        await waitUntil(() => expect(container.querySelector('[data-testid="ont-live-n50"]')?.textContent).toContain('4.6 kb'));
        expect(container.querySelector('[data-testid="ont-live-n50"]')!.textContent).toContain('Read N50 (basecalled)');

        ont.fetchLive.mockResolvedValue({ data: { ...baseLive, read_length_n50: { estimated_n50: 3200, basecalled_n50: 0 } } });
        await act(async () => { await client.refetchQueries({ queryKey: ['ont-instrument-run-live', 'active-n50-1'] }); });
        await waitUntil(() => expect(container.querySelector('[data-testid="ont-live-n50"]')?.textContent).toContain('Read N50 (estimated)'));
        expect(container.querySelector('[data-testid="ont-live-n50"]')!.textContent).toContain('3.2 kb');
        expect(container.textContent).toContain('Modal Q14.2');
        expect(container.textContent).toContain('Produced:');
        expect(container.textContent).not.toContain('Files written:');
    });

    it('executes mid-run controls and live Run-Until edit/apply (F-19)', async () => {
        ont.fetchRuns.mockResolvedValue([{ run_id: 'active-run-1', position_id: 'MD-105428', status: 'running', experiment_group: 'domain-experiment-test', observed_generation: 1, can_stop: true }]);
        ont.fetchLive.mockResolvedValue({ data: { run_id: 'active-run-1', status: 'running', available: true, basecalling_enabled: true, can_pause: true, can_trigger_mux_scan: true, totals: { read_count: 100, basecalled_pass_read_count: 80, basecalled_fail_read_count: 20, basecalled_pass_bases: 320_000, basecalled_fail_bases: 20_000, estimated_selected_bases: 340_000 } } });
        ont.pauseRun.mockResolvedValue({ data: { ...durableIntent, id: 'active-run-1', status: 'paused' } });
        ont.stopRun.mockResolvedValue({ data: { ...durableIntent, id: 'active-run-1', status: 'stopped' } });
        ont.fetchRunUntil.mockResolvedValue({ data: { stop_criteria: { estimated_bases: 5_000_000_000 }, pause_criteria: { runtime_seconds: 3600 } } });
        ont.updateRunUntil.mockResolvedValue({ data: { stop_criteria: { estimated_bases: 8_000_000_000 }, pause_criteria: { runtime_seconds: 10800 } } });

        await act(async () => root.render(renderPanel(PROJECT_URL)));
        await waitUntil(() => expect(findButton('Pause')).toBeDefined());
        await act(async () => findButton('Pause')!.click());
        await waitUntil(() => expect(ont.pauseRun).toHaveBeenCalledWith('active-run-1'));

        const liveCard = container.querySelector('[data-testid="ont-run-live"]')!;
        await act(async () => findButton('Edit Run-Until', liveCard)!.click());
        await waitUntil(() => expect(liveCard.textContent).toContain('Live Run-Until Criteria'));
        await waitUntil(() => expect(liveCard.textContent).not.toContain('Loading current targets'));
        await flush();
        const estInputs = Array.from(liveCard.querySelectorAll('label')).filter((l) => /Estimated bases \(Gb\)/i.test(l.textContent ?? '')).map((l) => l.querySelector<HTMLInputElement>('input')!);
        const runtimeInputs = Array.from(liveCard.querySelectorAll('label')).filter((l) => /^Runtime \(hours\)/i.test((l.textContent ?? '').trim())).map((l) => l.querySelector<HTMLInputElement>('input')!);
        await setInputValue(estInputs[0], '8');
        await setInputValue(runtimeInputs[1], '3');
        await act(async () => findButton('Apply Run-Until', liveCard)!.click());
        await waitUntil(() => expect(ont.updateRunUntil).toHaveBeenCalledWith('active-run-1', {
            stop_criteria: expect.objectContaining({ estimated_bases: 8_000_000_000 }),
            pause_criteria: expect.objectContaining({ runtime_seconds: 10800 }),
        }));

        await act(async () => findButton('Stop options')!.click());
        await setSelectValue(container.querySelector<HTMLSelectElement>('[aria-label="Stop data action"]')!, 'keep_all_data');
        await act(async () => findButton('Confirm Stop')!.click());
        await waitUntil(() => expect(ont.stopRun).toHaveBeenCalledWith('active-run-1', 'keep_all_data'));
    });

    it('renders 12-reason end-reason breakdown and confined output browser in OntRunLiveStats (F-16)', async () => {
        const { default: OntRunLiveStats } = await import('../../src/components/ngs/OntRunLiveStats');
        ont.fetchLive.mockResolvedValue({
            data: {
                run_id: 'ont-run-42', status: 'running', available: true, basecalling_enabled: true,
                totals: { read_count: 1000, basecalled_pass_read_count: 850, basecalled_fail_read_count: 150, basecalled_pass_bases: 3_200_000, basecalled_fail_bases: 150_000, estimated_selected_bases: 3_350_000 },
                end_reason_breakdown: [
                    { code: 5, key: 'signal_positive', label: 'Signal positive (normal read end)', category: 'normal_signal', read_count: 750, pass_reads: 700, fail_reads: 50, pass_bases: 3_000_000, fail_bases: 100_000, estimated_bases: 3_100_000, fraction_of_reads: 0.75 },
                    { code: 7, key: 'data_service_unblock_mux_change', label: 'Adaptive sampling unblock', category: 'adaptive_unblock', read_count: 250, pass_reads: 150, fail_reads: 100, pass_bases: 200_000, fail_bases: 50_000, estimated_bases: 250_000, fraction_of_reads: 0.25 },
                ],
            },
        });
        ont.fetchRunOutputFiles.mockResolvedValue({
            data: {
                run_id: 'ont-run-42', position: 'MD-105428', available: true, current_subpath: '', parent_subpath: null,
                directories: [{ name: 'fastq_pass', subpath: 'fastq_pass', directory_count: 1, file_count: 4 }],
                files: [{ name: 'final_summary.txt', subpath: 'final_summary.txt', kind: 'summary', bytes: 2048, mtime_epoch: 1764500000 }],
                total_entries: 2, truncated: false,
            },
        });
        const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        await act(async () => { root.render(<QueryClientProvider client={qc}><OntRunLiveStats runId="ont-run-42" mode="active" /></QueryClientProvider>); });
        await waitUntil(() => expect(container.textContent).toContain('Adaptive sampling unblock'));
        expect(container.textContent).toContain('data_service_unblock_mux_change');
        await act(async () => findButton('Output Files')!.click());
        await waitUntil(() => expect(ont.fetchRunOutputFiles).toHaveBeenCalledWith('ont-run-42', undefined));
        await waitUntil(() => expect(container.textContent).toContain('fastq_pass/'));
    });

    it('picks a MolBio library reference in OntRunSetupAdaptiveAlignmentSection (Contract C)', async () => {
        const { default: OntRunSetupAdaptiveAlignmentSection } = await import('../../src/components/ngs/OntRunSetupAdaptiveAlignmentSection');
        ont.fetchNucleotideSequences.mockResolvedValue({ data: [{ id: 'seq-puc19', name: 'pUC19-GFP', length: 3420, sequence_type: 'dna', is_circular: true }] });
        const onSelectMolbio = vi.fn();
        await act(async () => {
            root.render(
                <OntRunSetupAdaptiveAlignmentSection
                    hasActiveBasecalling={true} basecallingEnabled={true} barcodingKit={false}
                    activeAdaptiveMode="enrich" adaptiveNeedsReference={true} adaptiveReference={null} adaptiveMolbioRef={null}
                    adaptiveBed={null} adaptiveValidation={{ loading: false, result: null, error: null }}
                    adaptiveFirstChannel="" adaptiveLastChannel="" skipRejectedReads={false} adaptiveError=""
                    balanceBarcodesText="" balanceAfterSeconds="" balanceMinPercent=""
                    onChangeAdaptiveMode={vi.fn()} onChangeAdaptiveReference={vi.fn()} onChangeAdaptiveMolbioRef={onSelectMolbio}
                    onChangeAdaptiveBed={vi.fn()} onValidateAdaptive={vi.fn()} onChangeAdaptiveFirstChannel={vi.fn()}
                    onChangeAdaptiveLastChannel={vi.fn()} onChangeSkipRejectedReads={vi.fn()}
                    onChangeBalanceBarcodesText={vi.fn()} onChangeBalanceAfterSeconds={vi.fn()} onChangeBalanceMinPercent={vi.fn()}
                    alignReference={null} alignMolbioRef={null} alignValidation={{ loading: false, result: null, error: null }}
                    filterUnaligned={false} onChangeAlignReference={vi.fn()} onChangeAlignMolbioRef={vi.fn()}
                    onChangeAlignBed={vi.fn()} onValidateAlignment={vi.fn()} onChangeFilterUnaligned={vi.fn()}
                />,
            );
        });
        await act(async () => container.querySelector<HTMLButtonElement>('[aria-label="Pick adaptive sampling reference from MolBio library"]')!.click());
        await waitUntil(() => expect(container.textContent).toContain('pUC19-GFP'));
        const seqBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('pUC19-GFP'))!;
        await act(async () => seqBtn.click());
        expect(onSelectMolbio).toHaveBeenCalledWith(expect.objectContaining({ id: 'seq-puc19', name: 'pUC19-GFP', length: 3420 }));
    });
});
