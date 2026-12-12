export type WorkflowResultModel = string;

export interface FrustratometerSurfaceJob {
    readonly model_id?: string | null;
    readonly params?: unknown;
    readonly status?: string | null;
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

export interface WorkflowResultViewState {
    model: WorkflowResultModel;
}

export function parseWorkflowResultViewState(
    search: string,
    options?: {
        availableModelIds?: readonly string[];
        primaryModelId?: string;
    },
): WorkflowResultViewState {
    const params = new URLSearchParams(search);
    const rawModel = params.get('result_model')?.trim().toLowerCase();
    const primaryModelId = options?.primaryModelId?.trim().toLowerCase() || 'workflow';
    if (!rawModel || rawModel === 'workflow') {
        return { model: primaryModelId };
    }
    return { model: rawModel };
}

export function updateWorkflowResultViewSearch(
    search: string,
    next: { model: WorkflowResultModel },
): string {
    const params = new URLSearchParams(search);
    if (!next.model || next.model === 'workflow') {
        params.delete('result_model');
    } else {
        params.set('result_model', next.model);
    }
    params.delete('frustra_scope');
    const serialized = params.toString();
    return serialized ? `?${serialized}` : '';
}
