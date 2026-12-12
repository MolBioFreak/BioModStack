import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';
import rawDemoPlasmids from '../../src/assets/molbio-demo-plasmids.json';
import { api } from '../../src/lib/api';
import { resetDemoPlasmidsCache } from '../../src/components/MolBioToolkit/demoConstructs';

interface MockSeqVizProps {
    name?: string;
    seq?: string;
    viewer?: string;
    annotations?: Array<{ name: string }>;
}

vi.mock('seqviz', () => ({
    SeqViz: ({ name, seq, viewer, annotations }: MockSeqVizProps) => (
        <div
            data-testid="mock-seqviz"
            data-seq-name={name ?? ''}
            data-seq-length={String(seq?.length ?? 0)}
            data-viewer-mode={viewer ?? ''}
            data-annotation-count={String(annotations?.length ?? 0)}
        >
            {name}
        </div>
    ),
}));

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

import { MolBioToolkitV2 } from '../../src/components/MolBioToolkit/MolBioToolkitV2';
import { AlignmentPanel } from '../../src/components/MolBioToolkit/panels/AlignmentPanel';
import { stageMolBioAlignmentHandoff } from '../../src/lib/ngsResultRouting';

const DEFAULT_TM_SETTINGS = {
    algorithm: 'nn_santalucia_hicks_2004',
    salt_correction: 'owczarzy_2008',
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

function findButtonByText(container: HTMLElement, text: string): HTMLButtonElement | undefined {
    return Array.from(container.querySelectorAll('button')).find(
        (button) => button.textContent?.trim() === text,
    );
}

function findButtonContaining(container: HTMLElement, fragment: string): HTMLButtonElement | undefined {
    return Array.from(container.querySelectorAll('button')).find(
        (button) => button.textContent?.includes(fragment),
    );
}

function installWorkspaceStubs() {
    const originalAdapter = api.defaults.adapter;
    api.defaults.adapter = async (config) => {
        const url = String(config.url ?? '');
        const base = { status: 200, statusText: 'OK', headers: {}, config };
        if (url.includes('/molbio/primer-tm/options')) {
            return {
                ...base,
                data: {
                    algorithms: [{ id: 'nn_santalucia_hicks_2004', label: 'NN 2004', sequence_types: ['dna', 'rna'] }],
                    salt_corrections: [{ id: 'owczarzy_2008', label: 'Owczarzy 2008' }],
                    defaults: { dna: DEFAULT_TM_SETTINGS, rna: DEFAULT_TM_SETTINGS },
                },
            };
        }
        if (url.includes('/molbio/sequences')) {
            return { ...base, data: [] };
        }
        if (url.includes('/molbio/primers')) {
            return { ...base, data: [] };
        }
        return { ...base, data: {} };
    };

    const demoFetchMock = vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('molbio-demo-plasmids')) {
            return {
                ok: true,
                status: 200,
                json: async () => rawDemoPlasmids,
            } as Response;
        }
        if (url.includes('/api/molbio/restriction/catalog')) {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    catalog: { catalog_id: 'test-catalog', catalog_sha256: 'abc123', enzyme_count: 0 },
                    items: [],
                }),
            } as Response;
        }
        if (url.includes('/api/molbio/restriction/products')) {
            return {
                ok: true,
                status: 200,
                json: async () => ({ items: [], product_release: null }),
            } as Response;
        }
        if (url.includes('/api/molbio/restriction/analyze')) {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    catalog: { catalog_id: 'test-catalog', catalog_sha256: 'abc123' },
                    analysis: { enzyme_summaries: [], occurrences: [] },
                }),
            } as Response;
        }
        if (url.includes('/api/molbio/golden-gate/options')) {
            return {
                ok: true,
                status: 200,
                json: async () => ({ enzymes: [], standards: [] }),
            } as Response;
        }
        return {
            ok: true,
            status: 200,
            json: async () => ({ items: [] }),
        } as Response;
    });
    vi.stubGlobal('fetch', demoFetchMock);

    return {
        demoFetchMock,
        restore: () => {
            api.defaults.adapter = originalAdapter;
            vi.unstubAllGlobals();
        },
    };
}

afterEach(() => {
    resetDemoPlasmidsCache();
    vi.restoreAllMocks();
});

describe('MolBio workspace behavioral integration', () => {
    it('mounts the workspace, loads real demo plasmids on demand, switches tabs, and renders panels', async () => {
        window.localStorage.clear();
        window.innerWidth = 1440;
        window.innerHeight = 900;
        const stubs = installWorkspaceStubs();
        const host = document.createElement('div');
        document.body.append(host);
        const root = createRoot(host);
        const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

        try {
            await act(async () => {
                root.render(
                    <QueryClientProvider client={queryClient}>
                        <MemoryRouter>
                            <MolBioToolkitV2 />
                        </MemoryRouter>
                    </QueryClientProvider>,
                );
            });

            expect(host.textContent).toContain('DNA Sequence Shelf');
            expect(host.textContent).toContain('Select a sequence from the library');

            const demoToggle = findButtonContaining(host, 'Demo Plasmids');
            expect(demoToggle).toBeDefined();
            await act(async () => {
                demoToggle!.click();
            });

            await vi.waitFor(() => {
                expect(findButtonContaining(host, 'lentiCRISPR v2')).toBeDefined();
            });
            expect(host.textContent).toContain('Demo Plasmids (20)');

            const lentiButton = findButtonContaining(host, 'lentiCRISPR v2');
            expect(lentiButton).toBeDefined();
            await act(async () => {
                lentiButton!.click();
            });

            const viewer = host.querySelector('[data-testid="mock-seqviz"]');
            expect(viewer).not.toBeNull();
            expect(viewer?.getAttribute('data-seq-name')).toBe('lentiCRISPR v2');
            expect(Number(viewer?.getAttribute('data-seq-length'))).toBeGreaterThan(5000);
            expect(Number(viewer?.getAttribute('data-annotation-count'))).toBeGreaterThan(0);

            // Open a second demo plasmid to verify multi-tab workspace switching and closing
            const secondDemoName = rawDemoPlasmids[1].name;
            const secondDemoButton = findButtonContaining(host, secondDemoName);
            expect(secondDemoButton).toBeDefined();
            await act(async () => {
                secondDemoButton!.click();
            });

            expect(host.querySelector('[data-testid="mock-seqviz"]')?.getAttribute('data-seq-name')).toBe(secondDemoName);
            const tabs = host.querySelectorAll('[data-workspace-id]');
            expect(tabs.length).toBe(2);

            // Switch back to the first plasmid tab
            const firstTabButton = tabs[0].querySelector('button');
            expect(firstTabButton).not.toBeNull();
            await act(async () => {
                firstTabButton!.click();
            });
            expect(host.querySelector('[data-testid="mock-seqviz"]')?.getAttribute('data-seq-name')).toBe('lentiCRISPR v2');

            // Switch right-hand toolkit tabs across View, Primers, and Assembly
            const primersTab = findButtonByText(host, 'Primers');
            expect(primersTab).toBeDefined();
            await act(async () => {
                primersTab!.click();
            });
            expect(host.textContent).toContain('Add Primer');

            const assemblyTab = findButtonByText(host, 'Assembly');
            expect(assemblyTab).toBeDefined();
            await act(async () => {
                assemblyTab!.click();
            });
            expect(host.textContent).toContain('Gibson');
            expect(host.textContent).toContain('Golden Gate');

            // Close the second tab and confirm the first tab remains active
            const closeSecond = host.querySelectorAll('[data-workspace-id] button[title="Close workspace"]')[1] as HTMLButtonElement | undefined;
            expect(closeSecond).toBeDefined();
            await act(async () => {
                closeSecond!.click();
            });
            expect(host.querySelectorAll('[data-workspace-id]').length).toBe(1);
            expect(host.querySelector('[data-testid="mock-seqviz"]')?.getAttribute('data-seq-name')).toBe('lentiCRISPR v2');
        } finally {
            await act(async () => {
                root.unmount();
            });
            queryClient.clear();
            host.remove();
            stubs.restore();
        }
    });

    it('loads NGS consensus into AlignmentPanel from handoff and completed-run picker', async () => {
        const href = stageMolBioAlignmentHandoff({
            queryName: 'pTest consensus',
            querySequence: 'ATGCGTACGTAGCTAG',
            sourceJobId: 'job-ngs-42',
        });
        expect(href).toContain('/designer?panel=alignment');
        const originalAdapter = api.defaults.adapter;
        api.defaults.adapter = async (config) => {
            const url = String(config.url ?? '');
            const base = { status: 200, statusText: 'OK', headers: {}, config };
            if (url.includes('/jobs/job-ngs-99/ngs-plasmid-summary')) {
                return {
                    ...base,
                    data: {
                        schema: 'bms.ngs.plasmid-summary-response.v1',
                        job_id: 'job-ngs-99',
                        summary: { sample: 'Clone99', consensus: { name: 'Clone99', sequence: 'GGGGTTTTCCCCAAAA' } },
                    },
                };
            }
            if (url.includes('/jobs')) {
                return {
                    ...base,
                    data: {
                        jobs: [
                            { id: 'job-ngs-99', name: 'Clone99 QC', model_id: 'wf_clone_validation', status: 'completed' },
                            { id: 'job-prot-1', name: 'Protein Fold', model_id: 'boltz2', status: 'completed' },
                        ],
                    },
                };
            }
            return { ...base, data: {} };
        };
        const host = document.createElement('div');
        document.body.appendChild(host);
        const root = createRoot(host);
        try {
            await act(async () => {
                root.render(
                    <AlignmentPanel
                        sequenceData={{
                            name: 'ExpectedPlasmid',
                            sequence: 'ATGCGTACGTAGCTAG',
                            circular: true,
                            sequenceType: 'dna',
                            features: [],
                            primers: [],
                        }}
                        selection={null}
                        onHighlight={vi.fn()}
                        onAddFeatures={vi.fn()}
                    />,
                );
            });
            expect(host.textContent).toContain('Loaded pTest consensus from NGS run job-ngs-42.');
            const ngsSelect = host.querySelector<HTMLSelectElement>('select[aria-label="Load NGS run consensus"]');
            expect(ngsSelect).not.toBeNull();
            await act(async () => {
                ngsSelect!.click();
                await new Promise((r) => setTimeout(r, 30));
            });
            expect(ngsSelect!.textContent).toContain('Clone99 QC');
            expect(ngsSelect!.textContent).not.toContain('Protein Fold');
            const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!;
            await act(async () => {
                setter.call(ngsSelect, 'job-ngs-99');
                ngsSelect!.dispatchEvent(new Event('change', { bubbles: true }));
                await new Promise((r) => setTimeout(r, 30));
            });
            expect(host.textContent).toContain('Loaded consensus from NGS run Clone99.');
        } finally {
            await act(async () => root.unmount());
            host.remove();
            api.defaults.adapter = originalAdapter;
        }
    });
});
