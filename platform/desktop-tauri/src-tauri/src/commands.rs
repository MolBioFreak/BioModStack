use crate::control_plane::{
    fetch_service_status, fetch_tools_status, run_backup_action, run_service_action,
    run_start_runtime_target, spawn_gtk_control_panel, validate_external_browser_url,
    validate_navigation_url, CommandOutcome, ServiceStatusSummary,
};
use crate::paths::{downloads_dir, logs_dir};
use crate::state::{
    clamp_zoom, normalize_runtime_mode, sanitize_route, AppRuntimeState, RuntimeEndpointCache,
    UiShellContext,
};
use serde::Deserialize;
use serde_json::Value;
use std::path::PathBuf;
use tauri::{AppHandle, Manager, State};
use tauri_plugin_dialog::{DialogExt, FilePath};
use tauri_plugin_notification::NotificationExt;
use tauri_plugin_opener::OpenerExt;

#[derive(Debug, Default, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PickLocalPathsOptions {
    #[serde(default)]
    pub directory: bool,
    #[serde(default)]
    pub multiple: bool,
    pub title: Option<String>,
    pub default_path: Option<String>,
    #[serde(default)]
    pub filters: Vec<PathFilterSpec>,
}

#[derive(Debug, Deserialize)]
pub struct PathFilterSpec {
    pub name: String,
    pub extensions: Vec<String>,
}

pub(crate) fn update_endpoint_cache(state: &AppRuntimeState, summary: &ServiceStatusSummary) {
    let mut cache = state.endpoint.lock().unwrap();
    *cache = RuntimeEndpointCache {
        runtime_mode: summary.runtime_mode.clone(),
        frontend_origin: summary.frontend_origin.clone(),
        router_basename: summary.router_basename.clone(),
        browser_url: summary.browser_url.clone(),
        results_dir: summary.results_dir.clone(),
        data_root: summary.data_root.clone(),
    };
}

#[tauri::command]
pub fn bms_get_shell_context(
    app: AppHandle,
    state: State<'_, AppRuntimeState>,
) -> UiShellContext {
    let current_url = app
        .get_webview_window("main")
        .and_then(|win| win.url().ok())
        .map(|u| u.to_string());
    state.shell_context(current_url)
}

#[tauri::command]
pub async fn bms_service_status(
    state: State<'_, AppRuntimeState>,
    runtime_mode: Option<String>,
) -> Result<ServiceStatusSummary, String> {
    let mode = runtime_mode
        .as_deref()
        .and_then(normalize_runtime_mode)
        .map(ToString::to_string)
        .unwrap_or_else(|| state.persisted.lock().unwrap().last_runtime_mode.clone());
    let summary = fetch_service_status(&state.project_root, &mode).await?;
    update_endpoint_cache(&state, &summary);
    Ok(summary)
}

#[tauri::command]
pub async fn bms_service_action(
    state: State<'_, AppRuntimeState>,
    action: String,
    runtime_mode: Option<String>,
) -> Result<CommandOutcome, String> {
    let mode = runtime_mode
        .as_deref()
        .and_then(normalize_runtime_mode)
        .map(ToString::to_string)
        .unwrap_or_else(|| state.persisted.lock().unwrap().last_runtime_mode.clone());
    let outcome = run_service_action(&state.project_root, &action, &mode).await?;
    if let Ok(summary) = fetch_service_status(&state.project_root, &mode).await {
        update_endpoint_cache(&state, &summary);
    }
    Ok(outcome)
}

#[tauri::command]
pub async fn bms_start_runtime_target(
    state: State<'_, AppRuntimeState>,
    target: String,
) -> Result<CommandOutcome, String> {
    run_start_runtime_target(&state.project_root, &target).await
}

#[tauri::command]
pub async fn bms_switch_runtime(
    app: AppHandle,
    state: State<'_, AppRuntimeState>,
    runtime_mode: String,
) -> Result<UiShellContext, String> {
    let mode = normalize_runtime_mode(&runtime_mode)
        .ok_or_else(|| format!("Unsupported runtime mode: {runtime_mode}"))?;

    let mut summary = fetch_service_status(&state.project_root, mode)
        .await
        .unwrap_or_else(|_| {
            let fallback = RuntimeEndpointCache::for_mode(mode);
            ServiceStatusSummary {
                runtime_mode: fallback.runtime_mode,
                overall_state: "stopped".to_string(),
                browser_url: fallback.browser_url,
                frontend_origin: fallback.frontend_origin,
                router_basename: fallback.router_basename,
                api_url: String::new(),
                api_reachable: false,
                frontend_reachable: false,
                results_dir: None,
                data_root: None,
                raw: Value::Null,
            }
        });

    if !summary.frontend_reachable {
        let start_res = run_service_action(&state.project_root, "start", mode).await?;
        if !start_res.ok {
            return Err(format!("Failed to start {mode} runtime: {}", start_res.message));
        }
        if let Ok(refreshed) = fetch_service_status(&state.project_root, mode).await {
            summary = refreshed;
        }
    }

    update_endpoint_cache(&state, &summary);
    {
        let mut persisted = state.persisted.lock().unwrap();
        if persisted.last_runtime_mode != mode {
            persisted.last_route = None;
        }
        persisted.last_runtime_mode = mode.to_string();
    }
    let _ = state.save_persisted();
    crate::sync_window_branding(&app, mode);

    let target_url = validate_navigation_url(&summary.browser_url)?;
    if let Some(win) = app.get_webview_window("main") {
        win.navigate(target_url.clone())
            .map_err(|err| format!("Failed to navigate window to {target_url}: {err}"))?;
        let zoom = state.persisted.lock().unwrap().zoom_factor;
        let _ = win.set_zoom(zoom);
    }

    Ok(state.shell_context(Some(target_url.to_string())))
}

#[tauri::command]
pub async fn bms_tools_status(state: State<'_, AppRuntimeState>) -> Result<Value, String> {
    fetch_tools_status(&state.project_root).await
}

#[tauri::command]
pub async fn bms_run_backup(
    state: State<'_, AppRuntimeState>,
    action: String,
) -> Result<CommandOutcome, String> {
    run_backup_action(&state.project_root, &action).await
}

#[tauri::command]
pub fn bms_open_control_panel(
    state: State<'_, AppRuntimeState>,
    runtime_mode: Option<String>,
) -> Result<(), String> {
    let mode = runtime_mode
        .as_deref()
        .and_then(normalize_runtime_mode)
        .map(ToString::to_string)
        .unwrap_or_else(|| state.persisted.lock().unwrap().last_runtime_mode.clone());
    spawn_gtk_control_panel(&state.project_root, Some(&mode))
}

#[tauri::command]
pub fn bms_open_in_browser(
    app: AppHandle,
    state: State<'_, AppRuntimeState>,
    url: Option<String>,
) -> Result<String, String> {
    let candidate = url
        .filter(|u| !u.trim().is_empty())
        .unwrap_or_else(|| state.endpoint.lock().unwrap().browser_url.clone());
    let validated = validate_external_browser_url(&candidate)?;
    app.opener()
        .open_url(validated.as_str(), None::<&str>)
        .map_err(|err| format!("Failed to open browser URL: {err}"))?;
    Ok(validated.to_string())
}

#[tauri::command]
pub fn bms_open_logs_dir(app: AppHandle) -> Result<String, String> {
    let dir = logs_dir();
    if !dir.exists() {
        std::fs::create_dir_all(&dir)
            .map_err(|err| format!("Failed to create logs dir {}: {err}", dir.display()))?;
    }
    let path_str = dir.to_string_lossy().to_string();
    app.opener()
        .open_path(&path_str, None::<&str>)
        .map_err(|err| format!("Failed to open logs dir: {err}"))?;
    Ok(path_str)
}

#[tauri::command]
pub fn bms_open_downloads_dir(app: AppHandle) -> Result<String, String> {
    let dir = downloads_dir();
    if !dir.exists() {
        std::fs::create_dir_all(&dir)
            .map_err(|err| format!("Failed to create downloads dir {}: {err}", dir.display()))?;
    }
    let path_str = dir.to_string_lossy().to_string();
    app.opener()
        .open_path(&path_str, None::<&str>)
        .map_err(|err| format!("Failed to open downloads dir: {err}"))?;
    Ok(path_str)
}

#[tauri::command]
pub async fn bms_open_results_dir(
    app: AppHandle,
    state: State<'_, AppRuntimeState>,
) -> Result<String, String> {
    let mut results = state.endpoint.lock().unwrap().results_dir.clone();
    if results.is_none() {
        let mode = state.persisted.lock().unwrap().last_runtime_mode.clone();
        if let Ok(summary) = fetch_service_status(&state.project_root, &mode).await {
            update_endpoint_cache(&state, &summary);
            results = summary.results_dir;
        }
    }
    let dir = results
        .map(PathBuf::from)
        .unwrap_or_else(|| state.project_root.join("results"));
    if !dir.exists() {
        return Err(format!("Results directory does not exist yet: {}", dir.display()));
    }
    let path_str = dir.to_string_lossy().to_string();
    app.opener()
        .open_path(&path_str, None::<&str>)
        .map_err(|err| format!("Failed to open results dir: {err}"))?;
    Ok(path_str)
}

#[tauri::command]
pub fn bms_reveal_path(app: AppHandle, path: String) -> Result<String, String> {
    let target = PathBuf::from(path.trim());
    if !target.exists() {
        return Err(format!("Path does not exist: {}", target.display()));
    }
    let canonical = target
        .canonicalize()
        .map_err(|err| format!("Failed to resolve path {}: {err}", target.display()))?;
    if canonical.is_dir() {
        app.opener()
            .open_path(canonical.to_string_lossy().as_ref(), None::<&str>)
            .map_err(|err| format!("Failed to open directory: {err}"))?;
    } else {
        app.opener()
            .reveal_item_in_dir(&canonical)
            .map_err(|err| format!("Failed to reveal item: {err}"))?;
    }
    Ok(canonical.to_string_lossy().to_string())
}

fn file_path_to_string(fp: FilePath) -> Option<String> {
    fp.into_path().ok().map(|p| p.to_string_lossy().to_string())
}

#[tauri::command]
pub async fn bms_pick_local_paths(
    app: AppHandle,
    options: Option<PickLocalPathsOptions>,
) -> Result<Vec<String>, String> {
    let opts = options.unwrap_or_default();
    let mut builder = app.dialog().file();
    if let Some(title) = opts.title.as_deref().filter(|t| !t.trim().is_empty()) {
        builder = builder.set_title(title);
    }
    if let Some(dir) = opts.default_path.as_deref().filter(|d| !d.trim().is_empty()) {
        let p = PathBuf::from(dir);
        if p.is_dir() {
            builder = builder.set_directory(p);
        }
    }
    for filter in &opts.filters {
        let exts: Vec<&str> = filter.extensions.iter().map(String::as_str).collect();
        if !exts.is_empty() {
            builder = builder.add_filter(&filter.name, &exts);
        }
    }

    let (tx, rx) = tokio::sync::oneshot::channel::<Vec<String>>();
    match (opts.directory, opts.multiple) {
        (true, true) => {
            builder.pick_folders(move |selected| {
                let paths = selected
                    .unwrap_or_default()
                    .into_iter()
                    .filter_map(file_path_to_string)
                    .collect();
                let _ = tx.send(paths);
            });
        }
        (true, false) => {
            builder.pick_folder(move |selected| {
                let paths = selected.and_then(file_path_to_string).into_iter().collect();
                let _ = tx.send(paths);
            });
        }
        (false, true) => {
            builder.pick_files(move |selected| {
                let paths = selected
                    .unwrap_or_default()
                    .into_iter()
                    .filter_map(file_path_to_string)
                    .collect();
                let _ = tx.send(paths);
            });
        }
        (false, false) => {
            builder.pick_file(move |selected| {
                let paths = selected.and_then(file_path_to_string).into_iter().collect();
                let _ = tx.send(paths);
            });
        }
    }

    rx.await
        .map_err(|_| "File picker dialog closed unexpectedly".to_string())
}

#[tauri::command]
pub fn bms_notify(app: AppHandle, title: String, body: String) -> Result<(), String> {
    app.notification()
        .builder()
        .title(title)
        .body(body)
        .show()
        .map_err(|err| format!("Failed to display desktop notification: {err}"))
}

#[tauri::command]
pub fn bms_set_zoom(
    app: AppHandle,
    state: State<'_, AppRuntimeState>,
    factor: f64,
) -> Result<f64, String> {
    let clamped = clamp_zoom(factor);
    if let Some(win) = app.get_webview_window("main") {
        win.set_zoom(clamped)
            .map_err(|err| format!("Failed to set zoom factor: {err}"))?;
    }
    {
        let mut persisted = state.persisted.lock().unwrap();
        persisted.zoom_factor = clamped;
    }
    let _ = state.save_persisted();
    Ok(clamped)
}

#[tauri::command]
pub fn bms_get_zoom(state: State<'_, AppRuntimeState>) -> f64 {
    state.persisted.lock().unwrap().zoom_factor
}

#[tauri::command]
pub fn bms_record_route(
    state: State<'_, AppRuntimeState>,
    route: String,
) -> Result<Option<String>, String> {
    let sanitized =
        sanitize_route(&route).ok_or_else(|| format!("Invalid relative route rejected: {route}"))?;
    let changed = {
        let mut persisted = state.persisted.lock().unwrap();
        if persisted.last_route.as_deref() == Some(sanitized.as_str()) {
            false
        } else {
            persisted.last_route = Some(sanitized.clone());
            true
        }
    };
    if changed {
        state.save_persisted()?;
    }
    Ok(Some(sanitized))
}
