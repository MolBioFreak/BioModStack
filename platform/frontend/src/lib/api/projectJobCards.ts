import { api } from './http';
import type { ExecutionPlanPreview } from '../../components/ExecutionPlanApproval';

export type ProjectJobCardState = 'draft' | 'staged' | 'template';
export type ProjectJobCardPayloadKind = 'core_job' | 'md_intent' | 'cm_request';
export type ProjectJobCardEffectiveState =
    | 'draft'
    | 'staged'
    | 'template'
    | 'queued'
    | 'preparing'
    | 'running'
    | 'awaiting_input';

export interface ProjectJobCardExecutionPolicy {
    remote_result_policy: 'manual' | 'automatic' | 'automatic_with_fallback' | 'auto_return' | string;
}

export interface ProjectJobCardActiveJob {
    id: string;
    name: string;
    status: string;
    queue_status: string;
    remote_state: string | null;
    paused: boolean;
    assigned_gpu: number | null;
    execution_target_id: string | null;
    created_at: string | null;
    started_at: string | null;
    completed_at: string | null;
    error_message: string | null;
    open_href: string;
}

export interface ProjectJobCardSummaryField {
    key: string;
    label: string;
    value: string;
    span?: 1 | 2;
}

export interface ProjectJobCard {
    id: string;
    project_id: string | null;
    experiment_id: string | null;
    name: string;
    description: string | null;
    card_state: ProjectJobCardState;
    effective_state: ProjectJobCardEffectiveState;
    last_run_status: string | null;
    can_unqueue: boolean;
    is_ready: boolean;
    payload_kind: ProjectJobCardPayloadKind;
    model_id: string;
    mode: string;
    native_route: string;
    editor_state: Record<string, unknown>;
    submission_payload: Record<string, unknown>;
    settings_summary: ProjectJobCardSummaryField[];
    execution_target_id: string | null;
    execution_policy: ProjectJobCardExecutionPolicy;
    pinned_gpu: number | null;
    queue_position: number | null;
    source_template_id: string | null;
    source_job_id: string | null;
    source_setup_context_id: string | null;
    active_job_id: string | null;
    active_job: ProjectJobCardActiveJob | null;
    run_history_job_ids: string[];
    created_at: string | null;
    updated_at: string | null;
}

export interface ProjectJobCardTypeGroup {
    model_id: string;
    mode: string | null;
    label: string;
    staged_count: number;
    total_count: number;
}

export interface ProjectJobCardLocalGpu {
    index: number;
    name: string;
    memory_total_mb: number | null;
}

export interface ProjectJobCardRemoteTarget {
    id: string;
    label: string;
    provider: string;
    gpu_name: string | null;
    gpu_count: number;
    gpus?: Array<{ index: number; name?: string | null }>;
    ready: boolean;
    phase: string | null;
}

export interface ProjectJobCardUnimportedSetup {
    setup_context_id: string;
    label: string;
    capability_id: string;
    updated_at: string | null;
}

export interface ProjectExternalActiveJob {
    job_id: string;
    name: string;
    model_id: string;
    mode: string;
    type_label: string;
    status: string;
    queue_status: string;
    effective_state: ProjectJobCardEffectiveState;
    batch_id: string | null;
    batch_name: string | null;
    experiment_id: string | null;
    experiment_name: string | null;
    setup_context_id: string | null;
    execution_target_id: string | null;
    execution_target_label: string;
    settings_summary: ProjectJobCardSummaryField[];
    created_at: string | null;
    open_href: string;
    can_recall_to_staged: boolean;
}

export interface ProjectJobCardsListResponse {
    project_id: string;
    cards: ProjectJobCard[];
    type_groups: ProjectJobCardTypeGroup[];
    targets: {
        local_gpus: ProjectJobCardLocalGpu[];
        remote_targets: ProjectJobCardRemoteTarget[];
    };
    unimported_setups: ProjectJobCardUnimportedSetup[];
    external_active_jobs?: ProjectExternalActiveJob[];
}

export interface AdoptActiveJobsRequest {
    job_ids?: string[];
    recall_to_staged?: boolean;
}

export interface AdoptActiveJobsResponse {
    project_id: string;
    adopted_count: number;
    recalled_count: number;
    skipped: Array<{ job_id: string; name?: string | null; detail: string }>;
    cards: ProjectJobCard[];
}

export interface CreateProjectJobCardRequest {
    name?: string;
    description?: string | null;
    experiment_id?: string | null;
    card_state?: ProjectJobCardState;
    payload_kind?: ProjectJobCardPayloadKind;
    model_id?: string;
    mode?: string;
    native_route?: string;
    editor_state?: Record<string, unknown>;
    submission_payload?: Record<string, unknown>;
    execution_target_id?: string | null;
    execution_policy?: ProjectJobCardExecutionPolicy;
    pinned_gpu?: number | null;
    is_ready?: boolean;
    from_card_id?: string | null;
    from_template_id?: string | null;
    global_template?: boolean;
}

export interface UpdateProjectJobCardRequest {
    name?: string;
    description?: string | null;
    experiment_id?: string | null;
    card_state?: ProjectJobCardState;
    payload_kind?: ProjectJobCardPayloadKind;
    model_id?: string;
    mode?: string;
    native_route?: string;
    editor_state?: Record<string, unknown>;
    submission_payload?: Record<string, unknown>;
    execution_target_id?: string | null;
    execution_policy?: ProjectJobCardExecutionPolicy;
    pinned_gpu?: number | null;
    queue_position?: number | null;
    is_ready?: boolean;
}

export interface DispatchSelectorRequest {
    card_ids?: string[];
    by_model_id?: string;
    by_mode?: string | null;
    override_target?: boolean;
    execution_target_id?: string | null;
    execution_policy?: ProjectJobCardExecutionPolicy | null;
    pinned_gpu?: number | null;
    batch_name?: string | null;
}

export interface DispatchPreviewCardItem {
    card_id: string;
    name: string;
    payload_kind: ProjectJobCardPayloadKind;
    model_id: string;
    mode: string;
    effective_target_id: string | null;
    requires_approval: boolean;
    approval_digest: string | null;
    admissible: boolean;
    blockers: Array<{ reason: string }>;
    preview: ExecutionPlanPreview | Record<string, unknown> | null;
    approved_request: Record<string, unknown> | null;
}

export interface DispatchPreviewResponse {
    project_id: string;
    cards: DispatchPreviewCardItem[];
    requires_approval: boolean;
    all_admissible: boolean;
}

export interface DispatchCardsRequest extends DispatchSelectorRequest {
    approvals?: Record<string, string>;
    approved_requests?: Record<string, Record<string, unknown>>;
}

export interface DispatchSubmittedItem {
    card_id: string;
    job_id: string;
    name: string;
    model_id: string;
    mode: string;
    execution_target_id: string | null;
    status: string;
    open_href: string;
}

export interface DispatchFailedItem {
    card_id: string;
    name: string;
    detail: string;
}

export interface DispatchCardsResponse {
    project_id: string;
    batch_id: string;
    batch_name: string;
    submitted: DispatchSubmittedItem[];
    failed: DispatchFailedItem[];
}

export interface SaveJobAsCardRequest {
    project_id: string;
    experiment_id?: string | null;
    name?: string | null;
    description?: string | null;
    card_state?: ProjectJobCardState;
}

export interface ImportSetupsRequest {
    setup_context_ids?: string[];
    card_state?: 'draft' | 'staged';
}

export interface ImportSetupsResponse {
    project_id: string;
    imported_count: number;
    skipped_count: number;
    cards: ProjectJobCard[];
}

export const listProjectJobCards = async (projectId: string, signal?: AbortSignal): Promise<ProjectJobCardsListResponse> => {
    const { data } = await api.get<ProjectJobCardsListResponse>(`/api/projects/${encodeURIComponent(projectId)}/job-cards`, { signal });
    return data;
};

export const getProjectJobCard = async (projectId: string, cardId: string, signal?: AbortSignal): Promise<ProjectJobCard> => {
    const { data } = await api.get<ProjectJobCard>(`/api/projects/${encodeURIComponent(projectId)}/job-cards/${encodeURIComponent(cardId)}`, { signal });
    return data;
};

export const createProjectJobCard = async (projectId: string, payload: CreateProjectJobCardRequest): Promise<ProjectJobCard> => {
    const { data } = await api.post<ProjectJobCard>(`/api/projects/${encodeURIComponent(projectId)}/job-cards`, payload);
    return data;
};

export const updateProjectJobCard = async (
    projectId: string,
    cardId: string,
    payload: UpdateProjectJobCardRequest,
): Promise<ProjectJobCard> => {
    const { data } = await api.patch<ProjectJobCard>(`/api/projects/${encodeURIComponent(projectId)}/job-cards/${encodeURIComponent(cardId)}`, payload);
    return data;
};

export const reorderProjectJobCards = async (projectId: string, cardIds: string[]): Promise<ProjectJobCard[]> => {
    const { data } = await api.post<ProjectJobCard[]>(`/api/projects/${encodeURIComponent(projectId)}/job-cards/reorder`, { card_ids: cardIds });
    return data;
};

export const deleteProjectJobCard = async (projectId: string, cardId: string): Promise<{ deleted: boolean; card_id: string }> => {
    const { data } = await api.delete<{ deleted: boolean; card_id: string }>(`/api/projects/${encodeURIComponent(projectId)}/job-cards/${encodeURIComponent(cardId)}`);
    return data;
};

export const importProjectWorkflowSetups = async (
    projectId: string,
    payload: ImportSetupsRequest = {},
): Promise<ImportSetupsResponse> => {
    const { data } = await api.post<ImportSetupsResponse>(`/api/projects/${encodeURIComponent(projectId)}/job-cards/import-setups`, payload);
    return data;
};

export const previewProjectJobCardsDispatch = async (
    projectId: string,
    payload: DispatchSelectorRequest,
): Promise<DispatchPreviewResponse> => {
    const { data } = await api.post<DispatchPreviewResponse>(`/api/projects/${encodeURIComponent(projectId)}/job-cards/dispatch/preview`, payload);
    return data;
};

export const dispatchProjectJobCards = async (
    projectId: string,
    payload: DispatchCardsRequest,
    idempotencyKey?: string,
): Promise<DispatchCardsResponse> => {
    const { data } = await api.post<DispatchCardsResponse>(
        `/api/projects/${encodeURIComponent(projectId)}/job-cards/dispatch`,
        payload,
        idempotencyKey ? { headers: { 'Idempotency-Key': idempotencyKey } } : undefined,
    );
    return data;
};

export const unqueueProjectJobCard = async (
    projectId: string,
    cardId: string,
    restoreState: 'staged' | 'draft' = 'staged',
): Promise<ProjectJobCard> => {
    const { data } = await api.post<ProjectJobCard>(
        `/api/projects/${encodeURIComponent(projectId)}/job-cards/${encodeURIComponent(cardId)}/unqueue`,
        { restore_state: restoreState },
    );
    return data;
};

export const saveJobAsProjectCard = async (jobId: string, payload: SaveJobAsCardRequest): Promise<ProjectJobCard> => {
    const { data } = await api.post<ProjectJobCard>(`/api/jobs/${encodeURIComponent(jobId)}/save-as-card`, payload);
    return data;
};

export const adoptProjectActiveJobs = async (
    projectId: string,
    payload: AdoptActiveJobsRequest = {},
): Promise<AdoptActiveJobsResponse> => {
    const { data } = await api.post<AdoptActiveJobsResponse>(
        `/api/projects/${encodeURIComponent(projectId)}/job-cards/adopt-active-jobs`,
        payload,
    );
    return data;
};
