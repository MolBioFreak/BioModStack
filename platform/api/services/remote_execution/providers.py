"""Remote execution provider adapter protocol and registry."""
from __future__ import annotations

import os
from typing import Protocol, runtime_checkable

from . import colab as colab_client
from . import vast as vast_client
from .colab_proxy_bridge import colab_control_master
from .contracts import (
    REGISTERED_PROVIDERS,
    DiscoveredExecutionTarget,
    ExecutionTargetInventoryResponse,
)
from .transport import (
    RemoteConnection,
    run_remote,
    capture_target_host_key,
    target_host_key_is_pinned,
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


_PROVIDERS: dict[str, RemoteProviderAdapter] = {
    "vast": VastProviderAdapter(),
    "colab": ColabProviderAdapter(),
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
