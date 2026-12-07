pub mod commands;
pub mod control_plane;
pub mod paths;
pub mod state;
#[cfg(desktop)]
pub mod tray_menu;

use crate::commands::update_endpoint_cache;
use crate::control_plane::{fetch_service_status, validate_navigation_url};
use crate::paths::{desktop_state_file, resolve_project_root};
use crate::state::{normalize_runtime_mode, AppRuntimeState, MIN_WINDOW_HEIGHT, MIN_WINDOW_WIDTH};
use std::path::PathBuf;
use tauri::{Manager, WebviewUrl, WebviewWindowBuilder};

const BRIDGE_JS: &str = include_str!("bridge.js");

#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct LaunchCliArgs {
    pub runtime_mode: Option<String>,
    pub explicit_url: Option<String>,
    pub bms_home: Option<PathBuf>,
}

pub fn parse_cli_args<I, S>(args: I) -> LaunchCliArgs
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let env_runtime_mode = std::env::var("BMS_RUNTIME_MODE").ok();
    let env_url = std::env::var("BMS_TAURI_URL").ok();
    parse_cli_args_with_env(args, env_runtime_mode.as_deref(), env_url.as_deref())
}

pub fn parse_cli_args_with_env<I, S>(
    args: I,
    env_runtime_mode: Option<&str>,
    env_url: Option<&str>,
) -> LaunchCliArgs
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let mut parsed = LaunchCliArgs::default();
    let mut iter = args.into_iter().skip(1);
    while let Some(arg) = iter.next() {
        let s = arg.as_ref();
        match s {
            "--runtime" => {
                if let Some(val) = iter.next() {
                    if let Some(norm) = normalize_runtime_mode(val.as_ref()) {
                        parsed.runtime_mode = Some(norm.to_string());
                    }
                }
            }
            "--url" => {
                if let Some(val) = iter.next() {
                    let trimmed = val.as_ref().trim();
                    if !trimmed.is_empty() {
                        parsed.explicit_url = Some(trimmed.to_string());
                    }
                }
            }
            "--bms-home" => {
                if let Some(val) = iter.next() {
                    let trimmed = val.as_ref().trim();
                    if !trimmed.is_empty() {
                        parsed.bms_home = Some(PathBuf::from(trimmed));
                    }
                }
            }
            _ => {
                if let Some(val) = s.strip_prefix("--runtime=") {
                    if let Some(norm) = normalize_runtime_mode(val) {
                        parsed.runtime_mode = Some(norm.to_string());
                    }
                } else if let Some(val) = s.strip_prefix("--url=") {
                    let trimmed = val.trim();
                    if !trimmed.is_empty() {
                        parsed.explicit_url = Some(trimmed.to_string());
                    }
                } else if let Some(val) = s.strip_prefix("--bms-home=") {
                    let trimmed = val.trim();
                    if !trimmed.is_empty() {
                        parsed.bms_home = Some(PathBuf::from(trimmed));
                    }
                }
            }
        }
    }
    if parsed.runtime_mode.is_none() {
        if let Some(env_mode) = env_runtime_mode {
            if let Some(norm) = normalize_runtime_mode(env_mode) {
                parsed.runtime_mode = Some(norm.to_string());
            }
        }
    }
    if parsed.explicit_url.is_none() {
        if let Some(env_u) = env_url {
            let trimmed = env_u.trim();
            if !trimmed.is_empty() {
                parsed.explicit_url = Some(trimmed.to_string());
            }
        }
    }
    parsed
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let cli = parse_cli_args(std::env::args());
    let project_root = resolve_project_root(cli.bms_home.as_deref())
        .unwrap_or_else(|| std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")));
    let runtime_state = AppRuntimeState::new(
        project_root,
        desktop_state_file(),
        cli.runtime_mode.as_deref(),
        cli.explicit_url.as_deref(),
    );

    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_opener::init())
        .manage(runtime_state)
        .invoke_handler(tauri::generate_handler![
            commands::bms_get_shell_context,
            commands::bms_service_status,
            commands::bms_service_action,
            commands::bms_start_runtime_target,
            commands::bms_switch_runtime,
            commands::bms_tools_status,
            commands::bms_run_backup,
            commands::bms_open_control_panel,
            commands::bms_open_in_browser,
            commands::bms_open_logs_dir,
            commands::bms_open_results_dir,
            commands::bms_reveal_path,
            commands::bms_pick_local_paths,
            commands::bms_notify,
            commands::bms_set_zoom,
            commands::bms_get_zoom,
        ])
        .setup(move |app| {
            let (width, height, zoom, mode, initial_explicit_url) = {
                let state = app.state::<AppRuntimeState>();
                let persisted = state.persisted.lock().unwrap().clone();
                let explicit = cli.explicit_url.clone();
                (
                    persisted.window_width,
                    persisted.window_height,
                    persisted.zoom_factor,
                    persisted.last_runtime_mode,
                    explicit,
                )
            };

            let initial_url = match initial_explicit_url
                .as_deref()
                .and_then(|raw| validate_navigation_url(raw).ok())
            {
                Some(url) => WebviewUrl::External(url),
                None => WebviewUrl::App("index.html".into()),
            };

            let window_icon = tauri::image::Image::from_bytes(include_bytes!("../icons/icon.png"))?;
            let main_window = WebviewWindowBuilder::new(app, "main", initial_url)
                .title("BioModStack")
                .icon(window_icon)?
                .inner_size(width, height)
                .min_inner_size(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
                .initialization_script(BRIDGE_JS)
                .build()?;

            let _ = main_window.set_zoom(zoom);

            #[cfg(desktop)]
            {
                tray_menu::attach_window_lifecycle(&main_window);
                if let Err(err) = tray_menu::setup_menus_and_tray(app) {
                    eprintln!("BioModStack Desktop: tray/menu setup warning: {err}");
                }
            }

            // Refresh runtime endpoints in the background so tray/browser links reflect actual live ports.
            let app_handle = app.handle().clone();
            tauri::async_runtime::spawn(async move {
                let state = app_handle.state::<AppRuntimeState>();
                if let Ok(summary) = fetch_service_status(&state.project_root, &mode).await {
                    update_endpoint_cache(&state, &summary);
                }
            });

            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running BioModStack Desktop");
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeSet;

    const COMMANDS_RS: &str = include_str!("commands.rs");
    const LIB_RS: &str = include_str!("lib.rs");

    fn extract_bridge_invoked_commands(js: &str) -> BTreeSet<String> {
        let mut commands = BTreeSet::new();
        let needle = "invoke('";
        let mut rest = js;
        while let Some(idx) = rest.find(needle) {
            let after = &rest[idx + needle.len()..];
            if let Some(end) = after.find('\'') {
                commands.insert(after[..end].to_string());
                rest = &after[end + 1..];
            } else {
                break;
            }
        }
        commands
    }

    fn extract_rust_tauri_commands(rs: &str) -> BTreeSet<String> {
        let mut commands = BTreeSet::new();
        let mut lines = rs.lines();
        while let Some(line) = lines.next() {
            if line.trim() == "#[tauri::command]" {
                for next in lines.by_ref() {
                    let trimmed = next.trim();
                    if let Some(idx) = trimmed.find("fn ") {
                        let after_fn = &trimmed[idx + 3..];
                        let name: String = after_fn
                            .chars()
                            .take_while(|c| c.is_ascii_alphanumeric() || *c == '_')
                            .collect();
                        if !name.is_empty() {
                            commands.insert(name);
                        }
                        break;
                    }
                }
            }
        }
        commands
    }

    fn extract_registered_handler_commands(lib_rs: &str) -> BTreeSet<String> {
        let mut commands = BTreeSet::new();
        let marker = "tauri::generate_handler![";
        let start = lib_rs
            .find(marker)
            .expect("generate_handler! macro must exist in lib.rs")
            + marker.len();
        let rest = &lib_rs[start..];
        let end = rest
            .find(']')
            .expect("generate_handler! macro must close with ]");
        for token in rest[..end].split(',') {
            let trimmed = token.trim();
            if let Some(name) = trimmed.strip_prefix("commands::") {
                commands.insert(name.to_string());
            }
        }
        commands
    }

    #[test]
    fn parses_cli_flags_in_both_forms() {
        let parsed = parse_cli_args_with_env(
            [
                "biomodstack-desktop",
                "--runtime",
                "production",
                "--url=http://127.0.0.1:18080/bms/",
                "--bms-home",
                "/tmp/bms-root",
            ],
            None,
            None,
        );
        assert_eq!(parsed.runtime_mode.as_deref(), Some("container"));
        assert_eq!(
            parsed.explicit_url.as_deref(),
            Some("http://127.0.0.1:18080/bms/")
        );
        assert_eq!(parsed.bms_home, Some(PathBuf::from("/tmp/bms-root")));
    }

    #[test]
    fn parses_cli_equals_and_space_variants_with_env_fallback() {
        let env_only = parse_cli_args_with_env(
            ["biomodstack-desktop", "--unknown-flag"],
            Some("dev"),
            Some("  http://127.0.0.1:18082/  "),
        );
        assert_eq!(env_only.runtime_mode.as_deref(), Some("dev"));
        assert_eq!(
            env_only.explicit_url.as_deref(),
            Some("http://127.0.0.1:18082/")
        );
        assert_eq!(env_only.bms_home, None);

        // Explicit CLI flags must take precedence over environment defaults.
        let cli_override = parse_cli_args_with_env(
            [
                "biomodstack-desktop",
                "--runtime=stable",
                "--url",
                "http://localhost:18080/bms/",
                "--bms-home=/tmp/custom-home",
            ],
            Some("dev"),
            Some("http://127.0.0.1:18082/"),
        );
        assert_eq!(cli_override.runtime_mode.as_deref(), Some("container"));
        assert_eq!(
            cli_override.explicit_url.as_deref(),
            Some("http://localhost:18080/bms/")
        );
        assert_eq!(
            cli_override.bms_home,
            Some(PathBuf::from("/tmp/custom-home"))
        );

        // Invalid runtime mode and blank values are ignored cleanly.
        let invalid = parse_cli_args_with_env(
            [
                "biomodstack-desktop",
                "--runtime=invalid",
                "--url=",
                "--bms-home=",
            ],
            Some("invalid_env"),
            Some("   "),
        );
        assert_eq!(invalid, LaunchCliArgs::default());
    }

    #[test]
    fn bridge_js_exposes_all_expected_methods_and_matches_commands_rs() {
        assert!(BRIDGE_JS.contains("shell: 'tauri-v2'"));
        assert!(BRIDGE_JS.contains("window.__TAURI_INTERNALS__"));
        assert!(BRIDGE_JS.contains("Object.freeze("));
        assert!(BRIDGE_JS.contains("Object.defineProperty(window, 'biomodstack'"));

        let expected_pairs: &[(&str, &str)] = &[
            ("getShellContext", "bms_get_shell_context"),
            ("switchRuntime", "bms_switch_runtime"),
            ("startRuntimeTarget", "bms_start_runtime_target"),
            ("serviceStatus", "bms_service_status"),
            ("serviceAction", "bms_service_action"),
            ("toolsStatus", "bms_tools_status"),
            ("runBackup", "bms_run_backup"),
            ("openControlPanel", "bms_open_control_panel"),
            ("openInBrowser", "bms_open_in_browser"),
            ("openResultsDir", "bms_open_results_dir"),
            ("openLogsDir", "bms_open_logs_dir"),
            ("revealPath", "bms_reveal_path"),
            ("pickLocalPaths", "bms_pick_local_paths"),
            ("notify", "bms_notify"),
            ("setZoom", "bms_set_zoom"),
            ("getZoom", "bms_get_zoom"),
        ];

        let expected_cmds: BTreeSet<String> = expected_pairs
            .iter()
            .map(|(_, cmd)| (*cmd).to_string())
            .collect();

        for (method, cmd) in expected_pairs {
            let method_sig = format!("{method}: function");
            assert!(
                BRIDGE_JS.contains(&method_sig),
                "bridge.js missing expected window.biomodstack.{method}"
            );
            let invoke_sig = format!("invoke('{cmd}'");
            assert!(
                BRIDGE_JS.contains(&invoke_sig),
                "bridge.js missing expected Tauri invoke for {cmd}"
            );
        }

        let bridge_cmds = extract_bridge_invoked_commands(BRIDGE_JS);
        let rust_cmds = extract_rust_tauri_commands(COMMANDS_RS);
        let registered_cmds = extract_registered_handler_commands(LIB_RS);

        assert_eq!(
            bridge_cmds, expected_cmds,
            "bridge.js invoke targets drifted from expected contract"
        );
        assert_eq!(
            rust_cmds, expected_cmds,
            "commands.rs #[tauri::command] functions drifted from expected contract"
        );
        assert_eq!(
            registered_cmds, expected_cmds,
            "lib.rs generate_handler! registrations drifted from expected contract"
        );
    }

    #[test]
    fn capabilities_default_restricts_remote_urls_to_loopback() {
        let cap: serde_json::Value = serde_json::from_str(include_str!(
            "../capabilities/default.json"
        ))
        .expect("capabilities/default.json must be valid JSON");
        let urls = cap
            .get("remote")
            .and_then(|r| r.get("urls"))
            .and_then(serde_json::Value::as_array)
            .expect("capabilities/default.json must declare remote.urls");
        assert!(!urls.is_empty());
        for entry in urls {
            let pattern = entry.as_str().expect("remote.urls entries must be strings");
            let sample = pattern.replace(":*", ":18080").replace('*', "");
            assert!(
                validate_navigation_url(&sample).is_ok(),
                "capability remote URL pattern '{pattern}' is not loopback-only"
            );
        }
    }
}
