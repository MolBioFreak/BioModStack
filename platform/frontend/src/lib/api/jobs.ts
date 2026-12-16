import axios from 'axios';
import { submissionExecutionPolicy } from '../executionPolicy';
import { api } from './http';
import { apiData, jobLaunchContextConfig, selectedExecutionTargetForSubmission } from './httpInternal';
import type { ComponentCheckpointDecision, ConcurrencyLimitsResponse, DeleteReviewFilterSetResponse, ExecutionPlacement, ExecutionStage, ForceRunResponse, Job, JobLogs, ModelIntegrationConfig, MsaCacheInfo, QueueStats, QueuedJob, SaveReviewFilterSetRequest, SaveReviewFilterSetResponse } from './typesJobs';

export const assertLocalOnlySubmission = (launcher: string): void => {
    if (selectedExecutionTargetForSubmission()) {
        throw new Error(`${launcher} does not support remote placement. Choose Local before submission.`);
    }
};

// Detail-only wire defaults omitted by summary rows (GET /api/jobs?summary=true).
const withSummaryDefaults = (job: Job): Job => Object.assign({
    source_structure: null, sequence_design: null, binder_round: null,
    params: {}, requested_design_count: null, source_selection_manifest_path: null,
    selected_loop_scope: null, provenance: null, saved_selection_sets: null,
    assigned_gpu: null, vram_estimate_mb: null, stage_outputs: {},
    awaiting_payload: {}, decision_history: [], launch_context_id: null,
    launch_context_binding: null, return_uri: null,
    result_summary: {
        stage_id: null, state: 'unavailable', partial: false,
        requested_count: null, generated_count: null, rejected_count: null,
        failed_count: null, unevaluable_count: null,
        expected_publication_count: null, persisted_count: null,
        reason: null, dispositions: null,
    },
}, job);

/** One Recent Jobs row: a whole batch, an adjacent `__mN` name family, or a single job. */
export interface JobGroup {
    key: string;
    kind: 'batch' | 'family' | 'job';
    name: string;
    batch_id: string | null;
    job_count: number;
    status_counts: Partial<Record<Job['status'], number>>;
    design_count: number;
    native_result_count: number;
    /** Whole-group output total, counted like getBatchJobOutputSummary. */
    output_count: number;
    output_kind: 'design' | 'native result' | 'frustration result';
    created_at: string;
    mode: string;
    model_id: string;
    job_ids: string[] | null;
    job: Job | null;
}

export interface JobGroupPage {
    groups: JobGroup[];
    total_groups: number;
    total_jobs: number;
    offset: number;
    limit: number;
}

export const fetchJobGroups = async (params: {
    status?: string;
    q?: string;
    exclude_ngs?: boolean;
    exclude_alignments?: boolean;
    limit?: number;
    offset?: number;
}, signal?: AbortSignal) => {
    const response = await api.get<JobGroupPage>('/api/jobs/groups', { signal, timeout: 10_000, params });
    response.data = {
        ...response.data,
        groups: response.data.groups.map(group => group.job ? { ...group, job: withSummaryDefaults(group.job) } : group),
    };
    return response;
};

export const fetchJobs = async (params?: {
    status?: string;
    q?: string;
    model_id?: string;
    model_ids?: string[];
    q_ignore_case_id?: boolean;
    mode?: string;
    limit?: number;
    offset?: number;
    include_children?: boolean;
    summary?: boolean;
    exclude_ngs?: boolean;
    exclude_alignments?: boolean;
    exclude_cancelled?: boolean;
    batch_id?: string;
    job_ids?: string[];
}, previous?: { data: { jobs: Job[]; total: number }; headers: Record<string, unknown> }, signal?: AbortSignal) => {
    const etag = previous?.headers.etag;
    const response = await api.get<{ jobs: Job[]; total: number }>('/api/jobs', {
        signal, timeout: 10_000,
        paramsSerializer: { indexes: null },
        params: {
            ...params,
            limit: Math.min(500, Math.max(1, params?.limit ?? 100)),
            summary: params?.summary ?? true,
        },
        headers: typeof etag === 'string' ? { 'If-None-Match': etag } : undefined,
        validateStatus: status => (status >= 200 && status < 300) || (status === 304 && !!previous),
    });
    // The validator and payload belong to the caller's exact query entry.
    // Keep ordinary auth/network failures rejected, never serve stale-on-error.
    if (response.status === 304 && previous) return { ...response, data: previous.data };
    if (params?.summary ?? true) {
        // Detail-only wire defaults are omitted by the bounded owner. Keep the
        // established Job consumer shape, without another cache or detail read.
        response.data = { ...response.data, jobs: response.data.jobs.map(withSummaryDefaults) };
    }
    return response;
};

export const fetchJobById = (id: string) => api.get<Job>(`/api/jobs/${id}`);

export const cancelJob = (id: string) => api.delete(`/api/jobs/${id}`);

export const deleteJobPermanently = (id: string) => api.delete<{
    message: string;
    job_id: string;
    children_deleted: number;
    directories_deleted: string[];
}>(`/api/jobs/${id}/permanent`);

export const resubmitJob = (id: string) => api.post<{
    message: string;
    original_job_id: string;
    new_job_id: string;
    new_job_name: string;
}>(`/api/jobs/${id}/resubmit`);

/** Snapshot placement once; explicit Local and saved policy always win. */
export const prepareExecutionPlacement = <T extends object>(request: T & ExecutionPlacement): T & Required<ExecutionPlacement> => ({
    ...request,
    execution_target_id: request.execution_target_id === undefined
        ? selectedExecutionTargetForSubmission() : request.execution_target_id,
    execution_policy: request.execution_policy ?? submissionExecutionPolicy(),
});

export const prepareJobSubmission = (jobData: Partial<Job>, options: { launchContext?: boolean } = {}): Partial<Job> => {
    const useLaunchContext = options.launchContext !== false;
    const launchContextId = typeof window !== 'undefined' && useLaunchContext
        ? new URLSearchParams(window.location.search).get('launch_context_id')
        : null;
    const targetedJobData = prepareExecutionPlacement(jobData);
    const payload = launchContextId && !targetedJobData.launch_context_id
        ? { ...targetedJobData, launch_context_id: launchContextId }
        : targetedJobData;
    return payload;
};

export const previewJobExecutionPlan = (jobData: Partial<Job>, options: { launchContext?: boolean } = {}) =>
    api.post<import('../../components/ExecutionPlanApproval').ExecutionPlanPreview>(
        '/api/jobs/execution-plan/preview', jobData, jobLaunchContextConfig(jobData, options));

export class ExecutionPlanCancelled extends Error {
    constructor() { super('Execution-plan approval cancelled'); }
}

async function approveJobExecutionPlan(payload: Partial<Job>, options: { launchContext?: boolean } = {}): Promise<Partial<Job>> {
    if (payload.execution_target_id && !payload.execution_plan_approval) {
        const preview = (await previewJobExecutionPlan(payload, options)).data;
        if (typeof preview?.approval_digest !== 'string' || !/^[0-9a-f]{64}$/.test(preview.approval_digest)
            || preview.request?.model_id !== payload.model_id || preview.request?.mode !== payload.mode
            || preview.request?.execution_target_id !== payload.execution_target_id) {
            throw new Error('Execution-plan preview does not bind this request; refresh the preview and review it again.');
        }
        const { reviewExecutionPlan } = await import('../../components/ExecutionPlanApproval');
        if (!await reviewExecutionPlan(preview)) throw new ExecutionPlanCancelled();
        // Selected-source preview retains the input. Submit that exact request,
        // not the original source reference that would acquire it a second time.
        return { ...payload, ...(payload.source_structure ? preview.request : {}),
            execution_plan_approval: preview.approval_digest };
    }
    return payload;
}

export const submitJob = async (jobData: Partial<Job>, options: { launchContext?: boolean } = {}) => {
    // Freeze the reviewed science and placement even if a form changes while the
    // operator reads the preview. All existing browser launchers share this path.
    const payload = await approveJobExecutionPlan(structuredClone(prepareJobSubmission(jobData, options)), options);
    return api.post('/api/jobs', payload, jobLaunchContextConfig(payload, options));
};

export const completeCurrentLaunchContext = async (responseData: unknown): Promise<string | null> => {
    const data = responseData && typeof responseData === 'object'
        ? responseData as Record<string, unknown>
        : {};
    const directReturn = data.return_uri;
    if (typeof directReturn === 'string' && directReturn.startsWith('/') && !directReturn.startsWith('//')) {
        return directReturn;
    }
    const launchContextId = typeof window !== 'undefined'
        ? new URLSearchParams(window.location.search).get('launch_context_id')
        : null;
    const launchedJob = data.launched_job && typeof data.launched_job === 'object'
        ? data.launched_job as Record<string, unknown>
        : null;
    const jobId = typeof data.id === 'string'
        ? data.id
        : typeof data.job_id === 'string'
            ? data.job_id
            : typeof launchedJob?.id === 'string'
                ? launchedJob.id
                : null;
    if (!launchContextId || !jobId) return null;
    const binding = await api.post<{ return_uri: string }>(
        `/api/launch-contexts/${encodeURIComponent(launchContextId)}/bind`,
        { job_id: jobId },
    );
    const returnUri = binding.data.return_uri;
    return typeof returnUri === 'string' && returnUri.startsWith('/') && !returnUri.startsWith('//')
        ? returnUri
        : null;
};

/** Prepared selections are an operator action, not execution approval. */
export async function submitPreparedJobAction<T>(
    action: () => Promise<import('axios').AxiosResponse<T>>,
    submitApproved?: (request: Partial<Job>) => Promise<import('axios').AxiosResponse<T>>,
    options: { launchContext?: boolean } = {},
) {
    try {
        return await action();
    } catch (error) {
        if (!axios.isAxiosError(error) || error.response?.status !== 409) throw error;
        const detail = error.response.data?.detail;
        if (detail?.code !== 'remote_prepared_job_review_required'
                || !detail.job_request?.execution_target_id || detail.job_request.execution_plan_approval) throw error;
        // Native request owners such as Shape must bind their own row during insertion.
        if (submitApproved) return submitApproved(await approveJobExecutionPlan(structuredClone(detail.job_request), options));
        // Never repeat the mutation endpoint: review and submit the exact
        // once-prepared request through the ordinary shared canonical path.
        const submitted = await submitJob(detail.job_request, { launchContext: false });
        return { ...submitted, data: { ...detail.response_context,
            launched_job: submitted.data, launched_jobs: [submitted.data],
            new_job_id: submitted.data.id, new_job_name: submitted.data.name,
        } as T };
    }
}

export const saveReviewFilterSet = (jobId: string, request: SaveReviewFilterSetRequest) =>
    api.post<SaveReviewFilterSetResponse>(`/api/jobs/${jobId}/review-filter-sets`, request);

export const deleteReviewFilterSet = (jobId: string, filterSetId: string) =>
    api.delete<DeleteReviewFilterSetResponse>(`/api/jobs/${jobId}/review-filter-sets/${filterSetId}`);

export const fetchMsaCacheInfo = (sequence: string) =>
    api.get<MsaCacheInfo>('/api/msa/cache-info', { params: { sequence } });

export const fetchJobLogs = (jobId: string): Promise<{ data: JobLogs }> => {
    return api.get<JobLogs>(`/api/jobs/${jobId}/logs`);
};

export const fetchJobStages = (jobId: string) => {
    return api.get<{
        job_id: string;
        mode: string;
        execution_stages?: ExecutionStage[];
        all_stages: string[];
        current_stage: string | null;
        completed_stages: string[];
        stage_outputs: Record<string, string[]>;
        can_resume: boolean;
    }>(`/api/jobs/${jobId}/stages`);
};

export const continueComponentCheckpoint = (jobId: string, request: ComponentCheckpointDecision) =>
    submitPreparedJobAction(() => api.post<{ job_id?: string; new_job_id?: string; state?: string; message?: string }>(
        `/api/jobs/${encodeURIComponent(jobId)}/resume`, structuredClone(request)));

export const resumeJob = (
    jobId: string,
    fromStage?: string,
    paramOverrides?: Record<string, unknown>,
    nameSuffix?: string,
    executionTargetId?: string | null,
) => {
    const hasOverrides = !!paramOverrides && Object.keys(paramOverrides).length > 0;
    const hasNameSuffix = !!nameSuffix && nameSuffix.trim().length > 0;
    const requestBody = (hasOverrides || hasNameSuffix || executionTargetId !== undefined)
        ? {
            ...(executionTargetId !== undefined ? { execution_target_id: executionTargetId } : {}),
            ...(hasOverrides ? { param_overrides: paramOverrides } : {}),
            ...(hasNameSuffix ? { name_suffix: nameSuffix } : {}),
        }
        : null;

    return submitPreparedJobAction(() => api.post<{
        message: string;
        original_job_id: string;
        new_job_id: string;
        new_job_name: string;
        resume_from_stage: string;
        resume_stage_mode?: string;
        resume_stage_note?: string;
        preserved_stages: string[];
        applied_overrides?: string[];
    }>(`/api/jobs/${jobId}/resume`, requestBody, { params: { from_stage: fromStage } }));
};

export const fetchModels = (category?: string, signal?: AbortSignal, compact = false) =>
    api.get<UntypedApiValue[]>('/api/models', { params: { category, ...(compact ? { compact: true } : {}) }, signal, timeout: 10_000 });

export const fetchModelById = (id: string, signal?: AbortSignal) =>
    api.get<UntypedApiValue>(`/api/models/${id}`, { signal, timeout: 10_000 });

export const fetchModelIntegration = (id: string) =>
    api.get<ModelIntegrationConfig>(`/api/models/${id}/integration`);

export const fetchFiles = (path: string = '/') =>
    api.get<UntypedApiValue>('/api/files/browse', { params: { path } });

export const fetchTemplates = () =>
    api.get<UntypedApiValue[]>('/api/templates');

export const fetchTemplateById = (id: string) =>
    api.get<UntypedApiValue>(`/api/templates/${id}`);

export const fetchInputPresets = (type: string) =>
    api.get<UntypedApiValue[]>('/api/inputs/presets', { params: { type } });

export const fetchStandardPaths = () =>
    api.get<UntypedApiValue>('/api/inputs/paths');

export const fetchPresetDirectories = () =>
    api.get<UntypedApiValue[]>('/api/inputs/preset-directories');

export const pullRemoteJobResults = (jobId: string) =>
    api.post<Job>(`/api/jobs/${encodeURIComponent(jobId)}/remote-results/pull`);

export const pullRemoteJobDiagnostics = (jobId: string) =>
    api.post<Job>(`/api/jobs/${encodeURIComponent(jobId)}/remote-diagnostics/pull`);

export const fetchQueue = (status?: string, signal?: AbortSignal) =>
    api.get<QueuedJob[]>('/api/queue', { params: { status }, signal, timeout: 10_000 });

export const fetchQueueStats = () =>
    api.get<QueueStats>('/api/queue/stats');

export const pauseQueueJob = (jobId: string) =>
    api.post(`/api/queue/${jobId}/pause`);

export const resumeQueueJob = (jobId: string) =>
    api.post(`/api/queue/${jobId}/resume`);

export const cancelQueueJob = (jobId: string) =>
    api.delete(`/api/queue/${jobId}`);

export const pinQueueJob = (jobId: string, gpuId: number | null) =>
    api.post(`/api/queue/${jobId}/pin`, { gpu_id: gpuId });

export const setQueueJobPriority = (jobId: string, priority: number) =>
    api.post(`/api/queue/${jobId}/priority`, { priority });

export const retryQueueJob = (jobId: string) =>
    api.post(`/api/queue/${jobId}/retry`);

export const cancelAllQueuedJobs = () =>
    api.delete('/api/queue/clear-all');

export const fetchCancelledJobs = (limit: number = 20, signal?: AbortSignal) =>
    api.get<QueuedJob[]>('/api/queue/cancelled', { params: { limit }, signal, timeout: 10_000 });

export const killActiveNextflowJobs = () =>
    api.post('/api/queue/kill-active');

export const forceLaunchQueueJob = (jobId: string, gpuId: number) =>
    api.post(`/api/queue/${jobId}/force-launch`, { gpu_id: gpuId });

export const forceRunJob = (jobId: string, gpuId?: number) =>
    api.post<ForceRunResponse>(`/api/system/force-run/${jobId}`, { gpu_id: gpuId ?? null });

export const getConcurrencyLimits = () =>
    api.get<ConcurrencyLimitsResponse>('/api/system/concurrency-limits');

export const setConcurrencyLimit = (modelType: string, limit: number | null) =>
    api.put('/api/system/concurrency-limits', { model_type: modelType, limit });

export const deleteConcurrencyLimit = (modelType: string) =>
    api.delete(`/api/system/concurrency-limits/${modelType}`);

export const fetchFullJob = (jobId: string) =>
    apiData(api.get<Job>(`/api/jobs/${encodeURIComponent(jobId)}`));
