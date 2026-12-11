"""
System administration routes for cache cleanup, runtime control, and install-profile maintenance.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, StrictInt, StrictFloat
from starlette.concurrency import run_in_threadpool

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]
for root in (REPO_ROOT, API_ROOT):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from biomodstack_configuration import ConfigurationBlocked  # noqa: E402
from biomodstack_runtime_profile import install_profile_snapshot, save_install_profile  # noqa: E402
from services.workflow_adapter import (  # noqa: E402
    WorkflowAdapterRequestError,
    request_via_workflow_adapter,
    workflow_adapter_enabled,
)
from biomodstack_services import (  # noqa: E402
    CORE_RUNTIME_SERVICE,
    WORKFLOW_ADAPTER_SERVICE,
    ServiceManagerError,
    desktop_app_status,
    launch_desktop_app,
    resolve_runtime_mode,
    restart_all,
    restart_api,
    runtime_descriptor,
    runtime_port_settings,
    save_runtime_port_settings,
    start_api,
    start_all,
    start_runtime_target,
    stop_api,
    stop_all,
)
from paths import get_db_path, get_results_dir, get_work_dir  # noqa: E402
from services.addon_status import probe_stats_addon  # noqa: E402

router = APIRouter(prefix="/system", tags=["system"])

LOCAL_ADMIN_HOSTS = {None, "127.0.0.1", "::1", "localhost", "testclient"}


class CleanupResult(BaseModel):
    success: bool
    message: str
    files_before: int
    files_after: int
    space_freed: str


class DiskUsage(BaseModel):
    work_dir_size: str
    work_dir_files: int
    results_size: str
    results_files: int


class DbInfo(BaseModel):
    path: str
    exists: bool
    size_bytes: int
    journal_mode: str | None
    busy_timeout_ms: int | None


class InstallProfilePayload(BaseModel):
    development_project_root: str | None = None
    production_project_root: str | None = None
    local_cpu_threads: StrictInt | None = None
    local_memory_gib: StrictFloat | None = None
    dev_data_root: str | None = None
    dev_results_dir: str | None = None
    results_dir: str | None = None
    dev_api_host_port: int | None = None
    development_workflow_adapter_url: str | None = None
    production_workflow_adapter_url: str | None = None
    api_image: str | None = None
    web_image: str | None = None
    host_agent_image: str | None = None
    cpu_power_image: str | None = None
    data_root: str | None = None
    inputs_dir: str | None = None
    db_path: str | None = None
    container_dir: str | None = None
    weights_root: str | None = None
    colabfold_db: str | None = None
    msa_cache_dir: str | None = None
    sabdab_cache_dir: str | None = None
    work_dir: str | None = None
    analysis_cache_dir: str | None = None
    container_state_path: str | None = None
    inputs_container_path: str | None = None
    db_container_path: str | None = None
    api_host_port: int | None = None
    dev_web_host_port: int | None = None
    web_host_port: int | None = None
    cors_origins: list[str] | None = None
    workflow_adapter_url: str | None = None
    compose_project_name: str | None = None
    core_runtime_mode: bool | None = None
    features: dict[str, bool] | None = None


class RuntimePortsPayload(BaseModel):
    dev_web_host_port: int | None = None
    prod_web_host_port: int | None = None


class InstallFeaturesPayload(BaseModel):
    features: dict[str, bool]


DEV_INSTALL_FEATURES: dict[str, bool] = {
    "bioxp": os.getenv("BMS_FEATURE_BIOXP", "0").strip().lower() in {"1", "true", "yes", "on"},
}


class RuntimeStartTargetPayload(BaseModel):
    target: str | None = None


class LaunchDesktopAppPayload(BaseModel):
    runtime: str | None = None
    url: str | None = None


_LOOPBACK_URL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _validate_loopback_desktop_url(raw_url: str | None) -> str | None:
    if raw_url is None:
        return None
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"}:
        raise HTTPException(
            status_code=400,
            detail="Desktop app URL must use http or https on a loopback host (127.0.0.1, localhost, or ::1)",
        )
    if parsed.username is not None or parsed.password is not None:
        raise HTTPException(
            status_code=400,
            detail="Desktop app URL must not include embedded credentials",
        )
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_URL_HOSTS:
        raise HTTPException(
            status_code=400,
            detail="Desktop app URL must target a loopback host (127.0.0.1, localhost, or ::1)",
        )
    try:
        _ = parsed.port
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid port in desktop app URL: {exc}") from exc
    return cleaned



def _require_local_admin(request: Request) -> None:
    if request.client and request.client.host not in LOCAL_ADMIN_HOSTS:
        raise HTTPException(status_code=403, detail="BioModStack system-admin routes are limited to local requests")


def _resolve_runtime(runtime: str | None) -> str:
    try:
        return resolve_runtime_mode(runtime)
    except ServiceManagerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _install_profile_response(profile: Mapping[str, object] | None = None) -> dict[str, object]:
    return install_profile_snapshot(profile=profile)


def _core_runtime_mode_enabled() -> bool:
    normalized = str(os.getenv("BMS_CORE_RUNTIME_MODE") or "").strip().lower()
    return normalized not in {"", "0", "false", "no", "off"}


def _system_control_should_proxy_to_workflow_adapter() -> bool:
    return _core_runtime_mode_enabled() and workflow_adapter_enabled()


def _mark_current_api_ready(payload: dict[str, object]) -> dict[str, object]:
    """Normalize runtime status for responses served by this API process.

    `runtime_descriptor()` is also used by CLI/status paths, where probing
    http://127.0.0.1:8000/api/health is appropriate.  From inside the FastAPI
    route that is currently serving `/api/system/runtime-state`, however, that
    same self-HTTP probe can time out on a single-worker server even though the
    API is obviously reachable.  The route is live if it is returning this
    payload, so mark API health as ready and derive container-runtime service
    readiness from the live HTTP surfaces instead of container-local systemd.
    """
    if not isinstance(payload, dict):
        return payload

    normalized = dict(payload)
    health_raw = normalized.get("health")
    if not isinstance(health_raw, dict):
        return normalized

    health = dict(health_raw)
    if "api_ready" in health:
        health["api_ready"] = True
    normalized["health"] = health

    services_raw = normalized.get("services")
    if normalized.get("runtime_mode") != "container":
        if isinstance(services_raw, list) and services_raw and all(isinstance(service, dict) for service in services_raw):
            services: list[object] = []
            for service in services_raw:
                item = dict(service)
                name = str(item.get("name") or "")
                if name == "biomodstack-frontend.service":
                    systemd_active = bool(item.get("active"))
                    http_ready = bool(health.get("frontend_ready"))
                    item["systemd_active"] = systemd_active
                    item["active"] = http_ready
                    item["active_source"] = "http-health" if http_ready else "http-health-failed"
                services.append(item)
            normalized["services"] = services
            normalized["runtime_ready"] = all(bool(value) for value in health.values())
            normalized["runtime_active"] = all(bool(service.get("active")) for service in services if isinstance(service, dict)) and bool(normalized["runtime_ready"])
        return normalized

    if not isinstance(services_raw, list):
        return normalized

    derived_ready = {
        WORKFLOW_ADAPTER_SERVICE: bool(health.get("adapter_ready")),
        CORE_RUNTIME_SERVICE: bool(health.get("api_ready") and health.get("frontend_ready")),
    }
    services: list[object] = []
    for service in services_raw:
        if not isinstance(service, dict):
            services.append(service)
            continue
        item = dict(service)
        name = str(item.get("name") or "")
        if name in derived_ready:
            systemd_active = bool(item.get("active"))
            http_ready = bool(derived_ready[name])
            item["systemd_active"] = systemd_active
            item["active"] = http_ready
            item["active_source"] = "http-health" if http_ready else "http-health-failed"
        services.append(item)
    normalized["services"] = services
    if services and all(isinstance(service, dict) for service in services):
        normalized["runtime_active"] = all(bool(service.get("active")) for service in services if isinstance(service, dict))
        normalized["runtime_ready"] = normalized["runtime_active"]
    return normalized


def _start_runtime_target_via_workflow_adapter(target: str) -> dict[str, object]:
    response = request_via_workflow_adapter(
        "POST",
        "/api/workflow-adapter/runtime/start-target",
        {"target": target},
    )
    if isinstance(response, dict):
        return response
    return {"target": target, "control_mode": "host-adapter"}


def _runtime_target_for_mode(runtime_mode: str) -> str:
    return "dev" if runtime_mode == "dev" else "prod"


def _runtime_state_via_workflow_adapter(runtime_mode: str) -> dict[str, object]:
    response = request_via_workflow_adapter(
        "GET",
        f"/api/workflow-adapter/runtime/state?runtime={runtime_mode}",
    )
    if isinstance(response, dict):
        return response
    return {"runtime_mode": runtime_mode, "control_mode": "host-adapter"}


def _runtime_action_via_workflow_adapter(action_name: str, runtime_mode: str) -> dict[str, object]:
    if action_name == "start":
        return _start_runtime_target_via_workflow_adapter(_runtime_target_for_mode(runtime_mode))
    response = request_via_workflow_adapter(
        "POST",
        f"/api/workflow-adapter/runtime/{action_name}",
        {"runtime": runtime_mode},
    )
    if isinstance(response, dict):
        return response
    return {"runtime_mode": runtime_mode, "action": action_name, "control_mode": "host-adapter"}


def _run_runtime_action(
    request: Request,
    runtime: str | None,
    action_name: str,
    action: Callable[..., None],
) -> dict[str, object]:
    _require_local_admin(request)
    runtime_mode = _resolve_runtime(runtime)
    try:
        if _system_control_should_proxy_to_workflow_adapter():
            return _mark_current_api_ready(_runtime_action_via_workflow_adapter(action_name, runtime_mode))
        action(runtime_mode=runtime_mode)
        return _mark_current_api_ready(runtime_descriptor(runtime_mode=runtime_mode))
    except WorkflowAdapterRequestError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except (ServiceManagerError, FileNotFoundError, OSError, subprocess.CalledProcessError) as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc



@router.get("/runtime-state")
async def get_runtime_state(request: Request, runtime: str | None = None):
    _require_local_admin(request)
    runtime_mode = _resolve_runtime(runtime)
    try:
        if _system_control_should_proxy_to_workflow_adapter():
            try:
                response = await asyncio.to_thread(_runtime_state_via_workflow_adapter, runtime_mode)
                return _mark_current_api_ready(response)
            except WorkflowAdapterRequestError as exc:
                if exc.status_code != 404:
                    raise
            except RuntimeError:
                pass
        descriptor = await asyncio.to_thread(runtime_descriptor, runtime_mode=runtime_mode)
        return _mark_current_api_ready(descriptor)
    except WorkflowAdapterRequestError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except (ServiceManagerError, FileNotFoundError, OSError, subprocess.CalledProcessError) as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/runtime/start")
async def start_runtime(request: Request, runtime: str | None = None):
    return await asyncio.to_thread(_run_runtime_action, request, runtime, "start", start_all)


@router.post("/runtime/start-api")
async def start_runtime_api(request: Request, runtime: str | None = None):
    return await asyncio.to_thread(_run_runtime_action, request, runtime, "start-api", start_api)


@router.post("/runtime/start-target")
async def start_runtime_target_route(
    request: Request,
    payload: RuntimeStartTargetPayload | None = None,
    target: str | None = None,
):
    _require_local_admin(request)
    normalized_target = str(target or (payload.target if payload else None) or "prod").strip().lower()
    try:
        if _system_control_should_proxy_to_workflow_adapter():
            return await asyncio.to_thread(_start_runtime_target_via_workflow_adapter, normalized_target)
        await asyncio.to_thread(start_runtime_target, target=normalized_target)
    except WorkflowAdapterRequestError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except (ServiceManagerError, FileNotFoundError, OSError, subprocess.CalledProcessError) as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"target": normalized_target}


@router.post("/runtime/stop")
async def stop_runtime(request: Request, runtime: str | None = None):
    return await asyncio.to_thread(_run_runtime_action, request, runtime, "stop", stop_all)


@router.post("/runtime/stop-api")
async def stop_runtime_api(request: Request, runtime: str | None = None):
    return await asyncio.to_thread(_run_runtime_action, request, runtime, "stop-api", stop_api)


@router.post("/runtime/restart")
async def restart_runtime(request: Request, runtime: str | None = None):
    return await asyncio.to_thread(_run_runtime_action, request, runtime, "restart", restart_all)


@router.post("/runtime/restart-api")
async def restart_runtime_api(request: Request, runtime: str | None = None):
    return await asyncio.to_thread(_run_runtime_action, request, runtime, "restart-api", restart_api)


@router.get("/desktop-app/status")
async def get_desktop_app_status(request: Request):
    _require_local_admin(request)
    return await asyncio.to_thread(desktop_app_status)


@router.post("/launch-desktop-app")
async def post_launch_desktop_app(
    request: Request,
    payload: LaunchDesktopAppPayload | None = None,
):
    _require_local_admin(request)
    raw_runtime = payload.runtime.strip() if payload and payload.runtime is not None else ""
    runtime_mode = _resolve_runtime(raw_runtime) if raw_runtime else None
    validated_url = _validate_loopback_desktop_url(payload.url if payload else None)

    if _core_runtime_mode_enabled():
        raise HTTPException(
            status_code=409,
            detail=(
                "Cannot launch the native desktop app from inside the containerized BioModStack API. "
                "Launch it on the host using the BioModStack GTK4 launcher or `./start_ui.sh desktop`."
            ),
        )

    try:
        return await asyncio.to_thread(
            launch_desktop_app,
            runtime_mode=runtime_mode,
            url=validated_url,
        )
    except FileNotFoundError as exc:
        detail = str(exc).strip()
        if "./start_ui.sh desktop-build" not in detail:
            detail = (
                f"{detail} — build it with `./start_ui.sh desktop-build`"
                if detail
                else "BioModStack desktop app is not built yet; run `./start_ui.sh desktop-build`"
            )
        raise HTTPException(status_code=409, detail=detail) from exc
    except ServiceManagerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/install-profile")
async def get_install_profile(request: Request):
    _require_local_admin(request)
    return _install_profile_response()


from services.runtime_features import effective_runtime_features as _effective_runtime_features


@router.get("/features")
async def get_install_features(request: Request):
    snapshot = _install_profile_response()
    resolved = snapshot.get("resolved") if isinstance(snapshot, Mapping) else {}
    features = resolved.get("features") if isinstance(resolved, Mapping) else None
    configured = features if isinstance(features, Mapping) else {}
    return {
        "features": _effective_runtime_features(request, configured),
        "configured_features": configured,
        "dev_features": DEV_INSTALL_FEATURES,
    }


@router.get("/stats-toolkit")
async def get_stats_toolkit_status(request: Request = None):  # type: ignore[assignment]
    app_state = getattr(getattr(request, "app", None), "state", None)
    mounted_features = getattr(app_state, "mounted_features", None)
    if isinstance(mounted_features, Mapping) and "stats" in mounted_features:
        stats_enabled = bool(mounted_features["stats"])
    else:
        from biomodstack_runtime_profile import install_feature_enabled
        stats_enabled = install_feature_enabled("stats")
    if not stats_enabled:
        raise HTTPException(status_code=404, detail="Stats Toolkit integration is disabled for this installation")
    # Publish only a same-origin path. The frontend maps this back to the local
    # loopback add-on when it is not running behind the Tailnet origin.
    status = await run_in_threadpool(probe_stats_addon)
    return {**status, "entry_url": "/stats/embed/"}


@router.put("/features")
async def put_install_features(request: Request, payload: InstallFeaturesPayload):
    _require_local_admin(request)
    snapshot = _install_profile_response()
    profile = dict(snapshot.get("profile") or {}) if isinstance(snapshot, Mapping) else {}
    current_features = dict(profile.get("features") or {}) if isinstance(profile.get("features"), Mapping) else {}
    current_features.update(payload.features)
    profile["features"] = current_features
    try:
        saved_profile = save_install_profile(profile)
    except ConfigurationBlocked as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (TypeError, ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    updated = _install_profile_response(saved_profile)
    resolved = updated.get("resolved") if isinstance(updated, Mapping) else {}
    features = resolved.get("features") if isinstance(resolved, Mapping) else None
    configured = features if isinstance(features, Mapping) else {}
    return {
        "features": _effective_runtime_features(request, configured),
        "configured_features": configured,
        "dev_features": DEV_INSTALL_FEATURES,
    }


@router.get("/runtime-ports")
async def get_runtime_ports(request: Request):
    _require_local_admin(request)
    try:
        return runtime_port_settings()
    except ServiceManagerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/runtime-ports")
async def put_runtime_ports(request: Request, payload: RuntimePortsPayload):
    _require_local_admin(request)
    try:
        return save_runtime_port_settings(
            dev_web_host_port=payload.dev_web_host_port,
            prod_web_host_port=payload.prod_web_host_port,
        )
    except ConfigurationBlocked as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ServiceManagerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/install-profile")
async def put_install_profile(request: Request, payload: InstallProfilePayload):
    _require_local_admin(request)
    try:
        saved_profile = save_install_profile(payload.model_dump(exclude_none=True))
    except ConfigurationBlocked as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (TypeError, ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _install_profile_response(saved_profile)


@router.get("/disk-usage", response_model=DiskUsage)
async def get_disk_usage(request: Request):
    """Get disk usage for pipeline directories"""
    _require_local_admin(request)
    work_dir = get_work_dir()
    results_dir = get_results_dir()

    def get_dir_stats(path: Path) -> tuple[str, int]:
        if not path.exists():
            return "0B", 0
        try:
            file_count = sum(1 for _ in path.rglob("*") if _.is_file())
            result = subprocess.run(
                ["du", "-sh", str(path)],
                capture_output=True,
                text=True,
                timeout=60,
            )
            size = result.stdout.split()[0] if result.returncode == 0 else "?"
            return size, file_count
        except Exception:
            return "?", 0

    def _collect() -> DiskUsage:
        work_size, work_files = get_dir_stats(work_dir)
        results_size, results_files = get_dir_stats(results_dir)
        return DiskUsage(
            work_dir_size=work_size,
            work_dir_files=work_files,
            results_size=results_size,
            results_files=results_files,
        )

    return await asyncio.to_thread(_collect)


@router.post("/cleanup-work", response_model=CleanupResult)
async def cleanup_work_directory(request: Request, days: int = 30):
    """
    Clean up Nextflow work directory.

    Args:
        days: Delete files older than this many days. Use 0 for full purge.
    """
    _require_local_admin(request)
    work_dir = get_work_dir()

    def _run_cleanup() -> CleanupResult:
        if not work_dir.exists():
            return CleanupResult(
                success=True,
                message="Work directory does not exist",
                files_before=0,
                files_after=0,
                space_freed="0B",
            )

        files_before = sum(1 for _ in work_dir.rglob("*") if _.is_file())

        try:
            result = subprocess.run(
                ["du", "-sh", str(work_dir)],
                capture_output=True,
                text=True,
                timeout=60,
            )
            size_before = result.stdout.split()[0] if result.returncode == 0 else "?"
        except Exception:
            size_before = "?"

        try:
            if days == 0:
                for item in work_dir.iterdir():
                    if item.is_dir():
                        shutil.rmtree(item)
                    else:
                        item.unlink()
                message = "Full purge completed"
            else:
                subprocess.run(
                    ["find", str(work_dir), "-type", "f", "-mtime", f"+{days}", "-delete"],
                    timeout=300,
                )
                subprocess.run(
                    ["find", str(work_dir), "-type", "d", "-empty", "-delete"],
                    timeout=60,
                )
                message = f"Deleted files older than {days} days"

            files_after = sum(1 for _ in work_dir.rglob("*") if _.is_file())

            try:
                result = subprocess.run(
                    ["du", "-sh", str(work_dir)],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                size_after = result.stdout.split()[0] if result.returncode == 0 else "?"
            except Exception:
                size_after = "?"

            return CleanupResult(
                success=True,
                message=message,
                files_before=files_before,
                files_after=files_after,
                space_freed=f"{size_before} → {size_after}",
            )

        except Exception as exc:
            return CleanupResult(
                success=False,
                message=f"Cleanup failed: {exc}",
                files_before=files_before,
                files_after=files_before,
                space_freed="0B",
            )

    return await asyncio.to_thread(_run_cleanup)


@router.get("/db-info", response_model=DbInfo)
async def get_db_info(request: Request):
    _require_local_admin(request)
    def _read_db_info() -> DbInfo:
        from db_dialect import (
            is_sqlite_url,
            redact_database_url,
            resolve_database_url,
            sqlite_path_from_url,
        )

        active_url = resolve_database_url()
        if not is_sqlite_url(active_url):
            return DbInfo(
                path=redact_database_url(active_url),
                exists=True,
                size_bytes=0,
                journal_mode=None,
                busy_timeout_ms=None,
            )

        db_path = sqlite_path_from_url(active_url) or get_db_path()
        if not db_path.exists():
            return DbInfo(
                path=str(db_path),
                exists=False,
                size_bytes=0,
                journal_mode=None,
                busy_timeout_ms=None,
            )

        journal_mode = None
        busy_timeout = None
        try:
            conn = sqlite3.connect(str(db_path), timeout=5)
            try:
                journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
                busy_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
            finally:
                conn.close()
        except Exception:
            journal_mode = None
            busy_timeout = None

        return DbInfo(
            path=str(db_path),
            exists=True,
            size_bytes=db_path.stat().st_size,
            journal_mode=journal_mode,
            busy_timeout_ms=busy_timeout,
        )

    return await asyncio.to_thread(_read_db_info)
