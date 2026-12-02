import React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/lib/api';
import ResultsViewerDefault, { ResultsViewer } from '../../src/components/ResultsViewer';
import { ThemeProvider } from '../../src/components/ThemeProvider';

// Mock heavy WebGL/Plotly visualization engines only; all split ResultsViewer
// hooks, pure helpers, context, and UI subcomponents execute live.
vi.mock('react-plotly.js', () => ({ default: () => <div data-plot /> }));
vi.mock('../../src/components/MolstarViewerImpl', () => ({
    default: (props: { structureUrl?: string }) => <div data-mock-molstar={props.structureUrl ?? ''} />,
}));
vi.mock('../../src/components/EpitopeMolstarViewerImpl', () => ({ default: () => <div /> }));

interface MockCall {
    url: string;
    params: Record<string, unknown>;
}

let tree: ReactTestRenderer | undefined;
let client: QueryClient;
const originalAdapter = api.defaults.adapter;
const calls: MockCall[] = [];

const ANTIBODY_JOB = {
    id: 'ab-job-1',
    name: 'HER2 Nanobody Screen',
    model_id: 'rfantibody',
    mode: 'antibody_denovo',
    status: 'completed',
    params: { antibody_chains: 'H' },
    design_count: 2,
    output_dir: '/data/jobs/ab-job-1',
    created_at: '2026-10-15T12:00:00Z',
};

const DESIGN_ALPHA = {
    id: 'des-alpha',
    job_id: 'ab-job-1',
    name: 'her2_binder_alpha',
    pdb_path: 'designs/her2_binder_alpha.pdb',
    plddt_overall: 88.4,
    pae_overall: 4.1,
    ptm: 0.84,
    iptm: 0.79,
    ipsae: 0.68,
    epitope_contact_count: 14,
    target_contact_count: 22,
    epitope_min_distance: 3.1,
    target_min_distance: 2.8,
    binder_length: 121,
    antibody_type: 'vhh',
    cdr_h1: 'GFTFSSYA',
    cdr_h2: 'ISGSGGST',
    cdr_h3: 'ARGGYFDY',
    cdr_h1_length: 8,
    cdr_h2_length: 8,
    cdr_h3_length: 8,
    provenance: { model_id: 'rfantibody', producer_model_id: 'rfantibody' },
    viewer_capabilities: ['structure_viewer', 'antibody_backbone_metrics'],
    supported_analyzers: ['structure_summary', 'antibody_annotation_pack'],
    available_analyzers: ['structure_summary', 'antibody_annotation_pack'],
    analysis_contract_id: 'rfantibody.v1',
};

const DESIGN_BETA = {
    ...DESIGN_ALPHA,
    id: 'des-beta',
    name: 'her2_binder_beta',
    pdb_path: 'designs/her2_binder_beta.pdb',
    plddt_overall: 76.2,
    iptm: 0.61,
    epitope_contact_count: 7,
    target_contact_count: 13,
    cdr_h3: 'ARDSSWFDY',
    cdr_h3_length: 9,
};

const nodeText = (node: ReactTestInstance | string): string =>
    typeof node === 'string' ? node : (node.children ?? []).map(nodeText).join('');

const flush = async (ticks = 14) => {
    for (let i = 0; i < ticks; i++) {
        await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 40));
        });
    }
};

const findButtonContaining = (label: string) =>
    tree!.root.findAllByType('button').find((btn) => nodeText(btn).includes(label));

async function mountViewer(route = '/results') {
    client = new QueryClient({
        defaultOptions: {
            queries: { retry: false, gcTime: Infinity },
        },
    });
    await act(async () => {
        tree = create(
            <MemoryRouter initialEntries={[route]}>
                <QueryClientProvider client={client}>
                    <ThemeProvider>
                        <Routes>
                            <Route path="/results" element={<ResultsViewer />} />
                            <Route path="/designs" element={<ResultsViewer />} />
                            <Route path="/designs/:jobId" element={<ResultsViewer />} />
                        </Routes>
                    </ThemeProvider>
                </QueryClientProvider>
            </MemoryRouter>,
        );
    });
    await flush();
}

function installMockApi(options: {
    jobs?: Array<Record<string, unknown>>;
    designs?: Array<Record<string, unknown>>;
    failJobsOnce?: boolean;
    missingJobIds?: string[];
    pendingJobsPromise?: Promise<void>;
} = {}) {
    calls.length = 0;
    let jobsFailRemaining = options.failJobsOnce ? 1 : 0;
    const jobs = options.jobs ?? [ANTIBODY_JOB];
    const designs = options.designs ?? [DESIGN_ALPHA, DESIGN_BETA];
    const missingIds = new Set(options.missingJobIds ?? []);

    api.defaults.adapter = async (config) => {
        const url = String(config.url ?? '');
        const params = (config.params ?? {}) as Record<string, unknown>;
        calls.push({ url, params });

        if (url === '/api/jobs') {
            if (options.pendingJobsPromise) {
                await options.pendingJobsPromise;
            }
            if (jobsFailRemaining > 0) {
                jobsFailRemaining -= 1;
                const err = Object.assign(new Error('Jobs service unavailable'), {
                    response: { status: 500, data: { detail: 'Jobs database offline' } },
                });
                throw err;
            }
            return { config, data: { jobs, total: jobs.length }, status: 200, statusText: 'OK', headers: {} };
        }

        if (url.startsWith('/api/jobs/')) {
            const id = url.slice('/api/jobs/'.length).split('/')[0];
            if (missingIds.has(id)) {
                const err = Object.assign(new Error('Job not found'), {
                    response: { status: 404, data: { detail: `Job ${id} was not found` } },
                });
                throw err;
            }
            const found = jobs.find((j) => j.id === id);
            if (url.endsWith('/backbone-summary')) {
                return { config, data: { backbones: {}, total: designs.length }, status: 200, statusText: 'OK', headers: {} };
            }
            if (url.endsWith('/selection-context')) {
                return { config, data: { candidate_documents: {}, targets: [] }, status: 200, statusText: 'OK', headers: {} };
            }
            if (url.endsWith('/round')) {
                return { config, data: { job_id: id, state: 'not_requested', steps: {}, errors: {} }, status: 200, statusText: 'OK', headers: {} };
            }
            return { config, data: found ?? jobs[0] ?? null, status: 200, statusText: 'OK', headers: {} };
        }

        if (url === '/api/designs') {
            const search = String(params.q ?? '').trim().toLowerCase();
            const filtered = search
                ? designs.filter((d) => String(d.name ?? '').toLowerCase().includes(search))
                : designs;
            return {
                config,
                data: { designs: filtered, total: filtered.length, model_counts: { rfantibody: filtered.length } },
                status: 200,
                statusText: 'OK',
                headers: {},
            };
        }

        if (url.startsWith('/api/designs/')) {
            const parts = url.slice('/api/designs/'.length).split('/');
            const designId = parts[0];
            const design = designs.find((d) => d.id === designId) ?? designs[0];
            if (parts[1] === 'analyses') {
                const analysisType = parts[2];
                if (analysisType === 'structure_summary') {
                    return {
                        config,
                        data: { status: 'completed', summary: { residue_count: 242, chain_count: 2 }, result: { residue_count: 242, chain_ids: ['H', 'A'] } },
                        status: 200,
                        statusText: 'OK',
                        headers: {},
                    };
                }
                if (analysisType === 'antibody_annotation_pack') {
                    return {
                        config,
                        data: {
                            status: 'completed',
                            result: {
                                antibody_type: 'vhh',
                                humanness_score: 0.87,
                                cdrs: { H1: 'GFTFSSYA', H2: 'ISGSGGST', H3: 'ARGGYFDY' },
                                cdr_lengths: { H1: 8, H2: 8, H3: 8 },
                            },
                        },
                        status: 200,
                        statusText: 'OK',
                        headers: {},
                    };
                }
                return { config, data: { status: 'missing' }, status: 200, statusText: 'OK', headers: {} };
            }
            return { config, data: design, status: 200, statusText: 'OK', headers: {} };
        }

        if (url.includes('/integration')) {
            return { config, data: { enabled: false }, status: 200, statusText: 'OK', headers: {} };
        }

        return { config, data: [], status: 200, statusText: 'OK', headers: {} };
    };
}

beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    vi.stubGlobal('matchMedia', () => ({
        matches: false,
        addEventListener() {},
        removeEventListener() {},
    }));
});

afterEach(async () => {
    await act(async () => {
        tree?.unmount();
    });
    tree = undefined;
    client?.clear();
    api.defaults.adapter = originalAdapter;
    vi.unstubAllGlobals();
    sessionStorage.clear();
});

describe('ResultsViewer split module architecture', () => {
    it('preserves default and named exports from the thin ResultsViewer barrel', () => {
        expect(ResultsViewer).toBe(ResultsViewerDefault);
        expect(typeof ResultsViewer).toBe('function');
    });

    it('renders empty state and job selector search menu when no jobs exist', async () => {
        installMockApi({ jobs: [], designs: [] });
        await mountViewer('/results');

        const fullText = nodeText(tree!.root);
        expect(fullText).toContain('Results Viewer');
        expect(fullText).toContain('Import a dataset or open an existing workflow');

        const selectorButton = findButtonContaining('Select a job...');
        expect(selectorButton).toBeDefined();
        await act(async () => {
            selectorButton!.props.onClick();
        });
        await flush(4);
        expect(nodeText(tree!.root)).toContain('No jobs match this search.');
    });

    it('handles loading, query failure, and retry recovery states cleanly', async () => {
        let releasePending!: () => void;
        const pending = new Promise<void>((resolve) => {
            releasePending = resolve;
        });
        installMockApi({ jobs: [], designs: [], failJobsOnce: true, pendingJobsPromise: pending });

        await mountViewer('/results');
        // While /api/jobs is in-flight, no query error alert is shown yet.
        expect(tree!.root.findAllByProps({ 'data-testid': 'data-viewer-query-error' })).toHaveLength(0);

        // Resolve the pending promise so the simulated 500 error lands.
        releasePending();
        await flush(8);
        const errorBanner = tree!.root.findByProps({ 'data-testid': 'data-viewer-query-error' });
        expect(nodeText(errorBanner)).toContain('Jobs could not be loaded');
        expect(nodeText(errorBanner)).toContain('Jobs database offline');

        // Clicking Retry re-fetches /api/jobs and clears the error banner.
        const retryBtn = findButtonContaining('Retry');
        expect(retryBtn).toBeDefined();
        await act(async () => {
            retryBtn!.props.onClick();
        });
        await flush(8);
        expect(tree!.root.findAllByProps({ 'data-testid': 'data-viewer-query-error' })).toHaveLength(0);
    });

    it('renders Overview metrics, Analysis Control, Data Table filtering/selection, and Binder Info tab', async () => {
        installMockApi();
        await mountViewer('/designs/ab-job-1');

        // Overview state
        const overviewText = nodeText(tree!.root);
        expect(overviewText).toContain('HER2 Nanobody Screen');
        expect(overviewText).toContain('rfantibody');
        expect(overviewText).toContain('Job Information');
        expect(overviewText).toContain('Analysis Control');
        expect(overviewText).toContain('her2_binder_alpha');

        // Open Analysis Control dropdown and check cached persisted analyses
        const analysisMenuBtn = findButtonContaining('Analyses');
        expect(analysisMenuBtn).toBeDefined();
        await act(async () => {
            analysisMenuBtn!.props.onClick();
        });
        await flush(4);
        expect(nodeText(tree!.root)).toContain('Structure Summary');
        expect(nodeText(tree!.root)).toContain('ANARCII / Annotation Pack');

        // Switch to Data Table tab
        const tableTabBtn = findButtonContaining('Data Table');
        expect(tableTabBtn).toBeDefined();
        await act(async () => {
            tableTabBtn!.props.onClick();
        });
        await flush(6);

        const tableText = nodeText(tree!.root);
        expect(tableText).toContain('her2_binder_alpha');
        expect(tableText).toContain('her2_binder_beta');
        expect(tableText).toContain('88.4');
        expect(tableText).toContain('76.2');

        // Select all visible rows via header checkbox and verify selection state
        const selectAllCheckbox = tree!.root.findByProps({ 'aria-label': 'Select all visible rows' });
        await act(async () => {
            selectAllCheckbox.props.onChange({ target: { checked: true } });
        });
        await flush(4);
        expect(nodeText(tree!.root)).toContain('2 selected');

        // Clear selection
        const clearBtn = tree!.root.findAllByType('button').find((b) => nodeText(b).trim() === 'Clear');
        expect(clearBtn).toBeDefined();
        await act(async () => {
            clearBtn!.props.onClick();
        });
        await flush(4);
        expect(nodeText(tree!.root)).toContain('0 selected');

        // Filter by name triggers /api/designs with q param and narrows visible rows
        const searchInput = tree!.root.findByProps({ placeholder: 'Filter by name...' });
        await act(async () => {
            searchInput.props.onChange({ target: { value: 'beta' } });
        });
        await flush(6);
        expect(calls.some((c) => c.url === '/api/designs' && c.params.q === 'beta')).toBe(true);
        expect(nodeText(tree!.root)).toContain('her2_binder_beta');
        expect(nodeText(tree!.root)).not.toContain('her2_binder_alpha');

        // Clear search and switch to Binder Info tab
        await act(async () => {
            searchInput.props.onChange({ target: { value: '' } });
        });
        await flush(6);
        const binderTabBtn = findButtonContaining('Binder Info');
        expect(binderTabBtn).toBeDefined();
        await act(async () => {
            binderTabBtn!.props.onClick();
        });
        await flush(6);

        const binderText = nodeText(tree!.root);
        expect(binderText).toContain('Binder Info Inspector');
        expect(binderText).toContain('rfantibody.v1');
        expect(binderText).toContain('VHH');
        expect(binderText).toContain('CDR Loops');
        expect(binderText).toContain('GFTFSSYA');
        expect(binderText).toContain('ARGGYFDY');
        expect(binderText).toContain('3.10 Å');
    });

    it('renders explicit alerts for missing conformational mapping identity and unavailable result_model', async () => {
        const brokenCmJob = {
            id: 'cm-broken',
            name: 'Broken CM Job',
            model_id: 'conformational_mapping',
            mode: 'conformational_mapping',
            status: 'completed',
            params: {},
            design_count: 0,
            created_at: '2026-10-15T12:00:00Z',
        };
        installMockApi({ jobs: [brokenCmJob], designs: [] });
        await mountViewer('/designs/cm-broken');
        const cmAlert = tree!.root.findByProps({ role: 'alert' });
        expect(nodeText(cmAlert)).toContain('Conformational Mapping request identity is unavailable for this job.');

        // Also verify unavailable result_model query guard
        await act(async () => {
            tree?.unmount();
        });
        tree = undefined;
        installMockApi();
        await mountViewer('/designs/ab-job-1?result_model=nonexistent_model');
        const modelAlert = tree!.root.findByProps({ role: 'alert' });
        expect(nodeText(modelAlert)).toContain('Requested model nonexistent_model is unavailable in this Job lineage.');
    });
});
