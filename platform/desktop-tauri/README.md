# BioModStack Desktop Shell (Tauri v2)

Lightweight native desktop client for BioModStack built with **Rust + Tauri v2** (WebKitGTK 4.1 on Linux, with an Android-ready `lib.rs` crate layout for future `tauri android` migration).

## Architecture

BioModStack shells are **clients, not supervisors**.

`biomodstack-desktop` connects to the hosted BioModStack React UI (`http://127.0.0.1:18082/` for `dev`, or `http://127.0.0.1:18080/bms/` / configured container port for `container`) and delegates all lifecycle, tool, and backup actions through the canonical repository control-plane CLIs:

- `scripts/manage_desktop_services.py` (`status --json`, `start`, `stop`, `restart`, `restart-api`, `start-target`)
- `biomodstack_tools.py` (`list --json`)
- `scripts/bms_backup.py` (`backup`, `verify`)
- `scripts/launch_biomodstack_ui.py --panel` (GTK4/Libadwaita control panel)

## Build & Run

From the repository root:

```bash
# Build the release desktop binary (platform/desktop-tauri/src-tauri/target/release/biomodstack-desktop)
./start_ui.sh desktop-build

# Launch the desktop shell (defaults to active/dev lane, or specify --runtime dev|container)
./start_ui.sh desktop --runtime dev
./start_ui.sh desktop --runtime container
```

You can also launch the desktop app from:
- The **Desktop App** button in the GTK4 control panel (`./start_ui.sh launcher`)
- The **Launch Desktop App** button inside the top-left **Diagnostics** menu in the BMS web UI

## Security & Capabilities

- Tauri v2 capability allowlist (`src-tauri/capabilities/default.json`) grants IPC access **only** to the embedded local recovery page (`local: true`) and exact loopback BMS origins (`http://127.0.0.1:*/*`, `http://localhost:*/*`).
- All runtime actions, runtime modes, backup verbs, and filesystem reveal calls are validated against strict allowlists in Rust before spawning subprocesses.
- Window geometry, zoom factor (`[0.5, 2.5]`), hide-to-tray preference, and last runtime lane are persisted atomically to `$XDG_CONFIG_HOME/biomodstack/desktop_tauri_state.json`.

## Testing

```bash
cargo test --manifest-path platform/desktop-tauri/src-tauri/Cargo.toml
```

## Phase 2 Android Readiness

`src-tauri/Cargo.toml` defines `[lib] crate-type = ["staticlib", "cdylib", "rlib"]`, `src-tauri/src/lib.rs` exposes `#[cfg_attr(mobile, tauri::mobile_entry_point)] pub fn run()`, and desktop-only tray/menubar modules are gated behind `#[cfg(desktop)]`.
