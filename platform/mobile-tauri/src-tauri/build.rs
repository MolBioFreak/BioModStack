fn main() {
    // Ensure gitignored frontendDist exists on fresh checkouts so `cargo test`
    // and `cargo clippy` succeed before `scripts/stage-www.mjs` populates it.
    let _ = std::fs::create_dir_all("../www");
    tauri_build::build()
}

