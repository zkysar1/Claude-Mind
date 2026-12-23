#!/usr/bin/env bash
# Idle signals: aspirations-all-blocked Step B2.5 signal scan. Thin wrapper — see .py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/idle-signals.py" "$@"
