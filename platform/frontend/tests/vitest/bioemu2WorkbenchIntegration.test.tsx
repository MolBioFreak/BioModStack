import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

import { ConformationalMappingViewer } from '../../src/components/conformationalMapping/ConformationalMappingViewer';
import type { CmBioEmu2RmsfResponse } from '../../src/components/conformationalMapping/BioEmu2RmsfPanel';
import type {
    CmArtifact,
    CmResults,
    CmStatus,
} from '../../src/components/conformationalMapping/conformationalMappingApi';
import type { StructureWorkbenchProps } from '../../src/structureViewer/StructureWorkbench';

const SHA_1 = '1'.repeat(64);
const SHA_2 = '2'.repeat(64);
const SHA_3 = '3'.repeat(64);
const SHA_4 = '4'.repeat(64);
const SHA_5 = '5'.repeat(64);
const SHA_6 = '6'.repeat(64);
const SHA_7 = '7'.repeat(64);
const SHA_8 = '8'.repeat(64);

function LocationProbe() {
    const loc = useLocation();
    return <div data-testid="location-probe">{`${loc.pathname}${loc.search}`}</div>;
}

const flush = async () => {
    for (let i = 0; i < 25; i += 1) {
        await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 0));
        });
    }
};

function makeRolloutFixture() {
    const requestId = '11111111-2222-4333-8444-555555555555';
    const x0Cand = 'cm_be2_1ubq_x0_seed';
    const c0 = 'cm_be2_1ubq_r0_s0';
    const c1 = 'cm_be2_1ubq_r0_s1';
    const c2 = 'cm_be2_1ubq_r0_s2';
    const makeCand = (cid: string, stepIdx: number) => ({
        candidate_id: cid,
        backend_coordinates: {
            backend: 'bioemu2_ensemble' as const,
            target_id: '1UBQ',
            ordered_seed: 42,
            sample_index: 0,
            sampling_kind: 'propagation' as const,
            propagation_mode: 'rollout' as const,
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
    const candidates = [makeCand(c0, 0), makeCand(c1, 1), makeCand(c2, 2)];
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
            artifact_id: 'art-topo-r0',
            candidate_id: null,
            role: 'native_state',
            relative_path: 'native/runs/1ubq-9d1829d10d11/x0_0/seed_42/rollout_0/topology.cif',
            sha256: SHA_7,
            bytes: 85161,
            media_type: 'chemical/x-mmcif',
            metadata: {},
        },
        {
            artifact_id: 'art-xtc-r0',
            candidate_id: null,
            role: 'native_state',
            relative_path: 'native/runs/1ubq-9d1829d10d11/x0_0/seed_42/rollout_0/rollout.xtc',
            sha256: SHA_8,
            bytes: 8620,
            media_type: 'application/octet-stream',
            metadata: {},
        },
    ];
    const results: CmResults = {
        request_id: requestId,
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
                    request_id: requestId,
                    request_sha256: SHA_1,
                    source_snapshot_sha256: SHA_2,
                    backend: 'bioemu2_ensemble',
                    runtime_identity: 'bioemu2:test',
                    container_digest: SHA_3,
                    checkpoint_sha256: SHA_4,
                    feature_policy_sha256: SHA_5,
                    expected_cardinality: 3,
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
                    resume_key: 'rk-wb-1',
                    sampling_kind: 'propagation',
                    propagation: {
                        propagation_mode: 'rollout',
                        lag_time_ns: 10,
                        rollout_steps: 2,
                        x0_sources: [{
                            x0_index: 0,
                            source_id: 'cm_src_1',
                            content_sha256: SHA_2,
                            x0_candidate_id: x0Cand,
                            x0_source_request_id: 'req-x0',
                            label: 'x0 seed',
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
                    stats_run: { run_id: 'run_mds_wb' },
                    candidate_ids: [c0, c1, c2],
                    coordinates: [
                        { candidate_id: c0, x: -0.5, y: 0.1, cluster_id: 1 },
                        { candidate_id: c1, x: 0.1, y: -0.2, cluster_id: 1 },
                        { candidate_id: c2, x: 0.7, y: 0.4, cluster_id: 1 },
                    ],
                    cluster_summary: {
                        n_clusters: 1,
                        silhouette_score: 0.5,
                        medoid_candidate_ids: [c1],
                        cluster_sizes: { '1': 3 },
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
                    rollouts: [{
                        rollout_id: 'x0_s42_r0',
                        target_id: '1ubq',
                        x0_index: 0,
                        x0_source_sha256: SHA_2,
                        x0_candidate_id: x0Cand,
                        ordered_seed: 42,
                        sample_index: 0,
                        n_frames: 3,
                        status: 'insufficient_frames',
                        reason: 'insufficient_frames',
                        stats_run: null,
                        autocorrelation_time: null,
                        effective_sample_size: null,
                        block_sem: null,
                        converged: null,
                        diagnostics: null,
                    }],
                    errors: [],
                },
            },
        ],
    };
    const status: CmStatus = {
        request_id: requestId,
        job_id: 'job-be2-wb-1',
        backend: 'bioemu2_ensemble',
        status: 'completed',
        job_status: 'completed',
        retry_eligible: false,
        expected_cardinality: 3,
        result_contract_id: 'conformational_mapping_bioemu2_v1',
        progress: { phase: 'completed', completed_coordinates: 3, expected_coordinates: 3 },
    } as unknown as CmStatus;
    const rmsf: CmBioEmu2RmsfResponse = {
        schema_name: 'bioemu2_rmsf',
        schema_version: 1,
        status: 'available',
        reason: null,
        request_id: requestId,
        atom_selection: 'CA',
        units: 'angstrom',
        alignment_method: 'kabsch_ca_superposition',
        reference_candidate_id: c1,
        n_conformers: 3,
        n_residues: 4,
        summary: {
            mean_rmsf_angstrom: 1.05,
            median_rmsf_angstrom: 0.9,
            min_rmsf_angstrom: 0.2,
            max_rmsf_angstrom: 2.2,
            peak_chain_id: 'A',
            peak_seq_id: 3,
            peak_res_name: 'LYS',
        },
        residues: [
            { chain_id: 'A', auth_chain_id: 'A', seq_id: 1, auth_seq_id: 1, res_name: 'MET', rmsf_angstrom: 0.2 },
            { chain_id: 'A', auth_chain_id: 'A', seq_id: 2, auth_seq_id: 2, res_name: 'GLN', rmsf_angstrom: 0.6 },
            { chain_id: 'A', auth_chain_id: 'A', seq_id: 3, auth_seq_id: 3, res_name: 'LYS', rmsf_angstrom: 2.2 },
            { chain_id: 'A', auth_chain_id: 'A', seq_id: 4, auth_seq_id: 4, res_name: 'GLY', rmsf_angstrom: 1.2 },
        ],
        rollouts: [
            { rollout_id: 'x0_s42_r0', label: 'Rollout 1 · seed 42', n_conformers: 3, rmsf_angstrom: [0.2, 0.6, 2.2, 1.2] },
        ],
        clusters: [
            { cluster_id: '1', label: 'Cluster 1', n_conformers: 3, rmsf_angstrom: [0.15, 0.55, 2.1, 1.1] },
        ],
        mobile_regions: [
            {
                chain_id: 'A',
                start_seq_id: 3,
                end_seq_id: 4,
                start_res_name: 'LYS',
                end_res_name: 'GLY',
                mean_rmsf_angstrom: 1.7,
                max_rmsf_angstrom: 2.2,
                peak_seq_id: 3,
                peak_res_name: 'LYS',
            },
        ],
    };
    return { requestId, c0, status, results, rmsf };
}

describe('BioEmu2 workbench integration (Trajectory + CA-RMSF + GROMACS MD handoff)', () => {
    it('wires trajectory mode, CA-RMSF 3D metric layer & mobile-region selection, and pinned GROMACS MD launch', async () => {
        const fixture = makeRolloutFixture();
        const capturedProps: StructureWorkbenchProps[] = [];
        const SpyWorkbench = ((props: StructureWorkbenchProps) => {
            capturedProps.push(props);
            return <div data-testid="spy-workbench" />;
        }) as unknown as React.ComponentProps<typeof ConformationalMappingViewer>['Workbench'];

        const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        let renderer: ReactTestRenderer;
        await act(async () => {
            renderer = create(
                <QueryClientProvider client={qc}>
                    <MemoryRouter initialEntries={[`/designs/job-be2-wb-1?cm_candidate_id=${fixture.c0}`]}>
                        <Routes>
                            <Route
                                path="/designs/:jobId"
                                element={(
                                    <>
                                        <ConformationalMappingViewer
                                            requestId={fixture.requestId}
                                            Workbench={SpyWorkbench}
                                            services={{
                                                getStatus: vi.fn().mockResolvedValue(fixture.status),
                                                getProgress: vi.fn().mockResolvedValue({
                                                    progress: { phase: 'completed', completed_coordinates: 3, expected_coordinates: 3 },
                                                } as never),
                                                getLogs: vi.fn().mockResolvedValue(''),
                                                getFailureReceipts: vi.fn().mockResolvedValue([]),
                                                getResults: vi.fn().mockResolvedValue(fixture.results),
                                                getBioEmu2Rmsf: vi.fn().mockResolvedValue(fixture.rmsf),
                                                artifactUrl: (_req, aid) => `/api/cm/artifacts/${aid}`,
                                            }}
                                        />
                                        <LocationProbe />
                                    </>
                                )}
                            />
                            <Route path="/submit" element={<LocationProbe />} />
                        </Routes>
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });
        await flush();

        const root = renderer!.root;
        const latestWorkbench = () => capturedProps[capturedProps.length - 1];

        expect(latestWorkbench().structureUrl).toBe('/api/cm/artifacts/art-cif-0');
        expect(latestWorkbench().structureDocumentId).toBe('primary');
        expect(latestWorkbench().molecularDynamics).toBeUndefined();
        expect(latestWorkbench().resolveArtifactUrl?.('art-xtc-r0')).toBe('/api/cm/artifacts/art-xtc-r0');

        const rmsfToggle = root.find((n: ReactTestInstance) => n.props['data-testid'] === 'bioemu2-color-by-rmsf-toggle');
        await act(async () => {
            rmsfToggle.props.onClick();
        });
        expect(latestWorkbench().activeMetricId).toBe('bioemu2-ca-rmsf');
        expect(latestWorkbench().metricLayers).toHaveLength(1);
        expect(latestWorkbench().metricLayers?.[0].descriptor.id).toBe('bioemu2-ca-rmsf');

        const mobileRegionsContainer = root.find((n: ReactTestInstance) => n.props['data-bioemu2-mobile-regions'] === 'true');
        const mobileRegionBtn = mobileRegionsContainer.findAllByType('button')[0];
        await act(async () => {
            mobileRegionBtn.props.onClick();
        });
        expect(latestWorkbench().residueSelections?.map((r) => r.labelSeqId)).toEqual([3, 4]);

        const trajModeBtn = root.find((n: ReactTestInstance) =>
            n.type === 'button' && n.props['data-bioemu2-mode-btn'] === 'trajectory',
        );
        await act(async () => {
            trajModeBtn.props.onClick();
        });
        expect(latestWorkbench().structureUrl).toBeUndefined();
        expect(latestWorkbench().structureDocumentId).toBe('md:replica:0');
        expect(latestWorkbench().molecularDynamics?.replicas[0].topologyFormat).toBe('mmcif');
        expect(latestWorkbench().molecularDynamics?.replicas[0].trajectoryArtifactId).toBe('art-xtc-r0');
        expect(latestWorkbench().residueSelections?.[0].documentId).toBe('md:replica:0');

        const mdBtn = root.find((n: ReactTestInstance) => n.props['data-testid'] === 'cm-run-in-gromacs-md');
        await act(async () => {
            mdBtn.props.onClick();
        });
        const loc = root.find((n: ReactTestInstance) => n.props['data-testid'] === 'location-probe');
        const navUrl = String(loc.children.join(''));
        expect(navUrl).toContain('/submit?');
        expect(navUrl).toContain('template=molecular_dynamics');
        expect(navUrl).toContain(`source_cm_request_id=${fixture.requestId}`);
        expect(navUrl).toContain(`source_cm_candidate_id=${fixture.c0}`);
        expect(navUrl).toContain('return_to=');
    });
});
