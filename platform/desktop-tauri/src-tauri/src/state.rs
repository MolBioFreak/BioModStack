use crate::control_plane::validate_navigation_url;
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;

static TMP_FILE_COUNTER: AtomicU64 = AtomicU64::new(0);

pub const DEFAULT_WINDOW_WIDTH: f64 = 1440.0;
pub const DEFAULT_WINDOW_HEIGHT: f64 = 920.0;
pub const MIN_WINDOW_WIDTH: f64 = 800.0;
pub const MIN_WINDOW_HEIGHT: f64 = 560.0;
pub const MIN_ZOOM_FACTOR: f64 = 0.5;
pub const MAX_ZOOM_FACTOR: f64 = 2.5;
pub const DEFAULT_ZOOM_FACTOR: f64 = 1.0;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct DesktopShellState {
    #[serde(default = "default_width")]
    pub window_width: f64,
    #[serde(default = "default_height")]
    pub window_height: f64,
    #[serde(default = "default_zoom")]
    pub zoom_factor: f64,
    #[serde(default = "default_runtime_mode")]
    pub last_runtime_mode: String,
    #[serde(default)]
    pub hide_to_tray: bool,
}

fn default_width() -> f64 {
    DEFAULT_WINDOW_WIDTH
}

fn default_height() -> f64 {
    DEFAULT_WINDOW_HEIGHT
}

fn default_zoom() -> f64 {
    DEFAULT_ZOOM_FACTOR
}

fn default_runtime_mode() -> String {
    "dev".to_string()
}

impl Default for DesktopShellState {
    fn default() -> Self {
        Self {
            window_width: DEFAULT_WINDOW_WIDTH,
            window_height: DEFAULT_WINDOW_HEIGHT,
            zoom_factor: DEFAULT_ZOOM_FACTOR,
            last_runtime_mode: default_runtime_mode(),
            hide_to_tray: false,
        }
    }
}

impl DesktopShellState {
    pub fn normalized(mut self) -> Self {
        self.window_width = clamp_dimension(self.window_width, MIN_WINDOW_WIDTH, 7680.0, DEFAULT_WINDOW_WIDTH);
        self.window_height = clamp_dimension(self.window_height, MIN_WINDOW_HEIGHT, 4320.0, DEFAULT_WINDOW_HEIGHT);
        self.zoom_factor = clamp_zoom(self.zoom_factor);
        self.last_runtime_mode = normalize_runtime_mode(&self.last_runtime_mode)
            .unwrap_or("dev")
            .to_string();
        self
    }

    pub fn load_from(path: &Path) -> Self {
        let Ok(raw) = fs::read_to_string(path) else {
            return Self::default();
        };
        serde_json::from_str::<Self>(&raw)
            .map(Self::normalized)
            .unwrap_or_default()
    }

    pub fn save_to(&self, path: &Path) -> Result<(), String> {
        let clean = self.clone().normalized();
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)
                .map_err(|err| format!("failed to create config dir {}: {err}", parent.display()))?;
        }
        let serialized = serde_json::to_string_pretty(&clean)
            .map_err(|err| format!("failed to serialize shell state: {err}"))?
            + "\n";
        let file_name = path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("desktop_tauri_state.json");
        let seq = TMP_FILE_COUNTER.fetch_add(1, Ordering::Relaxed);
        let tmp = path.with_file_name(format!(".{file_name}.tmp.{}.{seq}", std::process::id()));
        fs::write(&tmp, serialized)
            .map_err(|err| format!("failed to write temp state {}: {err}", tmp.display()))?;
        fs::rename(&tmp, path).map_err(|err| {
            let _ = fs::remove_file(&tmp);
            format!("failed to replace state file {}: {err}", path.display())
        })
    }
}

pub fn clamp_zoom(factor: f64) -> f64 {
    if !factor.is_finite() {
        return DEFAULT_ZOOM_FACTOR;
    }
    let clamped = factor.clamp(MIN_ZOOM_FACTOR, MAX_ZOOM_FACTOR);
    (clamped * 100.0).round() / 100.0
}

fn clamp_dimension(value: f64, min: f64, max: f64, fallback: f64) -> f64 {
    if !value.is_finite() {
        return fallback;
    }
    value.clamp(min, max).round()
}

pub fn normalize_runtime_mode(raw: &str) -> Option<&'static str> {
    match raw.trim().to_ascii_lowercase().as_str() {
        "dev" | "development" => Some("dev"),
        "container" | "prod" | "production" | "stable" => Some("container"),
        _ => None,
    }
}

/// Payload consumed by `platform/frontend/src/runtime/uiDiagnostics.ts` and `DiagnosticsMenu.tsx`.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct UiShellContext {
    pub shell: String,
    pub shell_version: String,
    pub runtime_mode: String,
    pub frontend_origin: String,
    pub router_basename: String,
    pub window_url: String,
    pub browser_url: String,
    pub hide_to_tray: bool,
    pub zoom_factor: f64,
}

#[derive(Debug, Clone)]
pub struct RuntimeEndpointCache {
    pub runtime_mode: String,
    pub frontend_origin: String,
    pub router_basename: String,
    pub browser_url: String,
    pub results_dir: Option<String>,
    pub data_root: Option<String>,
}

impl Default for RuntimeEndpointCache {
    fn default() -> Self {
        Self::for_mode("dev")
    }
}

impl RuntimeEndpointCache {
    pub fn for_mode(mode: &str) -> Self {
        if mode == "container" {
            Self {
                runtime_mode: "container".to_string(),
                frontend_origin: "http://127.0.0.1:18080".to_string(),
                router_basename: "/bms".to_string(),
                browser_url: "http://127.0.0.1:18080/bms/".to_string(),
                results_dir: None,
                data_root: None,
            }
        } else {
            Self {
                runtime_mode: "dev".to_string(),
                frontend_origin: "http://127.0.0.1:18082".to_string(),
                router_basename: "/".to_string(),
                browser_url: "http://127.0.0.1:18082/".to_string(),
                results_dir: None,
                data_root: None,
            }
        }
    }
}

pub struct AppRuntimeState {
    pub project_root: PathBuf,
    pub state_file: PathBuf,
    pub shell_version: String,
    pub persisted: Mutex<DesktopShellState>,
    pub endpoint: Mutex<RuntimeEndpointCache>,
    pub quitting: Mutex<bool>,
}

impl AppRuntimeState {
    pub fn new(
        project_root: PathBuf,
        state_file: PathBuf,
        initial_mode: Option<&str>,
        explicit_url: Option<&str>,
    ) -> Self {
        let mut persisted = DesktopShellState::load_from(&state_file);
        if let Some(mode) = initial_mode.and_then(normalize_runtime_mode) {
            persisted.last_runtime_mode = mode.to_string();
        }
        let mut endpoint = RuntimeEndpointCache::for_mode(&persisted.last_runtime_mode);
        if let Some(url) = explicit_url {
            if let Ok(parsed) = validate_navigation_url(url) {
                if matches!(parsed.scheme(), "http" | "https") {
                    let origin = parsed.origin().ascii_serialization();
                    endpoint.frontend_origin = origin;
                    endpoint.browser_url = parsed.to_string();
                    endpoint.router_basename = if parsed.path().starts_with("/bms") {
                        "/bms".to_string()
                    } else {
                        "/".to_string()
                    };
                }
            }
        }
        Self {
            project_root,
            state_file,
            shell_version: env!("CARGO_PKG_VERSION").to_string(),
            persisted: Mutex::new(persisted),
            endpoint: Mutex::new(endpoint),
            quitting: Mutex::new(false),
        }
    }

    pub fn shell_context(&self, current_window_url: Option<String>) -> UiShellContext {
        let persisted = self.persisted.lock().unwrap().clone();
        let endpoint = self.endpoint.lock().unwrap().clone();
        UiShellContext {
            shell: "tauri-v2".to_string(),
            shell_version: self.shell_version.clone(),
            runtime_mode: endpoint.runtime_mode,
            frontend_origin: endpoint.frontend_origin,
            router_basename: endpoint.router_basename,
            window_url: current_window_url.unwrap_or_else(|| endpoint.browser_url.clone()),
            browser_url: endpoint.browser_url,
            hide_to_tray: persisted.hide_to_tray,
            zoom_factor: persisted.zoom_factor,
        }
    }

    pub fn save_persisted(&self) -> Result<(), String> {
        let snapshot = self.persisted.lock().unwrap().clone();
        snapshot.save_to(&self.state_file)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::env;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_state_path(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        env::temp_dir().join(format!("bms-state-{label}-{}-{nanos}.json", std::process::id()))
    }

    #[test]
    fn zoom_and_dimensions_are_clamped_and_persisted_atomically() {
        let path = temp_state_path("roundtrip");
        let state = DesktopShellState {
            window_width: 1600.4,
            window_height: 200.0, // below min
            zoom_factor: 9.9,     // above max
            last_runtime_mode: "production".to_string(),
            hide_to_tray: true,
        };
        state.save_to(&path).unwrap();
        let loaded = DesktopShellState::load_from(&path);
        assert_eq!(loaded.window_width, 1600.0);
        assert_eq!(loaded.window_height, MIN_WINDOW_HEIGHT);
        assert_eq!(loaded.zoom_factor, MAX_ZOOM_FACTOR);
        assert_eq!(loaded.last_runtime_mode, "container");
        assert!(loaded.hide_to_tray);
        let _ = fs::remove_file(&path);
    }

    #[test]
    fn corrupt_state_file_recovers_cleanly_to_defaults() {
        let path = temp_state_path("corrupt");
        fs::write(&path, "{not-valid-json").unwrap();
        let loaded = DesktopShellState::load_from(&path);
        assert_eq!(loaded, DesktopShellState::default());
        let _ = fs::remove_file(&path);
    }

    #[test]
    fn normalizes_runtime_mode_aliases() {
        assert_eq!(normalize_runtime_mode("dev"), Some("dev"));
        assert_eq!(normalize_runtime_mode("Development"), Some("dev"));
        assert_eq!(normalize_runtime_mode("container"), Some("container"));
        assert_eq!(normalize_runtime_mode("prod"), Some("container"));
        assert_eq!(normalize_runtime_mode("stable"), Some("container"));
        assert_eq!(normalize_runtime_mode("invalid; rm -rf /"), None);
    }

    #[test]
    fn non_finite_zoom_and_dimensions_fall_back_to_defaults() {
        assert_eq!(clamp_zoom(f64::NAN), DEFAULT_ZOOM_FACTOR);
        assert_eq!(clamp_zoom(f64::INFINITY), DEFAULT_ZOOM_FACTOR);
        assert_eq!(clamp_zoom(f64::NEG_INFINITY), DEFAULT_ZOOM_FACTOR);
        assert_eq!(clamp_zoom(0.1), MIN_ZOOM_FACTOR);
        assert_eq!(clamp_zoom(1.126), 1.13);

        let cleaned = DesktopShellState {
            window_width: f64::NAN,
            window_height: f64::INFINITY,
            zoom_factor: f64::NEG_INFINITY,
            last_runtime_mode: "bogus".to_string(),
            hide_to_tray: false,
        }
        .normalized();
        assert_eq!(cleaned, DesktopShellState::default());
    }

    #[test]
    fn atomic_save_creates_nested_dirs_and_leaves_no_temp_files() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = env::temp_dir().join(format!(
            "bms-state-atomic-{}-{nanos}",
            std::process::id()
        ));
        let path = dir.join("nested").join("desktop_tauri_state.json");

        let first = DesktopShellState {
            window_width: 1280.0,
            window_height: 800.0,
            zoom_factor: 1.25,
            last_runtime_mode: "dev".to_string(),
            hide_to_tray: false,
        };
        first.save_to(&path).unwrap();

        let second = DesktopShellState {
            window_width: 1920.0,
            window_height: 1080.0,
            zoom_factor: 0.9,
            last_runtime_mode: "container".to_string(),
            hide_to_tray: true,
        };
        second.save_to(&path).unwrap();

        let loaded = DesktopShellState::load_from(&path);
        assert_eq!(loaded, second);

        let entries: Vec<String> = fs::read_dir(path.parent().unwrap())
            .unwrap()
            .filter_map(Result::ok)
            .map(|e| e.file_name().to_string_lossy().to_string())
            .collect();
        assert_eq!(entries, vec!["desktop_tauri_state.json"]);

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn concurrent_atomic_saves_leave_valid_json_and_zero_temp_files() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = env::temp_dir().join(format!(
            "bms-state-concurrent-{}-{nanos}",
            std::process::id()
        ));
        let path = dir.join("desktop_tauri_state.json");

        std::thread::scope(|scope| {
            for i in 0..8u32 {
                let p = path.clone();
                scope.spawn(move || {
                    for j in 0..10u32 {
                        let s = DesktopShellState {
                            window_width: 1000.0 + f64::from(i * 10 + j),
                            window_height: 700.0 + f64::from(j),
                            zoom_factor: 1.0,
                            last_runtime_mode: if (i + j) % 2 == 0 {
                                "dev".to_string()
                            } else {
                                "container".to_string()
                            },
                            hide_to_tray: i % 2 == 0,
                        };
                        s.save_to(&p).unwrap();
                    }
                });
            }
        });

        let raw = fs::read_to_string(&path).unwrap();
        let parsed: DesktopShellState = serde_json::from_str(&raw).unwrap();
        assert!(parsed.window_width >= 1000.0);
        assert!(parsed.last_runtime_mode == "dev" || parsed.last_runtime_mode == "container");

        let leftovers: Vec<String> = fs::read_dir(&dir)
            .unwrap()
            .filter_map(Result::ok)
            .map(|e| e.file_name().to_string_lossy().to_string())
            .filter(|name| name.contains(".tmp."))
            .collect();
        assert!(leftovers.is_empty(), "leftover tmp files found: {leftovers:?}");

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn runtime_state_ignores_non_loopback_explicit_url() {
        let path = temp_state_path("non-loopback");
        let state = AppRuntimeState::new(
            PathBuf::from("."),
            path.clone(),
            Some("dev"),
            Some("https://evil.example.com/bms/"),
        );
        let ctx = state.shell_context(None);
        assert_eq!(ctx.frontend_origin, "http://127.0.0.1:18082");
        assert_eq!(ctx.browser_url, "http://127.0.0.1:18082/");
        assert_eq!(ctx.router_basename, "/");

        let ok_state = AppRuntimeState::new(
            PathBuf::from("."),
            path.clone(),
            Some("container"),
            Some("http://127.0.0.1:18080/bms/"),
        );
        let ok_ctx = ok_state.shell_context(None);
        assert_eq!(ok_ctx.frontend_origin, "http://127.0.0.1:18080");
        assert_eq!(ok_ctx.browser_url, "http://127.0.0.1:18080/bms/");
        assert_eq!(ok_ctx.router_basename, "/bms");
        let _ = fs::remove_file(&path);
    }
}
