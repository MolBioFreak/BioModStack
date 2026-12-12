import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { mountedApplicationBase, mountedApplicationPath, sourceResultReturn } from '../../src/lib/sourceResultReturn';
import { useResultsCoreState } from '../../src/features/results/hooks/useResultsCoreState';
import { BinderResultFamily } from '../../src/components/BinderResultFamily';
import * as binderResultFamilyLib from '../../src/lib/binderResultFamily';
import { ConformationalMappingLauncher } from '../../src/components/conformationalMapping/ConformationalMappingLauncher';
import { ConformationalMappingViewer } from '../../src/components/conformationalMapping/ConformationalMappingViewer';
import MDResultsPane from '../../src/components/MDResultsPane';
import { api, type Job } from '../../src/lib/api';
import type {
    CmResults,
    CmSource,
    CmStatus,
} from '../../src/components/conformationalMapping/conformationalMappingApi';

vi.mock('../../src/structureViewer/StructureWorkbench', () => ({
    StructureWorkbench: () => <div data-mock-workbench="true" />,
}));
vi.mock('../../src/components/MolstarViewer', () => ({
    default: () => <div data-mock-molstar="true" />,
}));
vi.mock('../../src/components/InspectablePlot', () => ({
    InspectablePlot: ({ figureLabel }: { figureLabel: string }) => <div data-mock-plot={figureLabel} />,
}));
vi.mock('../../src/components/CohortAnalytics', () => ({
    CohortPlot: ({ label }: { label: string }) => <div data-mock-cohort-plot={label} />,
}));
vi.mock('../../src/components/InlineStatsToolkitEmbed', () => ({
    InlineStatsToolkitEmbed: ({ runId }: { runId: string }) => <div data-mock-stats-embed={runId} />,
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

const SHA_A = 'a'.repeat(64);
const SHA_B = 'b'.repeat(64);
const SHA_C = 'c'.repeat(64);
const SHA_D = 'd'.repeat(64);
const REQ_UUID = '11111111-1111-4111-8111-111111111111';
const X0_REQ_UUID = '22222222-2222-4222-8222-222222222222';
const PARENT_JOB_UUID = '33333333-3333-4333-8333-333333333333';
const LINEAGE_ROOT_UUID = '44444444-4444-4444-8444-444444444444';
const MD_JOB_UUID = '55555555-5555-4555-8555-555555555555';

const textOf = (node: ReactTestInstance): string =>
    node.children.map((child) => (typeof child === 'string' ? child : textOf(child))).join(' ');

const flush = async (ms = 20) => {
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, ms));
    });
};

const makeQueryClient = () =>
    new QueryClient({
        defaultOptions: {
            queries: { retry: false, staleTime: 0 },
            mutations: { retry: false },
        },
    });

let renderer: ReactTestRenderer | null = null;
const originalHref = window.location.href;

const setWindowPath = (pathname: string) => {
    window.history.replaceState({}, '', pathname);
};

beforeEach(() => {
    window.localStorage.clear();
    setWindowPath('/');
});

afterEach(() => {
    if (renderer) {
        act(() => {
            renderer!.unmount();
        });
        renderer = null;
    }
    vi.restoreAllMocks();
    window.history.replaceState({}, '', originalHref);
});

// ---------------------------------------------------------------------------
// Defect D13: Mount-relative /bms/ subpath return & URL selector hygiene
// ---------------------------------------------------------------------------

describe('Defect D13: mount-relative /bms/ subpath handling and selector hygiene', () => {
    it('detects mountedApplicationBase across /bms/ routes and avoids double-prefixing in mountedApplicationPath', () => {
        setWindowPath('/bms/designs/job-123');
        expect(mountedApplicationBase()).toBe('/bms/');
        setWindowPath('/bms/conformational-mapping');
        expect(mountedApplicationBase()).toBe('/bms/');
        setWindowPath('/bms/submit');
        expect(mountedApplicationBase()).toBe('/bms/');
        setWindowPath('/designs/job-123');
        expect(mountedApplicationBase()).toBe('/');

        expect(mountedApplicationPath('/designs/job-1', '/bms/')).toBe('/bms/designs/job-1');
        expect(mountedApplicationPath('/bms/designs/job-1', '/bms/')).toBe('/bms/designs/job-1');
        expect(mountedApplicationPath('/designs/job-1', '/')).toBe('/designs/job-1');

        expect(sourceResultReturn('/bms/designs/parent-1?design_id=d1', '/bms/')).toBe('/designs/parent-1?design_id=d1');
        expect(sourceResultReturn('/designs/parent-1?design_id=d1', '/bms/')).toBe('/designs/parent-1?design_id=d1');
        expect(sourceResultReturn('https://evil.example/designs/parent-1', '/bms/')).toBeNull();
        expect(sourceResultReturn('//evil.example/designs/parent-1', '/bms/')).toBeNull();
    });

    it('resolves safeReturnTo under /bms/ and clears stale artifact/model/native params in selectDesign', async () => {
        setWindowPath('/bms/designs/child-job');
        const captured: { safeReturnTo: string | null; selectDesign?: (id: string) => void; search: string } = {
            safeReturnTo: null,
            search: '',
        };
        const Harness = () => {
            const loc = useLocation();
            const state = useResultsCoreState({ jobId: 'child-job' });
            captured.safeReturnTo = state.safeReturnTo;
            captured.selectDesign = state.selectDesign;
            captured.search = loc.search;
            return <div data-return={state.safeReturnTo ?? ''} />;
        };
        const qc = makeQueryClient();
        await act(async () => {
            renderer = create(
                <QueryClientProvider client={qc}>
                    <MemoryRouter initialEntries={['/designs/child-job?design_id=d1&artifact_id=a1&target_state=s1&model_number=2&native_candidate=nc1&native_scope=ns1&return_to=%2Fbms%2Fdesigns%2Fparent-job%3Fdesign_id%3Dp1']}>
                        <Routes>
                            <Route path="/designs/:jobId" element={<Harness />} />
                        </Routes>
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });
        await flush();
        expect(captured.safeReturnTo).toBe('/designs/parent-job?design_id=p1');

        await act(async () => {
            captured.selectDesign?.('d2');
        });
        const afterParams = new URLSearchParams(captured.search);
        expect(afterParams.get('design_id')).toBe('d2');
        expect(afterParams.get('artifact_id')).toBeNull();
        expect(afterParams.get('target_state')).toBeNull();
        expect(afterParams.get('model_number')).toBeNull();
        expect(afterParams.get('native_candidate')).toBeNull();
        expect(afterParams.get('native_scope')).toBeNull();
    });

    it('prefixes BinderResultFamily links cleanly under /bms/ without double-prefixing', async () => {
        setWindowPath('/bms/designs/bc2-root?design_id=d1');
        vi.spyOn(binderResultFamilyLib, 'fetchBinderResultFamily').mockResolvedValue([]);
        vi.spyOn(binderResultFamilyLib, 'fetchBinderCandidateData').mockResolvedValue({
            candidates: [
                {
                    key: 'seq-1',
                    family: 'bb-001',
                    variant: 'seq_v1',
                    length: 84,
                    href: '/designs/seq-job-1',
                    attempts: [{ id: 'a1' }],
                },
                {
                    key: 'seq-2',
                    family: 'bb-001',
                    variant: 'seq_v2',
                    length: 84,
                    href: '/bms/designs/seq-job-2',
                    attempts: [{ id: 'a2' }],
                },
            ],
        } as never);
        const qc = makeQueryClient();
        await act(async () => {
            renderer = create(
                <QueryClientProvider client={qc}>
                    <BinderResultFamily
                        jobId="bc2-root"
                        candidate={{
                            native_record: { stage: 'trajectory', design: 'bb-001' },
                        } as never}
                    />
                </QueryClientProvider>,
            );
        });
        await flush(30);
        const anchors = renderer!.root.findAllByType('a');
        expect(anchors.length).toBe(2);
        expect(anchors[0].props.href).toBe('/bms/designs/seq-job-1');
        expect(anchors[1].props.href).toBe('/bms/designs/seq-job-2');
        for (const anchor of anchors) {
            expect(String(anchor.props.href).includes('/bms/bms/')).toBe(false);
        }
    });
});

// ---------------------------------------------------------------------------
// Defect D9: CM Launcher BMS-artifact intake (?source_structure= & ?return_to=)
// ---------------------------------------------------------------------------

describe('Defect D9: ConformationalMappingLauncher BMS-artifact handoff', () => {
    const makeRegisteredSource = (sourceId: string, modelNumber: number, sha: string): CmSource => ({
        source_id: sourceId,
        source_kind: 'structure_artifact',
        format: 'mmcif',
        sha256: sha,
        bytes: 1024,
        created_at: '2026-12-12T00:00:00Z',
        metadata: {
            label: `Binder Model ${modelNumber}`,
            source_job_id: PARENT_JOB_UUID,
            source_artifact_id: 'art-multi-1',
            model_number: modelNumber,
            lineage_root_job_id: LINEAGE_ROOT_UUID,
        },
        authority_receipt: {
            authority_kind: 'bms_structure_source',
            payload: {
                source_job_id: PARENT_JOB_UUID,
                source_artifact_id: 'art-multi-1',
                model_number: modelNumber,
            },
        },
    });

    it('registers ?source_structure= without re-upload, switches models cleanly, and returns via ?return_to=', async () => {
        setWindowPath('/bms/conformational-mapping');
        const postSpy = vi.spyOn(api, 'post').mockImplementation(async (url: string, body?: unknown) => {
            if (url === '/api/conformational-mapping/sources/from-structure') {
                const rec = (body as { source_structure?: { model_number?: number } })?.source_structure;
                const modelNum = rec?.model_number ?? 1;
                const src = makeRegisteredSource(`src-model-${modelNum}`, modelNum, modelNum === 2 ? SHA_B : SHA_A);
                return { data: src } as never;
            }
            throw new Error(`Unexpected api.post ${url}`);
        });
        vi.spyOn(api, 'get').mockImplementation(async () => ({ data: [] }) as never);

        let currentLocation = '';
        let triggerNavigate: ((to: string) => void) | null = null;
        const LocationProbe = () => {
            const loc = useLocation();
            const nav = useNavigate();
            currentLocation = `${loc.pathname}${loc.search}`;
            triggerNavigate = (to: string) => nav(to);
            return null;
        };

        const model1Param = encodeURIComponent(JSON.stringify({
            kind: 'native_document',
            job_id: PARENT_JOB_UUID,
            artifact_id: 'art-multi-1',
            model_number: 1,
            label: 'Binder Model 1',
        }));
        const model2Param = encodeURIComponent(JSON.stringify({
            kind: 'native_document',
            job_id: PARENT_JOB_UUID,
            artifact_id: 'art-multi-1',
            model_number: 2,
            label: 'Binder Model 2',
        }));
        const returnToParam = encodeURIComponent(`/bms/designs/${PARENT_JOB_UUID}?artifact_id=art-multi-1`);
        const qc = makeQueryClient();
        const stubServices = {
            listSources: vi.fn(async () => []),
            getSource: vi.fn(async (id: string) => makeRegisteredSource(id, id.endsWith('2') ? 2 : 1, id.endsWith('2') ? SHA_B : SHA_A)),
            listReusableRuns: vi.fn(async () => []),
        };

        await act(async () => {
            renderer = create(
                <QueryClientProvider client={qc}>
                    <MemoryRouter initialEntries={[`/conformational-mapping?source_structure=${model1Param}&return_to=${returnToParam}`]}>
                        <LocationProbe />
                        <Routes>
                            <Route
                                path="/conformational-mapping"
                                element={<ConformationalMappingLauncher services={stubServices as never} />}
                            />
                            <Route path="/designs/:jobId" element={<div data-returned-page="true" />} />
                        </Routes>
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });
        await flush(40);

        expect(postSpy).toHaveBeenCalledWith(
            '/api/conformational-mapping/sources/from-structure',
            expect.objectContaining({
                source_structure: expect.objectContaining({ job_id: PARENT_JOB_UUID, model_number: 1 }),
            }),
            expect.anything(),
        );
        const handoffSection = renderer!.root.find((n) => n.props['data-bms-cm-source-handoff'] === 'ready');
        expect(textOf(handoffSection)).toContain('src-model-1');
        expect(textOf(handoffSection)).toContain('Model 1');
        expect(textOf(handoffSection)).toContain(SHA_A.slice(0, 12));

        // Switch to Model 2 and confirm handle updates cleanly without leaking Model 1.
        await act(async () => {
            triggerNavigate!(`/conformational-mapping?source_structure=${model2Param}&return_to=${returnToParam}`);
        });
        await flush(40);
        const handoffSection2 = renderer!.root.find((n) => n.props['data-bms-cm-source-handoff'] === 'ready');
        expect(textOf(handoffSection2)).toContain('src-model-2');
        expect(textOf(handoffSection2)).toContain('Model 2');
        expect(textOf(handoffSection2)).not.toContain('src-model-1');

        // Return to source result navigates back to router-relative /designs/<parent>?artifact_id=art-multi-1.
        const returnBtn = renderer!.root.find((n) => n.props['data-testid'] === 'cm-launcher-return-to-source');
        await act(async () => {
            returnBtn.props.onClick();
        });
        await flush(20);
        expect(currentLocation).toBe(`/designs/${PARENT_JOB_UUID}?artifact_id=art-multi-1`);
    });
});

// ---------------------------------------------------------------------------
// R2.03: MDResultsPane preparation vs production separation & frame-0 retention
// ---------------------------------------------------------------------------

describe('R2.03: MDResultsPane preparation vs production separation and frame-0 retention', () => {
    it('surfaces intended parent reference, consumed start, prep displacement vs stationary drift, timeline anomalies, and convergence frame-0 note', async () => {
        vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
            if (url.endsWith(`/api/molecular-dynamics/runs/${MD_JOB_UUID}`)) {
                return {
                    data: {
                        schema: 'bms.md.run-detail.v1',
                        job_id: MD_JOB_UUID,
                        phase: 'completed',
                        job_status: 'completed',
                        queue_status: 'completed',
                        engine: 'gromacs',
                        chemistry: { profile_id: 'amber_ff19sb_opc_protein_v1' },
                        simulated_time_ps: 100,
                        requested_time_ps: 100,
                        state_version: 2,
                        controls_blocked: false,
                        allowed_actions: [],
                        checkpoints: [],
                        replicas: [{ id: 'r0', replica_index: 0, attempt: 1, state: 'completed', retry_eligible: false }],
                    },
                } as never;
            }
            if (url.endsWith(`/api/jobs/${MD_JOB_UUID}/md/summary`)) {
                return {
                    data: {
                        job_id: MD_JOB_UUID,
                        status: 'completed',
                        dynamics_state: 'completed',
                        analysis_state: 'completed',
                        replica_count: 1,
                        artifact_count: 2,
                        replicas: [
                            {
                                replica: 0,
                                status: 'completed',
                                engine: { name: 'GROMACS', version: '2024.4', platform: 'CUDA' },
                                performance: {},
                            },
                        ],
                        trajectory_playback: { supported: false, reason: 'test' },
                    },
                } as never;
            }
            if (url.endsWith(`/api/jobs/${MD_JOB_UUID}/md/artifacts`)) {
                return { data: { schema: 'bms.md.artifacts.v1', job_id: MD_JOB_UUID, source: 'manifest', bounded: true, artifacts: [] } } as never;
            }
            if (url.includes(`/api/jobs/${MD_JOB_UUID}/md/analysis`)) {
                return {
                    data: {
                        schema: 'bms.md.analysis-report-set.v1',
                        job_id: MD_JOB_UUID,
                        status: 'completed',
                        bounded: true,
                        retry: { active: false, eligible: false, reason: 'already_complete' },
                        replica_states: [{ replica: 0, status: 'completed' }],
                        ensemble: {
                            statistical_unit: 'replica',
                            frame_pooling: false,
                            completed_replicas: 1,
                            mean_of_replica_mean_rmsd_angstrom: 0.0,
                            sample_stdev_of_replica_mean_rmsd_angstrom: null,
                            mean_of_replica_final_rmsd_angstrom: 0.0,
                            sample_stdev_of_replica_final_rmsd_angstrom: null,
                        },
                        evidence: {
                            status: 'insufficient_evidence',
                            reason: 'Single replica.',
                            frames_are_independent_replicates: false,
                        },
                        reports: [
                            {
                                schema: 'bms.md.analysis.v1',
                                replica: 0,
                                status: 'completed',
                                method: 'md_backbone_rmsd_v1',
                                inputs: { trajectory_sha256: SHA_C },
                                summary: { count: 11, min: 0.0, mean: 0.0, max: 0.0, final: 0.0 },
                                points: [
                                    { replica: 0, source_frame: 0, time_ps: 0.0, rmsd_angstrom: 0.0, radius_of_gyration_angstrom: 12.0 },
                                    { replica: 0, source_frame: 1, time_ps: 10.0, rmsd_angstrom: 0.0, radius_of_gyration_angstrom: 12.0 },
                                ],
                                residue_metrics: [],
                            },
                        ],
                        convergence_diagnostics: {
                            status: 'available',
                            stale: false,
                            replicas: [
                                {
                                    replica: 0,
                                    block_sem: 0.0123,
                                    naive_sem: 0.0091,
                                    effective_sample_size: 8.5,
                                    tau_int_frames: 1.4,
                                    equilibrated_after_index: 0,
                                    geweke_z: 0.12,
                                    geweke_p_value: 0.904,
                                    converged: true,
                                    population_frame_count: 13,
                                    diagnostic_frame_count: 12,
                                    diagnostic_omitted_frame_zero: true,
                                    frame_zero_retained_in_population: true,
                                },
                            ],
                        },
                        preparation_vs_production: {
                            schema: 'bms.md.preparation-vs-production.v1',
                            population_denominator_policy: 'retain_frame_zero',
                            frame_zero_retained_in_population: true,
                            intended_reference: {
                                role: 'intended_parent_reference',
                                label: 'Binder Model 2',
                                source_job_id: PARENT_JOB_UUID,
                                source_artifact_id: 'art-model-2',
                                model_number: 2,
                                original_sha256: SHA_A,
                            },
                            consumed_starting_structure: {
                                role: 'consumed_starting_structure',
                                sha256: SHA_B,
                                model_number: 2,
                                relative_path: 'inputs/consumed_start.pdb',
                                differs_from_original_document: true,
                            },
                            protocol_stages: {
                                preparation_stages: [{ name: 'minimization' }, { name: 'nvt' }, { name: 'npt' }],
                                production_stages: [{ name: 'production' }],
                                time_unit: 'ps',
                            },
                            replicas: [
                                {
                                    replica: 0,
                                    fit_selection: 'protein and backbone',
                                    measure_selection: 'protein and backbone',
                                    post_preparation_frame: {
                                        source_frame: 0,
                                        time: 0,
                                        time_unit: 'unknown',
                                        rmsd_to_actual_start_angstrom: 0.0,
                                        rmsd_to_intended_reference_angstrom: 2.5,
                                        retained_in_population: true,
                                    },
                                    preparation_displacement: {
                                        status: 'measured',
                                        value_angstrom: 2.5,
                                        fit_selection: 'protein and backbone',
                                        measure_selection: 'protein and backbone',
                                    },
                                    displacement_to_actual_start: {
                                        status: 'measured',
                                        mean_angstrom: 0.0,
                                        final_angstrom: 0.0,
                                        fit_selection: 'protein and backbone',
                                        measure_selection: 'protein and backbone',
                                    },
                                    displacement_to_intended_reference: {
                                        status: 'measured',
                                        mean_angstrom: 2.5,
                                        final_angstrom: 2.5,
                                        fit_selection: 'protein and backbone',
                                        measure_selection: 'protein and backbone',
                                    },
                                    production_drift: {
                                        basis: 'post_preparation_frame_0',
                                        stationary: true,
                                        slope_angstrom_per_time_unit: 0.0,
                                        net_change_angstrom: 0.0,
                                        max_excursion_from_start_angstrom: 0.0,
                                    },
                                    timeline: {
                                        time_unit: 'unknown',
                                        time_unit_known: false,
                                        ordered_by: 'declared_timestamp',
                                        timeline_from_file_order: false,
                                        population_frame_count: 11,
                                        diagnostic_frame_count: 10,
                                        frame_zero_retained: true,
                                        diagnostic_omitted_frame_zero: true,
                                        segment_count: 2,
                                        restart_count: 1,
                                        out_of_order_timestamps: true,
                                        duplicate_timestamp_count: 1,
                                        gap_count: 1,
                                        reported_duration: null,
                                        omissions: [
                                            {
                                                scope: 'timeline_interval',
                                                reason: 'sampling_gap',
                                                omitted_count: 1,
                                                population_denominator_changed: false,
                                            },
                                        ],
                                    },
                                },
                            ],
                        },
                    },
                } as never;
            }
            throw new Error(`Unexpected api.get ${url}`);
        });

        const qc = makeQueryClient();
        await act(async () => {
            renderer = create(
                <QueryClientProvider client={qc}>
                    <MemoryRouter initialEntries={[`/designs/${MD_JOB_UUID}`]}>
                        <MDResultsPane jobId={MD_JOB_UUID} />
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });
        await flush(40);

        const prepSection = renderer!.root.find((n) => n.props['data-bms-md-prep-prod'] === 'true');
        const prepText = textOf(prepSection);
        expect(prepText).toContain('Preparation vs. production separation');
        expect(prepText).toContain('minimization, nvt, npt');
        expect(prepText).toContain('Differs from original document');
        expect(prepText).toContain(PARENT_JOB_UUID);
        expect(prepText).toContain('t = 0 retained · 11 population frames');
        expect(prepText).toContain('2.500 Å');
        expect(prepText).toContain('Stationary');
        expect(prepText).toContain('unknown time unit');
        expect(prepText).toContain('1 restart(s)');
        expect(prepText).toContain('1 gap(s)');
        expect(prepText).toContain('1 duplicate timestamp(s)');
        expect(prepText).toContain('out-of-order timestamps');
        expect(prepText).toContain('population denominator unchanged');

        const convNote = renderer!.root.find((n) => n.props['data-bms-md-convergence-frame-zero-note'] === 'true');
        expect(textOf(convNote)).toContain('frame 0 remains retained');
    });
});

// ---------------------------------------------------------------------------
// R2.03 + R2.21: ConformationalMappingViewer sampling basis & related source
// ---------------------------------------------------------------------------

describe('R2.03 + R2.21: ConformationalMappingViewer sampling basis and related source reopen', () => {
    const makeCmServices = (mode: 'equilibrium' | 'endpoints' | 'rollout') => {
        const isProp = mode !== 'equilibrium';
        const status: CmStatus = {
            request_id: REQ_UUID,
            job_id: REQ_UUID,
            backend: 'bioemu2_ensemble',
            status: 'completed',
            job_status: 'completed',
            result_contract_id: 'conformational_mapping_bioemu2_v1',
            progress: { completed_coordinates: 1, expected_coordinates: 1 },
            failure_receipt: null,
            retry_eligible: false,
            run_record: null,
        } as unknown as CmStatus;
        const backendCoords = isProp
            ? {
                backend: 'bioemu2_ensemble',
                target_id: 'target-1',
                ordered_seed: 42,
                sample_index: 0,
                sampling_kind: 'propagation',
                propagation_mode: mode,
                x0_index: 0,
                x0_source_sha256: SHA_B,
                x0_candidate_id: 'x0-cand-7',
                lag_time_ns: 10,
                step_index: mode === 'rollout' ? 2 : 1,
                time_ns: mode === 'rollout' ? 20 : 10,
            }
            : {
                backend: 'bioemu2_ensemble',
                target_id: 'target-1',
                ordered_seed: 42,
                sample_index: 0,
            };
        const results: CmResults = {
            request_id: REQ_UUID,
            result_contract_id: 'conformational_mapping_bioemu2_v1',
            artifacts: [
                {
                    artifact_id: 'art-cand-1',
                    candidate_id: 'cand-1',
                    role: 'authoritative_cif',
                    relative_path: 'native/runs/cand-1.cif',
                    sha256: SHA_D,
                    bytes: 512,
                    media_type: 'chemical/x-mmcif',
                    metadata: {},
                },
            ],
            records: [
                {
                    type: 'ensemble',
                    key: 'primary',
                    sha256: SHA_A,
                    payload: {
                        schema_name: 'cm_ensemble',
                        schema_version: 1,
                        request_id: REQ_UUID,
                        request_sha256: SHA_A,
                        source_snapshot_sha256: SHA_B,
                        backend: 'bioemu2_ensemble',
                        runtime_identity: 'bioemu2-v1',
                        container_digest: SHA_C,
                        checkpoint_sha256: SHA_D,
                        feature_policy_sha256: SHA_A,
                        native_manifest_sha256: SHA_B,
                        expected_cardinality: 1,
                        expected_coordinates: [backendCoords],
                        terminal_status: 'complete',
                        warnings: [],
                        omissions: [],
                        ...(isProp
                            ? {
                                sampling_kind: 'propagation',
                                propagation: {
                                    propagation_mode: mode,
                                    lag_time_ns: 10,
                                    rollout_steps: mode === 'rollout' ? 2 : 1,
                                    x0_sources: [
                                        {
                                            x0_index: 0,
                                            source_id: 'x0-handle-1',
                                            content_sha256: SHA_B,
                                            x0_candidate_id: 'x0-cand-7',
                                            x0_source_request_id: X0_REQ_UUID,
                                            label: 'ubq eq 0',
                                        },
                                    ],
                                },
                            }
                            : {}),
                        candidates: [
                            {
                                candidate_id: 'cand-1',
                                backend_coordinates: backendCoords,
                                authoritative_structure_path: 'native/runs/cand-1.cif',
                                authoritative_structure_sha256: SHA_D,
                                sidecar_paths: [],
                                physicality: { status: 'passed', reason: null, mode: 'high_quality', checked: true },
                            },
                        ],
                    },
                },
                {
                    type: 'frustratometer_summary',
                    key: 'primary',
                    sha256: SHA_C,
                    payload: {
                        schema_name: 'cm_frustratometer_summary',
                        schema_version: 1,
                        status: 'skipped',
                        requiredness: 'disabled',
                        total_candidates: 1,
                        selected_candidate_ids: [],
                        scored_candidate_ids: [],
                        skipped_candidate_ids: ['cand-1'],
                        max_candidates: null,
                        selection_mode: 'all',
                        exclude_physicality_rejected: false,
                    },
                },
            ],
        } as unknown as CmResults;
        return {
            getStatus: vi.fn(async () => status),
            getProgress: vi.fn(async () => ({ request_id: REQ_UUID, status: 'completed', progress: { completed_coordinates: 1, expected_coordinates: 1 }, job_stage: null, job_progress: null })),
            getResults: vi.fn(async () => results),
            getLogs: vi.fn(async () => ''),
            getFailureReceipts: vi.fn(async () => []),
            artifactUrl: (_req: string, aid: string) => `/api/cm/${aid}`,
        };
    };

    it('distinguishes independent draws vs conditional endpoints vs ordered rollout and reopens related source / x0', async () => {
        const jobWithSource = {
            id: REQ_UUID,
            name: 'CM From Binder',
            status: 'completed' as const,
            model_id: 'conformational_mapping',
            mode: 'map',
            params: {},
            created_at: '2026-12-12T00:00:00Z',
            design_count: 0,
            output_dir: null,
            lineage_root_job_id: LINEAGE_ROOT_UUID,
            provenance: {
                source_structure: {
                    job_id: PARENT_JOB_UUID,
                    artifact_id: 'art-multi-1',
                    model_number: 2,
                },
            },
        } as unknown as Job;

        // 1. Independent draws (equilibrium) + reopen parent source
        let lastLoc = '';
        const Probe = () => {
            const loc = useLocation();
            lastLoc = `${loc.pathname}${loc.search}`;
            return null;
        };
        await act(async () => {
            renderer = create(
                <QueryClientProvider client={makeQueryClient()}>
                    <MemoryRouter initialEntries={[`/designs/${REQ_UUID}`]}>
                        <Probe />
                        <Routes>
                            <Route
                                path="/designs/:jobId"
                                element={<ConformationalMappingViewer requestId={REQ_UUID} job={jobWithSource} services={makeCmServices('equilibrium') as never} />}
                            />
                        </Routes>
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });
        await flush(40);
        const eqSection = renderer!.root.find((n) => n.props['data-bms-cm-sampling-provenance'] === 'true');
        expect(eqSection.props['data-cm-sampling-basis']).toBe('independent_draws');
        expect(textOf(eqSection)).toContain('Independent ensemble draws');
        expect(textOf(eqSection)).toContain(PARENT_JOB_UUID);
        const reopenParentBtn = renderer!.root.find((n) => n.props['data-testid'] === 'cm-reopen-related-source');
        await act(async () => {
            reopenParentBtn.props.onClick();
        });
        await flush(20);
        expect(lastLoc).toBe(`/designs/${PARENT_JOB_UUID}?artifact_id=art-multi-1&model_number=2`);
        act(() => { renderer!.unmount(); });
        renderer = null;

        // 2. Conditional single-lag endpoints
        await act(async () => {
            renderer = create(
                <QueryClientProvider client={makeQueryClient()}>
                    <MemoryRouter initialEntries={[`/designs/${REQ_UUID}`]}>
                        <ConformationalMappingViewer requestId={REQ_UUID} job={jobWithSource} services={makeCmServices('endpoints') as never} />
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });
        await flush(40);
        const epSection = renderer!.root.find((n) => n.props['data-bms-cm-sampling-provenance'] === 'true');
        expect(epSection.props['data-cm-sampling-basis']).toBe('conditional_endpoints');
        expect(textOf(epSection)).toContain('Conditional single-lag endpoints');
        act(() => { renderer!.unmount(); });
        renderer = null;

        // 3. Ordered rollout segments + x0 / step 0 provenance + reopen x0 source
        await act(async () => {
            renderer = create(
                <QueryClientProvider client={makeQueryClient()}>
                    <MemoryRouter initialEntries={[`/designs/${REQ_UUID}`]}>
                        <Probe />
                        <Routes>
                            <Route
                                path="/designs/:jobId"
                                element={<ConformationalMappingViewer requestId={REQ_UUID} job={jobWithSource} services={makeCmServices('rollout') as never} />}
                            />
                        </Routes>
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });
        await flush(40);
        const rolloutSection = renderer!.root.find((n) => n.props['data-bms-cm-sampling-provenance'] === 'true');
        expect(rolloutSection.props['data-cm-sampling-basis']).toBe('ordered_rollout_segments');
        expect(textOf(rolloutSection)).toContain('Ordered rollout segments');
        expect(textOf(rolloutSection)).toContain('Starting conformation (x0 / step 0)');
        expect(textOf(rolloutSection)).toContain('x0-handle-1');
        expect(textOf(rolloutSection)).toContain('rollout step 2');
        const reopenX0Btn = renderer!.root.find((n) => n.props['data-testid'] === 'cm-reopen-related-source');
        await act(async () => {
            reopenX0Btn.props.onClick();
        });
        await flush(20);
        expect(lastLoc).toBe(`/designs/${X0_REQ_UUID}?cm_candidate_id=x0-cand-7`);
    });
});
