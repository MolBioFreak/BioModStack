import type { CmSubmitRequest } from '../../components/conformationalMapping/conformationalMappingApi';
import type { MolecularDynamicsLaunchIntent, MolecularDynamicsNativeIntent } from '../../components/molecularDynamicsUiState';
import type { Job } from './typesJobs';

export interface CatalogProvisionSelection {
    kind: 'model' | 'image';
    model_id: string;
}

export interface WorkflowPackSelection {
    kind: 'workflow_pack';
    workflow_id: 'structure_prediction' | 'antibody_denovo' | 'de_novo_design' | 'nanopore' | 'conformational_mapping' | 'molecular_dynamics';
    component_ids?: string[] | null;
}

export interface WorkflowPackCatalogEntry extends WorkflowPackSelection {
    components: Array<{ model_id: string; label: string; selected_by_default: boolean }>;
}

export interface MdLaunchPreviewRequest {
    schema_version: 'bms.md.launch-preview-request.v1';
    intent: MolecularDynamicsLaunchIntent | MolecularDynamicsNativeIntent;
}

export type NativeWorkflowProvisionRequest =
    | { workflow_type: 'conformational_mapping'; request: CmSubmitRequest }
    | { workflow_type: 'molecular_dynamics'; request: MdLaunchPreviewRequest };

export type WorkflowProvisionRequest = Partial<Job> | NativeWorkflowProvisionRequest;

export type ProvisionSelection = CatalogProvisionSelection | WorkflowPackSelection | { kind: 'workflow'; workflow_request: WorkflowProvisionRequest };

export interface WorkflowRuntimeSelection { kind: 'workflow'; model_id: string; }

export interface CachedArtifactReceipt {
    name: string;
    sha256: string;
    size_bytes: number;
}

export interface ProvisionPreview {
    dependencies?: Array<{ name: string; kind: string; sha256: string | null; size_bytes: number | null }>;
    estimates_complete?: boolean;
    destination?: { target_id: string; remote_root: string } | null;
    effective_params?: Record<string, unknown> | null;
    plan_sha256?: string | null;
    asset_states?: Array<CachedArtifactReceipt & { state: 'verified' | 'missing' | 'corrupt' | 'incompatible' | 'unknown' }>;
    transfer_bytes?: number;
    storage_bytes?: number;
    inventory_state?: 'current' | 'stale' | 'unobserved';
    blockers?: string[];
    selection: ProvisionSelection;
    preview_sha256: string;
    artifacts: CachedArtifactReceipt[];
    total_bytes: number;
    scientific_ready: false;
    scope: 'download_only' | 'managed_asset_activation';
}

export type ProvisionRequest = ProvisionSelection & {
    preview_sha256: string;
};

export interface ObservedArtifactInventory {
    operation_id: string;
    selection: ProvisionSelection;
    observed_at: string;
    artifact_count: number;
    scope: 'last_independent_provision';
    state: 'download_verified' | 'stale';
    scientific_ready: false;
}

export interface ObservedArtifactInventoryDetails extends Omit<ObservedArtifactInventory, 'artifact_count'> {
    artifacts: CachedArtifactReceipt[];
}

export type PreloadArtifactReceipt = CachedArtifactReceipt & { state: 'pending' | 'transferring' | 'verifying' | 'verified' | 'interrupted' };

export interface ArtifactSummary {
    total_count: number;
    verified_count: number;
    total_bytes: number;
    verified_bytes: number;
}

export interface ArtifactPage<T = CachedArtifactReceipt> {
    items: T[];
    total_count: number;
    offset: number;
    limit: number;
    operation_id: string | null;
    sequence?: number;
}

export interface RemotePreloadProgress {
    artifact_summary: ArtifactSummary;
    cached_artifact_count: number;
    sequence?: number;
    cancel_requested?: boolean;
    recovery_required?: boolean;
    operation_id: string;
    job_id?: string | null;
    selection?: ProvisionSelection | null;
    source_revision: string;
    source_tree: string;
    request_sha256: string;
    phase: 'checking' | 'transferring' | 'verifying' | 'source_download_ready' | 'failed' | 'cancelling' | 'recovery_blocked' | 'cancelled';
    artifact: string | null;
    message: string;
    started_at: string;
    updated_at: string;
}

export interface RemoteArtifactProgress {
    operation_id: string;
    job_id: string;
    phase: 'checking' | 'transferring' | 'verifying' | 'running' | 'completed' | 'failed';
    artifact: string | null;
    message: string;
    updated_at: string;
    activity?: { stage: string; state: 'started' | 'completed' | 'failed'; updated_at: string } | null;
}

export type ProviderName = 'vast' | 'colab' | 'gcp';

export type GcpProvisioningModel = 'SPOT' | 'FLEX_START' | 'STANDARD';
export type GcpTerminationAction = 'DELETE' | 'STOP';
export type GcpWorkerRole = 'compute_worker' | 'msa_server';
export type GcpMsaServerProfile = 'full' | 'fast';
export type GcpWorkflowPackId =
    | 'structure_prediction'
    | 'antibody_denovo'
    | 'de_novo_design'
    | 'nanopore'
    | 'conformational_mapping'
    | 'molecular_dynamics';

export interface GcpQuotaSummary {
    quotas_available: boolean;
    gpus_all_regions: number | null;
    rtx_pro_6000_preemptible: Record<string, number>;
    rtx_pro_6000_standard: Record<string, number>;
    l4_preemptible: Record<string, number>;
    l4_standard: Record<string, number>;
    hyperdisk_balanced_gb: Record<string, number>;
    local_ssd_g4_gb?: Record<string, number>;
    local_ssd_g2_gb?: Record<string, number>;
    provisioning_availability: Record<string, Record<GcpProvisioningModel, boolean>>;
    notice: string | null;
}

export interface GcpMachinePreset {
    machine_type: string;
    label: string;
    family: string;
    gpu_name: string;
    gpu_count: number;
    gpu_vram_mb: number;
    vcpus: number;
    memory_gb: number;
    disk_type: string;
    fractional: boolean;
    max_local_ssds?: number;
    candidate_zones: string[];
    estimated_hourly_usd: Record<GcpProvisioningModel, number>;
    advisory: string | null;
}

export interface GcpProviderConfigStatus {
    configured: boolean;
    available: boolean;
    project: string | null;
    auth_mode: string | null;
    default_zones: string[];
    default_g2_zones: string[];
    all_us_g4_zones?: string[];
    all_us_g2_zones?: string[];
    ssh_user: string;
    image_uri: string | null;
    quotas: GcpQuotaSummary;
    presets: GcpMachinePreset[];
    message: string;
}

export interface GcpCreateInstanceRequest {
    machine_type?: string;
    provisioning_model?: GcpProvisioningModel;
    termination_action?: GcpTerminationAction;
    zone?: string;
    regions?: string[];
    role?: GcpWorkerRole;
    msa_server_profile?: GcpMsaServerProfile;
    workflow_packs?: GcpWorkflowPackId[];
    local_ssd_count?: number;
    boot_disk_gb?: number;
    max_run_duration_seconds?: number;
    request_valid_for_seconds?: number;
    name?: string | null;
    confirm: boolean;
}

export interface GcpInstanceActionRequest {
    confirm: boolean;
    force?: boolean;
}

export interface GcpInstanceActionResponse {
    action: 'start' | 'stop' | 'delete';
    ok: boolean;
    instance_id: string;
    target_id: string | null;
    requires_reattach: boolean;
    message: string;
}

export interface TargetPartitionPolicy {
    max_vram_mb?: number | null;
    reserved_vram_mb?: number;
    max_concurrent_jobs?: number | null;
    target_vram_fill?: number | null;
}

export interface ColabAccountUsage {
    available: boolean;
    credential_configured: boolean;
    auth_mode: string;
    current_balance: number | null;
    consumption_rate_hourly: number | null;
    assignments_count: number;
    message: string;
}

export interface ColabCreateRuntimeRequest {
    gpu: 'T4' | 'L4' | 'G4' | 'A100' | 'H100';
    high_mem?: boolean;
    name?: string | null;
    confirm: boolean;
}

export interface ColabStopRuntimeRequest {
    confirm: boolean;
    force?: boolean;
}

export interface ColabStopRuntimeResponse {
    stopped: boolean;
    endpoint: string;
    target_id: string | null;
}

export interface ExecutionTargetInventoryResponse {
    provider: ProviderName;
    available: boolean;
    credential_configured: boolean;
    message: string;
    instances: DiscoveredExecutionTarget[];
}

export interface ExecutionTarget {
    can_remove_from_list?: boolean;
    artifact_inventory?: ObservedArtifactInventory | null;
    preload?: RemotePreloadProgress | null;
    progress?: RemoteArtifactProgress | null;
    /** Outstanding scheduler claims, including Jobs with no progress yet. */
    active_job_ids?: string[];
    job_progress?: RemoteArtifactProgress[];
    id: string;
    provider: ProviderName;
    provider_instance_id: string;
    name: string | null;
    state: 'discovered' | 'probing' | 'ready' | 'inactive' | 'unavailable';
    setup?: { phase: string; message: string; started_at?: string; updated_at?: string } | null;
    active: boolean;
    host: string | null;
    port: number | null;
    username: string | null;
    remote_root: string;
    host_key_sha256: string | null;
    capabilities: Record<string, UntypedApiValue>;
    pricing: Record<string, UntypedApiValue>;
    last_error: string | null;
    last_seen_at: string | null;
    activated_at: string | null;
}

export interface DiscoveredExecutionTarget {
    provider: ProviderName;
    provider_instance_id: string;
    name: string | null;
    provider_state: string;
    host: string | null;
    port: number | null;
    username: string | null;
    gpu_name: string | null;
    gpu_count: number;
    gpu_vram_mb: number | null;
    hourly_rate_usd: number | null;
    started_at: string | null;
    accelerator?: string | null;
    machine_shape?: string | null;
    notebook_url?: string | null;
    zone?: string | null;
    machine_type?: string | null;
    provisioning_model?: GcpProvisioningModel | string | null;
    gcp_status?: string | null;
    preempted?: boolean | null;
    rate_source?: string | null;
    disk_size_gb?: number | null;
    gcp_instance_id?: string | null;
    worker_role?: GcpWorkerRole | null;
    intended_packs?: string[] | null;
    local_ssd_count?: number | null;
}

export interface RemoteTelemetrySample {
    sequence?: number;
    observed_at?: string;
    available: boolean;
    gpus: RemoteGpuTelemetry['gpus'];
    cpu?: { scope?: string; allocated_cores?: number; utilization?: number | null };
    ram?: { scope?: string; used_bytes?: number | null; limit_bytes?: number | null };
    disk?: { path?: string; free_bytes?: number | null; total_bytes?: number | null };
    pids?: { scope?: string | null; current?: number | null; limit?: number | null; events_max?: number | null; percent?: number | null };
    network?: Array<{ interface: string; rx_bytes_per_second: number | null; tx_bytes_per_second: number | null }>;
}

export interface RemoteGpuTelemetry extends Omit<RemoteTelemetrySample, 'gpus'> {
    cursor?: string;
    reset?: boolean;
    sample_interval_seconds?: number;
    history?: RemoteTelemetrySample[];
    source: 'active_remote';
    provider?: ProviderName;
    available: boolean;
    target: ExecutionTarget | null;
    gpus: Array<{
        id: string;
        execution_target_id: string;
        index: number;
        uuid: string;
        name: string;
        utilization: number | null;
        memory_used_mb: number | null;
        memory_total_mb: number | null;
        temperature: number | null;
        power_draw_w: number | null;
        power_limit_w?: number | null;
        controls: { fan: false; power: false };
    }>;
    /** Compute processes attributed to one Job's workflow on the worker. */
    gpu_processes?: Array<{ gpu_uuid: string; pid: number; memory_used_mb: number | null; job_id: string; attempt_id?: string }>;
    /** Warm model servers shared by queued Jobs (resident pool slots). */
    resident_gpu_processes?: Array<{ gpu_uuid: string; pid: number; memory_used_mb: number | null; pool_key: string; family: string; gpu_id?: string; slot_index?: number | null }>;
    observed_at?: string;
    error?: string;
}

export type RemoteGpuTelemetryResponse = RemoteGpuTelemetry;

export interface HuggingFaceAssetLinkStatus {
    configured: boolean;
    available: boolean;
    bucket: string | null;
    mode: 'hf_preferred' | 'ssh';
    credential_configured: boolean;
    allow_publish: boolean;
    message: string;
}

export interface ManagedRuntimeArtifact extends CachedArtifactReceipt {
    state: 'verified' | 'missing' | 'corrupt' | 'incompatible';
}

export interface CriticalRuntimeSelection {
    kind: 'critical_runtime';
    model_id: 'worker';
}

export interface CriticalRuntimeCompatibility {
    requirements: Record<string, string>;
    observed: Record<string, string>;
    compatible: boolean;
}

export interface NativeRuntimeReadiness {
    state: 'blocked' | 'unverified' | 'stale' | 'not_applicable';
    scope: 'native_runtime_preflight_only';
    authority: string;
    missing_authorities: string[];
    blockers: string[];
    probe?: {
        authority: string;
        outcome: 'passed' | 'failed';
        gpu_id?: number | null;
        gpu_uuid?: string | null;
        observed_at?: string | null;
        release_sha256: string;
        image_sha256: string;
        script_sha256: string;
        source_revision: string;
        source_tree: string;
        boot_id: string;
    } | null;
}

export interface ManagedRuntimeRelease {
    native_readiness?: NativeRuntimeReadiness | null;
    bounded_readiness?: 'verified_assets_and_critical_runtime' | 'blocked' | 'stale';
    readiness_scope?: 'asset_integrity_and_critical_compatibility_only';
    selection: CatalogProvisionSelection | WorkflowRuntimeSelection | CriticalRuntimeSelection;
    critical?: CriticalRuntimeCompatibility | null;
    release_sha256: string;
    source_revision: string;
    source_tree: string;
    state: ManagedRuntimeArtifact['state'] | 'partial' | 'unverified';
    artifacts: ManagedRuntimeArtifact[];
}

export interface ManagedRuntimeInventory {
    observed_at: string;
    boot_id: string;
    state: 'current' | 'stale';
    scope: 'managed_independent_asset_releases';
    releases: ManagedRuntimeRelease[];
    scientific_ready: false;
    critical_runtime_ready: boolean;
    blockers: Array<'critical_release_not_verified' | 'scientific_readiness_not_checked'>;
}

export interface ManagedRuntimeInventorySummary extends Omit<ManagedRuntimeInventory, 'releases'> {
    observation_id: string;
    releases: Array<Omit<ManagedRuntimeRelease, 'artifacts'> & { artifact_count: number }>;
}

export interface ManagedRuntimeArtifactPage {
    observation_id: string;
    release_sha256: string;
    offset: number;
    limit: number;
    total: number;
    artifacts: ManagedRuntimeArtifact[];
}
