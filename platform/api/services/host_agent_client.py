from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_HOST_AGENT_TIMEOUT_SECONDS = 2.0
ONT_STATUS_TIMEOUT_SECONDS = 10.0


class HostAgentTimeoutError(TimeoutError):
    def __init__(self, *, url: str, timeout: float, detail: str | None = None) -> None:
        self.url = url
        self.timeout = float(timeout)
        self.detail = detail or f"Host Agent request to {url} timed out after {self.timeout:g}s"
        super().__init__(self.detail)


class HostAgentRequestError(RuntimeError):
    def __init__(self, *, status_code: int, detail: Any, url: str) -> None:
        self.status_code = int(status_code)
        self.detail = detail
        self.url = url
        super().__init__(f"Host Agent request to {url} failed with status {status_code}: {detail!r}")


def host_agent_base_url() -> str | None:
    raw_value = os.getenv("BMS_HOST_AGENT_URL")
    if raw_value is None:
        return None
    normalized = raw_value.strip().rstrip("/")
    return normalized or None


def host_agent_enabled() -> bool:
    return host_agent_base_url() is not None


def host_agent_timeout_seconds() -> float:
    raw_value = os.getenv("BMS_HOST_AGENT_TIMEOUT_SECONDS")
    if raw_value is None:
        return DEFAULT_HOST_AGENT_TIMEOUT_SECONDS
    try:
        value = float(raw_value)
    except (TypeError, ValueError):
        return DEFAULT_HOST_AGENT_TIMEOUT_SECONDS
    return max(0.1, min(value, 30.0))


def _decode_json_response(raw_body: str, *, url: str) -> Any:
    try:
        return json.loads(raw_body or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Host Agent returned invalid JSON for {url}: {raw_body!r}") from exc


def request_host_agent(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    query: dict[str, Any] | None = None,
    timeout: float | None = None,
) -> Any:
    base_url = host_agent_base_url()
    if not base_url:
        raise RuntimeError("BMS_HOST_AGENT_URL is not configured")

    url = f"{base_url}{path}"
    if query:
        encoded = urllib.parse.urlencode({key: value for key, value in query.items() if value is not None})
        if encoded:
            url = f"{url}?{encoded}"

    data = None
    headers: dict[str, str] = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    effective_timeout = timeout if timeout is not None else host_agent_timeout_seconds()
    request = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(request, timeout=effective_timeout) as response:
            raw_body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raw_body = exc.read().decode("utf-8", errors="replace")
        detail: Any = raw_body
        if raw_body:
            try:
                detail = _decode_json_response(raw_body, url=url)
            except RuntimeError:
                detail = raw_body
        raise HostAgentRequestError(status_code=exc.code, detail=detail, url=url) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise HostAgentTimeoutError(url=url, timeout=effective_timeout) from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise HostAgentTimeoutError(url=url, timeout=effective_timeout) from exc
        raise RuntimeError(f"Host Agent request to {url} failed: {exc}") from exc

    return _decode_json_response(raw_body, url=url)


def _request_object(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    query: dict[str, Any] | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    parsed = request_host_agent(method, path, payload, query=query, timeout=timeout)
    if not isinstance(parsed, dict):
        base_url = host_agent_base_url() or "<unconfigured>"
        raise RuntimeError(f"Host Agent returned non-object JSON for {base_url}{path}: {parsed!r}")
    return parsed


def _quote(segment: str) -> str:
    return urllib.parse.quote(str(segment), safe="")


def _ont_status_timeout_seconds() -> float:
    return max(host_agent_timeout_seconds(), ONT_STATUS_TIMEOUT_SECONDS)


def get_ont_status() -> dict[str, Any]:
    return _request_object("GET", "/ont/status", timeout=_ont_status_timeout_seconds())


def get_ont_positions() -> dict[str, Any]:
    return _request_object("GET", "/ont/positions", timeout=_ont_status_timeout_seconds())


def get_ont_position(position: str) -> dict[str, Any]:
    return _request_object("GET", f"/ont/positions/{_quote(position)}", timeout=_ont_status_timeout_seconds())


def refresh_ont_position(position: str) -> dict[str, Any]:
    return _request_object("POST", f"/ont/positions/{_quote(position)}/refresh", {"confirm_refresh": True}, timeout=15.0)


def restart_ont_position(position: str, *, confirm_restart: bool = True, force: bool = False) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/positions/{_quote(position)}/restart",
        {"confirm_restart": bool(confirm_restart), "force": bool(force)},
        timeout=30.0,
    )


def set_ont_position_temperature(position: str, *, temperature: float) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/positions/{_quote(position)}/temperature",
        {"temperature": float(temperature)},
        timeout=15.0,
    )


def set_ont_flow_cell_identity(
    position: str,
    *,
    flow_cell_id: str | None = None,
    product_code: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {}
    if flow_cell_id is not None:
        body["flow_cell_id"] = flow_cell_id
    if product_code is not None:
        body["product_code"] = product_code
    return _request_object("POST", f"/ont/positions/{_quote(position)}/flow-cell-identity", body, timeout=15.0)


def increment_ont_flow_cell_use_count(position: str, *, confirm_increment: bool = True) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/positions/{_quote(position)}/flow-cell-wash",
        {"confirm_increment": bool(confirm_increment)},
        timeout=15.0,
    )


def add_ont_simulated_device(*, device_type: str, name: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"device_type": device_type}
    if name is not None:
        body["name"] = name
    return _request_object("POST", "/ont/simulated-devices", body, timeout=30.0)


def remove_ont_simulated_device(name: str, *, confirm_remove: bool = True) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/simulated-devices/{_quote(name)}/remove",
        {"confirm_remove": bool(confirm_remove)},
        timeout=30.0,
    )


def begin_ont_flow_cell_check(position: str, *, confirm_start: bool = True) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/positions/{_quote(position)}/flow-cell-check",
        {"confirm_start": bool(confirm_start)},
        timeout=30.0,
    )


def list_ont_flow_cell_checks(position: str) -> dict[str, Any]:
    return _request_object("GET", f"/ont/positions/{_quote(position)}/flow-cell-checks", timeout=20.0)


def begin_ont_hardware_check(position: str, *, confirm_start: bool = True) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/positions/{_quote(position)}/hardware-check",
        {"confirm_start": bool(confirm_start)},
        timeout=30.0,
    )


def stop_ont_hardware_check(check_id: str, *, confirm_stop: bool = True) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/hardware-checks/{_quote(check_id)}/stop",
        {"confirm_stop": bool(confirm_stop)},
        timeout=20.0,
    )


def list_ont_hardware_checks(*, position: str | None = None) -> dict[str, Any]:
    query = {"position": position} if position else None
    return _request_object("GET", "/ont/hardware-checks", query=query, timeout=20.0)


def get_ont_hardware_check_report(check_id: str) -> dict[str, Any]:
    return _request_object("GET", f"/ont/hardware-checks/{_quote(check_id)}/report", timeout=30.0)


def get_ont_protocol_options(
    position: str,
    *,
    kit: str | None = None,
    expansion_kits: list[str] | str | None = None,
    protocol_id: str | None = None,
    basecalling_enabled: bool = True,
    run_hours: float | None = None,
) -> dict[str, Any]:
    query: dict[str, Any] = {"basecalling_enabled": "1" if basecalling_enabled else "0"}
    if kit:
        query["kit"] = kit
    if expansion_kits:
        query["expansion_kits"] = ",".join(expansion_kits) if isinstance(expansion_kits, list) else str(expansion_kits)
    if protocol_id:
        query["protocol_id"] = protocol_id
    if run_hours is not None:
        query["run_hours"] = run_hours
    return _request_object("GET", f"/ont/positions/{_quote(position)}/protocol-options", query=query, timeout=30.0)


def validate_ont_reference(*, reference_path: str, bed_path: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"reference_path": reference_path}
    if bed_path:
        body["bed_path"] = bed_path
    return _request_object("POST", "/ont/validate-reference", body, timeout=30.0)


def start_ont_protocol(position: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _request_object("POST", f"/ont/positions/{_quote(position)}/protocol-runs", payload, timeout=60.0)


def observe_ont_run(minknow_run_id: str) -> dict[str, Any]:
    return _request_object("GET", f"/ont/runs/{_quote(minknow_run_id)}", timeout=20.0)


def get_ont_run_live_stats(minknow_run_id: str, *, include_channels: bool = False) -> dict[str, Any]:
    query = {"include_channels": "1"} if include_channels else None
    return _request_object("GET", f"/ont/runs/{_quote(minknow_run_id)}/live", query=query, timeout=30.0)


def pause_ont_run(minknow_run_id: str, *, confirm_pause: bool = True) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/runs/{_quote(minknow_run_id)}/pause",
        {"confirm_pause": bool(confirm_pause)},
        timeout=20.0,
    )


def resume_ont_run(minknow_run_id: str, *, confirm_resume: bool = True) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/runs/{_quote(minknow_run_id)}/resume",
        {"confirm_resume": bool(confirm_resume)},
        timeout=20.0,
    )


def trigger_ont_mux_scan(minknow_run_id: str, *, confirm_mux_scan: bool = True) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/runs/{_quote(minknow_run_id)}/mux-scan",
        {"confirm_mux_scan": bool(confirm_mux_scan)},
        timeout=20.0,
    )


def stop_ont_run(
    minknow_run_id: str,
    *,
    confirm_stop: bool = True,
    data_action: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"confirm_stop": bool(confirm_stop)}
    if data_action:
        body["data_action"] = data_action
    return _request_object("POST", f"/ont/runs/{_quote(minknow_run_id)}/stop", body, timeout=30.0)


def get_ont_run_until(minknow_run_id: str) -> dict[str, Any]:
    return _request_object("GET", f"/ont/runs/{_quote(minknow_run_id)}/run-until", timeout=20.0)


def update_ont_run_until(minknow_run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _request_object("POST", f"/ont/runs/{_quote(minknow_run_id)}/run-until", payload, timeout=20.0)


def get_ont_run_report(minknow_run_id: str, *, report_format: str = "html") -> dict[str, Any]:
    return _request_object(
        "GET",
        f"/ont/runs/{_quote(minknow_run_id)}/report",
        query={"format": report_format},
        timeout=30.0,
    )


def list_ont_position_runs(position: str) -> dict[str, Any]:
    return _request_object("GET", f"/ont/positions/{_quote(position)}/runs", timeout=20.0)


def get_ont_active_run_live_stats(position: str, *, include_channels: bool = False) -> dict[str, Any]:
    query = {"include_channels": "1"} if include_channels else None
    return _request_object("GET", f"/ont/positions/{_quote(position)}/active-run/live", query=query, timeout=30.0)


def run_ont_active_run_action(position: str, action: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/positions/{_quote(position)}/active-run/{_quote(action)}",
        payload,
        timeout=30.0,
    )


def get_ont_active_run_until(position: str) -> dict[str, Any]:
    return _request_object("GET", f"/ont/positions/{_quote(position)}/active-run/run-until", timeout=20.0)


def update_ont_active_run_until(position: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _request_object("POST", f"/ont/positions/{_quote(position)}/active-run/run-until", payload, timeout=20.0)


def list_ont_notifications() -> dict[str, Any]:
    return _request_object("GET", "/ont/notifications", timeout=15.0)


def mark_ont_notifications_read(ids: list[str]) -> dict[str, Any]:
    return _request_object("POST", "/ont/notifications/mark-read", {"ids": list(ids)}, timeout=15.0)


def get_ont_position_output_directories(position: str) -> dict[str, Any]:
    return _request_object("GET", f"/ont/positions/{_quote(position)}/output-directories", timeout=15.0)


def set_ont_position_reads_directory(position: str, *, path: str) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/positions/{_quote(position)}/reads-directory",
        {"path": path},
        timeout=15.0,
    )


def clear_ont_position_history(
    position: str,
    *,
    protocol_ids: list[str] | None = None,
    clear_all: bool = False,
) -> dict[str, Any]:
    body: dict[str, Any] = {"clear_all": bool(clear_all)}
    if protocol_ids is not None:
        body["protocol_ids"] = list(protocol_ids)
    return _request_object("POST", f"/ont/positions/{_quote(position)}/clear-history", body, timeout=20.0)


def send_ont_position_log_note(
    position: str,
    *,
    message: str,
    severity: str = "info",
    identifier: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"message": message, "severity": severity}
    if identifier is not None:
        body["identifier"] = identifier
    return _request_object("POST", f"/ont/positions/{_quote(position)}/log-note", body, timeout=15.0)


def dump_ont_position_state(position: str) -> dict[str, Any]:
    return _request_object("POST", f"/ont/positions/{_quote(position)}/dump-state", {}, timeout=15.0)


def set_ont_position_bias_voltage(position: str, *, bias_voltage: float) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/positions/{_quote(position)}/bias-voltage",
        {"bias_voltage": float(bias_voltage)},
        timeout=15.0,
    )


def set_ont_position_sample_rate(position: str, *, sample_rate: int) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/positions/{_quote(position)}/sample-rate",
        {"sample_rate": int(sample_rate)},
        timeout=15.0,
    )


def reset_ont_position_device_settings(position: str, *, confirm: bool = True) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/positions/{_quote(position)}/reset-settings",
        {"confirm": bool(confirm)},
        timeout=20.0,
    )


def get_ont_position_analysis_state(position: str) -> dict[str, Any]:
    return _request_object("GET", f"/ont/positions/{_quote(position)}/analysis-state", timeout=15.0)


def set_ont_position_analysis_state(position: str, *, enable: bool) -> dict[str, Any]:
    return _request_object(
        "POST",
        f"/ont/positions/{_quote(position)}/analysis-state",
        {"enable": bool(enable)},
        timeout=15.0,
    )


def restart_ont_device_admin_service(*, confirm: bool = True) -> dict[str, Any]:
    return _request_object(
        "POST",
        "/ont/admin/restart-device-admin",
        {"confirm": bool(confirm)},
        timeout=30.0,
    )
