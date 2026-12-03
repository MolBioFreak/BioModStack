import React, { act, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, type InitialEntry } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
    AntibodyDenovoTemplate,
    type AntibodyDenovoTemplateProps,
} from '../../src/components/AntibodyDenovoTemplate';
import { QualitySettingsPanel, type QualitySettings } from '../../src/components/QualitySettingsPanel';
import { PRESETS } from '../../src/components/qualitySettingsLogic';
import { api } from '../../src/lib/api';
import { clearAntibodyRefinementLaunchState } from '../../src/lib/refinementLaunchState';
import { hydrateBinderRound } from '../../src/lib/binderRound';
import {
    hydrateInitialInvocationDraft,
    mergeQualitySettingsFromParams,
    resolveOpenDDEValidationEntityLayout,
    sanitizeOpenDDETfgConstraint,
    residueKeyMatchesChain,
} from '../../src/features/antibodyDenovo/helpers';
import { buildLaunchReasons } from '../../src/features/antibodyDenovo/authoringDraft';
import {
    buildPipelineWorkflowRequest,
    type PipelineWorkflowRequestInput,
} from '../../src/features/antibodyDenovo/pipelineRequest';
import { buildWorkflowRequestPreview } from '../../src/features/antibodyDenovo/workflowValidation';
import { TargetSourcesPanel } from '../../src/features/antibodyDenovo/TargetSourcesPanel';
import { OperationsSettingsPanel } from '../../src/features/antibodyDenovo/OperationsSettingsPanel';
import type { AntibodyDenovoController } from '../../src/features/antibodyDenovo/useAntibodyDenovoController';
import type { Chain, ParsedPDB } from '../../src/utils/pdbUtils';

const defaultAdapter = api.defaults.adapter;
const mountedRoots: Root[] = [];

const okJson = (data: unknown) => ({
    data,
    status: 200,
    statusText: 'OK',
    headers: {},
    config: {},
});

const setControlValue = (el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement, value: string) => {
    const proto = el instanceof HTMLTextAreaElement
        ? HTMLTextAreaElement.prototype
        : el instanceof HTMLSelectElement
            ? HTMLSelectElement.prototype
            : HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(proto, 'value');
    descriptor?.set?.call(el, value);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
};

const findButton = (root: ParentNode, text: string) =>
    [...root.querySelectorAll('button')].find((btn) => btn.textContent?.includes(text));

const flush = async (ms = 25) => {
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, ms));
    });
};

const mountNode = async (element: React.ReactElement) => {
    const container = document.createElement('div');
    document.body.appendChild(container);
    const root = createRoot(container);
    mountedRoots.push(root);
    await act(async () => {
        root.render(element);
    });
    await flush();
    return { container, root };
};

const mountTemplate = async (
    props: Partial<AntibodyDenovoTemplateProps> = {},
    initialEntries: InitialEntry[] = ['/submit'],
) => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const onBack = props.onBack ?? vi.fn();
    const mounted = await mountNode(
        <QueryClientProvider client={queryClient}>
            <MemoryRouter initialEntries={initialEntries}>
                <AntibodyDenovoTemplate onBack={onBack} {...props} />
            </MemoryRouter>
        </QueryClientProvider>,
    );
    return { ...mounted, onBack, queryClient };
};

const makePipelineInput = (overrides: Partial<PipelineWorkflowRequestInput> = {}): PipelineWorkflowRequestInput => ({
    jobName: 'opendde_qol_test',
    isRefinementMode: true,
    binderRound: hydrateBinderRound(undefined).binder_round,
    initialInvocationDraft: hydrateInitialInvocationDraft(undefined),
    legacyBinderRoundMode: false,
    pinnedGpus: [],
    lockGpus: false,
    selectedTargetModel: 1,
    selectedChain: 'A',
    frameworkType: 'nanobody',
    numDesigns: 10,
    effectiveSeqDesigner: 'fampnn',
    fampnnOverrides: undefined,
    fampnnConstraintMode: 'antibody',
    effectiveUseAntiberty: false,
    effectiveRunStructureValidation: true,
    structureValidator: 'opendde',
    effectiveRunFrustratometer: false,
    frustratometerSettings: { enabled: false } as unknown as PipelineWorkflowRequestInput['frustratometerSettings'],
    effectiveRunAnarciiPost: false,
    anarciiIncludeChildren: false,
    interactiveWorkflow: true,
    interactiveGateStage: 'post_caliby',
    seqsPerDesign: 2,
    targetDnaSeq: '',
    designMode: 'de_novo',
    selectedCDRLoops: new Set(['H1', 'H2', 'H3']),
    manualCDRDefinitions: [],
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
    qualitySettings: { ...PRESETS.balanced },
    resolvedFampnnCheckpoint: '',
    resolvedPpiFlowCheckpoint: '',
    runPpiFlowBackboneRefine: false,
    runPpiFlowMaturation: false,
    ppiflowStageMode: 'post_fampnn',
    ppiflowBackboneRegionMode: 'full_binder',
    ppiflowMaturationRegionMode: 'full_binder',
    effectivePpiFlowBackboneLoopScope: undefined,
    effectivePpiFlowMaturationLoopScope: undefined,
    parallelMode: 'sequential',
    designsPerJob: 5,
    pdBsPerJob: 5,
    seqsPerBoltzJob: 10,
    customOutputDir: '',
    ...overrides,
});

const REFINEMENT_ENTRY: InitialEntry = {
    pathname: '/submit',
    state: {
        refinementMode: true,
        sourceJobId: 'job-parent-99',
        selectedDesignIds: ['design-1', 'design-2'],
        sourceArtifactGroup: 'filtered',
    },
};

beforeEach(() => {
    clearAntibodyRefinementLaunchState();
    api.defaults.adapter = async (config) => {
        const url = config.url ?? '';
        if (url === '/api/execution-targets') return okJson([]);
        if (url === '/api/system/status') {
            return okJson({
                gpus: [{ id: 0, name: 'RTX 4090', memory_total: 24576, memory_used: 1024, utilization: 10 }],
                gpu_error: null,
            });
        }
        if (url.includes('/api/model-integrations/')) {
            return okJson({ model_id: 'pytorch_frustratometer', installed: true, workflows: {} });
        }
        if (url.includes('/api/inputs/presets') || url.includes('/api/input-presets') || url.includes('/api/templates')) {
            return okJson([]);
        }
        return okJson({});
    };
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
        if (url.includes('/api/models/bindcraft2/native-settings')) {
            return new Response(JSON.stringify({ detail: 'Offline fixture' }), { status: 503 });
        }
        return new Response(JSON.stringify([]), { status: 200, headers: { 'Content-Type': 'application/json' } });
    });
});

afterEach(async () => {
    while (mountedRoots.length > 0) {
        const root = mountedRoots.pop();
        await act(async () => {
            root?.unmount();
        });
    }
    document.body.replaceChildren();
    window.sessionStorage.clear();
    window.localStorage.clear();
    clearAntibodyRefinementLaunchState();
    api.defaults.adapter = defaultAdapter;
    vi.restoreAllMocks();
});

describe('R16a: OpenDDE v2 batch validation constraint editor, LayerNorm, and round-trip', () => {
    it('mounts OpenDDEBinderConstraintEditor with blind default, hotspot reuse, TF32 advisory, LayerNorm selector, and Reset to blind', async () => {
        let latest: QualitySettings = { ...PRESETS.balanced };
        const StatefulPanel = () => {
            const [settings, setSettings] = useState<QualitySettings>(() => ({ ...PRESETS.balanced }));
            latest = settings;
            return (
                <QualitySettingsPanel
                    settings={settings}
                    onSettingsChange={setSettings}
                    structureValidator='opendde'
                    showStructureValidationSettings={true}
                    showRfantibodySettings={false}
                    showFampnnSettings={false}
                    showCalibySettings={false}
                    showPreValidationFiltering={false}
                    showPostValidationFiltering={false}
                    selectedHotspots={['A45', 'A48']}
                />
            );
        };

        const { container } = await mountNode(<StatefulPanel />);
        const accordionBtn = findButton(container, 'Quality Settings');
        expect(accordionBtn).toBeTruthy();
        await act(async () => { accordionBtn!.click(); });
        await flush();

        const editor = container.querySelector('[data-opendde-binder-constraint-editor=true]');
        expect(editor).toBeTruthy();
        expect(editor?.getAttribute('data-opendde-conditioning')).toBe('blind');

        const atomConf = container.querySelector('input[aria-label="OpenDDE atom confidence"]') as HTMLInputElement | null;
        expect(atomConf?.checked).toBe(true);
        expect(atomConf?.disabled).toBe(true);

        const epitopeToggle = container.querySelector('input[aria-label="Enable epitope distance constraint"]') as HTMLInputElement | null;
        expect(epitopeToggle).toBeTruthy();
        expect(epitopeToggle?.checked).toBe(false);
        await act(async () => { epitopeToggle!.click(); });
        await flush();
        expect(latest.opendde_enable_epitope_constraint).toBe(true);
        expect(editor?.getAttribute('data-opendde-conditioning')).toBe('epitope_guided');

        const maxDistInput = container.querySelector('input[aria-label="OpenDDE epitope max distance"]') as HTMLInputElement | null;
        expect(maxDistInput).toBeTruthy();
        await act(async () => { setControlValue(maxDistInput!, '11.5'); });
        await flush();
        expect(latest.opendde_epitope_max_distance).toBe(11.5);

        const siteBtn = findButton(container, 'Use hotspots for site constraint');
        expect(siteBtn).toBeTruthy();
        await act(async () => { siteBtn!.click(); });
        await flush();
        expect(latest.opendde_distance_constraint?.site).toHaveLength(1);
        expect(latest.opendde_distance_constraint?.site?.[0]?.site?.[0]?.positions).toEqual([45, 48]);

        const tfgBtn = findButton(container, 'Use hotspots for TFG epitope');
        expect(tfgBtn).toBeTruthy();
        await act(async () => { tfgBtn!.click(); });
        await flush();
        expect(latest.opendde_use_tfg_guidance).toBe(true);
        expect(latest.opendde_tfg_constraint?.epitope?.residues?.map((r) => r.position)).toEqual([45, 48]);
        expect(latest.opendde_enable_tf32).toBe(true);
        expect(container.querySelector('[data-opendde-tf32-advisory=true]')).toBeTruthy();

        const lnSelect = container.querySelector('select[aria-label="OpenDDE LayerNorm type"]') as HTMLSelectElement | null;
        expect(lnSelect).toBeTruthy();
        expect(lnSelect?.value).toBe('torch');
        await act(async () => { setControlValue(lnSelect!, 'fast_layernorm'); });
        await flush();
        expect(latest.opendde_layernorm_type).toBe('fast_layernorm');

        const resetBtn = findButton(container, 'Reset to blind');
        expect(resetBtn).toBeTruthy();
        await act(async () => { resetBtn!.click(); });
        await flush();
        expect(editor?.getAttribute('data-opendde-conditioning')).toBe('blind');
        expect(latest.opendde_distance_constraint).toBeUndefined();
        expect(latest.opendde_tfg_constraint).toBeUndefined();
        expect(latest.opendde_use_tfg_guidance).toBe(false);
        expect(latest.opendde_enable_epitope_constraint).toBe(false);
        expect(latest.opendde_tfg_rigid).toEqual([]);
    });

    it('round-trips blind vs epitope-guided OpenDDE params through pipelineRequest and mergeQualitySettingsFromParams', () => {
        const blindReq = buildPipelineWorkflowRequest(
            makePipelineInput({ structureValidator: 'opendde' }),
            '/data/target.pdb',
            'A45,A48',
            null,
            'nanobody',
            'vhh',
        );
        expect(blindReq.params.opendde_layernorm_type).toBe('torch');
        expect(blindReq.params.opendde_enable_epitope_constraint).toBe(false);
        expect(blindReq.params.opendde_epitope_max_distance).toBe(8);
        expect(blindReq.params.opendde_tfg_rigid).toBeUndefined();
        expect(blindReq.params.distance_constraint).toBeUndefined();
        expect(blindReq.params.opendde_distance_constraint).toBeUndefined();
        expect(blindReq.params.constraint).toBeUndefined();
        expect(blindReq.params.opendde_tfg_constraint).toBeUndefined();

        const guidedSettings: QualitySettings = {
            ...PRESETS.balanced,
            opendde_layernorm_type: 'fast_layernorm',
            opendde_enable_epitope_constraint: true,
            opendde_epitope_max_distance: 12,
            opendde_use_tfg_guidance: true,
            opendde_tfg_rigid: ['1:1-10'],
            opendde_distance_constraint: {
                site: [{ source: [{ entity: 1 }], site: [{ entity: 2, positions: [45, 48] }], max_distance: 12 }],
            },
            opendde_tfg_constraint: {
                epitope: { residues: [{ entity: 2, copy: 1, position: 45 }, { entity: 2, copy: 1, position: 48 }], paratope: 'cdr', min_fraction: 0.5 },
            },
        };
        const guidedReq = buildPipelineWorkflowRequest(
            makePipelineInput({ structureValidator: 'opendde', qualitySettings: guidedSettings }),
            '/data/target.pdb',
            'A45,A48',
            null,
            'nanobody',
            'vhh',
        );
        expect(guidedReq.params.opendde_layernorm_type).toBe('fast_layernorm');
        expect(guidedReq.params.opendde_enable_epitope_constraint).toBe(true);
        expect(guidedReq.params.opendde_epitope_max_distance).toBe(12);
        expect(guidedReq.params.opendde_tfg_rigid).toEqual(['1:1-10']);
        expect(guidedReq.params.distance_constraint).toEqual(guidedSettings.opendde_distance_constraint);
        expect(guidedReq.params.opendde_distance_constraint).toEqual(guidedSettings.opendde_distance_constraint);
        expect(guidedReq.params.constraint).toEqual(guidedSettings.opendde_tfg_constraint);
        expect(guidedReq.params.opendde_tfg_constraint).toEqual(guidedSettings.opendde_tfg_constraint);

        const hydrated = mergeQualitySettingsFromParams(guidedReq.params as Record<string, UntypedApiValue>);
        expect(hydrated.opendde_layernorm_type).toBe('fast_layernorm');
        expect(hydrated.opendde_enable_epitope_constraint).toBe(true);
        expect(hydrated.opendde_epitope_max_distance).toBe(12);
        expect(hydrated.opendde_use_tfg_guidance).toBe(true);
        expect(hydrated.opendde_tfg_rigid).toEqual(['1:1-10']);
        expect(hydrated.opendde_distance_constraint).toEqual(guidedSettings.opendde_distance_constraint);
        expect(hydrated.opendde_tfg_constraint).toEqual(guidedSettings.opendde_tfg_constraint);
    });
});

describe('R17: Fresh BoltzGen native routing, unified InitialInvocationSettings, FampnnAnalysisControls, and OpenDDE docs', () => {
    it('routes fresh BoltzGen Nanobody landing to native boltzgen workspace when onOpenNativeRoute is provided', async () => {
        const onOpenNativeRoute = vi.fn();
        await mountTemplate({ onOpenNativeRoute });
        expect(onOpenNativeRoute).toHaveBeenCalledWith({ modelId: 'boltzgen', mode: 'nanobody_binder' });
    });

    it('keeps historical antibody_denovo BoltzGen clone readable without auto-redirect and provides native workspace handoff', async () => {
        const onOpenNativeRoute = vi.fn();
        const { container } = await mountTemplate({
            onOpenNativeRoute,
            initialValues: {
                model_id: 'antibody_denovo',
                denovo_generator: 'boltzgen',
                boltzgen_budget: 25,
                job_name: 'legacy_boltzgen_vhh',
            },
        });

        expect(onOpenNativeRoute).not.toHaveBeenCalled();
        expect(container.textContent).toContain('Historical BoltzGen nanobody wrapper preserved');
        const handoffBtn = findButton(container, 'Open in native BoltzGen workspace');
        expect(handoffBtn).toBeTruthy();
        await act(async () => { handoffBtn!.click(); });
        expect(onOpenNativeRoute).toHaveBeenCalledWith(expect.objectContaining({ modelId: 'boltzgen', mode: 'nanobody_binder' }));
    });

    it('uses unified InitialInvocationSettings (no dead Initial Orchestration Menu), links opendde docs, and places FampnnAnalysisControls inside operations tab', async () => {
        const { container } = await mountTemplate();
        expect(container.textContent).not.toContain('Initial Orchestration Menu');

        const docLinks = container.querySelector('[data-bms-model-doc-linkouts=true]');
        expect(docLinks).toBeTruthy();
        expect(docLinks?.getAttribute('data-doc-topics')?.split(',')).toContain('opendde');

        const generationTab = findButton(container, 'Generation');
        expect(generationTab).toBeTruthy();
        await act(async () => { generationTab!.click(); });
        await flush();
        const initialOpsSection = container.querySelector('section[aria-label="Optional operations"]');
        expect(initialOpsSection).toBeTruthy();
        expect(initialOpsSection?.closest('[hidden]')).toBeNull();

        const bc2Btn = findButton(container, 'BindCraft2 campaign');
        expect(bc2Btn).toBeTruthy();
        await act(async () => { bc2Btn!.click(); });
        await flush();
        expect(container.querySelector('section[aria-label="Optional operations"]')).toBeTruthy();

        const StatefulOps = () => {
            const [tab, setTab] = useState<'sources' | 'operations'>('sources');
            const controller = {
                deNovoGenerator: 'boltzgen' as const,
                sectionHidden: (section: string) => section !== tab,
                frustratometerIntegrationQuery: { data: undefined },
                runFrustratometer: false,
                updateRunFrustratometer: vi.fn(),
                frustratometerSettings: { enabled: false },
                setFrustratometerSettings: vi.fn(),
                runAnarciiPost: false,
                setRunAnarciiPost: vi.fn(),
                anarciiIncludeChildren: false,
                setAnarciiIncludeChildren: vi.fn(),
                interactiveWorkflow: false,
                setInteractiveWorkflow: vi.fn(),
                interactiveGateStage: 'post_fampnn' as const,
                setInteractiveGateStage: vi.fn(),
                interactiveWorkflowTouchedRef: { current: false },
                interactiveGateStageTouchedRef: { current: false },
                structureValidator: 'opendde' as const,
                setStructureValidator: vi.fn(),
                qualitySettings: { ...PRESETS.balanced },
                setQualitySettings: vi.fn(),
                showOnlyCoreGeneratorStep: false,
                effectiveSeqDesigner: 'fampnn' as const,
                effectiveRunStructureValidation: false,
                showExecutionModePanel: false,
                showStructureValidatorPanel: false,
                showQualitySettingsPanel: false,
                showQcPanels: false,
                showRfQualitySettings: false,
                showStructureValidationQualitySettings: false,
                showFampnnQualitySettings: false,
                showCalibyQualitySettings: false,
                fampnnOverrides: undefined,
                setFampnnOverrides: vi.fn(),
                refinement: { isRefinementMode: false, refinementSourceIsPpiFlow: false },
                target: { selectedResidues: new Set<string>() },
            } as unknown as AntibodyDenovoController;
            return (
                <>
                    <button type='button' onClick={() => setTab('operations')}>Open Ops Tab</button>
                    <OperationsSettingsPanel controller={controller} />
                </>
            );
        };
        const { container: opsContainer } = await mountNode(<StatefulOps />);
        const fampnnCheckbox = opsContainer.querySelector('input[aria-label="Override mutation scope"]');
        expect(fampnnCheckbox).toBeTruthy();
        expect(fampnnCheckbox?.closest('[hidden]')).not.toBeNull();
        await act(async () => { findButton(opsContainer, 'Open Ops Tab')!.click(); });
        await flush();
        expect(fampnnCheckbox?.closest('[hidden]')).toBeNull();
    });
});

describe('R18: Remove Protenix template DB toggle, local MSA residue, stale RFantibody copy, and dead skip-stage controls', () => {
    it('removes Protenix Use Template DB and local MSA options while keeping read-only legacy local notice and sanitizing params', async () => {
        const { container } = await mountNode(
            <QualitySettingsPanel
                settings={{ ...PRESETS.balanced }}
                onSettingsChange={vi.fn()}
                structureValidator='protenix'
                showStructureValidationSettings={true}
                showRfantibodySettings={false}
                showFampnnSettings={false}
                showCalibySettings={false}
                showPreValidationFiltering={false}
                showPostValidationFiltering={false}
            />,
        );
        await act(async () => { findButton(container, 'Quality Settings')!.click(); });
        await flush();

        expect(container.textContent).not.toContain('Use Template DB');
        expect(container.textContent).not.toContain('Local MSA Runtime Overrides');
        expect(container.textContent).not.toContain('MSA Local DB');
        expect(container.textContent).not.toContain('GPU Server');
        const allOptionValues = [...container.querySelectorAll('option')].map((o) => o.value);
        expect(allOptionValues).not.toContain('local');

        const legacySettings = {
            ...PRESETS.balanced,
            protenix_use_msa: true,
            protenix_msa_backend: 'local',
        } as unknown as QualitySettings;
        const { container: legacyContainer } = await mountNode(
            <QualitySettingsPanel
                settings={legacySettings}
                onSettingsChange={vi.fn()}
                structureValidator='protenix'
                showStructureValidationSettings={true}
                showRfantibodySettings={false}
                showFampnnSettings={false}
                showCalibySettings={false}
                showPreValidationFiltering={false}
                showPostValidationFiltering={false}
            />,
        );
        await act(async () => { findButton(legacyContainer, 'Quality Settings')!.click(); });
        await flush();
        expect(legacyContainer.querySelector('[data-legacy-local-msa-notice=true]')).toBeTruthy();
        const legacyOptionValues = [...legacyContainer.querySelectorAll('option')].map((o) => o.value);
        expect(legacyOptionValues).not.toContain('local');

        const merged = mergeQualitySettingsFromParams({
            protenix_msa_backend: 'local',
            protenix_use_template: true,
            msa_local_db: '/data/uniref',
            msa_gpu_server_url: 'http://localhost:8000',
        });
        expect(merged.protenix_msa_backend).toBe('auto');
        expect((merged as unknown as Record<string, unknown>).protenix_use_template).toBeUndefined();
        expect((merged as unknown as Record<string, unknown>).msa_local_db).toBeUndefined();
        expect((merged as unknown as Record<string, unknown>).msa_gpu_server_url).toBeUndefined();

        const req = buildPipelineWorkflowRequest(
            makePipelineInput({ structureValidator: 'protenix', qualitySettings: merged }),
            '/data/target.pdb',
            'A45',
            null,
            'nanobody',
            'vhh',
        );
        expect(req.params.protenix_msa_backend).toBe('auto');
        expect((req.params as Record<string, unknown>).protenix_use_template).toBeUndefined();
        expect((req.params as Record<string, unknown>).msa_local_db).toBeUndefined();
        expect((req.params as Record<string, unknown>).msa_gpu_server_url).toBeUndefined();
    });

    it('renders After Caliby gate label, Backbone Review label, and removes dead Skip RFantibody/FAMPNN inputs', async () => {
        const { container } = await mountTemplate({}, [REFINEMENT_ENTRY]);

        const interactiveBtn = findButton(container, 'Interactive');
        expect(interactiveBtn).toBeTruthy();
        await act(async () => { interactiveBtn!.click(); });
        await flush();

        expect(findButton(container, 'Backbone Review')).toBeTruthy();
        expect(container.textContent).not.toContain('RFantibody Review');

        const calibyGateBtn = findButton(container, 'Caliby Review');
        expect(calibyGateBtn).toBeTruthy();
        await act(async () => { calibyGateBtn!.click(); });
        await flush();

        expect(container.textContent).toContain('Review Gate: After Caliby');
        expect(container.textContent).not.toContain('After RFantibody');
        expect(container.textContent).not.toContain('Launch RFantibody Batch');

        const debugToggle = findButton(container, 'Expert / Debug Settings');
        if (debugToggle) {
            await act(async () => { debugToggle.click(); });
            await flush();
        }
        expect(container.textContent).not.toContain('Skip RFantibody');
        expect(container.textContent).not.toContain('Skip FAMPNN');
    });
});

describe('R20: Multi-chain hotspot preservation, exact chain matching, stage_family, PPIFlow seed jump, and multi-chain preview', () => {
    it('matches exact multi-character chain IDs (A vs AA) and preserves hotspots when switching chains in TargetSourcesPanel', async () => {
        const chains: Chain[] = [
            {
                id: 'A',
                sequence: 'AG',
                length: 2,
                residues: [
                    { chainId: 'A', resNum: 12, resName: 'ALA', aa: 'A', seqIndex: 1 },
                    { chainId: 'A', resNum: 13, resName: 'GLY', aa: 'G', seqIndex: 2 },
                ],
            },
            {
                id: 'AA',
                sequence: 'SV',
                length: 2,
                residues: [
                    { chainId: 'AA', resNum: 12, resName: 'SER', aa: 'S', seqIndex: 1 },
                    { chainId: 'AA', resNum: 13, resName: 'VAL', aa: 'V', seqIndex: 2 },
                ],
            },
        ];

        expect(residueKeyMatchesChain('A12', 'A', chains)).toBe(true);
        expect(residueKeyMatchesChain('AA12', 'A', chains)).toBe(false);
        expect(residueKeyMatchesChain('AA12', 'AA', chains)).toBe(true);
        expect(residueKeyMatchesChain('A:12', 'A')).toBe(true);
        expect(residueKeyMatchesChain('AA:12', 'A')).toBe(false);

        let latestResidues = new Set<string>();
        let latestChain: string | null = 'A';
        const StatefulTargetSources = () => {
            const [selectedChain, setSelectedChain] = useState<string | null>('A');
            const [selectedResidues, setSelectedResidues] = useState<Set<string>>(() => new Set());
            latestChain = selectedChain;
            latestResidues = selectedResidues;
            const controller = {
                gpuOptions: [],
                sectionHidden: () => false,
                jobName: 'multichain_job',
                setJobName: vi.fn(),
                pinnedGpus: [],
                setPinnedGpus: vi.fn(),
                lockGpus: false,
                setLockGpus: vi.fn(),
                refinement: { isRefinementMode: false },
                target: {
                    targetPdb: 'HEADER',
                    targetSource: null,
                    targetFormat: 'cif' as const,
                    parsedChains: chains,
                    selectedTargetModel: 1,
                    setSelectedTargetModel: vi.fn(),
                    selectedChain,
                    setSelectedChain,
                    selectedResidues,
                    setSelectedResidues,
                    isParsing: false,
                    pdbBlobUrl: null,
                    handleSelectTarget: vi.fn(),
                    availableTargetModels: [],
                    activeTargetModel: null,
                    activeTargetResidues: new Set(['A12', 'A13', 'AA12', 'AA13']),
                },
                framework: {
                    sabdabFramework: null,
                    detectedCDRs: null,
                    parsedFrameworkChains: [],
                    show3DViewer: false,
                    setShow3DViewer: vi.fn(),
                    viewerMode: 'target' as const,
                    setViewerMode: vi.fn(),
                    frameworkPdbUrl: null,
                },
            } as unknown as AntibodyDenovoController;
            return <TargetSourcesPanel controller={controller} />;
        };

        const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const { container } = await mountNode(<QueryClientProvider client={queryClient}><StatefulTargetSources /></QueryClientProvider>);
        const a12Btn = container.querySelector('button[aria-label="A12 (ALA)"]') as HTMLButtonElement | null;
        expect(a12Btn).toBeTruthy();
        await act(async () => { a12Btn!.click(); });
        await flush();
        expect([...latestResidues]).toEqual(['A12']);

        const chainAABtn = findButton(container, 'Chain AA (2 aa)');
        expect(chainAABtn).toBeTruthy();
        await act(async () => { chainAABtn!.click(); });
        await flush();
        expect(latestChain).toBe('AA');
        // Switching chains MUST preserve previously selected hotspots on Chain A
        expect(latestResidues.has('A12')).toBe(true);

        const aa12Btn = container.querySelector('button[aria-label="AA12 (SER)"]') as HTMLButtonElement | null;
        expect(aa12Btn).toBeTruthy();
        await act(async () => { aa12Btn!.click(); });
        await flush();
        expect([...latestResidues].sort()).toEqual(['A12', 'AA12']);
    });

    it('preserves BindCraft2 stage_family/stage_mode in authoringDraft, routes PPIFlow missing seed jump to design tab, and builds multi-chain/multi-model preview', async () => {
        const drafts: Array<Record<string, UntypedApiValue>> = [];
        const { container } = await mountTemplate({
            onDraftChange: (draft) => drafts.push(draft),
        });

        const bc2Btn = findButton(container, 'BindCraft2 campaign');
        expect(bc2Btn).toBeTruthy();
        await act(async () => { bc2Btn!.click(); });
        await flush(40);
        const latestBc2Draft = drafts.at(-1);
        expect(latestBc2Draft?.stage_family).toBe('bindcraft2');
        expect(latestBc2Draft?.stage_mode).toBe('campaign');
        expect(latestBc2Draft?.boltzgen_mode).toBeUndefined();

        const reasons = buildLaunchReasons({
            effectiveSeqDesigner: 'none',
            fampnnError: '',
            isSubmitting: false,
            isUploading: false,
            isRefinementMode: false,
            refinementHasLaunchSource: false,
            deNovoGenerator: 'ppiflow',
            hasTarget: false,
            selectedResiduesCount: 0,
            hasPpiFlowSeedLaunchInput: false,
            useManualMutagenesis: false,
            anyPpiFlowStageEnabled: false,
            effectiveRunStructureValidation: false,
            effectiveRunFrustratometer: false,
        });
        const seedReason = reasons.find((r) => r.label === 'Choose a PPIFlow seed');
        expect(seedReason).toEqual({ missing: true, label: 'Choose a PPIFlow seed', section: 'design' });

        const { container: ppiContainer } = await mountTemplate();
        const modalitySelect = ppiContainer.querySelector('select[aria-label="Binder format / objective"]') as HTMLSelectElement | null;
        await act(async () => { setControlValue(modalitySelect!, 'seeded'); });
        await act(async () => { findButton(ppiContainer, 'PPIFlow · retained partial flow')!.click(); });
        await flush();
        const jumpBtn = findButton(ppiContainer, 'Choose a PPIFlow seed');
        expect(jumpBtn).toBeTruthy();
        await act(async () => { jumpBtn!.click(); });
        await flush();
        const designTab = findButton(ppiContainer, 'Design');
        expect(designTab?.getAttribute('aria-current')).toBe('page');

        const multiChainChains: Chain[] = [
            { id: 'A', sequence: 'AG', length: 2, residues: [{ chainId: 'A', resNum: 12, resName: 'ALA', aa: 'A' }] },
            { id: 'B', sequence: 'SV', length: 2, residues: [{ chainId: 'B', resNum: 12, resName: 'SER', aa: 'S' }] },
        ];
        const multiChainStructure: ParsedPDB = {
            format: 'cif',
            chains: multiChainChains,
            models: [
                { index: 0, modelNumber: 1, label: 'Model 1', chains: multiChainChains, content: '' },
                { index: 1, modelNumber: 2, label: 'Model 2', chains: multiChainChains, content: '' },
            ],
        };
        const preview = buildWorkflowRequestPreview({
            validateInput: {
                isRefinementMode: false,
                deNovoGenerator: 'boltzgen',
                deNovoDownstreamLocked: false,
                hasEnabledDeNovoDownstreamStages: false,
                parsedTargetStructure: multiChainStructure,
                selectedTargetModel: 1,
                selectedChain: 'A',
                selectedResidues: new Set(['A12']),
                effectiveSeqDesigner: 'none',
                fampnnError: '',
                targetPdb: 'HEADER',
                targetSource: { kind: 'path', path: '/data/complex.cif', label: 'complex.cif' } as never,
                uploadedPath: '/data/complex.cif',
                qualitySettings: { ...PRESETS.balanced },
                resolvedFampnnCheckpoint: '',
                runPpiFlowMaturation: false,
                useManualMutagenesis: false,
                anyPpiFlowStageEnabled: false,
                effectiveRunStructureValidation: false,
                effectiveRunFrustratometer: false,
            },
            parsedChains: multiChainStructure.chains,
            pipelineInput: makePipelineInput({ isRefinementMode: false }),
            boltzgenInput: {
                boltzgenUseFrameworkTemplate: true,
                boltzgenScaffoldSource: 'default_ensemble',
                boltzgenNanobodyFramework: '7eow',
                boltzgenScaffoldLength: '100-135',
                boltzgenBatchSize: 1,
                boltzgenParallelMode: false,
                boltzgenDesignsPerJob: 100,
                boltzgenCdrH1Length: '8-12',
                boltzgenCdrH2Length: '6-10',
                boltzgenCdrH3Length: '10-18',
                boltzgenReuseExisting: false,
                boltzgenCheckpointMode: 'nanobody',
                boltzgenSkipInverseFolding: false,
                boltzgenInverseFoldAvoid: '',
                boltzgenInverseFoldNumSequences: 2,
                pinnedGpus: [],
                lockGpus: false,
                boltzgenAvoidCysteine: true,
                boltzgenStepScale: 1.8,
                boltzgenNoiseScale: 0.98,
                boltzgenBudget: 50,
                boltzgenAlpha: 0.01,
                boltzgenMaxRmsd: 2.0,
                boltzgenMinPlddt: '',
                boltzgenMinConfScore: '',
                boltzgenFilterBiased: true,
                boltzgenMetricsOverride: '',
                boltzgenAdditionalFilters: '',
                boltzgenSizeBuckets: '',
                boltzgenReuseOutputs: false,
                numDesigns: 10,
                interactiveWorkflow: false,
                selectedTargetModel: 1,
                selectedChain: 'A',
                sabdabFramework: null,
                customFrameworkPath: null,
                customOutputDir: '',
            },
            ppiflowInput: {
                numDesigns: 10,
                interactiveWorkflow: false,
                selectedTargetModel: 1,
                selectedChain: 'A',
                ppiflowSeedAntibodyChains: 'H',
                ppiflowSeedAntigenChains: 'A',
                qualitySettings: { ...PRESETS.balanced },
                resolvedPpiFlowCheckpoint: '',
                customOutputDir: '',
            },
            customFrameworkFile: null,
            customFrameworkPath: null,
            sabdabFramework: null,
            ppiflowSeedInputDir: '',
            ppiflowSeedComplexPath: null,
        });
        expect(preview).not.toBeNull();
        expect(preview?.model_id).toBe('antibody_denovo');
    });
});

describe('R21: Inline validation error banner without blocking window.alert', () => {
    it('displays dismissible inline alert banner instead of window.alert on preview and manual mutagenesis errors', async () => {
        const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {});

        const { container } = await mountTemplate();
        const designTab = findButton(container, 'Binder & protocol');
        await act(async () => { designTab!.click(); });
        await flush();
        const previewBtn = findButton(container, 'Preview Spec');
        expect(previewBtn).toBeTruthy();
        await act(async () => { previewBtn!.click(); });
        await flush();

        expect(alertSpy).not.toHaveBeenCalled();
        const banner = container.querySelector('[role=alert][data-antibody-validation-error=true]');
        expect(banner).toBeTruthy();
        expect(banner?.textContent).toContain('Choose a target structure before previewing');
        const dismissBtn = findButton(banner!, 'Dismiss');
        expect(dismissBtn).toBeTruthy();
        await act(async () => { dismissBtn!.click(); });
        await flush();
        expect(container.querySelector('[role=alert][data-antibody-validation-error=true]')).toBeNull();

        const { container: refContainer } = await mountTemplate({}, [REFINEMENT_ENTRY]);
        await act(async () => { findButton(refContainer, 'Manual Mutagenesis')!.click(); });
        await flush();
        const launchBtn = findButton(refContainer, 'Launch Mutation-Seeded Refinement');
        expect(launchBtn).toBeTruthy();
        await act(async () => { launchBtn!.click(); });
        await flush();

        expect(alertSpy).not.toHaveBeenCalled();
        const refBanner = refContainer.querySelector('[role=alert][data-antibody-validation-error=true]');
        expect(refBanner).toBeTruthy();
        expect(refBanner?.textContent).toContain('Add at least one manual mutation set');
        await act(async () => { findButton(refBanner!, 'Dismiss')!.click(); });
        await flush();
        expect(refContainer.querySelector('[role=alert][data-antibody-validation-error=true]')).toBeNull();
    });
});

describe('R22: Manual Mutagenesis preserves OpenDDE v2 and ESMFold2 predictors', () => {
    it('preserves opendde and esmfold2 predictors across Manual Mutagenesis and CDR indels instead of resetting to boltz2', async () => {
        const { container } = await mountTemplate({}, [REFINEMENT_ENTRY]);

        const openddeValidatorBtn = findButton(container, 'OpenDDE v2');
        expect(openddeValidatorBtn).toBeTruthy();
        await act(async () => { openddeValidatorBtn!.click(); });
        await flush();

        const manualPresetBtn = findButton(container, 'Manual Mutagenesis');
        expect(manualPresetBtn).toBeTruthy();
        await act(async () => { manualPresetBtn!.click(); });
        await flush();

        const mutSelect = container.querySelector('select[aria-label="Manual mutagenesis predictor"]') as HTMLSelectElement | null;
        expect(mutSelect).toBeTruthy();
        expect(mutSelect?.value).toBe('opendde');
        expect([...mutSelect!.querySelectorAll('option')].map((o) => o.value)).toEqual(['protenix', 'opendde', 'boltz2', 'esmfold2']);

        const cdrIndelBtn = findButton(container, 'CDR indels');
        expect(cdrIndelBtn).toBeTruthy();
        await act(async () => { cdrIndelBtn!.click(); });
        await flush();
        const indelSelect = container.querySelector('select[aria-label="CDR indel predictor"]') as HTMLSelectElement | null;
        expect(indelSelect).toBeTruthy();
        expect(indelSelect?.value).toBe('opendde');
        expect([...indelSelect!.querySelectorAll('option')].map((o) => o.value)).toEqual(['protenix', 'opendde', 'boltz2', 'esmfold2']);

        // Now switch back to explicit substitutions, select ESMFold2 validator, and re-apply Manual Mutagenesis preset
        await act(async () => { findButton(container, 'Explicit substitutions')!.click(); });
        await flush();
        await act(async () => { findButton(container, 'Full Loop')!.click(); });
        await flush();
        const esmfoldBtn = findButton(container, 'ESMFold2');
        expect(esmfoldBtn).toBeTruthy();
        await act(async () => { esmfoldBtn!.click(); });
        await flush();
        await act(async () => { findButton(container, 'Manual Mutagenesis')!.click(); });
        await flush();

        const mutSelectAfter = container.querySelector('select[aria-label="Manual mutagenesis predictor"]') as HTMLSelectElement | null;
        expect(mutSelectAfter?.value).toBe('esmfold2');
        await act(async () => { findButton(container, 'CDR indels')!.click(); });
        await flush();
        const indelSelectAfter = container.querySelector('select[aria-label="CDR indel predictor"]') as HTMLSelectElement | null;
        expect(indelSelectAfter?.value).toBe('esmfold2');
    });

    it('maps multi-chain offset PDB hotspots onto 2-chain Fv binder + multi-chain target entities with canonical copy: 1', async () => {
        const layout = resolveOpenDDEValidationEntityLayout({
            isRefinementMode: false,
            deNovoGenerator: 'rfantibody',
            frameworkType: 'standard-fv',
            parsedFrameworkChains: [],
            selectedChain: 'A',
            parsedChains: [
                { id: 'A', sequence: 'AGSVL', length: 5, residues: [{ resNum: 101, aa: 'A', resName: 'ALA' }, { resNum: 102, aa: 'G', resName: 'GLY' }, { resNum: 103, aa: 'S', resName: 'SER' }, { resNum: 104, aa: 'V', resName: 'VAL' }, { resNum: 105, aa: 'L', resName: 'LEU' }] },
                { id: 'B', sequence: 'DEF', length: 3, residues: [{ resNum: 201, aa: 'D', resName: 'ASP' }, { resNum: 202, aa: 'E', resName: 'GLU' }, { resNum: 203, aa: 'F', resName: 'PHE' }] },
            ],
            selectedResidues: new Set(['A102', 'A105', 'B202']),
        });
        expect(layout.binderEntityIndices).toEqual([1, 2]);
        expect(layout.targetEntityIndex).toBe(3);
        expect(layout.targetChains).toEqual(['A', 'B']);

        let latest: QualitySettings = { ...PRESETS.balanced };
        const Harness = () => {
            const [settings, setSettings] = useState<QualitySettings>(latest);
            return (
                <QualitySettingsPanel
                    settings={settings}
                    onSettingsChange={(next) => { latest = next; setSettings(next); }}
                    structureValidator='opendde'
                    selectedHotspots={['A102', 'A105', 'B202']}
                    binderEntityIndices={layout.binderEntityIndices}
                    targetEntityIndex={layout.targetEntityIndex}
                    targetChains={layout.targetChains}
                    targetChainResidues={[
                        { id: 'A', residues: [{ resNum: 101 }, { resNum: 102 }, { resNum: 103 }, { resNum: 104 }, { resNum: 105 }] },
                        { id: 'B', residues: [{ resNum: 201 }, { resNum: 202 }, { resNum: 203 }] },
                    ]}
                />
            );
        };
        const { container } = await mountNode(<Harness />);
        const expandBtn = findButton(container, 'Quality Settings');
        if (expandBtn) {
            await act(async () => { expandBtn.click(); });
            await flush();
        }

        const siteBtn = findButton(container, 'Use hotspots for site constraint');
        expect(siteBtn).toBeTruthy();
        await act(async () => { siteBtn!.click(); });
        await flush();
        expect(latest.opendde_distance_constraint?.site?.[0]?.source).toEqual([{ entity: 1 }, { entity: 2 }]);
        expect(latest.opendde_distance_constraint?.site?.[0]?.site).toEqual([
            { entity: 3, positions: [2, 5] },
            { entity: 4, positions: [2] },
        ]);

        const tfgBtn = findButton(container, 'Use hotspots for TFG epitope');
        expect(tfgBtn).toBeTruthy();
        await act(async () => { tfgBtn!.click(); });
        await flush();
        expect(latest.opendde_tfg_constraint?.epitope?.residues).toEqual([
            { entity: 3, copy: 1, position: 2 },
            { entity: 3, copy: 1, position: 5 },
            { entity: 4, copy: 1, position: 2 },
        ]);

        const legacySanitized = sanitizeOpenDDETfgConstraint({
            epitope: { residues: [{ entity: 3, copy_index: 1, position: 2 } as unknown as { entity: number; copy: number; position: number }], paratope: 'cdr', min_fraction: 0.3 },
        });
        expect(legacySanitized?.epitope?.residues).toEqual([{ entity: 3, copy: 1, position: 2 }]);
    });
});
