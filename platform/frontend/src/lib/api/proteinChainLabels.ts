import { api } from './http';
import type { Job } from './typesJobs';

export interface BatchPullResultsRequest {
    job_ids: string[];
    max_concurrency?: number;
}

export interface BatchPullSkippedItem {
    job_id: string;
    reason: string;
    remote_state: string | null;
}

export interface BatchPullErrorItem {
    job_id: string;
    reason: string;
}

export interface BatchPullResultsResponse {
    accepted: string[];
    skipped: BatchPullSkippedItem[];
    errors: BatchPullErrorItem[];
    max_concurrency: number;
}

export interface ChainLabelsResponse {
    job_id: string;
    chain_labels: Record<string, string>;
}

export const MAX_CHAIN_LABEL_LENGTH = 120;

export const batchPullJobResults = (
    jobIds: string[],
    maxConcurrency = 3,
) => api.post<BatchPullResultsResponse>('/api/jobs/batch-pull-results', {
    job_ids: jobIds,
    max_concurrency: Math.max(1, Math.min(4, Math.floor(maxConcurrency) || 3)),
});

export const patchJobChainLabels = (
    jobId: string,
    chainLabels: Record<string, string>,
) => api.patch<ChainLabelsResponse>(
    `/api/jobs/${encodeURIComponent(jobId)}/chain-labels`,
    { chain_labels: chainLabels },
);

export const buildDisplayCifUrl = (jobId: string, designId: string): string =>
    `/api/jobs/${encodeURIComponent(jobId)}/designs/${encodeURIComponent(designId)}/display-cif`;

const cleanLabel = (value: unknown): string => {
    if (typeof value !== 'string') return '';
    return value.trim().slice(0, MAX_CHAIN_LABEL_LENGTH);
};

export const isGenericChainPlaceholder = (chainId: string, label: string): boolean => {
    const normalized = label.trim().toLowerCase();
    if (!normalized) return true;
    if (normalized === 'predicted') return true;
    if (normalized === chainId.trim().toLowerCase()) return true;
    if (normalized === `chain ${chainId.trim().toLowerCase()}`) return true;
    return false;
};

/** Resolve presentation-only chain display labels without mutating job payloads. */
export function resolveJobChainLabels(job?: Job | null): Record<string, string> {
    if (!job) return {};
    const resolved: Record<string, string> = {};
    const params = job.params && typeof job.params === 'object' ? job.params : {};

    const components = Array.isArray(params.complex_components)
        ? params.complex_components as Array<Record<string, unknown>>
        : [];
    for (const component of components) {
        if (!component || typeof component !== 'object') continue;
        const name = cleanLabel(component.name);
        if (!name) continue;
        const ids: string[] = [];
        if (Array.isArray(component.copy_ids) && component.copy_ids.length > 0) {
            for (const copyId of component.copy_ids) {
                if (typeof copyId === 'string' && copyId.trim()) ids.push(copyId.trim());
            }
        } else if (Array.isArray(component.id)) {
            for (const cid of component.id) {
                if (typeof cid === 'string' && cid.trim()) ids.push(cid.trim());
            }
        } else if (typeof component.id === 'string' && component.id.trim()) {
            ids.push(component.id.trim());
        }
        for (const id of ids) {
            if (!isGenericChainPlaceholder(id, name)) resolved[id] = name;
        }
    }

    if (components.length === 0) {
        const primaryChain = typeof params.primary_chain_id === 'string' && params.primary_chain_id.trim()
            ? params.primary_chain_id.trim()
            : 'A';
        const seqName = cleanLabel(params.sequence_name);
        if (seqName && !isGenericChainPlaceholder(primaryChain, seqName)) {
            resolved[primaryChain] = seqName;
        }
    }

    const rawParamLabels = params.chain_labels;
    if (rawParamLabels && typeof rawParamLabels === 'object' && !Array.isArray(rawParamLabels)) {
        for (const [chainId, rawValue] of Object.entries(rawParamLabels as Record<string, unknown>)) {
            const key = chainId.trim();
            if (!key) continue;
            const val = cleanLabel(rawValue);
            if (val) resolved[key] = val;
            else delete resolved[key];
        }
    }

    const apiLabels = (job as Job & { chain_labels?: Record<string, unknown> }).chain_labels;
    if (apiLabels && typeof apiLabels === 'object' && !Array.isArray(apiLabels)) {
        for (const [chainId, rawValue] of Object.entries(apiLabels)) {
            const key = chainId.trim();
            if (!key) continue;
            const val = cleanLabel(rawValue);
            if (val) resolved[key] = val;
        }
    }

    return resolved;
}

export function formatChainDisplay(
    chainId: string,
    chainLabels?: Readonly<Record<string, string>> | null,
): string {
    const id = chainId.trim();
    const label = chainLabels?.[id]?.trim();
    if (!label || isGenericChainPlaceholder(id, label)) {
        return `Chain ${id}`;
    }
    return `${id} · ${label}`;
}
