import React, { act as domAct } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { describe, expect, it, vi } from 'vitest';
import {
    OpenDDEBackboneDesignControls,
    buildOpenDDEBackboneDesignPayload,
    hydrateOpenDDEBackboneDesignDraft,
    validateOpenDDEBackboneDesignDraft,
} from '../../src/components/OpenDDEBackboneDesignControls';
import { ProteinModificationTemplate } from '../../src/components/ProteinModificationTemplate';
import { api } from '../../src/lib/api';

vi.mock('../../src/components/CanonicalMeshPreview', () => ({ default: () => <div /> }));
vi.mock('../../src/components/EpitopeMolstarViewer', () => ({ default: () => <div /> }));
vi.mock('../../src/components/MolstarViewer', () => ({ default: () => <div /> }));

describe('OpenDDEBackboneDesignControls (v2-CO)', () => {
    it('pins opendde_v2_co checkpoint and rejects v1 hydration', () => {
        const draft = hydrateOpenDDEBackboneDesignDraft({ opendde_checkpoint: 'opendde_v1', opendde_target_lengths: '80,120' });
        expect(draft.opendde_checkpoint).toBe('opendde_v2_co');
        expect(draft.opendde_preserve_original_unk_cif).toBe(true);
        const payload = buildOpenDDEBackboneDesignPayload(draft);
        expect(payload.pcad_backend).toBe('opendde_co');
        expect(payload.opendde_checkpoint).toBe('opendde_v2_co');
        expect(payload.opendde_target_lengths).toBe('80,120');
        expect(JSON.stringify(payload).toLowerCase()).not.toContain('opendde_v1');
    });

    it('supports paired multi-chain masked design, live entity legend, constraints, ligand SDF, NA notice, and runtime toggles', async () => {
        let latest: Record<string, unknown> = {
            opendde_design_task: 'binder_design',
            opendde_target_sequence: 'MKTAYIAKQRQ',
            opendde_target_ligand_sdf: 'inputs/lig.sdf',
            opendde_masked_chains: [
                { sequence: 'EVQLXXXXWGQG', polymer_type: 'protein', count: 1, name: 'VH' },
                { sequence: 'DIQMXXXXFGQG', polymer_type: 'protein', count: 1, name: 'VL' },
            ],
            distance_constraint: {
                pair: [{ left: [{ entity: 1, copy: 1 }], right: [{ entity: 3, copy: 1 }], max_distance: 10 }],
            },
            opendde_layernorm_type: 'fast_layernorm',
            opendde_use_template: true,
        };
        const validDraft = hydrateOpenDDEBackboneDesignDraft(latest);
        expect(validateOpenDDEBackboneDesignDraft(validDraft)).toEqual([]);
        const built = buildOpenDDEBackboneDesignPayload(validDraft);
        expect(built.opendde_masked_chains).toHaveLength(2);
        expect(built.opendde_target_ligand_sdf).toBe('inputs/lig.sdf');
        expect(built.opendde_layernorm_type).toBe('fast_layernorm');
        expect(built.opendde_use_template).toBe(true);

        const badConstraintDraft = hydrateOpenDDEBackboneDesignDraft({
            ...latest,
            distance_constraint: {
                pair: [{ left: [{ entity: 1, copy: 1 }], right: [{ entity: 9, copy: 1 }], max_distance: 40 }],
            },
        });
        const constraintErrs = validateOpenDDEBackboneDesignDraft(badConstraintDraft);
        expect(constraintErrs.some((e) => e.includes('32'))).toBe(true);
        expect(constraintErrs.some((e) => e.includes('unresolved entity endpoint'))).toBe(true);

        let renderer: ReactTestRenderer | undefined;
        try {
            await act(async () => {
                renderer = create(<OpenDDEBackboneDesignControls value={latest} onChange={(next) => { latest = next; }} />);
            });
            const extractText = (node: unknown): string => {
                if (typeof node === 'string' || typeof node === 'number') return String(node);
                if (Array.isArray(node)) return node.map(extractText).join('');
                if (node && typeof node === 'object' && 'children' in node) return extractText((node as { children: unknown }).children);
                return '';
            };
            const legend = renderer!.root.findByProps({ 'data-testid': 'opendde-backbone-entity-legend' });
            const legendText = extractText(legend);
            expect(legendText).toContain('Entity 1: Target protein');
            expect(legendText).toContain('Entity 2: Target ligand');
            expect(legendText).toContain('Entity 3: VH');
            expect(legendText).toContain('Entity 4: VL');
            expect(renderer!.root.findByProps({ 'aria-label': 'Target ligand file' }).props.value).toBe('inputs/lig.sdf');
            expect(renderer!.root.findByProps({ 'aria-label': 'Browse target ligand file' })).toBeTruthy();
            expect(renderer!.root.findByProps({ 'aria-label': 'OpenDDE LayerNorm backend' }).props.value).toBe('fast_layernorm');

            const polySelect = renderer!.root.findByProps({ 'aria-label': 'Masked chain 1 polymer' });
            await act(async () => {
                polySelect.props.onChange({ target: { value: 'rna' } });
                renderer!.update(<OpenDDEBackboneDesignControls value={latest} onChange={(next) => { latest = next; }} />);
            });
            const note = renderer!.root.findByProps({ role: 'note' });
            expect(extractText(note)).toContain('Nucleic-acid masked backbones');
        } finally {
            await act(async () => renderer?.unmount());
        }
    });

    it('validates task requirements and CP/kernel compatibility', () => {
        const badBinder = hydrateOpenDDEBackboneDesignDraft({ opendde_design_task: 'binder_design' });
        expect(validateOpenDDEBackboneDesignDraft(badBinder).length).toBeGreaterThan(0);
        const goodBinder = hydrateOpenDDEBackboneDesignDraft({
            opendde_design_task: 'binder_design',
            opendde_target_sequence: 'NLYIQWLKDGGPSSGRPPPS',
            opendde_target_lengths: '30',
        });
        expect(validateOpenDDEBackboneDesignDraft(goodBinder)).toEqual([]);
        const badCp = hydrateOpenDDEBackboneDesignDraft({ opendde_cp_size: 2, opendde_kernel_mode: '0' });
        expect(validateOpenDDEBackboneDesignDraft(badCp).length).toBeGreaterThan(0);
    });

    it('mounts controls, keeps advanced panels collapsed by default, and emits updated payload', async () => {
        let latest: Record<string, unknown> = {};
        let renderer: ReactTestRenderer | undefined;
        try {
            await act(async () => {
                renderer = create(<OpenDDEBackboneDesignControls value={latest} onChange={(next) => { latest = next; }} />);
            });
            const details = renderer!.root.findAllByType('details');
            expect(details.length).toBeGreaterThanOrEqual(3);
            expect(details.every((node) => !node.props.open)).toBe(true);
            const taskSelect = renderer!.root.findByProps({ 'aria-label': 'OpenDDE design task' });
            await act(async () => {
                taskSelect.props.onChange({ target: { value: 'binder_design' } });
            });
            expect(latest.opendde_design_task).toBe('binder_design');
            expect(latest.opendde_checkpoint).toBe('opendde_v2_co');
        } finally {
            await act(async () => renderer?.unmount());
        }
    });

    it('selects OpenDDE v2-CO in ProteinModificationTemplate, mounts controls via GenerationEditor -> OtherDeNovoSettings, and emits valid request', async () => {
        const previousAdapter = api.defaults.adapter;
        const ok = (data: unknown, config: any = {}) => ({ data, status: 200, statusText: 'OK', headers: {}, config });
        api.defaults.adapter = async (config: any) => {
            const url = String(config.url ?? '');
            if (url === '/api/models/protein_modification_experimental') return ok({ engine_references: {} }, config);
            if (url === '/api/execution-targets') return ok([], config);
            if (url === '/api/shape-blueprint/settings') return ok({}, config);
            if (url.endsWith('/geometries')) return ok({ geometries: [] }, config);
            if (url.includes('/sequence-settings/')) return ok({ engine: 'proteinmpnn', initial_values: {}, contextual_defaults: {}, params: [] }, config);
            if (url.includes('/system')) return ok({ gpus: [], gpu_error: null }, config);
            return ok({}, config);
        };
        const container = document.createElement('div');
        document.body.appendChild(container);
        const root: Root = createRoot(container);
        const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const drafts: Array<Record<string, unknown>> = [];
        const settle = async () => {
            await Promise.resolve();
            await Promise.resolve();
        };
        try {
            await domAct(async () => {
                root.render(
                    <QueryClientProvider client={queryClient}>
                        <MemoryRouter>
                            <ProteinModificationTemplate
                                onBack={() => {}}
                                initialValues={{ generator: 'disco', job_name: 'co_ui_test', target_lengths: '100' }}
                                onDraftChange={(draft) => { drafts.push(draft); }}
                            />
                        </MemoryRouter>
                    </QueryClientProvider>,
                );
                await settle();
            });

            const engineLabel = [...container.querySelectorAll('label')].find((el) => el.textContent?.trim().startsWith('Engine'));
            expect(engineLabel).toBeTruthy();
            const engineSelect = engineLabel!.querySelector('select') as HTMLSelectElement;
            const engineOptions = [...engineSelect.options].map((opt) => ({ value: opt.value, text: opt.text }));
            expect(engineOptions).toContainEqual({ value: 'opendde_co', text: 'OpenDDE v2-CO' });

            await domAct(async () => {
                Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!.call(engineSelect, 'opendde_co');
                engineSelect.dispatchEvent(new Event('change', { bubbles: true }));
                await settle();
            });

            expect(container.textContent).not.toContain('No native editor registered');
            expect(container.textContent).not.toContain('DISCO experiment');
            expect(container.querySelector('[data-testid="opendde-backbone-design-controls"]')).not.toBeNull();

            const goalLabel = [...container.querySelectorAll('label')].find((el) => el.textContent?.trim().startsWith('Goal'));
            expect(goalLabel).toBeTruthy();
            const goalValues = [...goalLabel!.querySelector('select')!.options].map((opt) => opt.value);
            expect(goalValues).toEqual(['unconditional', 'motif_scaffolding', 'binder_design']);

            const latestInitial = drafts.at(-1) as Record<string, any>;
            expect(latestInitial?.native_job_request).toMatchObject({
                model_id: 'protein_modification_experimental',
                mode: 'de_novo_design',
                params: {
                    generator: 'opendde_co',
                    pcad_backend: 'opendde_co',
                    opendde_checkpoint: 'opendde_v2_co',
                    opendde_design_task: 'unconditional',
                },
            });
            expect(latestInitial.native_job_request.params.pcad_opendde_co_settings_json).toMatchObject({
                pcad_backend: 'opendde_co',
                opendde_checkpoint: 'opendde_v2_co',
            });
            expect(latestInitial.native_job_request.params).not.toHaveProperty('disco_experiment');
            expect(latestInitial.native_job_request.params).not.toHaveProperty('laproteina_preset');

            const taskSelect = container.querySelector('select[aria-label="OpenDDE design task"]') as HTMLSelectElement;
            expect(taskSelect).not.toBeNull();
            await domAct(async () => {
                Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!.call(taskSelect, 'binder_design');
                taskSelect.dispatchEvent(new Event('change', { bubbles: true }));
                await settle();
            });
            expect((drafts.at(-1) as Record<string, any>)?.native_job_request).toBeNull();

            const targetSeqInput = container.querySelector('input[aria-label="Target protein sequence"]') as HTMLInputElement;
            expect(targetSeqInput).not.toBeNull();
            await domAct(async () => {
                Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(targetSeqInput, 'NLYIQWLKDGGPSSGRPPPS');
                targetSeqInput.dispatchEvent(new Event('input', { bubbles: true }));
                await settle();
            });

            const latestBinder = drafts.at(-1) as Record<string, any>;
            expect(latestBinder?.native_job_request).toMatchObject({
                model_id: 'protein_modification_experimental',
                mode: 'de_novo_design',
                params: {
                    generator: 'opendde_co',
                    pcad_backend: 'opendde_co',
                    pcad_task: 'binder_design',
                    opendde_design_task: 'binder_design',
                    opendde_target_sequence: 'NLYIQWLKDGGPSSGRPPPS',
                    opendde_checkpoint: 'opendde_v2_co',
                },
            });
            expect(latestBinder.native_job_request.params.pcad_opendde_co_settings_json).toMatchObject({
                opendde_design_task: 'binder_design',
                opendde_target_sequence: 'NLYIQWLKDGGPSSGRPPPS',
            });
        } finally {
            await domAct(async () => {
                root.unmount();
            });
            queryClient.clear();
            container.remove();
            api.defaults.adapter = previousAdapter;
        }
    });

    it('preserves newly added masked chains, TFG rigid rows, constraints, and explicit clears in controlled state', async () => {
        let latestValue: Record<string, unknown> = { opendde_design_task: 'binder_design', opendde_target_sequence: 'MKTAYIAKQRQ' };
        function ControlledHarness() {
            const [val, setVal] = React.useState<Record<string, unknown>>(latestValue);
            return (
                <OpenDDEBackboneDesignControls
                    value={val}
                    onChange={(next) => {
                        latestValue = next;
                        setVal(next);
                    }}
                />
            );
        }
        const container = document.createElement('div');
        document.body.appendChild(container);
        const root: Root = createRoot(container);
        const findButton = (label: string) => [...container.querySelectorAll('button')].find((b) => b.textContent?.trim() === label) as HTMLButtonElement;
        try {
            await domAct(async () => {
                root.render(<ControlledHarness />);
            });

            await domAct(async () => {
                findButton('Add masked chain').click();
            });
            const seq1 = container.querySelector('input[aria-label=' + JSON.stringify('Masked chain 1 sequence') + ']') as HTMLInputElement;
            expect(seq1).not.toBeNull();
            await domAct(async () => {
                Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(seq1, 'EVQLXXXXWGQG');
                seq1.dispatchEvent(new Event('input', { bubbles: true }));
            });
            expect(latestValue.opendde_masked_chains).toHaveLength(1);

            await domAct(async () => {
                findButton('Remove chain 1').click();
            });
            expect(latestValue).not.toHaveProperty('opendde_masked_chains');

            const sdfInput = container.querySelector('input[aria-label=' + JSON.stringify('Target ligand file') + ']') as HTMLInputElement;
            await domAct(async () => {
                Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(sdfInput, 'inputs/lig.sdf');
                sdfInput.dispatchEvent(new Event('input', { bubbles: true }));
            });
            expect(latestValue.opendde_target_ligand_sdf).toBe('inputs/lig.sdf');
            await domAct(async () => {
                Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(sdfInput, '');
                sdfInput.dispatchEvent(new Event('input', { bubbles: true }));
            });
            expect(latestValue).not.toHaveProperty('opendde_target_ligand_sdf');

            await domAct(async () => {
                findButton('Add site constraint').click();
            });
            await domAct(async () => {
                findButton('Add TFG rigid override').click();
            });
            await domAct(async () => {
                findButton('Add TFG contact').click();
            });
            expect(latestValue.distance_constraint).toBeTruthy();
            expect(latestValue.opendde_tfg_rigid).toEqual(['']);
            expect(latestValue.constraint).toBeTruthy();

            await domAct(async () => {
                findButton('Remove site constraint 1').click();
            });
            await domAct(async () => {
                findButton('Remove TFG rigid override 1').click();
            });
            await domAct(async () => {
                findButton('Remove TFG contact 1').click();
            });
            expect(latestValue).not.toHaveProperty('distance_constraint');
            expect(latestValue).not.toHaveProperty('opendde_tfg_rigid');
            expect(latestValue).not.toHaveProperty('constraint');
        } finally {
            await domAct(async () => {
                root.unmount();
            });
            container.remove();
        }
    });
});
