import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../../lib/api';
import { buildBatchChunkPlan } from '../../../lib/bulkBatchParser';
import { hydrateColabfoldMsaSettings, hydrateNeurosnapMsaSettings } from '../../../lib/msaPolicy';
import { hydrateEsmfold2Settings } from '../../../components/esmfold2Settings';
import { hydrateOpenDDESettings } from '../../../components/openddeChemistry';
import { hydrateFrustratometerSettings } from '../../../lib/frustratometerApi';
import { buildTemplateDraftParams, type StructureTemplateParamsInput } from '../draftParamsBuilder';
import { buildChunkedStructureJobRequests, buildStructureSubmission, type StructureSubmissionInput } from '../submissionBuilder';
import { MsaOptionsPanel } from '../MsaOptionsPanel';
import { StructurePredictionTemplate } from '../StructurePredictionTemplate';
import type { MsaPrefetchControlState } from '../types';

vi.mock('../../../components/MolstarViewer', () => ({ default: () => null }));
vi.mock('../../../components/dashboard/IndependentProvisionPanel', () => ({ WorkflowProvisionPanel: () => null }));
vi.mock('../../../lib/useSystemStatus', () => ({
    useSystemStatus: () => ({
        data: { data: { gpus: [{ index: 0, name: 'RTX 5090', memory_total_mb: 32768 }] } },
        dataUpdatedAt: Date.now(),
        isError: false,
        isLoading: false,
    }),
}));

const originalAdapter = api.defaults.adapter;
let root: Root | null = null;
let container: HTMLDivElement | null = null;
let queryClient: QueryClient | null = null;

const flush = async (ms = 20) => {
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, ms));
    });
};

const mount = async (element: React.ReactElement) => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    await act(async () => {
        root!.render(
            <MemoryRouter initialEntries={['/submit']}>
                <QueryClientProvider client={queryClient!}>{element}</QueryClientProvider>
            </MemoryRouter>,
        );
    });
    await flush();
    return container;
};

beforeEach(() => {
    sessionStorage.clear();
    window.history.replaceState({}, '', '/submit');
});

afterEach(async () => {
    if (root) {
        await act(async () => { root?.unmount(); });
        root = null;
    }
    container?.remove();
    container = null;
    queryClient?.clear();
    queryClient = null;
    api.defaults.adapter = originalAdapter;
    vi.restoreAllMocks();
});

const makeDraftInput = (overrides: Partial<StructureTemplateParamsInput> = {}): StructureTemplateParamsInput => ({
    jobName: 'batch-fold',
    primaryInput: 'MKTIIALSYIFCLVFADYKDDDDA',
    sequence: 'MKTIIALSYIFCLVFADYKDDDDA',
    sequenceName: 'binder',
    primaryChainId: 'A',
    executionTargetId: null,
    continuationSource: undefined,
    continuationCandidateSource: undefined,
    continuationChain: '',
    resolvedPredictorSelection: {
        requestedSelection: 'boltz',
        canonicalSelection: 'boltz',
        families: ['boltz'],
        valid: true,
    },
    launchConfig: {
        variant: 'default',
        submitModelId: 'boltz2',
        submitMode: 'predict',
        allowPredictorSelection: true,
        showParallelJobs: true,
        showSequenceBatch: true,
        showMsaControls: true,
        forcedPredictor: null,
    },
    numParallelJobs: 1,
    pinnedGpus: [],
    lockGpus: false,
    allowRetries: false,
    runFrustratometer: false,
    frustratometerSettings: hydrateFrustratometerSettings({}),
    isBoltzCpLaunch: false,
    usesFoldCp: false,
    usesOpendde: false,
    esmfold2Settings: hydrateEsmfold2Settings({}),
    openddeSettings: hydrateOpenDDESettings({}),
    chemistryComponents: [],
    esmComponents: {},
    sequenceAnnotationOrigins: {},
    bcpRequestedSizeCp: 4,
    bcpOutputFormat: 'mmcif',
    bcpWriteFullPae: false,
    bcpSeed: '',
    boltzCpGpuIds: '',
    boltzCpSizeCp: 4,
    boltzSeed: '',
    boltzUseMsa: true,
    boltzRecyclingSteps: 3,
    boltzSamplingSteps: 200,
    boltzNumSamples: 1,
    boltzUsePotentials: false,
    boltzMaxParallelSamples: 1,
    boltzGpuCount: 1,
    boltzTargetGeometryMode: 'flexible',
    boltzMethod: '',
    protenixModelWeights: 'protenix-v2',
    protenixSeeds: '42',
    protenixNSample: 5,
    protenixNStep: 200,
    protenixNCycle: 10,
    protenixGpuCount: 1,
    protenixUseMsa: true,
    msaBackend: 'colabfold_api',
    protenixTargetGeometryMode: 'flexible',
    msaProvider: 'colabfold_api',
    msaPreset: 'fast',
    neurosnapMsa: hydrateNeurosnapMsaSettings({}),
    colabfoldMsa: hydrateColabfoldMsaSettings({}),
    msaCacheOnly: false,
    msaAllowEmptyFallback: false,
    msaPrefetchFirst: false,
    colabfoldEndpointConfigurable: false,
    colabfoldApiHost: 'http://10.128.0.15:8080',
    colabfoldBatchSize: 256,
    colabfoldApiMinInterval: 0,
    colabfoldApiPollInterval: 6,
    targetSource: null,
    targetSourcePath: null,
    targetSourceChainId: null,
    selectedTargetModel: null,
    targetSourceSequence: '',
    complexMode: false,
    buildComplexComponents: () => ({ components: [], resolvedPrimaryId: 'A', binderIds: [] }),
    sequenceBatchInput: '',
    sequenceBatchPrefix: 'variant',
    batchEntriesPreview: [],
    resolvedSequenceBatchComponentId: 'A',
    ...overrides,
});

describe('draftParamsBuilder, submissionBuilder, and chunked submission requests', () => {
    it('passes colabfold_api_host, colabfold_batch_size, and msa_prefetch_first through draft and submission builders', () => {
        const base = makeDraftInput({
            colabfoldApiHost: 'http://10.128.0.15:8080',
            colabfoldBatchSize: 256,
            msaPrefetchFirst: true,
        });
        const draft = buildTemplateDraftParams(base);
        expect(draft.colabfold_api_host).toBe('http://10.128.0.15:8080');
        expect(draft.colabfold_batch_size).toBe(256);
        expect(draft.msa_prefetch_first).toBe(true);

        const subInput: StructureSubmissionInput = {
            ...base,
            currentTemplateParams: draft,
            submitTarget: { modelId: 'boltz2', mode: 'predict' },
            usesBoltz: true,
            usesProtenix: false,
            usesEsmFold2: false,
            isBoltzApi: false,
            msaNeeded: true,
            msaForceRefresh: false,
            fixedTargetAvailable: false,
            sequenceHandoffLoading: false,
            sequenceHandoffError: '',
        };
        const { jobRequest } = buildStructureSubmission(subInput, null);
        const submittedParams = jobRequest.params as Record<string, unknown>;
        expect(submittedParams.colabfold_api_host).toBe('http://10.128.0.15:8080');
        expect(submittedParams.colabfold_batch_size).toBe(256);
        expect(submittedParams.msa_prefetch_first).toBe(true);
    });

    it('builds chunked job requests sharing one batch_id and batch_name', () => {
        const entries = Array.from({ length: 23 }, (_, i) => ({
            name: `cand_${String(i + 1).padStart(2, '0')}`,
            sequence: `MKTIIALSY${'A'.repeat((i % 3) + 1)}`,
        }));
        const plan = buildBatchChunkPlan(entries, 10);
        const base = {
            name: 'screen_run',
            model_id: 'boltz2',
            mode: 'predict',
            params: { sequence: 'MKTIIALSY', msa_prefetch_first: true },
        };
        const chunks = buildChunkedStructureJobRequests(base, plan, 'screen_run', 'batch-fixed-id');
        expect(chunks).toHaveLength(3);
        expect(chunks.map((c) => c.name)).toEqual([
            'screen_run_chunk_01of03',
            'screen_run_chunk_02of03',
            'screen_run_chunk_03of03',
        ]);
        expect(chunks.every((c) => c.batch_id === 'batch-fixed-id' && c.batch_name === 'screen_run')).toBe(true);
        expect((chunks[0].params.sequence_batch_entries as unknown[]).length).toBe(10);
        expect((chunks[2].params.sequence_batch_entries as unknown[]).length).toBe(3);
        expect(String(chunks[2].params.sequence_batch_input)).toContain('>cand_21');
    });
});

describe('MsaOptionsPanel prefetch and import UX', () => {
    const makePrefetchState = (overrides: Partial<MsaPrefetchControlState> = {}): MsaPrefetchControlState => ({
        uniqueSequenceCount: 12,
        inspect: {
            provider: 'colabfold_api',
            endpoint: 'http://10.0.0.5:8080',
            total_unique: 12,
            cached: 5,
            missing: 7,
            recommended_batch_size: 100,
            max_batch_size: 500,
            can_batch_requests: true,
        },
        inspectLoading: false,
        inspectError: null,
        operation: null,
        starting: false,
        cancelling: false,
        error: null,
        importingA3m: false,
        importA3mResult: null,
        importA3mError: null,
        onStartPrefetch: vi.fn(),
        onCancelPrefetch: vi.fn(),
        onImportA3mFiles: vi.fn(),
        ...overrides,
    });

    it('stays collapsed when not in batch mode and shows compact inline bar when in batch mode', async () => {
        const prefetch = makePrefetchState();
        const host = await mount(
            <MsaOptionsPanel
                showMsaOptions={false}
                setShowMsaOptions={vi.fn()}
                msaCacheSummary="No cache"
                msaCacheLoading={false}
                msaCacheError={null}
                msaCacheReady={false}
                msaProvider="colabfold_api"
                onSelectMsaProvider={vi.fn()}
                colabfoldMsa={hydrateColabfoldMsaSettings({})}
                setColabfoldMsa={vi.fn()}
                neurosnapMsa={hydrateNeurosnapMsaSettings({})}
                setNeurosnapMsa={vi.fn()}
                colabfoldEndpointConfigurable={false}
                colabfoldApiHost="https://api.colabfold.com"
                setColabfoldApiHost={vi.fn()}
                colabfoldBatchSize={16}
                setColabfoldBatchSize={vi.fn()}
                colabfoldApiMinInterval={6}
                setColabfoldApiMinInterval={vi.fn()}
                colabfoldApiPollInterval={6}
                setColabfoldApiPollInterval={vi.fn()}
                msaCacheOnly={false}
                setMsaCacheOnly={vi.fn()}
                msaForceRefresh={false}
                setMsaForceRefresh={vi.fn()}
                msaAllowEmptyFallback={false}
                setMsaAllowEmptyFallback={vi.fn()}
                msaPrefetchFirst={false}
                setMsaPrefetchFirst={vi.fn()}
                hasBatchEntries={false}
                msaPrefetch={prefetch}
            />,
        );
        expect(host.textContent).not.toContain('Prefetch MSAs (no GPU)');
        expect(host.textContent).not.toContain('Hold GPU launch until MSAs cached');

        await act(async () => { root!.unmount(); });
        root = null;
        container?.remove();
        container = null;

        const batchHost = await mount(
            <MsaOptionsPanel
                showMsaOptions={false}
                setShowMsaOptions={vi.fn()}
                msaCacheSummary="No cache"
                msaCacheLoading={false}
                msaCacheError={null}
                msaCacheReady={false}
                msaProvider="colabfold_api"
                onSelectMsaProvider={vi.fn()}
                colabfoldMsa={hydrateColabfoldMsaSettings({})}
                setColabfoldMsa={vi.fn()}
                neurosnapMsa={hydrateNeurosnapMsaSettings({})}
                setNeurosnapMsa={vi.fn()}
                colabfoldEndpointConfigurable={false}
                colabfoldApiHost="http://10.0.0.5:8080"
                setColabfoldApiHost={vi.fn()}
                colabfoldBatchSize={128}
                setColabfoldBatchSize={vi.fn()}
                colabfoldApiMinInterval={0}
                setColabfoldApiMinInterval={vi.fn()}
                colabfoldApiPollInterval={6}
                setColabfoldApiPollInterval={vi.fn()}
                msaCacheOnly={false}
                setMsaCacheOnly={vi.fn()}
                msaForceRefresh={false}
                setMsaForceRefresh={vi.fn()}
                msaAllowEmptyFallback={false}
                setMsaAllowEmptyFallback={vi.fn()}
                msaPrefetchFirst={true}
                setMsaPrefetchFirst={vi.fn()}
                hasBatchEntries={true}
                msaPrefetch={prefetch}
            />,
        );
        expect(batchHost.textContent).toContain('5 / 12 cached, 7 missing');
        expect(batchHost.textContent).toContain('Prefetch MSAs (no GPU)');
        expect(batchHost.textContent).toContain('Hold GPU launch until MSAs cached');
    });

    it('renders ColabFold endpoint, batch size, live prefetch progress/cancel, and .a3m import report when expanded', async () => {
        const onCancel = vi.fn();
        const prefetch = makePrefetchState({
            operation: {
                operation_id: 'op-run-1',
                status: 'running',
                provider: 'colabfold_api',
                endpoint: 'http://10.0.0.5:8080',
                batch_size: 128,
                total_unique: 12,
                cached: 8,
                missing: 7,
                completed: 3,
                failed: 0,
                current_batch: 1,
                total_batches: 2,
                eta_seconds: 95,
            },
            importA3mResult: { imported: 2, already_cached: 1, errors: [] },
            onCancelPrefetch: onCancel,
        });
        const host = await mount(
            <MsaOptionsPanel
                showMsaOptions={true}
                setShowMsaOptions={vi.fn()}
                msaCacheSummary="No cache"
                msaCacheLoading={false}
                msaCacheError={null}
                msaCacheReady={false}
                msaProvider="colabfold_api"
                onSelectMsaProvider={vi.fn()}
                colabfoldMsa={hydrateColabfoldMsaSettings({})}
                setColabfoldMsa={vi.fn()}
                neurosnapMsa={hydrateNeurosnapMsaSettings({})}
                setNeurosnapMsa={vi.fn()}
                colabfoldEndpointConfigurable={false}
                colabfoldApiHost="http://10.0.0.5:8080"
                setColabfoldApiHost={vi.fn()}
                colabfoldBatchSize={128}
                setColabfoldBatchSize={vi.fn()}
                colabfoldApiMinInterval={0}
                setColabfoldApiMinInterval={vi.fn()}
                colabfoldApiPollInterval={6}
                setColabfoldApiPollInterval={vi.fn()}
                msaCacheOnly={false}
                setMsaCacheOnly={vi.fn()}
                msaForceRefresh={false}
                setMsaForceRefresh={vi.fn()}
                msaAllowEmptyFallback={false}
                setMsaAllowEmptyFallback={vi.fn()}
                msaPrefetchFirst={false}
                setMsaPrefetchFirst={vi.fn()}
                hasBatchEntries={true}
                msaPrefetch={prefetch}
            />,
        );
        expect(host.querySelector('input[aria-label="ColabFold API Host"]')).not.toBeNull();
        expect(host.querySelector('input[aria-label="MSA Batch Size"]')).not.toBeNull();
        expect(host.textContent).toContain('Prefetching MSAs: 3/7 (8/12 cached)');
        expect(host.textContent).toContain('ETA 1m 35s');
        expect(host.textContent).toContain('Imported 2, already cached 1');

        const cancelBtn = Array.from(host.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Cancel');
        expect(cancelBtn).toBeTruthy();
        await act(async () => { cancelBtn!.click(); });
        expect(onCancel).toHaveBeenCalledTimes(1);
    });
});

describe('StructurePredictionTemplate bulk batch chunking and prefetch integration', () => {
    it('inspects batch MSAs, prefetches/cancels, and submits auto-chunked batch jobs under shared batch_id', async () => {
        const postedJobs: Array<Record<string, unknown>> = [];
        const prefetchCalls: Array<{ url: string; body?: unknown }> = [];
        api.defaults.adapter = async (config) => {
            const body = config.data ? JSON.parse(String(config.data)) : undefined;
            if (config.url === '/api/msa/prefetch/inspect') {
                prefetchCalls.push({ url: config.url, body });
                return {
                    data: {
                        provider: 'colabfold_api',
                        endpoint: 'http://10.0.0.9:8080',
                        total_unique: 15,
                        cached: 3,
                        missing: 12,
                        recommended_batch_size: 64,
                        max_batch_size: 500,
                        can_batch_requests: true,
                    },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            if (config.url === '/api/msa/prefetch/start') {
                prefetchCalls.push({ url: config.url, body });
                return {
                    data: {
                        operation_id: 'op-batch-1',
                        status: 'running',
                        provider: 'colabfold_api',
                        endpoint: 'http://10.0.0.9:8080',
                        batch_size: 64,
                        total_unique: 15,
                        cached: 3,
                        missing: 12,
                        completed: 0,
                        failed: 0,
                    },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            if (config.url === '/api/msa/prefetch/op-batch-1/cancel') {
                prefetchCalls.push({ url: config.url, body });
                return {
                    data: {
                        cancelled: true,
                        operation: {
                            operation_id: 'op-batch-1',
                            status: 'cancelled',
                            provider: 'colabfold_api',
                            endpoint: 'http://10.0.0.9:8080',
                            batch_size: 64,
                            total_unique: 15,
                            cached: 5,
                            missing: 12,
                            completed: 2,
                            failed: 0,
                        },
                    },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            if (config.method === 'post' && config.url === '/api/jobs') {
                postedJobs.push(body as Record<string, unknown>);
                return { data: { id: `job-${postedJobs.length}`, status: 'queued' }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.url === '/api/msa/provider-cache/inspect') {
                return { data: { state: 'miss' }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.url?.includes('integration')) {
                return { data: { workflows: { structure_prediction: { default_enabled: false } } }, status: 200, statusText: 'OK', headers: {}, config };
            }
            return { data: [], status: 200, statusText: 'OK', headers: {}, config };
        };

        const csvBatch = [
            'name,sequence',
            ...Array.from({ length: 15 }, (_, idx) => `binder_${idx + 1},MKTIIALSY${'G'.repeat(idx + 1)}`),
        ].join('\n');

        const host = await mount(
            <StructurePredictionTemplate
                onBack={() => {}}
                initialValues={{
                    name: 'gcp-batch-test',
                    pred_method: 'boltz2',
                    boltz_use_msa: true,
                    msa_provider: 'colabfold_api',
                    colabfold_api_host: 'http://10.0.0.9:8080',
                    colabfold_batch_size: 64,
                    msa_prefetch_first: true,
                    sequence_batch_input: csvBatch,
                    run_frustratometer: false,
                }}
            />,
        );

        await flush(350);
        expect(host.textContent).toContain('Import FASTA / CSV');
        expect(host.textContent).toContain('15 sequences -> 2 jobs of up to 10');
        expect(host.textContent).toContain('3 / 15 cached, 12 missing');
        expect(prefetchCalls.some((c) => c.url === '/api/msa/prefetch/inspect')).toBe(true);

        const prefetchBtn = Array.from(host.querySelectorAll('button')).find((b) => b.textContent?.includes('Prefetch MSAs (no GPU)'));
        expect(prefetchBtn).toBeTruthy();
        await act(async () => { prefetchBtn!.click(); });
        await flush();
        expect(prefetchCalls.some((c) => c.url === '/api/msa/prefetch/start')).toBe(true);
        expect(host.textContent).toContain('Prefetching MSAs: 0/12 (3/15 cached)');

        const cancelBtn = Array.from(host.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Cancel');
        expect(cancelBtn).toBeTruthy();
        await act(async () => { cancelBtn!.click(); });
        await flush();
        expect(prefetchCalls.some((c) => c.url === '/api/msa/prefetch/op-batch-1/cancel')).toBe(true);

        const launchBtn = Array.from(host.querySelectorAll('button')).find((b) => b.textContent?.includes('Launch Prediction'));
        expect(launchBtn).toBeTruthy();
        await act(async () => { launchBtn!.click(); });
        await flush(50);

        expect(postedJobs).toHaveLength(2);
        expect(postedJobs[0].batch_id).toBeTruthy();
        expect(postedJobs[0].batch_id).toBe(postedJobs[1].batch_id);
        expect(postedJobs[0].batch_name).toBe('gcp-batch-test');
        expect(postedJobs[1].batch_name).toBe('gcp-batch-test');
        expect(postedJobs[0].name).toBe('gcp-batch-test_chunk_01of02');
        expect(postedJobs[1].name).toBe('gcp-batch-test_chunk_02of02');
        expect((postedJobs[0].params as Record<string, unknown>).colabfold_api_host).toBe('http://10.0.0.9:8080');
        expect((postedJobs[0].params as Record<string, unknown>).colabfold_batch_size).toBe(64);
        expect((postedJobs[0].params as Record<string, unknown>).msa_prefetch_first).toBe(true);
        expect(((postedJobs[0].params as Record<string, unknown>).sequence_batch_entries as unknown[]).length).toBe(10);
        expect(((postedJobs[1].params as Record<string, unknown>).sequence_batch_entries as unknown[]).length).toBe(5);
    });

    it('imports .a3m files into cache from expanded MsaOptionsPanel and reports imported / already cached counts', async () => {
        const importPayloads: unknown[] = [];
        api.defaults.adapter = async (config) => {
            const body = config.data ? JSON.parse(String(config.data)) : undefined;
            if (config.url === '/api/msa/cache/import-a3m') {
                importPayloads.push(body);
                return { data: { imported: 2, already_cached: 1, errors: [] }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.url === '/api/msa/prefetch/inspect') {
                return {
                    data: {
                        provider: 'colabfold_api',
                        endpoint: 'https://api.colabfold.com',
                        total_unique: 3,
                        cached: 3,
                        missing: 0,
                        recommended_batch_size: 16,
                        max_batch_size: 16,
                        can_batch_requests: true,
                    },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            if (config.url === '/api/msa/provider-cache/inspect') {
                return { data: { state: 'miss' }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.url?.includes('integration')) {
                return { data: { workflows: { structure_prediction: { default_enabled: false } } }, status: 200, statusText: 'OK', headers: {}, config };
            }
            return { data: [], status: 200, statusText: 'OK', headers: {}, config };
        };

        const host = await mount(
            <StructurePredictionTemplate
                onBack={() => {}}
                initialValues={{
                    name: 'a3m-import-test',
                    pred_method: 'boltz2',
                    sequence: 'MKTIIALSYIFCLVFADYKDDDDA',
                    boltz_use_msa: true,
                    msa_provider: 'colabfold_api',
                    run_frustratometer: false,
                }}
            />,
        );

        const msaToggle = Array.from(host.querySelectorAll('button')).find((b) => b.textContent?.includes('MSA Quality Options'));
        expect(msaToggle).toBeTruthy();
        await act(async () => { msaToggle!.click(); });
        await flush();

        const fileInput = host.querySelector('input[aria-label="Import .a3m files into cache"]') as HTMLInputElement;
        expect(fileInput).not.toBeNull();
        const file1 = new File(['>q1\nMKTIIALSY\n'], 'q1.a3m', { type: 'text/plain' });
        Object.defineProperty(file1, 'text', { value: async () => '>q1\nMKTIIALSY\n' });
        const file2 = new File(['>q2\nACDEFGHIK\n'], 'q2.a3m', { type: 'text/plain' });
        Object.defineProperty(file2, 'text', { value: async () => '>q2\nACDEFGHIK\n' });
        Object.defineProperty(fileInput, 'files', { value: [file1, file2], configurable: true });
        await act(async () => {
            fileInput.dispatchEvent(new Event('change', { bubbles: true }));
        });
        await flush(50);

        expect(importPayloads).toHaveLength(1);
        expect(importPayloads[0]).toMatchObject({
            provider: 'colabfold_api',
            entries: [
                { a3m_text: '>q1\nMKTIIALSY\n', source_name: 'q1.a3m' },
                { a3m_text: '>q2\nACDEFGHIK\n', source_name: 'q2.a3m' },
            ],
        });
        expect(host.textContent).toContain('Imported 2, already cached 1');
    });
});
