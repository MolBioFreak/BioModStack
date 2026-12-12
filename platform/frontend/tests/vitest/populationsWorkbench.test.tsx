import React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/lib/api';
import { ThemeProvider } from '../../src/components/ThemeProvider';
import { ResultsViewer } from '../../src/components/ResultsViewer';
import { PopulationsWorkbench } from '../../src/features/populations';
import {
    buildCandidateParentHref,
    buildPopulationExportUrl,
    buildStatsToolkitRunHref,
    type PopulationRunResponse,
} from '../../src/lib/api/populations';

const engines = vi.hoisted(() => ({ plotImports: 0, molstarMounts: 0 }));
vi.mock('react-plotly.js', () => {
    engines.plotImports += 1;
    return { default: () => <div data-plot /> };
});
vi.mock('../../src/components/MolstarViewerImpl', () => ({
    default: (props: { structureUrl?: string }) => {
        React.useEffect(() => { engines.molstarMounts += 1; }, []);
        return <div data-mock-molstar={props.structureUrl ?? ''} />;
    },
}));
vi.mock('../../src/components/EpitopeMolstarViewerImpl', () => ({ default: () => <div /> }));

interface MockCall {
    method: string;
    url: string;
    params: Record<string, unknown>;
    body: unknown;
}

let tree: ReactTestRenderer | undefined;
let client: QueryClient;
const originalAdapter = api.defaults.adapter;
const calls: MockCall[] = [];

function nodeText(node: ReactTestInstance | string | number | null | undefined): string {
    if (node === null || node === undefined) return '';
    if (typeof node === 'string' || typeof node === 'number') return String(node);
    return (node.children ?? []).map((child) => nodeText(child as ReactTestInstance | string)).join('');
}

async function flush(ticks = 6) {
    for (let i = 0; i < ticks; i += 1) {
        await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 0));
        });
    }
}

function makeSampleRun(overrides?: Partial<PopulationRunResponse>): PopulationRunResponse {
    return {
        run_id: 'pop_9f2a',
        analysis_type: 'conformational_population',
        subject_kind: 'selection',
        subject_id: 'sel_sig_9f2a',
        status: 'completed',
        cache_hit: true,
        stale: false,
        params: {
            sources: [
                { source_kind: 'cm_ensemble', source_id: 'be2_eq_09', group: 'BioEmu2 EQ', role: 'independent_draws' },
                { source_kind: 'md_trajectory', source_id: 'md_300k', group: 'MD 300K', role: 'ordered_replicas' },
            ],
            definition: {
                schema_version: 'bms.population_definition.v1',
                event_mode: 'exclusive',
                other_label: 'Other',
                unknown_label: 'Unknown',
                unknown_labels: ['Unknown'],
                overlap_policy: 'explicit_precedence',
                pbc_policy: 'min_image',
                observable: {
                    kind: 'geometry',
                    metric: 'distance',
                    unit: 'angstrom',
                    pbc_policy: 'min_image',
                    fit_selection: 'Chain A CA 1-280',
                    sites: [
                        { chain: 'A', resname: 'Cys', resseq: 142, atom_name: 'SG', label: 'A:Cys142:SG' },
                        { chain: 'A', resname: 'His', resseq: 218, atom_name: 'NE2', label: 'A:His218:NE2' },
                    ],
                },
                state_rules: [
                    { label: 'Open', rule_id: 'r_open', kind: 'interval', upper: 4.2, upper_inclusive: true, priority: 1 },
                    { label: 'Closed', rule_id: 'r_closed', kind: 'interval', lower: 6.0, lower_inclusive: true, priority: 2 },
                ],
                measurement_digest: 'meas_abc123',
            },
            estimate: { sampling_basis: 'time_series', unit_of_independence: 'replica', max_time_gap: 5 },
            interval: { method: 'block_bootstrap', coverage: 0.95 },
            contrasts: [{ left: 'BioEmu2 EQ', right: 'MD 300K', label: 'MD 300K - BioEmu2 EQ', state: 'Open' }],
        },
        stats_run: { run_id: 'st_71c4', tool_id: 'descriptive.state_occupancy', method_version: '1.0.0' },
        artifacts: { result_json: 'analyses/pop_9f2a/result.json' },
        summary: {
            toolkit_status: 'saved_snapshot',
            row_count: 1440,
            eligible_count: 1396,
            excluded_count: 44,
            sampling_basis: 'time_series',
            event_mode: 'exclusive',
            unit_of_independence: 'replica',
            source_freshness: {
                stale: false,
                has_changed_sources: false,
                has_removed_sources: false,
                has_unknown_revision_sources: false,
                has_inaccessible_sources: false,
                sources: [
                    {
                        source_kind: 'cm_ensemble',
                        source_id: 'be2_eq_09',
                        group: 'BioEmu2 EQ',
                        role: 'independent_draws',
                        saved_revision: 'pub_be2_09',
                        state: 'current',
                        accessible: true,
                        stale: false,
                        removed: false,
                        unknown_revision: false,
                    },
                    {
                        source_kind: 'md_trajectory',
                        source_id: 'md_300k',
                        group: 'MD 300K',
                        role: 'ordered_replicas',
                        saved_revision: 'md_rev_03',
                        state: 'current',
                        accessible: true,
                        stale: false,
                        removed: false,
                        unknown_revision: false,
                    },
                ],
            },
        },
        result: {
            schema_version: 'bms.population_projection.v1',
            sampling_basis: 'time_series',
            event_mode: 'exclusive',
            unit_of_independence: 'replica',
            categories: ['Open', 'Closed', 'Other'],
            unknown_labels: ['Unknown'],
            group_order: ['BioEmu2 EQ', 'MD 300K', 'MD 330K'],
            selected_unique_count: 1440,
            eligible_count: 1396,
            excluded_count: 44,
            reconciliation: {
                requested_count: 1440,
                returned_count: 1440,
                selected_unique_count: 1440,
                eligible_count: 1396,
                excluded_count: 44,
                excluded_by_reason: { missing_atom: 12, nonfinite: 8, time_gap: 24 },
                covered_time: 410,
                excluded_duration: 10,
                time_unit: 'ns',
            },
            mapping_diagnostics: {
                eligible_count: 1396,
                excluded_count: 44,
                excluded_by_reason: { missing_cys142_sg: 12, nonfinite: 8, time_gap: 24 },
            },
            groups: [
                {
                    group: 'BioEmu2 EQ',
                    reconciliation: { selected_unique_count: 240, eligible_count: 232, excluded_count: 8, excluded_by_reason: { missing_atom: 5, nonfinite: 3 } },
                    support: { independent_unit: 'observation', independent_unit_count: 232 },
                    states: [
                        {
                            state: 'Open',
                            positive_count: 135,
                            negative_count: 97,
                            eligible_count: 232,
                            excluded_count: 8,
                            fraction: 0.582,
                            interval: { low: 0.518, high: 0.644, coverage: 0.95, method: 'wilson', independent_unit: 'observation', unit_count: 232 },
                        },
                        {
                            state: 'Closed',
                            positive_count: 66,
                            negative_count: 166,
                            eligible_count: 232,
                            excluded_count: 8,
                            fraction: 0.284,
                            interval: { low: 0.230, high: 0.346, coverage: 0.95, method: 'wilson', independent_unit: 'observation', unit_count: 232 },
                        },
                        {
                            state: 'Other',
                            positive_count: 31,
                            negative_count: 201,
                            eligible_count: 232,
                            excluded_count: 8,
                            fraction: 0.134,
                            interval: { low: 0.096, high: 0.184, coverage: 0.95, method: 'wilson', independent_unit: 'observation', unit_count: 232 },
                        },
                    ],
                },
                {
                    group: 'MD 300K',
                    reconciliation: { selected_unique_count: 1160, eligible_count: 1124, excluded_count: 36, excluded_by_reason: { missing_atom: 7, nonfinite: 5, time_gap: 24 }, covered_time: 410, excluded_duration: 10, time_unit: 'ns' },
                    support: { independent_unit: 'replica', independent_unit_count: 3, replica_count: 3, covered_time: 410, excluded_duration: 10, time_unit: 'ns' },
                    states: [
                        {
                            state: 'Open',
                            positive_count: 469,
                            negative_count: 655,
                            eligible_count: 1124,
                            excluded_count: 36,
                            fraction: 0.417,
                            frame_fraction: 0.6667,
                            time_fraction: 0.25,
                            equal_replica_fraction: 0.625,
                            pooled_time_fraction: 0.6667,
                            interval: { low: 0.334, high: 0.502, coverage: 0.95, method: 'block_bootstrap', independent_unit: 'replica', unit_count: 3 },
                        },
                        {
                            state: 'Closed',
                            positive_count: 439,
                            negative_count: 685,
                            eligible_count: 1124,
                            excluded_count: 36,
                            fraction: 0.391,
                            interval: { low: 0.308, high: 0.479, coverage: 0.95, method: 'block_bootstrap', independent_unit: 'replica', unit_count: 3 },
                        },
                        {
                            state: 'Other',
                            positive_count: 216,
                            negative_count: 908,
                            eligible_count: 1124,
                            excluded_count: 36,
                            fraction: 0.192,
                            interval: { low: 0.128, high: 0.267, coverage: 0.95, method: 'block_bootstrap', independent_unit: 'replica', unit_count: 3 },
                        },
                    ],
                },
                {
                    group: 'MD 330K',
                    reconciliation: { selected_unique_count: 40, eligible_count: 40, excluded_count: 0, excluded_by_reason: {} },
                    support: { independent_unit: 'replica', independent_unit_count: 1, replica_count: 1, covered_time: 40, time_unit: 'ns' },
                    states: [
                        {
                            state: 'Open',
                            positive_count: 14,
                            negative_count: 26,
                            eligible_count: 40,
                            excluded_count: 0,
                            fraction: 0.34,
                            unavailable_reason: 'n_repl = 1 (descriptive only)',
                            interval: { low: null, high: null, unavailable_reason: 'n_repl = 1' },
                        },
                    ],
                },
            ],
            contrasts: [
                {
                    label: 'MD 300K - BioEmu2 EQ',
                    state: 'Open',
                    left_group: 'BioEmu2 EQ',
                    right_group: 'MD 300K',
                    direction: 'right_minus_left',
                    difference: -0.165,
                    interval: { low: -0.268, high: -0.061, coverage: 0.95, method: 'block_bootstrap', independent_unit: 'replica', unit_count: 3 },
                },
                {
                    label: 'MD 300K - BioEmu2 EQ',
                    state: 'Closed',
                    left_group: 'BioEmu2 EQ',
                    right_group: 'MD 300K',
                    direction: 'right_minus_left',
                    difference: 0.107,
                    interval: { low: 0.004, high: 0.209, coverage: 0.95, method: 'block_bootstrap', independent_unit: 'replica', unit_count: 3 },
                },
                {
                    label: 'MD 300K - BioEmu2 EQ',
                    state: 'Other',
                    left_group: 'BioEmu2 EQ',
                    right_group: 'MD 300K',
                    direction: 'right_minus_left',
                    difference: 0.058,
                    interval: { low: -0.024, high: 0.142, coverage: 0.95, method: 'block_bootstrap', independent_unit: 'replica', unit_count: 3 },
                },
            ],
            observations: [
                {
                    observation_id: 'md_r1_000',
                    group: 'MD 300K',
                    source_id: 'md_300k',
                    source_label: 'MD 300K · rep1',
                    state: 'Open',
                    value: 3.75,
                    unit: 'angstrom',
                    exclusion_reason: null,
                    replica_id: 'rep1',
                    time: 0,
                    time_unit: 'ns',
                    model_number: 2,
                    is_representative: true,
                    prep_displacement: 1.42,
                    candidate_ref: {
                        kind: 'design',
                        job_id: 'rfd4p-0418',
                        design_id: 'cand_seed101_s03',
                        document: { artifact_id: 'art_m2', target_state: 'open', model: 2 },
                    },
                    resolved_atoms: [
                        { chain: 'A', resname: 'Cys', resseq: 142, atom_name: 'SG', label: 'A:Cys142:SG' },
                        { chain: 'A', resname: 'His', resseq: 218, atom_name: 'NE2', label: 'A:His218:NE2' },
                    ],
                },
                {
                    observation_id: 'md_r1_200',
                    group: 'MD 300K',
                    source_id: 'md_300k',
                    source_label: 'MD 300K · rep1',
                    state: 'Closed',
                    value: 6.32,
                    unit: 'angstrom',
                    exclusion_reason: null,
                    replica_id: 'rep1',
                    time: 200,
                    time_unit: 'ns',
                    model_number: 2,
                    is_representative: false,
                    prep_displacement: 1.42,
                    candidate_ref: {
                        kind: 'design',
                        job_id: 'rfd4p-0418',
                        design_id: 'cand_seed101_s03',
                        document: { artifact_id: 'art_m2', target_state: 'open', model: 2 },
                    },
                    resolved_atoms: [
                        { chain: 'A', resname: 'Cys', resseq: 142, atom_name: 'SG', label: 'A:Cys142:SG' },
                        { chain: 'A', resname: 'His', resseq: 218, atom_name: 'NE2', label: 'A:His218:NE2' },
                    ],
                },
                {
                    observation_id: 'md_r2_000',
                    group: 'MD 300K',
                    source_id: 'md_300k',
                    source_label: 'MD 300K · rep2',
                    state: 'Open',
                    value: 3.84,
                    unit: 'angstrom',
                    exclusion_reason: null,
                    replica_id: 'rep2',
                    time: 0,
                    time_unit: 'ns',
                    model_number: 2,
                    additional_flags: ['time_gap'],
                    candidate_ref: {
                        kind: 'native_document',
                        job_id: 'rfd4p-0418',
                        artifact_id: 'art_m2',
                        target_state: 'open',
                        model: 2,
                    },
                    resolved_atoms: [
                        { chain: 'A', resname: 'Cys', resseq: 142, atom_name: 'SG', label: 'A:Cys142:SG' },
                        { chain: 'A', resname: 'His', resseq: 218, atom_name: 'NE2', label: 'A:His218:NE2' },
                    ],
                },
                {
                    observation_id: 'md_r2_215',
                    group: 'MD 300K',
                    source_id: 'md_300k',
                    source_label: 'MD 300K · rep2',
                    state: 'Other',
                    value: 4.88,
                    unit: 'angstrom',
                    exclusion_reason: null,
                    replica_id: 'rep2',
                    time: 215,
                    time_unit: 'ns',
                    model_number: 2,
                    candidate_ref: {
                        kind: 'design',
                        job_id: 'rfd4p-0418',
                        design_id: 'cand_seed101_s03',
                        document: { artifact_id: 'art_m2', target_state: 'open', model: 2 },
                    },
                    resolved_atoms: [
                        { chain: 'A', resname: 'Cys', resseq: 142, atom_name: 'SG', label: 'A:Cys142:SG' },
                        { chain: 'A', resname: 'His', resseq: 218, atom_name: 'NE2', label: 'A:His218:NE2' },
                    ],
                },
                {
                    observation_id: 'be2_199',
                    group: 'BioEmu2 EQ',
                    source_id: 'be2_eq_09',
                    source_label: 'BioEmu2 EQ',
                    state: 'Unknown',
                    value: null,
                    unit: 'angstrom',
                    exclusion_reason: 'missing_cys142_sg',
                    replica_id: null,
                    time: null,
                    model_number: 2,
                    candidate_ref: {
                        kind: 'design',
                        job_id: 'rfd4p-0418',
                        design_id: 'cand_seed101_s03',
                        document: { artifact_id: 'art_m2', target_state: 'open', model: 2 },
                    },
                    resolved_atoms: [],
                },
            ],
            sensitivity_comparisons: [
                {
                    exploratory: true,
                    reused_measured_column: true,
                    is_rename_only: false,
                    base_definition_label: 'Saved (d <= 4.2 A)',
                    alternate_definition_label: 'Alt 1 (d <= 4.5 A + Alt Ref)',
                    reclassified_count: 18,
                    lost_eligibility_count: 11,
                    gained_eligibility_count: 0,
                    lost_by_reason: { missing_reference_site: 11 },
                    base_eligible_count: 1396,
                    alternate_eligible_count: 1385,
                    eligibility_delta: -11,
                    transition_matrix: { Other: { Open: 18 } },
                    common_evaluable_subset: {
                        count: 1385,
                        base_counts_by_state: { Open: 580, Closed: 500, Other: 305 },
                        alternate_counts_by_state: { Open: 598, Closed: 500, Other: 287 },
                        reclassified_count: 18,
                    },
                    full_denominators: {
                        base: { total_count: 1440, eligible_count: 1396, excluded_count: 44, counts_by_state: { Open: 604 } },
                        alternate: { total_count: 1440, eligible_count: 1385, excluded_count: 55, counts_by_state: { Open: 615 } },
                    },
                    by_replica: {
                        rep1: { reclassified_count: 7, lost_eligibility_count: 4, gained_eligibility_count: 0, eligibility_delta: -4 },
                        rep2: { reclassified_count: 6, lost_eligibility_count: 4, gained_eligibility_count: 0, eligibility_delta: -4 },
                    },
                    pooled_across_conditions: false,
                    automatic_recommendation: null,
                },
                {
                    exploratory: true,
                    reused_measured_column: true,
                    is_rename_only: true,
                    base_definition_label: 'Saved (Open)',
                    alternate_definition_label: 'Rename (Open -> Active)',
                    reclassified_count: 0,
                    lost_eligibility_count: 0,
                    gained_eligibility_count: 0,
                    base_eligible_count: 1396,
                    alternate_eligible_count: 1396,
                    eligibility_delta: 0,
                    pooled_across_conditions: false,
                    automatic_recommendation: null,
                },
            ],
            lineage_chain: [
                {
                    stage: '1. De Novo Origin',
                    label: 'RFD4 · cand_seed101_s03',
                    detail: 'MODEL 2 (non-primary)',
                    meta: 'Retained state + sha256',
                    model_number: 2,
                    sha256: '8f31c9a21234567890abcdef',
                    is_origin: true,
                    candidate_ref: {
                        kind: 'design',
                        job_id: 'rfd4p-0418',
                        design_id: 'cand_seed101_s03',
                        document: { artifact_id: 'art_m2', target_state: 'open', model: 2 },
                    },
                },
                { stage: '2. Sequence Design', label: 'Caliby · seq_07', detail: 'Child of MODEL 2' },
                { stage: '3. Validation / Refold', label: 'Protenix V2 · 2 attempts', detail: 'ipSAE 0.74 · pLDDT 84.2' },
                { stage: '4. Conformations & MD', label: 'BioEmu2 + MD 300K (3 repl)', detail: 'Populations run pop_9f2a' },
            ],
            preparation_vs_production: {
                separated: true,
                preparation_frames_excluded_from_production: 12,
                sources: [
                    {
                        source_id: 'md_300k',
                        source_kind: 'md_trajectory',
                        group: 'MD 300K',
                        intended_reference_ref: { job_id: 'rfd4p-0418', design_id: 'cand_seed101_s03', model_number: 2 },
                        consumed_start_ref: { label: 'prep_start_solvated.gro' },
                        post_prep_displacement: 1.42,
                        production_drift: 0.31,
                        unit: 'angstrom',
                        fit_scope: 'Chain A CA 1-280',
                        frame_zero_retained: true,
                        preparation_frames_excluded_from_production: 12,
                        timeline_anomalies: ['10 ns gap in rep2 at 205-215 ns'],
                    },
                ],
            },
        },
        ...overrides,
    };
}

function installMockAdapter(handler: (url: string, method: string, config: any) => any) {
    api.defaults.adapter = (async (config: any) => {
        const method = String(config.method || 'get').toUpperCase();
        const url = String(config.url || '');
        const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data;
        calls.push({ method, url, params: config.params ?? {}, body });
        const resp = await handler(url, method, { ...config, body });
        if (resp && resp.__reject) {
            throw resp.__reject;
        }
        return {
            data: resp,
            status: 200,
            statusText: 'OK',
            headers: {},
            config,
        };
    }) as any;
}

async function renderWithProviders(element: React.ReactElement, initialEntry = '/results') {
    await act(async () => {
        tree = create(
            <QueryClientProvider client={client}>
                <ThemeProvider>
                    <MemoryRouter initialEntries={[initialEntry]}>
                        {element}
                    </MemoryRouter>
                </ThemeProvider>
            </QueryClientProvider>,
        );
    });
    await flush();
}

let anchorClickSpy: ReturnType<typeof vi.spyOn> | undefined;

beforeEach(() => {
    calls.length = 0;
    engines.plotImports = 0;
    engines.molstarMounts = 0;
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    document.documentElement.setAttribute('data-theme', 'midnight');
    window.history.replaceState({}, '', '/results');
    anchorClickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
});

afterEach(async () => {
    anchorClickSpy?.mockRestore();
    api.defaults.adapter = originalAdapter;
    if (tree) {
        await act(async () => { tree?.unmount(); });
        tree = undefined;
    }
    client.clear();
    window.history.replaceState({}, '', '/');
});

describe('C2.04: Lazy-loaded Populations Workbench & zero idle overhead', () => {
    it('idle Results view imports neither Plotly nor Molstar and makes zero Populations API calls', async () => {
        installMockAdapter((url) => {
            if (url.startsWith('/api/jobs')) return { jobs: [] };
            if (url.includes('execution-targets') || url.includes('remote-targets')) return [];
            if (url.includes('/api/model-integration/')) return { enabled: false };
            return {};
        });

        await renderWithProviders(
            <Routes>
                <Route path="/results" element={<ResultsViewer />} />
                <Route path="/designs/:jobId" element={<ResultsViewer />} />
            </Routes>,
            '/results',
        );

        expect(engines.plotImports).toBe(0);
        expect(engines.molstarMounts).toBe(0);
        expect(calls.filter((c) => c.url.includes('populations') || c.url.includes('/api/analyses/'))).toHaveLength(0);
        expect(tree!.root.findAllByProps({ 'data-testid': 'populations-workbench' })).toHaveLength(0);
        // Toggle button is present and themed without loading Populations workbench.
        expect(tree!.root.findByProps({ 'data-testid': 'results-populations-toggle' })).toBeTruthy();
    });

    it('cold-open ?view=populations&population_run_id=... loads lazily via GET only (zero POST writes, zero Plotly/Mol*)', async () => {
        const sampleRun = makeSampleRun();
        installMockAdapter((url) => {
            if (url.startsWith('/api/jobs')) return { jobs: [] };
            if (url === '/api/analyses/pop_9f2a') return sampleRun;
            if (url.includes('/api/model-integration/')) return { enabled: false };
            return {};
        });

        await renderWithProviders(
            <Routes>
                <Route path="/results" element={<ResultsViewer />} />
                <Route path="/designs/:jobId" element={<ResultsViewer />} />
            </Routes>,
            '/results?view=populations&population_run_id=pop_9f2a',
        );

        expect(tree!.root.findByProps({ 'data-testid': 'populations-workbench' })).toBeTruthy();
        expect(calls.filter((c) => c.method === 'GET' && c.url === '/api/analyses/pop_9f2a')).toHaveLength(1);
        expect(calls.filter((c) => c.method === 'POST' && c.url.includes('/api/analyses/populations'))).toHaveLength(0);
        expect(engines.plotImports).toBe(0);
        expect(engines.molstarMounts).toBe(0);
    });

    it('cold-open ?view=populations without run_id performs zero automatic computation', async () => {
        installMockAdapter((url) => {
            if (url.startsWith('/api/jobs')) return { jobs: [] };
            if (url.includes('/api/model-integration/')) return { enabled: false };
            return {};
        });

        await renderWithProviders(
            <Routes><Route path="/results" element={<ResultsViewer />} /></Routes>,
            '/results?view=populations',
        );

        expect(tree!.root.findByProps({ 'data-testid': 'populations-cold-empty-state' })).toBeTruthy();
        expect(calls.filter((c) => c.method === 'POST')).toHaveLength(0);
    });

    it('supports run cancellation and prevents late GET completion from erasing a newer dirty draft', async () => {
        let resolveDelayedRun!: (value: PopulationRunResponse) => void;
        const delayedPromise = new Promise<PopulationRunResponse>((resolve) => {
            resolveDelayedRun = resolve;
        });
        const runningRun = makeSampleRun({ run_id: 'pop_run_live', status: 'running' });
        const cancelledRun = makeSampleRun({ run_id: 'pop_run_live', status: 'cancelled' });

        installMockAdapter((url, method) => {
            if (method === 'GET' && url === '/api/analyses/pop_slow') return delayedPromise;
            if (method === 'POST' && url === '/api/analyses/pop_run_live/cancel') return cancelledRun;
            return {};
        });

        // 1. Cancellation path
        await renderWithProviders(<PopulationsWorkbench initialRun={runningRun} populationRunId="pop_run_live" />);
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'btn-cancel-run' }).props.onClick();
        });
        await flush();
        expect(calls.some((c) => c.method === 'POST' && c.url === '/api/analyses/pop_run_live/cancel')).toBe(true);
        expect(nodeText(tree!.root.findByProps({ 'data-testid': 'run-status-pill' }))).toBe('cancelled');

        // 2. Late completion never overwrites a newer dirty draft
        await act(async () => { tree?.unmount(); });
        const initialFast = makeSampleRun({ run_id: 'pop_fast' });
        await renderWithProviders(<PopulationsWorkbench initialRun={initialFast} populationRunId="pop_fast" />);
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'btn-edit-definition' }).props.onClick();
        });
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'rule-0-upper' }).props.onChange({ target: { value: '5.1' } });
        });
        // Trigger slow read of another run while draft is dirty
        await act(async () => {
            tree!.update(
                <QueryClientProvider client={client}>
                    <ThemeProvider>
                        <MemoryRouter initialEntries={['/results']}>
                            <PopulationsWorkbench initialRun={initialFast} populationRunId="pop_slow" />
                        </MemoryRouter>
                    </ThemeProvider>
                </QueryClientProvider>,
            );
        });
        await act(async () => {
            resolveDelayedRun(makeSampleRun({ run_id: 'pop_slow' }));
        });
        await flush();
        expect(nodeText(tree!.root.findByProps({ 'data-testid': 'saved-run-badge' }))).toContain('pop_slow');
        expect(tree!.root.findByProps({ 'data-testid': 'rule-0-upper' }).props.value).toBe('5.1');
    });
});

describe('C2.16: Saved Comparison charts, linear replica trace with gap/t=0, and degraded read-only states', () => {
    it('renders collapsed-by-default Sources rail, 0-100% occupancy, zero-centered contrast swap, Other vs Unknown, gap & t=0 trace, and reconciliation', async () => {
        const sampleRun = makeSampleRun();
        await renderWithProviders(<PopulationsWorkbench initialRun={sampleRun} populationRunId="pop_9f2a" />);

        // Sources rail collapsed by default
        expect(tree!.root.findAllByProps({ 'data-testid': 'populations-sources-rail' })).toHaveLength(0);
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'btn-toggle-sources-rail' }).props.onClick();
        });
        expect(tree!.root.findByProps({ 'data-testid': 'populations-sources-rail' })).toBeTruthy();

        // 0-100% axis + explicit Other vs Unknown rows + no CI bar for 1-replica MD 330K
        expect(nodeText(tree!.root.findByProps({ 'data-testid': 'occupancy-axis-0-100' }))).toContain('0%');
        expect(nodeText(tree!.root.findByProps({ 'data-testid': 'occupancy-axis-0-100' }))).toContain('100%');
        expect(tree!.root.findByProps({ 'data-testid': 'occupancy-row-Other' }).props['data-state-kind']).toBe('other');
        expect(tree!.root.findByProps({ 'data-testid': 'occupancy-row-Unknown' }).props['data-state-kind']).toBe('unknown');
        expect(tree!.root.findAllByProps({ 'data-testid': 'ci-bar-Open-MD 330K' })).toHaveLength(0);
        expect(tree!.root.findByProps({ 'data-testid': 'ci-bar-Open-BioEmu2 EQ' })).toBeTruthy();

        // Zero-centered contrast & exact C2.10 swap symmetry ([L,U] -> [-U,-L])
        expect(tree!.root.findAllByProps({ 'data-testid': 'contrast-zero-line' }).length).toBeGreaterThan(0);
        const openContrast = () => nodeText(tree!.root.findByProps({ 'data-testid': 'contrast-row-Open' }));
        expect(openContrast()).toContain('−16.5 pp');
        expect(openContrast()).toContain('[-26.8, -6.1]');
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'btn-swap-contrast' }).props.onClick();
        });
        expect(openContrast()).toContain('+16.5 pp');
        expect(openContrast()).toContain('[6.1, 26.8]');

        // Linear replica trace: frame-0 retained + explicit gap + end marker + irregular frame vs time share
        expect(tree!.root.findByProps({ 'data-testid': 'frame-zero-retained-badge' })).toBeTruthy();
        expect(tree!.root.findByProps({ 'data-testid': 'trace-frame0-rep1' })).toBeTruthy();
        expect(tree!.root.findByProps({ 'data-testid': 'trace-gap-rep2-0' })).toBeTruthy();
        expect(tree!.root.findByProps({ 'data-testid': 'trace-end-marker-rep1-0' })).toBeTruthy();
        const frameTime = nodeText(tree!.root.findByProps({ 'data-testid': 'frame-vs-time-summary' }));
        expect(frameTime).toContain('66.67%');
        expect(frameTime).toContain('25.00%');
        expect(frameTime).toContain('62.50%');

        // Reconciliation table
        const reconText = nodeText(tree!.root.findByProps({ 'data-testid': 'populations-reconciliation-table' }));
        expect(reconText).toContain('Selected (1440) = Eligible (1396) + Excluded (44)');
    });

    it('keeps degraded stale/revoked/offline saved runs readable and exportable without writes, and handles 403 denial', async () => {
        const degradedRun = makeSampleRun({
            stale: true,
            reason: 'stats_toolkit_unavailable',
            summary: {
                toolkit_status: 'offline',
                row_count: 1440,
                eligible_count: 1396,
                excluded_count: 44,
                source_freshness: {
                    stale: true,
                    has_changed_sources: true,
                    has_removed_sources: true,
                    has_unknown_revision_sources: false,
                    has_inaccessible_sources: true,
                    sources: [
                        { source_kind: 'md_trajectory', source_id: 'md_300k', group: 'MD 300K', state: 'stale', stale: true, accessible: true, removed: false, unknown_revision: false },
                        { source_kind: 'design_job', source_id: 'ext_cohort_04', group: 'ext_cohort_04', state: 'access_revoked', stale: false, accessible: false, removed: false, unknown_revision: false },
                        { source_kind: 'design_job', source_id: 'old_removed_01', group: 'Archived', state: 'removed_retained', stale: false, accessible: true, removed: true, unknown_revision: false },
                    ],
                },
            },
        });

        installMockAdapter((url, method) => {
            if (method === 'GET' && url === '/api/analyses/pop_9f2a/export') {
                return 'record_kind,state,fraction\nstate_occupancy,Open,0.582\n';
            }
            return {};
        });

        await renderWithProviders(<PopulationsWorkbench initialRun={degradedRun} populationRunId="pop_9f2a" />);

        const bannerText = nodeText(tree!.root.findByProps({ 'data-testid': 'populations-degraded-banner' }));
        expect(bannerText).toContain('Stale snapshot');
        expect(bannerText).toContain('Removed original (retained snapshot)');
        expect(bannerText).toContain('Access revoked on cohort');
        expect(bannerText).toContain('Stats Toolkit offline');
        expect(tree!.root.findByProps({ 'data-testid': 'btn-recompute-stale' }).props.disabled).toBe(true);

        // Saved results stay readable and exportable via zero-write GET
        expect(tree!.root.findByProps({ 'data-testid': 'occupancy-row-Open' })).toBeTruthy();
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'btn-export-csv' }).props.onClick();
        });
        await flush();
        expect(calls.some((c) => c.method === 'GET' && c.url === '/api/analyses/pop_9f2a/export' && c.params.format === 'csv')).toBe(true);
        expect(calls.filter((c) => c.method === 'POST')).toHaveLength(0);

        // Verify 403 source_access_denied renders clear denial without leaking restricted aggregates
        await act(async () => { tree?.unmount(); });
        installMockAdapter((url) => {
            if (url === '/api/analyses/pop_denied') {
                return {
                    __reject: {
                        response: {
                            status: 403,
                            data: {
                                detail: {
                                    reason: 'source_access_denied',
                                    detail: 'Principal lacks access to ext_cohort_04',
                                    inaccessible_sources: [{ source_kind: 'design_job', source_id: 'ext_cohort_04', status: 'access_revoked' }],
                                },
                            },
                        },
                    },
                };
            }
            return {};
        });
        await renderWithProviders(<PopulationsWorkbench populationRunId="pop_denied" />);
        const deniedText = nodeText(tree!.root.findByProps({ 'data-testid': 'populations-access-denied-banner' }));
        expect(deniedText).toContain('Source access denied (403)');
        expect(deniedText).toContain('ext_cohort_04');
        expect(tree!.root.findAllByProps({ 'data-testid': 'occupancy-row-Open' })).toHaveLength(0);
    });
});

describe('C2.17: Definition Editor draft protection, Sensitivity separation, and Lineage prep vs production', () => {
    it('protects saved run during draft edits, submits explicitly on Compute new run, and separates sensitivity & lineage panels', async () => {
        const sampleRun = makeSampleRun();
        const newRun = makeSampleRun({ run_id: 'pop_new_10b' });
        const onSelectRunId = vi.fn();

        installMockAdapter((url, method) => {
            if (method === 'POST' && url === '/api/analytics/populations/definitions/validate') {
                return {
                    valid: true,
                    definition: sampleRun.params.definition,
                    definition_digest: 'def_digest_9999',
                    measurement_digest: 'meas_abc123',
                    semantic_digest: 'sem_digest_9999',
                    rule_conflicts: [],
                    has_ambiguity: false,
                };
            }
            if (method === 'POST' && url === '/api/analyses/populations') {
                return newRun;
            }
            if (method === 'GET' && url === '/api/analyses/pop_9f2a/export') {
                return 'record_kind,state\nstate_occupancy,Open\n';
            }
            return {};
        });

        await renderWithProviders(
            <PopulationsWorkbench initialRun={sampleRun} populationRunId="pop_9f2a" onSelectRunId={onSelectRunId} />,
        );

        // Open Definition Editor and mutate cutoff -> draft banner appears, saved run preserved, ZERO POST /api/analyses/populations
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'subview-tab-editor' }).props.onClick();
        });
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'rule-0-upper' }).props.onChange({ target: { value: '4.5' } });
        });
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'rule-0-upper-inc' }).props.onClick();
        });
        expect(tree!.root.findByProps({ 'data-testid': 'populations-draft-banner' })).toBeTruthy();
        expect(nodeText(tree!.root.findByProps({ 'data-testid': 'saved-run-badge' }))).toContain('pop_9f2a');
        expect(tree!.root.findByProps({ 'data-testid': 'occupancy-row-Open' })).toBeTruthy();
        expect(calls.filter((c) => c.url === '/api/analyses/populations')).toHaveLength(0);

        // Export while draft is dirty still exports saved run pop_9f2a
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'btn-export-csv' }).props.onClick();
        });
        await flush();
        expect(calls.some((c) => c.url === '/api/analyses/pop_9f2a/export')).toBe(true);

        // Verify signed dihedral (periodic wrap) & Kabsch RMSD (fit != measure) editor modes
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'editor-observable-kind' }).props.onChange({ target: { value: 'geometry:dihedral' } });
        });
        expect(tree!.root.findByProps({ 'data-testid': 'editor-wrap-interval' }).props.value).toBe('(-180,180]');
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'editor-observable-kind' }).props.onChange({ target: { value: 'geometry:rmsd' } });
        });
        expect(nodeText(tree!.root.findByProps({ 'data-testid': 'populations-definition-editor' }))).toContain('Kabsch proper rotation');
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'editor-observable-kind' }).props.onChange({ target: { value: 'geometry:distance' } });
        });

        // Validate draft & verify geometry cache reuse indicator
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'btn-validate-draft' }).props.onClick();
        });
        await flush();
        expect(calls.some((c) => c.url === '/api/analytics/populations/definitions/validate')).toBe(true);
        expect(nodeText(tree!.root.findByProps({ 'data-testid': 'editor-mapping-coverage' }))).toContain('Reuses cached geometry');

        // Switch to Sensitivity panel: true reclassification separated from eligibility loss + rename invariance
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'subview-tab-sensitivity' }).props.onClick();
        });
        const sensText = nodeText(tree!.root.findByProps({ 'data-testid': 'populations-sensitivity-panel' }));
        expect(sensText).toContain('18 reclassified');
        expect(sensText).toContain('Other → Open: 18');
        expect(sensText).toContain('-11 obs (lost 11, gained 0)');
        expect(sensText).toContain('missing_reference_site: 11');
        expect(sensText).toContain('Rename invariant (0 moved)');
        expect(sensText).toContain('Automatic best-state recommendation: None');

        // Switch to Lineage & Prep panel: non-primary MODEL 2 + prep displacement vs stationary drift
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'subview-tab-lineage' }).props.onClick();
        });
        const lineageText = nodeText(tree!.root.findByProps({ 'data-testid': 'populations-lineage-panel' }));
        expect(lineageText).toContain('MODEL 2');
        expect(lineageText).toContain('1.42 Å');
        expect(lineageText).toContain('0.31 Å');
        expect(lineageText).toContain('Post-prep t = 0 frame retained');

        // Explicit Compute new run submits POST /api/analyses/populations
        await act(async () => {
            tree!.root.findByProps({ 'data-testid': 'btn-banner-compute-new-run' }).props.onClick();
        });
        await flush();
        const submitCall = calls.find((c) => c.method === 'POST' && c.url === '/api/analyses/populations');
        expect(submitCall).toBeTruthy();
        expect((submitCall!.body as any).definition.state_rules[0].upper).toBe(4.5);
        expect((submitCall!.body as any).definition.state_rules[0].upper_inclusive).toBe(false);
        expect(onSelectRunId).toHaveBeenCalledWith('pop_new_10b');
    });
});

describe('C2.18: Linked Structure Inspector sync, CandidateRef provenance, midnight & clean_light themes, and /bms/ mount safety', () => {
    it('synchronizes Structure Inspector on observation click, renders CandidateRef MODEL 2 & atom badges across midnight and clean_light, and honors /bms/ mount paths', async () => {
        window.history.replaceState({}, '', '/bms/designs/rfd4p-0418?view=populations&population_run_id=pop_9f2a');
        const sampleRun = makeSampleRun();

        for (const theme of ['midnight', 'clean_light'] as const) {
            document.documentElement.setAttribute('data-theme', theme);
            await renderWithProviders(
                <PopulationsWorkbench
                    initialRun={sampleRun}
                    populationRunId="pop_9f2a"
                    returnTo="/designs/rfd4p-0418?design_id=cand_seed101_s03&model_number=2"
                    launchContextId="lc_42"
                />,
                '/designs/rfd4p-0418?view=populations&population_run_id=pop_9f2a',
            );

            // Initially focused observation is md_r1_000 (Representative)
            expect(nodeText(tree!.root.findByProps({ 'data-testid': 'inspector-role-badge' }))).toBe('Representative');
            expect(nodeText(tree!.root.findByProps({ 'data-testid': 'inspector-atom-badges' }))).toContain('A:Cys142:SG');
            expect(nodeText(tree!.root.findByProps({ 'data-testid': 'inspector-atom-badges' }))).toContain('A:His218:NE2');
            expect(nodeText(tree!.root.findByProps({ 'data-testid': 'inspector-model-badge' }))).toBe('MODEL 2');

            // Click non-representative member md_r2_215 -> inspector syncs and keeps Representative distinct
            await act(async () => {
                tree!.root.findByProps({ 'data-testid': 'member-row-md_r2_215' }).props.onClick();
            });
            expect(nodeText(tree!.root.findByProps({ 'data-testid': 'inspector-role-badge' }))).toBe('Inspected Frame');
            expect(nodeText(tree!.root.findByProps({ 'data-testid': 'inspector-observation-id' }))).toContain('md_r2_215');
            expect(nodeText(tree!.root.findByProps({ 'data-testid': 'inspector-assigned-state' }))).toBe('Other');

            // Verify mount-safe /bms/ URLs without double-prefixing
            const parentHref = tree!.root.findByProps({ 'data-testid': 'inspector-jump-parent-link' }).props.href as string;
            expect(parentHref).toContain('/bms/designs/rfd4p-0418');
            expect(parentHref).not.toContain('/bms/bms/');
            expect(parentHref).toContain('design_id=cand_seed101_s03');
            expect(parentHref).toContain('artifact_id=art_m2');
            expect(parentHref).toContain('model_number=2');

            const statsHref = tree!.root.findByProps({ 'data-testid': 'link-open-in-stats' }).props.href as string;
            expect(statsHref).toBe('/bms/stats?run_id=st_71c4&view=run');

            const jsonExportHref = tree!.root.findByProps({ 'data-testid': 'link-export-json' }).props.href as string;
            expect(jsonExportHref).toBe('/bms/api/analyses/pop_9f2a/export?format=json');
            expect(jsonExportHref).not.toContain('/bms/bms/');

            await act(async () => { tree?.unmount(); });
            tree = undefined;
        }

        // Direct URL helper verification under /bms/
        expect(buildStatsToolkitRunHref('st_71c4')).toBe('/bms/stats?run_id=st_71c4&view=run');
        expect(buildPopulationExportUrl('pop_9f2a', 'csv')).toBe('/bms/api/analyses/pop_9f2a/export?format=csv');
        expect(buildCandidateParentHref({
            kind: 'native_document',
            job_id: 'rfd4p-0418',
            artifact_id: 'art_m2',
            model: 2,
        })).toBe('/bms/designs/rfd4p-0418?artifact_id=art_m2&model_number=2');
    });
});
