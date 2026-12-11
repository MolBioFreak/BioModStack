import type { OntSignalComparisonCompatibility, OntSignalComparisonProfileId, OntSignalComparisonSimulationSettings, OntSignalJobState, OntSignalRenderParams, OntSignalViewMode, OntSignalViewerIgvUpdateState, OntSignalWorkbenchCapabilities } from './ontSignalTypes';

export interface OntSignalComparisonProfileFixed {
    molecule_type: 'dna' | 'rna';
    flow_cell_generation: string;
    device_class: 'MinION' | 'PromethION';
    pore_model_identity: string;
    kmer_length: number;
    digitisation: number;
    sample_rate: number;
    translocation_speed: number;
    range: number;
    offset_mean: number;
    offset_standard_deviation: number;
    median_before_mean: number;
    median_before_standard_deviation: number;
    dwell_mean: number;
    dwell_standard_deviation: number;
    model_quality_warning: string | null;
    compatibility_floor: Exclude<OntSignalComparisonCompatibility, 'legacy_unknown' | 'incompatible'>;
}

export interface OntSignalComparisonWorkflowFixed {
    simulation_mode: 'ideal'; full_contigs: true; amplitude_noise_factor: 0; dwell_noise: 0;
    prefix: false; input_sequence_count: 1; simulated_signal_record_count: 1;
    signal_units: 'pA'; real_read_count: 1; reference_hypothesis_count: 1;
    sequence_basis: 'managed_reference'; threads: 1; batch_size: 1;
}

export interface OntSignalComparisonCompatibilityEvidence {
    mapping_profile_molecule_type: string | null; mapping_profile_basecall_model_id: string | null;
    mapping_profile_kmer_length: number | null; move_source_molecule_type: string | null;
    move_source_basecall_model_id: string | null; move_source_runtime_authority: string | null;
    raw_sample_rate: string | number | null; raw_digitisation: string | number | null;
    raw_range: string | number | null; run_flow_cell_generation: string | null; run_device_class: string | null;
}

export interface OntSignalComparisonCompatibilityReceipt {
    disposition: OntSignalComparisonCompatibility; evidence: OntSignalComparisonCompatibilityEvidence;
    missing_authorities: string[]; mismatches: string[];
}

export interface OntSignalComparisonEffectiveSettings {
    schema: 'bms.ont-squigulator-ideal-comparison-effective.v1';
    operator_owned: OntSignalComparisonSimulationSettings & OntSignalComparisonRenderParams;
    profile_id: OntSignalComparisonProfileId;
    profile: OntSignalComparisonProfileFixed;
    workflow_fixed: OntSignalComparisonWorkflowFixed;
    compatibility_floor: Exclude<OntSignalComparisonCompatibility, 'legacy_unknown' | 'incompatible'>;
    warnings: string[];
    upstream: { name: string; version: string; commit: string; release_source_asset: string; release_source_asset_sha256: string };
    compatibility_disposition: OntSignalComparisonCompatibility;
    compatibility_evidence: OntSignalComparisonCompatibilityReceipt;
}

export type OntSignalComparisonPointSize = 0.5 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10;

export interface OntSignalComparisonRenderParams {
    scale: 'none' | 'medmad' | 'znorm';
    point_size: OntSignalComparisonPointSize;
    fixed_width: boolean;
    base_width: number;
    base_limit: number;
    signal_sample_limit: number;
    show_samples: boolean;
    show_base_colours: boolean;
    remove_signal_outliers: boolean;
}

export interface OntSignalComparisonRequest {
    viewer_session_id: string;
    expected_viewer_revision: number;
    mapping_artifact_id: string;
    selected_read_id: string;
    reference_contig: string;
    reference_start: number;
    reference_end: number;
    simulation_settings: OntSignalComparisonSimulationSettings;
    render_params: OntSignalComparisonRenderParams;
}

export interface OntSignalComparisonCreateRequest extends OntSignalComparisonRequest { preview_digest: string }

export interface OntSignalComparisonPreview {
    viewer_session_id: string;
    viewer_session_revision: number;
    run_id: string;
    observed_generation: number;
    raw_representation_id: string;
    raw_manifest_sha256: string;
    mapping_artifact_id: string;
    mapping_artifact_sha256: string;
    mapping_job_id: string;
    mapping_profile_id: string;
    reference_revision_id: string;
    reference_artifact_id: string;
    reference_fasta_sha256: string;
    reference_topology: string;
    coordinate_contract: string;
    selected_read_id: string;
    selected_read_span: { contig: string; start: number; end: number; strand: 'forward' | 'reverse' | '+' | '-' };
    simulation_orientation: 'forward' | 'reverse';
    derived_window: { contig: string; start: number; end: number };
    compatibility_disposition: OntSignalComparisonCompatibility;
    warnings: string[];
    effective_request: {
        authority: {
            viewer_session_id: string; viewer_session_revision: number; run_id: string; observed_generation: number;
            raw_representation_id: string; raw_manifest_sha256: string; mapping_artifact_id: string;
            mapping_artifact_sha256: string; mapping_job_id: string; mapping_profile_id: string;
            move_source_id: string; move_source_artifact_sha256: string; reference_revision_id: string;
            reference_artifact_id: string; reference_fasta_sha256: string; reference_topology: string;
            coordinate_contract: string; selected_read_id: string;
            selected_read_span: OntSignalComparisonPreview['selected_read_span'];
            simulation_orientation: 'forward' | 'reverse'; derived_window: { contig: string; start: number; end: number };
        };
        effective_settings: OntSignalComparisonEffectiveSettings;
        reference_interval: { contig: string; start: number; end: number };
    };
    preview_digest: string;
}

export interface OntSignalComparisonRawParentIdentity {
    sha256: string;
    index_sha256: string;
}

export interface OntSignalComparisonParentIdentities {
    reference_fasta_sha256: string;
    mapping_sha256: string;
    mapping_index_sha256: string;
    real_blow5: {
        routing_sha256: string | null;
        blow5: OntSignalComparisonRawParentIdentity[];
    };
    real_moves_sha256: string;
    raw_manifest_sha256: string;
    run_id: string;
    observed_generation: number;
    selected_read_id: string;
}

export interface OntSignalComparisonReceiptAuthority {
    schema: string | null;
    content_sha256: string;
}

export interface OntSignalComparisonArtifact {
    artifact_id: string;
    kind: 'simulation_input_fasta' | 'simulation_coordinate_map' | 'simulated_blow5'
        | 'simulated_blow5_index' | 'simulated_read_fasta' | 'simulated_read_id_map'
        | 'simulated_source_paf' | 'simulated_normalized_paf' | 'simulated_source_sam'
        | 'simulated_normalized_sam' | 'comparison_html' | 'comparison_manifest';
    authority_class: 'simulated_derived' | 'comparison_derived';
    sha256: string;
    size_bytes: number;
    media_type: string;
    parent_identities: OntSignalComparisonParentIdentities;
    squigulator_runtime_identity: OntSignalComparisonRuntimeIdentity | null;
    squigualiser_runtime_identity: OntSignalComparisonRuntimeIdentity | null;
    validation_receipt: OntSignalComparisonReceiptAuthority;
    created_at: string;
}

export interface OntSignalComparisonRuntimeIdentity {
    stage: 'squigulator_producer' | 'squigualiser_comparison_renderer';
    image: string; image_digest: string; policy_sha256: string; wrapper_sha256: string;
}

export interface OntSignalComparisonExecutionReceipt {
    argv_sha256: string; returncode: 0; stdout_sha256: string; stdout_size_bytes: number;
    stderr_sha256: string; stderr_size_bytes: number; stderr_tail: string;
    container_name_sha256: string; runtime_identity: OntSignalComparisonRuntimeIdentity;
}

export interface OntSignalComparisonStageReceipts {
    squigulator_producer?: OntSignalComparisonExecutionReceipt | null;
    squigualiser_comparison_renderer?: OntSignalComparisonExecutionReceipt | null;
    lease_recoveries?: Array<{ recovered_at: string; expired_attempt: number; max_attempts: number }> | null;
}

export interface OntSignalComparisonManifestArtifact {
    kind: OntSignalComparisonArtifact['kind'];
    media_type: string;
    sha256: string;
    size_bytes: number;
    validation_receipt: OntSignalComparisonReceiptAuthority;
}

export interface OntSignalComparisonRuntimeIdentities {
    squigulator_producer?: OntSignalComparisonRuntimeIdentity;
    squigualiser_comparison_renderer?: OntSignalComparisonRuntimeIdentity;
}

export interface OntSignalComparisonMetrics {
    aligned_events: number;
    pearson_r: number | null;
    spearman_r: number | null;
    rmse_pa: number | null;
    mad_pa: number | null;
    mean_offset_pa: number | null;
    scale_mode?: string | null;
    strand?: string | null;
}

export interface OntSignalComparisonOutputManifest {
    schema?: 'bms.ont-signal-comparison-manifest.v1' | null;
    parents?: OntSignalComparisonParentIdentities | null;
    runtime_identities?: OntSignalComparisonRuntimeIdentities | null;
    stage_receipts?: OntSignalComparisonStageReceipts | null;
    artifacts?: OntSignalComparisonManifestArtifact[] | null;
    producer?: OntSignalComparisonReceiptAuthority | null;
    renderer?: OntSignalComparisonReceiptAuthority | null;
    comparison_metrics?: OntSignalComparisonMetrics | null;
}

export interface OntSignalComparisonResourceSnapshot {
    parents?: OntSignalComparisonParentIdentities | null;
}

export interface OntSignalComparisonReview {
    review_id: string;
    comparison_job_id: string;
    predecessor_review_id: string | null;
    review_question: string;
    required_outcome: 'approve' | 'reject' | 'record_only';
    note: string;
    reviewed_start: number;
    reviewed_end: number;
    comparison_html_artifact_id: string;
    comparison_html_sha256: string;
    comparison_request_fingerprint: string;
    reviewer_identity: string;
    created_at: string;
}

export interface OntSignalComparisonJob {
    comparison_job_id: string;
    predecessor_job_id: string | null;
    attempt_number: number;
    viewer_session_id: string;
    viewer_session_revision: number;
    run_id: string;
    observed_generation: number;
    raw_representation_id: string;
    mapping_artifact_id: string;
    reference_revision_id: string;
    selected_read_id: string;
    reference_contig: string;
    reference_start: number;
    reference_end: number;
    simulation_orientation: 'forward' | 'reverse';
    simulation_settings: OntSignalComparisonEffectiveSettings;
    sequence_basis: 'managed_reference';
    generated_read_id: string | null;
    render_params: OntSignalComparisonRenderParams;
    preview_digest: string;
    request_fingerprint: string;
    state: OntSignalJobState;
    reason_code: string;
    resource_snapshot: OntSignalComparisonResourceSnapshot;
    stage_receipts: OntSignalComparisonStageReceipts;
    output_manifest: OntSignalComparisonOutputManifest;
    comparison_metrics?: OntSignalComparisonMetrics | null;
    failure_code: string | null;
    failure_message: string | null;
    artifacts: OntSignalComparisonArtifact[];
    created_at: string;
    updated_at: string;
    completed_at: string | null;
}

export interface OntSignalComparisonViewerSettings {
    simulation_settings: OntSignalComparisonSimulationSettings;
    render_params: OntSignalComparisonRenderParams;
}

export interface OntSignalViewerSignalUpdateState {
    mode: OntSignalViewMode | 'raw_waveform' | 'ideal_comparison';
    render_params: OntSignalRenderParams;
    view_job_id: string | null;
    read_mapping_job_id: string | null;
    reference_mapping_job_id: string | null;
    comparison_job_id?: string | null;
    comparison_preview_digest?: string | null;
    comparison_settings?: OntSignalComparisonViewerSettings | null;
    comparison_review_id?: string | null;
}

export interface OntSignalViewerIgvState extends Partial<OntSignalViewerIgvUpdateState> {
    alignment_job_id?: string | null;
    alignment_session_id?: string | null;
    reference_revision_id?: string | null;
    locus?: string | null;
}

export interface OntSignalViewerSignalState extends Partial<OntSignalViewerSignalUpdateState> {
    selected_read_id?: string | null;
    capabilities?: OntSignalWorkbenchCapabilities['modes'];
}

export interface OntSignalViewerSession {
    viewer_session_id: string;
    dataset_id: string;
    run_id: string;
    observed_generation: number;
    alignment_job_id: string | null;
    alignment_session_id: string | null;
    reference_revision_id: string | null;
    raw_representation_id: string | null;
    move_source_id: string | null;
    mapping_profile_id: string | null;
    contig: string | null;
    locus_start: number | null;
    locus_end: number | null;
    selected_read_id: string | null;
    igv_state: OntSignalViewerIgvState;
    signal_state: OntSignalViewerSignalState;
    revision: number;
    created_at: string;
    updated_at: string;
    reopen_url: string;
}

export interface OntSignalViewerSessionCreate {
    dataset_id: string;
    run_id: string;
    observed_generation: number;
    alignment_job_id: string | null;
    alignment_session_id: string | null;
    reference_revision_id: string | null;
    contig: string | null;
    locus_start: number | null;
    locus_end: number | null;
    selected_read_id: string | null;
    igv_state: OntSignalViewerIgvUpdateState;
    signal_state: OntSignalViewerSignalUpdateState;
}

export interface OntSignalViewerSessionUpdate {
    expected_revision: number;
    contig: string | null;
    locus_start: number | null;
    locus_end: number | null;
    selected_read_id: string | null;
    igv_state: OntSignalViewerIgvUpdateState;
    signal_state: OntSignalViewerSignalUpdateState;
}
