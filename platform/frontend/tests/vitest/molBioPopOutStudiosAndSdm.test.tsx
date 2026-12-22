import React, { act, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/lib/api';
import type { SdmDesignResponse, SdmSaveResponse } from '../../src/lib/api/molbioSdm';
import { PopOutStudioModal } from '../../src/components/MolBioToolkit/studio/PopOutStudioModal';
import { CanvasSelectionHud } from '../../src/components/MolBioToolkit/studio/CanvasSelectionHud';
import { StudioSessionProvider, useStudioSession } from '../../src/components/MolBioToolkit/studio/StudioSessionContext';
import { CanvasBioLinterBar, scanInternalTypeIisSites } from '../../src/components/MolBioToolkit/studio/CanvasBioLinterBar';
import { VirtualGelCanvas } from '../../src/components/MolBioToolkit/studio/VirtualGelCanvas';
import { PrimerSequenceTab } from '../../src/components/MolBioToolkit/panels/primer/PrimerSequenceTab';
import { PrimerQcTab } from '../../src/components/MolBioToolkit/panels/primer/PrimerQcAndLibraryTabs';
import { GoldenGatePartsEditor } from '../../src/components/MolBioToolkit/panels/golden-gate/GoldenGatePartsEditor';
import { GoldenGateFidelityResults } from '../../src/components/MolBioToolkit/panels/golden-gate/GoldenGateDesignResults';
import { GoldenGateWorkflowControls, initialWorkflow, preparationChoices } from '../../src/components/MolBioToolkit/panels/golden-gate/GoldenGateWorkflowControls';
import GoldenGateWorkflowWorkspace from '../../src/components/MolBioToolkit/panels/golden-gate/GoldenGateWorkflowWorkspace';
import { MutagenesisPanel } from '../../src/components/MolBioToolkit/panels/MutagenesisPanel';
import { DigestPanel } from '../../src/components/MolBioToolkit/panels/DigestPanel';
import { PCRPanel } from '../../src/components/MolBioToolkit/panels/PCRPanel';
import { RnaStructurePanel } from '../../src/components/MolBioToolkit/panels/RnaStructurePanel';
import type { SequenceData } from '../../src/components/MolBioToolkit/types';
import type { RestrictionDigestSimulation } from '../../src/lib/restrictionAnalysis';

vi.mock('../../src/components/experiments/GlobalExperimentContext', () => ({
    useGlobalExperimentContext: () => ({
        workspaces: [],
        workspaceId: null,
        globalExperimentId: null,
        domainExperimentId: null,
        stateRevisionId: null,
        updateQueryParams: vi.fn(),
        contextHref: (path: string) => path,
    }),
}));

const DEFAULT_TM_SETTINGS = {
    algorithm: 'nn_santalucia_hicks_2004' as const,
    salt_correction: 'owczarzy_2008' as const,
    primer_concentration_nM: 250,
    template_concentration_nM: 0,
    na_mM: 50,
    k_mM: 0,
    tris_mM: 0,
    mg_mM: 1.5,
    dntps_mM: 0.6,
    dmso_percent: 0,
    formamide_percent: 0,
    self_complementary: false,
};

function setInputValue(input: HTMLInputElement | HTMLTextAreaElement, value: string) {
    const proto = input instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value')!.set!;
    setter.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
}

function setSelectValue(select: HTMLSelectElement, value: string) {
    const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!;
    setter.call(select, value);
    select.dispatchEvent(new Event('change', { bubbles: true }));
}

function findButton(root: ParentNode, text: string): HTMLButtonElement | undefined {
    return Array.from(root.querySelectorAll('button')).find((b) => b.textContent?.includes(text));
}

afterEach(() => {
    vi.restoreAllMocks();
});

describe('Lane 1D: Pop-Out Studios, SDM UI, Canvas Linter, Virtual Gel & Panel Fixes', () => {
    it('opens and closes PopOutStudioModal via button & Escape, restoring focus to invoker', async () => {
        const host = document.createElement('div');
        document.body.append(host);
        const root = createRoot(host);

        function Harness() {
            const [open, setOpen] = useState(false);
            return (
                <div>
                    <button type="button" data-testid="invoker" onClick={() => setOpen(true)}>
                        Open Cloning Studio
                    </button>
                    <PopOutStudioModal
                        open={open}
                        studioId="cloning"
                        title="Cloning Studio"
                        onClose={() => setOpen(false)}
                    >
                        <p>Studio body content</p>
                    </PopOutStudioModal>
                </div>
            );
        }

        try {
            await act(async () => {
                root.render(<Harness />);
            });

            const invoker = host.querySelector<HTMLButtonElement>('[data-testid="invoker"]')!;
            expect(document.body.querySelector('[data-popout-studio="cloning"]')).toBeNull();

            await act(async () => {
                invoker.focus();
                invoker.click();
            });
            expect(document.body.querySelector('[data-popout-studio="cloning"]')).not.toBeNull();
            expect(document.body.textContent).toContain('Studio body content');

            // Close with Escape
            await act(async () => {
                window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
            });
            expect(document.body.querySelector('[data-popout-studio="cloning"]')).toBeNull();
            expect(document.activeElement).toBe(invoker);

            // Reopen and close via Close button
            await act(async () => {
                invoker.click();
            });
            const closeBtn = document.body.querySelector<HTMLButtonElement>('button[aria-label="Close Cloning Studio"]');
            expect(closeBtn).not.toBeNull();
            await act(async () => {
                closeBtn!.click();
            });
            expect(document.body.querySelector('[data-popout-studio="cloning"]')).toBeNull();
        } finally {
            await act(async () => root.unmount());
            host.remove();
        }
    });

    it('preserves per-tab studio drafts across close and reopen in StudioSessionProvider', async () => {
        const host = document.createElement('div');
        document.body.append(host);
        const root = createRoot(host);

        function DraftHarness() {
            const [open, setOpen] = useState(true);
            const session = useStudioSession();
            const draft = session.getDraft('ws-1');
            return (
                <div>
                    <button type="button" data-testid="toggle-studio" onClick={() => setOpen((v) => !v)}>
                        Toggle Studio
                    </button>
                    <PopOutStudioModal open={open} studioId="primers" title="Mutagenesis" onClose={() => setOpen(false)}>
                        <input
                            aria-label="Draft mutant name"
                            value={draft.sdmDraft?.mutantName ?? ''}
                            onChange={(e) => session.updateDraft('ws-1', {
                                sdmDraft: {
                                    strategy: 'q5',
                                    hostOrganism: 'ecoli',
                                    targetTmC: 60,
                                    edits: [],
                                    mutantName: e.target.value,
                                    description: '',
                                    savePrimers: true,
                                    designResult: null,
                                },
                            })}
                        />
                    </PopOutStudioModal>
                </div>
            );
        }

        try {
            await act(async () => {
                root.render(
                    <StudioSessionProvider>
                        <DraftHarness />
                    </StudioSessionProvider>,
                );
            });

            const input = document.body.querySelector<HTMLInputElement>('input[aria-label="Draft mutant name"]')!;
            await act(async () => {
                setInputValue(input, 'pET28a_Y67H_draft');
            });

            const toggle = host.querySelector<HTMLButtonElement>('[data-testid="toggle-studio"]')!;
            await act(async () => { toggle.click(); });
            expect(document.body.querySelector('[data-popout-studio="primers"]')).toBeNull();

            await act(async () => { toggle.click(); });
            const reopenedInput = document.body.querySelector<HTMLInputElement>('input[aria-label="Draft mutant name"]')!;
            expect(reopenedInput.value).toBe('pET28a_Y67H_draft');
        } finally {
            await act(async () => root.unmount());
            host.remove();
        }
    });

    it('supports extended optional per-tab draft slots in StudioSessionProvider', async () => {
        const host = document.createElement('div');
        document.body.append(host);
        const root = createRoot(host);

        function ExtendedDraftHarness() {
            const session = useStudioSession();
            const draft = session.getDraft('ws-ext');
            return (
                <div>
                    <button
                        type="button"
                        data-testid="save-ext"
                        onClick={() => session.updateDraft('ws-ext', {
                            digestExcludedKeys: ['grp-1', 'grp-2'],
                            cloningBasketDraft: { enzyme: 'BsaI', fragments: 3 },
                            rnaResult: { mfe: -5.2 },
                        })}
                    >
                        Save Extended
                    </button>
                    <div data-testid="ext-out">
                        {JSON.stringify({
                            digestExcludedKeys: draft.digestExcludedKeys,
                            cloningBasketDraft: draft.cloningBasketDraft,
                            rnaResult: draft.rnaResult,
                        })}
                    </div>
                </div>
            );
        }

        try {
            await act(async () => {
                root.render(
                    <StudioSessionProvider>
                        <ExtendedDraftHarness />
                    </StudioSessionProvider>,
                );
            });
            await act(async () => {
                host.querySelector<HTMLButtonElement>('[data-testid="save-ext"]')!.click();
            });
            const parsed = JSON.parse(host.querySelector('[data-testid="ext-out"]')!.textContent || '{}');
            expect(parsed.digestExcludedKeys).toEqual(['grp-1', 'grp-2']);
            expect(parsed.cloningBasketDraft).toEqual({ enzyme: 'BsaI', fragments: 3 });
            expect(parsed.rnaResult).toEqual({ mfe: -5.2 });
        } finally {
            await act(async () => root.unmount());
            host.remove();
        }
    });

    it('scans internal Type IIS sites in CanvasBioLinterBar (advisory only) and launches Cloning Studio', async () => {
        const hits = scanInternalTypeIisSites('AAAGGTCTCCCGAAGACTTT', false);
        expect(hits.find((h) => h.enzyme === 'BsaI')?.count).toBe(1);
        expect(hits.find((h) => h.enzyme === 'BbsI')?.count).toBe(1);
        expect(hits.find((h) => h.enzyme === 'BsmBI')?.count).toBe(0);

        const onOpenCloningStudio = vi.fn();
        const host = document.createElement('div');
        document.body.append(host);
        const root = createRoot(host);
        try {
            await act(async () => {
                root.render(
                    <CanvasBioLinterBar
                        sequence="AAAGGTCTCCCGAAGACTTT"
                        sequenceType="dna"
                        circular={true}
                        onOpenCloningStudio={onOpenCloningStudio}
                    />,
                );
            });
            expect(host.textContent).toContain('BsaI');
            expect(host.textContent).toContain('1×');
            expect(host.textContent).toContain('BbsI');
            const btn = findButton(host, 'Open Cloning Studio');
            expect(btn).toBeDefined();
            await act(async () => { btn!.click(); });
            expect(onOpenCloningStudio).toHaveBeenCalledTimes(1);
        } finally {
            await act(async () => root.unmount());
            host.remove();
        }
    });

    it('renders interactive bands in VirtualGelCanvas and syncs band clicks with selected fragments', async () => {
        const onToggle = vi.fn();
        const host = document.createElement('div');
        document.body.append(host);
        const root = createRoot(host);
        try {
            await act(async () => {
                root.render(
                    <VirtualGelCanvas
                        fragments={[
                            { fragmentIndex: 0, lengthBp: 3200 },
                            { fragmentIndex: 1, lengthBp: 850 },
                        ]}
                        sampleLabel="EcoRI+BamHI"
                        selectedFragmentIndices={[0]}
                        onToggleFragment={onToggle}
                    />,
                );
            });
            const bands = host.querySelectorAll('[data-gel-band]');
            expect(bands.length).toBe(2);
            expect(host.querySelector('[data-gel-band="0"]')?.getAttribute('data-selected')).toBe('true');
            expect(host.querySelector('[data-gel-band="1"]')?.getAttribute('data-selected')).toBe('false');

            await act(async () => {
                host.querySelector<SVGGElement>('[data-gel-band="1"]')?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
            });
            expect(onToggle).toHaveBeenCalledWith(1);
        } finally {
            await act(async () => root.unmount());
            host.remove();
        }
    });

    it('runs MutagenesisPanel Q5 & QuikChange design, renders REBASE diff, and calls /sdm/design & /sdm/save', async () => {
        const requests: Array<{ url: string; body: Record<string, unknown> }> = [];
        const originalAdapter = api.defaults.adapter;

        const mockDesignResponse: SdmDesignResponse = {
            strategy: 'q5',
            host_organism: 'ecoli',
            mutant_sequence: 'ATGCACAAATAA',
            mutant_length: 12,
            mutant_name: 'pET28a-sfGFP_Y2H',
            is_circular: true,
            remapped_features: [],
            edit_summaries: [
                {
                    index: 0,
                    kind: 'codon_swap',
                    label: 'Y2H (TAC -> CAC)',
                    position_1based: 4,
                    end_1based: 6,
                    wt_bases: 'TAC',
                    mut_bases: 'CAC',
                    mismatches: 1,
                    cds_feature_name: 'sfGFP',
                    cds_impact: 'missense',
                    wt_aa: 'Y',
                    mut_aa: 'H',
                    codon_alternatives: [
                        { codon: 'CAC', aa: 'H', host_freq: 0.43, mismatches: 1, created_sites: ['NcoI'], destroyed_sites: [] },
                    ],
                },
            ],
            primers: [
                {
                    site_label: 'Y2H',
                    strategy: 'q5',
                    forward_name: 'sfGFP_Y2H_Q5_F',
                    forward_sequence: 'CACAAATAAGCGATCGAT',
                    forward_anneal_sequence: 'AAATAAGCGATCGAT',
                    forward_tm_nn: 62.1,
                    forward_length: 18,
                    forward_gc_pct: 44.4,
                    reverse_name: 'sfGFP_Y2H_Q5_R',
                    reverse_sequence: 'CATGCTAGCTAGCTAG',
                    reverse_anneal_sequence: 'CATGCTAGCTAGCTAG',
                    reverse_tm_nn: 61.8,
                    reverse_length: 16,
                    reverse_gc_pct: 50.0,
                    recommended_ta_c: 65.0,
                    quikchange_tm_c: null,
                    forward_hairpin_dg: -0.8,
                    reverse_hairpin_dg: -1.1,
                    forward_homodimer_dg: -2.4,
                    reverse_homodimer_dg: -2.1,
                    heterodimer_dg: -3.2,
                    off_target_sites: { forward: 0, reverse: 0 },
                    warnings: [],
                },
            ],
            restriction_diff: {
                sites_created: [{ enzyme_id: 'NcoI', motif: 'CCATGG', positions_1based: [4], is_type_iis: false }],
                sites_destroyed: [{ enzyme_id: 'EcoRI', motif: 'GAATTC', positions_1based: [4], is_type_iis: false }],
                type_iis_created: [],
            },
            protocol_summary: {
                kit: 'NEB Q5 Site-Directed Mutagenesis (KLD)',
                annealing_temp_c: 65.0,
                extension_time_s: 180,
                steps: ['Run Q5 PCR at Ta 65.0°C', 'Incubate KLD mix 5 min at RT'],
            },
            idt_csv: 'Name,Sequence,Scale,Purification\nsfGFP_Y2H_Q5_F,CACAAATAAGCGATCGAT,25nm,STD\n',
            advisories: [],
        };

        const mockSaveResponse: SdmSaveResponse = {
            operation_id: 'op-sdm-1',
            sequence_id: 'seq-mutant-1',
            revision_id: 'rev-mutant-1',
            mutant_name: 'pET28a-sfGFP_Y2H',
            saved_primer_ids: ['p1', 'p2'],
            design: mockDesignResponse,
            reopen_href: '/designer?molbio_sequence_id=seq-mutant-1',
        };

        api.defaults.adapter = async (config) => {
            const url = String(config.url ?? '');
            const body = config.data ? JSON.parse(String(config.data)) : {};
            requests.push({ url, body });
            if (url === '/api/molbio/sdm/design') {
                return {
                    status: 200,
                    statusText: 'OK',
                    headers: {},
                    config,
                    data: { ...mockDesignResponse, strategy: body.strategy ?? 'q5' },
                };
            }
            if (url === '/api/molbio/sdm/save') {
                return { status: 200, statusText: 'OK', headers: {}, config, data: mockSaveResponse };
            }
            return { status: 200, statusText: 'OK', headers: {}, config, data: {} };
        };

        const onLoadProduct = vi.fn();
        const seqData: SequenceData = {
            name: 'pET28a-sfGFP',
            sequence: 'ATGTACAAATAA',
            circular: true,
            sequenceType: 'dna',
            features: [{ name: 'sfGFP', type: 'CDS', start: 0, end: 12, strand: 1 }],
            primers: [],
        };

        const host = document.createElement('div');
        document.body.append(host);
        const root = createRoot(host);

        try {
            await act(async () => {
                root.render(
                    <MutagenesisPanel
                        sequenceData={seqData}
                        sequenceId="seq-wt-1"
                        parentRevisionId="rev-wt-1"
                        onLoadProduct={onLoadProduct}
                    />,
                );
            });

            // Queue codon swap edit
            const codonInput = host.querySelector<HTMLInputElement>('input[aria-label="Codon index"]')!;
            await act(async () => { setInputValue(codonInput, '2'); });
            const aaSelect = host.querySelector<HTMLSelectElement>('select[aria-label="Target amino acid"]')!;
            await act(async () => { setSelectValue(aaSelect, 'H'); });
            await act(async () => { findButton(host, 'Add Edit to Queue')!.click(); });

            // Run Q5 design
            await act(async () => { findButton(host, 'Design Mutagenesis Primers')!.click(); });
            expect(requests.some((r) => r.url === '/api/molbio/sdm/design' && r.body.strategy === 'q5')).toBe(true);
            expect(host.textContent).toContain('sfGFP_Y2H_Q5_F');
            expect(host.textContent).toContain('+NcoI');
            expect(host.textContent).toContain('−EcoRI');
            expect(host.textContent).toContain('Type IIS safe');

            // Switch to QuikChange and re-design
            await act(async () => { findButton(host, 'QuikChange Overlapping')!.click(); });
            await act(async () => { findButton(host, 'Design Mutagenesis Primers')!.click(); });
            expect(requests.some((r) => r.url === '/api/molbio/sdm/design' && r.body.strategy === 'quikchange')).toBe(true);

            // Explicitly save mutant construct
            await act(async () => { findButton(host, 'Save Mutant Construct')!.click(); });
            expect(requests.some((r) => r.url === '/api/molbio/sdm/save')).toBe(true);
            expect(onLoadProduct).toHaveBeenCalledTimes(1);
            expect(onLoadProduct.mock.calls[0][1]).toBe('seq-mutant-1');
        } finally {
            await act(async () => root.unmount());
            host.remove();
            api.defaults.adapter = originalAdapter;
        }
    });

    it('renders 1-based fragments, derives appliedExcluded from digestSimulation, and surfaces onAnalyzeAll errors in DigestPanel', async () => {
        const mockSimulation = {
            source: { kind: 'molecular_revision', sequence_id: 'seq-1', revision_id: 'rev-1', expected_content_sha256: 'abc', topology: 'circular' },
            selected_enzyme_ids: ['EcoRI'],
            excluded_cleavage_group_ids: ['grp-1'],
            cleavages: [
                { contributor_group_id: 'grp-1', contributing_enzyme_ids: ['EcoRI'], top_boundary: 600 },
                { contributor_group_id: 'grp-2', contributing_enzyme_ids: ['EcoRI'], top_boundary: 1200 },
            ],
            fragments: [
                {
                    fragment_index: 0,
                    reference_span_bp: 1200,
                    top_strand_sequence: 'A'.repeat(1200),
                    source_segments: [[0, 1200]],
                    left_end: { kind: 'five_prime_overhang', overhang_sequence_5to3: 'AATT', enzyme_created: true },
                    right_end: { kind: 'five_prime_overhang', overhang_sequence_5to3: 'AATT', enzyme_created: true },
                    left_cleavage: { contributor_group_id: 'grp-1', contributing_enzyme_ids: ['EcoRI'], top_boundary: 1200 },
                    right_cleavage: { contributor_group_id: 'grp-1', contributing_enzyme_ids: ['EcoRI'], top_boundary: 1200 },
                },
            ],
            warnings: [],
            limitations: [],
        } as unknown as RestrictionDigestSimulation;

        const onAnalyzeAll = vi.fn(async () => {
            throw new Error('Catalog analysis backend offline');
        });

        const host = document.createElement('div');
        document.body.append(host);
        const root = createRoot(host);

        try {
            await act(async () => {
                root.render(
                    <DigestPanel
                        sequenceData={{
                            name: 'pTest',
                            sequence: 'A'.repeat(1200),
                            circular: true,
                            sequenceType: 'dna',
                            moleculeStrandedness: 'double',
                            features: [],
                            primers: [],
                        }}
                        sequenceId="seq-1"
                        onHighlight={vi.fn()}
                        catalog={{ catalog_id: 'cat', catalog_sha256: 'sha', counts: { total: 0 } } as never}
                        catalogRecords={[]}
                        analysis={null}
                        authorityLoading={false}
                        authorityError={null}
                        digestSimulation={mockSimulation}
                        digestLoading={false}
                        digestError={null}
                        onDigestSelectionChange={vi.fn()}
                        onSimulateDigest={vi.fn()}
                        onAnalyzeAll={onAnalyzeAll}
                        onUseInAssembly={vi.fn()}
                    />,
                );
            });

            // 1-based fragment checkbox & label + VirtualGelCanvas rendered on desktop
            expect(host.querySelector('input[aria-label="Use digest fragment 1"]')).not.toBeNull();
            expect(host.textContent).toContain('#1: 1200 bp');
            expect(host.querySelector('[data-virtual-gel="true"]')).not.toBeNull();

            // Re-digest button should be enabled because excluded=[] differs from appliedExcluded=['grp-1']
            const redigestBtn = findButton(host, 'Re-digest with selected sites');
            expect(redigestBtn).toBeDefined();
            expect(redigestBtn!.disabled).toBe(false);

            // onAnalyzeAll error should surface visibly in alert
            await act(async () => {
                findButton(host, 'Analyze full catalog')!.click();
            });
            await vi.waitFor(() => {
                expect(host.textContent).toContain('Catalog analysis backend offline');
            });
        } finally {
            await act(async () => root.unmount());
            host.remove();
        }
    });

    it('keeps PCRPanel preview intact when typing productName', async () => {
        let previewCalls = 0;
        const originalAdapter = api.defaults.adapter;
        api.defaults.adapter = async (config) => {
            if (String(config.url).includes('/api/molbio/pcr')) {
                previewCalls += 1;
                return {
                    status: 200,
                    statusText: 'OK',
                    headers: {},
                    config,
                    data: {
                        sequence: null,
                        product: {
                            sequence: 'ATGCGTACGTAGCTAGCTAG',
                            start: 0,
                            end: 20,
                            length: 20,
                            wraps_origin: false,
                        },
                        message: 'ok',
                        experiment_id: null,
                        experiment_revision_id: null,
                        operation_id: null,
                        reused: false,
                    },
                };
            }
            return { status: 200, statusText: 'OK', headers: {}, config, data: {} };
        };

        const host = document.createElement('div');
        document.body.append(host);
        const root = createRoot(host);

        try {
            await act(async () => {
                root.render(
                    <MemoryRouter>
                        <PCRPanel
                            sequenceData={{
                                name: 'Template',
                                sequence: 'ATGCGTACGTAGCTAGCTAG',
                                circular: false,
                                sequenceType: 'dna',
                                features: [],
                                primers: [],
                            }}
                            sequenceId={null}
                            onHighlight={vi.fn()}
                            tmOptions={null}
                            tmSettings={DEFAULT_TM_SETTINGS}
                            onTmSettingsChange={vi.fn()}
                        />
                    </MemoryRouter>,
                );
            });

            const textInputs = Array.from(host.querySelectorAll<HTMLInputElement>('input[type="text"]'));
            // Forward primer, Reverse primer, Product Name
            await act(async () => {
                setInputValue(textInputs[0], 'ATGCGTACGT');
                setInputValue(textInputs[1], 'CTAGCTAGCT');
            });

            await vi.waitFor(() => {
                expect(host.textContent).toContain('Predicted product:');
                expect(host.textContent).toContain('20 bp');
            }, { timeout: 2000 });
            const callsBeforeRename = previewCalls;

            // Typing Product Name MUST NOT wipe preview or re-trigger preview request
            await act(async () => {
                setInputValue(textInputs[2], 'MyCustomAmplicon');
            });
            await new Promise((r) => setTimeout(r, 320));
            expect(host.textContent).toContain('Predicted product:');
            expect(host.textContent).toContain('20 bp');
            expect(previewCalls).toBe(callsBeforeRename);
        } finally {
            await act(async () => root.unmount());
            host.remove();
            api.defaults.adapter = originalAdapter;
        }
    });

    it('guards RnaStructurePanel against stale fold completions when sequence changes mid-flight', async () => {
        let resolveFirstFold!: (value: unknown) => void;
        const originalAdapter = api.defaults.adapter;
        api.defaults.adapter = async (config) => {
            const url = String(config.url ?? '');
            if (url.includes('/api/molbio/rna-structure/options')) {
                return {
                    status: 200,
                    statusText: 'OK',
                    headers: {},
                    config,
                    data: {
                        defaults: {
                            temperature_c: 37,
                            no_lonely_pairs: false,
                            dangles: 2,
                            gamma: 1,
                            probability_cutoff: 0.02,
                            max_pairs: 800,
                        },
                        limits: {
                            max_global_fold_length: 2000,
                            max_partition_length: 1000,
                            max_bounded_fold_length: 5000,
                            max_bp_span: 500,
                        },
                        shape_methods: ['deigan'],
                    },
                };
            }
            if (url.includes('/api/molbio/rna-structure/fold')) {
                return new Promise((resolve) => {
                    resolveFirstFold = () => resolve({
                        status: 200,
                        statusText: 'OK',
                        headers: {},
                        config,
                        data: {
                            sequence: 'GGGGAAAACCCC',
                            length: 12,
                            circular: false,
                            settings: { temperature_c: 37, no_lonely_pairs: false, dangles: 2, gamma: 1, probability_cutoff: 0.02, max_pairs: 800 },
                            mfe: { dot_bracket: '((((....))))', energy_kcal_mol: -5.2, paired_count: 4 },
                            pair_probabilities: [],
                            bases: [],
                            warnings: [],
                        },
                    });
                });
            }
            return { status: 200, statusText: 'OK', headers: {}, config, data: {} };
        };

        const onStructureResultChange = vi.fn();
        const host = document.createElement('div');
        document.body.append(host);
        const root = createRoot(host);
        const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

        const renderWithSeq = async (seq: string) => {
            await act(async () => {
                root.render(
                    <QueryClientProvider client={queryClient}>
                        <RnaStructurePanel
                            sequenceData={{
                                name: 'TestRNA',
                                sequence: seq,
                                circular: false,
                                sequenceType: 'rna',
                                features: [],
                                primers: [],
                            }}
                            structureResult={null}
                            displayMode="mfe"
                            onDisplayModeChange={vi.fn()}
                            onStructureResultChange={onStructureResultChange}
                            selectedTrackId={null}
                            onSelectedTrackChange={vi.fn()}
                            onAnalysisTracksChange={vi.fn()}
                        />
                    </QueryClientProvider>,
                );
            });
        };

        try {
            await renderWithSeq('GGGGAAAACCCC');
            await vi.waitFor(() => {
                expect(findButton(host, 'Fold + Partition')?.disabled).toBe(false);
            });

            // Start fold for sequence 1
            await act(async () => {
                findButton(host, 'Fold + Partition')!.click();
            });
            expect(resolveFirstFold).toBeDefined();

            // Change sequence BEFORE fold 1 resolves -> aborts/invalidates fold 1
            await renderWithSeq('AAACCCGGGUUU');

            // Resolve stale fold 1 -> MUST be ignored!
            await act(async () => {
                resolveFirstFold(undefined);
                await new Promise((r) => setTimeout(r, 20));
            });
            expect(onStructureResultChange).not.toHaveBeenCalled();
        } finally {
            await act(async () => root.unmount());
            queryClient.clear();
            host.remove();
            api.defaults.adapter = originalAdapter;
        }
    });

    it('traps Tab/Shift+Tab keyboard focus inside PopOutStudioModal and renders sticky footer slot', async () => {
        const host = document.createElement('div');
        document.body.append(host);
        const root = createRoot(host);

        try {
            await act(async () => {
                root.render(
                    <div>
                        <button type="button" data-testid="outside-btn">Outside</button>
                        <PopOutStudioModal
                            open={true}
                            studioId="primer"
                            title="Primer Studio"
                            onClose={vi.fn()}
                            footer={(
                                <div className="flex items-center justify-end gap-2">
                                    <button type="button" data-testid="footer-save">Apply Changes</button>
                                </div>
                            )}
                        >
                            <input aria-label="First modal input" />
                            <button type="button" data-testid="body-action">Run Check</button>
                        </PopOutStudioModal>
                    </div>,
                );
            });

            const dialog = document.body.querySelector<HTMLDivElement>('[data-popout-studio="primer"]')!;
            const footerEl = document.body.querySelector<HTMLElement>('[data-popout-studio-footer="primer"]');
            expect(footerEl).not.toBeNull();
            expect(footerEl!.className).toContain('shrink-0');
            expect(footerEl!.className).toContain('border-t');
            expect(footerEl!.textContent).toContain('Apply Changes');

            const closeBtn = dialog.querySelector<HTMLButtonElement>('button[aria-label="Close Primer Studio"]')!;
            const footerSaveBtn = dialog.querySelector<HTMLButtonElement>('[data-testid="footer-save"]')!;
            const outsideBtn = host.querySelector<HTMLButtonElement>('[data-testid="outside-btn"]')!;

            // Tab from the last focusable descendant (in footer) wraps cleanly to the first focusable descendant (Close button).
            await act(async () => {
                footerSaveBtn.focus();
                window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }));
            });
            expect(document.activeElement).toBe(closeBtn);

            // Shift+Tab from the first focusable descendant wraps back to the last focusable descendant (footer button).
            await act(async () => {
                closeBtn.focus();
                window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true }));
            });
            expect(document.activeElement).toBe(footerSaveBtn);

            // Tab when focus escapes outside pulls focus back inside the modal rather than leaving to background.
            await act(async () => {
                outsideBtn.focus();
                window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }));
            });
            expect(dialog.contains(document.activeElement)).toBe(true);
            expect(document.activeElement).toBe(closeBtn);
        } finally {
            await act(async () => root.unmount());
            host.remove();
        }
    });

    it('computes IUPAC-weighted GC% and fetches debounced Biopython Tm_NN in CanvasSelectionHud', async () => {
        const tmRequests: Array<{ url: string; body: Record<string, unknown> }> = [];
        const originalAdapter = api.defaults.adapter;
        api.defaults.adapter = async (config) => {
            const url = String(config.url ?? '');
            const body = config.data ? JSON.parse(String(config.data)) : {};
            tmRequests.push({ url, body });
            if (url === '/api/molbio/primer-tm/calculate') {
                return {
                    status: 200,
                    statusText: 'OK',
                    headers: {},
                    config,
                    data: [
                        {
                            sequence: 'ATGRYSNNCCGG',
                            sequence_type: 'dna',
                            length: 12,
                            gc_percent: 58.3,
                            tm: 61.4,
                            algorithm: 'nn_santalucia_hicks_2004',
                            algorithm_label: 'SantaLucia & Hicks 2004',
                            salt_correction: 'owczarzy_2008',
                            salt_correction_label: 'Owczarzy 2008',
                            polymer_pairing: 'DNA/DNA',
                            warnings: [],
                        },
                    ],
                };
            }
            return { status: 200, statusText: 'OK', headers: {}, config, data: [] };
        };

        const host = document.createElement('div');
        document.body.append(host);
        const root = createRoot(host);

        try {
            // ATGRYSNNCCGG -> A(0)+T(0)+G(1)+R(0.5)+Y(0.5)+S(1)+N(0.5)+N(0.5)+C(1)+C(1)+G(1)+G(1) = 8 / 12 = 66.7%
            const iupacSeq = 'ATGRYSNNCCGG';
            await act(async () => {
                root.render(
                    <CanvasSelectionHud
                        sequenceData={{
                            name: 'IUPACTest',
                            sequence: iupacSeq,
                            circular: false,
                            sequenceType: 'dna',
                            features: [],
                            primers: [],
                        }}
                        selection={{ start: 0, end: iupacSeq.length }}
                        selectionLength={iupacSeq.length}
                        hasRangeSelection={true}
                        selectionCoordinateLabel="1..12"
                        onOpenPanel={vi.fn()}
                        onClearSelection={vi.fn()}
                    />,
                );
            });

            const hudRoot = host.querySelector<HTMLDivElement>('[data-canvas-selection-hud="true"]')!;
            expect(hudRoot.className).toContain('sticky');
            expect(hudRoot.className).toContain('bottom-0');
            expect(hudRoot.className).toContain('z-20');
            // IUPAC-weighted GC% must be 66.7% (canonical-only would have been 41.7%)
            expect(hudRoot.textContent).toContain('GC 66.7%');
            // Quick estimate displayed before debounce resolves
            expect(hudRoot.textContent).toContain('Tm ~');

            await vi.waitFor(() => {
                expect(hudRoot.textContent).toContain('Tm_NN 61.4°C');
            }, { timeout: 1500 });
            expect(tmRequests.some((r) => r.url === '/api/molbio/primer-tm/calculate')).toBe(true);

            // Selection >120 bp should keep quick estimate and NOT fire another Tm_NN request
            const countBeforeLong = tmRequests.length;
            const longSeq = 'ATGC'.repeat(35); // 140 bp
            await act(async () => {
                root.render(
                    <CanvasSelectionHud
                        sequenceData={{
                            name: 'LongTest',
                            sequence: longSeq,
                            circular: false,
                            sequenceType: 'dna',
                            features: [],
                            primers: [],
                        }}
                        selection={{ start: 0, end: longSeq.length }}
                        selectionLength={longSeq.length}
                        hasRangeSelection={true}
                        selectionCoordinateLabel="1..140"
                        onOpenPanel={vi.fn()}
                        onClearSelection={vi.fn()}
                    />,
                );
            });
            await new Promise((r) => setTimeout(r, 320));
            expect(tmRequests.length).toBe(countBeforeLong);
            expect(hudRoot.textContent).toContain('Tm ~');
            expect(hudRoot.textContent).not.toContain('Tm_NN');
        } finally {
            await act(async () => root.unmount());
            host.remove();
            api.defaults.adapter = originalAdapter;
        }
    });

    it('disables Add Primer button with Adding… while PrimerSequenceTab addingPrimer is true', async () => {
        const host = document.createElement('div');
        document.body.append(host);
        const root = createRoot(host);

        const baseProps = {
            selectedRegion: null,
            unitLabel: 'bp',
            newPrimerName: 'Fwd_1',
            newPrimerSeq: 'ATGCGTACGTAGCTAGCTAG',
            isReverse: false,
            saveToLibrary: false,
            cleanedDraftPrimer: 'ATGCGTACGTAGCTAGCTAG',
            draftBinding: null,
            draftTmLabel: 'Tm',
            draftTmLoading: false,
            draftTmResult: null,
            draftTmWarnings: [],
            draftQc: null,
            qcRequestProfile: undefined,
            selectionPrimerDraft: null,
            tmSettings: DEFAULT_TM_SETTINGS,
            primers: [],
            hoveredPrimerId: null,
            onSelectionAsPrimer: vi.fn(),
            onNewPrimerNameChange: vi.fn(),
            onNewPrimerSeqChange: vi.fn(),
            onIsReverseChange: vi.fn(),
            onSaveToLibraryChange: vi.fn(),
            onAddPrimer: vi.fn(),
            onHighlightPrimer: vi.fn(),
            onHoverPrimer: vi.fn(),
            onRemovePrimer: vi.fn(),
        };

        try {
            await act(async () => {
                root.render(<PrimerSequenceTab {...baseProps} addingPrimer={false} />);
            });
            const readyBtn = findButton(host, 'Add Primer');
            expect(readyBtn).toBeDefined();
            expect(readyBtn!.disabled).toBe(false);

            await act(async () => {
                root.render(<PrimerSequenceTab {...baseProps} addingPrimer={true} />);
            });
            const addingBtn = findButton(host, 'Adding…');
            expect(addingBtn).toBeDefined();
            expect(addingBtn!.disabled).toBe(true);
        } finally {
            await act(async () => root.unmount());
            host.remove();
        }
    });

    it('renders PrimerQcTab N×N Pair Compatibility Matrix and Golden Gate polish upgrades', async () => {
        const host = document.createElement('div');
        document.body.append(host);
        const root = createRoot(host);
        const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const originalAdapter = api.defaults.adapter;
        api.defaults.adapter = async (config) => {
            const url = String(config.url ?? '');
            if (url.includes('/api/molbio/primer-tm/options')) {
                return {
                    status: 200,
                    statusText: 'OK',
                    headers: {},
                    config,
                    data: {
                        algorithms: [],
                        salt_corrections: [],
                        defaults: { dna: DEFAULT_TM_SETTINGS, rna: DEFAULT_TM_SETTINGS },
                    },
                };
            }
            if (url.includes('/api/molbio/golden-gate/options')) {
                return {
                    status: 200,
                    statusText: 'OK',
                    headers: {},
                    config,
                    data: { enzymes: [], catalog: null, raw_design: null },
                };
            }
            return { status: 200, statusText: 'OK', headers: {}, config, data: {} };
        };

        try {
            const onEnzymeChange = vi.fn();
            const enzymeChoices = [
                { enzyme_id: 'BsaI-HFv2', catalog_id: 'rebase', catalog_sha256: 'abc' },
                { enzyme_id: 'BsmBI-v2', catalog_id: 'rebase', catalog_sha256: 'abc' },
                { enzyme_id: 'BbsI-HF', catalog_id: 'rebase', catalog_sha256: 'abc' },
                { enzyme_id: 'SapI', catalog_id: 'rebase', catalog_sha256: 'abc' },
            ];
            const coreReq = {
                schema_version: 'bms.golden-gate-design.v1' as const,
                task: 'assemble_parts' as const,
                sources: [{ id: 'src1', source: { kind: 'inline' as const, sequence: 'ATGCGTACGT', topology: 'circular' as const, features: [] } }],
                parts: [],
                target: { topology: 'circular' as const, display_origin: 0, exact_sequence: null },
                enzyme: enzymeChoices[0],
                primer_settings: DEFAULT_TM_SETTINGS,
            };

            await act(async () => {
                root.render(
                    <QueryClientProvider client={queryClient}>
                        <div>
                            <PrimerQcTab
                                qcProfile={{
                                    version: 'exact_match_v1',
                                    binding_core_bases: 12,
                                    shorter_primer_uses_whole_sequence: true,
                                    hairpin_min_stem: 4,
                                    hairpin_min_loop: 3,
                                    hairpin_max_loop: 12,
                                    moderate_complement_bases: 6,
                                    strong_complement_bases: 8,
                                    three_prime_warning_bases: 4,
                                    hairpin_warning_stem_bases: 5,
                                    three_prime_requires_both_ends: true,
                                    template_scope: 'provided_template_only',
                                }}
                                qcError={null}
                                qcLoading={false}
                                sequenceQc={{
                                    primers: [
                                        { id: 'p1', name: 'Fwd_1', qc: { sequence: 'ATGCGTACGTACGTACGT', sequence_type: 'dna', length: 18, gc_percent: 50, max_self_complement: 3, three_prime_self_complement: 1, max_hairpin_stem: 0, binding_positions: [], warnings: [] } },
                                        { id: 'p2', name: 'Rev_1', qc: { sequence: 'GCGCGCGCGCGCGCGCGC', sequence_type: 'dna', length: 18, gc_percent: 100, max_self_complement: 9, three_prime_self_complement: 5, max_hairpin_stem: 0, binding_positions: [], warnings: ['Strong self-complementarity'] } },
                                    ],
                                    pairwise: [
                                        { left_id: 'p1', left_name: 'Fwd_1', right_id: 'p2', right_name: 'Rev_1', heterodimer_complement: 6, three_prime_heterodimer: 2, warnings: ['Moderate heterodimer'] },
                                    ],
                                }}
                                primers={[]}
                                tmSettings={DEFAULT_TM_SETTINGS}
                            />
                            <GoldenGatePartsEditor
                                value={coreReq}
                                onChange={onEnzymeChange}
                                sourceChoices={[]}
                                preparationChoices={preparationChoices}
                                enzymeChoices={enzymeChoices}
                                tmOptions={null}
                            />
                            <GoldenGateFidelityResults
                                result={{
                                    status: 'available',
                                    f_set: 0.96,
                                    dataset_id: 'pryor2020-s001',
                                    metric_version: 'v1',
                                    condition_use: 'reference',
                                    scope: 'idealized',
                                    caveats: [],
                                    reasons: [],
                                    junctions: ['GGAG'],
                                    inventory: [],
                                    inventory_complete: true,
                                    unmodeled_inventory_instance_ids: [],
                                    pair_observations: [
                                        { a: 'GGAG', b: 'CTCC', observations: 980, watson_crick: true },
                                        { a: 'GGAG', b: 'GGAG', observations: 20, watson_crick: false },
                                    ],
                                    per_junction: [
                                        { representative: 'GGAG', complement: 'CTCC', correct_observations: 980, total_observations: 1000, probability: 0.98 },
                                    ],
                                }}
                            />
                            <GoldenGateWorkflowControls
                                value={initialWorkflow('assemble_parts', coreReq)}
                                onChange={vi.fn()}
                                sourceChoices={[]}
                                enzymes={enzymeChoices}
                                datasets={[]}
                                tmOptions={null}
                            />
                            <GoldenGateWorkflowWorkspace
                                sequenceData={{ name: 'pTest', sequence: 'ATGCGTACGT', circular: true, sequenceType: 'dna', features: [], primers: [] }}
                                options={null}
                                onLoadProduct={vi.fn()}
                            />
                        </div>
                    </QueryClientProvider>,
                );
            });

            // Primer Pair Compatibility Matrix
            const matrix = host.querySelector('[data-primer-qc-matrix="true"]');
            expect(matrix).not.toBeNull();
            expect(matrix!.querySelectorAll('[data-qc-status="clean"]').length).toBeGreaterThan(0);
            expect(matrix!.querySelectorAll('[data-qc-status="warning"]').length).toBeGreaterThan(0);
            expect(matrix!.querySelectorAll('[data-qc-status="risk"]').length).toBeGreaterThan(0);

            // Golden Gate enzyme cards sync with enzyme state
            const sapCard = host.querySelector<HTMLButtonElement>('[data-gg-enzyme-card="SapI"]');
            expect(sapCard).not.toBeNull();
            await act(async () => { sapCard!.click(); });
            expect(onEnzymeChange).toHaveBeenCalled();
            expect(onEnzymeChange.mock.calls[0][0].enzyme.enzyme_id).toBe('SapI');

            // Golden Gate Pryor 2020 fidelity heatmap matrix
            const fidelityMatrix = host.querySelector('[data-gg-fidelity-matrix="true"]');
            expect(fidelityMatrix).not.toBeNull();
            expect(fidelityMatrix!.querySelector('[data-fidelity-cell="diagonal"]')?.className).toContain('bg-emerald-');
            expect(fidelityMatrix!.querySelector('[data-fidelity-cell="off-diagonal"]')?.className).toMatch(/bg-(amber|rose)-/);

            // 3-step workflow indicator header
            const steps = host.querySelector('[data-gg-workflow-steps="true"]');
            expect(steps?.textContent).toContain('1. Target & Enzyme');
            expect(steps?.textContent).toContain('2. Cuts & Domestication');
            expect(steps?.textContent).toContain('3. Primers & Save');

            // Collapsible secondary chips collapsed by default and toggle cleanly
            const reactionChip = host.querySelector<HTMLButtonElement>('[data-gg-chip="reaction"]')!;
            const batchChip = host.querySelector<HTMLButtonElement>('[data-gg-chip="batch"]')!;
            const provenanceChip = host.querySelector<HTMLButtonElement>('[data-gg-chip="provenance"]')!;
            expect(reactionChip.getAttribute('aria-expanded')).toBe('false');
            expect(batchChip.getAttribute('aria-expanded')).toBe('false');
            expect(provenanceChip.getAttribute('aria-expanded')).toBe('false');
            expect(host.querySelector('[data-gg-section="provenance"]')).toBeNull();
            await act(async () => { provenanceChip.click(); });
            expect(provenanceChip.getAttribute('aria-expanded')).toBe('true');
            expect(host.querySelector('[data-gg-section="provenance"]')).not.toBeNull();
        } finally {
            await act(async () => root.unmount());
            queryClient.clear();
            host.remove();
            api.defaults.adapter = originalAdapter;
        }
    });
});
