#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
if [ -n "${FACT_MCP_CONFIG:-}" ]; then
  CONFIG_PATH="${FACT_MCP_CONFIG}"
elif [ -f "${PROJECT_ROOT}/config.local.toml" ]; then
  CONFIG_PATH="${PROJECT_ROOT}/config.local.toml"
elif [ -f "${PROJECT_ROOT}/config.sandbox.toml" ]; then
  CONFIG_PATH="${PROJECT_ROOT}/config.sandbox.toml"
else
  CONFIG_PATH="${PROJECT_ROOT}/config.example.toml"
fi

CACHE_DIR="${PROJECT_ROOT}/.index_cache"
PID_FILE="${CACHE_DIR}/server.pid"
LOG_FILE="${CACHE_DIR}/server.log"
PYTHON_BIN="${FACT_MCP_PYTHON:-${PROJECT_ROOT}/.venv/bin/python}"

mkdir -p "${CACHE_DIR}"

resolve_port() {
  if [ -n "${FACT_MCP_PORT:-}" ]; then
    echo "${FACT_MCP_PORT}"
    return
  fi
  "${PYTHON_BIN}" -c "import sys; from fact_mcp.config import load_config; print(load_config(sys.argv[1]).server.listen_port)" "${CONFIG_PATH}" 2>/dev/null || echo "8795"
}

PORT="$(resolve_port)"

read_pid() {
  if [ ! -f "${PID_FILE}" ]; then
    return 1
  fi
  "${PYTHON_BIN}" -c "import json, pathlib, sys
raw = pathlib.Path(sys.argv[1]).read_text(encoding='utf-8').strip()
if not raw: sys.exit(1)
if raw.isdigit(): print(raw)
else: print(int(json.loads(raw)['pid']))
" "${PID_FILE}" 2>/dev/null
}

is_fact_mcp_pid() {
  local pid="$1"
  if ! kill -0 "${pid}" 2>/dev/null; then
    return 1
  fi
  local cmdline=""
  if [ -r "/proc/${pid}/cmdline" ]; then
    cmdline="$(tr '\0' ' ' < "/proc/${pid}/cmdline" 2>/dev/null || true)"
  else
    cmdline="$(ps -p "${pid}" -o args= 2>/dev/null || true)"
  fi
  [[ "${cmdline}" == *"fact_mcp.server"* ]]
}

probe_healthz_pid() {
  local port="$1"
  "${PYTHON_BIN}" -c "import json, sys, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open(f'http://127.0.0.1:{sys.argv[1]}/healthz', timeout=1.0) as r:
    d = json.loads(r.read().decode('utf-8'))
    if d.get('service') == 'personal-fact-mcp':
        print(d.get('pid', ''))
" "${port}" 2>/dev/null || true
}

is_running() {
  local pid
  pid="$(read_pid || true)"
  if [ -n "${pid}" ] && is_fact_mcp_pid "${pid}"; then
    return 0
  fi
  return 1
}

cmd_start() {
  if is_running; then
    local pid
    pid="$(read_pid)"
    echo "personal-fact-mcp already running (PID ${pid}, port ${PORT})."
    exit 0
  fi
  rm -f "${PID_FILE}"

  # Detect port conflict before spawning
  local existing_pid
  existing_pid="$(probe_healthz_pid "${PORT}")"
  if [ -n "${existing_pid}" ]; then
    echo "ERROR: another personal-fact-mcp instance (PID ${existing_pid}) is already listening on 127.0.0.1:${PORT}." >&2
    exit 1
  fi

  cd "${PROJECT_ROOT}"
  if command -v setsid >/dev/null 2>&1; then
    setsid "${PYTHON_BIN}" -m fact_mcp.server \
      --config "${CONFIG_PATH}" \
      --transport streamable-http \
      --host 127.0.0.1 \
      --port "${PORT}" \
      </dev/null >>"${LOG_FILE}" 2>&1 &
  else
    nohup "${PYTHON_BIN}" -m fact_mcp.server \
      --config "${CONFIG_PATH}" \
      --transport streamable-http \
      --host 127.0.0.1 \
      --port "${PORT}" \
      </dev/null >>"${LOG_FILE}" 2>&1 &
  fi
  local pid=$!
  printf '{"pid": %s, "port": %s, "cmd_hint": "fact_mcp.server"}\n' "${pid}" "${PORT}" > "${PID_FILE}"

  for _ in $(seq 1 60); do
    local health_pid
    health_pid="$(probe_healthz_pid "${PORT}")"
    if [ "${health_pid}" = "${pid}" ]; then
      echo "personal-fact-mcp started (PID ${pid}) on http://127.0.0.1:${PORT}/mcp (config: ${CONFIG_PATH})"
      exit 0
    fi
    if ! kill -0 "${pid}" 2>/dev/null; then
      echo "ERROR: server exited early. Last 20 log lines:" >&2
      tail -n 20 "${LOG_FILE}" >&2 || true
      rm -f "${PID_FILE}"
      exit 1
    fi
    sleep 0.25
  done
  echo "ERROR: server (PID ${pid}) did not pass /healthz on 127.0.0.1:${PORT} within 15s (still starting or port conflict)." >&2
  tail -n 20 "${LOG_FILE}" >&2 || true
  exit 1
}

cmd_stop() {
  local pid
  pid="$(read_pid || true)"
  if [ -n "${pid}" ] && is_fact_mcp_pid "${pid}"; then
    kill "${pid}" 2>/dev/null || true
    for _ in $(seq 1 25); do
      kill -0 "${pid}" 2>/dev/null || break
      sleep 0.1
    done
    if is_fact_mcp_pid "${pid}"; then
      kill -9 "${pid}" 2>/dev/null || true
    fi
    rm -f "${PID_FILE}"
    echo "personal-fact-mcp stopped (PID ${pid})."
  else
    rm -f "${PID_FILE}"
    echo "personal-fact-mcp is not running (no matching fact_mcp.server PID)."
  fi
}

cmd_status() {
  if is_running; then
    local pid health_pid
    pid="$(read_pid)"
    health_pid="$(probe_healthz_pid "${PORT}")"
    echo "RUNNING (PID ${pid}, healthz_pid=${health_pid:-unknown}, endpoint http://127.0.0.1:${PORT}/mcp)"
  else
    echo "STOPPED"
    exit 1
  fi
}

cmd_logs() {
  if [ -f "${LOG_FILE}" ]; then
    tail -n "${1:-40}" "${LOG_FILE}"
  else
    echo "No log file at ${LOG_FILE}"
  fi
}

case "${1:-status}" in
  start) cmd_start ;;
  stop) cmd_stop ;;
  restart) cmd_stop; cmd_start ;;
  status) cmd_status ;;
  logs) cmd_logs "${2:-40}" ;;
  *)
    echo "Usage: $0 {start|stop|restart|status|logs [N]}" >&2
    exit 2
    ;;
esac
