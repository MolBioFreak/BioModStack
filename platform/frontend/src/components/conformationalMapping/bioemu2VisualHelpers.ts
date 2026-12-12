import type {
    CmArtifact,
    CmBioEmu2PropagationCoordinates,
    CmBioEmu2PropagationMode,
    CmBioEmu2PropagationX0Source,
} from './conformationalMappingApi';
import {
    candidateLabel,
    formatPropagationTimeNs,
    isBioEmu2PropagationCoordinate,
    type CmCandidate,
} from './conformationalMappingSemantics';

export interface BioEmu2RolloutRmsdSeries {
    rollout_id: string;
    target_id: string;
    x0_index: number;
    x0_source_sha256?: string;
    x0_candidate_id?: string | null;
    ordered_seed: number;
    sample_index: number;
    time_ns: number[];
    rmsd_to_x0_angstrom: number[];
    step_indices?: number[];
    candidate_ids?: string[];
}

export interface BioEmu2RolloutRmsdPayload {
    schema_name: 'bioemu2_rollout_rmsd';
    schema_version: 1;
    atom_selection: string;
    lag_time_ns: number;
    units: string;
    time_units: string;
    rollouts: BioEmu2RolloutRmsdSeries[];
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
    value !== null && typeof value === 'object' && !Array.isArray(value);

const isFiniteNonNegNumber = (value: unknown): value is number =>
    typeof value === 'number' && Number.isFinite(value) && value >= 0;

export function parseBioEmu2RolloutRmsdArtifact(value: unknown): BioEmu2RolloutRmsdPayload {
    if (!isRecord(value)) {
        throw new Error('Rollout RMSD artifact must be a JSON object.');
    }
    if (value.schema_name !== 'bioemu2_rollout_rmsd' || value.schema_version !== 1) {
        throw new Error('Unsupported rollout RMSD artifact schema.');
    }
    if (typeof value.lag_time_ns !== 'number' || !Number.isFinite(value.lag_time_ns) || value.lag_time_ns <= 0) {
        throw new Error('Rollout RMSD artifact lag_time_ns is invalid.');
    }
    if (!Array.isArray(value.rollouts)) {
        throw new Error('Rollout RMSD artifact rollouts must be an array.');
    }
    const rollouts: BioEmu2RolloutRmsdSeries[] = value.rollouts.map((entry, idx) => {
        if (!isRecord(entry)) {
            throw new Error(`Rollout RMSD entry ${idx} is malformed.`);
        }
        if (typeof entry.rollout_id !== 'string' || !entry.rollout_id.trim()) {
            throw new Error(`Rollout RMSD entry ${idx} is missing rollout_id.`);
        }
        if (typeof entry.target_id !== 'string' || !entry.target_id.trim()) {
            throw new Error(`Rollout RMSD entry ${idx} is missing target_id.`);
        }
        if (!Number.isInteger(entry.x0_index) || (entry.x0_index as number) < 0) {
            throw new Error(`Rollout RMSD entry ${idx} has invalid x0_index.`);
        }
        if (!Number.isInteger(entry.ordered_seed)) {
            throw new Error(`Rollout RMSD entry ${idx} has invalid ordered_seed.`);
        }
        if (!Number.isInteger(entry.sample_index) || (entry.sample_index as number) < 0) {
            throw new Error(`Rollout RMSD entry ${idx} has invalid sample_index.`);
        }
        if (!Array.isArray(entry.time_ns) || !Array.isArray(entry.rmsd_to_x0_angstrom)
            || entry.time_ns.length !== entry.rmsd_to_x0_angstrom.length) {
            throw new Error(`Rollout RMSD entry ${idx} has mismatched time_ns / rmsd_to_x0_angstrom.`);
        }
        const timeNs = entry.time_ns.map((t, frameIdx) => {
            if (!isFiniteNonNegNumber(t)) {
                throw new Error(`Rollout RMSD entry ${idx} time_ns[${frameIdx}] is invalid.`);
            }
            return t;
        });
        const rmsd = entry.rmsd_to_x0_angstrom.map((r, frameIdx) => {
            if (!isFiniteNonNegNumber(r)) {
                throw new Error(`Rollout RMSD entry ${idx} rmsd_to_x0_angstrom[${frameIdx}] is invalid.`);
            }
            return r;
        });
        let stepIndices: number[] | undefined;
        if (Array.isArray(entry.step_indices) && entry.step_indices.length === timeNs.length) {
            if (entry.step_indices.every((s) => Number.isInteger(s) && (s as number) >= 0)) {
                stepIndices = entry.step_indices as number[];
            }
        }
        let candidateIds: string[] | undefined;
        if (Array.isArray(entry.candidate_ids) && entry.candidate_ids.length === timeNs.length) {
            if (entry.candidate_ids.every((cid) => typeof cid === 'string' && cid.trim().length > 0)) {
                candidateIds = (entry.candidate_ids as string[]).map((cid) => cid.trim());
            }
        }
        return {
            rollout_id: entry.rollout_id.trim(),
            target_id: entry.target_id.trim(),
            x0_index: entry.x0_index as number,
            ...(typeof entry.x0_source_sha256 === 'string' ? { x0_source_sha256: entry.x0_source_sha256 } : {}),
            ...(entry.x0_candidate_id === null || typeof entry.x0_candidate_id === 'string'
                ? { x0_candidate_id: entry.x0_candidate_id }
                : {}),
            ordered_seed: entry.ordered_seed as number,
            sample_index: entry.sample_index as number,
            time_ns: timeNs,
            rmsd_to_x0_angstrom: rmsd,
            ...(stepIndices ? { step_indices: stepIndices } : {}),
            ...(candidateIds ? { candidate_ids: candidateIds } : {}),
        };
    });
    return {
        schema_name: 'bioemu2_rollout_rmsd',
        schema_version: 1,
        atom_selection: typeof value.atom_selection === 'string' && value.atom_selection ? value.atom_selection : 'CA',
        lag_time_ns: value.lag_time_ns,
        units: typeof value.units === 'string' && value.units ? value.units : 'angstrom',
        time_units: typeof value.time_units === 'string' && value.time_units ? value.time_units : 'ns',
        rollouts,
    };
}

export function findBioEmu2RolloutRmsdArtifact(
    artifacts: CmArtifact[],
    sourcePath?: string | null,
): CmArtifact | null {
    if (sourcePath) {
        const exact = artifacts.find((art) => art.relative_path === sourcePath);
        if (exact) return exact;
    }
    return artifacts.find((art) => (
        art.candidate_id == null
        && (
            art.relative_path.endsWith('bioemu2_rollout_rmsd_v1.json')
            || (art.relative_path.toLowerCase().includes('rollout_rmsd') && art.relative_path.toLowerCase().endsWith('.json'))
        )
    )) ?? null;
}

export function hasMultipleX0Sources(candidates: CmCandidate[]): boolean {
    const seen = new Set<number>();
    for (const candidate of candidates) {
        if (isBioEmu2PropagationCoordinate(candidate.backend_coordinates)) {
            seen.add(Number(candidate.backend_coordinates.x0_index));
            if (seen.size > 1) return true;
        }
    }
    return false;
}

export function formatCandidateHumanLabel(
    candidate: CmCandidate,
    options?: { multiX0?: boolean; includeTarget?: boolean },
): string {
    const coord = candidate.backend_coordinates;
    const backend = coord.backend;
    const target = typeof coord.target_id === 'string' ? coord.target_id : '';
    const targetPrefix = options?.includeTarget && target ? `${target} · ` : '';
    if (backend === 'bioemu2_ensemble' && isBioEmu2PropagationCoordinate(coord)) {
        const x0Number = Number(coord.x0_index) + 1;
        const seed = String(coord.ordered_seed);
        const sampleNumber = Number(coord.sample_index) + 1;
        const x0Prefix = options?.multiX0 ? `x0 #${x0Number} · ` : '';
        if (coord.propagation_mode === 'rollout') {
            const step = Number(coord.step_index);
            const timeStr = formatPropagationTimeNs(Number(coord.time_ns));
            return `${targetPrefix}${x0Prefix}Rollout ${sampleNumber} · seed ${seed} · step ${step} (${timeStr} ns)`;
        }
        const lagStr = formatPropagationTimeNs(Number(coord.lag_time_ns));
        return `${targetPrefix}${x0Prefix}Sample ${sampleNumber} · seed ${seed} (t=${lagStr} ns)`;
    }
    if (backend === 'bioemu2_ensemble') {
        const seed = String(coord.ordered_seed);
        const sampleNumber = Number(coord.sample_index) + 1;
        return `${targetPrefix}Seed ${seed} · sample ${sampleNumber}`;
    }
    try {
        return candidateLabel(candidate);
    } catch {
        return candidate.candidate_id;
    }
}

export function formatCandidateCardHeader(
    candidate: CmCandidate,
    index: number,
    options?: { multiX0?: boolean },
): { title: string; subtitle: string } {
    const coord = candidate.backend_coordinates;
    const backend = coord.backend;
    const target = typeof coord.target_id === 'string' ? coord.target_id : '';
    if (backend === 'bioemu2_ensemble' && isBioEmu2PropagationCoordinate(coord)) {
        const x0Number = Number(coord.x0_index) + 1;
        const seed = String(coord.ordered_seed);
        const sampleNumber = Number(coord.sample_index) + 1;
        const x0Prefix = options?.multiX0 ? `x0 #${x0Number} · ` : '';
        if (coord.propagation_mode === 'rollout') {
            const step = Number(coord.step_index);
            const timeStr = formatPropagationTimeNs(Number(coord.time_ns));
            return {
                title: `${x0Prefix}Rollout ${sampleNumber} · Step ${step} (${timeStr} ns)`,
                subtitle: `${target} · x0 #${x0Number} · seed ${seed}`,
            };
        }
        const lagStr = formatPropagationTimeNs(Number(coord.lag_time_ns));
        return {
            title: `${x0Prefix}Sample ${sampleNumber} · Seed ${seed} (${lagStr} ns)`,
            subtitle: `${target} · x0 #${x0Number}`,
        };
    }
    if (backend === 'bioemu2_ensemble') {
        const seed = String(coord.ordered_seed);
        const sampleNumber = Number(coord.sample_index) + 1;
        return {
            title: `Seed ${seed} · Sample ${sampleNumber}`,
            subtitle: target || `Candidate ${index + 1}`,
        };
    }
    let subtitle = '';
    try {
        subtitle = candidateLabel(candidate);
    } catch {
        subtitle = candidate.candidate_id;
    }
    return {
        title: `Candidate ${index + 1}`,
        subtitle,
    };
}

export function formatRolloutLaneHumanLabel(
    x0Index: number,
    orderedSeed: number,
    sampleIndex: number,
    mode: CmBioEmu2PropagationMode,
    options?: { multiX0?: boolean },
): string {
    const x0Prefix = options?.multiX0 ? `x0 #${x0Index + 1} · ` : '';
    const kind = mode === 'rollout' ? `Rollout ${sampleIndex + 1}` : `Sample ${sampleIndex + 1}`;
    return `${x0Prefix}${kind} · seed ${orderedSeed}`;
}

export function formatX0SourceLabel(source: CmBioEmu2PropagationX0Source): string {
    const raw = source.label?.trim();
    if (!raw) return `x0 #${source.x0_index + 1}`;
    let cleaned = raw;
    if (source.x0_candidate_id && cleaned.endsWith(`: ${source.x0_candidate_id}`)) {
        cleaned = cleaned.slice(0, -(`: ${source.x0_candidate_id}`).length).trim();
    } else {
        cleaned = cleaned.replace(/:\s*cm_[a-z0-9_]+$/i, '').trim();
    }
    return cleaned || `x0 #${source.x0_index + 1}`;
}

export function resolveRolloutPointCandidateId(
    rollout: BioEmu2RolloutRmsdSeries,
    frameIdx: number,
    candidates: CmCandidate[],
): string | null {
    const direct = rollout.candidate_ids?.[frameIdx];
    if (direct && candidates.some((c) => c.candidate_id === direct)) {
        return direct;
    }
    const stepIdx = rollout.step_indices?.[frameIdx] ?? frameIdx;
    const matched = candidates.find((candidate) => {
        if (!isBioEmu2PropagationCoordinate(candidate.backend_coordinates)) return false;
        const coord = candidate.backend_coordinates as CmBioEmu2PropagationCoordinates;
        return coord.x0_index === rollout.x0_index
            && coord.ordered_seed === rollout.ordered_seed
            && coord.sample_index === rollout.sample_index
            && coord.step_index === stepIdx;
    });
    return matched?.candidate_id ?? direct ?? null;
}
