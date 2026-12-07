use std::fs;
use std::io;
use std::path::Path;

use base64::engine::general_purpose::STANDARD as BASE64_STANDARD;
use base64::Engine;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::policy;

pub const STORAGE_DIR_NAME: &str = "bms-ui-bundles";
pub const ACTIVE_DIR_NAME: &str = "active";
pub const STAGING_DIR_NAME: &str = "staging";
pub const PREVIOUS_DIR_NAME: &str = "previous";
pub const DESCRIPTOR_FILE_NAME: &str = "descriptor.json";
pub const BASE_PATH: &str = "https://bmsui.localhost/active/";

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct BmsUiBundleFile {
    pub path: String,
    #[serde(default)]
    pub mime_type: Option<String>,
    #[serde(default)]
    pub data_base64: Option<String>,
    #[serde(default)]
    pub contents_base64: Option<String>,
    #[serde(default)]
    pub sha256: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct BmsUiBundleStatus {
    pub installed: bool,
    pub base_path: String,
    pub bundles_root: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub descriptor: Option<Value>,
}

fn validate_descriptor(descriptor: &Value) -> Result<(), String> {
    let obj = descriptor
        .as_object()
        .ok_or_else(|| "descriptor must be a JSON object".to_string())?;
    let version = obj
        .get("version")
        .and_then(Value::as_str)
        .map(str::trim)
        .unwrap_or("");
    if version.is_empty() {
        return Err("descriptor.version must be a non-empty string".to_string());
    }
    Ok(())
}

fn read_valid_descriptor(path: &Path) -> Option<Value> {
    let raw = fs::read_to_string(path).ok()?;
    let value: Value = serde_json::from_str(&raw).ok()?;
    validate_descriptor(&value).ok()?;
    Some(value)
}

fn remove_path_if_exists(path: &Path) -> Result<(), String> {
    match fs::symlink_metadata(path) {
        Ok(meta) => {
            if meta.is_dir() {
                fs::remove_dir_all(path)
                    .map_err(|err| format!("Failed to remove directory '{}': {err}", path.display()))
            } else {
                fs::remove_file(path)
                    .map_err(|err| format!("Failed to remove file '{}': {err}", path.display()))
            }
        }
        Err(err) if err.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(err) => Err(format!(
            "Failed to inspect path '{}': {err}",
            path.display()
        )),
    }
}

fn decode_file_payload(file: &BmsUiBundleFile, rel_path: &str) -> Result<Vec<u8>, String> {
    let raw_b64 = file
        .data_base64
        .as_deref()
        .filter(|s| !s.trim().is_empty())
        .or_else(|| {
            file.contents_base64
                .as_deref()
                .filter(|s| !s.trim().is_empty())
        })
        .ok_or_else(|| format!("Downloaded file '{rel_path}' is missing base64 payload data"))?;

    let compact: String = raw_b64
        .chars()
        .filter(|c| !c.is_ascii_whitespace())
        .collect();
    if compact.is_empty() {
        return Err(format!(
            "Downloaded file '{rel_path}' is missing base64 payload data"
        ));
    }

    BASE64_STANDARD
        .decode(&compact)
        .map_err(|err| format!("Invalid base64 payload for '{rel_path}': {err}"))
}

fn stage_bundle_files(
    staging_dir: &Path,
    descriptor: &Value,
    files: &[BmsUiBundleFile],
) -> Result<(), String> {
    let descriptor_bytes = serde_json::to_vec(descriptor)
        .map_err(|err| format!("Failed to serialize UI bundle descriptor: {err}"))?;
    fs::write(staging_dir.join(DESCRIPTOR_FILE_NAME), descriptor_bytes)
        .map_err(|err| format!("Failed to write staged {DESCRIPTOR_FILE_NAME}: {err}"))?;

    for file in files {
        let rel_path = policy::sanitize_bundle_relative_path(&file.path)?;
        let bytes = decode_file_payload(file, &rel_path)?;

        if let Some(expected_sha256) = file.sha256.as_deref() {
            if !expected_sha256.trim().is_empty() {
                policy::verify_sha256(&bytes, expected_sha256)?;
            }
        }

        if rel_path == DESCRIPTOR_FILE_NAME {
            // Preserve the validated descriptor argument as authoritative while
            // still verifying any bundled descriptor.json payload and SHA-256 above.
            continue;
        }

        let destination = staging_dir.join(&rel_path);
        if let Some(parent) = destination.parent() {
            fs::create_dir_all(parent).map_err(|err| {
                format!("Failed to create parent directory for '{rel_path}': {err}")
            })?;
        }
        fs::write(&destination, &bytes)
            .map_err(|err| format!("Failed to write staged file '{rel_path}': {err}"))?;
    }

    Ok(())
}

fn swap_staging_into_active_with<F>(root: &Path, promote: F) -> Result<(), String>
where
    F: FnOnce(&Path, &Path) -> io::Result<()>,
{
    let staging_dir = root.join(STAGING_DIR_NAME);
    let active_dir = root.join(ACTIVE_DIR_NAME);
    let previous_dir = root.join(PREVIOUS_DIR_NAME);

    remove_path_if_exists(&previous_dir)?;

    let had_active = active_dir.exists();
    if had_active {
        fs::rename(&active_dir, &previous_dir).map_err(|err| {
            format!("Failed to back up active UI bundle before swap: {err}")
        })?;
    }

    if let Err(promote_err) = promote(&staging_dir, &active_dir) {
        if had_active {
            if let Err(rollback_err) = fs::rename(&previous_dir, &active_dir) {
                let _ = remove_path_if_exists(&staging_dir);
                return Err(format!(
                    "Failed to promote staged UI bundle ({promote_err}) and failed to roll back previous bundle ({rollback_err})"
                ));
            }
        }
        let _ = remove_path_if_exists(&staging_dir);
        return Err(format!(
            "Failed to promote staged UI bundle into active slot: {promote_err}"
        ));
    }

    let _ = remove_path_if_exists(&previous_dir);
    Ok(())
}

/// Inspect the installed OTA UI bundle status under `root`.
pub fn get_status(root: &Path) -> BmsUiBundleStatus {
    let descriptor_path = root.join(ACTIVE_DIR_NAME).join(DESCRIPTOR_FILE_NAME);
    let descriptor = read_valid_descriptor(&descriptor_path);
    BmsUiBundleStatus {
        installed: descriptor.is_some(),
        base_path: BASE_PATH.to_string(),
        bundles_root: root.to_string_lossy().into_owned(),
        descriptor,
    }
}

/// Stage, verify, and atomically activate an OTA UI bundle under `root`.
pub fn install_bundle(
    root: &Path,
    descriptor: Value,
    files: Vec<BmsUiBundleFile>,
) -> Result<BmsUiBundleStatus, String> {
    install_bundle_with_promoter(root, descriptor, files, |from, to| fs::rename(from, to))
}

fn install_bundle_with_promoter<F>(
    root: &Path,
    descriptor: Value,
    files: Vec<BmsUiBundleFile>,
    promote: F,
) -> Result<BmsUiBundleStatus, String>
where
    F: FnOnce(&Path, &Path) -> io::Result<()>,
{
    validate_descriptor(&descriptor)?;
    if files.is_empty() {
        return Err("installBundle requires at least one file".to_string());
    }

    fs::create_dir_all(root)
        .map_err(|err| format!("Failed to create UI bundles root '{}': {err}", root.display()))?;

    let staging_dir = root.join(STAGING_DIR_NAME);
    remove_path_if_exists(&staging_dir)?;
    fs::create_dir_all(&staging_dir).map_err(|err| {
        format!(
            "Failed to create UI bundle staging dir '{}': {err}",
            staging_dir.display()
        )
    })?;

    if let Err(err) = stage_bundle_files(&staging_dir, &descriptor, &files) {
        let _ = remove_path_if_exists(&staging_dir);
        return Err(err);
    }

    swap_staging_into_active_with(root, promote)?;
    Ok(get_status(root))
}

/// Remove active, staging, and previous OTA UI bundle directories under `root`.
pub fn clear_bundle(root: &Path) -> Result<BmsUiBundleStatus, String> {
    remove_path_if_exists(&root.join(ACTIVE_DIR_NAME))?;
    remove_path_if_exists(&root.join(STAGING_DIR_NAME))?;
    remove_path_if_exists(&root.join(PREVIOUS_DIR_NAME))?;
    Ok(get_status(root))
}

/// Determine the HTTP Content-Type header for a UI bundle asset path.
pub fn mime_type_for_path(path: &str) -> &'static str {
    let clean = path.split(['?', '#']).next().unwrap_or(path);
    let ext = Path::new(clean)
        .extension()
        .and_then(|value| value.to_str())
        .map(str::to_ascii_lowercase);

    match ext.as_deref() {
        Some("js" | "mjs") => "application/javascript; charset=utf-8",
        Some("css") => "text/css; charset=utf-8",
        Some("html") => "text/html; charset=utf-8",
        Some("json") => "application/json; charset=utf-8",
        Some("wasm") => "application/wasm",
        Some("svg") => "image/svg+xml; charset=utf-8",
        Some("png") => "image/png",
        Some("jpg" | "jpeg") => "image/jpeg",
        Some("webp") => "image/webp",
        Some("woff2") => "font/woff2",
        Some("woff") => "font/woff",
        Some("ttf") => "font/ttf",
        _ => "application/octet-stream",
    }
}

/// Read an active OTA UI bundle asset for the `bmsui` custom URI scheme protocol.
/// Returns `Err(400)` for invalid/traversal paths and `Err(404)` when missing.
pub fn read_protocol_asset(root: &Path, request_path: &str) -> Result<(Vec<u8>, &'static str), u16> {
    let without_query = request_path.split(['?', '#']).next().unwrap_or(request_path);
    let stripped = without_query.trim_start_matches('/');
    let candidate = if stripped.is_empty() || stripped == ACTIVE_DIR_NAME || stripped == "active/" {
        "active/index.html"
    } else {
        stripped
    };

    let mut rel_path = policy::sanitize_bundle_relative_path(candidate).map_err(|_| 400u16)?;
    if rel_path == ACTIVE_DIR_NAME {
        rel_path = "active/index.html".to_string();
    }
    if !rel_path.starts_with("active/") {
        return Err(404);
    }

    let active_root = fs::canonicalize(root.join(ACTIVE_DIR_NAME)).map_err(|_| 404u16)?;
    let full_path = root.join(&rel_path);
    let canonical_target = fs::canonicalize(&full_path).map_err(|_| 404u16)?;
    if !canonical_target.starts_with(&active_root) {
        return Err(400);
    }
    if !canonical_target.is_file() {
        return Err(404);
    }

    let bytes = fs::read(&canonical_target).map_err(|_| 404u16)?;
    Ok((bytes, mime_type_for_path(&rel_path)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicU64, Ordering};

    static TEST_COUNTER: AtomicU64 = AtomicU64::new(0);

    struct TempBundleRoot {
        path: PathBuf,
    }

    impl TempBundleRoot {
        fn new(label: &str) -> Self {
            let id = TEST_COUNTER.fetch_add(1, Ordering::Relaxed);
            let path = std::env::temp_dir().join(format!(
                "bms-ui-bundle-test-{label}-{}-{id}",
                std::process::id()
            ));
            let _ = fs::remove_dir_all(&path);
            fs::create_dir_all(&path).expect("create temp test dir");
            Self { path }
        }

        fn path(&self) -> &Path {
            &self.path
        }
    }

    impl Drop for TempBundleRoot {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.path);
        }
    }

    fn make_file(path: &str, content: &[u8], with_sha: bool) -> BmsUiBundleFile {
        BmsUiBundleFile {
            path: path.to_string(),
            mime_type: None,
            data_base64: Some(BASE64_STANDARD.encode(content)),
            contents_base64: None,
            sha256: if with_sha {
                Some(policy::sha256_hex(content))
            } else {
                None
            },
        }
    }

    #[test]
    fn status_is_uninstalled_for_empty_or_invalid_descriptor() {
        let tmp = TempBundleRoot::new("empty-status");
        let status = get_status(tmp.path());
        assert!(!status.installed);
        assert_eq!(status.base_path, BASE_PATH);
        assert_eq!(status.descriptor, None);

        let active = tmp.path().join(ACTIVE_DIR_NAME);
        fs::create_dir_all(&active).unwrap();
        fs::write(active.join(DESCRIPTOR_FILE_NAME), r#"{"version":"   "}"#).unwrap();
        assert!(!get_status(tmp.path()).installed);

        fs::write(active.join(DESCRIPTOR_FILE_NAME), r#"["not-an-object"]"#).unwrap();
        assert!(!get_status(tmp.path()).installed);

        fs::write(active.join(DESCRIPTOR_FILE_NAME), "{corrupt json").unwrap();
        assert!(!get_status(tmp.path()).installed);
    }

    #[test]
    fn install_bundle_writes_assets_accepts_contents_base64_and_verifies_sha256() {
        let tmp = TempBundleRoot::new("install-ok");
        let js_bytes = b"console.log('bms v1');";
        let css_bytes = b"body { background: #020617; }";
        let html_bytes = b"<!doctype html><html><body>BMS</body></html>";

        let descriptor = json!({
            "version": "2026.12.07-01",
            "shellApiVersion": 1,
            "entryJs": ["assets/index.js"],
            "entryCss": ["assets/index.css"]
        });

        let files = vec![
            make_file("assets/index.js", js_bytes, true),
            BmsUiBundleFile {
                path: "assets/index.css".to_string(),
                mime_type: Some("text/css".to_string()),
                data_base64: None,
                contents_base64: Some(BASE64_STANDARD.encode(css_bytes)),
                sha256: Some(policy::sha256_hex(css_bytes).to_uppercase()),
            },
            make_file("index.html", html_bytes, false),
        ];

        let status = install_bundle(tmp.path(), descriptor.clone(), files).expect("install ok");
        assert!(status.installed);
        assert_eq!(status.base_path, "https://bmsui.localhost/active/");
        assert_eq!(status.descriptor, Some(descriptor));
        assert!(!tmp.path().join(STAGING_DIR_NAME).exists());
        assert!(!tmp.path().join(PREVIOUS_DIR_NAME).exists());

        let (read_js, js_mime) =
            read_protocol_asset(tmp.path(), "/active/assets/index.js").expect("read js");
        assert_eq!(read_js, js_bytes);
        assert_eq!(js_mime, "application/javascript; charset=utf-8");

        let (read_css, css_mime) =
            read_protocol_asset(tmp.path(), "/active/assets/index.css?v=1").expect("read css");
        assert_eq!(read_css, css_bytes);
        assert_eq!(css_mime, "text/css; charset=utf-8");

        for root_path in ["", "/", "active", "/active", "/active/"] {
            let (read_html, html_mime) =
                read_protocol_asset(tmp.path(), root_path).expect("read index fallback");
            assert_eq!(read_html, html_bytes);
            assert_eq!(html_mime, "text/html; charset=utf-8");
        }
    }

    #[test]
    fn install_bundle_rejects_bad_sha256_without_clobbering_active_bundle() {
        let tmp = TempBundleRoot::new("sha-fail");
        let v1_descriptor = json!({ "version": "1.0.0", "entryJs": ["assets/app.js"] });
        install_bundle(
            tmp.path(),
            v1_descriptor.clone(),
            vec![make_file("assets/app.js", b"v1", true)],
        )
        .expect("v1 install");

        let v2_descriptor = json!({ "version": "2.0.0", "entryJs": ["assets/app.js"] });
        let tampered = BmsUiBundleFile {
            path: "assets/app.js".to_string(),
            mime_type: None,
            data_base64: Some(BASE64_STANDARD.encode(b"tampered")),
            contents_base64: None,
            sha256: Some(policy::sha256_hex(b"expected-v2")),
        };

        let err = install_bundle(tmp.path(), v2_descriptor, vec![tampered])
            .expect_err("SHA-256 mismatch must fail");
        assert!(err.contains("SHA-256 mismatch"), "unexpected error: {err}");

        let status = get_status(tmp.path());
        assert!(status.installed);
        assert_eq!(status.descriptor, Some(v1_descriptor));
        let (bytes, _) = read_protocol_asset(tmp.path(), "/active/assets/app.js").unwrap();
        assert_eq!(bytes, b"v1");
        assert!(!tmp.path().join(STAGING_DIR_NAME).exists());
    }

    #[test]
    fn install_bundle_rolls_back_previous_active_bundle_if_promote_fails() {
        let tmp = TempBundleRoot::new("rollback");
        let v1_descriptor = json!({ "version": "1.0.0", "entryJs": ["assets/app.js"] });
        install_bundle(
            tmp.path(),
            v1_descriptor.clone(),
            vec![make_file("assets/app.js", b"v1-good", true)],
        )
        .expect("v1 install");

        let v2_descriptor = json!({ "version": "2.0.0", "entryJs": ["assets/app.js"] });
        let err = install_bundle_with_promoter(
            tmp.path(),
            v2_descriptor,
            vec![make_file("assets/app.js", b"v2-new", true)],
            |_from, _to| Err(io::Error::other("simulated rename failure")),
        )
        .expect_err("simulated promote failure must fail");
        assert!(
            err.contains("simulated rename failure"),
            "unexpected error: {err}"
        );

        let status = get_status(tmp.path());
        assert!(status.installed);
        assert_eq!(status.descriptor, Some(v1_descriptor));
        let (bytes, _) = read_protocol_asset(tmp.path(), "/active/assets/app.js").unwrap();
        assert_eq!(bytes, b"v1-good");
        assert!(!tmp.path().join(PREVIOUS_DIR_NAME).exists());
        assert!(!tmp.path().join(STAGING_DIR_NAME).exists());
    }

    #[test]
    fn install_bundle_rejects_traversal_and_invalid_inputs() {
        let tmp = TempBundleRoot::new("invalid");
        let valid_descriptor = json!({ "version": "1.0.0" });

        assert!(install_bundle(tmp.path(), json!("not-object"), vec![make_file("a.js", b"x", false)]).is_err());
        assert!(install_bundle(tmp.path(), json!({ "version": "  " }), vec![make_file("a.js", b"x", false)]).is_err());
        assert!(install_bundle(tmp.path(), valid_descriptor.clone(), vec![]).is_err());

        let err = install_bundle(
            tmp.path(),
            valid_descriptor.clone(),
            vec![make_file("../escape.js", b"evil", false)],
        )
        .expect_err("traversal must fail");
        assert!(err.contains("Path traversal"), "unexpected error: {err}");

        let missing_payload = BmsUiBundleFile {
            path: "assets/empty.js".to_string(),
            mime_type: None,
            data_base64: None,
            contents_base64: None,
            sha256: None,
        };
        assert!(install_bundle(tmp.path(), valid_descriptor, vec![missing_payload]).is_err());
        assert!(!get_status(tmp.path()).installed);
    }

    #[test]
    fn clear_bundle_removes_active_staging_and_previous() {
        let tmp = TempBundleRoot::new("clear");
        let descriptor = json!({ "version": "1.0.0" });
        install_bundle(
            tmp.path(),
            descriptor,
            vec![make_file("assets/app.js", b"hello", true)],
        )
        .expect("install ok");

        fs::create_dir_all(tmp.path().join(STAGING_DIR_NAME)).unwrap();
        fs::create_dir_all(tmp.path().join(PREVIOUS_DIR_NAME)).unwrap();

        let status = clear_bundle(tmp.path()).expect("clear ok");
        assert!(!status.installed);
        assert_eq!(status.descriptor, None);
        assert!(!tmp.path().join(ACTIVE_DIR_NAME).exists());
        assert!(!tmp.path().join(STAGING_DIR_NAME).exists());
        assert!(!tmp.path().join(PREVIOUS_DIR_NAME).exists());
    }

    #[test]
    fn protocol_asset_rejects_traversal_missing_and_non_active_slots() {
        let tmp = TempBundleRoot::new("protocol");
        install_bundle(
            tmp.path(),
            json!({ "version": "1.0.0" }),
            vec![make_file("assets/app.js", b"ok", true)],
        )
        .expect("install ok");

        fs::create_dir_all(tmp.path().join(STAGING_DIR_NAME)).unwrap();
        fs::write(tmp.path().join(STAGING_DIR_NAME).join("secret.js"), b"staged").unwrap();

        assert_eq!(
            read_protocol_asset(tmp.path(), "/active/../../etc/passwd"),
            Err(400)
        );
        assert_eq!(read_protocol_asset(tmp.path(), "/../secret"), Err(400));
        assert_eq!(
            read_protocol_asset(tmp.path(), "/active/missing.js"),
            Err(404)
        );
        assert_eq!(
            read_protocol_asset(tmp.path(), "/staging/secret.js"),
            Err(404)
        );
        assert_eq!(
            read_protocol_asset(tmp.path(), "/active/assets"),
            Err(404)
        );
    }

    #[test]
    fn mime_types_cover_all_web_asset_extensions() {
        assert_eq!(mime_type_for_path("app.js"), "application/javascript; charset=utf-8");
        assert_eq!(mime_type_for_path("chunk.MJS"), "application/javascript; charset=utf-8");
        assert_eq!(mime_type_for_path("main.css"), "text/css; charset=utf-8");
        assert_eq!(mime_type_for_path("index.html"), "text/html; charset=utf-8");
        assert_eq!(mime_type_for_path("descriptor.json"), "application/json; charset=utf-8");
        assert_eq!(mime_type_for_path("viewer.wasm"), "application/wasm");
        assert_eq!(mime_type_for_path("logo.svg"), "image/svg+xml; charset=utf-8");
        assert_eq!(mime_type_for_path("icon.png"), "image/png");
        assert_eq!(mime_type_for_path("photo.jpg"), "image/jpeg");
        assert_eq!(mime_type_for_path("photo.jpeg"), "image/jpeg");
        assert_eq!(mime_type_for_path("hero.webp"), "image/webp");
        assert_eq!(mime_type_for_path("inter.woff2"), "font/woff2");
        assert_eq!(mime_type_for_path("inter.woff"), "font/woff");
        assert_eq!(mime_type_for_path("inter.ttf"), "font/ttf");
        assert_eq!(mime_type_for_path("archive.bin"), "application/octet-stream");
        assert_eq!(mime_type_for_path("README"), "application/octet-stream");
    }
}
