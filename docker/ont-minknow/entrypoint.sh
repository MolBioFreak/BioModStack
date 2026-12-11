#!/usr/bin/env bash
# Portable Tier 4 entrypoint for containerized MinKNOW + ont-dorado-server + certs-gend
# or the paired loopback bms-ont-host-agent (BMS_ONT_ROLE=host-agent).
set -euo pipefail

ROLE="${BMS_ONT_ROLE:-minknow}"

if [[ "${ROLE}" == "host-agent" ]]; then
    ONT_PYTHON="${BMS_ONT_PYTHON:-/opt/ont/minknow/ont-python/bin/python}"
    if [[ ! -x "${ONT_PYTHON}" ]]; then
        ONT_PYTHON="$(command -v python3)"
    fi
    HOST="${BMS_HOST_AGENT_HOST:-127.0.0.1}"
    PORT="${BMS_HOST_AGENT_PORT:-18798}"
    exec "${ONT_PYTHON}" /opt/bms/scripts/bms_host_agent.py --host "${HOST}" --port "${PORT}"
fi

# Ensure required runtime directories exist with safe minknow ownership (never recursive-chown TB of reads).
for dir in /var/lib/minknow /var/lib/minknow/data /var/lib/minknow/data/rpc-certs /var/log/dorado; do
    mkdir -p "${dir}"
    chown minknow:minknow "${dir}" 2>/dev/null || true
done
if [[ -d /var/lib/minknow/.dorado ]]; then
    chown minknow:minknow /var/lib/minknow/.dorado 2>/dev/null || true
    chmod 0700 /var/lib/minknow/.dorado 2>/dev/null || true
fi

# Generate MinKNOW loopback RPC certificates if absent.
CERTS_GEN="$(command -v certs-gend || echo /opt/ont/minknow/bin/certs-gend)"
if [[ ! -f /var/lib/minknow/data/rpc-certs/minknow/ca.crt && -x "${CERTS_GEN}" ]]; then
    "${CERTS_GEN}" || true
fi

PIDS=()
cleanup() {
    for pid in "${PIDS[@]}"; do
        kill -TERM "${pid}" 2>/dev/null || true
    done
    wait || true
}
trap cleanup SIGTERM SIGINT

# Start ont-dorado-server (GPU via NVIDIA CDI when visible, CPU fallback otherwise).
DORADOD="$(command -v dorado_basecall_server || command -v ont_basecall_server || echo /opt/ont/dorado/bin/dorado_basecall_server)"
if [[ -x "${DORADOD}" ]]; then
    DORADO_DEVICE="${BMS_ONT_DORADO_SERVER_DEVICE:-auto}"
    su -s /bin/sh minknow -c "${DORADOD} --log_path /var/log/dorado --ipc_threads 4 --device ${DORADO_DEVICE}" &
    PIDS+=("$!")
fi

# Start minknow-core-standalone manager daemon.
MK_MANAGER="$(command -v mk_manager_svc || echo /opt/ont/minknow/bin/mk_manager_svc)"
if [[ ! -x "${MK_MANAGER}" ]]; then
    echo "ERROR: mk_manager_svc not found in container" >&2
    exit 1
fi
"${MK_MANAGER}" &
PIDS+=("$!")

wait -n "${PIDS[@]}"
STATUS=$?
cleanup
exit "${STATUS}"
