"""Google Compute Engine (GCP) remote GPU worker client and Cloud Quotas inspector."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time
from typing import Any, AsyncIterator
import urllib.parse

import httpx

from .contracts import (
    GCP_INSTANCE_NAME_PATTERN,
    GCP_MACHINE_TYPE_PATTERN,
    GCP_REGION_PATTERN,
    GCP_WORKFLOW_PACK_IDS,
    GCP_ZONE_PATTERN,
    DiscoveredExecutionTarget,
    ExecutionTargetInventoryResponse,
    GcpCreateInstanceRequest,
    GcpMachinePreset,
    GcpProviderConfigStatus,
    GcpQuotaSummary,
    GcpMsaServerProfile,
    GcpWorkerRole,
    SSHEndpoint,
)
from .transport import RemoteTransportError, private_key_path

try:
    import google.auth as google_auth
    from google.auth import exceptions as google_auth_exceptions
    from google.auth import transport as google_auth_transport
    from google.oauth2 import credentials as google_oauth2_credentials
    from google.oauth2 import service_account as google_service_account
except ImportError:  # pragma: no cover - installed in API runtime environment
    google_auth = None  # type: ignore[assignment]
    google_auth_exceptions = None  # type: ignore[assignment]
    google_auth_transport = None  # type: ignore[assignment]
    google_oauth2_credentials = None  # type: ignore[assignment]
    google_service_account = None  # type: ignore[assignment]

COMPUTE_API_BASE = "https://compute.googleapis.com/compute/v1"
CLOUD_QUOTAS_API_BASE = "https://cloudquotas.googleapis.com/v1"
COMPUTE_SCOPES: tuple[str, ...] = ("https://www.googleapis.com/auth/cloud-platform",)

ALLOWED_API_HOSTS: frozenset[str] = frozenset({
    "compute.googleapis.com",
    "cloudquotas.googleapis.com",
})
ALLOWED_OAUTH_HOSTS: frozenset[str] = frozenset({
    "oauth2.googleapis.com",
    "sts.googleapis.com",
    "iamcredentials.googleapis.com",
    "accounts.google.com",
})

MAX_API_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_OAUTH_RESPONSE_BYTES = 256 * 1024
MAX_AGGREGATED_LIST_PAGES = 25
DEFAULT_API_TIMEOUT_SECONDS = 30.0
DEFAULT_OAUTH_TIMEOUT_SECONDS = 15.0
DEFAULT_OP_WAIT_REQUEST_TIMEOUT_SECONDS = 130.0
DEFAULT_OPERATION_TIMEOUT_SECONDS = 300.0
DEFAULT_OPERATION_POLL_INTERVAL_SECONDS = 2.0
DEFAULT_TOKEN_TTL_SECONDS = 3600.0
TOKEN_EARLY_REFRESH_SECONDS = 60.0

DEFAULT_G4_ZONES: tuple[str, ...] = (
    "us-central1-b",
    "us-central1-c",
    "us-central1-f",
    "us-south1-a",
    "us-south1-b",
    "us-east5-a",
    "us-east5-b",
    "us-east5-c",
)
DEFAULT_G2_ZONES: tuple[str, ...] = (
    "us-central1-a",
    "us-central1-b",
    "us-central1-c",
)
ALL_US_G4_ZONES: tuple[str, ...] = (
    "us-central1-b",
    "us-central1-c",
    "us-central1-f",
    "us-south1-a",
    "us-south1-b",
    "us-east5-a",
    "us-east5-b",
    "us-east5-c",
    "us-east1-b",
    "us-east1-d",
    "us-east4-b",
    "us-east4-c",
    "us-west1-a",
    "us-west1-b",
    "us-west1-c",
    "us-west3-a",
    "us-west4-a",
    "us-west4-b",
    "us-west4-c",
)
ALL_US_G2_ZONES: tuple[str, ...] = (
    "us-central1-a",
    "us-central1-b",
    "us-central1-c",
    "us-east1-b",
    "us-east1-c",
    "us-east4-a",
    "us-east4-c",
    "us-west1-a",
    "us-west1-b",
    "us-west4-a",
    "us-west4-c",
)
DEFAULT_SSH_USER = "bmsworker"
DEFAULT_IMAGE_URI = (
    "projects/deeplearning-platform-release/global/images/family/"
    "common-cu129-ubuntu-2404-nvidia-580"
)
DEFAULT_LABEL_KEY = "bms-worker"

GCP_PROJECT_PATTERN = r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$"
GCP_SSH_USER_PATTERN = r"^[a-z_][a-z0-9_-]{0,31}$"
GCP_IMAGE_URI_PATTERN = r"^projects/[a-z0-9-]+/global/images/(family/)?[a-z0-9-]+$"
GCP_LABEL_KEY_PATTERN = r"^[a-z][a-z0-9_-]{0,62}$"
GCP_OPERATION_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"

_PROJECT_RE = re.compile(GCP_PROJECT_PATTERN)
_REGION_RE = re.compile(GCP_REGION_PATTERN)
_ZONE_RE = re.compile(GCP_ZONE_PATTERN)
_INSTANCE_NAME_RE = re.compile(GCP_INSTANCE_NAME_PATTERN)
_MACHINE_TYPE_RE = re.compile(GCP_MACHINE_TYPE_PATTERN)
_SSH_USER_RE = re.compile(GCP_SSH_USER_PATTERN)
_IMAGE_URI_RE = re.compile(GCP_IMAGE_URI_PATTERN)
_LABEL_KEY_RE = re.compile(GCP_LABEL_KEY_PATTERN)
_OPERATION_NAME_RE = re.compile(GCP_OPERATION_NAME_PATTERN)
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,254}$")

_PUBKEY_PREFIXES: tuple[str, ...] = (
    "ssh-ed25519 ",
    "ssh-rsa ",
    "ecdsa-sha2-",
    "sk-ssh-ed25519@",
    "sk-ecdsa-sha2-",
)

_QUOTA_ID_GPUS_ALL_REGIONS = "GPUS-ALL-REGIONS-per-project"
_QUOTA_ID_RTX_PRO_6000_PREEMPTIBLE = "PREEMPTIBLE-NVIDIA-RTX-PRO-6000-GPUS-per-project-region"
_QUOTA_ID_GPUS_PER_FAMILY = "GPUS-PER-GPU-FAMILY-per-project-region"
_QUOTA_ID_L4_STANDARD = "NVIDIA-L4-GPUS-per-project-region"
_QUOTA_ID_L4_PREEMPTIBLE = "PREEMPTIBLE-NVIDIA-L4-GPUS-per-project-region"
_QUOTA_ID_HYPERDISK_BALANCED_GB = "HDB-TOTAL-GB-per-project-region"
_QUOTA_ID_LOCAL_SSD_PER_VM_FAMILY = "LOCAL-SSD-TOTAL-GB-PER-VM-FAMILY-per-project-region"
_VALID_WORKFLOW_PACK_IDS: frozenset[str] = frozenset(GCP_WORKFLOW_PACK_IDS)

_FRACTIONAL_G4_ADVISORY = (
    "Fractional G4 shapes require us-central1-b and a -grid-gcp vGPU guest driver "
    "image with the default Compute Engine service account preserved."
)
_G2_FLEX_START_ADVISORY = (
    "G2 Flex-start bills at On-Demand rates (no Dynamic Workload Scheduler discount)."
)

_EXHAUSTED_ERROR_CODES: frozenset[str] = frozenset({
    "ZONE_RESOURCE_POOL_EXHAUSTED",
    "ZONE_RESOURCE_POOL_EXHAUSTED_WITH_DETAILS",
    "RESOURCE_POOL_EXHAUSTED",
})

# Cache maps credential fingerprint -> (access_token, quota_project_header, auth_mode, expires_mono).
_ACCESS_TOKEN_CACHE: dict[str, tuple[str, str | None, str, float]] = {}


class GcpError(RuntimeError):
    """Base error for GCP Compute Engine remote worker operations."""


class GcpConfigurationError(GcpError):
    """GCP credentials, project, or runtime settings are missing or invalid."""


class GcpTransportError(GcpError):
    """Network/transport/protocol failure reaching GCP APIs (no raw headers chained)."""


class GcpApiError(GcpError):
    """Error returned by a GCP REST API or asynchronous zone operation."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.reason = reason


class GcpZoneExhaustedError(GcpApiError):
    """Target GCP zone(s) lack available GPU/VM capacity."""


@dataclass(frozen=True, slots=True)
class _MachineSpec:
    machine_type: str
    label: str
    family: str
    gpu_name: str
    gpu_count: int
    # Single-GPU VRAM in MiB (matches BMS's per-GPU gpu_vram_mb convention in
    # vast.py, gpu_orchestrator.py, and conformational_mapping/submission.py).
    gpu_vram_mb: int
    vcpus: int
    memory_gb: int
    disk_type: str
    fractional: bool
    estimated_hourly_usd: Mapping[str, float]
    max_local_ssds: int = 0
    advisory: str | None = None
    in_presets: bool = False


_MACHINE_SPECS: dict[str, _MachineSpec] = {
    "g4-standard-48": _MachineSpec(
        machine_type="g4-standard-48",
        label="G4 · 1× RTX PRO 6000 (96 GB)",
        family="g4",
        gpu_name="NVIDIA RTX PRO 6000 Blackwell",
        gpu_count=1,
        gpu_vram_mb=98304,
        vcpus=48,
        memory_gb=180,
        disk_type="hyperdisk-balanced",
        fractional=False,
        estimated_hourly_usd={"SPOT": 1.738, "FLEX_START": 2.250, "STANDARD": 4.500},
        max_local_ssds=4,
        advisory=None,
        in_presets=True,
    ),
    "g4-standard-24": _MachineSpec(
        machine_type="g4-standard-24",
        label="G4 · ½× RTX PRO 6000 (48 GB fractional)",
        family="g4",
        gpu_name="NVIDIA RTX PRO 6000 Blackwell (1/2 fractional)",
        gpu_count=1,
        gpu_vram_mb=49152,
        vcpus=24,
        memory_gb=90,
        disk_type="hyperdisk-balanced",
        fractional=True,
        estimated_hourly_usd={"SPOT": 0.999, "FLEX_START": 1.294, "STANDARD": 2.588},
        max_local_ssds=2,
        advisory=_FRACTIONAL_G4_ADVISORY,
        in_presets=True,
    ),
    "g4-standard-12": _MachineSpec(
        machine_type="g4-standard-12",
        label="G4 · ¼× RTX PRO 6000 (24 GB fractional)",
        family="g4",
        gpu_name="NVIDIA RTX PRO 6000 Blackwell (1/4 fractional)",
        gpu_count=1,
        gpu_vram_mb=24576,
        vcpus=12,
        memory_gb=45,
        disk_type="hyperdisk-balanced",
        fractional=True,
        estimated_hourly_usd={"SPOT": 0.500, "FLEX_START": 0.647, "STANDARD": 1.294},
        max_local_ssds=1,
        advisory=_FRACTIONAL_G4_ADVISORY,
        in_presets=True,
    ),
    "g4-standard-96": _MachineSpec(
        machine_type="g4-standard-96",
        label="G4 · 2× RTX PRO 6000 (2× 96 GB)",
        family="g4",
        gpu_name="NVIDIA RTX PRO 6000 Blackwell",
        gpu_count=2,
        gpu_vram_mb=98304,
        vcpus=96,
        memory_gb=360,
        disk_type="hyperdisk-balanced",
        fractional=False,
        estimated_hourly_usd={"SPOT": 3.476, "FLEX_START": 4.500, "STANDARD": 9.000},
        max_local_ssds=8,
        advisory=None,
        in_presets=True,
    ),
    "g2-standard-8": _MachineSpec(
        machine_type="g2-standard-8",
        label="G2 · 1× NVIDIA L4 (24 GB)",
        family="g2",
        gpu_name="NVIDIA L4",
        gpu_count=1,
        gpu_vram_mb=24576,
        vcpus=8,
        memory_gb=32,
        disk_type="pd-balanced",
        fractional=False,
        estimated_hourly_usd={"SPOT": 0.511, "FLEX_START": 0.854, "STANDARD": 0.854},
        max_local_ssds=1,
        advisory=_G2_FLEX_START_ADVISORY,
        in_presets=True,
    ),
    "g2-standard-12": _MachineSpec(
        machine_type="g2-standard-12",
        label="G2 · 1× NVIDIA L4 (24 GB, 12 vCPU)",
        family="g2",
        gpu_name="NVIDIA L4",
        gpu_count=1,
        gpu_vram_mb=24576,
        vcpus=12,
        memory_gb=48,
        disk_type="pd-balanced",
        fractional=False,
        estimated_hourly_usd={"SPOT": 0.599, "FLEX_START": 1.000, "STANDARD": 1.000},
        max_local_ssds=1,
        advisory=_G2_FLEX_START_ADVISORY,
        in_presets=True,
    ),
    # Non-preset shapes supported for discovery/normalization.
    "g4-standard-6": _MachineSpec(
        machine_type="g4-standard-6",
        label="G4 · ⅛× RTX PRO 6000 (12 GB fractional)",
        family="g4",
        gpu_name="NVIDIA RTX PRO 6000 Blackwell (1/8 fractional)",
        gpu_count=1,
        gpu_vram_mb=12288,
        vcpus=6,
        memory_gb=22,
        disk_type="hyperdisk-balanced",
        fractional=True,
        estimated_hourly_usd={"SPOT": 0.250, "FLEX_START": 0.324, "STANDARD": 0.647},
        max_local_ssds=0,
        advisory=_FRACTIONAL_G4_ADVISORY,
        in_presets=False,
    ),
    "g4-standard-192": _MachineSpec(
        machine_type="g4-standard-192",
        label="G4 · 4× RTX PRO 6000 (4× 96 GB)",
        family="g4",
        gpu_name="NVIDIA RTX PRO 6000 Blackwell",
        gpu_count=4,
        gpu_vram_mb=98304,
        vcpus=192,
        memory_gb=720,
        disk_type="hyperdisk-balanced",
        fractional=False,
        estimated_hourly_usd={"SPOT": 6.952, "FLEX_START": 9.000, "STANDARD": 18.000},
        max_local_ssds=16,
        advisory=None,
        in_presets=False,
    ),
    "g4-standard-384": _MachineSpec(
        machine_type="g4-standard-384",
        label="G4 · 8× RTX PRO 6000 (8× 96 GB)",
        family="g4",
        gpu_name="NVIDIA RTX PRO 6000 Blackwell",
        gpu_count=8,
        gpu_vram_mb=98304,
        vcpus=384,
        memory_gb=1440,
        disk_type="hyperdisk-balanced",
        fractional=False,
        estimated_hourly_usd={"SPOT": 13.904, "FLEX_START": 18.000, "STANDARD": 36.000},
        max_local_ssds=32,
        advisory=None,
        in_presets=False,
    ),
    "g2-standard-4": _MachineSpec(
        machine_type="g2-standard-4",
        label="G2 · 1× NVIDIA L4 (24 GB, 4 vCPU)",
        family="g2",
        gpu_name="NVIDIA L4",
        gpu_count=1,
        gpu_vram_mb=24576,
        vcpus=4,
        memory_gb=16,
        disk_type="pd-balanced",
        fractional=False,
        estimated_hourly_usd={},
        max_local_ssds=0,
        advisory=_G2_FLEX_START_ADVISORY,
        in_presets=False,
    ),
    "g2-standard-16": _MachineSpec(
        machine_type="g2-standard-16",
        label="G2 · 1× NVIDIA L4 (24 GB, 16 vCPU)",
        family="g2",
        gpu_name="NVIDIA L4",
        gpu_count=1,
        gpu_vram_mb=24576,
        vcpus=16,
        memory_gb=64,
        disk_type="pd-balanced",
        fractional=False,
        estimated_hourly_usd={},
        max_local_ssds=1,
        advisory=_G2_FLEX_START_ADVISORY,
        in_presets=False,
    ),
    "g2-standard-24": _MachineSpec(
        machine_type="g2-standard-24",
        label="G2 · 2× NVIDIA L4 (2× 24 GB)",
        family="g2",
        gpu_name="NVIDIA L4",
        gpu_count=2,
        gpu_vram_mb=24576,
        vcpus=24,
        memory_gb=96,
        disk_type="pd-balanced",
        fractional=False,
        estimated_hourly_usd={},
        max_local_ssds=2,
        advisory=_G2_FLEX_START_ADVISORY,
        in_presets=False,
    ),
    "g2-standard-32": _MachineSpec(
        machine_type="g2-standard-32",
        label="G2 · 1× NVIDIA L4 (24 GB, 32 vCPU)",
        family="g2",
        gpu_name="NVIDIA L4",
        gpu_count=1,
        gpu_vram_mb=24576,
        vcpus=32,
        memory_gb=128,
        disk_type="pd-balanced",
        fractional=False,
        estimated_hourly_usd={},
        max_local_ssds=2,
        advisory=_G2_FLEX_START_ADVISORY,
        in_presets=False,
    ),
    "g2-standard-48": _MachineSpec(
        machine_type="g2-standard-48",
        label="G2 · 4× NVIDIA L4 (4× 24 GB)",
        family="g2",
        gpu_name="NVIDIA L4",
        gpu_count=4,
        gpu_vram_mb=24576,
        vcpus=48,
        memory_gb=192,
        disk_type="pd-balanced",
        fractional=False,
        estimated_hourly_usd={},
        max_local_ssds=4,
        advisory=_G2_FLEX_START_ADVISORY,
        in_presets=False,
    ),
    "g2-standard-96": _MachineSpec(
        machine_type="g2-standard-96",
        label="G2 · 8× NVIDIA L4 (8× 24 GB)",
        family="g2",
        gpu_name="NVIDIA L4",
        gpu_count=8,
        gpu_vram_mb=24576,
        vcpus=96,
        memory_gb=384,
        disk_type="pd-balanced",
        fractional=False,
        estimated_hourly_usd={},
        max_local_ssds=8,
        advisory=_G2_FLEX_START_ADVISORY,
        in_presets=False,
    ),
}

_PRESET_ORDER: tuple[str, ...] = (
    "g4-standard-48",
    "g4-standard-24",
    "g4-standard-12",
    "g4-standard-96",
    "g2-standard-8",
    "g2-standard-12",
)

_ACCELERATOR_METADATA: dict[str, tuple[str, int]] = {
    "nvidia-rtx-pro-6000": ("NVIDIA RTX PRO 6000 Blackwell", 98304),
    "nvidia-l4": ("NVIDIA L4", 24576),
    "nvidia-tesla-t4": ("NVIDIA T4", 16384),
    "nvidia-tesla-a100": ("NVIDIA A100 40GB", 40960),
    "nvidia-a100-80gb": ("NVIDIA A100 80GB", 81920),
    "nvidia-h100-80gb": ("NVIDIA H100 80GB", 81920),
    "nvidia-h100-mega-80gb": ("NVIDIA H100 80GB", 81920),
    "nvidia-h200-141gb": ("NVIDIA H200 141GB", 144384),
    "nvidia-b200": ("NVIDIA B200", 184320),
}


@dataclass(frozen=True, slots=True)
class GcpConfig:
    project: str
    credentials_path: Path | None
    credentials_path_explicit: bool
    quota_project_override: str | None
    default_zones: tuple[str, ...]
    default_g2_zones: tuple[str, ...]
    ssh_user: str
    image_uri: str
    label_key: str
    discover_all_gpu: bool


def clear_access_token_cache() -> None:
    """Clear the in-memory GCP OAuth2 access token cache."""
    _ACCESS_TOKEN_CACHE.clear()


def validate_project(project: str) -> str:
    if not isinstance(project, str) or not _PROJECT_RE.fullmatch(project):
        raise ValueError("Invalid GCP project ID")
    return project


def validate_zone(zone: str) -> str:
    if not isinstance(zone, str) or not _ZONE_RE.fullmatch(zone):
        raise ValueError("Invalid GCP zone")
    return zone


def validate_region(region: str) -> str:
    if not isinstance(region, str) or not _REGION_RE.fullmatch(region):
        raise ValueError("Invalid GCP region")
    return region


def validate_instance_name(name: str) -> str:
    if not isinstance(name, str) or not _INSTANCE_NAME_RE.fullmatch(name):
        raise ValueError("Invalid GCP instance name")
    return name


def validate_machine_type(machine_type: str) -> str:
    if not isinstance(machine_type, str) or not _MACHINE_TYPE_RE.fullmatch(machine_type):
        raise ValueError("Invalid GCP machine type")
    return machine_type


def validate_ssh_user(user: str) -> str:
    if not isinstance(user, str) or user == "root" or not _SSH_USER_RE.fullmatch(user):
        raise ValueError("Invalid GCP SSH username (root is forbidden)")
    return user


def validate_image_uri(image_uri: str) -> str:
    if not isinstance(image_uri, str) or not _IMAGE_URI_RE.fullmatch(image_uri):
        raise ValueError("Invalid GCP Compute Engine image URI")
    return image_uri


def validate_label_key(label_key: str) -> str:
    if not isinstance(label_key, str) or not _LABEL_KEY_RE.fullmatch(label_key):
        raise ValueError("Invalid GCP label key")
    return label_key


def validate_operation_name(operation_name: str) -> str:
    if not isinstance(operation_name, str) or not _OPERATION_NAME_RE.fullmatch(operation_name):
        raise ValueError("Invalid GCP zone operation name")
    return operation_name


def parse_instance_id(instance_id: str) -> tuple[str, str]:
    """Split and validate a '<zone>:<instance_name>' GCP instance identifier."""
    if not isinstance(instance_id, str):
        raise ValueError("Invalid GCP instance identifier")
    zone, sep, name = instance_id.partition(":")
    if not sep:
        raise ValueError("GCP instance identifier must use '<zone>:<name>' format")
    return validate_zone(zone), validate_instance_name(name)


def zone_to_region(zone: str) -> str:
    clean_zone = validate_zone(zone)
    return clean_zone.rsplit("-", 1)[0]


def boot_disk_type_for_machine(machine_type: str) -> str:
    """Return the optimal GCE boot disk type for a machine shape."""
    clean = machine_type.strip().lower()
    if clean.startswith(("g4-", "a3-ultra", "c3-", "c4-")):
        return "hyperdisk-balanced"
    return "pd-balanced"


def machine_family(machine_type: str) -> str:
    clean = machine_type.strip().lower()
    return clean.split("-", 1)[0] or "gcp"


def is_fractional_g4(machine_type: str) -> bool:
    return machine_type.strip().lower() in {"g4-standard-6", "g4-standard-12", "g4-standard-24"}


def max_local_ssds_for_machine(machine_type: str) -> int:
    """Return the maximum number of NVMe Local SSD partitions supported by a machine shape."""
    spec = _MACHINE_SPECS.get(machine_type.strip().lower())
    return spec.max_local_ssds if spec is not None else 0


def _merge_zone_order(primary: Sequence[str], catalog: Sequence[str]) -> list[str]:
    merged: list[str] = []
    for zone in (*primary, *catalog):
        if zone not in merged:
            merged.append(zone)
    return merged


def candidate_zones_for_machine(
    machine_type: str,
    *,
    default_zones: Sequence[str] = DEFAULT_G4_ZONES,
    default_g2_zones: Sequence[str] = DEFAULT_G2_ZONES,
    regions: Sequence[str] | None = None,
    include_all_us: bool = False,
) -> list[str]:
    """Return ordered candidate zones for the requested machine shape and optional regions."""
    clean = machine_type.strip().lower()
    is_g2 = clean.startswith("g2-")
    if regions:
        clean_regions: list[str] = []
        for raw_region in regions:
            reg = validate_region(raw_region)
            if reg not in clean_regions:
                clean_regions.append(reg)
        if is_g2:
            pool = _merge_zone_order(default_g2_zones, ALL_US_G2_ZONES)
        else:
            pool = _merge_zone_order(default_zones, ALL_US_G4_ZONES)
            if is_fractional_g4(clean) and "us-central1-b" in pool:
                pool = ["us-central1-b", *[z for z in pool if z != "us-central1-b"]]
        matched: list[str] = []
        for region in clean_regions:
            for z in pool:
                if zone_to_region(z) == region and z not in matched:
                    matched.append(z)
        if not matched:
            raise ValueError(
                f"None of the requested GCP regions ({', '.join(clean_regions)}) "
                f"support machine type {clean}"
            )
        return matched

    if is_g2:
        if include_all_us:
            return _merge_zone_order(default_g2_zones, ALL_US_G2_ZONES)
        return list(default_g2_zones)

    zones = (
        _merge_zone_order(default_zones, ALL_US_G4_ZONES)
        if include_all_us
        else list(default_zones)
    )
    if is_fractional_g4(clean):
        if "us-central1-b" in zones:
            return ["us-central1-b", *[z for z in zones if z != "us-central1-b"]]
        return zones if zones else ["us-central1-b"]
    return zones


def estimate_hourly_rate_usd(
    machine_type: str,
    provisioning_model: str,
) -> float | None:
    spec = _MACHINE_SPECS.get(machine_type.strip().lower())
    if spec is None:
        return None
    rate = spec.estimated_hourly_usd.get(provisioning_model.strip().upper())
    return float(rate) if rate is not None else None


def list_machine_presets(
    *,
    default_zones: Sequence[str] = DEFAULT_G4_ZONES,
    default_g2_zones: Sequence[str] = DEFAULT_G2_ZONES,
) -> list[GcpMachinePreset]:
    presets: list[GcpMachinePreset] = []
    for machine_type in _PRESET_ORDER:
        spec = _MACHINE_SPECS[machine_type]
        presets.append(
            GcpMachinePreset(
                machine_type=spec.machine_type,
                label=spec.label,
                family=spec.family,
                gpu_name=spec.gpu_name,
                gpu_count=spec.gpu_count,
                gpu_vram_mb=spec.gpu_vram_mb,
                vcpus=spec.vcpus,
                memory_gb=spec.memory_gb,
                disk_type=spec.disk_type,
                max_local_ssds=max_local_ssds_for_machine(spec.machine_type),
                fractional=spec.fractional,
                candidate_zones=candidate_zones_for_machine(
                    spec.machine_type,
                    default_zones=default_zones,
                    default_g2_zones=default_g2_zones,
                    include_all_us=True,
                ),
                estimated_hourly_usd=dict(spec.estimated_hourly_usd),
                advisory=spec.advisory,
            )
        )
    return presets


def _default_adc_path() -> Path:
    return Path.home() / ".config" / "gcloud" / "application_default_credentials.json"


def _read_json_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _project_from_credential_dict(data: Mapping[str, Any]) -> str | None:
    for key in ("project_id", "quota_project_id"):
        raw = data.get(key)
        if isinstance(raw, str):
            cleaned = raw.strip()
            if cleaned and _PROJECT_RE.fullmatch(cleaned):
                return cleaned
    return None


def _parse_zones_csv(raw: str | None, *, default: tuple[str, ...], env_name: str) -> tuple[str, ...]:
    if raw is None or not raw.strip():
        return default
    seen: list[str] = []
    for part in raw.split(","):
        zone = part.strip()
        if not zone:
            continue
        try:
            clean_zone = validate_zone(zone)
        except ValueError as exc:
            raise GcpConfigurationError(f"Invalid zone in {env_name}") from exc
        if clean_zone not in seen:
            seen.append(clean_zone)
    if not seen:
        return default
    return tuple(seen)


def _parse_zones_env_safe(env_name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    try:
        return _parse_zones_csv(os.getenv(env_name), default=default, env_name=env_name)
    except GcpConfigurationError:
        return default


def _parse_ssh_user_safe() -> str:
    raw = os.getenv("BMS_GCP_SSH_USER", DEFAULT_SSH_USER).strip() or DEFAULT_SSH_USER
    try:
        return validate_ssh_user(raw)
    except ValueError:
        return DEFAULT_SSH_USER


def _parse_image_uri_safe() -> str:
    raw = os.getenv("BMS_GCP_IMAGE_URI", DEFAULT_IMAGE_URI).strip() or DEFAULT_IMAGE_URI
    try:
        return validate_image_uri(raw)
    except ValueError:
        return DEFAULT_IMAGE_URI


def is_configured() -> bool:
    """Return True only when BMS_GCP_PROJECT or explicit BMS_GCP_CREDENTIALS_PATH is configured.

    Never activates solely from ambient gcloud ADC credentials when neither
    BMS_GCP_PROJECT nor BMS_GCP_CREDENTIALS_PATH is set.
    """
    env_project = os.getenv("BMS_GCP_PROJECT", "").strip()
    env_cred_path = os.getenv("BMS_GCP_CREDENTIALS_PATH", "").strip()
    if not env_project and not env_cred_path:
        return False

    if env_project:
        if not _PROJECT_RE.fullmatch(env_project):
            return False

    if env_cred_path:
        cred_data = _read_json_file(Path(env_cred_path).expanduser())
        if cred_data is None:
            return False
        if not env_project and _project_from_credential_dict(cred_data) is None:
            return False

    return True


def load_config() -> GcpConfig:
    """Load and validate GCP Compute Engine configuration from environment variables."""
    env_project = os.getenv("BMS_GCP_PROJECT", "").strip()
    env_cred_path = os.getenv("BMS_GCP_CREDENTIALS_PATH", "").strip()

    if not env_project and not env_cred_path:
        raise GcpConfigurationError(
            "GCP Compute Engine is not configured; set BMS_GCP_PROJECT or BMS_GCP_CREDENTIALS_PATH"
        )

    credentials_path: Path | None = None
    credentials_path_explicit = False
    cred_data: dict[str, Any] | None = None

    if env_cred_path:
        credentials_path_explicit = True
        credentials_path = Path(env_cred_path).expanduser()
        cred_data = _read_json_file(credentials_path)
        if cred_data is None:
            raise GcpConfigurationError(
                "Configured BMS_GCP_CREDENTIALS_PATH is unreadable or invalid JSON"
            )
    else:
        gac = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
        if gac:
            candidate = Path(gac).expanduser()
            if not candidate.is_file():
                raise GcpConfigurationError(
                    "Configured GOOGLE_APPLICATION_CREDENTIALS file is unavailable"
                )
            credentials_path = candidate
            cred_data = _read_json_file(candidate)
            if cred_data is None:
                raise GcpConfigurationError(
                    "Configured GOOGLE_APPLICATION_CREDENTIALS file is unreadable or invalid JSON"
                )
        else:
            adc_path = _default_adc_path()
            if adc_path.is_file():
                credentials_path = adc_path
                cred_data = _read_json_file(adc_path)

    if env_project:
        try:
            project = validate_project(env_project)
        except ValueError as exc:
            raise GcpConfigurationError("BMS_GCP_PROJECT is not a valid GCP project ID") from exc
    else:
        resolved_project = _project_from_credential_dict(cred_data or {})
        if resolved_project is None:
            raise GcpConfigurationError(
                "Unable to resolve a valid GCP project ID from BMS_GCP_CREDENTIALS_PATH"
            )
        project = resolved_project

    raw_quota_project = os.getenv("BMS_GCP_QUOTA_PROJECT", "").strip()
    quota_project_override: str | None = None
    if raw_quota_project:
        try:
            quota_project_override = validate_project(raw_quota_project)
        except ValueError as exc:
            raise GcpConfigurationError(
                "BMS_GCP_QUOTA_PROJECT is not a valid GCP project ID"
            ) from exc

    default_zones = _parse_zones_csv(
        os.getenv("BMS_GCP_DEFAULT_ZONES"),
        default=DEFAULT_G4_ZONES,
        env_name="BMS_GCP_DEFAULT_ZONES",
    )
    default_g2_zones = _parse_zones_csv(
        os.getenv("BMS_GCP_DEFAULT_G2_ZONES"),
        default=DEFAULT_G2_ZONES,
        env_name="BMS_GCP_DEFAULT_G2_ZONES",
    )

    raw_ssh_user = os.getenv("BMS_GCP_SSH_USER", DEFAULT_SSH_USER).strip() or DEFAULT_SSH_USER
    try:
        ssh_user = validate_ssh_user(raw_ssh_user)
    except ValueError as exc:
        raise GcpConfigurationError("BMS_GCP_SSH_USER is invalid or forbidden") from exc

    raw_image_uri = os.getenv("BMS_GCP_IMAGE_URI", DEFAULT_IMAGE_URI).strip() or DEFAULT_IMAGE_URI
    try:
        image_uri = validate_image_uri(raw_image_uri)
    except ValueError as exc:
        raise GcpConfigurationError("BMS_GCP_IMAGE_URI is not an approved GCE image URI") from exc

    raw_label_key = os.getenv("BMS_GCP_LABEL_KEY", DEFAULT_LABEL_KEY).strip() or DEFAULT_LABEL_KEY
    try:
        label_key = validate_label_key(raw_label_key)
    except ValueError as exc:
        raise GcpConfigurationError("BMS_GCP_LABEL_KEY is invalid") from exc

    discover_all_gpu = os.getenv("BMS_GCP_DISCOVER_ALL_GPU", "0").strip() == "1"

    return GcpConfig(
        project=project,
        credentials_path=credentials_path,
        credentials_path_explicit=credentials_path_explicit,
        quota_project_override=quota_project_override,
        default_zones=default_zones,
        default_g2_zones=default_g2_zones,
        ssh_user=ssh_user,
        image_uri=image_uri,
        label_key=label_key,
        discover_all_gpu=discover_all_gpu,
    )


def _validate_https_url(
    url: str,
    *,
    allowed_hosts: frozenset[str],
    label: str,
) -> str:
    if not isinstance(url, str) or not url or any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise GcpTransportError(f"Refused malformed {label} URL")
    parsed = urllib.parse.urlsplit(url)
    try:
        port = parsed.port
    except ValueError:
        raise GcpTransportError(f"Refused {label} URL with invalid port") from None
    hostname = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not hostname
        or hostname not in allowed_hosts
        or port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment != ""
    ):
        raise GcpTransportError(f"Refused unapproved {label} origin")
    return url


def validate_api_url(url: str) -> str:
    return _validate_https_url(url, allowed_hosts=ALLOWED_API_HOSTS, label="GCP API")


def validate_oauth_url(url: str) -> str:
    return _validate_https_url(url, allowed_hosts=ALLOWED_OAUTH_HOSTS, label="GCP OAuth")


def _validate_secret_token(token: Any, *, label: str = "access token") -> str:
    if not isinstance(token, str):
        raise GcpTransportError(f"GCP {label} is missing")
    cleaned = token.strip()
    if not cleaned or any(ord(ch) < 33 or ord(ch) == 127 for ch in cleaned):
        raise GcpTransportError(f"GCP {label} is invalid")
    return cleaned


_OAuthResponseBase: type[Any] = (
    google_auth_transport.Response if google_auth_transport is not None else object
)
_OAuthRequestBase: type[Any] = (
    google_auth_transport.Request if google_auth_transport is not None else object
)


class _HttpxOAuthResponse(_OAuthResponseBase):
    """google.auth.transport.Response backed by bounded httpx response bytes."""

    def __init__(self, status: int, headers: Mapping[str, str], data: bytes) -> None:
        self._status = int(status)
        self._headers = {str(k).lower(): str(v) for k, v in headers.items()}
        self._data = bytes(data)

    @property
    def status(self) -> int:
        return self._status

    @property
    def headers(self) -> Mapping[str, str]:
        return self._headers

    @property
    def data(self) -> bytes:
        return self._data


class StrictHttpxOAuthRequest(_OAuthRequestBase):
    """Sync google.auth.transport.Request enforcing OAuth allowlist, no redirects, and 256 KiB cap."""

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
        max_bytes: int = MAX_OAUTH_RESPONSE_BYTES,
        timeout: float = DEFAULT_OAUTH_TIMEOUT_SECONDS,
    ) -> None:
        self._external_client = client
        self._transport = transport
        self._max_bytes = int(max_bytes)
        self._timeout = float(timeout)

    def __call__(
        self,
        url: str,
        method: str = "GET",
        body: bytes | str | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        **kwargs: Any,
    ) -> _HttpxOAuthResponse:
        clean_url = validate_oauth_url(url)
        req_timeout = self._timeout if timeout is None else float(timeout)
        if body is None:
            content: bytes | None = None
        elif isinstance(body, bytes):
            content = body
        else:
            content = str(body).encode("utf-8")
        req_headers = dict(headers) if headers else {}

        def _execute(sync_client: httpx.Client) -> _HttpxOAuthResponse:
            with sync_client.stream(
                method,
                clean_url,
                headers=req_headers,
                content=content,
                follow_redirects=False,
                timeout=httpx.Timeout(req_timeout),
            ) as response:
                if 300 <= response.status_code < 400:
                    raise GcpTransportError("GCP OAuth redirect refused")
                chunks = bytearray()
                for chunk in response.iter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > self._max_bytes:
                        raise GcpTransportError("GCP OAuth response exceeded size limit")
                return _HttpxOAuthResponse(
                    status=response.status_code,
                    headers=dict(response.headers),
                    data=bytes(chunks),
                )

        try:
            if self._external_client is not None:
                return _execute(self._external_client)
            with httpx.Client(
                follow_redirects=False,
                timeout=httpx.Timeout(req_timeout),
                transport=self._transport,
            ) as owned_client:
                return _execute(owned_client)
        except GcpError:
            raise
        except (httpx.HTTPError, OSError, TimeoutError):
            # Never chain raw httpx exceptions that could carry OAuth secrets.
            raise GcpTransportError("GCP OAuth token request failed") from None


def _resolve_oauth_request(oauth_transport: Any) -> Any:
    if oauth_transport is None:
        return StrictHttpxOAuthRequest()
    if isinstance(oauth_transport, httpx.BaseTransport):
        return StrictHttpxOAuthRequest(transport=oauth_transport)
    if isinstance(oauth_transport, httpx.Client):
        return StrictHttpxOAuthRequest(client=oauth_transport)
    if callable(oauth_transport):
        return oauth_transport
    raise GcpConfigurationError("Unsupported GCP OAuth transport")


def _credential_fingerprint(config: GcpConfig) -> str:
    hasher = hashlib.sha256()
    hasher.update(config.project.encode("utf-8"))
    hasher.update(b"\x00")
    hasher.update((config.quota_project_override or "").encode("utf-8"))
    hasher.update(b"\x00")
    if config.credentials_path is not None and config.credentials_path.is_file():
        hasher.update(str(config.credentials_path).encode("utf-8"))
        hasher.update(b"\x00")
        try:
            hasher.update(config.credentials_path.read_bytes())
        except OSError:
            pass
    else:
        hasher.update(b"default")
    return hasher.hexdigest()


def _detect_auth_mode(creds: Any, cred_path: Path | None) -> str:
    if google_oauth2_credentials is not None and isinstance(
        creds, google_oauth2_credentials.Credentials
    ):
        return "adc_user"
    if google_service_account is not None and isinstance(
        creds, google_service_account.Credentials
    ):
        return "service_account"
    if cred_path is not None:
        data = _read_json_file(cred_path)
        if data is not None:
            cred_type = str(data.get("type") or "").strip().lower()
            if cred_type == "authorized_user":
                return "adc_user"
            if cred_type:
                return cred_type
    return "adc"


def _resolve_quota_project_header(config: GcpConfig, creds: Any) -> str | None:
    if config.quota_project_override:
        return config.quota_project_override
    raw_cred_qp = getattr(creds, "quota_project_id", None)
    if isinstance(raw_cred_qp, str) and raw_cred_qp.strip():
        try:
            return validate_project(raw_cred_qp.strip())
        except ValueError as exc:
            raise GcpConfigurationError("Credential quota_project_id is invalid") from exc
    if google_oauth2_credentials is not None and isinstance(
        creds, google_oauth2_credentials.Credentials
    ):
        return config.project
    return None


def _expiry_to_remaining_seconds(expiry: datetime | None) -> float:
    if expiry is None:
        return DEFAULT_TOKEN_TTL_SECONDS
    now_utc = datetime.now(timezone.utc)
    aware = expiry.replace(tzinfo=timezone.utc) if expiry.tzinfo is None else expiry.astimezone(timezone.utc)
    return max(0.0, (aware - now_utc).total_seconds())


def _refresh_credentials_sync(
    config: GcpConfig,
    oauth_transport: Any,
) -> tuple[str, str | None, str, float]:
    if google_auth is None:
        raise GcpConfigurationError("google-auth is not installed in the API runtime")
    oauth_req = _resolve_oauth_request(oauth_transport)
    try:
        if config.credentials_path is not None:
            creds, _ = google_auth.load_credentials_from_file(
                str(config.credentials_path),
                scopes=COMPUTE_SCOPES,
                request=oauth_req,
            )
        else:
            creds, _ = google_auth.default(
                scopes=COMPUTE_SCOPES,
                request=oauth_req,
            )
    except GcpConfigurationError:
        raise
    except GcpTransportError:
        raise GcpConfigurationError("GCP credentials are not configured or unavailable") from None
    except Exception as exc:
        if google_auth_exceptions is not None and isinstance(
            exc, google_auth_exceptions.DefaultCredentialsError
        ):
            raise GcpConfigurationError(
                "GCP credentials are not configured or unavailable"
            ) from None
        raise GcpConfigurationError("Unable to load GCP credentials") from None

    auth_mode = _detect_auth_mode(creds, config.credentials_path)
    quota_project_header = _resolve_quota_project_header(config, creds)

    try:
        creds.refresh(oauth_req)
    except GcpError:
        raise
    except Exception:
        raise GcpTransportError("GCP OAuth token refresh failed") from None

    access_token = _validate_secret_token(getattr(creds, "token", None), label="access token")
    remaining = _expiry_to_remaining_seconds(getattr(creds, "expiry", None))
    return access_token, quota_project_header, auth_mode, remaining


async def _get_access_token(
    config: GcpConfig,
    *,
    oauth_transport: Any = None,
    force_refresh: bool = False,
) -> tuple[str, str | None, str]:
    cache_key = await asyncio.to_thread(_credential_fingerprint, config)
    if force_refresh:
        _ACCESS_TOKEN_CACHE.pop(cache_key, None)
    now_mono = time.monotonic()
    cached = _ACCESS_TOKEN_CACHE.get(cache_key)
    if cached is not None and cached[3] > now_mono:
        return cached[0], cached[1], cached[2]

    token, quota_project, auth_mode, remaining = await asyncio.to_thread(
        _refresh_credentials_sync,
        config,
        oauth_transport,
    )
    expires_mono = now_mono + max(0.0, remaining - TOKEN_EARLY_REFRESH_SECONDS)
    _ACCESS_TOKEN_CACHE[cache_key] = (token, quota_project, auth_mode, expires_mono)
    return token, quota_project, auth_mode


def _build_api_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        follow_redirects=False,
        timeout=httpx.Timeout(DEFAULT_API_TIMEOUT_SECONDS),
    )


@asynccontextmanager
async def _use_api_client(
    http_client: httpx.AsyncClient | None,
) -> AsyncIterator[httpx.AsyncClient]:
    if http_client is not None:
        yield http_client
        return
    async with _build_api_client() as owned:
        yield owned


def _api_headers(
    access_token: str,
    *,
    quota_project: str | None = None,
    has_json_body: bool = False,
) -> dict[str, str]:
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {access_token}",
        "User-Agent": "BioModStack-remote-execution/1",
    }
    if has_json_body:
        headers["Content-Type"] = "application/json"
    if quota_project:
        headers["x-goog-user-project"] = quota_project
    return headers


async def _bounded_api_request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    params: Mapping[str, str] | None = None,
    json_body: Any = None,
    max_bytes: int = MAX_API_RESPONSE_BYTES,
    timeout: float | None = None,
) -> tuple[int, bytes]:
    clean_url = validate_api_url(url)
    stream_kwargs: dict[str, Any] = {
        "headers": dict(headers) if headers else None,
        "params": dict(params) if params else None,
        "follow_redirects": False,
    }
    if json_body is not None:
        stream_kwargs["json"] = json_body
    if timeout is not None:
        stream_kwargs["timeout"] = httpx.Timeout(float(timeout))
    try:
        async with client.stream(method, clean_url, **stream_kwargs) as response:
            if 300 <= response.status_code < 400:
                raise GcpTransportError("GCP API redirect refused")
            chunks = bytearray()
            async for chunk in response.aiter_bytes():
                chunks.extend(chunk)
                if len(chunks) > max_bytes:
                    raise GcpTransportError("GCP API response exceeded size limit")
            return response.status_code, bytes(chunks)
    except GcpError:
        raise
    except (httpx.HTTPError, OSError, TimeoutError):
        # Never chain raw httpx.HTTPError (references request headers with Bearer token).
        raise GcpTransportError("GCP API request failed") from None


async def _gcp_api_request(
    client: httpx.AsyncClient,
    config: GcpConfig,
    method: str,
    url: str,
    *,
    params: Mapping[str, str] | None = None,
    json_body: Any = None,
    oauth_transport: Any = None,
    max_bytes: int = MAX_API_RESPONSE_BYTES,
    timeout: float | None = None,
) -> tuple[int, bytes]:
    """Perform an authenticated GCP API request with a single 401 token-refresh retry."""
    access_token, quota_project, _auth_mode = await _get_access_token(
        config,
        oauth_transport=oauth_transport,
    )
    status, body = await _bounded_api_request(
        client,
        method,
        url,
        headers=_api_headers(
            access_token,
            quota_project=quota_project,
            has_json_body=json_body is not None,
        ),
        params=params,
        json_body=json_body,
        max_bytes=max_bytes,
        timeout=timeout,
    )
    if status == 401:
        access_token, quota_project, _auth_mode = await _get_access_token(
            config,
            oauth_transport=oauth_transport,
            force_refresh=True,
        )
        status, body = await _bounded_api_request(
            client,
            method,
            url,
            headers=_api_headers(
                access_token,
                quota_project=quota_project,
                has_json_body=json_body is not None,
            ),
            params=params,
            json_body=json_body,
            max_bytes=max_bytes,
            timeout=timeout,
        )
    return status, body


def _sanitize_error_text(text: Any, *, max_length: int = 300) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) > max_length:
        return cleaned[: max_length - 3].rstrip() + "..."
    return cleaned


def _parse_json_object(body: bytes, *, label: str) -> dict[str, Any]:
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise GcpTransportError(f"{label} returned invalid JSON") from None
    if not isinstance(parsed, dict):
        raise GcpTransportError(f"{label} returned malformed JSON payload")
    return parsed


def _looks_like_capacity_exhaustion(code: str | None, message: str | None) -> bool:
    code_upper = str(code or "").strip().upper()
    if code_upper in _EXHAUSTED_ERROR_CODES or code_upper == "RESOURCEPOOLEXHAUSTED":
        return True
    msg_lower = str(message or "").lower()
    if "zone_resource_pool_exhausted" in msg_lower:
        return True
    if "does not have enough resources" in msg_lower:
        return True
    if "stockout" in msg_lower or "resource pool exhausted" in msg_lower:
        return True
    return False


def _parse_api_error(
    status: int,
    body: bytes,
    *,
    default_message: str,
    zone: str | None = None,
) -> GcpApiError:
    reason: str | None = None
    detail: str | None = None
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        payload = None
    if isinstance(payload, dict):
        err_obj = payload.get("error")
        if isinstance(err_obj, dict):
            detail = _sanitize_error_text(err_obj.get("message") or "")
            raw_errors = err_obj.get("errors")
            if isinstance(raw_errors, list):
                for entry in raw_errors:
                    if isinstance(entry, dict):
                        entry_reason = str(entry.get("reason") or entry.get("code") or "").strip()
                        if entry_reason and reason is None:
                            reason = entry_reason
                        if _looks_like_capacity_exhaustion(
                            entry_reason,
                            str(entry.get("message") or detail or ""),
                        ):
                            zone_note = f" in {zone}" if zone else ""
                            msg = _sanitize_error_text(entry.get("message") or detail or f"Zone capacity exhausted{zone_note}")
                            return GcpZoneExhaustedError(
                                msg,
                                status_code=status,
                                reason=entry_reason or "ZONE_RESOURCE_POOL_EXHAUSTED",
                            )
            if reason is None and isinstance(err_obj.get("status"), str):
                reason = err_obj["status"].strip() or None

    if status in (404, 503) and _looks_like_capacity_exhaustion(reason, detail):
        return GcpZoneExhaustedError(
            detail or default_message,
            status_code=status,
            reason=reason or "ZONE_RESOURCE_POOL_EXHAUSTED",
        )
    message = detail if detail else f"{default_message} (HTTP {status})"
    return GcpApiError(message, status_code=status, reason=reason)


def _raise_operation_error(
    operation: Mapping[str, Any],
    errors: Sequence[Any],
    *,
    zone: str,
) -> None:
    raw_http_status = operation.get("httpErrorStatusCode")
    http_status = (
        int(raw_http_status)
        if isinstance(raw_http_status, int) and not isinstance(raw_http_status, bool)
        else None
    )
    first_code: str | None = None
    first_message: str | None = None
    for entry in errors:
        if not isinstance(entry, dict):
            continue
        code = str(entry.get("code") or "").strip() or None
        msg = _sanitize_error_text(entry.get("message") or "")
        if first_code is None and code is not None:
            first_code = code
        if first_message is None and msg:
            first_message = msg
        if code in _EXHAUSTED_ERROR_CODES or (
            http_status in (404, 503) and _looks_like_capacity_exhaustion(code, msg)
        ):
            raise GcpZoneExhaustedError(
                msg or f"GCP zone {zone} resource pool exhausted",
                status_code=http_status,
                reason=code or "ZONE_RESOURCE_POOL_EXHAUSTED",
            )
    raise GcpApiError(
        first_message or f"GCP zone operation failed in {zone}",
        status_code=http_status,
        reason=first_code,
    )


def _parse_quota_value(entry: Mapping[str, Any]) -> int:
    details = entry.get("details")
    if not isinstance(details, dict):
        return 0
    raw = details.get("value")
    if raw is None or isinstance(raw, bool):
        return 0
    try:
        return int(str(raw).strip())
    except ValueError:
        return 0


def _extract_global_quota(payload: Mapping[str, Any] | None) -> int:
    if not isinstance(payload, Mapping):
        return 0
    infos = payload.get("dimensionsInfos")
    if not isinstance(infos, list) or not infos:
        return 0
    for entry in infos:
        if not isinstance(entry, dict):
            continue
        dims = entry.get("dimensions")
        if not dims:
            return _parse_quota_value(entry)
    for entry in infos:
        if isinstance(entry, dict):
            return _parse_quota_value(entry)
    return 0


def _extract_regional_quota(
    payload: Mapping[str, Any] | None,
    regions: Sequence[str],
    *,
    gpu_family: str | None = None,
    vm_family: str | None = None,
) -> dict[str, int]:
    """Extract per-region quota limits from Cloud Quotas dimensionsInfos[] (most-specific first)."""
    result = {region: 0 for region in regions}
    if not isinstance(payload, Mapping):
        return result
    raw_infos = payload.get("dimensionsInfos")
    if not isinstance(raw_infos, list):
        return result

    filtered_entries: list[dict[str, Any]] = []
    for entry in raw_infos:
        if not isinstance(entry, dict):
            continue
        dims = entry.get("dimensions")
        dims_map = dims if isinstance(dims, dict) else {}
        if gpu_family is not None and dims_map.get("gpu_family") != gpu_family:
            continue
        if (
            vm_family is not None
            and str(dims_map.get("vm_family") or "").strip().upper() != vm_family.upper()
        ):
            continue
        filtered_entries.append(entry)

    for region in regions:
        matched_value: int | None = None
        # Pass 1: exact region dimension match (most specific).
        for entry in filtered_entries:
            dims = entry.get("dimensions")
            dims_map = dims if isinstance(dims, dict) else {}
            if dims_map.get("region") == region:
                matched_value = _parse_quota_value(entry)
                break
        # Pass 2: wildcard region fallback ("region" omitted & region in applicableLocations).
        if matched_value is None:
            for entry in filtered_entries:
                dims = entry.get("dimensions")
                dims_map = dims if isinstance(dims, dict) else {}
                if dims_map.get("region"):
                    continue
                applicable = entry.get("applicableLocations")
                if isinstance(applicable, list) and (
                    region in applicable or "global" in applicable
                ):
                    matched_value = _parse_quota_value(entry)
                    break
        result[region] = matched_value if matched_value is not None else 0
    return result


def _merge_quota_values(first: int, second: int) -> int:
    if first < 0 or second < 0:
        return -1
    return max(first, second)


def _unique_regions(zones: Sequence[str]) -> list[str]:
    regions: list[str] = []
    for zone in zones:
        region = zone_to_region(zone)
        if region not in regions:
            regions.append(region)
    return regions


async def _fetch_quota_info(
    client: httpx.AsyncClient,
    config: GcpConfig,
    quota_id: str,
    *,
    oauth_transport: Any = None,
) -> tuple[str, dict[str, Any] | None]:
    """Return ('ok', payload_or_none) or ('forbidden', None) or ('unauthorized', None)."""
    url = (
        f"{CLOUD_QUOTAS_API_BASE}/projects/{config.project}/locations/global/"
        f"services/compute.googleapis.com/quotaInfos/{quota_id}"
    )
    status, body = await _gcp_api_request(
        client,
        config,
        "GET",
        url,
        oauth_transport=oauth_transport,
    )
    if status == 200:
        return "ok", _parse_json_object(body, label=f"Cloud Quotas {quota_id}")
    if status in (400, 404):
        return "ok", None
    if status == 403:
        return "forbidden", None
    if status == 401:
        return "unauthorized", None
    raise _parse_api_error(
        status,
        body,
        default_message=f"Cloud Quotas query failed for {quota_id}",
    )


async def get_provider_config(
    *,
    http_client: httpx.AsyncClient | None = None,
    oauth_transport: Any = None,
) -> GcpProviderConfigStatus:
    """Return GCP provider status, live Cloud Quotas summary, and machine presets."""
    all_us_g4_zones = list(ALL_US_G4_ZONES)
    all_us_g2_zones = list(ALL_US_G2_ZONES)
    if not is_configured():
        default_zones = _parse_zones_env_safe("BMS_GCP_DEFAULT_ZONES", DEFAULT_G4_ZONES)
        default_g2_zones = _parse_zones_env_safe("BMS_GCP_DEFAULT_G2_ZONES", DEFAULT_G2_ZONES)
        return GcpProviderConfigStatus(
            configured=False,
            available=False,
            project=None,
            auth_mode="unconfigured",
            default_zones=list(default_zones),
            default_g2_zones=list(default_g2_zones),
            all_us_g4_zones=all_us_g4_zones,
            all_us_g2_zones=all_us_g2_zones,
            ssh_user=_parse_ssh_user_safe(),
            image_uri=_parse_image_uri_safe(),
            quotas=GcpQuotaSummary(
                quotas_available=False,
                notice="GCP Compute Engine is not configured in the API runtime",
            ),
            presets=list_machine_presets(
                default_zones=default_zones,
                default_g2_zones=default_g2_zones,
            ),
            message="GCP Compute Engine is not configured in the API runtime",
        )

    try:
        config = load_config()
    except GcpConfigurationError as exc:
        default_zones = _parse_zones_env_safe("BMS_GCP_DEFAULT_ZONES", DEFAULT_G4_ZONES)
        default_g2_zones = _parse_zones_env_safe("BMS_GCP_DEFAULT_G2_ZONES", DEFAULT_G2_ZONES)
        return GcpProviderConfigStatus(
            configured=True,
            available=False,
            project=None,
            auth_mode="unconfigured",
            default_zones=list(default_zones),
            default_g2_zones=list(default_g2_zones),
            all_us_g4_zones=all_us_g4_zones,
            all_us_g2_zones=all_us_g2_zones,
            ssh_user=_parse_ssh_user_safe(),
            image_uri=_parse_image_uri_safe(),
            quotas=GcpQuotaSummary(quotas_available=False, notice=str(exc)),
            presets=list_machine_presets(
                default_zones=default_zones,
                default_g2_zones=default_g2_zones,
            ),
            message=str(exc),
        )

    presets = list_machine_presets(
        default_zones=config.default_zones,
        default_g2_zones=config.default_g2_zones,
    )

    try:
        _token, _quota_project, auth_mode = await _get_access_token(
            config,
            oauth_transport=oauth_transport,
        )
    except (GcpConfigurationError, GcpTransportError) as exc:
        return GcpProviderConfigStatus(
            configured=True,
            available=False,
            project=config.project,
            auth_mode="unconfigured",
            default_zones=list(config.default_zones),
            default_g2_zones=list(config.default_g2_zones),
            all_us_g4_zones=all_us_g4_zones,
            all_us_g2_zones=all_us_g2_zones,
            ssh_user=config.ssh_user,
            image_uri=config.image_uri,
            quotas=GcpQuotaSummary(quotas_available=False, notice=str(exc)),
            presets=presets,
            message=str(exc),
        )

    core_quota_ids = (
        _QUOTA_ID_GPUS_ALL_REGIONS,
        _QUOTA_ID_RTX_PRO_6000_PREEMPTIBLE,
        _QUOTA_ID_GPUS_PER_FAMILY,
        _QUOTA_ID_L4_STANDARD,
        _QUOTA_ID_L4_PREEMPTIBLE,
        _QUOTA_ID_HYPERDISK_BALANCED_GB,
    )
    quota_ids = (*core_quota_ids, _QUOTA_ID_LOCAL_SSD_PER_VM_FAMILY)

    try:
        async with _use_api_client(http_client) as client:
            results = await asyncio.gather(
                *(
                    _fetch_quota_info(
                        client,
                        config,
                        quota_id,
                        oauth_transport=oauth_transport,
                    )
                    for quota_id in quota_ids
                )
            )
    except (GcpTransportError, GcpApiError) as exc:
        return GcpProviderConfigStatus(
            configured=True,
            available=True,
            project=config.project,
            auth_mode=auth_mode,
            default_zones=list(config.default_zones),
            default_g2_zones=list(config.default_g2_zones),
            all_us_g4_zones=all_us_g4_zones,
            all_us_g2_zones=all_us_g2_zones,
            ssh_user=config.ssh_user,
            image_uri=config.image_uri,
            quotas=GcpQuotaSummary(
                quotas_available=False,
                notice=f"Cloud Quotas inspection unavailable: {exc}",
            ),
            presets=presets,
            message="GCP Compute Engine configured (quota inspection unavailable)",
        )

    results_by_id = dict(zip(quota_ids, results))
    all_statuses = [item[0] for item in results]
    core_statuses = [results_by_id[qid][0] for qid in core_quota_ids]
    if "unauthorized" in all_statuses:
        return GcpProviderConfigStatus(
            configured=True,
            available=False,
            project=config.project,
            auth_mode=auth_mode,
            default_zones=list(config.default_zones),
            default_g2_zones=list(config.default_g2_zones),
            all_us_g4_zones=all_us_g4_zones,
            all_us_g2_zones=all_us_g2_zones,
            ssh_user=config.ssh_user,
            image_uri=config.image_uri,
            quotas=GcpQuotaSummary(
                quotas_available=False,
                notice="GCP credentials were rejected (HTTP 401)",
            ),
            presets=presets,
            message="GCP credentials were rejected (HTTP 401)",
        )
    if "forbidden" in core_statuses:
        return GcpProviderConfigStatus(
            configured=True,
            available=True,
            project=config.project,
            auth_mode=auth_mode,
            default_zones=list(config.default_zones),
            default_g2_zones=list(config.default_g2_zones),
            all_us_g4_zones=all_us_g4_zones,
            all_us_g2_zones=all_us_g2_zones,
            ssh_user=config.ssh_user,
            image_uri=config.image_uri,
            quotas=GcpQuotaSummary(
                quotas_available=False,
                notice=(
                    "Cloud Quotas API returned HTTP 403; enable cloudquotas.googleapis.com "
                    "or grant roles/cloudquotas.viewer to view live GPU quotas."
                ),
            ),
            presets=presets,
            message="GCP Compute Engine configured (quota inspection unavailable)",
        )

    payloads = {quota_id: item[1] for quota_id, item in zip(quota_ids, results)}
    g4_regions = _unique_regions((*config.default_zones, *ALL_US_G4_ZONES))
    g2_regions = _unique_regions((*config.default_g2_zones, *ALL_US_G2_ZONES))

    gpus_all_regions = _extract_global_quota(payloads[_QUOTA_ID_GPUS_ALL_REGIONS])
    rtx_preemptible = _extract_regional_quota(
        payloads[_QUOTA_ID_RTX_PRO_6000_PREEMPTIBLE],
        g4_regions,
    )
    rtx_standard = _extract_regional_quota(
        payloads[_QUOTA_ID_GPUS_PER_FAMILY],
        g4_regions,
        gpu_family="NVIDIA_RTX_PRO_6000",
    )
    l4_standard_family = _extract_regional_quota(
        payloads[_QUOTA_ID_GPUS_PER_FAMILY],
        g2_regions,
        gpu_family="NVIDIA_L4",
    )
    l4_standard_direct = _extract_regional_quota(
        payloads[_QUOTA_ID_L4_STANDARD],
        g2_regions,
    )
    l4_standard = {
        region: _merge_quota_values(l4_standard_direct[region], l4_standard_family[region])
        for region in g2_regions
    }
    l4_preemptible = _extract_regional_quota(
        payloads[_QUOTA_ID_L4_PREEMPTIBLE],
        g2_regions,
    )
    hyperdisk_gb = _extract_regional_quota(
        payloads[_QUOTA_ID_HYPERDISK_BALANCED_GB],
        g4_regions,
    )

    local_ssd_status, local_ssd_payload = results_by_id[_QUOTA_ID_LOCAL_SSD_PER_VM_FAMILY]
    if local_ssd_status == "ok" and local_ssd_payload is not None:
        local_ssd_g4_gb = _extract_regional_quota(
            local_ssd_payload,
            g4_regions,
            vm_family="G4",
        )
        local_ssd_g2_gb = _extract_regional_quota(
            local_ssd_payload,
            g2_regions,
            vm_family="G2",
        )
    else:
        local_ssd_g4_gb = {}
        local_ssd_g2_gb = {}

    global_ok = gpus_all_regions != 0
    g4_preemptible_ok = global_ok and any(v != 0 for v in rtx_preemptible.values())
    g4_standard_ok = global_ok and any(v != 0 for v in rtx_standard.values())
    g2_preemptible_ok = global_ok and any(v != 0 for v in l4_preemptible.values())
    g2_standard_ok = global_ok and any(v != 0 for v in l4_standard.values())

    quotas = GcpQuotaSummary(
        quotas_available=True,
        gpus_all_regions=gpus_all_regions,
        rtx_pro_6000_preemptible=rtx_preemptible,
        rtx_pro_6000_standard=rtx_standard,
        l4_preemptible=l4_preemptible,
        l4_standard=l4_standard,
        hyperdisk_balanced_gb=hyperdisk_gb,
        local_ssd_g4_gb=local_ssd_g4_gb,
        local_ssd_g2_gb=local_ssd_g2_gb,
        provisioning_availability={
            "g4": {
                "SPOT": g4_preemptible_ok,
                "FLEX_START": g4_preemptible_ok,
                "STANDARD": g4_standard_ok,
            },
            "g2": {
                "SPOT": g2_preemptible_ok,
                "FLEX_START": g2_preemptible_ok,
                "STANDARD": g2_standard_ok,
            },
        },
        notice=None,
    )

    return GcpProviderConfigStatus(
        configured=True,
        available=True,
        project=config.project,
        auth_mode=auth_mode,
        default_zones=list(config.default_zones),
        default_g2_zones=list(config.default_g2_zones),
        all_us_g4_zones=all_us_g4_zones,
        all_us_g2_zones=all_us_g2_zones,
        ssh_user=config.ssh_user,
        image_uri=config.image_uri,
        quotas=quotas,
        presets=presets,
        message="GCP Compute Engine configured",
    )


def _validate_ssh_public_key(public_key: str) -> str:
    if not isinstance(public_key, str):
        raise GcpConfigurationError("Configured SSH public key is missing")
    cleaned = public_key.strip()
    if (
        not cleaned
        or "\r" in cleaned
        or "\n" in cleaned
        or not cleaned.startswith(_PUBKEY_PREFIXES)
        or len(cleaned.split()) < 2
    ):
        raise GcpConfigurationError("Configured SSH public key is malformed")
    return cleaned


def read_ssh_public_key(identity: Path) -> str:
    """Read or derive the OpenSSH public key corresponding to an identity file."""
    identity_path = Path(identity).expanduser()
    pub_path = Path(f"{identity_path}.pub")
    raw_line = ""
    if pub_path.is_file():
        try:
            text = pub_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise GcpConfigurationError("Configured SSH public key file is unreadable") from exc
        for line in text.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                raw_line = stripped
                break
    else:
        if not identity_path.is_file():
            raise GcpConfigurationError("Configured SSH identity file is unavailable")
        try:
            completed = subprocess.run(
                ["ssh-keygen", "-y", "-f", str(identity_path)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise GcpConfigurationError(
                "Unable to derive SSH public key from configured identity"
            ) from exc
        if completed.returncode != 0:
            raise GcpConfigurationError(
                "Unable to derive SSH public key from configured identity"
            )
        for line in completed.stdout.splitlines():
            stripped = line.strip()
            if stripped:
                raw_line = stripped
                break
    return _validate_ssh_public_key(raw_line)


def resolve_controller_ssh_public_key() -> str:
    """Resolve the controller SSH public key from transport.private_key_path()."""
    try:
        identity = private_key_path()
    except RemoteTransportError as exc:
        raise GcpConfigurationError(str(exc)) from exc
    return read_ssh_public_key(identity)


def build_insert_payload(
    request: GcpCreateInstanceRequest,
    *,
    zone: str,
    instance_name: str,
    ssh_user: str,
    ssh_public_key: str,
    image_uri: str,
    label_key: str = DEFAULT_LABEL_KEY,
) -> dict[str, Any]:
    """Build a strict Compute Engine v1 instances.insert request body."""
    clean_zone = validate_zone(zone)
    clean_name = validate_instance_name(instance_name)
    clean_machine = validate_machine_type(request.machine_type)
    clean_ssh_user = validate_ssh_user(ssh_user)
    clean_image = validate_image_uri(image_uri)
    clean_label_key = validate_label_key(label_key)
    clean_pubkey = _validate_ssh_public_key(ssh_public_key)

    max_local_ssds = max_local_ssds_for_machine(clean_machine)
    if request.local_ssd_count > max_local_ssds:
        raise ValueError(
            f"Requested {request.local_ssd_count} Local SSD(s) exceeds maximum "
            f"{max_local_ssds} supported by {clean_machine}"
        )

    disk_type = boot_disk_type_for_machine(clean_machine)
    init_params: dict[str, Any] = {
        "diskType": f"zones/{clean_zone}/diskTypes/{disk_type}",
        "diskSizeGb": str(request.boot_disk_gb),
        "sourceImage": clean_image,
    }
    if disk_type == "hyperdisk-balanced":
        init_params["provisionedIops"] = "3000"
        init_params["provisionedThroughput"] = "140"

    scheduling: dict[str, Any] = {
        "onHostMaintenance": "TERMINATE",
        "provisioningModel": request.provisioning_model,
        "automaticRestart": False,
    }
    if request.provisioning_model == "SPOT":
        scheduling["instanceTerminationAction"] = request.termination_action
    elif request.provisioning_model == "FLEX_START":
        scheduling["maxRunDuration"] = {"seconds": str(request.max_run_duration_seconds)}
        scheduling["instanceTerminationAction"] = request.termination_action
    if (
        request.local_ssd_count > 0
        and request.provisioning_model in {"SPOT", "FLEX_START"}
        and request.termination_action == "STOP"
    ):
        scheduling["onInstanceStopAction"] = {"discardLocalSsd": True}

    disks: list[dict[str, Any]] = [
        {
            "type": "PERSISTENT",
            "boot": True,
            "autoDelete": True,
            "initializeParams": init_params,
        }
    ]
    for _ in range(request.local_ssd_count):
        disks.append(
            {
                "type": "SCRATCH",
                "autoDelete": True,
                "interface": "NVME",
                "initializeParams": {
                    "diskType": f"zones/{clean_zone}/diskTypes/local-ssd",
                },
            }
        )

    metadata_items: list[dict[str, str]] = [
        {"key": "ssh-keys", "value": f"{clean_ssh_user}:{clean_pubkey}"},
        {"key": "block-project-ssh-keys", "value": "true"},
        {"key": "enable-oslogin", "value": "FALSE"},
    ]
    if request.workflow_packs:
        metadata_items.append(
            {"key": "bms-intended-packs", "value": ",".join(request.workflow_packs)}
        )

    role_label = "msa-server" if request.role == "msa_server" else "compute-worker"
    labels: dict[str, str] = {
        clean_label_key: "true",
        "bms-role": role_label,
    }
    if request.role == "msa_server":
        msa_profile: GcpMsaServerProfile = request.msa_server_profile or "full"
        msa_use_env = msa_profile == "full"
        labels["bms-msa-profile"] = msa_profile
        metadata_items.extend(
            [
                {"key": "bms-msa-profile", "value": msa_profile},
                {"key": "bms-msa-use-env", "value": "true" if msa_use_env else "false"},
                {"key": "hf-bucket", "value": "Professionalcatlover/colabfold-gpu-dbs"},
            ]
        )

    payload: dict[str, Any] = {
        "name": clean_name,
        "machineType": f"zones/{clean_zone}/machineTypes/{clean_machine}",
        "scheduling": scheduling,
        "networkInterfaces": [
            {
                "network": "global/networks/default",
                "nicType": "GVNIC",
                "accessConfigs": [
                    {
                        "name": "External NAT",
                        "type": "ONE_TO_ONE_NAT",
                    }
                ],
            }
        ],
        "disks": disks,
        # Preserve default Compute Engine SA (required for fractional G4 vGPU auth).
        "serviceAccounts": [
            {
                "email": "default",
                "scopes": list(COMPUTE_SCOPES),
            }
        ],
        "metadata": {
            "items": metadata_items,
        },
        "labels": labels,
    }

    if request.provisioning_model == "FLEX_START":
        effective_valid_for = 0 if request.zone == "auto" else request.request_valid_for_seconds
        payload["reservationAffinity"] = {"consumeReservationType": "NO_RESERVATION"}
        payload["params"] = {
            "requestValidForDuration": {"seconds": str(effective_valid_for)},
        }

    return payload


def _extract_last_segment(value: Any) -> str:
    text = str(value or "").strip().rstrip("/")
    if not text:
        return ""
    return text.rsplit("/", 1)[-1]


def _parse_datetime(value: Any) -> datetime | None:
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _extract_external_ip(item: Mapping[str, Any]) -> str | None:
    interfaces = item.get("networkInterfaces")
    if not isinstance(interfaces, list):
        return None
    for iface in interfaces:
        if not isinstance(iface, dict):
            continue
        configs = iface.get("accessConfigs")
        if not isinstance(configs, list):
            continue
        for cfg in configs:
            if not isinstance(cfg, dict):
                continue
            raw_ip = str(cfg.get("natIP") or "").strip()
            if raw_ip and _HOST_RE.fullmatch(raw_ip):
                return raw_ip
    return None


def _extract_boot_disk_size_gb(item: Mapping[str, Any]) -> int | None:
    disks = item.get("disks")
    if not isinstance(disks, list) or not disks:
        return None
    selected: dict[str, Any] | None = None
    for disk in disks:
        if isinstance(disk, dict) and disk.get("boot") is True:
            selected = disk
            break
    if selected is None and isinstance(disks[0], dict):
        selected = disks[0]
    if selected is None:
        return None
    raw_size = selected.get("diskSizeGb")
    if raw_size is None or isinstance(raw_size, bool):
        return None
    try:
        parsed = int(str(raw_size).strip())
    except ValueError:
        return None
    return parsed if parsed >= 0 else None


def _extract_gpu_info(
    item: Mapping[str, Any],
    machine_type: str,
) -> tuple[str | None, int, int | None]:
    # Explicit machine-type table takes precedence so fractional G4 shapes are
    # never misreported from Compute API's guestAcceleratorCount == 1.
    spec = _MACHINE_SPECS.get(machine_type)
    if spec is not None:
        return spec.gpu_name, spec.gpu_count, spec.gpu_vram_mb

    accels = item.get("guestAccelerators")
    if not isinstance(accels, list) or not accels:
        return None, 0, None
    total_count = 0
    gpu_name: str | None = None
    gpu_vram_mb: int | None = None
    for accel in accels:
        if not isinstance(accel, dict):
            continue
        raw_count = accel.get("acceleratorCount")
        if isinstance(raw_count, bool) or raw_count is None:
            continue
        try:
            count = int(raw_count)
        except (TypeError, ValueError):
            continue
        if count <= 0:
            continue
        total_count += count
        accel_key = _extract_last_segment(accel.get("acceleratorType")).lower()
        if gpu_name is None and accel_key:
            meta = _ACCELERATOR_METADATA.get(accel_key)
            if meta is not None:
                gpu_name, gpu_vram_mb = meta
            else:
                gpu_name = accel_key
    return gpu_name, total_count, gpu_vram_mb


def _detect_preempted(item: Mapping[str, Any]) -> bool:
    status_message = str(item.get("statusMessage") or "").lower()
    if "preempt" in status_message or "spot vm" in status_message:
        return True
    reason = str(item.get("terminationReason") or "").strip().upper()
    if reason in {"PREEMPTED", "SPOT_PREEMPTION"}:
        return True
    return False


def _is_owned_or_discoverable_gpu(item: Mapping[str, Any], config: GcpConfig) -> bool:
    labels = item.get("labels")
    if isinstance(labels, dict):
        if str(labels.get(config.label_key) or "").strip().lower() == "true":
            return True
    if not config.discover_all_gpu:
        return False
    machine_type = _extract_last_segment(item.get("machineType")).lower()
    if machine_type in _MACHINE_SPECS or machine_type.startswith(("g4-", "g2-", "a2-", "a3-", "a4-")):
        return True
    accels = item.get("guestAccelerators")
    if isinstance(accels, list):
        for accel in accels:
            if not isinstance(accel, dict):
                continue
            raw_count = accel.get("acceleratorCount")
            if isinstance(raw_count, bool) or raw_count is None:
                continue
            try:
                if int(raw_count) > 0:
                    return True
            except (TypeError, ValueError):
                continue
    return False


def _extract_worker_role(item: Mapping[str, Any]) -> GcpWorkerRole | None:
    labels = item.get("labels")
    if not isinstance(labels, dict):
        return None
    raw_role = str(labels.get("bms-role") or "").strip().lower()
    if raw_role == "msa-server":
        return "msa_server"
    if raw_role == "compute-worker":
        return "compute_worker"
    return None


def _extract_msa_server_profile(item: Mapping[str, Any]) -> GcpMsaServerProfile | None:
    labels = item.get("labels")
    if isinstance(labels, dict):
        raw_profile = str(labels.get("bms-msa-profile") or "").strip().lower()
        if raw_profile in ("full", "fast"):
            return raw_profile  # type: ignore[return-value]
    metadata = item.get("metadata")
    if isinstance(metadata, dict):
        items = metadata.get("items")
        if isinstance(items, list):
            for entry in items:
                if not isinstance(entry, dict) or entry.get("key") != "bms-msa-profile":
                    continue
                raw_meta = str(entry.get("value") or "").strip().lower()
                if raw_meta in ("full", "fast"):
                    return raw_meta  # type: ignore[return-value]
    return None


def _extract_intended_packs(item: Mapping[str, Any]) -> list[str] | None:
    metadata = item.get("metadata")
    if not isinstance(metadata, dict):
        return None
    items = metadata.get("items")
    if not isinstance(items, list):
        return None
    for entry in items:
        if not isinstance(entry, dict):
            continue
        if entry.get("key") != "bms-intended-packs":
            continue
        raw_val = entry.get("value")
        if not isinstance(raw_val, str) or not raw_val.strip():
            return None
        packs: list[str] = []
        for token in raw_val.split(","):
            pack = token.strip()
            if pack in _VALID_WORKFLOW_PACK_IDS and pack not in packs:
                packs.append(pack)
        return packs if packs else None
    return None


def _extract_local_ssd_count(item: Mapping[str, Any]) -> int:
    disks = item.get("disks")
    if not isinstance(disks, list):
        return 0
    count = 0
    for disk in disks:
        if not isinstance(disk, dict):
            continue
        if str(disk.get("type") or "").strip().upper() == "SCRATCH":
            count += 1
            continue
        source = str(disk.get("source") or "").lower()
        direct_disk_type = str(disk.get("diskType") or "").lower()
        init_params = disk.get("initializeParams")
        init_disk_type = (
            str(init_params.get("diskType") or "").lower()
            if isinstance(init_params, dict)
            else ""
        )
        if (
            "local-ssd" in source
            or "local-ssd" in direct_disk_type
            or "local-ssd" in init_disk_type
        ):
            count += 1
    return min(count, 32)


def _normalize_instance(
    item: Mapping[str, Any],
    *,
    ssh_user: str,
) -> DiscoveredExecutionTarget:
    zone_raw = _extract_last_segment(item.get("zone"))
    zone = validate_zone(zone_raw)
    name = validate_instance_name(str(item.get("name") or ""))
    machine_type = _extract_last_segment(item.get("machineType")).lower() or None

    gcp_status = str(item.get("status") or "UNKNOWN").strip().upper() or "UNKNOWN"
    provider_state = "running" if gcp_status == "RUNNING" else gcp_status.lower()

    nat_ip = _extract_external_ip(item)
    port = 22 if nat_ip is not None else None
    endpoints = [SSHEndpoint(host=nat_ip, port=22)] if nat_ip is not None else []

    scheduling = item.get("scheduling") if isinstance(item.get("scheduling"), dict) else {}
    raw_pm = str(scheduling.get("provisioningModel") or "").strip().upper()
    if raw_pm in {"SPOT", "FLEX_START", "STANDARD"}:
        provisioning_model = raw_pm
    elif scheduling.get("preemptible") is True:
        provisioning_model = "SPOT"
    else:
        provisioning_model = "STANDARD"

    gpu_name, gpu_count, gpu_vram_mb = _extract_gpu_info(item, machine_type or "")
    hourly_rate = (
        estimate_hourly_rate_usd(machine_type, provisioning_model)
        if machine_type is not None
        else None
    )
    rate_source = "estimate" if hourly_rate is not None else None

    raw_gcp_id = item.get("id")
    gcp_instance_id = (
        str(raw_gcp_id).strip()
        if raw_gcp_id is not None and not isinstance(raw_gcp_id, bool) and str(raw_gcp_id).strip()
        else None
    )

    return DiscoveredExecutionTarget(
        provider="gcp",
        provider_instance_id=f"{zone}:{name}",
        ssh_endpoints=endpoints,
        name=name,
        provider_state=provider_state,
        host=nat_ip,
        port=port,
        username=ssh_user,
        gpu_name=gpu_name,
        gpu_count=gpu_count,
        gpu_vram_mb=gpu_vram_mb,
        hourly_rate_usd=hourly_rate,
        started_at=_parse_datetime(item.get("lastStartTimestamp") or item.get("creationTimestamp")),
        verified=True,
        zone=zone,
        machine_type=machine_type,
        provisioning_model=provisioning_model,
        gcp_status=gcp_status,
        preempted=_detect_preempted(item),
        rate_source=rate_source,
        disk_size_gb=_extract_boot_disk_size_gb(item),
        gcp_instance_id=gcp_instance_id,
        worker_role=_extract_worker_role(item),
        msa_server_profile=(msa_profile := _extract_msa_server_profile(item)),
        msa_use_env=(msa_profile == "full") if msa_profile is not None else None,
        intended_packs=_extract_intended_packs(item),
        local_ssd_count=_extract_local_ssd_count(item),
        raw={},
    )


async def _wait_zone_operation(
    client: httpx.AsyncClient,
    config: GcpConfig,
    zone: str,
    operation: Mapping[str, Any],
    *,
    oauth_transport: Any = None,
    timeout_seconds: float = DEFAULT_OPERATION_TIMEOUT_SECONDS,
    poll_interval_seconds: float = DEFAULT_OPERATION_POLL_INTERVAL_SECONDS,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Poll a Compute Engine zone operation until DONE and inspect operation errors."""
    clean_zone = validate_zone(zone)
    raw_name = str(operation.get("name") or "").strip()
    try:
        op_name = validate_operation_name(raw_name)
    except ValueError as exc:
        raise GcpApiError("GCP returned an invalid zone operation name") from exc

    current: dict[str, Any] = dict(operation)
    deadline = monotonic_fn() + max(1.0, float(timeout_seconds))
    use_get_fallback = False

    while True:
        status_text = str(current.get("status") or "").strip().upper()
        if status_text == "DONE":
            op_error = current.get("error")
            if isinstance(op_error, dict):
                errors = op_error.get("errors")
                if isinstance(errors, list) and errors:
                    _raise_operation_error(current, errors, zone=clean_zone)
            return current

        remaining = deadline - monotonic_fn()
        if remaining <= 0:
            raise GcpTransportError(
                f"Timed out waiting for GCP zone operation {op_name} in {clean_zone}"
            )

        if not use_get_fallback:
            poll_url = (
                f"{COMPUTE_API_BASE}/projects/{config.project}/zones/{clean_zone}/"
                f"operations/{op_name}/wait"
            )
            poll_method = "POST"
            req_timeout = min(DEFAULT_OP_WAIT_REQUEST_TIMEOUT_SECONDS, max(5.0, remaining + 5.0))
        else:
            poll_url = (
                f"{COMPUTE_API_BASE}/projects/{config.project}/zones/{clean_zone}/"
                f"operations/{op_name}"
            )
            poll_method = "GET"
            req_timeout = min(DEFAULT_API_TIMEOUT_SECONDS, max(5.0, remaining + 5.0))

        http_status, body = await _gcp_api_request(
            client,
            config,
            poll_method,
            poll_url,
            oauth_transport=oauth_transport,
            timeout=req_timeout,
        )
        if http_status == 405 and not use_get_fallback:
            use_get_fallback = True
            continue
        if http_status != 200:
            raise _parse_api_error(
                http_status,
                body,
                default_message=f"Failed polling GCP zone operation {op_name}",
                zone=clean_zone,
            )

        current = _parse_json_object(body, label=f"GCP zone operation {op_name}")
        if str(current.get("status") or "").strip().upper() == "DONE":
            continue

        remaining = deadline - monotonic_fn()
        if remaining <= 0:
            raise GcpTransportError(
                f"Timed out waiting for GCP zone operation {op_name} in {clean_zone}"
            )
        if poll_interval_seconds > 0:
            await sleep_fn(min(float(poll_interval_seconds), remaining))


async def list_owned_instances(
    *,
    http_client: httpx.AsyncClient | None = None,
    oauth_transport: Any = None,
    config: GcpConfig | None = None,
) -> list[DiscoveredExecutionTarget]:
    """List BMS-owned (or discoverable GPU) GCE instances across all zones with bounded paging."""
    cfg = config if config is not None else load_config()
    url = f"{COMPUTE_API_BASE}/projects/{cfg.project}/aggregated/instances"

    discovered: list[DiscoveredExecutionTarget] = []
    seen_ids: set[str] = set()
    page_token: str | None = None

    async with _use_api_client(http_client) as client:
        for _page in range(MAX_AGGREGATED_LIST_PAGES):
            params = {"pageToken": page_token} if page_token else None
            status, body = await _gcp_api_request(
                client,
                cfg,
                "GET",
                url,
                params=params,
                oauth_transport=oauth_transport,
            )
            if status != 200:
                raise _parse_api_error(
                    status,
                    body,
                    default_message="GCP instance inventory request failed",
                )
            payload = _parse_json_object(body, label="GCP aggregated instances")
            items_map = payload.get("items")
            if items_map is not None:
                if not isinstance(items_map, dict):
                    raise GcpTransportError("GCP returned malformed aggregated instance inventory")
                for scope_val in items_map.values():
                    if not isinstance(scope_val, dict):
                        continue
                    instances = scope_val.get("instances")
                    if instances is None:
                        continue
                    if not isinstance(instances, list):
                        raise GcpTransportError("GCP returned malformed zone instance list")
                    for item in instances:
                        if not isinstance(item, dict):
                            raise GcpTransportError("GCP inventory contains malformed instance entry")
                        if not _is_owned_or_discoverable_gpu(item, cfg):
                            continue
                        try:
                            target = _normalize_instance(item, ssh_user=cfg.ssh_user)
                        except (ValueError, TypeError) as exc:
                            raise GcpTransportError(
                                "GCP inventory contains malformed instance metadata"
                            ) from exc
                        if target.provider_instance_id in seen_ids:
                            raise GcpTransportError(
                                "GCP inventory contains duplicate instance identities"
                            )
                        seen_ids.add(target.provider_instance_id)
                        discovered.append(target)

            raw_next = payload.get("nextPageToken")
            if not raw_next:
                return discovered
            page_token = str(raw_next)

    raise GcpTransportError(
        f"GCP aggregated instance inventory exceeded {MAX_AGGREGATED_LIST_PAGES} pages; "
        "refusing truncated inventory"
    )


async def list_owned_inventory(
    *,
    http_client: httpx.AsyncClient | None = None,
    oauth_transport: Any = None,
) -> ExecutionTargetInventoryResponse:
    """Return provider-envelope inventory matching RemoteProviderAdapter.list_owned_instances()."""
    if not is_configured():
        return ExecutionTargetInventoryResponse(
            provider="gcp",
            available=False,
            credential_configured=False,
            message="GCP Compute Engine is not configured in the API runtime",
            instances=[],
        )
    instances = await list_owned_instances(
        http_client=http_client,
        oauth_transport=oauth_transport,
    )
    return ExecutionTargetInventoryResponse(
        provider="gcp",
        available=True,
        credential_configured=True,
        message="Owned GCP instances refreshed",
        instances=instances,
    )


async def get_owned_instance(
    instance_id: str,
    *,
    http_client: httpx.AsyncClient | None = None,
    oauth_transport: Any = None,
    config: GcpConfig | None = None,
) -> DiscoveredExecutionTarget | None:
    """Fetch a single owned GCE instance by '<zone>:<name>', returning None if absent/unowned."""
    zone, name = parse_instance_id(instance_id)
    cfg = config if config is not None else load_config()
    url = f"{COMPUTE_API_BASE}/projects/{cfg.project}/zones/{zone}/instances/{name}"

    async with _use_api_client(http_client) as client:
        status, body = await _gcp_api_request(
            client,
            cfg,
            "GET",
            url,
            oauth_transport=oauth_transport,
        )
    if status == 404:
        return None
    if status != 200:
        raise _parse_api_error(
            status,
            body,
            default_message=f"GCP instance lookup failed for {zone}:{name}",
            zone=zone,
        )
    payload = _parse_json_object(body, label=f"GCP instance {zone}:{name}")
    if not _is_owned_or_discoverable_gpu(payload, cfg):
        return None
    try:
        return _normalize_instance(payload, ssh_user=cfg.ssh_user)
    except (ValueError, TypeError) as exc:
        raise GcpTransportError("GCP returned malformed instance metadata") from exc


async def create_instance(
    request: GcpCreateInstanceRequest,
    *,
    http_client: httpx.AsyncClient | None = None,
    oauth_transport: Any = None,
    config: GcpConfig | None = None,
    ssh_public_key: str | None = None,
    operation_timeout_seconds: float = DEFAULT_OPERATION_TIMEOUT_SECONDS,
    poll_interval_seconds: float = DEFAULT_OPERATION_POLL_INTERVAL_SECONDS,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> DiscoveredExecutionTarget:
    """Create a GCE GPU worker instance with fail-fast multi-zone sweep when zone == 'auto'."""
    if not request.confirm:
        raise ValueError("Creating a GCP instance requires confirm=True")

    clean_machine = validate_machine_type(request.machine_type)
    max_local_ssds = max_local_ssds_for_machine(clean_machine)
    if request.local_ssd_count > max_local_ssds:
        raise ValueError(
            f"Requested {request.local_ssd_count} Local SSD(s) exceeds maximum "
            f"{max_local_ssds} supported by {clean_machine}"
        )

    cfg = config if config is not None else load_config()
    if ssh_public_key is not None:
        pubkey = _validate_ssh_public_key(ssh_public_key)
    else:
        pubkey = await asyncio.to_thread(resolve_controller_ssh_public_key)

    if request.zone == "auto":
        candidate_zones = candidate_zones_for_machine(
            clean_machine,
            default_zones=cfg.default_zones,
            default_g2_zones=cfg.default_g2_zones,
            regions=request.regions or None,
        )
    else:
        clean_zone = validate_zone(request.zone)
        if request.regions:
            clean_regions = [validate_region(r) for r in request.regions]
            if zone_to_region(clean_zone) not in clean_regions:
                raise ValueError(
                    f"Zone '{clean_zone}' is outside requested regions ({', '.join(clean_regions)})"
                )
        candidate_zones = [clean_zone]

    if not candidate_zones:
        raise GcpConfigurationError("No candidate GCP zones are configured")

    if request.name is not None:
        instance_name = validate_instance_name(request.name)
    else:
        fam_slug = re.sub(r"[^a-z0-9]", "", machine_family(request.machine_type)) or "vm"
        instance_name = validate_instance_name(f"bms-{fam_slug}-{secrets.token_hex(3)}")

    attempted_zones: list[str] = []
    last_exhausted: GcpZoneExhaustedError | None = None

    async with _use_api_client(http_client) as client:
        for candidate_zone in candidate_zones:
            attempted_zones.append(candidate_zone)
            payload = build_insert_payload(
                request,
                zone=candidate_zone,
                instance_name=instance_name,
                ssh_user=cfg.ssh_user,
                ssh_public_key=pubkey,
                image_uri=cfg.image_uri,
                label_key=cfg.label_key,
            )
            insert_url = (
                f"{COMPUTE_API_BASE}/projects/{cfg.project}/zones/{candidate_zone}/instances"
            )
            status, body = await _gcp_api_request(
                client,
                cfg,
                "POST",
                insert_url,
                json_body=payload,
                oauth_transport=oauth_transport,
            )
            if status not in (200, 201):
                err = _parse_api_error(
                    status,
                    body,
                    default_message=f"GCP instance creation failed in {candidate_zone}",
                    zone=candidate_zone,
                )
                if isinstance(err, GcpZoneExhaustedError):
                    last_exhausted = err
                    continue
                raise err

            operation = _parse_json_object(body, label=f"GCP insert operation in {candidate_zone}")
            try:
                await _wait_zone_operation(
                    client,
                    cfg,
                    candidate_zone,
                    operation,
                    oauth_transport=oauth_transport,
                    timeout_seconds=operation_timeout_seconds,
                    poll_interval_seconds=poll_interval_seconds,
                    sleep_fn=sleep_fn,
                    monotonic_fn=monotonic_fn,
                )
            except GcpZoneExhaustedError as exc:
                last_exhausted = exc
                continue

            created_id = f"{candidate_zone}:{instance_name}"
            created = await get_owned_instance(
                created_id,
                http_client=client,
                oauth_transport=oauth_transport,
                config=cfg,
            )
            if created is None:
                raise GcpApiError(
                    f"Created GCP instance {created_id} could not be retrieved after insert",
                    status_code=404,
                )
            return created

    zones_summary = ", ".join(attempted_zones)
    raise GcpZoneExhaustedError(
        f"GCP GPU capacity exhausted across attempted zone(s): {zones_summary}",
        status_code=last_exhausted.status_code if last_exhausted is not None else 503,
        reason=last_exhausted.reason if last_exhausted is not None else "ZONE_RESOURCE_POOL_EXHAUSTED",
    )


async def start_instance(
    instance_id: str,
    *,
    http_client: httpx.AsyncClient | None = None,
    oauth_transport: Any = None,
    config: GcpConfig | None = None,
    operation_timeout_seconds: float = DEFAULT_OPERATION_TIMEOUT_SECONDS,
    poll_interval_seconds: float = DEFAULT_OPERATION_POLL_INTERVAL_SECONDS,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> None:
    """Start a stopped GCE instance and wait for its zone operation to finish."""
    zone, name = parse_instance_id(instance_id)
    cfg = config if config is not None else load_config()
    url = f"{COMPUTE_API_BASE}/projects/{cfg.project}/zones/{zone}/instances/{name}/start"

    async with _use_api_client(http_client) as client:
        status, body = await _gcp_api_request(
            client,
            cfg,
            "POST",
            url,
            oauth_transport=oauth_transport,
        )
        if status not in (200, 201):
            raise _parse_api_error(
                status,
                body,
                default_message=f"GCP instance start failed for {zone}:{name}",
                zone=zone,
            )
        operation = _parse_json_object(body, label=f"GCP start operation for {zone}:{name}")
        await _wait_zone_operation(
            client,
            cfg,
            zone,
            operation,
            oauth_transport=oauth_transport,
            timeout_seconds=operation_timeout_seconds,
            poll_interval_seconds=poll_interval_seconds,
            sleep_fn=sleep_fn,
            monotonic_fn=monotonic_fn,
        )


async def stop_instance(
    instance_id: str,
    *,
    http_client: httpx.AsyncClient | None = None,
    oauth_transport: Any = None,
    config: GcpConfig | None = None,
    operation_timeout_seconds: float = DEFAULT_OPERATION_TIMEOUT_SECONDS,
    poll_interval_seconds: float = DEFAULT_OPERATION_POLL_INTERVAL_SECONDS,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> None:
    """Stop a running GCE instance and wait for its zone operation to finish."""
    zone, name = parse_instance_id(instance_id)
    cfg = config if config is not None else load_config()
    url = f"{COMPUTE_API_BASE}/projects/{cfg.project}/zones/{zone}/instances/{name}/stop"

    async with _use_api_client(http_client) as client:
        status, body = await _gcp_api_request(
            client,
            cfg,
            "POST",
            url,
            oauth_transport=oauth_transport,
        )
        if status not in (200, 201):
            raise _parse_api_error(
                status,
                body,
                default_message=f"GCP instance stop failed for {zone}:{name}",
                zone=zone,
            )
        operation = _parse_json_object(body, label=f"GCP stop operation for {zone}:{name}")
        await _wait_zone_operation(
            client,
            cfg,
            zone,
            operation,
            oauth_transport=oauth_transport,
            timeout_seconds=operation_timeout_seconds,
            poll_interval_seconds=poll_interval_seconds,
            sleep_fn=sleep_fn,
            monotonic_fn=monotonic_fn,
        )


async def delete_instance(
    instance_id: str,
    *,
    http_client: httpx.AsyncClient | None = None,
    oauth_transport: Any = None,
    config: GcpConfig | None = None,
    operation_timeout_seconds: float = DEFAULT_OPERATION_TIMEOUT_SECONDS,
    poll_interval_seconds: float = DEFAULT_OPERATION_POLL_INTERVAL_SECONDS,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> None:
    """Delete a GCE instance and wait for its zone operation to finish (404 treated as deleted)."""
    zone, name = parse_instance_id(instance_id)
    cfg = config if config is not None else load_config()
    url = f"{COMPUTE_API_BASE}/projects/{cfg.project}/zones/{zone}/instances/{name}"

    async with _use_api_client(http_client) as client:
        status, body = await _gcp_api_request(
            client,
            cfg,
            "DELETE",
            url,
            oauth_transport=oauth_transport,
        )
        if status == 404:
            return
        if status not in (200, 202, 204):
            raise _parse_api_error(
                status,
                body,
                default_message=f"GCP instance delete failed for {zone}:{name}",
                zone=zone,
            )
        if not body.strip():
            return
        operation = _parse_json_object(body, label=f"GCP delete operation for {zone}:{name}")
        await _wait_zone_operation(
            client,
            cfg,
            zone,
            operation,
            oauth_transport=oauth_transport,
            timeout_seconds=operation_timeout_seconds,
            poll_interval_seconds=poll_interval_seconds,
            sleep_fn=sleep_fn,
            monotonic_fn=monotonic_fn,
        )
