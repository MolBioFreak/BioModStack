use std::env;
use std::path::{Path, PathBuf};
use std::process::Command;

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

/// Resolve the user's Downloads directory portably with zero hardcoded host paths.
///
/// Precedence:
/// 1. `$XDG_DOWNLOAD_DIR` environment variable
/// 2. `xdg-user-dir DOWNLOAD` output (when absolute and distinct from `$HOME`)
/// 3. `~/Downloads` fallback
pub fn downloads_dir() -> PathBuf {
    let xdg_env = env::var("XDG_DOWNLOAD_DIR").ok();
    let xdg_cmd = if xdg_env.as_deref().map(str::trim).unwrap_or("").is_empty() {
        Command::new("xdg-user-dir")
            .arg("DOWNLOAD")
            .output()
            .ok()
            .filter(|out| out.status.success())
            .and_then(|out| String::from_utf8(out.stdout).ok())
    } else {
        None
    };
    resolve_downloads_dir(xdg_env.as_deref(), xdg_cmd.as_deref(), &home_dir())
}

pub fn resolve_downloads_dir(
    xdg_download_env: Option<&str>,
    xdg_user_dir_output: Option<&str>,
    home: &Path,
) -> PathBuf {
    if let Some(raw) = xdg_download_env {
        let trimmed = raw.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    if let Some(raw) = xdg_user_dir_output {
        let trimmed = raw.trim();
        if !trimmed.is_empty() {
            let candidate = PathBuf::from(trimmed);
            if candidate.is_absolute() && candidate != home {
                return candidate;
            }
        }
    }
    home.join("Downloads")
}

/// Sanitize a suggested download filename so it can never traverse directories or contain control chars.
pub fn sanitize_download_filename(raw: &str) -> String {
    let base = raw
        .split(['/', '\\'])
        .rev()
        .find(|seg| !seg.trim().is_empty())
        .unwrap_or("");
    let cleaned: String = base
        .chars()
        .filter(|c| !c.is_control() && *c != '/' && *c != '\\')
        .collect();
    let trimmed = cleaned.trim().trim_start_matches('.');
    if trimmed.is_empty() || trimmed == "." || trimmed == ".." {
        "download".to_string()
    } else {
        trimmed.to_string()
    }
}

/// Build a unique destination path inside `dir` for `filename`, appending ` (1)`, ` (2)`, ...
/// whenever a file already exists so exports are never silently overwritten.
pub fn unique_download_path(dir: &Path, filename: &str) -> PathBuf {
    let safe_name = sanitize_download_filename(filename);
    let initial = dir.join(&safe_name);
    if !initial.exists() {
        return initial;
    }

    let (stem, ext) = match safe_name.rsplit_once('.') {
        Some((s, e)) if !s.is_empty() && !e.is_empty() => (s, format!(".{e}")),
        _ => (safe_name.as_str(), String::new()),
    };

    for counter in 1u64..=10_000 {
        let candidate = dir.join(format!("{stem} ({counter}){ext}"));
        if !candidate.exists() {
            return candidate;
        }
    }

    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    dir.join(format!("{stem} ({nanos}){ext}"))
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

    #[test]
    fn resolves_downloads_dir_with_xdg_precedence_and_fallback() {
        let home = PathBuf::from("/tmp/fake-home");

        assert_eq!(
            resolve_downloads_dir(
                Some("/tmp/custom-downloads"),
                Some("/tmp/xdg-downloads"),
                &home
            ),
            PathBuf::from("/tmp/custom-downloads")
        );

        assert_eq!(
            resolve_downloads_dir(Some("   "), Some("/tmp/xdg-downloads\n"), &home),
            PathBuf::from("/tmp/xdg-downloads")
        );

        // If xdg-user-dir returns bare $HOME, fall back to $HOME/Downloads.
        assert_eq!(
            resolve_downloads_dir(None, Some("/tmp/fake-home\n"), &home),
            PathBuf::from("/tmp/fake-home/Downloads")
        );

        // Relative or missing xdg-user-dir output falls back to $HOME/Downloads.
        assert_eq!(
            resolve_downloads_dir(None, Some("relative/downloads"), &home),
            PathBuf::from("/tmp/fake-home/Downloads")
        );
        assert_eq!(
            resolve_downloads_dir(None, None, &home),
            PathBuf::from("/tmp/fake-home/Downloads")
        );
    }

    #[test]
    fn sanitizes_download_filenames_against_traversal_and_control_chars() {
        assert_eq!(sanitize_download_filename("report.csv"), "report.csv");
        assert_eq!(sanitize_download_filename("../../etc/passwd"), "passwd");
        assert_eq!(sanitize_download_filename(r"C:\Users\alice\export.tsv"), "export.tsv");
        assert_eq!(sanitize_download_filename("/var/tmp/results.tar.gz"), "results.tar.gz");
        assert_eq!(sanitize_download_filename(".."), "download");
        assert_eq!(sanitize_download_filename("."), "download");
        assert_eq!(sanitize_download_filename(""), "download");
        assert_eq!(sanitize_download_filename("   "), "download");
        assert_eq!(sanitize_download_filename("..."), "download");
        assert_eq!(sanitize_download_filename("..hidden.csv"), "hidden.csv");
        assert_eq!(sanitize_download_filename("bad\0name\n.txt"), "badname.txt");
    }

    #[test]
    fn unique_download_path_deduplicates_existing_files_without_overwriting() {
        let dir = make_temp_dir("bms-tauri-downloads");

        let p0 = unique_download_path(&dir, "export.csv");
        assert_eq!(p0, dir.join("export.csv"));
        fs::write(&p0, "v0").unwrap();

        let p1 = unique_download_path(&dir, "export.csv");
        assert_eq!(p1, dir.join("export (1).csv"));
        fs::write(&p1, "v1").unwrap();

        let p2 = unique_download_path(&dir, "export.csv");
        assert_eq!(p2, dir.join("export (2).csv"));

        // Multi-dot filenames preserve stem dots before counter.
        let m0 = unique_download_path(&dir, "sample.v1.2.csv");
        fs::write(&m0, "m0").unwrap();
        let m1 = unique_download_path(&dir, "sample.v1.2.csv");
        assert_eq!(m1, dir.join("sample.v1.2 (1).csv"));

        // Extensionless filenames append counter cleanly.
        let n0 = unique_download_path(&dir, "README");
        fs::write(&n0, "n0").unwrap();
        let n1 = unique_download_path(&dir, "README");
        assert_eq!(n1, dir.join("README (1)"));

        // Path traversal is stripped and constrained strictly inside `dir`.
        let safe = unique_download_path(&dir, "../../etc/export.csv");
        assert_eq!(safe.parent(), Some(dir.as_path()));
        assert_eq!(safe, dir.join("export (2).csv"));

        let _ = fs::remove_dir_all(&dir);
    }
}
