use std::env;
use std::path::{Path, PathBuf};

const CONTROL_SCRIPT_REL: &str = "scripts/manage_desktop_services.py";

/// Resolve the BioModStack repository root without any hardcoded host paths.
///
/// Precedence:
/// 1. Explicit `--bms-home` CLI argument
/// 2. `BMS_HOME` environment variable
/// 3. Ancestors of the current executable (handles `platform/desktop-tauri/src-tauri/target/release/biomodstack-desktop`)
/// 4. Ancestors of the current working directory
pub fn resolve_project_root(explicit_home: Option<&Path>) -> Option<PathBuf> {
    if let Some(candidate) = explicit_home {
        if let Some(root) = find_root_in_ancestors(candidate) {
            return Some(root);
        }
    }

    if let Ok(env_home) = env::var("BMS_HOME") {
        let trimmed = env_home.trim();
        if !trimmed.is_empty() {
            if let Some(root) = find_root_in_ancestors(Path::new(trimmed)) {
                return Some(root);
            }
        }
    }

    if let Ok(exe) = env::current_exe() {
        if let Some(parent) = exe.parent() {
            if let Some(root) = find_root_in_ancestors(parent) {
                return Some(root);
            }
        }
    }

    if let Ok(cwd) = env::current_dir() {
        if let Some(root) = find_root_in_ancestors(&cwd) {
            return Some(root);
        }
    }

    None
}

pub fn find_root_in_ancestors(start: &Path) -> Option<PathBuf> {
    let canonical = start.canonicalize().unwrap_or_else(|_| start.to_path_buf());
    for ancestor in canonical.ancestors() {
        if ancestor.join(CONTROL_SCRIPT_REL).is_file() {
            return Some(ancestor.to_path_buf());
        }
    }
    None
}

pub fn config_dir() -> PathBuf {
    if let Ok(xdg) = env::var("XDG_CONFIG_HOME") {
        let trimmed = xdg.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed).join("biomodstack");
        }
    }
    home_dir().join(".config").join("biomodstack")
}

pub fn state_dir() -> PathBuf {
    if let Ok(xdg) = env::var("XDG_STATE_HOME") {
        let trimmed = xdg.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed).join("biomodstack");
        }
    }
    home_dir().join(".local").join("state").join("biomodstack")
}

pub fn logs_dir() -> PathBuf {
    state_dir().join("logs")
}

pub fn desktop_state_file() -> PathBuf {
    config_dir().join("desktop_tauri_state.json")
}

pub fn home_dir() -> PathBuf {
    env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
}

/// Choose the Python interpreter for canonical repository control-plane scripts.
pub fn resolve_python_executable(project_root: &Path) -> PathBuf {
    if let Ok(explicit) = env::var("BMS_DESKTOP_PYTHON") {
        let trimmed = explicit.trim();
        if !trimmed.is_empty() {
            let p = PathBuf::from(trimmed);
            if p.is_file() {
                return p;
            }
        }
    }
    let venv_py = project_root.join("platform/api/.venv/bin/python");
    if venv_py.is_file() {
        return venv_py;
    }
    PathBuf::from("python3")
}

/// Choose the system Python interpreter for GTK4/Libadwaita control panel launch.
pub fn resolve_system_python_executable() -> PathBuf {
    let sys_py = PathBuf::from("/usr/bin/python3");
    if sys_py.is_file() {
        return sys_py;
    }
    PathBuf::from("python3")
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
    fn finds_project_root_from_nested_target_directory() {
        let root = make_temp_dir("bms-tauri-paths");
        let script = root.join("scripts/manage_desktop_services.py");
        fs::create_dir_all(script.parent().unwrap()).unwrap();
        fs::write(&script, "# stub\n").unwrap();
        let nested = root.join("platform/desktop-tauri/src-tauri/target/release");
        fs::create_dir_all(&nested).unwrap();

        let found = find_root_in_ancestors(&nested);
        assert_eq!(found, Some(root.canonicalize().unwrap()));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn returns_none_when_control_script_absent() {
        let dir = make_temp_dir("bms-tauri-no-root");
        assert_eq!(find_root_in_ancestors(&dir), None);
        let _ = fs::remove_dir_all(&dir);
    }
}
