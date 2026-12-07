use crate::paths::{resolve_python_executable, resolve_system_python_executable};
use crate::state::{normalize_runtime_mode, RuntimeEndpointCache};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::path::Path;
use std::process::Stdio;
use std::time::Duration;
use tokio::process::Command;
use url::Url;

const ALLOWED_SERVICE_ACTIONS: &[&str] = &["start", "stop", "restart", "restart-api", "start-api", "stop-api"];
const ALLOWED_START_TARGETS: &[&str] = &["dev", "prod", "both"];
const ALLOWED_BACKUP_ACTIONS: &[&str] = &["backup", "verify"];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ServiceStatusSummary {
    pub runtime_mode: String,
    pub overall_state: String,
    pub browser_url: String,
    pub frontend_origin: String,
    pub router_basename: String,
    pub api_url: String,
    pub api_reachable: bool,
    pub frontend_reachable: bool,
    pub results_dir: Option<String>,
    pub data_root: Option<String>,
    pub raw: Value,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CommandOutcome {
    pub ok: bool,
    pub exit_code: i32,
    pub message: String,
    pub stdout: String,
    pub stderr: String,
}

pub fn validate_service_action(action: &str) -> Result<&'static str, String> {
    let lower = action.trim().to_ascii_lowercase();
    ALLOWED_SERVICE_ACTIONS
        .iter()
        .copied()
        .find(|allowed| *allowed == lower)
        .ok_or_else(|| format!("Unsupported service action: {action}"))
}

pub fn validate_start_target(target: &str) -> Result<&'static str, String> {
    let lower = target.trim().to_ascii_lowercase();
    ALLOWED_START_TARGETS
        .iter()
        .copied()
        .find(|allowed| *allowed == lower)
        .ok_or_else(|| format!("Unsupported runtime target: {target}"))
}

pub fn validate_backup_action(action: &str) -> Result<&'static str, String> {
    let lower = action.trim().to_ascii_lowercase();
    ALLOWED_BACKUP_ACTIONS
        .iter()
        .copied()
        .find(|allowed| *allowed == lower)
        .ok_or_else(|| format!("Unsupported backup action: {action}"))
}

pub fn is_loopback_host(host: &str) -> bool {
    matches!(
        host.to_ascii_lowercase().as_str(),
        "127.0.0.1" | "localhost" | "[::1]" | "::1"
    )
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum NewWindowDecision {
    /// Requested URL shares the exact loopback origin of the active BMS frontend; navigate main window.
    NavigateMain,
    /// Requested URL is external http(s) or a different loopback origin/port; open in system browser.
    OpenExternalBrowser,
    /// Unsafe or unsupported URL scheme; deny silently.
    Deny,
}

/// Decide how `WebviewWindowBuilder::on_new_window` should handle a popup / `target="_blank"` URL.
pub fn classify_new_window_url(url: &Url, active_frontend_origin: &str) -> NewWindowDecision {
    if !matches!(url.scheme(), "http" | "https") {
        return NewWindowDecision::Deny;
    }
    let host = url.host_str().unwrap_or_default();
    if is_loopback_host(host) {
        if let Ok(active) = Url::parse(active_frontend_origin.trim()) {
            if matches!(active.scheme(), "http" | "https") && url.origin() == active.origin() {
                return NewWindowDecision::NavigateMain;
            }
        }
    }
    NewWindowDecision::OpenExternalBrowser
}

/// Only allow navigation to exact loopback HTTP/HTTPS origins (or tauri:// internal recovery page).
pub fn validate_navigation_url(raw: &str) -> Result<Url, String> {
    let parsed = Url::parse(raw.trim()).map_err(|err| format!("Invalid URL '{raw}': {err}"))?;
    match parsed.scheme() {
        "http" | "https" => {
            let host = parsed.host_str().unwrap_or_default().to_ascii_lowercase();
            if !is_loopback_host(&host) {
                return Err(format!(
                    "Refused navigation to non-loopback host '{host}'; BioModStack Desktop only hosts loopback origins"
                ));
            }
            Ok(parsed)
        }
        "tauri" => Ok(parsed),
        other => Err(format!("Unsupported URL scheme '{other}'")),
    }
}

pub fn validate_external_browser_url(raw: &str) -> Result<Url, String> {
    let parsed = Url::parse(raw.trim()).map_err(|err| format!("Invalid browser URL '{raw}': {err}"))?;
    match parsed.scheme() {
        "http" | "https" => Ok(parsed),
        other => Err(format!("Unsupported browser URL scheme '{other}'")),
    }
}

pub fn build_manager_args(action: &str, runtime_mode: &str, json: bool) -> Result<Vec<String>, String> {
    let mode = normalize_runtime_mode(runtime_mode)
        .ok_or_else(|| format!("Unsupported runtime mode: {runtime_mode}"))?;
    let mut args = vec![action.to_string(), "--runtime".to_string(), mode.to_string()];
    if json {
        args.push("--json".to_string());
    }
    Ok(args)
}

async fn run_python_script(
    project_root: &Path,
    script_rel: &str,
    args: &[String],
    timeout_secs: u64,
) -> Result<CommandOutcome, String> {
    let script = project_root.join(script_rel);
    if !script.is_file() {
        return Err(format!("Control script missing: {}", script.display()));
    }
    let python = resolve_python_executable(project_root);
    let mut cmd = Command::new(&python);
    cmd.arg("-B")
        .arg(&script)
        .args(args)
        .current_dir(project_root)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    let output = tokio::time::timeout(Duration::from_secs(timeout_secs), cmd.output())
        .await
        .map_err(|_| format!("Timed out running {script_rel} after {timeout_secs}s"))?
        .map_err(|err| format!("Failed to spawn {}: {err}", python.display()))?;

    let exit_code = output.status.code().unwrap_or(-1);
    let stdout = String::from_utf8_lossy(&output.stdout).trim().to_string();
    let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
    let primary = if output.status.success() { &stdout } else { &stderr };
    let message = primary
        .lines()
        .next()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or(if output.status.success() { "ok" } else { "command failed" })
        .to_string();

    Ok(CommandOutcome {
        ok: output.status.success(),
        exit_code,
        message,
        stdout,
        stderr,
    })
}

pub async fn fetch_service_status(
    project_root: &Path,
    runtime_mode: &str,
) -> Result<ServiceStatusSummary, String> {
    let mode = normalize_runtime_mode(runtime_mode)
        .ok_or_else(|| format!("Unsupported runtime mode: {runtime_mode}"))?;
    let args = build_manager_args("status", mode, true)?;
    let outcome = run_python_script(project_root, "scripts/manage_desktop_services.py", &args, 20).await?;
    let raw: Value = serde_json::from_str(&outcome.stdout)
        .map_err(|err| format!("Invalid JSON from manage_desktop_services.py status: {err} ({})", outcome.stderr))?;
    Ok(parse_service_status(mode, raw))
}

pub fn parse_service_status(requested_mode: &str, raw: Value) -> ServiceStatusSummary {
    let fallback = RuntimeEndpointCache::for_mode(requested_mode);
    let runtime_mode = raw
        .get("runtime_mode")
        .and_then(Value::as_str)
        .and_then(normalize_runtime_mode)
        .unwrap_or(requested_mode)
        .to_string();
    let browser_url = raw
        .get("browser_url")
        .or_else(|| raw.get("frontend_url"))
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty())
        .map(ToString::to_string)
        .unwrap_or(fallback.browser_url);
    let frontend_origin = raw
        .get("frontend_origin")
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty())
        .map(ToString::to_string)
        .unwrap_or(fallback.frontend_origin);
    let router_basename = raw
        .get("router_basename")
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty())
        .map(ToString::to_string)
        .unwrap_or(fallback.router_basename);
    let api_url = raw
        .get("api_url")
        .and_then(Value::as_str)
        .unwrap_or("http://127.0.0.1:18002")
        .to_string();

    let health = raw.get("health").unwrap_or(&Value::Null);
    let api_reachable = health
        .get("api_ready")
        .or_else(|| health.get("api_reachable"))
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let frontend_reachable = health
        .get("frontend_ready")
        .or_else(|| health.get("frontend_reachable"))
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let overall_state = if api_reachable && frontend_reachable {
        "ok".to_string()
    } else if raw.get("status").and_then(Value::as_str) == Some("blocked") {
        "blocked".to_string()
    } else if api_reachable || frontend_reachable {
        "degraded".to_string()
    } else {
        "stopped".to_string()
    };

    let results_dir = raw
        .get("paths")
        .and_then(|p| p.get("results_dir"))
        .or_else(|| raw.get("results_dir"))
        .and_then(Value::as_str)
        .map(ToString::to_string);
    let data_root = raw
        .get("paths")
        .and_then(|p| p.get("data_root"))
        .or_else(|| raw.get("data_root"))
        .and_then(Value::as_str)
        .map(ToString::to_string);

    ServiceStatusSummary {
        runtime_mode,
        overall_state,
        browser_url,
        frontend_origin,
        router_basename,
        api_url,
        api_reachable,
        frontend_reachable,
        results_dir,
        data_root,
        raw,
    }
}

pub async fn run_service_action(
    project_root: &Path,
    action: &str,
    runtime_mode: &str,
) -> Result<CommandOutcome, String> {
    let valid_action = validate_service_action(action)?;
    let args = build_manager_args(valid_action, runtime_mode, false)?;
    let timeout = if matches!(valid_action, "start" | "restart" | "restart-api") {
        190
    } else {
        45
    };
    run_python_script(project_root, "scripts/manage_desktop_services.py", &args, timeout).await
}

pub async fn run_start_runtime_target(project_root: &Path, target: &str) -> Result<CommandOutcome, String> {
    let valid_target = validate_start_target(target)?;
    let args = vec![
        "start-target".to_string(),
        "--target".to_string(),
        valid_target.to_string(),
    ];
    run_python_script(project_root, "scripts/manage_desktop_services.py", &args, 190).await
}

pub async fn fetch_tools_status(project_root: &Path) -> Result<Value, String> {
    let args = vec!["list".to_string(), "--json".to_string()];
    let outcome = run_python_script(project_root, "biomodstack_tools.py", &args, 15).await?;
    if !outcome.ok {
        return Err(format!("biomodstack_tools.py failed: {}", outcome.message));
    }
    serde_json::from_str(&outcome.stdout)
        .map_err(|err| format!("Invalid JSON from biomodstack_tools.py: {err}"))
}

pub async fn run_backup_action(project_root: &Path, action: &str) -> Result<CommandOutcome, String> {
    let valid = validate_backup_action(action)?;
    let args = vec![valid.to_string()];
    run_python_script(project_root, "scripts/bms_backup.py", &args, 180).await
}

pub fn spawn_gtk_control_panel(project_root: &Path, runtime_mode: Option<&str>) -> Result<(), String> {
    let script = project_root.join("scripts/launch_biomodstack_ui.py");
    if !script.is_file() {
        return Err(format!("Launcher script missing: {}", script.display()));
    }
    let sys_py = resolve_system_python_executable();
    let mut cmd = std::process::Command::new(&sys_py);
    cmd.arg("-B")
        .arg(&script)
        .arg("--panel")
        .current_dir(project_root)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    if let Some(mode) = runtime_mode.and_then(normalize_runtime_mode) {
        cmd.arg("--runtime").arg(mode);
    }
    cmd.spawn()
        .map(|_| ())
        .map_err(|err| format!("Failed to launch GTK4 control panel: {err}"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn rejects_invalid_actions_and_targets() {
        assert_eq!(validate_service_action("restart-api").unwrap(), "restart-api");
        assert!(validate_service_action("shell;whoami").is_err());
        assert_eq!(validate_start_target("both").unwrap(), "both");
        assert!(validate_start_target("all").is_err());
        assert_eq!(validate_backup_action("verify").unwrap(), "verify");
        assert!(validate_backup_action("restore").is_err());
    }

    #[test]
    fn enforces_loopback_only_navigation_urls() {
        // Allowed loopback HTTP/HTTPS origins and internal tauri:// fallback
        assert!(validate_navigation_url("http://127.0.0.1:18082/").is_ok());
        assert!(validate_navigation_url("http://localhost:18080/bms/").is_ok());
        assert!(validate_navigation_url("http://LOCALHOST:18080/bms/").is_ok());
        assert!(validate_navigation_url("https://127.0.0.1:18443/").is_ok());
        assert!(validate_navigation_url("http://[::1]:18082/").is_ok());
        assert!(validate_navigation_url("tauri://localhost/index.html").is_ok());

        // Rejected remote hosts, spoofing patterns, non-loopback IPs, and unsafe schemes
        assert!(validate_navigation_url("http://evil.example.com/").is_err());
        assert!(validate_navigation_url("https://evil.example.com/bms/").is_err());
        assert!(validate_navigation_url("http://127.0.0.1.evil.example.com/").is_err());
        assert!(validate_navigation_url("http://localhost.evil.example.com/").is_err());
        assert!(validate_navigation_url("http://127.0.0.1@evil.example.com/").is_err());
        assert!(validate_navigation_url("http://0.0.0.0:18082/").is_err());
        assert!(validate_navigation_url("http://192.168.1.50:18082/").is_err());
        assert!(validate_navigation_url("http://10.0.0.1:18082/").is_err());
        assert!(validate_navigation_url("file:///etc/passwd").is_err());
        assert!(validate_navigation_url("javascript:alert(1)").is_err());
        assert!(validate_navigation_url("data:text/html,<script>alert(1)</script>").is_err());
        assert!(validate_navigation_url("ftp://127.0.0.1/").is_err());
        assert!(validate_navigation_url("").is_err());
        assert!(validate_navigation_url("not a url").is_err());
    }

    #[test]
    fn validates_external_browser_url_schemes() {
        assert!(validate_external_browser_url("http://127.0.0.1:18082/").is_ok());
        assert!(validate_external_browser_url("https://example.org/docs").is_ok());
        assert!(validate_external_browser_url("file:///etc/passwd").is_err());
        assert!(validate_external_browser_url("javascript:alert(1)").is_err());
        assert!(validate_external_browser_url("tauri://localhost/index.html").is_err());
    }

    #[test]
    fn parses_canonical_runtime_descriptor_json() {
        let raw = json!({
            "runtime_mode": "container",
            "browser_url": "http://127.0.0.1:18080/bms/",
            "frontend_origin": "http://127.0.0.1:18080",
            "router_basename": "/bms",
            "api_url": "http://127.0.0.1:18080/api",
            "health": {
                "api_ready": true,
                "frontend_ready": true
            },
            "paths": {
                "results_dir": "/tmp/bms-results",
                "data_root": "/tmp/bms-data"
            }
        });
        let parsed = parse_service_status("container", raw);
        assert_eq!(parsed.runtime_mode, "container");
        assert_eq!(parsed.overall_state, "ok");
        assert_eq!(parsed.browser_url, "http://127.0.0.1:18080/bms/");
        assert_eq!(parsed.router_basename, "/bms");
        assert!(parsed.api_reachable && parsed.frontend_reachable);
        assert_eq!(parsed.results_dir.as_deref(), Some("/tmp/bms-results"));
    }

    #[test]
    fn builds_expected_manager_cli_argv() {
        let args = build_manager_args("status", "dev", true).unwrap();
        assert_eq!(args, vec!["status", "--runtime", "dev", "--json"]);
        let args_prod = build_manager_args("restart", "prod", false).unwrap();
        assert_eq!(args_prod, vec!["restart", "--runtime", "container"]);
    }

    #[test]
    fn classifies_new_window_urls_by_origin_and_scheme() {
        let active_dev = "http://127.0.0.1:18082";
        let active_prod = "http://localhost:18080";

        // Same loopback origin -> navigate main window
        assert_eq!(
            classify_new_window_url(&Url::parse("http://127.0.0.1:18082/jobs/42?tab=qc").unwrap(), active_dev),
            NewWindowDecision::NavigateMain
        );
        assert_eq!(
            classify_new_window_url(&Url::parse("http://localhost:18080/bms/tools").unwrap(), active_prod),
            NewWindowDecision::NavigateMain
        );

        // Loopback on a different port/origin (e.g. Stats UI, API docs) -> external browser
        assert_eq!(
            classify_new_window_url(&Url::parse("http://127.0.0.1:8050/stats").unwrap(), active_dev),
            NewWindowDecision::OpenExternalBrowser
        );
        assert_eq!(
            classify_new_window_url(&Url::parse("http://127.0.0.1:18002/docs").unwrap(), active_dev),
            NewWindowDecision::OpenExternalBrowser
        );
        assert_eq!(
            classify_new_window_url(&Url::parse("http://localhost:18082/jobs").unwrap(), active_dev),
            NewWindowDecision::OpenExternalBrowser
        );

        // External http/https -> external browser
        assert_eq!(
            classify_new_window_url(&Url::parse("https://github.com/biomodstack").unwrap(), active_dev),
            NewWindowDecision::OpenExternalBrowser
        );
        assert_eq!(
            classify_new_window_url(&Url::parse("http://example.org/docs").unwrap(), active_dev),
            NewWindowDecision::OpenExternalBrowser
        );

        // Non-http(s) schemes -> deny silently
        assert_eq!(
            classify_new_window_url(&Url::parse("file:///etc/passwd").unwrap(), active_dev),
            NewWindowDecision::Deny
        );
        assert_eq!(
            classify_new_window_url(&Url::parse("javascript:alert(1)").unwrap(), active_dev),
            NewWindowDecision::Deny
        );
        assert_eq!(
            classify_new_window_url(&Url::parse("about:blank").unwrap(), active_dev),
            NewWindowDecision::Deny
        );
        assert_eq!(
            classify_new_window_url(&Url::parse("tauri://localhost/index.html").unwrap(), active_dev),
            NewWindowDecision::Deny
        );
    }
}
