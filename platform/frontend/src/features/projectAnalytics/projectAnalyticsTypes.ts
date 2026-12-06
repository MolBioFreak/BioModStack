export const PROJECT_ANALYTICS_CONFIG_SCHEMA = 'bms.project.analytics-config.v1' as const;

export interface ProjectAnalyticsFactorRow {
    job_id: string;
    row_factor: string;
    col_factor: string;
    expected_positive?: boolean | null;
    subgroup?: string | null;
    label?: string | null;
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

export interface StructuralCrossAnalysisResponse {
    run_id: string;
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

export interface StructuralSurfaceResponse {
    run_id: string;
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
    stats_toolkit_status: string;
}
