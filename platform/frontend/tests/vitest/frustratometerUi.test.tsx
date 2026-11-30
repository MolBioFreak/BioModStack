// @vitest-environment jsdom
import { SelectedStructureAnalysis } from '../../src/components/frustratometer/SelectedStructureAnalysis';
import React, { act } from 'react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { api, type Job } from '../../src/lib/api';
import FrustratometerResultsViewer from '../../src/components/frustratometer/FrustratometerResultsViewer';
import FrustratometerPlotlyAnalytics from '../../src/components/frustratometer/FrustratometerPlotlyAnalytics';

const { renderedPlots } = vi.hoisted(() => ({
    renderedPlots: [] as Array<{ data: any[]; layout: any; config?: any; onClick?: (event: any) => void }>,
}));

vi.mock('react-plotly.js', () => ({
    default: (props: any) => {
        renderedPlots.push(props);
        return <div className="js-plotly-plot" data-testid="mock-plotly" data-plot-title={String(props.layout?.title?.text ?? '')} />;
    },
}));

vi.mock('../../src/structureViewer/StructureWorkbench', () => ({
    StructureWorkbench: ({ structureUrl }: { structureUrl: string }) => <output data-structure-url={structureUrl} />,
}));
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';

Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', { configurable: true, value: true });
afterEach(() => {
    renderedPlots.length = 0;
    document.body.replaceChildren();
});
import {
    CANONICAL_AMINO_ACIDS,
    DEFAULT_FRUSTRATOMETER_SETTINGS,
    FRUSTRATOMETER_THRESHOLDS,
    classifyFrustrationIndex,
    cloneDefaultFrustratometerSettings,
    formatFrustrationStateLabel,
    formatResidueIdentityLabel,
    formatThresholdNote,
    hydrateFrustratometerSettings,
    inferStructureFormat,
    reanalyzeFrustratometerJob,
    type FrustratometerContactRow,
    type FrustratometerMutationRow,
    type FrustratometerResidueRow,
    type FrustratometerSummary,
} from '../../src/lib/frustratometerApi';
import {
    FRUSTRATOMETER_HEX,
    buildContactDistanceMeasurement,
    buildContactEndpointSelections,
    buildFrustratometerResidueMetricLayer,
    matchResidueFromViewerClick,
} from '../../src/components/frustratometer/frustratometerViewerModel';
import {
    buildFrustratometerLaunchParams,
    mergeFrustratometerLaunchParams,
    resolveFrustratometerWorkflowId,
} from '../../src/components/frustratometer/frustratometerLaunchParams';
import {
    buildWorkflowModelResults,
    primaryWorkflowResultModel,
} from '../../src/components/frustratometer/frustratometerWorkflowModelResults';
import {
    hasFrustratometerResultSurface,
    parseWorkflowResultViewState,
    updateWorkflowResultViewSearch,
} from '../../src/components/frustratometer/frustratometerResultSurface';
import { FrustratometerSettingsPanel } from '../../src/components/frustratometer/FrustratometerSettingsPanel';

function sampleResidues(): FrustratometerResidueRow[] {
    return [
        {
            chain: 'A',
            res_idx: 1,
            auth_chain: 'A',
            auth_seq: 10,
            ins_code: '',
            aa: 'A',
            status: 'observed',
            is_observed: true,
            frst_index: -1.4,
            frst_state: 'highly',
            label: 'A:10',
        },
        {
            chain: 'A',
            res_idx: 2,
            auth_chain: 'A',
            auth_seq: 11,
            ins_code: 'A',
            aa: 'G',
            status: 'observed',
            is_observed: true,
            frst_index: 0.72,
            frst_state: 'minimally',
            label: 'A:11A',
        },
        {
            chain: 'A',
            res_idx: 3,
            auth_chain: 'A',
            auth_seq: null,
            ins_code: '',
            aa: 'K',
            status: 'rebuilt_missing',
            is_observed: false,
            frst_index: null,
            frst_state: 'unavailable',
            label: 'A:[rebuilt_missing:3]',
        },
    ];
}

function sampleContact(aa1 = 'A', aa2 = 'G'): FrustratometerContactRow {
    return {
        mode: 'mutational',
        chain1: 'A',
        res1: 1,
        chain2: 'A',
        res2: 2,
        aa1,
        aa2,
        welltype: 'direct',
        frst_index: -1.25,
        frst_state: 'highly',
        native_energy: -2.1,
        decoy_energy: -0.5,
        sd_energy: 1.28,
        residue1: {
            chain: 'A',
            res_idx: 1,
            auth_chain: 'A',
            auth_seq: 10,
            ins_code: '',
            status: 'observed',
            is_observed: true,
            label: 'A:10',
        },
        residue2: {
            chain: 'A',
            res_idx: 2,
            auth_chain: 'A',
            auth_seq: 11,
            ins_code: 'A',
            status: 'observed',
            is_observed: true,
            label: 'A:11A',
        },
    };
}

describe('frustratometerApi thresholds and helpers', () => {
    it('classifies native thresholds exactly for all four modes', () => {
        expect(FRUSTRATOMETER_THRESHOLDS.singleresidue.minimally_min).toBe(0.55);
        expect(classifyFrustrationIndex('singleresidue', -1.0)).toBe('highly');
        expect(classifyFrustrationIndex('singleresidue', -0.999)).toBe('neutral');
        expect(classifyFrustrationIndex('singleresidue', 0.55)).toBe('neutral');
        expect(classifyFrustrationIndex('singleresidue', 0.551)).toBe('minimally');

        expect(classifyFrustrationIndex('mutational', -1.0)).toBe('highly');
        expect(classifyFrustrationIndex('mutational', 0.78)).toBe('neutral');
        expect(classifyFrustrationIndex('mutational', 0.781)).toBe('minimally');

        expect(classifyFrustrationIndex('configurational', -1.0)).toBe('highly');
        expect(classifyFrustrationIndex('configurational', 0.78)).toBe('neutral');
        expect(classifyFrustrationIndex('configurational', 0.781)).toBe('minimally');

        // Smooth is inverted: > 0.8 highly, -1.2 < FI <= 0.8 neutral, <= -1.2 minimally
        expect(classifyFrustrationIndex('smooth', 0.801)).toBe('highly');
        expect(classifyFrustrationIndex('smooth', 0.8)).toBe('neutral');
        expect(classifyFrustrationIndex('smooth', -1.199)).toBe('neutral');
        expect(classifyFrustrationIndex('smooth', -1.2)).toBe('minimally');

        expect(classifyFrustrationIndex('singleresidue', null)).toBe('unavailable');
        expect(classifyFrustrationIndex('singleresidue', Number.NaN)).toBe('unavailable');
    });

    it('hydrates settings and preserves defaults without mutation', () => {
        const def = cloneDefaultFrustratometerSettings();
        expect(def.modes).toEqual(DEFAULT_FRUSTRATOMETER_SETTINGS.modes);
        const hydrated = hydrateFrustratometerSettings({
            modes: ['mutational', 'smooth'],
            electrostatics: 4.15,
            decoy_distribution: 'pseudocount',
            chains: ['A', 'B'],
        });
        expect(hydrated.modes).toEqual(['mutational', 'smooth']);
        expect(hydrated.electrostatics).toBe(4.15);
        expect(hydrated.decoy_distribution).toBe('pseudocount');
        expect(hydrated.chains).toEqual(['A', 'B']);
        expect(formatFrustrationStateLabel('highly')).toBe('Highly frustrated');
        expect(formatThresholdNote('smooth')).toContain('inverted');
        expect(inferStructureFormat('model.cif')).toBe('cif');
        expect(inferStructureFormat('model.pdb')).toBe('pdb');
        expect(formatResidueIdentityLabel({
            chain: 'A', res_idx: 3, auth_chain: 'A', auth_seq: null, ins_code: '', status: 'rebuilt_missing', is_observed: false,
        })).toBe('A:[rebuilt_missing:3]');
    });
});

describe('frustratometerViewerModel', () => {
    it('maps observed residues with native colors and keeps rebuilt residues unavailable', () => {
        const layer = buildFrustratometerResidueMetricLayer(sampleResidues(), {
            documentId: 'doc-1',
            jobId: 'job-42',
            packageVersion: '0.1.0',
        });
        expect(layer.values).toHaveLength(3);
        expect(layer.values[0]).toMatchObject({
            value: -1.4,
            displayColor: FRUSTRATOMETER_HEX.highly,
        });
        expect(layer.values[1]).toMatchObject({
            value: 0.72,
            displayColor: FRUSTRATOMETER_HEX.minimally,
        });
        expect(layer.values[2]).toMatchObject({
            value: null,
            missingness: 'unavailable',
        });
    });

    it('builds contact endpoint selections and CB/CA distance measurements', () => {
        const contact = sampleContact('A', 'G');
        const endpoints = buildContactEndpointSelections(contact, 'doc-1');
        expect(endpoints).toHaveLength(2);
        expect(endpoints[0]).toMatchObject({ documentId: 'doc-1', authAsymId: 'A', authSeqId: 1 });
        expect(endpoints[1]).toMatchObject({ documentId: 'doc-1', authAsymId: 'A', authSeqId: 2 });

        const cbOrCa = buildContactDistanceMeasurement(contact, { documentId: 'doc-1', atomMode: 'cb_or_ca', jobId: 'job-42' });
        expect(cbOrCa).not.toBeNull();
        expect(cbOrCa?.points[0].authAtomId).toBe('CB');
        expect(cbOrCa?.points[1].authAtomId).toBe('CA');

        const caOnly = buildContactDistanceMeasurement(contact, { documentId: 'doc-1', atomMode: 'ca', jobId: 'job-42' });
        expect(caOnly?.points[0].authAtomId).toBe('CA');
        expect(caOnly?.points[1].authAtomId).toBe('CA');

        const residues = sampleResidues();
        expect(matchResidueFromViewerClick(residues, { authAsymId: 'A', authSeqId: 2 })?.aa).toBe('G');
        expect(matchResidueFromViewerClick(residues, { authAsymId: 'A', authSeqId: 11, insertionCode: 'A' })?.aa).toBe('G');
    });
});

describe('frustratometer launch params and workflow surfaces', () => {
    it('merges launch params and replaces prior frustratometer settings cleanly', () => {
        const merged = mergeFrustratometerLaunchParams(
            { frustratometer_settings: { modes: ['smooth'] }, model_id: 'boltz2' },
            true,
            { modes: ['singleresidue', 'mutational'] },
        );
        expect(merged.run_frustratometer).toBe(true);
        expect(merged.frustratometer_settings?.modes).toEqual(['singleresidue', 'mutational']);
        expect(merged.model_id).toBe('boltz2');
        const disabled = mergeFrustratometerLaunchParams(
            { frustratometer_settings: { modes: ['smooth'] }, model_id: 'boltz2' },
            false,
        );
        expect(disabled).toEqual({ model_id: 'boltz2', run_frustratometer: false });

        expect(buildFrustratometerLaunchParams(false)).toEqual({ run_frustratometer: false });
        expect(resolveFrustratometerWorkflowId('boltz2', 'predict')).toBe('structure_prediction');
        expect(resolveFrustratometerWorkflowId('pytorch_frustratometer', 'analyze')).toBeNull();
    });

    it('identifies standalone jobs and workflow sibling views', () => {
        expect(hasFrustratometerResultSurface({ model_id: 'pytorch_frustratometer' })).toBe(true);
        expect(hasFrustratometerResultSurface({ model_id: 'boltz2', params: { run_frustratometer: true } })).toBe(true);
        expect(parseWorkflowResultViewState('?result_model=pytorch_frustratometer').model).toBe('pytorch_frustratometer');
        expect(updateWorkflowResultViewSearch('?tab=1&frustra_scope=old', { model: 'pytorch_frustratometer' })).toBe('?tab=1&result_model=pytorch_frustratometer');
        expect(primaryWorkflowResultModel({ model_id: 'boltz2', mode: 'structure_prediction' })).toBe('structure_prediction');
        const siblings = buildWorkflowModelResults({
            job: { model_id: 'boltz2', mode: 'predict' },
            modelCounts: { boltz2: 2 },
            frustratometerAvailable: true,
        });
        expect(siblings.map((s) => s.modelId)).toEqual(['boltz2', 'pytorch_frustratometer']);
    });
});

describe('FrustratometerSettingsPanel', () => {
    it('renders modes, toggles smooth, and locks singleresidue when requested', () => {
        const onChange = vi.fn();
        const initial = cloneDefaultFrustratometerSettings();
        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        act(() => {
            root.render(
                <FrustratometerSettingsPanel
                    value={initial}
                    onChange={onChange}
                    availableChains={['A', 'B']}
                />,
            );
        });
        expect(container.textContent).toMatch(/PyTorch Frustratometer/i);
        const labels = Array.from(container.querySelectorAll('label'));
        const smoothLabel = labels.find((l) => /Smooth/i.test(l.textContent ?? ''));
        const smoothInput = smoothLabel?.querySelector('input[type="checkbox"]') as HTMLInputElement | null;
        expect(smoothInput).not.toBeNull();
        act(() => {
            smoothInput!.click();
        });
        expect(onChange).toHaveBeenCalled();
        const nextArg = onChange.mock.calls[0][0];
        expect(nextArg.modes).toContain('smooth');

        act(() => {
            root.render(
                <FrustratometerSettingsPanel
                    value={initial}
                    onChange={onChange}
                    lockSingleresidueScan
                />,
            );
        });
        const srLabel = Array.from(container.querySelectorAll('label')).find((l) => /Single-residue/i.test(l.textContent ?? ''));
        const srInput = srLabel?.querySelector('input[type="checkbox"]') as HTMLInputElement | null;
        expect(srInput?.disabled).toBe(true);
        act(() => root.unmount());
    });
});


it('reopens the addressed saved candidate and switches the reads and download together', async () => {
    const job = { id: 'parent', name: 'Parent', model_id: 'boltz2', status: 'completed', params: {} } as Job;
    const prefix = '/api/frustratometer/jobs/parent/';
    const reads: string[] = [];
    const mock = vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
        reads.push(url);
        if (url === prefix + 'fanout') return {data: { candidates: ['first', 'second'].map(candidate_id => ({
            candidate_id, source_filename: 'same.pdb', status: 'completed',
        })) }};
        const { pathname, searchParams } = new URL(url, 'http://test');
        const candidate = searchParams.get('candidate_id');
        if (candidate && pathname === prefix + 'residues') return {data: { residues: [] }};
        if (candidate && pathname === prefix + 'summary') return {data: {
            job_name: candidate, available_modes: [], available_scans: {}, prefix: 'same.pdb', chains: [],
            mode_summaries: {}, repair: {}, passes: [], hotspots: [], artifacts: [{relative_path: 'run_receipt.json', size_bytes: 1}],
        }};
        throw new Error(`Unexpected read ${url}`);
    });
    const client = new QueryClient({defaultOptions: {queries: {retry: false}}});
    const host = document.createElement('div'); document.body.appendChild(host);
    const root = createRoot(host);
    function CurrentLocation() { return <output data-location={useLocation().search} />; }
    async function waitForHeading(name: string) {
        await vi.waitFor(async () => {
            await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
            expect(host.querySelector('h1')?.textContent).toBe(name);
        });
        expect(host.querySelector('[data-structure-url]')?.getAttribute('data-structure-url')).toContain(`/structure?candidate_id=${name}`);
        expect(host.querySelector('a[href*="run_receipt"]')?.getAttribute('href')).toContain(`/artifacts/run_receipt.json?candidate_id=${name}`);
    }
    try {
        await act(async () => root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[
            '/designs/parent?result_model=pytorch_frustratometer&frustratometer_candidate=second',
        ]}><Routes><Route path="/designs/:jobId" element={<><CurrentLocation /><FrustratometerResultsViewer job={job}/></>}/></Routes>
        </MemoryRouter></QueryClientProvider>));
        await waitForHeading('second');
        expect(reads).not.toContain(prefix + 'summary?candidate_id=first');
        const select = host.querySelector('label select') as HTMLSelectElement;
        await act(async () => { select.value = 'first'; select.dispatchEvent(new Event('change', { bubbles: true })); });
        await waitForHeading('first');
        expect(host.querySelector('[data-location]')?.getAttribute('data-location')).toContain('frustratometer_candidate=first');
        expect(reads).toEqual(expect.arrayContaining(['first', 'second'].flatMap(id => [
            `${prefix}summary?candidate_id=${id}`, `${prefix}residues?candidate_id=${id}`,
        ])));
        expect(reads).not.toContain(prefix + 'summary');
    } finally {
        await act(async () => root.unmount()); client.clear(); mock.mockRestore();
    }
});


it('starts a separate analysis of the selected saved structure only on request', async () => {
    const host = document.body.appendChild(document.createElement('div'));
    const root = createRoot(host);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const openJob = vi.fn();
    const targets = vi.spyOn(api, 'get').mockResolvedValue({ data: [] });
    const submit = vi.spyOn(api, 'post').mockResolvedValue({ data: { id: 'analysis-job' } });
    const button = (text: string) => Array.from(host.querySelectorAll('button')).find(b => b.textContent?.trim() === text);
    try {
        await act(async () => root.render(<QueryClientProvider client={client}><MemoryRouter>
            <SelectedStructureAnalysis jobId="source" designId="second-sample" onOpenJob={openJob} />
        </MemoryRouter></QueryClientProvider>));
        expect(targets).not.toHaveBeenCalled();
        await act(async () => host.querySelector('summary')!.click());
        await vi.waitFor(async () => { await act(async () => {}); expect(button('Run frustration analysis')).toBeDefined(); });
        expect(submit).not.toHaveBeenCalled();
        await act(async () => button('Run frustration analysis')!.click());
        expect(submit).toHaveBeenCalledTimes(1);
        expect(submit).toHaveBeenCalledWith('/api/frustratometer/candidates/handoff', expect.objectContaining({
            source_job_id: 'source', design_id: 'second-sample', structure_path: null, execution_target_id: null,
        }));
        await vi.waitFor(async () => { await act(async () => {}); expect(button('Open results')).toBeDefined(); });
        await act(async () => button('Open results')!.click());
        expect(openJob).toHaveBeenCalledWith('analysis-job');
    } finally {
        await act(async () => root.unmount()); client.clear(); submit.mockRestore(); targets.mockRestore();
    }
});

it('does not compute stats on GET and polls queued compute runs', async () => {
    const host = document.body.appendChild(document.createElement('div'));
    const root = createRoot(host);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    let phase: 'not_computed' | 'queued' | 'ready' = 'not_computed';
    const getSpy = vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
        if (url.includes('/summary')) {
            const data = {
                job_name: '1UBQ',
                available_modes: ['singleresidue'],
                available_scans: {},
                prefix: '1UBQ.pdb',
                chains: ['A'],
                mode_summaries: {
                    singleresidue: {
                        total: 3,
                        scored: 2,
                        highly_count: 1,
                        neutral_count: 0,
                        minimally_count: 1,
                        median_frst_index: phase === 'ready' ? 0.424 : null,
                    },
                },
                repair: {},
                passes: [],
                hotspots: [],
                artifacts: [],
                stats_status: phase,
                stats_run: phase === 'ready' ? { run_id: 'tk-99' } : null,
                analysis_run_id: phase === 'not_computed' ? null : 'ar-1',
                stale: false,
                histogram_bins: 20,
                shared_bins: false,
            };
            if (phase === 'queued') phase = 'ready';
            return { data };
        }
        if (url.includes('/residues')) return { data: { residues: sampleResidues() } };
        return { data: [] };
    });
    const postSpy = vi.spyOn(api, 'post').mockImplementation(async () => {
        phase = 'queued';
        return { data: { run_id: 'ar-1', status: 'queued' } };
    });
    const job = { id: 'j-stats', name: '1UBQ', model_id: 'pytorch_frustratometer', mode: 'analyze', status: 'completed', params: {} } as never;
    try {
        await act(async () => root.render(<QueryClientProvider client={client}><MemoryRouter><FrustratometerResultsViewer job={job} /></MemoryRouter></QueryClientProvider>));
        await vi.waitFor(() => expect(host.textContent).toContain('Not computed'));
        expect(postSpy).not.toHaveBeenCalled();
        const computeBtn = Array.from(host.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Compute');
        expect(computeBtn).toBeDefined();
        await act(async () => computeBtn!.click());
        expect(postSpy).toHaveBeenCalledWith('/api/frustratometer/jobs/j-stats/summary/recompute', { histogram_bins: 20, shared_bins: false });
        await vi.waitFor(() => expect(host.textContent).toContain('Open in Stats'), { timeout: 4000 });
        const statsLink = Array.from(host.querySelectorAll('a')).find((a) => a.textContent?.includes('Open in Stats'));
        expect(statsLink?.getAttribute('href')).toContain('run_id=tk-99');
    } finally {
        await act(async () => root.unmount());
        client.clear();
        getSpy.mockRestore();
        postSpy.mockRestore();
        host.remove();
    }
});

function hexToRgb(hex: string): string {
    const clean = hex.replace('#', '');
    const r = Number.parseInt(clean.slice(0, 2), 16);
    const g = Number.parseInt(clean.slice(2, 4), 16);
    const b = Number.parseInt(clean.slice(4, 6), 16);
    return `rgb(${r}, ${g}, ${b})`;
}

function buildSampleMutations(): FrustratometerMutationRow[] {
    const rows: FrustratometerMutationRow[] = [];
    for (const [resIdx, authSeq, insCode, label, wt, nativeScore] of [
        [1, 10, '', 'A:10', 'A', -1.4] as const,
        [2, 11, 'A', 'A:11A', 'G', 0.72] as const,
    ]) {
        CANONICAL_AMINO_ACIDS.forEach((aa, idx) => {
            const score = aa === wt ? nativeScore : Number((-1.3 + idx * 0.13).toFixed(3));
            rows.push({
                chain: 'A',
                res_idx: resIdx,
                auth_chain: 'A',
                auth_seq: authSeq,
                ins_code: insCode,
                label_chain: 'A',
                label_seq: resIdx,
                status: 'original',
                is_observed: true,
                label,
                aa_native: wt,
                aa_mutant: aa,
                native_energy: -3.5,
                mutant_energy: Number((-3.5 + idx * 0.1).toFixed(3)),
                frst_index: score,
                frst_state: classifyFrustrationIndex('singleresidue', score),
            });
        });
    }
    return rows;
}

function buildReadySummaryWithMutations(): FrustratometerSummary {
    const perAminoAcid = Object.fromEntries(
        CANONICAL_AMINO_ACIDS.map((aa, idx) => [
            aa,
            {
                count: 2,
                mean: 2.5 + idx * 0.01,
                median: 6.543 + idx * 0.01,
                std: 1.234,
                min: -3.21,
                max: 8.76,
                q1: 1.111,
                q3: 7.777,
                iqr: 6.666,
                histogram: null,
            },
        ]),
    );
    return {
        contract: 'pytorch_frustratometer.summary.v1',
        model_id: 'pytorch_frustratometer',
        stats_status: 'ready',
        stats_unavailable_reason: null,
        stats_run: { run_id: 'tk-ready-1', tool_id: 'descriptive.summary' },
        stale: false,
        analysis_run_id: 'ar-ready-1',
        histogram_bins: 10,
        shared_bins: false,
        job_id: 'j-full',
        job_status: 'completed',
        job_name: 'Full 1UBQ',
        prefix: '1UBQ.pdb',
        settings: null,
        source: null,
        package_version: '0.1.0',
        image_digest: null,
        passes: [],
        thresholds: { ...FRUSTRATOMETER_THRESHOLDS },
        available_modes: ['singleresidue', 'mutational', 'smooth'],
        available_scans: { singleresidue_mutations: true, mutational_contact_mutations: false },
        chains: ['A'],
        mode_summaries: {
            singleresidue: {
                total: 3, scored: 2, unavailable: 1,
                highly_count: 1, neutral_count: 0, minimally_count: 1,
                highly_fraction: 0.5, neutral_fraction: 0, minimally_fraction: 0.5,
                mean_frst_index: 3.333, median_frst_index: 5.432, std_frst_index: 1.5,
                min_frst_index: -2.0, max_frst_index: 6.0, q1_frst_index: 1.0, q3_frst_index: 5.8, iqr_frst_index: 4.8,
                histogram: { edges: [-2.0, -1.0, 0.55, 2.0], bin_edges: [-2.0, -1.0, 0.55, 2.0], counts: [1, 0, 1] },
            },
            mutational: {
                total: 4, scored: 4, unavailable: 0,
                highly_count: 1, neutral_count: 2, minimally_count: 1,
                highly_fraction: 0.25, neutral_fraction: 0.5, minimally_fraction: 0.25,
                mean_frst_index: 0.1, median_frst_index: 0.2, std_frst_index: 0.7,
                min_frst_index: -1.5, max_frst_index: 1.5, q1_frst_index: -0.5, q3_frst_index: 0.9, iqr_frst_index: 1.4,
                histogram: { edges: [-1.5, 0.0, 1.5], bin_edges: [-1.5, 0.0, 1.5], counts: [2, 2] },
            },
            smooth: {
                total: 4, scored: 4, unavailable: 0,
                highly_count: 1, neutral_count: 2, minimally_count: 1,
                highly_fraction: 0.25, neutral_fraction: 0.5, minimally_fraction: 0.25,
                mean_frst_index: -0.2, median_frst_index: -0.1, std_frst_index: 0.8,
                min_frst_index: -1.8, max_frst_index: 1.4, q1_frst_index: -1.0, q3_frst_index: 0.6, iqr_frst_index: 1.6,
                histogram: { edges: [-2.0, -1.2, 0.8, 2.0], bin_edges: [-2.0, -1.2, 0.8, 2.0], counts: [1, 2, 1] },
            },
        },
        mutation_scan_statistics: {
            per_amino_acid: perAminoAcid,
            per_residue_alternatives: {
                'A:1': { count: 19, mean: 0.1, median: 4.987, std: 0.9, min: -1.3, max: 1.17, q1: -0.5, q3: 0.5, iqr: 1.0 },
                'A:2': { count: 19, mean: 0.2, median: -5.321, std: 0.8, min: -1.3, max: 1.17, q1: -0.4, q3: 0.6, iqr: 1.0 },
            },
            per_residue_alternatives_truncated: false,
        },
        hotspots: [],
        repair: { total: 3, observed: 2, gap_inserted: 1, excluded: 0 },
        artifacts: [],
    };
}

describe('FrustratometerResultsViewer clarity, 3D legend, full Plotly analytics, and parent-candidate reanalysis', () => {
    it('shows Single-residue/Contact labels, exact 3D color legend, Open charts jump, and full 20-AA Plotly suite with Stats Toolkit sentinels', async () => {
        const host = document.body.appendChild(document.createElement('div'));
        const root = createRoot(host);
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const residues = sampleResidues().map((r, idx) => ({
            ...r,
            mutational_5adens: idx < 2 ? { total: 5, n_highly: 1, n_neutral: 2, n_minimally: 2, rel_highly: 0.2, rel_neutral: 0.4, rel_minimally: 0.4 } : undefined,
        }));
        const mutations = buildSampleMutations();
        const summary = buildReadySummaryWithMutations();
        const contact = sampleContact('A', 'G');

        const getSpy = vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
            if (url.includes('/summary')) return { data: summary };
            if (url.includes('/residues')) return { data: { residues } };
            if (url.includes('/mutations')) return { data: { amino_acids: [...CANONICAL_AMINO_ACIDS], mutations } };
            if (url.includes('/contacts')) return { data: { mode: 'mutational', total: 1, offset: 0, limit: 50, contacts: [contact], has_mutational_contact_scan: false, thresholds: FRUSTRATOMETER_THRESHOLDS.mutational } };
            return { data: [] };
        });

        const job = { id: 'j-full', name: 'Full 1UBQ', model_id: 'pytorch_frustratometer', mode: 'analyze', status: 'completed', params: {} } as Job;
        try {
            await act(async () => root.render(<QueryClientProvider client={client}><MemoryRouter><FrustratometerResultsViewer job={job} /></MemoryRouter></QueryClientProvider>));
            await vi.waitFor(() => expect(host.querySelector('[data-frustratometer-3d-legend=true]')).not.toBeNull());

            const legend = host.querySelector('[data-frustratometer-3d-legend=true]')!;
            expect(legend.textContent).toContain('Highly frustrated (<= -1.0)');
            expect(legend.textContent).toContain('Neutral (-1.0 to 0.55)');
            expect(legend.textContent).toContain('Minimally frustrated (> 0.55)');
            expect(legend.textContent).toContain('Unavailable / rebuilt');
            const swatchColors = Array.from(legend.querySelectorAll('span[aria-hidden=true]')).map((el) => (el as HTMLElement).style.backgroundColor);
            expect(swatchColors).toEqual([
                hexToRgb(FRUSTRATOMETER_HEX.highly),
                hexToRgb(FRUSTRATOMETER_HEX.neutral),
                hexToRgb(FRUSTRATOMETER_HEX.minimally),
                hexToRgb(FRUSTRATOMETER_HEX.unavailable),
            ]);

            const inspector = host.querySelector('[data-frustratometer-inspector]')!;
            expect(inspector.textContent).toContain('Single-residue frustration index');
            const table = host.querySelector('[data-frustratometer-residue-table]')!;
            expect(table.querySelector('thead')?.textContent).toContain('Single-residue frustration index');

            const contactsTab = Array.from(host.querySelectorAll('button[role=tab]')).find((b) => b.textContent?.startsWith('Contacts'))!;
            await act(async () => contactsTab.click());
            await vi.waitFor(() => expect(host.textContent).toContain('A:10'));
            const contactRow = host.querySelector('tbody tr') as HTMLElement | null;
            if (contactRow) {
                await act(async () => contactRow.click());
                await vi.waitFor(() => expect(host.querySelector('[data-frustratometer-inspector]')?.textContent).toContain('Contact frustration index'));
            }

            const openChartsBtn = host.querySelector('button[data-frustratometer-open-charts=true]') as HTMLButtonElement;
            expect(openChartsBtn?.textContent?.trim()).toBe('Open charts');
            await act(async () => openChartsBtn.click());
            await vi.waitFor(() => expect(host.querySelector('[data-frustratometer-mutation-landscape]')).not.toBeNull(), { timeout: 4000 });

            const titles = renderedPlots.map((p) => String(p.layout?.title?.text ?? ''));
            expect(titles).toEqual(expect.arrayContaining([
                'Single-residue frustration index along sequence',
                'Mode frustration score distributions (Stats Toolkit)',
                'Single-residue frustration histogram (Stats Toolkit)',
                '5Å contact frustration density (mutational)',
                'Class counts across computed modes',
                'Complete 20-AA single-residue score heatmap',
                'Score distributions by amino acid (Stats Toolkit)',
                'Best and worst alternatives along sequence',
                'Frustration classes among alternatives',
                'Native versus typical alternative (Stats Toolkit)',
                'Frustration classes by amino acid',
            ]));

            const modeBox = renderedPlots.find((p) => p.layout?.title?.text === 'Mode frustration score distributions (Stats Toolkit)')!;
            expect(modeBox.data[0].median).toEqual([5.432]);
            expect(modeBox.data[0].q1).toEqual([1.0]);
            expect(modeBox.data[0].q3).toEqual([5.8]);

            const aaBox = renderedPlots.find((p) => p.layout?.title?.text === 'Score distributions by amino acid (Stats Toolkit)')!;
            expect(aaBox.data).toHaveLength(20);
            expect(aaBox.data[0].median).toEqual([6.543]);
            expect(aaBox.data[0].q1).toEqual([1.111]);
            expect(aaBox.data[0].q3).toEqual([7.777]);

            const nativeVsAlt = renderedPlots.find((p) => p.layout?.title?.text === 'Native versus typical alternative (Stats Toolkit)')!;
            expect(nativeVsAlt.data[0].y).toEqual([4.987, -5.321, null]);

            const histGroup = host.querySelector('[data-frustratometer-mode-distributions]')!;
            const smoothBtn = Array.from(histGroup.querySelectorAll('button')).find((b) => b.textContent?.includes('Smooth')) as HTMLButtonElement;
            expect(smoothBtn).toBeDefined();
            await act(async () => smoothBtn.click());
            const smoothHist = [...renderedPlots].reverse().find((p) => p.layout?.title?.text === 'Smooth (inverted) frustration histogram (Stats Toolkit)');
            expect(smoothHist).toBeDefined();
            expect(smoothHist!.layout.shapes.map((s: any) => s.x0)).toEqual([0.8, -1.2]);

            const heatmapPlot = [...renderedPlots].reverse().find((p) => p.layout?.title?.text === 'Complete 20-AA single-residue score heatmap')!;
            expect(heatmapPlot.data[0].colorscale).toBe('RdBu');
            expect(heatmapPlot.data[0].zmid).toBe(0);
            await act(async () => heatmapPlot.onClick?.({ points: [{ customdata: ['A:2', 'D'] }] }));
            await vi.waitFor(() => expect(host.querySelector('[data-frustratometer-inspector]')?.textContent).toContain('Selected substitution: G→D'));
        } finally {
            await act(async () => root.unmount());
            client.clear();
            getSpy.mockRestore();
            host.remove();
        }
    });

    it('renders Stats Toolkit pending and truncation notices with zero client-side box/median fallbacks', async () => {
        const host = document.body.appendChild(document.createElement('div'));
        const root = createRoot(host);
        const residues = sampleResidues();
        const mutations = buildSampleMutations();
        const pendingSummary: FrustratometerSummary = {
            ...buildReadySummaryWithMutations(),
            stats_status: 'not_computed',
            stats_run: null,
            mutation_scan_statistics: null,
        };
        try {
            await act(async () => root.render(<FrustratometerPlotlyAnalytics summary={pendingSummary} residues={residues} mutations={mutations} />));
            expect(host.querySelector('[data-stats-toolkit-required=mode-box]')?.textContent).toContain('Click Compute');
            expect(host.querySelector('[data-stats-toolkit-required=mode-histogram]')?.textContent).toContain('Click Compute');
            expect(host.querySelector('[data-stats-toolkit-required=aa-box]')?.textContent).toContain('Click Compute');
            expect(host.querySelector('[data-stats-toolkit-required=native-vs-alt]')?.textContent).toContain('Click Compute');
            expect(renderedPlots.some((p) => p.data.some((t: any) => t.type === 'box'))).toBe(false);

            const truncatedSummary: FrustratometerSummary = {
                ...buildReadySummaryWithMutations(),
                mutation_scan_statistics: {
                    per_amino_acid: buildReadySummaryWithMutations().mutation_scan_statistics!.per_amino_acid,
                    per_residue_alternatives: {},
                    per_residue_alternatives_truncated: true,
                },
            };
            await act(async () => root.render(<FrustratometerPlotlyAnalytics summary={truncatedSummary} residues={residues} mutations={mutations} />));
            expect(host.querySelector('[data-per-residue-alternatives-truncated=true]')?.textContent).toContain('per_residue_alternatives_truncated');
        } finally {
            await act(async () => root.unmount());
            host.remove();
        }
    });

    it('wires reanalyzeFrustratometerJob and Reanalyze details panel for both standalone and parent-candidate publications', async () => {
        const directPost = vi.spyOn(api, 'post').mockResolvedValue({ data: { id: 're-job-1' } });
        try {
            await reanalyzeFrustratometerJob('standalone-1', { job_name: 'Retry A', execution_target_id: null });
            expect(directPost).toHaveBeenLastCalledWith('/api/frustratometer/jobs/standalone-1/reanalyze', expect.objectContaining({
                job_name: 'Retry A',
            }));
            expect(directPost.mock.calls[0][1]).not.toHaveProperty('candidate_id');

            await reanalyzeFrustratometerJob({ jobId: 'parent-9', candidateId: 'cand-b' }, { job_name: 'Retry Cand', execution_target_id: null });
            expect(directPost).toHaveBeenLastCalledWith('/api/frustratometer/jobs/parent-9/reanalyze?candidate_id=cand-b', expect.objectContaining({
                job_name: 'Retry Cand',
                candidate_id: 'cand-b',
            }));
        } finally {
            directPost.mockRestore();
        }

        const host = document.body.appendChild(document.createElement('div'));
        const root = createRoot(host);
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const openJob = vi.fn();
        const parentJob = { id: 'parent-9', name: 'Parent Boltz', model_id: 'boltz2', status: 'completed', params: {} } as Job;
        const getSpy = vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
            if (url === '/api/frustratometer/jobs/parent-9/fanout') {
                return { data: { candidates: [{ candidate_id: 'cand-b', source_filename: 'design_b.pdb', status: 'completed' }] } };
            }
            if (url.includes('/summary')) {
                return {
                    data: {
                        ...buildReadySummaryWithMutations(),
                        job_name: 'design_b',
                        available_scans: { singleresidue_mutations: false, mutational_contact_mutations: false },
                    },
                };
            }
            if (url.includes('/residues')) return { data: { residues: sampleResidues() } };
            return { data: [] };
        });
        const postSpy = vi.spyOn(api, 'post').mockResolvedValue({ data: { id: 'reanalyze-99' } });
        try {
            await act(async () => root.render(
                <QueryClientProvider client={client}>
                    <MemoryRouter initialEntries={['/designs/parent-9?result_model=pytorch_frustratometer&frustratometer_candidate=cand-b']}>
                        <Routes>
                            <Route path='/designs/:jobId' element={<FrustratometerResultsViewer job={parentJob} onOpenJob={openJob} />} />
                        </Routes>
                    </MemoryRouter>
                </QueryClientProvider>,
            ));
            await vi.waitFor(() => expect(host.textContent).toContain('Reanalyze this structure with updated settings'));
            expect(host.textContent).not.toContain('Analyze an updated structure (candidate handoff)');

            const reanalyzeSummary = Array.from(host.querySelectorAll('summary')).find((el) => el.textContent?.includes('Reanalyze this structure with updated settings'))!;
            await act(async () => reanalyzeSummary.click());
            const queueBtn = Array.from(host.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Queue reanalysis')!;
            await act(async () => queueBtn.click());

            await vi.waitFor(() => expect(postSpy).toHaveBeenCalledWith(
                '/api/frustratometer/jobs/parent-9/reanalyze?candidate_id=cand-b',
                expect.objectContaining({ candidate_id: 'cand-b' }),
            ));
            await vi.waitFor(() => expect(host.textContent).toContain('Queued job reanalyze-99'));
            const openBtn = Array.from(host.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Open job')!;
            await act(async () => openBtn.click());
            expect(openJob).toHaveBeenCalledWith('reanalyze-99');
        } finally {
            await act(async () => root.unmount());
            client.clear();
            getSpy.mockRestore();
            postSpy.mockRestore();
            host.remove();
        }
    });
});
