import { useState } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, type Job } from '../../lib/api';
import { MODEL_DISPLAY_NAMES, STAGE_DISPLAY_NAMES } from '../../constants/displayNames';
import { ExecutionTargetPicker } from '../ExecutionTargetPicker';
import { MODEL_DOCUMENTATION_LINKS } from '../modelDocumentationRegistry';
import { WORKFLOW_MODEL_INVENTORY } from '../workflowModelInventory';
import { OpenDDEChemistryControls } from '../OpenDDEChemistryControls';
import {
    DEFAULT_OPENDDE_SETTINGS,
    OPENDDE_V2_CHECKPOINTS,
    OPENDDE_WEIGHTS_LICENSE,
    buildOpenDDEParams,
    hydrateOpenDDESettings,
    isAllowedOpenDDECheckpoint,
    openddeChemistryErrors,
    openddeSettingsErrors,
    parseTfgParatopeWindows,
    remapOpenDDEEndpoints,
    serializeOpenDDEDistanceConstraint,
    serializeOpenDDETfgConstraint,
    toOpenDDESequenceEntries,
    type OpenDDEBond,
    type OpenDDEComponent,
    type OpenDDEDistanceConstraint,
    type OpenDDESettings,
    type OpenDDETfgConstraint,
} from '../openddeChemistry';
import { isStandaloneStructurePrediction } from '../StructurePredictionResults';
import { StructurePredictionTemplate } from '../StructurePredictionTemplate';
import {
    getStructurePredictorOptions,
    resolveStructurePredictorSelection,
    resolveStructureSubmitTarget,
    resolveStructureLaunchConfig,
} from '../structurePredictionUiState';
import {
    buildStructureReorchestrateOverrides,
    canChangeStructureExecutionTarget,
    deriveStructureReorchestrateSettings,
} from '../dashboard/reorchestrateStructureSettings';

vi.mock('../MolstarViewer', () => ({ default: () => null }));
vi.mock('../EpitopeMolstarViewer', () => ({ default: () => null }));
vi.mock('../dashboard/IndependentProvisionPanel', () => ({ WorkflowProvisionPanel: () => null }));
vi.mock('../ModelIntegrationControl', () => ({
    ModelIntegrationControl: () => null,
    useModelIntegrationConfig: () => ({ data: { workflows: { structure_prediction: { default_enabled: false } } } }),
}));
vi.mock('../../lib/useSystemStatus', () => ({
    useSystemStatus: () => ({ data: { data: { gpus: [] } }, dataUpdatedAt: Date.now(), isError: false, isLoading: false }),
}));

const text = (node: ReactTestInstance): string =>
    node.children.map((child) => (typeof child === 'string' ? child : text(child))).join('');

let renderer: ReactTestRenderer | null = null;
let client: QueryClient | null = null;
let posts: Array<Record<string, any>> = [];
let drafts: Array<Record<string, any>> = [];
let templates: Array<Record<string, any>> = [];
const oldAdapter = api.defaults.adapter;

function installMockAdapter() {
    posts = [];
    api.defaults.adapter = async (config) => {
        if (config.method === 'post' && config.url !== '/api/msa/provider-cache/inspect') {
            posts.push(JSON.parse(config.data));
            throw new Error('Captured offline, no launch');
        }
        const data =
            config.url === '/api/execution-targets' || config.url === '/api/templates' || config.url === '/api/models'
                ? []
                : config.url === '/api/models/boltz2'
                    ? { params: [] }
                    : config.url === '/api/models/opendde'
                        ? { id: 'opendde', modes: [{ id: 'complex', parameter_schema: { schema_name: 'opendde_native_input', schema_version: '2.0' } }] }
                        : { providers: {}, state: 'ready' };
        return { data, status: 200, statusText: 'OK', headers: {}, config };
    };
}

async function unmountAll() {
    if (renderer) {
        await act(async () => {
            renderer!.unmount();
        });
        renderer = null;
    }
    if (client) {
        client.clear();
        client = null;
    }
}

afterEach(async () => {
    await unmountAll();
    api.defaults.adapter = oldAdapter;
    vi.restoreAllMocks();
});

describe('openddeChemistry contract and serializers (v2-only)', () => {
    it('enforces v2-only checkpoints and rejects v1 identifiers', () => {
        expect(OPENDDE_V2_CHECKPOINTS).toEqual(['opendde_v2', 'opendde_v2_co']);
        expect(isAllowedOpenDDECheckpoint('opendde_v2')).toBe(true);
        expect(isAllowedOpenDDECheckpoint('opendde_v2_co')).toBe(true);
        expect(isAllowedOpenDDECheckpoint('opendde_v1')).toBe(false);
        expect(isAllowedOpenDDECheckpoint('opendde')).toBe(false);
        expect(isAllowedOpenDDECheckpoint('opendde_abag')).toBe(false);

        const hydrated = hydrateOpenDDESettings({ opendde_checkpoint: 'opendde_v1' });
        expect(hydrated.opendde_checkpoint).toBe('opendde_v2');

        const invalidErrors = openddeSettingsErrors({
            ...DEFAULT_OPENDDE_SETTINGS,
            opendde_checkpoint: 'opendde_v1' as unknown as OpenDDESettings['opendde_checkpoint'],
        });
        expect(invalidErrors.some((e) => e.includes('v2 checkpoints only'))).toBe(true);

        const invalidSelection = resolveStructurePredictorSelection('predict', 'opendde_v1');
        expect(invalidSelection.valid).toBe(false);
        expect(invalidSelection.error).toContain('Unknown saved predictor opendde_v1');
    });

    it('validates cp_size/kernel_mode interaction, numeric bounds, and --tfg_rigid KEY=VALUE tokens', () => {
        expect(openddeSettingsErrors(DEFAULT_OPENDDE_SETTINGS)).toEqual([]);

        const cpKernelErrors = openddeSettingsErrors({
            ...DEFAULT_OPENDDE_SETTINGS,
            opendde_cp_size: 2,
            opendde_kernel_mode: '0',
        });
        expect(cpKernelErrors.some((e) => e.includes('cp_size > 1'))).toBe(true);

        expect(openddeSettingsErrors({
            ...DEFAULT_OPENDDE_SETTINGS,
            opendde_cp_size: 2,
            opendde_kernel_mode: '1',
        })).toEqual([]);

        const rigidErrors = openddeSettingsErrors({
            ...DEFAULT_OPENDDE_SETTINGS,
            opendde_tfg_rigid: ['bad_token', '=missing_key', 'missing_val='],
        });
        expect(rigidErrors).toHaveLength(3);

        const rangeErrors = openddeSettingsErrors({
            ...DEFAULT_OPENDDE_SETTINGS,
            opendde_seeds: 'abc',
            opendde_n_sample: 0,
            opendde_n_step: 1001,
            opendde_n_cycle: 25,
            opendde_cp_size: 9,
        });
        expect(rangeErrors.length).toBeGreaterThanOrEqual(5);
    });

    it('serializes all-atom molecular entities into OpenDDE sequences entries', () => {
        const components: OpenDDEComponent[] = [
            {
                id: 'A',
                type: 'protein',
                sequence: 'MKTLL',
                count: 2,
                copy_ids: ['A1', 'A2'],
                modifications: [{ ptmPosition: 2, ptmType: 'CCD_SEP' }],
                unpairedMsaPath: 'inputs/a.a3m',
            },
            {
                id: 'D',
                type: 'dna',
                sequence: 'ACGT',
                modifications: [{ basePosition: 2, modificationType: 'CCD_5CM' }],
            },
            {
                id: 'R',
                type: 'rna',
                sequence: 'AUGC',
                modifications: [{ basePosition: 3, modificationType: 'CCD_PSU' }],
            },
            { id: 'L1', type: 'ligand', smiles: 'CCO' },
            { id: 'L2', type: 'ligand', ccd: ['NAG', 'BMA'] },
            { id: 'L3', type: 'ligand', ligand_file: 'inputs/lig.sdf' },
            { id: 'I1', type: 'ion', ion: 'ZN', count: 2 },
        ];
        const entries = toOpenDDESequenceEntries(components);
        expect(entries).toHaveLength(7);
        expect(entries[0]).toEqual({
            proteinChain: {
                sequence: 'MKTLL',
                count: 2,
                id: ['A1', 'A2'],
                modifications: [{ ptmPosition: 2, ptmType: 'CCD_SEP' }],
                unpairedMsaPath: 'inputs/a.a3m',
            },
        });
        expect(entries[1]).toEqual({
            dnaSequence: {
                sequence: 'ACGT',
                count: 1,
                id: ['D'],
                modifications: [{ basePosition: 2, modificationType: 'CCD_5CM' }],
            },
        });
        expect(entries[2]).toEqual({
            rnaSequence: {
                sequence: 'AUGC',
                count: 1,
                id: ['R'],
                modifications: [{ basePosition: 3, modificationType: 'CCD_PSU' }],
            },
        });
        expect(entries[3]).toEqual({ ligand: { ligand: 'CCO', count: 1, id: ['L1'] } });
        expect(entries[4]).toEqual({ ligand: { ligand: 'CCD_NAG_BMA', count: 1, id: ['L2'] } });
        expect(entries[5]).toEqual({ ligand: { ligand: 'FILE_inputs/lig.sdf', count: 1, id: ['L3'] } });
        expect(entries[6]).toEqual({ ion: { ion: 'ZN', count: 2, id: ['I1'] } });
    });

    it('validates and serializes distance_constraint (<= 32 A) and TFG constraint, and remaps endpoints on deletion', () => {
        const distanceConstraint: OpenDDEDistanceConstraint = {
            site: [{
                source: [{ entity: 2, copy: 1, positions: [10, 12] }],
                site: [{ entity: 1, copy: 1, positions: [69, 72] }],
                max_distance: 10.5,
            }],
            pair: [{
                left: [{ entity: 1, positions: [5] }],
                right: [{ entity: 3 }],
                min_distance: 4,
                max_distance: 12,
            }],
        };
        const tfgConstraint: OpenDDETfgConstraint = {
            movable_chains: ['H', 'L'],
            contact: [{
                entity1: 2, copy1: 1, position1: 30, atom1: 'CA',
                entity2: 1, copy2: 1, position2: 69, atom2: 'CA',
                min_distance: 3.5, max_distance: 8,
            }],
            epitope: {
                residues: [{ entity: 1, copy: 1, position: 69, residue: 'LYS' }],
                paratope: { windows: parseTfgParatopeWindows('H:95-108, L:89-97') },
                min_fraction: 0.6,
            },
        };
        const bonds: OpenDDEBond[] = [{ left_entity: 1, right_entity: 3, left_position: 10, right_position: 1, left_atom: 'SG', right_atom: 'C1' }];

        expect(openddeChemistryErrors(['A', 'H', 'L1'], bonds, distanceConstraint, tfgConstraint)).toEqual([]);
        expect(serializeOpenDDEDistanceConstraint(distanceConstraint)).toEqual(distanceConstraint);
        expect(serializeOpenDDETfgConstraint(tfgConstraint)).toEqual({
            movable_chains: ['H', 'L'],
            contact: tfgConstraint.contact,
            epitope: {
                residues: [{ entity: 1, copy: 1, position: 69, residue: 'LYS' }],
                paratope: { windows: { H: [[95, 108]], L: [[89, 97]] } },
                min_fraction: 0.6,
            },
        });

        // Exceeding 32 A max distance and min > max must fail validation
        const badDistErrors = openddeChemistryErrors(['A', 'H', 'L1'], bonds, {
            site: [{ source: [{ entity: 2 }], site: [{ entity: 1 }], max_distance: 40 }],
            pair: [{ left: [{ entity: 1 }], right: [{ entity: 2 }], min_distance: 15, max_distance: 10 }],
        }, {
            epitope: { residues: [{ entity: 1, position: 5 }], min_fraction: 1.5 },
        });
        expect(badDistErrors.some((e) => e.includes('32'))).toBe(true);
        expect(badDistErrors.some((e) => e.includes('min_distance cannot exceed max_distance'))).toBe(true);
        expect(badDistErrors.some((e) => e.includes('min_fraction'))).toBe(true);

        // Deleting middle entity (H) remaps entity 3 -> 2 and invalidates entity 2 -> 0
        const remapped = remapOpenDDEEndpoints(['k1', 'k2', 'k3'], ['k1', 'k3'], bonds, distanceConstraint, tfgConstraint);
        expect(remapped.bonds?.[0].right_entity).toBe(2);
        expect(remapped.distanceConstraint?.pair?.[0].right[0].entity).toBe(2);
        expect(remapped.distanceConstraint?.site?.[0].source[0].entity).toBe(0);
        expect(remapped.tfgConstraint?.contact?.[0].entity1).toBe(0);
        const postDeleteErrors = openddeChemistryErrors(['A', 'L1'], remapped.bonds, remapped.distanceConstraint, remapped.tfgConstraint);
        expect(postDeleteErrors.some((e) => e.includes('unresolved entity endpoint'))).toBe(true);
    });
});

describe('OpenDDEChemistryControls mounted component', () => {
    function Harness({ onSnapshot }: { onSnapshot: (snap: { settings: OpenDDESettings; bonds?: OpenDDEBond[]; distance?: OpenDDEDistanceConstraint; tfg?: OpenDDETfgConstraint }) => void }) {
        const [settings, setSettings] = useState<OpenDDESettings>(DEFAULT_OPENDDE_SETTINGS);
        const [components, setComponents] = useState<OpenDDEComponent[]>([
            { id: 'A', type: 'protein', sequence: 'MKTLL', count: 1 },
            { id: 'B', type: 'ligand', smiles: 'CCO', count: 1 },
        ]);
        const [bonds, setBonds] = useState<OpenDDEBond[] | undefined>(undefined);
        const [distance, setDistance] = useState<OpenDDEDistanceConstraint | undefined>(undefined);
        const [tfg, setTfg] = useState<OpenDDETfgConstraint | undefined>(undefined);

        onSnapshot({ settings, bonds, distance, tfg });
        return (
            <OpenDDEChemistryControls
                settings={settings}
                onSettingsChange={setSettings}
                components={components}
                onComponentChange={(key, patch) =>
                    setComponents((prev) => prev.map((c) => (c.id === key ? { ...c, ...patch } : c)))
                }
                bonds={bonds}
                onBondsChange={setBonds}
                distanceConstraint={distance}
                onDistanceConstraintChange={setDistance}
                tfgConstraint={tfg}
                onTfgConstraintChange={setTfg}
            />
        );
    }

    it('renders strictly v2 checkpoints, collapses advanced panels by default, and edits all 21 settings + constraints', async () => {
        installMockAdapter();
        let latest: { settings: OpenDDESettings; bonds?: OpenDDEBond[]; distance?: OpenDDEDistanceConstraint; tfg?: OpenDDETfgConstraint } | null = null;
        client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        await act(async () => {
            renderer = create(
                <QueryClientProvider client={client!}>
                    <Harness onSnapshot={(s) => { latest = s; }} />
                </QueryClientProvider>,
            );
        });

        const root = renderer!.root;
        // 1. Checkpoints are strictly v2-only and zero v1 strings appear
        const ckptSelect = root.findByProps({ 'aria-label': 'OpenDDE v2 checkpoint' });
        const ckptValues = ckptSelect.findAllByType('option').map((opt) => opt.props.value);
        expect(ckptValues).toEqual(['opendde_v2', 'opendde_v2_co']);
        expect(text(root).toLowerCase()).not.toContain('opendde_v1');
        expect(text(root)).toContain(OPENDDE_WEIGHTS_LICENSE);

        // 2. All collapsible <details> sections are collapsed by default
        const detailsNodes = root.findAllByType('details');
        expect(detailsNodes.length).toBeGreaterThanOrEqual(4);
        for (const node of detailsNodes) {
            expect(Boolean(node.props.open)).toBe(false);
        }

        // 3. Edit all 21 native settings
        const setValue = async (ariaLabel: string, value: string) => {
            await act(async () => {
                root.findByProps({ 'aria-label': ariaLabel }).props.onChange({ target: { value } });
            });
        };
        const setChecked = async (ariaLabel: string, checked: boolean) => {
            await act(async () => {
                root.findByProps({ 'aria-label': ariaLabel }).props.onChange({ target: { checked } });
            });
        };
        const clickButton = async (label: string) => {
            await act(async () => {
                const btn = root.findAllByType('button').find((b) => text(b).trim() === label);
                expect(btn, `button ${label}`).toBeTruthy();
                btn!.props.onClick();
            });
        };

        await setValue('OpenDDE v2 checkpoint', 'opendde_v2_co');
        await setValue('OpenDDE precision', 'fp32');
        await setValue('OpenDDE Use MSA', 'false');
        await setValue('OpenDDE MSA backend', 'neurosnap_api');
        await setValue('OpenDDE seeds', '7, 42');
        await setValue('OpenDDE samples per seed', '8');
        await setValue('OpenDDE diffusion steps', '150');
        await setValue('OpenDDE recycling cycles', '12');
        await setValue('OpenDDE context-parallel GPU count', '2');
        await setValue('OpenDDE kernel mode', '1');
        await setValue('OpenDDE numeric mode', 'compat');
        await setValue('OpenDDE triangle attention kernel', 'cuequivariance');
        await setValue('OpenDDE triangle multiplication kernel', 'torch');
        await setChecked('OpenDDE enable diffusion cache', false);
        await setChecked('OpenDDE enable kernel fusion', false);
        await setChecked('OpenDDE enable TF32', false);
        await setChecked('OpenDDE deterministic mode', true);
        await setChecked('OpenDDE low-memory kernel mode', true);
        await setChecked('OpenDDE emit atom confidence and PAE', false);
        await setChecked('OpenDDE enable TFG guidance', true);
        await clickButton('Add TFG rigid override');
        await setValue('OpenDDE TFG rigid override 1', 'contact=off');

        // 4. Add covalent bond, site + pair distance constraints, and TFG constraints
        await clickButton('Add OpenDDE covalent bond');
        await setValue('OpenDDE bond 1 left position', '2');
        await setValue('OpenDDE bond 1 left atom', 'SG');
        await setValue('OpenDDE bond 1 right position', '1');
        await setValue('OpenDDE bond 1 right atom', 'C1');

        await clickButton('Add site constraint');
        await setValue('OpenDDE site 1 site 1 positions', '1, 4');
        await setValue('OpenDDE site 1 max distance', '9.5');

        await clickButton('Add pair constraint');
        await setValue('OpenDDE pair 1 min distance', '3.5');
        await setValue('OpenDDE pair 1 max distance', '11');

        await setValue('OpenDDE TFG movable chains', 'A, B');
        await clickButton('Add TFG contact');
        await clickButton('Add TFG epitope');
        await setValue('OpenDDE TFG epitope paratope mode', 'windows');
        await setValue('OpenDDE TFG paratope windows', 'A:1-4');
        await setValue('OpenDDE TFG epitope min fraction', '0.75');

        const emitted = buildOpenDDEParams(latest!.settings, {
            bonds: latest!.bonds,
            distanceConstraint: latest!.distance,
            tfgConstraint: latest!.tfg,
        });

        expect(emitted).toMatchObject({
            opendde_checkpoint: 'opendde_v2_co',
            opendde_dtype: 'fp32',
            opendde_use_msa: false,
            opendde_msa_backend: 'neurosnap_api',
            opendde_seeds: '7, 42',
            opendde_n_sample: 8,
            opendde_n_step: 150,
            opendde_n_cycle: 12,
            opendde_cp_size: 2,
            opendde_kernel_mode: '1',
            opendde_numeric_mode: 'compat',
            opendde_triatt_kernel: 'cuequivariance',
            opendde_trimul_kernel: 'torch',
            opendde_enable_cache: false,
            opendde_enable_fusion: false,
            opendde_enable_tf32: false,
            opendde_deterministic: true,
            opendde_low_memory: true,
            opendde_need_atom_confidence: false,
            opendde_use_tfg_guidance: true,
            opendde_tfg_rigid: ['contact=off'],
        });
        expect(emitted.covalent_bonds).toHaveLength(1);
        expect((emitted.distance_constraint as OpenDDEDistanceConstraint).site?.[0].max_distance).toBe(9.5);
        expect((emitted.distance_constraint as OpenDDEDistanceConstraint).pair?.[0].min_distance).toBe(3.5);
        expect((emitted.constraint as OpenDDETfgConstraint).movable_chains).toEqual(['A', 'B']);
        expect((emitted.constraint as OpenDDETfgConstraint).epitope?.min_fraction).toBe(0.75);
        expect((emitted.constraint as OpenDDETfgConstraint).epitope?.paratope).toEqual({ windows: { A: [[1, 4]] } });
    });
});

describe('StructurePredictionTemplate OpenDDE v2 integration', () => {
    async function mountTemplate(initialValues?: Record<string, any>) {
        installMockAdapter();
        drafts = [];
        templates = [];
        client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
        await act(async () => {
            renderer = create(
                <MemoryRouter>
                    <QueryClientProvider client={client!}>
                        <StructurePredictionTemplate
                            onBack={() => {}}
                            initialValues={initialValues}
                            onDraftChange={(draft) => drafts.push(draft)}
                            onOpenTemplateManager={(ctx) => templates.push(ctx)}
                        />
                    </QueryClientProvider>
                </MemoryRouter>,
            );
        });
        await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 10));
        });
    }

    it('selects OpenDDE v2, emits clean model_id/params with zero Protenix/Boltz/ESMFold2 leakage, and wires MSA options', async () => {
        await mountTemplate({ sequence: 'MKTLLVFGAA', sequence_name: 'demo', run_frustratometer: false });
        const root = renderer!.root;

        const openddeButton = root.findAllByType('button').find((b) => text(b).includes('OpenDDE v2'));
        expect(openddeButton).toBeTruthy();
        await act(async () => {
            openddeButton!.props.onClick();
        });

        // MSA Quality Options visible when opendde_use_msa=true and opendde_msa_backend=auto
        expect(text(root)).toContain('MSA Quality Options');
        expect(text(root)).toContain('OpenDDE-v2 Community License');

        await act(async () => {
            root.findByProps({ 'aria-label': 'OpenDDE v2 checkpoint' }).props.onChange({ target: { value: 'opendde_v2_co' } });
        });
        await act(async () => {
            root.findByProps({ 'aria-label': 'OpenDDE MSA backend' }).props.onChange({ target: { value: 'neurosnap_api' } });
        });

        const previewReq = root.findByType(ExecutionTargetPicker).props.workflowRequest;
        expect(previewReq.model_id).toBe('opendde');
        expect(previewReq.mode).toBe('predict');
        expect(previewReq.params.pred_method).toBe('opendde');
        expect(previewReq.params.opendde_checkpoint).toBe('opendde_v2_co');
        expect(previewReq.params.opendde_msa_backend).toBe('neurosnap_api');
        expect(previewReq.params.msa_provider).toBe('neurosnap_api');

        // Launch Prediction and verify zero cross-model parameter leakage
        const launchBtn = root.findAllByType('button').find((b) => text(b).trim() === 'Launch Prediction');
        await act(async () => {
            await launchBtn!.props.onClick();
        });
        expect(posts).toHaveLength(1);
        const submitted = posts[0];
        expect(submitted.model_id).toBe('opendde');
        expect(submitted.params.opendde_checkpoint).toBe('opendde_v2_co');
        const leakedKeys = Object.keys(submitted.params).filter((key) =>
            key.startsWith('protenix_')
            || key.startsWith('boltz_')
            || key.startsWith('esmf_')
            || key.startsWith('bcp_')
            || key.startsWith('opendde_editor_')
            || key === 'opendde_distance_constraint'
            || key === 'opendde_tfg_constraint',
        );
        expect(leakedKeys).toEqual([]);

        // Setting opendde_msa_backend='none' hides MSA Quality Options and omits msa_provider
        await act(async () => {
            root.findByProps({ 'aria-label': 'OpenDDE MSA backend' }).props.onChange({ target: { value: 'none' } });
        });
        expect(text(root)).not.toContain('MSA Quality Options');
        const noMsaReq = root.findByType(ExecutionTargetPicker).props.workflowRequest;
        expect(noMsaReq.params.opendde_msa_backend).toBe('none');
        expect(noMsaReq.params).not.toHaveProperty('msa_provider');
    });

    it('isolates OpenDDE distance/TFG constraints from Protenix constraints across predictor switches and template save/reload', async () => {
        await mountTemplate({
            pred_method: 'protenix',
            sequence: 'MKTLLVFGAA',
            protenix_use_msa: false,
            run_frustratometer: false,
            complex_components: [
                { id: 'A', type: 'protein', sequence: 'MKTLLVFGAA' },
                { id: 'B', type: 'ligand', smiles: 'CCO' },
            ],
            constraint: {
                contact: [{ entity1: 1, entity2: 2, copy1: 1, copy2: 1, position1: 3, position2: 1, max_distance: 8 }],
            },
        });
        const root = renderer!.root;

        // Switch to OpenDDE v2 and add native distance_constraint + TFG constraint
        const openddeBtn = root.findAllByType('button').find((b) => text(b).includes('OpenDDE v2'));
        await act(async () => { openddeBtn!.props.onClick(); });

        const addSiteBtn = root.findAllByType('button').find((b) => text(b).trim() === 'Add site constraint');
        await act(async () => { addSiteBtn!.props.onClick(); });
        await act(async () => {
            root.findByProps({ 'aria-label': 'OpenDDE TFG movable chains' }).props.onChange({ target: { value: 'B' } });
        });

        const openddePreview = root.findByType(ExecutionTargetPicker).props.workflowRequest;
        expect(openddePreview.model_id).toBe('opendde');
        expect(openddePreview.mode).toBe('complex');
        expect(openddePreview.params.distance_constraint.site).toHaveLength(1);
        expect(openddePreview.params.constraint).toEqual({ movable_chains: ['B'] });

        // Save template, remount, and confirm both OpenDDE and Protenix constraints survived independently
        const saveBtn = root.findAllByType('button').find((b) => text(b).trim() === 'Save Template');
        await act(async () => { saveBtn!.props.onClick(); });
        const saved = JSON.parse(JSON.stringify(templates.at(-1)!.currentParams));
        await unmountAll();
        await mountTemplate(saved);

        const reloadedOpendde = renderer!.root.findByType(ExecutionTargetPicker).props.workflowRequest;
        expect(reloadedOpendde.model_id).toBe('opendde');
        expect(reloadedOpendde.params.distance_constraint.site).toHaveLength(1);
        expect(reloadedOpendde.params.constraint).toEqual({ movable_chains: ['B'] });

        // Switch back to Protenix -> Protenix constraint restored, zero opendde_* keys emitted
        const protenixBtn = renderer!.root.findAllByType('button').find((b) => text(b).includes('Protenix') && !text(b).includes('Boltz'));
        await act(async () => { protenixBtn!.props.onClick(); });
        const reloadedProtenix = renderer!.root.findByType(ExecutionTargetPicker).props.workflowRequest;
        expect(reloadedProtenix.model_id).toBe('protenix');
        expect(reloadedProtenix.params.constraint.contact).toHaveLength(1);
        expect(reloadedProtenix.params).not.toHaveProperty('distance_constraint');
        expect(Object.keys(reloadedProtenix.params).filter((k) => k.startsWith('opendde_'))).toEqual([]);
    });
});

describe('OpenDDE v2 metadata, results, and reorchestrate contracts', () => {
    it('exposes OpenDDE v2 display names, documentation, standalone results, and submit targets', () => {
        expect(MODEL_DISPLAY_NAMES.opendde).toBe('OpenDDE v2');
        expect(STAGE_DISPLAY_NAMES.opendde).toBe('OpenDDE v2');
        expect(isStandaloneStructurePrediction('opendde')).toBe(true);

        const predictOptions = getStructurePredictorOptions('predict').map((o) => o.id);
        const complexOptions = getStructurePredictorOptions('complex').map((o) => o.id);
        expect(predictOptions).toContain('opendde');
        expect(complexOptions).toContain('opendde');

        const launchConfig = resolveStructureLaunchConfig(undefined);
        expect(resolveStructureSubmitTarget({ launchConfig, predictionMode: 'predict', predictorSelection: 'opendde' })).toEqual({
            modelId: 'opendde',
            mode: 'predict',
        });
        expect(resolveStructureSubmitTarget({ launchConfig, predictionMode: 'complex', predictorSelection: 'opendde' })).toEqual({
            modelId: 'opendde',
            mode: 'complex',
        });

        const docs = MODEL_DOCUMENTATION_LINKS.opendde;
        expect(docs.some((link) => link.href.includes('aurekaresearch/OpenDDE'))).toBe(true);
        expect(docs.some((link) => link.label.includes('OpenDDE-v2 Community License'))).toBe(true);
        expect(JSON.stringify(docs).toLowerCase()).not.toContain('opendde_v1');
        const spInventory = WORKFLOW_MODEL_INVENTORY.find((entry) => entry.workflowId === 'structure_prediction');
        expect(spInventory?.modelTopics).toContain('opendde');
    });

    it('supports reorchestration overrides and validation for OpenDDE v2 jobs', () => {
        const job = {
            id: 'job-opendde-1',
            name: 'opendde_v2_run',
            status: 'failed',
            model_id: 'opendde',
            mode: 'complex',
            params: {
                pred_method: 'opendde',
                opendde_checkpoint: 'opendde_v2',
                opendde_seeds: '101',
                opendde_n_sample: 5,
                opendde_use_msa: true,
                opendde_msa_backend: 'auto',
            },
        } as unknown as Job;
        expect(canChangeStructureExecutionTarget(job)).toBe(true);
        expect(canChangeStructureExecutionTarget({ ...job, status: 'completed' })).toBe(false);
        const derived = deriveStructureReorchestrateSettings(job);
        expect(derived.predictors).toEqual(['opendde']);
        expect(derived.opendde.opendde_checkpoint).toBe('opendde_v2');

        const next = {
            ...derived,
            skipMsa: true,
            opendde: {
                ...derived.opendde,
                opendde_checkpoint: 'opendde_v2_co' as const,
                opendde_seeds: '7,42',
                opendde_use_msa: false,
                opendde_cp_size: 2,
                opendde_kernel_mode: '1' as const,
            },
        };
        const overrides = buildStructureReorchestrateOverrides(job, next);
        expect(overrides).toMatchObject({
            opendde_checkpoint: 'opendde_v2_co',
            opendde_seeds: '7,42',
            opendde_use_msa: false,
            opendde_cp_size: 2,
            opendde_kernel_mode: '1',
        });

        expect(() =>
            buildStructureReorchestrateOverrides(job, {
                ...derived,
                opendde: { ...derived.opendde, opendde_cp_size: 2, opendde_kernel_mode: '0' },
            }),
        ).toThrow('cp_size > 1');
    });
});
