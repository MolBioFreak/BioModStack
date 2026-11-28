import type { Job } from './api';

export interface JobOutputSummary {
    count: number;
    label: string;
}

export interface BatchJobOutputSummary extends JobOutputSummary {
    acceptedResultCount?: number;
}

export function getCompletedScientificResultStatus(
    status: Job['status'],
    acceptedResultCount: number | undefined,
): { styleKey: 'no_results'; label: string } | null {
    return status === 'completed' && acceptedResultCount === 0
        ? { styleKey: 'no_results', label: 'completed · no accepted results' }
        : null;
}

export function isFrustratometerOutputJob(job: Job): boolean {
    return job.model_id === 'pytorch_frustratometer';
}

export function isFrustraMpnnOutputJob(job: Job): boolean {
    return isFrustratometerOutputJob(job);
}

export function getJobOutputSummary(job: Job): JobOutputSummary {
    if (isFrustratometerOutputJob(job)) {
        const count = job.status === 'completed' ? Math.max(1, job.native_result_count ?? 0) : 0;
        return {
            count,
            label: `${count.toLocaleString()} frustration result${count === 1 ? '' : 's'}`,
        };
    }

    if (!job.design_count && job.requested_design_count == null && (job.native_result_count ?? 0) > 0) {
        // Native-only publication: count published native records, not Design rows.
        const count = job.native_result_count ?? 0;
        return { count, label: `${count.toLocaleString()} native result${count === 1 ? '' : 's'}` };
    }

    const count = job.requested_design_count ?? job.design_count;
    return {
        count,
        label: `${count.toLocaleString()} design${count === 1 ? '' : 's'}`,
    };
}

export function getBatchJobOutputSummary(jobs: readonly Job[]): BatchJobOutputSummary {
    if (jobs.some(isFrustratometerOutputJob)) {
        const count = jobs.reduce((sum, job) => sum + (job.status === 'completed' ? Math.max(1, job.native_result_count ?? 0) : 0), 0);
        return {
            count,
            label: `${count.toLocaleString()} frustration result${count === 1 ? '' : 's'}`,
            acceptedResultCount: count,
        };
    }

    const count = jobs.reduce((sum, job) => sum + getJobOutputSummary(job).count, 0);
    if (jobs.some((job) => getJobOutputSummary(job).label.endsWith('native result') || getJobOutputSummary(job).label.endsWith('native results'))
        && jobs.every((job) => !job.design_count && job.requested_design_count == null)) {
        return { count, label: `${count.toLocaleString()} native result${count === 1 ? '' : 's'}` };
    }
    return {
        count,
        label: `${count.toLocaleString()} design${count === 1 ? '' : 's'}`,
    };
}
