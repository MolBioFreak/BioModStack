import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { resolveQueueGpuDisplay } from '../../src/components/jobQueueGpuDisplay';
import {
    buildEsmfold2Params,
    esmfold2SettingsError,
    hydrateEsmfold2Settings,
} from '../../src/components/esmfold2Settings';
import { buildTemplateDraftParams, type StructureTemplateParamsInput } from '../../src/features/structurePrediction/draftParamsBuilder';
import {
    buildStructureSubmission,
    resolveStructureRequestedGpuCount,
    type StructureSubmissionInput,
} from '../../src/features/structurePrediction/submissionBuilder';
import {
    buildStructureReorchestrateOverrides,
    deriveStructureReorchestrateSettings,
    resolveReorchestrateRequiredGpus,
} from '../../src/components/dashboard/reorchestrateStructureSettings';
import { hydrateOpenDDESettings } from '../../src/components/openddeChemistry';
import { ExecutionTargetPicker } from '../../src/components/ExecutionTargetPicker';
import { JobQueuePanel } from '../../src/components/JobQueuePanel';
import { HeaderAndPredictorSection } from '../../src/features/structurePrediction/HeaderAndPredictorSection';
import {
    EXECUTION_TARGET_POOL_ANY_REMOTE,
    EXECUTION_TARGET_POOL_ANY_WORKER,
    api,
    type ExecutionTarget,
    type Job,
    type QueuedJob,
} from '../../src/lib/api';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const flush = async () => {
    await Promise.resolve();
    await new Promise((resolve) => setTimeout(resolve, 0));
};

const makeDraftInput = (overrides: Partial<StructureTemplateParamsInput> = {}): StructureTemplateParamsInput => ({
    initialValues: undefined,
    jobName: 'multi-gpu-test',
    primaryInput: 'MKTLLVAA',
    sequence: 'MKTLLVAA',
    sequenceName: 'test_seq',
    primaryChainId: 'A',
    executionTargetId: null,
    continuationSource: undefined,
    continuationCandidateSource: undefined,
    continuationChain: '',
    resolvedPredictorSelection: {
        valid: true,
        requestedSelection: 'boltz',
        canonicalSelection: 'boltz',
        error: null,
    } as unknown as StructureTemplateParamsInput['resolvedPredictorSelection'],
    launchConfig: {
        showParallelJobs: true,
        showMsaControls: true,
        showSequenceBatch: true,
        allowPredictorSelection: true,
        forcedPredictor: null,
    } as unknown as StructureTemplateParamsInput['launchConfig'],
    numParallelJobs: 1,
    pinnedGpus: [],
    lockGpus: false,
    allowRetries: true,
    runFrustratometer: false,
    frustratometerSettings: {} as StructureTemplateParamsInput['frustratometerSettings'],
    isBoltzCpLaunch: false,
    usesFoldCp: false,
    usesOpendde: false,
    esmfold2Settings: hydrateEsmfold2Settings(),
    openddeSettings: hydrateOpenDDESettings(),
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
    boltzUseMsa: false,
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
    protenixUseMsa: false,
    msaBackend: 'colabfold_api',
    protenixTargetGeometryMode: 'flexible',
    msaProvider: 'colabfold_api',
    msaPreset: 'fast',
    neurosnapMsa: {} as StructureTemplateParamsInput['neurosnapMsa'],
    colabfoldMsa: {} as StructureTemplateParamsInput['colabfoldMsa'],
    msaCacheOnly: false,
    msaAllowEmptyFallback: false,
    colabfoldEndpointConfigurable: false,
    colabfoldApiHost: 'https://api.colabfold.com',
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
    sequenceBatchPrefix: '',
    batchEntriesPreview: [],
    resolvedSequenceBatchComponentId: 'A',
    ...overrides,
});

const makeSubmissionInput = (overrides: Partial<StructureSubmissionInput> = {}): StructureSubmissionInput => {
    const base = makeDraftInput(overrides);
    const currentTemplateParams = buildTemplateDraftParams(base);
    return {
        ...base,
        currentTemplateParams,
        submitTarget: { modelId: 'boltz2', mode: 'predict' } as unknown as StructureSubmissionInput['submitTarget'],
        usesBoltz: true,
        usesProtenix: false,
        usesEsmFold2: false,
        isBoltzApi: false,
        msaNeeded: false,
        msaForceRefresh: false,
        fixedTargetAvailable: false,
        sequenceHandoffLoading: false,
        sequenceHandoffError: '',
        ...overrides,
    };
};

describe('jobQueueGpuDisplay multi-GPU semantics', () => {
    it('does not label auto-assigned multi-GPU jobs as pinned', () => {
        const display = resolveQueueGpuDisplay({
            displayGpuIds: [0, 1, 2, 3],
            assignedGpus: [0, 1, 2, 3],
            assignedGpu: 0,
            pinnedGpu: null,
            requestedGpuCount: 4,
        });
        expect(display.pinned).toBe(false);
        expect(display.isMultiGpu).toBe(true);
        expect(display.badgeText).toBe('4 GPUs');
        expect(display.detailText).toBe('GPU 0, GPU 1, GPU 2, GPU 3');
        expect(display.title).toBe('GPU 0, GPU 1, GPU 2, GPU 3');
    });

    it('preserves explicit multi-GPU pinning when assignedGpus is absent or isPinned is true', () => {
        const queuedPinned = resolveQueueGpuDisplay({
            displayGpuIds: [0, 2],
            assignedGpus: null,
            pinnedGpu: null,
        });
        expect(queuedPinned.pinned).toBe(true);
        expect(queuedPinned.badgeText).toBe('📌 2 GPUs');

        const explicitPinned = resolveQueueGpuDisplay({
            displayGpuIds: [0, 1],
            assignedGpus: [0, 1],
            isPinned: true,
        });
        expect(explicitPinned.pinned).toBe(true);
        expect(explicitPinned.badgeText).toBe('📌 2 GPUs');

        const explicitUnpinned = resolveQueueGpuDisplay({
            displayGpuIds: [0, 1],
            isPinned: false,
        });
        expect(explicitUnpinned.pinned).toBe(false);
        expect(explicitUnpinned.badgeText).toBe('2 GPUs');
    });

    it('renders Auto · N GPUs for unassigned multi-GPU jobs and Auto for single-GPU jobs', () => {
        const queued4 = resolveQueueGpuDisplay({
            displayGpuIds: null,
            assignedGpus: null,
            assignedGpu: null,
            pinnedGpu: null,
            requestedGpuCount: 4,
        });
        expect(queued4.badgeText).toBe('Auto · 4 GPUs');
        expect(queued4.isMultiGpu).toBe(true);
        expect(queued4.pinned).toBe(false);
        expect(queued4.title).toBe('Auto-assign 4 GPUs');

        const queued1 = resolveQueueGpuDisplay({
            displayGpuIds: null,
            assignedGpus: null,
            assignedGpu: null,
            pinnedGpu: null,
            requestedGpuCount: 1,
        });
        expect(queued1.badgeText).toBe('Auto');
        expect(queued1.isMultiGpu).toBe(false);
        expect(queued1.title).toBeNull();
    });
});

describe('esmfold2Settings sharded GPU count', () => {
    it('hydrates defaults, validates bounds 1..16, and emits esmfold2_gpu_count', () => {
        expect(hydrateEsmfold2Settings().esmfold2_gpu_count).toBe(1);
        expect(hydrateEsmfold2Settings({ esmfold2_gpu_count: null }).esmfold2_gpu_count).toBe(1);
        expect(hydrateEsmfold2Settings({ esmfold2_gpu_count: '' }).esmfold2_gpu_count).toBe(1);

        const fourGpu = hydrateEsmfold2Settings({ esmfold2_gpu_count: 4 });
        expect(fourGpu.esmfold2_gpu_count).toBe(4);
        expect(esmfold2SettingsError(fourGpu)).toBeNull();
        expect(buildEsmfold2Params(fourGpu).esmfold2_gpu_count).toBe(4);

        expect(esmfold2SettingsError({ ...fourGpu, esmfold2_gpu_count: 16 })).toBeNull();
        expect(esmfold2SettingsError({ ...fourGpu, esmfold2_gpu_count: 0 })).toMatch(/esmfold2_gpu_count/);
        expect(esmfold2SettingsError({ ...fourGpu, esmfold2_gpu_count: 17 })).toMatch(/esmfold2_gpu_count/);
        expect(esmfold2SettingsError({ ...fourGpu, esmfold2_gpu_count: 2.5 })).toMatch(/esmfold2_gpu_count/);
    });
});

describe('draftParamsBuilder and submissionBuilder multi-GPU payloads', () => {
    it('emits boltz_gpu_count, protenix_gpu_count, and esmfold2_gpu_count and clears pool pins in drafts', () => {
        const draft = buildTemplateDraftParams(makeDraftInput({
            executionTargetId: EXECUTION_TARGET_POOL_ANY_REMOTE,
            pinnedGpus: [0, 1],
            lockGpus: true,
            boltzGpuCount: 4,
            protenixGpuCount: 2,
            esmfold2Settings: hydrateEsmfold2Settings({ esmfold2_gpu_count: 8 }),
        }));
        expect(draft.boltz_gpu_count).toBe(4);
        expect(draft.protenix_gpu_count).toBe(2);
        expect(draft.esmfold2_gpu_count).toBe(8);
        expect(draft.pinned_gpus).toEqual([]);
        expect(draft.lock_gpus).toBe(false);
    });

    it('omits pinned_gpus and pinned_gpu on pool targets while preserving multi-GPU counts on submissions', () => {
        const poolBoltz = buildStructureSubmission(makeSubmissionInput({
            executionTargetId: EXECUTION_TARGET_POOL_ANY_REMOTE,
            pinnedGpus: [0, 1],
            lockGpus: true,
            boltzGpuCount: 4,
            usesBoltz: true,
        }), null);
        expect(poolBoltz.jobRequest.params.boltz_gpu_count).toBe(4);
        expect(poolBoltz.jobRequest.params.pinned_gpus).toBeUndefined();
        expect(poolBoltz.jobRequest.params.lock_gpus).toBe(false);
        expect(poolBoltz.jobRequest.pinned_gpu).toBeNull();

        const concreteMulti = buildStructureSubmission(makeSubmissionInput({
            executionTargetId: 'vast:4gpu-1',
            pinnedGpus: [0],
            protenixGpuCount: 2,
            usesBoltz: false,
            usesProtenix: true,
            submitTarget: { modelId: 'protenix', mode: 'predict' } as unknown as StructureSubmissionInput['submitTarget'],
        }), null);
        expect(concreteMulti.jobRequest.params.protenix_gpu_count).toBe(2);
        expect(concreteMulti.jobRequest.pinned_gpu).toBeNull();

        const esmSub = buildStructureSubmission(makeSubmissionInput({
            executionTargetId: EXECUTION_TARGET_POOL_ANY_WORKER,
            pinnedGpus: [0],
            usesBoltz: false,
            usesEsmFold2: true,
            esmfold2Settings: hydrateEsmfold2Settings({ esmfold2_gpu_count: 4 }),
            submitTarget: { modelId: 'esmfold2', mode: 'predict' } as unknown as StructureSubmissionInput['submitTarget'],
        }), null);
        expect(esmSub.jobRequest.params.esmfold2_gpu_count).toBe(4);
        expect(esmSub.jobRequest.params.pinned_gpus).toBeUndefined();
        expect(esmSub.jobRequest.pinned_gpu).toBeNull();
    });

    it('resolves requested GPU counts across single, ensemble, OpenDDE, and Fold-CP predictors', () => {
        expect(resolveStructureRequestedGpuCount({
            isBoltzCpLaunch: false, usesOpendde: false, usesBoltz: true, boltzGpuCount: 4,
            usesProtenix: true, protenixGpuCount: 2, usesEsmFold2: false,
        })).toBe(4);
        expect(resolveStructureRequestedGpuCount({
            isBoltzCpLaunch: true, boltzCpSizeCp: 8, usesOpendde: false, usesBoltz: false, usesProtenix: false, usesEsmFold2: false,
        })).toBe(8);
        expect(resolveStructureRequestedGpuCount({
            isBoltzCpLaunch: false, usesOpendde: true, openddeCpSize: 4, usesBoltz: false, usesProtenix: false, usesEsmFold2: false,
        })).toBe(4);
        expect(resolveStructureRequestedGpuCount({
            isBoltzCpLaunch: false, usesOpendde: false, usesBoltz: true, isBoltzApi: true, boltzGpuCount: 4,
            usesProtenix: false, usesEsmFold2: false,
        })).toBe(1);
    });
});

describe('reorchestrateStructureSettings multi-GPU parity', () => {
    it('hydrates and diffs boltz_gpu_count, protenix_gpu_count, and esmfold2_gpu_count', () => {
        const boltzJob: Pick<Job, 'model_id' | 'mode' | 'params'> = {
            model_id: 'boltz2',
            mode: 'predict',
            params: { pred_method: 'boltz', boltz_gpu_count: 2 },
        };
        const boltzDerived = deriveStructureReorchestrateSettings(boltzJob);
        expect(boltzDerived.boltz.gpuCount).toBe(2);
        expect(resolveReorchestrateRequiredGpus(boltzDerived)).toBe(2);
        expect(buildStructureReorchestrateOverrides(boltzJob, boltzDerived).boltz_gpu_count).toBeUndefined();
        expect(buildStructureReorchestrateOverrides(boltzJob, {
            ...boltzDerived,
            boltz: { ...boltzDerived.boltz, gpuCount: 4 },
        }).boltz_gpu_count).toBe(4);

        const protenixJob: Pick<Job, 'model_id' | 'mode' | 'params'> = {
            model_id: 'protenix',
            mode: 'complex',
            params: { pred_method: 'protenix', protenix_gpu_count: 4 },
        };
        const protenixDerived = deriveStructureReorchestrateSettings(protenixJob);
        expect(protenixDerived.protenix.gpuCount).toBe(4);
        expect(resolveReorchestrateRequiredGpus(protenixDerived)).toBe(4);
        expect(buildStructureReorchestrateOverrides(protenixJob, {
            ...protenixDerived,
            protenix: { ...protenixDerived.protenix, gpuCount: 8 },
        }).protenix_gpu_count).toBe(8);

        const esmJob: Pick<Job, 'model_id' | 'mode' | 'params'> = {
            model_id: 'esmfold2',
            mode: 'predict',
            params: { pred_method: 'esmfold2', esmfold2_gpu_count: 2 },
        };
        const esmDerived = deriveStructureReorchestrateSettings(esmJob);
        expect(esmDerived.esmfold2.esmfold2_gpu_count).toBe(2);
        expect(resolveReorchestrateRequiredGpus(esmDerived)).toBe(2);
        expect(buildStructureReorchestrateOverrides(esmJob, {
            ...esmDerived,
            esmfold2: { ...esmDerived.esmfold2, esmfold2_gpu_count: 4 },
        }).esmfold2_gpu_count).toBe(4);
    });
});

describe('mounted multi-GPU UI parity', () => {
    const originalAdapter = api.defaults.adapter;

    afterEach(() => {
        api.defaults.adapter = originalAdapter;
        document.body.innerHTML = '';
    });

    it('hides Remote GPU pin, annotates under-capacity targets, and reports matching pool workers in ExecutionTargetPicker', async () => {
        const targets: ExecutionTarget[] = [
            {
                id: 'vast:dual-1',
                name: 'Dual RTX',
                provider: 'vast',
                provider_instance_id: 'dual-1',
                active: true,
                state: 'ready',
                capabilities: { gpu_count: 2, gpu_name: 'RTX 5090', gpu_vram_mb: 32768 },
                setup: { state: 'ready', message: 'Ready' },
                last_error: null,
            } as unknown as ExecutionTarget,
            {
                id: 'vast:quad-1',
                name: 'Quad H100',
                provider: 'vast',
                provider_instance_id: 'quad-1',
                active: true,
                state: 'ready',
                capabilities: { gpu_count: 4, gpu_name: 'H100', gpu_vram_mb: 81920 },
                setup: { state: 'ready', message: 'Ready' },
                last_error: null,
            } as unknown as ExecutionTarget,
        ];
        const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
        client.setQueryData(['execution-targets'], { data: targets });

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            // Selected under-capacity 2-GPU worker when 4 GPUs are requested
            await act(async () => {
                root.render(
                    React.createElement(
                        QueryClientProvider,
                        { client },
                        React.createElement(ExecutionTargetPicker, {
                            value: 'vast:dual-1',
                            onChange: vi.fn(),
                            pinnedGpu: null,
                            onPinnedGpuChange: vi.fn(),
                            requiredGpus: 4,
                        }),
                    ),
                );
                await flush();
            });
            expect(container.querySelector('select[aria-label="Remote GPU pin"]')).toBeNull();
            expect(container.textContent).toContain('2 GPUs available · requires 4 GPUs');
            expect(container.textContent).toContain('Selected worker has 2 GPUs, fewer than the requested 4 GPUs.');

            // Pool target shows matching count (>= 4 GPUs)
            await act(async () => {
                root.render(
                    React.createElement(
                        QueryClientProvider,
                        { client },
                        React.createElement(ExecutionTargetPicker, {
                            value: EXECUTION_TARGET_POOL_ANY_REMOTE,
                            onChange: vi.fn(),
                            requiredGpus: 4,
                        }),
                    ),
                );
                await flush();
            });
            expect(container.textContent).toContain('1 of 2 remote workers ready with ≥4 GPUs');
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('renders 4-GPU remote pill with full GPU tooltip and local Auto · 4 GPUs badge in JobQueuePanel', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
        const queueJobs: QueuedJob[] = [
            {
                id: 'job-remote-4gpu',
                name: 'Remote 4-GPU Boltz',
                model_id: 'boltz2',
                mode: 'predict',
                queue_status: 'running',
                paused: false,
                priority: 0,
                vram_estimate_mb: 24000,
                live_vram_mb: null,
                assigned_gpu: 0,
                assigned_gpus: [0, 1, 2, 3],
                requested_gpu_count: 4,
                pinned_gpu: null,
                display_gpu_ids: [0, 1, 2, 3],
                execution_target_id: 'vast:quad-1',
                remote_state: 'running',
                sequence_length: null,
                batch_id: null,
                batch_name: null,
                retry_count: 0,
                max_retries: 0,
                created_at: '2026-12-09T00:00:00Z',
                started_at: '2026-12-09T00:01:00Z',
                current_stage: null,
                stage_progress: null,
                scheduler_required_mb: null,
                scheduler_candidate_gpus: null,
                scheduler_ready: null,
                scheduler_blockers: null,
            },
            {
                id: 'job-local-4gpu-queued',
                name: 'Local 4-GPU Queued',
                model_id: 'protenix',
                mode: 'predict',
                queue_status: 'queued',
                paused: false,
                priority: 0,
                vram_estimate_mb: 24000,
                live_vram_mb: null,
                assigned_gpu: null,
                assigned_gpus: null,
                requested_gpu_count: 4,
                pinned_gpu: null,
                display_gpu_ids: null,
                execution_target_id: null,
                sequence_length: null,
                batch_id: null,
                batch_name: null,
                retry_count: 0,
                max_retries: 0,
                created_at: '2026-12-09T00:00:00Z',
                started_at: null,
                current_stage: null,
                stage_progress: null,
                scheduler_required_mb: null,
                scheduler_candidate_gpus: null,
                scheduler_ready: null,
                scheduler_blockers: null,
            },
        ];
        client.setQueryData(['execution-targets'], { data: [] });
        client.setQueryData(['cancelledJobs'], { data: [] });
        client.setQueryData(['queue'], { data: queueJobs });
        client.setQueryData(['system'], {
            data: {
                gpus: [],
                gpu_error: null,
                cpu: { name: 'CPU', cores_physical: 4, cores_logical: 8, utilization: 0, per_core_utilization: [], frequency_current_mhz: 2000, frequency_max_mhz: 3000, temperature: null, power_watts: null },
                ram: { total_gb: 32, used_gb: 8, available_gb: 24, utilization: 25, swap_total_gb: 0, swap_used_gb: 0, swap_percent: 0 },
                timestamp: '2026-12-09T00:00:00Z',
                cpu_history: [],
                ram_history: [],
            },
        });
        api.defaults.adapter = async (config) => ({ data: {}, status: 200, statusText: 'OK', headers: {}, config });

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            await act(async () => {
                root.render(
                    React.createElement(
                        MemoryRouter,
                        null,
                        React.createElement(
                            QueryClientProvider,
                            { client },
                            React.createElement(JobQueuePanel),
                        ),
                    ),
                );
                await flush();
            });
            expect(container.textContent).toContain('Vast · 4 GPUs · running');
            expect(container.textContent).not.toContain('Vast · GPU 0 · running');
            expect(container.textContent).toContain('Auto · 4 GPUs');
            const pillWithTooltip = container.querySelector('span[title*="GPU 0, GPU 1, GPU 2, GPU 3"]');
            expect(pillWithTooltip).not.toBeNull();
            expect(container.querySelector('button[title="Pin to GPU"]')).toBeNull();
        } finally {
            await act(async () => root.unmount());
            client.clear();
        }
    });

    it('hides GPU Pinning buttons on pool targets and warns on pin/capacity mismatch in HeaderAndPredictorSection', async () => {
        const baseProps = {
            onBack: vi.fn(),
            resolvedPredictorSelection: { valid: true, requestedSelection: 'boltz', canonicalSelection: 'boltz', error: null } as never,
            submitTarget: { modelId: 'boltz2', mode: 'predict' } as never,
            currentTemplateParams: {},
            sequenceHandoffLoading: false,
            sequenceHandoffError: '',
            jobName: 'test',
            setJobName: vi.fn(),
            isBoltzApi: false,
            pinnedGpus: [0],
            setPinnedGpus: vi.fn(),
            clearGpuPinning: vi.fn(),
            gpuOptions: [
                { index: 0, label: 'GPU 0' },
                { index: 1, label: 'GPU 1' },
                { index: 2, label: 'GPU 2' },
                { index: 3, label: 'GPU 3' },
            ],
            lockGpus: false,
            setLockGpus: vi.fn(),
            isBoltzCpLaunch: false,
            refreshGpuTelemetry: vi.fn().mockResolvedValue(undefined),
            launchConfig: { allowPredictorSelection: false } as never,
            predictorOptions: [] as never,
            selectedPredictorId: 'boltz' as const,
            predictor: 'boltz' as const,
            setPredictor: vi.fn(),
            predictionMode: 'predict' as const,
        };

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        try {
            // Pool target hides GPU Pinning buttons
            await act(async () => {
                root.render(React.createElement(HeaderAndPredictorSection, {
                    ...baseProps,
                    isPoolTarget: true,
                    requestedGpuCount: 4,
                }));
            });
            expect(container.textContent).toContain('GPU Pinning is disabled for worker pool targets');
            expect(container.textContent).not.toContain('GPU 0');

            // Concrete target with pin mismatch (1 pinned vs 4 requested) shows warning
            await act(async () => {
                root.render(React.createElement(HeaderAndPredictorSection, {
                    ...baseProps,
                    isPoolTarget: false,
                    requestedGpuCount: 4,
                }));
            });
            expect(container.textContent).toContain('Selected 1 pinned GPU, but this predictor requests 4 GPUs.');
        } finally {
            await act(async () => root.unmount());
        }
    });
});
