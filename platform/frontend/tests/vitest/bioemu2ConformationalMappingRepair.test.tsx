import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api, EXECUTION_TARGET_STORAGE_KEY } from '../../src/lib/api';
import { resolveStatsToolkitEntryUrl } from '../../src/runtime/tailnetEnvironment';
import { setDraftExecutionPolicy } from '../../src/lib/executionPolicy';
import {
    normalizeBioEmu2TemplateDraft,
    serializeConformationalMappingTemplateDraft,
} from '../../src/components/jobSubmissionTemplateState';
import { ConformationalMappingLauncher } from '../../src/components/conformationalMapping/ConformationalMappingLauncher';
import { ConformationalMappingViewer } from '../../src/components/conformationalMapping/ConformationalMappingViewer';
import { CandidateNativeConfidence } from '../../src/components/conformationalMapping/CandidateNativeConfidence';
import {
    canonicalBioEmu2Mds,
    resolveBioEmu2MdsClusterDisplay,
    type CmCandidate,
} from '../../src/components/conformationalMapping/conformationalMappingSemantics';
import {
    parseBioEmu2Contacts,
    serializeBioEmu2ContactDrafts,
} from '../../src/components/conformationalMapping/launcher/helpers';
import { hydrateState } from '../../src/components/conformationalMapping/launcher/hydrateState';
import { STATE_KEY } from '../../src/components/conformationalMapping/launcher/types';
import { JobSubmission } from '../../src/features/jobSubmission/JobSubmissionView';
import {
    buildConformationalMappingCloneInitialValues,
    resolveConformationalMappingCloneData,
} from '../../src/features/jobSubmission/cmCloneHydration';
import type {
    CmArtifact,
    CmResults,
    CmReusableRun,
    CmSource,
    CmStatus,
} from '../../src/components/conformationalMapping/conformationalMappingApi';

vi.mock('../../src/structureViewer/StructureWorkbench', () => ({
    StructureWorkbench: () => <div data-mock-workbench="true" />,
}));
vi.mock('../../src/components/InlineStatsToolkitEmbed', () => ({
    InlineStatsToolkitEmbed: ({ runId }: { runId: string }) => (
        <div data-mock-stats-embed={runId}>Stats Embed {runId}</div>
    ),
}));
vi.mock('../../src/components/dashboard/IndependentProvisionPanel', () => ({
    WorkflowProvisionPanel: () => null,
    CatalogProvisionPanel: () => null,
}));
vi.mock('../../src/components/project-manager/ProjectAttachmentDialog', () => ({
    ProjectAttachmentDialog: () => null,
}));
vi.mock('../../src/lib/useSystemStatus', () => ({
    useSystemStatus: () => ({
        data: { gpu_count: 1, gpus: [{ id: 0, name: 'RTX 5090', memory_total: 32768, memory_free: 28000 }] },
        isLoading: false,
    }),
}));

const SHA_1 = '1'.repeat(64);
const SHA_2 = '2'.repeat(64);
const SHA_3 = '3'.repeat(64);
const SHA_4 = '4'.repeat(64);
const SHA_5 = '5'.repeat(64);
const SHA_6 = '6'.repeat(64);

const textOf = (node: ReactTestInstance): string =>
    node.children.map((child) => (typeof child === 'string' ? child : textOf(child))).join(' ');

const findButtonByText = (root: ReactTestInstance, pattern: string | RegExp): ReactTestInstance => {
    const match = root.findAllByType('button').find((btn) => {
        const text = textOf(btn).trim();
        return typeof pattern === 'string' ? text.includes(pattern) : pattern.test(text);
    });
    if (!match) throw new Error(`Button not found matching ${String(pattern)}`);
    return match;
};

const findByAriaLabel = (root: ReactTestInstance, type: 'input' | 'select' | 'button', label: string): ReactTestInstance => {
    const match = root.findAllByType(type).find((node) => node.props['aria-label'] === label);
    if (!match) throw new Error(`${type} not found with aria-label=${label}`);
    return match;
};

const flush = async (ms = 15) => {
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, ms));
    });
};

const makeCmSources = (): CmSource[] => [
    {
        source_id: 'snap-ubq-1',
        source_kind: 'complex_snapshot',
        format: 'json',
        media_type: 'application/json',
        sha256: SHA_1,
        bytes: 1024,
        created_at: '2026-12-01T00:00:00Z',
        metadata: { target_ids: ['ubq'], chain_ids: ['A'] },
        authority_receipt: {
            receipt_id: 'rcpt-snap',
            authority_kind: 'registered_snapshot',
            payload: { chains: ['A'] },
        },
    },
    {
        source_id: 'x0-eq-1',
        source_kind: 'structure_artifact',
        format: 'mmcif',
        media_type: 'chemical/x-mmcif',
        sha256: SHA_2,
        bytes: 2048,
        created_at: '2026-12-01T00:00:00Z',
        metadata: { target_id: 'ubq', chains: ['A'] },
        authority_receipt: {
            receipt_id: 'rcpt-x0',
            authority_kind: 'prior_cm_artifact',
            payload: { candidate_id: 'cand-eq-0' },
        },
    },
];

const makeBaseBioEmu2Results = (opts: {
    propagationMode?: 'endpoints' | 'rollout';
    lagTimeNs?: number;
    mdsPayload?: Record<string, unknown>;
    artifacts?: CmArtifact[];
}): CmResults => {
    const isProp = Boolean(opts.propagationMode);
    const lagTimeNs = opts.lagTimeNs ?? 12.5;
    const baseCoord = isProp
        ? {
            backend: 'bioemu2_ensemble',
            target_id: 'ubq',
            ordered_seed: 42,
            sample_index: 0,
            sampling_kind: 'propagation',
            propagation_mode: opts.propagationMode,
            x0_index: 0,
            x0_source_sha256: SHA_2,
            x0_candidate_id: 'cand-eq-0',
            lag_time_ns: lagTimeNs,
            step_index: 1,
            time_ns: lagTimeNs,
        }
        : {
            backend: 'bioemu2_ensemble',
            target_id: 'ubq',
            ordered_seed: 42,
            sample_index: 0,
        };
    const cand1 = {
        candidate_id: 'cand-1',
        backend_coordinates: baseCoord,
        authoritative_structure_path: 'native/runs/ubq_seed42/cand-1.cif',
        authoritative_structure_sha256: SHA_1,
        sidecar_paths: [],
        physicality: { status: 'passed', reason: null, mode: 'high_quality', checked: true },
    };
    const defaultArtifacts: CmArtifact[] = opts.artifacts ?? [
        {
            artifact_id: 'art-cif-1',
            candidate_id: 'cand-1',
            role: 'authoritative_cif',
            relative_path: 'native/runs/ubq_seed42/cand-1.cif',
            sha256: SHA_1,
            bytes: 4096,
            media_type: 'chemical/x-mmcif',
            metadata: {},
        },
        {
            artifact_id: 'art-phys',
            candidate_id: null,
            role: 'optional_analytics',
            relative_path: 'native/runs/ubq_seed42/physicality.json',
            sha256: SHA_2,
            bytes: 512,
            media_type: 'application/json',
            metadata: {},
        },
        {
            artifact_id: 'art-topo',
            candidate_id: null,
            role: 'native_state',
            relative_path: 'native/runs/ubq_seed42/topology.cif',
            sha256: SHA_3,
            bytes: 4000,
            media_type: 'chemical/x-mmcif',
            metadata: {},
        },
        {
            artifact_id: 'art-rmsd',
            candidate_id: null,
            role: 'optional_analytics',
            relative_path: 'native/bioemu2_pairwise_ca_rmsd_v1.json',
            sha256: SHA_4,
            bytes: 900,
            media_type: 'application/json',
            metadata: {},
        },
        {
            artifact_id: 'art-attest',
            candidate_id: null,
            role: 'runtime_attestation',
            relative_path: 'native/runtime_attestation_v1.json',
            sha256: SHA_5,
            bytes: 700,
            media_type: 'application/json',
            metadata: {},
        },
    ];
    const records: CmResults['records'] = [
        {
            type: 'ensemble',
            key: 'primary',
            sha256: SHA_6,
            payload: {
                schema_name: 'cm_ensemble',
                schema_version: 1,
                request_id: 'req-bioemu2-1',
                request_sha256: SHA_1,
                source_snapshot_sha256: SHA_2,
                backend: 'bioemu2_ensemble',
                runtime_identity: 'bioemu2-v1',
                container_digest: SHA_3,
                checkpoint_sha256: SHA_4,
                feature_policy_sha256: SHA_5,
                native_manifest_sha256: SHA_6,
                expected_cardinality: 1,
                expected_coordinates: [baseCoord],
                terminal_status: 'complete',
                warnings: [],
                omissions: [],
                candidates: [cand1],
                ...(isProp ? {
                    sampling_kind: 'propagation',
                    propagation: {
                        propagation_mode: opts.propagationMode,
                        lag_time_ns: lagTimeNs,
                        rollout_steps: opts.propagationMode === 'rollout' ? 12 : 1,
                        x0_sources: [{
                            x0_index: 0,
                            source_id: 'x0-eq-1',
                            content_sha256: SHA_2,
                            x0_candidate_id: 'cand-eq-0',
                            x0_source_request_id: null,
                            label: 'ubq eq 0',
                        }],
                    },
                } : {}),
            },
        },
        {
            type: 'frustratometer_summary',
            key: 'primary',
            sha256: SHA_3,
            payload: {
                schema_name: 'cm_frustratometer_summary',
                schema_version: 1,
                requiredness: 'disabled',
                status: 'skipped',
                total_candidates: 1,
                selected_candidate_ids: [],
                scored_candidate_ids: [],
                skipped_candidate_ids: ['cand-1'],
                max_candidates: null,
                selection_mode: 'all',
                exclude_physicality_rejected: false,
            },
        },
    ];
    if (opts.mdsPayload) {
        records.push({
            type: 'bioemu2_mds',
            key: 'primary',
            sha256: SHA_5,
            payload: opts.mdsPayload,
        });
    }
    return {
        request_id: 'req-bioemu2-1',
        result_contract_id: 'conformational_mapping_bioemu2_v1',
        records,
        artifacts: defaultArtifacts,
    };
};

const defaultAdapter = api.defaults.adapter;
let renderer: ReactTestRenderer | null = null;
let queryClient: QueryClient | null = null;

beforeEach(() => {
    sessionStorage.clear();
    localStorage.clear();
    setDraftExecutionPolicy(undefined);
});

afterEach(() => {
    if (renderer) {
        act(() => { renderer?.unmount(); });
        renderer = null;
    }
    queryClient?.clear();
    queryClient = null;
    api.defaults.adapter = defaultAdapter;
    sessionStorage.clear();
    localStorage.clear();
    setDraftExecutionPolicy(undefined);
});

describe('Defect 5: Project draft placement, hydration precedence, and editable CM clone', () => {
    it('gives saved Project draft and editable Clone strict precedence over stale sessionStorage', () => {
        sessionStorage.setItem(STATE_KEY, JSON.stringify({
            name: 'Stale Session Run',
            backend: 'protenix_v2_ensemble',
            snapshotId: 'stale-snap-999',
            seeds: '999,888',
            samples: 99,
            proteinMsa: true,
            frustratometerEnabled: true,
            frustratometerMaxCandidates: 15,
            bioemu2SamplingKind: 'propagation',
            bioemu2PropagationMode: 'rollout',
            bioemu2X0Ids: ['stale-x0'],
            bioemu2Contacts: [{
                id: 'stale-c', chain_a: 'Z', residue_a: '9', chain_b: 'Z', residue_b: '10',
                max_distance_angstrom: '8', min_distance_angstrom: '',
            }],
        }));

        const savedProjectDraft = {
            backend: 'bioemu2_ensemble',
            request: {
                name: 'Project BioEmu2 Eq',
                notes: 'Saved in project',
                backend: 'bioemu2_ensemble',
                registered_snapshot_id: 'snap-ubq-1',
                ordered_seeds: [42, 43],
                samples_per_seed: 6,
                feature_policy: {
                    mode: 'features_disabled_control_v1',
                    protein_msa_enabled: false,
                    templates_enabled: false,
                    rna_msa_enabled: false,
                },
                runtime_policy: { use_default_params: true },
                frustratometer_requiredness: 'disabled',
                bioemu2: {
                    mode: 'equilibrium',
                    sampler_preset: 'physicality',
                    num_steps: 40,
                    batch_size: 2,
                    precision: '32-true',
                    matmul_precision: 'highest',
                    physicality_filter_mode: 'no_violations',
                    contacts: [{ chain_a: 'A', residue_a: 3, chain_b: 'A', residue_b: 18, max_distance_angstrom: 12 }],
                    compute_pairwise_rmsd: false,
                },
                execution_target_id: 'remote-gpu-1',
                execution_policy: { remote_result_policy: 'automatic' },
            },
        };

        const hydrated = hydrateState(savedProjectDraft, 'project');
        expect(hydrated.name).toBe('Project BioEmu2 Eq');
        expect(hydrated.notes).toBe('Saved in project');
        expect(hydrated.backend).toBe('bioemu2_ensemble');
        expect(hydrated.snapshotId).toBe('snap-ubq-1');
        expect(hydrated.seeds).toBe('42,43');
        expect(hydrated.samples).toBe(6);
        expect(hydrated.proteinMsa).toBe(false);
        expect(hydrated.frustratometerEnabled).toBe(false);
        expect(hydrated.bioemu2SamplingKind).toBe('equilibrium');
        expect(hydrated.bioemu2X0Ids).toEqual([]);
        expect(hydrated.bioemu2SamplerPreset).toBe('physicality');
        expect(hydrated.bioemu2NumSteps).toBe(40);
        expect(hydrated.bioemu2ComputePairwiseRmsd).toBe(false);
        expect(hydrated.bioemu2Contacts).toHaveLength(1);
        expect(hydrated.bioemu2Contacts[0].chain_a).toBe('A');
        expect(hydrated.bioemu2Contacts[0].max_distance_angstrom).toBe('12');
    });

    it('preserves execution_target_id and execution_policy inside Project CM drafts and updates on target/policy change', async () => {
        api.defaults.adapter = async (config) => ({
            data: config.url === '/api/execution-targets' ? [] : {},
            status: 200, statusText: 'OK', headers: {}, config,
        });
        sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, 'stale-ambient-target');
        const emittedDrafts: Array<Record<string, unknown>> = [];
        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

        await act(async () => {
            renderer = create(
                <MemoryRouter initialEntries={['/submit']}>
                    <QueryClientProvider client={queryClient!}>
                        <ConformationalMappingLauncher
                            initialValuesSource="project"
                            initialValues={{
                                backend: 'bioemu2_ensemble',
                                request: {
                                    name: 'Ubq Remote Project',
                                    backend: 'bioemu2_ensemble',
                                    registered_snapshot_id: 'snap-ubq-1',
                                    ordered_seeds: [42],
                                    samples_per_seed: 4,
                                    execution_target_id: 'vast-target-9',
                                    execution_policy: { remote_result_policy: 'automatic' },
                                },
                            }}
                            onDraftChange={(draft) => { emittedDrafts.push(draft); }}
                            services={{
                                listSources: async () => makeCmSources(),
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
        await flush(15);

        const firstReq = emittedDrafts.at(-1)?.request as Record<string, unknown>;
        expect(emittedDrafts.at(-1)?.backend).toBe('bioemu2_ensemble');
        expect(firstReq.execution_target_id).toBe('vast-target-9');
        expect(firstReq.execution_policy).toEqual({ remote_result_policy: 'automatic' });
        expect(sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY)).toBe('vast-target-9');

        await act(async () => {
            sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
            window.dispatchEvent(new Event('bms:execution-target-change'));
            setDraftExecutionPolicy({ remote_result_policy: 'manual' });
        });
        await flush(10);

        const updatedReq = emittedDrafts.at(-1)?.request as Record<string, unknown>;
        expect(updatedReq.execution_target_id).toBeNull();
        expect(updatedReq.execution_policy).toEqual({ remote_result_policy: 'manual' });
    });

    it('loads the admitted BioEmu2 propagation CM request on editable Job Clone instead of Protenix defaults', async () => {
        sessionStorage.setItem(STATE_KEY, JSON.stringify({
            backend: 'protenix_v2_ensemble',
            snapshotId: 'stale-protenix-snap',
            seeds: '101,202',
        }));
        const requestedUrls: string[] = [];
        const admittedRequest = {
            schema_name: 'cm_request',
            schema_version: 1,
            request_id: 'req-clone-prop-1',
            backend: 'bioemu2_ensemble',
            ordered_seeds: [42, 43],
            samples_per_seed: 3,
            feature_policy: {
                mode: 'regenerate_mutated_protein_v1',
                protein_msa_enabled: false,
                templates_enabled: false,
                rna_msa_enabled: false,
                msa_settings: { provider: 'colabfold', cache_policy: 'prefer_cache' },
            },
            runtime_policy: { use_default_params: true },
            frustratometer_requiredness: 'optional',
            frustratometer_selection: {
                max_candidates: 6,
                selection_mode: 'first_n',
                exclude_physicality_rejected: true,
            },
            frustratometer_settings: {
                modes: ['singleresidue'],
                singleresidue_scan: true,
                distance_cutoff: 5.0,
            },
            bioemu2: {
                mode: 'equilibrium',
                sampler_preset: 'physicality',
                num_steps: 64,
                batch_size: 2,
                precision: '32-true',
                matmul_precision: 'highest',
                physicality_filter_mode: 'high_quality_per_residue',
                contacts: [{ chain_a: 'A', residue_a: 5, chain_b: 'A', residue_b: 25, max_distance_angstrom: 9.5 }],
                compute_pairwise_rmsd: true,
                sampling_kind: 'propagation',
                propagation: {
                    propagation_mode: 'rollout',
                    lag_time_ns: 25,
                    rollout_steps: 14,
                    x0_sources: [{
                        x0_index: 0,
                        source_id: 'x0-eq-1',
                        staged_path: 'registered/x0-eq-1.cif',
                        content_sha256: SHA_2,
                        x0_candidate_id: 'cand-eq-0',
                        x0_source_request_id: null,
                        label: 'eq frame',
                    }],
                },
            },
            run_record: {
                name: 'Ubq Rollout Orig',
                notes: 'Cloned rollout notes',
                selected_input: {
                    source_id: 'snap-ubq-1',
                    source_kind: 'complex_snapshot',
                    source_label: 'snap-ubq-1',
                    source_sha256: SHA_1,
                },
            },
        };

        api.defaults.adapter = async (config) => {
            const url = config.url || '';
            requestedUrls.push(url);
            if (url === '/api/conformational-mapping/requests/req-clone-prop-1') {
                return {
                    data: {
                        request_id: 'req-clone-prop-1',
                        job_id: 'req-clone-prop-1',
                        backend: 'bioemu2_ensemble',
                        status: 'completed',
                        job_status: 'completed',
                        execution_target_id: 'remote-h100',
                        execution_policy: { remote_result_policy: 'automatic' },
                        progress: {},
                        failure_receipt: null,
                        retry_eligible: false,
                        result_contract_id: 'conformational_mapping_bioemu2_v1',
                        run_record: admittedRequest.run_record,
                        request: admittedRequest,
                    } satisfies CmStatus,
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            if (url === '/api/conformational-mapping/sources') {
                return { data: { sources: makeCmSources(), next_cursor: null, managed_source: null }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (url.startsWith('/api/conformational-mapping/sources/')) {
                const id = url.split('/').pop();
                const found = makeCmSources().find((s) => s.source_id === id) ?? makeCmSources()[0];
                return { data: found, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (url === '/api/models/pytorch_frustratometer/integration') {
                return {
                    data: {
                        model_id: 'pytorch_frustratometer',
                        workflows: { conformational_mapping: { default_enabled: false, label: 'PyTorch Frustratometer' } },
                    },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            if (url === '/api/execution-targets' || url === '/api/templates' || url === '/api/models') {
                return { data: [], status: 200, statusText: 'OK', headers: {}, config };
            }
            return { data: {}, status: 200, statusText: 'OK', headers: {}, config };
        };

        localStorage.setItem('clonedJobData', JSON.stringify({
            name: 'Ubq Rollout Orig_clone',
            model_id: 'conformational_mapping',
            mode: 'map',
            source_job_id: 'req-clone-prop-1',
            execution_target_id: 'remote-h100',
            execution_policy: { remote_result_policy: 'automatic' },
            params: { cm_request_path: '/tmp/cm_request_v1.json', run_frustratometer: true },
        }));

        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        await act(async () => {
            renderer = create(
                <MemoryRouter initialEntries={['/submit']}>
                    <QueryClientProvider client={queryClient!}>
                        <JobSubmission />
                    </QueryClientProvider>
                </MemoryRouter>,
            );
        });
        await flush(25);

        expect(requestedUrls).toContain('/api/conformational-mapping/requests/req-clone-prop-1');
        expect(findButtonByText(renderer!.root, 'BioEmu2 (All-Atom Ensemble)').props['aria-pressed']).toBe(true);
        expect(findByAriaLabel(renderer!.root, 'select', 'BioEmu2 sampling workflow').props.value).toBe('propagation');
        expect(findByAriaLabel(renderer!.root, 'select', 'BioEmu2 propagation mode').props.value).toBe('rollout');
        expect(findByAriaLabel(renderer!.root, 'input', 'BioEmu2 lag time (ns)').props.value).toBe(25);
        expect(findByAriaLabel(renderer!.root, 'input', 'BioEmu2 rollout steps').props.value).toBe(14);
        expect(findByAriaLabel(renderer!.root, 'input', 'Ordered seeds').props.value).toBe('42,43');
        expect(findByAriaLabel(renderer!.root, 'select', 'Starting conformations (x0)').props.value).toEqual(['x0-eq-1']);
        expect(findByAriaLabel(renderer!.root, 'input', 'Contact 1 max distance (Å)').props.value).toBe('9.5');
        expect(findByAriaLabel(renderer!.root, 'input', 'Run PyTorch Frustratometer').props.checked).toBe(true);
        expect(findByAriaLabel(renderer!.root, 'input', 'Max candidates to score').props.value).toBe(6);
        expect(sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY)).toBe('remote-h100');

        const built = buildConformationalMappingCloneInitialValues(
            { name: 'Ubq Rollout Orig_clone', source_job_id: 'req-clone-prop-1', execution_target_id: 'remote-h100', execution_policy: { remote_result_policy: 'automatic' }, params: { cm_request_path: '/x' } },
            { request: admittedRequest },
        );
        expect(built.registered_snapshot_id).toBe('snap-ubq-1');
        expect(built.registered_x0_artifact_ids).toEqual(['x0-eq-1']);
        expect(((built.bioemu2 as Record<string, unknown>).propagation as Record<string, unknown>).x0_sources).toBeUndefined();

        const resolvedDirectly = await resolveConformationalMappingCloneData({
            model_id: 'conformational_mapping',
            source_job_id: 'req-clone-prop-1',
            params: { cm_request_path: '/tmp/cm_request_v1.json' },
        });
        expect((resolvedDirectly.cm_admitted_status as Record<string, unknown>).backend).toBe('bioemu2_ensemble');
    });

    it('loads the admitted BioEmu2 equilibrium CM request on editable Job Clone preserving contacts and placement', async () => {
        const eqRequest = {
            schema_name: 'cm_request',
            schema_version: 1,
            request_id: 'req-clone-eq-1',
            backend: 'bioemu2_ensemble',
            protenix_snapshot_id: 'snap-ubq-1',
            ordered_seeds: [7, 8],
            samples_per_seed: 4,
            feature_policy: { msa_mode: 'cache_only', reuse_cached_features: true, allow_live_msa_search: false, template_mode: 'none', max_msa_seqs: 128 },
            runtime_policy: { target_memory_gib: 24, max_wall_minutes: 90, bioemu2_matmul_precision: 'high' },
            frustratometer_requiredness: 'disabled',
            bioemu2: {
                mode: 'equilibrium',
                sampling_kind: 'equilibrium',
                sampler_preset: 'high_quality',
                num_steps: 40,
                batch_size: 8,
                precision: 'bf16',
                physicality_filter_mode: 'high_quality',
                compute_pairwise_rmsd: true,
                contacts: [{ chain_a: 'A', residue_a: 3, chain_b: 'A', residue_b: 11, max_distance_angstrom: 11.5 }],
            },
            run_record: {
                name: 'Ubq Eq Orig',
                notes: 'Equilibrium clone notes',
                selected_input: { source_id: 'snap-ubq-1', source_kind: 'complex_snapshot', source_label: 'snap-ubq-1', source_sha256: SHA_1 },
            },
        };
        api.defaults.adapter = async (config) => {
            const url = config.url || '';
            if (url === '/api/conformational-mapping/requests/req-clone-eq-1') {
                return {
                    data: {
                        request_id: 'req-clone-eq-1',
                        job_id: 'req-clone-eq-1',
                        backend: 'bioemu2_ensemble',
                        status: 'completed',
                        job_status: 'completed',
                        execution_target_id: 'remote-a100',
                        execution_policy: { remote_result_policy: 'manual' },
                        progress: {},
                        failure_receipt: null,
                        retry_eligible: false,
                        result_contract_id: 'conformational_mapping_bioemu2_v1',
                        run_record: eqRequest.run_record,
                        request: eqRequest,
                    } satisfies CmStatus,
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            if (url === '/api/conformational-mapping/sources') {
                return { data: { sources: makeCmSources(), next_cursor: null, managed_source: null }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (url.startsWith('/api/conformational-mapping/sources/')) {
                const id = url.split('/').pop();
                const found = makeCmSources().find((s) => s.source_id === id) ?? makeCmSources()[0];
                return { data: found, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (url === '/api/execution-targets' || url === '/api/templates' || url === '/api/models') {
                return { data: [], status: 200, statusText: 'OK', headers: {}, config };
            }
            return { data: {}, status: 200, statusText: 'OK', headers: {}, config };
        };
        localStorage.setItem('clonedJobData', JSON.stringify({
            name: 'Ubq Eq Orig_clone',
            model_id: 'conformational_mapping',
            mode: 'map',
            source_job_id: 'req-clone-eq-1',
            execution_target_id: 'remote-a100',
            execution_policy: { remote_result_policy: 'manual' },
            params: { cm_request_path: '/tmp/cm_request_eq.json' },
        }));
        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        await act(async () => {
            renderer = create(
                <MemoryRouter initialEntries={['/submit']}>
                    <QueryClientProvider client={queryClient!}>
                        <JobSubmission />
                    </QueryClientProvider>
                </MemoryRouter>,
            );
        });
        await flush(25);

        expect(findButtonByText(renderer!.root, 'BioEmu2 (All-Atom Ensemble)').props['aria-pressed']).toBe(true);
        expect(findByAriaLabel(renderer!.root, 'select', 'BioEmu2 sampling workflow').props.value).toBe('equilibrium');
        expect(findByAriaLabel(renderer!.root, 'input', 'Ordered seeds').props.value).toBe('7,8');
        expect(findByAriaLabel(renderer!.root, 'select', 'BioEmu2 physicality check mode').props.value).toBe('high_quality');
        expect(findByAriaLabel(renderer!.root, 'input', 'Contact 1 max distance (Å)').props.value).toBe('11.5');
        expect(findByAriaLabel(renderer!.root, 'input', 'Run PyTorch Frustratometer').props.checked).toBe(false);
        expect(sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY)).toBe('remote-a100');
    });
});

describe('Defect 12: Viewer BioEmu2 native artifacts, MDS contract, and endpoint header copy', () => {
    it('displays BOTH candidate-matched sidecars AND run-level BioEmu2 native artifacts in CandidateNativeConfidence', async () => {
        const candidate: CmCandidate = {
            candidate_id: 'cand-1',
            backend_coordinates: { backend: 'bioemu2_ensemble', target_id: 'ubq', ordered_seed: 42, sample_index: 0 },
            authoritative_structure_path: 'native/runs/ubq_seed42/cand-1.cif',
            authoritative_structure_sha256: SHA_1,
            sidecar_paths: ['native/runs/ubq_seed42/cand-1.meta.json'],
            physicality: { status: 'passed', reason: null, mode: 'high_quality', checked: true },
        };
        const artifacts: CmArtifact[] = [
            {
                artifact_id: 'art-cif-1', candidate_id: 'cand-1', role: 'authoritative_cif',
                relative_path: 'native/runs/ubq_seed42/cand-1.cif', sha256: SHA_1, bytes: 4096, media_type: 'chemical/x-mmcif', metadata: {},
            },
            {
                artifact_id: 'art-cand-sidecar', candidate_id: 'cand-1', role: 'optional_analytics',
                relative_path: 'native/runs/ubq_seed42/cand-1.meta.json', sha256: SHA_2, bytes: 256, media_type: 'application/json', metadata: {},
            },
            {
                artifact_id: 'art-phys', candidate_id: null, role: 'optional_analytics',
                relative_path: 'native/runs/ubq_seed42/physicality.json', sha256: SHA_3, bytes: 512, media_type: 'application/json', metadata: {},
            },
            {
                artifact_id: 'art-topo', candidate_id: null, role: 'native_state',
                relative_path: 'native/runs/ubq_seed42/topology.cif', sha256: SHA_4, bytes: 3000, media_type: 'chemical/x-mmcif', metadata: {},
            },
            {
                artifact_id: 'art-rmsd', candidate_id: null, role: 'optional_analytics',
                relative_path: 'native/bioemu2_pairwise_ca_rmsd_v1.json', sha256: SHA_5, bytes: 800, media_type: 'application/json', metadata: {},
            },
            {
                artifact_id: 'art-attest', candidate_id: null, role: 'runtime_attestation',
                relative_path: 'native/runtime_attestation_v1.json', sha256: SHA_6, bytes: 600, media_type: 'application/json', metadata: {},
            },
        ];

        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        await act(async () => {
            renderer = create(
                <QueryClientProvider client={queryClient!}>
                    <CandidateNativeConfidence
                        requestId="req-1"
                        backend="bioemu2_ensemble"
                        candidate={candidate}
                        artifacts={artifacts}
                    />
                </QueryClientProvider>,
            );
        });
        const details = renderer!.root.findByType('details');
        await act(async () => {
            details.props.onToggle({ currentTarget: { open: true } });
        });
        await flush(5);

        const links = renderer!.root.findAllByType('a').map((a) => `${a.props.href}|${textOf(a)}`);
        expect(links.some((line) => line.includes('art-cand-sidecar') && line.includes('cand-1.meta.json'))).toBe(true);
        expect(links.some((line) => line.includes('art-phys') && line.includes('physicality.json'))).toBe(true);
        expect(links.some((line) => line.includes('art-topo') && line.includes('topology.cif'))).toBe(true);
        expect(links.some((line) => line.includes('art-rmsd') && line.includes('bioemu2_pairwise_ca_rmsd_v1.json'))).toBe(true);
        expect(links.some((line) => line.includes('art-attest') && line.includes('runtime_attestation_v1.json'))).toBe(true);
    });

    it('parses and aligns Section 1 MDS cluster_summary keys and unavailable/failed states without local fallback', () => {
        const canonicalMds = canonicalBioEmu2Mds(makeBaseBioEmu2Results({
            mdsPayload: {
                schema_name: 'cm_bioemu2_mds',
                schema_version: 1,
                status: 'available',
                stats_backend: 'stats_toolkit',
                stats_tool_id: 'multivariate.distance_clustering',
                stats_run: { run_id: 'stats-run-42' },
                candidate_ids: ['c0', 'c1', 'c2', 'c3'],
                coordinates: [
                    { candidate_id: 'c0', x: 0.1, y: 0.2, cluster_id: 0 },
                    { candidate_id: 'c1', x: 0.2, y: 0.3, cluster_id: 0 },
                    { candidate_id: 'c2', x: 2.1, y: 2.2, cluster_id: 1 },
                    { candidate_id: 'c3', x: 2.2, y: 2.3, cluster_id: 1 },
                ],
                medoid_indices: [0, 2],
                medoid_candidate_ids: ['c0', 'c2'],
                silhouette_score: 0.742,
                cluster_summary: {
                    n_clusters: 2,
                    cluster_count: 2,
                    silhouette_score: 0.742,
                    silhouette_mean: 0.742,
                    medoid_indices: [0, 2],
                    medoid_candidate_ids: ['c0', 'c2'],
                    cluster_sizes: { '0': 2, '1': 2 },
                },
            },
        }))!;
        const display = resolveBioEmu2MdsClusterDisplay(canonicalMds);
        expect(display.clusterCount).toBe(2);
        expect(display.silhouette).toBeCloseTo(0.742, 6);
        expect(display.medoids).toEqual(['c0', 'c2']);
        expect(display.clusterSizes).toEqual([['0', 2], ['1', 2]]);

        const toolkitShape = canonicalBioEmu2Mds(makeBaseBioEmu2Results({
            mdsPayload: {
                status: 'available',
                stats_run: { run_id: 'stats-run-43' },
                candidate_ids: ['c0', 'c1', 'c2'],
                coordinates: [
                    { candidate_id: 'c0', x: 0, y: 0 },
                    { candidate_id: 'c1', x: 1, y: 0 },
                    { candidate_id: 'c2', x: 2, y: 1 },
                ],
                medoid_indices: [1],
                silhouette_score: 0.51,
                cluster_summary: {
                    n_clusters: 1,
                    silhouette_mean: 0.51,
                    clusters: [{ cluster_id: 0, size: 3, medoid_index: 1 }],
                },
            },
        }))!;
        const toolkitDisplay = resolveBioEmu2MdsClusterDisplay(toolkitShape);
        expect(toolkitDisplay.clusterCount).toBe(1);
        expect(toolkitDisplay.silhouette).toBeCloseTo(0.51, 6);
        expect(toolkitDisplay.medoids).toEqual(['c1']);
        expect(toolkitDisplay.clusterSizes).toEqual([['0', 3]]);

        expect(() => canonicalBioEmu2Mds(makeBaseBioEmu2Results({
            mdsPayload: {
                status: 'failed',
                reason: 'mds_computation_failed',
                error: 'SVD error',
                stats_run: null,
                candidate_ids: ['c0', 'c1', 'c2'],
                coordinates: [{ candidate_id: 'c0', x: 0, y: 0 }],
            },
        }))).toThrow(/fallback coordinates/i);
    });

    it('renders honest MDS unavailable states without Toolkit provenance when stats_run is null and distinguishes endpoints vs rollout header copy', async () => {
        api.defaults.adapter = async (config) => ({
            data: config.url === '/api/execution-targets' ? [] : {},
            status: 200, statusText: 'OK', headers: {}, config,
        });
        const mountViewer = async (resultsPayload: CmResults) => {
            if (renderer) {
                act(() => { renderer?.unmount(); });
                renderer = null;
            }
            queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
            const statusData: CmStatus = {
                request_id: 'req-bioemu2-1',
                job_id: 'req-bioemu2-1',
                backend: 'bioemu2_ensemble',
                status: 'completed',
                job_status: 'completed',
                progress: {},
                failure_receipt: null,
                retry_eligible: false,
                result_contract_id: 'conformational_mapping_bioemu2_v1',
                run_record: null,
            };
            await act(async () => {
                renderer = create(
                    <MemoryRouter initialEntries={['/designs/req-bioemu2-1']}>
                        <QueryClientProvider client={queryClient!}>
                            <ConformationalMappingViewer
                                requestId="req-bioemu2-1"
                                services={{
                                    getStatus: async () => statusData,
                                    getProgress: async () => ({ request_id: 'req-bioemu2-1', status: 'completed', progress: {}, job_stage: null, job_progress: null }),
                                    getLogs: async () => '',
                                    getFailureReceipts: async () => [],
                                    getResults: async () => resultsPayload,
                                }}
                            />
                        </QueryClientProvider>
                    </MemoryRouter>,
                );
            });
            await flush(20);
        };

        await mountViewer(makeBaseBioEmu2Results({
            propagationMode: 'endpoints',
            lagTimeNs: 15,
            mdsPayload: {
                status: 'unavailable',
                reason: 'insufficient_candidates',
                minimum_candidates: 3,
                stats_backend: 'stats_toolkit',
                stats_tool_id: 'multivariate.distance_clustering',
                stats_run: null,
                candidate_ids: ['cand-1', 'cand-2'],
                coordinates: [],
            },
        }));
        const endpointsBanner = renderer!.root.find((n) => n.props['data-cm-propagation-banner'] === 'true');
        expect(endpointsBanner.props['data-cm-propagation-mode']).toBe('endpoints');
        const endpointsText = textOf(endpointsBanner);
        expect(endpointsText).toMatch(/independent time-lagged BioEmu2 endpoints/i);
        expect(endpointsText).toContain('15 ns');
        expect(endpointsText).toMatch(/rather than an ordered sequential rollout/i);

        const mdsSection = renderer!.root.find((n) => n.props['data-cm-bioemu2-mds'] === 'unavailable');
        expect(textOf(mdsSection)).toContain('require at least 3 candidates');
        expect(textOf(mdsSection)).not.toContain('via BioModStack Stats Toolkit');
        expect(mdsSection.findAll((n) => n.props['data-open-in-stats'] === 'true')).toHaveLength(0);
        expect(mdsSection.findAll((n) => Boolean(n.props['data-mock-stats-embed']))).toHaveLength(0);

        await mountViewer(makeBaseBioEmu2Results({
            propagationMode: 'rollout',
            lagTimeNs: 10,
            mdsPayload: {
                status: 'unavailable',
                reason: 'exceeds_toolkit_limit',
                maximum_candidates: 1000,
                stats_run: null,
                candidate_ids: ['cand-1'],
                coordinates: [],
            },
        }));
        const rolloutBanner = renderer!.root.find((n) => n.props['data-cm-propagation-banner'] === 'true');
        expect(rolloutBanner.props['data-cm-propagation-mode']).toBe('rollout');
        expect(textOf(rolloutBanner)).toMatch(/Ordered sequential BioEmu2 rollout steps/i);
        expect(textOf(rolloutBanner)).toContain('10 ns');
        const limitSection = renderer!.root.find((n) => n.props['data-cm-bioemu2-mds'] === 'unavailable');
        expect(textOf(limitSection)).toContain('at most 1000 candidates');
        expect(limitSection.findAll((n) => n.props['data-open-in-stats'] === 'true')).toHaveLength(0);

        await mountViewer(makeBaseBioEmu2Results({
            mdsPayload: {
                status: 'unavailable',
                reason: 'stats_toolkit_unavailable',
                stats_run: null,
                candidate_ids: ['cand-1'],
                coordinates: [],
            },
        }));
        const unavailSection = renderer!.root.find((n) => n.props['data-cm-bioemu2-mds'] === 'unavailable');
        expect(textOf(unavailSection)).toContain('stats_toolkit_unavailable');
        expect(textOf(unavailSection)).toContain('Stats service was unreachable');
        expect(textOf(unavailSection)).not.toContain('via BioModStack Stats Toolkit');
        expect(unavailSection.findAll((n) => n.props['data-open-in-stats'] === 'true')).toHaveLength(0);
        expect(unavailSection.findAll((n) => Boolean(n.props['data-mock-stats-embed']))).toHaveLength(0);

        await mountViewer(makeBaseBioEmu2Results({
            mdsPayload: {
                status: 'failed',
                reason: 'mds_computation_failed',
                error: 'Distance matrix failed convergence',
                stats_run: null,
                candidate_ids: ['cand-1'],
                coordinates: [],
            },
        }));
        const failedSection = renderer!.root.find((n) => n.props['data-cm-bioemu2-mds'] === 'failed');
        expect(textOf(failedSection)).toContain('Distance matrix failed convergence');
        expect(textOf(failedSection)).not.toContain('via BioModStack Stats Toolkit');
        expect(failedSection.findAll((n) => n.props['data-open-in-stats'] === 'true')).toHaveLength(0);

        await mountViewer(makeBaseBioEmu2Results({
            mdsPayload: {
                status: 'available',
                stats_backend: 'stats_toolkit',
                stats_tool_id: 'multivariate.distance_clustering',
                stats_run: { run_id: 'stats-run-99' },
                candidate_ids: ['cand-1', 'cand-2', 'cand-3'],
                coordinates: [
                    { candidate_id: 'cand-1', x: 0.1, y: 0.2, cluster_id: 0 },
                    { candidate_id: 'cand-2', x: 0.4, y: 0.5, cluster_id: 0 },
                    { candidate_id: 'cand-3', x: -0.5, y: -0.7, cluster_id: 1 },
                ],
                cluster_summary: {
                    n_clusters: 2,
                    silhouette_score: 0.678,
                    medoid_candidate_ids: ['cand-1', 'cand-3'],
                    cluster_sizes: { '0': 2, '1': 1 },
                },
            },
        }));
        const availSection = renderer!.root.find((n) => n.props['data-cm-bioemu2-mds'] === 'available');
        expect(textOf(availSection)).toContain('via BioModStack Stats Toolkit');
        expect(textOf(availSection)).toContain('Clusters 2');
        expect(textOf(availSection)).toContain('0.678');
        expect(availSection.findAll((n) => n.props['data-cm-bioemu2-mds-medoid'] === 'cand-1')).toHaveLength(1);
        expect(availSection.findAll((n) => n.props['data-cm-bioemu2-mds-medoid'] === 'cand-3')).toHaveLength(1);
        expect(textOf(availSection)).toContain('Seed 42 · sample 1');
        expect(textOf(availSection)).toContain('cand-3');
        expect(availSection.findAll((n) => n.props['data-open-in-stats'] === 'true')).toHaveLength(1);
        expect(availSection.findAll((n) => n.props['data-mock-stats-embed'] === 'stats-run-99')).toHaveLength(1);
    });
});

describe('Defect 13: Contact editor bounds, no silent draft drop, and prior/RCSB Use clarity', () => {
    it('enforces [4.0, 20.0] A max distance, rejects positive min_distance_angstrom, and preserves invalid rows on draft save', () => {
        const parsed = parseBioEmu2Contacts([
            { id: 'c-low', chain_a: 'A', residue_a: '1', chain_b: 'A', residue_b: '5', max_distance_angstrom: '3.5', min_distance_angstrom: '' },
            { id: 'c-high', chain_a: 'A', residue_a: '1', chain_b: 'A', residue_b: '5', max_distance_angstrom: '25', min_distance_angstrom: '' },
            { id: 'c-min', chain_a: 'A', residue_a: '1', chain_b: 'A', residue_b: '5', max_distance_angstrom: '8', min_distance_angstrom: '2.5' },
            { id: 'c-ok', chain_a: 'A', residue_a: '2', chain_b: 'A', residue_b: '10', max_distance_angstrom: '4.0', min_distance_angstrom: '0' },
            { id: 'c-ok2', chain_a: 'A', residue_a: '3', chain_b: 'A', residue_b: '12', max_distance_angstrom: '20.0', min_distance_angstrom: '' },
        ]);
        expect(parsed.contacts).toHaveLength(2);
        expect(parsed.contacts[0]).toEqual({ chain_a: 'A', residue_a: 2, chain_b: 'A', residue_b: 10, max_distance_angstrom: 4 });
        expect(parsed.contacts[1]).toEqual({ chain_a: 'A', residue_a: 3, chain_b: 'A', residue_b: 12, max_distance_angstrom: 20 });
        expect(parsed.rowErrors['c-low']?.[0]).toContain('4.0 and 20.0');
        expect(parsed.rowErrors['c-high']?.[0]).toContain('4.0 and 20.0');
        expect(parsed.rowErrors['c-min']?.[0]).toMatch(/positive min distance is not supported/i);

        const strictNorm = normalizeBioEmu2TemplateDraft({
            contacts: [
                { chain_a: 'A', residue_a: 1, chain_b: 'A', residue_b: 5, max_distance_angstrom: 25 },
                { chain_a: 'A', residue_a: 1, chain_b: 'A', residue_b: 5, max_distance_angstrom: 8, min_distance_angstrom: 3 },
                { chain_a: 'A', residue_a: 2, chain_b: 'A', residue_b: 10, max_distance_angstrom: 10 },
            ],
        });
        expect(strictNorm.contacts).toEqual([
            { chain_a: 'A', residue_a: 2, chain_b: 'A', residue_b: 10, max_distance_angstrom: 10 },
        ]);

        const serializedDraftRows = serializeBioEmu2ContactDrafts([
            { id: 'c-bad', chain_a: 'A', residue_a: '1', chain_b: 'A', residue_b: '5', max_distance_angstrom: '25', min_distance_angstrom: '2' },
        ]);
        const draftReq = serializeConformationalMappingTemplateDraft('bioemu2_ensemble', {
            bioemu2: { mode: 'equilibrium', contacts: serializedDraftRows },
            execution_target_id: 'gpu-box-2',
            execution_policy: { remote_result_policy: 'automatic' },
        });
        expect((draftReq.bioemu2 as { contacts: unknown[] }).contacts).toEqual([
            { chain_a: 'A', residue_a: 1, chain_b: 'A', residue_b: 5, max_distance_angstrom: 25, min_distance_angstrom: 2 },
        ]);
        expect(draftReq.execution_target_id).toBe('gpu-box-2');
        expect(draftReq.execution_policy).toEqual({ remote_result_policy: 'automatic' });
    });

    it('surfaces inline contact errors, never drops invalid contacts in onDraftChange, and blocks misleading prior-run Use in equilibrium mode', async () => {
        api.defaults.adapter = async (config) => ({
            data: config.url === '/api/execution-targets' ? [] : {},
            status: 200, statusText: 'OK', headers: {}, config,
        });
        const emittedDrafts: Array<Record<string, unknown>> = [];
        const reusableRuns: CmReusableRun[] = [{
            request_id: 'prior-run-1',
            job_id: 'prior-run-1',
            name: 'Prior Ubq Eq',
            workflow: 'conformational_mapping',
            status: 'completed',
            artifacts: [{
                artifact_id: 'prior-art-1',
                name: 'cand-0.cif',
                format: 'mmcif',
                sha256: SHA_2,
                bytes: 2048,
                available: true,
            }],
        }];
        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

        await act(async () => {
            renderer = create(
                <MemoryRouter initialEntries={['/submit']}>
                    <QueryClientProvider client={queryClient!}>
                        <ConformationalMappingLauncher
                            initialValuesSource="project"
                            initialValues={{
                                backend: 'bioemu2_ensemble',
                                request: {
                                    name: 'Ubq Contacts',
                                    backend: 'bioemu2_ensemble',
                                    registered_snapshot_id: 'snap-ubq-1',
                                    ordered_seeds: [42],
                                    samples_per_seed: 2,
                                    bioemu2: {
                                        mode: 'equilibrium',
                                        contacts: [{
                                            chain_a: 'A', residue_a: 1, chain_b: 'A', residue_b: 8,
                                            max_distance_angstrom: 25, min_distance_angstrom: 3,
                                        }],
                                    },
                                },
                            }}
                            onDraftChange={(draft) => { emittedDrafts.push(draft); }}
                            services={{
                                listSources: async () => makeCmSources(),
                                listReusableRuns: async () => reusableRuns,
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
        await flush(15);

        const maxInput = findByAriaLabel(renderer!.root, 'input', 'Contact 1 max distance (Å)');
        expect(maxInput.props.min).toBe(4);
        expect(maxInput.props.max).toBe(20);
        expect(maxInput.props.value).toBe('25');
        const inlineError = renderer!.root.find((n) => Boolean(n.props['data-bioemu2-contact-error']));
        expect(textOf(inlineError)).toContain('4.0 and 20.0');
        expect(textOf(inlineError)).toMatch(/positive min distance is not supported/i);
        expect(findButtonByText(renderer!.root, 'Launch conformational mapping').props.disabled).toBe(true);

        const savedBioemu2 = (emittedDrafts.at(-1)?.request as Record<string, unknown>).bioemu2 as { contacts: Array<Record<string, unknown>> };
        expect(savedBioemu2.contacts).toHaveLength(1);
        expect(savedBioemu2.contacts[0].max_distance_angstrom).toBe(25);
        expect(savedBioemu2.contacts[0].min_distance_angstrom).toBe(3);

        await act(async () => {
            findByAriaLabel(renderer!.root, 'button', 'Clear contact 1 min distance').props.onClick();
            maxInput.props.onChange({ target: { value: '12' } });
        });
        await flush(10);
        expect(renderer!.root.findAll((n) => Boolean(n.props['data-bioemu2-contact-error']))).toHaveLength(0);
        expect(findButtonByText(renderer!.root, 'Launch conformational mapping').props.disabled).toBe(false);

        await act(async () => {
            findButtonByText(renderer!.root, /^Your Runs$/).props.onClick();
        });
        await flush(15);
        const compatNotice = renderer!.root.find((n) => n.props['data-cm-source-compatibility-notice'] === 'true');
        expect(textOf(compatNotice)).toMatch(/complete-complex snapshot JSON/i);
        const priorUseBtn = findButtonByText(renderer!.root, 'Requires complex snapshot');
        expect(priorUseBtn.props.disabled).toBe(true);

        await act(async () => {
            findButtonByText(renderer!.root, /RCSB/i).props.onClick();
        });
        await flush(10);
        const rcsbNotice = renderer!.root.find((n) => n.props['data-cm-source-compatibility-notice'] === 'true');
        expect(textOf(rcsbNotice)).toMatch(/does not select a complete-complex snapshot/i);
        await act(async () => {
            findButtonByText(renderer!.root, /^Your Runs$/).props.onClick();
        });
        await flush(15);

        await act(async () => {
            findByAriaLabel(renderer!.root, 'select', 'BioEmu2 sampling workflow').props.onChange({ target: { value: 'propagation' } });
        });
        await flush(10);
        const x0UseBtn = findButtonByText(renderer!.root, 'Use as x0: cand-0.cif');
        expect(x0UseBtn.props.disabled).toBe(false);
    });
});


describe('Live browser follow-up: state-landscape-analysis gating', () => {
    it('skips state-landscape-analysis fetch when results omit state_landscape_analysis even with Frustratometer partial', async () => {
        const getStateAnalysis = vi.fn().mockRejectedValue(new Error('404 state landscape analysis is absent'));
        const rolloutResults = makeBaseBioEmu2Results({ propagationMode: 'rollout', lagTimeNs: 10 });
        const fRec = rolloutResults.records.find((r) => r.type === 'frustratometer_summary');
        if (fRec && fRec.payload && typeof fRec.payload === 'object') {
            (fRec.payload as Record<string, unknown>).status = 'partial';
            (fRec.payload as Record<string, unknown>).requiredness = 'optional';
        }
        const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        let renderer: ReturnType<typeof create> | null = null;
        try {
            await act(async () => {
                renderer = create(
                    <MemoryRouter initialEntries={['/designs/req-bioemu2-1']}>
                        <QueryClientProvider client={qc}>
                            <ConformationalMappingViewer
                                requestId="req-bioemu2-1"
                                services={{
                                    getStatus: async () => ({
                                        request_id: 'req-bioemu2-1',
                                        job_id: 'req-bioemu2-1',
                                        backend: 'bioemu2_ensemble',
                                        status: 'completed',
                                        job_status: 'completed',
                                        progress: {},
                                        failure_receipt: null,
                                        retry_eligible: false,
                                        result_contract_id: 'conformational_mapping_bioemu2_v1',
                                        run_record: null,
                                    }),
                                    getProgress: async () => ({ request_id: 'req-bioemu2-1', status: 'completed', progress: {}, job_stage: null, job_progress: null }),
                                    getLogs: async () => '',
                                    getFailureReceipts: async () => [],
                                    getResults: async () => rolloutResults,
                                    getStateAnalysis,
                                }}
                            />
                        </QueryClientProvider>
                    </MemoryRouter>,
                );
            });
            await flush(25);
            expect(getStateAnalysis).not.toHaveBeenCalled();
            const fullText = textOf(renderer!.root);
            expect(fullText).not.toMatch(/State analysis is unavailable/i);
        } finally {
            await act(async () => { renderer?.unmount(); });
            qc.clear();
        }
    });
});

describe('SS7 scientific review fixes: inline MDS/RMSD plots, human labels, Preview in Stats run view, collapsed provenance', () => {
    let renderer: ReactTestRenderer | null = null;
    let queryClient: QueryClient | null = null;
    const origAdapter = api.defaults.adapter;

    afterEach(() => {
        if (renderer) {
            act(() => { renderer?.unmount(); });
            renderer = null;
        }
        queryClient?.clear();
        queryClient = null;
        api.defaults.adapter = origAdapter;
    });

    it('plots 2D MDS clusters and rollout CA-RMSD-vs-time inline, loads clicked conformers in Mol*, shows human rollout/seed/step labels, and collapses SHA-256 provenance by default', async () => {
        const c0 = 'cm_be2_1ubq_b39b728e4484aa3e7901';
        const c1 = 'cm_be2_1ubq_e069108ff9fb6783354b';
        const c2 = 'cm_be2_1ubq_974f14d7420632d5c6f6';
        const c3 = 'cm_be2_1ubq_e836d569d5d4aea590ad';
        const c4 = 'cm_be2_1ubq_2b50a7e45d731f98f604';
        const c5 = 'cm_be2_1ubq_17078055af477deaaf62';
        const x0Cand = 'cm_be2_1ubq_a076ae2a50ebfb6c46d5';

        const makeRolloutCand = (cid: string, sampleIdx: number, stepIdx: number) => ({
            candidate_id: cid,
            backend_coordinates: {
                backend: 'bioemu2_ensemble',
                target_id: '1UBQ',
                ordered_seed: 42,
                sample_index: sampleIdx,
                sampling_kind: 'propagation',
                propagation_mode: 'rollout',
                x0_index: 0,
                x0_source_sha256: SHA_2,
                x0_candidate_id: x0Cand,
                lag_time_ns: 10,
                step_index: stepIdx,
                time_ns: stepIdx * 10,
            },
            authoritative_structure_path: `native/conformers/${cid}.cif`,
            authoritative_structure_sha256: SHA_1,
            sidecar_paths: [],
            physicality: { status: 'passed' as const, reason: null, mode: 'high_quality' as const, checked: true },
        });

        const candidates = [
            makeRolloutCand(c0, 0, 0),
            makeRolloutCand(c1, 0, 1),
            makeRolloutCand(c2, 0, 2),
            makeRolloutCand(c3, 1, 0),
            makeRolloutCand(c4, 1, 1),
            makeRolloutCand(c5, 1, 2),
        ];
        const artifacts: CmArtifact[] = [
            ...candidates.map((cand, idx) => ({
                artifact_id: `art-cif-${idx}`,
                candidate_id: cand.candidate_id,
                role: 'authoritative_cif',
                relative_path: cand.authoritative_structure_path,
                sha256: SHA_1,
                bytes: 4096,
                media_type: 'chemical/x-mmcif',
                metadata: {},
            })),
            {
                artifact_id: 'art-rollout-rmsd',
                candidate_id: null,
                role: 'optional_analytics',
                relative_path: 'native/bioemu2_rollout_rmsd_v1.json',
                sha256: SHA_4,
                bytes: 1050,
                media_type: 'application/json',
                metadata: {},
            },
        ];
        const rolloutRmsdPayload = {
            schema_name: 'bioemu2_rollout_rmsd',
            schema_version: 1,
            atom_selection: 'CA',
            lag_time_ns: 10.0,
            units: 'angstrom',
            time_units: 'ns',
            rollouts: [
                {
                    rollout_id: 'x0_s42_r0',
                    target_id: '1UBQ',
                    x0_index: 0,
                    x0_source_sha256: SHA_2,
                    x0_candidate_id: x0Cand,
                    ordered_seed: 42,
                    sample_index: 0,
                    step_indices: [0, 1, 2],
                    time_ns: [0.0, 10.0, 20.0],
                    rmsd_to_x0_angstrom: [0.0, 1.141, 1.632],
                    candidate_ids: [c0, c1, c2],
                },
                {
                    rollout_id: 'x0_s42_r1',
                    target_id: '1UBQ',
                    x0_index: 0,
                    x0_source_sha256: SHA_2,
                    x0_candidate_id: x0Cand,
                    ordered_seed: 42,
                    sample_index: 1,
                    step_indices: [0, 1, 2],
                    time_ns: [0.0, 10.0, 20.0],
                    rmsd_to_x0_angstrom: [0.0, 1.321, 1.365],
                    candidate_ids: [c3, c4, c5],
                },
            ],
        };

        api.defaults.adapter = async (config) => {
            if (String(config.url || '').includes('art-rollout-rmsd')) {
                return { data: rolloutRmsdPayload, status: 200, statusText: 'OK', headers: {}, config };
            }
            return { data: config.url === '/api/execution-targets' ? [] : {}, status: 200, statusText: 'OK', headers: {}, config };
        };

        const resultsPayload: CmResults = {
            request_id: 'req-ss7-rollout',
            result_contract_id: 'conformational_mapping_bioemu2_v1',
            section_errors: [],
            artifacts,
            records: [
                {
                    type: 'ensemble',
                    key: 'primary',
                    sha256: SHA_6,
                    payload: {
                        schema_name: 'cm_ensemble',
                        schema_version: 1,
                        request_id: 'req-ss7-rollout',
                        request_sha256: SHA_1,
                        source_snapshot_sha256: SHA_2,
                        backend: 'bioemu2_ensemble',
                        runtime_identity: 'bioemu2:test',
                        container_digest: SHA_3,
                        checkpoint_sha256: SHA_4,
                        feature_policy_sha256: SHA_5,
                        expected_cardinality: 6,
                        expected_coordinates: candidates.map((c) => c.backend_coordinates),
                        candidates,
                        native_manifest_path: 'cm_native_artifacts_v1.json',
                        native_manifest_sha256: SHA_6,
                        warnings: [],
                        omissions: [],
                        terminal_status: 'completed',
                        started_at: '2026-12-03T00:00:00Z',
                        completed_at: '2026-12-03T00:05:00Z',
                        resumable: false,
                        resume_key: 'rk-ss7',
                        sampling_kind: 'propagation',
                        propagation: {
                            propagation_mode: 'rollout',
                            lag_time_ns: 10,
                            rollout_steps: 2,
                            x0_sources: [{
                                x0_index: 0,
                                source_id: 'cm_src_b48711d42daa5141f96c654c3c304c261ef1f2889dc994a3',
                                content_sha256: SHA_2,
                                x0_candidate_id: x0Cand,
                                x0_source_request_id: 'aab6aa01-829c-458a-be05-9df5fbbbbc35',
                                label: `BioEmu2 L4 Remote Test 1B - MSA-off Equilibrium: ${x0Cand}`,
                            }],
                        },
                    },
                },
                {
                    type: 'bioemu2_mds',
                    key: 'cm_bioemu2_mds_v1',
                    sha256: SHA_5,
                    payload: {
                        schema_name: 'cm_bioemu2_mds',
                        schema_version: 1,
                        status: 'available',
                        stats_backend: 'stats_toolkit',
                        stats_tool_id: 'multivariate.distance_clustering',
                        stats_run: { run_id: 'run_mds_ss7' },
                        candidate_ids: [c0, c1, c2, c3, c4, c5],
                        coordinates: [
                            { candidate_id: c0, x: 0.81, y: 0.0, cluster_id: 1 },
                            { candidate_id: c1, x: -0.19, y: 0.05, cluster_id: 2 },
                            { candidate_id: c2, x: -0.64, y: 0.74, cluster_id: 3 },
                            { candidate_id: c3, x: 0.81, y: 0.0, cluster_id: 1 },
                            { candidate_id: c4, x: -0.34, y: -0.52, cluster_id: 2 },
                            { candidate_id: c5, x: -0.45, y: -0.27, cluster_id: 2 },
                        ],
                        cluster_summary: {
                            n_clusters: 3,
                            silhouette_score: 0.453,
                            medoid_candidate_ids: [c0, c4, c2],
                            cluster_sizes: { '1': 2, '2': 3, '3': 1 },
                        },
                    },
                },
                {
                    type: 'bioemu2_convergence',
                    key: 'cm_bioemu2_convergence_v1',
                    sha256: SHA_4,
                    payload: {
                        schema_name: 'cm_bioemu2_convergence',
                        schema_version: 1,
                        status: 'unavailable',
                        reason: 'insufficient_frames',
                        minimum_frames: 12,
                        lag_time_ns: 10,
                        source_rollout_rmsd_path: 'native/bioemu2_rollout_rmsd_v1.json',
                        stats_backend: 'stats_toolkit',
                        stats_tool_id: 'timeseries.convergence_diagnostics',
                        stats_run: null,
                        stats_runs: [],
                        analysis_run_id: null,
                        rollouts: [
                            {
                                rollout_id: 'x0_s42_r0', target_id: '1UBQ', x0_index: 0, x0_source_sha256: SHA_2,
                                x0_candidate_id: x0Cand, ordered_seed: 42, sample_index: 0, n_frames: 3,
                                status: 'insufficient_frames', reason: 'insufficient_frames', stats_run: null,
                                autocorrelation_time: null, effective_sample_size: null, block_sem: null, converged: null, diagnostics: null,
                            },
                            {
                                rollout_id: 'x0_s42_r1', target_id: '1UBQ', x0_index: 0, x0_source_sha256: SHA_2,
                                x0_candidate_id: x0Cand, ordered_seed: 42, sample_index: 1, n_frames: 3,
                                status: 'insufficient_frames', reason: 'insufficient_frames', stats_run: null,
                                autocorrelation_time: null, effective_sample_size: null, block_sem: null, converged: null, diagnostics: null,
                            },
                        ],
                        errors: [],
                    },
                },
            ],
        };

        const FakeWorkbench = ((props: { structureUrl?: string; label?: string }) => (
            <div data-mock-molstar-url={props.structureUrl} data-mock-molstar-label={props.label} />
        )) as unknown as React.ComponentProps<typeof ConformationalMappingViewer>['Workbench'];

        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        await act(async () => {
            renderer = create(
                <MemoryRouter initialEntries={['/designs/req-ss7-rollout']}>
                    <QueryClientProvider client={queryClient!}>
                        <ConformationalMappingViewer
                            requestId="req-ss7-rollout"
                            Workbench={FakeWorkbench}
                            services={{
                                getStatus: async () => ({
                                    request_id: 'req-ss7-rollout',
                                    job_id: 'req-ss7-rollout',
                                    backend: 'bioemu2_ensemble',
                                    status: 'completed',
                                    job_status: 'completed',
                                    progress: {},
                                    failure_receipt: null,
                                    retry_eligible: false,
                                    result_contract_id: 'conformational_mapping_bioemu2_v1',
                                    run_record: null,
                                }),
                                getProgress: async () => ({ request_id: 'req-ss7-rollout', status: 'completed', progress: {}, job_stage: null, job_progress: null }),
                                getLogs: async () => '',
                                getFailureReceipts: async () => [],
                                getResults: async () => resultsPayload,
                            }}
                        />
                    </QueryClientProvider>
                </MemoryRouter>,
            );
        });
        await flush(25);

        // 1. Inline 2D MDS scatter plot renders and clicking a point loads that conformer in Mol*
        const mdsPlot = renderer!.root.find((n) => n.props['data-cm-bioemu2-mds-plot'] === 'true');
        const mdsPointC2 = mdsPlot.find((n) => n.props['data-cm-mds-plot-point'] === c2);
        await act(async () => {
            mdsPointC2.props.onClick();
        });
        await flush(10);
        const molstarAfterMds = renderer!.root.find((n) => Boolean(n.props['data-mock-molstar-url']));
        expect(molstarAfterMds.props['data-mock-molstar-url']).toContain('art-cif-2');
        expect(molstarAfterMds.props['data-mock-molstar-label']).toContain('rollout 1 · step 2');

        // 2. Inline rollout RMSD-vs-time plot renders and clicking a point loads that conformer in Mol*
        const rmsdPlot = renderer!.root.find((n) => n.props['data-cm-bioemu2-rmsd-plot'] === 'true');
        const rmsdPointC5 = rmsdPlot.find((n) => n.props['data-cm-rmsd-plot-point'] === c5);
        await act(async () => {
            rmsdPointC5.props.onClick();
        });
        await flush(10);
        const molstarAfterRmsd = renderer!.root.find((n) => Boolean(n.props['data-mock-molstar-url']));
        expect(molstarAfterRmsd.props['data-mock-molstar-url']).toContain('art-cif-5');
        expect(molstarAfterRmsd.props['data-mock-molstar-label']).toContain('rollout 2 · step 2');

        // 3. Raw candidate hashes replaced with human rollout/seed/step labels on cards
        const sidebarCard0 = renderer!.root.find((n) => n.props['data-cm-candidate-card'] === c0);
        expect(textOf(sidebarCard0)).toContain('Rollout 1 · Step 0 (0 ns)');
        expect(textOf(sidebarCard0)).not.toContain(c0);
        const mdsCard4 = renderer!.root.find((n) => n.props['data-cm-bioemu2-mds-point'] === c4);
        expect(textOf(mdsCard4)).toContain('Rollout 2 · seed 42 · step 1 (10 ns)');
        expect(textOf(mdsCard4)).not.toContain(c4);
        const convRow0 = renderer!.root.find((n) => n.props['data-cm-bioemu2-convergence-rollout'] === 'x0_s42_r0');
        expect(textOf(convRow0)).toContain('Rollout 1 · seed 42');
        expect(textOf(convRow0)).not.toContain(x0Cand);

        // 4. SHA-256 provenance block & x0 provenance are collapsed <details> by default
        const provBlock = renderer!.root.find((n) => n.props['data-cm-provenance-block'] === 'true');
        expect(provBlock.type).toBe('details');
        expect(provBlock.props.open).toBeUndefined();
        const x0Block = renderer!.root.find((n) => n.props['data-cm-propagation-x0-sources'] === 'true');
        expect(x0Block.type).toBe('details');
        expect(x0Block.props.open).toBeUndefined();
    });

    it('builds focused Stats Toolkit run preview URLs with view=run without changing default workbench links', () => {
        expect(resolveStatsToolkitEntryUrl('/stats/embed/', '127.0.0.1', undefined, 'run_42', { view: 'run' }))
            .toBe('http://127.0.0.1:18180/stats/?run_id=run_42&view=run');
        expect(resolveStatsToolkitEntryUrl('/stats/embed/', 'bigboy.taileb3a90.ts.net', undefined, 'run_42', { view: 'run' }))
            .toBe('/stats/embed/?run_id=run_42&view=run');
        expect(resolveStatsToolkitEntryUrl('/stats/embed/', '127.0.0.1', undefined, 'run_42'))
            .toBe('http://127.0.0.1:18180/stats/?run_id=run_42');
    });
});
