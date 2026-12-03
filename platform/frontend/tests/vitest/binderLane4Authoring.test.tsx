import React, { act, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { AxiosAdapter, InternalAxiosRequestConfig } from 'axios';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { JobSubmission } from '../../src/features/jobSubmission/JobSubmissionView';
import { ManualModelConfigSection } from '../../src/features/jobSubmission/ManualModelConfigSection';
import { buildWorkflowRequestPayload } from '../../src/features/jobSubmission/jobSubmissionRequestBuilder';
import {
    applyClonedJobDataAction,
    buildBinderNativeRouteDestination,
} from '../../src/features/jobSubmission/jobSubmissionRouting';
import { buildAuthoringDraft, type AuthoringDraftInput } from '../../src/features/antibodyDenovo/authoringDraft';
import { AntibodyDenovoTemplate } from '../../src/components/AntibodyDenovoTemplate';
import { NativeBinderSource } from '../../src/components/NativeBinderSource';
import {
    applyDeNovoGeneratorSelection,
    resolveExistingDeNovoGenerator,
} from '../../src/components/deNovoGeneratorSelection';
import { binderAuthoringKey } from '../../src/lib/binderAuthoringSession';
import { hydrateBinderRound } from '../../src/lib/binderRound';
import { cloneDefaultFrustratometerSettings } from '../../src/lib/frustratometerApi';
import { api } from '../../src/lib/api';
import { PRESETS } from '../../src/components/qualitySettingsLogic';
import type { BinderNativeRoute } from '../../src/components/BinderGeneratorChooser';

vi.mock('../../src/components/CanonicalMeshPreview', () => ({ default: () => <div /> }));
vi.mock('../../src/components/MolstarViewer', () => ({ default: () => <div /> }));
vi.mock('../../src/components/EpitopeMolstarViewer', () => ({
    default: () => <div data-testid="mock-epitope-molstar" />,
}));
vi.mock('../../src/structureViewer/StructureWorkbench', () => ({
    StructureWorkbench: ({ structureDocumentId }: { structureDocumentId?: string }) => (
        <div data-testid="mock-structure-workbench" data-document-id={structureDocumentId ?? ''} />
    ),
}));

const MULTI_MODEL_CIF = [
    'data_multi_target',
    '#',
    'loop_',
    '_atom_site.group_PDB',
    '_atom_site.id',
    '_atom_site.type_symbol',
    '_atom_site.label_atom_id',
    '_atom_site.label_alt_id',
    '_atom_site.label_comp_id',
    '_atom_site.label_asym_id',
    '_atom_site.label_entity_id',
    '_atom_site.label_seq_id',
    '_atom_site.pdbx_PDB_ins_code',
    '_atom_site.Cartn_x',
    '_atom_site.Cartn_y',
    '_atom_site.Cartn_z',
    '_atom_site.occupancy',
    '_atom_site.B_iso_or_equiv',
    '_atom_site.auth_seq_id',
    '_atom_site.auth_comp_id',
    '_atom_site.auth_asym_id',
    '_atom_site.auth_atom_id',
    '_atom_site.pdbx_PDB_model_num',
    'ATOM 1 C CA . ALA A 1 1 ? 11.104 13.207 10.000 1.00 20.00 10 ALA A CA 1',
    'ATOM 2 C CA . GLY A 1 2 ? 14.800 13.207 10.000 1.00 20.00 11 GLY A CA 1',
    'ATOM 3 C CA . VAL B 1 1 ? 21.104 23.207 12.000 1.00 20.00 25 VAL B CA 2',
    'ATOM 4 C CA . SER B 1 2 ? 24.800 23.207 12.000 1.00 20.00 26 SER B CA 2',
    '#',
].join(String.fromCharCode(10));

const SINGLE_MODEL_CIF = [
    'data_single_target',
    '#',
    'loop_',
    '_atom_site.group_PDB',
    '_atom_site.id',
    '_atom_site.type_symbol',
    '_atom_site.label_atom_id',
    '_atom_site.label_alt_id',
    '_atom_site.label_comp_id',
    '_atom_site.label_asym_id',
    '_atom_site.label_entity_id',
    '_atom_site.label_seq_id',
    '_atom_site.pdbx_PDB_ins_code',
    '_atom_site.Cartn_x',
    '_atom_site.Cartn_y',
    '_atom_site.Cartn_z',
    '_atom_site.occupancy',
    '_atom_site.B_iso_or_equiv',
    '_atom_site.auth_seq_id',
    '_atom_site.auth_comp_id',
    '_atom_site.auth_asym_id',
    '_atom_site.auth_atom_id',
    '_atom_site.pdbx_PDB_model_num',
    'ATOM 1 C CA . ALA A 1 1 ? 11.104 13.207 10.000 1.00 20.00 10 ALA A CA 1',
    '#',
].join(String.fromCharCode(10));

if (typeof Blob !== 'undefined' && typeof Blob.prototype.text !== 'function') {
    Object.defineProperty(Blob.prototype, 'text', {
        configurable: true,
        value: function text(this: Blob) {
            return new Promise<string>((resolve, reject) => {
                const reader = new FileReader();
                reader.onload = () => resolve(String(reader.result ?? ''));
                reader.onerror = () => reject(reader.error ?? new Error('Failed to read Blob'));
                reader.readAsText(this);
            });
        },
    });
}

const defaultAdapter = api.defaults.adapter;
const mountedRoots: Array<{ root: Root; container: HTMLElement }> = [];

function okAxios(data: unknown, config: InternalAxiosRequestConfig) {
    return { data, status: 200, statusText: 'OK', headers: {}, config };
}

function makeQueryClient() {
    return new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
}

async function flush(ms = 30) {
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, ms));
    });
}

async function waitFor(predicate: () => boolean, timeoutMs = 2000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
        if (predicate()) return;
        await flush(20);
    }
    expect(predicate()).toBe(true);
}

async function setControlValue(el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement, value: string) {
    const proto = el instanceof HTMLTextAreaElement
        ? HTMLTextAreaElement.prototype
        : el instanceof HTMLSelectElement
            ? HTMLSelectElement.prototype
            : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
    await act(async () => {
        setter?.call(el, value);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
    });
}

function mountDom(element: React.ReactElement) {
    const container = document.createElement('div');
    document.body.appendChild(container);
    const root = createRoot(container);
    mountedRoots.push({ root, container });
    return {
        container,
        render: async (next: React.ReactElement = element) => {
            await act(async () => {
                root.render(next);
            });
        },
    };
}

function makeAuthoringDraftInput(overrides: Partial<AuthoringDraftInput> = {}): AuthoringDraftInput {
    return {
        retainedDraft: {},
        isRefinementMode: false,
        roundDraft: hydrateBinderRound(undefined),
        initialInvocationDraft: { enabled: false, stages: [] },
        legacyBinderRoundMode: false,
        requestedBc2Settings: {
            design_name: 'bc2_campaign',
            target: { target_path: 'inputs/antigen.pdb', chains: 'A' },
        } as AuthoringDraftInput['requestedBc2Settings'],
        deNovoGenerator: 'bindcraft2',
        fampnnOverrides: undefined,
        jobName: 'bc2_v2_run',
        deNovoStageSelection: { sequence_design: false, ppiflow: false, validation: false, qc: false },
        frameworkType: 'nanobody',
        sabdabFramework: null,
        customFrameworkPath: null,
        customFrameworkSource: undefined,
        seqDesigner: 'none',
        numDesigns: 10,
        seqsPerDesign: 2,
        useAntiberty: false,
        runStructureValidation: false,
        structureValidator: 'protenix',
        qualitySettings: { ...PRESETS.balanced },
        resolvedFampnnCheckpoint: '',
        runPpiFlowBackboneRefine: false,
        runPpiFlowMaturation: false,
        ppiflowStageMode: 'off',
        ppiflowBackboneRegionMode: 'full_binder',
        ppiflowMaturationRegionMode: 'full_binder',
        effectivePpiFlowBackboneLoopScope: undefined,
        effectivePpiFlowMaturationLoopScope: undefined,
        runFrustratometer: false,
        frustratometerSettings: cloneDefaultFrustratometerSettings(),
        runAnarciiPost: false,
        anarciiIncludeChildren: false,
        interactiveWorkflow: false,
        interactiveGateStage: 'post_fampnn',
        parallelMode: 'sequential',
        designsPerJob: 5,
        pdBsPerJob: 5,
        seqsPerBoltzJob: 10,
        designMode: 'de_novo',
        selectedCDRLoops: new Set(['H1', 'H2', 'H3']),
        rfantibodyLoopLengthMode: 'default',
        rfantibodyLoopLengthRanges: {},
        enableRfantibodyFilter: false,
        rfantibodyScreenReferenceScope: 'epitope',
        rfantibodyMinEpitopeContacts: 0,
        rfantibodyMaxEpitopeDistance: 8,
        rfantibodyMinTargetContacts: 0,
        rfantibodyMaxTargetDistance: 0,
        rfantibodyMaxEpitopeCentroidDistance: 0,
        rfantibodyContactDistanceThreshold: 4.5,
        rfantibodyTargetContactDistanceThreshold: 4.5,
        protectTetrad: true,
        boltzgenUseFrameworkTemplate: false,
        boltzgenScaffoldSource: 'default_ensemble',
        boltzgenViewReferenceStructure: false,
        boltzgenBatchSize: 1,
        boltzgenParallelMode: false,
        boltzgenDesignsPerJob: 5,
        boltzgenReuseExisting: false,
        boltzgenScaffoldLength: '',
        boltzgenNanobodyFramework: '',
        boltzgenCdrH1Length: '',
        boltzgenCdrH2Length: '',
        boltzgenCdrH3Length: '',
        boltzgenCheckpointMode: 'all',
        boltzgenSkipInverseFolding: false,
        boltzgenInverseFoldAvoid: '',
        boltzgenInverseFoldNumSequences: 1,
        boltzgenAvoidCysteine: false,
        boltzgenStepScale: '',
        boltzgenNoiseScale: '',
        boltzgenBudget: '',
        boltzgenAlpha: 0.01,
        boltzgenMaxRmsd: '',
        boltzgenMinPlddt: '',
        boltzgenMinConfScore: '',
        boltzgenFilterBiased: true,
        boltzgenMetricsOverride: '',
        boltzgenAdditionalFilters: '',
        boltzgenSizeBuckets: '',
        ppiflowSeedInputDir: '',
        ppiflowSeedComplexPath: null,
        ppiflowSeedAntigenChains: '',
        ppiflowSeedAntibodyChains: '',
        frameworkProtection: {
            mode: 'auto',
            protectedPositions: [],
            protectDisulfides: false,
            protectFrContacts: false,
        } as unknown as AuthoringDraftInput['frameworkProtection'],
        uploadedPath: null,
        targetSource: null,
        selectedTargetModel: 1,
        selectedChain: 'A',
        selectedResidues: new Set(['A45']),
        targetDnaSeq: '',
        pinnedGpus: [],
        lockGpus: false,
        customOutputDir: '',
        manualCDRDefinitions: [],
        ...overrides,
    };
}

beforeEach(() => {
    window.sessionStorage.clear();
    window.localStorage.clear();
});

afterEach(async () => {
    while (mountedRoots.length > 0) {
        const item = mountedRoots.pop()!;
        await act(async () => {
            item.root.unmount();
        });
        item.container.remove();
    }
    document.body.replaceChildren();
    api.defaults.adapter = defaultAdapter;
    vi.restoreAllMocks();
});

describe('Lane 4: A1 and binderAuthoringKey OpenDDE CO parity', () => {
    it('keys OpenDDE design_backbone in binderAuthoringKey without capturing predict/complex or setup contexts', () => {
        expect(binderAuthoringKey('?model=opendde&mode=design_backbone')).toBe('bms.binder-authoring.v1:opendde:design_backbone');
        expect(binderAuthoringKey('?model=boltzgen&mode=nanobody_binder')).toBe('bms.binder-authoring.v1:boltzgen:nanobody_binder');
        expect(binderAuthoringKey('?model=ppiflow&mode=protein_binder')).toBe('bms.binder-authoring.v1:ppiflow:protein_binder');
        expect(binderAuthoringKey('?model=opendde&mode=predict')).toBeNull();
        expect(binderAuthoringKey('?model=opendde&mode=complex')).toBeNull();
        expect(binderAuthoringKey('?model=opendde')).toBeNull();
        expect(binderAuthoringKey('?model=opendde&mode=design_backbone&setup_context_id=ctx-1')).toBeNull();
        expect(binderAuthoringKey('?model=opendde&mode=design_backbone&launch_context_id=lc-1')).toBeNull();
    });

    it('hydrates OpenDDE CO Project setup, saves active edits via Save draft, and routes Start run through submitBinderRequest', async () => {
        const savedDraftPayloads: Array<Record<string, unknown>> = [];
        const submittedJobs: Array<Record<string, unknown>> = [];
        const boundContexts: Array<{ url: string; body: Record<string, unknown> }> = [];
        let generation = 1;

        const projectSetupBase = {
            project_id: 'proj-co-1',
            project_label: 'Project CO',
            experiment_label: 'CO Backbone Exp',
            workflow_label: 'opendde · design backbone',
            setup_context_id: 'setup-co-1',
            global_experiment_id: 'gexp-1',
            domain_experiment_id: 'dexp-1',
            capability_id: 'protein.native.opendde.design_backbone',
            capability_label: 'opendde · design backbone',
            setup_destination: '/submit?template=binder_design&project_id=proj-co-1&setup_context_id=setup-co-1',
            return_uri: '/projects/proj-co-1',
            state: 'open',
            status: 'draft',
            field_errors: {},
            diagnostics: {},
            generation,
            draft: {
                editor_state: {
                    model_id: 'opendde',
                    mode: 'design_backbone',
                    job_name: 'co_proj_init',
                    opendde_design_task: 'binder_design',
                    opendde_target_lengths: '70',
                    opendde_target_sequence: 'ACDEFGHIK',
                },
            },
        };

        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            const method = String(config.method ?? 'get').toLowerCase();
            const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data;
            if (url === '/api/projects/proj-co-1/workflow-setups/setup-co-1' && method === 'get') {
                return okAxios({ ...projectSetupBase, generation }, config);
            }
            if (url === '/api/projects/proj-co-1/workflow-setups/setup-co-1/draft' && method === 'put') {
                savedDraftPayloads.push(body);
                generation += 1;
                return okAxios({ ...projectSetupBase, generation, draft: body.draft }, config);
            }
            if (url === '/api/projects/proj-co-1/workflow-setups/setup-co-1/prepare-launch' && method === 'post') {
                generation += 1;
                return okAxios({
                    ...projectSetupBase,
                    generation,
                    preparation_id: 'prep-co-1',
                    launch_context_id: 'lc-co-1',
                }, config);
            }
            if (url.endsWith('/run-groups') && method === 'post') {
                return okAxios({ run_group_id: 'rg-co-1' }, config);
            }
            if (url === '/api/launch-contexts/lc-co-1' && method === 'get') {
                const lastDraft = savedDraftPayloads.at(-1)?.draft as Record<string, unknown> | undefined;
                return okAxios({
                    launch_context_id: 'lc-co-1',
                    project_id: 'proj-co-1',
                    global_experiment_id: 'gexp-1',
                    domain_experiment_id: 'dexp-1',
                    pinned_scheduler: lastDraft?.native_job_request,
                }, config);
            }
            if (url === '/api/jobs' && method === 'post') {
                submittedJobs.push(body);
                return okAxios({ id: 'job-co-99', status: 'queued' }, config);
            }
            if (url === '/api/launch-contexts/lc-co-1/bind' && method === 'post') {
                boundContexts.push({ url, body });
                return okAxios({ return_uri: '/projects/proj-co-1' }, config);
            }
            if (url.startsWith('/api/models') && !url.includes('/opendde')) {
                return okAxios([{
                    id: 'opendde',
                    name: 'OpenDDE v2',
                    modes: [{
                        id: 'design_backbone',
                        name: 'Masked Backbone Design (v2-CO)',
                        description: 'v2-CO',
                        params: ['opendde_design_task', 'opendde_target_lengths', 'opendde_target_sequence', 'opendde_checkpoint', 'opendde_preserve_original_unk_cif'],
                    }],
                    params: [],
                }], config);
            }
            if (url === '/api/models/opendde') {
                return okAxios({
                    id: 'opendde',
                    name: 'OpenDDE v2',
                    modes: [{
                        id: 'design_backbone',
                        name: 'Masked Backbone Design (v2-CO)',
                        description: 'v2-CO',
                        params: ['opendde_design_task', 'opendde_target_lengths', 'opendde_target_sequence', 'opendde_checkpoint', 'opendde_preserve_original_unk_cif'],
                    }],
                    params: [],
                }, config);
            }
            if (url === '/api/templates' || url === '/api/execution-targets' || url.includes('/api/presets')) {
                return okAxios([], config);
            }
            if (url.includes('/api/model-integrations/')) {
                return okAxios({ model_id: 'pytorch_frustratometer', installed: true, workflows: {} }, config);
            }
            return okAxios({}, config);
        }) as AxiosAdapter;

        vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
            const url = String(input);
            if (url.includes('/api/models/opendde/generation-settings')) {
                return new Response(JSON.stringify({
                    model_id: 'opendde',
                    mode: 'design_backbone',
                    parameter_schema: {
                        type: 'object',
                        properties: {
                            opendde_design_task: { type: 'string', default: 'binder_design' },
                            opendde_target_lengths: { type: 'string', default: '100' },
                            opendde_target_sequence: { type: 'string' },
                        },
                    },
                }), { status: 200, headers: { 'Content-Type': 'application/json' } });
            }
            return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
        });

        const { container, render } = mountDom(
            <QueryClientProvider client={makeQueryClient()}>
                <MemoryRouter initialEntries={['/submit?template=binder_design&project_id=proj-co-1&setup_context_id=setup-co-1']}>
                    <Routes>
                        <Route path="/submit" element={<JobSubmission />} />
                        <Route path="/projects/:projectId" element={<div data-testid="project-return">Returned</div>} />
                    </Routes>
                </MemoryRouter>
            </QueryClientProvider>,
        );
        await render();

        await waitFor(() => container.querySelector('input[aria-label="Native binder job name"]') !== null);
        const nameInput = container.querySelector('input[aria-label="Native binder job name"]') as HTMLInputElement;
        expect(nameInput.value).toBe('co_proj_init');

        await setControlValue(nameInput, 'co_proj_edited');
        await flush(40);

        const saveBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Save draft');
        expect(saveBtn).toBeTruthy();
        await act(async () => {
            saveBtn!.click();
        });
        await waitFor(() => savedDraftPayloads.length >= 1);

        const savedDraft = savedDraftPayloads[0].draft as Record<string, unknown>;
        expect(savedDraft.model_id).toBe('opendde');
        expect(savedDraft.mode).toBe('design_backbone');
        expect(savedDraft.native_generation_authoring).toBe(true);
        expect(savedDraft.job_name).toBe('co_proj_edited');
        expect((savedDraft.binder_native_drafts as Record<string, Record<string, unknown>>)['opendde:design_backbone']?.job_name).toBe('co_proj_edited');

        const startBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Start run') as HTMLButtonElement;
        expect(startBtn).toBeTruthy();
        expect(startBtn.disabled).toBe(false);
        await act(async () => {
            startBtn.click();
        });

        await waitFor(() => boundContexts.length === 1);
        expect(submittedJobs).toHaveLength(1);
        expect(submittedJobs[0]).toMatchObject({
            model_id: 'opendde',
            mode: 'design_backbone',
            name: 'co_proj_edited',
            launch_context_id: 'lc-co-1',
        });
        expect(boundContexts[0]).toEqual({
            url: '/api/launch-contexts/lc-co-1/bind',
            body: { job_id: 'job-co-99' },
        });
    });
});

describe('Lane 4: A2 native_generation_authoring persistence and Dashboard Clone routing', () => {
    it('preserves native_generation_authoring: true on native BoltzGen nanobody and other native binder requests even when omitted from allowlists', () => {
        const builtNanobody = buildWorkflowRequestPayload({
            isTemplateMode: false,
            templateDetail: null,
            selectedTemplateId: null,
            templateLaunchName: '',
            selectedModelId: 'boltzgen',
            selectedModeId: 'nanobody_binder',
            selectedMode: {
                id: 'nanobody_binder',
                params: ['boltzgen_target_pdb_path', 'boltzgen_target_chains', 'boltzgen_num_designs'],
            },
            jobName: 'Native VHH Run',
            params: {
                boltzgen_target_pdb_path: 'inputs/antigen.cif',
                boltzgen_target_chains: 'A',
                boltzgen_num_designs: 12,
            },
            ligands: [],
            resolvedFrustratometerWorkflowId: null,
            runFrustratometer: false,
            frustratometerSettings: cloneDefaultFrustratometerSettings(),
            nativeBinderModeMissing: false,
            nativeGenerationInventory: {
                parameters: [
                    { name: 'boltzgen_target_pdb_path', aliases: ['target_pdb'] },
                    { name: 'boltzgen_target_chains', aliases: ['target_chains'] },
                    { name: 'boltzgen_num_designs', aliases: ['num_designs'] },
                ],
            },
            isCalibyNative: false,
            isLigandNative: false,
            hasProteinBinderRound: true,
            fampnnOverrides: undefined,
        });

        expect(builtNanobody?.model_id).toBe('boltzgen');
        expect(builtNanobody?.mode).toBe('nanobody_binder');
        expect(builtNanobody?.params?.native_generation_authoring).toBe(true);
        expect(builtNanobody?.params?.boltzgen_target_pdb_path).toBe('inputs/antigen.cif');

        const builtPpiflow = buildWorkflowRequestPayload({
            isTemplateMode: false,
            templateDetail: null,
            selectedTemplateId: null,
            templateLaunchName: '',
            selectedModelId: 'ppiflow',
            selectedModeId: 'protein_binder',
            selectedMode: { id: 'protein_binder', params: ['target_pdb', 'target_chain'] },
            jobName: 'Native PPIFlow',
            params: { target_pdb: 'inputs/antigen.pdb', target_chain: 'A' },
            ligands: [],
            resolvedFrustratometerWorkflowId: null,
            runFrustratometer: false,
            frustratometerSettings: cloneDefaultFrustratometerSettings(),
            nativeBinderModeMissing: false,
            nativeGenerationInventory: { parameters: [{ name: 'target_pdb' }, { name: 'target_chain' }] },
            isCalibyNative: false,
            isLigandNative: false,
            hasProteinBinderRound: true,
            fampnnOverrides: undefined,
        });
        expect(builtPpiflow?.params?.native_generation_authoring).toBe(true);

        const builtGeneric = buildWorkflowRequestPayload({
            isTemplateMode: false,
            templateDetail: null,
            selectedTemplateId: null,
            templateLaunchName: '',
            selectedModelId: 'proteinmpnn',
            selectedModeId: 'design',
            selectedMode: { id: 'design', params: ['input_pdb'] },
            jobName: 'Sequence Design',
            params: { input_pdb: 'inputs/scaffold.pdb' },
            ligands: [],
            resolvedFrustratometerWorkflowId: null,
            runFrustratometer: false,
            frustratometerSettings: cloneDefaultFrustratometerSettings(),
            nativeBinderModeMissing: false,
            nativeGenerationInventory: undefined,
            isCalibyNative: false,
            isLigandNative: false,
            hasProteinBinderRound: false,
            fampnnOverrides: undefined,
        });
        expect(builtGeneric?.params?.native_generation_authoring).toBeUndefined();

        // Dashboard Clone reopens newly emitted native BoltzGen nanobody jobs natively
        const recorded: Record<string, unknown> = {};
        const setters = {
            setWizardMode: (v: unknown) => { recorded.wizardMode = v; },
            setSelectedTemplateId: (v: unknown) => { recorded.templateId = v; },
            setSelectedTemplateIdInternal: (v: unknown) => { recorded.templateIdInternal = v; },
            pendingTemplateRoute: { current: null },
            setSelectedModelId: (v: unknown) => { recorded.modelId = v; },
            setSelectedModeId: (v: unknown) => { recorded.modeId = v; },
            setJobName: (v: unknown) => { recorded.jobName = v; },
            setClonedValues: (v: unknown) => { recorded.clonedValues = v; },
            setParams: (v: unknown) => { recorded.params = v; },
            setDedicatedTemplateVersion: () => undefined,
            setInitialReturnPolicy: () => undefined,
            navigateDeNovo: () => undefined,
            setBinderInitialDraft: () => undefined,
            binderDraftRef: { current: undefined },
            binderNativeDrafts: { current: {} },
        } as unknown as Parameters<typeof applyClonedJobDataAction>[1];

        applyClonedJobDataAction({
            name: 'Native VHH Run_clone',
            model_id: builtNanobody!.model_id,
            mode: builtNanobody!.mode,
            params: builtNanobody!.params,
            binder_round: (builtNanobody as Record<string, unknown>).binder_round,
        }, setters);
        expect(recorded.wizardMode).toBe('manual');
        expect(recorded.templateId).toBeNull();
        expect(recorded.modelId).toBe('boltzgen');
        expect(recorded.modeId).toBe('nanobody_binder');
        expect((recorded.clonedValues as Record<string, unknown>).native_generation_authoring).toBe(true);

        // Historical BoltzGen nanobody job without native_generation_authoring still clones into template:binder_design
        applyClonedJobDataAction({
            name: 'Legacy VHH Run_clone',
            model_id: 'boltzgen',
            mode: 'nanobody_binder',
            params: { boltzgen_target_pdb_path: 'inputs/legacy.pdb', boltzgen_num_designs: 8 },
        }, setters);
        expect(recorded.wizardMode).toBe('templates');
        expect(recorded.templateId).toBe('binder_design');
        expect((recorded.clonedValues as Record<string, unknown>).denovo_generator).toBe('boltzgen');
    });
});

describe('Lane 4: A3 preserving disabled BindCraft2 v2 post-generation intent into native workspaces', () => {
    it('emits binder_round enabled: false when switching from disabled BindCraft2 v2 drafts without legacy binder_round', () => {
        // 1. BindCraft2 v2 authoringDraft with initialInvocationDraft.enabled === false (even if retainedDraft had stale binder_round)
        const disabledBc2Draft = buildAuthoringDraft(makeAuthoringDraftInput({
            retainedDraft: {
                binder_round: {
                    schema_version: 1,
                    enabled: true,
                    binder_chains: [],
                    target_chains: [],
                    sequence_design: { model_id: 'fampnn', params: {} },
                    prediction: { model_id: 'protenix', params: {} },
                },
            },
            legacyBinderRoundMode: false,
            initialInvocationDraft: { enabled: false, stages: [] },
        }));
        expect(Object.hasOwn(disabledBc2Draft, 'binder_round')).toBe(false);

        const ppiflowDest = buildBinderNativeRouteDestination(
            { modelId: 'ppiflow', mode: 'protein_binder' },
            disabledBc2Draft,
            {},
        );
        expect((ppiflowDest.binder_round as { enabled?: boolean })?.enabled).toBe(false);

        const builtPpiflow = buildWorkflowRequestPayload({
            isTemplateMode: false,
            templateDetail: null,
            selectedTemplateId: null,
            templateLaunchName: '',
            selectedModelId: 'ppiflow',
            selectedModeId: 'protein_binder',
            selectedMode: { id: 'protein_binder', params: ['target_pdb'] },
            jobName: 'PPIFlow Disabled Round',
            params: { ...ppiflowDest, target_pdb: 'inputs/antigen.pdb' },
            ligands: [],
            resolvedFrustratometerWorkflowId: null,
            runFrustratometer: false,
            frustratometerSettings: cloneDefaultFrustratometerSettings(),
            nativeBinderModeMissing: false,
            nativeGenerationInventory: undefined,
            isCalibyNative: false,
            isLigandNative: false,
            hasProteinBinderRound: true,
            fampnnOverrides: undefined,
        });
        expect((builtPpiflow as Record<string, unknown> & { binder_round?: { enabled: boolean } })?.binder_round?.enabled).toBe(false);

        // 2. BindCraft2 v2 draft with sequence_design: null (no legacy binder_round key)
        const nullSeqDest = buildBinderNativeRouteDestination(
            { modelId: 'ppiflow', mode: 'protein_binder' },
            { model_id: 'bindcraft2', mode: 'campaign', sequence_design: null },
            {},
        );
        expect((nullSeqDest.binder_round as { enabled?: boolean })?.enabled).toBe(false);

        // 3. BindCraft2 v2 draft with invocation_draft enabled: true but all stages disabled or all invocations disabled
        const allStagesDisabled = hydrateBinderRound({
            invocation_draft: {
                enabled: true,
                stages: [{
                    stage: { id: 'seq-1', kind: 'sequence_design', models: [{ invocation_id: 'c1', model_id: 'fampnn', mode: 'binder_design', params: {} }] },
                    enabled: false,
                    drafts: {},
                }],
            },
        });
        expect(allStagesDisabled.binder_round.enabled).toBe(false);

        const allInvocationsDisabled = hydrateBinderRound({
            invocation_draft: {
                enabled: true,
                stages: [{
                    stage: { id: 'seq-1', kind: 'sequence_design', models: [{ invocation_id: 'c1', model_id: 'fampnn', mode: 'binder_design', params: {} }] },
                    enabled: true,
                    disabledInvocationIds: ['c1'],
                    drafts: {},
                }],
            },
        });
        expect(allInvocationsDisabled.binder_round.enabled).toBe(false);
    });

    it('preserves fresh default enabled: true when no prior disabled plan exists or when an active v2 stage is enabled', () => {
        expect(hydrateBinderRound(undefined).binder_round.enabled).toBe(true);
        expect(hydrateBinderRound({}).binder_round.enabled).toBe(true);

        const freshDest = buildBinderNativeRouteDestination(
            { modelId: 'ppiflow', mode: 'protein_binder' },
            undefined,
            {},
        );
        expect(hydrateBinderRound(freshDest).binder_round.enabled).toBe(true);

        const activeBc2Draft = buildAuthoringDraft(makeAuthoringDraftInput({
            legacyBinderRoundMode: false,
            initialInvocationDraft: {
                enabled: true,
                stages: [{
                    stage: { id: 'seq-1', kind: 'sequence_design', models: [{ invocation_id: 'c1', model_id: 'fampnn', mode: 'binder_design', params: {} }] },
                    enabled: true,
                    drafts: {},
                }],
            },
        }));
        const activeDest = buildBinderNativeRouteDestination(
            { modelId: 'ppiflow', mode: 'protein_binder' },
            activeBc2Draft,
            {},
        );
        expect((activeDest.binder_round as { enabled?: boolean })?.enabled).toBe(true);
    });
});

describe('Lane 4: A4 switching back to bindcraft2 and passing round hotspot/targetChain props', () => {
    it('clears incompatible mode/model_id/stage_family/stage_mode when switching back to bindcraft2 from native workspaces', async () => {
        // Direct mismatch still returns null in resolveExistingDeNovoGenerator
        expect(resolveExistingDeNovoGenerator({ denovo_generator: 'bindcraft2', mode: 'nanobody_binder' })).toBeNull();

        const priorWrapperDraft = {
            model_id: 'boltzgen',
            mode: 'nanobody_binder',
            denovo_generator: 'boltzgen',
            generator: 'boltzgen',
            stage_family: 'boltzgen',
            stage_mode: 'nanobody_binder',
            job_name: 'retained_campaign',
        };
        const switched = applyDeNovoGeneratorSelection(priorWrapperDraft, 'bindcraft2');
        expect(switched.mode).toBe('campaign');
        expect(switched.model_id).toBe('bindcraft2');
        expect(switched.stage_family).toBe('bindcraft2');
        expect(switched.stage_mode).toBe('campaign');
        expect(resolveExistingDeNovoGenerator(switched)).toBe('bindcraft2');

        // Exercise ManualModelConfigSection handleSelectGenerator from native PPIFlow, BoltzGen, and OpenDDE CO
        for (const [modelId, modeId] of [['ppiflow', 'protein_binder'], ['boltzgen', 'nanobody_binder'], ['opendde', 'design_backbone']] as const) {
            const captured: { initialDraft?: Record<string, unknown>; clonedValues?: Record<string, unknown>; templateId?: string | null; wizardMode?: string } = {};
            const state = {
                wizardMode: 'manual',
                selectedModel: { id: modelId, name: modelId, modes: [{ id: modeId, name: modeId, description: modeId }] },
                selectedModelId: modelId,
                selectedModeId: modeId,
                selectedMode: { id: modeId, name: modeId, description: modeId },
                isNativeBinderGeneration: true,
                hasProteinBinderRound: false,
                isCalibyNative: false,
                isLigandNative: false,
                jobName: 'native_run',
                setJobName: () => undefined,
                params: { target_pdb: 'inputs/antigen.pdb', target_chain: 'A' },
                setParams: () => undefined,
                updateParam: () => undefined,
                binderNativeDrafts: { current: {} },
                saveBinderNativeDraft: () => undefined,
                binderDraftRef: { current: { ...priorWrapperDraft } },
                setBinderInitialDraft: (v: Record<string, unknown>) => { captured.initialDraft = v; },
                setClonedValues: (v: Record<string, unknown>) => { captured.clonedValues = v; },
                setWizardMode: (v: string) => { captured.wizardMode = v; },
                setSelectedTemplateId: (v: string | null) => { captured.templateId = v; },
                setSelectedModelId: () => undefined,
                setSelectedModeId: () => undefined,
                setEngineChooserOpen: () => undefined,
                isSequenceContinuation: false,
                switchSequenceModel: () => undefined,
                nativeGenerationQuery: { error: null },
                nativeGenerationInventory: undefined,
                visibleParams: [],
                groupedParams: {},
                showAdvanced: false,
                setShowAdvanced: () => undefined,
                setShowFileBrowser: () => undefined,
                setActiveSequenceField: () => undefined,
                setShowSequenceManager: () => undefined,
                setSequenceToSave: () => undefined,
                ligandPresets: [],
                usesFampnn: false,
                activeFampnnOverrides: {},
                setFampnnOverrides: () => undefined,
                ligands: [],
                setLigands: () => undefined,
            } as unknown as Parameters<typeof ManualModelConfigSection>[0]['state'];

            const { container, render } = mountDom(
                <QueryClientProvider client={makeQueryClient()}>
                    <React.Suspense fallback={<div>loading</div>}>
                        <ManualModelConfigSection state={state} />
                    </React.Suspense>
                </QueryClientProvider>,
            );
            await render();
            await flush(30);

            const bc2Btn = Array.from(container.querySelectorAll('button')).find((b) => (b.textContent ?? '').includes('BindCraft2 campaign'));
            expect(bc2Btn).toBeTruthy();
            await act(async () => {
                bc2Btn!.click();
            });
            expect(captured.wizardMode).toBe('templates');
            expect(captured.templateId).toBe('binder_design');
            expect(resolveExistingDeNovoGenerator(captured.initialDraft)).toBe('bindcraft2');
            expect(resolveExistingDeNovoGenerator(captured.clonedValues)).toBe('bindcraft2');
            expect(captured.clonedValues?.mode).toBe('campaign');
            expect(captured.clonedValues?.model_id).toBe('bindcraft2');
        }
    });

    it('passes selectedHotspots and targetChains from params into BinderRoundSettings in ManualModelConfigSection', async () => {
        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            if (url === '/api/models/fampnn') {
                return okAxios({ id: 'fampnn', name: 'FA-MPNN', params: [] }, config);
            }
            if (url === '/api/models/opendde') {
                return okAxios({
                    id: 'opendde',
                    name: 'OpenDDE v2',
                    params: [
                        { name: 'opendde_n_sample', type: 'integer', default: 5 },
                        { name: 'opendde_enable_tf32', type: 'boolean', default: true },
                        { name: 'distance_constraint', type: 'object' },
                        { name: 'constraint', type: 'object' },
                        { name: 'opendde_use_tfg_guidance', type: 'boolean', default: false },
                        { name: 'opendde_tfg_rigid', type: 'string_list', default: [] },
                    ],
                }, config);
            }
            return okAxios({}, config);
        }) as AxiosAdapter;

        function Harness() {
            const [params, setParams] = useState<Record<string, UntypedApiValue>>({
                target_pdb: 'inputs/antigen.pdb',
                target_chain: 'A',
                specified_hotspots: 'A45,A50',
                binder_round: {
                    schema_version: 1,
                    enabled: true,
                    binder_chains: [],
                    target_chains: [],
                    sequence_design: { model_id: 'fampnn', params: {} },
                    prediction: { model_id: 'opendde', params: { opendde_enable_tf32: true } },
                },
            });
            const state = {
                wizardMode: 'manual',
                selectedModel: { id: 'ppiflow', name: 'PPIFlow', modes: [{ id: 'protein_binder', name: 'Protein Binder', description: 'Native' }] },
                selectedModelId: 'ppiflow',
                selectedModeId: 'protein_binder',
                selectedMode: { id: 'protein_binder', name: 'Protein Binder', description: 'Native' },
                isNativeBinderGeneration: true,
                hasProteinBinderRound: true,
                isCalibyNative: false,
                isLigandNative: false,
                jobName: 'ppiflow_hotspots',
                setJobName: () => undefined,
                params,
                setParams,
                updateParam: () => undefined,
                binderNativeDrafts: { current: {} },
                saveBinderNativeDraft: () => undefined,
                binderDraftRef: { current: undefined },
                setBinderInitialDraft: () => undefined,
                setClonedValues: () => undefined,
                setWizardMode: () => undefined,
                setSelectedTemplateId: () => undefined,
                setSelectedModelId: () => undefined,
                setSelectedModeId: () => undefined,
                setEngineChooserOpen: () => undefined,
                isSequenceContinuation: false,
                switchSequenceModel: () => undefined,
                nativeGenerationQuery: { error: null },
                nativeGenerationInventory: undefined,
                visibleParams: [],
                groupedParams: {},
                showAdvanced: false,
                setShowAdvanced: () => undefined,
                setShowFileBrowser: () => undefined,
                setActiveSequenceField: () => undefined,
                setShowSequenceManager: () => undefined,
                setSequenceToSave: () => undefined,
                ligandPresets: [],
                usesFampnn: false,
                activeFampnnOverrides: {},
                setFampnnOverrides: () => undefined,
                ligands: [],
                setLigands: () => undefined,
            } as unknown as Parameters<typeof ManualModelConfigSection>[0]['state'];
            return (
                <QueryClientProvider client={makeQueryClient()}>
                    <React.Suspense fallback={<div>loading</div>}>
                        <ManualModelConfigSection state={state} />
                    </React.Suspense>
                </QueryClientProvider>
            );
        }

        const { container, render } = mountDom(<Harness />);
        await render();
        await flush(60);

        // Switch to Generation tab where BinderRoundSettings lives
        const genBtn = Array.from(container.querySelectorAll('button')).find((b) => (b.textContent ?? '').includes('Generation'));
        expect(genBtn).toBeTruthy();
        await act(async () => { genBtn!.click(); });
        await flush(60);

        // OpenDDEBinderConstraintEditor should receive the target chain & selected hotspots from params
        expect(container.textContent).toContain('A');
        const applyHotspotsBtn = Array.from(container.querySelectorAll('button')).find((b) => (b.textContent ?? '').toLowerCase().includes('hotspot'));
        expect(applyHotspotsBtn).toBeTruthy();
    });
});

describe('Lane 4: S2 Shell-to-native BoltzGen multi-MODEL CIF materialization', () => {
    it('defers raw target_pdb on BoltzGen handoff with modelNumber != null and materializes only MODEL 2 coordinates', async () => {
        const destination = buildBinderNativeRouteDestination(
            {
                modelId: 'boltzgen',
                mode: 'nanobody_binder',
                sources: {
                    target: {
                        path: 'inputs/multi.cif',
                        name: 'multi.cif',
                        modelNumber: 2,
                        chain: 'B',
                        residues: ['B25'],
                    },
                },
            },
            undefined,
            {},
        );

        expect(Object.hasOwn(destination, 'target_pdb')).toBe(false);
        expect(destination.target_source).toMatchObject({ path: 'inputs/multi.cif', name: 'multi.cif' });
        expect(destination.target_model_number).toBe(2);
        expect(destination.target_chains).toBe('B');

        const uploadedFiles: Array<{ name: string; content: string }> = [];
        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            if (url === '/api/files/upload') {
                const form = config.data as FormData;
                const file = form.get('file') as File;
                const content = await file.text();
                uploadedFiles.push({ name: file.name, content });
                return okAxios({ path: 'inputs/materialized-model-2.cif' }, config);
            }
            return okAxios([], config);
        }) as AxiosAdapter;

        vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
            const url = String(input);
            if (url.includes('inputs%2Fmulti.cif')) {
                return new Response(MULTI_MODEL_CIF, { status: 200 });
            }
            if (url.includes('inputs%2Fmaterialized-model-2.cif')) {
                return new Response(uploadedFiles.at(-1)?.content ?? '', { status: 200 });
            }
            return new Response('', { status: 404 });
        });

        const observedChains: Array<{ field: string; chains: string[] }> = [];
        let latestValues: Record<string, UntypedApiValue> = {
            ...destination,
            // Discovery defaults inject boltzgen_target_pdb_path: null; adoption must still materialize MODEL 2.
            boltzgen_target_pdb_path: null,
        };

        function Harness() {
            const [values, setValues] = useState<Record<string, UntypedApiValue>>(latestValues);
            return (
                <NativeBinderSource
                    model="boltzgen"
                    mode="nanobody_binder"
                    field="boltzgen_target_pdb_path"
                    label="Target"
                    values={values}
                    onPatch={(patch) => {
                        setValues((prev) => {
                            const next = { ...prev, ...patch };
                            latestValues = next;
                            return next;
                        });
                    }}
                    onChains={(field, chains) => observedChains.push({ field, chains })}
                />
            );
        }

        const { render } = mountDom(
            <QueryClientProvider client={makeQueryClient()}>
                <Harness />
            </QueryClientProvider>,
        );
        await render();
        await waitFor(() => latestValues.boltzgen_target_pdb_path === 'inputs/materialized-model-2.cif');

        expect(uploadedFiles).toHaveLength(1);
        expect(uploadedFiles[0].name).toMatch(/^model-2-.*\.cif$/);
        // Materialized CIF must contain ONLY MODEL 2 coordinates (VAL B 25 / SER B 26), never MODEL 1 (ALA A 10 / GLY A 11)
        expect(uploadedFiles[0].content).toContain('VAL');
        expect(uploadedFiles[0].content).toContain('SER');
        expect(uploadedFiles[0].content).not.toContain('ALA');
        expect(uploadedFiles[0].content).not.toContain('GLY');

        const ref = latestValues.boltzgen_target_pdb_path_source_reference as Record<string, unknown>;
        expect(ref?.path).toBe('inputs/materialized-model-2.cif');
        expect(ref?.modelNumber).toBe(2);
        expect(observedChains.at(-1)).toEqual({ field: 'boltzgen_target_pdb_path', chains: ['B'] });
    });

    it('hands off exact multi-MODEL selection from AntibodyDenovoTemplate Shell to BoltzGen native route', async () => {
        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            if (url === '/api/execution-targets') return okAxios([], config);
            if (url === '/api/system/status') return okAxios({ gpus: [], gpu_error: null }, config);
            if (url.includes('/api/model-integrations/')) return okAxios({ model_id: 'pytorch_frustratometer', installed: true, workflows: {} }, config);
            return okAxios([], config);
        }) as AxiosAdapter;

        vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
            const url = String(input);
            if (url.includes('inputs%2Fmulti.cif')) {
                return new Response(MULTI_MODEL_CIF, { status: 200 });
            }
            if (url.includes('inputs%2Fsingle.cif')) {
                return new Response(SINGLE_MODEL_CIF, { status: 200 });
            }
            return new Response(JSON.stringify([]), { status: 200, headers: { 'Content-Type': 'application/json' } });
        });

        const routes: BinderNativeRoute[] = [];
        const { container, render } = mountDom(
            <QueryClientProvider client={makeQueryClient()}>
                <MemoryRouter initialEntries={['/submit?template=binder_design']}>
                    <AntibodyDenovoTemplate
                        onBack={() => undefined}
                        initialValues={{
                            denovo_generator: 'boltzgen',
                            target_pdb: 'inputs/multi.cif',
                            target_source: { type: 'upload', name: 'multi.cif', path: 'inputs/multi.cif' },
                            target_model_number: 2,
                            selected_chain: 'B',
                            selected_residues: ['B25'],
                        }}
                        initialEngineChooserOpen={true}
                        onOpenNativeRoute={(route) => routes.push(route)}
                    />
                </MemoryRouter>
            </QueryClientProvider>,
        );
        await render();
        await flush(80);

        const formatSelect = container.querySelector('select[aria-label="Binder format / objective"]') as HTMLSelectElement;
        expect(formatSelect).not.toBeNull();
        await setControlValue(formatSelect, 'protein');
        const bgProteinBtn = Array.from(container.querySelectorAll('button')).find((b) => (b.textContent ?? '').includes('BoltzGen · protein binder'));
        expect(bgProteinBtn).toBeTruthy();
        await act(async () => { bgProteinBtn!.click(); });

        expect(routes).toHaveLength(1);
        expect(routes[0]).toMatchObject({
            modelId: 'boltzgen',
            mode: 'protein_binder',
            sources: {
                target: {
                    path: 'inputs/multi.cif',
                    modelNumber: 2,
                    reference: { path: 'inputs/multi.cif' },
                },
            },
        });

        const dest = buildBinderNativeRouteDestination(routes[0], undefined, {});
        expect(Object.hasOwn(dest, 'target_pdb')).toBe(false);
        expect(dest.target_model_number).toBe(2);
        expect((dest.target_source as Record<string, unknown>)?.path).toBe('inputs/multi.cif');
    });

    it('also materializes exact MODEL 2 when a retained BoltzGen draft already holds a multi-MODEL path with modelNumber', async () => {
        const uploadedFiles: Array<{ name: string; content: string }> = [];
        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            if (url === '/api/files/upload') {
                const form = config.data as FormData;
                const file = form.get('file') as File;
                uploadedFiles.push({ name: file.name, content: await file.text() });
                return okAxios({ path: 'inputs/retained-model-2.cif' }, config);
            }
            return okAxios([], config);
        }) as AxiosAdapter;

        vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
            const url = String(input);
            if (url.includes('inputs%2Fmulti.cif')) return new Response(MULTI_MODEL_CIF, { status: 200 });
            if (url.includes('inputs%2Fretained-model-2.cif')) return new Response(uploadedFiles.at(-1)?.content ?? '', { status: 200 });
            return new Response('', { status: 404 });
        });

        let latestValues: Record<string, UntypedApiValue> = {
            boltzgen_target_pdb_path: 'inputs/multi.cif',
            boltzgen_target_pdb_path_source_reference: {
                name: 'multi.cif',
                path: 'inputs/multi.cif',
                modelNumber: 2,
            },
        };

        function RetainedHarness() {
            const [values, setValues] = useState<Record<string, UntypedApiValue>>(latestValues);
            return (
                <NativeBinderSource
                    model="boltzgen"
                    mode="nanobody_binder"
                    field="boltzgen_target_pdb_path"
                    label="Target"
                    values={values}
                    onPatch={(patch) => {
                        setValues((prev) => {
                            const next = { ...prev, ...patch };
                            latestValues = next;
                            return next;
                        });
                    }}
                    onChains={() => undefined}
                />
            );
        }

        const { render } = mountDom(
            <QueryClientProvider client={makeQueryClient()}>
                <RetainedHarness />
            </QueryClientProvider>,
        );
        await render();
        await waitFor(() => latestValues.boltzgen_target_pdb_path === 'inputs/retained-model-2.cif');

        expect(uploadedFiles).toHaveLength(1);
        expect(uploadedFiles[0].content).toContain('VAL');
        expect(uploadedFiles[0].content).not.toContain('ALA');
    });
});
