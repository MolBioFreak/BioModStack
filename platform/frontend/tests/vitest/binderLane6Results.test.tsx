import React, { useState } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/lib/api';
import { NativeBinderGenerationResults } from '../../src/components/NativeBinderGenerationResults';
import { NativeBinderComparison } from '../../src/components/NativeBinderComparison';
import { BinderNextRound } from '../../src/components/BinderNextRound';
import { ThemeProvider } from '../../src/components/ThemeProvider';
import {
    nativeComparisonOutcome,
    nativeComparisonSelection,
    nativeOutcomePopulation,
    type NativeComparisonSet,
} from '../../src/lib/nativeBinderComparison';
import { storedMetricSummary, type CohortRow } from '../../src/lib/cohortAnalytics';
import { readRoundStorage } from '../../src/lib/binderSelectedRound';
import type { NativeGenerationRecord } from '../../src/lib/nativeBinderResults';

const viewerCalls = vi.hoisted(() => ({ urls: [] as string[], shas: [] as Array<string | undefined>, formats: [] as Array<string | undefined> }));
vi.mock('react-plotly.js', () => ({ default: () => <div data-plot /> }));
vi.mock('../../src/components/MolstarViewerImpl', () => ({
    default: (props: any) => {
        React.useEffect(() => {
            viewerCalls.urls.push(props.structureUrl);
            viewerCalls.shas.push(props.structureContentSha256);
            viewerCalls.formats.push(props.format);
        }, [props.structureUrl, props.structureContentSha256, props.format]);
        return <div data-native-url={props.structureUrl} data-native-sha={props.structureContentSha256} />;
    },
}));
vi.mock('../../src/components/EpitopeMolstarViewerImpl', () => ({ default: () => <div /> }));

let tree: ReactTestRenderer | undefined;
let client: QueryClient;
const originalAdapter = api.defaults.adapter;
const calls: Array<{ method: string; url: string; params: any; body: any }> = [];

const text = (node: any): string => (typeof node === 'string' ? node : (node?.children ?? []).map(text).join(''));
const flush = async () => {
    for (let i = 0; i < 10; i++) {
        await act(async () => {
            await new Promise(resolve => setTimeout(resolve, 25));
        });
    }
};

async function mount(element: React.ReactNode, route = '/') {
    client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
    await act(async () => {
        tree = create(
            <MemoryRouter initialEntries={[route]}>
                <QueryClientProvider client={client}>
                    <ThemeProvider>{element}</ThemeProvider>
                </QueryClientProvider>
            </MemoryRouter>,
        );
    });
    await flush();
}

const bgJob = {
    id: 'bg-job',
    name: 'BoltzGen Lane 6',
    model_id: 'boltzgen',
    mode: 'protein_binder',
    status: 'completed',
    params: {},
    design_count: 1,
    created_at: '2026-12-03T00:00:00Z',
};

const bgRetainedRecord: NativeGenerationRecord = {
    candidate_id: 'bg_keep_1',
    candidate_key: 'bg_keep_1',
    disposition: 'passed',
    selected: true,
    design_id: 'bg-design-1',
    candidate_ref: {
        kind: 'design',
        job_id: 'bg-job',
        design_id: 'bg-design-1',
        document: { artifact_id: 'bg-art-1' },
    },
    structures: [
        {
            artifact_id: 'bg-art-1',
            primary: true,
            sha256: 'a'.repeat(64),
            logical_path: 'boltzgen/native/bg_keep_1.pdb',
            download_url: '/api/files/download/results/bg_keep_1.pdb',
        },
    ],
    native_metrics: {
        schema_version: 1,
        producer: 'boltzgen',
        design_id: 'bg-design-1',
        metrics: {
            design_ptm: { state: 'ok', value: 0.91, unit: 'fraction' },
        },
    },
};

const bgRejectedRecord: NativeGenerationRecord = {
    candidate_id: 'bg_rej_1',
    candidate_key: 'bg_rej_1',
    disposition: 'rejected_threshold',
    selected: false,
    candidate_ref: {
        kind: 'native_observation',
        job_id: 'bg-job',
        publication_ref: 'bg-filter-art',
        native_record_id: 'bg_rej_1',
    },
    native_metrics: {
        schema_version: 1,
        producer: 'boltzgen',
        design_id: 'bg_rej_1',
        metrics: {
            design_ptm: { state: 'ok', value: 0.31, unit: 'fraction' },
        },
    },
};

const sentinelSummaryRun = {
    analysis_type: 'job_metric_summary',
    status: 'completed',
    stale: false,
    stats_run: { run_id: 'stats-run-sentinel-1' },
    result: {
        columns: {
            design_ptm: {
                count: 2,
                min: 0.1111,
                max: 0.9999,
                mean: 0.6543,
                median: 0.7777,
                q1: 0.2222,
                q3: 0.8888,
                std: 0.3333,
            },
        },
    },
};

function installTransport(options: {
    records?: NativeGenerationRecord[];
    job?: Record<string, unknown>;
    modelId?: string;
    summaryRun?: Record<string, unknown>;
    materializeResult?: Record<string, unknown>;
}) {
    calls.length = 0;
    const job = options.job ?? bgJob;
    const records = options.records ?? [bgRetainedRecord, bgRejectedRecord];
    const summaryRun = options.summaryRun ?? sentinelSummaryRun;
    api.defaults.adapter = async config => {
        const method = String(config.method ?? 'get').toUpperCase();
        const url = String(config.url);
        const params = config.params ?? {};
        const body = config.data ? JSON.parse(config.data) : undefined;
        calls.push({ method, url, params, body });
        let data: any = {};
        if (url === `/api/jobs/${job.id}`) data = job;
        else if (url.endsWith('/generation-results')) {
            const offset = Number(params.offset ?? 0);
            const limit = Number(params.limit ?? 100);
            data = {
                model_id: options.modelId ?? job.model_id,
                owner_model_id: job.model_id,
                records: records.slice(offset, offset + limit),
                total: records.length,
                offset,
                limit,
                receipt: {},
                publication: {},
                artifacts: [],
            };
        } else if (url.endsWith('/analyses/job_metric_summary') || url.endsWith('/analyses/job_metric_summary/run')) {
            data = summaryRun;
        } else if (url.endsWith('/binder-evidence')) {
            data = { records: [], total: 0, offset: 0, limit: 100 };
        } else if (url.endsWith('/round')) {
            data = { selected_rounds: [] };
        } else if (url.endsWith('/review-filter-sets')) {
            data = { filter_sets: [] };
        } else if (url === '/api/designs/bg-design-1') {
            data = { id: 'bg-design-1', job_id: 'bg-job', name: 'bg_keep_1' };
        } else if (url === '/api/files/materialize-structure') {
            data = options.materializeResult ?? {
                path: 'materialized/model-2.cif',
                sha256: 'd'.repeat(64),
                format: 'cif',
                model_number: body?.model_number,
                model_numbers: [1, 2],
            };
        }
        return { config, data, status: 200, statusText: 'OK', headers: {} };
    };
}

const origCreateObjectURL = URL.createObjectURL;
const origRevokeObjectURL = URL.revokeObjectURL;

beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    viewerCalls.urls = [];
    viewerCalls.shas = [];
    viewerCalls.formats = [];
    window.history.replaceState({}, '', '/');
    vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
    URL.createObjectURL = vi.fn(() => 'blob:mock');
    URL.revokeObjectURL = vi.fn();
});

afterEach(async () => {
    await act(async () => tree?.unmount());
    tree = undefined;
    client?.clear();
    api.defaults.adapter = originalAdapter;
    URL.createObjectURL = origCreateObjectURL;
    URL.revokeObjectURL = origRevokeObjectURL;
    vi.unstubAllGlobals();
    localStorage.clear();
    sessionStorage.clear();
    window.history.replaceState({}, '', '/');
});

describe('Lane 6 native binder results, comparison, stats scope, exact-MODEL preview, and OpenDDE CO search', () => {
    it('W1: checking a retained BoltzGen row updates selectedDesignIds for comparison without duplicating refs under Design URL', async () => {
        installTransport({ records: [bgRetainedRecord, bgRejectedRecord] });
        let latestDesignIds: string[] = [];
        function Harness() {
            const [selectedDesignIds, setSelectedDesignIds] = useState<string[]>([]);
            latestDesignIds = selectedDesignIds;
            return (
                <>
                    <NativeBinderGenerationResults
                        jobId="bg-job"
                        status="completed"
                        selectedDesignIds={selectedDesignIds}
                        onSelectedDesignIdsChange={setSelectedDesignIds}
                    />
                    <BinderNextRound
                        sourceJobId="bg-job"
                        selectedDesignIds={selectedDesignIds}
                        candidateDocuments={{ 'bg-design-1': { artifact_id: 'bg-art-1' } }}
                        onOpenJob={() => {}}
                        renderEditor={() => null}
                    />
                </>
            );
        }

        await mount(<Harness />, '/designs/bg-job?design_id=bg-design-1&artifact_id=bg-art-1');

        const retainedBox = () => tree!.root.findByProps({ 'aria-label': 'Select card Candidate 1' });
        const rejectedBox = () => tree!.root.findByProps({ 'aria-label': 'Select card Candidate 2' });
        expect(retainedBox().props.checked).toBe(false);

        await act(async () => retainedBox().props.onChange({ target: { checked: true } }));
        await flush();

        expect(latestDesignIds).toEqual(['bg-design-1']);
        expect(retainedBox().props.checked).toBe(true);
        // Comparison selection finds the retained BoltzGen row via selectedDesignIds.
        const compSet: NativeComparisonSet = {
            job: bgJob,
            records: [bgRetainedRecord, bgRejectedRecord],
            total: 2,
            complete: true,
        };
        expect(nativeComparisonSelection(compSet, latestDesignIds, []).map(r => r.design_id)).toEqual(['bg-design-1']);
        // BinderNextRound does NOT duplicate the design ref when Design URL candidateDocuments are active.
        expect(text(tree!.root)).toContain('Next round (1)');
        expect(readRoundStorage('bg-job', 'selection', [])).toEqual([]);

        // Checking the rejected observation-only row keeps selectedDesignIds strictly to persisted Designs.
        await act(async () => rejectedBox().props.onChange({ target: { checked: true } }));
        await flush();
        expect(latestDesignIds).toEqual(['bg-design-1']);
        expect(readRoundStorage('bg-job', 'selection', [])).toEqual([bgRejectedRecord.candidate_ref]);
        expect(text(tree!.root)).toContain('Next round (2)');

        // Unchecking both clears both selectedDesignIds and round storage.
        await act(async () => retainedBox().props.onChange({ target: { checked: false } }));
        await act(async () => rejectedBox().props.onChange({ target: { checked: false } }));
        await flush();
        expect(latestDesignIds).toEqual([]);
        expect(readRoundStorage('bg-job', 'selection', [])).toEqual([]);
        expect(text(tree!.root)).toContain('Next round (0)');
    });

    it('W2: normalizes Passed and Rejected populations across Results (including export count) and Comparison', async () => {
        for (const value of ['retained', 'passed', 'pass', 'accepted', 'PASSED', 'Retained']) {
            expect(nativeOutcomePopulation(value)).toBe('passed');
        }
        for (const value of ['rejected_threshold', 'rejected_rmsd', 'rejected', 'reject', 'failed', 'filtered']) {
            expect(nativeOutcomePopulation(value)).toBe('rejected');
        }
        expect(nativeOutcomePopulation('unevaluable_missing')).toBe('');
        expect(nativeComparisonOutcome(bgRetainedRecord)).toBe('passed');
        expect(nativeComparisonOutcome(bgRejectedRecord)).toBe('rejected_threshold');

        const retainedAlias: NativeGenerationRecord = {
            ...bgRetainedRecord,
            candidate_id: 'bg_keep_2',
            candidate_key: 'bg_keep_2',
            design_id: 'bg-design-2',
            disposition: undefined,
            outcome: 'retained',
            candidate_ref: { kind: 'design', job_id: 'bg-job', design_id: 'bg-design-2', document: { artifact_id: 'bg-art-2' } },
        };
        const rejectedCustom: NativeGenerationRecord = {
            ...bgRejectedRecord,
            candidate_id: 'bg_rej_2',
            candidate_key: 'bg_rej_2',
            disposition: 'rejected_clashes',
            candidate_ref: { kind: 'native_observation', job_id: 'bg-job', publication_ref: 'bg-filter-art', native_record_id: 'bg_rej_2' },
        };
        const records = [bgRetainedRecord, retainedAlias, bgRejectedRecord, rejectedCustom];
        installTransport({ records });

        await mount(<NativeBinderGenerationResults jobId="bg-job" status="completed" />);
        expect(text(tree!.root)).toContain('Candidates (4)');
        expect(text(tree!.root)).toContain('Export (4)');

        const popButton = (label: string) => tree!.root.findAllByType('button').find(node => text(node) === label)!;
        await act(async () => popButton('Passed').props.onClick());
        await flush();
        expect(text(tree!.root)).toContain('Candidates (2)');
        expect(text(tree!.root)).toContain('Export (2)');

        await act(async () => popButton('Rejected').props.onClick());
        await flush();
        expect(text(tree!.root)).toContain('Candidates (2)');
        expect(text(tree!.root)).toContain('Export (2)');

        // Now verify NativeBinderComparison uses the same normalized Passed/Rejected matching.
        await act(async () => tree?.unmount());
        tree = undefined;
        await mount(<NativeBinderComparison jobIds={['bg-job']} />);
        expect(text(tree!.root)).toContain('4 (4 observed)');

        const selectPop = tree!.root.findByProps({ 'aria-label': 'Comparison population' });
        await act(async () => selectPop.props.onChange({ target: { value: 'passed' } }));
        await flush();
        expect(text(tree!.root)).toContain('2 (2 observed)');

        await act(async () => selectPop.props.onChange({ target: { value: 'rejected' } }));
        await flush();
        expect(text(tree!.root)).toContain('2 (2 observed)');
    });

    it('W3: enforces include_children=false and hides whole-job Stats Toolkit medians/ranges on subset views while keeping exact in-view counts', async () => {
        // Verify cohortAnalytics storedMetricSummary does zero local math when stored is null.
        const subsetRows: CohortRow[] = [{ id: '1', label: 'Candidate 1', values: { design_ptm: 0.91 } }];
        const nullStats = storedMetricSummary(null, subsetRows, 'design_ptm');
        expect(nullStats).toEqual({
            observed: 1,
            missing: 0,
            nulls: 0,
            nonNumeric: 0,
            min: null,
            max: null,
            mean: null,
            median: null,
            q1: null,
            q3: null,
            stdDev: null,
        });

        installTransport({ records: [bgRetainedRecord, bgRejectedRecord] });
        await mount(<NativeBinderGenerationResults jobId="bg-job" status="completed" />);

        const getSummaryCalls = calls.filter(c => c.method === 'GET' && c.url.endsWith('/analyses/job_metric_summary'));
        expect(getSummaryCalls.length).toBeGreaterThanOrEqual(1);
        expect(getSummaryCalls.every(c => c.params.include_children === false)).toBe(true);

        // Whole-job view displays clearly labeled whole-job summary and the Stats Toolkit sentinel median.
        const wholeText = text(tree!.root);
        expect(wholeText).toContain('Whole-job summary (Stats Toolkit)');
        expect(wholeText).toContain('Whole-job median');
        expect(wholeText).toContain('0.7777');
        expect(wholeText).toContain('2 observations in this view');

        // Trigger recompute and confirm include_children=false on POST.
        const recomputeBtn = tree!.root.findAllByType('button').find(node => text(node) === 'Recompute');
        expect(recomputeBtn).toBeDefined();
        await act(async () => recomputeBtn!.props.onClick());
        await flush();
        const runBtn = tree!.root.findAllByType('button').find(node => text(node) === 'Run');
        expect(runBtn).toBeDefined();
        await act(async () => runBtn!.props.onClick());
        await flush();
        const postSummaryCalls = calls.filter(c => c.method === 'POST' && c.url.endsWith('/analyses/job_metric_summary'));
        expect(postSummaryCalls.length).toBe(1);
        expect(postSummaryCalls[0].body.params.include_children).toBe(false);

        // Narrow to 1-row subset via Passed population button: whole-job sentinel 0.7777 MUST disappear, exact in-view count stays visible.
        const passedBtn = tree!.root.findAllByType('button').find(node => text(node) === 'Passed')!;
        await act(async () => passedBtn.props.onClick());
        await flush();
        const subsetPopText = text(tree!.root);
        expect(subsetPopText).not.toContain('0.7777');
        expect(subsetPopText).toContain('1 observations in this view');
        expect(subsetPopText).toContain('Subset view');

        // Return to All, then narrow via search: sentinel 0.7777 MUST disappear again.
        const allBtn = tree!.root.findAllByType('button').find(node => text(node) === 'All')!;
        await act(async () => allBtn.props.onClick());
        await flush();
        expect(text(tree!.root)).toContain('0.7777');

        const searchInput = tree!.root.findByProps({ 'aria-label': 'Search candidates' });
        await act(async () => searchInput.props.onChange({ target: { value: 'bg_keep_1' } }));
        await flush();
        const subsetSearchText = text(tree!.root);
        expect(subsetSearchText).not.toContain('0.7777');
        expect(subsetSearchText).toContain('1 observations in this view');

        // Now verify NativeBinderComparison: include_children=false + strict scope matching.
        await act(async () => tree?.unmount());
        tree = undefined;
        installTransport({ records: [bgRetainedRecord, bgRejectedRecord] });
        await mount(<NativeBinderComparison jobIds={['bg-job']} />);
        const compGetSummaryCalls = calls.filter(c => c.method === 'GET' && c.url.endsWith('/analyses/job_metric_summary'));
        expect(compGetSummaryCalls.length).toBeGreaterThanOrEqual(1);
        expect(compGetSummaryCalls.every(c => c.params.include_children === false)).toBe(true);
        const compWhole = text(tree!.root);
        expect(compWhole).toContain('Whole-job summary (Stats Toolkit)');
        expect(compWhole).toContain('0.7777');
        expect(compWhole).toContain('0.1111');
        expect(compWhole).toContain('0.9999');

        // Trigger recompute in Comparison and confirm include_children=false on POST.
        const compRecomputeBtn = tree!.root.findAllByType('button').find(node => text(node) === 'Recompute');
        expect(compRecomputeBtn).toBeDefined();
        await act(async () => compRecomputeBtn!.props.onClick());
        await flush();
        const compRunBtn = tree!.root.findAllByType('button').find(node => text(node) === 'Run');
        expect(compRunBtn).toBeDefined();
        await act(async () => compRunBtn!.props.onClick());
        await flush();
        const compPostSummaryCalls = calls.filter(c => c.method === 'POST' && c.url.endsWith('/analyses/job_metric_summary'));
        expect(compPostSummaryCalls.length).toBe(1);
        expect(compPostSummaryCalls[0].body.params.include_children).toBe(false);

        // Subset by population in Comparison: whole-job median/range hidden, in-view count preserved.
        const compPop = tree!.root.findByProps({ 'aria-label': 'Comparison population' });
        await act(async () => compPop.props.onChange({ target: { value: 'passed' } }));
        await flush();
        const compSubsetPop = text(tree!.root);
        expect(compSubsetPop).not.toContain('0.7777');
        expect(compSubsetPop).not.toContain('0.1111');
        expect(compSubsetPop).not.toContain('0.9999');
        expect(compSubsetPop).toContain('1 (1 observed)');

        // Subset by selectedDesignIds in Comparison: whole-job median/range hidden, in-view count preserved.
        await act(async () => tree?.unmount());
        tree = undefined;
        installTransport({ records: [bgRetainedRecord, bgRejectedRecord] });
        await mount(<NativeBinderComparison jobIds={['bg-job']} selectedDesignIds={['bg-design-1']} />);
        const compSelectedText = text(tree!.root);
        expect(compSelectedText).not.toContain('0.7777');
        expect(compSelectedText).not.toContain('0.1111');
        expect(compSelectedText).not.toContain('0.9999');
        expect(compSelectedText).toContain('1 (1 observed)');
    });

    it('W4: materializes and previews requested MODEL on plain multi-MODEL CIF instead of raw whole-file URL', async () => {
        const multiRecord: NativeGenerationRecord = {
            candidate_key: 'rfd4-idx:0',
            label: 'Multi-model sample',
            metrics: { plddt: 85.0 },
            structures: [
                {
                    artifact_id: 'art-multi-cif',
                    primary: true,
                    sha256: 'c'.repeat(64),
                    logical_path: 'collected/rfd4_proteina/multi.cif',
                    download_url: '/api/files/download/results/multi.cif',
                },
            ],
        };
        installTransport({
            job: { ...bgJob, id: 'multi-job', model_id: 'rfd4_proteina', mode: 'generate' },
            modelId: 'rfd4_proteina',
            records: [multiRecord],
            materializeResult: {
                path: 'materialized/model-2.cif',
                sha256: 'd'.repeat(64),
                format: 'cif',
                model_number: 2,
                model_numbers: [1, 2],
            },
        });

        window.history.replaceState({}, '', '/designs/multi-job?artifact_id=art-multi-cif&model_number=2');
        await mount(
            <NativeBinderGenerationResults jobId="multi-job" status="completed" artifactId="art-multi-cif" />,
            '/designs/multi-job?artifact_id=art-multi-cif&model_number=2',
        );

        const matCalls = calls.filter(c => c.url === '/api/files/materialize-structure');
        expect(matCalls).toHaveLength(1);
        expect(matCalls[0].body).toEqual({
            job_id: 'multi-job',
            document: { artifact_id: 'art-multi-cif' },
            model_number: 2,
            expected_sha256: 'c'.repeat(64),
            output_format: 'native',
        });
        expect(viewerCalls.urls).toEqual(['/api/files/download/materialized/model-2.cif']);
        expect(viewerCalls.urls).not.toContain('/api/files/download/results/multi.cif');
        expect(viewerCalls.shas).toEqual(['d'.repeat(64)]);
        expect(viewerCalls.formats).toEqual(['cif']);

        // Without model_number on the same plain CIF, raw URL is loaded without calling materialize-structure.
        await act(async () => tree?.unmount());
        tree = undefined;
        viewerCalls.urls = [];
        viewerCalls.shas = [];
        viewerCalls.formats = [];
        calls.length = 0;
        window.history.replaceState({}, '', '/designs/multi-job?artifact_id=art-multi-cif');
        await mount(
            <NativeBinderGenerationResults jobId="multi-job" status="completed" artifactId="art-multi-cif" />,
            '/designs/multi-job?artifact_id=art-multi-cif',
        );
        expect(calls.filter(c => c.url === '/api/files/materialize-structure')).toHaveLength(0);
        expect(viewerCalls.urls).toEqual(['/api/files/download/results/multi.cif']);
    });

    it('W5: searches OpenDDE CO records by native_output_id and surfaces it in Exact candidate identifier while keeping candidate_key accessible', async () => {
        const openDdeRecords: NativeGenerationRecord[] = [
            {
                candidate_key: 'idx-999:0',
                native_output_id: 'opendde_co_design_alpha_42',
                record_kind: 'document',
                population: 'sample',
                metrics: { plddt: 88.5 },
                candidate_ref: { kind: 'native_document', job_id: 'odde-job', artifact_id: 'odde-art-0' },
                structures: [
                    {
                        artifact_id: 'odde-art-0',
                        primary: true,
                        sha256: 'e'.repeat(64),
                        logical_path: 'collected/protein_cad_native/raw/pdbs/alpha.pdb',
                        download_url: '/api/files/download/results/alpha.pdb',
                    },
                ],
            },
            {
                candidate_key: 'idx-999:1',
                native_output_id: 'opendde_co_design_beta_99',
                record_kind: 'document',
                population: 'sample',
                metrics: { plddt: 84.0 },
                candidate_ref: { kind: 'native_document', job_id: 'odde-job', artifact_id: 'odde-art-1' },
                structures: [
                    {
                        artifact_id: 'odde-art-1',
                        primary: true,
                        sha256: 'f'.repeat(64),
                        logical_path: 'collected/protein_cad_native/raw/pdbs/beta.pdb',
                        download_url: '/api/files/download/results/beta.pdb',
                    },
                ],
            },
        ];
        installTransport({
            job: { ...bgJob, id: 'odde-job', model_id: 'opendde', mode: 'design_backbone' },
            modelId: 'opendde_co',
            records: openDdeRecords,
        });

        await mount(<NativeBinderGenerationResults jobId="odde-job" status="completed" />);
        expect(text(tree!.root)).toContain('Candidates (2)');

        const searchInput = tree!.root.findByProps({ 'aria-label': 'Search candidates' });
        await act(async () => searchInput.props.onChange({ target: { value: 'alpha_42' } }));
        await flush();
        expect(text(tree!.root)).toContain('Candidates (1)');

        const exactIdInput = tree!.root.findByProps({ 'aria-label': 'Exact candidate identifier' });
        expect(exactIdInput.props.value).toBe('opendde_co_design_alpha_42');
        const receiptKeyInput = tree!.root.findByProps({ 'aria-label': 'Receipt candidate key' });
        expect(receiptKeyInput.props.value).toBe('idx-999:0');
    });

    it('W6: cold load skips leading rejected/unevaluable BoltzGen candidates and opens first passed inspectable candidate', async () => {
        const missingRow: NativeGenerationRecord = {
            candidate_id: 'rank0_missing',
            candidate_key: 'rank0_missing',
            disposition: 'unevaluable_missing',
            selected: false,
            structures: [],
        };
        const invalidRow: NativeGenerationRecord = {
            candidate_id: 'rank1_invalid',
            candidate_key: 'rank1_invalid',
            disposition: 'invalid_evidence',
            selected: false,
            structures: [
                {
                    artifact_id: 'bg-rejected-art',
                    primary: true,
                    sha256: '9'.repeat(64),
                    logical_path: 'boltzgen/raw/rank1_invalid.pdb',
                    download_url: '/api/files/download/results/rank1_invalid.pdb',
                },
            ],
        };
        installTransport({
            job: bgJob,
            modelId: 'boltzgen',
            records: [missingRow, invalidRow, bgRetainedRecord],
        });

        await mount(<NativeBinderGenerationResults jobId='bg-job' status='completed' />);
        expect(viewerCalls.urls).toEqual(['/api/files/download/results/bg_keep_1.pdb']);
        const exactIdInput = tree!.root.findByProps({ 'aria-label': 'Exact candidate identifier' });
        expect(exactIdInput.props.value).toBe('bg_keep_1');
    });
});
