"""Remote execution provider adapter protocol and registry."""
from __future__ import annotations

import asyncio
import os
import time
from types import SimpleNamespace
from typing import Awaitable, Callable, Protocol, runtime_checkable

from . import colab as colab_client
from . import gcp as gcp_client
from . import vast as vast_client
from .colab_proxy_bridge import colab_control_master
from .contracts import (
    REGISTERED_PROVIDERS,
    DiscoveredExecutionTarget,
    ExecutionTargetInventoryResponse,
)
from .transport import (
    RemoteConnection,
    RemoteConnectionError,
    RemoteHostKeyUnavailable,
    RemoteTransportError,
    run_remote,
    capture_target_host_key,
    target_host_key_is_pinned,
)

GCP_HOST_PREP_ERRORS: frozenset[str] = frozenset({
    "GCP host runtime preparation failed",
    "GCP host runtime preparation failed: noninteractive sudo is required",
    "GCP host runtime preparation failed: worker root is not a writable directory",
    "GCP host runtime preparation failed: NVIDIA GPU driver (nvidia-smi) unavailable",
    "GCP host runtime preparation failed: AppArmor unprivileged userns sysctl configuration failed",
    "GCP host runtime preparation failed: uidmap/fuse3/squashfuse installation failed",
})

_GCP_PREPARE_HOST_SCRIPT: bytes = (
    b"set -eu\n"
    b"fail() { printf '%s\\n' \"$1\" >&2; exit 21; }\n"
    b"root=\"${1:-}\"\n"
    b"case \"$root\" in\n"
    b"  /*) ;;\n"
    b"  *) fail 'GCP host runtime preparation failed: worker root is not a writable directory' ;;\n"
    b"esac\n"
    b"if [ \"$(id -u)\" -eq 0 ]; then\n"
    b"  PRIV=\"\"\n"
    b"elif command -v sudo >/dev/null 2>&1 && sudo -n true >/dev/null 2>&1; then\n"
    b"  PRIV=\"sudo -n\"\n"
    b"else\n"
    b"  fail 'GCP host runtime preparation failed: noninteractive sudo is required'\n"
    b"fi\n"
    b"if [ -L \"$root\" ] || { [ -e \"$root\" ] && [ ! -d \"$root\" ]; }; then\n"
    b"  fail 'GCP host runtime preparation failed: worker root is not a writable directory'\n"
    b"fi\n"
    b"if [ ! -d \"$root\" ]; then\n"
    b"  mkdir -p -- \"$root\" 2>/dev/null || $PRIV mkdir -p -- \"$root\" || fail 'GCP host runtime preparation failed: worker root is not a writable directory'\n"
    b"fi\n"
    b"if [ ! -w \"$root\" ] || [ \"$(stat -c '%u' \"$root\" 2>/dev/null || echo '')\" != \"$(id -u)\" ]; then\n"
    b"  $PRIV chown \"$(id -u):$(id -g)\" -- \"$root\" || fail 'GCP host runtime preparation failed: worker root is not a writable directory'\n"
    b"fi\n"
    b"[ -d \"$root\" ] && [ ! -L \"$root\" ] && [ -w \"$root\" ] || fail 'GCP host runtime preparation failed: worker root is not a writable directory'\n"
    b"nvidia-smi >/dev/null 2>&1 || fail 'GCP host runtime preparation failed: NVIDIA GPU driver (nvidia-smi) unavailable'\n"
    b"if [ -f /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then\n"
    b"  if [ \"$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null || echo 0)\" = \"1\" ]; then\n"
    b"    if [ -n \"$PRIV\" ]; then\n"
    b"      printf 'kernel.apparmor_restrict_unprivileged_userns = 0\\n' | $PRIV tee /etc/sysctl.d/60-bms-apptainer-userns.conf >/dev/null || fail 'GCP host runtime preparation failed: AppArmor unprivileged userns sysctl configuration failed'\n"
    b"      $PRIV sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 >/dev/null || fail 'GCP host runtime preparation failed: AppArmor unprivileged userns sysctl configuration failed'\n"
    b"    else\n"
    b"      printf 'kernel.apparmor_restrict_unprivileged_userns = 0\\n' > /etc/sysctl.d/60-bms-apptainer-userns.conf || fail 'GCP host runtime preparation failed: AppArmor unprivileged userns sysctl configuration failed'\n"
    b"      sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 >/dev/null || fail 'GCP host runtime preparation failed: AppArmor unprivileged userns sysctl configuration failed'\n"
    b"    fi\n"
    b"  fi\n"
    b"fi\n"
    b"if [ -f /etc/os-release ]; then\n"
    b"  . /etc/os-release\n"
    b"  case \"${ID:-}\" in\n"
    b"    ubuntu|debian)\n"
    b"      missing_pkgs=\"\"\n"
    b"      command -v newuidmap >/dev/null 2>&1 || missing_pkgs=\"$missing_pkgs uidmap\"\n"
    b"      command -v fusermount3 >/dev/null 2>&1 || missing_pkgs=\"$missing_pkgs fuse3\"\n"
    b"      command -v squashfuse >/dev/null 2>&1 || missing_pkgs=\"$missing_pkgs squashfuse\"\n"
    b"      if [ -n \"$missing_pkgs\" ] && command -v apt-get >/dev/null 2>&1; then\n"
    b"        $PRIV env DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=120 -o Acquire::Retries=2 -o Acquire::http::Timeout=60 update >/dev/null || fail 'GCP host runtime preparation failed: uidmap/fuse3/squashfuse installation failed'\n"
    b"        $PRIV env DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=120 install -y --no-install-recommends $missing_pkgs >/dev/null || fail 'GCP host runtime preparation failed: uidmap/fuse3/squashfuse installation failed'\n"
    b"      fi\n"
    b"      ;;\n"
    b"  esac\n"
    b"fi\n"
    b"printf 'BMS_GCP_HOST_READY\\n'\n"
)


@runtime_checkable
class RemoteProviderAdapter(Protocol):
    name: str

    def is_configured(self) -> bool: ...

    async def list_owned_instances(self) -> ExecutionTargetInventoryResponse: ...

    async def get_owned_instance(self, instance_id: str) -> DiscoveredExecutionTarget: ...

    def build_connection(self, target: object) -> RemoteConnection: ...

    async def capture_host_key(self, connection: RemoteConnection) -> tuple[str, str]: ...

    async def host_key_is_pinned(self, connection: RemoteConnection) -> bool: ...

    async def prepare_host_runtime(self, connection: RemoteConnection, *, runner=None) -> None: ...

    async def on_target_deactivated(self, target: object) -> None: ...


class VastProviderAdapter:
    name: str = "vast"
    ssh_ready_timeout_seconds: float = 0.0

    def is_configured(self) -> bool:
        return bool(os.getenv("VAST_API_KEY", "").strip())

    async def list_owned_instances(self) -> ExecutionTargetInventoryResponse:
        return await vast_client.list_owned_instances()

    async def get_owned_instance(self, instance_id: str) -> DiscoveredExecutionTarget:
        return await vast_client.get_owned_instance(instance_id)

    def build_connection(self, target: object) -> RemoteConnection:
        return RemoteConnection.from_target(target)

    async def capture_host_key(self, connection: RemoteConnection) -> tuple[str, str]:
        return await capture_target_host_key(connection)

    async def host_key_is_pinned(self, connection: RemoteConnection) -> bool:
        return await target_host_key_is_pinned(connection)

    async def prepare_host_runtime(self, connection: RemoteConnection, *, runner=None) -> None:
        return None

    async def on_target_deactivated(self, target: object) -> None:
        return None


class ColabProviderAdapter:
    name: str = "colab"
    ssh_ready_timeout_seconds: float = 0.0

    def is_configured(self) -> bool:
        return colab_client.is_configured()

    async def list_owned_instances(self) -> ExecutionTargetInventoryResponse:
        return await colab_client.list_owned_instances()

    async def get_owned_instance(self, instance_id: str) -> DiscoveredExecutionTarget:
        return await colab_client.get_owned_instance(instance_id)

    def build_connection(self, target: object) -> RemoteConnection:
        return RemoteConnection.from_target(target)

    async def capture_host_key(self, connection: RemoteConnection) -> tuple[str, str]:
        return await capture_target_host_key(connection)

    async def host_key_is_pinned(self, connection: RemoteConnection) -> bool:
        return await target_host_key_is_pinned(connection)

    async def prepare_host_runtime(self, connection: RemoteConnection, *, runner=None) -> None:
        script = (
            b"set -eu\n"
            b"if [ -f /usr/lib64-nvidia/libcuda.so.1 ] && ! ldconfig -p 2>/dev/null | grep -q 'libcuda\\.so\\.1 (libc6,x86-64)'; then\n"
            b"  if [ \"$(id -u)\" -eq 0 ]; then\n"
            b"    printf '/usr/lib64-nvidia\\n' > /etc/ld.so.conf.d/00-colab-nvidia.conf\n"
            b"    ldconfig\n"
            b"  elif command -v sudo >/dev/null 2>&1; then\n"
            b"    printf '/usr/lib64-nvidia\\n' | sudo -n tee /etc/ld.so.conf.d/00-colab-nvidia.conf >/dev/null\n"
            b"    sudo -n ldconfig\n"
            b"  else\n"
            b"    exit 1\n"
            b"  fi\n"
            b"fi\n"
        )
        exec_fn = runner if runner is not None else run_remote
        await exec_fn(connection, ["sh", "-s"], input_bytes=script, timeout=30)

    async def on_target_deactivated(self, target: object) -> None:
        endpoint = str(getattr(target, "provider_instance_id", "") or "").strip()
        if not endpoint:
            target_id = str(getattr(target, "id", "") or "").strip()
            if target_id.startswith("colab:"):
                endpoint = target_id.removeprefix("colab:")
        if endpoint:
            await colab_control_master.close_master(endpoint)


class GcpProviderAdapter:
    name: str = "gcp"
    ssh_ready_timeout_seconds: float = 60.0
    ssh_ready_poll_interval_seconds: float = 2.0

    def is_configured(self) -> bool:
        return gcp_client.is_configured()

    async def list_owned_instances(self) -> ExecutionTargetInventoryResponse:
        return await gcp_client.list_owned_inventory()

    async def get_owned_instance(self, instance_id: str) -> DiscoveredExecutionTarget:
        instance = await gcp_client.get_owned_instance(instance_id)
        if instance is None:
            raise gcp_client.GcpApiError(
                "The selected GCP instance is absent from the owned-instance inventory",
                status_code=404,
            )
        return instance

    def build_connection(self, target: object) -> RemoteConnection:
        raw_user = str(getattr(target, "username", "") or "").strip()
        raw_port = getattr(target, "port", None)
        if raw_user and raw_port is not None:
            return RemoteConnection.from_target(target)
        fallback_user = raw_user or gcp_client._parse_ssh_user_safe()
        effective_port = 22 if raw_port is None else raw_port
        proxy = SimpleNamespace(
            id=getattr(target, "id", ""),
            provider=str(getattr(target, "provider", "") or "gcp"),
            provider_instance_id=getattr(target, "provider_instance_id", None),
            host=getattr(target, "host", None),
            port=effective_port,
            username=fallback_user,
            remote_root=getattr(target, "remote_root", None),
            capabilities=getattr(target, "capabilities", None),
        )
        return RemoteConnection.from_target(proxy)

    async def capture_host_key(
        self,
        connection: RemoteConnection,
        *,
        timeout_seconds: float = 60.0,
        poll_interval_seconds: float = 2.0,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> tuple[str, str]:
        deadline = monotonic_fn() + max(0.0, float(timeout_seconds))
        interval = max(0.0, float(poll_interval_seconds))
        while True:
            try:
                return await capture_target_host_key(connection)
            except RemoteHostKeyUnavailable:
                remaining = deadline - monotonic_fn()
                if remaining <= 0:
                    raise
                await sleep_fn(min(interval, remaining))

    async def host_key_is_pinned(self, connection: RemoteConnection) -> bool:
        return await target_host_key_is_pinned(connection)

    async def prepare_host_runtime(self, connection: RemoteConnection, *, runner=None) -> None:
        exec_fn = runner if runner is not None else run_remote
        try:
            result = await exec_fn(
                connection,
                ["sh", "-s", "--", connection.remote_root],
                input_bytes=_GCP_PREPARE_HOST_SCRIPT,
                timeout=120,
            )
        except RemoteConnectionError:
            raise
        except RemoteTransportError as exc:
            message = str(exc).strip()
            if message in GCP_HOST_PREP_ERRORS or message in {
                "Remote transport timed out",
                "Remote SSH host key changed",
            }:
                raise
            raise RemoteTransportError("GCP host runtime preparation failed") from exc
        stdout = str(getattr(result, "stdout", "") or "")
        if "BMS_GCP_HOST_READY" not in stdout.splitlines():
            raise RemoteTransportError("GCP host runtime preparation failed")

    async def on_target_deactivated(self, target: object) -> None:
        return None


_PROVIDERS: dict[str, RemoteProviderAdapter] = {
    "vast": VastProviderAdapter(),
    "colab": ColabProviderAdapter(),
    "gcp": GcpProviderAdapter(),
}


def get_provider(name: str) -> RemoteProviderAdapter:
    key = str(name or "").strip().lower()
    adapter = _PROVIDERS.get(key)
    if adapter is None:
        raise ValueError(f"Unknown remote execution provider: {name!r}")
    return adapter


def registered_providers() -> tuple[str, ...]:
    return REGISTERED_PROVIDERS


def configured_providers() -> list[RemoteProviderAdapter]:
    return [
        _PROVIDERS[name]
        for name in REGISTERED_PROVIDERS
        if _PROVIDERS[name].is_configured()
    ]
