#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

TARGETS=(
  modules
  workflows
  platform
  scripts
  tests
  nextflow.config
  main.nf
  start_ui.sh
)

RG_COMMON=(
  --line-number
  --color=never
  --glob '!work/**'
  --glob '!node_modules/**'
  --glob '!.nextflow/**'
  --glob '!backups/**'
  --glob '!scripts/check_portability_paths.sh'
)

search_targets() {
  local pattern="$1"
  local existing=()
  local target
  for target in "${TARGETS[@]}"; do
    if [[ -e "${target}" ]]; then
      existing+=("${target}")
    fi
  done
  if [[ ${#existing[@]} -eq 0 ]]; then
    return 0
  fi
  if command -v rg >/dev/null 2>&1; then
    rg "${RG_COMMON[@]}" "${pattern}" "${existing[@]}" || true
  else
    git grep -I -n -P "${pattern}" -- "${existing[@]}" ':!scripts/check_portability_paths.sh' || true
  fi
}

check_fail_pattern() {
  local description="$1"
  local pattern="$2"
  local matches
  matches="$(search_targets "${pattern}")"
  if [[ -n "${matches}" ]]; then
    echo "FAIL: ${description}"
    echo "${matches}"
    echo
    return 1
  fi
  return 0
}

check_warn_pattern() {
  local description="$1"
  local pattern="$2"
  local matches
  matches="$(search_targets "${pattern}")"
  if [[ -n "${matches}" ]]; then
    echo "WARN: ${description}"
    echo "${matches}"
    echo
  fi
}

failed=0

check_fail_pattern "Hardcoded module container literal (use params.container_dir)." "container ['\\\"]apptainer/[^'\\\"]+\\.sif['\\\"]" || failed=1

# Site-specific references are checked across every tracked file. The patterns
# are generic: any real-looking home, mount, tailnet name or tailnet address
# fails unless it is one of the neutral placeholders used by docs and tests.
check_tracked_pattern() {
  local description="$1"
  local pattern="$2"
  shift 2
  local matches
  matches="$(git grep -I -n -P "${pattern}" -- . ':!scripts/check_portability_paths.sh' "$@" || true)"
  if [[ -n "${matches}" ]]; then
    echo "FAIL: ${description}"
    echo "${matches}"
    echo
    return 1
  fi
  return 0
}

if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  check_tracked_pattern "Home directory of a real account (use \$HOME or /home/example)." \
    '(?<!://)(?<![A-Za-z0-9._-])/home/(?!(?:example|ubuntu|user|runner|private|framework|fixture|secret|operator|biomodstack|reference|john|attacker)(?![a-z0-9_-]))[a-z_][a-z0-9_-]*+(?=/|[\x27"\s;:,)}\]]|$)' || failed=1
  check_tracked_pattern "macOS home directory of a real account (use \$HOME or /Users/example)." \
    '(?<!://)(?<![A-Za-z0-9._-])/Users/(?!(?:example|user|runner|shared)(?![A-Za-z0-9_.-]))[A-Za-z_][A-Za-z0-9_.-]*+/' \
    ':!docs/oem/*' || failed=1
  check_tracked_pattern "Site mount point (use the install profile data root or /data/bms)." \
    '/mnt/(?!(seed|private)\b)[A-Za-z0-9_-]+' || failed=1
  check_tracked_pattern "Real tailnet name (use node.example.ts.net)." \
    '\b(?!node\.example\.|lab\.tail1234\.)[A-Za-z0-9-]+\.[A-Za-z0-9-]+\.ts\.net\b' || failed=1
  check_tracked_pattern "Real tailnet address (use 100.64.0.x)." \
    '(?<![\d.])100\.(?!64\.0\.|100\.100\.100)(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}(?![\d.])' \
    ':!*.lock' ':!*lock.json' ':!*.def' ':!*requirements*.txt' ':!*identity.json' || failed=1
  check_tracked_pattern "Fixed session uid (derive from XDG_RUNTIME_DIR or the current uid)." \
    '/run/user/\d+' ':!*/tests/*' ':!tests/*' || failed=1
  check_tracked_pattern "Pytest temp path naming a real account." 'pytest-of-(?!user\b)[a-z]' || failed=1
  check_tracked_pattern "Local agent scratch or gateway reference (use neutral workspace paths)." \
    '/\.hermes/|hermes-gateway\.service|bms-(?:api|cleanup)-test-venv' \
    ':!tests/test_repository_portability.py' || failed=1
  if [[ -n "${BMS_PORTABILITY_SITE_NAMES:-}" ]]; then
    check_tracked_pattern "Operator-listed site name." "(?i)${BMS_PORTABILITY_SITE_NAMES}" || failed=1
  fi

  # Also scan tracked gzipped/zipped text fixtures (git grep -I skips binary files).
  if command -v python3 >/dev/null 2>&1; then
    if ! python3 - <<'PY'
import gzip, io, os, re, subprocess, sys, zipfile
from pathlib import Path

PATTERNS = [
    ("Home directory of a real account", re.compile(r"(?<!://)(?<![A-Za-z0-9._-])/home/(?!(?:example|ubuntu|user|runner|private|framework|fixture|secret|operator|biomodstack|reference|john|attacker)(?![a-z0-9_-]))[a-z_][a-z0-9_-]*(?=/|['\"\s;:,)}\]]|$)")),
    ("macOS home directory of a real account", re.compile(r"(?<!://)(?<![A-Za-z0-9._-])/Users/(?!(?:example|user|runner|shared)(?![A-Za-z0-9_.-]))[A-Za-z_][A-Za-z0-9_.-]*/")),
    ("Site mount point", re.compile(r"/mnt/(?!(?:seed|private)\b)[A-Za-z0-9_-]+")),
    ("Real tailnet name", re.compile(r"\b(?!node\.example\.|lab\.tail1234\.)[A-Za-z0-9-]+\.[A-Za-z0-9-]+\.ts\.net\b")),
    ("Pytest temp path naming a real account", re.compile(r"pytest-of-(?!user\b)[a-z]")),
    ("Local agent scratch or gateway reference", re.compile(r"/\.hermes/|hermes-gateway\.service|bms-(?:api|cleanup)-test-venv")),
]
site_names = os.environ.get("BMS_PORTABILITY_SITE_NAMES", "").strip()
if site_names:
    PATTERNS.append(("Operator-listed site name", re.compile(site_names, re.IGNORECASE)))

MAX_SCAN_BYTES = 64 * 1024 * 1024
tracked = subprocess.check_output(["git", "ls-files", "-z"]).decode("utf-8").split("\0")
hits = []

def scan_text(label: str, raw: bytes) -> None:
    if b"\x00" in raw[:4096]:
        return
    text = raw.decode("utf-8", errors="replace")
    for desc, pat in PATTERNS:
        m = pat.search(text)
        if m:
            snippet = text[max(0, m.start() - 30):m.end() + 40].replace("\n", " ")
            hits.append(f"FAIL: {desc} (compressed): {label}: {snippet}")

for rel in tracked:
    if not rel:
        continue
    low = rel.lower()
    if not (low.endswith(".gz") or low.endswith(".zip")) or low.endswith((".tar.gz", ".tgz")):
        continue
    path = Path(rel)
    if not path.is_file():
        continue
    try:
        if low.endswith(".gz"):
            with gzip.open(path, "rb") as fh:
                data = fh.read(MAX_SCAN_BYTES + 1)
            if len(data) <= MAX_SCAN_BYTES:
                scan_text(rel, data)
        elif low.endswith(".zip"):
            with zipfile.ZipFile(path, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir() or info.file_size > MAX_SCAN_BYTES:
                        continue
                    scan_text(f"{rel}!{info.filename}", zf.read(info))
    except (OSError, EOFError, zipfile.BadZipFile):
        continue

if hits:
    for line in hits:
        print(line)
    sys.exit(1)
PY
    then
      failed=1
    fi
  fi
fi

# Some HPC profiles intentionally reference cluster-local paths.
check_warn_pattern "Cluster-local /vast/projects path found (review for portability)." "/vast/projects"

if [[ "${failed}" -ne 0 ]]; then
  echo "Portability path check failed."
  exit 1
fi

echo "Portability path check passed."
