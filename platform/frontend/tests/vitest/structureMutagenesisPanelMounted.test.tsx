import React, { act, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { StructureResidueStrip } from '../../src/components/StructureResidueStrip';
import { StructureMutagenesisPanel } from '../../src/components/StructureMutagenesisPanel';
import type { Chain, Residue } from '../../src/utils/pdbUtils';
import { applyManualMutations, variantsToCsv, type VariantSequence } from '../../src/utils/mutationUtils';

const KABAT_CHAIN: Chain = {
    id: 'H',
    sequence: 'MGAYWK',
    length: 6,
    residues: [
        { chainId: 'H', resNum: -2, resName: 'MET', aa: 'M', seqIndex: 1 },
        { chainId: 'H', resNum: 100, resName: 'GLY', aa: 'G', seqIndex: 2 },
        { chainId: 'H', resNum: 100, iCode: 'A', resName: 'ALA', aa: 'A', seqIndex: 3 },
        { chainId: 'H', resNum: 100, iCode: 'B', resName: 'TYR', aa: 'Y', seqIndex: 4 },
        { chainId: 'H', resNum: 101, resName: 'TRP', aa: 'W', seqIndex: 5 },
        { chainId: 'H', resNum: 105, resName: 'LYS', aa: 'K', seqIndex: 6 },
    ],
};

let host: HTMLDivElement;
let root: Root;

function findButton(matcher: string | RegExp): HTMLButtonElement {
    const match = [...host.querySelectorAll('button')].find((btn) => {
        const text = btn.textContent?.trim() ?? '';
        return typeof matcher === 'string' ? text === matcher : matcher.test(text);
    });
    if (!match) {
        const available = [...host.querySelectorAll('button')].map((b) => b.textContent?.trim());
        throw new Error(`Button not found for ${String(matcher)}. Available: ${JSON.stringify(available)}`);
    }
    return match;
}

async function clickEl(el: Element, init: MouseEventInit = {}) {
    await act(async () => {
        el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, ...init }));
    });
}

async function setControlValue(
    el: HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement,
    value: string,
) {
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
});

afterEach(async () => {
    await act(async () => {
        root.unmount();
    });
    host.remove();
    vi.restoreAllMocks();
});

describe('StructureResidueStrip', () => {
    it('supports 1-based numbering, click toggle, Shift+Click ranges (forward & reverse), focus callback, clear, and dark BMS overflow styling', async () => {
        const focusEvents: Array<{ seqIndex: number; aa: string; residue?: Residue }> = [];
        let latestSelection = new Set<number>();
        let formSubmitted = false;

        function StripHarness() {
            const [selected, setSelected] = useState<Set<number>>(() => new Set());
            latestSelection = selected;
            return (
                <form
                    onSubmit={(e) => {
                        e.preventDefault();
                        formSubmitted = true;
                    }}
                >
                    <StructureResidueStrip
                        sequence="MGAYWKVLDT"
                        chainId="B"
                        selectedPositions={selected}
                        onSelectionChange={setSelected}
                        onResidueFocus={(info) => focusEvents.push(info)}
                    />
                </form>
            );
        }

        await act(async () => {
            root.render(<StripHarness />);
        });

        const container = host.querySelector('[data-testid="structure-residue-strip"]')!;
        expect(container.className).toContain('overflow-x-hidden');
        expect(container.className).toContain('bg-slate-900/50');
        expect(host.textContent).toContain('Chain B');
        expect(host.textContent).toContain('10 residues');
        expect(host.textContent).toContain('0 selected');

        const stripGrid = host.querySelector('[role="group"]')!;
        expect(stripGrid.className).toContain('flex-wrap');
        expect(stripGrid.className).toContain('max-h-44');
        expect(stripGrid.className).toContain('overflow-y-auto');
        expect(stripGrid.className).toContain('overflow-x-hidden');

        const resButtons = [...host.querySelectorAll<HTMLButtonElement>('button[data-seq-index]')];
        expect(resButtons).toHaveLength(10);
        for (const btn of resButtons) {
            expect(btn.type).toBe('button');
            expect(btn.getAttribute('aria-pressed')).toBe('false');
        }
        expect(resButtons[0].getAttribute('data-author-res')).toBe('1');
        expect(resButtons[0].title).toBe('M1 (seq 1)');
        expect(resButtons[9].getAttribute('data-author-res')).toBe('10');
        expect(resButtons[9].title).toBe('T10 (seq 10)');

        // Single click toggles residue 2 on
        await clickEl(resButtons[1]);
        expect([...latestSelection].sort((a, b) => a - b)).toEqual([2]);
        expect(resButtons[1].getAttribute('aria-pressed')).toBe('true');
        expect(focusEvents.at(-1)).toEqual({ seqIndex: 2, aa: 'G', residue: undefined });

        // Shift+Click selects inclusive range 2..5
        await clickEl(resButtons[4], { shiftKey: true });
        expect([...latestSelection].sort((a, b) => a - b)).toEqual([2, 3, 4, 5]);
        expect(host.querySelector('[data-testid="residue-strip-selected-count"]')?.textContent).toBe('4 selected');
        expect(focusEvents.at(-1)).toEqual({ seqIndex: 5, aa: 'W', residue: undefined });

        // Single click toggles residue 5 off
        await clickEl(resButtons[4]);
        expect([...latestSelection].sort((a, b) => a - b)).toEqual([2, 3, 4]);
        expect(resButtons[4].getAttribute('aria-pressed')).toBe('false');

        // Reverse Shift+Click range 8 -> 6
        await clickEl(resButtons[7]);
        await clickEl(resButtons[5], { shiftKey: true });
        expect([...latestSelection].sort((a, b) => a - b)).toEqual([2, 3, 4, 6, 7, 8]);

        // Clear selection
        await clickEl(findButton('Clear selection'));
        expect([...latestSelection]).toEqual([]);
        expect(host.querySelector('[data-testid="residue-strip-selected-count"]')?.textContent).toBe('0 selected');
        expect(formSubmitted).toBe(false);
    });

    it('renders author numbering with negative offsets, insertion codes, gaps, and falls back on sequence mismatch', async () => {
        const focused: Array<{ seqIndex: number; aa: string; residue?: Residue }> = [];
        const onSelectionChange = vi.fn();

        await act(async () => {
            root.render(
                <StructureResidueStrip
                    chain={KABAT_CHAIN}
                    sequence={KABAT_CHAIN.sequence}
                    selectedPositions={new Set([3])}
                    onSelectionChange={onSelectionChange}
                    onResidueFocus={(info) => focused.push(info)}
                />,
            );
        });

        const resButtons = [...host.querySelectorAll<HTMLButtonElement>('button[data-seq-index]')];
        expect(resButtons.map((b) => b.getAttribute('data-seq-index'))).toEqual(['1', '2', '3', '4', '5', '6']);
        expect(resButtons.map((b) => b.getAttribute('data-author-res'))).toEqual(['-2', '100', '100A', '100B', '101', '105']);
        expect(resButtons[0].title).toBe('M-2 (seq 1)');
        expect(resButtons[2].title).toBe('A100A (seq 3)');
        expect(resButtons[2].getAttribute('aria-pressed')).toBe('true');

        // Author-number ticks include offset start, insertion codes, and gap jump
        const ticks = [...host.querySelectorAll('[data-tick]')].map((el) => el.getAttribute('data-tick'));
        expect(ticks).toContain('-2');
        expect(ticks).toContain('100');
        expect(ticks).toContain('100A');
        expect(ticks).toContain('100B');
        expect(ticks).toContain('105');

        await clickEl(resButtons[2]);
        expect(focused[0]).toEqual({
            seqIndex: 3,
            aa: 'A',
            residue: KABAT_CHAIN.residues[2],
        });

        // Sequence mismatch falls back to 1-based numbering
        await act(async () => {
            root.render(
                <StructureResidueStrip
                    chain={KABAT_CHAIN}
                    sequence="ACDEFG"
                    selectedPositions={new Set()}
                    onSelectionChange={onSelectionChange}
                />,
            );
        });

        const fallbackButtons = [...host.querySelectorAll<HTMLButtonElement>('button[data-seq-index]')];
        expect(fallbackButtons.map((b) => b.getAttribute('data-author-res'))).toEqual(['1', '2', '3', '4', '5', '6']);
        expect(fallbackButtons[2].title).toBe('D3 (seq 3)');
    });
});

describe('StructureMutagenesisPanel', () => {
    it('starts collapsed by default with chain/selection/staged badges and expands cleanly on summary click', async () => {
        const initialVariant = applyManualMutations(KABAT_CHAIN.sequence, [
            { position: 1, from: 'M', to: 'V', type: 'substitution' },
        ]);

        await act(async () => {
            root.render(
                <StructureMutagenesisPanel
                    baseSequence={KABAT_CHAIN.sequence}
                    chainId="H"
                    activeChain={KABAT_CHAIN}
                    selectedPositions={new Set([2, 4])}
                    onSelectedPositionsChange={vi.fn()}
                    onApplyVariantsToBatch={vi.fn()}
                    initialVariants={[initialVariant]}
                />,
            );
        });

        const details = host.querySelector('details')!;
        expect(details.open).toBe(false);
        expect(details.className).toContain('rounded-xl');
        expect(details.className).toContain('border-slate-700');
        expect(details.className).toContain('bg-slate-900/50');

        const summary = details.querySelector('summary')!;
        expect(summary.textContent).toContain('Chain H');
        expect(summary.textContent).toContain('2 selected');
        expect(summary.textContent).toContain('1 staged');
        expect(host.querySelectorAll('[role="tab"]')).toHaveLength(0);

        await clickEl(summary);
        expect(details.open).toBe(true);
        const tabs = [...host.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
        expect(tabs.map((t) => t.textContent?.trim())).toEqual(['Manual', 'SSM', 'Alanine Scan', 'Random Library']);
        for (const btn of host.querySelectorAll('button')) {
            expect(btn.type).toBe('button');
        }

        // Collapse and re-open preserves staged state
        await clickEl(summary);
        expect(details.open).toBe(false);
        await clickEl(summary);
        expect(details.open).toBe(true);
        expect(host.querySelector('[data-testid="staged-variants-count"]')?.textContent).toBe('1');
    });

    it('handles Manual quick point edits from focusedResidue, author-numbered specs, custom names, and inline role=alert errors without window.alert', async () => {
        const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => undefined);
        const appliedCalls: Array<{ variants: VariantSequence[]; mode: 'replace' | 'append' }> = [];
        let formSubmitted = false;

        function IntegratedHarness() {
            const [selected, setSelected] = useState<Set<number>>(() => new Set());
            const [focused, setFocused] = useState<{ seqIndex: number; aa: string; residue?: Residue } | null>(null);
            return (
                <form
                    onSubmit={(e) => {
                        e.preventDefault();
                        formSubmitted = true;
                    }}
                >
                    <StructureResidueStrip
                        chain={KABAT_CHAIN}
                        sequence={KABAT_CHAIN.sequence}
                        selectedPositions={selected}
                        onSelectionChange={setSelected}
                        onResidueFocus={setFocused}
                    />
                    <StructureMutagenesisPanel
                        baseSequence={KABAT_CHAIN.sequence}
                        chainId="H"
                        activeChain={KABAT_CHAIN}
                        selectedPositions={selected}
                        onSelectedPositionsChange={setSelected}
                        focusedResidue={focused}
                        onApplyVariantsToBatch={(variants, mode) => appliedCalls.push({ variants, mode })}
                        defaultOpen={true}
                    />
                </form>
            );
        }

        await act(async () => {
            root.render(<IntegratedHarness />);
        });

        // Click A100A (seqIndex 3) in residue strip -> prefills quick point editor
        const a100aButton = host.querySelector<HTMLButtonElement>('button[data-author-res="100A"]')!;
        await clickEl(a100aButton);
        expect(host.querySelector('[data-testid="quick-focused-residue"]')?.textContent).toContain('A100A');
        expect(host.querySelector<HTMLInputElement>('[aria-label="Quick point position"]')!.value).toBe('3');

        // Pick G via quick AA button, test Append to Spec, and stage single-point variant
        const quickGBtn = host.querySelector<HTMLButtonElement>('button[data-quick-aa="G"]')!;
        await clickEl(quickGBtn);
        await clickEl(findButton('Add Mutation to Spec'));
        const specInput = host.querySelector<HTMLInputElement>('[aria-label="Manual mutation specification"]')!;
        expect(specInput.value).toBe('A100AG');
        await setControlValue(specInput, '');
        await clickEl(findButton('Stage Point Variant'));

        expect(host.querySelector('[data-testid="staged-variants-count"]')?.textContent).toBe('1');
        expect(host.textContent).toContain('MGGYWK');

        // Multi-mutation spec using author numbering (negative offset + chain prefix + insertion codes) + custom name
        const nameInput = host.querySelector<HTMLInputElement>('[aria-label="Custom variant name"]')!;
        await setControlValue(specInput, 'M-2V, H:A100AG, Y100BF');
        await setControlValue(nameInput, 'cdr_triple');
        await clickEl(findButton('Add Variant'));

        expect(host.querySelector('[data-testid="staged-variants-count"]')?.textContent).toBe('2');
        expect(host.textContent).toContain('cdr_triple');
        expect(host.textContent).toContain('VGGFWK');

        // Bad WT residue -> inline role=alert error, zero window.alert
        await setControlValue(specInput, 'K100AV');
        await clickEl(findButton('Add Variant'));
        const alertEl = host.querySelector('[role="alert"]')!;
        expect(alertEl).not.toBeNull();
        expect(alertEl.textContent).toMatch(/Wild-type mismatch/i);
        expect(host.querySelector('[data-testid="staged-variants-count"]')?.textContent).toBe('2');
        expect(alertSpy).not.toHaveBeenCalled();

        // No-op mutation -> inline role=alert error
        await setControlValue(specInput, 'M-2M');
        await clickEl(findButton('Add Variant'));
        expect(host.querySelector('[role="alert"]')?.textContent).toMatch(/No-op/i);
        expect(alertSpy).not.toHaveBeenCalled();

        // Apply to batch verifies exact variants
        await clickEl(findButton('Replace Sequence Batch (2)'));
        expect(appliedCalls).toHaveLength(1);
        expect(appliedCalls[0].mode).toBe('replace');
        expect(appliedCalls[0].variants.map((v) => v.sequence)).toEqual(['MGGYWK', 'VGGFWK']);
        expect(appliedCalls[0].variants[1].name).toBe('cdr_triple');
        expect(formSubmitted).toBe(false);
    });

    it('generates 19*k SSM variants, supports AA filters, per-row remove, Replace/Append callbacks, and Clear Variants', async () => {
        const appliedCalls: Array<{ variants: VariantSequence[]; mode: 'replace' | 'append' }> = [];

        await act(async () => {
            root.render(
                <StructureMutagenesisPanel
                    baseSequence="MAKGV"
                    chainId="A"
                    selectedPositions={new Set([1, 3])}
                    onSelectedPositionsChange={vi.fn()}
                    onApplyVariantsToBatch={(variants, mode) => appliedCalls.push({ variants, mode })}
                    defaultOpen={true}
                />,
            );
        });

        await clickEl(findButton('SSM'));
        expect(host.querySelector('[data-testid="ssm-preview-count"]')?.textContent).toContain('38');

        await clickEl(findButton('Generate SSM Library'));
        expect(host.querySelector('[data-testid="staged-variants-count"]')?.textContent).toBe('38');

        await clickEl(findButton('Replace Sequence Batch (38)'));
        expect(appliedCalls).toHaveLength(1);
        expect(appliedCalls[0].mode).toBe('replace');
        expect(appliedCalls[0].variants).toHaveLength(38);
        expect(new Set(appliedCalls[0].variants.map((v) => v.sequence)).size).toBe(38);
        expect(appliedCalls[0].variants.some((v) => v.sequence === 'MAKGV')).toBe(false);

        // Remove one row, then Append to Batch
        const firstRemoveBtn = host.querySelector<HTMLButtonElement>('button[aria-label^="Remove variant "]')!;
        await clickEl(firstRemoveBtn);
        expect(host.querySelector('[data-testid="staged-variants-count"]')?.textContent).toBe('37');

        await clickEl(findButton('Append to Batch (37)'));
        expect(appliedCalls).toHaveLength(2);
        expect(appliedCalls[1].mode).toBe('append');
        expect(appliedCalls[1].variants).toHaveLength(37);

        // Allowed & blocked AA filtering via normalizeAminoAcids
        await setControlValue(host.querySelector<HTMLInputElement>('[aria-label="SSM allowed amino acids"]')!, 'a, g, v');
        await setControlValue(host.querySelector<HTMLInputElement>('[aria-label="SSM blocked amino acids"]')!, 'v');
        expect(host.querySelector('[data-testid="ssm-preview-count"]')?.textContent).toContain('4');
        await clickEl(findButton('Generate SSM Library'));
        expect(host.querySelector('[data-testid="staged-variants-count"]')?.textContent).toBe('4');

        await clickEl(findButton('Clear Variants'));
        expect(host.querySelector('[data-testid="staged-variants-count"]')?.textContent).toBe('0');
    });

    it('generates Alanine Scan libraries with and without Alanine-to-Glycine fallback', async () => {
        const appliedCalls: Array<{ variants: VariantSequence[]; mode: 'replace' | 'append' }> = [];

        await act(async () => {
            root.render(
                <StructureMutagenesisPanel
                    baseSequence="MAKG"
                    chainId="A"
                    selectedPositions={new Set()}
                    onSelectedPositionsChange={vi.fn()}
                    onApplyVariantsToBatch={(variants, mode) => appliedCalls.push({ variants, mode })}
                    defaultOpen={true}
                />,
            );
        });

        await clickEl(findButton('Alanine Scan'));
        expect(host.querySelector('[data-testid="alanine-preview-count"]')?.textContent).toContain('3');

        // Without Ala -> Gly
        await clickEl(findButton('Generate Alanine Scan'));
        await clickEl(findButton('Replace Sequence Batch (3)'));
        expect(appliedCalls[0].variants.map((v) => v.name)).toEqual(['ala_M1A', 'ala_K3A', 'ala_G4A']);
        expect(appliedCalls[0].variants.map((v) => v.sequence)).toEqual(['AAKG', 'MAAG', 'MAKA']);

        // Enable Mutate existing Alanine (A) to Glycine (G)
        const alaToggle = host.querySelector<HTMLInputElement>('[aria-label="Mutate existing Alanine (A) to Glycine (G)"]')!;
        await clickEl(alaToggle);
        expect(alaToggle.checked).toBe(true);
        expect(host.querySelector('[data-testid="alanine-preview-count"]')?.textContent).toContain('4');

        await clickEl(findButton('Generate Alanine Scan'));
        await clickEl(findButton('Replace Sequence Batch (4)'));
        expect(appliedCalls[1].variants.map((v) => v.name)).toEqual(['ala_M1A', 'ala_A2G', 'ala_K3A', 'ala_G4A']);
        expect(appliedCalls[1].variants.map((v) => v.sequence)).toEqual(['AAKG', 'MGKG', 'MAAG', 'MAKA']);

        // Region scoping with Ala->Gly disabled again
        await clickEl(alaToggle);
        await setControlValue(host.querySelector<HTMLInputElement>('[aria-label="Alanine scan regions"]')!, '2-3');
        await clickEl(findButton('Generate Alanine Scan'));
        await clickEl(findButton('Replace Sequence Batch (1)'));
        expect(appliedCalls[2].variants.map((v) => v.name)).toEqual(['ala_K3A']);
    });

    it('generates seeded deterministic Random Library, handles overlapping ranges safely, and shows inline notice when search space is exhausted', async () => {
        const appliedCalls: Array<{ variants: VariantSequence[]; mode: 'replace' | 'append' }> = [];

        await act(async () => {
            root.render(
                <StructureMutagenesisPanel
                    baseSequence="ACDEFGHIKLMNPQRSTVWY"
                    chainId="A"
                    selectedPositions={new Set()}
                    onSelectedPositionsChange={vi.fn()}
                    onApplyVariantsToBatch={(variants, mode) => appliedCalls.push({ variants, mode })}
                    defaultOpen={true}
                />,
            );
        });

        await clickEl(findButton('Random Library'));
        const regionInput = host.querySelector<HTMLInputElement>('[aria-label="Random library regions"]')!;
        const countInput = host.querySelector<HTMLInputElement>('[aria-label="Variant count"]')!;
        const minInput = host.querySelector<HTMLInputElement>('[aria-label="Min mutations per variant"]')!;
        const maxInput = host.querySelector<HTMLInputElement>('[aria-label="Max mutations per variant"]')!;
        const strategySelect = host.querySelector<HTMLSelectElement>('[aria-label="Substitution strategy"]')!;
        const seedInput = host.querySelector<HTMLInputElement>('[aria-label="Deterministic seed"]')!;

        await setControlValue(regionInput, '1-10');
        await setControlValue(countInput, '8');
        await setControlValue(minInput, '2');
        await setControlValue(maxInput, '3');
        await setControlValue(strategySelect, 'conservative');
        await setControlValue(seedInput, '12345');

        await clickEl(findButton('Generate Random Library'));
        await clickEl(findButton('Replace Sequence Batch (8)'));
        const runA = appliedCalls[0].variants;

        await clickEl(findButton('Clear Variants'));
        await clickEl(findButton('Generate Random Library'));
        await clickEl(findButton('Replace Sequence Batch (8)'));
        const runB = appliedCalls[1].variants;
        expect(runA).toEqual(runB);

        await setControlValue(seedInput, '99999');
        await clickEl(findButton('Generate Random Library'));
        await clickEl(findButton('Replace Sequence Batch (8)'));
        const runC = appliedCalls[2].variants;
        expect(runC.map((v) => v.sequence)).not.toEqual(runA.map((v) => v.sequence));

        // Overlapping ranges (1-2, 2-1) with requested 4 mutations/variant terminate cleanly with 2 mutations each
        await setControlValue(regionInput, '1-2, 2-1');
        await setControlValue(countInput, '10');
        await setControlValue(minInput, '4');
        await setControlValue(maxInput, '4');
        await setControlValue(strategySelect, 'random');
        await setControlValue(seedInput, '7');
        await clickEl(findButton('Generate Random Library'));
        await clickEl(findButton('Replace Sequence Batch (10)'));
        const overlapRun = appliedCalls[3].variants;
        expect(overlapRun).toHaveLength(10);
        expect(new Set(overlapRun.map((v) => v.sequence)).size).toBe(10);
        for (const variant of overlapRun) {
            expect(variant.mutations).toHaveLength(2);
        }

        // Single position has at most 19 unique single mutants; requesting 50 shows inline status notice
        await setControlValue(regionInput, '1');
        await setControlValue(countInput, '50');
        await setControlValue(minInput, '1');
        await setControlValue(maxInput, '1');
        await setControlValue(seedInput, '42');
        await clickEl(findButton('Generate Random Library'));
        expect(host.querySelector('[data-testid="staged-variants-count"]')?.textContent).toBe('19');
        const statusEl = host.querySelector('[role="status"]')!;
        expect(statusEl).not.toBeNull();
        expect(statusEl.textContent).toContain('19 of 50');
    });

    it('exports staged variants as valid RFC 4180 CSV via variantsToCsv', async () => {
        const variants: VariantSequence[] = [
            applyManualMutations(
                'MAKG',
                [
                    { position: 1, from: 'M', to: 'V', type: 'substitution' },
                    { position: 3, from: 'K', to: 'E', type: 'substitution' },
                ],
                'var, "quoted"',
            ),
            applyManualMutations('MAKG', [{ position: 4, from: 'G', to: 'A', type: 'substitution' }]),
        ];

        let capturedBlob: Blob | null = null;
        const createUrlSpy = vi.spyOn(URL, 'createObjectURL').mockImplementation((obj: Blob | MediaSource) => {
            capturedBlob = obj as Blob;
            return 'blob:mutagenesis-csv-test';
        });
        const anchorClickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);

        await act(async () => {
            root.render(
                <StructureMutagenesisPanel
                    baseSequence="MAKG"
                    chainId="H"
                    selectedPositions={new Set()}
                    onSelectedPositionsChange={vi.fn()}
                    onApplyVariantsToBatch={vi.fn()}
                    initialVariants={variants}
                    defaultOpen={true}
                />,
            );
        });

        await clickEl(findButton('Export CSV'));
        expect(createUrlSpy).toHaveBeenCalledTimes(1);
        expect(anchorClickSpy).toHaveBeenCalledTimes(1);
        expect(capturedBlob).not.toBeNull();

        const csvText = await new Promise<string>((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result ?? ''));
            reader.onerror = () => reject(reader.error);
            reader.readAsText(capturedBlob!);
        });
        expect(csvText).toBe(variantsToCsv(variants));
        expect(csvText.split('\n')[0]).toBe('name,mutations,mutation_count,sequence');
        expect(csvText).toContain('"var, ""quoted""",M1V;K3E,2,VAEG');
    });

    it('combines selectedPositions with author-numbered regions in SSM and syncs/clears selection via onSelectedPositionsChange', async () => {
        let latestSelection = new Set<number>([1]);

        function SelectionHarness() {
            const [selected, setSelected] = useState<Set<number>>(() => new Set([1]));
            latestSelection = selected;
            return (
                <StructureMutagenesisPanel
                    baseSequence={KABAT_CHAIN.sequence}
                    chainId="H"
                    activeChain={KABAT_CHAIN}
                    selectedPositions={selected}
                    onSelectedPositionsChange={setSelected}
                    onApplyVariantsToBatch={vi.fn()}
                    defaultOpen={true}
                />
            );
        }

        await act(async () => {
            root.render(<SelectionHarness />);
        });

        await clickEl(findButton('SSM'));
        // Selected position 1 (M-2) + author region 100A-101 (seqIndex 3, 4, 5) => 4 unique positions => 4 * 19 = 76 variants
        const ssmRegionsInput = host.querySelector<HTMLInputElement>('[aria-label="SSM regions"]')!;
        await setControlValue(ssmRegionsInput, '100A-101');
        expect(host.querySelector('[data-testid="ssm-preview-count"]')?.textContent).toContain('4 target positions');
        expect(host.querySelector('[data-testid="ssm-preview-count"]')?.textContent).toContain('76');

        await clickEl(findButton('Sync Regions to Selection'));
        expect([...latestSelection].sort((a, b) => a - b)).toEqual([1, 3, 4, 5]);

        await clickEl(findButton('Generate SSM Library'));
        expect(host.querySelector('[data-testid="staged-variants-count"]')?.textContent).toBe('76');

        await clickEl(findButton('Clear selected'));
        expect([...latestSelection]).toEqual([]);
    });
});
