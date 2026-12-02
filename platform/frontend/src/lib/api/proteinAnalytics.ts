import { parseMetricPoints, validateScientificEnvelope, type ScientificCohort, type ScientificPoint } from '../scientificAnalytics';
import { api } from './http';

type ScientificPointFields = Partial<Omit<ScientificPoint, 'id' | 'name' | 'metrics' | 'contract_revision'>> & { contract_revision?: 1 | null };

export interface StatsRunRef {
    run_id: string;
    tool_id?: string | null;
    workspace_id?: string | null;
    status?: string | null;
    method_version?: string | null;
}

export interface MetricDistribution {
    min: number;
    max: number;
    avg: number;
    median: number;
    std_dev: number | null;
    q1?: number | null;
    q3?: number | null;
    iqr?: number | null;
    count?: number | null;
    histogram_bins: number[];
    histogram_counts: number[];
}

export interface JobAnalytics {
    scientific_cohorts?: ScientificCohort[];
    job_id: string;
    design_count: number;
    metrics: Record<string, MetricDistribution | null> | null;
    correlations: Record<string, Array<{ x: number; y: number; id: string }>> | null;
    pipeline_summary: Record<string, UntypedApiValue>;
    analysis_run_id?: string | null;
    stats_run?: StatsRunRef | null;
    stats_status?: string | null;
    stale?: boolean;
    reason?: string | null;
    histogram_bins?: number | null;
    shared_bins?: boolean | null;
}

export interface DesignMetricPoint extends ScientificPointFields {
    id: string;
    name: string;
    metrics: Record<string, number>;
}

export interface BatchAnalytics {
    scientific_cohorts?: ScientificCohort[];
    job_ids: string[];
    metrics_summary: Record<string, Record<string, number>>; // metric -> {job_id -> avg}
    common_metrics: string[];
    run_id?: string | null;
    selection_signature?: string | null;
    stats_run?: StatsRunRef | null;
    stats_status?: string | null;
    reason?: string | null;
}

export interface SelectionSummaryRequest {
    design_ids?: string[];
    job_ids?: string[];
    selection_signature?: string;
    histogram_bins?: number;
    shared_bins?: boolean;
    force_refresh?: boolean;
}

export const fetchJobAnalytics = (jobId: string) =>
    api.get<JobAnalytics>(`/api/analytics/job/${jobId}`).then(response => ({...response, data: validateScientificEnvelope(response.data)}));

export const fetchJobDesignMetrics = (jobId: string, includeChildren?: boolean) =>
    api.get<unknown>(`/api/analytics/job/${jobId}/designs`, includeChildren === undefined ? undefined : { params: { include_children: includeChildren } }).then(response => ({...response, data: parseMetricPoints(response.data)}));

export const fetchBatchAnalytics = (
    jobIds: string[],
    options?: { force_refresh?: boolean; histogram_bins?: number; shared_bins?: boolean },
) =>
    api.post<BatchAnalytics>('/api/analytics/batch', jobIds, options ? { params: options } : undefined)
        .then(response => ({...response, data: validateScientificEnvelope(response.data)}));

export const requestSelectionMetricSummary = (payload: SelectionSummaryRequest) =>
    api.post<PersistedAnalysisRun>('/api/analytics/selection-summary', payload);

export interface StructureAnalysis {
    design_id: string;
    design_name: string;
    residue_count: number;
    chain_ids: string[];
    gyration_radius: number | null;
    secondary_structure: {
        helix: number;
        sheet: number;
        coil: number;
    };
}

export interface StructureComparison {
    design_id: string;
    other_design_id: string;
    rmsd_backbone: number | null;
    rmsd_all_atom: number | null;
}

export interface IpsaeInterfacePairScore {
    chain_1: string;
    chain_2: string;
    pair_type: string;
    ipsae_d0res_asym: number | null;
    ipsae_d0chn_asym: number | null;
    ipsae_d0dom_asym: number | null;
    ipsae_d0res_max: number | null;
    ipsae_d0chn_max: number | null;
    ipsae_d0dom_max: number | null;
    iptm_d0chn_asym: number | null;
    iptm_d0chn_max: number | null;
    n0chn: number | null;
    n0dom: number | null;
    n0dom_max: number | null;
    n0res: number | null;
    n0res_max: number | null;
    d0chn: number | null;
    d0dom: number | null;
    d0dom_max: number | null;
    d0res: number | null;
    d0res_max: number | null;
    residue_label_iptm_asym: string | null;
    residue_label_ipsae_d0chn_asym: string | null;
    residue_label_ipsae_d0dom_asym: string | null;
    residue_label_ipsae_d0res_asym: string | null;
    residue_label_ipsae_d0res_max: string | null;
    interface_residue_count_chain_1: number | null;
    interface_residue_count_chain_2: number | null;
    interface_dist_residue_count_chain_1: number | null;
    interface_dist_residue_count_chain_2: number | null;
    valid_pair_count: number | null;
    dist_valid_pair_count: number | null;
}

export interface IpsaeInterfaceAnalysis {
    ipsae: number | null;
    ipsae_binder_to_target: number | null;
    ipsae_target_to_binder: number | null;
    ipsae_global_max: number | null;
    ipsae_d0chn: number | null;
    ipsae_d0dom: number | null;
    ipsae_chain_pair: string | null;
    ipsae_pair_type: string | null;
    ipsae_n0res: number | null;
    ipsae_n0chn: number | null;
    ipsae_n0dom: number | null;
    ipsae_selected_d0res: number | null;
    ipsae_selected_d0chn: number | null;
    ipsae_selected_d0dom: number | null;
    ipsae_selected_residue: string | null;
    pae_cutoff: number | null;
    dist_cutoff: number | null;
    pair_scores: IpsaeInterfacePairScore[];
}

export interface PersistedAnalysisRun<T = Record<string, unknown>> {
    run_id: string | null;
    analysis_type: string;
    subject_kind: string;
    subject_id: string;
    status: 'missing' | 'queued' | 'running' | 'completed' | 'failed' | 'cancelled' | 'stale' | 'unavailable' | string;
    resource_class: string | null;
    params: Record<string, unknown>;
    cache_hit: boolean;
    summary: Record<string, unknown> | null;
    result: T | null;
    stats_run?: StatsRunRef | null;
    stale?: boolean;
    supersedes_run_id?: string | null;
    reason?: string | null;
    error_message: string | null;
    artifacts: Record<string, unknown>;
    queued_at: string | null;
    started_at: string | null;
    completed_at: string | null;
    last_accessed_at: string | null;
}

export interface JobAnalysisScopeParams {
    include_children?: boolean;
    design_ids?: string[];
    method?: 'pearson' | 'spearman' | 'kendall';
    p_adjust_method?: 'benjamini_hochberg' | 'holm' | 'bonferroni' | 'none';
    histogram_bins?: number;
    shared_bins?: boolean;
}

export const fetchStructureAnalysis = (designId: string) =>
    api.get<StructureAnalysis>(`/api/designs/${designId}/structure-analysis`);

export const fetchStructureComparison = (id1: string, id2: string) =>
    api.get<StructureComparison>(`/api/designs/${id1}/compare/${id2}`);

export const fetchDesignAnalysis = <T = Record<string, unknown>>(
    designId: string,
    analysisType: string,
    params?: Record<string, unknown>,
) =>
    api.get<PersistedAnalysisRun<T>>(`/api/designs/${designId}/analyses/${analysisType}`, { params });

export const triggerDesignAnalysis = <T = Record<string, unknown>>(
    designId: string,
    analysisType: string,
    params?: Record<string, unknown>,
    forceRefresh: boolean = false,
) =>
    api.post<PersistedAnalysisRun<T>>(`/api/designs/${designId}/analyses/${analysisType}`, {
        params: params || {},
        force_refresh: forceRefresh,
    });

export const fetchAnalysisRunById = <T = Record<string, unknown>>(runId: string) =>
    api.get<PersistedAnalysisRun<T>>(`/api/analyses/${encodeURIComponent(runId)}`);

export const fetchJobAnalysis = <T = Record<string, unknown>>(
    jobId: string,
    analysisType: string,
    params?: JobAnalysisScopeParams,
) =>
    api.get<PersistedAnalysisRun<T>>(`/api/jobs/${jobId}/analyses/${analysisType}`, {
        params: {
            include_children: params?.include_children,
            design_ids: params?.design_ids?.length ? params.design_ids.join(',') : undefined,
            method: params?.method,
            p_adjust_method: params?.p_adjust_method,
            histogram_bins: params?.histogram_bins,
            shared_bins: params?.shared_bins,
        },
    });

export const triggerJobAnalysis = <T = Record<string, unknown>>(
    jobId: string,
    analysisType: string,
    params?: JobAnalysisScopeParams,
    forceRefresh: boolean = false,
) =>
    api.post<PersistedAnalysisRun<T>>(`/api/jobs/${jobId}/analyses/${analysisType}`, {
        params: {
            include_children: params?.include_children ?? true,
            design_ids: params?.design_ids ?? [],
            ...(params?.method !== undefined ? { method: params.method } : {}),
            ...(params?.p_adjust_method !== undefined ? { p_adjust_method: params.p_adjust_method } : {}),
            ...(params?.histogram_bins !== undefined ? { histogram_bins: params.histogram_bins } : {}),
            ...(params?.shared_bins !== undefined ? { shared_bins: params.shared_bins } : {}),
        },
        force_refresh: forceRefresh,
    });

export interface AntibodyOverlaySelection {
    region: 'H1' | 'H2' | 'H3' | 'L1' | 'L2' | 'L3';
    chain_id: string;
    start_residue_number: number;
    end_residue_number: number;
}

export interface AntibodyData {
    design_id: string;
    cdrs: {
        H1?: string; H2?: string; H3?: string;
        L1?: string; L2?: string; L3?: string;
    };
    cdr_lengths?: {
        H1?: number | null; H2?: number | null; H3?: number | null;
        L1?: number | null; L2?: number | null; L3?: number | null;
    };
    binder_length?: number | null;
    antibody_type?: string | null;
    humanness_score?: number;
    stability_data?: Record<string, Record<string, number>>; // chain -> pos -> ddG
    imgt_pdb_url?: string;
    detected_antibody_chains?: string | null;
    framework_regions?: {
        fr2_contacts?: string | null;
        de_loop?: string | null;
        fr3_contacts?: string | null;
        fr4_contacts?: string | null;
    };
    binder_chains?: Record<string, string>;
    overlay_selections?: AntibodyOverlaySelection[];
}

export const fetchAntibodyData = (designId: string) =>
    api.get<AntibodyData>(`/api/designs/${designId}/antibody`);

export const fetchAntiFoldLogits = (designId: string) =>
    `/api/designs/${designId}/antifold-logits`;

export interface CorrelationMatrix {
    scientific_cohorts?: ScientificCohort[];
    job_id: string;
    metrics: string[];
    matrix: number[][];
    sample_sizes: number[][];
    p_value_matrix?: (number | null)[][] | null;
    adjusted_p_value_matrix?: (number | null)[][] | null;
    pairs?: Array<{
        var_a: string;
        var_b: string;
        statistic: number | null;
        p_value?: number | null;
        adjusted_p_value?: number | null;
        n?: number;
    }> | null;
    method?: string | null;
    p_adjust_method?: string | null;
    stats_backend?: string | null;
    stats_tool_id?: string | null;
    stats_method_version?: string | null;
    analysis_run_id?: string | null;
    stats_run?: StatsRunRef | null;
    stale?: boolean;
}

export interface AACount {
    aa: string;
    count: number;
    frequency: number;
}

export interface CDRComposition {
    cdr_name: string;
    total_residues: number;
    composition: AACount[];
}

export interface AACompositionResponse {
    job_id: string;
    overall: AACount[];
    by_cdr: CDRComposition[];
}

export interface PositionFrequency {
    position: number;
    frequencies: Record<string, number>;
}

export interface SequenceLogoData {
    cdr_name: string;
    length: number;
    positions: PositionFrequency[];
    consensus: string;
    sequence_count: number;
}

export interface CDRAnalysisResponse {
    job_id: string;
    logos: SequenceLogoData[];
}

export const fetchCorrelationMatrix = (jobId: string) =>
    api.get<CorrelationMatrix>(`/api/analytics/job/${jobId}/correlation-matrix`);

export const fetchAAComposition = (jobId: string) =>
    api.get<AACompositionResponse>(`/api/analytics/job/${jobId}/aa-composition`);

export const fetchCDRLogos = (jobId: string) =>
    api.get<CDRAnalysisResponse>(`/api/analytics/job/${jobId}/cdr-logos`);

export interface ContactMapData {
    design_id: string;
    design_name: string;
    distance_matrix: number[][];  // 2D Cα-Cα distances
    residue_numbers: number[];
    chain_ids: string[];
    size: number;
}

export interface ChainPairIptmData {
    design_id: string;
    design_name: string;
    chain_ids: string[];
    iptm_matrix: (number | null)[][];  // NxN chain iPTM matrix
    size: number;
}

export interface PlotlyMetricPoint extends ScientificPointFields {
    id: string;
    name: string;
    metrics: Record<string, number>;
}

export interface PlotlyMetricMetadata {
    label: string;
    description?: string | null;
    unit?: string | null;
    source?: string | null;
    semantics?: string | null;
    higher_is_better?: boolean | null;
    color?: string | null;
}

export interface PlotlyChartSuggestion {
    id: string;
    label: string;
    type: string;
    xAxis?: string | null;
    yAxis?: string | null;
    zAxis?: string | null;
    colorBy?: string | null;
    description?: string | null;
}

export interface PlotlyMetricsResponse {
    scientific_cohorts?: ScientificCohort[];
    job_id: string;
    metric_keys: string[];
    points: PlotlyMetricPoint[];
    total: number;
    metric_metadata?: Record<string, PlotlyMetricMetadata>;
    chart_suggestions?: PlotlyChartSuggestion[];
}

export const fetchContactMap = (designId: string, maxSize: number = 400) =>
    api.get<ContactMapData>(`/api/designs/${designId}/contact-map`, { params: { max_size: maxSize } });

export const fetchChainPairIptm = (designId: string) =>
    api.get<ChainPairIptmData>(`/api/designs/${designId}/chain-iptm`);

export const fetchDesignPlotlyMetrics = (
    jobId: string,
    params?: { include_children?: boolean; limit?: number; offset?: number; design_ids?: string[] }
) =>
    (params?.design_ids?.length
        ? api.post<PlotlyMetricsResponse>(`/api/designs/by-job/${jobId}/plotly-metrics`, {
            include_children: params.include_children ?? true,
            limit: params.limit,
            offset: params.offset,
            design_ids: params.design_ids,
        })
        : api.get<PlotlyMetricsResponse>(`/api/designs/by-job/${jobId}/plotly-metrics`, {
            params: {
                include_children: params?.include_children,
                limit: params?.limit,
                offset: params?.offset,
            },
        })).then(response => ({...response, data: validateScientificEnvelope(response.data)}));

export interface PAEData {
    design_id: string;
    design_name: string;
    pae_matrix: number[][];  // 2D PAE matrix
    size: number;
    source_mode?: string;
    confidence_file?: string | null;
}

export const fetchPAEData = (designId: string, maxSize = 1024, signal?: AbortSignal) =>
    api.get<unknown>(`/api/designs/${designId}/pae`, { params: { max_size: maxSize }, signal });
