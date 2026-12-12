#!/usr/bin/env python3
"""Deterministically overlay BioModStack Android customizations onto Tauri's gen/android."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

PLACEHOLDER_SUFFIX = ".example.ts.net"
SDK_VERSION = 35

ROOT_OVERLAY_START = "// BEGIN BMS SDK35 OVERLAY"
ROOT_OVERLAY_END = "// END BMS SDK35 OVERLAY"

ROOT_OVERLAY_BLOCK = f"""{ROOT_OVERLAY_START}
subprojects {{
    afterEvaluate {{
        extensions.findByType(com.android.build.api.dsl.LibraryExtension::class.java)?.apply {{
            compileSdk = {SDK_VERSION}
        }}
        configurations.configureEach {{
            resolutionStrategy {{
                force(
                    "androidx.webkit:webkit:1.12.1",
                    "androidx.appcompat:appcompat:1.7.0",
                    "androidx.activity:activity:1.9.3",
                    "androidx.activity:activity-ktx:1.9.3",
                    "androidx.lifecycle:lifecycle-process:2.8.7",
                    "androidx.lifecycle:lifecycle-runtime:2.8.7",
                    "androidx.lifecycle:lifecycle-runtime-ktx:2.8.7",
                    "androidx.lifecycle:lifecycle-common:2.8.7",
                    "androidx.lifecycle:lifecycle-common-jvm:2.8.7",
                    "androidx.core:core:1.15.0",
                    "androidx.core:core-ktx:1.15.0",
                )
            }}
        }}
    }}
}}
{ROOT_OVERLAY_END}
"""

APP_DEPENDENCIES_BLOCK = """dependencies {
    implementation("androidx.webkit:webkit:1.12.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.activity:activity-ktx:1.9.3")
    implementation("com.google.android.material:material:1.12.0")
    implementation("androidx.lifecycle:lifecycle-process:2.8.7")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
    androidTestImplementation("androidx.test.ext:junit:1.2.1")
    androidTestImplementation("androidx.test.espresso:espresso-core:3.5.1")
}"""


def parse_args(argv: list[str]) -> argparse.Namespace:
    script_dir = Path(__file__).resolve().parent
    default_project_dir = script_dir.parent
    parser = argparse.ArgumentParser(
        description="Apply BioModStack Android overlay onto Tauri src-tauri/gen/android."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to mobile runtime JSON config used to stamp bms-origin.properties.",
    )
    parser.add_argument(
        "--variant",
        choices=("debug", "internal-update", "release"),
        default="debug",
        help="Build variant (internal-update and release enforce a real HTTPS origin).",
    )
    parser.add_argument(
        "--project-dir",
        type=Path,
        default=default_project_dir,
        help="Path to platform/mobile-tauri (defaults to parent of scripts/).",
    )
    parser.add_argument(
        "--android-dir",
        type=Path,
        default=None,
        help="Path to generated Android project (defaults to <project-dir>/src-tauri/gen/android).",
    )
    return parser.parse_args(argv)


def resolve_bms_api_origin(config_path: Path | None, variant: str) -> str:
    if config_path is None:
        if variant in ("internal-update", "release"):
            raise ValueError(
                f"Variant '{variant}' requires --config with a real HTTPS apiBaseUrl."
            )
        return ""

    if not config_path.is_file():
        raise FileNotFoundError(f"Runtime config not found: {config_path}")

    raw = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Runtime config must be a JSON object: {config_path}")

    api_base_url = str(raw.get("apiBaseUrl", "")).strip()
    if not api_base_url:
        raise ValueError(f"Runtime config is missing apiBaseUrl: {config_path}")

    parsed = urlsplit(api_base_url)
    scheme = parsed.scheme.lower()
    if scheme != "https":
        if variant in ("internal-update", "release"):
            raise ValueError(
                f"Variant '{variant}' requires an exact HTTPS apiBaseUrl (got '{api_base_url}' in {config_path})."
            )
        return ""

    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
    ):
        raise ValueError(
            f"apiBaseUrl must be an exact HTTPS origin without path, query, fragment, or credentials (got '{api_base_url}')."
        )

    host = parsed.hostname.lower()
    if variant in ("internal-update", "release") and (
        host.endswith(PLACEHOLDER_SUFFIX) or host == "node.example.ts.net"
    ):
        raise ValueError(
            f"{config_path} still uses placeholder host '{host}'; copy mobile.runtime.example.json "
            "to a gitignored mobile.runtime.*.local.json file with your own HTTPS origin."
        )

    port = parsed.port
    if port is None or port == 443:
        return f"https://{host}"
    return f"https://{host}:{port}"


def copy_tree(src_root: Path, dst_root: Path) -> int:
    copied = 0
    for src_path in sorted(src_root.rglob("*")):
        if src_path.is_dir():
            continue
        rel = src_path.relative_to(src_root)
        dst_path = dst_root / rel
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_path, dst_path)
        copied += 1
    return copied


def patch_app_build_gradle(app_gradle_path: Path) -> None:
    text = app_gradle_path.read_text(encoding="utf-8")

    text, compile_count = re.subn(
        r"(^\s*compileSdk\s*=\s*)\d+",
        rf"\g<1>{SDK_VERSION}",
        text,
        flags=re.MULTILINE,
    )
    if compile_count == 0:
        raise RuntimeError(f"Could not find compileSdk in {app_gradle_path}")

    text, target_count = re.subn(
        r"(^\s*targetSdk\s*=\s*)\d+",
        rf"\g<1>{SDK_VERSION}",
        text,
        flags=re.MULTILINE,
    )
    if target_count == 0:
        raise RuntimeError(f"Could not find targetSdk in {app_gradle_path}")

    dep_pattern = re.compile(r"^dependencies\s*\{[\s\S]*?^\}", flags=re.MULTILINE)
    if not dep_pattern.search(text):
        raise RuntimeError(f"Could not find dependencies block in {app_gradle_path}")
    text = dep_pattern.sub(APP_DEPENDENCIES_BLOCK, text, count=1)

    guarded_tauri = (
        'if (file("tauri.build.gradle.kts").exists()) {\n'
        '    apply(from = file("tauri.build.gradle.kts"))\n'
        "}"
    )
    if 'if (file("tauri.build.gradle.kts").exists())' not in text:
        text = text.replace(
            'apply(from = file("tauri.build.gradle.kts"))',
            guarded_tauri,
        )

    overlay_apply = 'apply(from = file("bms-android-app.gradle.kts"))'
    if overlay_apply not in text:
        text = text.rstrip() + "\n\n" + overlay_apply + "\n"

    app_gradle_path.write_text(text, encoding="utf-8")


def patch_root_build_gradle(root_gradle_path: Path) -> None:
    text = root_gradle_path.read_text(encoding="utf-8")
    block_pattern = re.compile(
        re.escape(ROOT_OVERLAY_START) + r"[\s\S]*?" + re.escape(ROOT_OVERLAY_END) + r"\n?",
        flags=re.MULTILINE,
    )
    if block_pattern.search(text):
        text = block_pattern.sub(ROOT_OVERLAY_BLOCK, text, count=1)
    else:
        text = text.rstrip() + "\n\n" + ROOT_OVERLAY_BLOCK
    root_gradle_path.write_text(text, encoding="utf-8")


def patch_settings_gradle(settings_gradle_path: Path) -> None:
    if not settings_gradle_path.is_file():
        return
    text = settings_gradle_path.read_text(encoding="utf-8")
    raw_apply = "apply from: 'tauri.settings.gradle'"
    guarded_apply = (
        "if (file('tauri.settings.gradle').exists()) {\n"
        "    apply from: 'tauri.settings.gradle'\n"
        "}"
    )
    if "if (file('tauri.settings.gradle').exists())" not in text and raw_apply in text:
        text = text.replace(raw_apply, guarded_apply)
        settings_gradle_path.write_text(text, encoding="utf-8")


def ensure_gradle_properties(props_path: Path, updates: dict[str, str]) -> None:
    lines = props_path.read_text(encoding="utf-8").splitlines() if props_path.is_file() else []
    seen: set[str] = set()
    output: list[str] = []
    for line in lines:
        stripped = line.strip()
        replaced = False
        for key, value in updates.items():
            if stripped.startswith(f"{key}="):
                output.append(f"{key}={value}")
                seen.add(key)
                replaced = True
                break
        if not replaced:
            output.append(line)
    for key, value in updates.items():
        if key not in seen:
            output.append(f"{key}={value}")
    props_path.write_text("\n".join(output) + "\n", encoding="utf-8")


def sync_tauri_properties(project_dir: Path, app_dir: Path) -> None:
    tauri_conf_path = project_dir / "src-tauri" / "tauri.conf.json"
    if not tauri_conf_path.is_file():
        return
    conf = json.loads(tauri_conf_path.read_text(encoding="utf-8"))
    version_name = str(conf.get("version", "0.5.0")).strip() or "0.5.0"
    android_bundle = (conf.get("bundle") or {}).get("android") or {}
    version_code = int(android_bundle.get("versionCode", 1))
    props_path = app_dir / "tauri.properties"
    content = (
        f"tauri.android.versionCode={version_code}\n"
        f"tauri.android.versionName={version_name}\n"
    )
    if not props_path.is_file() or props_path.read_text(encoding="utf-8") != content:
        props_path.write_text(content, encoding="utf-8")


def write_bms_origin_properties(app_dir: Path, origin: str) -> Path:
    props_path = app_dir / "bms-origin.properties"
    content = (
        "# Auto-generated by scripts/apply-android-overlay.py; do not commit.\n"
        f"bms.api.origin={origin}\n"
    )
    props_path.write_text(content, encoding="utf-8")
    return props_path


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    project_dir = args.project_dir.resolve()
    overlay_dir = project_dir / "android-overlay"
    android_dir = (
        args.android_dir.resolve()
        if args.android_dir is not None
        else project_dir / "src-tauri" / "gen" / "android"
    )
    app_dir = android_dir / "app"

    if not overlay_dir.is_dir():
        raise FileNotFoundError(f"Missing android-overlay directory: {overlay_dir}")
    if not app_dir.is_dir():
        raise FileNotFoundError(
            f"Missing generated Android app directory: {app_dir}. Run `cargo tauri android init --ci` first."
        )

    origin = resolve_bms_api_origin(args.config.resolve() if args.config else None, args.variant)

    # Remove default green Tauri vector launcher drawables so branded mipmaps take precedence.
    for stale_rel in (
        "src/main/res/drawable/ic_launcher_background.xml",
        "src/main/res/drawable-v24/ic_launcher_foreground.xml",
    ):
        stale_file = app_dir / stale_rel
        if stale_file.exists():
            stale_file.unlink()

    copied = copy_tree(overlay_dir / "src", app_dir / "src")

    bms_gradle_src = overlay_dir / "bms-android-app.gradle.kts"
    shutil.copy2(bms_gradle_src, app_dir / "bms-android-app.gradle.kts")

    patch_app_build_gradle(app_dir / "build.gradle.kts")
    patch_root_build_gradle(android_dir / "build.gradle.kts")
    patch_settings_gradle(android_dir / "settings.gradle")
    ensure_gradle_properties(
        android_dir / "gradle.properties",
        {
            "android.suppressUnsupportedCompileSdk": str(SDK_VERSION),
            "org.gradle.daemon": "false",
            "org.gradle.configuration-cache": "false",
            "org.gradle.workers.max": "1",
        },
    )
    sync_tauri_properties(project_dir, app_dir)
    origin_props = write_bms_origin_properties(app_dir, origin)

    print(f"overlay_files_copied={copied}")
    print(f"android_dir={android_dir}")
    print(f"bms_origin_properties={origin_props}")
    print(f"bms_api_origin_configured={'true' if origin else 'false'}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"apply-android-overlay.py error: {exc}", file=sys.stderr)
        raise SystemExit(1)
