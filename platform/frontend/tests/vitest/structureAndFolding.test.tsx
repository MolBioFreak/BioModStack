import '../../src/components/ExecutionPlanApproval';
import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/lib/api';
import { StructurePredictionTemplate } from '../../src/components/StructurePredictionTemplate';
import { ConformationalMappingLauncher } from '../../src/components/conformationalMapping/ConformationalMappingLauncher';
import type {
    CmFrustratometerSourceInspection,
    CmSource,
    CmSubmitReceipt,
    CmSubmitRequest,
} from '../../src/components/conformationalMapping/conformationalMappingApi';

vi.mock('../../src/components/MolstarViewer', () => ({ default: () => null }));
vi.mock('../../src/components/dashboard/IndependentProvisionPanel', () => ({ WorkflowProvisionPanel: () => null }));
vi.mock('../../src/lib/useSystemStatus', () => ({
    useSystemStatus: () => ({
        data: { data: { gpus: [{ index: 0, name: 'RTX 5090', memory_total_mb: 32768 }] } },
        dataUpdatedAt: Date.now(),
        isError: false,
        isLoading: false,
    }),
}));

const textOf = (node: ReactTestInstance): string =>
    node.children.map((child) => (typeof child === 'string' ? child : textOf(child))).join('');

const flush = async (ms = 10) => {
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, ms));
    });
};

const findButtonByText = (root: ReactTestInstance, matcher: string | RegExp): ReactTestInstance => {
    const match = root.findAllByType('button').find((button) => {
        const label = textOf(button).trim();
        return typeof matcher === 'string' ? label.includes(matcher) : matcher.test(label);
    });
    if (!match) throw new Error(`Button not found: ${String(matcher)}`);
    return match;
};

const findByAriaLabel = (root: ReactTestInstance, tag: 'input' | 'select' | 'button', ariaLabel: string): ReactTestInstance => {
    const match = root.findAllByType(tag).find((node) => node.props['aria-label'] === ariaLabel);
    if (!match) throw new Error(`${tag} with aria-label ${ariaLabel} not found`);
    return match;
};

const SHA_A = 'a'.repeat(64);
const SHA_B = 'b'.repeat(64);
const SHA_C = 'c'.repeat(64);
const SHA_D = 'd'.repeat(64);
const RECEIPT_SHA = '9'.repeat(64);

const makeCmSources = (): CmSource[] => [
    {
        source_id: 'snap-wt-1',
        source_kind: 'complex_snapshot',
        format: 'json',
        sha256: SHA_A,
        bytes: 4096,
        metadata: { target_ids: ['target-wt'] },
        authority_receipt: {
            schema_name: 'cm_source_authority_receipt',
            schema_version: 1,
            source_id: 'snap-wt-1',
            source_kind: 'complex_snapshot',
            content_sha256: SHA_A,
            authority_kind: 'complex_snapshot_normalization',
            payload: { provider: 'BMS', chain_ids: ['A', 'B'] },
            receipt_sha256: RECEIPT_SHA,
        },
        created_at: '2026-12-01T12:00:00Z',
    },
    {
        source_id: 'x0-eq-frame-1',
        source_kind: 'structure_artifact',
        format: 'mmcif',
        sha256: SHA_B,
        bytes: 8192,
        metadata: { candidate_id: 'cand-001' },
        authority_receipt: {
            schema_name: 'cm_source_authority_receipt',
            schema_version: 1,
            source_id: 'x0-eq-frame-1',
            source_kind: 'structure_artifact',
            content_sha256: SHA_B,
            authority_kind: 'completed_run_artifact',
            payload: { provider: 'BMS', run_id: 'run-eq-7', candidate_id: 'cand-001', chain_ids: ['A'] },
            receipt_sha256: RECEIPT_SHA,
        },
        created_at: '2026-12-01T12:05:00Z',
    },
    {
        source_id: 'seq-mono-1',
        source_kind: 'protein_sequence',
        format: 'fasta',
        sha256: SHA_C,
        bytes: 128,
        metadata: {},
        authority_receipt: {
            schema_name: 'cm_source_authority_receipt',
            schema_version: 1,
            source_id: 'seq-mono-1',
            source_kind: 'protein_sequence',
            content_sha256: SHA_C,
            authority_kind: 'complex_snapshot_normalization',
            payload: { provider: 'BMS', chain_id: 'A' },
            receipt_sha256: RECEIPT_SHA,
        },
        submission_policy: {
            chain_id: 'A',
            test_case_id: 'bms-canonical-monomer',
            benchmark_name: 'atlas',
        },
        created_at: '2026-12-01T12:10:00Z',
    },
    {
        source_id: 'ckpt-confornets-managed',
        source_kind: 'confornets_checkpoint',
        format: 'pt',
        sha256: SHA_D,
        bytes: 1048576,
        metadata: {},
        managed_checkpoint: true,
        created_at: '2026-12-01T12:15:00Z',
    },
];

const originalAdapter = api.defaults.adapter;
let renderer: ReactTestRenderer | null = null;
let queryClient: QueryClient | null = null;

beforeEach(() => {
    sessionStorage.clear();
    window.history.replaceState({}, '', '/submit');
});

afterEach(() => {
    api.defaults.adapter = originalAdapter;
    if (renderer) {
        act(() => { renderer?.unmount(); });
        renderer = null;
    }
    queryClient?.clear();
    queryClient = null;
    vi.restoreAllMocks();
});

describe('StructurePredictionTemplate mounted flows', () => {
    const setupAdapter = (options?: { cacheReady?: boolean }) => {
        const postedJobs: Array<Record<string, unknown>> = [];
        api.defaults.adapter = async (config) => {
            if (config.url === '/api/msa/provider-cache/inspect') {
                return {
                    data: { state: options?.cacheReady ? 'ready' : 'miss' },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            if (config.method === 'post' && config.url === '/api/jobs') {
                const body = JSON.parse(String(config.data)) as Record<string, unknown>;
                postedJobs.push(body);
                return { data: { id: 'job-sp-1', status: 'queued' }, status: 200, statusText: 'OK', headers: {}, config };
            }
            let data: unknown = [];
            if (config.url === '/api/execution-targets') data = [];
            else if (config.url?.includes('integration')) data = { workflows: { structure_prediction: { default_enabled: false } } };
            else if (config.url?.includes('msa')) data = { providers: {}, cache_entries: 0 };
            return { data, status: 200, statusText: 'OK', headers: {}, config };
        };
        return { postedJobs };
    };

    const mountStructurePrediction = async (initialValues: Record<string, unknown>) => {
        const drafts: Array<Record<string, unknown>> = [];
        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
        await act(async () => {
            renderer = create(
                <MemoryRouter initialEntries={['/submit']}>
                    <QueryClientProvider client={queryClient!}>
                        <StructurePredictionTemplate
                            onBack={() => {}}
                            initialValues={initialValues}
                            onDraftChange={(draft) => drafts.push(draft)}
                        />
                    </QueryClientProvider>
                </MemoryRouter>,
            );
        });
        await flush();
        return { drafts };
    };

    it('switches predictors, emits normalized drafts, and submits a single-chain Boltz-2 prediction', async () => {
        const { postedJobs } = setupAdapter();
        const { drafts } = await mountStructurePrediction({
            name: 'ubiquitin-fold',
            pred_method: 'boltz2',
            sequence: 'MQIFVKTLTGKTITLEVEPSDTIENVKAKIQDKEGIPPDQQRLIFAGKQLEDGRTLSDYNIQKESTLHLVLRLRGG',
            boltz_num_samples: 2,
            boltz_use_msa: false,
            run_frustratometer: false,
        });

        expect(textOf(renderer!.root)).toContain('Structure Prediction');
        expect(textOf(renderer!.root)).toContain('Boltz-2 Settings');

        await act(async () => { findButtonByText(renderer!.root, /^Protenix/).props.onClick(); });
        await flush();
        expect(textOf(renderer!.root)).toContain('Protenix Settings');
        expect((drafts.at(-1)?.editor_state as Record<string, unknown> | undefined)?.pred_method).toBe('protenix');

        await act(async () => { findButtonByText(renderer!.root, /^Boltz-2/).props.onClick(); });
        await flush();

        await act(async () => { await findButtonByText(renderer!.root, 'Launch Prediction').props.onClick(); });
        await flush();

        expect(postedJobs).toHaveLength(1);
        const submitted = postedJobs[0];
        const params = submitted.params as Record<string, unknown>;
        expect(submitted.name).toBe('ubiquitin-fold');
        expect(params.sequence).toBe('MQIFVKTLTGKTITLEVEPSDTIENVKAKIQDKEGIPPDQQRLIFAGKQLEDGRTLSDYNIQKESTLHLVLRLRGG');
        expect(params.boltz_num_samples).toBe(2);
        expect(params.boltz_use_msa).toBe(false);
    });

    it('handles multi-chain complex batch preview and blocks cache-only launch until MSA cache is ready', async () => {
        const { postedJobs } = setupAdapter({ cacheReady: false });
        await mountStructurePrediction({
            name: 'dimer-scan',
            pred_method: 'boltz2',
            boltz_use_msa: true,
            msa_cache_only: true,
            run_frustratometer: false,
            complex_components: [
                { id: 'A', type: 'protein', name: 'Binder', sequence: 'MKTIIALSYIFCLVFADYKDDDDA' },
                { id: 'B', type: 'protein', name: 'Target', sequence: 'ACDEFGHIKLMNPQRSTVWY' },
            ],
        });

        await act(async () => { await findButtonByText(renderer!.root, 'Launch Prediction').props.onClick(); });
        await flush();

        expect(postedJobs).toHaveLength(0);
        expect(textOf(renderer!.root)).toContain('Use Cache Only requires a verified native request cache replay.');
    });
});

describe('ConformationalMappingLauncher mounted flows', () => {
    const setupCmApi = () => {
        api.defaults.adapter = async (config) => ({
            data: config.url === '/api/execution-targets' ? [] : {},
            status: 200, statusText: 'OK', headers: {}, config,
        });
    };

    const mountCmLauncher = async (initialValues?: Record<string, unknown>) => {
        setupCmApi();
        const submitted: CmSubmitRequest[] = [];
        const sources = makeCmSources();
        const inspection: CmFrustratometerSourceInspection = {
            source_models: [1],
            selected_source_model: 1,
            observed_altlocs: [],
            selected_altloc: '',
            protein_entities: [
                { entity_instance_id: 'A', source_entity_id: '1', label_asym_id: 'A', auth_asym_id: 'A', pdb_chain_id: 'A' },
            ],
            protein_sequence_spans: [],
            mapped_residues: [],
        };
        const receipt: CmSubmitReceipt = {
            request_id: 'cm-req-1',
            job_id: 'job-cm-1',
            status: 'queued',
            backend: 'protenix_v2_ensemble',
            request_sha256: SHA_A,
            coordinate_plan_sha256: SHA_B,
            expected_cardinality: 10,
        };
        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
        await act(async () => {
            renderer = create(
                <MemoryRouter initialEntries={['/submit']}>
                    <QueryClientProvider client={queryClient!}>
                        <ConformationalMappingLauncher
                            initialValues={initialValues}
                            services={{
                                listSources: async () => sources,
                                inspectFrustratometerSource: async () => inspection,
                                submitRequest: async (payload) => {
                                    submitted.push(payload);
                                    return { ...receipt, backend: payload.backend };
                                },
                                loadFrustratometerIntegration: async () => ({
                                    model_id: 'pytorch_frustratometer',
                                    workflows: { conformational_mapping: { default_enabled: false, label: 'PyTorch Frustratometer' } },
                                }) as never,
                            }}
                        />
                    </QueryClientProvider>
                </MemoryRouter>,
            );
        });
        await flush(20);
        return { submitted };
    };

    it('selects a cached complex snapshot, updates ordered seeds, and submits a Protenix v2 ensemble request', async () => {
        const { submitted } = await mountCmLauncher();

        expect(findButtonByText(renderer!.root, 'Launch conformational mapping').props.disabled).toBe(true);

        await act(async () => { findButtonByText(renderer!.root, /^Cached$/).props.onClick(); });
        await flush();
        await act(async () => { findButtonByText(renderer!.root, 'snap-wt-1').props.onClick(); });
        await flush();

        const seedsInput = renderer!.root.findAllByType('input').find((input) => input.props.value === '101');
        expect(seedsInput).toBeDefined();
        await act(async () => { seedsInput!.props.onChange({ target: { value: '101,202' } }); });
        await flush();

        expect(textOf(renderer!.root)).toContain('10 candidates');
        const launchBtn = findButtonByText(renderer!.root, 'Launch conformational mapping');
        expect(launchBtn.props.disabled).toBe(false);

        await act(async () => { launchBtn.props.onClick(); });
        await flush(20);

        expect(submitted).toHaveLength(1);
        expect(submitted[0].backend).toBe('protenix_v2_ensemble');
        expect(submitted[0].registered_snapshot_id).toBe('snap-wt-1');
        expect(submitted[0].ordered_seeds).toEqual([101, 202]);
        expect(submitted[0].samples_per_seed).toBe(5);
        expect(submitted[0].frustratometer_requiredness).toBe('disabled');
    });

    it('configures BioEmu2 propagation rollout, contact conditioning, and optional Frustratometer cap before launch', async () => {
        const { submitted } = await mountCmLauncher({ snapshotId: 'snap-wt-1' });

        await act(async () => { findButtonByText(renderer!.root, 'BioEmu2 (All-Atom Ensemble)').props.onClick(); });
        await flush();

        await act(async () => {
            findByAriaLabel(renderer!.root, 'select', 'BioEmu2 sampling workflow').props.onChange({ target: { value: 'propagation' } });
        });
        await flush();
        expect(findByAriaLabel(renderer!.root, 'select', 'BioEmu2 mode').props.disabled).toBe(true);

        await act(async () => {
            findByAriaLabel(renderer!.root, 'select', 'BioEmu2 propagation mode').props.onChange({ target: { value: 'rollout' } });
            findByAriaLabel(renderer!.root, 'select', 'Starting conformations (x0)').props.onChange({
                target: { selectedOptions: [{ value: 'x0-eq-frame-1' }] },
            });
            findButtonByText(renderer!.root, 'Add contact').props.onClick();
        });
        await flush();

        await act(async () => {
            findByAriaLabel(renderer!.root, 'input', 'Run PyTorch Frustratometer').props.onChange({ target: { checked: true } });
        });
        await flush(20);
        await act(async () => {
            findByAriaLabel(renderer!.root, 'input', 'Max candidates to score').props.onChange({ target: { value: '4' } });
        });
        await flush();

        const launchBtn = findButtonByText(renderer!.root, 'Launch conformational mapping');
        expect(launchBtn.props.disabled).toBe(false);
        await act(async () => { launchBtn.props.onClick(); });
        await flush(20);

        expect(submitted).toHaveLength(1);
        expect(submitted[0].backend).toBe('bioemu2_ensemble');
        expect(submitted[0].registered_x0_artifact_ids).toEqual(['x0-eq-frame-1']);
        expect(submitted[0].bioemu2?.sampling_kind).toBe('propagation');
        expect(submitted[0].bioemu2?.propagation?.propagation_mode).toBe('rollout');
        expect(submitted[0].bioemu2?.contacts).toHaveLength(1);
        expect(submitted[0].frustratometer_requiredness).toBe('optional');
        expect(submitted[0].frustratometer_selection?.max_candidates).toBe(4);
    });

    it('auto-selects managed checkpoint for ConforNets and enforces mmCIF selection for external import', async () => {
        const { submitted } = await mountCmLauncher();

        await act(async () => { findButtonByText(renderer!.root, 'Canonical ConforNets').props.onClick(); });
        await flush();
        await act(async () => { findButtonByText(renderer!.root, /^Cached$/).props.onClick(); });
        await flush();
        await act(async () => { findButtonByText(renderer!.root, 'seq-mono-1').props.onClick(); });
        await flush();

        const launchBtn = findButtonByText(renderer!.root, 'Launch conformational mapping');
        expect(launchBtn.props.disabled).toBe(false);
        await act(async () => { launchBtn.props.onClick(); });
        await flush(20);

        expect(submitted).toHaveLength(1);
        expect(submitted[0].backend).toBe('confornets');
        expect(submitted[0].registered_sequence_id).toBe('seq-mono-1');
        expect(submitted[0].registered_checkpoint_id).toBe('ckpt-confornets-managed');

        await act(async () => { findButtonByText(renderer!.root, 'Immutable import').props.onClick(); });
        await flush();
        expect(findButtonByText(renderer!.root, 'Launch conformational mapping').props.disabled).toBe(true);

        await act(async () => { findButtonByText(renderer!.root, 'x0-eq-frame-1').props.onClick(); });
        await flush();
        await act(async () => { findButtonByText(renderer!.root, 'Launch conformational mapping').props.onClick(); });
        await flush(20);

        expect(submitted).toHaveLength(2);
        expect(submitted[1].backend).toBe('external_import');
        expect(submitted[1].registered_artifact_ids).toEqual(['x0-eq-frame-1']);
    });
});
