export type WorkflowResultModel = string;

export interface WorkflowResultViewState {
    model: WorkflowResultModel;
}

interface WorkflowResultViewAvailability {
    availableModelIds: readonly string[];
    primaryModelId: string;
}

export interface FrustratometerSurfaceJob {
    readonly model_id?: string | null;
    readonly params?: unknown;
}

const asRecord = (value: unknown): Record<string, unknown> | null => (
    value !== null && typeof value === 'object' && !Array.isArray(value)
        ? value as Record<string, unknown>
        : null
);

export const hasFrustratometerResultSurface = (job: FrustratometerSurfaceJob | null | undefined): boolean => {
    if (!job) return false;
    if ((job.model_id ?? '').trim().toLowerCase() === 'pytorch_frustratometer') return true;
    return asRecord(job.params)?.run_frustratometer === true;
};

export const parseWorkflowResultViewState = (
    search: string,
    availability: WorkflowResultViewAvailability,
): WorkflowResultViewState => {
    const params = new URLSearchParams(search);
    const requestedModel = params.get('result_model')?.trim().toLowerCase() ?? '';
    const model = requestedModel || availability.primaryModelId;
    return { model };
};

export const updateWorkflowResultViewSearch = (
    search: string,
    state: WorkflowResultViewState,
): string => {
    const params = new URLSearchParams(search);
    params.set('result_model', state.model);
    const encoded = params.toString();
    return encoded ? `?${encoded}` : '';
};
