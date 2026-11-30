import React, { act, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/lib/api';
import { TargetAntigenSelector, type SelectedTarget } from '../../src/components/TargetAntigenSelector';

const pdb = 'ATOM      1  CA  ALA A   1       7.000   2.000   3.000  1.00 20.00           C  \nEND\n';

let host: HTMLDivElement;
let root: Root;
let client: QueryClient;
let selected: SelectedTarget | null;
let getSpy: ReturnType<typeof vi.spyOn>;
let postSpy: ReturnType<typeof vi.spyOn>;
let fetchMock: ReturnType<typeof vi.fn>;

async function settle(until: () => boolean = () => true) {
    for (let i = 0; i < 120; i++) {
        await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 10));
        });
        if (until()) return;
    }
    throw new Error(`Did not settle: ${host.textContent}`);
}

function findButton(matcher: string | RegExp): HTMLButtonElement | undefined {
    return [...host.querySelectorAll('button')].find((node) => {
        const text = node.textContent?.trim() ?? '';
        return typeof matcher === 'string' ? text === matcher : matcher.test(text);
    });
}

async function clickElement(el: Element) {
    await act(async () => {
        el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
    });
    await settle();
}

async function setInputValue(el: HTMLInputElement | HTMLSelectElement, value: string) {
    const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    await act(async () => {
        Object.getOwnPropertyDescriptor(proto, 'value')!.set!.call(el, value);
        el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }));
    });
}

async function mountSelector(options: {
    initialTab?: 'upload' | 'runs' | 'presets' | 'rcsb' | 'project';
    requiredFormat?: 'native' | 'pdb';
} = {}) {
    const { initialTab = 'runs', requiredFormat = 'native' } = options;
    function Harness() {
        const [value, setValue] = useState<SelectedTarget | null>(null);
        selected = value;
        return (
            <QueryClientProvider client={client}>
                <form
                    onSubmit={(event) => {
                        event.preventDefault();
                        throw new Error('Unexpected enclosing form submission');
                    }}
                >
                    <TargetAntigenSelector
                        initialTab={initialTab}
                        requiredFormat={requiredFormat}
                        selectedTarget={value}
                        onSelect={setValue}
                    />
                </form>
            </QueryClientProvider>
        );
    }
    await act(async () => {
        root.render(<Harness />);
    });
    await settle();
}

beforeEach(() => {
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);
    selected = null;
    client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } } });
    postSpy = vi.spyOn(api, 'post').mockRejectedValue(new Error('Unexpected POST'));
    fetchMock = vi.fn(async (url: string) => {
        throw new Error(`Unexpected fetch ${url}`);
    });
    vi.stubGlobal('fetch', fetchMock);
});

afterEach(async () => {
    await act(async () => root.unmount());
    client.clear();
    host.remove();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

describe('TargetAntigenSelector unified Your Runs and RCSB mmCIF', () => {
    it('browses structure-bearing runs with search, model filter pills, pagination, structure_count, and format badges', async () => {
        const seenParams: Array<Record<string, unknown>> = [];
        getSpy = vi.spyOn(api, 'get').mockImplementation(async (url: string, config?: any) => {
            if (url.includes('presets')) return { data: [] } as any;
            if (url === '/api/jobs/structure-sources') {
                seenParams.push(config?.params ?? {});
                const jobs = config?.params?.model_id === 'boltz2'
                    ? [{
                        id: 'job-b1',
                        name: 'Kinase Boltz Run',
                        model_id: 'boltz2',
                        mode: 'predict',
                        status: 'completed',
                        created_at: '2026-11-28T10:00:00Z',
                        structure_count: 3,
                        formats: ['mmcif'],
                    }]
                    : [
                        {
                            id: 'job-b1',
                            name: 'Kinase Boltz Run',
                            model_id: 'boltz2',
                            mode: 'predict',
                            status: 'completed',
                            created_at: '2026-11-28T10:00:00Z',
                            structure_count: 3,
                            formats: ['mmcif'],
                        },
                        {
                            id: 'job-p1',
                            name: 'Complex Protenix Run',
                            model_id: 'protenix',
                            mode: 'complex',
                            status: 'completed',
                            created_at: '2026-11-29T10:00:00Z',
                            structure_count: 1,
                            formats: ['mmcif', 'pdb'],
                        },
                    ];
                return {
                    data: {
                        jobs,
                        total: 25,
                        limit: 20,
                        offset: config?.params?.offset ?? 0,
                        models: [
                            { model_id: 'boltz2', count: 15 },
                            { model_id: 'protenix', count: 10 },
                        ],
                    },
                } as any;
            }
            throw new Error(`Unexpected GET ${url}`);
        });

        await mountSelector({ initialTab: 'runs' });
        await settle(() => host.textContent!.includes('Kinase Boltz Run'));

        expect(host.textContent).toContain('3 structures');
        expect(host.textContent).toContain('1 structure');
        expect(host.textContent).toContain('mmCIF');
        expect(host.textContent).toContain('PDB');
        expect(findButton('All (25)')?.getAttribute('aria-pressed')).toBe('true');
        expect(findButton('Boltz-2 (15)')?.getAttribute('aria-pressed')).toBe('false');
        expect(findButton('Protenix (10)')?.getAttribute('aria-pressed')).toBe('false');

        // Filter by model pill
        await clickElement(findButton('Boltz-2 (15)')!);
        await settle(() => seenParams.some((p) => p.model_id === 'boltz2') && !host.textContent!.includes('Complex Protenix Run'));
        expect(findButton('Boltz-2 (15)')?.getAttribute('aria-pressed')).toBe('true');
        expect(host.textContent).not.toContain('Complex Protenix Run');

        // Paginate runs
        expect(host.textContent).toContain('Page 1 of 2');
        await clickElement(findButton('Next')!);
        await settle(() => seenParams.some((p) => p.model_id === 'boltz2' && p.offset === 20) && host.textContent!.includes('Page 2 of 2'));
        expect(host.textContent).toContain('Page 2 of 2');

        // Search resets page to 0 and sends debounced search param
        const searchInput = host.querySelector<HTMLInputElement>('[aria-label="Search structure runs"]')!;
        await setInputValue(searchInput, 'kinase');
        await settle(() => seenParams.some((p) => p.search === 'kinase' && p.offset === 0) && !!findButton('All (25)'));

        // Clear filter back to All
        await clickElement(findButton('All (25)')!);
        await settle(() => seenParams.some((p) => p.model_id === undefined && p.search === 'kinase') && host.textContent!.includes('Complex Protenix Run'));
    });

    it('lists selected run items with sort/pagination/scores and emits the exact SelectedTarget contract', async () => {
        const itemCalls: Array<Record<string, unknown>> = [];
        const designDownload = '/api/jobs/job-mix/structure-sources/file?source_kind=design&source_id=des-1';
        const cmDownload = '/api/jobs/job-mix/structure-sources/file?source_kind=cm_artifact&source_id=cm-2';

        getSpy = vi.spyOn(api, 'get').mockImplementation(async (url: string, config?: any) => {
            if (url.includes('presets')) return { data: [] } as any;
            if (url === '/api/jobs/structure-sources') {
                return {
                    data: {
                        jobs: [{
                            id: 'job-mix',
                            name: 'Mixed Structure Run',
                            model_id: 'boltz2',
                            mode: 'complex',
                            status: 'completed',
                            created_at: '2026-11-29T12:00:00Z',
                            structure_count: 60,
                            formats: ['mmcif', 'pdb'],
                        }],
                        total: 1,
                        limit: 20,
                        offset: 0,
                        models: [{ model_id: 'boltz2', count: 1 }],
                    },
                } as any;
            }
            if (url === '/api/jobs/job-mix/structure-sources') {
                itemCalls.push(config?.params ?? {});
                return {
                    data: {
                        job_id: 'job-mix',
                        job_name: 'Mixed Structure Run',
                        model_id: 'boltz2',
                        items: [
                            {
                                source_kind: 'design',
                                source_id: 'des-1',
                                name: 'Rank 1 Complex',
                                filename: 'rank_1.cif',
                                format: 'mmcif',
                                media_type: 'chemical/x-mmcif',
                                download_url: designDownload,
                                sha256: 'sha-rank-1',
                                role: 'primary',
                                design_id: 'des-1',
                                artifact_id: 'art-1',
                                plddt: 91.4,
                                iptm: 0.87,
                                ptm: 0.91,
                                pae: 3.2,
                                conf_score: 0.94,
                            },
                            {
                                source_kind: 'cm_artifact',
                                source_id: 'cm-2',
                                name: '',
                                filename: 'state_2.pdb',
                                format: 'pdb',
                                media_type: 'chemical/x-pdb',
                                download_url: cmDownload,
                                sha256: null,
                                role: 'conformation',
                                design_id: null,
                                artifact_id: 'art-cm-2',
                            },
                        ],
                        total: 60,
                        limit: 50,
                        offset: config?.params?.offset ?? 0,
                    },
                } as any;
            }
            throw new Error(`Unexpected GET ${url}`);
        });

        await mountSelector({ initialTab: 'runs' });
        await settle(() => host.textContent!.includes('Mixed Structure Run'));
        await clickElement(findButton(/Mixed Structure Run/)!);
        await settle(() => host.textContent!.includes('Rank 1 Complex'));

        // Scores and format badges render
        expect(host.textContent).toContain('pLDDT: 91.4');
        expect(host.textContent).toContain('ipTM: 0.87');
        expect(host.textContent).toContain('pTM: 0.91');
        expect(host.textContent).toContain('pAE: 3.2');
        expect(host.textContent).toContain('Conf: 0.94');
        expect(host.textContent).toContain('state_2.pdb');

        // Sort & pagination controls
        const sortSelect = host.querySelector<HTMLSelectElement>('[aria-label="Sort structures"]')!;
        await setInputValue(sortSelect, 'iptm');
        await settle(() => itemCalls.some((p) => p.sort_by === 'iptm' && p.sort_desc === true));
        await clickElement(findButton('Desc')!);
        await settle(() => itemCalls.some((p) => p.sort_by === 'iptm' && p.sort_desc === false));
        await clickElement(findButton('Next')!);
        await settle(() => itemCalls.some((p) => p.offset === 50));

        // Select design item -> emits exact SelectedTarget
        await clickElement(findButton(/Rank 1 Complex/)!);
        expect(selected).toEqual({
            type: 'run',
            url: designDownload,
            name: 'Rank 1 Complex',
            designId: 'des-1',
            jobId: 'job-mix',
            document: {
                artifact_id: 'art-1',
                logical_path: 'rank_1.cif',
                download_url: designDownload,
                sha256: 'sha-rank-1',
                format: 'mmcif',
            },
        });

        // Select non-design artifact item -> name falls back to filename, designId undefined
        await clickElement(findButton(/state_2\.pdb/)!);
        expect(selected).toEqual({
            type: 'run',
            url: cmDownload,
            name: 'state_2.pdb',
            designId: undefined,
            jobId: 'job-mix',
            document: {
                artifact_id: 'art-cm-2',
                logical_path: 'state_2.pdb',
                download_url: cmDownload,
                sha256: undefined,
                format: 'pdb',
            },
        });
        expect(findButton('Documents / states for Rank 1 Complex')).toBeTruthy();
        expect(findButton('Documents / states for state_2.pdb')).toBeUndefined();
    });

    it('never triggers reingest POST or renders a re-ingest action when a run has zero items', async () => {
        getSpy = vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
            if (url.includes('presets')) return { data: [] } as any;
            if (url === '/api/jobs/structure-sources') {
                return {
                    data: {
                        jobs: [{
                            id: 'job-empty',
                            name: 'Empty Run',
                            model_id: 'boltz2',
                            mode: 'predict',
                            status: 'completed',
                            created_at: '2026-11-29T00:00:00Z',
                            structure_count: 1,
                            formats: ['pdb'],
                        }],
                        total: 1,
                        limit: 20,
                        offset: 0,
                        models: [{ model_id: 'boltz2', count: 1 }],
                    },
                } as any;
            }
            if (url === '/api/jobs/job-empty/structure-sources') {
                return {
                    data: { job_id: 'job-empty', job_name: 'Empty Run', model_id: 'boltz2', items: [], total: 0, limit: 50, offset: 0 },
                } as any;
            }
            throw new Error(`Unexpected GET ${url}`);
        });

        await mountSelector({ initialTab: 'runs' });
        await settle(() => host.textContent!.includes('Empty Run'));
        await clickElement(findButton(/Empty Run/)!);
        await settle(() => host.textContent!.includes('No structures found in this run.'));

        expect(host.textContent).not.toMatch(/re-?ingest/i);
        expect(fetchMock).not.toHaveBeenCalled();
        expect(postSpy).not.toHaveBeenCalled();
    });

    it('fetches RCSB with ?format=cif in native mode, ?format=pdb in pdb mode, attaches document metadata when present, and renders dual-format cache entries without duplicate keys', async () => {
        const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
        getSpy = vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
            if (url.includes('presets')) return { data: [] } as any;
            if (url === '/api/rcsb') {
                return {
                    data: {
                        cached: [
                            {
                                pdb_id: '1UBQ',
                                path: 'rcsb/1ubq.cif',
                                url: '/api/rcsb/1UBQ/file?format=cif',
                                format: 'mmcif',
                                filename: '1UBQ.cif',
                                size_bytes: 2048,
                                cached_at: '2026-11-30T10:00:00Z',
                                last_used_at: '2026-11-30T11:00:00Z',
                            },
                            {
                                pdb_id: '1UBQ',
                                path: 'rcsb/1ubq.pdb',
                                url: '/api/rcsb/1UBQ/file?format=pdb',
                                format: 'pdb',
                                filename: '1UBQ.pdb',
                                size_bytes: 1024,
                                cached_at: '2026-11-29T10:00:00Z',
                                last_used_at: '2026-11-29T11:00:00Z',
                            },
                        ],
                        count: 2,
                        cache_dir: 'rcsb',
                    },
                } as any;
            }
            throw new Error(`Unexpected GET ${url}`);
        });

        fetchMock.mockImplementation(async (url: string) => {
            if (url === '/api/rcsb/7XYZ?format=cif') {
                return {
                    ok: true,
                    json: async () => ({
                        pdb_id: '7XYZ',
                        path: 'rcsb/7xyz.cif',
                        url: '/api/rcsb/7XYZ/file?format=cif',
                        format: 'mmcif',
                        filename: '7XYZ.cif',
                    }),
                };
            }
            if (url === '/api/rcsb/1LYZ?format=cif') {
                return {
                    ok: true,
                    json: async () => ({
                        pdb_id: '1LYZ',
                        path: 'rcsb/1lyz.pdb',
                        url: '/api/files/download/rcsb%2F1lyz.pdb',
                    }),
                };
            }
            if (url === '/api/rcsb/7XYZ?format=pdb') {
                return {
                    ok: true,
                    json: async () => ({
                        pdb_id: '7XYZ',
                        path: 'rcsb/7xyz.pdb',
                        url: '/api/rcsb/7XYZ/file?format=pdb',
                        format: 'pdb',
                        filename: '7XYZ.pdb',
                    }),
                };
            }
            if (url.startsWith('/api/files/download/')) {
                return { ok: true, text: async () => pdb };
            }
            throw new Error(`Unexpected fetch ${url}`);
        });

        await mountSelector({ initialTab: 'rcsb', requiredFormat: 'native' });
        await settle(() => host.textContent!.includes('2 cached'));

        // Both .cif and .pdb cached entries render for 1UBQ with format badges and no React duplicate-key warning
        const cachedButtons = [...host.querySelectorAll('button')].filter((b) => b.textContent?.includes('1UBQ'));
        expect(cachedButtons).toHaveLength(2);
        expect(cachedButtons.some((b) => b.textContent?.includes('mmCIF'))).toBe(true);
        expect(cachedButtons.some((b) => b.textContent?.includes('PDB'))).toBe(true);
        expect(
            consoleErrorSpy.mock.calls.some((args) => args.some((a) => String(a).includes('same key'))),
        ).toBe(false);

        // Direct fetch in native mode sends ?format=cif and attaches document metadata
        const pdbInput = host.querySelector<HTMLInputElement>('input[maxlength="4"]')!;
        await setInputValue(pdbInput, '7XYZ');
        await clickElement(findButton('Fetch')!);
        await settle(() => selected?.pdbId === '7XYZ');
        expect(fetchMock).toHaveBeenCalledWith('/api/rcsb/7XYZ?format=cif');
        expect(selected).toEqual({
            type: 'rcsb',
            url: '/api/rcsb/7XYZ/file?format=cif',
            path: 'rcsb/7xyz.cif',
            name: 'RCSB: 7XYZ',
            pdbId: '7XYZ',
            document: {
                format: 'mmcif',
                logical_path: '7XYZ.cif',
                download_url: '/api/rcsb/7XYZ/file?format=cif',
            },
        });

        // Minimal response without format or filename omits document key
        await setInputValue(pdbInput, '1LYZ');
        await clickElement(findButton('Fetch')!);
        await settle(() => selected?.pdbId === '1LYZ');
        expect(selected).toEqual({
            type: 'rcsb',
            url: '/api/files/download/rcsb%2F1lyz.pdb',
            path: 'rcsb/1lyz.pdb',
            name: 'RCSB: 1LYZ',
            pdbId: '1LYZ',
        });
        expect(Object.hasOwn(selected!, 'document')).toBe(false);

        // PDB-only mode sends ?format=pdb
        await act(async () => root.unmount());
        root = createRoot(host);
        selected = null;
        await mountSelector({ initialTab: 'rcsb', requiredFormat: 'pdb' });
        const pdbModeInput = host.querySelector<HTMLInputElement>('input[maxlength="4"]')!;
        await setInputValue(pdbModeInput, '7XYZ');
        await clickElement(findButton('Fetch')!);
        await settle(() => fetchMock.mock.calls.some(([u]) => u === '/api/rcsb/7XYZ?format=pdb'));
        expect(fetchMock).toHaveBeenCalledWith('/api/rcsb/7XYZ?format=pdb');
    });
});
