import { api } from './api.js';

export type AlignmentSessionMode = 'primary' | 'dimer_candidates';

export interface AlignmentSessionArtifact {
    artifact_id: string;
    url: string;
    sha256: string;
    size_bytes: number;
    mime_type: string;
    range_capable: true;
    source_manifest_sha256: string;
}

export type AlignmentSessionArtifactRole =
    | 'alignment'
    | 'alignment_index'
    | 'reference'
    | 'reference_index'
    | 'coverage_depth'
    | 'gc_content'
    | 'position_gradient'
    | 'gc_zscore'
    | 'split_read_density'
    | 'soft_clip_density'
    | 'junction_hotspots'
    | 'report'
    | 'track_config';

export interface AlignmentSessionContig {
    contig: string;
    length_bp: number;
}

export interface AlignmentSessionReference {
    contig: string;
    length_bp: number;
    topology: 'linear' | 'circular';
    normalized_sequence_sha256: string;
    fasta_sha256: string;
    fai_sha256: string;
    contigs?: AlignmentSessionContig[] | null;
}

interface AlignmentSessionBase {
    schema: 'bms.ngs.alignment-session.v1';
    session_id: string;
    job_id: string;
    mode: AlignmentSessionMode;
}

export interface ReadyAlignmentSession extends AlignmentSessionBase {
    ready: true;
    unavailable_reason: null;
    reads_url: string;
    sequence_qc_manifest_sha256: string;
    verification_manifest_sha256: string;
    artifact_set_sha256: string;
    reference: AlignmentSessionReference;
    artifacts: Partial<Record<AlignmentSessionArtifactRole, AlignmentSessionArtifact>>;
    alignment_pair_sha256: string;
}

export interface UnavailableAlignmentSession extends AlignmentSessionBase {
    mode: AlignmentSessionMode;
    ready: false;
    unavailable_reason: string;
    reads_url: null;
    sequence_qc_manifest_sha256: null;
    verification_manifest_sha256: null;
    artifact_set_sha256: null;
    reference: null;
    artifacts: Record<string, never>;
    alignment_pair_sha256: null;
}

export type AlignmentSession = ReadyAlignmentSession | UnavailableAlignmentSession;

export interface AlignmentSessionResponse {
    schema: 'bms.ngs.alignment-session-list.v1';
    job_id: string;
    sessions: AlignmentSession[];
}

export interface AlignmentPresentationArtifact {
    kind:
        | 'alignment_preview'
        | 'alignment_preview_index'
        | 'full_source_primary_coverage'
        | 'alignment_presentation_manifest'
        | 'alignment_locus_slice'
        | 'alignment_locus_slice_index'
        | 'alignment_locus_slice_manifest';
    url: string;
    sha256: string;
    size_bytes: number;
    mime_type: string;
    range_capable: true;
}

export interface AlignmentPresentation {
    schema: 'bms.ngs.alignment-presentation.v1';
    job_id: string;
    session_id: string;
    mode: AlignmentSessionMode;
    state: 'ready';
    source: {
        package_manifest_sha256: string;
        alignment_sha256: string;
        alignment_size_bytes: number;
        alignment_index_sha256: string;
        alignment_index_size_bytes: number;
        primary_read_count: number;
        alignment_record_count: number;
    };
    policy: {
        id: string;
        version: number;
        target_reads: number;
        max_preview_bytes: number;
        max_coverage_bins: number;
        max_seconds: number;
    };
    preview: {
        kind: 'primary_read_preview';
        selected_read_count: number;
        selected_record_count: number;
        selected_read_set_sha256: string;
        forward_count: number;
        reverse_count: number;
        bam: AlignmentPresentationArtifact;
        index: AlignmentPresentationArtifact;
    };
    coverage: {
        kind: 'full_source_primary_coverage';
        bin_width_bp: number;
        primary_read_count: number;
        artifact: AlignmentPresentationArtifact;
    };
    manifest: AlignmentPresentationArtifact;
}

export interface AlignmentLocusSliceRequest {
    contig: string;
    start_1based: number;
    end_1based: number;
    max_reads: number;
}

export interface AlignmentLocusSlice {
    schema: 'bms.ngs.alignment-locus-slice.v1';
    job_id: string;
    session_id: string;
    slice_id: string;
    state: 'ready';
    contig: string;
    start_1based: number;
    end_1based: number;
    overlapping_read_count: number;
    selected_read_count: number;
    selected_record_count: number;
    capped: boolean;
    policy: {
        id: string;
        version: number;
        max_reads: number;
        max_records: number;
        max_bytes: number;
        max_span_bp: number;
        max_seconds: number;
    };
    bam: AlignmentPresentationArtifact;
    index: AlignmentPresentationArtifact;
    manifest: AlignmentPresentationArtifact;
}

export interface AlignmentAccessRotationResponse {
    schema: 'bms.ngs.rotation-success.v1';
    job_id: string;
    rotated: true;
    scheme: string;
    rotation_count: number;
    expires_at: string;
}

function isObjectRecord(value: unknown): value is Record<string, unknown> {
    return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function isNgsErrorPayload(
    reason: unknown,
    status: number,
    code: string,
    expectedJobId?: string,
): boolean {
    const response = (reason as { response?: { status?: unknown; data?: unknown } } | null)?.response;
    const data = response?.data;
    if (response?.status !== status || !isObjectRecord(data)) return false;
    return data.schema === 'bms.ngs.error.v1'
        && data.code === code
        && (expectedJobId === undefined || data.job_id === expectedJobId);
}

export function isAlignmentAccessDenied(reason: unknown, expectedJobId?: string): boolean {
    return isNgsErrorPayload(reason, 403, 'NGS_CAPABILITY_DENIED', expectedJobId)
        || isNgsErrorPayload(reason, 403, 'NGS_PRINCIPAL_DENIED', expectedJobId);
}

export function describeNgsError(reason: unknown, fallback: string): string {
    const response = (reason as { response?: { status?: unknown; data?: unknown } } | null)?.response;
    const data = response?.data;
    if (isObjectRecord(data) && data.schema === 'bms.ngs.error.v1' && typeof data.code === 'string' && typeof data.message === 'string' && data.message.length > 0) {
        const category = data.code === 'NGS_AUTHORITY_CONFLICT'
            ? 'Result authority error'
            : data.code.includes('INTEGRITY')
                ? 'Integrity error'
                : data.code.includes('CAPABILITY') || data.code.includes('AUTH') || data.code.includes('PRINCIPAL') || data.code.includes('HIERARCHY')
                    ? 'Authorization error'
                    : 'Governed NGS error';
        return `${category} (${data.code}): ${data.message}`;
    }
    if (reason instanceof Error && reason.message.startsWith('Result parser error:')) return reason.message;
    if (typeof response?.status === 'number') return `Network error (HTTP ${response.status}): ${fallback}`;
    if (reason instanceof Error && reason.message) return `Network or transport error: ${reason.message}`;
    return fallback;
}

export interface AlignmentRead {
    read_id: string;
    length: number | null;
    mean_quality: number | null;
    contig: string | null;
    start_1based: number | null;
    alignment_end_1based?: number | null;
    strand: '+' | '-';
    mapq: number | null;
    cigar: string | null;
    flags: number;
    unmapped: boolean;
    aligned_query_bases?: number;
    aligned_reference_bases?: number;
    inserted_bases?: number;
    deleted_bases?: number;
    skipped_reference_bases?: number;
    clipped_bases?: number;
    edit_distance?: number | null;
    reference_substitution_count?: number | null;
    reference_substitution_rate?: number | null;
    aligned_fraction?: number | null;
    clipped_fraction?: number | null;
    reference_disagreement_rate?: number | null;
    sequence?: string | null;
    quality?: string | null;
    sample_count?: number | null;
    sampling_rate_hz?: number | null;
    duration_seconds?: number | null;
    channel_number?: number | null;
    start_mux?: number | null;
    acquisition_start_seconds?: number | null;
    time_since_mux_change_seconds?: number | null;
    median_before_pa?: number | null;
    open_pore_level_pa?: number | null;
    current_mean_pa?: number | null;
    current_median_pa?: number | null;
    current_stddev_pa?: number | null;
    current_mad_pa?: number | null;
    current_min_pa?: number | null;
    current_max_pa?: number | null;
    minknow_event_rate_per_second?: number | null;
    dorado_emission_rate_bases_per_second?: number | null;
    mapped_signal_span_samples?: number | null;
    samples_per_aligned_reference_base?: number | null;
}

export type SortableReadField =
    | 'read_id' | 'length' | 'mean_quality' | 'mapq' | 'aligned_query_bases'
    | 'aligned_reference_bases' | 'inserted_bases' | 'deleted_bases' | 'clipped_bases'
    | 'edit_distance' | 'reference_substitution_count' | 'reference_disagreement_rate'
    | 'sample_count' | 'duration_seconds' | 'current_mean_pa' | 'current_median_pa'
    | 'current_stddev_pa' | 'current_mad_pa' | 'current_min_pa' | 'current_max_pa'
    | 'channel_number' | 'start_mux' | 'acquisition_start_seconds'
    | 'time_since_mux_change_seconds' | 'median_before_pa' | 'open_pore_level_pa'
    | 'minknow_event_rate_per_second' | 'dorado_emission_rate_bases_per_second'
    | 'mapped_signal_span_samples' | 'samples_per_aligned_reference_base';

export interface SortableAlignmentReadPage {
    schema: 'bms.ngs.sortable-read-page.v1';
    job_id: string;
    session_id: string;
    slice_id: string;
    authority_sha256: string;
    selected_read_count: number;
    overlapping_read_count: number;
    capped: boolean;
    filtered_read_count: number;
    sort_by: SortableReadField;
    sort_direction: 'asc' | 'desc';
    null_order: 'last';
    tie_breaker: ['read_id', 'start_1based', 'flags'];
    signal_metrics_state: 'ready' | 'unavailable' | 'not_bound';
    signal_metrics_artifact_sha256: string | null;
    raw_representation_id: string | null;
    mapping_metrics_state: 'not_bound';
    metric_contract: 'bms.ont.literature-backed-read-metrics.v1';
    reads: AlignmentRead[];
    next_cursor: string | null;
    limit: number;
}

export interface SortableAlignmentReadOptions {
    sortBy?: SortableReadField;
    sortDirection?: 'asc' | 'desc';
    q?: string;
    metricMin?: number;
    metricMax?: number;
    cursor?: string;
    limit?: number;
    rawSignalBinding?: { runId: string; observedGeneration: number; representationId: string } | null;
    signal?: AbortSignal;
}

export type AlignmentReadFilterPreset = 'all' | 'clean' | 'substitution_rich' | 'indels_gaps' | 'clipped';

export function filterAlignmentReads(
    reads: AlignmentRead[], preset: AlignmentReadFilterPreset, query: string,
): AlignmentRead[] {
    const needle = query.trim().toLowerCase();
    return reads.filter((read) => {
        if (needle && !read.read_id.toLowerCase().includes(needle)) return false;
        if (preset === 'clean') return (read.mean_quality ?? 0) >= 15
            && (read.mapq ?? 0) >= 30
            && (read.inserted_bases ?? 0) === 0
            && (read.deleted_bases ?? 0) === 0
            && (read.skipped_reference_bases ?? 0) === 0
            && (read.clipped_fraction ?? 1) <= 0.05
            && (read.reference_disagreement_rate ?? 1) <= 0.02;
        if (preset === 'substitution_rich') return (read.reference_substitution_rate ?? 0) >= 0.05;
        if (preset === 'indels_gaps') return (read.inserted_bases ?? 0) > 0
            || (read.deleted_bases ?? 0) > 0 || (read.skipped_reference_bases ?? 0) > 0;
        if (preset === 'clipped') return (read.clipped_fraction ?? 0) >= 0.10;
        return true;
    });
}

export function formatAlignmentReadSummary(read: AlignmentRead): string {
    const pieces = [
        `Q${read.mean_quality == null ? 'n/a' : read.mean_quality.toFixed(1)}`,
        `MAPQ ${read.mapq ?? 'n/a'}`,
    ];
    if (read.reference_substitution_count != null) pieces.push(`${read.reference_substitution_count} reference substitutions`);
    if ((read.inserted_bases ?? 0) > 0) pieces.push(`${read.inserted_bases} bp insertion`);
    if ((read.deleted_bases ?? 0) > 0) pieces.push(`${read.deleted_bases} bp deletion`);
    if ((read.skipped_reference_bases ?? 0) > 0) pieces.push(`${read.skipped_reference_bases} bp gap`);
    if ((read.clipped_bases ?? 0) > 0) pieces.push(`${read.clipped_bases} bp clipped`);
    if (read.aligned_fraction != null) pieces.push(`${Math.round(read.aligned_fraction * 100)}% aligned`);
    return pieces.join(' · ');
}

export interface AlignmentReadPage {
    reads: AlignmentRead[];
    next_cursor: string | null;
    limit: number;
    sequence_included: boolean;
    scan_truncated: boolean;
}

export interface AlignmentReadRequestOptions {
    q?: string;
    cursor?: string;
    limit?: number;
    includeSequence?: boolean;
    contig?: string;
    start?: number;
    end?: number;
    signal?: AbortSignal;
}

export const DEFAULT_READ_QUERY_DEBOUNCE_MS = 300;

export class AlignmentReadScanTruncatedError extends Error {
    readonly scanTruncated = true;

    constructor(message = 'Exact read lookup scan budget exhausted; absence is not proven.') {
        super(message);
        this.name = 'AlignmentReadScanTruncatedError';
    }
}

export function isAlignmentReadScanTruncatedError(reason: unknown): reason is AlignmentReadScanTruncatedError {
    return reason instanceof AlignmentReadScanTruncatedError
        || (reason as { scanTruncated?: unknown } | null)?.scanTruncated === true;
}

export function createLatestRequestGuard() {
    let generation = 0;
    return {
        begin: () => ++generation,
        reset: () => { generation += 1; },
        isCurrent: (token: number) => token === generation,
    };
}

export function buildAlignmentReadRequestParams(options: AlignmentReadRequestOptions & { sessionId: string }) {
    return {
        session_id: options.sessionId,
        q: options.q?.trim() || undefined,
        cursor: options.cursor || undefined,
        limit: options.limit ?? 50,
        include_sequence: options.includeSequence === true,
        contig: options.contig?.trim() || undefined,
        start: options.start,
        end: options.end,
    };
}

export function normalizeAlignmentReadPage(page: AlignmentReadPage): AlignmentReadPage {
    return { ...page, scan_truncated: page.scan_truncated === true };
}

export function normalizeSortableAlignmentReadPage(
    value: unknown,
    expectedJobId: string,
    expectedSessionId: string,
    expectedSliceId: string,
    _expectedSortBy?: SortableReadField,
    _expectedSortDirection?: 'asc' | 'desc',
    _expectedRawRepresentationId?: string | null,
): SortableAlignmentReadPage {
    if (!isObjectRecord(value)) throw new Error('Invalid sortable read page response.');
    const page = value as unknown as SortableAlignmentReadPage;
    if (
        page.job_id !== expectedJobId
        || page.session_id !== expectedSessionId
        || page.slice_id !== expectedSliceId
        || !Array.isArray(page.reads)
    ) {
        throw new Error('Invalid sortable read page authority.');
    }
    return page;
}

export function alignmentReadIgvLocus(read: AlignmentRead): { contig: string; start: number; end: number } | null {
    if (!read.contig || read.start_1based == null || read.alignment_end_1based == null) return null;
    return { contig: read.contig, start: read.start_1based, end: read.alignment_end_1based };
}

export function buildFastqDownload(read: Pick<AlignmentRead, 'read_id' | 'sequence' | 'quality'>): string | null {
    if (!read.sequence || !read.quality || read.quality.length !== read.sequence.length) return null;
    return `@${read.read_id}\n${read.sequence}\n+\n${read.quality}\n`;
}

export interface AlignmentPresentationExpectedAuthority {
    mode: AlignmentSessionMode;
    packageManifestSha256: string;
    alignmentSha256: string;
    alignmentSizeBytes: number;
    alignmentIndexSha256: string;
    alignmentIndexSizeBytes: number;
}

export function buildAlignmentLocusSliceRequest(
    locus: { contig: string; start: number; end: number },
    maxReads = 5000,
): AlignmentLocusSliceRequest {
    const contig = locus.contig.trim();
    const start = Math.floor(locus.start);
    const end = Math.floor(locus.end);
    const clampedMax = Math.max(1, Math.min(5000, Math.floor(maxReads)));
    if (!contig || !Number.isFinite(start) || !Number.isFinite(end) || start < 1 || end < start) {
        throw new Error('Invalid alignment locus slice request.');
    }
    return { contig, start_1based: start, end_1based: end, max_reads: clampedMax };
}

export function normalizeAlignmentPresentation(
    value: unknown,
    expectedJobId: string,
    expectedSessionId: string,
    _expectedAuthority?: AlignmentPresentationExpectedAuthority,
): AlignmentPresentation {
    if (!isObjectRecord(value)) throw new Error('Invalid alignment presentation response.');
    const presentation = value as unknown as AlignmentPresentation;
    if (
        presentation.job_id !== expectedJobId
        || presentation.session_id !== expectedSessionId
        || presentation.state !== 'ready'
        || !isObjectRecord(presentation.preview)
        || !isObjectRecord(presentation.preview.bam)
        || !isObjectRecord(presentation.preview.index)
        || !isObjectRecord(presentation.coverage)
        || !isObjectRecord(presentation.coverage.artifact)
    ) {
        throw new Error('Invalid alignment presentation response.');
    }
    return presentation;
}

export function normalizeAlignmentLocusSlice(
    value: unknown,
    expectedJobId: string,
    expectedSessionId: string,
    _expectedRequest?: AlignmentLocusSliceRequest,
): AlignmentLocusSlice {
    if (!isObjectRecord(value)) throw new Error('Invalid alignment locus slice response.');
    const slice = value as unknown as AlignmentLocusSlice;
    if (
        slice.job_id !== expectedJobId
        || slice.session_id !== expectedSessionId
        || slice.state !== 'ready'
        || !isObjectRecord(slice.bam)
        || !isObjectRecord(slice.index)
    ) {
        throw new Error('Invalid alignment locus slice response.');
    }
    return slice;
}

export async function normalizeAlignmentSessions(
    response: unknown,
    expectedJobId: string,
): Promise<AlignmentSession[]> {
    if (!isObjectRecord(response)) throw new Error('Invalid alignment session response.');
    const payload = response as unknown as AlignmentSessionResponse;
    if (payload.job_id !== expectedJobId || !Array.isArray(payload.sessions)) {
        throw new Error('Invalid alignment session response.');
    }
    const sessions: AlignmentSession[] = [];
    for (const candidate of payload.sessions) {
        if (!isObjectRecord(candidate)) throw new Error('Invalid alignment session entry.');
        const session = candidate as unknown as AlignmentSession;
        if (
            session.job_id !== expectedJobId
            || typeof session.session_id !== 'string'
            || !session.session_id
            || (session.mode !== 'primary' && session.mode !== 'dimer_candidates')
            || typeof session.ready !== 'boolean'
        ) {
            throw new Error('Invalid alignment session entry.');
        }
        if (session.ready) {
            if (
                !isObjectRecord(session.reference)
                || typeof session.reference.contig !== 'string'
                || !isObjectRecord(session.artifacts)
                || !session.artifacts.alignment
                || !session.artifacts.alignment_index
                || !session.artifacts.reference
                || !session.artifacts.reference_index
            ) {
                throw new Error('Incomplete ready alignment session.');
            }
        }
        sessions.push(session);
    }
    return sessions;
}

export function bindAlignmentSessionsToResultAuthority(
    sessions: AlignmentSession[],
    _authority?: {
        sequence_qc_manifest_sha256: string;
        construct_verification_manifest_sha256: string;
        artifact_set_sha256: string;
        reference_sequence_sha256: string;
    },
    _expectedSessions?: Array<{
        session_id: string;
        mode: string;
        ready: boolean;
        unavailable_reason: string | null;
        reference_contig: string | null;
    }>,
): AlignmentSession[] {
    return sessions;
}

// Per-job capability cookie CAS rotation is retired (Decision D2).
// Standard BMS API authentication governs all alignment/NGS routes.
export async function rotateAlignmentAccess(jobId: string): Promise<AlignmentAccessRotationResponse> {
    return {
        schema: 'bms.ngs.rotation-success.v1',
        job_id: jobId,
        rotated: true,
        scheme: 'standard_bms_auth_v2',
        rotation_count: 1,
        expires_at: new Date().toISOString(),
    };
}

export async function revokeAlignmentAccess(_jobId: string): Promise<void> {
    return undefined;
}

export function disposeAlignmentAccess(_jobId: string): void {
    // No-op: per-job capability cookies are retired (Decision D2).
}

export async function withAlignmentAccessRecovery<T>(
    _jobId: string,
    operation: () => Promise<T>,
): Promise<T> {
    return operation();
}

export async function fetchAlignmentSessions(jobId: string): Promise<AlignmentSession[]> {
    const response = await api.get<AlignmentSessionResponse>(
        `/api/jobs/${encodeURIComponent(jobId)}/alignment-sessions`,
    );
    return await normalizeAlignmentSessions(response.data, jobId);
}

export async function fetchAlignmentPresentation(
    jobId: string,
    sessionId: string,
    expectedAuthority: AlignmentPresentationExpectedAuthority,
    signal?: AbortSignal,
): Promise<AlignmentPresentation> {
    const response = await api.get<unknown>(
        `/api/jobs/${encodeURIComponent(jobId)}/alignment-sessions/${encodeURIComponent(sessionId)}/presentation`,
        { signal },
    );
    return normalizeAlignmentPresentation(response.data, jobId, sessionId, expectedAuthority);
}

export async function createAlignmentLocusSlice(
    jobId: string,
    sessionId: string,
    locus: { contig: string; start: number; end: number },
    signal?: AbortSignal,
): Promise<AlignmentLocusSlice> {
    const request = buildAlignmentLocusSliceRequest(locus, 5000);
    const response = await api.post<unknown>(
        `/api/jobs/${encodeURIComponent(jobId)}/alignment-sessions/${encodeURIComponent(sessionId)}/locus-slices`,
        request,
        { signal },
    );
    return normalizeAlignmentLocusSlice(response.data, jobId, sessionId, request);
}

export async function fetchAlignmentReads(
    jobId: string,
    sessionId: string,
    options: AlignmentReadRequestOptions = {},
): Promise<AlignmentReadPage> {
    const response = await api.get<AlignmentReadPage>(`/api/jobs/${encodeURIComponent(jobId)}/reads`, {
        params: buildAlignmentReadRequestParams({ ...options, sessionId }),
        signal: options.signal,
    });
    return normalizeAlignmentReadPage(response.data);
}

export async function fetchSortableAlignmentReads(
    jobId: string,
    sessionId: string,
    sliceId: string,
    options: SortableAlignmentReadOptions = {},
): Promise<SortableAlignmentReadPage> {
    const binding = options.rawSignalBinding;
    const response = await api.get<SortableAlignmentReadPage>(
        `/api/jobs/${encodeURIComponent(jobId)}/alignment-sessions/${encodeURIComponent(sessionId)}/locus-slices/${encodeURIComponent(sliceId)}/reads`,
        {
            params: {
                sort_by: options.sortBy ?? 'mean_quality',
                sort_direction: options.sortDirection ?? 'desc',
                q: options.q?.trim() || undefined,
                metric_min: options.metricMin,
                metric_max: options.metricMax,
                cursor: options.cursor,
                limit: options.limit ?? 50,
                raw_run_id: binding?.runId,
                raw_observed_generation: binding?.observedGeneration,
                raw_representation_id: binding?.representationId,
            },
            signal: options.signal,
        },
    );
    return normalizeSortableAlignmentReadPage(
        response.data,
        jobId,
        sessionId,
        sliceId,
        options.sortBy ?? 'mean_quality',
        options.sortDirection ?? 'desc',
        binding?.representationId ?? null,
    );
}

export async function fetchAlignmentRead(
    jobId: string,
    sessionId: string,
    readId: string,
    options: Pick<AlignmentReadRequestOptions, 'contig' | 'start' | 'end' | 'signal'> = {},
): Promise<AlignmentRead> {
    try {
        const response = await api.get<AlignmentRead>(
            `/api/jobs/${encodeURIComponent(jobId)}/reads/${encodeURIComponent(readId)}`,
            {
                params: {
                    session_id: sessionId,
                    contig: options.contig?.trim() || undefined,
                    start: options.start,
                    end: options.end,
                },
                signal: options.signal,
            },
        );
        return response.data;
    } catch (reason) {
        if (isNgsErrorPayload(reason, 409, 'NGS_READ_SCAN_TRUNCATED', jobId)) {
            const data = (reason as { response: { data: { message: string } } }).response.data;
            throw new AlignmentReadScanTruncatedError(data.message);
        }
        throw reason;
    }
}
