import { isAxiosError } from 'axios';
import type { ExecutionPolicy } from '../executionPolicy';
import { isNgsJob, NGS_MODEL_IDS_LIST } from '../ngsResultRouting';
import { api } from './http';
import { jobLaunchContextConfig } from './httpInternal';
import { fetchJobs, prepareExecutionPlacement } from './jobs';
import type { ExecutionPlacement, Job } from './typesJobs';

export interface OntManagedReferenceRequest {
    global_domain_experiment_id: string;
    molbio_ngs_state_revision_id: string;
    ngs_reference_revision_id: string;
    launch_snapshot_id?: string | null;
}

export interface OntFastqLaunchSnapshot {
    relative_path: string;
    sha256: string;
    size_bytes: number;
}

export interface OntNgsSubmitRequest extends ExecutionPlacement {
    name?: string | null;
    params: Record<string, unknown>;
    pinned_gpu?: number | null;
    source_instrument_run_id?: string | null;
    managed_reference?: OntManagedReferenceRequest | null;
    fastq_snapshot?: OntFastqLaunchSnapshot | null;
    comparison_launch_id?: string | null;
    execution_plan_approval?: string | null;
}

export interface OntNgsPreparedReview {
    workflow_id: string;
    request: OntNgsSubmitRequest;
    preview: import('../../components/ExecutionPlanApproval').ExecutionPlanPreview;
}

export const prepareOntNgsJob = (workflowId: string, request: OntNgsSubmitRequest) =>
    api.post<OntNgsPreparedReview>(`/api/ont/ngs/${workflowId}/prepare`, prepareExecutionPlacement(request));

export const submitOntNgsJob = (workflowId: string, request: OntNgsSubmitRequest, launchContextId?: string | null) => {
    const payload = prepareExecutionPlacement(request);
    if (payload.execution_target_id && payload.pinned_gpu != null) {
        throw new Error('Controller GPU pins cannot be used on a worker. Choose worker scheduler assignment explicitly.');
    }
    return api.post<Job>(`/api/ont/ngs/${workflowId}/submit`, payload, launchContextId === undefined
        ? undefined : jobLaunchContextConfig({ launch_context_id: launchContextId }, { launchContext: false }));
};

export interface MolBioNgsReceiptRequest {
    revision_id: string;
}

export interface MolBioNgsReceipt {
    receipt_id: string;
    sequence_id: string;
    revision_id: string;
    revision_sha256?: string;
    reference_snapshot_sha256?: string;
    expires_at?: string;
}

export const issueMolBioNgsReceipt = (
    sequenceId: string,
    request: MolBioNgsReceiptRequest,
) => api.post<MolBioNgsReceipt>(
    `/api/molbio/sequences/${encodeURIComponent(sequenceId)}/ngs-receipts`,
    request,
);

export interface OntBarcodeUnit {
    schema: 'biomodstack.ont_barcode_resubmission_unit.v1';
    unit_id: string;
    sample_alias?: string | null;
    bam_path: string;
    bam_sha256: string;
    read_count: number;
    manifest_sha256: string;
    unit_manifest_sha256: string;
}

export const fetchOntBarcodeUnits = (jobId: string) =>
    api.get<{ job_id: string; units: OntBarcodeUnit[] }>(
        `/api/jobs/${encodeURIComponent(jobId)}/barcode-units`,
    );

export interface OntBarcodeBatchMapping {
    unit_id: string;
    sample_alias: string | null;
    molbio_ngs_receipt_id?: string;
    /** Sequence name, sent when a barcode holds several sequences. */
    label?: string;
}

export interface OntBarcodeBatchSubmitRequest {
    idempotency_key: string;
    target_workflow: 'ont_plasmid_qc' | 'ont_construct_screening' | 'wf_clone_validation';
    name_prefix?: string;
    pinned_gpu?: number | null;
    run_modkit?: boolean;
    modkit_filter_threshold?: number;
    mappings: OntBarcodeBatchMapping[];
    execution_target_id?: string | null;
    execution_policy?: ExecutionPolicy;
    reference_set_id?: string | null;
    pooled_reference_set_ids?: Record<string, string>;
    execution_plan_approvals?: Record<string, string>;
}

export interface OntBarcodeBatchSubmitResponse {
    /** Barcodes holding several sequences: the run that assigns their reads first. */
    assignment_job_ids?: Record<string, string>;
    reference_set_id: string;
    manifest_sha256: string;
    child_job_ids: string[];
    /** Barcodes given no sequence: not analysed, reads kept. */
    skipped_unit_ids?: string[];
}

export const submitOntBarcodeBatch = (
    sourceJobId: string,
    request: OntBarcodeBatchSubmitRequest,
) => {
    return api.post<OntBarcodeBatchSubmitResponse>(
        `/api/jobs/${encodeURIComponent(sourceJobId)}/barcode-batches`,
        request,
    );
};

export interface PooledReferenceAssignmentTarget {
    target_id: string;
    label: string;
    indistinguishable_group?: string;
    molbio_ngs_receipt_id: string;
}

export interface PooledReferenceAssignmentSubmitRequest {
    idempotency_key: string;
    fastq_path: string;
    targets: PooledReferenceAssignmentTarget[];
    min_mapq: number;
    min_alignment_score_margin: number;
    execution_target_id?: string | null;
    execution_policy?: ExecutionPolicy;
    reference_set_id?: string | null;
    execution_plan_approval?: string | null;
}

export interface PooledReferenceAssignmentSubmitResponse {
    schema: 'bms.ngs.reference-set.v1';
    assignment_job_id: string;
    reference_set_id: string;
    manifest_sha256: string;
    scientific_status: 'REVIEW';
    release_state: 'awaiting_operator_release';
}

export const submitPooledReferenceAssignment = (
    request: PooledReferenceAssignmentSubmitRequest,
) => {
    return api.post<PooledReferenceAssignmentSubmitResponse>(
        '/api/ont/ngs/pooled-reference-assignment/submit',
        request,
    );
};

export type PooledAssignmentTargetWorkflow = 'ont_plasmid_qc' | 'ont_construct_screening' | 'wf_clone_validation';

export interface PooledAssignmentManifest {
    schema?: string;
    mode?: string;
    assignment_job_id: string;
    reference_set_id: string;
    manifest_id: string;
    manifest_sha256: string;
    scientific_status?: 'REVIEW';
    execution_status?: string | null;
    execution?: { status?: string | null } | null;
}

export interface PooledAssignmentTarget {
    target_id: string;
    label: string;
    sequence_id: string;
    revision_id: string;
    revision_sha256: string;
    revision_digest?: string | null;
    indistinguishable_group?: string | null;
    selectable?: boolean;
    disposition?: string | null;
    status?: string | null;
}

export interface PooledAssignmentManifestResponse extends PooledAssignmentManifest {
    manifest?: PooledAssignmentManifest | null;
}

export interface PooledAssignmentTargetsResponse {
    assignment_job_id: string;
    reference_set_id: string;
    targets: PooledAssignmentTarget[];
}

export interface PooledAssignmentReleaseRequest {
    idempotency_key: string;
    target_workflow: PooledAssignmentTargetWorkflow;
    name_prefix?: string;
    pinned_gpu?: number;
    target_ids: string[];
    execution_target_id?: string | null;
    execution_policy?: ExecutionPolicy;
    release_id?: string | null;
    execution_plan_approvals?: Record<string, string>;
}

export interface PooledAssignmentReleaseResponse {
    release_id: string;
    assignment_job_id: string;
    reference_set_id: string;
    child_job_ids: string[];
}

export const fetchPooledAssignmentManifest = (assignmentJobId: string) => api.get<PooledAssignmentManifestResponse>(
    `/api/jobs/${encodeURIComponent(assignmentJobId)}/pooled-assignment/manifest`,
);

export const fetchPooledAssignmentTargets = (assignmentJobId: string) => api.get<PooledAssignmentTargetsResponse>(
    `/api/jobs/${encodeURIComponent(assignmentJobId)}/pooled-assignment/targets`,
);

export const releasePooledAssignment = (
    assignmentJobId: string,
    request: PooledAssignmentReleaseRequest,
) => api.post<PooledAssignmentReleaseResponse>(
    `/api/jobs/${encodeURIComponent(assignmentJobId)}/pooled-assignment/release`,
    request,
);

export interface OntDomainPreparedReview<T> {
    request: T;
    request_fingerprint: string;
    previews: Record<string, import('../../components/ExecutionPlanApproval').ExecutionPlanPreview>;
}

export const prepareOntBarcodeBatch = (sourceJobId: string, request: OntBarcodeBatchSubmitRequest) =>
    api.post<OntDomainPreparedReview<OntBarcodeBatchSubmitRequest>>(
        `/api/jobs/${encodeURIComponent(sourceJobId)}/barcode-batches/prepare`, request,
    );

export const preparePooledReferenceAssignment = (request: PooledReferenceAssignmentSubmitRequest) =>
    api.post<{ request: PooledReferenceAssignmentSubmitRequest; request_fingerprint: string;
        preview: import('../../components/ExecutionPlanApproval').ExecutionPlanPreview }>(
        '/api/ont/ngs/pooled-reference-assignment/prepare', request,
    );

export const preparePooledAssignmentRelease = (assignmentJobId: string, request: PooledAssignmentReleaseRequest) =>
    api.post<OntDomainPreparedReview<PooledAssignmentReleaseRequest>>(
        `/api/jobs/${encodeURIComponent(assignmentJobId)}/pooled-assignment/release/prepare`, request,
    );

export type SequenceQcArtifactState =
    | 'present'
    | 'not_requested'
    | 'not_applicable_to_input_mode'
    | 'failed'
    | 'missing_after_workflow'
    | 'legacy_unavailable'
    | 'missing_optional'
    | 'missing_required';

export interface SequenceQcArtifact {
    kind: string;
    path: string | null;
    declared_path?: string | null;
    required: boolean;
    exists?: boolean;
    size_bytes?: number | null;
    schema?: string;
    state?: SequenceQcArtifactState;
    missing_reason?: string | null;
    unavailable_reason?: string | null;
    source_stage?: string | null;
    declared_sha256?: string | null;
    actual_sha256?: string | null;
    integrity_valid?: boolean;
    declared_size_bytes?: number | null;
    semantic_validation?: SequenceQcSemanticValidation;
    [key: string]: unknown;
}

export interface SequenceQcPathSection {
    name?: string | null;
    path?: string | null;
    declared_path?: string | null;
    exists?: boolean;
    size_bytes?: number | null;
    length?: number | null;
    status?: string | null;
    method?: string | null;
    fallback?: boolean;
    state?: SequenceQcArtifactState;
    missing_reason?: string | null;
    unavailable_reason?: string | null;
    [key: string]: unknown;
}

export type ConstructVerificationVerdict = 'PASS' | 'FAIL' | 'REVIEW';

export type ConstructVerificationCheckStatus = 'pass' | 'fail' | 'review' | 'not_evaluated';

export interface ConstructVerificationCheck {
    status: ConstructVerificationCheckStatus;
    reason_codes: string[];
    metrics: Record<string, unknown>;
}

export interface ConstructVerificationVariant {
    id?: string;
    kind?: 'SNV' | 'INS' | 'DEL' | 'MNV' | 'COMPLEX';
    position_1based?: number;
    end_1based?: number;
    ref?: string;
    alt?: string;
    support_status?: 'supported' | 'ambiguous' | 'unsupported' | 'not_evaluated';
    depth?: number | null;
    support_fraction?: number | null;
    circular_event_id?: string | null;
    [key: string]: unknown;
}

export interface SequenceQcSemanticValidation {
    status?: 'valid' | 'invalid' | 'unavailable' | 'not_applicable' | string;
    validator?: string;
    reason?: string | null;
}

export interface ConstructVerificationInputEvidence {
    state?: string;
    role?: string;
    declared_path?: string | null;
    sha256?: string | null;
    size_bytes?: number | null;
    source_kind?: string | null;
    independent_from_expected?: boolean | null;
    reason?: string | null;
    semantic_validation?: SequenceQcSemanticValidation;
    normalized_sequence_sha256?: string | null;
    declared_sequence_sha256?: string | null;
    [key: string]: unknown;
}

export interface ConstructVerificationThresholdProfile {
    id?: string;
    version?: string;
    sha256?: string;
    calibration_status?: 'experimental' | 'calibrated';
    public_accuracy_validated?: boolean;
    values?: Record<string, unknown>;
    [key: string]: unknown;
}

export interface SequenceQcManifest {
    artifact_schema_version: number;
    schema?: string;
    job_id: string;
    sample_name?: string | null;
    execution?: {
        status?: string;
        exit_code?: number;
        reason_codes?: string[];
        [key: string]: unknown;
    };
    verdict?: ConstructVerificationVerdict;
    reason_codes?: string[];
    threshold_profile?: ConstructVerificationThresholdProfile;
    inputs?: Partial<Record<'reference' | 'observed' | 'support' | 'alignment' | 'alignment_index' | 'topology', ConstructVerificationInputEvidence>>;
    checks?: Record<string, ConstructVerificationCheck>;
    variants?: ConstructVerificationVariant[];
    summary?: Record<string, unknown>;
    provenance?: Record<string, unknown>;
    reference?: SequenceQcPathSection;
    consensus?: SequenceQcPathSection;
    artifacts: SequenceQcArtifact[];
    interpretation?: {
        verified_construct_status?: string;
        notes?: string[];
        [key: string]: unknown;
    };
    [key: string]: unknown;
}

export const fetchSequenceQcManifest = (jobId: string) =>
    api.get<SequenceQcManifest>(`/api/jobs/${encodeURIComponent(jobId)}/sequence-qc-manifest`);

export interface CompletedNgsRunItem {
    id: string;
    name: string;
    status: string;
    model_id?: string | null;
    created_at?: string | null;
}

export interface NgsRunConsensusResult {
    sequence: string;
    label: string;
    source: 'plasmid_summary' | 'artifact_fasta';
    jobId: string;
    status: string;
}

export const fetchCompletedNgsRuns = async (signal?: AbortSignal): Promise<CompletedNgsRunItem[]> => {
    const res = await fetchJobs(
        {
            status: 'completed',
            model_ids: [...NGS_MODEL_IDS_LIST],
            limit: 50,
            summary: true,
        },
        undefined,
        signal,
    );
    return (res.data?.jobs ?? [])
        .filter((job) => isNgsJob(job))
        .map((job) => ({
            id: job.id,
            name: job.name || job.id,
            status: job.status || 'completed',
            model_id: job.model_id ?? null,
            created_at: job.created_at ?? null,
        }));
};

export const fetchNgsRunConsensus = async (
    jobId: string,
    signal?: AbortSignal,
): Promise<NgsRunConsensusResult> => {
    let summaryMissing = false;
    try {
        const summaryResp = await api.get<{
            summary?: {
                sample?: string;
                status?: string;
                consensus?: { name?: string; sequence?: string };
            };
        }>(`/api/jobs/${encodeURIComponent(jobId)}/ngs-plasmid-summary`, { signal });
        const consensusSeq = summaryResp.data?.summary?.consensus?.sequence;
        if (typeof consensusSeq === 'string' && consensusSeq.trim()) {
            const label = summaryResp.data?.summary?.sample
                || summaryResp.data?.summary?.consensus?.name
                || `NGS consensus (${jobId})`;
            return {
                sequence: consensusSeq,
                label,
                source: 'plasmid_summary',
                jobId,
                status: summaryResp.data?.summary?.status || 'completed',
            };
        }
        summaryMissing = true;
    } catch (err) {
        if (signal?.aborted) throw err;
        if (isAxiosError(err)) {
            if (err.code === 'ERR_CANCELED') throw err;
            const status = err.response?.status;
            if (!status) {
                throw new Error('Network error while loading NGS consensus summary. Check connectivity and retry.');
            }
            if (status === 401 || status === 403) {
                throw new Error(`Not authorized to load NGS run ${jobId} (HTTP ${status}).`);
            }
            if (status >= 500) {
                throw new Error(`Server error while loading NGS consensus summary (HTTP ${status}).`);
            }
            summaryMissing = status === 404;
            if (!summaryMissing) {
                throw new Error(err.message || `Failed to load NGS summary (HTTP ${status}).`);
            }
        } else {
            throw err;
        }
    }

    const artifactsResp = await api.get<{
        artifacts?: Array<{ kind?: string; relative_path?: string; state?: string; url?: string | null }>;
    }>(`/api/jobs/${encodeURIComponent(jobId)}/ngs-artifacts`, { signal });
    const consensusArt = (artifactsResp.data?.artifacts ?? []).find(
        (a) => a.state === 'present' && a.url && (
            a.kind === 'consensus'
            || (a.relative_path ?? '').endsWith('.final.fasta')
            || (a.relative_path ?? '').endsWith('fastq_consensus.fasta')
        ),
    );
    if (!consensusArt?.url) {
        throw new Error('Selected NGS run has no published consensus FASTA artifact.');
    }
    const fastaResp = await api.get<string>(consensusArt.url, { responseType: 'text', signal });
    const sequence = typeof fastaResp.data === 'string' ? fastaResp.data : String(fastaResp.data ?? '');
    if (!sequence.trim()) {
        throw new Error('Selected NGS run consensus FASTA artifact is empty.');
    }
    return {
        sequence,
        label: `NGS consensus (${jobId})`,
        source: 'artifact_fasta',
        jobId,
        status: 'completed',
    };
};
