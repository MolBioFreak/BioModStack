import { api } from './http';
import type { CandidateRef } from '../binderSelectedRound';
import { mountedApplicationBase, mountedApplicationPath, sourceResultReturn } from '../sourceResultReturn';
import { resolveApiResourceUrl } from '../../runtime/tailnetEnvironment';

export type PopulationSamplingBasis =
    | 'independent'
    | 'paired'
    | 'nested'
    | 'time_series'
    | 'weighted'
    | 'unknown';

export type PopulationEventMode = 'exclusive' | 'binary' | 'overlapping';

export type PopulationOverlapPolicy = 'ambiguous' | 'explicit_precedence' | 'reject';

export type PopulationObservableKind =
    | 'geometry'
    | 'stored_field'
    | 'categorical'
    | 'cluster_assignment';

export type PopulationGeometryMetric =
    | 'distance'
    | 'angle'
    | 'dihedral'
    | 'rmsd'
    | 'contact_count'
    | 'contact_fraction'
    | 'contact_event';

export type PopulationWrapInterval = '(-180,180]' | '[0,360)';

export type PopulationPbcPolicy = 'none' | 'min_image' | 'orthorhombic' | 'triclinic' | 'required';

export type PopulationFitMode = 'kabsch' | 'none';

export interface PopulationSiteSpec {
    chain?: string;
    residue?: number | string;
    resseq?: number;
    resname?: string;
    insertion_code?: string;
    atom?: string;
    atom_name?: string;
    label?: string;
    [key: string]: unknown;
}

export interface PopulationReferenceSource {
    kind?: string;
    job_id?: string;
    design_id?: string;
    artifact_id?: string;
    request_id?: string;
    candidate_id?: string;
    source_id?: string;
    path?: string;
    sha256?: string;
    label?: string;
    role?: string;
    revision?: string;
    model_number?: number;
    candidate_ref?: CandidateRef | Record<string, unknown>;
    unavailable?: boolean;
    unavailable_reason?: string;
    reference_digest?: string;
    [key: string]: unknown;
}

export interface PopulationObservableSpec {
    kind: PopulationObservableKind;
    metric?: PopulationGeometryMetric | null;
    field?: string | null;
    unit?: string | null;
    source_unit?: string | null;
    periodic?: boolean;
    wrap_interval?: PopulationWrapInterval | null;
    pbc_policy?: PopulationPbcPolicy;
    model_scope?: 'single_model' | 'all_models';
    model_number?: number | null;
    mapping_revision?: string;
    altloc_rule?: string;
    alignment_mode?: string;
    chain_mapping?: Record<string, string>;
    sites?: PopulationSiteSpec[];
    fit_mode?: PopulationFitMode;
    fit_selection?: Record<string, unknown> | string | null;
    measure_selection?: Record<string, unknown> | string | null;
    cutoff_angstrom?: number;
    min_seq_sep?: number;
    granularity?: 'residue' | 'atom';
    strict_cutoff?: boolean;
    selection_a?: Record<string, unknown> | string | null;
    selection_b?: Record<string, unknown> | string | null;
    cluster_fit_id?: string | null;
    cluster_mapping?: Record<string, string> | null;
    [key: string]: unknown;
}

export interface PopulationStateRule {
    label: string;
    rule_id?: string;
    kind?: 'interval' | 'periodic_interval' | 'equals' | 'in_set' | 'boolean';
    lower?: number | null;
    upper?: number | null;
    lower_inclusive?: boolean;
    upper_inclusive?: boolean;
    unit?: string | null;
    values?: Array<string | number | boolean>;
    equals?: string | number | boolean;
    priority?: number | null;
}

export interface PopulationDefinitionSpec {
    schema_version?: string;
    name?: string;
    event_mode: PopulationEventMode;
    observable: PopulationObservableSpec;
    state_rules: PopulationStateRule[];
    other_label?: string;
    unknown_label?: string;
    unknown_labels?: string[];
    overlap_policy?: PopulationOverlapPolicy;
    precedence_order?: string[];
    pbc_policy?: PopulationPbcPolicy;
    reference_source?: PopulationReferenceSource | null;
    categories?: string[];
    target_state?: string | null;
    definition_revision?: string;
    definition_digest?: string;
    measurement_digest?: string;
    semantic_digest?: string;
    rule_conflicts?: Array<Record<string, unknown>>;
    has_ambiguity?: boolean;
    [key: string]: unknown;
}

export interface PopulationSourceInput {
    source_kind?: string;
    source_id?: string;
    job_id?: string;
    design_id?: string;
    published_ref?: string | Record<string, unknown>;
    revision?: string;
    group?: string;
    label?: string;
    role?: string;
    sampling_basis?: PopulationSamplingBasis | string;
    reference_ref?: string;
    weight_ref?: string;
    pairing_ref?: string;
    membership_ref?: string;
    units?: string;
    pbc_policy?: string;
    model_number?: number;
    candidate_ref?: CandidateRef | Record<string, unknown>;
    conditions?: Record<string, unknown>;
    mapping?: Record<string, unknown>;
    time_scope?: Record<string, unknown>;
    [key: string]: unknown;
}

export interface PopulationContrastRequest {
    left: string;
    right: string;
    label?: string;
    state?: string;
}

export interface PopulationAnalysisRequest {
    sources?: PopulationSourceInput[];
    selection?: Record<string, unknown>;
    measure?: Record<string, unknown>;
    definition?: PopulationDefinitionSpec | Record<string, unknown>;
    estimate?: Record<string, unknown>;
    interval?: Record<string, unknown>;
    contrasts?: PopulationContrastRequest[];
    options?: Record<string, unknown>;
    observations?: Record<string, unknown> | null;
    force_refresh?: boolean;
    idempotency_key?: string | null;
}

export interface PopulationInterval {
    low: number | null;
    high: number | null;
    coverage?: number | null;
    alpha?: number | null;
    method?: string | null;
    independent_unit?: string | null;
    unit_count?: number | null;
    unavailable_reason?: string | null;
    marginal?: boolean;
}

export interface PopulationReconciliation {
    requested_count?: number | null;
    returned_count?: number | null;
    selected_unique_count?: number | null;
    eligible_count?: number | null;
    excluded_count?: number | null;
    excluded_by_reason?: Record<string, number>;
    excluded_duration?: number | null;
    covered_time?: number | null;
    time_unit?: string | null;
}

export interface PopulationStateTimeSeries {
    visit_count?: number | null;
    transition_count?: number | null;
    covered_time?: number | null;
    positive_duration?: number | null;
    replica_count?: number | null;
    valid_replica_count?: number | null;
    equal_replica_fraction?: number | null;
    pooled_time_fraction?: number | null;
    replica_fraction_sd?: number | null;
    replica_fraction_min?: number | null;
    replica_fraction_max?: number | null;
    is_regularly_spaced?: boolean;
    is_constant_trace?: boolean;
    ess_applicable?: boolean;
    temporal_ess?: number | null;
    ess_unavailable_reason?: string | null;
    per_replica?: Array<Record<string, unknown>>;
}

export interface PopulationStateEstimate {
    state: string;
    positive_count?: number | null;
    negative_count?: number | null;
    eligible_count?: number | null;
    excluded_count?: number | null;
    numerator_mass?: number | null;
    denominator_mass?: number | null;
    fraction: number | null;
    frame_fraction?: number | null;
    time_fraction?: number | null;
    equal_replica_fraction?: number | null;
    pooled_time_fraction?: number | null;
    unavailable_reason?: string | null;
    interval?: PopulationInterval | null;
    time_series?: PopulationStateTimeSeries | null;
}

export interface PopulationGroupResult {
    group: string;
    reconciliation?: PopulationReconciliation;
    support?: {
        independent_unit?: string | null;
        independent_unit_count?: number | null;
        replica_count?: number | null;
        covered_time?: number | null;
        excluded_duration?: number | null;
        time_unit?: string | null;
        [key: string]: unknown;
    };
    weighting?: {
        source?: string | null;
        normalization?: string | null;
        concentration_count?: number | null;
        total_weight?: number | null;
        evaluable_weight?: number | null;
        unavailable_reason?: string | null;
    } | null;
    states: PopulationStateEstimate[];
    raw_composition?: Record<string, unknown> | null;
    per_unit_evidence?: Array<Record<string, unknown>>;
}

export interface PopulationContrastResult {
    label?: string | null;
    state?: string | null;
    left_group: string;
    right_group: string;
    direction?: string;
    left_fraction?: number | null;
    right_fraction?: number | null;
    difference: number | null;
    unavailable_reason?: string | null;
    interval?: PopulationInterval | null;
}

export interface PopulationSourceFreshnessEntry {
    source_kind: string;
    source_id: string;
    group?: string | null;
    role?: string | null;
    label?: string | null;
    saved_revision?: string | null;
    saved_fingerprint?: string | null;
    current_revision?: string | null;
    current_fingerprint?: string | null;
    revision?: string | null;
    fingerprint?: string | null;
    row_count?: number | null;
    state?: 'current' | 'stale' | 'removed_retained' | 'unknown_revision' | 'access_revoked' | string;
    status?: string;
    accessible?: boolean;
    stale?: boolean;
    removed?: boolean;
    unknown_revision?: boolean;
    detail?: string | null;
}

export interface PopulationSourceFreshnessBlock {
    stale: boolean;
    has_changed_sources: boolean;
    has_removed_sources: boolean;
    has_unknown_revision_sources: boolean;
    has_inaccessible_sources: boolean;
    sources: PopulationSourceFreshnessEntry[];
}

export interface PopulationAtomMapping {
    chain?: string;
    resname?: string;
    resseq?: number | string;
    insertion_code?: string;
    atom_name?: string;
    atom?: string;
    label?: string;
    role?: string;
}

export interface PopulationObservationRow {
    observation_id: string;
    group: string;
    source_id: string;
    source_label?: string | null;
    basis?: string | null;
    state: string | null;
    value: number | null;
    unit?: string | null;
    exclusion_reason: string | null;
    replica_id: string | null;
    segment_id?: string | null;
    time: number | null;
    duration?: number | null;
    time_unit?: string | null;
    model_number: number | null;
    candidate_ref: CandidateRef | Record<string, unknown> | null;
    additional_flags?: string[];
    is_representative?: boolean;
    prep_displacement?: number | null;
    resolved_atoms?: PopulationAtomMapping[];
    fit_atoms?: PopulationAtomMapping[];
    structure_url?: string | null;
    structure_format?: 'pdb' | 'cif' | null;
}

export interface PopulationLineageStage {
    stage: string;
    label: string;
    detail?: string | null;
    meta?: string | null;
    badge?: string | null;
    candidate_ref?: CandidateRef | Record<string, unknown> | null;
    model_number?: number | null;
    sha256?: string | null;
    is_origin?: boolean;
}

export interface PopulationPrepVsProdSource {
    source_id: string;
    source_kind?: string;
    group?: string;
    intended_reference_ref?: Record<string, unknown> | null;
    consumed_start_ref?: Record<string, unknown> | null;
    post_prep_displacement?: number | null;
    production_drift?: number | null;
    unit?: string | null;
    fit_scope?: string | null;
    frame_zero_retained?: boolean;
    preparation_frames_excluded_from_production?: number;
    timeline_anomalies?: string[];
    series_vs_intended?: Array<{ time: number; value: number; phase?: 'prep' | 'production' }>;
    series_vs_post_prep?: Array<{ time: number; value: number }>;
    lineage_chain?: PopulationLineageStage[];
}

export interface PopulationMappingDiagnostics {
    eligible_count?: number;
    excluded_count?: number;
    excluded_by_reason?: Record<string, number>;
    source_coverage?: Array<Record<string, unknown>>;
    missing_sources?: Array<Record<string, unknown>>;
    deduplicated_source_refs?: number;
    duplicate_observation_count?: number;
    representative_cap_ignored?: boolean;
    shared_sources_across_groups?: string[];
    dependence_notes?: string[];
    pbc_policy?: string;
    pbc_applied_count?: number;
    atom_mapping_by_source?: Record<string, unknown>;
    has_rule_ambiguity?: boolean;
    rule_conflicts?: Array<Record<string, unknown>>;
    [key: string]: unknown;
}

export interface PopulationSensitivityBucket {
    total_count?: number;
    common_eligible_count?: number;
    reclassified_count: number;
    lost_eligibility_count: number;
    gained_eligibility_count: number;
    eligibility_delta: number;
    transition_matrix?: Record<string, Record<string, number>>;
}

export interface PopulationSensitivityComparison {
    schema_version?: string;
    exploratory?: boolean;
    reused_measured_column?: boolean;
    is_rename_only?: boolean;
    base_definition_digest?: string;
    alternate_definition_digest?: string;
    base_definition_label?: string;
    alternate_definition_label?: string;
    reclassified_count: number;
    lost_eligibility_count: number;
    gained_eligibility_count: number;
    lost_by_reason?: Record<string, number>;
    gained_by_reason?: Record<string, number>;
    both_ineligible_count?: number;
    base_eligible_count: number;
    alternate_eligible_count: number;
    eligibility_delta: number;
    transition_matrix?: Record<string, Record<string, number>>;
    canonical_transition_matrix?: Record<string, Record<string, number>>;
    common_evaluable_subset?: {
        count: number;
        base_counts_by_state: Record<string, number>;
        alternate_counts_by_state: Record<string, number>;
        reclassified_count: number;
    };
    full_denominators?: {
        base: {
            total_count: number;
            eligible_count: number;
            excluded_count: number;
            counts_by_state: Record<string, number>;
            excluded_by_reason?: Record<string, number>;
        };
        alternate: {
            total_count: number;
            eligible_count: number;
            excluded_count: number;
            counts_by_state: Record<string, number>;
            excluded_by_reason?: Record<string, number>;
        };
    };
    by_group?: Record<string, PopulationSensitivityBucket>;
    by_source?: Record<string, PopulationSensitivityBucket>;
    by_replica?: Record<string, PopulationSensitivityBucket>;
    conditions_by_group?: Record<string, string[]>;
    pooled_across_conditions?: boolean;
    automatic_recommendation?: null;
    stats_comparison?: Record<string, unknown> | null;
    stats_comparison_status?: string;
    warnings?: string[];
}

export interface PopulationRunResult {
    schema_version?: string;
    selection_signature?: string;
    stats_backend?: string;
    stats_tool_id?: string;
    stats_method_version?: string | null;
    stats_run?: Record<string, unknown> | null;
    sampling_basis?: PopulationSamplingBasis | string;
    event_mode?: PopulationEventMode | string;
    unit_of_independence?: string;
    target_state?: string | null;
    categories?: string[];
    unknown_labels?: string[];
    group_order?: string[];
    returned_count?: number;
    selected_unique_count?: number;
    eligible_count?: number;
    excluded_count?: number;
    group_count?: number;
    contrast_count?: number;
    reconciliation?: PopulationReconciliation;
    groups?: PopulationGroupResult[];
    contrasts?: PopulationContrastResult[];
    definition_snapshot?: {
        definition?: PopulationDefinitionSpec | Record<string, unknown>;
        definition_digest?: string;
        measure?: Record<string, unknown>;
        estimate?: Record<string, unknown>;
        interval?: Record<string, unknown>;
        contrasts?: PopulationContrastRequest[];
        selection?: Record<string, unknown>;
    };
    source_fingerprints?: PopulationSourceFreshnessEntry[];
    mapping_diagnostics?: PopulationMappingDiagnostics;
    preparation_vs_production?: {
        separated?: boolean;
        sources?: PopulationPrepVsProdSource[];
        preparation_frames_excluded_from_production?: number;
    };
    observations?: PopulationObservationRow[];
    members?: PopulationObservationRow[];
    sensitivity?: PopulationSensitivityComparison | null;
    sensitivity_comparisons?: PopulationSensitivityComparison[];
    lineage_chain?: PopulationLineageStage[];
    diagnostics?: Array<string | { message?: string; code?: string }>;
    warnings?: string[];
    transport?: {
        mode?: string | null;
        recovered?: boolean;
        dataset_version_id?: string | null;
        request_bytes?: number | null;
        row_count?: number;
        idempotency_key?: string | null;
    };
    [key: string]: unknown;
}

export interface PopulationRunSummary {
    schema_version?: string;
    selection_signature?: string;
    stats_backend?: string;
    stats_tool_id?: string;
    stats_method_version?: string | null;
    definition_snapshot?: PopulationRunResult['definition_snapshot'];
    source_fingerprints?: PopulationSourceFreshnessEntry[];
    source_freshness?: PopulationSourceFreshnessBlock;
    toolkit_status?: 'saved_snapshot' | 'live_toolkit' | 'offline' | string;
    source_count?: number;
    row_count?: number;
    eligible_count?: number | null;
    excluded_count?: number | null;
    group_count?: number | null;
    contrast_count?: number | null;
    sampling_basis?: string | null;
    event_mode?: string | null;
    unit_of_independence?: string | null;
    categories?: string[] | null;
    group_order?: string[] | null;
    scope?: Record<string, unknown>;
    limitations?: string[];
    mapping_diagnostics?: PopulationMappingDiagnostics;
    preparation_vs_production?: PopulationRunResult['preparation_vs_production'];
    storage_mode?: string;
    summary?: PopulationRunSummary;
    stats_run?: Record<string, unknown> | null;
    [key: string]: unknown;
}

export interface PopulationRunResponse {
    run_id: string | null;
    analysis_type: string;
    subject_kind: string;
    subject_id: string;
    status: string;
    resource_class?: string | null;
    params: Record<string, unknown>;
    cache_hit: boolean;
    summary?: PopulationRunSummary | null;
    result?: PopulationRunResult | null;
    stats_run?: {
        run_id?: string;
        workspace_id?: string;
        tool_id?: string;
        method_version?: string;
        [key: string]: unknown;
    } | null;
    stale: boolean;
    supersedes_run_id?: string | null;
    reason?: string | null;
    error_message?: string | null;
    artifacts: Record<string, unknown>;
    queued_at?: string | null;
    started_at?: string | null;
    completed_at?: string | null;
    last_accessed_at?: string | null;
}

export interface PopulationDefinitionValidateResponse {
    valid: boolean;
    definition: PopulationDefinitionSpec;
    definition_digest: string;
    measurement_digest: string;
    semantic_digest: string;
    rule_conflicts: Array<Record<string, unknown>>;
    has_ambiguity: boolean;
}

export interface PopulationGeometryPreviewRequest {
    observable: PopulationObservableSpec | Record<string, unknown>;
    structure?: Record<string, unknown>;
    path?: string;
    design_id?: string;
    model_number?: number;
    pbc_policy?: PopulationPbcPolicy;
    reference_source?: PopulationReferenceSource | null;
}

export interface PopulationGeometryPreviewResponse {
    value: number | null;
    unit: string | null;
    eligible: boolean;
    exclusion_reason: string | null;
    resolved_atoms: PopulationAtomMapping[];
    fit_atoms: PopulationAtomMapping[];
    pbc_applied: boolean;
    rotation_det: number | null;
    fit_rmsd: number | null;
    details: Record<string, unknown>;
    mapping_metadata: Record<string, unknown>;
}

export interface PopulationDefinitionPreviewRequest {
    sources: PopulationSourceInput[];
    definition: PopulationDefinitionSpec | Record<string, unknown>;
    alternate_definition?: PopulationDefinitionSpec | Record<string, unknown> | null;
    preview_limit?: number;
}

export interface PopulationDefinitionPreviewResponse {
    schema_version: string;
    row_count: number;
    preview_row_count: number;
    preview_rows: PopulationObservationRow[];
    sampling_basis: string;
    event_mode: string;
    unit_of_independence: string;
    categories: string[];
    group_order: string[];
    requested_counts_by_group: Record<string, number>;
    definition: PopulationDefinitionSpec;
    definition_digest: string;
    source_fingerprints: PopulationSourceFreshnessEntry[];
    mapping_diagnostics: PopulationMappingDiagnostics;
    preparation_vs_production: {
        separated?: boolean;
        sources?: PopulationPrepVsProdSource[];
        preparation_frames_excluded_from_production?: number;
    };
    alternate_summary?: {
        definition_digest: string;
        row_count: number;
        categories: string[];
        mapping_diagnostics: PopulationMappingDiagnostics;
    } | null;
    sensitivity?: PopulationSensitivityComparison | null;
    stats_authority: string;
}

export interface PopulationSourceAccessDeniedDetail {
    reason: 'source_access_denied';
    detail: string;
    inaccessible_sources: Array<Record<string, unknown>>;
}

/**
 * Submit a deliberate population analysis run (POST /api/analyses/populations).
 * Never called automatically on navigation; only invoked on explicit user action.
 */
export async function submitPopulationAnalysis(
    payload: PopulationAnalysisRequest,
    signal?: AbortSignal,
): Promise<PopulationRunResponse> {
    const response = await api.post<PopulationRunResponse>('/api/analyses/populations', payload, { signal });
    return response.data;
}

/**
 * Strictly observational, zero-write readback of a persisted population analysis run (R2.15).
 */
export async function getPopulationAnalysisRun(
    runId: string,
    options?: { includeResult?: boolean; signal?: AbortSignal },
): Promise<PopulationRunResponse> {
    const response = await api.get<PopulationRunResponse>(
        `/api/analyses/${encodeURIComponent(runId)}`,
        {
            params: { include_result: options?.includeResult ?? true },
            signal: options?.signal,
        },
    );
    return response.data;
}

/**
 * Request cancellation of a queued or running population analysis run.
 */
export async function cancelPopulationAnalysisRun(
    runId: string,
    signal?: AbortSignal,
): Promise<PopulationRunResponse> {
    const response = await api.post<PopulationRunResponse>(
        `/api/analyses/${encodeURIComponent(runId)}/cancel`,
        undefined,
        { signal },
    );
    return response.data;
}

/**
 * Mount-safe export URL for a persisted population run (always exports the saved run, never a draft).
 */
export function buildPopulationExportUrl(runId: string, format: 'json' | 'csv'): string {
    const raw = `/api/analyses/${encodeURIComponent(runId)}/export?format=${encodeURIComponent(format)}`;
    const resolved = resolveApiResourceUrl(raw);
    if (resolved !== raw) return resolved;
    return mountedApplicationPath(raw);
}

/**
 * Strictly observational, zero-write export download for a persisted population run.
 */
export async function exportPopulationAnalysisRun(
    runId: string,
    format: 'json' | 'csv',
    signal?: AbortSignal,
): Promise<{ content: string; mediaType: string; filename: string }> {
    const response = await api.get<string | Record<string, unknown>>(
        `/api/analyses/${encodeURIComponent(runId)}/export`,
        {
            params: { format },
            responseType: format === 'csv' ? 'text' : 'json',
            signal,
        },
    );
    const content = typeof response.data === 'string'
        ? response.data
        : JSON.stringify(response.data, null, 2);
    const mediaType = format === 'csv' ? 'text/csv;charset=utf-8' : 'application/json;charset=utf-8';
    const safeId = runId.replace(/[^A-Za-z0-9_.-]+/g, '_');
    return { content, mediaType, filename: `bms-populations-${safeId}.${format}` };
}

/**
 * Read-only validation and normalization of a population state definition (R2.06).
 */
export async function validatePopulationDefinition(
    definition: PopulationDefinitionSpec | Record<string, unknown>,
    strictConflicts = false,
    signal?: AbortSignal,
): Promise<PopulationDefinitionValidateResponse> {
    const response = await api.post<PopulationDefinitionValidateResponse>(
        '/api/analytics/populations/definitions/validate',
        { definition, strict_conflicts: strictConflicts },
        { signal },
    );
    return response.data;
}

/**
 * Read-only single-structure coordinate geometry preview with exact resolved atoms (R2.22).
 */
export async function previewPopulationGeometry(
    payload: PopulationGeometryPreviewRequest,
    signal?: AbortSignal,
): Promise<PopulationGeometryPreviewResponse> {
    const response = await api.post<PopulationGeometryPreviewResponse>(
        '/api/analytics/populations/geometry/preview',
        payload,
        { signal },
    );
    return response.data;
}

/**
 * Read-only rule coverage, source fingerprints, and optional sensitivity preview (R2.05/R2.06/R2.23).
 * Never invents local statistical estimates (Stats Toolkit owns descriptive.state_occupancy).
 */
export async function previewPopulationDefinition(
    payload: PopulationDefinitionPreviewRequest,
    signal?: AbortSignal,
): Promise<PopulationDefinitionPreviewResponse> {
    const response = await api.post<PopulationDefinitionPreviewResponse>(
        '/api/analytics/populations/definitions/preview',
        payload,
        { signal },
    );
    return response.data;
}

/**
 * Mount-safe deep-link to a committed Stats Toolkit run (/stats or /bms/stats).
 */
export function buildStatsToolkitRunHref(statsRunId: string): string {
    const base = mountedApplicationBase();
    return `${base}stats?run_id=${encodeURIComponent(statsRunId)}&view=run`;
}

/**
 * Mount-safe jump-to-parent route preserving exact CandidateRef identity (non-primary MODEL, artifact_id, target_state).
 * Never double-prefixes /bms/ and keeps return_to app-relative.
 */
export function buildCandidateParentHref(
    ref: CandidateRef | Record<string, unknown> | null | undefined,
    options?: {
        returnTo?: string | null;
        launchContextId?: string | null;
        projectId?: string | null;
        setupContextId?: string | null;
    },
): string | null {
    if (!ref || typeof ref !== 'object') return null;
    const rec = ref as Record<string, unknown>;
    const jobId = typeof rec.job_id === 'string' && rec.job_id.trim() ? rec.job_id.trim() : null;
    if (!jobId) return null;
    const params = new URLSearchParams();
    const designId = typeof rec.design_id === 'string' && rec.design_id.trim() ? rec.design_id.trim() : null;
    const doc = rec.document && typeof rec.document === 'object' ? rec.document as Record<string, unknown> : null;
    const artifactId =
        (typeof rec.artifact_id === 'string' && rec.artifact_id.trim() ? rec.artifact_id.trim() : null)
        ?? (doc && typeof doc.artifact_id === 'string' && doc.artifact_id.trim() ? doc.artifact_id.trim() : null);
    const targetState =
        (typeof rec.target_state === 'string' && rec.target_state.trim() ? rec.target_state.trim() : null)
        ?? (doc && typeof doc.target_state === 'string' && doc.target_state.trim() ? doc.target_state.trim() : null);
    const modelRaw = rec.model_number ?? rec.model ?? doc?.model;
    const modelNumber = typeof modelRaw === 'number' && Number.isFinite(modelRaw) && modelRaw >= 1
        ? Math.trunc(modelRaw)
        : null;

    if (designId) params.set('design_id', designId);
    if (artifactId) params.set('artifact_id', artifactId);
    if (targetState) params.set('target_state', targetState);
    if (modelNumber !== null) params.set('model_number', String(modelNumber));
    if (options?.launchContextId) params.set('launch_context_id', options.launchContextId);
    if (options?.projectId) params.set('project_id', options.projectId);
    if (options?.setupContextId) params.set('setup_context_id', options.setupContextId);
    const safeReturn = sourceResultReturn(options?.returnTo ?? null);
    if (safeReturn) params.set('return_to', safeReturn);

    const query = params.toString();
    const appRoute = `/designs/${encodeURIComponent(jobId)}${query ? `?${query}` : ''}`;
    return mountedApplicationPath(appRoute);
}

export function extractSourceFreshness(
    run: PopulationRunResponse | null | undefined,
): PopulationSourceFreshnessBlock | null {
    if (!run) return null;
    const outer = run.summary;
    const inner = outer?.summary;
    if (outer?.source_freshness) return outer.source_freshness;
    if (inner?.source_freshness) return inner.source_freshness;
    const fps = run.result?.source_fingerprints ?? outer?.source_fingerprints ?? inner?.source_fingerprints;
    if (!Array.isArray(fps)) return null;
    return {
        stale: Boolean(run.stale),
        has_changed_sources: Boolean(run.stale || fps.some((s) => s.stale || s.state === 'stale')),
        has_removed_sources: fps.some((s) => s.removed || s.state === 'removed_retained' || s.status === 'removed'),
        has_unknown_revision_sources: fps.some((s) => s.unknown_revision || s.state === 'unknown_revision'),
        has_inaccessible_sources: fps.some((s) => s.accessible === false || s.state === 'access_revoked'),
        sources: fps,
    };
}

export function extractSourceAccessDenied(error: unknown): PopulationSourceAccessDeniedDetail | null {
    if (!error || typeof error !== 'object') return null;
    const maybeResp = (error as { response?: { status?: number; data?: { detail?: unknown } } }).response;
    if (maybeResp?.status !== 403) return null;
    const detail = maybeResp.data?.detail;
    if (detail && typeof detail === 'object') {
        const rec = detail as Record<string, unknown>;
        if (rec.reason === 'source_access_denied') {
            return {
                reason: 'source_access_denied',
                detail: typeof rec.detail === 'string' ? rec.detail : 'Access to one or more population sources was denied.',
                inaccessible_sources: Array.isArray(rec.inaccessible_sources)
                    ? rec.inaccessible_sources.filter((x): x is Record<string, unknown> => x != null && typeof x === 'object')
                    : [],
            };
        }
    }
    return null;
}
