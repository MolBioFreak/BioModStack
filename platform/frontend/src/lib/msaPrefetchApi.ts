import { api } from './api/http';
import { apiData } from './api/httpInternal';
import type { ColabfoldMsaSettings, NeurosnapMsaSettings, SavedMsaProvider } from './msaPolicy';

export type MsaPrefetchProvider = 'neurosnap_api' | 'colabfold_api';
export type MsaPrefetchStatus = 'running' | 'completed' | 'failed' | 'cancelled';

export const DEFAULT_COLABFOLD_API_HOST = 'https://api.colabfold.com';
export const DEFAULT_COLABFOLD_BATCH_SIZE = 16;
export const MAX_COLABFOLD_BATCH_SIZE = 500;
export const MSA_PREFETCH_POLL_INTERVAL_MS = 2500;

export interface MsaPrefetchInspectRequest {
    sequences?: string[];
    job_ids?: string[];
    batch_id?: string;
    queued_all?: boolean;
    provider?: MsaPrefetchProvider;
    settings?: Record<string, unknown>;
    endpoint?: string;
}

export interface MsaPrefetchInspectResponse {
    provider: string;
    endpoint: string;
    total_unique: number;
    cached: number;
    missing: number;
    recommended_batch_size: number;
    max_batch_size: number;
    can_batch_requests: boolean;
}

export interface MsaPrefetchStartRequest extends MsaPrefetchInspectRequest {
    batch_size?: number;
}

export interface MsaPrefetchOperation {
    operation_id: string;
    status: MsaPrefetchStatus;
    provider: string;
    endpoint: string;
    batch_size: number;
    total_unique: number;
    cached_initial?: number;
    cached: number;
    missing: number;
    completed: number;
    failed: number;
    in_flight?: number;
    current_batch?: number;
    total_batches?: number;
    rate_per_min?: number | null;
    eta_seconds?: number | null;
    error?: string | null;
    job_ids?: string[];
    batch_id?: string | null;
}

export interface MsaPrefetchListResponse {
    operations: MsaPrefetchOperation[];
}

export interface MsaPrefetchCancelResponse {
    cancelled: boolean;
    operation: MsaPrefetchOperation;
}

export interface MsaImportA3mEntry {
    sequence?: string;
    a3m_text: string;
    source_name?: string;
}

export interface MsaImportA3mRequest {
    provider?: MsaPrefetchProvider;
    settings?: Record<string, unknown>;
    endpoint?: string;
    entries: MsaImportA3mEntry[];
}

export interface MsaImportA3mResponse {
    imported: number;
    already_cached: number;
    errors: string[];
}

export function isMsaPrefetchInspectResponse(value: unknown): value is MsaPrefetchInspectResponse {
    if (!value || typeof value !== 'object') return false;
    const candidate = value as Record<string, unknown>;
    return typeof candidate.total_unique === 'number'
        && typeof candidate.cached === 'number'
        && typeof candidate.missing === 'number';
}

export function isMsaPrefetchOperation(value: unknown): value is MsaPrefetchOperation {
    if (!value || typeof value !== 'object') return false;
    const candidate = value as Record<string, unknown>;
    return typeof candidate.operation_id === 'string'
        && candidate.operation_id.length > 0
        && typeof candidate.status === 'string'
        && typeof candidate.total_unique === 'number';
}

export function isMsaPrefetchTerminal(status: string | null | undefined): boolean {
    return status === 'completed' || status === 'failed' || status === 'cancelled';
}

export function resolveMsaPrefetchProvider(provider: SavedMsaProvider | string | undefined): MsaPrefetchProvider {
    return provider === 'neurosnap_api' ? 'neurosnap_api' : 'colabfold_api';
}

export function buildMsaPrefetchSettings(
    provider: MsaPrefetchProvider,
    colabfold: Partial<ColabfoldMsaSettings>,
    neurosnap: Partial<NeurosnapMsaSettings>,
): Record<string, unknown> {
    if (provider === 'neurosnap_api') {
        return { ...neurosnap };
    }
    return { ...colabfold };
}

export function clampColabfoldBatchSize(raw: unknown, fallback = DEFAULT_COLABFOLD_BATCH_SIZE): number {
    const parsed = Number.parseInt(String(raw ?? fallback), 10);
    if (!Number.isFinite(parsed)) return fallback;
    return Math.max(1, Math.min(MAX_COLABFOLD_BATCH_SIZE, parsed));
}

export function formatPrefetchEta(etaSeconds: number | null | undefined): string {
    if (typeof etaSeconds !== 'number' || !Number.isFinite(etaSeconds) || etaSeconds < 0) {
        return '';
    }
    const rounded = Math.round(etaSeconds);
    if (rounded < 60) return `${rounded}s`;
    const hours = Math.floor(rounded / 3600);
    const minutes = Math.floor((rounded % 3600) / 60);
    const seconds = rounded % 60;
    if (hours > 0) {
        return `${hours}h ${String(minutes).padStart(2, '0')}m`;
    }
    return seconds > 0 ? `${minutes}m ${seconds}s` : `${minutes}m`;
}

export function computePrefetchProgressPercent(op: Pick<MsaPrefetchOperation, 'status' | 'missing' | 'completed' | 'failed' | 'cached' | 'total_unique'>): number {
    if (op.status === 'completed') return 100;
    if (op.missing > 0) {
        const done = Math.max(0, (op.completed || 0) + (op.failed || 0));
        return Math.max(0, Math.min(100, Math.round((done / op.missing) * 100)));
    }
    if (op.total_unique > 0) {
        return Math.max(0, Math.min(100, Math.round((Math.max(0, op.cached || 0) / op.total_unique) * 100)));
    }
    return 0;
}

export const inspectMsaPrefetch = async (
    request: MsaPrefetchInspectRequest,
    signal?: AbortSignal,
): Promise<MsaPrefetchInspectResponse> =>
    apiData(api.post<MsaPrefetchInspectResponse>('/api/msa/prefetch/inspect', request, { signal }));

export const startMsaPrefetch = async (
    request: MsaPrefetchStartRequest,
): Promise<MsaPrefetchOperation> =>
    apiData(api.post<MsaPrefetchOperation>('/api/msa/prefetch/start', request));

export const listMsaPrefetchOperations = async (
    signal?: AbortSignal,
): Promise<MsaPrefetchOperation[]> => {
    const data = await apiData(api.get<MsaPrefetchListResponse>('/api/msa/prefetch', { signal, timeout: 10_000 }));
    if (!data || !Array.isArray(data.operations)) return [];
    return data.operations.filter(isMsaPrefetchOperation);
};

export const getMsaPrefetchOperation = async (
    operationId: string,
    signal?: AbortSignal,
): Promise<MsaPrefetchOperation> =>
    apiData(api.get<MsaPrefetchOperation>(`/api/msa/prefetch/${encodeURIComponent(operationId)}`, { signal, timeout: 10_000 }));

export const cancelMsaPrefetchOperation = async (
    operationId: string,
): Promise<MsaPrefetchCancelResponse> =>
    apiData(api.post<MsaPrefetchCancelResponse>(`/api/msa/prefetch/${encodeURIComponent(operationId)}/cancel`));

export const importA3mToMsaCache = async (
    request: MsaImportA3mRequest,
): Promise<MsaImportA3mResponse> =>
    apiData(api.post<MsaImportA3mResponse>('/api/msa/cache/import-a3m', request));
