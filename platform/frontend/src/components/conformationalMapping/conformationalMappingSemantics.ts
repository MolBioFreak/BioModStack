import type {
    CmArtifact,
    CmBioEmu2ConvergenceRollout,
    CmBioEmu2ConvergenceRolloutStatus,
    CmBioEmu2ConvergenceStatus,
    CmBioEmu2ConvergenceSummary,
    CmBioEmu2MdsClusterSummary,
    CmBioEmu2MdsCoordinate,
    CmBioEmu2MdsStatsRunRef,
    CmBioEmu2MdsStatus,
    CmBioEmu2MdsSummary,
    CmBioEmu2PhysicalityMode,
    CmBioEmu2PropagationCoordinates,
    CmBioEmu2PropagationMode,
    CmBioEmu2PropagationSettings,
    CmBioEmu2PropagationX0Source,
    CmBioEmu2SamplingKind,
    CmCandidatePhysicality,
    CmCandidatePhysicalityStatus,
    CmFrustratometerRequiredness,
    CmFrustratometerSelectionMode,
    CmFrustratometerSummary,
    CmFrustratometerSummaryStatus,
    CmLandscapeRow,
    CmLegacyLandscapeRow,
    CmRecord,
    CmResults,
} from './conformationalMappingApi';

export const APPROVED_CM_CONTRACTS = new Set([
    'conformational_mapping_protenix_v1',
    'conformational_mapping_opendde_v1',
    'conformational_mapping_bioemu2_v1',
    'conformational_mapping_confornets_v1',
    'conformational_mapping_import_v1',
    'conformational_mapping_analysis_v1',
    'conformational_mapping_resampling_v1',
]);

export const CANONICAL_AMINO_ACIDS = ['A', 'C', 'D', 'E', 'F', 'G', 'H', 'I', 'K', 'L', 'M', 'N', 'P', 'Q', 'R', 'S', 'T', 'V', 'W', 'Y'] as const;
const SHA256 = /^[0-9a-f]{64}$/;

export interface CmCandidate {
    candidate_id: string;
    backend_coordinates: Record<string, unknown>;
    authoritative_structure_path: string;
    authoritative_structure_sha256: string;
    sidecar_paths: string[];
    physicality?: CmCandidatePhysicality;
}

export interface CmEnsemble {
    schema_name: 'cm_ensemble';
    schema_version: 1;
    request_id: string;
    request_sha256: string;
    source_snapshot_sha256: string;
    backend: string;
    runtime_identity: string;
    container_digest: string;
    checkpoint_sha256: string;
    feature_policy_sha256: string;
    expected_cardinality: number;
    expected_coordinates: Array<Record<string, unknown>>;
    candidates: CmCandidate[];
    native_manifest_path: string;
    native_manifest_sha256: string;
    warnings: string[];
    omissions: string[];
    terminal_status: string;
    started_at: string;
    completed_at: string;
    resumable: boolean;
    resume_key: string;
    sampling_kind?: CmBioEmu2SamplingKind;
    propagation?: CmBioEmu2PropagationSettings;
}

export interface CmStructureMapRow {
    entity_instance_id: string;
    source_entity_id: string;
    source_model: number;
    label_asym_id: string;
    auth_asym_id: string;
    label_seq_id: number;
    auth_seq_id: number;
    insertion_code: string;
    residue_name: string;
    sequence_index: number;
    pdb_chain_id: string;
    pdb_residue_id: number;
    pdb_insertion_code: string;
    model_position: number;
    backbone_atoms: Record<string, string | null>;
    selected_altloc: string;
    model_decision: string;
    status: string;
    reason: string | null;
}

export interface CmStructureMap {
    target_id: string;
    candidate_id: string;
    original_cif_sha256: string;
    source_format: string;
    source_sha256: string;
    source_bytes: number;
    normalized_pdb_sha256: string;
    selected_source_model: number;
    altloc_policy: string;
    normalizer_version: string;
    rows: CmStructureMapRow[];
}

export interface CmAnalysisResult {
    source_row_key: string;
    identity: Record<string, unknown>;
    status: 'robust' | 'conditional' | 'insufficient_support';
    expected_coordinate_count: number;
    valid_coordinate_count: number;
    outer_support_fraction: number;
    coordinate_support_fraction: number;
    hierarchical_mean: number | null;
    hotspot_score: number | null;
    switch_score: number | null;
    failure_reason: string | null;
    components: Record<string, unknown>;
    sort_keys: Record<string, unknown>;
}

export interface CmStatsRunRef {
    role?: string;
    run_id: string;
    workspace_id?: string;
    tool_id?: string;
    tool_version?: string;
    method_version?: string | null;
}

export interface CmAnalysis {
    analysis_id: string;
    source_ensemble_sha256: string;
    source_landscape_sha256: string;
    formula_version: string;
    expected_strata: string[];
    results: CmAnalysisResult[];
    exclusions: Array<Record<string, unknown>>;
    pair_ledger: Array<Record<string, unknown>>;
    support_records: Array<Record<string, unknown>>;
    ranking_policy: Record<string, unknown>;
    clash_records: Array<Record<string, unknown>>;
    stats_status?: 'available' | 'unavailable';
    stats_unavailable_reason?: string | null;
    stats_runs?: CmStatsRunRef[];
}

export interface CmLandscapeResidue {
    key: string;
    entity_instance_id: string;
    source_entity_id: string | null;
    label_asym_id: string | null;
    label_seq_id: number | null;
    auth_asym_id: string;
    auth_seq_id: string;
    insertion_code: string;
    sequence_index: number;
    wt: string;
    pdb_chain_id: string;
    pdb_residue_id: number | null;
    pdb_insertion_code: string | null;
    model_position: number;
    residue_name: string | null;
    slots: CmLandscapeRow[];
}

export interface LegacyCmLandscapeResidue {
    key: string;
    candidate_id: string;
    entity_instance_id: string;
    auth_asym_id: string;
    auth_seq_id: string;
    insertion_code: string;
    sequence_index: number;
    wt: string;
    slots: CmLegacyLandscapeRow[];
    provenance: Record<string, unknown>;
}

const object = (value: unknown, message: string): Record<string, unknown> => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(message);
    return value as Record<string, unknown>;
};
const string = (value: unknown, message: string): string => {
    if (typeof value !== 'string' || !value) throw new Error(message);
    return value;
};
const sha = (value: unknown, message: string): string => {
    const result = string(value, message);
    if (!SHA256.test(result)) throw new Error(message);
    return result;
};
const integer = (value: unknown, message: string, minimum?: number): number => {
    if (!Number.isInteger(value) || (minimum !== undefined && (value as number) < minimum)) throw new Error(message);
    return value as number;
};
const BIOEMU2_PROPAGATION_EXTRA_KEYS = [
    'sampling_kind',
    'propagation_mode',
    'x0_index',
    'x0_source_sha256',
    'x0_candidate_id',
    'lag_time_ns',
    'step_index',
    'time_ns',
] as const;
const BIOEMU2_PROPAGATION_COORD_KEYS = new Set<string>([
    'backend',
    'target_id',
    'ordered_seed',
    'sample_index',
    ...BIOEMU2_PROPAGATION_EXTRA_KEYS,
]);
const BIOEMU2_ENSEMBLE_PROPAGATION_KEYS = new Set([
    'propagation_mode',
    'lag_time_ns',
    'rollout_steps',
    'x0_sources',
]);
const BIOEMU2_X0_SOURCE_KEYS = new Set([
    'x0_index',
    'source_id',
    'staged_path',
    'content_sha256',
    'x0_candidate_id',
    'x0_source_request_id',
    'label',
]);
const isSafeRelativePath = (value: string): boolean => (
    value.length > 0
    && !value.startsWith('/')
    && !value.endsWith('/')
    && !value.includes('//')
    && !value.includes(String.fromCharCode(92))
    && value.split('/').every((segment) => segment !== '.' && segment !== '..')
);

export const formatPropagationTimeNs = (value: number): string => {
    if (!Number.isFinite(value)) return String(value);
    return Number(value.toFixed(6)).toString();
};

export const isBioEmu2PropagationCoordinate = (
    value: Record<string, unknown>,
): value is Record<string, unknown> & CmBioEmu2PropagationCoordinates => (
    value.backend === 'bioemu2_ensemble' && value.sampling_kind === 'propagation'
);

export const isBioEmu2PropagationEnsemble = (ensemble: CmEnsemble): boolean => (
    ensemble.backend === 'bioemu2_ensemble'
    && (
        ensemble.sampling_kind === 'propagation'
        || ensemble.candidates.some((candidate) => isBioEmu2PropagationCoordinate(candidate.backend_coordinates))
    )
);

const parseEnsemblePropagation = (value: unknown): CmBioEmu2PropagationSettings => {
    const rec = object(value, 'Canonical ensemble propagation metadata is malformed');
    const unknownKeys = Object.keys(rec).filter((key) => !BIOEMU2_ENSEMBLE_PROPAGATION_KEYS.has(key));
    if (unknownKeys.length > 0) {
        throw new Error(`Canonical ensemble propagation has unknown keys: ${unknownKeys.sort().join(', ')}`);
    }
    if (rec.propagation_mode !== 'endpoints' && rec.propagation_mode !== 'rollout') {
        throw new Error('Canonical ensemble propagation_mode is invalid');
    }
    const propagationMode = rec.propagation_mode as CmBioEmu2PropagationMode;
    if (typeof rec.lag_time_ns !== 'number'
        || !Number.isFinite(rec.lag_time_ns)
        || rec.lag_time_ns <= 0
        || rec.lag_time_ns > 1_000_000) {
        throw new Error('Canonical ensemble propagation lag_time_ns is invalid');
    }
    const rolloutSteps = integer(rec.rollout_steps, 'Canonical ensemble propagation rollout_steps is malformed', 1);
    if (propagationMode === 'endpoints' && rolloutSteps !== 1) {
        throw new Error('Canonical ensemble endpoints propagation rollout_steps must be 1');
    }
    if (propagationMode === 'rollout' && rolloutSteps > 2000) {
        throw new Error('Canonical ensemble rollout propagation rollout_steps exceeds maximum');
    }
    if (!Array.isArray(rec.x0_sources) || rec.x0_sources.length === 0 || rec.x0_sources.length > 64) {
        throw new Error('Canonical ensemble propagation x0_sources must contain 1 to 64 entries');
    }
    const x0Sources: CmBioEmu2PropagationX0Source[] = rec.x0_sources.map((item, idx) => {
        const entry = object(item, `Canonical ensemble propagation x0_sources[${idx}] is malformed`);
        const extra = Object.keys(entry).filter((key) => !BIOEMU2_X0_SOURCE_KEYS.has(key));
        if (extra.length > 0) {
            throw new Error(`Canonical ensemble propagation x0_sources[${idx}] has unknown keys: ${extra.sort().join(', ')}`);
        }
        const x0Index = integer(entry.x0_index, `Canonical ensemble propagation x0_sources[${idx}].x0_index is malformed`, 0);
        if (x0Index !== idx) {
            throw new Error(`Canonical ensemble propagation x0_sources[${idx}].x0_index must equal ${idx}`);
        }
        const sourceId = string(entry.source_id, `Canonical ensemble propagation x0_sources[${idx}].source_id is missing`).trim();
        if (!sourceId) {
            throw new Error(`Canonical ensemble propagation x0_sources[${idx}].source_id is missing`);
        }
        let stagedPath: string | undefined;
        if (entry.staged_path !== undefined) {
            if (typeof entry.staged_path !== 'string' || !isSafeRelativePath(entry.staged_path)) {
                throw new Error(`Canonical ensemble propagation x0_sources[${idx}].staged_path is invalid`);
            }
            stagedPath = entry.staged_path;
        }
        const contentSha = sha(entry.content_sha256, `Canonical ensemble propagation x0_sources[${idx}].content_sha256 is malformed`);
        const x0CandidateId = entry.x0_candidate_id === undefined
            ? null
            : (optionalNullableString(entry.x0_candidate_id, `Canonical ensemble propagation x0_sources[${idx}].x0_candidate_id`) ?? null);
        const x0SourceRequestId = entry.x0_source_request_id === undefined
            ? null
            : (optionalNullableString(entry.x0_source_request_id, `Canonical ensemble propagation x0_sources[${idx}].x0_source_request_id`) ?? null);
        const label = entry.label === undefined
            ? null
            : (optionalNullableString(entry.label, `Canonical ensemble propagation x0_sources[${idx}].label`) ?? null);
        return {
            x0_index: x0Index,
            source_id: sourceId,
            ...(stagedPath !== undefined ? { staged_path: stagedPath } : {}),
            content_sha256: contentSha,
            x0_candidate_id: x0CandidateId,
            x0_source_request_id: x0SourceRequestId,
            label,
        };
    });
    return {
        propagation_mode: propagationMode,
        lag_time_ns: rec.lag_time_ns,
        rollout_steps: rolloutSteps,
        x0_sources: x0Sources,
    };
};
const validateCoordinates = (value: Record<string, unknown>): void => {
    string(value.target_id, 'Candidate target coordinate is missing');
    if (value.backend === 'protenix_v2_ensemble' || value.backend === 'opendde_v2_ensemble') {
        const label = value.backend === 'opendde_v2_ensemble' ? 'OpenDDE v2' : 'Protenix';
        const seedValue = integer(value.ordered_seed, `${label} seed coordinate is malformed`);
        if (seedValue < -2147483648 || seedValue > 2147483647) throw new Error(`${label} seed coordinate is outside signed 32-bit range`);
        integer(value.sample_index, `${label} sample coordinate is malformed`, 0);
        return;
    }
    if (value.backend === 'bioemu2_ensemble') {
        const seedValue = integer(value.ordered_seed, 'BioEmu2 seed coordinate is malformed');
        if (seedValue < -2147483648 || seedValue > 2147483647) throw new Error('BioEmu2 seed coordinate is outside signed 32-bit range');
        integer(value.sample_index, 'BioEmu2 sample coordinate is malformed', 0);
        const unknownKeys = Object.keys(value).filter((key) => !BIOEMU2_PROPAGATION_COORD_KEYS.has(key));
        if (unknownKeys.length > 0) {
            throw new Error(`BioEmu2 coordinate has unknown keys: ${unknownKeys.sort().join(', ')}`);
        }
        const presentPropagationKeys = BIOEMU2_PROPAGATION_EXTRA_KEYS.filter(
            (key) => Object.prototype.hasOwnProperty.call(value, key),
        );
        if (presentPropagationKeys.length === 0) {
            return;
        }
        if (presentPropagationKeys.length !== BIOEMU2_PROPAGATION_EXTRA_KEYS.length) {
            throw new Error('BioEmu2 propagation coordinate is partially populated');
        }
        if (value.sampling_kind !== 'propagation') {
            throw new Error('BioEmu2 propagation coordinate sampling_kind must be propagation');
        }
        if (value.propagation_mode !== 'endpoints' && value.propagation_mode !== 'rollout') {
            throw new Error('BioEmu2 propagation coordinate propagation_mode is invalid');
        }
        integer(value.x0_index, 'BioEmu2 propagation coordinate x0_index is malformed', 0);
        sha(value.x0_source_sha256, 'BioEmu2 propagation coordinate x0_source_sha256 is malformed');
        if (value.x0_candidate_id !== null
            && (typeof value.x0_candidate_id !== 'string' || !value.x0_candidate_id.trim())) {
            throw new Error('BioEmu2 propagation coordinate x0_candidate_id is malformed');
        }
        if (typeof value.lag_time_ns !== 'number'
            || !Number.isFinite(value.lag_time_ns)
            || value.lag_time_ns <= 0
            || value.lag_time_ns > 1_000_000) {
            throw new Error('BioEmu2 propagation coordinate lag_time_ns is invalid');
        }
        const stepIndex = integer(
            value.step_index,
            'BioEmu2 propagation coordinate step_index is malformed',
            0,
        );
        if (value.propagation_mode === 'endpoints' && stepIndex !== 1) {
            throw new Error('BioEmu2 endpoints propagation coordinate step_index must equal 1');
        }
        if (value.propagation_mode === 'rollout' && stepIndex > 2000) {
            throw new Error('BioEmu2 rollout propagation coordinate step_index exceeds maximum');
        }
        if (typeof value.time_ns !== 'number' || !Number.isFinite(value.time_ns) || value.time_ns < 0) {
            throw new Error('BioEmu2 propagation coordinate time_ns is invalid');
        }
        if (stepIndex === 0 && value.time_ns !== 0) {
            throw new Error('BioEmu2 propagation coordinate time_ns must be 0 at step 0');
        }
        const expectedTimeNs = Number((stepIndex * value.lag_time_ns).toFixed(9));
        if (Math.abs(value.time_ns - expectedTimeNs) > 1e-6) {
            throw new Error('BioEmu2 propagation coordinate time_ns does not match step_index * lag_time_ns');
        }
        return;
    }
    if (value.backend === 'confornets') {
        if (!['diversity', 'mse', 'transfer'].includes(string(value.task, 'ConforNets task coordinate is missing'))) {
            throw new Error('ConforNets task coordinate is unknown');
        }
        string(value.test_case_id, 'ConforNets test-case coordinate is missing');
        if (value.reference_id !== null && typeof value.reference_id !== 'string') throw new Error('ConforNets reference coordinate is malformed');
        ['run_index', 'saved_step', 'confornet_index', 'sample_index'].forEach((key) => integer(value[key], `ConforNets ${key} coordinate is malformed`, 0));
        return;
    }
    if (value.backend === 'external_import') {
        integer(value.staged_index, 'Import staged coordinate is malformed', 0);
        sha(value.source_content_sha256, 'Import source hash coordinate is malformed');
        sha(value.staged_receipt_sha256, 'Import receipt hash coordinate is malformed');
        return;
    }
    throw new Error('Unknown candidate backend coordinate');
};
const sameFlatRecord = (left: Record<string, unknown>, rightValue: unknown): boolean => {
    if (!rightValue || typeof rightValue !== 'object' || Array.isArray(rightValue)) return false;
    const right = rightValue as Record<string, unknown>;
    const leftKeys = Object.keys(left).sort();
    const rightKeys = Object.keys(right).sort();
    return leftKeys.length === rightKeys.length
        && leftKeys.every((key, index) => key === rightKeys[index] && left[key] === right[key]);
};
const record = (records: CmRecord[], type: string, key?: string): CmRecord => {
    const matches = records.filter((item) => item.type === type && (key === undefined || item.key === key));
    if (matches.length !== 1) throw new Error(`Canonical ${type} authority is missing or ambiguous`);
    return matches[0];
};

export const requireApprovedCmResults = (results: CmResults): CmResults => {
    if (!results || typeof results.request_id !== 'string' || !APPROVED_CM_CONTRACTS.has(results.result_contract_id)) {
        throw new Error('Unknown conformational-mapping result contract');
    }
    if (!Array.isArray(results.records) || !Array.isArray(results.artifacts)) {
        throw new Error('Malformed conformational-mapping result response');
    }
    const recordIdentities = new Set<string>();
    results.records.forEach((item) => {
        if (!item || typeof item.type !== 'string' || typeof item.key !== 'string' || !SHA256.test(item.sha256)) {
            throw new Error('Malformed canonical record identity');
        }
        if (item.payload !== undefined && (!item.payload || typeof item.payload !== 'object' || Array.isArray(item.payload))) {
            throw new Error('Malformed canonical record payload');
        }
        if (item.artifact !== undefined && item.artifact !== null
            && (!item.artifact.artifact_id || !SHA256.test(item.artifact.content_sha256)
                || !Number.isInteger(item.artifact.size_bytes) || item.artifact.size_bytes < 0
                || !Number.isInteger(item.artifact.row_count) || item.artifact.row_count < 0
                || !item.artifact.relative_path || item.artifact.relative_path.startsWith('/'))) {
            throw new Error('Malformed canonical record artifact identity');
        }
        const identity = `${item.type}\u0000${item.key}`;
        if (recordIdentities.has(identity)) throw new Error('Duplicate canonical record identity');
        recordIdentities.add(identity);
    });
    const artifactIds = new Set<string>();
    results.artifacts.forEach((item) => {
        if (!item?.artifact_id || artifactIds.has(item.artifact_id) || !SHA256.test(item.sha256)
            || !Number.isInteger(item.bytes) || item.bytes < 0 || !item.relative_path || item.relative_path.startsWith('/')) {
            throw new Error('Malformed content-addressed artifact identity');
        }
        artifactIds.add(item.artifact_id);
    });
    return results;
};

export const canonicalEnsemble = (results: CmResults): CmEnsemble => {
    requireApprovedCmResults(results);
    const payload = object(record(results.records, 'ensemble', 'primary').payload, 'Canonical ensemble is malformed');
    if (payload.schema_name !== 'cm_ensemble' || payload.schema_version !== 1 || payload.request_id !== results.request_id) {
        throw new Error('Canonical ensemble identity does not match the API request');
    }
    const candidates = payload.candidates;
    const expectedCoordinates = payload.expected_coordinates;
    if (!Array.isArray(candidates) || !Array.isArray(expectedCoordinates) || !Number.isInteger(payload.expected_cardinality)
        || candidates.length !== payload.expected_cardinality || expectedCoordinates.length !== payload.expected_cardinality) {
        throw new Error('Canonical ensemble cardinality is malformed');
    }
    const identities = new Set<string>();
    candidates.forEach((candidateValue, index) => {
        const candidate = object(candidateValue, 'Canonical candidate is malformed');
        const candidateId = string(candidate.candidate_id, 'Canonical candidate identity is missing');
        if (identities.has(candidateId)) throw new Error('Canonical candidate identity is duplicated');
        identities.add(candidateId);
        const coordinates = object(candidate.backend_coordinates, 'Canonical backend coordinates are missing');
        validateCoordinates(coordinates);
        if (!sameFlatRecord(coordinates, expectedCoordinates[index])) {
            throw new Error('Candidate order does not match the API coordinate authority');
        }
        if (coordinates.backend !== payload.backend) throw new Error('Candidate backend coordinate is inconsistent');
        string(candidate.authoritative_structure_path, 'Candidate structure authority is missing');
        sha(candidate.authoritative_structure_sha256, 'Candidate structure hash is malformed');
        if (!Array.isArray(candidate.sidecar_paths)
            || candidate.sidecar_paths.some((item) => typeof item !== 'string' || !item)) {
            throw new Error('Candidate sidecar authority is malformed');
        }
        if (payload.backend === 'external_import' && candidate.sidecar_paths.length !== 0) {
            throw new Error('Candidate sidecar authority is malformed');
        }
        if ((payload.backend === 'protenix_v2_ensemble' || payload.backend === 'confornets')
            && candidate.sidecar_paths.length !== 2) {
            throw new Error('Candidate sidecar authority is malformed');
        }
        if (Object.prototype.hasOwnProperty.call(candidate, 'physicality') && candidate.physicality !== undefined) {
            parseCandidatePhysicality(candidate.physicality);
        }
    });
    sha(payload.request_sha256, 'Ensemble request hash is malformed');
    sha(payload.source_snapshot_sha256, 'Ensemble snapshot hash is malformed');
    sha(payload.feature_policy_sha256, 'Ensemble feature-policy hash is malformed');
    string(payload.runtime_identity, 'Ensemble runtime identity is missing');
    string(payload.container_digest, 'Ensemble container identity is missing');
    sha(payload.checkpoint_sha256, 'Ensemble checkpoint hash is malformed');
    sha(payload.native_manifest_sha256, 'Ensemble native-manifest hash is malformed');
    if (!Array.isArray(payload.warnings) || payload.warnings.some((item) => typeof item !== 'string')
        || !Array.isArray(payload.omissions) || payload.omissions.some((item) => typeof item !== 'string')) {
        throw new Error('Ensemble warnings are malformed');
    }
    const hasTopLevelSamplingKind = Object.prototype.hasOwnProperty.call(payload, 'sampling_kind') && payload.sampling_kind !== undefined;
    const hasTopLevelPropagation = Object.prototype.hasOwnProperty.call(payload, 'propagation') && payload.propagation !== undefined;
    let parsedPropagation: CmBioEmu2PropagationSettings | undefined;
    if (hasTopLevelSamplingKind) {
        if (payload.sampling_kind !== 'equilibrium' && payload.sampling_kind !== 'propagation') {
            throw new Error('Canonical ensemble sampling_kind is invalid');
        }
        if (payload.sampling_kind === 'propagation') {
            if (payload.backend !== 'bioemu2_ensemble') {
                throw new Error('Canonical ensemble propagation metadata is only valid for bioemu2_ensemble');
            }
            if (!hasTopLevelPropagation) {
                throw new Error('Canonical ensemble propagation metadata is missing');
            }
        } else if (hasTopLevelPropagation) {
            throw new Error('Canonical ensemble propagation metadata is invalid for equilibrium sampling_kind');
        }
    }
    if (hasTopLevelPropagation) {
        if (payload.backend !== 'bioemu2_ensemble' || payload.sampling_kind !== 'propagation') {
            throw new Error('Canonical ensemble propagation metadata requires bioemu2_ensemble sampling_kind=propagation');
        }
        parsedPropagation = parseEnsemblePropagation(payload.propagation);
    }
    if (payload.backend === 'bioemu2_ensemble') {
        const propagationFlags = candidates.map((candidateValue) => {
            const candidate = candidateValue as Record<string, unknown>;
            const coords = candidate.backend_coordinates as Record<string, unknown>;
            return coords.sampling_kind === 'propagation';
        });
        const anyPropagation = propagationFlags.some(Boolean);
        const allPropagation = propagationFlags.length > 0 && propagationFlags.every(Boolean);
        if (anyPropagation && !allPropagation) {
            throw new Error('Canonical ensemble cannot mix equilibrium and propagation coordinates');
        }
        if (payload.sampling_kind === 'equilibrium' && anyPropagation) {
            throw new Error('Canonical ensemble sampling_kind=equilibrium cannot contain propagation coordinates');
        }
        if (payload.sampling_kind === 'propagation' && parsedPropagation) {
            if (candidates.length > 0 && !allPropagation) {
                throw new Error('Canonical ensemble sampling_kind=propagation requires propagation candidate coordinates');
            }
            const x0ByIndex = new Map((parsedPropagation.x0_sources || []).map((source) => [source.x0_index, source]));
            candidates.forEach((candidateValue) => {
                const candidate = candidateValue as Record<string, unknown>;
                const coords = candidate.backend_coordinates as Record<string, unknown>;
                if (coords.propagation_mode !== parsedPropagation!.propagation_mode) {
                    throw new Error('Canonical ensemble candidate propagation_mode does not match ensemble propagation');
                }
                if (Math.abs(Number(coords.lag_time_ns) - parsedPropagation!.lag_time_ns) > 1e-6) {
                    throw new Error('Canonical ensemble candidate lag_time_ns does not match ensemble propagation');
                }
                if (parsedPropagation!.propagation_mode === 'rollout'
                    && Number(coords.step_index) > parsedPropagation!.rollout_steps) {
                    throw new Error('Canonical ensemble candidate step_index exceeds rollout_steps');
                }
                const source = x0ByIndex.get(Number(coords.x0_index));
                if (!source || source.content_sha256 !== coords.x0_source_sha256) {
                    throw new Error('Canonical ensemble candidate x0 provenance does not match ensemble x0_sources');
                }
                if ((source.x0_candidate_id ?? null) !== (coords.x0_candidate_id ?? null)) {
                    throw new Error('Canonical ensemble candidate x0_candidate_id does not match ensemble x0_sources');
                }
            });
        }
    }
    return payload as unknown as CmEnsemble;
};

export const ensembleCandidates = (results: CmResults): CmCandidate[] => canonicalEnsemble(results).candidates;

export const candidateStructureArtifact = (candidate: CmCandidate, artifacts: CmArtifact[]): CmArtifact => {
    const matches = artifacts.filter((artifact) => artifact.candidate_id === candidate.candidate_id
        && artifact.role === 'authoritative_cif'
        && artifact.relative_path === candidate.authoritative_structure_path);
    if (matches.length !== 1 || matches[0].sha256 !== candidate.authoritative_structure_sha256) {
        throw new Error('Candidate structure artifact does not match API identity');
    }
    return matches[0];
};

export const candidateLabel = (candidate: CmCandidate): string => {
    const coordinate = candidate.backend_coordinates;
    const backend = coordinate.backend;
    const target = string(coordinate.target_id, 'Candidate target coordinate is missing');
    if (backend === 'bioemu2_ensemble' && coordinate.sampling_kind === 'propagation') {
        const x0Number = Number(coordinate.x0_index) + 1;
        const seed = String(coordinate.ordered_seed);
        const sampleNumber = Number(coordinate.sample_index) + 1;
        if (coordinate.propagation_mode === 'endpoints') {
            return `${target} · x0 #${x0Number} · seed ${seed} · sample ${sampleNumber} · t=${formatPropagationTimeNs(Number(coordinate.lag_time_ns))} ns`;
        }
        if (coordinate.propagation_mode === 'rollout') {
            return `${target} · x0 #${x0Number} · seed ${seed} · rollout ${sampleNumber} · step ${Number(coordinate.step_index)} (t=${formatPropagationTimeNs(Number(coordinate.time_ns))} ns)`;
        }
        throw new Error('BioEmu2 propagation coordinate propagation_mode is invalid');
    }
    if (backend === 'protenix_v2_ensemble' || backend === 'opendde_v2_ensemble' || backend === 'bioemu2_ensemble') {
        return `${target} · seed ${String(coordinate.ordered_seed)} · sample ${Number(coordinate.sample_index) + 1}`;
    }
    if (backend === 'confornets') {
        const reference = coordinate.reference_id == null ? '' : ` · reference ${String(coordinate.reference_id)}`;
        return `${target} · ${String(coordinate.task)}${reference} · run ${Number(coordinate.run_index) + 1} · step ${String(coordinate.saved_step)} · network ${Number(coordinate.confornet_index) + 1} · sample ${Number(coordinate.sample_index) + 1}`;
    }
    if (backend === 'external_import') return `${target} · imported candidate ${Number(coordinate.staged_index) + 1}`;
    throw new Error('Unknown backend coordinate');
};

export const candidateStructureMap = (results: CmResults, candidateId: string): CmStructureMap => {
    const payload = object(record(results.records, 'structure_map', candidateId).payload, 'Structure map is malformed');
    if (payload.schema_name !== 'cm_structure_map' || payload.schema_version !== 1 || payload.candidate_id !== candidateId
        || !Array.isArray(payload.rows) || payload.rows.length === 0) throw new Error('Structure-map identity does not match the selected candidate');
    sha(payload.original_cif_sha256, 'Structure-map original hash is malformed');
    sha(payload.source_sha256, 'Structure-map source hash is malformed');
    sha(payload.normalized_pdb_sha256, 'Structure-map normalized hash is malformed');
    string(payload.source_format, 'Structure-map source format is missing');
    string(payload.normalizer_version, 'Structure-map normalizer identity is missing');
    string(payload.altloc_policy, 'Structure-map alternate-location policy is missing');
    validateStructureMapRows(payload.rows);
    return payload as unknown as CmStructureMap;
};

export const validateStructureMapRows = (values: unknown[]): CmStructureMapRow[] => {
    values.forEach((value) => {
        const row = object(value, 'Structure-map row is malformed');
        string(row.entity_instance_id, 'Structure-map entity instance is missing');
        string(row.label_asym_id, 'Structure-map label chain is missing');
        string(row.auth_asym_id, 'Structure-map author chain is missing');
        integer(row.sequence_index, 'Structure-map sequence identity is malformed', 1);
        if (!['mapped', 'missing_backbone', 'nonstandard_residue', 'mapping_failed'].includes(String(row.status))) {
            throw new Error('Structure-map row status is unknown');
        }
    });
    return values as CmStructureMapRow[];
};

const CM_FRUSTRATOMETER_REQUIREDNESS_VALUES = new Set<CmFrustratometerRequiredness>([
    'required',
    'optional',
    'disabled',
]);
const CM_FRUSTRATOMETER_SUMMARY_STATUSES = new Set<CmFrustratometerSummaryStatus>([
    'complete',
    'partial',
    'skipped',
]);
const CM_FRUSTRATOMETER_SELECTION_MODES = new Set<CmFrustratometerSelectionMode>([
    'all',
    'evenly_spaced',
    'first_n',
]);

const uniqueCandidateIdList = (value: unknown, label: string): string[] => {
    if (!Array.isArray(value)) throw new Error(`${label} must be an array`);
    const seen = new Set<string>();
    const result: string[] = [];
    value.forEach((item) => {
        const candidateId = string(item, `${label} contains an invalid candidate identity`);
        if (seen.has(candidateId)) throw new Error(`${label} contains a duplicate candidate identity`);
        seen.add(candidateId);
        result.push(candidateId);
    });
    return result;
};

export const canonicalRequestFrustratometerRequiredness = (
    results: CmResults,
): CmFrustratometerRequiredness | null => {
    requireApprovedCmResults(results);
    const matches = results.records.filter((item) => item.type === 'request');
    if (matches.length === 0) return null;
    if (matches.length !== 1) throw new Error('Canonical request authority is ambiguous');
    const payload = object(matches[0].payload, 'Canonical request is malformed');
    if (payload.frustratometer_requiredness === undefined || payload.frustratometer_requiredness === null) {
        return null;
    }
    if (typeof payload.frustratometer_requiredness !== 'string'
        || !CM_FRUSTRATOMETER_REQUIREDNESS_VALUES.has(payload.frustratometer_requiredness as CmFrustratometerRequiredness)) {
        throw new Error('Canonical request frustratometer_requiredness is invalid');
    }
    return payload.frustratometer_requiredness as CmFrustratometerRequiredness;
};

export const canonicalFrustratometerSummary = (results: CmResults): CmFrustratometerSummary | null => {
    requireApprovedCmResults(results);
    const matches = results.records.filter((item) => item.type === 'frustratometer_summary');
    if (matches.length === 0) return null;
    if (matches.length !== 1) throw new Error('Canonical frustratometer summary authority is ambiguous');
    const payload = object(matches[0].payload, 'Canonical frustratometer summary is malformed');
    if (payload.schema_name !== 'cm_frustratometer_summary' || payload.schema_version !== 1) {
        throw new Error('Canonical frustratometer summary contract is malformed');
    }
    if (typeof payload.requiredness !== 'string'
        || !CM_FRUSTRATOMETER_REQUIREDNESS_VALUES.has(payload.requiredness as CmFrustratometerRequiredness)) {
        throw new Error('Canonical frustratometer summary requiredness is invalid');
    }
    if (typeof payload.status !== 'string'
        || !CM_FRUSTRATOMETER_SUMMARY_STATUSES.has(payload.status as CmFrustratometerSummaryStatus)) {
        throw new Error('Canonical frustratometer summary status is invalid');
    }
    const totalCandidates = integer(
        payload.total_candidates,
        'Canonical frustratometer summary total_candidates is malformed',
        0,
    );
    const selectedCandidateIds = uniqueCandidateIdList(
        payload.selected_candidate_ids,
        'Canonical frustratometer summary selected_candidate_ids',
    );
    const scoredCandidateIds = uniqueCandidateIdList(
        payload.scored_candidate_ids,
        'Canonical frustratometer summary scored_candidate_ids',
    );
    const skippedCandidateIds = uniqueCandidateIdList(
        payload.skipped_candidate_ids,
        'Canonical frustratometer summary skipped_candidate_ids',
    );
    const maxCandidates = payload.max_candidates === null
        ? null
        : integer(payload.max_candidates, 'Canonical frustratometer summary max_candidates is malformed', 1);
    if (typeof payload.selection_mode !== 'string'
        || !CM_FRUSTRATOMETER_SELECTION_MODES.has(payload.selection_mode as CmFrustratometerSelectionMode)) {
        throw new Error('Canonical frustratometer summary selection_mode is invalid');
    }
    if (typeof payload.exclude_physicality_rejected !== 'boolean') {
        throw new Error('Canonical frustratometer summary exclude_physicality_rejected is malformed');
    }
    const scoredSet = new Set(scoredCandidateIds);
    if (skippedCandidateIds.some((id) => scoredSet.has(id))) {
        throw new Error('Canonical frustratometer summary overlaps scored and skipped candidates');
    }
    if (scoredCandidateIds.length + skippedCandidateIds.length > totalCandidates) {
        throw new Error('Canonical frustratometer summary candidate counts exceed total_candidates');
    }
    const status = payload.status as CmFrustratometerSummaryStatus;
    if (status === 'skipped' && scoredCandidateIds.length !== 0) {
        throw new Error('Canonical frustratometer summary skipped status cannot contain scored candidates');
    }
    if (status === 'partial' && (scoredCandidateIds.length === 0 || scoredCandidateIds.length >= totalCandidates)) {
        throw new Error('Canonical frustratometer summary partial status requires a strict scored subset');
    }
    if (status === 'complete' && (scoredCandidateIds.length !== totalCandidates || skippedCandidateIds.length !== 0)) {
        throw new Error('Canonical frustratometer summary complete status requires all candidates scored');
    }
    return {
        schema_name: 'cm_frustratometer_summary',
        schema_version: 1,
        requiredness: payload.requiredness as CmFrustratometerRequiredness,
        status,
        total_candidates: totalCandidates,
        selected_candidate_ids: selectedCandidateIds,
        scored_candidate_ids: scoredCandidateIds,
        skipped_candidate_ids: skippedCandidateIds,
        max_candidates: maxCandidates,
        selection_mode: payload.selection_mode as CmFrustratometerSelectionMode,
        exclude_physicality_rejected: payload.exclude_physicality_rejected,
    };
};

const CM_BIOEMU2_PHYSICALITY_STATUSES = new Set<CmCandidatePhysicalityStatus>([
    'passed',
    'rejected',
    'not_checked',
]);
const CM_BIOEMU2_PHYSICALITY_MODES = new Set<CmBioEmu2PhysicalityMode>([
    'high_quality',
    'high_quality_per_residue',
    'no_violations',
    'no_filter',
]);
const CM_BIOEMU2_PHYSICALITY_KEYS = new Set(['status', 'reason', 'mode', 'checked']);

export const parseCandidatePhysicality = (value: unknown): CmCandidatePhysicality => {
    const rec = object(value, 'Candidate physicality metadata is malformed');
    const unknownKeys = Object.keys(rec).filter((key) => !CM_BIOEMU2_PHYSICALITY_KEYS.has(key));
    if (unknownKeys.length > 0) {
        throw new Error(`Candidate physicality metadata has unknown keys: ${unknownKeys.sort().join(', ')}`);
    }
    if (typeof rec.status !== 'string'
        || !CM_BIOEMU2_PHYSICALITY_STATUSES.has(rec.status as CmCandidatePhysicalityStatus)) {
        throw new Error('Candidate physicality status is invalid');
    }
    const reason = rec.reason;
    if (reason !== null && (typeof reason !== 'string' || !reason.trim())) {
        throw new Error('Candidate physicality reason must be null or a non-empty string');
    }
    if (typeof rec.mode !== 'string'
        || !CM_BIOEMU2_PHYSICALITY_MODES.has(rec.mode as CmBioEmu2PhysicalityMode)) {
        throw new Error('Candidate physicality mode is invalid');
    }
    if (typeof rec.checked !== 'boolean') {
        throw new Error('Candidate physicality checked flag must be a boolean');
    }
    return {
        status: rec.status as CmCandidatePhysicalityStatus,
        reason,
        mode: rec.mode as CmBioEmu2PhysicalityMode,
        checked: rec.checked,
    };
};

export const formatCandidatePhysicalityLabel = (
    physicality?: CmCandidatePhysicality | null,
): string => {
    if (!physicality || physicality.status === 'not_checked') {
        return 'Physicality: Not checked';
    }
    if (physicality.status === 'passed') {
        return 'Physicality: Passed';
    }
    return physicality.reason
        ? `Physicality: Rejected (${physicality.reason})`
        : 'Physicality: Rejected';
};

const CM_BIOEMU2_MDS_STATUSES = new Set<CmBioEmu2MdsStatus>([
    'available',
    'unavailable',
    'not_computed',
    'failed',
]);

const optionalNullableString = (value: unknown, label: string): string | null | undefined => {
    if (value === undefined) return undefined;
    if (value === null) return null;
    if (typeof value !== 'string' || !value.trim()) {
        throw new Error(`${label} must be null or a non-empty string`);
    }
    return value;
};

const parseBioEmu2MdsStatsRun = (value: unknown): CmBioEmu2MdsStatsRunRef | null | undefined => {
    if (value === undefined) return undefined;
    if (value === null) return null;
    const rec = object(value, 'Canonical BioEmu2 MDS stats_run is malformed');
    const runId = string(rec.run_id, 'Canonical BioEmu2 MDS stats_run.run_id is missing');
    return {
        run_id: runId,
        ...(rec.workspace_id !== undefined ? { workspace_id: optionalNullableString(rec.workspace_id, 'BioEmu2 MDS stats_run.workspace_id') } : {}),
        ...(rec.tool_id !== undefined ? { tool_id: optionalNullableString(rec.tool_id, 'BioEmu2 MDS stats_run.tool_id') } : {}),
        ...(rec.tool_version !== undefined ? { tool_version: optionalNullableString(rec.tool_version, 'BioEmu2 MDS stats_run.tool_version') } : {}),
        ...(rec.method_version !== undefined ? { method_version: optionalNullableString(rec.method_version, 'BioEmu2 MDS stats_run.method_version') } : {}),
        ...(rec.role !== undefined ? { role: optionalNullableString(rec.role, 'BioEmu2 MDS stats_run.role') } : {}),
    };
};

const parseBioEmu2MdsClusterSummary = (value: unknown): CmBioEmu2MdsClusterSummary | null | undefined => {
    if (value === undefined) return undefined;
    if (value === null) return null;
    const rec = object(value, 'Canonical BioEmu2 MDS cluster_summary is malformed');
    if (rec.cluster_count !== undefined && rec.cluster_count !== null) {
        integer(rec.cluster_count, 'BioEmu2 MDS cluster_summary.cluster_count is malformed', 0);
    }
    if (rec.n_clusters !== undefined && rec.n_clusters !== null) {
        integer(rec.n_clusters, 'BioEmu2 MDS cluster_summary.n_clusters is malformed', 0);
    }
    if (rec.silhouette !== undefined && rec.silhouette !== null
        && (typeof rec.silhouette !== 'number' || !Number.isFinite(rec.silhouette))) {
        throw new Error('BioEmu2 MDS cluster_summary.silhouette is malformed');
    }
    if (rec.silhouette_score !== undefined && rec.silhouette_score !== null
        && (typeof rec.silhouette_score !== 'number' || !Number.isFinite(rec.silhouette_score))) {
        throw new Error('BioEmu2 MDS cluster_summary.silhouette_score is malformed');
    }
    if (rec.silhouette_mean !== undefined && rec.silhouette_mean !== null
        && (typeof rec.silhouette_mean !== 'number' || !Number.isFinite(rec.silhouette_mean))) {
        throw new Error('BioEmu2 MDS cluster_summary.silhouette_mean is malformed');
    }
    if (rec.medoids !== undefined && rec.medoids !== null) {
        if (!Array.isArray(rec.medoids) || rec.medoids.some((item) => (typeof item !== 'string' || !item) && !Number.isInteger(item))) {
            throw new Error('BioEmu2 MDS cluster_summary.medoids is malformed');
        }
    }
    if (rec.medoid_indices !== undefined && rec.medoid_indices !== null) {
        if (!Array.isArray(rec.medoid_indices)) {
            throw new Error('BioEmu2 MDS cluster_summary.medoid_indices is malformed');
        }
        rec.medoid_indices.forEach((item) => integer(item, 'BioEmu2 MDS cluster_summary.medoid_indices entry is malformed', 0));
    }
    if (rec.medoid_candidate_ids !== undefined && rec.medoid_candidate_ids !== null) {
        uniqueCandidateIdList(rec.medoid_candidate_ids, 'BioEmu2 MDS cluster_summary.medoid_candidate_ids');
    }
    if (rec.cluster_sizes !== undefined && rec.cluster_sizes !== null) {
        if (Array.isArray(rec.cluster_sizes)) {
            rec.cluster_sizes.forEach((item) => integer(item, 'BioEmu2 MDS cluster_summary.cluster_sizes entry is malformed', 0));
        } else {
            const sizes = object(rec.cluster_sizes, 'BioEmu2 MDS cluster_summary.cluster_sizes is malformed');
            Object.values(sizes).forEach((item) => integer(item, 'BioEmu2 MDS cluster_summary.cluster_sizes entry is malformed', 0));
        }
    }
    return rec as CmBioEmu2MdsClusterSummary;
};

export const canonicalBioEmu2Mds = (results: CmResults): CmBioEmu2MdsSummary | null => {
    requireApprovedCmResults(results);
    const matches = results.records.filter((item) => item.type === 'bioemu2_mds');
    if (matches.length === 0) return null;
    if (matches.length !== 1) throw new Error('Canonical BioEmu2 MDS authority is ambiguous');
    const payload = object(matches[0].payload, 'Canonical BioEmu2 MDS record is malformed');
    if (typeof payload.status !== 'string' || !CM_BIOEMU2_MDS_STATUSES.has(payload.status as CmBioEmu2MdsStatus)) {
        throw new Error('Canonical BioEmu2 MDS status is invalid');
    }
    const status = payload.status as CmBioEmu2MdsStatus;
    const reason = optionalNullableString(payload.reason, 'Canonical BioEmu2 MDS reason');
    const candidateIds = uniqueCandidateIdList(payload.candidate_ids, 'Canonical BioEmu2 MDS candidate_ids');
    if (!Array.isArray(payload.coordinates)) {
        throw new Error('Canonical BioEmu2 MDS coordinates must be an array');
    }
    const seenCoordIds = new Set<string>();
    const coordinates: CmBioEmu2MdsCoordinate[] = payload.coordinates.map((item) => {
        const coord = object(item, 'Canonical BioEmu2 MDS coordinate is malformed');
        const candidateId = string(coord.candidate_id, 'Canonical BioEmu2 MDS coordinate candidate_id is missing');
        if (seenCoordIds.has(candidateId)) {
            throw new Error('Canonical BioEmu2 MDS coordinates contain duplicate candidate_id');
        }
        seenCoordIds.add(candidateId);
        if (typeof coord.x !== 'number' || !Number.isFinite(coord.x)
            || typeof coord.y !== 'number' || !Number.isFinite(coord.y)) {
            throw new Error('Canonical BioEmu2 MDS coordinate x/y must be finite numbers');
        }
        let clusterId: number | string | null | undefined;
        if (coord.cluster_id !== undefined) {
            if (coord.cluster_id === null) {
                clusterId = null;
            } else if (typeof coord.cluster_id === 'number') {
                clusterId = integer(coord.cluster_id, 'Canonical BioEmu2 MDS coordinate cluster_id is malformed');
            } else if (typeof coord.cluster_id === 'string' && coord.cluster_id.trim()) {
                clusterId = coord.cluster_id;
            } else {
                throw new Error('Canonical BioEmu2 MDS coordinate cluster_id is malformed');
            }
        }
        return {
            candidate_id: candidateId,
            x: coord.x,
            y: coord.y,
            ...(clusterId !== undefined ? { cluster_id: clusterId } : {}),
        };
    });
    if (status !== 'available' && coordinates.length > 0) {
        throw new Error(`Canonical BioEmu2 MDS ${status} record cannot include fallback coordinates`);
    }
    const errorText = optionalNullableString(payload.error, 'Canonical BioEmu2 MDS error');
    const minimumCandidates = payload.minimum_candidates === undefined
        ? undefined
        : payload.minimum_candidates === null
            ? null
            : integer(payload.minimum_candidates, 'Canonical BioEmu2 MDS minimum_candidates is malformed', 0);
    const maximumCandidates = payload.maximum_candidates === undefined
        ? undefined
        : payload.maximum_candidates === null
            ? null
            : integer(payload.maximum_candidates, 'Canonical BioEmu2 MDS maximum_candidates is malformed', 0);
    let medoidIndices: number[] | undefined;
    if (payload.medoid_indices !== undefined && payload.medoid_indices !== null) {
        if (!Array.isArray(payload.medoid_indices)) {
            throw new Error('Canonical BioEmu2 MDS medoid_indices is malformed');
        }
        medoidIndices = payload.medoid_indices.map((item) => integer(item, 'Canonical BioEmu2 MDS medoid_indices entry is malformed', 0));
    }
    const medoidCandidateIds = payload.medoid_candidate_ids !== undefined && payload.medoid_candidate_ids !== null
        ? uniqueCandidateIdList(payload.medoid_candidate_ids, 'Canonical BioEmu2 MDS medoid_candidate_ids')
        : undefined;
    let silhouetteScore: number | null | undefined;
    if (payload.silhouette_score !== undefined) {
        if (payload.silhouette_score === null) {
            silhouetteScore = null;
        } else if (typeof payload.silhouette_score === 'number' && Number.isFinite(payload.silhouette_score)) {
            silhouetteScore = payload.silhouette_score;
        } else {
            throw new Error('Canonical BioEmu2 MDS silhouette_score is malformed');
        }
    }
    const statsRun = parseBioEmu2MdsStatsRun(payload.stats_run);
    const clusterSummary = parseBioEmu2MdsClusterSummary(payload.cluster_summary);
    if (payload.stale !== undefined && typeof payload.stale !== 'boolean') {
        throw new Error('Canonical BioEmu2 MDS stale flag must be a boolean');
    }
    return {
        ...(typeof payload.schema_name === 'string' ? { schema_name: payload.schema_name } : {}),
        ...(typeof payload.schema_version === 'number' && Number.isInteger(payload.schema_version) ? { schema_version: payload.schema_version } : {}),
        status,
        ...(reason !== undefined ? { reason } : {}),
        ...(errorText !== undefined ? { error: errorText } : {}),
        ...(minimumCandidates !== undefined ? { minimum_candidates: minimumCandidates } : {}),
        ...(maximumCandidates !== undefined ? { maximum_candidates: maximumCandidates } : {}),
        ...(payload.stats_backend !== undefined ? { stats_backend: optionalNullableString(payload.stats_backend, 'Canonical BioEmu2 MDS stats_backend') } : {}),
        ...(payload.stats_tool_id !== undefined ? { stats_tool_id: optionalNullableString(payload.stats_tool_id, 'Canonical BioEmu2 MDS stats_tool_id') } : {}),
        ...(statsRun !== undefined ? { stats_run: statsRun } : {}),
        candidate_ids: candidateIds,
        coordinates,
        ...(medoidIndices !== undefined ? { medoid_indices: medoidIndices } : {}),
        ...(medoidCandidateIds !== undefined ? { medoid_candidate_ids: medoidCandidateIds } : {}),
        ...(silhouetteScore !== undefined ? { silhouette_score: silhouetteScore } : {}),
        ...(clusterSummary !== undefined ? { cluster_summary: clusterSummary } : {}),
        ...(payload.analysis_run_id !== undefined ? { analysis_run_id: optionalNullableString(payload.analysis_run_id, 'Canonical BioEmu2 MDS analysis_run_id') } : {}),
        ...(payload.method !== undefined ? { method: optionalNullableString(payload.method, 'Canonical BioEmu2 MDS method') } : {}),
        ...(payload.stale !== undefined ? { stale: payload.stale } : {}),
    };
};

export interface BioEmu2MdsClusterDisplay {
    clusterCount: number | null;
    silhouette: number | null;
    medoids: string[];
    clusterSizes: Array<readonly [string, number]>;
}

const mapMedoidIndex = (index: number, candidateIds: string[]): string =>
    Number.isInteger(index) && index >= 0 && index < candidateIds.length
        ? candidateIds[index]
        : String(index);

export const resolveBioEmu2MdsClusterDisplay = (mds: CmBioEmu2MdsSummary): BioEmu2MdsClusterDisplay => {
    const summary = mds.cluster_summary;
    const clustersList = Array.isArray(summary?.clusters)
        ? summary.clusters.filter((entry): entry is Record<string, unknown> => entry !== null && typeof entry === 'object' && !Array.isArray(entry))
        : [];
    const clusterCount = summary?.n_clusters
        ?? summary?.cluster_count
        ?? (clustersList.length > 0 ? clustersList.length : null);
    const silhouette = summary?.silhouette_score
        ?? summary?.silhouette_mean
        ?? summary?.silhouette
        ?? mds.silhouette_score
        ?? null;

    let medoids: string[] = [];
    if (summary?.medoid_candidate_ids && summary.medoid_candidate_ids.length > 0) {
        medoids = summary.medoid_candidate_ids;
    } else if (mds.medoid_candidate_ids && mds.medoid_candidate_ids.length > 0) {
        medoids = mds.medoid_candidate_ids;
    } else if (summary?.medoid_indices && summary.medoid_indices.length > 0) {
        medoids = summary.medoid_indices.map((idx) => mapMedoidIndex(idx, mds.candidate_ids));
    } else if (mds.medoid_indices && mds.medoid_indices.length > 0) {
        medoids = mds.medoid_indices.map((idx) => mapMedoidIndex(idx, mds.candidate_ids));
    } else if (summary?.medoids && summary.medoids.length > 0) {
        medoids = summary.medoids.map((item) => typeof item === 'number' ? mapMedoidIndex(item, mds.candidate_ids) : String(item));
    } else if (clustersList.length > 0) {
        medoids = clustersList.flatMap((entry) => {
            if (typeof entry.medoid_candidate_id === 'string' && entry.medoid_candidate_id) return [entry.medoid_candidate_id];
            if (typeof entry.medoid_index === 'number' && Number.isInteger(entry.medoid_index)) {
                return [mapMedoidIndex(entry.medoid_index, mds.candidate_ids)];
            }
            return [];
        });
    }

    let clusterSizes: Array<readonly [string, number]> = [];
    if (summary?.cluster_sizes) {
        clusterSizes = Array.isArray(summary.cluster_sizes)
            ? summary.cluster_sizes.map((count, idx) => [String(idx), count] as const)
            : Object.entries(summary.cluster_sizes);
    } else if (clustersList.length > 0) {
        clusterSizes = clustersList.flatMap((entry, idx) => {
            const size = entry.size;
            if (typeof size !== 'number' || !Number.isInteger(size) || size < 0) return [];
            const label = entry.cluster_id !== undefined && entry.cluster_id !== null ? String(entry.cluster_id) : String(idx);
            return [[label, size] as const];
        });
    }

    return { clusterCount, silhouette, medoids, clusterSizes };
};

const CM_BIOEMU2_CONVERGENCE_STATUSES = new Set<CmBioEmu2ConvergenceStatus>([
    'available',
    'unavailable',
    'insufficient_frames',
    'not_computed',
    'failed',
]);
const CM_BIOEMU2_CONVERGENCE_ROLLOUT_STATUSES = new Set<CmBioEmu2ConvergenceRolloutStatus>([
    'available',
    'insufficient_frames',
    'failed',
]);

const parseOptionalFiniteMetric = (
    value: unknown,
    label: string,
    minimum?: number,
): number | null => {
    if (value === undefined || value === null) return null;
    if (typeof value !== 'number' || !Number.isFinite(value)
        || (minimum !== undefined && value < minimum)) {
        throw new Error(`${label} must be null or a valid finite number`);
    }
    return value;
};

export const canonicalBioEmu2Convergence = (results: CmResults): CmBioEmu2ConvergenceSummary | null => {
    requireApprovedCmResults(results);
    const matches = results.records.filter((item) => item.type === 'bioemu2_convergence');
    if (matches.length === 0) return null;
    if (matches.length !== 1) throw new Error('Canonical BioEmu2 convergence authority is ambiguous');
    const payload = object(matches[0].payload, 'Canonical BioEmu2 convergence record is malformed');
    if (payload.schema_name !== 'cm_bioemu2_convergence' || payload.schema_version !== 1) {
        throw new Error('Canonical BioEmu2 convergence contract is malformed');
    }
    if (typeof payload.status !== 'string'
        || !CM_BIOEMU2_CONVERGENCE_STATUSES.has(payload.status as CmBioEmu2ConvergenceStatus)) {
        throw new Error('Canonical BioEmu2 convergence status is invalid');
    }
    const status = payload.status as CmBioEmu2ConvergenceStatus;
    const reason = optionalNullableString(payload.reason, 'Canonical BioEmu2 convergence reason') ?? null;
    const minimumFrames = integer(
        payload.minimum_frames,
        'Canonical BioEmu2 convergence minimum_frames is malformed',
        1,
    );
    let lagTimeNs: number | null = null;
    if (payload.lag_time_ns !== undefined && payload.lag_time_ns !== null) {
        if (typeof payload.lag_time_ns !== 'number'
            || !Number.isFinite(payload.lag_time_ns)
            || payload.lag_time_ns <= 0
            || payload.lag_time_ns > 1_000_000) {
            throw new Error('Canonical BioEmu2 convergence lag_time_ns is invalid');
        }
        lagTimeNs = payload.lag_time_ns;
    }
    const statsBackend = optionalNullableString(payload.stats_backend, 'Canonical BioEmu2 convergence stats_backend') ?? null;
    const statsToolId = optionalNullableString(payload.stats_tool_id, 'Canonical BioEmu2 convergence stats_tool_id') ?? null;
    const statsMethodVersion = payload.stats_method_version !== undefined
        ? (optionalNullableString(payload.stats_method_version, 'Canonical BioEmu2 convergence stats_method_version') ?? null)
        : undefined;
    const statsRun = parseBioEmu2MdsStatsRun(payload.stats_run) ?? null;
    if (payload.stats_runs !== undefined && !Array.isArray(payload.stats_runs)) {
        throw new Error('Canonical BioEmu2 convergence stats_runs must be an array');
    }
    const statsRuns: CmBioEmu2MdsStatsRunRef[] = Array.isArray(payload.stats_runs)
        ? payload.stats_runs.map((entry) => {
            const parsedRun = parseBioEmu2MdsStatsRun(entry);
            if (!parsedRun) throw new Error('Canonical BioEmu2 convergence stats_runs entry is malformed');
            return parsedRun;
        })
        : [];
    const analysisRunId = optionalNullableString(payload.analysis_run_id, 'Canonical BioEmu2 convergence analysis_run_id') ?? null;
    if (payload.errors !== undefined
        && (!Array.isArray(payload.errors) || payload.errors.some((item) => typeof item !== 'string'))) {
        throw new Error('Canonical BioEmu2 convergence errors must be a string array');
    }
    const errors = Array.isArray(payload.errors) ? payload.errors as string[] : [];
    if (!Array.isArray(payload.rollouts)) {
        throw new Error('Canonical BioEmu2 convergence rollouts must be an array');
    }
    const seenRolloutIds = new Set<string>();
    const rollouts: CmBioEmu2ConvergenceRollout[] = payload.rollouts.map((item) => {
        const rec = object(item, 'Canonical BioEmu2 convergence rollout entry is malformed');
        const rolloutId = string(rec.rollout_id, 'Canonical BioEmu2 convergence rollout_id is missing');
        if (seenRolloutIds.has(rolloutId)) {
            throw new Error('Canonical BioEmu2 convergence rollouts contain duplicate rollout_id');
        }
        seenRolloutIds.add(rolloutId);
        const targetId = string(rec.target_id, 'Canonical BioEmu2 convergence rollout target_id is missing');
        const x0Index = integer(rec.x0_index, 'Canonical BioEmu2 convergence rollout x0_index is malformed', 0);
        const x0SourceSha = sha(rec.x0_source_sha256, 'Canonical BioEmu2 convergence rollout x0_source_sha256 is malformed');
        const x0CandidateId = rec.x0_candidate_id === undefined
            ? null
            : (optionalNullableString(rec.x0_candidate_id, 'Canonical BioEmu2 convergence rollout x0_candidate_id') ?? null);
        const orderedSeed = integer(rec.ordered_seed, 'Canonical BioEmu2 convergence rollout ordered_seed is malformed');
        if (orderedSeed < -2147483648 || orderedSeed > 2147483647) {
            throw new Error('Canonical BioEmu2 convergence rollout ordered_seed is outside signed 32-bit range');
        }
        const sampleIndex = integer(rec.sample_index, 'Canonical BioEmu2 convergence rollout sample_index is malformed', 0);
        const nFrames = integer(rec.n_frames, 'Canonical BioEmu2 convergence rollout n_frames is malformed', 0);
        if (typeof rec.status !== 'string'
            || !CM_BIOEMU2_CONVERGENCE_ROLLOUT_STATUSES.has(rec.status as CmBioEmu2ConvergenceRolloutStatus)) {
            throw new Error('Canonical BioEmu2 convergence rollout status is invalid');
        }
        const rolloutStatus = rec.status as CmBioEmu2ConvergenceRolloutStatus;
        const rolloutReason = optionalNullableString(rec.reason, 'Canonical BioEmu2 convergence rollout reason') ?? null;
        const rolloutStatsRun = parseBioEmu2MdsStatsRun(rec.stats_run) ?? null;
        const autocorrelationTime = parseOptionalFiniteMetric(
            rec.autocorrelation_time,
            'Canonical BioEmu2 convergence rollout autocorrelation_time',
        );
        const effectiveSampleSize = parseOptionalFiniteMetric(
            rec.effective_sample_size,
            'Canonical BioEmu2 convergence rollout effective_sample_size',
            0,
        );
        const blockSem = parseOptionalFiniteMetric(
            rec.block_sem,
            'Canonical BioEmu2 convergence rollout block_sem',
            0,
        );
        if (rec.converged !== undefined && rec.converged !== null && typeof rec.converged !== 'boolean') {
            throw new Error('Canonical BioEmu2 convergence rollout converged flag must be boolean or null');
        }
        const converged = rec.converged === undefined ? null : (rec.converged as boolean | null);
        let diagnostics: Record<string, unknown> | null = null;
        if (rec.diagnostics !== undefined && rec.diagnostics !== null) {
            diagnostics = object(rec.diagnostics, 'Canonical BioEmu2 convergence rollout diagnostics must be an object or null');
        }
        const hasComputedMetrics = autocorrelationTime !== null
            || effectiveSampleSize !== null
            || blockSem !== null
            || converged !== null
            || rolloutStatsRun !== null;
        if (rolloutStatus === 'insufficient_frames') {
            if (nFrames >= minimumFrames) {
                throw new Error('Canonical BioEmu2 convergence insufficient_frames rollout contradicts minimum_frames');
            }
            if (hasComputedMetrics) {
                throw new Error('Canonical BioEmu2 convergence insufficient_frames rollout cannot include fallback stats');
            }
        }
        if (rolloutStatus === 'failed' && hasComputedMetrics) {
            throw new Error('Canonical BioEmu2 convergence failed rollout cannot include fallback stats');
        }
        if (rolloutStatus === 'available') {
            if (nFrames < minimumFrames) {
                throw new Error('Canonical BioEmu2 convergence available rollout has fewer frames than minimum_frames');
            }
            if (!rolloutStatsRun && !statsRun) {
                throw new Error('Canonical BioEmu2 convergence available rollout requires a Stats Toolkit run identity');
            }
        }
        return {
            rollout_id: rolloutId,
            target_id: targetId,
            x0_index: x0Index,
            x0_source_sha256: x0SourceSha,
            x0_candidate_id: x0CandidateId,
            ordered_seed: orderedSeed,
            sample_index: sampleIndex,
            n_frames: nFrames,
            status: rolloutStatus,
            reason: rolloutReason,
            stats_run: rolloutStatsRun,
            autocorrelation_time: autocorrelationTime,
            effective_sample_size: effectiveSampleSize,
            block_sem: blockSem,
            converged,
            diagnostics,
        };
    });
    if (status === 'unavailable' || status === 'insufficient_frames' || status === 'not_computed') {
        if (statsRun !== null || statsRuns.length > 0
            || rollouts.some((row) => (
                row.status === 'available'
                || row.autocorrelation_time !== null
                || row.effective_sample_size !== null
                || row.block_sem !== null
                || row.converged !== null
                || row.stats_run !== null
            ))) {
            throw new Error('Canonical BioEmu2 convergence unavailable record cannot include fallback stats');
        }
    }
    if (status === 'available' && !rollouts.some((row) => row.status === 'available')) {
        throw new Error('Canonical BioEmu2 convergence available record must include at least one available rollout');
    }
    return {
        schema_name: 'cm_bioemu2_convergence',
        schema_version: 1,
        status,
        reason,
        minimum_frames: minimumFrames,
        lag_time_ns: lagTimeNs,
        stats_backend: statsBackend,
        stats_tool_id: statsToolId,
        ...(statsMethodVersion !== undefined ? { stats_method_version: statsMethodVersion } : {}),
        stats_run: statsRun,
        stats_runs: statsRuns,
        analysis_run_id: analysisRunId,
        ...(payload.source_rollout_rmsd_path !== undefined
            ? { source_rollout_rmsd_path: optionalNullableString(payload.source_rollout_rmsd_path, 'Canonical BioEmu2 convergence source_rollout_rmsd_path') }
            : {}),
        rollouts,
        errors,
    };
};

export const isFrustratometerSkipped = (
    results: CmResults,
    summary: CmFrustratometerSummary | null = canonicalFrustratometerSummary(results),
): boolean => {
    if (summary?.status === 'skipped') return true;
    return canonicalRequestFrustratometerRequiredness(results) === 'disabled';
};

export const optionalCanonicalAnalysis = (
    results: CmResults,
    summary: CmFrustratometerSummary | null = canonicalFrustratometerSummary(results),
): CmAnalysis | null => {
    const matches = results.records.filter((item) => item.type === 'analysis');
    if (matches.length === 0 && isFrustratometerSkipped(results, summary)) {
        return null;
    }
    return canonicalAnalysis(results);
};

export const canonicalAnalysis = (results: CmResults): CmAnalysis => {
    const matches = results.records.filter((item) => item.type === 'analysis');
    if (matches.length === 0) throw new Error('Canonical analysis is explicitly unavailable');
    if (matches.length !== 1) throw new Error('Canonical analysis authority is ambiguous');
    const payload = object(matches[0].payload, 'Canonical analysis is malformed');
    if (payload.schema_name !== 'cm_analysis' || payload.schema_version !== 1 || payload.formula_version !== 'cm_analysis_v1'
        || !Array.isArray(payload.results) || payload.results.length === 0
        || !Array.isArray(payload.expected_strata) || payload.expected_strata.length === 0
        || !Array.isArray(payload.support_records) || !Array.isArray(payload.pair_ledger)
        || !Array.isArray(payload.exclusions) || !Array.isArray(payload.clash_records)
        || !payload.ranking_policy || typeof payload.ranking_policy !== 'object' || Array.isArray(payload.ranking_policy)) {
        throw new Error('Canonical analysis contract is malformed');
    }
    validateCanonicalAnalysisRows(payload.results);
    return payload as unknown as CmAnalysis;
};

export const validateCanonicalAnalysisRows = (values: unknown[]): CmAnalysisResult[] => {
    values.forEach((value) => {
        const row = object(value, 'Analysis result is malformed');
        if (!['robust', 'conditional', 'insufficient_support'].includes(String(row.status))
            || typeof row.components !== 'object' || typeof row.sort_keys !== 'object') throw new Error('Analysis result contract is malformed');
        string(row.source_row_key, 'Analysis row identity is missing');
        const identity = object(row.identity, 'Analysis residue identity is malformed');
        string(identity.target_id, 'Analysis target identity is missing');
        string(identity.entity_instance_id, 'Analysis entity identity is missing');
        string(identity.auth_asym_id, 'Analysis author chain is missing');
        integer(identity.auth_seq_id, 'Analysis author residue is malformed');
        integer(identity.sequence_index, 'Analysis sequence identity is malformed', 1);
        integer(row.expected_coordinate_count, 'Analysis expected support is malformed', 1);
        integer(row.valid_coordinate_count, 'Analysis valid support is malformed', 0);
    });
    return values as CmAnalysisResult[];
};

export const recordsByType = (results: CmResults, type: string): CmRecord[] =>
    requireApprovedCmResults(results).records.filter((item) => item.type === type);

export const groupExact20Landscape = (rows: CmLandscapeRow[]): CmLandscapeResidue[] => {
    if (rows.length === 0) throw new Error('Canonical candidate landscape is explicitly unavailable');
    if (rows.length % CANONICAL_AMINO_ACIDS.length !== 0) throw new Error('Landscape page does not contain complete exact-20 residues');
    const residues: CmLandscapeResidue[] = [];
    for (let offset = 0; offset < rows.length; offset += CANONICAL_AMINO_ACIDS.length) {
        const slots = rows.slice(offset, offset + CANONICAL_AMINO_ACIDS.length);
        const first = slots[0];
        const identity = `${first.entity_instance_id}\u0000${first.sequence_index}`;
        if (slots.some((slot) => `${slot.entity_instance_id}\u0000${slot.sequence_index}` !== identity)
            || slots.some((slot) => slot.source_entity_id !== first.source_entity_id
                || slot.label_asym_id !== first.label_asym_id
                || slot.label_seq_id !== first.label_seq_id
                || slot.pdb_chain_id !== first.pdb_chain_id
                || slot.pdb_residue_id !== first.pdb_residue_id
                || slot.pdb_insertion_code !== first.pdb_insertion_code
                || slot.model_position !== first.model_position
                || slot.residue_name !== first.residue_name
                || slot.auth_asym_id !== first.auth_asym_id
                || slot.auth_seq_id !== first.auth_seq_id
                || slot.insertion_code !== first.insertion_code
                || slot.wt !== first.wt)
            || slots.some((slot, index) => slot.mutation_aa !== CANONICAL_AMINO_ACIDS[index])) {
            throw new Error('Landscape slots do not match the canonical exact-20 API order');
        }
        residues.push({
            key: `${first.entity_instance_id}:${first.sequence_index}`,
            entity_instance_id: first.entity_instance_id, source_entity_id: first.source_entity_id,
            label_asym_id: first.label_asym_id, label_seq_id: first.label_seq_id,
            auth_asym_id: first.auth_asym_id,
            auth_seq_id: first.auth_seq_id, insertion_code: first.insertion_code,
            sequence_index: first.sequence_index, wt: first.wt,
            pdb_chain_id: first.pdb_chain_id, pdb_residue_id: first.pdb_residue_id,
            pdb_insertion_code: first.pdb_insertion_code, model_position: first.model_position,
            residue_name: first.residue_name, slots,
        });
    }
    return residues;
};

const LEGACY_CM_LANDSCAPE_STATUSES = new Set([
    'ok',
    'unscoreable_residue',
    'missing_row',
    'duplicate_row',
    'malformed_row',
    'nonfinite_score',
    'mapping_failed',
    'conformer_missing',
]);

const LEGACY_CM_LANDSCAPE_ROW_KEYS = [
    'candidate_id',
    'entity_instance_id',
    'auth_asym_id',
    'auth_seq_id',
    'insertion_code',
    'sequence_index',
    'wt',
    'mutation_aa',
    'score',
    'class',
    'scoreable',
    'status',
    'reason',
    'provenance',
] as const;
const LEGACY_CM_LANDSCAPE_ROW_KEY_SET = new Set<string>(LEGACY_CM_LANDSCAPE_ROW_KEYS);

const LEGACY_CM_PROVENANCE_REQUIRED_KEYS = [
    'raw_csv_sha256',
    'checkpoint_sha256',
    'tool_sha256',
    'threshold_policy_sha256',
] as const;

const legacyCmProvenanceIdentity = (value: unknown): string => {
    const provenance = object(value, 'Landscape slot provenance is malformed');
    const expectedKeys = Object.hasOwn(provenance, 'container_sha256')
        ? [...LEGACY_CM_PROVENANCE_REQUIRED_KEYS, 'container_sha256']
        : [...LEGACY_CM_PROVENANCE_REQUIRED_KEYS];
    const actualKeys = Object.keys(provenance).sort();
    const sortedExpectedKeys = [...expectedKeys].sort();
    if (actualKeys.length !== sortedExpectedKeys.length
        || actualKeys.some((key, index) => key !== sortedExpectedKeys[index])
        || expectedKeys.some((key) => typeof provenance[key] !== 'string'
            || !SHA256.test(provenance[key] as string))) {
        throw new Error('Landscape slot provenance must contain exact SHA-256 identity fields');
    }
    return JSON.stringify(expectedKeys.map((key) => [key, provenance[key]]));
};

const legacyCmScoreClass = (score: number): 'high' | 'neutral' | 'minimally_frustrated' =>
    score <= -1.0 ? 'high' : score > 0.55 ? 'minimally_frustrated' : 'neutral';

const validateLegacyCmLandscapeSlot = (
    slot: CmLegacyLandscapeRow,
    expectedCandidateId: string,
    expectedProvenance: string,
): void => {
    const keys = Object.keys(slot);
    if (keys.length !== LEGACY_CM_LANDSCAPE_ROW_KEYS.length
        || keys.some((key) => !LEGACY_CM_LANDSCAPE_ROW_KEY_SET.has(key))
        || LEGACY_CM_LANDSCAPE_ROW_KEYS.some((key) => !Object.hasOwn(slot, key))) {
        throw new Error('Landscape slot fields do not match the historical API contract');
    }
    if (slot.candidate_id !== expectedCandidateId) {
        throw new Error('Landscape slot does not match the selected candidate');
    }
    if (typeof slot.entity_instance_id !== 'string' || !slot.entity_instance_id
        || typeof slot.auth_asym_id !== 'string' || !slot.auth_asym_id
        || typeof slot.auth_seq_id !== 'string' || !/^-?(?:0|[1-9]\d*)$/.test(slot.auth_seq_id)
        || typeof slot.insertion_code !== 'string' || slot.insertion_code.length > 1
        || !Number.isInteger(slot.sequence_index) || slot.sequence_index < 1
        || !CANONICAL_AMINO_ACIDS.includes(slot.wt as typeof CANONICAL_AMINO_ACIDS[number])
        || !CANONICAL_AMINO_ACIDS.includes(slot.mutation_aa as typeof CANONICAL_AMINO_ACIDS[number])) {
        throw new Error('Landscape slot residue identity is malformed');
    }
    const provenance = object(slot.provenance, 'Landscape slot provenance is malformed');
    if (legacyCmProvenanceIdentity(provenance) !== expectedProvenance) {
        throw new Error('Landscape slot provenance is inconsistent');
    }
    if (!LEGACY_CM_LANDSCAPE_STATUSES.has(slot.status)) {
        throw new Error('Landscape slot status is unknown');
    }
    if (typeof slot.scoreable !== 'boolean') {
        throw new Error('Landscape slot scoreable value is malformed');
    }
    if (slot.status === 'ok') {
        if (!slot.scoreable || typeof slot.score !== 'number' || !Number.isFinite(slot.score)
            || slot.class !== legacyCmScoreClass(slot.score) || slot.reason !== null) {
            throw new Error('Landscape slot score, class, or availability semantics are invalid');
        }
        return;
    }
    if (slot.scoreable || slot.score !== null || slot.class !== null
        || typeof slot.reason !== 'string' || !slot.reason) {
        throw new Error('Landscape slot missingness semantics are invalid');
    }
};

export const groupLegacyExact20Landscape = (
    rows: CmLegacyLandscapeRow[],
    expectedCandidateId: string,
): LegacyCmLandscapeResidue[] => {
    if (!expectedCandidateId) throw new Error('Landscape selected candidate is missing');
    if (rows.length === 0) throw new Error('Canonical candidate landscape is explicitly unavailable');
    if (rows.length % CANONICAL_AMINO_ACIDS.length !== 0) {
        throw new Error('Landscape page does not contain complete exact-20 residues');
    }
    const firstProvenance = object(rows[0]?.provenance, 'Landscape slot provenance is malformed');
    const provenanceIdentity = legacyCmProvenanceIdentity(firstProvenance);
    const residues: LegacyCmLandscapeResidue[] = [];
    const seenResidueIdentities = new Set<string>();
    for (let offset = 0; offset < rows.length; offset += CANONICAL_AMINO_ACIDS.length) {
        const slots = rows.slice(offset, offset + CANONICAL_AMINO_ACIDS.length);
        slots.forEach((slot) => validateLegacyCmLandscapeSlot(
            slot,
            expectedCandidateId,
            provenanceIdentity,
        ));
        const first = slots[0];
        const identity = `${first.candidate_id}\u0000${first.entity_instance_id}\u0000${first.auth_asym_id}\u0000${first.auth_seq_id}\u0000${first.insertion_code}\u0000${first.sequence_index}`;
        if (slots.some((slot) => `${slot.candidate_id}\u0000${slot.entity_instance_id}\u0000${slot.auth_asym_id}\u0000${slot.auth_seq_id}\u0000${slot.insertion_code}\u0000${slot.sequence_index}` !== identity)
            || slots.some((slot) => slot.wt !== first.wt)
            || slots.some((slot, index) => slot.mutation_aa !== CANONICAL_AMINO_ACIDS[index])) {
            throw new Error('Landscape slots do not match the canonical exact-20 API order');
        }
        if (seenResidueIdentities.has(identity)) {
            throw new Error('Landscape page repeats one residue identity');
        }
        seenResidueIdentities.add(identity);
        residues.push({
            key: `${first.candidate_id}:${first.entity_instance_id}:${first.auth_asym_id}:${first.auth_seq_id}${first.insertion_code}:${first.sequence_index}`,
            candidate_id: first.candidate_id,
            entity_instance_id: first.entity_instance_id,
            auth_asym_id: first.auth_asym_id,
            auth_seq_id: first.auth_seq_id,
            insertion_code: first.insertion_code,
            sequence_index: first.sequence_index,
            wt: first.wt,
            slots,
            provenance: firstProvenance,
        });
    }
    return residues;
};

export const formatCoordinate = (coordinate: Record<string, unknown>): string =>
    Object.entries(coordinate).map(([key, value]) => `${key.replaceAll('_', ' ')}: ${value == null ? 'none' : String(value)}`).join(' · ');

export const CM_SCIENTIFIC_LIMIT =
    'Independent structural hypotheses with empirical backend confidence and post-hoc PyTorch Frustratometer single-residue analysis; no physical-state, energetic, or functional-effect interpretation is provided.';
