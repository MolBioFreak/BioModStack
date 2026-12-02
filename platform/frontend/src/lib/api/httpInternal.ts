import axios from 'axios';
import { EXECUTION_TARGET_STORAGE_KEY, VisibleApiError } from './http';
import type { Job } from './typesJobs';

export const selectedExecutionTargetForSubmission = (): string | null => (
    typeof window !== 'undefined' && /(?:^|\/)submit\/?$/.test(window.location.pathname)
        ? window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY)
        : null
);

export const jobLaunchContextConfig = (jobData: Partial<Job>, options: { launchContext?: boolean }) =>
    jobData.launch_context_id
        ? { headers: { 'X-BMS-Skip-Launch-Context': '1', 'X-BMS-Launch-Context-ID': jobData.launch_context_id } }
        : options.launchContext === false ? { headers: { 'X-BMS-Skip-Launch-Context': '1' } } : undefined;

export async function apiData<T>(request: Promise<{ data: T }>): Promise<T> {
    try {
        return (await request).data;
    } catch (error) {
        if (axios.isAxiosError(error)) {
            const status = error.response?.status ?? null;
            const body = error.response?.data as { detail?: unknown; message?: unknown } | string | undefined;
            const detail = typeof body === 'string'
                ? body
                : typeof body?.detail === 'string'
                    ? body.detail
                    : typeof body?.message === 'string'
                        ? body.message
                        : error.message;
            throw new VisibleApiError(
                status === null ? detail : `${detail} (HTTP ${status})`,
                status,
                detail,
            );
        }
        const detail = error instanceof Error ? error.message : String(error);
        throw new VisibleApiError(detail, null, detail);
    }
}
