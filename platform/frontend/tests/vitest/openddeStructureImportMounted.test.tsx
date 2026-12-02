import React, { act as domAct } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { AxiosAdapter, InternalAxiosRequestConfig } from 'axios';
import { describe, expect, it } from 'vitest';
import { OpenDDEChemistryControls } from '../../src/components/OpenDDEChemistryControls';
import {
    DEFAULT_OPENDDE_SETTINGS,
    buildOpenDDEParams,
    openddeSettingsErrors,
    prepareImportedOpenDDERoster,
    toOpenDDESequenceEntries,
    type OpenDDEComponent,
} from '../../src/components/openddeChemistry';
import { api, type StructureToOpenDDEJsonResponse } from '../../src/lib/api';

describe('OpenDDE Structure Import, LayerNorm, Templates & RNA MSA UI (Items 4 & 5)', () => {
    it('validates fast_layernorm, supplied templatesPath, and RNA MSA dependency', () => {
        const okSettings = {
            ...DEFAULT_OPENDDE_SETTINGS,
            opendde_layernorm_type: 'fast_layernorm' as const,
            opendde_use_template: true,
            opendde_use_rna_msa: true,
            opendde_use_msa: true,
            opendde_msa_backend: 'colabfold_api' as const,
        };
        expect(openddeSettingsErrors(okSettings)).toEqual([]);
        const params = buildOpenDDEParams(okSettings);
        expect(params.opendde_layernorm_type).toBe('fast_layernorm');
        expect(params.opendde_use_template).toBe(true);
        expect(params.opendde_use_rna_msa).toBe(true);

        const badRna = { ...okSettings, opendde_use_msa: false };
        expect(openddeSettingsErrors(badRna).some((e) => e.includes('opendde_use_rna_msa'))).toBe(true);

        const entries = toOpenDDESequenceEntries([
            { id: 'A', type: 'protein', sequence: 'ACDEFG', count: 1, templatesPath: 'inputs/hits.hhr' },
            { id: 'B', type: 'rna', sequence: 'ACGUGCA', count: 1, unpairedMsaPath: 'inputs/rna.a3m' },
        ]);
        expect((entries[0].proteinChain as Record<string, unknown>).templatesPath).toBe('inputs/hits.hhr');
        expect((entries[1].rnaSequence as Record<string, unknown>).unpairedMsaPath).toBe('inputs/rna.a3m');
    });

    it('mounts OpenDDEChemistryControls, exposes LayerNorm/templates/RNA MSA controls, and imports PDB/mmCIF via /api/opendde/structure-to-json', async () => {
        const previousAdapter = api.defaults.adapter;
        const postCalls: Array<{ url: string; body: unknown }> = [];
        const ok = (data: unknown, config: InternalAxiosRequestConfig) => ({ data, status: 200, statusText: 'OK', headers: {}, config });
        const mockAdapter: AxiosAdapter = async (config) => {
            const url = String(config.url ?? '');
            if (url === '/api/opendde/structure-to-json') {
                const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data;
                postCalls.push({ url, body });
                const response: StructureToOpenDDEJsonResponse = {
                    name: 'imported_complex',
                    source_path: body.file_path,
                    altloc: body.altloc,
                    assembly_id: body.assembly_id,
                    include_discont_poly_poly_bonds: Boolean(body.include_discont_poly_poly_bonds),
                    entity_count: 2,
                    covalent_bond_count: 1,
                    complex_components: [
                        { id: 'A', type: 'protein', sequence: 'ACDEFG', count: 1, modifications: [{ ptmType: 'CCD_SEP', ptmPosition: 2 }] },
                        { id: 'B', type: 'ligand', ccd: 'CCD_ZN', count: 1 },
                    ],
                    covalent_bonds: [
                        { entity1: 1, copy1: 1, position1: 2, atom1: 'SG', entity2: 2, copy2: 1, position2: 1, atom2: 'ZN' },
                    ],
                    native_json: { name: 'imported_complex', sequences: [] },
                };
                return ok(response, config);
            }
            if (url === '/api/models/opendde') return ok({ data: { modes: [] } }, config);
            return ok({}, config);
        };
        api.defaults.adapter = mockAdapter;

        const container = document.createElement('div');
        document.body.appendChild(container);
        const root: Root = createRoot(container);
        const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        let settings = { ...DEFAULT_OPENDDE_SETTINGS };
        const components: OpenDDEComponent[] = [
            { id: 'A', type: 'protein', sequence: 'ACDEFG', count: 1 },
            { id: 'B', type: 'rna', sequence: 'ACGU', count: 1 },
        ];
        let imported: StructureToOpenDDEJsonResponse | null = null;
        const settle = async () => {
            await Promise.resolve();
            await Promise.resolve();
        };
        const render = () => (
            <QueryClientProvider client={queryClient}>
                <OpenDDEChemistryControls
                    settings={settings}
                    onSettingsChange={(next) => { settings = next; }}
                    components={components}
                    onComponentChange={() => {}}
                    bonds={[]}
                    onBondsChange={() => {}}
                    onDistanceConstraintChange={() => {}}
                    onTfgConstraintChange={() => {}}
                    onImportStructure={(res) => { imported = res; }}
                />
            </QueryClientProvider>
        );
        try {
            await domAct(async () => {
                root.render(render());
                await settle();
            });

            expect(container.querySelector('select[aria-label="OpenDDE LayerNorm backend"]')).not.toBeNull();
            expect(container.querySelector('input[aria-label="OpenDDE use supplied templates"]')).not.toBeNull();
            expect(container.querySelector('input[aria-label="OpenDDE use supplied RNA MSA"]')).not.toBeNull();
            expect(container.querySelector('input[aria-label="OpenDDE entity 1 templatesPath"]')).not.toBeNull();
            expect(container.querySelector('input[aria-label="OpenDDE entity 2 unpairedMsaPath"]')).not.toBeNull();

            const pathInput = container.querySelector('input[aria-label="OpenDDE import structure path"]') as HTMLInputElement;
            expect(pathInput).not.toBeNull();
            const discontCb = container.querySelector('input[aria-label="OpenDDE import discontinuous polymer bonds"]') as HTMLInputElement;
            await domAct(async () => {
                Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(pathInput, 'inputs/demo.cif');
                pathInput.dispatchEvent(new Event('input', { bubbles: true }));
                discontCb.click();
                await settle();
            });
            const importBtn = [...container.querySelectorAll('button')].find((b) => b.textContent?.includes('Import Structure into OpenDDE Entities')) as HTMLButtonElement;
            expect(importBtn).toBeTruthy();
            await domAct(async () => {
                importBtn.click();
                await settle();
            });
            expect(postCalls).toHaveLength(1);
            expect(postCalls[0].body).toMatchObject({
                file_path: 'inputs/demo.cif',
                altloc: 'first',
                include_discont_poly_poly_bonds: true,
            });
            expect(imported).not.toBeNull();
            const roster = prepareImportedOpenDDERoster(imported!.complex_components, imported!.covalent_bonds);
            expect(roster?.primary.sequence).toBe('ACDEFG');
            expect(roster?.others).toHaveLength(1);
            expect(roster?.bonds).toHaveLength(1);
        } finally {
            await domAct(async () => { root.unmount(); });
            queryClient.clear();
            container.remove();
            api.defaults.adapter = previousAdapter;
        }
    });
});
