#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC_TAURI_DIR="$PROJECT_DIR/src-tauri"
ANDROID_DIR="$SRC_TAURI_DIR/gen/android"
DIST_APK_DIR="$PROJECT_DIR/dist-apk"

CONFIG_PATH="$PROJECT_DIR/mobile.runtime.emulator.json"
TARGET="aarch64"
VARIANT="debug"
SKIP_TESTS="false"
INTERNAL_UPDATE_SIGNER_SHA256="43cce218275179b99aad810bfc246732226a9a408e616d9d5615d5b0709b595a"

usage() {
  cat <<'EOF'
Usage: build-apk.sh [options]

Options:
  --config <json>                           Runtime config JSON (default: mobile.runtime.emulator.json)
  --target <aarch64|x86_64|universal>       Android ABI target (default: aarch64)
  --variant <debug|internal-update|release> Build variant (default: debug)
  --skip-tests                              Skip Kotlin JVM unit tests
  -h, --help                                Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --config)
      [[ $# -ge 2 ]] || { echo "--config requires a path" >&2; exit 1; }
      CONFIG_PATH="$2"
      shift 2
      ;;
    --target)
      [[ $# -ge 2 ]] || { echo "--target requires a value" >&2; exit 1; }
      TARGET="$2"
      shift 2
      ;;
    --variant)
      [[ $# -ge 2 ]] || { echo "--variant requires a value" >&2; exit 1; }
      VARIANT="$2"
      shift 2
      ;;
    --skip-tests)
      SKIP_TESTS="true"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

case "$TARGET" in
  aarch64|x86_64|universal) ;;
  *)
    echo "--target must be one of: aarch64, x86_64, universal (got '$TARGET')" >&2
    exit 1
    ;;
esac

case "$VARIANT" in
  debug|internal-update|release) ;;
  *)
    echo "--variant must be one of: debug, internal-update, release (got '$VARIANT')" >&2
    exit 1
    ;;
esac

if [[ ! -f "$CONFIG_PATH" ]]; then
  echo "Runtime config not found: $CONFIG_PATH" >&2
  exit 1
fi
CONFIG_PATH="$(cd "$(dirname "$CONFIG_PATH")" && pwd)/$(basename "$CONFIG_PATH")"

if [[ -z "${HOME:-}" ]] || [[ ! -d "$HOME" ]]; then
  HOME="$(python3 -c 'import os, pwd; print(pwd.getpwuid(os.getuid()).pw_dir)')"
  export HOME
fi

# Preserve the durable internal-update keystore lineage shared with mobile-cordova
# when present, matching platform/mobile-cordova/scripts/build-apk.sh.
if [[ -z "${ANDROID_USER_HOME:-}" ]]; then
  BMS_PRESERVED_ANDROID_DIR="$HOME/.local/share/biomodstack/cordova-build-config/.android"
  if [[ -f "$BMS_PRESERVED_ANDROID_DIR/debug.keystore" ]]; then
    export ANDROID_USER_HOME="$BMS_PRESERVED_ANDROID_DIR"
    export XDG_CONFIG_HOME="$HOME/.local/share/biomodstack/cordova-build-config"
  fi
fi

if [[ -d "$HOME/.cargo/bin" ]]; then
  export PATH="$HOME/.cargo/bin:$PATH"
fi

java_home_major_version() {
  local candidate="$1"
  local raw_version
  raw_version="$("$candidate/bin/java" -XshowSettings:properties -version 2>&1 \
    | awk -F= '/java\.specification\.version/ { gsub(/[[:space:]]/, "", $2); print $2; exit }')"
  if [[ "$raw_version" == 1.* ]]; then
    raw_version="${raw_version#1.}"
  fi
  printf '%s\n' "${raw_version%%.*}"
}

java_home_is_working() {
  local candidate="$1"
  local major_version
  [[ -n "$candidate" ]] \
    && [[ -d "$candidate" ]] \
    && [[ -x "$candidate/bin/java" ]] \
    && [[ -x "$candidate/bin/javac" ]] \
    && "$candidate/bin/java" -version >/dev/null 2>&1 \
    && "$candidate/bin/javac" -version >/dev/null 2>&1 \
    || return 1

  major_version="$(java_home_major_version "$candidate")"
  [[ -n "$major_version" ]] && (( major_version >= 17 ))
}

pick_working_java_home() {
  local candidate
  local -a candidates=(
    /usr/lib/jvm/java-17-openjdk*
    /usr/lib/jvm/java-21-openjdk*
    "$HOME/.local/jdks/temurin-17"*
    "$HOME/.local/jdks/temurin-21"*
    "$HOME/.local/openjdk-17-jdk-headless/usr/lib/jvm/java-17-openjdk-amd64"
  )
  for candidate in "${candidates[@]}"; do
    if [[ -d "$candidate" ]] && java_home_is_working "$candidate"; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

if [[ -n "${JAVA_HOME:-}" ]] && ! java_home_is_working "$JAVA_HOME"; then
  echo "JAVA_HOME is set but not JDK 17+: $JAVA_HOME; auto-detecting JDK 17+" >&2
  unset JAVA_HOME
fi

if [[ -z "${JAVA_HOME:-}" ]]; then
  AUTO_JAVA_HOME="$(pick_working_java_home || true)"
  if [[ -n "$AUTO_JAVA_HOME" ]]; then
    export JAVA_HOME="$AUTO_JAVA_HOME"
  fi
fi

if [[ -z "${JAVA_HOME:-}" ]]; then
  echo "JDK 17+ is required. Set JAVA_HOME or install OpenJDK 17/21." >&2
  exit 1
fi
export PATH="$JAVA_HOME/bin:$PATH"

pick_working_android_sdk_root() {
  local candidate
  for candidate in \
    "${ANDROID_HOME:-}" \
    "${ANDROID_SDK_ROOT:-}" \
    "$HOME/Android/Sdk" \
    "$HOME/.local/android-sdk" \
    /opt/android-sdk
  do
    if [[ -n "$candidate" ]] \
      && [[ -d "$candidate/platform-tools" ]] \
      && [[ -d "$candidate/build-tools" ]] \
      && [[ -d "$candidate/platforms" ]]
    then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

SDK_ROOT="$(pick_working_android_sdk_root || true)"
if [[ -z "$SDK_ROOT" ]]; then
  echo "Android SDK not found. Set ANDROID_HOME (or install into \$HOME/Android/Sdk)." >&2
  exit 1
fi
export ANDROID_HOME="$SDK_ROOT"
export ANDROID_SDK_ROOT="$SDK_ROOT"
export PATH="$SDK_ROOT/platform-tools:$SDK_ROOT/cmdline-tools/latest/bin:$SDK_ROOT/emulator:$PATH"

pick_working_ndk_home() {
  if [[ -n "${NDK_HOME:-}" ]] && [[ -d "$NDK_HOME/toolchains" ]]; then
    printf '%s\n' "$NDK_HOME"
    return 0
  fi
  if [[ -n "${ANDROID_NDK_HOME:-}" ]] && [[ -d "$ANDROID_NDK_HOME/toolchains" ]]; then
    printf '%s\n' "$ANDROID_NDK_HOME"
    return 0
  fi
  if [[ -d "$SDK_ROOT/ndk" ]]; then
    local latest
    latest="$(find "$SDK_ROOT/ndk" -mindepth 1 -maxdepth 1 -type d | sort -V | tail -n 1 || true)"
    if [[ -n "$latest" ]] && [[ -d "$latest/toolchains" ]]; then
      printf '%s\n' "$latest"
      return 0
    fi
  fi
  return 1
}

RESOLVED_NDK_HOME="$(pick_working_ndk_home || true)"
if [[ -z "$RESOLVED_NDK_HOME" ]]; then
  echo "Android NDK not found under $SDK_ROOT/ndk. Set NDK_HOME or install an NDK." >&2
  exit 1
fi
export NDK_HOME="$RESOLVED_NDK_HOME"
export ANDROID_NDK_HOME="$RESOLVED_NDK_HOME"

for required_cmd in cargo node pnpm python3 java javac; do
  if ! command -v "$required_cmd" >/dev/null 2>&1; then
    echo "Required tool missing on PATH: $required_cmd" >&2
    exit 1
  fi
done

if ! cargo tauri --version >/dev/null 2>&1; then
  echo "cargo-tauri CLI is required on PATH (expected under \$HOME/.cargo/bin)." >&2
  exit 1
fi

export GRADLE_USER_HOME="${GRADLE_USER_HOME:-$PROJECT_DIR/.cache/gradle-user-home}"
mkdir -p "$GRADLE_USER_HOME"

echo "Using JAVA_HOME=$JAVA_HOME"
echo "Using ANDROID_HOME=$ANDROID_HOME"
echo "Using NDK_HOME=$NDK_HOME"
echo "Building BioModStack Tauri Android APK (target=$TARGET, variant=$VARIANT)"

# 1. Stage web assets into platform/mobile-tauri/www/ without touching mobile-cordova/.
node "$PROJECT_DIR/scripts/stage-www.mjs" --config "$CONFIG_PATH"

# 2. Initialize Tauri Android project if missing.
if [[ ! -d "$ANDROID_DIR/app" ]]; then
  (
    cd "$SRC_TAURI_DIR"
    cargo tauri android init --ci
  )
fi

# 3. Apply BioModStack Kotlin sources, tests, icons, XML resources, AndroidManifest,
#    bms-origin.properties, and SDK 35 + signing Gradle config.
python3 "$PROJECT_DIR/scripts/apply-android-overlay.py" \
  --config "$CONFIG_PATH" \
  --variant "$VARIANT"

case "$TARGET" in
  aarch64)
    FLAVOR_CAMEL="Arm64"
    FLAVOR_DIR="arm64"
    UNIT_TEST_TASK="testArm64DebugUnitTest"
    BUILD_TARGETS=("aarch64")
    ;;
  x86_64)
    FLAVOR_CAMEL="X86_64"
    FLAVOR_DIR="x86_64"
    UNIT_TEST_TASK="testX86_64DebugUnitTest"
    BUILD_TARGETS=("x86_64")
    ;;
  universal)
    FLAVOR_CAMEL="Universal"
    FLAVOR_DIR="universal"
    UNIT_TEST_TASK="testArm64DebugUnitTest"
    # shellcheck disable=SC2206
    BUILD_TARGETS=(${BMS_UNIVERSAL_TARGETS:-aarch64 x86_64})
    ;;
esac

build_rust_android_release_lib() {
  local tauri_target="$1"
  local triple abi clang_prefix
  case "$tauri_target" in
    aarch64)
      triple="aarch64-linux-android"
      abi="arm64-v8a"
      clang_prefix="aarch64-linux-android"
      ;;
    x86_64)
      triple="x86_64-linux-android"
      abi="x86_64"
      clang_prefix="x86_64-linux-android"
      ;;
    armv7)
      triple="armv7-linux-androideabi"
      abi="armeabi-v7a"
      clang_prefix="armv7a-linux-androideabi"
      ;;
    i686)
      triple="i686-linux-android"
      abi="x86"
      clang_prefix="i686-linux-android"
      ;;
    *)
      echo "Unsupported Android Rust target: $tauri_target" >&2
      exit 1
      ;;
  esac

  local prebuilt_dir
  prebuilt_dir="$(find "$NDK_HOME/toolchains/llvm/prebuilt" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
  local clang_bin="$prebuilt_dir/bin/${clang_prefix}24-clang"
  local ar_bin="$prebuilt_dir/bin/llvm-ar"
  if [[ ! -x "$clang_bin" ]]; then
    echo "NDK clang binary not found: $clang_bin" >&2
    exit 1
  fi

  local triple_upper triple_under
  triple_upper="$(printf '%s' "$triple" | tr '[:lower:]-' '[:upper:]_')"
  triple_under="$(printf '%s' "$triple" | tr '-' '_')"

  local generated_kotlin_dir="$ANDROID_DIR/app/src/main/java/org/biomodstack/mobile/generated"
  mkdir -p "$generated_kotlin_dir"

  (
    cd "$SRC_TAURI_DIR"
    env \
      WRY_ANDROID_PACKAGE="org.biomodstack.mobile" \
      TAURI_ANDROID_PACKAGE_UNESCAPED="org.biomodstack.mobile" \
      WRY_ANDROID_LIBRARY="biomodstack_mobile_lib" \
      TAURI_ANDROID_PROJECT_PATH="$ANDROID_DIR" \
      WRY_ANDROID_KOTLIN_FILES_OUT_DIR="$generated_kotlin_dir" \
      "CARGO_TARGET_${triple_upper}_LINKER=$clang_bin" \
      "CARGO_TARGET_${triple_upper}_AR=$ar_bin" \
      "CC_${triple_under}=$clang_bin" \
      "AR_${triple_under}=$ar_bin" \
      cargo build --release --lib --target "$triple" --features tauri/custom-protocol
  )

  local built_so="$SRC_TAURI_DIR/target/$triple/release/libbiomodstack_mobile_lib.so"
  if [[ ! -f "$built_so" ]]; then
    echo "Expected Rust Android shared library not found: $built_so" >&2
    exit 1
  fi

  local jni_dir="$ANDROID_DIR/app/src/main/jniLibs/$abi"
  mkdir -p "$jni_dir"
  cp -f "$built_so" "$jni_dir/libbiomodstack_mobile_lib.so"
}

find_built_apk() {
  local search_dir="$1"
  local exclude_unsigned="$2"
  local found=""
  if [[ ! -d "$search_dir" ]]; then
    return 1
  fi
  if [[ "$exclude_unsigned" == "true" ]]; then
    found="$(find "$search_dir" -maxdepth 2 -type f -name '*.apk' ! -name '*-unsigned.apk' | sort | head -n 1 || true)"
  else
    found="$(find "$search_dir" -maxdepth 2 -type f -name '*.apk' | sort | head -n 1 || true)"
  fi
  [[ -n "$found" ]] || return 1
  printf '%s\n' "$found"
}

run_kotlin_unit_tests() {
  if [[ "$SKIP_TESTS" == "true" ]]; then
    echo "Skipping Kotlin JVM unit tests (--skip-tests)"
    return 0
  fi
  echo "Running Kotlin JVM unit tests: $UNIT_TEST_TASK"
  (
    cd "$ANDROID_DIR"
    ./gradlew "$UNIT_TEST_TASK" --no-daemon --max-workers=1
  )
}

APK_OUTPUT_DIR=""
EXCLUDE_UNSIGNED="false"

case "$VARIANT" in
  debug)
    TAURI_ARGS=(android build --debug --apk --ci)
    for t in "${BUILD_TARGETS[@]}"; do
      TAURI_ARGS+=(--target "$t")
    done
    if [[ "$TARGET" != "universal" ]]; then
      TAURI_ARGS+=(--split-per-abi)
    fi
    (
      cd "$SRC_TAURI_DIR"
      cargo tauri "${TAURI_ARGS[@]}"
    )
    run_kotlin_unit_tests
    APK_OUTPUT_DIR="$ANDROID_DIR/app/build/outputs/apk/$FLAVOR_DIR/debug"
    ;;

  release)
    TAURI_ARGS=(android build --apk --ci)
    for t in "${BUILD_TARGETS[@]}"; do
      TAURI_ARGS+=(--target "$t")
    done
    if [[ "$TARGET" != "universal" ]]; then
      TAURI_ARGS+=(--split-per-abi)
    fi
    (
      cd "$SRC_TAURI_DIR"
      cargo tauri "${TAURI_ARGS[@]}"
    )
    run_kotlin_unit_tests
    APK_OUTPUT_DIR="$ANDROID_DIR/app/build/outputs/apk/$FLAVOR_DIR/release"
    EXCLUDE_UNSIGNED="true"
    ;;

  internal-update)
    for t in "${BUILD_TARGETS[@]}"; do
      build_rust_android_release_lib "$t"
    done
    mkdir -p "$ANDROID_DIR/app/src/main/assets"
    cp -f "$SRC_TAURI_DIR/tauri.conf.json" "$ANDROID_DIR/app/src/main/assets/tauri.conf.json"
    run_kotlin_unit_tests
    GRADLE_EXTRA_ARGS=()
    if [[ "$TARGET" == "universal" ]]; then
      ABI_CSV=""
      ARCH_CSV=""
      TARGET_CSV=""
      for t in "${BUILD_TARGETS[@]}"; do
        case "$t" in
          aarch64) a="arm64-v8a"; r="arm64" ;;
          x86_64)  a="x86_64";    r="x86_64" ;;
          armv7)   a="armeabi-v7a"; r="arm" ;;
          i686)    a="x86";       r="x86" ;;
        esac
        ABI_CSV="${ABI_CSV:+${ABI_CSV},}$a"
        ARCH_CSV="${ARCH_CSV:+${ARCH_CSV},}$r"
        TARGET_CSV="${TARGET_CSV:+${TARGET_CSV},}$t"
      done
      GRADLE_EXTRA_ARGS+=("-PabiList=$ABI_CSV" "-ParchList=$ARCH_CSV" "-PtargetList=$TARGET_CSV")
    fi
    (
      cd "$ANDROID_DIR"
      ./gradlew "assemble${FLAVOR_CAMEL}BmsInternalUpdate" "${GRADLE_EXTRA_ARGS[@]}" --no-daemon --max-workers=1
    )
    APK_OUTPUT_DIR="$ANDROID_DIR/app/build/outputs/apk/$FLAVOR_DIR/bmsInternalUpdate"
    ;;
esac

APK_PATH="$(find_built_apk "$APK_OUTPUT_DIR" "$EXCLUDE_UNSIGNED" || true)"
if [[ -z "$APK_PATH" ]] || [[ ! -f "$APK_PATH" ]]; then
  echo "Build finished but signed APK was not found under: $APK_OUTPUT_DIR" >&2
  exit 1
fi

APKSIGNER="$SDK_ROOT/build-tools/35.0.0/apksigner"
if [[ ! -x "$APKSIGNER" ]]; then
  APKSIGNER="$(find "$SDK_ROOT/build-tools" -mindepth 2 -maxdepth 2 -name apksigner -type f | sort -V | tail -n 1 || true)"
fi
if [[ -z "$APKSIGNER" ]] || [[ ! -x "$APKSIGNER" ]]; then
  echo "apksigner not found under $SDK_ROOT/build-tools" >&2
  exit 1
fi

SIGNER_OUTPUT="$("$APKSIGNER" verify --print-certs "$APK_PATH")"
printf '%s\n' "$SIGNER_OUTPUT"
ACTUAL_SIGNER_SHA256="$(
  printf '%s\n' "$SIGNER_OUTPUT" \
    | awk -F': ' '/Signer #1 certificate SHA-256 digest/ {print tolower($2); exit}'
)"
if [[ -z "$ACTUAL_SIGNER_SHA256" ]]; then
  echo "Could not read Signer #1 SHA-256 digest from apksigner output" >&2
  exit 1
fi
EXPECTED_SIGNER_SHA256="${BMS_EXPECTED_SIGNER_SHA256:-}"
if [[ -z "$EXPECTED_SIGNER_SHA256" ]] && [[ "$VARIANT" == "internal-update" ]]; then
  EXPECTED_SIGNER_SHA256="$INTERNAL_UPDATE_SIGNER_SHA256"
fi
if [[ -n "$EXPECTED_SIGNER_SHA256" ]]; then
  EXPECTED_LOWER="$(printf '%s' "$EXPECTED_SIGNER_SHA256" | tr '[:upper:]' '[:lower:]')"
  if [[ "$ACTUAL_SIGNER_SHA256" != "$EXPECTED_LOWER" ]]; then
    echo "APK signer mismatch: expected $EXPECTED_LOWER, got $ACTUAL_SIGNER_SHA256" >&2
    exit 1
  fi
fi

mkdir -p "$DIST_APK_DIR"
DIST_APK="$DIST_APK_DIR/biomodstack-mobile-${TARGET}-${VARIANT}.apk"
cp -f "$APK_PATH" "$DIST_APK"

printf 'SIGNER_SHA256: %s\n' "$ACTUAL_SIGNER_SHA256"
printf 'APK_SOURCE: %s\n' "$APK_PATH"
printf 'DIST_APK: %s\n' "$DIST_APK"
