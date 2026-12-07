"""Pure state & view-model parsing for the lightweight BioModStack launcher.

Zero GTK imports: every transformation here is deterministic and unit-testable
without a display server.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ServiceRow:
    id: str
    name: str
    subtitle: str
    port: str
    state: str  # "ok" | "warn" | "err" | "off"
    log_id: str | None = None


@dataclass(frozen=True)
class CompanionRow:
    id: str
    name: str
    port: str
    state: str  # "ok" | "warn" | "err" | "off"
    url: str | None = None
    log_id: str | None = None
    note: str = ""


@dataclass(frozen=True)
class LogEntry:
    id: str
    label: str
    path: str
    fallback_path: str | None = None


@dataclass(frozen=True)
class ConflictBanner:
    kind: str  # "err" | "warn"
    title: str
    body: str
    code: str
    action_label: str
    log_id: str | None = None


@dataclass(frozen=True)
class LauncherSnapshot:
    runtime_mode: str
    overall_state: str  # "ok" | "warn" | "err" | "off"
    overall_label: str
    endpoint_summary: str
    browser_url: str
    api_url: str
    stats_url: str
    tailnet_label: str
    results_dir: str
    data_root: str
    project_root: str
    dev_auto_deploy_active: bool
    dev_auto_deploy_enabled: bool
    core_services: tuple[ServiceRow, ...] = field(default_factory=tuple)
    companions: tuple[CompanionRow, ...] = field(default_factory=tuple)
    logs: tuple[LogEntry, ...] = field(default_factory=tuple)
    banner: ConflictBanner | None = None


def _component_state(entry: Mapping[str, Any] | None) -> str:
    if not isinstance(entry, Mapping):
        return "off"
    if entry.get("ready") is True:
        return "ok"
    state = str(entry.get("state") or "").lower()
    if state in {"wrong-owner", "failed", "error"}:
        return "err"
    if state in {"unreachable", "degraded", "unknown"}:
        return "warn"
    return "off"


def _format_port(port: object, fallback: str) -> str:
    if isinstance(port, int) and port > 0:
        return f":{port}"
    text = str(port or "").strip()
    return text or fallback


def _first_pid_label(entry: Mapping[str, Any] | None, fallback: str) -> str:
    if not isinstance(entry, Mapping):
        return fallback
    listeners = entry.get("listeners")
    if isinstance(listeners, list) and listeners:
        first = listeners[0]
        if isinstance(first, Mapping) and first.get("pid"):
            return f"{fallback} · pid {first['pid']}"
    return fallback


def _parse_tailnet_label(payload: Mapping[str, Any]) -> str:
    summary = payload.get("tailnet_summary")
    if not isinstance(summary, Mapping) or not summary.get("available"):
        return "Tailnet → Local"
    selected = str(summary.get("selected_environment") or "").lower()
    if selected == "development":
        return "Tailnet → Dev"
    if selected == "production":
        return "Tailnet → Prod"
    return "Tailnet → Unmanaged"


def _parse_logs(payload: Mapping[str, Any]) -> tuple[LogEntry, ...]:
    raw_logs = payload.get("all_logs")
    if not isinstance(raw_logs, list) or not raw_logs:
        raw_logs = payload.get("logs")
    if not isinstance(raw_logs, list):
        return ()
    entries: list[LogEntry] = []
    for item in raw_logs:
        if not isinstance(item, Mapping):
            continue
        log_id = str(item.get("id") or "").strip()
        label = str(item.get("label") or log_id).strip()
        path = str(item.get("path") or "").strip()
        if not log_id or not path:
            continue
        fallback = item.get("fallback_path")
        entries.append(
            LogEntry(
                id=log_id,
                label=label,
                path=path,
                fallback_path=str(fallback) if fallback else None,
            )
        )
    return tuple(entries)


def parse_runtime_snapshot(payload: Mapping[str, Any]) -> LauncherSnapshot:
    """Convert `manage_desktop_services.py status --json` output into UI state."""
    mode = "container" if str(payload.get("runtime_mode") or "") == "container" else "dev"
    components = payload.get("components")
    comp_map = components if isinstance(components, Mapping) else {}
    preflight = payload.get("listener_preflight")
    preflight_map = preflight if isinstance(preflight, Mapping) else {}
    conflicts = preflight_map.get("conflicts")
    conflict_list = [str(item) for item in conflicts] if isinstance(conflicts, list) else []

    api_entry = comp_map.get("api") if isinstance(comp_map.get("api"), Mapping) else {}
    web_entry = comp_map.get("frontend") if isinstance(comp_map.get("frontend"), Mapping) else {}
    adp_entry = comp_map.get("workflow-adapter") if isinstance(comp_map.get("workflow-adapter"), Mapping) else {}
    worker_raw = payload.get("worker_status")
    worker_map = worker_raw if isinstance(worker_raw, Mapping) else {}
    telemetry_active = bool(payload.get("telemetry_active"))

    api_state = _component_state(api_entry)
    web_state = _component_state(web_entry)
    adp_state = _component_state(adp_entry)
    worker_active = bool(worker_map.get("active"))
    worker_state = "ok" if worker_active else ("warn" if api_state == "ok" else "off")
    telemetry_state = "ok" if telemetry_active else ("warn" if api_state == "ok" else "off")

    is_prod = mode == "container"
    adapter_log_id = "prod-workflow-adapter" if is_prod else "dev-workflow-adapter"
    core_services = (
        ServiceRow(
            id="api",
            name="API Container (bms-api)" if is_prod else "API Backend",
            subtitle=_first_pid_label(api_entry, "compose.core-runtime" if is_prod else "biomodstack-api.service"),
            port=_format_port(api_entry.get("port"), ":18000" if is_prod else ":18002"),
            state=api_state,
            log_id="core-runtime" if is_prod else "api",
        ),
        ServiceRow(
            id="worker",
            name="Worker Container (bms-worker)" if is_prod else "Background Worker (M5)",
            subtitle=str(worker_map.get("unit") or ("bms-worker" if is_prod else "biomodstack-worker.service")),
            port="compose" if is_prod else ("active" if worker_active else "inactive"),
            state=worker_state,
            log_id="core-runtime" if is_prod else "worker",
        ),
        ServiceRow(
            id="frontend",
            name="Web Container (bms-web)" if is_prod else "Web Frontend (Vite)",
            subtitle=_first_pid_label(web_entry, "nginx · /bms/" if is_prod else "biomodstack-frontend.service"),
            port=_format_port(web_entry.get("port"), ":18080" if is_prod else ":18082"),
            state=web_state,
            log_id="core-runtime" if is_prod else "frontend",
        ),
        ServiceRow(
            id="workflow-adapter",
            name="Workflow Adapter (Prod)" if is_prod else "Workflow Adapter (Dev)",
            subtitle=_first_pid_label(
                adp_entry,
                "biomodstack-production-workflow-adapter" if is_prod else "biomodstack-development-workflow-adapter",
            ),
            port=_format_port(adp_entry.get("port"), ":18101" if is_prod else ":18001"),
            state=adp_state,
            log_id=adapter_log_id,
        ),
        ServiceRow(
            id="telemetry",
            name="Telemetry Collector",
            subtitle="biomodstack-telemetry.service",
            port="active" if telemetry_active else "stopped",
            state=telemetry_state,
            log_id="telemetry",
        ),
    )

    raw_companions = payload.get("companion_services")
    comp_items = raw_companions if isinstance(raw_companions, Mapping) else {}
    companions: list[CompanionRow] = []
    stats_url = "http://127.0.0.1:18180/stats/"
    for key in ("stats-toolkit", "atomworks-studio", "mobile-publisher", "minknow-host-agent"):
        entry = comp_items.get(key)
        if not isinstance(entry, Mapping):
            continue
        active = bool(entry.get("active"))
        ready = bool(entry.get("ready"))
        state = "ok" if ready else ("warn" if active else "off")
        if key == "minknow-host-agent" and "host-agent" in conflict_list:
            state = "err"
        url = str(entry["url"]) if entry.get("url") else None
        if key == "stats-toolkit" and url:
            stats_url = url
        companions.append(
            CompanionRow(
                id=key,
                name=str(entry.get("label") or key),
                port=str(entry.get("port") or ""),
                state=state,
                url=url,
                log_id=str(entry["log_id"]) if entry.get("log_id") else None,
                note=str(entry.get("unit") or ""),
            )
        )

    banner: ConflictBanner | None = None
    if conflict_list:
        first_conflict = conflict_list[0]
        pf_components = preflight_map.get("components")
        c_entry = pf_components.get(first_conflict) if isinstance(pf_components, Mapping) else None
        c_port = c_entry.get("port") if isinstance(c_entry, Mapping) else "?"
        listeners = c_entry.get("listeners") if isinstance(c_entry, Mapping) else []
        detail_line = ""
        if isinstance(listeners, list) and listeners and isinstance(listeners[0], Mapping):
            detail_line = f"pid={listeners[0].get('pid')} {listeners[0].get('command', '')}".strip()
        banner = ConflictBanner(
            kind="err",
            title=f"Listener Ownership Conflict on port {c_port} ({first_conflict})",
            body="Another process owns a port required by this BioModStack runtime lane.",
            code=detail_line or f"conflicts={', '.join(conflict_list)}",
            action_label="Inspect Log",
            log_id="core-runtime" if is_prod else "api",
        )
    elif api_state == "ok" and not worker_active:
        banner = ConflictBanner(
            kind="warn",
            title="Background Worker Inactive — Queued Jobs Will Not Dispatch",
            body="API is responding, but the M5 background worker is not active. Check worker.log or click Restart.",
            code=f"{worker_map.get('unit') or 'biomodstack-worker.service'}: inactive",
            action_label="Open Worker Log",
            log_id="core-runtime" if is_prod else "worker",
        )

    any_up = any(svc.state == "ok" for svc in core_services)
    runtime_ready = bool(payload.get("runtime_ready"))
    if conflict_list:
        overall_state, overall_label = "err", "Port Conflict"
    elif runtime_ready and worker_active:
        overall_state, overall_label = "ok", "Ready"
    elif any_up:
        overall_state, overall_label = "warn", "Degraded"
    else:
        overall_state, overall_label = "off", "Stopped"

    browser_url = str(payload.get("browser_url") or payload.get("frontend_url") or "")
    api_url = str(payload.get("api_url") or "")
    api_port_str = _format_port(api_entry.get("port"), ":18000" if is_prod else ":18002")
    endpoint_summary = f"{browser_url.rstrip('/')} · API {api_port_str}" if browser_url else f"API {api_port_str}"

    paths = payload.get("paths")
    paths_map = paths if isinstance(paths, Mapping) else {}
    results_dir = str(
        paths_map.get("results_dir" if is_prod else "dev_results_dir")
        or paths_map.get("results_dir")
        or ""
    )
    data_root = str(
        paths_map.get("data_root" if is_prod else "dev_data_root")
        or paths_map.get("data_root")
        or ""
    )
    project_root = str(paths_map.get("project_root") or "")

    dev_sync = payload.get("dev_auto_deploy")
    dev_sync_map = dev_sync if isinstance(dev_sync, Mapping) else {}

    return LauncherSnapshot(
        runtime_mode=mode,
        overall_state=overall_state,
        overall_label=overall_label,
        endpoint_summary=endpoint_summary,
        browser_url=browser_url,
        api_url=api_url,
        stats_url=stats_url,
        tailnet_label=_parse_tailnet_label(payload),
        results_dir=results_dir,
        data_root=data_root,
        project_root=project_root,
        dev_auto_deploy_active=bool(dev_sync_map.get("active")),
        dev_auto_deploy_enabled=bool(dev_sync_map.get("enabled")),
        core_services=core_services,
        companions=tuple(companions),
        logs=_parse_logs(payload),
        banner=banner,
    )


def parse_prerequisite_blocked_snapshot(
    payload: Mapping[str, Any],
    *,
    runtime_mode: str = "dev",
) -> LauncherSnapshot:
    """Render a clean diagnostic banner when `manage_desktop_services.py` exits 3."""
    errors = payload.get("errors")
    first_err = errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], Mapping) else {}
    code = str(first_err.get("code") or "prerequisite_blocked")
    message = str(first_err.get("message") or "Python/frontend prerequisites require repair.")
    mode = "container" if runtime_mode == "container" else "dev"
    return LauncherSnapshot(
        runtime_mode=mode,
        overall_state="err",
        overall_label="Setup Blocked",
        endpoint_summary="Prerequisites require attention",
        browser_url="http://127.0.0.1:18082/" if mode == "dev" else "http://127.0.0.1:18080/bms/",
        api_url="http://127.0.0.1:18002" if mode == "dev" else "http://127.0.0.1:18000",
        stats_url="http://127.0.0.1:18180/stats/",
        tailnet_label="Tailnet → Local",
        results_dir="",
        data_root="",
        project_root="",
        dev_auto_deploy_active=False,
        dev_auto_deploy_enabled=False,
        banner=ConflictBanner(
            kind="err",
            title=f"Runtime Prerequisite Blocked ({code})",
            body=message,
            code="./start_ui.sh python-verify --json",
            action_label="Open API Log",
            log_id="api",
        ),
    )


def filter_log_lines(text: str, *, level: str = "all", query: str = "") -> str:
    """Filter raw log text by severity (`all`, `warn`, `err`) and optional query."""
    lvl = str(level or "all").strip().lower()
    needle = str(query or "").strip().lower()
    out: list[str] = []
    for line in text.splitlines():
        lower = line.lower()
        if lvl == "err":
            if not any(tok in lower for tok in ("error", "traceback", "critical", "fatal", "exception")):
                continue
        elif lvl == "warn":
            if not any(
                tok in lower
                for tok in ("warn", "error", "traceback", "critical", "fatal", "exception")
            ):
                continue
        if needle and needle not in lower:
            continue
        out.append(line)
    return "\n".join(out)


def summarize_tools_status(payload: Mapping[str, Any] | None) -> str:
    """Summarize `biomodstack_tools.py list --json` output into one short line."""
    if not isinstance(payload, Mapping):
        return "Tools status unavailable (click CLI or Open /tools)"
    tools = payload.get("tools")
    if not isinstance(tools, list):
        return "Managed via ./start_ui.sh tools"
    ready = sum(1 for item in tools if isinstance(item, Mapping) and item.get("status") == "ready")
    building = sum(1 for item in tools if isinstance(item, Mapping) and item.get("status") == "building")
    total = len(tools)
    return f"{ready} / {total} ready · {building} building · managed via tools-v1/"

