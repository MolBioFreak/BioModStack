export type OntSignalCapabilityState = 'ready' | 'preparable' | 'unavailable' | 'independent';

export type OntSignalMappingMode = 'signal_to_read' | 'signal_to_reference';

export type OntSignalViewMode = 'read' | 'reference' | 'pileup';

export type OntSignalJobState = 'requested' | 'running' | 'ready' | 'failed' | 'cancelled' | string;

export interface OntSignalCapabilityMode {
    state: OntSignalCapabilityState;
    reason_code: string;
}

export interface OntSignalWorkbenchCapabilities {
    run_id: string;
    observed_generation: number;
    resolved: {
        raw_representation_id: string | null;
        move_source_id: string | null;
        mapping_profile_id: string | null;
        calibration_job_id: string | null;
        calibration_artifact_id: string | null;
        signal_to_read_mapping_job_id: string | null;
        signal_to_reference_mapping_job_id: string | null;
    };
    modes: Record<'igv' | 'raw_waveform' | 'signal_to_read' | 'signal_to_reference' | 'signal_pileup', OntSignalCapabilityMode>;
}

export interface OntSignalCapabilityAuthority {
    alignment_job_id: string;
    alignment_session_id: string;
    reference_revision_id: string;
}

export interface OntExternalMoveBamCandidate {
    candidate_id: string;
    display_name: string;
    size_bytes: number;
    modified_at_ns: number;
}

export interface OntMoveTableSource {
    move_source_id: string;
    attempt_number: number;
    predecessor_move_source_id: string | null;
    run_id: string;
    observed_generation: number;
    raw_representation_id: string;
    artifact_id: string;
    artifact_sha256: string;
    artifact_size_bytes: number;
    bam_header_sha256: string | null;
    record_count: number | null;
    unique_read_count: number | null;
    tag_counts: { mv: number | null; ts: number | null; ns: number | null };
    basecall_model_id: string | null;
    molecule_type: 'dna' | 'rna';
    source_job_id: string | null;
    external_registration_receipt_id: string | null;
    source_runtime_identity: Record<string, unknown>;
    read_inventory_sha256: string | null;
    state: OntSignalJobState;
    reason_code: string;
    validation_receipt: Record<string, unknown>;
    created_at: string;
    validated_at: string | null;
}

export interface OntSignalCalibrationArtifact {
    calibration_artifact_id: string;
    raw_representation_id: string;
    move_source_id: string;
    basecall_model_id: string;
    sample_selection: { method: string; requested_count: number; selected_count: number; intersection_count: number; read_ids: string[]; selection_sha256: string };
    recommended_kmer_length: number;
    recommended_signal_move_offset: number;
    score_evidence: Array<Record<string, unknown>>;
    runtime_identity: Record<string, unknown>;
    parent_sha256s: Record<string, unknown>;
    artifact_sha256: string;
    created_at: string;
}

export interface OntSignalCalibrationJob {
    calibration_job_id: string;
    run_id: string;
    observed_generation: number;
    raw_representation_id: string;
    move_source_id: string;
    sample_count: number;
    request_fingerprint: string;
    state: OntSignalJobState;
    reason_code: string;
    attempt: number;
    resource_snapshot: Record<string, unknown>;
    stage_receipts: Record<string, unknown>;
    failure_code: string | null;
    failure_message: string | null;
    artifact: OntSignalCalibrationArtifact | null;
    created_at: string;
    updated_at: string;
    completed_at: string | null;
}

export interface OntSignalMappingProfile {
    mapping_profile_id: string;
    name: string;
    molecule_type: 'dna' | 'rna';
    basecall_model_id: string;
    kmer_length: number;
    signal_move_offset: number;
    base_shift_value: number;
    parameter_source: 'approved_calibration';
    calibration_artifact_id: string;
    primary_alignment_policy: 'primary_only';
    minimum_mapq: 0;
    include_supplementary: false;
    read_set_selection: 'immutable_full_set';
    approval_receipt: Record<string, unknown>;
    approved_at: string;
    approved_by: string | null;
}

export interface OntSignalMappingArtifact {
    mapping_artifact_id: string;
    mapping_job_id: string;
    kind: 'reform_paf' | 'realign_paf';
    sha256: string;
    size_bytes: number;
    media_type: string;
    parent_identities: Record<string, unknown>;
    runtime_identity: Record<string, unknown>;
    validation_receipt: Record<string, unknown>;
    created_at: string;
}

export interface OntSignalMappingJob {
    mapping_job_id: string;
    mode: OntSignalMappingMode;
    run_id: string;
    observed_generation: number;
    raw_representation_id: string;
    move_source_id: string;
    mapping_profile_id: string;
    reference_revision_id: string | null;
    alignment_job_id: string | null;
    alignment_session_id: string | null;
    parent_mapping_job_id: string | null;
    request_fingerprint: string;
    state: OntSignalJobState;
    reason_code: string;
    attempt: number;
    resource_snapshot: Record<string, unknown>;
    stage_receipts: Record<string, unknown>;
    failure_code: string | null;
    failure_message: string | null;
    artifacts: OntSignalMappingArtifact[];
    created_at: string;
    updated_at: string;
    completed_at: string | null;
}

export interface OntSignalViewArtifact {
    artifact_id: string;
    sha256: string;
    size_bytes: number;
    media_type: string;
    url?: string | null;
}

export interface OntSignalViewJob {
    view_job_id: string;
    mapping_artifact_id: string;
    mode: OntSignalViewMode;
    read_id: string | null;
    reference_region: { contig: string; start: number; end: number } | null;
    render_params: OntSignalRenderParamsResponse;
    request_fingerprint: string;
    state: OntSignalJobState;
    reason_code: string;
    output_manifest: {
        schema?: string | null;
        artifacts: OntSignalViewArtifact[];
        command?: Record<string, unknown> | null;
        network?: string | null;
    };
    render_receipt: Record<string, unknown>;
    failure_code: string | null;
    failure_message: string | null;
    created_at: string;
    updated_at: string;
    completed_at: string | null;
}

export interface OntSignalRenderParams {
    strand: 'forward' | 'reverse';
    signal_units: 'pA' | 'raw_adc';
    scale: 'none' | 'medmad' | 'znorm' | 'scaledpA';
    base_shift_source: 'profile' | 'explicit';
    base_shift_value: number;
    fixed_width: boolean;
    base_width: number;
    point_size: number;
    base_limit: number;
    signal_sample_limit: number;
    pileup_read_limit: number;
    loose_bound: boolean;
    show_samples: boolean;
    show_base_colours: boolean;
    remove_signal_outliers: boolean;
    managed_bed_artifact_id: string | null;
}

export interface OntSignalRenderParamsResponse extends OntSignalRenderParams {
    managed_bed_source_job_id?: string | null;
    managed_bed_sha256?: string | null;
    managed_bed_size_bytes?: number | null;
}

export type OntSignalViewerAlignmentDisplayMode = 'EXPANDED' | 'SQUISHED' | 'FULL';

export type OntSignalViewerAlignmentColorBy = 'none' | 'strand' | 'firstOfPairStrand' | 'pairOrientation' | 'tlen' | 'unexpectedPair' | 'basemod' | 'basemod2';

export type OntSignalViewerAlignmentGroupBy = 'none' | 'strand' | 'firstOfPairStrand' | 'pairOrientation' | 'mateChr' | 'chimeric' | 'supplementary' | 'readOrder';

export interface OntSignalViewerIgvUpdateState {
    alignment_display_mode: OntSignalViewerAlignmentDisplayMode;
    alignment_color_by: OntSignalViewerAlignmentColorBy;
    alignment_group_by: OntSignalViewerAlignmentGroupBy;
    reads_track_loaded: boolean;
}

export type OntSignalComparisonProfileId = 'dna-r9-min' | 'dna-r9-prom' | 'rna-r9-min' | 'rna-r9-prom' | 'dna-r10-min' | 'dna-r10-prom' | 'rna004-min' | 'rna004-prom';

export type OntSignalComparisonCompatibility = 'matched_profile' | 'approximate_profile' | 'legacy_unknown' | 'incompatible';

export interface OntSignalComparisonSimulationSettings {
    profile_id: OntSignalComparisonProfileId;
    seed: number;
}
