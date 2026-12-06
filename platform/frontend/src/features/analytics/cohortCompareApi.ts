import { api } from '../../lib/api/http';

export type CohortAlignmentMode = 'sequence_global' | 'residue_number';
export type CohortCompareStatus = 'queued' | 'running' | 'completed' | 'failed';
export type StatsToolkitBundleStatus = 'ready' | 'unavailable' | 'partial';

export interface CohortCompareRequest {
    job_ids: string[];
    reference_job_id?: string | null;
    anchor_chain?: string | null;
    partner_chain?: string | null;
    apo_job_ids?: string[];
    plddt_threshold?: number;
    contact_cutoff_angstrom?: number;
    alignment_mode?: CohortAlignmentMode;
    reference_sequence?: string | null;
    reference_numbering_offset?: number;
    reference_label?: string | null;
    max_models_per_job?: number | null;
    force_refresh?: boolean;
}

export interface CohortCompareQueryOptions {
    limit_models?: number;
    offset_models?: number;
    min_contact_persistence?: number;
    job_id?: string;
}

export interface CohortCompareConfig {
    job_ids?: string[];
    reference_job_id?: string | null;
    anchor_chain?: string | null;
    partner_chain?: string | null;
    apo_job_ids?: string[];
    plddt_threshold?: number;
    contact_cutoff_angstrom?: number;
    alignment_mode?: CohortAlignmentMode | string;
    reference_sequence?: string | null;
    reference_numbering_offset?: number;
    reference_label?: string | null;
    max_models_per_job?: number | null;
    [key: string]: unknown;
}

export interface CohortRunSummary {
    job_id: string;
    job_name: string;
    chain_labels: Record<string, string>;
    anchor_chain: string | null;
    partner_chain: string | null;
    n_models: number;
    n_seeds: number;
    anchor_length: number;
    aligned_residues: number;
    core_residues: number;
    representative_design_id: string | null;
    representative_design_name: string | null;
    representative_pdb_url: string | null;
    aligned_cif_url: string | null;
    transform_row_major_4x4: number[];
    is_reference: boolean;
    core_rmsd_median: number | null;
    partner_lrmsd_median: number | null;
    partner_tilt_deg_median: number | null;
    iptm_median: number | null;
    ptm_median: number | null;
}

export interface CohortModelEntry {
    job_id: string;
    job_name: string;
    design_id: string;
    design_name: string;
    display_label: string;
    seed: number | null;
    sample: number | null;
    iptm: number | null;
    ptm: number | null;
    conf_score: number | null;
    core_rmsd: number | null;
    partner_lrmsd: number | null;
    partner_tilt_deg: number | null;
    interface_contact_count: number | null;
    mean_anchor_plddt: number | null;
    mean_interface_plddt: number | null;
    transform_row_major_4x4: number[];
}

export interface CohortContactRunCell {
    residue: string;
    res_num: number | null;
    k: number;
    n: number;
    persistence: number;
    min_dist_median: number | null;
    ci_low: number | null;
    ci_high: number | null;
    fisher_p: number | null;
    fdr_q: number | null;
}

export interface CohortContactRow {
    aligned_pos: number;
    canonical_label: string;
    reference_residue: string | null;
    per_run: Record<string, CohortContactRunCell>;
}

export interface CohortResiduePlddtRow {
    aligned_pos: number;
    canonical_label: string;
    per_run_plddt: Record<string, number | null>;
    per_run_delta_plddt: Record<string, number | null>;
}

export interface CohortParquetArtifactMeta {
    path: string;
    sha256: string;
    rows: number;
}

export interface CohortParquetArtifacts {
    models?: CohortParquetArtifactMeta;
    contacts?: CohortParquetArtifactMeta;
    residue_plddt?: CohortParquetArtifactMeta;
    [key: string]: CohortParquetArtifactMeta | undefined;
}

export interface StatsDescriptiveColumn {
    count?: number;
    total_count?: number;
    missing_count?: number;
    mean?: number | null;
    median?: number | null;
    std?: number | null;
    variance?: number | null;
    min?: number | null;
    max?: number | null;
    q1?: number | null;
    q3?: number | null;
    iqr?: number | null;
}

export interface StatsPairwiseResult {
    first_level?: string;
    second_level?: string;
    group_a?: string;
    group_b?: string;
    run_a?: string;
    run_b?: string;
    statistic?: number | null;
    u_statistic?: number | null;
    z_statistic?: number | null;
    p_value?: number | null;
    adjusted_p_value?: number | null;
    q_value?: number | null;
    reject?: boolean;
    significant?: boolean;
    method?: string;
}

export interface StatsCorrelationPair {
    var_a: string;
    var_b: string;
    statistic: number | null;
    p_value: number | null;
    adjusted_p_value?: number | null;
    ci_low?: number | null;
    ci_high?: number | null;
    significant?: boolean;
}

export interface StatsCorrelationPayload {
    method?: string;
    p_adjust_method?: string;
    n?: number;
    alpha?: number;
    keys?: string[];
    correlation_matrix?: Array<Array<number | null>>;
    p_value_matrix?: Array<Array<number | null>>;
    adjusted_p_value_matrix?: Array<Array<number | null>>;
    pairs?: StatsCorrelationPair[];
    [key: string]: unknown;
}

export interface StatsParetoPayload {
    n_rows?: number;
    pareto_count?: number;
    is_pareto_front?: boolean[];
    front_ranks?: number[];
    crowding_distances?: Array<number | null>;
    desirability_scores?: number[];
    pareto_indices?: number[];
    row_ids?: string[];
    design_ids?: string[];
    objectives?: Array<{ key?: string; direction?: string; weight?: number }> | Record<string, unknown>;
    front_models?: Array<Record<string, unknown>>;
    [key: string]: unknown;
}

export interface StatsPcaPayload {
    n_samples?: number;
    n_features?: number;
    n_components?: number;
    standardize?: boolean;
    feature_names?: string[];
    scores?: number[][];
    plot_scores?: number[][];
    loadings?: number[][];
    singular_values?: number[];
    explained_variance?: number[];
    explained_variance_ratio?: number[];
    cumulative_explained_variance_ratio?: number[];
    row_ids?: string[];
    job_ids?: string[];
    [key: string]: unknown;
}

export interface StatsToolkitBundle {
    status: StatsToolkitBundleStatus;
    reason: string | null;
    tools_invoked: string[];
    runs: Record<string, unknown>;
    descriptive_by_run: Record<string, Record<string, unknown>>;
    seed_stratified: Record<string, unknown>;
    group_tests: Record<string, unknown>;
    correlations: StatsCorrelationPayload;
    pareto: StatsParetoPayload;
    pca: StatsPcaPayload;
}

export interface CohortCompareResponse {
    run_id: string;
    status: CohortCompareStatus;
    cache_hit: boolean;
    selection_signature: string;
    error_message: string | null;
    config: CohortCompareConfig;
    runs: CohortRunSummary[];
    models: CohortModelEntry[];
    models_total: number;
    models_offset: number;
    models_limit: number;
    contacts: CohortContactRow[];
    residue_plddt: CohortResiduePlddtRow[];
    parquet_artifacts: CohortParquetArtifacts;
    stats_toolkit: StatsToolkitBundle;
}

export const IDENTITY_MATRIX_4X4: readonly number[] = Object.freeze([
    1, 0, 0, 0,
    0, 1, 0, 0,
    0, 0, 1, 0,
    0, 0, 0, 1,
]);

export function isValidTransformMatrix4x4(matrix: unknown): matrix is readonly number[] {
    return Array.isArray(matrix)
        && matrix.length === 16
        && matrix.every((value) => typeof value === 'number' && Number.isFinite(value));
}

export function normalizeTransformMatrix4x4(matrix: unknown): number[] {
    return isValidTransformMatrix4x4(matrix) ? [...matrix] : [...IDENTITY_MATRIX_4X4];
}

export function isTerminalCohortStatus(status: CohortCompareStatus | undefined | null): boolean {
    return status === 'completed' || status === 'failed';
}

export async function createCohortCompare(
    payload: CohortCompareRequest,
    signal?: AbortSignal,
): Promise<{ data: CohortCompareResponse; status: number }> {
    const response = await api.post<CohortCompareResponse>('/api/analytics/cohort-compare', payload, {
        signal,
        validateStatus: (status) => status === 200 || status === 202,
    });
    return { data: response.data, status: response.status };
}

export async function fetchCohortCompare(
    runId: string,
    options?: CohortCompareQueryOptions,
    signal?: AbortSignal,
): Promise<CohortCompareResponse> {
    const response = await api.get<CohortCompareResponse>(
        `/api/analytics/cohort-compare/${encodeURIComponent(runId)}`,
        { params: options, signal },
    );
    return response.data;
}

export interface PollCohortCompareOptions {
    intervalMs?: number;
    maxAttempts?: number;
    query?: CohortCompareQueryOptions;
    signal?: AbortSignal;
    onUpdate?: (snapshot: CohortCompareResponse) => void;
}

function sleepAbortable(ms: number, signal?: AbortSignal): Promise<void> {
    return new Promise((resolve, reject) => {
        if (signal?.aborted) {
            reject(new DOMException('Polling aborted', 'AbortError'));
            return;
        }
        const timer = setTimeout(() => {
            signal?.removeEventListener('abort', onAbort);
            resolve();
        }, ms);
        const onAbort = () => {
            clearTimeout(timer);
            reject(new DOMException('Polling aborted', 'AbortError'));
        };
        signal?.addEventListener('abort', onAbort, { once: true });
    });
}

export async function pollCohortCompare(
    runId: string,
    options: PollCohortCompareOptions = {},
): Promise<CohortCompareResponse> {
    const intervalMs = options.intervalMs ?? 1500;
    const maxAttempts = options.maxAttempts ?? 240;
    let latest: CohortCompareResponse | null = null;

    for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
        if (options.signal?.aborted) {
            throw new DOMException('Polling aborted', 'AbortError');
        }
        if (attempt > 0) {
            await sleepAbortable(intervalMs, options.signal);
        }
        latest = await fetchCohortCompare(runId, options.query, options.signal);
        options.onUpdate?.(latest);
        if (isTerminalCohortStatus(latest.status)) {
            return latest;
        }
    }
    if (latest) {
        return latest;
    }
    throw new Error(`Cohort comparison polling timed out for run ${runId}`);
}

export function buildCohortExportTsvUrl(runId: string): string {
    return `/api/analytics/cohort-compare/${encodeURIComponent(runId)}/export.tsv`;
}

export function buildCohortAlignedCifUrl(
    runId: string,
    jobId: string,
    designId?: string | null,
): string {
    const params = new URLSearchParams({ job_id: jobId });
    if (designId) {
        params.set('design_id', designId);
    }
    return `/api/analytics/cohort-compare/${encodeURIComponent(runId)}/aligned-cif?${params.toString()}`;
}
