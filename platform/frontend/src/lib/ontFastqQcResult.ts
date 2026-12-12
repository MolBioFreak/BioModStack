import { api } from './api.js';
import { withAlignmentAccessRecovery } from './ngsAlignmentSession.js';

export type OntFastqQcScalar = string | number | boolean | null;
export type OntFastqQcJsonValue = string | number | boolean | null | OntFastqQcJsonValue[] | { [key: string]: OntFastqQcJsonValue };

export interface OntFastqQcCheck {
    status: 'pass' | 'fail' | 'review' | 'not_evaluated';
    purpose: string;
    reason_codes: string[];
    metrics: Record<string, OntFastqQcJsonValue>;
    units: Record<string, string>;
}

export interface OntFastqQcThresholdProfile {
    id: string;
    version: string;
    sha256: string;
    calibration_status: 'experimental' | 'calibrated';
    public_accuracy_validated: boolean;
    values: {
        automatic_pass_eligible: boolean;
        calibration_status: 'experimental' | 'calibrated';
        description: string;
        expected_topology: 'linear' | 'circular';
        max_ambiguous_base_fraction: number;
        max_low_depth_fraction: number;
        max_secondary_anomaly_fraction: number;
        max_strand_dominance_fraction: number;
        max_unmapped_fraction: number;
        min_coverage_fraction: number;
        min_depth: number;
        min_major_allele_fraction: number;
        min_origin_spanning_reads: number;
        min_variant_support_fraction: number;
        public_accuracy_validated: boolean;
        require_zero_variants_for_pass: boolean;
        version: string;
    };
}

export interface OntFastqQcCoveragePoint {
    reference: string;
    position_1based: number;
    depth: number;
}

export interface OntFastqQcHistogramBin {
    start_bp: number;
    end_bp_exclusive: number;
    read_count: number;
}

export interface OntFastqQcVariant {
    id: string;
    kind: 'SNV' | 'INS' | 'DEL' | 'MNV' | 'COMPLEX';
    normalization: 'vcf_left_anchored_v1';
    record_start_1based: number;
    record_end_1based: number;
    affected_interval_kind: 'reference_bases' | 'between_bases';
    affected_start_1based: number;
    affected_end_1based: number;
    ref: string;
    alt: string;
    support_status: 'supported' | 'ambiguous' | 'unsupported' | 'not_evaluated';
    depth: number | null;
    support_fraction: number | null;
    circular_event_id: string | null;
}

export type OntResultCollection = 'variants' | 'artifacts';
export interface OntResultPage { offset: number; count: number; total: number; next_offset: number | null }

export interface OntSiteReviewSite {
    position_1based: number;
    reference_base: string;
    consensus_base: string;
    depth: number;
    disagreement_fraction: number;
    mismatch_fraction: number;
    deletion_fraction: number;
    insertion_fraction: number;
    forward_depth: number;
    reverse_depth: number;
    contexts: string[];
}

export interface OntSiteReview {
    method: 'per_base_support_disagreement_v1';
    min_fraction: number;
    positions_evaluated: number;
    site_count: number;
    motif_site_totals: { dam_gatc: number; dcm_ccwgg: number };
    sites: OntSiteReviewSite[];
}

/** Contract A: Authoritative backend methylation summary (additive optional field). */
export interface OntMethylationCodeSummary {
    code: string;
    label: string;
    canonical_base: string;
    total_valid_cov: number;
    modified_calls: number;
    mean_percent_modified: number;
    strands: { plus?: number; minus?: number };
}

export interface OntMethylationMotifSummary {
    motif: string;
    name: string;
    code: string;
    site_count: number;
    covered_sites: number;
    mean_percent_modified: number;
    origin_spanning_sites: number;
}

export interface OntMethylationPositionPoint {
    contig: string;
    pos_1based: number;
    strand: '+' | '-';
    code: string;
    valid_cov: number;
    percent_modified: number;
}

export interface OntMethylationSummary {
    source_mode: 'modkit_pileup' | 'read_report' | 'unavailable';
    reference_topology: 'circular' | 'linear';
    codes: OntMethylationCodeSummary[];
    motifs: OntMethylationMotifSummary[];
    positions: OntMethylationPositionPoint[];
}

/** Contract A: Authoritative backend multimer/read-length band summary (additive optional field). */
export type OntMultimerBinCategory =
    | 'sub_monomer'
    | 'monomer_band'
    | 'dimer_band'
    | 'multimer_band'
    | 'unclassified';

export interface OntMultimerBin {
    start_bp: number;
    end_bp: number;
    count: number;
    category: OntMultimerBinCategory;
}

export interface OntMultimerSummary {
    source_mode: 'dimer_qc' | 'read_lengths' | 'unavailable';
    reference_length_bp: number | null;
    bins: OntMultimerBin[];
    dimer_split_fraction: number | null;
    total_reads: number;
}

export interface OntFastqQcResult {
    pagination?: Record<OntResultCollection, OntResultPage>;
    site_review?: OntSiteReview;
    methylation_summary?: OntMethylationSummary | null;
    multimer_summary?: OntMultimerSummary | null;
    schema: 'bms.ngs.fastq-qc-result.v1';
    job: {
        id: string;
        name: string;
        status: string;
        queue_status: string;
        workflow_id: 'ont_fastq_qc';
        input_mode: 'fastq';
        created_at: string | null;
        started_at: string | null;
        completed_at: string | null;
        error_message: string | null;
    };
    authority: {
        sequence_qc_manifest_sha256: string;
        construct_verification_manifest_sha256: string;
        reference_sequence_sha256: string;
        artifact_set_sha256: string;
        declared_artifact_count: number;
        present_artifact_count: number;
        unavailable_artifact_count: number;
        manifest_readiness: 'ready';
        alignment_readiness: 'ready' | 'unavailable';
    };
    artifacts: Array<{
        kind: string;
        source: string;
        state: string;
        artifact_id: string | null;
        owner_scope: 'result_root' | 'managed_input_snapshot';
        sha256: string | null;
        size_bytes: number | null;
        mime_type: string | null;
        url: string | null;
        range_capable: boolean;
        scientific_role: string;
        display_order: number;
        content_disposition: 'inline' | 'attachment' | 'none';
        filename_extension: string | null;
        unavailable_reason?: string | null;
    }>;
    alignment_sessions: Array<{
        session_id: string;
        mode: string;
        reference_contig: string | null;
        ready: boolean;
        unavailable_reason: string | null;
    }>;
    summary: Record<string, OntFastqQcScalar>;
    alignment: Record<string, OntFastqQcScalar>;
    read_length_histogram: {
        method: 'fixed_width_v1';
        source_row_count: number;
        bin_width_bp: number;
        bins: OntFastqQcHistogramBin[];
    };
    coverage: {
        method: 'minmax_envelope_v1';
        source_row_count: number;
        maximum_point_count: 2048;
        bucket_width_rows: number;
        minimum_depth: number;
        minimum_depth_position_1based: number;
        depth_basis: 'samtools_depth_aa_default_filters_excludes_deletions_v1';
        depth_unit: 'base_covering_alignment_records';
        tie_breaking: 'minimum:earliest_position;maximum:earliest_position';
        endpoint_policy: 'natural_bucket_extrema_only';
        circular_policy: 'linearized_1based_reference_order_no_wrap';
        construction_attestation: {
            validator: 'bms.ngs.fastq-qc-result-construction-validator.v1';
            source_rows_sha256: string;
            source_row_count: number;
            projection_sha256: string;
            validated_at: string;
        };
        points: OntFastqQcCoveragePoint[];
    };
    verification: {
        verdict: 'PASS' | 'FAIL' | 'REVIEW';
        reason_codes: string[];
        summary: Record<string, OntFastqQcScalar>;
        checks: {
            expected_reference_screen: OntFastqQcCheck;
            coverage: OntFastqQcCheck;
            read_support: OntFastqQcCheck;
            sequence_identity: OntFastqQcCheck;
            topology: OntFastqQcCheck;
        };
        variants: OntFastqQcVariant[];
        threshold_profile: OntFastqQcThresholdProfile;
    };
    stages: Array<{ stage: string; status: 'complete' | 'missing'; output_count: number }>;
    execution_resources: {
        accelerator_applicability: 'not_applicable';
        reason: string;
        dorado_invoked: false;
        scheduler_gpu_assignment: string | number | null;
        configured_dorado_device_ignored: string | null;
        evidence_status: 'accepted' | 'historical_unavailable' | 'unavailable';
        receipt_schema: string | null;
        receipt_id: string | null;
        receipt_sha256: string | null;
        run_attempt_id: string | null;
        gpu_index: number | null;
        gpu_uuid: string | null;
        admitted_vram_bytes: number | null;
        execution_invocation_id: string | null;
        outcome: string | null;
        admitted_cpu_threads: number | null;
        observed_memory_peak_bytes: number | null;
        observed_pids_peak: number | null;
    };
}

function asObject(value: unknown, label: string): Record<string, unknown> {
    if (!value || typeof value !== 'object' || Array.isArray(value)) {
        throw new Error(`${label} must be an object`);
    }
    return value as Record<string, unknown>;
}

/**
 * Lightweight structural guard for /api/jobs/{job_id}/ngs-result.
 * Additive backend fields (such as Contract A methylation_summary / multimer_summary)
 * are preserved verbatim instead of rejected by closed-key wire checks.
 */
export function parseOntFastqQcResult(payload: unknown, expectedJobId: string): OntFastqQcResult {
    const root = asObject(payload, 'FASTQ QC result');
    if (root.schema !== 'bms.ngs.fastq-qc-result.v1') {
        throw new Error(`Unsupported FASTQ QC result schema: ${String(root.schema ?? 'missing')}`);
    }
    const job = asObject(root.job, 'FASTQ QC job');
    if (typeof job.id !== 'string' || job.id !== expectedJobId) {
        throw new Error('FASTQ QC result job does not match the selected job');
    }
    asObject(root.authority, 'FASTQ QC authority');
    if (!Array.isArray(root.artifacts)) throw new Error('FASTQ QC artifacts must be an array');
    if (!Array.isArray(root.alignment_sessions)) throw new Error('FASTQ QC alignment_sessions must be an array');
    asObject(root.summary, 'FASTQ QC summary');
    asObject(root.alignment, 'FASTQ QC alignment');
    asObject(root.read_length_histogram, 'read length histogram');
    asObject(root.coverage, 'coverage projection');
    asObject(root.verification, 'construct verification');
    if (!Array.isArray(root.stages)) throw new Error('FASTQ QC stages must be an array');
    asObject(root.execution_resources, 'execution resources');
    return root as unknown as OntFastqQcResult;
}

export async function fetchOntFastqQcResult(
    jobId: string,
    params: { variant_offset?: number; artifact_offset?: number; page_size?: number; collection?: OntResultCollection | 'all' } = { page_size: 0 },
): Promise<OntFastqQcResult> {
    return withAlignmentAccessRecovery(jobId, async () => {
        const response = await api.get<unknown>(`/api/jobs/${encodeURIComponent(jobId)}/ngs-result`, { params });
        try {
            return parseOntFastqQcResult(response.data, jobId);
        } catch (reason) {
            const message = reason instanceof Error ? reason.message : 'unknown parser failure';
            throw new Error(`Result parser error: ${message}`, { cause: reason });
        }
    });
}
