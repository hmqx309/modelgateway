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
  "http://127.0.0.1:${PORT}/models/mineru/health"
echo
