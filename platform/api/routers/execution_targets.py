"""Operator API for attaching an already-running execution target."""
from __future__ import annotations

import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Query
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_session
from mobile_apk_auth import is_authorized_tailscale_read_only_request
from routers import system as system_router
from routers.system import _require_local_admin
from services.remote_execution.contracts import (
    ColabAccountUsage,
    ColabCreateRuntimeRequest,
    ColabStopRuntimeRequest,
    ColabStopRuntimeResponse,
    ExecutionTargetActivateRequest,
    GcpCreateInstanceRequest,
    GcpInstanceActionRequest,
    GcpInstanceActionResponse,
    GcpProviderConfigStatus,
    PreloadRequest, ProvisionRequest, ProvisionSelection, ProvisionPreview, ObservedArtifactInventory,
    WorkflowProvisionSelection, WorkflowProvisionRequest, WorkflowPackSelection, WorkflowPackRequest, WorkflowPackCatalogEntry,
    ExecutionTargetInventoryResponse,
    ExecutionTargetResponse, ExecutionTargetDetails, CachedArtifactPage, PreloadArtifactPage,
    HFAssetLinkStatus,
    HFAssetLinkCheckRequest,
    TargetPartitionPatchRequest,
)
from services.remote_execution.targets import (
    ExecutionTargetError,
    active_remote_telemetry,
    create_colab_runtime,
    create_gcp_instance,
    deactivate_target, dismiss_target,
    delete_gcp_instance,
    get_colab_usage,
    get_gcp_config,
    list_targets, get_target, observed_artifact_inventory,
    refresh_colab_targets,
    refresh_gcp_targets,
    refresh_vast_targets,
    start_gcp_instance,
    stop_colab_runtime,
    stop_gcp_instance,
    target_status, artifact_page, _target_response,
    update_target_partition,
)

from services.remote_execution.managed_inventory import (
    ManagedInventory, project_inventory, ManagedInventorySummary, ManagedInventoryArtifactPage,
    read_inventory_summary, read_inventory_artifacts,
)

def _require_local_admin_or_tailscale_read_only(request: Request) -> None:
    if request.client and request.client.host not in system_router.LOCAL_ADMIN_HOSTS:
        if is_authorized_tailscale_read_only_request(request):
            return
        raise HTTPException(status_code=403, detail="BioModStack system-admin routes are limited to local requests")


router = APIRouter()


def _target_http_status(exc: ExecutionTargetError) -> int:
    msg = str(exc).lower()
    return 404 if ("not found" in msg or "does not exist" in msg) else 409


def _provider_error_http_status(exc: ExecutionTargetError) -> int:
    detail = str(exc).lower()
    if (
        any(
            token in detail
            for token in (
                "not configured",
                "unavailable",
                "request failed",
                "timed out",
                "timeout",
                "exhausted",
                "quota",
                "oauth",
                "credentials",
                "redirect refused",
                "size limit",
                "invalid json",
                "malformed",
                "gcp api",
                "zone operation",
            )
        )
        or re.search(r"\bhttp 5\d\d\b", detail) is not None
    ):
        return 503
    return 409


_colab_error_http_status = _provider_error_http_status


@router.get('/providers/huggingface', response_model=HFAssetLinkStatus, dependencies=[Depends(_require_local_admin_or_tailscale_read_only)])
async def hf_asset_link_status():
    """Deployment-owned config only. No cloud calls, keys or capability URLs."""
    from services.remote_execution.hf_assets import readiness
    return readiness()


@router.post('/providers/huggingface/check', response_model=HFAssetLinkStatus, dependencies=[Depends(_require_local_admin)])
async def check_hf_asset_link(request: HFAssetLinkCheckRequest | None = None):
    """Explicit read-only private-bucket authentication; never upload or rent."""
    from services.remote_execution.hf_assets import check_connection
    return await check_connection()


@router.get('/{execution_target_id}/runtime-inventory', response_model=ManagedInventory | None, dependencies=[Depends(_require_local_admin_or_tailscale_read_only)])
async def runtime_inventory(execution_target_id: str, session: AsyncSession = Depends(get_session)):
    try:
        return project_inventory(await get_target(session, execution_target_id))
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get('/{execution_target_id}/runtime-inventory/summary', response_model=ManagedInventorySummary | None, dependencies=[Depends(_require_local_admin_or_tailscale_read_only)])
async def runtime_inventory_summary(execution_target_id: str, session: AsyncSession = Depends(get_session)):
    try:
        return await read_inventory_summary(session, execution_target_id)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get('/{execution_target_id}/runtime-inventory/artifacts', response_model=ManagedInventoryArtifactPage, dependencies=[Depends(_require_local_admin_or_tailscale_read_only)])
async def runtime_inventory_artifacts(execution_target_id: str,
    observation_id: str = Query(pattern=r'^[0-9a-f]{64}$'),
    release_sha256: str = Query(pattern=r'^[0-9a-f]{64}$'),
    offset: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=250),
    session: AsyncSession = Depends(get_session)):
    try:
        return await read_inventory_artifacts(session, execution_target_id, observation_id, release_sha256, offset, limit)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=_target_http_status(exc), detail=str(exc)) from exc


@router.post('/{execution_target_id}/runtime-inventory/refresh', response_model=ManagedInventory | ManagedInventorySummary | None, dependencies=[Depends(_require_local_admin)])
async def refresh_runtime_inventory(execution_target_id: str, http_request: Request,
                                    summary: bool = Query(default=False),
                                    session: AsyncSession = Depends(get_session)):
    controller = getattr(http_request.app.state, 'preload_controller', None)
    if controller is None:
        raise HTTPException(status_code=503, detail='Preload service is unavailable')
    try:
        if summary:
            return await controller.refresh_inventory(session, execution_target_id, summary=True)
        return await controller.refresh_inventory(session, execution_target_id)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("", response_model=list[ExecutionTargetResponse], dependencies=[Depends(_require_local_admin_or_tailscale_read_only)])
async def execution_targets(session: AsyncSession = Depends(get_session)):
    try:
        return await list_targets(session)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post(
    "/providers/vast/refresh",
    response_model=ExecutionTargetInventoryResponse,
    dependencies=[Depends(_require_local_admin)],
)
async def refresh_vast_inventory(session: AsyncSession = Depends(get_session)):
    try:
        return await refresh_vast_targets(session)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get(
    "/providers/colab/usage",
    response_model=ColabAccountUsage,
    dependencies=[Depends(_require_local_admin_or_tailscale_read_only)],
)
async def colab_account_usage():
    try:
        return await get_colab_usage()
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post(
    "/providers/colab/refresh",
    response_model=ExecutionTargetInventoryResponse,
    dependencies=[Depends(_require_local_admin)],
)
async def refresh_colab_inventory(session: AsyncSession = Depends(get_session)):
    try:
        return await refresh_colab_targets(session)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post(
    "/providers/colab/runtimes",
    response_model=ExecutionTargetResponse,
    status_code=201,
    dependencies=[Depends(_require_local_admin)],
)
async def create_colab_execution_runtime(
    request: ColabCreateRuntimeRequest,
    session: AsyncSession = Depends(get_session),
):
    try:
        return await create_colab_runtime(session, request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=_provider_error_http_status(exc), detail=str(exc)) from exc


@router.post(
    "/providers/colab/runtimes/{endpoint}/stop",
    response_model=ColabStopRuntimeResponse,
    dependencies=[Depends(_require_local_admin)],
)
async def stop_colab_execution_runtime(
    endpoint: str,
    request: ColabStopRuntimeRequest,
    session: AsyncSession = Depends(get_session),
):
    try:
        return await stop_colab_runtime(
            session,
            endpoint,
            confirm=request.confirm,
            force=request.force,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=_provider_error_http_status(exc), detail=str(exc)) from exc


@router.get(
    "/providers/gcp/config",
    response_model=GcpProviderConfigStatus,
    dependencies=[Depends(_require_local_admin_or_tailscale_read_only)],
)
async def gcp_provider_config():
    try:
        return await get_gcp_config()
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post(
    "/providers/gcp/refresh",
    response_model=ExecutionTargetInventoryResponse,
    dependencies=[Depends(_require_local_admin)],
)
async def refresh_gcp_inventory(session: AsyncSession = Depends(get_session)):
    try:
        return await refresh_gcp_targets(session)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post(
    "/providers/gcp/instances",
    response_model=ExecutionTargetResponse,
    status_code=201,
    dependencies=[Depends(_require_local_admin)],
)
async def create_gcp_execution_instance(
    request: GcpCreateInstanceRequest,
    session: AsyncSession = Depends(get_session),
):
    try:
        return await create_gcp_instance(session, request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=_provider_error_http_status(exc), detail=str(exc)) from exc


@router.post(
    "/providers/gcp/instances/{instance_id}/start",
    response_model=GcpInstanceActionResponse,
    dependencies=[Depends(_require_local_admin)],
)
async def start_gcp_execution_instance(
    instance_id: str,
    request: GcpInstanceActionRequest,
    session: AsyncSession = Depends(get_session),
):
    try:
        return await start_gcp_instance(
            session,
            instance_id,
            confirm=request.confirm,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=_provider_error_http_status(exc), detail=str(exc)) from exc


@router.post(
    "/providers/gcp/instances/{instance_id}/stop",
    response_model=GcpInstanceActionResponse,
    dependencies=[Depends(_require_local_admin)],
)
async def stop_gcp_execution_instance(
    instance_id: str,
    request: GcpInstanceActionRequest,
    session: AsyncSession = Depends(get_session),
):
    try:
        return await stop_gcp_instance(
            session,
            instance_id,
            confirm=request.confirm,
            force=request.force,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=_provider_error_http_status(exc), detail=str(exc)) from exc


@router.post(
    "/providers/gcp/instances/{instance_id}/delete",
    response_model=GcpInstanceActionResponse,
    dependencies=[Depends(_require_local_admin)],
)
async def delete_gcp_execution_instance(
    instance_id: str,
    request: GcpInstanceActionRequest,
    session: AsyncSession = Depends(get_session),
):
    try:
        return await delete_gcp_instance(
            session,
            instance_id,
            confirm=request.confirm,
            force=request.force,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=_provider_error_http_status(exc), detail=str(exc)) from exc


@router.post("/activate", response_model=ExecutionTargetResponse, status_code=202, dependencies=[Depends(_require_local_admin)])
async def activate_execution_target(
    request: ExecutionTargetActivateRequest,
    http_request: Request,
    session: AsyncSession = Depends(get_session),
):
    try:
        controller = getattr(http_request.app.state, "attachment_controller", None)
        if controller is None:
            raise HTTPException(status_code=503, detail="Attachment service is unavailable")
        return await controller.attach(session, request)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{execution_target_id}/dismiss", response_model=ExecutionTargetResponse, dependencies=[Depends(_require_local_admin)])
async def dismiss_execution_target(execution_target_id: str, session: AsyncSession = Depends(get_session)):
    try:
        return await dismiss_target(session, execution_target_id)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=_target_http_status(exc), detail=str(exc)) from exc


@router.post("/{execution_target_id}/deactivate", response_model=ExecutionTargetResponse, dependencies=[Depends(_require_local_admin)])
async def deactivate_execution_target(
    execution_target_id: str,
    force: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
):
    try:
        return await deactivate_target(session, execution_target_id, force=force)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=_target_http_status(exc), detail=str(exc)) from exc


@router.patch("/{execution_target_id}/partition", response_model=ExecutionTargetResponse, dependencies=[Depends(_require_local_admin)])
async def patch_execution_target_partition(
    execution_target_id: str,
    request: TargetPartitionPatchRequest,
    session: AsyncSession = Depends(get_session),
):
    try:
        return await update_target_partition(session, execution_target_id, request)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ExecutionTargetError as exc:
        detail = str(exc)
        lowered = detail.lower()
        if "not found" in lowered or "does not exist" in lowered:
            status_code = 404
        elif "reserved_vram_mb" in lowered or "max_vram_mb" in lowered:
            status_code = 422
        else:
            status_code = 409
        raise HTTPException(status_code=status_code, detail=detail) from exc


@router.post("/{execution_target_id}/preload", response_model=ExecutionTargetResponse, status_code=202, dependencies=[Depends(_require_local_admin)])
async def preload_execution_target(
    execution_target_id: str,
    request: PreloadRequest,
    http_request: Request,
    session: AsyncSession = Depends(get_session),
):
    controller = getattr(http_request.app.state, "preload_controller", None)
    if controller is None:
        raise HTTPException(status_code=503, detail="Preload service is unavailable")
    try:
        return await controller.start(session, execution_target_id, request)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/provision/catalog", response_model=list[ProvisionSelection | WorkflowPackCatalogEntry], dependencies=[Depends(_require_local_admin_or_tailscale_read_only)])
async def provision_catalog():
    from model_registry import (
        INDEPENDENT_RUNTIME_IMAGES,
        INDEPENDENT_RUNTIME_MODELS,
        WORKFLOW_PACK_IDS,
        get_registry,
        workflow_pack_components,
    )
    return [ProvisionSelection(kind=kind, model_id=model_id)
        for kind, models in (("model", INDEPENDENT_RUNTIME_MODELS), ("image", INDEPENDENT_RUNTIME_IMAGES))
        for model_id in sorted(models)
        if get_registry().get_model(model_id) is not None] + [
            WorkflowPackCatalogEntry(kind="workflow_pack", workflow_id=workflow_id,
                                     components=list(workflow_pack_components(workflow_id)))
            for workflow_id in WORKFLOW_PACK_IDS]


@router.post("/{execution_target_id}/provision/preview", response_model=ProvisionPreview, dependencies=[Depends(_require_local_admin)])
async def preview_provision(execution_target_id: str, request: ProvisionSelection | WorkflowProvisionSelection | WorkflowPackSelection,
                            http_request: Request, session: AsyncSession = Depends(get_session)):
    controller = getattr(http_request.app.state, "preload_controller", None)
    if controller is None:
        raise HTTPException(status_code=503, detail="Preload service is unavailable")
    try:
        return await controller.preview(session, execution_target_id, request, http_request=http_request)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{execution_target_id}/provision", response_model=ExecutionTargetResponse, status_code=202, dependencies=[Depends(_require_local_admin)])
async def provision_execution_target(execution_target_id: str, request: ProvisionRequest | WorkflowProvisionRequest | WorkflowPackRequest,
                                      http_request: Request, session: AsyncSession = Depends(get_session)):
    controller = getattr(http_request.app.state, "preload_controller", None)
    if controller is None:
        raise HTTPException(status_code=503, detail="Preload service is unavailable")
    try:
        return await controller.start(session, execution_target_id, request, http_request=http_request)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{execution_target_id}/provision/{operation_id}/cancel", response_model=ExecutionTargetResponse, status_code=202, dependencies=[Depends(_require_local_admin)])
async def cancel_provision(execution_target_id: str, operation_id: str, http_request: Request,
                           session: AsyncSession = Depends(get_session)):
    controller = getattr(http_request.app.state, "preload_controller", None)
    if controller is None:
        raise HTTPException(status_code=503, detail="Preload service is unavailable")
    try:
        return await controller.cancel(session, execution_target_id, operation_id)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{execution_target_id}/provision/{operation_id}/retry", response_model=ExecutionTargetResponse, status_code=202, dependencies=[Depends(_require_local_admin)])
async def retry_provision(execution_target_id: str, operation_id: str,
                          request: ProvisionRequest | WorkflowProvisionRequest | WorkflowPackRequest, http_request: Request,
                          session: AsyncSession = Depends(get_session)):
    controller = getattr(http_request.app.state, "preload_controller", None)
    if controller is None:
        raise HTTPException(status_code=503, detail="Preload service is unavailable")
    try:
        return await controller.start(session, execution_target_id, request, retry_operation_id=operation_id, http_request=http_request)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/{execution_target_id}/artifact-inventory", response_model=ObservedArtifactInventory | None, dependencies=[Depends(_require_local_admin_or_tailscale_read_only)])
async def artifact_inventory(execution_target_id: str, session: AsyncSession = Depends(get_session)):
    try:
        return observed_artifact_inventory(await get_target(session, execution_target_id))
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/active/telemetry", dependencies=[Depends(_require_local_admin_or_tailscale_read_only)])
async def execution_target_telemetry(
    session: AsyncSession = Depends(get_session), since: str | None = None,
    execution_target_id: str | None = None,
):
    return await active_remote_telemetry(session, since, execution_target_id)


@router.get("/{execution_target_id}", response_model=ExecutionTargetResponse, dependencies=[Depends(_require_local_admin_or_tailscale_read_only)])
async def execution_target_status(execution_target_id: str, session: AsyncSession = Depends(get_session)):
    try:
        return await target_status(session, execution_target_id)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{execution_target_id}/details", response_model=ExecutionTargetDetails, dependencies=[Depends(_require_local_admin_or_tailscale_read_only)])
async def execution_target_details(execution_target_id: str, session: AsyncSession = Depends(get_session)):
    try:
        return _target_response(await get_target(session, execution_target_id), details=True)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{execution_target_id}/artifact-inventory/artifacts", response_model=CachedArtifactPage, dependencies=[Depends(_require_local_admin_or_tailscale_read_only)])
async def inventory_artifacts(execution_target_id: str, offset: int = Query(default=0, ge=0),
                              limit: int = Query(default=100, ge=1, le=250),
                              session: AsyncSession = Depends(get_session)):
    try:
        return await artifact_page(session, execution_target_id, offset=offset, limit=limit)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{execution_target_id}/preload/{operation_id}/artifacts", response_model=PreloadArtifactPage, dependencies=[Depends(_require_local_admin_or_tailscale_read_only)])
async def preload_artifacts(execution_target_id: str, operation_id: str,
                            collection: Literal["progress", "cached"] = "progress",
                            offset: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=250),
                            session: AsyncSession = Depends(get_session)):
    try:
        return await artifact_page(session, execution_target_id, operation_id=operation_id,
                                   collection=collection, offset=offset, limit=limit)
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
