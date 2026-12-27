#!/usr/bin/env bash
# Print the guardrails that match a context, outcome and phase, as JSON. Thin wrapper — see guardrail-check.py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/guardrail-check.py" "$@"
