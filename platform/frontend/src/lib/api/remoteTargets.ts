import { api } from './http';
import type { ArtifactPage, CachedArtifactReceipt, CatalogProvisionSelection, ColabAccountUsage, ColabCreateRuntimeRequest, ColabStopRuntimeRequest, ColabStopRuntimeResponse, CriticalRuntimeSelection, DiscoveredExecutionTarget, ExecutionTarget, ExecutionTargetInventoryResponse, GcpCreateInstanceRequest, GcpInstanceActionRequest, GcpInstanceActionResponse, GcpMachinePreset, GcpProviderConfigStatus, GcpProvisioningModel, GcpQuotaSummary, GcpMsaServerProfile, GcpWorkerRole, GcpWorkflowPackId, HuggingFaceAssetLinkStatus, ManagedRuntimeArtifactPage, ManagedRuntimeInventory, ManagedRuntimeInventorySummary, ObservedArtifactInventoryDetails, PreloadArtifactReceipt, ProviderName, ProvisionPreview, ProvisionRequest, ProvisionSelection, RemoteGpuTelemetry, TargetPartitionPolicy, WorkflowPackCatalogEntry, WorkflowRuntimeSelection } from './typesRemoteTargets';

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
    if (raw === 'colab' || raw === 'vast' || raw === 'gcp') return raw;
    const id = target?.id ?? '';
    if (id.startsWith('colab:')) return 'colab';
    if (id.startsWith('vast:')) return 'vast';
    if (id.startsWith('gcp:')) return 'gcp';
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
    if (provider === 'gcp') return 'GCP';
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

export const getGcpConfig = async (signal?: AbortSignal): Promise<GcpProviderConfigStatus> =>
    (await api.get<GcpProviderConfigStatus>('/api/execution-targets/providers/gcp/config', { signal })).data;

export const refreshGcpExecutionTargets = async (): Promise<ExecutionTargetInventoryResponse> =>
    (await api.post<ExecutionTargetInventoryResponse>('/api/execution-targets/providers/gcp/refresh')).data;

export const createGcpInstance = async (request: GcpCreateInstanceRequest): Promise<ExecutionTarget> =>
    (await api.post<ExecutionTarget>('/api/execution-targets/providers/gcp/instances', request)).data;

export const startGcpInstance = async (
    instanceId: string,
    request: GcpInstanceActionRequest,
): Promise<GcpInstanceActionResponse> =>
    (await api.post<GcpInstanceActionResponse>(
        `/api/execution-targets/providers/gcp/instances/${encodeURIComponent(instanceId)}/start`,
        request,
    )).data;

export const stopGcpInstance = async (
    instanceId: string,
    request: GcpInstanceActionRequest,
): Promise<GcpInstanceActionResponse> =>
    (await api.post<GcpInstanceActionResponse>(
        `/api/execution-targets/providers/gcp/instances/${encodeURIComponent(instanceId)}/stop`,
        request,
    )).data;

export const deleteGcpInstance = async (
    instanceId: string,
    request: GcpInstanceActionRequest,
): Promise<GcpInstanceActionResponse> =>
    (await api.post<GcpInstanceActionResponse>(
        `/api/execution-targets/providers/gcp/instances/${encodeURIComponent(instanceId)}/delete`,
        request,
    )).data;

const GCP_MACHINE_TYPE_RE = /^[a-z][a-z0-9-]{2,62}$/;
const GCP_INSTANCE_NAME_RE = /^[a-z]([-a-z0-9]{0,61}[a-z0-9])?$/;
const GCP_REGION_RE = /^[a-z]+-[a-z]+[0-9]$/;

const isPlainRecord = (v: unknown): v is Record<string, unknown> => v != null && typeof v === 'object' && !Array.isArray(v);

export function isValidGcpMachinePreset(v: unknown): v is GcpMachinePreset {
    return isPlainRecord(v)
        && typeof v.machine_type === 'string' && typeof v.label === 'string' && typeof v.family === 'string'
        && typeof v.gpu_name === 'string' && typeof v.gpu_count === 'number' && typeof v.gpu_vram_mb === 'number'
        && typeof v.vcpus === 'number' && typeof v.memory_gb === 'number' && typeof v.disk_type === 'string'
        && Array.isArray(v.candidate_zones) && isPlainRecord(v.estimated_hourly_usd);
}

export function isValidGcpProviderConfig(v: unknown): v is GcpProviderConfigStatus {
    return isPlainRecord(v)
        && typeof v.configured === 'boolean' && typeof v.available === 'boolean'
        && Array.isArray(v.presets) && isPlainRecord(v.quotas);
}

export function formatGcpProvisioningModelLabel(model: string | null | undefined): string | null {
    if (model === 'SPOT') return 'Spot';
    if (model === 'FLEX_START') return 'Flex-start';
    if (model === 'STANDARD') return 'Standard';
    return null;
}

export function formatGcpQuotaValue(n: number): string {
    return n === -1 ? 'unlimited' : String(n);
}

export function formatGcpRegionalQuotaMap(raw: unknown): string | null {
    if (!isPlainRecord(raw)) return null;
    const entries = Object.entries(raw).filter((e): e is [string, number] => typeof e[1] === 'number' && Number.isFinite(e[1]));
    return entries.length > 0 ? entries.map(([r, n]) => `${r}: ${formatGcpQuotaValue(n)}`).join(', ') : null;
}

export function isGcpModelAvailableForFamily(
    quotas: GcpQuotaSummary | null,
    family: string,
    model: GcpProvisioningModel,
): boolean | null {
    if (!quotas || quotas.quotas_available !== true) return null;
    if (typeof quotas.gpus_all_regions === 'number' && quotas.gpus_all_regions === 0) return false;
    if (!isPlainRecord(quotas.provisioning_availability)) return null;
    const entry = quotas.provisioning_availability[family];
    return isPlainRecord(entry) && typeof entry[model] === 'boolean' ? entry[model] : null;
}

export function formatRemoteTargetApiError(error: unknown): string {
    const detail = (error as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail;
    if (typeof detail === 'string' && detail.trim()) return detail;
    if (Array.isArray(detail)) {
        const parts = detail.map((item) => {
            if (typeof item === 'string') return item.trim();
            if (!isPlainRecord(item)) return '';
            const msg = typeof item.msg === 'string' && item.msg.trim()
                ? item.msg.trim()
                : typeof item.message === 'string' && item.message.trim() ? item.message.trim() : '';
            if (!msg) return '';
            const loc = Array.isArray(item.loc)
                ? item.loc.filter((s): s is string | number => typeof s === 'string' || typeof s === 'number')
                    .filter((s, i) => !(i === 0 && (s === 'body' || s === 'query' || s === 'path'))).map(String)
                : [];
            return loc.length > 0 ? `${loc.join('.')}: ${msg}` : msg;
        }).filter(Boolean);
        if (parts.length > 0) return parts.join('; ');
    }
    return error instanceof Error && error.message ? error.message : 'Unknown error';
}

export function validateGcpCreateInput(input: {
    machineType: string;
    family: string;
    model: GcpProvisioningModel;
    modelAvail: boolean | null;
    termination: 'DELETE' | 'STOP';
    zone: string;
    diskGb: string;
    maxRun: string;
    reqValid: string;
    name: string;
    regions?: string[];
    role?: GcpWorkerRole;
    msaServerProfile?: GcpMsaServerProfile;
    workflowPacks?: GcpWorkflowPackId[];
    localSsdCount?: number;
    maxLocalSsds?: number;
}): { ok: true; payload: GcpCreateInstanceRequest } | { ok: false; error: string } {
    if (!GCP_MACHINE_TYPE_RE.test(input.machineType)) {
        return { ok: false, error: 'Machine type must match GCE naming (lowercase letters, digits, hyphens, 3-63 chars).' };
    }
    if (input.modelAvail === false) {
        return { ok: false, error: `${formatGcpProvisioningModelLabel(input.model) ?? input.model} has 0 quota for ${input.family.toUpperCase()} in configured regions.` };
    }
    if (input.role != null && input.role !== 'compute_worker' && input.role !== 'msa_server') {
        return { ok: false, error: 'Worker role must be compute_worker or msa_server.' };
    }
    if (input.msaServerProfile != null && input.msaServerProfile !== 'full' && input.msaServerProfile !== 'fast') {
        return { ok: false, error: 'MSA server profile must be full or fast.' };
    }
    const maxLocalSsds = typeof input.maxLocalSsds === 'number' && Number.isInteger(input.maxLocalSsds) && input.maxLocalSsds >= 0
        ? input.maxLocalSsds
        : 8;
    const localSsdCount = input.localSsdCount ?? 0;
    if (!Number.isInteger(localSsdCount) || localSsdCount < 0 || localSsdCount > maxLocalSsds) {
        return {
            ok: false,
            error: maxLocalSsds === 0
                ? `Local NVMe SSDs are not supported on ${input.machineType}.`
                : `Local NVMe SSD count must be an integer between 0 and ${maxLocalSsds}.`,
        };
    }
    const cleanedRegions = Array.isArray(input.regions)
        ? [...new Set(input.regions.map((r) => r.trim()).filter(Boolean))]
        : [];
    for (const region of cleanedRegions) {
        if (!GCP_REGION_RE.test(region)) {
            return { ok: false, error: `Invalid GCP region "${region}". Expected format like us-central1.` };
        }
    }
    if (input.zone !== 'auto' && cleanedRegions.length > 0 && !cleanedRegions.some((r) => input.zone.startsWith(`${r}-`))) {
        return { ok: false, error: `Selected zone ${input.zone} must belong to one of the selected regions (${cleanedRegions.join(', ')}).` };
    }
    const bootDiskGb = Number(input.diskGb.trim());
    if (!Number.isInteger(bootDiskGb) || bootDiskGb < 50 || bootDiskGb > 450) {
        return { ok: false, error: 'Boot disk size must be an integer between 50 and 450 GB.' };
    }
    const trimmedName = input.name.trim();
    if (trimmedName && !GCP_INSTANCE_NAME_RE.test(trimmedName)) {
        return { ok: false, error: 'VM name must be lowercase letters, digits, or hyphens, starting with a letter and ending with a letter or digit.' };
    }
    let maxRun = 14400;
    let reqValid = 0;
    if (input.model === 'FLEX_START') {
        maxRun = Number(input.maxRun.trim());
        if (!Number.isInteger(maxRun) || maxRun < 600 || maxRun > 604800) {
            return { ok: false, error: 'Flex-start max run duration must be an integer between 600 and 604800 seconds.' };
        }
        if (input.zone !== 'auto') {
            reqValid = Number(input.reqValid.trim());
            if (!Number.isInteger(reqValid) || (reqValid !== 0 && (reqValid < 90 || reqValid > 7200))) {
                return { ok: false, error: 'Single-zone request valid duration must be 0 or an integer between 90 and 7200 seconds.' };
            }
        }
    }
    const cleanedPacks = Array.isArray(input.workflowPacks) ? [...new Set(input.workflowPacks)] : [];
    return {
        ok: true,
        payload: {
            machine_type: input.machineType,
            provisioning_model: input.model,
            termination_action: input.termination,
            zone: input.zone,
            boot_disk_gb: bootDiskGb,
            name: trimmedName || null,
            confirm: true,
            ...(input.role ? { role: input.role } : {}),
            ...(input.role === 'msa_server' ? { msa_server_profile: input.msaServerProfile ?? 'full' } : {}),
            ...(cleanedRegions.length > 0 ? { regions: cleanedRegions } : {}),
            ...(cleanedPacks.length > 0 ? { workflow_packs: cleanedPacks } : {}),
            ...(localSsdCount > 0 ? { local_ssd_count: localSsdCount } : {}),
            ...(input.model === 'FLEX_START'
                ? { max_run_duration_seconds: maxRun, request_valid_for_seconds: input.zone === 'auto' ? 0 : reqValid }
                : {}),
        },
    };
}

const cleanStr = (v: unknown): string | null => (typeof v === 'string' && v.trim() ? v.trim() : null);
const cleanNum = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);

export function formatGcpQuotaEntries(quotas: GcpQuotaSummary | null): Array<[string, string]> {
    if (!quotas || quotas.quotas_available !== true) return [];
    return [
        cleanNum(quotas.gpus_all_regions) != null ? ['GPUs (all regions)', formatGcpQuotaValue(quotas.gpus_all_regions!)] : null,
        ...([
            ['RTX PRO 6000 Spot/Flex', quotas.rtx_pro_6000_preemptible],
            ['RTX PRO 6000 Standard', quotas.rtx_pro_6000_standard],
            ['L4 Spot/Flex', quotas.l4_preemptible],
            ['L4 Standard', quotas.l4_standard],
            ['Hyperdisk Balanced (GB)', quotas.hyperdisk_balanced_gb],
            ['Local SSD G4 (GB)', quotas.local_ssd_g4_gb],
            ['Local SSD G2 (GB)', quotas.local_ssd_g2_gb],
        ] as const).map(([lbl, m]) => {
            const v = formatGcpRegionalQuotaMap(m);
            return v ? [lbl, v] : null;
        }),
    ].filter((x): x is [string, string] => x !== null);
}

export function readGcpTargetSummary(target: ExecutionTarget) {
    const caps = target.capabilities;
    const gcpStatus = cleanStr(caps.gcp_status)?.toUpperCase() ?? null;
    const rawRole = cleanStr(caps.worker_role);
    const workerRole: GcpWorkerRole | null = rawRole === 'compute_worker' || rawRole === 'msa_server' ? rawRole : null;
    const rawMsaProfile = cleanStr(caps.msa_server_profile)?.toLowerCase() ?? null;
    const msaServerProfile: GcpMsaServerProfile | null = rawMsaProfile === 'full' || rawMsaProfile === 'fast' ? rawMsaProfile : null;
    const msaUseEnv: boolean | null = typeof caps.msa_use_env === 'boolean' ? caps.msa_use_env : (msaServerProfile ? msaServerProfile === 'full' : null);
    const intendedPacks = Array.isArray(caps.intended_packs)
        ? caps.intended_packs.filter((p): p is string => typeof p === 'string' && Boolean(p.trim())).map((p) => p.trim())
        : [];
    const rawLocalSsd = cleanNum(caps.local_ssd_count);
    const localSsdCount = rawLocalSsd != null && Number.isInteger(rawLocalSsd) && rawLocalSsd >= 0 ? rawLocalSsd : null;
    return {
        gcpStatus,
        isRunning: gcpStatus === 'RUNNING',
        isStopped: gcpStatus === 'TERMINATED' || gcpStatus === 'STOPPED',
        zone: cleanStr(caps.zone) ?? (target.provider_instance_id.includes(':') ? target.provider_instance_id.split(':')[0] : null),
        machineType: cleanStr(caps.machine_type),
        modelLabel: formatGcpProvisioningModelLabel(cleanStr(caps.provisioning_model)),
        preempted: caps.preempted === true,
        hourlyRate: cleanNum(target.pricing.hourly_rate),
        rateSource: cleanStr(caps.rate_source),
        gpuCount: cleanNum(caps.gpu_count),
        gpuName: cleanStr(caps.gpu_name) ?? 'GPU',
        gpuVramMb: cleanNum(caps.gpu_vram_mb),
        diskSizeGb: cleanNum(caps.disk_size_gb),
        containerBackend: cleanStr(caps.container_backend),
        workerRole,
        msaServerProfile,
        msaUseEnv,
        intendedPacks,
        localSsdCount,
    };
}

export function formatGcpActionConfirmMessage(
    kind: 'start' | 'stop' | 'delete',
    force: boolean,
    displayName: string,
    activeJobs: number,
): string {
    const jobsSuffix = activeJobs > 0 ? ` (${activeJobs} active job${activeJobs === 1 ? '' : 's'} claimed)` : '';
    if (kind === 'start') {
        return `Start GCP VM ${displayName}? Compute billing resumes, a new ephemeral IP is assigned, and Attach worker will be required once RUNNING.`;
    }
    if (kind === 'stop') {
        return force
            ? `Force stop GCP VM ${displayName}? Unpulled remote results on this worker will not be pulled automatically, and persistent disk billing continues while stopped.`
            : `Stop GCP VM ${displayName}? Compute billing stops, but persistent boot disk billing continues while stopped.${jobsSuffix}`;
    }
    return force
        ? `Force delete GCP VM ${displayName}? Unpulled remote results, boot disk, and cached assets will be permanently destroyed.`
        : `Delete GCP VM ${displayName}? The VM, boot disk, and cached assets will be permanently destroyed.${jobsSuffix}`;
}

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
