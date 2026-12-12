import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Film, Pause, Play, Repeat, SkipBack, SkipForward, Video } from 'lucide-react';
import type {
    CmArtifact,
    CmBioEmu2MdsCoordinate,
    CmBioEmu2MdsSummary,
    CmBioEmu2PropagationCoordinates,
    CmCandidatePhysicalityStatus,
} from './conformationalMappingApi';
import {
    formatPropagationTimeNs,
    isBioEmu2PropagationCoordinate,
    type CmCandidate,
} from './conformationalMappingSemantics';
import { formatRolloutLaneHumanLabel, hasMultipleX0Sources } from './bioemu2VisualHelpers';
import { validateMDSceneState, type MDSceneState } from '../../structureViewer/contracts/mdTrajectory';
import {
    MOVIE_EXPORT_LIMITS,
    supportsGovernedWebMExport,
    type AuthoritativeFrameStepper,
    type MovieExportRequestV1,
    type MovieFrame,
} from '../../structureViewer/runtime/browserMovieExport';
import type { StructureSceneController } from '../../structureViewer/runtime/StructureSceneController';

export const EQUILIBRIUM_TOUR_MODE_LABEL = 'Ensemble snapshot tour (cluster/MDS order — not time-ordered)';
export const ROLLOUT_TRAJECTORY_MODE_LABEL = 'Sequential rollout trajectory (time-ordered)';

export type BioEmu2ViewerMode = 'static' | 'trajectory';
export type BioEmu2PlaybackSpeed = 1 | 2 | 4;

export interface BioEmu2TrajectoryFrame {
    readonly index: number;
    readonly displayFrame: number;
    readonly sourceFrame: number;
    readonly candidateId: string | null;
    readonly stepIndex: number | null;
    readonly sampleIndex: number | null;
    readonly timeNs: number | null;
    readonly clusterId: number | string | null;
    readonly mdsX: number | null;
    readonly mdsY: number | null;
    readonly physicalityStatus: CmCandidatePhysicalityStatus | null;
    readonly label: string;
}

export interface BioEmu2TrajectoryLane {
    readonly laneId: string;
    readonly replica: number;
    readonly label: string;
    readonly parentDir: string;
    readonly targetId: string | null;
    readonly x0Index: number | null;
    readonly orderedSeed: number | null;
    readonly rolloutIndex: number | null;
    readonly isTemporal: boolean;
    readonly modeLabel: string;
    readonly topologyArtifact: CmArtifact;
    readonly trajectoryArtifact: CmArtifact;
    readonly frames: readonly BioEmu2TrajectoryFrame[];
    readonly tourOrder: readonly number[];
}

const SHA256_RE = /^[0-9a-f]{64}$/i;
const BACKSLASH = String.fromCharCode(92);

const normalizeRelPath = (value: string): string => (
    value.split(BACKSLASH).join('/').split('/').filter(Boolean).join('/')
);

const splitParentAndFile = (relPath: string): { parent: string; file: string } => {
    const norm = normalizeRelPath(relPath);
    const idx = norm.lastIndexOf('/');
    if (idx < 0) return { parent: '', file: norm };
    return { parent: norm.slice(0, idx), file: norm.slice(idx + 1) };
};

interface ParsedDirMeta {
    targetId: string | null;
    x0Index: number | null;
    orderedSeed: number | null;
    rolloutIndex: number | null;
}

const parseRunDirMetadata = (parentDir: string): ParsedDirMeta => {
    const segments = parentDir.split('/').filter(Boolean);
    let targetId: string | null = null;
    let x0Index: number | null = null;
    let orderedSeed: number | null = null;
    let rolloutIndex: number | null = null;

    for (let i = 0; i < segments.length; i += 1) {
        const seg = segments[i];
        if (seg === 'runs' && i + 1 < segments.length) {
            const next = segments[i + 1];
            if (!/^(x0_[0-9]+|seed_-?[0-9]+|rollout_[0-9]+)$/i.test(next)) {
                targetId = next;
            }
            continue;
        }
        const x0Match = /^x0_([0-9]+)$/i.exec(seg);
        if (x0Match) {
            x0Index = Number(x0Match[1]);
            continue;
        }
        const seedMatch = /^seed_(-?[0-9]+)$/i.exec(seg);
        if (seedMatch) {
            orderedSeed = Number(seedMatch[1]);
            continue;
        }
        const rolloutMatch = /^rollout_([0-9]+)$/i.exec(seg);
        if (rolloutMatch) {
            rolloutIndex = Number(rolloutMatch[1]);
        }
    }

    return { targetId, x0Index, orderedSeed, rolloutIndex };
};

const isUnclusteredId = (clusterId: number | string | null | undefined): boolean => (
    clusterId == null || String(clusterId).trim() === '' || String(clusterId).trim() === '-1'
);

const compareClusterIds = (a: number | string | null | undefined, b: number | string | null | undefined): number => {
    const aMissing = isUnclusteredId(a);
    const bMissing = isUnclusteredId(b);
    if (aMissing && bMissing) return 0;
    if (aMissing) return 1;
    if (bMissing) return -1;
    const aStr = String(a).trim();
    const bStr = String(b).trim();
    const aNum = Number(aStr);
    const bNum = Number(bStr);
    if (Number.isInteger(aNum) && Number.isInteger(bNum) && String(aNum) === aStr && String(bNum) === bStr) {
        return aNum - bNum;
    }
    return aStr.localeCompare(bStr);
};

const asFiniteNumber = (value: unknown): number | null => (
    typeof value === 'number' && Number.isFinite(value) ? value : null
);

const asInteger = (value: unknown): number | null => (
    typeof value === 'number' && Number.isInteger(value) ? value : null
);

const safeFileSlug = (value: string): string => {
    const cleaned = value.toLowerCase().replace(/[^a-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '');
    return cleaned || 'bioemu2-trajectory';
};

/**
 * Pair BioEmu2 topology.cif artifacts with sibling rollout.xtc (rollout mode) or
 * samples.xtc (equilibrium mode) artifacts and map them onto ordered playback frames.
 */
export function discoverBioEmu2Trajectories(
    artifacts: readonly CmArtifact[],
    candidates: readonly CmCandidate[],
    mds: CmBioEmu2MdsSummary | null | undefined,
    isRollout: boolean,
): BioEmu2TrajectoryLane[] {
    const targetXtcFilename = isRollout ? 'rollout.xtc' : 'samples.xtc';
    const byParent = new Map<string, { topology?: CmArtifact; trajectory?: CmArtifact }>();

    for (const artifact of artifacts) {
        if (!artifact.relative_path) continue;
        const { parent, file } = splitParentAndFile(artifact.relative_path);
        const lowerFile = file.toLowerCase();
        if (lowerFile !== 'topology.cif' && lowerFile !== targetXtcFilename) continue;
        const bucket = byParent.get(parent) ?? {};
        if (lowerFile === 'topology.cif' && !bucket.topology) {
            bucket.topology = artifact;
        } else if (lowerFile === targetXtcFilename && !bucket.trajectory) {
            bucket.trajectory = artifact;
        }
        byParent.set(parent, bucket);
    }

    const mdsByCandidateId = new Map<string, CmBioEmu2MdsCoordinate>();
    for (const coord of mds?.coordinates ?? []) {
        if (coord.candidate_id) {
            mdsByCandidateId.set(coord.candidate_id, coord);
        }
    }
    const hasMdsCoordinates = mdsByCandidateId.size > 0;
    const multiX0 = hasMultipleX0Sources([...candidates]);

    interface RawLane {
        parentDir: string;
        meta: ParsedDirMeta;
        topologyArtifact: CmArtifact;
        trajectoryArtifact: CmArtifact;
    }

    const rawLanes: RawLane[] = [];
    for (const [parentDir, pair] of byParent.entries()) {
        if (!pair.topology || !pair.trajectory) continue;
        rawLanes.push({
            parentDir,
            meta: parseRunDirMetadata(parentDir),
            topologyArtifact: pair.topology,
            trajectoryArtifact: pair.trajectory,
        });
    }

    rawLanes.sort((a, b) => {
        const x0Diff = (a.meta.x0Index ?? 0) - (b.meta.x0Index ?? 0);
        if (x0Diff !== 0) return x0Diff;
        const seedDiff = (a.meta.orderedSeed ?? 0) - (b.meta.orderedSeed ?? 0);
        if (seedDiff !== 0) return seedDiff;
        const rolloutDiff = (a.meta.rolloutIndex ?? 0) - (b.meta.rolloutIndex ?? 0);
        if (rolloutDiff !== 0) return rolloutDiff;
        return a.parentDir.localeCompare(b.parentDir);
    });

    return rawLanes.map((raw, laneIdx): BioEmu2TrajectoryLane => {
        const { meta, parentDir, topologyArtifact, trajectoryArtifact } = raw;

        if (isRollout) {
            const allRolloutCandidates = candidates.filter((candidate) => {
                const coord = candidate.backend_coordinates;
                if (coord.backend !== 'bioemu2_ensemble') return false;
                if (isBioEmu2PropagationCoordinate(coord)) {
                    return coord.propagation_mode === 'rollout';
                }
                return asInteger(coord.step_index) !== null;
            });

            const matchesWithoutTarget = allRolloutCandidates.filter((candidate) => {
                const coord = candidate.backend_coordinates as Partial<CmBioEmu2PropagationCoordinates>;
                if (meta.x0Index !== null && coord.x0_index !== undefined && Number(coord.x0_index) !== meta.x0Index) {
                    return false;
                }
                if (meta.orderedSeed !== null && coord.ordered_seed !== undefined && Number(coord.ordered_seed) !== meta.orderedSeed) {
                    return false;
                }
                if (meta.rolloutIndex !== null && coord.sample_index !== undefined && Number(coord.sample_index) !== meta.rolloutIndex) {
                    return false;
                }
                return true;
            });

            const exactTargetMatches = meta.targetId
                ? matchesWithoutTarget.filter((candidate) => candidate.backend_coordinates.target_id === meta.targetId)
                : matchesWithoutTarget;
            const matched = exactTargetMatches.length > 0 ? exactTargetMatches : matchesWithoutTarget;

            const sorted = [...matched].sort((left, right) => {
                const lStep = asInteger(left.backend_coordinates.step_index) ?? 0;
                const rStep = asInteger(right.backend_coordinates.step_index) ?? 0;
                if (lStep !== rStep) return lStep - rStep;
                return left.candidate_id.localeCompare(right.candidate_id);
            });

            const firstCoord = sorted[0]?.backend_coordinates as Partial<CmBioEmu2PropagationCoordinates> | undefined;
            const resolvedX0 = meta.x0Index ?? asInteger(firstCoord?.x0_index);
            const resolvedSeed = meta.orderedSeed ?? asInteger(firstCoord?.ordered_seed);
            const resolvedRolloutIdx = meta.rolloutIndex ?? asInteger(firstCoord?.sample_index) ?? laneIdx;
            const resolvedTarget = meta.targetId ?? (typeof firstCoord?.target_id === 'string' ? firstCoord.target_id : null);

            const label = resolvedSeed !== null
                ? formatRolloutLaneHumanLabel(resolvedX0 ?? 0, resolvedSeed, resolvedRolloutIdx, 'rollout', { multiX0 })
                : `Rollout ${resolvedRolloutIdx + 1}`;

            const frames: BioEmu2TrajectoryFrame[] = sorted.map((candidate, index) => {
                const coord = candidate.backend_coordinates as Partial<CmBioEmu2PropagationCoordinates>;
                const stepIndex = asInteger(coord.step_index) ?? index;
                const sampleIndex = asInteger(coord.sample_index) ?? resolvedRolloutIdx;
                const timeNs = asFiniteNumber(coord.time_ns);
                const mdsPt = mdsByCandidateId.get(candidate.candidate_id);
                const timeSuffix = timeNs !== null ? ` (${formatPropagationTimeNs(timeNs)} ns)` : '';
                return {
                    index,
                    displayFrame: stepIndex,
                    sourceFrame: stepIndex,
                    candidateId: candidate.candidate_id,
                    stepIndex,
                    sampleIndex,
                    timeNs,
                    clusterId: mdsPt?.cluster_id ?? null,
                    mdsX: asFiniteNumber(mdsPt?.x),
                    mdsY: asFiniteNumber(mdsPt?.y),
                    physicalityStatus: candidate.physicality?.status ?? null,
                    label: `Step ${stepIndex}${timeSuffix}`,
                };
            });

            return {
                laneId: parentDir || `rollout-${laneIdx}`,
                replica: laneIdx,
                label,
                parentDir,
                targetId: resolvedTarget,
                x0Index: resolvedX0,
                orderedSeed: resolvedSeed,
                rolloutIndex: resolvedRolloutIdx,
                isTemporal: true,
                modeLabel: ROLLOUT_TRAJECTORY_MODE_LABEL,
                topologyArtifact,
                trajectoryArtifact,
                frames,
                tourOrder: frames.map((frame) => frame.displayFrame),
            };
        }

        // Equilibrium / snapshot tour lane (non-temporal)
        const allSeedCandidates = candidates.filter((candidate) => {
            const coord = candidate.backend_coordinates;
            if (coord.backend !== 'bioemu2_ensemble') return false;
            if (isBioEmu2PropagationCoordinate(coord) && coord.propagation_mode === 'rollout') return false;
            return true;
        });

        const matchesWithoutTarget = allSeedCandidates.filter((candidate) => {
            const coord = candidate.backend_coordinates;
            if (meta.x0Index !== null && coord.x0_index !== undefined && Number(coord.x0_index) !== meta.x0Index) {
                return false;
            }
            if (meta.orderedSeed !== null && coord.ordered_seed !== undefined && Number(coord.ordered_seed) !== meta.orderedSeed) {
                return false;
            }
            return true;
        });

        const exactTargetMatches = meta.targetId
            ? matchesWithoutTarget.filter((candidate) => candidate.backend_coordinates.target_id === meta.targetId)
            : matchesWithoutTarget;
        const matched = exactTargetMatches.length > 0 ? exactTargetMatches : matchesWithoutTarget;

        const sorted = [...matched].sort((left, right) => {
            const lSample = asInteger(left.backend_coordinates.sample_index) ?? 0;
            const rSample = asInteger(right.backend_coordinates.sample_index) ?? 0;
            if (hasMdsCoordinates) {
                const lMds = mdsByCandidateId.get(left.candidate_id);
                const rMds = mdsByCandidateId.get(right.candidate_id);
                const clusterDiff = compareClusterIds(lMds?.cluster_id, rMds?.cluster_id);
                if (clusterDiff !== 0) return clusterDiff;
                const lX = asFiniteNumber(lMds?.x);
                const rX = asFiniteNumber(rMds?.x);
                if (lX !== null && rX !== null && lX !== rX) return lX - rX;
                if (lX !== null && rX === null) return -1;
                if (lX === null && rX !== null) return 1;
            }
            if (lSample !== rSample) return lSample - rSample;
            return left.candidate_id.localeCompare(right.candidate_id);
        });

        const firstCoord = sorted[0]?.backend_coordinates;
        const resolvedX0 = meta.x0Index ?? asInteger(firstCoord?.x0_index);
        const resolvedSeed = meta.orderedSeed ?? asInteger(firstCoord?.ordered_seed);
        const resolvedTarget = meta.targetId ?? (typeof firstCoord?.target_id === 'string' ? firstCoord.target_id : null);
        const x0Prefix = multiX0 && resolvedX0 !== null ? `x0 #${resolvedX0 + 1} · ` : '';
        const label = resolvedSeed !== null
            ? `${x0Prefix}Seed ${resolvedSeed}`
            : `${x0Prefix}Ensemble ${laneIdx + 1}`;

        const frames: BioEmu2TrajectoryFrame[] = sorted.map((candidate, index) => {
            const coord = candidate.backend_coordinates;
            const sampleIndex = asInteger(coord.sample_index) ?? index;
            const mdsPt = mdsByCandidateId.get(candidate.candidate_id);
            const clusterId = mdsPt?.cluster_id ?? null;
            const clusterSuffix = !isUnclusteredId(clusterId) ? ` · Cluster ${String(clusterId)}` : '';
            return {
                index,
                displayFrame: sampleIndex,
                sourceFrame: sampleIndex,
                candidateId: candidate.candidate_id,
                stepIndex: null,
                sampleIndex,
                timeNs: null,
                clusterId,
                mdsX: asFiniteNumber(mdsPt?.x),
                mdsY: asFiniteNumber(mdsPt?.y),
                physicalityStatus: candidate.physicality?.status ?? null,
                label: `Sample #${sampleIndex + 1}${clusterSuffix}`,
            };
        });

        return {
            laneId: parentDir || `seed-${laneIdx}`,
            replica: laneIdx,
            label,
            parentDir,
            targetId: resolvedTarget,
            x0Index: resolvedX0,
            orderedSeed: resolvedSeed,
            rolloutIndex: null,
            isTemporal: false,
            modeLabel: EQUILIBRIUM_TOUR_MODE_LABEL,
            topologyArtifact,
            trajectoryArtifact,
            frames,
            tourOrder: frames.map((frame) => frame.displayFrame),
        };
    });
}

/**
 * Construct a governed MDSceneState using topologyFormat='mmcif' for BioEmu2 XTC playback.
 */
export function buildBioEmu2MDSceneState(
    lanes: readonly BioEmu2TrajectoryLane[],
    activeLaneId: string | null,
    frameIndex: number,
    playbackState: 'stopped' | 'playing' | 'paused',
    fps = 2,
): MDSceneState | undefined {
    if (lanes.length === 0) return undefined;
    const activeLane = lanes.find((lane) => lane.laneId === activeLaneId) ?? lanes[0];
    const validLanes = lanes.filter(
        (lane) => SHA256_RE.test(lane.topologyArtifact.sha256) && SHA256_RE.test(lane.trajectoryArtifact.sha256),
    );
    if (validLanes.length === 0) return undefined;
    const resolvedActive = validLanes.find((lane) => lane.laneId === activeLane.laneId) ?? validLanes[0];
    const clampedIdx = resolvedActive.frames.length > 0
        ? Math.max(0, Math.min(resolvedActive.frames.length - 1, frameIndex))
        : 0;
    const activeFrame = resolvedActive.frames[clampedIdx];

    const state: MDSceneState = {
        activeReplica: resolvedActive.replica,
        replicas: validLanes.map((lane) => ({
            replica: lane.replica,
            topologyArtifactId: lane.topologyArtifact.artifact_id,
            trajectoryArtifactId: lane.trajectoryArtifact.artifact_id,
            atomOrderIdentity: `bioemu2:${lane.laneId}:${lane.topologyArtifact.sha256.toLowerCase().slice(0, 16)}`,
            topologySha256: lane.topologyArtifact.sha256.toLowerCase(),
            trajectorySha256: lane.trajectoryArtifact.sha256.toLowerCase(),
            trajectoryFormat: 'xtc',
            topologyFormat: 'mmcif',
        })),
        playbackCapability: {
            supported: true,
        },
        playback: {
            state: playbackState,
            selectedFrame: activeFrame
                ? {
                    replica: resolvedActive.replica,
                    displayFrame: activeFrame.displayFrame,
                    sourceFrame: activeFrame.sourceFrame,
                    timePs: activeFrame.timeNs !== null ? activeFrame.timeNs * 1000 : activeFrame.displayFrame * 1000,
                    step: activeFrame.stepIndex ?? activeFrame.displayFrame,
                }
                : {
                    replica: resolvedActive.replica,
                    displayFrame: clampedIdx,
                    sourceFrame: clampedIdx,
                    timePs: clampedIdx * 1000,
                    step: clampedIdx,
                },
            framesPerSecond: playbackState === 'playing' ? fps : 0,
        },
    };
    const validated = validateMDSceneState(state);
    return validated.status === 'ok' ? validated.value : undefined;
}

export interface BioEmu2TrajectoryControlsProps {
    readonly lanes: readonly BioEmu2TrajectoryLane[];
    readonly mode: BioEmu2ViewerMode;
    readonly onModeChange: (mode: BioEmu2ViewerMode) => void;
    readonly activeLaneId: string | null;
    readonly onLaneChange: (laneId: string) => void;
    readonly frameIndex: number;
    readonly onFrameIndexChange: (frameIndex: number) => void;
    readonly isPlaying: boolean;
    readonly onPlayingChange: (playing: boolean) => void;
    readonly speed?: BioEmu2PlaybackSpeed;
    readonly onSpeedChange?: (speed: BioEmu2PlaybackSpeed) => void;
    readonly loop?: boolean;
    readonly onLoopChange?: (loop: boolean) => void;
    readonly controller?: StructureSceneController | null;
    readonly onSelectCandidate?: (candidateId: string) => void;
    readonly baseFps?: number;
}

const SPEEDS: readonly BioEmu2PlaybackSpeed[] = [1, 2, 4];

const triggerBlobDownload = (blob: Blob, filename: string): void => {
    const url = URL.createObjectURL(blob);
    try {
        const link = document.createElement('a');
        link.href = url;
        link.download = filename;
        link.click();
    } finally {
        URL.revokeObjectURL(url);
    }
};

export function BioEmu2TrajectoryControls({
    lanes,
    mode,
    onModeChange,
    activeLaneId,
    onLaneChange,
    frameIndex,
    onFrameIndexChange,
    isPlaying,
    onPlayingChange,
    speed: controlledSpeed,
    onSpeedChange,
    loop: controlledLoop,
    onLoopChange,
    controller,
    onSelectCandidate,
    baseFps = 2,
}: BioEmu2TrajectoryControlsProps) {
    const [localSpeed, setLocalSpeed] = useState<BioEmu2PlaybackSpeed>(1);
    const [localLoop, setLocalLoop] = useState<boolean>(true);
    const [exporting, setExporting] = useState<boolean>(false);
    const [exportStatus, setExportStatus] = useState<string | null>(null);

    const effectiveSpeed = controlledSpeed ?? localSpeed;
    const effectiveLoop = controlledLoop ?? localLoop;

    const setSpeed = useCallback((next: BioEmu2PlaybackSpeed) => {
        setLocalSpeed(next);
        onSpeedChange?.(next);
    }, [onSpeedChange]);

    const setLoop = useCallback((next: boolean) => {
        setLocalLoop(next);
        onLoopChange?.(next);
    }, [onLoopChange]);

    const activeLane = useMemo(
        () => lanes.find((lane) => lane.laneId === activeLaneId) ?? lanes[0] ?? null,
        [activeLaneId, lanes],
    );

    const totalFrames = activeLane?.frames.length ?? 0;
    const clampedFrameIndex = totalFrames > 0 ? Math.max(0, Math.min(totalFrames - 1, frameIndex)) : 0;
    const activeFrame = activeLane?.frames[clampedFrameIndex] ?? null;

    const frameIndexRef = useRef(clampedFrameIndex);
    frameIndexRef.current = clampedFrameIndex;
    const onFrameIndexChangeRef = useRef(onFrameIndexChange);
    onFrameIndexChangeRef.current = onFrameIndexChange;
    const onPlayingChangeRef = useRef(onPlayingChange);
    onPlayingChangeRef.current = onPlayingChange;
    const onSelectCandidateRef = useRef(onSelectCandidate);
    onSelectCandidateRef.current = onSelectCandidate;

    const commitFrameIndex = useCallback((nextIdx: number) => {
        if (!activeLane || activeLane.frames.length === 0) return;
        const bounded = Math.max(0, Math.min(activeLane.frames.length - 1, nextIdx));
        onFrameIndexChangeRef.current(bounded);
        const candidateId = activeLane.frames[bounded]?.candidateId;
        if (candidateId) {
            onSelectCandidateRef.current?.(candidateId);
        }
    }, [activeLane]);

    useEffect(() => {
        if (mode !== 'trajectory' || !isPlaying || !activeLane || activeLane.frames.length <= 1 || exporting) {
            return undefined;
        }
        const intervalMs = Math.max(80, Math.round(1000 / (baseFps * effectiveSpeed)));
        const timer = window.setInterval(() => {
            const next = frameIndexRef.current + 1;
            if (next < activeLane.frames.length) {
                onFrameIndexChangeRef.current(next);
                const candidateId = activeLane.frames[next]?.candidateId;
                if (candidateId) onSelectCandidateRef.current?.(candidateId);
            } else if (effectiveLoop) {
                onFrameIndexChangeRef.current(0);
                const candidateId = activeLane.frames[0]?.candidateId;
                if (candidateId) onSelectCandidateRef.current?.(candidateId);
            } else {
                onPlayingChangeRef.current(false);
            }
        }, intervalMs);
        return () => window.clearInterval(timer);
    }, [activeLane, baseFps, effectiveLoop, effectiveSpeed, exporting, isPlaying, mode]);

    const handleModeSelect = (nextMode: BioEmu2ViewerMode) => {
        if (nextMode === mode) return;
        if (nextMode === 'static' && isPlaying) {
            onPlayingChange(false);
        }
        setExportStatus(null);
        onModeChange(nextMode);
    };

    const handleLaneSelect = (nextLaneId: string) => {
        if (isPlaying) onPlayingChange(false);
        setExportStatus(null);
        onLaneChange(nextLaneId);
        onFrameIndexChange(0);
        const nextLane = lanes.find((lane) => lane.laneId === nextLaneId);
        const firstCandidateId = nextLane?.frames[0]?.candidateId;
        if (firstCandidateId) onSelectCandidate?.(firstCandidateId);
    };

    const handlePrev = () => {
        if (totalFrames <= 1) return;
        const prev = clampedFrameIndex > 0
            ? clampedFrameIndex - 1
            : (effectiveLoop ? totalFrames - 1 : 0);
        commitFrameIndex(prev);
    };

    const handleNext = () => {
        if (totalFrames <= 1) return;
        const next = clampedFrameIndex < totalFrames - 1
            ? clampedFrameIndex + 1
            : (effectiveLoop ? 0 : totalFrames - 1);
        commitFrameIndex(next);
    };

    const handleTogglePlay = () => {
        if (totalFrames <= 1) return;
        if (!isPlaying && clampedFrameIndex >= totalFrames - 1 && !effectiveLoop) {
            commitFrameIndex(0);
        }
        onPlayingChange(!isPlaying);
    };

    const handleExportWebM = async () => {
        if (!activeLane || exporting) return;
        if (mode !== 'trajectory') {
            setExportStatus('Switch to trajectory mode to export WebM.');
            return;
        }
        const capabilityProven = supportsGovernedWebMExport();
        if (!controller) {
            setExportStatus('3D viewer controller is not ready for WebM export yet.');
            return;
        }
        if (activeLane.frames.length === 0) {
            setExportStatus('No frames available to export for the selected lane.');
            return;
        }
        if (isPlaying) {
            onPlayingChange(false);
        }

        const targetFrames = activeLane.frames.slice(0, MOVIE_EXPORT_LIMITS.maxFrames);
        const minFpsForDuration = Math.ceil(targetFrames.length / MOVIE_EXPORT_LIMITS.maxDurationSeconds);
        const requestedFps = Math.min(
            MOVIE_EXPORT_LIMITS.maxFps,
            Math.max(1, Math.round(baseFps * effectiveSpeed), minFpsForDuration),
        );
        const outputFileName = `${safeFileSlug(`bioemu2-${activeLane.label}`)}.webm`;
        const snapshotSha = SHA256_RE.test(activeLane.trajectoryArtifact.sha256)
            ? activeLane.trajectoryArtifact.sha256.toLowerCase()
            : '0'.repeat(64);

        const movieFrames: MovieFrame[] = targetFrames.map((frame, index) => ({
            kind: 'coordinate_trajectory',
            trajectoryId: activeLane.trajectoryArtifact.artifact_id,
            replica: activeLane.replica,
            displayFrame: index,
            sourceFrame: frame.displayFrame,
            timePs: frame.timeNs !== null ? frame.timeNs * 1000 : frame.displayFrame * 1000,
            step: frame.stepIndex ?? frame.displayFrame,
        }));

        const stepper: AuthoritativeFrameStepper = {
            sourceKind: 'coordinate_trajectory',
            provenanceRef: `bioemu2:${activeLane.laneId}`,
            sourceBindings: [
                {
                    kind: 'document',
                    resourceId: activeLane.topologyArtifact.artifact_id,
                    sha256: activeLane.topologyArtifact.sha256.toLowerCase(),
                    required: true,
                },
                {
                    kind: 'trajectory',
                    resourceId: activeLane.trajectoryArtifact.artifact_id,
                    sha256: activeLane.trajectoryArtifact.sha256.toLowerCase(),
                    required: true,
                    capabilityId: 'trajectories',
                },
            ],
            frames: movieFrames,
            apply: async (movieFrame, signal) => {
                if (signal.aborted) {
                    return { status: 'cancelled', reason: 'Movie export cancelled' };
                }
                if (movieFrame.kind !== 'coordinate_trajectory') {
                    return { status: 'unsupported', reason: 'Expected coordinate trajectory frame', capabilityId: 'export-webm-v1' };
                }
                const laneFrame = targetFrames[movieFrame.displayFrame];
                if (!laneFrame) {
                    return { status: 'unsupported', reason: 'Trajectory frame index out of bounds', capabilityId: 'export-webm-v1' };
                }
                return controller.selectMDSourceFrame({
                    replica: activeLane.replica,
                    displayFrame: laneFrame.displayFrame,
                    sourceFrame: laneFrame.sourceFrame,
                    timePs: laneFrame.timeNs !== null ? laneFrame.timeNs * 1000 : laneFrame.displayFrame * 1000,
                    step: laneFrame.stepIndex ?? laneFrame.displayFrame,
                });
            },
        };

        const request: MovieExportRequestV1 = {
            fps: requestedFps,
            bitrate: 4_000_000,
            outputFileName,
            codec: 'video/webm;codecs=vp9',
            sourceSnapshotSha256: snapshotSha,
            capabilityProven,
        };

        setExporting(true);
        setExportStatus(capabilityProven ? `Encoding 0/${targetFrames.length} frames…` : 'Checking browser WebM/VP9 support…');
        try {
            const result = await controller.exportWebM(stepper, request, (completed) => {
                setExportStatus(`Encoding frame ${completed}/${targetFrames.length}…`);
            });
            if (result.status === 'ok') {
                triggerBlobDownload(result.value.blob, outputFileName);
                setExportStatus(`Exported ${result.value.completedFrames} frames to ${outputFileName}.`);
            } else if (result.status === 'unsupported') {
                setExportStatus(`WebM export unavailable in this browser: ${result.reason}`);
            } else if (result.status === 'cancelled' || result.status === 'ambiguous') {
                setExportStatus(result.reason);
            } else {
                setExportStatus(`WebM export failed: ${result.error.message}`);
            }
        } catch (err) {
            const msg = err instanceof Error ? err.message : String(err);
            setExportStatus(`WebM export failed: ${msg}`);
        } finally {
            setExporting(false);
        }
    };

    if (!activeLane) return null;

    const movieButtonLabel = activeLane.isTemporal ? 'Trajectory movie' : 'Snapshot tour';
    const webmSupported = supportsGovernedWebMExport();

    return (
        <div
            data-bioemu2-trajectory-controls="true"
            data-bioemu2-viewer-mode={mode}
            data-bioemu2-temporal={String(activeLane.isTemporal)}
            className="rounded-xl border border-slate-800 bg-slate-900/80 p-3 text-xs text-slate-200 space-y-2.5"
        >
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="inline-flex rounded-lg border border-slate-700 bg-slate-950/70 p-0.5" role="group" aria-label="3D viewer mode">
                    <button
                        type="button"
                        data-bioemu2-mode-btn="static"
                        aria-pressed={mode === 'static'}
                        onClick={() => handleModeSelect('static')}
                        className={`rounded-md px-2.5 py-1 text-[11px] font-medium transition-colors ${
                            mode === 'static'
                                ? 'bg-orange-500/20 text-orange-200 border border-orange-400/40'
                                : 'text-slate-400 hover:text-slate-200 border border-transparent'
                        }`}
                    >
                        Static conformer
                    </button>
                    <button
                        type="button"
                        data-bioemu2-mode-btn="trajectory"
                        aria-pressed={mode === 'trajectory'}
                        onClick={() => handleModeSelect('trajectory')}
                        className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-[11px] font-medium transition-colors ${
                            mode === 'trajectory'
                                ? 'bg-sky-500/20 text-sky-200 border border-sky-400/40'
                                : 'text-slate-400 hover:text-slate-200 border border-transparent'
                        }`}
                    >
                        <Film className="h-3.5 w-3.5" aria-hidden="true" />
                        {movieButtonLabel}
                    </button>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                    {lanes.length > 1 ? (
                        <label className="inline-flex items-center gap-1.5 text-[11px] text-slate-400">
                            <span>Lane</span>
                            <select
                                aria-label="Trajectory lane"
                                data-bioemu2-lane-select="true"
                                value={activeLane.laneId}
                                onChange={(event) => handleLaneSelect(event.target.value)}
                                className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-100 focus:border-sky-400 focus:outline-none"
                            >
                                {lanes.map((lane) => (
                                    <option key={lane.laneId} value={lane.laneId}>
                                        {lane.label} ({lane.frames.length} {lane.frames.length === 1 ? 'frame' : 'frames'})
                                    </option>
                                ))}
                            </select>
                        </label>
                    ) : (
                        <span
                            data-bioemu2-lane-label="true"
                            className="rounded-md border border-slate-700 bg-slate-950/70 px-2 py-1 text-[11px] font-medium text-slate-300"
                        >
                            {activeLane.label}
                        </span>
                    )}

                    <span
                        data-bioemu2-mode-label="true"
                        className={`rounded-md border px-2 py-1 text-[10px] font-medium ${
                            activeLane.isTemporal
                                ? 'border-indigo-500/35 bg-indigo-500/10 text-indigo-200'
                                : 'border-amber-500/35 bg-amber-500/10 text-amber-200'
                        }`}
                    >
                        {activeLane.modeLabel}
                    </span>
                </div>
            </div>

            {mode === 'trajectory' && (
                <div className="space-y-2 border-t border-slate-800/90 pt-2.5">
                    <div className="flex flex-wrap items-center gap-2">
                        <div className="inline-flex items-center gap-1">
                            <button
                                type="button"
                                aria-label="Previous frame"
                                data-bioemu2-prev-frame="true"
                                onClick={handlePrev}
                                disabled={totalFrames <= 1 || (!effectiveLoop && clampedFrameIndex <= 0)}
                                className="rounded-md border border-slate-700 bg-slate-950/80 p-1.5 text-slate-200 hover:border-slate-500 hover:bg-slate-800 disabled:opacity-40"
                            >
                                <SkipBack className="h-3.5 w-3.5" aria-hidden="true" />
                            </button>
                            <button
                                type="button"
                                aria-label={isPlaying ? 'Pause trajectory' : 'Play trajectory'}
                                data-bioemu2-play-toggle="true"
                                onClick={handleTogglePlay}
                                disabled={totalFrames <= 1 || exporting}
                                className="inline-flex items-center gap-1 rounded-md border border-sky-500/50 bg-sky-500/20 px-2.5 py-1.5 text-[11px] font-semibold text-sky-100 hover:bg-sky-500/30 disabled:opacity-40"
                            >
                                {isPlaying ? (
                                    <>
                                        <Pause className="h-3.5 w-3.5" aria-hidden="true" />
                                        Pause
                                    </>
                                ) : (
                                    <>
                                        <Play className="h-3.5 w-3.5" aria-hidden="true" />
                                        Play
                                    </>
                                )}
                            </button>
                            <button
                                type="button"
                                aria-label="Next frame"
                                data-bioemu2-next-frame="true"
                                onClick={handleNext}
                                disabled={totalFrames <= 1 || (!effectiveLoop && clampedFrameIndex >= totalFrames - 1)}
                                className="rounded-md border border-slate-700 bg-slate-950/80 p-1.5 text-slate-200 hover:border-slate-500 hover:bg-slate-800 disabled:opacity-40"
                            >
                                <SkipForward className="h-3.5 w-3.5" aria-hidden="true" />
                            </button>
                        </div>

                        <input
                            type="range"
                            aria-label="Trajectory frame scrubber"
                            data-bioemu2-scrubber="true"
                            min={0}
                            max={Math.max(0, totalFrames - 1)}
                            step={1}
                            value={clampedFrameIndex}
                            disabled={totalFrames <= 1 || exporting}
                            onChange={(event) => commitFrameIndex(Number(event.target.value))}
                            className="min-w-[140px] flex-1 accent-sky-400"
                        />

                        <div className="inline-flex items-center rounded-md border border-slate-700 bg-slate-950/80 p-0.5" role="group" aria-label="Playback speed">
                            {SPEEDS.map((spd) => (
                                <button
                                    key={spd}
                                    type="button"
                                    data-bioemu2-speed-btn={String(spd)}
                                    aria-pressed={effectiveSpeed === spd}
                                    onClick={() => setSpeed(spd)}
                                    className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-medium transition-colors ${
                                        effectiveSpeed === spd
                                            ? 'bg-sky-500/25 text-sky-200'
                                            : 'text-slate-400 hover:text-slate-200'
                                    }`}
                                >
                                    {spd}x
                                </button>
                            ))}
                        </div>

                        <button
                            type="button"
                            aria-pressed={effectiveLoop}
                            data-bioemu2-loop-toggle="true"
                            onClick={() => setLoop(!effectiveLoop)}
                            className={`inline-flex items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-medium transition-colors ${
                                effectiveLoop
                                    ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200'
                                    : 'border-slate-700 bg-slate-950/80 text-slate-400 hover:text-slate-200'
                            }`}
                        >
                            <Repeat className="h-3 w-3" aria-hidden="true" />
                            Loop
                        </button>

                        <button
                            type="button"
                            data-bioemu2-export-webm="true"
                            onClick={() => void handleExportWebM()}
                            disabled={exporting || totalFrames === 0}
                            title={webmSupported ? 'Export VP9 WebM video of this lane' : 'WebM/VP9 MediaRecorder is unavailable in this browser'}
                            className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-950/80 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-slate-500 hover:bg-slate-800 disabled:opacity-40"
                        >
                            <Video className="h-3.5 w-3.5" aria-hidden="true" />
                            {exporting ? 'Exporting…' : 'Export WebM'}
                        </button>
                    </div>

                    <div
                        data-bioemu2-frame-readout="true"
                        className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-300"
                    >
                        <div className="flex flex-wrap items-center gap-2 font-mono">
                            <span className="text-white font-semibold">
                                Frame {totalFrames > 0 ? clampedFrameIndex + 1 : 0} / {totalFrames}
                            </span>
                            {activeFrame && activeLane.isTemporal && (
                                <>
                                    <span className="text-slate-500">·</span>
                                    <span>Step {activeFrame.stepIndex ?? activeFrame.displayFrame}</span>
                                    {activeFrame.timeNs !== null && (
                                        <>
                                            <span className="text-slate-500">·</span>
                                            <span className="text-sky-300">{formatPropagationTimeNs(activeFrame.timeNs)} ns</span>
                                        </>
                                    )}
                                </>
                            )}
                            {activeFrame && !activeLane.isTemporal && (
                                <>
                                    <span className="text-slate-500">·</span>
                                    <span>Sample #{(activeFrame.sampleIndex ?? activeFrame.displayFrame) + 1}</span>
                                    <span className="text-slate-500">·</span>
                                    <span className="text-amber-300">
                                        {!isUnclusteredId(activeFrame.clusterId)
                                            ? `Cluster ${String(activeFrame.clusterId)}`
                                            : 'Unclustered'}
                                    </span>
                                    {activeFrame.mdsX !== null && (
                                        <>
                                            <span className="text-slate-500">·</span>
                                            <span className="text-slate-400">MDS1 {activeFrame.mdsX.toFixed(2)}</span>
                                        </>
                                    )}
                                </>
                            )}
                        </div>
                        {activeFrame && (
                            <span className="font-mono text-[10px] text-slate-500">
                                XTC idx {activeFrame.displayFrame}
                                {activeFrame.candidateId ? ` · ${activeFrame.candidateId}` : ''}
                            </span>
                        )}
                    </div>

                    {exportStatus && (
                        <div
                            role="status"
                            data-bioemu2-export-status="true"
                            className="rounded-md border border-slate-700/80 bg-slate-950/70 px-2.5 py-1.5 text-[11px] text-slate-300"
                        >
                            {exportStatus}
                        </div>
                    )}
                </div>
            )}
        </div>
    );
}
