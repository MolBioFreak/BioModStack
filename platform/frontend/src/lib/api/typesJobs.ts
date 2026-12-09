import type { ExecutionPolicy } from '../executionPolicy';
import type { StructureSourceSelection } from './typesProteins';

export interface CandidateResultSummary {
    stage_id: string | null;
    state: string;
    partial: boolean;
    requested_count: number | null;
    generated_count: number | null;
    rejected_count: number | null;
    failed_count: number | null;
    unevaluable_count: number | null;
    expected_publication_count: number | null;
    persisted_count: number | null;
    dispositions?: Array<{ candidate_id: string; disposition: 'selected' | 'rejected' | 'failed' | 'unevaluable'; criterion: string | null; reason_code: string | null }> | null;
    reason: { code: string; message: string } | null;
}

export interface NativeGenerationSettingsInventory {
    model_id: string;
    mode?: string;
    modes?: string[];
    contract?: string;
    request_field?: string;
    request_key?: string;
    parameter_schema?: import('../bioxpClient').BioXpOperatorJsonSchema;
    schema?: import('../bioxpClient').BioXpOperatorJsonSchema;
    limitations?: string[];
    native_profile_defaults?: Record<string, unknown>;
    native_sources_schema?: import('../bioxpClient').BioXpOperatorJsonSchema;
}

export interface Job {
    sequence_design?: import('../generalSequenceDesign').GeneralSequenceEnvelope | null;
    source_structure?: StructureSourceSelection | null;
    binder_round?: import('../binderRound').BinderRoundRequest | null;
    execution_plan_approval?: string | null;
    execution_policy?: ExecutionPolicy;
    result_summary?: CandidateResultSummary;
    fampnn_analysis_overrides?: import('../../components/FampnnAnalysisControls').FampnnAnalysisOverrides;
    id: string;
    name: string;
    status: 'queued' | 'running' | 'paused' | 'completed' | 'awaiting_input' | 'failed' | 'cancelled';
    model_id: string;
    mode: string;
    params: Record<string, UntypedApiValue>;
    launch_context_id?: string | null;
    created_at: string;
    design_count: number;
    requested_design_count?: number | null;
    output_dir: string | null;
    error_message?: string | null;
    // Batch grouping for job sets
    batch_id?: string | null;
    batch_name?: string | null;
    // Parent-child relationship for exploration mode
    parent_job_id?: string | null;
    child_stage?: string | null;
    lineage_root_job_id?: string | null;
    stage_family?: string | null;
    stage_mode?: string | null;
    source_stage_job_id?: string | null;
    source_stage_family?: string | null;
    source_stage_mode?: string | null;
    source_selection_manifest_path?: string | null;
    source_selection_count?: number | null;
    selected_input_artifact_class?: string | null;
    selected_input_schema_version?: number | null;
    selection_source_type?: string | null;
    selection_source_job_id?: string | null;
    selection_dataset_name?: string | null;
    selected_loop_scope?: Record<string, unknown> | null;
    provenance?: Record<string, unknown> | null;
    saved_selection_sets?: SavedReviewFilterSet[] | null;
    // GPU and timing info
    pinned_gpu?: number | null;  // User-specified GPU pin
    assigned_gpu?: number | null;
    execution_target_id?: string | null;
    execution_source_revision?: string | null;
    execution_source_tree?: string | null;
    execution_bundle_sha256?: string | null;
    remote_attempt_id?: string | null;
    remote_state?: string | null;
    remote_results_received?: boolean | null;
    started_at?: string | null;
    completed_at?: string | null;
    vram_estimate_mb?: number | null;
    execution_stages?: ExecutionStage[];
    // Stage tracking for multi-stage pipelines
    current_stage?: string | null;
    completed_stages?: string[] | null;
    all_stages?: string[] | null;
    stage_outputs?: Record<string, string[]> | null;
    files?: unknown;
    results?: unknown;
    awaiting_input?: boolean | null;
    awaiting_stage?: string | null;
    awaiting_payload?: Record<string, UntypedApiValue> | null;
    decision_history?: Array<Record<string, UntypedApiValue>> | null;
    native_result_count?: number;
    conformational_mapping_request_id?: string | null;
    selected_cdr_loops?: string[] | null;
}

export interface JobLogs {
    job_id: string;
    job_name: string;
    status: string;
    command_log: string | null;
    command_err: string | null;
    nextflow_log: string | null;
    exit_code: number | null;
    parsed_error: string | null;
    nextflow_log_source?: 'job_output' | 'legacy_global' | 'remote_pending' | 'remote_returned' | 'remote_diagnostics' | 'remote_live' | null;
    remote_result_identity?: { attempt_id: string; generation: number; result_manifest_sha256: string; kind: 'current' | 'diagnostics' };
    remote_read_error?: string;
}

export interface ExecutionPlacement {
    execution_target_id?: string | null;
    execution_policy?: ExecutionPolicy;
}

export interface SavedReviewFilterSet {
    id: string;
    name: string;
    created_at: string;
    visible_count?: number | null;
    source_total_count?: number | null;
    design_ids?: string[];
    filter_state: Record<string, unknown>;
}

export interface SaveReviewFilterSetRequest {
    name?: string;
    visible_count?: number | null;
    source_total_count?: number | null;
    design_ids?: string[];
    filter_state: Record<string, unknown>;
}

export interface SaveReviewFilterSetResponse {
    message: string;
    filter_set: SavedReviewFilterSet;
    filter_sets: SavedReviewFilterSet[];
}

export interface DeleteReviewFilterSetResponse {
    message: string;
    filter_sets: SavedReviewFilterSet[];
}

export interface MsaCacheEntry {
    name: string;
    profile: string;
    path: string;
    size_bytes: number;
    modified_at: string;
    depth: number | null;
    canonical: boolean;
}

export interface MsaCacheInfo {
    sequence_hash: string;
    cache_dir: string;
    canonical_exists: boolean;
    canonical_path: string | null;
    cache_entries: number;
    best_depth: number | null;
    entries: MsaCacheEntry[];
}

export interface ExecutionStage {
    id: string;
    label: string;
    state: 'planned' | 'running' | 'completed' | 'awaiting_input' | 'failed' | 'cancelled' | 'unknown' | 'not_requested' | 'skipped';
    source: 'plan' | 'recorded' | 'model';
}

export interface ComponentCheckpointDecision {
    checkpoint_id: string;
    checkpoint_sha256: string;
    checkpoint_decision: { selected_artifacts: string[] };
    execution_target_id?: string | null;
    execution_policy?: import('../executionPolicy').ExecutionPolicy;
    launch_context_id?: string | null;
}

export interface ModelWorkflowIntegration {
    default_enabled: boolean;
    enabled_summary: string;
}

export interface ModelIntegrationConfig {
    model_id: string;
    model_name: string;
    model_version: string;
    stage_parameter: string;
    operator_label: string;
    checkpoint_label: string | null;
    model_summary: string;
    semantic_roles: string[];
    workflows: Record<string, ModelWorkflowIntegration>;
}

export interface QueuedJob {
    id: string;
    name: string;
    model_id: string;
    mode: string;
    queue_status: 'queued' | 'preparing' | 'running' | 'cancelling' | 'paused' | 'pending_msa' | 'awaiting_input' | 'completed';
    status?: Job['status'];
    awaiting_input?: boolean | null;
    awaiting_stage?: string | null;
    awaiting_payload?: Record<string, UntypedApiValue> | null;
    error_message?: string | null;
    paused: boolean;
    pinned_gpu: number | null;
    assigned_gpu: number | null;
    assigned_gpus?: number[] | null;
    requested_gpu_count?: number | null;
    display_gpu_ids: number[] | null;
    execution_target_id?: string | null;
    remote_state?: string | null;
    remote_waiting_reason?: string | null;
    remote_results_received?: boolean | null;
    provenance?: Record<string, unknown> | null;
    priority: number;
    vram_estimate_mb: number | null;
    live_vram_mb: number | null;
    sequence_length: number | null;
    batch_id: string | null;
    batch_name: string | null;
    retry_count: number;
    max_retries: number;
    created_at: string;
    started_at: string | null;
    current_stage: string | null;  // Current workflow step (e.g., 'rfantibody', 'fampnn', 'boltz2')
    stage_progress: string | null;  // Granular progress (e.g., '5/30', 'step 500/1000')
    scheduler_required_mb: number | null;
    scheduler_candidate_gpus: number[] | null;
    scheduler_ready: boolean | null;
    scheduler_blockers: string[] | null;
}

export interface QueueStats {
    queued: number;
    running: number;
    paused: number;
    total: number;
}

export interface RemoteDiagnosticsRecord {
    state: 'returning' | 'returned' | 'failed';
    identity: {
        schema: 'bms.remote-result-pull.v1';
        attempt_id: string;
        execution_target_id: string;
        source_revision: string;
        source_tree: string;
        execution_envelope_sha256: string;
    };
    result_manifest_sha256: string;
    error: string | null;
    output_dir: string | null; // Controller-local path, never a browser URL.
}

export interface ForceRunResponse {
    success: boolean;
    message: string;
    job_id: string;
    gpu_id: number;
}

export interface ConcurrencyLimitsResponse {
    concurrency_limits: Record<string, number | null>;
    description: string;
}
