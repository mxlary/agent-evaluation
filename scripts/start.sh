#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

if [[ -x "${ROOT}/.venv/bin/agent-evaluation" ]]; then
  exec "${ROOT}/.venv/bin/agent-evaluation"
fi
exec agent-evaluation
