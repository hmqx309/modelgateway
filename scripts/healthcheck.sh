#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${PROJECT_DIR}"

set -a
# shellcheck disable=SC1091
source .env
set +a

PORT="${MODEL_GATEWAY_PORT:-18093}"
curl -fsS "http://127.0.0.1:${PORT}/healthz"
echo
curl -fsS \
  -H "Authorization: Bearer ${MODEL_GATEWAY_API_KEY}" \
  "http://127.0.0.1:${PORT}/api/v1/mineru/health"
echo

LOG_HOST_DIR="${MODEL_GATEWAY_LOG_HOST_DIR:-/hc/data/modelgateway/logs}"
if [[ -f "${LOG_HOST_DIR}/modelgateway.log" ]]; then
  echo "Persistent log: ${LOG_HOST_DIR}/modelgateway.log"
else
  echo "Warning: persistent log has not been created yet: ${LOG_HOST_DIR}/modelgateway.log" >&2
fi
