"""Strict wire contracts for provider-neutral remote execution."""
from __future__ import annotations

from datetime import datetime
from pathlib import PurePosixPath
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator, model_serializer
from schemas import JobCreate

def _positive_mb(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def measured_gpu_vram_mb(capabilities: Any) -> int | None:
    """Largest single-GPU VRAM (MiB) measured by the worker readiness probe.

    The probe stores nvidia-smi rows either as dicts with ``memory_total_mb`` or as
    raw ``"index, uuid, name, memory.total"`` CSV strings; both are accepted.
    """
    if not isinstance(capabilities, dict):
        return None
    readiness = capabilities.get("readiness")
    if not isinstance(readiness, dict):
        return None
    observed: list[int] = []
    for gpu in readiness.get("gpus") or []:
        if isinstance(gpu, dict):
            mem = _positive_mb(gpu.get("memory_total_mb"))
        elif isinstance(gpu, str):
            cells = [cell.strip() for cell in gpu.split(",")]
            mem = _positive_mb(cells[-1]) if len(cells) >= 4 else None
        else:
            mem = None
        if mem is not None:
            observed.append(mem)
    if observed:
        return max(observed)
    return _positive_mb(readiness.get("gpu_vram_mb"))


def effective_gpu_vram_mb(capabilities: Any) -> int | None:
    """Measured VRAM when the worker has been probed, else the provider's catalog value."""
    measured = measured_gpu_vram_mb(capabilities)
    if measured is not None:
        return measured
    return _positive_mb(capabilities.get("gpu_vram_mb")) if isinstance(capabilities, dict) else None


SHA256_PATTERN = r"^[0-9a-f]{64}$"
ProviderName = Literal["vast", "colab", "gcp"]
REGISTERED_PROVIDERS: tuple[str, ...] = ("vast", "colab", "gcp")
GcpProvisioningModel = Literal["SPOT", "FLEX_START", "STANDARD"]
GcpTerminationAction = Literal["DELETE", "STOP"]
GCP_REGION_PATTERN = r"^[a-z]+-[a-z]+[0-9]$"
GCP_ZONE_PATTERN = r"^[a-z]+-[a-z]+[0-9]-[a-z]$"
GCP_INSTANCE_NAME_PATTERN = r"^[a-z]([-a-z0-9]{0,61}[a-z0-9])?$"
GCP_MACHINE_TYPE_PATTERN = r"^[a-z][a-z0-9-]{2,62}$"
GcpWorkerRole = Literal["compute_worker", "msa_server"]
GcpMsaServerProfile = Literal["full", "fast"]
GcpWorkflowPackId = Literal[
    "structure_prediction",
    "antibody_denovo",
    "de_novo_design",
    "nanopore",
    "conformational_mapping",
    "molecular_dynamics",
]
GCP_WORKFLOW_PACK_IDS: tuple[GcpWorkflowPackId, ...] = (
    "structure_prediction",
    "antibody_denovo",
    "de_novo_design",
    "nanopore",
    "conformational_mapping",
    "molecular_dynamics",
)


def _clean_relative_posix_path(value: str, *, field: str) -> str:
    candidate = PurePosixPath(value)
    if (
        not value
        or value != candidate.as_posix()
        or candidate.is_absolute()
        or any(part in {"", ".", ".."} for part in candidate.parts)
    ):
        raise ValueError(f"{field} must be one clean relative POSIX path")
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class HFAssetLinkStatus(StrictModel):
    """Safe connection projection; never a credential or download capability."""
    configured: bool
    available: bool
    bucket: str | None = Field(default=None, max_length=193)
    mode: Literal["hf_preferred", "ssh"]
    credential_configured: bool
    allow_publish: bool
    message: str = Field(min_length=1, max_length=500)


class HFAssetLinkCheckRequest(StrictModel):
    """Connection checks accept no credential, path, URL or runtime overrides."""
    pass


class SSHEndpoint(StrictModel):
    host: str = Field(min_length=1, max_length=255, pattern=r"^[A-Za-z0-9][A-Za-z0-9:._-]*$")
    port: int = Field(ge=1, le=65535)


class DiscoveredExecutionTarget(StrictModel):
    provider: ProviderName
    provider_instance_id: str = Field(min_length=1, max_length=128)
    ssh_endpoints: list[SSHEndpoint] = Field(default_factory=list, max_length=2)
    name: str | None = Field(default=None, max_length=255)
    provider_state: str = Field(min_length=1, max_length=64)
    host: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    username: str | None = Field(default=None, max_length=64)
    gpu_name: str | None = Field(default=None, max_length=255)
    gpu_count: int = Field(default=0, ge=0, le=64)
    gpu_vram_mb: int | None = Field(default=None, ge=0)
    hourly_rate_usd: float | None = Field(default=None, ge=0)
    started_at: datetime | None = None
    verified: bool | None = None
    accelerator: str | None = Field(default=None, max_length=64)
    machine_shape: str | None = Field(default=None, max_length=64)
    notebook_url: str | None = Field(default=None, max_length=512)
    zone: str | None = Field(default=None, max_length=64)
    machine_type: str | None = Field(default=None, max_length=64)
    provisioning_model: str | None = Field(default=None, max_length=32)
    gcp_status: str | None = Field(default=None, max_length=32)
    preempted: bool | None = None
    rate_source: str | None = Field(default=None, max_length=32)
    disk_size_gb: int | None = Field(default=None, ge=0)
    gcp_instance_id: str | None = Field(default=None, max_length=64)
    worker_role: GcpWorkerRole | None = None
    msa_server_profile: GcpMsaServerProfile | None = None
    msa_use_env: bool | None = None
    intended_packs: list[str] | None = None
    local_ssd_count: int | None = Field(default=None, ge=0, le=32)
    raw: dict[str, Any] = Field(default_factory=dict)


class ExecutionTargetSetup(StrictModel):
    phase: Literal["checking", "installing", "transferring", "verifying", "ready", "failed"]
    message: str
    started_at: datetime | None = None
    updated_at: datetime | None = None


class RemoteWorkflowActivity(StrictModel):
    stage: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_. -]+$")
    state: Literal["started", "completed", "failed"]
    updated_at: datetime


class RemoteArtifactProgress(StrictModel):
    operation_id: str = Field(min_length=1, max_length=64)
    job_id: str = Field(min_length=1, max_length=64)
    phase: Literal["checking", "transferring", "verifying", "running", "completed", "failed"]
    artifact: str | None = Field(default=None, max_length=256)
    message: str = Field(min_length=1, max_length=500)
    updated_at: datetime
    activity: RemoteWorkflowActivity | None = None


class PreloadRequest(StrictModel):
    job_id: str = Field(min_length=1, max_length=64)


class WorkflowPackSelection(StrictModel):
    kind: Literal["workflow_pack"]
    workflow_id: Literal[
        "structure_prediction",
        "antibody_denovo",
        "de_novo_design",
        "nanopore",
        "conformational_mapping",
        "molecular_dynamics",
    ]
    component_ids: list[str] | None = Field(default=None, description=(
        "Preparation components from provision/catalog. Omitted or null selects the full pack; "
        "an explicit list selects only those components and their native dependencies. "
        "An empty list selects nothing. Does not change inference settings or remove assets."))

    @model_validator(mode="after")
    def valid_components(self):
        if self.component_ids is not None:
            from model_registry import workflow_pack_components
            available = {item['model_id'] for item in workflow_pack_components(self.workflow_id)}
            if set(self.component_ids) - available:
                raise ValueError('Unknown workflow preparation component')
            self.component_ids = sorted(set(self.component_ids))
        return self


class WorkflowPackComponent(StrictModel):
    model_id: str
    label: str
    selected_by_default: bool


class WorkflowPackCatalogEntry(WorkflowPackSelection):
    components: list[WorkflowPackComponent] = Field(default_factory=list)


class WorkflowPackRequest(WorkflowPackSelection):
    preview_sha256: str = Field(pattern=SHA256_PATTERN)


class ProvisionSelection(StrictModel):
    kind: Literal["model", "image"]
    model_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")


from services.workflow_request_types import SubmitRequest
from services.md.starting_structures import MdLaunchPreviewRequest


class ConformationalMappingProvisionWorkflow(StrictModel):
    workflow_type: Literal["conformational_mapping"]
    request: SubmitRequest

    # Persist/replay an actual caller request, not server-authored provenance.
    @field_serializer("request")
    def serialize_request(self, value):
        return value.model_dump(mode="json")


class MolecularDynamicsProvisionWorkflow(StrictModel):
    workflow_type: Literal["molecular_dynamics"]
    request: MdLaunchPreviewRequest


class WorkflowProvisionSelection(StrictModel):
    kind: Literal["workflow"]
    workflow_request: JobCreate | ConformationalMappingProvisionWorkflow | MolecularDynamicsProvisionWorkflow

    @field_validator("workflow_request", mode="before")
    @classmethod
    def closed_workflow_request(cls, value):
        if isinstance(value, dict) and "workflow_type" in value:
            native_type = {
                "conformational_mapping": ConformationalMappingProvisionWorkflow,
                "molecular_dynamics": MolecularDynamicsProvisionWorkflow,
            }.get(value["workflow_type"])
            if native_type is None:
                raise ValueError("Unsupported native workflow type")
            return native_type.model_validate(value)
        if isinstance(value, dict) and set(value) - set(JobCreate.model_fields):
            raise ValueError("Workflow provisioning accepts only existing JobCreate fields")
        return value


class WorkflowRuntimeSelection(StrictModel):
    """Non-biological workflow identity sent to the managed asset helper."""
    kind: Literal["workflow"]
    model_id: str = Field(pattern=SHA256_PATTERN)


class CriticalRuntimeSelection(StrictModel):
    kind: Literal["critical_runtime"] = "critical_runtime"
    model_id: Literal["worker"] = "worker"


class CriticalRuntimeCompatibility(StrictModel):
    requirements: dict[str, str]
    observed: dict[str, str]
    compatible: bool


class ProvisionRequest(ProvisionSelection):
    preview_sha256: str = Field(pattern=SHA256_PATTERN)


class WorkflowProvisionRequest(WorkflowProvisionSelection):
    preview_sha256: str = Field(pattern=SHA256_PATTERN)


class CachedArtifactReceipt(StrictModel):
    name: str = Field(min_length=1, max_length=2000)
    sha256: str = Field(pattern=SHA256_PATTERN)
    size_bytes: int = Field(ge=0)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        return _clean_relative_posix_path(value, field="name")


class ProvisionAssetState(CachedArtifactReceipt):
    state: Literal["verified", "missing", "corrupt", "incompatible", "unknown"]


class ProvisionArtifactProgress(CachedArtifactReceipt):
    state: Literal["pending", "transferring", "verifying", "verified", "interrupted"]


class ProvisionDestination(StrictModel):
    target_id: str
    remote_root: str


class ProvisionDependency(StrictModel):
    """Logical selection, not an attestation of bytes or installed readiness."""
    name: str
    kind: str
    sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    size_bytes: int | None = Field(default=None, ge=0)


class ProvisionPreview(StrictModel):
    dependencies: list[ProvisionDependency] = Field(default_factory=list)
    estimates_complete: bool = True
    selection: ProvisionSelection | WorkflowProvisionSelection | WorkflowPackSelection
    preview_sha256: str = Field(pattern=SHA256_PATTERN)
    artifacts: list[CachedArtifactReceipt]
    total_bytes: int = Field(ge=0)
    scientific_ready: Literal[False] = False
    # Historical previews remain readable; new previews promise file acquisition only.
    scope: Literal["download_only", "managed_asset_activation"] = "download_only"
    destination: ProvisionDestination | None = None
    effective_params: dict[str, Any] | None = None
    plan_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    asset_states: list[ProvisionAssetState] = Field(default_factory=list)
    transfer_bytes: int = Field(default=0, ge=0)
    storage_bytes: int = Field(default=0, ge=0)
    inventory_state: Literal["current", "stale", "unobserved"] = "unobserved"
    blockers: list[str] = Field(default_factory=list)


class PreloadProgress(StrictModel):
    operation_id: str
    job_id: str | None = None
    selection: ProvisionSelection | WorkflowProvisionSelection | WorkflowPackSelection | None = None
    artifact_progress: list[ProvisionArtifactProgress] = Field(default_factory=list)
    sequence: int = Field(default=0, ge=0)
    endpoint_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    cancel_requested: bool = False
    recovery_required: bool = False
    artifacts: list[CachedArtifactReceipt] = Field(default_factory=list)
    source_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    source_tree: str = Field(pattern=r"^[0-9a-f]{40}$")
    request_sha256: str = Field(pattern=SHA256_PATTERN)
    phase: Literal["checking", "transferring", "verifying", "source_download_ready", "failed", "cancelling", "recovery_blocked", "cancelled"]
    artifact: str | None = Field(default=None, max_length=256)
    message: str = Field(min_length=1, max_length=500)
    started_at: datetime
    updated_at: datetime


class ObservedArtifactInventory(StrictModel):
    operation_id: str
    selection: ProvisionSelection | WorkflowProvisionSelection | WorkflowPackSelection
    observed_at: datetime
    artifacts: list[CachedArtifactReceipt]
    scope: Literal["last_independent_provision"] = "last_independent_provision"
    state: Literal["download_verified", "stale"] = "stale"
    scientific_ready: Literal[False] = False


class ArtifactSummary(StrictModel):
    total_count: int = Field(ge=0)
    verified_count: int = Field(ge=0)
    total_bytes: int = Field(ge=0)
    verified_bytes: int = Field(ge=0)


class PreloadStatus(StrictModel):
    operation_id: str
    job_id: str | None = None
    selection: ProvisionSelection | WorkflowProvisionSelection | WorkflowPackSelection | None = None
    sequence: int = Field(default=0, ge=0)
    endpoint_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    cancel_requested: bool = False
    recovery_required: bool = False
    source_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    source_tree: str = Field(pattern=r"^[0-9a-f]{40}$")
    request_sha256: str = Field(pattern=SHA256_PATTERN)
    phase: Literal["checking", "transferring", "verifying", "source_download_ready", "failed", "cancelling", "recovery_blocked", "cancelled"]
    artifact: str | None = Field(default=None, max_length=256)
    message: str = Field(min_length=1, max_length=500)
    started_at: datetime
    updated_at: datetime
    artifact_summary: ArtifactSummary
    cached_artifact_count: int = Field(ge=0)


class ArtifactInventoryStatus(StrictModel):
    operation_id: str
    selection: ProvisionSelection | WorkflowProvisionSelection | WorkflowPackSelection
    observed_at: datetime
    artifact_count: int = Field(ge=0)
    scope: Literal["last_independent_provision"] = "last_independent_provision"
    state: Literal["download_verified", "stale"] = "stale"
    scientific_ready: Literal[False] = False


class ExecutionTargetStatusFields(StrictModel):
    setup: ExecutionTargetSetup | None = None
    progress: RemoteArtifactProgress | None = None
    can_remove_from_list: bool = False
    active_job_ids: list[str] = Field(default_factory=list)
    job_progress: list[RemoteArtifactProgress] = Field(default_factory=list)
    id: str
    provider: ProviderName
    provider_instance_id: str
    name: str | None
    state: Literal["discovered", "probing", "ready", "unavailable", "inactive"]
    active: bool
    host: str | None
    port: int | None
    username: str | None
    remote_root: str
    host_key_sha256: str | None
    capabilities: dict[str, Any]
    pricing: dict[str, Any]
    last_error: str | None
    last_seen_at: datetime | None
    activated_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ExecutionTargetDetails(ExecutionTargetStatusFields):
    artifact_inventory: ObservedArtifactInventory | None = None
    preload: PreloadProgress | None = None


class ExecutionTargetResponse(ExecutionTargetStatusFields):
    """Routine transport; full retained observations require explicit readers."""
    artifact_inventory: ArtifactInventoryStatus | None = None
    preload: PreloadStatus | None = None


class ArtifactPageFields(StrictModel):
    total_count: int = Field(ge=0)
    offset: int = Field(ge=0)
    limit: int = Field(ge=1, le=250)
    operation_id: str | None


class CachedArtifactPage(ArtifactPageFields):
    items: list[CachedArtifactReceipt]


class PreloadArtifactPage(ArtifactPageFields):
    items: list[ProvisionArtifactProgress] | list[CachedArtifactReceipt]
    sequence: int = Field(ge=0)


class ExecutionTargetInventoryResponse(StrictModel):
    provider: ProviderName
    available: bool
    credential_configured: bool
    message: str
    instances: list[DiscoveredExecutionTarget]


class ExecutionTargetActivateRequest(StrictModel):
    provider: ProviderName = "vast"
    provider_instance_id: str = Field(min_length=1, max_length=128)
    username: str | None = Field(default=None, min_length=1, max_length=64)
    remote_root: str = Field(default="/opt/biomodstack", min_length=1, max_length=500)

    @field_validator("remote_root")
    @classmethod
    def validate_remote_root(cls, value: str) -> str:
        candidate = PurePosixPath(value)
        if (
            not candidate.is_absolute()
            or candidate == PurePosixPath("/")
            or value != candidate.as_posix()
            or any(part in {".", ".."} for part in candidate.parts)
            or any(not re.fullmatch(r"[A-Za-z0-9._-]+", part) for part in candidate.parts[1:])
        ):
            raise ValueError("remote_root must be an absolute normalized path")
        return value


class ColabAccountUsage(StrictModel):
    available: bool
    credential_configured: bool
    auth_mode: str
    current_balance: float | None = None
    consumption_rate_hourly: float | None = None
    assignments_count: int = 0
    message: str = ""


class ColabCreateRuntimeRequest(StrictModel):
    gpu: Literal["T4", "L4", "G4", "A100", "H100"]
    high_mem: bool = False
    name: str | None = Field(default=None, max_length=255)
    confirm: bool = False


class ColabStopRuntimeRequest(StrictModel):
    confirm: bool = False
    force: bool = False


class ColabStopRuntimeResponse(StrictModel):
    stopped: bool
    endpoint: str
    target_id: str


class GcpQuotaSummary(StrictModel):
    quotas_available: bool
    gpus_all_regions: int | None = None
    rtx_pro_6000_preemptible: dict[str, int] = Field(default_factory=dict)
    rtx_pro_6000_standard: dict[str, int] = Field(default_factory=dict)
    l4_preemptible: dict[str, int] = Field(default_factory=dict)
    l4_standard: dict[str, int] = Field(default_factory=dict)
    hyperdisk_balanced_gb: dict[str, int] = Field(default_factory=dict)
    local_ssd_g4_gb: dict[str, int] = Field(default_factory=dict)
    local_ssd_g2_gb: dict[str, int] = Field(default_factory=dict)
    provisioning_availability: dict[str, dict[str, bool]] = Field(default_factory=dict)
    notice: str | None = None


class GcpMachinePreset(StrictModel):
    machine_type: str
    label: str
    family: str
    gpu_name: str
    gpu_count: int = Field(ge=0, le=64)
    gpu_vram_mb: int = Field(ge=0)
    vcpus: int = Field(ge=1)
    memory_gb: int = Field(ge=1)
    disk_type: str
    max_local_ssds: int = Field(default=0, ge=0, le=32)
    fractional: bool = False
    candidate_zones: list[str] = Field(default_factory=list)
    estimated_hourly_usd: dict[str, float] = Field(default_factory=dict)
    advisory: str | None = None


class GcpProviderConfigStatus(StrictModel):
    configured: bool
    available: bool
    project: str | None = None
    auth_mode: str = "unconfigured"
    default_zones: list[str] = Field(default_factory=list)
    default_g2_zones: list[str] = Field(default_factory=list)
    all_us_g4_zones: list[str] = Field(default_factory=list)
    all_us_g2_zones: list[str] = Field(default_factory=list)
    ssh_user: str = "bmsworker"
    image_uri: str = ""
    quotas: GcpQuotaSummary
    presets: list[GcpMachinePreset] = Field(default_factory=list)
    message: str = ""


class GcpCreateInstanceRequest(StrictModel):
    machine_type: str = Field(default="g4-standard-48", pattern=GCP_MACHINE_TYPE_PATTERN)
    provisioning_model: GcpProvisioningModel = "SPOT"
    termination_action: GcpTerminationAction = "DELETE"
    zone: str = Field(default="auto", min_length=1, max_length=64)
    regions: list[str] = Field(default_factory=list, max_length=16)
    role: GcpWorkerRole = "compute_worker"
    msa_server_profile: GcpMsaServerProfile | None = None
    workflow_packs: list[GcpWorkflowPackId] = Field(default_factory=list, max_length=6)
    local_ssd_count: int = Field(default=0, ge=0, le=8)
    boot_disk_gb: int = Field(default=200, ge=50, le=450)
    max_run_duration_seconds: int = Field(default=14400, ge=600, le=604800)
    request_valid_for_seconds: int = Field(default=0, ge=0, le=7200)
    name: str | None = Field(default=None, max_length=63)
    confirm: bool = False

    @field_validator("zone")
    @classmethod
    def validate_zone(cls, value: str) -> str:
        if value == "auto" or re.fullmatch(GCP_ZONE_PATTERN, value):
            return value
        raise ValueError("zone must be 'auto' or a valid GCP Compute Engine zone")

    @field_validator("regions")
    @classmethod
    def validate_regions(cls, value: list[str]) -> list[str]:
        deduped: list[str] = []
        for region in value:
            if not isinstance(region, str) or not re.fullmatch(GCP_REGION_PATTERN, region):
                raise ValueError(f"regions contains invalid GCP region: {region!r}")
            if region not in deduped:
                deduped.append(region)
        return deduped

    @field_validator("workflow_packs")
    @classmethod
    def validate_workflow_packs(cls, value: list[GcpWorkflowPackId]) -> list[GcpWorkflowPackId]:
        deduped: list[GcpWorkflowPackId] = []
        for pack in value:
            if pack not in deduped:
                deduped.append(pack)
        return deduped

    @model_validator(mode="after")
    def validate_zone_and_regions(self) -> "GcpCreateInstanceRequest":
        if self.zone != "auto" and self.regions:
            zone_region = self.zone.rsplit("-", 1)[0]
            if zone_region not in self.regions:
                raise ValueError(
                    f"zone '{self.zone}' (region '{zone_region}') is not in requested regions"
                )
        if self.role == "msa_server":
            if self.msa_server_profile is None:
                self.msa_server_profile = "full"
        elif self.msa_server_profile is not None:
            raise ValueError("msa_server_profile is only valid when role is 'msa_server'")
        return self

    @field_validator("request_valid_for_seconds")
    @classmethod
    def validate_request_valid_for_seconds(cls, value: int) -> int:
        if value == 0 or 90 <= value <= 7200:
            return value
        raise ValueError("request_valid_for_seconds must be 0 or between 90 and 7200")

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not re.fullmatch(GCP_INSTANCE_NAME_PATTERN, value):
            raise ValueError("name must match GCP instance naming rules")
        return value


class GcpInstanceActionRequest(StrictModel):
    confirm: bool = False
    force: bool = False


class GcpInstanceActionResponse(StrictModel):
    action: Literal["start", "stop", "delete"]
    ok: bool
    instance_id: str
    target_id: str | None = None
    requires_reattach: bool = False
    message: str = ""


class TargetPartitionPolicy(StrictModel):
    max_vram_mb: int | None = Field(default=None, ge=512)
    reserved_vram_mb: int = Field(default=0, ge=0)
    max_concurrent_jobs: int | None = Field(default=None, ge=1, le=64)
    target_vram_fill: float | None = Field(default=None, ge=0.05, le=0.99)


class TargetPartitionPatchRequest(StrictModel):
    max_vram_mb: int | None = Field(default=None, ge=512)
    reserved_vram_mb: int | None = Field(default=None, ge=0)
    max_concurrent_jobs: int | None = Field(default=None, ge=1, le=64)
    target_vram_fill: float | None = Field(default=None, ge=0.05, le=0.99)


class RemoteFileRecord(StrictModel):
    relative_path: str = Field(min_length=1, max_length=2000)
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=SHA256_PATTERN)
    role: Literal["source", "input", "runtime", "result", "log", "receipt"]
    link_target: str | None = Field(default=None, max_length=2000)
    mode: int = Field(default=0o644, ge=0, le=0o777, strict=True)

    @field_validator("relative_path")
    @classmethod
    def validate_relative_path(cls, value: str) -> str:
        return _clean_relative_posix_path(value, field="relative_path")


class RemoteExecutionEnvelope(StrictModel):
    schema_name: Literal["bms.remote-execution.v1"] = Field(
        default="bms.remote-execution.v1", alias="schema", serialization_alias="schema"
    )
    job_id: str
    root_job_id: str
    parent_job_id: str | None
    attempt_id: str
    execution_target_id: str
    source_revision: str
    source_tree: str
    source_archive_sha256: str = Field(pattern=SHA256_PATTERN)
    command: list[str] = Field(min_length=1)
    working_directory: str
    environment: dict[str, str] = Field(default_factory=dict)
    output_directory: str
    resource_monitor: dict[str, Any] | None = None
    expected_result_contract: dict[str, Any]
    path_map: dict[str, str]
    files: list[RemoteFileRecord]
    created_at: datetime


class RemoteAttemptStatus(StrictModel):
    diagnostic_offsets: dict[Literal["nextflow.log", "supervisor.log", "component-root.log", "internal_mtime_ns"], int] | None = Field(default=None, max_length=4)
    generation: int = Field(default=0, ge=0, strict=True)
    native_output_directory: str | None = None
    control_group: str | None = None
    plan_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    continuation_lease_id: str | None = None
    checkpoints: list[dict[str, Any]] = Field(default_factory=list)
    activity: RemoteWorkflowActivity | None = None
    boot_id: str | None = None
    quiescent: bool = False
    schema_name: Literal["bms.remote-attempt-status.v1"] = Field(
        default="bms.remote-attempt-status.v1", alias="schema", serialization_alias="schema"
    )
    attempt_id: str
    job_id: str
    state: Literal[
        "staging", "prepared", "running", "paused", "awaiting_input", "cancelling", "cancelled", "succeeded", "failed", "lost"
    ]
    supervisor_pid: int | None = None
    supervisor_start_ticks: int | None = None
    workflow_pid: int | None = None
    workflow_start_ticks: int | None = None
    exit_code: int | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    result_manifest_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    error: str | None = Field(default=None, max_length=4000)


class RemoteResultManifest(StrictModel):
    generation: int = Field(default=0, ge=0, strict=True)
    schema_name: Literal["bms.remote-result-manifest.v1", "bms.remote-result-manifest.v2"] = Field(
        default="bms.remote-result-manifest.v1", alias="schema", serialization_alias="schema"
    )
    attempt_id: str
    job_id: str
    exit_code: int
    completed_at: datetime
    artifacts: list[RemoteFileRecord]
    directories: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def directory_wire_revision(cls, value):
        if isinstance(value, dict):
            schema = value.get("schema", value.get("schema_name", "bms.remote-result-manifest.v1"))
            if schema == "bms.remote-result-manifest.v1" and "directories" in value:
                raise ValueError("v1 does not declare directories")
            if schema == "bms.remote-result-manifest.v2" and "directories" not in value:
                raise ValueError("v2 requires explicit directories")
        return value

    @model_serializer(mode="wrap")
    def serialize_revision(self, handler):
        value = handler(self)
        if self.schema_name == "bms.remote-result-manifest.v1":
            value.pop("directories", None)
        return value

    @field_validator("directories")
    @classmethod
    def clean_directories(cls, values):
        for value in values:
            _clean_relative_posix_path(value, field="directories")
            if "\\" in value or "\x00" in value:
                raise ValueError("unsafe directory path")
        if len(values) != len(set(values)):
            raise ValueError("duplicate directory paths")
        return values

    source_revision: str
    source_tree: str
    execution_envelope_sha256: str = Field(pattern=SHA256_PATTERN)

    @model_validator(mode="after")
    def validate_unique_artifacts(self) -> "RemoteResultManifest":
        paths = [artifact.relative_path for artifact in self.artifacts]
        if len(paths) != len(set(paths)):
            raise ValueError("artifacts contains duplicate relative_path values")
        files = set(paths)
        directories = set(self.directories)
        for path in [*paths, *self.directories]:
            if path in directories and path in files:
                raise ValueError("file/directory path collision")
            if any(parent.as_posix() in files for parent in PurePosixPath(path).parents):
                raise ValueError("file path is an ancestor of another entry")
        return self
