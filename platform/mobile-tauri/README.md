# BioModStack Mobile Shell (Tauri v2 / Android)

Thin Android client for BioModStack built with **Rust + Tauri v2** (`org.biomodstack.mobile`).
Like the desktop shell and legacy Cordova wrapper, this app is a **client, not a supervisor**: it renders the BioModStack workbench and communicates with the managed API / Tailnet control plane, without owning a second API, workflow scheduler, or robot runtime.

## Architecture

### 1. Rust Core & OTA UI Bundle Store (`src-tauri/src/`)

- **`ui_bundle.rs` & `policy.rs`**: Pure Rust OTA UI bundle manager storing downloaded frontend bundles under `<app_data_dir>/bms-ui-bundles` (`active/`, `staging/`, `previous/`).
  - Validates descriptor objects (requires non-empty `version`), rejects path traversal and control characters via `policy::sanitize_bundle_relative_path`, decodes `dataBase64` / `contentsBase64`, and verifies optional per-file `sha256` digests via `policy::verify_sha256`.
  - Promotes bundles atomically (`active/` → `previous/`, `staging/` → `active/`) and restores `previous/` automatically if promotion fails.
- **Custom `bmsui` URI Scheme Protocol (`lib.rs`)**:
  - Registered via `.register_uri_scheme_protocol("bmsui", ...)` and exposed at `https://bmsui.localhost/active/`.
  - Serves only files inside `active/` with explicit `Content-Type` headers, `Cache-Control: no-store`, `Access-Control-Allow-Origin: *` for ES module loading, and `204 No Content` responses for `OPTIONS` preflight requests.
- **Tauri IPC Commands (`lib.rs`)**:
  - `bms_mobile_shell_info`: returns shell identity (`tauri-mobile-v2`, version, `org.biomodstack.mobile`).
  - `bms_ui_bundle_status`: inspects `active/descriptor.json` and reports bundle install state and `basePath`.
  - `bms_ui_bundle_install`: stages, verifies, and atomically activates a downloaded UI bundle on a blocking worker thread.
  - `bms_ui_bundle_clear`: removes `active/`, `staging/`, and `previous/` and reverts to the bundled UI.

### 2. WebView Bridge & Asset Staging (`src-tauri/src/bridge.js`, `scripts/stage-www.mjs`)

- `scripts/stage-www.mjs` reuses the pure HTML/CSS/runtime/preflight builders from `platform/mobile-cordova/scripts/prepare-bms-assets.mjs` to populate `platform/mobile-tauri/www/` without modifying `platform/mobile-cordova/`.
- `src-tauri/src/bridge.js` is copied to `www/cordova.js` so the existing shell script load order works verbatim:
  - Sets `window.__BMS_TAURI_MOBILE__ = true` so the frontend diagnostics menu reports **`APK/Tauri mobile shell`** (it intentionally does **not** set desktop `window.biomodstack`).
  - Exposes `window.cordova` (`platformId: 'android'`, `version: 'tauri-2'`, `plugins.bmsUiBundle`, `exec`) delegating `getStatus`, `installBundle`, and `clearBundle` to `window.__TAURI_INTERNALS__.invoke(...)`.
  - Dispatches `deviceready` once the DOM is ready and handles late `deviceready` listeners asynchronously.

### 3. Deterministic Android Overlay (`android-overlay/`, `scripts/apply-android-overlay.py`)

`scripts/apply-android-overlay.py` overlays BioModStack's native Android customizations onto Tauri's generated `src-tauri/gen/android/` project:

- **`MainActivity.kt`**: enables Android 15 (target SDK 35) edge-to-edge native window insets, configures WebView zoom/viewport settings, and attaches the `BmsAndroidUpdater` `WebMessageListener` restricted to trusted local shell origins (`https://tauri.localhost`, `http://tauri.localhost`, `https://localhost`).
- **`apkupdate/` (`BmsApkUpdater.kt`, `ApkUpdatePolicy.kt`, `BmsApkFileProvider.kt`)**: same-origin HTTPS native APK updater verifying manifest metadata, package ID, signing certificate SHA-256, monotonic `versionCode`, `minSdk`, byte size, and APK SHA-256 before opening Android's user-approved package installer.
- **`bms-android-app.gradle.kts`**: pins SDK 35 / Build Tools `35.0.0`, stamps `BuildConfig.BMS_API_ORIGIN`, wires Tauri's Rust build tasks, and configures `debug`, `bmsInternalUpdate`, and `release` build types.
- **Branded resources & network security configs**: adaptive launcher mipmaps, splash theme, and per-variant `network_security_config.xml`.

## Prerequisites

- Rust toolchain with Android targets installed (`aarch64-linux-android`, `armv7-linux-androideabi`, `x86_64-linux-android`, `i686-linux-android`) and `tauri-cli` (`cargo tauri`).
- Android SDK with platform `android-35`, Build Tools `35.0.0`, and Android NDK (`ANDROID_HOME` and `NDK_HOME` exported).
- Java 17+ (`JAVA_HOME`) for Gradle builds.
- Node.js + `pnpm` workspace dependencies installed when building bundled frontend assets.

## Build Commands

Run commands from the repository root.

### 1. Prepare runtime configuration

- For local emulator development, use `platform/mobile-tauri/mobile.runtime.emulator.json` (`apiBaseUrl: http://10.0.2.2:8000`).
- For Tailnet / phone / internal-update / release builds, copy `platform/mobile-tauri/mobile.runtime.example.json` to a gitignored local config such as `platform/mobile-tauri/mobile.runtime.phone.local.json` and set your exact HTTPS Tailnet origin (placeholder `.example.ts.net` hosts are rejected for non-debug variants).

### 2. Stage web assets

```bash
node platform/mobile-tauri/scripts/stage-www.mjs \
  --config platform/mobile-tauri/mobile.runtime.emulator.json
```

### 3. Initialize (once) and apply the Android overlay

```bash
# Generate src-tauri/gen/android if not already present
(cd platform/mobile-tauri && cargo tauri android init --ci)

# Apply BioModStack overlay (variant: debug | internal-update | release)
python3 platform/mobile-tauri/scripts/apply-android-overlay.py \
  --config platform/mobile-tauri/mobile.runtime.emulator.json \
  --variant debug
```

### 4. Build APK

From `platform/mobile-tauri/src-tauri/gen/android/`:

```bash
# Debug APK (emulator / local USB testing)
./gradlew assembleUniversalDebug

# Non-debuggable internal-update APK (requires --variant internal-update + real HTTPS origin)
./gradlew assembleUniversalBmsInternalUpdate

# Production release APK (requires --variant release + signing env vars below)
./gradlew assembleUniversalRelease
```

Architecture-specific tasks (e.g., `assembleArm64Debug`, `assembleX86_64Debug`) can be used for faster iteration on a single ABI.

## Local Validation

```bash
# Rust unit tests (policy, OTA bundle store, rollback, protocol handler, bridge parity)
cargo test --locked --manifest-path platform/mobile-tauri/src-tauri/Cargo.toml

# Zero-warning Clippy lint across all targets
cargo clippy --manifest-path platform/mobile-tauri/src-tauri/Cargo.toml --all-targets -- -D warnings

# Android aarch64 cross-compile check
cargo check --locked --target aarch64-linux-android \
  --manifest-path platform/mobile-tauri/src-tauri/Cargo.toml

# WebView bridge syntax check
node --check platform/mobile-tauri/src-tauri/src/bridge.js

# Android JVM unit tests (MainActivityBridgeTest, ApkUpdatePolicyTest)
(cd platform/mobile-tauri/src-tauri/gen/android && ./gradlew testArm64DebugUnitTest)

# Frontend TypeScript + diagnostics unit tests
(cd platform/frontend && pnpm exec tsc -p tsconfig.app.json --noEmit && \
  pnpm exec vitest run --config vitest.md.config.ts --configLoader runner \
    tests/vitest/desktopShellDiagnostics.test.tsx)
```

## Android Emulator Verification

1. Start an Android API 35 AVD (`emulator -avd <avd_name>`) and wait for `adb wait-for-device`.
2. Stage web assets with `mobile.runtime.emulator.json`, apply the overlay with `--variant debug`, and build `assembleUniversalDebug` (or `assembleX86_64Debug` for x86_64 emulators).
3. Install and launch the APK:

   ```bash
   adb install -r platform/mobile-tauri/src-tauri/gen/android/app/build/outputs/apk/universal/debug/app-universal-debug.apk
   adb shell am start -n org.biomodstack.mobile/.MainActivity
   ```

4. Verify runtime behavior:
   - Check `adb logcat` for clean startup with no uncaught WebView/JNI/protocol errors.
   - Inspect the WebView via `chrome://inspect` to confirm:
     - `window.__BMS_TAURI_MOBILE__ === true` and `window.biomodstack === undefined`.
     - `window.cordova.version === 'tauri-2'` and `window.cordova.plugins.bmsUiBundle.getStatus()` resolves with `basePath: "https://bmsui.localhost/active/"`.
     - Diagnostics menu displays `Surface: APK/Tauri mobile shell` and hides the desktop launcher.
   - Exercise pre-flight connection checks, OTA UI bundle install (confirm assets load from `https://bmsui.localhost/active/`), and **Revert to bundled UI** (`clearBundle`).
   - Verify in-place upgrade over the previous internal-update APK (`versionCode 420` → `versionCode 421`) using `adb install -r` with a matching signer certificate.

## Signing & Upgrade Contract

- **Application identity**:
  - `applicationId` / `identifier`: `org.biomodstack.mobile`
  - `minSdkVersion`: `24`, `compileSdk` / `targetSdk`: `35`
  - `versionName`: `0.5.0`, `versionCode`: `421` (strictly greater than the prior Cordova internal-update artifact `0.4.20` / `versionCode 420` documented in [artifacts/android/README.md](../../artifacts/android/README.md)).
- **Two distinct update surfaces**:
  1. **UI bundle updates** replace only web assets stored in `<app_data_dir>/bms-ui-bundles` and served over `https://bmsui.localhost/active/`. They never replace the native APK.
  2. **Native APK updates** replace the Android shell only after `BmsApkUpdater` verifies same-origin HTTPS delivery, `package_id`, signing certificate SHA-256 parity with the installed app, strictly increasing `version_code`, `min_sdk`, byte length, and file SHA-256, followed by explicit Android user approval.
- **Build variants & signing rules**:
  - `debug`: debuggable build for local/emulator testing (`usesCleartextTraffic=true`, Android debug keystore). Must never be published to an update channel.
  - `bmsInternalUpdate`: non-debuggable (`isDebuggable = false`, `usesCleartextTraffic = false`), enforces a real non-placeholder HTTPS `apiBaseUrl`, and uses the durable internal-updater certificate lineage so existing test installations upgrade in place without uninstalling.
  - `release`: non-debuggable (`usesCleartextTraffic = false`), enforces a real HTTPS `apiBaseUrl`, and hard-fails Gradle execution unless all four release signing credentials are provided via environment variables or Gradle properties:
    - `BMS_ANDROID_KEYSTORE_PATH`
    - `BMS_ANDROID_KEYSTORE_PASSWORD`
    - `BMS_ANDROID_KEY_ALIAS`
    - `BMS_ANDROID_KEY_PASSWORD`
- **Repository hygiene**: Keep signing keystores, private runtime configs (`mobile.runtime.*.local.json`), generated `bms-origin.properties`, `src-tauri/target/`, `src-tauri/gen/`, staged `www/` builds, and ad-hoc APKs out of Git.
