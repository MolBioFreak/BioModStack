import { api } from './http';
import type { ArtifactPage, CachedArtifactReceipt, CatalogProvisionSelection, ColabAccountUsage, ColabCreateRuntimeRequest, ColabStopRuntimeRequest, ColabStopRuntimeResponse, CriticalRuntimeSelection, DiscoveredExecutionTarget, ExecutionTarget, ExecutionTargetInventoryResponse, HuggingFaceAssetLinkStatus, ManagedRuntimeArtifactPage, ManagedRuntimeInventory, ManagedRuntimeInventorySummary, ObservedArtifactInventoryDetails, PreloadArtifactReceipt, ProviderName, ProvisionPreview, ProvisionRequest, ProvisionSelection, RemoteGpuTelemetry, TargetPartitionPolicy, WorkflowPackCatalogEntry, WorkflowRuntimeSelection } from './typesRemoteTargets';

export const provisionSelectionLabel = (selection: ProvisionSelection | CriticalRuntimeSelection | WorkflowRuntimeSelection): string =>
    'workflow_request' in selection
        ? 'workflow_type' in selection.workflow_request ? selection.workflow_request.workflow_type
            : `${selection.workflow_request.model_id} / ${selection.workflow_request.mode}`
        : 'workflow_id' in selection ? `${selection.workflow_id}${selection.component_ids == null ? ' (full pack)' : ` (${selection.component_ids.join(', ') || 'no components'})`}` : selection.model_id;

export function inferExecutionTargetProvider(
    target?: { provider?: ProviderName | string | null; id?: string | null } | null,
    explicitProvider?: ProviderName | string | null,
): ProviderName | null {
    const raw = explicitProvider ?? target?.provider;
    if (raw === 'colab' || raw === 'vast') return raw;
    const id = target?.id ?? '';
    if (id.startsWith('colab:')) return 'colab';
    if (id.startsWith('vast:')) return 'vast';
    return null;
}

export const EXECUTION_TARGET_POOL_ANY_REMOTE = 'pool:any_remote';
export const EXECUTION_TARGET_POOL_ANY_WORKER = 'pool:any_worker';

export function isExecutionTargetPool(targetId?: string | null): boolean {
    const value = (targetId ?? '').trim();
    return value === EXECUTION_TARGET_POOL_ANY_REMOTE || value === EXECUTION_TARGET_POOL_ANY_WORKER;
}

export function formatExecutionTargetPoolLabel(targetId?: string | null): string | null {
    const value = (targetId ?? '').trim();
    if (value === EXECUTION_TARGET_POOL_ANY_REMOTE) return 'Any Ready Remote';
    if (value === EXECUTION_TARGET_POOL_ANY_WORKER) return 'Any Worker (Local + Remote)';
    return null;
}

export function formatProviderLabel(provider?: ProviderName | string | null): string {
    if (provider === 'colab') return 'Colab';
    if (provider === 'vast') return 'Vast';
    return 'Remote';
}

/** Older responses lack claim IDs; explicit empty IDs override stale progress. */
export function activeExecutionTargetJobIds(target: ExecutionTarget): string[] {
    return target.active_job_ids ?? (target.progress ? [target.progress.job_id] : []);
}

export const preloadExecutionTarget = async (targetId: string, jobId: string): Promise<ExecutionTarget> => {
    const response = await api.post<ExecutionTarget>(`/api/execution-targets/${encodeURIComponent(targetId)}/preload`, { job_id: jobId });
    return response.data;
};

export const fetchHuggingFaceAssetStatus = async (signal?: AbortSignal): Promise<HuggingFaceAssetLinkStatus> =>
    (await api.get<HuggingFaceAssetLinkStatus>('/api/execution-targets/providers/huggingface', { signal })).data;

export const checkHuggingFaceAssetConnection = async (): Promise<HuggingFaceAssetLinkStatus> =>
    (await api.post<HuggingFaceAssetLinkStatus>('/api/execution-targets/providers/huggingface/check', {})).data;

export const fetchProvisionCatalog = async (): Promise<Array<CatalogProvisionSelection | WorkflowPackCatalogEntry>> =>
    (await api.get<Array<CatalogProvisionSelection | WorkflowPackCatalogEntry>>('/api/execution-targets/provision/catalog')).data;

export const previewExecutionTargetProvision = async (targetId: string, selection: ProvisionSelection): Promise<ProvisionPreview> =>
    (await api.post<ProvisionPreview>(`/api/execution-targets/${encodeURIComponent(targetId)}/provision/preview`, selection)).data;

export const provisionExecutionTarget = async (targetId: string, request: ProvisionRequest): Promise<ExecutionTarget> =>
    (await api.post<ExecutionTarget>(`/api/execution-targets/${encodeURIComponent(targetId)}/provision`, request)).data;

export const cancelExecutionTargetProvision = async (targetId: string, operationId: string): Promise<ExecutionTarget> =>
    (await api.post<ExecutionTarget>(`/api/execution-targets/${encodeURIComponent(targetId)}/provision/${encodeURIComponent(operationId)}/cancel`)).data;

export const retryExecutionTargetProvision = async (targetId: string, operationId: string, request: ProvisionRequest): Promise<ExecutionTarget> =>
    (await api.post<ExecutionTarget>(`/api/execution-targets/${encodeURIComponent(targetId)}/provision/${encodeURIComponent(operationId)}/retry`, request)).data;

export const fetchExecutionTargetRuntimeInventorySummary = async (targetId: string, signal?: AbortSignal): Promise<ManagedRuntimeInventorySummary | null> =>
    (await api.get<ManagedRuntimeInventorySummary | null>(`/api/execution-targets/${encodeURIComponent(targetId)}/runtime-inventory/summary`, { signal })).data;

export const fetchExecutionTargetRuntimeInventoryArtifacts = async (targetId: string, observationId: string, releaseSha256: string, offset = 0, signal?: AbortSignal): Promise<ManagedRuntimeArtifactPage> =>
    (await api.get<ManagedRuntimeArtifactPage>(`/api/execution-targets/${encodeURIComponent(targetId)}/runtime-inventory/artifacts`, { params: { observation_id: observationId, release_sha256: releaseSha256, offset, limit: 100 }, signal })).data;

export const refreshExecutionTargetRuntimeInventorySummary = async (targetId: string): Promise<ManagedRuntimeInventorySummary | null> =>
    (await api.post<ManagedRuntimeInventorySummary | null>(`/api/execution-targets/${encodeURIComponent(targetId)}/runtime-inventory/refresh`, undefined, { params: { summary: true } })).data;

export const fetchExecutionTargetRuntimeInventory = async (targetId: string): Promise<ManagedRuntimeInventory | null> =>
    (await api.get<ManagedRuntimeInventory | null>(`/api/execution-targets/${encodeURIComponent(targetId)}/runtime-inventory`)).data;

export const refreshExecutionTargetRuntimeInventory = async (targetId: string): Promise<ManagedRuntimeInventory> =>
    (await api.post<ManagedRuntimeInventory>(`/api/execution-targets/${encodeURIComponent(targetId)}/runtime-inventory/refresh`)).data;

export const fetchExecutionTargetArtifactInventory = async (targetId: string): Promise<ObservedArtifactInventoryDetails | null> =>
    (await api.get<ObservedArtifactInventoryDetails | null>(`/api/execution-targets/${encodeURIComponent(targetId)}/artifact-inventory`)).data;

export const fetchExecutionTargetInventoryArtifacts = async (targetId: string, offset = 0, signal?: AbortSignal): Promise<ArtifactPage> =>
    (await api.get<ArtifactPage>(`/api/execution-targets/${encodeURIComponent(targetId)}/artifact-inventory/artifacts`, { params: { offset, limit: 100 }, signal })).data;

export const fetchExecutionTargetPreloadArtifacts = async (targetId: string, operationId: string, collection: 'progress' | 'cached', offset = 0, signal?: AbortSignal): Promise<ArtifactPage<PreloadArtifactReceipt | CachedArtifactReceipt>> =>
    (await api.get<ArtifactPage<PreloadArtifactReceipt | CachedArtifactReceipt>>(`/api/execution-targets/${encodeURIComponent(targetId)}/preload/${encodeURIComponent(operationId)}/artifacts`, { params: { collection, offset, limit: 100 }, signal })).data;

export const fetchExecutionTargets = () =>
    api.get<ExecutionTarget[]>('/api/execution-targets');

export const refreshVastExecutionTargets = () =>
    api.post<{ provider: 'vast'; available: boolean; credential_configured: boolean; message: string; instances: DiscoveredExecutionTarget[] }>(
        '/api/execution-targets/providers/vast/refresh',
    );

export const fetchColabUsage = (signal?: AbortSignal) =>
    api.get<ColabAccountUsage>('/api/execution-targets/providers/colab/usage', { signal });

export const refreshColabExecutionTargets = () =>
    api.post<ExecutionTargetInventoryResponse>(
        '/api/execution-targets/providers/colab/refresh',
    );

export const createColabRuntime = (request: ColabCreateRuntimeRequest) =>
    api.post<ExecutionTarget>(
        '/api/execution-targets/providers/colab/runtimes',
        request,
    );

export const stopColabRuntime = (endpoint: string, request: ColabStopRuntimeRequest) =>
    api.post<ColabStopRuntimeResponse>(
        `/api/execution-targets/providers/colab/runtimes/${encodeURIComponent(endpoint)}/stop`,
        request,
    );

export const updateExecutionTargetPartition = (
    executionTargetId: string,
    policy: TargetPartitionPolicy,
) =>
    api.patch<ExecutionTarget>(
        `/api/execution-targets/${encodeURIComponent(executionTargetId)}/partition`,
        policy,
    );

export const activateExecutionTarget = (
    providerInstanceId: string,
    endpoint?: { username?: string; remote_root: string },
    provider: ProviderName = 'vast',
) =>
    api.post<ExecutionTarget>('/api/execution-targets/activate', {
        provider,
        provider_instance_id: providerInstanceId,
        ...endpoint,
    });

export const dismissExecutionTarget = (executionTargetId: string) =>
    api.post<ExecutionTarget>(`/api/execution-targets/${encodeURIComponent(executionTargetId)}/dismiss`);

export const deactivateExecutionTarget = (executionTargetId: string, options?: { force?: boolean }) =>
    api.post<ExecutionTarget>(
        `/api/execution-targets/${encodeURIComponent(executionTargetId)}/deactivate`,
        undefined,
        options?.force ? { params: { force: true } } : undefined,
    );

export const fetchActiveRemoteGpuTelemetry = (since?: string, executionTargetId?: string) =>
    api.get<RemoteGpuTelemetry>('/api/execution-targets/active/telemetry', { params: { since, execution_target_id: executionTargetId } });
