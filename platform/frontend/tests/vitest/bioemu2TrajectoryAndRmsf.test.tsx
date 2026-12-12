import React, { act } from 'react';
import { create, type ReactTestRenderer } from 'react-test-renderer';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { validateMDSceneState, type MDSceneState } from '../../src/structureViewer/contracts/mdTrajectory';
import { MetricRegistry } from '../../src/structureViewer/metrics/MetricRegistry';
import { projectResidueMetricLayer } from '../../src/structureViewer/metrics/metricProjection';
import type { CmArtifact, CmBioEmu2MdsSummary } from '../../src/components/conformationalMapping/conformationalMappingApi';
import type { CmCandidate } from '../../src/components/conformationalMapping/conformationalMappingSemantics';
import {
    BioEmu2TrajectoryControls,
    EQUILIBRIUM_TOUR_MODE_LABEL,
    buildBioEmu2MDSceneState,
    discoverBioEmu2Trajectories,
} from '../../src/components/conformationalMapping/BioEmu2TrajectoryControls';
import {
    BioEmu2RmsfPanel,
    buildBioEmu2RmsfMetricLayer,
    formatBioEmu2RmsfCsv,
    type CmBioEmu2RmsfResponse,
} from '../../src/components/conformationalMapping/BioEmu2RmsfPanel';

const SHA_A = 'a'.repeat(64);
const SHA_B = 'b'.repeat(64);
const SHA_C = 'c'.repeat(64);
const SHA_D = 'd'.repeat(64);

let mounted: ReactTestRenderer | undefined;

afterEach(async () => {
    if (mounted) {
        await act(async () => {
            mounted!.unmount();
        });
    }
    mounted = undefined;
    vi.useRealTimers();
    vi.restoreAllMocks();
});

const renderedText = (node: unknown): string => {
    if (typeof node === 'string' || typeof node === 'number') return String(node);
    if (!node || typeof node !== 'object') return '';
    const children = (node as { children?: unknown[] }).children ?? [];
    return children.map(renderedText).join('');
};

const makeArtifact = (artifact_id: string, relative_path: string, sha256 = SHA_A): CmArtifact => ({
    artifact_id,
    candidate_id: null,
    role: 'native_support',
    relative_path,
    sha256,
    bytes: 1024,
    media_type: relative_path.endsWith('.xtc') ? 'application/octet-stream' : 'chemical/x-mmcif',
    metadata: {},
});

const makeRolloutCandidate = (
    candidate_id: string,
    step_index: number,
    time_ns: number,
    sample_index = 0,
    ordered_seed = 42,
    x0_index = 0,
): CmCandidate => ({
    candidate_id,
    backend_coordinates: {
        backend: 'bioemu2_ensemble',
        target_id: 'ubq-ro',
        ordered_seed,
        sample_index,
        sampling_kind: 'propagation',
        propagation_mode: 'rollout',
        x0_index,
        x0_source_sha256: SHA_A,
        x0_candidate_id: null,
        lag_time_ns: 10,
        step_index,
        time_ns,
    },
    authoritative_structure_path: `conformers/${candidate_id}.cif`,
    authoritative_structure_sha256: SHA_A,
    sidecar_paths: [],
});

const makeEquilibriumCandidate = (
    candidate_id: string,
    sample_index: number,
    ordered_seed = 42,
): CmCandidate => ({
    candidate_id,
    backend_coordinates: {
        backend: 'bioemu2_ensemble',
        target_id: 'ubq',
        ordered_seed,
        sample_index,
        sampling_kind: 'equilibrium',
    },
    authoritative_structure_path: `conformers/${candidate_id}.cif`,
    authoritative_structure_sha256: SHA_A,
    sidecar_paths: [],
});

const makeRmsfFixture = (overrides?: Partial<CmBioEmu2RmsfResponse>): CmBioEmu2RmsfResponse => ({
    schema_name: 'bioemu2_rmsf',
    schema_version: 1,
    status: 'available',
    reason: null,
    request_id: '11111111-2222-4333-8444-555555555555',
    atom_selection: 'CA',
    units: 'angstrom',
    alignment_method: 'kabsch_ca_to_reference',
    reference_candidate_id: 'cand_ref',
    n_conformers: 6,
    n_residues: 5,
    summary: {
        mean_rmsf_angstrom: 1.44,
        median_rmsf_angstrom: 0.92,
        min_rmsf_angstrom: 0.41,
        max_rmsf_angstrom: 3.45,
        peak_chain_id: 'A',
        peak_seq_id: 5,
        peak_res_name: 'GLY',
    },
    residues: [
        { chain_id: 'A', auth_chain_id: 'A', seq_id: 1, auth_seq_id: 1, res_name: 'MET', rmsf_angstrom: 0.41 },
        { chain_id: 'A', auth_chain_id: 'A', seq_id: 2, auth_seq_id: 2, res_name: 'GLN', rmsf_angstrom: 0.62 },
        { chain_id: 'A', auth_chain_id: 'A', seq_id: 3, auth_seq_id: 3, res_name: 'ILE', rmsf_angstrom: 0.92 },
        { chain_id: 'A', auth_chain_id: 'A', seq_id: 4, auth_seq_id: 4, res_name: 'ARG', rmsf_angstrom: 1.80 },
        { chain_id: 'A', auth_chain_id: 'A', seq_id: 5, auth_seq_id: 5, res_name: 'GLY', rmsf_angstrom: 3.45 },
    ],
    rollouts: [
        { rollout_id: 'x0_s42_r0', label: 'Rollout 1 · seed 42', n_conformers: 3, rmsf_angstrom: [0.30, 0.50, 0.80, 1.50, 2.90] },
        { rollout_id: 'x0_s42_r1', label: 'Rollout 2 · seed 42', n_conformers: 3, rmsf_angstrom: [0.55, 0.70, 1.10, 2.10, 3.80] },
    ],
    clusters: [
        { cluster_id: '1', label: 'Cluster 1', n_conformers: 3, rmsf_angstrom: [0.35, 0.45, 0.60, 1.20, 2.20] },
        { cluster_id: '2', label: 'Cluster 2', n_conformers: 3, rmsf_angstrom: [0.48, 0.72, 1.05, 2.05, 3.60] },
    ],
    mobile_regions: [
        {
            chain_id: 'A',
            start_seq_id: 1,
            end_seq_id: 2,
            start_res_name: 'MET',
            end_res_name: 'GLN',
            mean_rmsf_angstrom: 0.515,
            max_rmsf_angstrom: 0.62,
            peak_seq_id: 2,
            peak_res_name: 'GLN',
        },
        {
            chain_id: 'A',
            start_seq_id: 4,
            end_seq_id: 5,
            start_res_name: 'ARG',
            end_res_name: 'GLY',
            mean_rmsf_angstrom: 2.625,
            max_rmsf_angstrom: 3.45,
            peak_seq_id: 5,
            peak_res_name: 'GLY',
        },
    ],
    ...overrides,
});

describe('validateMDSceneState topologyFormat support', () => {
    const baseState = (topologyFormat?: 'gro' | 'mmcif'): MDSceneState => ({
        activeReplica: 0,
        replicas: [
            {
                replica: 0,
                topologyArtifactId: 'art-topo',
                trajectoryArtifactId: 'art-xtc',
                atomOrderIdentity: 'atom-order-v1',
                topologySha256: SHA_A,
                trajectorySha256: SHA_B,
                trajectoryFormat: 'xtc',
                ...(topologyFormat !== undefined ? { topologyFormat } : {}),
            },
        ],
        playbackCapability: { supported: true },
        playback: {
            state: 'paused',
            selectedFrame: { replica: 0, displayFrame: 0, sourceFrame: 0, timePs: 0, step: 0 },
            framesPerSecond: 0,
        },
    });

    it('accepts topologyFormat mmcif', () => {
        const result = validateMDSceneState(baseState('mmcif'));
        expect(result.status).toBe('ok');
        if (result.status === 'ok') {
            expect(result.value.replicas[0].topologyFormat).toBe('mmcif');
        }
    });

    it('preserves default gro behavior when topologyFormat is omitted or gro', () => {
        const omitted = validateMDSceneState(baseState(undefined));
        expect(omitted.status).toBe('ok');
        if (omitted.status === 'ok') {
            expect(omitted.value.replicas[0].topologyFormat).toBeUndefined();
            expect(omitted.value.replicas[0].topologyFormat ?? 'gro').toBe('gro');
        }
        const explicitGro = validateMDSceneState(baseState('gro'));
        expect(explicitGro.status).toBe('ok');
    });

    it('rejects unsupported topologyFormat values', () => {
        const invalid = baseState('mmcif');
        const badState = {
            ...invalid,
            replicas: [{ ...invalid.replicas[0], topologyFormat: 'pdb' as unknown as 'gro' }],
        };
        const result = validateMDSceneState(badState);
        expect(result.status).toBe('unsupported');
    });
});

describe('discoverBioEmu2Trajectories', () => {
    it('pairs rollout_0/rollout.xtc with sibling topology.cif and orders frames by step_index', () => {
        const artifacts: CmArtifact[] = [
            makeArtifact('art-topo-0', 'native/runs/ubq-ro/x0_0/seed_42/rollout_0/topology.cif', SHA_A),
            makeArtifact('art-xtc-0', 'native/runs/ubq-ro/x0_0/seed_42/rollout_0/rollout.xtc', SHA_B),
            makeArtifact('art-topo-1', 'native/runs/ubq-ro/x0_0/seed_42/rollout_1/topology.cif', SHA_C),
            makeArtifact('art-xtc-1', 'native/runs/ubq-ro/x0_0/seed_42/rollout_1/rollout.xtc', SHA_D),
            // Unpaired topology should be ignored
            makeArtifact('art-orphan', 'native/runs/ubq-ro/x0_0/seed_99/rollout_0/topology.cif', SHA_A),
        ];
        // Intentionally shuffled step order
        const candidates: CmCandidate[] = [
            makeRolloutCandidate('cm_r0_s2', 2, 20, 0, 42, 0),
            makeRolloutCandidate('cm_r0_s0', 0, 0, 0, 42, 0),
            makeRolloutCandidate('cm_r0_s1', 1, 10, 0, 42, 0),
            makeRolloutCandidate('cm_r1_s0', 0, 0, 1, 42, 0),
            makeRolloutCandidate('cm_r1_s1', 1, 10, 1, 42, 0),
        ];

        const lanes = discoverBioEmu2Trajectories(artifacts, candidates, null, true);
        expect(lanes).toHaveLength(2);

        const lane0 = lanes[0];
        expect(lane0.label).toBe('Rollout 1 · seed 42');
        expect(lane0.isTemporal).toBe(true);
        expect(lane0.topologyArtifact.artifact_id).toBe('art-topo-0');
        expect(lane0.trajectoryArtifact.artifact_id).toBe('art-xtc-0');
        expect(lane0.frames.map((f) => f.displayFrame)).toEqual([0, 1, 2]);
        expect(lane0.frames.map((f) => f.timeNs)).toEqual([0, 10, 20]);
        expect(lane0.frames.map((f) => f.candidateId)).toEqual(['cm_r0_s0', 'cm_r0_s1', 'cm_r0_s2']);
        expect(lane0.tourOrder).toEqual([0, 1, 2]);

        const lane1 = lanes[1];
        expect(lane1.label).toBe('Rollout 2 · seed 42');
        expect(lane1.frames.map((f) => f.candidateId)).toEqual(['cm_r1_s0', 'cm_r1_s1']);

        const mdState = buildBioEmu2MDSceneState(lanes, lane0.laneId, 1, 'paused', 2);
        expect(mdState).toBeDefined();
        expect(mdState?.replicas[0].topologyFormat).toBe('mmcif');
        expect(mdState?.playback.selectedFrame?.displayFrame).toBe(1);
        expect(mdState?.playback.selectedFrame?.timePs).toBe(10000);
    });

    it('pairs equilibrium seed_42/samples.xtc with topology.cif using MDS cluster tour order and explicit non-temporal label', () => {
        const artifacts: CmArtifact[] = [
            makeArtifact('art-eq-topo', 'native/runs/ubq/seed_42/topology.cif', SHA_A),
            makeArtifact('art-eq-xtc', 'native/runs/ubq/seed_42/samples.xtc', SHA_B),
        ];
        const candidates: CmCandidate[] = [
            makeEquilibriumCandidate('cm_s0', 0, 42),
            makeEquilibriumCandidate('cm_s1', 1, 42),
            makeEquilibriumCandidate('cm_s2', 2, 42),
            makeEquilibriumCandidate('cm_s3', 3, 42),
        ];
        const mds: CmBioEmu2MdsSummary = {
            status: 'available',
            candidate_ids: ['cm_s0', 'cm_s1', 'cm_s2', 'cm_s3'],
            coordinates: [
                { candidate_id: 'cm_s0', x: 2.1, y: 0.4, cluster_id: 2 },
                { candidate_id: 'cm_s1', x: -0.3, y: 0.1, cluster_id: 1 },
                { candidate_id: 'cm_s2', x: -1.8, y: -0.2, cluster_id: 1 },
                { candidate_id: 'cm_s3', x: 0.0, y: 0.0, cluster_id: null },
            ],
        };

        const lanes = discoverBioEmu2Trajectories(artifacts, candidates, mds, false);
        expect(lanes).toHaveLength(1);
        const lane = lanes[0];
        expect(lane.isTemporal).toBe(false);
        expect(lane.modeLabel).toBe(EQUILIBRIUM_TOUR_MODE_LABEL);
        expect(lane.modeLabel).toContain('not time-ordered');
        // Expected tour order: cluster 1 (x=-1.8 -> s2, x=-0.3 -> s1), cluster 2 (x=2.1 -> s0), unclustered (s3)
        expect(lane.tourOrder).toEqual([2, 1, 0, 3]);
        expect(lane.frames.map((f) => f.displayFrame)).toEqual([2, 1, 0, 3]);
        expect(lane.frames.map((f) => f.candidateId)).toEqual(['cm_s2', 'cm_s1', 'cm_s0', 'cm_s3']);
    });

    it('falls back to sample_index order for equilibrium lanes when MDS is absent', () => {
        const artifacts: CmArtifact[] = [
            makeArtifact('art-eq-topo', 'seed_42/topology.cif', SHA_A),
            makeArtifact('art-eq-xtc', 'seed_42/samples.xtc', SHA_B),
        ];
        const candidates: CmCandidate[] = [
            makeEquilibriumCandidate('cm_s2', 2, 42),
            makeEquilibriumCandidate('cm_s0', 0, 42),
            makeEquilibriumCandidate('cm_s1', 1, 42),
        ];

        const lanes = discoverBioEmu2Trajectories(artifacts, candidates, null, false);
        expect(lanes).toHaveLength(1);
        expect(lanes[0].isTemporal).toBe(false);
        expect(lanes[0].tourOrder).toEqual([0, 1, 2]);
    });
});

describe('BioEmu2TrajectoryControls component', () => {
    it('toggles movie mode, steps/scrubs frames, triggers playback callbacks, and reports honest WebM status', async () => {
        const artifacts: CmArtifact[] = [
            makeArtifact('art-topo-0', 'native/runs/ubq-ro/x0_0/seed_42/rollout_0/topology.cif', SHA_A),
            makeArtifact('art-xtc-0', 'native/runs/ubq-ro/x0_0/seed_42/rollout_0/rollout.xtc', SHA_B),
        ];
        const candidates: CmCandidate[] = [
            makeRolloutCandidate('cm_r0_s0', 0, 0),
            makeRolloutCandidate('cm_r0_s1', 1, 10),
            makeRolloutCandidate('cm_r0_s2', 2, 20),
        ];
        const lanes = discoverBioEmu2Trajectories(artifacts, candidates, null, true);

        const onModeChange = vi.fn();
        const onLaneChange = vi.fn();
        const onFrameIndexChange = vi.fn();
        const onPlayingChange = vi.fn();
        const onSelectCandidate = vi.fn();
        const mockExportWebM = vi.fn(async () => ({
            status: 'unsupported' as const,
            reason: 'WebM/VP9 export lacks capability proof',
            capabilityId: 'export-webm-v1',
        }));
        const mockController = {
            exportWebM: mockExportWebM,
            selectMDSourceFrame: vi.fn(async () => ({ status: 'ok' as const, value: undefined })),
        } as unknown as Parameters<typeof BioEmu2TrajectoryControls>[0]['controller'];

        await act(async () => {
            mounted = create(
                <BioEmu2TrajectoryControls
                    lanes={lanes}
                    mode="static"
                    onModeChange={onModeChange}
                    activeLaneId={lanes[0].laneId}
                    onLaneChange={onLaneChange}
                    frameIndex={0}
                    onFrameIndexChange={onFrameIndexChange}
                    isPlaying={false}
                    onPlayingChange={onPlayingChange}
                    onSelectCandidate={onSelectCandidate}
                    controller={mockController}
                />,
            );
        });

        // Switch from Static conformer to Trajectory movie
        const movieBtn = mounted!.root.findByProps({ 'data-bioemu2-mode-btn': 'trajectory' });
        await act(async () => {
            movieBtn.props.onClick();
        });
        expect(onModeChange).toHaveBeenCalledWith('trajectory');

        // Re-render in trajectory mode and test stepping, scrubbing, play toggle, and WebM export
        await act(async () => {
            mounted!.update(
                <BioEmu2TrajectoryControls
                    lanes={lanes}
                    mode="trajectory"
                    onModeChange={onModeChange}
                    activeLaneId={lanes[0].laneId}
                    onLaneChange={onLaneChange}
                    frameIndex={0}
                    onFrameIndexChange={onFrameIndexChange}
                    isPlaying={false}
                    onPlayingChange={onPlayingChange}
                    onSelectCandidate={onSelectCandidate}
                    controller={mockController}
                />,
            );
        });

        const nextBtn = mounted!.root.findByProps({ 'data-bioemu2-next-frame': 'true' });
        await act(async () => {
            nextBtn.props.onClick();
        });
        expect(onFrameIndexChange).toHaveBeenCalledWith(1);
        expect(onSelectCandidate).toHaveBeenCalledWith('cm_r0_s1');

        const scrubber = mounted!.root.findByProps({ 'data-bioemu2-scrubber': 'true' });
        await act(async () => {
            scrubber.props.onChange({ target: { value: '2' } });
        });
        expect(onFrameIndexChange).toHaveBeenCalledWith(2);
        expect(onSelectCandidate).toHaveBeenCalledWith('cm_r0_s2');

        const playBtn = mounted!.root.findByProps({ 'data-bioemu2-play-toggle': 'true' });
        await act(async () => {
            playBtn.props.onClick();
        });
        expect(onPlayingChange).toHaveBeenCalledWith(true);

        // Verify Export WebM calls controller.exportWebM and renders honest unsupported message without crashing
        const exportBtn = mounted!.root.findByProps({ 'data-bioemu2-export-webm': 'true' });
        await act(async () => {
            exportBtn.props.onClick();
        });
        expect(mockExportWebM).toHaveBeenCalledTimes(1);
        const statusNode = mounted!.root.findByProps({ 'data-bioemu2-export-status': 'true' });
        expect(renderedText(statusNode)).toContain('WebM export unavailable');
    });

    it('advances frames during playback, switches multi-lane selector, and labels equilibrium snapshot tours honestly', async () => {
        vi.useFakeTimers();
        const eqArtifacts: CmArtifact[] = [
            makeArtifact('art-eq-topo-1', 'native/runs/ubq/seed_42/topology.cif', SHA_A),
            makeArtifact('art-eq-xtc-1', 'native/runs/ubq/seed_42/samples.xtc', SHA_B),
            makeArtifact('art-eq-topo-2', 'native/runs/ubq/seed_99/topology.cif', SHA_C),
            makeArtifact('art-eq-xtc-2', 'native/runs/ubq/seed_99/samples.xtc', SHA_D),
        ];
        const eqCandidates: CmCandidate[] = [
            makeEquilibriumCandidate('cm_s42_0', 0, 42),
            makeEquilibriumCandidate('cm_s42_1', 1, 42),
            makeEquilibriumCandidate('cm_s99_0', 0, 99),
            makeEquilibriumCandidate('cm_s99_1', 1, 99),
        ];
        const mds: CmBioEmu2MdsSummary = {
            status: 'available',
            candidate_ids: ['cm_s42_0', 'cm_s42_1'],
            coordinates: [
                { candidate_id: 'cm_s42_0', x: 1.2, y: 0.0, cluster_id: 2 },
                { candidate_id: 'cm_s42_1', x: -0.8, y: 0.0, cluster_id: 1 },
            ],
        };
        const lanes = discoverBioEmu2Trajectories(eqArtifacts, eqCandidates, mds, false);
        expect(lanes).toHaveLength(2);

        const onModeChange = vi.fn();
        const onLaneChange = vi.fn();
        const onFrameIndexChange = vi.fn();
        const onPlayingChange = vi.fn();
        const onSelectCandidate = vi.fn();

        await act(async () => {
            mounted = create(
                <BioEmu2TrajectoryControls
                    lanes={lanes}
                    mode="trajectory"
                    onModeChange={onModeChange}
                    activeLaneId={lanes[0].laneId}
                    onLaneChange={onLaneChange}
                    frameIndex={0}
                    onFrameIndexChange={onFrameIndexChange}
                    isPlaying={true}
                    onPlayingChange={onPlayingChange}
                    onSelectCandidate={onSelectCandidate}
                    loop={true}
                    speed={2}
                    baseFps={2}
                />,
            );
        });

        const fullText = renderedText(mounted!.root);
        expect(fullText).toContain('Snapshot tour');
        expect(fullText).toContain(EQUILIBRIUM_TOUR_MODE_LABEL);
        expect(fullText).toContain('Cluster 1');

        // At baseFps=2 and speed=2 (4 fps => 250 ms), advancing 260 ms steps to frame 1
        await act(async () => {
            vi.advanceTimersByTime(260);
        });
        expect(onFrameIndexChange).toHaveBeenCalledWith(1);
        expect(onSelectCandidate).toHaveBeenCalledWith('cm_s42_0');

        // Lane selector is present for > 1 lanes and resets frame to 0 on switch
        const laneSelect = mounted!.root.findByProps({ 'data-bioemu2-lane-select': 'true' });
        await act(async () => {
            laneSelect.props.onChange({ target: { value: lanes[1].laneId } });
        });
        expect(onLaneChange).toHaveBeenCalledWith(lanes[1].laneId);
        expect(onFrameIndexChange).toHaveBeenCalledWith(0);
        expect(onPlayingChange).toHaveBeenCalledWith(false);
    });
});

describe('buildBioEmu2RmsfMetricLayer and BioEmu2RmsfPanel', () => {
    it('produces a valid residue-scalar MetricLayer passing MetricRegistry and projection', () => {
        const rmsf = makeRmsfFixture();
        const layer = buildBioEmu2RmsfMetricLayer(rmsf, { kind: 'all' });
        expect(layer).not.toBeNull();
        expect(layer!.descriptor.id).toBe('bioemu2-ca-rmsf');
        expect(layer!.descriptor.label).toBe('Backbone CA-RMSF (Å)');
        expect(layer!.descriptor.projectionPolicy).toBe('direct');
        expect(layer!.descriptor.dimension).toBe('residue-scalar');
        expect(layer!.values).toHaveLength(5);

        const registry = new MetricRegistry();
        const registered = registry.register(layer!);
        expect(registered.status).toBe('ok');

        const projected = projectResidueMetricLayer(layer!);
        expect(projected.status).toBe('ok');

        // Per-rollout scope also registers cleanly with rollout-specific values
        const rolloutLayer = buildBioEmu2RmsfMetricLayer(rmsf, { kind: 'rollout', rolloutId: 'x0_s42_r1' });
        expect(rolloutLayer).not.toBeNull();
        expect(rolloutLayer!.values[4].value).toBe(3.80);
        expect(registry.register(rolloutLayer!).status).toBe('ok');

        // Contract 1 CSV columns
        const csv = formatBioEmu2RmsfCsv(rmsf);
        expect(csv.split('\n')[0]).toBe('scope,scope_id,chain_id,seq_id,res_name,rmsf_angstrom,n_conformers');
        expect(csv).toContain('all,all,A,5,GLY,3.450000,6');
    });

    it('renders residues, switches scope tabs, ranks mobile regions, and fires onSelectResidues on click', async () => {
        const rmsf = makeRmsfFixture();
        const onSelectResidues = vi.fn();
        const onScopeChange = vi.fn();

        await act(async () => {
            mounted = create(
                <BioEmu2RmsfPanel
                    rmsf={rmsf}
                    onSelectResidues={onSelectResidues}
                    onScopeChange={onScopeChange}
                    jsonDownloadUrl="/api/conformational-mapping/requests/req-1/bioemu2/rmsf?format=json"
                    csvDownloadUrl="/api/conformational-mapping/requests/req-1/bioemu2/rmsf?format=csv"
                />,
            );
        });

        // Renders all 5 residue bars and axis labels
        const bars = mounted!.root.findAll((node) => node.type === 'rect' && typeof node.props['data-rmsf-bar'] === 'string');
        expect(bars).toHaveLength(5);
        const fullText = renderedText(mounted!.root);
        expect(fullText).toContain('CA-RMSF (Å)');
        expect(fullText).toContain('Residue index');

        // Hover stays DOM-stable (same bar order before and after mouseEnter)
        const beforeOrder = bars.map((b) => b.props['data-rmsf-bar']);
        await act(async () => {
            bars[4].props.onMouseEnter();
        });
        const afterOrder = mounted!.root
            .findAll((node) => node.type === 'rect' && typeof node.props['data-rmsf-bar'] === 'string')
            .map((b) => b.props['data-rmsf-bar']);
        expect(afterOrder).toEqual(beforeOrder);

        // Clicking residue bar fires onSelectResidues([ref])
        await act(async () => {
            bars[4].props.onClick();
        });
        expect(onSelectResidues).toHaveBeenCalledWith([
            expect.objectContaining({
                documentId: 'primary',
                labelAsymId: 'A',
                authAsymId: 'A',
                labelSeqId: 5,
                authSeqId: 5,
            }),
        ]);

        // Mobile regions are ranked highest max_rmsf first (ARG4-GLY5 before MET1-GLN2)
        const regionButtons = mounted!.root.findAll((node) => typeof node.props['data-rmsf-mobile-region'] === 'string');
        expect(regionButtons.map((btn) => btn.props['data-rmsf-mobile-region'])).toEqual(['A:4-5', 'A:1-2']);

        // Clicking top mobile region selects the entire residue span
        onSelectResidues.mockClear();
        await act(async () => {
            regionButtons[0].props.onClick();
        });
        expect(onSelectResidues).toHaveBeenCalledTimes(1);
        expect(onSelectResidues.mock.calls[0][0].map((r: { labelSeqId?: number }) => r.labelSeqId)).toEqual([4, 5]);

        // Switching scope tabs updates active scope
        const rolloutTab = mounted!.root.findByProps({ 'data-rmsf-scope-tab': 'rollout' });
        await act(async () => {
            rolloutTab.props.onClick();
        });
        expect(onScopeChange).toHaveBeenCalledWith({ kind: 'rollout', rolloutId: 'x0_s42_r0' });

        const clusterTab = mounted!.root.findByProps({ 'data-rmsf-scope-tab': 'cluster' });
        await act(async () => {
            clusterTab.props.onClick();
        });
        expect(onScopeChange).toHaveBeenCalledWith({ kind: 'cluster', clusterId: '1' });

        // Hides rollout/cluster tabs when empty
        await act(async () => {
            mounted!.update(
                <BioEmu2RmsfPanel
                    rmsf={makeRmsfFixture({ rollouts: [], clusters: [] })}
                    onSelectResidues={onSelectResidues}
                />,
            );
        });
        expect(mounted!.root.findAll((n) => n.props['data-rmsf-scope-tab'] === 'rollout')).toHaveLength(0);
        expect(mounted!.root.findAll((n) => n.props['data-rmsf-scope-tab'] === 'cluster')).toHaveLength(0);
    });

    it('handles flat zero RMSF cleanly in MetricRegistry and renders honest insufficient_conformers status', async () => {
        const flatRmsf = makeRmsfFixture({
            residues: [
                { chain_id: 'A', auth_chain_id: 'A', seq_id: 1, auth_seq_id: 1, res_name: 'MET', rmsf_angstrom: 0 },
                { chain_id: 'A', auth_chain_id: 'A', seq_id: 2, auth_seq_id: 2, res_name: 'GLN', rmsf_angstrom: 0 },
            ],
        });
        const layer = buildBioEmu2RmsfMetricLayer(flatRmsf, { kind: 'all' });
        expect(layer).not.toBeNull();
        const registry = new MetricRegistry();
        expect(registry.register(layer!).status).toBe('ok');

        const insufficient = makeRmsfFixture({
            status: 'insufficient_conformers',
            reason: 'only_one_conformer',
            summary: null,
            residues: [],
            rollouts: [],
            clusters: [],
            mobile_regions: [],
        });
        expect(buildBioEmu2RmsfMetricLayer(insufficient, { kind: 'all' })).toBeNull();

        await act(async () => {
            mounted = create(<BioEmu2RmsfPanel rmsf={insufficient} />);
        });
        const text = renderedText(mounted!.root);
        expect(text).toContain('At least 2 aligned conformers');
        expect(text).toContain('only_one_conformer');
    });
});
