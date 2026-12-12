#!/bin/bash
# BioModStack UI Service Manager
# Usage: ./start_ui.sh [launcher|desktop|tauri|desktop-build|desktop-entry|start|start-api|start-target|stop|stop-api|status|restart|restart-api|python-plan|python-bootstrap|python-verify|frontend-plan|frontend-bootstrap|frontend-verify|discover|plan|provision-plan|provision|verify|tools|configure-preview|configure|recover|resume] [--runtime dev|container] [--target dev|prod|both]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="${BMS_HOME:-$SCRIPT_DIR}"
MANAGER="$PROJECT_DIR/scripts/manage_desktop_services.py"
ACTION="${1:-start}"
if [ "$#" -gt 0 ]; then
    shift
fi

case "$ACTION" in
    launcher)
        exec /usr/bin/python3 -B "$PROJECT_DIR/scripts/launch_biomodstack_ui.py" --panel "$@"
        ;;
    desktop|tauri)
        exec python3 -B "$PROJECT_DIR/scripts/launch_biomodstack_ui.py" --desktop "$@"
        ;;
    desktop-build)
        exec cargo build --release --manifest-path "$PROJECT_DIR/platform/desktop-tauri/src-tauri/Cargo.toml" "$@"
        ;;
    desktop-entry)
        exec python3 -B -m scripts.bms_launcher.desktop_entries --project-root "$PROJECT_DIR" "$@"
        ;;
    tools)
        exec python3 -B "$PROJECT_DIR/biomodstack_tools.py" "$@"
        ;;
    python-plan|python-bootstrap|python-verify|frontend-plan|frontend-bootstrap|frontend-verify|discover|plan|provision-plan|provision|verify|configure-preview|configure|recover|resume)
        exec python3 -B "$MANAGER" "$ACTION" "$@"
        ;;
    start|start-api|start-target|stop|stop-api|status|restart|restart-api)
        exec python3 -B "$MANAGER" "$ACTION" "$@"
        ;;
    *)
        echo "Usage: $0 {launcher|desktop|tauri|desktop-build|desktop-entry|start|start-api|start-target|stop|stop-api|status|restart|restart-api|python-plan|python-bootstrap|python-verify|frontend-plan|frontend-bootstrap|frontend-verify|discover|plan|provision-plan|provision|verify|tools|configure-preview|configure|recover|resume} [--runtime dev|container] [--target dev|prod|both]"
        exit 1
        ;;
 esac
