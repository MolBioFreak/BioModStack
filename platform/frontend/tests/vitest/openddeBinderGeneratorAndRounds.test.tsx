import React, { act as domAct, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { AxiosAdapter, InternalAxiosRequestConfig } from 'axios';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { BinderGeneratorChooser, type BinderNativeRoute } from '../../src/components/BinderGeneratorChooser';
import { resolveExistingDeNovoGenerator } from '../../src/components/deNovoGeneratorSelection';
import { binderShellLabel, initialRoundSteps } from '../../src/lib/binderShell';
import { NativeBinderGeneration, NativeSetting } from '../../src/components/NativeBinderGeneration';
import { fetchNativeGenerationInventory, type NativeBinderParameter } from '../../src/lib/nativeBinderAuthoring';
import { ManualModelConfigSection } from '../../src/features/jobSubmission/ManualModelConfigSection';
import {
    applyClonedJobDataAction,
    buildBinderNativeRouteDestination,
    routeUserTemplateAction,
} from '../../src/features/jobSubmission/jobSubmissionRouting';
import { buildWorkflowRequestPayload } from '../../src/features/jobSubmission/jobSubmissionRequestBuilder';
import { OpenDDEBackboneDesignControls } from '../../src/components/OpenDDEBackboneDesignControls';
import { invocationSettingsFields } from '../../src/lib/invocationSettingsFields';
import { blindFixedParameters, changeRoundStage, hydrateBinderRound, roundStageParams } from '../../src/lib/binderRound';
import { BinderRoundSettings, InitialInvocationSettings } from '../../src/components/BinderRoundSettings';
import { BinderInvocationPlan } from '../../src/components/BinderInvocationPlan';
import { BinderNextRound } from '../../src/components/BinderNextRound';
import { BinderOperationEditor } from '../../src/components/BinderSelectedControls';
import { newInvocation, type InitialInvocationDraft } from '../../src/lib/binderInvocationPlan';
import { cloneDefaultFrustratometerSettings } from '../../src/lib/frustratometerApi';
import { api, type StructureToOpenDDEJsonResponse } from '../../src/lib/api';

vi.mock('../../src/components/CanonicalMeshPreview', () => ({ default: () => <div /> }));
vi.mock('../../src/components/MolstarViewer', () => ({ default: () => <div /> }));
vi.mock('../../src/components/EpitopeMolstarViewer', () => ({
    default: ({ documentId, onResidueClick }: { documentId?: string; onResidueClick?: (r: string) => void }) => (
        <div data-testid="mock-epitope-molstar" data-document-id={documentId ?? ''}>
            <button type="button" onClick={() => onResidueClick?.('A:10')}>Mock click A:10</button>
            <button type="button" onClick={() => onResidueClick?.('B:25')}>Mock click B:25</button>
        </div>
    ),
}));

const MULTI_MODEL_PDB = [
    'MODEL        1',
    'ATOM      1  CA  ALA A  10      11.104  13.207  10.000  1.00 20.00           C',
    'ATOM      2  CA  GLY A  11      14.800  13.207  10.000  1.00 20.00           C',
    'ENDMDL',
    'MODEL        2',
    'ATOM      3  CA  VAL B  25      21.104  23.207  12.000  1.00 20.00           C',
    'ATOM      4  CA  SER B  26      24.800  23.207  12.000  1.00 20.00           C',
    'ENDMDL',
    'END',
].join(String.fromCharCode(10));

const OPENDDE_CATALOG = {
    id: 'opendde',
    name: 'OpenDDE v2',
    modes: [
        {
            id: 'complex',
            name: 'Complex Prediction',
            params: [
                'opendde_checkpoint', 'opendde_n_sample', 'opendde_use_template', 'opendde_enable_tf32',
                'opendde_use_tfg_guidance', 'opendde_tfg_rigid', 'distance_constraint', 'constraint', 'covalent_bonds',
                'opendde_use_msa', 'opendde_msa_backend',
            ],
            parameter_schema: {
                type: 'object',
                properties: {
                    distance_constraint: { type: 'object' },
                    constraint: { type: 'object' },
                    covalent_bonds: { type: 'array' },
                },
            },
        },
        {
            id: 'predict',
            name: 'Structure Prediction',
            params: ['opendde_checkpoint', 'opendde_n_sample', 'opendde_use_template', 'opendde_enable_tf32'],
        },
    ],
    params: [
        { name: 'opendde_checkpoint', label: 'OpenDDE v2 checkpoint', type: 'string', default: 'opendde_v2', enum: ['opendde_v2', 'opendde_v2_co'] },
        { name: 'opendde_n_sample', label: 'Samples per seed', type: 'integer', default: 5 },
        { name: 'opendde_use_template', label: 'Use supplied templates', type: 'boolean', default: false },
        { name: 'opendde_enable_tf32', label: 'Enable TF32', type: 'boolean', default: true },
        { name: 'opendde_use_tfg_guidance', label: 'Enable TFG guidance', type: 'boolean', default: false },
        { name: 'opendde_tfg_rigid', label: 'TFG rigid overrides', type: 'string_list', default: [] },
        { name: 'distance_constraint', label: 'Distance constraint', type: 'object' },
        { name: 'constraint', label: 'TFG constraint', type: 'object' },
        { name: 'covalent_bonds', label: 'Covalent bonds', type: 'array' },
        { name: 'opendde_use_msa', label: 'Use MSA', type: 'boolean', default: false },
        { name: 'opendde_msa_backend', label: 'MSA backend', type: 'string', default: 'none' },
    ],
};

const mountedRoots: Array<{ root: Root; container: HTMLElement }> = [];

function mountDom(element: React.ReactElement) {
    const container = document.createElement('div');
    document.body.appendChild(container);
    const root = createRoot(container);
    mountedRoots.push({ root, container });
    return {
        container,
        render: async (next: React.ReactElement = element) => {
            await domAct(async () => {
                root.render(next);
            });
        },
        unmount: async () => {
            await domAct(async () => {
                root.unmount();
            });
            container.remove();
        },
    };
}

function makeQueryClient() {
    return new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
}

async function flush() {
    await domAct(async () => {
        await new Promise((resolve) => setTimeout(resolve, 20));
    });
}

async function setControlValue(el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement, value: string) {
    const proto = el instanceof HTMLTextAreaElement
        ? HTMLTextAreaElement.prototype
        : el instanceof HTMLSelectElement
            ? HTMLSelectElement.prototype
            : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
    await domAct(async () => {
        setter?.call(el, value);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
    });
}

function okAxios(data: unknown, config: InternalAxiosRequestConfig) {
    return { data, status: 200, statusText: 'OK', headers: {}, config };
}

afterEach(async () => {
    while (mountedRoots.length > 0) {
        const item = mountedRoots.pop()!;
        await domAct(async () => {
            item.root.unmount();
        });
        item.container.remove();
    }
    vi.restoreAllMocks();
});

describe('R11 + R21: OpenDDE v2-CO generator chooser, workspace header, routing, and payload', () => {
    it('exposes OpenDDE v2-CO across all BinderGeneratorChooser modalities and validates selector resolution', async () => {
        expect(resolveExistingDeNovoGenerator({ denovo_generator: 'opendde_co' })).toBe('opendde_co');
        expect(resolveExistingDeNovoGenerator({ denovo_generator: 'opendde' })).toBe('opendde_co');
        expect(resolveExistingDeNovoGenerator({ model_id: 'opendde', mode: 'design_backbone' })).toBe('opendde_co');
        expect(resolveExistingDeNovoGenerator({ denovo_generator: 'opendde_co', mode: 'complex' })).toBeNull();
        expect(resolveExistingDeNovoGenerator({ model_id: 'opendde', mode: 'complex' })).toBeNull();
        expect(resolveExistingDeNovoGenerator({ denovo_generator: 'unknown_generator' })).toBeNull();

        const selected: string[] = [];
        const routes: BinderNativeRoute[] = [];
        const { container, render } = mountDom(
            <BinderGeneratorChooser
                generator="opendde_co"
                activeModelId="opendde"
                activeMode="design_backbone"
                onSelect={(engine) => selected.push(engine)}
                onOpenNativeRoute={(route) => routes.push(route)}
            />,
        );
        await render();

        const formatSelect = container.querySelector('select[aria-label="Binder format / objective"]') as HTMLSelectElement;
        expect(formatSelect).not.toBeNull();
        // Default modality for opendde_co is protein
        const proteinBtn = Array.from(container.querySelectorAll('button')).find((b) => (b.textContent ?? '').includes('OpenDDE v2-CO') && (b.textContent ?? '').includes('protein binder'));
        expect(proteinBtn).toBeTruthy();
        expect(proteinBtn!.getAttribute('aria-pressed')).toBe('true');
        await domAct(async () => {
            proteinBtn!.click();
        });
        expect(routes[0]).toMatchObject({ modelId: 'opendde', mode: 'design_backbone' });
        expect(selected).toEqual([]);

        // Switch modality to antibody
        await setControlValue(formatSelect, 'antibody');
        const antibodyBtn = Array.from(container.querySelectorAll('button')).find((b) => (b.textContent ?? '').includes('OpenDDE v2-CO') && (b.textContent ?? '').includes('antibody / masked scaffold'));
        expect(antibodyBtn).toBeTruthy();

        // Switch modality to ligand
        await setControlValue(formatSelect, 'ligand');
        const ligandBtn = Array.from(container.querySelectorAll('button')).find((b) => (b.textContent ?? '').includes('OpenDDE v2-CO') && (b.textContent ?? '').includes('ligand / nucleic-acid binder'));
        expect(ligandBtn).toBeTruthy();
    });

    it('labels opendde and opendde_co in binderShell and distinguishes blind vs epitope-guided initial round steps', () => {
        expect(binderShellLabel('opendde')).toBe('OpenDDE v2');
        expect(binderShellLabel('opendde_co')).toBe('OpenDDE v2-CO');

        const blindSteps = initialRoundSteps('opendde_co', {
            schema_version: 1,
            enabled: true,
            binder_chains: [],
            target_chains: [],
            sequence_design: { model_id: 'fampnn', params: {} },
            prediction: { model_id: 'opendde', params: { opendde_checkpoint: 'opendde_v2' } },
        });
        expect(blindSteps[0].title).toBe('OpenDDE v2-CO');
        expect(blindSteps[2]).toEqual({ title: 'OpenDDE v2', detail: 'Blind prediction of candidate sequences' });

        const guidedSteps = initialRoundSteps('opendde_co', {
            schema_version: 1,
            enabled: true,
            binder_chains: [],
            target_chains: [],
            sequence_design: { model_id: 'fampnn', params: {} },
            prediction: {
                model_id: 'opendde',
                params: { distance_constraint: { site: [{ source: [{ entity: 1 }], site: [{ entity: 2, positions: [10] }], max_distance: 8 }] } },
            },
        });
        expect(guidedSteps[2]).toEqual({ title: 'OpenDDE v2', detail: 'Epitope-guided prediction of candidate sequences' });
    });

    it('mounts BinderGeneratorChooser inside NativeBinderGeneration header and discovers opendde parameter_schema inventory', async () => {
        const originalFetch = globalThis.fetch;
        globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
            if (String(input).includes('/api/models/opendde/generation-settings')) {
                return new Response(JSON.stringify({
                    model_id: 'opendde',
                    mode: 'design_backbone',
                    parameter_schema: {
                        type: 'object',
                        properties: {
                            opendde_design_task: { type: 'string', default: 'binder_design', enum: ['binder_design', 'de_novo', 'motif_scaffolding'] },
                            opendde_n_sample: { type: 'integer', default: 5, minimum: 1, maximum: 32 },
                            opendde_tfg_rigid: { type: 'array', items: { type: 'string' } },
                        },
                    },
                }), { status: 200, headers: { 'Content-Type': 'application/json' } });
            }
            return new Response('{}', { status: 200 });
        }) as unknown as typeof fetch;

        try {
            const inventory = await fetchNativeGenerationInventory('opendde', 'design_backbone');
            expect(inventory.parameters.map((p) => p.name)).toContain('opendde_design_task');
            expect(inventory.parameters.map((p) => p.name)).toContain('opendde_n_sample');
            expect(inventory.parameters.find((p) => p.name === 'opendde_tfg_rigid')?.type).toBe('string_list');

            const routes: BinderNativeRoute[] = [];
            const { container, render } = mountDom(
                <NativeBinderGeneration
                    model="opendde"
                    mode="design_backbone"
                    parameters={inventory.parameters}
                    values={{ opendde_design_task: 'binder_design', opendde_target_sequence: 'ACDEFGHIK' }}
                    onPatch={() => undefined}
                    onOpenNativeRoute={(route) => routes.push(route)}
                    initialEngineChooserOpen={true}
                />,
            );
            await render();

            expect(container.textContent).toContain('Change generation engine');
            expect(container.querySelector('[data-testid="opendde-backbone-entity-legend"]')).not.toBeNull();
            const formatSelect = container.querySelector('select[aria-label="Binder format / objective"]') as HTMLSelectElement;
            expect(formatSelect).not.toBeNull();
            await setControlValue(formatSelect, 'ligand');
            const boltzButton = Array.from(container.querySelectorAll('button')).find((b) => (b.textContent ?? '').includes('BoltzGen · ligand binder'));
            expect(boltzButton).toBeTruthy();
            await domAct(async () => {
                boltzButton!.click();
            });
            expect(routes).toEqual([{ modelId: 'boltzgen', mode: 'ligand_binder' }]);
        } finally {
            globalThis.fetch = originalFetch;
        }
    });

    it('routes OpenDDE v2-CO clones/templates to Binder Design, preserves target/framework handoff, and builds clean payloads', async () => {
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
            setBinderInitialDraft: (v: unknown) => { recorded.binderDraft = v; },
            binderDraftRef: { current: null },
            binderNativeDrafts: { current: {} },
            setBinderNativeDrafts: () => undefined,
            setEngineChooserOpen: () => undefined,
            setRunFrustratometer: () => undefined,
            setFrustratometerSettings: () => undefined,
        } as unknown as Parameters<typeof applyClonedJobDataAction>[1];

        // Cloned OpenDDE v2-CO job with source_structure must route to manual opendde/design_backbone, NOT structure_prediction
        applyClonedJobDataAction({
            name: 'OpenDDE clone',
            model_id: 'opendde',
            mode: 'design_backbone',
            source_structure: { path: 'inputs/target.pdb' },
            params: { opendde_design_task: 'binder_design', opendde_target_structure_path: 'inputs/target.pdb' },
        }, setters);
        expect(recorded.wizardMode).toBe('manual');
        expect(recorded.modelId).toBe('opendde');
        expect(recorded.modeId).toBe('design_backbone');
        expect(recorded.templateId).toBeNull();

        // User template for OpenDDE v2-CO routes to manual opendde/design_backbone
        routeUserTemplateAction({
            name: 'My CO Template',
            model_id: 'opendde',
            mode: 'design_backbone',
            params: { opendde_design_task: 'binder_design', opendde_target_lengths: '80' },
        }, [], setters);
        expect(recorded.wizardMode).toBe('manual');
        expect(recorded.modelId).toBe('opendde');
        expect(recorded.modeId).toBe('design_backbone');

        // User template for OpenDDE predict still routes to structure_prediction
        routeUserTemplateAction({
            name: 'My Predict Template',
            model_id: 'opendde',
            mode: 'predict',
            base_template_id: 'structure_prediction',
            params: { sequence: 'MKTAYIAK' },
        }, [], setters);
        expect(recorded.wizardMode).toBe('templates');
        expect(recorded.templateId).toBe('structure_prediction');

        // Target and framework handoff preserved for BoltzGen ligand_binder, ntp_binder, scaffold_around_ligand, and OpenDDE v2-CO
        const sources = {
            target: { path: 'inputs/antigen.pdb', name: 'antigen.pdb', chain: 'A', residues: ['A:45'] },
            framework: { path: 'inputs/vhh.pdb', name: 'vhh.pdb' },
        };
        const bgLigand = buildBinderNativeRouteDestination({ modelId: 'boltzgen', mode: 'ligand_binder', sources }, {}, {});
        expect(bgLigand.target_pdb).toBe('inputs/antigen.pdb');
        expect(bgLigand.target_chains).toBe('A');

        const bgNtp = buildBinderNativeRouteDestination({ modelId: 'boltzgen', mode: 'ntp_binder', sources }, {}, {});
        expect(bgNtp.target_pdb).toBe('inputs/antigen.pdb');

        const bgScaffold = buildBinderNativeRouteDestination({ modelId: 'boltzgen', mode: 'scaffold_around_ligand', sources }, {}, {});
        expect(bgScaffold.target_pdb).toBe('inputs/antigen.pdb');
        expect(bgScaffold.scaffold_path).toBe('inputs/vhh.pdb');

        const coDest = buildBinderNativeRouteDestination({ modelId: 'opendde', mode: 'design_backbone', sources }, {}, {});
        expect(coDest.opendde_target_structure_path).toBe('inputs/antigen.pdb');
        expect(coDest.opendde_target_chains).toBe('A');
        expect(coDest.framework_pdb).toBe('inputs/vhh.pdb');
        expect(coDest.opendde_checkpoint).toBe('opendde_v2_co');

        // Request builder emits opendde_v2_co + top-level binder_round + imported chemistry and strips pcad_* keys
        const built = buildWorkflowRequestPayload({
            isTemplateMode: false,
            templateDetail: null,
            selectedTemplateId: null,
            templateLaunchName: '',
            selectedModelId: 'opendde',
            selectedModeId: 'design_backbone',
            selectedMode: {
                id: 'design_backbone',
                params: ['opendde_design_task', 'opendde_target_structure_path', 'opendde_target_lengths', 'opendde_checkpoint', 'opendde_preserve_original_unk_cif', 'complex_components', 'covalent_bonds'],
            },
            jobName: 'CO Binder Run',
            params: {
                opendde_design_task: 'binder_design',
                opendde_target_structure_path: 'inputs/antigen.pdb',
                opendde_target_lengths: '75',
                opendde_checkpoint: 'opendde_v1',
                pcad_backend: 'opendde_co',
                pcad_task: 'binder_design',
                complex_components: [{ id: 'A', type: 'protein', sequence: 'ACDEFG', count: 1 }],
                covalent_bonds: [{ entity1: 1, copy1: 1, position1: 2, atom1: 'SG', entity2: 2, copy2: 1, position2: 1, atom2: 'ZN' }],
            },
            ligands: [],
            resolvedFrustratometerWorkflowId: null,
            runFrustratometer: false,
            frustratometerSettings: cloneDefaultFrustratometerSettings(),
            nativeBinderModeMissing: false,
            nativeGenerationInventory: undefined,
            isCalibyNative: false,
            isLigandNative: false,
            hasProteinBinderRound: true,
            fampnnOverrides: {},
        });
        expect(built?.model_id).toBe('opendde');
        expect(built?.mode).toBe('design_backbone');
        expect((built as Record<string, unknown>)?.binder_round).toBeTruthy();
        expect(built?.params?.opendde_checkpoint).toBe('opendde_v2_co');
        expect(built?.params?.opendde_preserve_original_unk_cif).toBe(true);
        expect(built?.params?.pcad_backend).toBeUndefined();
        expect(built?.params?.pcad_task).toBeUndefined();
        expect(built?.params?.complex_components).toHaveLength(1);

        // ManualModelConfigSection renders NativeBinderGeneration without a standalone unstyled Change generation engine button
        const state = {
            wizardMode: 'manual',
            selectedModel: { id: 'opendde', name: 'OpenDDE v2', modes: [{ id: 'design_backbone', name: 'Masked Backbone Design (v2-CO)', description: 'v2-CO' }] },
            selectedModelId: 'opendde',
            selectedModeId: 'design_backbone',
            selectedMode: { id: 'design_backbone', name: 'Masked Backbone Design (v2-CO)', description: 'v2-CO' },
            isNativeBinderGeneration: true,
            hasProteinBinderRound: false,
            isCalibyNative: false,
            isLigandNative: false,
            jobName: '',
            setJobName: () => undefined,
            params: { opendde_design_task: 'binder_design', opendde_target_structure_path: 'inputs/antigen.pdb' },
            setParams: () => undefined,
            updateParam: () => undefined,
            binderNativeDrafts: { current: {} },
            saveBinderNativeDraft: () => undefined,
            binderDraftRef: { current: null },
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
        const { container, render } = mountDom(
            <React.Suspense fallback={<div>loading</div>}>
                <ManualModelConfigSection state={state} />
            </React.Suspense>,
        );
        await render();
        await flush();
        const changeEngineButtons = Array.from(container.querySelectorAll('button')).filter((b) => (b.textContent ?? '').trim() === 'Change generation engine');
        expect(changeEngineButtons.length).toBe(0);
        const changeEngineSummaries = Array.from(container.querySelectorAll('summary')).filter((s) => (s.textContent ?? '').includes('Change generation engine'));
        expect(changeEngineSummaries.length).toBe(1);
    });
});

describe('R12: OpenDDEBackboneDesignControls target picker, multi-MODEL Mol* inspector, and structure-to-JSON import', () => {
    it('opens managed TargetAntigenSelector, inspects multi-MODEL PDB in Mol*, adds target chains/constraints, and imports structure-to-JSON', async () => {
        const previousAdapter = api.defaults.adapter;
        const originalFetch = globalThis.fetch;
        const importCalls: Array<Record<string, unknown>> = [];

        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            if (url === '/api/opendde/structure-to-json') {
                const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data;
                importCalls.push(body);
                const response: StructureToOpenDDEJsonResponse = {
                    name: 'target_complex',
                    source_path: body.file_path,
                    altloc: body.altloc,
                    assembly_id: body.assembly_id,
                    include_discont_poly_poly_bonds: Boolean(body.include_discont_poly_poly_bonds),
                    entity_count: 2,
                    covalent_bond_count: 1,
                    complex_components: [
                        { id: 'A', type: 'protein', sequence: 'ACDEFGHIK', count: 1 },
                        { id: 'B', type: 'ligand', ccd: 'CCD_ZN', count: 1 },
                    ],
                    covalent_bonds: [
                        { entity1: 1, copy1: 1, position1: 3, atom1: 'SG', entity2: 2, copy2: 1, position2: 1, atom2: 'ZN' },
                    ],
                    native_json: { name: 'target_complex', sequences: [] },
                };
                return okAxios(response, config);
            }
            if (url.includes('/api/files')) {
                return okAxios({ entries: [{ path: 'inputs/target_multi.pdb', name: 'target_multi.pdb', is_directory: false }] }, config);
            }
            if (url.includes('preset')) {
                return okAxios([], config);
            }
            if (url.includes('rcsb')) {
                return okAxios({ entries: [] }, config);
            }
            if (url.includes('/api/jobs')) {
                return okAxios({ jobs: [], total: 0, items: [] }, config);
            }
            return okAxios({}, config);
        }) as AxiosAdapter;

        globalThis.fetch = vi.fn(async () => new Response(MULTI_MODEL_PDB, { status: 200 })) as unknown as typeof fetch;

        let latestValue: Record<string, unknown> = {
            opendde_design_task: 'binder_design',
            opendde_target_structure_path: 'inputs/target_multi.pdb',
            opendde_target_lengths: '70',
        };

        function Harness() {
            const [val, setVal] = useState<Record<string, unknown>>(latestValue);
            return (
                <QueryClientProvider client={makeQueryClient()}>
                    <OpenDDEBackboneDesignControls
                        value={val}
                        onChange={(next) => {
                            latestValue = next;
                            setVal(next);
                        }}
                    />
                </QueryClientProvider>
            );
        }

        try {
            const { container, render } = mountDom(<Harness />);
            await render();
            await flush();

            // 1. Open managed TargetAntigenSelector picker
            const pickBtn = container.querySelector('button[aria-label="Pick target structure source"]') as HTMLButtonElement;
            expect(pickBtn).not.toBeNull();
            await domAct(async () => {
                pickBtn.click();
            });
            await flush();
            expect(container.querySelector('[data-testid="opendde-target-structure-picker"]')).not.toBeNull();

            // 2. Multi-MODEL Mol* inspector loaded MODEL 1 and MODEL 2
            const modelSelect = container.querySelector('select[aria-label="OpenDDE inspected structure model"]') as HTMLSelectElement;
            expect(modelSelect).not.toBeNull();
            expect(modelSelect.options.length).toBe(2);
            expect(container.querySelector('[data-testid="mock-epitope-molstar"]')?.getAttribute('data-document-id')).toContain(':model-1');

            // Switch to MODEL 2 and verify Mol* documentId updates
            await setControlValue(modelSelect, '2');
            expect(container.querySelector('[data-testid="mock-epitope-molstar"]')?.getAttribute('data-document-id')).toContain(':model-2');

            // Switch back to MODEL 1, click residue A:10 via Mol*, add chain A + distance constraint + TFG epitope
            await setControlValue(modelSelect, '1');
            const clickA10 = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Mock click A:10')!;
            await domAct(async () => {
                clickA10.click();
            });
            const addChainsBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Add selected chains to target chains')!;
            const addDistBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Add selected residues to distance constraint')!;
            const addTfgBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Add selected residues to TFG epitope')!;
            await domAct(async () => {
                addChainsBtn.click();
            });
            await domAct(async () => {
                addDistBtn.click();
            });
            await domAct(async () => {
                addTfgBtn.click();
            });

            expect(latestValue.opendde_target_chains).toBe('A');
            const dist = latestValue.distance_constraint as { site?: Array<{ source?: Array<{ entity?: number }>; site?: Array<{ entity?: number; positions?: number[] }> }> };
            expect(dist?.site?.[0]?.source).toEqual([{ entity: 2 }]);
            expect(dist?.site?.[0]?.site).toEqual([{ entity: 1, positions: [1] }]);
            const tfg = latestValue.constraint as { movable_chains?: string[]; epitope?: { residues?: Array<{ entity?: number; copy?: number; position?: number }> } };
            expect(tfg?.movable_chains).toEqual(['B']);
            expect(tfg?.epitope?.residues).toEqual([{ entity: 1, copy: 1, position: 1 }]);
            expect(latestValue.opendde_use_tfg_guidance).toBe(true);

            // 3. Structure-to-JSON import populates complex_components and covalent_bonds and updates entity legend
            const importInput = container.querySelector('input[aria-label="OpenDDE import structure path"]') as HTMLInputElement;
            expect(importInput).not.toBeNull();
            await setControlValue(importInput, 'inputs/target_multi.pdb');
            const convertBtn = Array.from(container.querySelectorAll('button')).find((b) => (b.textContent ?? '').includes('Import Structure into OpenDDE Entities'))!;
            expect(convertBtn).toBeTruthy();
            await domAct(async () => {
                convertBtn.click();
            });
            await flush();

            expect(importCalls.length).toBe(1);
            expect(latestValue.complex_components).toHaveLength(2);
            expect(latestValue.covalent_bonds).toHaveLength(1);
            expect(container.querySelector('[data-testid="opendde-imported-entities-summary"]')?.textContent).toContain('2 complex component(s)');
            expect(container.querySelector('[data-testid="opendde-backbone-entity-legend"]')?.textContent).toContain('Imported protein');

            // Clear imported entities
            const clearBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Clear imported entities')!;
            await domAct(async () => {
                clearBtn.click();
            });
            expect(latestValue.complex_components).toBeUndefined();
            expect(latestValue.covalent_bonds).toBeUndefined();
        } finally {
            api.defaults.adapter = previousAdapter;
            globalThis.fetch = originalFetch;
        }
    });
});

describe('R19: NativeSetting string_list and object/JSON parameter safety', () => {
    it('edits string_list parameters safely as string arrays', async () => {
        const param: NativeBinderParameter = { name: 'opendde_tfg_rigid', label: 'TFG rigid overrides', type: 'string_list', default: [] };
        let current: Record<string, UntypedApiValue> = { opendde_tfg_rigid: ['A'] };

        function Harness() {
            const [vals, setVals] = useState<Record<string, UntypedApiValue>>(current);
            return (
                <NativeSetting
                    parameter={param}
                    values={vals}
                    onPatch={(patch) => {
                        const next = { ...vals, ...patch };
                        current = next;
                        setVals(next);
                    }}
                    chains={[]}
                />
            );
        }

        const { container, render } = mountDom(<Harness />);
        await render();
        expect(container.querySelector('[data-native-string-list="true"]')).not.toBeNull();

        const addBtn = Array.from(container.querySelectorAll('button')).find((b) => (b.textContent ?? '').includes('Add tfg rigid overrides'))!;
        await domAct(async () => {
            addBtn.click();
        });
        expect(current.opendde_tfg_rigid).toEqual(['A', '']);

        const item2 = container.querySelector('input[aria-label="opendde_tfg_rigid 2"]') as HTMLInputElement;
        await setControlValue(item2, 'B');
        expect(current.opendde_tfg_rigid).toEqual(['A', 'B']);

        const remove1 = container.querySelector('button[aria-label="Remove opendde_tfg_rigid 1"]') as HTMLButtonElement;
        await domAct(async () => {
            remove1.click();
        });
        expect(current.opendde_tfg_rigid).toEqual(['B']);
    });

    it('preserves object/JSON parameter values without wiping on invalid JSON input', async () => {
        const param: NativeBinderParameter = { name: 'distance_constraint', label: 'Distance constraint', type: 'object' };
        const initialObj = { site: [{ source: [{ entity: 1 }], site: [{ entity: 2, positions: [12] }], max_distance: 8 }] };
        let current: Record<string, UntypedApiValue> = { distance_constraint: initialObj };
        const patchHistory: Array<Record<string, UntypedApiValue>> = [];

        function Harness() {
            const [vals, setVals] = useState<Record<string, UntypedApiValue>>(current);
            return (
                <NativeSetting
                    parameter={param}
                    values={vals}
                    onPatch={(patch) => {
                        patchHistory.push(patch);
                        const next = { ...vals, ...patch };
                        current = next;
                        setVals(next);
                    }}
                    chains={[]}
                />
            );
        }

        const { container, render } = mountDom(<Harness />);
        await render();
        const editor = container.querySelector('[data-native-json-editor="distance_constraint"]');
        expect(editor).not.toBeNull();
        const textarea = container.querySelector('textarea[aria-label="distance_constraint"]') as HTMLTextAreaElement;
        expect(textarea).not.toBeNull();
        expect(JSON.parse(textarea.value)).toEqual(initialObj);

        // Invalid JSON shows parse error and preserves the previous object without calling onPatch
        await setControlValue(textarea, '{broken');
        expect(container.querySelector('[role="alert"]')?.textContent).toContain('Invalid JSON');
        expect(patchHistory.length).toBe(0);
        expect(current.distance_constraint).toEqual(initialObj);

        // Non-object JSON array rejected for type=object without wiping
        await setControlValue(textarea, '[1, 2]');
        expect(container.querySelector('[role="alert"]')?.textContent).toContain('Expected a JSON object');
        expect(patchHistory.length).toBe(0);
        expect(current.distance_constraint).toEqual(initialObj);

        // Valid JSON object updates value cleanly
        const updatedObj = { pair: [{ left: [{ entity: 1 }], right: [{ entity: 2 }], max_distance: 6 }] };
        await setControlValue(textarea, JSON.stringify(updatedObj));
        expect(container.querySelector('[role="alert"]')).toBeNull();
        expect(current.distance_constraint).toEqual(updatedObj);
    });
});

describe('R16b/c + R17: OpenDDEBinderConstraintEditor in initial/selected rounds and Frustratometer placeholder removal', () => {
    it('keeps constraint for opendde in invocationSettingsFields while still stripping constraint for non-OpenDDE models', () => {
        const openddeFields = invocationSettingsFields(OPENDDE_CATALOG as Parameters<typeof invocationSettingsFields>[0], 'complex');
        const openddeNames = openddeFields.map((f) => f.name);
        expect(openddeNames).toContain('distance_constraint');
        expect(openddeNames).toContain('constraint');
        expect(openddeNames).toContain('covalent_bonds');

        for (const otherId of ['protenix', 'boltz2', 'esmfold2']) {
            const otherFields = invocationSettingsFields({
                id: otherId,
                params: [
                    { name: 'constraint', type: 'object' },
                    { name: 'seed', type: 'integer', default: 42 },
                ],
                modes: [{ id: 'complex', parameter_schema: { type: 'object', properties: { constraint: { type: 'object' } } } }],
            } as Parameters<typeof invocationSettingsFields>[0], 'complex');
            expect(otherFields.map((f) => f.name)).not.toContain('constraint');
            expect(otherFields.map((f) => f.name)).toContain('seed');
        }
    });

    it('keeps opendde blind by default in binderRound, forces opendde_use_template off, preserves opt-in guidance, and clears on reset', () => {
        expect(blindFixedParameters.has('opendde_use_template')).toBe(true);
        expect(blindFixedParameters.has('opendde_use_tfg_guidance')).toBe(false);

        const initial = hydrateBinderRound({
            binder_round: {
                schema_version: 1,
                enabled: true,
                binder_chains: [],
                target_chains: [],
                sequence_design: { model_id: 'fampnn', params: {} },
                prediction: { model_id: 'opendde', params: { opendde_use_template: true, opendde_n_sample: 4 } },
            },
        });
        const predStage = initial.binder_round.schema_version === 1 ? initial.binder_round.prediction : initial.binder_round.prediction[0];
        expect(predStage.params.opendde_use_template).toBe(false);
        expect(predStage.params.distance_constraint).toBeUndefined();
        expect(predStage.params.constraint).toBeUndefined();

        const guided = changeRoundStage(initial, 'prediction', 'opendde', {
            distance_constraint: { site: [{ source: [{ entity: 1 }], site: [{ entity: 2, positions: [10] }], max_distance: 8 }] },
            opendde_use_tfg_guidance: true,
            opendde_tfg_rigid: ['A'],
        });
        const guidedPred = guided.binder_round.schema_version === 1 ? guided.binder_round.prediction : guided.binder_round.prediction[0];
        expect(guidedPred.params.distance_constraint).toBeTruthy();
        expect(guidedPred.params.opendde_use_tfg_guidance).toBe(true);
        expect(guidedPred.params.opendde_tfg_rigid).toEqual(['A']);

        const reset = changeRoundStage(guided, 'prediction', 'opendde', {
            distance_constraint: undefined,
            constraint: undefined,
            opendde_use_tfg_guidance: false,
            opendde_tfg_rigid: [],
        });
        const resetPred = reset.binder_round.schema_version === 1 ? reset.binder_round.prediction : reset.binder_round.prediction[0];
        expect(Object.hasOwn(resetPred.params, 'distance_constraint')).toBe(false);
        expect(Object.hasOwn(resetPred.params, 'constraint')).toBe(false);
        expect(Object.hasOwn(reset.binder_round_drafts.opendde, 'distance_constraint')).toBe(false);
        expect(roundStageParams('opendde', { distance_constraint: undefined, opendde_use_template: true })).toEqual({ opendde_use_template: false });
    });

    it('mounts OpenDDEBinderConstraintEditor in BinderRoundSettings with blind default, opt-in hotspots, TF32 advisory, and reset to blind', async () => {
        const previousAdapter = api.defaults.adapter;
        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            if (url === '/api/models/opendde') return okAxios(OPENDDE_CATALOG, config);
            if (url === '/api/models/fampnn') return okAxios({ id: 'fampnn', params: [{ name: 'seqs_per_design', type: 'integer', default: 4 }] }, config);
            return okAxios({ id: 'generic', params: [] }, config);
        }) as AxiosAdapter;

        let latestValues: Record<string, UntypedApiValue> = {
            selected_residues: ['A:45', 'A:48'],
            binder_round: {
                schema_version: 1,
                enabled: true,
                binder_chains: [],
                target_chains: [],
                sequence_design: { model_id: 'fampnn', params: {} },
                prediction: { model_id: 'opendde', params: { opendde_checkpoint: 'opendde_v2', opendde_enable_tf32: true } },
            },
            binder_round_drafts: {},
        };

        function Harness() {
            const [vals, setVals] = useState<Record<string, UntypedApiValue>>(latestValues);
            return (
                <QueryClientProvider client={makeQueryClient()}>
                    <BinderRoundSettings
                        values={vals}
                        onChange={(draft) => {
                            const next = { ...vals, ...draft };
                            latestValues = next;
                            setVals(next);
                        }}
                    />
                </QueryClientProvider>
            );
        }

        try {
            const { container, render } = mountDom(<Harness />);
            await render();
            await flush();

            const editor = container.querySelector('[data-opendde-binder-constraint-editor="true"]');
            expect(editor).not.toBeNull();
            expect(editor?.getAttribute('data-opendde-conditioning')).toBe('blind');
            expect(container.querySelector('[data-native-setting="distance_constraint"]')).toBeNull();
            expect(container.querySelector('[data-native-setting="constraint"]')).toBeNull();
            expect(container.querySelector('[data-round-fixed="opendde_use_template"]')).not.toBeNull();

            // Apply selected hotspots to site distance constraint -> epitope_guided
            const hotspotSiteBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Use hotspots for site constraint')!;
            await domAct(async () => {
                hotspotSiteBtn.click();
            });
            expect(container.querySelector('[data-opendde-binder-constraint-editor="true"]')?.getAttribute('data-opendde-conditioning')).toBe('epitope_guided');

            // Apply selected hotspots to TFG epitope -> TF32 advisory displays
            const hotspotTfgBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Use hotspots for TFG epitope')!;
            await domAct(async () => {
                hotspotTfgBtn.click();
            });
            expect(container.querySelector('[data-opendde-tf32-advisory="true"]')).not.toBeNull();

            // Reset to blind clears constraints
            const resetBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Reset to blind')!;
            await domAct(async () => {
                resetBtn.click();
            });
            expect(container.querySelector('[data-opendde-binder-constraint-editor="true"]')?.getAttribute('data-opendde-conditioning')).toBe('blind');
            const roundPred = (latestValues.binder_round as { prediction: { params: Record<string, unknown> } }).prediction.params;
            expect(roundPred.distance_constraint).toBeUndefined();
            expect(roundPred.constraint).toBeUndefined();
        } finally {
            api.defaults.adapter = previousAdapter;
        }
    });

    it('mounts OpenDDEBinderConstraintEditor in InitialInvocationSettings and BinderInvocationPlan and removes Frustratometer Slot ready placeholder', async () => {
        const previousAdapter = api.defaults.adapter;
        api.defaults.adapter = (async (config) => {
            if (String(config.url ?? '') === '/api/models/opendde') return okAxios(OPENDDE_CATALOG, config);
            return okAxios({ id: 'generic', params: [] }, config);
        }) as AxiosAdapter;

        const initialDraft: InitialInvocationDraft = {
            enabled: true,
            stages: [
                {
                    enabled: true,
                    drafts: {},
                    stage: {
                        id: 'stage-pred-1',
                        kind: 'prediction',
                        input: { selected: true, scope: 'binder' },
                        models: [newInvocation('opendde', { opendde_checkpoint: 'opendde_v2', opendde_enable_tf32: true })],
                    },
                },
            ],
        };
        let latestDraft = initialDraft;

        function Harness() {
            const [draft, setDraft] = useState<InitialInvocationDraft>(initialDraft);
            return (
                <QueryClientProvider client={makeQueryClient()}>
                    <InitialInvocationSettings
                        draft={draft}
                        selectedHotspots={['A:12', 'A:15']}
                        onChange={(next) => {
                            latestDraft = next;
                            setDraft(next);
                        }}
                    />
                </QueryClientProvider>
            );
        }

        try {
            const { container, render } = mountDom(<Harness />);
            await render();
            await flush();

            // R17: No Frustratometer placeholder card or Slot ready copy anywhere
            expect(container.querySelector('[data-post-refold-slot="pytorch-frustratometer"]')).toBeNull();
            expect(container.textContent).not.toContain('Slot ready');
            expect(container.textContent).not.toContain('Frustratometer slot ready');
            expect(container.textContent).not.toContain('PyTorch Frustratometer');

            // R16b: OpenDDEBinderConstraintEditor mounted in OpenDDE prediction call Settings without raw duplicate fields
            const editor = container.querySelector('[data-opendde-binder-constraint-editor="true"]');
            expect(editor).not.toBeNull();
            expect(editor?.getAttribute('data-opendde-conditioning')).toBe('blind');
            expect(container.querySelector('[data-operation-field="distance_constraint"]')).toBeNull();
            expect(container.querySelector('[data-operation-field="constraint"]')).toBeNull();

            const hotspotSiteBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Use hotspots for site constraint')!;
            await domAct(async () => {
                hotspotSiteBtn.click();
            });
            expect(container.querySelector('[data-opendde-binder-constraint-editor="true"]')?.getAttribute('data-opendde-conditioning')).toBe('epitope_guided');
            const predCall = latestDraft.stages[0].stage.kind === 'prediction' ? latestDraft.stages[0].stage.models[0] : undefined;
            expect((predCall?.params.distance_constraint as { site?: Array<{ site?: Array<{ positions?: number[] }> }> })?.site?.[0]?.site?.[0]?.positions).toEqual([12, 15]);

            const resetBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Reset to blind')!;
            await domAct(async () => {
                resetBtn.click();
            });
            expect(container.querySelector('[data-opendde-binder-constraint-editor="true"]')?.getAttribute('data-opendde-conditioning')).toBe('blind');
            const resetCall = latestDraft.stages[0].stage.kind === 'prediction' ? latestDraft.stages[0].stage.models[0] : undefined;
            expect(resetCall?.params.distance_constraint).toBeUndefined();
        } finally {
            api.defaults.adapter = previousAdapter;
        }
    });

    it('routes opendde in BinderNextRound to predict_opendde with OpenDDE v2 label and mounts OpenDDEBinderConstraintEditor in BinderOperationEditor', async () => {
        const previousAdapter = api.defaults.adapter;
        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            if (url === '/api/models/opendde') return okAxios(OPENDDE_CATALOG, config);
            if (url.includes('/api/binder-continuation/') && url.endsWith('/round')) {
                return okAxios({
                    selected_rounds: [
                        {
                            round_id: 'r-opendde-1',
                            root_job_id: 'job-1',
                            state: 'completed',
                            steps: [
                                { step_id: 'step-1', model_id: 'opendde', state: 'completed', job_id: 'child-opendde-1', outputs: [] },
                            ],
                        },
                    ],
                }, config);
            }
            if (url.includes('/api/execution-targets')) return okAxios([], config);
            if (url.includes('/api/designs/')) return okAxios({ id: 'design-1', job_id: 'job-1' }, config);
            if (url.includes('/api/binder-continuation/') && url.includes('/selection-context')) return okAxios({ candidate_documents: {} }, config);
            return okAxios({}, config);
        }) as AxiosAdapter;

        const receivedOperations: string[] = [];
        try {
            // 1. BinderNextRound labels returned opendde step as OpenDDE v2 and routes opendde calls to predict_opendde editor
            const { container: nextContainer, render: renderNext } = mountDom(
                <QueryClientProvider client={makeQueryClient()}>
                    <BinderNextRound
                        sourceJobId="job-1"
                        selectedDesignIds={['design-1']}
                        onOpenJob={() => undefined}
                        renderEditor={(editorProps) => {
                            receivedOperations.push(editorProps.operation);
                            return <div data-testid="captured-opendde-editor">{editorProps.operation}</div>;
                        }}
                    />
                </QueryClientProvider>,
            );
            await renderNext();
            await flush();

            expect(nextContainer.textContent).toContain('OpenDDE v2 · completed');
            const openComposerBtn = Array.from(nextContainer.querySelectorAll('button')).find((b) => (b.textContent ?? '').includes('Next round'))!;
            await domAct(async () => {
                openComposerBtn.click();
            });
            const addPredBtn = Array.from(nextContainer.querySelectorAll('button')).find((b) => b.textContent === 'Add Blind prediction')!;
            await domAct(async () => {
                addPredBtn.click();
            });
            const addOpenDDEBtn = Array.from(nextContainer.querySelectorAll('button')).find((b) => b.textContent === 'Add OpenDDE v2')!;
            await domAct(async () => {
                addOpenDDEBtn.click();
            });
            const configureBtn = Array.from(nextContainer.querySelectorAll('button')).find((b) => (b.textContent ?? '').includes('Configure OpenDDE v2 settings'))!;
            expect(configureBtn).toBeTruthy();
            await domAct(async () => {
                configureBtn.click();
            });
            expect(receivedOperations).toContain('predict_opendde');
            expect(nextContainer.querySelector('[data-testid="captured-opendde-editor"]')?.textContent).toBe('predict_opendde');

            // 2. Mounted BinderOperationEditor for predict_opendde renders OpenDDEBinderConstraintEditor with blind default, opt-in guidance, and Reset to blind
            let latestParams: Record<string, UntypedApiValue> = { opendde_checkpoint: 'opendde_v2', opendde_enable_tf32: true };
            function OpHarness() {
                const [params, setParams] = useState<Record<string, UntypedApiValue>>(latestParams);
                return (
                    <QueryClientProvider client={makeQueryClient()}>
                        <BinderOperationEditor
                            sourceJobId="job-1"
                            selectedDesignIds={['design-1']}
                            onOpenJob={() => undefined}
                            editor={{
                                operation: 'predict_opendde',
                                mode: 'complex',
                                params,
                                onChange: (next) => {
                                    latestParams = next;
                                    setParams(next);
                                },
                            }}
                        />
                    </QueryClientProvider>
                );
            }
            const { container: opContainer, render: renderOp } = mountDom(<OpHarness />);
            await renderOp();
            await flush();

            const editorNode = opContainer.querySelector('[data-opendde-binder-constraint-editor="true"]');
            expect(editorNode).not.toBeNull();
            expect(editorNode?.getAttribute('data-opendde-conditioning')).toBe('blind');
            expect(opContainer.querySelector('[data-operation-field="distance_constraint"]')).toBeNull();
            expect(opContainer.querySelector('[data-operation-field="constraint"]')).toBeNull();

            // Enable TFG guidance inside OpenDDEBinderConstraintEditor -> epitope_guided + TF32 advisory
            const tfgToggle = opContainer.querySelector('input[aria-label="OpenDDE enable TFG guidance"]') as HTMLInputElement;
            expect(tfgToggle).not.toBeNull();
            await domAct(async () => {
                tfgToggle.click();
            });
            expect(opContainer.querySelector('[data-opendde-binder-constraint-editor="true"]')?.getAttribute('data-opendde-conditioning')).toBe('epitope_guided');
            expect(opContainer.querySelector('[data-opendde-tf32-advisory="true"]')).not.toBeNull();
            expect(latestParams.opendde_use_tfg_guidance).toBe(true);

            // Reset to blind
            const resetBtn = Array.from(opContainer.querySelectorAll('button')).find((b) => b.textContent === 'Reset to blind')!;
            await domAct(async () => {
                resetBtn.click();
            });
            expect(opContainer.querySelector('[data-opendde-binder-constraint-editor="true"]')?.getAttribute('data-opendde-conditioning')).toBe('blind');
            expect(latestParams.opendde_use_tfg_guidance).toBe(false);
            expect(latestParams.distance_constraint).toBeUndefined();
            expect(latestParams.constraint).toBeUndefined();
        } finally {
            api.defaults.adapter = previousAdapter;
        }
    });

    it('resolves multi-chain target entities, 1-based sequence positions, and movable_chains after merging target chains in OpenDDEStructureInspector', async () => {
        const MULTI_CHAIN_PDB = [
            'ATOM      1  CA  ALA A  10      11.104  13.207  10.000  1.00 20.00           C',
            'ATOM      2  CA  GLY A  11      14.800  13.207  10.000  1.00 20.00           C',
            'ATOM      3  CA  VAL B  25      21.104  23.207  12.000  1.00 20.00           C',
            'ATOM      4  CA  SER B  26      24.800  23.207  12.000  1.00 20.00           C',
            'END',
        ].join(String.fromCharCode(10));
        const previousFetch = globalThis.fetch;
        globalThis.fetch = vi.fn(async () => new Response(MULTI_CHAIN_PDB, { status: 200 })) as unknown as typeof fetch;

        let latestValue: Record<string, unknown> = {
            opendde_design_task: 'binder_design',
            opendde_target_structure_path: 'inputs/target_ab.pdb',
            opendde_target_lengths: '70',
        };
        function MultiChainHarness() {
            const [val, setVal] = useState<Record<string, unknown>>(latestValue);
            return (
                <QueryClientProvider client={makeQueryClient()}>
                    <OpenDDEBackboneDesignControls
                        value={val}
                        onChange={(next) => {
                            latestValue = next;
                            setVal(next);
                        }}
                    />
                </QueryClientProvider>
            );
        }
        try {
            const { container, render } = mountDom(<MultiChainHarness />);
            await render();
            await flush();

            const clickA10 = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Mock click A:10')!;
            const clickB25 = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Mock click B:25')!;
            await domAct(async () => {
                clickA10.click();
                clickB25.click();
            });

            const addDistBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Add selected residues to distance constraint')!;
            const addTfgBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Add selected residues to TFG epitope')!;
            await domAct(async () => {
                addDistBtn.click();
            });
            await domAct(async () => {
                addTfgBtn.click();
            });

            expect(latestValue.opendde_target_chains).toBe('A,B');
            const dist = latestValue.distance_constraint as { site?: Array<{ source?: Array<{ entity?: number }>; site?: Array<{ entity?: number; positions?: number[] }> }> };
            expect(dist?.site?.[0]?.source).toEqual([{ entity: 3 }]);
            expect(dist?.site?.[0]?.site).toEqual([
                { entity: 1, positions: [1] },
                { entity: 2, positions: [1] },
            ]);
            const tfg = latestValue.constraint as { movable_chains?: string[]; epitope?: { residues?: Array<{ entity?: number; copy?: number; position?: number }> } };
            expect(tfg?.movable_chains).toEqual(['C']);
            expect(tfg?.epitope?.residues).toEqual([
                { entity: 1, copy: 1, position: 1 },
                { entity: 2, copy: 1, position: 1 },
            ]);
        } finally {
            globalThis.fetch = previousFetch;
        }
    });
});
