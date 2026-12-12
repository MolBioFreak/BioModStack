import React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api, type Design, type Job } from '../../src/lib/api';
import { ThemeProvider } from '../../src/components/ThemeProvider';
import { ResultsViewer } from '../../src/features/results/ResultsViewer';
import {
    extractExecutionReadback,
    type ExecutionReadbackSummary,
} from '../../src/features/results/components/ResultsHeaderBar';
import {
    StructurePredictionWorkspace,
    resolveInterfaceMetric,
    resolveObservationMetadata,
} from '../../src/components/StructurePredictionWorkspace';
import { ContinuationVerificationSection } from '../../src/features/structurePrediction/ContinuationVerificationSection';
import { useStructurePredictionController } from '../../src/features/structurePrediction/useStructurePredictionController';
import type { ContinuationRecipe } from '../../src/lib/deNovoContinuation';

// Capture real props reaching Plotly (via real ConfidenceProfile) and StructureWorkbench
const capturedPlots = vi.hoisted(() => [] as Array<{ data: any[]; layout: any }>);
const capturedWorkbenches = vi.hoisted(() => [] as Array<Record<string, any>>);

vi.mock('react-plotly.js', () => ({
    default: (props: any) => {
        capturedPlots.push({ data: props.data, layout: props.layout });
        return (
            <div
                data-plotly-mock="true"
                data-datarevision={String(props.layout?.datarevision ?? '')}
                data-trace-names={(props.data ?? []).map((t: any) => t.name).join('|')}
            />
        );
    },
}));

vi.mock('../../src/structureViewer/StructureWorkbench', () => ({
    StructureWorkbench: (props: any) => {
        capturedWorkbenches.push(props);
        return (
            <div
                data-workbench-mock="true"
                data-structure-url={String(props.structureUrl ?? '')}
                data-document-id={String(props.structureDocumentId ?? '')}
                data-sha={String(props.structureContentSha256 ?? '')}
                data-format={String(props.format ?? '')}
            />
        );
    },
}));

vi.mock('../../src/components/MolstarViewerImpl', () => ({
    default: (props: any) => <div data-molstar-mock={String(props.structureUrl ?? '')} />,
}));
vi.mock('../../src/components/EpitopeMolstarViewerImpl', () => ({
    default: () => <div data-epitope-mock="true" />,
}));

const originalAdapter = api.defaults.adapter;
let activeTree: ReactTestRenderer | undefined;
let queryClient: QueryClient;

const textOf = (node: ReactTestInstance | string | null | undefined): string => {
    if (node == null) return '';
    if (typeof node === 'string') return node;
    return (node.children ?? []).map((c) => textOf(c as any)).join(' ');
};

const flush = async (rounds = 8) => {
    for (let i = 0; i < rounds; i += 1) {
        await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 20));
        });
    }
};

async function mountElement(element: React.ReactNode, route = '/') {
    queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });
    await act(async () => {
        activeTree = create(
            <MemoryRouter initialEntries={[route]}>
                <QueryClientProvider client={queryClient}>
                    <ThemeProvider>
                        <Routes>
                            <Route path="/designs/:jobId" element={element} />
                            <Route path="*" element={element} />
                        </Routes>
                    </ThemeProvider>
                </QueryClientProvider>
            </MemoryRouter>,
        );
    });
    await flush(6);
    for (let i = 0; i < 40; i += 1) {
        const current = textOf(activeTree!.root);
        if (!current.includes('Loading Results workspace') && !current.includes('Loading Results view')) break;
        await flush(2);
    }
    return activeTree!;
}

beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    capturedPlots.length = 0;
    capturedWorkbenches.length = 0;
    vi.stubGlobal('matchMedia', () => ({
        matches: false,
        addEventListener() {},
        removeEventListener() {},
    }));
});

afterEach(async () => {
    if (activeTree) {
        await act(async () => {
            activeTree?.unmount();
        });
        activeTree = undefined;
    }
    queryClient?.clear();
    api.defaults.adapter = originalAdapter;
    vi.unstubAllGlobals();
    sessionStorage.clear();
});

const VERIFIED_REV = 'cf-b3b5187e+cpp-f7a6a02f+patch-b0beef8af34d';

function makeReadback(overrides: Partial<ExecutionReadbackSummary> = {}): ExecutionReadbackSummary {
    return {
        schema: 'bms.execution_readback.v1',
        evidence_kind: 'execution_observation',
        is_preview: false,
        label_basis: 'worker_receipt',
        has_mixed_backends: false,
        backends: ['colabfold_cuda'],
        effective_variant: 'opendde_v2_cf_af3',
        effective_variants: ['opendde_v2_cf_af3'],
        model_version: 'opendde_v2',
        implementation_revision: VERIFIED_REV,
        build_receipt: {
            status: 'verified',
            label: VERIFIED_REV,
            sha256: 'a'.repeat(64),
            upstream_commit: 'b3b5187eb624132aa8ab1593cad1dd4793c9d7d9',
            cpp_submodule_commit: 'f7a6a02f043b9c9359488ee9d84ba2dfc53c2b23',
            patch_set_sha256: 'b0beef8af34d9975c4a3e6e8da8036f9febaaedebb7a7103df5ded7f21fbb150',
            revisions: [VERIFIED_REV],
        },
        stages: [
            {
                stage_id: 'opendde',
                label: 'OpenDDE',
                model_key: 'opendde',
                state: 'completed',
                observation_kind: 'observed',
                backend: 'colabfold_cuda',
                planned_backend: 'colabfold_cuda',
                effective_variant: 'opendde_v2_cf_af3',
                model_version: 'opendde_v2',
                implementation_revision: VERIFIED_REV,
                build_receipt_status: 'verified',
                build_provenance_sha256: 'a'.repeat(64),
                eligibility_status: 'eligible',
                deviations: [],
            },
        ],
        deviations: [],
        available_evidence: {
            has_stage_decisions: true,
            has_build_receipt: true,
            has_publication_receipt: true,
            has_sample_accounting: false,
            sample_accounting_summary: null,
            links: [
                { rel: 'job', label: 'Job record', href: '/api/jobs/job-verified' },
                { rel: 'stages', label: 'Stage progress', href: '/api/jobs/job-verified/stages' },
            ],
        },
        live_install_consulted: false,
        ...overrides,
    };
}

describe('C1.13: ResultsHeaderBar & ResultsViewer backend/build-receipt readback', () => {
    function installJobsTransport(jobs: Job[]) {
        api.defaults.adapter = async (config) => {
            const url = String(config.url ?? '');
            if (url === '/api/jobs') {
                return { config, data: { jobs, total: jobs.length }, status: 200, statusText: 'OK', headers: {} };
            }
            if (url.startsWith('/api/jobs/')) {
                const id = url.slice('/api/jobs/'.length).split('/')[0];
                const found = jobs.find((j) => j.id === id) ?? jobs[0];
                if (url.endsWith('/backbone-summary')) {
                    return { config, data: { backbones: {}, total: 0 }, status: 200, statusText: 'OK', headers: {} };
                }
                if (url.endsWith('/selection-context')) {
                    return { config, data: { candidate_documents: {}, targets: [] }, status: 200, statusText: 'OK', headers: {} };
                }
                if (url.endsWith('/round')) {
                    return { config, data: { job_id: id, state: 'not_requested', steps: {}, errors: {} }, status: 200, statusText: 'OK', headers: {} };
                }
                return { config, data: found, status: 200, statusText: 'OK', headers: {} };
            }
            if (url === '/api/designs') {
                return { config, data: { designs: [], total: 0, model_counts: {} }, status: 200, statusText: 'OK', headers: {} };
            }
            if (url.includes('/integration')) {
                return { config, data: { enabled: false }, status: 200, statusText: 'OK', headers: {} };
            }
            return { config, data: [], status: 200, statusText: 'OK', headers: {} };
        };
    }

    it('distinguishes preview intent, verified execution observation, mixed partial observation, and legacy unknown without log links or duplicate keys', async () => {
        const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

        const previewJob: Job = {
            id: 'job-preview',
            name: 'Preview Queued Job',
            model_id: 'protenix',
            mode: 'predict',
            status: 'queued',
            params: {},
            provenance: {
                execution_readback: makeReadback({
                    evidence_kind: 'preview_intent',
                    is_preview: true,
                    label_basis: 'planned_intent',
                    effective_variant: 'protenix_cf_af3',
                    effective_variants: ['protenix_cf_af3'],
                    model_version: 'protenix_v1',
                    implementation_revision: null,
                    build_receipt: {
                        status: 'pending',
                        label: 'Pending execution',
                        sha256: null,
                        upstream_commit: null,
                        cpp_submodule_commit: null,
                        patch_set_sha256: null,
                        revisions: [],
                    },
                    stages: [
                        {
                            stage_id: 'protenix',
                            label: 'Protenix',
                            model_key: 'protenix',
                            state: 'planned',
                            observation_kind: 'preview_intent',
                            backend: 'colabfold_cuda',
                            planned_backend: 'colabfold_cuda',
                            effective_variant: 'protenix_cf_af3',
                            model_version: 'protenix_v1',
                            implementation_revision: null,
                            build_receipt_status: 'pending',
                            build_provenance_sha256: null,
                            eligibility_status: 'eligible',
                            deviations: [],
                        },
                    ],
                    available_evidence: {
                        has_stage_decisions: true,
                        has_build_receipt: false,
                        has_publication_receipt: false,
                        has_sample_accounting: false,
                        sample_accounting_summary: null,
                        links: [{ rel: 'job', label: 'Job record', href: '/api/jobs/job-preview' }],
                    },
                }),
            },
            created_at: '2026-12-12T01:00:00Z',
        };

        const verifiedJob: Job = {
            id: 'job-verified',
            name: 'Verified OpenDDE Job',
            model_id: 'opendde',
            mode: 'predict',
            status: 'completed',
            params: {},
            provenance: { execution_readback: makeReadback() },
            created_at: '2026-12-12T02:00:00Z',
        };

        const mixedPartialJob: Job = {
            id: 'job-mixed-partial',
            name: 'Mixed Partial Boltz/RFD4 Job',
            model_id: 'rfd4_proteina',
            mode: 'design',
            status: 'completed',
            params: {},
            provenance: {
                execution_readback: makeReadback({
                    evidence_kind: 'partial_observation',
                    has_mixed_backends: true,
                    backends: ['colabfold_cuda', 'pytorch'],
                    effective_variant: null,
                    effective_variants: ['rfd4p_default', 'boltz2_pytorch'],
                    model_version: 'rfd4_proteina_v1',
                    stages: [
                        {
                            stage_id: 'rfd4_proteina',
                            label: 'RFD4 Generator',
                            model_key: 'rfd4_proteina',
                            state: 'completed',
                            observation_kind: 'observed',
                            backend: 'colabfold_cuda',
                            planned_backend: 'colabfold_cuda',
                            effective_variant: 'rfd4p_default',
                            model_version: 'rfd4_proteina_v1',
                            implementation_revision: VERIFIED_REV,
                            build_receipt_status: 'verified',
                            build_provenance_sha256: 'a'.repeat(64),
                            eligibility_status: 'eligible',
                            deviations: [],
                        },
                        {
                            stage_id: 'refold',
                            label: 'Boltz-2 Refold',
                            model_key: 'boltz2',
                            state: 'failed',
                            observation_kind: 'observed',
                            backend: 'pytorch',
                            planned_backend: 'colabfold_cuda',
                            effective_variant: 'boltz2_pytorch',
                            model_version: 'boltz2_2.2',
                            implementation_revision: 'unknown',
                            build_receipt_status: 'unknown',
                            build_provenance_sha256: null,
                            eligibility_status: 'fallback',
                            deviations: [
                                {
                                    stage_id: 'refold',
                                    code: 'backend_deviation',
                                    message: 'refold: planned colabfold_cuda but observed pytorch.',
                                    severity: 'warning',
                                },
                            ],
                        },
                    ],
                    deviations: [
                        {
                            stage_id: 'refold',
                            code: 'backend_deviation',
                            message: 'refold: planned colabfold_cuda but observed pytorch.',
                            severity: 'warning',
                        },
                    ],
                    available_evidence: {
                        has_stage_decisions: true,
                        has_build_receipt: true,
                        has_publication_receipt: true,
                        has_sample_accounting: true,
                        sample_accounting_summary: {
                            expected_sample_count: 5,
                            observed_sample_count: 3,
                            missing_count: 2,
                            incomplete_role_count: 0,
                            duplicate_count: 1,
                            extra_count: 1,
                            complete: false,
                        },
                        links: [
                            { rel: 'job', label: 'Job record', href: '/api/jobs/job-mixed-partial' },
                            { rel: 'stages', label: 'Stage progress', href: '/api/jobs/job-mixed-partial/stages' },
                        ],
                    },
                }),
            },
            created_at: '2026-12-12T03:00:00Z',
        };

        const legacyJob: Job = {
            id: 'job-legacy',
            name: 'Legacy Historical Job',
            model_id: 'protenix',
            mode: 'predict',
            status: 'completed',
            params: {},
            provenance: {},
            created_at: '2025-10-01T00:00:00Z',
        };

        // Pure extraction check on legacy job with no execution_readback field
        const legacySummary = extractExecutionReadback(legacyJob);
        expect(legacySummary?.evidence_kind).toBe('legacy_unknown');
        expect(legacySummary?.implementation_revision).toBe('unknown');
        expect(legacySummary?.live_install_consulted).toBe(false);

        // 1. Mount ResultsViewer on preview job
        installJobsTransport([previewJob, verifiedJob, mixedPartialJob, legacyJob]);
        await mountElement(<ResultsViewer />, '/designs/job-preview');
        let renderedText = textOf(activeTree!.root);
        expect(renderedText).toContain('Preview intent');
        expect(renderedText).toContain('colabfold_cuda');
        expect(renderedText).toContain('Pending execution');
        expect(renderedText).not.toContain(VERIFIED_REV);
        expect(renderedText.toLowerCase()).not.toContain('log viewer');

        // 2. Mount ResultsViewer on verified execution observation
        await act(async () => { activeTree?.unmount(); });
        activeTree = undefined;
        await mountElement(<ResultsViewer />, '/designs/job-verified');
        renderedText = textOf(activeTree!.root);
        expect(renderedText).toContain('Observed execution');
        expect(renderedText).toContain('colabfold_cuda');
        expect(renderedText).toContain('opendde_v2');
        expect(renderedText).toContain(VERIFIED_REV);
        const anchors = activeTree!.root.findAllByType('a');
        for (const anchor of anchors) {
            const href = String(anchor.props.href ?? '').toLowerCase();
            expect(href).not.toContain('/logs');
            expect(href).not.toContain('stdout');
            expect(href).not.toContain('stderr');
        }

        // 3. Mount ResultsViewer on mixed-backend partial observation + Boltz-2 accounting
        await act(async () => { activeTree?.unmount(); });
        activeTree = undefined;
        await mountElement(<ResultsViewer />, '/designs/job-mixed-partial');
        renderedText = textOf(activeTree!.root);
        expect(renderedText).toContain('Partial observation');
        expect(renderedText).toContain('Mixed (colabfold_cuda + PyTorch reference)');
        expect(renderedText).toContain('RFD4 Generator');
        expect(renderedText).toContain('Boltz-2 Refold');
        expect(renderedText).toContain('planned colabfold_cuda but observed pytorch');
        expect(renderedText).toContain('3  of 5 expected');
        expect(renderedText).toContain('2 missing');

        // 4. Mount ResultsViewer on legacy job without receipt
        await act(async () => { activeTree?.unmount(); });
        activeTree = undefined;
        await mountElement(<ResultsViewer />, '/designs/job-legacy');
        renderedText = textOf(activeTree!.root);
        expect(renderedText).toContain('Legacy · unrecorded');
        expect(renderedText).toContain('unknown');
        expect(renderedText).not.toContain(VERIFIED_REV);

        const duplicateKeyErrors = consoleErrorSpy.mock.calls
            .map((args) => args.map(String).join(' '))
            .filter((msg) => msg.includes('same key'));
        expect(duplicateKeyErrors).toEqual([]);
        consoleErrorSpy.mockRestore();
    });
});

describe('C2.02: StructurePredictionWorkspace & ConfidenceProfile atomic switching, ipSAE/ipDAE, scalar-only, and observation provenance', () => {
    function makePredictionJob(id: string, modelId: string, name: string, chainLabels: Record<string, string>): Job {
        return {
            id,
            name,
            model_id: modelId,
            mode: 'complex',
            status: 'completed',
            params: { chain_labels: chainLabels },
            provenance: { execution_readback: makeReadback({ model_version: `${modelId}_v2` }) },
            created_at: '2026-12-12T03:00:00Z',
        };
    }

    function makeResidueMetricEnvelope(opts: {
        designId: string;
        designName: string;
        docId: string;
        sha: string;
        sourceKind: 'mmcif' | 'pdb';
        chains: Array<{ chainId: string; values: number[] }>;
    }) {
        const residues: Array<Record<string, unknown>> = [];
        const values: number[] = [];
        const nativePositions: number[] = [];
        let idx = 0;
        for (const ch of opts.chains) {
            ch.values.forEach((val, pos) => {
                residues.push({
                    index: idx,
                    chain_id: ch.chainId,
                    residue_name: 'ALA',
                    insertion_code: '',
                    selected_model: 1,
                    selected_altloc: '',
                    auth_asym_id: ch.chainId,
                    auth_seq_id: pos + 1,
                    label_asym_id: ch.chainId,
                    label_seq_id: pos + 1,
                    source_entity_id: null,
                    entity_instance_id: null,
                });
                values.push(val);
                nativePositions.push(idx);
                idx += 1;
            });
        }
        return {
            schema_name: 'core_protein_viewer_metric',
            schema_version: 1,
            contract_revision: 1,
            design_id: opts.designId,
            design_name: opts.designName,
            metric: 'residue_plddt',
            status: 'ok',
            reason: null,
            document: {
                documentId: opts.docId,
                candidateId: opts.designId,
                contentSha256: opts.sha,
                sourceKind: opts.sourceKind,
            },
            artifact_sha256: opts.sha,
            producer_binding: { candidate_id: opts.designId, document_id: opts.docId },
            axis: {
                candidate_id: opts.designId,
                document_id: opts.docId,
                source_sha256: opts.sha,
                residues,
            },
            native_positions: nativePositions,
            units: 'fraction',
            values,
        };
    }

    function makeDesign(opts: {
        id: string;
        jobId: string;
        name: string;
        modelId: string;
        pdbPath: string;
        docId: string;
        sha: string;
        plddt: number;
        ptm: number;
        iptm: number;
        ipsae?: number;
        ipdae?: number;
        complexIpde?: number;
        pairMatrix?: Record<string, Record<string, number>>;
        chainRoles?: Record<string, string>;
        parentDesignId?: string;
        observationKind?: string;
        rank?: number;
        seed?: number;
        sample?: number;
    }): Design {
        const sourceKind: 'mmcif' | 'pdb' = opts.pdbPath.endsWith('.cif') ? 'mmcif' : 'pdb';
        const confMetrics: Record<string, unknown> = {
            complex_plddt: opts.plddt,
            ptm: opts.ptm,
            iptm: opts.iptm,
        };
        if (opts.ipsae !== undefined) confMetrics.ipsae = opts.ipsae;
        if (opts.ipdae !== undefined) confMetrics.i_pDAE = opts.ipdae;
        if (opts.complexIpde !== undefined) confMetrics.complex_ipde = opts.complexIpde;

        return {
            id: opts.id,
            job_id: opts.jobId,
            name: opts.name,
            pdb_path: opts.pdbPath,
            plddt_overall: opts.plddt,
            ptm: opts.ptm,
            iptm: opts.iptm,
            ipsae: opts.ipsae,
            confidence_metrics: confMetrics as any,
            pair_chains_iptm: opts.pairMatrix,
            parent_design_id: opts.parentDesignId,
            scientific_structure_document: {
                documentId: opts.docId,
                candidateId: opts.id,
                contentSha256: opts.sha,
                sourceKind,
            },
            provenance: {
                model_id: opts.modelId,
                chain_roles: opts.chainRoles,
                observation_role: opts.observationKind,
                native_producer: {
                    producer_method: opts.modelId,
                    producer_rank: opts.rank,
                    seed: opts.seed,
                    sample: opts.sample,
                },
            },
        } as unknown as Design;
    }

    it('atomically switches scores (including ipSAE & ipDAE), matrix axes, chain roles/labels, 3D viewer, ConfidenceProfile, and downloads across alternatives and parents', async () => {
        const residueEnvelopes: Record<string, any> = {
            'design-rank1': makeResidueMetricEnvelope({
                designId: 'design-rank1',
                designName: 'protenix_seed1_sample0',
                docId: 'doc-rank1',
                sha: '1'.repeat(64),
                sourceKind: 'mmcif',
                chains: [
                    { chainId: 'A', values: [0.90, 0.94] },
                    { chainId: 'B', values: [0.88, 0.90] },
                ],
            }),
            'design-rank2': makeResidueMetricEnvelope({
                designId: 'design-rank2',
                designName: 'protenix_seed1_sample1',
                docId: 'doc-rank2',
                sha: '2'.repeat(64),
                sourceKind: 'mmcif',
                chains: [
                    { chainId: 'A', values: [0.75, 0.79] },
                    { chainId: 'B', values: [0.74, 0.76] },
                ],
            }),
            'design-seed1': makeResidueMetricEnvelope({
                designId: 'design-seed1',
                designName: 'boltz_seed42_sample0',
                docId: 'doc-seed1',
                sha: '3'.repeat(64),
                sourceKind: 'pdb',
                chains: [
                    { chainId: 'C', values: [0.94, 0.96] },
                    { chainId: 'D', values: [0.91, 0.93] },
                ],
            }),
            'design-seed2': makeResidueMetricEnvelope({
                designId: 'design-seed2',
                designName: 'boltz_seed42_sample1',
                docId: 'doc-seed2',
                sha: '4'.repeat(64),
                sourceKind: 'pdb',
                chains: [
                    { chainId: 'C', values: [0.80, 0.84] },
                    { chainId: 'D', values: [0.78, 0.80] },
                ],
            }),
        };

        api.defaults.adapter = async (config) => {
            const url = String(config.url ?? '');
            const resId = url.startsWith('/api/designs/') && url.endsWith('/residue-metrics') ? url.slice('/api/designs/'.length, -'/residue-metrics'.length) : '';
            if (resId && residueEnvelopes[resId]) {
                return { config, data: residueEnvelopes[resId], status: 200, statusText: 'OK', headers: {} };
            }
            if (url.endsWith('/confidence-artifacts')) {
                return { config, data: { artifacts: [] }, status: 200, statusText: 'OK', headers: {} };
            }
            return { config, data: {}, status: 200, statusText: 'OK', headers: {} };
        };

        const jobA = makePredictionJob('job-protenix', 'protenix', 'Protenix Parent A', { A: 'BinderA', B: 'TargetB' });
        const rank1 = makeDesign({
            id: 'design-rank1',
            jobId: 'job-protenix',
            name: 'protenix_seed1_sample0',
            modelId: 'protenix',
            pdbPath: 'protenix/rank1.cif',
            docId: 'doc-rank1',
            sha: '1'.repeat(64),
            plddt: 0.91,
            ptm: 0.88,
            iptm: 0.83,
            ipsae: 0.842,
            ipdae: 0.785,
            pairMatrix: { A: { A: 0.92, B: 0.81 }, B: { A: 0.81, B: 0.90 } },
            chainRoles: { A: 'binder', B: 'target' },
            parentDesignId: 'origin-backbone-9',
            observationKind: 'refold',
            rank: 0,
            seed: 1,
            sample: 0,
        });
        const rank2 = makeDesign({
            id: 'design-rank2',
            jobId: 'job-protenix',
            name: 'protenix_seed1_sample1',
            modelId: 'protenix',
            pdbPath: 'protenix/rank2.cif',
            docId: 'doc-rank2',
            sha: '2'.repeat(64),
            plddt: 0.76,
            ptm: 0.72,
            iptm: 0.63,
            ipsae: 0.614,
            ipdae: 0.531,
            pairMatrix: { A: { A: 0.78, B: 0.59 }, B: { A: 0.59, B: 0.77 } },
            chainRoles: { A: 'binder', B: 'target' },
            observationKind: 'refold',
            rank: 1,
            seed: 1,
            sample: 1,
        });

        const jobB = makePredictionJob('job-boltz', 'boltz2', 'Boltz Parent B', { C: 'ReceptorC', D: 'PeptideD' });
        const seed1 = makeDesign({
            id: 'design-seed1',
            jobId: 'job-boltz',
            name: 'boltz_seed42_sample0',
            modelId: 'boltz2',
            pdbPath: 'boltz/seed1.pdb',
            docId: 'doc-seed1',
            sha: '3'.repeat(64),
            plddt: 0.94,
            ptm: 0.90,
            iptm: 0.89,
            ipsae: 0.912,
            ipdae: 0.884,
            complexIpde: 3.4,
            pairMatrix: { C: { C: 0.95, D: 0.88 }, D: { C: 0.88, D: 0.93 } },
            chainRoles: { C: 'receptor', D: 'peptide' },
            rank: 0,
            seed: 42,
            sample: 0,
        });
        const seed2 = makeDesign({
            id: 'design-seed2',
            jobId: 'job-boltz',
            name: 'boltz_seed42_sample1',
            modelId: 'boltz2',
            pdbPath: 'boltz/seed2.pdb',
            docId: 'doc-seed2',
            sha: '4'.repeat(64),
            plddt: 0.81,
            ptm: 0.77,
            iptm: 0.71,
            ipsae: 0.703,
            complexIpde: 4.1,
            pairMatrix: { C: { C: 0.82, D: 0.70 }, D: { C: 0.70, D: 0.80 } },
            chainRoles: { C: 'receptor', D: 'peptide' },
            rank: 1,
            seed: 42,
            sample: 1,
        });

        // Direct unit checks on resolveInterfaceMetric & resolveObservationMetadata
        const emptyScalars = { entries: [], source: 'persisted' as const };
        const seed1Ipdae = resolveInterfaceMetric(seed1, emptyScalars as any, 'ipdae', 'Boltz-2');
        expect(seed1Ipdae?.value).toBeCloseTo(0.884, 3);
        expect(seed1Ipdae?.unit).toBe('0–1');
        expect(seed1Ipdae?.direction).toBe('Higher is better');
        expect(seed1Ipdae?.producer).toBe('Boltz-2');
        expect(resolveInterfaceMetric(seed2, emptyScalars as any, 'ipdae', 'Boltz-2')).toBeNull();

        const rank1Obs = resolveObservationMetadata(rank1, jobA);
        expect(rank1Obs.roleLabel).toBe('Refold');
        expect(rank1Obs.parentRef).toBe('origin-backbone-9');
        expect(rank1Obs.linked).toBe(true);
        const rank2Obs = resolveObservationMetadata(rank2, jobA);
        expect(rank2Obs.roleLabel).toBe('Refold');
        expect(rank2Obs.parentRef).toBeNull();
        expect(rank2Obs.linked).toBe(false);

        const renderWorkspace = (job: Job, designs: Design[], selectedDesignId: string) => (
            <StructurePredictionWorkspace
                job={job}
                designs={designs}
                totalDesigns={designs.length}
                selectedDesignId={selectedDesignId}
                onSelectDesign={() => {}}
                onOpenStructure={() => {}}
                onCompare={() => {}}
                operationIds={[]}
                onOperationToggle={() => {}}
            />
        );

        // 1. Mount Parent A with rank1 selected
        await mountElement(renderWorkspace(jobA, [rank1, rank2], 'design-rank1'));
        let body = textOf(activeTree!.root);
        expect(body).toContain('Protenix');
        expect(body).toContain('1 parent (2 alternatives)');
        expect(body).toContain('0.842');
        expect(body).toContain('0.785');
        expect(body).toContain('0.81');
        expect(body).toContain('BinderA');
        expect(body).toContain('TargetB');
        expect(body).toContain('Refold');
        expect(body).toContain('Explicit parent:  origin-backbone-9');

        const wb1 = activeTree!.root.findByProps({ 'data-workbench-mock': 'true' });
        expect(wb1.props['data-structure-url']).toBe('/api/designs/design-rank1/pdb');
        expect(wb1.props['data-document-id']).toBe('doc-rank1');
        expect(wb1.props['data-sha']).toBe('1'.repeat(64));
        expect(wb1.props['data-format']).toBe('cif');

        const plot1 = activeTree!.root.findByProps({ 'data-plotly-mock': 'true' });
        const plot1Rev = plot1.props['data-datarevision'];
        expect(plot1Rev).toContain('job-protenix:design-rank1');
        expect(plot1.props['data-trace-names']).toContain('BinderA');

        const dlLinks1 = activeTree!.root.findAllByType('a').map((a) => String(a.props.href ?? ''));
        expect(dlLinks1.some((h) => h.includes('job-protenix') && h.includes('design-rank1'))).toBe(true);

        // 2. Switch to rank2 within Parent A
        await act(async () => {
            activeTree!.update(
                <MemoryRouter initialEntries={['/']}>
                    <QueryClientProvider client={queryClient}>
                        <ThemeProvider>{renderWorkspace(jobA, [rank1, rank2], 'design-rank2')}</ThemeProvider>
                    </QueryClientProvider>
                </MemoryRouter>,
            );
        });
        await flush(6);
        body = textOf(activeTree!.root);
        expect(body).toContain('0.614');
        expect(body).toContain('0.531');
        expect(body).toContain('0.59');
        expect(body).toContain('Parent link: unlinked');
        expect(body).not.toContain('origin-backbone-9');
        // Verify summary score strip switched cleanly to rank2 (not rank1)
        const summaryStrip2 = activeTree!.root.findByProps({ 'aria-label': 'Selected prediction confidence' });
        const stripText2 = textOf(summaryStrip2);
        expect(stripText2).toContain('0.614');
        expect(stripText2).toContain('0.531');
        expect(stripText2).not.toContain('0.842');
        expect(stripText2).not.toContain('0.785');

        const wb2 = activeTree!.root.findByProps({ 'data-workbench-mock': 'true' });
        expect(wb2.props['data-structure-url']).toBe('/api/designs/design-rank2/pdb');
        expect(wb2.props['data-document-id']).toBe('doc-rank2');
        expect(wb2.props['data-sha']).toBe('2'.repeat(64));

        const plot2 = activeTree!.root.findByProps({ 'data-plotly-mock': 'true' });
        expect(plot2.props['data-datarevision']).toContain('job-protenix:design-rank2');
        expect(plot2.props['data-datarevision']).not.toBe(plot1Rev);

        // 3. Switch parent job entirely from Parent A (Protenix) to Parent B (Boltz-2, seed1)
        await act(async () => {
            activeTree!.update(
                <MemoryRouter initialEntries={['/']}>
                    <QueryClientProvider client={queryClient}>
                        <ThemeProvider>{renderWorkspace(jobB, [seed1, seed2], 'design-seed1')}</ThemeProvider>
                    </QueryClientProvider>
                </MemoryRouter>,
            );
        });
        await flush(6);
        body = textOf(activeTree!.root);
        expect(body).toContain('Boltz-2');
        expect(body).toContain('0.912');
        expect(body).toContain('0.884');
        expect(body).toContain('ReceptorC');
        expect(body).toContain('PeptideD');
        expect(body).not.toContain('BinderA');
        expect(body).not.toContain('TargetB');
        expect(body).not.toContain('0.614');
        expect(body).not.toContain('0.531');

        const wb3 = activeTree!.root.findByProps({ 'data-workbench-mock': 'true' });
        expect(wb3.props['data-structure-url']).toBe('/api/designs/design-seed1/pdb');
        expect(wb3.props['data-document-id']).toBe('doc-seed1');
        expect(wb3.props['data-sha']).toBe('3'.repeat(64));
        expect(wb3.props['data-format']).toBe('pdb');

        const plot3 = activeTree!.root.findByProps({ 'data-plotly-mock': 'true' });
        expect(plot3.props['data-datarevision']).toContain('job-boltz:design-seed1');
        expect(plot3.props['data-trace-names']).toContain('ReceptorC');
        expect(plot3.props['data-trace-names']).not.toContain('BinderA');

        const dlLinks3 = activeTree!.root.findAllByType('a').map((a) => String(a.props.href ?? ''));
        expect(dlLinks3.some((h) => h.includes('job-boltz') && h.includes('design-seed1'))).toBe(true);
        expect(dlLinks3.some((h) => h.includes('job-protenix'))).toBe(false);

        // 4. Switch to seed2 (has ipSAE 0.703, complex_ipde 4.1 A, NO ipDAE -> never fabricates ipDAE)
        await act(async () => {
            activeTree!.update(
                <MemoryRouter initialEntries={['/']}>
                    <QueryClientProvider client={queryClient}>
                        <ThemeProvider>{renderWorkspace(jobB, [seed1, seed2], 'design-seed2')}</ThemeProvider>
                    </QueryClientProvider>
                </MemoryRouter>,
            );
        });
        await flush(6);
        const summaryStrip4 = activeTree!.root.findByProps({ 'aria-label': 'Selected prediction confidence' });
        const stripText4 = textOf(summaryStrip4);
        expect(stripText4).toContain('0.703');
        expect(stripText4).not.toContain('0.884');
        expect(stripText4).not.toContain('ipDAE');
    });

    it('keeps scalar-only alternatives readable without drawing a chain-pair matrix or empty ConfidenceProfile', async () => {
        api.defaults.adapter = async (config) => {
            const url = String(config.url ?? '');
            if (url.endsWith('/confidence-artifacts')) {
                return { config, data: { artifacts: [] }, status: 200, statusText: 'OK', headers: {} };
            }
            return { config, data: {}, status: 200, statusText: 'OK', headers: {} };
        };
        const job = makePredictionJob('job-scalar', 'esmfold2', 'ESMFold2 Scalar Job', { A: 'MonomerA' });
        const scalarDesign = makeDesign({
            id: 'design-scalar-1',
            jobId: 'job-scalar',
            name: 'esm_scalar_only',
            modelId: 'esmfold2',
            pdbPath: 'esm/scalar.cif',
            docId: 'doc-scalar',
            sha: '5'.repeat(64),
            plddt: 0.87,
            ptm: 0.79,
            iptm: 0.72,
            ipsae: 0.684,
            ipdae: 0.641,
        });

        await mountElement(
            <StructurePredictionWorkspace
                job={job}
                designs={[scalarDesign]}
                totalDesigns={1}
                selectedDesignId="design-scalar-1"
                onSelectDesign={() => {}}
                onOpenStructure={() => {}}
                onCompare={() => {}}
                operationIds={[]}
                onOperationToggle={() => {}}
            />,
        );
        const body = textOf(activeTree!.root);
        expect(body).toContain('0.684');
        expect(body).toContain('0.641');
        expect(body).toContain('Scalar summary only');
        expect(activeTree!.root.findAllByProps({ 'data-testid': 'spw-scalar-only-note' })).toHaveLength(1);
        expect(activeTree!.root.findAllByProps({ 'data-plotly-mock': 'true' })).toHaveLength(0);
        // No chain-pair matrix table rendered (only the predictions list table exists)
        const matrixTables = activeTree!.root.findAllByProps({ className: 'spw-matrix' });
        expect(matrixTables).toHaveLength(0);
    });
});

describe('Defect D8: Multi-model Adopt whole molecular recipe preserves model_number:id selection and bond remapping', () => {
    const multiModelRecipe: ContinuationRecipe = {
        complex_components: [
            { id: 'A', type: 'protein', sequence: 'MAAAA', name: 'Model1_A' },
            { id: 'B', type: 'protein', sequence: 'MBBBB', name: 'Model1_B' },
            { id: 'L1', type: 'ligand', ccd: 'ATP', name: 'ATP_M1' },
            { id: 'A', type: 'protein', sequence: 'MCCCC', name: 'Model2_A' },
            { id: 'B', type: 'protein', sequence: 'MDDDD', name: 'Model2_B' },
            { id: 'L2', type: 'ligand', ccd: 'GTP', name: 'GTP_M2' },
        ],
        entries: [
            { id: 'A', type: 'protein', model_number: 1 },
            { id: 'B', type: 'protein', model_number: 1 },
            { id: 'L1', type: 'ligand', model_number: 1 },
            { id: 'A', type: 'protein', model_number: 2 },
            { id: 'B', type: 'protein', model_number: 2 },
            { id: 'L2', type: 'ligand', model_number: 2 },
        ],
        covalent_bonds: [
            { left_entity: 1, left_position: 1, left_atom: 'SG', right_entity: 3, right_position: 1, right_atom: 'C1' },
            { left_entity: 4, left_position: 2, left_atom: 'SG', right_entity: 6, right_position: 1, right_atom: 'C2' },
        ],
        unresolved: [],
    };

    const continuationChains = [
        { id: 'A', model_number: 1, sequence: 'MAAAA', length: 5 },
        { id: 'B', model_number: 1, sequence: 'MBBBB', length: 5 },
        { id: 'A', model_number: 2, sequence: 'MCCCC', length: 5 },
        { id: 'B', model_number: 2, sequence: 'MDDDD', length: 5 },
    ];

    it('keys ContinuationVerificationSection adopt-recipe options by model_number:id', async () => {
        const onAdopt = vi.fn();
        await mountElement(
            <ContinuationVerificationSection
                continuationChains={continuationChains}
                continuationRecipe={multiModelRecipe}
                continuationChain="1:A"
                onClear={() => {}}
                onSelectChain={() => {}}
                onAdoptRecipe={onAdopt}
            />,
        );
        const adoptSelect = activeTree!.root.findByProps({ 'aria-label': 'Adopt native molecular recipe' });
        const optionValues = adoptSelect.findAllByType('option').map((o) => o.props.value);
        expect(optionValues).toEqual(['', '1:A', '1:B', '2:A', '2:B']);

        await act(async () => {
            adoptSelect.props.onChange({ target: { value: '2:A' } });
        });
        expect(onAdopt).toHaveBeenCalledWith('2:A');
    });

    it('adopts exact Model 2 chain, partner chains, ligands, and remapped covalent bonds in useStructurePredictionController', async () => {
        api.defaults.adapter = async (config) => ({
            config,
            data: { gpus: [], targets: [], status: 'ready', enabled: false },
            status: 200,
            statusText: 'OK',
            headers: {},
        });

        let latestController: ReturnType<typeof useStructurePredictionController> | null = null;
        function Harness({ recipe, chains }: { recipe: ContinuationRecipe; chains: typeof continuationChains }) {
            latestController = useStructurePredictionController({
                initialValues: {
                    pred_method: 'protenix',
                    sequence: 'MAAAA',
                    _continuation_recipe: recipe,
                    _continuation_chains: chains,
                    _continuation_chain: '1:A',
                    _continuation_source: { design_id: 'd-multi', model_number: 1, chain_id: 'A' },
                    source_structure: { design_id: 'd-multi', model_number: 1, chain_id: 'A' },
                },
            });
            return <div data-seq={latestController.sequence} />;
        }

        await mountElement(<Harness recipe={multiModelRecipe} chains={continuationChains} />);
        expect(latestController).not.toBeNull();

        // 1. Adopt Model 2 chain A (shared id 'A' with Model 1)
        await act(async () => {
            latestController!.handleAdoptContinuationRecipe('2:A');
        });
        await flush(2);
        expect(latestController!.sequence).toBe('MCCCC');
        expect(latestController!.primaryChainId).toBe('A');
        expect(latestController!.primaryChemistry.sequence).toBe('MCCCC');
        expect(latestController!.continuationChain).toBe('2:A');
        expect(latestController!.ligands.map((l) => l.sequence ?? l.ccd)).toEqual(['MDDDD', 'GTP']);
        expect(latestController!.ligands.some((l) => l.sequence === 'MBBBB' || l.ccd === 'ATP')).toBe(false);
        expect(latestController!.protenixBonds).toHaveLength(1);
        expect(latestController!.protenixBonds![0]).toMatchObject({
            left_entity: 1,
            left_position: 2,
            right_entity: 3,
            right_atom: 'C2',
        });

        // 2. Adopt Model 2 chain B as primary (verify bond ordinals stay valid non-zero!)
        await act(async () => {
            latestController!.handleAdoptContinuationRecipe('2:B');
        });
        await flush(2);
        expect(latestController!.sequence).toBe('MDDDD');
        expect(latestController!.primaryChainId).toBe('B');
        expect(latestController!.continuationChain).toBe('2:B');
        expect(latestController!.ligands.map((l) => l.sequence ?? l.ccd)).toEqual(['MCCCC', 'GTP']);
        expect(latestController!.protenixBonds).toHaveLength(1);
        expect(latestController!.protenixBonds![0].left_entity).toBeGreaterThan(0);
        expect(latestController!.protenixBonds![0].right_entity).toBeGreaterThan(0);

        // 3. Colon-containing chain ID (e.g. model 2, id 'A:3') parses on first colon cleanly
        await act(async () => { activeTree?.unmount(); });
        activeTree = undefined;
        const colonRecipe: ContinuationRecipe = {
            complex_components: [
                { id: 'A:3', type: 'protein', sequence: 'MGGGG', name: 'M1_Colon' },
                { id: 'A:3', type: 'protein', sequence: 'MWWWW', name: 'M2_Colon' },
            ],
            entries: [
                { id: 'A:3', type: 'protein', model_number: 1 },
                { id: 'A:3', type: 'protein', model_number: 2 },
            ],
            covalent_bonds: [],
            unresolved: [],
        };
        const colonChains = [
            { id: 'A:3', model_number: 1, sequence: 'MGGGG', length: 5 },
            { id: 'A:3', model_number: 2, sequence: 'MWWWW', length: 5 },
        ];
        await mountElement(<Harness recipe={colonRecipe} chains={colonChains} />);
        await act(async () => {
            latestController!.handleAdoptContinuationRecipe('2:A:3');
        });
        await flush(2);
        expect(latestController!.sequence).toBe('MWWWW');
        expect(latestController!.primaryChainId).toBe('A:3');
        expect(latestController!.continuationChain).toBe('2:A:3');
    });
});
