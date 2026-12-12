import type { NativeResults, NativeScalarQuery } from '../scientificAnalytics';
import type { RfLoopMetrics, RfaConfidenceScope, RfaModifiableRange, RfaModifiableResidue, StructureSourceSelection } from './typesProteins';

export interface Design {
    native_sample?: { producer_method?: string; producer_sample?: string; producer_rank?: number; producer_output_key?: string; producer_partition?: string; [key: string]: UntypedApiValue } | null;
    core_protein_scientific_contract?: 1 | null;
    scientific_structure_document?: import('../../structureViewer/contracts/structureIdentity').StructureDocumentRef | null;
    id: string;
    job_id: string;
    name: string;
    pdb_path: string | null;
    num_helices: number | null;
    num_strands: number | null;
    rog: number | null;
    rfd_rog: number | null;
    mpnn_score: number | null;
    fampnn_psce: number | null;
    fampnn_max_residue_psce?: number | null;
    fampnn_min_residue_psce?: number | null;
    plddt_overall: number | null;
    plddt_binder: number | null;
    plddt_target: number | null;
    pae_overall: number | null;
    pae_interaction: number | null;
    ptm: number | null;
    conf_score: number | null;
    rmsd_overall: number | null;
    rmsd_binder: number | null;
    rmsd_target?: number | null;
    ligand_iptm: number | null;
    affinity_score: number | null;
    binder_probability: number | null;
    // Interface metrics (complexes)
    iptm: number | null;
    protein_iptm: number | null;
    complex_iplddt: number | null;
    complex_ipde: number | null;
    disorder: number | null;
    num_recycles: number | null;
    has_clash: boolean | null;
    chains_ptm: Record<string, number | null> | Array<number | null> | null;
    pair_chains_iptm: Record<string, Record<string, number | null> | null> | Array<Array<number | null> | null> | null;
    residue_plddt?: number[] | null;
    confidence_metrics: Record<string, unknown> | null;
    normalized_metrics?: Record<string, Record<string, unknown>> | null;
    metric_provenance?: Record<string, unknown> | null;
    metric_completeness?: {
        overall_status?: string;
        status?: string;
        missing?: string[];
        [key: string]: unknown;
    } | null;
    ipsae: number | null;
    ipsae_min?: number | null;
    ipsae_binder_to_target?: number | null;
    ipsae_target_to_binder?: number | null;
    ipsae_d0chn?: number | null;
    ipsae_d0dom?: number | null;
    ipsae_chain_pair?: string | null;
    pdockq?: number | null;
    pdockq2?: number | null;
    lis?: number | null;
    ranking_score?: number | null;
    buried_sasa?: number | null;
    interface_ddg?: number | null;
    // Backbone grouping & epitope analysis
    backbone_id: number | null;
    epitope_contact_count: number | null;
    epitope_min_distance: number | null;
    epitope_min_atom_distance?: number | null;
    epitope_nearest_antibody_residue?: string | null;
    epitope_nearest_target_residue?: string | null;
    epitope_nearest_antibody_atom?: string | null;
    epitope_nearest_target_atom?: string | null;
    epitope_mapping_mode?: string | null;
    epitope_centroid_distance?: number | null;
    target_contact_count?: number | null;
    target_min_distance?: number | null;
    target_min_atom_distance?: number | null;
    target_nearest_antibody_residue?: string | null;
    target_nearest_target_residue?: string | null;
    target_nearest_antibody_atom?: string | null;
    target_nearest_target_atom?: string | null;
    target_centroid_distance?: number | null;
    detected_antibody_chains?: string | null;
    detected_target_chain?: string | null;
    antibody_residue_count?: number | null;
    target_residue_count?: number | null;
    epitope_residue_count?: number | null;
    passed_screen?: boolean | null;
    screening_reason?: string | null;
    source_stage?: string | null;
    artifact_group?: string | null;
    stage_family?: string | null;
    stage_mode?: string | null;
    source_stage_job_id?: string | null;
    source_stage_family?: string | null;
    source_stage_mode?: string | null;
    source_pdb_path?: string | null;
    source_design_name?: string | null;
    artifact_class?: string | null;
    artifact_schema_version?: number | null;
    review_profile_id?: string | null;
    review_contract_version?: number | null;
    review_contract_source?: string | null;
    review_artifact_manifest?: {
        schema?: string;
        artifacts?: Record<string, {
            kind?: string; state?: 'ready' | 'missing' | 'invalid'; path?: string | null; reason?: string | null;
            artifact_id?: string; target_state?: string; format?: string; sha256?: string;
            download_url?: string; model_number?: number; source_structure?: StructureSourceSelection;
            predictor?: string; validator?: string; native_sample_key?: string; source_sequence_key?: string;
        }>;
        roles?: Record<string, unknown> & { has_binder?: boolean };
    } | null;
    review_role_map?: Record<string, unknown> | null;
    result_set?: string | null;
    result_set_label?: string | null;
    analysis_contract_id?: string | null;
    supported_analyzers?: string[];
    viewer_capabilities?: string[];
    required_fields?: string[];
    required_artifacts?: string[];
    result_contract_schema_version?: number | null;
    result_contract_source?: string | null;
    lineage_root_job_id?: string | null;
    parent_design_id?: string | null;
    origin_design_id?: string | null;
    origin_job_id?: string | null;
    origin_backbone_design_id?: string | null;
    provenance?: Record<string, unknown> | null;
    is_imported?: boolean;
    import_source?: string | null;
    import_method?: string | null;
    import_label?: string | null;
    rfa_loop_metrics?: RfLoopMetrics | null;
    rfa_hotspot_metrics?: Record<string, unknown> | null;
    rfa_hotspot_covered_count?: number | null;
    rfa_hotspot_min_distance?: number | null;
    rfa_hotspot_avg_min_distance?: number | null;
    rfa_runtime_seconds?: number | null;
    rfa_device?: string | null;
    rfa_diffusion_steps?: number | null;
    rfa_noise_scale_ca?: number | null;
    rfa_noise_scale_frame?: number | null;
    rfa_guide_scale?: number | null;
    rfa_plddt_initial?: number | null;
    rfa_plddt_final?: number | null;
    rfa_plddt_delta?: number | null;
    rfa_plddt_selected?: number | null;
    rfa_plddt_nonselected?: number | null;
    rfa_plddt_primary?: number | null;
    rfa_plddt_modifiable?: number | null;
    rfa_plddt_all_residue?: number | null;
    rfa_plddt_nonmodifiable?: number | null;
    rfa_plddt_framework?: number | null;
    rfa_plddt_target?: number | null;
    rfa_modifiable_residues?: RfaModifiableResidue[] | null;
    rfa_modifiable_ranges?: RfaModifiableRange[] | null;
    rfa_confidence_scope?: RfaConfidenceScope | null;
    rfa_design_loops?: string[] | null;
    rfa_hotspots?: string[] | null;
    // Antibody annotation
    binder_length: number | null;
    binder_sequence?: string | null;
    antibody_type: string | null;
    cdr_h1: string | null;
    cdr_h2: string | null;
    cdr_h3: string | null;
    cdr_l1: string | null;
    cdr_l2: string | null;
    cdr_l3: string | null;
    cdr_h1_length: number | null;
    cdr_h2_length: number | null;
    cdr_h3_length: number | null;
    cdr_l1_length: number | null;
    cdr_l2_length: number | null;
    cdr_l3_length: number | null;
    // Framework contact hotspots (Zavrtanik 2018)
    fr2_contacts: string | null;  // IMGT 37, 42, 44, 45, 47
    de_loop: string | null;       // IMGT 72-75
    fr3_contacts: string | null;  // IMGT 82-87
    fr4_contacts: string | null;  // IMGT 101-103
    // Frustration analysis (PyTorch Frustratometer)
    frustration_high_count: number | null;
    frustration_min_count: number | null;
    frustration_pct_high: number | null;
    frustration_residues: Array<{ pos: number; chain: string; frust: number; frustClass: string }> | null;
    frustration_csv_path: string | null;
    frustration_csv_relpath?: string | null;
    // PPIFlow maturation metrics
    maturation_delta_interface: number | null;
    maturation_interface_score: number | null;
    maturation_rmsd: number | null;
    maturation_selected_delta_interface?: number | null;
    maturation_selected_interface_score?: number | null;
    maturation_selected_rmsd?: number | null;
    maturation_nonselected_rmsd?: number | null;
    ppiflow_primary_loop?: string | null;
    ppiflow_primary_loop_rmsd?: number | null;
    ppiflow_primary_loop_target_contact_delta?: number | null;
    ppiflow_primary_loop_target_distance_delta?: number | null;
    ppiflow_primary_loop_epitope_contact_delta?: number | null;
    ppiflow_primary_loop_epitope_distance_delta?: number | null;
    ppiflow_objective_mode?: string | null;
    ppiflow_objective_score?: number | null;
    ppiflow_filter_passed?: boolean | null;
    ppiflow_filter_reason?: string | null;
    ppiflow_loop_metrics?: Record<string, unknown> | null;
    rosetta_interface_score?: number | null;
    rosetta_interface_dg?: number | null;
    rosetta_interface_dsasa?: number | null;
    rosetta_interface_packstat?: number | null;
    rosetta_interface_shape_complementarity?: number | null;
    rosetta_interface_hbond_count?: number | null;
    rosetta_interface_id?: string | null;
    rosetta_interface_score_unit?: string | null;
    rosetta_interface_score_direction?: string | null;
    rosetta_interface_analyzer_used?: boolean | null;
    rosetta_interface_warning?: string | null;
    is_favorite: boolean;
    notes: string | null;
    created_at: string;
}

export interface DesignAggregateSummary {
    total: number;
    favorites: number;
    avg_plddt: number | null;
    avg_pae: number | null;
    avg_ptm: number | null;
    avg_iptm: number | null;
    avg_ipsae: number | null;
    avg_affinity: number | null;
    avg_binder_probability: number | null;
    avg_epitope_contacts: number | null;
    avg_target_contacts: number | null;
    avg_epitope_distance: number | null;
    avg_target_distance: number | null;
    avg_hotspot_coverage: number | null;
    avg_psce: number | null;
    high_confidence: number;
    low_error: number;
    high_contacts: number;
    screen_passed: number;
    screen_failed: number;
}

export interface DesignListResponse {
    scientific?: NativeResults | null;
    model_counts?: Record<string, number>;
    designs: Design[];
    total: number;
    summary?: DesignAggregateSummary | null;
}

export interface DesignFilters {
    native?: NativeScalarQuery;
    native_output?: 'page' | 'ids';
    job_id?: string;
    model_id?: string;
    include_children?: boolean;
    design_ids?: string[];
    q?: string;
    backbone_id?: number;
    plddt_min?: number;
    pae_max?: number;
    iptm_min?: number;
    ipsae_min?: number;
    epitope_contacts_min?: number;
    target_contacts_min?: number;
    epitope_max_dist?: number;
    target_max_dist?: number;
    binder_length_min?: number;
    binder_length_max?: number;
    cdr_h1_min?: number;
    cdr_h1_max?: number;
    cdr_h2_min?: number;
    cdr_h2_max?: number;
    cdr_h3_min?: number;
    cdr_h3_max?: number;
    rog_min?: number;
    rog_max?: number;
    rfd_rog_min?: number;
    rfd_rog_max?: number;
    favorites_only?: boolean;
    artifact_group?: string;
    artifact_class?: string;
    stage_family?: string;
    source_stage_family?: string;
    sort_by?: DesignSortField;
    sort_desc?: boolean;
    limit?: number;
    offset?: number;
    include_summary?: boolean;
}

export type DesignSortField =
    | 'name'
    | 'plddt'
    | 'plddt_overall'
    | 'plddt_binder'
    | 'plddt_target'
    | 'iptm'
    | 'ptm'
    | 'pae'
    | 'pae_overall'
    | 'pae_interaction'
    | 'conf_score'
    | 'ligand_iptm'
    | 'rmsd_binder'
    | 'rmsd_overall'
    | 'rmsd_target'
    | 'has_clash'
    | 'rog'
    | 'rfd_rog'
    | 'backbone'
    | 'backbone_id'
    | 'binder_length'
    | 'cdr_h1_length'
    | 'cdr_h2_length'
    | 'cdr_h3_length'
    | 'epitope_contact_count'
    | 'target_contact_count'
    | 'epitope_min_distance'
    | 'target_min_distance'
    | 'epitope_min_atom_distance'
    | 'target_min_atom_distance'
    | 'epitope_centroid_distance'
    | 'target_centroid_distance'
    | 'affinity_score'
    | 'binder_probability'
    | 'fampnn_psce'
    | 'ipsae'
    | 'ipsae_min'
    | 'pdockq'
    | 'pdockq2'
    | 'lis'
    | 'ranking_score'
    | 'buried_sasa'
    | 'interface_ddg'
    | 'rfa_hotspot_covered_count'
    | 'rfa_hotspot_min_distance'
    | 'rfa_hotspot_avg_min_distance'
    | 'rfa_runtime_seconds'
    | 'rfa_plddt_final'
    | 'rfa_plddt_selected'
    | 'rfa_plddt_delta'
    | 'frustration_high_count'
    | 'frustration_pct_high'
    | 'maturation_delta_interface'
    | 'maturation_interface_score'
    | 'maturation_rmsd'
    | 'maturation_selected_delta_interface'
    | 'maturation_selected_interface_score'
    | 'maturation_selected_rmsd'
    | 'maturation_nonselected_rmsd'
    | 'ppiflow_primary_loop'
    | 'ppiflow_primary_loop_rmsd'
    | 'ppiflow_primary_loop_target_contact_delta'
    | 'ppiflow_primary_loop_target_distance_delta'
    | 'ppiflow_primary_loop_epitope_contact_delta'
    | 'ppiflow_primary_loop_epitope_distance_delta'
    | 'ppiflow_objective_score'
    | 'fr2_contacts'
    | 'binding_tier'
    | 'is_favorite';

export interface DesignNormalizedMetricsResponse {
    design_id: string;
    job_id: string;
    core_scalars: Record<string, number | boolean | null>;
    namespaces: string[];
    metrics: Record<string, Record<string, unknown>>;
}

export interface JobNormalizedMetricsResponse {
    job_id: string;
    model_id: string;
    namespaces: string[];
    metrics: Record<string, Record<string, Record<string, unknown>>>;
}

export interface BackboneSummary {
    job_id: string;
    total: number;
    assigned_total?: number;
    unassigned_total?: number;
    backbones: Record<number, {
        count: number;
        avg_plddt: number | null;
        max_plddt?: number | null;
        avg_iptm: number | null;
        avg_ptm: number | null;
        min_pae: number | null;
        avg_target_contacts?: number | null;
        min_target_contacts?: number | null;
        max_target_contacts?: number | null;
        avg_epitope_contacts?: number | null;
        min_epitope_contacts?: number | null;
        max_epitope_contacts?: number | null;
        avg_target_distance?: number | null;
        min_target_distance?: number | null;
        max_target_distance?: number | null;
        avg_epitope_distance?: number | null;
        min_epitope_distance?: number | null;
        max_epitope_distance?: number | null;
        avg_cdr_h1_length?: number | null;
        avg_cdr_h2_length?: number | null;
        avg_cdr_h3_length?: number | null;
        representative?: {
            id: string;
            name: string;
            pdb_path: string | null;
            plddt_overall: number | null;
            epitope_contact_count: number | null;
            epitope_min_distance: number | null;
            target_contact_count?: number | null;
            target_min_distance?: number | null;
            rfa_hotspot_covered_count?: number | null;
        } | null;
    }>;
}
