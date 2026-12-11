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
use std::env;
use std::path::{Component, Path, PathBuf};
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

pub(crate) fn resolve_reveal_target(
    raw_path: &str,
    data_root: Option<&str>,
    results_dir: Option<&str>,
    project_root: &Path,
) -> Result<PathBuf, String> {
    let trimmed = raw_path.trim();
    if trimmed.is_empty() {
        return Err("Path is empty".to_string());
    }
    let candidate = PathBuf::from(trimmed);
    if candidate.is_absolute() {
        if !candidate.exists() {
            return Err(format!("Path does not exist: {}", candidate.display()));
        }
        return candidate
            .canonicalize()
            .map_err(|err| format!("Failed to resolve path {}: {err}", candidate.display()));
    }

    let normalized_rel = trimmed.replace('\\', "/");
    let rel_path = Path::new(&normalized_rel);
    for component in rel_path.components() {
        match component {
            Component::Normal(_) | Component::CurDir => {}
            Component::ParentDir | Component::RootDir | Component::Prefix(_) => {
                return Err(format!("Invalid relative path rejected: {trimmed}"));
            }
        }
    }

    let mut bases: Vec<PathBuf> = Vec::new();
    if let Some(root) = data_root.map(str::trim).filter(|s| !s.is_empty()) {
        bases.push(PathBuf::from(root));
    }
    if let Some(res) = results_dir.map(str::trim).filter(|s| !s.is_empty()) {
        let res_path = PathBuf::from(res);
        if let Some(parent) = res_path.parent() {
            if !bases.iter().any(|b| b == parent) {
                bases.push(parent.to_path_buf());
            }
        }
        if !bases.iter().any(|b| b == &res_path) {
            bases.push(res_path);
        }
    }
    if !bases.iter().any(|b| b == project_root) {
        bases.push(project_root.to_path_buf());
    }

    let stripped_bms_results = rel_path.strip_prefix("bms_results").ok();
    for base in &bases {
        let Ok(canonical_base) = base.canonicalize() else {
            continue;
        };
        let mut attempts: Vec<PathBuf> = vec![canonical_base.join(rel_path)];
        if let Some(stripped) = stripped_bms_results {
            if base.file_name().and_then(|n| n.to_str()) == Some("bms_results") {
                attempts.push(canonical_base.join(stripped));
            }
        }
        for attempt in attempts {
            if !attempt.exists() {
                continue;
            }
            let canonical = attempt
                .canonicalize()
                .map_err(|err| format!("Failed to resolve path {}: {err}", attempt.display()))?;
            if !canonical.starts_with(&canonical_base) {
                return Err(format!("Relative path escapes allowed root: {trimmed}"));
            }
            return Ok(canonical);
        }
    }

    Err(format!("Path does not exist: {trimmed}"))
}

#[tauri::command]
pub async fn bms_reveal_path(
    app: AppHandle,
    state: State<'_, AppRuntimeState>,
    path: String,
) -> Result<String, String> {
    let (mut data_root, mut results_dir) = {
        let cache = state.endpoint.lock().unwrap();
        (cache.data_root.clone(), cache.results_dir.clone())
    };
    if !Path::new(path.trim()).is_absolute() && data_root.is_none() && results_dir.is_none() {
        let mode = state.persisted.lock().unwrap().last_runtime_mode.clone();
        if let Ok(summary) = fetch_service_status(&state.project_root, &mode).await {
            update_endpoint_cache(&state, &summary);
            data_root = summary.data_root;
            results_dir = summary.results_dir;
        }
    }
    if data_root.is_none() {
        data_root = env::var("BMS_DATA_DIR")
            .ok()
            .or_else(|| env::var("BMS_DATA_ROOT").ok())
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty());
    }
    let canonical = resolve_reveal_target(
        &path,
        data_root.as_deref(),
        results_dir.as_deref(),
        &state.project_root,
    )?;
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

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn make_temp_dir(prefix: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = env::temp_dir().join(format!("{prefix}-{}-{nanos}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn resolves_bms_data_dir_relative_paths_and_rejects_traversal() {
        let root = make_temp_dir("bms-tauri-reveal");
        let data_root = root.join("data");
        let results_dir = data_root.join("bms_results");
        let job_dir = results_dir.join("job_42");
        let cif = job_dir.join("model_0.cif");
        fs::create_dir_all(&job_dir).unwrap();
        fs::write(&cif, "data_test\n").unwrap();

        let project_root = root.join("repo");
        fs::create_dir_all(&project_root).unwrap();

        let expected_cif = cif.canonicalize().unwrap();
        let expected_dir = job_dir.canonicalize().unwrap();

        // 1. Relative path resolved via data_root
        let resolved = resolve_reveal_target(
            "bms_results/job_42/model_0.cif",
            Some(data_root.to_str().unwrap()),
            None,
            &project_root,
        )
        .unwrap();
        assert_eq!(resolved, expected_cif);

        // 2. Relative path resolved when only results_dir is cached
        let resolved_via_results = resolve_reveal_target(
            "bms_results/job_42",
            None,
            Some(results_dir.to_str().unwrap()),
            &project_root,
        )
        .unwrap();
        assert_eq!(resolved_via_results, expected_dir);

        // 3. Relative path under results_dir without leading bms_results/
        let resolved_short = resolve_reveal_target(
            "job_42/model_0.cif",
            Some(data_root.to_str().unwrap()),
            Some(results_dir.to_str().unwrap()),
            &project_root,
        )
        .unwrap();
        assert_eq!(resolved_short, expected_cif);

        // 4. Absolute path continues to work
        let resolved_abs = resolve_reveal_target(
            cif.to_str().unwrap(),
            Some(data_root.to_str().unwrap()),
            Some(results_dir.to_str().unwrap()),
            &project_root,
        )
        .unwrap();
        assert_eq!(resolved_abs, expected_cif);

        // 5. Parent traversal is rejected
        let err = resolve_reveal_target(
            "../outside.txt",
            Some(data_root.to_str().unwrap()),
            Some(results_dir.to_str().unwrap()),
            &project_root,
        )
        .unwrap_err();
        assert!(err.contains("Invalid relative path rejected"), "unexpected err: {err}");

        // 6. Symlink escaping outside data_root is rejected
        #[cfg(unix)]
        {
            let outside = root.join("secret.txt");
            fs::write(&outside, "secret").unwrap();
            let escape_link = job_dir.join("escape.txt");
            std::os::unix::fs::symlink(&outside, &escape_link).unwrap();
            let esc_err = resolve_reveal_target(
                "bms_results/job_42/escape.txt",
                Some(data_root.to_str().unwrap()),
                None,
                &project_root,
            )
            .unwrap_err();
            assert!(esc_err.contains("escapes allowed root"), "unexpected esc_err: {esc_err}");
        }

        let _ = fs::remove_dir_all(&root);
    }
}
