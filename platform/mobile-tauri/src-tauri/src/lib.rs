pub mod policy;
pub mod ui_bundle;

use std::path::{Path, PathBuf};

use tauri::http::{header, Method, Request, Response, StatusCode};
use tauri::Manager;

fn bundles_root_for_app(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    let data_dir = app
        .path()
        .app_data_dir()
        .map_err(|err| format!("Failed to resolve Android app data directory: {err}"))?;
    Ok(data_dir.join(ui_bundle::STORAGE_DIR_NAME))
}

fn build_error_response(status: StatusCode, message: &str, head_only: bool) -> Response<Vec<u8>> {
    let body = if head_only {
        Vec::new()
    } else {
        message.as_bytes().to_vec()
    };
    Response::builder()
        .status(status)
        .header(header::CONTENT_TYPE, "text/plain; charset=utf-8")
        .header(header::CACHE_CONTROL, "no-store")
        .header(header::ACCESS_CONTROL_ALLOW_ORIGIN, "*")
        .body(body)
        .unwrap_or_else(|_| Response::new(Vec::new()))
}

pub fn handle_bmsui_request(bundles_root: &Path, request: &Request<Vec<u8>>) -> Response<Vec<u8>> {
    if request.method() == Method::OPTIONS {
        return Response::builder()
            .status(StatusCode::NO_CONTENT)
            .header(header::ACCESS_CONTROL_ALLOW_ORIGIN, "*")
            .header(header::ACCESS_CONTROL_ALLOW_METHODS, "GET, HEAD, OPTIONS")
            .header(header::ACCESS_CONTROL_ALLOW_HEADERS, "*")
            .header(header::CACHE_CONTROL, "no-store")
            .body(Vec::new())
            .unwrap_or_else(|_| Response::new(Vec::new()));
    }

    let is_head = request.method() == Method::HEAD;
    if request.method() != Method::GET && !is_head {
        return build_error_response(
            StatusCode::METHOD_NOT_ALLOWED,
            "Method not allowed",
            false,
        );
    }

    match ui_bundle::read_protocol_asset(bundles_root, request.uri().path()) {
        Ok((bytes, content_type)) => Response::builder()
            .status(StatusCode::OK)
            .header(header::CONTENT_TYPE, content_type)
            .header(header::CACHE_CONTROL, "no-store")
            .header(header::ACCESS_CONTROL_ALLOW_ORIGIN, "*")
            .body(if is_head { Vec::new() } else { bytes })
            .unwrap_or_else(|_| Response::new(Vec::new())),
        Err(status_code) => {
            let status =
                StatusCode::from_u16(status_code).unwrap_or(StatusCode::INTERNAL_SERVER_ERROR);
            let message = match status {
                StatusCode::BAD_REQUEST => "Invalid UI bundle asset path",
                StatusCode::NOT_FOUND => "UI bundle asset not found",
                _ => "Failed to read UI bundle asset",
            };
            build_error_response(status, message, is_head)
        }
    }
}

#[tauri::command]
fn bms_mobile_shell_info() -> serde_json::Value {
    serde_json::json!({
        "shell": "tauri-mobile-v2",
        "version": env!("CARGO_PKG_VERSION"),
        "packageId": "org.biomodstack.mobile"
    })
}

#[tauri::command]
async fn bms_ui_bundle_status(
    app: tauri::AppHandle,
) -> Result<ui_bundle::BmsUiBundleStatus, String> {
    let root = bundles_root_for_app(&app)?;
    tauri::async_runtime::spawn_blocking(move || ui_bundle::get_status(&root))
        .await
        .map_err(|err| format!("UI bundle status task failed: {err}"))
}

#[tauri::command]
async fn bms_ui_bundle_install(
    app: tauri::AppHandle,
    descriptor: serde_json::Value,
    files: Vec<ui_bundle::BmsUiBundleFile>,
) -> Result<ui_bundle::BmsUiBundleStatus, String> {
    let root = bundles_root_for_app(&app)?;
    tauri::async_runtime::spawn_blocking(move || {
        ui_bundle::install_bundle(&root, descriptor, files)
    })
    .await
    .map_err(|err| format!("UI bundle install task failed: {err}"))?
}

#[tauri::command]
async fn bms_ui_bundle_clear(
    app: tauri::AppHandle,
) -> Result<ui_bundle::BmsUiBundleStatus, String> {
    let root = bundles_root_for_app(&app)?;
    tauri::async_runtime::spawn_blocking(move || ui_bundle::clear_bundle(&root))
        .await
        .map_err(|err| format!("UI bundle clear task failed: {err}"))?
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .register_uri_scheme_protocol("bmsui", |ctx, request| {
            match bundles_root_for_app(ctx.app_handle()) {
                Ok(bundles_root) => handle_bmsui_request(&bundles_root, &request),
                Err(err) => {
                    build_error_response(StatusCode::INTERNAL_SERVER_ERROR, &err, false)
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            bms_mobile_shell_info,
            bms_ui_bundle_status,
            bms_ui_bundle_install,
            bms_ui_bundle_clear,
        ])
        .run(tauri::generate_context!())
        .expect("error while running BioModStack Mobile");
}

#[cfg(test)]
mod tests {
    use super::*;
    use base64::engine::general_purpose::STANDARD as BASE64_STANDARD;
    use base64::Engine;
    use serde_json::json;
    use std::collections::BTreeSet;
    use std::fs;
    use std::sync::atomic::{AtomicU64, Ordering};

    const BRIDGE_JS: &str = include_str!("bridge.js");
    const LIB_RS: &str = include_str!("lib.rs");

    static PROTO_TEST_COUNTER: AtomicU64 = AtomicU64::new(0);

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
            if !trimmed.is_empty() {
                commands.insert(trimmed.to_string());
            }
        }
        commands
    }

    fn verify_balanced_js_delimiters(js: &str) -> Result<(), String> {
        let mut stack: Vec<char> = Vec::new();
        let mut in_single = false;
        let mut in_double = false;
        let mut in_line_comment = false;
        let mut escaped = false;
        let chars: Vec<char> = js.chars().collect();
        let mut i = 0;

        while i < chars.len() {
            let ch = chars[i];
            if in_line_comment {
                if ch == '\n' {
                    in_line_comment = false;
                }
                i += 1;
                continue;
            }
            if in_single || in_double {
                if escaped {
                    escaped = false;
                } else if ch == '\\' {
                    escaped = true;
                } else if (in_single && ch == '\'') || (in_double && ch == '"') {
                    in_single = false;
                    in_double = false;
                }
                i += 1;
                continue;
            }
            if ch == '/' && i + 1 < chars.len() && chars[i + 1] == '/' {
                in_line_comment = true;
                i += 2;
                continue;
            }
            match ch {
                '\'' => in_single = true,
                '"' => in_double = true,
                '(' | '{' | '[' => stack.push(ch),
                ')' | '}' | ']' => {
                    let expected = match ch {
                        ')' => '(',
                        '}' => '{',
                        ']' => '[',
                        _ => unreachable!(),
                    };
                    if stack.pop() != Some(expected) {
                        return Err(format!("Mismatched closing delimiter '{ch}' at offset {i}"));
                    }
                }
                _ => {}
            }
            i += 1;
        }

        if in_single || in_double {
            return Err("Unterminated string literal in bridge.js".to_string());
        }
        if !stack.is_empty() {
            return Err(format!("Unclosed delimiters in bridge.js: {stack:?}"));
        }
        Ok(())
    }

    #[test]
    fn shell_info_reports_mobile_tauri_v2_identity() {
        let info = bms_mobile_shell_info();
        assert_eq!(info["shell"], "tauri-mobile-v2");
        assert_eq!(info["packageId"], "org.biomodstack.mobile");
        assert_eq!(info["version"], env!("CARGO_PKG_VERSION"));
    }

    #[test]
    fn bridge_js_invariants_and_exact_command_parity() {
        verify_balanced_js_delimiters(BRIDGE_JS).expect("bridge.js delimiters must balance");
        assert!(BRIDGE_JS.trim_start().starts_with("(function () {"));
        assert!(BRIDGE_JS.trim_end().ends_with("})();"));

        assert!(BRIDGE_JS.contains("window.__BMS_TAURI_MOBILE__ = true;"));
        assert!(
            !BRIDGE_JS.contains("window.biomodstack"),
            "mobile bridge.js must never spoof the desktop window.biomodstack bridge"
        );
        assert!(BRIDGE_JS.contains("platformId: 'android'"));
        assert!(BRIDGE_JS.contains("version: 'tauri-2'"));
        assert!(BRIDGE_JS.contains("window.__TAURI_INTERNALS__"));
        assert!(BRIDGE_JS.contains("bmsUiBundle: bmsUiBundle"));
        assert!(BRIDGE_JS.contains("getStatus: function"));
        assert!(BRIDGE_JS.contains("installBundle: function"));
        assert!(BRIDGE_JS.contains("clearBundle: function"));
        assert!(BRIDGE_JS.contains("exec: function"));
        assert!(BRIDGE_JS.contains("document.dispatchEvent(new Event('deviceready'))"));

        let expected_bridge_cmds: BTreeSet<String> = [
            "bms_ui_bundle_status",
            "bms_ui_bundle_install",
            "bms_ui_bundle_clear",
        ]
        .into_iter()
        .map(String::from)
        .collect();

        let expected_all_cmds: BTreeSet<String> = [
            "bms_mobile_shell_info",
            "bms_ui_bundle_status",
            "bms_ui_bundle_install",
            "bms_ui_bundle_clear",
        ]
        .into_iter()
        .map(String::from)
        .collect();

        let bridge_cmds = extract_bridge_invoked_commands(BRIDGE_JS);
        let rust_cmds = extract_rust_tauri_commands(LIB_RS);
        let registered_cmds = extract_registered_handler_commands(LIB_RS);

        assert_eq!(
            bridge_cmds, expected_bridge_cmds,
            "bridge.js invoked commands drifted from expected UI bundle contract"
        );
        assert_eq!(
            rust_cmds, expected_all_cmds,
            "lib.rs #[tauri::command] functions drifted from expected contract"
        );
        assert_eq!(
            registered_cmds, expected_all_cmds,
            "lib.rs generate_handler! registrations drifted from expected contract"
        );
        assert!(
            bridge_cmds.is_subset(&registered_cmds),
            "all bridge.js commands must be registered in generate_handler!"
        );
    }

    #[test]
    fn bmsui_protocol_handles_options_preflight_get_head_and_errors() {
        let id = PROTO_TEST_COUNTER.fetch_add(1, Ordering::Relaxed);
        let root = std::env::temp_dir().join(format!(
            "bms-mobile-proto-test-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();

        let app_js = b"export const version = 'v2';";
        ui_bundle::install_bundle(
            &root,
            json!({ "version": "2026.12.07-02", "entryJs": ["assets/app.js"] }),
            vec![ui_bundle::BmsUiBundleFile {
                path: "assets/app.js".to_string(),
                mime_type: Some("application/javascript".to_string()),
                data_base64: Some(BASE64_STANDARD.encode(app_js)),
                contents_base64: None,
                sha256: Some(policy::sha256_hex(app_js)),
            }],
        )
        .expect("install test bundle");

        let preflight = Request::builder()
            .method(Method::OPTIONS)
            .uri("https://bmsui.localhost/active/assets/app.js")
            .body(Vec::new())
            .unwrap();
        let preflight_resp = handle_bmsui_request(&root, &preflight);
        assert_eq!(preflight_resp.status(), StatusCode::NO_CONTENT);
        assert_eq!(
            preflight_resp
                .headers()
                .get(header::ACCESS_CONTROL_ALLOW_ORIGIN)
                .and_then(|v| v.to_str().ok()),
            Some("*")
        );
        assert_eq!(
            preflight_resp
                .headers()
                .get(header::CACHE_CONTROL)
                .and_then(|v| v.to_str().ok()),
            Some("no-store")
        );

        let get_req = Request::builder()
            .method(Method::GET)
            .uri("https://bmsui.localhost/active/assets/app.js")
            .body(Vec::new())
            .unwrap();
        let get_resp = handle_bmsui_request(&root, &get_req);
        assert_eq!(get_resp.status(), StatusCode::OK);
        assert_eq!(
            get_resp
                .headers()
                .get(header::CONTENT_TYPE)
                .and_then(|v| v.to_str().ok()),
            Some("application/javascript; charset=utf-8")
        );
        assert_eq!(
            get_resp
                .headers()
                .get(header::CACHE_CONTROL)
                .and_then(|v| v.to_str().ok()),
            Some("no-store")
        );
        assert_eq!(
            get_resp
                .headers()
                .get(header::ACCESS_CONTROL_ALLOW_ORIGIN)
                .and_then(|v| v.to_str().ok()),
            Some("*")
        );
        assert_eq!(get_resp.body().as_slice(), app_js);

        let head_req = Request::builder()
            .method(Method::HEAD)
            .uri("https://bmsui.localhost/active/assets/app.js")
            .body(Vec::new())
            .unwrap();
        let head_resp = handle_bmsui_request(&root, &head_req);
        assert_eq!(head_resp.status(), StatusCode::OK);
        assert!(head_resp.body().is_empty());

        let missing_req = Request::builder()
            .method(Method::GET)
            .uri("https://bmsui.localhost/active/assets/missing.js")
            .body(Vec::new())
            .unwrap();
        assert_eq!(
            handle_bmsui_request(&root, &missing_req).status(),
            StatusCode::NOT_FOUND
        );

        let traversal_req = Request::builder()
            .method(Method::GET)
            .uri("https://bmsui.localhost/active/../../etc/passwd")
            .body(Vec::new())
            .unwrap();
        assert_eq!(
            handle_bmsui_request(&root, &traversal_req).status(),
            StatusCode::BAD_REQUEST
        );

        let post_req = Request::builder()
            .method(Method::POST)
            .uri("https://bmsui.localhost/active/assets/app.js")
            .body(Vec::new())
            .unwrap();
        assert_eq!(
            handle_bmsui_request(&root, &post_req).status(),
            StatusCode::METHOD_NOT_ALLOWED
        );

        let _ = fs::remove_dir_all(&root);
    }
}
