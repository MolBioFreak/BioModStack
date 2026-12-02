import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, type InitialEntry } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import DefaultAntibodyDenovoTemplate, {
    AntibodyDenovoTemplate,
    type AntibodyDenovoTemplateProps,
} from '../../src/components/AntibodyDenovoTemplate';
import { api } from '../../src/lib/api';
import { clearAntibodyRefinementLaunchState } from '../../src/lib/refinementLaunchState';
import {
    buildManualCdrPositionsByLoop,
    mergeQualitySettingsFromParams,
    parseLoopLengthRanges,
} from '../../src/features/antibodyDenovo/helpers';
import { validateWorkflowDraft } from '../../src/features/antibodyDenovo/workflowValidation';

const defaultAdapter = api.defaults.adapter;
const mountedRoots: Root[] = [];

const okJson = (data: unknown) => ({
    data,
    status: 200,
    statusText: 'OK',
    headers: {},
    config: {},
});

const setInputValue = (el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement, value: string) => {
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

const mountTemplate = async (
    props: Partial<AntibodyDenovoTemplateProps> = {},
    initialEntries: InitialEntry[] = ['/submit'],
) => {
    const container = document.createElement('div');
    document.body.appendChild(container);
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const root = createRoot(container);
    mountedRoots.push(root);
    const onBack = props.onBack ?? vi.fn();
    await act(async () => {
        root.render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter initialEntries={initialEntries}>
                    <AntibodyDenovoTemplate onBack={onBack} {...props} />
                </MemoryRouter>
            </QueryClientProvider>,
        );
    });
    await flush();
    return { container, onBack, root, queryClient };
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

describe('AntibodyDenovoTemplate modular refactor', () => {
    it('preserves named and default barrel exports identically', () => {
        expect(DefaultAntibodyDenovoTemplate).toBe(AntibodyDenovoTemplate);
        expect(typeof AntibodyDenovoTemplate).toBe('function');
    });

    it('mounts de novo workspace, switches sections, and publishes form state drafts', async () => {
        const drafts: Array<Record<string, UntypedApiValue>> = [];
        const onBack = vi.fn();
        const { container } = await mountTemplate({
            onBack,
            onDraftChange: (draft) => drafts.push(draft),
        });

        expect(container.textContent).toContain('De Novo Binder Design');
        expect(container.textContent).toContain('Choose a target structure');
        expect(container.textContent).toContain('Select target hotspots');

        const backBtn = findButton(container, 'Back');
        expect(backBtn).toBeTruthy();
        await act(async () => { backBtn!.click(); });
        expect(onBack).toHaveBeenCalledTimes(1);

        // Edit Job Name and verify summary + published draft update
        const jobNameInput = container.querySelector('input[placeholder="antibody_design"]') as HTMLInputElement | null;
        expect(jobNameInput?.value).toBe('antibody_design');
        await act(async () => {
            setInputValue(jobNameInput!, 'vhh_her2_campaign');
        });
        await flush(30);
        expect(container.textContent).toContain('boltzgen · vhh_her2_campaign');
        expect(drafts.at(-1)?.job_name).toBe('vhh_her2_campaign');

        // Switch to Binder & protocol section and switch BoltzGen scaffold source to sequence template
        const designTab = findButton(container, 'Binder & protocol');
        expect(designTab).toBeTruthy();
        await act(async () => { designTab!.click(); });
        expect(designTab?.getAttribute('aria-current')).toBe('page');
        expect(container.textContent).toContain('BoltzGen Controls');

        const seqTemplateBtn = findButton(container, 'Sequence Template');
        expect(seqTemplateBtn).toBeTruthy();
        await act(async () => { seqTemplateBtn!.click(); });
        await flush(30);
        expect(drafts.at(-1)?.boltzgen_scaffold_source).toBe('sequence_template');
    });

    it('switches generators to PPIFlow seeded batch and submits canonical request payload', async () => {
        const submitted: Array<{ request: UntypedApiValue; draft: Record<string, UntypedApiValue> }> = [];
        const onSubmitRequest: AntibodyDenovoTemplateProps['onSubmitRequest'] = async (request, draft) => {
            submitted.push({ request, draft });
            return { data: { id: 'job-ppiflow-1' } } as Awaited<ReturnType<NonNullable<AntibodyDenovoTemplateProps['onSubmitRequest']>>>;
        };
        const { container } = await mountTemplate({ onSubmitRequest });

        const modalitySelect = container.querySelector('select[aria-label="Binder format / objective"]') as HTMLSelectElement | null;
        expect(modalitySelect).toBeTruthy();
        await act(async () => {
            setInputValue(modalitySelect!, 'seeded');
        });
        const ppiflowBtn = findButton(container, 'PPIFlow · retained partial flow');
        expect(ppiflowBtn).toBeTruthy();
        await act(async () => { ppiflowBtn!.click(); });
        await flush();

        expect(container.textContent).toContain('Seeded PPIFlow Generator');
        expect(container.textContent).toContain('Choose a PPIFlow seed');
        const launchBtn = findButton(container, 'Launch PPIFlow Seeded Batch') as HTMLButtonElement | undefined;
        expect(launchBtn?.disabled).toBe(true);

        const seedDirInput = [...container.querySelectorAll('input')].find(
            (el) => el.placeholder.includes('/path/to/seed') || el.placeholder.includes('seed') || el.placeholder.includes('complex') || el.placeholder.includes('outputs'),
        ) as HTMLInputElement | undefined;
        expect(seedDirInput).toBeTruthy();
        await act(async () => {
            setInputValue(seedDirInput!, '/data/seeds/vhh_complexes');
        });
        await flush();

        const enabledLaunchBtn = findButton(container, 'Launch PPIFlow Seeded Batch') as HTMLButtonElement | undefined;
        expect(enabledLaunchBtn?.disabled).toBe(false);
        await act(async () => {
            enabledLaunchBtn!.click();
        });
        await flush();

        expect(submitted).toHaveLength(1);
        expect(submitted[0].request).toMatchObject({
            model_id: 'antibody_denovo',
            mode: 'generator_backbone_refine',
            params: {
                stage_family: 'ppiflow',
                stage_mode: 'generator_backbone_refine',
                ppiflow_seed_input_dir: '/data/seeds/vhh_complexes',
            },
        });
    });

    it('switches to BindCraft2 campaign workspace cleanly when selected', async () => {
        const { container } = await mountTemplate();
        const bc2Btn = findButton(container, 'BindCraft2 campaign');
        expect(bc2Btn).toBeTruthy();
        await act(async () => { bc2Btn!.click(); });
        await flush();
        expect(container.textContent).toContain('BindCraft2');
    });

    it('mounts Antibody Refinement mode with presets and manual mutagenesis controls', async () => {
        const refinementEntry: InitialEntry = {
            pathname: '/submit',
            state: {
                refinementMode: true,
                sourceJobId: 'job-parent-42',
                selectedDesignIds: ['design-1', 'design-2'],
                sourceArtifactGroup: 'filtered',
            },
        };
        const { container } = await mountTemplate({}, [refinementEntry]);

        expect(container.textContent).toContain('Antibody Refinement');
        expect(container.textContent).toContain('Pipeline source set locked');
        expect(container.textContent).toContain('job-parent-42');
        expect(container.textContent).toContain('Launch Antibody Refinement (2 outputs)');

        const manualPresetBtn = findButton(container, 'Manual Mutagenesis');
        expect(manualPresetBtn).toBeTruthy();
        await act(async () => { manualPresetBtn!.click(); });
        await flush();

        expect(container.textContent).toContain('Mutation-Seeded Refinement');
        expect(container.textContent).toContain('Launch Mutation-Seeded Refinement (2 outputs)');

        const exactEvalBtn = findButton(container, 'Exact Mutant Evaluation');
        expect(exactEvalBtn).toBeTruthy();
        await act(async () => { exactEvalBtn!.click(); });
        await flush();
        expect(container.textContent).toContain('Launch Exact Mutant Evaluation (2 outputs)');

        const cdrIndelBtn = findButton(container, 'CDR indels');
        expect(cdrIndelBtn).toBeTruthy();
        await act(async () => { cdrIndelBtn!.click(); });
        await flush();
        expect(container.textContent).toContain('Variants / design');
        expect(container.textContent).toContain('Indel sizes');
    });

    it('preserves pure scientific helper and draft validation behavior', () => {
        const ranges = parseLoopLengthRanges('[H1:8-11,H3:14]');
        expect(ranges.H1).toEqual({ min: 8, max: 11 });
        expect(ranges.H3).toEqual({ min: 14, max: 14 });
        expect(ranges.H2).toEqual({ min: 6, max: 8 });

        const manualMap = buildManualCdrPositionsByLoop([
            { id: 'h3', name: 'CDR-H3', residues: new Set(['H105', 'H99', 'H101']), color: 'bg-blue-500/30' },
        ]);
        expect(manualMap).toEqual({ H3: [99, 101, 105] });

        const quality = mergeQualitySettingsFromParams({
            quality_preset: 'balanced',
            protenix_model_weights: 'legacy-model',
            ppiflow_start_t: 0.4,
        });
        expect(quality.protenix_model_weights).toBe('protenix-v2');
        expect(quality.ppiflow_tuning_profile).toBe('manual');

        expect(() =>
            validateWorkflowDraft({
                isRefinementMode: false,
                deNovoGenerator: null,
                deNovoDownstreamLocked: false,
                hasEnabledDeNovoDownstreamStages: false,
                parsedTargetStructure: null,
                selectedTargetModel: 1,
                selectedChain: null,
                selectedResidues: new Set(),
                effectiveSeqDesigner: 'none',
                fampnnError: '',
                targetPdb: null,
                targetSource: null,
                uploadedPath: null,
                skipRFantibody: false,
                rfantibodyInputPdbs: '',
                skipFampnn: false,
                fampnnCollectedPdbs: '',
                qualitySettings: quality,
                resolvedFampnnCheckpoint: '',
                runPpiFlowMaturation: false,
                useManualMutagenesis: false,
                anyPpiFlowStageEnabled: false,
                effectiveRunStructureValidation: false,
                effectiveRunFrustratometer: false,
            }),
        ).toThrow('Saved generator is not available in this launcher');
    });
});
