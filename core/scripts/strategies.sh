#!/usr/bin/env bash
# Strategies: the extracted-strategies store (add / reinforce / apply / list). Thin wrapper — see .py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/strategies.py" "$@"
