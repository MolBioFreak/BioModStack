import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { AxiosAdapter, InternalAxiosRequestConfig } from 'axios';
import { AxiosError } from 'axios';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import '../../src/components/StructurePredictionTemplate';
import '../../src/components/MolecularDynamicsTemplate';
import '../../src/components/conformationalMapping/ConformationalMappingLauncher';
import { JobSubmission } from '../../src/features/jobSubmission/JobSubmissionView';
import {
    buildCardSaveRequest,
    extractCardHydrationDraft,
    resolveCardLauncherRoute,
} from '../../src/features/jobSubmission/useProjectJobCard';
import {
    api,
    EXECUTION_TARGET_STORAGE_KEY,
    type ProjectJobCard,
} from '../../src/lib/api';
import { setDraftExecutionPolicy, submissionExecutionPolicy } from '../../src/lib/executionPolicy';

vi.mock('../../src/components/MolstarViewer', () => ({ default: () => <div data-testid="mock-molstar" /> }));
vi.mock('../../src/components/CanonicalMeshPreview', () => ({ default: () => <div /> }));
vi.mock('../../src/components/EpitopeMolstarViewer', () => ({ default: () => <div /> }));
vi.mock('../../src/structureViewer/StructureWorkbench', () => ({
    StructureWorkbench: () => <div data-testid="mock-structure-workbench" />,
}));
vi.mock('../../src/components/dashboard/IndependentProvisionPanel', () => ({
    WorkflowProvisionPanel: () => null,
}));
vi.mock('../../src/components/ModelIntegrationControl', () => ({
    ModelIntegrationControl: () => null,
    useModelIntegrationConfig: () => ({
        data: { workflows: { structure_prediction: { default_enabled: false }, conformational_mapping: { default_enabled: false } } },
        isPending: false,
        isFetching: false,
        isError: false,
    }),
}));
vi.mock('../../src/lib/useSystemStatus', () => ({
    useSystemStatus: () => ({
        data: { data: { gpus: [{ index: 0, name: 'RTX 5090', memory_total_mb: 32768 }] } },
        dataUpdatedAt: Date.now(),
        isError: false,
        isLoading: false,
    }),
}));

function okAxios(data: unknown, config: InternalAxiosRequestConfig, status = 200) {
    return { data, status, statusText: 'OK', headers: {}, config };
}

function makeCard(overrides: Partial<ProjectJobCard> = {}): ProjectJobCard {
    return {
        id: 'card-1',
        project_id: 'proj-1',
        experiment_id: null,
        name: 'Test Card',
        description: null,
        card_state: 'draft',
        effective_state: 'draft',
        last_run_status: null,
        can_unqueue: false,
        is_ready: true,
        payload_kind: 'core_job',
        model_id: 'protenix',
        mode: 'complex',
        native_route: '/submit?template=structure_prediction&pred_method=protenix',
        editor_state: {},
        submission_payload: {},
        settings_summary: [],
        execution_target_id: null,
        execution_policy: { remote_result_policy: 'manual' },
        pinned_gpu: null,
        queue_position: null,
        source_template_id: null,
        source_job_id: null,
        source_setup_context_id: null,
        active_job_id: null,
        active_job: null,
        run_history_job_ids: [],
        created_at: '2026-12-04T00:00:00Z',
        updated_at: '2026-12-04T00:00:00Z',
        ...overrides,
    };
}

function makeQueryClient() {
    return new QueryClient({
        defaultOptions: {
            queries: { retry: false, gcTime: 0 },
            mutations: { retry: false },
        },
    });
}

async function flush(ms = 20) {
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, ms));
    });
}

async function waitFor(predicate: () => boolean, timeoutMs = 4000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
        if (predicate()) return;
        await flush(25);
    }
    throw new Error('Timed out waiting for condition in projectJobCardLauncher.test.tsx');
}

async function setControlValue(element: HTMLInputElement | HTMLSelectElement, value: string) {
    const proto = element instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
    await act(async () => {
        setter?.call(element, value);
        element.dispatchEvent(new Event('input', { bubbles: true }));
        element.dispatchEvent(new Event('change', { bubbles: true }));
    });
}

function LocationProbe({ onChange }: { onChange: (search: string) => void }) {
    const location = useLocation();
    onChange(location.search);
    return null;
}

const originalAdapter = api.defaults.adapter;
const mountedRoots: Array<{ root: Root; container: HTMLDivElement }> = [];

function mountDom(element: React.ReactElement) {
    const container = document.createElement('div');
    document.body.appendChild(container);
    const root = createRoot(container);
    mountedRoots.push({ root, container });
    return {
        container,
        render: async () => {
            await act(async () => {
                root.render(element);
            });
            await flush(30);
        },
    };
}

beforeEach(() => {
    sessionStorage.clear();
    setDraftExecutionPolicy(undefined);
});

afterEach(async () => {
    while (mountedRoots.length > 0) {
        const entry = mountedRoots.pop()!;
        await act(async () => {
            entry.root.unmount();
        });
        entry.container.remove();
    }
    api.defaults.adapter = originalAdapter;
    vi.restoreAllMocks();
    sessionStorage.clear();
    setDraftExecutionPolicy(undefined);
});

describe('extractCardHydrationDraft & resolveCardLauncherRoute', () => {
    it('hydrates sparse Zebrafish Myo5 Protenix setup from submission_payload.params while retaining editor_state fields', () => {
        const card = makeCard({
            name: 'Myo5 Ba WT',
            model_id: 'protenix',
            mode: 'complex',
            native_route: '/submit?template=structure_prediction&pred_method=protenix',
            execution_target_id: 'vast:zfish-1',
            execution_policy: { remote_result_policy: 'automatic' },
            editor_state: { arm: 'Ba', system_name: 'Myo5_Ba_WT', protenix_use_msa: false },
            submission_payload: {
                name: 'Myo5 Ba WT',
                model_id: 'protenix',
                mode: 'complex',
                params: {
                    sequence: 'MAAAEEEKKK',
                    complex_components: [
                        { type: 'protein', id: 'A', sequence: 'MAAAEEEKKK' },
                        { type: 'protein', id: 'B', sequence: 'MGGGTTTVVV' },
                    ],
                    protenix_seeds: '42,43,44',
                    protenix_n_sample: 5,
                    protenix_n_cycle: 10,
                    protenix_n_step: 200,
                    protenix_use_msa: true,
                    msa_provider: 'colabfold_api',
                    pred_method: 'protenix',
                },
            },
        });

        const draft = extractCardHydrationDraft(card);
        expect(draft.arm).toBe('Ba');
        expect(draft.system_name).toBe('Myo5_Ba_WT');
        expect(draft.sequence).toBe('MAAAEEEKKK');
        expect(draft.complex_components).toHaveLength(2);
        expect(draft.protenix_seeds).toBe('42,43,44');
        expect(draft.protenix_n_sample).toBe(5);
        expect(draft.protenix_n_cycle).toBe(10);
        expect(draft.protenix_n_step).toBe(200);
        expect(draft.msa_provider).toBe('colabfold_api');
        expect(draft.pred_method).toBe('protenix');
        // Explicit false in editor_state wins over submission_payload fallback
        expect(draft.protenix_use_msa).toBe(false);
        expect(draft.execution_target_id).toBe('vast:zfish-1');
        expect(draft.execution_policy).toEqual({ remote_result_policy: 'automatic' });
        expect(resolveCardLauncherRoute(card, draft)).toEqual({ kind: 'template', templateId: 'structure_prediction' });
    });

    it('hydrates MD intent with sparse editor_state into MolecularDynamicsTemplate initialValues', () => {
        const card = makeCard({
            name: 'Crambin MD 5ns',
            payload_kind: 'md_intent',
            model_id: 'molecular_dynamics',
            mode: 'simulate',
            native_route: '/submit?template=molecular_dynamics',
            execution_target_id: 'vast:md-2',
            execution_policy: { remote_result_policy: 'manual' },
            editor_state: {},
            submission_payload: {
                schema_version: 'bms.md.launch-intent.v1',
                name: 'Old MD Name',
                source_ref: { kind: 'rcsb', id: '1CRN' },
                chemistry_profile_id: 'amber14sb_tip3p',
                chemistry_profile_sha256: 'deadbeef',
                requested_settings: { replicas: 3, production_ns: 5, temperature_k: 310 },
            },
        });

        const draft = extractCardHydrationDraft(card);
        expect(draft.name).toBe('Crambin MD 5ns');
        expect(draft.md_source_mode).toBe('rcsb');
        expect(draft.md_rcsb_id).toBe('1CRN');
        expect(draft.md_selected_profile_id).toBe('amber14sb_tip3p');
        expect(draft.md_selected_profile_digest).toBe('deadbeef');
        expect(draft.intent).toMatchObject({
            schema_version: 'bms.md.launch-intent.v1',
            name: 'Crambin MD 5ns',
            execution_target_id: 'vast:md-2',
            requested_settings: { replicas: 3, production_ns: 5, temperature_k: 310 },
        });
        expect(resolveCardLauncherRoute(card, draft)).toEqual({ kind: 'template', templateId: 'molecular_dynamics' });
    });

    it('hydrates CM request with sparse editor_state into authoritative ConformationalMapping initialValues', () => {
        const card = makeCard({
            name: 'BioEmu2 Ensemble Card',
            payload_kind: 'cm_request',
            model_id: 'conformational_mapping',
            mode: 'bioemu2_ensemble',
            native_route: '/submit?template=conformational_mapping',
            execution_target_id: 'vast:cm-1',
            execution_policy: { remote_result_policy: 'automatic' },
            editor_state: {},
            submission_payload: {
                backend: 'bioemu2_ensemble',
                request: {
                    backend: 'bioemu2_ensemble',
                    registered_snapshot_id: 'snap-42',
                    ordered_seeds: [42, 43],
                    samples_per_seed: 16,
                },
            },
        });

        const draft = extractCardHydrationDraft(card);
        expect(draft.backend).toBe('bioemu2_ensemble');
        expect(draft._cmAuthoritative).toBe(true);
        expect(draft.registered_snapshot_id).toBe('snap-42');
        expect(draft.request).toMatchObject({
            backend: 'bioemu2_ensemble',
            name: 'BioEmu2 Ensemble Card',
            registered_snapshot_id: 'snap-42',
            execution_target_id: 'vast:cm-1',
            execution_policy: { remote_result_policy: 'automatic' },
        });
        expect(resolveCardLauncherRoute(card, draft)).toEqual({ kind: 'conformational_mapping' });
    });

    it('hydrates Binder/BC2, Fold-CP, De Novo, and manual model cards cleanly', () => {
        const bc2Card = makeCard({
            name: 'KRAS BC2 Campaign',
            model_id: 'bindcraft2',
            mode: 'campaign',
            native_route: '/submit?template=binder_design',
            editor_state: {},
            submission_payload: {
                name: 'KRAS BC2 Campaign',
                model_id: 'bindcraft2',
                mode: 'campaign',
                params: { bindcraft2_settings: { target_pdb: '/data/kras.pdb', num_designs: 50 } },
                sequence_design: { mode: 'proteinmpnn' },
            },
        });
        const bc2Draft = extractCardHydrationDraft(bc2Card);
        expect(bc2Draft.denovo_generator).toBe('bindcraft2');
        expect(bc2Draft.bindcraft2_settings).toEqual({ target_pdb: '/data/kras.pdb', num_designs: 50 });
        expect(bc2Draft.sequence_design).toEqual({ mode: 'proteinmpnn' });
        expect(resolveCardLauncherRoute(bc2Card, bc2Draft)).toEqual({ kind: 'template', templateId: 'binder_design' });

        const foldCpCard = makeCard({
            name: 'Fold-CP 1D',
            model_id: 'boltz_cp_experimental',
            mode: 'design',
            native_route: '/submit?template=structure_prediction&pred_method=fold_cp',
            editor_state: {},
            submission_payload: {
                model_id: 'boltz_cp_experimental',
                mode: 'design',
                params: { sequence: 'MKTIIAL', size_cp: 4, cp_topology: '1d', seed: 7, write_full_pae: true },
            },
        });
        const foldCpDraft = extractCardHydrationDraft(foldCpCard);
        expect(foldCpDraft.pred_method).toBe('fold_cp');
        expect(foldCpDraft.structure_launch_variant).toBe('boltz_cp_experimental');
        expect(foldCpDraft.cp_topology).toBe('1d');
        expect(foldCpDraft.size_cp).toBe(4);
        expect(resolveCardLauncherRoute(foldCpCard, foldCpDraft)).toEqual({ kind: 'template', templateId: 'structure_prediction' });

        const deNovoCard = makeCard({
            name: 'RFD4 De Novo',
            model_id: 'rfd4_proteina',
            mode: 'generate',
            native_route: '/submit?template=protein_modification_experimental',
            editor_state: {},
            submission_payload: { model_id: 'rfd4_proteina', mode: 'generate', params: { num_designs: 12 } },
        });
        const deNovoDraft = extractCardHydrationDraft(deNovoCard);
        expect(deNovoDraft.generator).toBe('rfd4_proteina');
        expect(deNovoDraft.native_mode).toBe('generate');
        expect(resolveCardLauncherRoute(deNovoCard, deNovoDraft)).toEqual({ kind: 'de_novo' });

        const manualCard = makeCard({
            name: 'MPNN Design',
            model_id: 'proteinmpnn',
            mode: 'design',
            native_route: '/submit?model=proteinmpnn&mode=design',
            pinned_gpu: 1,
            editor_state: {},
            submission_payload: {
                model_id: 'proteinmpnn',
                mode: 'design',
                params: { input_pdb: '/tmp/target.pdb', num_seq_per_target: 8 },
            },
        });
        const manualDraft = extractCardHydrationDraft(manualCard);
        expect(manualDraft.input_pdb).toBe('/tmp/target.pdb');
        expect(manualDraft.num_seq_per_target).toBe(8);
        expect(manualDraft.pinned_gpu).toBe(1);
        expect(manualDraft.pinned_gpus).toEqual([1]);
        expect(resolveCardLauncherRoute(manualCard, manualDraft)).toEqual({ kind: 'manual', modelId: 'proteinmpnn', mode: 'design' });
    });
});

describe('buildCardSaveRequest across all 3 payload_kinds', () => {
    it('normalizes core_job for Structure Prediction (Protenix & Fold-CP) reading session execution target', () => {
        sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, 'vast:gpu-9');
        const req = buildCardSaveRequest({
            cardName: 'Myo5 Protenix',
            experimentId: 'exp-ba',
            cardState: 'staged',
            draft: {
                editor_state: {
                    pred_method: 'protenix',
                    sequence: 'MAAAEEE',
                    complex_components: [
                        { type: 'protein', id: 'A', sequence: 'MAAAEEE' },
                        { type: 'protein', id: 'B', sequence: 'MGGGKKK' },
                    ],
                    protenix_seeds: '42,43',
                    pinned_gpus: [2],
                },
                native_job_request: {
                    name: 'Myo5 Protenix',
                    model_id: 'protenix',
                    mode: 'complex',
                    params: { sequence: 'MAAAEEE', protenix_seeds: '42,43' },
                    pinned_gpu: 2,
                },
            },
            wizardMode: 'templates',
            selectedTemplateId: 'structure_prediction',
            selectedModelId: null,
            selectedModeId: null,
            jobName: 'Myo5 Protenix',
            params: {},
            executionPolicy: { remote_result_policy: 'automatic' },
        });
        expect(req.payload_kind).toBe('core_job');
        expect(req.model_id).toBe('protenix');
        expect(req.mode).toBe('complex');
        expect(req.native_route).toBe('/submit?template=structure_prediction&pred_method=protenix');
        expect(req.execution_target_id).toBe('vast:gpu-9');
        expect(req.execution_policy).toEqual({ remote_result_policy: 'automatic' });
        expect(req.pinned_gpu).toBe(2);
        expect(req.experiment_id).toBe('exp-ba');
        expect(req.is_ready).toBe(true);
        expect(req.submission_payload).toMatchObject({
            name: 'Myo5 Protenix',
            model_id: 'protenix',
            mode: 'complex',
            execution_target_id: 'vast:gpu-9',
            execution_policy: { remote_result_policy: 'automatic' },
            pinned_gpu: 2,
        });
    });

    it('normalizes md_intent for Molecular Dynamics (ready & incomplete draft)', () => {
        const readyReq = buildCardSaveRequest({
            cardName: 'MD Production',
            cardState: 'staged',
            draft: {
                editor_state: {
                    name: 'MD Production',
                    md_selected_profile_id: 'amber14sb_tip3p',
                    intent: {
                        schema_version: 'bms.md.launch-intent.v1',
                        name: 'MD Production',
                        source_ref: { kind: 'rcsb', id: '1CRN' },
                        chemistry_profile_id: 'amber14sb_tip3p',
                        requested_settings: { replicas: 2, production_ns: 10 },
                    },
                },
            },
            wizardMode: 'templates',
            selectedTemplateId: 'molecular_dynamics',
            selectedModelId: null,
            selectedModeId: null,
            jobName: 'MD Production',
            params: {},
            executionTargetId: null,
            executionPolicy: { remote_result_policy: 'manual' },
        });
        expect(readyReq.payload_kind).toBe('md_intent');
        expect(readyReq.model_id).toBe('molecular_dynamics');
        expect(readyReq.mode).toBe('simulate');
        expect(readyReq.native_route).toBe('/submit?template=molecular_dynamics');
        expect(readyReq.is_ready).toBe(true);
        expect(readyReq.submission_payload).toMatchObject({
            schema_version: 'bms.md.launch-intent.v1',
            name: 'MD Production',
            execution_target_id: null,
        });

        const incompleteReq = buildCardSaveRequest({
            cardName: 'MD Draft',
            cardState: 'draft',
            draft: { editor_state: { md_form: { jobName: 'MD Draft', replicas: 2, productionNs: 1 } } },
            wizardMode: 'templates',
            selectedTemplateId: 'molecular_dynamics',
            selectedModelId: null,
            selectedModeId: null,
            jobName: 'MD Draft',
            params: {},
        });
        expect(incompleteReq.payload_kind).toBe('md_intent');
        expect(incompleteReq.is_ready).toBe(false);
        expect((incompleteReq.submission_payload as Record<string, unknown>).requested_settings).toMatchObject({
            replicas: 2,
            production_ns: 1,
        });
    });

    it('normalizes cm_request for Conformational Mapping', () => {
        const cmReq = buildCardSaveRequest({
            cardName: 'BioEmu2 Mapping',
            cardState: 'staged',
            draft: {
                backend: 'bioemu2_ensemble',
                request: {
                    backend: 'bioemu2_ensemble',
                    registered_snapshot_id: 'snap-77',
                    ordered_seeds: [42],
                },
            },
            wizardMode: 'templates',
            selectedTemplateId: 'conformational_mapping',
            selectedModelId: null,
            selectedModeId: null,
            jobName: 'BioEmu2 Mapping',
            params: {},
            executionTargetId: 'vast:cm-3',
            executionPolicy: { remote_result_policy: 'automatic' },
        });
        expect(cmReq.payload_kind).toBe('cm_request');
        expect(cmReq.model_id).toBe('conformational_mapping');
        expect(cmReq.mode).toBe('bioemu2_ensemble');
        expect(cmReq.native_route).toBe('/submit?template=conformational_mapping');
        expect(cmReq.is_ready).toBe(true);
        expect(cmReq.submission_payload).toEqual({
            backend: 'bioemu2_ensemble',
            request: {
                backend: 'bioemu2_ensemble',
                name: 'BioEmu2 Mapping',
                registered_snapshot_id: 'snap-77',
                ordered_seeds: [42],
                execution_target_id: 'vast:cm-3',
                execution_policy: { remote_result_policy: 'automatic' },
            },
        });
    });

    it('normalizes core_job for BindCraft2, De Novo, and manual models', () => {
        const bc2Req = buildCardSaveRequest({
            cardName: 'KRAS Campaign',
            cardState: 'draft',
            draft: {
                model_id: 'bindcraft2',
                mode: 'campaign',
                denovo_generator: 'bindcraft2',
                bindcraft2_settings: { target_pdb: '/data/kras.pdb' },
                target_pdb: '/data/kras.pdb',
            },
            wizardMode: 'templates',
            selectedTemplateId: 'binder_design',
            selectedModelId: null,
            selectedModeId: null,
            jobName: 'KRAS Campaign',
            params: {},
        });
        expect(bc2Req.payload_kind).toBe('core_job');
        expect(bc2Req.model_id).toBe('bindcraft2');
        expect(bc2Req.mode).toBe('campaign');
        expect(bc2Req.native_route).toBe('/submit?template=binder_design');
        expect(bc2Req.is_ready).toBe(true);

        const manualReq = buildCardSaveRequest({
            cardName: 'MPNN Run',
            cardState: 'staged',
            draft: { input_pdb: '/data/in.pdb', num_seq_per_target: 4 },
            wizardMode: 'manual',
            selectedTemplateId: null,
            selectedModelId: 'proteinmpnn',
            selectedModeId: 'design',
            jobName: 'MPNN Run',
            params: { input_pdb: '/data/in.pdb', num_seq_per_target: 4 },
            workflowRequest: {
                name: 'MPNN Run',
                model_id: 'proteinmpnn',
                mode: 'design',
                params: { input_pdb: '/data/in.pdb', num_seq_per_target: 4 },
            },
        });
        expect(manualReq.payload_kind).toBe('core_job');
        expect(manualReq.model_id).toBe('proteinmpnn');
        expect(manualReq.mode).toBe('design');
        expect(manualReq.native_route).toBe('/submit?model=proteinmpnn&mode=design');
        expect(manualReq.is_ready).toBe(true);

        const bc2LifecycleCard = makeCard({
            name: 'BC2 Resume',
            model_id: 'bindcraft2',
            mode: 'resume',
            native_route: '/submit?template=binder_design',
            editor_state: {},
            submission_payload: {
                model_id: 'bindcraft2',
                mode: 'resume',
                params: { bc2_source_job_id: 'job-bc2-7', bc2_action_options: { extra_designs: 12 } },
            },
        });
        const bc2LifecycleDraft = extractCardHydrationDraft(bc2LifecycleCard);
        expect(bc2LifecycleDraft.bc2_source_job_id).toBe('job-bc2-7');
        expect(bc2LifecycleDraft.bc2_action_options).toEqual({ extra_designs: 12 });
        const bc2LifecycleReq = buildCardSaveRequest({
            cardName: 'BC2 Resume',
            cardState: 'staged',
            draft: bc2LifecycleDraft,
            wizardMode: 'templates',
            selectedTemplateId: 'binder_design',
            selectedModelId: null,
            selectedModeId: null,
            jobName: 'BC2 Resume',
            params: {},
        });
        expect(bc2LifecycleReq.payload_kind).toBe('core_job');
        expect(bc2LifecycleReq.model_id).toBe('bindcraft2');
        expect(bc2LifecycleReq.mode).toBe('resume');
        expect(bc2LifecycleReq.is_ready).toBe(true);

        const deNovoReq = buildCardSaveRequest({
            cardName: 'RFD4 Generate',
            cardState: 'staged',
            draft: {
                editor_state: { modification_mode: 'de_novo_design', generator: 'rfd4_proteina', native_mode: 'generate' },
                native_job_request: { name: 'RFD4 Generate', model_id: 'rfd4_proteina', mode: 'generate', params: { num_designs: 16 } },
            },
            wizardMode: 'templates',
            selectedTemplateId: 'protein_modification_experimental',
            selectedModelId: null,
            selectedModeId: null,
            jobName: 'RFD4 Generate',
            params: {},
        });
        expect(deNovoReq.payload_kind).toBe('core_job');
        expect(deNovoReq.model_id).toBe('rfd4_proteina');
        expect(deNovoReq.mode).toBe('generate');
        expect(deNovoReq.native_route).toBe('/submit?template=protein_modification_experimental');
        expect(deNovoReq.is_ready).toBe(true);
    });
});

describe('Mounted JobSubmissionView + ProjectJobCardBar round-trip', () => {
    it('hydrates sparse Zebrafish Protenix card, syncs target/policy, and supports Save Draft, Save & Stage, and Save as Template without overwriting staged card', async () => {
        let currentCard = makeCard({
            id: 'card-myo5-1',
            project_id: 'proj-zfish',
            experiment_id: null,
            name: 'Myo5 Ba WT',
            card_state: 'draft',
            effective_state: 'draft',
            model_id: 'protenix',
            mode: 'complex',
            native_route: '/submit?template=structure_prediction&pred_method=protenix',
            execution_target_id: 'vast:w1',
            execution_policy: { remote_result_policy: 'automatic' },
            editor_state: { arm: 'Ba', system_name: 'Myo5_Ba_WT' },
            submission_payload: {
                name: 'Myo5 Ba WT',
                model_id: 'protenix',
                mode: 'complex',
                params: {
                    sequence: 'MAAAEEEKKK',
                    complex_components: [
                        { type: 'protein', id: 'A', sequence: 'MAAAEEEKKK' },
                        { type: 'protein', id: 'B', sequence: 'MGGGTTTVVV' },
                    ],
                    protenix_seeds: '42,43',
                    protenix_n_sample: 5,
                    protenix_n_cycle: 10,
                    protenix_n_step: 200,
                    msa_provider: 'colabfold_api',
                    pred_method: 'protenix',
                },
            },
        });

        const patchCalls: Array<Record<string, unknown>> = [];
        const postCalls: Array<Record<string, unknown>> = [];

        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            const method = String(config.method ?? 'get').toLowerCase();
            const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data;

            if (url === '/api/projects/proj-zfish/job-cards/card-myo5-1' && method === 'get') {
                return okAxios(currentCard, config);
            }
            if (url === '/api/projects/proj-zfish/job-cards/card-myo5-1' && method === 'patch') {
                patchCalls.push(body);
                currentCard = {
                    ...currentCard,
                    ...body,
                    effective_state: body.card_state ?? currentCard.effective_state,
                };
                return okAxios(currentCard, config);
            }
            if (url === '/api/projects/proj-zfish/job-cards' && method === 'post') {
                postCalls.push(body);
                const created = makeCard({
                    ...body,
                    id: 'card-template-new',
                    project_id: 'proj-zfish',
                    card_state: body.card_state ?? 'template',
                    effective_state: body.card_state ?? 'template',
                });
                return okAxios(created, config, 201);
            }
            if (url === '/api/projects/proj-zfish/hub' && method === 'get') {
                return okAxios({
                    capabilities: { has_in_silico: true, has_molbio: true, has_ngs_ont: false, has_stats: false },
                    project: {
                        id: 'proj-zfish',
                        name: 'Zebrafish myosin V',
                        description: '',
                        lifecycle_state: 'active',
                        project_scope: 'global',
                        created_at: null,
                        updated_at: null,
                        experiments: [
                            { id: 'exp-ba', name: 'Arm Ba', status: 'active', item_count: 14 },
                            { id: 'exp-bb', name: 'Arm Bb', status: 'active', item_count: 14 },
                        ],
                        linked_local_projects: [],
                    },
                    counts: { in_silico: 0, molecular_sequences: 0, molecular_operations: 0, ngs_ont: 0, alignments: 0 },
                    sections: { in_silico: [], molecular_sequences: [], molecular_operations: [], ngs_ont_and_alignments: [] },
                }, config);
            }
            if (url === '/api/execution-targets') {
                return okAxios([{ id: 'vast:w1', name: 'Vast W1', active: true, state: 'ready', capabilities: { gpu_count: 1, gpu_name: 'RTX 5090' } }], config);
            }
            if (url === '/api/execution-targets/active/telemetry') {
                return okAxios({
                    source: 'active_remote',
                    available: true,
                    observed_at: new Date().toISOString(),
                    gpus: [{ id: 'vast:w1:gpu:0', execution_target_id: 'vast:w1', index: 0, uuid: 'GPU-0', name: 'RTX 5090', utilization: 0, memory_used_mb: 0, memory_total_mb: 32768 }],
                }, config);
            }
            if (url === '/api/models/boltz2') {
                return okAxios({ id: 'boltz2', name: 'Boltz-2', modes: [{ id: 'predict', name: 'Predict', params: [] }], params: [] }, config);
            }
            if (url === '/api/models' || url === '/api/templates' || url.includes('/api/presets')) {
                return okAxios([], config);
            }
            if (url.includes('/api/msa/provider-cache/inspect')) {
                return okAxios({ state: 'miss' }, config);
            }
            if (url.includes('/api/msa')) {
                return okAxios({ providers: {}, cache_entries: 0 }, config);
            }
            return okAxios({}, config);
        }) as AxiosAdapter;

        const { container, render } = mountDom(
            <QueryClientProvider client={makeQueryClient()}>
                <MemoryRouter initialEntries={['/submit?template=structure_prediction&pred_method=protenix&project_id=proj-zfish&project_card_id=card-myo5-1']}>
                    <Routes>
                        <Route path="/submit" element={<JobSubmission />} />
                        <Route path="/projects/:projectId" element={<div data-testid="project-hub">Hub</div>} />
                    </Routes>
                </MemoryRouter>
            </QueryClientProvider>,
        );
        await render();

        await waitFor(() => container.querySelector('aside[aria-label="Project job card bar"]') !== null);
        await waitFor(() => container.textContent?.includes('Zebrafish myosin V') === true);
        await waitFor(() => (container.querySelector('textarea') as HTMLTextAreaElement | null)?.value.includes('MAAAEEEKKK') === true);

        // Execution target and policy were hydrated into launcher storage/state
        expect(sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY)).toBe('vast:w1');
        expect(submissionExecutionPolicy().remote_result_policy).toBe('automatic');

        // Back to Project link points to /projects/proj-zfish
        const backLink = Array.from(container.querySelectorAll('a')).find((a) => a.textContent?.trim() === 'Back to Project');
        expect(backLink?.getAttribute('href')).toBe('/projects/proj-zfish');

        const cardNameInput = container.querySelector('input[aria-label="Card name"]') as HTMLInputElement;
        expect(cardNameInput.value).toBe('Myo5 Ba WT');
        await setControlValue(cardNameInput, 'Myo5 Ba WT Edited');

        const expSelect = container.querySelector('select[aria-label="Experiment"]') as HTMLSelectElement;
        await setControlValue(expSelect, 'exp-ba');
        await flush(40);

        // 1. Save Draft -> PATCH
        const saveDraftBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Save Draft');
        expect(saveDraftBtn).toBeTruthy();
        await act(async () => { saveDraftBtn!.click(); });
        await waitFor(() => patchCalls.length === 1);
        expect(patchCalls[0]).toMatchObject({
            name: 'Myo5 Ba WT Edited',
            experiment_id: 'exp-ba',
            card_state: 'draft',
            payload_kind: 'core_job',
            model_id: 'protenix',
            mode: 'complex',
            native_route: '/submit?template=structure_prediction&pred_method=protenix',
            execution_target_id: 'vast:w1',
            execution_policy: { remote_result_policy: 'automatic' },
        });
        expect((patchCalls[0].submission_payload as Record<string, unknown>).params).toMatchObject({
            protenix_seeds: '42,43',
            protenix_n_sample: 5,
            protenix_n_cycle: 10,
            protenix_n_step: 200,
        });
        expect(container.querySelector('[role="status"]')?.textContent).toContain('Saved draft Myo5 Ba WT Edited.');

        // 2. Save & Stage -> PATCH with card_state='staged'
        const saveStageBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Save & Stage');
        await act(async () => { saveStageBtn!.click(); });
        await waitFor(() => patchCalls.length === 2);
        expect(patchCalls[1].card_state).toBe('staged');
        expect(container.querySelector('[data-card-state-badge="staged"]')).not.toBeNull();

        // 3. Save as Template on a staged card -> POST new template card (does NOT overwrite staged card!)
        const saveTemplateBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Save as Template');
        await act(async () => { saveTemplateBtn!.click(); });
        await waitFor(() => postCalls.length === 1);
        expect(patchCalls).toHaveLength(2);
        expect(postCalls[0]).toMatchObject({
            name: 'Myo5 Ba WT Edited',
            card_state: 'template',
            payload_kind: 'core_job',
            model_id: 'protenix',
        });
        expect(container.querySelector('[role="status"]')?.textContent).toContain('Saved new template Myo5 Ba WT Edited.');
    });

    it('creates a new card in new_card=1 mode on a manual model and transitions URL to project_card_id', async () => {
        const postCalls: Array<Record<string, unknown>> = [];
        const patchCalls: Array<Record<string, unknown>> = [];
        let latestSearch = '';

        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            const method = String(config.method ?? 'get').toLowerCase();
            const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data;

            if (url === '/api/projects/proj-new/hub') {
                // Simulate graceful fallback when project hub fails
                throw new AxiosError('Not Found', '404', config, null, {
                    status: 404,
                    statusText: 'Not Found',
                    headers: {},
                    config,
                    data: { detail: 'Hub unavailable' },
                });
            }
            if (url === '/api/projects/proj-new/job-cards' && method === 'post') {
                postCalls.push(body);
                return okAxios(makeCard({
                    ...body,
                    id: 'card-created-99',
                    project_id: 'proj-new',
                    card_state: body.card_state,
                    effective_state: body.card_state,
                }), config, 201);
            }
            if (url === '/api/projects/proj-new/job-cards/card-created-99' && method === 'get') {
                return okAxios(makeCard({
                    id: 'card-created-99',
                    project_id: 'proj-new',
                    name: 'MPNN Trial 1',
                    card_state: 'staged',
                    effective_state: 'staged',
                    model_id: 'proteinmpnn',
                    mode: 'design',
                    native_route: '/submit?model=proteinmpnn&mode=design',
                }), config);
            }
            if (url === '/api/projects/proj-new/job-cards/card-created-99' && method === 'patch') {
                patchCalls.push(body);
                return okAxios(makeCard({
                    ...body,
                    id: 'card-created-99',
                    project_id: 'proj-new',
                    card_state: body.card_state,
                    effective_state: body.card_state,
                }), config);
            }
            if (url === '/api/models/proteinmpnn') {
                return okAxios({
                    id: 'proteinmpnn',
                    name: 'ProteinMPNN',
                    modes: [{ id: 'design', name: 'Design', params: ['input_pdb', 'num_seq_per_target'] }],
                    params: [
                        { name: 'input_pdb', label: 'Input PDB', type: 'string', default: '/data/scaffold.pdb' },
                        { name: 'num_seq_per_target', label: 'Sequences', type: 'integer', default: 4 },
                    ],
                }, config);
            }
            if (url === '/api/models') {
                return okAxios([{
                    id: 'proteinmpnn',
                    name: 'ProteinMPNN',
                    modes: [{ id: 'design', name: 'Design', params: ['input_pdb', 'num_seq_per_target'] }],
                    params: [],
                }], config);
            }
            if (url === '/api/templates' || url === '/api/execution-targets' || url.includes('/api/presets')) {
                return okAxios([], config);
            }
            return okAxios({}, config);
        }) as AxiosAdapter;

        const { container, render } = mountDom(
            <QueryClientProvider client={makeQueryClient()}>
                <MemoryRouter initialEntries={['/submit?model=proteinmpnn&mode=design&project_id=proj-new&new_card=1']}>
                    <LocationProbe onChange={(search) => { latestSearch = search; }} />
                    <Routes>
                        <Route path="/submit" element={<JobSubmission />} />
                    </Routes>
                </MemoryRouter>
            </QueryClientProvider>,
        );
        await render();

        await waitFor(() => container.querySelector('aside[aria-label="Project job card bar"]') !== null);
        await waitFor(() => container.querySelector('[data-card-state-badge="new"]') !== null);
        // Graceful fallback shows projectId when hub unavailable
        expect(container.querySelector('aside[aria-label="Project job card bar"]')?.textContent).toContain('proj-new');

        const cardNameInput = container.querySelector('input[aria-label="Card name"]') as HTMLInputElement;
        await setControlValue(cardNameInput, 'MPNN Trial 1');
        await flush(40);

        // Save & Stage -> POST new card + URL transition to project_card_id=card-created-99 (without new_card)
        const saveStageBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Save & Stage');
        await act(async () => { saveStageBtn!.click(); });
        await waitFor(() => postCalls.length === 1);
        expect(postCalls[0]).toMatchObject({
            name: 'MPNN Trial 1',
            card_state: 'staged',
            payload_kind: 'core_job',
            model_id: 'proteinmpnn',
            mode: 'design',
            native_route: '/submit?model=proteinmpnn&mode=design',
        });

        await waitFor(() => new URLSearchParams(latestSearch).get('project_card_id') === 'card-created-99');
        const transitionedParams = new URLSearchParams(latestSearch);
        expect(transitionedParams.get('new_card')).toBeNull();
        expect(transitionedParams.get('project_id')).toBe('proj-new');

        // Subsequent save uses PATCH on created card, not duplicate POST
        await waitFor(() => {
            const btn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Save Draft') as HTMLButtonElement | undefined;
            return Boolean(btn && !btn.disabled);
        });
        const saveDraftBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Save Draft');
        await act(async () => { saveDraftBtn!.click(); });
        await waitFor(() => patchCalls.length === 1);
        expect(postCalls).toHaveLength(1);
        expect(patchCalls[0].card_state).toBe('draft');
    });

    it('surfaces 409 Conflict error alert cleanly when editing an active card', async () => {
        const activeCard = makeCard({
            id: 'card-active-1',
            project_id: 'proj-err',
            name: 'Running MPNN',
            card_state: 'staged',
            effective_state: 'running',
            model_id: 'proteinmpnn',
            mode: 'design',
            native_route: '/submit?model=proteinmpnn&mode=design',
            submission_payload: { model_id: 'proteinmpnn', mode: 'design', params: { input_pdb: '/data/a.pdb' } },
        });

        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            const method = String(config.method ?? 'get').toLowerCase();
            if (url === '/api/projects/proj-err/job-cards/card-active-1' && method === 'get') {
                return okAxios(activeCard, config);
            }
            if (url === '/api/projects/proj-err/job-cards/card-active-1' && method === 'patch') {
                throw new AxiosError('Conflict', '409', config, null, {
                    status: 409,
                    statusText: 'Conflict',
                    headers: {},
                    config,
                    data: { detail: 'Unqueue the active job before modifying card settings.' },
                });
            }
            if (url === '/api/models/proteinmpnn') {
                return okAxios({ id: 'proteinmpnn', name: 'ProteinMPNN', modes: [{ id: 'design', name: 'Design', params: ['input_pdb'] }], params: [{ name: 'input_pdb', type: 'string' }] }, config);
            }
            if (url === '/api/models' || url === '/api/templates' || url === '/api/execution-targets' || url.includes('/api/presets')) {
                return okAxios([], config);
            }
            return okAxios({}, config);
        }) as AxiosAdapter;

        const { container, render } = mountDom(
            <QueryClientProvider client={makeQueryClient()}>
                <MemoryRouter initialEntries={['/submit?model=proteinmpnn&mode=design&project_id=proj-err&project_card_id=card-active-1']}>
                    <Routes>
                        <Route path="/submit" element={<JobSubmission />} />
                    </Routes>
                </MemoryRouter>
            </QueryClientProvider>,
        );
        await render();

        await waitFor(() => container.querySelector('[data-card-state-badge="running"]') !== null);
        const saveDraftBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Save Draft');
        await act(async () => { saveDraftBtn!.click(); });
        await waitFor(() => container.querySelector('[role="alert"]')?.textContent?.includes('Unqueue the active job') === true);
    });

    it('preserves legacy setup_context_id flow 100% untouched and never activates ProjectJobCardBar when setup_context_id is present', async () => {
        let cardApiCalled = false;
        const setupResponse = {
            project_id: 'proj-legacy',
            project_label: 'Legacy Project',
            experiment_label: 'Legacy Exp',
            workflow_label: 'ProteinMPNN',
            setup_context_id: 'setup-legacy-1',
            global_experiment_id: 'gexp-1',
            domain_experiment_id: 'dexp-1',
            capability_id: 'protein.native.proteinmpnn.design',
            capability_label: 'ProteinMPNN',
            setup_destination: '/submit?model=proteinmpnn&mode=design&project_id=proj-legacy&setup_context_id=setup-legacy-1',
            return_uri: '/projects/proj-legacy',
            state: 'open',
            status: 'draft',
            field_errors: {},
            diagnostics: {},
            generation: 1,
            draft: {
                editor_state: {
                    model_id: 'proteinmpnn',
                    mode: 'design',
                    job_name: 'legacy_setup_job',
                    input_pdb: '/data/legacy.pdb',
                },
            },
        };

        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            if (url.includes('/job-cards')) {
                cardApiCalled = true;
            }
            if (url === '/api/projects/proj-legacy/workflow-setups/setup-legacy-1') {
                return okAxios(setupResponse, config);
            }
            if (url === '/api/models/proteinmpnn') {
                return okAxios({ id: 'proteinmpnn', name: 'ProteinMPNN', modes: [{ id: 'design', name: 'Design', params: ['input_pdb'] }], params: [{ name: 'input_pdb', type: 'string' }] }, config);
            }
            if (url === '/api/models' || url === '/api/templates' || url === '/api/execution-targets' || url.includes('/api/presets')) {
                return okAxios([], config);
            }
            return okAxios({}, config);
        }) as AxiosAdapter;

        const { container, render } = mountDom(
            <QueryClientProvider client={makeQueryClient()}>
                <MemoryRouter initialEntries={['/submit?model=proteinmpnn&mode=design&project_id=proj-legacy&setup_context_id=setup-legacy-1&project_card_id=should-be-ignored']}>
                    <Routes>
                        <Route path="/submit" element={<JobSubmission />} />
                    </Routes>
                </MemoryRouter>
            </QueryClientProvider>,
        );
        await render();

        await waitFor(() => container.querySelector('aside[aria-label="Project workflow setup context"]') !== null);
        expect(container.querySelector('aside[aria-label="Project job card bar"]')).toBeNull();
        expect(cardApiCalled).toBe(false);
    });

    it('hydrates Molecular Dynamics card into MolecularDynamicsTemplate and saves md_intent via PATCH', async () => {
        let currentCard = makeCard({
            id: 'card-md-1',
            project_id: 'proj-md',
            name: 'Crambin MD 5ns',
            payload_kind: 'md_intent',
            model_id: 'molecular_dynamics',
            mode: 'simulate',
            native_route: '/submit?template=molecular_dynamics',
            editor_state: {},
            submission_payload: {
                schema_version: 'bms.md.launch-intent.v1',
                name: 'Crambin MD 5ns',
                source_ref: { kind: 'rcsb', id: '1CRN' },
                chemistry_profile_id: 'amber14sb_tip3p',
                chemistry_profile_sha256: 'abc123',
                requested_settings: { replicas: 3, production_ns: 5, temperature_k: 310 },
            },
        });
        const patchCalls: Array<Record<string, unknown>> = [];

        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            const method = String(config.method ?? 'get').toLowerCase();
            const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data;
            if (url === '/api/projects/proj-md/job-cards/card-md-1' && method === 'get') return okAxios(currentCard, config);
            if (url === '/api/projects/proj-md/job-cards/card-md-1' && method === 'patch') {
                patchCalls.push(body);
                currentCard = { ...currentCard, ...body, effective_state: body.card_state ?? currentCard.effective_state };
                return okAxios(currentCard, config);
            }
            if (url === '/api/projects/proj-md/hub') return okAxios({ project: { id: 'proj-md', name: 'MD Project', experiments: [] } }, config);
            if (url === '/api/molecular-dynamics/chemistry-profiles') {
                return okAxios({
                    schema_version: 'bms.md.chemistry-profile-inventory.v1',
                    catalog_digest: 'cat-1',
                    profiles: [],
                }, config);
            }
            if (url === '/api/models' || url === '/api/templates' || url === '/api/execution-targets' || url.includes('/api/presets')) {
                return okAxios([], config);
            }
            return okAxios({}, config);
        }) as AxiosAdapter;

        const { container, render } = mountDom(
            <QueryClientProvider client={makeQueryClient()}>
                <MemoryRouter initialEntries={['/submit?template=molecular_dynamics&project_id=proj-md&project_card_id=card-md-1']}>
                    <Routes>
                        <Route path="/submit" element={<JobSubmission />} />
                    </Routes>
                </MemoryRouter>
            </QueryClientProvider>,
        );
        await render();

        await waitFor(() => container.querySelector('aside[aria-label="Project job card bar"]') !== null);
        await waitFor(() => Array.from(container.querySelectorAll('input')).some((i) => i.value === '1CRN'));

        const saveStageBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Save & Stage');
        await act(async () => { saveStageBtn!.click(); });
        await waitFor(() => patchCalls.length === 1);
        expect(patchCalls[0]).toMatchObject({
            name: 'Crambin MD 5ns',
            card_state: 'staged',
            payload_kind: 'md_intent',
            model_id: 'molecular_dynamics',
            mode: 'simulate',
            native_route: '/submit?template=molecular_dynamics',
        });
        expect((patchCalls[0].submission_payload as Record<string, unknown>).requested_settings).toMatchObject({
            replicas: 3,
            production_ns: 5,
            temperature_k: 310,
        });
    });

    it('hydrates Conformational Mapping card authoritatively over stale sessionStorage and saves cm_request via PATCH', async () => {
        sessionStorage.setItem('bms.conformational-mapping.launcher.v1', JSON.stringify({ backend: 'confornets', seeds: '999' }));
        let currentCard = makeCard({
            id: 'card-cm-1',
            project_id: 'proj-cm',
            name: 'BioEmu2 Ensemble',
            payload_kind: 'cm_request',
            model_id: 'conformational_mapping',
            mode: 'bioemu2_ensemble',
            native_route: '/submit?template=conformational_mapping',
            editor_state: {},
            submission_payload: {
                backend: 'bioemu2_ensemble',
                request: {
                    backend: 'bioemu2_ensemble',
                    registered_snapshot_id: 'snap-cm-1',
                    ordered_seeds: [42, 43],
                    samples_per_seed: 16,
                },
            },
        });
        const patchCalls: Array<Record<string, unknown>> = [];

        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            const method = String(config.method ?? 'get').toLowerCase();
            const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data;
            if (url === '/api/projects/proj-cm/job-cards/card-cm-1' && method === 'get') return okAxios(currentCard, config);
            if (url === '/api/projects/proj-cm/job-cards/card-cm-1' && method === 'patch') {
                patchCalls.push(body);
                currentCard = { ...currentCard, ...body, effective_state: body.card_state ?? currentCard.effective_state };
                return okAxios(currentCard, config);
            }
            if (url === '/api/projects/proj-cm/hub') return okAxios({ project: { id: 'proj-cm', name: 'CM Project', experiments: [] } }, config);
            if (url === '/api/conformational-mapping/sources') return okAxios({ sources: [], items: [], total: 0, next_cursor: null }, config);
            if (url === '/api/conformational-mapping/runs') return okAxios({ runs: [] }, config);
            if (url === '/api/models' || url === '/api/templates' || url === '/api/execution-targets' || url.includes('/api/presets')) {
                return okAxios([], config);
            }
            return okAxios({}, config);
        }) as AxiosAdapter;

        const { container, render } = mountDom(
            <QueryClientProvider client={makeQueryClient()}>
                <MemoryRouter initialEntries={['/submit?template=conformational_mapping&project_id=proj-cm&project_card_id=card-cm-1']}>
                    <Routes>
                        <Route path="/submit" element={<JobSubmission />} />
                    </Routes>
                </MemoryRouter>
            </QueryClientProvider>,
        );
        await render();

        await waitFor(() => container.querySelector('[data-bms-cm-launcher="canonical"]') !== null);
        await flush(40);

        const saveStageBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Save & Stage');
        await act(async () => { saveStageBtn!.click(); });
        await waitFor(() => patchCalls.length === 1);
        expect(patchCalls[0]).toMatchObject({
            name: 'BioEmu2 Ensemble',
            card_state: 'staged',
            payload_kind: 'cm_request',
            model_id: 'conformational_mapping',
            mode: 'bioemu2_ensemble',
            native_route: '/submit?template=conformational_mapping',
        });
        expect((patchCalls[0].submission_payload as Record<string, unknown>).backend).toBe('bioemu2_ensemble');
    });

    it('disables Save buttons on new_card=1 chooser landing until a workflow is selected', async () => {
        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            if (url === '/api/projects/proj-pick/hub') return okAxios({ project: { id: 'proj-pick', name: 'Picker Project', experiments: [] } }, config);
            if (url === '/api/models' || url === '/api/templates' || url === '/api/execution-targets' || url.includes('/api/presets')) {
                return okAxios([], config);
            }
            return okAxios({}, config);
        }) as AxiosAdapter;

        const { container, render } = mountDom(
            <QueryClientProvider client={makeQueryClient()}>
                <MemoryRouter initialEntries={['/submit?project_id=proj-pick&new_card=1']}>
                    <Routes>
                        <Route path="/submit" element={<JobSubmission />} />
                    </Routes>
                </MemoryRouter>
            </QueryClientProvider>,
        );
        await render();

        await waitFor(() => container.querySelector('aside[aria-label="Project job card bar"]') !== null);
        const saveDraftBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Save Draft') as HTMLButtonElement;
        expect(saveDraftBtn.disabled).toBe(true);
        expect(container.textContent).toContain('Select a workflow below to configure and save this job card.');
    });
});
