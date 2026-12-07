#![cfg(desktop)]

use crate::commands::update_endpoint_cache;
use crate::control_plane::{
    fetch_service_status, run_service_action, spawn_gtk_control_panel,
    validate_external_browser_url, validate_navigation_url,
};
use crate::paths::{downloads_dir, logs_dir};
use crate::state::{
    branding_label_for_mode, clamp_zoom, AppRuntimeState, RuntimeEndpointCache,
    DEFAULT_ZOOM_FACTOR,
};
use tauri::image::Image;
use tauri::menu::{CheckMenuItemBuilder, MenuBuilder, MenuEvent, MenuItemBuilder, SubmenuBuilder};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{App, AppHandle, Manager, WebviewWindow};
use tauri_plugin_opener::OpenerExt;

pub fn setup_menus_and_tray(app: &App) -> tauri::Result<()> {
    let (hide_to_tray, runtime_mode) = {
        let state = app.state::<AppRuntimeState>();
        let persisted = state.persisted.lock().unwrap();
        (persisted.hide_to_tray, persisted.last_runtime_mode.clone())
    };

    // Application menu bar
    let file_menu = SubmenuBuilder::new(app, "File")
        .item(&MenuItemBuilder::with_id("open_control_panel", "Open Control Panel (GTK4)").build(app)?)
        .item(&MenuItemBuilder::with_id("open_in_browser", "Open in Web Browser").build(app)?)
        .separator()
        .item(&MenuItemBuilder::with_id("open_downloads", "Open Downloads Folder").build(app)?)
        .item(&MenuItemBuilder::with_id("open_results", "Open Results Folder").build(app)?)
        .item(&MenuItemBuilder::with_id("open_logs", "Open Logs Folder").build(app)?)
        .separator()
        .item(
            &CheckMenuItemBuilder::with_id("toggle_hide_to_tray", "Hide to Tray on Close")
                .checked(hide_to_tray)
                .build(app)?,
        )
        .item(&MenuItemBuilder::with_id("quit", "Quit BioModStack").accelerator("CmdOrCtrl+Q").build(app)?)
        .build()?;

    let runtime_menu = SubmenuBuilder::new(app, "Runtime")
        .item(&MenuItemBuilder::with_id("switch_dev", "Switch to Development Lane").build(app)?)
        .item(&MenuItemBuilder::with_id("switch_container", "Switch to Production (Container) Lane").build(app)?)
        .separator()
        .item(&MenuItemBuilder::with_id("svc_start", "Start Services").build(app)?)
        .item(&MenuItemBuilder::with_id("svc_restart", "Restart Services").build(app)?)
        .item(&MenuItemBuilder::with_id("svc_restart_api", "Restart API Only").build(app)?)
        .item(&MenuItemBuilder::with_id("svc_stop", "Stop Services").build(app)?)
        .build()?;

    let view_menu = SubmenuBuilder::new(app, "View")
        .item(&MenuItemBuilder::with_id("nav_back", "Back").accelerator("Alt+Left").build(app)?)
        .item(&MenuItemBuilder::with_id("nav_forward", "Forward").accelerator("Alt+Right").build(app)?)
        .item(&MenuItemBuilder::with_id("reload", "Reload").accelerator("CmdOrCtrl+R").build(app)?)
        .separator()
        .item(&MenuItemBuilder::with_id("find_in_page", "Find in Page…").accelerator("CmdOrCtrl+F").build(app)?)
        .separator()
        .item(&MenuItemBuilder::with_id("zoom_in", "Zoom In").accelerator("CmdOrCtrl+=").build(app)?)
        .item(&MenuItemBuilder::with_id("zoom_out", "Zoom Out").accelerator("CmdOrCtrl+-").build(app)?)
        .item(&MenuItemBuilder::with_id("zoom_reset", "Reset Zoom (100%)").accelerator("CmdOrCtrl+0").build(app)?)
        .separator()
        .item(&MenuItemBuilder::with_id("toggle_devtools", "Toggle Developer Tools").accelerator("F12").build(app)?)
        .build()?;

    let menubar = MenuBuilder::new(app)
        .item(&file_menu)
        .item(&runtime_menu)
        .item(&view_menu)
        .build()?;
    app.set_menu(menubar)?;

    // System tray menu
    let tray_menu = MenuBuilder::new(app)
        .item(&MenuItemBuilder::with_id("tray_show", "Show / Focus BioModStack").build(app)?)
        .item(&MenuItemBuilder::with_id("open_control_panel", "Open Control Panel (GTK4)").build(app)?)
        .item(&MenuItemBuilder::with_id("open_in_browser", "Open in Web Browser").build(app)?)
        .separator()
        .item(&MenuItemBuilder::with_id("switch_dev", "Development Lane").build(app)?)
        .item(&MenuItemBuilder::with_id("switch_container", "Production Lane").build(app)?)
        .separator()
        .item(&MenuItemBuilder::with_id("svc_restart_api", "Restart API").build(app)?)
        .item(&MenuItemBuilder::with_id("open_logs", "Open Logs Folder").build(app)?)
        .separator()
        .item(&MenuItemBuilder::with_id("quit", "Quit BioModStack").build(app)?)
        .build()?;

    let tray_icon = Image::from_bytes(include_bytes!("../icons/tray.png"))
        .or_else(|_| Image::from_bytes(include_bytes!("../icons/icon.png")))?;

    TrayIconBuilder::with_id("bms-tray")
        .tooltip(branding_label_for_mode(&runtime_mode))
        .icon(tray_icon)
        .menu(&tray_menu)
        .show_menu_on_left_click(false)
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_and_focus(tray.app_handle());
            }
        })
        .build(app)?;

    app.on_menu_event(handle_menu_event);
    Ok(())
}

pub fn show_and_focus(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.unminimize();
        let _ = win.show();
        let _ = win.set_focus();
    }
}

fn adjust_zoom(app: &AppHandle, delta: Option<f64>) {
    let state = app.state::<AppRuntimeState>();
    let next = {
        let mut persisted = state.persisted.lock().unwrap();
        let target = match delta {
            Some(step) => clamp_zoom(persisted.zoom_factor + step),
            None => DEFAULT_ZOOM_FACTOR,
        };
        persisted.zoom_factor = target;
        target
    };
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.set_zoom(next);
    }
    let _ = state.save_persisted();
}

pub fn switch_lane_async(app: AppHandle, target_mode: &'static str) {
    tauri::async_runtime::spawn(async move {
        let state = app.state::<AppRuntimeState>();
        let project_root = state.project_root.clone();
        let mut summary = fetch_service_status(&project_root, target_mode).await.ok();
        let ready = summary.as_ref().map(|s| s.frontend_reachable).unwrap_or(false);
        if !ready {
            let _ = run_service_action(&project_root, "start", target_mode).await;
            summary = fetch_service_status(&project_root, target_mode).await.ok();
        }
        let target_url_str = if let Some(ref s) = summary {
            update_endpoint_cache(&state, s);
            s.browser_url.clone()
        } else {
            let fallback = RuntimeEndpointCache::for_mode(target_mode);
            let url = fallback.browser_url.clone();
            *state.endpoint.lock().unwrap() = fallback;
            url
        };
        {
            let mut persisted = state.persisted.lock().unwrap();
            if persisted.last_runtime_mode != target_mode {
                persisted.last_route = None;
            }
            persisted.last_runtime_mode = target_mode.to_string();
        }
        let _ = state.save_persisted();
        crate::sync_window_branding(&app, target_mode);
        if let Ok(url) = validate_navigation_url(&target_url_str) {
            if let Some(win) = app.get_webview_window("main") {
                let _ = win.navigate(url);
                let zoom = state.persisted.lock().unwrap().zoom_factor;
                let _ = win.set_zoom(zoom);
                show_and_focus(&app);
            }
        }
    });
}

fn run_lifecycle_async(app: AppHandle, action: &'static str) {
    tauri::async_runtime::spawn(async move {
        let state = app.state::<AppRuntimeState>();
        let project_root = state.project_root.clone();
        let mode = state.persisted.lock().unwrap().last_runtime_mode.clone();
        let _ = run_service_action(&project_root, action, &mode).await;
        if let Ok(summary) = fetch_service_status(&project_root, &mode).await {
            update_endpoint_cache(&state, &summary);
        }
    });
}

fn handle_menu_event(app: &AppHandle, event: MenuEvent) {
    match event.id().as_ref() {
        "tray_show" => show_and_focus(app),
        "open_control_panel" => {
            let state = app.state::<AppRuntimeState>();
            let mode = state.persisted.lock().unwrap().last_runtime_mode.clone();
            let _ = spawn_gtk_control_panel(&state.project_root, Some(&mode));
        }
        "open_in_browser" => {
            let state = app.state::<AppRuntimeState>();
            let url = state.endpoint.lock().unwrap().browser_url.clone();
            if let Ok(validated) = validate_external_browser_url(&url) {
                let _ = app.opener().open_url(validated.as_str(), None::<&str>);
            }
        }
        "open_downloads" => {
            let dir = downloads_dir();
            let _ = std::fs::create_dir_all(&dir);
            let _ = app.opener().open_path(dir.to_string_lossy().as_ref(), None::<&str>);
        }
        "open_logs" => {
            let dir = logs_dir();
            let _ = std::fs::create_dir_all(&dir);
            let _ = app.opener().open_path(dir.to_string_lossy().as_ref(), None::<&str>);
        }
        "open_results" => {
            let state = app.state::<AppRuntimeState>();
            let dir = state
                .endpoint
                .lock()
                .unwrap()
                .results_dir
                .clone()
                .unwrap_or_else(|| state.project_root.join("results").to_string_lossy().to_string());
            let _ = app.opener().open_path(&dir, None::<&str>);
        }
        "toggle_hide_to_tray" => {
            let state = app.state::<AppRuntimeState>();
            {
                let mut persisted = state.persisted.lock().unwrap();
                persisted.hide_to_tray = !persisted.hide_to_tray;
            }
            let _ = state.save_persisted();
        }
        "switch_dev" => switch_lane_async(app.clone(), "dev"),
        "switch_container" => switch_lane_async(app.clone(), "container"),
        "svc_start" => run_lifecycle_async(app.clone(), "start"),
        "svc_restart" => run_lifecycle_async(app.clone(), "restart"),
        "svc_restart_api" => run_lifecycle_async(app.clone(), "restart-api"),
        "svc_stop" => run_lifecycle_async(app.clone(), "stop"),
        "nav_back" => {
            if let Some(win) = app.get_webview_window("main") {
                let _ = win.eval("window.history.back()");
            }
        }
        "nav_forward" => {
            if let Some(win) = app.get_webview_window("main") {
                let _ = win.eval("window.history.forward()");
            }
        }
        "find_in_page" => {
            if let Some(win) = app.get_webview_window("main") {
                let _ = win.eval("window.__bmsToggleFindBar && window.__bmsToggleFindBar()");
            }
        }
        "reload" => {
            if let Some(win) = app.get_webview_window("main") {
                let _ = win.eval("window.location.reload()");
            }
        }
        "zoom_in" => adjust_zoom(app, Some(0.1)),
        "zoom_out" => adjust_zoom(app, Some(-0.1)),
        "zoom_reset" => adjust_zoom(app, None),
        "toggle_devtools" => {
            if let Some(win) = app.get_webview_window("main") {
                if win.is_devtools_open() {
                    win.close_devtools();
                } else {
                    win.open_devtools();
                }
            }
        }
        "quit" => {
            let state = app.state::<AppRuntimeState>();
            *state.quitting.lock().unwrap() = true;
            let _ = state.save_persisted();
            app.exit(0);
        }
        _ => {}
    }
}

pub fn attach_window_lifecycle(window: &WebviewWindow) {
    let app_handle = window.app_handle().clone();
    let win_clone = window.clone();
    window.on_window_event(move |event| match event {
        tauri::WindowEvent::CloseRequested { api, .. } => {
            let state = app_handle.state::<AppRuntimeState>();
            let quitting = *state.quitting.lock().unwrap();
            let hide = state.persisted.lock().unwrap().hide_to_tray;
            let _ = state.save_persisted();
            if hide && !quitting {
                api.prevent_close();
                let _ = win_clone.hide();
            }
        }
        tauri::WindowEvent::Resized(size) if size.width > 0 && size.height > 0 => {
            let maximized = win_clone.is_maximized().unwrap_or(false);
            let state = app_handle.state::<AppRuntimeState>();
            {
                let mut persisted = state.persisted.lock().unwrap();
                persisted.window_maximized = maximized;
                if !maximized {
                    let scale = win_clone.scale_factor().unwrap_or(1.0);
                    persisted.window_width = (size.width as f64) / scale;
                    persisted.window_height = (size.height as f64) / scale;
                }
            }
            let _ = state.save_persisted();
        }
        _ => {}
    });
}
