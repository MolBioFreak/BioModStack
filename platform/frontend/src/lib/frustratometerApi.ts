import { api, EXECUTION_TARGET_STORAGE_KEY, submitPreparedJobAction } from './api';
import type { Job } from './api';
import { resolveApiResourceUrl } from '../runtime/tailnetEnvironment';

export type FrustratometerMode = 'singleresidue' | 'mutational' | 'configurational' | 'smooth';
export type FrustratometerContactMode = 'mutational' | 'configurational' | 'smooth';
export type FrustratometerState = 'highly' | 'neutral' | 'minimally' | 'unavailable';
export type FrustratometerDecoyDistribution =
    | 'sequence'
    | 'sequence_exclude_native'
    | 'pseudocount'
    | 'pseudocount_exclude_native';
export type FrustratometerResidueStatus = 'original' | 'gap_inserted' | 'excluded' | string;

export const FRUSTRATOMETER_MODEL_ID = 'pytorch_frustratometer' as const;
export const FRUSTRATOMETER_MODES: readonly FrustratometerMode[] = [
    'singleresidue',
    'mutational',
    'configurational',
    'smooth',
];
export const FRUSTRATOMETER_CONTACT_MODES: readonly FrustratometerContactMode[] = [
    'mutational',
    'configurational',
    'smooth',
];
export const FRUSTRATOMETER_DECOY_DISTRIBUTIONS: readonly FrustratometerDecoyDistribution[] = [
    'sequence',
    'sequence_exclude_native',
    'pseudocount',
    'pseudocount_exclude_native',
];
export const CANONICAL_AMINO_ACIDS: readonly string[] = [
    'A', 'C', 'D', 'E', 'F', 'G', 'H', 'I', 'K', 'L',
    'M', 'N', 'P', 'Q', 'R', 'S', 'T', 'V', 'W', 'Y',
];

export const MIN_FRUSTRATOMETER_CUTOFF = 7.5;
export const MIN_FRUSTRATOMETER_DECOYS = 2000;
export const DEFAULT_ELECTROSTATICS_K = 4.15;

export interface FrustratometerModeThreshold {
    readonly highly_max?: number;
    readonly minimally_min?: number;
    readonly highly_min?: number;
    readonly minimally_max?: number;
    readonly inverted: boolean;
    readonly scale?: string;
}

export const FRUSTRATOMETER_THRESHOLDS: Readonly<Record<FrustratometerMode, FrustratometerModeThreshold>> = {
    singleresidue: { highly_max: -1.0, minimally_min: 0.55, inverted: false, scale: '[-1.0, 0.55]' },
    mutational: { highly_max: -1.0, minimally_min: 0.78, inverted: false, scale: '[-1.0, 0.78]' },
    configurational: { highly_max: -1.0, minimally_min: 0.78, inverted: false, scale: '[-1.0, 0.78]' },
    smooth: { highly_min: 0.8, minimally_max: -1.2, inverted: true, scale: '[0.8, -1.2] (inverted)' },
};

export interface FrustratometerSettings {
    modes: FrustratometerMode[];
    singleresidue_scan: boolean;
    mutational_contact_scan: boolean;
    chains: string[] | null;
    electrostatics: boolean | number | [number, number, number];
    cutoff: number;
    min_seq_sep: number;
    decoys: number;
    decoy_distribution: FrustratometerDecoyDistribution;
}

export const DEFAULT_FRUSTRATOMETER_SETTINGS: FrustratometerSettings = {
    modes: ['singleresidue', 'mutational'],
    singleresidue_scan: true,
    mutational_contact_scan: false,
    chains: null,
    electrostatics: DEFAULT_ELECTROSTATICS_K,
    cutoff: 9.5,
    min_seq_sep: 3,
    decoys: 100000,
    decoy_distribution: 'sequence',
};

export function cloneDefaultFrustratometerSettings(): FrustratometerSettings {
    return {
        ...DEFAULT_FRUSTRATOMETER_SETTINGS,
        modes: [...DEFAULT_FRUSTRATOMETER_SETTINGS.modes],
        chains: null,
    };
}

export function parseElectrostaticsValue(
    raw: unknown,
): boolean | number | [number, number, number] | null {
    if (raw === false) return false;
    if (raw === true) return DEFAULT_ELECTROSTATICS_K;
    if (typeof raw === 'number') {
        return Number.isFinite(raw) && raw >= 0 ? raw : null;
    }
    if (Array.isArray(raw)) {
        if (raw.length !== 3) return null;
        const nums = raw.map(Number);
        if (nums.some((n) => !Number.isFinite(n) || n < 0)) return null;
        return [nums[0], nums[1], nums[2]];
    }
    if (typeof raw === 'string') {
        const text = raw.trim();
        const low = text.toLowerCase();
        if (!text || low === 'true' || low === 'on' || low === 'default') return DEFAULT_ELECTROSTATICS_K;
        if (low === 'false' || low === 'off' || low === 'none') return false;
        if (text.includes(',')) {
            const parts = text.split(',').map((token) => token.trim());
            if (parts.length !== 3 || parts.some((p) => !p)) return null;
            const nums = parts.map(Number);
            if (nums.some((n) => !Number.isFinite(n) || n < 0)) return null;
            return [nums[0], nums[1], nums[2]];
        }
        const single = Number(text);
        return Number.isFinite(single) && single >= 0 ? single : null;
    }
    return null;
}

export function hydrateFrustratometerSettings(
    raw: Partial<FrustratometerSettings> | Record<string, unknown> | null | undefined,
): FrustratometerSettings {
    const base = cloneDefaultFrustratometerSettings();
    if (!raw || typeof raw !== 'object') return base;
    const rec = raw as Record<string, unknown>;
    const modesRaw = Array.isArray(rec.modes)
        ? rec.modes.filter((m): m is FrustratometerMode =>
            typeof m === 'string' && (FRUSTRATOMETER_MODES as readonly string[]).includes(m),
        )
        : base.modes;
    const modes: FrustratometerMode[] = modesRaw.length > 0
        ? FRUSTRATOMETER_MODES.filter((m) => modesRaw.includes(m))
        : base.modes;
    const chains = Array.isArray(rec.chains)
        ? Array.from(new Set(rec.chains.map((c) => String(c).trim()).filter(Boolean)))
        : typeof rec.chains === 'string'
            ? Array.from(new Set(rec.chains.split(',').map((c) => c.trim()).filter(Boolean)))
            : null;
    const parsedElectro = parseElectrostaticsValue(rec.electrostatics);
    const electrostatics: boolean | number | [number, number, number] =
        parsedElectro !== null ? parsedElectro : base.electrostatics;
    const cutoff = typeof rec.cutoff === 'number' && Number.isFinite(rec.cutoff) && rec.cutoff >= MIN_FRUSTRATOMETER_CUTOFF
        ? rec.cutoff
        : base.cutoff;
    const minSeqSep = typeof rec.min_seq_sep === 'number' && Number.isInteger(rec.min_seq_sep) && rec.min_seq_sep >= 1
        ? rec.min_seq_sep
        : base.min_seq_sep;
    const decoys = typeof rec.decoys === 'number' && Number.isInteger(rec.decoys) && rec.decoys >= MIN_FRUSTRATOMETER_DECOYS
        ? rec.decoys
        : base.decoys;
    const decoyDistribution: FrustratometerDecoyDistribution =
        typeof rec.decoy_distribution === 'string'
        && (FRUSTRATOMETER_DECOY_DISTRIBUTIONS as readonly string[]).includes(rec.decoy_distribution)
            ? (rec.decoy_distribution as FrustratometerDecoyDistribution)
            : base.decoy_distribution;
    return {
        modes,
        singleresidue_scan: typeof rec.singleresidue_scan === 'boolean'
            ? rec.singleresidue_scan && modes.includes('singleresidue')
            : modes.includes('singleresidue'),
        mutational_contact_scan: typeof rec.mutational_contact_scan === 'boolean'
            ? rec.mutational_contact_scan && modes.includes('mutational')
            : false,
        chains: chains && chains.length > 0 ? chains : null,
        electrostatics,
        cutoff,
        min_seq_sep: minSeqSep,
        decoys,
        decoy_distribution: decoyDistribution,
    };
}

/**
 * Exact native classification matching pytorch_frustratometer/utils/weights.py
 * (torch.searchsorted(..., right=False)):
 * - singleresidue: <= -1.0 highly, -1.0 < FI <= 0.55 neutral, > 0.55 minimally
 * - mutational/configurational: <= -1.0 highly, -1.0 < FI <= 0.78 neutral, > 0.78 minimally
 * - smooth (inverted): > 0.8 highly, -1.2 < FI <= 0.8 neutral, <= -1.2 minimally
 */
export function classifyFrustrationIndex(
    mode: FrustratometerMode,
    value: number | null | undefined,
): FrustratometerState {
    if (value == null || !Number.isFinite(value)) return 'unavailable';
    const threshold = FRUSTRATOMETER_THRESHOLDS[mode];
    if (threshold.inverted) {
        if (value > (threshold.highly_min ?? 0.8)) return 'highly';
        if (value <= (threshold.minimally_max ?? -1.2)) return 'minimally';
        return 'neutral';
    }
    if (value <= (threshold.highly_max ?? -1.0)) return 'highly';
    if (value > (threshold.minimally_min ?? 0.55)) return 'minimally';
    return 'neutral';
}

export function formatFrustrationStateLabel(state: FrustratometerState | string | null | undefined): string {
    switch (state) {
        case 'highly': return 'Highly frustrated';
        case 'neutral': return 'Neutral';
        case 'minimally': return 'Minimally frustrated';
        default: return 'Unavailable';
    }
}

export function formatResidueIdentityLabel(ident: FrustratometerResidueIdentity): string {
    if (ident.label) return ident.label;
    if (ident.is_observed && ident.auth_seq != null) {
        return `${ident.auth_chain}:${ident.auth_seq}${ident.ins_code || ''}`;
    }
    if (!ident.is_observed) {
        return `${ident.auth_chain}:[${ident.status}:${ident.res_idx}]`;
    }
    return `${ident.auth_chain}:${ident.res_idx}`;
}

export function formatThresholdNote(mode: FrustratometerMode): string {
    const t = FRUSTRATOMETER_THRESHOLDS[mode];
    if (t.inverted) {
        return `Smooth native thresholds (inverted): > ${t.highly_min} highly frustrated, <= ${t.minimally_max} minimally frustrated`;
    }
    return `${mode} native thresholds: <= ${t.highly_max} highly frustrated, > ${t.minimally_min} minimally frustrated`;
}

export function inferStructureFormat(prefix: string | null | undefined): 'pdb' | 'cif' {
    const low = String(prefix ?? '').trim().toLowerCase();
    return low.endsWith('.cif') || low.endsWith('.mmcif') ? 'cif' : 'pdb';
}

export function activeLaunchContextId(): string | null {
    if (typeof window === 'undefined') return null;
    const value = new URLSearchParams(window.location.search).get('launch_context_id');
    return value && value.trim() ? value.trim() : null;
}

export function selectedFrustratometerExecutionTarget(): string | null {
    if (typeof window === 'undefined') return null;
    try {
        const stored = window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY);
        return stored && stored.trim() ? stored.trim() : null;
    } catch {
        return null;
    }
}

export interface FrustratometerResidueIdentity {
    chain: string;
    res_idx: number;
    auth_chain: string;
    auth_seq: number | null;
    ins_code: string;
    label_chain: string | null;
    label_seq: number | null;
    status: FrustratometerResidueStatus;
    is_observed: boolean;
    label: string;
}

export interface FrustratometerDensityCounts {
    total: number;
    n_highly: number;
    n_neutral: number;
    n_minimally: number;
    rel_highly: number | null;
    rel_neutral: number | null;
    rel_minimally: number | null;
}

export interface FrustratometerResidueRow extends FrustratometerResidueIdentity {
    aa: string | null;
    density_res?: number | null;
    native_energy?: number | null;
    decoy_energy?: number | null;
    sd_energy?: number | null;
    frst_index: number | null;
    raw_frst_index?: number | null;
    frst_state: FrustratometerState | null;
    mutational_5adens?: FrustratometerDensityCounts;
    configurational_5adens?: FrustratometerDensityCounts;
}

export interface FrustratometerSingleResidueMutationRow extends FrustratometerResidueIdentity {
    aa_native: string;
    aa_mutant: string;
    native_energy: number | null;
    mutant_energy: number | null;
    frst_index: number | null;
    frst_state: FrustratometerState;
}

export type FrustratometerMutationRow = FrustratometerSingleResidueMutationRow;

export interface FrustratometerContactRow {
    mode: FrustratometerContactMode;
    res1: number;
    res2: number;
    chain1: string;
    chain2: string;
    residue1: FrustratometerResidueIdentity;
    residue2: FrustratometerResidueIdentity;
    density_res1: number | null;
    density_res2: number | null;
    aa1: string;
    aa2: string;
    native_energy: number | null;
    decoy_energy: number | null;
    sd_energy: number | null;
    frst_index: number | null;
    raw_frst_index: number | null;
    welltype: string;
    welltype_group: 'direct' | 'water_mediated' | string;
    frst_state: FrustratometerState;
    native_frst_state: string;
    is_observed: boolean;
}

export interface FrustratometerDensityRow extends FrustratometerResidueIdentity, FrustratometerDensityCounts {
    mode: 'mutational' | 'configurational';
}

export interface FrustratometerContactMutationCell {
    aa1_native: string;
    aa2_native: string;
    aa1_mutant: string;
    aa2_mutant: string;
    native_energy: number | null;
    mutant_energy: number | null;
    frst_index: number | null;
    frst_state: FrustratometerState;
}

export interface FrustratometerHistogram {
    edges?: number[];
    bin_edges?: number[];
    counts: number[];
}

export interface FrustratometerDistributionStats {
    count: number;
    mean: number | null;
    median: number | null;
    std: number | null;
    min: number | null;
    max: number | null;
    q1: number | null;
    q3: number | null;
    iqr: number | null;
}

export interface FrustratometerAminoAcidStats extends FrustratometerDistributionStats {
    histogram?: FrustratometerHistogram | null;
}

export interface FrustratometerMutationScanStatistics {
    per_amino_acid: Record<string, FrustratometerAminoAcidStats>;
    per_residue_alternatives: Record<string, FrustratometerDistributionStats>;
    per_residue_alternatives_truncated: boolean;
}

export interface FrustratometerStatsRun {
    run_id: string;
    workspace_id?: string;
    tool_id?: string;
    tool_version?: string;
    method_version?: string | null;
}

export interface FrustratometerModeSummary {
    total: number;
    scored: number;
    unavailable: number;
    highly_count: number;
    neutral_count: number;
    minimally_count: number;
    highly_fraction: number;
    neutral_fraction: number;
    minimally_fraction: number;
    mean_frst_index: number | null;
    median_frst_index: number | null;
    std_frst_index?: number | null;
    min_frst_index: number | null;
    max_frst_index: number | null;
    q1_frst_index?: number | null;
    q3_frst_index?: number | null;
    iqr_frst_index?: number | null;
    histogram?: FrustratometerHistogram | null;
    welltype_counts?: Record<string, number>;
    has_5adens?: boolean;
}

export interface FrustratometerNativeArtifact {
    relative_path: string;
    name: string;
    size_bytes: number;
}

export interface FrustratometerPassProvenance {
    pass_index?: number;
    name?: string;
    argv?: string[];
    command?: string[];
    modes?: string[];
    dmfs?: boolean;
    no_pdb_write?: boolean;
    [key: string]: unknown;
}

export interface FrustratometerRepairSummary {
    total?: number;
    observed?: number;
    gap_inserted?: number;
    excluded?: number;
    log_lines?: string[];
    [key: string]: unknown;
}

export interface FrustratometerSummary {
    contract: string;
    model_id: string;
    stats_status?: 'not_computed' | 'queued' | 'running' | 'ready' | 'unavailable' | string;
    stats_unavailable_reason?: string | null;
    stats_run?: FrustratometerStatsRun | null;
    stale?: boolean;
    analysis_run_id?: string | null;
    histogram_bins?: number;
    shared_bins?: boolean;
    job_id?: string;
    job_status?: string;
    job_name?: string;
    prefix: string;
    settings: Partial<FrustratometerSettings> | null;
    source: Record<string, unknown> | null;
    package_version: string | null;
    image_digest: string | null;
    passes: FrustratometerPassProvenance[];
    thresholds: Record<FrustratometerMode, FrustratometerModeThreshold>;
    available_modes: FrustratometerMode[];
    available_scans: {
        singleresidue_mutations: boolean;
        mutational_contact_mutations: boolean;
    };
    chains: string[];
    mode_summaries: Partial<Record<FrustratometerMode, FrustratometerModeSummary>>;
    mutation_scan_statistics?: FrustratometerMutationScanStatistics | null;
    hotspots: FrustratometerResidueRow[];
    repair: FrustratometerRepairSummary;
    artifacts: FrustratometerNativeArtifact[];
}

export interface FrustratometerResiduesResponse {
    contract: string;
    total: number;
    thresholds: FrustratometerModeThreshold;
    residues: FrustratometerResidueRow[];
}

export interface FrustratometerMutationsResponse {
    contract: string;
    total: number;
    amino_acids: string[];
    thresholds: FrustratometerModeThreshold;
    mutations: FrustratometerSingleResidueMutationRow[];
}

export interface FrustratometerContactsResponse {
    contract: string;
    mode: FrustratometerContactMode;
    thresholds: FrustratometerModeThreshold;
    total: number;
    offset: number;
    limit: number;
    has_mutational_contact_scan: boolean;
    contacts: FrustratometerContactRow[];
}

export interface FrustratometerDensityResponse {
    contract: string;
    mode: 'mutational' | 'configurational';
    total: number;
    density: FrustratometerDensityRow[];
}

export interface FrustratometerContactMutationsResponse {
    contract: string;
    mode: 'mutational';
    thresholds: FrustratometerModeThreshold;
    amino_acids: string[];
    contact: FrustratometerContactRow;
    fi_available: boolean;
    total: number;
    cells: FrustratometerContactMutationCell[];
}

export interface FrustratometerSourceInspection {
    filename: string;
    format: string;
    sha256: string;
    size_bytes: number;
    chains: string[];
    residue_count: number;
    chain_residue_counts: Record<string, number>;
    path?: string;
}

export interface FrustratometerSettingsContract {
    model_id: string;
    defaults: FrustratometerSettings;
    modes: FrustratometerMode[];
    decoy_distributions: FrustratometerDecoyDistribution[];
    thresholds: Record<FrustratometerMode, FrustratometerModeThreshold>;
    schema: Record<string, unknown>;
}

export interface FrustratometerSettingsValidation {
    settings: FrustratometerSettings;
    passes: FrustratometerPassProvenance[];
}

export interface FrustratometerSubmitOptions {
    settings?: Partial<FrustratometerSettings>;
    job_name?: string | null;
    execution_target_id?: string | null;
    launch_context_id?: string | null;
}

export interface FrustratometerCandidateHandoffRequest extends FrustratometerSubmitOptions {
    source_job_id?: string | null;
    design_id?: string | null;
    structure_path?: string | null;
    source_metadata?: Record<string, unknown>;
}

export interface FrustratometerLoopCandidatesRequest {
    source_job_id: string;
    design_ids: string[];
    settings?: Partial<FrustratometerSettings>;
    job_name_prefix?: string | null;
    execution_target_id?: string | null;
    launch_context_id?: string | null;
    idempotency_key?: string | null;
}

export interface FrustratometerLoopCandidatesResponse {
    source_job_id?: string;
    loop_job_id?: string;
    selected_design_ids?: string[];
    selected_design_count?: number;
    count?: number;
    jobs?: Job[];
    launched_jobs: Job[];
}

export async function fetchFrustratometerSettingsContract(signal?: AbortSignal): Promise<FrustratometerSettingsContract> {
    const { data } = await api.get<FrustratometerSettingsContract>('/api/frustratometer/settings', { signal });
    return data;
}

export async function validateFrustratometerSettings(
    settings: Partial<FrustratometerSettings>,
    signal?: AbortSignal,
): Promise<FrustratometerSettingsValidation> {
    const { data } = await api.post<FrustratometerSettingsValidation>('/api/frustratometer/settings/validate', { settings }, { signal });
    return data;
}

export async function inspectFrustratometerUpload(file: File, signal?: AbortSignal): Promise<FrustratometerSourceInspection> {
    const form = new FormData();
    form.append('file', file);
    const { data } = await api.post<FrustratometerSourceInspection>('/api/frustratometer/sources/inspect/upload', form, { signal });
    return data;
}

export async function inspectFrustratometerOwned(targetPdb: string, signal?: AbortSignal): Promise<FrustratometerSourceInspection> {
    const { data } = await api.post<FrustratometerSourceInspection>('/api/frustratometer/sources/inspect/owned', { target_pdb: targetPdb }, { signal });
    return data;
}

export async function submitFrustratometerUpload(file: File, options: FrustratometerSubmitOptions = {}): Promise<Job> {
    const form = new FormData();
    form.append('file', file);
    if (options.settings) form.append('settings_json', JSON.stringify(options.settings));
    if (options.job_name) form.append('job_name', options.job_name);
    const target = options.execution_target_id === undefined
        ? selectedFrustratometerExecutionTarget()
        : options.execution_target_id;
    if (target) form.append('execution_target_id', target);
    const launchContextId = options.launch_context_id ?? activeLaunchContextId();
    if (launchContextId) form.append('launch_context_id', launchContextId);
    const { data } = await submitPreparedJobAction(() =>
        api.post<Job & { launched_job?: Job }>('/api/frustratometer/jobs/upload', form),
    );
    return data.launched_job ?? data;
}

export async function submitFrustratometerOwned(
    targetPdb: string,
    options: FrustratometerSubmitOptions = {},
): Promise<Job> {
    const target = options.execution_target_id === undefined
        ? selectedFrustratometerExecutionTarget()
        : options.execution_target_id;
    const { data } = await submitPreparedJobAction(() =>
        api.post<Job & { launched_job?: Job }>('/api/frustratometer/jobs/owned', {
            target_pdb: targetPdb,
            settings: options.settings ?? DEFAULT_FRUSTRATOMETER_SETTINGS,
            job_name: options.job_name || null,
            execution_target_id: target || null,
            launch_context_id: options.launch_context_id ?? activeLaunchContextId(),
        }),
    );
    return data.launched_job ?? data;
}

export async function reanalyzeFrustratometerJob(
    address: FrustratometerResultAddress,
    options: FrustratometerSubmitOptions = {},
): Promise<Job> {
    const target = options.execution_target_id === undefined
        ? selectedFrustratometerExecutionTarget()
        : options.execution_target_id;
    const candidateId = typeof address === 'string' ? undefined : address.candidateId;
    const { data } = await submitPreparedJobAction(() =>
        api.post<Job & { launched_job?: Job }>(resultUrl(address, 'reanalyze'), {
            settings: options.settings ?? DEFAULT_FRUSTRATOMETER_SETTINGS,
            job_name: options.job_name || null,
            execution_target_id: target || null,
            launch_context_id: options.launch_context_id ?? activeLaunchContextId(),
            ...(candidateId ? { candidate_id: candidateId } : {}),
        }),
    );
    return data.launched_job ?? data;
}

export async function handoffFrustratometerCandidate(request: FrustratometerCandidateHandoffRequest): Promise<Job> {
    const target = request.execution_target_id === undefined
        ? selectedFrustratometerExecutionTarget()
        : request.execution_target_id;
    const { data } = await submitPreparedJobAction(() =>
        api.post<Job & { launched_job?: Job }>('/api/frustratometer/candidates/handoff', {
            source_job_id: request.source_job_id || null,
            design_id: request.design_id || null,
            structure_path: request.structure_path || null,
            settings: request.settings ?? DEFAULT_FRUSTRATOMETER_SETTINGS,
            job_name: request.job_name || null,
            execution_target_id: target || null,
            launch_context_id: request.launch_context_id ?? activeLaunchContextId(),
            source_metadata: request.source_metadata ?? {},
        }),
    );
    return data.launched_job ?? data;
}

export async function analyzeFrustratometerLoopCandidates(
    request: FrustratometerLoopCandidatesRequest,
): Promise<FrustratometerLoopCandidatesResponse> {
    const { submitPreparedSelectedMutation } = await import('./binderContinuation');
    const target = request.execution_target_id === undefined
        ? selectedFrustratometerExecutionTarget()
        : request.execution_target_id;
    return submitPreparedSelectedMutation(async () => {
        const { data } = await api.post<FrustratometerLoopCandidatesResponse>('/api/frustratometer/jobs/loop-candidates', {
            source_job_id: request.source_job_id,
            design_ids: request.design_ids,
            settings: request.settings ?? DEFAULT_FRUSTRATOMETER_SETTINGS,
            job_name_prefix: request.job_name_prefix || null,
            execution_target_id: target || null,
            launch_context_id: request.launch_context_id ?? activeLaunchContextId(),
            ...(request.idempotency_key ? { idempotency_key: request.idempotency_key } : {}),
        });
        return {
            ...data,
            launched_jobs: data.launched_jobs ?? data.jobs ?? [],
        };
    });
}

export type FrustratometerResultAddress = string | { jobId: string; candidateId: string };

function resultUrl(address: FrustratometerResultAddress, path: string): string {
    const jobId = typeof address === 'string' ? address : address.jobId;
    const search = typeof address === 'string' ? '' : `?candidate_id=${encodeURIComponent(address.candidateId)}`;
    return `/api/frustratometer/jobs/${encodeURIComponent(jobId)}/${path}${search}`;
}

export async function fetchFrustratometerCandidates(jobId: string, signal?: AbortSignal) {
    type Candidate = { candidate_id: string; status: string; source_filename: string | null };
    const { data } = await api.get<{ candidates: Candidate[] }>(resultUrl(jobId, 'fanout'), { signal });
    return data.candidates;
}

export interface FrustratometerSummaryQueryOptions {
    histogram_bins?: number;
    shared_bins?: boolean;
}

export async function fetchFrustratometerSummary(
    address: FrustratometerResultAddress,
    hotspotLimit = 20,
    signal?: AbortSignal,
    options?: FrustratometerSummaryQueryOptions,
): Promise<FrustratometerSummary> {
    const params: Record<string, unknown> = { hotspot_limit: hotspotLimit };
    if (options?.histogram_bins !== undefined) params.histogram_bins = options.histogram_bins;
    if (options?.shared_bins !== undefined) params.shared_bins = options.shared_bins;
    const { data } = await api.get<FrustratometerSummary>(resultUrl(address, 'summary'), { params, signal });
    return data;
}

export async function recomputeFrustratometerSummary(
    address: FrustratometerResultAddress,
    options: { histogram_bins: number; shared_bins: boolean },
): Promise<{ run_id: string; status: string }> {
    const { data } = await api.post<{ run_id: string; status: string }>(resultUrl(address, 'summary/recompute'), {
        histogram_bins: options.histogram_bins,
        shared_bins: options.shared_bins,
    });
    return data;
}

export async function fetchFrustratometerResidues(
    address: FrustratometerResultAddress,
    params: { chain?: string; state?: string; include_rebuilt?: boolean } = {},
    signal?: AbortSignal,
): Promise<FrustratometerResiduesResponse> {
    const { data } = await api.get<FrustratometerResiduesResponse>(resultUrl(address, 'residues'), {
        params,
        signal,
    });
    return data;
}

export async function fetchFrustratometerMutations(
    address: FrustratometerResultAddress,
    params: { chain?: string; res_idx?: number; auth_seq?: number } = {},
    signal?: AbortSignal,
): Promise<FrustratometerMutationsResponse> {
    const { data } = await api.get<FrustratometerMutationsResponse>(resultUrl(address, 'mutations'), {
        params,
        signal,
    });
    return data;
}

export async function fetchFrustratometerContacts(
    address: FrustratometerResultAddress,
    params: {
        mode: FrustratometerContactMode;
        chain?: string;
        res_idx?: number;
        state?: string;
        welltype?: string;
        min_abs_index?: number;
        offset?: number;
        limit?: number;
    },
    signal?: AbortSignal,
): Promise<FrustratometerContactsResponse> {
    const { data } = await api.get<FrustratometerContactsResponse>(resultUrl(address, 'contacts'), {
        params,
        signal,
    });
    return data;
}

export async function fetchFrustratometerDensity(
    address: FrustratometerResultAddress,
    params: { mode: 'mutational' | 'configurational'; chain?: string },
    signal?: AbortSignal,
): Promise<FrustratometerDensityResponse> {
    const { data } = await api.get<FrustratometerDensityResponse>(resultUrl(address, 'density'), {
        params,
        signal,
    });
    return data;
}

export async function fetchFrustratometerContactMutations(
    address: FrustratometerResultAddress,
    params: { chain1: string; res1: number; chain2: string; res2: number },
    signal?: AbortSignal,
): Promise<FrustratometerContactMutationsResponse> {
    const { data } = await api.get<FrustratometerContactMutationsResponse>(resultUrl(address, 'contact-mutations'), {
        params,
        signal,
    });
    return data;
}

export function frustratometerStructureUrl(address: FrustratometerResultAddress): string {
    return resolveApiResourceUrl(resultUrl(address, 'structure'));
}

export function frustratometerArtifactDownloadUrl(address: FrustratometerResultAddress, relativePath: string): string {
    const encoded = relativePath
        .split('/')
        .filter(Boolean)
        .map((segment) => encodeURIComponent(segment))
        .join('/');
    return resolveApiResourceUrl(resultUrl(address, `artifacts/${encoded}`));
}
