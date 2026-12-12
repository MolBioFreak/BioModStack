import React, { act, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DiagnosticsMenu } from '../../src/components/layout/DiagnosticsMenu';
import { DesktopPathBrowseButton } from '../../src/components/ui/DesktopPathBrowseButton';
import { BasecallingSection } from '../../src/features/ngs/nanopore/BasecallingSection';
import { JobInputSection } from '../../src/features/ngs/nanopore/JobInputSection';
import { OverviewBottomSection } from '../../src/features/results/components/OverviewBottomSection';
import { ResultsViewContext } from '../../src/features/results/resultsViewContext';
import type { ResultsViewModel } from '../../src/features/results/hooks/useResultsViewModel';
import {
    notifyDesktopIfAvailable,
    type BioModStackDesktopBridge,
} from '../../src/runtime/desktopShell';
import { DesktopShellNotifications } from '../../src/runtime/DesktopShellNotifications';
import type { UiShellContext } from '../../src/runtime/uiDiagnostics';

vi.mock('../../src/components/ngs/Pod5Upload', () => ({
    Pod5Upload: () => null,
}));
vi.mock('../../src/components/ngs/RawSignalPod5Input', () => ({
    RawSignalPod5Input: () => null,
}));
vi.mock('../../src/components/ngs/BarcodeSampleSheet', () => ({
    BarcodeSampleSheet: () => null,
}));

let host: HTMLDivElement | null = null;
let root: Root | null = null;
let queryClient: QueryClient | null = null;

function makeJsonResponse(body: unknown, status = 200): Response {
    return new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
    });
}

function createMockTauriBridge(overrides: Partial<BioModStackDesktopBridge> = {}): BioModStackDesktopBridge {
    const defaultContext: UiShellContext = {
        shell: 'tauri-v2',
        shellVersion: '0.2.0',
        runtimeMode: 'dev',
        frontendOrigin: 'http://127.0.0.1:18082',
        routerBasename: '/',
        windowUrl: 'http://127.0.0.1:18082/',
        browserUrl: 'http://127.0.0.1:18082/',
        hideToTray: false,
        zoomFactor: 1,
        lastRoute: '/results',
    };

    return {
        shell: 'tauri-v2',
        getShellContext: vi.fn(async () => defaultContext),
        switchRuntime: vi.fn(async (runtimeMode) => ({
            ...defaultContext,
            runtimeMode,
        })),
        startRuntimeTarget: vi.fn(async () => ({ ok: true, message: 'started' })),
        serviceStatus: vi.fn(async () => ({ overall_state: 'running' })),
        serviceAction: vi.fn(async () => ({ ok: true, message: 'ok' })),
        toolsStatus: vi.fn(async () => ({ tools: [] })),
        runBackup: vi.fn(async () => ({ ok: true, message: 'backup ok' })),
        openControlPanel: vi.fn(async () => undefined),
        openInBrowser: vi.fn(async (url?: string) => url ?? 'http://127.0.0.1:18082/'),
        openResultsDir: vi.fn(async () => '/tmp/bms-results'),
        openLogsDir: vi.fn(async () => '/tmp/bms-logs'),
        openDownloadsDir: vi.fn(async () => '/tmp/bms-downloads'),
        revealPath: vi.fn(async (path: string) => path),
        pickLocalPaths: vi.fn(async () => []),
        notify: vi.fn(async () => undefined),
        setZoom: vi.fn(async (factor: number) => factor),
        getZoom: vi.fn(async () => 1),
        recordRoute: vi.fn(async () => undefined),
        toggleFindBar: vi.fn(() => undefined),
        ...overrides,
    };
}

function clearDesktopGlobals() {
    delete window.biomodstack;
    delete window.cordova;
    delete window.__BMS_API_BASE_URL__;
    delete window.__BMS_ROUTER_BASENAME__;
}

async function flushMicrotasks(turns = 3) {
    for (let i = 0; i < turns; i += 1) {
        await act(async () => {
            await Promise.resolve();
        });
    }
}

async function mountNode(node: React.ReactElement) {
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);
    await act(async () => {
        root?.render(node);
    });
    await flushMicrotasks();
}

function findButtonByText(label: string): HTMLButtonElement | undefined {
    return Array.from(host?.querySelectorAll('button') ?? []).find(
        (button) => button.textContent?.trim() === label,
    );
}

function makeResultsViewModel(outputDir: string | null): ResultsViewModel {
    return {
        runAntibodyAnalysis: { mutate: vi.fn() },
        antibodyAnalysisBusy: false,
        overviewAnalysisItems: [],
        overviewAnalysisCounts: { cached: 0, running: 0, missing: 0, attention: 0 },
        runMissingOverviewAnalyses: vi.fn(),
        runOverviewAnalysisItem: vi.fn(),
        showOverviewAnalysisMenu: false,
        setShowOverviewAnalysisMenu: vi.fn(),
        selectedDesignId: null,
        overviewAnalysisActionErrors: {},
        overviewAnalysisMenuRef: { current: null },
        isPostRFantibodyReview: false,
        designs: [],
        selectedDesign: null,
        tableReviewCapabilities: { antibody: false },
        reviewBackboneRows: [],
        activeJob: {
            id: 'job-ab-1',
            name: 'HER2 Nanobody Screen',
            model_id: 'rfantibody',
            mode: 'antibody_denovo',
            status: 'completed',
            output_dir: outputDir,
        },
        preferredAnalysisLens: 'default',
        selectedDesignSource: 'default',
        antibodyHasAnnotation: false,
    } as unknown as ResultsViewModel;
}

beforeEach(() => {
    clearDesktopGlobals();
    window.history.replaceState({}, '', '/');
    queryClient = new QueryClient({
        defaultOptions: {
            queries: { retry: false },
        },
    });
});

afterEach(async () => {
    if (root) {
        await act(async () => {
            root?.unmount();
        });
        root = null;
    }
    host?.remove();
    host = null;
    queryClient?.clear();
    queryClient = null;
    clearDesktopGlobals();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

describe('desktopShell QOL helpers and DiagnosticsMenu Downloads button', () => {
    it('safely notifies via bridge inside Tauri and returns false outside Tauri or on bridge error', async () => {
        expect(await notifyDesktopIfAvailable('Job Completed', 'Done')).toBe(false);

        const bridge = createMockTauriBridge();
        window.biomodstack = bridge;
        expect(await notifyDesktopIfAvailable('Job Completed', 'Run A completed.')).toBe(true);
        expect(bridge.notify).toHaveBeenCalledWith('Job Completed', 'Run A completed.');

        window.biomodstack = createMockTauriBridge({
            notify: vi.fn(async () => {
                throw new Error('Notification permission denied');
            }),
        });
        expect(await notifyDesktopIfAvailable('Job Failed', 'Run B failed.')).toBe(false);
    });

    it('renders Downloads button in DiagnosticsMenu when openDownloadsDir is available in Tauri', async () => {
        vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
            const url = typeof input === 'string' ? input : input.toString();
            if (url.includes('/api/health')) {
                return makeJsonResponse({ status: 'healthy', build: { revision: 'rev-qol' } });
            }
            if (url.includes('/api/tailnet-environment/status')) {
                return makeJsonResponse({ detail: 'not configured' }, 404);
            }
            return makeJsonResponse({});
        }));

        const bridge = createMockTauriBridge();
        window.biomodstack = bridge;

        await mountNode(<DiagnosticsMenu />);
        const trigger = host?.querySelector<HTMLButtonElement>('button[title="Diagnostics"]');
        await act(async () => {
            trigger?.click();
        });
        await flushMicrotasks();

        const downloadsBtn = findButtonByText('Downloads');
        expect(downloadsBtn).toBeTruthy();

        await act(async () => {
            downloadsBtn?.click();
        });
        await flushMicrotasks();
        expect(bridge.openDownloadsDir).toHaveBeenCalledTimes(1);
        expect(host?.textContent).toContain('/tmp/bms-downloads');
    });

    it('hides Downloads button when bridge omits openDownloadsDir', async () => {
        vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
            const url = typeof input === 'string' ? input : input.toString();
            if (url.includes('/api/health')) {
                return makeJsonResponse({ status: 'healthy' });
            }
            if (url.includes('/api/tailnet-environment/status')) {
                return makeJsonResponse({ detail: 'not configured' }, 404);
            }
            return makeJsonResponse({});
        }));

        window.biomodstack = createMockTauriBridge({ openDownloadsDir: undefined });

        await mountNode(<DiagnosticsMenu />);
        const trigger = host?.querySelector<HTMLButtonElement>('button[title="Diagnostics"]');
        await act(async () => {
            trigger?.click();
        });
        await flushMicrotasks();

        expect(findButtonByText('Downloads')).toBeUndefined();
    });
});

describe('DesktopPathBrowseButton and NGS/ONT path picker wiring', () => {
    it('renders nothing in plain browser and invokes pickLocalPaths in Tauri', async () => {
        const onSelect = vi.fn();
        await mountNode(
            <DesktopPathBrowseButton
                directory
                title="Select POD5 Folder"
                defaultPath="/data/raw"
                onSelect={onSelect}
            />,
        );
        expect(host?.innerHTML).toBe('');

        await act(async () => {
            root?.unmount();
        });
        root = null;
        host?.remove();
        host = null;

        const pickLocalPaths = vi.fn(async () => ['/workspace/sequencing/pod5_pass']);
        window.biomodstack = createMockTauriBridge({ pickLocalPaths });

        await mountNode(
            <DesktopPathBrowseButton
                directory
                title="Select POD5 Folder"
                defaultPath="/data/raw"
                onSelect={onSelect}
            />,
        );
        const browseBtn = findButtonByText('Browse…');
        expect(browseBtn).toBeTruthy();

        await act(async () => {
            browseBtn?.click();
        });
        await flushMicrotasks();

        expect(pickLocalPaths).toHaveBeenCalledWith({
            directory: true,
            title: 'Select POD5 Folder',
            defaultPath: '/data/raw',
        });
        expect(onSelect).toHaveBeenCalledWith(['/workspace/sequencing/pod5_pass']);
    });

    it('wires host path picker into JobInputSection POD5 and FASTQ inputs only in Tauri', async () => {
        function JobInputHarness({ initialSource }: { initialSource: 'pod5' | 'fastq' }) {
            const [pod5Dir, setPod5Dir] = useState('');
            const [fastqPath, setFastqPath] = useState('');
            return (
                <>
                    <div data-testid="captured-pod5">{pod5Dir}</div>
                    <div data-testid="captured-fastq">{fastqPath}</div>
                    <JobInputSection
                        jobName="Run 1"
                        onJobNameChange={vi.fn()}
                        executionTargetId={null}
                        inputSource={initialSource}
                        effectiveDoradoDevice="cuda:0"
                        pinnedGpus={[]}
                        onPinnedGpusChange={vi.fn()}
                        gpuOptions={[]}
                        inputOptions={[{ key: initialSource, label: initialSource.toUpperCase() }]}
                        selectedInputKey={initialSource}
                        rawSignalOrigin={false}
                        onSelectInputOption={vi.fn()}
                        exactDomainExperimentId={null}
                        pod5Dir={pod5Dir}
                        onPod5DirChange={setPod5Dir}
                        pod5Uploading={false}
                        onPod5UploadingChange={vi.fn()}
                        bamPath=""
                        onBamPathChange={vi.fn()}
                        fastqPath={fastqPath}
                        onFastqPathChange={setFastqPath}
                        onOpenPathPicker={vi.fn()}
                    />
                </>
            );
        }

        // Plain browser: hidden
        await mountNode(<JobInputHarness initialSource="pod5" />);
        expect(host?.querySelector('[data-bms-desktop-path-browse="true"]')).toBeNull();

        await act(async () => {
            root?.unmount();
        });
        root = null;
        host?.remove();
        host = null;

        // Tauri shell: POD5 directory picker
        const pickLocalPaths = vi.fn(async () => ['/workspace/nanopore/run_42/pod5']);
        window.biomodstack = createMockTauriBridge({ pickLocalPaths });

        await mountNode(<JobInputHarness initialSource="pod5" />);
        const pod5HostBtn = host?.querySelector<HTMLButtonElement>('button[aria-label="Browse host POD5 folder"]');
        expect(pod5HostBtn).toBeTruthy();

        await act(async () => {
            pod5HostBtn?.click();
        });
        await flushMicrotasks();

        expect(pickLocalPaths).toHaveBeenCalledWith({
            directory: true,
            title: 'Select POD5 Directory',
        });
        expect(host?.querySelector('[data-testid="captured-pod5"]')?.textContent).toBe('/workspace/nanopore/run_42/pod5');

        await act(async () => {
            root?.unmount();
        });
        root = null;
        host?.remove();
        host = null;

        // Tauri shell: FASTQ file picker
        const pickFastq = vi.fn(async () => ['/workspace/nanopore/run_42/reads.fastq.gz']);
        window.biomodstack = createMockTauriBridge({ pickLocalPaths: pickFastq });

        await mountNode(<JobInputHarness initialSource="fastq" />);
        const fastqHostBtn = host?.querySelector<HTMLButtonElement>('button[aria-label="Browse host FASTQ file"]');
        expect(fastqHostBtn).toBeTruthy();

        await act(async () => {
            fastqHostBtn?.click();
        });
        await flushMicrotasks();

        expect(pickFastq).toHaveBeenCalledWith({
            title: 'Select FASTQ File',
            filters: [{ name: 'FASTQ Files', extensions: ['fastq', 'fq', 'gz'] }],
        });
        expect(host?.querySelector('[data-testid="captured-fastq"]')?.textContent).toBe('/workspace/nanopore/run_42/reads.fastq.gz');
    });

    it('wires host path picker onto BasecallingSection duplex Read pairs file text input in Tauri', async () => {
        function DuplexHarness() {
            const [duplexPairs, setDuplexPairs] = useState('');
            return (
                <BasecallingSection
                    selectedWorkflow="dna"
                    inputSource="pod5"
                    cloneValidationControlsActive={false}
                    doradoMolecule="dna"
                    doradoMode="duplex"
                    onDoradoModeChange={vi.fn()}
                    doradoModel="sup"
                    onDoradoModelChange={vi.fn()}
                    duplexPairs={duplexPairs}
                    onDuplexPairsChange={setDuplexPairs}
                    barcodeKit=""
                    onBarcodeKitChange={vi.fn()}
                    nativeBarcodeKit={false}
                    barcodeBothEnds={false}
                    onBarcodeBothEndsChange={vi.fn()}
                    sampleSheet=""
                    onSampleSheetChange={vi.fn()}
                    onSampleSheetBlockerChange={vi.fn()}
                    selectedModifications={[]}
                    onSelectedModificationsChange={vi.fn()}
                    modifiedBases="none"
                    canRunModkit={false}
                    runModkit={false}
                    onRunModkitChange={vi.fn()}
                    modkitFilterThreshold={null}
                    onModkitFilterThresholdChange={vi.fn()}
                    wfCloneBasecallerModel={undefined}
                    declaredCloneModel="dna_r10.4.1_e8.2_400bps_sup@v5.2.0"
                    onWfCloneBasecallerModelChange={vi.fn()}
                    pinnedBasecallerModel="dna_r10.4.1_e8.2_400bps_sup@v5.2.0"
                    minQscore={10}
                    onMinQscoreChange={vi.fn()}
                    bamMinMapq={0}
                    onBamMinMapqChange={vi.fn()}
                />
            );
        }

        // Hidden in browser
        await mountNode(<DuplexHarness />);
        expect(host?.querySelector('button[aria-label="Browse host read pairs file"]')).toBeNull();

        await act(async () => {
            root?.unmount();
        });
        root = null;
        host?.remove();
        host = null;

        // Visible & populates input in Tauri
        const pickLocalPaths = vi.fn(async () => ['/workspace/nanopore/run_42/duplex_pairs.txt']);
        window.biomodstack = createMockTauriBridge({ pickLocalPaths });

        await mountNode(<DuplexHarness />);
        const browseBtn = host?.querySelector<HTMLButtonElement>('button[aria-label="Browse host read pairs file"]');
        expect(browseBtn).toBeTruthy();

        await act(async () => {
            browseBtn?.click();
        });
        await flushMicrotasks();

        const input = host?.querySelector<HTMLInputElement>('input[aria-label="Read pairs file"]');
        expect(input?.value).toBe('/workspace/nanopore/run_42/duplex_pairs.txt');
    });
});

describe('OverviewBottomSection native Open Folder action', () => {
    it('hides Open Folder in plain browser and when output_dir is empty', async () => {
        await mountNode(
            <ResultsViewContext.Provider value={makeResultsViewModel('/data/results/job-ab-1')}>
                <OverviewBottomSection />
            </ResultsViewContext.Provider>,
        );
        expect(host?.textContent).toContain('/data/results/job-ab-1');
        expect(findButtonByText('Open Folder')).toBeUndefined();

        await act(async () => {
            root?.unmount();
        });
        root = null;
        host?.remove();
        host = null;

        window.biomodstack = createMockTauriBridge();
        await mountNode(
            <ResultsViewContext.Provider value={makeResultsViewModel(null)}>
                <OverviewBottomSection />
            </ResultsViewContext.Provider>,
        );
        expect(findButtonByText('Open Folder')).toBeUndefined();
    });

    it('invokes revealPath(output_dir) in Tauri and shows inline error if path is missing locally', async () => {
        const revealPath = vi.fn(async (path: string) => path);
        window.biomodstack = createMockTauriBridge({ revealPath });

        await mountNode(
            <ResultsViewContext.Provider value={makeResultsViewModel('/data/results/job-ab-1')}>
                <OverviewBottomSection />
            </ResultsViewContext.Provider>,
        );

        const openFolderBtn = findButtonByText('Open Folder');
        expect(openFolderBtn).toBeTruthy();

        await act(async () => {
            openFolderBtn?.click();
        });
        await flushMicrotasks();
        expect(revealPath).toHaveBeenCalledWith('/data/results/job-ab-1');

        revealPath.mockRejectedValueOnce(new Error('Directory does not exist on this machine'));
        await act(async () => {
            openFolderBtn?.click();
        });
        await flushMicrotasks();
        expect(host?.querySelector('[role="alert"]')?.textContent).toContain('Directory does not exist on this machine');
    });
});

describe('DesktopShellNotifications', () => {
    it('is a complete no-op with zero DOM chrome in plain browser', async () => {
        await mountNode(
            <QueryClientProvider client={queryClient!}>
                <DesktopShellNotifications />
            </QueryClientProvider>,
        );

        expect(host?.innerHTML).toBe('');

        await act(async () => {
            queryClient?.setQueryData(['jobs', 'dashboard-summary'], {
                data: { jobs: [{ id: 'job-1', name: 'Fold A', status: 'running' }] },
            });
            queryClient?.setQueryData(['jobs', 'dashboard-summary'], {
                data: { jobs: [{ id: 'job-1', name: 'Fold A', status: 'completed' }] },
            });
        });
        await flushMicrotasks();
        expect(host?.innerHTML).toBe('');
    });

    it('never spams on initial load and fires once on running -> completed and queued -> failed transitions', async () => {
        const notify = vi.fn(async () => undefined);
        window.biomodstack = createMockTauriBridge({ notify });

        // Pre-populated cache before mount must NOT notify
        queryClient?.setQueryData(['jobs', 'preloaded'], {
            data: {
                jobs: [
                    { id: 'job-old-done', name: 'Preloaded Done', status: 'completed' },
                    { id: 'job-pre-running', name: 'Preloaded Running', model_id: 'boltz2', status: 'running' },
                ],
            },
        });

        await mountNode(
            <QueryClientProvider client={queryClient!}>
                <DesktopShellNotifications />
            </QueryClientProvider>,
        );
        expect(host?.innerHTML).toBe('');
        expect(notify).not.toHaveBeenCalled();

        // First live fetch after mount with already-terminal jobs must NOT notify
        await act(async () => {
            queryClient?.setQueryData(['jobs', 'dashboard-summary'], {
                data: {
                    jobs: [
                        { id: 'job-init-done', name: 'Old Completed', status: 'completed' },
                        { id: 'job-init-fail', name: 'Old Failed', status: 'failed' },
                        { id: 'job-live-ok', name: 'Binder Screen', model_id: 'rfantibody', status: 'running' },
                        { id: 'job-live-fail', name: 'MD Production', model_id: 'openmm', status: 'queued' },
                        { id: 'job-live-cancel', name: 'Cancelled Run', status: 'running' },
                    ],
                },
            });
        });
        await flushMicrotasks();
        expect(notify).not.toHaveBeenCalled();

        // Live transitions
        await act(async () => {
            queryClient?.setQueryData(['jobs', 'dashboard-summary'], {
                data: {
                    jobs: [
                        { id: 'job-live-ok', name: 'Binder Screen', model_id: 'rfantibody', status: 'completed' },
                        { id: 'job-live-fail', name: 'MD Production', model_id: 'openmm', status: 'failed', error: 'CUDA OOM' },
                        { id: 'job-live-cancel', name: 'Cancelled Run', status: 'cancelled' },
                    ],
                },
            });
            queryClient?.setQueryData(['job', 'job-pre-running'], {
                id: 'job-pre-running',
                name: 'Preloaded Running',
                model_id: 'boltz2',
                status: 'completed',
            });
        });
        await flushMicrotasks();

        expect(notify).toHaveBeenCalledTimes(3);
        expect(notify).toHaveBeenCalledWith('Job Completed', 'Binder Screen (rfantibody) completed successfully.');
        expect(notify).toHaveBeenCalledWith('Job Failed', 'MD Production (openmm) failed: CUDA OOM');
        expect(notify).toHaveBeenCalledWith('Job Completed', 'Preloaded Running (boltz2) completed successfully.');

        // Repeated identical updates and overlapping ['job', id] updates must NOT re-fire
        await act(async () => {
            queryClient?.setQueryData(['job', 'job-live-ok'], {
                id: 'job-live-ok',
                name: 'Binder Screen',
                status: 'completed',
            });
            queryClient?.setQueryData(['jobs', 'dashboard-summary'], {
                data: {
                    jobs: [
                        { id: 'job-live-ok', name: 'Binder Screen', model_id: 'rfantibody', status: 'completed' },
                        { id: 'job-live-fail', name: 'MD Production', model_id: 'openmm', status: 'failed', error: 'CUDA OOM' },
                    ],
                },
            });
        });
        await flushMicrotasks();
        expect(notify).toHaveBeenCalledTimes(3);
    });

    it('notifies once per BioXP (job_id, gate_id) transition into error_hold without spamming initial holds', async () => {
        const notify = vi.fn(async () => undefined);
        window.biomodstack = createMockTauriBridge({ notify });

        await mountNode(
            <QueryClientProvider client={queryClient!}>
                <DesktopShellNotifications />
            </QueryClientProvider>,
        );

        // Initial load of an already-held BioXP run must NOT spam
        await act(async () => {
            queryClient?.setQueryData(['bioxp', 'protocols', 'jobs', 1, 'bx-stale', 'observation', false], {
                job_id: 'bx-stale',
                status: 'running',
                command: { terminal: false, status: 'dispatched' },
                execution: {
                    runtime_state: {
                        workflow: {
                            phase: 'waiting',
                            gate: 'error_hold',
                            gate_id: 'gate-old',
                            held_reason: 'Pre-existing hold',
                        },
                    },
                },
            });
        });
        await flushMicrotasks();
        expect(notify).not.toHaveBeenCalled();

        // Active BioXP run begins executing
        await act(async () => {
            queryClient?.setQueryData(['bioxp', 'protocols', 'jobs', 1, 'bx-live', 'observation', true], {
                job_id: 'bx-live',
                method_name: 'Gibson Assembly',
                status: 'running',
                command: { terminal: false, status: 'dispatched' },
                execution: {
                    runtime_state: {
                        workflow: {
                            phase: 'executing',
                            gate: null,
                            gate_id: null,
                        },
                    },
                },
            });
        });
        await flushMicrotasks();
        expect(notify).not.toHaveBeenCalled();

        // Transition into error_hold gate-1 -> fires ONCE
        await act(async () => {
            queryClient?.setQueryData(['bioxp', 'protocols', 'jobs', 1, 'bx-live', 'observation', true], {
                job_id: 'bx-live',
                method_name: 'Gibson Assembly',
                status: 'running',
                command: { terminal: false, status: 'dispatched' },
                execution: {
                    runtime_state: {
                        workflow: {
                            phase: 'waiting',
                            gate: 'error_hold',
                            gate_id: 'gate-1',
                            held_reason: 'Aspirate pressure fault',
                        },
                    },
                },
            });
        });
        await flushMicrotasks();
        expect(notify).toHaveBeenCalledTimes(1);
        expect(notify).toHaveBeenCalledWith(
            'BioXP Error Hold',
            'Gibson Assembly (bx-live) entered error hold: Aspirate pressure fault',
        );

        // Discovery poll without workflow field + duplicate report/observation polls for gate-1 must NOT re-fire
        await act(async () => {
            queryClient?.setQueryData(['bioxp', 'protocols', 'jobs', 1], [
                {
                    job_id: 'bx-live',
                    status: 'running',
                    command: { terminal: false, status: 'dispatched' },
                },
            ]);
            queryClient?.setQueryData(['bioxp', 'held-attempt', 1, 'bx-live', 'gate-1'], {
                job_id: 'bx-live',
                workflow: {
                    phase: 'waiting',
                    gate: 'error_hold',
                    gate_id: 'gate-1',
                    held_reason: 'Aspirate pressure fault',
                },
            });
        });
        await flushMicrotasks();
        expect(notify).toHaveBeenCalledTimes(1);

        // New gate_id (gate-2) fires ONCE for gate-2
        await act(async () => {
            queryClient?.setQueryData(['bioxp', 'protocols', 'jobs', 1, 'bx-live', 'observation', true], {
                job_id: 'bx-live',
                method_name: 'Gibson Assembly',
                status: 'running',
                command: { terminal: false, status: 'dispatched' },
                execution: {
                    runtime_state: {
                        workflow: {
                            phase: 'waiting',
                            gate: 'error_hold',
                            gate_id: 'gate-2',
                            held_reason: 'Tip eject sensor mismatch',
                        },
                    },
                },
            });
        });
        await flushMicrotasks();
        expect(notify).toHaveBeenCalledTimes(2);
        expect(notify).toHaveBeenLastCalledWith(
            'BioXP Error Hold',
            'Gibson Assembly (bx-live) entered error hold: Tip eject sensor mismatch',
        );
    });
});
