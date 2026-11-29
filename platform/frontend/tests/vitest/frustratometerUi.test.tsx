// @vitest-environment jsdom
import { SelectedStructureAnalysis } from '../../src/components/frustratometer/SelectedStructureAnalysis';
import React, { act } from 'react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { api, type Job } from '../../src/lib/api';
import FrustratometerResultsViewer from '../../src/components/frustratometer/FrustratometerResultsViewer';

vi.mock('../../src/structureViewer/StructureWorkbench', () => ({
    StructureWorkbench: ({ structureUrl }: { structureUrl: string }) => <output data-structure-url={structureUrl} />,
}));
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';

Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', { configurable: true, value: true });
afterEach(() => document.body.replaceChildren());
import {
    DEFAULT_FRUSTRATOMETER_SETTINGS,
    FRUSTRATOMETER_THRESHOLDS,
    classifyFrustrationIndex,
    cloneDefaultFrustratometerSettings,
    formatFrustrationStateLabel,
    formatResidueIdentityLabel,
    formatThresholdNote,
    hydrateFrustratometerSettings,
    inferStructureFormat,
    type FrustratometerContactRow,
    type FrustratometerResidueRow,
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
