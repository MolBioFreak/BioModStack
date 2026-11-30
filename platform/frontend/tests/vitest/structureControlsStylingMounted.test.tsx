import React, { act, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/lib/api';
import { BoltzChemistryControls, type BoltzConstraint, type BoltzProperty } from '../../src/components/BoltzChemistryControls';
import { Esmfold2ChemistryControls, type Esmfold2Bond, type Esmfold2ComponentSettings, type Esmfold2Distogram } from '../../src/components/Esmfold2ChemistryControls';
import { StructureReorchestratePanel } from '../../src/components/dashboard/StructureReorchestratePanel';
import { deriveStructureReorchestrateSettings, type StructureReorchestrateSettings } from '../../src/components/dashboard/reorchestrateStructureSettings';
import type { ProtenixComponent } from '../../src/components/protenixChemistry';

vi.mock('../../src/components/useLiveGpuCatalog', () => ({
    useLiveGpuCatalog: () => ({ gpuOptions: [], isLoading: false, isError: false }),
}));

let host: HTMLDivElement;
let root: Root;
let client: QueryClient;

async function settle() {
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 10));
    });
}

async function setControlValue(el: HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement, value: string) {
    const proto = el instanceof HTMLSelectElement
        ? HTMLSelectElement.prototype
        : el instanceof HTMLTextAreaElement
            ? HTMLTextAreaElement.prototype
            : HTMLInputElement.prototype;
    await act(async () => {
        Object.getOwnPropertyDescriptor(proto, 'value')!.set!.call(el, value);
        el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }));
    });
}

beforeEach(() => {
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);
    client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } } });
    vi.spyOn(api, 'get').mockResolvedValue({ data: { providers: {} } } as any);
});

afterEach(async () => {
    await act(async () => root.unmount());
    client.clear();
    host.remove();
    vi.restoreAllMocks();
});

describe('dark BMS styling and contract parity for structure controls', () => {
    it('styles BoltzChemistryControls with dark BMS classes while preserving every aria-label and callback', async () => {
        const componentPatches: Array<{ key: string; patch: Partial<ProtenixComponent> }> = [];
        const constraintsUpdates: BoltzConstraint[][] = [];
        const propertyUpdates: BoltzProperty[][] = [];
        let latestSeed = '42';

        const components: ProtenixComponent[] = [
            { id: 'A', type: 'protein', name: 'Target', sequence: 'ACDEFG', count: 1, modifications: [{ position: 2, ccd: 'SEP' } as any] },
            { id: 'L', type: 'ligand', name: 'ATP', ccd: 'ATP' },
        ];
        const constraints: BoltzConstraint[] = [
            { bond: { atom1: ['A', 1, 'CA'], atom2: ['L', 1, 'C1'] } },
            { contact: { token1: ['A', 2], token2: ['L', 1], max_distance: 5, force: true } },
            { pocket: { binder: 'L', contacts: [['A', 3]], max_distance: 6, force: false } },
        ];
        const properties: BoltzProperty[] = [{ affinity: { binder: 'L' } }];

        await act(async () => {
            root.render(
                <BoltzChemistryControls
                    components={components}
                    onComponentChange={(key, patch) => componentPatches.push({ key, patch })}
                    constraints={constraints}
                    onConstraintsChange={(next) => constraintsUpdates.push(next)}
                    properties={properties}
                    onPropertiesChange={(next) => propertyUpdates.push(next)}
                    seed={latestSeed}
                    onSeedChange={(value) => { latestSeed = value; }}
                />,
            );
        });

        const details = host.querySelector('details')!;
        expect(details.className).toContain('rounded-xl');
        expect(details.className).toContain('border-slate-700');
        expect(details.className).toContain('bg-slate-900/50');
        const fieldsets = [...host.querySelectorAll('fieldset')];
        expect(fieldsets.length).toBeGreaterThanOrEqual(5);
        for (const fs of fieldsets) {
            expect(fs.className).toContain('border-slate-700/70');
            expect(fs.className).toContain('bg-slate-950/40');
            expect(fs.className).toContain('rounded-lg');
        }

        const seedInput = host.querySelector<HTMLInputElement>('[aria-label="Boltz seed"]')!;
        expect(seedInput.className).toContain('bg-slate-900');
        expect(seedInput.className).toContain('border-slate-600');
        expect(seedInput.className).toContain('text-slate-100');
        await setControlValue(seedInput, '99');
        expect(latestSeed).toBe('99');

        const requiredAriaLabels = [
            'Boltz entity 1 name',
            'Boltz entity 1 count',
            'Boltz entity 1 copy IDs',
            'Boltz entity 1 cyclic',
            'Boltz entity 1 modification 1 position',
            'Boltz entity 1 modification 1 CCD',
            'Boltz entity 1 MSA mode',
            'Boltz entity 1 MSA path',
            'Boltz entity 2 CCD',
            'Boltz bond 1 atom1 chain',
            'Boltz contact 2 token1 chain',
            'Boltz constraint 2 max distance',
            'Boltz constraint 2 force',
            'Boltz pocket 3 binder',
            'Boltz affinity 1 ligand',
        ];
        for (const label of requiredAriaLabels) {
            expect(host.querySelector(`[aria-label="${label}"]`), label).toBeTruthy();
        }

        const addBondBtn = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Add Boltz bond')!;
        await act(async () => addBondBtn.click());
        expect(constraintsUpdates.at(-1)).toHaveLength(4);

        const addAffinityBtn = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Add explicit affinity ligand')!;
        await act(async () => addAffinityBtn.click());
        expect(propertyUpdates.at(-1)).toHaveLength(2);

        const ccdInput = host.querySelector<HTMLInputElement>('[aria-label="Boltz entity 2 CCD"]')!;
        await setControlValue(ccdInput, 'GTP,MG');
        expect(componentPatches.at(-1)?.patch).toEqual({ ccd: ['GTP', 'MG'] });
    });

    it('styles Esmfold2ChemistryControls with dark BMS classes while preserving every aria-label and callback', async () => {
        const componentPatches: Array<{ key: string; patch: Partial<ProtenixComponent> }> = [];
        const settingsUpdates: Array<{ key: string; value: Esmfold2ComponentSettings }> = [];
        const bondUpdates: Esmfold2Bond[][] = [];
        const distogramUpdates: Esmfold2Distogram[][] = [];

        const components: ProtenixComponent[] = [
            { id: 'A', type: 'protein', name: 'Enzyme', sequence: 'ACDEFG', count: 1 },
            { id: 'L', type: 'ligand', name: 'Lig', ccd: ['ATP'] as any },
        ];
        const settings: Record<string, Esmfold2ComponentSettings> = {
            A: { modifications: [{ position: 0, ccd: 'MSE' }], msa: { sequences: ['ACDEFG'] }, msa_path: 'inputs/a.a3m' },
        };
        const bonds: Esmfold2Bond[] = [{ chain_id1: 'A', res_idx1: 0, atom_idx1: 1, chain_id2: 'L', res_idx2: 0, atom_idx2: 2 }];
        const distograms: Esmfold2Distogram[] = [{ chain_id: 'A', distogram: [[1.5]] }];

        await act(async () => {
            root.render(
                <Esmfold2ChemistryControls
                    components={components}
                    settings={settings}
                    onComponentChange={(key, patch) => componentPatches.push({ key, patch })}
                    onChange={(key, value) => settingsUpdates.push({ key, value })}
                    bonds={bonds}
                    onBondsChange={(next) => bondUpdates.push(next)}
                    distograms={distograms}
                    onDistogramsChange={(next) => distogramUpdates.push(next)}
                />,
            );
        });

        const details = host.querySelector('details')!;
        expect(details.className).toContain('rounded-xl');
        expect(details.className).toContain('border-slate-700');
        expect(details.className).toContain('bg-slate-900/50');
        for (const fs of [...host.querySelectorAll('fieldset')]) {
            expect(fs.className).toContain('border-slate-700/70');
            expect(fs.className).toContain('bg-slate-950/40');
            expect(fs.className).toContain('rounded-lg');
        }

        const textarea = host.querySelector<HTMLTextAreaElement>('[aria-label="ESMFold2 entity 1 MSA sequences"]')!;
        expect(textarea.className).toContain('bg-slate-900');
        expect(textarea.className).toContain('border-slate-600');
        expect(textarea.className).toContain('text-slate-100');

        const requiredAriaLabels = [
            'ESMFold2 entity 1 count',
            'ESMFold2 entity 1 copy IDs',
            'ESMFold2 entity 1 modification 1 position',
            'ESMFold2 entity 1 modification 1 CCD',
            'ESMFold2 entity 1 MSA mode',
            'ESMFold2 entity 1 MSA sequences',
            'ESMFold2 entity 1 MSA path',
            'ESMFold2 entity 2 CCD',
            'ESMFold2 bond 1 chain_id1',
            'ESMFold2 bond 1 atom_idx2',
            'ESMFold2 distogram 1 chain',
            'ESMFold2 distogram 1 row 1 column 1',
        ];
        for (const label of requiredAriaLabels) {
            expect(host.querySelector(`[aria-label="${label}"]`), label).toBeTruthy();
        }

        await setControlValue(host.querySelector<HTMLInputElement>('[aria-label="ESMFold2 entity 1 MSA path"]')!, 'inputs/new.a3m');
        expect(settingsUpdates.at(-1)?.value.msa_path).toBe('inputs/new.a3m');

        await setControlValue(host.querySelector<HTMLInputElement>('[aria-label="ESMFold2 entity 2 CCD"]')!, 'NAD,ZN');
        expect(componentPatches.at(-1)?.patch).toEqual({ ccd: ['NAD', 'ZN'] });

        const addBondBtn = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Add ESMFold2 bond')!;
        await act(async () => addBondBtn.click());
        expect(bondUpdates.at(-1)).toHaveLength(2);

        const addDistoBtn = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Add ESMFold2 distogram')!;
        await act(async () => addDistoBtn.click());
        expect(distogramUpdates.at(-1)).toHaveLength(2);
    });

    it('styles Neurosnap API identically to ColabFold API and removes legacy Local search disabled and MSA preset controls in StructureReorchestratePanel', async () => {
        let currentSettings: StructureReorchestrateSettings = deriveStructureReorchestrateSettings({
            model_id: 'boltz2',
            mode: 'predict',
            params: { msa_provider: 'colabfold_api' },
        });

        function Harness() {
            const [settings, setSettings] = useState(currentSettings);
            currentSettings = settings;
            return (
                <QueryClientProvider client={client}>
                    <StructureReorchestratePanel settings={settings} onChange={setSettings} />
                </QueryClientProvider>
            );
        }

        await act(async () => {
            root.render(<Harness />);
        });
        await settle();

        const colabfoldBtn = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'ColabFold API')!;
        const neurosnapBtn = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Neurosnap API')!;
        expect(colabfoldBtn).toBeTruthy();
        expect(neurosnapBtn).toBeTruthy();

        // Removed legacy controls
        expect(host.textContent).not.toContain('Local search disabled');
        expect(host.textContent).not.toContain('Local search is disabled');
        expect(host.textContent).not.toContain('MSA preset');

        // Matching base pill styling and active/inactive state
        for (const token of ['rounded-md', 'px-3', 'py-2', 'text-sm', 'transition-colors']) {
            expect(colabfoldBtn.className).toContain(token);
            expect(neurosnapBtn.className).toContain(token);
        }
        expect(colabfoldBtn.getAttribute('aria-pressed')).toBe('true');
        expect(colabfoldBtn.className).toContain('bg-cyan-500/20');
        expect(neurosnapBtn.getAttribute('aria-pressed')).toBe('false');
        expect(neurosnapBtn.className).toContain('text-slate-300');

        // Switching to Neurosnap API flips highlight identically
        await act(async () => {
            neurosnapBtn.click();
        });
        await settle();
        expect(currentSettings.msaProvider).toBe('neurosnap_api');
        expect(neurosnapBtn.getAttribute('aria-pressed')).toBe('true');
        expect(neurosnapBtn.className).toContain('bg-cyan-500/20');
        expect(colabfoldBtn.getAttribute('aria-pressed')).toBe('false');
        expect(colabfoldBtn.className).toContain('text-slate-300');
    });
});
