use sha2::{Digest, Sha256};
use url::Url;

/// Sanitize a relative UI bundle asset path, rejecting traversal or absolute escapes.
pub fn sanitize_bundle_relative_path(raw: &str) -> Result<String, String> {
    let normalized = raw.replace('\\', "/");
    let trimmed = normalized.trim().trim_start_matches('/');
    if trimmed.is_empty() {
        return Err("Bundle asset path is empty".to_string());
    }
    let mut parts: Vec<&str> = Vec::new();
    for segment in trimmed.split('/') {
        if segment.is_empty() || segment == "." {
            continue;
        }
        if segment == ".." {
            return Err(format!("Path traversal rejected in bundle path: {raw}"));
        }
        if segment.chars().any(|c| c.is_control()) {
            return Err(format!("Control character rejected in bundle path: {raw}"));
        }
        parts.push(segment);
    }
    if parts.is_empty() {
        return Err("Bundle asset path resolves to empty".to_string());
    }
    Ok(parts.join("/"))
}

/// Validate an exact HTTPS API/origin URL (no userinfo, query, fragment, or placeholder host).
pub fn validate_mobile_origin(raw: &str) -> Result<String, String> {
    let parsed = Url::parse(raw.trim()).map_err(|err| format!("Invalid origin '{raw}': {err}"))?;
    if parsed.scheme() != "https" {
        return Err(format!("Mobile origin must use https:// (got '{}')", parsed.scheme()));
    }
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err("Mobile origin must not contain credentials".to_string());
    }
    if parsed.query().is_some() || parsed.fragment().is_some() {
        return Err("Mobile origin must not contain query or fragment".to_string());
    }
    if parsed.path() != "/" && !parsed.path().is_empty() {
        return Err("Mobile origin must not contain a path".to_string());
    }
    let host = parsed
        .host_str()
        .ok_or_else(|| "Mobile origin missing host".to_string())?
        .to_ascii_lowercase();
    if host.ends_with(".example.ts.net") || host == "node.example.ts.net" {
        return Err(format!("Refusing placeholder origin host '{host}'"));
    }
    Ok(parsed.origin().ascii_serialization())
}

/// Compute lowercase hex SHA-256 of bytes.
pub fn sha256_hex(bytes: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    let digest = hasher.finalize();
    digest.iter().map(|b| format!("{b:02x}")).collect()
}

/// Verify optional expected hex SHA-256 against bytes (case-insensitive).
pub fn verify_sha256(bytes: &[u8], expected_hex: &str) -> Result<(), String> {
    let expected = expected_hex.trim().to_ascii_lowercase();
    if expected.len() != 64 || !expected.chars().all(|c| c.is_ascii_hexdigit()) {
        return Err(format!("Malformed SHA-256 digest: '{expected_hex}'"));
    }
    let actual = sha256_hex(bytes);
    if actual != expected {
        return Err(format!("SHA-256 mismatch: expected {expected}, got {actual}"));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sanitizes_bundle_paths_and_rejects_traversal() {
        assert_eq!(sanitize_bundle_relative_path("/assets/./app.js").unwrap(), "assets/app.js");
        assert_eq!(sanitize_bundle_relative_path("assets\\main.css").unwrap(), "assets/main.css");
        assert!(sanitize_bundle_relative_path("../secret").is_err());
        assert!(sanitize_bundle_relative_path("assets/../../etc/passwd").is_err());
        assert!(sanitize_bundle_relative_path("   ").is_err());
    }

    #[test]
    fn validates_exact_https_mobile_origin() {
        assert_eq!(validate_mobile_origin("https://bms.example.org").unwrap(), "https://bms.example.org");
        assert_eq!(validate_mobile_origin("https://bms.example.org:8443/").unwrap(), "https://bms.example.org:8443");
        assert!(validate_mobile_origin("http://bms.example.org").is_err());
        assert!(validate_mobile_origin("https://node.example.ts.net").is_err());
        assert!(validate_mobile_origin("https://bms.example.org/api").is_err());
        assert!(validate_mobile_origin("https://user@bms.example.org").is_err());
    }

    #[test]
    fn verifies_sha256_digests() {
        let digest = sha256_hex(b"biomodstack");
        assert_eq!(digest.len(), 64);
        assert!(verify_sha256(b"biomodstack", &digest.to_uppercase()).is_ok());
        assert!(verify_sha256(b"tampered", &digest).is_err());
        assert!(verify_sha256(b"biomodstack", "not-a-hash").is_err());
    }
}

