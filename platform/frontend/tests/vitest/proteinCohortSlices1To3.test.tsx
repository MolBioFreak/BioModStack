import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AxiosResponse } from 'axios';

import { api, type Design, type Job } from '../../src/lib/api';
import {
    initialExecutionPolicy,
    newJobExecutionPolicy,
    normalizeResultPolicy,
    RESULT_POLICY_DEFAULT_KEY,
    saveNewJobExecutionPolicy,
    setDraftExecutionPolicy,
} from '../../src/lib/executionPolicy';
import { ExecutionPolicyControl } from '../../src/components/ExecutionPolicyControl';
import { DataViewerLanding } from '../../src/components/DataViewerLanding';
import { parsePDB, parseStructureContent } from '../../src/utils/pdbUtils';
import { extractPredictionSeedSample, predictionDisplayLabel } from '../../src/lib/designFriendlyLabel';
import { StructurePredictionTemplate } from '../../src/components/StructurePredictionTemplate';
import { hydrateEsmfold2Settings } from '../../src/components/esmfold2Settings';
import { hydrateOpenDDESettings } from '../../src/components/openddeChemistry';
import { buildTemplateDraftParams } from '../../src/features/structurePrediction/draftParamsBuilder';
import { StructurePredictionWorkspace } from '../../src/components/StructurePredictionWorkspace';
import { ResultsViewContext, type ResultsViewModel } from '../../src/features/results/resultsViewContext';
import { formatMolstarChainTooltip } from '../../src/structureViewer/adapters/MolstarDirectAdapter';
import { toDirectPresentation } from '../../src/structureViewer/runtime/MolstarDirectSceneEngineAdapter';

const workbenchPropsHistory: Array<Record<string, unknown>> = [];

vi.mock('../../src/components/frustratometer/FrustratometerUploadPanel', () => ({
    default: () => null,
}));
vi.mock('../../src/components/MolstarViewer', () => ({
    default: () => null,
}));
vi.mock('../../src/components/dashboard/IndependentProvisionPanel', () => ({
    WorkflowProvisionPanel: () => null,
}));
vi.mock('../../src/lib/useSystemStatus', () => ({
    useSystemStatus: () => ({
        data: { data: { gpus: [{ index: 0, name: 'RTX 5090', memory_total_mb: 32768 }] } },
        dataUpdatedAt: Date.now(),
        isError: false,
        isLoading: false,
    }),
}));
vi.mock('../../src/structureViewer/StructureWorkbench', () => ({
    StructureWorkbench: (props: Record<string, unknown>) => {
        workbenchPropsHistory.push(props);
        return (
            <div
                data-testid="mock-workbench"
                data-active-metric={String(props.activeMetricId ?? '')}
            />
        );
    },
}));
vi.mock('../../src/components/ConfidenceProfile', () => ({
    ConfidenceProfile: (props: { chainMetrics: Record<string, { label?: string }> }) => (
        <div data-testid="mock-confidence-profile">
            {Object.entries(props.chainMetrics).map(([id, metric]) => (
                <span key={id} data-chain-trace={id}>{metric.label ?? id}</span>
            ))}
        </div>
    ),
}));

const NL = String.fromCharCode(10);

function okResponse<T>(data: T): AxiosResponse<T> {
    return {
        data,
        status: 200,
        statusText: 'OK',
        headers: {},
        config: {} as AxiosResponse['config'],
    };
}

function setNativeInputValue(element: HTMLInputElement | HTMLTextAreaElement, value: string) {
    const proto = element instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
    setter?.call(element, value);
    element.dispatchEvent(new Event('input', { bubbles: true }));
    element.dispatchEvent(new Event('change', { bubbles: true }));
}

function makeJob(overrides: Partial<Job> & { id: string; name: string }): Job {
    return {
        id: overrides.id,
        name: overrides.name,
        model_id: overrides.model_id ?? 'protenix',
        mode: overrides.mode ?? 'predict',
        status: overrides.status ?? 'completed',
        design_count: overrides.design_count ?? 5,
        created_at: overrides.created_at ?? '2026-12-05T00:00:00Z',
        params: overrides.params ?? {},
        ...overrides,
    };
}

const mountedRoots: Array<{ root: Root; container: HTMLDivElement; client?: QueryClient }> = [];

async function mountDom(node: React.ReactNode, client?: QueryClient) {
    const container = document.createElement('div');
    document.body.appendChild(container);
    const root = createRoot(container);
    mountedRoots.push({ root, container, client });
    await act(async () => {
        root.render(node);
        await Promise.resolve();
    });
    return container;
}

async function flushDom() {
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 15));
    });
}

beforeEach(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
    setDraftExecutionPolicy(undefined);
    workbenchPropsHistory.length = 0;
    window.history.replaceState({}, '', '/');
});

afterEach(async () => {
    vi.restoreAllMocks();
    while (mountedRoots.length > 0) {
        const entry = mountedRoots.pop()!;
        await act(async () => {
            entry.root.unmount();
        });
        entry.container.remove();
        entry.client?.clear();
    }
});

describe('Slice 1: D1 remote result policy default and fail-closed clones', () => {
    it('defaults new jobs to automatic when unset while keeping clones and normalizer fail-closed', () => {
        expect(window.localStorage.getItem(RESULT_POLICY_DEFAULT_KEY)).toBeNull();
        expect(newJobExecutionPolicy()).toEqual({ remote_result_policy: 'automatic' });
        expect(initialExecutionPolicy()).toEqual({ remote_result_policy: 'automatic' });

        saveNewJobExecutionPolicy({ remote_result_policy: 'manual' });
        expect(newJobExecutionPolicy()).toEqual({ remote_result_policy: 'manual' });

        saveNewJobExecutionPolicy({ remote_result_policy: 'automatic' });
        expect(newJobExecutionPolicy()).toEqual({ remote_result_policy: 'automatic' });

        expect(normalizeResultPolicy(undefined)).toBe('manual');
        expect(normalizeResultPolicy(null)).toBe('manual');
        expect(normalizeResultPolicy('')).toBe('manual');
        expect(normalizeResultPolicy('bogus')).toBe('manual');
        expect(normalizeResultPolicy('automatic')).toBe('automatic');

        // Legacy cloned job with no remote_result_policy stays fail-closed (manual)
        window.localStorage.setItem('clonedJobData', JSON.stringify({ model_id: 'protenix', params: { sequence: 'ACDE' } }));
        expect(initialExecutionPolicy()).toEqual({ remote_result_policy: 'manual' });

        // Cloned job with explicit automatic preserves automatic
        window.localStorage.setItem('clonedJobData', JSON.stringify({ execution_policy: { remote_result_policy: 'automatic' } }));
        expect(initialExecutionPolicy()).toEqual({ remote_result_policy: 'automatic' });

        // Malformed clone JSON stays fail-closed (manual)
        window.localStorage.setItem('clonedJobData', '{not valid json');
        expect(initialExecutionPolicy()).toEqual({ remote_result_policy: 'manual' });
    });

    it('renders Automatic as default in ExecutionPolicyControl and updates on change', async () => {
        const onChange = vi.fn();
        const container = await mountDom(<ExecutionPolicyControl onChange={onChange} />);
        const select = container.querySelector('select#remote-result-policy') as HTMLSelectElement;
        expect(select).toBeTruthy();
        expect(select.value).toBe('automatic');
        const options = [...select.querySelectorAll('option')].map((o) => o.textContent ?? '');
        expect(options[0]).toContain('Automatic');
        expect(options[0]).toContain('(default)');
        expect(options[1]).toContain('Manual');
        expect(options[1]).not.toContain('(default)');

        await act(async () => {
            select.value = 'manual';
            select.dispatchEvent(new Event('change', { bubbles: true }));
        });
        expect(onChange).toHaveBeenCalledWith({ remote_result_policy: 'manual' });
    });
});

describe('Slice 1: DataViewerLanding batch grouping, uncapped list & batch pull banner', () => {
    it('renders more than 6 jobs, toggles grouped vs flat without hiding non-_msa batches, and triggers batch pull', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const postSpy = vi.spyOn(api, 'post').mockResolvedValue(okResponse({
            accepted: ['job-b1', 'job-b2', 'job-s1'],
            skipped: [],
            errors: [],
            max_concurrency: 3,
        }));

        const jobs: Job[] = [
            makeJob({
                id: 'job-b1',
                name: '22_Ba_complex',
                status: 'awaiting_input',
                execution_target_id: 'vast:123',
                awaiting_input: true,
                awaiting_stage: 'remote_results',
                remote_state: 'results_available',
                params: { batch_id: 'batch-myo', batch_name: 'MyoVB Cohort', chain_labels: { A: 'MyoVBa_GTD', B: 'Rab11a' } },
            }),
            makeJob({
                id: 'job-b2',
                name: '23_Bb_complex',
                status: 'awaiting_input',
                execution_target_id: 'vast:123',
                awaiting_input: true,
                awaiting_stage: 'remote_results',
                remote_state: 'result_pull_failed',
                params: { batch_id: 'batch-myo', batch_name: 'MyoVB Cohort' },
            }),
            makeJob({ id: 'job-b3', name: '24_Bc_complex', params: { batch_id: 'batch-myo', batch_name: 'MyoVB Cohort' } }),
            makeJob({ id: 'job-b4', name: '25_Bd_complex', params: { batch_id: 'batch-myo', batch_name: 'MyoVB Cohort' } }),
            makeJob({ id: 'job-b5', name: '26_Be_complex', params: { batch_id: 'batch-myo', batch_name: 'MyoVB Cohort' } }),
            makeJob({
                id: 'job-s1',
                name: 'Standalone_01',
                status: 'awaiting_input',
                execution_target_id: 'vast:123',
                awaiting_input: true,
                awaiting_stage: 'remote_results',
                remote_state: 'results_available',
            }),
            makeJob({ id: 'job-s2', name: 'Standalone_02' }),
            makeJob({ id: 'job-s3', name: 'Standalone_03' }),
            makeJob({ id: 'job-s4', name: 'Standalone_04' }),
        ];

        const onSelectJob = vi.fn();
        const container = await mountDom(
            <QueryClientProvider client={client}>
                <DataViewerLanding
                    jobs={jobs}
                    jobsLoading={false}
                    onBrowseJobs={vi.fn()}
                    onSelectJob={onSelectJob}
                    onImportComplete={vi.fn()}
                />
            </QueryClientProvider>,
            client,
        );

        // All 9 jobs rendered — no 6-item cap, and non-_msa batch runs are visible
        for (const job of jobs) {
            expect(container.textContent).toContain(job.name);
        }
        expect(container.querySelector('[data-batch-group="batch-myo"]')).toBeTruthy();
        expect(container.textContent).toContain('MyoVB Cohort');
        expect(container.textContent).toContain('A: MyoVBa_GTD');

        // Batch pull banner calls POST /api/jobs/batch-pull-results
        const banner = container.querySelector('[data-testid="batch-pull-banner"]');
        expect(banner).toBeTruthy();
        const pullAllBtn = [...(banner?.querySelectorAll('button') ?? [])].find((b) =>
            b.textContent?.includes('Pull all 3 ready'),
        );
        expect(pullAllBtn).toBeTruthy();
        await act(async () => {
            pullAllBtn?.click();
            await Promise.resolve();
        });
        expect(postSpy).toHaveBeenCalledWith('/api/jobs/batch-pull-results', {
            job_ids: ['job-b1', 'job-b2', 'job-s1'],
            max_concurrency: 3,
        });

        // Toggle to Flat list and back
        const flatBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Flat list');
        expect(flatBtn).toBeTruthy();
        await act(async () => {
            flatBtn?.click();
        });
        expect(container.querySelector('[data-batch-group="batch-myo"]')).toBeNull();
        for (const job of jobs) {
            expect(container.textContent).toContain(job.name);
        }
    });
});

describe('Slice 2: pdbUtils COMPND/HETNAM and mmCIF entity chain display names', () => {
    it('parses PDB COMPND multi-line MOLECULE/CHAIN and HETNAM into Chain.name and chainNames', () => {
        const pdb = [
            'HEADER    MOTOR COMPLEX                           05-DEC-26   1MYO',
            'COMPND    MOL_ID: 1;',
            'COMPND   2 MOLECULE: MYOSIN-VB GLOBULAR TAIL',
            'COMPND   3 DOMAIN;',
            'COMPND   4 CHAIN: A, C;',
            'COMPND   5 MOL_ID: 2;',
            'COMPND   6 MOLECULE: RAB11A GTPASE;',
            'COMPND   7 CHAIN: B;',
            'HETNAM     GTP GUANOSINE-5-TRIPHOSPHATE',
            'ATOM      1  CA  MET A   1      10.000  10.000  10.000  1.00 90.00           C',
            'ATOM      2  CA  ALA A   2      13.800  10.000  10.000  1.00 92.00           C',
            'ATOM      3  CA  GLY B   1      20.000  10.000  10.000  1.00 88.00           C',
            'ATOM      4  CA  MET C   1      30.000  10.000  10.000  1.00 91.00           C',
            'HETATM    5  PG  GTP D 301      22.000  11.000  10.000  1.00 85.00           P',
            'END',
        ].join(NL);

        const parsed = parsePDB(pdb);
        const byId = Object.fromEntries(parsed.chains.map((c) => [c.id, c]));
        expect(byId.A.name).toBe('MYOSIN-VB GLOBULAR TAIL DOMAIN');
        expect(byId.C.name).toBe('MYOSIN-VB GLOBULAR TAIL DOMAIN');
        expect(byId.B.name).toBe('RAB11A GTPASE');
        expect(parsed.chainNames).toMatchObject({
            A: 'MYOSIN-VB GLOBULAR TAIL DOMAIN',
            B: 'RAB11A GTPASE',
            C: 'MYOSIN-VB GLOBULAR TAIL DOMAIN',
            D: 'GUANOSINE-5-TRIPHOSPHATE',
        });
    });

    it('parses mmCIF _entity.pdbx_description (loop and key-value) and non-polymer ligands', () => {
        const loopCif = [
            'data_complex',
            'loop_',
            '_entity.id',
            '_entity.type',
            '_entity.pdbx_description',
            `1 polymer 'MyoVBa GTD'`,
            `2 polymer 'Rab11a'`,
            `3 non-polymer 'GTP cofactor'`,
            'loop_',
            '_entity_poly.entity_id',
            '_entity_poly.pdbx_strand_id',
            '1 A',
            '2 B',
            'loop_',
            '_struct_asym.id',
            '_struct_asym.entity_id',
            'A 1',
            'B 2',
            'C 3',
            'loop_',
            '_atom_site.group_PDB',
            '_atom_site.id',
            '_atom_site.label_atom_id',
            '_atom_site.label_comp_id',
            '_atom_site.label_asym_id',
            '_atom_site.label_entity_id',
            '_atom_site.label_seq_id',
            '_atom_site.auth_seq_id',
            '_atom_site.auth_asym_id',
            '_atom_site.Cartn_x',
            '_atom_site.Cartn_y',
            '_atom_site.Cartn_z',
            'ATOM 1 CA MET A 1 1 1 A 1.0 2.0 3.0',
            'ATOM 2 CA GLY B 2 1 1 B 4.0 5.0 6.0',
            'HETATM 3 PG GTP C 3 . 301 C 7.0 8.0 9.0',
        ].join(NL);

        const parsedLoop = parseStructureContent(loopCif, 'complex.cif');
        const loopById = Object.fromEntries(parsedLoop.chains.map((c) => [c.id, c]));
        expect(loopById.A.name).toBe('MyoVBa GTD');
        expect(loopById.B.name).toBe('Rab11a');
        expect(parsedLoop.chainNames).toMatchObject({ A: 'MyoVBa GTD', B: 'Rab11a', C: 'GTP cofactor' });

        const kvCif = [
            'data_single',
            '_entity.id 1',
            `_entity.pdbx_description 'Alpha-synuclein'`,
            '_struct_asym.id A',
            '_struct_asym.entity_id 1',
            'loop_',
            '_atom_site.group_PDB',
            '_atom_site.id',
            '_atom_site.label_atom_id',
            '_atom_site.label_comp_id',
            '_atom_site.label_asym_id',
            '_atom_site.label_entity_id',
            '_atom_site.label_seq_id',
            '_atom_site.auth_seq_id',
            '_atom_site.auth_asym_id',
            'ATOM 1 CA MET A 1 1 1 A',
        ].join(NL);

        const parsedKv = parseStructureContent(kvCif, 'single.cif');
        expect(parsedKv.chains[0]?.name).toBe('Alpha-synuclein');
        expect(parsedKv.chainNames?.A).toBe('Alpha-synuclein');
    });
});

describe('Slice 2: StructurePredictionTemplate editable chain display names & submission', () => {
    it('autofills Chain A display name from FASTA header and sends params.chain_labels without mutating sequence', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
            if (url.includes('/api/execution-targets')) return okResponse([]);
            return okResponse([]);
        });
        const postSpy = vi.spyOn(api, 'post').mockResolvedValue(okResponse({ id: 'job-created-1' }));
        const onJobSubmitted = vi.fn();

        const container = await mountDom(
            <MemoryRouter>
                <QueryClientProvider client={client}>
                    <StructurePredictionTemplate onJobSubmitted={onJobSubmitted} />
                </QueryClientProvider>
            </MemoryRouter>,
            client,
        );
        await flushDom();

        const seqTextarea = container.querySelector('textarea[placeholder*="Enter amino acid sequence"]') as HTMLTextAreaElement;
        expect(seqTextarea).toBeTruthy();
        await act(async () => {
            setNativeInputValue(seqTextarea, ['>MyoVBa_GTD', 'MKTLLVAA'].join(NL));
        });

        const chainInput = container.querySelector('input[aria-label="Chain A display name"]') as HTMLInputElement;
        expect(chainInput).toBeTruthy();
        expect(chainInput.value).toBe('MyoVBa_GTD');

        await act(async () => {
            setNativeInputValue(chainInput, 'MyoVBa_GTD_custom');
        });
        expect(chainInput.value).toBe('MyoVBa_GTD_custom');

        const submitBtn = [...container.querySelectorAll('button')].find((b) =>
            (b.textContent ?? '').includes('Launch Prediction'),
        );
        expect(submitBtn).toBeTruthy();
        await act(async () => {
            submitBtn?.click();
            await Promise.resolve();
        });
        await flushDom();

        const jobPostCall = postSpy.mock.calls.find(([url]) => url === '/api/jobs');
        expect(jobPostCall).toBeTruthy();
        const payload = jobPostCall?.[1] as { params: Record<string, unknown> };
        expect(payload.params.sequence).toBe('MKTLLVAA');
        expect(payload.params.chain_labels).toEqual({ A: 'MyoVBa_GTD_custom' });
    });

    it('includes params.chain_labels in draft params without mutating complex_components', () => {
        const components = [
            { id: 'A', type: 'protein' as const, sequence: 'MKTLLV', name: 'MyoVBa_GTD', count: 1 },
            { id: 'B', type: 'protein' as const, sequence: 'GTRKLV', name: 'Rab11a', count: 1 },
        ];
        const draft = buildTemplateDraftParams({
            initialValues: undefined,
            jobName: 'Complex run',
            primaryInput: 'MKTLLV',
            primarySequenceError: undefined,
            sequence: 'MKTLLV',
            sequenceName: 'MyoVBa_GTD',
            primaryChainId: 'A',
            executionTargetId: null,
            continuationSource: null,
            continuationCandidateSource: null,
            continuationRecipe: undefined,
            continuationChains: [],
            continuationChain: '',
            resolvedPredictorSelection: {
                valid: true,
                requestedSelection: 'protenix',
                canonicalModelId: 'protenix',
                label: 'Protenix',
                usesBoltz: false,
                usesProtenix: true,
                usesEsmFold2: false,
                isBoltzApi: false,
                isBoltzCp: false,
                error: null,
            } as never,
            launchConfig: { showParallelJobs: false } as never,
            numParallelJobs: 1,
            pinnedGpus: [],
            lockGpus: false,
            allowRetries: true,
            runFrustratometer: false,
            frustratometerSettings: {} as never,
            isBoltzCpLaunch: false,
            usesFoldCp: false,
            usesOpendde: false,
            esmfold2Settings: hydrateEsmfold2Settings(),
            openddeSettings: hydrateOpenDDESettings(),
            chemistryComponents: components as never,
            esmComponents: {},
            sequenceAnnotationOrigins: {},
            bcpRequestedSizeCp: 1,
            bcpOutputFormat: 'mmcif',
            bcpWriteFullPae: false,
            bcpSeed: '',
            boltzCpGpuIds: '',
            boltzCpSizeCp: 1,
            boltzSeed: '',
            boltzUseMsa: true,
            boltzRecyclingSteps: 3,
            boltzSamplingSteps: 200,
            boltzNumSamples: 1,
            boltzUsePotentials: false,
            boltzMaxParallelSamples: 1,
            boltzTargetGeometryMode: 'none' as never,
            boltzMethod: '',
            protenixModelWeights: 'protenix_base_default_v0.5.0',
            protenixSeeds: '101',
            protenixNSample: 5,
            protenixNStep: 200,
            protenixNCycle: 10,
            protenixUseMsa: true,
            msaBackend: 'colabfold_api',
            protenixTargetGeometryMode: 'none' as never,
            msaProvider: 'colabfold_api',
            msaPreset: 'balanced',
            neurosnapMsa: {} as never,
            colabfoldMsa: {} as never,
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
            complexMode: true,
            buildComplexComponents: () => ({
                components: components as never,
                resolvedPrimaryId: 'A',
                binderIds: ['B'],
            }),
            sequenceBatchInput: '',
            sequenceBatchPrefix: 'var',
            batchEntriesPreview: [],
            resolvedSequenceBatchComponentId: 'A',
            chainLabels: { A: 'MyoVBa_GTD', B: 'Rab11a' },
        });

        expect(draft.chain_labels).toEqual({ A: 'MyoVBa_GTD', B: 'Rab11a' });
        expect(Array.isArray(draft.complex_components)).toBe(true);
        expect((draft.complex_components as Array<{ sequence: string }>).map((c) => c.sequence)).toEqual(['MKTLLV', 'GTRKLV']);
    });
});

describe('Slice 3: predictionDisplayLabel seed-aware labels', () => {
    it('renders distinct seed and sample labels without repeated Sample 0', () => {
        const designs = [
            { name: 'sample_0', pdb_path: '/runs/job1/seed_104/predictions/myo_seed_104_sample_0.cif' },
            { name: 'sample_0', native_sample: { producer_sample: 'seed_104_sample_1' } },
            { name: 'sample_0', provenance: { seed: 105, sample: 0 } },
        ];

        expect(extractPredictionSeedSample(designs[0])).toEqual({ seed: 104, sample: 0, rank: null });
        const labels = designs.map((d, idx) => predictionDisplayLabel(d, idx));
        expect(labels).toEqual(['s104 · #1', 's104 · #2', 's105 · #1']);
        expect(new Set(labels).size).toBe(3);
        expect(labels.some((l) => l.toLowerCase().includes('sample 0'))).toBe(false);
    });
});

describe('Slice 3: StructurePredictionWorkspace, MolstarDirectAdapter & scene presentation', () => {
    it('renders seed filter, ipTM rail, named chains, coloring toggles, inline rename, matrix, pLDDT ranges, display-cif and compare cohort CTA', async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const setActiveTab = vi.fn();

        const job = makeJob({
            id: 'job-spw',
            name: '22_Ba_MyoVB_Rab11a',
            model_id: 'protenix',
            status: 'completed',
            params: {
                protenix_seeds: '101,104',
                complex_components: [
                    { id: 'A', type: 'protein', sequence: 'MKTLLV', name: 'MyoVBa_GTD', count: 1 },
                    { id: 'B', type: 'protein', sequence: 'GTRKLV', name: 'Rab11a', count: 1 },
                ],
                chain_labels: { A: 'MyoVBa_GTD', B: 'Rab11a' },
            },
        });

        const designs: Design[] = [
            {
                id: 'd-1',
                job_id: 'job-spw',
                name: 'sample_0',
                pdb_path: '/runs/job-spw/seed_104/sample_0.cif',
                plddt: 91.4,
                ptm: 0.88,
                iptm: 0.86,
                ranking_score: 0.8712,
                pair_chains_iptm: { '0': { '0': 0.91, '1': 0.86 }, '1': { '0': 0.84, '1': 0.89 } },
            },
            {
                id: 'd-2',
                job_id: 'job-spw',
                name: 'sample_1',
                pdb_path: '/runs/job-spw/seed_104/sample_1.cif',
                plddt: 88.2,
                ptm: 0.85,
                iptm: 0.81,
                ranking_score: 0.8220,
            },
            {
                id: 'd-3',
                job_id: 'job-spw',
                name: 'sample_0',
                pdb_path: '/runs/job-spw/seed_101/sample_0.cif',
                plddt: 84.5,
                ptm: 0.80,
                iptm: 0.77,
                ranking_score: 0.7810,
            },
        ];

        vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
            if (url.includes('/chain-metrics')) {
                return okResponse({
                    A: { type: 'protein', length: 3, avg_plddt: 92.0, plddt: [91, 92, 93], residue_numbers: [1, 2, 3] },
                    B: { type: 'protein', length: 2, avg_plddt: 89.5, plddt: [89, 90], residue_numbers: [1, 2] },
                });
            }
            if (url.includes('/residue-metrics')) {
                return okResponse({});
            }
            return okResponse({ status: 'ok', artifacts: [] });
        });

        const patchSpy = vi.spyOn(api, 'patch').mockResolvedValue(okResponse({
            job_id: 'job-spw',
            chain_labels: { A: 'MyoVBa_GTD', B: 'Rab11a_Q70L' },
        }));

        const container = await mountDom(
            <QueryClientProvider client={client}>
                <ResultsViewContext.Provider value={{ setActiveTab } as unknown as ResultsViewModel}>
                    <StructurePredictionWorkspace
                        job={job}
                        designs={designs}
                        totalDesigns={designs.length}
                        selectedDesignId="d-1"
                        onSelectDesign={vi.fn()}
                        onOpenStructure={vi.fn()}
                        onCompare={vi.fn()}
                        operationIds={[]}
                        onOperationToggle={vi.fn()}
                    />
                </ResultsViewContext.Provider>
            </QueryClientProvider>,
            client,
        );
        await flushDom();

        // Sample rail has ipTM column and distinct seed labels
        const headers = [...container.querySelectorAll('.spw-table thead th')].map((th) => th.textContent?.trim());
        expect(headers).toContain('ipTM');
        expect(container.textContent).toContain('s104 · #1');
        expect(container.textContent).toContain('s104 · #2');
        expect(container.textContent).toContain('s101 · #1');

        // Seed filter narrows visible rows
        const seed101Btn = [...container.querySelectorAll('.spw-seed-pill')].find((b) => b.textContent?.trim() === 's101');
        expect(seed101Btn).toBeTruthy();
        await act(async () => {
            seed101Btn?.click();
        });
        expect(container.querySelectorAll('.spw-table tbody tr').length).toBe(1);
        const allSeedBtn = [...container.querySelectorAll('.spw-seed-pill')].find((b) => (b.textContent ?? '').startsWith('All'));
        await act(async () => {
            allSeedBtn?.click();
        });
        expect(container.querySelectorAll('.spw-table tbody tr').length).toBe(3);

        // Named chain legend pills and named ConfidenceProfile traces
        expect(container.textContent).toContain('A · MyoVBa_GTD');
        expect(container.textContent).toContain('B · Rab11a');
        const profileTraces = container.querySelector('[data-testid="mock-confidence-profile"]')?.textContent ?? '';
        expect(profileTraces).toContain('A · MyoVBa_GTD');
        expect(profileTraces).toContain('B · Rab11a');

        // Coloring toggles (By Chain / pLDDT / Interface <4.5 Å)
        const byChainBtn = [...container.querySelectorAll('.spw-color-btn')].find((b) => b.textContent?.trim() === 'By Chain');
        const interfaceBtn = [...container.querySelectorAll('.spw-color-btn')].find((b) => (b.textContent ?? '').includes('Interface'));
        expect(byChainBtn).toBeTruthy();
        expect(interfaceBtn).toBeTruthy();
        await act(async () => {
            byChainBtn?.click();
        });
        expect(container.querySelector('[data-testid="mock-workbench"]')?.getAttribute('data-active-metric')).toBe('by-chain');
        expect(container.textContent).toContain('coloured by Chain');
        await act(async () => {
            interfaceBtn?.click();
        });
        expect(container.textContent).toContain('Interface <4.5 Å');

        // Chain-pair ipTM matrix is collapsed by default with named top-pair summary
        const matrixDetails = container.querySelector('details[aria-label="Chain-pair ipTM matrix"]') as HTMLDetailsElement;
        expect(matrixDetails).toBeTruthy();
        expect(matrixDetails.open).toBe(false);
        expect(matrixDetails.textContent).toContain('A · MyoVBa_GTD');
        expect(matrixDetails.textContent).toContain('B · Rab11a');
        expect(matrixDetails.textContent).toContain('0.860');

        // Download Display mmCIF link
        const displayCifLink = [...container.querySelectorAll('a')].find((a) =>
            (a.getAttribute('href') ?? '').includes('/api/jobs/job-spw/designs/d-1/display-cif'),
        );
        expect(displayCifLink).toBeTruthy();

        // Compare Cohort CTA switches ResultsViewContext tab to compare
        const compareCohortBtn = container.querySelector('[data-testid="spw-compare-cohort"]') as HTMLButtonElement;
        expect(compareCohortBtn).toBeTruthy();
        await act(async () => {
            compareCohortBtn.click();
        });
        expect(setActiveTab).toHaveBeenCalledWith('compare');

        // Inline Rename chains editor persists via PATCH /api/jobs/:id/chain-labels
        const renameBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Rename chains');
        expect(renameBtn).toBeTruthy();
        await act(async () => {
            renameBtn?.click();
        });
        const chainBInput = container.querySelector('input[aria-label="Chain B label"]') as HTMLInputElement;
        expect(chainBInput).toBeTruthy();
        await act(async () => {
            setNativeInputValue(chainBInput, 'Rab11a_Q70L');
        });
        const saveBtn = [...container.querySelectorAll('button[type="submit"]')].find((b) =>
            (b.textContent ?? '').includes('Save chain names'),
        );
        await act(async () => {
            saveBtn?.click();
            await Promise.resolve();
        });
        await flushDom();
        expect(patchSpy).toHaveBeenCalledWith('/api/jobs/job-spw/chain-labels', {
            chain_labels: { A: 'MyoVBa_GTD', B: 'Rab11a_Q70L' },
        });
        expect(container.textContent).toContain('B · Rab11a_Q70L');
    });

    it('formats escaped Mol* chain tooltips and forwards chainLabels through toDirectPresentation', () => {
        const tooltip = formatMolstarChainTooltip(
            [{ authAsymId: 'A', labelAsymId: 'A' }, { authAsymId: 'B', labelAsymId: 'B' }],
            { A: 'MyoVBa <GTD>', B: 'Rab11a' },
        );
        expect(tooltip).toBe('MyoVBa &lt;GTD&gt; <small>(Chain A)</small><br/>Rab11a <small>(Chain B)</small>');
        expect(formatMolstarChainTooltip(['Z'], { A: 'MyoVBa' })).toBeUndefined();

        const presentation = toDirectPresentation({
            presentation: {
                colorQueries: [],
                chainLabels: { A: 'MyoVBa_GTD', B: 'Rab11a' },
            },
        } as never);
        expect(presentation.chainLabels).toEqual({ A: 'MyoVBa_GTD', B: 'Rab11a' });
    });
});
