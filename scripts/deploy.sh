#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${PROJECT_DIR}"

if [[ ! -f .env ]]; then
  echo "Missing .env. Copy .env.example and configure MODEL_GATEWAY_API_KEY." >&2
  exit 1
fi

set -a
# shellcheck disable=SC1091
source .env
set +a

DOWNLOAD_HOST_DIR="${MODEL_GATEWAY_DOWNLOAD_HOST_DIR:-/hc/data/modelgateway/downloads}"
LOG_HOST_DIR="${MODEL_GATEWAY_LOG_HOST_DIR:-/hc/data/modelgateway/logs}"
mkdir -p "${DOWNLOAD_HOST_DIR}" "${LOG_HOST_DIR}"

docker compose up -d --build modelgateway

PORT="${MODEL_GATEWAY_PORT:-18093}"
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${PORT}/healthz" >/dev/null; then
    echo "modelgateway is ready on 127.0.0.1:${PORT}."
    docker ps --filter name=modelgateway
    exit 0
  fi
  sleep 2
done

docker logs --tail 100 modelgateway >&2 || true
echo "modelgateway did not become healthy in time." >&2
exit 1
