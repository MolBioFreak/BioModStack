export const PROJECT_ANALYTICS_CONFIG_SCHEMA = 'bms.project.analytics-config.v1' as const;

export type CalibrationBand = 'above' | 'gray_zone' | 'below';
export type OutgroupPolarity = 'ancestral_retained' | 'derived_a' | 'derived_b' | 'divergent_both';

export interface ProjectAnalyticsFactorRow {
    job_id: string;
    row_factor: string;
    col_factor: string;
    expected_positive?: boolean | null;
    subgroup?: string | null;
    label?: string | null;
}

export interface SuggestFactorTableRequest {
    project_id: string;
    job_ids?: string[] | null;
    include_completed_only?: boolean;
}

export interface SuggestedFactorRow {
    job_id: string;
    row_factor: string;
    col_factor: string;
    label?: string | null;
    expected_positive?: boolean | null;
}

export interface SuggestFactorTableResponse {
    project_id: string;
    suggested_rows: SuggestedFactorRow[];
    row_factors: string[];
    col_factors: string[];
    unmatched_job_ids: string[];
    strategy: string;
    confidence_note: string;
}

export interface ProjectAnalyticsSubdomain {
    name: string;
    ranges: Array<[number, number]>;
}

export interface ProjectAnalyticsPocketPair {
    label: string;
    pos_a: number;
    pos_b: number;
}

export interface ProjectAnalyticsSavedCohort {
    id: string;
    name: string;
    job_ids: string[];
    filter_query?: string | null;
    created_at?: string | null;
}

export interface ProjectAnalyticsConfig {
    schema: typeof PROJECT_ANALYTICS_CONFIG_SCHEMA;
    title: string;
    reference_label?: string | null;
    reference_offset: number;
    rigid_core_plddt_cutoff: number;
    exclude_ranges: Array<[number, number]>;
    factor_rows: ProjectAnalyticsFactorRow[];
    subdomains: ProjectAnalyticsSubdomain[];
    pocket_pairs: ProjectAnalyticsPocketPair[];
    residue_crosswalk: Record<string, Record<string, number>>;
    linked_msa_receipt_id?: string | null;
    saved_cohorts?: ProjectAnalyticsSavedCohort[];
}

export interface ProjectAnalyticsConfigEnvelope {
    project_id: string;
    record_id: string | null;
    supersedes_record_id: string | null;
    created_at: string | null;
    author: string | null;
    config: ProjectAnalyticsConfig;
}

export interface RegisterStatsHandoffPayload {
    stats_run_id: string;
    entity_kind?: 'stats_toolkit_run' | 'analysis_run';
    toolkit_version?: string;
    title?: string;
    caption?: string;
    tool_id?: string;
    source_resource_ids?: string[];
    source_content_digests?: string[];
    source_job_ids?: string[];
    analysis_run_ids?: string[];
    result_content_digest?: string;
    result_generation_or_revision?: string;
    acknowledgement?: Record<string, unknown>;
}

export interface StatsHandoffReceiptResponse {
    schema: string;
    receipt_id: string;
    project_id: string;
    entity_kind: string;
    stats_run_id: string;
    tool_id: string | null;
    title: string;
    verification_authority: string;
    availability: string;
    reopen_uri: string;
}

export interface FactorialMatrixRequest {
    project_id?: string | null;
    factor_rows: ProjectAnalyticsFactorRow[];
    metric: string;
    chain_pair?: [number, number] | null;
    aggregation_unit: 'seed_mean' | 'design_sample' | 'job_median';
    anova_subgrid_rows?: string[] | null;
    anova_subgrid_cols?: string[] | null;
    pca_n_clusters?: number;
    contrasts?: Array<[string, string, string]> | null;
    calibration_threshold?: number | null;
    calibration_gray_margin?: number | null;
    force_refresh?: boolean;
}

export interface FactorialMatrixCell {
    job_id: string;
    job_ids?: string[];
    label?: string | null;
    row_factor: string;
    col_factor: string;
    expected_positive?: boolean | null;
    subgroup?: string | null;
    n_designs: number;
    n_seeds: number;
    n_units: number;
    mean: number | null;
    median: number | null;
    std: number | null;
    iqr: number | null;
    q1?: number | null;
    q3?: number | null;
    min?: number | null;
    max?: number | null;
    summary_value?: number | null;
    seed_means?: number[];
    seed_min?: number | null;
    seed_max?: number | null;
    seed_iqr?: number | null;
    seed_values?: number[] | null;
    calibration_band?: CalibrationBand | null;
}

export interface FactorialContrastEntry {
    contrast_id: string;
    row_a: string;
    row_b: string;
    col_factor: string;
    status: string;
    reason?: string | null;
    n_a: number;
    n_b: number;
    median_a: number | null;
    median_b: number | null;
    u_statistic: number | null;
    p_value: number | null;
    fdr_q: number | null;
    significant: boolean | null;
    cliffs_delta: number | null;
    rank_biserial_correlation: number | null;
    stats_run?: { run_id?: string; tool_id?: string } | null;
}

export interface FactorialMatrixResponse {
    analysis_run_id?: string | null;
    cache_hit?: boolean;
    stats_toolkit_status: 'ready' | 'unavailable' | 'partial';
    reason?: string | null;
    project_id?: string | null;
    metric: string;
    aggregation_unit: string;
    row_levels: string[];
    col_levels: string[];
    matrix_cells: FactorialMatrixCell[];
    summary_stats_run?: { run_id?: string; tool_id?: string } | null;
    anova_subgrid?: {
        rows: string[];
        cols: string[];
        dropped_rows: string[];
        dropped_cols: string[];
        selection_mode: string;
        n_cells: number;
        n_observations: number;
        design_columns: number;
        df_resid: number;
    } | null;
    factorial_anova?: {
        status: string;
        reason?: string | null;
        anova_table?: Array<{
            term: string;
            degrees_of_freedom: number;
            f_statistic: number | null;
            p_value: number | null;
            partial_eta_squared: number | null;
            reject?: boolean | null;
        }>;
        stats_run?: { run_id?: string; tool_id?: string } | null;
    } | null;
    pca?: {
        status: string;
        reason?: string | null;
        row_labels?: string[];
        feature_names?: string[];
        dropped_cols?: string[];
        scores?: number[][];
        loadings?: number[][];
        explained_variance_ratio?: number[];
        group_labels?: string[];
        group_summaries?: Array<Record<string, unknown>>;
        stats_run?: { run_id?: string; tool_id?: string } | null;
    } | null;
    clustering?: {
        status: string;
        reason?: string | null;
        row_labels?: string[];
        n_clusters?: number;
        labels?: number[];
        silhouette_mean?: number | null;
        clusters?: Array<{ cluster_id: number; size: number; medoid_index: number; medoid_label?: string | null; member_indices: number[] }>;
        stats_run?: { run_id?: string; tool_id?: string } | null;
    } | null;
    contrasts?: {
        status: string;
        reason?: string | null;
        items: FactorialContrastEntry[];
        stats_run?: { run_id?: string; tool_id?: string } | null;
    } | null;
    tools_invoked?: string[];
}

export interface ProjectPairedCompareInputPair {
    pair_id: string;
    job_id_a?: string | null;
    job_id_b?: string | null;
    value_a?: number | null;
    value_b?: number | null;
    outgroup_job_id?: string | null;
    outgroup_value?: number | null;
}

export interface ProjectPairedCompareRequest {
    label_a: string;
    label_b: string;
    metric: string;
    pairs: ProjectPairedCompareInputPair[];
    alpha?: number;
    outgroup_reference_value?: number | null;
    outgroup_tolerance?: number;
    force_refresh?: boolean;
}

export interface ProjectPairedCompareOutputPair {
    pair_id: string;
    value_a: number;
    value_b: number;
    delta: number;
    outgroup_value?: number | null;
    delta_a_vs_outgroup?: number | null;
    delta_b_vs_outgroup?: number | null;
    polarity?: OutgroupPolarity | null;
}

export interface ProjectPairedCompareResponse {
    analysis_run_id?: string | null;
    cache_hit?: boolean;
    stats_toolkit_status: 'ready' | 'partial' | 'unavailable';
    reason: string | null;
    label_a: string;
    label_b: string;
    metric: string;
    n_pairs: number;
    pairs: ProjectPairedCompareOutputPair[];
    wilcoxon: {
        statistic: number | null;
        p_value: number | null;
        raw_result?: Record<string, unknown> | null;
        stats_run?: { run_id?: string | null; tool_id?: string | null } | null;
    } | null;
    paired_t: {
        statistic: number | null;
        p_value: number | null;
        ci_low: number | null;
        ci_high: number | null;
        raw_result?: Record<string, unknown> | null;
        stats_run?: { run_id?: string | null; tool_id?: string | null } | null;
    } | null;
    delta_bootstrap_ci: {
        estimate: number | null;
        ci_low: number | null;
        ci_high: number | null;
        statistic?: string | null;
        stats_run?: { run_id?: string | null; tool_id?: string | null } | null;
    } | null;
    tools_invoked: string[];
}

export interface LinkableProjectMsa {
    receipt_id: string;
    entity_kind: 'family_msa_job_result' | 'family_msa_import';
    title: string;
    molecule: string;
    sequence_count: number;
    alignment_length: number;
    created_at?: string | null;
}

export interface MsaConservationTrackPoint {
    aligned_pos: number;
    residue: string;
    column_index: number | null;
    consensus: string | null;
    occupancy: number | null;
    shannon_entropy: number | null;
    conservation_entropy: number | null;
    gap_weighted_conservation: number | null;
}

export interface MsaCladeContrastSite {
    rank: number;
    ref_pos: number;
    column_index: number;
    ref_residue: string;
    jsd_score: number;
    clade_a_entropy: number;
    clade_b_entropy: number;
    clade_a_consensus: string;
    clade_b_consensus: string;
    clade_a_consensus_freq: number;
    clade_b_consensus_freq: number;
    divergence_type: string;
    is_interface: boolean;
    outgroup_residue?: string | null;
    outgroup_polarity?: string | null;
}

export interface MsaCladeContrastResult {
    clade_a_label: string;
    clade_b_label: string;
    clade_a_count: number;
    clade_b_count: number;
    ambiguous_count: number;
    status: string;
    warning?: string | null;
    molstar_jsd_values: Record<string, number>;
    stats_toolkit_status?: string | null;
    stats_run_ref?: { run_id?: string | null; tool_id?: string | null } | null;
    sites: MsaCladeContrastSite[];
}

export interface MsaConservationProjectionRequest {
    receipt_id: string;
    target_sequence?: string;
    positions?: Array<{ aligned_pos: number; residue: string }>;
    reference_row_id?: string | null;
    min_identity?: number;
    clade_a_label?: string | null;
    clade_b_label?: string | null;
    clade_a_patterns?: string[] | null;
    clade_b_patterns?: string[] | null;
    clade_a_sequence_ids?: string[] | null;
    clade_b_sequence_ids?: string[] | null;
    interface_residues?: number[] | null;
    outgroup_sequence_id?: string | null;
    persist_to_stats_toolkit?: boolean;
}

export interface MsaConservationProjection {
    receipt_id: string;
    entity_kind: string;
    title: string;
    matched_row_id: string;
    matched_row_label: string;
    match_method: string;
    sequence_identity: number;
    coverage: number;
    n_taxa: number;
    n_columns: number;
    mapped_count: number;
    total_positions: number;
    tracks: MsaConservationTrackPoint[];
    clade_contrast?: MsaCladeContrastResult | null;
}

export interface StructuralCrossJobSummary {
    job_id: string;
    job_name: string;
    anchor_chain: string;
    is_reference: boolean;
    n_models: number;
    anchor_length: number;
    mapped_canonical_residues: number;
    medoid_index: number;
    medoid_design_id: string;
    medoid_design_name: string;
    medoid_display_label: string;
    medoid_plddt: number | null;
    medoid_selection_method: string;
    within_rmsd_summary?: {
        count?: number | null;
        mean?: number | null;
        median?: number | null;
        std?: number | null;
        min?: number | null;
        max?: number | null;
    } | null;
    mean_rmsf_angstrom: number;
    peak_rmsf_angstrom: number;
    helix_spans: Array<Record<string, unknown>>;
    aligned_cif_url?: string;
}

export interface StructuralCrossShiftPeak {
    start_pos: number;
    end_pos: number;
    peak_pos: number;
    max_shift_angstrom: number;
    n_residues: number;
    mean_plddt_a: number;
    mean_plddt_b: number;
    mean_rmsf_a: number;
    mean_rmsf_b: number;
}

export interface StructuralCrossPairComparison {
    job_a_id: string;
    job_a_name: string;
    job_b_id: string;
    job_b_name: string;
    n_common: number;
    n_rigid_core: number;
    seq_identity_pct: number | null;
    rmsd_all_angstrom: number | null;
    rigid_core_rmsd_angstrom: number | null;
    subdomains_combined_rmsd_angstrom: number | null;
    subdomain_rmsds: Record<string, { name: string; n_residues: number; rmsd_angstrom: number | null }>;
    hinge_angle_deg: number | null;
    com_shift_angstrom: number | null;
    shift_peaks: StructuralCrossShiftPeak[];
}

export interface StructuralCrossPocketWidth {
    label: string;
    pos_a: number;
    pos_b: number;
    per_job: Record<string, {
        medoid_distance_angstrom: number | null;
        n_models: number;
        summary?: { mean?: number | null; std?: number | null; median?: number | null } | null;
    }>;
}

export interface StructuralCrossContactPersistenceEntry {
    res_a: number;
    res_b: number;
    res_a_name: string;
    res_b_name: string;
    interaction_type: string;
    seeds_present: number;
    seeds_total: number;
    persistence: number;
}

export interface StructuralCrossParalogDiffPairInput {
    job_a_id: string;
    job_b_id: string;
    outgroup_job_id?: string | null;
    receptor_chain?: string | null;
    partner_chain?: string | null;
}

export interface StructuralCrossContactDiffItem {
    ref_pos: number;
    partner_pos: number;
    interaction_type: string;
    persistence_a: number;
    persistence_b: number;
    persistence_outgroup?: number | null;
    delta_persistence: number;
    status: string;
    polarity?: OutgroupPolarity | string | null;
}

export interface StructuralCrossParalogDiffSummary {
    gained_contacts: number;
    lost_contacts: number;
    lost_salt_bridges: number;
    gained_salt_bridges: number;
    retained_contacts: number;
}

export interface StructuralCrossResidueDelta {
    ref_pos: number;
    delta_contact_persistence: number;
    delta_sasa?: number | null;
    delta_interface_pae?: number | null;
    polarity?: OutgroupPolarity | string | null;
}

export interface StructuralCrossParalogDiff {
    contact_diffs: StructuralCrossContactDiffItem[];
    summary: StructuralCrossParalogDiffSummary;
    residue_deltas: StructuralCrossResidueDelta[];
    molstar_diff_values: Record<string, number>;
}

export interface StructuralCrossAnalysisResponse {
    run_id: string;
    pairwise_mode?: 'all_pairs' | 'reference_vs_each' | string;
    status: string;
    cache_hit: boolean;
    selection_signature: string;
    error_message?: string | null;
    config: Record<string, unknown>;
    jobs: StructuralCrossJobSummary[];
    pairwise_comparisons: StructuralCrossPairComparison[];
    pocket_widths: StructuralCrossPocketWidth[];
    residue_rmsf: Array<{
        canonical_pos: number;
        canonical_label: string;
        subdomain: string | null;
        per_job_rmsf: Record<string, number>;
        per_job_plddt: Record<string, number>;
    }>;
    contact_persistence?: Record<string, StructuralCrossContactPersistenceEntry[]> | null;
    paralog_diff?: StructuralCrossParalogDiff | null;
    stats_toolkit_status: string;
}

export interface StructuralSurfaceRegionSummary {
    sasa: number;
    exposed_net_charge: number;
    total_net_charge: number;
    pos_sasa: number;
    neg_sasa: number;
    hydrophobic_sasa: number;
    mean_esp_kTe: number;
    residue_count: number;
    exposed_residue_count: number;
}

export interface StructuralSurfaceJobSummary {
    job_id: string;
    job_name: string;
    anchor_chain: string;
    is_reference: boolean;
    design_id: string;
    design_name: string;
    design_selection_source: string;
    whole_domain: StructuralSurfaceRegionSummary;
    subdomains: Record<string, StructuralSurfaceRegionSummary>;
    patches: Record<string, StructuralSurfaceRegionSummary>;
    dipole_magnitude_debye: number;
    salt_bridge_count: number;
    salt_bridges: Array<Record<string, unknown>>;
}

export interface StructuralSurfaceChargeReversal {
    canonical_pos: number;
    canonical_label: string;
    subdomain: string | null;
    aa_a: string;
    aa_b: string;
    charge_a: number;
    charge_b: number;
    delta_charge: number;
    delta_esp_kTe: number;
    is_full_reversal: boolean;
}

export interface InterfaceComplementaritySummary {
    job_id: string;
    job_name: string;
    design_id?: string | null;
    is_reference: boolean;
    status: string;
    receptor_chain?: string | null;
    partner_chain?: string | null;
    n_interface_pairs: number;
    pearson_r?: number | null;
    cosine_similarity?: number | null;
    opposing_charge_fraction?: number | null;
    net_charge_product?: number | null;
    interface_salt_bridge_count: number;
    delta_vs_reference?: number | null;
}

export interface StructuralSurfaceResponse {
    run_id: string;
    pairwise_mode?: 'all_pairs' | 'reference_vs_each' | string;
    status: string;
    cache_hit: boolean;
    selection_signature: string;
    error_message?: string | null;
    physics: Record<string, number>;
    jobs: StructuralSurfaceJobSummary[];
    pairwise_charge_diffs: Array<{
        job_a_id: string;
        job_a_name: string;
        job_b_id: string;
        job_b_name: string;
        n_exposed_charge_shifts: number;
        n_full_reversals: number;
        reversals: StructuralSurfaceChargeReversal[];
        exposed_shifts: StructuralSurfaceChargeReversal[];
    }>;
    residue_surface: Array<{
        canonical_pos: number;
        canonical_label: string;
        subdomain: string | null;
        per_job_aa: Record<string, string>;
        per_job_sasa: Record<string, number>;
        per_job_esp_kTe: Record<string, number>;
    }>;
    interface_complementarity?: InterfaceComplementaritySummary[] | null;
    stats_toolkit_status: string;
}

export interface AnalysisRunEnvelope {
    run_id: string | null;
    title?: string | null;
    caption?: string | null;
    analysis_type: string;
    subject_kind: string;
    subject_id: string;
    status: string;
    params: Record<string, unknown>;
    cache_hit: boolean;
    summary: Record<string, unknown> | null;
    result: Record<string, unknown> | null;
    error_message: string | null;
    completed_at: string | null;
}

export interface CohortGroupRule {
    name: string;
    pattern: string;
    is_regex?: boolean;
}

export interface CohortGroupCompareRequest {
    project_id?: string | null;
    job_ids: string[];
    surface_run_ids?: string[];
    cross_run_ids?: string[];
    observations?: import('./analyticsDataset').Observation[];
    column_mapping?: import('./analyticsDataset').TableMapping;
    grouping_mode: 'table' | 'pattern_rules' | 'batch' | 'mode' | 'model';
    group_rules?: CohortGroupRule[];
    target_granularity?: 'job' | 'target';
    pairing_mode?: 'key' | 'none' | 'strip_group_token' | 'regex_capture';
    pairing_regex?: string | null;
    metrics: string[];
    chain_pair?: [number, number] | null;
    surface_run_id?: string | null;
    cross_run_id?: string | null;
    correlate_x?: string | null;
    correlate_y?: string | null;
    run_pca?: boolean;
    alpha?: number;
    force_refresh?: boolean;
}

export interface CohortGroupStatValues {
    n?: number | null;
    mean?: number | null;
    sd?: number | null;
    median?: number | null;
    q25?: number | null;
    q75?: number | null;
    min?: number | null;
    max?: number | null;
}

export interface CohortGroupMetricSummary {
    metric: string;
    label: string;
    group_stats: Record<string, CohortGroupStatValues>;
    test_family?: string | null;
    primary_test?: string | null;
    statistic?: number | null;
    p_value?: number | null;
    q_value?: number | null;
    secondary_test?: string | null;
    secondary_p_value?: number | null;
    effect_size?: number | null;
    effect_size_label?: string | null;
    delta_mean?: number | null;
    delta_median?: number | null;
    delta_ci_low?: number | null;
    delta_ci_high?: number | null;
    n_pairs: number;
    frac_b_gt_a?: number | null;
    post_hoc: Array<Record<string, unknown>>;
    stats_run?: { run_id?: string | null; tool_id?: string | null; workspace_id?: string | null } | null;
    secondary_stats_run?: { run_id?: string | null; tool_id?: string | null; workspace_id?: string | null } | null;
    reason?: string | null;
}

export interface CohortGroupPcaSummary {
    status: 'completed' | 'skipped' | 'unavailable';
    reason?: string | null;
    feature_names: string[];
    explained_variance_ratio: number[];
    points: Array<{ unit_id: string; job_id: string; label: string; group: string; pc1: number; pc2: number }>;
    centroids: Record<string, { n: number; pc1_mean: number; pc2_mean: number }>;
    loadings: Array<{ feature: string; label: string; pc1: number; pc2: number }>;
    stats_run?: { run_id?: string | null; tool_id?: string | null } | null;
}

export interface CohortGroupCorrelationSummary {
    status: 'completed' | 'skipped' | 'unavailable';
    reason?: string | null;
    metric_x?: string | null;
    metric_y?: string | null;
    n_points: number;
    spearman_rho?: number | null;
    spearman_p?: number | null;
    pearson_r?: number | null;
    pearson_p?: number | null;
    points: Array<{ unit_id: string; job_id: string; label: string; group: string; x: number; y: number }>;
    stats_run?: { run_id?: string | null; tool_id?: string | null } | null;
}

export interface CohortGroupCompareResponse {
    ambiguous_keys?: string[];
    mixed_effects?: Record<string, unknown>;
    column_mapping?: Record<string,unknown>;
    analysis_run_id?: string | null;
    cache_hit: boolean;
    stats_toolkit_status: 'ready' | 'partial' | 'unavailable';
    reason?: string | null;
    project_id?: string | null;
    grouping_mode: string;
    target_granularity: string;
    pairing_mode: string;
    groups: string[];
    group_counts: Record<string, number>;
    n_jobs_input: number;
    n_units_total: number;
    n_units_grouped: number;
    n_units_unmatched: number;
    n_matched_pairs: number;
    available_metrics: Array<{ metric: string; label: string; source: string }>;
    metric_summaries: CohortGroupMetricSummary[];
    pca?: CohortGroupPcaSummary | null;
    correlation?: CohortGroupCorrelationSummary | null;
    units: Array<{
        unit_id: string;
        job_id: string;
        label: string;
        group: string;
        pair_key?: string | null;
        batch_name?: string | null;
        n_models: number;
        metrics: Record<string, number>;
    }>;
    paired_rows: Array<{
        pair_key: string;
        job_a_id: string;
        job_b_id: string;
        label_a: string;
        label_b: string;
        metrics: Record<string, { a: number; b: number; delta: number }>;
    }>;
    linked_surface_run_id?: string | null;
    linked_cross_run_id?: string | null;
    tools_invoked: string[];
}
